"""作品引用投影三张 ORM 模型与时间戳契约回归测试。"""

from datetime import datetime, timezone

from sqlalchemy import BigInteger, Date, DateTime, ForeignKey, UniqueConstraint

from app.core.database import Base
from app.geo_monitoring import models as monitoring_models  # noqa: F401
from app.geo_monitoring.models import (
    WorkCitationDaily,
    WorkCitationEvent,
    WorkCitationProjectProjectionState,
    WorkCitationProjectionState,
    WorkCitationWorkProjectionState,
)
from app.models.base import TimestamptzBaseModel


def _columns(table_name: str):
    return Base.metadata.tables[table_name].c


def _timestamp_columns(table_name: str) -> list[str]:
    return [
        name
        for name, column in _columns(table_name).items()
        if isinstance(column.type, DateTime)
    ]


def test_three_projection_tables_exist_in_monitoring_metadata():
    assert "geo_work_citation_event" in Base.metadata.tables
    assert "geo_work_citation_daily" in Base.metadata.tables
    assert "geo_work_citation_projection_state" in Base.metadata.tables


def test_timestamptz_base_model_columns_are_timezone_aware():
    # 抽象基类无 __table__；通过具体投影表验证其审计时间列带时区。
    # UTC 迁移后 BaseModel 审计时间列同样统一为 timestamptz。
    event = WorkCitationEvent.__table__
    for name in ("created_at", "updated_at", "deleted_at"):
        assert isinstance(event.c[name].type, DateTime)
        assert event.c[name].type.timezone is True, name

    from app.geo_monitoring.models import TrackedWork

    legacy_created = TrackedWork.__table__.c["created_at"]
    assert legacy_created.type.timezone is True


def test_event_table_timestamp_columns_are_timezone_aware():
    columns = _columns("geo_work_citation_event")
    for name in _timestamp_columns("geo_work_citation_event"):
        assert columns[name].type.timezone is True, name
    assert isinstance(columns["stat_date"].type, Date)


def test_daily_table_timestamp_columns_are_timezone_aware():
    columns = _columns("geo_work_citation_daily")
    for name in _timestamp_columns("geo_work_citation_daily"):
        assert columns[name].type.timezone is True, name
    assert isinstance(columns["stat_date"].type, Date)


def test_state_table_timestamp_columns_are_timezone_aware():
    columns = _columns("geo_work_citation_projection_state")
    for name in _timestamp_columns("geo_work_citation_projection_state"):
        assert columns[name].type.timezone is True, name


def test_event_table_declares_expected_unique_constraint():
    constraints = WorkCitationEvent.__table__.constraints
    unique = [
        constraint
        for constraint in constraints
        if isinstance(constraint, UniqueConstraint)
        and constraint.name == "uq_geo_work_citation_event_work_observation"
    ]
    assert unique
    assert {column.name for column in unique[0].columns} == {
        "work_id",
        "observation_id",
    }


def test_daily_table_declares_expected_unique_constraint():
    constraints = WorkCitationDaily.__table__.constraints
    unique = [
        constraint
        for constraint in constraints
        if isinstance(constraint, UniqueConstraint)
        and constraint.name == "uq_geo_work_citation_daily_work_date_platform"
    ]
    assert unique
    assert {column.name for column in unique[0].columns} == {
        "work_id",
        "stat_date",
        "platform_code",
    }


def test_state_table_declares_unique_run_id():
    constraints = WorkCitationProjectionState.__table__.constraints
    unique = [
        constraint
        for constraint in constraints
        if isinstance(constraint, UniqueConstraint)
        and constraint.name == "uq_geo_work_citation_projection_state_run"
    ]
    assert unique
    assert {column.name for column in unique[0].columns} == {"run_id"}


