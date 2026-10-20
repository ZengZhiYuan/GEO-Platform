"""骨架周配置推送中台：payload 组装、推送编排与落库。

SPEC「2026-10-17-骨架周配置推送中台」：

- ``build_week_config_payload``：纯只读组装（§4 字段映射），零可推数据返回 None。
- ``push_week_config_for_run``：幂等检查 → 组装 → 客户端推送 → 落推送记录；
  全异常自吞，绝不影响 run 终态（失败隔离，§5）。

数据源为 ``geo_skeleton_article_guide``（status='succeeded' 且 guide_json
schema_version=4/5/6），经 ``skeleton_task_id`` join task 取 ``normalized_domain``。
v5 起结构新增 ``maxDestinationCount``，v6 起新增 ``perspective`` / ``emotion`` /
``emoji``；历史 v4/v5 无对应字段时，payload 中省略。
"""

from __future__ import annotations

import logging
import traceback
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
    missing_copywriting_config_keys,
)

logger = logging.getLogger(__name__)

# 业务周口径与优化分析一致：按上海自然周、周一为一周之始（analysis.py _week_start_store 同款）
_BUSINESS_ZONE = ZoneInfo("Asia/Shanghai")

# 一级粒度组（subtype 为空的一级自身）在 structure 排序中置于其 children 之前
_PRIMARY_STRUCTURE_ORDER = -1

# v6 表达特征枚举：只透传合法取值，异常结构不把未知值推给中台
_STYLE_FIELD_VALUES: dict[str, frozenset[str]] = {
    "perspective": frozenset({"first", "second", "third"}),
    "emotion": frozenset({"low", "medium", "high"}),
    "emoji": frozenset({"none", "medium", "many"}),
}


def _word_count_level() -> int:
    return 5


def _current_week_monday(anchor: datetime) -> date:
    """历史 run 兼容：取锚点所在上海自然周的周一。"""
    local = to_store(anchor).astimezone(_BUSINESS_ZONE)
    return (local - timedelta(days=local.weekday())).date()


def _run_week_start_date(run: SkeletonAnalysisRun, now: datetime) -> date:
    """优先使用 run 创建时冻结的 weekStart；历史 run 回退所在周周一。"""
    raw = dict(run.params or {}).get("week_start")
    if isinstance(raw, date):
        return raw
    if isinstance(raw, str):
        try:
            return date.fromisoformat(raw)
        except ValueError:
            logger.warning(
                "week push invalid frozen week_start run_id=%s value=%r",
                run.id,
                raw,
            )
    return _current_week_monday(run.created_at or now)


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

    # (domain, 一级) → [structure, ...]；structure = 一次 v4/v5/v6 guide
    grouped: dict[tuple[str, str], list[tuple[int, dict]]] = {}
    for guide, domain in rows:
        guide_json = guide.guide_json
        if not isinstance(guide_json, dict):
            continue
        if guide_json.get("schema_version") not in (4, 5, 6):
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
        # v5 才产出该字段；历史 v4 缺省时不传，避免把未知范围写成 0（单一目的地）
        max_destination_count = guide_json.get("maxDestinationCount")
        if isinstance(max_destination_count, int) and not isinstance(
            max_destination_count, bool
        ):
            structure["maxDestinationCount"] = max_destination_count
        # v6 表达特征：只传合法枚举值；历史 v4/v5 缺省时省略对应键
        for field, allowed in _STYLE_FIELD_VALUES.items():
            value = guide_json.get(field)
            if isinstance(value, str) and value in allowed:
                structure[field] = value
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

    week_start = _run_week_start_date(run, now).isoformat()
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


def _successful_push_record(
    db: Session, *, run_id: int
) -> SkeletonWeekConfigPush | None:
    return db.execute(
        select(SkeletonWeekConfigPush)
        .where(
            SkeletonWeekConfigPush.run_id == run_id,
            SkeletonWeekConfigPush.status == "succeeded",
        )
        .order_by(SkeletonWeekConfigPush.id.desc())
        .limit(1)
    ).scalar_one_or_none()


def has_successful_push(db: Session, *, run_id: int) -> bool:
    """同 run 幂等检查：已有 succeeded 推送记录则跳过（SPEC D11）。"""
    return _successful_push_record(db, run_id=run_id) is not None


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


def _redacted(value: str) -> str:
    return redact_sensitive_text(value)


def _payload_skip_detail(run: SkeletonAnalysisRun) -> str:
    """无可推 payload 时记录判定依据，避免只看到一句“跳过”。"""
    params = dict(run.params or {})
    version = int(params.get("run_analysis_version") or 0)
    reason_state = "present" if (run.analysis_reason or "").strip() else "empty"
    return (
        f"status={run.status} run_analysis_version={version}"
        f" analysis_reason={reason_state}"
    )


