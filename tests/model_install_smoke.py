"""Test the owner-only installer in an isolated real DSH profile.

The default run stays offline. --online also installs the dependencies and Qwen
0.6B in a temporary workspace. --reuse-weights seeds the large ONNX file only.
"""
import argparse
import json
from pathlib import Path
import shutil
import sys
import tempfile
import time

from smoke import APP, Harness, MODEL
from chat_smoke import write_patch


def wait_for(host, job, terminal, timeout=60):
    started = time.monotonic()
    seen = set()
    while time.monotonic() - started < timeout:
        result = host.rpc('model_inventory')
        task = result['job']
        assert task['id'] == job['id']
        if task['message'] not in seen:
            print(task['message'], flush=True)
            seen.add(task['message'])
        assert task['percent'] is None or 0 <= task['percent'] <= 100
        if task['state'] not in ('running', 'cancelling'):
            assert task['state'] == terminal, task
            return result
        time.sleep(0.5)
    raise TimeoutError('Installer did not reach expected state')


def start(host, kind='local', **options):
    return host.rpc('model_install', kind=kind, vulkan=False, confirm=True, **options)['job']


def offline(profile):
    with tempfile.TemporaryDirectory(prefix='离线验证 KB ') as tmp:
        root = Path(tmp)
        patch = root / 'offline.yml'
        model = root / 'custom' / 'ONNX'
        patch.write_text(
            f'- id: local-knowledge\n  config:\n    model: {json.dumps(model.as_posix(), ensure_ascii=False)}\n'
            f'    python: {json.dumps(Path(sys.executable).as_posix(), ensure_ascii=False)}\n', encoding='utf8')
        with Harness(patch, profile) as host:
            args = dict(action='model_install', kind='local', confirm=True, check=True)
            assert host.http('POST', APP + '/rpc', json.dumps(args), anonymous=True)[0] in (401, 403)
            assert host.http('POST', APP + '/rpc', json.dumps(args), content_type='text/plain')[0] == 415
            for invalid in (dict(kind='../models'), dict(confirm=False), dict(vulkan=True),
                            dict(kind='all'), dict(url='https://example.invalid'), dict(workspace=tmp),
                            dict(check='true'), dict(kind='wemm', vulkan='0')):
                host.rpc(**{**args, **invalid}, expected=400)
            result = host.rpc('model_inventory')
            assert result['job'] is None and {m['kind'] for m in result['models']} == {'local', 'qwen4', 'wemm', 'gemma2'}
            assert not any(m['installed'] for m in result['models'])
            model.mkdir(parents=True)
            broken = model / 'tokenizer.json'
            broken.write_text('broken', encoding='ascii')
            # Failure must never overwrite an existing conflicting file.
            task = start(host, check=True)
            wait_for(host, task, 'failed')
            assert broken.read_bytes() == b'broken'
            assert not (root / '.test-home/knowledge/.venv').exists()
            assert host.rpc('catalog')['libraries'][0]['settings']['embedding']['kind'] == 'none'
            host.rpc('model_cancel', id=task['id'], expected=409)
        print('PASS access control, fixed model choices, custom paths and failed offline verification')


def online(profile, reuse_weights):
    with tempfile.TemporaryDirectory(prefix='首次安装 KB ') as tmp:
        root = Path(tmp)
        patch = root / 'fresh.yml'
        patch.write_text('[]\n', encoding='utf8')
        workspace = root / '.test-home/knowledge'
        model = workspace / 'models/Qwen3-Embedding-0.6B-ONNX'
        if reuse_weights:
            (model / 'onnx').mkdir(parents=True)
            shutil.copyfile(MODEL / 'onnx/model_quantized.onnx', model / 'onnx/model_quantized.onnx')
        with Harness(patch, profile) as host:
            lib = host.rpc('catalog')['libraries'][0]
            assert lib['settings']['embedding']['kind'] == 'none'
            source = host.upload(lib['id'], '手册.md', '青鸟园区每周二检查门禁。')
            task = start(host)
            host.rpc('model_install', kind='wemm', confirm=True, expected=409)
            host.rpc('model_cancel', id='stale', expected=409)
            host.rpc('model_cancel', id=task['id'])
            wait_for(host, task, 'cancelled', timeout=300)
            result = wait_for(host, start(host), 'done', timeout=1800)
            assert next(m for m in result['models'] if m['kind'] == 'local')['installed']
            assert (workspace / '.venv/pyvenv.cfg').exists()
            assert (model / 'tokenizer.json').is_file()
            assert host.rpc('catalog')['libraries'][0] == lib
            assert host.rpc('model_prepare', libraryId=lib['id'], kind='local')['ready']
            host.rpc('library_update', libraryId=lib['id'], settings={'embedding': 'local'})
            hits = host.rpc('recall', libraryId=lib['id'], query='门禁什么时候检查？')['results']
            assert hits[0]['sourceId'] == source['sourceId']
            wait_for(host, start(host, check=True), 'done')
        print('PASS cancellation, retry, download, verification, explicit switch and semantic recall')


def gguf(profile):
    """Download both native runtimes without downloading a second copy of the model weights."""
    with tempfile.TemporaryDirectory(prefix='GGUF 验证 ') as tmp:
        root = Path(tmp)
        models = root / 'models'
        for relative in ('WeMM-Embedding-Omni-0.9B-GGUF/language-Q6_K.gguf',
                         'WeMM-Embedding-Omni-0.9B-GGUF/mmproj.gguf',
                         'Qwen3-Embedding-4B-GGUF/Qwen3-Embedding-4B-Q4_K_M.gguf'):
            destination = models / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(MODEL.parent / relative, destination)
        with Harness(write_patch(root, models / MODEL.name), profile) as host:
            initial = host.rpc('model_inventory')
            assert all(not m['installed'] for m in initial['models'])
            task = host.rpc('model_install', kind='wemm', confirm=True, vulkan=True)['job']
            result = wait_for(host, task, 'done', timeout=600)
            assert all(row['installed'] and row['vulkanReady'] for row in result['models'] if row['kind'] != 'local')
            wait_for(host, start(host, kind='qwen4', check=True), 'done')
            for kind, dims in [('wemm', 1024), ('qwen4', 2560)]:
                probe = host.rpc('provider_probe', type='embedding', provider={'kind': kind})
                assert probe['available'] and probe['dimensions'] == dims
            assert not (root / '.venv').exists()
            print('PASS shared CPU + Vulkan downloads, both GGUF probes and external Python isolation')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('profile', nargs='?', default='kbtest')
    parser.add_argument('--online', action='store_true')
    parser.add_argument('--reuse-weights', action='store_true')
    parser.add_argument('--gguf-online', action='store_true')
    args = parser.parse_args()
    offline(args.profile)
    if args.online:
        online(args.profile, args.reuse_weights)
    if args.gguf_online:
        gguf(args.profile)
