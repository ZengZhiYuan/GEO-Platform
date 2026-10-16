"""监测项目服务。"""

from enum import StrEnum

from sqlalchemy.orm import Session

from app.core.exceptions import BusinessException
from app.core.timezone import now_store
from app.geo_monitoring.models import MonitorProject
from app.geo_monitoring.repositories import projects as project_repo
from app.geo_monitoring.services.tenant_access import (
    ensure_tenant_access,
    list_tenant_filter,
    stamp_tenant_fields,
    stamp_updated_by,
)
from app.geo_monitoring.schemas import (
    MonitorSetupSave,
    ProjectOrderRead,
    ProjectOrdersUpdate,
    ProjectOrdersUpdateRead,
    ProjectOut,
    ProjectSetupCreate,
    ProjectSetupOut,
    ProjectUpdate,
    RunCreate,
)


# 按 ID 查询监测项目，不存在则抛业务异常
def get_project(db: Session, project_id: int) -> MonitorProject:
    project = project_repo.get_by_id(db, project_id)
    if project is None:
        raise BusinessException(message="监测项目不存在", code=40400)
    ensure_tenant_access(project.tenant_id, resource_label="监测项目")
    return project


# 校验项目存在且处于 active 状态
def require_active_project(db: Session, project_id: int) -> MonitorProject:
    project = get_project(db, project_id)
    if project.status != "active":
        raise BusinessException(message="监测项目未启用", code=40001)
    return project


# 校验项目监测未暂停
def require_monitoring_not_paused(project: MonitorProject) -> None:
    if project.monitoring_paused:
        raise BusinessException(message="项目监测已暂停，无法启动新的监测运行", code=40054)


# 分页列出监测项目
def list_projects(
    db: Session,
    *,
    page: int,
    page_size: int,
    project_name: str | None = None,
    status: str | None = None,
) -> tuple[list[MonitorProject], int]:
    return project_repo.list_projects(
        db,
        page=page,
        page_size=page_size,
        project_name=project_name,
        status=status,
        tenant_id=list_tenant_filter(),
    )


def _validate_run_after_create_preconditions(
    monitor_setup: MonitorSetupSave,
) -> None:
    if not monitor_setup.ai_questions:
        raise BusinessException(
            message="创建后运行需要至少一个监测问题",
            code=40901,
            status_code=409,
        )


# 一步创建项目并保存监测设置，失败时不留下半成品项目
def setup_project(db: Session, payload: ProjectSetupCreate) -> ProjectSetupOut:
    from app.geo_monitoring.services import monitor_setup as monitor_setup_service
    from app.geo_monitoring.services import runs as run_service
    from app.geo_monitoring.schemas import MonitorRunOut

    # 新项目序号取当前可见项目最大值 +1；空表首个项目从 1 开始。
    # 展示按序号降序，因此最大值 +1 同时保证新项目排在最前。
    max_sort_order = project_repo.get_max_sort_order(
        db, tenant_id=list_tenant_filter()
    )
    project = MonitorProject(
        **payload.project.model_dump(),
        status="active",
        sort_order=1 if max_sort_order is None else max_sort_order + 1,
    )
    stamp_tenant_fields(project)
    try:
        project_repo.add(db, project)
        db.flush()
        # 创建后运行的前置问题校验先于配置持久化：空问题直接 40901，
        # 不进入会因"首次保存必须提供有效问题"被拒绝的 persist 流程。
        if payload.run_after_create and not payload.monitor_setup.ai_questions:
            raise BusinessException(
                message="创建后运行需要至少一个监测问题",
                code=40901,
                status_code=409,
            )
        monitor_setup_service.persist_monitor_setup(
            db, project, payload.monitor_setup
        )
        if payload.run_after_create:
            _validate_run_after_create_preconditions(payload.monitor_setup)
        if payload.run_after_create:
            db.flush()
            run_service.prepare_run_create(
                db, RunCreate(project_id=project.id)
            )
        db.commit()
        db.refresh(project)
    except BusinessException:
        db.rollback()
        raise
    except Exception:
        db.rollback()
        raise

    monitor_setup = monitor_setup_service.get_monitor_setup(db, project.id)
    run_out: MonitorRunOut | None = None
    if payload.run_after_create:
        run = run_service.create_run(
            db, RunCreate(project_id=project.id)
        )
        run_out = MonitorRunOut.model_validate(run)

    return ProjectSetupOut(
        project=ProjectOut.model_validate(project),
        monitor_setup=monitor_setup,
        run=run_out,
    )


# 更新监测项目字段
def update_project(
    db: Session, project_id: int, payload: ProjectUpdate
) -> MonitorProject:
    project = get_project(db, project_id)
    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(project, field, value.value if isinstance(value, StrEnum) else value)
    db.commit()
    db.refresh(project)
    return project


# 批量更新项目展示序号：先整体校验可见性，再同事务写入，任一项不可见则整批不落库
def update_project_orders(
    db: Session, payload: ProjectOrdersUpdate
) -> ProjectOrdersUpdateRead:
    project_ids = [item.project_id for item in payload.items]
    visible = {
        project.id: project
        for project in project_repo.list_visible_by_ids(
            db, project_ids, tenant_id=list_tenant_filter()
        )
    }
    missing = [project_id for project_id in project_ids if project_id not in visible]
    if missing:
        raise BusinessException(
            message=f"监测项目不存在: {', '.join(str(item) for item in missing)}",
            code=40400,
        )

    try:
        for item in payload.items:
            project = visible[item.project_id]
            project.sort_order = item.sort_order
            stamp_updated_by(project)
        db.commit()
    except Exception:
        db.rollback()
        raise

    return ProjectOrdersUpdateRead(
        updated_count=len(payload.items),
        items=[
            ProjectOrderRead(
                project_id=item.project_id,
                sort_order=item.sort_order,
            )
            # 与列表接口同一展示顺序：序号降序，同序号按 project_id 倒序兜底
            for item in sorted(
                payload.items, key=lambda item: (-item.sort_order, -item.project_id)
            )
        ],
    )


# 软删除项目：先取消未终态运行，再同事务级联软删除运行与调度
def delete_project(db: Session, project_id: int) -> None:
    from app.geo_monitoring.services import collection as collection_service
    from app.geo_monitoring.services import runs as run_service

    project = get_project(db, project_id)
    now = now_store()
    stop_jobs: list[tuple[int, dict[str, list[str | None]]]] = []
    try:
        stop_jobs = run_service.cancel_active_runs_for_project(
            db, project_id, now=now
        )
        project_repo.soft_delete_runs_by_project(db, project_id, deleted_at=now)
        project_repo.soft_delete_schedules_by_project(
            db, project_id, deleted_at=now
        )
        project.is_deleted = True
        project.deleted_at = now
        db.commit()
    except Exception:
        db.rollback()
        raise

    for run_id, stop_targets in stop_jobs:
        collection_service.schedule_molizhishu_provider_stop(run_id, stop_targets)


# 暂停项目监测：不影响历史数据，仅阻止调度与新运行
def pause_project(db: Session, project_id: int) -> MonitorProject:
    project = get_project(db, project_id)
    project.monitoring_paused = True
    db.commit()
    db.refresh(project)
    return project


# 恢复项目监测
def resume_project(db: Session, project_id: int) -> MonitorProject:
    project = get_project(db, project_id)
    project.monitoring_paused = False
    db.commit()
    db.refresh(project)
    return project
