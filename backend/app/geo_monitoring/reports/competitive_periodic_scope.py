"""二期竞争周期报告：跨期只读 scope 适配与可比性判断。

二期 context 直接复用现有 ``resolve_observation_scope``（与一期周期报告同源，
``end_exclusive=True`` 兼容 cohort 语义），本模块只做两件事：

1. 把当前周期与紧邻上期的 eligible Run 汇总为可比性要素（Prompt 集版本、
   Prompt 范围、平台端点集合、分析完整度）；
2. 依据设计稿 §5.2 的五条件给出稳定 reason code 的 ``ScopeComparison``。

指标计算仍由 metric_engine / brand_ranking_engine 等在统一 scope 上执行，
本模块不计算任何指标，也不新增 Top10 或平行排名聚合。
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import BusinessException
from app.geo_monitoring.models import MonitorRun
from app.geo_monitoring.reports.period import compute_previous_period
from app.geo_monitoring.reports.template_registry import COMPETITIVE_PERIODIC_V2
from app.geo_monitoring.services.brand_scope import (
    BrandComparisonScope,
    parse_brand_comparison_scope,
)
from app.geo_monitoring.services.observation_scope import (
    FROZEN_SCOPE_UNAVAILABLE_CODE,
    ObservationScopeRequest,
    attach_brand_comparison_scope,
    resolve_frozen_observation_scope,
    resolve_observation_scope,
)

# 二期 data_scope_snapshot 冻结范围 schema 版本：
# 2 = 含 current/previous 双周期 Run 集合（legacy，强制再生允许作源）
# 3 = 追加 metric_definition_fingerprint 与冻结 brand_comparison_scope
SCOPE_SCHEMA_VERSION = 3
_SUPPORTED_SCHEMA_VERSIONS = frozenset({2, 3})
_FROZEN_SCOPE_UNAVAILABLE_MESSAGE = (
    "该历史报告没有可用于强制再生的完整冻结数据范围"
)

@dataclass(frozen=True)
class PeriodRunSummary:
    """某一自然周期内 eligible Run 的可比性要素摘要（不含原始数据）。"""

    run_ids: tuple[int, ...]
    prompt_set_ids: frozenset[int]
    prompt_set_versions: frozenset[str]
    platform_codes: frozenset[str]
    analysis_complete: bool  # 全部 run 的 analysis_status 均为已完成/部分成功


@dataclass(frozen=True)
class ScopeComparison:
    """跨期可比性结论；不可比时必须带稳定 reason code 与用户可读原因。"""

    comparable: bool
    reason_code: str | None
    reason_text: str | None


@dataclass(frozen=True)
class CompetitiveScopeSnapshot:
    """当前周期 + 紧邻上期的 scope 摘要与可比性结论。

    ``current_scope`` / ``previous_scope`` 保留可复用的 ObservationScope 对象，
    供 metric_engine / brand_ranking_engine 等在统一 scope 上计算指标。
    """

    report_type: str
    period_start: datetime
    period_end: datetime
    previous_start: datetime
    previous_end: datetime
    current: PeriodRunSummary | None
    previous: PeriodRunSummary | None
    current_scope: object | None
    previous_scope: object | None
    comparison: ScopeComparison
    # 当前 + 紧邻上期合并窗口 scope（趋势复用）；冻结路径显式提供，
    # 实时路径为 None 时由 _trend_section 自行解析
    combined_scope: object | None = None
    # 建档时冻结的品牌比较范围与指标定义指纹；legacy v2 快照为 None
    brand_comparison_scope: BrandComparisonScope | None = None
    metric_definition_fingerprint: str | None = None


def _summarize_period_runs(
    db: Session,
    scope,
) -> PeriodRunSummary | None:
    """把 ObservationScope 汇总为可比性要素；无 eligible Run 时返回 None。"""
    if scope is None or not scope.eligible.run_ids or scope.eligible.anchor_run_id is None:
        return None
    runs = list(
        db.execute(
            select(MonitorRun).where(MonitorRun.id.in_(scope.eligible.run_ids))
        )
        .scalars()
        .all()
    )
    if not runs:
        return None
    return PeriodRunSummary(
        run_ids=tuple(run.id for run in runs),
        prompt_set_ids=frozenset(run.prompt_set_id for run in runs),
        prompt_set_versions=frozenset(run.prompt_set_version for run in runs),
        platform_codes=frozenset(
            code for run in runs for code in (run.platform_codes or [])
        ),
        # 完整度口径：全部 run 为 completed 才算完整；partial_success 视为部分覆盖
        analysis_complete=all(run.analysis_status == "completed" for run in runs),
    )


def _completeness_comparable(
    current_status: str | None, previous_status: str | None
) -> bool:
    """数据完整度：均 complete 或均 partial（可接受的部分覆盖）才可比。"""
    if current_status == previous_status:
        return current_status in {"complete", "partial"}
    return False


def evaluate_scope_comparability(
    current: PeriodRunSummary | None,
    previous: PeriodRunSummary | None,
    *,
    current_data_status: str | None = None,
    previous_data_status: str | None = None,
) -> ScopeComparison:
    """按设计稿 §5.2 五条件判断两期是否可比，输出稳定 reason code。

    ``current_data_status`` / ``previous_data_status`` 为数据完整度（complete /
    partial / unavailable），由调用方（context 构建器）在拿到 MetricQuality 后传入；
    缺省（None）时不做完整度判定，保持 scope 层判断的单一职责。
    """
    if current is None:
        return ScopeComparison(False, "no_current_data", "当前周期无有效观测数据")
    if previous is None:
        return ScopeComparison(False, "no_previous_data", "上期无有效观测数据")
    if current.prompt_set_versions != previous.prompt_set_versions:
        return ScopeComparison(
            False, "prompt_set_version_changed", "两期 Prompt 集版本不一致，无法环比"
        )
    if current.prompt_set_ids != previous.prompt_set_ids:
        return ScopeComparison(
            False, "prompt_set_changed", "两期 Prompt 范围不一致，无法环比"
        )
    if current.platform_codes != previous.platform_codes:
        return ScopeComparison(
            False, "platform_endpoints_changed", "两期平台端点集合不一致，无法环比"
        )
    if current.analysis_complete != previous.analysis_complete:
        return ScopeComparison(
            False, "data_completeness_changed", "两期数据完整度不一致，无法环比"
        )
    if current_data_status is not None or previous_data_status is not None:
        if not _completeness_comparable(current_data_status, previous_data_status):
            return ScopeComparison(
                False, "data_completeness_changed", "两期数据完整度不一致，无法环比"
            )
    return ScopeComparison(True, None, None)


def build_competitive_scope_snapshot(
    db: Session,
    project_id: int,
    report_type: str,
    period_start: datetime,
    period_end: datetime,
    *,
    prompt_ids: tuple[int, ...] | None = None,
) -> CompetitiveScopeSnapshot:
    """构建当前周期 + 紧邻上期的 scope 快照与可比性结论。

    直接复用 ``resolve_observation_scope``（``end_exclusive=True``，与一期周期
    报告同源）；对比周期由 ``compute_previous_period`` 计算。
    ``prompt_ids`` 非空时仅统计勾选的问题（默认 None = 全量，与一期一致）。
    """
    previous_start, previous_end = compute_previous_period(report_type, period_start)
    current_scope = resolve_observation_scope(
        db,
        ObservationScopeRequest(
            project_id=project_id,
            start_at=period_start,
            end_at=period_end,
            end_exclusive=True,
            prompt_ids=prompt_ids,
        ),
    )
    previous_scope = resolve_observation_scope(
        db,
        ObservationScopeRequest(
            project_id=project_id,
            start_at=previous_start,
            end_at=previous_end,
            end_exclusive=True,
            prompt_ids=prompt_ids,
        ),
    )
    # 建档时刻冻结当前生效的品牌比较范围：同一报告记录重试复用该冻结集合
    current_scope = attach_brand_comparison_scope(db, current_scope)
    previous_scope = attach_brand_comparison_scope(
        db, previous_scope, frozen_scope=current_scope.brand_comparison_scope
    )
    current = _summarize_period_runs(db, current_scope)
    previous = _summarize_period_runs(db, previous_scope)
    comparison = evaluate_scope_comparability(current, previous)
    return CompetitiveScopeSnapshot(
        report_type=report_type,
        period_start=period_start,
        period_end=period_end,
        previous_start=previous_start,
        previous_end=previous_end,
        current=current,
        previous=previous,
        current_scope=current_scope if current is not None else None,
        previous_scope=previous_scope if previous is not None else None,
        comparison=comparison,
        brand_comparison_scope=current_scope.brand_comparison_scope,
        metric_definition_fingerprint=current_scope.metric_definition_fingerprint,
    )


def _frozen_scope_error(*, fields: list[str], reason: str) -> BusinessException:
    """冻结数据范围不合格的统一 40923 领域错误（不泄露 Run ID / 审计内容）。"""
    return BusinessException(
        message=_FROZEN_SCOPE_UNAVAILABLE_MESSAGE,
        code=FROZEN_SCOPE_UNAVAILABLE_CODE,
        status_code=409,
        data={"fields": fields, "reason": reason},
    )


def _parse_snapshot_datetime(value: Any, field: str) -> datetime:
    if not isinstance(value, str):
        raise _frozen_scope_error(fields=[field], reason="not_a_iso_datetime")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        raise _frozen_scope_error(fields=[field], reason="not_a_iso_datetime")
    if parsed.tzinfo is None:
        # 快照统一按 UTC aware 存储；naive 视为 UTC（与数据库 store 约定一致）
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _as_utc_instant(value: datetime) -> datetime:
    """统一为 UTC aware 时刻；naive 按 UTC store 约定解释。"""
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _snapshot_instant_matches(value: datetime, expected: datetime) -> bool:
    if expected.tzinfo is None:
        # SQLite 测试库不保留 tzinfo：读回的 naive 值等于写入时的墙钟值，
        # 与快照 iso 的墙钟部分比较（生产 timestamptz 恒为 aware，不走此分支）。
        return value.replace(tzinfo=None) == expected
    return _as_utc_instant(value) == _as_utc_instant(expected)


def _run_ids_or_error(part: Any, field: str) -> list[int]:
    if not isinstance(part, dict):
        raise _frozen_scope_error(fields=[field], reason="missing_or_not_a_dict")
    run_ids = part.get("run_ids")
    if not isinstance(run_ids, list) or not all(
        isinstance(item, int) and not isinstance(item, bool) for item in run_ids
    ):
        raise _frozen_scope_error(
            fields=[f"{field}.run_ids"], reason="missing_or_not_int_list"
        )
    return run_ids


def _comparison_from_snapshot(
    data_scope_snapshot: dict[str, Any],
) -> ScopeComparison:
    """从冻结快照直接重建可比性结论（不按运行时元数据重算）。

    校验 ``comparison`` 结构：必须为 dict 且 ``comparable`` 为 bool；
    缺失/非法时抛 40923，不得静默回退实时计算。
    """
    part = data_scope_snapshot.get("comparison")
    if not isinstance(part, dict):
        raise _frozen_scope_error(fields=["comparison"], reason="missing_or_not_a_dict")
    comparable = part.get("comparable")
    if not isinstance(comparable, bool):
        raise _frozen_scope_error(
            fields=["comparison.comparable"], reason="not_a_bool"
        )
    return ScopeComparison(
        comparable=comparable,
        reason_code=part.get("reason_code"),
        reason_text=part.get("reason_text"),
    )


def _apply_stored_completeness(
    summary: PeriodRunSummary | None,
    part: Any,
    field: str,
) -> PeriodRunSummary | None:
    """数据完整度取自冻结快照（complete/partial），而非运行时的 analysis_status。"""
    if summary is None:
        return summary
    stored = part.get("data_completeness") if isinstance(part, dict) else None
    if stored not in {"complete", "partial"}:
        return summary
    return replace(summary, analysis_complete=(stored == "complete"))


def validate_frozen_scope_snapshot(
    data_scope_snapshot: dict[str, Any] | None,
    *,
    report_type: str,
    period_start: datetime,
    period_end: datetime,
) -> dict[str, Any]:
    """校验来源报告的冻结快照满足强制再生资格；不合格抛出 40923。

    校验 scope_schema_version=2、模板为 competitive_periodic_v2、current/previous
    双周期 Run 集合存在且为 int 数组、快照元数据与报告逻辑周期一致。
    返回原快照 dict，供后续深拷贝复用。
    """
    if not isinstance(data_scope_snapshot, dict):
        raise _frozen_scope_error(
            fields=["data_scope_snapshot"], reason="missing_or_not_a_dict"
        )
    if (
        data_scope_snapshot.get("scope_schema_version")
        not in _SUPPORTED_SCHEMA_VERSIONS
    ):
        raise _frozen_scope_error(
            fields=["scope_schema_version"], reason="unsupported_schema_version"
        )
    if data_scope_snapshot.get("template_code") != COMPETITIVE_PERIODIC_V2:
        raise _frozen_scope_error(fields=["template_code"], reason="unsupported_template")
    if data_scope_snapshot.get("report_type") != report_type:
        raise _frozen_scope_error(fields=["report_type"], reason="metadata_mismatch")
    start = _parse_snapshot_datetime(
        data_scope_snapshot.get("period_start"), "period_start"
    )
    end = _parse_snapshot_datetime(data_scope_snapshot.get("period_end"), "period_end")
    if not (
        _snapshot_instant_matches(start, period_start)
        and _snapshot_instant_matches(end, period_end)
    ):
        raise _frozen_scope_error(
            fields=["period_start", "period_end"], reason="metadata_mismatch"
        )
    current_run_ids = _run_ids_or_error(data_scope_snapshot.get("current"), "current")
    _run_ids_or_error(data_scope_snapshot.get("previous"), "previous")
    if not current_run_ids:
        raise _frozen_scope_error(
            fields=["current.run_ids"], reason="empty_current_run_ids"
        )
    return data_scope_snapshot


def build_competitive_scope_snapshot_from_frozen(
    db: Session,
    *,
    project_id: int,
    data_scope_snapshot: dict[str, Any],
) -> CompetitiveScopeSnapshot:
    """从 schema v2 冻结快照重建跨期 scope（强制再生专用）。

    当前/上期/合并窗口均只使用冻结 Run ID（``resolve_frozen_observation_scope``），
    不触发实时 cohort 解析；数据完整度取自快照而非运行时的 analysis_status。
    空 previous.run_ids 是明确的无对比样本范围，不回退查找实时上期。
    """
    if not isinstance(data_scope_snapshot, dict):
        raise _frozen_scope_error(
            fields=["data_scope_snapshot"], reason="missing_or_not_a_dict"
        )
    if (
        data_scope_snapshot.get("scope_schema_version")
        not in _SUPPORTED_SCHEMA_VERSIONS
    ):
        raise _frozen_scope_error(
            fields=["scope_schema_version"], reason="unsupported_schema_version"
        )
    if data_scope_snapshot.get("template_code") != COMPETITIVE_PERIODIC_V2:
        raise _frozen_scope_error(fields=["template_code"], reason="unsupported_template")
    report_type = data_scope_snapshot.get("report_type")
    if report_type not in ("weekly", "monthly", "quarterly", "yearly"):
        raise _frozen_scope_error(fields=["report_type"], reason="invalid_report_type")
    period_start = _parse_snapshot_datetime(
        data_scope_snapshot.get("period_start"), "period_start"
    )
    period_end = _parse_snapshot_datetime(
        data_scope_snapshot.get("period_end"), "period_end"
    )
    current_part = data_scope_snapshot.get("current")
    previous_part = data_scope_snapshot.get("previous")
    current_run_ids = _run_ids_or_error(current_part, "current")
    previous_run_ids = _run_ids_or_error(previous_part, "previous")
    if not current_run_ids:
        raise _frozen_scope_error(
            fields=["current.run_ids"], reason="empty_current_run_ids"
        )
    prompt_ids = data_scope_snapshot.get("prompt_ids")
    if prompt_ids is not None and not isinstance(prompt_ids, list):
        raise _frozen_scope_error(fields=["prompt_ids"], reason="not_a_list")
    platform_codes = data_scope_snapshot.get("platform_codes")
    if platform_codes is not None and not isinstance(platform_codes, list):
        raise _frozen_scope_error(fields=["platform_codes"], reason="not_a_list")
    # v3：必须携带可解析的冻结品牌比较范围；缺失/非法安全失败，不查实时配置补齐。
    # v2 legacy：无冻结竞品集合，按当前生效范围解析（不得把 v2 误称为已冻结集合）。
    schema_version = data_scope_snapshot.get("scope_schema_version")
    frozen_brand_scope: BrandComparisonScope | None = None
    stored_metric_fingerprint = data_scope_snapshot.get(
        "metric_definition_fingerprint"
    )
    if schema_version == SCOPE_SCHEMA_VERSION:
        brand_payload = data_scope_snapshot.get("brand_comparison_scope")
        if not isinstance(brand_payload, dict):
            raise _frozen_scope_error(
                fields=["brand_comparison_scope"], reason="missing_or_not_a_dict"
            )
        try:
            frozen_brand_scope = parse_brand_comparison_scope(brand_payload)
        except ValueError:
            raise _frozen_scope_error(
                fields=["brand_comparison_scope"], reason="invalid_brand_scope"
            )
    previous_start, previous_end = compute_previous_period(report_type, period_start)
    current_scope = resolve_frozen_observation_scope(
        db,
        project_id=project_id,
        run_ids=current_run_ids,
        prompt_ids=prompt_ids,
        platform_codes=platform_codes,
    )
    current_scope = attach_brand_comparison_scope(
        db, current_scope, frozen_scope=frozen_brand_scope
    )
    current = _summarize_period_runs(db, current_scope)
    current = _apply_stored_completeness(current, current_part, "current")
    previous = None
    previous_scope = None
    if previous_run_ids:
        previous_scope = resolve_frozen_observation_scope(
            db,
            project_id=project_id,
            run_ids=previous_run_ids,
            prompt_ids=prompt_ids,
            platform_codes=platform_codes,
        )
        previous_scope = attach_brand_comparison_scope(
            db, previous_scope, frozen_scope=frozen_brand_scope
        )
        previous = _summarize_period_runs(db, previous_scope)
        previous = _apply_stored_completeness(previous, previous_part, "previous")
    combined_run_ids = [*current_run_ids]
    for run_id in previous_run_ids:
        if run_id not in combined_run_ids:
            combined_run_ids.append(run_id)
    combined_scope = None
    if combined_run_ids:
        combined_scope = resolve_frozen_observation_scope(
            db,
            project_id=project_id,
            run_ids=combined_run_ids,
            prompt_ids=prompt_ids,
            platform_codes=platform_codes,
        )
        combined_scope = attach_brand_comparison_scope(
            db, combined_scope, frozen_scope=frozen_brand_scope
        )
    # 冻结路径直接复用快照持久化的 comparison 结论，不按运行时 Run 元数据重算
    comparison = _comparison_from_snapshot(data_scope_snapshot)
    return CompetitiveScopeSnapshot(
        report_type=report_type,
        period_start=period_start,
        period_end=period_end,
        previous_start=previous_start,
        previous_end=previous_end,
        current=current,
        previous=previous,
        current_scope=current_scope if current is not None else None,
        previous_scope=previous_scope if previous is not None else None,
        comparison=comparison,
        combined_scope=combined_scope,
        brand_comparison_scope=current_scope.brand_comparison_scope,
        metric_definition_fingerprint=(
            stored_metric_fingerprint
            or current_scope.metric_definition_fingerprint
        ),
    )
