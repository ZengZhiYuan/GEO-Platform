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
from datetime import date, datetime, time, timezone
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import BusinessException
from app.geo_monitoring.models import AIPlatform, CoreKeyword, MonitorRun, Prompt
from app.geo_monitoring.observation_models import Observation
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
# 4 = force 请求受理时物化的 fresh 周期范围（scope_origin/scope_materialized +
#     趋势筛选维度），Worker 只消费本行冻结范围，不再实时重选 Run
SCOPE_SCHEMA_VERSION = 3
FRESH_SCOPE_SCHEMA_VERSION = 4
FRESH_SCOPE_ORIGIN = "fresh_period_request"
_SUPPORTED_SCHEMA_VERSIONS = frozenset({2, 3, FRESH_SCOPE_SCHEMA_VERSION})
_FROZEN_SCOPE_UNAVAILABLE_MESSAGE = (
    "该历史报告没有可用于强制再生的完整冻结数据范围"
)
# fresh 快照只服务二期周报（模板注册表当前仅允许 competitive_periodic_v2 + weekly）；
# 若注册表放宽报告类型，需同步在此登记新的周期类型
_FRESH_SCOPE_REPORT_TYPE = "weekly"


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


def _fresh_scope_observation_prompt_ids(
    db: Session, *, project_id: int, run_ids: tuple[int, ...]
) -> tuple[int, ...]:
    """冻结 Run 集合内实际有有效观测的 Prompt ID（有序去重）。"""
    if not run_ids:
        return ()
    rows = db.execute(
        select(Observation.prompt_id)
        .where(
            Observation.project_id == project_id,
            Observation.run_id.in_(run_ids),
            Observation.is_valid.is_(True),
        )
        .distinct()
    ).scalars().all()
    return tuple(sorted({int(prompt_id) for prompt_id in rows if prompt_id}))


def _fresh_scope_core_keywords(
    db: Session, *, prompt_ids: tuple[int, ...]
) -> list[dict[str, Any]]:
    """按核心词归组当前报告基础 Prompt 范围（无核心词的问题归入“未归类”）。

    只保留实际存在观测的 Prompt 所属核心词；Prompt 域与指标口径一致（仅排除已删除
    Prompt，不因后续 enable/disable 改写历史分组）；输出按 core_keyword_id 升序、
    prompt_ids 去重升序，保证快照序列化稳定。
    """
    if not prompt_ids:
        return []
    rows = db.execute(
        select(CoreKeyword.id, CoreKeyword.keyword, Prompt.id)
        .join(Prompt, Prompt.core_keyword_id == CoreKeyword.id)
        .where(
            Prompt.id.in_(prompt_ids),
            Prompt.is_deleted.is_(False),
            CoreKeyword.is_deleted.is_(False),
        )
        .order_by(CoreKeyword.id.asc(), Prompt.id.asc())
    ).all()
    grouped: dict[int, dict[str, Any]] = {}
    for keyword_id, keyword, prompt_id in rows:
        entry = grouped.setdefault(
            int(keyword_id), {"id": int(keyword_id), "label": keyword, "prompt_ids": []}
        )
        if int(prompt_id) not in entry["prompt_ids"]:
            entry["prompt_ids"].append(int(prompt_id))
    return list(grouped.values())


def _fresh_scope_platforms(
    db: Session, *, platform_codes: tuple[str, ...]
) -> list[dict[str, str]]:
    """冻结范围内的平台维度（code 升序；未登记平台回退平台代码作为展示名）。"""
    if not platform_codes:
        return []
    names = {
        row.platform_code: row.platform_name
        for row in db.execute(
            select(AIPlatform).where(AIPlatform.platform_code.in_(platform_codes))
        ).scalars().all()
    }
    return [
        {"code": code, "label": names.get(code) or code}
        for code in sorted(set(platform_codes))
    ]


