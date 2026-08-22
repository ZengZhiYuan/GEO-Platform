"""优化分析：纯判定、范围选择、平台评价与批次编排。"""

from __future__ import annotations

import logging
import re
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Literal, Sequence
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.exceptions import BusinessException
from app.core.logging import redact_sensitive_text
from app.core.timezone import now_store, to_store
from app.geo_generate.models import OptimizationAnalysis
from app.geo_generate.repositories import (
    optimization_analyses as analysis_repo,
)
from app.geo_generate.repositories import (
    optimization_issues as issue_repo,
)
from app.geo_generate.services.error_summary import (
    ERROR_SUMMARY_MESSAGE_MAX,
    build_error_summary,
)
from app.geo_generate.services.llm import GenerateLlmError
from app.geo_generate.services.optimization.reason import (
    OptimizationReasonGenerator,
    build_default_optimization_reason_generator,
)
from app.geo_generate.services.optimization.reason_evidence import (
    ReasonEvidenceBundle,
    load_optimization_reason_evidence,
)
from app.geo_monitoring.models import (
    AIPlatform,
    Brand,
    CoreKeyword,
    MonitorProject,
    MonitorRun,
    Prompt,
)
from app.geo_monitoring.observation_models import Observation
from app.geo_monitoring.services.metadata import resolve_prompt_type_label
from app.geo_monitoring.services.metric_engine import (
    MetricAggregate,
    aggregate_brand_metrics,
    aggregate_metrics,
)
from app.geo_monitoring.services.observation_scope import (
    ObservationScope,
    ObservationScopeRequest,
    resolve_observation_scope,
)

logger = logging.getLogger(__name__)


class OptimizationReasonGenerationError(Exception):
    """批次级优化理由失败（如模型标识不一致）。"""


_NO_ELIGIBLE_RUN_SUMMARY = "窗口内无合格监测 Run"

Severity = Literal["high", "medium", "low"]

_SENTIMENT_METRIC_CODES: tuple[str, ...] = (
    "sentiment_positive_only_rate",
    "sentiment_neutral_rate",
    "sentiment_negative_only_rate",
    "sentiment_mixed_rate",
    "brand_not_mentioned_rate",
    "sentiment_unavailable_rate",
)

_MENTION_HIGH = Decimal("0.20")
_MENTION_MEDIUM = Decimal("0.40")
_MENTION_OK = Decimal("0.60")
_PRIORITY_ORDER: tuple[Severity, ...] = ("high", "medium", "low")

_EXCLUSION_NO_DENOMINATOR = "无有效分母"
_EXCLUSION_NO_VALID_SENTIMENT = "无有效情绪样本"


def mention_rate_severity(rate: Decimal | None) -> Severity | None:
    if rate is None or rate >= _MENTION_OK:
        return None
    if rate < _MENTION_HIGH:
        return "high"
    if rate < _MENTION_MEDIUM:
        return "medium"
    return "low"


def sentiment_severity(
    pos: int,
    neu: int,
    neg: int,
    mixed: int,
) -> Severity | None:
    # pos 参与「全正面」语义：neg/mixed/neu 皆为 0 时返回 None
    _ = pos
    if neg > 0:
        return "high"
    if mixed > 0:
        return "medium"
    if neu > 0:
        return "low"
    return None


def issue_priority(severities: Sequence[str]) -> Severity:
    present = set(severities)
    for level in _PRIORITY_ORDER:
        if level in present:
            return level
    return "low"


def _format_mention_rate(rate: Decimal) -> str:
    quantized = rate.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
    return f"{quantized:.4f}"


def build_mention_platform_result(
    *,
    platform_code: str,
    platform_name: str,
    mention_count: int,
    denominator: int,
    excluded_sample_count: int = 0,
) -> dict:
    if denominator == 0:
        return {
            "platform_code": platform_code,
            "platform_name": platform_name,
            "evaluation_type": "mention_rate",
            "evaluation_status": "excluded",
            "valid_sample_count": 0,
            "excluded_sample_count": excluded_sample_count,
            "needs_optimization": False,
            "exclusion_reason": _EXCLUSION_NO_DENOMINATOR,
            "metrics": {
                "mention_count": mention_count,
                "denominator": 0,
                "mention_rate": None,
            },
        }

    rate = Decimal(mention_count) / Decimal(denominator)
    sev = mention_rate_severity(rate)
    return {
        "platform_code": platform_code,
        "platform_name": platform_name,
        "evaluation_type": "mention_rate",
        "evaluation_status": "evaluated",
        "valid_sample_count": denominator,
        "excluded_sample_count": excluded_sample_count,
        "needs_optimization": sev is not None,
        "exclusion_reason": None,
        "metrics": {
            "mention_count": mention_count,
            "denominator": denominator,
            "mention_rate": _format_mention_rate(rate),
        },
    }


def build_sentiment_platform_result(
    *,
    platform_code: str,
    platform_name: str,
    positive_count: int,
    neutral_count: int,
    negative_count: int,
    mixed_count: int,
    excluded_sample_count: int = 0,
) -> dict:
    valid_sample_count = (
        positive_count + neutral_count + negative_count + mixed_count
    )
    metrics = {
        "positive_count": positive_count,
        "neutral_count": neutral_count,
        "negative_count": negative_count,
        "mixed_count": mixed_count,
    }
    if valid_sample_count == 0:
        return {
            "platform_code": platform_code,
            "platform_name": platform_name,
            "evaluation_type": "sentiment",
            "evaluation_status": "excluded",
            "valid_sample_count": 0,
            "excluded_sample_count": excluded_sample_count,
            "needs_optimization": False,
            "exclusion_reason": _EXCLUSION_NO_VALID_SENTIMENT,
            "metrics": metrics,
        }

    sev = sentiment_severity(
        pos=positive_count,
        neu=neutral_count,
        neg=negative_count,
        mixed=mixed_count,
    )
    return {
        "platform_code": platform_code,
        "platform_name": platform_name,
        "evaluation_type": "sentiment",
        "evaluation_status": "evaluated",
        "valid_sample_count": valid_sample_count,
        "excluded_sample_count": excluded_sample_count,
        "needs_optimization": sev is not None,
        "exclusion_reason": None,
        "metrics": metrics,
    }


@dataclass(frozen=True)
class AnalysisScope:
    project_id: int
    period_start: datetime
    period_end: datetime
    monitor_run_ids: tuple[int, ...]
    observation_scope: ObservationScope


