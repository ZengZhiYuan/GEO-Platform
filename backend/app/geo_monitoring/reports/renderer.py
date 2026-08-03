"""Jinja2 报告渲染。"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from decimal import Decimal
from html import escape
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from jinja2 import Environment, FileSystemLoader, select_autoescape
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.geo_monitoring.models import (
    AIPlatform,
    Answer,
    AnswerCitation,
    CoreKeyword,
    MonitorProject,
    MonitorRun,
    Prompt,
    QueryTask,
)
from app.geo_monitoring.reports.html_renderer import render_html_from_context
from app.geo_monitoring.reports.template_builder import (
    build_appendix_rows,
    build_platform_source_top_tables,
    compute_overall_kpis,
    target_brand_score,
    tier_explanation,
)
from app.geo_monitoring.reports.template_builder import _extract_brand_metrics
from app.geo_monitoring.reports.template_builder import _pooled_brand_metric_counts
from app.geo_monitoring.services.analysis import (
    AgentExecution,
    MetricSnapshot,
    PlatformAnalysis,
    SourceStat,
    load_run_context,
)
from app.geo_monitoring.services.metadata import resolve_display_source_type
from app.geo_monitoring.services.competitor_analysis import get_competitor_analysis
from app.geo_monitoring.services.platforms import (
    AIDSO_PLATFORM_MAPPINGS,
    MOLIZHISHU_PLATFORM_MAPPINGS,
    OFFICIAL_PLATFORMS,
)

_TEMPLATE_DIR = Path(__file__).resolve().parents[1] / "templates" / "report"
_jinja_env = Environment(
    loader=FileSystemLoader(str(_TEMPLATE_DIR)),
    autoescape=select_autoescape(enabled_extensions=("html", "j2")),
)


# 对文本进行 HTML 转义，供模板安全输出。
def html_escape(text: str | None) -> str:
    return escape(text or "", quote=True)


# 将 Decimal 指标格式化为字符串，空值输出 "0"。
def _decimal(value: Decimal | None) -> str:
    if value is None:
        return "0"
    return str(value)


def _to_decimal(value: Any) -> Decimal:
    if value is None:
        return Decimal("0")
    try:
        return Decimal(str(value))
    except Exception:
        return Decimal("0")


def _rate_percent(value: Any, *, digits: int = 0) -> str:
    percent = (_to_decimal(value) * Decimal("100")).quantize(Decimal("1"))
    if digits > 0:
        percent = (_to_decimal(value) * Decimal("100")).quantize(
            Decimal("1." + ("0" * digits))
        )
    return f"{percent}%"


def _rate_width(value: Any) -> int:
    percent = int((_to_decimal(value) * Decimal("100")).to_integral_value())
    return max(0, min(100, percent))


def _score_width(value: Any) -> int:
    score = int(_to_decimal(value).to_integral_value())
    return max(0, min(100, score))


def _source_type_label(source_type: str | None) -> str:
    _, label = resolve_display_source_type(source_type)
    return label


def _domain_from_url(url: str | None) -> str:
    if not url:
        return ""
    host = urlparse(url).hostname or ""
    return host[4:] if host.startswith("www.") else host


def _summary_metric_rate(row: PlatformAnalysis, metric_code: str) -> str:
    metrics = ((row.summary_json or {}).get("metrics") or {})
    metric = metrics.get(metric_code) or {}
    value = metric.get("rate")
    if value is None:
        return "0.0000"
    return str(Decimal(str(value)).quantize(Decimal("0.0001")))


# ---- 平台展示名 / 站点名称 -------------------------------------------------
#
# 报告所有面向用户的平台标识都用 platform_name（如「通义千问」），而不是裸
# platform_code（如「qwen」）。优先取 AIPlatform.platform_name；缺省时回退到
# services/platforms.py 维护的官方/模力指数/历史 Aidso 字典，再回退 platform_code。

_PLATFORM_DISPLAY_NAMES: dict[str, str] = {}
for _item in OFFICIAL_PLATFORMS:
    _PLATFORM_DISPLAY_NAMES[_item["platform_code"]] = _item["platform_name"]
for _code, _mapping in MOLIZHISHU_PLATFORM_MAPPINGS.items():
    _PLATFORM_DISPLAY_NAMES[_code] = _mapping.get("platform_name") or _code
for _code, _mapping in AIDSO_PLATFORM_MAPPINGS.items():
    _PLATFORM_DISPLAY_NAMES.setdefault(_code, _mapping.get("platform_name") or _code)


def _display_platform_name(code: str | None, name: str | None) -> str:
    """返回对用户展示的平台名：DB 名 → 字典兜底 → code。"""
    if name:
        return name
    if code and code in _PLATFORM_DISPLAY_NAMES:
        return _PLATFORM_DISPLAY_NAMES[code]
    return code or ""


def _load_platform_name_map(db: Session) -> dict[str, str]:
    rows = db.execute(
        select(AIPlatform.platform_code, AIPlatform.platform_name)
    ).all()
    return {code: _display_platform_name(code, name) for code, name in rows}


def _load_domain_site_name_map(db: Session, run_id: int) -> dict[str, str]:
    """从 AnswerCitation 按 domain 聚合最常见的非空 site_name。

    SourceStat 只有 source_name、没有 site_name；站点名称以采集期写入
    ``geo_answer_citation.site_name`` 为准，按 domain 取众数回退到任意非空值。
    """
    rows = db.execute(
        select(AnswerCitation.domain, AnswerCitation.site_name)
        .join(Answer, Answer.id == AnswerCitation.answer_id)
        .join(QueryTask, QueryTask.id == Answer.task_id)
        .where(
            QueryTask.run_id == run_id,
            QueryTask.is_deleted.is_(False),
            Answer.is_deleted.is_(False),
            AnswerCitation.is_deleted.is_(False),
            AnswerCitation.is_citation.is_(True),
            AnswerCitation.site_name.is_not(None),
            AnswerCitation.site_name != "",
        )
    ).all()
    counts: dict[str, dict[str, int]] = {}
    for domain, site_name in rows:
        if not domain:
            continue
        counts.setdefault(domain, {})
        counts[domain][site_name] = counts[domain].get(site_name, 0) + 1
    result: dict[str, str] = {}
    for domain, bucket in counts.items():
        result[domain] = max(bucket.items(), key=lambda item: item[1])[0]
    return result



def _platform_score(platform: dict[str, Any]) -> int:
    mention = _to_decimal(platform["brand_mention_rate"])
    top1 = _to_decimal(platform["brand_top1_mention_rate"])
    top3 = _to_decimal(platform["brand_top3_mention_rate"])
    completeness = _to_decimal(platform["data_completeness_rate"])
    score = (
        mention * Decimal("45")
        + top1 * Decimal("30")
        + top3 * Decimal("15")
        + completeness * Decimal("10")
    )
    return _score_width(score)


def _build_platform_scoreboard(platforms: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows = []
    for platform in platforms:
        score = _platform_score(platform)
        rows.append(
            {
                "platform_code": platform["platform_code"],
                "platform_name": platform.get("platform_name")
                or _display_platform_name(platform["platform_code"], None),
                "score": score,
                "score_width": score,
                "valid_answer_count": platform["valid_answer_count"],
                "brand_mention_percent": _rate_percent(platform["brand_mention_rate"]),
                "brand_mention_width": _rate_width(platform["brand_mention_rate"]),
                "brand_top1_percent": _rate_percent(platform["brand_top1_mention_rate"]),
                "brand_top3_percent": _rate_percent(platform["brand_top3_mention_rate"]),
                "avg_rank_label": _avg_rank_label(platform),
                "mention_status_label": _mention_status_label(platform),
                "summary": (platform["summary_json"] or {}).get("platform_summary", ""),
            }
        )
    rows.sort(key=lambda item: (-item["score"], item["platform_code"]))
    return rows


def _avg_rank_label(platform: dict[str, Any]) -> str:
    prompt_rows = platform.get("prompt_competitiveness_summary") or []
    ranks = [
        _to_decimal(item.get("target_rank"))
        for item in prompt_rows
        if item.get("target_rank") is not None
    ]
    if not ranks:
        return "暂无排名"
    avg = sum(ranks, Decimal("0")) / Decimal(len(ranks))
    return f"{avg.quantize(Decimal('0.1'))}"


def _mention_status_label(platform: dict[str, Any]) -> str:
    rate = _to_decimal(platform["brand_mention_rate"])
    if rate >= Decimal("0.7"):
        return "经常提到"
    if rate >= Decimal("0.35"):
        return "偶尔提到"
    return "很少提到"


def _build_prompt_scene_cards(
    platforms: list[dict[str, Any]],
    prompt_map: dict[int, str],
) -> list[dict[str, Any]]:
    cards = []
    for platform in platforms:
        for item in platform["prompt_competitiveness_summary"]:
            score = _score_width(item.get("competitiveness_score") or 0)
            rank = item.get("target_rank")
            cards.append(
                {
                    "platform_code": platform["platform_code"],
                    "platform_name": platform.get("platform_name")
                    or _display_platform_name(platform["platform_code"], None),
                    "prompt_id": item.get("prompt_id"),
                    "prompt_text": prompt_map.get(item.get("prompt_id"), ""),
                    "score": score,
                    "score_width": score,
                    "target_rank": rank,
                    "rank_label": f"第 {rank} 梯队" if rank else "未提及",
                    "tone": "good" if score >= 70 else "weak",
                }
            )
    cards.sort(key=lambda item: (-item["score"], item["platform_code"], item["prompt_id"] or 0))
    return cards


def _build_source_type_distribution(sources: list[dict[str, Any]]) -> list[dict[str, Any]]:
    totals: dict[str, int] = defaultdict(int)
    for source in sources:
        totals[_source_type_label(source.get("source_type"))] += int(
            source.get("citation_count") or 0
        )
    total = sum(totals.values())
    rows = []
    for label, count in totals.items():
        rate = Decimal(count) / Decimal(total) if total else Decimal("0")
        rows.append(
            {
                "label": label,
                "citation_count": count,
                "share_percent": _rate_percent(rate),
                "share_width": _rate_width(rate),
            }
        )
    rows.sort(key=lambda item: (-item["citation_count"], item["label"]))
    return rows


def _build_top_source_cards(
    sources: list[dict[str, Any]],
    answers: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    domains = {
        source["domain"]: {
            "domain": source["domain"],
            "source_name": source.get("source_name") or source["domain"],
            "site_name": source.get("site_name")
            or source.get("source_name")
            or source["domain"],
            "source_type": _source_type_label(source.get("source_type")),
            "citation_count": int(source.get("citation_count") or 0),
            "share_percent": _rate_percent(source.get("share_rate")),
            "prompts": set(),
            "platforms": set(),
            "examples": [],
        }
        for source in sources
    }
    for answer in answers:
        for citation in answer["citations"]:
            domain = citation.get("domain") or _domain_from_url(citation.get("url"))
            if not domain or domain not in domains:
                continue
            card = domains[domain]
            if answer.get("prompt_text"):
                card["prompts"].add(answer["prompt_text"])
            card["platforms"].add(
                answer.get("platform_name") or answer["platform_code"]
            )
            if len(card["examples"]) < 2:
                card["examples"].append(
                    {
                        "title": citation.get("title") or domain,
                        "url": citation.get("url") or "",
                    }
                )
    cards = []
    for card in domains.values():
        cards.append(
            {
                **card,
                "prompts": sorted(card["prompts"])[:5],
                "platforms": sorted(card["platforms"])[:6],
            }
        )
    cards.sort(key=lambda item: (-item["citation_count"], item["domain"]))
    # 高权重来源内容追踪仅展示引用占比 Top5
    return cards[:5]


def _build_recommendations(
    platforms: list[dict[str, Any]],
    prompt_cards: list[dict[str, Any]],
    source_cards: list[dict[str, Any]],
) -> list[dict[str, str]]:
    recommendations: list[dict[str, str]] = []

    def _display(platform: dict[str, Any]) -> str:
        return platform.get("platform_name") or platform["platform_code"]

    # 1) 透传各平台 Agent 洞察建议，并补齐可执行结构字段
    for platform in platforms:
        display = _display(platform)
        suggestions = (platform.get("improvement_json") or {}).get("suggestions") or []
        top_sources = platform.get("top_sources") or []
        target_sources = (
            "、".join(str(s.get("domain")) for s in top_sources[:3] if s.get("domain"))
            or "官网栏目与权威信源"
        )
        for item in suggestions:
            title = item.get("title")
            detail = item.get("detail")
            if title and detail:
                recommendations.append(
                    {
                        "title": title,
                        "basis": f"{display} 平台 Agent 洞察",
                        "action": detail,
                        "target_platforms": display,
                        "target_sources": target_sources,
                        "content_form": "平台专属优化内容",
                        "channel": "官网栏目与 AI 问答覆盖",
                        "expected_metric": "提升该平台品牌可见度与提及率",
                    }
                )

    weak_platforms = [
        _display(item)
        for item in platforms
        if _to_decimal(item["brand_mention_rate"]) < Decimal("0.5")
    ]
    weak_prompts = [item for item in prompt_cards if item["score"] < 70]

    # 2) GEO 内容生成方向：围绕低表现问题场景补齐可被引用的问答/专题内容
    if weak_prompts:
        weak_prompt_platforms = sorted(
            {item.get("platform_name") or item.get("platform_code") for item in weak_prompts}
        )
        recommendations.append(
            {
                "title": "补齐 GEO 问答与场景内容生成",
                "basis": f"{len(weak_prompts)} 个平台-问题组合未进入高竞争力区间（第 1-2 梯队）",
                "action": "围绕低分问题补充可被 AI 引用的结构化问答、专题页与案例，明确目标品牌差异化卖点。",
                "target_platforms": "、".join(weak_prompt_platforms[:4]) or "全平台",
                "target_sources": "官网 FAQ、结构化问答页、专题落地页",
                "content_form": "GEO 结构化问答与专题内容",
                "channel": "官网栏目 + AI 问答覆盖",
                "expected_metric": "目标品牌进入第 1-2 梯队、提及率 +10%",
            }
        )

    # 3) 文章发布方向：在高权重信源投放深度内容，或建设权威信源
    if source_cards:
        top = source_cards[0]
        recommendations.append(
            {
                "title": "在高权重信源发布深度文章",
                "basis": f"TOP 来源 {top['domain']} 已被引用 {top.get('citation_count', 0)} 次",
                "action": "针对高频来源域名投放深度文章、媒体稿与案例，补充品牌卖点与核心场景表述，放大既有信源权重。",
                "target_platforms": "全平台",
                "target_sources": f"{top['domain']}（{top.get('site_name') or top['domain']}）等高权重域名",
                "content_form": "深度文章 / 媒体稿 / 行业案例",
                "channel": "媒体专栏、自媒体、行业站点发布",
                "expected_metric": "引用占比 +15%、信源覆盖扩大",
            }
        )
    else:
        recommendations.append(
            {
                "title": "建立可被 AI 引用的权威信源",
                "basis": "本轮未形成稳定引用来源",
                "action": "建设官网栏目、媒体稿与结构化问答页，为模型提供可追溯的品牌证据。",
                "target_platforms": "全平台",
                "target_sources": "官网、行业媒体、问答社区",
                "content_form": "权威信源文章与问答",
                "channel": "官网栏目 + 媒体发布",
                "expected_metric": "形成稳定引用来源、引用率提升",
            }
        )

    # 4) 市场营销方向：在低可见平台扩大声量与口碑
    if weak_platforms:
        recommendations.append(
            {
                "title": "扩大品牌声量与口碑营销",
                "basis": f"{', '.join(weak_platforms[:4])} 品牌提及率低于 50%",
                "action": "在低可见平台开展口碑内容、KOL 合作与活动投放，引导用户主动检索与讨论目标品牌。",
                "target_platforms": "、".join(weak_platforms[:4]),
                "target_sources": "社群、论坛、PR 渠道",
                "content_form": "口碑内容 / 活动素材 / 投放创意",
                "channel": "社群运营、PR、广告投放",
                "expected_metric": "品牌提及率 +10%、声量份额提升",
            }
        )

    return recommendations[:8]


def _build_diagnosis(
    *,
    target_brand_name: str,
    platforms: list[dict[str, Any]],
    scoreboard: list[dict[str, Any]],
    prompt_cards: list[dict[str, Any]],
    source_cards: list[dict[str, Any]],
    recommendations: list[dict[str, str]],
) -> dict[str, Any]:
    # 报告级 GEO 综合得分统一口径：优先取目标品牌 brand_score（与品牌/竞品综合排名、
    # KPI 同源），无 brand_metrics 时回退到平台得分均值，避免同一份报告出现两套分数。
    platform_avg = (
        round(sum(item["score"] for item in scoreboard) / len(scoreboard))
        if scoreboard
        else 0
    )
    target_score = target_brand_score(platforms, target_brand_name)
    overall_score = target_score if target_score is not None else platform_avg
    if overall_score >= 80:
        level = "整体表现领先"
    elif overall_score >= 60:
        level = "整体表现稳定"
    elif overall_score >= 40:
        level = "存在提升空间"
    else:
        level = "亟需优化"

    best = (
        scoreboard[0].get("platform_name") or scoreboard[0]["platform_code"]
        if scoreboard
        else "暂无平台"
    )
    worst = (
        scoreboard[-1].get("platform_name") or scoreboard[-1]["platform_code"]
        if scoreboard
        else "暂无平台"
    )
    strengths = []
    risks = []
    if scoreboard:
        strengths.append(f"{best} 平台综合得分最高，品牌可见度基础较好。")
        if scoreboard[0]["brand_mention_width"] >= 70:
            strengths.append("核心平台已形成稳定品牌提及，可作为内容优化样板。")
        if source_cards:
            strengths.append(f"{source_cards[0]['domain']} 等来源已进入 AI 引用链路。")
        if scoreboard[-1]["brand_mention_width"] < 50:
            risks.append(f"{worst} 平台品牌提及偏弱，用户优先获取品牌信息的概率较低。")
    if prompt_cards and any(item["score"] < 70 for item in prompt_cards):
        risks.append("部分问题场景未形成高竞争力回答，需要补齐场景内容与权威证据。")
    if not source_cards:
        risks.append("引用来源不足，报告缺少可追溯的权威内容支撑。")
    if not risks:
        risks.append("当前主要风险集中在持续维护排名与扩展更多问题场景覆盖。")

    summary = (
        f"{target_brand_name} 本轮 GEO 综合得分 {overall_score}，{level}。"
        f"建议围绕平台差异、问题场景和高权重信源持续优化。"
    )
    return {
        "overall_score": overall_score,
        "overall_score_width": overall_score,
        "level": level,
        "summary": summary,
        "strengths": strengths[:4],
        "risks": risks[:4],
        "recommendation_count": len(recommendations),
    }


def _load_comprehensive_rank_by_brand_id(
    db: Session,
    *,
    project_id: int,
    run_id: int,
    target_brand_id: int,
    competitor_brand_ids: list[int],
) -> dict[int, int]:
    """读取配置品牌的全局综合名次映射：brand_id -> comprehensive_rank。

    优先读 Task 4 写入的 ``geo_metric_snapshot`` 规范快照（``metric_code=
    'brand_comprehensive_rank'``、``platform_code=NULL``、``prompt_id=NULL``、
    ``brand_id`` 限定 target+competitor）；缺快照时（历史 Run / 非 molizhishu 采集）
    回退到 ``get_competitor_analysis``：molizhishu Run 取其 Task 2 全品牌聚合口径
    （all_observed），OFFICIAL Run 取其配置集 competition ranking（configured），
    与竞品分析 API 同源同值。

    返回的 dict 只包含配置品牌（target+competitor），且 ``comprehensive_rank`` 不为
    None。缺值品牌直接缺省（由 template_builder 把 ``comprehensive_rank_label`` 渲染
    为 ``—``）。
    """
    configured_ids = {target_brand_id, *competitor_brand_ids}
    if not configured_ids:
        return {}

    # 优先：Task 4 快照（规范口径，仅 molizhishu 完整 Run 才有）
    snapshot_rows = (
        db.execute(
            select(MetricSnapshot).where(
                MetricSnapshot.project_id == project_id,
                MetricSnapshot.run_id == run_id,
                MetricSnapshot.metric_code == "brand_comprehensive_rank",
                MetricSnapshot.platform_code.is_(None),
                MetricSnapshot.prompt_id.is_(None),
                MetricSnapshot.brand_id.in_(configured_ids),
                MetricSnapshot.is_deleted.is_(False),
            )
        )
        .scalars()
        .all()
    )
    if snapshot_rows:
        result: dict[int, int] = {}
        for row in snapshot_rows:
            if row.brand_id is None or row.metric_value is None:
                continue
            result[int(row.brand_id)] = int(row.metric_value)
        return result

    # 回退：委托竞品分析 API 同源计算（molizhishu→all_observed；official→configured）。
    # 4 个 boards 对同一 brand_id 的 comprehensive_rank 一致，按 board 并集是安全的。
    analysis = get_competitor_analysis(db, project_id, run_id=run_id)
    result: dict[int, int] = {}
    for board_rows in (analysis.get("boards") or {}).values():
        for row in board_rows:
            brand_id = row.get("brand_id")
            rank = row.get("comprehensive_rank")
            if brand_id is None or rank is None:
                continue
            if int(brand_id) not in configured_ids:
                continue
            result[int(brand_id)] = int(rank)
    return result


class PeriodicReportNoData(Exception):
    """周期范围内无可用分析数据。"""


# 加载 Prompt 文本与核心词文本映射，供回答摘录展示使用。
def _load_prompt_and_keyword_maps(
    db: Session, *, run_id: int, project_id: int
) -> tuple[dict[int, str], dict[int, int | None], dict[int, str]]:
    prompt_rows = list(
        db.execute(
            select(Prompt, QueryTask)
            .join(QueryTask, QueryTask.prompt_id == Prompt.id)
            .where(
                QueryTask.run_id == run_id,
                QueryTask.is_deleted.is_(False),
                Prompt.is_deleted.is_(False),
            )
        )
        .all()
    )
    prompt_map: dict[int, str] = {}
    prompt_core_keyword_map: dict[int, int | None] = {}
    for prompt, _task in prompt_rows:
        prompt_map[prompt.id] = prompt.prompt_text
        prompt_core_keyword_map[prompt.id] = prompt.core_keyword_id
    core_keyword_text_map = {
        row.id: row.keyword
        for row in db.execute(
            select(CoreKeyword).where(CoreKeyword.project_id == project_id)
        ).scalars().all()
    }
    return prompt_map, prompt_core_keyword_map, core_keyword_text_map


# 将 ORM Answer 列表组装为报告上下文使用的回答结构（含引用、平台名、核心词）。
def _build_answer_payload(
    answers,
    platform_name_map: dict[str, str],
    prompt_map: dict[int, str],
    prompt_core_keyword_map: dict[int, int | None],
    core_keyword_text_map: dict[int, str],
) -> list[dict[str, Any]]:
    payload = []
    for answer in answers:
        core_keyword_id = prompt_core_keyword_map.get(answer.prompt_id)
        payload.append(
            {
                "platform_code": answer.platform_code,
                "platform_name": platform_name_map.get(
                    answer.platform_code,
                    _display_platform_name(answer.platform_code, None),
                ),
                "prompt_id": answer.prompt_id,
                "prompt_text": prompt_map.get(answer.prompt_id, ""),
                "core_keyword_id": core_keyword_id,
                "core_keyword": core_keyword_text_map.get(core_keyword_id, "")
                if core_keyword_id is not None
                else "",
                "raw_text": answer.raw_text,
                "raw_text_html": html_escape(answer.raw_text),
                "model_name": answer.model_name,
                "latency_ms": answer.latency_ms,
                "collected_at": answer.collected_at.isoformat()
                if answer.collected_at
                else None,
                "citations": [
                    {
                        "title": citation.title,
                        "url": citation.url,
                        "domain": citation.domain,
                        "site_name": citation.site_name or "",
                        "source_type": citation.source_type,
                    }
                    for citation in answer.citations
                    if citation.is_citation
                ],
            }
        )
    return payload


# 跨 Run 聚合 SourceStat：同 domain 引用次数加总后重算占比与排名。
def _aggregate_source_stats_for_runs(
    db: Session, run_ids: list[int]
) -> list[dict[str, Any]]:
    if not run_ids:
        return []
    rows = list(
        db.execute(
            select(SourceStat).where(
                SourceStat.run_id.in_(tuple(run_ids)),
                SourceStat.is_deleted.is_(False),
            )
        ).scalars().all()
    )
    bucket: dict[tuple[str, str], dict[str, Any]] = {}
    for row in rows:
        key = (row.platform_code, row.domain)
        b = bucket.setdefault(
            key,
            {
                "platform_code": row.platform_code,
                "domain": row.domain,
                "source_name": row.source_name,
                "site_name": row.source_name or row.domain or "",
                "source_type": row.source_type,
                "citation_count": 0,
                "brand_related_count": 0,
                "share_rate": Decimal("0"),
                "rank_no": None,
            },
        )
        b["citation_count"] += int(row.citation_count or 0)
        b["brand_related_count"] += int(row.brand_related_count or 0)
    total = sum(b["citation_count"] for b in bucket.values()) or Decimal(1)
    ordered = sorted(
        bucket.values(), key=lambda b: (-b["citation_count"], b["domain"])
    )
    for index, b in enumerate(ordered, start=1):
        b["share_rate"] = _decimal(Decimal(b["citation_count"]) / Decimal(total))
        b["rank_no"] = index
    return ordered


# 按 valid_answer_count 加权计算周期平台数据完整度，无平台返回 "0"。
def _weighted_completeness(platforms: list[dict[str, Any]]) -> str:
    total_valid = Decimal(sum(int(p.get("valid_answer_count") or 0) for p in platforms))
    if total_valid == 0:
        return "0"
    weighted = sum(
        _to_decimal(p["data_completeness_rate"]) * Decimal(int(p.get("valid_answer_count") or 0))
        for p in platforms
    )
    return str(weighted / total_valid)


# 按项目与周期构建周期报告上下文：复用 daily_latest scope 与 dashboard 跨 Run 聚合，
# 不另写选 Run 逻辑；不可加总洞察（answers/agent_insights）取 anchor run。
def build_periodic_report_context(
    db: Session, project_id: int, period_start: datetime, period_end: datetime
) -> dict[str, Any]:
    from app.geo_monitoring.services.analysis_scope import resolve_metric_scope
    from app.geo_monitoring.services.dashboard import (
        _aggregated_platform_analysis_payload,
        _load_platform_analyses_for_runs,
    )

    scope = resolve_metric_scope(
        db,
        project_id,
        run_id=None,
        start_at=period_start,
        end_at=period_end,
        end_exclusive=True,  # 周期报告左闭右开 [start, end)
    )
    if not scope.run_ids or scope.anchor_run_id is None:
        raise PeriodicReportNoData(
            f"project_id={project_id} no eligible runs in period"
        )

    anchor_base = load_run_context(db, scope.anchor_run_id)
    project: MonitorProject = anchor_base["project"]
    anchor_run: MonitorRun = anchor_base["run"]
    target_brand_id = anchor_base["target_brand_id"]
    target_brand_name = anchor_base["target_brand_name"]

    platform_name_map = _load_platform_name_map(db)
    site_name_map = _load_domain_site_name_map(db, scope.anchor_run_id)

    # 确定性指标跨 Run 聚合（与 dashboard build_dashboard_overview 同源同口径）
    analysis_rows = _load_platform_analyses_for_runs(
        db, run_ids=list(scope.run_ids), platform_codes=None
    )
    rows_by_code: dict[str, list[Any]] = defaultdict(list)
    for row in analysis_rows:
        rows_by_code[row.platform_code].append(row)

    platforms: list[dict[str, Any]] = []
    for code, rows in rows_by_code.items():
        agg = _aggregated_platform_analysis_payload(
            rows, anchor_run_id=scope.anchor_run_id, target_brand_id=target_brand_id
        )
        if agg is None:
            continue
        platforms.append(
            {
                "platform_code": code,
                "platform_name": platform_name_map.get(
                    code, _display_platform_name(code, None)
                ),
                "status": agg.get("status"),
                "valid_answer_count": agg.get("valid_answer_count") or 0,
                "data_completeness_rate": _decimal(agg.get("data_completeness_rate")),
                "brand_mention_rate": _decimal(agg.get("brand_mention_rate")),
                "brand_first_rate": _decimal(agg.get("brand_top1_mention_rate")),
                "brand_first_among_mentions_rate": _decimal(
                    agg.get("brand_first_among_mentions_rate")
                ),
                "brand_top1_mention_rate": _decimal(agg.get("brand_top1_mention_rate")),
                "brand_top3_mention_rate": _decimal(agg.get("brand_top3_mention_rate")),
                "top_competitors": agg.get("top_competitors") or [],
                "top_sources": agg.get("top_sources") or [],
                "prompt_competitiveness_summary": agg.get(
                    "prompt_competitiveness_summary"
                )
                or [],
                "improvement_json": agg.get("improvement_json") or {},
                "summary_json": agg.get("summary_json") or {},
            }
        )

    sources = _aggregate_source_stats_for_runs(db, list(scope.run_ids))
    # 不可加总洞察：answers / prompt 映射 / agent_insights 取 anchor run
    prompt_map, prompt_core_keyword_map, core_keyword_text_map = (
        _load_prompt_and_keyword_maps(
            db, run_id=scope.anchor_run_id, project_id=project.id
        )
    )
    answers = _build_answer_payload(
        anchor_base["answers"], platform_name_map, prompt_map,
        prompt_core_keyword_map, core_keyword_text_map,
    )
    # 补齐 sources 的站点名映射
    for source in sources:
        if site_name_map.get(source["domain"]):
            source["site_name"] = site_name_map[source["domain"]]

    agent_rows = list(
        db.execute(
            select(AgentExecution).where(
                AgentExecution.run_id == scope.anchor_run_id,
                AgentExecution.is_deleted.is_(False),
                AgentExecution.status == "success",
            )
        ).scalars().all()
    )
    agent_insights = [
        {
            "platform_code": row.platform_code,
            "platform_name": platform_name_map.get(
                row.platform_code, _display_platform_name(row.platform_code, None)
            ),
            "agent_code": row.agent_code,
            "output_json": row.output_json or {},
            "model_name": row.model_name,
        }
        for row in agent_rows
    ]

    platform_scoreboard = _build_platform_scoreboard(platforms)
    prompt_scene_cards = _build_prompt_scene_cards(platforms, prompt_map)
    source_type_distribution = _build_source_type_distribution(sources)
    top_source_cards = _build_top_source_cards(sources, answers)
    action_recommendations = _build_recommendations(
        platforms, prompt_scene_cards, top_source_cards
    )
    diagnosis = _build_diagnosis(
        target_brand_name=target_brand_name,
        platforms=platforms,
        scoreboard=platform_scoreboard,
        prompt_cards=prompt_scene_cards,
        source_cards=top_source_cards,
        recommendations=action_recommendations,
    )
    pooled_sample_counts = _pooled_brand_metric_counts(platforms)

    context = {
        "project": {
            "id": project.id,
            "name": project.project_name,
            "industry": project.industry,
            "report_title": project.report_title or project.project_name,
            "report_subtitle": project.report_subtitle or "",
            "official_domain": project.official_domain or "",
        },
        "run": {
            "id": anchor_run.id,
            "run_no": anchor_run.run_no,
            "status": anchor_run.status,
            "analysis_status": anchor_run.analysis_status,
            "prompt_set_version": scope.prompt_set_version,
            "valid_answer_count": sum(
                int(p["valid_answer_count"] or 0) for p in platforms
            ),
            "brand_metric_answer_count": pooled_sample_counts[
                "brand_metric_answer_count"
            ],
            "excluded_brand_answer_count": pooled_sample_counts[
                "excluded_brand_answer_count"
            ],
            "data_completeness_rate": _decimal(_weighted_completeness(platforms)),
            "completed_at": anchor_run.completed_at.isoformat()
            if anchor_run.completed_at
            else None,
            "period_start": period_start.isoformat(),
            "period_end": period_end.isoformat(),
            "report_type": "periodic",
        },
        "target_brand_name": target_brand_name,
        "platforms": platforms,
        "sources": sources,
        "answers": answers,
        "agent_insights": agent_insights,
        "diagnosis": diagnosis,
        "platform_scoreboard": platform_scoreboard,
        "prompt_scene_cards": prompt_scene_cards,
        "source_type_distribution": source_type_distribution,
        "top_source_cards": top_source_cards,
        "action_recommendations": action_recommendations,
    }
    context["overall_kpi_items"] = compute_overall_kpis(context)
    context["tier_note"] = tier_explanation()
    context["appendix_rows"] = build_appendix_rows(answers)
    context["platform_source_top5_tables"] = build_platform_source_top_tables(sources)
    # 与单 Run 报告同源：注入配置品牌映射 + anchor Run 综合名次。
    # 禁止传空 dict——_extract_brand_metrics 对非 None 映射启用过滤，空 dict 会清空排名。
    competitor_brand_ids = list(anchor_base.get("competitor_brand_ids") or [])
    brand_id_by_brand_name = {
        name: bid
        for bid, name in (anchor_base.get("brand_names") or {}).items()
        if bid in {target_brand_id, *competitor_brand_ids}
    }
    comprehensive_rank_by_brand_id = _load_comprehensive_rank_by_brand_id(
        db,
        project_id=project.id,
        run_id=anchor_run.id,
        target_brand_id=target_brand_id,
        competitor_brand_ids=competitor_brand_ids,
    )
    context["brand_id_by_brand_name"] = brand_id_by_brand_name
    context["comprehensive_rank_by_brand_id"] = comprehensive_rank_by_brand_id
    context["brand_ranking_rows"] = _extract_brand_metrics(
        platforms,
        target_brand_name,
        comprehensive_rank_by_brand_id=comprehensive_rank_by_brand_id,
        brand_id_by_brand_name=brand_id_by_brand_name,
    )
    return context


# 聚合运行、平台分析、来源统计与回答数据，构建报告渲染上下文。
def build_report_context(db: Session, run_id: int) -> dict[str, Any]:
    base = load_run_context(db, run_id)
    run: MonitorRun = base["run"]
    project: MonitorProject = base["project"]

    # 平台展示名 / 站点名称映射，供所有模块对外展示时使用
    platform_name_map = _load_platform_name_map(db)
    site_name_map = _load_domain_site_name_map(db, run_id)

    # 加载各平台分析结果
    platform_rows = list(
        db.execute(
            select(PlatformAnalysis).where(
                PlatformAnalysis.run_id == run_id,
                PlatformAnalysis.is_deleted.is_(False),
            )
        )
        .scalars()
        .all()
    )
    # 加载引用来源统计
    source_rows = list(
        db.execute(
            select(SourceStat).where(
                SourceStat.run_id == run_id,
                SourceStat.is_deleted.is_(False),
            )
        )
        .scalars()
        .all()
    )
    # 加载成功的 Agent 语义分析输出
    agent_rows = list(
        db.execute(
            select(AgentExecution).where(
                AgentExecution.run_id == run_id,
                AgentExecution.is_deleted.is_(False),
                AgentExecution.status == "success",
            )
        )
        .scalars()
        .all()
    )

    # 关联 Prompt 文本与核心词映射，组装回答及其引用列表
    prompt_map, prompt_core_keyword_map, core_keyword_text_map = (
        _load_prompt_and_keyword_maps(db, run_id=run.id, project_id=project.id)
    )
    answers = _build_answer_payload(
        base["answers"], platform_name_map, prompt_map,
        prompt_core_keyword_map, core_keyword_text_map,
    )

    platforms = []
    for row in platform_rows:
        platforms.append(
            {
                "platform_code": row.platform_code,
                "platform_name": platform_name_map.get(
                    row.platform_code,
                    _display_platform_name(row.platform_code, None),
                ),
                "status": row.status,
                "valid_answer_count": row.valid_answer_count,
                "data_completeness_rate": _decimal(row.data_completeness_rate),
                "brand_mention_rate": _decimal(row.brand_mention_rate),
                "brand_first_rate": _decimal(row.brand_first_rate),
                "brand_first_among_mentions_rate": _decimal(
                    row.brand_first_among_mentions_rate
                ),
                "brand_top1_mention_rate": _summary_metric_rate(
                    row,
                    "brand_top1_mention_rate",
                )
                if row.summary_json
                else _decimal(row.brand_first_rate),
                "brand_top3_mention_rate": _summary_metric_rate(
                    row,
                    "brand_top3_mention_rate",
                ),
                "top_competitors": row.top_competitors or [],
                "top_sources": row.top_sources or [],
                "prompt_competitiveness_summary": row.prompt_competitiveness_summary
                or [],
                "improvement_json": row.improvement_json or {},
                "summary_json": row.summary_json or {},
            }
        )

    sources = [
        {
            "platform_code": row.platform_code,
            "platform_name": platform_name_map.get(
                row.platform_code,
                _display_platform_name(row.platform_code, None),
            ),
            "domain": row.domain,
            "source_name": row.source_name,
            "site_name": site_name_map.get(row.domain)
            or row.source_name
            or row.domain
            or "",
            "source_type": row.source_type,
            "citation_count": row.citation_count,
            "brand_related_count": row.brand_related_count,
            "share_rate": _decimal(row.share_rate),
            "rank_no": row.rank_no,
        }
        for row in source_rows
    ]

    agent_insights = [
        {
            "platform_code": row.platform_code,
            "platform_name": platform_name_map.get(
                row.platform_code,
                _display_platform_name(row.platform_code, None),
            ),
            "agent_code": row.agent_code,
            "output_json": row.output_json or {},
            "model_name": row.model_name,
        }
        for row in agent_rows
    ]

    platform_scoreboard = _build_platform_scoreboard(platforms)
    prompt_scene_cards = _build_prompt_scene_cards(platforms, prompt_map)
    source_type_distribution = _build_source_type_distribution(sources)
    top_source_cards = _build_top_source_cards(sources, answers)
    action_recommendations = _build_recommendations(
        platforms,
        prompt_scene_cards,
        top_source_cards,
    )
    diagnosis = _build_diagnosis(
        target_brand_name=base["target_brand_name"],
        platforms=platforms,
        scoreboard=platform_scoreboard,
        prompt_cards=prompt_scene_cards,
        source_cards=top_source_cards,
        recommendations=action_recommendations,
    )

    # Task 10：从各平台 summary_json.metrics 池化样本池计数。
    # 项目级自然样本数和排除数通过平台求和，禁止使用 Run 总任务数推导；
    # 此处先按 platforms 池化，再写入 context["run"] 供 Markdown 模板使用
    # （HTML/PDF 路径在 template_builder.build_structured_report 中再独立池化一次，
    # 二者读取相同 summary_json 来源，结果一致）。
    pooled_sample_counts = _pooled_brand_metric_counts(platforms)

    context = {
        "project": {
            "id": project.id,
            "name": project.project_name,
            "industry": project.industry,
            "report_title": project.report_title or project.project_name,
            "report_subtitle": project.report_subtitle or "",
            "official_domain": project.official_domain or "",
        },
        "run": {
            "id": run.id,
            "run_no": run.run_no,
            "status": run.status,
            "analysis_status": run.analysis_status,
            "prompt_set_version": run.prompt_set_version,
            "valid_answer_count": run.valid_answer_count,
            # Task 10：自然品牌指标样本池计数 + 排除品牌导向回答数。
            # 与 valid_answer_count（Run 总有效回答数）并列展示，便于读者核对口径。
            "brand_metric_answer_count": pooled_sample_counts["brand_metric_answer_count"],
            "excluded_brand_answer_count": pooled_sample_counts["excluded_brand_answer_count"],
            "data_completeness_rate": _decimal(run.data_completeness_rate),
            "completed_at": run.completed_at.isoformat() if run.completed_at else None,
        },
        "target_brand_name": base["target_brand_name"],
        "platforms": platforms,
        "sources": sources,
        "answers": answers,
        "agent_insights": agent_insights,
        "diagnosis": diagnosis,
        "platform_scoreboard": platform_scoreboard,
        "prompt_scene_cards": prompt_scene_cards,
        "source_type_distribution": source_type_distribution,
        "top_source_cards": top_source_cards,
        "action_recommendations": action_recommendations,
    }
    # 9 个整体 KPI、梯队说明、每核心词摘录、各平台引用 Top5 表，供 Markdown 与结构化 ReportDocument 共用
    context["overall_kpi_items"] = compute_overall_kpis(context)
    context["tier_note"] = tier_explanation()
    context["appendix_rows"] = build_appendix_rows(answers)
    context["platform_source_top5_tables"] = build_platform_source_top_tables(sources)
    # Task 7 + Fix 5: 先解析配置品牌的全局综合名次 + brand_name 反查 brand_id 的映射，
    # 再交给 _extract_brand_metrics 让 Markdown 表格与 HTML/PDF 同源（5 列契约）。
    # 综合名次优先取 Task 4 写入的 ``brand_comprehensive_rank`` 快照（规范口径），
    # 历史 Run / 非 molizhishu 采集缺快照时回退到竞品分析 API 同源口径（all_observed /
    # configured）；renderer 一次性解析，template_builder 只消费 dict。
    target_brand_id = base["target_brand_id"]
    competitor_brand_ids = list(base.get("competitor_brand_ids") or [])
    brand_id_by_brand_name = {
        name: bid
        for bid, name in (base.get("brand_names") or {}).items()
        if bid in {target_brand_id, *competitor_brand_ids}
    }
    comprehensive_rank_by_brand_id = _load_comprehensive_rank_by_brand_id(
        db,
        project_id=project.id,
        run_id=run.id,
        target_brand_id=target_brand_id,
        competitor_brand_ids=competitor_brand_ids,
    )
    context["brand_id_by_brand_name"] = brand_id_by_brand_name
    context["comprehensive_rank_by_brand_id"] = comprehensive_rank_by_brand_id
    # 品牌/竞品综合排名行：注入 brand_id/comprehensive_rank 过滤未知品牌，与 HTML/PDF 同源
    context["brand_ranking_rows"] = _extract_brand_metrics(
        platforms,
        base["target_brand_name"],
        comprehensive_rank_by_brand_id=comprehensive_rank_by_brand_id,
        brand_id_by_brand_name=brand_id_by_brand_name,
    )
    return context


# 使用 Jinja2 模板将上下文渲染为 Markdown 报告。
def render_markdown(context: dict[str, Any]) -> str:
    template = _jinja_env.get_template("report.md.j2")
    return template.render(**context)


# 使用结构化模板将上下文渲染为 HTML 报告。
# 与 HTML 预览、PDF 下载共用 build_structured_report(context) 的 ReportDocument。
def render_html(context: dict[str, Any]) -> str:
    return render_html_from_context(context)
