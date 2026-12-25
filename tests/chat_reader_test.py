"""Check local_kb_read against synthetic, in-memory LibraryStore sources."""

import json
from pathlib import Path
import sqlite3
import sys
import unittest
from unittest.mock import patch


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from chat_reader import read_source
from library_store import LibraryStore


class ChatReadTest(unittest.TestCase):
    def setUp(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row
        self.store = LibraryStore(db, Path.cwd(), Path(':memory:'), Path('unused-in-test'))
        self.store.model.get_tokenizer = lambda: None  # deterministic fallback chunks, no model dependency
        self.store.initialize()
        self.store.dispatch({'action': 'library_update', 'libraryId': 'default',
                             'settings': {'embedding': {'kind': 'none'}, 'chunkSize': 10, 'chunkOverlap': 3}})
        self.text = '演练记录🦉\r\n北岸通知需在十五分钟内发送。\r\n第二阶段\r\n复核编号 DP-734。\r\n结束'
        result = self.store.dispatch({'action': 'note_import', 'libraryId': 'default',
                                      'name': '合成演练', 'text': self.text})
        self.args = {'libraryId': 'default', 'sourceId': result['sourceId']}

    def read(self, **kwargs):
        return read_source(self.store, {**self.args, **kwargs})

    def test_manual_recall_preserves_explicit_search_and_read(self):
        call = self.store.dispatch
        target = dict(type='agent', id='fixture', libraryIds=['default'])
        scope = dict(sessionId='one', agentId='one', presetId='fixture')
        query = dict(action='chat_retrieve', query='北岸通知', libraryIds=['default'], **scope)
        self.assertTrue(self.store.chat_scope(scope)['autoRecall'])
        call(dict(action='scope_set', autoRecall=False, **target))
        self.assertFalse(call(dict(action='scope_set', **target))['autoRecall'])
        selected = self.store.chat_scope(dict(scope, catalog=True))
        self.assertEqual([lib['id'] for lib in selected['libraries']], ['default'])
        self.assertFalse(selected['autoRecall'])
        self.assertEqual(call(dict(query, automatic=True))['results'], [])
        self.assertEqual(call(dict(query, history=[], pins=[]))['results'], [])
        self.assertTrue(call(query)['results'])
        self.assertEqual(call(dict(action='chat_read', **self.args, **scope))['text'], self.text)
        self.assertEqual(self.store.chat_scope(dict(scope, libraryIds=[]))['libraryIds'], [])
        self.assertEqual(call(query)['results'], [])
        self.assertFalse(self.store.chat_scope(dict(scope, inherit=True))['autoRecall'])
        self.assertTrue(self.store.chat_scope(dict(scope, presetId='other'))['autoRecall'])
        with self.assertRaises(ValueError):
            call(dict(action='scope_set', autoRecall=0, **target))
        call(dict(action='scope_set', autoRecall=True, **target))
        self.assertTrue(call(dict(query, automatic=True))['results'])

    def test_enclosing_imported_chunk(self):
        db = self.store.db
        source = self.args['sourceId']
        db.execute('DELETE FROM chunks WHERE source_id=?', (source,))
        db.executemany('INSERT INTO chunks(source_id,number,text) VALUES (?,?,?)',
                       [(source, 1, self.text[8:13]), (source, 2, self.text[4:22])])
        result = self.read(chunk=2)['results'][0]
        self.assertEqual((result['offset'], result['endOffset'], result['chunk']), (4, 22, 2))
        db.execute('UPDATE sources SET preview=? WHERE id=?', (self.text + self.text[4:22], source))
        # A later, ordered match still takes priority.
        self.assertEqual(self.read(chunk=2)['results'][0]['offset'], len(self.text))
        db.execute('UPDATE chunks SET text=? WHERE source_id=? AND number=2', (self.text[0:4], source))
        with self.assertRaises(ValueError):
            self.read(chunk=2)

    def test_full_and_chunk_pagination(self):
        self.assertEqual(self.store.dispatch({'action': 'chat_read', **self.args})['text'], self.text)
        pieces = []
        offset = 0
        while offset is not None:
            output = self.read(offset=offset, limit=7)
            item, = output['results']
            self.assertEqual(item['text'], self.text[item['offset']:item['endOffset']])
            self.assertEqual(item['offset'], offset)
            self.assertEqual(item['libraryName'], '默认知识库')
            self.assertEqual(item['path'], '笔记/合成演练')
            pieces.append(output['text'])
            offset = output['nextOffset']
        self.assertEqual(''.join(pieces), self.text)
        self.assertEqual(self.read(offset=len(self.text))['results'], [])
        chunks = self.store.source_get(self.args)['chunks']
        self.assertGreater(len(chunks), 1)
        for chunk in chunks:
            response = self.read(chunk=chunk['chunk'])
            self.assertEqual(response['chunk'], chunk)
            item, = response['results']
            self.assertEqual(self.text[item['offset']:item['endOffset']], chunk['text'])
        part = self.read(chunk=2, limit=3)
        rest = self.read(chunk=2, offset=part['nextOffset'])
        self.assertEqual(part['text'] + rest['text'], chunks[1]['text'])
        self.assertEqual(rest['results'][0]['offset'], part['results'][0]['endOffset'])

    def test_page_identity_and_context(self):
        text = '第一条\n编号 DP-734。\n后续事项'
        self.store.db.execute('UPDATE sources SET preview=?', (text + '\n\n' + text,))
        self.store.db.execute('DELETE FROM chunks')
        self.store.db.executemany('INSERT INTO chunks(source_id,number,page,text) VALUES (?,?,?,?)',
                                  [(self.args['sourceId'], i, i, text) for i in (1, 2)])
        second, = self.read(chunk=2)['results']
        self.assertEqual((second['page'], second['offset']), (2, len(text) + 2))
        output = self.read(pattern=r'dp-\d+')
        self.assertEqual(output['totalMatchingLines'], 2)
        self.assertEqual([item['text'] for item in output['results']], [text, text])
        self.assertEqual([item['page'] for item in output['results']], [1, 2])
        self.assertEqual([item['line'] for item in output['results']], [2, 6])

    def test_grep_offsets_limits_and_no_match(self):
        response = self.read(pattern=r'dp-\d+', contextLines=0)
        item, = response['results']
        self.assertEqual(item['line'], 4)
        self.assertEqual(item['text'], '复核编号 DP-734。')
        self.assertEqual(self.text[item['matchOffset']:item['matchEndOffset']], 'DP-734')
        self.assertEqual(self.read(pattern='完全不存在')['results'], [])
        self.assertIsNone(self.read(pattern='北岸', offset=len(self.text))['nextOffset'])
        text = '\n'.join(f'演练 {i}' for i in range(55))
        self.store.db.execute('UPDATE sources SET preview=?', (text,))
        first = self.read(pattern='演练', contextLines=0)
        self.assertEqual(len(first['results']), 50)
        second = self.read(pattern='演练', contextLines=0, offset=first['nextOffset'])
        self.assertEqual([item['line'] for item in second['results']], list(range(51, 56)))
        self.assertIsNone(second['nextOffset'])
        self.assertEqual(first['totalMatchingLines'], 55)
        short = self.read(pattern='演练', contextLines=0, limit=5)
        self.assertEqual(short['nextOffset'], text.index('演练 1\n'))
        self.assertLessEqual(sum(len(item['text']) for item in short['results']), 5)

    def test_long_line(self):
        text = '甲' * 9000 + '命中位' + '乙' * 9000
        self.store.db.execute('UPDATE sources SET preview=?', (text,))
        self.assertEqual(len(self.read()['text']), 8000)
        self.assertEqual(self.read(limit=12000)['nextOffset'], 12000)
        item, = self.read(pattern='命中位', limit=7)['results']
        self.assertIn('命中位', item['text'])
        self.assertEqual(text[item['offset']:item['endOffset']], item['text'])

    def test_scope_and_status(self):
        other = self.store.dispatch({'action': 'library_create', 'name': '另一个库'})['library']['id']
        for wrong in ({'libraryId': other}, {'libraryIds': [other]}, {'libraryIds': []},
                      {'libraryId': None}, {'libraryId': ''}, {'sourceId': None},
                      {'sessionId': 'no-scope'}, {'sessionId': 'no-scope', 'libraryIds': ['default']}):
            with self.assertRaises(ValueError):
                self.read(**wrong)
        with self.assertRaises(ValueError):
            read_source(self.store, {'sourceId': self.args['sourceId']})
        self.store.chat_scope({'sessionId': 'approved', 'libraryIds': ['default']})
        self.assertEqual(self.read(sessionId='approved')['text'], self.text)
        self.store.db.execute("UPDATE sources SET status='failed'")
        with self.assertRaisesRegex(ValueError, '尚未就绪'):
            self.read()

    def test_public_metadata(self):
        private = 'https://user:password@example.test/view?secret=test'
        self.store.db.execute("UPDATE sources SET kind='url', name=?, path=?, original_path=?, error=?",
                              (private, private, private, private))
        data = json.dumps(self.read())
        for field in ('password', 'secret', 'originalPath', 'original_path', 'example.test', 'settings'):
            self.assertNotIn(field, data)
        self.store.db.execute("UPDATE sources SET kind='file',name='介绍',path=?", (r'X:\private\intro.md',))
        self.assertEqual(self.read()['source']['path'], '介绍')

    def test_known_callback_hidden_only_at_model_boundary(self):
        from kb_privacy import redact_callbacks

        text = '合成标记 https://open.feishu.cn/open-apis/bot/v2/hook/test-placeholder-98765 之后的文字'
        masked = redact_callbacks(text)
        self.assertEqual(len(text), len(masked))
        self.assertNotIn('98765', masked)
        self.assertIn('之后的文字', masked)
        self.store.db.execute('UPDATE sources SET preview=?', (text,))
        self.store.db.execute('DELETE FROM chunks')
        self.store.db.execute('INSERT INTO chunks(source_id,number,text) VALUES (?,1,?)', (self.args['sourceId'], text))
        self.assertEqual(self.read(offset=18)['text'], masked[18:])
        self.assertEqual(self.store.source_get(self.args)['text'], text)
        matches = self.store.chat_retrieve({'query': '合成标记', 'libraryIds': ['default']})['results']
        self.assertTrue(matches)
        self.assertNotIn('98765', str(matches))
        self.assertEqual(redact_callbacks('https://example.test/普通文档'), 'https://example.test/普通文档')

    def test_invalid_parameters_and_timeout(self):
        for params in ({'offset': -1}, {'offset': len(self.text) + 1}, {'offset': False},
                       {'limit': 0}, {'limit': 12001}, {'chunk': 0}, {'chunk': 99}, {'chunk': True},
                       {'chunk': 1, 'pattern': '北岸'}, {'pattern': '('}, {'pattern': ' '},
                       {'pattern': 'x' * 201}, {'pattern': '北岸', 'contextLines': 11}):
            with self.assertRaises(ValueError):
                self.read(**params)
        self.store.db.execute('UPDATE sources SET preview=?', ('a' * 60 + '!',))
        with patch('chat_reader.REGEX_TIMEOUT', 0.35), self.assertRaisesRegex(ValueError, '超时'):
            self.read(pattern='(a+)+$')
        self.assertEqual(self.read(pattern='!')['totalMatchingLines'], 1)


if __name__ == '__main__':
    unittest.main()
