"""Index and retrieve actual embedded pixels. Never follow external relationships."""

import base64
from collections import deque
import hashlib
import json
from io import BytesIO
from pathlib import PurePosixPath
import posixpath
import re
import time
from urllib.parse import unquote
from zipfile import BadZipFile

import picture_ocr
import picture_text

RASTERS = {'.jpg', '.jpeg', '.png', '.webp', '.gif', '.bmp'}
PAGES = {'.ppt', '.pptx', '.pdf'}
PICTURE_FILES = RASTERS | PAGES | {'.docx', '.xlsx'}
MAX_PIXELS = 40_000_000
MAX_IMAGES = 1000
SCAN_VERSION = 2
REL = '{http://schemas.openxmlformats.org/officeDocument/2006/relationships}'
SCHEMA = """
CREATE TABLE IF NOT EXISTS image_scans (
   source_id TEXT PRIMARY KEY REFERENCES sources(id) ON DELETE CASCADE,
   model_key TEXT NOT NULL, skipped INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS pictures (
   source_id TEXT NOT NULL REFERENCES image_scans(source_id) ON DELETE CASCADE,
   ordinal INTEGER NOT NULL, member TEXT NOT NULL, location TEXT NOT NULL,
   digest TEXT NOT NULL, width INTEGER NOT NULL, height INTEGER NOT NULL, embedding BLOB NOT NULL,
   PRIMARY KEY(source_id,ordinal)
);
CREATE TABLE IF NOT EXISTS scan_versions (
   source_id TEXT PRIMARY KEY REFERENCES image_scans(source_id) ON DELETE CASCADE,
   revision INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS picture_pending (
   source_id TEXT NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
   model_key TEXT NOT NULL, digest TEXT NOT NULL, embedding BLOB NOT NULL,
   PRIMARY KEY(source_id,model_key,digest)
);
CREATE TABLE IF NOT EXISTS picture_rasters (
   source_id TEXT NOT NULL, ordinal INTEGER NOT NULL, content BLOB NOT NULL,
   PRIMARY KEY(source_id,ordinal),
   FOREIGN KEY(source_id,ordinal) REFERENCES pictures(source_id,ordinal) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS pictures_by_digest ON pictures(digest);
""" + picture_text.SCHEMA


def rgb_image(data):
    from PIL import Image, ImageOps

    if not isinstance(data, bytes) or len(data) > 24 * 1024 * 1024:
        raise ValueError('图片超出本地解码限制。')
    try:
        with Image.open(BytesIO(data), formats=['PNG', 'JPEG', 'GIF', 'WEBP', 'BMP']) as opened:
            if opened.width * opened.height > MAX_PIXELS or max(opened.size) > 32768:
                raise ValueError('图片超过 4000 万像素或单边超过 32768 像素。')
            image = ImageOps.exif_transpose(opened)
            if 'A' in image.getbands() or 'transparency' in image.info:
                rgba = image.convert('RGBA')
                image = Image.new('RGB', rgba.size, 'white')
                image.paste(rgba, mask=rgba.getchannel('A'))
                return image
            return image.convert('RGB')
    except (OSError, Image.DecompressionBombError, SyntaxError) as exc:
        raise ValueError('无法解码图片，请使用 PNG、JPEG、WebP、GIF 或 BMP。') from exc


def _relationships(archive, part):
    from kb_adapters import _xml

    parent, file = posixpath.split(part)
    rel_file = f'{parent}/_rels/{file}.rels'
    if rel_file not in archive.NameToInfo:
        return {}
    targets = {}
    for rel in _xml(archive, rel_file):
        if rel.get('TargetMode', 'Internal') != 'Internal' or not rel.get('Type', '').endswith('/image'):
            continue
        path = unquote(rel.get('Target', ''))
        path = posixpath.normpath(posixpath.join(parent, path)).lstrip('/')
        if (path.startswith(part.split('/')[0] + '/media/') and path in archive.NameToInfo
                and ':' not in path and '\\' not in path):
            targets[rel.get('Id')] = path
    return targets


