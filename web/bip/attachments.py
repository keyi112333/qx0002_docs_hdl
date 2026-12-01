#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""BIP 附件来源解析：显式文件 → 结果表路径列 → 下载目录按报关单号查找"""
from pathlib import Path

from data_processing.result_table import ResultTable
from data_processing.rules import PATH_COLUMNS
from log.loggingConfig import logger


def existing_files(paths) -> list:
    """去重并过滤不存在或为空的文件。"""
    result, seen = [], set()
    for path in paths:
        path = Path(path)
        try:
            if not path.is_file() or path.stat().st_size <= 0:
                logger.warning("附件不存在或为空，跳过: %s", path)
                continue
            key = str(path.resolve()).lower()
        except OSError as exc:
            logger.warning("附件不可访问，跳过: %s（%s）", path, exc)
            continue
        if key not in seen:
            seen.add(key)
            result.append(path)
    return result


def resolve_attachments(bill_no: str, result_file=None, explicit=None,
                        search_root=None) -> list:
    """按 显式附件 → 结果表路径列 → 下载目录 的顺序返回待上传文件。"""
    if explicit:
        return existing_files([Path(value) for value in explicit])

    if result_file and bill_no:
        table = ResultTable(Path(result_file))
        try:
            row = table.get(bill_no) or {}
        finally:
            table.close()
        paths = [Path(str(row.get(column)).strip()) for column in PATH_COLUMNS.values()
                 if str(row.get(column) or "").strip()]
        found = existing_files(paths)
        if found:
            return found

    root = Path(search_root) if search_root else None
    if bill_no and root is not None and root.exists():
        return existing_files(sorted(root.rglob(f"*{bill_no}*.pdf")))
    return []


def default_output_root(loader) -> Path:
    """按 config.xlsx 的基础路径 + 项目名称 + 输出目录得到 03_Output 根目录。"""
    base = str(loader.get("基础配置.基础路径") or "").strip()
    project = str(loader.get("基础配置.项目名称") or "").strip()
    output_name = str(loader.get("目录配置.输出目录") or "").strip() or "03_输出"
    if base and project:
        candidate = Path(base) / project / output_name
        if candidate.exists():
            return candidate
    return Path(base) if base else Path.cwd()
