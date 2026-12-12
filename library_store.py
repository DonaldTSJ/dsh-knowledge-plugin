"""Persistent libraries, sources and settings for DSH knowledge."""

import base64
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import mimetypes
import os
from pathlib import Path, PurePosixPath
import sqlite3
import tempfile
import time
from uuid import uuid4
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile

import local_indexes
import picture_index
from picture_text import label_for
from search import LOCAL_KINDS, LocalModel, chunk_pages, embedding_identity, encode_texts, library_matches


SCHEMA = """
CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS groups (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, position INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS libraries (
    id TEXT PRIMARY KEY, name TEXT NOT NULL,
    group_id TEXT REFERENCES groups(id) ON DELETE SET NULL,
    position INTEGER NOT NULL, settings TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS blobs (digest TEXT PRIMARY KEY, content BLOB NOT NULL);
CREATE TABLE IF NOT EXISTS sources (
    id TEXT PRIMARY KEY, library_id TEXT NOT NULL REFERENCES libraries(id) ON DELETE CASCADE,
    name TEXT NOT NULL, path TEXT NOT NULL, kind TEXT NOT NULL, original_path TEXT,
    digest TEXT REFERENCES blobs(digest), status TEXT NOT NULL, error TEXT,
    job_token TEXT, job_pid INTEGER, updated REAL NOT NULL, position INTEGER NOT NULL,
    preview TEXT NOT NULL DEFAULT '', settings_key TEXT
);
CREATE INDEX IF NOT EXISTS sources_by_library ON sources(library_id, path, position);
CREATE TABLE IF NOT EXISTS chunks (
    id INTEGER PRIMARY KEY, source_id TEXT NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
    number INTEGER NOT NULL, page INTEGER, text TEXT NOT NULL, model_key TEXT, embedding BLOB,
    UNIQUE(source_id, number)
);
CREATE VIRTUAL TABLE IF NOT EXISTS index_fts USING fts5(text, tokenize='trigram');
CREATE TRIGGER IF NOT EXISTS index_insert AFTER INSERT ON chunks BEGIN
    INSERT INTO index_fts(rowid, text) VALUES (new.id, new.text);
END;
CREATE TRIGGER IF NOT EXISTS index_delete AFTER DELETE ON chunks BEGIN
    DELETE FROM index_fts WHERE rowid=old.id;
END;
CREATE TABLE IF NOT EXISTS history (
    library_id TEXT NOT NULL REFERENCES libraries(id) ON DELETE CASCADE,
    query TEXT NOT NULL, visited REAL NOT NULL, PRIMARY KEY(library_id,query)
);
CREATE TABLE IF NOT EXISTS scopes (
    type TEXT NOT NULL, owner TEXT NOT NULL, library_ids TEXT NOT NULL,
    PRIMARY KEY(type,owner)
);
"""
DEFAULT_LIBRARY = 'default'
DEFAULT_SETTINGS = {
    'processor': {'kind': 'none'},
    'embedding': {'kind': 'local'},
    'rerank': {'kind': 'none'},
    'topK': 10,
    'threshold': 0.0,
    'chunkStrategy': 'structured',
    'separator': '\\n\\n',
    'chunkSize': 1024,
    'chunkOverlap': 200,
}
LEGACY_SETTINGS = {**DEFAULT_SETTINGS, 'chunkSize': 256, 'chunkOverlap': 32}
MAX_FILE_BYTES = 64 * 1024 * 1024
MAX_TEXT_CHARS = 2_000_000
MAX_BACKUP_BYTES = 2 * 1024 * 1024 * 1024
FILE_TYPES = {
    '.pdf', '.docx', '.doc', '.pptx', '.xlsx', '.xls', '.odt', '.odp', '.ods',
    *picture_index.RASTERS, '.rtf', '.md', '.markdown', '.txt', '.csv', '.html', '.htm', '.epub',
}
PROCESSORS = {'none', 'local-doc', 'open-mineru', 'paddleocr-vl', 'mineru', 'doc2x', 'mistral-ocr'}
PROVIDER_KINDS = {
    'processor': PROCESSORS,
    'embedding': {'none', *LOCAL_KINDS, 'openai', 'remote', 'compatible', 'custom', 'openai-compatible'},
    'rerank': {'none', 'remote', 'jina', 'cohere', 'compatible', 'custom', 'openai-compatible'},
}


def stamp(timestamp):
    return datetime.fromtimestamp(timestamp, tz=timezone.utc).isoformat()


def process_exists(pid):
    if not isinstance(pid, int) or pid <= 0:
        return False
    if os.name == 'nt':
        import ctypes
        from ctypes import wintypes

        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel.GetExitCodeProcess.restype = wintypes.BOOL
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel.OpenProcess(0x1000, False, pid)
        if not handle:
            return ctypes.get_last_error() == 5
        try:
            exit_code = wintypes.DWORD()
            return not kernel.GetExitCodeProcess(handle, ctypes.byref(exit_code)) or exit_code.value == 259
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def json_text(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(',', ':'))


def text_input(value, label, limit=512):
    if not isinstance(value, str) or not value.strip() or len(value) > limit or '\x00' in value:
        raise ValueError(f'{label}必须为非空文本，最多 {limit} 字符。')
    return value.strip()


def integer_input(value, label, minimum, maximum):
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError(f'{label}必须是 {minimum} 到 {maximum} 的整数。')
    return value


def library_ids_input(values):
    if not isinstance(values, list) or len(values) > 100:
        raise ValueError('请选择最多 100 个知识库。')
    return list(dict.fromkeys(text_input(item, '知识库标识', 128) for item in values))


def record_provider(which, provider):
    if isinstance(provider, str):
        provider = {'kind': provider}
    if not isinstance(provider, dict):
        raise ValueError('处理器或模型配置无效。')
    kind = provider.get('kind')
    aliases = {'disabled': 'none', 'default': 'none', 'local-document': 'local-doc', 'paddleocr': 'paddleocr-vl',
               'openaiCompatible': 'openai-compatible', 'mistral': 'mistral-ocr', 'paddleocr_vl': 'paddleocr-vl'}
    kind = aliases.get(kind, kind) if isinstance(kind, str) else None
    if kind not in PROVIDER_KINDS[which]:
        raise ValueError(f'不支持的{which}选项。')
    result = {'kind': kind}
    if which == 'embedding' and kind in LOCAL_KINDS:
        return result
    for field in ('baseUrl', 'apiKeyEnv', 'model'):
        value = provider.get(field)
        if value is not None and value != '':
            result[field] = text_input(value, field, 1024)
    dimensions = provider.get('dimensions')
    if dimensions is not None and dimensions != '':
        result['dimensions'] = integer_input(dimensions, '向量维度', 1, 32768)
    return result


