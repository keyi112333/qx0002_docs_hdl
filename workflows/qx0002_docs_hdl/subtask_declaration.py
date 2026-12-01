#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
子任务：导出报关单列表 → 拉取 BIP 附件数据 → 生成待处理清单 → 写入运行结果表

对应开发文档 8.4（分段查询与合并导出）与 8.5（待处理清单）。
比对口径按业务确认：本次列表导出 ∩ BIP 无附件记录（CZMC 为空）－ 已成功/需人工 ＋ 补跑清单。
"""
import time
from datetime import date, datetime
from pathlib import Path

from core.task_base import TaskBase
from data_processing.bip_attachments import fetch_attachment_export, load_attachment_export
from data_processing.bip_status import fetch_status_export, load_status_export
from data_processing.declaration_list import (
    ListDeclaration,
    ListFormatError,
    merge_exports,
    read_list_file,
)
from data_processing.result_table import (
    COL_ATTACH_UPLOAD_STATUS,
    COL_BIP_EXISTS,
    COL_BIND_STATUS,
    COL_STATUS,
    COL_UPDATE_WINDOW,
    open_result_table,
    year_of,
)
from data_processing.rules import (
    BIP_EXISTS,
    BIP_MISSING,
    FAIL_ENTRY,
    MANUAL,
    MODE_NEW,
    MODE_NON_NEW,
    PENDING,
    STATUS_FREE,
    SUCCESS,
    SUCCESS_MANUAL,
    TO_RERUN,
    UPLOAD_FAILED,
    BillPlan,
    build_plans,
    declaration_from_result,
    docs_from_result,
    need_bonded,
    resolve_windows,
    result_row_from_list_item,
)
from log.loggingConfig import logger
from web.single_window.declaration import DeclarationExport
from web.single_window.query import DeclarationQuery

# 查询结果为空/全选不到的提示：单一窗口偶发首次查询为空，需重新输入条件再查确认
EMPTY_RESULT_HINTS = ("结果列表为空", "全选未生效")
EMPTY_QUERY_ATTEMPTS = 3


def _cell(row: dict, column: str) -> str:
    """读取结果表单元格文本"""
    value = row.get(column)
    return "" if value is None else str(value).strip()


class DeclarationSubtask(TaskBase):
    """导出并生成待处理清单"""

    def __init__(self, context, company: dict, mode: str = "normal", bip_file=None,
                 status_file=None):
        company_name = str(company.get("公司名称") or "").strip()
        super().__init__(f"报关单列表与待处理清单-{company_name}", context)
        self.company = company
        self.company_name = company_name
        # 文件路径统一使用公司全称
        self.company_path_name = str(company.get("公司全称") or company_name).strip()
        self.mode = mode
        # 指定 BIP 附件数据文件时不再直连 Oracle（供测试/重跑比对使用）
        self.bip_file = Path(bip_file) if bip_file else None
        # 指定 BIP 单据状态文件时不再直连 Oracle
        self.status_file = Path(status_file) if status_file else None
        self.config = context.config
        self.output_dir = self.config.get_path("output")
        self.log_dir = self.config.get_path("log")
        self.temp_dir = self.config.get_path("temp")
        self.config_dir = self.config.get_path("config")
        self.result_tables = {}
        # 报关单号 -> 命中的“最近操作时间”分段，逐单查询时重设时间条件
        self.bill_windows = {}

    def execute(self) -> bool:
        goods_page = self.context.get("single_window_page")
        if goods_page is None:
            raise RuntimeError("未找到单一窗口货物申报页面，请先执行登录子任务")

        list_file = self._export_list(goods_page)
        list_items = []
        if list_file is None:
            logger.warning(f"{self.company_name} 最近查询窗口内没有报关单")
        else:
            try:
                list_items = read_list_file(list_file)
            except ListFormatError as e:
                logger.warning(f"{self.company_name} 报关单列表导出为空，按无数据继续: {e}")

        result_rows = self._load_result_rows()
        if list_items:
            bip_file = self._fetch_bip_attachments()
            bip_data = load_attachment_export(bip_file)
            status_data = self._fetch_bip_status()
            plans, stats = build_plans(
                list_items, bip_data, status_data, result_rows,
                bonded_keyword=str(self.config.get("业务参数.保税核注清单触发词", "进料") or "进料"),
            )
        else:
            # 单一窗口无数据时不再查 BIP 数据库，只按结果表补跑 BIP 录入失败的单
            bip_file, bip_data, status_data = None, None, None
            plans, stats = [], {"本次查询数": 0, "最终待处理数": 0}

        todo = []
        for plan in plans:
            item = plan.item
            item.update_window = self.bill_windows.get(item.no)
            item.plan = plan
            if plan.update_only:
                self._mark_approved(plan)
                continue
            if not (plan.needs_download or plan.needs_upload or plan.needs_bind):
                continue
            todo.append(item)
            table = self._result_table(item.export_date)
            action = table.upsert(item.no, {
                **result_row_from_list_item(item),
                COL_UPDATE_WINDOW: item.window_text(),
                COL_BIP_EXISTS: plan.bip_exists,
                "运行状态": PENDING,
                "异常原因": "",
                "开始时间": None,
                "结束时间": None,
            })
            logger.info(
                f"待处理写入结果表: {item.no}（{action}，{plan.reason}，"
                f"最近操作时间段={item.window_text() or '未知'}）"
            )
        if not todo and not list_items:
            # 单一窗口查询为 0 时，结果表里 BIP 失败（录入/附件/绑定）的单仍要补跑；
            # 补跑前先查 BIP 实际是否存在、是否自由，存在的不重复新增、非自由的不重复处理
            if any(self._retry_reasons(row) for row in result_rows.values()):
                bip_file, bip_data, status_data = self._fetch_retry_bip_data()
            todo = self._bip_retry_items(result_rows, bip_data, status_data)
            stats["最终待处理数"] = len(todo)
        for table in self.result_tables.values():
            table.save()

        self.context.set("todo", todo)
        self.context.set("bill_plans", {
            plan.item.no: plan for plan in plans
        } | {
            item.no: item.plan for item in todo if getattr(item, "plan", None) is not None
        })
        self.context.set("result_tables", self.result_tables)
        self.context.set("candidate_stats", stats)
        self.context.set("bill_windows", self.bill_windows)
        self.context.set("declaration_list_file", list_file)
        self.context.set("bip_attachment_file", bip_file)
        self.context.set("bip_attachment_data", bip_data)
        self.context.set("bip_status_file", getattr(status_data, "source_file", ""))
        logger.info(f"{self.company_name} 待处理清单生成完成: {len(todo)} 条")
        return bool(todo)

    # ------------------------------------------------------------------ 列表导出
    def _export_list(self, goods_page):
        """按 7 天一段逐段查询并导出，合并为 03_Output/{公司}/报关单列表 下的文件"""
        retries = max(int(self.config.get("业务参数.单据下载重试次数", 2)), 1)
        page_timeout = int(self.config.get("系统配置.页面超时(秒)", 30)) * 1000
        download_timeout = int(self.config.get("系统配置.下载超时(秒)", 60)) * 1000
        # “查询→全选→列表导出”各步骤之间、以及分段之间的停顿，避免页面未刷新完连续操作卡住
        step_interval = int(self.config.get("业务参数.分段查询间隔(毫秒)", 3000) or 3000)

        exporter = DeclarationExport(
            goods_page, page_timeout=page_timeout, download_timeout=download_timeout,
            step_interval=step_interval,
        )
        query = DeclarationQuery(goods_page)
        windows = resolve_windows(self.config, self.company)
        start, end = windows[-1][0], windows[0][1]
        logger.info(f"{self.company_name} 报关单列表查询窗口: {start}~{end}，{len(windows)} 段，"
                    f"操作间隔 {step_interval / 1000:.0f} 秒")
        self.context.set("single_window_exporter", exporter)

        segment_dir = Path(self.temp_dir) / self.company_path_name / "报关单列表"
        segment_dir.mkdir(parents=True, exist_ok=True)

        exported, missing = [], []
        for start, end in windows:
            target = segment_dir / (
                f"{self.company_path_name}-报关单列表-{start:%Y%m%d}_{end:%Y%m%d}-"
                f"{time.strftime('%Y%m%d %H%M%S')}.xlsx"
            )
            try:
                path = self._export_segment(query, exporter, start, end, target, retries)
            except Exception as e:
                logger.error(f"分段导出失败 {start}~{end}: {e}")
                missing.append(f"{start:%Y%m%d}_{end:%Y%m%d}")
                continue
            if path:
                exported.append(path)
                self._record_windows(path, start, end)

        if missing:
            logger.warning(f"以下分段导出失败，结果可能缺失: {', '.join(missing)}")
        self.context.set("missing_segments", missing)
        if not exported:
            return None

        stamp = time.strftime("%Y%m%d %H%M%S")
        merged_path = (
            Path(self.output_dir) / self.company_path_name / "报关单列表"
            / f"{self.company_path_name}-报关单列表-合并-{stamp}.xlsx"
        )
        try:
            return merge_exports(exported, merged_path)
        except ListFormatError as e:
            logger.error(f"报关单列表合并失败: {e}")
            return exported[0]

    @staticmethod
    def _export_segment(query, exporter, start, end, target, retries):
        """单段查询+导出，失败按配置次数重试；无数据返回 None

        单一窗口偶发首次查询返回空（实际有数据），因此查询为空时要重新输入
        条件再查，连续 EMPTY_QUERY_ATTEMPTS 次都为空才确认该段无报关单。
        """
        last_error = None
        failures = 0
        empty_times = 0
        while failures < retries:
            try:
                query.search(start, end)
                # 等待结果列表刷新稳定后再全选，避免把上一段的结果导出
                exporter.wait_result_settled()
                return exporter.export_list(target)
            except RuntimeError as e:
                if any(hint in str(e) for hint in EMPTY_RESULT_HINTS):
                    empty_times += 1
                    if empty_times >= EMPTY_QUERY_ATTEMPTS:
                        logger.info(
                            f"{start}~{end} 连续 {empty_times} 次查询均为空，确认该段无报关单"
                        )
                        return None
                    logger.info(
                        f"{start}~{end} 第 {empty_times} 次查询为空，重新输入条件再次查询确认"
                    )
                    exporter.page.wait_for_timeout(1500)
                    continue
                failures += 1
                last_error = e
                logger.warning(f"分段导出第 {failures} 次失败: {e}")
            except Exception as e:
                failures += 1
                last_error = e
                logger.warning(f"分段导出第 {failures} 次异常: {e}")
        raise last_error or RuntimeError("分段导出失败")

    def _record_windows(self, segment_file, start, end) -> None:
        """记录该段导出的报关单号 -> 最近操作时间段，供逐单查询时重设时间条件"""
        try:
            for item in read_list_file(segment_file):
                self.bill_windows[item.no] = (start, end)
        except Exception as e:
            logger.warning(f"记录分段报关单时间窗失败（不影响导出）: {segment_file} - {e}")

    # ------------------------------------------------------------------ BIP 附件数据
    def _fetch_bip_attachments(self) -> Path:
        if self.bip_file is not None:
            if not self.bip_file.exists():
                raise FileNotFoundError(f"指定的 BIP 已上传附件文件不存在: {self.bip_file}")
            logger.info(f"按指定文件读取 BIP 已上传附件数据（不查询数据库）: {self.bip_file}")
            return self.bip_file

        stamp = time.strftime("%Y%m%d %H%M%S")
        save_path = (
            Path(self.output_dir) / self.company_path_name / "BIP已上传附件表"
            / f"{self.company_path_name}-BIP已上传附件表-{stamp}.xlsx"
        )
        return fetch_attachment_export(self.config, save_path)

    # ------------------------------------------------------------------ BIP 单据状态
    def _fetch_bip_status(self):
        """查询 BIP 单据状态（RPA_bgdzt）；失败时返回 None，由清单分流按保守策略处理"""
        if self.status_file is not None:
            if not self.status_file.exists():
                raise FileNotFoundError(f"指定的 BIP 单据状态文件不存在: {self.status_file}")
            logger.info(f"按指定文件读取 BIP 单据状态（不查询数据库）: {self.status_file}")
            return load_status_export(self.status_file)

        stamp = time.strftime("%Y%m%d %H%M%S")
        save_path = (
            Path(self.output_dir) / self.company_path_name / "BIP报关单状态表"
            / f"{self.company_path_name}-BIP报关单状态表-{stamp}.xlsx"
        )
        try:
            path = fetch_status_export(self.config, save_path)
            return load_status_export(path)
        except Exception as e:
            logger.error(f"BIP单据状态查询失败，清单分流将按 BIP 已存在处理: {e}")
            return None

    # ------------------------------------------------------------------ 结果表
    def _load_result_rows(self) -> dict:
        """读取今年与去年结果表的整行数据（覆盖两个年度，按单号匹配）"""
        current = date.today().year
        rows = {}
        # 先读去年再读今年，同号时以今年为准
        for year in (current - 1, current):
            table = self._result_table(year)
            for row in table.rows():
                bill_no = str(row.get("报关单号") or "").strip()
                if bill_no:
                    rows[bill_no] = row
        logger.info(f"{self.company_name} 结果表已有单号 {len(rows)} 个")
        return rows

    def _mark_approved(self, plan) -> None:
        """BIP 已审批通过：只更新历史结果表，不重复处理"""
        export_date = plan.item.export_date
        if plan.result_row:
            export_date = plan.result_row.get("出口日期") or export_date
        try:
            table = self._result_table(export_date)
            table.upsert(plan.item.no, {
                COL_BIP_EXISTS: BIP_EXISTS,
                "运行状态": SUCCESS,
                "异常原因": "BIP单据已审批通过，跳过补跑",
                "结束时间": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            })
            logger.info(f"[{plan.item.no}] BIP已审批通过，已更新结果表")
        except Exception as e:
            logger.error(f"[{plan.item.no}] 审批通过状态写表失败: {e}")

    @staticmethod
    def _retry_reasons(row: dict) -> list:
        """结果表行对应的 BIP 补跑原因（空列表表示无需补跑）

        - 录入失败：运行状态=失败-录入失败；
        - 附件上传失败：附件上传状态=附件上传失败；
        - 绑定失败/待补跑：运行状态=待补跑且有绑定状态，或绑定状态以“失败”开头。
        成功/成功-人工已处理/需人工等终态不重复处理。
        """
        row_status = _cell(row, COL_STATUS)
        if row_status in (SUCCESS, SUCCESS_MANUAL, MANUAL):
            return []
        reasons = []
        if row_status == FAIL_ENTRY:
            reasons.append("录入失败")
        if _cell(row, COL_ATTACH_UPLOAD_STATUS) == UPLOAD_FAILED:
            reasons.append("附件上传失败")
        bind_status = _cell(row, COL_BIND_STATUS)
        # 报关单传输中产生的待补跑没有绑定状态，不属于 BIP 补跑范围
        if (row_status == TO_RERUN and bool(bind_status)) or bind_status.startswith("失败"):
            reasons.append("绑定失败")
        return reasons

    def _bip_retry_items(self, result_rows: dict, bip_data=None, status_data=None) -> list:
        """单一窗口无待处理单据时，按结果表补跑 BIP 阶段失败的单

        补跑前先按 BIP 实际数据核对（bip_data/status_data）：
        - BIP 已存在 → 非新增（打开已有单据补传/补绑定），不重复新增；
        - BIP 不存在 → 新增录入；
        - BIP 存在但单据状态不是“自由” → 只更新结果表，不重复处理。
        BIP 数据不可用时回退结果表的“BIP报关单存在状态”。
        """
        keyword = str(self.config.get("业务参数.保税核注清单触发词", "进料") or "进料")
        retry = []
        for bill_no, row in result_rows.items():
            reasons = self._retry_reasons(row)
            if not reasons:
                continue
            declaration = declaration_from_result(row)
            if declaration is None:
                logger.warning(f"[{bill_no}] 结果表缺少可用的报关单数据，无法补跑 BIP")
                continue

            exists, status = self._bip_bill_state(bill_no, row, bip_data, status_data)
            if exists and status and status != STATUS_FREE:
                self._mark_bip_not_free(bill_no, declaration, status)
                continue

            supervision = str(row.get("监管方式") or row.get("贸易种类") or "")
            bonded_required = need_bonded(supervision, keyword)
            existing, missing = docs_from_result(row, bonded_required)
            need_attach = _cell(row, COL_ATTACH_UPLOAD_STATUS) == UPLOAD_FAILED
            item = ListDeclaration(
                unified_no="",
                no=bill_no,
                domestic_consignor=str(row.get("销售组织") or ""),
                export_date=declaration.export_date,
                supervision_mode=supervision,
                contract_no=str(row.get("合同号") or ""),
            )
            plan = BillPlan(
                item=item,
                mode=MODE_NON_NEW if exists else MODE_NEW,
                needs_download=False,
                needs_upload=(not exists) or need_attach,
                needs_bind=True,
                update_only=False,
                bip_exists=BIP_EXISTS if exists else BIP_MISSING,
                existing_docs=existing, missing_docs=missing,
                reason="补跑-" + "/".join(reasons), result_row=row,
            )
            item.plan = plan
            item.update_window = None
            retry.append(item)

            table = self._result_table(item.export_date)
            table.upsert(bill_no, {
                "运行状态": PENDING,
                "异常原因": "",
                "开始时间": None,
                "结束时间": None,
            })
            logger.info(
                f"[{bill_no}] 单一窗口无待处理单据，按结果表补跑 BIP（{plan.reason}，"
                f"BIP{'已存在' if exists else '不存在'}，已下载单据 {len(existing)} 个）"
            )

        if retry:
            logger.info(f"{self.company_name} BIP 补跑清单生成: {len(retry)} 条")
        return retry

    def _fetch_retry_bip_data(self):
        """补跑前查询 BIP：已上传附件（判断是否存在/已传类型）与单据状态"""
        bip_file = bip_data = status_data = None
        try:
            bip_file = self._fetch_bip_attachments()
            bip_data = load_attachment_export(bip_file)
        except Exception as e:
            logger.warning(f"{self.company_name} BIP已上传附件表查询失败，按结果表标记判断: {e}")
        status_data = self._fetch_bip_status()
        return bip_file, bip_data, status_data

    @staticmethod
    def _bip_bill_state(bill_no: str, row: dict, bip_data, status_data):
        """BIP 中该单是否存在及其单据状态

        返回 (是否存在, 单据状态)。状态附件表与状态表任一有记录即视为存在；
        两份数据都不可用时回退结果表“BIP报关单存在状态”。
        """
        status = ""
        if status_data is not None and status_data.has_bill(bill_no):
            status = status_data.status(bill_no)
            return True, status
        if bip_data is not None and bip_data.has_bill(bill_no):
            return True, status
        if status_data is not None or bip_data is not None:
            return False, ""
        return _cell(row, COL_BIP_EXISTS) == BIP_EXISTS, ""

    def _mark_bip_not_free(self, bill_no: str, declaration, status: str) -> None:
        """BIP 单据存在但不是“自由”：更新结果表，后续不再重复处理"""
        try:
            table = self._result_table(declaration.export_date)
            table.upsert(bill_no, {
                COL_BIP_EXISTS: BIP_EXISTS,
                "运行状态": SUCCESS,
                "异常原因": f"BIP单据状态={status}，非自由，不重复处理",
                "结束时间": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            })
            logger.info(f"[{bill_no}] BIP单据状态={status}，非自由，已更新结果表且不重复处理")
        except Exception as e:
            logger.error(f"[{bill_no}] BIP单据状态写表失败: {e}")

    def _result_table(self, export_date):
        year = year_of(export_date)
        if year not in self.result_tables:
            self.result_tables[year] = open_result_table(
                self.log_dir, self.company_path_name, year, self.config_dir
            )
        return self.result_tables[year]
