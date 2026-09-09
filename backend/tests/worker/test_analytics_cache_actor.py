"""Task 8: analytics cache warm actor — revision race, endpoints, fault isolation."""

from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import dramatiq
import pytest
from dramatiq.brokers.stub import StubBroker

from app.geo_monitoring.models import Brand, MonitorProject, MonitorRun, PromptSet
from app.geo_monitoring.services.analytics_cache import (
    AnalyticsCache,
    build_analytics_cache_key,
    build_analytics_warm_lock_key,
    standard_window_bounds,
)
from app.geo_monitoring.services.observation_scope import (
    ObservationScopeRequest,
    resolve_observation_scope,
)
from tests.geo_monitoring.test_analytics_cache import FakeAnalyticsRedis, _enabled_cache_settings


@pytest.fixture
def stub_broker():
    broker = StubBroker()
    broker.emit_after("process_boot")
    dramatiq.set_broker(broker)
    return broker


def _seed_project(
    db,
    *,
    name: str = "warm-project",
    timezone: str = "Asia/Shanghai",
) -> tuple[MonitorProject, PromptSet]:
    from app.geo_monitoring.models import Prompt
    from app.geo_monitoring.services.project_configuration import (
        PromptDefinitionQuestion,
        TargetBrandDefinition,
        compute_definition_fingerprint,
    )

    project = MonitorProject(
        project_name=name,
        status="active",
        timezone=timezone,
        tenant_id=9,
    )
    db.add(project)
    db.flush()
    questions = (
        PromptDefinitionQuestion(
            prompt_code="P1",
            prompt_text="监测问题",
            prompt_type="generic",
            core_keyword_key=None,
            core_keyword_id=None,
            sort_order=10,
        ),
    )
    prompt_set = PromptSet(
        project_id=project.id,
        set_name="集",
        version_no="v1",
        status="active",
        definition_fingerprint=compute_definition_fingerprint(
            platform_codes=[],
            target=TargetBrandDefinition(
                brand_name="目标品牌",
                official_domain=None,
                description=None,
                enabled_brand_words=(),
            ),
            core_keywords=(),
            questions=questions,
        ),
    )
    db.add(prompt_set)
    db.flush()
    db.add(
        Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code="P1",
            prompt_text="监测问题",
            prompt_type="generic",
            sort_order=10,
        )
    )
    db.add(
        Brand(
            project_id=project.id,
            brand_name="目标品牌",
            brand_type="target",
            status="active",
        )
    )
    db.flush()
    return project, prompt_set


def _add_run(
    db,
    *,
    project: MonitorProject,
    prompt_set: PromptSet,
    completed_at: datetime,
    run_no: str = "R1",
    collection_source: str = "official",
) -> MonitorRun:
    from app.geo_monitoring.observation_models import (
        CURRENT_FACT_SCHEMA_VERSION,
        CURRENT_METRIC_VERSION,
        CURRENT_NORMALIZATION_VERSION,
    )

    run = MonitorRun(
        run_no=run_no,
        project_id=project.id,
        prompt_set_id=prompt_set.id,
        prompt_set_version="v1",
        collection_source=collection_source,
        platform_codes=["qwen"],
        status="completed",
        collection_status="completed",
        analysis_status="completed",
        completed_at=completed_at,
        finished_at=completed_at,
        total_tasks=1,
        expected_query_count=1,
        succeeded_tasks=1,
        valid_answer_count=1,
        # Task 5：Observation 唯一事实源，Run 需携带事实版本字段方可进入 eligible cohort
        fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
        normalization_version=CURRENT_NORMALIZATION_VERSION,
        metric_version=CURRENT_METRIC_VERSION,
        fact_integrity_status="passed",
    )
    db.add(run)
    db.flush()
    return run


