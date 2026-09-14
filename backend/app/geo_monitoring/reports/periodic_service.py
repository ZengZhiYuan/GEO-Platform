"""Shared periodic report creation service for subscription batch and manual API."""

from __future__ import annotations

import logging
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.exceptions import BusinessException
from app.geo_monitoring.reports.period import (
    PERIODIC_REPORT_TIMEZONE,
    PERIODIC_REPORT_TYPES,
    is_natural_period,
)
from app.geo_monitoring.reports.storage import GeoReport, is_stale_generating_report
from app.geo_monitoring.reports.template_registry import (
    COMPETITIVE_PERIODIC_V2,
    STRUCTURED,
    validate_template_for_report,
)
from app.geo_monitoring.services.analysis_scope import resolve_metric_scope
from app.geo_monitoring.services.tenant_access import stamp_tenant_fields

logger = logging.getLogger(__name__)

_ENQUEUE_FAILED_MESSAGE = "周期报告入队失败"
_QUARTER_LABELS = {1: "第一", 2: "第二", 3: "第三", 4: "第四"}
# 与 GeoReport.file_name = String(255) 对齐，避免长品牌名在生产库插入失败。
PERIODIC_FILE_NAME_MAX_LEN = 255
_PDF_EXTENSION = ".pdf"
# 强制再生来源不合格的统一业务错误码（HTTP 409），与冻结范围校验共用
_REGENERATION_SOURCE_ERROR_CODE = 40923
_REGENERATION_SOURCE_ERROR_STATUS = 409


@dataclass(frozen=True)
class PeriodicReportTriggerRequest:
    report_type: str
    period_start: datetime
    period_end: datetime
    enqueue: bool = True
    template_code: str = STRUCTURED
    # 勾选的 Prompt ID 列表（None = 默认全量）；随报告行快照保存，渲染时透传
    prompt_ids: tuple[int, ...] | None = None
    # 显式强制再生：为同一逻辑周期的最新已完成合格报告创建下一代版本
    force_regenerate: bool = False


@dataclass(frozen=True)
class PeriodicReportTriggerResult:
    project_id: int
    action: str
    report: GeoReport | None
    enqueue_failed: bool = False
    error_message: str | None = None
    # 强制再生创建新版本时，指向直接来源（前驱）报告 ID；无前驱时为 None
    source_report_id: int | None = None


def _fit_file_name(brand: str, period_suffix: str) -> str:
    """保留完整周期后缀，必要时截断品牌名前缀，保证总长不超过库字段上限。"""
    max_len = PERIODIC_FILE_NAME_MAX_LEN
    if len(period_suffix) >= max_len:
        return period_suffix[:max_len]
    brand_budget = max_len - len(period_suffix)
    return f"{brand[:brand_budget]}{period_suffix}"


def _ensure_pdf_extension(file_name: str) -> str:
    """为历史周期 PDF 文件名补齐扩展名，且不超过数据库字段上限。"""
    if file_name.lower().endswith(_PDF_EXTENSION):
        return file_name
    return f"{file_name[: PERIODIC_FILE_NAME_MAX_LEN - len(_PDF_EXTENSION)]}{_PDF_EXTENSION}"


def _period_suffix(
    report_type: str,
    local_start: datetime,
    *,
    suffix_text: str,
) -> str:
    """按周期类型生成统一周期后缀（“第 N 周 / M 月 / 第 Q 季度”）。"""
    if report_type == "weekly":
        iso_year, iso_week, _ = local_start.isocalendar()
        return f" {iso_year} 年第 {iso_week} 周{suffix_text}"
    if report_type == "monthly":
        return f" {local_start.year} 年 {local_start.month} 月{suffix_text}"
    if report_type == "quarterly":
        quarter = (local_start.month - 1) // 3 + 1
        return f" {local_start.year} 年{_QUARTER_LABELS[quarter]}季度{suffix_text}"
    if report_type == "yearly":
        return f" {local_start.year} 年全年{suffix_text}"
    raise BusinessException(message=f"非法周期类型: {report_type}", code=40060)