@dataclass
class EvaluatedIssue:
    prompt_id: int
    prompt_text: str
    prompt_type: str
    prompt_type_label: str
    contains_brand: bool
    priority: Severity
    platform_results: list[dict] = field(default_factory=list)
    platform_severities: dict[str, Severity] = field(default_factory=dict)
    core_keyword_id: int | None = None
    core_keyword: str | None = None


def select_analysis_scope(
    db: Session,
    *,
    project_id: int,
    period_end: datetime,
) -> AnalysisScope:
    """解析 7 天窗口内 eligible cohort；无 Run 时 monitor_run_ids 为空。

    主 cohort / monitor_run_ids 仅要求提及率兼容（不含 sentiment_analysis_version）。
    品牌导向情绪路径在 evaluate 时另解析情绪兼容 scope。
    """
    period_start = period_end - timedelta(days=7)
    observation_scope = resolve_observation_scope(
        db,
        ObservationScopeRequest(
            project_id=project_id,
            start_at=period_start,
            end_at=period_end,
            end_exclusive=False,
            require_sentiment_compatible=False,
        ),
    )
    run_ids = tuple(
        sorted(
            {
                int(run_id)
                for run_id in observation_scope.eligible.run_ids
                if isinstance(run_id, int) and run_id > 0
            }
        )
    )
    return AnalysisScope(
        project_id=project_id,
        period_start=period_start,
        period_end=period_end,
        monitor_run_ids=run_ids,
        observation_scope=observation_scope,
    )


def evaluate_project_platforms(
    db: Session,
    *,
    project_id: int,
    scope: AnalysisScope,
) -> list[EvaluatedIssue]:
    """事务外只读：按 Prompt×平台生成 platform_results，仅返回有待优化平台的问题。"""
    base = scope.observation_scope
    if not base.eligible.run_ids:
        return []

    prompt_ids, platform_codes = _resolve_prompt_platform_matrix(db, base)
    if not prompt_ids or not platform_codes:
        return []

    platform_names = _load_platform_names(db, platform_codes)
    prompts = {
        int(row.id): row
        for row in db.execute(
            select(Prompt).where(Prompt.id.in_(tuple(prompt_ids)))
        ).scalars()
    }
    keyword_names = _load_core_keyword_names(
        db,
        [
            int(p.core_keyword_id)
            for p in prompts.values()
            if p.core_keyword_id is not None
        ],
    )
    contains_brand_by_prompt = _load_frozen_contains_brand(
        db,
        run_ids=base.eligible.run_ids,
        prompt_ids=prompt_ids,
    )

    # 情绪兼容 cohort 懒解析：仅品牌导向 Prompt 使用，不覆盖提及率 monitor_run_ids。
    sentiment_scope: ObservationScope | None = None
    sentiment_resolved = False

    def _sentiment_observation_scope() -> ObservationScope:
        nonlocal sentiment_scope, sentiment_resolved
        if not sentiment_resolved:
            sentiment_resolved = True
            sentiment_scope = resolve_observation_scope(
                db,
                ObservationScopeRequest(
                    project_id=project_id,
                    start_at=scope.period_start,
                    end_at=scope.period_end,
                    end_exclusive=False,
                    require_sentiment_compatible=True,
                ),
            )
        assert sentiment_scope is not None
        return sentiment_scope

    issues: list[EvaluatedIssue] = []
    for prompt_id in prompt_ids:
        prompt = prompts.get(prompt_id)
        if prompt is None:
            continue
        frozen = contains_brand_by_prompt.get(prompt_id)
        if frozen is None:
            continue

        platform_results: list[dict] = []
        severities: dict[str, Severity] = {}
        if frozen:
            sent = _sentiment_observation_scope()
            if not sent.eligible.run_ids:
                for platform_code in platform_codes:
                    platform_name = platform_names.get(platform_code, platform_code)
                    platform_results.append(
                        build_sentiment_platform_result(
                            platform_code=platform_code,
                            platform_name=platform_name,
                            positive_count=0,
                            neutral_count=0,
                            negative_count=0,
                            mixed_count=0,
                        )
                    )
                # 全平台 excluded → 无 severity → 不形成 issue；提及 cohort 不受影响
                continue
            metric_base = sent
        else:
            metric_base = base

        for platform_code in platform_codes:
            scoped = ObservationScope(
                project_id=metric_base.project_id,
                eligible=metric_base.eligible,
                prompt_ids=(prompt_id,),
                platform_codes=(platform_code,),
                configured_brand_ids=metric_base.configured_brand_ids,
            )
            platform_name = platform_names.get(platform_code, platform_code)
            if frozen:
                result, sev = _evaluate_sentiment_platform(
                    db,
                    scoped=scoped,
                    platform_code=platform_code,
                    platform_name=platform_name,
                )
            else:
                result, sev = _evaluate_mention_platform(
                    db,
                    scoped=scoped,
                    platform_code=platform_code,
                    platform_name=platform_name,
                )
            platform_results.append(result)
            if sev is not None:
                severities[platform_code] = sev

        if not severities:
            continue
        keyword_id = (
            int(prompt.core_keyword_id) if prompt.core_keyword_id is not None else None
        )
        issues.append(
            EvaluatedIssue(
                prompt_id=prompt_id,
                prompt_text=prompt.prompt_text,
                prompt_type=str(prompt.prompt_type or "generic"),
                prompt_type_label=resolve_prompt_type_label(prompt.prompt_type),
                contains_brand=bool(frozen),
                priority=issue_priority(tuple(severities.values())),
                platform_results=platform_results,
                platform_severities=severities,
                core_keyword_id=keyword_id,
                core_keyword=keyword_names.get(keyword_id) if keyword_id else None,
            )
        )
    return issues


