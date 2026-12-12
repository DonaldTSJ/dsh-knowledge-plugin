"""Verify the installed bundle using default paths on a clean real DSH host."""
from pathlib import Path
import subprocess
import sys
import tempfile

from smoke import Harness


def run(profile):
    with tempfile.TemporaryDirectory(prefix='DSH 初装 ') as tmp:
        root = Path(tmp)
        home = root / '.test-home'
        workspace = home / 'knowledge'
        patch = root / 'empty.yml'
        patch.write_text('[]\n', encoding='utf-8')
        with Harness(patch, profile) as host:
            value = host.rpc('catalog')
            assert value['defaultEmbedding'] == 'none'
            assert (workspace / '.dsh-knowledge/v2/index.sqlite').is_file()
            assert not (root / '.dsh-knowledge').exists()
            source = host.upload('default', '巡检.md', '青鸟门禁在每周二进行测试。')
            assert host.rpc('recall', libraryId='default', query='青鸟门禁')['results'][0]['sourceId'] == source['sourceId']
        # Exercise automatic detection of the installed environment without pip or a download.
        subprocess.run([sys.executable, '-m', 'venv', '--without-pip', str(workspace / '.venv')], check=True)
        with Harness(patch, profile) as host:
            assert host.rpc('recall', libraryId='default', query='青鸟门禁')['results'][0]['sourceId'] == source['sourceId']
            assert not (workspace / 'models').exists()
        print('PASS clean install, default data directory, upload, keyword recall and restart without packages')


if __name__ == '__main__':
    run(sys.argv[1] if len(sys.argv) > 1 else 'kbtest')
