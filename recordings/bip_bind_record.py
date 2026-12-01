#!/usr/bin/env python3
# -*- coding: utf-8 -*-
r"""
BIP 报关信息绑定：运行到查询结果后进入 Playwright Inspector 录制

复用 tests/test_bip_bind.py 的前半段流程：
登录 BIP → 销售报关单 → 新增 → 填表 → 保存 → 上传附件 →
【报关信息绑定】→ 删除订单信息 → 选查询方案“默认查询出口出库（合约）”并查询 →
打印查询结果（单据号/核销数量/核销金额）→ page.pause()

在 Inspector 中点击 Record 开始录制后续操作（勾选明细、修改、是否绑定、保存等），
录制完点 Resume 返回，然后手动关闭浏览器窗口结束。

用法：
    python recordings/bip_bind_record.py `
        --config "D:\RPA CODE\qx0002_Docs_Hdl\data\测试工作目录\QX0002_报关单和放行通知单等单据的处理\01_Config\config.xlsx" `
        --result-file "D:\RPA CODE\qx0002_Docs_Hdl\data\测试工作目录\QX0002_报关单和放行通知单等单据的处理\04_Log\珠海\运行结果表\珠海-报关单和放行单等单据处理流程_运行结果表-2026.xlsx" `
        --bill-no 531620260004863835
"""
import argparse
import re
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
from web.bip.binding import (
    cancel_binding,
    clear_order_info,
    open_binding_query,
    target_values,
    wait_binding_rows,
)
from web.bip.declaration import (
    MENU_NAME,
    click_new,
    click_save,
    fill_declaration,
    upload_attachments,
)
from web.bip.login import BipLogin
from web.bip.ui import locate, wait_browser_closed


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="BIP 报关信息绑定：查询后进入 Playwright 录制")
    parser.add_argument("--config", default=str(DEFAULT_CONFIG), help="config.xlsx 路径")
    parser.add_argument("--url", default=DEFAULT_LOGIN_URL, help="BIP 登录地址，可只传域名")
    parser.add_argument("--detail-file", default=None, help="报关单详情导出 Excel（优先）")
    parser.add_argument("--result-file", default=None, help="运行结果表 Excel")
    parser.add_argument("--bill-no", default=None, help="结果表中的报关单号，缺省取最后一行")
    parser.add_argument("--supervision-mode", default="", help="详情解析用的中文监管方式（判“进料”用）")
    parser.add_argument("--contract-no", default=None, help="合同号，缺省取数据中的合同号")
    parser.add_argument("--order-no", default=None, help="出口出库（合约）单据号，查询时过滤，可空")
    parser.add_argument("--attachment", action="append", default=[], help="待上传附件，可重复指定")
    parser.add_argument("--attachment-dir", default=None, help="待上传附件查找目录，缺省按 03_Output 查找")
    parser.add_argument("--skip-upload", action="store_true", help="跳过附件上传，直接进入报关信息绑定")
    return parser.parse_args()


def run(args: argparse.Namespace) -> None:
    config_path = Path(args.config)
    if not config_path.exists():
        raise ConfigError(f"config.xlsx 不存在: {config_path}")
    loader = ConfigLoader(str(config_path))

    credential_name = str(loader.get("系统配置.BIP凭据目标名") or "").strip()
    if not credential_name:
        raise ConfigError("未配置 BIP 凭据目标名: 系统配置.BIP凭据目标名（请在 config.xlsx 中配置）")

    data = load_bip_data(args)
    contract_no = str(args.contract_no or data.get("合同号") or "").strip()
    order_no = str(args.order_no or "").strip()
    bill_no = str(data.get("报关单号") or args.bill_no or "").strip()
    target_qty, target_amount = target_values(data)
    search_root = Path(args.attachment_dir) if args.attachment_dir else default_output_root(loader)
    attachments = resolve_attachments(bill_no, args.result_file, args.attachment, search_root)
    print(f"报关单号={bill_no}  合同号={contract_no or '-'}  "
          f"报关数量={target_qty}  总价={target_amount}")
    logger.info("待上传附件 %d 个: %s", len(attachments), [path.name for path in attachments])

    bip = BipLogin(loader, login_url=_login_url(args.url), credential_name=credential_name)
    try:
        bip.open()
        page = bip.search_menu(MENU_NAME)
        click_new(page)
        fill_declaration(page, data)
        click_save(page)

        if not args.skip_upload:
            upload_attachments(page, attachments)

        entry = locate(page, lambda scope: scope.get_by_role("button", name=re.compile("报关信息绑定")),
                       timeout=15000, label="报关信息绑定按钮")
        entry.click()
        page.wait_for_timeout(2500)

        clear_order_info(page)
        open_binding_query(page, contract_no, order_no)
        rows = wait_binding_rows(page)
        if not rows:
            print("查询为空：按未找到绑定数据处理，点击【取消】、不提交")
            cancel_binding(page)
            return
        logger.info("绑定查询返回 %d 行，进入 Inspector 录制后续操作", len(rows))

        print("已进入 Playwright Inspector：点 Record 录制勾选明细/修改/是否绑定/保存等操作，"
              "录制完点 Resume。")
        page.pause()
        logger.info("Inspector 录制结束")
    finally:
        wait_browser_closed(bip)


def main() -> int:
    args = parse_args()
    try:
        run(args)
        print("录制脚本执行完成")
        return 0
    except ConfigError as e:
        print(f"测试前置条件失败: {e}")
        return 1
    except Exception as e:
        logger.exception("BIP 报关信息绑定录制失败")
        print(f"执行失败: {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
