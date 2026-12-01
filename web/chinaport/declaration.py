#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
中国电子口岸-出口退税联网稽查-报关单查询下载

录制脚本 recordings/chinaport_login_export 的报关单导出部分：
报关单号查询 → 勾选结果行 → 批量预览/打印 → 保存 PDF。

电子口岸导出的报关单才是正确版本，按开发文档 4.3 归档到
03_Output/{公司}/下载单据/YYYYMM/{报关单号}-{合同编号}-{出口日期}-报关单.pdf（路径由调用方生成）；
单一窗口打印的报关单仅供提取信息，保存到 06_Temp
（见 DeclarationExport.download_documents 的 declaration_path 参数）。
"""
import re
import time
from pathlib import Path

from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from log.loggingConfig import logger
from web.base_page import BasePage

# 报关单号输入框，也作为“报关单查询下载页面”的定位依据
ENTRY_ID_INPUT = "#entryId"
ROW_CHECK_BOX = 'input[name="btSelectItem"]'
# 按钮名用普通字符串做子串匹配；含“/”的正则会被 Playwright 拼成非法 CSS 选择器
QUERY_BUTTON_NAME = "查询"
BATCH_PRINT_BUTTON_NAME = "批量预览/打印"
# 海关数据尚未传输完成时弹出的提示内容；只有该提示才按“跳过该单”处理
TRANSFER_HINT = "该报关单数据海关正在传输"
# 关闭“正在传输”提示后再等结果的秒数：提示可能滞后，结果列表仍有该单则继续下载
TRANSFER_GRACE_SECONDS = 5
# layui 弹层、确认按钮与遮罩（遮罩会拦截后续点击）
LAYER = ".layui-layer"
LAYER_CONTENT = ".layui-layer-content"
LAYER_CONFIRM = "a.layui-layer-btn0"
LAYER_SHADE = ".layui-layer-shade"


class DeclarationNotReady(RuntimeError):
    """电子口岸报关单数据海关尚未传输完成，本次跳过，下次补跑再下载"""


class ChinaPortDeclarationExport(BasePage):
    """报关单查询下载页面操作

    查询页位于 iframe01 中，页面可能存在多个同名 iframe，
    按“可见的报关单号输入框”定位实际使用的 frame。
    """

    def __init__(self, app_page, page_timeout: int = 30000, download_timeout: int = 60000):
        super().__init__(app_page)
        self.page_timeout = page_timeout
        self.download_timeout = download_timeout

    def query(self, entry_id: str) -> None:
        """按报关单号查询并等待结果列表出现该单号

        查询后可能出现内容不同的提示弹窗，统一先关闭并按内容判断：
        - 提示含“该报关单数据海关正在传输”且关闭后仍查不到该单，抛出
          DeclarationNotReady，由调用方跳过该单继续下一条；
        - 其他提示只关闭不跳过，继续等待查询结果（有报关单的正常下载）。
        提示可能滞后于查询结果，因此出现“正在传输”提示后先观察结果列表，
        grace 秒内出现该单仍按正常查询处理。
        """
        frame = self._find_frame()
        self._dismiss_pending_dialog()
        field = frame.locator(ENTRY_ID_INPUT)
        field.click()
        field.fill(entry_id)
        if field.input_value() != entry_id:
            raise RuntimeError(f"报关单号未填写成功: {entry_id}")

        frame.get_by_role("button", name=QUERY_BUTTON_NAME).first.click()

        deadline = time.time() + self.page_timeout / 1000
        transfer_deadline = None
        transfer_text = ""
        last_prompt = ""
        while time.time() < deadline:
            prompt = self._dismiss_prompt()
            if prompt and prompt != last_prompt:
                logger.info(f"[{entry_id}] 电子口岸查询提示: {prompt}")
                last_prompt = prompt
            if prompt and TRANSFER_HINT in prompt and transfer_deadline is None:
                transfer_text = prompt
                transfer_deadline = time.time() + TRANSFER_GRACE_SECONDS

            # 只在结果表格内匹配单号，避免把提示弹窗中的单号当成查询结果
            results = frame.locator("table tbody")
            if results.count() and self._visible_item(results.get_by_text(entry_id)) is not None:
                logger.info(f"报关单查询完成: {entry_id}")
                return

            if transfer_deadline is not None and time.time() >= transfer_deadline:
                raise DeclarationNotReady(f"{transfer_text}（{entry_id}）")
            self.page.wait_for_timeout(300)

        detail = f"，页面提示: {last_prompt}" if last_prompt else ""
        raise RuntimeError(f"报关单查询无结果: {entry_id}{detail}")

    def _dismiss_prompt(self) -> str:
        """关闭页面上可见的提示弹层并返回提示内容（无弹层返回空串）

        弹层内容不固定，不能按出现即跳过，需由调用方按内容判断。
        """
        for candidate in self.page.frames:
            try:
                texts = []
                for index in range(candidate.locator(LAYER).count()):
                    layer = candidate.locator(LAYER).nth(index)
                    try:
                        if not layer.is_visible():
                            continue
                        content = layer.locator(LAYER_CONTENT)
                        text = (content.first if content.count() else layer).inner_text()
                        texts.append(" ".join(text.split()))
                    except Exception:
                        continue
                if not texts:
                    continue
                self._dismiss_dialog(candidate)
                return "；".join(text for text in texts if text)
            except Exception:
                continue
        return ""

    def _dismiss_pending_dialog(self) -> None:
        """查询前关闭残留弹层，避免遮罩拦截输入框点击（遮罩可能在查询页或外层页面）"""
        for candidate in self.page.frames:
            try:
                has_shade = self._visible_item(candidate.locator(LAYER_SHADE)) is not None
            except Exception:
                continue
            if not has_shade:
                continue
            logger.info("电子口岸查询页存在残留弹层，先关闭")
            self._dismiss_dialog(candidate)

    def _dismiss_dialog(self, frame, timeout: int = 5000) -> None:
        """点击弹层“确定”并等待遮罩消失"""
        button = self._visible_item(frame.locator(LAYER_CONFIRM))
        if button is None:
            button = self._visible_item(frame.locator(LAYER).get_by_text("确定", exact=True))
        if button is None:
            return
        try:
            button.click()
        except Exception as e:
            logger.warning(f"关闭电子口岸提示弹窗失败: {e}")
            return
        deadline = time.time() + timeout / 1000
        while time.time() < deadline and self._visible_item(frame.locator(LAYER_SHADE)) is not None:
            self.page.wait_for_timeout(200)

    @staticmethod
    def _visible_item(locator):
        """返回第一个可见项，全部不可见时返回 None"""
        for index in range(locator.count()):
            item = locator.nth(index)
            try:
                if item.is_visible():
                    return item
            except Exception:
                continue
        return None

    def download_declaration(self, entry_id: str, save_path) -> Path:
        """勾选该条报关单后点击【批量预览/打印】，保存打印出的文件

        与单一窗口打印一致：会弹出 PDF 预览窗口，工具栏无法点击，
        复用 BasePage.save_download 的 pdf_preview 处理（按弹窗地址取 PDF）。
        """
        frame = self._find_frame()
        self._select_entry(frame, entry_id)

        button = frame.get_by_role("button", name=BATCH_PRINT_BUTTON_NAME)
        if button.count() == 0:
            raise RuntimeError("报关单查询下载页未找到【批量预览/打印】按钮")
        saved = self.save_download(lambda: button.first.click(), save_path, pdf_preview=True)
        logger.info(f"报关单下载完成: {entry_id} -> {saved}")
        return saved

    def _select_entry(self, frame, entry_id: str) -> None:
        """勾选查询结果中的报关单

        查询已按报关单号过滤，取第一条结果的复选框即可（与录制脚本一致）；
        不能按 get_by_role("row") 定位，页面里存在同样包含单号但没有复选框的行。
        """
        checkbox = frame.locator(ROW_CHECK_BOX).first
        try:
            checkbox.wait_for(timeout=self.page_timeout)
        except PlaywrightTimeoutError:
            raise RuntimeError(f"报关单查询无结果: {entry_id}") from None
        self.check_box(checkbox)
        logger.info(f"已勾选报关单: {entry_id}")

    def _find_frame(self, timeout: int = None):
        """在所有 frame 中查找可见的报关单查询下载页"""
        deadline = time.time() + (timeout or self.page_timeout) / 1000
        while time.time() < deadline:
            for frame in self.page.frames:
                try:
                    anchor = frame.locator(ENTRY_ID_INPUT)
                    if anchor.count() > 0 and anchor.first.is_visible():
                        return frame
                except Exception:
                    continue
            self.page.wait_for_timeout(500)

        candidates = []
        for frame in self.page.frames:
            try:
                count = frame.locator(ENTRY_ID_INPUT).count()
                if count:
                    candidates.append(f"{frame.name}|{frame.url}|count={count}")
            except Exception:
                continue
        raise RuntimeError(f"未找到可见的报关单查询下载页（{ENTRY_ID_INPUT}），候选: {candidates or '无'}")
