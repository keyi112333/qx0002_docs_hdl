#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
子任务：BIP 销售报关单新增/非新增 → 附件上传 → 报关信息绑定 → 提交
（结构调整说明第 2～5 点）

- 新增单据：新增 → 填表头 → 保存 → 上传附件 → 报关信息绑定 → 绑定成功后提交；
- 非新增单据：按单号+单据状态“自由”搜索已有单据 → 只补传缺少的附件 → 绑定 → 提交；
- 附件未上传完成时不提交，保持单据为“自由”，便于下次补传；
- 每一步执行完立即回写结果表：BIP报关单存在状态、附件上传状态、绑定状态、运行状态，
  便于流程中断后补跑时准确判断需要执行哪个节点；
- 报关信息绑定不成功不提交。
"""
import re
from datetime import datetime
from pathlib import Path

from core.task_base import TaskBase
from data_processing.result_table import (
    COL_ATTACH_UPLOAD_STATUS,
    COL_BIP_EXISTS,
    COL_BIND_STATUS,
    open_result_table,
    year_of,
)
from data_processing.rules import (
    BIP_EXISTS,
    BIP_MISSING,
    DOWNLOADED,
    FAIL_ENTRY,
    MANUAL,
    SUCCESS,
    TO_RERUN,
    UPLOAD_DONE,
    UPLOAD_FAILED,
    result_row_from_declaration,
)
from log.loggingConfig import logger
from web.bip.binding import bind_by_contract
from web.bip.declaration import (
    DeclarationInputError,
    back_to_list,
    click_new,
    click_save,
    click_submit,
    fill_declaration,
    fill_exchange_rate,
    open_existing_declaration,
    upload_attachments,
)
from web.bip.login import BipLogin
from web.bip.rates import (
    export_rate_file,
    load_currency_map,
    load_rates,
    rate_for,
)

MULTI_CONTRACT_PATTERN = re.compile(r"[;；、,，\n]")


class BipSubtask(TaskBase):
    """BIP 录入、附件上传、绑定与提交"""

    def __init__(self, context, company: dict, mode: str = "normal"):
        company_name = str(company.get("公司名称") or "").strip()
        super().__init__(f"BIP录入与绑定-{company_name}", context)
        self.company = company
        self.company_name = company_name
        self.company_path_name = str(company.get("公司全称") or company_name).strip()
        self.mode = mode
        self.config = context.config
        self.output_dir = Path(self.config.get_path("output"))
        self.log_dir = Path(self.config.get_path("log"))
        self.config_dir = self.config.get_path("config")
        self.rate_dir = self.output_dir / self.company_path_name / "BIP外币汇率"
        # 报关汇率取“源币种→目的币种”的中间价，默认人民币
        self.rate_target = str(
            self.config.get("系统配置.报关汇率目的币种", "人民币") or "人民币").strip()
        self.tables = context.get("result_tables") or {}
        self.attachment_data = context.get("bip_attachment_data")
        self.plans = context.get("bill_plans") or {}
        self.currency_map: dict = {}

    def execute(self) -> bool:
        records = [
            record for record in (self.context.get("download_records") or [])
            if record.get("status") == DOWNLOADED and record.get("decl") is not None
        ]
        if not records:
            logger.info(f"{self.company_name} 没有可录入 BIP 的报关单")
            return True

        credential_name = str(self.config.get("系统配置.BIP凭据目标名") or "").strip()
        if not credential_name:
            logger.error(f"{self.company_name} 未配置 BIP 凭据目标名，跳过 BIP 阶段")
            return False

        logger.info(f"{self.company_name} 开始 BIP 处理: {len(records)} 张")
        bip = BipLogin(self.config, credential_name=credential_name)
        try:
            bip.open()
            self.currency_map = load_currency_map(self.config)
            need_rates = any(not (self._plan_of(record) and self._plan_of(record).skip_new)
                             for record in records)
            rates = self._rates(bip) if need_rates else {}
            page = bip.search_menu("销售报关单")
            for record in records:
                self._process_one(page, record, rates)
                for table in self.tables.values():
                    table.save()
        finally:
            try:
                bip.close()
            except Exception:
                pass
        ok = sum(1 for record in records if record.get("bip_status") == SUCCESS)
        logger.info(f"{self.company_name} BIP 阶段完成: 成功 {ok}/{len(records)} 条")
        return True

    def _plan_of(self, record):
        item = record["item"]
        return self.plans.get(item.no) or getattr(item, "plan", None)

    # ------------------------------------------------------------------ 汇率
    def _rates(self, bip) -> dict:
        """整个流程只导出一次汇率表，后续公司复用内存中的汇率。"""
        cached = self.context.get("bip_rates")
        if cached:
            logger.info("复用已加载的 BIP 汇率: %d 组", len(cached))
            return cached
        try:
            rate_file = export_rate_file(bip, self.rate_dir)
            rates = load_rates(rate_file)
        except Exception as exc:
            logger.error("BIP 汇率导出/解析失败，本次不填汇率: %s", exc)
            return {}
        self.context.set("bip_rates", rates)
        return rates

    # ------------------------------------------------------------------ 单张处理
    def _process_one(self, page, record: dict, rates: dict) -> None:
        declaration = record["decl"]
        bill_no = declaration.no
        plan = self._plan_of(record)
        skip_new = bool(plan and plan.skip_new)
        contract_no = str(declaration.contract_no or "").strip()
        record["bip_status"] = ""

        logger.info(
            f"[{bill_no}] BIP {'非新增' if skip_new else '新增'}处理: "
            f"合同号={contract_no or '无'} 数量={declaration.total_qty} "
            f"总价={declaration.total_amount} 已有单据={len(record['docs'])}"
        )
        back_needed = True
        # 单据是否已经存在于 BIP：非新增本来就在；新增要等保存成功才算存在。
        # 录入失败时按该值回写，避免“录入失败却记 BIP 已存在”导致下次不补跑。
        bip_exists = BIP_EXISTS if skip_new else BIP_MISSING
        try:
            if skip_new:
                open_existing_declaration(page, bill_no, status="自由")
                self._update(record, {COL_BIP_EXISTS: BIP_EXISTS})
            else:
                rate = self._rate_of(record, rates)
                if rate is None:
                    # 汇率表导出失败或该币种月份无汇率：本单不录入，记录待补跑
                    reason = self._missing_rate_reason(record)
                    logger.error(f"[{bill_no}] {reason}")
                    record["bip_status"] = TO_RERUN
                    self._finish(record, TO_RERUN, "失败，未找到报关汇率", reason,
                                 bip_exists=BIP_MISSING)
                    back_needed = False
                    return
                self._create_declaration(page, record, rate)
                bip_exists = BIP_EXISTS
                self._update(record, {COL_BIP_EXISTS: BIP_EXISTS})

            upload_status = self._upload_status(page, record, skip_new)
            self._update(record, {COL_ATTACH_UPLOAD_STATUS: upload_status})

            self._bind_and_submit(page, record, contract_no, upload_status)
        except DeclarationInputError as exc:
            # 录入某个值失败（“请检查全文检索配置”提示/参照下拉无可选项）：已取消新增，
            # 记失败-录入失败（含触发字段与值），下次运行补跑
            logger.error(f"[{bill_no}] {exc}")
            record["bip_status"] = FAIL_ENTRY
            # 新增已取消，BIP 里没有该单，标记“不存在”保证下次运行重新录入
            self._finish(record, FAIL_ENTRY, "失败，录入失败", str(exc), bip_exists=BIP_MISSING)
            # 取消成功时页面已回到列表，无需再点【返回】
            back_needed = not exc.canceled
        except Exception as exc:
            logger.exception(f"[{bill_no}] BIP 处理失败")
            record["bip_status"] = FAIL_ENTRY
            self._finish(record, FAIL_ENTRY, "失败，录入失败", f"BIP 处理失败: {exc}",
                         bip_exists=bip_exists)
        finally:
            if back_needed:
                self._back_to_list(page)

    def _create_declaration(self, page, record: dict, rate) -> None:
        """新增单据：填表头并保存（调用前已确认汇率存在）"""
        declaration = record["decl"]
        data = result_row_from_declaration(declaration)
        data["报关单号"] = declaration.no
        data["报关汇率"] = rate
        record["bip_rate"] = rate
        click_new(page)
        fill_declaration(page, data)
        fill_exchange_rate(page, rate)
        if not click_save(page):
            raise RuntimeError("销售报关单保存失败")
        logger.info(f"[{declaration.no}] BIP 销售报关单已新增并保存")

    def _rate_of(self, record: dict, rates: dict):
        """取该单的报关汇率；汇率表未导出或币种月份无匹配时返回 None"""
        declaration = record["decl"]
        if not rates or declaration.export_date is None:
            return None
        return rate_for(rates, declaration.currency, declaration.export_date,
                        self.currency_map, target=self.rate_target)

    @staticmethod
    def _missing_rate_reason(record: dict) -> str:
        declaration = record["decl"]
        export_date = declaration.export_date
        month = f"{export_date:%Y-%m}" if export_date else "出口日期为空"
        return (f"未找到报关汇率（报关币种={declaration.currency or '空'}，"
                f"月份={month}），本单不录入")

    def _upload_status(self, page, record: dict, skip_new: bool) -> str:
        """根据计划决定是否需要执行附件上传节点"""
        plan = self._plan_of(record)
        if skip_new and plan is not None and not plan.needs_upload:
            existing = ""
            if plan.result_row:
                existing = str(plan.result_row.get(COL_ATTACH_UPLOAD_STATUS) or "").strip()
            return existing or UPLOAD_DONE
        return self._upload(page, record, skip_new)

    def _upload(self, page, record: dict, skip_new: bool) -> str:
        """上传附件；非新增只补传 SQL 中尚未上传的单据类型"""
        bill_no = record["decl"].no
        files = self._files_to_upload(record, skip_new)
        if not files:
            if skip_new:
                logger.info(f"[{bill_no}] 没有需要补传的附件，视为已完成上传")
                return UPLOAD_DONE
            logger.warning(f"[{bill_no}] 没有可上传的本地附件")
            return UPLOAD_FAILED
        uploaded = upload_attachments(page, files)
        if uploaded == len(files):
            logger.info(f"[{bill_no}] 附件上传完成 {uploaded}/{len(files)}")
            return UPLOAD_DONE
        logger.warning(f"[{bill_no}] 附件上传不完整 {uploaded}/{len(files)}")
        return UPLOAD_FAILED

    def _files_to_upload(self, record: dict, skip_new: bool) -> list:
        bill_no = record["decl"].no
        already = set()
        if skip_new and self.attachment_data is not None:
            already = self.attachment_data.uploaded_doc_types(bill_no)
        files = []
        for doc_type, path in record["docs"].items():
            if skip_new and doc_type in already:
                continue
            candidate = Path(path)
            if candidate.is_file() and candidate.stat().st_size > 0:
                files.append(candidate)
        if already:
            logger.info(f"[{bill_no}] BIP 已有附件类型: {','.join(sorted(already))}")
        return files

    def _bind_and_submit(self, page, record: dict, contract_no: str,
                         upload_status: str) -> None:
        declaration = record["decl"]
        if not contract_no:
            self._finish(record, MANUAL, "失败，无合同号", "报关单无合同号，未执行绑定")
            return
        if MULTI_CONTRACT_PATTERN.search(contract_no):
            self._finish(record, MANUAL, "失败，多个合同号", f"合同号含多个值: {contract_no}")
            return

        matched = bind_by_contract(
            page, contract_no, declaration.total_qty, declaration.total_amount, submit=True,
        )
        if not matched:
            self._finish(record, TO_RERUN, "失败，未找到可绑定明细",
                         "未匹配到可绑定明细，已取消，不提交")
            return

        # 附件未传完就提交会导致单据离开“自由”状态、无法再补传，因此先补齐附件再提交
        if upload_status == UPLOAD_FAILED:
            self._finish(record, TO_RERUN, f"成功，已绑定{matched}行",
                         "附件上传失败，未提交，待补传")
            return

        submitted = click_submit(page)
        if not submitted:
            self._finish(record, TO_RERUN, f"成功，已绑定{matched}行",
                         "绑定成功但提交失败，待补跑")
            return
        self._finish(record, SUCCESS, f"成功，已绑定{matched}行", "")

    # ------------------------------------------------------------------ 回写
    def _update(self, record: dict, values: dict) -> None:
        """按节点即时回写，保留未涉及的列"""
        declaration = record["decl"]
        try:
            table = self._table(declaration.export_date or record["item"].export_date)
            table.upsert(declaration.no, values)
            table.save()
        except Exception as exc:
            logger.error(f"[{declaration.no}] BIP 节点结果写表失败: {exc}")

    def _finish(self, record: dict, status: str, bind_status: str, reason: str,
                bip_exists: str = BIP_EXISTS) -> None:
        record["bip_status"] = status
        record["bind_status"] = bind_status
        record["bip_reason"] = reason
        declaration = record["decl"]
        values = {
            COL_BIP_EXISTS: bip_exists,
            COL_BIND_STATUS: bind_status,
            "运行状态": status,
            "异常原因": reason,
            "结束时间": self._now(),
        }
        if record.get("bip_rate") is not None:
            values["报关汇率"] = str(record["bip_rate"])
        self._update(record, values)

    @staticmethod
    def _now() -> str:
        return datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    def _table(self, export_date):
        year = year_of(export_date)
        if year not in self.tables:
            self.tables[year] = open_result_table(
                self.log_dir, self.company_path_name, year, self.config_dir
            )
        return self.tables[year]

    @staticmethod
    def _back_to_list(page) -> None:
        """点【返回】回到销售报关单列表，准备下一张"""
        try:
            back_to_list(page)
        except Exception as exc:
            logger.warning("返回销售报关单列表失败: %s", exc)
