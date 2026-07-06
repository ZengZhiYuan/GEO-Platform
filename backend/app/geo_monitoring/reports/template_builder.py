"""结构化报告模板 builder。

把 ``build_report_context()`` 返回的 dict 转换为 ``ReportDocument``：
1. 补充报告简介所需的 prompt_count / platform_count / conversation_count / report_generated_at；
2. 从各平台 ``summary_json.metrics`` 提取 brand_metrics、情感率等扩展指标；
3. 从 sources / prompt_scene_cards 派生平台 Top10、热力图、来源机会等；
4. 仅保留有数据的 section，缺数据的模块直接删除，不输出空壳、不调用 LLM。
"""

from __future__ import annotations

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

# 每个平台引用 Top10 表每页最多展示的平台表数量（分页策略由渲染层落实）。
_PLATFORM_TOP_TABLES_PER_PAGE = 2
_PROMPT_HEATMAP_MAX_ROWS = 12
_SOURCE_OPPORTUNITY_MAX = 8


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


# ---- 扩展指标提取 -----------------------------------------------------------


def _extract_brand_metrics(
    platforms: list[dict[str, Any]], target_brand_name: str
) -> list[dict[str, Any]]:
    """聚合各平台 ``summary_json.metrics.brand_metrics`` 为跨平台品牌排名行。

    无 brand_metrics 时返回空列表，builder 据此删除 brand_ranking 模块。
    """

    aggregated: dict[str, dict[str, Any]] = {}
    for platform in platforms:
        for row in _platform_metrics(platform).get("brand_metrics") or []:
            name = str(row.get("brand_name") or "").strip()
            if not name:
                continue
            bucket = aggregated.setdefault(
                name,
                {
                    "brand_name": name,
                    "mention_num": 0,
                    "mention_den": 0,
                    "mention_count": 0,
                    "ranks": [],
                    "sovs": [],
                    "scores": [],
                },
            )
            mention_rate = row.get("mention_rate") or {}
            bucket["mention_num"] += int(mention_rate.get("numerator") or 0)
            bucket["mention_den"] += int(mention_rate.get("denominator") or 0)
            bucket["mention_count"] += int(row.get("mention_count") or 0)
            if row.get("average_mention_rank") not in (None, ""):
                bucket["ranks"].append(_to_decimal(row["average_mention_rank"]))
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
        avg_rank = _avg_decimal(bucket["ranks"])
        share_of_voice = _avg_decimal(bucket["sovs"])
        score = _avg_decimal(bucket["scores"])
        rows.append(
            {
                "brand_name": bucket["brand_name"],
                "is_target": bucket["brand_name"] == target_brand_name,
                "mention_rate": mention_rate,
                "mention_percent": _rate_percent(mention_rate, digits=1),
                "mention_width": _rate_width(mention_rate),
                "avg_rank": avg_rank,
                "avg_rank_label": (
                    f"#{avg_rank.quantize(Decimal('0.1'))}" if avg_rank is not None else "—"
                ),
                "share_of_voice": share_of_voice,
                "share_of_voice_percent": (
                    _rate_percent(share_of_voice, digits=1) if share_of_voice is not None else "—"
                ),
                "brand_score": int(score.to_integral_value()) if score is not None else None,
            }
        )
    rows.sort(key=lambda r: (-r["mention_rate"], not r["is_target"], r["brand_name"]))
    return rows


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


