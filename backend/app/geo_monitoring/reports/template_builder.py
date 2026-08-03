"""结构化报告模板 builder。

把 ``build_report_context()`` 返回的 dict 转换为 ``ReportDocument``：
1. 补充报告简介所需的 prompt_count / platform_count / conversation_count / report_generated_at；
2. 从各平台 ``summary_json.metrics`` 提取 brand_metrics、情感率等扩展指标；
3. 从 sources / prompt_scene_cards 派生平台 Top5、热力图、来源机会等；
4. 仅保留有数据的 section，缺数据的模块直接删除，不输出空壳、不调用 LLM。
"""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import datetime
from decimal import Decimal
from typing import Any

from app.core.timezone import now_store
from app.geo_monitoring.reports.report_model import (
    Heatmap,
    KpiItem,
    RecommendationCard,
    ReportDocument,
    ReportSection,
    SourceCard,
)

# 每个平台引用 Top5 表每页最多展示的平台表数量（分页策略由渲染层落实）。
_PLATFORM_TOP_TABLES_PER_PAGE = 2
# 每个平台引用 Top5 表中每个平台展示的来源条数上限。
_PLATFORM_SOURCE_TOP_N = 5
_PROMPT_HEATMAP_MAX_ROWS = 12
_SOURCE_OPPORTUNITY_MAX = 8

# 梯队（target_rank）竞争力得分映射，须与 analysis/competitors.py 的 _RANK_SCORES 保持一致。
# target_rank = 目标品牌在该问题回答中按「首次出现位置」排序的 1-based 名次（未提及=None）。
# rank>=4 统一记 30 分；未提及不参与高竞争力判定。
TIER_SCORES: dict[int, int] = {1: 100, 2: 70, 3: 50}
_UNKNOWN_PLATFORM_LABEL = "未知平台"


# 梯队含义/枚举/计算说明，供「高/低表现问题场景」模块向用户解释「第 N 梯队」。
def tier_explanation() -> dict[str, str]:
    return {
        "meaning": (
            "梯队表示目标品牌在某个问题场景下、相对竞品的可见位置：把该问题回答中所有被提及"
            "品牌按「首次出现位置」从早到晚排序，目标品牌排在第几位就是第几梯队。"
        ),
        "enum": "第 1 梯队 / 第 2 梯队 / 第 3 梯队 / … / 未提及（回答中未出现目标品牌）",
        "calc": (
            "计算方法：取每个 Prompt×平台 组合的首条有效回答，统计其中被提及品牌的首次出现"
            "位置（从早到晚），目标品牌从 1 开始的排名即其梯队（第 1 梯队、第 2 梯队……）。"
            "第 1/2/3 梯队分别对应 100/70/50 分的竞争力得分，第 4 梯队及以后统一记 30 分；"
            "未被提及的目标品牌不参与高竞争力判定。"
        ),
    }



# ---- 数值/百分比小工具（确定性计算，禁止 LLM 介入） ---------------------------


def _to_decimal(value: Any) -> Decimal:
    if value is None:
        return Decimal("0")
    try:
        return Decimal(str(value))
    except Exception:
        return Decimal("0")


def _rate_percent(value: Any, *, digits: int = 0) -> str:
    percent = (_to_decimal(value) * Decimal("100")).quantize(
        Decimal("1." + ("0" * digits)) if digits > 0 else Decimal("1")
    )
    return f"{percent}%"


def _rate_width(value: Any) -> int:
    percent = int((_to_decimal(value) * Decimal("100")).to_integral_value())
    return max(0, min(100, percent))


def _avg_decimal(values: list[Decimal]) -> Decimal | None:
    cleaned = [value for value in values if value is not None]
    if not cleaned:
        return None
    return sum(cleaned, Decimal("0")) / Decimal(len(cleaned))


def _format_generated_at(completed_at: str | None) -> str:
    if completed_at:
        try:
            return datetime.fromisoformat(completed_at).strftime("%Y-%m-%d")
        except ValueError:
            return completed_at[:10]
    return now_store().strftime("%Y-%m-%d")


# ---- 上下文派生字段 ---------------------------------------------------------


def _prompt_count(context: dict[str, Any]) -> int:
    prompt_ids: set[Any] = set()
    for card in context.get("prompt_scene_cards") or []:
        if card.get("prompt_id") is not None:
            prompt_ids.add(card["prompt_id"])
    for answer in context.get("answers") or []:
        if answer.get("prompt_id") is not None:
            prompt_ids.add(answer["prompt_id"])
    return len(prompt_ids)


def _platform_count(context: dict[str, Any]) -> int:
    return len(context.get("platforms") or [])


def _conversation_count(context: dict[str, Any]) -> int:
    run = context.get("run") or {}
    value = run.get("valid_answer_count")
    if value:
        try:
            return int(value)
        except (TypeError, ValueError):
            pass
    return len(context.get("answers") or [])


def _platform_metrics(platform: dict[str, Any]) -> dict[str, Any]:
    return ((platform.get("summary_json") or {}).get("metrics") or {})