def test_event_table_declares_expected_indexes():
    indexes = {index.name for index in WorkCitationEvent.__table__.indexes}
    for name in (
        "ix_geo_work_citation_event_project_run",
        "ix_geo_work_citation_event_project_date_platform_work",
        "ix_geo_work_citation_event_work_date_platform_business",
        "ix_geo_work_citation_event_work_prompt_date",
        "ix_geo_work_citation_event_observation",
    ):
        assert name in indexes, name


def test_daily_table_declares_expected_indexes():
    indexes = {index.name for index in WorkCitationDaily.__table__.indexes}
    for name in (
        "ix_geo_work_citation_daily_project_date_platform_work",
        "ix_geo_work_citation_daily_work_date_platform",
        "ix_geo_work_citation_daily_project_platform_date",
    ):
        assert name in indexes, name


def test_state_table_declares_scan_index():
    indexes = {index.name for index in WorkCitationProjectionState.__table__.indexes}
    assert "ix_geo_work_citation_projection_state_scan" in indexes


def test_event_count_and_version_constraints_present():
    table = WorkCitationEvent.__table__
    constraint_names = {constraint.name for constraint in table.constraints}
    assert "ck_geo_work_citation_event_matched_count" in constraint_names
    assert "ck_geo_work_citation_event_projection_version" in constraint_names
    assert "ck_geo_work_citation_event_source_fact_version" in constraint_names


def test_daily_metric_and_order_constraints_present():
    table = WorkCitationDaily.__table__
    constraint_names = {constraint.name for constraint in table.constraints}
    assert "ck_geo_work_citation_daily_citation_count" in constraint_names
    assert "ck_geo_work_citation_daily_matched_ge_citation" in constraint_names
    assert "ck_geo_work_citation_daily_prompt_count" in constraint_names
    assert "ck_geo_work_citation_daily_first_le_last" in constraint_names


def test_state_table_status_constraint_present():
    table = WorkCitationProjectionState.__table__
    constraint_names = {constraint.name for constraint in table.constraints}
    assert "ck_geo_work_citation_projection_state_status" in constraint_names


def test_projection_models_inherit_timezone_aware_base():
    assert issubclass(WorkCitationEvent, TimestamptzBaseModel)
    assert issubclass(WorkCitationDaily, TimestamptzBaseModel)
    assert issubclass(WorkCitationProjectionState, TimestamptzBaseModel)


def test_projection_control_tables_exist():
    assert (
        WorkCitationWorkProjectionState.__tablename__
        == "geo_work_citation_work_projection_state"
    )
    assert (
        WorkCitationProjectProjectionState.__tablename__
        == "geo_work_citation_project_projection_state"
    )
    assert "geo_work_citation_work_projection_state" in Base.metadata.tables
    assert "geo_work_citation_project_projection_state" in Base.metadata.tables


def test_work_state_declares_unique_work_id():
    constraints = WorkCitationWorkProjectionState.__table__.constraints
    unique = [
        constraint
        for constraint in constraints
        if isinstance(constraint, UniqueConstraint)
        and constraint.name == "uq_geo_work_citation_work_projection_state_work"
    ]
    assert unique
    assert {column.name for column in unique[0].columns} == {"work_id"}


def test_work_state_status_constraint_includes_dispatched():
    table = WorkCitationWorkProjectionState.__table__
    constraint_names = {constraint.name for constraint in table.constraints}
    assert (
        "ck_geo_work_citation_work_projection_state_status" in constraint_names
    )
    status_checks = [
        constraint
        for constraint in table.constraints
        if constraint.name == "ck_geo_work_citation_work_projection_state_status"
    ]
    assert status_checks
    assert "dispatched" in str(status_checks[0].sqltext)


def test_work_state_generation_constraints_present():
    table = WorkCitationWorkProjectionState.__table__
    constraint_names = {constraint.name for constraint in table.constraints}
    assert (
        "ck_geo_work_citation_work_projection_state_requested_generation"
        in constraint_names
    )
    assert (
        "ck_geo_work_citation_work_projection_state_completed_generation"
        in constraint_names
    )
    assert (
        "ck_geo_work_citation_work_projection_state_completed_le_req"
        in constraint_names
    )


