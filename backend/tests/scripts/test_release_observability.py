"""Task O10：上线验收与观测 helper 测试。"""

from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock

_SCRIPTS_DIR = Path(__file__).resolve().parents[2] / "scripts"
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

from app.geo_monitoring.models import (  # noqa: E402
    MonitorProject,
    MonitorRun,
    PromptSet,
    ProviderBatch,
    TrackedWork,
    TrackedWorkUrlAlias,
    WorkCitationProjectProjectionState,
    WorkCitationProjectionState,
    WorkCitationWorkProjectionState,
)
from app.geo_monitoring.observation_models import ObservationCitation  # noqa: E402
from app.geo_monitoring.services import analysis as analysis_models  # noqa: E402, F401
from app.geo_monitoring.services.analysis import AgentExecution  # noqa: E402
from release_observability import (  # noqa: E402
    DRAMATIQ_QUEUE_NAMES,
    PROJECTION_ALERT_RULES,
    aggregate_agent_llm_metrics,
    aggregate_projection_metrics,
    aggregate_provider_batch_metrics,
    aggregate_work_tracking_metrics,
    build_local_preflight_summary,
    inspect_analytics_cache,
    inspect_worker_queues,
    print_release_checklist,
    summarize_duration_ms,
)


def test_aggregate_work_tracking_metrics_reports_due_and_backfill(session_factory):
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    with session_factory() as db:
        db.add_all(
            [
                TrackedWork(
                    project_id=1,
                    title="到期作品",
                    source_url="https://example.com/due",
                    normalized_url="https://example.com/due",
                    url_match_hash="a" * 64,
                    normalized_domain="example.com",
                    next_check_at=now - timedelta(seconds=30),
                ),
                TrackedWork(
                    project_id=1,
                    title="未来作品",
                    source_url="https://example.com/future",
                    normalized_url="https://example.com/future",
                    url_match_hash="b" * 64,
                    normalized_domain="example.com",
                    next_check_at=now + timedelta(hours=1),
                ),
                ObservationCitation(
                    id=120000000001,
                    observation_id=120000000002,
                    citation_no=1,
                    url="https://example.com/due",
                    is_citation=True,
                ),
                ObservationCitation(
                    id=120000000003,
                    observation_id=120000000004,
                    citation_no=1,
                    url=None,
                    normalized_url="https://example.com/normalized-only",
                    is_citation=True,
                ),
            ]
        )
        db.commit()
        metrics = aggregate_work_tracking_metrics(db, now=now)

    assert metrics["active_work_count"] == 2
    assert metrics["due_total"] == 1
    assert metrics["oldest_due_lag_seconds"] >= 30
    assert metrics["citation_hash_backfill_remaining"] == 2
    assert metrics["orphan_alias_count"] == 0
    assert metrics["alias_project_mismatch_count"] == 0
    assert metrics["missing_submitted_alias_count"] == 2


def test_aggregate_work_tracking_metrics_reports_integrity_violations(
    session_factory,
):
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    with session_factory() as db:
        work = TrackedWork(
            project_id=1,
            title="缺少提交别名",
            source_url="https://example.com/missing",
            normalized_url="https://example.com/missing",
            url_match_hash="c" * 64,
            normalized_domain="example.com",
        )
        db.add(work)
        db.flush()
        db.add_all(
            [
                TrackedWorkUrlAlias(
                    project_id=1,
                    work_id=999999,
                    alias_type="submitted",
                    url="https://example.com/orphan",
                    normalized_url="https://example.com/orphan",
                    url_match_hash="d" * 64,
                    discovered_at=now,
                ),
                TrackedWorkUrlAlias(
                    project_id=2,
                    work_id=work.id,
                    alias_type="redirect",
                    url="https://example.com/mismatch",
                    normalized_url="https://example.com/mismatch",
                    url_match_hash="e" * 64,
                    discovered_at=now,
                ),
            ]
        )
        db.commit()
        metrics = aggregate_work_tracking_metrics(db, now=now)

    assert metrics["orphan_alias_count"] == 1
    assert metrics["alias_project_mismatch_count"] == 1
    assert metrics["missing_submitted_alias_count"] == 1


