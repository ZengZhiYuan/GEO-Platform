"""PostgreSQL two-session proof for the Run workflow persistence barrier."""

from __future__ import annotations

import threading
import time
from datetime import datetime

import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker

from app.geo_monitoring.adapters.base import PlatformAnswer
from app.geo_monitoring.models import MonitorRun, ProviderBatch
from app.geo_monitoring.observation_models import (
    CollectionAttempt,
    Observation,
    ObservationCitation,
)
from app.geo_monitoring.services import collection as collection_service
from app.geo_monitoring.services import run_finalization
from tests.geo_monitoring.observation_factories import seed_observation_with_attempt
from tests.migration_helpers import (
    default_migration_test_database_url,
    postgres_admin_url,
    postgres_server_reachable,
    recreate_migration_test_database,
    run_alembic,
)

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def migrated_head_database():
    database_url = default_migration_test_database_url()
    admin_url = postgres_admin_url(database_url)
    if not postgres_server_reachable(admin_url):
        pytest.skip(
            "PostgreSQL unavailable. Start `docker compose up -d postgres` or set "
            "MIGRATION_TEST_DATABASE_URL to a reachable test database."
        )
    recreate_migration_test_database(database_url)
    result = run_alembic(database_url, "upgrade", "head")
    assert result.returncode == 0, result.stderr or result.stdout
    return database_url


@pytest.fixture
def postgres_sessions(migrated_head_database):
    engine = create_engine(migrated_head_database, pool_pre_ping=True)
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    try:
        yield factory
    finally:
        collection_service.reset_runtime()
        engine.dispose()


def _configure_runtime(session_factory) -> None:
    collection_service.configure_runtime(
        collection_service.build_default_runtime(session_factory=session_factory)
    )


def _snapshot(db, seeded: dict) -> collection_service.ObservationSnapshot:
    observation = db.get(Observation, seeded["observation_id"])
    attempt = db.get(CollectionAttempt, seeded["attempt_id"])
    return collection_service.ObservationSnapshot(
        observation_id=observation.id,
        run_id=observation.run_id,
        prompt_id=observation.prompt_id,
        platform_code=observation.platform_code,
        prompt_text="barrier",
        model_name="model",
        project_id=observation.project_id,
        collection_source="molizhishu",
        provider_mode=attempt.provider_mode,
        provider_screenshot=0,
        region_code=None,
        fact_schema_version=1,
        request_id=f"observation-{observation.id}",
        reclaim=False,
        attempt_id=attempt.id,
        attempt_no=attempt.attempt_no,
    )


def _answer() -> PlatformAnswer:
    return PlatformAnswer(
        text="writer committed before finalize",
        citations=[],
        model="model",
        usage={},
        latency_ms=1,
        provider_request_id="provider-result",
        raw_response={"ok": True},
    )


