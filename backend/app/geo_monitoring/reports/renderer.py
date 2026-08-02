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
    CoreKeyword,
    MonitorProject,
    MonitorRun,
    Prompt,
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
from app.geo_monitoring.services.metadata import resolve_display_source_type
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



class PeriodicReportNoData(Exception):
    """周期范围内无可用分析数据。"""




# 按项目与周期构建周期报告上下文：ObservationScope 兼容 cohort + Metric Engine。
def build_periodic_report_context(
    db: Session, project_id: int, period_start: datetime, period_end: datetime
) -> dict[str, Any]:
    from app.geo_monitoring.reports.observation_context import (
        build_observation_periodic_report_context,
    )

    return build_observation_periodic_report_context(
        db, project_id, period_start, period_end
    )


# 聚合 Observation 事实，构建报告渲染上下文（Markdown/HTML/PDF 同源）。
def build_report_context(db: Session, run_id: int) -> dict[str, Any]:
    from app.geo_monitoring.reports.observation_context import (
        build_observation_report_context,
    )

    return build_observation_report_context(db, run_id)


# 使用 Jinja2 模板将上下文渲染为 Markdown 报告。
def render_markdown(context: dict[str, Any]) -> str:
    template = _jinja_env.get_template("report.md.j2")
    return template.render(**context)


# 使用结构化模板将上下文渲染为 HTML 报告。
# 与 HTML 预览、PDF 下载共用 build_structured_report(context) 的 ReportDocument。
def render_html(context: dict[str, Any]) -> str:
    return render_html_from_context(context)