def test_print_release_checklist_includes_work_tracking_integrity_metrics(capsys):
    report = {
        "base_url": "http://test.invalid",
        "local_preflight": {
            "runtime_summary": {"app_env": "test"},
            "adapter_registry": {
                "registered_count": 0,
                "registered_codes": [],
                "credential_count_by_platform": {},
            },
            "preflight": {"infrastructure": {"dramatiq_broker": "stub"}},
        },
        "api_ready": None,
        "api_ready_error": None,
        "worker_queues": {"skipped": True, "reason": "test"},
        "analytics_cache": {},
        "work_tracking_metrics": {
            "active_work_count": 2,
            "due_total": 1,
            "oldest_due_lag_seconds": 30,
            "citation_hash_backfill_remaining": 4,
            "orphan_alias_count": 5,
            "alias_project_mismatch_count": 6,
            "missing_submitted_alias_count": 7,
        },
        "provider_batch_metrics": {
            "submitted": 0,
            "processing": 0,
            "completed": 0,
            "failed": 0,
            "poll_count_total": 0,
            "poll_count_max": 0,
        },
        "agent_llm_metrics": {
            "call_count": 0,
            "by_status": {},
            "failure_categories": {},
            "prompt_tokens_total": 0,
            "completion_tokens_total": 0,
            "duration_ms": summarize_duration_ms([]),
        },
        "blockers": [],
        "warnings": [],
    }

    print_release_checklist(report)

    output = capsys.readouterr().out
    assert "[Work Citation Tracking]" in output
    assert "orphan_alias_count: 5" in output
    assert "alias_project_mismatch_count: 6" in output
    assert "missing_submitted_alias_count: 7" in output


def test_build_local_preflight_summary_includes_adapter_registry(monkeypatch):
    monkeypatch.setenv("MOLIZHISHU_ENABLED", "false")
    monkeypatch.setenv("MOLIZHISHU_API_TOKEN", "")
    from app.core.config import get_settings

    get_settings.cache_clear()
    summary = build_local_preflight_summary(get_settings())

    assert "runtime_summary" in summary
    assert "adapter_registry" in summary
    assert "registered_count" in summary["adapter_registry"]
    assert isinstance(summary["adapter_registry"]["registered_codes"], list)
    get_settings.cache_clear()


def test_dramatiq_queue_names_include_analytics_cache():
    assert "analytics_cache" in DRAMATIQ_QUEUE_NAMES
    assert "optimization_analysis" in DRAMATIQ_QUEUE_NAMES
    assert "work_link_check" in DRAMATIQ_QUEUE_NAMES
    assert DRAMATIQ_QUEUE_NAMES == (
        "collection",
        "work_tracking",
        "work_link_check",
        "analysis",
        "report",
        "analytics_cache",
        "optimization_analysis",
        "skeleton_analysis",
        "article_generation",
    )


def test_release_observability_checks_skeleton_queue():
    assert "skeleton_analysis" in DRAMATIQ_QUEUE_NAMES


def test_release_observability_checks_article_generation_queue():
    assert "article_generation" in DRAMATIQ_QUEUE_NAMES


def test_inspect_worker_queues_skips_stub_broker():
    report = inspect_worker_queues("redis://localhost:6379/0", dramatiq_broker="stub")
    assert report["skipped"] is True
    assert report["queues"] == {name: None for name in DRAMATIQ_QUEUE_NAMES}


def test_inspect_worker_queues_reads_redis_depths(monkeypatch):
    client = MagicMock()
    client.llen.side_effect = [3, 1, 0, 0, 0, 0, 0, 0, 2, 0, 4, 1, 5, 2, 6, 3, 7, 4]
    monkeypatch.setattr(
        "release_observability._redis_client_from_url",
        lambda _url: client,
    )

    report = inspect_worker_queues("redis://localhost:6379/0", dramatiq_broker="redis")

    assert report["skipped"] is False
    assert report["queues"]["collection"] == {"pending": 3, "delayed": 1}
    assert report["queues"]["work_tracking"] == {"pending": 0, "delayed": 0}
    assert report["queues"]["work_link_check"] == {"pending": 0, "delayed": 0}
    assert report["queues"]["analysis"] == {"pending": 0, "delayed": 0}
    assert report["queues"]["report"] == {"pending": 2, "delayed": 0}
    assert report["queues"]["analytics_cache"] == {"pending": 4, "delayed": 1}
    assert report["queues"]["optimization_analysis"] == {"pending": 5, "delayed": 2}
    assert report["queues"]["skeleton_analysis"] == {"pending": 6, "delayed": 3}
    assert report["queues"]["article_generation"] == {
        "pending": 7,
        "delayed": 4,
    }
    client.close.assert_called_once()