def _resolve_prompt_platform_matrix(
    db: Session,
    base: ObservationScope,
) -> tuple[tuple[int, ...], tuple[str, ...]]:
    """从 eligible cohort 的 prompt_set / platform_codes 推导评价矩阵。"""
    run_ids = base.eligible.run_ids
    runs = list(
        db.execute(select(MonitorRun).where(MonitorRun.id.in_(tuple(run_ids)))).scalars()
    )
    if not runs:
        return (), ()

    anchor_id = base.eligible.anchor_run_id
    anchor = next((run for run in runs if run.id == anchor_id), None)
    if anchor is None:
        # 兜底：anchor 不在 cohort 时取窗口内最新 Run（按 completed_at, id 排序）
        anchor = sorted(
            runs, key=lambda item: (item.completed_at or datetime.min, item.id)
        )[-1]
    prompt_set_id = anchor.prompt_set_id

    prompt_ids = tuple(
        int(pid)
        for pid in db.execute(
            select(Prompt.id)
            .where(
                Prompt.prompt_set_id == prompt_set_id,
                Prompt.enabled.is_(True),
                Prompt.is_deleted.is_(False),
            )
            .order_by(Prompt.sort_order.asc(), Prompt.id.asc())
        ).scalars()
    )

    platform_codes: list[str] = []
    seen: set[str] = set()
    for run in sorted(runs, key=lambda item: (item.completed_at or datetime.min, item.id)):
        for code in run.platform_codes or []:
            if code not in seen:
                seen.add(code)
                platform_codes.append(code)
    return prompt_ids, tuple(platform_codes)


def _load_platform_names(
    db: Session, platform_codes: Sequence[str]
) -> dict[str, str]:
    if not platform_codes:
        return {}
    rows = db.execute(
        select(AIPlatform.platform_code, AIPlatform.platform_name).where(
            AIPlatform.platform_code.in_(tuple(platform_codes)),
            AIPlatform.is_deleted.is_(False),
        )
    ).all()
    return {str(code): str(name) for code, name in rows}


def _load_core_keyword_names(
    db: Session, keyword_ids: Sequence[int]
) -> dict[int, str]:
    if not keyword_ids:
        return {}
    rows = db.execute(
        select(CoreKeyword.id, CoreKeyword.keyword).where(
            CoreKeyword.id.in_(tuple(keyword_ids)),
            CoreKeyword.is_deleted.is_(False),
        )
    ).all()
    return {int(kid): str(name) for kid, name in rows}


def _load_frozen_contains_brand(
    db: Session,
    *,
    run_ids: Sequence[int],
    prompt_ids: Sequence[int],
) -> dict[int, bool]:
    """按 Observation 冻结 contains_brand；同 prompt 出现 True 则品牌导向。"""
    if not run_ids or not prompt_ids:
        return {}
    rows = db.execute(
        select(Observation.prompt_id, Observation.contains_brand).where(
            Observation.run_id.in_(tuple(run_ids)),
            Observation.prompt_id.in_(tuple(prompt_ids)),
            Observation.status == "success",
            Observation.is_valid.is_(True),
        )
    ).all()
    result: dict[int, bool] = {}
    for prompt_id, contains_brand in rows:
        pid = int(prompt_id)
        flag = bool(contains_brand)
        if pid not in result:
            result[pid] = flag
        elif flag:
            result[pid] = True
    return result


def _agg_int(agg: MetricAggregate | None) -> int:
    if agg is None or agg.numerator is None:
        return 0
    return int(agg.numerator)


def _evaluate_mention_platform(
    db: Session,
    *,
    scoped: ObservationScope,
    platform_code: str,
    platform_name: str,
) -> tuple[dict, Severity | None]:
    target = aggregate_brand_metrics(db, scoped, ["mention_rate"], ()).get("target")
    if target is None or target.denominator is None or int(target.denominator) == 0:
        mention_count = _agg_int(target)
        result = build_mention_platform_result(
            platform_code=platform_code,
            platform_name=platform_name,
            mention_count=mention_count,
            denominator=0,
        )
        return result, None

    mention_count = _agg_int(target)
    denominator = int(target.denominator)
    result = build_mention_platform_result(
        platform_code=platform_code,
        platform_name=platform_name,
        mention_count=mention_count,
        denominator=denominator,
    )
    rate = Decimal(mention_count) / Decimal(denominator)
    return result, mention_rate_severity(rate)


def _evaluate_sentiment_platform(
    db: Session,
    *,
    scoped: ObservationScope,
    platform_code: str,
    platform_name: str,
) -> tuple[dict, Severity | None]:
    aggregates = aggregate_metrics(db, scoped, list(_SENTIMENT_METRIC_CODES), ())
    if isinstance(aggregates, MetricAggregate):
        rows = {aggregates.metric_code: aggregates}
    else:
        rows = {item.metric_code: item for item in aggregates}

    positive_count = _agg_int(rows.get("sentiment_positive_only_rate"))
    neutral_count = _agg_int(rows.get("sentiment_neutral_rate"))
    negative_count = _agg_int(rows.get("sentiment_negative_only_rate"))
    mixed_count = _agg_int(rows.get("sentiment_mixed_rate"))
    excluded_sample_count = _agg_int(rows.get("brand_not_mentioned_rate")) + _agg_int(
        rows.get("sentiment_unavailable_rate")
    )
    result = build_sentiment_platform_result(
        platform_code=platform_code,
        platform_name=platform_name,
        positive_count=positive_count,
        neutral_count=neutral_count,
        negative_count=negative_count,
        mixed_count=mixed_count,
        excluded_sample_count=excluded_sample_count,
    )
    sev = sentiment_severity(
        pos=positive_count,
        neu=neutral_count,
        neg=negative_count,
        mixed=mixed_count,
    )
    if result["evaluation_status"] == "excluded":
        return result, None
    return result, sev


def claim_analysis(db: Session, analysis_id: int) -> OptimizationAnalysis | None:
    """短事务内条件认领 pending → running；0 行返回 None。"""
    return analysis_repo.claim_pending_analysis(
        db, analysis_id, started_at=now_store()
    )


def fail_analysis(db: Session, analysis_id: int, error_summary: dict) -> None:
    """写 failed / error_summary JSON / completed_at；不写 issue。"""
    analysis = analysis_repo.get_by_id(db, analysis_id)
    if analysis is None:
        return
    analysis_repo.update_analysis_fields(
        db,
        analysis,
        status="failed",
        error_summary=error_summary,
        completed_at=now_store(),
    )


_FAILED_PROMPT_MESSAGE_MAX = 200

_REASON_FAIL_CODE_BY_MESSAGE: dict[str, str] = {
    "优化理由输入无效": "reason_input_invalid",
    "优化理由输入超长": "reason_input_too_long",
    "优化理由生成服务不可用": "reason_llm_unavailable",
    "优化理由输出无效": "reason_output_invalid",
    "优化理由证据不足": "reason_insufficient_evidence",
    "优化理由生成能力未配置": "reason_llm_unavailable",
}


