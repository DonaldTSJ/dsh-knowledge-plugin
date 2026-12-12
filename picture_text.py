"""Exact node labels and nearby captions supplement WeMM. Never change its cosine."""
from dataclasses import dataclass
import json
from pathlib import PurePosixPath
import re
import unicodedata

from kb_privacy import redact_callbacks
from picture_ocr import REVISION

SCHEMA = """
CREATE TABLE IF NOT EXISTS picture_text (
    source_id TEXT NOT NULL, ordinal INTEGER NOT NULL, caption TEXT NOT NULL,
    revision INTEGER NOT NULL, lines TEXT, search_text TEXT NOT NULL,
    PRIMARY KEY(source_id, ordinal),
    FOREIGN KEY(source_id, ordinal) REFERENCES pictures(source_id, ordinal) ON DELETE CASCADE
);
"""
BOARD = re.compile(r'流程图|思维导图|脑图|画板|逻辑图|架构图|关系图|流转图|时序图|泳道图|状态图|'
                   r'拓扑图|交互图|白板|流程示意|流程框图|flow\s*chart|mind\s*map|diagram|whiteboard', re.I)
MIND_MAP = re.compile(r'思维导图|脑图|mind\s*map', re.I)
DIAGRAM_CODE = re.compile(r'^\s*(?:(?:plain\s*text|mermaid)\s*)?(mindmap|flowchart|graph)\b', re.I)
_HEADING = re.compile(r'^(?:[一二三四五六七八九十]+[、. ]|[0-9]+(?:\.[0-9]+)*[、. ])')
_CODE = re.compile(r'(?<![a-z0-9])([a-z]{2,24})(\d{1,10})(?![a-z0-9])')
_SEP = re.compile(r'(?<=[a-z])[\s_‐‑–—-]+(?=\d)')
_SPACE = re.compile(r'(?<=[\u3400-\u9fff])\s+(?=[\u3400-\u9fff])')


def fold(text):
    normalized = unicodedata.normalize('NFKC', text).casefold()
    return _SPACE.sub('', _SEP.sub('', normalized)).strip()


def nearby_title(paragraphs):
    """Use a bounded diagram heading instead of accidentally indexing source code as a caption."""
    if not paragraphs:
        return ''
    last = paragraphs[-1]
    source = DIAGRAM_CODE.match(last)
    headings = [p for p in reversed(paragraphs[:-1]) if len(p) <= 80 and not p.startswith(('说明', '以下'))]
    title = next((p for p in headings if _HEADING.match(p)), '')
    if not title:
        title = next((p for p in headings if BOARD.search(p) and len(p) <= 40), '')
    if source:
        kind = '思维导图' if source[1].casefold() == 'mindmap' else '流程图'
        return title if kind in title else (title + ' ' + kind).strip()
    if title and BOARD.search(title) and not BOARD.search(last) and len(last) <= 80:
        return title + ' ' + last
    return last if len(last) <= 160 else ''


def make_record(caption, lines):
    caption = ' '.join(redact_callbacks(caption).split())[:320]
    indexed = '\n'.join(fold(line[0]) for line in json.loads(lines)) if lines else ''
    return caption, REVISION, lines, indexed


@dataclass(frozen=True)
class Label:
    value: str
    exact: re.Pattern
    prefix: str = ''
    variants: tuple = ()
    qualifiers: tuple = ()
    mind_map: bool = False


def boundary(value):
    left = r'(?<![a-z0-9])' if value[0].isascii() and value[0].isalnum() else ''
    right = r'(?![a-z0-9])' if value[-1].isascii() and value[-1].isalnum() else ''
    return re.compile(left + re.escape(value) + right)


def label_for(query):
    """Reserve a lexical boost for a specific short label, not fragments of a long description."""
    if not query:
        return None
    value = fold(query).strip(' 。?!？!：:，,「」“”"‘’')
    mind_map = bool(MIND_MAP.search(value))
    diagram = BOARD.search(value)
    quoted = re.search(r'[“「"‘]([^”」"’]{2,48})[”」"’]', fold(query))
    if diagram and quoted:
        value = quoted[1].strip()
    codes = list(_CODE.finditer(value))
    if len(codes) == 1 and (len(value) <= 20 or BOARD.search(value)
                            or re.search(r'搜图|找图|原图|图片|截图|图里|图中', value)):
        code = codes[0]
        variants = tuple(code[1] + char for char in ('l', 'i')) if code[2] == '1' else ()
        rest = BOARD.sub(' ', value[:code.start()] + ' ' + value[code.end():])
        rest = re.sub(r'请|帮我|找一下|查找|找出|搜索|完整|的|原图|图片|截图|哪里|哪张|图中|图里', ' ', rest)
        qualifiers = tuple(re.findall(r'[a-z]{2,24}|[\u3400-\u9fff]{2,16}', rest))[:3]
        return Label(code[0], boundary(code[0]), code[1], variants, qualifiers, mind_map)
    if diagram and not quoted:
        # "某节点的思维导图" names a node. Its container words need not be in the pixels.
        core = BOARD.sub(' ', value).strip()
        core = re.sub(r'^(?:请|帮我|查找|找到|找一下|找出|搜索|完整|关于|显示|的|\s)+', '', core)
        core = re.sub(r'(?:完整|的|中|里|\s)+$', '', core)
        if len(core) >= 2:
            value = core
    if not (2 <= len(value) <= 40) or not re.search('[a-z\u3400-\u9fff]', value):
        return None
    if re.search('[。，？！?！,;；]', value):
        return None
    return Label(value, boundary(value), mind_map=mind_map)


def _snippet(text, value):
    pos = max(0, text.casefold().find(value))
    start = max(0, pos-24)
    return ('…' if start else '') + text[start:start+88] + ('…' if len(text) > start+88 else '')


