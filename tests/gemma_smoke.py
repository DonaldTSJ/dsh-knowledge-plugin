"""Exercise real LiteRT-LM weights in an isolated installed DSH profile."""
from contextlib import closing
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory

from chat_smoke import write_patch
from model_install_smoke import start, wait_for
from smoke import Harness


def run(profile):
    with TemporaryDirectory(prefix='kb-gemma-') as tmp:
        root = Path(tmp)
        patch = write_patch(root)
        query = '乘坐飞机之前去哪里办理登机手续？'
        with Harness(patch, profile) as host:
            gemma = next(m for m in host.rpc('model_inventory')['models'] if m['kind'] == 'gemma2')
            assert gemma['installed'] and not gemma['vulkanReady'], gemma
            host.rpc('model_install', kind='gemma2', confirm=True, vulkan=True, expected=400)
            wait_for(host, start(host, kind='gemma2', check=True), 'done')
            probe = host.rpc('provider_probe', type='embedding', provider={'kind': 'gemma2'})
            assert probe['dimensions'] == 768 and probe['device'] == 'CPU', probe
            print('PASS inventory, offline verification and CPU probe', probe)
            a = host.upload('default', '甲.md', '旅客应前往机场航站楼的航空公司柜台值机并托运行李。')
            host.upload('default', '乙.md', '猫咪爱吃鱼肉和鸡肉，每天需要补充水分。')
            kw = dict(libraryId='default', query=query, recordHistory=False)
            host.rpc('library_update', libraryId='default', settings={'embedding': 'none'})
            assert not host.rpc('recall', **kw)['results']
            state = host.rpc('model_prepare', libraryId='default', kind='gemma2')
            assert state['ready'] and state['dimensions'] == 768 and state['embedded'] == 2, state
            host.rpc('library_update', libraryId='default', settings={'embedding': 'gemma2'})
            assert host.rpc('recall', **kw)['results'][0]['sourceId'] == a['sourceId']
            b = host.upload('default', '丙.md', '马拉松长跑比赛在周日清晨举行。')
            with closing(sqlite3.connect(root / '.dsh-knowledge/v2/index.sqlite')) as db:
                key, size = db.execute('SELECT model_key,length(embedding) FROM chunks WHERE source_id=?',
                                       (b['sourceId'],)).fetchone()
                assert key.startswith('gemma2:') and size == 768 * 4
            print('PASS new and existing documents, semantic recall with zero keyword hits')
        with Harness(patch, profile) as host:
            assert host.rpc('recall', **kw)['results'][0]['sourceId'] == a['sourceId']
            print('PASS restart with retained Gemma index')


if __name__ == '__main__':
    run(sys.argv[1] if len(sys.argv) > 1 else 'kbtest')
