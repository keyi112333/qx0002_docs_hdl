#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
BIP 销售报关单：保存 → 上传已下载附件 → 按合同号查询并绑定（独立测试）

页面实现在 web/bip/ 下：
- web.bip.declaration：新增、填表、保存、附件上传
- web.bip.binding：报关信息绑定查询与三规则匹配
- web.bip.attachments：附件来源解析

流程：
1. 填写表头后点【保存】；
2. 【更多】→【附件管理】上传已下载单据；
3. 【报关信息绑定】→ 清空订单信息 → 填合同号（或 --order-no 填单据号）→ 查询；
4. 按签收数量/金额三条规则匹配，唯一命中才勾选并确定，否则取消不提交。

数据来源：--detail-file 报关单详情，或 --result-file 运行结果表 + --bill-no。
凭据目标名只从 config.xlsx 的 系统配置.BIP凭据目标名 读取。

用法：
    python tests/test_bip_bind.py \
        --result-file "data/.../运行结果表-2026.xlsx" --bill-no 531620260004864277 \
        --contract-no ZH20261015B-VER --attachment-dir "data/.../03_Output/珠海/下载单据" \
        --no-submit --pause 60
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
from web.bip.attachments import default_output_root, resolve_attachments
from web.bip.binding import bind_by_contract, target_values
from web.bip.declaration import (
    MENU_NAME,
    click_new,
    click_save,
    fill_declaration,
    upload_attachments,
)
from web.bip.login import BipLogin
from web.bip.ui import wait_browser_closed


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="BIP 保存、上传附件并按签收数量/金额匹配绑定独立测试")
    parser.add_argument("--config", default=str(DEFAULT_CONFIG), help="config.xlsx 路径")
    parser.add_argument("--url", default=DEFAULT_LOGIN_URL, help="BIP 登录地址，可只传域名")
    parser.add_argument("--detail-file", default=None, help="报关单详情导出 Excel（优先）")
    parser.add_argument("--result-file", default=None, help="运行结果表 Excel")
    parser.add_argument("--bill-no", default=None, help="结果表中的报关单号，缺省取最后一行")
    parser.add_argument("--supervision-mode", default="", help="详情解析用的中文监管方式（判“进料”用）")
    parser.add_argument("--contract-no", default=None, help="合同号（绑定查询条件），缺省取数据中的合同号")
    parser.add_argument("--order-no", default=None, help="出口出库（合约）单据号，绑定查询时过滤，可空")
    parser.add_argument("--attachment", action="append", default=[], help="待上传附件，可重复指定")
    parser.add_argument("--attachment-dir", default=None, help="待上传附件查找目录，缺省按 03_Output 查找")
    parser.add_argument("--no-submit", action="store_true", help="绑定停在【确定】，不执行修改/保存")
    parser.add_argument("--dry-run", action="store_true", help="只填写不保存、不上传、不绑定")
    parser.add_argument("--close-browser", action="store_true",
                        help="测试结束自动关闭浏览器；默认保持打开，手动关闭窗口后才退出")
    parser.add_argument("--pause", type=int, default=30, help="结束后浏览器保持打开的秒数")
    return parser.parse_args()


def _text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def _attachments(args: argparse.Namespace, loader: ConfigLoader, bill_no: str) -> list:
    search_root = Path(args.attachment_dir) if args.attachment_dir else default_output_root(loader)
    return resolve_attachments(bill_no, args.result_file, args.attachment, search_root)


def run(args: argparse.Namespace) -> None:
    config_path = Path(args.config)
    if not config_path.exists():
        raise ConfigError(f"config.xlsx 不存在: {config_path}")
    loader = ConfigLoader(str(config_path))

    credential_name = str(loader.get("系统配置.BIP凭据目标名") or "").strip()
    if not credential_name:
        raise ConfigError("未配置 BIP 凭据目标名: 系统配置.BIP凭据目标名（请在 config.xlsx 中配置）")

    data = load_bip_data(args)
    contract_no = _text(args.contract_no or data.get("合同号"))
    order_no = _text(args.order_no)
    target_qty, target_amount = target_values(data)
    if target_qty is None or target_amount is None:
        raise ConfigError("缺少报关数量/总价（或报关单价），无法按签收数量/金额匹配绑定")
    bill_no = _text(data.get("报关单号") or args.bill_no)
    attachments = _attachments(args, loader, bill_no)
    logger.info("绑定目标: 报关数量=%s，总价=%s，合同号=%s，单据号=%s，待上传附件 %d 个: %s",
                target_qty, target_amount, contract_no or "-", order_no or "-",
                len(attachments), [path.name for path in attachments])

    bip = BipLogin(loader, login_url=_login_url(args.url), credential_name=credential_name)
    try:
        bip.open()
        page = bip.search_menu(MENU_NAME)
        click_new(page)
        fill_declaration(page, data)

        if args.dry_run:
            print(f"DRY-RUN: 已填写【{MENU_NAME}】未保存，报关单号={bill_no}，合同号={contract_no}")
        else:
            click_save(page)
            uploaded = upload_attachments(page, attachments)
            matched = bind_by_contract(
                page, contract_no, target_qty, target_amount,
                order_no=order_no, submit=not args.no_submit)
            if matched:
                print(f"PASS: 已保存【{MENU_NAME}】，上传附件 {uploaded}/{len(attachments)} 个，"
                      f"按签收数量/金额匹配 {matched} 行"
                      f"（报关数量={target_qty}，总价={target_amount}，报关单号={bill_no}）")
            else:
                print(f"PASS: 已保存【{MENU_NAME}】，上传附件 {uploaded}/{len(attachments)} 个，"
                      f"但未匹配到可勾选数据，已点【取消】、未提交绑定"
                      f"（报关数量={target_qty}，总价={target_amount}，报关单号={bill_no}）")

        if args.pause > 0:
            print(f"浏览器保持打开 {args.pause} 秒，可人工确认上传与绑定结果...")
            page.wait_for_timeout(args.pause * 1000)
    finally:
        if args.close_browser:
            bip.close()
        else:
            wait_browser_closed(bip)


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
        logger.exception("BIP 附件上传与报关信息绑定测试失败")
        print(f"测试失败: {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
