#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
BIP 销售报关单单据状态（结构调整说明第 4 点，视图 RPA_bgdzt）

用途：判断本次报关单是新增还是非新增，并识别“审批通过”的历史单据。
- 非新增：BIP 已存在且单据状态为“自由”的才进入本次补跑范围；
- 审批通过：不重复处理，只更新历史结果表；
- 其他状态：本次跳过。

SQL 由 BIP 顾问提供，程序按“查询配置.BIP报关单状态SQL”执行，结果落盘为
03_Output/{公司}/BIP报关单状态表/{公司}-BIP报关单状态表-YYYYMMDD HHMMSS.xlsx。
"""
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Set

from data_processing.bip_attachments import BipQueryError, query_oracle_export
from log.loggingConfig import logger

# 不使用视图名，直接查询视图定义中的 select，便于测试库尚未创建视图时也能执行
DEFAULT_STATUS_SQL = """
select bgh.vbillcode,
       bgh.contractno,
       bgb.outvbillcode,
       case when bgh.fstatusflag = 1 then '审批通过'
            when bgh.fstatusflag = -1 then '自由'
            else TO_CHAR(bgh.fstatusflag) end as djzt
from iot_iota_h bgh
left join iot_iota_b bgb
       on bgh.pk_iota_h = bgb.pk_iota_h and bgb.dr = 0
where bgh.dr = 0
"""

COL_BILL_ALIASES = ("VBILLCODE", "报关单号")
COL_CONTRACT_ALIASES = ("CONTRACTNO", "合同号")
COL_OUT_ALIASES = ("OUTVBILLCODE", "出库单号")
COL_STATUS_ALIASES = ("DJZT", "单据状态")


@dataclass
class BipStatusData:
    """BIP 销售报关单状态数据（按报关单号索引）"""

    rows: List[dict] = field(default_factory=list)
    by_bill: Dict[str, str] = field(default_factory=dict)
    contract_by_bill: Dict[str, str] = field(default_factory=dict)
    out_by_bill: Dict[str, str] = field(default_factory=dict)
    source_file: str = ""

    def status(self, bill_no: str) -> str:
        return self.by_bill.get(str(bill_no or "").strip(), "")

    def bills(self) -> Set[str]:
        return set(self.by_bill)

    def has_bill(self, bill_no: str) -> bool:
        return str(bill_no or "").strip() in self.by_bill

    def summary(self) -> str:
        approved = sum(1 for value in self.by_bill.values() if value == "审批通过")
        free = sum(1 for value in self.by_bill.values() if value == "自由")
        return (
            f"BIP单据状态: 记录{len(self.rows)}行，单号{len(self.by_bill)}个，"
            f"审批通过{approved}个，自由{free}个"
        )


def fetch_status_export(config, save_path) -> Path:
    """直连 Oracle 查询 BIP 单据状态并落盘为 Excel"""
    sql = str(config.get("查询配置.BIP报关单状态SQL", DEFAULT_STATUS_SQL) or DEFAULT_STATUS_SQL).strip()
    return query_oracle_export(config, sql, save_path, "BIP报关单状态")


def load_status_export(path) -> BipStatusData:
    """读取单据状态导出文件（用于离线验证与重跑）"""
    import openpyxl

    path = Path(path)
    if not path.exists():
        raise BipQueryError(f"BIP报关单状态文件不存在: {path}")

    workbook = openpyxl.load_workbook(path, data_only=True, read_only=True)
    try:
        sheet = workbook.worksheets[0]
        rows = list(sheet.iter_rows(values_only=True))
    finally:
        workbook.close()
    if not rows:
        raise BipQueryError(f"BIP报关单状态文件为空: {path}")

    headers = [str(value or "").strip().upper() for value in rows[0]]

    def column(aliases):
        for alias in aliases:
            if alias.upper() in headers:
                return headers.index(alias.upper())
        return None

    col_bill = column(COL_BILL_ALIASES)
    col_contract = column(COL_CONTRACT_ALIASES)
    col_out = column(COL_OUT_ALIASES)
    col_status = column(COL_STATUS_ALIASES)
    if col_bill is None or col_status is None:
        raise BipQueryError(f"BIP报关单状态文件缺少报关单号或单据状态列: {path}")

    data = BipStatusData(source_file=str(path))
    for row in rows[1:]:
        values = list(row)
        bill_no = _cell(values, col_bill)
        if not bill_no:
            continue
        record = {
            "bill_no": bill_no,
            "contract_no": _cell(values, col_contract),
            "out_no": _cell(values, col_out),
            "status": _cell(values, col_status),
        }
        data.rows.append(record)
        data.by_bill[bill_no] = record["status"]
        if record["contract_no"]:
            data.contract_by_bill[bill_no] = record["contract_no"]
        if record["out_no"]:
            data.out_by_bill[bill_no] = record["out_no"]
    logger.info(data.summary())
    return data


def _cell(values: List, index: Optional[int]) -> str:
    if index is None or index >= len(values):
        return ""
    value = values[index]
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    return str(value).strip()
