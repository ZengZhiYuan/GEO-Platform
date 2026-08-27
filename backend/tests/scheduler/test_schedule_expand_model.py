"""统一定时调度公共 ORM 模型测试（Release A / B 演进基线）。

断言公共调度模型映射最终物理表名、通用列齐全、默认值/租约正确，
以及公共 metadata 注册；0054 后不再保留监测专用兼容列与旧索引。
"""

from pathlib import Path

from sqlalchemy import CheckConstraint

from app.core.database import Base
from app.models.schedule import GeoSchedule, GeoScheduleExecutionLog


def test_release_b_schedule_model_maps_final_table_with_generic_columns():
    # Release B（0053 物理改名后）：公共调度模型映射最终物理表名
    assert GeoSchedule.__tablename__ == "geo_schedule"
    assert GeoScheduleExecutionLog.__tablename__ == "geo_schedule_execution_log"
    assert {
        "code",
        "task_class",
        "task_type",
        "scope_type",
        "scope_id",
        "managed_by",
        "trigger_type",
        "interval_seconds",
        "anchor_at",
        "task_payload",
        "sync_error_code",
        "sync_error_message",
        "sync_error_at",
    } <= set(GeoSchedule.__table__.columns.keys())
    assert {
        "schedule_code",
        "task_class",
        "task_type",
        "trigger_type",
        "scope_type",
        "scope_id",
        "subject_type",
        "subject_id",
        "blocking_subject_type",
        "blocking_subject_id",
        "attempt_count",
        "lease_expires_at",
    } <= set(GeoScheduleExecutionLog.__table__.columns.keys())


def test_schedule_model_columns_after_0054_cleanup():
    # 0054 已删除监测专用兼容列：schedule 无 project_id，log 无
    # project_id/run_id/blocking_run_id，其余通用列齐全
    assert "project_id" not in GeoSchedule.__table__.columns.keys()
    log_columns = set(GeoScheduleExecutionLog.__table__.columns.keys())
    assert {"project_id", "run_id", "blocking_run_id"} & log_columns == set()
    assert {
        "name",
        "cron_expr",
        "timezone",
        "enabled",
        "misfire_policy",
        "next_run_at",
        "last_run_at",
    } <= set(GeoSchedule.__table__.columns.keys())
    assert {
        "schedule_id",
        "planned_fire_time",
        "actual_fire_time",
        "finished_at",
        "status",
        "skip_reason",
        "idempotency_key",
        "error_code",
        "error_message",
        "details_json",
    } <= log_columns


def test_release_a_expand_columns_are_nullable_but_payload_keeps_final_default():
    table = GeoSchedule.__table__
    for column in (
        "code",
        "task_class",
        "task_type",
        "scope_type",
        "scope_id",
        "managed_by",
        "trigger_type",
        "interval_seconds",
        "anchor_at",
        "sync_error_code",
        "sync_error_message",
        "sync_error_at",
    ):
        assert table.c[column].nullable is True, column
    assert table.c.task_payload.nullable is False
    assert table.c.task_payload.server_default is not None


def test_release_a_execution_log_has_lease_and_attempt_count_default():
    table = GeoScheduleExecutionLog.__table__
    assert table.c.attempt_count.nullable is False
    assert table.c.attempt_count.server_default is not None
    assert table.c.lease_expires_at.nullable is True
    for column in (
        "subject_type",
        "subject_id",
        "blocking_subject_type",
        "blocking_subject_id",
    ):
        assert table.c[column].nullable is True, column


def test_schedule_models_keep_generic_indexes_after_0054():
    # 0054 删除旧 project_id 索引（uq_geo_monitor_schedule_project_name /
    # ix_geo_monitor_schedule_project_enabled / ix_geo_schedule_execution_log_project_planned）
    schedule_indexes = {index.name for index in GeoSchedule.__table__.indexes}
    assert {
        "uq_geo_schedule_active_code",
        "uq_geo_schedule_active_project_name",
        "ix_geo_schedule_sync_candidates",
        "ix_geo_schedule_project_enabled",
        "ix_geo_schedule_class_managed_enabled",
    } <= schedule_indexes
    assert not {
        "uq_geo_monitor_schedule_project_name",
        "ix_geo_monitor_schedule_project_enabled",
    } & schedule_indexes

    log_indexes = {index.name for index in GeoScheduleExecutionLog.__table__.indexes}
    assert {
        "ix_geo_schedule_execution_log_schedule_planned",
        "ix_geo_schedule_execution_log_status",
        "ix_geo_schedule_execution_log_scope_planned",
        "ix_geo_schedule_execution_log_finished",
    } <= log_indexes
    assert "ix_geo_schedule_execution_log_project_planned" not in log_indexes


def test_geo_monitoring_models_no_longer_reexport_schedule_aliases():
    # Task 16（0054）：geo_monitoring.models 不再 re-export 旧 MonitorSchedule* 别名
    import app.geo_monitoring.models as monitoring_models

    assert not hasattr(monitoring_models, "MonitorSchedule")
    assert not hasattr(monitoring_models, "MonitorScheduleExecutionLog")


def test_public_schedule_models_registered_on_base_metadata():
    # env.py 通过 import app.models.schedule 注册公共调度模型
    assert "geo_schedule" in Base.metadata.tables
    assert "geo_schedule_execution_log" in Base.metadata.tables
    # Release B（0053 物理改名后）：metadata 不再出现旧物理表名
    assert "geo_monitor_schedule" not in Base.metadata.tables
    assert "geo_monitor_schedule_execution_log" not in Base.metadata.tables


def test_contract_migration_pins_final_check_predicates():
    """0052 最终 CHECK 谓词逐字锁定（brief Step 6 契约：misfire/status 枚举）。

    Release B 前旧 ck_geo_monitor_schedule_misfire_policy 的谓词与最终
    ck_geo_schedule_misfire_policy 一致；模型既有 CHECK 与迁移文本保持同步。
    """
    migration = (
        Path(__file__).resolve().parents[2]
        / "alembic"
        / "versions"
        / "20260826_0052-geo_monitoring_0052_contract_schedule_constraints.py"
    ).read_text(encoding="utf-8")

    assert "misfire_policy IN ('fire_once', 'ignore')" in migration
    assert "task_class IN ('business', 'system')" in migration
    assert "scope_type = 'project' AND scope_id IS NOT NULL" in migration
    assert "scope_type = 'global' AND scope_id IS NULL" in migration
    assert "trigger_type = 'cron'" in migration
    assert "interval_seconds > 0" in migration
    assert "managed_by = 'platform' AND code IS NOT NULL" in migration
    assert "task_type = 'monitor_run'" in migration

    schedule_checks = {
        constraint.name: constraint.sqltext.text
        for constraint in GeoSchedule.__table__.constraints
        if isinstance(constraint, CheckConstraint)
    }
    assert (
        "misfire_policy IN ('fire_once', 'ignore')"
        in schedule_checks["ck_geo_schedule_misfire_policy"]
    )
    log_checks = {
        constraint.name: constraint.sqltext.text
        for constraint in GeoScheduleExecutionLog.__table__.constraints
        if isinstance(constraint, CheckConstraint)
    }
    assert (
        "status IN ('started', 'success', 'skipped', 'failed')"
        in log_checks["ck_geo_schedule_execution_log_status"]
    )
