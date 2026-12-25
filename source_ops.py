"""Library-scoped browsing, optimistic selection guards and recoverable removals."""
import hashlib
import json
import time
from uuid import uuid4


SCHEMA = """
CREATE TABLE IF NOT EXISTS recycled (
    id TEXT PRIMARY KEY, library_id TEXT NOT NULL REFERENCES libraries(id) ON DELETE CASCADE,
    name TEXT NOT NULL, path TEXT NOT NULL, kind TEXT NOT NULL, original_path TEXT,
    digest TEXT REFERENCES blobs(digest), fallback TEXT, removed REAL NOT NULL, reason TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS recycled_by_library ON recycled(library_id,removed);
CREATE INDEX IF NOT EXISTS sources_by_status ON sources(library_id,status);
"""


def version(row):
    # Includes the exact source and index generation. Never match a chunk by ordinal alone.
    keys = (row['id'], row['digest'], row['settings_key'], row['updated'], row['name'], row['path'])
    return hashlib.sha256(json.dumps(keys, ensure_ascii=False).encode()).hexdigest()[:24]


def require_expected(rows, expected):
    if expected is None:  # Existing direct import clients still choose a single replacement explicitly.
        return
    checked = [{'id':r['id'],'version':version(r)} for r in rows]
    if checked != expected:
        raise ValueError('同路径资料已变化，已停止替换。请再次确认。')


def add_versions(db, hits):
    versions = {}
    for hit in hits:
        if hit.get('otherLocations'):
            for place in hit['otherLocations']:
                place['libraryId'] = hit['libraryId']
            add_versions(db,hit['otherLocations'])
        key = (hit.get('libraryId'), hit.get('sourceId'))
        if key not in versions:
            row = db.execute('''SELECT id,digest,settings_key,updated,name,path FROM sources
                WHERE library_id=? AND id=? AND status='completed' ''', key).fetchone()
            versions[key] = version(row) if row else None
        if versions[key]:
            hit['version'] = versions[key]
    return hits


def selection(store, library_id, targets, *, allow_active=False):
    if not isinstance(targets, list) or not 1 <= len(targets) <= 5000:
        raise ValueError('请选择 1 至 5000 份资料。')
    selected = []
    seen = set()
    for item in targets:
        if not isinstance(item, dict) or not isinstance(item.get('id'), str) or item['id'] in seen:
            raise ValueError('所选资料无效或重复，请刷新后重选。')
        seen.add(item['id'])
        row = store.db.execute('SELECT id,name,path,status,updated,digest,settings_key FROM sources '
                               'WHERE library_id=? AND id=?', (library_id, item['id'])).fetchone()
        if not row or not item.get('version') or item['version'] != version(row):
            raise ValueError('所选资料已变更或移除，请刷新后重选。')
        if not allow_active and row['status'] in ('reading', 'embedding'):
            raise ValueError('所选资料正在处理中，请完成后再操作。')
        selected.append(row)
    return selected


def recycle(db, library_id, ids, reason):
    # Copy only metadata and retain the content-addressed original. The normal deletion
    # cascades remove live chunks, FTS and picture indexes in this same transaction.
    for identifier in ids:
        db.execute('''INSERT INTO recycled(id,library_id,name,path,kind,original_path,digest,fallback,removed,reason)
            SELECT id,library_id,name,path,kind,original_path,digest,
            CASE WHEN digest IS NULL THEN preview END,?,? FROM sources
            WHERE id=? AND library_id=? AND job_token IS NULL''', (time.time(), reason, identifier, library_id))
        if not db.execute('DELETE FROM sources WHERE id=? AND library_id=? AND job_token IS NULL',
                          (identifier, library_id)).rowcount:
            raise ValueError('资料已变化，请刷新后重试。')