def periodic_file_name(
    report_type: str,
    period_start: datetime,
    period_end: datetime,
    *,
    brand_name: str,
    template_code: str = STRUCTURED,
) -> str:
    """按周期类型与模板生成报告展示名（写入 ``GeoReport.file_name``）。

    一期 ``structured`` 维持“综合监测分析报告”命名；二期
    ``competitive_periodic_v2`` 使用“品牌竞争分析报告”命名，互不覆盖。
    """
    brand = (brand_name or "").strip() or "未命名品牌"
    local_start = (
        period_start.astimezone(ZoneInfo(PERIODIC_REPORT_TIMEZONE))
        if period_start.tzinfo
        else period_start
    )
    if template_code == COMPETITIVE_PERIODIC_V2:
        return _fit_file_name(
            brand,
            _period_suffix(report_type, local_start, suffix_text="品牌竞争分析报告.pdf"),
        )
    return _fit_file_name(
        brand,
        _period_suffix(report_type, local_start, suffix_text="综合监测分析报告.pdf"),
    )


def _repair_existing_periodic_pdf_file_name(db: Session, report: GeoReport) -> None:
    """在重试旧失败周期 PDF 前持久化其缺失的扩展名。"""
    if report.format != "pdf":
        return
    repaired_name = _ensure_pdf_extension(report.file_name)
    if repaired_name == report.file_name:
        return
    report.file_name = repaired_name
    db.commit()


def _resolve_target_brand_name(db: Session, project_id: int) -> str:
    from app.geo_monitoring.models import Brand, MonitorProject

    target = db.execute(
        select(Brand).where(
            Brand.project_id == project_id,
            Brand.brand_type == "target",
            Brand.is_deleted.is_(False),
            Brand.status == "active",
        )
    ).scalars().first()
    if target is not None and target.brand_name and target.brand_name.strip():
        return target.brand_name.strip()
    project = db.get(MonitorProject, project_id)
    if project is not None and project.project_name and project.project_name.strip():
        return project.project_name.strip()
    return "未命名品牌"


def _has_valid_observations_for_prompts(
    db: Session,
    project_id: int,
    run_ids: tuple[int, ...],
    prompt_ids: tuple[int, ...],
) -> bool:
    """指定 Run 集合中、选中 Prompt 下的有效观测是否存在。"""
    from app.geo_monitoring.observation_models import Observation

    count = db.execute(
        select(func.count())
        .select_from(Observation)
        .where(
            Observation.project_id == project_id,
            Observation.run_id.in_(run_ids),
            Observation.prompt_id.in_(prompt_ids),
            Observation.is_valid.is_(True),
        )
    ).scalar()
    return (count or 0) > 0


def _build_creation_snapshot(
    db: Session,
    project_id: int,
    request: PeriodicReportTriggerRequest,
) -> dict | None:
    """建档时刻的数据范围快照：prompt_ids + 订阅封面配置。

    封面配置在渲染时只读本快照，不查可变订阅表，保证同一报告重跑结果稳定。
    """
    snapshot: dict = {}
    if request.prompt_ids:
        snapshot["prompt_ids"] = sorted(request.prompt_ids)
    if request.template_code == COMPETITIVE_PERIODIC_V2:
        from app.geo_monitoring.models import GeoReportTemplateSubscription

        subscription = db.execute(
            select(GeoReportTemplateSubscription).where(
                GeoReportTemplateSubscription.project_id == project_id,
                GeoReportTemplateSubscription.template_code == request.template_code,
                GeoReportTemplateSubscription.report_type == request.report_type,
                GeoReportTemplateSubscription.is_deleted.is_(False),
            )
        ).scalars().first()
        if subscription is not None:
            snapshot["subscription"] = {
                "location_label": subscription.location_label,
                "display_title": subscription.display_title,
                "display_subtitle": subscription.display_subtitle,
            }
    return snapshot or None


def _validate_period_request(request: PeriodicReportTriggerRequest) -> None:
    if request.report_type not in PERIODIC_REPORT_TYPES:
        raise BusinessException(message=f"非法周期类型: {request.report_type}", code=40060)
    if not is_natural_period(request.report_type, request.period_start, request.period_end):
        raise BusinessException(message="非法自然周期边界", code=40060)
    # 模板 × 类型/格式组合校验（二期拒绝 yearly / 非 PDF）
    validate_template_for_report(request.template_code, request.report_type, "pdf")


