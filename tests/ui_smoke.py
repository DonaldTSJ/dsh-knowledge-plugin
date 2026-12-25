"""Verify the actual DSH client slot and forms in a headless browser."""

from pathlib import Path
import sys
import tempfile
from urllib.parse import quote, urlsplit

from playwright.sync_api import expect, sync_playwright

from chat_smoke import write_patch
from smoke import Harness, TOKEN_PATTERN


def exercise(page):
    # A fresh profile can show its preview notice after the sidebar is mounted.
    page.add_locator_handler(page.get_by_text("预览版说明", exact=True).first,
                             lambda: page.get_by_role("button", name="继续", exact=True).first.click())
    navigation = page.get_by_text("本地知识库", exact=True).first
    expect(navigation).to_be_visible()
    navigation.click()
    expect(page.get_by_role("heading", name="默认知识库", exact=True)).to_be_visible()
    page.get_by_role("button", name="新建知识库", exact=True).click()
    name = page.get_by_label("库名称", exact=True)
    name.click()
    name.press_sequentially("验收资料库")
    page.get_by_role("button", name="新建", exact=True).click()
    expect(page.get_by_role("heading", name="验收资料库", exact=True)).to_be_visible()

    page.get_by_label("选择文档", exact=True).set_input_files({
        "name": "演练规则.md", "mimeType": "text/markdown",
        "buffer": "# 现金交割\n指数期权到期按差额收付现金，不交付标的股票。".encode(),
    })
    page.get_by_role("button", name="导入", exact=True).click()
    expect(page.get_by_role("button", name="演练规则.md", exact=True)).to_be_visible(timeout=30_000)
    page.get_by_role("button", name="演练规则.md", exact=True).click()
    expect(page.get_by_role("button", name="检索片段", exact=True)).to_be_visible()
    page.get_by_role("button", name="检索片段", exact=True).click()
    expect(page.locator(".kb-chunks")).to_be_visible()
    expect(page.get_by_text("不交付标的股票", exact=False)).to_be_visible(timeout=30_000)
    page.keyboard.press("Escape")
    close = page.get_by_role("button", name="关闭", exact=True)
    if close.count() and close.first.is_visible():
        close.first.click()

    page.get_by_role("button", name="召回测试", exact=True).click()
    search = page.get_by_role("searchbox", name="召回查询")
    search.click()
    search.press_sequentially("哪条规则是现金交割？")
    page.get_by_role("button", name="召回", exact=True).click()
    results = page.get_by_role("region", name="召回结果")
    expect(results.get_by_text("不交付标的股票", exact=False)).to_be_visible(timeout=30_000)
    page.get_by_role("button", name="设置", exact=True).click()
    expect(page.get_by_label("Top K", exact=True)).to_have_value("10")
    expect(page.get_by_role("button", name="保存设置", exact=True)).to_be_visible()
    page.get_by_role("button", name="绑定与备份", exact=True).click()
    expect(page.get_by_role("heading", name="会话与 Agent 绑定", exact=True)).to_be_visible()
    print("DSH browser: new library, file picker, imported preview, recall, settings and binding pane passed.")


def run(profile):
    with tempfile.TemporaryDirectory(prefix="dsh-kb-parity-ui-") as scratch:
        workspace = Path(scratch)
        # Give the isolated profile its own offline provider. DSH otherwise opens
        # a mandatory account setup dialog in a fresh home.
        patch = write_patch(workspace)
        with Harness(patch, profile) as host, sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, channel="chrome")
            try:
                page = browser.new_page()
                page.set_default_timeout(20_000)
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                authority = f"127.0.0.1:{host.port}"
                page.route("**/*", lambda route:
                           route.continue_() if urlsplit(route.request.url).netloc == authority else route.abort())
                page.goto(f"http://{authority}/?token={quote(host.token, safe='')}",
                          wait_until="domcontentloaded")
                try:
                    exercise(page)
                except Exception as error:
                    print("Visible body:", page.locator("body").inner_text()[:1400], flush=True)
                    for message in errors[-6:]:
                        print(TOKEN_PATTERN.sub(r"\1[redacted]", message)[:700], flush=True)
                    raise RuntimeError(TOKEN_PATTERN.sub(r"\1[redacted]", str(error))) from None
            finally:
                browser.close()


if __name__ == "__main__":
    run(sys.argv[1] if len(sys.argv) > 1 else "knowledge-parity-check")
