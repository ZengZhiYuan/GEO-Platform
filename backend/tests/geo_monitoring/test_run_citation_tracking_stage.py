from datetime import timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.core.id_generator_runtime import next_segment_id
from app.core.timezone import now_store
from app.geo_monitoring.models import (
    MonitorProject,
    MonitorRun,
    TrackedWork,
    TrackedWorkUrlAlias,
)
from app.geo_monitoring.observation_models import Observation, ObservationCitation
from app.geo_monitoring.services.citation_urls import build_citation_url_match_key
from app.geo_monitoring.services import run_citation_tracking as tracking_service
from app.geo_monitoring.services.run_citation_tracking import (
    build_tracking_payload,
    claim_tracking_run,
    complete_tracking_run,
    fail_tracking_run,
    mark_tracking_skipped,
    maybe_enqueue_tracking,
    reset_failed_tracking_for_retry,
    start_tracking_snapshot,
)
from app.geo_monitoring.services.work_citation_tracking import (
    compute_run_citation_snapshot,
)
from tests.geo_monitoring.agents.test_graph import _seed_run


def _add_work(
    db,
    *,
    project_id: int,
    url: str,
    visible_at,
    tenant_id: int | None = None,
) -> TrackedWork:
    key = build_citation_url_match_key(url)
    assert key is not None
    work = TrackedWork(
        project_id=project_id,
        title=url,
        source_url=url,
        normalized_url=key.normalized_url,
        url_match_version=key.version,
        url_match_hash=key.sha256,
        normalized_domain="example.com",
        source_name="example.com",
        source_type="other",
        link_status="normal",
        tenant_id=tenant_id,
        created_at=visible_at,
        updated_at=visible_at,
    )
    db.add(work)
    db.flush()
    db.add(
        TrackedWorkUrlAlias(
            project_id=project_id,
            work_id=work.id,
            alias_type="submitted",
            url=url,
            normalized_url=key.normalized_url,
            url_match_version=key.version,
            url_match_hash=key.sha256,
            discovered_at=visible_at,
            tenant_id=tenant_id,
            created_at=visible_at,
            updated_at=visible_at,
        )
    )
    db.flush()
    return work


def _add_citation(db, observation: Observation, *, url: str, citation_no: int) -> None:
    key = build_citation_url_match_key(url)
    assert key is not None
    db.add(
        ObservationCitation(
            id=next_segment_id(),
            observation_id=observation.id,
            citation_no=citation_no,
            url=url,
            normalized_url=key.normalized_url,
            normalized_domain="example.com",
            url_match_version=key.version,
            url_match_hash=key.sha256,
            is_citation=True,
        )
    )
    db.flush()


def test_run_snapshot_excludes_matching_citations_from_another_run(db):
    """Break caught: Run A snapshot accidentally aggregates project-wide citations."""
    seeded = _seed_run(db, platforms=("qwen",))
    run_a = db.get(MonitorRun, seeded["run_id"])
    observation_a = db.scalar(select(Observation).where(Observation.run_id == run_a.id))
    assert observation_a is not None
    boundary = now_store()
    first_url = "https://example.com/run-a"
    second_url = "https://example.com/run-b"
    _add_work(db, project_id=run_a.project_id, url=first_url, visible_at=boundary)
    _add_work(db, project_id=run_a.project_id, url=second_url, visible_at=boundary)
    _add_citation(db, observation_a, url=first_url, citation_no=1)

    run_b = MonitorRun(
        run_no="RUN-ANALYSIS-2",
        project_id=run_a.project_id,
        prompt_set_id=run_a.prompt_set_id,
        prompt_set_version=run_a.prompt_set_version,
        platform_codes=["qwen"],
        status="completed",
        collection_status="completed",
        analysis_status="completed",
        fact_schema_version=run_a.fact_schema_version,
        normalization_version=run_a.normalization_version,
        metric_version=run_a.metric_version,
        fact_integrity_status="passed",
    )
    db.add(run_b)
    db.flush()
    observation_b = Observation(
        id=next_segment_id(),
        project_id=run_a.project_id,
        run_id=run_b.id,
        prompt_id=observation_a.prompt_id,
        platform_code="qwen",
        status="success",
        is_valid=True,
        contains_brand=False,
        raw_text="answer",
        normalized_text="answer",
        collected_at=boundary - timedelta(minutes=1),
    )
    db.add(observation_b)
    db.flush()
    _add_citation(db, observation_b, url=second_url, citation_no=1)
    run_a.analysis_status = "completed"
    run_a.fact_integrity_status = "passed"
    db.commit()

    snapshot = compute_run_citation_snapshot(
        db,
        project_id=run_a.project_id,
        run_id=run_a.id,
        tenant_id=run_a.tenant_id,
        inventory_evaluated_at=boundary,
    )

    assert snapshot == {
        "tracked_work_count": 2,
        "cited_work_count": 1,
        "citation_count": 1,
        "citing_prompt_count": 1,
    }


