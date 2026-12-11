"""报告文件存储、元数据 ORM 与生命周期管理。"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import time
import uuid
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    and_,
    func,
    or_,
    select,
    update,
)
from sqlalchemy.orm import Mapped, Session, mapped_column, relationship

from app.core.config import Settings, get_settings
from app.core.exceptions import BusinessException
from app.core.timezone import from_store, now_store
from app.geo_monitoring.models import JSON_VALUE, MonitorRun
from app.geo_monitoring.reports.renderer import (
    PeriodicReportNoData,
    build_periodic_report_context,
    build_report_context,
    render_html,
    render_markdown,
)
from app.geo_monitoring.reports.competitive_periodic_context import (
    _project_timezone,
    build_competitive_periodic_context,
)
from app.geo_monitoring.reports.competitive_periodic_scope import (
    is_fresh_scope_snapshot,
    validate_frozen_scope_snapshot,
)
from app.geo_monitoring.reports.competitive_periodic_work_citation_history import (
    build_work_citation_history_snapshot,
    validate_work_citation_history_snapshot,
    work_citation_history_snapshot_error,
)
from app.geo_monitoring.reports.competitive_periodic_renderer import (
    render_competitive_html,
    render_competitive_periodic_pdf,
)
from app.geo_monitoring.reports.pdf_renderer import render_pdf
from app.geo_monitoring.reports.report_source_optimization import (
    REPORT_SOURCE_OPTIMIZATION_SCHEMA_VERSION,
    build_report_source_optimization_fact_snapshot,
    build_report_source_optimization_section,
    canonical_json_hash,
    generate_report_source_optimization_issue,
    generate_report_source_optimization_plan,
)
from app.geo_monitoring.reports.template_registry import (
    COMPETITIVE_PERIODIC_V2,
    validate_template_for_report,
)
from app.geo_monitoring.services.analysis import (
    build_agent_llm_config,
    resolve_agent_llm_client,
)
from app.geo_monitoring.services.runs import get_run
from app.geo_monitoring.services.tenant_access import (
    ensure_project_tenant_access,
    stamp_tenant_fields,
)
from app.models.base import BaseModel

logger = logging.getLogger(__name__)

RETAIN_MARKER = -1
_VALID_FORMATS = frozenset({"md", "html", "pdf"})
# worker 认领后崩溃时，超过该时长的 generating 视为可回收（重新认领 / 重新投递）。
REPORT_GENERATING_STALE_AFTER = timedelta(minutes=30)


class PathTraversalError(ValueError):
    """相对路径非法或试图穿越存储根目录。"""


class GeoReport(BaseModel):
    __tablename__ = "geo_report"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'generating', 'completed', 'failed')",
            name="ck_geo_report_status",
        ),
        CheckConstraint(
            "format IN ('md', 'html', 'pdf')",
            name="ck_geo_report_format",
        ),
        CheckConstraint(
            "report_type IN ('single_run', 'weekly', 'monthly', 'quarterly', 'yearly')",
            name="ck_geo_report_report_type",
        ),
        # 强制再生版本链：generation_no 从 1 起，同逻辑周期内唯一
        CheckConstraint("generation_no >= 1", name="ck_geo_report_generation_no"),
        # 报告类型组合契约（设计 §7.2 / §8）：
        # single_run 必须 run_id 非空且周期字段为空；
        # 周期报告必须 run_id 为空、周期字段非空、format IN ('pdf','html')。
        # html 用于二期周报新生成报告，pdf 保留给历史报告与历史重放。
        CheckConstraint(
            "("
            "(report_type = 'single_run' AND run_id IS NOT NULL "
            " AND period_start IS NULL AND period_end IS NULL)"
            " OR "
            "(report_type IN ('weekly','monthly','quarterly','yearly') "
            " AND run_id IS NULL AND period_start IS NOT NULL "
            " AND period_end IS NOT NULL AND format IN ('pdf', 'html'))"
            ")",
            name="ck_geo_report_type_combo",
        ),
        # 周期唯一键（逻辑版本键）：single_run 周期字段为 NULL，在 PG/SQLite 中均不
        # 参与唯一（NULL 不冲突），故该约束只对周期报告生效；软删除行仍占用此键
        # （不排除 is_deleted）。
        # template_code + generation_no 参与唯一：同一自然周期可并存一期 structured
        # 与二期 competitive_periodic_v2 报告，同模板同版本重复触发仍被拦截，
        # 强制再生可创建 generation_no 递增的新版本。
        # format 不参与唯一键：版本序号跨格式连续，历史 generation_no=1/pdf 与
        # 新的 generation_no=2/html 属于同一版本链。
        UniqueConstraint(
            "project_id",
            "report_type",
            "period_start",
            "period_end",
            "template_code",
            "generation_no",
            name="uq_geo_report_period",
        ),
        Index("uq_geo_report_relative_storage_path", "relative_storage_path", unique=True),
        Index("ix_geo_report_project_run", "project_id", "run_id"),
        Index("ix_geo_report_tenant", "tenant_id"),
        Index("ix_geo_report_supersedes", "supersedes_report_id"),
        Index(
            "ix_geo_report_schedule_execution_log",
            "schedule_execution_log_id",
        ),
    )

    project_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("geo_monitor_project.id", ondelete="CASCADE"),
        nullable=False,
    )
    # run_id 可空：周期报告 run_id 为 NULL；单 Run 报告填写具体 run_id
    run_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("geo_monitor_run.id", ondelete="CASCADE"),
        nullable=True,
    )
    # 计划触发生成关联（核心业务结果监控）：仅订阅批次新建的报告写入；
    # 手动生成/历史报告保持 NULL。执行日志清理后不反推或回填。
    schedule_execution_log_id: Mapped[int | None] = mapped_column(
        BigInteger, nullable=True, default=None
    )
    # 报告类型：single_run（手工单 Run）/ weekly / monthly / quarterly / yearly
    report_type: Mapped[str] = mapped_column(
        String(20), default="single_run", server_default="single_run", nullable=False
    )
    # 报告模板代码：structured（一期默认）/ competitive_periodic_v2（二期）
    template_code: Mapped[str] = mapped_column(
        String(64), default="structured", server_default="structured", nullable=False
    )
    # 周期边界（左闭右开，UTC aware 时间）；仅周期报告填写
    period_start: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    period_end: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # 二期报告生成时保存的轻量数据范围快照（ID、时间边界、完整度、选择规则）；
    # 不保存完整原始回答、URL 查询参数、token 或密钥。
    data_scope_snapshot: Mapped[dict | None] = mapped_column(
        JSON_VALUE, nullable=True, default=None
    )
    # 数据完整度：complete / partial / unavailable；供报告中心与 PDF 提示。
    data_completeness: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # 强制再生版本链：同一逻辑周期内的版本号（默认 1）与直接前驱版本指针。
    # 第一代 generation_no=1、supersedes_report_id=NULL；再生只创建下一代并
    # 指向直接前驱，绝不跨代覆盖或回写祖先记录。
    generation_no: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    supersedes_report_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("geo_report.id"),
        nullable=True,
        default=None,
    )
    # 前驱版本关系（仅便于审计读取；不参与级联删除）
    supersedes_report: Mapped[GeoReport | None] = relationship(
        remote_side="GeoReport.id"
    )
    # OSS 上传返回的 ossId；上传成功后立即落库
    oss_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    status: Mapped[str] = mapped_column(
        String(20), default="pending", server_default="pending", nullable=False
    )
    format: Mapped[str] = mapped_column(String(20), nullable=False)
    file_name: Mapped[str] = mapped_column(String(255), nullable=False)
    # OSS-only 报告无本地路径（NULL）；仅历史本地报告保留相对路径
    relative_storage_path: Mapped[str | None] = mapped_column(
        String(500), nullable=True, default=None
    )
    file_size: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    checksum: Mapped[str | None] = mapped_column(String(128), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # 报告 LLM 信源优化分析审计（二期竞争周期报告第 3 章）：
    # - report_llm_input_snapshot：已脱敏、JSON 可序列化的事实输入（不含完整
    #   Prompt、原始回答正文、完整作品 URL、密钥或 token）；
    # - report_llm_input_hash：输入快照的规范 JSON SHA256（重试复用判据）；
    # - report_llm_schema_version：事实包/输出 Schema 版本；
    # - report_llm_result_json：经 Pydantic 校验后的结构化结果；
    # - report_llm_model / report_llm_generated_at：模型与生成时间。
    # PDF/OSS 重试只复用已保存的输入与结果，不得重复调用 LLM。
    report_llm_input_snapshot: Mapped[dict | None] = mapped_column(
        JSON_VALUE, nullable=True
    )
    report_llm_input_hash: Mapped[str | None] = mapped_column(
        String(64), nullable=True
    )
    report_llm_schema_version: Mapped[str | None] = mapped_column(
        String(32), nullable=True
    )
    report_llm_result_json: Mapped[dict | None] = mapped_column(
        JSON_VALUE, nullable=True
    )
    report_llm_model: Mapped[str | None] = mapped_column(
        String(255), nullable=True
    )
    report_llm_generated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # 周报 2.6（全部追踪文章历史引用数据）内部冻结快照：
    # - report_work_citation_history_snapshot：逐作品 [created_at, period_end) 的
    #   历史引用聚合（含完整文章 URL 与完整问题文本）；
    # - report_work_citation_history_hash：规范 JSON SHA256（重试/强制再生复用判据）。
    # 两者都不进入 data_scope_snapshot、report_llm_input_snapshot、普通报告 API、
    # 日志或错误详情；历史报告保持 NULL，不回填。
    report_work_citation_history_snapshot: Mapped[dict | None] = mapped_column(
        JSON_VALUE, nullable=True
    )
    report_work_citation_history_hash: Mapped[str | None] = mapped_column(
        String(64), nullable=True
    )
    # 周报运营复盘扩展快照（第 4～6 章）：受理时冻结输入修订与基准范围，
    # 生成中按阶段（accepted → facts_ready → sections_ready）整包更新；
    # hash 是整包规范 JSON SHA-256。旧报告保持 NULL，不回填。
    report_weekly_operations_snapshot: Mapped[dict | None] = mapped_column(
        JSON_VALUE, nullable=True
    )
    report_weekly_operations_hash: Mapped[str | None] = mapped_column(
        String(64), nullable=True
    )


def is_stale_generating_report(
    report: GeoReport,
    *,
    now: datetime | None = None,
    stale_after: timedelta = REPORT_GENERATING_STALE_AFTER,
) -> bool:
    """判断 generating 报告是否因超时可被回收。"""
    if report.status != "generating":
        return False
    reference = from_store(now or now_store())
    updated = report.updated_at
    if updated is None:
        return True
    # SQLite 不保留 DateTime(timezone=True) 的 tzinfo；生产迁移后两端均为
    # timestamptz。统一按 UTC 比较，避免测试/兼容读取出现 naive-aware 比较异常。
    return from_store(updated) <= reference - stale_after


class ReportStorage:
    # 初始化报告本地存储根目录并确保目录存在。
    def __init__(self, root_dir: str | Path) -> None:
        self.root = Path(root_dir).resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    # 按项目/运行/报告 ID 生成相对存储路径。
    def build_relative_path(
        self,
        *,
        project_id: int,
        run_id: int,
        report_id: int,
        ext: str,
    ) -> str:
        normalized_ext = ext.lstrip(".")
        return f"{project_id}/{run_id}/{report_id}.{normalized_ext}"

    # 将相对路径解析为绝对路径并校验防目录穿越。
    def resolve_path(self, relative_path: str) -> Path:
        normalized = relative_path.replace("\\", "/").strip()
        if not normalized:
            raise PathTraversalError("empty relative path")
        if normalized.startswith("/") or normalized.startswith("\\\\"):
            raise PathTraversalError("absolute path is not allowed")
        if len(normalized) >= 2 and normalized[1] == ":":
            raise PathTraversalError("absolute path is not allowed")
        parts = [part for part in normalized.split("/") if part not in {"", "."}]
        if any(part == ".." for part in parts):
            raise PathTraversalError("path traversal is not allowed")
        candidate = self.root.joinpath(*parts).resolve()
        if not str(candidate).startswith(str(self.root)):
            raise PathTraversalError("path escapes storage root")
        return candidate

    # 读取相对路径对应报告文件的二进制内容。
    def read_bytes(self, relative_path: str) -> bytes:
        path = self.resolve_path(relative_path)
        return path.read_bytes()

    # 删除相对路径对应的报告文件（存在时）。
    def delete_file(self, relative_path: str) -> None:
        path = self.resolve_path(relative_path)
        if path.exists():
            path.unlink()


# 原子写入报告文件并返回文件大小与 SHA256 校验和。
def write_report_file(
    storage: ReportStorage,
    relative_path: str,
    content: bytes,
) -> tuple[int, str]:
    target = storage.resolve_path(relative_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    # 先写临时文件再原子替换，避免生成不完整报告
    temp_path = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
    try:
        try:
            temp_path.write_bytes(content)
        except PermissionError as exc:
            # 报告存储目录（多为容器内挂载卷）无写权限时给出可读错误信息，
            # 仍以 PermissionError 抛出（不吞异常），由上层 generate_report_content
            # 将报告标记为 failed；这里不改写目录权限，权限修复交给容器 entrypoint。
            raise PermissionError(
                f"无法写入报告存储目录 REPORT_STORAGE_DIR={storage.root}："
                f"当前进程对该目录无写权限，请检查容器挂载卷属主/权限或 entrypoint 权限初始化。"
            ) from exc
        os.replace(temp_path, target)
    finally:
        if temp_path.exists():
            temp_path.unlink(missing_ok=True)
    checksum = hashlib.sha256(content).hexdigest()
    return len(content), checksum


# 判断报告是否被标记为永久保留（不参与过期清理）。
def is_report_retained(report: GeoReport) -> bool:
    return report.created_by == RETAIN_MARKER


# 使用全局配置创建默认报告存储实例。
def _default_storage() -> ReportStorage:
    return ReportStorage(get_settings().REPORT_STORAGE_DIR)


# 为已完成分析的运行创建待生成的 single_run 报告元数据记录（OSS-only，无本地路径）。
def create_run_reports(
    db: Session,
    run_id: int,
    *,
    formats: list[str],
) -> list[GeoReport]:
    run = get_run(db, run_id)
    if run.analysis_status not in {"completed", "partial_success"}:
        raise BusinessException(
            message="分析尚未完成，暂不可生成报告",
            code=40920,
            status_code=409,
        )

    normalized_formats = []
    for fmt in formats:
        value = fmt.strip().lower()
        if value not in _VALID_FORMATS:
            raise BusinessException(message=f"不支持的报告格式: {fmt}", code=40060)
        if value not in normalized_formats:
            normalized_formats.append(value)

    reports: list[GeoReport] = []
    for fmt in normalized_formats:
        report = GeoReport(
            project_id=run.project_id,
            run_id=run.id,
            status="pending",
            format=fmt,
            file_name=f"report-{run.run_no}.{fmt}",
            # OSS-only：不写本地文件，不保存相对路径
            relative_storage_path=None,
            report_type="single_run",
        )
        stamp_tenant_fields(report)
        db.add(report)
        reports.append(report)

    run.report_status = "running"
    db.commit()
    for report in reports:
        db.refresh(report)
    return reports


# 报告内容 MIME 类型映射。自包含 HTML 必须显式带 charset（设计 §9）：
# 下载后本地打开交互时避免浏览器按历史默认编码解析中文。
def _content_type_for(fmt: str) -> str:
    return {
        "pdf": "application/pdf",
        "md": "text/markdown",
        "html": "text/html; charset=utf-8",
    }.get(fmt, "application/octet-stream")


# 数据继承语义（与产物格式无关）：只有「带 supersedes 且本行不携带 fresh v4 快照」
# 的历史继承行才是 legacy replay，沿用来源复制/深拷贝语义；fresh v4（含带
# supersedes 审计指针的新版本）一律按自身冻结事实重新生成。
def _is_legacy_replay(report: GeoReport) -> bool:
    return report.supersedes_report_id is not None and not is_fresh_scope_snapshot(
        report.data_scope_snapshot
    )


# 冻结范围消费判定（与数据继承语义分开）：fresh v4 与 legacy replay 都只从本行
# 已存范围重建 context，不合格快照在冻结入口统一 40923，绝不回退实时范围；
# 仅首次生成（无 supersedes 且非 fresh）才解析实时范围并回写本行快照。
def _uses_frozen_scope(report: GeoReport) -> bool:
    if is_fresh_scope_snapshot(report.data_scope_snapshot):
        return True
    return report.supersedes_report_id is not None


# 解析报告 LLM 客户端：复用 AGENT_LLM_* 配置，仅用报告专用设置覆盖
# 本次调用的 timeout_seconds / max_attempts；未配置时返回既有占位客户端
# （generate 阶段转换为失败，报告进入 failed）。
def _resolve_report_llm_client(
    settings: Settings | None = None,
):
    from app.core.llm_failure_log import build_llm_failure_sink
    from app.geo_monitoring.agents.llm import (
        UnconfiguredAgentLLMClient,
        create_agent_llm_client,
    )

    if settings is None:
        settings = get_settings()
    client = resolve_agent_llm_client(settings)
    if isinstance(client, UnconfiguredAgentLLMClient):
        return client
    base_config = build_agent_llm_config(settings)
    report_config = replace(
        base_config,
        timeout_seconds=float(settings.REPORT_SOURCE_OPTIMIZATION_LLM_TIMEOUT_SECONDS),
        max_attempts=settings.REPORT_SOURCE_OPTIMIZATION_LLM_MAX_ATTEMPTS,
    )
    return create_agent_llm_client(
        report_config, failure_sink=build_llm_failure_sink(settings)
    )


# 二期竞争周期报告：冻结 LLM 输入 → 事务外「一次规划 + 每问题一次 detail」→
# JSON 检查点短事务持久化。
# 幂等可重试：完整结果（v1 或 v2 status=complete）直接返回；in_progress 检查点
# 复用 planner 与已完成问题，只调用缺失问题（missing issue 的平台子集失败会在
# 单问题调用内先做一次有界定向修正，不改变检查点语义）；输入缺失时用传入的 context
# （或自行构建）构造脱敏事实包并落库（input/hash/schema）；无候选信源时不调用
# LLM（渲染 not_configured 完成语义）。调用方（渲染路径）传入已构建的 context，
# 保证首次生成只构建一次第 1/2 章事实，不重复聚合。
# LLM 调用、Chromium 与 OSS 均不得位于数据库长事务内；任一问题失败时报告进入
# 既有 failed 状态，不渲染、不上传缺项 PDF，已校验问题保留在检查点中。
def _ensure_competitive_report_llm_result(
    db: Session,
    report: GeoReport,
    context: dict[str, Any] | None = None,
) -> None:
    # legacy replay（历史继承行）：复用来源深拷贝的 LLM 审计，绝不再调用报告 LLM。
    # fresh v4 即使带 supersedes 审计指针也必须使用自身事实：首次生成调用并持久化
    # 自身结果，重试读回本行已保存的输入与检查点，绝不读取父报告 report_llm_*。
    if _is_legacy_replay(report):
        return
    result_json = report.report_llm_result_json
    if result_json is not None:
        # 完整 v1（历史 Schema 1.0）或 status=complete 的 v2：直接返回，不再调用 LLM
        if report.report_llm_schema_version == "1.0" or "priority_rows" in result_json:
            return
        if result_json.get("status") == "complete":
            return
    if report.report_llm_input_snapshot is None:
        if context is None:
            options: dict = {}
            snapshot = report.data_scope_snapshot or {}
            if snapshot.get("prompt_ids"):
                options["prompt_ids"] = tuple(int(pid) for pid in snapshot["prompt_ids"])
            if snapshot.get("subscription"):
                options["subscription"] = snapshot["subscription"]
            context = build_competitive_periodic_context(
                db,
                report.project_id,
                report.report_type,
                report.period_start,
                report.period_end,
                options=options,
                frozen_scope_snapshot=(
                    report.data_scope_snapshot
                    if _uses_frozen_scope(report)
                    else None
                ),
            )
        fact_snapshot = build_report_source_optimization_fact_snapshot(
            report=report, context=context
        )
        report.report_llm_input_snapshot = fact_snapshot
        report.report_llm_input_hash = canonical_json_hash(fact_snapshot)
        report.report_llm_schema_version = REPORT_SOURCE_OPTIMIZATION_SCHEMA_VERSION
        db.commit()
    if not (report.report_llm_input_snapshot or {}).get("source_candidates"):
        # 无已发布作品引用事实：保留 result=None，渲染「缺少已发布作品引用事实」
        return
    llm_client = _resolve_report_llm_client()

    async def _run_with_close():
        try:
            await _ensure_competitive_report_llm_result_async(
                db=db,
                report=report,
                fact_snapshot=report.report_llm_input_snapshot,
                llm_client=llm_client,
            )
        finally:
            # 同一事件循环内显式关闭 AsyncOpenAI 客户端：未关闭而 GC 时，
            # openai AsyncHttpxClientWrapper.__del__ 会把 aclose() 排成未回收
            # 任务，loop 关闭后报 "Event loop is closed"（worker-report 报错回归）。
            await llm_client.aclose()

    asyncio.run(_run_with_close())


# 事务外执行「规划 → 逐问题 → 完成校验」；每个已校验问题立即追加检查点并
# 短事务提交，任一失败由既有异常路径标记 failed。LLM 客户端只创建一次。
async def _ensure_competitive_report_llm_result_async(
    db: Session,
    report: GeoReport,
    fact_snapshot: dict[str, Any],
    llm_client,
) -> None:
    from app.geo_monitoring.reports.report_source_optimization import (
        validate_report_source_optimization_checkpoint,
    )

    result_json = report.report_llm_result_json or {}
    if result_json.get("schema_version") != "2.0":
        # 无检查点：事务外调用 planner，校验后保存 in_progress 检查点并提交
        plan_result, result = await generate_report_source_optimization_plan(
            report=report,
            fact_snapshot=fact_snapshot,
            llm_client=llm_client,
        )
        checkpoint = {
            "schema_version": REPORT_SOURCE_OPTIMIZATION_SCHEMA_VERSION,
            "status": "in_progress",
            "overall_analysis": plan_result["overall_analysis"],
            "issue_plan": plan_result["issue_plan"],
            "issues": [],
        }
        report.report_llm_result_json = checkpoint
        report.report_llm_model = result.model
        db.commit()
        result_json = checkpoint

    plan_items = list(result_json.get("issue_plan") or [])
    accepted = list(result_json.get("issues") or [])
    saved_keys = {str(item.get("source_key")) for item in accepted if item.get("source_key")}
    model_name = report.report_llm_model
    for plan_item in plan_items:
        source_key = str(plan_item.get("source_key") or "")
        if source_key in saved_keys:
            continue
        validated, result = await generate_report_source_optimization_issue(
            report=report,
            fact_snapshot=fact_snapshot,
            plan_item=plan_item,
            accepted_issues=accepted,
            llm_client=llm_client,
        )
        issue = {"source_key": source_key, "priority": plan_item.get("priority"), **validated}
        accepted.append(issue)
        # 校验成功后立即追加并短事务提交（已校验问题不因后续失败丢失）
        report.report_llm_result_json = {
            **report.report_llm_result_json,
            "issues": accepted,
        }
        report.report_llm_model = result.model
        model_name = result.model
        db.commit()

    # 全部项齐全：整体 fail-closed 校验后置 complete 并提交
    checkpoint = {
        "schema_version": REPORT_SOURCE_OPTIMIZATION_SCHEMA_VERSION,
        "status": "complete",
        "overall_analysis": report.report_llm_result_json["overall_analysis"],
        "issue_plan": plan_items,
        "issues": accepted,
    }
    validate_report_source_optimization_checkpoint(
        checkpoint_json=checkpoint,
        fact_snapshot=fact_snapshot,
    )
    report.report_llm_result_json = checkpoint
    report.report_llm_model = model_name
    report.report_llm_generated_at = now_store()
    db.commit()


# 周报 2.6 历史引用快照的冻结与复用：首次正式生成在 Chromium/OSS 之前构建、
# 校验并短事务提交；同一报告重试只读已保存快照，绝不重新查询历史作品事实。
# legacy replay（历史 supersedes 继承行，非 fresh v4）必须已由来源深拷贝快照，
# 缺失即 40923；fresh v4 新版本不继承父报告事实，由本行首次生成时自行冻结。
def _ensure_report_work_citation_history_snapshot(
    db: Session, report: GeoReport
) -> dict[str, Any]:
    """返回已校验的 2.6 冻结快照；首次生成时构建、落库并立即提交短事务。"""
    if report.period_start is None or report.period_end is None:
        raise BusinessException(message="周期报告缺少周期边界", code=40060)
    payload = report.report_work_citation_history_snapshot
    if payload is None:
        if _is_legacy_replay(report):
            # legacy replay 缺失快照：绝不回退实时历史事实
            raise work_citation_history_snapshot_error(
                report_id=report.id,
                fields=["report_work_citation_history_snapshot"],
                reason="missing",
            )
        if is_fresh_scope_snapshot(report.data_scope_snapshot):
            # fresh v4：先校验本行自身冻结范围（不合格 40923，不回退实时数据），
            # 再按该范围的项目与周期右边界聚合，绝不重新解析实时范围。
            validate_frozen_scope_snapshot(
                report.data_scope_snapshot,
                report_type=report.report_type,
                period_start=report.period_start,
                period_end=report.period_end,
            )
        payload = build_work_citation_history_snapshot(
            db,
            report.project_id,
            report.period_end,
            _project_timezone(db, report.project_id),
        )
        # 先持久化再渲染：Chromium / OSS 失败后重试读取同一份快照，不随实时数据漂移
        report.report_work_citation_history_snapshot = payload
        report.report_work_citation_history_hash = canonical_json_hash(payload)
        db.commit()
        return payload

    payload = validate_work_citation_history_snapshot(
        payload, project_id=report.project_id, period_end=report.period_end
    )
    if canonical_json_hash(payload) != report.report_work_citation_history_hash:
        raise work_citation_history_snapshot_error(
            report_id=report.id,
            fields=["report_work_citation_history_hash"],
            reason="hash_mismatch",
        )
    return payload


class WeeklyOperationsSnapshotError(RuntimeError):
    """周报运营复盘扩展快照损坏或 hash 不一致（数据完整性错误）。"""


class WeeklyOperationsClaimLost(RuntimeError):
    """本次 Worker 已失去报告认领（被回收或已被其它 Worker 完成）。"""


class _CapturingLLM:
    """包装 Agent LLM 客户端并记录实际模型名，不改变调用契约。"""

    def __init__(self, inner) -> None:
        self.inner = inner
        self.last_model: str | None = None

    async def generate_structured(self, request):
        result = await self.inner.generate_structured(request)
        model = getattr(result, "model", None)
        if model:
            self.last_model = str(model)
        return result


def _commit_weekly_operations_snapshot(
    db: Session,
    report: GeoReport,
    *,
    expected_hash: str | None,
    payload: dict[str, Any],
    claim_token: datetime,
) -> bool:
    """以未上传状态与旧快照 hash 为条件整包更新扩展快照。

    条件不满足（其它 Worker 已推进、报告已完成或已上传）时返回 False，调用方
    必须停止本次写入与交付，绝不覆盖别的 Worker 结果。``claim_token`` 只表示
    本次调用来自持有 Worker 认领的生成路径，不直接参与 SQL 比较。
    """
    new_hash = canonical_json_hash(payload)
    # 以旧快照 hash 作为阶段链的 CAS 条件：另一 Worker 已推进到更新阶段时，
    # 本次写入必然失败；已上传（oss_id 非空）或已非 generating 时同样停止。
    # 不比较 updated_at：本 Worker 在生成过程中的其它进度写入会刷新该列，
    # 比较它会把自身写误判为失锁；阶段 hash 链已保证不会覆盖更新状态。
    conditions = [
        GeoReport.id == report.id,
        GeoReport.status == "generating",
        GeoReport.oss_id.is_(None),
        (
            GeoReport.report_weekly_operations_hash == expected_hash
            if expected_hash is not None
            else GeoReport.report_weekly_operations_hash.is_(None)
        ),
    ]
    result = db.execute(
        update(GeoReport)
        .where(*conditions)
        .values(
            report_weekly_operations_snapshot=payload,
            report_weekly_operations_hash=new_hash,
        )
    )
    db.commit()
    if result.rowcount == 0:
        db.rollback()
        return False
    db.refresh(report)
    return True


def _weekly_scope_from_snapshot(snapshot: dict[str, Any]):
    from app.geo_monitoring.reports.weekly_operations_facts import (
        WeeklyOperationsScope,
    )

    scope_payload = snapshot.get("scope")
    if not isinstance(scope_payload, dict):
        raise WeeklyOperationsSnapshotError("周报运营复盘快照缺少冻结范围")
    try:
        return WeeklyOperationsScope.from_payload(scope_payload)
    except (KeyError, TypeError, ValueError) as exc:
        raise WeeklyOperationsSnapshotError("周报运营复盘冻结范围格式非法") from exc


def _generate_weekly_narrative(facts):
    """事务外生成受控归纳；未配置或调用失败时返回 (None, None) 走降级。"""
    from app.geo_monitoring.agents.llm import UnconfiguredAgentLLMClient
    from app.geo_monitoring.reports.weekly_operations_narrative import (
        generate_weekly_operations_narrative,
    )

    client = _resolve_report_llm_client()
    if isinstance(client, UnconfiguredAgentLLMClient):
        return None, None
    capturing = _CapturingLLM(client)

    async def _run():
        try:
            return await generate_weekly_operations_narrative(facts, capturing)
        finally:
            await client.aclose()

    narrative = asyncio.run(_run())
    return narrative, capturing.last_model


def _ensure_weekly_operations_sections(
    db: Session,
    report: GeoReport,
    context: dict[str, Any],
    *,
    claim_token: datetime | None,
) -> dict[str, Any] | None:
    """推进 accepted → facts_ready → sections_ready，并返回可渲染展示模型。

    同一代失败重试只复用已物化的 facts / sections；fresh 新版本由新行自行冻结。
    """
    from app.geo_monitoring.reports.weekly_operations_facts import (
        build_weekly_operations_facts,
    )
    from app.geo_monitoring.reports.weekly_operations_narrative import (
        build_weekly_operations_sections,
        WEEKLY_OPERATIONS_MODULE_KEYS,
        WEEKLY_OPERATIONS_NARRATIVE_SCHEMA_VERSION,
    )

    started_at = time.monotonic()
    snapshot = report.report_weekly_operations_snapshot
    if snapshot is None:
        return None
    if claim_token is None:
        raise WeeklyOperationsSnapshotError("周报运营复盘快照缺少 Worker 认领标记")
    if report.status != "generating" or report.oss_id:
        raise WeeklyOperationsClaimLost("报告已不在本 Worker 认领状态")
    if not isinstance(snapshot, dict):
        raise WeeklyOperationsSnapshotError("周报运营复盘快照格式非法")
    if canonical_json_hash(snapshot) != report.report_weekly_operations_hash:
        raise WeeklyOperationsSnapshotError("周报运营复盘快照 hash 不一致")
    # 捕获本次读取到的旧 hash：后续即使 ORM 会话因其它 Worker 写入而被同步，
    # CAS 仍以本 Worker 实际读取的状态为基线，不会覆盖更新阶段。
    accepted_hash = report.report_weekly_operations_hash
    phase = snapshot.get("phase")
    if phase not in {"accepted", "facts_ready", "sections_ready"}:
        raise WeeklyOperationsSnapshotError("周报运营复盘快照阶段非法")
    if phase == "sections_ready":
        sections = snapshot.get("sections")
        if not isinstance(sections, dict):
            raise WeeklyOperationsSnapshotError("周报运营复盘快照缺少可渲染内容")
        return sections

    frozen_scope = _weekly_scope_from_snapshot(snapshot)
    facts_payload = snapshot.get("facts")
    if not isinstance(facts_payload, dict):
        facts = build_weekly_operations_facts(db, report, frozen_scope, context)
        facts_payload = facts.to_payload()
        next_payload = {
            **snapshot,
            "phase": "facts_ready",
            "facts": facts_payload,
            "facts_frozen_at": now_store().isoformat(),
        }
        if not _commit_weekly_operations_snapshot(
            db,
            report,
            expected_hash=accepted_hash,
            payload=next_payload,
            claim_token=claim_token,
        ):
            raise WeeklyOperationsClaimLost("周报运营复盘事实阶段写入失败")
        snapshot = next_payload
        facts_hash = canonical_json_hash(next_payload)
        chapter4 = facts_payload.get("chapter4") or {}
        logger.info(
            "event=weekly_operations_facts_ready report_id=%s input_revision_id=%s "
            "metric_rows=%s groups=%s publication_coverage=%s duration_ms=%s",
            report.id,
            frozen_scope.input_revision_id,
            len(chapter4.get("baseline_metrics") or []),
            len((facts_payload.get("chapter5") or {}).get("groups") or []),
            (chapter4.get("publications") or {}).get("coverage"),
            int((time.monotonic() - started_at) * 1000),
        )
    else:
        from app.geo_monitoring.reports.weekly_operations_facts import (
            WeeklyOperationsFacts,
        )

        facts = WeeklyOperationsFacts(payload=facts_payload)
        facts_hash = canonical_json_hash(snapshot)

    # 释放本轮读取事务后再调用外部 LLM；调用期间不持有数据库事务。
    db.rollback()
    narrative, model_name = _generate_weekly_narrative(facts)
    sections = build_weekly_operations_sections(facts, narrative)
    final_payload = {
        **snapshot,
        "phase": "sections_ready",
        "sections": sections,
        "narrative": {
            "schema_version": WEEKLY_OPERATIONS_NARRATIVE_SCHEMA_VERSION,
            "status": sections["status"],
            "model": model_name,
            "modules": {
                key: {
                    "status": narrative._module_statuses.get(key, "ready") if narrative is not None else "degraded",
                    "model": narrative._module_models.get(key) if narrative is not None else None,
                }
                for key in WEEKLY_OPERATIONS_MODULE_KEYS
            },
            "generated_at": now_store().isoformat(),
        },
    }
    if not _commit_weekly_operations_snapshot(
        db,
        report,
        expected_hash=facts_hash,
        payload=final_payload,
        claim_token=claim_token,
    ):
        raise WeeklyOperationsClaimLost("周报运营复盘章节阶段写入失败")
    logger.info(
        "event=weekly_operations_sections_ready report_id=%s input_revision_id=%s "
        "narrative_status=%s model=%s groups=%s degraded_count=%s duration_ms=%s",
        report.id,
        frozen_scope.input_revision_id,
        final_payload["narrative"]["status"],
        final_payload["narrative"]["model"],
        len(sections.get("chapter5", {}).get("groups") or []),
        sum(item["status"] != "ready" for item in final_payload["narrative"]["modules"].values()),
        int((time.monotonic() - started_at) * 1000),
    )
    return sections


# 二期模板专用渲染：确定性 context -> 自包含 HTML ->（按报告行 format）UTF-8 字节
# 或 Chromium-only PDF。数据语义（fresh v4 冻结范围 / legacy replay 继承）与产物
# 格式相互独立：前者由本行 scope 来源决定，后者由 ``report.format`` 决定。
# 快照与完整度在渲染时落 ORM 字段，随 oss_id 同一短事务提交；
# Chromium 失败异常上抛（进入既有失败/重试），绝不调用 ReportLab 兜底。
def _render_competitive_periodic_content(
    db: Session, report: GeoReport, *, claim_token: datetime | None = None
) -> bytes:
    if report.period_start is None or report.period_end is None:
        raise BusinessException(message="周期报告缺少周期边界", code=40060)
    validate_template_for_report(report.template_code, report.report_type, report.format)
    options: dict = {}
    snapshot = report.data_scope_snapshot or {}
    if snapshot.get("prompt_ids"):
        options["prompt_ids"] = tuple(int(pid) for pid in snapshot["prompt_ids"])
    # 封面配置来自建档时刻快照（不查可变订阅表），保证同一报告重跑结果稳定
    if snapshot.get("subscription"):
        options["subscription"] = snapshot["subscription"]
    # 2.6 历史引用快照：首次正式生成在构建 context 之前冻结并短事务提交（先于
    # Chromium / OSS）；同一报告重试与强制再生只读已保存快照，不查询实时历史。
    if report.report_type == "weekly":
        options["work_citation_history_snapshot"] = (
            _ensure_report_work_citation_history_snapshot(db, report)
        )
    # fresh v4 新版本与 legacy replay 都只从本行冻结快照重建双周期范围；
    # 不合格快照（如不可信任务意外进入 Worker）在此抛出 40923，绝不回退实时数据。
    uses_frozen_scope = _uses_frozen_scope(report)
    context = build_competitive_periodic_context(
        db,
        report.project_id,
        report.report_type,
        report.period_start,
        report.period_end,
        options=options,
        frozen_scope_snapshot=(
            report.data_scope_snapshot if uses_frozen_scope else None
        ),
    )
    # 周报运营复盘（第 4～6 章）：受理时已冻结 scope；此处首次物化 facts，
    # 再于事务外生成受控归纳并按阶段整包更新快照。旧报告两列为 NULL 时跳过。
    if report.report_weekly_operations_snapshot is not None:
        weekly_sections = _ensure_weekly_operations_sections(
            db, report, context, claim_token=claim_token
        )
        if weekly_sections is not None:
            context["weekly_operations_sections"] = weekly_sections
    # 报告 LLM 信源优化分析：冻结输入 → 事务外调用 → 校验结果；失败上抛进入 failed。
    # legacy replay 复用来源复制结果；fresh v4 首次生成并持久化自身结果（重试读回）。
    _ensure_competitive_report_llm_result(db, report, context=context)
    # 第 3 章由已保存的事实包与校验结果渲染（无候选时显示固定提示文案）
    if report.report_llm_input_snapshot is not None:
        context["source_optimization"] = build_report_source_optimization_section(
            fact_snapshot=report.report_llm_input_snapshot,
            result_json=report.report_llm_result_json,
            schema_version=report.report_llm_schema_version,
        )
    if not uses_frozen_scope:
        # 覆盖快照前保留建档时刻的封面配置：Chromium/OSS 失败后重试不丢订阅封面。
        # （prompt_ids 已由 build_data_scope_snapshot 保留；subscription 需在此合并）
        new_snapshot = dict(context["data_scope"])
        creation_subscription = (report.data_scope_snapshot or {}).get("subscription")
        if creation_subscription:
            new_snapshot["subscription"] = creation_subscription
        report.data_scope_snapshot = new_snapshot
        report.data_completeness = context["data_scope"].get("data_completeness")
    # 产物字节由报告行自身 format 决定，与数据语义（scope 来源）完全独立：
    # html → 自包含 HTML 直接 UTF-8 编码，绝不调用 WeasyPrint/Chromium；
    # pdf → 历史报告与历史重放继续把同一 HTML 上下文交给既有 Chromium 渲染器。
    fmt = report.format
    if fmt not in ("html", "pdf"):
        raise BusinessException(message=f"不支持的报告格式: {fmt}", code=40060)
    html = render_competitive_html(context)
    if fmt == "html":
        return html.encode("utf-8")
    return render_competitive_periodic_pdf(html, context)


# 按报告类型与格式渲染报告内容字节（不写本地文件、不调用 OSS）。
def _render_report_content(
    db: Session, report: GeoReport, *, claim_token: datetime | None = None
) -> bytes:
    if report.template_code == COMPETITIVE_PERIODIC_V2:
        return _render_competitive_periodic_content(
            db, report, claim_token=claim_token
        )
    if report.report_type == "single_run":
        if report.run_id is None:
            raise BusinessException(message="报告缺少 run_id", code=40060)
        context = build_report_context(db, report.run_id)
    else:
        if report.period_start is None or report.period_end is None:
            raise BusinessException(message="周期报告缺少周期边界", code=40060)
        context = build_periodic_report_context(
            db, report.project_id, report.period_start, report.period_end
        )
    if report.format == "pdf":
        return render_pdf(context)
    if report.format == "md":
        return render_markdown(context).encode("utf-8")
    if report.format == "html":
        return render_html(context).encode("utf-8")
    raise BusinessException(message=f"不支持的报告格式: {report.format}", code=40060)


# 对脱敏错误摘要：截断首行，避免泄露内部细节。
def _sanitize_error(exc: Exception) -> str:
    raw = str(exc).splitlines()[0] if str(exc) else exc.__class__.__name__
    return raw[:200]


# 更新单 Run 报告对应的运行报告进度（仅 single_run）。
def _advance_run_report_status(db: Session, report: GeoReport) -> None:
    if report.report_type != "single_run" or report.run_id is None:
        return
    run = db.get(MonitorRun, report.run_id)
    if run is None:
        return
    if report.status == "completed":
        sibling_pending = db.scalar(
            select(func.count())
            .select_from(GeoReport)
            .where(
                GeoReport.run_id == report.run_id,
                GeoReport.is_deleted.is_(False),
                GeoReport.status.in_({"pending", "generating"}),
                GeoReport.id != report.id,
            )
        )
        if not sibling_pending:
            run.report_status = "completed"
    else:
        run.report_status = "failed"


# OSS-only 报告生成管线：认领→渲染→（按断点）上传→业务确认→completed/failed。
# 渲染与 OSS 请求均位于数据库长事务之外；上传成功后立即短事务落库 oss_id。
def process_report_generation(
    db: Session,
    report_id: int,
    *,
    oss_client,
    storage: ReportStorage | None = None,  # noqa: ARG001（保留兼容签名，新流程不写本地）
) -> GeoReport:
    report = db.get(GeoReport, report_id)
    if report is None or report.is_deleted:
        raise BusinessException(message="报告不存在", code=40420, status_code=404)
    if report.status == "completed":
        return report

    # 原子认领：pending/failed 可进入 generating；超时卡住的 generating 也可回收。
    # Core update 不会触发 ORM onupdate，须显式写 updated_at，避免二次回收竞态。
    now = now_store()
    stale_before = now - REPORT_GENERATING_STALE_AFTER
    claimed = db.execute(
        update(GeoReport)
        .where(
            GeoReport.id == report_id,
            or_(
                GeoReport.status.in_(["pending", "failed"]),
                and_(
                    GeoReport.status == "generating",
                    GeoReport.updated_at <= stale_before,
                ),
            ),
        )
        .values(status="generating", error_message=None, updated_at=now)
    )
    db.commit()
    if claimed.rowcount == 0:
        # 已被其它 worker 认领（新鲜 generating）或刚完成 → 不重复执行
        db.refresh(report)
        return report
    db.refresh(report)

    try:
        if report.oss_id:
            # 断点：上传已成功 → 只重试 confirm，不重新渲染、不重复上传。
            # file_size/checksum 已在上传时落库，此处保持不变。
            oss_client.confirm(biz_id=str(report.id), oss_id=report.oss_id)
        else:
            # 渲染（不写本地文件）；PeriodicReportNoData 在此抛出
            content = _render_report_content(db, report, claim_token=now)
            oss_id = oss_client.upload(
                file_name=report.file_name,
                content=content,
                content_type=_content_type_for(report.format),
            )
            # 上传成功后立即短事务落库 oss_id + 当次内容的 size/checksum
            report.oss_id = oss_id
            report.file_size = len(content)
            report.checksum = hashlib.sha256(content).hexdigest()
            db.commit()
            oss_client.confirm(biz_id=str(report.id), oss_id=report.oss_id)

        report.status = "completed"
        report.completed_at = now_store()
        report.error_message = None
        _advance_run_report_status(db, report)
        db.commit()
    except WeeklyOperationsClaimLost:
        # 认领已被回收或其它 Worker 已推进：不得把对方报告标记失败或覆盖产物
        db.rollback()
        db.refresh(report)
        return report
    except PeriodicReportNoData:
        report.status = "failed"
        report.error_message = "周期内无可用分析数据，跳过生成"
        _advance_run_report_status(db, report)
        db.commit()
        return report
    except Exception as exc:
        report.status = "failed"
        report.error_message = _sanitize_error(exc)
        _advance_run_report_status(db, report)
        db.commit()
        return report
    db.refresh(report)
    return report


# 向后兼容入口：使用进程级 OSS 客户端执行 OSS-only 生成管线。
def generate_report_content(
    db: Session,
    report_id: int,
    *,
    storage: ReportStorage | None = None,
    oss_client=None,
) -> GeoReport:
    from app.geo_monitoring.reports.oss_client import get_oss_client

    return process_report_generation(
        db,
        report_id,
        oss_client=oss_client or get_oss_client(),
        storage=storage,
    )


# 软删除报告记录并移除本地存储文件。
def delete_report(
    db: Session,
    report_id: int,
    *,
    storage: ReportStorage | None = None,
) -> GeoReport:
    storage = storage or _default_storage()
    report = db.get(GeoReport, report_id)
    if report is None or report.is_deleted:
        raise BusinessException(message="报告不存在", code=40420, status_code=404)

    if report.relative_storage_path and report.relative_storage_path != "pending":
        try:
            storage.delete_file(report.relative_storage_path)
        except PathTraversalError:
            pass

    report.is_deleted = True
    report.deleted_at = now_store()
    db.commit()
    db.refresh(report)
    return report


# 清理超过保留期且未标记保留的已完成报告。
def purge_expired_reports(
    db: Session,
    storage: ReportStorage,
    *,
    retention_days: int,
    now: datetime | None = None,
) -> int:
    moment = now or now_store()
    cutoff = moment - timedelta(days=retention_days)
    rows = list(
        db.execute(
            select(GeoReport).where(
                GeoReport.is_deleted.is_(False),
                GeoReport.status == "completed",
                GeoReport.created_at < cutoff,
            )
        )
        .scalars()
        .all()
    )

    removed = 0
    for report in rows:
        if is_report_retained(report):
            continue
        if report.relative_storage_path and report.relative_storage_path != "pending":
            try:
                storage.delete_file(report.relative_storage_path)
            except PathTraversalError:
                pass
        report.is_deleted = True
        report.deleted_at = moment
        removed += 1

    if removed:
        db.commit()
    return removed


# 按 ID 获取有效报告记录，不存在时抛出业务异常。
def get_report(db: Session, report_id: int) -> GeoReport:
    report = db.get(GeoReport, report_id)
    if report is None or report.is_deleted:
        raise BusinessException(message="报告不存在", code=40420, status_code=404)
    ensure_project_tenant_access(db, report.project_id)
    return report


# 分页查询指定运行下的报告列表（仅该 Run 的 single_run 报告；周期报告 run_id 为 NULL 不在此列）。
def list_run_reports(
    db: Session,
    run_id: int,
    *,
    page: int = 1,
    page_size: int = 20,
) -> tuple[list[GeoReport], int]:
    get_run(db, run_id)
    conditions = [
        GeoReport.run_id == run_id,
        GeoReport.is_deleted.is_(False),
    ]
    total = db.scalar(select(func.count()).select_from(GeoReport).where(*conditions)) or 0
    items = list(
        db.execute(
            select(GeoReport)
            .where(*conditions)
            .order_by(GeoReport.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        .scalars()
        .all()
    )
    return items, total


# 分页查询项目报告中心。传入任一时间边界时只返回周期报告，并按周期相交筛选：
# period_end > start_at 且 period_start < end_at。
def _escape_like_literal(value: str) -> str:
    """转义 LIKE/ILIKE 通配符，使 keyword 按字面子串匹配。"""
    return (
        value.replace("\\", "\\\\")
        .replace("%", "\\%")
        .replace("_", "\\_")
    )


# 报告逻辑周期身份：与 uq_geo_report_period 唯一键一致的五列（project_id +
# report_type + period_start + period_end + template_code），加上 generation_no
# 才是完整版本键。format 不参与分区：历史 generation_no=1/pdf 与新的
# generation_no=2/html 必须归入同一版本链，用于 version_scope=latest 的窗口
# 归并与 is_latest 标记。
_REPORT_LOGICAL_IDENTITY = (
    GeoReport.project_id,
    GeoReport.report_type,
    GeoReport.period_start,
    GeoReport.period_end,
    GeoReport.template_code,
)


def list_project_reports(
    db: Session,
    project_id: int,
    *,
    page: int = 1,
    page_size: int = 20,
    report_type: str | None = None,
    template_code: str | None = None,
    status: str | None = None,
    start_at: datetime | None = None,
    end_at: datetime | None = None,
    keyword: str | None = None,
    version_scope: str = "all",
) -> tuple[list[GeoReport], int]:
    """分页查询项目报告中心。

    ``version_scope="latest"`` 时，先应用项目、删除状态与调用方筛选条件，
    再按逻辑周期身份（project_id + report_type + period_start + period_end +
    template_code）分区、generation_no 逆序选择第一条；分页 total 与 items 同口径。
    默认 ``all`` 保持全量既有语义（含历史 PDF 与新 HTML，各自保留真实格式与下载信息）。
    返回的每行带 ``_is_latest`` 瞬时标记（该逻辑周期内 generation_no 最大）。
    """
    conditions = [
        GeoReport.project_id == project_id,
        GeoReport.is_deleted.is_(False),
    ]
    if report_type:
        conditions.append(GeoReport.report_type == report_type)
    if template_code:
        conditions.append(GeoReport.template_code == template_code)
    if status:
        conditions.append(GeoReport.status == status)
    if keyword and keyword.strip():
        pattern = f"%{_escape_like_literal(keyword.strip())}%"
        conditions.append(GeoReport.file_name.ilike(pattern, escape="\\"))
    if start_at is not None or end_at is not None:
        # 传入时间边界 → 只看周期报告（period 字段非空），不把 single_run 当周期
        conditions.append(GeoReport.period_start.is_not(None))
        conditions.append(GeoReport.period_end.is_not(None))
        if start_at is not None:
            conditions.append(GeoReport.period_end > start_at)
        if end_at is not None:
            conditions.append(GeoReport.period_start < end_at)

    if version_scope == "latest":
        # 窗口函数：同逻辑周期内按 generation_no 逆序编号，只保留第一条
        row_num = (
            func.row_number()
            .over(
                partition_by=_REPORT_LOGICAL_IDENTITY,
                order_by=(GeoReport.generation_no.desc(), GeoReport.id.desc()),
            )
            .label("rn")
        )
        latest_sub = (
            select(GeoReport.id.label("report_id"), row_num)
            .where(*conditions)
            .subquery()
        )
        total = (
            db.scalar(
                select(func.count())
                .select_from(latest_sub)
                .where(latest_sub.c.rn == 1)
            )
            or 0
        )
        items = list(
            db.execute(
                select(GeoReport)
                .join(latest_sub, GeoReport.id == latest_sub.c.report_id)
                .where(latest_sub.c.rn == 1)
                .order_by(GeoReport.id.desc())
                .offset((page - 1) * page_size)
                .limit(page_size)
            )
            .scalars()
            .all()
        )
        for report in items:
            report._is_latest = True  # noqa: SLF001（序列化瞬时标记）
        return items, total

    total = db.scalar(select(func.count()).select_from(GeoReport).where(*conditions)) or 0
    # 同查询附加窗口列计算每行在其逻辑周期内的最大 generation_no，供 is_latest 标记
    max_generation = (
        func.max(GeoReport.generation_no)
        .over(partition_by=_REPORT_LOGICAL_IDENTITY)
        .label("max_generation")
    )
    rows = db.execute(
        select(GeoReport, max_generation)
        .where(*conditions)
        .order_by(GeoReport.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()
    items = []
    for report, max_generation_value in rows:
        report._is_latest = report.generation_no == max_generation_value  # noqa: SLF001
        items.append(report)
    return items, total


# 读取已完成报告文件的二进制内容。
# 历史本地报告（有 relative_storage_path）继续从本地读取；OSS-only 报告暂不支持下载。
def read_report_bytes(report: GeoReport, storage: ReportStorage | None = None) -> bytes:
    if report.status != "completed":
        raise BusinessException(message="报告尚未生成完成", code=40921, status_code=409)
    if not report.relative_storage_path:
        raise BusinessException(
            message="OSS 报告下载暂未支持", code=40922, status_code=409
        )
    storage = storage or _default_storage()
    return storage.read_bytes(report.relative_storage_path)