def _build_platform_source_top_tables(
    sources: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    by_platform: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for source in sources:
        by_platform[source.get("platform_code")].append(source)

    tables: list[dict[str, Any]] = []
    for platform_code, rows in by_platform.items():
        ordered = sorted(rows, key=lambda r: -(int(r.get("citation_count") or 0)))
        tables.append(
            {
                "platform_code": platform_code,
                "rows": [
                    {
                        "domain": row.get("domain"),
                        "source_name": row.get("source_name") or row.get("domain"),
                        "citation_count": int(row.get("citation_count") or 0),
                        "brand_related_count": int(row.get("brand_related_count") or 0),
                        "share_percent": _rate_percent(row.get("share_rate"), digits=1),
                    }
                    for row in ordered[:10]
                ],
            }
        )
    tables.sort(key=lambda table: table["platform_code"])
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
                "citation_count": 0,
                "brand_related_count": 0,
                "platforms": set(),
            },
        )
        bucket["citation_count"] += int(source.get("citation_count") or 0)
        bucket["brand_related_count"] += int(source.get("brand_related_count") or 0)
        if source.get("platform_code"):
            bucket["platforms"].add(source["platform_code"])

    opportunities: list[dict[str, Any]] = []
    for bucket in aggregated.values():
        citations = bucket["citation_count"]
        brand_related = bucket["brand_related_count"]
        gap = citations - brand_related
        # 高价值机会：至少 2 次引用，且尚未充分覆盖品牌信号
        if citations >= 2 and brand_related < citations:
            opportunities.append(
                {
                    "domain": bucket["domain"],
                    "source_name": bucket["source_name"],
                    "citation_count": citations,
                    "brand_related_count": brand_related,
                    "gap": gap,
                    "platforms": sorted(bucket["platforms"]),
                }
            )
    opportunities.sort(key=lambda r: (-r["gap"], -r["citation_count"], r["domain"]))
    return opportunities[:_SOURCE_OPPORTUNITY_MAX]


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
        platform_code = card.get("platform_code")
        if platform_code and platform_code not in seen_platforms:
            seen_platforms.add(platform_code)
            platform_labels.append(platform_code)

    prompt_labels = prompt_labels[:_PROMPT_HEATMAP_MAX_ROWS]
    values: dict[tuple[str, str], dict[str, Any]] = {}
    for card in prompt_scene_cards:
        prompt_text = card.get("prompt_text") or f"Prompt {card.get('prompt_id')}"
        platform_code = card.get("platform_code")
        if prompt_text not in prompt_labels or not platform_code:
            continue
        score = int(card.get("score") or 0)
        rank = card.get("target_rank")
        values[(prompt_text, platform_code)] = {
            "score": score,
            "rank": rank,
            "label": f"{score}" if rank is None else f"#{rank}",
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
                 conversation_count: int, generated_at: str) -> ReportSection:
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
            "report_generated_at": generated_at,
        },
    )


def _build_overall_kpis(context: dict[str, Any], *, prompt_count: int,
                        platform_count: int, conversation_count: int) -> ReportSection:
    diagnosis = context.get("diagnosis") or {}
    run = context.get("run") or {}
    score = int(diagnosis.get("overall_score") or 0)
    level = diagnosis.get("level") or ""
    tone = "good" if score >= 80 else ("warn" if score >= 40 else "weak")
    items = [
        KpiItem("GEO 综合得分", f"{score}/100", level, tone),
        KpiItem("有效对话", str(conversation_count)),
        KpiItem("覆盖平台", str(platform_count)),
        KpiItem("问题场景", str(prompt_count)),
        KpiItem("数据完整率", _rate_percent(run.get("data_completeness_rate"), digits=1)),
        KpiItem("优化建议", str(diagnosis.get("recommendation_count") or 0)),
    ]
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
    platforms: list[dict[str, Any]], target_brand_name: str
) -> ReportSection | None:
    rows = _extract_brand_metrics(platforms, target_brand_name)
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
    tables = _build_platform_source_top_tables(sources)
    if not tables:
        return None
    return ReportSection(
        code="platform_source_top10",
        title="各平台引用 Top10",
        data={"tables": tables, "per_page": _PLATFORM_TOP_TABLES_PER_PAGE},
    )


def _build_source_tracking(context: dict[str, Any]) -> ReportSection | None:
    cards = context.get("top_source_cards") or []
    if not cards:
        return None
    source_cards = [
        SourceCard(
            domain=card.get("domain") or "",
            source_name=card.get("source_name") or card.get("domain") or "",
            source_type=card.get("source_type") or "",
            citation_count=int(card.get("citation_count") or 0),
            share_percent=card.get("share_percent") or "0%",
            prompts=tuple(card.get("prompts") or ()),
            platforms=tuple(card.get("platforms") or ()),
            examples=tuple(card.get("examples") or ()),
        )
        for card in cards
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
        )
        for item in items
    ]
    return ReportSection(
        code="recommendations",
        title="优化建议",
        data={"cards": cards},
    )


def _build_appendix_answers(context: dict[str, Any]) -> ReportSection | None:
    answers = (context.get("answers") or [])[:6]
    if not answers:
        return None
    rows = [
        {
            "platform_code": answer.get("platform_code"),
            "prompt_id": answer.get("prompt_id"),
            "prompt_text": answer.get("prompt_text") or "",
            "raw_text": (answer.get("raw_text") or "")[:800],
        }
        for answer in answers
    ]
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
    sentiment = _extract_sentiment(platforms)

    candidate_sections: list[ReportSection | None] = [
        _build_intro(
            context,
            prompt_count=prompt_count,
            platform_count=platform_count,
            conversation_count=conversation_count,
            generated_at=generated_at,
        ),
        _build_overall_kpis(
            context,
            prompt_count=prompt_count,
            platform_count=platform_count,
            conversation_count=conversation_count,
        ),
        _build_overall_diagnosis(context),
        _build_platform_scoreboard(context),
        _build_brand_ranking(platforms, target_brand_name),
        _build_prompt_platform_heatmap(prompt_scene_cards),
        _build_prompt_scene_extremes(prompt_scene_cards),
        _build_platform_gap_cards(platforms),
        _build_sentiment_analysis(sentiment),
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