def test_collection_only_run_snapshot_uses_finalized_collection_facts(db):
    """Break caught: manual Run dispatches but its collected citations are excluded."""
    seeded = _seed_run(db, platforms=("qwen",))
    run = db.get(MonitorRun, seeded["run_id"])
    observation = db.scalar(select(Observation).where(Observation.run_id == run.id))
    assert observation is not None
    boundary = now_store()
    url = "https://example.com/collection-only-snapshot"
    _add_work(db, project_id=run.project_id, url=url, visible_at=boundary)
    _add_citation(db, observation, url=url, citation_no=1)
    run.workflow_mode = "collection_only"
    run.workflow_finalized_at = boundary
    run.analysis_status = "skipped"
    run.fact_integrity_status = None
    db.commit()

    snapshot = compute_run_citation_snapshot(
        db,
        project_id=run.project_id,
        run_id=run.id,
        tenant_id=run.tenant_id,
        inventory_evaluated_at=boundary,
    )

    assert snapshot == {
        "tracked_work_count": 1,
        "cited_work_count": 1,
        "citation_count": 1,
        "citing_prompt_count": 1,
    }


def test_run_snapshot_explicitly_isolates_legacy_null_tenant_without_auth(db):
    """Break caught: no request auth context broadens NULL-tenant Run to all tenants."""
    seeded = _seed_run(db, platforms=("qwen",))
    run = db.get(MonitorRun, seeded["run_id"])
    observation = db.scalar(select(Observation).where(Observation.run_id == run.id))
    assert observation is not None
    boundary = now_store()
    own_url = "https://example.com/legacy-null-tenant"
    foreign_url = "https://example.com/foreign-tenant"
    _add_work(
        db,
        project_id=run.project_id,
        url=own_url,
        visible_at=boundary,
        tenant_id=None,
    )
    _add_work(
        db,
        project_id=run.project_id,
        url=foreign_url,
        visible_at=boundary,
        tenant_id=77,
    )
    _add_citation(db, observation, url=own_url, citation_no=1)
    _add_citation(db, observation, url=foreign_url, citation_no=2)
    run.analysis_status = "completed"
    run.fact_integrity_status = "passed"
    db.commit()

    snapshot = compute_run_citation_snapshot(
        db,
        project_id=run.project_id,
        run_id=run.id,
        tenant_id=None,
        inventory_evaluated_at=boundary,
    )

    assert snapshot == {
        "tracked_work_count": 1,
        "cited_work_count": 1,
        "citation_count": 1,
        "citing_prompt_count": 1,
    }


def test_run_snapshot_excludes_same_url_inventory_from_another_project(db):
    """Break caught: identical aliases from another project enter the Run snapshot."""
    seeded = _seed_run(db, platforms=("qwen",))
    run = db.get(MonitorRun, seeded["run_id"])
    observation = db.scalar(select(Observation).where(Observation.run_id == run.id))
    assert observation is not None
    other_project = MonitorProject(project_name="foreign", status="active")
    db.add(other_project)
    db.flush()
    boundary = now_store()
    url = "https://example.com/shared-across-projects"
    _add_work(
        db,
        project_id=run.project_id,
        url=url,
        visible_at=boundary,
        tenant_id=None,
    )
    _add_work(
        db,
        project_id=other_project.id,
        url=url,
        visible_at=boundary,
        tenant_id=None,
    )
    _add_citation(db, observation, url=url, citation_no=1)
    run.analysis_status = "completed"
    run.fact_integrity_status = "passed"
    db.commit()

    snapshot = compute_run_citation_snapshot(
        db,
        project_id=run.project_id,
        run_id=run.id,
        tenant_id=None,
        inventory_evaluated_at=boundary,
    )

    assert snapshot == {
        "tracked_work_count": 1,
        "cited_work_count": 1,
        "citation_count": 1,
        "citing_prompt_count": 1,
    }


def test_run_snapshot_uses_claim_time_inventory_boundary(db):
    """Break caught: finalize time freezes inventory or post-claim aliases leak in."""
    seeded = _seed_run(db, platforms=("qwen",))
    run = db.get(MonitorRun, seeded["run_id"])
    observation = db.scalar(select(Observation).where(Observation.run_id == run.id))
    assert observation is not None
    finalized_at = now_store() - timedelta(minutes=10)
    boundary = now_store()
    included_url = "https://example.com/added-after-finalize"
    late_alias_url = "https://example.com/alias-after-claim"
    excluded_work_url = "https://example.com/work-after-claim"
    included = _add_work(
        db,
        project_id=run.project_id,
        url=included_url,
        visible_at=finalized_at + timedelta(minutes=5),
    )
    alias_late = _add_work(
        db,
        project_id=run.project_id,
        url=late_alias_url,
        visible_at=finalized_at,
    )
    late_alias = db.scalar(
        select(TrackedWorkUrlAlias).where(
            TrackedWorkUrlAlias.work_id == alias_late.id
        )
    )
    assert late_alias is not None
    late_alias.discovered_at = boundary + timedelta(seconds=1)
    _add_work(
        db,
        project_id=run.project_id,
        url=excluded_work_url,
        visible_at=boundary + timedelta(seconds=1),
    )
    _add_citation(db, observation, url=included_url, citation_no=1)
    _add_citation(db, observation, url=late_alias_url, citation_no=2)
    run.workflow_finalized_at = finalized_at
    run.analysis_status = "completed"
    run.fact_integrity_status = "passed"
    db.commit()

    snapshot = compute_run_citation_snapshot(
        db,
        project_id=run.project_id,
        run_id=run.id,
        tenant_id=run.tenant_id,
        inventory_evaluated_at=boundary,
    )

    assert included.created_at > finalized_at
    assert snapshot == {
        "tracked_work_count": 2,
        "cited_work_count": 1,
        "citation_count": 1,
        "citing_prompt_count": 1,
    }


