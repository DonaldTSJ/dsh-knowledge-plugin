"""Exercise first use with no site packages, no model files and no pre-existing database."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


class PortableTest(unittest.TestCase):
    def test_clean_worker(self):
        with tempfile.TemporaryDirectory(prefix="KB 空白 ") as tmp:
            workspace = Path(tmp)
            worker = Path(__file__).resolve().parents[1] / 'worker.py'
            args = [sys.executable, '-B', '-S', '-X', 'utf8', str(worker), '--workspace', tmp,
                    '--model', str(workspace / 'models' / 'missing'),
                    '--library', str(workspace / 'private' / 'index.sqlite')]

            def call(action, fail=False, **kwargs):
                result = subprocess.run(args, input=json.dumps(dict(action=action, **kwargs)),
                                        cwd=tmp, encoding='utf-8', capture_output=True, timeout=20)
                self.assertEqual(result.returncode, int(fail), result.stderr)
                return result.stderr if fail else json.loads(result.stdout)

            catalog = call('catalog')
            self.assertEqual(catalog['defaultEmbedding'], 'none')
            self.assertEqual(catalog['libraries'][0]['settings']['embedding']['kind'], 'none')
            source = call('note_import', libraryId='default', name='维护日历', text='青鸟园区周二检查门禁。')
            items = call('recall', libraryId='default', query='青鸟园区')['results']
            self.assertEqual(items[0]['sourceId'], source['sourceId'])
            other = call('library_create', name='空库')['library']
            self.assertEqual(other['settings']['embedding']['kind'], 'none')
            self.assertEqual(call('recall', libraryId=other['id'], query='青鸟园区')['results'], [])
            message = call('model_status', libraryId='default', kind='local', fail=True)
            self.assertIn('setup_kb.py', message)
            self.assertEqual(call('catalog')['libraries'][0], catalog['libraries'][0])
            self.assertFalse((workspace / 'models').exists())


if __name__ == '__main__':
    unittest.main()