def _references(archive, ext):
    from kb_adapters import _local, _text_node, _xml

    if ext == '.docx':
        parts = [('word/document.xml', '正文')]
    else:
        pattern, prefix = ((r'ppt/slides/slide(\d+)\.xml', '幻灯片') if ext == '.pptx'
                           else (r'xl/drawings/drawing(\d+)\.xml', '绘图'))
        parts = [(p, prefix + ' ' + m[1]) for p in archive.namelist() if (m := re.fullmatch(pattern, p))]
        parts.sort(key=lambda x: int(x[1].split()[-1]))

    if ext == '.xlsx':
        from materials import drawings
        names = drawings(archive)
        parts = [(part, '工作表 ' + names[part] if part in names else prefix) for part,prefix in parts]
    for part, prefix in parts:
        targets = _relationships(archive, part)
        if not targets:
            continue
        root = _xml(archive, part)
        counts = {'tbl': 0, 'p': 0}
        recent = deque(maxlen=4)

        def walk(node, location, caption=''):
            tag = _local(node.tag)
            code_context = ()
            if ext == '.xlsx' and tag in ('oneCellAnchor', 'twoCellAnchor'):
                from openpyxl.utils import get_column_letter
                origin = next((e for e in node if _local(e.tag) == 'from'), ())
                parts = {_local(el.tag): el.text for el in origin}
                if 'col' in parts and 'row' in parts:
                    location += f" · {get_column_letter(int(parts['col'])+1)}{int(parts['row'])+1}"
            if tag in ('blip', 'imagedata'):
                member = targets.get(node.get(REL + 'embed') or node.get(REL + 'id'))
                if member:
                    yield member, location, caption
                    recent.clear()
                return
            if tag in ('drawing', 'pic'):
                properties = next((e for e in node.iter() if _local(e.tag) in ('docPr', 'cNvPr')), None)
                if properties is not None:
                    alt = ' '.join(properties.get(k, '')[:120] for k in ('title', 'descr')).strip()
                    caption = (alt + ' ' + caption).strip()[:320]
            if ext == '.docx':
                if tag == 'tbl':
                    counts['tbl'] += 1
                    location = f"表 {counts['tbl']}"
                    # Some DOCX exporters wrap a mindmap/flowchart source block in a
                    # one-cell table immediately before the rendered bitmap.
                    first = next((p for p in node.iter() if _local(p.tag) == 'p'), None)
                    source = _text_node(first)[:161] if first is not None else ''
                    if picture_text.DIAGRAM_CODE.match(source):
                        code_context = (*recent, source)
                    recent.clear()
                elif tag == 'tr':
                    # An image sitting in a cell often has its label in the first column.
                    cell = next((e for e in node if _local(e.tag) == 'tc'), None)
                    caption = _text_node(cell)[:100] if cell is not None else ''
                elif tag == 'tc':
                    recent.clear()
                elif tag == 'p':
                    counts['p'] += 1
                    if location == '正文':
                        location = f"段落 {counts['p']}"
                    text = _text_node(node)
                    nearby = text or picture_text.nearby_title(list(recent))
                    if nearby and len(nearby) <= 160 and nearby != caption:
                        caption = (caption + ' ' + nearby).strip()
                    if text:
                        recent.append(text[:161])
            row = col = 0
            for child in node:
                label = location
                child_tag = _local(child.tag)
                if child_tag == 'tr':
                    row += 1
                    label += f' · 行 {row}'
                elif child_tag == 'tc':
                    col += 1
                    label += f' · 列 {col}'
                yield from walk(child, label, caption)
            if tag in ('tbl', 'tc'):
                recent.clear()
                recent.extend(code_context)

        yield from walk(root, prefix)


