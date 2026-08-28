"""PostgreSQL 并发线性化用例：项目行锁统一与竞品恢复代次唯一性。

需 ``MIGRATION_TEST_DATABASE_URL`` 指向可销毁的专用测试库；未配置时整组
skip（不得表述为通过）。与 migration roundtrip、会重建全表的业务 helper
不得并行操作同一数据库。
"""

import os
import threading

import pytest

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not os.environ.get("MIGRATION_TEST_DATABASE_URL"),
        reason="MIGRATION_TEST_DATABASE_URL not configured; "
        "requires disposable PostgreSQL",
    ),
]


def _engine():
    from sqlalchemy import create_engine

    return create_engine(os.environ["MIGRATION_TEST_DATABASE_URL"])


@pytest.fixture
def pg_db():
    from sqlalchemy.orm import sessionmaker

    from app.core.database import Base
    from app.geo_monitoring import models  # noqa: F401
    import app.geo_generate.models  # noqa: F401
    import app.geo_monitoring.reports.storage  # noqa: F401
    from app.geo_monitoring.observation_models import NEW_FACT_TABLES
    from app.models.id_segment import IdSegmentAllocation

    engine = _engine()
    # drop 前先清空独立事实表与号段表，再按完整 metadata 依赖序 drop_all
    # （迁移链遗留表对 geo_monitor_run 等存在 FK，缺模型导入会阻塞 drop）
    for table in NEW_FACT_TABLES:
        table.drop(engine, checkfirst=True)
    IdSegmentAllocation.__table__.drop(engine, checkfirst=True)
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    for table in NEW_FACT_TABLES:
        table.create(engine, checkfirst=True)
    IdSegmentAllocation.__table__.create(engine, checkfirst=True)
    factory = sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)
    from tests.geo_monitoring.observation_factories import init_segment_ids

    init_segment_ids(factory)
    try:
        yield factory
    finally:
        engine.dispose()


def _seed_project(factory):
    from app.geo_monitoring.models import AIPlatform, Brand, MonitorProject, Prompt, PromptSet
    from app.geo_monitoring.services.platforms import DEFAULT_PLATFORMS

    with factory() as db:
        db.add_all(
            AIPlatform(**platform, enabled=True)
            for platform in DEFAULT_PLATFORMS
        )
        project = MonitorProject(project_name="并发项目", status="active")
        db.add(project)
        db.flush()
        prompt_set = PromptSet(
            project_id=project.id, set_name="集", version_no="v1", status="active"
        )
        db.add(prompt_set)
        db.flush()
        db.add(
            Prompt(
                prompt_set_id=prompt_set.id,
                prompt_code="p1",
                prompt_text="推荐",
                sort_order=1,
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
        competitor = Brand(
            project_id=project.id,
            brand_name="竞品A",
            brand_type="competitor",
            status="disabled",
        )
        db.add(competitor)
        db.commit()
        return project.id, competitor.id


def _patch_runtime(factory, monkeypatch):
    from app.core.config import get_settings
    from app.geo_monitoring.adapters import registry
    from app.geo_monitoring.services import collection as collection_service

    get_settings.cache_clear()
    collection_service.configure_runtime(
        collection_service.build_default_runtime(
            session_factory=factory, runtime_settings=get_settings()
        )
    )
    monkeypatch.setattr(
        registry,
        "validate_resolved_platforms_runtime",
        lambda *args, **kwargs: None,
    )


def test_concurrent_setup_and_run_see_consistent_state(pg_db, monkeypatch):
    """并发保存配置与创建 Run：Run 只能看到保存前或保存后的完整状态。"""
    from app.geo_monitoring.schemas import (
        MonitorSetupBrandInput,
        MonitorSetupCompetitorInput,
        MonitorSetupQuestionInput,
        MonitorSetupSave,
        RunCreate,
        RunCreateCollectionSource,
    )
    from app.geo_monitoring.services import monitor_setup as monitor_setup_service
    from app.geo_monitoring.services.runs import create_run

    project_id, _ = _seed_project(pg_db)
    _patch_runtime(pg_db, monkeypatch)
    errors = []
    run_ids = []

    def _save():
        try:
            with pg_db() as db:
                monitor_setup_service.save_monitor_setup(
                    db,
                    project_id,
                    MonitorSetupSave(
                        brand=MonitorSetupBrandInput(
                            brand_name="目标品牌", brand_words=["目标"]
                        ),
                        competitors=[
                            MonitorSetupCompetitorInput(
                                brand_name="竞品A", competitor_words=["竞品A"]
                            )
                        ],
                        ai_questions=[MonitorSetupQuestionInput(prompt_text="推荐问题")],
                        selected_platform_codes=[],
                    ),
                )
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    def _create():
        try:
            with pg_db() as db:
                run = create_run(
                    db,
                    RunCreate(
                        project_id=project_id,
                        platform_codes=["qwen"],
                        collection_source=RunCreateCollectionSource.OFFICIAL,
                    ),
                )
                run_ids.append(run.id)
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=_save), threading.Thread(target=_create)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert not errors, errors
    assert run_ids, "run creation must succeed under lock"
    with pg_db() as db:
        from sqlalchemy import select

        from app.geo_monitoring.observation_models import RunBrandScope

        rows = list(
            db.execute(
                select(RunBrandScope).where(RunBrandScope.run_id == run_ids[0])
            ).scalars()
        )
        target_rows = [row for row in rows if row.brand_role == "target"]
        assert target_rows, "run must freeze target scope"
        for row in rows:
            assert row.match_aliases_snapshot is not None
            assert row.activation_generation_snapshot is not None


def test_concurrent_restore_increments_generation_once(pg_db, monkeypatch):
    """并发恢复同一 disabled 竞品：只产生一个新代次。"""
    from app.geo_monitoring.schemas import (
        MonitorSetupBrandInput,
        MonitorSetupCompetitorInput,
        MonitorSetupQuestionInput,
        MonitorSetupSave,
    )
    from app.geo_monitoring.services import monitor_setup as monitor_setup_service

    project_id, competitor_id = _seed_project(pg_db)
    _patch_runtime(pg_db, monkeypatch)
    errors = []

    def _restore():
        try:
            with pg_db() as db:
                monitor_setup_service.save_monitor_setup(
                    db,
                    project_id,
                    MonitorSetupSave(
                        brand=MonitorSetupBrandInput(
                            brand_name="目标品牌", brand_words=["目标"]
                        ),
                        competitors=[
                            MonitorSetupCompetitorInput(
                                id=competitor_id, brand_name="竞品A"
                            )
                        ],
                        ai_questions=[MonitorSetupQuestionInput(prompt_text="推荐问题")],
                        selected_platform_codes=[],
                    ),
                )
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=_restore) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert not errors, errors
    with pg_db() as db:
        from sqlalchemy import select

        from app.geo_monitoring.models import Brand

        generation = db.execute(
            select(Brand.activation_generation).where(Brand.id == competitor_id)
        ).scalar_one()
        assert generation == 2, generation
