#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
RPUSI NetworkUSB 分组连接/断开独立测试脚本

验证“连接”“断开”指定设备的指定 USB 端口组（rfsnu -c / -d）：
- 不启动浏览器、不加载 config.xlsx、不影响主流程
- 设备地址、组号需要人工提供，脚本内留空；也可用命令行参数临时传入
- 组断开后，该组可被其他主机使用；组内所有端口一起断开，不能只断开单个端口
- roundtrip（连接→断开）用于一次验证两条命令，结束时该组处于断开状态

命令依据：《NetworkUSB 远程 USB 服务器命令行操作手册》
    rfsnu -d <device address> <groupnumber>    断开指定设备的组
    rfsnu -c <device address> <groupnumber>    连接指定设备的组
    rfsnu -L                                   列表当前添加的设备信息（本脚本执行前后各查一次）

device address 格式：(IP 或 域名)[:TCP端口]，TCP 端口可省略，出厂默认 3240。

用法：
    python tests/test_rpusi_group_disconnect.py                              # 默认断开
    python tests/test_rpusi_group_disconnect.py --ip 192.168.1.250 --group 1
    python tests/test_rpusi_group_disconnect.py --action connect --ip 192.168.1.250 --group 1
    python tests/test_rpusi_group_disconnect.py --action roundtrip --ip 192.168.1.250 --group 1
    python tests/test_rpusi_group_disconnect.py --ip 192.168.1.250:3240 --group 1 --dry-run
    python tests/test_rpusi_group_disconnect.py --rfsnu "C:\\Program Files\\RFS NetworkUSB\\rfsnu.exe"
"""
import argparse
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from log.loggingConfig import logger
from utils.usbhub import (
    ACTION_FLAGS,
    ACTION_LABELS,
    UsbHubError,
    find_rfsnu,
    run_rfsnu,
)

# ===================== 需要人工提供的信息（留空，运行时补全） =====================
# 设备地址，格式 "IP" 或 "IP:TCP端口"；RPUSI NetworkUSB WAN1 口
DEVICE_ADDRESS = "10.98.7.53:3240"

# TODO: 要操作的组号（整数，从 1 开始），例如 1
GROUP_NUMBER = None

# TODO: rfsnu.exe 完整路径；留空则在常见安装目录自动查找
RFS_NU_PATH = ""
# ==============================================================================

def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="RPUSI NetworkUSB 分组连接/断开测试")
    parser.add_argument("--ip", default=DEVICE_ADDRESS, help="设备地址，如 192.168.1.250 或 192.168.1.250:3240")
    parser.add_argument("--group", type=int, default=GROUP_NUMBER, help="要操作的组号，例如 1")
    parser.add_argument(
        "--action", choices=("disconnect", "connect", "roundtrip"), default="disconnect",
        help="disconnect=只断开（默认）；connect=只连接；roundtrip=先连接再断开，验证两条命令",
    )
    parser.add_argument("--rfsnu", default=RFS_NU_PATH, help="rfsnu.exe 路径，缺省自动查找")
    parser.add_argument("--timeout", type=int, default=20, help="单条命令超时秒数，默认 20")
    parser.add_argument(
        "--settle", type=int, default=5,
        help="roundtrip 中连接后等待系统识别 U 盾证书的秒数，默认 5",
    )
    parser.add_argument("--dry-run", action="store_true", help="只打印将执行的命令，不真正执行")
    parser.add_argument("--skip-list", action="store_true", help="跳过执行前后的 rfsnu -L 设备列表检查")
    return parser.parse_args()


def list_devices(exe: str, timeout: int) -> None:
    """rfsnu -L：列出当前已添加的设备，用于执行前后对比"""
    try:
        run_rfsnu(exe, ["-L"], timeout)
    except RuntimeError as e:
        logger.warning(f"设备列表查询失败（不影响端口操作）: {e}")


def run_action(exe: str, action: str, address: str, group: int, timeout: int) -> int:
    """执行一条连接/断开命令，返回返回码"""
    proc = run_rfsnu(exe, [ACTION_FLAGS[action], address, str(group)], timeout)
    if proc.returncode != 0:
        logger.error(
            "%s命令返回非 0（%s）：请检查设备地址是否可达、TCP 3240 是否放行、"
            "设备是否已在客户端添加、组号是否正确",
            ACTION_LABELS[action],
            proc.returncode,
        )
        return proc.returncode
    logger.info("%s命令已下发：%s 第 %s 组", ACTION_LABELS[action], address, group)
    return 0


def actions_of(name: str) -> list:
    """把 --action 展开为按顺序执行的命令列表"""
    return ["connect", "disconnect"] if name == "roundtrip" else [name]


def main() -> int:
    args = parse_args()

    address = str(args.ip or "").strip()
    group = args.group
    if not address:
        logger.error(
            "缺少设备地址：请填写脚本顶部 DEVICE_ADDRESS，或使用 --ip 传入，"
            "例如 --ip 192.168.1.250 或 --ip 192.168.1.250:3240"
        )
        return 2
    if group is None or int(group) < 1:
        logger.error(
            "缺少组号：请填写脚本顶部 GROUP_NUMBER，或使用 --group 传入（组号从 1 开始）"
        )
        return 2
    group = int(group)

    try:
        exe = find_rfsnu(args.rfsnu)
    except UsbHubError as e:
        logger.error(str(e))
        return 2
    if not exe:
        if not args.dry_run:
            logger.error(
                "未找到 rfsnu.exe：请先安装 RFS NetworkUSB 客户端（同目录安装包 NetworkUSB20250930_SHC.exe），"
                "或使用 --rfsnu 指定完整路径"
            )
            return 2
        exe = "<未找到 rfsnu.exe，请用 --rfsnu 指定>"

    actions = actions_of(args.action)
    logger.info("设备地址: %s，组号: %s，动作: %s，rfsnu: %s",
                address, group, "→".join(actions), exe)

    if args.dry_run:
        commands = " 和 ".join(f"{exe} {ACTION_FLAGS[action]} {address} {group}" for action in actions)
        logger.info("dry-run：将执行 %s -L 和 %s", exe, commands)
        return 0

    if not args.skip_list:
        logger.info("---- 执行前设备列表 ----")
        list_devices(exe, args.timeout)

    for index, action in enumerate(actions):
        code = run_action(exe, action, address, group, args.timeout)
        if code != 0:
            return code
        # roundtrip 连接后留出系统识别证书的时间，再执行断开
        if action == "connect" and index < len(actions) - 1 and args.settle > 0:
            logger.info("等待 %s 秒，让系统识别 U 盾证书...", args.settle)
            time.sleep(args.settle)

    if not args.skip_list:
        logger.info("---- 执行后设备列表 ----")
        list_devices(exe, args.timeout)

    if actions[-1] == "disconnect":
        logger.info(
            "请人工确认：客户端中该组颜色由红色/橙色变回灰色、组内 USB Port 由蓝色变回绿色；"
            "如需恢复连接可执行 %s -c %s %s",
            exe,
            address,
            group,
        )
    else:
        logger.info(
            "请人工确认：客户端中该组已连接（颜色变红/橙、USB Port 变蓝），"
            "系统能识别到 U 盾证书；如需断开可执行 %s -d %s %s",
            exe,
            address,
            group,
        )
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # 独立测试脚本，异常直接打日志便于手工排查
        logger.exception(f"测试执行异常: {exc}")
        sys.exit(1)
