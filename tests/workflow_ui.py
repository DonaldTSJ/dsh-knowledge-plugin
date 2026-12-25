"""Exercise the installed DSH bundle with a real desktop host, offline provider and throwaway files."""
import argparse
from io import BytesIO
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time
from urllib.parse import quote, urlsplit
from playwright.sync_api import expect, sync_playwright

from chat_smoke import write_patch
from reader_test import sample_word
from smoke import APP, Harness, TOKEN_PATTERN


OUTPUT = Path(os.environ['KB_ARTIFACTS']) if os.environ.get('KB_ARTIFACTS') else None


def capture(page, name):
    if OUTPUT:
        OUTPUT.mkdir(exist_ok=True,parents=True)
        page.screenshot(path=OUTPUT/(name+'.png'),animations='disabled')


def button(parent, name):
    return parent.get_by_role('button',name=name,exact=True)


def dialog(page, name):
    return page.get_by_role('dialog',name=name,exact=True)


def imports(page, files):
    data = [{'name':name, 'mimeType':'application/octet-stream',
             'buffer':body if isinstance(body,bytes) else body.encode()} for name,body in files]
    page.get_by_label('选择文档',exact=True).set_input_files(data)
    button(page,'导入').click()


def finished(page,count=1,timeout=75000):
    expect(page.locator('.kb-task-bar')).to_contain_text(f'已完成  {count} / {count}',timeout=timeout)
    expect(button(page,'选择文件')).to_be_enabled(timeout=20000)


def home(page):
    page.get_by_text('本地知识库',exact=True).first.click()
    expect(page.get_by_role('heading',name='默认知识库',exact=True)).to_be_visible(timeout=20000)
    expect(button(page,'选择文件')).to_be_enabled(timeout=20000)


def no_clipping(page):
    width = page.viewport_size['width']
    for selector in ['.dsh-kb .kb-reader[open]', '.kb-reader .kb-modal-head','.kb-reader .kb-read-controls',
                     '.kb-browser', '.kb-work', '.dsh-kb .kb-table-wrap', '.kb-reader [aria-label="关闭"]']:
        node = page.locator(selector).first
        if not node.count() or not node.is_visible():
            continue
        left,right,visible,scroll = node.evaluate("""el => {
          const rect=el.getBoundingClientRect()
          return [rect.left,rect.right,el.clientWidth,el.scrollWidth]
        }""")
        assert left>=-2 and right<=width+2 and scroll<=visible+3, (selector,width,left,right,visible,scroll)


