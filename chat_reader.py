"""Read bounded, source-addressable evidence from an explicitly selected library."""

from array import array
from bisect import bisect_right
import io
import json
import re
import subprocess
import sys


MAX_MATCH_LINES = 50
REGEX_TIMEOUT = 2


def _scan(text, pattern, offset):
    """Run only in a short-lived process. Return positions, never copies of matching lines."""
    try:
        expression = re.compile(pattern, re.IGNORECASE)
    except (re.error, OverflowError, RecursionError):
        return None
    start = total = 0
    matches = []
    for index, raw in enumerate(io.StringIO(text, newline='')):
        line = raw.rstrip('\r\n')
        match = expression.search(line) if line else None
        if match:
            total += 1
            if start + match.start() >= offset and len(matches) <= MAX_MATCH_LINES:
                matches.append((index, start + match.start(), start + match.end()))
        start += len(raw)
    return total, matches


def _grep(text, pattern, offset):
    # CPython re can hold the GIL indefinitely. subprocess.run kills and waits for the
    # isolated interpreter on timeout. Neither source text nor pattern is in argv.
    try:
        output = subprocess.run(
            [sys.executable, '-I', '-S', '-B', __file__, '--scan'],
            input=json.dumps([text, pattern, offset], ensure_ascii=False).encode(),
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=REGEX_TIMEOUT,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0), check=True,
        ).stdout
    except subprocess.TimeoutExpired as exc:
        raise ValueError('正则匹配超时，请使用更简单的表达式。') from exc
    except (OSError, subprocess.CalledProcessError) as exc:
        raise ValueError('无法完成正则匹配。') from exc
    result = json.loads(output)
    if result is None:
        raise ValueError('正则表达式无效。')
    return result


def _display(value, fallback, *, relative=False):
    # A URL snapshot may store the original URL (including its query) as both name
    # and path. Legacy imports can also contain absolute filenames.
    value = value.replace('\\', '/')
    if (value.startswith('/') or '..' in value.split('/') or re.search(r'[:?\x00-\x1f]', value)
            or (not relative and '/' in value)):
        return fallback
    return value or fallback


def _chunk_spans(store, source, text, wanted):
    """Recover positions from ordered substrings, allowing overlap between chunks."""
    rows = store.db.execute('SELECT number,page,text FROM chunks WHERE source_id=? ORDER BY number',
                            (source['id'],))
    cursor, previous_end, previous_page = 0, 0, None
    spans = []
    for number, page, body in rows:
        if page is not None and page != previous_page:
            cursor = previous_end
        start = text.find(body, max(cursor, previous_end - len(body) + 1))
        # Long attachment chunks repeat the provenance header. The preview keeps
        # it once, so locate the continuation only inside that attachment.
        if start < 0 and body.startswith('【附件 ') and '\n' in body:
            title, _, part = body.partition('\n')
            boundary = text.rfind(title + '\n', 0, previous_end + 1)
            if boundary >= 0 and part:
                stop = text.find('\n\n【附件 ', boundary+len(title))
                candidate = text.find(part, max(boundary+len(title)+1, cursor),
                                      stop if stop >= 0 else len(text))
                if candidate >= 0:
                    start, body = candidate, part
        # An imported chunk may fully enclose the preceding one. Only recover
        # an unambiguous match, without moving across a page boundary.
        if start < 0 and body and spans and page is None and previous_page is None:
            candidate = text.find(body)
            if (0 <= candidate < spans[-1][0] and candidate + len(body) > previous_end
                    and text.find(body, candidate + 1) == -1):
                start = candidate
        if start < 0 or not body:
            if wanted == number:
                raise ValueError('片段与正文不一致，请重新索引。')
            continue
        cursor, previous_end, previous_page = start + 1, start + len(body), page
        spans.append((start, previous_end, number, page))
        if number == wanted:
            return spans
    if wanted is not None:
        raise ValueError('找不到指定片段。')
    return spans