def test_writer_lock_makes_finalize_wait_and_observe_terminal_fact(
    postgres_sessions, monkeypatch
):
    """Break caught: finalize can overtake a writer that already owns the Run lock."""
    _configure_runtime(postgres_sessions)
    with postgres_sessions() as db:
        seeded = seed_observation_with_attempt(
            db,
            run_no="RUN-PG-WRITER-FIRST",
            task_id="pg-writer-task",
            subtask_id="pg-writer-subtask",
            platform_code="pg_writer_first",
            project_name="PG writer first",
        )
        snapshot = _snapshot(db, seeded)

    writer_locked = threading.Event()
    release_writer = threading.Event()
    original_lock = collection_service._lock_observation_write_context

    def pause_after_writer_lock(db, observation_id):
        context = original_lock(db, observation_id)
        if context is not None:
            writer_locked.set()
            assert release_writer.wait(timeout=10)
        return context

    monkeypatch.setattr(
        collection_service,
        "_lock_observation_write_context",
        pause_after_writer_lock,
    )
    monkeypatch.setattr(
        "app.worker.actors.analysis.maybe_enqueue_run_analysis",
        lambda *_args, **_kwargs: False,
    )
    outcomes: dict[str, object] = {}

    def writer() -> None:
        outcomes["writer"] = collection_service.persist_observation_success(
            snapshot, _answer()
        )

    def finalizer() -> None:
        with postgres_sessions() as db:
            outcomes["finalize"] = run_finalization.finalize_run_workflow(
                db, seeded["run_id"]
            )

    writer_thread = threading.Thread(target=writer)
    writer_thread.start()
    assert writer_locked.wait(timeout=10)
    finalize_thread = threading.Thread(target=finalizer)
    finalize_thread.start()
    time.sleep(1.0)
    assert finalize_thread.is_alive(), "finalize did not wait for the writer Run lock"

    release_writer.set()
    writer_thread.join(timeout=15)
    finalize_thread.join(timeout=15)
    assert not writer_thread.is_alive()
    assert not finalize_thread.is_alive()
    assert outcomes["writer"] is True

    with postgres_sessions() as db:
        run = db.get(MonitorRun, seeded["run_id"])
        observation = db.get(Observation, seeded["observation_id"])
        attempt = db.get(CollectionAttempt, seeded["attempt_id"])
        assert run.workflow_finalized_at is not None
        assert run.collection_status == "completed"
        assert observation.status == "success"
        assert attempt.provider_status == "success"


def test_finalize_lock_makes_late_callback_wait_then_ignore(
    postgres_sessions, monkeypatch
):
    """Break caught: a late callback can mutate facts after finalize owns the Run lock."""
    _configure_runtime(postgres_sessions)
    with postgres_sessions() as db:
        seeded = seed_observation_with_attempt(
            db,
            run_no="RUN-PG-FINALIZE-FIRST",
            task_id="pg-finalize-task",
            subtask_id="pg-finalize-subtask",
            platform_code="pg_finalize_first",
            observation_status="failed",
            project_name="PG finalize first",
        )
        attempt = db.get(CollectionAttempt, seeded["attempt_id"])
        attempt.provider_status = "failed"
        attempt.error_code = "pending"
        attempt.error_message = "molizhishu batch poll limit exceeded"
        batch_completed_at = datetime(2026, 8, 11, 12, 0, 0)
        batch = ProviderBatch(
            run_id=seeded["run_id"],
            provider_name="molizhishu",
            provider_task_id=seeded["provider_task_id"],
            batch_no=1,
            status="failed",
            total_items=1,
            completed_items=0,
            failed_items=1,
            completed_at=batch_completed_at,
            raw_result_json={"before": "finalization"},
        )
        db.add(batch)
        db.flush()
        attempt.provider_batch_id = batch.id
        seeded["batch_id"] = batch.id
        seeded["batch_completed_at"] = batch_completed_at
        db.commit()

    finalizer_locked = threading.Event()
    release_finalizer = threading.Event()
    original_locked_run = run_finalization._locked_visible_run

    def pause_after_finalizer_lock(db, run_id):
        run = original_locked_run(db, run_id)
        finalizer_locked.set()
        assert release_finalizer.wait(timeout=10)
        return run

    monkeypatch.setattr(
        run_finalization,
        "_locked_visible_run",
        pause_after_finalizer_lock,
    )
    monkeypatch.setattr(
        "app.worker.actors.analysis.maybe_enqueue_run_analysis",
        lambda *_args, **_kwargs: False,
    )
    outcomes: dict[str, object] = {}

    def finalizer() -> None:
        with postgres_sessions() as db:
            outcomes["finalize"] = run_finalization.finalize_run_workflow(
                db, seeded["run_id"]
            )

    def late_callback() -> None:
        with postgres_sessions() as db:
            outcomes["callback"] = collection_service.handle_molizhishu_callback(
                db,
                {
                    "taskId": seeded["provider_task_id"],
                    "subTaskList": [
                        {
                            "subTaskId": seeded["provider_subtask_id"],
                            "status": "completed",
                            "answerContent": "too late",
                            "citationList": [
                                {"url": "https://example.com/late"}
                            ],
                        }
                    ],
                },
            )

    finalize_thread = threading.Thread(target=finalizer)
    finalize_thread.start()
    assert finalizer_locked.wait(timeout=10)
    callback_thread = threading.Thread(target=late_callback)
    callback_thread.start()
    time.sleep(1.0)
    assert callback_thread.is_alive(), "late callback did not wait for finalizer Run lock"

    release_finalizer.set()
    finalize_thread.join(timeout=15)
    callback_thread.join(timeout=15)
    assert not finalize_thread.is_alive()
    assert not callback_thread.is_alive()
    callback_result = outcomes["callback"]
    assert callback_result.outcome == "ignored"
    assert callback_result.message == "run workflow finalized"

    with postgres_sessions() as db:
        observation = db.get(Observation, seeded["observation_id"])
        attempt = db.get(CollectionAttempt, seeded["attempt_id"])
        batch = db.get(ProviderBatch, seeded["batch_id"])
        citation_count = db.scalar(
            select(func.count())
            .select_from(ObservationCitation)
            .where(ObservationCitation.observation_id == observation.id)
        )
        assert observation.status == "failed"
        assert observation.raw_text is None
        assert attempt.provider_status == "failed"
        assert citation_count == 0
        assert batch.status == "failed"
        assert batch.completed_items == 0
        assert batch.failed_items == 1
        assert batch.raw_result_json == {"before": "finalization"}
        assert batch.completed_at == seeded["batch_completed_at"]


