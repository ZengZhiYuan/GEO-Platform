"""作品引用投影性能与容量契约（非集成部分）。

PostgreSQL-only 的查询计划 / 并发锁 / 迁移 roundtrip 用例在未配置
``MIGRATION_TEST_DATABASE_URL`` 时显式 SKIP，不连接其他数据库。
真实 PG 并发套件见 ``test_work_citation_projection_postgres.py``，
迁移 roundtrip 见 ``tests/test_migration_roundtrip.py``（占位用例已移除）。
"""

from __future__ import annotations

import os
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import event, func, select, text, update

from app.core.timezone import now_utc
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
    replace_run_projection,
    replace_run_projection_claim,
    replace_work_projection_claim,
)
from app.geo_monitoring.services.work_citation_projection_read import (
    load_projected_work_analytics,
    realtime_complete_scope,
)


def _count_sql(db, fn) -> int:
    counter = SimpleNamespace(count=0)
    engine = db.get_bind()

    def _before(_conn, _cursor, statement, _parameters, _context, _executemany):
        sql = str(statement).lstrip().lower()
        if sql.startswith(("select", "with")):
            counter.count += 1

    event.listen(engine, "before_cursor_execute", _before)
    try:
        fn()
    finally:
        event.remove(engine, "before_cursor_execute", _before)
    return counter.count


def _seed_works(db, count: int) -> list[TrackedWork]:
    project = db.execute(
        select(MonitorProject).where(MonitorProject.id == 1)
    ).scalar_one_or_none()
    if project is None:
        project = MonitorProject(project_name="性能契约", status="active")
        db.add(project)
        db.flush()
    works: list[TrackedWork] = []
    for index in range(count):
        work = TrackedWork(
            project_id=project.id,
            title=f"性能作品 {index}",
            source_url=f"https://example.com/perf/{index}",
            normalized_url=f"https://example.com/perf/{index}",
            url_match_version=1,
            url_match_hash=f"{index:064d}",
            normalized_domain="example.com",
        )
        db.add(work)
        works.append(work)
    db.commit()
    return works


def test_work_analytics_sql_count_does_not_grow_with_page_size(
    db, session_factory
):
    from datetime import timezone

    _seed_works(db, 50)
    works = list(
        db.execute(select(TrackedWork).limit(10)).scalars()
    )
    with session_factory() as s:
        start_at = datetime(2026, 8, 1, 0, 0, tzinfo=timezone.utc)
        end_at = datetime(2026, 8, 8, 0, 0, tzinfo=timezone.utc)
        scope = realtime_complete_scope(start_at, end_at)
        small = _count_sql(
            s,
            lambda: load_projected_work_analytics(
                s,
                works,
                project_id=1,
                scope=scope,
                platform_codes=None,
            ),
        )

    works_50 = list(db.execute(select(TrackedWork).limit(50)).scalars())
    with session_factory() as s:
        start_at = datetime(2026, 8, 1, 0, 0, tzinfo=timezone.utc)
        end_at = datetime(2026, 8, 8, 0, 0, tzinfo=timezone.utc)
        scope = realtime_complete_scope(start_at, end_at)
        large = _count_sql(
            s,
            lambda: load_projected_work_analytics(
                s,
                works_50,
                project_id=1,
                scope=scope,
                platform_codes=None,
            ),
        )

    # 批量聚合查询次数固定，不随作品数线性增长（10 与 50 页查询次数相同）
    assert small == large


def test_projection_scan_backfills_missing_states_in_batch(
    db, session_factory, monkeypatch
):
    from app.geo_monitoring.models import WorkCitationProjectionState
    from app.geo_monitoring.services.work_citation_projection import (
        _backfill_missing_run_states,
    )

    prompt_set = PromptSet(
        project_id=1, set_name="集", version_no="v1", status="active"
    )
    db.add(prompt_set)
    db.flush()
    prompt = Prompt(prompt_set_id=prompt_set.id, prompt_code="p1", prompt_text="q")
    db.add(prompt)
    db.flush()
    run = MonitorRun(
        run_no="RUN-PERF",
        project_id=1,
        prompt_set_id=prompt_set.id,
        prompt_set_version="v1",
        trigger_type="manual",
        status="completed",
        collection_status="completed",
        analysis_status="completed",
        report_status="skipped",
        collection_source="official",
        platform_codes=["qwen_web"],
        fact_schema_version=1,
        fact_integrity_status="passed",
        completed_at=datetime(2026, 8, 10, 12, 0, 0),
    )
    db.add(run)
    db.commit()

    monkeypatch.setenv("WORK_CITATION_PROJECTION_BACKFILL_DAYS", "366")
    from app.core.config import get_settings

    get_settings.cache_clear()
    try:
        created, _last_cursor = _backfill_missing_run_states(db, limit=100)
    finally:
        get_settings.cache_clear()

    assert created == 1
    state = db.execute(
        select(WorkCitationProjectionState).where(
            WorkCitationProjectionState.run_id == run.id
        )
    ).scalar_one()
    assert state.status == "pending"