def settings_with(values, previous=DEFAULT_SETTINGS):
    if not isinstance(values, dict):
        raise ValueError('知识库设置必须是对象。')
    updated = {**DEFAULT_SETTINGS, **previous}
    for field in ('processor', 'embedding', 'rerank'):
        if field in values:
            updated[field] = record_provider(field, values[field])
    for field, low, high in (('topK', 1, 50), ('chunkSize', 1, 4096), ('chunkOverlap', 0, 4095)):
        if field in values:
            updated[field] = integer_input(values[field], field, low, high)
    if updated['chunkOverlap'] >= updated['chunkSize']:
        raise ValueError('分块重叠必须小于分块大小。')
    if 'threshold' in values:
        threshold = values['threshold']
        if type(threshold) not in (int, float) or not 0 <= threshold <= 1:
            raise ValueError('相似度阈值必须在 0 到 1 之间。')
        updated['threshold'] = threshold
    if 'chunkStrategy' in values:
        strategy = values['chunkStrategy']
        if strategy not in ('structured', 'separator'):
            raise ValueError('分块策略必须是结构分块或分隔符分块。')
        updated['chunkStrategy'] = strategy
    if 'separator' in values:
        separator = values['separator']
        if not isinstance(separator, str) or len(separator) > 1000 or '\x00' in separator:
            raise ValueError('分隔符无效。')
        updated['separator'] = separator
    if updated['chunkStrategy'] == 'separator' and not updated['separator']:
        raise ValueError('分隔符分块需要提供分隔符。')
    return updated


def source_output(row):
    return {
        'id': row['id'], 'sourceId': row['id'], 'libraryId': row['library_id'],
        'name': row['name'], 'path': row['path'], 'kind': row['kind'],
        'status': row['status'], 'error': row['error'], 'position': row['position'],
        'updatedAt': stamp(row['updated']), 'originalPath': row['original_path'],
        'canDownload': row['digest'] is not None,
        'chunkCount': row['chunk_count'] if 'chunk_count' in row.keys() else 0,
    }


def library_output(row):
    return {
        'id': row['id'], 'name': row['name'], 'groupId': row['group_id'], 'position': row['position'],
        'settings': settings_with(json.loads(row['settings'])),
    }


