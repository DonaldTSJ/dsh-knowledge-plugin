"""Resumable, library-scoped operations. A source and its success receipt commit together."""
import json
import os
from pathlib import PurePosixPath
import re
import time
from uuid import uuid4

import source_ops


SCHEMA = """
CREATE TABLE IF NOT EXISTS kb_tasks(
    id TEXT PRIMARY KEY,library_id TEXT NOT NULL REFERENCES libraries(id) ON DELETE CASCADE,
    kind TEXT NOT NULL, state TEXT NOT NULL,created REAL NOT NULL,updated REAL NOT NULL,
    pid INTEGER, note TEXT, options TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS kb_tasks_active ON kb_tasks(library_id)
    WHERE state IN ('queued','running','pausing','stopping','paused');
CREATE TABLE IF NOT EXISTS kb_task_files(
    task_id TEXT NOT NULL REFERENCES kb_tasks(id) ON DELETE CASCADE, n INTEGER NOT NULL,
    path TEXT NOT NULL, args TEXT NOT NULL, status TEXT NOT NULL, source_id TEXT,
    error TEXT, PRIMARY KEY(task_id,n)
);
CREATE INDEX IF NOT EXISTS kb_task_state ON kb_task_files(task_id,status,n);
CREATE INDEX IF NOT EXISTS kb_task_source ON kb_task_files(source_id,status);
"""
ACTIVE = ('queued', 'running', 'pausing', 'stopping', 'paused')
FINAL = ('done', 'partial', 'canceled')


def stage_root(store):
    root = store.workspace/'.dsh-knowledge'/'staging-v1'
    if root.resolve() != root:
        raise ValueError('临时目录必须位于本工作区。')
    return root


def stage_folder(store,ticket):
    if not isinstance(ticket,str) or not re.fullmatch('[a-f0-9]{32}',ticket):
        raise ValueError('暂存批次无效。')
    path = stage_root(store)/ticket
    if path.resolve()!=path:
        raise ValueError('不允许链接暂存目录。')
    return path


def staged_file(store,ticket,digest):
    if not isinstance(digest,str) or not re.fullmatch('[a-f0-9]{64}',digest):
        raise ValueError('暂存摘要无效。')
    path = stage_folder(store,ticket)/(digest+'.part')
    if path.resolve()!=path or not path.is_file():
        raise ValueError('暂存文件不可用，请重新选择。')
    return path


def release_stage(store,ticket,*,unclaimed=False):
    """Only release generated files from this exact batch. Never touch legacy uploads."""
    try:
        root = stage_folder(store,ticket)
        if not root.is_dir():
            return
        row = store.db.execute('SELECT state,options FROM kb_tasks WHERE id=?',(ticket,)).fetchone()
        if row and (unclaimed or row['state'] not in FINAL or not json.loads(row['options']).get('staged')):
            return
        keep = {json.loads(r[0]).get('digest') for r in store.db.execute("""SELECT args FROM kb_task_files
            WHERE task_id=? AND status='failed' AND source_id IS NULL""",(ticket,))}
        for file in root.iterdir():
            disposable = ((re.fullmatch(r'[0-9a-f]{64}\.part',file.name) and file.stem not in keep)
                or (re.fullmatch(r'\.upload-[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}',file.name)
                    and file.stat().st_mtime < time.time()-86400))
            if disposable and file.resolve()==file and file.is_file():
                file.unlink()
        if not keep and not any(root.iterdir()):
            root.rmdir()
    except (OSError,ValueError):
        # A sharing violation must not turn a committed import into a failed import.
        return


def expire_abandoned_stages(store):
    """Crash before task submission, or an expired task with no further retry path."""
    try:
        root = stage_root(store)
        if not root.is_dir():
            return
        for folder in root.iterdir():
            if re.fullmatch('[0-9a-f]{32}',folder.name) and folder.stat().st_mtime < time.time()-86400:
                release_stage(store,folder.name)
    except (ValueError,OSError):
        pass


def recover(db, alive):
    for row in db.execute("""SELECT id,state,pid,updated FROM kb_tasks
            WHERE state IN ('queued','running','pausing','stopping')""").fetchall():
        if row['pid'] and alive(row['pid']) and time.time()-row['updated'] < 900:
            continue
        if not row['pid'] and time.time()-row['updated'] < 60:
            continue
        interrupt(db, row['id'], '处理已中断，已完成的资料保留。可继续任务，再重试失败项。')


