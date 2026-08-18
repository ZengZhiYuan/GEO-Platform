"""PostgreSQL 并发、查询计划与 5 秒锁超时契约（opt-in：仅 MIGRATION_TEST_DATABASE_URL）。

SQLite 无法证明行锁行为（设计 §17.2），本文件所有用例仅由
``MIGRATION_TEST_DATABASE_URL`` 门控；未配置时显式 SKIP，绝不连接其他数据库。
查询计划用例只执行 ``EXPLAIN (FORMAT JSON)`` 断言时间谓词存在并记录扫描/排序
节点；不执行 ``EXPLAIN (ANALYZE, BUFFERS)``，不得修改 0045 猜测索引
（brief Step 2 硬约束：索引变更仅当脱敏生产量级证据出现，且独立迁移追加）。

覆盖（brief Step 1）：
- 不同作品 claim 并行提交不被项目级锁串行化；
- 同作品严格串行，最终代数正确且无重复事件；
- Run 与 Work 同一作品冲突按行锁串行，无重复事件；
- 暂存后 generation / source_generation 变化 → 整体丢弃暂存（无写入）；
- 升序多作品锁无死锁（交叉 Run 场景）；
- 5 秒 lock_timeout → 完整回滚 + 可重试错误码；
- 旧 barrier token 无权释放新 barrier（token CAS）。
"""

from __future__ import annotations

import json
import threading
import time
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import and_, exists, func, or_, select, text, update
from sqlalchemy.dialects import postgresql

from app.core.timezone import now_store, now_utc
from app.geo_monitoring.models import (
    AIPlatform,
    MonitorProject,
    MonitorRun,
    Prompt,
    PromptSet,
    TrackedWork,
    TrackedWorkUrlAlias,
    WorkCitationDaily,
    WorkCitationEvent,
    WorkCitationProjectProjectionState,
    WorkCitationProjectionState,
    WorkCitationWorkProjectionState,
)
from app.geo_monitoring.observation_models import (
    CURRENT_FACT_SCHEMA_VERSION,
    CURRENT_METRIC_VERSION,
    CURRENT_NORMALIZATION_VERSION,
    Observation,
    ObservationCitation,
)
from app.geo_monitoring.services.citation_urls import build_citation_url_match_key
from app.geo_monitoring.services.work_citation_projection import (
    CURRENT_WORK_CITATION_PROJECTION_VERSION,
    ProjectionBuildError,
    replace_run_projection_claim,
    replace_work_projection_claim,
)
from app.geo_monitoring.services.work_citation_projection_state import (
    bump_project_source_generation,
    request_work_projection,
)
from tests.geo_monitoring.test_work_citation_projection_performance_contract import (
    _pg_engine_url,
    _pg_factory,
    _pg_freeze_run_claim,
    _pg_freeze_work_claim,
    _pg_seed_multi_work_run,
    _pg_seed_single_work_run,
)

_UTC = timezone.utc
_WINDOW_START = datetime(2026, 8, 1, 0, 0, 0, tzinfo=_UTC)
_WINDOW_END = datetime(2026, 8, 20, 0, 0, 0, tzinfo=_UTC)


def _event_count(db, **filters) -> int:
    stmt = select(func.count()).select_from(WorkCitationEvent)
    for column, value in filters.items():
        stmt = stmt.where(getattr(WorkCitationEvent, column) == value)
    return int(db.scalar(stmt) or 0)


def _daily_count(db, **filters) -> int:
    stmt = select(func.count()).select_from(WorkCitationDaily)
    for column, value in filters.items():
        stmt = stmt.where(getattr(WorkCitationDaily, column) == value)
    return int(db.scalar(stmt) or 0)


def _work_state(db, work_id) -> WorkCitationWorkProjectionState:
    return db.execute(
        select(WorkCitationWorkProjectionState).where(
            WorkCitationWorkProjectionState.work_id == work_id
        )
    ).scalar_one()


def _run_state(db, run_id) -> WorkCitationProjectionState:
    return db.execute(
        select(WorkCitationProjectionState).where(
            WorkCitationProjectionState.run_id == run_id
        )
    ).scalar_one()