def read_documents(page,host,workspace):
    from PIL import Image
    home(page)
    expect(page.locator('.kb-browser input[type=file]:visible')).to_have_count(0)
    expect(button(page,'选择文件夹')).to_be_visible()
    pdf = BytesIO()
    Image.new('RGB',(1050,880),'#ddf1ff').save(pdf,'PDF',save_all=True,append_images=[Image.new('RGB',(960,640),'#f3e3dc')])
    imports(page,[('双页说明.pdf',pdf.getvalue()),('交接复核手册.docx',sample_word()),('阅读演练.md',
        '# 复核说明\n\n| 字段 | 规则 |\n| --- | --- |\n| **复核人** | 第一行<br>第二行 |\n\n'
        '[查看说明](https://example.invalid/guide)\n[危险](javascript:alert)\n\n'
        + '\n\n'.join(f'段落 {i} · 模拟交接记录，留作滚动检查。' for i in range(130)))])
    finished(page,3)
    expect(button(page,'交接复核手册.docx')).to_be_visible()
    button(page,'交接复核手册.docx').click()
    reader = dialog(page,'交接复核手册.docx')
    expect(reader.locator('.kb-office h1')).to_have_text('演练手册 · 交接与复核')
    expect(reader.locator('td[colspan="2"]')).to_contain_text('资料交接清单')
    expect(reader.get_by_text('仅供演练',exact=True)).to_have_css('background-color','rgb(255, 243, 146)')
    expect(reader.locator('img')).to_have_count(1)
    page.wait_for_function('() => document.querySelector(".kb-office img")?.naturalWidth === 700')
    expect(reader.locator('a[href^="javascript"]')).to_have_count(0)
    no_clipping(page)
    capture(page,'reader-docx')
    controls = reader.locator('.kb-modal-head')
    y = controls.bounding_box()['y']
    width = reader.locator('img').bounding_box()['width']
    reader.get_by_label('文档缩放',exact=True).fill('174')
    expect(button(reader,'174%')).to_be_visible()
    assert abs(reader.locator('img').bounding_box()['width']/width-1.74)<.025
    reader.locator('.kb-reader-body').evaluate('el => el.scrollTop = el.scrollHeight')
    assert abs(controls.bounding_box()['y']-y)<1
    expect(button(reader,'关闭')).to_be_in_viewport()
    capture(page,'reader-zoom')
    button(reader,'174%').click()
    page.keyboard.press('Control+f')
    field = reader.get_by_role('searchbox',name='在本页查找')
    expect(field).to_be_focused()
    field.fill('复核')
    expect(reader.locator('mark[aria-current]')).to_have_count(1)
    field.press('Enter')
    button(reader,'放大窗口').click()
    expect(button(reader,'还原窗口')).to_be_visible()
    button(reader,'还原窗口').click()
    for width,height in [(900,715),(545,670),(420,600)]:
        page.set_viewport_size({'width':width,'height':height})
        page.wait_for_timeout(280)
        no_clipping(page)
        if width==545:
            capture(page,'reader-narrow')
    page.set_viewport_size({'width':1440,'height':960})
    button(reader,'解析正文').click()
    expect(reader.locator('.kb-paper')).to_contain_text('DP-734')
    button(reader,'检索片段').click()
    expect(reader.locator('.kb-chunks')).to_contain_text('DP-734')
    page.keyboard.press('Escape')
    expect(reader).to_be_hidden()
    button(page,'双页说明.pdf').click()
    reader = dialog(page,'双页说明.pdf')
    img = reader.locator('.kb-page-image img')
    expect(img).to_have_attribute('alt','原件第 1 页')
    page.wait_for_function('() => document.querySelector(".kb-page-image img")?.naturalWidth > 1600')
    width = img.bounding_box()['width']
    reader.get_by_label('文档缩放',exact=True).fill('174')
    expect(button(reader,'174%')).to_be_visible()
    assert abs(img.bounding_box()['width']/width-1.74)<.035
    button(reader,'下一页').click()
    expect(img).to_have_attribute('alt','原件第 2 页')
    page.wait_for_function('() => document.querySelector(".kb-page-image img")?.naturalWidth > 1600')
    expect(button(reader,'174%')).to_be_visible()
    expect(button(reader,'下一页')).to_be_disabled()
    expect(button(reader,'关闭')).to_be_in_viewport()
    page.keyboard.press('Escape')
    button(page,'阅读演练.md').click()
    reader = dialog(page,'阅读演练.md')
    expect(reader.locator('.kb-rich table')).to_have_count(1)
    expect(reader.locator('.kb-rich strong')).to_have_text('复核人')
    expect(reader.locator('.kb-rich td br')).to_have_count(1)
    expect(reader.locator('.kb-rich a')).to_have_count(1)
    assert '**' not in reader.locator('.kb-rich').inner_text()
    assert '<br>' not in reader.locator('.kb-rich').inner_text()
    body = reader.locator('.kb-reader-body')
    body.evaluate('el=>el.scrollTop=810')
    button(reader,'检索片段').click()
    expect(reader.locator('.kb-chunks')).to_be_visible()
    button(reader,'原文预览').click()
    expect(reader.locator('.kb-rich table')).to_have_count(1)
    assert abs(body.evaluate('el=>el.scrollTop')-810)<4, ('scroll position lost',body.evaluate('el=>el.scrollTop'))
    page.keyboard.press('Escape')
    button(page,'召回测试').click()
    page.get_by_role('searchbox',name='召回查询').fill('DP-734')
    button(page,'召回').click()
    result = page.get_by_role('region',name='召回结果')
    button(result,'交接复核手册.docx').first.click()
    expect(dialog(page,'交接复核手册.docx').locator('[data-kb-anchor]')).to_contain_text('DP-734')
    page.keyboard.press('Escape')
    button(page,'资料').click()
    print('PASS reader, DOCX styling, drawing, two-page PDF, 174% measured image scale, responsive controls, Markdown, scroll restoration, recall anchor',flush=True)