def restore_unstarted_retries(db, task):
    # Canceling the retry must not cancel or change the original failed
    # replacement intent. Files that never started remain unprocessed.
    db.execute("""UPDATE kb_task_files SET status='failed',error='重试已取消，原失败项保留。'
        WHERE task_id=? AND status='waiting' AND source_id IS NOT NULL
        AND json_extract(args,'$.retryVersion') IS NOT NULL""",(task,))


def interrupt(db, task, message):
    state = db.execute('SELECT state FROM kb_tasks WHERE id=?', (task,)).fetchone()
    if not state or state[0] in FINAL:
        return
    db.execute("""UPDATE kb_task_files SET status='failed',error=? WHERE task_id=? AND status='running'""",
               (message, task))
    if state[0]=='stopping':
        restore_unstarted_retries(db,task)
    db.execute("""UPDATE kb_tasks SET state=?,pid=NULL,updated=?,note=? WHERE id=?""",
               ('canceled' if state[0] == 'stopping' else 'paused', time.time(), message, task))


def guard(db, lib):
    if db.execute("""SELECT 1 FROM kb_tasks WHERE library_id=?
            AND state IN ('queued','running','pausing','stopping','paused')""", (lib,)).fetchone():
        raise ValueError('此库还有未结束的任务，请先完成或取消任务。')


def trim_receipts(db, lib):
    # The list shows the last 20 receipts. Older failed replacements still own
    # the retry action on their source row until the candidate is resolved.
    db.execute("""DELETE FROM kb_tasks WHERE id IN (SELECT id FROM kb_tasks WHERE library_id=?
        AND state IN ('done','partial','canceled') ORDER BY updated DESC LIMIT -1 OFFSET 20)
        AND NOT EXISTS (SELECT 1 FROM kb_task_files f JOIN sources s ON s.id=f.source_id
            WHERE f.task_id=kb_tasks.id AND f.status='failed' AND s.status IN ('failed','canceled')
            AND json_array_length(f.args,'$.expected')>0)""",(lib,))


def track(store, source_id, replaced=()):
    current = getattr(store, 'current_task', None)
    if current:
        store.db.execute('UPDATE kb_task_files SET source_id=? WHERE task_id=? AND n=?',
                         (source_id, *current))
    elif replaced:
        # Notes, URL snapshots and legacy direct uploads are synchronous. Record
        # their replacement intent before parsing so a crash can be retried too.
        db = store.db
        lib = db.execute('SELECT library_id FROM sources WHERE id=?',(source_id,)).fetchone()[0]
        guard(db,lib)
        task,now = uuid4().hex,time.time()
        options = json.dumps({'conflict':'replace','direct':True})
        args = {'expected':[{'id':r['id'],'version':source_ops.version(r)} for r in replaced]}
        db.execute("INSERT INTO kb_tasks VALUES (?,?,'import','running',?,?,?,NULL,?)",
                   (task,lib,now,now,os.getpid(),options))
        db.execute("""INSERT INTO kb_task_files(task_id,n,path,args,status,source_id)
            VALUES (?,0,?,?,'running',?)""",(task,replaced[0]['path'],json.dumps(args),source_id))
        trim_receipts(db,lib)


def finish_direct(db, source_id, status, error=None):
    direct = db.execute("""SELECT t.id FROM kb_task_files f JOIN kb_tasks t ON t.id=f.task_id
        WHERE f.source_id=? AND f.status='running' AND json_extract(t.options,'$.direct')=1""",
        (source_id,)).fetchone()
    if direct:
        db.execute('UPDATE kb_task_files SET status=?,error=? WHERE task_id=?',(status,error,direct[0]))
        db.execute('UPDATE kb_tasks SET state=?,pid=NULL,updated=? WHERE id=?',
                   ('partial' if status=='failed' else 'done',time.time(),direct[0]))


def remember_failure(db, source_id):
    # Record the failure generation in the same transaction as the status change.
    # Never take a fresh version on retry: a later rename or successful reindex must win.
    row = db.execute('SELECT id,digest,settings_key,updated,name,path,error FROM sources WHERE id=?',(source_id,)).fetchone()
    if row:
        db.execute("""UPDATE kb_task_files SET args=json_set(args,'$.retryVersion',?)
            WHERE source_id=? AND status='running'""",(source_ops.version(row),source_id))
        finish_direct(db,source_id,'failed',(row['error'] or '替换中断，请重新确认。')[:900])


def pending_replace(db, row):
    if row['status'] not in ('failed','canceled'):
        return None
    pending = db.execute("""SELECT f.task_id,f.args FROM kb_task_files f JOIN kb_tasks t ON t.id=f.task_id
        WHERE f.source_id=? AND f.status IN ('failed','waiting','running') AND t.kind='import' AND json_extract(t.options,'$.conflict')='replace'
        ORDER BY t.updated DESC LIMIT 1""",(row['id'],)).fetchone()
    if pending:
        args = json.loads(pending['args'])
        if args.get('expected') and args.get('retryVersion')==source_ops.version(row):
            return pending['task_id']
    return None