def test_inspect_analytics_cache_reports_redacted_target_and_queue(monkeypatch):
    monkeypatch.setenv("ANALYTICS_CACHE_ENABLED", "true")
    monkeypatch.setenv("ANALYTICS_CACHE_REDIS_HOST", "cache.example.internal")
    monkeypatch.setenv("ANALYTICS_CACHE_REDIS_PORT", "6379")
    monkeypatch.setenv("ANALYTICS_CACHE_REDIS_DATABASE", "2")
    monkeypatch.setenv("ANALYTICS_CACHE_REDIS_PASSWORD", "super-secret")
    monkeypatch.setenv("ANALYTICS_CACHE_REDIS_USERNAME", "cache-user")
    from app.core.config import get_settings

    get_settings.cache_clear()
    settings = get_settings()

    monkeypatch.setattr(
        "release_observability.check_analytics_cache_ready",
        lambda **_kwargs: {
            "ok": True,
            "enabled": True,
            "optional": True,
            "target": {
                "host": "cache.example.internal",
                "port": 6379,
                "database": 2,
                "ssl": False,
            },
        },
    )
    monkeypatch.setattr(
        "release_observability.inspect_worker_queues",
        lambda *_args, **_kwargs: {
            "skipped": False,
            "queues": {
                "collection": {"pending": 0, "delayed": 0},
                "analysis": {"pending": 0, "delayed": 0},
                "report": {"pending": 0, "delayed": 0},
                "analytics_cache": {"pending": 7, "delayed": 2},
            },
        },
    )

    report = inspect_analytics_cache(settings)
    serialized = str(report)

    assert report["enabled"] is True
    assert report["connected"] is True
    assert report["target"] == {
        "host": "cache.example.internal",
        "port": 6379,
        "database": 2,
        "ssl": False,
    }
    assert report["pending"] == 7
    assert report["delayed"] == 2
    assert "super-secret" not in serialized
    assert "cache-user" not in serialized
    assert "password" not in serialized.lower()
    get_settings.cache_clear()


def test_aggregate_provider_batch_metrics_groups_status_and_poll_count(session_factory):
    with session_factory() as db:
        project = MonitorProject(project_name="O10-batch", status="active")
        db.add(project)
        db.flush()
        prompt_set = PromptSet(
            project_id=project.id,
            set_name="O10",
            version_no="v1",
            status="active",
        )
        db.add(prompt_set)
        db.flush()
        run = MonitorRun(
            run_no="RUN-O10-BATCH",
            project_id=project.id,
            prompt_set_id=prompt_set.id,
            prompt_set_version="v1",
            status="collecting",
            collection_source="molizhishu",
        )
        db.add(run)
        db.flush()
        db.add_all(
            [
                ProviderBatch(
                    run_id=run.id,
                    provider_name="molizhishu",
                    batch_no=1,
                    status="submitted",
                    raw_status_json={"poll_count": 2},
                ),
                ProviderBatch(
                    run_id=run.id,
                    provider_name="molizhishu",
                    batch_no=2,
                    status="processing",
                    raw_status_json={"poll_count": 5},
                ),
                ProviderBatch(
                    run_id=run.id,
                    provider_name="molizhishu",
                    batch_no=3,
                    status="completed",
                    raw_status_json={"poll_count": 1},
                ),
                ProviderBatch(
                    run_id=run.id,
                    provider_name="molizhishu",
                    batch_no=4,
                    status="failed",
                    raw_status_json={"poll_count": 7},
                ),
            ]
        )
        db.commit()

        metrics = aggregate_provider_batch_metrics(db)

    assert metrics["submitted"] == 1
    assert metrics["processing"] == 1
    assert metrics["completed"] == 1
    assert metrics["failed"] == 1
    assert metrics["poll_count_total"] == 15
    assert metrics["poll_count_max"] == 7