def batch(page,host,workspace):
    home(page)
    folder = workspace/'演练目录'
    folder.mkdir()
    for i in range(612):
        (folder/f'手册{i:03}.md').write_text(f'# 操作手册 {i:03}\n\n模拟记录 {i}。',encoding='utf8')
    picker = page.get_by_label('选择目录',exact=True)
    picker.set_input_files(str(folder))
    expect(page.get_by_text('待导入 612 份',exact=True)).to_be_visible(timeout=30000)
    button(page,'导入').click()
    preview = dialog(page,'确认导入')
    expect(preview).to_contain_text('新路径 612')
    button(preview,'确认导入').click()
    button(page,'暂停').click(timeout=120000)
    expect(page.locator('.kb-task-bar')).to_contain_text('已暂停',timeout=40000)
    paused = host.rpc('task_list',libraryId='default')['tasks'][0]
    assert paused['counts'].get('waiting',0)>0 and paused['state']=='paused'
    button(page,'召回测试').click()
    expect(button(page,'继续任务')).to_be_visible()
    button(page,'资料').click()
    button(page,'继续任务').click()
    expect(page.locator('.kb-task-bar')).not_to_contain_text('已暂停',timeout=30000)
    page.reload(wait_until='domcontentloaded')
    home_after = page.get_by_role('heading',name='默认知识库',exact=True)
    if not home_after.count():
        page.get_by_text('本地知识库',exact=True).first.click()
    finished(page,612,240000)
    expect(page.locator('.kb-explorer')).to_contain_text('全库 614 份')
    expect(button(page,'演练目录')).to_be_visible()
    button(page,'演练目录').click()
    btn = button(page,'选择本层文件（612）')
    expect(btn).to_be_enabled()
    box = page.get_by_role('checkbox',name='选择本页文件')
    first = page.locator('.kb-table tbody input[type=checkbox]').first
    first.check()
    assert box.evaluate('el=>el.indeterminate') and not box.is_checked()
    box.check()
    expect(page.locator('.kb-selection')).to_contain_text('已选 50 份')
    button(page,'下一页').click()
    expect(page.get_by_label('资料列表页码',exact=True)).to_have_value('2')
    first.check()
    expect(page.locator('.kb-selection')).to_contain_text('已选 51 份')
    expect(page.locator('.kb-selection')).to_contain_text('50 份不在本页')
    btn.click()
    expect(page.locator('.kb-selection')).to_contain_text('已选 612 份')
    capture(page,'batch-612')
    button(page,'移入回收站').click()
    remove = dialog(page,'移入回收站')
    expect(remove.locator('li')).to_have_count(612)
    expect(remove).not_to_contain_text('外部资料')
    button(remove,'取消').click()
    button(page,'清空已选').click()
    button(page,'名称').click()
    expect(button(page,'手册000.md')).to_be_visible()
    query = page.get_by_role('searchbox',name='搜索资料')
    query.fill('手册60')
    expect(page.locator('.kb-table tbody tr')).to_have_count(10)
    box.check()
    expect(page.locator('.kb-selection')).to_contain_text('已选 10 份')
    button(page,'移入回收站').click()
    expect(remove.locator('li')).to_have_count(10)
    button(remove,'确认移入回收站').click()
    expect(page.locator('.kb-explorer')).to_contain_text('全库 604 份')
    button(page,'撤销上次移除（10）').click()
    finished(page,10)
    expect(page.locator('.kb-table tbody tr')).to_have_count(10)
    assert host.rpc('source_browse',libraryId='default',folder='演练目录')['total']==612
    assert host.rpc('source_browse',libraryId='default')['total']==2
    button(page,'清除筛选').click()
    expect(button(page,'选择本层文件（612）')).to_be_enabled()
    first.check()
    button(page,'移入回收站').click()
    button(remove,'确认移入回收站').click()
    button(page,'回收站 · 1').click()
    trash = dialog(page,'回收站')
    expect(trash.locator('.kb-trash li')).to_have_count(1)
    button(trash,'恢复').click()
    button(dialog(page,'恢复资料'),'确认恢复').click()
    finished(page,1)
    expect(page.locator('.kb-explorer')).to_contain_text('全库 614 份')
    button(page,'全部资料').click()
    expect(page.locator('.kb-table .kb-folder')).to_be_visible()
    scope_box = page.get_by_role('checkbox',name='选择整个文件夹 演练目录')
    scope_box.click()
    expect(scope_box).to_be_checked()
    expect(page.locator('.kb-selection')).to_contain_text('已选 612 份')
    button(page,'清空已选').click()
    button(page,'演练目录').click()
    expect(button(page,'选择本层文件（612）')).to_be_enabled()
    expect(button(page,'重命名资料 手册000.md')).to_be_visible()
    button(page,'重命名资料 手册000.md').click()
    rename = dialog(page,'重命名资料')
    rename.get_by_label('资料名称',exact=True).fill('新版手册.md')
    button(rename,'保存名称').click()
    query.fill('新版手册')
    expect(button(page,'新版手册.md')).to_be_visible()
    assert (folder/'手册000.md').is_file()
    button(page,'清除筛选').click()
    expect(page.locator('.kb-table tbody tr')).to_have_count(50)
    button(page,'收起').first.click()
    capture(page,'files')
    for width,height in [(1130,810),(910,785),(720,805),(550,730)]:
        page.set_viewport_size({'width':width,'height':height})
        page.wait_for_timeout(350)
        no_clipping(page)
        if width in (910,550):
            if button(page,'＋ 导入资料').is_visible():
                button(page,'＋ 导入资料').click()
                expect(button(page,'选择文件夹')).to_be_visible()
                button(page,'收起导入').click()
            expect(page.locator('.kb-table tbody tr').first).to_be_in_viewport()
            capture(page,f'files-{width}')
    page.set_viewport_size({'width':1440,'height':960})
    page.emulate_media(color_scheme='dark')
    page.wait_for_timeout(500)
    assert page.evaluate('window.matchMedia("(prefers-color-scheme: dark)").matches')
    capture(page,'files-system-dark')
    assert not list((workspace/'.dsh-knowledge/staging-v1').glob('*/*.part'))
    print('PASS 612-file folder transfer, pause, reload, resume, 13 pages, mixed selection, filters, undo, trash, rename, narrow layout',flush=True)