def committed(store, source_id, action):
    current = getattr(store, 'current_task', None)
    if current:
        if store.current_kind in ('reindex','retry'):
            action = 'indexed'
        store.db.execute('UPDATE kb_task_files SET status=?,source_id=?,error=NULL WHERE task_id=? AND n=?',
                         (action, source_id, *current))
    elif action=='updated':
        finish_direct(store.db,source_id,action)


def create(store, lib, request):
    from library_store import text_input, json_text, FILE_TYPES
    db = store.db
    kind, options = request.get('kind'), {}
    identifier = uuid4().hex
    guard(db, lib)
    items = []
    if kind == 'import':
        if 'ticket' in request:
            identifier = request['ticket']
            stage_folder(store,identifier)
            options['staged'] = True
            if db.execute('SELECT 1 FROM kb_tasks WHERE id=?',(identifier,)).fetchone():
                raise ValueError('此批次已提交，请查看任务记录。')
        staged = request.get('files')
        if not isinstance(staged, list) or not 1 <= len(staged) <= 5000:
            raise ValueError('每批可导入 1 至 5000 份资料。')
        policy = request.get('conflict','skip')
        if policy not in ('keep','replace','skip'):
            raise ValueError('请选择同名处理方式。')
        options['conflict'] = policy
        options['prepareImages'] = (request.get('prepareImages') is True and
                                    store.library(lib)['settings']['embedding']['kind']=='wemm')
        seen = set()
        for item in staged:
            if not isinstance(item,dict):
                raise ValueError('无效的暂存资料。')
            path = store.source_path(item.get('relativePath'))
            name = PurePosixPath(path).name
            digest = item.get('digest')
            if (not isinstance(digest,str) or not re.fullmatch('[a-f0-9]{64}',digest)
                    or PurePosixPath(name).suffix.lower() not in FILE_TYPES or name != item.get('name')):
                raise ValueError('文件信息有误，请重新选择。')
            if path in seen:
                raise ValueError('同一批次存在重复路径，请移除重复项。')
            if options.get('staged'):
                staged_file(store,identifier,digest)
            seen.add(path)
            expected = item.get('expected',[])
            if policy == 'replace' and (not isinstance(expected,list) or len(expected)>1):
                raise ValueError('同路径存在多个版本，请选择保留或跳过。')
            items.append((path,{'digest':digest,'expected':expected if policy=='replace' else []}))
    elif kind in ('reindex','retry'):
        sources = source_ops.selection(store,lib,request.get('targets'))
        for row in sources:
            if pending_replace(db,row):
                raise ValueError('所选资料包含失败的替换任务。请使用对应行的“重试替换”或任务记录，确认后继续。')
            items.append((row['path'],{'id':row['id'],'version':source_ops.version(row)}))
    elif kind == 'prepare':
        from search import LOCAL_KINDS
        model = text_input(request.get('model'),'本地模型',32)
        if model not in LOCAL_KINDS:
            raise ValueError('只能准备本地模型。')
        options.update(model=model, ocr=request.get('ocr') is True)
        items.append((model,{}))
    else:
        raise ValueError('任务类型无效。')
    now = time.time()
    db.execute("INSERT INTO kb_tasks VALUES (?,?,?,'queued',?,?,NULL,NULL,?)",
               (identifier,lib,kind,now,now,json_text(options)))
    db.executemany("""INSERT INTO kb_task_files(task_id,n,path,args,status) VALUES(?,?,?,?,'waiting')""",
                   ((identifier,i,path,json_text(args)) for i,(path,args) in enumerate(items)))
    trim_receipts(db,lib)
    return identifier


def lookup(db, lib, task):
    if not isinstance(task,str):
        raise ValueError('请选择任务。')
    row = db.execute('SELECT * FROM kb_tasks WHERE id=? AND library_id=?',(task,lib)).fetchone()
    if not row:
        raise ValueError('任务不存在或已移除。')
    return row