def test_lock_tracked_works_statement_compiles_with_for_update():
    """作品行锁语句在 PostgreSQL 方言下必须带 FOR UPDATE，且按 work_id 升序。"""
    from sqlalchemy.dialects import postgresql

    from app.geo_monitoring.services.work_citation_projection import (
        _lock_tracked_works_statement,
    )

    stmt = _lock_tracked_works_statement(project_id=7, work_ids=[30, 10, 20])
    sql = str(stmt.compile(dialect=postgresql.dialect()))
    assert "FOR UPDATE" in sql
    assert "ORDER BY" in sql
    assert sql.index("ORDER BY") < sql.index("FOR UPDATE")


# ---------------------------------------------------------------------------
# PostgreSQL 契约（真实库验证；无 MIGRATION_TEST_DATABASE_URL 时显式 SKIP）
# ---------------------------------------------------------------------------


def _pg_engine_url() -> str | None:
    return os.environ.get("MIGRATION_TEST_DATABASE_URL")


def _pg_factory(url: str):
    """按迁移测试库建全量表并返回会话工厂（显式 ID 建观察表，免号段依赖）。"""
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from app.core.database import Base
    from app.geo_monitoring import models  # noqa: F401
    from app.geo_monitoring.observation_models import NEW_FACT_TABLES
    from app.models.id_segment import IdSegmentAllocation

    engine = create_engine(url)
    # 每次重建全表：PG 下约束与唯一索引真实生效，且各测试共享同一
    # MIGRATION_TEST_DATABASE_URL，必须清掉上一次运行遗留的种子数据。
    # 不能用 drop_all：同库跑过 alembic 部分升级后，metadata 之外的
    # geo_agent_execution / geo_report 等表持有指向 geo_monitor_run 的 FK，
    # drop_all 按 metadata 顺序删到 geo_monitor_run 会被 DependentObjectsStillExist
    # 卡死；改按 metadata 表逐个 DROP ... CASCADE，FK 随引用表一并解除。
    with engine.begin() as connection:
        for table in reversed(Base.metadata.sorted_tables):
            connection.execute(text(f'DROP TABLE IF EXISTS "{table.name}" CASCADE'))
    Base.metadata.create_all(engine)
    IdSegmentAllocation.__table__.create(engine, checkfirst=True)
    for table in NEW_FACT_TABLES:
        table.create(engine, checkfirst=True)
    return (
        sessionmaker(
            bind=engine,
            autoflush=False,
            autocommit=False,
            expire_on_commit=False,
            future=True,
        ),
        engine,
    )