def test_analysis_persist_run_lock_makes_project_delete_wait(
    postgres_sessions, monkeypatch
):
    """Persist-wins: deletion waits for the Run result transaction, then soft-deletes."""
    from app.core.timezone import now_store
    from app.geo_monitoring.agents import nodes as analysis_nodes
    from app.geo_monitoring.observation_models import PlatformInsight
    from app.geo_monitoring.services import projects as project_service

    with postgres_sessions() as db:
        seeded = seed_observation_with_attempt(
            db,
            run_no="RUN-PG-ANALYSIS-PERSIST-FIRST",
            task_id="pg-analysis-task",
            subtask_id="pg-analysis-subtask",
            platform_code="pg_analysis_persist_first",
            observation_status="success",
            project_name="PG analysis persist first",
        )
        run = db.get(MonitorRun, seeded["run_id"])
        run.status = "completed"
        run.collection_status = "completed"
        run.analysis_status = "running"
        run.citation_tracking_status = "completed"
        run.workflow_finalized_at = now_store()
        run.valid_answer_count = 1
        db.commit()

    persist_locked = threading.Event()
    release_persist = threading.Event()
    original_lock = analysis_nodes._locked_analysis_run

    def pause_after_persist_lock(db, run_id):
        run = original_lock(db, run_id)
        if run is not None:
            persist_locked.set()
            assert release_persist.wait(timeout=10)
        return run

    monkeypatch.setattr(
        analysis_nodes,
        "_locked_analysis_run",
        pause_after_persist_lock,
    )
    outcomes: dict[str, object] = {}

    def persist() -> None:
        with postgres_sessions() as db:
            outcomes["persist"] = analysis_nodes.persist_results(
                {
                    "run_id": seeded["run_id"],
                    "analysis_status": "completed",
                    "platform_codes": [seeded["platform_code"]],
                    "platform_metrics": {
                        seeded["platform_code"]: {"answer_count": 1}
                    },
                    "platform_insights": {
                        seeded["platform_code"]: {"summary": "persist won"}
                    },
                    "platform_failures": {},
                    "execution_records": [],
                    "stage_durations_ms": {},
                },
                db=db,
            )

    def delete_project() -> None:
        with postgres_sessions() as db:
            project_service.delete_project(db, seeded["project_id"])
            outcomes["deleted"] = True

    persist_thread = threading.Thread(target=persist)
    persist_thread.start()
    assert persist_locked.wait(timeout=10)
    delete_thread = threading.Thread(target=delete_project)
    delete_thread.start()
    time.sleep(1.0)
    assert delete_thread.is_alive(), "project deletion did not wait for Run lock"

    release_persist.set()
    persist_thread.join(timeout=15)
    delete_thread.join(timeout=15)
    assert not persist_thread.is_alive()
    assert not delete_thread.is_alive()
    assert outcomes["persist"]["analysis_status"] == "completed"
    assert outcomes["deleted"] is True

    with postgres_sessions() as db:
        run = db.get(MonitorRun, seeded["run_id"])
        insight_count = db.scalar(
            select(func.count())
            .select_from(PlatformInsight)
            .where(PlatformInsight.run_id == run.id)
        )
        assert run.is_deleted is True
        assert run.analysis_status == "completed"
        assert insight_count == 1


