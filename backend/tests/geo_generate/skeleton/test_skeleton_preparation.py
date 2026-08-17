"""骨架分析 Stage A 同步初始化：冻结分类清单，不跑分类 LLM。"""

from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import select

from app.core.id_generator_runtime import next_segment_id
from app.core.timezone import now_store
from app.geo_generate.models import SkeletonAnalysisRun, SkeletonTask
from app.geo_generate.repositories import skeleton as skeleton_repo
from app.geo_generate.services.skeleton.citations import load_top_source_groups
from app.geo_generate.services.skeleton.pipeline import create_skeleton_run
from app.geo_monitoring.models import MonitorProject, MonitorRun, Prompt, PromptSet
from app.geo_monitoring.observation_models import (
    CURRENT_FACT_SCHEMA_VERSION,
    CURRENT_METRIC_VERSION,
    CURRENT_NORMALIZATION_VERSION,
    Observation,
    ObservationCitation,
)
from tests.geo_monitoring.observation_factories import ensure_fact_tables

FIXED_NOW = datetime(2026, 8, 13, 12, 0, 0)


def _create_project(db, *, name: str = "skel-prep") -> MonitorProject:
    row = MonitorProject(project_name=name, status="active", tenant_id=100)
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def _seed_citations(
    db,
    *,
    project_id: int,
    domains: int,
    urls_per_domain: int = 1,
) -> None:
    """写入 Stage A 实际查询的监测引用；domains=0 时不写引用。"""
    if domains <= 0:
        return
    ensure_fact_tables(db)
    prompt_set = PromptSet(
        project_id=project_id,
        set_name="skel-prep-cite",
        version_no="v1",
        status="active",
    )
    db.add(prompt_set)
    db.flush()
    prompt = Prompt(
        prompt_set_id=prompt_set.id,
        prompt_code="p-prep",
        prompt_text="骨架初始化引用",
    )
    db.add(prompt)
    db.flush()
    completed_at = now_store() - timedelta(hours=1)
    monitor_run = MonitorRun(
        run_no=f"SKEL-PREP-{project_id}",
        project_id=project_id,
        prompt_set_id=prompt_set.id,
        prompt_set_version="v1",
        collection_source="official",
        platform_codes=["deepseek"],
        status="completed",
        collection_status="completed",
        analysis_status="completed",
        completed_at=completed_at,
        finished_at=completed_at,
        total_tasks=1,
        expected_query_count=1,
        succeeded_tasks=1,
        valid_answer_count=1,
        fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
        normalization_version=CURRENT_NORMALIZATION_VERSION,
        metric_version=CURRENT_METRIC_VERSION,
    )
    db.add(monitor_run)
    db.flush()
    obs = Observation(
        id=next_segment_id(),
        project_id=project_id,
        run_id=monitor_run.id,
        prompt_id=prompt.id,
        platform_code="deepseek",
        status="success",
        is_valid=True,
        contains_brand=False,
        normalization_version=CURRENT_NORMALIZATION_VERSION,
        collected_at=completed_at,
    )
    db.add(obs)
    db.flush()
    citation_no = 0
    for domain_i in range(domains):
        domain = f"src-{domain_i:02d}.example.com"
        for url_i in range(urls_per_domain):
            citation_no += 1
            url = f"https://{domain}/p{url_i}"
            db.add(
                ObservationCitation(
                    id=next_segment_id(),
                    observation_id=obs.id,
                    citation_no=citation_no,
                    title=f"{domain} 标题{url_i}",
                    url=url,
                    domain=domain,
                    normalized_url=url,
                    normalized_domain=domain,
                    site_name=f"站点{domain_i:02d}",
                    quoted_text=f"片段-{domain}-{url_i}",
                    is_citation=True,
                    source_type="web",
                )
            )
    db.commit()


def _prepare(*args, **kwargs):
    from app.geo_generate.services.skeleton.preparation import prepare_skeleton_run

    return prepare_skeleton_run(*args, **kwargs)


def _tasks_for_run(db, run_id: int) -> list[SkeletonTask]:
    db.expire_all()
    return list(
        db.execute(
            select(SkeletonTask)
            .where(
                SkeletonTask.run_id == run_id,
                SkeletonTask.is_deleted.is_(False),
            )
            .order_by(SkeletonTask.id.asc())
        )
        .scalars()
        .all()
    )