def summary(db, row, offset=0, details=False, failed_only=False):
    from library_store import stamp
    counts = dict(db.execute('SELECT status,count(*) FROM kb_task_files WHERE task_id=? GROUP BY status',(row['id'],)))
    current = db.execute("SELECT path FROM kb_task_files WHERE task_id=? AND status='running'",(row['id'],)).fetchone()
    issues = [dict(r) for r in db.execute("""SELECT n,path,error FROM kb_task_files
        WHERE task_id=? AND status='failed' ORDER BY n LIMIT 25 OFFSET ?""",(row['id'],offset))]
    result = {'id':row['id'],'state':row['state'],'kind':row['kind'],'updated':stamp(row['updated']),
            'conflict':json.loads(row['options']).get('conflict'),
            'counts':counts,'total':sum(counts.values()),'current':current[0] if current else None,
            'errors':issues,'note':row['note'],'model':json.loads(row['options']).get('model')}
    if details:
        clause = " AND status='failed'" if failed_only else ''
        rows = db.execute('SELECT n,path,error,status,source_id AS sourceId FROM kb_task_files '
                          'WHERE task_id=?'+clause+' ORDER BY n LIMIT 25 OFFSET ?',(row['id'],offset))
        result['items'] = [dict(item) for item in rows]
    return result


def control(store, row, command, source_id=None):
    db, task, state = store.db,row['id'],row['state']
    new = None
    if command == 'pause' and state in ('queued','running'):
        new = 'pausing' if row['pid'] else 'paused'
    elif command == 'cancel' and state in ACTIVE:
        new = 'stopping' if row['pid'] else 'canceled'
    elif command == 'resume' and state == 'paused':
        new = 'queued'
        if row['kind']=='prepare':
            db.execute("UPDATE kb_task_files SET status='waiting',error=NULL WHERE task_id=? AND status='failed'",(task,))
    elif command == 'retry' and state in ('partial','canceled','paused'):
        if state != 'paused':
            guard(db,row['library_id'])
        failed = db.execute("SELECT * FROM kb_task_files WHERE task_id=? AND status='failed'",(task,)).fetchall()
        if source_id is not None:
            failed = [item for item in failed if item['source_id']==source_id]
        if not failed:
            raise ValueError('没有待重试的失败项。')
        for item in failed:
            db.execute("""UPDATE kb_task_files SET status='waiting',error=NULL WHERE task_id=? AND n=?""",
                       (task,item['n']))
        db.execute("UPDATE kb_tasks SET options=json_remove(options,'$.direct') WHERE id=?",(task,))
        if state == 'canceled':
            db.execute("""UPDATE kb_task_files SET status='skipped' WHERE task_id=? AND status='waiting'
                AND n NOT IN (SELECT value FROM json_each(?))""",(task,json.dumps([f['n'] for f in failed])))
        new = 'queued'
    if new is None:
        raise ValueError('任务状态已经改变，请刷新。')
    if new=='canceled':
        restore_unstarted_retries(db,task)
    db.execute('UPDATE kb_tasks SET state=?,updated=?,note=NULL WHERE id=?',(new,time.time(),task))


def perform(store, task, item):
    from library_store import embedding_identity
    options = json.loads(task['options'])
    lib = task['library_id']
    args = json.loads(item['args'])
    if task['kind']=='prepare':
        params = {'libraryId':lib,'kind':options['model']}
        before = store.model_index({**params,'action':'model_status'})
        def complete(info):
            return info['ready'] and not (options['ocr'] and info.get('ocrAvailable') and info.get('ocrPending'))
        if complete(before):
            return 'indexed', '索引已就绪。'
        after = store.model_index({**params,'action':'model_prepare'})
        if complete(after):
            return 'indexed','索引已就绪。'
        if all(before.get(key)==after.get(key) for key in ('embedded','scanned','staged','ocrPending','ocrScanned')):
            raise ValueError('索引没有继续推进，请检查失败资料、模型或 OCR 依赖。')
        return 'waiting',f"文本 {after['embedded']}/{after['chunks']} · 图像 {after['scanned']}/{after['scanTotal']} · 待识别 {after.get('ocrPending',0)}"
    if task['kind']=='import' and not item['source_id']:
        name = PurePosixPath(item['path']).name
        result = store.add_source({'action':'import','libraryId':lib,'relativePath':item['path'],
            'path':str(PurePosixPath('.dsh-knowledge','uploads',args['digest'],name)), 'digest':args['digest'],
            'staged':options.get('staged',False),
            'expected':args['expected'],'conflict':options['conflict']})
        return ('skipped' if result.get('skipped') else 'unchanged' if result.get('unchanged')
                else 'updated' if result.get('replaced') else 'added'), None
    source = store.source(item['source_id'] or args['id'],lib)
    if source_ops.version(source) != args.get('retryVersion',args.get('version')):
        raise ValueError('此资料在排队期间已变更，请刷新后重选。')
    replaced = []
    if task['kind']=='import' and options['conflict']=='replace':
        replaced = store.db.execute("""SELECT id,name,path,updated,digest,settings_key FROM sources
            WHERE library_id=? AND path=? AND id!=?""",(lib,item['path'],source['id'])).fetchall()
        source_ops.require_expected(replaced,args['expected'])
    library = store.library(lib)
    identity = embedding_identity(store.db,store.model,library['settings']['embedding'])
    key = store.index_settings_key(library['settings'],identity)
    store.reindex_source(library,source,identity,key,replaced)
    return 'indexed',None


