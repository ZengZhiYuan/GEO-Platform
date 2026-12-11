"""周报运营复盘输入：授权读取与追加修订。

写入路径在项目行锁内完成：先按提交键核对规范化内容 hash（同键同内容返回原
修订），再比较 ``base_revision`` 并追加；数据库唯一约束作为并发兜底。所有引用
ID 批量按项目归属校验，错误响应只携带字段名，不返回其他项目或资源元数据。
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.exceptions import BusinessException
from app.core.security import get_current_auth
from app.core.timezone import from_store, now_store, to_store
from app.geo_monitoring.models import (
    CoreKeyword,
    MonitorRun,
    Prompt,
    PromptSet,
    TrackedWork,
)
from app.geo_monitoring.observation_models import (
    CURRENT_FACT_SCHEMA_VERSION,
    Observation,
)
from app.geo_monitoring.reports.period import (
    compute_previous_period,
    is_natural_period,
)
from app.geo_monitoring.reports.report_source_optimization import canonical_json_hash
from app.geo_monitoring.services.project_configuration import (
    lock_project_configuration,
)
from app.geo_monitoring.services.tenant_access import ensure_project_tenant_access
from app.geo_monitoring.weekly_report_input_models import (
    WEEKLY_REPORT_INPUT_SCHEMA_VERSION,
    WeeklyReportInput,
)
from app.geo_monitoring.weekly_report_input_schemas import (
    WeeklyReportInputSubmit,
)

_WEEKLY_INPUT_INVALID_CODE = 40066
_WEEKLY_INPUT_NOT_FOUND_CODE = 40421
_WEEKLY_INPUT_REVISION_CONFLICT_CODE = 40926
_WEEKLY_INPUT_SUBMISSION_CONFLICT_CODE = 40927

_TERMINAL_ANALYSIS = frozenset({"completed", "partial_success"})
_ELIGIBLE_FACT_SCHEMA_VERSION = CURRENT_FACT_SCHEMA_VERSION


def _invalid(message: str, *, field: str | None = None) -> BusinessException:
    return BusinessException(
        message=message,
        code=_WEEKLY_INPUT_INVALID_CODE,
        data={"field": field} if field else None,
    )


def _not_found() -> BusinessException:
    return BusinessException(
        message="周报运营输入不存在",
        code=_WEEKLY_INPUT_NOT_FOUND_CODE,
        status_code=404,
    )


def _revision_conflict() -> BusinessException:
    return BusinessException(
        message="周报运营输入修订冲突，请重新读取最新修订",
        code=_WEEKLY_INPUT_REVISION_CONFLICT_CODE,
        status_code=409,
    )


def _submission_conflict() -> BusinessException:
    return BusinessException(
        message="同一提交键已用于其他内容",
        code=_WEEKLY_INPUT_SUBMISSION_CONFLICT_CODE,
        status_code=409,
    )


def _validate_period(period_start: datetime, period_end: datetime) -> None:
    if period_start >= period_end:
        raise _invalid("周期开始必须早于结束", field="period")
    try:
        natural = is_natural_period("weekly", period_start, period_end)
    except Exception:  # noqa: BLE001 - 非法时区/边界统一按输入错误处理
        natural = False
    if not natural:
        raise _invalid("周报运营输入周期必须为自然周", field="period")


def is_valid_weekly_input_period(period_start: datetime, period_end: datetime) -> bool:
    if period_start >= period_end:
        return False
    try:
        return is_natural_period("weekly", period_start, period_end)
    except Exception:  # noqa: BLE001
        return False


def _canonical_payload_hash(request: WeeklyReportInputSubmit) -> str:
    return canonical_json_hash(
        {
            "schema_version": WEEKLY_REPORT_INPUT_SCHEMA_VERSION,
            "payload": request.payload.model_dump(mode="json"),
        }
    )


def get_weekly_report_input(
    db: Session,
    project_id: int,
    period_start: datetime,
    period_end: datetime,
    revision_no: int | None = None,
) -> WeeklyReportInput | None:
    """按精确周期读取最新或指定修订；项目访问校验先于任何查询。"""
    ensure_project_tenant_access(db, project_id)
    _validate_period(period_start, period_end)
    conditions = [
        WeeklyReportInput.project_id == project_id,
        WeeklyReportInput.period_start == period_start,
        WeeklyReportInput.period_end == period_end,
    ]
    if revision_no is not None:
        conditions.append(WeeklyReportInput.revision_no == revision_no)
    return db.execute(
        select(WeeklyReportInput)
        .where(*conditions)
        .order_by(WeeklyReportInput.revision_no.desc())
        .limit(1)
    ).scalars().first()


def get_latest_weekly_report_input(
    db: Session,
    project_id: int,
    period_start: datetime,
    period_end: datetime,
) -> WeeklyReportInput | None:
    """内部读取：不重复做项目访问校验（调用方已完成授权）。"""
    return db.execute(
        select(WeeklyReportInput)
        .where(
            WeeklyReportInput.project_id == project_id,
            WeeklyReportInput.period_start == period_start,
            WeeklyReportInput.period_end == period_end,
        )
        .order_by(WeeklyReportInput.revision_no.desc())
        .limit(1)
    ).scalars().first()


def append_weekly_report_input(
    db: Session,
    project_id: int,
    request: WeeklyReportInputSubmit,
) -> WeeklyReportInput:
    """确认并追加一个修订。

    并发语义：项目行锁串行化同项目写入；唯一键兜底。同键同规范内容即使
    ``base_revision`` 已过期也返回原修订（先于基线检查），同键异内容返回 409。
    """
    ensure_project_tenant_access(db, project_id)
    _validate_period(request.period_start, request.period_end)
    _validate_references(db, project_id, request)

    payload_hash = _canonical_payload_hash(request)
    project = lock_project_configuration(db, project_id)
    latest = get_latest_weekly_report_input(
        db, project_id, request.period_start, request.period_end
    )
    existing_by_key = db.execute(
        select(WeeklyReportInput).where(
            WeeklyReportInput.project_id == project_id,
            WeeklyReportInput.period_start == request.period_start,
            WeeklyReportInput.period_end == request.period_end,
            WeeklyReportInput.submission_key == request.submission_key,
        )
    ).scalars().first()
    if existing_by_key is not None:
        db.rollback()  # 释放项目行锁；重放路径只读
        if existing_by_key.payload_hash != payload_hash:
            raise _submission_conflict()
        return existing_by_key

    current_revision = latest.revision_no if latest is not None else 0
    if request.base_revision != current_revision:
        db.rollback()
        raise _revision_conflict()

    auth = get_current_auth()
    row = WeeklyReportInput(
        project_id=project_id,
        tenant_id=project.tenant_id,
        period_start=request.period_start,
        period_end=request.period_end,
        revision_no=current_revision + 1,
        base_revision=request.base_revision,
        submission_key=request.submission_key,
        payload_hash=payload_hash,
        schema_version=request.schema_version,
        payload=request.payload.model_dump(mode="json"),
        confirmed_at=now_store(),
        created_by=auth.actor_id,
    )
    db.add(row)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        # 唯一冲突：可能是并发同键提交，也可能是版本号已被占用。
        replay = db.execute(
            select(WeeklyReportInput).where(
                WeeklyReportInput.project_id == project_id,
                WeeklyReportInput.period_start == request.period_start,
                WeeklyReportInput.period_end == request.period_end,
                WeeklyReportInput.submission_key == request.submission_key,
            )
        ).scalars().first()
        if replay is not None:
            if replay.payload_hash != payload_hash:
                raise _submission_conflict()
            return replay
        raise _revision_conflict()
    db.refresh(row)
    return row


def can_generate_from_input(row: WeeklyReportInput | None) -> bool:
    """材料已确认且周期为合法自然周即具备启用资格。"""
    if row is None:
        return False
    return row.schema_version == WEEKLY_REPORT_INPUT_SCHEMA_VERSION and is_valid_weekly_input_period(
        from_store(row.period_start), from_store(row.period_end)
    )


# ---------- 引用批量校验（错误不携带其他项目元数据） ----------


def _validate_references(
    db: Session, project_id: int, request: WeeklyReportInputSubmit
) -> None:
    payload = request.payload
    _validate_baseline_refs(db, project_id, request, payload.baseline_refs)
    _validate_campaign_keys(payload)
    _validate_publications(db, project_id, request, payload.publications)
    _validate_legacy_promoted_works(db, project_id, payload.legacy_promoted_work_ids)
    _validate_observations(db, project_id, payload.observations)
    _validate_previous_action_updates(
        db, project_id, request.period_start, payload.previous_action_updates
    )
    _validate_action_evidence_keys(payload)


def _validate_baseline_refs(db, project_id, request, baseline_refs) -> None:
    if not baseline_refs:
        return
    keys = {ref.key for ref in baseline_refs}
    if len(keys) != len(baseline_refs):
        raise _invalid("基准列表存在重复键", field="baseline_refs")
    fixed_run_ids = [
        run_id for ref in baseline_refs if ref.selector == "fixed_runs"
        for run_id in ref.run_ids
    ]
    runs: dict[int, MonitorRun] = {}
    if fixed_run_ids:
        rows = db.execute(
            select(MonitorRun).where(MonitorRun.id.in_(tuple(fixed_run_ids)))
        ).scalars().all()
        runs = {row.id: row for row in rows if row.project_id == project_id}
    previous_start, previous_end = compute_previous_period(
        "weekly", request.period_start
    )
    for index, ref in enumerate(baseline_refs):
        if from_store(ref.end_at) > from_store(request.period_start):
            raise _invalid("补充基准截止必须早于或等于本期起点", field=f"baseline_refs[{index}]")
        if ref.kind == "previous" or ref.key == "previous":
            if (
                to_store(ref.start_at) != to_store(previous_start)
                or to_store(ref.end_at) != to_store(previous_end)
            ):
                raise _invalid(
                    "紧邻上期基准窗口必须等于报告上一自然周",
                    field=f"baseline_refs[{index}]",
                )
        if ref.selector != "fixed_runs":
            continue
        requested_codes = set(ref.platform_codes or ())
        available_codes: set[str] = set()
        for run_id in ref.run_ids:
            run = runs.get(run_id)
            if run is None or run.is_deleted:
                raise _invalid("基准 Run 不存在或不属于当前项目", field=f"baseline_refs[{index}]")
            if not _run_is_eligible(run):
                raise _invalid("基准 Run 不是有效合格的监测运行", field=f"baseline_refs[{index}]")
            completed = run.completed_at
            if completed is None:
                raise _invalid("基准 Run 缺少完成时间", field=f"baseline_refs[{index}]")
            completed = from_store(completed)
            if not (from_store(ref.start_at) <= completed < from_store(ref.end_at)):
                raise _invalid("基准 Run 不在声明的基准窗口内", field=f"baseline_refs[{index}]")
            available_codes.update(run.platform_codes or ())
        if requested_codes and not requested_codes <= available_codes:
            raise _invalid("基准端点不在所声明 Run 的采集范围内", field=f"baseline_refs[{index}]")


def _run_is_eligible(run: MonitorRun) -> bool:
    return (
        not run.is_deleted
        and run.analysis_status in _TERMINAL_ANALYSIS
        and run.fact_schema_version == _ELIGIBLE_FACT_SCHEMA_VERSION
        and run.fact_integrity_status == "passed"
    )


def _validate_campaign_keys(payload) -> None:
    campaign_keys = {campaign.campaign_key for campaign in payload.campaigns}
    for index, publication in enumerate(payload.publications):
        missing = set(publication.campaign_keys) - campaign_keys
        if missing:
            raise _invalid("发布记录引用了未声明的专项", field=f"publications[{index}].campaign_keys")


def _validate_publications(db, project_id, request, publications) -> None:
    if not publications:
        return
    core_keyword_ids = {
        keyword_id for item in publications for keyword_id in item.core_keyword_ids
    }
    _require_project_core_keywords(db, project_id, core_keyword_ids, "publications")
    work_ids = {item.tracked_work_id for item in publications if item.tracked_work_id}
    _require_project_tracked_works(db, project_id, work_ids, "publications")
    period_start = from_store(request.period_start)
    period_end = from_store(request.period_end)
    for index, item in enumerate(publications):
        if item.status != "published":
            continue
        published_at = item.published_at
        if published_at is None:
            raise _invalid("发布成功记录必须提供发布时间", field=f"publications[{index}]")
        if not (period_start <= from_store(published_at) < period_end):
            raise _invalid("发布成功记录必须属于提交周", field=f"publications[{index}]")


def _validate_legacy_promoted_works(db, project_id, work_ids) -> None:
    _require_project_tracked_works(
        db, project_id, set(work_ids or ()), "legacy_promoted_work_ids"
    )


def _validate_observations(db, project_id, observations) -> None:
    if not observations:
        return
    prompt_ids = {item.prompt_id for item in observations if item.prompt_id}
    if prompt_ids:
        rows = db.execute(
            select(Prompt.id)
            .join(PromptSet, Prompt.prompt_set_id == PromptSet.id)
            .where(
                Prompt.id.in_(tuple(prompt_ids)),
                PromptSet.project_id == project_id,
                Prompt.is_deleted.is_(False),
            )
        ).scalars().all()
        if set(rows) != prompt_ids:
            raise _invalid("观察引用了不属于当前项目的问题", field="observations")

    observation_ids = {
        item.observation_id for item in observations if item.observation_id
    }
    observations_by_id: dict[int, Observation] = {}
    if observation_ids:
        rows = db.execute(
            select(Observation).where(Observation.id.in_(tuple(observation_ids)))
        ).scalars().all()
        observations_by_id = {
            row.id: row for row in rows if row.project_id == project_id
        }
        if set(observations_by_id) != observation_ids:
            raise _invalid("观察引用了不属于当前项目的回答", field="observations")

    for index, item in enumerate(observations):
        if item.observation_id is None:
            continue
        fact = observations_by_id[item.observation_id]
        if fact.platform_code != item.platform_code:
            raise _invalid("观察声明的端点与关联回答不一致", field=f"observations[{index}]")
        if item.prompt_id is not None and fact.prompt_id != item.prompt_id:
            raise _invalid("观察声明的问题与关联回答不一致", field=f"observations[{index}]")


def _validate_previous_action_updates(
    db, project_id, period_start, updates
) -> None:
    if not updates:
        return
    report_ids = {item.previous_report_id for item in updates}
    from app.geo_monitoring.reports.storage import GeoReport

    reports = db.execute(
        select(GeoReport).where(GeoReport.id.in_(tuple(report_ids)))
    ).scalars().all()
    by_id = {row.id: row for row in reports if row.project_id == project_id and not row.is_deleted}
    if set(by_id) != report_ids:
        raise _invalid("前序行动更新引用了不属于当前项目的报告", field="previous_action_updates")
    for index, item in enumerate(updates):
        report = by_id[item.previous_report_id]
        if report.report_type != "weekly" or report.period_end is None:
            raise _invalid("前序行动更新必须指向周报", field=f"previous_action_updates[{index}]")
        if from_store(report.period_end) > from_store(period_start):
            raise _invalid("前序行动更新必须指向前一周报告", field=f"previous_action_updates[{index}]")
        action_keys = _snapshot_action_keys(report.report_weekly_operations_snapshot)
        if item.action_key not in action_keys:
            raise _invalid("前序行动键不在该报告的已确认事项中", field=f"previous_action_updates[{index}]")


def _snapshot_action_keys(snapshot) -> set[str]:
    if not isinstance(snapshot, dict):
        return set()
    keys: set[str] = set()
    facts = snapshot.get("facts")
    if isinstance(facts, dict):
        actions = facts.get("actions")
        if isinstance(actions, dict):
            for item in actions.get("confirmed") or []:
                if isinstance(item, dict) and item.get("action_key"):
                    keys.add(str(item["action_key"]))
    sections = snapshot.get("sections")
    if isinstance(sections, dict):
        chapter6 = sections.get("chapter6")
        if isinstance(chapter6, dict):
            for item in chapter6.get("confirmed_actions") or []:
                if isinstance(item, dict) and item.get("action_key"):
                    keys.add(str(item["action_key"]))
    return keys


def _validate_action_evidence_keys(payload) -> None:
    """确认事项的证据键必须指向本材料内的观察或发布记录。"""
    known = {f"observation:{item.observation_key}" for item in payload.observations}
    known |= {f"publication:{item.entry_key}" for item in payload.publications}
    for index, action in enumerate(payload.confirmed_actions):
        if action.evidence_key and action.evidence_key not in known:
            raise _invalid(
                "确认事项的证据键不在本材料内",
                field=f"confirmed_actions[{index}].evidence_key",
            )


def _require_project_core_keywords(
    db, project_id: int, keyword_ids: Iterable[int], field: str
) -> None:
    requested = {int(value) for value in keyword_ids}
    if not requested:
        return
    rows = db.execute(
        select(CoreKeyword.id).where(
            CoreKeyword.id.in_(tuple(requested)),
            CoreKeyword.project_id == project_id,
            CoreKeyword.is_deleted.is_(False),
        )
    ).scalars().all()
    if set(rows) != requested:
        raise _invalid("引用了不属于当前项目的核心词", field=field)


def _require_project_tracked_works(
    db, project_id: int, work_ids: Iterable[int], field: str
) -> None:
    requested = {int(value) for value in work_ids if value is not None}
    if not requested:
        return
    rows = db.execute(
        select(TrackedWork.id).where(
            TrackedWork.id.in_(tuple(requested)),
            TrackedWork.project_id == project_id,
            TrackedWork.is_deleted.is_(False),
        )
    ).scalars().all()
    if set(rows) != requested:
        raise _invalid("引用了不属于当前项目的追踪作品", field=field)