def extract(data, ext, captions=None, *, _child=False):
    """Return one record per placement, with bytes deduplicated by SHA-256."""
    from kb_adapters import _checked_archive, _member

    refs, payload, skipped = [], {}, 0

    def collect(member, location, raw):
        digest = hashlib.sha256(raw).hexdigest()
        if digest not in payload:
            image = rgb_image(raw)
            payload[digest] = (raw, image.width, image.height)
        _, w, h = payload[digest]
        refs.append((len(refs) + 1, member, location, digest, w, h))

    if ext in RASTERS:
        collect('', '独立图片', data)
    elif data and ext in {'.docx', '.pptx', '.xlsx'}:
        with _checked_archive(data) as archive:
            files = {}
            for member, location, caption in _references(archive, ext):
                if len(refs) >= MAX_IMAGES:
                    skipped += 1
                    continue
                try:
                    if member not in files:
                        files[member] = _member(archive, member)
                    collect(member, location, files[member])
                    if captions is not None:
                        captions[len(refs)] = caption
                except (ValueError, OSError, BadZipFile):
                    skipped += 1
    from materials import attachments, render_pages
    from kb_adapters import MAX_ARCHIVE_BYTES
    total = sum(len(v[0]) for v in payload.values())

    def derived(raw, location, caption):
        nonlocal total
        if len(refs) >= MAX_IMAGES:
            raise ValueError('文档图片和页面总数超过限制。')
        total += len(raw)
        if total > MAX_ARCHIVE_BYTES:
            raise ValueError('页图与附件图片总大小超过限制。')
        collect('@rendered', location, raw)
        if captions is not None:
            captions[len(refs)] = caption

    if ext in PAGES:
        for page, raw in render_pages(data, ext):
            label = ('PDF 第 ' if ext == '.pdf' else '幻灯片 第 ') + str(page) + ' 页 · 整页'
            derived(raw, label, label)
    if not _child:
        for title, suffix, blob in attachments(data, ext):
            if suffix not in PICTURE_FILES:
                continue
            titles = {}
            try:
                records, pixels, missing = extract(blob, suffix, titles, _child=True)
            except MemoryError:
                raise
            except Exception:
                skipped += 1
                continue
            skipped += missing
            for index, _, label, digest, *_ in records:
                derived(pixels[digest], title + ' / ' + label, title + ' ' + titles.get(index,''))
    return refs, {k: v[0] for k, v in payload.items()}, skipped


def picture_batch(db, model, identity, data, ext, *, cache=None, heartbeat=None, ocr_seconds=25, source_id=None, deadline=None):
    captions = {}
    refs, payload, skipped = extract(data, ext, captions)
    vectors = {}
    missing = []
    if source_id:
        vectors.update(db.execute('''SELECT digest,embedding FROM picture_pending
                      WHERE source_id=? AND model_key=? AND length(embedding)=4096''', (source_id, identity)))
    for digest in payload:
        if digest in vectors:
            continue
        row = db.execute("""SELECT p.embedding FROM pictures p JOIN image_scans a USING(source_id)
            WHERE p.digest=? AND a.model_key=? AND length(p.embedding)=4096 LIMIT 1""",
                         (digest, identity)).fetchone()
        if row:
            vectors[digest] = row[0]
        elif cache is not None and digest in cache:
            vectors[digest] = cache[digest]
        else:
            missing.append(digest)
    for start in range(0, len(missing), 4):
        if heartbeat:
            heartbeat()
        batch = missing[start:start + 4]
        result = model.runtime('wemm').encode_images([payload[k] for k in batch])
        vectors.update((k, v.astype('<f4').tobytes()) for k, v in zip(batch, result, strict=True))
        if source_id:
            with db:
                db.executemany('''INSERT OR REPLACE INTO picture_pending
                    SELECT ?,?,?,? WHERE EXISTS(SELECT 1 FROM sources WHERE id=?)''',
                    [(source_id, identity, k, vectors[k], source_id) for k in batch])
            if deadline and time.monotonic() >= deadline and start+4 < len(missing):
                return None
    # OCR is supplementary. Keep the visual index usable on machines without the
    # reader and let the bounded model_prepare calls resume very large documents.
    deadline = time.monotonic() + ocr_seconds
    recognized = {}
    for digest, raw in payload.items():
        recognized[digest] = read_cached(db, digest)
        if recognized[digest] is None and time.monotonic() < deadline:
            if heartbeat:
                heartbeat()
            recognized[digest] = recognize(raw)
    text = [(ordinal, *picture_text.make_record(captions.get(ordinal, ''), recognized[digest]))
            for ordinal, _, _, digest, _, _ in refs]
    rasters = [(i, payload[digest]) for i, member, _, digest, *_ in refs if member == '@rendered']
    return skipped, [(*ref, vectors[ref[3]]) for ref in refs], text, rasters


