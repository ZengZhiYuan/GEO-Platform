"""项目概览与删除检查服务。"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.geo_monitoring.models import (
    AIPlatform,
    Brand,
    BrandAlias,
    MonitorProject,
    MonitorRun,
    MonitorSchedule,
    Prompt,
    PromptSet,
)
from app.geo_monitoring.repositories import projects as project_repo
from app.geo_monitoring.reports.storage import GeoReport
from app.geo_monitoring.schemas import (
    ProjectDeleteCheckRead,
    ProjectOptionRead,
    ProjectOverviewBadgeRead,
    ProjectOverviewCompetitorRead,
    ProjectOverviewItemRead,
    ProjectOverviewLatestRunRead,
    ProjectOverviewPlatformEndpointRead,
)
from app.geo_monitoring.services.metadata import (
    _resolve_base_platform,
    serialize_platform_endpoint_summary,
)
from app.geo_monitoring.services.projects import get_project
from app.geo_monitoring.services.tenant_access import list_tenant_filter

_MAX_BRAND_WORDS = 10
_MAX_COMPETITORS = 10


def _build_platform_base_map(db: Session) -> dict[str, str]:
    platforms = list(
        db.execute(
            select(AIPlatform).where(AIPlatform.is_deleted.is_(False))
        )
        .scalars()
        .all()
    )
    return {
        platform.platform_code: _resolve_base_platform(platform)
        for platform in platforms
    }


def _count_unique_base_platforms(
    platform_codes: list[str],
    base_map: dict[str, str],
) -> int:
    bases = {
        base_map.get(code, code)
        for code in platform_codes
        if code
    }
    return len(bases)


def _load_target_brands(db: Session, project_ids: list[int]) -> dict[int, Brand]:
    if not project_ids:
        return {}
    rows = list(
        db.execute(
            select(Brand).where(
                Brand.project_id.in_(project_ids),
                Brand.brand_type == "target",
                Brand.is_deleted.is_(False),
            )
        )
        .scalars()
        .all()
    )
    return {row.project_id: row for row in rows}


def _load_competitor_counts(db: Session, project_ids: list[int]) -> dict[int, int]:
    if not project_ids:
        return {}
    rows = db.execute(
        select(Brand.project_id, func.count())
        .where(
            Brand.project_id.in_(project_ids),
            Brand.brand_type == "competitor",
            Brand.status == "active",
            Brand.is_deleted.is_(False),
        )
        .group_by(Brand.project_id)
    ).all()
    return {project_id: count for project_id, count in rows}


def _load_brand_words(
    db: Session,
    target_brands: dict[int, Brand],
) -> dict[int, list[str]]:
    brand_ids = [brand.id for brand in target_brands.values()]
    if not brand_ids:
        return {}
    rows = list(
        db.execute(
            select(BrandAlias)
            .where(
                BrandAlias.brand_id.in_(brand_ids),
                BrandAlias.is_deleted.is_(False),
                BrandAlias.enabled.is_(True),
            )
            .order_by(BrandAlias.brand_id, BrandAlias.id)
        )
        .scalars()
        .all()
    )
    brand_to_project = {
        brand.id: project_id for project_id, brand in target_brands.items()
    }
    project_words: dict[int, list[str]] = {}
    for alias in rows:
        project_id = brand_to_project.get(alias.brand_id)
        if project_id is None:
            continue
        words = project_words.setdefault(project_id, [])
        if len(words) < _MAX_BRAND_WORDS:
            words.append(alias.alias_name)
    return project_words


def _load_competitors(db: Session, project_ids: list[int]) -> dict[int, list[Brand]]:
    if not project_ids:
        return {}
    rows = list(
        db.execute(
            select(Brand)
            .where(
                Brand.project_id.in_(project_ids),
                Brand.brand_type == "competitor",
                Brand.status == "active",
                Brand.is_deleted.is_(False),
            )
            .order_by(Brand.project_id, Brand.id)
        )
        .scalars()
        .all()
    )
    project_competitors: dict[int, list[Brand]] = {}
    for brand in rows:
        competitors = project_competitors.setdefault(brand.project_id, [])
        if len(competitors) < _MAX_COMPETITORS:
            competitors.append(brand)
    return project_competitors


def _build_platform_lookup(db: Session) -> dict[str, AIPlatform]:
    platforms = list(
        db.execute(
            select(AIPlatform).where(AIPlatform.is_deleted.is_(False))
        )
        .scalars()
        .all()
    )
    return {platform.platform_code: platform for platform in platforms}


def _resolve_platform_endpoints(
    platform_codes: list[str],
    platform_lookup: dict[str, AIPlatform],
) -> list[ProjectOverviewPlatformEndpointRead]:
    endpoints: list[ProjectOverviewPlatformEndpointRead] = []
    for code in platform_codes:
        platform = platform_lookup.get(code)
        if platform is None:
            continue
        payload = serialize_platform_endpoint_summary(platform)
        endpoints.append(ProjectOverviewPlatformEndpointRead(**payload))
    return endpoints


def _build_homepage_badges(project: MonitorProject) -> list[ProjectOverviewBadgeRead]:
    if project.monitoring_paused:
        return [ProjectOverviewBadgeRead(code="paused", label="已暂停")]
    return [ProjectOverviewBadgeRead(code="monitoring", label="监测中")]


def _build_citation_tracking_badge(run: MonitorRun) -> ProjectOverviewBadgeRead:
    result_json = run.result_json if isinstance(run.result_json, dict) else {}
    tracking_result = result_json.get("citation_tracking")
    if not isinstance(tracking_result, dict):
        tracking_result = {}

    tracking_status = run.citation_tracking_status
    if tracking_status == "pending":
        if tracking_result.get("dispatch_state") in {"dispatching", "queued"}:
            return ProjectOverviewBadgeRead(code="waiting", label="等待追踪")
        return ProjectOverviewBadgeRead(code="not_started", label="未开始追踪")
    if tracking_status == "running":
        return ProjectOverviewBadgeRead(code="running", label="追踪中")
    if tracking_status == "completed":
        tracked_work_count = tracking_result.get("tracked_work_count")
        if (
            isinstance(tracked_work_count, int)
            and not isinstance(tracked_work_count, bool)
            and tracked_work_count == 0
        ):
            return ProjectOverviewBadgeRead(
                code="completed_no_works",
                label="追踪完成·未配置作品",
            )
        return ProjectOverviewBadgeRead(code="completed", label="追踪完成")
    if tracking_status == "failed":
        return ProjectOverviewBadgeRead(code="failed", label="追踪失败")
    if tracking_status == "skipped":
        return ProjectOverviewBadgeRead(code="skipped", label="已跳过追踪")
    return ProjectOverviewBadgeRead(code="not_started", label="未开始追踪")


def _resolve_last_updated_at(
    project: MonitorProject,
    latest_completed_at: datetime | None,
) -> datetime:
    if latest_completed_at is not None:
        return latest_completed_at
    return project.updated_at


def _load_latest_completed_at(
    db: Session,
    project_ids: list[int],
) -> dict[int, datetime]:
    if not project_ids:
        return {}
    rows = db.execute(
        select(MonitorRun.project_id, func.max(MonitorRun.completed_at))
        .where(
            MonitorRun.project_id.in_(project_ids),
            MonitorRun.is_deleted.is_(False),
            MonitorRun.completed_at.is_not(None),
        )
        .group_by(MonitorRun.project_id)
    ).all()
    return {
        project_id: completed_at
        for project_id, completed_at in rows
        if completed_at is not None
    }


def _load_brand_word_counts(
    db: Session,
    target_brands: dict[int, Brand],
) -> dict[int, int]:
    brand_ids = [brand.id for brand in target_brands.values()]
    if not brand_ids:
        return {}
    rows = db.execute(
        select(BrandAlias.brand_id, func.count())
        .where(
            BrandAlias.brand_id.in_(brand_ids),
            BrandAlias.is_deleted.is_(False),
            BrandAlias.enabled.is_(True),
        )
        .group_by(BrandAlias.brand_id)
    ).all()
    alias_counts = {brand_id: count for brand_id, count in rows}
    project_counts: dict[int, int] = {}
    for project_id, brand in target_brands.items():
        project_counts[project_id] = alias_counts.get(brand.id, 0)
    return project_counts


def _load_question_counts(db: Session, project_ids: list[int]) -> dict[int, int]:
    if not project_ids:
        return {}
    active_sets = list(
        db.execute(
            select(PromptSet).where(
                PromptSet.project_id.in_(project_ids),
                PromptSet.status == "active",
                PromptSet.is_deleted.is_(False),
            )
        )
        .scalars()
        .all()
    )
    if not active_sets:
        return {}
    prompt_set_ids = [item.id for item in active_sets]
    rows = db.execute(
        select(Prompt.prompt_set_id, func.count())
        .where(
            Prompt.prompt_set_id.in_(prompt_set_ids),
            Prompt.is_deleted.is_(False),
            Prompt.enabled.is_(True),
        )
        .group_by(Prompt.prompt_set_id)
    ).all()
    counts_by_set = {prompt_set_id: count for prompt_set_id, count in rows}
    project_counts: dict[int, int] = {}
    for prompt_set in active_sets:
        project_counts[prompt_set.project_id] = counts_by_set.get(prompt_set.id, 0)
    return project_counts


def _load_latest_runs(db: Session, project_ids: list[int]) -> dict[int, MonitorRun]:
    if not project_ids:
        return {}
    latest_ids = [
        run_id
        for (run_id,) in db.execute(
            select(func.max(MonitorRun.id))
            .where(
                MonitorRun.project_id.in_(project_ids),
                MonitorRun.is_deleted.is_(False),
            )
            .group_by(MonitorRun.project_id)
        ).all()
        if run_id is not None
    ]
    if not latest_ids:
        return {}
    rows = list(
        db.execute(select(MonitorRun).where(MonitorRun.id.in_(latest_ids)))
        .scalars()
        .all()
    )
    return {run.project_id: run for run in rows}


def list_project_options(db: Session) -> list[ProjectOptionRead]:
    items = project_repo.list_all_projects(db, tenant_id=list_tenant_filter())
    return [
        ProjectOptionRead(
            id=project.id,
            project_name=project.project_name,
            status=project.status,
            monitoring_paused=project.monitoring_paused,
        )
        for project in items
    ]


def list_project_overview(
    db: Session,
    *,
    page: int,
    page_size: int,
    project_name: str | None = None,
    status: str | None = None,
) -> tuple[list[ProjectOverviewItemRead], int]:
    projects, total = project_repo.list_projects(
        db,
        page=page,
        page_size=page_size,
        project_name=project_name,
        status=status,
        tenant_id=list_tenant_filter(),
    )
    if not projects:
        return [], total

    project_ids = [project.id for project in projects]
    base_map = _build_platform_base_map(db)
    platform_lookup = _build_platform_lookup(db)
    target_brands = _load_target_brands(db, project_ids)
    competitor_counts = _load_competitor_counts(db, project_ids)
    competitors_by_project = _load_competitors(db, project_ids)
    brand_words_by_project = _load_brand_words(db, target_brands)
    brand_word_counts = _load_brand_word_counts(db, target_brands)
    question_counts = _load_question_counts(db, project_ids)
    latest_runs = _load_latest_runs(db, project_ids)
    latest_completed_at = _load_latest_completed_at(db, project_ids)

    items: list[ProjectOverviewItemRead] = []
    for project in projects:
        selected_codes = list(project.default_platform_codes or [])
        latest_run = latest_runs.get(project.id)
        target_brand = target_brands.get(project.id)
        items.append(
            ProjectOverviewItemRead(
                id=project.id,
                project_name=project.project_name,
                industry=project.industry,
                status=project.status,
                monitoring_paused=project.monitoring_paused,
                target_brand_name=target_brand.brand_name if target_brand else None,
                brand_word_count=brand_word_counts.get(project.id, 0),
                brand_words=brand_words_by_project.get(project.id, []),
                competitor_count=competitor_counts.get(project.id, 0),
                competitors=[
                    ProjectOverviewCompetitorRead(
                        brand_id=brand.id,
                        brand_name=brand.brand_name,
                    )
                    for brand in competitors_by_project.get(project.id, [])
                ],
                question_count=question_counts.get(project.id, 0),
                platform_count=_count_unique_base_platforms(selected_codes, base_map),
                endpoint_count=len(selected_codes),
                selected_platform_codes=selected_codes,
                platform_endpoints=_resolve_platform_endpoints(
                    selected_codes,
                    platform_lookup,
                ),
                homepage_badges=_build_homepage_badges(project),
                latest_run=(
                    ProjectOverviewLatestRunRead(
                        run_id=latest_run.id,
                        run_no=latest_run.run_no,
                        status=latest_run.status,
                        collection_status=latest_run.collection_status,
                        analysis_status=latest_run.analysis_status,
                        citation_tracking_badge=_build_citation_tracking_badge(
                            latest_run
                        ),
                        completed_at=latest_run.completed_at,
                    )
                    if latest_run is not None
                    else None
                ),
                last_updated_at=_resolve_last_updated_at(
                    project,
                    latest_completed_at.get(project.id),
                ),
                updated_at=project.updated_at,
            )
        )
    return items, total


def get_delete_check(db: Session, project_id: int) -> ProjectDeleteCheckRead:
    get_project(db, project_id)
    run_count = db.scalar(
        select(func.count())
        .select_from(MonitorRun)
        .where(
            MonitorRun.project_id == project_id,
            MonitorRun.is_deleted.is_(False),
        )
    ) or 0
    report_count = db.scalar(
        select(func.count())
        .select_from(GeoReport)
        .where(
            GeoReport.project_id == project_id,
            GeoReport.is_deleted.is_(False),
        )
    ) or 0
    schedule_count = db.scalar(
        select(func.count())
        .select_from(MonitorSchedule)
        .where(
            MonitorSchedule.project_id == project_id,
            MonitorSchedule.is_deleted.is_(False),
        )
    ) or 0

    blocking_reasons: list[str] = []

    return ProjectDeleteCheckRead(
        project_id=project_id,
        run_count=run_count,
        report_count=report_count,
        schedule_count=schedule_count,
        can_delete=True,
        blocking_reasons=blocking_reasons,
    )