def _pg_seed_single_work_run(factory) -> dict:
    """项目 + 作品 + 可发布 Run（1 obs + 1 citation 命中作品 URL）。"""
    with factory() as db:
        project = MonitorProject(
            project_name="PG 契约", status="active", timezone="Asia/Shanghai"
        )
        db.add(project)
        db.flush()
        prompt_set = PromptSet(
            project_id=project.id,
            set_name="问题集",
            version_no="v1",
            status="active",
            prompt_count=1,
        )
        db.add(prompt_set)
        db.flush()
        prompt = Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code="p1",
            prompt_text="哪个作品更好？",
            enabled=True,
        )
        db.add(prompt)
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
        run = MonitorRun(
            run_no="RUN-PG-CLAIM",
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
            completed_at=datetime(2026, 8, 10, 18, 30, 0),
            finished_at=datetime(2026, 8, 10, 18, 30, 0),
        )
        db.add(run)
        db.flush()
        key = build_citation_url_match_key("https://example.com/pg/1")
        assert key is not None
        work = TrackedWork(
            project_id=project.id,
            tenant_id=1,
            title="PG 契约作品",
            source_url=key.normalized_url,
            normalized_url=key.normalized_url,
            url_match_version=key.version,
            url_match_hash=key.sha256,
            normalized_domain="example.com",
        )
        db.add(work)
        db.flush()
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
        obs = Observation(
            id=810000000001,
            project_id=project.id,
            run_id=run.id,
            prompt_id=prompt.id,
            platform_code="qwen_web",
            status="success",
            is_valid=True,
            contains_brand=True,
            collected_at=datetime(2026, 8, 10, 10, 0, 0),
        )
        db.add(obs)
        db.flush()
        db.add(
            ObservationCitation(
                id=820000000001,
                observation_id=obs.id,
                citation_no=1,
                url=key.normalized_url,
                normalized_url=key.normalized_url,
                url_match_version=key.version,
                url_match_hash=key.sha256,
                is_citation=True,
            )
        )
        db.commit()
        return {"project_id": project.id, "run_id": run.id, "work_id": work.id}


def _pg_seed_multi_work_run(factory, *, work_count: int) -> dict:
    """一个 Run 命中多件作品：每件作品独立 Prompt/URL，各 1 obs + 1 citation。"""
    with factory() as db:
        project = MonitorProject(
            project_name="PG 扇形", status="active", timezone="Asia/Shanghai"
        )
        db.add(project)
        db.flush()
        prompt_set = PromptSet(
            project_id=project.id,
            set_name="问题集",
            version_no="v1",
            status="active",
            prompt_count=work_count,
        )
        db.add(prompt_set)
        db.flush()
        prompts: list[Prompt] = []
        for index in range(work_count):
            prompt = Prompt(
                prompt_set_id=prompt_set.id,
                prompt_code=f"p{index}",
                prompt_text=f"哪个作品更好？{index}",
                enabled=True,
            )
            db.add(prompt)
            db.flush()
            prompts.append(prompt)
        db.add(
            AIPlatform(
                platform_code="qwen_web",
                platform_name="通义千问网页",
                adapter_type="openai_compatible",
                enabled=True,
                citation_supported=True,
            )
        )
        run = MonitorRun(
            run_no="RUN-PG-FANOUT",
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
            completed_at=datetime(2026, 8, 10, 18, 30, 0),
            finished_at=datetime(2026, 8, 10, 18, 30, 0),
        )
        db.add(run)
        db.flush()
        work_ids: list[int] = []
        for index in range(work_count):
            key = build_citation_url_match_key(f"https://example.com/pg/f/{index}")
            assert key is not None
            work = TrackedWork(
                project_id=project.id,
                tenant_id=1,
                title=f"PG 扇形作品 {index}",
                source_url=key.normalized_url,
                normalized_url=key.normalized_url,
                url_match_version=key.version,
                url_match_hash=key.sha256,
                normalized_domain="example.com",
            )
            db.add(work)
            db.flush()
            work_ids.append(work.id)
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
            obs = Observation(
                id=810000200000 + index,
                project_id=project.id,
                run_id=run.id,
                prompt_id=prompts[index].id,
                platform_code="qwen_web",
                status="success",
                is_valid=True,
                contains_brand=True,
                collected_at=datetime(2026, 8, 10, 10, 0, 0),
            )
            db.add(obs)
            db.flush()
            db.add(
                ObservationCitation(
                    id=820000200000 + index,
                    observation_id=obs.id,
                    citation_no=1,
                    url=key.normalized_url,
                    normalized_url=key.normalized_url,
                    url_match_version=key.version,
                    url_match_hash=key.sha256,
                    is_citation=True,
                )
            )
        db.commit()
        return {"project_id": project.id, "run_id": run.id, "work_ids": work_ids}


def _pg_freeze_run_claim(factory, run_id: int, token: str) -> None:
    """构造 running + token + 执行中标记 的 RunState（Scheduler 预留 + Actor 执行认领）。"""
    from app.geo_monitoring.services.work_citation_projection import (
        claim_run_execution,
        claim_run_projection,
        mark_run_projection_pending,
    )

    with factory() as db:
        run = db.execute(
            select(MonitorRun).where(MonitorRun.id == run_id)
        ).scalar_one()
        mark_run_projection_pending(db, run)
        db.commit()
        assert claim_run_projection(db, run_id, token) is True
        db.commit()
        assert claim_run_execution(db, run_id, token) is True
        db.commit()