def mistakes(page,host,workspace):
    home(page)
    imports(page,[('状态说明.md','v1 原始记录'),('状态说明.md','v2 同批重复'),('空文件.md',''),('不支持.abc','unsupported')])
    preview = dialog(page,'确认导入')
    for reason in ['本批路径重复','空文件','不支持的格式']:
        expect(preview).to_contain_text(reason)
    button(preview,'确认导入').click()
    finished(page)
    sid = host.rpc('source_browse',libraryId='default',query='状态说明')['sources'][0]['id']
    imports(page,[('状态说明.md','v2 内容更新')])
    expect(preview.get_by_label('同路径资料')).to_have_value('skip')
    button(preview,'确认导入').click()
    expect(page.locator('.kb-task-bar')).to_contain_text('跳过 1',timeout=30000)
    assert host.rpc('source_get',libraryId='default',sourceId=sid)['text']=='v1 原始记录'
    imports(page,[('状态说明.md','v2 内容更新')])
    preview.get_by_label('同路径资料').select_option('replace')
    button(preview,'确认替换并导入').click()
    expect(page.locator('.kb-task-bar')).to_contain_text('替换 1',timeout=30000)
    assert host.rpc('source_trash',libraryId='default')['items'][0]['id']==sid
    imports(page,[('状态说明.md','v3 并存')])
    preview.get_by_label('同路径资料').select_option('keep')
    button(preview,'确认导入').click()
    expect(button(page,'状态说明.md')).to_have_count(2,timeout=30000)
    imports(page,[('状态说明.md','v4 不得替换')])
    preview.get_by_label('同路径资料').select_option('replace')
    expect(button(preview,'确认替换并导入')).to_be_disabled()
    button(preview,'返回').click()
    button(page,'清空选择').click() if button(page,'清空选择').is_visible() else None
    if page.locator('.kb-files summary').count():
        page.locator('.kb-files summary').click()
        button(page,'清空选择').click()
    imports(page,[('格式损坏.docx',b'not a document'),('正常.md','正常资料内容')])
    task = page.locator('.kb-task-bar')
    expect(task).to_contain_text('部分失败',timeout=40000)
    expect(task).to_contain_text('新增 1')
    button(task,'任务记录').click()
    history = dialog(page,'任务记录')
    expect(history.locator('li')).to_have_count(1)
    expect(history.locator('li')).to_contain_text('格式损坏')
    capture(page,'task-issues')
    page.keyboard.press('Escape')
    page.get_by_label('资料状态',exact=True).select_option('attention')
    expect(page.locator('.kb-table tbody tr')).to_have_count(1)
    previous = host.rpc('task_list',libraryId='default')['tasks'][0]['updated']
    with page.expect_response(lambda r: r.url.endswith(APP+'/rpc') and
                              r.request.post_data_json.get('action')=='task_control') as receipt:
        button(task,'重试失败项').click()
    assert receipt.value.ok
    expect(task.locator('.kb-task-summary')).not_to_have_attribute('data-updated',previous)
    expect(task).to_contain_text('部分失败',timeout=40000)
    expect(button(page,'选择文件')).to_be_enabled()
    value = host.rpc('task_list',libraryId='default')['tasks'][0]
    assert value['updated']!=previous and value['counts'].get('added')==1
    assert host.rpc('source_browse',libraryId='default',state='attention')['total']==1,value
    button(page,'清除筛选').click()
    page.get_by_label('选择文档',exact=True).set_input_files(
        [{'name':'不属于笔记的附件.abc','mimeType':'application/octet-stream','buffer':b'ignored'}])
    button(page,'笔记').click()
    page.get_by_label('笔记标题').fill('演练笔记')
    page.get_by_label('笔记正文（支持 Markdown）').fill('这是本地演练。')
    button(page,'导入').click()
    expect(button(page,'演练笔记')).to_be_visible()
    page.get_by_label('笔记标题').fill('演练笔记')
    page.get_by_label('笔记正文（支持 Markdown）').fill('第二版笔记。')
    button(page,'导入').click()
    expect(preview).to_contain_text('排除 0')
    expect(preview).not_to_contain_text('不属于笔记的附件')
    preview.get_by_label('同路径资料').select_option('replace')
    button(preview,'确认替换并导入').click()
    expect(preview).to_be_hidden()
    expect(task).to_contain_text('替换 1')
    expect(button(page,'演练笔记')).to_have_count(1)
    button(page,'演练笔记').click()
    expect(dialog(page,'演练笔记')).to_contain_text('第二版笔记。')
    print('PASS preflight, skip, keep, replace, multiple-version protection, failed-only task history, retry, independent note replacement',flush=True)