def _stub_payload_builder(monkeypatch, warm_actor, *, fail_endpoints: set[str] | None = None):
    fail_endpoints = fail_endpoints or set()

    def _build(db, *, project_id, scope, endpoint, params, start_at, end_at):
        if endpoint in fail_endpoints:
            raise RuntimeError(f"builder failed: {endpoint}")
        return {"endpoint": endpoint, "project_id": project_id, "ok": True}

    monkeypatch.setattr(warm_actor, "_build_endpoint_payload", _build)


def test_warm_standard_windows_writes_canonical_endpoint_keys(
    session_factory, stub_broker, tmp_path, monkeypatch
):
    from app.worker.actors import analytics_cache as warm_actor

    warm_actor.configure_session_factory(session_factory)
    fake = FakeAnalyticsRedis()
    settings = _enabled_cache_settings(REPORT_STORAGE_DIR=str(tmp_path))
    _stub_payload_builder(monkeypatch, warm_actor)

    now = datetime(2026, 7, 25, 15, 0, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
    with session_factory() as db:
        project, prompt_set = _seed_project(db)
        run = _add_run(
            db,
            project=project,
            prompt_set=prompt_set,
            completed_at=datetime(2026, 7, 24, 12, 0, 0),
            run_no="R-warm",
        )
        db.commit()
        project_id = project.id
        trigger_run_id = run.id

    with session_factory() as db:
        warm_actor.warm_standard_project_windows(
            db,
            project_id=project_id,
            trigger_run_id=trigger_run_id,
            window_days=(7, 30),
            now=now,
            settings=settings,
            cache=AnalyticsCache(client=fake, settings=settings),
        )

    endpoints = {
        "dashboard_overview",
        "competitor_analysis",
        "competitor_global_rank",
        "conversation_questions",
        "source_analysis",
    }
    # geo:analytics:v1:tenant:project:window:data_fp:scope_meta_fp:endpoint:hash
    payload_calls = [c for c in fake.set_calls if ":lock:" not in c["key"]]
    written_endpoints = {call["key"].split(":")[8] for call in payload_calls}
    assert endpoints <= written_endpoints
    windows = {int(call["key"].split(":")[5]) for call in payload_calls}
    assert windows == {7, 30}


def test_warm_discards_payload_when_revision_changes_during_build(
    session_factory, stub_broker, tmp_path, monkeypatch
):
    from app.worker.actors import analytics_cache as warm_actor

    warm_actor.configure_session_factory(session_factory)
    fake = FakeAnalyticsRedis()
    settings = _enabled_cache_settings(REPORT_STORAGE_DIR=str(tmp_path))
    now = datetime(2026, 7, 25, 15, 0, 0, tzinfo=ZoneInfo("Asia/Shanghai"))

    with session_factory() as db:
        project, prompt_set = _seed_project(db)
        run = _add_run(
            db,
            project=project,
            prompt_set=prompt_set,
            completed_at=datetime(2026, 7, 24, 12, 0, 0),
        )
        db.commit()
        project_id = project.id
        trigger_run_id = run.id

    with session_factory() as db:
        project = db.get(MonitorProject, project_id)
        start, end = standard_window_bounds("Asia/Shanghai", 7, now=now)
        scope = resolve_observation_scope(
            db,
            ObservationScopeRequest(project_id=project_id, start_at=start, end_at=end),
        )
        rev_before_flip = f"{scope.data_fingerprint}:{scope.scope_meta_fingerprint}"

    calls = {"n": 0}

    def flipping_build(db, *, project_id, scope, endpoint, params, start_at, end_at):
        calls["n"] += 1
        if calls["n"] == 1 and endpoint == "dashboard_overview":
            # 新双指纹修订不含 project.updated_at：改动锚点 metric_version
            # （data_fingerprint 的版本输入），使中途修订失效。
            run = db.get(MonitorRun, trigger_run_id)
            assert run is not None
            run.metric_version = (run.metric_version or 0) + 1
            db.flush()
        return {"endpoint": endpoint, "ok": True}

    monkeypatch.setattr(warm_actor, "_build_endpoint_payload", flipping_build)

    with session_factory() as db:
        warm_actor.warm_standard_project_windows(
            db,
            project_id=project_id,
            trigger_run_id=trigger_run_id,
            window_days=(7,),
            now=now,
            settings=settings,
            cache=AnalyticsCache(client=fake, settings=settings),
        )

    dash_keys = [
        c["key"] for c in fake.set_calls if ":dashboard_overview:" in c["key"]
    ]
    assert all(rev_before_flip not in key for key in dash_keys)
    assert any(":competitor_analysis:" in c["key"] for c in fake.set_calls)


def test_reverse_order_same_day_runs_only_new_revision_key_wins(
    session_factory, stub_broker, tmp_path, monkeypatch
):
    """Older warm writes rev1; later same-day run + warm writes rev2; API hits rev2."""
    from app.worker.actors import analytics_cache as warm_actor

    warm_actor.configure_session_factory(session_factory)
    fake = FakeAnalyticsRedis()
    settings = _enabled_cache_settings(REPORT_STORAGE_DIR=str(tmp_path))
    now = datetime(2026, 7, 25, 15, 0, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
    completed = datetime(2026, 7, 25, 10, 0, 0)
    _stub_payload_builder(monkeypatch, warm_actor)

    with session_factory() as db:
        project, prompt_set = _seed_project(db)
        older = _add_run(
            db,
            project=project,
            prompt_set=prompt_set,
            completed_at=completed,
            run_no="R-old",
        )
        db.commit()
        project_id = project.id
        older_id = older.id
        prompt_set_id = prompt_set.id


    with session_factory() as db:
        warm_actor.warm_standard_project_windows(
            db,
            project_id=project_id,
            trigger_run_id=older_id,
            window_days=(7,),
            now=now,
            settings=settings,
            cache=AnalyticsCache(client=fake, settings=settings),
        )
    keys_after_old = {c["key"] for c in fake.set_calls}
    assert keys_after_old

    with session_factory() as db:
        project = db.get(MonitorProject, project_id)
        prompt_set = db.get(PromptSet, prompt_set_id)
        newer = _add_run(
            db,
            project=project,
            prompt_set=prompt_set,
            completed_at=completed + timedelta(hours=1),
            run_no="R-new",
        )
        db.commit()
        newer_id = newer.id

    # Late older warm (reverse order) then newer warm — only current revision is hit.
    with session_factory() as db:
        warm_actor.warm_standard_project_windows(
            db,
            project_id=project_id,
            trigger_run_id=older_id,
            window_days=(7,),
            now=now,
            settings=settings,
            cache=AnalyticsCache(client=fake, settings=settings),
        )
    with session_factory() as db:
        warm_actor.warm_standard_project_windows(
            db,
            project_id=project_id,
            trigger_run_id=newer_id,
            window_days=(7,),
            now=now,
            settings=settings,
            cache=AnalyticsCache(client=fake, settings=settings),
        )

    with session_factory() as db:
        project = db.get(MonitorProject, project_id)
        start, end = standard_window_bounds("Asia/Shanghai", 7, now=now)
        scope = resolve_observation_scope(
            db,
            ObservationScopeRequest(project_id=project_id, start_at=start, end_at=end),
        )
        current_key = build_analytics_cache_key(
            project=project,
            window_days=7,
            revision="",
            endpoint="dashboard_overview",
            params={"shape": "overview_preview_v3"},
            data_fingerprint=scope.data_fingerprint,
            scope_meta_fingerprint=scope.scope_meta_fingerprint,
        )

    assert current_key in {c["key"] for c in fake.set_calls}
    assert current_key not in keys_after_old
    assert fake.get(current_key) is not None


def test_single_endpoint_failure_continues_other_endpoints(
    session_factory, stub_broker, tmp_path, monkeypatch
):
    from app.worker.actors import analytics_cache as warm_actor

    warm_actor.configure_session_factory(session_factory)
    fake = FakeAnalyticsRedis()
    settings = _enabled_cache_settings(REPORT_STORAGE_DIR=str(tmp_path))
    now = datetime(2026, 7, 25, 15, 0, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
    _stub_payload_builder(
        monkeypatch, warm_actor, fail_endpoints={"competitor_analysis"}
    )

    with session_factory() as db:
        project, prompt_set = _seed_project(db)
        run = _add_run(
            db,
            project=project,
            prompt_set=prompt_set,
            completed_at=datetime(2026, 7, 24, 12, 0, 0),
        )
        db.commit()
        project_id = project.id
        trigger_run_id = run.id

    with session_factory() as db:
        warm_actor.warm_standard_project_windows(
            db,
            project_id=project_id,
            trigger_run_id=trigger_run_id,
            window_days=(7,),
            now=now,
            settings=settings,
            cache=AnalyticsCache(client=fake, settings=settings),
        )

    payload_calls = [c for c in fake.set_calls if ":lock:" not in c["key"]]
    written = {c["key"].split(":")[8] for c in payload_calls}
    assert "dashboard_overview" in written
    assert "competitor_analysis" not in written
    assert "source_analysis" in written


def test_redis_unavailable_does_not_raise_during_warm(
    session_factory, stub_broker, tmp_path, monkeypatch
):
    from app.worker.actors import analytics_cache as warm_actor

    warm_actor.configure_session_factory(session_factory)
    fake = FakeAnalyticsRedis(fail=True)
    settings = _enabled_cache_settings(REPORT_STORAGE_DIR=str(tmp_path))
    now = datetime(2026, 7, 25, 15, 0, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
    _stub_payload_builder(monkeypatch, warm_actor)

    with session_factory() as db:
        project, prompt_set = _seed_project(db)
        run = _add_run(
            db,
            project=project,
            prompt_set=prompt_set,
            completed_at=datetime(2026, 7, 24, 12, 0, 0),
        )
        db.commit()
        project_id = project.id
        trigger_run_id = run.id

    with session_factory() as db:
        warm_actor.warm_standard_project_windows(
            db,
            project_id=project_id,
            trigger_run_id=trigger_run_id,
            window_days=(7,),
            now=now,
            settings=settings,
            cache=AnalyticsCache(client=fake, settings=settings),
        )


def test_warm_skips_window_when_lock_not_acquired(
    session_factory, stub_broker, tmp_path, monkeypatch, caplog
):
    """并发预热未拿到锁时跳过该窗口，不写 payload。"""
    import logging

    from app.worker.actors import analytics_cache as warm_actor

    warm_actor.configure_session_factory(session_factory)
    fake = FakeAnalyticsRedis()
    settings = _enabled_cache_settings(REPORT_STORAGE_DIR=str(tmp_path))
    _stub_payload_builder(monkeypatch, warm_actor)
    now = datetime(2026, 7, 25, 15, 0, 0, tzinfo=ZoneInfo("Asia/Shanghai"))

    with session_factory() as db:
        project, prompt_set = _seed_project(db)
        run = _add_run(
            db,
            project=project,
            prompt_set=prompt_set,
            completed_at=datetime(2026, 7, 24, 12, 0, 0),
        )
        db.commit()
        project_id = project.id
        trigger_run_id = run.id
        lock_key = build_analytics_warm_lock_key(project=project, window_days=7)

    # 预占 7 天锁，模拟另一 worker 正在预热。
    assert fake.set(lock_key, "1", ex=300, nx=True) is True

    with caplog.at_level(logging.INFO):
        with session_factory() as db:
            warm_actor.warm_standard_project_windows(
                db,
                project_id=project_id,
                trigger_run_id=trigger_run_id,
                window_days=(7, 30),
                now=now,
                settings=settings,
                cache=AnalyticsCache(client=fake, settings=settings),
            )

    payload_keys = [c["key"] for c in fake.set_calls if ":lock:" not in c["key"]]
    assert not any(":7:" in key for key in payload_keys)
    assert any(":30:" in key for key in payload_keys)
    assert "lock not acquired" in caplog.text


def test_dual_warm_second_holds_no_stampede_writes(
    session_factory, stub_broker, tmp_path, monkeypatch
):
    """同一窗口双重 warm：第二路拿不到锁则跳过，避免 stampede。"""
    from app.worker.actors import analytics_cache as warm_actor

    warm_actor.configure_session_factory(session_factory)
    fake = FakeAnalyticsRedis()
    settings = _enabled_cache_settings(REPORT_STORAGE_DIR=str(tmp_path))
    build_counts = {"n": 0}

    def counting_build(db, *, project_id, scope, endpoint, params, start_at, end_at):
        build_counts["n"] += 1
        return {"endpoint": endpoint, "project_id": project_id, "ok": True}

    monkeypatch.setattr(warm_actor, "_build_endpoint_payload", counting_build)
    now = datetime(2026, 7, 25, 15, 0, 0, tzinfo=ZoneInfo("Asia/Shanghai"))

    with session_factory() as db:
        project, prompt_set = _seed_project(db)
        run = _add_run(
            db,
            project=project,
            prompt_set=prompt_set,
            completed_at=datetime(2026, 7, 24, 12, 0, 0),
        )
        db.commit()
        project_id = project.id
        trigger_run_id = run.id
        lock_key = build_analytics_warm_lock_key(project=project, window_days=7)

    cache = AnalyticsCache(client=fake, settings=settings)
    assert cache.acquire_lock(lock_key, ttl=300) is True

    with session_factory() as db:
        warm_actor.warm_standard_project_windows(
            db,
            project_id=project_id,
            trigger_run_id=trigger_run_id,
            window_days=(7,),
            now=now,
            settings=settings,
            cache=cache,
        )

    assert build_counts["n"] == 0
    payload_keys = [c["key"] for c in fake.set_calls if ":lock:" not in c["key"]]
    assert payload_keys == []


def test_warm_project_analytics_actor_uses_injected_session(
    session_factory, stub_broker, tmp_path, monkeypatch
):
    from app.worker.actors import analytics_cache as warm_actor

    warm_actor.configure_session_factory(session_factory)
    fake = FakeAnalyticsRedis()
    settings = _enabled_cache_settings(REPORT_STORAGE_DIR=str(tmp_path))
    _stub_payload_builder(monkeypatch, warm_actor)
    monkeypatch.setattr(
        "app.worker.actors.analytics_cache.get_settings",
        lambda: settings,
    )
    monkeypatch.setattr(
        "app.worker.actors.analytics_cache.get_analytics_cache",
        lambda *_a, **_k: AnalyticsCache(client=fake, settings=settings),
    )

    with session_factory() as db:
        project, prompt_set = _seed_project(db)
        run = _add_run(
            db,
            project=project,
            prompt_set=prompt_set,
            completed_at=datetime(2026, 7, 24, 12, 0, 0),
        )
        db.commit()
        project_id = project.id
        trigger_run_id = run.id

    fixed_now = datetime(2026, 7, 25, 15, 0, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
    monkeypatch.setattr(
        warm_actor,
        "_warm_now",
        lambda timezone_name: fixed_now,
    )

    warm_actor.warm_project_analytics.fn(project_id, trigger_run_id)

    assert fake.set_calls
    assert any(":7:" in c["key"] for c in fake.set_calls)
    assert any(":30:" in c["key"] for c in fake.set_calls)


def test_warm_non_shanghai_timezone_selects_local_day_and_matches_api_key(
    session_factory, stub_broker, tmp_path, monkeypatch
):
    """America/New_York：预热窗口不得二次偏移，selected runs / cache key 与 API 一致。"""
    from app.core.timezone import to_store
    from app.worker.actors import analytics_cache as warm_actor

    warm_actor.configure_session_factory(session_factory)
    fake = FakeAnalyticsRedis()
    settings = _enabled_cache_settings(REPORT_STORAGE_DIR=str(tmp_path))
    zone = ZoneInfo("America/New_York")
    now = datetime(2026, 7, 25, 15, 0, 0, tzinfo=zone)
    # NY 本地 7/24 12:00 落入 7 天窗口；若误用 store-naive 再当 NY 解释会偏一天。
    completed_local = datetime(2026, 7, 24, 12, 0, 0, tzinfo=zone)
    _stub_payload_builder(monkeypatch, warm_actor)

    with session_factory() as db:
        project, prompt_set = _seed_project(
            db, name="ny-warm", timezone="America/New_York"
        )
        run = _add_run(
            db,
            project=project,
            prompt_set=prompt_set,
            completed_at=to_store(completed_local),
        )
        db.commit()
        project_id = project.id
        trigger_run_id = run.id

    with session_factory() as db:
        warm_actor.warm_standard_project_windows(
            db,
            project_id=project_id,
            trigger_run_id=trigger_run_id,
            window_days=(7,),
            now=now,
            settings=settings,
            cache=AnalyticsCache(client=fake, settings=settings),
        )

    with session_factory() as db:
        project = db.get(MonitorProject, project_id)
        start, end = standard_window_bounds("America/New_York", 7, now=now)
        assert start.tzinfo is not None
        scope = resolve_observation_scope(
            db,
            ObservationScopeRequest(project_id=project_id, start_at=start, end_at=end),
        )
        assert trigger_run_id in scope.eligible.run_ids
        expected_key = build_analytics_cache_key(
            project=project,
            window_days=7,
            revision="",
            endpoint="dashboard_overview",
            params={"shape": "overview_preview_v3"},
            data_fingerprint=scope.data_fingerprint,
            scope_meta_fingerprint=scope.scope_meta_fingerprint,
        )

    assert expected_key in {c["key"] for c in fake.set_calls}
    assert fake.get(expected_key) is not None


# ---------------------------------------------------------------------------
# Fix round 1（评审 I-1）：品牌配置变更必须使 analytics 缓存失效
# 双指纹修订不含品牌配置快照；品牌/别名/竞品配置写路径需显式 invalidate。
# ---------------------------------------------------------------------------

def test_brand_write_paths_invalidate_analytics_cache(
    session_factory, stub_broker, tmp_path, monkeypatch
):
    """Fix round 1：品牌新增/改名/删除必须使 analytics 缓存失效。

    双指纹修订不含品牌配置快照；品牌配置变更后若不失效，canonical 窗口缓存
    在 TTL 内继续服务旧品牌配置（评审 I-1）。
    """
    from app.geo_monitoring.schemas import BrandCreate, BrandUpdate
    from app.geo_monitoring.services import brands as brand_service
    from app.worker.actors import analytics_cache as warm_actor

    invalidated: list[int] = []
    monkeypatch.setattr(
        "app.geo_monitoring.services.brands.invalidate_project_scope_cache",
        lambda project_id: invalidated.append(project_id),
        raising=False,
    )
    warm_actor.configure_session_factory(session_factory)
    fake = FakeAnalyticsRedis()
    settings = _enabled_cache_settings(REPORT_STORAGE_DIR=str(tmp_path))
    _stub_payload_builder(monkeypatch, warm_actor)
    now = datetime(2026, 7, 25, 15, 0, 0, tzinfo=ZoneInfo("Asia/Shanghai"))

    with session_factory() as db:
        project, prompt_set = _seed_project(db)
        brand = db.query(Brand).filter(Brand.project_id == project.id).one()
        run = _add_run(
            db,
            project=project,
            prompt_set=prompt_set,
            completed_at=datetime(2026, 7, 24, 12, 0, 0),
        )
        db.commit()
        project_id = project.id
        trigger_run_id = run.id
        brand_id = brand.id

    # 预热 canonical 窗口，建立缓存 payload（品牌变更后本应被失效）
    with session_factory() as db:
        warm_actor.warm_standard_project_windows(
            db,
            project_id=project_id,
            trigger_run_id=trigger_run_id,
            window_days=(7,),
            now=now,
            settings=settings,
            cache=AnalyticsCache(client=fake, settings=settings),
        )
    assert any(":lock:" not in c["key"] for c in fake.set_calls)

    with session_factory() as db:
        brand_service.update_brand(
            db, brand_id, BrandUpdate(brand_name="改名后的目标品牌")
        )
        assert project_id in invalidated

        brand_service.create_brand(
            db,
            project_id,
            BrandCreate(brand_name="新竞品", brand_type="competitor"),
        )
        assert invalidated.count(project_id) >= 2

        brand_service.delete_brand(db, brand_id)
        assert invalidated.count(project_id) >= 3


def test_brand_alias_write_paths_invalidate_analytics_cache(
    session_factory, stub_broker, tmp_path, monkeypatch
):
    """Fix round 1：品牌别名新增/改名/删除必须使 analytics 缓存失效（评审 I-1）。"""
    from app.geo_monitoring.schemas import BrandAliasCreate, BrandAliasUpdate
    from app.geo_monitoring.services import brands as brand_service

    invalidated: list[int] = []
    monkeypatch.setattr(
        "app.geo_monitoring.services.brands.invalidate_project_scope_cache",
        lambda project_id: invalidated.append(project_id),
        raising=False,
    )
    with session_factory() as db:
        project, _prompt_set = _seed_project(db)
        brand = db.query(Brand).filter(Brand.project_id == project.id).one()
        db.commit()
        project_id = project.id
        brand_id = brand.id

    with session_factory() as db:
        alias = brand_service.create_alias(
            db, brand_id, BrandAliasCreate(alias_name="别称甲")
        )
        assert project_id in invalidated
        alias_id = alias.id

        brand_service.update_alias(
            db, alias_id, BrandAliasUpdate(alias_name="别称乙")
        )
        assert invalidated.count(project_id) >= 2

        brand_service.delete_alias(db, alias_id)
        assert invalidated.count(project_id) >= 3


def test_monitor_setup_save_invalidates_analytics_cache(
    session_factory, stub_broker, tmp_path, monkeypatch
):
    """Fix round 1：项目品牌/竞品配置保存必须使 analytics 缓存失效（评审 I-1）。

    save_monitor_setup 直接改写目标品牌字段、软删/复活竞品并同步别名，
    不经 brands.py 的 create/update/delete 入口，需独立失效。
    """
    from app.geo_monitoring.schemas import (
        MonitorSetupBrandInput,
        MonitorSetupQuestionInput,
        MonitorSetupSave,
    )
    from app.geo_monitoring.services import monitor_setup as monitor_setup_service

    invalidated: list[int] = []
    monkeypatch.setattr(
        "app.geo_monitoring.services.monitor_setup.invalidate_project_scope_cache",
        lambda project_id: invalidated.append(project_id),
        raising=False,
    )
    with session_factory() as db:
        project, _prompt_set = _seed_project(db)
        db.commit()
        project_id = project.id

    with session_factory() as db:
        monitor_setup_service.save_monitor_setup(
            db,
            project_id,
            MonitorSetupSave(
                brand=MonitorSetupBrandInput(brand_name="设置页改名后的品牌"),
                ai_questions=[
                    MonitorSetupQuestionInput(
                        prompt_code="P1", prompt_text="监测问题"
                    )
                ],
            ),
        )
    assert project_id in invalidated