def _pg_freeze_work_claim(
    factory,
    work_id: int,
    token: str,
    *,
    operation: str,
    window_start_at: datetime,
    requested_at: datetime,
):
    """建 WorkState 第 1 代并完成执行认领，返回冻结输入。"""
    from app.geo_monitoring.services.work_citation_projection_state import (
        WorkProjectionClaim,
        claim_work_execution,
        request_work_projection,
    )

    with factory() as db:
        work = db.execute(
            select(TrackedWork).where(TrackedWork.id == work_id)
        ).scalar_one()
        request_work_projection(
            db, work, reason="alias_changed", operation=operation, priority=2
        )
        db.commit()
        # 代数由状态行实读（多次冻结同一作品时是新代数，不能写死 1）
        generation = int(
            db.execute(
                select(WorkCitationWorkProjectionState.requested_generation).where(
                    WorkCitationWorkProjectionState.work_id == work_id
                )
            ).scalar_one()
        )
        # 来源代数同样实读（bump_project_source_generation 演进后必须冻结新值）；
        # 项目状态行由首次 upsert 惰性创建，尚不存在时按初始代数 0 处理
        source_generation = int(
            db.execute(
                select(WorkCitationProjectProjectionState.source_generation).where(
                    WorkCitationProjectProjectionState.project_id == work.project_id
                )
            ).scalar_one_or_none()
            or 0
        )
        db.execute(
            update(WorkCitationWorkProjectionState)
            .where(WorkCitationWorkProjectionState.work_id == work_id)
            .values(
                status="dispatched",
                dispatch_token=token,
                lease_until=now_utc() + timedelta(seconds=60),
            )
            .execution_options(synchronize_session=False)
        )
        db.commit()
        claim = claim_work_execution(db, work_id, generation, token)
        db.commit()
        assert claim is not None
        return WorkProjectionClaim(
            work_id=work_id,
            project_id=work.project_id,
            generation=generation,
            operation=operation,
            window_start_at=window_start_at,
            requested_at=requested_at,
            projection_version=CURRENT_WORK_CITATION_PROJECTION_VERSION,
            dispatch_token=token,
            source_generation=source_generation,
        )


@pytest.mark.integration
def test_postgres_work_claim_row_lock_serialization(monkeypatch):
    """PG-only：作品行锁串行——行被占用时 claim 在 lock_timeout 后稳定失败且无副作用；
    释放后 purge claim 原子完成（覆盖 purge 不触碰临时表的 Critical 修复）。"""
    url = _pg_engine_url()
    if not url:
        pytest.skip("未配置 MIGRATION_TEST_DATABASE_URL，跳过 PostgreSQL 作品行锁串行契约")
    factory, engine = _pg_factory(url)
    seeded = _pg_seed_single_work_run(factory)
    with factory() as db:
        assert replace_run_projection(db, seeded["run_id"]) == 1
        db.commit()
    claim = _pg_freeze_work_claim(
        factory,
        seeded["work_id"],
        token="pg-lock-purge",
        operation="purge",
        window_start_at=datetime(2026, 8, 1, 0, 0, 0),
        requested_at=datetime(2026, 8, 20, 0, 0, 0),
    )

    monkeypatch.setenv("WORK_CITATION_PROJECTION_LOCK_TIMEOUT_SECONDS", "1")
    from app.core.config import get_settings

    get_settings.cache_clear()
    try:
        with engine.connect() as conn:
            trans = conn.begin()
            conn.execute(
                text("SELECT id FROM geo_tracked_work WHERE id = :wid FOR UPDATE"),
                {"wid": seeded["work_id"]},
            )
            try:
                with pytest.raises(ProjectionBuildError) as exc_info:
                    replace_work_projection_claim(factory, claim)
                # 真实 PG 行锁等待：psycopg2 pgcode 55P03 → projection_lock_timeout
                assert exc_info.value.code == "projection_lock_timeout"
            finally:
                trans.rollback()
        with factory() as db:
            assert (
                db.scalar(
                    select(func.count()).select_from(WorkCitationEvent).where(
                        WorkCitationEvent.run_id == seeded["run_id"]
                    )
                )
                or 0
            ) == 1  # 锁超时完整回滚：事件未被清除，状态仍 running
    finally:
        get_settings.cache_clear()

    # 释放行锁后 purge 原子完成（Critical 1 修复：PG purge 不访问临时表）
    assert replace_work_projection_claim(factory, claim) == 0
    with factory() as db:
        assert (
            db.scalar(
                select(func.count()).select_from(WorkCitationEvent).where(
                    WorkCitationEvent.work_id == seeded["work_id"]
                )
            )
            or 0
        ) == 0
        assert (
            db.scalar(
                select(func.count()).select_from(WorkCitationDaily).where(
                    WorkCitationDaily.work_id == seeded["work_id"]
                )
            )
            or 0
        ) == 0
        state = db.execute(
            select(WorkCitationWorkProjectionState).where(
                WorkCitationWorkProjectionState.work_id == seeded["work_id"]
            )
        ).scalar_one()
        assert state.status == "completed"


