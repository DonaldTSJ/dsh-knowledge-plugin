"""Chunking and ranking for the local knowledge worker."""

import hashlib
import heapq
import json
import math
import re
from bisect import bisect_left
from importlib.util import find_spec

QUERY_INSTRUCTION = "Given a search query, retrieve relevant passages that answer the query."
LOCAL_DIMENSIONS = 1024
LOCAL_KINDS = {'local': 1024, 'qwen4': 2560, 'wemm': 1024, 'gemma2': 768}
GGUF_PATHS = {
    'qwen4': ['Qwen3-Embedding-4B-GGUF/Qwen3-Embedding-4B-Q4_K_M.gguf'],
    'wemm': ['WeMM-Embedding-Omni-0.9B-GGUF/language-Q6_K.gguf', 'WeMM-Embedding-Omni-0.9B-GGUF/mmproj.gguf'],
}
KEEP_LOCAL_INPUT = 8192
MAX_CHUNKS = 8_000


def normalize(values):
    import numpy as np

    vector = np.asarray(values, dtype=np.float32)
    if vector.ndim != 1 or not 1 <= vector.size <= 32768 or not np.isfinite(vector).all():
        raise ValueError("The model returned an invalid embedding.")
    norm = np.linalg.norm(vector)
    if norm <= 0 or not np.isfinite(norm):
        raise ValueError("The model returned a zero or invalid embedding.")
    return (vector / norm).astype('<f4', copy=False)


class LocalModel:
    def __init__(self, path):
        self.path = path
        self.tokenizer = None
        self.session = None
        self.empty_cache = None
        self.backend = None
        self.kind = None
        self.gemma = None

    def gemma_runtime(self):
        if self.gemma is None:
            from litert_runtime import Gemma
            self.gemma = Gemma(self.path)
        return self.gemma

    def onnx_available(self):
        return (all((self.path / name).is_file() for name in ('tokenizer.json', 'onnx/model_quantized.onnx'))
                and all(find_spec(name) is not None for name in ('numpy', 'onnxruntime', 'tokenizers')))

    def require_onnx(self):
        if not self.onnx_available():
            raise ValueError('缺少 Qwen 0.6B 模型或依赖。请在「设置 → 嵌入模型 → 模型下载与管理」中安装。')

    def runtime(self, kind, texts=()):
        # GGUF tokenizers differ. Reserve space for prompts and long UTF-8 inputs.
        from gguf_runtime import open_runtime
        size = max((len(text.encode('utf-8')) for text in texts), default=0) + 128
        context = next((n for n in (2048, 4096, 8192, 16384) if size <= n), 16384)
        if self.backend and (kind != self.kind or self.backend.context < context):
            self.close()
        if self.backend is None:
            self.backend = open_runtime(self.path.parent, kind, context)
            self.kind = kind
        return self.backend

    def close(self):
        if self.gemma:
            self.gemma.close()
        if self.backend:
            self.backend.close()
            self.backend = None

    def gguf_identity(self, connection, kind):
        paths = [self.path.parent / name for name in GGUF_PATHS[kind]]
        if not all(p.is_file() for p in paths):
            raise ValueError('缺少模型组件，请在「设置 → 嵌入模型 → 模型下载与管理」中安装。')
        if find_spec('numpy') is None or (kind == 'wemm' and find_spec('PIL') is None):
            raise ValueError('缺少 GGUF 所需的 Python 依赖，请在「模型下载与管理」中检查安装环境。')
        base = self.path.parent / 'runtime/llama-b13171'
        if not any((base / mode / 'llama-server.exe').is_file() for mode in ('vulkan', 'cpu')):
            raise ValueError('缺少 llama.cpp 运行时，请在「模型下载与管理」中安装。')
        signature = json.dumps([(str(p.resolve()), p.stat().st_size, p.stat().st_mtime_ns) for p in paths])
        key = 'gguf:' + kind + ':last-l2-v1:' + signature
        cached = connection.execute('SELECT value FROM metadata WHERE key=?', (key,)).fetchone()
        if cached:
            return cached[0]
        fingerprint = hashlib.sha256((kind + ':llama-b13171:last-l2:rgb-1024:v1').encode())
        for path in paths:
            with path.open('rb') as handle:
                fingerprint.update(hashlib.file_digest(handle, 'sha256').digest())
        identity = kind + ':' + fingerprint.hexdigest()
        if not connection.in_transaction:
            with connection:
                connection.execute('INSERT OR IGNORE INTO metadata VALUES (?,?)', (key, identity))
        return identity

    def get_tokenizer(self):
        if self.tokenizer is None:
            if not (self.path / 'tokenizer.json').is_file():
                raise FileNotFoundError('未安装本地分词器。')
            from tokenizers import Tokenizer

            self.tokenizer = Tokenizer.from_file(str(self.path / 'tokenizer.json'))
        return self.tokenizer

    def load_session(self):
        if self.session is not None:
            return
        self.require_onnx()
        import numpy as np
        import onnxruntime as ort

        options = ort.SessionOptions()
        options.intra_op_num_threads = 4
        options.inter_op_num_threads = 1
        self.session = ort.InferenceSession(
            str(self.path / 'onnx' / 'model_quantized.onnx'),
            sess_options=options,
            providers=['CPUExecutionProvider'],
        )
        self.empty_cache = {
            item.name: np.zeros((1, item.shape[1], 0, item.shape[3]), dtype=np.float32)
            for item in self.session.get_inputs()
            if item.name.startswith('past_key_values.')
        }

    def encode(self, text):
        import numpy as np

        self.load_session()
        tokens = self.get_tokenizer().encode(text).ids
        if not 1 <= len(tokens) <= KEEP_LOCAL_INPUT:
            raise ValueError(f'Embedding input must contain 1 to {KEEP_LOCAL_INPUT} tokens.')
        ids = np.array([tokens], dtype=np.int64)
        result = self.session.run(['last_hidden_state'], {
            'input_ids': ids,
            'attention_mask': np.ones_like(ids),
            'position_ids': np.arange(len(tokens), dtype=np.int64)[None, :],
            **self.empty_cache,
        })[0]
        embedding = normalize(result[0, -1])
        if embedding.size != LOCAL_DIMENSIONS:
            raise ValueError('The local model did not return a 1024-dimensional embedding.')
        return embedding

    def v1_fingerprint(self):
        digest = hashlib.sha256(b'qwen3-embedding-0.6b-q8-last-token-l2-chunk-256-32-v1')
        for file in (self.path / 'onnx' / 'model_quantized.onnx', self.path / 'tokenizer.json'):
            with file.open('rb') as handle:
                digest.update(hashlib.file_digest(handle, 'sha256').digest())
        return digest.hexdigest()

    def identity(self, connection):
        self.require_onnx()
        paths = [self.path / 'onnx' / 'model_quantized.onnx', self.path / 'tokenizer.json']
        signature = json.dumps([(str(p.resolve()), p.stat().st_size, p.stat().st_mtime_ns) for p in paths])
        cached = connection.execute('SELECT value FROM metadata WHERE key=?', ('model:' + signature,)).fetchone()
        if cached:
            return cached[0]
        digest = self.v1_fingerprint()
        if connection.in_transaction:
            return digest
        with connection:
            connection.execute('INSERT OR IGNORE INTO metadata VALUES (?,?)', ('model:' + signature, digest))
            connection.execute('DELETE FROM metadata WHERE key LIKE ? AND key!=?', ('model:%', 'model:' + signature))
        return digest