def work(store, lib, identifier):
    db = store.db
    # A bounded slice amortizes model startup without putting a whole directory
    # under the host's per-process timeout. Never issue two writes for one file.
    deadline = time.monotonic()+40
    with db:
        db.execute('BEGIN IMMEDIATE')
        task = lookup(db,lib,identifier)
        if task['state'] != 'queued':
            return {'again':False}
        db.execute("UPDATE kb_tasks SET state='running',pid=?,updated=? WHERE id=?",
                   (os.getpid(),time.time(),identifier))
    handled = 0
    while True:
        with db:
            db.execute('BEGIN IMMEDIATE')
            task = lookup(db,lib,identifier)
            if task['pid'] != os.getpid():
                return {'again':False}
            item = db.execute("""SELECT * FROM kb_task_files WHERE task_id=? AND status='waiting'
                ORDER BY n LIMIT 1""",(identifier,)).fetchone()
            if not item or task['state'] != 'running' or handled >= 40 or time.monotonic() >= deadline:
                if not item:
                    failed = db.execute("SELECT 1 FROM kb_task_files WHERE task_id=? AND status='failed'",(identifier,)).fetchone()
                    state = 'partial' if failed else 'done'
                else:
                    state = {'pausing':'paused','stopping':'canceled'}.get(task['state'],'queued')
                if state=='canceled':
                    restore_unstarted_retries(db,identifier)
                db.execute('UPDATE kb_tasks SET state=?,pid=NULL,updated=? WHERE id=?',(state,time.time(),identifier))
                result = {'again':state=='queued'}
                if (not item and task['state']=='running' and json.loads(task['options']).get('prepareImages')
                        and db.execute("SELECT 1 FROM kb_task_files WHERE task_id=? AND status IN ('added','updated','indexed')",
                                       (identifier,)).fetchone()):
                    result['followUp'] = create(store,lib,{'kind':'prepare','model':'wemm','ocr':True})
                return result
            db.execute("UPDATE kb_task_files SET status='running' WHERE task_id=? AND n=?",(identifier,item['n']))
            db.execute('UPDATE kb_tasks SET updated=? WHERE id=?',(time.time(),identifier))
        store.current_task = (identifier,item['n'])
        store.current_kind = task['kind']
        error = None
        try:
            status, note = perform(store,task,item)
        except Exception as exc:
            db.rollback()
            status,note,error = 'failed',None,str(exc)[:900] or '资料处理失败。'
        finally:
            store.current_task = None
        with db:
            db.execute("""UPDATE kb_task_files SET status=?,error=? WHERE task_id=? AND n=? AND status='running'""",
                       (status,error,identifier,item['n']))
            db.execute('UPDATE kb_tasks SET note=?,updated=? WHERE id=?',(note,time.time(),identifier))
        handled += 1


def dispatch(store, request):
    from library_store import text_input, integer_input
    db = store.db
    lib = text_input(request.get('libraryId'),'知识库',128)
    action = request['action']
    task = request.get('taskId')
    if action=='task_run':
        result = work(store,lib,task)
        if not result['again']:
            release_stage(store,task)
        return result
    with db:
        db.execute('BEGIN IMMEDIATE' if action!='task_list' else 'BEGIN')
        if action=='task_discard':
            release_stage(store,request.get('ticket'),unclaimed=True)
            return {'ok':True}
        store.library(lib)
        if action=='task_list' and not task:
            rows = db.execute("""SELECT * FROM kb_tasks WHERE library_id=?
                ORDER BY state IN ('done','partial','canceled'), updated DESC LIMIT 20""",(lib,))
            return {'tasks':[summary(db,row) for row in rows]}
        if action=='task_create':
            task = create(store,lib,request)
        elif action=='task_control':
            control(store,lookup(db,lib,task),request.get('command'),request.get('sourceId'))
        elif action=='task_error':
            lookup(db,lib,task)
            interrupt(db,task,request.get('message','任务中断。')[:500])
        result = summary(db,lookup(db,lib,task),integer_input(request.get('offset',0),'起始位置',0,5000),
                         request.get('details') is True,request.get('failedOnly') is True)
    if action=='task_control' and result['state']=='canceled':
        release_stage(store,task)
    return result