def test_run_snapshot_filters_invalid_non_citations_and_deduplicates(db):
    """Break caught: invalid/non-citation facts inflate deterministic Run counts."""
    seeded = _seed_run(db, platforms=("qwen",), answers_per_platform=2)
    run = db.get(MonitorRun, seeded["run_id"])
    observations = list(
        db.scalars(
            select(Observation)
            .where(Observation.run_id == run.id)
            .order_by(Observation.id)
        )
    )
    assert len(observations) == 2
    boundary = now_store()
    url = "https://example.com/deduplicated"
    _add_work(db, project_id=run.project_id, url=url, visible_at=boundary)
    _add_citation(db, observations[0], url=url, citation_no=1)
    _add_citation(db, observations[0], url=url, citation_no=2)
    _add_citation(db, observations[1], url=url, citation_no=1)
    observations[1].is_valid = False
    false_citation = db.scalar(
        select(ObservationCitation).where(
            ObservationCitation.observation_id == observations[0].id,
            ObservationCitation.citation_no == 2,
        )
    )
    assert false_citation is not None
    false_citation.is_citation = False
    run.analysis_status = "completed"
    run.fact_integrity_status = "passed"
    db.commit()

    snapshot = compute_run_citation_snapshot(
        db,
        project_id=run.project_id,
        run_id=run.id,
        tenant_id=run.tenant_id,
        inventory_evaluated_at=boundary,
    )

    assert snapshot == {
        "tracked_work_count": 1,
        "cited_work_count": 1,
        "citation_count": 1,
        "citing_prompt_count": 1,
    }


@pytest.mark.parametrize("with_work", [False, True], ids=["zero-works", "zero-match"])
def test_run_snapshot_completes_with_zero_inventory_or_matches(db, with_work):
    """Break caught: an empty aggregate returns nulls or fails to complete."""
    seeded = _seed_run(db, platforms=("qwen",))
    run = db.get(MonitorRun, seeded["run_id"])
    boundary = now_store()
    if with_work:
        _add_work(
            db,
            project_id=run.project_id,
            url="https://example.com/not-cited",
            visible_at=boundary,
        )
    run.analysis_status = "completed"
    run.fact_integrity_status = "passed"
    db.commit()

    snapshot = compute_run_citation_snapshot(
        db,
        project_id=run.project_id,
        run_id=run.id,
        tenant_id=run.tenant_id,
        inventory_evaluated_at=boundary,
    )

    assert snapshot == {
        "tracked_work_count": 1 if with_work else 0,
        "cited_work_count": 0,
        "citation_count": 0,
        "citing_prompt_count": 0,
    }


def test_build_tracking_payload_serializes_run_scoped_tracking_state(db):
    seeded = _seed_run(db, platforms=("qwen",))
    run = db.get(MonitorRun, seeded["run_id"])
    run.citation_tracking_status = "failed"
    run.result_json = {
        "citation_tracking": {"attempt_count": 2, "last_error": "failed"}
    }

    payload = build_tracking_payload(run, collection_ready=True)

    assert payload["run_id"] == run.id
    assert payload["citation_tracking_status"] == "failed"
    assert payload["attempt_count"] == 2
    assert payload["last_error"] == "failed"


def test_mark_tracking_skipped_records_reason_without_overwriting_result_json(db):
    seeded = _seed_run(db, platforms=("qwen",))
    run = db.get(MonitorRun, seeded["run_id"])
    run.result_json = {"other_key": "kept"}

    mark_tracking_skipped(db, run, "no_valid_answers")

    assert run.citation_tracking_status == "skipped"
    assert run.result_json["citation_tracking"]["skip_reason"] == "no_valid_answers"
    assert run.result_json["other_key"] == "kept"


def test_dispatch_history_keeps_only_latest_fifty_entries(db):
    seeded = _seed_run(db, platforms=("qwen",))
    run = db.get(MonitorRun, seeded["run_id"])
    history = [{"token": f"old-{index}"} for index in range(55)]
    run.result_json = {
        "citation_tracking": {
            "dispatch_token": "current-token",
            "dispatch_state": "queued",
            "dispatch_history": history,
        }
    }

    mark_tracking_skipped(db, run, "run_cancelled")

    stored = run.result_json["citation_tracking"]["dispatch_history"]
    assert len(stored) == 50
    assert stored[0]["token"] == "old-6"
    assert stored[-1]["token"] == "current-token"


