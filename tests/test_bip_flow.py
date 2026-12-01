#!/usr/bin/env python3
# -*- coding: utf-8 -*-
r"""
BIP 完整串联测试：外币汇率 → 销售报关单逐单新增 → 上传附件 → 报关信息绑定

流程：
1. 登录 BIP，打开【外币汇率-全局】，选 E001 中间汇率方案并导出一次汇率表；
   解析“源币种 + 汇率日期 + 中间价”，按报关单出口日期所属月份 1 号取汇率；
2. 搜索【销售报关单】，按结果表中选定的报关单逐单处理：
   新增 → 填表头（含报关汇率）→ 保存 → 上传附件 → 报关信息绑定；
3. 绑定按签收数量/金额三条规则匹配，唯一命中才勾选（可能多行）并确定；
   无匹配/金额为空/组合不唯一时点【取消】；
4. 点【返回】回到列表，继续下一张报关单。

页面与业务动作实现在 web/bip/ 下，本脚本只负责取数与执行入口。

用法：
    python tests/test_bip_flow.py `
        --config "...\01_Config\config.xlsx" `
        --result-file "...\04_Log\珠海\运行结果表\珠海-...-2026.xlsx" `
        --bill-no 531620260004863835 `
        --attachment-dir "...\03_Output\珠海\下载单据" `
        --contract-no ZH20261015B-VER

    已有汇率表时可直接复用，不再导出：
    python tests/test_bip_flow.py ... --rate-file "...\BIP外币汇率\外币汇率-全局-xxx.xlsx"
"""
import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from config.config_loader import ConfigError, ConfigLoader
from data_processing.result_table import ResultTable
from log.loggingConfig import logger
from tests.test_bip_declaration import (
    DEFAULT_CONFIG,
    DEFAULT_LOGIN_URL,
    _login_url,
)
from utils.naming import parse_export_date
from web.bip.attachments import default_output_root, resolve_attachments
from web.bip.binding import bind_by_contract, target_values
from web.bip.declaration import (
    BIP_FIELDS,
    MENU_NAME,
    back_to_list,
    click_new,
    click_save,
    fill_declaration,
    fill_exchange_rate,
    upload_attachments,
)
from web.bip.login import BipLogin
from web.bip.rates import export_rate_file, load_rates, rate_for
from web.bip.ui import wait_browser_closed

DEFAULT_RATE_DIR = (
    ROOT / "data" / "QX0002_报关单和放行通知单等单据的处理" / "03_Output" / "BIP外币汇率"
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="BIP 汇率+报关单+附件+绑定完整串联测试")
    parser.add_argument("--config", default=str(DEFAULT_CONFIG), help="config.xlsx 路径")
    parser.add_argument("--url", default=DEFAULT_LOGIN_URL, help="BIP 登录地址，可只传域名")
    parser.add_argument("--result-file", required=True, help="运行结果表 Excel")
    parser.add_argument("--bill-no", action="append", default=[],
                        help="要处理的报关单号，可重复；缺省处理最后一行")
    parser.add_argument("--limit", type=int, default=0, help="未指定单号时处理最近 N 行，0 表示最后 1 行")
    parser.add_argument("--contract-no", default=None, help="合同号覆盖（缺省取结果表中的合同号）")
    parser.add_argument("--order-no", default=None, help="出口出库单据号，绑定查询时过滤，可空")
    parser.add_argument("--attachment", action="append", default=[], help="待上传附件，可重复指定")
    parser.add_argument("--attachment-dir", default=None, help="待上传附件查找目录")
    parser.add_argument("--rate-file", default=None, help="已有汇率导出文件，指定后不再导出")
    parser.add_argument("--rate-dir", default=str(DEFAULT_RATE_DIR), help="汇率导出目录")
    parser.add_argument("--skip-rate", action="store_true", help="跳过汇率获取与填写")
    parser.add_argument("--no-submit", action="store_true", help="绑定停在【确定】，不执行修改/保存")
    parser.add_argument("--close-browser", action="store_true", help="结束自动关闭浏览器")
    parser.add_argument("--pause", type=int, default=30, help="结束后浏览器保持打开的秒数")
    return parser.parse_args()


