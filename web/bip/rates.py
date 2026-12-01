#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
BIP【外币汇率-全局】导出与汇率取值

- 选 E001 基准汇率方案-中间汇率（记账），每页 5000 条，输出到 EXCEL；
- 导出后按“共 N 条”校验行数，导出不全时逐页补导并合并；
- 汇率表解析：源币种 + 目的币种 + 汇率日期 + 中间价，
  按出口日期所属月份 1 号取“源币种→人民币”的中间价。
"""
import re
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Optional

import openpyxl
from openpyxl import Workbook

from log.loggingConfig import logger
from web.bip.ui import find_visible, locate, main_frame, scopes

RATE_MENU_NAME = "外币汇率-全局"
SCHEME_KEYWORD = "E001"
SCHEME_NAME = "E001 基准汇率方案-中间汇率（记账）"
RATE_PAGE_SIZE = 5000
MAX_EXPORT_PAGES = 200
TOTAL_PATTERN = re.compile(r"共\s*(\d+)\s*条")
RATE_CURRENCY_ALIASES = ("源币种", "币种", "货币", "原币种", "原币")
RATE_TARGET_ALIASES = ("目的币种", "目标币种", "兑换币种", "目标货币")
RATE_DATE_ALIASES = ("汇率日期", "生效日期", "业务日期", "日期")
RATE_VALUE_ALIASES = ("中间价", "中间汇率", "汇率")
# 报关汇率口径：源币种折算人民币（汇率表一个源币种会有多行不同“目的币种”）
DEFAULT_RATE_TARGET = "CNY"
CURRENCY_NAMES = {
    "美元": "USD", "人民币": "CNY", "欧元": "EUR", "日元": "JPY",
    "港币": "HKD", "港元": "HKD", "英镑": "GBP", "澳元": "AUD",
    "RMB": "CNY",
}
# 汇率币种映射配置（报关单提取的币种 -> BIP 汇率表中的源币种）
CURRENCY_MAP_SHEET = "汇率币种映射"
CURRENCY_MAP_KEY_ALIASES = ("报关单币种", "报关币种", "报关单币制", "币种")
CURRENCY_MAP_SOURCE_ALIASES = ("汇率源币种", "源币种", "汇率表源币种")


def export_rate_file(bip, out_dir) -> Path:
    """在当前 BIP 会话中导出汇率表，返回文件路径。

    BIP 的“输出到EXCEL”可能只导出当前页；若每页条数设置未生效，
    导出文件会缺少部分月份。这里按列表“共 N 条”校验，缺行时逐页补导再合并。
    """
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    page = bip.search_menu(RATE_MENU_NAME)
    try:
        select_scheme(page)
        total = read_total(page)
        set_page_size(page, RATE_PAGE_SIZE)
        stamp = datetime.now().strftime("%Y%m%d %H%M%S")
        parts, covered = [], set()
        for page_no in range(1, MAX_EXPORT_PAGES + 1):
            if page_no > 1:
                try:
                    jump_to_page(page, page_no)
                except Exception as exc:
                    logger.warning("汇率列表翻到第 %d 页失败，停止补导: %s", page_no, exc)
                    break
            try:
                part = export_excel(
                    page, out_dir / f"{RATE_MENU_NAME}-第{page_no}页-{stamp}.xlsx")
            except Exception:
                if not parts:
                    raise
                logger.warning("汇率第 %d 页导出失败，使用已导出的 %d 页", page_no, len(parts))
                break
            new_rows = [row for row in _read_export_rows(part) if row not in covered]
            if not new_rows:
                logger.warning("汇率第 %d 页没有新增数据，停止补导（共 %d 条）", page_no, total)
                if not parts:
                    parts.append(part)
                else:
                    part.unlink(missing_ok=True)
                break
            parts.append(part)
            covered.update(new_rows)
            if total <= 0 or len(covered) >= total:
                break
        if not parts:
            raise RuntimeError("BIP 汇率导出未得到数据")
        rows = max(len(covered) - 1, 0)  # 去掉表头
        if total > 0 and rows < total:
            logger.warning("汇率导出可能不完整: 列表共 %d 条，导出 %d 行", total, rows)
        if len(parts) == 1:
            return parts[0]
        merged = out_dir / f"{RATE_MENU_NAME}-合并-{stamp}.xlsx"
        merge_xlsx(parts, merged)
        return merged
    finally:
        try:
            page.close()
        except Exception:
            pass


def _iter_export_rows(path):
    """逐行读取 BIP 导出的 xlsx（迭代器）。

    BIP 导出文件的维度可能被写成 A1:A1（只有合并的标题单元格），
    openpyxl 只读模式会按该维度截断，实际读到的“表头”只剩第一列，
    导致汇率列名识别失败、汇率全部解析为空。遍历前重置维度可读到完整数据。
    """
    workbook = openpyxl.load_workbook(path, data_only=True, read_only=True)
    try:
        sheet = workbook.worksheets[0]
        reset = getattr(sheet, "reset_dimensions", None)
        if callable(reset):
            reset()
        for values in sheet.iter_rows(values_only=True):
            yield values
    finally:
        workbook.close()


def _read_export_rows(path) -> list:
    """读取导出文件的数据行（去空白）用于跨页去重与行数校验。"""
    rows = []
    for values in _iter_export_rows(path):
        if all(value is None or str(value).strip() == "" for value in values):
            continue
        rows.append(tuple("" if value is None else str(value).strip() for value in values))
    return rows


def read_total(page) -> int:
    """读取列表分页处的“共 N 条”，解析失败返回 0。"""
    for scope in scopes(page):
        try:
            matches = scope.get_by_text(TOTAL_PATTERN)
            total = matches.count()
        except Exception:
            continue
        for index in range(min(total, 20)):
            try:
                text = matches.nth(index).inner_text(timeout=1000)
            except Exception:
                continue
            found = TOTAL_PATTERN.search(text or "")
            if found:
                return int(found.group(1))
    return 0


def select_scheme(page) -> None:
    box = locate(page, lambda scope: scope.get_by_role("textbox", name="请搜索"))
    box.click()
    box.fill(SCHEME_KEYWORD)
    page.wait_for_timeout(1000)
    try:
        icon = main_frame(page).locator("i").first
        if icon.is_visible():
            icon.click()
    except Exception as exc:
        logger.warning("BIP方案搜索图标未点击: %s", exc)

    link = locate(page, lambda scope: scope.locator("a").filter(has_text=SCHEME_NAME),
                  timeout=30000)
    link.click()
    page.wait_for_timeout(1500)
    logger.info("BIP已选择汇率方案: %s", SCHEME_NAME)


def set_page_size(page, size: int = RATE_PAGE_SIZE) -> None:
    select = locate(page, lambda scope: scope.locator("#rc_select_0"), timeout=10000)
    select.click()
    select.fill(str(size))
    select.press("Enter")
    page.wait_for_timeout(2000)
    logger.info("BIP列表每页条数已设为 %d", size)


def jump_to_page(page, number: int) -> None:
    makers = (
        lambda scope: scope.locator(".rc-pagination-options-quick-jumper input"),
        lambda scope: scope.locator(".ant-pagination-options-quick-jumper input"),
    )
    last_error = None
    for maker in makers:
        try:
            box = locate(page, maker, timeout=5000)
        except Exception as exc:
            last_error = exc
            continue
        box.click()
        box.fill(str(number))
        box.press("Enter")
        page.wait_for_timeout(2000)
        logger.info("BIP列表已跳转到第 %d 页", number)
        return
    raise RuntimeError(f"未找到分页“跳至页”输入框: {last_error}")


def open_output_entry(page) -> None:
    output_menu = lambda scope: scope.get_by_role("menuitem", name="输出")
    if find_visible(page, output_menu, timeout=1000):
        return
    for scope in (page, main_frame(page), page.frame_locator("#forwardFrame")):
        try:
            buttons = scope.get_by_role("button").filter(has_text=re.compile(r"^$"))
            total = buttons.count()
        except Exception:
            continue
        for index in (1, 0, 2):
            if index >= total:
                continue
            button = buttons.nth(index)
            try:
                if not button.is_visible():
                    continue
                button.click(timeout=5000)
            except Exception as exc:
                logger.warning("BIP工具栏图标按钮(nth=%d)点击失败: %s", index, exc)
                continue
            page.wait_for_timeout(800)
            if find_visible(page, output_menu, timeout=2000):
                logger.info("BIP工具栏输出入口已展开(nth=%d)", index)
                return
    logger.warning("BIP工具栏输出入口未展开，继续查找“输出”菜单")


def export_excel(page, output: Path, timeout: int = 180000) -> Path:
    open_output_entry(page)
    menu = locate(page, lambda scope: scope.get_by_role("menuitem", name="输出"), timeout=30000)
    menu.click()
    page.wait_for_timeout(500)

    radio = locate(page, lambda scope: scope.get_by_role("radio", name="输出到EXCEL文件"),
                   timeout=15000)
    radio.check()
    page.wait_for_timeout(500)

    with page.expect_download(timeout=timeout) as info:
        confirm = locate(page, lambda scope: scope.get_by_role("button", name="确定(Y)"))
        confirm.click()
    download = info.value
    output.parent.mkdir(parents=True, exist_ok=True)
    download.save_as(str(output))
    logger.info("BIP导出文件已保存: %s", output)
    return output


def merge_xlsx(parts, output: Path) -> int:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "合并"
    header = None
    rows = 0
    for path in parts:
        for values in _iter_export_rows(path):
            if all(value is None or str(value).strip() == "" for value in values):
                continue
            if header is None:
                header = tuple(values)
                sheet.append(list(values))
                continue
            if tuple(values) == header:
                continue
            sheet.append(list(values))
            rows += 1
    output.parent.mkdir(parents=True, exist_ok=True)
    workbook.save(output)
    logger.info("BIP导出结果已合并: %s（数据行 %d）", output, rows)
    return rows


def load_currency_map(config) -> dict:
    """读取配置页“汇率币种映射”：报关单提取的币种 -> BIP 汇率源币种

    - 键与值都按 _norm_currency 归一化（中文名/代码互通、忽略大小写），
      因此配置里写“美元”或“USD”都能匹配报关单提取的“美元/USD”；
    - 未配置该工作表时返回空字典，保持原有的同名匹配逻辑。
    """
    try:
        rows = config.read_table(CURRENCY_MAP_SHEET)
    except Exception as exc:
        logger.warning("未读取“%s”配置页，按报关单币种直接匹配汇率: %s",
                       CURRENCY_MAP_SHEET, exc)
        return {}

    mapping, display = {}, []
    for row in rows:
        key = _row_value(row, CURRENCY_MAP_KEY_ALIASES)
        source = _row_value(row, CURRENCY_MAP_SOURCE_ALIASES)
        if not key or not source:
            continue
        key_code, source_code = _norm_currency(key), _norm_currency(source)
        if key_code in mapping and mapping[key_code] != source_code:
            logger.warning("汇率币种映射重复: %s 原映射 %s，已覆盖为 %s",
                           key, mapping[key_code], source_code)
        mapping[key_code] = source_code
        display.append(f"{key}->{source}")

    if mapping:
        logger.info("汇率币种映射已加载: %s", "，".join(display))
    return mapping


def load_rates(path) -> dict:
    """解析汇率表：{(源币种, 目的币种, (年, 月)): [(日期, 中间价), ...]}。"""
    rows = list(_iter_export_rows(path))

    header_index, columns = None, {}
    for index, row in enumerate(rows[:20]):
        texts = [_text(value) for value in row]
        found = {}
        for aliases, key in ((RATE_CURRENCY_ALIASES, "currency"),
                             (RATE_TARGET_ALIASES, "target"),
                             (RATE_DATE_ALIASES, "date"),
                             (RATE_VALUE_ALIASES, "rate")):
            for alias in aliases:
                if alias in texts:
                    found[key] = texts.index(alias)
                    break
        if {"currency", "date", "rate"} <= set(found):
            header_index, columns = index, found
            break
    if header_index is None:
        logger.warning("汇率表列名未识别，表头: %s", rows[0] if rows else "空")
        return {}

    rates = {}
    for row in rows[header_index + 1:]:
        currency = _norm_currency(row[columns["currency"]])
        target = _norm_currency(row[columns["target"]]) if "target" in columns else ""
        rate_date = _as_date(row[columns["date"]])
        rate = _as_decimal(row[columns["rate"]])
        if not currency or rate_date is None or rate is None:
            continue
        rates.setdefault((currency, target, (rate_date.year, rate_date.month)), []).append(
            (rate_date, rate))
    logger.info("汇率表解析完成: %s，币种/目的币种/月份组合 %d 个", path, len(rates))
    return rates


def rate_for(rates: dict, currency: str, export_date,
             currency_map: Optional[dict] = None, target: str = DEFAULT_RATE_TARGET):
    """取出口日期所属月份 1 号中间价；没有 1 号时取当月最早日期。

    currency 为报关单提取的币种，先经“汇率币种映射”转换为汇率源币种后再查表；
    汇率表同一源币种有多个“目的币种”，报关汇率取“源币种→target”的中间价，
    target 由配置“系统配置.报关汇率目的币种”指定，缺省为人民币。
    """
    currency = _norm_currency(currency)
    source = _norm_currency((currency_map or {}).get(currency, currency))
    target = _norm_currency(target)
    month = (export_date.year, export_date.month)
    candidates = rates.get((source, target, month)) or []
    if not candidates:
        # 兼容无“目的币种”列或汇率表只录了一个目的币种的场景
        others = [key for key in rates if key[0] == source and key[2] == month]
        if len(others) == 1:
            candidates = rates[others[0]]
        else:
            available = sorted({key[2] for key in rates if key[0] == source})
            logger.warning(
                "未找到汇率: 报关币种=%s 源币种=%s 目的币种=%s 月份=%s；"
                "该源币种已解析月份=%s，当月目的币种=%s",
                currency, source, target, _month_text(month),
                [_month_text(item) for item in available] or "无",
                [key[1] for key in others] or "无",
            )
            return None
    first_day = [rate for day, rate in candidates if day.day == 1]
    if first_day:
        return first_day[0]
    rate_date, rate = min(candidates)
    logger.info("汇率 %s→%s %s 无1号中间价，改取当月最早日期 %s: %s",
                source, target, _month_text(month), rate_date, rate)
    return rate


def _month_text(month) -> str:
    return f"{month[0]}-{month[1]:02d}"


def _text(value) -> str:
    return "" if value is None else str(value).strip()


def _row_value(row: dict, aliases) -> str:
    """从配置表行中按列名别名取第一个非空值"""
    for alias in aliases:
        value = row.get(alias)
        if value is not None and str(value).strip():
            return str(value).strip()
    return ""


def _norm_currency(value) -> str:
    text = _text(value).upper()
    return CURRENCY_NAMES.get(text, text)


def _as_date(value):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:  # Excel 日期序列号
            return (datetime(1899, 12, 30) + timedelta(days=float(value))).date()
        except (OverflowError, ValueError):
            return None
    text = _text(value)
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%Y%m%d",
                "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%dT%H:%M:%S",
                "%Y/%m/%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    # 兼容 2026-10-1 / 2026/10/1 这类不补零的日期
    found = re.match(r"^(\d{4})[-/](\d{1,2})[-/](\d{1,2})", text)
    if found:
        try:
            return date(int(found.group(1)), int(found.group(2)), int(found.group(3)))
        except ValueError:
            return None
    return None


def _as_decimal(value):
    if isinstance(value, Decimal):
        return value
    text = _text(value).replace(",", "")
    if not text or text == "-":
        return None
    try:
        return Decimal(text)
    except InvalidOperation:
        return None
