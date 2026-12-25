"""Exercise the actual model manager using a local DSH and a synthetic document.

By default, verify an existing installation offline. --online downloads only the
tokenizer to a disposable model directory with a copy of the real ONNX file.
"""
import argparse
from pathlib import Path
import shutil
import tempfile
from urllib.parse import quote, urlsplit

from playwright.sync_api import expect, sync_playwright

from chat_smoke import write_patch
from smoke import APP, Harness, MODEL


def exercise(page, host, online):
    def button(parent, label):
        return parent.get_by_role('button', name=label, exact=True)

    page.add_locator_handler(page.get_by_text('预览版说明', exact=True).first, lambda: button(page, '继续').first.click())
    page.get_by_text('本地知识库', exact=True).first.click()
    button(page, '设置').click()
    button(page, '模型下载与管理').click()
    dialog = page.get_by_role('dialog', name='模型下载与管理')
    expect(dialog).to_be_visible()
    for name in ('Qwen3-Embedding-0.6B', 'Qwen3-Embedding-4B', 'WeMM-Embedding-Omni-0.9B', 'EmbeddingGemma 2 740M'):
        expect(dialog.get_by_role('group', name=name)).to_be_visible()
    local = dialog.get_by_role('group', name='Qwen3-Embedding-0.6B')
    if online:
        wemm = dialog.get_by_role('group', name='WeMM-Embedding-Omni-0.9B')
        button(wemm, '下载模型').click()
        wemm.get_by_role('checkbox').check()
        button(wemm, '返回').click()
        assert host.rpc('model_inventory')['job'] is None
        button(local, '下载模型').click()
        with page.expect_response(lambda r: r.url.endswith(APP + '/rpc')
                                  and r.request.post_data_json.get('action') == 'model_install') as started:
            button(local, '确认下载').click()
        assert started.value.ok
        expect(local.get_by_role('progressbar')).to_be_visible()
        button(dialog, '关闭').click()
        button(page, '资料').click()
        button(page, '设置').click()
        button(page, '模型下载与管理').click()
        expect(button(local, '选用')).to_be_visible(timeout=150_000)
        assert host.rpc('model_inventory')['job']['state'] == 'done'
    button(local, '校验文件').click()
    expect(local).to_contain_text('校验通过', timeout=45_000)
    assert host.rpc('catalog')['libraries'][0]['settings']['embedding']['kind'] == 'none'
    button(local, '选用').click()
    expect(dialog).to_be_hidden()
    assert host.rpc('catalog')['libraries'][0]['settings']['embedding']['kind'] == 'none'
    button(page, '保存设置').click()
    expect(page.get_by_text('已切换到', exact=False)).to_be_visible(timeout=45_000)
    assert host.rpc('catalog')['libraries'][0]['settings']['embedding']['kind'] == 'local'
    assert host.rpc('model_status', libraryId='default', kind='local')['ready']
    print('PASS model manager, verification, explicit selection, index preparation and switch')


def run(profile, online):
    with tempfile.TemporaryDirectory(prefix='KB 模型面板 ') as tmp:
        root = Path(tmp)
        model = MODEL
        if online:
            model = root / 'custom-models/Qwen3-Embedding-0.6B-ONNX'
            (model / 'onnx').mkdir(parents=True)
            shutil.copyfile(MODEL / 'onnx/model_quantized.onnx', model / 'onnx/model_quantized.onnx')
        with Harness(write_patch(root, model), profile) as host, sync_playwright() as p:
            host.rpc('library_update', libraryId='default', settings={'embedding': 'none'})
            host.upload('default', '园区.md', '天青园区入口在北面。')
            browser = p.chromium.launch(headless=True, channel='chrome')
            try:
                page = browser.new_page(locale='zh-CN')
                errors = []
                page.on('pageerror', lambda error: errors.append(type(error).__name__))
                authority = f'127.0.0.1:{host.port}'
                page.route('**/*', lambda route:
                           route.continue_() if urlsplit(route.request.url).netloc == authority else route.abort())
                page.goto(f"http://{authority}/?token={quote(host.token, safe='')}", wait_until='domcontentloaded')
                exercise(page, host, online)
                assert not errors, errors
            finally:
                browser.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('profile', nargs='?', default='kbtest')
    parser.add_argument('--online', action='store_true')
    args = parser.parse_args()
    run(args.profile, args.online)