def _find_existing_report(
    db: Session,
    *,
    project_id: int,
    request: PeriodicReportTriggerRequest,
) -> GeoReport | None:
    """同逻辑周期下的报告（含软删除行，软删除仍是屏障）。

    按 ``generation_no DESC, id DESC`` 取最新版本：同一逻辑周期可并存多代，
    默认请求与强制再生一致基于最新版本做状态决策（含软删除行，软删除仍是屏障）。
    """
    return db.execute(
        select(GeoReport)
        .where(
            GeoReport.project_id == project_id,
            GeoReport.report_type == request.report_type,
            GeoReport.period_start == request.period_start,
            GeoReport.period_end == request.period_end,
            GeoReport.format == "pdf",
            GeoReport.template_code == request.template_code,
        )
        .order_by(GeoReport.generation_no.desc(), GeoReport.id.desc())
    ).scalars().first()


def _find_latest_report(
    db: Session,
    *,
    project_id: int,
    request: PeriodicReportTriggerRequest,
) -> GeoReport | None:
    """同逻辑周期下 generation_no 最大的记录（含软删除行，软删除仍是屏障）。

    与 ``_find_existing_report`` 一致（版本化后两者语义相同）；保留独立入口
    供强制再生路径显式调用与测试打桩。
    """
    return _find_existing_report(db, project_id=project_id, request=request)


def _versioned_file_name(base_name: str, generation_no: int) -> str:
    """第 2 代及后续版本在 .pdf 前追加“（第 N 版）”后缀，与第一代文件名区分。

    ``base_name`` 可能已被 ``_fit_file_name`` 截断到 255 字符；此处为版本后缀
    预留长度后再截断 stem，保证最终文件名不超 ``GeoReport.file_name`` 上限。
    """
    if generation_no <= 1:
        return base_name
    if base_name.lower().endswith(_PDF_EXTENSION):
        suffix = f"（第 {generation_no} 版）"
        budget = max(
            PERIODIC_FILE_NAME_MAX_LEN - len(_PDF_EXTENSION) - len(suffix), 0
        )
        stem = base_name[: -len(_PDF_EXTENSION)]
        return f"{stem[:budget]}{suffix}{_PDF_EXTENSION}"
    return base_name


def _validate_regeneration_source(db: Session, source: GeoReport) -> None:
    """校验来源报告是否具备强制再生资格；不合格抛 40923，绝不回退实时数据。

    只支持 completed 的 competitive_periodic_v2 weekly PDF，且必须携带完整
    schema v2 冻结数据范围（current/previous 双周期 Run 集合），快照元数据
    与报告逻辑周期一致。details 携带 report_id、scope_schema_version 与
    缺失/非法字段，不泄露 Run ID 与 LLM 审计内容。
    """
    if source.template_code != COMPETITIVE_PERIODIC_V2:
        raise BusinessException(
            message="仅支持 competitive_periodic_v2 模板报告的强制再生",
            code=_REGENERATION_SOURCE_ERROR_CODE,
            status_code=_REGENERATION_SOURCE_ERROR_STATUS,
        )
    if source.report_type != "weekly" or source.format != "pdf":
        raise BusinessException(
            message="仅支持 weekly PDF 报告的强制再生",
            code=_REGENERATION_SOURCE_ERROR_CODE,
            status_code=_REGENERATION_SOURCE_ERROR_STATUS,
        )
    if source.status != "completed":
        raise BusinessException(
            message="仅支持已完成报告的强制再生",
            code=_REGENERATION_SOURCE_ERROR_CODE,
            status_code=_REGENERATION_SOURCE_ERROR_STATUS,
        )
    from app.geo_monitoring.reports.competitive_periodic_scope import (
        validate_frozen_scope_snapshot,
    )

    try:
        validate_frozen_scope_snapshot(
            source.data_scope_snapshot,
            report_type=source.report_type,
            period_start=source.period_start,
            period_end=source.period_end,
        )
    except BusinessException as exc:
        if exc.code != _REGENERATION_SOURCE_ERROR_CODE:
            raise
        details = dict(exc.data or {})
        details.setdefault("report_id", source.id)
        if isinstance(source.data_scope_snapshot, dict):
            details.setdefault(
                "scope_schema_version",
                source.data_scope_snapshot.get("scope_schema_version"),
            )
        raise BusinessException(
            message=exc.message,
            code=_REGENERATION_SOURCE_ERROR_CODE,
            status_code=_REGENERATION_SOURCE_ERROR_STATUS,
            data=details,
        ) from exc

    _validate_regeneration_history_snapshot(source)


