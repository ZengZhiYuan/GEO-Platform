"""Task 12：平台调度规格与幂等迁移 CLI 测试（设计 §4.2/§4.3/§12.2/§16.4）。

覆盖：create-missing 幂等与静态默认值回退、migrate-legacy 在 0054（Task 16）
后抛 "Release A 已完成" 错误、已有 code 默认不覆盖、软删同 code 不复活且
输出冲突、legacy-rollback 禁用不清历史且重复执行幂等、脱敏摘要无
token/secret/api_key、十一个 task type 全注册表校验与重复拒绝、CLI 返回码与
JSON 输出。
"""

from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest
from sqlalchemy import func, select

from app.core.config import get_settings
from app.core.timezone import as_utc
from app.models.schedule import GeoSchedule, GeoScheduleExecutionLog
from app.scheduler.platform_schedules import (
    LegacyMigrationUnavailable,
    PLATFORM_SCHEDULE_SPECS,
    build_platform_task_registry,
    migrate_platform_schedules,
    validate_platform_task_registry,
)
from app.scheduler.task_registry import (
    EmptyPayload,
    InvalidTaskDefinition,
    TaskDefinition,
)

EXPECTED_CODES = {
    "optimization_analysis.weekly", "skeleton_analysis.daily",
    "competitive_subscription.weekly", "skeleton.reconciliation",
    "monitoring.fact_integrity_audit", "system.llm_failure_log_purge",
    "system.schedule_execution_log_purge", "work_citation.projection_recovery",
    "work_citation.daily_maintenance", "monitoring.failed_collection_backfill",
}


def utc(
    year: int,
    month: int,
    day: int,
    hour: int = 0,
    minute: int = 0,
    second: int = 0,
) -> datetime:
    return datetime(year, month, day, hour, minute, second, tzinfo=timezone.utc)


@pytest.fixture
def settings():
    """当前 Settings 快照：migrate_platform_schedules 的旧触发字段来源。"""
    get_settings.cache_clear()
    yield get_settings()
    get_settings.cache_clear()


def load_platform_codes(db) -> set[str | None]:
    return {
        row.code
        for row in db.scalars(
            select(GeoSchedule).where(
                GeoSchedule.managed_by == "platform",
                GeoSchedule.is_deleted.is_(False),
            )
        ).all()
    }


def load_platform_rows(db) -> list[GeoSchedule]:
    return list(
        db.scalars(
            select(GeoSchedule).where(
                GeoSchedule.managed_by == "platform",
                GeoSchedule.is_deleted.is_(False),
            )
            .order_by(GeoSchedule.id)
        ).all()
    )


def count_execution_logs(db) -> int:
    return db.scalar(select(func.count()).select_from(GeoScheduleExecutionLog))


@pytest.fixture
def seeded_history(db) -> int:
    """种入两条与平台调度无关的执行日志，返回条数（rollback 不得删除历史）。"""
    schedule = GeoSchedule(
        name="history-holder",
        task_class="business",
        task_type="monitor_run",
        scope_type="project",
        scope_id=7,
        managed_by="project",
        trigger_type="cron",
        cron_expr="0 9 * * *",
        timezone="Asia/Shanghai",
        enabled=False,
        misfire_policy="fire_once",
    )
    db.add(schedule)
    db.flush()
    db.add_all(
        GeoScheduleExecutionLog(
            schedule_id=schedule.id,
            planned_fire_time=utc(2026, 8, 1),
            actual_fire_time=utc(2026, 8, 1),
            status="success",
            idempotency_key=f"history-{index}",
        )
        for index in range(2)
    )
    db.flush()
    return 2


def seeded_history_count() -> int:
    """test_legacy_rollback 场景预先种入的执行日志条数。"""
    return 2


# ---------- create-missing 幂等 ----------


def test_create_missing_platform_schedules_is_idempotent(db, settings):
    first = migrate_platform_schedules(
        db, settings, mode="create-missing", now=utc(2026, 8, 26)
    )
    second = migrate_platform_schedules(
        db, settings, mode="create-missing", now=utc(2026, 8, 26)
    )
    assert first.created == 10
    assert second.created == 0
    assert set(load_platform_codes(db)) == EXPECTED_CODES


