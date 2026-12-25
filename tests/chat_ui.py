"""Drive DSH's + menu and composer against isolated, synthetic local libraries."""

from pathlib import Path
import os
import sys
import tempfile
from urllib.parse import quote, urlsplit

from playwright.sync_api import TimeoutError as PlaywrightTimeout, expect, sync_playwright

from chat_smoke import write_patch
from smoke import APP, Harness, TOKEN_PATTERN


def check_answer(page, editor, chips):
    """Called only on a host using the local scripted model and disposable sessions."""
    # Wait for the picker's deferred focus handoff before replacing the preserved draft.
    expect(editor).to_be_focused()
    expect(editor).to_have_text("保留我的草稿")
    editor.press("Control+a")
    editor.press("Backspace")
    expect(editor).to_have_text("")
    page.keyboard.insert_text("星河项目的出库复核口令是什么？")
    expect(editor).to_have_text("星河项目的出库复核口令是什么？")
    expect(page.get_by_role("button", name="选择模型，当前 知识库离线演练")).to_be_visible()
    page.get_by_role("button", name="发送消息", exact=True).click()
    summary = page.locator(".dsh-kb-evidence .kb-cite-summary").first
    expect(summary).to_contain_text("已引用 1 条", timeout=40_000)
    expect(chips).to_contain_text("星河手册")
    inline = page.locator("button.dsh-kb-inline").first
    expect(inline).to_be_visible()
    expect(inline).to_have_attribute("data-index","1")
    expect(inline).to_have_text("[K1]")
    inline.hover()
    expect(page.get_by_role("tooltip").filter(has_text="出库规则.md")).to_contain_text("天蓝")
    if os.environ.get("KB_ARTIFACTS"):
        page.screenshot(path=Path(os.environ["KB_ARTIFACTS"])/"chat-hover.png")
    inline.click()
    evidence = page.get_by_role("dialog", name="知识库依据", exact=True)
    expect(evidence.locator("article[aria-current]")).to_be_visible()
    expect(evidence).to_contain_text("出库规则.md")
    expect(evidence).to_contain_text("天蓝")
    expect(evidence).not_to_contain_text("浅绿")
    if os.environ.get("KB_ARTIFACTS"):
        page.screenshot(path=Path(os.environ["KB_ARTIFACTS"])/"chat-drawer.png")
    evidence.get_by_role("button", name="查看当前文档 K1", exact=True).click()
    preview = page.get_by_role("dialog", name="出库规则.md", exact=True)
    expect(preview.locator('li[aria-current="true"]')).to_contain_text("天蓝")
    preview.get_by_role("button", name="关闭", exact=True).click()
    expect(evidence).to_be_visible()
    page.keyboard.press("Escape")
    expect(evidence).to_be_hidden()
    editor.click()
    editor.press_sequentially("那它呢？")
    editor.press("Enter")
    followup = page.locator(".dsh-kb-evidence .kb-cite-summary").nth(1)
    expect(followup).to_contain_text("已结合前文", timeout=20_000)
    followup.click()
    expect(evidence).to_contain_text("天蓝")
    page.keyboard.press("Escape")
    page.get_by_role("button", name="新建会话", exact=True).first.click()
    expect(chips).to_be_hidden()
    expect(page.get_by_role("button", name="选择知识库", exact=True)).to_be_visible()
    editor.click()
    editor.press_sequentially("/kb")
    page.get_by_role("option").filter(has_text="知识库").first.click()
    picker = page.get_by_role("dialog", name="对话知识库", exact=True)
    expect(picker.get_by_role("option").filter(has_text="星河手册")).to_be_visible()
    expect(picker.get_by_role("option", selected=True)).to_have_count(0)
    picker.get_by_role("option").filter(has_text="山川手册").click()
    picker.get_by_role("button", name="完成", exact=True).click()
    expect(chips).to_contain_text("山川手册")
    expect(chips).not_to_contain_text("星河手册")
    page.get_by_role("treeitem").filter(has_text="星河项目的出库").click()
    expect(chips).to_contain_text("星河手册")
    expect(chips).not_to_contain_text("山川手册")
    expect(followup).to_contain_text("已结合前文")
    expect(page.locator("button.dsh-kb-inline")).to_have_count(2)
    chips.get_by_role("button", name="移除知识库 星河手册").click()
    expect(chips).to_be_hidden()
    editor.click()
    editor.press_sequentially("星河项目的出库复核口令是什么？")
    editor.press("Enter")
    expect(page.get_by_text("演练回答（没有依据）", exact=False).first).to_be_visible(timeout=20_000)
    expect(page.locator(".dsh-kb-evidence")).to_have_count(2)
    print("DSH chat: first prompt, follow-up, cited source preview, /kb, session isolation, return and disable passed.")


