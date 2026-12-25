"""Build bounded, source-addressable evidence for a single user turn."""

from collections import Counter
import re

from chat_reader import _display
from search import LOCAL_KINDS, embedding_identity, encode_texts, keyword_terms, rank_chunks, rerank_chunks
from picture_index import image_hits
from picture_text import BOARD, label_for
from kb_privacy import redact_callbacks


MAX_CONTEXT = 12_000
MAX_EXCERPT = 2_400
# A nearest neighbour always exists in a non-empty index. This is a local Qwen
# cosine floor for *vector-only* matches, not a cutoff on RRF or remote scores.
LOCAL_MIN_COSINE = 0.43
_TICKET = re.compile(r'(?<![A-Z0-9])[A-Z]{2,10}-\d{2,10}[A-Z]{0,3}(?![A-Z0-9])', re.I | re.ASCII)

_RESET = re.compile(r'^(?:换(?:一?个)?(?:问题|话题)|新问题|另外|另问|改问|转到|不谈|忽略上文|'
                    r'new (?:question|topic)|unrelated|switch(?:ing)? (?:the )?topic)', re.I)
_FOLLOW_UP = re.compile(
    r'^(?:那|继续|接着|还有|再(?:说|讲|举|解释|列)|具体呢|其中|上述|前者|后者|'
    r'同上|同样|对此|这个|这些|这种|这样|该(?:项|库|文|计划|项目|流程|操作|情况|方案|规则|产品)|'
    r'what about\b|how about\b|and\b|then\b|continue\b)|'
    r'它(?:们)?|上(?:面|述|一条)|刚才|前面提到|\b(?:it|its|those|them|their|that one|this one)\b', re.I)
_ELLIPSIS = re.compile(
    r'^(?:最迟|最早|最晚|至少|最多|总共|还要|需要|可以|分别|应该|应当|由|找|向|在|从|到|'
    r'有效期|期限|时限|费用|地点|数量|要|需|得|能|给){0,3}'
    r'(?:几|谁|哪|何时|多少|多久|怎么|多长|什么时候|什么时间|什么地方)')
_MULTI = re.compile(r'分别|各自|对比|比较|同时|两(?:份|处|种|个|方)|二者|\b(?:compare|both|versus)\b', re.I)


def board_reference(text):
    """A request to see just 'the whole flowchart' needs the preceding subject."""
    if len(text) > 64 or not BOARD.search(text):
        return False
    rest = BOARD.sub('', text)
    rest = re.sub(r'帮我|请|找一下|找出|查找|搜索|找|展示|看看|看一下|显示|打开|给我|发我|'
                  r'一下|完整|全部|整张|原图|那|这|个|张|的|它|呢|吗|原始|[，。！？,.!?\s]', '', rest)
    return not rest


def follow_up(text):
    if _RESET.search(text):
        return False
    short = text.rstrip('？?。 ！!')
    return bool(_FOLLOW_UP.search(text) or board_reference(short) or (len(short) <= 10 and _ELLIPSIS.search(short))
                or (len(short) <= 32 and short.endswith('呢')))


def conversation_anchor(query, history):
    """Walk back only to the nearest self-contained user question."""
    if not follow_up(query):
        return ''
    earlier = []
    for question in reversed(history[-3:]):
        earlier.append(question[:240])
        if not follow_up(question):
            break
    return '\n'.join(reversed(earlier))