def _pooled_brand_mention_rate(platforms: list[dict[str, Any]]) -> Decimal | None:
    """跨平台池化目标品牌提及率：被提及回答数总和 / 有效回答数总和。

    口径与品牌/竞品排名一致（基于 summary_json.metrics.brand_visibility 的
    numerator/denominator 汇总），确定性计算。
    """
    total_num = 0
    total_den = 0
    for platform in platforms:
        visibility = _platform_metrics(platform).get("brand_visibility")
        if not isinstance(visibility, dict):
            continue
        numerator = visibility.get("numerator")
        denominator = visibility.get("denominator")
        if numerator is None or denominator is None:
            continue
        total_num += int(numerator or 0)
        total_den += int(denominator or 0)
    if total_den <= 0:
        return None
    return Decimal(total_num) / Decimal(total_den)


def _pooled_brand_metric_counts(platforms: list[dict[str, Any]]) -> dict[str, int]:
    """跨平台池化样本池计数：自然样本数 + 排除品牌导向数 + 平台有效回答数。

    Task 10：三个计数均从各平台 ``summary_json.metrics`` 读取并求和，
    禁止使用 ``run.valid_answer_count``（Run 总任务数）推导。
    返回字典键：
    - ``brand_metric_answer_count``：自然样本池大小合计
    - ``excluded_brand_answer_count``：被排除（品牌导向）回答数合计
    - ``valid_answer_count``：平台层全量有效回答合计（仅供调试对照）
    """
    totals = {
        "brand_metric_answer_count": 0,
        "excluded_brand_answer_count": 0,
        "valid_answer_count": 0,
    }
    for platform in platforms:
        metrics = _platform_metrics(platform)
        totals["brand_metric_answer_count"] += int(
            metrics.get("brand_metric_answer_count") or 0
        )
        totals["excluded_brand_answer_count"] += int(
            metrics.get("excluded_brand_answer_count") or 0
        )
        totals["valid_answer_count"] += int(metrics.get("valid_answer_count") or 0)
    return totals



# ---- 扩展指标提取 -----------------------------------------------------------