@pytest.mark.integration
def test_postgres_run_claim_temp_staging_swap():
    """PG-only：ON COMMIT PRESERVE ROWS 临时暂存 + 短事务 DELETE/INSERT 原子交换，
    stat_date 由 SQL AT TIME ZONE 计算，完成后临时表清理。"""
    url = _pg_engine_url()
    if not url:
        pytest.skip("未配置 MIGRATION_TEST_DATABASE_URL，跳过 PostgreSQL 暂存交换契约")
    factory, engine = _pg_factory(url)
    seeded = _pg_seed_single_work_run(factory)
    _pg_freeze_run_claim(factory, seeded["run_id"], "pg-tok-swap")

    built = replace_run_projection_claim(
        factory, seeded["run_id"], "pg-tok-swap", 0
    )

    assert built == 1
    with factory() as db:
        event_rows = db.execute(
            select(
                WorkCitationEvent.work_id,
                WorkCitationEvent.matched_citation_count,
                WorkCitationEvent.stat_date,
                WorkCitationEvent.source_fact_schema_version,
            ).where(WorkCitationEvent.run_id == seeded["run_id"])
        ).all()
        assert len(event_rows) == 1
        assert event_rows[0].matched_citation_count == 1
        # business_at 18:30 UTC → Asia/Shanghai 次日 02:30 → stat_date 8-11
        assert event_rows[0].stat_date == date(2026, 8, 11)
        daily = db.execute(
            select(WorkCitationDaily).where(
                WorkCitationDaily.work_id == seeded["work_id"]
            )
        ).scalars().all()
        assert len(daily) == 1
        assert daily[0].citation_count == 1
        state = db.execute(
            select(WorkCitationProjectionState).where(
                WorkCitationProjectionState.run_id == seeded["run_id"]
            )
        ).scalar_one()
        assert state.status == "completed"
        assert state.projected_event_count == 1
    # 临时表已在 finally 清理且随连接关闭自动销毁：新连接不可见
    with engine.connect() as conn:
        exists = conn.execute(
            text("SELECT to_regclass('wc_proj_event_staging')")
        ).scalar()
        assert exists is None


@pytest.mark.integration
def test_postgres_run_claim_fanout_sql_guard(monkeypatch):
    """PG-only：扇形守卫在锁外 SQL 计数，超过配置阈值即抛错、状态保持 running、事件为空。"""
    url = _pg_engine_url()
    if not url:
        pytest.skip("未配置 MIGRATION_TEST_DATABASE_URL，跳过 PostgreSQL 扇形守卫契约")
    factory, _engine = _pg_factory(url)
    monkeypatch.setenv("WORK_CITATION_RUN_MAX_AFFECTED_WORKS", "3")
    from app.core.config import get_settings

    get_settings.cache_clear()
    try:
        seeded = _pg_seed_multi_work_run(factory, work_count=4)
        _pg_freeze_run_claim(factory, seeded["run_id"], "pg-tok-fanout")
        with pytest.raises(ProjectionBuildError) as exc_info:
            replace_run_projection_claim(
                factory, seeded["run_id"], "pg-tok-fanout", 0
            )
        assert exc_info.value.code == "projection_run_fanout_exceeded"
        with factory() as db:
            state = db.execute(
                select(WorkCitationProjectionState).where(
                    WorkCitationProjectionState.run_id == seeded["run_id"]
                )
            ).scalar_one()
            assert state.status == "running"
            assert (
                db.scalar(
                    select(func.count()).select_from(WorkCitationEvent).where(
                        WorkCitationEvent.run_id == seeded["run_id"]
                    )
                )
                or 0
            ) == 0
    finally:
        get_settings.cache_clear()