def _text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def select_rows(args: argparse.Namespace) -> list:
    table = ResultTable(Path(args.result_file))
    try:
        rows = table.rows()
    finally:
        table.close()
    if not rows:
        raise ConfigError(f"运行结果表没有数据行: {args.result_file}")
    if args.bill_no:
        wanted = {_text(value) for value in args.bill_no}
        rows = [row for row in rows if _text(row.get("报关单号")) in wanted]
        missing = wanted - {_text(row.get("报关单号")) for row in rows}
        if missing:
            raise ConfigError(f"结果表中未找到报关单号: {', '.join(sorted(missing))}")
    elif args.limit > 0:
        rows = rows[-args.limit:]
    else:
        rows = rows[-1:]
    return rows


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

    rows = select_rows(args)
    logger.info("本次处理报关单 %d 张: %s", len(rows),
                [_text(row.get("报关单号")) for row in rows])

    bip = BipLogin(loader, login_url=_login_url(args.url), credential_name=credential_name)
    results = []
    try:
        bip.open()

        rates = {}
        if not args.skip_rate:
            if args.rate_file:
                rate_file = Path(args.rate_file)
                if not rate_file.exists():
                    raise ConfigError(f"汇率文件不存在: {rate_file}")
            else:
                rate_file = export_rate_file(bip, args.rate_dir)
            rates = load_rates(rate_file)
            print(f"汇率表: {rate_file}（币种月份组合 {len(rates)} 个）")

        page = bip.search_menu(MENU_NAME)

        for row in rows:
            bill_no = _text(row.get("报关单号"))
            data = {field: row.get(field) for field in BIP_FIELDS}
            contract_no = _text(args.contract_no or row.get("合同号"))
            target_qty, target_amount = target_values(data)
            try:
                export_date = parse_export_date(row.get("出口日期"))
            except ValueError as exc:
                export_date = None
                logger.warning("[%s] 出口日期无效，跳过汇率: %s", bill_no, exc)
            attachments = _attachments(args, loader, bill_no)
            print(f"[{bill_no}] 合同号={contract_no or '-'} 报关数量={target_qty} 总价={target_amount} "
                  f"附件={len(attachments)}")

            rate = None
            if rates and export_date is not None:
                rate = rate_for(rates, row.get("报关币种"), export_date)
            if rate is None:
                # 汇率表导出失败或找不到该币种月份：本单不做录入
                print(f"[{bill_no}] 未找到报关汇率，本单不录入")
                results.append(f"{bill_no}: 未找到报关汇率，未录入")
                continue
            print(f"[{bill_no}] 报关汇率={rate}（{export_date:%Y-%m} 1号中间价）")
            data["报关汇率"] = rate

            try:
                if target_qty is None or target_amount is None:
                    raise ConfigError("缺少报关数量/总价（或报关单价）")

                click_new(page)
                fill_declaration(page, data)
                fill_exchange_rate(page, data["报关汇率"])
                click_save(page)
                uploaded = upload_attachments(page, attachments)
                matched = bind_by_contract(
                    page, contract_no, target_qty, target_amount,
                    order_no=_text(args.order_no), submit=not args.no_submit)
                if matched:
                    results.append(f"{bill_no}: 绑定 {matched} 行，附件 {uploaded} 个")
                else:
                    results.append(f"{bill_no}: 未匹配，已取消不提交，附件 {uploaded} 个")
            except Exception as exc:
                logger.exception("[%s] 处理失败", bill_no)
                results.append(f"{bill_no}: 失败 {exc}")
            finally:
                try:
                    back_to_list(page)
                except Exception as exc:
                    logger.warning("[%s] 返回列表失败: %s", bill_no, exc)

        print("处理结果:")
        for line in results:
            print(f"  {line}")

        if args.pause > 0:
            print(f"浏览器保持打开 {args.pause} 秒，可人工确认...")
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
        logger.exception("BIP 完整串联测试失败")
        print(f"测试失败: {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
