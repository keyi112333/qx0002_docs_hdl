#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
BIP【销售报关单】新增写入独立测试脚本

数据来源（二选一）：
1. --detail-file：报关单详情导出 Excel，按 data_processing.declaration 解析；
2. --result-file（可选 --bill-no）：运行结果表，取该单已写入的结果行。

页面流程：登录 BIP → 搜索【销售报关单】→ 新增 → 按录制选择器填写表头 →
点“确定(Y)”提交（--dry-run 只填不提交）。页面操作实现在 web/bip/declaration.py。

用法：
    python tests/test_bip_declaration.py --credential QX0002_BIP \
        --detail-file "docs/示例数据/E20260001895493493-报关单详情-20261111 135639.xlsx"
    python tests/test_bip_declaration.py --credential QX0002_BIP \
        --result-file "data/.../运行结果表.xlsx" --bill-no 531620260004864277
"""
import argparse
import re
import sys
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from config.config_loader import ConfigError, ConfigLoader
from data_processing.declaration import parse_detail
from data_processing.result_table import ResultTable
from data_processing.rules import result_row_from_declaration
from log.loggingConfig import logger
from web.bip.declaration import BIP_FIELDS, MENU_NAME, click_new, fill_declaration
from web.bip.login import LOGIN_PATH, BipLogin
from web.bip.ui import find_visible, locate

DEFAULT_CONFIG = (
    ROOT / "data" / "QX0002_报关单和放行通知单等单据的处理" / "01_Config" / "config.xlsx"
)
DEFAULT_LOGIN_URL = "http://10.98.7.31:1022" + LOGIN_PATH


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="BIP 销售报关单新增写入独立测试")
    parser.add_argument("--config", default=str(DEFAULT_CONFIG), help="config.xlsx 路径")
    parser.add_argument("--url", default=DEFAULT_LOGIN_URL, help="BIP 登录地址，可只传域名")
    parser.add_argument("--credential", default=None, help="凭据目标名，缺省取系统配置.BIP凭据目标名")
    parser.add_argument("--detail-file", default=None, help="报关单详情导出 Excel（优先）")
    parser.add_argument("--result-file", default=None, help="运行结果表 Excel")
    parser.add_argument("--bill-no", default=None, help="结果表中的报关单号，缺省取最后一行")
    parser.add_argument("--supervision-mode", default="", help="详情解析用的中文监管方式（判“进料”用）")
    parser.add_argument("--dry-run", action="store_true", help="只填写不保存")
    parser.add_argument("--pause", type=int, default=30, help="填写/保存后浏览器保持打开的秒数")
    return parser.parse_args()


def _login_url(value: str) -> str:
    url = str(value or "").strip() or DEFAULT_LOGIN_URL
    return url if LOGIN_PATH in url else url.rstrip("/") + LOGIN_PATH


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
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d")
    if isinstance(value, date):
        return value.strftime("%Y-%m-%d")
    text = str(value or "").strip()
    if re.fullmatch(r"\d{8}", text):
        return f"{text[:4]}-{text[4:6]}-{text[6:]}"
    return text


def load_bip_data(args: argparse.Namespace) -> dict:
    """从详情导出或结果表取出写入 BIP 的字段。"""
    if args.detail_file:
        declaration = parse_detail(
            Path(args.detail_file),
            supervision_mode=str(args.supervision_mode or "").strip(),
        )
        logger.info("详情解析完成: %s", declaration.summary())
        data = result_row_from_declaration(declaration)
        data["报关单号"] = declaration.no
        return data

    if args.result_file:
        table = ResultTable(Path(args.result_file))
        try:
            if args.bill_no:
                row = table.get(args.bill_no)
                if row is None:
                    raise ConfigError(f"结果表中未找到报关单号: {args.bill_no}")
            else:
                rows = table.rows()
                if not rows:
                    raise ConfigError(f"结果表没有数据行: {args.result_file}")
                row = rows[-1]
        finally:
            table.close()
        return {field: row.get(field) for field in BIP_FIELDS}

    raise ConfigError("请用 --detail-file（详情导出）或 --result-file（运行结果表）指定数据来源")


def save_declaration(page) -> bool:
    button = locate(page, lambda scope: scope.get_by_role("button", name="确定(Y)"),
                    timeout=15000, label="确定(Y)按钮")
    button.click()
    page.wait_for_timeout(3000)
    for text in ("保存成功", "操作成功", "提交成功"):
        if find_visible(page, lambda scope, t=text: scope.get_by_text(t), timeout=3000):
            logger.info("BIP销售报关单已提交: %s", text)
            return True
    logger.warning("未捕获提交成功提示，请人工确认单据是否已保存")
    return False


def run(args: argparse.Namespace) -> None:
    config_path = Path(args.config)
    if not config_path.exists():
        raise ConfigError(f"config.xlsx 不存在: {config_path}")
    loader = ConfigLoader(str(config_path))

    credential_name = str(args.credential or loader.get("系统配置.BIP凭据目标名") or "").strip()
    if not credential_name:
        raise ConfigError("未配置 BIP 凭据目标名: 系统配置.BIP凭据目标名（或用 --credential 指定）")

    data = load_bip_data(args)
    logger.info("待写入BIP销售报关单: %s", {k: data.get(k) for k in BIP_FIELDS if data.get(k)})

    bip = BipLogin(loader, login_url=_login_url(args.url), credential_name=credential_name)
    try:
        bip.open()
        page = bip.search_menu(MENU_NAME)
        click_new(page)
        fill_declaration(page, data)

        if args.dry_run:
            print(f"DRY-RUN: 已填写【{MENU_NAME}】未保存，报关单号={data.get('报关单号')}")
        else:
            saved = save_declaration(page)
            print(f"PASS: 已填写并点【确定(Y)】提交【{MENU_NAME}】，报关单号={data.get('报关单号')}"
                  f"（成功提示={saved}）")

        if args.pause > 0:
            print(f"浏览器保持打开 {args.pause} 秒，可人工确认录入结果...")
            page.wait_for_timeout(args.pause * 1000)
    finally:
        bip.close()


def main() -> int:
    args = parse_args()
    try:
        run(args)
        print("测试通过")
        return 0
    except ConfigError as e:
        print(f"测试前置条件失败: {e}")
        return 1
    except Exception as e:
        logger.exception("BIP 销售报关单写入测试失败")
        print(f"测试失败: {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