def test_claim_tracking_run_is_compare_and_set_idempotent(db):
    seeded = _seed_run(db, platforms=("qwen",))
    run = db.get(MonitorRun, seeded["run_id"])
    _make_tracking_ready(run)
    db.commit()

    first = claim_tracking_run(db, run.id)
    second = claim_tracking_run(db, run.id)

    assert first is not None
    assert first.citation_tracking_status == "running"
    assert second is None


def test_failed_tracking_cannot_be_claimed_until_explicit_retry_reset(db):
    seeded = _seed_run(db, platforms=("qwen",))
    run = db.get(MonitorRun, seeded["run_id"])
    _make_tracking_ready(run)
    run.citation_tracking_status = "failed"
    run.result_json = {"citation_tracking": {"attempt_count": 2}}
    db.commit()

    assert claim_tracking_run(db, run.id) is None

    reset_failed_tracking_for_retry(db, run)
    claimed = claim_tracking_run(db, run.id)

    assert claimed is not None
    assert claimed.citation_tracking_status == "running"
    assert claimed.result_json["citation_tracking"]["attempt_count"] == 3


def test_complete_tracking_run_preserves_unrelated_result_json(db):
    seeded = _seed_run(db, platforms=("qwen",))
    run = db.get(MonitorRun, seeded["run_id"])
    run.citation_tracking_status = "running"
    run.result_json = {"other_key": "kept"}
    run.workflow_finalized_at = now_store()
    run.analysis_status = "completed"
    run.fact_integrity_status = "passed"
    db.commit()

    complete_tracking_run(db, run.id, {"citation_count": 0})
    db.refresh(run)

    assert run.result_json["other_key"] == "kept"
    assert run.result_json["citation_tracking"]["citation_count"] == 0
    assert run.citation_tracking_status == "completed"


def test_complete_tracking_run_preserves_claimed_attempt_count(db):
    seeded = _seed_run(db, platforms=("qwen",))
    run = db.get(MonitorRun, seeded["run_id"])
    run.result_json = {"citation_tracking": {"attempt_count": 3}}
    run.workflow_finalized_at = now_store()
    run.analysis_status = "completed"
    run.fact_integrity_status = "passed"
    db.commit()

    claimed = claim_tracking_run(db, run.id)
    assert claimed is not None
    token = claimed.result_json["citation_tracking"]["dispatch_token"]
    complete_tracking_run(
        db,
        run.id,
        {"citation_count": 0, "attempt_count": 0},
        dispatch_token=token,
    )
    db.refresh(run)

    assert run.citation_tracking_status == "completed"
    assert run.result_json["citation_tracking"]["attempt_count"] == 4


def test_complete_tracking_run_ignores_integrity_state(db):
    seeded = _seed_run(db, platforms=("qwen",))
    run = db.get(MonitorRun, seeded["run_id"])
    run.workflow_finalized_at = now_store()
    run.analysis_status = "completed"
    run.fact_integrity_status = "failed"
    run.citation_tracking_status = "running"
    db.commit()

    complete_tracking_run(db, run.id, {"citation_count": 1})
    db.refresh(run)

    assert run.citation_tracking_status == "completed"
    assert run.result_json["citation_tracking"]["citation_count"] == 1


def test_fail_tracking_run_sanitizes_and_truncates_error_text(db):
    seeded = _seed_run(db, platforms=("qwen",))
    run = db.get(MonitorRun, seeded["run_id"])
    run.citation_tracking_status = "running"
    db.commit()

    fail_tracking_run(db, run.id, "Authorization: Bearer secret-token " + "x" * 600)
    db.refresh(run)

    last_error = run.result_json["citation_tracking"]["last_error"]
    assert run.citation_tracking_status == "failed"
    assert "secret-token" not in last_error
    assert "[REDACTED]" in last_error
    assert len(last_error) == 500


def _make_tracking_ready(run: MonitorRun, *, analysis_status: str = "completed") -> None:
    run.workflow_finalized_at = now_store()
    run.status = "completed"
    run.analysis_status = analysis_status
    run.fact_integrity_status = "passed"
    run.citation_tracking_status = "pending"


def test_collection_only_run_dispatches_tracking_after_collection_finalization(db):
    """Break caught: manual collection-only Runs remain blocked by analysis gates."""
    seeded = _seed_run(db, platforms=("qwen",))
    run = db.get(MonitorRun, seeded["run_id"])
    run.workflow_mode = "collection_only"
    run.workflow_finalized_at = now_store()
    run.status = "completed"
    run.analysis_status = "skipped"
    run.fact_integrity_status = None
    run.citation_tracking_status = "pending"
    db.commit()
    dispatched: list[int] = []

    enqueued = maybe_enqueue_tracking(
        db,
        run.id,
        dispatch=lambda run_id, _token: dispatched.append(run_id),
    )

    assert enqueued is True
    assert dispatched == [run.id]


