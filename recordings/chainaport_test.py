import re
from playwright.sync_api import Playwright, sync_playwright, expect


def run(playwright: Playwright) -> None:
    browser = playwright.chromium.launch(channel="msedge", headless=False)
    context = browser.new_context()
    page = context.new_page()
    page.goto("https://e.chinaport.gov.cn/")
    page1.locator("iframe[name=\"iframe01\"]").content_frame.locator("#entryId").click()
    page1.locator("iframe[name=\"iframe01\"]").content_frame.locator("#entryId").press("ControlOrMeta+CapsLock")
    page1.locator("iframe[name=\"iframe01\"]").content_frame.locator("#entryId").fill("531620260005119462")
    page1.locator("iframe[name=\"iframe01\"]").content_frame.locator("#entryId").press("ControlOrMeta+CapsLock")
    page1.locator("iframe[name=\"iframe01\"]").content_frame.locator("#entryId").press("ControlOrMeta+CapsLock")
    page1.locator("iframe[name=\"iframe01\"]").content_frame.locator("#entryId").press("ControlOrMeta+CapsLock")
    page1.locator("iframe[name=\"iframe01\"]").content_frame.get_by_role("button", name="   查询").click()
    page1.locator("iframe[name=\"iframe01\"]").content_frame.get_by_text("提示", exact=True).click()
    page1.locator("iframe[name=\"iframe01\"]").content_frame.get_by_text("该报关单数据海关正在传输，请明日查询。").click()
    page1.locator("iframe[name=\"iframe01\"]").content_frame.get_by_text("确定").click()
    page1.locator("iframe[name=\"iframe01\"]").content_frame.locator("body").press("CapsLock")
    page1.locator("iframe[name=\"iframe01\"]").content_frame.locator("body").press("CapsLock")
    page1.locator("iframe[name=\"iframe01\"]").content_frame.locator("body").press("CapsLock")
    page1.locator("iframe[name=\"iframe01\"]").content_frame.locator("body").press("CapsLock")
    page1.locator("iframe[name=\"iframe01\"]").content_frame.locator("body").press("CapsLock")
    page1.locator("iframe[name=\"iframe01\"]").content_frame.locator("body").press("CapsLock")
    page1.locator("iframe[name=\"iframe01\"]").content_frame.locator("body").press("CapsLock")
    page1.locator("iframe[name=\"iframe01\"]").content_frame.locator("body").press("CapsLock")
    page1.locator("iframe[name=\"iframe01\"]").content_frame.locator("body").press("CapsLock")
    page1.locator("iframe[name=\"iframe01\"]").content_frame.locator("body").press("CapsLock")
    page1.locator("iframe[name=\"iframe01\"]").content_frame.locator("body").press("CapsLock")
    page1.locator("iframe[name=\"iframe01\"]").content_frame.locator("body").press("CapsLock")
    page1.locator("iframe[name=\"iframe01\"]").content_frame.locator("body").press("CapsLock")
    page1.locator("iframe[name=\"iframe01\"]").content_frame.locator("body").press("CapsLock")
    page1.locator("iframe[name=\"iframe01\"]").content_frame.locator("body").press("CapsLock")
    page1.locator("iframe[name=\"iframe01\"]").content_frame.locator("body").press("CapsLock")

    # ---------------------
    context.close()
    browser.close()


with sync_playwright() as playwright:
    run(playwright)
