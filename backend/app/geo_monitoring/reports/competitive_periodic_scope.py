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

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.geo_monitoring.models import MonitorRun
from app.geo_monitoring.reports.period import compute_previous_period
from app.geo_monitoring.services.observation_scope import (
    ObservationScopeRequest,
    resolve_observation_scope,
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
    )
