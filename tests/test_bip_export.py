#!/usr/bin/env python3
# -*- coding: utf-8 -*-
r"""
BIP【外币汇率-全局】导出独立测试脚本

流程：登录 BIP → 工作台搜索【外币汇率-全局】→ 选 E001 中间汇率方案 →
每页 5000 条 → 输出到 EXCEL（超过 5000 条分两批导出并合并）。
导出实现在 web/bip/rates.py。

用法：
    python tests/test_bip_export.py --credential QX0002_BIP
    python tests/test_bip_export.py --credential QX0002_BIP --out-dir "D:\...\BIP外币汇率"
"""
import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from config.config_loader import ConfigError, ConfigLoader
from log.loggingConfig import logger
from web.bip.login import LOGIN_PATH, BipLogin
from web.bip.rates import export_rate_file

DEFAULT_CONFIG = (
    ROOT / "data" / "QX0002_报关单和放行通知单等单据的处理" / "01_Config" / "config.xlsx"
)
DEFAULT_OUTPUT_DIR = (
    ROOT / "data" / "QX0002_报关单和放行通知单等单据的处理" / "03_Output" / "BIP外币汇率"
)
DEFAULT_LOGIN_URL = "http://218.14.150.108:8088" + LOGIN_PATH


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="BIP 外币汇率-全局 导出独立测试")
    parser.add_argument("--config", default=str(DEFAULT_CONFIG), help="config.xlsx 路径")
    parser.add_argument("--url", default=DEFAULT_LOGIN_URL, help="BIP 登录地址，可只传域名")
    parser.add_argument("--credential", default=None, help="凭据目标名，缺省取系统配置.BIP凭据目标名")
    parser.add_argument("--out-dir", default=str(DEFAULT_OUTPUT_DIR), help="导出目录")
    parser.add_argument("--pause", type=int, default=30, help="导出后浏览器保持打开的秒数")
    return parser.parse_args()


def _login_url(value: str) -> str:
    url = str(value or "").strip() or DEFAULT_LOGIN_URL
    return url if LOGIN_PATH in url else url.rstrip("/") + LOGIN_PATH


def run(args: argparse.Namespace) -> None:
    config_path = Path(args.config)
    if not config_path.exists():
        raise ConfigError(f"config.xlsx 不存在: {config_path}")
    loader = ConfigLoader(str(config_path))

    credential_name = str(args.credential or loader.get("系统配置.BIP凭据目标名") or "").strip()
    if not credential_name:
        raise ConfigError("未配置 BIP 凭据目标名: 系统配置.BIP凭据目标名（或用 --credential 指定）")

    bip = BipLogin(loader, login_url=_login_url(args.url), credential_name=credential_name)
    try:
        bip.open()
        output = export_rate_file(bip, args.out_dir)
        print(f"PASS: 外币汇率已导出: {output}")
        if args.pause > 0:
            print(f"浏览器保持打开 {args.pause} 秒，可人工确认导出结果...")
            bip.page.wait_for_timeout(args.pause * 1000)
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
        logger.exception("BIP 外币汇率导出测试失败")
        print(f"测试失败: {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
