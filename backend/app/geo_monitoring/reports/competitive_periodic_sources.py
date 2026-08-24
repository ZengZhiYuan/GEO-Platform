"""二期竞争周期报告第 2 章：信源事实 + 生成域优化投影（只读）。

事实分层（设计 §6.2）：
- 优化问题 / 优先级 / 优化理由来自生成域经监测域投影写入的脱敏快照；
- 优化分析固定 7 天窗口，月报/季报跨多批次时**逐批展示**（批次 + completed_at），
  不拼接成“本期总览结论”；
- ``optimization_reason`` 只作为“基于监测证据的优化分析”展示，标注分析批次，
  不修改任何确定性统计数值；
- 「预期指标」固定显示“暂无运营目标”（人工台账接入前），不编造预期值。
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from app.geo_monitoring.reports.competitive_periodic_model import (
    format_local_datetime,
    SECTION_STATUS_COMPLETE,
    SECTION_STATUS_NOT_CONFIGURED,
    SECTION_STATUS_PARTIAL,
    section_status,
)
from app.geo_monitoring.services.generation_report_projection import (
    PROJECTION_SOURCE_ARTICLE,
    PROJECTION_SOURCE_OPTIMIZATION_ANALYSIS,
    list_generation_report_projections,
)

# 优化分析优先级 → 展示标签（high/medium/low 为生成域枚举，非 P0/P1/P2）
_PRIORITY_LABELS = {"high": "高", "medium": "中", "low": "低"}
_PRIORITY_ORDER = {"高": 0, "中": 1, "低": 2}


def _issue_rows_from_projection(snapshot: dict[str, Any]) -> list[dict[str, Any]]:
    """从优化分析快照提取 issue 行，并标注分析批次锚点。"""
    issues = snapshot.get("issues") or []
    batch_label = (
        f"分析批次 {snapshot.get('analysis_id')}"
        f" · {snapshot.get('completed_at') or '时间未知'}"
    )
    rows: list[dict[str, Any]] = []
    for issue in issues:
        priority = str(issue.get("priority") or "low")
        rows.append(
            {
                "issue_id": issue.get("issue_id"),
                "priority": _PRIORITY_LABELS.get(priority, priority),
                "priority_code": priority,
                "source": issue.get("prompt_type_label") or "—",
                "reason": str(issue.get("optimization_reason") or "暂无优化理由"),
                "reason_batch": batch_label,
                "citation_count": None,  # 信源级引用数由监测信源分析提供；此处不编造
                "target_platforms": ", ".join(
                    issue.get("platform_codes") or []
                )
                or "—",
                "expected_metric": "暂无运营目标",
                "prompt_id": issue.get("prompt_id"),
                "analyzed_at": issue.get("analyzed_at"),
            }
        )
    return rows


def _adapted_platform_text(adapted_platform: Any) -> str:
    """适配平台兼容两种快照形态：JSON list（实际模型）或 dict。"""
    if isinstance(adapted_platform, dict):
        return ", ".join(adapted_platform.get("platform_codes") or []) or "—"
    if isinstance(adapted_platform, list):
        return ", ".join(str(code) for code in adapted_platform) or "—"
    return "—"


def _article_cards_from_projections(
    article_snapshots: list[dict[str, Any]],
    issue_by_issue_id: dict[int, dict[str, Any]],
    *,
    timezone: str = "Asia/Shanghai",
) -> list[dict[str, Any]]:
    """策略卡：已生成文章 + 关联优化问题（来源/适配平台/文章类型）。

    按 ``optimization_issue_ids``（issue_id）精确关联，与 prompt 无关；
    同一 Prompt 跨多个分析批次的 issue 均能命中。
    """
    cards: list[dict[str, Any]] = []
    for snapshot in article_snapshots:
        if snapshot.get("status") != "completed":
            continue
        issue_ids = snapshot.get("optimization_issue_ids") or []
        linked = [
            issue_by_issue_id[int(issue_id)]
            for issue_id in issue_ids
            if int(issue_id) in issue_by_issue_id
        ]
        priority = (
            linked[0]["priority"]
            if linked
            else "—"
        )
        cards.append(
            {
                "priority": priority,
                "title": snapshot.get("title") or "（未命名文章）",
                "source": (
                    str((snapshot.get("publication_source") or {}).get("name") or "—")
                    if isinstance(snapshot.get("publication_source"), dict)
                    else "—"
                ),
                "target_platforms": _adapted_platform_text(
                    snapshot.get("adapted_platform")
                ),
                "expected_metric": "暂无运营目标",
                "article_type": (
                    str(
                        (snapshot.get("article_type") or {}).get(
                            "article_type_name", "—"
                        )
                    )
                    if isinstance(snapshot.get("article_type"), dict)
                    else "—"
                ),
                "generation_completed_at": format_local_datetime(
                    snapshot.get("generation_completed_at"), timezone
                ),
            }
        )
    cards.sort(key=lambda c: _PRIORITY_ORDER.get(str(c["priority"]), 9))
    return cards


def _prompt_source_facts(
    db: Session,
    project_id: int,
    period_start,
    period_end,
    prompt_ids: list[int],
) -> dict[int, dict[str, Any]] | None:
    """周期内各 Prompt 的信源事实：来源类型、引用数、域名数。

    一次批量聚合（``get_source_facts_by_prompt``，与监测窗口同口径），
    避免逐 Prompt 重复完整信源分析（N+1）；聚合失败返回 None（传播
    unavailable，不伪装为零）。
    """
    if not prompt_ids:
        return {}
    try:
        from app.geo_monitoring.services.source_analysis import (
            get_source_facts_by_prompt,
        )

        return get_source_facts_by_prompt(
            db,
            project_id,
            prompt_ids=prompt_ids,
            start_at=period_start,
            end_at=period_end,
        )
    except Exception:  # noqa: BLE001
        return None


def build_source_optimization_section(
    db: Session,
    project_id: int,
    period_start,
    period_end,
    timezone: str = "Asia/Shanghai",
) -> dict[str, Any]:
    """第 2 章 context：优化投影（只读监测域投影表，按报告周期过滤）。

    ``effective_at``（分析/文章完成时间）落在报告周期内的投影才进入本节，
    历史分析与周期外的新投影不会进入当前报告。
    """
    from app.core.timezone import from_store

    # 边界统一归一化为 UTC aware（兼容 naive 测试输入与 store 时间）
    period_start = from_store(period_start)
    period_end = from_store(period_end)
    projections = list_generation_report_projections(db, project_id)
    projections = [
        p
        for p in projections
        if p.effective_at is not None
        and period_start <= from_store(p.effective_at) < period_end
    ]
    analysis_projections = [
        p
        for p in projections
        if p.source_type == PROJECTION_SOURCE_OPTIMIZATION_ANALYSIS
        and p.source_status == "succeeded"
    ]
    article_projections = [
        p
        for p in projections
        if p.source_type == PROJECTION_SOURCE_ARTICLE
    ]

    prompt_ids = sorted(
        {
            int(row["prompt_id"])
            for projection in analysis_projections
            for row in _issue_rows_from_projection(projection.snapshot_json or {})
            if row["prompt_id"] is not None
        }
    )
    prompt_source_facts = (
        _prompt_source_facts(db, project_id, period_start, period_end, prompt_ids)
        if prompt_ids
        else {}
    )
    priority_rows: list[dict[str, Any]] = []
    issue_by_issue_id: dict[int, dict[str, Any]] = {}
    for projection in analysis_projections:
        snapshot = projection.snapshot_json or {}
        for row in _issue_rows_from_projection(snapshot):
            prompt_id = row["prompt_id"]
            if prompt_source_facts is None:
                # 信源不可用：来源/引用数保持 null（不编造零事实）
                row["citation_count"] = None
                row["source"] = None
            elif prompt_id is not None:
                facts = prompt_source_facts.get(int(prompt_id))
                if facts is None:
                    # 批量查询成功但该 Prompt 无引用：已知零，不显示为未知
                    row["citation_count"] = 0
                    row["source"] = "—"
                else:
                    row["citation_count"] = facts["citation_count"]
                    row["source"] = (
                        f"{facts['source_type_label']}（域名 {facts['site_count']} 个）"
                        if facts["source_type_label"] != "—"
                        else "—"
                    )
            priority_rows.append(row)
            issue_id = row["issue_id"]
            if issue_id is not None:
                issue_by_issue_id.setdefault(int(issue_id), row)

    if not analysis_projections and not article_projections:
        return {
            "status": section_status(
                SECTION_STATUS_NOT_CONFIGURED,
                "no_optimization_projection",
                "未生成优化分析：本报告周期暂无已完成的生成域优化投影",
            ).to_dict(),
            "priority_rows": [],
            "strategy_cards": [],
            "note": "未生成优化分析",
        }

    article_snapshots = [
        (p.snapshot_json or {}) for p in article_projections
    ]
    strategy_cards = _article_cards_from_projections(
        article_snapshots, issue_by_issue_id, timezone=timezone
    )
    priority_rows.sort(
        key=lambda r: _PRIORITY_ORDER.get(str(r["priority"]), 9)
    )
    missing_reason = sum(1 for r in priority_rows if not r["reason"])
    if prompt_source_facts is None:
        status = SECTION_STATUS_PARTIAL
        reason_code = "source_analysis_unavailable"
        reason_text = "信源统计当前不可用，引用数无法计算（不显示为零）"
    elif missing_reason == 0:
        status = SECTION_STATUS_COMPLETE
        reason_code = "complete"
        reason_text = "优化分析数据完整"
    else:
        status = SECTION_STATUS_PARTIAL
        reason_code = "partial_reason"
        reason_text = f"{missing_reason} 条优化问题缺少理由"
    return {
        "status": section_status(status, reason_code, reason_text).to_dict(),
        "priority_rows": priority_rows,
        "strategy_cards": strategy_cards,
        "note": (
            "优化理由为基于监测证据的优化分析，标注分析批次；"
            "「预期指标」仅显示人工运营目标"
        ),
    }