def test_create_missing_does_not_overwrite_existing_codes(db, settings):
    """已有有效 code 默认不覆盖：create-missing 只插缺失，不改任何存量字段。"""
    migrate_platform_schedules(
        db, settings, mode="create-missing", now=utc(2026, 8, 26)
    )
    rows = {row.code: row for row in load_platform_rows(db)}
    row = rows["optimization_analysis.weekly"]
    row.cron_expr = "30 9 * * *"
    row.name = "ops-adjusted"
    row.next_run_at = utc(2030, 1, 1)
    db.flush()

    migrate_platform_schedules(db, settings, mode="create-missing", now=utc(2026, 8, 27))
    assert rows["optimization_analysis.weekly"].cron_expr == "30 9 * * *"
    assert rows["optimization_analysis.weekly"].name == "ops-adjusted"
    assert as_utc(rows["optimization_analysis.weekly"].next_run_at) == utc(2030, 1, 1)


# ---------- migrate-legacy：0054 后不可用 ----------


def test_migrate_legacy_unavailable_after_0054(db, settings):
    """Task 16（0054）已删除旧触发 Settings 键：migrate-legacy 明确报错。"""
    with pytest.raises(LegacyMigrationUnavailable, match="Release A 已完成"):
        migrate_platform_schedules(
            db, settings, mode="migrate-legacy", now=utc(2026, 8, 26)
        )
    # 未产生任何写入
    assert load_platform_codes(db) == set()


# ---------- legacy-rollback：禁用不清历史，幂等 ----------


def test_legacy_rollback_disables_without_deleting_history(db, settings, seeded_history):
    migrate_platform_schedules(
        db, settings, mode="create-missing", now=utc(2026, 8, 26)
    )
    summary = migrate_platform_schedules(
        db, settings, mode="legacy-rollback", now=utc(2026, 8, 27)
    )
    assert summary.disabled == 10
    assert all(
        not row.enabled and row.next_run_at is None for row in load_platform_rows(db)
    )
    assert count_execution_logs(db) == seeded_history_count()


def test_legacy_rollback_is_idempotent(db, settings):
    migrate_platform_schedules(
        db, settings, mode="create-missing", now=utc(2026, 8, 26)
    )
    first = migrate_platform_schedules(
        db, settings, mode="legacy-rollback", now=utc(2026, 8, 27)
    )
    second = migrate_platform_schedules(
        db, settings, mode="legacy-rollback", now=utc(2026, 8, 28)
    )
    assert first.disabled == 10
    assert second.disabled == 0
    assert all(not row.enabled for row in load_platform_rows(db))
    assert set(load_platform_codes(db)) == EXPECTED_CODES


# ---------- 软删同 code 冲突：不自动复活 ----------


def test_soft_deleted_code_is_not_resurrected(db, settings):
    migrate_platform_schedules(
        db, settings, mode="create-missing", now=utc(2026, 8, 26)
    )
    row = next(
        r for r in load_platform_rows(db) if r.code == "optimization_analysis.weekly"
    )
    row.is_deleted = True
    row.deleted_at = utc(2026, 8, 26)
    row.enabled = False
    db.flush()

    summary = migrate_platform_schedules(
        db, settings, mode="create-missing", now=utc(2026, 8, 27)
    )
    assert summary.created == 0
    assert {conflict["code"] for conflict in summary.conflicts} == {
        "optimization_analysis.weekly"
    }
    matches = db.scalars(
        select(GeoSchedule).where(GeoSchedule.code == "optimization_analysis.weekly")
    ).all()
    assert len(matches) == 1
    assert matches[0].is_deleted is True

    # 再次 create-missing 同样不复活软删行
    summary = migrate_platform_schedules(
        db, settings, mode="create-missing", now=utc(2026, 8, 28)
    )
    assert {conflict["code"] for conflict in summary.conflicts} == {
        "optimization_analysis.weekly"
    }
    assert len(
        db.scalars(
            select(GeoSchedule).where(GeoSchedule.code == "optimization_analysis.weekly")
        ).all()
    ) == 1