def recognize(raw):
    try:
        return picture_ocr.read_lines(raw)
    except Exception:
        # A missing native dependency or OCR failure must not discard usable originals.
        # NULL distinguishes pending/retry from a successful scan containing no words.
        return None


def read_cached(db, digest):
    row = db.execute("""SELECT t.lines FROM pictures p JOIN picture_text t USING(source_id,ordinal)
        WHERE p.digest=? AND t.revision=? AND t.lines IS NOT NULL LIMIT 1""",
                     (digest, picture_ocr.REVISION)).fetchone()
    return row[0] if row else None


def text_status(db, library_id, identity):
    """Old snapshots can still be searched before their optional OCR has finished."""
    import importlib.util
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='picture_text' AND type='table'").fetchone():
        return {'ocrScanned': 0, 'ocrAvailable': False}
    count = db.execute("""SELECT COUNT(*) FROM picture_text t JOIN pictures p USING(source_id,ordinal)
        JOIN image_scans a USING(source_id) JOIN sources s ON p.source_id=s.id
        WHERE s.library_id=? AND s.status='completed' AND a.model_key=? AND t.revision=? AND t.lines IS NOT NULL""",
                       (library_id, identity, picture_ocr.REVISION)).fetchone()[0]
    return {'ocrScanned': count, 'ocrAvailable': importlib.util.find_spec('rapidocr_onnxruntime') is not None}


def pending_rows(db, library_id, identity):
    return db.execute("""SELECT p.source_id,p.ordinal,p.digest,p.member,p.location,s.digest,s.path
        FROM pictures p JOIN image_scans a USING(source_id) JOIN sources s ON s.id=p.source_id
        LEFT JOIN picture_text t ON p.source_id=t.source_id AND p.ordinal=t.ordinal
        WHERE s.library_id=? AND s.status='completed' AND a.model_key=?
          AND (t.lines IS NULL OR t.revision!=?) ORDER BY s.position,s.id,p.ordinal""",
                      (library_id, identity, picture_ocr.REVISION)).fetchall()