def test_maybe_enqueue_tracking_dispatches_ready_pending_run(db):
    """Break caught: a ready pending stage is never published to its worker."""
    seeded = _seed_run(db, platforms=("qwen",))
    run = db.get(MonitorRun, seeded["run_id"])
    _make_tracking_ready(run)
    db.commit()
    dispatched: list[int] = []

    enqueued = maybe_enqueue_tracking(
        db,
        run.id,
        dispatch=lambda run_id, _token: dispatched.append(run_id),
    )

    assert enqueued is True
    assert dispatched == [run.id]


def test_successful_dispatch_owner_suppresses_duplicate_pending_trigger(db):
    """Break caught: two pending triggers publish duplicate broker messages."""
    seeded = _seed_run(db, platforms=("qwen",))
    run = db.get(MonitorRun, seeded["run_id"])
    _make_tracking_ready(run)
    db.commit()
    dispatched: list[tuple[int, str]] = []

    first = maybe_enqueue_tracking(
        db,
        run.id,
        dispatch=lambda run_id, token: dispatched.append((run_id, token)),
    )
    second = maybe_enqueue_tracking(
        db,
        run.id,
        dispatch=lambda run_id, token: dispatched.append((run_id, token)),
    )

    assert first is True
    assert second is False
    assert len(dispatched) == 1
    db.refresh(run)
    tracking = run.result_json["citation_tracking"]
    assert tracking["dispatch_token"] == dispatched[0][1]
    assert tracking["dispatch_state"] == "queued"


def test_trigger_reclaims_stale_pending_dispatch_owner(db):
    seeded = _seed_run(db, platforms=("qwen",))
    run = db.get(MonitorRun, seeded["run_id"])
    _make_tracking_ready(run)
    stale_at = now_store() - tracking_service.TRACKING_OWNER_STALE_AFTER - timedelta(
        seconds=1
    )
    run.result_json = {
        "citation_tracking": {
            "dispatch_token": "stale-pending-owner",
            "dispatch_state": "queued",
            "dispatch_owned_at": stale_at.isoformat(),
            "dispatch_queued_at": stale_at.isoformat(),
        }
    }
    db.commit()
    dispatched: list[tuple[int, str]] = []

    assert maybe_enqueue_tracking(
        db,
        run.id,
        dispatch=lambda run_id, token: dispatched.append((run_id, token)),
    )
    db.refresh(run)
    tracking = run.result_json["citation_tracking"]
    assert dispatched[0][1] != "stale-pending-owner"
    assert tracking["dispatch_token"] == dispatched[0][1]
    assert tracking["dispatch_history"][-1]["outcome"] == "stale_pending_reclaimed"


def test_trigger_does_not_reclaim_fresh_pending_dispatch_owner(db):
    seeded = _seed_run(db, platforms=("qwen",))
    run = db.get(MonitorRun, seeded["run_id"])
    _make_tracking_ready(run)
    owned_at = now_store().isoformat()
    run.result_json = {
        "citation_tracking": {
            "dispatch_token": "fresh-pending-owner",
            "dispatch_state": "queued",
            "dispatch_owned_at": owned_at,
            "dispatch_queued_at": owned_at,
        }
    }
    db.commit()

    assert maybe_enqueue_tracking(db, run.id, dispatch=pytest.fail) is False
    db.refresh(run)
    assert (
        run.result_json["citation_tracking"]["dispatch_token"]
        == "fresh-pending-owner"
    )


def test_trigger_reclaims_stale_running_owner_and_stale_actor_loses_cas(db):
    seeded = _seed_run(db, platforms=("qwen",))
    run = db.get(MonitorRun, seeded["run_id"])
    _make_tracking_ready(run)
    stale_at = now_store() - tracking_service.TRACKING_OWNER_STALE_AFTER - timedelta(
        seconds=1
    )
    run.citation_tracking_status = "running"
    run.citation_tracking_started_at = stale_at
    run.result_json = {
        "citation_tracking": {
            "dispatch_token": "stale-running-owner",
            "dispatch_state": "claimed",
            "dispatch_owned_at": stale_at.isoformat(),
            "dispatch_claimed_at": stale_at.isoformat(),
            "attempt_count": 1,
        }
    }
    db.commit()
    dispatched: list[tuple[int, str]] = []

    assert maybe_enqueue_tracking(
        db,
        run.id,
        dispatch=lambda run_id, token: dispatched.append((run_id, token)),
    )
    new_token = dispatched[0][1]
    complete_tracking_run(
        db,
        run.id,
        {"citation_count": 99},
        dispatch_token="stale-running-owner",
    )
    fail_tracking_run(
        db,
        run.id,
        "late stale actor",
        dispatch_token="stale-running-owner",
    )
    db.commit()
    db.refresh(run)
    tracking = run.result_json["citation_tracking"]
    assert run.citation_tracking_status == "pending"
    assert tracking["dispatch_token"] == new_token
    assert tracking["dispatch_history"][-1]["outcome"] == "stale_running_reclaimed"
    assert "citation_count" not in tracking
    assert tracking.get("last_error") is None