def test_aggregate_agent_llm_metrics_counts_tokens_and_failures(session_factory):
    started = datetime(2026, 6, 30, 8, 0, tzinfo=timezone.utc)
    finished = started + timedelta(seconds=2)
    with session_factory() as db:
        project = MonitorProject(project_name="O10-agent", status="active")
        db.add(project)
        db.flush()
        prompt_set = PromptSet(
            project_id=project.id,
            set_name="O10-agent",
            version_no="v1",
            status="active",
        )
        db.add(prompt_set)
        db.flush()
        run = MonitorRun(
            run_no="RUN-O10-AGENT",
            project_id=project.id,
            prompt_set_id=prompt_set.id,
            prompt_set_version="v1",
            status="analyzing",
        )
        db.add(run)
        db.flush()
        db.add_all(
            [
                AgentExecution(
                    run_id=run.id,
                    agent_code="source_domain_classifier",
                    status="success",
                    prompt_tokens=100,
                    completion_tokens=20,
                    started_at=started,
                    finished_at=finished,
                ),
                AgentExecution(
                    run_id=run.id,
                    agent_code="extract_brand_sentiment_phrases",
                    status="failed",
                    error_message="timeout: upstream LLM",
                    prompt_tokens=50,
                    completion_tokens=0,
                    started_at=started,
                    finished_at=finished,
                ),
            ]
        )
        db.commit()

        metrics = aggregate_agent_llm_metrics(db, run_id=run.id)

    assert metrics["call_count"] == 2
    assert metrics["by_status"]["success"] == 1
    assert metrics["by_status"]["failed"] == 1
    assert metrics["prompt_tokens_total"] == 150
    assert metrics["completion_tokens_total"] == 20
    assert "timeout: upstream LLM" in metrics["failure_categories"]
    assert metrics["duration_ms"]["count"] == 2
    assert metrics["duration_ms"]["max"] == 2000.0


def test_summarize_duration_ms_empty():
    assert summarize_duration_ms([]) == {"count": 0, "min": None, "max": None, "avg": None, "p50": None, "p95": None}


