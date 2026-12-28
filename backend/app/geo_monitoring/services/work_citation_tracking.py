"""作品引用追踪的写入、聚合与明细查询。"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, time, timedelta
import logging
from typing import TYPE_CHECKING
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.exceptions import BusinessException
from app.core.config import get_settings
from app.core.llm_failure_log import build_llm_failure_sink
from app.core.timezone import from_store, now_store, to_store
from app.geo_monitoring.agents.llm import (
    AgentLLMClient,
    create_agent_llm_client,
)
from app.geo_monitoring.models import TrackedWork, TrackedWorkUrlAlias
from app.geo_monitoring.work_citation_schemas import (
    TrackedWorkBatchCreate,
    TrackedWorkCreateInput,
    TrackedWorkImportRow,
    TrackedWorkUrlUpdateItem,
    parse_published_at_text,
)
from app.geo_monitoring.models import (
    AIPlatform,
    MonitorProject,
    MonitorRun,
    Prompt,
    WorkCitationEvent,
    WorkCitationWorkProjectionState,
)
from app.geo_monitoring.observation_models import (
    CURRENT_FACT_SCHEMA_VERSION,
    Observation,
    ObservationBrand,
    ObservationCitation,
    RunBrandScope,
)
from app.geo_monitoring.services.citation_urls import (
    CitationUrlMatchKey,
    build_citation_url_match_key,
)
from app.geo_monitoring.services.analysis import build_agent_llm_config
from app.geo_monitoring.services.domain_source_types import (
    classify_domains_for_work_creation,
    resolve_source_types_for_domains,
)
from app.geo_monitoring.services.metadata import resolve_display_source_type
from app.geo_monitoring.services.tenant_access import (
    ensure_project_tenant_access,
    list_tenant_filter,
    stamp_tenant_fields,
    stamp_updated_by,
)
from app.geo_monitoring.services.work_citation_matching import (
    build_work_citation_matches,
    is_xhs_domain,
    load_work_citation_match_policy,
    normalize_work_citation_title,
)

if TYPE_CHECKING:
    # 仅用于类型标注（本模块 `from __future__ import annotations`，运行时不求值）；
    # 该模块的实际函数按需在调用点延迟导入，避免模块级依赖。
    from app.geo_monitoring.services.work_citation_projection_read import (
        ResolvedCitationQueryScope,
    )


_LINK_STATUS_LABELS = {
    "checking": "待检查",
    "unknown": "待检查",
    "normal": "正常",
    "invalid": "失效",
}
logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class _CitationEvent:
    work_id: int
    observation_id: int
    run_id: int
    prompt_id: int
    platform_code: str
    collected_at: datetime


@dataclass(frozen=True, slots=True)
class WorkCitationListResult:
    """作品列表页结果；``query_scope`` 为共享范围内部对象（``to_payload()`` 序列化）。

    API 与导出共同消费该对象，避免元组扩展漏接共享范围。
    """

    items: list[dict]
    total: int
    query_scope: ResolvedCitationQueryScope


def _get_project(db: Session, project_id: int) -> MonitorProject:
    ensure_project_tenant_access(db, project_id)
    project = db.execute(
        select(MonitorProject).where(
            MonitorProject.id == project_id,
            MonitorProject.is_deleted.is_(False),
        )
    ).scalar_one()
    return project


def ensure_project_access(db: Session, project_id: int) -> None:
    """供无项目数据响应的入口复用轻量项目/租户校验。"""
    _get_project(db, project_id)


def _projection_read_enabled() -> bool:
    return get_settings().WORK_CITATION_PROJECTION_READ_ENABLED


def _resolve_period(
    project: MonitorProject,
    *,
    start_at: datetime | None,
    end_at: datetime | None,
) -> tuple[datetime, datetime]:
    if (start_at is None) != (end_at is None):
        raise BusinessException("start_at 与 end_at 必须同时提供", code=422)
    try:
        project_tz = ZoneInfo(project.timezone)
    except Exception as exc:  # pragma: no cover - 项目时区由项目配置入口保证
        raise BusinessException("项目时区配置无效", code=50044) from exc
    if start_at is None or end_at is None:
        today = datetime.now(project_tz).date()
        start_at = datetime.combine(today - timedelta(days=6), time.min, project_tz)
        end_at = datetime.combine(today + timedelta(days=1), time.min, project_tz)
    if start_at.tzinfo is None or end_at.tzinfo is None:
        raise BusinessException("时间范围必须包含时区", code=422)
    if start_at >= end_at:
        raise BusinessException("end_at 必须晚于 start_at", code=422)
    if end_at - start_at > timedelta(days=366):
        raise BusinessException("查询时间范围不能超过 366 天", code=422)
    return to_store(start_at), to_store(end_at)


def _work_conditions(project_id: int) -> list:
    conditions = [
        TrackedWork.project_id == project_id,
        TrackedWork.is_deleted.is_(False),
    ]
    tenant_id = list_tenant_filter()
    if tenant_id is not None:
        conditions.append(TrackedWork.tenant_id == tenant_id)
    return conditions


def _alias_conditions(project_id: int, *, work_id: int | None = None) -> list:
    conditions = [
        TrackedWorkUrlAlias.project_id == project_id,
        TrackedWorkUrlAlias.is_deleted.is_(False),
    ]
    if work_id is not None:
        conditions.append(TrackedWorkUrlAlias.work_id == work_id)
    tenant_id = list_tenant_filter()
    if tenant_id is not None:
        conditions.append(TrackedWorkUrlAlias.tenant_id == tenant_id)
    return conditions


def _register_matching_group_change(
    db: Session,
    project_id: int,
    group_keys,
) -> int:
    """同名组变化时增代并登记作品/Run 重建；未启用小红书标题规则时跳过。"""
    from app.geo_monitoring.services.work_citation_projection_state import (
        lock_project_matching_state,
        matching_control_needed,
        request_xhs_title_group_rebuild,
    )

    keys = [
        (tenant, title)
        for tenant, title in group_keys
        if title is not None
    ]
    if not keys or not matching_control_needed(db, project_id):
        return 0
    row = lock_project_matching_state(db, project_id)
    return request_xhs_title_group_rebuild(
        db,
        project_id=project_id,
        group_keys=keys,
        expected_generation=int(row.matching_generation),
    )


def _xhs_group_keys_for_works(works) -> list[tuple[int | None, str]]:
    return [
        (work.tenant_id, work.title_match_value)
        for work in works
        if work.title_match_value is not None
        and is_xhs_domain(work.normalized_domain)
    ]


def _other_xhs_group_member_exists(
    db: Session,
    *,
    project_id: int,
    tenant_id: int | None,
    title_value: str,
    exclude_work_ids: set[int],
) -> bool:
    statement = select(func.count(func.distinct(TrackedWork.id))).where(
        TrackedWork.project_id == project_id,
        TrackedWork.is_deleted.is_(False),
        TrackedWork.tenant_id.is_not_distinct_from(tenant_id),
        TrackedWork.title_match_value == title_value,
    )
    if exclude_work_ids:
        statement = statement.where(TrackedWork.id.not_in(exclude_work_ids))
    # 与标题分支相同的域名边界，不在 Python 中重复解释单行。
    from app.geo_monitoring.services.work_citation_matching import (
        build_xhs_domain_condition,
    )

    statement = statement.where(
        build_xhs_domain_condition(TrackedWork.normalized_domain)
    )
    return int(db.scalar(statement) or 0) > 0


def _get_work(
    db: Session, project_id: int, work_id: int, *, for_update: bool = False
) -> TrackedWork:
    statement = select(TrackedWork).where(
        TrackedWork.id == work_id,
        *_work_conditions(project_id),
    )
    if for_update:
        # 会改变作品匹配集合的写路径必须先按主键锁定作品行（设计 §7.2/§7.3），
        # 防止与 Work Actor 的「读取别名→写状态」窗口形成反向死锁或覆盖竞态。
        statement = statement.with_for_update()
    work = db.execute(statement).scalar_one_or_none()
    if work is None:
        raise BusinessException("追踪作品不存在", code=40400)
    return work


def _batch_row_error(
    row_no: int,
    *,
    field: str,
    reason: str,
    message: str,
    code: int = 42215,
    status_code: int = 200,
) -> BusinessException:
    """批量接口的行级错误；``message`` 不得包含 URL query/fragment 等敏感内容。"""
    return BusinessException(
        "作品批次校验失败",
        code=code,
        status_code=status_code,
        data={
            "errors": [
                {
                    "row_no": row_no,
                    "field": field,
                    "reason": reason,
                    "message": f"第 {row_no} 项：{message}",
                }
            ]
        },
    )


def _require_unique_work_ids(work_ids: list[int]) -> None:
    seen: set[int] = set()
    for row_no, work_id in enumerate(work_ids, start=1):
        if work_id in seen:
            raise _batch_row_error(
                row_no,
                field="work_id",
                reason="duplicate_work_id",
                message="work_id 在本批次内重复",
            )
        seen.add(work_id)


def _load_works_by_ids(
    db: Session,
    project_id: int,
    work_ids: list[int],
    *,
    for_update: bool = False,
) -> dict[int, TrackedWork]:
    """一次集合查询加载目标作品，按 ``work_id`` 升序（含加锁顺序）。

    缺失任意一个 ID（不存在、已软删除、跨项目或跨租户）都整批失败，调用方
    不得据此区分「不存在」与「无权限」。
    """
    statement = (
        select(TrackedWork)
        .where(TrackedWork.id.in_(work_ids), *_work_conditions(project_id))
        .order_by(TrackedWork.id.asc())
    )
    if for_update:
        statement = statement.with_for_update()
    works = list(db.execute(statement).scalars().all())
    if len(works) != len(work_ids):
        raise BusinessException("部分追踪作品不存在", code=40400)
    return {work.id: work for work in works}


def _serialize_work_status_item(work: TrackedWork) -> dict:
    """批量接口的轻量序列化：只产生四个公开字段，见 Schema 注释。"""
    return {
        "work_id": work.id,
        "title": work.title,
        "url": work.source_url,
        "link_status": work.link_status,
    }


def get_works_status_batch(
    db: Session,
    project_id: int,
    work_ids: list[int],
) -> dict:
    """按请求顺序返回作品轻量状态；任一 ID 不可见时整批失败。"""
    _get_project(db, project_id)
    _require_unique_work_ids(work_ids)
    works_by_id = _load_works_by_ids(db, project_id, work_ids)
    return {
        "items": [
            _serialize_work_status_item(works_by_id[work_id]) for work_id in work_ids
        ]
    }


@dataclass(frozen=True, slots=True)
class _PreparedWorkUrlUpdate:
    """通过预校验的单个 URL 更新项；``url`` 为去空白后的用户输入展示值。"""

    row_no: int
    work_id: int
    url: str
    key: CitationUrlMatchKey
    domain: str


def _url_key_tuple(key: CitationUrlMatchKey) -> tuple[int, str, str]:
    return key.version, key.sha256, key.normalized_url


def _prepare_work_url_updates(
    items: list[TrackedWorkUrlUpdateItem],
) -> list[_PreparedWorkUrlUpdate]:
    """批次预校验：作品 ID 唯一、URL 合法、规范化匹配键在批次内唯一。"""
    _require_unique_work_ids([item.work_id for item in items])
    seen_urls: set[tuple[int, str, str]] = set()
    prepared: list[_PreparedWorkUrlUpdate] = []
    for row_no, item in enumerate(items, start=1):
        key = build_citation_url_match_key(item.url)
        if key is None:
            raise _batch_row_error(
                row_no, field="url", reason="invalid_url", message="作品链接无效"
            )
        dedupe_key = _url_key_tuple(key)
        if dedupe_key in seen_urls:
            raise _batch_row_error(
                row_no,
                field="url",
                reason="duplicate_url_in_batch",
                message="作品链接在本批次内重复",
            )
        seen_urls.add(dedupe_key)
        hostname = urlsplit(key.normalized_url).hostname
        if hostname is None:
            raise _batch_row_error(
                row_no, field="url", reason="invalid_url", message="作品链接无效"
            )
        prepared.append(
            _PreparedWorkUrlUpdate(
                row_no=row_no,
                work_id=item.work_id,
                url=item.url,
                key=key,
                domain=hostname.lower(),
            )
        )
    return prepared


def _reset_work_link_check_state(work: TrackedWork) -> None:
    """URL 变化后重置为待检查：清空旧检查结果与派发租约，由恢复扫描兜底补派。"""
    work.link_status = "checking"
    work.last_http_status = None
    work.last_checked_at = None
    work.next_check_at = None
    work.link_check_dispatch_token = None
    work.consecutive_failures = 0
    work.check_error_code = None
    work.resolved_url = None
    work.canonical_url = None


def _load_relevant_active_aliases(
    db: Session,
    project_id: int,
    prepared: list[_PreparedWorkUrlUpdate],
) -> list[TrackedWorkUrlAlias]:
    """一次查询覆盖「目标作品的全部有效别名」与「命中批次新匹配键的有效别名」。"""
    return list(
        db.execute(
            select(TrackedWorkUrlAlias).where(
                *_alias_conditions(project_id),
                or_(
                    TrackedWorkUrlAlias.work_id.in_(
                        [item.work_id for item in prepared]
                    ),
                    TrackedWorkUrlAlias.url_match_hash.in_(
                        [item.key.sha256 for item in prepared]
                    ),
                ),
            )
        )
        .scalars()
        .all()
    )


def _raise_on_alias_conflict(
    prepared: list[_PreparedWorkUrlUpdate],
    aliases: list[TrackedWorkUrlAlias],
) -> None:
    """新 URL 命中项目内另一件有效作品的任一别名时整批拒绝。

    批次内两件作品直接交换 URL 同样命中（对方的 submitted 别名仍有效），
    不引入依赖执行顺序的例外语义。
    """
    for item in prepared:
        target = _url_key_tuple(item.key)
        if any(
            alias.work_id != item.work_id
            and (
                alias.url_match_version,
                alias.url_match_hash,
                alias.normalized_url,
            )
            == target
            for alias in aliases
        ):
            raise _batch_row_error(
                item.row_no,
                field="url",
                reason="duplicate_in_project",
                message="作品链接已在当前项目追踪",
                code=40944,
                status_code=409,
            )


def _prepare_same_key_submitted_alias(
    aliases: list[TrackedWorkUrlAlias],
    *,
    key: CitationUrlMatchKey,
    url: str,
    deleted_at: datetime,
) -> bool:
    """匹配键未变化时就地更新展示 URL 并收敛为唯一 submitted 别名。

    返回 ``True`` 表示该作品缺失此匹配键的有效别名（数据不一致），调用方需在
    统一 ``flush`` 后补建 submitted，并把该作品计入匹配集合修复。
    """
    target = _url_key_tuple(key)
    matching = next(
        (
            alias
            for alias in aliases
            if (alias.url_match_version, alias.url_match_hash, alias.normalized_url)
            == target
        ),
        None,
    )
    if matching is not None:
        matching.alias_type = "submitted"
        matching.url = url
        stamp_updated_by(matching)
        for alias in aliases:
            if alias is matching or alias.alias_type != "submitted":
                continue
            alias.is_deleted = True
            alias.deleted_at = deleted_at
            stamp_updated_by(alias)
        return False

    for alias in aliases:
        if alias.alias_type != "submitted":
            continue
        alias.is_deleted = True
        alias.deleted_at = deleted_at
        stamp_updated_by(alias)
    return True


def update_work_urls_batch(
    db: Session,
    project_id: int,
    items: list[TrackedWorkUrlUpdateItem],
) -> dict:
    """整批原子替换作品主 URL，并同步规范化键、有效别名、检查状态与投影代际。

    事务内不执行公网请求、Broker 调用或 LLM 调用；``TrackedWork`` 按 ``work_id``
    升序一次锁定，别名替换与投影请求写入同一事务。
    """
    _get_project(db, project_id)
    prepared = _prepare_work_url_updates(items)
    runtime_settings = get_settings()
    projection_trigger = (
        runtime_settings.WORK_CITATION_TRACKING_ENABLED
        and runtime_settings.WORK_CITATION_PROJECTION_ENABLED
    )
    from app.geo_monitoring.services.work_citation_projection_state import (
        lock_project_matching_state,
        matching_control_needed,
    )

    if projection_trigger and matching_control_needed(db, project_id):
        lock_project_matching_state(db, project_id)
    works_by_id = _load_works_by_ids(
        db,
        project_id,
        [item.work_id for item in prepared],
        for_update=True,
    )
    aliases = _load_relevant_active_aliases(db, project_id, prepared)
    _raise_on_alias_conflict(prepared, aliases)
    aliases_by_work: dict[int, list[TrackedWorkUrlAlias]] = defaultdict(list)
    for alias in aliases:
        if alias.work_id in works_by_id:
            aliases_by_work[alias.work_id].append(alias)

    changed_ids: set[int] = set()
    domain_changed_ids: set[int] = set()
    matching_domain_changed_ids: set[int] = set()
    deleted_at = now_store()
    for item in prepared:
        work = works_by_id[item.work_id]
        old_key = (
            work.url_match_version,
            work.url_match_hash,
            work.normalized_url,
        )
        if old_key != _url_key_tuple(item.key):
            # 匹配集合变化：旧的有效别名全部失效，新 URL 成为唯一 submitted 别名
            changed_ids.add(item.work_id)
            for alias in aliases_by_work[item.work_id]:
                alias.is_deleted = True
                alias.deleted_at = deleted_at
                stamp_updated_by(alias)
        elif _prepare_same_key_submitted_alias(
            aliases_by_work[item.work_id],
            key=item.key,
            url=item.url,
            deleted_at=deleted_at,
        ):
            changed_ids.add(item.work_id)

        if work.normalized_domain != item.domain:
            domain_changed_ids.add(item.work_id)
            if is_xhs_domain(work.normalized_domain) != is_xhs_domain(item.domain):
                matching_domain_changed_ids.add(item.work_id)
            work.normalized_domain = item.domain
            # 域名变化后旧站点名不再适用，回退为新域名
            work.source_name = item.domain
        work.source_url = item.url
        work.normalized_url = item.key.normalized_url
        work.url_match_version = item.key.version
        work.url_match_hash = item.key.sha256
        _reset_work_link_check_state(work)
        stamp_updated_by(work)

    # 先落地别名软删除与主表更新，再插入新别名，避免同键 active 唯一索引冲突
    db.flush()
    for item in prepared:
        if item.work_id not in changed_ids:
            continue
        alias = TrackedWorkUrlAlias(
            project_id=project_id,
            work_id=item.work_id,
            alias_type="submitted",
            url=item.url,
            normalized_url=item.key.normalized_url,
            url_match_version=item.key.version,
            url_match_hash=item.key.sha256,
            discovered_at=now_store(),
        )
        stamp_tenant_fields(alias)
        db.add(alias)

    domains = {item.domain for item in prepared if item.work_id in domain_changed_ids}
    # 确定性分类（官方域名→缓存→规则→other）；不在请求内同步调用 LLM
    source_types = resolve_source_types_for_domains(db, project_id, domains)
    for item in prepared:
        if item.work_id not in domain_changed_ids:
            continue
        source_type, classifier_version = source_types[item.domain]
        works_by_id[item.work_id].source_type = source_type
        works_by_id[item.work_id].source_classifier_version = classifier_version

    projection_pending_count = 0
    if projection_trigger and matching_domain_changed_ids:
        matching_keys = []
        for work_id in sorted(matching_domain_changed_ids):
            work = works_by_id[work_id]
            if work.title_match_value is None:
                continue
            if _other_xhs_group_member_exists(
                db,
                project_id=project_id,
                tenant_id=work.tenant_id,
                title_value=work.title_match_value,
                exclude_work_ids={work.id},
            ):
                matching_keys.append((work.tenant_id, work.title_match_value))
        if matching_keys:
            _register_matching_group_change(db, project_id, matching_keys)
    if projection_trigger:
        # 匹配集合变化才推进代际：同匹配键的重复修改不触发无意义重建
        from app.geo_monitoring.services.work_citation_projection_state import (
            request_work_projection,
        )

        for work_id in sorted(changed_ids):
            request_work_projection(
                db,
                works_by_id[work_id],
                reason="url_updated",
                operation="rebuild",
                priority=2,
            )
            projection_pending_count += 1

    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise _batch_row_error(
            1,
            field="url",
            reason="duplicate_concurrent",
            message="作品链接已由并发请求占用，请刷新后重试",
            code=40944,
            status_code=409,
        ) from exc

    # 以下均在生产事务提交后执行：Broker/dispatcher 失败不得回滚已提交的数据
    link_check_queued = False
    if (
        runtime_settings.WORK_CITATION_TRACKING_ENABLED
        and runtime_settings.WORK_TRACKING_LINK_CHECK_ENABLED
    ):
        from app.worker.actors.work_link_check import check_tracked_work_link

        try:
            for item in prepared:
                check_tracked_work_link.send(item.work_id)
            link_check_queued = True
        except Exception:
            # 作品保持 checking，由 scheduler 恢复扫描补派，避免客户端重试
            logger.exception("failed to enqueue updated tracked work link checks")

    if projection_pending_count:
        from app.geo_monitoring.services.work_citation_projection_dispatch import (
            kick_work_citation_projection_dispatch,
        )

        try:
            kick_work_citation_projection_dispatch()
        except Exception:
            logger.exception("failed to kick updated work citation projection")

    return {
        "updated_count": len(prepared),
        "items": [
            _serialize_work_status_item(works_by_id[item.work_id]) for item in prepared
        ],
        "link_check_queued": link_check_queued,
        "projection_pending_count": projection_pending_count,
    }


def create_works_batch(
    db: Session,
    project_id: int,
    payload: TrackedWorkBatchCreate,
) -> dict:
    """手工接口入口；1～100 条限制由请求 Schema 保证。

    项目内已追踪的 URL 不重复写入，按请求行号返回已有作品作为正常出参。
    """
    return create_works(db, project_id, payload.items, reuse_existing=True)


def _existing_work_ids_by_url_key(
    db: Session,
    project_id: int,
    keys: list[CitationUrlMatchKey],
) -> dict[tuple[int, str, str], int]:
    """项目内未软删除别名命中的 URL 匹配键 → 作品 ID。

    含 submitted/redirect/canonical 别名，与引用匹配语义一致；只读查询。
    """
    if not keys:
        return {}
    rows = db.execute(
        select(
            TrackedWorkUrlAlias.url_match_version,
            TrackedWorkUrlAlias.url_match_hash,
            TrackedWorkUrlAlias.normalized_url,
            TrackedWorkUrlAlias.work_id,
        ).where(
            TrackedWorkUrlAlias.project_id == project_id,
            TrackedWorkUrlAlias.is_deleted.is_(False),
            TrackedWorkUrlAlias.url_match_hash.in_({key.sha256 for key in keys}),
        )
    ).all()
    return {
        (int(version), str(digest), str(normalized_url)): int(work_id)
        for version, digest, normalized_url, work_id in rows
    }


def _load_active_works_by_id(
    db: Session, project_id: int, work_ids: set[int]
) -> dict[int, TrackedWork]:
    """按 ID 读取项目内未软删除作品；用于复用已存在 URL 的行出参。"""
    if not work_ids:
        return {}
    works = (
        db.execute(
            select(TrackedWork).where(
                TrackedWork.project_id == project_id,
                TrackedWork.id.in_(work_ids),
                TrackedWork.is_deleted.is_(False),
            )
        )
        .scalars()
        .all()
    )
    return {work.id: work for work in works}


def create_works(
    db: Session,
    project_id: int,
    items: list[TrackedWorkCreateInput],
    *,
    llm_client: AgentLLMClient | None = None,
    reuse_existing: bool = False,
) -> dict:
    """批量新增作品；任意一行非法或批内重复则整批不写入。

    ``reuse_existing=True``（手工批量接口）时项目内已追踪的 URL 不重复写入，
    按请求行号返回已有作品，``created_count`` 只计实际新建行；提交时命中唯一
    索引（并发写入）则回滚后重新查询冲突行转为复用，其余行有界重试。
    ``False``（导入编排）时命中项目内重复即整批回滚并抛 ``duplicate_in_project``。

    创建事务提交后，若 WORK_TRACKING_LLM_SOURCE_CLASSIFY_ENABLED 开启且存在
    未命中官方域名/缓存/规则的域名，请求内调用 LLM 域名分类并回写
    TrackedWork.source_type（LLM 不进长事务）；LLM 失败降级 other，不回滚创建。
    复用的既有作品不重新分类。
    """
    _get_project(db, project_id)
    prepared: list[tuple[str, str, object, str]] = []
    seen: set[tuple[int, str, str]] = set()

    def row_error(
        row_no: int,
        *,
        field: str,
        reason: str,
        message: str,
        code: int,
        status_code: int = 200,
    ) -> BusinessException:
        return BusinessException(
            "作品批次校验失败",
            code=code,
            status_code=status_code,
            data={
                "errors": [
                    {
                        "row_no": row_no,
                        "field": field,
                        "reason": reason,
                        "message": f"第 {row_no} 行：{message}",
                    }
                ]
            },
        )

    for index, item in enumerate(items, start=1):
        key = build_citation_url_match_key(item.url)
        if key is None:
            raise row_error(
                index,
                field="url",
                reason="invalid_url",
                message="作品链接无效",
                code=42215,
            )
        dedupe_key = (key.version, key.sha256, key.normalized_url)
        if dedupe_key in seen:
            raise row_error(
                index,
                field="url",
                reason="duplicate_in_batch",
                message="作品链接在本批次内重复",
                code=40944,
                status_code=409,
            )
        seen.add(dedupe_key)
        hostname = urlsplit(key.normalized_url).hostname
        if not hostname:
            raise row_error(
                index,
                field="url",
                reason="invalid_url",
                message="作品链接无效",
                code=42215,
            )
        prepared.append((item.title, item.url, key, hostname.lower()))

    existing_by_key = _existing_work_ids_by_url_key(
        db, project_id, [entry[2] for entry in prepared]
    )
    reused_work_ids: dict[int, int] = {}
    pending: list[tuple[int, str, str, CitationUrlMatchKey, str]] = []
    for index, (title, url, key, domain) in enumerate(prepared, start=1):
        existing_work_id = existing_by_key.get(
            (key.version, key.sha256, key.normalized_url)
        )
        if existing_work_id is None:
            pending.append((index, title, url, key, domain))
            continue
        if not reuse_existing:
            raise row_error(
                index,
                field="url",
                reason="duplicate_in_project",
                message="作品链接已在当前项目追踪",
                code=40944,
                status_code=409,
            )
        reused_work_ids[index] = existing_work_id

    # 创建前按域名批量解析分类（单次缓存查询，无 N+1）；只读缓存表，不写回。
    source_types_by_domain = resolve_source_types_for_domains(
        db, project_id, {entry[4] for entry in pending}
    )

    created_by_index: dict[int, TrackedWork] = {}
    created_projection_states: list[WorkCitationWorkProjectionState] = []
    discovered_at = now_store()
    runtime_settings = get_settings()
    projection_trigger = (
        runtime_settings.WORK_CITATION_TRACKING_ENABLED
        and runtime_settings.WORK_CITATION_PROJECTION_ENABLED
    )
    remaining = pending
    # 每次唯一索引冲突至少解出一行，重试次数不超过本次候选数加一。
    for _attempt in range(len(pending) + 1):
        if not remaining:
            break
        created_by_index = {}
        created_projection_states = []
        try:
            for index, title, url, key, domain in remaining:
                item = items[index - 1]
                published_at = (
                    item.published_at_utc
                    if item.published_at_utc is not None
                    else (
                        parse_published_at_text(item.published_at)
                        if item.published_at
                        else None
                    )
                )
                resolved_type, classifier_version = source_types_by_domain[domain]
                work = TrackedWork(
                    project_id=project_id,
                    title=title,
                    title_match_value=normalize_work_citation_title(title),
                    source_url=url,
                    normalized_url=key.normalized_url,
                    url_match_version=key.version,
                    url_match_hash=key.sha256,
                    normalized_domain=domain,
                    source_name=domain,
                    source_type=resolved_type,
                    source_classifier_version=classifier_version,
                    author=item.author,
                    published_at=published_at,
                    # 导入/手工提供发稿时间时来源为文章记录，链接检查不降级覆盖
                    published_at_source="article_record" if published_at else None,
                    # 手工新增与批量导入在首次链接检查完成前统一为待检查。
                    link_status="checking",
                )
                stamp_tenant_fields(work)
                db.add(work)
                db.flush()
                alias = TrackedWorkUrlAlias(
                    project_id=project_id,
                    work_id=work.id,
                    alias_type="submitted",
                    url=url,
                    normalized_url=key.normalized_url,
                    url_match_version=key.version,
                    url_match_hash=key.sha256,
                    discovered_at=discovered_at,
                )
                stamp_tenant_fields(alias)
                db.add(alias)
                created_by_index[index] = work
                if projection_trigger:
                    # 与创建共用事务写入新一代请求；new_work 带 debounce，提交后补位
                    # 不会立即派发，由 Dispatcher 按调度时刻投递 generation + token Actor。
                    from app.geo_monitoring.services.work_citation_projection_state import (
                        request_work_projection,
                    )

                    state = request_work_projection(
                        db,
                        work,
                        reason="new_work",
                        operation="rebuild",
                        priority=1,
                    )
                    created_projection_states.append(state)
            if projection_trigger and created_by_index:
                new_works = list(created_by_index.values())
                new_ids = {work.id for work in new_works}
                group_keys = _xhs_group_keys_for_works(new_works)
                affects_existing = any(
                    _other_xhs_group_member_exists(
                        db,
                        project_id=project_id,
                        tenant_id=tenant,
                        title_value=title,
                        exclude_work_ids=new_ids,
                    )
                    for tenant, title in group_keys
                )
                if affects_existing:
                    _register_matching_group_change(
                        db, project_id, group_keys
                    )
            db.commit()
            break
        except IntegrityError as exc:
            db.rollback()
            if not reuse_existing:
                raise row_error(
                    1,
                    field="url",
                    reason="duplicate_concurrent",
                    message="作品链接已由并发请求添加，请刷新列表",
                    code=40944,
                    status_code=409,
                ) from exc
            # 竞态：重新查询冲突行转为复用，其余行进入下一轮创建。
            existing_by_key.update(
                _existing_work_ids_by_url_key(
                    db, project_id, [entry[3] for entry in remaining]
                )
            )
            still_pending: list[tuple[int, str, str, CitationUrlMatchKey, str]] = []
            for entry in remaining:
                conflict_index, _title, _url, conflict_key, _domain = entry
                conflict_work_id = existing_by_key.get(
                    (
                        conflict_key.version,
                        conflict_key.sha256,
                        conflict_key.normalized_url,
                    )
                )
                if conflict_work_id is None:
                    still_pending.append(entry)
                else:
                    reused_work_ids[conflict_index] = conflict_work_id
            remaining = still_pending
    else:
        # 重试次数耗尽仍未避开冲突；不暴露 SQL 或内部异常。
        raise row_error(
            1,
            field="url",
            reason="duplicate_concurrent",
            message="作品链接已由并发请求添加，请刷新列表",
            code=40944,
            status_code=409,
        )

    created = list(created_by_index.values())
    if runtime_settings.WORK_TRACKING_LLM_SOURCE_CLASSIFY_ENABLED and created:
        # 只对本次新建作品分类；复用的既有作品不重新分类、不改写信源类型。
        unknown_domains = {
            work.normalized_domain for work in created if work.source_type == "other"
        }
        if unknown_domains:
            client = llm_client or create_agent_llm_client(
                build_agent_llm_config(runtime_settings),
                failure_sink=build_llm_failure_sink(runtime_settings),
            )
            titles_by_domain: dict[str, list[str]] = {}
            for work in created:
                if work.normalized_domain in unknown_domains:
                    titles_by_domain.setdefault(work.normalized_domain, []).append(
                        work.title
                    )
            classify_result = classify_domains_for_work_creation(
                db,
                project_id,
                titles_by_domain,
                llm_client=client,
            )
            for work in created:
                final = classify_result.by_domain.get(work.normalized_domain)
                if final is not None and final[0] != work.source_type:
                    work.source_type = final[0]
                    work.source_classifier_version = final[1]
            db.commit()

    link_check_queued = False
    if (
        created
        and runtime_settings.WORK_CITATION_TRACKING_ENABLED
        and runtime_settings.WORK_TRACKING_LINK_CHECK_ENABLED
    ):
        from app.worker.actors.work_link_check import check_tracked_work_link

        try:
            for work in created:
                check_tracked_work_link.send(work.id)
            link_check_queued = True
        except Exception:
            # 数据已提交；由 scheduler 补偿扫描 checking 作品，避免客户端重试造成重复。
            logger.exception("failed to enqueue tracked work link checks")
    if projection_trigger:
        # 数据已提交后即时补位；异常只记日志，由 scheduler 扫描兜底，不回滚创建。
        from app.geo_monitoring.services.work_citation_projection_dispatch import (
            kick_work_citation_projection_dispatch,
        )

        try:
            kick_work_citation_projection_dispatch()
        except Exception:
            logger.exception("failed to kick work citation projection dispatch")
    reused_works = _load_active_works_by_id(
        db, project_id, set(reused_work_ids.values())
    )
    missing_reused_index = next(
        (
            index
            for index, work_id in reused_work_ids.items()
            if work_id not in reused_works
        ),
        None,
    )
    if missing_reused_index is not None:
        # 删除在同事务内软删除别名，活动别名必然指向未删除作品；此处只防御
        # 数据不一致，按原有重复语义报错，不把不可见作品当正常出参返回。
        raise row_error(
            missing_reused_index,
            field="url",
            reason="duplicate_in_project",
            message="作品链接已在当前项目追踪",
            code=40944,
            status_code=409,
        )
    projection_by_work = {
        state.work_id: _serialize_pending_work_projection(state)
        for state in created_projection_states
    }
    works_by_index: dict[int, TrackedWork] = {
        index: reused_works[work_id] for index, work_id in reused_work_ids.items()
    }
    works_by_index.update(created_by_index)
    items_payload: list[dict] = []
    for index in range(1, len(prepared) + 1):
        work = works_by_index[index]
        payload = {
            **_serialize_work_base(work),
            "row_no": index,
            "work_id": work.id,
        }
        projection = projection_by_work.get(work.id)
        if projection is not None:
            payload["projection"] = projection
        items_payload.append(payload)
    return {
        "created_count": len(created),
        "items": items_payload,
        "link_check_queued": link_check_queued,
        "projection_pending_count": len(created_projection_states),
    }


@dataclass(frozen=True, slots=True)
class _ImportCreateCandidate:
    row: TrackedWorkImportRow
    item: TrackedWorkCreateInput
    key: CitationUrlMatchKey


def _import_validation_error(
    row_no: int, *, field: str, reason: str, message: str
) -> BusinessException:
    return BusinessException(
        "作品导入校验失败",
        code=42215,
        data={
            "errors": [
                {
                    "row_no": row_no,
                    "field": field,
                    "reason": reason,
                    "message": f"第 {row_no} 行：{message}",
                }
            ]
        },
    )


def _remove_existing_import_candidates(
    db: Session,
    project_id: int,
    candidates: list[_ImportCreateCandidate],
) -> tuple[list[_ImportCreateCandidate], list[dict[str, object]]]:
    """Return candidates not represented by an active project URL alias and skips.

    一次查询当前项目未软删除的 TrackedWorkUrlAlias（含 submitted/redirect/
    canonical 别名），与引用匹配语义一致；命中项转为 duplicate_in_project 跳过。
    """
    if not candidates:
        return [], []
    existing_by_key = _existing_work_ids_by_url_key(
        db, project_id, [candidate.key for candidate in candidates]
    )
    kept: list[_ImportCreateCandidate] = []
    skips: list[dict[str, object]] = []
    for candidate in candidates:
        match_key = (
            candidate.key.version,
            candidate.key.sha256,
            candidate.key.normalized_url,
        )
        existing_work_id = existing_by_key.get(match_key)
        if existing_work_id is None:
            kept.append(candidate)
            continue
        skips.append(
            {
                "row_no": candidate.row.row_no,
                "title": candidate.row.title,
                "url": candidate.row.url,
                "reason": "duplicate_in_project",
                "message": "作品链接已在当前项目追踪，未重复创建",
                "duplicate_of_row_no": None,
                "existing_work_id": existing_work_id,
            }
        )
    return kept, skips


def create_import_works(
    db: Session,
    project_id: int,
    rows: list[TrackedWorkImportRow],
) -> dict:
    """Create only non-duplicate import rows and report all duplicate skips.

    文件内重复（按 build_citation_url_match_key 的 version/sha256/normalized_url
    键）保留首次出现行；当前项目已有别名（submitted/redirect/canonical）的行
    不写库。真正需要新建的行复用 create_works 原子创建；唯一索引并发冲突时
    回滚后重新查询冲突项转为跳过，对剩余候选有界重试。
    """
    _get_project(db, project_id)
    candidates: list[_ImportCreateCandidate] = []
    first_row_by_key: dict[tuple[int, str, str], int] = {}
    skipped_items: list[dict[str, object]] = []
    for row in rows:
        key = build_citation_url_match_key(row.url)
        if key is None:
            raise _import_validation_error(
                row.row_no,
                field="url",
                reason="invalid_url",
                message="作品链接无效",
            )
        dedupe_key = (key.version, key.sha256, key.normalized_url)
        if dedupe_key in first_row_by_key:
            # 文件内重复项不校验标题内容，不写库，作为成功侧跳过返回
            skipped_items.append(
                {
                    "row_no": row.row_no,
                    "title": row.title,
                    "url": row.url,
                    "reason": "duplicate_in_file",
                    "message": f"作品链接与文件第 {first_row_by_key[dedupe_key]} 行重复，已跳过",
                    "duplicate_of_row_no": first_row_by_key[dedupe_key],
                    "existing_work_id": None,
                }
            )
            continue
        first_row_by_key[dedupe_key] = row.row_no
        try:
            item = TrackedWorkCreateInput(
                title=row.title,
                url=row.url,
                author=row.author,
                published_at_utc=row.published_at,
            )
        except Exception:
            raise _import_validation_error(
                row.row_no,
                field="title",
                reason="required_title",
                message="文章标题不能为空",
            )
        candidates.append(_ImportCreateCandidate(row=row, item=item, key=key))

    remaining = candidates
    already_skipped_row_nos: set[int] = set()
    created_result: dict | None = None
    for _attempt in range(len(candidates) + 1):
        remaining, newly_skipped = _remove_existing_import_candidates(
            db, project_id, remaining
        )
        for skip in newly_skipped:
            if skip["row_no"] not in already_skipped_row_nos:
                already_skipped_row_nos.add(skip["row_no"])
                skipped_items.append(skip)
        if not remaining:
            break
        try:
            created_result = create_works(
                db, project_id, [candidate.item for candidate in remaining]
            )
            break
        except BusinessException as exc:
            if exc.code != 40944:
                raise
            # create_works 已回滚本次写入；下一轮重新查询冲突项并转为跳过
    else:
        raise BusinessException(
            "导入保存失败，请稍后重试",
            code=500,
            status_code=500,
            data={
                "errors": [
                    {
                        "field": "file",
                        "reason": "persist_failed",
                        "message": "导入保存失败，请稍后重试",
                    }
                ]
            },
        )

    if created_result is None:
        created_result = {
            "created_count": 0,
            "items": [],
            "link_check_queued": False,
            "projection_pending_count": 0,
        }
    skipped_items.sort(key=lambda item: item["row_no"])
    return {
        **created_result,
        "unique_row_count": len(candidates),
        "skipped_count": len(skipped_items),
        "skipped_items": skipped_items,
    }


def _serialize_pending_work_projection(state: WorkCitationWorkProjectionState) -> dict:
    """批量创建/导入响应中的作品投影状态：新请求尚未执行，恒为 processing。

    不含 Run 水位上下文，is_current/is_complete 一律为 False，不伪装数据就绪。
    """
    return {
        "status": "processing",
        "operation": state.operation,
        "has_snapshot": False,
        "is_current": False,
        "is_complete": False,
        "window_start_at": _iso_aware(state.window_start_at),
        "coverage_start_at": None,
        "coverage_through_at": None,
        "requested_at": _iso_aware(state.requested_at),
        "completed_at": None,
        "projected_event_count": None,
        "error_code": None,
    }


def _eligible_event_select(
    db: Session,
    project_id: int,
    *,
    policy,
    start_at: datetime | None = None,
    end_at: datetime | None = None,
    platform_codes: list[str] | None = None,
    work_ids: list[int] | None = None,
):
    """合格引用事件查询；``start_at``/``end_at``/``platform_codes`` 缺省时不设边界。

    引用天数等全历史统计复用同一事件关系但取消时间与平台边界；调用方仍需显式
    传 ``work_ids`` 限定范围（为空时返回 None，与旧行为一致）。
    """
    if work_ids is not None and not work_ids:
        return None
    matches = build_work_citation_matches(
        project_id, policy=policy, work_ids=work_ids
    ).cte("eligible_work_citation_matches")
    conditions = [
        TrackedWork.project_id == project_id,
        TrackedWork.is_deleted.is_(False),
        Observation.project_id == project_id,
        Observation.status == "success",
        Observation.is_valid.is_(True),
        Observation.collected_at.is_not(None),
        MonitorRun.is_deleted.is_(False),
        MonitorRun.fact_schema_version == CURRENT_FACT_SCHEMA_VERSION,
        MonitorRun.analysis_status.in_(("completed", "partial_success")),
        MonitorRun.fact_integrity_status == "passed",
    ]
    if start_at is not None:
        conditions.append(Observation.collected_at >= start_at)
    if end_at is not None:
        conditions.append(Observation.collected_at < end_at)
    tenant_id = list_tenant_filter()
    if tenant_id is not None:
        conditions.append(TrackedWork.tenant_id == tenant_id)
    if platform_codes:
        conditions.append(Observation.platform_code.in_(platform_codes))
    return (
        select(
            matches.c.work_id.label("work_id"),
            Observation.id.label("id"),
            Observation.run_id.label("run_id"),
            Observation.prompt_id.label("prompt_id"),
            Observation.platform_code.label("platform_code"),
            func.min(Observation.collected_at).label("collected_at"),
            func.count(func.distinct(ObservationCitation.id)).label(
                "matched_citation_count"
            ),
            func.count(
                func.distinct(
                    case(
                        (
                            ObservationCitation.is_citation.is_(True),
                            ObservationCitation.id,
                        )
                    )
                )
            ).label("actual_matched_citation_count"),
        )
        .select_from(matches)
        .join(TrackedWork, TrackedWork.id == matches.c.work_id)
        .join(
            ObservationCitation,
            ObservationCitation.id == matches.c.citation_id,
        )
        .join(Observation, Observation.id == ObservationCitation.observation_id)
        .join(MonitorRun, MonitorRun.id == Observation.run_id)
        .where(*conditions)
        .group_by(
            matches.c.work_id,
            Observation.id,
            Observation.run_id,
            Observation.prompt_id,
            Observation.platform_code,
        )
    )


def _eligible_events(
    db: Session,
    project_id: int,
    *,
    policy,
    start_at: datetime,
    end_at: datetime,
    platform_codes: list[str] | None,
    work_ids: list[int] | None = None,
    limit: int | None = None,
) -> list[_CitationEvent]:
    statement = _eligible_event_select(
        db,
        project_id,
        policy=policy,
        start_at=start_at,
        end_at=end_at,
        platform_codes=platform_codes,
        work_ids=work_ids,
    )
    if statement is None:
        return []
    if limit is not None:
        statement = statement.limit(limit)
    rows = db.execute(statement).all()
    return [
        _CitationEvent(
            work_id=int(row[0]),
            observation_id=int(row[1]),
            run_id=int(row[2]),
            prompt_id=int(row[3]),
            platform_code=str(row[4]),
            collected_at=row[5],
        )
        for row in rows
    ]


def _platform_map(db: Session, codes: set[str]) -> dict[str, dict]:
    if not codes:
        return {}
    platforms = (
        db.execute(select(AIPlatform).where(AIPlatform.platform_code.in_(codes)))
        .scalars()
        .all()
    )
    result: dict[str, dict] = {}
    for platform in platforms:
        extra = platform.extra_config or {}
        result[platform.platform_code] = {
            "platform_code": platform.platform_code,
            "platform_name": platform.platform_name,
            "base_platform": extra.get("base_platform") or platform.platform_code,
            "base_platform_label": extra.get("base_platform_label")
            or platform.platform_name,
            "endpoint_type": extra.get("endpoint_type"),
            "endpoint_label": extra.get("endpoint_label"),
            "logo_url": extra.get("logo_url"),
        }
    for code in codes - result.keys():
        result[code] = {
            "platform_code": code,
            "platform_name": code,
            "base_platform": code,
            "base_platform_label": code,
            "endpoint_type": None,
            "endpoint_label": None,
            "logo_url": None,
        }
    return result


def _prompt_map(db: Session, prompt_ids: set[int]) -> dict[int, str]:
    if not prompt_ids:
        return {}
    return {
        int(prompt_id): prompt_text
        for prompt_id, prompt_text in db.execute(
            select(Prompt.id, Prompt.prompt_text).where(Prompt.id.in_(prompt_ids))
        ).all()
    }


def _iso(value: datetime | None) -> str | None:
    return from_store(value).isoformat() if value is not None else None


def _iso_aware(value: datetime | None) -> str | None:
    """把 TIMESTAMPTZ 读回的 aware/naive 时间统一输出 RFC 3339 字符串。"""
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=ZoneInfo("UTC"))
    return value.isoformat()


def _is_late_arrival(monitoring_at: str | None, source_collected_at: str | None) -> bool:
    """仅比较绝对时间判断晚到，不用日期字符串比较。"""
    if not monitoring_at or not source_collected_at:
        return False
    try:
        monitor = datetime.fromisoformat(monitoring_at)
        source = datetime.fromisoformat(source_collected_at)
    except ValueError:
        return False
    if monitor.tzinfo is None:
        monitor = monitor.replace(tzinfo=ZoneInfo("UTC"))
    if source.tzinfo is None:
        source = source.replace(tzinfo=ZoneInfo("UTC"))
    return source > monitor


def _serialize_work_base(work: TrackedWork) -> dict:
    source_type, source_type_label = resolve_display_source_type(work.source_type)
    source = {
        "domain": work.normalized_domain,
        "name": work.source_name or work.normalized_domain,
        "type": source_type,
        "type_name": source_type_label,
    }
    return {
        "id": work.id,
        "title": work.title,
        "source_url": work.source_url,
        "normalized_url": work.normalized_url,
        "normalized_domain": work.normalized_domain,
        "source_name": work.source_name or work.normalized_domain,
        "author": work.author,
        "source_type": source_type,
        "source_type_label": source_type_label,
        "source": source,
        "published_at": _iso(work.published_at),
        "published_at_source": work.published_at_source,
        "link_status": work.link_status,
        "link_status_label": _LINK_STATUS_LABELS.get(
            work.link_status, work.link_status
        ),
        "last_http_status": work.last_http_status,
        "last_checked_at": _iso(work.last_checked_at),
        "created_at": _iso(work.created_at),
    }


def _load_work_analytics(
    db: Session,
    works: list[TrackedWork],
    *,
    policy,
    project_id: int,
    start_at: datetime,
    end_at: datetime,
    platform_codes: list[str] | None,
) -> dict[int, dict]:
    work_ids = [work.id for work in works]
    summaries = {
        work_id: {
            "citation_count": 0,
            "actual_citation_count": 0,
            "citing_prompt_count": 0,
            "actual_citing_prompt_count": 0,
            "first_cited_at": None,
            "last_cited_at": None,
            "actual_first_cited_at": None,
            "actual_last_cited_at": None,
            "platforms": [],
            "citing_prompts_preview": [],
            "actual_citing_prompts_preview": [],
            "remaining_prompt_count": 0,
            "actual_remaining_prompt_count": 0,
        }
        for work_id in work_ids
    }
    statement = _eligible_event_select(
        db,
        project_id,
        policy=policy,
        start_at=start_at,
        end_at=end_at,
        platform_codes=platform_codes,
        work_ids=work_ids,
    )
    if statement is None:
        return summaries
    event_cte = statement.cte("work_analytics_eligible_events")
    actual_event = event_cte.c.actual_matched_citation_count > 0

    aggregate_rows = db.execute(
        select(
            event_cte.c.work_id,
            func.count().label("citation_count"),
            func.sum(case((actual_event, 1), else_=0)).label(
                "actual_citation_count"
            ),
            func.count(func.distinct(event_cte.c.prompt_id)).label(
                "citing_prompt_count"
            ),
            func.count(
                func.distinct(
                    case((actual_event, event_cte.c.prompt_id))
                )
            ).label("actual_citing_prompt_count"),
            func.min(event_cte.c.collected_at).label("first_cited_at"),
            func.max(event_cte.c.collected_at).label("last_cited_at"),
            func.min(
                case((actual_event, event_cte.c.collected_at))
            ).label("actual_first_cited_at"),
            func.max(
                case((actual_event, event_cte.c.collected_at))
            ).label("actual_last_cited_at"),
        )
        .select_from(event_cte)
        .group_by(event_cte.c.work_id)
    ).all()
    for row in aggregate_rows:
        work_id = int(row.work_id)
        summaries[work_id].update(
            {
                "citation_count": int(row.citation_count),
                "actual_citation_count": int(row.actual_citation_count or 0),
                "citing_prompt_count": int(row.citing_prompt_count),
                "actual_citing_prompt_count": int(
                    row.actual_citing_prompt_count or 0
                ),
                "first_cited_at": _iso(row.first_cited_at),
                "last_cited_at": _iso(row.last_cited_at),
                "actual_first_cited_at": _iso(row.actual_first_cited_at),
                "actual_last_cited_at": _iso(row.actual_last_cited_at),
                "remaining_prompt_count": int(row.citing_prompt_count),
                "actual_remaining_prompt_count": int(
                    row.actual_citing_prompt_count or 0
                ),
            }
        )

    platform_rows = db.execute(
        select(
            event_cte.c.work_id,
            event_cte.c.platform_code,
            func.count().label("citation_count"),
            func.sum(case((actual_event, 1), else_=0)).label(
                "actual_citation_count"
            ),
        )
        .select_from(event_cte)
        .group_by(event_cte.c.work_id, event_cte.c.platform_code)
        .order_by(
            event_cte.c.work_id,
            func.count().desc(),
            event_cte.c.platform_code,
        )
    ).all()
    platforms = _platform_map(db, {str(row.platform_code) for row in platform_rows})
    for row in platform_rows:
        work_id = int(row.work_id)
        code = str(row.platform_code)
        summaries[work_id]["platforms"].append(
            {
                **platforms[code],
                "citation_count": int(row.citation_count),
                "actual_citation_count": int(row.actual_citation_count or 0),
            }
        )

    prompt_first = (
        select(
            event_cte.c.work_id,
            event_cte.c.prompt_id,
            func.min(event_cte.c.collected_at).label("first_cited_at"),
            func.min(
                case((actual_event, event_cte.c.collected_at))
            ).label("actual_first_cited_at"),
        )
        .select_from(event_cte)
        .group_by(event_cte.c.work_id, event_cte.c.prompt_id)
        .subquery()
    )
    prompt_rows = db.execute(
        select(
            prompt_first.c.work_id,
            prompt_first.c.prompt_id,
            prompt_first.c.first_cited_at,
            prompt_first.c.actual_first_cited_at,
        ).order_by(
            prompt_first.c.work_id,
            prompt_first.c.first_cited_at,
            prompt_first.c.prompt_id,
        )
    ).all()
    prompts = _prompt_map(
        db, {int(row.prompt_id) for row in prompt_rows}
    )
    rows_by_work: dict[int, list] = defaultdict(list)
    for row in prompt_rows:
        rows_by_work[int(row.work_id)].append(row)
    for work_id, rows in rows_by_work.items():
        total_first = rows[0]
        summaries[work_id]["citing_prompts_preview"] = [
            {
                "prompt_id": int(total_first.prompt_id),
                "prompt_text": prompts.get(int(total_first.prompt_id), ""),
            }
        ]
        summaries[work_id]["remaining_prompt_count"] = max(
            0, summaries[work_id]["citing_prompt_count"] - 1
        )
        actual_rows = sorted(
            (row for row in rows if row.actual_first_cited_at is not None),
            key=lambda row: (row.actual_first_cited_at, row.prompt_id),
        )
        if actual_rows:
            first_actual = actual_rows[0]
            summaries[work_id]["actual_citing_prompts_preview"] = [
                {
                    "prompt_id": int(first_actual.prompt_id),
                    "prompt_text": prompts.get(int(first_actual.prompt_id), ""),
                }
            ]
            summaries[work_id]["actual_remaining_prompt_count"] = max(
                0, summaries[work_id]["actual_citing_prompt_count"] - 1
            )
        else:
            summaries[work_id]["actual_citing_prompts_preview"] = []
            summaries[work_id]["actual_remaining_prompt_count"] = 0
    return summaries


def _load_work_citation_days(
    db: Session,
    project_id: int,
    work_id: int,
    *,
    policy,
    project_tz: ZoneInfo,
) -> tuple[int, int]:
    """作品全历史 (总/实际) 被引用天数，不受时间/平台筛选影响。

    实时读路径按事件 collected_at 折算项目时区自然日；投影读路径直接统计
    ``WorkCitationEvent.stat_date`` 去重数（投影写入时已按项目时区折算）。
    实际天数只统计 ``actual_matched_citation_count > 0`` 的事件。
    """
    if _projection_read_enabled():
        total = int(
            db.scalar(
                select(func.count(func.distinct(WorkCitationEvent.stat_date))).where(
                    WorkCitationEvent.project_id == project_id,
                    WorkCitationEvent.work_id == work_id,
                )
            )
            or 0
        )
        actual = int(
            db.scalar(
                select(func.count(func.distinct(WorkCitationEvent.stat_date))).where(
                    WorkCitationEvent.project_id == project_id,
                    WorkCitationEvent.work_id == work_id,
                    WorkCitationEvent.actual_matched_citation_count > 0,
                )
            )
            or 0
        )
        return total, actual
    statement = _eligible_event_select(
        db,
        project_id,
        policy=policy,
        start_at=None,
        end_at=None,
        platform_codes=None,
        work_ids=[work_id],
    )
    if statement is None:  # pragma: no cover - work_ids 恒非空
        return 0, 0
    subquery = statement.subquery()
    rows = db.execute(
        select(
            subquery.c.collected_at,
            subquery.c.actual_matched_citation_count,
        ).select_from(subquery)
    ).all()
    total_days = {
        from_store(row.collected_at).astimezone(project_tz).date()
        for row in rows
    }
    actual_days = {
        from_store(row.collected_at).astimezone(project_tz).date()
        for row in rows
        if int(row.actual_matched_citation_count or 0) > 0
    }
    return len(total_days), len(actual_days)


def get_summary(
    db: Session,
    project_id: int,
    *,
    start_at: datetime | None,
    end_at: datetime | None,
    platform_codes: list[str] | None,
) -> dict:
    project = _get_project(db, project_id)
    period_start, period_end = _resolve_period(
        project, start_at=start_at, end_at=end_at
    )
    policy = load_work_citation_match_policy(db, project_id)
    work_conditions = _work_conditions(project_id)
    tracked_work_count, period_tracked_work_count = db.execute(
        select(
            func.count(),
            func.count(
                case(
                    (
                        and_(
                            TrackedWork.created_at >= period_start,
                            TrackedWork.created_at < period_end,
                        ),
                        1,
                    )
                )
            ),
        )
        .select_from(TrackedWork)
        .where(*work_conditions)
    ).one()
    if _projection_read_enabled():
        from app.geo_monitoring.services.work_citation_projection_read import (
            get_projected_summary,
            resolve_citation_query_scope,
            serialize_projection_scope,
        )

        # 解析一次共享范围：概览与列表、详情、趋势、证据使用同一 calculated_period
        query_scope = resolve_citation_query_scope(
            db, project_id, requested_start=period_start, requested_end=period_end
        )
        projected = get_projected_summary(
            db,
            project_id,
            scope=query_scope,
            platform_codes=platform_codes,
        )
        overview = projected["overview"]
        sources = projected["source_performance"]
        projection_scope = query_scope.run_projection_scope
    else:
        from app.geo_monitoring.services.work_citation_projection_read import (
            resolve_realtime_citation_query_scope,
        )

        query_scope = resolve_realtime_citation_query_scope(
            db,
            project_id,
            period_start,
            period_end,
            policy=policy,
        )
        projection_scope = None
        event_statement = _eligible_event_select(
            db,
            project_id,
            policy=policy,
            start_at=period_start,
            end_at=period_end,
            platform_codes=platform_codes,
        )
        if event_statement is None:  # pragma: no cover - 未限定 work_ids
            raise AssertionError("eligible event statement unexpectedly empty")
        event_cte = event_statement.cte("summary_eligible_events")
        actual_event = event_cte.c.actual_matched_citation_count > 0
        (
            citation_count,
            actual_citation_count,
            cited_work_count,
            actual_cited_work_count,
            citing_prompt_count,
            actual_citing_prompt_count,
        ) = db.execute(
            select(
                func.count(),
                func.sum(case((actual_event, 1), else_=0)),
                func.count(func.distinct(event_cte.c.work_id)),
                func.count(
                    func.distinct(
                        case((actual_event, event_cte.c.work_id))
                    )
                ),
                func.count(func.distinct(event_cte.c.prompt_id)),
                func.count(
                    func.distinct(
                        case((actual_event, event_cte.c.prompt_id))
                    )
                ),
            ).select_from(event_cte)
        ).one()

        ranked_source = (
            select(
                TrackedWork.normalized_domain.label("normalized_domain"),
                TrackedWork.source_name.label("source_name"),
                TrackedWork.source_type.label("source_type"),
                func.row_number()
                .over(
                    partition_by=TrackedWork.normalized_domain,
                    order_by=(
                        case(
                            (
                                and_(
                                    TrackedWork.source_name.is_not(None),
                                    TrackedWork.source_name
                                    != TrackedWork.normalized_domain,
                                ),
                                0,
                            ),
                            else_=1,
                        ),
                        TrackedWork.last_checked_at.desc().nullslast(),
                        TrackedWork.id.asc(),
                    ),
                )
                .label("row_no"),
            )
            .where(*work_conditions)
            .subquery()
        )
        inventory_rows = db.execute(
            select(
                TrackedWork.normalized_domain,
                ranked_source.c.source_name,
                ranked_source.c.source_type,
                func.count(TrackedWork.id),
            )
            .join(
                ranked_source,
                and_(
                    ranked_source.c.normalized_domain == TrackedWork.normalized_domain,
                    ranked_source.c.row_no == 1,
                ),
            )
            .where(*work_conditions)
            .group_by(
                TrackedWork.normalized_domain,
                ranked_source.c.source_name,
                ranked_source.c.source_type,
            )
        ).all()
        event_source_rows = db.execute(
            select(
                TrackedWork.normalized_domain,
                func.count(),
                func.count(func.distinct(event_cte.c.work_id)),
                func.sum(case((actual_event, 1), else_=0)),
                func.count(
                    func.distinct(
                        case((actual_event, event_cte.c.work_id))
                    )
                ),
            )
            .select_from(event_cte)
            .join(TrackedWork, TrackedWork.id == event_cte.c.work_id)
            .group_by(TrackedWork.normalized_domain)
        ).all()
        event_by_domain = {
            str(domain): (
                int(events),
                int(cited_works),
                int(actual_events or 0),
                int(actual_cited_works or 0),
            )
            for domain, events, cited_works, actual_events, actual_cited_works in (
                event_source_rows
            )
        }
        by_domain: dict[str, dict] = {}
        for domain, source_name, source_type, published_works in inventory_rows:
            display_type, display_type_label = resolve_display_source_type(source_type)
            domain_key = str(domain)
            (
                domain_events,
                domain_cited_works,
                domain_actual_events,
                domain_actual_cited_works,
            ) = event_by_domain.get(domain_key, (0, 0, 0, 0))
            by_domain[domain_key] = {
                "source_name": source_name or domain_key,
                "normalized_domain": domain_key,
                "source_type": display_type,
                "source_type_label": display_type_label,
                "published_work_count": int(published_works),
                "cited_work_count": domain_cited_works,
                "actual_cited_work_count": domain_actual_cited_works,
                "citation_count": domain_events,
                "actual_citation_count": domain_actual_events,
            }
        sources = sorted(
            by_domain.values(),
            key=lambda item: (
                -item["citation_count"],
                -item["cited_work_count"],
                -item["published_work_count"],
                item["normalized_domain"],
            ),
        )
        for rank_no, item in enumerate(sources, start=1):
            item["rank_no"] = rank_no
            item["source_domain"] = item["normalized_domain"]
            item["source_type_name"] = item["source_type_label"]
        overview = {
            "cited_work_count": int(cited_work_count or 0),
            "actual_cited_work_count": int(actual_cited_work_count or 0),
            "citation_count": int(citation_count or 0),
            "actual_citation_count": int(actual_citation_count or 0),
            "citing_prompt_count": int(citing_prompt_count or 0),
            "actual_citing_prompt_count": int(actual_citing_prompt_count or 0),
        }

    scope_conditions = [
        Observation.project_id == project_id,
        Observation.status == "success",
        Observation.is_valid.is_(True),
        Observation.collected_at.is_not(None),
        Observation.collected_at >= period_start,
        Observation.collected_at < period_end,
        MonitorRun.is_deleted.is_(False),
        MonitorRun.fact_schema_version == CURRENT_FACT_SCHEMA_VERSION,
        MonitorRun.analysis_status.in_(("completed", "partial_success")),
        MonitorRun.fact_integrity_status == "passed",
    ]
    if platform_codes:
        scope_conditions.append(Observation.platform_code.in_(platform_codes))
    eligible_observation_count, eligible_run_count, latest_collected = db.execute(
        select(
            func.count(Observation.id),
            func.count(func.distinct(Observation.run_id)),
            func.max(Observation.collected_at),
        )
        .join(MonitorRun, MonitorRun.id == Observation.run_id)
        .where(*scope_conditions)
    ).one()
    fact_schema_versions = list(
        db.execute(
            select(MonitorRun.fact_schema_version)
            .join(Observation, Observation.run_id == MonitorRun.id)
            .where(*scope_conditions)
            .distinct()
            .order_by(MonitorRun.fact_schema_version)
        ).scalars()
    )
    data_scope = {
        "timezone": project.timezone,
        "start_at": _iso(period_start),
        "end_at": _iso(period_end),
        "platform_codes": platform_codes or [],
        "eligible_run_count": int(eligible_run_count or 0),
        "eligible_observation_count": int(eligible_observation_count or 0),
        "fact_schema_versions": [int(value) for value in fact_schema_versions],
        "has_observation_data": bool(eligible_observation_count),
        "has_citation_data": bool(overview["citation_count"]),
        "actual_has_citation_data": bool(
            overview.get("actual_citation_count")
        ),
        "latest_collected_at": _iso(latest_collected),
    }
    if projection_scope is not None:
        from app.geo_monitoring.services.work_citation_projection_read import (
            serialize_projection_scope,
        )

        data_scope.update(serialize_projection_scope(projection_scope))
    from app.geo_monitoring.services.work_citation_projection_read import (
        matching_policy_gate_reason,
        matching_unavailable_scope,
    )

    final_reason = matching_policy_gate_reason(db, policy)
    if final_reason is not None:
        # 查询期间规则/代次变化：丢弃本次范围统计，返回统一不可用。
        query_scope = matching_unavailable_scope(
            period_start, period_end, final_reason
        )
        overview = {key: None for key in overview}
        for item in sources:
            item["citation_count"] = None
            item["actual_citation_count"] = None
            item["cited_work_count"] = None
            item["actual_cited_work_count"] = None
    return {
        "period": {"start_at": _iso(period_start), "end_at": _iso(period_end)},
        "data_scope": data_scope,
        "overview": {
            "tracked_work_count": int(tracked_work_count),
            "period_tracked_work_count": int(period_tracked_work_count),
            **overview,
        },
        "source_performance": sources,
        "query_scope": query_scope.to_payload(),
    }


def list_works(
    db: Session,
    project_id: int,
    *,
    start_at: datetime | None,
    end_at: datetime | None,
    platform_codes: list[str] | None,
    keyword: str | None,
    source_name: str | None,
    link_status: str | None,
    sort_by: str,
    sort_order: str,
    page: int,
    page_size: int,
    allow_partial: bool = False,
) -> WorkCitationListResult:
    """作品库存分页；全部统计、排序与引用类回退基于唯一共享范围。

    ``allow_partial`` 为兼容期废弃参数，保留接收但不影响任何结果（下一主版本移除）。
    """
    project = _get_project(db, project_id)
    period_start, period_end = _resolve_period(
        project, start_at=start_at, end_at=end_at
    )
    policy = load_work_citation_match_policy(db, project_id)
    conditions = _work_conditions(project_id)
    if keyword and keyword.strip():
        term = f"%{keyword.strip()}%"
        conditions.append(TrackedWork.title.ilike(term))
    if source_name and source_name.strip():
        term = f"%{source_name.strip()}%"
        conditions.append(
            or_(
                TrackedWork.source_name.ilike(term),
                TrackedWork.normalized_domain.ilike(term),
            )
        )
    if link_status:
        conditions.append(TrackedWork.link_status == link_status)
    total = int(
        db.scalar(select(func.count()).select_from(TrackedWork).where(*conditions)) or 0
    )
    reverse = sort_order == "desc"
    from app.geo_monitoring.services.work_citation_projection_read import (
        _event_range_conditions,
        resolve_citation_query_scope,
        resolve_realtime_citation_query_scope,
    )

    if _projection_read_enabled():
        # 解析一次共享范围：排序值与返回的 citation_summary 使用同一事件关系
        query_scope = resolve_citation_query_scope(
            db, project_id, requested_start=period_start, requested_end=period_end
        )
    else:
        query_scope = resolve_realtime_citation_query_scope(
            db,
            project_id,
            period_start,
            period_end,
            policy=policy,
        )

    event_agg = None
    if sort_by in ("first_cited_at", "last_cited_at", "citation_count"):
        if _projection_read_enabled():
            if query_scope.has_calculated_period:
                event_agg = (
                    select(
                        WorkCitationEvent.work_id,
                        func.min(WorkCitationEvent.business_at).label("first_cited_at"),
                        func.max(WorkCitationEvent.business_at).label("last_cited_at"),
                        func.count(WorkCitationEvent.id).label("citation_count"),
                    )
                    .where(
                        *_event_range_conditions(
                            project_id,
                            scope=query_scope,
                            platform_codes=platform_codes,
                        )
                    )
                    .group_by(WorkCitationEvent.work_id)
                    .subquery()
                )
            # else：unavailable 无统计范围，引用类排序统一退化为 created_at
        else:
            event_statement = _eligible_event_select(
                db,
                project_id,
                policy=policy,
                start_at=period_start,
                end_at=period_end,
                platform_codes=platform_codes,
            )
            if event_statement is None:  # pragma: no cover - 未限定 work_ids
                raise AssertionError("eligible event statement unexpectedly empty")
            event_cte = event_statement.cte("work_list_eligible_events")
            event_agg = (
                select(
                    event_cte.c.work_id,
                    func.min(event_cte.c.collected_at).label("first_cited_at"),
                    func.max(event_cte.c.collected_at).label("last_cited_at"),
                    func.count(event_cte.c.work_id).label("citation_count"),
                )
                .group_by(event_cte.c.work_id)
                .subquery()
            )
    if event_agg is not None:
        if sort_by == "first_cited_at":
            sort_column = event_agg.c.first_cited_at
        elif sort_by == "last_cited_at":
            sort_column = event_agg.c.last_cited_at
        else:
            # 未引用作品 outerjoin 后计数为 NULL，统一 coalesce 为 0
            sort_column = func.coalesce(event_agg.c.citation_count, 0)
        if sort_by == "citation_count":
            # 计数无 NULL，asc 0 在前、desc 0 在后
            aggregate_order = sort_column.desc() if reverse else sort_column.asc()
        else:
            aggregate_order = (
                sort_column.desc().nullslast()
                if reverse
                else sort_column.asc().nullslast()
            )
        work_statement = (
            select(TrackedWork)
            .outerjoin(event_agg, event_agg.c.work_id == TrackedWork.id)
            .where(*conditions)
            .order_by(
                aggregate_order, TrackedWork.id.desc() if reverse else TrackedWork.id
            )
        )
    else:
        # 引用类排序无可统计范围（unavailable）或默认排序：created_at + ID tie-breaker
        work_statement = (
            select(TrackedWork)
            .where(*conditions)
            .order_by(
                TrackedWork.created_at.desc() if reverse else TrackedWork.created_at,
                TrackedWork.id.desc() if reverse else TrackedWork.id,
            )
        )
    works = list(
        db.execute(
            work_statement.offset((page - 1) * page_size).limit(page_size)
        ).scalars()
    )
    projection_read = _projection_read_enabled()
    if projection_read:
        from app.geo_monitoring.services.work_citation_projection_read import (
            load_projected_work_analytics,
            resolve_projection_coverage,
            serialize_work_projection_read,
        )

        # 一次查询当前页 WorkState；Run 水位由共享范围解析器一次性完成，禁止按作品逐行
        state_rows = db.execute(
            select(WorkCitationWorkProjectionState).where(
                WorkCitationWorkProjectionState.work_id.in_(
                    [work.id for work in works]
                )
            )
        ).scalars().all()
        state_by_work = {state.work_id: state for state in state_rows}
        coverages: dict[int, dict] = {}
        for work in works:
            coverages[work.id] = resolve_projection_coverage(
                state_by_work.get(work.id),
                period_start=period_start,
                period_end=period_end,
                query_scope=query_scope,
            )
        if query_scope.has_calculated_period:
            # 所有作品在共享区间内统一聚合：无事件作品也返回真实 0 对象
            summaries = load_projected_work_analytics(
                db,
                works,
                project_id=project_id,
                scope=query_scope,
                platform_codes=platform_codes,
            )
        else:
            summaries = {}
    else:
        summaries = _load_work_analytics(
            db,
            works,
            policy=policy,
            project_id=project_id,
            start_at=period_start,
            end_at=period_end,
            platform_codes=platform_codes,
        )
        coverages = {}
    from app.geo_monitoring.services.work_citation_projection_read import (
        matching_policy_gate_reason,
        matching_unavailable_scope,
    )

    final_reason = matching_policy_gate_reason(db, policy)
    if final_reason is not None:
        query_scope = matching_unavailable_scope(
            period_start, period_end, final_reason
        )
        summaries = {}
    scope_payload = query_scope.to_payload()
    calculated_period = scope_payload["calculated_period"]
    items: list[dict] = []
    for work in works:
        item = _serialize_work_base(work)
        if projection_read:
            item["projection"] = serialize_work_projection_read(coverages[work.id])
        # calculated_period 在一个发布周期内始终镜像顶层共享范围
        if calculated_period is not None:
            item["calculated_period"] = calculated_period
        if query_scope.has_calculated_period:
            item["citation_summary"] = summaries[work.id]
        else:
            item["citation_summary"] = None
        items.append(item)
    return WorkCitationListResult(items=items, total=total, query_scope=query_scope)


def get_work_detail(
    db: Session,
    project_id: int,
    work_id: int,
    *,
    start_at: datetime | None,
    end_at: datetime | None,
    platform_codes: list[str] | None,
    allow_partial: bool = False,
) -> dict:
    project = _get_project(db, project_id)
    work = _get_work(db, project_id, work_id)
    period_start, period_end = _resolve_period(
        project, start_at=start_at, end_at=end_at
    )
    policy = load_work_citation_match_policy(db, project_id)
    from app.geo_monitoring.services.work_citation_projection_read import (
        resolve_citation_query_scope,
        resolve_realtime_citation_query_scope,
    )

    coverage = None
    if _projection_read_enabled():
        from app.geo_monitoring.services.work_citation_projection_read import (
            load_projected_work_analytics,
            resolve_projection_coverage,
            serialize_work_projection_read,
        )

        # 解析一次共享范围：与 summary/works/趋势/证据使用同一 calculated_period
        query_scope = resolve_citation_query_scope(
            db, project_id, requested_start=period_start, requested_end=period_end
        )
        if query_scope.has_calculated_period:
            summaries = load_projected_work_analytics(
                db,
                [work],
                project_id=project_id,
                scope=query_scope,
                platform_codes=platform_codes,
            )
        else:
            summaries = {}
        state = db.execute(
            select(WorkCitationWorkProjectionState).where(
                WorkCitationWorkProjectionState.work_id == work.id
            )
        ).scalar_one_or_none()
        coverage = resolve_projection_coverage(
            state,
            period_start=period_start,
            period_end=period_end,
            query_scope=query_scope,
        )
    else:
        query_scope = resolve_realtime_citation_query_scope(
            db,
            project_id,
            period_start,
            period_end,
            policy=policy,
        )
        summaries = _load_work_analytics(
            db,
            [work],
            policy=policy,
            project_id=project_id,
            start_at=period_start,
            end_at=period_end,
            platform_codes=platform_codes,
        )
    aliases = (
        db.execute(
            select(TrackedWorkUrlAlias)
            .where(
                *_alias_conditions(project_id, work_id=work.id),
            )
            .order_by(TrackedWorkUrlAlias.id)
        )
        .scalars()
        .all()
    )
    data = _serialize_work_base(work)
    scope_payload = query_scope.to_payload()
    data["query_scope"] = scope_payload
    if coverage is not None:
        data["projection"] = serialize_work_projection_read(coverage)
    if scope_payload["calculated_period"] is not None:
        # 兼容期镜像顶层共享范围；后续大版本移除该冗余字段
        data["calculated_period"] = scope_payload["calculated_period"]
    if query_scope.has_calculated_period:
        # 详情摘要与列表口径分离：范围统计去掉 citation_count/actual_citation_count，
        # 改为全历史总/实际引用天数
        summary = dict(summaries[work.id])
        summary.pop("citation_count", None)
        summary.pop("actual_citation_count", None)
        citation_days, actual_citation_days = _load_work_citation_days(
            db,
            project_id,
            work.id,
            policy=policy,
            project_tz=ZoneInfo(project.timezone),
        )
        summary["citation_days"] = citation_days
        summary["actual_citation_days"] = actual_citation_days
        data["citation_summary"] = summary
    else:
        data["citation_summary"] = None
    data.update(
        {
            "resolved_url": work.resolved_url,
            "canonical_url": work.canonical_url,
            "check_error_code": work.check_error_code,
            "aliases": [
                {
                    "id": alias.id,
                    "alias_type": alias.alias_type,
                    "url": alias.url,
                    "normalized_url": alias.normalized_url,
                    "discovered_at": _iso(alias.discovered_at),
                }
                for alias in aliases
            ],
        }
    )
    from app.geo_monitoring.services.work_citation_projection_read import (
        matching_policy_gate_reason,
        matching_unavailable_scope,
    )

    final_reason = matching_policy_gate_reason(db, policy)
    if final_reason is not None:
        query_scope = matching_unavailable_scope(
            period_start, period_end, final_reason
        )
        data["query_scope"] = query_scope.to_payload()
        data["calculated_period"] = None
        data["citation_summary"] = None
    return data


def list_work_citations(
    db: Session,
    project_id: int,
    work_id: int,
    *,
    start_at: datetime | None,
    end_at: datetime | None,
    platform_codes: list[str] | None,
    page: int,
    page_size: int,
) -> tuple[list[dict], int | None, int | None, dict | None, dict]:
    project = _get_project(db, project_id)
    _get_work(db, project_id, work_id)
    period_start, period_end = _resolve_period(
        project, start_at=start_at, end_at=end_at
    )
    policy = load_work_citation_match_policy(db, project_id)
    from app.geo_monitoring.services.work_citation_projection_read import (
        resolve_citation_query_scope,
        resolve_realtime_citation_query_scope,
    )

    projection = None
    if _projection_read_enabled():
        from app.geo_monitoring.services.work_citation_projection_read import (
            _event_range_conditions,
            resolve_projection_coverage,
            serialize_work_projection_read,
        )

        # 解析一次共享范围：证据行与概览/列表使用同一 calculated_period
        query_scope = resolve_citation_query_scope(
            db, project_id, requested_start=period_start, requested_end=period_end
        )
        if query_scope.has_calculated_period:
            event_conditions = _event_range_conditions(
                project_id,
                scope=query_scope,
                platform_codes=platform_codes,
                work_ids=[work_id],
            )
            total = int(
                db.scalar(
                    select(func.count())
                    .select_from(WorkCitationEvent)
                    .where(*event_conditions)
                )
                or 0
            )
            actual_total = int(
                db.scalar(
                    select(func.count())
                    .select_from(WorkCitationEvent)
                    .where(
                        *event_conditions,
                        WorkCitationEvent.actual_matched_citation_count > 0,
                    )
                )
                or 0
            )
            event_rows = db.execute(
                select(WorkCitationEvent)
                .where(*event_conditions)
                .order_by(
                    WorkCitationEvent.business_at.desc(),
                    WorkCitationEvent.observation_id.desc(),
                )
                .offset((page - 1) * page_size)
                .limit(page_size)
            ).scalars().all()
        else:
            # unavailable：无实际区间，不把未知证据总数表现为 0
            total = None
            actual_total = None
            event_rows = []
        events = [
            {
                "observation_id": event.observation_id,
                "run_id": event.run_id,
                "prompt_id": event.prompt_id,
                "platform_code": event.platform_code,
                "collected_at": _iso_aware(event.source_collected_at),
                "business_at": _iso_aware(event.business_at),
                "source_collected_at": _iso_aware(event.source_collected_at),
            }
            for event in event_rows
        ]
        projection_items = True
        # 证据分页保持精确事实行；coverage 状态随分页响应携带（设计 §13.2）
        state = db.execute(
            select(WorkCitationWorkProjectionState).where(
                WorkCitationWorkProjectionState.work_id == work_id
            )
        ).scalar_one_or_none()
        coverage = resolve_projection_coverage(
            state,
            period_start=period_start,
            period_end=period_end,
            query_scope=query_scope,
        )
        projection = serialize_work_projection_read(coverage)
    else:
        query_scope = resolve_realtime_citation_query_scope(
            db,
            project_id,
            period_start,
            period_end,
            policy=policy,
        )
        event_statement = _eligible_event_select(
            db,
            project_id,
            policy=policy,
            start_at=period_start,
            end_at=period_end,
            platform_codes=platform_codes,
            work_ids=[work_id],
        )
        if event_statement is None:  # pragma: no cover - work_id 始终非空
            return [], 0, 0, None, query_scope.to_payload()
        event_subquery = event_statement.subquery()
        total = int(db.scalar(select(func.count()).select_from(event_subquery)) or 0)
        actual_total = int(
            db.scalar(
                select(func.count())
                .select_from(event_subquery)
                .where(event_subquery.c.actual_matched_citation_count > 0)
            )
            or 0
        )
        rows = db.execute(
            select(event_subquery)
            .order_by(
                event_subquery.c.collected_at.desc(),
                event_subquery.c.id.desc(),
            )
            .offset((page - 1) * page_size)
            .limit(page_size)
        ).all()
        events = [
            {
                "observation_id": int(row.id),
                "run_id": int(row.run_id),
                "prompt_id": int(row.prompt_id),
                "platform_code": str(row.platform_code),
                "collected_at": _iso(row.collected_at),
                "business_at": None,
                "source_collected_at": None,
            }
            for row in rows
        ]
        projection_items = False
    prompts = _prompt_map(db, {event["prompt_id"] for event in events})
    platforms = _platform_map(db, {event["platform_code"] for event in events})
    observation_ids = {event["observation_id"] for event in events}

    matched_by_observation: dict[int, list[dict]] = defaultdict(list)
    if observation_ids:
        matches = build_work_citation_matches(
            project_id,
            policy=policy,
            work_ids=[work_id],
            observation_ids=sorted(observation_ids),
        ).cte("citation_evidence_matches")
        citation_rows = db.execute(
            select(ObservationCitation, matches.c.matched_alias_type)
            .select_from(matches)
            .join(
                ObservationCitation,
                ObservationCitation.id == matches.c.citation_id,
            )
            .order_by(
                ObservationCitation.observation_id,
                ObservationCitation.citation_no,
                ObservationCitation.id,
            )
        ).all()
        seen_citation_ids: set[int] = set()
        for citation, matched_alias_type in citation_rows:
            if citation.id in seen_citation_ids:
                continue
            seen_citation_ids.add(citation.id)
            matched_by_observation[citation.observation_id].append(
                {
                    "citation_id": citation.id,
                    "citation_no": citation.citation_no,
                    "title": citation.title,
                    "url": citation.url,
                    "site_name": citation.site_name,
                    "quoted_text": citation.quoted_text,
                    "is_citation": bool(citation.is_citation),
                    "matched_alias_type": matched_alias_type,
                }
            )

    brands_by_observation: dict[int, list[dict]] = defaultdict(list)
    if observation_ids:
        brand_rows = db.execute(
            select(
                ObservationBrand.observation_id,
                RunBrandScope.display_name_snapshot,
                RunBrandScope.brand_role,
                RunBrandScope.brand_identity_id,
                ObservationBrand.rank_no,
                ObservationBrand.first_position,
            )
            .join(
                RunBrandScope, RunBrandScope.id == ObservationBrand.run_brand_scope_id
            )
            .where(
                ObservationBrand.observation_id.in_(observation_ids),
                ObservationBrand.is_mentioned.is_(True),
            )
            .order_by(
                ObservationBrand.observation_id,
                case((RunBrandScope.brand_role == "target", 0), else_=1),
                ObservationBrand.rank_no.asc().nulls_last(),
                ObservationBrand.first_position.asc().nulls_last(),
                RunBrandScope.display_name_snapshot,
                RunBrandScope.id,
            )
        ).all()
        for (
            observation_id,
            brand_name,
            brand_role,
            brand_identity_id,
            rank_no,
            _first_position,
        ) in brand_rows:
            brands_by_observation[int(observation_id)].append(
                {
                    "brand_identity_id": brand_identity_id,
                    "brand_name": brand_name,
                    "brand_role": brand_role,
                    "rank_no": rank_no,
                }
            )

    items = []
    for event in events:
        item = {
            "observation_id": event["observation_id"],
            "answer_id": event["observation_id"],
            "run_id": event["run_id"],
            "prompt_id": event["prompt_id"],
            "prompt_text": prompts.get(event["prompt_id"], ""),
            "platform": platforms[event["platform_code"]],
            "collected_at": event["collected_at"],
            "matched_citations": matched_by_observation.get(
                event["observation_id"], []
            ),
            "mentioned_brands": brands_by_observation.get(
                event["observation_id"], []
            ),
        }
        if projection_items:
            item["monitoring_at"] = event["business_at"]
            item["source_collected_at"] = event["source_collected_at"]
            item["is_late_arrival"] = _is_late_arrival(
                event["business_at"], event["source_collected_at"]
            )
        items.append(item)
    from app.geo_monitoring.services.work_citation_projection_read import (
        matching_policy_gate_reason,
        matching_unavailable_scope,
    )

    final_reason = matching_policy_gate_reason(db, policy)
    if final_reason is not None:
        items = []
        total = None
        actual_total = None
        query_scope = matching_unavailable_scope(
            period_start, period_end, final_reason
        )
    return items, total, actual_total, projection, query_scope.to_payload()


def get_export_citation_rows(
    db: Session,
    project_id: int,
    *,
    work_ids: list[int],
    scope: ResolvedCitationQueryScope,
    platform_codes: list[str] | None,
    max_events: int,
) -> list[dict]:
    """批量加载导出事件，查询次数不随作品数量增长；明细只取共享 scope 实际区间。"""
    _get_project(db, project_id)
    if _projection_read_enabled():
        return _get_export_citation_rows_projected(
            db,
            project_id,
            work_ids=work_ids,
            scope=scope,
            platform_codes=platform_codes,
            max_events=max_events,
        )
    policy = load_work_citation_match_policy(db, project_id)
    from app.geo_monitoring.services.work_citation_projection_read import (
        matching_policy_gate_reason,
    )

    if matching_policy_gate_reason(db, policy) is not None:
        return []
    if not scope.has_calculated_period:
        return []
    event_statement = _eligible_event_select(
        db,
        project_id,
        policy=policy,
        start_at=scope.calculated_start,
        end_at=scope.calculated_end,
        platform_codes=platform_codes,
        work_ids=work_ids,
    )
    if event_statement is None:
        return []
    event_subquery = event_statement.subquery()
    event_count = int(db.scalar(select(func.count()).select_from(event_subquery)) or 0)
    if event_count > max_events:
        raise BusinessException(
            "导出引用事件数超过上限，请缩小日期或平台范围",
            code=40945,
            status_code=409,
        )
    events = _eligible_events(
        db,
        project_id,
        policy=policy,
        start_at=scope.calculated_start,
        end_at=scope.calculated_end,
        platform_codes=platform_codes,
        work_ids=work_ids,
        limit=max_events + 1,
    )
    if len(events) > max_events:
        raise BusinessException(
            "导出引用事件数超过上限，请缩小日期或平台范围",
            code=40945,
            status_code=409,
        )
    prompts = _prompt_map(db, {event.prompt_id for event in events})
    platforms = _platform_map(db, {event.platform_code for event in events})
    event_keys = {(event.work_id, event.observation_id) for event in events}
    matches: dict[tuple[int, int], list[tuple[str, str, str, bool]]] = defaultdict(
        list
    )
    brands_by_observation: dict[int, list[str]] = defaultdict(list)
    if event_keys:
        observation_ids = {event.observation_id for event in events}
        export_matches = build_work_citation_matches(
            project_id,
            policy=policy,
            work_ids=work_ids,
            observation_ids=sorted(observation_ids),
        ).cte("export_work_citation_matches")
        rows = db.execute(
            select(
                export_matches.c.work_id,
                ObservationCitation.observation_id,
                ObservationCitation.id,
                ObservationCitation.url,
                ObservationCitation.title,
                ObservationCitation.quoted_text,
                ObservationCitation.is_citation,
            )
            .select_from(export_matches)
            .join(
                ObservationCitation,
                ObservationCitation.id == export_matches.c.citation_id,
            )
            .order_by(
                export_matches.c.work_id,
                ObservationCitation.observation_id,
                ObservationCitation.citation_no,
                ObservationCitation.id,
            )
        ).all()
        seen: set[tuple[int, int]] = set()
        for (
            work_id,
            observation_id,
            citation_id,
            url,
            title,
            quoted_text,
            is_citation,
        ) in rows:
            key = (int(work_id), int(observation_id))
            if key not in event_keys or (key, int(citation_id)) in seen:
                continue
            seen.add((key, int(citation_id)))
            matches[key].append(
                (
                    url or "",
                    title or "",
                    quoted_text or "",
                    bool(is_citation),
                )
            )
        brand_rows = db.execute(
            select(
                ObservationBrand.observation_id,
                RunBrandScope.display_name_snapshot,
            )
            .join(
                RunBrandScope,
                RunBrandScope.id == ObservationBrand.run_brand_scope_id,
            )
            .where(
                ObservationBrand.observation_id.in_(observation_ids),
                ObservationBrand.is_mentioned.is_(True),
            )
            .order_by(
                ObservationBrand.observation_id,
                case((RunBrandScope.brand_role == "target", 0), else_=1),
                ObservationBrand.rank_no.asc().nulls_last(),
                ObservationBrand.first_position.asc().nulls_last(),
                RunBrandScope.display_name_snapshot,
                RunBrandScope.id,
            )
        ).all()
        for observation_id, brand_name in brand_rows:
            brands_by_observation[int(observation_id)].append(str(brand_name))
    events.sort(key=lambda item: (item.collected_at, item.observation_id), reverse=True)
    return [
        {
            "work_id": event.work_id,
            "answer_id": event.observation_id,
            "collected_at": _iso(event.collected_at),
            "prompt_text": prompts.get(event.prompt_id, ""),
            "platform_name": platforms[event.platform_code]["base_platform_label"],
            "matched_urls": [
                item[0]
                for item in matches.get((event.work_id, event.observation_id), [])
            ],
            "quoted_texts": [
                item[2]
                for item in matches.get((event.work_id, event.observation_id), [])
            ],
            "citation_titles": [
                item[1]
                for item in matches.get((event.work_id, event.observation_id), [])
            ],
            "actual_matched_urls": [
                item[0]
                for item in matches.get((event.work_id, event.observation_id), [])
                if item[3]
            ],
            "actual_citation_titles": [
                item[1]
                for item in matches.get((event.work_id, event.observation_id), [])
                if item[3]
            ],
            "actual_quoted_texts": [
                item[2]
                for item in matches.get((event.work_id, event.observation_id), [])
                if item[3]
            ],
            "has_actual_citation": any(
                item[3]
                for item in matches.get((event.work_id, event.observation_id), [])
            ),
            "mentioned_brand_names": brands_by_observation.get(
                event.observation_id, []
            ),
        }
        for event in events
    ]


def _get_export_citation_rows_projected(
    db: Session,
    project_id: int,
    *,
    work_ids: list[int],
    scope: ResolvedCitationQueryScope,
    platform_codes: list[str] | None,
    max_events: int,
) -> list[dict]:
    """投影读路径导出明细：从事件表批量读取后回查 Citation/Brand。

    明细只取共享 scope 的实际区间；``unavailable`` 时返回空明细。
    """
    from app.geo_monitoring.models import WorkCitationEvent

    policy = load_work_citation_match_policy(db, project_id)
    from app.geo_monitoring.services.work_citation_projection_read import (
        matching_policy_gate_reason,
    )

    if matching_policy_gate_reason(db, policy) is not None:
        return []
    if not scope.has_calculated_period:
        return []
    conditions = [
        WorkCitationEvent.project_id == project_id,
        WorkCitationEvent.work_id.in_(work_ids),
        WorkCitationEvent.business_at >= scope.calculated_start,
        WorkCitationEvent.business_at < scope.calculated_end,
    ]
    if platform_codes:
        conditions.append(WorkCitationEvent.platform_code.in_(platform_codes))
    event_count = int(
        db.scalar(
            select(func.count()).select_from(WorkCitationEvent).where(*conditions)
        )
        or 0
    )
    if event_count > max_events:
        raise BusinessException(
            "导出引用事件数超过上限，请缩小日期或平台范围",
            code=40945,
            status_code=409,
        )
    event_rows = db.execute(
        select(WorkCitationEvent)
        .where(*conditions)
        .order_by(WorkCitationEvent.business_at.desc(), WorkCitationEvent.id.desc())
        .limit(max_events + 1)
    ).scalars().all()
    if len(event_rows) > max_events:
        raise BusinessException(
            "导出引用事件数超过上限，请缩小日期或平台范围",
            code=40945,
            status_code=409,
        )
    prompts = _prompt_map(db, {event.prompt_id for event in event_rows})
    platforms = _platform_map(db, {event.platform_code for event in event_rows})
    observation_ids = {event.observation_id for event in event_rows}
    # 证据按 (work_id, observation_id) 分组，避免一条回答命中多作品时串证据
    matches: dict[tuple[int, int], list[tuple[str, str, str, bool]]] = defaultdict(
        list
    )
    brands_by_observation: dict[int, list[str]] = defaultdict(list)
    if observation_ids:
        projected_matches = build_work_citation_matches(
            project_id,
            policy=policy,
            work_ids=work_ids,
            observation_ids=sorted(observation_ids),
        ).cte("projected_export_work_citation_matches")
        citation_rows = db.execute(
            select(
                projected_matches.c.work_id,
                ObservationCitation.observation_id,
                ObservationCitation.id,
                ObservationCitation.url,
                ObservationCitation.title,
                ObservationCitation.quoted_text,
                ObservationCitation.is_citation,
            )
            .select_from(projected_matches)
            .join(
                ObservationCitation,
                ObservationCitation.id == projected_matches.c.citation_id,
            )
            .order_by(
                projected_matches.c.work_id,
                ObservationCitation.observation_id,
                ObservationCitation.citation_no,
                ObservationCitation.id,
            )
        ).all()
        seen: set[tuple[int, int]] = set()
        for (
            work_id,
            observation_id,
            citation_id,
            url,
            title,
            quoted_text,
            is_citation,
        ) in citation_rows:
            key = (int(work_id), int(observation_id))
            if (key, int(citation_id)) in seen:
                continue
            seen.add((key, int(citation_id)))
            matches[key].append(
                (url or "", title or "", quoted_text or "", bool(is_citation))
            )
        brand_rows = db.execute(
            select(
                ObservationBrand.observation_id,
                RunBrandScope.display_name_snapshot,
            )
            .join(
                RunBrandScope,
                RunBrandScope.id == ObservationBrand.run_brand_scope_id,
            )
            .where(
                ObservationBrand.observation_id.in_(observation_ids),
                ObservationBrand.is_mentioned.is_(True),
            )
            .order_by(
                ObservationBrand.observation_id,
                case((RunBrandScope.brand_role == "target", 0), else_=1),
                ObservationBrand.rank_no.asc().nulls_last(),
                ObservationBrand.first_position.asc().nulls_last(),
                RunBrandScope.display_name_snapshot,
                RunBrandScope.id,
            )
        ).all()
        for observation_id, brand_name in brand_rows:
            brands_by_observation[int(observation_id)].append(str(brand_name))

    result: list[dict] = []
    for event in event_rows:
        monitoring_at = _iso_aware(event.business_at)
        source_collected_at = _iso_aware(event.source_collected_at)
        result.append(
            {
                "work_id": event.work_id,
                "answer_id": event.observation_id,
                "collected_at": source_collected_at,
                "monitoring_at": monitoring_at,
                "source_collected_at": source_collected_at,
                "is_late_arrival": _is_late_arrival(
                    monitoring_at, source_collected_at
                ),
                "prompt_text": prompts.get(event.prompt_id, ""),
                "platform_name": platforms[event.platform_code][
                    "base_platform_label"
                ],
                "matched_urls": [
                    item[0] for item in matches.get((event.work_id, event.observation_id), [])
                ],
                "quoted_texts": [
                    item[2] for item in matches.get((event.work_id, event.observation_id), [])
                ],
                "citation_titles": [
                    item[1] for item in matches.get((event.work_id, event.observation_id), [])
                ],
                "actual_matched_urls": [
                    item[0]
                    for item in matches.get((event.work_id, event.observation_id), [])
                    if item[3]
                ],
                "actual_citation_titles": [
                    item[1]
                    for item in matches.get((event.work_id, event.observation_id), [])
                    if item[3]
                ],
                "actual_quoted_texts": [
                    item[2]
                    for item in matches.get((event.work_id, event.observation_id), [])
                    if item[3]
                ],
                "has_actual_citation": any(
                    item[3]
                    for item in matches.get((event.work_id, event.observation_id), [])
                ),
                "mentioned_brand_names": brands_by_observation.get(
                    event.observation_id, []
                ),
            }
        )
    return result


def delete_work(db: Session, project_id: int, work_id: int) -> None:
    _get_project(db, project_id)
    runtime_settings = get_settings()
    projection_trigger = (
        runtime_settings.WORK_CITATION_TRACKING_ENABLED
        and runtime_settings.WORK_CITATION_PROJECTION_ENABLED
    )
    # 库存变化先锁项目匹配控制行，再锁作品行（与导入/URL 修改保持同一锁序）。
    from app.geo_monitoring.services.work_citation_projection_state import (
        lock_project_matching_state,
        matching_control_needed,
    )

    if projection_trigger and matching_control_needed(db, project_id):
        lock_project_matching_state(db, project_id)
    # 先在作品行锁下软删除并创建更高代 purge（设计 §7.3），避免并发 Actor
    # 在软删除与 purge 排期之间用旧代结果覆盖事件。
    work = _get_work(db, project_id, work_id, for_update=True)
    group_key = None
    group_affected = False
    if (
        projection_trigger
        and work.title_match_value is not None
        and is_xhs_domain(work.normalized_domain)
    ):
        group_key = (work.tenant_id, work.title_match_value)
        group_affected = _other_xhs_group_member_exists(
            db,
            project_id=project_id,
            tenant_id=work.tenant_id,
            title_value=work.title_match_value,
            exclude_work_ids={work.id},
        )
    deleted_at = now_store()
    work.is_deleted = True
    work.deleted_at = deleted_at
    stamp_updated_by(work)
    aliases = (
        db.execute(
            select(TrackedWorkUrlAlias).where(
                *_alias_conditions(project_id, work_id=work.id),
            )
        )
        .scalars()
        .all()
    )
    for alias in aliases:
        alias.is_deleted = True
        alias.deleted_at = deleted_at
        stamp_updated_by(alias)
    if group_key is not None and group_affected:
        # 删除同组成员后，剩余唯一作品必须重新获得符合规则的历史引用。
        _register_matching_group_change(db, project_id, [group_key])
    if projection_trigger:
        # 与软删除共用事务写入新一代 purge 请求，避免「删除已提交但清理未排期」；
        # 旧直接 purge Actor 已由 generation + token 的 Work Actor 取代。
        # 删除清理按设计 §10.2 归入 P2（与别名变化同级），不占用 P1 导入配额。
        from app.geo_monitoring.services.work_citation_projection_state import (
            request_work_projection,
        )

        request_work_projection(
            db,
            work,
            reason="delete",
            operation="purge",
            priority=2,
        )
    db.commit()
    if projection_trigger:
        # 数据已提交后即时补位；异常只记日志，由 scheduler 扫描兜底。
        from app.geo_monitoring.services.work_citation_projection_dispatch import (
            kick_work_citation_projection_dispatch,
        )

        try:
            kick_work_citation_projection_dispatch()
        except Exception:
            logger.exception("failed to kick work citation projection dispatch")


def retry_work_projection(db: Session, project_id: int, work_id: int) -> dict:
    """作品投影幂等重试（设计 §13.3）。

    先做项目/租户校验并 ``FOR UPDATE`` 锁定作品行，再写更高代
    ``manual_retry``(P2) 请求；数据提交后 kick 即时补位（失败只记日志，
    由 scheduler 扫描兜底）。运行中重复调用只合并为更高一代请求，不直接
    启动第二个有效 Actor；响应为作品投影读状态（新一代尚未执行）。
    """
    _get_project(db, project_id)
    work = _get_work(db, project_id, work_id, for_update=True)
    runtime_settings = get_settings()
    projection_trigger = (
        runtime_settings.WORK_CITATION_TRACKING_ENABLED
        and runtime_settings.WORK_CITATION_PROJECTION_ENABLED
    )
    if not projection_trigger:
        raise BusinessException("作品引用投影未启用", code=40400)
    from app.geo_monitoring.services.work_citation_projection_state import (
        request_work_projection,
    )

    state = request_work_projection(
        db,
        work,
        reason="manual_retry",
        operation="rebuild",
        priority=2,
    )
    result = _serialize_retried_work_projection(state)
    db.commit()
    # 数据已提交后即时补位；异常只记日志，由 scheduler 扫描兜底。
    from app.geo_monitoring.services.work_citation_projection_dispatch import (
        kick_work_citation_projection_dispatch,
    )

    try:
        kick_work_citation_projection_dispatch()
    except Exception:
        logger.exception("failed to kick work citation projection dispatch after retry")
    return result


def _serialize_retried_work_projection(state: WorkCitationWorkProjectionState) -> dict:
    """重试后的投影读状态：新一代已挂起，旧快照（如有）仍可读但不标记当前/完整。"""
    has_snapshot = state.completed_generation > 0
    return {
        "status": "stale" if has_snapshot else "processing",
        "operation": state.operation,
        "has_snapshot": has_snapshot,
        "is_current": False,
        "is_complete": False,
        "window_start_at": _iso_aware(state.window_start_at),
        "coverage_start_at": (
            _iso_aware(state.coverage_start_at)
            if has_snapshot and state.coverage_start_at is not None
            else None
        ),
        "coverage_through_at": None,
        "requested_at": _iso_aware(state.requested_at),
        "completed_at": _iso_aware(state.completed_at),
        "projected_event_count": (
            state.projected_event_count if has_snapshot else None
        ),
        "error_code": None,
    }


def get_work_citation_trend(
    db: Session,
    project_id: int,
    work_id: int,
    *,
    start_at: datetime | None,
    end_at: datetime | None,
    platform_codes: list[str] | None,
) -> dict:
    """每作品按日引用趋势：事件表按 business_at 精确计算，日桶按项目时区补齐零值。"""
    project = _get_project(db, project_id)
    _get_work(db, project_id, work_id)
    if not _projection_read_enabled():
        # 趋势是投影读模型专用接口；读开关关闭时不得直接读投影表
        raise BusinessException("作品引用投影读取未启用", code=40400)
    period_start, period_end = _resolve_period(
        project, start_at=start_at, end_at=end_at
    )
    policy = load_work_citation_match_policy(db, project_id)
    from app.geo_monitoring.services.work_citation_projection_read import (
        _event_range_conditions,
        resolve_citation_query_scope,
        resolve_projection_coverage,
        serialize_work_projection_read,
    )

    # 解析一次共享范围：趋势只对实际区间补零，不生成请求尾部未投影日期桶
    query_scope = resolve_citation_query_scope(
        db, project_id, requested_start=period_start, requested_end=period_end
    )
    project_tz = ZoneInfo(project.timezone)
    if query_scope.has_calculated_period:
        start_aware = query_scope.calculated_start.astimezone(project_tz)
        end_aware = query_scope.calculated_end.astimezone(project_tz)

        # 事件表按 business_at 精确筛选（任意小时边界不截断成自然日），按 stat_date 分桶
        event_conditions = _event_range_conditions(
            project_id,
            scope=query_scope,
            platform_codes=platform_codes,
            work_ids=[work_id],
        )
        actual_event = WorkCitationEvent.actual_matched_citation_count > 0
        aggregate_rows = db.execute(
            select(
                WorkCitationEvent.stat_date,
                func.count(WorkCitationEvent.id).label("citation_count"),
                func.count(func.distinct(WorkCitationEvent.prompt_id)).label(
                    "citing_prompt_count"
                ),
                func.sum(WorkCitationEvent.matched_citation_count).label(
                    "matched_citation_count"
                ),
                func.sum(case((actual_event, 1), else_=0)).label(
                    "actual_citation_count"
                ),
                func.count(
                    func.distinct(
                        case((actual_event, WorkCitationEvent.prompt_id))
                    )
                ).label("actual_citing_prompt_count"),
                func.sum(WorkCitationEvent.actual_matched_citation_count).label(
                    "actual_matched_citation_count"
                ),
            )
            .where(*event_conditions)
            .group_by(WorkCitationEvent.stat_date)
        ).all()
        by_date = {
            row.stat_date: {
                "citation_count": int(row.citation_count or 0),
                "citing_prompt_count": int(row.citing_prompt_count or 0),
                "matched_citation_count": int(row.matched_citation_count or 0),
                "actual_citation_count": int(row.actual_citation_count or 0),
                "actual_citing_prompt_count": int(
                    row.actual_citing_prompt_count or 0
                ),
                "actual_matched_citation_count": int(
                    row.actual_matched_citation_count or 0
                ),
            }
            for row in aggregate_rows
        }

        # 按项目时区补齐「与实际区间相交」的零值日期；首尾非完整日也纳入对应自然日桶
        items: list[dict] = []
        cursor = start_aware.date()
        while True:
            day_start = datetime.combine(cursor, time.min, tzinfo=project_tz)
            if day_start >= end_aware:
                break
            daily = by_date.get(cursor, {})
            items.append(
                {
                    "date": cursor.isoformat(),
                    "citation_count": daily.get("citation_count", 0),
                    "citing_prompt_count": daily.get("citing_prompt_count", 0),
                    "matched_citation_count": daily.get("matched_citation_count", 0),
                    "actual_citation_count": daily.get(
                        "actual_citation_count", 0
                    ),
                    "actual_citing_prompt_count": daily.get(
                        "actual_citing_prompt_count", 0
                    ),
                    "actual_matched_citation_count": daily.get(
                        "actual_matched_citation_count", 0
                    ),
                }
            )
            cursor = cursor + timedelta(days=1)
    else:
        # unavailable：不生成全 0 日期桶
        items = []

    state = db.execute(
        select(WorkCitationWorkProjectionState).where(
            WorkCitationWorkProjectionState.work_id == work_id
        )
    ).scalar_one_or_none()
    from app.geo_monitoring.services.work_citation_projection_read import (
        matching_policy_gate_reason,
        matching_unavailable_scope,
    )

    final_reason = matching_policy_gate_reason(db, policy)
    if final_reason is not None:
        query_scope = matching_unavailable_scope(
            period_start, period_end, final_reason
        )
        items = []
    coverage = resolve_projection_coverage(
        state,
        period_start=period_start,
        period_end=period_end,
        query_scope=query_scope,
    )
    return {
        "work_id": work_id,
        "period": {"start_at": _iso(period_start), "end_at": _iso(period_end)},
        "timezone": project.timezone,
        "projection": serialize_work_projection_read(coverage),
        "items": items,
        "query_scope": query_scope.to_payload(),
    }