def test_out_of_band_non_platform_row_with_platform_code_is_ignored(db, settings):
    """带外非平台行（managed_by='system'）携平台 code：不得被静默视为已存在。

    Task 12 Minor-2 回归：按 code 匹配必须限定 managed_by='platform'——带外
    行不得让 create-missing 视为平台行已存在，也不得被 migrate-legacy 改写。
    用例用软删带外行构造：活跃同 code 行受 ``uq_geo_schedule_active_code``
    部分唯一索引约束（Release A 已建），无法与新建平台行共存，该场景下
    create-missing 会以唯一键冲突响亮失败（IntegrityError 处理为 Task 12
    quality Minor-2 独立 deferred 项）。
    """
    out_of_band = GeoSchedule(
        code="optimization_analysis.weekly",
        name="oob-system-row",
        task_class="business",
        task_type="optimization_analysis",
        scope_type="global",
        managed_by="system",
        trigger_type="cron",
        cron_expr="30 9 * * *",
        timezone="Asia/Shanghai",
        enabled=False,
        is_deleted=True,
        deleted_at=utc(2026, 8, 26),
        misfire_policy="fire_once",
    )
    db.add(out_of_band)
    db.flush()

    created = migrate_platform_schedules(
        db, settings, mode="create-missing", now=utc(2026, 8, 26)
    )
    # 带外行不被视为已存在：十个平台行全部创建，且带外行不产生软删冲突
    assert created.created == 10
    platform = next(
        r for r in load_platform_rows(db) if r.code == "optimization_analysis.weekly"
    )
    assert platform.cron_expr == "0 6 * * mon"

    # 再次 create-missing 不改写带外行：其字段与软删状态保持原样，也不报冲突
    migrated = migrate_platform_schedules(
        db, settings, mode="create-missing", now=utc(2026, 8, 27)
    )
    assert migrated.conflicts == ()
    oob_rows = db.scalars(
        select(GeoSchedule).where(
            GeoSchedule.code == "optimization_analysis.weekly",
            GeoSchedule.managed_by == "system",
        )
    ).all()
    assert len(oob_rows) == 1
    assert oob_rows[0].is_deleted is True
    assert oob_rows[0].cron_expr == "30 9 * * *"


# ---------- 脱敏摘要 ----------


def test_summary_safe_dict_has_no_sensitive_keys(db, settings):
    summary = migrate_platform_schedules(
        db, settings, mode="create-missing", now=utc(2026, 8, 26)
    )
    text = json.dumps(summary.safe_dict(), ensure_ascii=False, sort_keys=True)
    assert "token" not in text
    assert "secret" not in text
    assert "api_key" not in text
    assert json.loads(text)["mode"] == "create-missing"
    assert json.loads(text)["created"] == 10


# ---------- 十个平台规格（Step 3 表格逐行核对） ----------