def test_aggregate_projection_metrics_reports_statuses_slots_barrier_and_cursor(
    session_factory,
):
    """Run/Work 各状态数、最老 pending、P0-P3 活动槽、租约过期、barrier 与维护游标延迟。"""
    from release_observability import aggregate_projection_metrics

    now = datetime.now(timezone.utc)
    old_pending = now - timedelta(minutes=40)
    with session_factory() as db:
        # Run 状态：pending（最老）/running 有效租约/running 过期租约/可重试失败/终态失败
        db.add_all(
            [
                WorkCitationProjectionState(
                    project_id=1,
                    run_id=7001,
                    status="pending",
                    projection_version=1,
                    project_timezone_snapshot="Asia/Shanghai",
                    created_at=old_pending,
                ),
                WorkCitationProjectionState(
                    project_id=1,
                    run_id=7002,
                    status="running",
                    projection_version=1,
                    project_timezone_snapshot="Asia/Shanghai",
                    lease_until=now + timedelta(minutes=5),
                ),
                WorkCitationProjectionState(
                    project_id=1,
                    run_id=7003,
                    status="running",
                    projection_version=1,
                    project_timezone_snapshot="Asia/Shanghai",
                    lease_until=now - timedelta(seconds=30),
                ),
                WorkCitationProjectionState(
                    project_id=1,
                    run_id=7004,
                    status="failed",
                    projection_version=1,
                    project_timezone_snapshot="Asia/Shanghai",
                    attempt_count=2,
                    error_code="projection_lock_timeout",
                ),
                WorkCitationProjectionState(
                    project_id=1,
                    run_id=7005,
                    status="failed",
                    projection_version=1,
                    project_timezone_snapshot="Asia/Shanghai",
                    attempt_count=4,
                    error_code="projection_database_error",
                ),
            ]
        )
        # Work 状态：pending/running P1/P2/P3 有效租约/过期租约/锁超时失败
        db.add_all(
            [
                WorkCitationWorkProjectionState(
                    project_id=2,
                    work_id=7101,
                    operation="rebuild",
                    request_reason="new_work",
                    priority=1,
                    status="pending",
                    requested_generation=1,
                    completed_generation=0,
                    window_start_at=old_pending - timedelta(days=30),
                    requested_at=old_pending,
                    projection_version=1,
                    dispatch_not_before=old_pending,
                ),
                WorkCitationWorkProjectionState(
                    project_id=2,
                    work_id=7102,
                    operation="rebuild",
                    request_reason="new_work",
                    priority=1,
                    status="running",
                    requested_generation=1,
                    completed_generation=0,
                    window_start_at=old_pending - timedelta(days=30),
                    requested_at=old_pending,
                    projection_version=1,
                    dispatch_not_before=old_pending,
                    lease_until=now + timedelta(minutes=5),
                ),
                WorkCitationWorkProjectionState(
                    project_id=2,
                    work_id=7103,
                    operation="rebuild",
                    request_reason="new_work",
                    priority=2,
                    status="running",
                    requested_generation=1,
                    completed_generation=0,
                    window_start_at=old_pending - timedelta(days=30),
                    requested_at=old_pending,
                    projection_version=1,
                    dispatch_not_before=old_pending,
                    lease_until=now + timedelta(minutes=5),
                ),
                WorkCitationWorkProjectionState(
                    project_id=2,
                    work_id=7104,
                    operation="rebuild",
                    request_reason="new_work",
                    priority=3,
                    status="running",
                    requested_generation=1,
                    completed_generation=0,
                    window_start_at=old_pending - timedelta(days=30),
                    requested_at=old_pending,
                    projection_version=1,
                    dispatch_not_before=old_pending,
                    lease_until=now + timedelta(minutes=5),
                ),
                WorkCitationWorkProjectionState(
                    project_id=2,
                    work_id=7105,
                    operation="rebuild",
                    request_reason="new_work",
                    priority=3,
                    status="dispatched",
                    requested_generation=1,
                    completed_generation=0,
                    window_start_at=old_pending - timedelta(days=30),
                    requested_at=old_pending,
                    projection_version=1,
                    dispatch_not_before=old_pending,
                    lease_until=now - timedelta(seconds=60),
                ),
                WorkCitationWorkProjectionState(
                    project_id=2,
                    work_id=7106,
                    operation="rebuild",
                    request_reason="new_work",
                    priority=1,
                    status="failed",
                    requested_generation=1,
                    completed_generation=0,
                    window_start_at=old_pending - timedelta(days=30),
                    requested_at=old_pending,
                    projection_version=1,
                    dispatch_not_before=old_pending,
                    attempt_count=1,
                    error_code="projection_lock_timeout",
                ),
            ]
        )
        # 项目控制行：激活 barrier（等待中的 Run 状态）与 3 天前的水位
        db.add_all(
            [
                WorkCitationProjectProjectionState(
                    project_id=3,
                    run_barrier_active=True,
                    run_barrier_run_state_id=7001,
                    run_barrier_token="b" * 32,
                    run_barrier_lease_until=now + timedelta(minutes=5),
                ),
                WorkCitationProjectProjectionState(
                    project_id=0,
                    reconcile_watermark_at=now - timedelta(days=3),
                    last_maintenance_at=now - timedelta(days=3),
                    run_cursor_completed_at=now - timedelta(days=3),
                    work_cursor_id=999,
                ),
            ]
        )
        db.commit()
        metrics = aggregate_projection_metrics(db, now=now)

    assert metrics["run"]["pending"] == 1
    assert metrics["run"]["running"] == 2
    assert metrics["run"]["retryable_failed"] == 1
    assert metrics["run"]["terminal_failed"] == 1
    assert metrics["run"]["oldest_pending_seconds"] >= 40 * 60
    assert metrics["run"]["active_slots"] == 1
    assert metrics["run"]["expired_lease"] == 1
    assert metrics["run"]["lock_timeout_failed"] == 1

    assert metrics["work"]["pending"] == 1
    assert metrics["work"]["running"] == 3
    assert metrics["work"]["retryable_failed"] == 1
    assert metrics["work"]["terminal_failed"] == 0
    assert metrics["work"]["oldest_pending_seconds"] >= 40 * 60
    assert metrics["work"]["active_slots_by_priority"] == {1: 1, 2: 1, 3: 1}
    assert metrics["work"]["expired_lease"] == 1
    assert metrics["work"]["lock_timeout_failed"] == 1

    assert metrics["barrier"]["active_count"] == 1
    assert metrics["barrier"]["max_wait_seconds"] >= 40 * 60
    assert metrics["maintenance"]["cursor_lag_seconds"] >= 3 * 24 * 3600
    assert metrics["maintenance"]["work_cursor_id"] == 999
    assert metrics["capacity"]["max_in_flight"] == 8
    assert metrics["capacity"]["active_slots_total"] == 4
    assert metrics["capacity"]["free_slots"] == 4
    assert metrics["capacity"]["pending_backlog"] == 2


