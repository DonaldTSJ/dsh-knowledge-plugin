"""Read worker contract tests using only a temporary, keyword-only index."""

import io
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import worker


class WarmWorkerTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.index = self.root / 'index.sqlite'
        self.model = self.root / 'models' / 'fixture'
        self.model.mkdir(parents=True)
        db = sqlite3.connect(self.index)
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row
        self.store = worker.LibraryStore(db, self.root, self.index, self.model)
        self.addCleanup(self.store.model.close)
        self.store.model.get_tokenizer = lambda: None
        self.store.initialize()
        self.store.dispatch(dict(action='library_update', libraryId='default',
                                 settings={'embedding': {'kind': 'none'}}))
        self.store.dispatch(dict(action='note_import', libraryId='default',
                                 name='演练', text='北岸通知需在十五分钟内发送。'))
        self.grant = dict(action='scope_set', type='agent', id='fixture', libraryIds=['default'])
        self.store.dispatch(self.grant)
        self.query = dict(action='chat_retrieve', query='北岸通知', sessionId='one',
                          agentId='one', presetId='fixture', libraryIds=['default'])

    def cli(self, *requests, warm):
        command = [sys.executable, '-B', '-X', 'utf8', ROOT / 'worker.py',
                   '--workspace', self.root, '--library', self.index, '--model', self.model]
        if warm:
            command.append('--serve-reads')
        data = ''.join(json.dumps(r) + '\n' for r in requests).encode()
        return subprocess.run(command, input=data, capture_output=True, timeout=30)

    def serve(self, requests):
        # Yield the next request only after the preceding one has finished.
        args = SimpleNamespace(workspace=self.root, library=self.index, model=self.model,
                               legacy_library=None)
        lines = ((json.dumps(r) + '\n').encode() for r in requests)
        with patch.object(sys, 'stdin') as stdin, patch.object(sys, 'stdout', io.StringIO()) as out:
            stdin.buffer.readline.side_effect = lambda size: next(lines, b'')
            self.assertEqual(worker.serve_reads(args), 0)
        return [json.loads(line)['result'] for line in out.getvalue().splitlines()]

    def test_cli_matches_one_shot_for_hits_misses_and_repeat(self):
        requests = [self.query, dict(self.query, query='absent-219'), self.query]
        expected = []
        for request in requests:
            result = self.cli(request, warm=False)
            self.assertEqual(result.returncode, 0, result.stderr)
            expected.append(json.loads(result.stdout))
        self.assertIn('十五分钟', expected[0]['results'][0]['text'])
        self.assertEqual(expected[1]['results'], [])
        warm = self.cli(*requests, warm=True)
        self.assertEqual(warm.returncode, 0, warm.stderr)
        self.assertEqual([json.loads(line) for line in warm.stdout.splitlines()],
                         [{'result': item} for item in expected])

    def test_revoke_and_restore_after_repeated_search(self):
        def sequence():
            yield self.query
            yield self.query
            self.store.dispatch(dict(self.grant, libraryIds=[]))
            yield self.query
            self.store.dispatch(self.grant)
            yield self.query
            self.store.dispatch(dict(action='chat_scope', sessionId='one', libraryIds=[]))
            yield self.query

        first, repeat, revoked, restored, deselected = self.serve(sequence())
        self.assertTrue(first['results'])
        self.assertEqual(first, repeat)
        self.assertEqual(restored, first)
        for response in (revoked, deselected):
            self.assertEqual(response['libraryIds'], [])
            self.assertEqual(response['results'], [])

    def test_disable_auto_recall_keeps_explicit_search(self):
        def sequence():
            yield dict(self.query, automatic=True)
            self.store.dispatch(dict(self.grant, autoRecall=False))
            yield dict(self.query, automatic=True)
            yield dict(self.query, history=[], pins=[])
            yield self.query

        before, disabled, legacy, explicit = self.serve(sequence())
        self.assertTrue(before['results'])
        self.assertEqual(disabled, dict(libraryIds=['default'], results=[], autoRecall=False))
        self.assertEqual(legacy, disabled)
        self.assertEqual(explicit, before)

    def test_cli_refuses_scope_write(self):
        result = self.cli(self.query, dict(self.grant, libraryIds=[]), warm=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b'Expected chat_retrieve', result.stderr)
        self.assertEqual(len(result.stdout.splitlines()), 1)
        self.assertTrue(self.store.chat_retrieve(self.query)['results'])

    def test_model_reused_then_replaced_on_file_changes(self):
        def sequence():
            yield self.query
            yield self.query
            for file in (self.model / 'tokenizer.json', self.model / 'onnx/model_quantized.onnx',
                         self.model.parent / worker.GGUF_PATHS['wemm'][0], self.model / 'test.litertlm'):
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_bytes(b'fixture')
                yield self.query
                file.write_bytes(b'updated fixture')
                yield self.query

        # Observe only the retained model, not LibraryStore's per-request wrapper.
        with patch.object(worker, 'LocalModel', wraps=worker.LocalModel) as create:
            results = self.serve(sequence())
        self.assertEqual(len(results), 10)
        self.assertTrue(all(r == results[0] and not r.get('warnings') for r in results))
        self.assertEqual(create.call_count, 9)


if __name__ == '__main__':
    unittest.main()