def _validate_regeneration_history_snapshot(source: GeoReport) -> None:
    """校验来源报告的 2.6 冻结快照；不合格一律 40923，不回退实时历史事实。

    历史已完成报告没有该快照，无法忠实补回原生成时刻的未删除作品集合与字段值，
    因此不能作为含 2.6 新模板的再生来源。details 只携带报告 ID、字段路径与稳定
    reason，绝不包含文章 URL、Prompt 文本或快照正文。
    """
    from app.geo_monitoring.reports.competitive_periodic_work_citation_history import (
        validate_work_citation_history_snapshot,
        work_citation_history_snapshot_error,
    )
    from app.geo_monitoring.reports.report_source_optimization import (
        canonical_json_hash,
    )

    if source.report_work_citation_history_snapshot is None:
        raise work_citation_history_snapshot_error(
            report_id=source.id,
            fields=["report_work_citation_history_snapshot"],
            reason="missing",
        )
    try:
        validated = validate_work_citation_history_snapshot(
            source.report_work_citation_history_snapshot,
            project_id=source.project_id,
            period_end=source.period_end,
        )
    except BusinessException as exc:
        if exc.code != _REGENERATION_SOURCE_ERROR_CODE:
            raise
        details = dict(exc.data or {})
        details.setdefault("report_id", source.id)
        raise BusinessException(
            message=exc.message,
            code=_REGENERATION_SOURCE_ERROR_CODE,
            status_code=_REGENERATION_SOURCE_ERROR_STATUS,
            data=details,
        ) from exc
    if canonical_json_hash(validated) != source.report_work_citation_history_hash:
        raise work_citation_history_snapshot_error(
            report_id=source.id,
            fields=["report_work_citation_history_hash"],
            reason="hash_mismatch",
        )


def _rebuild_child_snapshot(
    db: Session,
    project_id: int,
    source: GeoReport,
) -> dict | None:
    """强制再生子版本快照：保留冻结 Run/Prompt/平台/周期与比较元数据，
    按再生时点重新冻结当前品牌比较范围与指标定义指纹（schema v3）。

    不简单 deepcopy 整个来源快照；来源为 legacy v2 时不回填 v2 父记录，
    只在子版本写入 v3 字段。
    """
    if not isinstance(source.data_scope_snapshot, dict):
        return deepcopy(source.data_scope_snapshot)
    child = deepcopy(source.data_scope_snapshot)
    from app.geo_monitoring.reports.competitive_periodic_scope import (
        SCOPE_SCHEMA_VERSION,
    )
    from app.geo_monitoring.services.brand_scope import (
        serialize_brand_comparison_scope,
    )
    from app.geo_monitoring.services.observation_scope import (
        ObservationScopeRequest,
        attach_brand_comparison_scope,
        resolve_observation_scope,
    )

    child["scope_schema_version"] = SCOPE_SCHEMA_VERSION
    prompt_ids = child.get("prompt_ids")
    scope = resolve_observation_scope(
        db,
        ObservationScopeRequest(
            project_id=project_id,
            start_at=source.period_start,
            end_at=source.period_end,
            end_exclusive=True,
            prompt_ids=tuple(prompt_ids) if prompt_ids else None,
        ),
    )
    scope = attach_brand_comparison_scope(db, scope)
    if scope.brand_comparison_scope is not None:
        child["brand_comparison_scope"] = serialize_brand_comparison_scope(
            scope.brand_comparison_scope
        )
        child["metric_definition_fingerprint"] = scope.metric_definition_fingerprint
    return child


