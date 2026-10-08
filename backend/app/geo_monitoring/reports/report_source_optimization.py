"""二期竞争周期报告第 3 章：基于监测事实的 LLM 信源优化分析（报告专用）。

职责边界：
- 输入只来自监测域确定性事实：调用方传入的脱敏事实包（第 1 章指标 + 第 2 章
  作品引用事实）；不导入、不读取 ``geo_generate``、``OptimizationAnalysis``、
  ``GenerateArticle`` 或已废弃的生成域报告投影；
- 调用复用的 Agent LLM 客户端（provider / base URL / 模型 / 密钥仍来自
  ``AGENT_LLM_*``），报告专用开关、超时与重试由 ``Settings`` 提供；
- 生成采用「一次规划 + 每问题一次 detail」：规划只输出总体分析与问题清单；
  每次 detail 只接收一个候选信源，输出五项业务内容；平台字段（expected_platforms）
  未通过允许列表子集校验时，只追加一次有界定向修正（不删除、不替换、不放宽）；
- 结构化结果保存前必须通过 fail-closed 质量校验；本模块不持有 ``Session``、
  不执行数据库写入；
- 输入快照、日志与异常不包含完整 Prompt、原始回答正文、完整作品 URL、密钥或 token；
  校验错误日志只记录字段名与错误类别。
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import unicodedata
from dataclasses import replace
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ValidationError

from app.core.config import get_settings
from app.core.llm_failure_log import (
    LLMCallContext,
    LLMCallFailureRecord,
    LLMFailureSource,
    build_llm_failure_sink,
)
from app.core.timezone import now_store
from app.geo_monitoring.agents.llm import (
    DEFAULT_MAX_INPUT_CHARS,
    AgentLLMClient,
    AgentLLMError,
    AgentLLMFailure,
    AgentLLMRequest,
    AgentLLMResult,
)
from app.geo_monitoring.agents.prompts import render_prompt
from app.geo_monitoring.agents.schemas import (
    ReportSourceOptimizationCheckpoint,
    ReportSourceOptimizationIssueOutput,
    ReportSourceOptimizationPlanOutput,
)
from app.geo_monitoring.reports.competitive_periodic_model import (
    SECTION_STATUS_COMPLETE,
    SECTION_STATUS_NOT_CONFIGURED,
    section_status,
)

REPORT_SOURCE_OPTIMIZATION_PLAN_TEMPLATE_KEY = "report_source_optimization_plan"
REPORT_SOURCE_OPTIMIZATION_ISSUE_TEMPLATE_KEY = "report_source_optimization_issue"
REPORT_SOURCE_OPTIMIZATION_SCHEMA_VERSION = "2.0"
logger = logging.getLogger(__name__)

# 无已发布作品引用事实时第 3 章固定提示文案（全局约束；此时不调用 LLM）
NO_PUBLISHED_SOURCE_MESSAGE = "缺少已发布作品引用事实，无法形成信源优化分析"

# 业务报告可见内容禁用词：Prompt 输出校验与 HTML 渲染最终防线共用同一词表，
# 不得维护两套。底层审计字段与内部生命周期状态允许存在，但不得进入 LLM
# 事实包、Prompt 提示或最终 HTML/PDF 可见文案。
REPORT_FORBIDDEN_VISIBLE_TERMS = (
    "partial",
    "completed",
    "query_scope",
    "查询范围为",
    "引用查询范围部分可用",
    "建议目标",
    "模板：competitive_periodic_v2",
)

# 含糊占位词：整体归一后命中、或两字及以上占位词作为子串出现时拒绝
_EMPTY_ADVICE_TERMS = frozenset({"无", "未知", "待定", "暂无", "n/a", "—"})
_ADVISORY_WORDS = ("建议", "优先", "可", "目标", "争取")
_ABSOLUTE_PROMISE_WORDS = ("必然", "保证", "一定达到")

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
    """结构化输出未通过候选边界或内容质量校验。"""


def canonical_json_hash(payload: dict[str, Any]) -> str:
    """输入快照的规范 JSON SHA256（键序无关，作为重试复用判据）。"""
    return hashlib.sha256(
        json.dumps(
            payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
    ).hexdigest()


def _normalize_advice_text(value: str) -> str:
    """NFKC + 大小写 + 空白与标点归一：用于重复句 / 分句判定。"""
    normalized = unicodedata.normalize("NFKC", value).casefold()
    return re.sub(r"[\W_]+", "", normalized, flags=re.UNICODE)


def _advice_clauses(value: str) -> set[str]:
    """长度不少于 8 个字符的完整分句（按中英文句末标点切分后归一）。"""
    return {
        normalized
        for part in re.split(r"[。；！？!?]", value)
        if len(normalized := _normalize_advice_text(part)) >= 8
    }


def _candidates_by_key(fact_snapshot: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        str(item["source_key"]): item
        for item in fact_snapshot.get("source_candidates") or []
        if item.get("source_key")
    }


def _monitored_platform_codes(fact_snapshot: dict[str, Any]) -> set[str]:
    return {
        str(item.get("platform_code"))
        for item in (fact_snapshot.get("chapter1_metrics") or {}).get(
            "platform_snapshots"
        )
        or []
        if item.get("platform_code")
    }


def _allowed_platform_codes(fact_snapshot: dict[str, Any]) -> list[str]:
    """允许平台 code 列表：唯一事实源为第 1 章平台快照，去重后按字典序稳定排序。"""
    return sorted(_monitored_platform_codes(fact_snapshot))


def _validation_error(category: str, field: str | None = None) -> ReportSourceOptimizationValidationError:
    """脱敏校验错误：只含错误类别与字段名，绝不携带 LLM 原文、域名、Prompt 或 token。"""
    detail = f"（{field} {category}）" if field else f"（{category}）"
    return ReportSourceOptimizationValidationError(
        f"报告 LLM 输出校验失败{detail}"
    )


# 平台子集校验的脱敏错误类别：可进入定向修正指令，但不含 LLM 原文与具体平台值。
# 该错误发生在结构解析成功之后，结构化 repair 不覆盖，因此需要一次定向修正。
PLATFORM_OUTSIDE_ALLOWLIST_CATEGORY = "platform_outside_allowlist"

# 平台字段定向修正指令：只复述脱敏错误类别与硬约束，绝不回填 LLM 原文或被拒绝的值。
_PLATFORM_RETRY_INSTRUCTION_TEMPLATE = (
    "上一次输出的 expected_platforms 未通过平台校验"
    "（错误类别：{category}，即出现允许列表外的平台）。"
    "本次必须重新输出完整五项内容，且 expected_platforms 只能逐字使用上方"
    "「允许的平台 code 列表」中的 platform_code；不得删除后改用列表外的其它平台，"
    "也不得返回 platform_name、中文平台名称、简称或别名。"
)


class _PlatformSubsetError(ReportSourceOptimizationValidationError):
    """expected_platforms 未通过允许列表子集校验；携带脱敏类别供一次定向修正使用。"""

    def __init__(self) -> None:
        super().__init__(
            str(_validation_error("引用报告监测平台外平台", "expected_platforms"))
        )

    category = PLATFORM_OUTSIDE_ALLOWLIST_CATEGORY


def _platform_retry_instruction(category: str) -> str:
    """定向修正指令：只携带脱敏错误类别与硬约束，不复述 LLM 原文或被拒绝的值。"""
    return _PLATFORM_RETRY_INSTRUCTION_TEMPLATE.format(category=category)


class _SourceReferenceError(ReportSourceOptimizationValidationError):
    """字段没有点名当前信源：携带字段名供一次定向修正，不携带原文。"""

    def __init__(self, field: str) -> None:
        super().__init__(str(_validation_error("未指明对应信源", field)))
        self.field = field


def _source_retry_instruction(field: str) -> str:
    return (
        f"上一次输出的 {field} 未指明对应信源。"
        "本次必须重新输出完整五项内容，problem 和 how_to_optimize 必须各自"
        "逐字包含上方问题规划中的完整 source_key；不得用泛指或其它信源替代。"
        "其它内容质量约束和允许的平台 code 列表仍须全部满足。"
    )


def _record_issue_validation_failure(
    *,
    request: AgentLLMRequest,
    result: AgentLLMResult,
    error: ReportSourceOptimizationValidationError,
    started_at: datetime,
) -> None:
    """最终业务校验失败复用现有脱敏审计；审计故障不得遮蔽原始业务错误。"""
    try:
        sink = build_llm_failure_sink()
        if sink is None or request.failure_context is None:
            return
        system_prompt, user_prompt, _version = render_prompt(
            request.template_key, request.variables
        )
        sink(
            LLMCallFailureRecord.from_context(
                request.failure_context,
                # 复用已有表约束：parse 阶段下的业务 validation，不新增枚举/迁移。
                failure_stage="parse",
                error_category="validation",
                error_code="report_issue_validation_failed",
                error_message=str(error),
                rendered_prompt=f"{system_prompt}\n\n{user_prompt}",
                # 保存实际参与业务校验的结构化内容，避免 JSON repair 前的原文掩盖原因。
                raw_response=json.dumps(result.parsed.model_dump(mode="json"), ensure_ascii=False),
                # 成功客户端结果未返回实际传输次数/repair 元数据，不虚构这些计数。
                attempts=0,
                provider=get_settings().AGENT_LLM_PROVIDER,
                model=result.model,
                template_key=request.template_key,
                prompt_version=result.prompt_version,
                prompt_tokens=result.prompt_tokens,
                completion_tokens=result.completion_tokens,
                started_at=started_at,
                finished_at=now_store(),
            )
        )
    except Exception:  # noqa: BLE001
        logger.warning(
            "report issue validation audit failed request_id=%s", request.request_id
        )


def _validate_issue_output(
    *,
    parsed: BaseModel,
    fact_snapshot: dict[str, Any],
    plan_item: dict[str, Any],
    accepted_issues: list[dict[str, Any]],
) -> dict[str, Any]:
    """已解析输出的单问题校验入口：避免在修正路径重复展开参数。"""
    return validate_report_source_optimization_issue(
        issue_json=parsed.model_dump(mode="json"),
        fact_snapshot=fact_snapshot,
        plan_item=plan_item,
        accepted_issues=accepted_issues,
    )


def validate_report_source_optimization_plan(
    *,
    plan_json: dict[str, Any],
    fact_snapshot: dict[str, Any],
) -> dict[str, Any]:
    """校验规划输出：Pydantic 结构 + 候选边界；返回 ``model_dump(mode="json")``。

    规划只允许输出总体分析与问题清单（source_key + priority），不得携带任何
    detail 文案；``source_key`` 必须属于候选集合且不重复。
    """
    try:
        output = ReportSourceOptimizationPlanOutput.model_validate(plan_json)
    except ValidationError as exc:
        error_type = exc.errors()[0]["type"] if exc.errors() else "validation_error"
        raise ReportSourceOptimizationValidationError(
            f"报告 LLM 输出校验失败（{error_type}）"
        ) from exc

    candidates = _candidates_by_key(fact_snapshot)
    seen: set[str] = set()
    for item in output.issue_plan:
        if item.source_key in seen:
            raise _validation_error("source_key 重复", "issue_plan")
        seen.add(item.source_key)
        if item.source_key not in candidates:
            raise _validation_error("引用候选集合外的 source_key", "issue_plan")
    return output.model_dump(mode="json")


def _check_content_field(
    value: str,
    field: str,
    *,
    seen_full: set[str],
    seen_clauses: set[str],
) -> None:
    """单字段内容校验：空 / 占位 / 禁用词 / 绝对承诺 / 重复句与分句。"""
    normalized = _normalize_advice_text(value)
    stripped = value.strip().casefold()
    if not normalized or normalized in _EMPTY_ADVICE_TERMS or stripped in _EMPTY_ADVICE_TERMS:
        raise _validation_error("内容为空或占位文案", field)
    for placeholder in _EMPTY_ADVICE_TERMS:
        if len(placeholder) >= 2 and placeholder in value:
            raise _validation_error("内容为空或占位文案", field)
    folded = value.casefold()
    for term in REPORT_FORBIDDEN_VISIBLE_TERMS:
        if term in folded:
            raise _validation_error("含禁用技术状态词", field)
    for word in _ABSOLUTE_PROMISE_WORDS:
        if word in value:
            raise _validation_error("含绝对承诺措辞", field)
    if normalized in seen_full:
        raise _validation_error("与已有文案重复", field)
    seen_full.add(normalized)
    for clause in _advice_clauses(value):
        if clause in seen_clauses:
            raise _validation_error("分句与已有文案重复", field)
        seen_clauses.add(clause)


def validate_report_source_optimization_issue(
    *,
    issue_json: dict[str, Any],
    fact_snapshot: dict[str, Any],
    plan_item: dict[str, Any],
    accepted_issues: list[dict[str, Any]],
) -> dict[str, Any]:
    """校验单问题 detail 输出（fail-closed），返回 trim 后的 ``model_dump(mode="json")``。

    依次执行：Pydantic 结构 / 长度 / extra=forbid → 信源与优先级边界 →
    平台子集 → 五项内容质量（空话、占位、禁用词、绝对承诺、重复句与分句）→
    职责要求（问题点名信源、优化含执行动作、建议使用建议语气）。
    校验失败不保存该问题；错误信息只含字段名与错误类别。
    """
    try:
        output = ReportSourceOptimizationIssueOutput.model_validate(issue_json)
    except ValidationError as exc:
        error_type = exc.errors()[0]["type"] if exc.errors() else "validation_error"
        raise ReportSourceOptimizationValidationError(
            f"报告 LLM 输出校验失败（{error_type}）"
        ) from exc

    source_key = str(plan_item.get("source_key") or "")
    candidates = _candidates_by_key(fact_snapshot)
    if source_key not in candidates:
        raise _validation_error("引用候选集合外的 source_key", "issue")
    candidate = candidates[source_key]
    monitored = _monitored_platform_codes(fact_snapshot)
    codes = output.expected_platforms
    if not monitored:
        # 事实包没有监测平台：定向修正无法解决，不进入修正流程
        raise _validation_error("引用报告监测平台外平台", "expected_platforms")
    if not set(codes) <= monitored:
        # 只允许严格子集：混合数组、名称、简称与别名一律拒绝，不做交集过滤
        raise _PlatformSubsetError()

    # 已接受问题的归一化文案是跨问题重复判定的唯一基线。
    # 同一 issue 的问题、优化方式和建议可围绕同一主题呼应，不互相参与去重；
    # 文章方向仍保持自身不重复，并同样不能复用已接受问题的文案。
    seen_full: set[str] = set()
    seen_clauses: set[str] = set()
    for accepted in accepted_issues:
        for field in ("problem", "how_to_optimize", "recommendation"):
            value = str(accepted.get(field) or "")
            if value:
                seen_full.add(_normalize_advice_text(value))
                seen_clauses |= _advice_clauses(value)
        for item in accepted.get("article_plan") or []:
            normalized = _normalize_advice_text(str(item))
            if normalized:
                seen_full.add(normalized)
                seen_clauses |= _advice_clauses(str(item))

    article_seen_full = set(seen_full)
    article_seen_clauses = set(seen_clauses)
    for index, item in enumerate(output.article_plan):
        _check_content_field(
            item,
            f"article_plan[{index}]",
            seen_full=article_seen_full,
            seen_clauses=article_seen_clauses,
        )
    for field, value in (
        ("problem", output.problem),
        ("how_to_optimize", output.how_to_optimize),
        ("recommendation", output.recommendation),
    ):
        _check_content_field(
            value,
            field,
            seen_full=set(seen_full),
            seen_clauses=set(seen_clauses),
        )
    article_norm = {_normalize_advice_text(item) for item in output.article_plan}
    if len(article_norm) != len(output.article_plan):
        raise _validation_error("article_plan 内文章方向重复", "article_plan")

    # 职责要求：问题与优化必须点名对应信源；建议必须使用建议语气
    source_refs = [ref for ref in (source_key, str(candidate.get("source_name") or "")) if ref]
    if not any(ref in output.problem for ref in source_refs):
        raise _SourceReferenceError("problem")
    if not any(ref in output.how_to_optimize for ref in source_refs):
        raise _SourceReferenceError("how_to_optimize")
    if not any(word in output.recommendation for word in _ADVISORY_WORDS):
        raise _validation_error("未使用建议语气", "recommendation")

    dumped = output.model_dump(mode="json")
    for key in ("problem", "how_to_optimize", "recommendation"):
        dumped[key] = dumped[key].strip()
    dumped["article_plan"] = [item.strip() for item in dumped["article_plan"]]
    return dumped


def validate_report_source_optimization_checkpoint(
    *,
    checkpoint_json: dict[str, Any],
    fact_snapshot: dict[str, Any],
) -> dict[str, Any]:
    """整体校验 v2 JSON 检查点：结构与候选边界 + 逐问题重放质量校验。

    ``status=complete`` 时每个规划问题必须都有对应 issue；issue 的 source_key
    必须属于规划、priority 必须与规划一致，且逐项通过
    ``validate_report_source_optimization_issue``（对已持久化内容 fail-closed）。
    """
    try:
        checkpoint = ReportSourceOptimizationCheckpoint.model_validate(checkpoint_json)
    except ValidationError as exc:
        error_type = exc.errors()[0]["type"] if exc.errors() else "validation_error"
        raise ReportSourceOptimizationValidationError(
            f"报告 LLM 输出校验失败（{error_type}）"
        ) from exc

    candidates = _candidates_by_key(fact_snapshot)
    plan_keys: list[str] = []
    for item in checkpoint.issue_plan:
        if item.source_key in plan_keys:
            raise _validation_error("source_key 重复", "issue_plan")
        plan_keys.append(item.source_key)
        if item.source_key not in candidates:
            raise _validation_error("引用候选集合外的 source_key", "issue_plan")
    priorities = {item.source_key: item.priority for item in checkpoint.issue_plan}
    if checkpoint.status == "complete":
        saved_keys = {issue.source_key for issue in checkpoint.issues}
        if saved_keys != set(plan_keys):
            raise _validation_error("规划问题未全部完成", "issues")

    accepted: list[dict[str, Any]] = []
    for issue in checkpoint.issues:
        if issue.source_key not in priorities:
            raise _validation_error("含规划外 source_key", "issues")
        if issue.priority != priorities[issue.source_key]:
            raise _validation_error("优先级与规划不一致", "issues")
        accepted.append(
            validate_report_source_optimization_issue(
                issue_json={
                    "problem": issue.problem,
                    "how_to_optimize": issue.how_to_optimize,
                    "article_plan": issue.article_plan,
                    "expected_platforms": issue.expected_platforms,
                    "recommendation": issue.recommendation,
                },
                fact_snapshot=fact_snapshot,
                plan_item={"source_key": issue.source_key, "priority": issue.priority.value},
                accepted_issues=accepted,
            )
        )
    return checkpoint.model_dump(mode="json")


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
    chapter2_work_citations = {
        "work_count": work_overview.get("work_count"),
        "cited_work_count": work_overview.get("cited_work_count"),
        "citation_count": work_overview.get("citation_count"),
        "citation_rate": work_overview.get("citation_rate"),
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


def _ensure_report_llm_enabled() -> None:
    """报告专用开关：有候选信源时开关关闭必须失败，不得静默交付空的第 3 章。"""
    settings = get_settings()
    if not settings.REPORT_SOURCE_OPTIMIZATION_LLM_ENABLED:
        raise ReportSourceOptimizationError(
            "报告 LLM 信源优化分析开关已关闭（REPORT_SOURCE_OPTIMIZATION_LLM_ENABLED=false），"
            "存在候选信源时无法生成第 3 章，报告失败"
        )


async def _generate_structured(
    request: AgentLLMRequest,
    llm_client: AgentLLMClient,
) -> AgentLLMResult:
    """统一调用 Agent LLM：配置 / 传输 / 解析失败转换为脱敏摘要错误。"""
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
    return result


async def generate_report_source_optimization_plan(
    *,
    report: Any,
    fact_snapshot: dict[str, Any],
    llm_client: AgentLLMClient,
) -> tuple[dict[str, Any], AgentLLMResult]:
    """事务外调用 Agent LLM 一次规划：只输出总体分析与问题清单；不持有 Session。"""
    _ensure_report_llm_enabled()
    input_hash = canonical_json_hash(fact_snapshot)
    failure_context = LLMCallContext.new(
        source=LLMFailureSource.GEO_MONITORING_REPORT,
        operation="report_source_optimization_plan",
        biz_type="geo_report",
        biz_id=str(getattr(report, "id", "")),
        project_id=getattr(report, "project_id", None),
        tenant_id=getattr(report, "tenant_id", None),
    )
    request = AgentLLMRequest(
        template_key=REPORT_SOURCE_OPTIMIZATION_PLAN_TEMPLATE_KEY,
        variables={
            "fact_snapshot_json": json.dumps(
                fact_snapshot, ensure_ascii=False, sort_keys=True
            )
        },
        output_schema=ReportSourceOptimizationPlanOutput,
        agent_code="report_source_optimization",
        request_id=f"report-{getattr(report, 'id', '')}-source-optimization-plan-{input_hash[:12]}",
        failure_context=failure_context,
    )
    result = await _generate_structured(request, llm_client)
    validated = validate_report_source_optimization_plan(
        plan_json=result.parsed.model_dump(mode="json"),
        fact_snapshot=fact_snapshot,
    )
    return validated, result


async def generate_report_source_optimization_issue(
    *,
    report: Any,
    fact_snapshot: dict[str, Any],
    plan_item: dict[str, Any],
    accepted_issues: list[dict[str, Any]],
    llm_client: AgentLLMClient,
) -> tuple[dict[str, Any], AgentLLMResult]:
    """事务外调用 Agent LLM 生成单个问题：只携带一个候选信源，不持有 Session。

    请求变量为「全局最小事实 + 单个候选信源 + 该问题规划 + 已使用文案摘要 +
    允许平台 code 列表」；单次请求绝不包含其他候选信源数据。request ID 对
    source_key 取 SHA256 短摘要，日志不暴露原始域名。

    平台子集非法或问题/优化未点名当前信源时，共用一次有界定向修正机会。
    修正输出仍执行全部校验，不删除、替换或放宽；最终失败写脱敏审计并抛错。
    """
    _ensure_report_llm_enabled()
    source_key = str(plan_item.get("source_key") or "")
    candidate = next(
        (
            item
            for item in fact_snapshot.get("source_candidates") or []
            if str(item.get("source_key")) == source_key
        ),
        {},
    )
    input_hash = canonical_json_hash(fact_snapshot)
    source_digest = hashlib.sha256(source_key.encode("utf-8")).hexdigest()[:8]
    request_id = f"report-{getattr(report, 'id', '')}-source-optimization-issue-{source_digest}"
    failure_context = LLMCallContext.new(
        source=LLMFailureSource.GEO_MONITORING_REPORT,
        operation="report_source_optimization_issue",
        request_id=request_id,
        biz_type="geo_report",
        biz_id=str(getattr(report, "id", "")),
        project_id=getattr(report, "project_id", None),
        tenant_id=getattr(report, "tenant_id", None),
    )
    request = AgentLLMRequest(
        template_key=REPORT_SOURCE_OPTIMIZATION_ISSUE_TEMPLATE_KEY,
        variables={
            "global_facts_json": json.dumps(
                {
                    "report": fact_snapshot.get("report"),
                    "chapter1_metrics": fact_snapshot.get("chapter1_metrics"),
                    "chapter2_work_citations": fact_snapshot.get(
                        "chapter2_work_citations"
                    ),
                },
                ensure_ascii=False,
                sort_keys=True,
            ),
            "source_candidate_json": json.dumps(
                candidate, ensure_ascii=False, sort_keys=True
            ),
            "issue_plan_json": json.dumps(
                plan_item, ensure_ascii=False, sort_keys=True
            ),
            "used_texts_json": json.dumps(
                [
                    {
                        "source_key": str(item.get("source_key") or ""),
                        "problem": item.get("problem"),
                        "how_to_optimize": item.get("how_to_optimize"),
                        "article_plan": item.get("article_plan") or [],
                        "recommendation": item.get("recommendation"),
                    }
                    for item in accepted_issues
                ],
                ensure_ascii=False,
                sort_keys=True,
            ),
            # 允许平台 code 列表：与校验共用同一事实源，LLM 只能逐字复制
            "allowed_platform_codes_json": json.dumps(
                _allowed_platform_codes(fact_snapshot), ensure_ascii=False
            ),
            # 平台与信源指向共用一次修正机会；首次生成无修正指令。
            "platform_retry_instruction": "",
            "source_retry_instruction": "",
        },
        output_schema=ReportSourceOptimizationIssueOutput,
        agent_code="report_source_optimization",
        request_id=request_id,
        failure_context=failure_context,
    )
    started_at = now_store()
    result = await _generate_structured(request, llm_client)
    try:
        try:
            validated = _validate_issue_output(
                parsed=result.parsed,
                fact_snapshot=fact_snapshot,
                plan_item=plan_item,
                accepted_issues=accepted_issues,
            )
        except (_PlatformSubsetError, _SourceReferenceError) as exc:
            if isinstance(exc, _PlatformSubsetError):
                variable = "platform_retry_instruction"
                instruction = _platform_retry_instruction(exc.category)
                suffix = "platform-retry"
            else:
                variable = "source_retry_instruction"
                instruction = _source_retry_instruction(exc.field)
                suffix = "source-retry"
            retry_id = f"{request.request_id}-{suffix}"
            request = replace(
                request,
                variables={**request.variables, variable: instruction},
                request_id=retry_id,
                # 修正是一次独立调用：使用新的 call_id 供失败审计幂等落库
                failure_context=LLMCallContext.new(
                    source=LLMFailureSource.GEO_MONITORING_REPORT,
                    operation="report_source_optimization_issue",
                    request_id=retry_id,
                    biz_type="geo_report",
                    biz_id=str(getattr(report, "id", "")),
                    project_id=getattr(report, "project_id", None),
                    tenant_id=getattr(report, "tenant_id", None),
                ),
            )
            started_at = now_store()
            result = await _generate_structured(request, llm_client)
            validated = _validate_issue_output(
                parsed=result.parsed,
                fact_snapshot=fact_snapshot,
                plan_item=plan_item,
                accepted_issues=accepted_issues,
            )
    except ReportSourceOptimizationValidationError as exc:
        _record_issue_validation_failure(
            request=request, result=result, error=exc, started_at=started_at
        )
        raise
    return validated, result


def build_report_source_optimization_section(
    *,
    fact_snapshot: dict[str, Any],
    result_json: dict[str, Any] | None,
    schema_version: str | None = None,
) -> dict[str, Any]:
    """由已保存的事实包与结构化结果构造第 3 章展示 section（纯函数）。

    v2 结果直接消费 ``issues`` 列表，3.1 与 3.2 复用同一问题对象（问题、怎么优化、
    发什么文章、预期上升平台、建议）；确定性列（信源、类型、当前引用）只来自事实包。
    历史 Schema 1.0 结果按 ``source_key`` 只读连接 ``priority_rows`` 与
    ``source_strategies``（problem 优先取 source_problem，缺失取 core_problem；
    recommendation 优先取策略 expected_metric，缺失取优先级行 expected_metric），
    不写回数据库。没有结果且候选为空时返回 ``not_configured`` 完成语义；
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
            "issues": [],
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

    def _display_row(
        source_key: str,
        *,
        priority: Any,
        problem: Any,
        how_to_optimize: Any,
        article_plan: list[str],
        expected_platforms: list[str],
        recommendation: Any,
    ) -> dict[str, Any]:
        candidate = by_key.get(source_key) or {}
        platforms = list(expected_platforms or [])
        return {
            "source_key": source_key,
            "source_name": candidate.get("source_name"),
            "source_type": candidate.get("source_type"),
            "source_type_name": candidate.get("source_type_name"),
            "citation_count": candidate.get("citation_count"),
            "priority": priority,
            "problem": problem,
            "how_to_optimize": how_to_optimize,
            "article_plan": list(article_plan or []),
            "expected_platforms": platforms,
            "expected_platforms_text": _platform_text(platforms),
            "recommendation": recommendation,
        }

    is_v2 = schema_version == "2.0" or "issues" in result_json
    if is_v2:
        issues: list[dict[str, Any]] = []
        for issue in result_json.get("issues") or []:
            issues.append(
                _display_row(
                    str(issue.get("source_key") or ""),
                    priority=issue.get("priority"),
                    problem=issue.get("problem"),
                    how_to_optimize=issue.get("how_to_optimize"),
                    article_plan=issue.get("article_plan") or [],
                    expected_platforms=issue.get("expected_platforms") or [],
                    recommendation=issue.get("recommendation"),
                )
            )
    else:
        # v1 只读适配：按 source_key 连接优先级行与策略卡（不写回数据库）
        priority_by_key = {
            str(row["source_key"]): row for row in result_json.get("priority_rows") or []
        }
        strategy_by_key = {
            str(card["source_key"]): card
            for card in result_json.get("source_strategies") or []
        }
        ordered_keys: list[str] = []
        for row in result_json.get("priority_rows") or []:
            key = str(row["source_key"])
            if key not in ordered_keys:
                ordered_keys.append(key)
        for card in result_json.get("source_strategies") or []:
            key = str(card["source_key"])
            if key not in ordered_keys:
                ordered_keys.append(key)
        issues = []
        for key in ordered_keys:
            row = priority_by_key.get(key) or {}
            card = strategy_by_key.get(key) or {}
            issues.append(
                _display_row(
                    key,
                    priority=row.get("priority"),
                    problem=card.get("source_problem") or row.get("core_problem"),
                    how_to_optimize=card.get("how_to_optimize"),
                    article_plan=card.get("article_plan") or [],
                    expected_platforms=card.get("expected_platforms")
                    or row.get("expected_platforms")
                    or [],
                    recommendation=card.get("expected_metric")
                    or row.get("expected_metric"),
                )
            )
    return {
        "status": section_status(
            SECTION_STATUS_COMPLETE, "complete", "信源优化分析完整"
        ).to_dict(),
        "overall_analysis": result_json["overall_analysis"],
        "issues": issues,
        "note": (
            "信源、类型与当前引用来自监测事实；总体分析与建议由报告 LLM 基于"
            "第 1、2 章事实生成；建议仅供后续优化执行参考。"
        ),
    }