def fill_text(db, library_id, identity, deadline, *, lookup=None, failures=None):
    """Resume a metadata-only scan. Read and recognize outside write transactions.

    A prepared cache may supply OCR by original SHA-256. It never supplies paths,
    locations, captions, vectors, source IDs or foreign keys.
    """
    from kb_adapters import _checked_archive, _member
    from itertools import groupby

    rows = pending_rows(db, library_id, identity)
    if failures:
        rows = [r for r in rows if r[2] not in failures]
    for sid, group in groupby(rows, key=lambda r: r[0]):
        items = list(group)
        blob, path = items[0][5:]
        record = db.execute('SELECT content FROM blobs WHERE digest=?', (blob,)).fetchone()
        if not record:
            continue
        data = record[0]
        ext = PurePosixPath(path).suffix.lower()
        titles = {}
        if any(r[3] and r[3]!='@rendered' for r in items):
            with _checked_archive(data) as archive:
                titles = {(m, loc): t for m, loc, t in _references(archive, ext)}
        staged = []
        local = {}
        for _, ordinal, digest, member, location, _, _ in items:
            if time.monotonic() >= deadline:
                break
            if digest not in local:
                lines = read_cached(db, digest)
                if lines is None and lookup is not None:
                    lines = lookup(digest)
                elif lines is None:
                    if member == '@rendered':
                        result = db.execute('SELECT content FROM picture_rasters WHERE source_id=? AND ordinal=?',
                                            (sid, ordinal)).fetchone()
                        if not result:
                            raise ValueError('未找到页图，请重新准备索引。')
                        raw = result[0]
                    elif member:
                        with _checked_archive(data) as archive:
                            raw = _member(archive, member)
                    else:
                        raw = data
                    if hashlib.sha256(raw).hexdigest() != digest:
                        raise ValueError('原图与索引不一致，请重新索引。')
                    lines = recognize(raw)
                local[digest] = lines
                if lines is None and failures is not None:
                    failures.add(digest)
            if member == '@rendered':
                old = db.execute('SELECT caption FROM picture_text WHERE source_id=? AND ordinal=?',
                                 (sid, ordinal)).fetchone()
                caption = old[0] if old else location
            else:
                caption = titles.get((member, location), '')
            staged.append((sid, ordinal, *picture_text.make_record(caption, local[digest]),
                           sid, ordinal, digest, library_id, identity, blob))
        if staged:
            with db:
                db.execute('BEGIN IMMEDIATE')
                # A concurrent replacement might have changed a placement or caption.
                db.executemany("""INSERT OR REPLACE INTO picture_text
                    SELECT ?,?,?,?,?,? WHERE EXISTS(SELECT 1 FROM pictures p
                      JOIN sources s ON s.id=p.source_id JOIN image_scans a USING(source_id)
                      WHERE p.source_id=? AND p.ordinal=? AND p.digest=? AND s.library_id=?
                        AND a.model_key=? AND s.digest=? AND s.status='completed')""", staged)
        if time.monotonic() >= deadline:
            break


def write_scan(db, source_id, identity, batch, *, revision=SCAN_VERSION):
    skipped, records, text = batch[:3]
    db.execute('DELETE FROM image_scans WHERE source_id=?', (source_id,))
    db.execute('INSERT INTO image_scans VALUES (?,?,?)', (source_id, identity, skipped))
    db.execute('INSERT OR REPLACE INTO scan_versions VALUES (?,?)', (source_id,revision))
    db.execute('DELETE FROM picture_pending WHERE source_id=?', (source_id,))
    if db.execute("SELECT 1 FROM pragma_table_info('sources') WHERE name='error'").fetchone():
        db.execute("UPDATE sources SET error=NULL WHERE id=? AND error=?",
                   (source_id, '图片已分批缓存，请在设置中继续准备 WeMM 索引。'))
    db.executemany('INSERT INTO pictures VALUES (?,?,?,?,?,?,?,?)',
                   ((source_id, *record) for record in records))
    db.executemany('INSERT INTO picture_text VALUES (?,?,?,?,?,?)',
                   ((source_id, *record) for record in text))
    if len(batch) > 3:
        db.executemany('INSERT INTO picture_rasters VALUES (?,?,?)',
                       ((source_id, ordinal, data) for ordinal, data in batch[3]))


def placement_version(library_id,source_id,ordinal,digest,location):
    info = [library_id,source_id,ordinal,digest,location]
    return hashlib.sha256(json.dumps(info,ensure_ascii=False).encode()).hexdigest()[:24]


