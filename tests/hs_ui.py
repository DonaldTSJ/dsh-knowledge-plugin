"""Visual acceptance with the installed theme in an isolated profile. Synthetic data only."""
from pathlib import Path
import json
import os
import sys
import tempfile
from urllib.parse import quote,urlsplit
from playwright.sync_api import expect,sync_playwright
from smoke import Harness, TOKEN_PATTERN
from chat_smoke import write_patch
from workflow_ui import button, capture, dialog, imports, finished, no_clipping
from reader_test import sample_word


def populate(host):
    group = host.rpc('group_create',name='业务资料')['group']['id']
    host.rpc('library_update',libraryId='default',name='风控业务知识库',groupId=group,settings={'embedding':'none'})
    for name in ['产品需求文档','示例风控资料（Qwen 0.6B）']:
        host.rpc('library_create',name=name,groupId=group,settings={'embedding':'none'})
    group = host.rpc('group_create',name='工作记录')['group']['id']
    for name in ['团队会议纪要','交接与培训']:
        host.rpc('library_create',name=name,groupId=group,settings={'embedding':'none'})
    for n,name in enumerate(['季度项目跟踪清单.csv','知识库导入与检索说明.md','业务规则变更记录.md','跨市场协作手册.md',
                             'FAQ-演练材料-多业务线协同复核与交接检查操作指南-用于验证长文件名换行和操作列宽度.md']):
        host.upload('default',name,'# 资料复核\n\n仅供离线验收。步骤 '+str(n+1))
    for folder in ['流程与规范','历史归档','需求评审']:
        host.upload('default','演练说明.md','文件夹样本 '+folder,relativePath=folder+'/演练说明.md')


def inspect(page, tag, dark, themed):
    no_clipping(page)
    info = page.locator('main.dsh-kb').evaluate("""root => {
      const $=s=>root.querySelector(s), box=s=>$(s).getBoundingClientRect()
      const css=(s,k)=>getComputedStyle($(s)).getPropertyValue(k).trim()
      const overlaps=(a,b)=>a.width*b.width>0 && a.left<b.right-1 && b.left<a.right-1 && a.top<b.bottom-1 && b.top<a.bottom-1
      const art=box('.kb-skyline'), disc=box('.kb-sky-disc')
      const controls=[...root.querySelectorAll('.kb-work-head button')].map(n=>n.getBoundingClientRect())
      const create=box('.kb-catalog-title button[data-kind=primary]')
      const compact=box('.kb-switch-library').width>0
      const misaligned=[...root.querySelectorAll('.kb-catalog button[data-kind=library]')].some(b=>{
        const rect=b.getBoundingClientRect()
        return !compact && (Math.abs(rect.left-create.left)>1 || Math.abs(rect.right-create.right)>1)
      })
      const clipped=['.kb-work-head','.kb-library-actions','.kb-tabs','.kb-catalog','.kb-filter-query','.kb-work','.kb-table-wrap'].filter(s=>$(s).scrollWidth>$(s).clientWidth+3)
      const sel='button[data-kind=library][aria-current=true]'
      return {dark:!!root.closest('[data-ds-dark-theme]'),host:css('.kb-work','--dsw-alias-brand-primary'),
        palette:css('.kb-work','--kb-brand'),action:css('.kb-catalog button[data-kind=primary]','background-color'),
        active:css(sel,'color'),selected:css(sel,'background-color'),disc:[disc.width,disc.height],
        center:[disc.x+disc.width/2,disc.y+disc.height/2],
        artwork:[art.width,art.height], sky:css('.kb-skyline','--kb-orb'),clip:clipped,
        misaligned,collision:overlaps(art,box('h1')) || controls.some((r,i)=>overlaps(art,r)||controls.slice(i+1).some(t=>overlaps(t,r))),
        page:[root.clientWidth,root.scrollWidth], table:box('.kb-table').top,
        logo:css('.kb-catalog img','filter')}
    }""")
    print(tag,json.dumps(info,ensure_ascii=False),flush=True)
    capture(page,tag)
    assert not info['clip'] and not info['collision'] and not info['misaligned'],info
    assert info['page'][1]<=info['page'][0]+3 and info['table']<page.viewport_size['height']-25,info
    assert info['dark']==dark,info
    if themed:
        assert info['host'].lower()==('#ff496b' if dark else '#e31646'),info
    assert info['action']==('rgb(227, 22, 70)' if dark else 'rgb(8, 30, 55)'),info
    assert info['sky']==('#f1f8ff' if dark else '#ffad9c'),info
    if info['artwork'][0]:
        assert info['disc'][0]>8 and abs(info['disc'][0]-info['disc'][1])<.1
    if page.viewport_size['width']>=1440:
        assert info['artwork'][0]>245 and (info['logo']!='none')==dark
    assert '集团' not in page.locator('main.dsh-kb').inner_text()
    return info


def inspect_sizes(page, dark, themed):
    geometry = {}
    for width,height in [(1920,1040),(1180,760),(1080,760),(910,785),(720,805),(550,730),(420,670)]:
        page.set_viewport_size({'width':width,'height':height})
        page.wait_for_timeout(330)
        info = inspect(page,('dark-width-' if dark else 'width-')+str(width),dark,themed)
        geometry[width] = (info['disc'],info['center'],info['artwork'])
    page.set_viewport_size({'width':1440,'height':960})
    page.wait_for_timeout(400)
    return geometry


