"""Incremental local embeddings. Changing the library's selection is a separate commit."""

from pathlib import PurePosixPath
import time

from picture_index import SCAN_VERSION, PICTURE_FILES, fill_text, picture_batch, text_status, write_scan
from search import LOCAL_KINDS, embedding_identity, encode_texts

SCHEMA = """
CREATE TABLE IF NOT EXISTS extra_embeddings (
   chunk_id INTEGER NOT NULL REFERENCES chunks(id) ON DELETE CASCADE,
   model_key TEXT NOT NULL, embedding BLOB NOT NULL, PRIMARY KEY(chunk_id,model_key)
);
"""


def vector_rows(db, library_id, identity):
    # Also support the original read-only 0.3.0 snapshots used by the evaluation tools.
    extra = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='extra_embeddings'").fetchone()
    if extra:
        return db.execute("""SELECT c.id, CASE WHEN c.model_key=? THEN c.embedding ELSE e.embedding END AS v
            FROM sources s JOIN chunks c ON c.source_id=s.id
            LEFT JOIN extra_embeddings e ON e.chunk_id=c.id AND e.model_key=?
            WHERE s.library_id=? AND s.status='completed' AND v IS NOT NULL""",
                          (identity, identity, library_id))
    return db.execute("""SELECT c.id,c.embedding FROM chunks c JOIN sources s ON s.id=c.source_id
        WHERE s.library_id=? AND s.status='completed' AND c.model_key=? AND c.embedding IS NOT NULL""",
                      (library_id, identity))


def text_gaps(db, library_id, identity, size, *, batch=False):
    select = 'c.id,c.text,s.id' if batch else 'COUNT(*)'
    return db.execute(f"""SELECT {select}
        FROM sources s JOIN chunks c ON c.source_id=s.id
        LEFT JOIN extra_embeddings e ON e.chunk_id=c.id AND e.model_key=?
        WHERE s.library_id=? AND s.status='completed' AND
        coalesce(length(CASE WHEN c.model_key=? THEN c.embedding ELSE e.embedding END),0) != ?
        {'ORDER BY c.id LIMIT 1024' if batch else ''}""",
                      (identity, library_id, identity, size))


def image_gaps(db, library_id, identity):
    rows = db.execute("""SELECT s.id,s.digest,s.path,v.source_id FROM sources s
        LEFT JOIN image_scans a ON a.source_id=s.id AND a.model_key=?
        LEFT JOIN scan_versions v ON v.source_id=a.source_id AND v.revision=?
        WHERE s.library_id=? AND s.status='completed' AND s.kind='file'
        AND s.digest IS NOT NULL ORDER BY s.position,s.id""", (identity, SCAN_VERSION, library_id))
    return [(sid, digest, PurePosixPath(path).suffix.lower(), scanned is not None)
            for sid, digest, path, scanned in rows if PurePosixPath(path).suffix.lower() in PICTURE_FILES]


def status(db, library_id, kind, identity):
    count = db.execute("""SELECT COUNT(*) FROM chunks c JOIN sources s ON c.source_id=s.id
        WHERE s.library_id=? AND s.status='completed'""", (library_id,)).fetchone()[0]
    missing = text_gaps(db, library_id, identity, LOCAL_KINDS[kind] * 4).fetchone()[0]
    active = db.execute("""SELECT COUNT(*) FROM sources WHERE library_id=? AND status IN ('reading','embedding')""",
                        (library_id,)).fetchone()[0]
    scans = image_gaps(db, library_id, identity) if kind == 'wemm' else []
    done = sum(scanned for *_, scanned in scans)
    pictures = placements = skipped = 0
    staged = 0
    if scans:
        staged = db.execute('''SELECT COUNT(*) FROM picture_pending p JOIN sources s ON s.id=p.source_id
                               WHERE s.library_id=? AND p.model_key=?''',(library_id, identity)).fetchone()[0]
        pictures, placements = db.execute("""SELECT COUNT(DISTINCT p.digest),COUNT(*) FROM pictures p
            JOIN image_scans a USING(source_id) JOIN sources s ON s.id=p.source_id
            WHERE s.library_id=? AND s.status='completed' AND a.model_key=?""",
                                          (library_id, identity)).fetchone()
        skipped = db.execute("""SELECT COALESCE(SUM(a.skipped),0) FROM image_scans a
            JOIN sources s ON s.id=a.source_id WHERE s.library_id=? AND s.status='completed' AND a.model_key=?""",
                             (library_id, identity)).fetchone()[0]
    ocr = text_status(db, library_id, identity) if kind == 'wemm' else {}
    if ocr:
        ocr['ocrPending'] = placements - ocr['ocrScanned']
    return {**ocr, 'kind': kind, 'dimensions': LOCAL_KINDS[kind], 'chunks': count, 'embedded': count - missing,
            'staged': staged, 'scanTotal': len(scans), 'scanned': done, 'pictures': pictures, 'placements': placements,
            'skipped': skipped, 'active': active, 'ready': not (active or missing or done < len(scans))}