def test_owner_cas_rejects_missing_token_but_allows_legacy_ownerless_run(db):
    seeded = _seed_run(db, platforms=("qwen",))
    run = db.get(MonitorRun, seeded["run_id"])
    _make_tracking_ready(run)
    run.citation_tracking_status = "running"
    run.result_json = {
        "citation_tracking": {
            "dispatch_token": "owned-run-token",
            "dispatch_state": "claimed",
        }
    }
    db.commit()

    complete_tracking_run(db, run.id, {"citation_count": 9})
    fail_tracking_run(db, run.id, "missing token must not win")
    db.commit()
    db.refresh(run)
    assert run.citation_tracking_status == "running"
    assert run.result_json["citation_tracking"]["dispatch_token"] == "owned-run-token"
    assert "citation_count" not in run.result_json["citation_tracking"]

    run.result_json = {"citation_tracking": {"attempt_count": 1}}
    db.commit()
    complete_tracking_run(db, run.id, {"citation_count": 1})
    db.commit()
    db.refresh(run)
    assert run.citation_tracking_status == "completed"
    assert run.result_json["citation_tracking"]["citation_count"] == 1


def test_stale_actor_cannot_move_new_owner_snapshot_boundary(db):
    seeded = _seed_run(db, platforms=("qwen",))
    run = db.get(MonitorRun, seeded["run_id"])
    _make_tracking_ready(run)
    run.citation_tracking_status = "running"
    run.citation_tracking_started_at = None
    run.result_json = {
        "citation_tracking": {
            "dispatch_token": "new-owner-token",
            "dispatch_state": "claimed",
        }
    }
    db.commit()

    assert (
        start_tracking_snapshot(
            db,
            run.id,
            dispatch_token="stale-owner-token",
        )
        is None
    )
    db.refresh(run)
    assert run.citation_tracking_started_at is None

    started = start_tracking_snapshot(
        db,
        run.id,
        dispatch_token="new-owner-token",
    )
    assert started is not None
    assert started.citation_tracking_started_at is not None


def test_claim_releases_current_owner_when_collection_is_no_longer_terminal(db):
    """Break caught: collection rollback leaves a pending Run permanently owned."""
    seeded = _seed_run(db, platforms=("qwen",))
    run = db.get(MonitorRun, seeded["run_id"])
    _make_tracking_ready(run)
    db.commit()
    dispatched: list[tuple[int, str]] = []
    assert maybe_enqueue_tracking(
        db,
        run.id,
        dispatch=lambda run_id, token: dispatched.append((run_id, token)),
    )
    first_token = dispatched[0][1]
    run.collection_status = "running"
    db.commit()

    assert claim_tracking_run(db, run.id, dispatch_token="stale-token") is None
    db.refresh(run)
    assert run.result_json["citation_tracking"]["dispatch_token"] == first_token

    assert claim_tracking_run(db, run.id, dispatch_token=first_token) is None
    db.refresh(run)
    tracking = run.result_json["citation_tracking"]
    assert run.citation_tracking_status == "pending"
    assert tracking["dispatch_token"] is None
    assert tracking["dispatch_state"] is None
    assert tracking["dispatch_history"][-1]["outcome"] == "collection_not_terminal"

    run.collection_status = "completed"
    db.commit()
    assert maybe_enqueue_tracking(
        db,
        run.id,
        dispatch=lambda run_id, token: dispatched.append((run_id, token)),
    )
    assert dispatched[-1][1] != first_token


def test_claimed_dispatch_owner_blocks_trigger_without_failure(db):
    """Break caught: a trigger republishes or fails a Run already claimed by Actor."""
    seeded = _seed_run(db, platforms=("qwen",))
    run = db.get(MonitorRun, seeded["run_id"])
    _make_tracking_ready(run)
    db.commit()
    dispatched: list[tuple[int, str]] = []
    assert maybe_enqueue_tracking(
        db,
        run.id,
        dispatch=lambda run_id, token: dispatched.append((run_id, token)),
    )
    token = dispatched[0][1]

    claimed = claim_tracking_run(db, run.id, dispatch_token=token)
    duplicate = maybe_enqueue_tracking(db, run.id, dispatch=pytest.fail)

    assert claimed is not None
    assert duplicate is False
    db.refresh(run)
    tracking = run.result_json["citation_tracking"]
    assert run.citation_tracking_status == "running"
    assert tracking["dispatch_token"] == token
    assert tracking["dispatch_state"] == "claimed"
    assert tracking["last_error"] is None