def test_integrity_failed_followup_ignores_run_after_project_delete_commits(
    postgres_sessions, monkeypatch
):
    """Delete-wins audit survives an integrity-failed Actor follow-up write."""
    from app.core.timezone import now_store
    from app.geo_monitoring.observation_models import CURRENT_FACT_SCHEMA_VERSION
    from app.geo_monitoring.services import projects as project_service
    from app.worker.actors import analysis as analysis_actor

    with postgres_sessions() as db:
        seeded = seed_observation_with_attempt(
            db,
            run_no="RUN-PG-INTEGRITY-FOLLOWUP-DELETE",
            task_id="pg-integrity-followup-task",
            subtask_id="pg-integrity-followup-subtask",
            platform_code="pg_integrity_followup_delete",
            observation_status="success",
            project_name="PG integrity followup delete",
        )
        run = db.get(MonitorRun, seeded["run_id"])
        run.status = "completed"
        run.collection_status = "completed"
        run.analysis_status = "pending"
        run.citation_tracking_status = "pending"
        run.workflow_finalized_at = now_store()
        run.valid_answer_count = 1
        run.fact_schema_version = CURRENT_FACT_SCHEMA_VERSION
        run.fact_integrity_status = "pending"
        db.commit()

    integrity_published = threading.Event()
    delete_done = threading.Event()
    outcomes: dict[str, object] = {}

    def fake_analysis(db, run_id, **_kwargs):
        run = db.get(MonitorRun, run_id)
        run.analysis_status = "completed"
        db.commit()
        return {"analysis_status": "completed", "skip_reason": None}

    def publish_then_wait_for_delete(db, run_id):
        published_run = db.get(MonitorRun, run_id)
        published_run.fact_integrity_status = "failed"
        db.commit()
        integrity_published.set()
        assert delete_done.wait(timeout=10)
        return published_run

    monkeypatch.setattr(analysis_actor, "resolve_agent_llm_client", lambda: object())
    monkeypatch.setattr(analysis_actor, "run_analysis", fake_analysis)
    monkeypatch.setattr(
        analysis_actor,
        "publish_run_after_integrity_check",
        publish_then_wait_for_delete,
    )
    analysis_actor.configure_session_factory(postgres_sessions)

    def analyze() -> None:
        analysis_actor.analyze_run.fn(seeded["run_id"])
        outcomes["analyzed"] = True

    def delete_project() -> None:
        with postgres_sessions() as db:
            project_service.delete_project(db, seeded["project_id"])
        outcomes["deleted"] = True
        delete_done.set()

    try:
        actor_thread = threading.Thread(target=analyze)
        actor_thread.start()
        assert integrity_published.wait(timeout=10)

        delete_thread = threading.Thread(target=delete_project)
        delete_thread.start()
        delete_thread.join(timeout=15)
        assert not delete_thread.is_alive()
        assert delete_done.is_set()

        actor_thread.join(timeout=15)
        assert not actor_thread.is_alive()
        assert outcomes == {"analyzed": True, "deleted": True}
    finally:
        analysis_actor.reset_session_factory()

    with postgres_sessions() as db:
        run = db.get(MonitorRun, seeded["run_id"])
        assert run.is_deleted is True
        assert run.citation_tracking_status == "skipped"
        assert run.result_json["citation_tracking"]["skip_reason"] == "run_cancelled"