def stage(host,n,ticket,body):
    name = f'清单{n:03}.md'
    item = host.request('/upload?stage=1&ticket='+ticket+'&name='+quote(name,safe=''),body.encode(),
                        content_type='application/octet-stream')
    return {**item,'relativePath':name}


def await_task(host,task,timeout=90):
    start = time.monotonic()
    while time.monotonic()-start < timeout:
        state = host.rpc('task_list',libraryId='default',taskId=task)
        if state['state'] not in ('running','queued','pausing','stopping'):
            return state
        time.sleep(.25)
    raise AssertionError('Task timeout')


def evidence(page,host,workspace):
    host.rpc('library_update',libraryId='default',settings={'topK':50})
    ticket = '5'*32
    items = [stage(host,i,ticket,f'蓝岸交接资料 {i:03}。**编号**<br>第二行\n\n| 项目 | 核对 |\n| --- | --- |\n| 归档 | 第 {i} 份 |')
             for i in range(43)]
    task = host.rpc('task_create',libraryId='default',kind='import',ticket=ticket,files=items)
    result = await_task(host,task['id'])
    assert result['counts']=={'added':43},result
    shortcut = button(page,'选择知识库')
    expect(shortcut).to_be_visible()
    shortcut.click()
    picker = dialog(page,'对话知识库')
    picker.get_by_role('option').filter(has_text='默认知识库').click()
    with page.expect_response(lambda r: r.url.endswith(APP+'/rpc') and r.request.post_data_json.get('action')=='chat_select') as scope:
        button(picker,'完成').click()
    session = scope.value.request.post_data_json['sessionId']
    editor = page.locator('[contenteditable="true"][role="textbox"]').first
    editor.click()
    page.keyboard.insert_text('MANY 蓝岸交接资料，列出依据')
    editor.press('Enter')
    summary = page.locator('.kb-cite-summary').first
    expect(summary).to_contain_text('已引用 9 条',timeout=45000)
    expect(summary).to_contain_text('检索 43 条')
    chips = page.locator('button.dsh-kb-inline')
    expect(chips).to_have_count(10)
    assert chips.evaluate_all('rows => rows.map(row=>row.dataset.index)')==list('1234567891')
    expect(chips.first).to_have_text('[K9]')
    expect(chips.last).to_have_text('[K9]')
    capture(page,'chat-many')
    chips.nth(8).focus()
    expect(page.get_by_role('tooltip').filter(has_text='清单')).to_be_visible()
    chips.nth(8).press('Enter')
    drawer = dialog(page,'知识库依据')
    expect(drawer.locator('article')).to_have_count(9)
    target = drawer.locator('article[aria-current]')
    expect(target).to_be_in_viewport()
    expect(target.locator('.kb-citation-number')).to_have_text('9')
    assert '<br>' not in target.inner_text() and '**' not in target.inner_text()
    button(target,'展开摘录').click()
    expect(target.locator('table')).to_be_in_viewport(ratio=.99)
    expect(button(target,'收起')).to_be_in_viewport(ratio=.99)
    capture(page,'chat-nine')
    button(drawer,'仅检索 34').click()
    expect(drawer.locator('article')).to_have_count(34)
    search = drawer.get_by_role('searchbox')
    search.fill('unmatched-zzz')
    expect(drawer.locator('article')).to_have_count(0)
    search.fill('')
    button(drawer,'已引用 9').click()
    button(target,'查看当前文档 K43').click()
    reader = page.locator('.kb-reader')
    expect(reader.locator('li[data-kb-anchor]')).to_contain_text('蓝岸交接')
    page.keyboard.press('Escape')
    expect(target).to_be_in_viewport()
    raw = host.rpc('chat_evidence',sessionId=session,turn=1)
    item = next(row for row in raw['results'] if row['ref']=='K43')
    host.rpc('source_reindex',libraryId='default',sourceId=item['sourceId'])
    button(target,'查看当前文档 K43').click()
    expect(reader).to_contain_text('原引用已无法定位')
    expect(reader.locator('.kb-snapshot')).to_contain_text('蓝岸交接')
    expect(reader.locator('.kb-chunks')).to_have_count(0)
    capture(page,'stale-citation')
    page.keyboard.press('Escape')
    page.keyboard.press('Escape')
    host.upload('default','校验手册.md','白鹭设备由青石园区维护，校验编号 WJ982。')
    editor.click()
    page.keyboard.insert_text('TOOLS 白鹭设备校验')
    editor.press('Enter')
    second = page.locator('.kb-cite-summary').nth(1)
    expect(second).to_contain_text('已引用 3 条',timeout=60000)
    tool_chips = page.locator('[data-chat-flow-kind="assistant-step"][data-chat-turn="2"] .dsh-kb-inline')
    expect(tool_chips).to_have_count(3)
    expect(tool_chips.nth(1)).to_have_text(re.compile(r'\[R[a-f0-9]{10}\]'))
    tool_chips.last.click()
    selected = drawer.locator('article[aria-current]')
    button_locator = selected.locator('button[aria-label^="查看当前文档"]')
    button_locator.click()
    expect(reader.locator('.kb-passage')).to_contain_text('WJ982')
    page.keyboard.press('Escape')
    page.keyboard.press('Escape')
    host.rpc('library_update',libraryId='default',settings={'chunkSize':4096,'chunkOverlap':50})
    host.upload('default','长文.md','ordinary '*650+'特殊交接记号蓝鹊')
    editor.click()
    page.keyboard.insert_text('特殊交接记号蓝鹊')
    editor.press('Enter')
    expect(page.locator('.kb-cite-summary').nth(2)).to_contain_text('已引用 1 条',timeout=45000)
    hit = host.rpc('chat_evidence',sessionId=session,turn=3)['results'][0]
    assert '蓝鹊' in hit['text'] and hit['textOffset']>3000
    editor.click()
    page.keyboard.insert_text('请展开 '+hit['copyRef'])
    editor.press('Enter')
    expect(page.locator('.kb-cite-summary').nth(3)).to_contain_text('已引用 1 条',timeout=45000)
    replay = host.rpc('chat_evidence',sessionId=session,turn=4)['results'][0]
    assert replay['text']==hit['text'] and replay['textOffset']==hit['textOffset']
    page.locator('[data-chat-flow-kind="assistant-step"][data-chat-turn="4"] .dsh-kb-inline').first.click()
    selected.locator('button[aria-label^="查看当前文档"]').click()
    expect(reader.locator('section[data-kb-anchor]')).to_contain_text('特殊交接记号蓝鹊')
    print('PASS 43 results, 9 cited, 10 inline chips, keyboard and drawer, stale version, deep read tool [R…] locator, exact long excerpt and follow-up',flush=True)


