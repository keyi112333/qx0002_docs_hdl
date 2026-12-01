#!/usr/bin/env python3
# -*- coding: utf-8 -*-
r"""
BIP 销售报关单：自动登录并填写，填写完成后进入 Playwright Inspector 录制后续操作

参考 tests/test_bip_declaration.py：
1. 登录 BIP → 工作台搜索【销售报关单】→ 新增；
2. 用结果表/详情导出的数据填写表头；
3. 填写完成后调用 page.pause()，在弹出的 Playwright Inspector 中
   点 Record 开始录制后续操作（保存/提交等），录制出的代码可追加到本脚本。

用法：
    python recordings/bip_declaration_record.py --result-file "D:\RPA CODE\qx0002_Docs_Hdl\data\测试工作目录\QX0002_报关单和放行通知单等单据的处理\04_Log\珠海\运行结果表\珠海-报关单和放行单等单据处理流程_运行结果表-2026.xlsx" --bill-no 520220260526015863
    python recordings/bip_declaration_record.py --detail-file "docs/示例数据/E20260001895493493-报关单详情-20261111 135639.xlsx" --supervision-mode 进料加工
"""
import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from config.config_loader import ConfigError, ConfigLoader
from log.loggingConfig import logger
from tests.test_bip_declaration import (
    DEFAULT_CONFIG,
    DEFAULT_LOGIN_URL,
    _login_url,
    load_bip_data,
)
from web.bip.declaration import MENU_NAME, click_new, fill_declaration
from web.bip.login import BipLogin


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="BIP 销售报关单：填写后进入 Inspector 录制")
    parser.add_argument("--config", default=str(DEFAULT_CONFIG), help="config.xlsx 路径")
    parser.add_argument("--url", default=DEFAULT_LOGIN_URL, help="BIP 登录地址，可只传域名")
    parser.add_argument("--credential", default=None, help="凭据目标名，缺省取系统配置.BIP凭据目标名")
    parser.add_argument("--detail-file", default=None, help="报关单详情导出 Excel（优先）")
    parser.add_argument("--result-file", default=None, help="运行结果表 Excel")
    parser.add_argument("--bill-no", default=None, help="结果表中的报关单号，缺省取最后一行")
    parser.add_argument("--supervision-mode", default="", help="详情解析用的中文监管方式（判“进料”用）")
    return parser.parse_args()


def run(args: argparse.Namespace) -> None:
    config_path = Path(args.config)
    if not config_path.exists():
        raise ConfigError(f"config.xlsx 不存在: {config_path}")
    loader = ConfigLoader(str(config_path))

    credential_name = str(args.credential or loader.get("系统配置.BIP凭据目标名") or "").strip()
    if not credential_name:
        raise ConfigError("未配置 BIP 凭据目标名: 系统配置.BIP凭据目标名（或用 --credential 指定）")

    data = load_bip_data(args)

    bip = BipLogin(loader, login_url=_login_url(args.url), credential_name=credential_name)
    try:
        bip.open()
        page = bip.search_menu(MENU_NAME)
        click_new(page)
        fill_declaration(page, data)
        print(f"已填写【{MENU_NAME}】，报关单号={data.get('报关单号')}")
        print("已进入 Playwright Inspector：点 Record 后录制保存/提交等后续操作，录制完点 Resume 继续。")
        page.pause()
        logger.info("录制结束，关闭BIP浏览器")
    finally:
        bip.close()


def main() -> int:
    args = parse_args()
    try:
        run(args)
        print("录制脚本执行完成")
        return 0
    except ConfigError as e:
        print(f"前置条件失败: {e}")
        return 1
    except Exception as e:
        logger.exception("BIP 销售报关单录制脚本失败")
        print(f"执行失败: {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