def ticket_matches(connection, library_id, query, hits, limit):
    """The ticket number often exists only in an imported filename, e.g. TASK-123_notes.md."""
    codes = set(_TICKET.findall(query.upper()))
    if not codes:
        return hits
    names = {}
    for source_id, name, path in connection.execute("""
            SELECT id,name,path FROM sources WHERE library_id=? AND status='completed' AND kind!='url'
            ORDER BY position,id""", (library_id,)):
        if codes.intersection(_TICKET.findall((name + ' ' + path).upper())):
            names[source_id] = path
    # A close vector for another ticket must never be presented as this one's evidence.
    matches = [hit for hit in hits if hit['sourceId'] in names
               or codes.intersection(_TICKET.findall(hit['text'].upper()))]
    present = set()
    for hit in matches:
        # Keep the strongest chunk from each exact filename even when the
        # filename's code is absent from the embedded document body.
        if hit['sourceId'] in names and hit['sourceId'] not in present:
            hit['keyword'] = True
            present.add(hit['sourceId'])
    for source_id, path in names.items():
        if len(matches) >= limit:
            break
        if source_id in present:
            continue
        row = connection.execute("""
            SELECT c.number,c.page,c.text FROM chunks c JOIN sources s ON c.source_id=s.id
            WHERE s.library_id=? AND s.id=? AND s.status='completed' ORDER BY c.number LIMIT 1
        """, (library_id, source_id)).fetchone()
        if row:
            hit = {'libraryId': library_id, 'sourceId': source_id, 'path': path, 'chunk': row[0],
                   'text': row[2], 'score': 1.0, 'scoreType': 'title', 'keyword': True, 'cosine': None}
            if row[1] is not None:
                hit['page'] = row[1]
            matches.append(hit)
    return matches


def library_evidence(connection, library, model, query, anchor, top_k, channels, cache, warnings):
    settings = library['settings']
    local = settings['embedding']['kind'] in LOCAL_KINDS
    # BM25 sees the current question first. Only the local encoder may receive
    # the extra history. Remote embedding and reranking always see query alone.
    keyword_query = f'{query}\n{anchor}' if anchor else query
    vector_query = f'{anchor}\n{query}' if anchor and local else query
    try:
        hits = rank_chunks(connection, library, model, keyword_query, top_k,
                           channels=channels, vector_query=vector_query, cache=cache, diagnostics=True)
    except Exception:
        if 'vector' not in channels or 'keyword' not in channels:
            raise
        # The keyword path can still be used when a provider is unavailable.
        # Do not include service errors (possible URLs and credentials) in chat.
        hits = rank_chunks(connection, library, model, keyword_query, top_k,
                           channels=('keyword',), diagnostics=True)
        warnings.append(f'{library["name"]} 的向量检索不可用，已使用关键词检索。')
    if 'keyword' in channels:
        hits = ticket_matches(connection, library['id'], query if _TICKET.search(query) else anchor, hits, top_k)
    hits, issue = rerank_chunks(settings, query, hits)
    if issue:
        warnings.append(f'{library["name"]} 的重排服务不可用，已保留初始排序。')
    if settings['embedding']['kind'] == 'local':
        hits = [hit for hit in hits if hit['keyword'] or hit['scoreType'] == 'relevance'
                or (hit['cosine'] is not None and hit['cosine'] >= LOCAL_MIN_COSINE)]
    for hit in hits:
        hit['libraryName'] = _display(library['name'], '知识库')
        hit['path'] = _display(hit['path'], '知识库资料', relative=True)
    return hits


def adjacent(connection, seed):
    """Neighbours have their own page and chunk, never the seed's citation."""
    rows = connection.execute('''
        SELECT c.number,c.page,c.text FROM chunks c JOIN sources s ON c.source_id=s.id
        WHERE s.library_id=? AND s.id=? AND s.status='completed' AND c.number IN (?,?)
        ORDER BY c.number DESC
    ''', (seed['libraryId'], seed['sourceId'], seed['chunk'] - 1, seed['chunk'] + 1))
    for number, page, text in rows:
        result = {key: seed[key] for key in ('libraryId', 'libraryName', 'sourceId', 'path')}
        result.update(chunk=number, text=text, adjacentTo=seed['chunk'], scoreType='adjacent', score=0.0)
        if page is not None:
            result['page'] = page
        yield result