def restart_job(profile):
    """The original DSH host really exits. A second one resumes from its isolated workspace."""
    with tempfile.TemporaryDirectory(prefix='KB-restart-') as tmp:
        root = Path(tmp)
        patch = write_patch(root)
        ticket = 'b'*32
        with Harness(patch,profile) as host:
            host.rpc('library_update',libraryId='default',settings={'embedding':'none'})
            items = [stage(host,i,ticket,f'批次中断验证 {i}') for i in range(83)]
            host.rpc('task_create',libraryId='default',kind='import',ticket=ticket,files=items)
            host.rpc('task_control',libraryId='default',taskId=ticket,command='pause')
            paused = await_task(host,ticket)
            assert paused['state']=='paused' and paused['counts']['waiting']>0,paused
        with Harness(patch,profile) as host:
            loaded = host.rpc('task_list',libraryId='default')['tasks'][0]
            assert loaded['id']==ticket and loaded['state']=='paused' and loaded['counts']==paused['counts']
            host.rpc('task_control',libraryId='default',taskId=ticket,command='resume')
            finished_task = await_task(host,ticket)
            assert finished_task['counts']=={'added':83},finished_task
            items = host.rpc('source_browse',libraryId='default',selectAll=True)['targets']
            assert len({row['id'] for row in items})==len({row['path'] for row in items})==83
            for _ in range(60):
                if not (root/'.dsh-knowledge/staging-v1'/ticket).exists():
                    break
                time.sleep(.05)
            else:
                raise AssertionError('completed stage still present')
        print('PASS 83 staged files, paused host shutdown, separate DSH process, resume without duplicates, stage cleanup',flush=True)


