"""二期竞争周期报告第 3 章：基于监测事实的 LLM 信源优化分析（报告专用）。

职责边界：
- 输入只来自监测域确定性事实：调用方传入的脱敏事实包（第 1 章指标 + 第 2 章
  作品引用事实）；不导入、不读取 ``geo_generate``、``OptimizationAnalysis``、
  ``GenerateArticle`` 或已废弃的生成域报告投影；
- 调用复用的 Agent LLM 客户端（provider / base URL / 模型 / 密钥仍来自
  ``AGENT_LLM_*``），报告专用开关、超时与重试由 ``Settings`` 提供；
- 结构化结果必须通过候选边界校验；本模块不持有 ``Session``、不执行数据库写入；
- 输入快照、日志与异常不包含完整 Prompt、原始回答正文、完整作品 URL、密钥或 token。
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from pydantic import ValidationError

from app.core.config import get_settings
from app.core.llm_failure_log import LLMCallContext, LLMFailureSource
from app.geo_monitoring.agents.llm import (
    DEFAULT_MAX_INPUT_CHARS,
    AgentLLMClient,
    AgentLLMError,
    AgentLLMFailure,
    AgentLLMRequest,
)
from app.geo_monitoring.agents.schemas import (
    ReportSourceOptimizationOutput,
    ReportSourceOptimizationPriority,
)
from app.geo_monitoring.reports.competitive_periodic_model import (
    SECTION_STATUS_COMPLETE,
    SECTION_STATUS_NOT_CONFIGURED,
    section_status,
)

REPORT_SOURCE_OPTIMIZATION_TEMPLATE_KEY = "report_source_optimization"
REPORT_SOURCE_OPTIMIZATION_SCHEMA_VERSION = "1.0"

# 无已发布作品引用事实时第 3 章固定提示文案（全局约束；此时不调用 LLM）
NO_PUBLISHED_SOURCE_MESSAGE = "缺少已发布作品引用事实，无法形成信源优化分析"

_PRIORITY_RANK = {
    priority.value: index for index, priority in enumerate(ReportSourceOptimizationPriority)
}

# 事实包根节点（固定契约，不得增删改名）
_SNAPSHOT_ROOT_KEYS = (
    "schema_version",
    "report",
    "chapter1_metrics",
    "chapter2_work_citations",
    "source_candidates",
)


class ReportSourceOptimizationError(Exception):
    """报告 LLM 信源优化调用失败（配置 / 传输 / 解析 / 校验），消息只保留脱敏摘要。"""


class ReportSourceOptimizationValidationError(ReportSourceOptimizationError):
    """结构化输出未通过候选边界校验。"""


def canonical_json_hash(payload: dict[str, Any]) -> str:
    """输入快照的规范 JSON SHA256（键序无关，作为重试复用判据）。"""
    return hashlib.sha256(
        json.dumps(
            payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
    ).hexdigest()


def validate_report_source_optimization(
    *,
    result_json: dict[str, Any],
    fact_snapshot: dict[str, Any],
) -> dict[str, Any]:
    """校验结构化输出：Schema + 候选边界；返回规范化的 ``model_dump(mode="json")``。

    跨字段规则：数组内 ``source_key`` 不重复；``source_key`` 必须属于候选集合；
    ``expected_platforms`` 必须是对应候选平台子集；优先级行按 P0 → P2 排序。
    错误信息不携带具体字段值，避免把 LLM 输出正文写入报告与失败日志。
    """
    try:
        output = ReportSourceOptimizationOutput.model_validate(result_json)
    except ValidationError as exc:
        error_type = exc.errors()[0]["type"] if exc.errors() else "validation_error"
        raise ReportSourceOptimizationValidationError(
            f"报告 LLM 输出校验失败（{error_type}）"
        ) from exc

    candidates = {
        str(item["source_key"]): item
        for item in fact_snapshot.get("source_candidates") or []
        if item.get("source_key")
    }

    def _check_rows(rows: list[Any], kind: str) -> None:
        seen: set[str] = set()
        for row in rows:
            key = row.source_key
            if key in seen:
                raise ReportSourceOptimizationValidationError(
                    f"报告 LLM 输出校验失败（{kind} 内 source_key 重复）"
                )
            seen.add(key)
            if key not in candidates:
                raise ReportSourceOptimizationValidationError(
                    f"报告 LLM 输出校验失败（{kind} 引用候选集合外的 source_key）"
                )
            allowed = set(candidates[key].get("platform_codes") or [])
            for code in row.expected_platforms:
                if code not in allowed:
                    raise ReportSourceOptimizationValidationError(
                        f"报告 LLM 输出校验失败（{kind} 引用候选外平台）"
                    )

    _check_rows(output.priority_rows, "priority_rows")
    _check_rows(output.source_strategies, "source_strategies")

    dumped = output.model_dump(mode="json")
    dumped["priority_rows"].sort(key=lambda row: _PRIORITY_RANK[row["priority"]])
    return dumped


def build_report_source_optimization_fact_snapshot(
    *,
    report: Any,
    context: dict[str, Any],
) -> dict[str, Any]:
    """由确定性 context 构造脱敏事实包（报告 LLM 输入）。

    只保留报告元数据、第 1 章聚合指标与状态、第 2 章作品引用聚合与候选信源；
    不含完整 Prompt、回答正文、作品完整 URL、密钥或 token。超过 Agent LLM
    全局输入上限时按候选引用数降序、域名升序截断，并在
    ``chapter2_work_citations`` 记录截断元数据。
    """
    report_meta = context.get("report_meta") or {}
    data_scope = context.get("data_scope") or {}
    overview = context.get("overview") or {}
    comparison = context.get("periodic_comparison") or {}
    trend = context.get("trend_series") or {}
    platforms = context.get("platform_snapshots") or {}
    competitor = context.get("competitor_board") or {}
    work_citation = context.get("work_citation_tracking") or {}
    source_stats = work_citation.get("source_stats") or []

    chapter1_metrics = {
        "data_completeness": data_scope.get("data_completeness"),
        "kpis": [
            {
                "key": item.get("key"),
                "label": item.get("label"),
                "current": item.get("current"),
                "previous": item.get("previous"),
                "change": item.get("change"),
                "comparable": item.get("comparable"),
                "reason": item.get("reason"),
            }
            for item in overview.get("kpis") or []
        ],
        "periodic_comparison": {
            "comparable": comparison.get("comparable"),
            "reason_code": comparison.get("reason_code"),
            "rows": [
                {
                    "key": item.get("key"),
                    "label": item.get("label"),
                    "current": item.get("current"),
                    "previous": item.get("previous"),
                    "change": item.get("change"),
                    "comparable": item.get("comparable"),
                }
                for item in comparison.get("rows") or []
            ],
        },
        "trend_gaps": trend.get("gaps"),
        "platform_snapshots": [
            {
                "platform_code": item.get("platform_code"),
                "platform_name": item.get("platform_name"),
                "brand_mention_rate": (item.get("analysis") or {}).get(
                    "brand_mention_rate"
                ),
                "best": item.get("best"),
                "weak": item.get("weak"),
            }
            for item in platforms.get("platforms") or []
        ],
        "competitor_board": {
            # 只转发统一竞品看板的确定性字段：brand_id、分子、品牌专属分母、
            # 状态、率与综合排名；不重新查 Brand/Observation 或旧聚合 JSON。
            "brand_comparison_fingerprint": competitor.get(
                "brand_comparison_fingerprint"
            ),
            "metric_definition_fingerprint": competitor.get(
                "metric_definition_fingerprint"
            ),
            "target": {
                "brand_id": (competitor.get("target") or {}).get("brand_id"),
                "brand_name": (competitor.get("target") or {}).get("brand_name"),
                "mention_count": (competitor.get("target") or {}).get("mention_count"),
                "eligible_answer_count": (competitor.get("target") or {}).get(
                    "eligible_answer_count"
                ),
                "data_status": (competitor.get("target") or {}).get("data_status"),
                "mention_rate": (competitor.get("target") or {}).get("mention_rate"),
                "share_of_voice": (competitor.get("target") or {}).get("share_of_voice"),
                "comprehensive_rank": (competitor.get("target") or {}).get(
                    "comprehensive_rank"
                ),
            },
            "competitors": [
                {
                    "brand_id": item.get("brand_id"),
                    "brand_name": item.get("brand_name"),
                    "mention_count": item.get("mention_count"),
                    "eligible_answer_count": item.get("eligible_answer_count"),
                    "data_status": item.get("data_status"),
                    "mention_rate": item.get("mention_rate"),
                    "share_of_voice": item.get("share_of_voice"),
                    "comprehensive_rank": item.get("comprehensive_rank"),
                }
                for item in competitor.get("competitors") or []
            ],
        },
    }

    work_overview = work_citation.get("overview") or {}
    query_scope = work_citation.get("query_scope") or {}
    chapter2_work_citations = {
        "work_count": work_overview.get("work_count"),
        "cited_work_count": work_overview.get("cited_work_count"),
        "citation_count": work_overview.get("citation_count"),
        "citation_rate": work_overview.get("citation_rate"),
        "query_scope": query_scope.get("status"),
    }

    candidates = [
        {
            "source_key": str(row["source_key"]),
            "source_name": row.get("source_name"),
            "source_type": row.get("source_type"),
            "source_type_name": row.get("source_type_name"),
            "work_count": row.get("work_count"),
            "cited_work_count": row.get("cited_work_count"),
            "citation_count": row.get("citation_count"),
            "citation_rate": row.get("citation_rate"),
            "citing_prompt_count": row.get("citing_prompt_count"),
            "platform_codes": sorted(row.get("platform_codes") or []),
            "data_scope": row.get("data_scope"),
        }
        for row in source_stats
        if row.get("source_key")
    ]

    def _assemble(candidate_rows: list[dict[str, Any]]) -> dict[str, Any]:
        return {
            "schema_version": REPORT_SOURCE_OPTIMIZATION_SCHEMA_VERSION,
            "report": {
                "report_id": getattr(report, "id", None),
                "title": report_meta.get("title"),
                "report_type": report_meta.get("report_type"),
                "period_label": report_meta.get("period_label"),
                "period_start": report_meta.get("period_start"),
                "period_end": report_meta.get("period_end"),
                "timezone": report_meta.get("timezone"),
                "template_code": data_scope.get("template_code"),
                "data_completeness": data_scope.get("data_completeness"),
            },
            "chapter1_metrics": chapter1_metrics,
            "chapter2_work_citations": {
                **chapter2_work_citations,
                "candidate_truncated": False,
                "candidate_original_count": len(candidate_rows),
                "candidate_retained_count": len(candidate_rows),
            },
            "source_candidates": candidate_rows,
        }

    snapshot = _assemble(candidates)
    if len(json.dumps(snapshot, ensure_ascii=False)) <= DEFAULT_MAX_INPUT_CHARS:
        return snapshot

    # 超限：按候选引用数降序、域名升序截断（保留最多数量的前缀）
    ordered = sorted(
        candidates,
        key=lambda item: (
            -(item.get("citation_count") if item.get("citation_count") is not None else -1),
            item["source_key"],
        ),
    )
    retained: list[dict[str, Any]] = []
    for candidate in ordered:
        probe = _assemble([*retained, candidate])
        if len(json.dumps(probe, ensure_ascii=False)) > DEFAULT_MAX_INPUT_CHARS:
            break
        retained.append(candidate)
    truncated = _assemble(retained)
    truncated["chapter2_work_citations"].update(
        {
            "candidate_truncated": True,
            "candidate_original_count": len(candidates),
            "candidate_retained_count": len(retained),
        }
    )
    return truncated


async def generate_report_source_optimization(
    *,
    report: Any,
    fact_snapshot: dict[str, Any],
    llm_client: AgentLLMClient,
) -> tuple[dict[str, Any], AgentLLMResult]:
    """事务外调用 Agent LLM 并返回校验后的结构化结果；不持有 Session。

    报告专用开关关闭时抛出可审计的配置错误（有候选信源时报告必须失败，
    不得静默交付空的第 3 章）。配置 / 传输 / 解析 / 校验失败统一转换为
    ``ReportSourceOptimizationError``，错误信息只保留脱敏摘要。
    """
    settings = get_settings()
    if not settings.REPORT_SOURCE_OPTIMIZATION_LLM_ENABLED:
        raise ReportSourceOptimizationError(
            "报告 LLM 信源优化分析开关已关闭（REPORT_SOURCE_OPTIMIZATION_LLM_ENABLED=false），"
            "存在候选信源时无法生成第 3 章，报告失败"
        )

    input_hash = canonical_json_hash(fact_snapshot)
    failure_context = LLMCallContext.new(
        source=LLMFailureSource.GEO_MONITORING_REPORT,
        operation="report_source_optimization",
        biz_type="geo_report",
        biz_id=str(getattr(report, "id", "")),
        project_id=getattr(report, "project_id", None),
        tenant_id=getattr(report, "tenant_id", None),
    )
    request = AgentLLMRequest(
        template_key=REPORT_SOURCE_OPTIMIZATION_TEMPLATE_KEY,
        variables={
            "fact_snapshot_json": json.dumps(
                fact_snapshot, ensure_ascii=False, sort_keys=True
            )
        },
        output_schema=ReportSourceOptimizationOutput,
        agent_code="report_source_optimization",
        request_id=f"report-{getattr(report, 'id', '')}-source-optimization-{input_hash[:12]}",
        failure_context=failure_context,
    )
    try:
        result = await llm_client.generate_structured(request)
    except AgentLLMError as exc:
        raise ReportSourceOptimizationError(
            f"报告 LLM 调用失败（{exc.category.value}，attempts={exc.attempts}）"
        ) from exc
    if isinstance(result, AgentLLMFailure):
        raise ReportSourceOptimizationError(
            f"报告 LLM 输出失败（{result.error_code}）"
        )
    validated = validate_report_source_optimization(
        result_json=result.parsed.model_dump(mode="json"),
        fact_snapshot=fact_snapshot,
    )
    return validated, result


def build_report_source_optimization_section(
    *,
    fact_snapshot: dict[str, Any],
    result_json: dict[str, Any] | None,
) -> dict[str, Any]:
    """由已保存的事实包与结构化结果构造第 3 章展示 section（纯函数）。

    确定性列（信源、类型、当前引用）只来自事实包；LLM 只提供总体分析、核心问题、
    策略与建议目标。没有结果且候选为空时返回 ``not_configured`` 完成语义；
    有候选而结果为空属于调用方错误，抛出异常而非伪造 section。
    """
    candidates = fact_snapshot.get("source_candidates") or []
    if result_json is None:
        if candidates:
            raise ReportSourceOptimizationError(
                "存在候选信源但缺少报告 LLM 结果，不能渲染空的第 3 章"
            )
        return {
            "status": section_status(
                SECTION_STATUS_NOT_CONFIGURED,
                "no_published_source_candidates",
                NO_PUBLISHED_SOURCE_MESSAGE,
            ).to_dict(),
            "overall_analysis": None,
            "priority_rows": [],
            "strategy_cards": [],
            "note": NO_PUBLISHED_SOURCE_MESSAGE,
        }

    by_key = {str(item["source_key"]): item for item in candidates}
    # 平台码 → 展示名：只来自事实包第 1 章平台快照（LLM 只能引用输入中已有的平台）
    platform_names = {
        str(item.get("platform_code")): item.get("platform_name")
        for item in (fact_snapshot.get("chapter1_metrics") or {}).get(
            "platform_snapshots"
        )
        or []
    }

    def _platform_text(codes: list[str]) -> str:
        return "、".join(platform_names.get(code, code) for code in codes) if codes else "—"

    priority_rows: list[dict[str, Any]] = []
    for row in result_json.get("priority_rows") or []:
        candidate = by_key.get(row["source_key"]) or {}
        platforms = row.get("expected_platforms") or []
        priority_rows.append(
            {
                "source_key": row["source_key"],
                "source_name": candidate.get("source_name"),
                "source_type": candidate.get("source_type"),
                "source_type_name": candidate.get("source_type_name"),
                "citation_count": candidate.get("citation_count"),
                "priority": row["priority"],
                "core_problem": row["core_problem"],
                "expected_platforms": platforms,
                "expected_platforms_text": _platform_text(platforms),
                "expected_metric": row["expected_metric"],
            }
        )
    strategy_cards: list[dict[str, Any]] = []
    for card in result_json.get("source_strategies") or []:
        candidate = by_key.get(card["source_key"]) or {}
        platforms = card.get("expected_platforms") or []
        strategy_cards.append(
            {
                "source_key": card["source_key"],
                "source_name": candidate.get("source_name"),
                "source_type": candidate.get("source_type"),
                "source_type_name": candidate.get("source_type_name"),
                "citation_count": candidate.get("citation_count"),
                "source_problem": card["source_problem"],
                "how_to_optimize": card["how_to_optimize"],
                "article_plan": card.get("article_plan") or [],
                "expected_platforms": platforms,
                "expected_platforms_text": _platform_text(platforms),
                "expected_metric": card["expected_metric"],
            }
        )
    return {
        "status": section_status(
            SECTION_STATUS_COMPLETE, "complete", "信源优化分析完整"
        ).to_dict(),
        "overall_analysis": result_json["overall_analysis"],
        "priority_rows": priority_rows,
        "strategy_cards": strategy_cards,
        "note": (
            "总体分析与建议由报告 LLM 基于本期监测事实生成；"
            "信源、类型与当前引用来自确定性事实；「建议目标」不是已实现指标"
        ),
    }