def excerpt(hit, needles, size):
    if len(hit['text']) <= size:
        return hit
    text = hit['text']
    # Long chunks need a window around an actual match, not a blind prefix.
    if 'adjacentTo' in hit:
        start = 0 if hit['chunk'] > hit['adjacentTo'] else len(text) - size
    else:
        lower = text.lower()
        first = next((lower.index(term) for term in needles if term in lower), 0)
        start = min(len(text) - size, max(0, first - size // 3))
    result = {**hit, 'text': text[start:start + size], 'textOffset': hit.get('textOffset',0)+start, 'truncated': True}
    if hit.get('offset') is not None:
        result.update(offset=hit['offset']+start,endOffset=hit['offset']+start+size)
    return result


def referenced_chunks(connection, libraries, pins):
    """Replay only an exact, authorized passage or image placement from the audit log."""
    from kb_reader import resolve_hit
    allowed = {item['id']: item for item in libraries}
    for pin in pins[:4]:
        library = allowed.get(pin.get('libraryId'))
        if not library or not pin.get('text') or not pin.get('ref'):
            continue
        row = connection.execute("""SELECT id,library_id,name,path,status,preview,updated,digest,settings_key
            FROM sources WHERE library_id=? AND id=? AND status='completed'""",
            (library['id'],pin.get('sourceId'))).fetchone()
        match = resolve_hit(connection,row,pin) if row else None
        if not match or match.get('stale'):
            continue
        hit = {'libraryId':library['id'],'libraryName':_display(library['name'],'知识库'),
               'path':_display(row['path'],'知识库资料',relative=True),'sourceId':row['id'],
               'previousRef':pin['ref'],'scoreType':'reference','score':1.0}
        if pin.get('picture'):
            hit.update({key:pin[key] for key in ('picture','pictureVersion','location','pictureBox') if key in pin})
            hit['text'] = pin['text']
        elif pin.get('offset') is not None:
            offset = pin['offset']
            end = offset+len(pin['text'])
            hit.update(offset=offset,endOffset=end,text=redact_callbacks(row['preview'])[offset:end])
        else:
            chunk = connection.execute('SELECT text,page FROM chunks WHERE source_id=? AND number=?',
                                       (row['id'],pin['chunk'])).fetchone()
            if not chunk:
                continue
            start = match['textOffset']
            text = redact_callbacks(chunk[0])[start:start+match['length']]
            if text != pin['text']:
                continue
            hit.update(text=text,chunk=pin['chunk'])
            if len(text)!=len(chunk[0]) or 'textOffset' in pin:
                hit.update(textOffset=start,truncated=True)
            if chunk[1] is not None:
                hit['page'] = chunk[1]
        for key in ('chunk','line','page'):
            if key in pin:
                hit[key] = pin[key]
        yield hit



_PICTURE_INTENT = re.compile(
    r'原型图|截图|示意图|页面图|图示|附图|配图|图片|搜图|找图|哪张图|原图|图中|界面图|'
    r'(?:查找|找出|搜索|定位).{0,50}(?:界面|原型)|\b(?:screenshots?|images?|mockups?)\b', re.I)


def visual_evidence(connection, libraries, model, query, count, cache, warnings, *, label, matched_only=False, named_board=False):
    candidates = []
    for library in libraries:
        provider = library['settings']['embedding']
        if provider['kind'] != 'wemm':
            continue
        try:
            identity = embedding_identity(connection, model, provider)
            key = (identity, query)
            if key not in cache:
                cache[key], = encode_texts(model, provider, [query], query=True)
            hits = image_hits(connection, library, identity, cache[key], min(count, library['settings']['topK']),
                              query=label, matched_only=matched_only)
        except (ValueError, RuntimeError, OSError):
            warnings.append('本地图片检索失败，请检查 WeMM 索引和运行时。')
            continue
        for position, hit in enumerate(hits):
            hit['libraryName'] = _display(library['name'], '知识库')
            hit['path'] = _display(hit['path'], '知识库资料', relative=True)
            # Never expose the OCR transcript or document captions to a provider/tool.
            match = hit.pop('match', {})
            if named_board and not (match.get('box') and
                                    (match.get('layout') == 'tree' or BOARD.search(match.get('caption', '')))):
                continue
            reason = {'ocr': '图中文字匹配', 'ocrVariant': '图中文字近似匹配',
                      'caption': '邻近图题匹配', 'filename': '文件名匹配'}.get(match.get('kind'), '视觉相似')
            if match.get('box'):
                hit['pictureBox'] = match['box']
            hit['text'] = (f"{reason}的原图 {hit['picture']}，{hit['location']}，{hit['width']}×{hit['height']}。"
                           "仅提供本地图片定位，请打开核对图中内容。")
            candidates.append((position, hit))
    return [hit for _, hit in sorted(candidates, key=lambda p: (p[0], -p[1]['score']))[:count]]


def retrieve(connection, libraries, model, query, history, top_k, *,
             channels=('keyword', 'vector'), expand=True, pins=(), pictures=None):
    """Run each library with its own model and limits; share only this turn's cache."""
    anchor = conversation_anchor(query, history) if libraries else ''
    references = list(referenced_chunks(connection, libraries, pins))
    cache, warnings, limits = {}, [], {}
    ranked = [] if pictures else [(-1, hit) for hit in references]
    for library in ([] if pictures else libraries):
        limit = limits[library['id']] = min(top_k, library['settings']['topK'])
        try:
            hits = library_evidence(connection, library, model, query, anchor, limit, channels, cache, warnings)
        except (ValueError, RuntimeError, OSError):
            warnings.append('某个知识库查询失败。')
            continue
        # Compare within-library ranks first. Reranker, RRF and cosine scores
        # from different providers do not have a common scale.
        if expand and _MULTI.search(query) and hits and library['settings']['rerank']['kind'] == 'none':
            # When several rules apply, reserve an early place for another strong
            # source before filling the window with neighbours of just one document.
            other = next((i for i, hit in enumerate(hits[:5]) if hit['sourceId'] != hits[0]['sourceId']), None)
            if other is not None:
                hits.insert(1, hits.pop(other))
        else:
            other = None
        for position, hit in enumerate(hits):
            ranked.append((position, hit))
        # Never bypass a configured reranker/threshold by adding unscored text.
        if expand and hits and limit > 1 and library['settings']['rerank']['kind'] == 'none':
            ranked.extend((1.5, item) for item in adjacent(connection, hits[0]))
            if other is not None:
                ranked.extend((1.6, item) for item in adjacent(connection, hits[1]))

    needles = sorted(dict.fromkeys(keyword_terms(query)), key=len, reverse=True)[:40]
    results, seen, counts = [], set(), Counter()
    budget = MAX_CONTEXT
    window = min(MAX_EXCERPT, MAX_CONTEXT // max(1, min(len(libraries), top_k)))
    for _, hit in sorted(ranked, key=lambda pair: pair[0]):
        if len(results) == top_k or budget < 100:
            break
        key = hit['libraryId']
        if counts[key] >= limits[key]:
            continue
        normalized = ' '.join(hit['text'].split())
        if not normalized or normalized in seen:
            continue
        # A copied citation names the exact saved passage. If it cannot fit,
        # leave it out so the caller reports a missing pin instead of moving it.
        if 'previousRef' in hit and len(hit['text']) > budget:
            continue
        seen.add(normalized)
        size = budget if 'previousRef' in hit else min(budget, window, 1200 if 'adjacentTo' in hit else MAX_EXCERPT)
        result = excerpt({**hit, 'text': redact_callbacks(hit['text'])}, needles, size)
        results.append(result)
        counts[key] += 1
        budget -= len(result['text'])
    label = label_for(query)
    diagram = BOARD.search(query)
    explicit = bool(pictures or diagram or _PICTURE_INTENT.search(query))
    # A short serial can name a node without saying "picture". In this case
    # only attach actual label matches, never the nearest unrelated image.
    serial = bool(label and label.prefix and not _TICKET.fullmatch(query.strip()))
    node = bool(label and not explicit and not serial and not _TICKET.search(query)
                and 4 <= len(label.value) <= 24 and len(query) <= 32)
    if pictures or (pictures is None and 'vector' in channels and (explicit or serial or node)):
        prompt = f'{anchor}\n{query}' if anchor else query
        target = query
        if anchor and board_reference(query):
            target = next((part for part in reversed(anchor.splitlines())
                           if not board_reference(part) and label_for(part)), query)
        count = top_k if pictures else min(6 if serial or diagram else 3, top_k)
        visuals = visual_evidence(connection, libraries, model, prompt, count, cache, warnings,
                                  label=target, matched_only=not explicit, named_board=node)
        if pictures and not any(lib['settings']['embedding']['kind'] == 'wemm' for lib in libraries):
            warnings.append('当前选择中没有 WeMM 知识库。')
        # Keep picture references separate from the text ranking. A chat model does not see the pixels.
        results = visuals + results
    return {'query': query, 'results': results, 'warnings': warnings, 'usedHistory': bool(anchor or references),
            'libraries': [{'id': lib['id'], 'name': _display(lib['name'], '知识库')} for lib in libraries]}