class LibraryStore:
    def __init__(self, connection, workspace, path, model):
        self.db = connection
        self.workspace = workspace
        self.path = path
        self.model = LocalModel(model)

    def new_settings(self):
        # Only newly created libraries follow the available runtime. Never
        # silently change the identity of an existing vector index.
        if self.model.onnx_available():
            return DEFAULT_SETTINGS
        return {**DEFAULT_SETTINGS, 'embedding': {'kind': 'none'}}

    def initialize(self, legacy=None):
        self.db.executescript(SCHEMA + local_indexes.SCHEMA + picture_index.SCHEMA)
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            columns = {row[1] for row in self.db.execute('PRAGMA table_info(sources)')}
            if 'job_pid' not in columns:
                self.db.execute('ALTER TABLE sources ADD COLUMN job_pid INTEGER')
            fresh = self.db.execute('SELECT 1 FROM metadata WHERE key=?', ('initialized',)).fetchone() is None
            if fresh:
                self.db.execute('INSERT INTO metadata VALUES (?,?)', ('initialized', '2'))
                self.db.execute(
                    'INSERT INTO libraries VALUES (?,?,?,?,?)',
                    (DEFAULT_LIBRARY, '默认知识库', None, 0, json_text(self.new_settings())),
                )
            if fresh and legacy is not None and legacy.is_file() and legacy.resolve() != self.path:
                self.migrate_legacy(legacy)
            active = self.db.execute("SELECT id,job_pid,updated FROM sources WHERE status IN ('reading','embedding')")
            now = time.time()
            abandoned = [(now, row[0]) for row in active
                         if now - row[2] > 15 * 60 or not process_exists(row[1])]
            self.db.executemany("""UPDATE sources SET status='failed',error='处理任务已中断，可以重新索引。',
                job_token=NULL,job_pid=NULL,updated=? WHERE id=?""", abandoned)

    def workspace_path(self, value, label='文件路径'):
        value = text_input(value, label, 32_768)
        result = (self.workspace / value).resolve()
        if result == self.workspace or not result.is_relative_to(self.workspace):
            raise ValueError(f'{label}必须位于当前工作区内。')
        return result

    def read_file(self, value):
        path = self.workspace_path(value)
        if not path.is_file():
            raise ValueError('当前工作区中找不到文件。')
        if path.suffix.lower() not in FILE_TYPES:
            raise ValueError('不支持此文件格式。')
        return path, self.read_bytes(path)

    def read_bytes(self, path):
        before = path.stat()
        if before.st_size > MAX_FILE_BYTES:
            raise ValueError('单个文件不能超过 64 MiB。')
        with path.open('rb') as handle:
            data = handle.read(MAX_FILE_BYTES + 1)
        after = path.stat()
        if (len(data) > MAX_FILE_BYTES or (before.st_mtime_ns, before.st_size, before.st_ino)
                != (after.st_mtime_ns, after.st_size, after.st_ino)):
            raise ValueError('文件在读取时发生变化，请重新导入。')
        return data

    def keep_blob(self, data):
        if data is None:
            return None
        digest = hashlib.sha256(data).hexdigest()
        self.db.execute('INSERT OR IGNORE INTO blobs VALUES (?,?)', (digest, data))
        return digest

    def garbage_collect(self):
        self.db.execute('DELETE FROM blobs WHERE digest NOT IN (SELECT digest FROM sources WHERE digest IS NOT NULL)')

    def migrate_legacy(self, path):
        with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)) as previous:
            tables = {row[0] for row in previous.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if not {'documents', 'chunks', 'index_settings'} <= tables:
                raise ValueError('旧知识库索引无法识别，原文件已保留。')
            old_identity = previous.execute('SELECT fingerprint,dimensions FROM index_settings').fetchone()
            new_identity = self.model.v1_fingerprint() if old_identity else None
            same_model = new_identity is not None and old_identity == (new_identity, 1024)
            stored_key = 'local:' + new_identity if same_model else None
            now = time.time()
            self.db.execute('UPDATE libraries SET settings=? WHERE id=?', (json_text(LEGACY_SETTINGS), DEFAULT_LIBRARY))
            for position, (stored_path, digest) in enumerate(previous.execute(
                    'SELECT path,digest FROM documents ORDER BY path')):
                source_id = uuid4().hex
                raw = None
                try:
                    original_path = self.workspace_path(stored_path)
                    if original_path.is_file():
                        existing = self.read_bytes(original_path)
                        if hashlib.sha256(existing).hexdigest() == digest:
                            raw = existing
                except (ValueError, OSError):
                    pass
                chunks = list(previous.execute(
                    'SELECT number,page,text,embedding FROM chunks WHERE path=? ORDER BY number', (stored_path,)))
                self.db.execute('''INSERT INTO sources
                  (id,library_id,name,path,kind,original_path,digest,status,updated,position,preview,settings_key)
                  VALUES (?,?,?,?,?,?,?,?,?,?,?,?)''', (
                    source_id, DEFAULT_LIBRARY, Path(stored_path).name, stored_path, 'file', stored_path,
                    self.keep_blob(raw), 'completed', now, position,
                    '\n\n'.join(chunk[2] for chunk in chunks), self.index_settings_key(LEGACY_SETTINGS, stored_key),
                ))
                self.db.executemany(
                    'INSERT INTO chunks(source_id,number,page,text,model_key,embedding) VALUES (?,?,?,?,?,?)',
                    [(source_id, number, page, text, stored_key, vector if same_model else None)
                     for number, page, text, vector in chunks],
                )
            self.db.execute('INSERT INTO metadata VALUES (?,?)', ('legacy-migration', str(path)))

    def library(self, identifier=None):
        if identifier is None:
            row = self.db.execute('SELECT * FROM libraries ORDER BY (id=?) DESC,position,id LIMIT 1',
                                  (DEFAULT_LIBRARY,)).fetchone()
        else:
            row = self.db.execute('SELECT * FROM libraries WHERE id=?', (identifier,)).fetchone()
        if row is None:
            raise ValueError('此知识库不存在。')
        return library_output(row)

    def catalog(self, request):
        return {
            'defaultEmbedding': self.new_settings()['embedding']['kind'],
            'libraries': [library_output(row) for row in self.db.execute('SELECT * FROM libraries ORDER BY position,id')],
            'groups': [dict(row) for row in self.db.execute('SELECT * FROM groups ORDER BY position,id')],
        }

    def group(self, identifier):
        row = self.db.execute('SELECT * FROM groups WHERE id=?', (identifier,)).fetchone()
        if row is None:
            raise ValueError('此分组不存在。')
        return dict(row)

    def next_position(self, table):
        return self.db.execute(f'SELECT coalesce(max(position),-1)+1 FROM {table}').fetchone()[0]

    def reorder(self, table, identifier, position=None):
        order = [row[0] for row in self.db.execute(f'SELECT id FROM {table} ORDER BY position,id')]
        if position is not None:
            order.remove(identifier)
            order.insert(min(position, len(order)), identifier)
        self.db.executemany(f'UPDATE {table} SET position=? WHERE id=?', enumerate(order))

    def group_change(self, request):
        action = request['action']
        identifier = request.get('groupId') or request.get('id')
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            if action == 'group_create':
                identifier = uuid4().hex
                self.db.execute('INSERT INTO groups VALUES (?,?,?)', (
                    identifier, text_input(request.get('name'), '分组名称', 128), self.next_position('groups'),
                ))
            else:
                group = self.group(identifier)
                if action == 'group_delete':
                    self.db.execute('DELETE FROM groups WHERE id=?', (identifier,))
                    self.reorder('groups', identifier)
                    return {'deleted': identifier}
                name = text_input(request.get('name', group['name']), '分组名称', 128)
                position = integer_input(request.get('position', group['position']), '分组顺序', 0, 100_000)
                self.db.execute('UPDATE groups SET name=? WHERE id=?', (name, identifier))
                if 'position' in request:
                    self.reorder('groups', identifier, position)
        return {'group': self.group(identifier)}

    def library_change(self, request):
        action = request['action']
        identifier = request.get('libraryId') or request.get('id')
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            if action == 'library_create':
                identifier = uuid4().hex
                group_id = request.get('groupId') or None
                if group_id:
                    self.group(group_id)
                self.db.execute('INSERT INTO libraries VALUES (?,?,?,?,?)', (
                    identifier, text_input(request.get('name'), '知识库名称', 128), group_id,
                    self.next_position('libraries'), json_text(settings_with(request.get('settings', {}), self.new_settings())),
                ))
            else:
                library = self.library(identifier)
                identifier = library['id']
                if action == 'library_delete':
                    self.db.execute('DELETE FROM libraries WHERE id=?', (identifier,))
                    if self.db.execute('SELECT 1 FROM libraries LIMIT 1').fetchone() is None:
                        self.db.execute('INSERT INTO libraries VALUES (?,?,?,?,?)', (
                            DEFAULT_LIBRARY, '默认知识库', None, 0, json_text(self.new_settings())))
                    self.reorder('libraries', identifier)
                    self.garbage_collect()
                    return {'deleted': identifier}
                name = text_input(request.get('name', library['name']), '知识库名称', 128)
                group_id = request.get('groupId', library['groupId']) or None
                if group_id:
                    self.group(group_id)
                position = integer_input(request.get('position', library['position']), '知识库顺序', 0, 100_000)
                values = request.get('settings', {})
                settings = settings_with(values, self.new_settings() if request.get('reset') else library['settings'])
                old_provider = {k: v for k, v in library['settings']['embedding'].items() if k != 'apiKeyEnv'}
                new_provider = {k: v for k, v in settings['embedding'].items() if k != 'apiKeyEnv'}
                if (new_provider != old_provider and new_provider['kind'] in LOCAL_KINDS
                        and old_provider['kind'] in (*LOCAL_KINDS, 'none')):
                    target = new_provider['kind']
                    identity = embedding_identity(self.db, self.model, new_provider)
                    if not local_indexes.status(self.db, identifier, target, identity)['ready']:
                        raise ValueError('请先完成目标模型的索引准备，原模型仍然可用。')
                elif (old_provider['kind'] != 'none' and new_provider != old_provider
                        and self.db.execute('''SELECT 1 FROM chunks c JOIN sources s ON c.source_id = s.id
                            WHERE s.library_id=? AND c.embedding IS NOT NULL LIMIT 1''', (identifier,)).fetchone()):
                    raise ValueError('已有向量的知识库需要恢复为新库才能更换嵌入模型。')
                self.db.execute('UPDATE libraries SET name=?,group_id=?,settings=? WHERE id=?',
                                (name, group_id, json_text(settings), identifier))
                if 'position' in request:
                    self.reorder('libraries', identifier, position)
        return {'library': self.library(identifier)}

    def list_sources(self, request):
        library_id = self.library(request.get('libraryId'))['id']
        rows = self.db.execute('''SELECT s.*, (SELECT count(*) FROM chunks c WHERE c.source_id=s.id) chunk_count
            FROM sources s WHERE s.library_id=? ORDER BY s.position,s.id''', (library_id,))
        return {'sources': [source_output(row) for row in rows]}

    def source(self, identifier, library_id=None):
        scope = (identifier,) if library_id is None else (identifier, library_id)
        where = 's.id=?' if library_id is None else 's.id=? AND s.library_id=?'
        row = self.db.execute(f'''SELECT s.*,(SELECT count(*) FROM chunks c WHERE c.source_id=s.id) chunk_count
            FROM sources s WHERE {where}''', scope).fetchone()
        if row is None:
            raise ValueError('此资料在指定知识库中不存在。')
        return row

    def source_get(self, request):
        source = self.source(request.get('sourceId'), request.get('libraryId'))
        if 'libraryIds' in request and source['library_id'] not in request['libraryIds']:
            raise ValueError('此资料不在已选择的知识库中。')
        chunks = []
        for number, page, text in self.db.execute(
                'SELECT number,page,text FROM chunks WHERE source_id=? ORDER BY number', (source['id'],)):
            entry = {'chunk': number, 'text': text}
            if page is not None:
                entry['page'] = page
            chunks.append(entry)
        pictures = []
        if source['status'] == 'completed':
            pictures = [dict(row) for row in self.db.execute(
                """SELECT ordinal AS picture,location,width,height FROM pictures
                    WHERE source_id=? ORDER BY ordinal""", (source['id'],))]
        return {'source': source_output(source), 'text': source['preview'], 'chunks': chunks, 'pictures': pictures}

    def source_download(self, request):
        source = self.source(request.get('sourceId'), request.get('libraryId'))
        if 'libraryIds' in request and source['library_id'] not in request['libraryIds']:
            raise ValueError('此资料不在已选择的知识库中。')
        if not source['digest']:
            raise ValueError('未保留此资料的原件。')
        data = self.db.execute('SELECT content FROM blobs WHERE digest=?', (source['digest'],)).fetchone()[0]
        name = source['name']
        return {'name': name, 'mimeType': mimetypes.guess_type(name)[0] or 'application/octet-stream',
                'data': base64.b64encode(data).decode('ascii')}

    def index_settings_key(self, settings, identity):
        index_settings = {field: settings[field] for field in (
            'processor', 'chunkStrategy', 'separator', 'chunkSize', 'chunkOverlap'
        )}
        index_settings['modelKey'] = identity
        return hashlib.sha256(json_text(index_settings).encode()).hexdigest()

    def source_path(self, value):
        value = text_input(value, '资料相对路径', 2048).replace('\\', '/')
        path = PurePosixPath(value)
        if path.is_absolute() or ':' in value or '..' in path.parts or not path.name:
            raise ValueError('资料路径必须为相对路径。')
        return path.as_posix()

    def same_split(self, row, library, settings_key):
        if row['settings_key'] == settings_key:
            return True
        settings = library['settings']
        if settings['embedding']['kind'] not in LOCAL_KINDS:
            return False
        # Switching among prepared local models never changes a source's chunk boundaries.
        if row['kind'] == 'file' and PurePosixPath(row['path']).suffix.lower() in picture_index.RASTERS:
            return True
        old = self.db.execute('SELECT model_key FROM chunks WHERE source_id=? LIMIT 1', (row['id'],)).fetchone()
        return bool(old and row['settings_key'] == self.index_settings_key(settings, old[0]))

    def begin_source(self, library, attributes, content, conflict, settings_key):
        name, path, kind, original_path = attributes
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            digest = self.keep_blob(content)
            matches = self.db.execute('''SELECT * FROM sources WHERE library_id=? AND path=?
                ORDER BY position DESC,updated DESC,id''', (library['id'], path)).fetchall()
            for row in matches:
                if (row['digest'] == digest and row['status'] == 'completed'
                        and self.same_split(row, library, settings_key)):
                    count = self.db.execute('SELECT count(*) FROM chunks WHERE source_id=?', (row['id'],)).fetchone()[0]
                    return {'path': path, 'chunks': count, 'unchanged': True, 'sourceId': row['id']}, None
            if any(row['status'] in ('reading', 'embedding') for row in matches):
                raise ValueError('此资料正在处理中。')
            identifier, job = uuid4().hex, uuid4().hex
            position = self.db.execute('SELECT coalesce(max(position),-1)+1 FROM sources WHERE library_id=?',
                                       (library['id'],)).fetchone()[0]
            self.db.execute('''INSERT INTO sources
              (id,library_id,name,path,kind,original_path,digest,status,job_token,job_pid,updated,position)
              VALUES (?,?,?,?,?,?,?,?,?,?,?,?)''', (
                identifier, library['id'], name, path, kind, original_path, digest, 'reading', job,
                os.getpid(), time.time(), position,
            ))
        replaced = [row['id'] for row in matches] if conflict == 'replace' else []
        return None, (identifier, job, replaced)

    def notify_job(self, source_id, token, status):
        with self.db:
            updated = self.db.execute('UPDATE sources SET status=?,updated=? WHERE id=? AND job_token=?',
                                      (status, time.time(), source_id, token)).rowcount
        if not updated:
            raise ValueError('处理任务已取消。')

    def decode_pages(self, source, content, settings):
        if source['kind'] != 'file' or content is None:
            text = content.decode('utf-8') if content is not None else source['preview']
            return [(None, text)]
        from kb_adapters import parse_document

        file_name = Path(source['path'])
        if file_name.suffix.lower() not in FILE_TYPES:
            file_name = Path(source['name'])
        return list(parse_document(file_name, content, settings['processor']))

    def process_source(self, library, source_id, job, content, identity, settings_key, replaced=()):
        settings = library['settings']
        source = self.source(source_id, library['id'])
        try:
            ext = PurePosixPath(source['path']).suffix.lower() if source['kind'] == 'file' else ''
            standalone = ext in picture_index.RASTERS
            visual = settings['embedding']['kind'] == 'wemm' and ext in picture_index.PICTURE_FILES
            if standalone:
                picture_index.rgb_image(content)
                pages = []
            else:
                pages = self.decode_pages(source, content, settings)
            if sum(len(text) for _, text in pages) > MAX_TEXT_CHARS:
                raise ValueError('解析后的正文超过 200 万字符。')
            self.notify_job(source_id, job, 'embedding')
            scan = picture_index.picture_batch(self.db, self.model, identity, content, ext,
                heartbeat=lambda: self.notify_job(source_id, job, 'embedding')) if visual else None
            has_text = any(text.strip() for _, text in pages)
            chunks = [] if not has_text and (standalone or (scan and scan[1])) else chunk_pages(pages, settings, self.model)
            old_vectors = {}
            if identity and chunks:
                # Only read reusable vectors for texts in this upload, not the entire vector index.
                self.db.execute('CREATE TEMP TABLE IF NOT EXISTS input_texts(t TEXT PRIMARY KEY)')
                with self.db:
                    self.db.execute('DELETE FROM input_texts')
                    self.db.executemany('INSERT OR IGNORE INTO input_texts VALUES (?)', ((text,) for _, text in chunks))
                old_vectors = dict(self.db.execute("""
                    SELECT c.text,CASE WHEN c.model_key=? THEN c.embedding ELSE e.embedding END AS v
                    FROM chunks c JOIN sources s ON s.id=c.source_id JOIN input_texts i ON i.t=c.text
                    LEFT JOIN extra_embeddings e ON e.chunk_id=c.id AND e.model_key=?
                    WHERE s.library_id=? AND v IS NOT NULL
                """, (identity, identity, library['id'])))
            missing = [text for text in dict.fromkeys(text for _, text in chunks) if text not in old_vectors]
            for start in range(0, len(missing), 32):
                self.notify_job(source_id, job, 'embedding')
                batch = missing[start:start + 32]
                vectors = encode_texts(self.model, settings['embedding'], batch)
                old_vectors.update((text, None if vector is None else vector.tobytes())
                                   for text, vector in zip(batch, vectors, strict=True))
            lengths = {len(old_vectors[text]) for _, text in chunks if old_vectors[text] is not None}
            if len(lengths) > 1:
                raise ValueError('嵌入模型维度不一致，请更换索引。')
            with self.db:
                self.db.execute('BEGIN IMMEDIATE')
                if self.library(library['id'])['settings']['embedding'] != settings['embedding']:
                    raise ValueError('入库期间嵌入模型已变更，请重试。')
                changed = self.db.execute('''UPDATE sources SET status='completed',error=NULL,job_token=NULL,job_pid=NULL,
                    updated=?,preview=?,settings_key=? WHERE id=? AND job_token=?''',
                    (time.time(), '\n\n'.join(text for _, text in pages), settings_key, source_id, job)).rowcount
                if not changed:
                    raise ValueError('处理任务已取消。')
                if lengths:
                    for row in self.db.execute('''SELECT DISTINCT length(c.embedding) FROM chunks c
                        JOIN sources s ON c.source_id=s.id
                        WHERE s.library_id=? AND c.model_key=? AND c.embedding IS NOT NULL''',
                        (library['id'], identity)):
                        if row[0] not in lengths:
                            raise ValueError('嵌入模型返回维度与现有索引不一致。')
                self.db.execute('DELETE FROM chunks WHERE source_id=?', (source_id,))
                self.db.executemany('''INSERT INTO chunks
                    (source_id,number,page,text,model_key,embedding) VALUES (?,?,?,?,?,?)''', [
                    (source_id, number, page, text, identity, old_vectors[text])
                    for number, (page, text) in enumerate(chunks, start=1)
                ])
                if scan is not None:
                    picture_index.write_scan(self.db, source_id, identity, scan)
                self.db.executemany('DELETE FROM sources WHERE id=? AND library_id=? AND job_token IS NULL',
                                    ((item, library['id']) for item in replaced))
                if replaced:
                    self.garbage_collect()
        except Exception as error:
            with self.db:
                self.db.execute('''UPDATE sources SET status='failed',error=?,job_token=NULL,job_pid=NULL,updated=?
                    WHERE id=? AND job_token=?''', (str(error), time.time(), source_id, job))
            raise
        return {'path': source['path'], 'sourceId': source_id, 'chunks': len(chunks), 'unchanged': False,
                'source': source_output(self.source(source_id))}

    def add_source(self, request):
        library = self.library(request.get('libraryId'))
        action = request['action']
        conflict = request.get('conflict', 'keep')
        if conflict not in ('keep', 'replace'):
            raise ValueError('同名资料处理必须为保留全部或替换。')
        if action == 'import':
            file, content = self.read_file(request.get('path'))
            original_path = file.relative_to(self.workspace).as_posix()
            display = request.get('relativePath') or request.get('name') or original_path
            path = self.source_path(display)
            name, kind = PurePosixPath(path).name, 'file'
        elif action == 'note_import':
            name, kind, original_path = text_input(request.get('name'), '笔记名称', 128), 'note', None
            path = self.source_path('笔记/' + name)
            content = text_input(request.get('text'), '笔记正文', MAX_TEXT_CHARS).encode()
        else:
            from kb_adapters import fetch_web

            path = text_input(request.get('url'), '网页地址', 2048)
            title, text = fetch_web(path)
            name, kind, original_path = (title or path)[:200], 'url', path
            content = text_input(text, '网页正文', MAX_TEXT_CHARS).encode()
        settings = library['settings']
        identity = embedding_identity(self.db, self.model, settings['embedding'])
        settings_key = self.index_settings_key(settings, identity)
        existing, job = self.begin_source(library, (name, path, kind, original_path), content, conflict, settings_key)
        if existing:
            return existing
        identifier, token, replaced = job
        return self.process_source(library, identifier, token, content, identity, settings_key, replaced)

    def directory_import(self, request):
        directory = self.workspace_path(request.get('path'), '目录路径')
        if not directory.is_dir():
            raise ValueError('当前工作区中找不到目录。')
        files = []
        for root, folders, names in os.walk(directory, followlinks=False):
            folders[:] = sorted(name for name in folders if not name.startswith('.'))
            for name in sorted(names):
                file = Path(root) / name
                if file.suffix.lower() in FILE_TYPES:
                    files.append(file)
                if len(files) > 5_000:
                    raise ValueError('每批目录导入最多 5000 份资料。')
        outcomes = []
        for file in files:
            relative_path = file.relative_to(directory.parent).as_posix()
            try:
                outcomes.append(self.add_source({
                    **request, 'action': 'import', 'path': str(file), 'relativePath': relative_path,
                }))
            except (OSError, ValueError) as error:
                outcomes.append({'path': relative_path, 'error': str(error)})
        return {'results': outcomes}

    def selected_sources(self, request, library_id):
        identifiers = request.get('sourceIds') or ([request['sourceId']] if request.get('sourceId') else None)
        if identifiers is None:
            if request.get('action') in ('source_delete', 'source_cancel'):
                raise ValueError('请先选择要处理的资料。')
            identifiers = [row[0] for row in self.db.execute(
                'SELECT id FROM sources WHERE library_id=? ORDER BY position,id', (library_id,))]
        if not isinstance(identifiers, list) or len(identifiers) > 5000:
            raise ValueError('资料选择无效。')
        return [self.source(key, library_id) for key in dict.fromkeys(identifiers)]

    def reindex_source(self, library, source, identity, settings_key):
        job = uuid4().hex
        with self.db:
            self.db.execute('''UPDATE sources SET status='reading',error=NULL,job_token=?,job_pid=?,updated=?
                WHERE id=? AND library_id=?''', (job, os.getpid(), time.time(), source['id'], library['id']))
        row = self.db.execute('SELECT content FROM blobs WHERE digest=?', (source['digest'],)).fetchone()
        content = row[0] if row else None
        return self.process_source(library, source['id'], job, content, identity, settings_key)

    def source_change(self, request):
        library = self.library(request.get('libraryId'))
        sources = self.selected_sources(request, library['id'])
        action = request['action']
        if action == 'source_delete':
            with self.db:
                self.db.executemany('DELETE FROM sources WHERE id=? AND library_id=?',
                                    [(row['id'], library['id']) for row in sources])
                self.garbage_collect()
            return {'deleted': [row['id'] for row in sources]}
        if action == 'source_cancel':
            with self.db:
                self.db.executemany('''UPDATE sources SET status='canceled',job_token=NULL,job_pid=NULL,updated=?
                    WHERE id=? AND library_id=? AND status IN ('reading','embedding')''',
                    [(time.time(), row['id'], library['id']) for row in sources])
            return {'sources': [source_output(self.source(row['id'])) for row in sources]}
        if action == 'source_rename':
            if len(sources) != 1:
                raise ValueError('重命名时请选择一份资料。')
            name = text_input(request.get('name'), '资料名称', 200)
            with self.db:
                self.db.execute('UPDATE sources SET name=?,updated=? WHERE id=?',
                                (name, time.time(), sources[0]['id']))
            return {'source': source_output(self.source(sources[0]['id']))}
        identity = embedding_identity(self.db, self.model, library['settings']['embedding'])
        settings_key = self.index_settings_key(library['settings'], identity)
        outcomes = []
        for source in sources:
            try:
                outcomes.append(self.reindex_source(library, source, identity, settings_key))
            except Exception as error:
                outcomes.append({'path': source['path'], 'sourceId': source['id'], 'error': str(error)})
        return {'results': outcomes, 'sources': [source_output(self.source(row['id'])) for row in sources]}

    def model_index(self, request):
        library = self.library(request.get('libraryId'))
        return local_indexes.prepare(self, library, request.get('kind'), build=request['action'] == 'model_prepare')

    def picture_preview(self, request):
        lib = text_input(request.get('libraryId'), '知识库', 128)
        source = text_input(request.get('sourceId'), '资料', 128)
        ordinal = integer_input(request.get('picture'), '原图序号', 1, picture_index.MAX_IMAGES)
        return picture_index.preview(self.db, lib, source, ordinal, request.get('detail') is True,
                                     request.get('original') is True)

    def test_library(self, library, request):
        # Owner-only Recall tab override. Chat, tool invocations and stored settings never inherit it.
        target = request.get('testModel')
        if target is None:
            return library
        if not isinstance(target, str) or target not in LOCAL_KINDS:
            raise ValueError('测试模型仅限本地选项。')
        info = local_indexes.prepare(self, library, target)
        if not info['ready']:
            raise ValueError('请先在设置中为此模型准备索引。')
        settings = {**library['settings'], 'embedding': {'kind': target}}
        return {**library, 'settings': settings}

    def picture_recall(self, request):
        library = self.library(text_input(request.get('libraryId'), '知识库', 128))
        library = self.test_library(library, request)
        provider = library['settings']['embedding']
        if provider['kind'] != 'wemm':
            raise ValueError('请先在当前库的设置中选择 WeMM 并保存，才能搜图。')
        identity = embedding_identity(self.db, self.model, provider)
        limit = integer_input(request.get('topK', library['settings']['topK']), 'Top K', 1, 50)
        payload = request.get('image')
        if payload is not None:
            if not isinstance(payload, str) or len(payload) > 8 * 1024 * 1024:
                raise ValueError('查询图片最大 6 MiB。')
            raw = base64.b64decode(payload, validate=True)
            picture_index.rgb_image(raw)
            vector, = self.model.runtime('wemm').encode_images([raw])
        else:
            query = text_input(request.get('query'), '图片描述', 2000)
            vector, = encode_texts(self.model, provider, [query], query=True)
        label = query if payload is None and request.get('matchText', True) is not False else None
        hits = picture_index.image_hits(self.db, library, identity, vector, limit, with_locations=True, query=label)
        return {'results': hits, 'mode': 'similar' if payload else 'pictures'}

    def recall(self, request):
        query = text_input(request.get('query'), '查询', 2000)
        ids = request.get('libraryIds')
        if ids is None:
            ids = [self.library(request.get('libraryId'))['id']]
        if not isinstance(ids, list) or len(ids) > 100:
            raise ValueError('知识库范围无效。')
        if not ids:
            return {'query': query, 'results': []}
        libraries = [self.test_library(self.library(value), request) for value in dict.fromkeys(ids)]
        top_k = integer_input(request.get('topK', libraries[0]['settings']['topK']), 'Top K', 1, 50)
        combined, issues, cache = [], [], {}
        for library in libraries:
            hits, issue = library_matches(self.db, library, self.model, query, top_k, cache=cache)
            combined.extend((position, row) for position, row in enumerate(hits))
            if issue:
                issues.append(issue)
        combined.sort(key=lambda item: (item[0], -item[1]['score'], item[1]['libraryId'], item[1]['sourceId']))
        if request.get('recordHistory', True):
            with self.db:
                for library in libraries:
                    self.db.execute('INSERT OR REPLACE INTO history VALUES (?,?,?)',
                                    (library['id'], query, time.time()))
                    self.db.execute('''DELETE FROM history WHERE library_id=? AND query NOT IN
                        (SELECT query FROM history WHERE library_id=? ORDER BY visited DESC,query LIMIT 5)''',
                        (library['id'], library['id']))
        result = {'query': query, 'results': [row for _, row in combined[:top_k]]}
        # An exact diagram label should be discoverable even in the panel's default
        # text mode. Keep matches separate, without reducing the text budget.
        if len(libraries) == 1 and libraries[0]['settings']['embedding']['kind'] == 'wemm' and label_for(query):
            library = libraries[0]
            provider = library['settings']['embedding']
            identity = embedding_identity(self.db, self.model, provider)
            vector = cache.get((identity, query))
            if vector is None:
                vector, = encode_texts(self.model, provider, [query], query=True)
            result['pictures'] = picture_index.image_hits(
                self.db, library, identity, vector, min(6, top_k), with_locations=True,
                query=query, matched_only=True)
        if issues:
            result['warnings'] = issues
        return result

    def history(self, request):
        library_id = self.library(request.get('libraryId'))['id']
        with self.db:
            if request['action'] == 'history_delete':
                self.db.execute('DELETE FROM history WHERE library_id=? AND query=?',
                                (library_id, text_input(request.get('query'), '查询', 2000)))
            if request['action'] == 'history_clear':
                self.db.execute('DELETE FROM history WHERE library_id=?', (library_id,))
        return {'history': [{'id': row[0], 'query': row[0], 'time': stamp(row[1])}
                            for row in self.db.execute('SELECT query,visited FROM history WHERE library_id=? '
                                                       'ORDER BY visited DESC,query', (library_id,))]}

    def scope(self, request):
        kind, owner = request.get('type'), text_input(request.get('id'), '范围标识', 512)
        if kind not in ('agent', 'session'):
            raise ValueError('范围类型无效。')
        if request['action'] == 'scope_set':
            values = library_ids_input(request.get('libraryIds'))
            library_ids = [self.library(key)['id'] for key in values]
            with self.db:
                self.db.execute('INSERT OR REPLACE INTO scopes VALUES (?,?,?)', (kind, owner, json_text(library_ids)))
        row = self.db.execute('SELECT library_ids FROM scopes WHERE type=? AND owner=?', (kind, owner)).fetchone()
        visible = {row[0] for row in self.db.execute('SELECT id FROM libraries')}
        ids = [key for key in json.loads(row[0]) if key in visible] if row else []
        return {'type': kind, 'id': owner, 'libraryIds': ids, 'bound': row is not None, 'exists': row is not None}

    def chat_scope(self, request):
        """Read or replace a selection atomically. An explicit [] suppresses inheritance."""
        session = text_input(request.get('sessionId'), '会话标识')
        agents = [request.get('agentId') or session, request.get('presetId')]
        inherit = request.get('inherit', False)
        if not isinstance(inherit, bool) or (inherit and 'libraryIds' in request):
            raise ValueError('请单独选择继承 Agent 范围或指定知识库。')
        with self.db:
            self.db.execute('BEGIN IMMEDIATE' if inherit or 'libraryIds' in request else 'BEGIN')
            allowed = {row[0] for row in self.db.execute('SELECT id FROM libraries')}
            inherited = None
            for owner in agents:
                if owner is None:
                    continue
                grant = self.scope({'action': 'scope_get', 'type': 'agent', 'id': owner})
                if grant['bound']:
                    allowed.intersection_update(grant['libraryIds'])
                    if inherited is None:
                        inherited = grant['libraryIds']

            if inherit:
                self.db.execute("DELETE FROM scopes WHERE type='session' AND owner=?", (session,))
            elif 'libraryIds' in request:
                ids = library_ids_input(request['libraryIds'])
                if not allowed.issuperset(ids):
                    raise ValueError('所选知识库已删除或超出 Agent 可访问的范围。')
                self.db.execute("INSERT OR REPLACE INTO scopes VALUES ('session',?,?)", (session, json_text(ids)))

            selected = self.scope({'action': 'scope_get', 'type': 'session', 'id': session})
            ids = selected['libraryIds'] if selected['bound'] else inherited or []
            result = {'libraryIds': [key for key in ids if key in allowed],
                      'bound': selected['bound'], 'restricted': inherited is not None}
            if request.get('catalog'):
                counts = dict(self.db.execute(
                    "SELECT library_id,count(*) FROM sources WHERE status='completed' GROUP BY library_id"))
                result['libraries'] = [{**item, 'sourceCount': counts.get(item['id'], 0)}
                                       for item in self.catalog({})['libraries'] if item['id'] in allowed]
            return result

    def chat_retrieve(self, request):
        from chat_retrieval import retrieve

        query = text_input(request.get('query'), '查询', 2000)
        previous = request.get('history', [])
        if not isinstance(previous, list) or len(previous) > 3:
            raise ValueError('最多提供最近三个用户问题。')
        history = [text_input(item, '历史问题', 2000) for item in previous]
        ids = library_ids_input(request['libraryIds']) if 'libraryIds' in request else None
        if any(field in request for field in ('sessionId', 'agentId', 'presetId')):
            # Never pass write fields to the scope lookup, even if the caller supplied them.
            scope = self.chat_scope({key: request.get(key) for key in ('sessionId', 'agentId', 'presetId')})
            ids = [key for key in scope['libraryIds'] if ids is None or key in ids]
        libraries = [self.library(key) for key in ids or []]
        default_top_k = min(50, max(len(libraries), max((item['settings']['topK'] for item in libraries), default=10)))
        top_k = integer_input(request.get('topK', default_top_k), 'Top K', 1, 50)
        pictures = request.get('pictures')
        if pictures is not None and not isinstance(pictures, bool):
            raise ValueError('图片检索开关无效。')
        return {**retrieve(self.db, libraries, self.model, query, history, top_k, pins=request.get('pins', []),
                           pictures=pictures),
                'libraryIds': ids or []}

    def chat_read(self, request):
        from chat_reader import read_source

        return read_source(self, request)

    def library_restore(self, request):
        library = self.library(request.get('libraryId'))
        settings = settings_with(request.get('settings', {}), library['settings'])
        identifier = uuid4().hex
        should_rebuild = any(settings[field] != library['settings'][field] for field in (
            'embedding', 'processor', 'chunkSize', 'chunkOverlap', 'chunkStrategy', 'separator',
        ))
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            self.db.execute('INSERT INTO libraries VALUES (?,?,?,?,?)', (
                identifier, text_input(request.get('name') or library['name'] + '（恢复）', '知识库名称', 128),
                library['groupId'], self.next_position('libraries'), json_text(settings),
            ))
            source_ids = {}
            rows = self.db.execute('SELECT * FROM sources WHERE library_id=? ORDER BY position,id',
                                   (library['id'],)).fetchall()
            for row in rows:
                source_ids[row['id']] = uuid4().hex
                self.copy_source(row, source_ids[row['id']], identifier, self.db, should_rebuild)
        outcomes = []
        if should_rebuild and source_ids:
            outcomes = self.source_change({'action': 'source_reindex', 'libraryId': identifier})['results']
        return {'library': self.library(identifier), 'results': outcomes, 'sourceCount': len(source_ids)}

    def copy_source(self, row, identifier, library_id, origin_db, rebuild=False):
        ready = row['status'] == 'completed' and not rebuild
        status = 'completed' if ready else 'failed'
        error = row['error'] or (None if ready else '资料需要重新索引。')
        self.db.execute('''INSERT INTO sources
           (id,library_id,name,path,kind,original_path,digest,status,error,updated,position,preview,settings_key)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)''', (
            identifier, library_id, row['name'], row['path'], row['kind'], row['original_path'], row['digest'],
            status, error, row['updated'], row['position'], row['preview'], row['settings_key'] if ready else None,
        ))
        if ready:
            self.db.executemany('''INSERT INTO chunks (source_id,number,page,text,model_key,embedding)
                 VALUES (?,?,?,?,?,?)''', [(identifier, *chunk) for chunk in origin_db.execute(
                    'SELECT number,page,text,model_key,embedding FROM chunks WHERE source_id=? ORDER BY number',
                    (row['id'],),
                )])

            tables = {r[0] for r in origin_db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if 'extra_embeddings' in tables:
                extras = origin_db.execute("""SELECT c.number,e.model_key,e.embedding
                    FROM chunks c JOIN extra_embeddings e ON e.chunk_id=c.id WHERE c.source_id=?""", (row['id'],))
                self.db.executemany("""INSERT INTO extra_embeddings
                    SELECT id,?,? FROM chunks WHERE source_id=? AND number=?""",
                    ((key, vector, identifier, number) for number, key, vector in extras))
            if {'image_scans', 'pictures'} <= tables:
                scan = origin_db.execute('SELECT model_key,skipped FROM image_scans WHERE source_id=?',
                                         (row['id'],)).fetchone()
                if scan:
                    pictures = origin_db.execute("""SELECT ordinal,member,location,digest,width,height,embedding
                        FROM pictures WHERE source_id=?""", (row['id'],)).fetchall()
                    labels = []
                    if 'picture_text' in tables:
                        labels = origin_db.execute("""SELECT ordinal,caption,revision,lines,search_text
                            FROM picture_text WHERE source_id=?""", (row['id'],)).fetchall()
                    picture_index.write_scan(self.db, identifier, scan[0], (scan[1], pictures, labels))

    def backup_export(self, request):
        now = datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')
        default = f'.dsh-knowledge/backups/knowledge-{now}-{uuid4().hex[:6]}.zip'
        target = self.workspace_path(request.get('path') or default, '备份文件')
        if target.suffix.lower() != '.zip':
            raise ValueError('备份文件必须使用 .zip 扩展名。')
        if target.exists() and not request.get('overwrite'):
            raise ValueError('备份文件已存在。')
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='kb-backup-', dir=target.parent) as temporary:
            folder = Path(temporary)
            database = folder / 'library.sqlite'
            with closing(sqlite3.connect(database)) as copy:
                self.db.backup(copy)
            with ZipFile(folder / 'backup.zip', 'w', ZIP_DEFLATED) as archive:
                archive.writestr('manifest.json', json_text({'format': 'dsh-knowledge-backup', 'version': 2}))
                archive.write(database, 'library.sqlite')
            if request.get('overwrite'):
                os.replace(folder / 'backup.zip', target)
            else:
                os.link(folder / 'backup.zip', target)
        return {'path': target.relative_to(self.workspace).as_posix(), 'bytes': target.stat().st_size}

    def backup_restore(self, request):
        target = self.workspace_path(request.get('path'), '备份文件')
        with tempfile.TemporaryDirectory(prefix='kb-restore-', dir=self.path.parent) as temporary:
            database = Path(temporary) / 'library.sqlite'
            try:
                with ZipFile(target) as archive:
                    manifest_info = archive.getinfo('manifest.json')
                    database_info = archive.getinfo('library.sqlite')
                    if manifest_info.file_size > 4096 or database_info.file_size > MAX_BACKUP_BYTES:
                        raise ValueError('备份文件超过限制。')
                    metadata = json.loads(archive.read(manifest_info))
                    if metadata != {'format': 'dsh-knowledge-backup', 'version': 2}:
                        raise ValueError('备份格式无法识别。')
                    with archive.open(database_info) as reader, database.open('xb') as output:
                        remaining = MAX_BACKUP_BYTES
                        while block := reader.read(1024 * 1024):
                            remaining -= len(block)
                            if remaining < 0:
                                raise ValueError('备份文件超过限制。')
                            output.write(block)
            except (BadZipFile, KeyError, OSError) as error:
                raise ValueError('无法读取知识库备份。') from error
            with closing(sqlite3.connect(database.as_uri() + '?mode=ro', uri=True)) as backup:
                backup.row_factory = sqlite3.Row
                backup.execute('PRAGMA trusted_schema = OFF')
                if backup.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
                    raise ValueError('知识库备份损坏。')
                return self.merge_backup(backup)

    def merge_backup(self, backup):
        new_groups, new_libraries = {}, {}
        selected = {row[0]: row[1] for row in self.db.execute('SELECT name, id FROM libraries')}
        restored_sources = 0
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            for group in backup.execute('SELECT id,name FROM groups ORDER BY position,id'):
                identifier = uuid4().hex
                new_groups[group['id']] = identifier
                self.db.execute('INSERT INTO groups VALUES (?,?,?)', (
                    identifier, text_input(group['name'], '分组名称', 128), self.next_position('groups')))
            for row in backup.execute('SELECT * FROM libraries ORDER BY position,id'):
                library = library_output(row)
                identifier = uuid4().hex
                name = library['name']
                if name in selected:
                    stem = name[:110] + '（备份恢复）'
                    name = stem
                    counter = 2
                    while name in selected:
                        name = f'{stem} {counter}'
                        counter += 1
                selected[name] = identifier
                new_libraries[library['id']] = identifier
                self.db.execute('INSERT INTO libraries VALUES (?,?,?,?,?)', (
                    identifier, name, new_groups.get(library['groupId']), self.next_position('libraries'),
                    json_text(library['settings']),
                ))
            for row in backup.execute('SELECT * FROM sources ORDER BY library_id,position,id'):
                mapped = new_libraries.get(row['library_id'])
                if mapped is None:
                    raise ValueError('备份包含缺少知识库的资料。')
                if row['digest'] is not None:
                    blob = backup.execute('SELECT content FROM blobs WHERE digest=?', (row['digest'],)).fetchone()
                    if (not blob or len(blob[0]) > MAX_FILE_BYTES or
                            hashlib.sha256(blob[0]).hexdigest() != row['digest']):
                        raise ValueError('备份资料原件缺失或校验失败。')
                    self.keep_blob(blob[0])
                self.copy_source(row, uuid4().hex, mapped, backup)
                restored_sources += 1
            for row in backup.execute('SELECT library_id,query,visited FROM history'):
                if row[0] in new_libraries:
                    self.db.execute('INSERT INTO history VALUES (?,?,?)',
                                    (new_libraries[row[0]], row[1], row[2]))
            for row in backup.execute('SELECT type,owner,library_ids FROM scopes'):
                if row['type'] in ('session', 'agent'):
                    ids = [new_libraries[key] for key in json.loads(row['library_ids']) if key in new_libraries]
                    self.db.execute('INSERT OR IGNORE INTO scopes VALUES (?,?,?)',
                                    (row['type'], row['owner'], json_text(ids)))
        return {'libraries': [self.library(key) for key in new_libraries.values()],
                'restoredCount': len(new_libraries), 'sourceCount': restored_sources}

    def provider_probe(self, request):
        kind = request.get('type')
        if kind not in PROVIDER_KINDS:
            raise ValueError('模型或处理器类型无效。')
        provider = record_provider(kind, request.get('provider'))
        if provider['kind'] == 'none':
            return {'available': True, 'kind': 'none'}
        if kind == 'embedding':
            vector, = encode_texts(self.model, provider, ['Synthetic knowledge-base connectivity test.'])
            result = {'available': True, 'kind': provider['kind'], 'dimensions': int(vector.size)}
            if self.model.backend:
                result['device'] = 'Vulkan' if self.model.backend.gpu else 'CPU'
            elif provider['kind'] == 'local':
                result['device'] = 'CPU'
            return result
        if kind == 'rerank':
            from kb_adapters import rerank

            matches = rerank('Which is a test?', ['Synthetic test passage', 'Unrelated synthetic fixture'], provider)
            if not matches:
                raise ValueError('重排服务未返回结果。')
            return {'available': True, 'kind': provider['kind']}
        from kb_adapters import probe_processor

        return {'available': True, 'kind': provider['kind'], **(probe_processor(provider) or {})}

    def dispatch(self, request):
        action = request.get('action')
        handlers = {
            'catalog': self.catalog, 'sources': self.list_sources,
            'model_status': self.model_index, 'model_prepare': self.model_index,
            'picture_preview': self.picture_preview, 'picture_recall': self.picture_recall,
            'library_create': self.library_change, 'library_update': self.library_change,
            'library_delete': self.library_change, 'library_restore': self.library_restore,
            'group_create': self.group_change, 'group_update': self.group_change, 'group_delete': self.group_change,
            'import': self.add_source, 'note_import': self.add_source, 'url_import': self.add_source,
            'directory_import': self.directory_import,
            'source_get': self.source_get, 'source_download': self.source_download,
            'source_reindex': self.source_change, 'source_retry': self.source_change,
            'source_cancel': self.source_change, 'source_delete': self.source_change,
            'source_rename': self.source_change,
            'recall': self.recall, 'history': self.history, 'history_delete': self.history,
            'history_clear': self.history, 'scope_get': self.scope, 'scope_set': self.scope,
            'chat_scope': self.chat_scope, 'chat_retrieve': self.chat_retrieve, 'chat_read': self.chat_read,
            'backup_export': self.backup_export, 'backup_restore': self.backup_restore,
            'provider_probe': self.provider_probe,
        }
        if not isinstance(action, str) or action not in handlers:
            raise ValueError('知识库操作无效。')
        return handlers[action](request)