def _create_child_generation(
    db: Session,
    project_id: int,
    request: PeriodicReportTriggerRequest,
    source: GeoReport,
) -> tuple[GeoReport, bool]:
    """基于合格来源创建下一代版本：复制冻结 Run/Prompt/平台范围与 LLM 审计，
    按再生时点重新冻结当前品牌比较范围（schema v3），不触碰前驱。

    新版本 generation_no = 前驱 + 1，supersedes_report_id 指向前驱；冻结
    Run/Prompt/平台/周期与比较元数据沿用来源，品牌比较范围与指标定义指纹
    重新解析；报告 LLM 审计字段全部深拷贝（禁止共享可变对象），文件名追加
    版本后缀，与旧文件 OSS 对象互不覆盖。返回 (报告行, 是否因并发唯一键
    冲突回读合并了既有版本)。
    """
    next_no = (source.generation_no or 1) + 1
    report = GeoReport(
        project_id=project_id,
        run_id=None,
        status="pending",
        format="pdf",
        file_name=_versioned_file_name(
            periodic_file_name(
                request.report_type,
                request.period_start,
                request.period_end,
                brand_name=_resolve_target_brand_name(db, project_id),
                template_code=source.template_code,
            ),
            next_no,
        ),
        relative_storage_path=None,
        report_type=source.report_type,
        template_code=source.template_code,
        period_start=source.period_start,
        period_end=source.period_end,
        generation_no=next_no,
        supersedes_report_id=source.id,
        data_scope_snapshot=_rebuild_child_snapshot(db, project_id, source),
        data_completeness=source.data_completeness,
        # 2.6 历史引用冻结快照：深拷贝来源（禁止共享可变对象），Worker 只读副本；
        # 来源快照缺失或非法时由 _validate_regeneration_source 在 db.add 之前拒绝。
        report_work_citation_history_snapshot=deepcopy(
            source.report_work_citation_history_snapshot
        ),
        report_work_citation_history_hash=source.report_work_citation_history_hash,
        # 报告 LLM 审计复用：Worker 不得再次调用报告 LLM
        report_llm_input_snapshot=deepcopy(source.report_llm_input_snapshot),
        report_llm_input_hash=source.report_llm_input_hash,
        report_llm_schema_version=source.report_llm_schema_version,
        report_llm_result_json=deepcopy(source.report_llm_result_json),
        report_llm_model=source.report_llm_model,
        report_llm_generated_at=source.report_llm_generated_at,
    )
    stamp_tenant_fields(report)
    db.add(report)
    try:
        db.commit()
    except IntegrityError:
        # 并发强制请求已创建同 generation_no 的下一代：回滚并重新读取最新版本。
        # 由上层按最新版本状态决策：非终态合并复用，completed 则以其为来源再
        # 生成（受控状态机行为，不把数据库唯一冲突直接抛成 500）。
        db.rollback()
        latest_after_race = _find_latest_report(
            db, project_id=project_id, request=request
        )
        if latest_after_race is None:
            raise
        return latest_after_race, True
    db.refresh(report)
    return report, False


def _lock_report_for_update(db: Session, report_id: int) -> GeoReport | None:
    """对最新版本行加锁重读，串行化并发强制请求的决策（PostgreSQL 生效）。

    SQLite 测试库忽略 ``FOR UPDATE``（无行锁语义），由数据库唯一键兜底。
    """
    return db.execute(
        select(GeoReport).where(GeoReport.id == report_id).with_for_update()
    ).scalars().first()