def put_vectors(db, library_id, identity, items):
    # Recheck the source and text in the write transaction. A concurrent delete/reindex
    # may have recycled a SQLite rowid while the model was encoding the old passage.
    with db:
        db.execute('BEGIN IMMEDIATE')
        for (cid, text, sid), vector in items:
            row = db.execute("""SELECT c.model_key FROM chunks c JOIN sources s ON s.id=c.source_id
                WHERE c.id=? AND c.text=? AND s.id=? AND s.status='completed' AND s.library_id=?""",
                             (cid, text, sid, library_id)).fetchone()
            if not row:
                continue
            if row[0] == identity:
                db.execute('UPDATE chunks SET embedding=? WHERE id=?', (vector, cid))
            else:
                db.execute('INSERT OR REPLACE INTO extra_embeddings VALUES (?,?,?)', (cid, identity, vector))


def prepare(store, library, kind, *, build=False, seconds=15):
    if not isinstance(kind, str) or kind not in LOCAL_KINDS:
        raise ValueError('仅支持本地嵌入模型。')
    db, model = store.db, store.model
    library_id = library['id']
    provider = {'kind': kind}
    identity = embedding_identity(db, model, provider)
    info = status(db, library_id, kind, identity)
    if not build:
        return info
    if info['ready']:
        if info.get('ocrAvailable') and info['ocrPending']:
            fill_text(db, library_id, identity, time.monotonic() + seconds)
            return status(db, library_id, kind, identity)
        return info
    if info['active']:
        raise ValueError('资料正在入库，请稍后再切换模型。')
    # Finish a bounded amount of work per RPC. Each completed batch survives pause or disconnect.
    deadline = time.monotonic() + seconds
    if info['chunks'] != info['embedded']:
        rows = text_gaps(db, library_id, identity, LOCAL_KINDS[kind] * 4, batch=True).fetchall()
        step = 4 if kind in ('local', 'gemma2', 'wemm') else 16
        for start in range(0, len(rows), step):
            part = rows[start:start+step]
            texts = list(dict.fromkeys(row[1] for row in part))
            vectors = encode_texts(model, provider, texts)
            found = {text: vec.astype('<f4').tobytes() for text, vec in zip(texts, vectors, strict=True)}
            put_vectors(db, library_id, identity, [(row, found[row[1]]) for row in part])
            if time.monotonic() >= deadline:
                break
    elif kind == 'wemm':
        for sid, digest, ext, done in image_gaps(db, library_id, identity):
            if done:
                continue
            row = db.execute('SELECT content FROM blobs WHERE digest=?', (digest,)).fetchone()
            if not row:
                continue
            batch = picture_batch(db, model, identity, row[0], ext,
                                  ocr_seconds=max(0, deadline-time.monotonic()), source_id=sid, deadline=deadline)
            if batch is None:
                break
            with db:
                db.execute('BEGIN IMMEDIATE')
                if db.execute("""SELECT 1 FROM sources WHERE id=? AND digest=? AND library_id=?
                              AND status='completed'""", (sid, digest, library_id)).fetchone():
                    write_scan(db, sid, identity, batch)
            if time.monotonic() >= deadline:
                break
    return status(db, library_id, kind, identity)