def test_specs_table_matches_design(db, settings):
    migrate_platform_schedules(
        db, settings, mode="create-missing", now=utc(2026, 8, 26)
    )
    rows = {row.code: row for row in load_platform_rows(db)}
    assert rows["optimization_analysis.weekly"].task_class == "business"
    assert rows["optimization_analysis.weekly"].task_type == "optimization_analysis"
    assert rows["optimization_analysis.weekly"].cron_expr == "0 6 * * mon"
    assert rows["optimization_analysis.weekly"].timezone == "Asia/Shanghai"
    assert rows["skeleton_analysis.daily"].task_class == "business"
    assert rows["skeleton_analysis.daily"].task_type == "skeleton_analysis"
    assert rows["skeleton_analysis.daily"].cron_expr == "0 22 * * sun"
    assert rows["skeleton_analysis.daily"].timezone == "Asia/Shanghai"
    assert as_utc(rows["skeleton_analysis.daily"].next_run_at) == utc(
        2026, 8, 30, 14, 0
    )
    assert rows["competitive_subscription.weekly"].task_type == "competitive_subscription"
    assert rows["competitive_subscription.weekly"].cron_expr == "0 7 * * mon"
    assert rows["competitive_subscription.weekly"].timezone == "Asia/Shanghai"
    assert rows["competitive_subscription.weekly"].task_payload == {"report_type": "weekly"}
    assert rows["skeleton.reconciliation"].task_class == "system"
    assert rows["skeleton.reconciliation"].task_type == "skeleton_reconciliation"
    assert rows["skeleton.reconciliation"].interval_seconds == 60
    assert rows["monitoring.fact_integrity_audit"].task_type == "fact_integrity_audit"
    assert rows["monitoring.fact_integrity_audit"].interval_seconds == 900
    assert rows["system.llm_failure_log_purge"].task_type == "llm_failure_log_purge"
    assert rows["system.llm_failure_log_purge"].cron_expr == "15 3 * * *"
    assert rows["system.llm_failure_log_purge"].timezone == settings.SCHEDULER_TIMEZONE
    assert (
        rows["system.schedule_execution_log_purge"].task_type
        == "schedule_execution_log_purge"
    )
    assert rows["system.schedule_execution_log_purge"].cron_expr == "30 3 * * *"
    assert rows["system.schedule_execution_log_purge"].timezone == settings.SCHEDULER_TIMEZONE
    assert (
        rows["work_citation.projection_recovery"].task_type
        == "work_citation_projection_recovery"
    )
    assert rows["work_citation.projection_recovery"].interval_seconds == 60
    assert rows["work_citation.daily_maintenance"].task_type == "work_citation_daily_maintenance"
    assert rows["work_citation.daily_maintenance"].cron_expr == "0 4 * * *"
    assert rows["work_citation.daily_maintenance"].timezone == "Asia/Shanghai"
    assert rows["work_citation.daily_maintenance"].enabled is True

    row = rows["monitoring.failed_collection_backfill"]
    assert row.name == "失败采集自动补录（每日）"
    assert row.task_class == "system"
    assert row.task_type == "failed_collection_backfill"
    assert row.scope_type == "global"
    assert row.scope_id is None
    assert row.managed_by == "platform"
    assert row.trigger_type == "cron"
    assert row.cron_expr == "0 8 * * *"
    assert row.timezone == "Asia/Shanghai"
    assert row.task_payload == {}
    assert row.enabled is True
    assert row.misfire_policy == "fire_once"

    for row in rows.values():
        assert row.scope_type == "global"
        assert row.scope_id is None
        assert row.managed_by == "platform"
        assert row.tenant_id is None
        assert row.misfire_policy == "fire_once"
        if row.trigger_type == "interval":
            assert row.interval_seconds is not None and row.interval_seconds > 0
            assert row.anchor_at is not None
            assert row.cron_expr is None
            assert row.timezone is None
        else:
            assert row.trigger_type == "cron"
            assert row.cron_expr is not None
            assert row.timezone is not None
            assert row.interval_seconds is None
            assert row.anchor_at is None


# ---------- 全注册表校验（Task 10 Minor-2 补测） ----------


def test_platform_registry_has_all_eleven_task_types_with_handlers():
    """11 个 task type 合并注册成功、无重复、Handler 全存在（生产注册表验收）。"""
    registry = build_platform_task_registry()
    expected = {spec.task_type for spec in PLATFORM_SCHEDULE_SPECS} | {"monitor_run"}
    assert registry.task_types == expected
    assert len(registry.task_types) == 11
    for task_type in expected:
        definition = registry.get_definition(task_type)
        assert definition is not None
        assert callable(definition.execute)

    # 重复注册拒绝（monitor_run 已在业务注册内）
    with pytest.raises(InvalidTaskDefinition, match="duplicate"):
        registry.register(
            TaskDefinition(
                task_type="monitor_run",
                allowed_scopes=frozenset({"project"}),
                allowed_trigger_types=frozenset({"cron"}),
                payload_model=EmptyPayload,
                execute=lambda *args, **kwargs: None,
                retry_failed_slot=True,
                failed_slot_retry_window_seconds=3600,
                retryable_error_codes=frozenset(),
            )
        )

    # 显式校验函数幂等可重复调用
    assert validate_platform_task_registry(registry) is registry


