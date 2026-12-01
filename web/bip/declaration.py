#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
BIP【销售报关单】新增页操作：填写表头、保存、上传附件、返回列表

页面元素跨主内容 iframe / 外层框架 / 顶层文档，统一用 web.bip.ui 定位。
"""
import re
import time

from log.loggingConfig import logger
from web.bip.ui import dialog_scopes, fill_text, find_visible, locate, scopes

MENU_NAME = "销售报关单"
BIP_FIELDS = [
    "销售组织", "报关单号", "贸易种类", "报关客户", "报关币种", "合同号",
    "报关数量", "报关单价", "总价", "运输费", "保险费", "出口日期", "手册号",
    "贸易方式", "报关汇率", "监管方式", "成交方式", "保税核注清单编号",
]
FIELD_SELECTORS = {
    "报关币种": (".pk_currency input", ".pk_currency .wui-input"),
    "合同号": (".contractno input", ".contractno .wui-input"),
    "报关数量": (".wui-input.md.base-input.number-formcontrol",),
    "报关单价": (".nqtorigtaxprice input", ".nqtorigtaxprice .wui-input"),
    "总价": (".norigtaxmny input", ".norigtaxmny .wui-input"),
    "运输费": (".shipping input", ".shipping .wui-input"),
    "保险费": (".insurance input", ".insurance .wui-input"),
    "贸易方式": (".def3 input", ".def3 .wui-input"),
    "手册号": (".def2 input", ".def2 .wui-input"),
}
SUCCESS_TEXTS = ("保存成功", "操作成功", "提交成功", "上传成功", "绑定成功")
# 录入某个值时页面可能弹出该提示，出现则取消新增、记录触发字段与值，下次补跑
FULLTEXT_ERROR_HINT = "请检查全文检索配置"
# 报关客户参照查询失败时下拉提示：搜索结果暂无数据（引号样式可能不同）
CUSTOMER_NO_DATA_PATTERN = re.compile(r"搜索结果.{0,8}暂无数据")
# 报关客户参照按钮，以及参照弹窗内的搜索框/搜索按钮
CUSTOMER_REFER_ICON = ".wui-col-xs-12.wui-col.refer.clearfix.false > .icon-refer"
CUSTOMER_SEARCH_BOX = "搜索客户档案"
CUSTOMER_SEARCH_ICON = (
    ".refer-search-i.iconfont.icon-sousuo",
    ".refer-search-table-input.refer-search-table-input-padding > .refer-search-i",
)
# 参照弹窗右侧客户结果表格（按表格内容判断是否查到客户）
CUSTOMER_REFER_TABLE = (
    ".wui-table.nc-table.scrollbar-mod.standard.compatible-browser-fixCol"
    ".no-right-box-shadow.refer-base-table"
)
# 客户参照弹窗可能的容器
REFER_DIALOG_SELECTORS = (
    ".wui-modal-content", ".wui-modal", ".wui-dialog", "[role='dialog']",
    ".refer-search-table-wrap", ".refer-search-table", ".refer-base",
)
# 参照弹窗分类节点可能的标签/样式（不同版本树节点可能是 a/li/span）
CUSTOMER_CATEGORY_SELECTORS = (
    "a",
    "li",
    "[role='treeitem']",
    ".wui-tree-node",
    ".wui-tree-title",
    ".refer-tree-node",
    ".refer-tree-title",
)
# 不算分类节点的文本（树分组标题、分页/按钮文字）
CUSTOMER_CATEGORY_SKIP = {
    "常用", "全部客户", "基本分类", "客户档案", "首页", "上一页", "下一页", "末页",
    "确定", "取消", "关闭", "搜索", "清空",
}
# 参照弹窗分类节点文案长度上限（用于过滤掉客户名/长文本）
CUSTOMER_CATEGORY_MAX_LEN = 30
# 报关客户下拉“暂无数据”需持续该秒数仍无结果，才改走客户参照弹窗
CUSTOMER_ERROR_GRACE = 1.5


class DeclarationInputError(RuntimeError):
    """新增录入失败（全文检索提示/下拉无可选项）：取消新增，记录触发字段与值，下次补跑"""

    def __init__(self, field: str, value, reason: str, canceled: bool = False):
        self.field = field
        self.value = value
        self.canceled = canceled
        message = f"录入{field}={value}时{reason}，本次跳过，下次补跑"
        message += "（已取消新增）" if canceled else "（未能确认取消新增，请人工检查）"
        super().__init__(message)


class DeclarationFullTextError(DeclarationInputError):
    """录入时出现“请检查全文检索配置！”提示"""

    def __init__(self, field: str, value, message: str = "", canceled: bool = False):
        super().__init__(field, value, f"出现提示“{message or FULLTEXT_ERROR_HINT}”", canceled)


def _number_text(value) -> str:
    if value is None or value == "":
        return ""
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, int):
        return str(value)
    return str(value).strip()


def _date_text(value) -> str:
    from datetime import date, datetime
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d")
    if isinstance(value, date):
        return value.strftime("%Y-%m-%d")
    text = str(value or "").strip()
    if re.fullmatch(r"\d{8}", text):
        return f"{text[:4]}-{text[4:6]}-{text[6:]}"
    return text


def _editable(page, selectors, label: str):
    for selector in selectors:
        locator = find_visible(page, lambda scope, s=selector: scope.locator(s), timeout=3000)
        if locator is None:
            continue
        try:
            if locator.is_editable():
                return locator
        except Exception:
            continue
    raise RuntimeError(f"{label}输入框在超时时间内未出现")


def _textbox_by_index(page, index: int):
    for scope in scopes(page):
        try:
            boxes = scope.get_by_role("textbox")
            if boxes.count() > index and boxes.nth(index).is_visible():
                return boxes.nth(index)
        except Exception:
            continue
    raise RuntimeError(f"未找到第 {index} 个可见输入框")


def _pick_option(page, value: str, timeout: int = 2000) -> bool:
    """在已展开的下拉中选择文本包含 value 的项（按下拉加载情况轮询）"""
    text = str(value or "").strip()
    if not text:
        return False
    escaped = re.escape(text)
    makers = (
        lambda scope: scope.locator(".wui-select-item-option-content").filter(
            has_text=re.compile(escaped)),
        lambda scope: scope.locator(".wui-select-item").filter(has_text=re.compile(escaped)),
        lambda scope: scope.get_by_role("option", name=re.compile(escaped)),
    )
    deadline = time.monotonic() + timeout / 1000
    while True:
        for maker in makers:
            option = find_visible(page, maker, timeout=100)
            if option is None:
                continue
            try:
                option.click(timeout=3000)
                page.wait_for_timeout(300)
                return True
            except Exception:
                continue
        if time.monotonic() >= deadline:
            return False
        page.wait_for_timeout(200)


def _read_fulltext_error(page) -> str:
    """读取“请检查全文检索配置”提示

    该提示可能以折叠信息条展示（文字不可见），因此先找可见提示，
    再查各页面文档文本（textContent，含折叠/隐藏元素）。
    """
    message = find_visible(
        page, lambda scope: scope.get_by_text(FULLTEXT_ERROR_HINT), timeout=100)
    if message is not None:
        try:
            return " ".join((message.inner_text(timeout=1000) or "").split()) or FULLTEXT_ERROR_HINT
        except Exception:
            return FULLTEXT_ERROR_HINT
    for scope in scopes(page):
        try:
            text = scope.locator("body").first.evaluate(
                """(el) => {
                    const t = (el.textContent || '').replace(/\\s+/g, ' ');
                    const i = t.indexOf('请检查全文检索配置');
                    return i < 0 ? '' : t.slice(Math.max(0, i - 20), i + 40).trim();
                }"""
            )
        except Exception:
            continue
        if text:
            return text
    return ""


def _read_customer_error(page, baseline: str = "") -> str:
    """报关客户参照查询失败提示

    下拉提示“搜索结果”暂无数据（引号样式可能不同），或全文检索配置提示。
    baseline 为填写前的文本，用于忽略之前遗留的提示，避免误取消。
    """
    no_data = find_visible(
        page, lambda scope: scope.get_by_text(CUSTOMER_NO_DATA_PATTERN), timeout=100)
    if no_data is not None:
        try:
            return " ".join((no_data.inner_text(timeout=500) or "").split()) or "搜索结果暂无数据"
        except Exception:
            return "搜索结果暂无数据"
    text = _read_fulltext_error(page)
    return text if text and text != baseline else ""


def _close_refer_popup(page) -> None:
    """关闭参照下拉/弹层，避免遮挡后续输入"""
    try:
        page.keyboard.press("Escape")
        page.wait_for_timeout(300)
    except Exception:
        pass


def _fill_refer_field(page, field: str, locator, value, enter: bool = True) -> None:
    """填写参照字段并尝试从下拉选中；选不到只关闭下拉继续，不取消新增"""
    fill_text(locator, value, page, enter=enter)
    page.wait_for_timeout(500)
    if _pick_option(page, value):
        logger.info("BIP已填%s: %s", field, value)
        return
    _close_refer_popup(page)
    logger.warning("%s未从下拉选中[%s]，已关闭参照弹层继续", field, value)


def _fill_customer(page, locator, value) -> None:
    """填写报关客户：识别“搜索结果暂无数据/全文检索配置”提示

    只有报关客户做这个检测；其他参照字段不做，避免没有提示时也取消并长时间等待。
    出现提示时不直接取消，而是打开客户参照弹窗按分类再找一次（见
    _fill_customer_from_refer）；仍找不到才取消新增并记录失败。
    """
    baseline = _read_fulltext_error(page)
    fill_text(locator, value, page, enter=True)
    page.wait_for_timeout(500)
    deadline = time.monotonic() + 10
    error_since = None
    while True:
        # 先选下拉结果：只要下拉有匹配项就走正常路径，不看“暂无数据”等提示
        if _pick_option(page, value, timeout=200):
            logger.info("BIP已填报关客户: %s", value)
            return
        error = _read_customer_error(page, baseline)
        if error:
            if error_since is None:
                error_since = time.monotonic()
            elif time.monotonic() - error_since >= CUSTOMER_ERROR_GRACE:
                # 提示持续存在且下拉确实无可选项，才改走客户参照弹窗
                logger.warning(f"报关客户={value}：{error}，改为在客户参照弹窗中查找")
                if _fill_customer_from_refer(page, value):
                    logger.info("BIP已填报关客户（参照弹窗查找）: %s", value)
                    return
                logger.error(f"录入报关客户={value}时参照弹窗二次查找仍未找到，取消新增")
                _close_refer_popup(page)
                canceled = _cancel_new_declaration(page)
                raise DeclarationFullTextError("报关客户", value, error, canceled)
        else:
            error_since = None
        if time.monotonic() >= deadline:
            break
        page.wait_for_timeout(200)
    _close_refer_popup(page)
    logger.warning("报关客户未从下拉选中[%s]，已关闭参照弹层继续", value)


def _first_visible(scope, make):
    """在指定范围内取第一个可见元素"""
    try:
        locator = make(scope)
        total = min(locator.count(), 5)
    except Exception:
        return None
    for index in range(total):
        item = locator.nth(index)
        try:
            if item.is_visible():
                return item
        except Exception:
            continue
    return None


def _refer_dialog(page):
    """客户参照弹窗（跨 iframe 找可见弹窗/参照面板）"""
    for selector in REFER_DIALOG_SELECTORS:
        for scope in scopes(page):
            try:
                items = scope.locator(selector)
                total = min(items.count(), 5)
            except Exception:
                continue
            for index in range(total):
                item = items.nth(index)
                try:
                    if item.is_visible():
                        logger.info(f"客户参照容器: {selector}")
                        return item
                except Exception:
                    continue
    # 兜底：以“搜索客户档案”输入框所在的容器/框架为准
    for scope in scopes(page):
        try:
            boxes = scope.get_by_role("textbox", name=CUSTOMER_SEARCH_BOX)
            if boxes.count() == 0 or not boxes.first.is_visible():
                continue
            container = boxes.first.locator(
                "xpath=ancestor::*[contains(@class,'refer-search') or "
                "contains(@class,'wui-modal')][1]"
            )
            if container.count() > 0 and container.first.is_visible():
                logger.info("客户参照容器: 搜索客户档案所在容器")
                return container.first
            logger.info("客户参照容器: 搜索客户档案所在框架")
            return scope
        except Exception:
            continue
    return None


COUNT_TEXT_PATTERN = re.compile(r"共\s*(\d+)\s*条")


def _collect_customer_categories(candidates, require_space: bool = False) -> list:
    """收集可见的分类名称（去重保序）

    树节点可能是 a/li/span；跳过树分组标题、分页和按钮文字。
    require_space=True 时只收“带空格”的分类名（如“FB 废品回收”），
    用于整页兜底时避开菜单链接。
    """
    seen = set()
    result = []
    for scope in candidates:
        for selector in CUSTOMER_CATEGORY_SELECTORS:
            try:
                items = scope.locator(selector)
                total = min(items.count(), 80)
            except Exception:
                continue
            for index in range(total):
                item = items.nth(index)
                try:
                    if not item.is_visible():
                        continue
                    text = " ".join((item.inner_text(timeout=300) or "").split())
                    if not text or len(text) > CUSTOMER_CATEGORY_MAX_LEN:
                        continue
                    if text.isdigit() or text in CUSTOMER_CATEGORY_SKIP:
                        continue
                    if require_space and " " not in text:
                        continue
                    if text in seen:
                        continue
                    seen.add(text)
                    result.append(text)
                except Exception:
                    continue
    return result


def _find_customer_category(candidates, text: str):
    """按分类文案找可见的分类节点（每次现找，避免 DOM 刷新后失效）"""
    for scope in candidates:
        for selector in CUSTOMER_CATEGORY_SELECTORS:
            try:
                items = scope.locator(selector)
                total = min(items.count(), 80)
            except Exception:
                continue
            for index in range(total):
                item = items.nth(index)
                try:
                    if not item.is_visible():
                        continue
                    if " ".join((item.inner_text(timeout=300) or "").split()) == text:
                        return item
                except Exception:
                    continue
    return None


def _refer_result_rows(dialog) -> list:
    """客户参照弹窗右侧结果表格中的数据行（按表格内容判断是否查到客户）"""
    for selector in (CUSTOMER_REFER_TABLE, ".refer-base-table"):
        try:
            tables = dialog.locator(selector)
            total = min(tables.count(), 3)
        except Exception:
            continue
        for index in range(total):
            table = tables.nth(index)
            try:
                if not table.is_visible():
                    continue
                rows = table.locator(
                    "tbody tr, .wui-table-row, .wui-table-tbody tr")
                found = []
                for row_index in range(min(rows.count(), 20)):
                    row = rows.nth(row_index)
                    try:
                        if row.is_visible() and (row.inner_text(timeout=300) or "").strip():
                            found.append(row)
                    except Exception:
                        continue
                if found:
                    return found
            except Exception:
                continue
    return []


def _refer_text_count(scope):
    """读取参照结果区的“共 N 条”文本（找不到返回 None）

    只认“共N条”这处提示，不按表格行数推断（行里可能混有模板/空行）。
    """
    try:
        items = scope.get_by_text(COUNT_TEXT_PATTERN)
        total = min(items.count(), 10)
    except Exception:
        return None
    fallback = None
    for index in range(total):
        item = items.nth(index)
        try:
            if not item.is_visible():
                continue
            text = " ".join((item.inner_text(timeout=300) or "").split())
            match = COUNT_TEXT_PATTERN.search(text)
            if not match:
                continue
            value = int(match.group(1))
            try:
                near = item.evaluate(
                    "el => !!el.closest('.refer-base-table, .wui-table, "
                    ".refer-search-table, .wui-modal')")
            except Exception:
                near = False
            if near:
                return value
            if fallback is None:
                fallback = value
        except Exception:
            continue
    return fallback


def _first_refer_count(candidates):
    """多个范围里读“共 N 条”，取第一个能读到的（None 表示读不到）"""
    for scope in candidates:
        value = _refer_text_count(scope)
        if value is not None:
            return value
    return None


def _first_refer_rows(candidates):
    """多个范围里取参照结果表格数据行"""
    for scope in candidates:
        rows = _refer_result_rows(scope)
        if rows:
            return rows
    return []


def _click_refer_table(page, candidates) -> bool:
    """点击结果表格（录制中用表格点击选中唯一结果）"""
    for scope in candidates:
        for selector in (CUSTOMER_REFER_TABLE, ".refer-base-table"):
            table = _first_visible(scope, lambda d, s=selector: d.locator(s))
            if table is None:
                continue
            try:
                table.click(timeout=3000)
                page.wait_for_timeout(600)
                return True
            except Exception:
                continue
    return False


def _select_customer_from_refer(page, dialog, timeout: int = 40) -> bool:
    """依次点击每个分类（只点一次），读“共 N 条”，只有 1 条时选中

    搜索后不按初始列表判断，也不重复点分类：一遍点完没有“1 条”就失败。
    条数只认结果区的“共N条”提示，不按表格行数推断。
    """
    frames = list(page.frames)
    candidates = [dialog] + frames

    categories = _collect_customer_categories([dialog])
    if not categories:
        categories = _collect_customer_categories(frames, require_space=True)
    wait_deadline = time.monotonic() + min(timeout, 10)
    while not categories and time.monotonic() < wait_deadline:
        page.wait_for_timeout(500)
        categories = _collect_customer_categories([dialog])
        if not categories:
            categories = _collect_customer_categories(frames, require_space=True)
    if not categories:
        logger.info("客户参照弹窗内未找到分类节点")
        return False
    logger.info(f"客户参照分类: {categories}")

    for name in categories:
        anchor = _find_customer_category([dialog] + frames, name)
        if anchor is None:
            continue
        try:
            anchor.click(timeout=3000)
        except Exception as exc:
            logger.warning(f"点击客户参照分类[{name}]失败: {exc}")
            continue
        page.wait_for_timeout(1200)

        count = _first_refer_count(candidates)
        rows = []
        if count is None:
            rows = _first_refer_rows(candidates)
            count = len(rows)
        logger.info(f"客户参照分类[{name}] 查询结果条数: {count}")
        if count != 1:
            continue

        if not rows:
            rows = _first_refer_rows(candidates)
        if rows:
            try:
                rows[0].click(timeout=3000)
                page.wait_for_timeout(600)
                return True
            except Exception as exc:
                logger.warning(f"选择客户参照结果行失败: {exc}")
                return False
        if _click_refer_table(page, candidates):
            return True
    return False


def _fill_customer_from_refer(page, value: str) -> bool:
    """“搜索结果暂无数据”时打开客户参照弹窗，按分类找到客户并确定"""
    icon = find_visible(page, lambda scope: scope.locator(CUSTOMER_REFER_ICON), timeout=3000)
    if icon is None:
        logger.warning("未找到报关客户参照按钮，无法二次查找")
        return False
    try:
        # 与录制一致：先点一下“暂无数据”收起下拉，再点参照按钮打开客户档案
        no_data = find_visible(
            page, lambda scope: scope.get_by_text(CUSTOMER_NO_DATA_PATTERN), timeout=300)
        if no_data is not None:
            try:
                no_data.click()
                page.wait_for_timeout(500)
            except Exception:
                pass
        icon.click()
        page.wait_for_timeout(1500)
        dialog = _refer_dialog(page)
        if dialog is None:
            logger.warning("未找到客户参照弹窗")
            return False

        tab = _first_visible(dialog, lambda d: d.get_by_role("tablist"))
        if tab is not None:
            try:
                tab.click()
                page.wait_for_timeout(800)
            except Exception:
                pass

        box = _first_visible(
            dialog, lambda d: d.get_by_role("textbox", name=CUSTOMER_SEARCH_BOX))
        if box is not None:
            fill_text(box, value, page)
            search = None
            for selector in CUSTOMER_SEARCH_ICON:
                search = _first_visible(dialog, lambda d, s=selector: d.locator(s))
                if search is not None:
                    break
            if search is not None:
                search.click()
                page.wait_for_timeout(1500)

        if not _select_customer_from_refer(page, dialog):
            logger.warning("客户参照弹窗中未查到客户: %s", value)
            return False

        confirm = find_visible(
            page,
            lambda scope: scope.get_by_role("button", name=re.compile(r"^确定(\(Y\))?$")),
            timeout=5000,
        )
        if confirm is not None:
            confirm.click()
            page.wait_for_timeout(1000)
        return True
    except Exception as e:
        logger.warning(f"客户参照二次查找失败: {e}")
        return False


def _cancel_new_declaration(page) -> bool:
    """点【取消】放弃当前新增单据；出现确认弹窗时点【确定(Y)】"""
    # 先关掉可能残留的参照下拉/提示，避免遮挡【取消】按钮
    try:
        page.keyboard.press("Escape")
        page.wait_for_timeout(300)
    except Exception:
        pass
    cancel = find_visible(
        page, lambda scope: scope.get_by_role("button", name=re.compile(r"^取消$")),
        timeout=5000)
    if cancel is None:
        logger.warning("未找到【取消】按钮，新增单据未确认取消")
        return False
    try:
        cancel.click()
    except Exception as exc:
        logger.warning(f"点击【取消】失败: {exc}")
        return False
    page.wait_for_timeout(800)

    confirm = find_visible(
        page,
        lambda scope: scope.get_by_role("button", name=re.compile(r"^(确定\(Y\)|确定)$")),
        timeout=3000,
    )
    if confirm is not None:
        try:
            confirm.click()
            page.wait_for_timeout(1500)
        except Exception as exc:
            logger.warning(f"点击【确定(Y)】失败: {exc}")
    logger.info("已取消新增单据")
    return True


def click_new(page) -> None:
    button = locate(page, lambda scope: scope.get_by_role("button", name="新增"),
                    timeout=30000, label="新增按钮")
    button.click()
    page.wait_for_timeout(3000)
    logger.info("BIP销售报关单已点击新增")


def fill_declaration(page, data: dict) -> None:
    """按录制顺序填写表头。"""
    org = _textbox_by_index(page, 0)
    _fill_refer_field(page, "销售组织", org, data.get("销售组织", ""))

    code = _textbox_by_index(page, 2)
    fill_text(code, data.get("报关单号", ""), page)
    logger.info("BIP已填报关单号: %s", data.get("报关单号"))

    trade_kind = _textbox_by_index(page, 3)
    _fill_refer_field(page, "贸易种类", trade_kind, data.get("贸易种类", ""))

    customer = _textbox_by_index(page, 4)
    _fill_customer(page, customer, data.get("报关客户", ""))

    currency = _editable(page, FIELD_SELECTORS["报关币种"], "报关币种")
    _fill_refer_field(page, "报关币种", currency, data.get("报关币种", ""))

    contract = _editable(page, FIELD_SELECTORS["合同号"], "合同号")
    fill_text(contract, data.get("合同号", ""), page)
    logger.info("BIP已填合同号: %s", data.get("合同号"))

    qty = _editable(page, FIELD_SELECTORS["报关数量"], "报关数量")
    fill_text(qty, _number_text(data.get("报关数量")), page)
    logger.info("BIP已填报关数量: %s", _number_text(data.get("报关数量")))

    price = _editable(page, FIELD_SELECTORS["报关单价"], "报关单价")
    fill_text(price, _number_text(data.get("报关单价")), page)
    logger.info("BIP已填报关单价: %s", _number_text(data.get("报关单价")))

    total = _editable(page, FIELD_SELECTORS["总价"], "总价")
    total.click()
    page.wait_for_timeout(300)
    logger.info("BIP总价由页面自动计算，未手工覆盖（数据值=%s）", _number_text(data.get("总价")))

    for field in ("运输费", "保险费"):
        locator = _editable(page, FIELD_SELECTORS[field], field)
        fill_text(locator, _number_text(data.get(field)), page)
        logger.info("BIP已填%s: %s", field, _number_text(data.get(field)))

    export_date = find_visible(page, lambda scope: scope.locator(".single-input"), timeout=5000)
    if export_date is None:
        export_date = locate(
            page,
            lambda scope: scope.get_by_role("textbox", name=re.compile("出口日期")),
            timeout=8000,
            label="出口日期",
        )
    date_value = _date_text(data.get("出口日期"))
    fill_text(export_date, date_value, page)
    logger.info("BIP已填出口日期: %s", date_value)

    trade_mode = _editable(page, FIELD_SELECTORS["贸易方式"], "贸易方式")
    _fill_refer_field(page, "贸易方式", trade_mode, data.get("贸易方式") or "出口")

    record_no = _editable(page, FIELD_SELECTORS["手册号"], "手册号")
    fill_text(record_no, data.get("手册号", ""), page)
    logger.info("BIP已填手册号: %s", data.get("手册号"))


def fill_exchange_rate(page, rate) -> bool:
    """填写【报关汇率】；汇率为空时不录入；选择器未知时按字段名兜底，失败只告警。"""
    text = "" if rate is None else str(rate).strip()
    if not text:
        logger.info("报关汇率为空，跳过录入")
        return False
    makers = (
        lambda scope: scope.get_by_role("textbox", name=re.compile("报关汇率")),
        lambda scope: scope.get_by_text("报关汇率").locator("xpath=following::input[1]"),
        lambda scope: scope.locator(
            ".exchangeRate input, .exchangerate input, .rate input, .pk_exchangerate input"),
    )
    for maker in makers:
        field = find_visible(page, maker, timeout=3000)
        if field is None:
            continue
        try:
            if field.is_editable():
                fill_text(field, str(rate), page)
                logger.info("BIP已填报关汇率: %s", rate)
                return True
        except Exception:
            continue
    logger.warning("未找到【报关汇率】输入框，汇率 %s 未填写，请人工确认", rate)
    return False


def _wait_success(page, timeout: int = 5000) -> str:
    for text in SUCCESS_TEXTS:
        if find_visible(page, lambda scope, t=text: scope.get_by_text(t), timeout=timeout):
            return text
    return ""


def click_save(page) -> bool:
    button = locate(page, lambda scope: scope.get_by_role("button", name="保存", exact=True),
                    timeout=15000, label="保存按钮")
    button.click()
    page.wait_for_timeout(2500)
    toast = _wait_success(page)
    if toast:
        logger.info("BIP销售报关单已保存: %s", toast)
        return True
    logger.warning("已点击【保存】，未捕获成功提示，请人工确认单据是否保存")
    return False


def _find_input_file(page):
    for scope in dialog_scopes(page):
        try:
            inputs = scope.locator("input[type='file']")
            if inputs.count() > 0:
                return inputs.first
        except Exception:
            continue
    return None


def _is_multiple_input(input_file) -> bool:
    try:
        return bool(input_file.evaluate("el => !!el.multiple"))
    except Exception:
        return False


def upload_attachments(page, files) -> int:
    """【更多】→【附件管理】批量/逐个上传已下载单据，上传后关闭弹窗。"""
    if not files:
        logger.warning("未找到待上传附件，跳过附件上传")
        return 0

    more = locate(page, lambda scope: scope.get_by_role("button", name=re.compile("更多")),
                  timeout=15000, label="更多按钮")
    more.click()
    page.wait_for_timeout(800)
    menu = locate(page, lambda scope: scope.get_by_role("menuitem", name=re.compile("附件管理")),
                  timeout=10000, label="附件管理菜单")
    menu.click()
    page.wait_for_timeout(2500)

    uploaded = 0
    input_file = _find_input_file(page)
    if input_file is not None and _is_multiple_input(input_file):
        try:
            input_file.set_input_files([str(path) for path in files])
            page.wait_for_timeout(3000)
            uploaded = len(files)
            logger.info("附件已批量上传 %d 个", uploaded)
        except Exception as exc:
            logger.warning("批量上传失败，改为逐个上传: %s", exc)
            uploaded = 0

    for path in files[uploaded:]:
        try:
            input_file = _find_input_file(page)
            if input_file is None:
                trigger = find_visible(
                    page, lambda scope: scope.get_by_role("button", name=re.compile("点此上传")),
                    timeout=3000)
                if trigger is not None:
                    trigger.click()
                    page.wait_for_timeout(500)
                input_file = _find_input_file(page)
            if input_file is None:
                logger.warning("未找到附件上传输入框，跳过: %s", path.name)
                continue

            input_file.set_input_files(str(path))
            page.wait_for_timeout(1200)
            if find_visible(page, lambda scope, n=path.name: scope.get_by_text(n), timeout=5000):
                logger.info("附件已上传: %s", path.name)
            else:
                logger.warning("已选择附件但未在列表看到文件名: %s", path.name)
            uploaded += 1
        except Exception as exc:
            logger.warning("附件上传失败: %s（%s）", path.name, exc)

    close = find_visible(
        page, lambda scope: scope.get_by_role("button", name=re.compile(r"^(Close|关闭|取消)$")),
        timeout=5000)
    if close is not None:
        close.click()
    else:
        page.keyboard.press("Escape")
    page.wait_for_timeout(1500)
    logger.info("附件管理已关闭，上传 %d/%d 个附件", uploaded, len(files))
    return uploaded


def back_to_list(page) -> None:
    """点【返回】回到销售报关单列表，准备下一张新增。"""
    back = locate(page, lambda scope: scope.locator(".back-btn-hotkey-wrapper"),
                  timeout=15000, label="返回按钮")
    back.click()
    page.wait_for_timeout(2000)
    logger.info("已返回销售报关单列表")


# ---------------------------------------------------------------------- 非新增单据
QUERY_SCHEME_TRIGGER = "默认查询单据状态"
QUERY_SCHEME_NAME = "默认查询-RPA"


def _select_query_scheme(page) -> None:
    """切换销售报关单列表查询方案为【默认查询-RPA】"""
    trigger = find_visible(
        page, lambda scope: scope.get_by_text(QUERY_SCHEME_TRIGGER), timeout=3000)
    if trigger is not None:
        trigger.click()
        page.wait_for_timeout(600)
    option = find_visible(
        page, lambda scope: scope.get_by_text(QUERY_SCHEME_NAME, exact=True), timeout=3000)
    if option is None:
        option = find_visible(
            page, lambda scope: scope.get_by_text(QUERY_SCHEME_NAME), timeout=2000)
    if option is None:
        logger.warning("未找到查询方案【%s】，按当前方案继续", QUERY_SCHEME_NAME)
        return
    option.click()
    page.wait_for_timeout(1500)
    logger.info("已切换查询方案: %s", QUERY_SCHEME_NAME)


def _open_status_select(page) -> bool:
    """打开列表页的“单据状态”下拉"""
    for scope in scopes(page):
        try:
            label = scope.get_by_text(re.compile("单据状态"))
            for index in range(min(label.count(), 5)):
                item = label.nth(index)
                if not item.is_visible():
                    continue
                container = item.locator(
                    "xpath=ancestor::*[contains(@class,'wui-col') or "
                    "contains(@class,'wui-form-item')][1]")
                select = container.locator(".wui-select-selection-search, .wui-select").first
                if select.count() > 0 and select.is_visible():
                    select.click()
                    page.wait_for_timeout(400)
                    return True
        except Exception:
            continue
    select = find_visible(
        page, lambda scope: scope.locator(".wui-select-selection-search"), timeout=3000)
    if select is None:
        return False
    select.click()
    page.wait_for_timeout(400)
    return True


def _click_list_query(page) -> None:
    for name in ("查询", "搜索"):
        button = find_visible(
            page, lambda scope, n=name: scope.get_by_role("button", name=re.compile(rf"^{n}$")),
            timeout=1500)
        if button is not None:
            button.click()
            page.wait_for_timeout(2500)
            logger.info("已点击【%s】查询销售报关单", name)
            return
    page.keyboard.press("Enter")
    page.wait_for_timeout(2500)


def open_existing_declaration(page, bill_no: str, status: str = "自由") -> None:
    """在销售报关单列表按单号+单据状态搜索并打开已有单据（不执行新增）"""
    logger.info("[%s] 搜索 BIP 已有销售报关单，单据状态=%s", bill_no, status)
    _select_query_scheme(page)

    box = locate(page, lambda scope: scope.get_by_role("textbox", name=re.compile("报关单号")),
                 timeout=15000, label="报关单号查询框")
    fill_text(box, bill_no, page)

    if status:
        if _open_status_select(page):
            if not _pick_option(page, status):
                logger.warning("[%s] 未选中单据状态【%s】，按当前条件查询", bill_no, status)
        else:
            logger.warning("[%s] 未找到单据状态下拉，按当前条件查询", bill_no)

    _click_list_query(page)

    row = find_visible(
        page, lambda scope: scope.get_by_text(bill_no, exact=True), timeout=30000)
    if row is None:
        raise RuntimeError(f"销售报关单列表中未找到单据: {bill_no}")
    row.click()
    page.wait_for_timeout(3000)
    logger.info("[%s] 已打开 BIP 销售报关单", bill_no)


def click_submit(page) -> bool:
    """点击单据【提交】，并处理确认弹窗"""
    button = find_visible(
        page, lambda scope: scope.get_by_role("button", name=re.compile(r"^提交$")),
        timeout=10000)
    if button is None:
        logger.warning("未找到【提交】按钮，请人工确认是否已提交")
        return False
    button.click()
    page.wait_for_timeout(1500)

    confirm = find_visible(
        page, lambda scope: scope.get_by_role("button", name=re.compile(r"^(确定|是|确认)$")),
        timeout=3000)
    if confirm is not None:
        confirm.click()
        page.wait_for_timeout(2500)

    toast = _wait_success(page, timeout=8000)
    if toast:
        logger.info("销售报关单已提交: %s", toast)
        return True
    logger.warning("已点击【提交】，未捕获成功提示，请人工确认提交结果")
    return False