def persist_issue(session_factory: Callable[[], Session], row: dict) -> None:
    """独立短事务写入单条 issue。"""
    db = session_factory()
    try:
        issue_repo.create_issue(db, **row)
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def _persist_analysis_reason_model(
    session_factory: Callable[[], Session],
    analysis_id: int,
    reason_model: str,
) -> None:
    """首胜落库后短事务写入 reason_model，供异常收尾 / 崩溃恢复（D9）。"""
    db = session_factory()
    try:
        analysis = analysis_repo.get_by_id(db, analysis_id)
        if analysis is None:
            return
        if analysis.reason_model is not None:
            return
        analysis_repo.update_analysis_fields(
            db, analysis, reason_model=reason_model
        )
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def _delete_persisted_issue(
    session_factory: Callable[[], Session],
    *,
    analysis_id: int,
    prompt_id: int,
) -> None:
    """独立短事务删除错模竞态下不应保留的 issue。"""
    db = session_factory()
    try:
        issue_repo.delete_issue_by_analysis_prompt(
            db, analysis_id=analysis_id, prompt_id=prompt_id
        )
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def finalize_analysis(
    db: Session,
    analysis: OptimizationAnalysis,
    *,
    monitor_run_ids: Sequence[int],
    reason_model: str | None,
    status: str,
    error_summary: dict | None,
) -> None:
    """终态短事务：更新 status / error_summary / monitor_run_ids / reason_model。"""
    analysis_repo.update_analysis_fields(
        db,
        analysis,
        monitor_run_ids=list(monitor_run_ids),
        status=status,
        completed_at=now_store(),
        reason_model=reason_model,
        error_summary=error_summary,
    )


def _publish_succeeded_projection(
    session_factory: Callable[[], Session], analysis_id: int
) -> None:
    """终态 succeeded 提交后 best-effort 发布报告投影；失败仅日志，绝不抛出。

    独立短事务在生成业务成功落库之后调用；投影失败不回滚、不重试阻塞业务。
    """
    from app.geo_generate.services.report_projection import (
        publish_optimization_analysis_projection,
    )

    try:
        publish_optimization_analysis_projection(session_factory, analysis_id)
    except Exception:  # noqa: BLE001 — 投影失败不得影响已成功的生成业务
        logger.exception(
            "[优化分析] 报告投影发布异常 analysis_id=%s", analysis_id
        )


def build_partial_reason_error_summary(
    *,
    passed: int,
    total: int,
    failed_prompts: Sequence[dict[str, Any]],
    stage: str = "llm",
) -> dict[str, Any]:
    """部分/全部理由失败时的四键摘要 + failed_prompts。"""
    if int(passed) <= 0:
        message = f"优化理由生成失败：成功 0/{int(total)}"
        if failed_prompts:
            first = str(failed_prompts[0].get("message") or "").strip()
            first_code = str(failed_prompts[0].get("code") or "").strip()
            suffix = first or first_code
            if suffix:
                message = f"{message}；{suffix}"
    else:
        message = f"部分优化理由生成失败：成功 {int(passed)}/{int(total)}"
    summary = build_error_summary(
        message=message,
        detail=None,
        stage=stage,
        exc=None,
    )
    cleaned: list[dict[str, Any]] = []
    for item in failed_prompts:
        raw_message = str(item.get("message") or "").strip() or "优化理由生成失败"
        cleaned.append(
            {
                "prompt_id": int(item["prompt_id"]),
                "code": str(item.get("code") or "reason_failed"),
                "message": redact_sensitive_text(raw_message)[
                    :_FAILED_PROMPT_MESSAGE_MAX
                ],
            }
        )
    summary["failed_prompts"] = cleaned
    return summary


_DISPATCH_FAILED_SUMMARY = "投递优化分析任务失败"


def fail_pending_analysis(db: Session, analysis_id: int, error_summary: dict) -> bool:
    """仅当仍为 pending 时置 failed（写 error_summary JSON）。返回是否实际置为 failed。

    专用于投递失败收尾：不同于 fail_analysis 无条件覆盖，本函数带 pending 守卫，
    避免与「消息已入队被 actor 认领」竞态。
    """
    return analysis_repo.fail_pending_analysis(
        db, analysis_id, error_summary=error_summary, completed_at=now_store()
    )


def publish_succeeded(
    db: Session,
    analysis: OptimizationAnalysis,
    *,
    monitor_run_ids: Sequence[int],
    issues: Sequence[dict],
    reason_model: str | None,
) -> None:
    """兼容空问题路径：可同事务 bulk 写 issues 后 finalize 为 succeeded。"""
    if issues:
        issue_repo.create_issues(db, list(issues))
    finalize_analysis(
        db,
        analysis,
        monitor_run_ids=monitor_run_ids,
        reason_model=reason_model,
        status="succeeded",
        error_summary=None,
    )


def _sanitize_error_summary(exc: BaseException) -> str:
    if isinstance(exc, BusinessException):
        return str(exc.message)
    return str(exc) or exc.__class__.__name__


def _iter_exception_chain(exc: BaseException):
    current: BaseException | None = exc
    visited: set[int] = set()
    while current is not None and id(current) not in visited:
        visited.add(id(current))
        yield current
        current = current.__cause__ or current.__context__


def _optimization_error_stage(exc: BaseException) -> str:
    """理由 LLM / 未配置 → llm；其余流水线失败 → pipeline。"""
    for current in _iter_exception_chain(exc):
        if isinstance(current, GenerateLlmError):
            return "llm"
        if isinstance(current, BusinessException):
            message = str(current.message or "")
            if "未配置" in message or "生成服务不可用" in message:
                return "llm"
    return "pipeline"


def build_diagnostic_error_summary(
    diagnostic: str,
    *,
    stage: str,
    exc: BaseException | None = None,
) -> dict:
    """诊断全文进 message；>500 时 detail 至少保留脱敏全文前 1000 字。"""
    full = redact_sensitive_text(str(diagnostic or "").strip() or "优化分析失败")
    exc_detail: str | None = None
    if exc is not None:
        exc_detail = (
            f"{type(exc).__name__}: {redact_sensitive_text(str(exc))}"
        )
    # 钉死：detail = (exc_detail or full)[:1000]；message 已截断时 detail 优先保留 full
    if len(full) > ERROR_SUMMARY_MESSAGE_MAX:
        detail = full
    else:
        detail = exc_detail
    return build_error_summary(
        message=full,
        detail=detail,
        stage=stage,
        exc=exc,
    )


