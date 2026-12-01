import re
from playwright.sync_api import Page, expect


def test_example(page: Page) -> None:
    page.frame_locator().get_by_role("button", name="保存", exact=True).click()
    page.locator("#forwardFrame").content_frame.locator("#mainiframe").content_frame.get_by_role("button", name="更多").click()
    page.locator("#forwardFrame").content_frame.locator("#mainiframe").content_frame.get_by_role("menuitem", name="附件管理 Alt+D").click()
    page.frame_locator().get_by_role("button", name=" 点此上传，或将文件拖拽至此 最大支持 10MB").click()
    page.frame_locator().get_by_role("button", name=" 点此上传，或将文件拖拽至此 最大支持 10MB").locator("input[type=\"file\"]").set_input_files("珠海-报关单和放行单等单据处理流程_运行结果表-2026.xlsx")
    page.locator("#forwardFrame").content_frame.locator("#mainiframe").content_frame.get_by_role("button", name="Close").click()
    page.frame_locator().get_by_role("button", name="报关信息绑定").click()
    page.locator("#forwardFrame").content_frame.locator("#mainiframe").content_frame.locator(".wui-col-xs-12.wui-col.refer.clearfix.has-clear-button.refer-input-common > .refer-del-i").click()
    page.frame_locator().get_by_role("textbox", name="合同名称").click()
    page.frame_locator().get_by_role("textbox", name="合同名称").click()
    page.frame_locator().get_by_role("textbox", name="合同名称").press("ControlOrMeta+CapsLock")
    page.frame_locator().get_by_role("textbox", name="合同名称").press("ControlOrMeta+CapsLock")
    page.frame_locator().get_by_role("textbox", name="合同名称").press("ControlOrMeta+CapsLock")
    page.frame_locator().get_by_role("textbox", name="合同名称").press("ControlOrMeta+CapsLock")
    page.frame_locator().get_by_text("默认查询出口出库（合约）,出口出库珠海谦信新材料有限公司~").click()
    page.frame_locator().get_by_role("button", name="确定").click()


import re
from playwright.sync_api import Playwright, sync_playwright, expect


def run(playwright: Playwright) -> None:
    browser = playwright.chromium.launch(channel="msedge", headless=False)
    context = browser.new_context()
    page = context.new_page()
    page.goto("http://10.98.7.31:1022/yonbip/resources/uap/rbac/login/main/index.html")
    page1.frame_locator().get_by_role("button", name="报关信息绑定").click()
    page1.frame_locator().get_by_role("textbox", name="单据号").click()
    page1.frame_locator().get_by_role("textbox", name="单据号").press("ControlOrMeta+CapsLock")
    page1.frame_locator().get_by_role("textbox", name="单据号").press("ControlOrMeta+CapsLock")
    page1.frame_locator().get_by_role("textbox", name="单据号").press("ControlOrMeta+CapsLock")
    page1.frame_locator().get_by_role("textbox", name="单据号").press("ControlOrMeta+CapsLock")
    page1.frame_locator().get_by_text("默认查询出口出库（合约）,出口出库UNIVAR").click()
    page1.frame_locator().locator("div").filter(has_text="默认查询出口出库（合约）,出口出库UNIVAR").nth(5).click()
    page1.frame_locator().locator(".base-table-next.simple-table > .table-wrapper.table-next-body-wrapper > .table-wrapper").click()
    page1.frame_locator().locator("div").filter(has_text=re.compile(r"^XC2024031000001166$")).first.click()
    page1.frame_locator().get_by_role("button", name="确定").click()

    # ---------------------
    context.close()
    browser.close()


with sync_playwright() as playwright:
    run(playwright)



import re
from playwright.sync_api import Page, expect


def test_example(page: Page) -> None:
    page.frame_locator().get_by_role("textbox", name="合同名称").click()
    page.frame_locator().get_by_role("textbox", name="合同名称").press("ControlOrMeta+CapsLock")
    page.frame_locator().get_by_role("textbox", name="合同名称").press("ControlOrMeta+CapsLock")
    page.frame_locator().get_by_role("textbox", name="合同名称").press("ControlOrMeta+CapsLock")
    page.frame_locator().get_by_role("textbox", name="合同名称").press("ControlOrMeta+CapsLock")
    page.frame_locator().get_by_text("默认查询出口出库（合约）,出口出库VERNILAC S.A").click()
    page.frame_locator().locator("div").filter(has_text="默认查询出口出库（合约）,出口出库VERNILAC S.A").nth(5).click()
    page.frame_locator().locator(".base-table-next.simple-table > .table-wrapper.table-next-body-wrapper > .table-wrapper").click()


def run(playwright: Playwright) -> None:
    browser = playwright.chromium.launch(channel="msedge", headless=False)
    context = browser.new_context()
    page = context.new_page()
    page.goto("http://10.98.7.31:1022/yonbip/resources/uap/rbac/login/main/index.html")
    page1.locator("#forwardFrame").content_frame.locator("#mainiframe").content_frame.locator(".back-btn-hotkey-wrapper").click()
    page1.frame_locator().get_by_role("button", name="新增").click()