def _extract_brand_metrics(
    platforms: list[dict[str, Any]],
    target_brand_name: str,
    *,
    comprehensive_rank_by_brand_id: dict[int, int] | None = None,
    brand_id_by_brand_name: dict[str, int] | None = None,
) -> list[dict[str, Any]]:
    """聚合各平台 ``summary_json.metrics.brand_metrics`` 为跨平台品牌排名行。

    无 brand_metrics 时返回空列表，builder 据此删除 brand_ranking 模块。

    Task 7: 当 ``brand_id_by_brand_name`` 注入时，仅保留配置品牌（target + competitors），
    未知品牌被过滤；同时按 ``comprehensive_rank_by_brand_id`` 写入 ``brand_id`` /
    ``comprehensive_rank`` / ``comprehensive_rank_label``。两个参数为 None 时（Markdown
    与 KPI 同源计算路径）保持旧行为，不过滤、不注入名次，向后兼容。
    """

    # 注入开关：只有显式传入 brand_id_by_brand_name 才进入配置品牌过滤+名次注入分支。
    inject_global_rank = brand_id_by_brand_name is not None
    rank_map = comprehensive_rank_by_brand_id or {}

    aggregated: dict[str, dict[str, Any]] = {}
    for platform in platforms:
        for row in _platform_metrics(platform).get("brand_metrics") or []:
            name = str(row.get("brand_name") or "").strip()
            if not name:
                continue
            # Task 7: 注入模式下，brand_name 无法映射到 brand_id 的「未知品牌」直接跳过，
            # 保证 brand_ranking 只展示配置品牌（target + competitors）。
            if inject_global_rank and name not in brand_id_by_brand_name:
                continue
            bucket = aggregated.setdefault(
                name,
                {
                    "brand_name": name,
                    "brand_id": brand_id_by_brand_name.get(name) if inject_global_rank else None,
                    "mention_num": 0,
                    "mention_den": 0,
                    "mention_count": 0,
                    "rank_weighted_sum": Decimal("0"),
                    "rank_weight": 0,
                    "ranks": [],
                    "rank_value_sum": Decimal("0"),
                    "rank_observation_count": 0,
                    "rank_denominator": 0,
                    "rank_metric_available": False,
                    "rank_decay_factors": set(),
                    "rank_decay_consistent": True,
                    "sovs": [],
                    "scores": [],
                },
            )
            mention_rate = row.get("mention_rate") or {}
            bucket["mention_num"] += int(mention_rate.get("numerator") or 0)
            bucket["mention_den"] += int(mention_rate.get("denominator") or 0)
            bucket["mention_count"] += int(row.get("mention_count") or 0)
            rank_metric = row.get("rank_competitiveness")
            if isinstance(rank_metric, dict):
                bucket["rank_value_sum"] += _to_decimal(
                    rank_metric.get("rank_value_sum") or 0
                )
                bucket["rank_observation_count"] += int(
                    rank_metric.get("observation_count") or 0
                )
                bucket["rank_denominator"] += int(rank_metric.get("denominator") or 0)
                bucket["rank_metric_available"] = True
                # 收集 decay_factor，池化得分前校验一致，避免不同 p 的分子混算
                raw_decay = rank_metric.get("decay_factor")
                if raw_decay in (None, ""):
                    bucket["rank_decay_consistent"] = False
                else:
                    try:
                        bucket["rank_decay_factors"].add(Decimal(str(raw_decay)))
                    except (ArithmeticError, ValueError):
                        bucket["rank_decay_consistent"] = False
            average_rank = row.get("average_mention_rank")
            # 平均排名按排名观测数加权（缺失时回退提及对话数），避免简单跨平台平均；
            # 旧数据缺少权重时回退到条件平均，保持兼容。
            rank_weight = int(
                (rank_metric or {}).get("observation_count")
                or row.get("mention_conversation_count")
                or 0
            )
            if average_rank not in (None, ""):
                bucket["ranks"].append(_to_decimal(average_rank))
                if rank_weight > 0:
                    bucket["rank_weighted_sum"] += _to_decimal(average_rank) * rank_weight
                    bucket["rank_weight"] += rank_weight
            if row.get("share_of_voice") not in (None, ""):
                bucket["sovs"].append(_to_decimal(row["share_of_voice"]))
            if row.get("brand_score") not in (None, ""):
                bucket["scores"].append(_to_decimal(row["brand_score"]))

    if not aggregated:
        return []

    rows: list[dict[str, Any]] = []
    for bucket in aggregated.values():
        denominator = bucket["mention_den"]
        mention_rate = (
            Decimal(bucket["mention_num"]) / Decimal(denominator) if denominator else Decimal("0")
        )
        avg_rank = (
            bucket["rank_weighted_sum"] / Decimal(bucket["rank_weight"])
            if bucket["rank_weight"]
            else _avg_decimal(bucket["ranks"])
        )
        # decay_factor 跨平台不一致或缺缺时，rank_score 降级为空（不输出混算值）；
        # 覆盖率/观测数与 p 无关，仍正常池化展示。
        decay_consistent = (
            bucket["rank_decay_consistent"]
            and len(bucket["rank_decay_factors"]) <= 1
        )
        rank_score = (
            bucket["rank_value_sum"] / Decimal(bucket["rank_denominator"])
            if bucket["rank_metric_available"]
            and bucket["rank_denominator"] > 0
            and decay_consistent
            else None
        )
        rank_coverage = (
            Decimal(bucket["rank_observation_count"])
            / Decimal(bucket["rank_denominator"])
            if bucket["rank_metric_available"] and bucket["rank_denominator"] > 0
            else None
        )
        share_of_voice = _avg_decimal(bucket["sovs"])
        score = _avg_decimal(bucket["scores"])
        brand_id = bucket.get("brand_id")
        # Task 7: 综合排名优先取注入的全局名次（来自 Task 4 快照或 Task 2 动态聚合）；
        # 未注入时为 None（HTML/PDF 表格展示 ``—``）。template_builder 不在此处重新排名。
        comprehensive_rank = rank_map.get(brand_id) if inject_global_rank else None
        rows.append(
            {
                "brand_id": brand_id,
                "brand_name": bucket["brand_name"],
                "is_target": bucket["brand_name"] == target_brand_name,
                "comprehensive_rank": comprehensive_rank,
                "comprehensive_rank_label": (
                    str(comprehensive_rank) if comprehensive_rank is not None else "—"
                ),
                "mention_rate": mention_rate,
                "mention_percent": _rate_percent(mention_rate, digits=1),
                "mention_width": _rate_width(mention_rate),
                "avg_rank": avg_rank,
                "avg_rank_label": (
                    f"{avg_rank.quantize(Decimal('0.1'))}" if avg_rank is not None else "—"
                ),
                "rank_score": rank_score,
                "rank_score_label": (
                    f"{(rank_score * Decimal('100')).quantize(Decimal('0.1'))}"
                    if rank_score is not None
                    else "—"
                ),
                "rank_coverage_rate": rank_coverage,
                "rank_coverage_label": (
                    _rate_percent(rank_coverage, digits=1)
                    if rank_coverage is not None
                    else "—"
                ),
                "rank_observation_count": bucket["rank_observation_count"],
                "share_of_voice": share_of_voice,
                "share_of_voice_percent": (
                    _rate_percent(share_of_voice, digits=1) if share_of_voice is not None else "—"
                ),
                "brand_score": int(score.to_integral_value()) if score is not None else None,
            }
        )
    # P2：表名为「品牌/竞品综合排名」，按 comprehensive_rank 升序（None/缺失排末尾），
    # 与竞品分析的 rank_competitiveness 榜同序；名次相同再用 brand_score / 品牌名稳定排序。
    # is_target 不再前置（target 与 competitor 在各自名次梯队内公平排序）。
    rows.sort(
        key=lambda r: (
            r["comprehensive_rank"] is None,
            r["comprehensive_rank"] if r["comprehensive_rank"] is not None else 0,
            -(r["brand_score"] or 0),
            r["brand_name"],
        )
    )
    return rows