def test_stale_dispatch_failure_cannot_overwrite_current_pending_owner(db):
    """Break caught: a losing dispatch callback fails the newer pending owner."""
    seeded = _seed_run(db, platforms=("qwen",))
    run = db.get(MonitorRun, seeded["run_id"])
    _make_tracking_ready(run)
    db.commit()
    dispatched: list[tuple[int, str]] = []
    assert maybe_enqueue_tracking(
        db,
        run.id,
        dispatch=lambda run_id, token: dispatched.append((run_id, token)),
    )
    current_token = dispatched[0][1]

    changed = tracking_service.fail_tracking_dispatch(
        db,
        run.id,
        "stale sender failed",
        dispatch_token="losing-token",
    )
    db.commit()

    assert changed is False
    db.refresh(run)
    tracking = run.result_json["citation_tracking"]
    assert run.citation_tracking_status == "pending"
    assert tracking["dispatch_token"] == current_token
    assert tracking["dispatch_state"] == "queued"
    assert tracking.get("last_error") is None


def test_owner_dispatch_failure_becomes_retryable_with_new_token(db):
    """Break caught: owner failure is not CAS-safe or cannot be explicitly retried."""
    seeded = _seed_run(db, platforms=("qwen",))
    run = db.get(MonitorRun, seeded["run_id"])
    _make_tracking_ready(run)
    db.commit()
    failed_tokens: list[str] = []

    def fail_dispatch(_run_id: int, token: str) -> None:
        failed_tokens.append(token)
        raise RuntimeError("owner dispatch failed")

    with pytest.raises(RuntimeError, match="owner dispatch failed"):
        maybe_enqueue_tracking(db, run.id, dispatch=fail_dispatch)

    db.refresh(run)
    tracking = run.result_json["citation_tracking"]
    assert run.citation_tracking_status == "failed"
    assert tracking["dispatch_token"] is None
    assert tracking["dispatch_state"] is None
    assert tracking["dispatch_history"][-1]["token"] == failed_tokens[0]
    assert tracking["dispatch_history"][-1]["outcome"] == "dispatch_failed"

    retried: list[tuple[int, str]] = []
    assert maybe_enqueue_tracking(
        db,
        run.id,
        allow_failed=True,
        dispatch=lambda run_id, token: retried.append((run_id, token)),
    )
    assert retried[0][1] != failed_tokens[0]
    db.refresh(run)
    assert run.result_json["citation_tracking"]["dispatch_history"][-1] == (
        tracking["dispatch_history"][-1]
    )


def test_feature_disabled_marks_tracking_skipped_after_analysis(db, monkeypatch):
    """Break caught: feature-disabled Runs stay pending forever after analysis."""
    seeded = _seed_run(db, platforms=("qwen",))
    run = db.get(MonitorRun, seeded["run_id"])
    _make_tracking_ready(run)
    db.commit()
    monkeypatch.setattr(
        "app.geo_monitoring.services.run_citation_tracking.get_settings",
        lambda: SimpleNamespace(WORK_CITATION_TRACKING_ENABLED=False),
    )

    assert maybe_enqueue_tracking(db, run.id, dispatch=pytest.fail) is False
    db.refresh(run)
    assert run.citation_tracking_status == "skipped"
    assert run.result_json["citation_tracking"]["skip_reason"] == "feature_disabled"


def test_maybe_enqueue_does_not_rewrite_completed_stage_when_feature_changes(
    db, monkeypatch
):
    """Break caught: a duplicate decision invalidates an already completed snapshot."""
    seeded = _seed_run(db, platforms=("qwen",))
    run = db.get(MonitorRun, seeded["run_id"])
    _make_tracking_ready(run)
    run.citation_tracking_status = "completed"
    run.result_json = {"citation_tracking": {"citation_count": 2}}
    db.commit()
    monkeypatch.setattr(
        "app.geo_monitoring.services.run_citation_tracking.get_settings",
        lambda: SimpleNamespace(WORK_CITATION_TRACKING_ENABLED=False),
    )

    assert maybe_enqueue_tracking(db, run.id, dispatch=pytest.fail) is False
    db.refresh(run)
    assert run.citation_tracking_status == "completed"
    assert run.result_json["citation_tracking"] == {"citation_count": 2}


@pytest.mark.parametrize(
    ("analysis_status", "integrity_status"),
    [
        ("failed", "pending"),
        ("completed", "failed"),
    ],
)
def test_analysis_and_integrity_states_do_not_block_tracking(
    db, analysis_status, integrity_status
):
    """Tracking is driven by collection facts, not analysis lifecycle state."""
    seeded = _seed_run(db, platforms=("qwen",))
    run = db.get(MonitorRun, seeded["run_id"])
    _make_tracking_ready(run)
    run.analysis_status = analysis_status
    run.fact_integrity_status = integrity_status
    db.commit()

    dispatched: list[int] = []
    assert maybe_enqueue_tracking(
        db,
        run.id,
        dispatch=lambda run_id, _token: dispatched.append(run_id),
    ) is True
    db.refresh(run)
    assert run.citation_tracking_status == "pending"
    assert dispatched == [run.id]