def test_work_state_operation_window_and_priority_constraints_present():
    table = WorkCitationWorkProjectionState.__table__
    constraint_names = {constraint.name for constraint in table.constraints}
    assert (
        "ck_geo_work_citation_work_projection_state_operation" in constraint_names
    )
    assert (
        "ck_geo_work_citation_work_projection_state_window" in constraint_names
    )
    assert (
        "ck_geo_work_citation_work_projection_state_priority" in constraint_names
    )
    window_checks = [
        constraint
        for constraint in table.constraints
        if constraint.name == "ck_geo_work_citation_work_projection_state_window"
    ]
    assert window_checks
    assert "window_start_at" in str(window_checks[0].sqltext)
    assert "requested_at" in str(window_checks[0].sqltext)


def test_work_state_declares_expected_indexes():
    indexes = {index.name for index in WorkCitationWorkProjectionState.__table__.indexes}
    for name in (
        "ix_geo_work_citation_work_projection_state_scan",
        "ix_geo_work_citation_work_projection_state_lease",
        "ix_geo_work_citation_work_projection_state_project_status",
    ):
        assert name in indexes, name


def test_work_state_work_id_foreign_key_is_non_cascading():
    work_id_column = WorkCitationWorkProjectionState.__table__.c["work_id"]
    assert isinstance(work_id_column.type, BigInteger)
    foreign_keys = list(work_id_column.foreign_keys)
    assert len(foreign_keys) == 1
    assert foreign_keys[0].target_fullname == "geo_tracked_work.id"
    assert foreign_keys[0].ondelete in (None, "", "NO ACTION")


def test_work_state_timestamp_columns_are_timezone_aware():
    columns = _columns("geo_work_citation_work_projection_state")
    for name in _timestamp_columns("geo_work_citation_work_projection_state"):
        assert columns[name].type.timezone is True, name


def test_project_state_declares_unique_project_id():
    constraints = WorkCitationProjectProjectionState.__table__.constraints
    unique = [
        constraint
        for constraint in constraints
        if isinstance(constraint, UniqueConstraint)
        and constraint.name == "uq_geo_work_citation_project_projection_state_project"
    ]
    assert unique
    assert {column.name for column in unique[0].columns} == {"project_id"}


def test_project_state_barrier_maintenance_cursor_columns_are_timezone_aware():
    columns = WorkCitationProjectProjectionState.__table__.c
    for name in (
        "run_barrier_lease_until",
        "last_maintenance_at",
        "maintenance_lease_until",
        "run_cursor_completed_at",
        "reconcile_watermark_at",
    ):
        assert isinstance(columns[name].type, DateTime), name
        assert columns[name].type.timezone is True, name


def test_project_state_timestamp_columns_are_timezone_aware():
    columns = _columns("geo_work_citation_project_projection_state")
    for name in _timestamp_columns("geo_work_citation_project_projection_state"):
        assert columns[name].type.timezone is True, name


def test_work_and_project_state_inherit_timezone_aware_base():
    assert issubclass(WorkCitationWorkProjectionState, TimestamptzBaseModel)
    assert issubclass(WorkCitationProjectProjectionState, TimestamptzBaseModel)


def test_run_state_status_constraint_includes_dispatched():
    table = WorkCitationProjectionState.__table__
    status_checks = [
        constraint
        for constraint in table.constraints
        if constraint.name == "ck_geo_work_citation_projection_state_status"
    ]
    assert status_checks
    assert "dispatched" in str(status_checks[0].sqltext)


def test_run_state_declares_next_retry_at_column():
    table = WorkCitationProjectionState.__table__
    assert "next_retry_at" in table.c
    assert table.c["next_retry_at"].type.timezone is True