def task_controls(page,host,workspace):
    home(page)
    # Application-level isolation: neither public RPC nor a client can advance a worker directly.
    for action in ('task_run','task_error'):
        host.rpc(action,libraryId='default',taskId='a'*32,expected=400)
    pending = '9'*32
    one = stage(host,0,pending,'temporary')
    host.rpc('task_discard',libraryId='default',ticket=pending)
    root = workspace/'.dsh-knowledge/staging-v1'
    assert not (root/pending).exists()
    ticket = 'a'*32
    items = [stage(host,i,ticket,'重复内容，共用同一份暂存文件。') for i in range(100)]
    assert len(list((root/ticket).glob('*.part')))==1
    result = host.rpc('task_create',kind='import',libraryId='default',ticket=ticket,files=items)
    task = result['id']
    host.rpc('task_control',command='pause',libraryId='default',taskId=task)
    assert await_task(host,task)['state']=='paused'
    host.rpc('task_discard',libraryId='default',ticket=ticket)
    assert (root/ticket).is_dir()
    button(page,'刷新').click()
    button(page,'取消任务').click()
    button(dialog(page,'取消任务'),'确认取消任务').click()
    expect(page.locator('.kb-task-bar')).to_contain_text('已取消',timeout=20000)
    assert not (root/ticket).exists()
    assert host.rpc('source_browse',libraryId='default')['total']==host.rpc('task_list',libraryId='default',taskId=task)['counts'].get('added',0)
    # One interrupted transfer must not hide or discard the successful file or the user's next pick.
    upload_route = re.compile(r'/upload\?stage=1.*name=missed\.md$')
    page.route(upload_route,lambda r: r.fulfill(status=503,json={'error':'模拟暂存中断'}),times=1)
    imports(page,[('missed.md','first'),('kept.md','second')])
    expect(page.locator('.kb-import')).to_contain_text('模拟暂存中断')
    finished(page)
    expect(button(page,'kept.md')).to_be_visible()
    imports(page,[('next.md','third')])
    expect(page.locator('.kb-import')).to_contain_text('上批还有文件未提交')
    button(page,'重新加入待导入').click()
    expect(page.locator('.kb-files summary')).to_contain_text('待导入 2 份')
    button(page,'导入').click()
    finished(page,2)
    for name in ('missed.md','kept.md','next.md'):
        assert host.rpc('source_browse',libraryId='default',query=name)['total']==1
    host.upload('default','预备知识.md','校验主机恢复流程。')
    task = host.rpc('task_create',libraryId='default',kind='prepare',model='local')
    result = await_task(host,task['id'],150)
    assert result['state']=='done',result
    assert host.rpc('model_status',kind='local',libraryId='default')['ready']
    assert host.rpc('catalog')['libraries'][0]['settings']['embedding']['kind']=='none'
    host.rpc('library_update',libraryId='default',settings={'embedding':'local'})
    assert host.rpc('recall',libraryId='default',query='恢复流程')['results']
    print('PASS canceled staging, active job preservation, cancellation, interrupted transfer and retry, model preparation, explicit switch',flush=True)