def test_pending_integrity_state_does_not_block_tracking(db):
    seeded = _seed_run(db, platforms=("qwen",))
    run = db.get(MonitorRun, seeded["run_id"])
    _make_tracking_ready(run)
    run.fact_integrity_status = "running"
    db.commit()

    dispatched: list[int] = []
    assert maybe_enqueue_tracking(
        db,
        run.id,
        dispatch=lambda run_id, _token: dispatched.append(run_id),
    ) is True
    db.refresh(run)
    assert run.citation_tracking_status == "pending"
    assert dispatched == [run.id]


def test_tracking_dispatch_failure_marks_only_tracking_failed(db):
    """Break caught: broker failure rolls back completed analysis or stays pending."""
    seeded = _seed_run(db, platforms=("qwen",))
    run = db.get(MonitorRun, seeded["run_id"])
    _make_tracking_ready(run)
    db.commit()

    def fail_dispatch(_run_id: int, _token: str) -> None:
        raise RuntimeError("Authorization: Bearer dispatch-secret")

    with pytest.raises(RuntimeError) as raised:
        maybe_enqueue_tracking(db, run.id, dispatch=fail_dispatch)

    assert "dispatch-secret" not in str(raised.value)
    assert "[REDACTED]" in str(raised.value)
    db.refresh(run)
    assert run.analysis_status == "completed"
    assert run.fact_integrity_status == "passed"
    assert run.citation_tracking_status == "failed"
    assert "dispatch-secret" not in run.result_json["citation_tracking"]["last_error"]


@pytest.mark.parametrize("analysis_status", ["completed", "partial_success"])
def test_complete_tracking_accepts_every_ready_analysis_terminal(db, analysis_status):
    """Break caught: partial_success analysis cannot publish a valid snapshot."""
    seeded = _seed_run(db, platforms=("qwen",))
    run = db.get(MonitorRun, seeded["run_id"])
    _make_tracking_ready(run, analysis_status=analysis_status)
    run.citation_tracking_status = "running"
    db.commit()

    complete_tracking_run(db, run.id, {"citation_count": 1})
    db.commit()
    db.refresh(run)

    assert run.citation_tracking_status == "completed"
    assert run.result_json["citation_tracking"]["citation_count"] == 1


@pytest.mark.parametrize(
    "mutate",
    [
        lambda run: setattr(run, "workflow_finalized_at", None),
        lambda run: setattr(run, "analysis_status", "failed"),
        lambda run: setattr(run, "fact_integrity_status", "failed"),
    ],
    ids=["not-finalized", "analysis", "integrity"],
)
def test_complete_tracking_ignores_unrelated_workflow_state(db, mutate):
    seeded = _seed_run(db, platforms=("qwen",))
    run = db.get(MonitorRun, seeded["run_id"])
    _make_tracking_ready(run)
    run.citation_tracking_status = "running"
    run.citation_tracking_started_at = now_store()
    run.result_json = {
        "citation_tracking": {
            "attempt_count": 3,
            "invalidated_at": "kept-invalidation",
        }
    }
    mutate(run)
    db.commit()
    started_at = run.citation_tracking_started_at

    complete_tracking_run(
        db,
        run.id,
        {
            "citation_count": 99,
            "attempt_count": 0,
            "started_at": "malicious",
            "last_error": "malicious",
            "skip_reason": "malicious",
            "invalidated_at": "malicious",
        },
    )
    db.commit()
    db.refresh(run)
    tracking = run.result_json["citation_tracking"]

    assert run.citation_tracking_status == "completed"
    assert run.citation_tracking_started_at == started_at
    assert tracking["attempt_count"] == 3
    assert tracking["last_error"] is None
    assert tracking["skip_reason"] is None
    assert tracking["invalidated_at"] == "kept-invalidation"
    assert "started_at" not in tracking
    assert tracking["citation_count"] == 99


@pytest.mark.parametrize(
    ("mutate", "status", "reason"),
    [
        (lambda run: setattr(run, "is_deleted", True), "skipped", "run_cancelled"),
        (lambda run: setattr(run, "status", "cancelled"), "skipped", "run_cancelled"),
        (
            lambda run: setattr(run, "collection_status", "running"),
            "failed",
            None,
        ),
    ],
    ids=["deleted", "cancelled", "collection-active"],
)
def test_complete_tracking_rechecks_collection_lifecycle(
    db, mutate, status, reason
):
    seeded = _seed_run(db, platforms=("qwen",))
    run = db.get(MonitorRun, seeded["run_id"])
    _make_tracking_ready(run)
    run.citation_tracking_status = "running"
    run.result_json = {"citation_tracking": {"attempt_count": 1}}
    mutate(run)
    db.commit()

    complete_tracking_run(db, run.id, {"citation_count": 99})
    db.commit()
    db.refresh(run)
    tracking = run.result_json["citation_tracking"]

    assert run.citation_tracking_status == status
    assert tracking.get("skip_reason") == reason
    assert "citation_count" not in tracking