@pytest.mark.integration
def test_pg_different_work_ids_commit_in_parallel():
    """不同作品：行锁协议只锁各自作品行，另一作品 claim 不等待即可提交（非项目级锁）。"""
    url = _pg_engine_url()
    if not url:
        pytest.skip("未配置 MIGRATION_TEST_DATABASE_URL，跳过 PostgreSQL 并发提交契约")
    factory, engine = _pg_factory(url)
    seeded = _pg_seed_multi_work_run(factory, work_count=2)
    work_a, work_b = seeded["work_ids"]
    claim_a = _pg_freeze_work_claim(
        factory,
        work_a,
        token="pg-par-a",
        operation="rebuild",
        window_start_at=_WINDOW_START,
        requested_at=_WINDOW_END,
    )
    claim_b = _pg_freeze_work_claim(
        factory,
        work_b,
        token="pg-par-b",
        operation="rebuild",
        window_start_at=_WINDOW_START,
        requested_at=_WINDOW_END,
    )

    # A 会话持有作品 A 行锁（不提交）；B 的整条 claim 提交必须不被阻塞。
    with engine.connect() as conn:
        trans = conn.begin()
        conn.execute(
            text("SELECT id FROM geo_tracked_work WHERE id = :wid FOR UPDATE"),
            {"wid": work_a},
        )
        outcome: dict = {}

        def _run_b() -> None:
            try:
                outcome["count"] = replace_work_projection_claim(factory, claim_b)
            except Exception as exc:  # noqa: BLE001 - 记录任何锁错误供断言
                outcome["error"] = repr(exc)

        thread = threading.Thread(target=_run_b)
        thread.start()
        thread.join(timeout=30)
        assert not thread.is_alive(), "不同作品 claim 被串行化（疑似项目级锁）"
        assert "error" not in outcome, outcome["error"]
        assert outcome["count"] == 1
        trans.rollback()

    # A 释放后提交（与 B 完全并行路径）
    assert replace_work_projection_claim(factory, claim_a) == 1
    with factory() as db:
        for wid in (work_a, work_b):
            assert _event_count(db, work_id=wid) == 1
            assert _work_state(db, wid).status == "completed"


@pytest.mark.integration
def test_pg_work_projection_keeps_legacy_null_tenant_events():
    """历史空租户作品有引用时，PG 暂存重建仍发布事件与日桶。"""
    url = _pg_engine_url()
    if not url:
        pytest.skip("未配置 MIGRATION_TEST_DATABASE_URL，跳过 PostgreSQL 空租户投影契约")
    factory, _engine = _pg_factory(url)
    seeded = _pg_seed_single_work_run(factory)
    work_id = seeded["work_id"]

    # 模拟 tenant_id 尚未回填的历史作品及其别名；二者为空才能命中空值安全关联。
    with factory() as db:
        work = db.get(TrackedWork, work_id)
        assert work is not None
        alias = db.execute(
            select(TrackedWorkUrlAlias).where(TrackedWorkUrlAlias.work_id == work_id)
        ).scalar_one()
        work.tenant_id = None
        alias.tenant_id = None
        db.commit()

    claim = _pg_freeze_work_claim(
        factory,
        work_id,
        token="pg-null-tenant",
        operation="rebuild",
        window_start_at=_WINDOW_START,
        requested_at=_WINDOW_END,
    )

    assert replace_work_projection_claim(factory, claim) == 1

    with factory() as db:
        event = db.execute(
            select(WorkCitationEvent).where(WorkCitationEvent.work_id == work_id)
        ).scalar_one()
        daily = db.execute(
            select(WorkCitationDaily).where(WorkCitationDaily.work_id == work_id)
        ).scalar_one()
        assert event.tenant_id is None
        assert daily.tenant_id is None
        assert _work_state(db, work_id).status == "completed"


@pytest.mark.integration
def test_pg_same_work_id_strictly_serializes_and_final_generation_correct(monkeypatch):
    """同作品：行锁被占用时 claim 等至锁超时；释放后旧代 claim 无权完成新代。"""
    url = _pg_engine_url()
    if not url:
        pytest.skip("未配置 MIGRATION_TEST_DATABASE_URL，跳过 PostgreSQL 同作品串行契约")
    factory, engine = _pg_factory(url)
    seeded = _pg_seed_single_work_run(factory)
    work_id = seeded["work_id"]
    claim_1 = _pg_freeze_work_claim(
        factory,
        work_id,
        token="pg-same-1",
        operation="rebuild",
        window_start_at=_WINDOW_START,
        requested_at=_WINDOW_END,
    )

    monkeypatch.setenv("WORK_CITATION_PROJECTION_LOCK_TIMEOUT_SECONDS", "1")
    from app.core.config import get_settings

    get_settings.cache_clear()
    try:
        with engine.connect() as conn:
            trans = conn.begin()
            conn.execute(
                text("SELECT id FROM geo_tracked_work WHERE id = :wid FOR UPDATE"),
                {"wid": work_id},
            )
            with pytest.raises(ProjectionBuildError) as exc_info:
                replace_work_projection_claim(factory, claim_1)
            assert exc_info.value.code == "projection_lock_timeout"
            trans.rollback()
    finally:
        get_settings.cache_clear()

    # 第 1 代完成
    assert replace_work_projection_claim(factory, claim_1) == 1
    # 第 2 代请求（后续别名/事实演进）→ 旧代（gen1 + 旧 token）无权完成新代
    claim_2 = _pg_freeze_work_claim(
        factory,
        work_id,
        token="pg-same-2",
        operation="rebuild",
        window_start_at=_WINDOW_START,
        requested_at=_WINDOW_END,
    )
    with pytest.raises(ProjectionBuildError) as exc_info:
        replace_work_projection_claim(factory, claim_1)  # 第 1 代 claim 重放
    assert exc_info.value.code == "projection_generation_superseded"
    assert replace_work_projection_claim(factory, claim_2) == 1

    with factory() as db:
        state = _work_state(db, work_id)
        assert state.requested_generation == 2
        assert state.completed_generation == 2
        assert state.status == "completed"
        # 两代窗口重叠只保留一份事件（无重复）
        assert _event_count(db, work_id=work_id) == 1