def run(profile,mode):
    if mode=='restart':
        return restart_job(profile)
    with tempfile.TemporaryDirectory(prefix='KB-UI-') as tmp:
        workspace = Path(tmp)
        with Harness(write_patch(workspace),profile) as host, sync_playwright() as p:
            browser = p.chromium.launch(headless=True,channel='chrome')
            try:
                page = browser.new_page(locale='zh-CN',viewport={'width':1440,'height':960},color_scheme='light')
                page.set_default_timeout(25000)
                errors = []
                page.on('pageerror',lambda error: errors.append(str(error)))
                authority = f'127.0.0.1:{host.port}'
                page.route('**/*',lambda r: r.continue_() if urlsplit(r.request.url).netloc==authority else r.abort())
                page.add_locator_handler(page.get_by_text('预览版说明',exact=True).first,
                                         lambda: button(page,'继续').first.click())
                host.rpc('library_update',libraryId='default',settings={'embedding':{'kind':'none'}})
                if mode=='batch':
                    for i in range(2):
                        host.upload('default',f'外部资料{i}.md',f'outside folder {i}')
                page.goto(f"http://{authority}/?token={quote(host.token,safe='')}",wait_until='domcontentloaded')
                try:
                    {'reader':read_documents,'batch':batch,'mistakes':mistakes,'evidence':evidence,
                     'tasks':task_controls}[mode](page,host,workspace)
                    assert not errors,errors[:3]
                except Exception as error:
                    capture(page,mode+'-failure')
                    body = page.locator('body').inner_text()
                    print('Visible state:',body[:480],body[-210:],flush=True)
                    import traceback
                    print('Failed at',traceback.extract_tb(error.__traceback__)[-1])
                    raise RuntimeError(TOKEN_PATTERN.sub(r'\1[redacted]',str(error))[:1600]) from None
            finally:
                browser.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('profile',nargs='?',default='kbtest')
    parser.add_argument('--mode',choices=('reader','batch','mistakes','evidence','tasks','restart'))
    args = parser.parse_args()
    for mode in [args.mode] if args.mode else ('reader','mistakes','batch','evidence','tasks','restart'):
        run(args.profile,mode)