def test_platform_registry_validation_rejects_missing_definition():
    registry = build_platform_task_registry()
    registry._definitions.pop("monitor_run")
    with pytest.raises(InvalidTaskDefinition, match="monitor_run"):
        validate_platform_task_registry(registry)


# ---------- CLI ----------


def _run_cli(monkeypatch, capsys, session_factory, settings, *argv) -> int:
    import app.scheduler.migrate_legacy_schedule_settings as cli_module

    monkeypatch.setattr(cli_module, "SessionLocal", session_factory)
    monkeypatch.setattr(cli_module, "get_settings", lambda: settings)
    args = []
    if argv:
        args = ["--mode", *argv]
    return cli_module.main(args)


def test_cli_create_missing_prints_json_summary(
    db, session_factory, monkeypatch, capsys, settings
):
    code = _run_cli(monkeypatch, capsys, session_factory, settings, "create-missing")
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["mode"] == "create-missing"
    assert payload["created"] == 10
    assert set(payload["platform_codes"]) == EXPECTED_CODES
    assert payload["conflicts"] == []


def test_cli_defaults_to_create_missing_mode(
    db, session_factory, monkeypatch, capsys, settings
):
    code = _run_cli(monkeypatch, capsys, session_factory, settings)
    assert code == 0
    assert json.loads(capsys.readouterr().out)["mode"] == "create-missing"


def test_cli_rollback_mode_outputs_json(
    db, session_factory, monkeypatch, capsys, settings
):
    _run_cli(monkeypatch, capsys, session_factory, settings, "create-missing")
    capsys.readouterr()
    code = _run_cli(monkeypatch, capsys, session_factory, settings, "legacy-rollback")
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["mode"] == "legacy-rollback"
    assert payload["disabled"] == 10


def test_cli_migrate_legacy_returns_nonzero_release_a_done(
    db, session_factory, monkeypatch, capsys, settings
):
    """0054 后 CLI migrate-legacy 返回非零并输出明确“Release A 已完成”错误。"""
    code = _run_cli(monkeypatch, capsys, session_factory, settings, "migrate-legacy")
    assert code != 0
    err = capsys.readouterr().err
    assert "Release A 已完成" in err
    # 未产生任何写入
    assert load_platform_codes(db) == set()


def test_cli_conflict_returns_nonzero(
    db, session_factory, monkeypatch, capsys, settings
):
    """软删同 code：CLI 输出冲突摘要并返回非零，避免历史行被静默复用。"""
    migrate_platform_schedules(
        db, settings, mode="create-missing", now=utc(2026, 8, 26)
    )
    row = next(
        r for r in load_platform_rows(db) if r.code == "competitive_subscription.weekly"
    )
    row.is_deleted = True
    row.deleted_at = utc(2026, 8, 26)
    db.flush()

    code = _run_cli(monkeypatch, capsys, session_factory, settings, "create-missing")
    assert code == 1
    payload = json.loads(capsys.readouterr().out)
    assert [conflict["code"] for conflict in payload["conflicts"]] == [
        "competitive_subscription.weekly"
    ]


def test_build_parser_accepts_only_three_modes():
    from app.scheduler.migrate_legacy_schedule_settings import build_parser

    parser = build_parser()
    assert parser.parse_args([]).mode == "create-missing"
    assert parser.parse_args(["--mode", "migrate-legacy"]).mode == "migrate-legacy"
    assert parser.parse_args(["--mode", "legacy-rollback"]).mode == "legacy-rollback"
    with pytest.raises(SystemExit):
        parser.parse_args(["--mode", "reset"])