def test_integrity_audit_run_lock_prevents_stale_report_revoking_new_round(
    postgres_sessions, monkeypatch
):
    """Old audit results must serialize before a newer passed analysis round."""
    from app.core.timezone import now_store
    from app.geo_monitoring.services import fact_integrity

    with postgres_sessions() as db:
        seeded = seed_observation_with_attempt(
            db,
            run_no="RUN-PG-INTEGRITY-AUDIT-ROUND",
            task_id="pg-integrity-audit-task",
            subtask_id="pg-integrity-audit-subtask",
            platform_code="pg_integrity_audit_round",
            observation_status="success",
            project_name="PG integrity audit round",
        )
        run = db.get(MonitorRun, seeded["run_id"])
        now = now_store()
        run.status = "completed"
        run.collection_status = "completed"
        run.analysis_status = "completed"
        run.workflow_finalized_at = now
        run.completed_at = now
        run.fact_integrity_status = "passed"
        run.fact_integrity_checked_at = now
        run.citation_tracking_status = "completed"
        run.citation_tracking_started_at = now
        run.citation_tracking_finished_at = now
        run.expected_query_count = 2  # Old round is corrupt: only one Observation exists.
        run.result_json = {
            "citation_tracking": {
                "attempt_count": 1,
                "citation_count": 1,
                "tracked_work_count": 1,
            }
        }
        db.commit()

    audit_report_ready = threading.Event()
    release_audit = threading.Event()
    new_round_committed = threading.Event()
    original_validate = fact_integrity.validate_run_fact_integrity
    pause_once = threading.Event()

    def validate_then_pause(db, run_id):
        report = original_validate(db, run_id)
        if run_id == seeded["run_id"] and not pause_once.is_set():
            pause_once.set()
            assert report.passed is False
            audit_report_ready.set()
            assert release_audit.wait(timeout=10)
        return report

    monkeypatch.setattr(
        fact_integrity,
        "validate_run_fact_integrity",
        validate_then_pause,
    )
    monkeypatch.setattr(
        fact_integrity,
        "invalidate_project_scope_cache",
        lambda _project_id: None,
    )
    outcomes: dict[str, object] = {}
    errors: list[BaseException] = []

    def audit() -> None:
        try:
            with postgres_sessions() as db:
                outcomes["audit"] = fact_integrity.audit_recent_eligible_run_integrity(
                    db, within_hours=24
                )
        except BaseException as exc:  # pragma: no cover - surfaced below
            errors.append(exc)

    def publish_new_round() -> None:
        try:
            with postgres_sessions() as db:
                run = db.execute(
                    select(MonitorRun)
                    .where(MonitorRun.id == seeded["run_id"])
                    .with_for_update()
                ).scalar_one()
                run.expected_query_count = 1
                run.analysis_status = "completed"
                run.fact_integrity_status = "passed"
                run.fact_integrity_checked_at = now_store()
                run.citation_tracking_status = "completed"
                run.result_json = {
                    "citation_tracking": {
                        "attempt_count": 2,
                        "citation_count": 1,
                        "tracked_work_count": 1,
                    }
                }
                db.commit()
                new_round_committed.set()
        except BaseException as exc:  # pragma: no cover - surfaced below
            errors.append(exc)

    audit_thread = threading.Thread(target=audit)
    audit_thread.start()
    assert audit_report_ready.wait(timeout=10)

    new_round_thread = threading.Thread(target=publish_new_round)
    new_round_thread.start()
    committed_before_audit_release = new_round_committed.wait(timeout=1.0)

    release_audit.set()
    audit_thread.join(timeout=15)
    new_round_thread.join(timeout=15)
    assert not audit_thread.is_alive()
    assert not new_round_thread.is_alive()
    assert errors == []
    assert committed_before_audit_release is False, (
        "new round did not wait for the audit Run lock"
    )

    with postgres_sessions() as db:
        run = db.get(MonitorRun, seeded["run_id"])
        assert run.fact_integrity_status == "passed"
        assert run.citation_tracking_status == "completed"
        assert run.result_json["citation_tracking"]["attempt_count"] == 2
