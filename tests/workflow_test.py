"""User workflow regressions, only synthetic files and disposable SQLite databases."""
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from library_store import LibraryStore
import kb_tasks
from chat_retrieval import referenced_chunks


class Workflow(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.db = sqlite3.connect(self.root/'db.sqlite')
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        self.db.execute('PRAGMA foreign_keys=ON')
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.execute('PRAGMA synchronous=NORMAL')
        self.store = LibraryStore(self.db, self.root, self.root/'db.sqlite', self.root/'no-model')
        self.store.model.get_tokenizer = lambda: None
        self.store.initialize()
        self.rpc('library_update', settings={'embedding': {'kind':'none'}})

    def rpc(self, action, **kwargs):
        return self.store.dispatch({'action':action,'libraryId':'default',**kwargs})

    def staged(self, path, body, expected=None):
        name = path.split('/')[-1]
        data = body.encode() if isinstance(body,str) else body
        digest = hashlib.sha256(data).hexdigest()
        file = self.root/'.dsh-knowledge'/'uploads'/digest/name
        file.parent.mkdir(parents=True,exist_ok=True)
        file.write_bytes(data)
        return dict(name=name,digest=digest,relativePath=path,expected=expected or [])

    def targets(self, **args):
        return self.rpc('source_browse',selectAll=True,**args)['targets']

    def enqueue(self, files, conflict='skip'):
        return self.rpc('task_create',kind='import',files=files,conflict=conflict)['id']

    def finish(self, task):
        for _ in range(50):
            if not self.rpc('task_run',taskId=task)['again']:
                return self.rpc('task_list',taskId=task)
        self.fail('unbounded task')

    def existing(self, path, kind='file'):
        return [{k:r[k] for k in ('id','version')}
                for r in self.rpc('source_preflight',paths=[path],kind=kind)['matches'][0]]

    def test_612_paging_scope_partial_and_stale_selection(self):
        tasks = [self.staged(f'部门/资料{i:03}.md',f'模拟记录 {i}') for i in range(612)]
        tasks += [self.staged('部门二/资料666.md','Other'),self.staged('外部.md','Outer')]
        task = self.enqueue(tasks)
        self.assertTrue(self.rpc('task_run',taskId=task)['again'])
        self.assertEqual(self.rpc('task_control',taskId=task,command='pause')['state'],'paused')
        self.assertEqual(self.finish(task)['counts'],{'added':40,'waiting':574})
        for action,args in [('library_delete',{}),('task_create',dict(kind='import',files=tasks[:1])),
                            ('library_update',dict(settings={'chunkSize':140}))]:
            with self.assertRaises(ValueError):
                self.rpc(action,**args)
        self.rpc('task_control',taskId=task,command='resume')
        self.assertEqual(self.finish(task)['counts'],{'added':614})
        root = self.rpc('source_browse')
        self.assertEqual([f['total'] for f in root['folders']],[612,1])
        self.assertEqual((root['rowCount'],root['total'],root['libraryTotal']),(3,1,614))
        first = self.rpc('source_browse',folder='部门',sort='name',asc=True)
        last = self.rpc('source_browse',folder='部门',sort='name',asc=True,page=99)
        self.assertEqual((last['page'],len(last['sources'])),(13,12))
        self.assertEqual(first['sources'][0]['name'],'资料000.md')
        self.assertEqual(last['sources'][-1]['name'],'资料611.md')
        self.assertEqual(len(self.targets(folder='部门')),612)
        self.assertEqual(len(self.targets(query='资料60',folder='部门')),10)
        picked = [first['sources'][0],last['sources'][-1]]
        self.rpc('source_rename',sourceId=picked[1]['id'],name='新名字.md')
        with self.assertRaisesRegex(ValueError,'变更'):
            self.rpc('source_trash',operation='remove',targets=picked)
        self.assertEqual(self.rpc('source_browse')['libraryTotal'],614)
        self.assertEqual(self.rpc('source_trash',operation='remove',targets=self.targets(folder='部门'))['removed'],612)
        self.assertEqual(self.rpc('source_browse')['libraryTotal'],2)
        self.assertEqual(self.rpc('source_trash')['total'],612)
        self.assertEqual(self.db.execute('SELECT count(*) FROM index_fts').fetchone()[0],2)

    def test_atomic_replace_and_failed_recovery(self):
        path = '政策/通知.md'
        first = self.staged(path,'2022 update')
        second = self.staged(path,'2023 update')
        self.assertEqual(self.finish(self.enqueue([first]))['counts'],{'added':1})
        self.assertEqual(self.finish(self.enqueue([first]))['counts'],{'unchanged':1})
        self.assertEqual(self.finish(self.enqueue([second]))['counts'],{'skipped':1})
        old = self.existing(path)
        self.assertEqual(self.finish(self.enqueue([second],'replace'))['state'],'partial')
        second['expected'] = old
        with patch.object(self.store,'decode_pages',side_effect=ValueError('解析失败')):
            bad = self.finish(self.enqueue([second],'replace'))
        self.assertEqual(bad['state'],'partial')
        self.assertEqual(self.rpc('source_get',sourceId=old[0]['id'])['text'],'2022 update')
        self.assertEqual(len(self.targets(state='attention')),1)
        failed = self.targets(state='attention')[0]
        self.assertEqual(failed['replacementTask'],bad['id'])
        with self.assertRaisesRegex(ValueError,'替换'):
            self.rpc('task_create',kind='retry',targets=[failed])
        self.rpc('task_control',taskId=bad['id'],command='retry',sourceId=failed['id'])
        self.assertEqual(self.finish(bad['id'])['state'],'done')
        self.assertEqual(len(self.existing(path)),1)
        self.assertEqual(self.rpc('source_trash')['items'][0]['reason'],'replaced')
        new = self.existing(path)[0]['id']
        self.assertEqual(self.rpc('source_get',sourceId=new)['text'],'2023 update')
        restored = self.rpc('source_trash',operation='restore',sourceId=old[0]['id'])['sourceId']
        self.assertNotEqual(old[0]['id'],restored)
        self.assertEqual(self.rpc('source_get',sourceId=restored)['source']['status'],'failed')
        self.assertEqual(self.finish(self.rpc('task_create',kind='retry',targets=self.targets(state='attention'))['id'])['state'],'done')
        self.assertEqual(self.rpc('source_get',sourceId=restored)['text'],'2022 update')
        with self.assertRaises(ValueError):
            self.enqueue([self.staged(path,'2024 update',self.existing(path))],'replace')
        self.rpc('source_trash',operation='remove',targets=self.targets(recursive=True))
        self.rpc('source_trash',operation='purge',sourceId=new)
        self.assertEqual(self.db.execute('SELECT count(*) FROM blobs').fetchone()[0],1)

    def test_direct_note_and_web_replace_failures_retain_their_intent(self):
        for action, args in [('note_import',{'name':'周会纪要'}),('url_import',{'url':'https://example.invalid/check'})]:
            with self.subTest(action=action), patch('kb_adapters.fetch_web') as fetch:
                fetch.return_value = ('网页演练','初版')
                initial = self.rpc(action,**args,text='初版')
                kind = action.split('_')[0]
                original = self.existing(initial['path'],kind)
                fetch.return_value = ('网页演练','更新版')
                with patch.object(self.store,'decode_pages',side_effect=ValueError('中途失败')):
                    with self.assertRaisesRegex(ValueError,'中途失败'):
                        self.rpc(action,**args,text='更新版',conflict='replace',expected=original)
                failed, = self.targets(state='attention')
                self.assertTrue(failed['replacementTask'])
                self.assertEqual(self.rpc('source_get',sourceId=initial['sourceId'])['text'],'初版')
                with self.assertRaisesRegex(ValueError,'替换'):
                    self.rpc('source_retry',sourceId=failed['id'])
                self.rpc('task_control',taskId=failed['replacementTask'],command='retry',sourceId=failed['id'])
                self.assertEqual(self.finish(failed['replacementTask'])['counts'],{'updated':1})
                self.assertEqual(len(self.existing(initial['path'],kind)),1)
                self.assertEqual(self.rpc('source_get',sourceId=failed['id'])['text'],'更新版')
                self.assertIn(initial['sourceId'],[s['id'] for s in self.rpc('source_trash')['items']])
                if action=='url_import':
                    self.assertEqual(fetch.call_count,2,'Retry should use the exact saved snapshot')
                else:
                    latest = self.existing(initial['path'])
                    self.rpc(action,**args,text='终版',conflict='replace',expected=latest)
                    self.assertEqual(self.rpc('task_list')['tasks'][0]['state'],'done')

    def test_replacement_retry_cancel_before_start_or_after_pause(self):
        old = self.rpc('note_import',name='交接',text='original')
        with patch.object(self.store,'decode_pages',side_effect=ValueError('模拟失败')):
            with self.assertRaisesRegex(ValueError,'模拟失败'):
                self.rpc('note_import',name='交接',text='next',conflict='replace',expected=self.existing(old['path']))
        failed, = self.targets(state='attention')
        task = failed['replacementTask']
        for state in ('queued','paused','interrupted'):
            self.rpc('task_control',taskId=task,command='retry',sourceId=failed['id'])
            with self.assertRaisesRegex(ValueError,'替换'):
                self.rpc('source_retry',sourceId=failed['id'])
            if state=='paused':
                self.rpc('task_control',taskId=task,command='pause')
            if state=='interrupted':
                with self.db:
                    self.db.execute("UPDATE kb_tasks SET state='stopping',pid=-1 WHERE id=?",(task,))
                self.store.initialize()
            else:
                self.rpc('task_control',taskId=task,command='cancel')
            current = self.rpc('task_list',taskId=task)
            self.assertEqual((current['state'],current['counts']),('canceled',{'failed':1}))
            self.assertEqual(self.targets(state='attention')[0]['replacementTask'],task)
            with self.assertRaisesRegex(ValueError,'替换'):
                self.rpc('source_retry',sourceId=failed['id'])
        self.rpc('task_control',taskId=task,command='retry',sourceId=failed['id'])
        self.assertEqual(self.finish(task)['counts'],{'updated':1})
        self.assertEqual(len(self.existing(old['path'])),1)
        self.assertEqual(self.rpc('source_trash')['items'][0]['id'],old['sourceId'])

    def test_cancel_running_batch_keeps_later_replacement_retries(self):
        paths = ['a.md','b.md']
        self.finish(self.enqueue([self.staged(p,'old') for p in paths]))
        task = self.enqueue([self.staged(p,'next',self.existing(p)) for p in paths],'replace')
        with patch.object(self.store,'decode_pages',side_effect=ValueError('模拟失败')):
            self.assertEqual(self.finish(task)['counts'],{'failed':2})
        self.rpc('task_control',taskId=task,command='retry')
        decode = self.store.decode_pages
        def cancel_during_read(*args):
            self.rpc('task_control',taskId=task,command='cancel')
            return decode(*args)
        with patch.object(self.store,'decode_pages',side_effect=cancel_during_read):
            result = self.finish(task)
        self.assertEqual((result['state'],result['counts']),('canceled',{'updated':1,'failed':1}))
        other, = self.targets(state='attention')
        self.assertEqual(other['replacementTask'],task)
        self.rpc('task_control',taskId=task,command='retry',sourceId=other['id'])
        self.assertEqual(self.finish(task)['counts'],{'updated':2})
        self.assertEqual(self.rpc('source_trash')['total'],2)
        self.assertEqual(len(self.targets()),2)

    def test_replacement_survives_history_limit(self):
        path = '更新.md'
        self.finish(self.enqueue([self.staged(path,'first')]))
        old = self.existing(path)
        task = self.enqueue([self.staged(path,'second',old)],'replace')
        with patch.object(self.store,'decode_pages',side_effect=ValueError('解析失败')):
            self.assertEqual(self.finish(task)['state'],'partial')
        for i in range(23):
            batch = self.enqueue([self.staged(f'copy{i}.md','test')])
            self.rpc('task_control',taskId=batch,command='cancel')
        self.assertEqual(len(self.rpc('task_list')['tasks']),20)
        candidate, = self.targets(state='attention')
        self.assertEqual(candidate['replacementTask'],task)
        self.rpc('task_control',taskId=task,command='retry',sourceId=candidate['id'])
        self.assertEqual(self.finish(task)['counts'],{'updated':1})
        self.assertEqual(len(self.existing(path)),1)
        self.assertEqual(self.rpc('source_trash')['items'][0]['id'],old[0]['id'])

    def test_long_copied_pin_keeps_exact_excerpt_and_offset(self):
        self.rpc('library_update',settings={'chunkSize':4096,'chunkOverlap':50})
        self.finish(self.enqueue([self.staged('末尾.md','ordinary '*650+'特殊交接记号蓝鹊')]))
        seed = self.rpc('chat_retrieve',libraryIds=['default'],query='特殊交接记号蓝鹊')['results'][0]
        self.assertIn('蓝鹊',seed['text'])
        self.assertGreater(seed['textOffset'],3000)
        args = dict(libraryIds=['default'],query='展开 [知识库·1·010203040506]')
        pin = {**seed,'ref':'K1'}
        result = self.rpc('chat_retrieve',**args,pins=[pin])['results'][0]
        self.assertEqual(result['previousRef'],'K1')
        self.assertEqual((result['text'],result['textOffset']),(seed['text'],seed['textOffset']))
        view = self.rpc('source_view',sourceId=seed['sourceId'],locate=True,hit=pin)
        self.assertEqual(view['anchor']['textOffset'],seed['textOffset'])
        wrong = {**pin,'textOffset':0}
        self.assertTrue(self.rpc('source_view',sourceId=seed['sourceId'],locate=True,hit=wrong)['anchor']['stale'])
        self.assertFalse(any(r.get('previousRef') for r in self.rpc('chat_retrieve',**args,pins=[wrong])['results']))

    def test_expire_only_known_owned_orphan_files(self):
        root = self.root/'.dsh-knowledge/staging-v1'/('e'*32)
        root.mkdir(parents=True)
        old = time.time()-90000
        stale = root/'.upload-83f41d03-cea7-4db7-af25-12a922c983e4'
        recent = root/'.upload-e7ba205f-9b43-47ed-b400-47f477776b23'
        custom = root/'.upload-user'
        partial = root/('a'*64+'.part')
        for file in [recent,custom,stale,partial]:
            file.write_bytes(b'tmp')
            if file != recent:
                os.utime(file,(old,old))
        os.utime(root,(old,old))
        self.rpc('catalog')
        self.assertFalse(stale.exists())
        self.assertFalse(partial.exists())
        self.assertTrue(custom.exists())
        self.assertTrue(recent.exists())

    def test_concurrent_restore_blocks_a_replace_in_progress(self):
        path = 'v.md'
        self.finish(self.enqueue([self.staged(path,'first')]))
        old = self.targets()
        self.rpc('source_trash',operation='remove',targets=old)
        self.finish(self.enqueue([self.staged(path,'second')]))
        expected = self.existing(path)
        task = self.enqueue([self.staged(path,'third',expected)],'replace')
        original_decode = self.store.decode_pages
        def simulate_restoration(*args):
            self.rpc('source_trash',operation='restore',sourceId=old[0]['id'])
            return original_decode(*args)
        with patch.object(self.store,'decode_pages',side_effect=simulate_restoration):
            result = self.finish(task)
        self.assertEqual(result['state'],'partial')
        self.assertIn('已变化',result['errors'][0]['error'])
        self.assertEqual(self.rpc('source_get',sourceId=expected[0]['id'])['text'],'second')
        self.assertEqual(len(self.existing(path)),3)
        self.assertFalse(self.rpc('source_trash')['items'])

    def test_confirmed_replace_race_and_digest(self):
        task = self.enqueue([self.staged('same.txt','old')])
        self.finish(task)
        old = self.existing('same.txt')
        candidate = self.staged('same.txt','new',old)
        task = self.enqueue([candidate],'replace')
        self.rpc('source_rename',sourceId=old[0]['id'],name='renamed.txt')
        self.assertEqual(self.finish(task)['state'],'partial')
        self.assertEqual(self.rpc('source_get',sourceId=old[0]['id'])['text'],'old')
        (self.root/'.dsh-knowledge'/'uploads'/candidate['digest']/'same.txt').write_bytes(b'other')
        self.assertIn('校验',self.finish(self.enqueue([candidate]))['errors'][0]['error'])

    def test_empty_foreign_duplicate_selections_and_versioned_pin(self):
        note = self.rpc('note_import',name='事实',text='第一份记录')
        sid = note['sourceId']
        selected = self.targets()
        other = self.rpc('library_create',name='另一库',settings={'embedding':{'kind':'none'}})['library']['id']
        for action,args in [('source_reindex',{'sourceIds':[]}),('source_reindex',{}),
            ('source_delete',{}),('task_create',{'kind':'reindex','targets':[]}),
            ('source_trash',{'operation':'remove','targets':selected*2}),
            ('source_trash',{'operation':'remove','targets':selected,'libraryId':other})]:
            with self.assertRaises(ValueError):
                self.rpc(action,**args)
        pin = dict(ref='K1',libraryId='default',sourceId=sid,chunk=1,text='第一份记录',version=selected[0]['version'])
        self.assertEqual(len(list(referenced_chunks(self.db,[self.store.library('default')],[pin]))),1)
        self.rpc('source_reindex',sourceId=sid)
        self.assertFalse(list(referenced_chunks(self.db,[self.store.library('default')],[pin])))
        with patch.object(self.store,'decode_pages',side_effect=ValueError('测试')):
            result = self.finish(self.rpc('task_create',kind='reindex',targets=self.targets())['id'])
        self.assertEqual(result['state'],'partial')
        row = self.rpc('source_get',sourceId=sid)
        self.assertEqual(row['source']['status'],'completed')
        self.assertEqual(row['chunks'][0]['text'],'第一份记录')
        self.assertEqual(len(self.targets(state='attention')),1)

    def test_library_generation_and_backup_trash_integrity(self):
        note = self.rpc('note_import',name='回收样本',text='TEST ONLY')
        self.rpc('source_delete',sourceId=note['sourceId'])
        archive = self.rpc('backup_export')
        self.rpc('scope_set',type='session',id='sim',libraryIds=['default'])
        staged = self.staged('old.md','stale transfer')
        self.rpc('library_delete')
        fresh = self.rpc('catalog')['libraries'][0]['id']
        self.assertNotEqual(fresh,'default')
        self.assertEqual(self.rpc('chat_scope',sessionId='sim')['libraryIds'],[])
        self.assertEqual(json.loads(self.db.execute('SELECT library_ids FROM scopes').fetchone()[0]),[])
        with self.assertRaises(ValueError):
            self.enqueue([staged])
        restored = self.rpc('backup_restore',path=archive['path'])
        self.assertEqual(restored['recycledCount'],1)
        lib = restored['libraries'][0]['id']
        old = self.rpc('source_trash',libraryId=lib)['items'][0]['id']
        self.assertNotEqual(old,note['sourceId'])
        new = self.rpc('source_trash',libraryId=lib,operation='restore',sourceId=old)['sourceId']
        self.rpc('source_reindex',libraryId=lib,sourceId=new)
        self.assertEqual(self.rpc('source_get',libraryId=lib,sourceId=new)['text'],'TEST ONLY')
        self.assertFalse(self.rpc('sources',libraryId=fresh)['sources'])

    def test_backup_old_schema_and_invalid_recycle_digest(self):
        self.rpc('note_import',name='备份数据',text='test document')
        self.rpc('source_trash',operation='remove',targets=self.targets())
        backup = sqlite3.connect(':memory:')
        self.addCleanup(backup.close)
        backup.row_factory = sqlite3.Row
        self.db.backup(backup)
        backup.execute("UPDATE blobs SET content=x'06'")
        with self.assertRaisesRegex(ValueError,'校验'):
            self.store.merge_backup(backup)
        self.assertEqual(len(self.rpc('catalog')['libraries']),1)
        backup.execute('DROP TABLE recycled')
        self.assertEqual(self.store.merge_backup(backup)['recycledCount'],0)

    def test_replacement_retry_cannot_overwrite_a_subsequent_change(self):
        self.finish(self.enqueue([self.staged('policy.txt','unchanged policy')]))
        old = self.existing('policy.txt')
        newer = self.staged('policy.txt','also kept',old)
        with patch.object(self.store,'decode_pages',side_effect=ValueError('模拟解析失败')):
            task = self.finish(self.enqueue([newer],'replace'))
        sid = self.targets(state='attention')[0]['id']
        self.rpc('source_rename',sourceId=sid,name='separate.txt')
        self.rpc('source_reindex',sourceId=sid)
        self.rpc('task_control',taskId=task['id'],command='retry')
        self.assertIn('变更',self.finish(task['id'])['errors'][0]['error'])
        self.assertEqual(self.existing('policy.txt'),old)
        self.assertEqual(self.rpc('source_trash')['total'],0)

    def test_repeated_import_after_local_model_switch(self):
        staged = self.staged('演练.md','one paragraph')
        self.finish(self.enqueue([staged]))
        settings = self.store.library('default')['settings']
        settings['embedding'] = {'kind':'local'}
        with self.db:
            self.db.execute('UPDATE libraries SET settings=?',(json.dumps(settings),))
        with patch('library_store.embedding_identity',return_value='mock-local-index'):
            self.assertEqual(self.finish(self.enqueue([staged]))['counts'],{'unchanged':1})

    def test_bulk_restore_is_atomic_and_ordinary_cancel_keeps_receipts(self):
        task = self.enqueue([self.staged(f'{i}.md',str(i)) for i in range(41)])
        self.assertTrue(self.rpc('task_run',taskId=task)['again'])
        self.rpc('task_control',taskId=task,command='cancel')
        self.assertEqual(self.finish(task)['counts'],{'added':40,'waiting':1})
        rows = self.targets()
        self.rpc('source_trash',operation='remove',targets=rows)
        ids = [r['id'] for r in rows]
        with self.assertRaises(ValueError):
            self.rpc('source_trash',operation='restore',sourceIds=ids+['missing'])
        self.assertEqual(self.rpc('source_trash')['total'],40)
        restored = self.rpc('source_trash',operation='restore',sourceIds=ids)
        self.assertEqual(len(restored['targets']),40)
        self.assertTrue(set(ids).isdisjoint(row['id'] for row in restored['targets']))
        self.assertEqual(self.rpc('source_trash')['total'],0)

    def test_real_worker_exit_during_replacement(self):
        path = 'recover.md'
        self.finish(self.enqueue([self.staged(path,'original')]))
        old = self.existing(path)
        task = self.enqueue([self.staged(path,'next',old), self.staged('later.md','later')],'replace')
        # Exit the dedicated child exactly between saving the candidate and writing its first chunk.
        code = """import os
from library_store import LibraryStore
import worker
LibraryStore.decode_pages = lambda *args: os._exit(73)
worker.main()"""
        result = subprocess.run([sys.executable,'-B','-c',code,'--workspace',str(self.root),
              '--library',str(self.root/'db.sqlite'),'--model',str(self.root/'no-model')],
              cwd=Path(__file__).resolve().parents[1],timeout=30,capture_output=True,
              input=json.dumps({'action':'task_run','libraryId':'default','taskId':task}).encode())
        self.assertEqual(result.returncode,73,result.stderr)
        self.store.initialize()
        self.assertEqual(self.rpc('task_list',taskId=task)['state'],'paused')
        self.assertEqual(self.rpc('source_get',sourceId=old[0]['id'])['text'],'original')
        self.rpc('task_control',taskId=task,command='resume')
        self.assertEqual(self.finish(task)['counts'],{'added':1,'failed':1})
        self.rpc('task_control',taskId=task,command='retry')
        self.assertEqual(self.finish(task)['counts'],{'added':1,'updated':1})
        self.assertEqual(len(self.targets()),2)
        self.assertEqual(self.rpc('source_get',sourceId=self.existing(path)[0]['id'])['text'],'next')
        self.assertEqual(self.rpc('source_trash')['items'][0]['id'],old[0]['id'])

    def test_interrupt_resume_retry_and_cancel(self):
        task = self.enqueue([self.staged(f'{i}.md',str(i)) for i in range(4)])
        with self.db:
            self.db.execute("UPDATE kb_tasks SET state='running',pid=-1 WHERE id=?",(task,))
            self.db.execute("UPDATE kb_task_files SET status='running' WHERE n=0")
        self.store.initialize()
        self.assertEqual(self.rpc('task_list',taskId=task)['state'],'paused')
        self.rpc('task_control',taskId=task,command='resume')
        self.assertEqual(self.finish(task)['counts'],{'added':3,'failed':1})
        self.rpc('task_control',taskId=task,command='retry')
        self.assertEqual(self.finish(task)['counts'],{'added':4})
        self.assertEqual(self.rpc('source_browse')['total'],4)
        task = self.enqueue([self.staged('new.txt','abc')])
        self.rpc('task_control',taskId=task,command='cancel')
        self.assertEqual(self.finish(task)['state'],'canceled')
        self.assertEqual(self.rpc('source_browse')['total'],4)


if __name__ == '__main__':
    unittest.main()