def test_prepare_skeleton_run_creates_classification_manifest(
    db, session_factory, monkeypatch
):
    monkeypatch.setattr(
        "app.geo_generate.services.skeleton.preparation.now_store",
        lambda: FIXED_NOW,
    )
    project = _create_project(db)
    _seed_citations(db, project_id=project.id, domains=20, urls_per_domain=3)
    run = create_skeleton_run(db, project_id=project.id)
    db.commit()
    frozen_params = dict(run.params or {})

    dispatched: list[int] = []
    result = _prepare(
        session_factory, run.id, dispatch=dispatched.extend
    )

    db.expire_all()
    persisted = db.get(SkeletonAnalysisRun, run.id)
    tasks = _tasks_for_run(db, run.id)

    assert result.status == "running"
    assert result.source_count == 20
    assert result.url_total == 60
    assert result.elapsed_ms >= 0
    assert result.run_id == run.id
    assert persisted.status == "running"
    assert persisted.source_count == 20
    assert persisted.url_total == 60
    assert persisted.params == frozen_params
    assert persisted.started_at == FIXED_NOW
    assert persisted.completed_at is None
    assert len(tasks) == 20
    assert all(t.kind == "classification" for t in tasks)
    assert [t.normalized_domain for t in tasks] == sorted(
        t.normalized_domain for t in tasks
    )
    assert all(t.next_dispatch_at == FIXED_NOW for t in tasks)
    assert all(t.status == "pending" for t in tasks)
    assert all(set(t.input_snapshot) == {"urls"} for t in tasks)
    assert all(t.input_snapshot["urls"] for t in tasks)
    assert all(t.normalized_domain for t in tasks)
    assert all(t.site_name for t in tasks)
    assert dispatched == [t.id for t in tasks]


def test_classification_snapshot_survives_source_data_mutation(db, session_factory):
    project = _create_project(db, name="skel-snapshot")
    _seed_citations(db, project_id=project.id, domains=1, urls_per_domain=2)
    run = create_skeleton_run(db, project_id=project.id)
    db.commit()

    result = _prepare(
        session_factory, run.id, dispatch=lambda _ids: None
    )
    assert result.status == "running"

    tasks = _tasks_for_run(db, run.id)
    assert len(tasks) == 1
    snapshot = dict(tasks[0].input_snapshot)
    assert set(snapshot) == {"urls"}
    assert tasks[0].normalized_domain == "src-00.example.com"
    assert tasks[0].site_name == "站点00"
    urls = snapshot["urls"]
    assert {item["url"] for item in urls} == {
        "https://src-00.example.com/p0",
        "https://src-00.example.com/p1",
    }
    for item in urls:
        assert set(item) == {
            "url",
            "normalized_url",
            "title",
            "citation_count",
            "ai_platform_counts",
            "quoted_texts",
        }
        assert item["normalized_url"] == item["url"]
        assert item["citation_count"] == 1
        assert item["ai_platform_counts"] == {"deepseek": 1}
        assert item["quoted_texts"]

    project.project_name = "mutated-project"
    for row in db.execute(select(ObservationCitation)).scalars().all():
        row.title = "已被改写"
        row.url = "https://mutated.example/changed"
        row.quoted_text = "新片段"
    db.commit()

    db.expire_all()
    frozen = db.get(SkeletonTask, tasks[0].id)
    assert frozen.input_snapshot == snapshot
    assert frozen.site_name == "站点00"


def test_prepare_zero_source_succeeds_without_tasks(db, session_factory, monkeypatch):
    monkeypatch.setattr(
        "app.geo_generate.services.skeleton.preparation.now_store",
        lambda: FIXED_NOW,
    )
    project = _create_project(db, name="skel-empty")
    run = create_skeleton_run(db, project_id=project.id)
    db.commit()

    result = _prepare(
        session_factory, run.id, dispatch=lambda _ids: None
    )

    db.expire_all()
    persisted = db.get(SkeletonAnalysisRun, run.id)
    assert result.status == "succeeded"
    assert result.source_count == 0
    assert result.url_total == 0
    assert result.elapsed_ms >= 0
    assert persisted.status == "succeeded"
    assert persisted.source_count == 0
    assert persisted.url_total == 0
    assert persisted.combo_total == 0
    assert persisted.completed_at == FIXED_NOW
    assert persisted.started_at == FIXED_NOW
    assert _tasks_for_run(db, run.id) == []
    usable = skeleton_repo.get_latest_usable_run(db, project_id=project.id)
    assert usable is not None
    assert usable.id == run.id


def test_stage_a_uncaught_exception_fails_run_without_tasks(
    db, session_factory, monkeypatch
):
    project = _create_project(db, name="skel-stage-a-fail")
    _seed_citations(db, project_id=project.id, domains=2, urls_per_domain=1)
    run = create_skeleton_run(db, project_id=project.id)
    db.commit()

    def _boom(*_args, **_kwargs):
        raise RuntimeError("stage-a leaked sk-abcdefghijklmnopqrstuvwxyz")

    monkeypatch.setattr(
        "app.geo_generate.services.skeleton.preparation.load_top_source_groups",
        _boom,
    )

    result = _prepare(
        session_factory, run.id, dispatch=lambda _ids: None
    )

    db.expire_all()
    persisted = db.get(SkeletonAnalysisRun, run.id)
    assert result.status == "failed"
    assert result.source_count == 0
    assert result.url_total == 0
    assert persisted.status == "failed"
    assert persisted.error_summary is not None
    assert persisted.error_summary["message"]
    assert persisted.error_summary["stage"] == "pipeline"
    dumped = str(persisted.error_summary)
    assert "sk-abcdefghijklmnopqrstuvwxyz" not in dumped
    assert _tasks_for_run(db, run.id) == []