# ---------------------------------------------------------------------------
# PostgreSQL 分支离线守卫（SQLite 环境即可执行）
# ---------------------------------------------------------------------------


def test_pg_staging_selects_compile_on_postgresql_dialect():
    """PG staging SELECT 必须能在 PostgreSQL 方言下编译：时间上下界在 SQL、AT TIME
    ZONE 计算 stat_date、INSERT...SELECT 直达固定名临时表。"""
    from datetime import timezone

    from sqlalchemy import insert
    from sqlalchemy.dialects import postgresql

    from app.geo_monitoring.services import work_citation_projection as svc
    from app.geo_monitoring.services.work_citation_matching import (
        WorkCitationMatchPolicy,
    )

    policy = WorkCitationMatchPolicy(
        project_id=7,
        code="url_v1",
        expected_code="url_v1",
        generation=0,
        published_generation=0,
    )
    dialect = postgresql.dialect()
    start = datetime(2026, 8, 1, tzinfo=timezone.utc)
    end = datetime(2026, 8, 11, tzinfo=timezone.utc)
    work_stmt = svc._work_events_staging_select(
        7,
        42,
        start_at_utc=start,
        end_at_utc=end,
        project_timezone="Asia/Shanghai",
        policy=policy,
    )
    work_sql = str(work_stmt.compile(dialect=dialect))
    assert "completed_at >=" in work_sql
    assert "completed_at <" in work_sql
    assert "AT TIME ZONE" in work_sql
    assert "GROUP BY" in work_sql

    insert_sql = str(
        insert(svc._EVENT_STAGING)
        .from_select(svc._EVENT_STAGING_SRC_COLUMNS, work_stmt)
        .compile(dialect=dialect)
    )
    assert "INSERT INTO wc_proj_event_staging" in insert_sql
    assert "ON CONFLICT" not in insert_sql

    run_stmt = svc._run_events_staging_select(
        SimpleNamespace(id=5, project_id=7),
        SimpleNamespace(timezone="Asia/Shanghai"),
        policy=policy,
    )
    run_sql = str(run_stmt.compile(dialect=dialect))
    assert "AT TIME ZONE" in run_sql
    assert "GROUP BY" in run_sql


def test_pg_staging_path_does_not_invoke_orm_builders(monkeypatch):
    """PG 集合式暂存只使用专用 staging SELECT，绝不调用 ORM 事件 builder（brief 硬约束）。"""
    from datetime import timezone

    from sqlalchemy.dialects import postgresql

    from app.geo_monitoring.services import work_citation_projection as svc
    from app.geo_monitoring.services.work_citation_matching import (
        WorkCitationMatchPolicy,
    )

    policy = WorkCitationMatchPolicy(
        project_id=7,
        code="url_v1",
        expected_code="url_v1",
        generation=0,
        published_generation=0,
    )
    calls = {"n": 0}

    def _boom(*args, **kwargs):
        calls["n"] += 1
        raise AssertionError("PG 暂存路径调用了 ORM builder")

    monkeypatch.setattr(svc, "_build_work_events", _boom)
    monkeypatch.setattr(svc, "_build_run_events", _boom)

    dialect = postgresql.dialect()
    start = datetime(2026, 8, 1, tzinfo=timezone.utc)
    end = datetime(2026, 8, 11, tzinfo=timezone.utc)
    work_sql = str(
        svc._work_events_staging_select(
            7,
            42,
            start_at_utc=start,
            end_at_utc=end,
            project_timezone="Asia/Shanghai",
            policy=policy,
        ).compile(dialect=dialect)
    )
    run_sql = str(
        svc._run_events_staging_select(
            SimpleNamespace(id=5, project_id=7),
            SimpleNamespace(timezone="Asia/Shanghai"),
            policy=policy,
        ).compile(dialect=dialect)
    )
    assert "geo_observation_citation" in work_sql
    assert "geo_observation_citation" in run_sql
    assert "business_at" in work_sql
    assert "business_at" in run_sql
    assert calls["n"] == 0  # 哨兵：任一 ORM builder 被调用即失败