def embedding_identity(connection, model, provider):
    if provider['kind'] == 'none':
        return None
    if provider['kind'] == 'local':
        return 'local:' + model.identity(connection)
    if provider['kind'] == 'gemma2':
        return model.gemma_runtime().check()
    if provider['kind'] in GGUF_PATHS:
        return model.gguf_identity(connection, provider['kind'])
    fields = [provider.get(key) for key in ('kind', 'baseUrl', 'model', 'dimensions')]
    return 'remote:' + hashlib.sha256(json.dumps(fields, sort_keys=True).encode()).hexdigest()


def encode_texts(model, provider, texts, query=False):
    if provider['kind'] == 'none':
        return [None] * len(texts)
    if provider['kind'] == 'local':
        embeddings = [model.encode(f'Instruct: {QUERY_INSTRUCTION}\nQuery: {text}' if query else text) for text in texts]
    elif provider['kind'] == 'gemma2':
        embeddings = [normalize(v) for v in model.gemma_runtime().encode(texts, query)]
    elif provider['kind'] in GGUF_PATHS:
        embeddings = model.runtime(provider['kind'], texts).encode(texts, query=query) if texts else []
    else:
        from kb_adapters import remote_embed

        embeddings = []
        for start in range(0, len(texts), 32):
            values = remote_embed(texts[start:start + 32], provider)
            embeddings.extend(normalize(value) for value in values)
    dimensions = LOCAL_KINDS.get(provider['kind'], provider.get('dimensions'))
    if len(embeddings) != len(texts) or len({item.size for item in embeddings}) > 1:
        raise ValueError('The model returned an inconsistent embedding batch.')
    if dimensions is not None and any(item.size != dimensions for item in embeddings):
        raise ValueError(f'The model did not return the configured {dimensions} embedding dimensions.')
    return embeddings