def trash(store, request):
    from library_store import stamp, text_input, integer_input
    db = store.db
    lib = text_input(request.get('libraryId'), '知识库', 128)
    with db:
        db.execute('BEGIN IMMEDIATE')
        store.library(lib)
        operation = request.get('operation', 'list')
        if operation == 'list':
            offset = integer_input(request.get('offset', 0), '起始位置', 0, 100000000)
            rows = db.execute('''SELECT id,name,path,removed,reason FROM recycled WHERE library_id=?
                ORDER BY removed DESC,id LIMIT 50 OFFSET ?''', (lib, offset))
            return {'items': [{**dict(row), 'removed': stamp(row['removed'])} for row in rows],
                    'total': db.execute('SELECT count(*) FROM recycled WHERE library_id=?', (lib,)).fetchone()[0]}
        if operation == 'remove':
            rows = selection(store, lib, request.get('targets'))
            ids = [row['id'] for row in rows]
            recycle(db, lib, ids, 'removed')
            return {'removed': len(ids)}
        if operation not in ('restore','purge'):
            raise ValueError('未知的回收站操作。')
        ids = request.get('sourceIds') if operation=='restore' and 'sourceIds' in request else [request.get('sourceId')]
        if not isinstance(ids,list) or not 1 <= len(ids) <= 5000:
            raise ValueError('请选择要恢复的资料。')
        restored = []
        position = db.execute('SELECT coalesce(max(position),-1)+1 FROM sources WHERE library_id=?',(lib,)).fetchone()[0]
        for index,identifier in enumerate(ids):
            identifier = text_input(identifier, '资料', 128)
            row = db.execute('SELECT * FROM recycled WHERE library_id=? AND id=?',(lib,identifier)).fetchone()
            if not row:
                raise ValueError('回收站内容已变化，请刷新后重选。')
            if operation=='restore':
                # Use a fresh ID. An old citation must not silently resolve to a rebuilt index.
                new_id = uuid4().hex
                db.execute('''INSERT INTO sources(id,library_id,name,path,kind,original_path,digest,preview,
                    status,error,updated,position) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)''',
                    (new_id,lib,row['name'],row['path'],row['kind'],row['original_path'],row['digest'],
                    row['fallback'] or '', 'failed','已恢复原件，请重新索引。',time.time(),position+index))
                current = db.execute('SELECT id,digest,settings_key,updated,name,path FROM sources WHERE id=?',(new_id,)).fetchone()
                restored.append({'id':new_id,'version':version(current)})
            db.execute('DELETE FROM recycled WHERE library_id=? AND id=?',(lib,identifier))
        store.garbage_collect()
    return {'sourceId':restored[0]['id'],'targets':restored} if restored else {'deleted':identifier}