def _validation_codes_from_exc(exc: BaseException) -> list[str]:
    """从异常链提取优化理由校验码（不去重顺序外的噪声）。"""
    from app.geo_generate.services.optimization.reason_prompt import (
        ReasonOutputValidationError,
    )

    seen: list[str] = []
    current: BaseException | None = exc
    visited: set[int] = set()
    while current is not None and id(current) not in visited:
        visited.add(id(current))
        if isinstance(current, ReasonOutputValidationError):
            for err in current.errors:
                code = str(getattr(err, "code", "") or "").strip()
                if code and code not in seen:
                    seen.append(code)
        current = current.__cause__ or current.__context__
    return sorted(seen)


def format_reason_batch_failure_summary(
    exc: BaseException,
    *,
    passed: int,
    total: int,
    failed_prompt_id: int,
) -> str:
    """组装失败诊断摘要；成功理由仍不落库，仅写入 error_summary。"""
    base = _sanitize_error_summary(exc).strip()
    # 若基础摘要已带尾部（codes），先去掉，统一放到进度段之后
    base = re.sub(r"（[^）]*）\s*$", "", base).rstrip("：:").strip() or "优化理由生成失败"
    codes = _validation_codes_from_exc(exc)
    summary = (
        f"{base}：已通过 {int(passed)}/{int(total)}；"
        f"失败 prompt_id={int(failed_prompt_id)}"
    )
    if codes:
        summary += f"（{','.join(codes)}）"
    return summary


def _build_issue_row(
    *,
    analysis_id: int,
    project_id: int,
    tenant_id: int | None,
    evaluated: EvaluatedIssue,
    optimization_reason: str,
    reason_prompt: dict,
    analyzed_at: datetime,
) -> dict:
    return {
        "analysis_id": analysis_id,
        "project_id": project_id,
        "prompt_id": evaluated.prompt_id,
        "prompt_text": evaluated.prompt_text,
        "prompt_type": evaluated.prompt_type,
        "prompt_type_label": evaluated.prompt_type_label,
        "core_keyword_id": evaluated.core_keyword_id,
        "core_keyword": evaluated.core_keyword,
        "contains_brand": evaluated.contains_brand,
        "platform_results": list(evaluated.platform_results),
        "reason_prompt": reason_prompt,
        "optimization_reason": optimization_reason,
        "priority": evaluated.priority,
        "analyzed_at": analyzed_at,
        "tenant_id": tenant_id,
    }


def _build_reason_context(
    *,
    analysis_id: int,
    project_id: int,
    target_brand_id: int,
    evaluated: EvaluatedIssue,
    monitor_run_ids: Sequence[int],
    period_start: datetime,
    period_end: datetime,
    evidence_bundle: ReasonEvidenceBundle,
) -> dict:
    prompt_id = int(evaluated.prompt_id)
    return {
        "analysis_id": analysis_id,
        "project_id": project_id,
        "target_brand_id": target_brand_id,
        "prompt_id": prompt_id,
        "prompt_text": evaluated.prompt_text,
        "prompt_type": evaluated.prompt_type,
        "prompt_type_label": evaluated.prompt_type_label,
        "core_keyword": evaluated.core_keyword,
        "scene_tag": evidence_bundle.scene_tag_by_prompt.get(prompt_id),
        "contains_brand": evaluated.contains_brand,
        "priority": evaluated.priority,
        "platform_results": list(evaluated.platform_results),
        "platform_severities": dict(evaluated.platform_severities),
        "monitor_run_ids": list(monitor_run_ids),
        "period_start": period_start,
        "period_end": period_end,
        "target_brand_name": evidence_bundle.target_brand_name,
        "target_brand_aliases": tuple(evidence_bundle.target_brand_aliases),
        "project_industry": evidence_bundle.project_industry,
        "observations": evidence_bundle.observations_by_prompt.get(prompt_id, ()),
    }


def _reason_concurrency() -> int:
    return int(get_settings().GEO_GENERATE_OPTIMIZATION_REASON_CONCURRENCY)


def _failed_prompt_entry(prompt_id: int, exc: BaseException) -> dict[str, Any]:
    """单条理由失败 → failed_prompts 项。"""
    message = _sanitize_error_summary(exc).strip() or "优化理由生成失败"
    validation_codes = _validation_codes_from_exc(exc)
    if validation_codes:
        code = validation_codes[0]
    else:
        code = _REASON_FAIL_CODE_BY_MESSAGE.get(message, "reason_failed")
    return {
        "prompt_id": int(prompt_id),
        "code": code,
        "message": redact_sensitive_text(message)[:_FAILED_PROMPT_MESSAGE_MAX],
    }