def _resolve_latest_state(
    db: Session,
    project_id: int,
    request: PeriodicReportTriggerRequest,
    latest: GeoReport,
    *,
    dispatch_report: Callable[[int], None],
) -> PeriodicReportTriggerResult:
    """非 completed 最新版本的状态处理：软删除屏障 / generating 合并 / 失败重试。"""
    if latest.is_deleted:
        # 最新版本已软删除：延续既有软删除屏障，不复活、不新建
        return PeriodicReportTriggerResult(project_id, "deleted", None)
    if latest.status == "generating" and not is_stale_generating_report(latest):
        return PeriodicReportTriggerResult(project_id, "generating", latest)
    # pending / failed / 超时 generating：复用原记录并按 enqueue 决定重试
    _repair_existing_periodic_pdf_file_name(db, latest)
    enqueue_failed, error_message = _dispatch_if_requested(
        db, latest, request=request, dispatch_report=dispatch_report
    )
    return PeriodicReportTriggerResult(
        project_id,
        "reused",
        latest,
        enqueue_failed=enqueue_failed,
        error_message=error_message,
    )


# 并发冲突下以最新 completed 版本为来源再生成的循环上限（防活锁）
_MAX_REGENERATION_RETRIES = 3


def _trigger_force_regenerated(
    db: Session,
    project_id: int,
    request: PeriodicReportTriggerRequest,
    *,
    dispatch_report: Callable[[int], None],
) -> PeriodicReportTriggerResult:
    """强制再生状态机：只从最新已完成合格版本派生下一代。

    并发控制：completed 分支对最新版本行加锁并重读（PostgreSQL 行锁串行决策），
    数据库唯一键是最终裁决；唯一键冲突后重新读取最新版本——非终态则合并复用，
    completed 则以该版本为来源受控再生成（不抛 500），循环上限防活锁。
    """
    for _attempt in range(_MAX_REGENERATION_RETRIES):
        latest = _find_latest_report(db, project_id=project_id, request=request)
        if latest is None:
            # 无任何历史记录：与普通首次创建完全一致
            return _trigger_default_flow(
                db, project_id, request, dispatch_report=dispatch_report
            )
        if latest.status != "completed":
            return _resolve_latest_state(
                db, project_id, request, latest, dispatch_report=dispatch_report
            )
        # completed：行锁内重读，锁内状态为准（并发请求可能已推进最新版本）
        locked = _lock_report_for_update(db, latest.id)
        if locked is None or locked.is_deleted:
            return PeriodicReportTriggerResult(project_id, "deleted", None)
        if locked.status != "completed":
            return _resolve_latest_state(
                db, project_id, request, locked, dispatch_report=dispatch_report
            )
        _validate_regeneration_source(db, locked)
        new_report, merged = _create_child_generation(
            db, project_id, request, source=locked
        )
        if not merged:
            enqueue_failed, error_message = _dispatch_if_requested(
                db, new_report, request=request, dispatch_report=dispatch_report
            )
            return PeriodicReportTriggerResult(
                project_id,
                "regenerated",
                new_report,
                enqueue_failed=enqueue_failed,
                error_message=error_message,
                source_report_id=locked.id,
            )
        # 唯一键冲突：并发请求已创建同 generation_no 版本
        if not new_report.is_deleted and new_report.status != "completed":
            # 非终态 → 合并复用该版本
            enqueue_failed, error_message = _dispatch_if_requested(
                db, new_report, request=request, dispatch_report=dispatch_report
            )
            return PeriodicReportTriggerResult(
                project_id,
                "reused",
                new_report,
                enqueue_failed=enqueue_failed,
                error_message=error_message,
            )
        # 并发版本已完成 → 以最新 completed 版本为来源受控再生成
        continue
    raise BusinessException(
        message="强制再生并发冲突，请稍后重试",
        code=_REGENERATION_SOURCE_ERROR_CODE,
        status_code=_REGENERATION_SOURCE_ERROR_STATUS,
    )


def _dispatch_if_requested(
    db: Session,
    report: GeoReport,
    *,
    request: PeriodicReportTriggerRequest,
    dispatch_report: Callable[[int], None],
) -> tuple[bool, str | None]:
    if not request.enqueue:
        return False, None
    try:
        dispatch_report(report.id)
    except Exception:  # noqa: BLE001
        # 客户端只回固定文案；异常细节仅写服务端日志，避免泄露内部地址/连接信息。
        logger.exception(
            "periodic enqueue failed report_id=%s", report.id
        )
        report.status = "failed"
        report.error_message = _ENQUEUE_FAILED_MESSAGE
        db.commit()
        return True, _ENQUEUE_FAILED_MESSAGE
    return False, None