def target_brand_score(
    platforms: list[dict[str, Any]], target_brand_name: str
) -> int | None:
    """目标品牌在品牌/竞品综合排名中的品牌得分。

    复用 ``_extract_brand_metrics`` 口径，作为「报告级 GEO 综合得分」的统一来源：
    ``compute_overall_kpis``（KPI）与 ``renderer._build_diagnosis``（诊断标题/摘要/Markdown）
    都基于它派生，保证同一份报告里所有「GEO 综合得分」展示同源同值。无 brand_metrics
    或目标品牌不在排名中时返回 None，由调用方回退到平台得分均值。
    """
    if not target_brand_name:
        return None
    for row in _extract_brand_metrics(platforms, target_brand_name):
        if row.get("is_target"):
            return row.get("brand_score")
    return None


def _extract_sentiment(platforms: list[dict[str, Any]]) -> dict[str, Decimal] | None:
    """聚合各平台正/中/负情感率，无任何情感数据时返回 None。"""

    totals = {
        "positive_rate": [0, 0],
        "neutral_rate": [0, 0],
        "negative_rate": [0, 0],
    }
    for platform in platforms:
        metrics = _platform_metrics(platform)
        for code, bucket in totals.items():
            metric = metrics.get(code)
            if not isinstance(metric, dict):
                continue
            numerator = metric.get("numerator")
            denominator = metric.get("denominator")
            if numerator is None or denominator is None:
                continue
            bucket[0] += int(numerator)
            bucket[1] += int(denominator)

    if sum(bucket[1] for bucket in totals.values()) <= 0:
        return None

    return {
        code: (Decimal(num) / Decimal(den)) if den else Decimal("0")
        for code, (num, den) in totals.items()
    }