def build_fresh_periodic_scope_snapshot(
    db: Session,
    *,
    project_id: int,
    period_start: date,
    period_end: date,
    timezone: str,
    template_code: str,
    prompt_ids: tuple[int, ...] | None = None,
) -> dict[str, Any]:
    """在请求受理时解析并冻结本期、对比期及指标口径（schema v4）。

    ``period_start`` / ``period_end`` 为该周期在 ``timezone``（自然周期业务时区）
    下的自然日日期，此处还原为精确边界后随快照落库，保证与报告行周期一致。
    ``prompt_ids`` 为本次请求勾选的 Prompt 范围（None = 全量）。

    复用既有 ``build_competitive_scope_snapshot``（同源 cohort 解析 + 品牌比较范围
    冻结）与 ``build_data_scope_snapshot``，只追加 fresh 语义字段与交互筛选维度：
    快照中全部 ID / 平台 code 均有序去重，序列化结果稳定，便于 hash、重试与断言。
    只保存 ID、时间边界、完整度与指标口径，不保存回答正文、URL、token 或密钥。
    """
    zone = ZoneInfo(timezone)
    start_at = datetime.combine(period_start, time.min, tzinfo=zone)
    end_at = datetime.combine(period_end, time.min, tzinfo=zone)
    # 请求参数先去重排序：快照内容只依赖请求语义，与调用方传入顺序无关
    normalized_prompt_ids = (
        tuple(sorted({int(pid) for pid in prompt_ids})) if prompt_ids else None
    )
    report_type = _FRESH_SCOPE_REPORT_TYPE
    snapshot = build_competitive_scope_snapshot(
        db,
        project_id,
        report_type,
        start_at,
        end_at,
        prompt_ids=normalized_prompt_ids,
    )
    from app.geo_monitoring.reports.competitive_periodic_context import (
        build_data_scope_snapshot,
    )

    completeness = (
        "complete"
        if snapshot.current is not None and snapshot.current.analysis_complete
        else "partial"
    )
    payload = build_data_scope_snapshot(
        db,
        project_id,
        report_type,
        start_at,
        end_at,
        snapshot,
        completeness=completeness,
        prompt_ids=normalized_prompt_ids,
    )
    current_run_ids = tuple(snapshot.current.run_ids) if snapshot.current else ()
    anchor_versions = (
        snapshot.current_scope.eligible.versions
        if snapshot.current_scope is not None
        else None
    )
    anchor_prompt_set_version = (
        anchor_versions.prompt_set_version if anchor_versions is not None else None
    )
    observed_prompt_ids = _fresh_scope_observation_prompt_ids(
        db, project_id=project_id, run_ids=current_run_ids
    )
    if normalized_prompt_ids:
        requested = set(normalized_prompt_ids)
        observed_prompt_ids = tuple(
            pid for pid in observed_prompt_ids if pid in requested
        )
    payload.update(
        {
            "scope_schema_version": FRESH_SCOPE_SCHEMA_VERSION,
            "scope_origin": FRESH_SCOPE_ORIGIN,
            "scope_materialized": True,
            "comparison_period_start": snapshot.previous_start.isoformat(),
            "comparison_period_end": snapshot.previous_end.isoformat(),
            # 冻结 cohort 锚点 Run 的 Prompt 集版本（同 cohort 版本必须兼容，故唯一）
            "prompt_set_version": anchor_prompt_set_version,
            "trend_filter_scope": {
                "core_keywords": _fresh_scope_core_keywords(
                    db, prompt_ids=observed_prompt_ids
                ),
                "platforms": _fresh_scope_platforms(
                    db, platform_codes=tuple(snapshot.current.platform_codes)
                    if snapshot.current
                    else (),
                ),
            },
        }
    )
    return payload


def is_fresh_scope_snapshot(data_scope_snapshot: dict[str, Any] | None) -> bool:
    """本行是否携带请求受理时物化的 fresh 范围快照（schema v4）。

    Worker 依此区分「fresh 版本」（只消费本行冻结 Run 与筛选维度）与
    「legacy replay」（历史 supersedes 继承行，缺失必需快照时以 40923 安全失败）。
    """
    if not isinstance(data_scope_snapshot, dict):
        return False
    return (
        data_scope_snapshot.get("scope_schema_version") == FRESH_SCOPE_SCHEMA_VERSION
        and data_scope_snapshot.get("scope_origin") == FRESH_SCOPE_ORIGIN
        and data_scope_snapshot.get("scope_materialized") is True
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
        # SQLite 测试库不保留 tzinfo：读回的 naive 值等于写入时的墙钟值，可能是 UTC
        # 或项目周期时区表示。同一瞬时按「墙钟相等」或「naive 视为 UTC」任一解释
        # 成立即视为一致（生产 timestamptz 恒为 aware，不走此分支）。
        return value.replace(tzinfo=None) == expected or _as_utc_instant(
            value
        ) == expected.replace(tzinfo=timezone.utc)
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
    """校验报告自身的冻结范围快照；不合格抛出 40923。

    校验 scope_schema_version（v2 / v3 / v4）、模板为 competitive_periodic_v2、
    current/previous 双周期 Run 集合存在且为 int 数组、快照元数据与报告逻辑周期
    一致。v4（force 受理时物化的 fresh 范围）额外要求 scope_origin 为
    ``fresh_period_request`` 且 scope_materialized=true，保证 Worker 不会把
    “未物化”范围当作已冻结数据消费。
    返回原快照 dict，供后续复用。
    """
    if not isinstance(data_scope_snapshot, dict):
        raise _frozen_scope_error(
            fields=["data_scope_snapshot"], reason="missing_or_not_a_dict"
        )
    schema_version = data_scope_snapshot.get("scope_schema_version")
    if schema_version not in _SUPPORTED_SCHEMA_VERSIONS:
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
    if schema_version == FRESH_SCOPE_SCHEMA_VERSION:
        # v4：必须显式声明来源与物化状态（fresh 范围不接受未物化/来源不明快照）
        if data_scope_snapshot.get("scope_origin") != FRESH_SCOPE_ORIGIN:
            raise _frozen_scope_error(
                fields=["scope_origin"], reason="unsupported_scope_origin"
            )
        if data_scope_snapshot.get("scope_materialized") is not True:
            raise _frozen_scope_error(
                fields=["scope_materialized"], reason="scope_not_materialized"
            )
    return data_scope_snapshot


def build_competitive_scope_snapshot_from_frozen(
    db: Session,
    *,
    project_id: int,
    data_scope_snapshot: dict[str, Any],
) -> CompetitiveScopeSnapshot:
    """从 schema v2 / v3 / v4 冻结快照重建跨期 scope（fresh 版本与历史重放专用）。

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
    # v3 / v4：必须携带可解析的冻结品牌比较范围；缺失/非法安全失败，不查实时配置补齐。
    # v2 legacy：无冻结竞品集合，按当前生效范围解析（不得把 v2 误称为已冻结集合）。
    schema_version = data_scope_snapshot.get("scope_schema_version")
    frozen_brand_scope: BrandComparisonScope | None = None
    stored_metric_fingerprint = data_scope_snapshot.get(
        "metric_definition_fingerprint"
    )
    if schema_version in (SCOPE_SCHEMA_VERSION, FRESH_SCOPE_SCHEMA_VERSION):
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
