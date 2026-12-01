#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
通用浏览器管理（Playwright封装）
"""
import re
from pathlib import Path

from log.loggingConfig import logger

try:
    from playwright.sync_api import sync_playwright, Page, Browser
    HAS_PLAYWRIGHT = True
except ImportError:
    HAS_PLAYWRIGHT = False
    logger.warning("需要安装 playwright: pip install playwright && playwright install")

# 下载时隐藏浏览器下载气泡/下载中心菜单（Edge / Chromium）
DOWNLOAD_MENU_FEATURES = ("DownloadBubble", "DownloadBubbleV2", "msDownloadsHub")
# 解析不到 Playwright 内置列表时的兜底（playwright 1.61 的默认值）
FALLBACK_DISABLED_FEATURES = (
    "AvoidUnnecessaryBeforeUnloadCheckSync",
    "BoundaryEventDispatchTracksNodeRemoval",
    "DestroyProfileOnBrowserClose",
    "DialMediaRouteProvider",
    "GlobalMediaControls",
    "HttpsUpgrades",
    "LensOverlay",
    "MediaRouter",
    "PaintHolding",
    "ThirdPartyStoragePartitioning",
    "Translate",
    "AutoDeElevate",
    "RenderDocument",
    "OptimizationHints",
    "msForceBrowserSignIn",
    "msEdgeUpdateLaunchServicesPreferredVersion",
)
_disabled_features_cache = None


def _as_bool(value, default: bool = False) -> bool:
    """配置表里的布尔值可能是 True/False 字符串或“是/否”"""
    if value is None or str(value).strip() == "":
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("1", "true", "yes", "y", "是", "开", "开启")


def _playwright_disabled_features() -> tuple:
    """读取 Playwright 默认通过 --disable-features 关闭的特性

    自定义 --disable-features 会覆盖 Playwright 的默认值，追加下载相关特性时
    需要把默认项一起带上；解析失败时使用兜底列表。
    """
    global _disabled_features_cache
    if _disabled_features_cache is not None:
        return _disabled_features_cache
    try:
        import playwright

        root = Path(playwright.__file__).resolve().parent
        candidates = (
            root / "driver" / "package" / "lib" / "coreBundle.js",
            root / "driver" / "package" / "lib" / "server" / "chromium" / "chromiumSwitches.js",
        )
        for path in candidates:
            try:
                text = path.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            match = re.search(r"disabledFeatures\s*=\s*\[(.*?)\]\s*\.filter", text, re.S)
            if not match:
                match = re.search(r"disabledFeatures\s*=\s*\[(.*?)\]", text, re.S)
            if not match:
                continue
            names = re.findall(r'"([A-Za-z0-9_]+)"', match.group(1))
            if names:
                _disabled_features_cache = tuple(names)
                return _disabled_features_cache
    except Exception as e:
        logger.debug(f"读取 Playwright 默认 --disable-features 失败: {e}")
    _disabled_features_cache = FALLBACK_DISABLED_FEATURES
    return _disabled_features_cache


def _disable_features_arg(extra=()) -> str:
    """合并 Playwright 默认关闭特性与额外特性，生成 --disable-features 参数"""
    features = []
    for name in (*_playwright_disabled_features(), *extra):
        if name and name not in features:
            features.append(name)
    return "--disable-features=" + ",".join(features)


def split_browser_args(value) -> list:
    """解析“浏览器启动参数”配置：分号或换行分隔"""
    text = str(value or "").strip()
    if not text:
        return []
    return [arg.strip() for arg in re.split(r"[;\n]+", text) if arg.strip()]


def create_browser(config) -> "BrowserManager":
    """按系统配置创建浏览器（通道、无头、下载菜单、启动参数）"""
    return BrowserManager(
        headless=_as_bool(config.get("系统配置.无头模式"), False),
        channel=str(config.get("系统配置.浏览器通道") or "").strip() or None,
        show_download_menu=_as_bool(config.get("系统配置.显示下载菜单"), False),
        extra_args=split_browser_args(config.get("系统配置.浏览器启动参数")),
    )


class BrowserManager:
    """通用浏览器管理

    封装Playwright浏览器操作
    """

    def __init__(self, headless: bool = False, browser_type: str = "chromium",
                 channel: str = None, show_download_menu: bool = True, extra_args=None):
        self.playwright = None
        self.browser = None
        self.page = None
        self.headless = headless
        self.browser_type = browser_type
        self.channel = channel
        # 默认隐藏下载气泡/下载中心菜单，避免遮挡页面操作
        self.show_download_menu = show_download_menu
        self.extra_args = list(extra_args or [])

    def _launch_args(self) -> list:
        args = [str(arg).strip() for arg in self.extra_args if str(arg).strip()]
        if not self.show_download_menu and self.browser_type == "chromium":
            args.append(_disable_features_arg(DOWNLOAD_MENU_FEATURES))
        return args

    def start(self) -> bool:
        """启动浏览器"""
        if not HAS_PLAYWRIGHT:
            raise ImportError("需要安装 playwright: pip install playwright && playwright install")

        args = self._launch_args()
        logger.info(f"启动浏览器: {self.browser_type}, headless={self.headless}, "
                    f"channel={self.channel}, 显示下载菜单={self.show_download_menu}")
        if args:
            logger.info(f"浏览器启动参数: {' '.join(args)}")
        self.playwright = sync_playwright().start()

        # 选择浏览器类型
        if self.browser_type == "chromium":
            self.browser = self.playwright.chromium.launch(
                headless=self.headless, channel=self.channel, args=args)
        elif self.browser_type == "firefox":
            self.browser = self.playwright.firefox.launch(headless=self.headless)
        elif self.browser_type == "webkit":
            self.browser = self.playwright.webkit.launch(headless=self.headless)
        else:
            self.browser = self.playwright.chromium.launch(
                headless=self.headless, channel=self.channel, args=args)

        self.page = self.browser.new_page()
        logger.info("浏览器启动成功")
        return True

    def close(self) -> None:
        """关闭浏览器"""
        if self.browser:
            self.browser.close()
            logger.info("浏览器已关闭")
        if self.playwright:
            self.playwright.stop()

    def get_page(self) -> Page:
        """获取页面对象"""
        return self.page