def test_projection_alert_rules_cover_design_thresholds():
    """告警规则固定为设计 §14.3 的精确阈值。"""
    expected_rules = (
        "P0/P1 最老 pending 15 分钟警告、30 分钟严重",
        "Work Actor P95 连续 15 分钟超过 20 秒警告",
        "5 分钟锁超时率超过 2% 警告",
        "15 分钟有效租约过期率超过 5% 警告",
        "8 槽占满且 backlog 增长 10 分钟容量告警",
        "有 backlog 且空槽超过 5 秒严重",
        "排除同项目 P0 barrier 窗口后，P1 可运行却低于 7 槽超过 30 秒警告",
        "维护游标两天未推进严重",
    )
    assert tuple(PROJECTION_ALERT_RULES.values()) == expected_rules


def test_print_release_checklist_includes_projection_metrics_and_alert_rules(capsys):
    report = {
        "base_url": "http://test.invalid",
        "local_preflight": {
            "runtime_summary": {"app_env": "test"},
            "adapter_registry": {
                "registered_count": 0,
                "registered_codes": [],
                "credential_count_by_platform": {},
            },
            "preflight": {"infrastructure": {"dramatiq_broker": "stub"}},
        },
        "api_ready": None,
        "api_ready_error": None,
        "worker_queues": {"skipped": True, "reason": "test"},
        "analytics_cache": {},
        "work_tracking_metrics": {
            "active_work_count": 0,
            "due_total": 0,
            "oldest_due_lag_seconds": 0,
            "citation_hash_backfill_remaining": 0,
            "orphan_alias_count": 0,
            "alias_project_mismatch_count": 0,
            "missing_submitted_alias_count": 0,
        },
        "projection_metrics": {
            "run": {
                "pending": 1,
                "running": 2,
                "retryable_failed": 1,
                "terminal_failed": 1,
                "oldest_pending_seconds": 2400,
                "active_slots": 1,
                "expired_lease": 1,
                "lock_timeout_failed": 1,
            },
            "work": {
                "pending": 1,
                "running": 3,
                "retryable_failed": 1,
                "terminal_failed": 0,
                "oldest_pending_seconds": 2500,
                "active_slots_by_priority": {1: 1, 2: 1, 3: 1},
                "expired_lease": 1,
                "lock_timeout_failed": 1,
            },
            "barrier": {
                "active_count": 1,
                "max_wait_seconds": 2400,
                "total_wait_seconds": 2400,
            },
            "maintenance": {
                "cursor_lag_seconds": 259200,
                "reconcile_watermark_at": None,
                "last_maintenance_at": None,
                "run_cursor_completed_at": None,
                "work_cursor_id": None,
            },
            "capacity": {
                "max_in_flight": 8,
                "active_slots_total": 4,
                "free_slots": 4,
                "pending_backlog": 2,
            },
        },
        "projection_alert_rules": PROJECTION_ALERT_RULES,
        "provider_batch_metrics": {
            "submitted": 0,
            "processing": 0,
            "completed": 0,
            "failed": 0,
            "poll_count_total": 0,
            "poll_count_max": 0,
        },
        "agent_llm_metrics": {
            "call_count": 0,
            "by_status": {},
            "failure_categories": {},
            "prompt_tokens_total": 0,
            "completion_tokens_total": 0,
            "duration_ms": summarize_duration_ms([]),
        },
        "blockers": [],
        "warnings": [],
    }

    print_release_checklist(report)

    output = capsys.readouterr().out
    assert "[Work Citation Projection]" in output
    assert "run.pending: 1" in output
    assert "run.retryable_failed: 1" in output
    assert "run.terminal_failed: 1" in output
    assert "work.active_slots_by_priority: {1: 1, 2: 1, 3: 1}" in output
    assert "barrier.active_count: 1" in output
    assert "maintenance.cursor_lag_seconds: 259200" in output
    assert "capacity.free_slots: 4" in output
    assert "[Projection Alert Rules]" in output
    for rule in PROJECTION_ALERT_RULES.values():
        assert rule in output


def test_run_api_full_test_script_exposes_release_flags():
    from pathlib import Path

    source = (
        Path(__file__).resolve().parents[2]
        / "scripts"
        / "run_api_full_test.py"
    ).read_text(encoding="utf-8")
    for token in (
        "--base-url",
        "--release-checklist-only",
        "release_observability",
        "build_release_checklist",
        "run_release_checklist_phase",
    ):
        assert token in source, f"missing run_api_full_test flag/helper: {token}"
