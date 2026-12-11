"""信源文章骨架分析编排：run 创建、人工触发与批次投递。"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any, Literal
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.core.exceptions import BusinessException
from app.core.timezone import now_store, to_store
from app.geo_generate.models import SkeletonAnalysisRun
from app.geo_generate.repositories import skeleton as skeleton_repo
from app.geo_generate.services.error_summary import build_error_summary
from app.geo_generate.services.skeleton.citations import EXCLUDED_SOURCE_DOMAINS
from app.geo_generate.services.skeleton.classification import (
    CLASSIFICATION_PROMPT_VERSION,
)
from app.geo_monitoring.analysis.sources import normalize_domain
from app.geo_monitoring.models import MonitorProject

logger = logging.getLogger(__name__)


def _settings_int(settings: Any, name: str, default: int) -> int:
    value = getattr(settings, name, default)
    if value is None:
        return default
    return int(value)


def _settings_str(settings: Any, name: str, default: str = "") -> str:
    value = getattr(settings, name, default)
    if value is None:
        return default
    return str(value)


# Stage A 信源域名白名单默认值：固定业务信源平台（全取，不做 Top N 截断）
DEFAULT_SOURCE_DOMAIN_WHITELIST = (
    "tw.trip.com,m.toutiao.com,m.dianping.com,iesdouyin.com,m.ctrip.com,zhuanlan.zhihu.com"
)

_BUSINESS_ZONE = ZoneInfo("Asia/Shanghai")

# 特殊排除：定时周批次固定跳过该项目（人工触发不受限）。临时业务约定；
# 项目恢复正常分析时清空本集合即可。
_EXCLUDED_SCHEDULED_PROJECT_IDS: frozenset[int] = frozenset({196})


def _settings_csv_list(settings: Any, name: str, default: str) -> list[str]:
    """读取逗号分隔配置为去空白、去重、保序的列表；兼容已解析的列表值。"""
    raw = getattr(settings, name, default)
    if raw is None:
        raw = default
    items = raw.split(",") if isinstance(raw, str) else list(raw)
    return list(dict.fromkeys(str(item).strip() for item in items if str(item).strip()))


def _resolve_settings(settings: Any | None) -> Any:
    if settings is not None:
        return settings
    from app.core.config import get_settings

    return get_settings()


def _freeze_article_types() -> list[dict[str, Any]]:
    """冻结当前分类定义（一级/二级 code、名称、定义）供整体分析输入使用。"""
    from app.geo_generate.article_types import SKELETON_ARTICLE_TYPES

    return [
        {
            "code": item.code,
            "name": item.name,
            "description": item.description,
            "children": [
                {
                    "code": child.code,
                    "name": child.name,
                    "description": child.description,
                }
                for child in item.children
            ],
        }
        for item in SKELETON_ARTICLE_TYPES
    ]


def _week_start_for_trigger(
    moment: datetime, trigger_type: Literal["manual", "scheduled"]
) -> date:
    """冻结周配置起点：周日自动触发取次日，其余触发取当周周一。"""
    local_date = to_store(moment).astimezone(_BUSINESS_ZONE).date()
    if trigger_type == "scheduled" and local_date.weekday() == 6:
        return local_date + timedelta(days=1)
    return local_date - timedelta(days=local_date.weekday())


def create_skeleton_run(
    db: Session,
    *,
    project_id: int,
    now: datetime | None = None,
    settings: Any | None = None,
    trigger_type: Literal["manual", "scheduled"] = "manual",
    schedule_execution_log_id: int | None = None,
) -> SkeletonAnalysisRun:
    """创建 pending run 并快照参数；flush 不 commit。"""
    project = db.get(MonitorProject, project_id)
    if project is None or project.is_deleted:
        raise BusinessException(message="项目不存在", code=40400)

    cfg = _resolve_settings(settings)
    moment = now or now_store()
    source_domain_whitelist = _settings_csv_list(
        cfg,
        "GEO_GENERATE_SKELETON_SOURCE_DOMAIN_WHITELIST",
        DEFAULT_SOURCE_DOMAIN_WHITELIST,
    )
    # 业务排除域名不冻结进 run 快照（Stage A 还有一道最终过滤，兼容存量快照）
    source_domain_whitelist = [
        item
        for item in source_domain_whitelist
        if normalize_domain(item) not in EXCLUDED_SOURCE_DOMAINS
    ]
    # run 数据窗口：取触发时刻往前 N 天的引用
    window_days = _settings_int(
        cfg, "GEO_GENERATE_SKELETON_SCHEDULE_INTERVAL_DAYS", 7
    )
    window_end = moment
    window_start = moment - timedelta(days=window_days)

    classify_model = _settings_str(cfg, "GEO_GENERATE_LLM_MODEL", "").strip()

    params = {
        "classify_model": classify_model,
        "classify_batch_size": _settings_int(
            cfg, "GEO_GENERATE_SKELETON_CLASSIFY_BATCH_SIZE", 200
        ),
        # 每个 combo 最多入选并尝试抓取的 URL 数（快照冻结，combo Worker 只读）
        "select_k": _settings_int(cfg, "GEO_GENERATE_SKELETON_SELECT_K", 30),
        "fetch_timeout_seconds": _settings_int(
            cfg, "GEO_GENERATE_SKELETON_FETCH_TIMEOUT_SECONDS", 20
        ),
        "fetch_max_bytes": _settings_int(
            cfg, "GEO_GENERATE_SKELETON_FETCH_MAX_BYTES", 2_000_000
        ),
        "fetch_max_chars": _settings_int(
            cfg, "GEO_GENERATE_SKELETON_FETCH_MAX_CHARS", 20_000
        ),
        "classification_prompt_version": CLASSIFICATION_PROMPT_VERSION,
        "window_days": window_days,
        # Stage A 信源域名白名单（快照冻结，preparation 只读）
        "source_domain_whitelist": source_domain_whitelist,
        # run 级整体分析（骨架运行整体分析理由）：新版 run 标记与创建时快照，
        # 历史 run 无此标记走兼容路径
        "run_analysis_version": 1,
        "project_name": project.project_name,
        "article_types": _freeze_article_types(),
        "run_analysis_max_prompt_chars": _settings_int(
            cfg, "GEO_GENERATE_SKELETON_RUN_ANALYSIS_MAX_PROMPT_CHARS", 500_000
        ),
        # 触发来源与周配置起点在创建时冻结，推送重试不再依赖完成或补推时刻
        "trigger_type": trigger_type,
        "week_start": _week_start_for_trigger(moment, trigger_type).isoformat(),
    }

    return skeleton_repo.create_run(
        db,
        project_id=project_id,
        tenant_id=project.tenant_id,
        window_start=window_start,
        window_end=window_end,
        # top_n 列保留（无迁移），语义改为「本次候选信源数」= 白名单长度
        top_n=len(source_domain_whitelist),
        params=params,
        schedule_execution_log_id=schedule_execution_log_id,
    )


@dataclass
class SkeletonBatchEnqueueResult:
    """批次投递计数：入队 / 在途跳过 / 失败。"""

    enqueued: int = 0
    skipped_in_progress: int = 0
    failed: int = 0


def trigger_manual_skeleton_run(
    db: Session,
    *,
    project_id: int,
    dispatch: Callable[[Sequence[int]], None] | None = None,
    settings: Any | None = None,
    now: datetime | None = None,
    session_factory: Callable[[], Session] | None = None,
) -> SkeletonAnalysisRun:
    """人工触发：建 pending run 后同步 Stage A，分类 task 异步分发。

    同项目存在 pending/running 时拒绝新建（40948）。
    broker 预检失败抛 50343 且不建 run；清单提交后的 send 失败不回滚。
    """
    from app.geo_generate.services.generation_dispatch import (
        ensure_generation_broker_available,
    )
    from app.geo_generate.services.skeleton.preparation import prepare_skeleton_run
    from app.geo_monitoring.services.tenant_access import ensure_project_tenant_access

    ensure_project_tenant_access(db, project_id)
    ensure_generation_broker_available()

    in_progress = skeleton_repo.get_in_progress_run(db, project_id=project_id)
    if in_progress is not None:
        logger.warning(
            "[骨架分析] 人工触发冲突 project_id=%s 进行中 id=%s status=%s",
            project_id,
            in_progress.id,
            in_progress.status,
        )
        raise BusinessException(
            message="骨架分析任务执行中",
            code=40948,
            status_code=409,
            data={"id": int(in_progress.id), "status": str(in_progress.status)},
        )

    logger.info(
        "[骨架分析] 人工触发受理 project_id=%s 将创建 pending run",
        project_id,
    )
    run = create_skeleton_run(
        db, project_id=project_id, now=now, settings=settings
    )
    db.commit()
    run_id = int(run.id)

    factory = session_factory or sessionmaker(
        bind=db.get_bind(),
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
        future=True,
    )
    result = prepare_skeleton_run(
        factory,
        run_id,
        dispatch=dispatch,
        settings=settings,
        trigger_type="manual",
    )
    db.expire_all()
    persisted = db.get(SkeletonAnalysisRun, run_id)
    if persisted is None:
        raise RuntimeError(f"skeleton run disappeared after prepare: {run_id}")
    persisted.initialization_elapsed_ms = result.elapsed_ms
    return persisted


def enqueue_skeleton_batch(
    db: Session,
    *,
    dispatch: Callable[[int], None],
    now: datetime | None = None,
    settings: Any | None = None,
    schedule_execution_log_id: int | None = None,
) -> SkeletonBatchEnqueueResult:
    """扫 active 项目逐个建 pending run 并 dispatch。

    去重只按在途状态：同项目已有 pending/running 时跳过，避免重复投递产生
    并行 run。已结束的 run（含 succeeded）不阻塞下一批次，使调度触发时刻
    调整后无需等待固定间隔。单项目失败相互隔离。特殊排除项目
    （``_EXCLUDED_SCHEDULED_PROJECT_IDS``）不参与本文批次。
    """
    cfg = _resolve_settings(settings)
    moment = now or now_store()
    result = SkeletonBatchEnqueueResult()

    projects = list(
        db.execute(
            select(MonitorProject).where(
                MonitorProject.status == "active",
                MonitorProject.is_deleted.is_(False),
                MonitorProject.id.notin_(_EXCLUDED_SCHEDULED_PROJECT_IDS),
            )
        )
        .scalars()
        .all()
    )

    for project in projects:
        project_id = int(project.id)
        try:
            if (
                skeleton_repo.get_in_progress_run(db, project_id=project_id)
                is not None
            ):
                result.skipped_in_progress += 1
                continue
            run = create_skeleton_run(
                db,
                project_id=project_id,
                now=moment,
                settings=cfg,
                trigger_type="scheduled",
                schedule_execution_log_id=schedule_execution_log_id,
            )
            db.commit()
            run_id = int(run.id)
        except Exception as exc:
            db.rollback()
            result.failed += 1
            logger.error(
                "[骨架分析] 批次创建 run 失败 project_id=%s stage=pipeline "
                "exc_type=%s",
                project_id,
                type(exc).__name__,
            )
            continue

        # 投递独立于建行事务：pending 已提交，rollback 无法撤销；
        # 投递失败时条件置 failed，避免孤儿 pending 屏蔽后续批次。
        try:
            dispatch(run_id)
        except Exception as exc:
            result.failed += 1
            logger.error(
                "[骨架分析] 批次投递失败 project_id=%s run_id=%s "
                "stage=dispatch exc_type=%s",
                project_id,
                run_id,
                type(exc).__name__,
            )
            try:
                skeleton_repo.fail_pending_run(
                    db,
                    run_id=run_id,
                    error_summary=build_error_summary(
                        message="dispatch_failed",
                        stage="dispatch",
                        exc=exc,
                    ),
                    completed_at=now_store(),
                )
                db.commit()
            except Exception as mark_exc:
                db.rollback()
                logger.error(
                    "[骨架分析] 批次标记投递失败状态出错 run_id=%s "
                    "stage=dispatch exc_type=%s",
                    run_id,
                    type(mark_exc).__name__,
                )
            continue
        result.enqueued += 1

    return result


__all__ = [
    "SkeletonBatchEnqueueResult",
    "create_skeleton_run",
    "enqueue_skeleton_batch",
    "trigger_manual_skeleton_run",
]