def preview(db, library_id, source_id, ordinal, detail=False, original=False, picture_version=None):
    """Resolve by current library and placement, never by a user-supplied filename."""
    from kb_adapters import _checked_archive, _member

    row = db.execute("""SELECT p.member,p.digest,b.content,p.location FROM pictures p
        JOIN sources s ON s.id=p.source_id JOIN blobs b ON b.digest=s.digest
        WHERE s.library_id=? AND s.id=? AND s.status='completed' AND p.ordinal=?""",
                     (library_id, source_id, ordinal)).fetchone()
    if not row:
        raise ValueError('找不到该知识库中的原图。')
    member, expected, data, location = row
    if picture_version is not None and picture_version!=placement_version(library_id,source_id,ordinal,expected,location):
        raise ValueError('图片版本已变化，请重新检索。')
    if member == '@rendered':
        row = db.execute('SELECT content FROM picture_rasters WHERE source_id=? AND ordinal=?',
                         (source_id, ordinal)).fetchone()
        if not row:
            raise ValueError('页图或附件图片不存在。')
        data = row[0]
    elif member:
        with _checked_archive(data) as z:
            data = _member(z, member)
    if hashlib.sha256(data).hexdigest() != expected:
        raise ValueError('原图与索引不一致，请重新索引。')
    image = rgb_image(data)
    if original:
        from PIL import Image

        with Image.open(BytesIO(data), formats=['PNG', 'JPEG', 'GIF', 'WEBP', 'BMP']) as opened:
            suffix = opened.format.lower()
        return {'data': base64.b64encode(data).decode('ascii'), 'name': f'image-{ordinal}.{suffix}'}
    if not detail:
        image.thumbnail((440, 440))
    # Keep the full pixel grid on long boards. Bound the JSON response by
    # reducing JPEG quality only on high-entropy inputs, never crop the image.
    for quality in ((93, 82, 60, 40) if detail else (82,)):
        with BytesIO() as output:
            image.save(output, 'JPEG', quality=quality, subsampling=0 if quality == 93 else 2)
            if output.tell() <= 24 * 1024 * 1024:
                return {'data': base64.b64encode(output.getbuffer()).decode('ascii')}
    raise ValueError('图片预览过大，请下载原图查看。')


def image_hits(db, library, identity, vector, limit, *, with_locations=False, query=None, matched_only=False):
    import numpy as np

    matches = picture_text.matching(db, library['id'], identity, picture_text.label_for(query))
    if matched_only and not matches:
        return []
    rows = db.execute("""SELECT p.source_id,p.ordinal,p.location,p.digest,p.width,p.height,p.embedding,s.path
        FROM pictures p JOIN image_scans a USING(source_id) JOIN sources s ON p.source_id=s.id
        WHERE s.library_id=? AND s.status='completed' AND a.model_key=? AND length(p.embedding)=4096
        ORDER BY s.position,s.id,p.ordinal""", (library['id'], identity))
    results = {}
    for sid, ordinal, location, digest, w, h, data, path in rows:
        strength, match = matches.get((sid, ordinal), (0, None))
        place = {'path': path, 'sourceId': sid, 'picture': ordinal, 'location': location,
                 'pictureVersion':placement_version(library['id'],sid,ordinal,digest,location)}
        if digest in results:
            priority, item = results[digest]
            item['occurrences'] += 1
            if strength > priority:
                # Prefer the actual matching caption, even if this diagram was seen earlier.
                previous = {key: item[key] for key in place}
                item.update(place, match=match)
                results[digest] = strength, item
                place = previous
            if with_locations:
                item.setdefault('otherLocations', []).append(place)
            continue
        score = float(np.dot(vector, np.frombuffer(data, dtype='<f4')))
        if np.isfinite(score):
            item = {**place, 'libraryId': library['id'], 'width': w, 'height': h,
                    'score': min(1.0, max(-1.0, score)), 'scoreType': 'cosine', 'occurrences': 1}
            if match:
                item['match'] = match
            results[digest] = strength, item
    ordered = sorted(results.values(), key=lambda pair: (-pair[0], -pair[1]['score']))
    return [item for strength, item in ordered if strength or not matched_only][:limit]