def build_platform_source_top_tables(
    sources: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    by_platform: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for source in sources:
        by_platform[source.get("platform_code")].append(source)

    tables: list[dict[str, Any]] = []
    for platform_code, rows in by_platform.items():
        ordered = sorted(rows, key=lambda r: -(int(r.get("citation_count") or 0)))
        platform_name = next(
            (r.get("platform_name") for r in ordered if r.get("platform_name")),
            platform_code or _UNKNOWN_PLATFORM_LABEL,
        )
        tables.append(
            {
                "platform_code": platform_code,
                "platform_name": platform_name,
                "rows": [
                    {
                        "domain": row.get("domain"),
                        "source_name": row.get("source_name") or row.get("domain"),
                        "site_name": row.get("site_name")
                        or row.get("source_name")
                        or row.get("domain"),
                        "citation_count": int(row.get("citation_count") or 0),
                        "brand_related_count": int(row.get("brand_related_count") or 0),
                        "share_percent": _rate_percent(row.get("share_rate"), digits=1),
                    }
                    for row in ordered[:_PLATFORM_SOURCE_TOP_N]
                ],
            }
        )
    tables.sort(key=lambda table: table["platform_code"] or _UNKNOWN_PLATFORM_LABEL)
    return tables


def _collect_source_opportunities(sources: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """派生可争夺的高价值信源机会：引用量高但品牌相关占比低的来源。"""

    aggregated: dict[str, dict[str, Any]] = {}
    for source in sources:
        domain = source.get("domain") or ""
        if not domain:
            continue
        bucket = aggregated.setdefault(
            domain,
            {
                "domain": domain,
                "source_name": source.get("source_name") or domain,
                "site_name": source.get("site_name") or "",
                "citation_count": 0,
                "brand_related_count": 0,
                "platforms": set(),
            },
        )
        bucket["citation_count"] += int(source.get("citation_count") or 0)
        bucket["brand_related_count"] += int(source.get("brand_related_count") or 0)
        # 站点名称取任意非空值（同 domain 的 site_name 应一致）
        if not bucket["site_name"] and source.get("site_name"):
            bucket["site_name"] = source["site_name"]
        platform_label = source.get("platform_name") or source.get("platform_code")
        if platform_label:
            bucket["platforms"].add(platform_label)

    opportunities: list[dict[str, Any]] = []
    for bucket in aggregated.values():
        citations = bucket["citation_count"]
        brand_related = bucket["brand_related_count"]
        gap = citations - brand_related
        # 高价值机会：至少 2 次引用，且尚未充分覆盖品牌信号
        if citations >= 2 and brand_related < citations:
            site_name = bucket["site_name"] or bucket["source_name"] or bucket["domain"]
            opportunities.append(
                {
                    "domain": bucket["domain"],
                    "source_name": bucket["source_name"],
                    "site_name": site_name,
                    "citation_count": citations,
                    "brand_related_count": brand_related,
                    "gap": gap,
                    "platforms": sorted(bucket["platforms"]),
                }
            )
    opportunities.sort(key=lambda r: (-r["gap"], -r["citation_count"], r["domain"]))
    return opportunities[:_SOURCE_OPPORTUNITY_MAX]


def _platform_display(card: dict[str, Any]) -> str:
    return card.get("platform_name") or card.get("platform_code") or _UNKNOWN_PLATFORM_LABEL


def _build_prompt_heatmap(prompt_scene_cards: list[dict[str, Any]]) -> Heatmap:
    prompt_labels: list[str] = []
    platform_labels: list[str] = []
    seen_prompts: set[str] = set()
    seen_platforms: set[str] = set()
    for card in prompt_scene_cards:
        prompt_text = card.get("prompt_text") or f"Prompt {card.get('prompt_id')}"
        if prompt_text not in seen_prompts:
            seen_prompts.add(prompt_text)
            prompt_labels.append(prompt_text)
        platform_label = _platform_display(card)
        if platform_label and platform_label not in seen_platforms:
            seen_platforms.add(platform_label)
            platform_labels.append(platform_label)

    prompt_labels = prompt_labels[:_PROMPT_HEATMAP_MAX_ROWS]
    values: dict[tuple[str, str], dict[str, Any]] = {}
    for card in prompt_scene_cards:
        prompt_text = card.get("prompt_text") or f"Prompt {card.get('prompt_id')}"
        platform_label = _platform_display(card)
        if prompt_text not in prompt_labels or not platform_label:
            continue
        score = int(card.get("score") or 0)
        rank = card.get("target_rank")
        values[(prompt_text, platform_label)] = {
            "score": score,
            "rank": rank,
            "label": f"{score}" if rank is None else f"{rank}",
            "tone": "good" if score >= 70 else ("warn" if score >= 40 else "weak"),
        }
    return Heatmap(
        row_labels=tuple(prompt_labels), col_labels=tuple(platform_labels), values=values
    )


def _build_prompt_extremes(
    prompt_scene_cards: list[dict[str, Any]],
) -> dict[str, list[dict[str, Any]]]:
    by_score = sorted(
        prompt_scene_cards, key=lambda card: -(int(card.get("score") or 0))
    )
    high = [
        _extreme_row(card)
        for card in by_score[:5]
        if int(card.get("score") or 0) >= 70
    ]
    weak_candidates = [
        card for card in prompt_scene_cards if int(card.get("score") or 0) < 70
    ]
    weak_candidates.sort(
        key=lambda card: (int(card.get("score") or 0), card.get("platform_code") or "")
    )
    low = [_extreme_row(card) for card in weak_candidates[:5]]
    return {"high": high, "low": low}


def _extreme_row(card: dict[str, Any]) -> dict[str, Any]:
    score = int(card.get("score") or 0)
    rank = card.get("target_rank")
    return {
        "platform_code": card.get("platform_code"),
        "platform_name": _platform_display(card),
        "prompt_text": card.get("prompt_text") or f"Prompt {card.get('prompt_id')}",
        "score": score,
        "rank_label": f"第 {rank} 梯队" if rank else "未提及",
        "tone": "good" if score >= 70 else ("warn" if score >= 40 else "weak"),
    }


def _collect_platform_gap_cards(platforms: list[dict[str, Any]]) -> list[dict[str, Any]]:
    cards: list[dict[str, Any]] = []
    for platform in platforms:
        improvement = platform.get("improvement_json") or {}
        summary = improvement.get("platform_summary") or ""
        key_gaps = improvement.get("key_gaps") or []
        suggestions = improvement.get("suggestions") or []
        if not (summary or key_gaps or suggestions):
            continue
        cards.append(
            {
                "platform_code": platform.get("platform_code"),
                "platform_name": platform.get("platform_name")
                or platform.get("platform_code")
                or _UNKNOWN_PLATFORM_LABEL,
                "summary": summary,
                "key_gaps": [gap for gap in key_gaps if gap][:4],
                "suggestions": [
                    {"title": item.get("title"), "detail": item.get("detail")}
                    for item in suggestions
                    if item.get("title")
                ][:4],
            }
        )
    return cards


# ---- section builders -------------------------------------------------------


def _build_intro(context: dict[str, Any], *, prompt_count: int, platform_count: int,
                 conversation_count: int, generated_at: str,
                 brand_metric_answer_count: int = 0,
                 excluded_brand_answer_count: int = 0) -> ReportSection:
    project = context.get("project") or {}
    run = context.get("run") or {}
    return ReportSection(
        code="intro",
        title="报告简介",
        data={
            "report_title": project.get("report_title") or project.get("name") or "GEO 品牌诊断报告",
            "report_subtitle": project.get("report_subtitle") or "",
            "project_name": project.get("name") or "",
            "industry": project.get("industry") or "",
            "official_domain": project.get("official_domain") or "",
            "run_no": run.get("run_no") or "",
            "prompt_set_version": run.get("prompt_set_version") or "",
            "target_brand_name": context.get("target_brand_name") or "",
            "prompt_count": prompt_count,
            "platform_count": platform_count,
            "conversation_count": conversation_count,
            # Task 10：样本池说明——自然品牌样本数 + 排除品牌导向回答数。
            # 与 conversation_count 一起展示给用户，让用户了解池化口径。
            "brand_metric_answer_count": brand_metric_answer_count,
            "excluded_brand_answer_count": excluded_brand_answer_count,
            "report_generated_at": generated_at,
        },
    )


def compute_overall_kpis(context: dict[str, Any]) -> list[KpiItem]:
    """计算 9 个整体表现 KPI（确定性，不依赖 LLM）。

    供结构化 ReportDocument 与 Markdown 路径共用：renderer.build_report_context
    把结果写入 context["overall_kpi_items"]，Markdown 模板直接渲染，避免重复实现口径。
    """
    platforms = list(context.get("platforms") or [])
    prompt_count = _prompt_count(context)
    platform_count = _platform_count(context)
    conversation_count = _conversation_count(context)
    sentiment = _extract_sentiment(platforms)
    brand_mention_rate = _pooled_brand_mention_rate(platforms)

    diagnosis = context.get("diagnosis") or {}
    run = context.get("run") or {}
    # 口径统一：GEO 综合得分优先取目标品牌在品牌/竞品综合排名中的 brand_score，
    # 与「品牌/竞品综合排名」目标品牌行同源；无 brand_metrics 时回退 diagnosis.overall_score。
    target_brand_name = context.get("target_brand_name") or ""
    target_score = target_brand_score(platforms, target_brand_name)
    diagnosis_score = int(diagnosis.get("overall_score") or 0)
    score = target_score if target_score is not None else diagnosis_score
    level = diagnosis.get("level") or ""
    tone = "good" if score >= 80 else ("warn" if score >= 40 else "weak")

    # 情感正中占比 = positive + neutral；负向占比 = negative（共享分母，可相加）
    if sentiment:
        positive_neutral = sentiment["positive_rate"] + sentiment["neutral_rate"]
        sentiment_value = _rate_percent(positive_neutral)
        negative_value = _rate_percent(sentiment["negative_rate"])
        sentiment_hint = ""
        negative_hint = ""
        negative_tone = "warn" if sentiment["negative_rate"] > 0 else "good"
    else:
        sentiment_value = "—"
        negative_value = "—"
        sentiment_hint = "暂无情感数据"
        negative_hint = "暂无情感数据"
        negative_tone = ""

    if brand_mention_rate is not None:
        mention_value = _rate_percent(brand_mention_rate)
        mention_tone = "good" if brand_mention_rate >= Decimal("0.5") else "warn"
    else:
        mention_value = "—"
        mention_tone = ""

    return [
        KpiItem("GEO 综合得分", f"{score}/100", level, tone),
        KpiItem("有效对话", str(conversation_count)),
        KpiItem("覆盖平台", str(platform_count)),
        KpiItem("问题场景", str(prompt_count)),
        KpiItem("数据完整率", _rate_percent(run.get("data_completeness_rate"), digits=1)),
        KpiItem("优化建议", str(diagnosis.get("recommendation_count") or 0)),
        KpiItem("情感正中占比", sentiment_value, sentiment_hint, "good"),
        KpiItem("负向占比", negative_value, negative_hint, negative_tone),
        KpiItem("品牌提及率", mention_value, "目标品牌在有效回答中的提及占比", mention_tone),
    ]


def _build_overall_kpis(context: dict[str, Any]) -> ReportSection:
    items = context.get("overall_kpi_items") or compute_overall_kpis(context)
    return ReportSection(code="overall_kpis", title="整体表现 KPI", data={"items": items})


def _build_overall_diagnosis(context: dict[str, Any]) -> ReportSection:
    diagnosis = context.get("diagnosis") or {}
    return ReportSection(
        code="overall_diagnosis",
        title="整体表现诊断",
        data={
            "summary": diagnosis.get("summary") or "",
            "level": diagnosis.get("level") or "",
            "score": int(diagnosis.get("overall_score") or 0),
            "strengths": list(diagnosis.get("strengths") or []),
            "risks": list(diagnosis.get("risks") or []),
        },
    )


def _build_platform_scoreboard(context: dict[str, Any]) -> ReportSection | None:
    rows = context.get("platform_scoreboard") or []
    if not rows:
        return None
    return ReportSection(
        code="platform_scoreboard",
        title="平台品牌得分",
        data={"rows": list(rows)},
    )


def _build_brand_ranking(
    platforms: list[dict[str, Any]],
    target_brand_name: str,
    *,
    comprehensive_rank_by_brand_id: dict[int, int] | None = None,
    brand_id_by_brand_name: dict[str, int] | None = None,
) -> ReportSection | None:
    rows = _extract_brand_metrics(
        platforms,
        target_brand_name,
        comprehensive_rank_by_brand_id=comprehensive_rank_by_brand_id,
        brand_id_by_brand_name=brand_id_by_brand_name,
    )
    if not rows:
        return None
    return ReportSection(
        code="brand_ranking",
        title="品牌/竞品综合排名",
        data={"rows": rows, "target_brand_name": target_brand_name},
    )


def _build_prompt_platform_heatmap(
    prompt_scene_cards: list[dict[str, Any]],
) -> ReportSection | None:
    if not prompt_scene_cards:
        return None
    heatmap = _build_prompt_heatmap(prompt_scene_cards)
    if not heatmap.values:
        return None
    return ReportSection(
        code="prompt_platform_heatmap",
        title="问题场景 × 平台表现热力图",
        data={"heatmap": heatmap},
    )


def _build_prompt_scene_extremes(
    prompt_scene_cards: list[dict[str, Any]],
) -> ReportSection | None:
    if not prompt_scene_cards:
        return None
    extremes = _build_prompt_extremes(prompt_scene_cards)
    if not extremes["high"] and not extremes["low"]:
        return None
    extremes["tier_note"] = tier_explanation()
    return ReportSection(
        code="prompt_scene_extremes",
        title="高/低表现问题场景",
        data=extremes,
    )


def _build_platform_gap_cards(
    platforms: list[dict[str, Any]],
) -> ReportSection | None:
    cards = _collect_platform_gap_cards(platforms)
    if not cards:
        return None
    return ReportSection(
        code="platform_gap_cards",
        title="平台差异与建议",
        data={"cards": cards},
    )


def _build_sentiment_analysis(sentiment: dict[str, Decimal] | None) -> ReportSection | None:
    if not sentiment:
        return None
    positive = sentiment["positive_rate"]
    neutral = sentiment["neutral_rate"]
    negative = sentiment["negative_rate"]
    rates = [
        {"label": "正面", "value": positive, "percent": _rate_percent(positive, digits=1),
         "width": _rate_width(positive), "tone": "good"},
        {"label": "中性", "value": neutral, "percent": _rate_percent(neutral, digits=1),
         "width": _rate_width(neutral), "tone": "neutral"},
        {"label": "负面", "value": negative, "percent": _rate_percent(negative, digits=1),
         "width": _rate_width(negative), "tone": "warn"},
    ]
    return ReportSection(
        code="sentiment_analysis",
        title="AI 舆情分析",
        data={"rates": rates},
    )


def _build_source_overview(context: dict[str, Any], sources: list[dict[str, Any]]) -> ReportSection | None:
    distribution = context.get("source_type_distribution") or []
    if not sources and not distribution:
        return None
    unique_domains = {source.get("domain") for source in sources if source.get("domain")}
    total_citations = sum(int(source.get("citation_count") or 0) for source in sources)
    return ReportSection(
        code="source_overview",
        title="引用源分析",
        data={
            "type_distribution": list(distribution),
            "unique_domain_count": len(unique_domains),
            "total_citation_count": total_citations,
        },
    )


def _build_platform_source_top10(sources: list[dict[str, Any]]) -> ReportSection | None:
    tables = build_platform_source_top_tables(sources)
    if not tables:
        return None
    return ReportSection(
        code="platform_source_top10",
        title="各平台引用 Top5",
        data={"tables": tables, "per_page": _PLATFORM_TOP_TABLES_PER_PAGE},
    )


def _build_source_tracking(context: dict[str, Any]) -> ReportSection | None:
    cards = context.get("top_source_cards") or []
    if not cards:
        return None
    # 高权重来源内容追踪仅展示引用占比 Top5（覆盖目标品牌与竞品品牌的引用来源）
    source_cards = [
        SourceCard(
            domain=card.get("domain") or "",
            source_name=card.get("source_name") or card.get("domain") or "",
            site_name=card.get("site_name")
            or card.get("source_name")
            or card.get("domain")
            or "",
            source_type=card.get("source_type") or "",
            citation_count=int(card.get("citation_count") or 0),
            share_percent=card.get("share_percent") or "0%",
            prompts=tuple(card.get("prompts") or ()),
            platforms=tuple(card.get("platforms") or ()),
            examples=tuple(card.get("examples") or ()),
        )
        for card in cards[:5]
    ]
    return ReportSection(
        code="source_tracking",
        title="高权重来源内容追踪",
        data={"cards": source_cards},
    )


def _build_source_opportunities(sources: list[dict[str, Any]]) -> ReportSection | None:
    opportunities = _collect_source_opportunities(sources)
    if not opportunities:
        return None
    return ReportSection(
        code="source_opportunities",
        title="高价值信源机会",
        data={"rows": opportunities},
    )


def _build_recommendations(context: dict[str, Any]) -> ReportSection | None:
    items = context.get("action_recommendations") or []
    if not items:
        return None
    cards = [
        RecommendationCard(
            title=item.get("title") or "",
            basis=item.get("basis") or "",
            action=item.get("action") or "",
            target_platforms=item.get("target_platforms") or "",
            target_sources=item.get("target_sources") or "",
            content_form=item.get("content_form") or "",
            channel=item.get("channel") or "",
            expected_metric=item.get("expected_metric") or "",
        )
        for item in items
    ]
    return ReportSection(
        code="recommendations",
        title="优化建议",
        data={"cards": cards},
    )


def build_appendix_rows(answers: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """每个核心词（core_keyword_id）只摘录一条原始回答。

    优先按核心词分组；回答未绑定核心词时回退到 prompt 粒度（每 Prompt 一条）。
    稳定选择规则：优先非空 raw_text，再按 collected_at 升序、最后按序号兜底。
    raw_text 完整保留不截断，并剥离 [citation:N]/[reference:N]。供结构化 ReportDocument 与 Markdown 路径共用。
    """
    by_group: dict[Any, dict[str, Any]] = {}
    for index, answer in enumerate(answers or []):
        prompt_id = answer.get("prompt_id")
        core_keyword_id = answer.get("core_keyword_id")
        if core_keyword_id is not None:
            group_key = ("ck", core_keyword_id)
        elif prompt_id is not None:
            group_key = ("p", prompt_id)
        else:
            continue
        raw_text = re.sub(
            r"\[(?:citation|reference):\d+\]",
            "",
            answer.get("raw_text") or "",
        )
        candidate_key = (
            0 if raw_text.strip() else 1,
            answer.get("collected_at") or "",
            index,
        )
        existing = by_group.get(group_key)
        if existing is None or candidate_key < existing["_key"]:
            by_group[group_key] = {
                "platform_code": answer.get("platform_code"),
                "platform_name": answer.get("platform_name")
                or answer.get("platform_code")
                or _UNKNOWN_PLATFORM_LABEL,
                "prompt_id": prompt_id,
                "prompt_text": answer.get("prompt_text") or "",
                "core_keyword_id": core_keyword_id,
                "core_keyword": answer.get("core_keyword") or "",
                "raw_text": raw_text,
                "_key": candidate_key,
            }
    return [
        {key: value for key, value in row.items() if key != "_key"}
        for row in sorted(
            by_group.values(),
            key=lambda r: (r["core_keyword_id"] is None, r["core_keyword_id"] or 0, r["_key"]),
        )
    ]


def _build_appendix_answers(context: dict[str, Any]) -> ReportSection | None:
    rows = context.get("appendix_rows")
    if rows is None:
        rows = build_appendix_rows(list(context.get("answers") or []))
    if not rows:
        return None
    return ReportSection(
        code="appendix_answers",
        title="原始回答摘录",
        data={"rows": rows},
    )


# ---- 对外入口 --------------------------------------------------------------


# 将 build_report_context() 返回的 dict 转换为结构化 ReportDocument。
def build_structured_report(context: dict[str, Any]) -> ReportDocument:
    platforms = list(context.get("platforms") or [])
    sources = list(context.get("sources") or [])
    prompt_scene_cards = list(context.get("prompt_scene_cards") or [])
    target_brand_name = context.get("target_brand_name") or ""

    prompt_count = _prompt_count(context)
    platform_count = _platform_count(context)
    conversation_count = _conversation_count(context)
    generated_at = _format_generated_at((context.get("run") or {}).get("completed_at"))
    # Task 10：从各平台 summary_json.metrics 池化样本池计数，注入到简介。
    # 项目级自然样本数和排除数通过平台求和，禁止使用 Run 总任务数推导。
    pooled_counts = _pooled_brand_metric_counts(platforms)

    candidate_sections: list[ReportSection | None] = [
        _build_intro(
            context,
            prompt_count=prompt_count,
            platform_count=platform_count,
            conversation_count=conversation_count,
            generated_at=generated_at,
            brand_metric_answer_count=pooled_counts["brand_metric_answer_count"],
            excluded_brand_answer_count=pooled_counts["excluded_brand_answer_count"],
        ),
        _build_overall_kpis(context),
        _build_overall_diagnosis(context),
        _build_platform_scoreboard(context),
        _build_brand_ranking(
            platforms,
            target_brand_name,
            comprehensive_rank_by_brand_id=context.get("comprehensive_rank_by_brand_id"),
            brand_id_by_brand_name=context.get("brand_id_by_brand_name"),
        ),
        _build_prompt_platform_heatmap(prompt_scene_cards),
        _build_prompt_scene_extremes(prompt_scene_cards),
        _build_platform_gap_cards(platforms),
        _build_sentiment_analysis(_extract_sentiment(platforms)),
        _build_source_overview(context, sources),
        _build_platform_source_top10(sources),
        _build_source_tracking(context),
        _build_source_opportunities(sources),
        _build_recommendations(context),
        _build_appendix_answers(context),
    ]

    sections = tuple(
        section for section in candidate_sections if section is not None and section.has_data()
    )
    return ReportDocument(
        project=context.get("project") or {},
        run=context.get("run") or {},
        target_brand_name=target_brand_name,
        sections=sections,
    )