def _generate_reasons_parallel(
    *,
    session_factory: Callable[[], Session],
    generator: OptimizationReasonGenerator,
    ordered_issues: Sequence[EvaluatedIssue],
    analysis_id: int,
    project_id: int,
    target_brand_id: int,
    tenant_id: int | None,
    monitor_run_ids: Sequence[int],
    period_start: datetime,
    period_end: datetime,
    evidence_bundle: ReasonEvidenceBundle,
    analyzed_at: datetime,
    concurrency: int,
) -> tuple[int, str | None, list[dict[str, Any]]]:
    """受控并行生成理由；成功立即落库，失败收集 failed_prompts（不 cancel 兄弟任务）。"""
    reason_total = len(ordered_issues)
    if reason_total == 0:
        return 0, None, []

    workers = max(1, min(int(concurrency), reason_total))

    lock = threading.Lock()
    reason_model: str | None = None
    failed_prompts: list[dict[str, Any]] = []
    persisted_count = 0

    def _process_one(evaluated: EvaluatedIssue) -> None:
        """生成 + 落库 + D9 锁定/补偿；在 worker 内执行以便 concurrency≥2 真正并行。"""
        nonlocal reason_model, persisted_count
        prompt_id = int(evaluated.prompt_id)
        context = _build_reason_context(
            analysis_id=analysis_id,
            project_id=project_id,
            target_brand_id=target_brand_id,
            evaluated=evaluated,
            monitor_run_ids=monitor_run_ids,
            period_start=period_start,
            period_end=period_end,
            evidence_bundle=evidence_bundle,
        )
        try:
            optimization_reason, reason_prompt, model = generator.generate(context)
        except Exception as exc:
            with lock:
                failed_prompts.append(_failed_prompt_entry(prompt_id, exc))
            return

        # D9：预检——已锁定且不一致则不落库（减少无效写入）
        with lock:
            locked_model = reason_model
        if locked_model is not None and model != locked_model:
            with lock:
                failed_prompts.append(
                    {
                        "prompt_id": prompt_id,
                        "code": "reason_model_mismatch",
                        "message": "优化理由批次模型不一致",
                    }
                )
            return

        row = _build_issue_row(
            analysis_id=analysis_id,
            project_id=project_id,
            tenant_id=tenant_id,
            evaluated=evaluated,
            optimization_reason=optimization_reason,
            reason_prompt=reason_prompt,
            analyzed_at=analyzed_at,
        )
        try:
            persist_issue(session_factory, row)
        except Exception as exc:
            with lock:
                failed_prompts.append(_failed_prompt_entry(prompt_id, exc))
            return

        # 落库后锁内复核：消除双模型均通过预检的 TOCTOU
        compensate = False
        lock_model_to_db: str | None = None
        with lock:
            if reason_model is None:
                reason_model = model
                lock_model_to_db = model
                persisted_count += 1
                logger.info(
                    "[优化分析] 理由落库成功 analysis_id=%s prompt_id=%s "
                    "已成功=%s/%s",
                    analysis_id,
                    prompt_id,
                    persisted_count,
                    reason_total,
                )
            elif model != reason_model:
                compensate = True
                failed_prompts.append(
                    {
                        "prompt_id": prompt_id,
                        "code": "reason_model_mismatch",
                        "message": "优化理由批次模型不一致",
                    }
                )
            else:
                persisted_count += 1
                logger.info(
                    "[优化分析] 理由落库成功 analysis_id=%s prompt_id=%s "
                    "已成功=%s/%s",
                    analysis_id,
                    prompt_id,
                    persisted_count,
                    reason_total,
                )

        if compensate:
            try:
                _delete_persisted_issue(
                    session_factory,
                    analysis_id=analysis_id,
                    prompt_id=prompt_id,
                )
            except Exception:
                logger.warning(
                    "[优化分析] 错模 issue 补偿删除失败 analysis_id=%s "
                    "prompt_id=%s",
                    analysis_id,
                    prompt_id,
                    exc_info=True,
                )
            return

        if lock_model_to_db is not None:
            try:
                _persist_analysis_reason_model(
                    session_factory, analysis_id, lock_model_to_db
                )
            except Exception:
                logger.warning(
                    "[优化分析] 首胜 reason_model 落库失败 analysis_id=%s "
                    "model=%s",
                    analysis_id,
                    lock_model_to_db,
                    exc_info=True,
                )

    with ThreadPoolExecutor(max_workers=workers) as executor:
        futures = [
            executor.submit(_process_one, evaluated)
            for evaluated in ordered_issues
        ]
        for future in as_completed(futures):
            # worker 内已消化业务失败；此处仅暴露意外错误
            future.result()

    return persisted_count, reason_model, failed_prompts