def _record_skip(
    db: Session,
    *,
    run: SkeletonAnalysisRun,
    now: datetime,
    payload: dict | None,
    reason: str,
    detail: str | None = None,
) -> None:
    """跳过分支落一行 failed 记录（零迁移方案）：error_message 存原因与细节。

    同一 run 最近一条 failed 记录的 error_message 完全相同时不再重复落行，
    避免 reconciliation 等路径反复触发把表刷满；跳过原因变化仍会落新行。
    """
    run_id = int(run.id)
    message = f"skipped: {reason}"
    if detail:
        message = f"{message}; {detail}"
    message = _redacted(message)
    latest_error = db.execute(
        select(SkeletonWeekConfigPush.error_message)
        .where(
            SkeletonWeekConfigPush.run_id == run_id,
            SkeletonWeekConfigPush.status == "failed",
        )
        .order_by(SkeletonWeekConfigPush.id.desc())
        .limit(1)
    ).scalar_one_or_none()
    if latest_error == message:
        logger.info(
            "week push skipped run_id=%s reason=%s detail=%s (record deduplicated)",
            run_id,
            reason,
            detail or "-",
        )
        return

    record = SkeletonWeekConfigPush(
        run_id=run_id,
        tenant_id=run.tenant_id,
        week_start=_run_week_start_date(run, now),
        # 中台 projectId 与真实请求同口径：取 run 的本平台监测项目 ID
        project_id=int(run.project_id),
        status="failed",
        request_payload=payload or {},
        error_message=message,
    )
    try:
        db.add(record)
        db.commit()
    except Exception as exc:  # noqa: BLE001 — 记录缺失不拖垮调用方
        db.rollback()
        logger.warning(
            "week push skip record write failed run_id=%s error=%s",
            run_id,
            type(exc).__name__,
        )
    logger.warning(
        "week push skipped run_id=%s reason=%s detail=%s",
        run_id,
        reason,
        detail or "-",
    )


def push_week_config_for_run(
    db: Session,
    *,
    run_id: int,
    now: datetime,
    client=None,
) -> None:
    """run 转终态（succeeded / partial_success）后的推送入口；全异常自吞。

    幂等：同 run 已有 succeeded 记录则跳过；failed 记录不阻断（后续路径可重试）。
    所有跳过分支（凭据未配齐 / 无可推数据 / 已有成功记录）都写日志；前两者
    另落一行 failed 记录并在 error_message 写明原因与缺失配置键名，保证线上
    可追溯。登录 / PUT 失败落 failed 记录，并保留完整响应原文。

    PUT 路径参数 ``projectId`` 取 run 的本平台监测项目 ID（
    ``SkeletonAnalysisRun.project_id``）——中台按本平台项目编号建对应 GEO
    项目（2026-10-19 修订，原为配置项 ``GEO_GENERATE_COPYWRITING_PROJECT_ID``）。
    run 不存在时无 projectId 可取，记日志后直接返回，不落记录。
    """
    run = db.get(SkeletonAnalysisRun, run_id)
    if run is None:
        logger.warning("week push skipped: run missing run_id=%s", run_id)
        return

    existing = _successful_push_record(db, run_id=run_id)
    if existing is not None:
        logger.info(
            "week push skipped: already succeeded run_id=%s record_id=%s"
            " http=%s business_code=%s upstream=%s",
            run_id,
            existing.id,
            existing.http_status,
            existing.business_code,
            existing.response_summary or "-",
        )
        return

    # payload 先组装：跳过时也要把“当时本会推送什么”随记录落库
    payload = build_week_config_payload(db, run_id=run_id, now=now)

    resolved = client if client is not None else build_copywriting_client_from_settings()
    if resolved is None:
        missing = missing_copywriting_config_keys()
        _record_skip(
            db,
            run=run,
            now=now,
            payload=payload,
            reason="copywriting_config_incomplete",
            detail=f"missing_keys={','.join(missing)}" if missing else None,
        )
        return
    if payload is None:
        _record_skip(
            db,
            run=run,
            now=now,
            payload=None,
            reason="no_usable_payload",
            detail=_payload_skip_detail(run),
        )
        return

    record = SkeletonWeekConfigPush(
        run_id=run_id,
        tenant_id=run.tenant_id,
        week_start=_run_week_start_date(run, now),
        # 与 PUT 路径参数同口径：本平台监测项目 ID
        project_id=int(run.project_id),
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
        record.response_summary = _redacted(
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
        # 失败同样落上游 msg 与完整响应原文（对账事实源），均不截断
        record.response_summary = (
            _redacted(exc.upstream_message) if exc.upstream_message else None
        )
        error_text = _redacted(str(exc))
        if exc.response_body:
            error_text = f"{error_text}\nupstream_response={exc.response_body}"
        record.error_message = error_text
        logger.warning(
            "week push failed run_id=%s http=%s business_code=%s upstream=%s"
            " response_body=%s",
            run_id,
            exc.http_status,
            exc.business_code,
            exc.upstream_message or "-",
            exc.response_body or "-",
        )
    except Exception as exc:  # noqa: BLE001 — 旁路功能绝不向上抛
        record.status = "failed"
        record.error_message = _redacted(traceback.format_exc())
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