def tree_layout(rows):
    """Detect repeated, indented sibling pairs, independent of resolution or reading direction.

    A mind map frequently has no caption. An aligned table has labels in the
    parent's row too, so it must not get the same layout signal.
    """
    if not 7 <= len(rows) <= 320:
        return False
    from bisect import bisect_left, bisect_right
    from statistics import median

    height = max(1, median(bottom-top for _, _, top, _, bottom in rows))
    # A few missing table cells can look like branches. Suppress this bonus if
    # most labels still sit in rows with three or more aligned cells.
    centers = sorted((top+bottom)/2 for _, _, top, _, bottom in rows)
    tolerance = height * .35
    aligned = sum(bisect_right(centers, y+tolerance) - bisect_left(centers, y-tolerance) >= 3
                  for y in centers)
    if aligned * 2 >= len(centers):
        return False
    for direction in (1, -1):
        nodes = [(min(direction*x, direction*r), max(direction*x, direction*r), (y+b)/2)
                 for text, x, y, r, b in rows if text and height*.5 <= b-y <= height*2]
        columns = []
        parents = 0
        for _, end, center in nodes:
            nearby = [(x, y-center) for x, _, y in nodes
                      if height*.75 <= x-end <= height*9 and abs(y-center) <= height*10]
            for x, dy in nearby:
                if dy > -height*.8:
                    continue
                offsets = [v for left, v in nearby if abs(x-left) < height*.6]
                if any(abs(v) < height*.6 for v in offsets):
                    continue
                if any(v >= height*.8 and abs(dy+v) <= height*.6 for v in offsets):
                    parents += 1
                    columns.append(x)
                    if parents >= 3 and max(columns)-min(columns) > height*2:
                        return True
                    break
    return False


def _ocr_hit(label, indexed, lines, width, height):
    if not lines:
        return None
    patterns = [('ocr', label.exact)]
    # A bare 'l' or 'I' never justifies a numeric identity. Require a numbered sibling
    # on the SAME image and disclose the approximation in the UI.
    if label.variants and any(c[1] == label.prefix and c[2] != '1' for c in _CODE.finditer(indexed)):
        patterns.extend(('ocrVariant', boundary(v)) for v in label.variants)
    rows = None
    for kind, pattern in patterns:
        if not pattern.search(indexed):
            continue
        if rows is None:
            rows = json.loads(lines)
        for text, x0, y0, x1, y1 in rows:
            if pattern.search(fold(text)) and 0 <= x0 < x1 <= width and 0 <= y0 < y1 <= height:
                match = {'kind': kind, 'text': _snippet(text, label.value), 'box': [x0, y0, x1, y1]}
                # A short node can be the entire query, even when neither the
                # question nor the original document calls this a mind map.
                if (label.mind_map or label.prefix or 4 <= len(label.value) <= 24) and tree_layout(rows):
                    match['layout'] = 'tree'
                return match
    return None


def matching(db, library_id, identity, label):
    """Find labels before truncating the visual ranking. Scope even repeated images by placement."""
    if not label or not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='picture_text'").fetchone():
        return {}
    needles = (label.value, *label.variants)
    check = ' OR '.join('instr(t.search_text,?)' for _ in needles)
    # Avoid decoding all JSON boxes on every query. A caption and filename can match
    # independently even when the OCR engine is unavailable or found no text.
    rows = db.execute(f"""SELECT p.source_id,p.ordinal,p.width,p.height,s.path,t.caption,
        CASE WHEN {check} THEN t.search_text END, CASE WHEN {check} THEN t.lines END
        FROM pictures p JOIN image_scans a USING(source_id) JOIN sources s ON p.source_id=s.id
        LEFT JOIN picture_text t ON t.source_id=p.source_id AND t.ordinal=p.ordinal
        WHERE s.library_id=? AND s.status='completed' AND a.model_key=? AND length(p.embedding)=4096""",
                      (*needles, *needles, library_id, identity))
    found = {}
    for sid, ordinal, w, h, path, caption, indexed, lines in rows:
        caption = caption or ''
        name = PurePosixPath(path).stem
        ocr_hit = _ocr_hit(label, indexed, lines, w, h)
        title_hit = label.exact.search(fold(caption))
        if ocr_hit:
            hit = ocr_hit
        elif title_hit:
            hit = {'kind': 'caption', 'text': _snippet(caption, label.value)}
        elif label.exact.search(fold(name)):
            hit = {'kind': 'filename', 'text': _snippet(name, label.value)}
        else:
            continue
        # A short code repeated down a dashboard is often less useful than the
        # same code in a named process diagram. Keep the visual score as a tie breaker.
        tree = hit.get('layout') == 'tree'
        board = tree or BOARD.search(caption) or BOARD.search(name)
        strength = (3 if ocr_hit else 2 if title_hit else 1)
        if board and (ocr_hit or title_hit):
            strength += 3
        if tree:
            strength += 1
        if label.mind_map and (tree or MIND_MAP.search(caption + ' ' + name)):
            strength += 4
        if ocr_hit and title_hit:
            strength += 1
        if label.prefix and (ocr_hit or title_hit):
            if ocr_hit and re.search(r'^(?:开始|起点|start)$', indexed, re.M) and re.search(
                    r'^(?:结束|终点|end)$', indexed, re.M):
                strength += 1
            # Distinguish versions by explicit qualifiers in the request (e.g. a market).
            fields = fold(name + ' ' + caption) + '\n' + (indexed or '')
            if any(q in fields for q in label.qualifiers):
                strength += 4
        if caption and hit['kind'] != 'caption':
            hit['caption'] = caption[:100]
        found[sid, ordinal] = (strength, hit)
    return found
