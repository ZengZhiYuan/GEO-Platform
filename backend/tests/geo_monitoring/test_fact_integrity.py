"""Task 9：无外键事实完整性门禁与阶段状态保持。"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import event, select
from sqlalchemy.orm import Session

from app.core.id_generator_runtime import next_segment_id, shutdown_id_generator
from app.core.timezone import now_store
from app.geo_monitoring.models import (
    Brand,
    BrandAlias,
    MonitorProject,
    MonitorRun,
    Prompt,
    PromptSet,
    ProviderBatch,
)
from app.geo_monitoring.observation_models import (
    CURRENT_FACT_SCHEMA_VERSION,
    CURRENT_METRIC_VERSION,
    CURRENT_NORMALIZATION_VERSION,
    CollectionAttempt,
    Observation,
    ObservationAnalysisState,
    ObservationBrand,
    RunBrandScope,
)
from app.geo_monitoring.repositories import brand_facts as brand_facts_repo
from app.geo_monitoring.services.fact_integrity import (
    audit_recent_eligible_run_integrity,
    publish_run_after_integrity_check,
    validate_run_fact_integrity,
)
from tests.geo_monitoring.observation_factories import ensure_fact_tables, init_segment_ids

_SAMPLE_BOUND = 20
# 固定上界：集合化校验查询次数不得随 Observation 数增长（Task 12 性能门禁）。
_MAX_INTEGRITY_QUERIES = 12


@dataclass
class _CorruptRun:
    db: Session
    id: int
    orm: MonitorRun

    @property
    def fact_integrity_status(self) -> str | None:
        self.db.refresh(self.orm)
        return self.orm.fact_integrity_status

    @property
    def status(self) -> str:
        self.db.refresh(self.orm)
        return self.orm.status

    @property
    def analysis_status(self) -> str:
        self.db.refresh(self.orm)
        return self.orm.analysis_status

    @property
    def completed_at(self):
        self.db.refresh(self.orm)
        return self.orm.completed_at


def _seed_base_run(db: Session) -> dict:
    ensure_fact_tables(db)
    project = MonitorProject(project_name="完整性门禁", status="active")
    db.add(project)
    db.flush()

    target = Brand(
        project_id=project.id,
        brand_name="杭州宋城",
        brand_type="target",
        status="active",
    )
    competitor = Brand(
        project_id=project.id,
        brand_name="竞品乐园",
        brand_type="competitor",
        status="active",
    )
    db.add_all([target, competitor])
    db.flush()
    db.add(
        BrandAlias(
            brand_id=target.id,
            alias_name="宋城千古情",
            match_mode="contains",
            enabled=True,
        )
    )

    prompt_set = PromptSet(
        project_id=project.id,
        set_name="integrity",
        version_no="v1",
        status="active",
        prompt_count=1,
    )
    db.add(prompt_set)
    db.flush()
    prompt = Prompt(
        prompt_set_id=prompt_set.id,
        prompt_code="i1",
        prompt_text="杭州宋城怎么样？",
        contains_brand=True,
        enabled=True,
        sort_order=0,
    )
    db.add(prompt)
    db.flush()

    completed_at = now_store()
    run = MonitorRun(
        run_no="RUN-FACT-INTEGRITY",
        project_id=project.id,
        prompt_set_id=prompt_set.id,
        prompt_set_version="v1",
        platform_codes=["integrity_p1"],
        total_tasks=1,
        expected_query_count=1,
        status="partial_success",
        collection_status="partial_success",
        analysis_status="completed",
        collection_source="official",
        fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
        normalization_version=CURRENT_NORMALIZATION_VERSION,
        metric_version=CURRENT_METRIC_VERSION,
        brand_scope_version="v1",
        fact_integrity_status="pending",
        completed_at=completed_at,
        finished_at=completed_at,
    )
    db.add(run)
    db.flush()
    scopes = brand_facts_repo.freeze_run_brand_scope(db, run)
    db.flush()

    observation = Observation(
        id=next_segment_id(),
        project_id=project.id,
        run_id=run.id,
        prompt_id=prompt.id,
        platform_code="integrity_p1",
        status="success",
        is_valid=True,
        contains_brand=True,
        raw_text="杭州宋城很好，竞品乐园也不错。",
        normalized_text="杭州宋城很好，竞品乐园也不错。",
        normalization_version=CURRENT_NORMALIZATION_VERSION,
    )
    db.add(observation)
    db.flush()

    scopes_by_role = {scope.brand_role: scope for scope in scopes}
    brand_rows: dict[str, ObservationBrand] = {}
    for role in ("target", "competitor"):
        scope = scopes_by_role[role]
        row = ObservationBrand(
            id=next_segment_id(),
            observation_id=observation.id,
            run_brand_scope_id=scope.id,
            is_mentioned=True,
            mention_count=1,
            rank_no=1 if role == "target" else 2,
            analysis_version=CURRENT_NORMALIZATION_VERSION,
        )
        db.add(row)
        brand_rows[role] = row
    db.flush()

    db.add(
        ObservationAnalysisState(
            id=next_segment_id(),
            observation_id=observation.id,
            observation_brand_id=None,
            analyzer_code="brand",
            status="success",
            analysis_version=CURRENT_NORMALIZATION_VERSION,
        )
    )
    db.flush()
    db.commit()

    return {
        "project": project,
        "run": run,
        "prompt": prompt,
        "observation": observation,
        "scopes": scopes,
        "scopes_by_role": scopes_by_role,
        "brand_rows": brand_rows,
        "target": target,
        "competitor": competitor,
    }


@pytest.fixture
def corrupt_fact_run(db, session_factory):
    init_segment_ids(session_factory)

    def _factory(
        issue_code: str,
        *,
        status: str = "partial_success",
        analysis_status: str = "completed",
    ) -> _CorruptRun:
        seeded = _seed_base_run(db)
        run = seeded["run"]
        run.status = status
        run.analysis_status = analysis_status
        observation = seeded["observation"]
        scopes_by_role = seeded["scopes_by_role"]
        brand_rows = seeded["brand_rows"]

        if issue_code == "ORPHAN_OBSERVATION":
            # ObservationBrand 挂在本 Run 的 scope 上，但 observation_id 不存在
            db.add(
                ObservationBrand(
                    id=next_segment_id(),
                    observation_id=199_000_000_001,
                    run_brand_scope_id=scopes_by_role["target"].id,
                    is_mentioned=False,
                    mention_count=0,
                )
            )
        elif issue_code == "ORPHAN_COLLECTION_ATTEMPT":
            batch = ProviderBatch(
                run_id=run.id,
                provider_name="molizhishu",
                batch_no=1,
                status="completed",
                total_items=1,
            )
            db.add(batch)
            db.flush()
            db.add(
                CollectionAttempt(
                    id=next_segment_id(),
                    observation_id=199_000_000_002,
                    attempt_no=1,
                    provider_batch_id=batch.id,
                    provider_status="success",
                )
            )
        elif issue_code == "CROSS_PROJECT_OBSERVATION":
            other = MonitorProject(project_name="其他项目", status="active")
            db.add(other)
            db.flush()
            observation.project_id = other.id
        elif issue_code == "CROSS_RUN_BRAND_SCOPE":
            other_run = MonitorRun(
                run_no="RUN-FACT-INTEGRITY-OTHER",
                project_id=seeded["project"].id,
                prompt_set_id=run.prompt_set_id,
                prompt_set_version="v1",
                platform_codes=["integrity_p1"],
                total_tasks=1,
                expected_query_count=1,
                status="completed",
                collection_status="completed",
                analysis_status="completed",
                collection_source="official",
                fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
                fact_integrity_status="pending",
            )
            db.add(other_run)
            db.flush()
            other_scopes = brand_facts_repo.freeze_run_brand_scope(db, other_run)
            other_target = next(s for s in other_scopes if s.brand_role == "target")
            brand_rows["target"].run_brand_scope_id = other_target.id
        elif issue_code == "ANALYSIS_STATE_TARGET_MISMATCH":
            # brand 行属于 other_obs，但 AnalysisState 挂在原 observation 上
            other_obs = Observation(
                id=next_segment_id(),
                project_id=seeded["project"].id,
                run_id=run.id,
                prompt_id=seeded["prompt"].id,
                platform_code="integrity_p2",
                status="success",
                is_valid=True,
                contains_brand=True,
                raw_text="另一条",
                normalized_text="另一条",
            )
            db.add(other_obs)
            db.flush()
            brand_rows["competitor"].observation_id = other_obs.id
            db.add(
                ObservationAnalysisState(
                    id=next_segment_id(),
                    observation_id=observation.id,
                    observation_brand_id=brand_rows["competitor"].id,
                    analyzer_code="sentiment",
                    status="success",
                    analysis_version=CURRENT_NORMALIZATION_VERSION,
                )
            )
            run.expected_query_count = 2
            run.total_tasks = 2
        elif issue_code == "EXPECTED_OBSERVATION_COUNT_MISMATCH":
            run.expected_query_count = 9
        elif issue_code == "CONFIGURED_BRAND_FACT_COVERAGE_MISMATCH":
            db.delete(brand_rows["competitor"])
        else:
            raise AssertionError(f"unknown issue_code={issue_code}")

        db.commit()
        db.refresh(run)
        return _CorruptRun(db=db, id=run.id, orm=run)

    try:
        yield _factory
    finally:
        shutdown_id_generator()


@pytest.mark.parametrize(
    "issue_code",
    [
        "ORPHAN_OBSERVATION",
        "ORPHAN_COLLECTION_ATTEMPT",
        "CROSS_PROJECT_OBSERVATION",
        "CROSS_RUN_BRAND_SCOPE",
        "ANALYSIS_STATE_TARGET_MISMATCH",
        "EXPECTED_OBSERVATION_COUNT_MISMATCH",
        "CONFIGURED_BRAND_FACT_COVERAGE_MISMATCH",
    ],
)
def test_integrity_failure_preserves_stage_status(corrupt_fact_run, issue_code):
    run = corrupt_fact_run(issue_code, status="partial_success", analysis_status="completed")
    report = validate_run_fact_integrity(run.db, run.id)
    publish_run_after_integrity_check(run.db, run.id)
    assert report.issue_counts[issue_code] > 0
    assert run.fact_integrity_status == "failed"
    assert run.status == "partial_success"
    assert run.analysis_status == "completed"
    assert run.completed_at is not None


def test_integrity_report_contains_only_safe_fields(corrupt_fact_run):
    run = corrupt_fact_run("CROSS_PROJECT_OBSERVATION")
    report = validate_run_fact_integrity(run.db, run.id)
    payload = report.to_json()
    blob = str(payload)
    assert "杭州宋城很好" not in blob
    assert "raw_text" not in blob
    assert "raw_response" not in blob
    assert "api_key" not in blob.lower()
    assert "issue_counts" in payload
    assert "issue_samples" in payload
    for samples in payload["issue_samples"].values():
        assert len(samples) <= _SAMPLE_BOUND


def test_healthy_run_passes_integrity(db, session_factory):
    init_segment_ids(session_factory)
    try:
        seeded = _seed_base_run(db)
        run = seeded["run"]
        report = validate_run_fact_integrity(db, run.id)
        assert report.passed is True
        assert report.issue_counts == {}
        published = publish_run_after_integrity_check(db, run.id)
        assert published.fact_integrity_status == "passed"
        assert published.fact_integrity_checked_at is not None
        assert published.status == "partial_success"
        assert published.analysis_status == "completed"
    finally:
        shutdown_id_generator()


def test_healthy_run_integrity_publish_marks_projection_pending(
    db, session_factory, monkeypatch
):
    from app.core.config import get_settings
    from app.geo_monitoring.models import WorkCitationProjectionState
    from sqlalchemy import select

    init_segment_ids(session_factory)
    monkeypatch.setenv("WORK_CITATION_PROJECTION_ENABLED", "true")
    get_settings.cache_clear()
    try:
        seeded = _seed_base_run(db)
        run = seeded["run"]
        published = publish_run_after_integrity_check(db, run.id)
        assert published.fact_integrity_status == "passed"
        state = db.execute(
            select(WorkCitationProjectionState).where(
                WorkCitationProjectionState.run_id == run.id
            )
        ).scalar_one_or_none()
        assert state is not None
        assert state.status == "pending"
        assert state.source_fact_schema_version == run.fact_schema_version
    finally:
        get_settings.cache_clear()
        shutdown_id_generator()


def test_healthy_run_integrity_publish_does_not_mark_pending_when_disabled(
    db, session_factory, monkeypatch
):
    from app.core.config import get_settings
    from app.geo_monitoring.models import WorkCitationProjectionState
    from sqlalchemy import select

    init_segment_ids(session_factory)
    monkeypatch.setenv("WORK_CITATION_PROJECTION_ENABLED", "false")
    get_settings.cache_clear()
    try:
        seeded = _seed_base_run(db)
        run = seeded["run"]
        published = publish_run_after_integrity_check(db, run.id)
        assert published.fact_integrity_status == "passed"
        state = db.execute(
            select(WorkCitationProjectionState).where(
                WorkCitationProjectionState.run_id == run.id
            )
        ).scalar_one_or_none()
        assert state is None
    finally:
        get_settings.cache_clear()
        shutdown_id_generator()


@contextmanager
def _count_sql(engine):
    counter = SimpleNamespace(count=0)

    def _before(_conn, _cursor, statement, _parameters, _context, _executemany):
        sql = str(statement).lstrip().lower()
        if sql.startswith(("select", "with")):
            counter.count += 1

    event.listen(engine, "before_cursor_execute", _before)
    try:
        yield counter
    finally:
        event.remove(engine, "before_cursor_execute", _before)


def test_integrity_query_count_does_not_scale_with_observations(db, session_factory):
    init_segment_ids(session_factory)
    try:
        seeded = _seed_base_run(db)
        run = seeded["run"]
        prompt = seeded["prompt"]
        project = seeded["project"]
        scopes_by_role = seeded["scopes_by_role"]

        # 追加大量 Observation，查询次数不得随其线性增长
        for index in range(40):
            obs = Observation(
                id=next_segment_id(),
                project_id=project.id,
                run_id=run.id,
                prompt_id=prompt.id,
                platform_code=f"bulk_p{index}",
                status="success",
                is_valid=True,
                contains_brand=True,
                raw_text=f"批量 {index} 杭州宋城",
                normalized_text=f"批量 {index} 杭州宋城",
            )
            db.add(obs)
            db.flush()
            for role in ("target", "competitor"):
                db.add(
                    ObservationBrand(
                        id=next_segment_id(),
                        observation_id=obs.id,
                        run_brand_scope_id=scopes_by_role[role].id,
                        is_mentioned=True,
                        mention_count=1,
                    )
                )
            db.add(
                ObservationAnalysisState(
                    id=next_segment_id(),
                    observation_id=obs.id,
                    analyzer_code="brand",
                    status="success",
                )
            )
        run.expected_query_count = 41
        run.total_tasks = 41
        db.commit()

        engine = db.get_bind()
        with _count_sql(engine) as counter:
            validate_run_fact_integrity(db, run.id)
        assert counter.count <= _MAX_INTEGRITY_QUERIES
    finally:
        shutdown_id_generator()


def test_audit_recent_eligible_run_marks_failed_without_rewriting_stages(
    db, session_factory, monkeypatch
):
    init_segment_ids(session_factory)
    invalidated: list[int] = []
    monkeypatch.setattr(
        "app.geo_monitoring.services.fact_integrity.invalidate_project_scope_cache",
        lambda project_id: invalidated.append(project_id),
    )
    try:
        seeded = _seed_base_run(db)
        run = seeded["run"]
        run.fact_integrity_status = "passed"
        run.fact_integrity_checked_at = now_store()
        # 事后损坏：跨项目 Observation
        other = MonitorProject(project_name="审计损坏", status="active")
        db.add(other)
        db.flush()
        seeded["observation"].project_id = other.id
        db.commit()

        result = audit_recent_eligible_run_integrity(db, within_hours=24)
        db.refresh(run)
        assert result.checked_run_count >= 1
        assert result.failed_run_count >= 1
        assert run.fact_integrity_status == "failed"
        assert run.status == "partial_success"
        assert run.analysis_status == "completed"
        assert run.completed_at is not None
        assert run.project_id in invalidated
    finally:
        shutdown_id_generator()


def test_publish_rejects_when_analysis_not_ready(db, session_factory):
    from app.core.exceptions import BusinessException

    init_segment_ids(session_factory)
    try:
        seeded = _seed_base_run(db)
        run = seeded["run"]
        run.analysis_status = "running"
        db.commit()
        with pytest.raises(BusinessException) as exc_info:
            publish_run_after_integrity_check(db, run.id)
        assert exc_info.value.code == 40910
        db.refresh(run)
        assert run.fact_integrity_status == "pending"
        assert run.analysis_status == "running"
    finally:
        shutdown_id_generator()


def test_orphan_issue_count_uses_full_count_not_sample_limit(db, session_factory):
    """P1-2：issue_counts 必须用 COUNT(*)，不得被 samples LIMIT 截断低估。"""
    init_segment_ids(session_factory)
    try:
        seeded = _seed_base_run(db)
        run = seeded["run"]
        target_scope = seeded["scopes_by_role"]["target"]
        orphan_total = 45
        for index in range(orphan_total):
            db.add(
                ObservationBrand(
                    id=next_segment_id(),
                    observation_id=199_100_000_000 + index,
                    run_brand_scope_id=target_scope.id,
                    is_mentioned=False,
                    mention_count=0,
                )
            )
        db.commit()

        report = validate_run_fact_integrity(db, run.id)
        assert report.issue_counts["ORPHAN_OBSERVATION"] == orphan_total
        assert len(report.issue_samples["ORPHAN_OBSERVATION"]) <= _SAMPLE_BOUND
        assert len(report.issue_samples["ORPHAN_OBSERVATION"]) > 0
    finally:
        shutdown_id_generator()


# ---------------------------------------------------------------------------
# Task 6：Run 发布原子状态触发（passed + RunState pending + source_generation）
# ---------------------------------------------------------------------------


def _project_source_generation(db, project_id: int) -> int:
    from sqlalchemy import select

    from app.geo_monitoring.models import WorkCitationProjectProjectionState

    value = db.execute(
        select(WorkCitationProjectProjectionState.source_generation).where(
            WorkCitationProjectProjectionState.project_id == project_id
        )
    ).scalar_one_or_none()
    return int(value) if value is not None else 0


def test_publish_passed_atomically_creates_run_state_bumps_generation_and_kicks_post_commit(
    db, session_factory, monkeypatch
):
    """passed 与 RunState pending、source_generation 递增同事务；kick 严格在提交后。"""
    from app.core.config import get_settings
    from app.geo_monitoring.models import WorkCitationProjectionState

    init_segment_ids(session_factory)
    monkeypatch.setenv("WORK_CITATION_PROJECTION_ENABLED", "true")
    get_settings.cache_clear()
    kick_calls: list[bool] = []

    def _kick_with_post_commit_proof():
        # kick 必须发生在 commit 之后：新会话必须能读到已提交的 passed 与 pending
        with session_factory() as check_db:
            run_row = check_db.get(MonitorRun, seeded_run_id)
            state_row = check_db.execute(
                select(WorkCitationProjectionState).where(
                    WorkCitationProjectionState.run_id == seeded_run_id
                )
            ).scalar_one_or_none()
            assert run_row.fact_integrity_status == "passed"
            assert state_row is not None
            assert state_row.status == "pending"
        kick_calls.append(True)

    monkeypatch.setattr(
        "app.geo_monitoring.services.work_citation_projection_dispatch."
        "kick_work_citation_projection_dispatch",
        _kick_with_post_commit_proof,
    )
    try:
        seeded = _seed_base_run(db)
        run = seeded["run"]
        seeded_run_id = run.id
        published = publish_run_after_integrity_check(db, run.id)
        assert published.fact_integrity_status == "passed"
        assert kick_calls == [True]
        state = db.execute(
            select(WorkCitationProjectionState).where(
                WorkCitationProjectionState.run_id == run.id
            )
        ).scalar_one()
        assert state.status == "pending"
        assert _project_source_generation(db, run.project_id) == 1
    finally:
        get_settings.cache_clear()
        shutdown_id_generator()


def test_publish_bump_failure_rolls_back_passed_and_run_state_atomically(
    session_factory, monkeypatch
):
    """source_generation 递增失败时，passed 与 RunState 不得部分提交。"""
    from app.core.config import get_settings
    from app.geo_monitoring.models import (
        WorkCitationProjectProjectionState,
        WorkCitationProjectionState,
    )

    monkeypatch.setenv("WORK_CITATION_PROJECTION_ENABLED", "true")
    get_settings.cache_clear()

    def _bump_failure(db, project_id):
        raise RuntimeError("bump failed")

    monkeypatch.setattr(
        "app.geo_monitoring.services.work_citation_projection_state."
        "bump_project_source_generation",
        _bump_failure,
    )
    init_segment_ids(session_factory)
    try:
        with session_factory() as seed_db:
            seeded = _seed_base_run(seed_db)
            run_id = seeded["run"].id
            project_id = seeded["project"].id
        pub_db = session_factory()
        try:
            with pytest.raises(RuntimeError):
                publish_run_after_integrity_check(pub_db, run_id)
        finally:
            pub_db.rollback()
            pub_db.close()
        with session_factory() as check_db:
            run_row = check_db.get(MonitorRun, run_id)
            assert run_row.fact_integrity_status == "pending"
            state = check_db.execute(
                select(WorkCitationProjectionState).where(
                    WorkCitationProjectionState.run_id == run_id
                )
            ).scalar_one_or_none()
            assert state is None
            project_state = check_db.execute(
                select(WorkCitationProjectProjectionState).where(
                    WorkCitationProjectProjectionState.project_id == project_id
                )
            ).scalar_one_or_none()
            assert project_state is None
    finally:
        get_settings.cache_clear()
        shutdown_id_generator()


def test_audit_fail_and_repass_each_bump_source_generation(db, session_factory, monkeypatch):
    """passed→failed（审计）与重新 passed 均递增项目 source_generation。"""
    from app.core.config import get_settings
    from app.geo_monitoring.models import (
        MonitorProject,
        WorkCitationProjectionState,
    )

    init_segment_ids(session_factory)
    monkeypatch.setattr(
        "app.geo_monitoring.services.fact_integrity.invalidate_project_scope_cache",
        lambda project_id: None,
    )
    monkeypatch.setattr(
        "app.geo_monitoring.services.work_citation_projection_dispatch."
        "kick_work_citation_projection_dispatch",
        lambda: None,
    )
    monkeypatch.setenv("WORK_CITATION_PROJECTION_ENABLED", "true")
    get_settings.cache_clear()
    try:
        seeded = _seed_base_run(db)
        run = seeded["run"]
        project_id = run.project_id
        observation = seeded["observation"]

        # 1) 首次通过：pending RunState + generation 1
        publish_run_after_integrity_check(db, run.id)
        state = db.execute(
            select(WorkCitationProjectionState).where(
                WorkCitationProjectionState.run_id == run.id
            )
        ).scalar_one()
        assert state.status == "pending"
        assert _project_source_generation(db, project_id) == 1

        # 模拟 Run Actor 已完成后，审计发现事实损坏：passed→failed 递增代数
        state.status = "completed"
        db.commit()
        other = MonitorProject(project_name="审计再损坏", status="active")
        db.add(other)
        db.flush()
        observation.project_id = other.id
        db.commit()

        result = audit_recent_eligible_run_integrity(db, within_hours=24)
        assert result.failed_run_count >= 1
        db.refresh(state)
        assert state.status == "stale"
        assert _project_source_generation(db, project_id) == 2

        # 2) 修复后重新发布通过：再次递增代数，RunState 回到 pending
        observation.project_id = project_id
        db.commit()
        republished = publish_run_after_integrity_check(db, run.id)
        assert republished.fact_integrity_status == "passed"
        db.refresh(state)
        assert state.status == "pending"
        assert _project_source_generation(db, project_id) == 3
    finally:
        get_settings.cache_clear()
        shutdown_id_generator()
