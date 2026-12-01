#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
RPUSI NetworkUSB U盾端口开关

通过 RFS NetworkUSB 命令行 rfsnu 控制指定设备上某组 USB 端口（U盾）的
连接与断开：
    rfsnu -c <device address> <groupnumber>    连接指定设备的组
    rfsnu -d <device address> <groupnumber>    断开指定设备的组
    rfsnu -L                                   列出当前已添加的设备

device address 格式：(IP 或 域名)[:TCP端口]，TCP 端口省略时默认 3240。
"""
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

from log.loggingConfig import logger

DEFAULT_TCP_PORT = 3240
DEFAULT_TIMEOUT = 20

# 动作 -> (rfsnu 参数, 日志名称)
ACTION_FLAGS = {"connect": "-c", "disconnect": "-d"}
ACTION_LABELS = {"connect": "U盾连接", "disconnect": "U盾断开"}

# rfsnu.exe 一般随 RFS NetworkUSB 客户端安装在 Program Files 下的相关目录
SEARCH_ROOTS = [
    Path(os.environ.get("ProgramFiles", r"C:\Program Files")),
    Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")),
]
SEARCH_DIR_PATTERN = re.compile(r"rfs|networkusb|rpusi", re.IGNORECASE)
EXE_NAMES = ("rfsnu.exe", "RfsNu.exe", "rfsnu")


class UsbHubError(RuntimeError):
    """U盾端口连接/断开失败"""


def _parse_group(value) -> int:
    """组号兼容 Excel 数字/文本（1、1.0、"1"）"""
    try:
        group = int(float(str(value).strip()))
    except (TypeError, ValueError):
        raise UsbHubError(f"U盾组号无效: {value!r}") from None
    if group < 1:
        raise UsbHubError(f"U盾组号必须从 1 开始: {value!r}")
    return group


def _normalize_address(address: str) -> str:
    """设备地址校验，未写 TCP 端口时补默认端口"""
    text = str(address or "").strip()
    if not text:
        raise UsbHubError("U盾设备地址为空（公司盾配置“IP:TCP端口”）")
    host, _, port = text.rpartition(":")
    if not host or not port.isdigit():
        return f"{text}:{DEFAULT_TCP_PORT}"
    return text


def find_rfsnu(explicit_path: str = "") -> str:
    """查找 rfsnu.exe：优先使用显式路径，其次在 Program Files 相关目录，最后看 PATH"""
    if explicit_path:
        path = Path(explicit_path)
        if path.is_file():
            return str(path)
        raise UsbHubError(f"指定的 rfsnu 不存在: {explicit_path}")

    for root in SEARCH_ROOTS:
        if not root.exists():
            continue
        for sub in root.iterdir():
            if not sub.is_dir() or not SEARCH_DIR_PATTERN.search(sub.name):
                continue
            for exe in sub.rglob("rfsnu.exe"):
                return str(exe)

    for name in EXE_NAMES:
        found = shutil.which(name)
        if found:
            return found
    return ""


def _decode(data: bytes) -> str:
    """rfsnu 输出多为中文，Windows 下按 GBK 解码，失败时回退"""
    for encoding in ("gbk", "utf-8"):
        try:
            return data.decode(encoding).strip()
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace").strip()


def run_rfsnu(exe: str, args: list, timeout: int = DEFAULT_TIMEOUT) -> subprocess.CompletedProcess:
    """执行一条 rfsnu 命令，返回完成结果"""
    logger.info("执行命令: %s %s", exe, " ".join(args))
    try:
        proc = subprocess.run([exe, *args], capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired as e:
        raise UsbHubError(f"命令超时（{timeout}s）: {exe} {' '.join(args)}") from e

    stdout = _decode(proc.stdout or b"")
    stderr = _decode(proc.stderr or b"")
    if stdout:
        logger.info("标准输出: %s", stdout)
    if stderr:
        logger.warning("标准错误: %s", stderr)
    logger.info("返回码: %s", proc.returncode)
    return proc


class UsbHub:
    """某台 RPUSI NetworkUSB 设备上指定组（U盾）的连接/断开"""

    def __init__(self, device_address: str, group, exe_path: str = "",
                 timeout: int = DEFAULT_TIMEOUT):
        self.device_address = _normalize_address(device_address)
        self.group = _parse_group(group)
        self.exe_path = str(exe_path or "").strip()
        self.timeout = max(int(timeout or DEFAULT_TIMEOUT), 1)
        self._exe = ""

    def connect(self, settle: int = 0) -> bool:
        """连接该组端口（插入U盾）

        Args:
            settle: 连接后等待秒数；端口开启后系统识别证书需要数秒，
                需等证书就绪再登录
        """
        ok = self._switch("connect")
        if settle > 0:
            logger.info(f"等待 {settle} 秒，让系统识别U盾证书...")
            time.sleep(settle)
        return ok

    def disconnect(self) -> bool:
        """断开该组端口（释放U盾，供其他主机/公司使用）"""
        return self._switch("disconnect")

    def list_devices(self) -> None:
        """rfsnu -L：列出当前已添加的设备，便于排查"""
        try:
            run_rfsnu(self._executable(), ["-L"], self.timeout)
        except (UsbHubError, RuntimeError) as e:
            logger.warning(f"设备列表查询失败（不影响端口操作）: {e}")

    def _switch(self, action: str) -> bool:
        exe = self._executable()
        proc = run_rfsnu(
            exe, [ACTION_FLAGS[action], self.device_address, str(self.group)], self.timeout
        )
        if proc.returncode != 0:
            raise UsbHubError(
                f"{ACTION_LABELS[action]}失败（返回码 {proc.returncode}）: "
                f"{self.device_address} 第 {self.group} 组，请检查设备地址是否可达、"
                "TCP 端口是否放行、设备是否已在客户端添加、组号是否正确"
            )
        logger.info(f"{ACTION_LABELS[action]}完成: {self.device_address} 第 {self.group} 组")
        return True

    def _executable(self) -> str:
        if not self._exe:
            self._exe = find_rfsnu(self.exe_path)
            if not self._exe:
                raise UsbHubError(
                    "未找到 rfsnu.exe：请先安装 RFS NetworkUSB 客户端，"
                    "或在系统配置中配置 rfsnu 完整路径"
                )
        return self._exe