def run(profile):
    with tempfile.TemporaryDirectory(prefix='kb-look-') as root:
        patch = write_patch(Path(root))
        with Harness(patch,profile) as host, sync_playwright() as engine:
            populate(host)
            browser = engine.chromium.launch(headless=True,channel='chrome')
            page = browser.new_page(locale='zh-CN',viewport={'width':1440,'height':960},color_scheme='light')
            page.set_default_timeout(30000)
            authority = '127.0.0.1:'+str(host.port)
            page.route('**/*',lambda route:route.continue_() if urlsplit(route.request.url).netloc==authority else route.abort())
            errors=[]
            page.on('pageerror',lambda exc:errors.append(str(exc)))
            page.add_locator_handler(page.get_by_text('预览版说明',exact=True).first,
                                     lambda:button(page,'继续').first.click())
            try:
                page.goto('http://'+authority+'/?token='+quote(host.token,safe=''),wait_until='domcontentloaded')
                nav = page.get_by_text('本地知识库',exact=True).first
                expect(nav).to_be_visible(timeout=30000)
                themed=bool(page.locator('[data-five-mark]').count())
                if os.environ.get('KB_EXPECT_THEME','1')=='1':
                    expect(page.locator('[data-five-mark]').first).to_be_visible()
                    themed=True
                else:
                    assert not themed, 'Unexpected theme in standalone profile'
                nav.click()
                expect(page.locator('main.dsh-kb h1')).to_have_text('风控业务知识库',timeout=20000)
                expect(button(page,'选择文件夹')).to_be_enabled()
                expect(page.locator('.kb-table tbody tr')).to_have_count(8)
                imports(page,[('交接复核手册.docx',sample_word())])
                finished(page)
                expect(button(page,'交接复核手册.docx')).to_be_visible()
                button(page,'收起').first.click()
                button(page,'任务记录').click()
                expect(dialog(page,'任务记录')).to_be_visible()
                page.keyboard.press('Escape')
                latest = host.rpc('source_browse',libraryId='default')['folders'][0]['latest']
                folder_time = page.evaluate("""seconds=>new Date(seconds*1000).toLocaleString('zh-CN',
                    {month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false})""",latest)
                expect(page.locator('.kb-folder .kb-col-time').first).to_have_text(folder_time)
                base=inspect(page,'light',False,themed)
                page.get_by_role('checkbox',name='选择资料 交接复核手册.docx',exact=True).check()
                expect(page.locator('.kb-selection')).to_contain_text('已选 1 份')
                capture(page,'selection')
                button(page,'清空已选').click()
                light_sizes=inspect_sizes(page,False,themed)
                button(page,'交接复核手册.docx').click()
                reader=dialog(page,'交接复核手册.docx')
                expect(reader.locator('.kb-office h1')).to_be_visible()
                page.wait_for_function('()=>document.querySelector(".kb-office img")?.naturalWidth>0')
                capture(page,'reader')
                page.keyboard.press('Escape')
                for name,file in [('召回测试','recall'),('设置','settings'),('绑定与备份','binding')]:
                    button(page,name).click()
                    expect(button(page,name)).to_have_attribute('aria-pressed','true')
                    if name=='设置':
                        expect(page.get_by_role('combobox',name='嵌入模型',exact=True)).to_be_visible()
                        expect(button(page,'保存设置')).to_be_enabled(timeout=20000)
                    page.wait_for_timeout(450)
                    capture(page,file)
                button(page,'资料').click()
                if themed:
                    page.locator('[data-five-action="wide"] button[aria-keyshortcuts]').first.click()
                    switch=page.locator('[data-five-mode]').first
                    expect(switch).to_be_visible()
                    switch.click()
                    expect(page.locator('[data-five-sky=dark]')).to_have_count(1)
                    nav.click()
                else:
                    page.emulate_media(color_scheme='dark')
                expect(page.locator('.kb-table tbody tr')).to_have_count(9)
                page.wait_for_timeout(450)
                if button(page,'收起').first.is_visible():
                    button(page,'收起').first.click()
                night=inspect(page,'dark',True,themed)
                assert night['disc']==base['disc'] and night['artwork']==base['artwork']
                assert night['center']==base['center'],(night['center'],base['center'])
                dark_sizes=inspect_sizes(page,True,themed)
                assert dark_sizes==light_sizes,(dark_sizes,light_sizes)
                button(page,'交接复核手册.docx').click()
                expect(reader.locator('.kb-office h1')).to_be_visible()
                sheet = reader.locator('.kb-sheet')
                expect(sheet).to_have_css('background-color','rgb(255, 255, 255)')
                assert sheet.evaluate("el=>getComputedStyle(el).getPropertyValue('--kb-accent').trim()")=='#bd1c44'
                page.wait_for_function('()=>document.querySelector(".kb-office img")?.naturalWidth>0')
                capture(page,'reader-dark')
                page.keyboard.press('Escape')
                button(page,'新建知识库').click()
                expect(page.get_by_label('库名称',exact=True)).to_be_visible()
                capture(page,'modal-dark')
                page.keyboard.press('Escape')
                button(page,'交接与培训').click()
                expect(page.locator('main.dsh-kb h1')).to_have_text('交接与培训')
                expect(page.locator('.kb-explorer')).to_contain_text('还没有资料')
                capture(page,'empty-dark')
                assert not errors,errors
                print('PASS visual acceptance, theme='+str(themed)+', day/night, geometry, 8 sizes, navigation, selection, reading, forms',flush=True)
            except Exception as error:
                try:
                    capture(page,'issue')
                except Exception as capture_error:
                    print('Diagnostic screenshot unavailable:',type(capture_error).__name__,flush=True)
                import traceback
                print('at',traceback.extract_tb(error.__traceback__)[0],flush=True)
                raise RuntimeError(TOKEN_PATTERN.sub(r'\1[redacted]',str(error))[:1400]) from None
            finally:
                browser.close()


if __name__=='__main__':
    run(sys.argv[1] if len(sys.argv)>1 else 'kbtest')
