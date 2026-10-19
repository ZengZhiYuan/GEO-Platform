"""骨架周配置推送中台：payload 组装、推送编排与落库。

SPEC「2026-10-17-骨架周配置推送中台」：

- ``build_week_config_payload``：纯只读组装（§4 字段映射），零可推数据返回 None。
- ``push_week_config_for_run``：幂等检查 → 组装 → 客户端推送 → 落推送记录；
  全异常自吞，绝不影响 run 终态（失败隔离，§5）。

数据源为 ``geo_skeleton_article_guide``（status='succeeded' 且 guide_json
schema_version=4），经 ``skeleton_task_id`` join task 取 ``normalized_domain``。
"""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.logging import redact_sensitive_text
from app.core.timezone import to_store
from app.geo_generate.article_types import (
    SKELETON_ARTICLE_TYPES,
    get_skeleton_article_type,
    get_skeleton_leaf_type,
)
from app.geo_generate.models import (
    SkeletonAnalysisRun,
    SkeletonArticleGuide,
    SkeletonTask,
    SkeletonWeekConfigPush,
)
from app.geo_generate.services.skeleton.copywriting_client import (
    CopywritingPushError,
    build_copywriting_client_from_settings,
)

logger = logging.getLogger(__name__)

_MAX_MESSAGE_CHARS = 160

# 业务周口径与优化分析一致：按上海自然周、周一为一周之始（analysis.py _week_start_store 同款）
_BUSINESS_ZONE = ZoneInfo("Asia/Shanghai")

# 一级粒度组（subtype 为空的一级自身）在 structure 排序中置于其 children 之前
_PRIMARY_STRUCTURE_ORDER = -1


def _word_count_level() -> int:
    return 5


def _week_start_date(now: datetime) -> date:
    """触发当周周一（上海自然周口径，与优化分析 _week_start_store 对齐）。"""
    local = to_store(now).astimezone(_BUSINESS_ZONE)
    return (local - timedelta(days=local.weekday())).date()


def _whitelist_domains() -> list[str]:
    raw = get_settings().GEO_GENERATE_SKELETON_SOURCE_DOMAIN_WHITELIST
    return [item.strip() for item in raw.split(",") if item.strip()]


def _genre_order(type_code: str) -> int:
    for index, item in enumerate(SKELETON_ARTICLE_TYPES):
        if item.code == type_code:
            return index
    return len(SKELETON_ARTICLE_TYPES)


def _structure_order(type_code: str, subtype_code: str) -> int:
    if not subtype_code:
        # 一级粒度组：一级自身充当 structure，排在 children 之前
        return _PRIMARY_STRUCTURE_ORDER
    parent = get_skeleton_article_type(type_code)
    if parent is None:
        return 0
    for index, child in enumerate(parent.children):
        if child.code == subtype_code:
            return index
    return len(parent.children)


def _structure_name_and_description(
    type_code: str, subtype_code: str
) -> tuple[str, str]:
    """无二级的一级（游玩体验评价 / 景区与服务问答）用一级自身充当 structure。"""
    leaf = get_skeleton_leaf_type(subtype_code or type_code)
    if leaf is None:
        leaf = get_skeleton_article_type(type_code)
    if leaf is None:
        return type_code, ""
    return leaf.name, leaf.description