def exercise(page, host):
    settings = {"embedding": {"kind": "none"}}
    one = host.rpc("library_create", name="星河手册", settings=settings)["library"]["id"]
    two = host.rpc("library_create", name="山川手册", settings=settings)["library"]["id"]
    host.upload(one, "出库规则.md", "星河项目的出库复核口令为天蓝。")
    host.upload(two, "入库规则.md", "山川项目的入库复核口令为浅绿。")
    page.add_locator_handler(page.get_by_text("预览版说明", exact=True).first,
                             lambda: page.get_by_role("button", name="继续", exact=True).first.click())
    shortcut = page.get_by_role("button", name="选择知识库", exact=True)
    expect(shortcut).to_be_visible()
    editor = page.locator('[contenteditable="true"][role="textbox"]').first
    expect(page.get_by_role("button", name="选择模型，当前 知识库离线演练")).to_be_visible()
    editor.click()
    editor.press_sequentially("保留我的草稿")
    expect(editor).to_contain_text("保留我的草稿")
    # The first focus handoff from the welcome dialog can dismiss the host's
    # action menu. Reopen only if the command has actually disappeared.
    menu = page.get_by_role("button", name="添加文件或调用指令", exact=True)
    command = page.get_by_role("option").filter(has_text="知识库").first
    menu.click()
    picker = page.get_by_role("dialog", name="对话知识库", exact=True)
    try:
        command.click(timeout=2500)
    except PlaywrightTimeout:
        if not picker.is_visible():
            if not command.is_visible():
                menu.click()
            command.click()
    expect(picker).to_be_visible()
    search = picker.get_by_role("combobox", name="搜索知识库")
    expect(picker.get_by_role("option").filter(has_text="星河手册")).to_contain_text("1 份文档")
    search.fill("手册")
    expect(picker.get_by_role("option")).to_have_count(2)
    search.press("Tab")
    search.press("ArrowDown")
    search.press("Tab")
    expect(picker.get_by_role("option", selected=True)).to_have_count(2)
    with page.expect_response(lambda r: r.url.endswith(APP + "/rpc")
                              and r.request.post_data_json.get("action") == "chat_select") as saved:
        search.press("Enter")
    assert saved.value.ok
    session = saved.value.request.post_data_json["sessionId"]
    chips = page.get_by_role("group", name="本对话已选知识库")
    expect(chips).to_contain_text("星河手册")
    expect(chips).to_contain_text("山川手册")
    expect(editor).to_contain_text("保留我的草稿")
    assert set(host.rpc("scope_get", type="session", id=session)["libraryIds"]) == {one, two}
    shortcut.click()
    picker.get_by_role("button", name="清空", exact=True).click()
    page.keyboard.press("Escape")
    expect(picker).to_be_hidden()
    expect(chips).to_contain_text("山川手册")
    chips.get_by_role("button", name="移除知识库 山川手册").click()
    expect(chips).not_to_contain_text("山川手册")
    expect(chips).to_contain_text("星河手册")
    expect(editor).to_contain_text("保留我的草稿")
    assert host.rpc("scope_get", type="session", id=session)["libraryIds"] == [one]
    shortcut.click()
    picker.get_by_role("button", name="清空", exact=True).click()
    picker.get_by_role("button", name="完成", exact=True).click()
    expect(chips).to_be_hidden()
    assert host.rpc("scope_get", type="session", id=session)["libraryIds"] == []
    shortcut.click()
    picker.get_by_role("option").filter(has_text="星河手册").click()
    picker.get_by_role("button", name="完成", exact=True).click()
    expect(chips).to_contain_text("星河手册")
    check_answer(page, editor, chips)
    host.rpc("scope_set", type="agent", id=session, libraryIds=[one])
    shortcut.click()
    expect(picker.get_by_role("option")).to_have_count(1)
    expect(picker.get_by_role("option")).to_contain_text("星河手册")
    expect(picker.get_by_role("option", selected=True)).to_have_count(0)
    picker.get_by_role("button", name="跟随 Agent", exact=True).click()
    expect(chips).to_contain_text("跟随 Agent")
    expect(chips).to_contain_text("星河手册")
    assert not host.rpc("scope_get", type="session", id=session)["bound"]
    shortcut.click()
    picker.get_by_role("button", name="管理知识库", exact=True).click()
    expect(page.get_by_role("heading", name="默认知识库", exact=True)).to_be_visible()
    print("DSH chat: native + menu, search, multi-select, draft, chips, cancel, clear, inheritance and management passed.")


def run(profile):
    with tempfile.TemporaryDirectory(prefix="dsh-kb-chat-ui-") as scratch:
        root = Path(scratch)
        patch = write_patch(root)
        with Harness(patch, profile) as host, sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, channel="chrome")
            try:
                page = browser.new_page(locale="zh-CN")
                page.set_default_timeout(20_000)
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                origin = f"127.0.0.1:{host.port}"
                page.route("**/*", lambda route:
                           route.continue_() if urlsplit(route.request.url).netloc == origin else route.abort())
                page.goto(f"http://{origin}/?token={quote(host.token, safe='')}", wait_until="domcontentloaded")
                try:
                    exercise(page, host)
                    assert not errors, errors
                except Exception as error:
                    print("Fixture surface:", page.locator("body").inner_text()[:1300], flush=True)
                    for message in errors[-5:]:
                        print(TOKEN_PATTERN.sub(r"\1[redacted]", message)[:500], flush=True)
                    raise RuntimeError(TOKEN_PATTERN.sub(r"\1[redacted]", str(error))) from None
            finally:
                browser.close()


if __name__ == "__main__":
    run(sys.argv[1] if len(sys.argv) > 1 else "knowledge-parity-check")
