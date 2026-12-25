"""Exercise the same process protocol used by DSH, with tiny synthetic model files."""
from contextlib import redirect_stdout
import hashlib
from io import BytesIO, StringIO
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import URLError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import setup_kb as setup


class SetupTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory(prefix='模型检验 ')
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.model = self.root / '自定义 目录' / '本地模型'
        self.args = ['--workspace', str(self.root), '--model-path', str(self.model)]
        self.content = b'dsh-demo' * 160_000
        self.name = 'sample.onnx'
        self.path = self.model / self.name
        self.url = 'https://huggingface.co/example/local/resolve/test-version/sample.onnx'
        self.manifest = ('example/local', 'test-version', {
            self.name: (len(self.content), hashlib.sha256(self.content).hexdigest())})

    def invoke(self, *args, code=0):
        out = StringIO()
        with patch.dict(setup.MODELS, local=self.manifest), redirect_stdout(out), \
                patch.object(sys, 'argv', ['setup_kb.py', *self.args, '--events', '--skip-deps', *args]):
            self.assertEqual(setup.main(), code, out.getvalue())
        return [json.loads(line) for line in out.getvalue().splitlines()]

    def process(self, *args, code=0):
        result = subprocess.run([sys.executable, '-B', '-S', '-X', 'utf8', setup.__file__, *self.args, *args],
                                cwd=self.root, encoding='utf-8', capture_output=True, timeout=15)
        self.assertEqual(result.returncode, code, result.stderr or result.stdout)
        self.assertEqual(result.stderr, '')
        return [json.loads(line) for line in result.stdout.splitlines()]

    def test_inventory_read_only_external_python(self):
        rows = self.process('--inventory', '--external-python')[0]['models']
        self.assertEqual([row['kind'] for row in rows], ['local', 'qwen4', 'wemm', 'gemma2'])
        for row in rows:
            self.assertEqual(row['size'], row['remaining'])
            self.assertFalse(row['installed'] or row['verified'] or row['supported'] or row['depsReady'])
            self.assertTrue(row['reason'])
        self.assertEqual(list(self.root.iterdir()), [])
        error = self.process('--events', '--external-python', code=1)[-1]
        self.assertIn('Python', error['message'])
        self.assertFalse((self.root / '.venv').exists())
        self.assertFalse(self.model.exists())

    def test_existing_size_is_not_hash_verification(self):
        self.model.mkdir(parents=True)
        self.path.write_bytes(b'?' * len(self.content))
        with patch.object(setup, 'urlopen') as network, patch.object(setup, 'available_modules',
                                                                    return_value=set(setup.MODULES)):
            row = self.invoke('--inventory')[0]['models'][0]
            self.assertTrue(row['installed'])
            self.assertFalse(row['verified'])
            self.assertEqual(row['remaining'], 0)
            errors = self.invoke('--check', code=1)
            network.assert_not_called()
            self.assertIn('SHA-256', errors[-1]['message'])
            self.assertEqual(self.path.read_bytes(), b'?' * len(self.content))
            self.assertFalse((self.root / '.dsh-kb-install.lock').exists())

    def test_valid_download_check_and_reuse(self):
        with patch.object(setup, 'urlopen', return_value=BytesIO(self.content)) as network:
            records = self.invoke()
            self.assertEqual(network.call_args.args[0].full_url, self.url)
            self.assertEqual(self.path.read_bytes(), self.content)
            percentages = [row['percent'] for row in records if row['percent'] is not None]
            self.assertEqual(percentages, sorted(percentages))
            self.assertTrue(any(0 < n < 99 for n in percentages))
            self.assertEqual(percentages[-1], 100)
            self.assertEqual(self.invoke('--check')[-1]['percent'], 100)
            self.assertEqual(self.invoke()[-1]['percent'], 100)
            network.assert_called_once()

    def test_wrong_size_or_digest_never_published(self):
        for invalid in (b'bad', self.content + b'bad', b'!' * len(self.content)):
            with patch.object(setup, 'urlopen', return_value=BytesIO(invalid)):
                self.assertIsNone(self.invoke(code=1)[-1]['percent'])
            self.assertEqual(list(self.model.iterdir()), [])
        self.path.write_bytes(b'keep')
        with patch.object(setup, 'urlopen') as network:
            self.invoke(code=1)
            network.assert_not_called()
        self.assertEqual(self.path.read_bytes(), b'keep')

    def test_cancel_before_and_during_download(self):
        cancel = self.root / 'cancel'
        cancel.touch()
        message = self.process('--events', '--skip-deps', '--cancel-file', str(cancel), code=130)[-1]
        self.assertIn('取消', message['message'])
        self.assertFalse(self.model.exists())
        cancel.unlink()

        class CancelOnRead(BytesIO):
            def read(self, size=-1):
                cancel.touch()
                return super().read(size)

        with patch.object(setup, 'urlopen', return_value=CancelOnRead(self.content)):
            result = self.invoke('--cancel-file', str(cancel), code=130)
            self.assertIn('取消', result[-1]['message'])
        self.assertEqual(list(self.model.iterdir()), [])

    def test_workspace_busy_and_release(self):
        with setup.install_lock(self.root):
            busy = self.process('--events', '--skip-deps', '--models', 'none', code=1)
            self.assertIn('已有安装任务', busy[-1]['message'])
        self.assertEqual(self.process('--events', '--skip-deps', '--models', 'none')[-1]['percent'], 100)

    def test_error_never_exposes_details(self):
        with patch.object(setup, 'urlopen', side_effect=URLError('private-location?secret=unsafe')):
            events = str(self.invoke(code=1))
            self.assertNotIn('private-location', events)
            self.assertNotIn(self.root.name, events)
            self.assertIn('网络', events)

    def test_only_managed_venv_can_recover(self):
        folder = self.root / '.venv'
        folder.mkdir()
        with patch.object(setup.venv, 'create', side_effect=OSError('fake failure')) as create:
            self.process('--events', '--models', 'none', code=1)
            self.assertEqual(list(folder.iterdir()), [])
            (folder / setup.OWNER).touch()
            with self.assertRaises(OSError), redirect_stdout(StringIO()):
                setup.dependencies(self.root, False, False, {'local'}, setup.Progress(True))
            create.assert_called_once_with(folder, with_pip=True)


if __name__ == '__main__':
    unittest.main()