@pytest.mark.integration
def test_pg_run_and_work_conflict_on_same_work_serialize_by_row_lock(monkeypatch):
    """Run 与 Work 同时命中同一作品：统一按作品行锁串行，唯一约束兜底无重复。"""
    url = _pg_engine_url()
    if not url:
        pytest.skip("未配置 MIGRATION_TEST_DATABASE_URL，跳过 PostgreSQL Run/Work 冲突契约")
    factory, engine = _pg_factory(url)
    seeded = _pg_seed_single_work_run(factory)
    work_id = seeded["work_id"]
    run_id = seeded["run_id"]
    claim_work = _pg_freeze_work_claim(
        factory,
        work_id,
        token="pg-rw-w",
        operation="rebuild",
        window_start_at=_WINDOW_START,
        requested_at=_WINDOW_END,
    )
    _pg_freeze_run_claim(factory, run_id, "pg-rw-r")

    monkeypatch.setenv("WORK_CITATION_PROJECTION_LOCK_TIMEOUT_SECONDS", "1")
    from app.core.config import get_settings

    get_settings.cache_clear()
    try:
        with engine.connect() as conn:
            trans = conn.begin()
            conn.execute(
                text("SELECT id FROM geo_tracked_work WHERE id = :wid FOR UPDATE"),
                {"wid": work_id},
            )
            with pytest.raises(ProjectionBuildError) as exc_info:
                replace_run_projection_claim(factory, run_id, "pg-rw-r", 0)
            assert exc_info.value.code == "projection_lock_timeout"
            trans.rollback()
    finally:
        get_settings.cache_clear()

    # 释放后 Run 先完成，Work 随后完成（同一 obs 同源 → 唯一约束幂等）
    assert replace_run_projection_claim(factory, run_id, "pg-rw-r", 0) == 1
    assert replace_work_projection_claim(factory, claim_work) == 1
    with factory() as db:
        duplicates = db.scalar(
            select(func.count())
            .select_from(
                select(WorkCitationEvent.work_id, WorkCitationEvent.observation_id)
                .group_by(WorkCitationEvent.work_id, WorkCitationEvent.observation_id)
                .having(func.count() > 1)
                .subquery()
            )
        ) or 0
        assert duplicates == 0
        assert _event_count(db, work_id=work_id) == 1
        assert _run_state(db, run_id).status == "completed"
        assert _work_state(db, work_id).status == "completed"