def build_week_config_payload(
    db: Session, *, run_id: int, now: datetime
) -> dict | None:
    """组装中台周配置 payload；run 不存在 / 非终态 / 零可推数据返回 None。

    新版 run（run_analysis_version=1）必须已生成 run 级整体分析理由：
    未就绪返回 None（推送入口不登录不 PUT），就绪后以 Markdown 原文映射到
    请求体顶层 ``analysisReason``（2026-10-19 真实联调确认，SPEC §10）。
    历史 run 沿用旧 payload 形态，不添加该字段。
    """
    run = db.get(SkeletonAnalysisRun, run_id)
    if run is None or run.status not in ("succeeded", "partial_success"):
        return None
    params = dict(run.params or {})
    is_new_version = int(params.get("run_analysis_version") or 0) == 1
    analysis_reason: str | None = None
    if is_new_version:
        analysis_reason = (run.analysis_reason or "").strip()
        if not analysis_reason:
            logger.info(
                "week push payload waiting for run analysis reason run_id=%s",
                run_id,
            )
            return None

    rows = db.execute(
        select(SkeletonArticleGuide, SkeletonTask.normalized_domain)
        .join(SkeletonTask, SkeletonArticleGuide.skeleton_task_id == SkeletonTask.id)
        .where(
            SkeletonArticleGuide.run_id == run_id,
            SkeletonArticleGuide.status == "succeeded",
        )
    ).all()

    # (domain, 一级) → [structure, ...]；structure = 一次 v4 guide
    grouped: dict[tuple[str, str], list[tuple[int, dict]]] = {}
    for guide, domain in rows:
        guide_json = guide.guide_json
        if not isinstance(guide_json, dict):
            continue
        if guide_json.get("schema_version") != 4:
            continue  # 历史 v3 / 异常结构不推
        type_code = guide.article_type_code
        subtype_code = guide.article_subtype_code or ""
        name, description = _structure_name_and_description(type_code, subtype_code)
        buzzwords = guide_json.get("buzzwords") or []
        structure = {
            "name": name,
            "description": description,
            "writingOutline": guide_json.get("sections") or "",
            "buzzwords": "、".join(buzzwords),
            "wordCountLevel": _word_count_level(),
        }
        grouped.setdefault((domain, type_code), []).append(
            (_structure_order(type_code, subtype_code), structure)
        )
    if not grouped:
        return None

    whitelist = _whitelist_domains()
    whitelist_order = {domain: index for index, domain in enumerate(whitelist)}

    # domain → 一级 → structures；按白名单序 / 一级声明序 / 叶子声明序稳定排列
    by_domain: dict[str, list[tuple[int, str, list[dict]]]] = {}
    for (domain, type_code), structures in grouped.items():
        ordered = [item[1] for item in sorted(structures, key=lambda x: x[0])]
        by_domain.setdefault(domain, []).append(
            (_genre_order(type_code), type_code, ordered)
        )

    def _domain_sort_key(name: str) -> tuple[int, str]:
        return (whitelist_order.get(name, len(whitelist)), name)

    platforms: list[dict] = []
    for domain in sorted(by_domain, key=_domain_sort_key):
        genres: list[dict] = []
        for _, type_code, structures in sorted(by_domain[domain], key=lambda x: x[0]):
            genre_def = get_skeleton_article_type(type_code)
            name = genre_def.name if genre_def else type_code
            description = genre_def.description if genre_def else ""
            genres.append(
                {"name": name, "description": description, "structures": structures}
            )
        platforms.append({"domain": domain, "genres": genres})

    week_start = _week_start_date(now).isoformat()
    # 中台契约（2026-10-19 联调实测）：请求体只接受 weekStart / writingSnapshot /
    # analysisReason 三个字段，其余字段（含 generationConfigs）直接 400 拒绝
    payload: dict = {
        "weekStart": week_start,
        "writingSnapshot": {"platforms": platforms},
    }
    if analysis_reason is not None:
        # run 级唯一理由：Markdown 原文透传，顶层字段，不写入 structures
        payload["analysisReason"] = analysis_reason
    return payload


def has_successful_push(db: Session, *, run_id: int) -> bool:
    """同 run 幂等检查：已有 succeeded 推送记录则跳过（SPEC D11）。"""
    return (
        db.execute(
            select(SkeletonWeekConfigPush.id)
            .where(
                SkeletonWeekConfigPush.run_id == run_id,
                SkeletonWeekConfigPush.status == "succeeded",
            )
            .limit(1)
        ).first()
        is not None
    )


