#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
BIP 页面通用定位与操作（跨 iframe / 弹窗）
"""
import time

DIALOG_SELECTORS = (".wui-modal-content", ".wui-modal", ".wui-dialog", "[role='dialog']")
SUCCESS_TEXTS = ("保存成功", "操作成功", "提交成功", "上传成功", "绑定成功")


def main_frame(page):
    return page.frame_locator("#forwardFrame").frame_locator("#mainiframe")


def scopes(page):
    """业务弹窗元素可能在主内容 iframe、forwardFrame 或顶层文档。"""
    return (main_frame(page), page.frame_locator("#forwardFrame"), page)


def locate(page, make_locator, timeout: int = 15000, label: str = "页面元素"):
    """跨 scope 轮询找到第一个可见元素。"""
    deadline = time.monotonic() + timeout / 1000.0
    while True:
        for scope in scopes(page):
            try:
                locator = make_locator(scope)
                if locator.count() > 0:
                    first = locator.first
                    if first.is_visible():
                        return first
            except Exception:
                continue
        if time.monotonic() >= deadline:
            raise RuntimeError(f"{label}在超时时间内未出现")
        page.wait_for_timeout(300)


def find_visible(page, make_locator, timeout: int = 2000):
    try:
        return locate(page, make_locator, timeout=timeout)
    except RuntimeError:
        return None


def fill_text(locator, value, page, enter: bool = False) -> None:
    locator.click()
    locator.fill("" if value is None else str(value))
    if enter:
        locator.press("Enter")
    page.wait_for_timeout(300)


def wait_success(page, texts=SUCCESS_TEXTS, timeout: int = 5000) -> str:
    for text in texts:
        if find_visible(page, lambda scope, t=text: scope.get_by_text(t), timeout=timeout):
            return text
    return ""


def dialog_scopes(page) -> list:
    """先查可见弹窗，再查主内容/外层框架，兼顾参照弹窗与页面内区块。"""
    dialogs = []
    for scope in scopes(page):
        for selector in DIALOG_SELECTORS:
            try:
                locator = scope.locator(selector)
                for index in range(min(locator.count(), 5)):
                    item = locator.nth(index)
                    if item.is_visible():
                        dialogs.append(item)
            except Exception:
                continue
    return dialogs + list(scopes(page))


def wait_browser_closed(bip) -> None:
    """不主动关浏览器：等人工关闭窗口（或 Ctrl+C）后返回。"""
    manager = getattr(bip, "browser", None)
    browser = getattr(manager, "browser", None)
    if browser is None:
        return
    print("浏览器保持打开：请人工确认结果，手动关闭浏览器窗口后本次运行结束（Ctrl+C 可退出）。")
    try:
        while browser.is_connected():
            time.sleep(1)
        print("浏览器窗口已手动关闭")
    except KeyboardInterrupt:
        print("收到 Ctrl+C，结束等待")
    except Exception:
        pass