def browse(store, request):
    from library_store import integer_input, text_input, source_output
    lib = text_input(request.get('libraryId'), '知识库', 128)
    folder = store.source_path(request['folder']) if request.get('folder') else ''
    prefix = folder + '/' if folder else ''
    query = text_input(request['query'], '搜索', 240) if request.get('query') else ''
    state, kind = request.get('state', ''), request.get('kind', '')
    size = integer_input(request.get('size', 50), '每页数量', 1, 100)
    number = integer_input(request.get('page', 1), '页码', 1, 10000000)
    db = store.db
    with db:
        db.execute('BEGIN')
        store.library(lib)
        # No document bodies, blobs or vectors in listing scans. Real directory names
        # come only from file paths; website URLs and note titles are not directories.
        columns = 's.id,s.library_id,s.name,s.path,s.kind,s.digest,s.status,s.error,s.position,s.updated,s.settings_key'
        conditions, params = ['s.library_id=?'], [lib]
        if prefix:
            conditions.append("s.kind='file' AND substr(s.path,1,?)=?")
            params.extend((len(prefix), prefix))
        if query:
            conditions.append('(instr(lower(s.name),lower(?)) OR instr(lower(s.path),lower(?)))')
            params.extend((query, query))
        if state:
            if state == 'attention':
                conditions.append("(s.status IN ('failed','canceled') OR s.error IS NOT NULL)")
            elif state == 'active':
                conditions.append("s.status IN ('reading','embedding')")
            elif state == 'ready':
                conditions.append("s.status='completed' AND s.error IS NULL")
            elif state == 'empty':
                conditions.append("s.status='completed' AND NOT EXISTS(SELECT 1 FROM chunks WHERE source_id=s.id)")
            else:
                raise ValueError('资料状态无效。')
        if kind:
            if kind not in ('file', 'note', 'url'):
                raise ValueError('资料类型无效。')
            conditions.append('s.kind=?')
            params.append(kind)
        where = ' AND '.join(conditions)
        recursive = bool(query or state or kind or request.get('recursive'))
        folders = []
        if not recursive:
            depth = len(prefix)+1
            subtree = f"instr(substr(s.path,{depth}),'/')"
            rows = db.execute(f"""SELECT substr(s.path,{depth},{subtree}-1) AS title,
                count(*) AS total, sum(s.status IN ('reading','embedding')) AS active,
                sum(s.status IN ('failed','canceled') OR s.error IS NOT NULL) AS attention,
                max(s.updated) AS latest FROM sources s WHERE {where}
                AND s.kind='file' AND {subtree}>0 GROUP BY title ORDER BY title COLLATE NOCASE""", params)
            folders = [{**dict(r), 'path': prefix+r['title']} for r in rows]
            where += f" AND (s.kind!='file' OR {subtree}=0)"
        order = {'updated': 's.updated', 'name': 's.name COLLATE NOCASE', 'status': 's.status',
                 'kind': 's.kind'}.get(request.get('sort'), 's.updated')
        direction = 'ASC' if request.get('asc') else 'DESC'
        count = db.execute('SELECT count(*) FROM sources s WHERE '+where, params).fetchone()[0]
        active_where = where + " AND s.status NOT IN ('reading','embedding')"
        if request.get('selectAll'):
            if count > 5000:
                raise ValueError('当前范围超过 5000 份，请缩小范围后重试。')
            rows = db.execute('SELECT '+columns+' FROM sources s WHERE '+active_where, params)
            from kb_tasks import pending_replace
            return {'targets': [{'id':r['id'], 'version':version(r), 'name':r['name'], 'path':r['path'], 'kind':r['kind'],
                                 'replacementTask':pending_replace(db,r)} for r in rows],
                    'total': count}
        count_all = count+len(folders)
        number = min(number, max(1, (count_all+size-1)//size))
        start = (number-1)*size
        visible = folders[start:start+size]
        rows = db.execute(f'''SELECT {columns},NULL AS original_path,
            (SELECT count(*) FROM sources x WHERE x.library_id=s.library_id AND x.path=s.path) AS copies,
            (SELECT count(*) FROM sources x WHERE x.library_id=s.library_id AND x.path=s.path
                AND (x.position,x.id)<=(s.position,s.id)) AS copy_index,
            (SELECT count(*) FROM chunks c WHERE c.source_id=s.id) AS chunk_count
            FROM sources s WHERE {where} ORDER BY {order} {direction},s.id LIMIT ? OFFSET ?''',
            (*params, size-len(visible), max(0, start-len(folders))))
        from kb_tasks import pending_replace
        files = [{**source_output(r),'replacementTask':pending_replace(db,r),
                  'samePath':r['copies'],'copyIndex':r['copy_index']} for r in rows]
        totals = db.execute("""SELECT count(*),coalesce(sum(status IN ('reading','embedding')),0),
            coalesce(sum(status IN ('failed','canceled') OR error IS NOT NULL),0),
            coalesce(sum(status='completed' AND NOT EXISTS(SELECT 1 FROM chunks WHERE source_id=sources.id)),0)
            FROM sources WHERE library_id=?""", (lib,)).fetchone()
        return {'sources':files, 'folders':visible, 'page':number, 'total':count, 'rowCount':count_all,
                'recursive':recursive, 'libraryTotal':totals[0], 'active':totals[1], 'attention':totals[2],
                'noText':totals[3], 'trash':db.execute('SELECT count(*) FROM recycled WHERE library_id=?',(lib,)).fetchone()[0]}


def preflight(store, request):
    from library_store import text_input
    lib = text_input(request.get('libraryId'), '知识库', 128)
    paths = request.get('paths')
    if not isinstance(paths, list) or not 1 <= len(paths) <= 5000:
        raise ValueError('每次可检查 1 至 5000 份资料。')
    with store.db:
        store.db.execute('BEGIN')
        store.library(lib)
        result = []
        for path in paths:
            key = text_input(path, '网页地址', 2048) if request.get('kind') == 'url' else store.source_path(path)
            rows = store.db.execute('''SELECT id,digest,settings_key,updated,name,path,status FROM sources
                WHERE library_id=? AND path=? ORDER BY id''', (lib,key))
            result.append([{'id':row['id'],'version':version(row),'status':row['status']} for row in rows])
        return {'matches':result}