def read_source(store, request):
    """offset is zero-based within the document (or selected chunk). Evidence uses document offsets."""
    from library_store import integer_input, library_ids_input, stamp, text_input

    library_id = text_input(request.get('libraryId'), '知识库标识', 128)
    source_id = text_input(request.get('sourceId'), '资料标识', 128)
    if 'libraryIds' in request and library_id not in library_ids_input(request['libraryIds']):
        raise ValueError('此资料不在已选择的知识库中。')
    if any(key in request for key in ('sessionId', 'agentId', 'presetId')):
        scope = store.chat_scope({key: request.get(key) for key in ('sessionId', 'agentId', 'presetId')})
        if library_id not in scope['libraryIds']:
            raise ValueError('此资料不在当前会话的知识库中。')
    source = store.source(source_id, library_id)
    if source['status'] != 'completed':
        raise ValueError('资料尚未就绪。')
    text = source['preview']
    limit = integer_input(request.get('limit', 8000), '读取字符数', 1, 12000)
    context = integer_input(request.get('contextLines', 1), '上下文行数', 0, 10)
    chunk, pattern = request.get('chunk'), request.get('pattern')
    if chunk is not None:
        integer_input(chunk, '片段序号', 1, 8000)
        if pattern is not None:
            raise ValueError('片段序号和正则匹配不能同时指定。')
    if pattern is not None:
        text_input(pattern, '正则表达式', 200)

    name = _display(source['name'], '网页资料' if source['kind'] == 'url' else '知识库资料')
    path = '网页/' + name if source['kind'] == 'url' else _display(source['path'], name, relative=True)
    metadata = {'id': source_id, 'sourceId': source_id, 'name': name, 'path': path,
                'libraryId': library_id, 'kind': source['kind'], 'status': source['status'],
                'chunkCount': source['chunk_count'], 'updatedAt': stamp(source['updated'])}
    locator = {'libraryId': library_id, 'libraryName': _display(store.library(library_id)['name'], '知识库'),
               'sourceId': source_id, 'path': path}
    from kb_privacy import redact_callbacks

    spans = _chunk_spans(store, source, text, chunk)
    text = redact_callbacks(text)
    base, stop = spans[-1][:2] if chunk else (0, len(text))
    offset = integer_input(request.get('offset', 0), '字符偏移', 0, stop - base)
    starts = array('I', [0])
    starts.extend(match.end() for match in re.finditer(r'\r\n?|\n', text))
    results = []
    response = {'source': metadata, 'results': results, 'totalChars': stop - base, 'nextOffset': None}

    def append(start, end, anchor):
        item = {**locator, 'offset': start, 'endOffset': end, 'text': text[start:end],
                'line': bisect_right(starts, anchor), 'startLine': bisect_right(starts, start),
                'endLine': bisect_right(starts, end - 1)}
        # Prefer a chunk covering the actual match, not one covering the preceding context.
        for left, right, number, page in reversed(spans):
            if left <= anchor < right:
                item['chunk'] = number
                if page is not None:
                    item['page'] = page
                break
        results.append(item)
        return item

    if pattern is None:
        start, end = base + offset, min(stop, base + offset + limit)
        if start < end:
            item = append(start, end, start)
            if chunk:
                response['chunk'] = {key: item[key] for key in ('chunk', 'page', 'text') if key in item}
        response['text'] = text[start:end]
        response['nextOffset'] = end - base if end < stop else None
        return response

    total, matches = _grep(text, pattern, offset)
    response['totalMatchingLines'] = total
    remaining = limit
    for index, match_start, match_end in matches:
        left = starts[max(index - context, 0)]
        last = index + context + 1
        right = starts[last] if last < len(starts) else len(text)
        right = left + len(text[left:right].rstrip('\r\n'))
        if len(results) == MAX_MATCH_LINES or (results and right - left > remaining):
            response['nextOffset'] = match_start
            break
        # Keep the hit visible even when a single line exceeds the entire page budget.
        start = max(left, min(match_start - max(0, remaining - (match_end - match_start)) // 2,
                              right - remaining))
        end = min(right, start + remaining)
        item = append(start, end, match_start)
        item.update(matchOffset=match_start, matchEndOffset=match_end)
        remaining -= end - start
    return response


if __name__ == '__main__' and sys.argv[1:] == ['--scan']:
    print(json.dumps(_scan(*json.load(sys.stdin.buffer))))
