"""PostgreSQL MVCC proof for one-transaction Run citation tracking."""

from __future__ import annotations

import threading
import time
from datetime import timedelta

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.id_generator_runtime import shutdown_id_generator
from app.core.timezone import now_store
from app.geo_monitoring.models import MonitorRun, TrackedWork, TrackedWorkUrlAlias
from app.geo_monitoring.services.citation_urls import build_citation_url_match_key
from app.geo_monitoring.services.work_citation_tracking import (
    compute_run_citation_snapshot,
)
from app.worker.actors import work_tracking as work_tracking_actor
from tests.geo_monitoring.agents.test_graph import _seed_run
from tests.geo_monitoring.observation_factories import init_segment_ids
from tests.migration_helpers import (
    default_migration_test_database_url,
    postgres_admin_url,
    postgres_server_reachable,
    recreate_migration_test_database,
    run_alembic,
)

pytestmark = pytest.mark.integration


@pytest.fixture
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
        shutdown_id_generator()
        engine.dispose()


def test_actor_snapshot_excludes_inventory_committed_after_claim_snapshot(
    postgres_sessions, monkeypatch
):
    """Break caught: claim commit lets aggregate see a later inventory commit."""
    init_segment_ids(postgres_sessions)
    with postgres_sessions() as db:
        seeded = _seed_run(db, platforms=("qwen_pg_tracking",))
        run = db.get(MonitorRun, seeded["run_id"])
        run.workflow_finalized_at = now_store()
        run.analysis_status = "completed"
        run.fact_integrity_status = "passed"
        run.citation_tracking_status = "pending"
        db.commit()

    writer_ready = threading.Event()
    actor_snapshot_ready = threading.Event()
    writer_committed = threading.Event()
    outcomes: dict[str, object] = {}
    original_compute = compute_run_citation_snapshot

    def pause_after_actor_snapshot(db, **kwargs):
        actor_snapshot_ready.set()
        assert writer_committed.wait(timeout=10)
        return original_compute(db, **kwargs)

    monkeypatch.setattr(work_tracking_actor, "SessionLocal", postgres_sessions)
    monkeypatch.setattr(
        work_tracking_actor,
        "compute_run_citation_snapshot",
        pause_after_actor_snapshot,
    )

    def writer() -> None:
        with postgres_sessions() as db:
            run = db.get(MonitorRun, seeded["run_id"])
            url = "https://example.com/committed-after-actor-snapshot"
            key = build_citation_url_match_key(url)
            assert key is not None
            visible_at = now_store() - timedelta(seconds=1)
            work = TrackedWork(
                project_id=run.project_id,
                tenant_id=run.tenant_id,
                title="late inventory",
                source_url=url,
                normalized_url=key.normalized_url,
                url_match_version=key.version,
                url_match_hash=key.sha256,
                normalized_domain="example.com",
                source_type="other",
                link_status="normal",
                created_at=visible_at,
                updated_at=visible_at,
            )
            db.add(work)
            db.flush()
            db.add(
                TrackedWorkUrlAlias(
                    project_id=run.project_id,
                    tenant_id=run.tenant_id,
                    work_id=work.id,
                    alias_type="submitted",
                    url=url,
                    normalized_url=key.normalized_url,
                    url_match_version=key.version,
                    url_match_hash=key.sha256,
                    discovered_at=visible_at,
                    created_at=visible_at,
                    updated_at=visible_at,
                )
            )
            db.flush()
            writer_ready.set()
            assert actor_snapshot_ready.wait(timeout=10)
            db.commit()
            writer_committed.set()

    def actor() -> None:
        try:
            work_tracking_actor.track_run_citations.fn(seeded["run_id"])
        except Exception as exc:  # pragma: no cover - surfaced by assertion
            outcomes["actor_error"] = exc

    writer_thread = threading.Thread(target=writer)
    writer_thread.start()
    assert writer_ready.wait(timeout=10)
    actor_thread = threading.Thread(target=actor)
    actor_thread.start()
    actor_thread.join(timeout=15)
    writer_thread.join(timeout=15)

    assert not actor_thread.is_alive()
    assert not writer_thread.is_alive()
    assert "actor_error" not in outcomes
    with postgres_sessions() as db:
        run = db.get(MonitorRun, seeded["run_id"])
        assert run.citation_tracking_status == "completed"
        assert run.result_json["citation_tracking"]["tracked_work_count"] == 0


def test_concurrent_actor_messages_execute_once_without_repeatable_read_conflict(
    postgres_sessions, monkeypatch
):
    """Break caught: duplicate Actor begins RR before claim and raises PG 40001."""
    init_segment_ids(postgres_sessions)
    with postgres_sessions() as db:
        seeded = _seed_run(db, platforms=("qwen_pg_duplicate",))
        run = db.get(MonitorRun, seeded["run_id"])
        run.workflow_finalized_at = now_store()
        run.analysis_status = "completed"
        run.fact_integrity_status = "passed"
        run.citation_tracking_status = "pending"
        db.commit()

    compute_entered = threading.Event()
    release_compute = threading.Event()
    compute_calls: list[int] = []
    actor_errors: list[Exception] = []

    def paused_compute(db, *, run_id, **kwargs):
        compute_calls.append(run_id)
        compute_entered.set()
        assert release_compute.wait(timeout=10)
        return compute_run_citation_snapshot(db, run_id=run_id, **kwargs)

    monkeypatch.setattr(work_tracking_actor, "SessionLocal", postgres_sessions)
    monkeypatch.setattr(
        work_tracking_actor,
        "compute_run_citation_snapshot",
        paused_compute,
    )

    def actor() -> None:
        try:
            work_tracking_actor.track_run_citations.fn(seeded["run_id"])
        except Exception as exc:  # pragma: no cover - surfaced by assertion
            actor_errors.append(exc)

    first = threading.Thread(target=actor)
    first.start()
    assert compute_entered.wait(timeout=10)

    # Phase A is committed and externally visible while Phase B is paused.
    with postgres_sessions() as db:
        visible = db.get(MonitorRun, seeded["run_id"])
        assert visible.citation_tracking_status == "running"
        assert visible.citation_tracking_started_at is None
        assert (
            visible.result_json["citation_tracking"]["attempt_count"] == 1
        )

    second = threading.Thread(target=actor)
    second.start()
    time.sleep(1.0)
    assert second.is_alive(), "duplicate message did not wait for the Run lock"

    release_compute.set()
    first.join(timeout=15)
    second.join(timeout=15)

    assert not first.is_alive()
    assert not second.is_alive()
    assert actor_errors == []
    assert compute_calls == [seeded["run_id"]]
    with postgres_sessions() as db:
        run = db.get(MonitorRun, seeded["run_id"])
        assert run.citation_tracking_status == "completed"
        assert run.result_json["citation_tracking"]["attempt_count"] == 1
