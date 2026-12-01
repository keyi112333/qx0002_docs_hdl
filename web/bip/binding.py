#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
BIP 报关信息绑定：查询出口出库（合约）→ 读取签收数量/金额 → 三规则匹配 → 勾选/取消

匹配规则（与表头报关数量/总价比较，唯一命中才勾选）：
1. 查询结果仅 1 行，签收数量、金额均一致；
2. 多行时，某行金额与目标一致且该金额在结果中只出现一次，该行签收数量也一致；
3. 多行按相同金额分组（可同时存在多组），组内签收数量汇总、金额汇总均与目标一致，
   且只有唯一一组命中时才绑定。
"""
import re
import time
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from log.loggingConfig import logger
from web.bip.ui import dialog_scopes, fill_text, find_visible, locate, wait_success

TABLE_SELECTORS = (".base-table-next.simple-table", ".wui-table", "table")
HEADER_SELECTORS = (
    "thead th", "thead td",
    ".wui-table-thead .wui-table-cell",
    ".wui-table-header .wui-table-cell",
    ".table-head .wui-table-cell",
    ".table-header .wui-table-cell",
)
BODY_SELECTORS = (
    "tbody tr",
    ".wui-table-tbody .wui-table-row",
    ".table-next-body-wrapper .wui-table-row",
    ".wui-table-row",
    "tr",
)
QTY_HEADERS = ("核销数量", "签收数量", "数量")
AMOUNT_HEADERS = ("核销金额", "签收金额", "金额")
DOC_HEADERS = ("单据号", "单号", "合同号")
SCROLL_JS = """
(el, [h, v]) => {
  const nodes = [el, ...el.querySelectorAll('*')];
  let parent = el.parentElement;
  while (parent) { nodes.push(parent); parent = parent.parentElement; }
  for (const node of nodes) {
    if (node.scrollWidth > node.clientWidth + 5) {
      node.scrollLeft = (node.scrollWidth - node.clientWidth) * h;
    }
    if (node.scrollHeight > node.clientHeight + 5) {
      node.scrollTop = (node.scrollHeight - node.clientHeight) * v;
    }
    node.dispatchEvent(new Event('scroll', {bubbles: true}));
  }
}
"""
ROW_ATTR_JS = """
(el) => {
  const rows = Array.from(el.querySelectorAll('tbody tr, .wui-table-row, [role="row"]'));
  return rows.map(row => Array.from(
    row.querySelectorAll('td, th, [role="gridcell"], [role="cell"], .wui-table-cell')
  ).map(cell => ({
    text: (cell.innerText || '').trim(),
    col: cell.getAttribute('aria-colindex') || cell.getAttribute('data-colindex') || '',
    key: cell.getAttribute('colkey') || ''
  })));
}
"""
ROW_CELLS_JS = """
(row) => Array.from(
  row.querySelectorAll('td, th, [role="gridcell"], [role="cell"], .wui-table-cell')
).map(cell => ({
  text: (cell.innerText || '').trim(),
  key: cell.getAttribute('colkey') || ''
}))
"""
HEADER_KEY_JS = """
(el) => Array.from(el.querySelectorAll('thead th')).map(th => ({
  text: (th.innerText || '').trim(),
  key: th.getAttribute('colkey') || ''
}))
"""
SCHEME_PATTERN = re.compile("默认查询出口出库")
NUMBER_PATTERN = re.compile(r"[-+]?\d[\d,]*\.?\d*")
QTY_TOLERANCE = Decimal("0.0001")
AMOUNT_TOLERANCE = Decimal("0.01")


def bind_by_contract(page, contract_no: str, target_qty: Decimal, target_amount: Decimal,
                     order_no: str = "", submit: bool = True) -> int:
    """【报关信息绑定】：清空订单信息 → 查询 → 按签收数量/金额匹配勾选/取消。

    返回勾选行数；0 表示未匹配并已点【取消】。
    """
    entry = locate(page, lambda scope: scope.get_by_role("button", name=re.compile("报关信息绑定")),
                   timeout=15000, label="报关信息绑定按钮")
    entry.click()
    # 等待绑定弹窗把查询条件/订单信息渲染出来，替代固定 2.5 秒等待
    _wait_binding_ready(page, prefer_order=bool(order_no))

    clear_order_info(page)
    open_binding_query(page, contract_no, order_no)
    rows = wait_binding_rows(page)
    if not rows:
        logger.warning("绑定查询未找到签收数量/金额完整的行，按未找到绑定数据处理")
        print("未找到可绑定数据：点击【取消】，不提交")
        cancel_binding(page)
        return 0

    matched, rule = match_binding_rows(rows, target_qty, target_amount)
    if not matched:
        logger.warning("未匹配到可勾选数据（报关数量=%s，总价=%s）", target_qty, target_amount)
        print(f"未匹配到可勾选数据（报关数量={target_qty}，总价={target_amount}）："
              "点击【取消】，不提交")
        cancel_binding(page)
        return 0
    print(f"命中{rule}: 勾选 {len(matched)} 行")
    logger.info("命中%s，勾选 %d 行", rule, len(matched))
    if _check_rows(page, matched) != len(matched):
        raise RuntimeError("部分核销明细勾选失败，请人工勾选后再确定")

    confirm = find_visible(
        page, lambda scope: scope.get_by_role("button", name="确定", exact=True), timeout=10000)
    if confirm is not None:
        confirm.click()
        page.wait_for_timeout(1500)
    else:
        logger.info("参照弹窗已关闭，无需再点【确定】")
    _dismiss_extra_confirm(page)

    if contract_no and find_visible(page, lambda scope, c=contract_no: scope.get_by_text(c),
                                    timeout=5000):
        logger.info("报关信息绑定已回填合同号: %s", contract_no)
    if submit:
        _mark_bound(page, target_qty, target_amount)
    return len(matched)


def target_values(data: dict) -> tuple:
    """取表头报关数量与总价；总价缺失时用 报关数量 × 报关单价 计算。"""
    qty = _decimal_of(data.get("报关数量"))
    amount = _decimal_of(data.get("总价"))
    if amount is None:
        price = _decimal_of(data.get("报关单价"))
        if qty is not None and price is not None:
            amount = (qty * price).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return qty, amount


def _wait_binding_ready(page, prefer_order: bool, timeout: int = 10) -> bool:
    """等待【报关信息绑定】弹窗渲染出查询条件或订单信息，替代固定等待。"""
    deadline = time.monotonic() + timeout
    while True:
        box, _ = _query_filter_box(page, prefer_order)
        if box is not None or _find_clear_button(page) is not None:
            return True
        if time.monotonic() >= deadline:
            logger.warning("等待报关信息绑定弹窗超时，继续后续操作")
            return False
        page.wait_for_timeout(150)


def _find_clear_button(page):
    """报关信息绑定弹窗里的订单信息清空按钮"""
    for scope in dialog_scopes(page):
        try:
            clears = scope.locator(
                ".wui-col-xs-12.wui-col.refer.clearfix.has-clear-button"
                ".refer-input-common > .refer-del-i")
            for index in range(min(clears.count(), 5)):
                item = clears.nth(index)
                if item.is_visible():
                    return item
        except Exception:
            continue
    for scope in dialog_scopes(page):
        try:
            clears = scope.locator(".refer-del-i")
            for index in range(min(clears.count(), 5)):
                item = clears.nth(index)
                if item.is_visible():
                    return item
        except Exception:
            continue
    return None


def clear_order_info(page) -> bool:
    item = _find_clear_button(page)
    if item is None:
        logger.info("订单信息为空或未找到清空按钮，跳过删除")
        return False
    try:
        item.click()
        page.wait_for_timeout(300)
    except Exception as exc:
        logger.warning("清空订单信息失败: %s", exc)
        return False
    logger.info("已删除报关信息绑定中的订单信息")
    return True


def open_binding_query(page, contract_no: str, order_no: str) -> None:
    """选查询方案，并按单据号或合同号过滤后查询。"""
    value = order_no or contract_no
    box, label = _query_filter_box(page, prefer_order=bool(order_no))
    if box is not None and value:
        fill_text(box, value, page)
        logger.info("绑定查询已填%s: %s", label, value)
    else:
        logger.warning("未找到绑定查询输入框，按页面默认条件查询")
    _choose_query_scheme(page)
    _click_query(page)


def _query_filter_box(page, prefer_order: bool = True):
    order_makers = (
        (lambda scope: scope.get_by_role("textbox", name=re.compile("单据号")), "单据号"),
        (lambda scope: scope.get_by_placeholder(re.compile("单据号")), "单据号"),
    )
    contract_makers = (
        (lambda scope: scope.get_by_role("textbox", name=re.compile("合同名称|合同号|合同")), "合同名称"),
        (lambda scope: scope.get_by_placeholder(re.compile("合同|搜索|请输入")), "查询条件"),
    )
    makers = order_makers + contract_makers if prefer_order else contract_makers
    for maker, label in makers:
        for scope in dialog_scopes(page):
            try:
                locator = maker(scope)
                for index in range(min(locator.count(), 10)):
                    item = locator.nth(index)
                    if item.is_visible() and item.is_editable():
                        return item, label
            except Exception:
                continue
    return None, ""


def _choose_query_scheme(page) -> bool:
    scheme = find_visible(page, lambda scope: scope.get_by_text(SCHEME_PATTERN), timeout=2500)
    if scheme is None:
        logger.info("未找到查询方案【默认查询出口出库（合约）】，按页面默认查询")
        return False
    try:
        scheme.click()
        page.wait_for_timeout(400)
        for scope in dialog_scopes(page):
            locator = scope.get_by_text(SCHEME_PATTERN)
            try:
                for index in range(locator.count() - 1, -1, -1):
                    item = locator.nth(index)
                    if item.is_visible():
                        item.click()
                        page.wait_for_timeout(600)
                        logger.info("已选择查询方案: 默认查询出口出库（合约）")
                        return True
            except Exception:
                continue
        logger.info("已点击查询方案，未找到展开选项，按当前选择继续")
        return True
    except Exception as exc:
        logger.warning("选择查询方案失败: %s", exc)
        return False


def _click_query(page) -> bool:
    for name in ("查询", "搜索", "查找"):
        button = find_visible(
            page, lambda scope, n=name: scope.get_by_role("button", name=re.compile(rf"^{n}$")),
            timeout=1500)
        if button is not None:
            button.click()
            logger.info("已点击【%s】查询绑定明细", name)
            return True
    page.keyboard.press("Enter")
    logger.info("未找到查询按钮，已用回车触发查询")
    return False


def wait_binding_rows(page, timeout: int = 30000) -> list:
    """轮询等待查询结果加载：先轻量判断表格是否已有数据行，再完整读取。"""
    deadline = time.monotonic() + timeout / 1000.0
    while True:
        if _table_has_data_rows(page):
            return _read_binding_rows(page)
        if time.monotonic() >= deadline:
            return []
        page.wait_for_timeout(200)


def _table_has_data_rows(page) -> bool:
    for scope in dialog_scopes(page):
        for table in _visible_tables(scope):
            try:
                if _header_texts(table) and len(_body_rows(table)) > 0:
                    return True
            except Exception:
                continue
    return False


def _read_binding_rows(page) -> list:
    for scope in dialog_scopes(page):
        for table in _visible_tables(scope):
            headers = _header_texts(table)
            col_qty = _column_index(headers, QTY_HEADERS)
            col_amount = _column_index(headers, AMOUNT_HEADERS)
            if col_qty is None or col_amount is None:
                continue
            col_doc = _column_index(headers, DOC_HEADERS)
            col_line = _column_index(headers, ("行号",))
            merged = _scan_table(page, table, headers, col_doc)
            _scroll_table(page, table, 0.0, 0.0)
            rows = []
            for cells in merged.values():
                qty = _decimal_of(cells.get(col_qty))
                amount = _decimal_of(cells.get(col_amount))
                if qty is None or amount is None:
                    continue
                doc_no = (cells.get(col_doc) or "").strip() if col_doc is not None else ""
                line_no = (cells.get(col_line) or "").strip() if col_line is not None else ""
                rows.append({"doc_no": doc_no, "line_no": line_no,
                             "qty": qty, "amount": amount})
            if not rows:
                rows = _rows_from_cell_attrs(table, col_qty, col_amount, col_doc, col_line)
            if rows:
                return rows
    return []


def _rows_from_cell_attrs(table, col_qty, col_amount, col_doc, col_line) -> list:
    try:
        data = table.evaluate(ROW_ATTR_JS)
    except Exception:
        return []
    key_map = _header_key_map(_header_cells_with_keys(table))
    rows = []
    for cells in data or []:
        mapping = {}
        indexed = [(int(cell["col"]), cell.get("text") or "")
                   for cell in cells if str(cell.get("col") or "").isdigit()]
        if indexed:
            base = 0 if min(index for index, _ in indexed) == 0 else 1
            mapping.update({index - base: text for index, text in indexed})
        mapping.update({key_map[cell["key"]]: cell.get("text") or ""
                        for cell in cells if cell.get("key") in key_map})
        qty = _decimal_of(mapping.get(col_qty))
        amount = _decimal_of(mapping.get(col_amount))
        if qty is None or amount is None:
            continue
        rows.append({
            "doc_no": (mapping.get(col_doc) or "").strip() if col_doc is not None else "",
            "line_no": (mapping.get(col_line) or "").strip() if col_line is not None else "",
            "qty": qty, "amount": amount,
        })
    return rows


def _scan_table(page, table, headers, doc_col) -> dict:
    col_count = len(headers)
    line_col = _column_index(headers, ("行号",))
    key_to_index = _header_key_map(_header_cells_with_keys(table))
    merged = {}
    for v_ratio in (0.0, 0.5, 1.0):
        key_by_index = {}
        for h_ratio in (0.0, 1.0):
            _scroll_table(page, table, h_ratio, v_ratio)
            for index, row in enumerate(_body_rows(table)):
                cells = _row_cells_data(row)
                if cells:
                    mapping = _map_row_cells([cell.get("text") or "" for cell in cells],
                                             col_count, h_ratio)
                    mapping.update({key_to_index[cell["key"]]: cell.get("text") or ""
                                    for cell in cells if cell.get("key") in key_to_index})
                else:
                    mapping = _map_row_cells(_row_texts(row), col_count, h_ratio)
                if not mapping:
                    continue
                key = _row_key(mapping, doc_col, line_col, index)
                if key.startswith("行序"):
                    key = key_by_index.get(index, key)
                else:
                    key_by_index.setdefault(index, key)
                merged.setdefault(key, {}).update(mapping)
    return merged


def _header_cells_with_keys(table) -> list:
    try:
        return table.evaluate(HEADER_KEY_JS) or []
    except Exception:
        return []


def _header_key_map(header_cells: list) -> dict:
    result, data_index = {}, 0
    for cell in header_cells:
        text = (cell.get("text") or "").strip()
        if not text:
            continue
        if cell.get("key"):
            result[cell["key"]] = data_index
        data_index += 1
    return result


def _row_cells_data(row) -> list:
    try:
        return row.evaluate(ROW_CELLS_JS) or []
    except Exception:
        return []


def _map_row_cells(cells, col_count: int, h_ratio: float) -> dict:
    values = list(cells)
    if not values:
        return {}
    if not values[0].strip() and len(values) <= col_count + 1:
        values = values[1:]
    if len(values) > col_count:
        values = values[-col_count:]
    if len(values) == col_count:
        return {index: value for index, value in enumerate(values)}
    offset = col_count - len(values) if h_ratio >= 0.75 else 0
    return {offset + index: value for index, value in enumerate(values)}


def _row_key(cells: dict, doc_col, line_col, fallback: int) -> str:
    doc = (cells.get(doc_col) or "").strip() if doc_col is not None else ""
    if doc:
        return doc
    line = (cells.get(line_col) or "").strip() if line_col is not None else ""
    return f"行{line}" if line else f"行序{fallback}"


def _scroll_table(page, table, h_ratio: float, v_ratio: float) -> None:
    try:
        steps = 3 if h_ratio >= 0.75 or v_ratio >= 0.75 else 1
        for _ in range(steps):
            table.evaluate(SCROLL_JS, [h_ratio, v_ratio])
            page.wait_for_timeout(100)
        if h_ratio >= 0.75 or v_ratio >= 0.75:
            box = table.bounding_box()
            if box:
                page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
                if h_ratio >= 0.75:
                    page.keyboard.down("Shift")
                    page.mouse.wheel(0, 1200)
                    page.keyboard.up("Shift")
                if v_ratio >= 0.75:
                    page.mouse.wheel(0, 1200)
                page.wait_for_timeout(120)
    except Exception as exc:
        logger.debug("表格滚动失败: %s", exc)


def _find_row_by_text(page, text: str):
    pattern = re.compile(re.escape(text))
    for scope in dialog_scopes(page):
        for selector in BODY_SELECTORS:
            try:
                rows = scope.locator(selector).filter(has_text=pattern)
                for index in range(min(rows.count(), 20)):
                    row = rows.nth(index)
                    if row.is_visible():
                        return row
            except Exception:
                continue
    return None


def match_binding_rows(rows: list, target_qty: Decimal, target_amount: Decimal) -> tuple:
    """按三种业务情况返回 (可绑定行, 命中规则)；无匹配或组合不唯一返回 ([], "")。"""
    amounts = [row["amount"] for row in rows]
    exact = [row for row in rows
             if _eq(row["qty"], target_qty, QTY_TOLERANCE)
             and _eq(row["amount"], target_amount, AMOUNT_TOLERANCE)]

    if len(rows) == 1:
        return (exact, "规则一：单行且签收数量/金额一致") if exact else ([], "")

    unique = [row for row in exact if amounts.count(row["amount"]) == 1]
    if len(unique) == 1:
        return unique, "规则二：金额唯一且数量/金额一致"

    groups = {}
    for row in rows:
        groups.setdefault(row["amount"], []).append(row)
    hits = []
    for group in groups.values():
        if len(group) < 2:
            continue
        qty_sum = sum((row["qty"] for row in group), Decimal("0"))
        amount_sum = sum((row["amount"] for row in group), Decimal("0"))
        if _eq(qty_sum, target_qty, QTY_TOLERANCE) and _eq(amount_sum, target_amount, AMOUNT_TOLERANCE):
            hits.append(group)
    if len(hits) == 1:
        return hits[0], "规则三：同金额多行汇总一致"
    return [], ""


def _check_rows(page, matched: list) -> int:
    checked = 0
    for row in matched:
        text = row.get("doc_no") or row.get("line_no") or ""
        locator = _find_row_by_text(page, text) if text else None
        if locator is None:
            logger.warning("未在页面上找到单据号/行号对应的行: %s", text or "-")
            continue
        try:
            checkbox = locator.get_by_role("checkbox")
            if checkbox.count() > 0:
                checkbox.first.check()
            else:
                locator.click()
            checked += 1
        except Exception as exc:
            logger.warning("勾选核销明细失败（%s）: %s", row.get("doc_no") or "-", exc)
    page.wait_for_timeout(200)
    return checked


def _visible_tables(scope) -> list:
    for selector in TABLE_SELECTORS:
        tables = []
        try:
            locator = scope.locator(selector)
            for index in range(min(locator.count(), 5)):
                item = locator.nth(index)
                if item.is_visible():
                    tables.append(item)
        except Exception:
            continue
        if tables:
            return tables
    return []


def _header_texts(table) -> list:
    for selector in HEADER_SELECTORS:
        try:
            cells = table.locator(selector)
            texts = [_locator_text(cells.nth(index)) for index in range(min(cells.count(), 40))]
            texts = [text for text in texts if text]
            if texts:
                return texts
        except Exception:
            continue
    return []


def _body_rows(table) -> list:
    for selector in BODY_SELECTORS:
        try:
            rows = table.locator(selector)
            if rows.count() > 0:
                return [rows.nth(index) for index in range(rows.count())]
        except Exception:
            continue
    return []


def _row_texts(row) -> list:
    for selector in ("td", ".wui-table-cell"):
        try:
            cells = row.locator(selector)
            if cells.count() > 0:
                return [_locator_text(cells.nth(index)) for index in range(cells.count())]
        except Exception:
            continue
    return []


def _locator_text(locator) -> str:
    try:
        return re.sub(r"\s+", "", locator.inner_text(timeout=1000))
    except Exception:
        return ""


def _column_index(headers: list, aliases: tuple):
    for alias in aliases:
        for index, header in enumerate(headers):
            if header == alias:
                return index
    for alias in aliases:
        for index, header in enumerate(headers):
            if alias in header:
                return index
    return None


def _decimal_of(value):
    if isinstance(value, Decimal):
        return value
    if value is None:
        return None
    match = NUMBER_PATTERN.search(str(value).replace(" ", ""))
    if not match:
        return None
    try:
        return Decimal(match.group(0).replace(",", ""))
    except InvalidOperation:
        return None


def _eq(left: Decimal, right: Decimal, tolerance: Decimal) -> bool:
    return abs(left - right) <= tolerance


def cancel_binding(page) -> bool:
    for name in ("取消", "Cancel", "关闭"):
        button = find_visible(
            page, lambda scope, n=name: scope.get_by_role("button", name=re.compile(rf"^{n}$")),
            timeout=2000)
        if button is not None:
            button.click()
            page.wait_for_timeout(1500)
            logger.info("已点击【%s】取消绑定，不提交", name)
            return True
    page.keyboard.press("Escape")
    page.wait_for_timeout(1000)
    logger.warning("未找到【取消】按钮，已按 Esc 关闭绑定弹窗，请人工确认未提交")
    return False


def _dismiss_extra_confirm(page) -> None:
    extra = find_visible(
        page, lambda scope: scope.get_by_role("button", name=re.compile(r"^(是|确认|确定)$")),
        timeout=2000)
    if extra is None:
        return
    try:
        extra.click()
        page.wait_for_timeout(800)
        logger.info("已确认绑定提示")
    except Exception:
        pass


def _mark_bound(page, target_qty: Decimal, target_amount: Decimal) -> bool:
    rows = _read_binding_rows(page)
    if rows:
        matched, _ = match_binding_rows(rows, target_qty, target_amount)
        if matched:
            _check_rows(page, matched)

    modify = find_visible(page, lambda scope: scope.get_by_role("button", name=re.compile(r"^修改$")),
                          timeout=5000)
    if modify is None:
        logger.warning("未找到【修改】按钮；请人工勾选明细并将“是否绑定”改为“是”后保存")
        return False
    modify.click()
    page.wait_for_timeout(800)

    if not _set_bound_yes(page):
        logger.warning("未找到“是否绑定”控件，请人工改为“是”后保存")
        return False

    save = locate(page, lambda scope: scope.get_by_role("button", name="保存", exact=True),
                  timeout=10000, label="保存按钮")
    save.click()
    page.wait_for_timeout(1500)
    toast = wait_success(page)
    if toast:
        logger.info("绑定已保存: %s", toast)
        return True
    logger.warning("已点击【保存】，未捕获成功提示，请人工确认绑定结果")
    return False


def _set_bound_yes(page) -> bool:
    radio = find_visible(page, lambda scope: scope.get_by_role("radio", name=re.compile(r"^是$")),
                         timeout=3000)
    if radio is not None:
        radio.check()
        page.wait_for_timeout(500)
        return True

    label = find_visible(page, lambda scope: scope.get_by_text(re.compile("是否绑定")), timeout=3000)
    if label is None:
        return False
    try:
        row = label.locator(
            "xpath=ancestor::*[self::div or self::td]"
            "[contains(@class,'wui-form-item') or contains(@class,'wui-col') "
            "or contains(@class,'form-item')][1]")
        select = row.locator(".wui-select, [role='combobox'], select").first
        if select.count() == 0 or not select.is_visible():
            return False
        select.click()
        page.wait_for_timeout(600)
        option = find_visible(page, lambda scope: scope.get_by_text("是", exact=True), timeout=2500)
        if option is None:
            page.keyboard.press("Escape")
            return False
        option.click()
        page.wait_for_timeout(500)
        return True
    except Exception as exc:
        logger.warning("设置“是否绑定”失败: %s", exc)
        return False