def trigger_periodic_report_for_project(
    db: Session,
    project_id: int,
    request: PeriodicReportTriggerRequest,
    *,
    dispatch_report: Callable[[int], None],
) -> PeriodicReportTriggerResult:
    _validate_period_request(request)
    if request.force_regenerate:
        return _trigger_force_regenerated(
            db, project_id, request, dispatch_report=dispatch_report
        )
    return _trigger_default_flow(
        db, project_id, request, dispatch_report=dispatch_report
    )


def _trigger_default_flow(
    db: Session,
    project_id: int,
    request: PeriodicReportTriggerRequest,
    *,
    dispatch_report: Callable[[int], None],
) -> PeriodicReportTriggerResult:
    existing = _find_existing_report(db, project_id=project_id, request=request)
    if existing is not None:
        if existing.is_deleted:
            return PeriodicReportTriggerResult(project_id, "deleted", None)
        if existing.status == "completed":
            return PeriodicReportTriggerResult(project_id, "completed", existing)
        if existing.status == "generating" and not is_stale_generating_report(existing):
            return PeriodicReportTriggerResult(project_id, "generating", existing)
        _repair_existing_periodic_pdf_file_name(db, existing)
        enqueue_failed, error_message = _dispatch_if_requested(
            db, existing, request=request, dispatch_report=dispatch_report
        )
        return PeriodicReportTriggerResult(
            project_id,
            "reused",
            existing,
            enqueue_failed=enqueue_failed,
            error_message=error_message,
        )

    scope = resolve_metric_scope(
        db,
        project_id,
        run_id=None,
        start_at=request.period_start,
        end_at=request.period_end,
        end_exclusive=True,
    )
    if not scope.run_ids or scope.anchor_run_id is None:
        return PeriodicReportTriggerResult(project_id, "no_data", None)
    # 预检与渲染同口径：勾选的 Prompt 范围内无有效观测 → no_data 跳过，不建档投递。
    # scope 层 prompt_ids 只参与指纹、不裁剪 run 集合，必须按观测表额外校验。
    if request.prompt_ids and not _has_valid_observations_for_prompts(
        db, project_id, scope.run_ids, request.prompt_ids
    ):
        return PeriodicReportTriggerResult(project_id, "no_data", None)

    report = GeoReport(
        project_id=project_id,
        run_id=None,
        status="pending",
        format="pdf",
        file_name=periodic_file_name(
            request.report_type,
            request.period_start,
            request.period_end,
            brand_name=_resolve_target_brand_name(db, project_id),
            template_code=request.template_code,
        ),
        relative_storage_path=None,
        report_type=request.report_type,
        template_code=request.template_code,
        period_start=request.period_start,
        period_end=request.period_end,
        # 建档时快照：勾选 Prompt 范围 + 订阅封面配置（排队/重试期间订阅变更不影响本报告）
        data_scope_snapshot=_build_creation_snapshot(db, project_id, request),
    )
    stamp_tenant_fields(report)
    db.add(report)
    try:
        db.commit()
    except Exception:  # noqa: BLE001
        db.rollback()
        existing_after_race = _find_existing_report(
            db, project_id=project_id, request=request
        )
        if (
            existing_after_race is not None
            and not existing_after_race.is_deleted
            and existing_after_race.status != "completed"
        ):
            enqueue_failed, error_message = _dispatch_if_requested(
                db,
                existing_after_race,
                request=request,
                dispatch_report=dispatch_report,
            )
            return PeriodicReportTriggerResult(
                project_id,
                "reused",
                existing_after_race,
                enqueue_failed=enqueue_failed,
                error_message=error_message,
            )
        raise
    db.refresh(report)
    enqueue_failed, error_message = _dispatch_if_requested(
        db, report, request=request, dispatch_report=dispatch_report
    )
    return PeriodicReportTriggerResult(
        project_id,
        "created",
        report,
        enqueue_failed=enqueue_failed,
        error_message=error_message,
    )