@pytest.mark.integration
def test_pg_staging_discarded_when_generation_or_source_generation_changes(monkeypatch):
    """暂存提交后、TX2 复核前的事实演进：generation / source_generation 变化丢弃暂存。"""
    url = _pg_engine_url()
    if not url:
        pytest.skip("未配置 MIGRATION_TEST_DATABASE_URL，跳过 PostgreSQL 暂存丢弃契约")
    factory, engine = _pg_factory(url)
    from app.geo_monitoring.services import work_citation_projection as svc

    seeded = _pg_seed_single_work_run(factory)
    work_id = seeded["work_id"]
    project_id = seeded["project_id"]
    claim_1 = _pg_freeze_work_claim(
        factory,
        work_id,
        token="pg-stg-1",
        operation="rebuild",
        window_start_at=_WINDOW_START,
        requested_at=_WINDOW_END,
    )

    orig_lock = svc.lock_tracked_works

    # 变体 1：TX1 暂存提交后、TX2 锁内复核前，并发请求新代（generation 演进）
    def _bump_generation_then_lock(db, pid, work_ids):
        with factory() as bump_db:
            work = bump_db.execute(
                select(TrackedWork).where(TrackedWork.id == work_id)
            ).scalar_one()
            request_work_projection(
                bump_db, work, reason="alias_changed", operation="rebuild", priority=2
            )
            bump_db.commit()
        return orig_lock(db, pid, work_ids)

    monkeypatch.setattr(svc, "lock_tracked_works", _bump_generation_then_lock)
    with pytest.raises(ProjectionBuildError) as exc_info:
        replace_work_projection_claim(factory, claim_1)
    assert exc_info.value.code == "projection_generation_superseded"
    monkeypatch.setattr(svc, "lock_tracked_works", orig_lock)

    with factory() as db:
        assert _event_count(db, work_id=work_id) == 0  # 暂存整体丢弃
        assert _daily_count(db, work_id=work_id) == 0
        state = _work_state(db, work_id)
        assert state.requested_generation == 2
        assert state.completed_generation == 0
        assert state.dispatch_token is None  # 新一代请求清空旧 token

    # 变体 2：source_generation 演进 → projection_source_generation_changed
    claim_2 = _pg_freeze_work_claim(
        factory,
        work_id,
        token="pg-stg-2",
        operation="rebuild",
        window_start_at=_WINDOW_START,
        requested_at=_WINDOW_END,
    )

    def _bump_source_then_lock(db, pid, work_ids):
        with factory() as bump_db:
            bump_project_source_generation(bump_db, project_id)
            bump_db.commit()
        return orig_lock(db, pid, work_ids)

    monkeypatch.setattr(svc, "lock_tracked_works", _bump_source_then_lock)
    with pytest.raises(ProjectionBuildError) as exc_info:
        replace_work_projection_claim(factory, claim_2)
    assert exc_info.value.code == "projection_source_generation_changed"
    monkeypatch.setattr(svc, "lock_tracked_works", orig_lock)

    with factory() as db:
        assert _event_count(db, work_id=work_id) == 0
        assert _work_state(db, work_id).requested_generation == 3

    # 恢复：新 claim 冻结演进后的 source_generation=1，可正常完成
    claim_3 = _pg_freeze_work_claim(
        factory,
        work_id,
        token="pg-stg-3",
        operation="rebuild",
        window_start_at=_WINDOW_START,
        requested_at=_WINDOW_END,
    )
    assert replace_work_projection_claim(factory, claim_3) == 1
    with factory() as db:
        state = _work_state(db, work_id)
        assert state.requested_generation == 4
        assert state.completed_generation == 4
        assert state.status == "completed"
        assert _event_count(db, work_id=work_id) == 1


def _pg_seed_overlapping_runs(factory) -> dict:
    """同一项目两个 Run 交叉命中 4 件作品：R1→W1..W3，R2→W2..W4。"""
    with factory() as db:
        project = MonitorProject(
            project_name="PG 死锁", status="active", timezone="Asia/Shanghai"
        )
        db.add(project)
        db.flush()
        prompt_set = PromptSet(
            project_id=project.id,
            set_name="问题集",
            version_no="v1",
            status="active",
            prompt_count=4,
        )
        db.add(prompt_set)
        db.flush()
        db.add(
            AIPlatform(
                platform_code="qwen_web",
                platform_name="通义千问网页",
                adapter_type="openai_compatible",
                enabled=True,
                citation_supported=True,
            )
        )

        def _make_run(run_no: str, completed_at: datetime) -> MonitorRun:
            run = MonitorRun(
                run_no=run_no,
                project_id=project.id,
                prompt_set_id=prompt_set.id,
                prompt_set_version="v1",
                trigger_type="manual",
                status="completed",
                collection_status="completed",
                analysis_status="completed",
                report_status="skipped",
                collection_source="official",
                platform_codes=["qwen_web"],
                fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
                normalization_version=CURRENT_NORMALIZATION_VERSION,
                metric_version=CURRENT_METRIC_VERSION,
                fact_integrity_status="passed",
                completed_at=completed_at,
                finished_at=completed_at,
            )
            db.add(run)
            db.flush()
            return run

        run_1 = _make_run("RUN-PG-DL-1", datetime(2026, 8, 10, 10, 0, 0))
        run_2 = _make_run("RUN-PG-DL-2", datetime(2026, 8, 11, 10, 0, 0))
        works: dict[int, TrackedWork] = {}
        prompts: dict[int, Prompt] = {}
        for index in range(1, 5):
            key = build_citation_url_match_key(f"https://example.com/pg/dl/{index}")
            assert key is not None
            work = TrackedWork(
                project_id=project.id,
                tenant_id=1,
                title=f"PG 死锁作品 {index}",
                source_url=key.normalized_url,
                normalized_url=key.normalized_url,
                url_match_version=key.version,
                url_match_hash=key.sha256,
                normalized_domain="example.com",
            )
            db.add(work)
            db.flush()
            works[index] = work
            db.add(
                TrackedWorkUrlAlias(
                    project_id=project.id,
                    tenant_id=1,
                    work_id=work.id,
                    alias_type="submitted",
                    url=key.normalized_url,
                    normalized_url=key.normalized_url,
                    url_match_version=key.version,
                    url_match_hash=key.sha256,
                    discovered_at=datetime(2026, 8, 1),
                )
            )
            prompt = Prompt(
                prompt_set_id=prompt_set.id,
                prompt_code=f"p{index}",
                prompt_text=f"哪个作品更好？{index}",
                enabled=True,
            )
            db.add(prompt)
            db.flush()
            prompts[index] = prompt

        obs_serial = 830000000000
        cite_serial = 840000000000

        def _cite(run: MonitorRun, work: TrackedWork, prompt: Prompt) -> None:
            nonlocal obs_serial, cite_serial
            obs_serial += 1
            cite_serial += 1
            obs = Observation(
                id=obs_serial,
                project_id=project.id,
                run_id=run.id,
                prompt_id=prompt.id,
                platform_code="qwen_web",
                status="success",
                is_valid=True,
                contains_brand=True,
                collected_at=datetime(2026, 8, 10, 9, 0, 0),
            )
            db.add(obs)
            db.flush()
            db.add(
                ObservationCitation(
                    id=cite_serial,
                    observation_id=obs.id,
                    citation_no=1,
                    url=work.normalized_url,
                    normalized_url=work.normalized_url,
                    url_match_version=work.url_match_version,
                    url_match_hash=work.url_match_hash,
                    is_citation=True,
                )
            )

        for work_index in (1, 2, 3):
            _cite(run_1, works[work_index], prompts[work_index])
        for work_index in (2, 3, 4):
            _cite(run_2, works[work_index], prompts[work_index])
        db.commit()
        return {
            "project_id": project.id,
            "run_1": run_1.id,
            "run_2": run_2.id,
            "work_ids": [works[i].id for i in (1, 2, 3, 4)],
        }