def run_analysis_pipeline(
    session_factory: Callable[[], Session],
    analysis_id: int,
    *,
    reason_generator: OptimizationReasonGenerator | None = None,
) -> str:
    """认领 → 事务外范围/判定/证据/理由（成功即落库）→ 终态短事务收尾。

    返回 ``succeeded`` / ``failed`` / ``skipped``，供 Actor 按真实业务结果打日志。
    """
    generator = reason_generator
    logger.info("[优化分析] 开始执行 analysis_id=%s", analysis_id)

    db = session_factory()
    try:
        claimed = claim_analysis(db, analysis_id)
        if claimed is None:
            db.rollback()
            logger.info(
                "[优化分析] 认领跳过 analysis_id=%s（非 pending 或已处理）",
                analysis_id,
            )
            return "skipped"
        project_id = int(claimed.project_id)
        period_end = claimed.period_end
        db.commit()
        logger.info(
            "[优化分析] 认领成功 analysis_id=%s project_id=%s",
            analysis_id,
            project_id,
        )
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()

    ordered_issues: list[EvaluatedIssue] = []
    finalize_monitor_run_ids: list[int] = []
    pipeline_reason_model: str | None = None

    try:
        db = session_factory()
        try:
            scope = select_analysis_scope(
                db, project_id=project_id, period_end=period_end
            )
        finally:
            db.close()

        finalize_monitor_run_ids = list(scope.monitor_run_ids)
        logger.info(
            "[优化分析] 范围选择完成 analysis_id=%s project_id=%s "
            "monitor_run_count=%s period_start=%s period_end=%s",
            analysis_id,
            project_id,
            len(scope.monitor_run_ids),
            scope.period_start,
            scope.period_end,
        )

        if not scope.monitor_run_ids:
            summary = build_error_summary(
                message=_NO_ELIGIBLE_RUN_SUMMARY,
                stage="pipeline",
            )
            db = session_factory()
            try:
                fail_analysis(db, analysis_id, summary)
                db.commit()
            except Exception:
                db.rollback()
                raise
            finally:
                db.close()
            logger.info(
                "[优化分析] 终态 failed analysis_id=%s project_id=%s "
                "stage=%s exc_type=- 原因=无合格监测 Run",
                analysis_id,
                project_id,
                summary["stage"],
            )
            return "failed"

        db = session_factory()
        try:
            evaluated_issues = evaluate_project_platforms(
                db, project_id=project_id, scope=scope
            )
        finally:
            db.close()

        logger.info(
            "[优化分析] 平台评价完成 analysis_id=%s project_id=%s "
            "待优化问题数=%s",
            analysis_id,
            project_id,
            len(evaluated_issues),
        )

        if not evaluated_issues:
            db = session_factory()
            try:
                analysis = analysis_repo.get_by_id(db, analysis_id)
                if analysis is None:
                    return "skipped"
                publish_succeeded(
                    db,
                    analysis,
                    monitor_run_ids=scope.monitor_run_ids,
                    issues=[],
                    reason_model=None,
                )
                db.commit()
            except Exception:
                db.rollback()
                raise
            finally:
                db.close()
            logger.info(
                "[优化分析] 终态 succeeded analysis_id=%s project_id=%s 问题数=0",
                analysis_id,
                project_id,
            )
            _publish_succeeded_projection(session_factory, analysis_id)
            return "succeeded"

        db = session_factory()
        try:
            analysis_meta = analysis_repo.get_by_id(db, analysis_id)
            if analysis_meta is None:
                return "skipped"
            meta_analysis_id = int(analysis_meta.id)
            meta_project_id = int(analysis_meta.project_id)
            meta_target_brand_id = int(analysis_meta.target_brand_id)
            meta_tenant_id = analysis_meta.tenant_id
        finally:
            db.close()

        if generator is None:
            generator = build_default_optimization_reason_generator()

        db = session_factory()
        try:
            evidence_bundle = load_optimization_reason_evidence(
                db,
                project_id=meta_project_id,
                target_brand_id=meta_target_brand_id,
                monitor_run_ids=scope.monitor_run_ids,
                prompt_ids=[item.prompt_id for item in evaluated_issues],
            )
        finally:
            db.close()

        analyzed_at = now_store()
        reason_total = len(evaluated_issues)
        ordered_issues = sorted(
            evaluated_issues, key=lambda item: int(item.prompt_id)
        )
        concurrency = _reason_concurrency()
        logger.info(
            "[优化分析] 理由生成开始 analysis_id=%s 总数=%s 并发=%s",
            analysis_id,
            reason_total,
            concurrency,
        )

        persisted, pipeline_reason_model, failed_prompts = (
            _generate_reasons_parallel(
                session_factory=session_factory,
                generator=generator,
                ordered_issues=ordered_issues,
                analysis_id=meta_analysis_id,
                project_id=meta_project_id,
                target_brand_id=meta_target_brand_id,
                tenant_id=meta_tenant_id,
                monitor_run_ids=scope.monitor_run_ids,
                period_start=scope.period_start,
                period_end=scope.period_end,
                evidence_bundle=evidence_bundle,
                analyzed_at=analyzed_at,
                concurrency=concurrency,
            )
        )

        logger.info(
            "[优化分析] 理由生成完成 analysis_id=%s 成功数=%s/%s 失败数=%s",
            analysis_id,
            persisted,
            reason_total,
            len(failed_prompts),
        )

        db = session_factory()
        try:
            analysis = analysis_repo.get_by_id(db, analysis_id)
            if analysis is None:
                return "skipped"
            if persisted == 0:
                summary = build_partial_reason_error_summary(
                    passed=0,
                    total=reason_total,
                    failed_prompts=failed_prompts,
                )
                fail_analysis(db, analysis_id, summary)
                db.commit()
                logger.info(
                    "[优化分析] 终态 failed analysis_id=%s project_id=%s "
                    "stage=%s 成功数=0/%s",
                    analysis_id,
                    project_id,
                    summary.get("stage"),
                    reason_total,
                )
                return "failed"

            error_summary = None
            if failed_prompts:
                error_summary = build_partial_reason_error_summary(
                    passed=persisted,
                    total=reason_total,
                    failed_prompts=failed_prompts,
                )
            finalize_analysis(
                db,
                analysis,
                monitor_run_ids=scope.monitor_run_ids,
                reason_model=pipeline_reason_model,
                status="succeeded",
                error_summary=error_summary,
            )
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()
        logger.info(
            "[优化分析] 终态 succeeded analysis_id=%s project_id=%s 问题数=%s",
            analysis_id,
            project_id,
            persisted,
        )
        _publish_succeeded_projection(session_factory, analysis_id)
        return "succeeded"
    except Exception as exc:
        db = session_factory()
        try:
            analysis = analysis_repo.get_by_id(db, analysis_id)
            if analysis is None:
                return "skipped"
            existing_issues = issue_repo.list_by_analysis(
                db, project_id=project_id, analysis_id=analysis_id
            )
            if existing_issues:
                persisted_ids = {int(item.prompt_id) for item in existing_issues}
                aborted: list[dict[str, Any]] = []
                for item in ordered_issues:
                    prompt_id = int(item.prompt_id)
                    if prompt_id in persisted_ids:
                        continue
                    aborted.append(
                        {
                            "prompt_id": prompt_id,
                            "code": "pipeline_aborted",
                            "message": "优化分析流水线中断",
                        }
                    )
                # D5 / §5.2：无未完成/失败项时不得写空 failed_prompts 或「成功 N/N」
                summary = None
                if aborted:
                    total = (
                        len(ordered_issues)
                        if ordered_issues
                        else len(existing_issues)
                    )
                    summary = build_partial_reason_error_summary(
                        passed=len(existing_issues),
                        total=total,
                        failed_prompts=aborted,
                        stage="pipeline",
                    )
                finalize_reason_model = (
                    pipeline_reason_model
                    if pipeline_reason_model is not None
                    else analysis.reason_model
                )
                finalize_analysis(
                    db,
                    analysis,
                    monitor_run_ids=finalize_monitor_run_ids,
                    reason_model=finalize_reason_model,
                    status="succeeded",
                    error_summary=summary,
                )
                db.commit()
                logger.info(
                    "[优化分析] 终态 succeeded analysis_id=%s project_id=%s "
                    "stage=pipeline 已落库=%s（异常收尾）",
                    analysis_id,
                    project_id,
                    len(existing_issues),
                )
                _publish_succeeded_projection(session_factory, analysis_id)
                return "succeeded"

            summary = build_diagnostic_error_summary(
                _sanitize_error_summary(exc),
                stage=_optimization_error_stage(exc),
                exc=exc,
            )
            fail_analysis(db, analysis_id, summary)
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()
        logger.info(
            "[优化分析] 终态 failed analysis_id=%s project_id=%s "
            "stage=%s exc_type=%s error_summary=%s",
            analysis_id,
            project_id,
            summary.get("stage"),
            summary.get("exc_type"),
            summary.get("message"),
        )
        return "failed"



@dataclass
class BatchEnqueueResult:
    enqueued: int = 0
    skipped_idempotent: int = 0
    skipped_prefilter: int = 0
    skipped_lock: int = 0
    failed: int = 0


def _week_start_store(period_end: datetime) -> datetime:
    """按上海自然周切分 period_end，并返回 UTC 存储时刻。"""
    local = to_store(period_end).astimezone(ZoneInfo("Asia/Shanghai"))
    week_start = (local - timedelta(days=local.weekday())).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    return to_store(week_start)


def _resolve_active_target_brand_id(db: Session, project_id: int) -> int | None:
    brand = db.execute(
        select(Brand).where(
            Brand.project_id == project_id,
            Brand.brand_type == "target",
            Brand.status == "active",
            Brand.is_deleted.is_(False),
        )
    ).scalars().first()
    if brand is None:
        return None
    return int(brand.id)


def ensure_optimization_analysis_broker_available() -> None:
    """生成分发器不可用时抛 50343；委托公共预检。"""
    from app.geo_generate.services.generation_dispatch import (
        ensure_generation_broker_available,
    )

    ensure_generation_broker_available()