def maybe_push_after_finalize(
    db: Session, *, run_id: int, terminal: str | None, now: datetime
) -> None:
    """try_finalize_run 转终态且事务提交后的推送钩子（各执行入口统一调用）。

    ``failed`` 与未转终态（None）不推；调用方必须在 ``db.commit()`` 之后调用，
    保证外部 HTTP 不进入数据库事务。

    新版 run（params.run_analysis_version=1）不在此立即推送：周快照需携带
    run 级 analysisReason，推送改由 run_analysis task 在理由保存后触发；
    历史 run 沿用原路径立即推送。
    """
    if terminal not in ("succeeded", "partial_success"):
        return
    run = db.get(SkeletonAnalysisRun, run_id)
    if run is not None and int((run.params or {}).get("run_analysis_version") or 0) == 1:
        logger.info(
            "week push deferred to run_analysis task run_id=%s", run_id
        )
        return
    push_week_config_for_run(db, run_id=run_id, now=now)


def _truncate(value: str) -> str:
    return redact_sensitive_text(value)[:_MAX_MESSAGE_CHARS]


def push_week_config_for_run(
    db: Session,
    *,
    run_id: int,
    now: datetime,
    client=None,
) -> None:
    """run 转终态（succeeded / partial_success）后的推送入口；全异常自吞。

    幂等：同 run 已有 succeeded 记录则跳过；failed 记录不阻断（后续路径可重试）。
    未配凭据 / 零可推数据 → info 日志返回，不落记录；登录 / PUT 失败落 failed 记录。
    """
    resolved = client if client is not None else build_copywriting_client_from_settings()
    if resolved is None:
        logger.info("week push skipped: copywriting config incomplete run_id=%s", run_id)
        return
    if has_successful_push(db, run_id=run_id):
        logger.info("week push skipped: already succeeded run_id=%s", run_id)
        return
    payload = build_week_config_payload(db, run_id=run_id, now=now)
    if payload is None:
        logger.info("week push skipped: no usable payload run_id=%s", run_id)
        return

    run = db.get(SkeletonAnalysisRun, run_id)
    settings = get_settings()
    record = SkeletonWeekConfigPush(
        run_id=run_id,
        tenant_id=run.tenant_id if run is not None else None,
        week_start=_week_start_date(now),
        project_id=settings.GEO_GENERATE_COPYWRITING_PROJECT_ID,
        status="failed",
        request_payload=payload,
    )
    try:
        http_status, body = resolved.put_week_config(
            project_id=record.project_id, payload=payload
        )
        record.status = "succeeded"
        record.http_status = http_status
        record.business_code = (
            body.get("code") if isinstance(body.get("code"), int) else None
        )
        record.response_summary = _truncate(
            str(body.get("msg") or body.get("message") or "")
        )
        logger.info(
            "week push succeeded run_id=%s http=%s business_code=%s",
            run_id,
            http_status,
            record.business_code,
        )
    except CopywritingPushError as exc:
        record.status = "failed"
        record.http_status = exc.http_status
        record.business_code = exc.business_code
        # 失败同样落上游 msg（对账事实源）；error_message 保留异常链路摘要
        record.response_summary = exc.upstream_message
        record.error_message = _truncate(str(exc))
        logger.warning(
            "week push failed run_id=%s http=%s business_code=%s upstream=%s",
            run_id,
            exc.http_status,
            exc.business_code,
            exc.upstream_message,
        )
    except Exception as exc:  # noqa: BLE001 — 旁路功能绝不向上抛
        record.status = "failed"
        record.error_message = _truncate(f"unexpected: {exc}")
        logger.warning(
            "week push unexpected_error run_id=%s error=%s", run_id, type(exc).__name__
        )
    finally:
        # 独立短事务：无论成功失败都落一行；落库失败只吞掉（记录缺失优于拖垮调用方）
        try:
            db.add(record)
            db.commit()
        except Exception as exc:  # noqa: BLE001
            db.rollback()
            logger.warning(
                "week push record write failed run_id=%s error=%s",
                run_id,
                type(exc).__name__,
            )