def chunk_pages(pages, settings, model):
    size, overlap = settings['chunkSize'], settings['chunkOverlap']
    try:
        tokenizer = model.get_tokenizer()
    except (OSError, ValueError, ImportError, RuntimeError):
        tokenizer = None
    chunks = []
    for page, text in pages:
        text = text.strip()
        if not text:
            continue
        if tokenizer:
            offsets = [offset for offset in tokenizer.encode(text, add_special_tokens=False).offsets
                       if offset[0] < offset[1]]
        else:
            offsets = [match.span() for match in re.finditer(r'[A-Za-z0-9_]+|[^\s]', text)]
        if settings['chunkStrategy'] == 'separator':
            separator = settings['separator'].replace('\\r', '\r').replace('\\n', '\n').replace('\\t', '\t')
            boundaries = {match.end() for match in re.finditer(re.escape(separator), text)}
        else:
            boundaries = {match.end() for match in re.finditer(r'\n\s*\n|\n(?=#{1,6}\s)', text)}

        start = 0
        starts = [offset[0] for offset in offsets]
        preferred = {bisect_left(starts, boundary) for boundary in boundaries}
        while start < len(offsets):
            end = min(start + size, len(offsets))
            if end < len(offsets):
                low = start + max(overlap + 1, size // 2)
                end = next((index for index in range(end, low - 1, -1) if index in preferred), end)
            value = text[offsets[start][0]:offsets[end - 1][1]].strip()
            if value:
                if text.startswith('【附件 '):
                    title = text.partition('\n')[0]
                    if len(title) <= 600 and not value.startswith(title):
                        value = title + '\n' + value
                chunks.append((page, value))
            if len(chunks) > MAX_CHUNKS:
                raise ValueError(f'One source may contain at most {MAX_CHUNKS} chunks.')
            if end == len(offsets):
                break
            start = max(start + 1, end - overlap)
    if not chunks:
        raise ValueError('未找到可索引的文本。请检查解析选项与原文。')
    return chunks


def keyword_terms(query):
    for token in re.findall(r'[^\W_]+', query.lower(), re.UNICODE):
        if re.search(r'[\u3400-\u9fff]', token) and len(token) > 3:
            yield from (token[i:i + 3] for i in range(len(token) - 2))
        else:
            yield token


def candidates(connection, library_id, query, maximum):
    terms = list(dict.fromkeys(keyword_terms(query)))[:40]
    if not terms:
        return []
    longer = [term for term in terms if len(term) >= 3]
    shorter = [term for term in terms if len(term) < 3]
    hits = []
    if longer:
        match = ' OR '.join('"' + term.replace('"', '""') + '"' for term in longer)
        hits = connection.execute('''
            SELECT f.rowid FROM index_fts f JOIN chunks c ON c.id=f.rowid
            JOIN sources s ON s.id=c.source_id
            WHERE index_fts MATCH ? AND s.library_id=? AND s.status='completed'
            ORDER BY bm25(index_fts), f.rowid LIMIT ?
        ''', (match, library_id, maximum)).fetchall()
    row_ids = [row[0] for row in hits]
    if len(row_ids) < maximum and shorter:
        score = ' + '.join('CASE WHEN instr(lower(c.text),?)>0 THEN 1 ELSE 0 END' for _ in shorter)
        short_hits = connection.execute(f'''
            SELECT c.id, {score} AS hits FROM chunks c JOIN sources s ON s.id=c.source_id
            WHERE s.library_id=? AND s.status='completed' AND hits>0 ORDER BY hits DESC,c.id LIMIT ?
        ''', (*shorter, library_id, maximum)).fetchall()
        row_ids.extend(row[0] for row in short_hits if row[0] not in row_ids)
    return row_ids[:maximum]


def exact_candidates(connection, library_id, query, maximum):
    # Preserve punctuation and spaces in attachment titles and cell references.
    if not 3 <= len(query) <= 160 or not re.search(r'\W', query):
        return []
    phrase = '"' + query.replace('"', '""') + '"'
    return [r[0] for r in connection.execute('''
        SELECT f.rowid FROM index_fts f JOIN chunks c ON c.id=f.rowid
        JOIN sources s ON s.id=c.source_id
        WHERE index_fts MATCH ? AND s.library_id=? AND s.status='completed'
        ORDER BY bm25(index_fts), f.rowid LIMIT ?
    ''', (phrase, library_id, maximum))]


def vector_candidates(connection, library, model, query, limit, cache):
    embedding = library['settings']['embedding']
    identity = embedding_identity(connection, model, embedding)
    if not identity:
        return []
    from local_indexes import vector_rows
    rows = vector_rows(connection, library['id'], identity)
    first = next(rows, None)
    if first is None:
        return []
    import numpy as np

    # A chat request can query several local libraries with the very same model.
    # Remote credentials and accounts must never share a cached query vector.
    use_cache = cache is not None and embedding['kind'] in LOCAL_KINDS
    key = (identity, query)
    if use_cache and key in cache:
        vector = cache[key]
    else:
        vector, = encode_texts(model, embedding, [query], query=True)
        if use_cache:
            cache[key] = vector
    from itertools import chain
    rows = (row for row in chain((first,), rows) if len(row[1]) == vector.size * 4)
    return heapq.nlargest(
        limit, ((float(np.dot(vector, np.frombuffer(row[1], dtype='<f4'))), row[0]) for row in rows),
        key=lambda item: (item[0], -item[1]),
    )


def rank_chunks(connection, library, model, query, top_k, *, channels=('keyword', 'vector'),
                vector_query=None, cache=None, diagnostics=False):
    limit = min(top_k * 5, 200)
    keyword_ids = candidates(connection, library['id'], query, limit) if 'keyword' in channels else []
    vector_results = (vector_candidates(connection, library, model, vector_query or query, limit, cache)
                      if 'vector' in channels else [])
    ranked = {}

    exact = exact_candidates(connection, library['id'], query, limit) if 'keyword' in channels else []
    if exact:
        keyword_ids = list(dict.fromkeys(exact + keyword_ids))[:limit]
    for ids in (keyword_ids, exact, [item[1] for item in vector_results]):
        for rank, row_id in enumerate(ids, start=1):
            ranked[row_id] = ranked.get(row_id, 0) + 0.5 / (60 + rank)
    ordered = sorted(ranked, key=lambda row_id: (-ranked[row_id], row_id))[:limit]
    if not ordered:
        return []
    placeholders = ','.join('?' for _ in ordered)
    by_id = {
        row[0]: (row[1], row[2], row[3], row[4], row[5]) for row in connection.execute(f'''
            SELECT c.id,c.number,c.page,c.text,s.id,s.path FROM chunks c
            JOIN sources s ON s.id=c.source_id WHERE c.id IN ({placeholders})
              AND s.library_id=? AND s.status='completed'
        ''', (*ordered, library['id']))
    }
    results = []
    if diagnostics:
        keywords = set(keyword_ids)
        cosines = {row_id: score for score, row_id in vector_results}
    for row_id in ordered:
        if row_id not in by_id:
            continue  # A concurrent reindex or delete invalidated this candidate.
        chunk, page, text, source_id, path = by_id[row_id]
        match = {'path': path, 'sourceId': source_id, 'libraryId': library['id'],
                 'chunk': chunk, 'text': text, 'score': ranked[row_id], 'scoreType': 'rank'}
        if page is not None:
            match['page'] = page
        if diagnostics:
            match.update(keyword=row_id in keywords, cosine=cosines.get(row_id))
        results.append(match)
    return results


def rerank_chunks(settings, query, results):
    issue = None
    if results and settings['rerank']['kind'] != 'none':
        from kb_adapters import rerank

        try:
            reranked = rerank(query, [result['text'] for result in results], settings['rerank'])
            if not reranked:
                raise ValueError('The reranker returned no results.')
            seen = set()
            sorted_results = []
            for offset, score in sorted(reranked, key=lambda item: -item[1]):
                if offset in seen or not 0 <= offset < len(results) or not math.isfinite(score):
                    raise ValueError('The reranker returned an invalid result.')
                seen.add(offset)
                if score >= settings['threshold']:
                    sorted_results.append({**results[offset], 'score': float(score), 'scoreType': 'relevance'})
            results = sorted_results
        except Exception as error:
            issue = f'重排失败，已使用原始召回排序。{error}'
    return results, issue


def library_matches(connection, library, model, query, top_k, *, cache=None):
    results = rank_chunks(connection, library, model, query, top_k, cache=cache)
    results, issue = rerank_chunks(library['settings'], query, results)
    return results[:top_k], issue