def test_repeat_prepare_returns_skipped_without_duplicate_tasks(db, session_factory):
    project = _create_project(db, name="skel-repeat")
    _seed_citations(db, project_id=project.id, domains=2, urls_per_domain=1)
    run = create_skeleton_run(db, project_id=project.id)
    db.commit()

    first = _prepare(
        session_factory, run.id, dispatch=lambda _ids: None
    )
    second = _prepare(
        session_factory, run.id, dispatch=lambda _ids: None
    )

    assert first.status == "running"
    assert second.status == "skipped"
    assert len(_tasks_for_run(db, run.id)) == 2


def test_stage_a_read_uses_separate_session_without_writes(
    db, session_factory, monkeypatch
):
    project = _create_project(db, name="skel-readonly")
    _seed_citations(db, project_id=project.id, domains=1, urls_per_domain=1)
    run = create_skeleton_run(db, project_id=project.id)
    db.commit()

    seen: dict[str, object] = {}
    real_load = load_top_source_groups

    def _spy(session, **kwargs):
        seen["session"] = session
        seen["is_request_db"] = session is db
        seen["new"] = bool(session.new)
        seen["dirty"] = bool(session.dirty)
        seen["deleted"] = bool(session.deleted)
        seen["in_transaction"] = session.in_transaction()
        return real_load(session, **kwargs)

    monkeypatch.setattr(
        "app.geo_generate.services.skeleton.preparation.load_top_source_groups",
        _spy,
    )

    result = _prepare(
        session_factory, run.id, dispatch=lambda _ids: None
    )

    assert result.status == "running"
    assert seen["session"] is not db
    assert seen["is_request_db"] is False
    assert seen["new"] is False
    assert seen["dirty"] is False
    assert seen["deleted"] is False


def test_dispatch_runs_after_manifest_commit_and_survives_send_failure(
    db, session_factory
):
    project = _create_project(db, name="skel-dispatch")
    _seed_citations(db, project_id=project.id, domains=3, urls_per_domain=1)
    run = create_skeleton_run(db, project_id=project.id)
    db.commit()

    seen_ids: list[int] = []
    statuses: list[str] = []

    def _flaky(ids):
        other = session_factory()
        try:
            persisted = other.get(SkeletonAnalysisRun, run.id)
            statuses.append(persisted.status)
            task_count = len(
                list(
                    other.execute(
                        select(SkeletonTask).where(SkeletonTask.run_id == run.id)
                    )
                    .scalars()
                    .all()
                )
            )
            statuses.append(str(task_count))
        finally:
            other.close()
        for index, task_id in enumerate(ids):
            if index == 0:
                raise RuntimeError("broker down")
            seen_ids.append(int(task_id))

    result = _prepare(session_factory, run.id, dispatch=_flaky)

    db.expire_all()
    persisted = db.get(SkeletonAnalysisRun, run.id)
    assert result.status == "running"
    assert persisted.status == "running"
    assert persisted.source_count == 3
    assert len(_tasks_for_run(db, run.id)) == 3
    assert statuses[0] == "running"
    assert statuses[1] == "3"
    assert seen_ids == []


def test_dispatch_helper_continues_remaining_ids_after_one_send_failure(
    db, session_factory, monkeypatch
):
    from app.geo_generate.services.skeleton import preparation as prep_mod
    from app.worker.actors import skeleton_analysis as actor_mod

    project = _create_project(db, name="skel-helper-send")
    _seed_citations(db, project_id=project.id, domains=3, urls_per_domain=1)
    run = create_skeleton_run(db, project_id=project.id)
    db.commit()

    sent: list[int] = []

    def _send(task_id: int) -> None:
        if not sent:
            sent.append(int(task_id))
            raise RuntimeError("first send failed")
        sent.append(int(task_id))

    monkeypatch.setattr(actor_mod.classify_skeleton_source, "send", _send)
    monkeypatch.setattr(
        "app.geo_generate.services.skeleton.dispatch.now_store",
        lambda: FIXED_NOW,
    )

    result = _prepare(session_factory, run.id)

    tasks = _tasks_for_run(db, run.id)
    assert result.status == "running"
    assert [row.id for row in tasks] == sent
    db.expire_all()
    assert db.get(SkeletonAnalysisRun, run.id).status == "running"
    first, second, third = tasks
    db.refresh(first)
    db.refresh(second)
    db.refresh(third)
    assert first.dispatch_attempt_count == 1
    assert first.dispatched_at is None
    assert second.dispatched_at == FIXED_NOW
    assert third.dispatched_at == FIXED_NOW
    assert first.next_dispatch_at is not None
    assert second.next_dispatch_at == FIXED_NOW + timedelta(seconds=1200)


def test_result_counts_match_persisted_row(db, session_factory):
    project = _create_project(db, name="skel-counts")
    _seed_citations(db, project_id=project.id, domains=4, urls_per_domain=2)
    run = create_skeleton_run(db, project_id=project.id)
    db.commit()

    result = _prepare(
        session_factory, run.id, dispatch=lambda _ids: None
    )
    db.expire_all()
    persisted = db.get(SkeletonAnalysisRun, run.id)
    assert result.elapsed_ms >= 0
    assert result.source_count == persisted.source_count == 4
    assert result.url_total == persisted.url_total == 8