@pytest.mark.integration
def test_pg_multi_work_ascending_lock_order_is_deadlock_free():
    """升序锁序：交叉 Run 同时替换（R1→W1..W3 与 R2→W2..W4）无死锁、无锁超时。"""
    url = _pg_engine_url()
    if not url:
        pytest.skip("未配置 MIGRATION_TEST_DATABASE_URL，跳过 PostgreSQL 死锁契约")
    factory, engine = _pg_factory(url)
    seeded = _pg_seed_overlapping_runs(factory)
    _pg_freeze_run_claim(factory, seeded["run_1"], "pg-dl-1")
    _pg_freeze_run_claim(factory, seeded["run_2"], "pg-dl-2")

    outcomes: list[str] = []
    start = threading.Barrier(2)

    def _run_one(run_id: int, token: str) -> None:
        start.wait()
        try:
            count = replace_run_projection_claim(factory, run_id, token, 0)
            outcomes.append(f"ok:{count}")
        except Exception as exc:  # noqa: BLE001 - 记录任何锁错误供断言
            outcomes.append(
                f"error:{getattr(exc, 'code', None) or exc.__class__.__name__}"
            )

    threads = [
        threading.Thread(target=_run_one, args=(seeded["run_1"], "pg-dl-1")),
        threading.Thread(target=_run_one, args=(seeded["run_2"], "pg-dl-2")),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    assert all(not thread.is_alive() for thread in threads), f"死锁或长锁等待: {outcomes}"
    assert sorted(outcomes) == ["ok:3", "ok:3"], outcomes

    with factory() as db:
        for run_id in (seeded["run_1"], seeded["run_2"]):
            assert _event_count(db, run_id=run_id) == 3
            assert _run_state(db, run_id).status == "completed"
        # 每件作品的事件数 = 命中它的观察数：W1/W4 各 1，W2/W3 各 2
        # （两个 Run 各有一个不同观察命中）。事件唯一性按 (work, observation)，
        # 因此断言同 (work_id, observation_id) 绝不重复。
        for wid, expected in zip(seeded["work_ids"], (1, 2, 2, 1)):
            assert _event_count(db, work_id=wid) == expected
        duplicate_pairs = db.scalar(
            select(func.count())
            .select_from(
                select(WorkCitationEvent.work_id, WorkCitationEvent.observation_id)
                .group_by(WorkCitationEvent.work_id, WorkCitationEvent.observation_id)
                .having(func.count() > 1)
                .subquery()
            )
        ) or 0
        assert duplicate_pairs == 0


@pytest.mark.integration
def test_pg_5s_lock_timeout_full_rollback_and_retryable(monkeypatch):
    """5 秒 lock_timeout：整体回滚（事件/日桶零写入、代数不推进）+ 可重试错误码。"""
    url = _pg_engine_url()
    if not url:
        pytest.skip("未配置 MIGRATION_TEST_DATABASE_URL，跳过 PostgreSQL 锁超时回滚契约")
    factory, engine = _pg_factory(url)
    seeded = _pg_seed_single_work_run(factory)
    work_id = seeded["work_id"]
    claim = _pg_freeze_work_claim(
        factory,
        work_id,
        token="pg-5s",
        operation="rebuild",
        window_start_at=_WINDOW_START,
        requested_at=_WINDOW_END,
    )

    monkeypatch.setenv("WORK_CITATION_PROJECTION_LOCK_TIMEOUT_SECONDS", "5")
    from app.core.config import get_settings

    get_settings.cache_clear()
    try:
        with engine.connect() as conn:
            trans = conn.begin()
            conn.execute(
                text("SELECT id FROM geo_tracked_work WHERE id = :wid FOR UPDATE"),
                {"wid": work_id},
            )
            started = time.monotonic()
            with pytest.raises(ProjectionBuildError) as exc_info:
                replace_work_projection_claim(factory, claim)
            elapsed = time.monotonic() - started
            assert exc_info.value.code == "projection_lock_timeout"
            assert 4.0 <= elapsed <= 40.0, f"锁等待实际 {elapsed:.1f}s，未按 5 秒回滚"
            trans.rollback()
        # 完整回滚：事件/日桶零写入，状态仍 running 且代数未推进
        with factory() as db:
            assert _event_count(db, work_id=work_id) == 0
            assert _daily_count(db, work_id=work_id) == 0
            state = _work_state(db, work_id)
            assert state.status == "running"
            assert state.requested_generation == 1
            assert state.completed_generation == 0
    finally:
        get_settings.cache_clear()

    # 释放后重试成功：projection_lock_timeout 是可重试错误码（非终态）
    assert replace_work_projection_claim(factory, claim) == 1
    with factory() as db:
        state = _work_state(db, work_id)
        assert state.status == "completed"
        assert state.completed_generation == 1
        assert _event_count(db, work_id=work_id) == 1


@pytest.mark.integration
def test_pg_old_barrier_token_cannot_release_new_barrier():
    """barrier token CAS：旧 token 不能释放/续租被新 token 接管的新屏障。"""
    url = _pg_engine_url()
    if not url:
        pytest.skip("未配置 MIGRATION_TEST_DATABASE_URL，跳过 PostgreSQL barrier token 契约")
    factory, engine = _pg_factory(url)
    from app.geo_monitoring.services.work_citation_projection_dispatch import (
        _renew_or_takeover_barrier,
        release_run_projection_barrier,
        renew_run_projection_barrier,
    )

    seeded = _pg_seed_single_work_run(factory)
    project_id = seeded["project_id"]
    run_id = seeded["run_id"]
    settings = SimpleNamespace(
        WORK_CITATION_PROJECTION_RUN_BARRIER_LEASE_SECONDS=360
    )
    now = now_utc()

    with factory() as db:
        old_token = _renew_or_takeover_barrier(db, settings, project_id, run_id, now)
        db.commit()
        assert old_token

    # 第一屏障被正常释放（Run 终态路径）
    with factory() as db:
        release_run_projection_barrier(db, project_id, run_id, old_token)
        db.commit()
        row = db.execute(
            select(WorkCitationProjectProjectionState).where(
                WorkCitationProjectProjectionState.project_id == project_id
            )
        ).scalar_one()
        assert row.run_barrier_active is False

    # 新 Run 建立新屏障（新 token）
    with factory() as db:
        new_token = _renew_or_takeover_barrier(db, settings, project_id, run_id, now)
        db.commit()
        assert new_token != old_token
        row = db.execute(
            select(WorkCitationProjectProjectionState).where(
                WorkCitationProjectProjectionState.project_id == project_id
            )
        ).scalar_one()
        assert row.run_barrier_token == new_token
        assert row.run_barrier_run_state_id == run_id

    # 旧 token 无权释放新屏障
    with factory() as db:
        release_run_projection_barrier(db, project_id, run_id, old_token)
        db.commit()
        row = db.execute(
            select(WorkCitationProjectProjectionState).where(
                WorkCitationProjectProjectionState.project_id == project_id
            )
        ).scalar_one()
        assert row.run_barrier_active is True
        assert row.run_barrier_token == new_token
        # 旧 token 续租也不命中（CAS）
        assert (
            renew_run_projection_barrier(db, project_id, run_id, old_token) is False
        )
        db.rollback()

    # 新 token 正常解除
    with factory() as db:
        release_run_projection_barrier(db, project_id, run_id, new_token)
        db.commit()
        row = db.execute(
            select(WorkCitationProjectProjectionState).where(
                WorkCitationProjectProjectionState.project_id == project_id
            )
        ).scalar_one()
        assert row.run_barrier_active is False


# ---------------------------------------------------------------------------
# 查询计划契约（EXPLAIN (FORMAT JSON)，brief Step 2）
# ---------------------------------------------------------------------------


def _explain_plan(db, sql: str) -> list[dict]:
    rows = db.execute(text(f"EXPLAIN (FORMAT JSON) {sql}")).scalars().all()
    plans: list[dict] = []
    for row in rows:
        if isinstance(row, (str, bytes, bytearray)):
            parsed = json.loads(row)
        else:
            # psycopg2 下 SQLAlchemy 已注册 json 类型解码器，
            # EXPLAIN (FORMAT JSON) 的 json 列会直接返回已解析的 list
            parsed = row
        plans.extend(parsed)
    assert plans, "EXPLAIN (FORMAT JSON) 未返回计划"
    return plans


def _plan_nodes(plan: dict):
    yield plan
    for child in plan.get("Plans", []) or []:
        yield from _plan_nodes(child)
    inner = plan.get("Plan")
    if isinstance(inner, dict):
        # EXPLAIN (FORMAT JSON) 顶层是 {"Plan": {...}} 包装，树挂在 "Plan" 键下
        yield from _plan_nodes(inner)


def _plan_meta(plans: list[dict]) -> tuple[str, list[str], list[str]]:
    """返回 (全文, 扫描节点列表, 排序节点列表) 供断言与记录（不修改 0045 索引）。"""
    chunks: list[str] = []
    scans: list[str] = []
    sorts: list[str] = []
    for plan in plans:
        for node in _plan_nodes(plan):
            node_type = str(node.get("Node Type", ""))
            chunks.append(json.dumps(node, ensure_ascii=False, sort_keys=True))
            if "Scan" in node_type:
                scans.append(node_type)
            if "Sort" in node_type:
                sorts.append(node_type)
    return "\n".join(chunks), scans, sorts


@pytest.mark.integration
def test_pg_explain_work_30d_sql_time_predicates_and_nodes():
    """30 天 Work 窗口 SQL：completed_at 半开区间谓词保留且下推，计划可执行并记录节点。"""
    url = _pg_engine_url()
    if not url:
        pytest.skip("未配置 MIGRATION_TEST_DATABASE_URL，跳过 PostgreSQL 查询计划契约")
    factory, engine = _pg_factory(url)
    from app.geo_monitoring.services import work_citation_projection as svc

    with factory() as db:
        start_at_utc = datetime(2026, 7, 17, 0, 0, 0, tzinfo=_UTC)
        end_at_utc = datetime(2026, 8, 16, 0, 0, 0, tzinfo=_UTC)
        sql = str(
            svc._work_events_staging_select(
                7,
                42,
                start_at_utc=start_at_utc,
                end_at_utc=end_at_utc,
                project_timezone="Asia/Shanghai",
            ).compile(
                dialect=postgresql.dialect(),
                compile_kwargs={"literal_binds": True},
            )
        )
        plans = _explain_plan(db, sql)
        blob, scans, sorts = _plan_meta(plans)
        assert "completed_at" in blob
        # literal_binds 下时间窗在编译期已按 UTC 折叠为字面量（含东八区转换），
        # 谓词保持半开区间且下推到 Index Cond，可走 ix_geo_monitor_run_status_completed
        assert ">=" in blob and "<" in blob
        assert "2026-07-17" in blob and "2026-08-16" in blob
        assert "timestamp with time zone" in blob
        assert scans, f"计划中未发现扫描节点: {blob}"
        print(f"[EXPLAIN] work-30d scans={scans} sorts={sorts}")


@pytest.mark.integration
def test_pg_explain_single_run_sql_scope_predicates_and_nodes():
    """单 Run SQL：run_id 范围谓词（literal_binds）与完整性门禁谓词在计划中。"""
    url = _pg_engine_url()
    if not url:
        pytest.skip("未配置 MIGRATION_TEST_DATABASE_URL，跳过 PostgreSQL 查询计划契约")
    factory, engine = _pg_factory(url)
    from app.geo_monitoring.services import work_citation_projection as svc

    with factory() as db:
        sql = str(
            svc._run_events_staging_select(
                SimpleNamespace(id=5, project_id=7),
                SimpleNamespace(timezone="Asia/Shanghai"),
            ).compile(
                dialect=postgresql.dialect(),
                compile_kwargs={"literal_binds": True},
            )
        )
        plans = _explain_plan(db, sql)
        blob, scans, sorts = _plan_meta(plans)
        assert "run_id = 5" in blob  # 单 Run 范围谓词（literal_binds 编译）
        assert "fact_schema_version" in blob
        assert "fact_integrity_status" in blob
        assert scans, f"计划中未发现扫描节点: {blob}"
        print(f"[EXPLAIN] single-run scans={scans} sorts={sorts}")


@pytest.mark.integration
def test_pg_explain_dispatcher_candidates_predicates_and_nodes():
    """Dispatcher 候选：Run/Work 候选 SQL 的租约与时间谓词在计划中（无 barrier 时可全槽）。"""
    url = _pg_engine_url()
    if not url:
        pytest.skip("未配置 MIGRATION_TEST_DATABASE_URL，跳过 PostgreSQL 查询计划契约")
    factory, engine = _pg_factory(url)
    from app.geo_monitoring.services.work_citation_projection_dispatch import (
        _candidate_conditions,
        _project_has_active_barrier,
    )

    with factory() as db:
        dialect = db.get_bind().dialect
        now = now_utc()
        barrier_enabled = True
        max_attempts = 4

        run_stmt = (
            select(WorkCitationProjectionState)
            .where(_candidate_conditions(WorkCitationProjectionState, now, max_attempts))
            .order_by(
                WorkCitationProjectionState.lease_until.asc().nullsfirst(),
                WorkCitationProjectionState.id,
            )
            .limit(100)
        )
        if barrier_enabled:
            target = WorkCitationProjectProjectionState
            other_barrier = (
                select(target.project_id)
                .where(
                    target.project_id == WorkCitationProjectionState.project_id,
                    target.run_barrier_active.is_(True),
                    target.run_barrier_lease_until.is_not(None),
                    target.run_barrier_lease_until > now,
                    target.run_barrier_run_state_id != WorkCitationProjectionState.run_id,
                )
                .correlate(WorkCitationProjectionState)
            )
            run_stmt = run_stmt.where(~exists(other_barrier))
        run_sql = str(run_stmt.compile(dialect=dialect, compile_kwargs={"literal_binds": True}))
        plans = _explain_plan(db, run_sql)
        blob, scans, sorts = _plan_meta(plans)
        assert "lease_until" in blob  # 交付/执行租约时间谓词
        assert "run_barrier_active" in blob
        assert scans, f"计划中未发现扫描节点: {blob}"
        print(f"[EXPLAIN] dispatcher-run scans={scans} sorts={sorts}")

        work_stmt = (
            select(WorkCitationWorkProjectionState)
            .where(
                _candidate_conditions(WorkCitationWorkProjectionState, now, max_attempts),
                WorkCitationWorkProjectionState.dispatch_not_before.is_not(None),
                WorkCitationWorkProjectionState.dispatch_not_before <= now,
            )
            .order_by(
                WorkCitationWorkProjectionState.priority.asc(),
                WorkCitationWorkProjectionState.requested_at.asc(),
                WorkCitationWorkProjectionState.id,
            )
            .limit(100)
        )
        if barrier_enabled:
            work_stmt = work_stmt.where(~exists(_project_has_active_barrier(db, now)))
        work_sql = str(
            work_stmt.compile(dialect=dialect, compile_kwargs={"literal_binds": True})
        )
        plans = _explain_plan(db, work_sql)
        blob, scans, sorts = _plan_meta(plans)
        assert "lease_until" in blob
        assert "dispatch_not_before" in blob
        assert scans, f"计划中未发现扫描节点: {blob}"
        print(f"[EXPLAIN] dispatcher-work scans={scans} sorts={sorts}")


@pytest.mark.integration
def test_pg_explain_first_url_candidates_predicates_and_nodes():
    """首次 URL 复查候选（link-check 独立队列，镜像 scheduler/jobs.py 查询）。"""
    url = _pg_engine_url()
    if not url:
        pytest.skip("未配置 MIGRATION_TEST_DATABASE_URL，跳过 PostgreSQL 查询计划契约")
    factory, engine = _pg_factory(url)

    with factory() as db:
        now = now_store()
        stmt = (
            select(TrackedWork.id)
            .where(
                TrackedWork.is_deleted.is_(False),
                TrackedWork.last_checked_at.is_(None),
                or_(
                    and_(
                        TrackedWork.link_check_dispatch_token.is_(None),
                        TrackedWork.next_check_at.is_(None),
                    ),
                    TrackedWork.next_check_at <= now,
                ),
            )
            .order_by(TrackedWork.next_check_at.asc().nullsfirst(), TrackedWork.id)
            .limit(100)
        )
        sql = str(
            stmt.compile(
                dialect=postgresql.dialect(),
                compile_kwargs={"literal_binds": True},
            )
        )
        plans = _explain_plan(db, sql)
        blob, scans, sorts = _plan_meta(plans)
        assert "last_checked_at" in blob
        assert "next_check_at" in blob
        assert "link_check_dispatch_token" in blob
        assert scans, f"计划中未发现扫描节点: {blob}"
        print(f"[EXPLAIN] first-url scans={scans} sorts={sorts}")
