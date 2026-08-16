"""容量验收脚本安全测试：参数门禁、隔离库校验、场景常量与 JSON 输出形状。

容量脚本默认 dry-run seed 计划；只有 ``--execute --confirm-isolated-db`` 同时
存在才写隔离 PostgreSQL 库（brief Step 4 硬约束）。本文件只测试可离线执行的
部分（参数解析、安全门禁、纯函数场景常量与指标形状）；真实容量执行需要用户
授权的隔离 PostgreSQL（brief Step 6，另行授权运行，本测试不做容量运行）。

SQLite 可运行：不依赖 PostgreSQL，不连接任何数据库（除 ``_check_target_empty``
使用测试自带 session_factory fixture）。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from sqlalchemy import delete, select

from app.geo_monitoring.models import MonitorProject, WorkCitationWorkProjectionState

_SCRIPTS_DIR = Path(__file__).resolve().parents[2] / "scripts"
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import benchmark_work_citation_projection as bench  # noqa: E402


def test_parse_args_defaults_to_dry_run_seed_plan():
    args = bench.parse_args([])
    assert args.execute is False
    assert args.confirm_isolated_db is False
    assert args.scenario == "no-fault"
    assert args.works == 300
    assert args.backfill_days == 30
    assert args.max_in_flight == 8
    assert args.max_duration_seconds == 1800


def test_parse_args_accepts_step6_execute_command_flags():
    args = bench.parse_args(
        [
            "--execute",
            "--confirm-isolated-db",
            "--works",
            "300",
            "--backfill-days",
            "30",
            "--max-in-flight",
            "8",
            "--json-output",
            ".pytest-tmp/work-citation-capacity.json",
        ]
    )
    assert args.execute is True
    assert args.confirm_isolated_db is True
    assert args.works == 300
    assert args.backfill_days == 30
    assert args.max_in_flight == 8
    assert args.json_output == ".pytest-tmp/work-citation-capacity.json"


def test_write_gate_requires_both_execute_and_confirm_flags():
    with pytest.raises(SystemExit):
        bench.validate_write_gate(bench.parse_args(["--execute"]))
    with pytest.raises(SystemExit):
        bench.validate_write_gate(bench.parse_args(["--confirm-isolated-db"]))
    bench.validate_write_gate(
        bench.parse_args(["--execute", "--confirm-isolated-db"])
    )  # 双标志齐全不抛异常


def test_scenario_constants_fixed_at_design_values():
    """brief Step 4：固定 300 件作品、同一项目、30 天事实、一个同项目 P0、8 上限。"""
    assert bench.SCENARIO["works"] == 300
    assert bench.SCENARIO["projects"] == 1
    assert bench.SCENARIO["backfill_days"] == 30
    assert bench.SCENARIO["max_in_flight"] == 8
    assert bench.SCENARIO["p0_runs"] == 1
    assert bench.SCENARIO["link_check_queue"] == "independent"


def test_fault_injection_is_separate_scenario_that_keeps_sla():
    args = bench.parse_args(["--scenario", "fault-injection"])
    assert args.scenario == "fault-injection"
    with pytest.raises(SystemExit):
        bench.parse_args(["--scenario", "not-a-scenario"])
    # 无故障 SLA 不被故障注入场景放宽（设计 §17.4：注入独立报告，不放松验收值）
    thresholds = bench.acceptance_thresholds()
    assert thresholds["completed_at_900s"] == 285
    assert thresholds["completed_at_1800s"] == 300
    assert thresholds["p95_ms"] == 20000
    assert thresholds["p99_ms"] == 60000
    assert thresholds["max_active"] == 8
    assert thresholds["duplicate_events"] == 0
    assert thresholds["missing_events"] == 0
    assert thresholds["pool_acquire_timeouts"] == 0


def test_verify_isolated_database_accepts_isolated_named_targets():
    ok, reason = bench.verify_isolated_database(
        "postgresql+psycopg2://user:pass@localhost:5432/geo_capacity_benchmark"
    )
    assert ok, reason
    ok, reason = bench.verify_isolated_database(
        "postgresql+psycopg2://user:pass@localhost/geo_migration_test"
    )
    assert ok, reason
    ok, reason = bench.verify_isolated_database(
        "postgresql+psycopg2://user:pass@localhost/geo_benchmark"
    )
    assert ok, reason


def test_verify_isolated_database_refuses_non_isolated_targets():
    refused = [
        "postgresql+psycopg2://user:pass@localhost:5432/geo_platform",
        "postgresql+psycopg2://user:pass@localhost/geo_prod",
        "postgresql+psycopg2://user:pass@localhost/geo_dev",
        "postgresql+psycopg2://user:pass@localhost/postgres",
        "postgresql+psycopg2://user:pass@localhost/geo",
        "postgresql+psycopg2://user:pass@localhost/geo_platform",
        "postgresql+psycopg2://user:pass@localhost/shipu_geo",
        "postgresql+psycopg2://user:pass@localhost/dev",
        "postgresql+psycopg2://user:pass@localhost/production",
        "sqlite:///./data.db",  # 非 PostgreSQL 一律拒绝（绝不静默降级）
    ]
    for url in refused:
        ok, reason = bench.verify_isolated_database(url)
        assert not ok, f"应拒绝 {url}: {reason}"


def test_verify_isolated_database_never_leaks_credentials():
    _ok, reason = bench.verify_isolated_database(
        "postgresql+psycopg2://user:secretpw@localhost:5432/geo_platform"
    )
    assert "secretpw" not in reason


def test_dry_run_plan_is_read_only_and_self_describing():
    plan = bench.build_plan(
        bench.parse_args([]),
        database_url=(
            "postgresql+psycopg2://user:pass@localhost:5432/geo_capacity_benchmark"
        ),
    )
    assert plan["mode"] == "dry-run"
    assert plan["execute"] is False
    assert plan["scenario"] == "no-fault"
    assert plan["scenario_constants"]["works"] == 300
    assert plan["seed_plan"]["works"] == 300
    assert plan["seed_plan"]["projects"] == 1
    assert plan["seed_plan"]["p0_runs"] == 1
    assert plan["seed_plan"]["link_check_queue"] == "independent"
    assert plan["database"]["isolated_gate_passed"] is True
    assert plan["duration_seconds"] == 1800


def test_dry_run_plan_reports_gate_failure_for_non_isolated_url():
    plan = bench.build_plan(
        bench.parse_args([]),
        database_url="postgresql+psycopg2://user:pass@localhost:5432/geo_platform",
    )
    assert plan["database"]["isolated_gate_passed"] is False
    assert plan["database"]["reason"]


def test_metrics_json_shape_contains_all_required_keys():
    metrics = bench.metrics_skeleton()
    required = {
        "scenario",
        "mode",
        "database",
        "scenario_constants",
        "works",
        "duration_seconds",
        "elapsed_seconds",
        "completed_at_900s",
        "completed_at_1800s",
        "completed_at_end",
        "terminal_failures",
        "failed_states",
        "lock_timeout_errors",
        "statement_timeout_errors",
        "other_sql_errors",
        "duplicate_events",
        "missing_events",
        "fake_zero_snapshots",
        "max_active",
        "max_active_in_process",
        "latency_ms",
        "pool_checkout_wait_ms",
        "pool_acquire_timeouts",
        "run_state_status",
        "fault_injection",
        "acceptance",
        "accepted",
    }
    assert required <= set(metrics), sorted(required - set(metrics))
    for key in (
        "completed_at_900s",
        "completed_at_1800s",
        "completed_at_end",
        "terminal_failures",
        "lock_timeout_errors",
        "statement_timeout_errors",
        "other_sql_errors",
        "duplicate_events",
        "missing_events",
        "fake_zero_snapshots",
        "max_active",
        "pool_acquire_timeouts",
    ):
        assert isinstance(metrics[key], int), key
    assert {"p50", "p95", "p99", "max"} <= set(metrics["latency_ms"])
    assert {"p50", "p95", "max"} <= set(metrics["pool_checkout_wait_ms"])


def test_acceptance_evaluation_uses_no_fault_thresholds():
    metrics = bench.metrics_skeleton()
    result = bench.evaluate_acceptance(metrics)
    assert result["accepted"] is False  # 零值骨架不可能达标
    assert result["checks"]["completed_at_900s"]["required"] == 285
    assert result["checks"]["completed_at_1800s"]["required"] == 300
    assert result["checks"]["latency_p95_ms"]["required"] == 20000
    assert result["checks"]["latency_p99_ms"]["required"] == 60000
    assert result["checks"]["max_active"]["required"] == 8
    assert result["checks"]["duplicate_events"]["required"] == 0
    assert result["checks"]["missing_events"]["required"] == 0
    assert result["checks"]["pool_acquire_timeouts"]["required"] == 0

    # 达标骨架 → accepted True
    full = dict(metrics)
    full.update(
        {
            "completed_at_900s": 300,
            "completed_at_1800s": 300,
            "completed_at_end": 300,
            "terminal_failures": 0,
            "latency_ms": {
                "p50": 100,
                "p95": 5000,
                "p99": 20000,
                "max": 30000,
                "count": 301,
            },
            "max_active": 8,
            "max_active_in_process": 8,
            "duplicate_events": 0,
            "missing_events": 0,
            "fake_zero_snapshots": 0,
            "pool_acquire_timeouts": 0,
            "pool_checkout_wait_ms": {"p50": 0, "p95": 1, "max": 5},
        }
    )
    assert bench.evaluate_acceptance(full)["accepted"] is True


def test_target_database_with_existing_projection_data_refused(
    db, session_factory
):
    """安全门控之二：目标库任一 seed 写入表有数据即拒绝（投影表与非投影表均覆盖）。"""
    from datetime import datetime

    db.add(
        WorkCitationWorkProjectionState(
            project_id=1,
            work_id=901,
            operation="rebuild",
            request_reason="new_work",
            priority=1,
            status="pending",
            requested_generation=1,
            completed_generation=0,
            window_start_at=datetime(2026, 7, 1),
            requested_at=datetime(2026, 8, 1),
            projection_version=1,
        )
    )
    db.commit()
    ok, reason = bench._check_target_empty(session_factory)
    assert not ok, reason
    db.execute(delete(WorkCitationWorkProjectionState))
    db.commit()
    ok, reason = bench._check_target_empty(session_factory)
    assert ok, reason

    # seed 写入的非投影表（项目）有数据同样拒绝（不限于投影 5 表）
    db.add(MonitorProject(project_name="污染库", status="active"))
    db.commit()
    ok, reason = bench._check_target_empty(session_factory)
    assert not ok, reason


def test_check_target_empty_reads_expected_projection_tables(db, session_factory):
    """空库放行：seed 写入的全部表全空才允许写入。"""
    ok, reason = bench._check_target_empty(session_factory)
    assert ok, reason
    with session_factory() as s:
        assert (
            s.scalar(
                select(WorkCitationWorkProjectionState.work_id).limit(1)
            )
            is None
        )
        # 覆盖清单含全部 14 张 seed 写入表（9 张业务表 + 5 张投影表）
        assert len(bench._SEED_WRITE_TABLES) == 14
        assert "geo_monitor_project" in bench._SEED_WRITE_TABLES
        assert "geo_tracked_work" in bench._SEED_WRITE_TABLES
        assert "geo_observation_citation" in bench._SEED_WRITE_TABLES
        assert "geo_work_citation_daily" in bench._SEED_WRITE_TABLES


def test_pool_budget_exceeds_theoretical_concurrency_peak():
    """连接池预算覆盖并发峰值（8 Actor×2 连接 + 采样/派发/种子），
    max_active 指标仍独立强制 8 槽在飞上限（池大小与 SLA 解耦）。"""
    peak = bench._WORKERS * 2 + 3  # 8 Actor×2 连接 + 采样 + 派发 + 种子
    assert bench._POOL_SIZE + bench._POOL_MAX_OVERFLOW >= peak
    assert bench._POOL_SIZE >= bench._WORKERS * 2
    assert bench._POOL_TIMEOUT_SECONDS >= 30
    assert bench.acceptance_thresholds()["max_active"] == 8


def test_fault_work_ids_pick_is_deterministic_distinct_subset():
    """故障注入预选：均匀抽样、去重、确定性、不超过总数。"""
    ids = list(range(1000, 1300))
    picked = bench._pick_fault_work_ids(ids)
    assert len(picked) == 3
    assert picked <= set(ids)
    assert bench._pick_fault_work_ids(ids) == picked
    assert bench._pick_fault_work_ids([]) == set()