def trigger_manual_run(
    db: Session,
    *,
    project_id: int,
    period_end: datetime | None = None,
    dispatch: Callable[[int], None] | None = None,
) -> OptimizationAnalysis:
    """人工重跑：建 pending 并投递 analyze；绕过周幂等与 pre-filter。

    同项目存在 pending/running 时拒绝新建（40948）。
    """
    from app.geo_generate.services.scope import require_target_brand
    from app.geo_monitoring.services.tenant_access import ensure_project_tenant_access

    ensure_project_tenant_access(db, project_id)
    ensure_optimization_analysis_broker_available()

    in_progress = analysis_repo.get_in_progress_analysis(db, project_id=project_id)
    if in_progress is not None:
        logger.warning(
            "[优化分析] 人工触发冲突 project_id=%s 进行中 id=%s status=%s",
            project_id,
            in_progress.id,
            in_progress.status,
        )
        raise BusinessException(
            message="优化分析任务执行中",
            code=40948,
            status_code=409,
            data={"id": int(in_progress.id), "status": str(in_progress.status)},
        )

    brand = require_target_brand(db, project_id)
    end = to_store(period_end) if period_end is not None else now_store()
    start = end - timedelta(days=7)
    project = db.get(MonitorProject, project_id)

    if dispatch is None:
        from app.worker.actors.optimization_analysis import (
            analyze_optimization_analysis,
        )

        dispatch = analyze_optimization_analysis.send

    logger.info(
        "[优化分析] 人工触发受理 project_id=%s 将创建 pending 批次",
        project_id,
    )
    analysis = analysis_repo.create_analysis(
        db,
        project_id=project_id,
        target_brand_id=int(brand.id),
        period_start=start,
        period_end=end,
        monitor_run_ids=[],
        status="pending",
        tenant_id=getattr(project, "tenant_id", None),
    )
    db.commit()
    try:
        dispatch(int(analysis.id))
    except Exception as exc:
        logger.error(
            "[优化分析] 投递失败 analysis_id=%s project_id=%s stage=dispatch "
            "exc_type=%s",
            analysis.id,
            project_id,
            type(exc).__name__,
        )
        raise
    logger.info(
        "[优化分析] 投递成功 analysis_id=%s project_id=%s 队列=optimization_analysis",
        analysis.id,
        project_id,
    )
    return analysis


def ensure_initial_optimization_analysis(
    db: Session,
    *,
    project_id: int,
    dispatch: Callable[[int], None] | None = None,
) -> str:
    """冷启动：无任何分析记录时异步建批；返回 analysis_run_status。

    调用方须已确认无成功批次。有 pending/running/failed 时只投影状态，不新建。
    broker 不可用时返回 ``none``（不抛 503），避免工作台 GET 不可读。
    """
    latest = analysis_repo.get_latest_analysis(db, project_id=project_id)
    if latest is not None:
        return str(latest.status)
    try:
        trigger_manual_run(db, project_id=project_id, dispatch=dispatch)
    except BusinessException as exc:
        if int(exc.code) == 50343:
            return "none"
        raise
    return "pending"


def enqueue_weekly_batch(
    db: Session,
    *,
    period_end: datetime,
    dispatch: Callable[[int], None],
) -> BatchEnqueueResult:
    """扫 active 项目：周幂等 / pre-filter → 建 pending → dispatch；单项目隔离。"""
    result = BatchEnqueueResult()
    week_start = _week_start_store(period_end)
    week_key = week_start.date().isoformat()
    period_start = period_end - timedelta(days=7)

    projects = list(
        db.execute(
            select(MonitorProject).where(
                MonitorProject.status == "active",
                MonitorProject.is_deleted.is_(False),
            )
        )
        .scalars()
        .all()
    )

    for project in projects:
        project_id = int(project.id)
        try:
            if not analysis_repo.try_advisory_week_lock(
                db, project_id=project_id, week_key=week_key
            ):
                result.skipped_lock += 1
                continue
            if analysis_repo.has_non_failed_analysis_in_week(
                db, project_id=project_id, week_start=week_start
            ):
                result.skipped_idempotent += 1
                continue

            scope = select_analysis_scope(
                db, project_id=project_id, period_end=period_end
            )
            if not scope.monitor_run_ids:
                result.skipped_prefilter += 1
                continue

            target_brand_id = _resolve_active_target_brand_id(db, project_id)
            if target_brand_id is None:
                result.failed += 1
                logger.warning(
                    "optimization weekly batch skip project without target brand: %s",
                    project_id,
                )
                continue

            analysis = analysis_repo.create_analysis(
                db,
                project_id=project_id,
                target_brand_id=target_brand_id,
                period_start=period_start,
                period_end=period_end,
                monitor_run_ids=[],
                status="pending",
                tenant_id=project.tenant_id,
            )
            db.commit()
            analysis_id = int(analysis.id)
        except Exception as exc:
            db.rollback()
            result.failed += 1
            logger.error(
                "[优化分析] 周批次建行失败 project_id=%s stage=pipeline "
                "exc_type=%s",
                project_id,
                type(exc).__name__,
            )
            continue

        # 投递独立于建行事务：pending 行已提交，rollback 无法撤销；投递失败时
        # 条件置 failed，消除孤儿 pending，并使下次批次不被周幂等屏蔽。
        try:
            dispatch(analysis_id)
        except Exception as exc:
            result.failed += 1
            logger.error(
                "[优化分析] 周批次投递失败 project_id=%s analysis_id=%s "
                "stage=dispatch exc_type=%s",
                project_id,
                analysis_id,
                type(exc).__name__,
            )
            db.rollback()
            try:
                if fail_pending_analysis(
                    db,
                    analysis_id,
                    build_error_summary(
                        message=_DISPATCH_FAILED_SUMMARY,
                        stage="dispatch",
                        exc=exc,
                    ),
                ):
                    db.commit()
                else:
                    # 已非 pending（消息实际已入队并被 actor 认领）→ 不干预
                    db.rollback()
            except Exception as mark_exc:
                db.rollback()
                logger.error(
                    "[优化分析] 投递失败后置 failed 失败 project_id=%s "
                    "analysis_id=%s stage=dispatch exc_type=%s",
                    project_id,
                    analysis_id,
                    type(mark_exc).__name__,
                )
            continue
        result.enqueued += 1
    return result
