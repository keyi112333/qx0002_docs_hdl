#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
业务规则：时间分段、待处理清单、单据完整性、状态取值（开发文档 8.4 / 8.5 / 8.6 / 8.10 / 9.1 / 9.5）
"""
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from data_processing.declaration import Declaration, DeclarationLine
from data_processing.result_table import (
    COL_ATTACH_UPLOAD_STATUS,
    COL_BIND_STATUS,
    COL_BIP_EXISTS,
    COL_STATUS,
)
from log.loggingConfig import logger

# 运行状态（8.10.1）
PENDING = "待处理"
SKIP_UPLOADED = "跳过-已上传附件"
SKIP_SUCCESS = "跳过-已成功"
DOWNLOADING = "下载中"
DOWNLOADED = "下载完成"
ENTERING = "录入中"
ENTERED = "录入完成"
BINDING = "绑定中"
SUCCESS = "成功"
SUCCESS_MANUAL = "成功-人工已处理"
TO_RERUN = "待补跑"
MANUAL = "需人工"
FAIL_DOWNLOAD = "失败-下载失败"
FAIL_ENTRY = "失败-录入失败"
FAIL_PARSE = "失败-解析失败"
FAIL_LOCKED = "失败-文件占用"

# 补跑范围：待补跑/失败（8.11）
RERUN_STATUSES = (TO_RERUN, FAIL_DOWNLOAD, FAIL_ENTRY, FAIL_LOCKED)

# 结果表“附件上传状态”取值
UPLOAD_DONE = "已完成上传"
UPLOAD_FAILED = "附件上传失败"

# 结果表“BIP报关单存在状态”取值
BIP_EXISTS = "已存在"
BIP_MISSING = "不存在"

# BIP 单据状态（RPA_bgdzt）
STATUS_APPROVED = "审批通过"
STATUS_FREE = "自由"

# 处理模式
MODE_NEW = "new"
MODE_NON_NEW = "non_new"

# 六类交付单据（4.3）
DOC_DECLARATION = "报关单"
DOC_RELEASE = "放行通知单"
DOC_ENTRUST = "电子委托协议"
DOC_INVOICE = "发票"
DOC_PACKING = "装箱单"
DOC_BONDED = "保税核注清单"

# 结果表“文件路径”列名（第 19～24 列，模板列名原样）
PATH_COLUMNS = {
    DOC_RELEASE: "放行通知单路径",
    DOC_ENTRUST: "电子委托协议路径",
    DOC_INVOICE: "发票路径",
    DOC_PACKING: "装箱单路径",
    DOC_BONDED: "报税核注清单路径",
    DOC_DECLARATION: "报关单路径",
}


def parse_period(text: Any) -> Optional[Tuple[date, date]]:
    """解析“最近操作时间期间”配置：yyyymmdd-yyyymmdd（如 20260917-20261117）"""
    value = str(text).strip() if text is not None else ""
    if not value:
        return None
    match = re.fullmatch(r"(\d{8})\s*-\s*(\d{8})", value)
    if not match:
        raise ValueError(f"最近操作时间期间格式应为 yyyymmdd-yyyymmdd: {value}")
    start = datetime.strptime(match.group(1), "%Y%m%d").date()
    end = datetime.strptime(match.group(2), "%Y%m%d").date()
    if start > end:
        raise ValueError(f"最近操作时间期间起止日期颠倒: {value}")
    return start, end


def build_period_windows(start: date, end: date, step: int = 7) -> List[Tuple[date, date]]:
    """把起止区间按“从末尾向前、每段 step 天”拆分查询窗口"""
    step = max(int(step), 1)
    windows, seg_end = [], end
    while seg_end >= start:
        seg_start = max(start, seg_end - timedelta(days=step - 1))
        windows.append((seg_start, seg_end))
        seg_end = seg_start - timedelta(days=1)
    return windows


def build_windows(today: date, total_days: int = 62, step: int = 7) -> List[Tuple[date, date]]:
    """按“今天向前、每段 step 天”拆分查询窗口（8.4）"""
    start = today - timedelta(days=max(int(total_days), 1) - 1)
    return build_period_windows(start, today, step)


def resolve_range(config, company: Optional[dict] = None,
                  today: Optional[date] = None) -> Tuple[date, date]:
    """最近操作时间查询范围

    优先使用“公司盾配置”中该公司的“最近操作时间”：
    - 纯数字：按最近 N 天处理；
    - 含“-”：按 yyyymmdd-yyyymmdd 区间处理。
    公司未配置时回退到“系统配置.最近操作时间期间/最近操作时间”与业务参数。
    """
    company_text = str((company or {}).get("最近操作时间") or "").strip()
    if company_text.isdigit():
        days = int(company_text)
    else:
        period = parse_period(company_text)
        if period:
            return period
        period = parse_period(config.get("系统配置.最近操作时间期间"))
        if period:
            return period
        days = int(
            config.get("系统配置.最近操作时间")
            or config.get("业务参数.查询最近操作天数", 62)
            or 62
        )

    end = today or date.today()
    return end - timedelta(days=max(days, 1) - 1), end


def resolve_windows(config, company: Optional[dict] = None,
                    today: Optional[date] = None) -> List[Tuple[date, date]]:
    """报关单列表查询窗口：查询范围按公司/配置解析后，再按“查询分段天数”拆分"""
    start, end = resolve_range(config, company, today)
    step = int(config.get("业务参数.查询分段天数", 7) or 7)
    return build_period_windows(start, end, step)


def need_bonded(supervision_mode: str, keyword: str = "进料") -> bool:
    """监管方式（中文名）包含配置关键字时需下载保税核注清单（9.5）"""
    return bool(keyword) and keyword in (supervision_mode or "")


def required_docs(bonded_required: bool) -> Tuple[str, ...]:
    """必需单据：报关单、放行通知单、电子委托协议、发票、装箱单；保税核注清单按监管方式"""
    docs = [DOC_DECLARATION, DOC_RELEASE, DOC_ENTRUST, DOC_INVOICE, DOC_PACKING]
    if bonded_required:
        docs.append(DOC_BONDED)
    return tuple(docs)


def dedupe_by_no(items: Iterable) -> List:
    """按报关单号去重，保留最早出现的一条（8.11）"""
    seen, result = set(), []
    for item in items:
        if item.no in seen:
            continue
        seen.add(item.no)
        result.append(item)
    return result


@dataclass
class BillPlan:
    """单张报关单在本次运行中的处理计划"""

    item: Any
    mode: str                       # MODE_NEW / MODE_NON_NEW
    needs_download: bool
    needs_upload: bool
    needs_bind: bool
    update_only: bool               # 仅更新结果表（如 BIP 已审批通过）
    bip_exists: str                 # BIP_EXISTS / BIP_MISSING
    existing_docs: Dict[str, Path]
    missing_docs: Tuple[str, ...]
    reason: str
    result_row: Optional[dict] = None

    @property
    def skip_new(self) -> bool:
        return self.mode == MODE_NON_NEW


def _cell_text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    return str(value).strip()


def _cell_date(value) -> Optional[date]:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = _cell_text(value)
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%Y%m%d", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def _to_decimal(value) -> Optional[Decimal]:
    if value is None or value == "":
        return None
    if isinstance(value, Decimal):
        return value
    try:
        return Decimal(str(value).replace(",", "").strip())
    except (InvalidOperation, ValueError):
        return None


def _bind_success(bind_status: str) -> bool:
    return _cell_text(bind_status).startswith("成功")


def docs_from_result(row: Optional[dict], bonded_required: bool) -> Tuple[Dict[str, Path], Tuple[str, ...]]:
    """按结果表路径列判断已下载/缺失单据（保税核注清单按监管方式决定是否必需）"""
    existing: Dict[str, Path] = {}
    missing: List[str] = []
    if not row:
        return existing, tuple(missing)
    for doc_type, column in PATH_COLUMNS.items():
        if doc_type == DOC_BONDED and not bonded_required:
            continue
        path_text = _cell_text(row.get(column))
        if not path_text:
            missing.append(doc_type)
            continue
        path = Path(path_text)
        if path.is_file() and path.stat().st_size > 0:
            existing[doc_type] = path
        else:
            missing.append(doc_type)
    return existing, tuple(missing)


def declaration_from_result(row: dict) -> Optional[Declaration]:
    """用结果表已有数据组装 Declaration，供无需重新下载/解析的单据继续走 BIP 绑定"""
    bill_no = _cell_text(row.get("报关单号"))
    if not bill_no:
        return None
    bonded_no = _cell_text(row.get("保税核注清单编号"))
    declaration = Declaration(
        no=bill_no,
        contract_no=_cell_text(row.get("合同号")),
        export_date=_cell_date(row.get("出口日期")),
        domestic_consignor=_cell_text(row.get("销售组织")),
        overseas_consignor=_cell_text(row.get("报关客户")),
        supervision_mode=_cell_text(row.get("监管方式")) or _cell_text(row.get("贸易种类")),
        trade_mode_code=_cell_text(row.get("成交方式")),
        freight_flag=_cell_text(row.get("运输费")),
        insurance_flag=_cell_text(row.get("保险费")),
        record_no=_cell_text(row.get("手册号")),
        bonded_nos=[bonded_no] if bonded_no else [],
        source_file="运行结果表",
        export_date_from_list=True,
    )
    declaration.lines.append(DeclarationLine(
        item_no="1",
        qty=_to_decimal(row.get("报关数量")),
        amount=_to_decimal(row.get("总价")),
        price=_to_decimal(row.get("报关单价")),
        currency=_cell_text(row.get("报关币种")),
    ))
    return declaration


def build_plans(list_items: Iterable, attachment_data, status_data,
                result_rows: Dict[str, dict], bonded_keyword: str = "进料",
                rerun_enabled: bool = True) -> Tuple[List[BillPlan], Dict[str, int]]:
    """生成待处理计划（结构调整说明第 4 点）

    判定规则：
    - 新增：仅存在于单一窗口列表，BIP 销售报关单无记录且结果表未标记“已存在”；
    - 非新增：BIP 已存在（有/无附件）或结果表已标记“已存在”，且 SQL 单据状态为“自由”；
    - 审批通过：仅更新历史结果表，不进入本次处理；
    - 其他状态：本次跳过，保留结果表记录。
    """
    items = [item for item in list_items if item.is_export_closed()]
    no_attachment = attachment_data.bills_without_attachment() if attachment_data else set()
    status_available = bool(status_data and status_data.rows)

    stats = {
        "本次查询数": len(items),
        "BIP无附件单号数": len(no_attachment),
        "新增单据数": 0,
        "非新增单据数": 0,
        "审批通过更新数": 0,
        "已成功跳过数": 0,
        "需人工跳过数": 0,
        "其他状态跳过数": 0,
        "无待执行跳过数": 0,
        "最终待处理数": 0,
    }

    plans: List[BillPlan] = []
    for item in items:
        bill_no = item.no
        row = result_rows.get(bill_no)
        row_status = _cell_text(row.get(COL_STATUS)) if row else ""
        status = status_data.status(bill_no) if status_data else ""

        # 审批通过优先：即使历史结果是需人工/成功，也按 BIP 实际状态更新结果表
        if status == STATUS_APPROVED:
            if row:
                stats["审批通过更新数"] += 1
                plans.append(BillPlan(
                    item=item, mode=MODE_NON_NEW, needs_download=False, needs_upload=False,
                    needs_bind=False, update_only=True, bip_exists=BIP_EXISTS,
                    existing_docs={}, missing_docs=(),
                    reason="BIP单据已审批通过，跳过补跑", result_row=row,
                ))
            else:
                stats["其他状态跳过数"] += 1
                logger.info(f"[{bill_no}] BIP已审批通过且无历史结果表记录，跳过")
            continue

        if row_status in (SUCCESS, SUCCESS_MANUAL):
            stats["已成功跳过数"] += 1
            continue
        if row_status == MANUAL:
            stats["需人工跳过数"] += 1
            continue

        in_bip_view = bool(attachment_data and attachment_data.has_bill(bill_no))
        recorded_exists = bool(row) and _cell_text(row.get(COL_BIP_EXISTS)) == BIP_EXISTS
        supervision = item.supervision_mode or _cell_text((row or {}).get("监管方式"))
        bonded_required = need_bonded(supervision, bonded_keyword)

        # BIP 数据可用时以实际是否存在为准（结果表“已存在”可能历史写入有误）：
        # 已存在的按非新增不重复新增；查不到（即使结果表记“已存在”）按新增处理
        if attachment_data is not None or status_available:
            exists_in_bip = in_bip_view or bool(status)
        else:
            exists_in_bip = recorded_exists
        is_new = not exists_in_bip
        if is_new:
            existing, missing = docs_from_result(row, bonded_required) if row else ({}, ())
            if row is None:
                missing = required_docs(bonded_required)
            stats["新增单据数"] += 1
            plans.append(BillPlan(
                item=item, mode=MODE_NEW,
                needs_download=bool(missing), needs_upload=True, needs_bind=True,
                update_only=False, bip_exists=BIP_MISSING,
                existing_docs=existing, missing_docs=tuple(missing),
                reason="新增单据", result_row=row,
            ))
            continue

        # BIP 已存在：非新增，只有“自由”才纳入本次处理范围
        if not status_available:
            stats["其他状态跳过数"] += 1
            logger.warning(f"[{bill_no}] BIP单据状态不可用，本次不处理非新增单据")
            continue
        if status != STATUS_FREE:
            stats["其他状态跳过数"] += 1
            logger.info(f"[{bill_no}] BIP单据状态={status or '未知'}，本次不处理")
            continue

        if row:
            existing, missing = docs_from_result(row, bonded_required)
            upload_status = _cell_text(row.get(COL_ATTACH_UPLOAD_STATUS))
            bind_ok = _bind_success(_cell_text(row.get(COL_BIND_STATUS)))
            needs_download = bool(missing)
            needs_upload = needs_download or upload_status != UPLOAD_DONE
            needs_bind = needs_download or needs_upload or not bind_ok or row_status != SUCCESS
            if not (needs_download or needs_upload or needs_bind):
                stats["无待执行跳过数"] += 1
                continue
            if needs_download:
                reason = "非新增-补齐缺失单据"
            elif needs_upload:
                reason = "非新增-补传附件"
            else:
                reason = "非新增-补绑定"
            stats["非新增单据数"] += 1
            plans.append(BillPlan(
                item=item, mode=MODE_NON_NEW,
                needs_download=needs_download, needs_upload=needs_upload,
                needs_bind=needs_bind, update_only=False, bip_exists=BIP_EXISTS,
                existing_docs=existing, missing_docs=missing,
                reason=reason, result_row=row,
            ))
        else:
            stats["非新增单据数"] += 1
            plans.append(BillPlan(
                item=item, mode=MODE_NON_NEW,
                needs_download=True, needs_upload=True, needs_bind=True,
                update_only=False, bip_exists=BIP_EXISTS,
                existing_docs={}, missing_docs=required_docs(bonded_required),
                reason="非新增-首次纳入（BIP已存在）", result_row=None,
            ))

    stats["最终待处理数"] = len(plans)
    logger.info("待处理计划: " + "，".join(f"{name}={value}" for name, value in stats.items()))
    return plans, stats


def result_row_from_list_item(item) -> dict:
    """列表导出可直接提供的初始结果字段（详情解析后再补其余列）"""
    return {
        "销售组织": item.domestic_consignor,
        "贸易种类": item.supervision_mode,
        "合同号": item.contract_no,
        "出口日期": item.export_date.strftime("%Y-%m-%d") if item.export_date else "",
        "监管方式": item.supervision_mode,
    }


def result_row_from_declaration(declaration) -> dict:
    """详情解析后可写入的 BIP/报关单字段（第 1～18 列，报关汇率待 BIP 阶段补）"""
    unit_price = declaration.unit_price()
    return {
        "销售组织": declaration.domestic_consignor,
        "贸易种类": declaration.supervision_mode or declaration.supervision_code,
        "报关客户": declaration.overseas_consignor,
        "报关币种": declaration.currency,
        "合同号": declaration.contract_no,
        "报关数量": float(declaration.total_qty),
        "报关单价": float(unit_price) if unit_price is not None else "",
        "总价": float(declaration.total_amount),
        "运输费": declaration.freight_flag,
        "保险费": declaration.insurance_flag,
        "出口日期": declaration.export_date.strftime("%Y-%m-%d"),
        "手册号": declaration.record_no,
        "贸易方式": "出口",
        "监管方式": declaration.supervision_mode or declaration.supervision_code,
        "成交方式": declaration.trade_mode_code,
        "保税核注清单编号": declaration.bonded_no,
    }
