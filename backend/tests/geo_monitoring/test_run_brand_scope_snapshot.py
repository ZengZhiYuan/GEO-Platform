"""Run 品牌范围冻结快照契约测试：代次、别名快照与历史不可变。"""

import importlib.util
import pytest
from pathlib import Path
from sqlalchemy import select


def _observation_factories():
    path = Path(__file__).resolve().parent / "observation_factories.py"
    spec = importlib.util.spec_from_file_location(
        "geo_monitoring_observation_factories_snapshot", path
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_of = _observation_factories()
configure_collection_runtime = _of.configure_collection_runtime
init_segment_ids = _of.init_segment_ids


def _seed_platforms(session_factory):
    from app.geo_monitoring.models import AIPlatform
    from app.geo_monitoring.services.platforms import DEFAULT_PLATFORMS

    with session_factory() as db:
        db.add_all(
            AIPlatform(**platform, enabled=True)
            for platform in DEFAULT_PLATFORMS
        )
        db.commit()


def _new_project(db):
    from app.geo_monitoring.models import MonitorProject

    project = MonitorProject(project_name="冻结快照项目", status="active")
    db.add(project)
    db.flush()
    return project


def _save_setup(
    db,
    project,
    *,
    target_words=("目标别名",),
    competitors=(("竞品A", ("竞品A词",)),),
    question_text="介绍一下 目标品牌 的演出",
    platform_codes=("qwen",),
):
    from app.geo_monitoring.schemas import (
        MonitorSetupBrandInput,
        MonitorSetupCompetitorInput,
        MonitorSetupQuestionInput,
        MonitorSetupSave,
    )
    from app.geo_monitoring.services import monitor_setup as monitor_setup_service

    payload = MonitorSetupSave(
        brand=MonitorSetupBrandInput(
            brand_name="目标品牌", brand_words=list(target_words)
        ),
        competitors=[
            MonitorSetupCompetitorInput(
                brand_name=name, competitor_words=list(words)
            )
            for name, words in competitors
        ],
        ai_questions=[MonitorSetupQuestionInput(prompt_text=question_text)],
        selected_platform_codes=list(platform_codes),
    )
    data = monitor_setup_service.save_monitor_setup(db, project.id, payload)
    return data


def _create_run(db, project, *, monkeypatch):
    from app.geo_monitoring.schemas import RunCreate, RunCreateCollectionSource
    from app.geo_monitoring.services.runs import create_run

    monkeypatch.setattr(
        "app.geo_monitoring.adapters.registry.validate_resolved_platforms_runtime",
        lambda *args, **kwargs: None,
    )
    return create_run(
        db,
        RunCreate(
            project_id=project.id,
            platform_codes=["qwen"],
            collection_source=RunCreateCollectionSource.OFFICIAL,
        ),
    )


def _scope_rows(db, run_id):
    from app.geo_monitoring.observation_models import RunBrandScope

    return list(
        db.execute(
            select(RunBrandScope)
            .where(RunBrandScope.run_id == run_id)
            .order_by(RunBrandScope.id.asc())
        )
        .scalars()
        .all()
    )


@pytest.fixture
def frozen_env(db, session_factory, monkeypatch):
    """平台种子 + 号段 + 运行时，返回 (db, 新项目)。"""
    _seed_platforms(session_factory)
    init_segment_ids(session_factory)
    configure_collection_runtime(session_factory)
    project = _new_project(db)
    return db, project, monkeypatch


class TestRunBrandScopeSnapshot:
    def test_run_freezes_generation_display_name_and_alias_snapshot(
        self, frozen_env
    ):
        db, project, monkeypatch = frozen_env
        _save_setup(db, project)

        run = _create_run(db, project, monkeypatch=monkeypatch)

        assert run.target_scope_version == project.target_scope_version
        scopes = _scope_rows(db, run.id)
        configured = [row for row in scopes if row.is_configured]
        roles = {row.brand_role for row in configured}
        assert roles == {"target", "competitor"}
        for row in configured:
            assert row.activation_generation_snapshot is not None
            assert row.activation_generation_snapshot >= 1
            assert row.match_aliases_snapshot is not None
            assert row.match_aliases_snapshot["schema_version"] == 1
            target_row = next(
                item
                for item in configured
                if item.brand_role == "target"
            )
        target_row = next(item for item in configured if item.brand_role == "target")
        # 目标品牌固定写 1
        assert target_row.activation_generation_snapshot == 1
        items = target_row.match_aliases_snapshot["items"]
        assert items[0]["source"] == "canonical"
        assert items[0]["match_mode"] == "contains"
        assert any(item["raw_name"] == "目标别名" for item in items)
        competitor_row = next(
            item for item in configured if item.brand_role == "competitor"
        )
        assert competitor_row.activation_generation_snapshot == 1
        assert competitor_row.display_name_snapshot == "竞品A"
        assert any(
            item["raw_name"] == "竞品A词"
            for item in competitor_row.match_aliases_snapshot["items"]
        )

    def test_alias_change_after_run_keeps_old_run_snapshot(
        self, frozen_env, session_factory
    ):
        """Run 建档后修改 live 别名：旧 Run 快照不变，新 Run 使用新快照。"""
        db, project, monkeypatch = frozen_env
        _save_setup(db, project)
        first_run = _create_run(db, project, monkeypatch=monkeypatch)
        first_scopes = {
            row.brand_role: row for row in _scope_rows(db, first_run.id)
        }
        first_snapshot = first_scopes["target"].match_aliases_snapshot

        # 修改目标别名（删除"目标别名"，新增"全新别名"）
        _save_setup(db, project, target_words=("全新别名",))

        second_run = _create_run(db, project, monkeypatch=monkeypatch)
        with session_factory() as check:
            from app.geo_monitoring.observation_models import RunBrandScope

            first_row = check.execute(
                select(RunBrandScope).where(
                    RunBrandScope.run_id == first_run.id,
                    RunBrandScope.brand_role == "target",
                )
            ).scalar_one()
            second_row = check.execute(
                select(RunBrandScope).where(
                    RunBrandScope.run_id == second_run.id,
                    RunBrandScope.brand_role == "target",
                )
            ).scalar_one()
        assert first_row.match_aliases_snapshot == first_snapshot
        new_names = [
            item["raw_name"]
            for item in second_row.match_aliases_snapshot["items"]
        ]
        assert "全新别名" in new_names
        assert "目标别名" not in new_names

    def test_renamed_competitor_aggregates_by_configured_key(
        self, frozen_env, session_factory
    ):
        """竞品改名后新旧 Run 都通过 configured:{brand_id} 连续聚合。"""
        from app.geo_monitoring.services.brand_scope import configured_metric_key

        db, project, monkeypatch = frozen_env
        data = _save_setup(db, project)
        comp_id = data["competitors"][0]["id"]
        first_run = _create_run(db, project, monkeypatch=monkeypatch)

        # 带 ID 改名
        from app.geo_monitoring.schemas import (
            MonitorSetupBrandInput,
            MonitorSetupCompetitorInput,
            MonitorSetupQuestionInput,
            MonitorSetupSave,
        )
        from app.geo_monitoring.services import monitor_setup as monitor_setup_service

        monitor_setup_service.save_monitor_setup(
            db,
            project.id,
            MonitorSetupSave(
                brand=MonitorSetupBrandInput(
                    brand_name="目标品牌", brand_words=["目标别名"]
                ),
                competitors=[
                    MonitorSetupCompetitorInput(
                        id=comp_id,
                        brand_name="竞品A新名",
                        competitor_words=["竞品A词"],
                    )
                ],
                ai_questions=[
                    MonitorSetupQuestionInput(prompt_text="介绍一下 目标品牌 的演出")
                ],
                selected_platform_codes=["qwen"],
            ),
        )
        second_run = _create_run(db, project, monkeypatch=monkeypatch)

        from app.geo_monitoring.observation_models import RunBrandScope

        with session_factory() as check:
            first_rows = {
                row.configured_brand_id_snapshot: row
                for row in check.execute(
                    select(RunBrandScope).where(
                        RunBrandScope.run_id == first_run.id,
                        RunBrandScope.is_configured.is_(True),
                    )
                ).scalars()
            }
            second_rows = {
                row.configured_brand_id_snapshot: row
                for row in check.execute(
                    select(RunBrandScope).where(
                        RunBrandScope.run_id == second_run.id,
                        RunBrandScope.is_configured.is_(True),
                    )
                ).scalars()
            }
        assert comp_id in first_rows and comp_id in second_rows
        # 同一 brand_id 连续聚合：内部指标键一致
        assert configured_metric_key(comp_id)
        # 展示历史事实使用各 Run 冻结名称
        assert first_rows[comp_id].display_name_snapshot == "竞品A"
        assert second_rows[comp_id].display_name_snapshot == "竞品A新名"

    def test_restored_competitor_generation2_not_mixed(
        self, frozen_env, session_factory
    ):
        """恢复后的 generation 2 Run 不与 generation 1 竞品事实混合。"""
        db, project, monkeypatch = frozen_env
        data = _save_setup(db, project)
        comp_id = data["competitors"][0]["id"]
        first_run = _create_run(db, project, monkeypatch=monkeypatch)

        # 软删（省略）后带 ID 恢复 → generation 2
        from app.geo_monitoring.schemas import (
            MonitorSetupBrandInput,
            MonitorSetupCompetitorInput,
            MonitorSetupQuestionInput,
            MonitorSetupSave,
        )
        from app.geo_monitoring.services import monitor_setup as monitor_setup_service

        omit_payload = MonitorSetupSave(
            brand=MonitorSetupBrandInput(brand_name="目标品牌", brand_words=["目标别名"]),
            competitors=[],
            ai_questions=[
                MonitorSetupQuestionInput(prompt_text="介绍一下 目标品牌 的演出")
            ],
            selected_platform_codes=["qwen"],
        )
        monitor_setup_service.save_monitor_setup(db, project.id, omit_payload)

        restore_payload = MonitorSetupSave(
            brand=MonitorSetupBrandInput(brand_name="目标品牌", brand_words=["目标别名"]),
            competitors=[
                MonitorSetupCompetitorInput(id=comp_id, brand_name="竞品A")
            ],
            ai_questions=[
                MonitorSetupQuestionInput(prompt_text="介绍一下 目标品牌 的演出")
            ],
            selected_platform_codes=["qwen"],
        )
        monitor_setup_service.save_monitor_setup(db, project.id, restore_payload)
        second_run = _create_run(db, project, monkeypatch=monkeypatch)

        from app.geo_monitoring.observation_models import RunBrandScope

        with session_factory() as check:
            first_gen = check.execute(
                select(RunBrandScope.activation_generation_snapshot).where(
                    RunBrandScope.run_id == first_run.id,
                    RunBrandScope.configured_brand_id_snapshot == comp_id,
                )
            ).scalar_one()
            second_gen = check.execute(
                select(RunBrandScope.activation_generation_snapshot).where(
                    RunBrandScope.run_id == second_run.id,
                    RunBrandScope.configured_brand_id_snapshot == comp_id,
                )
            ).scalar_one()
        assert first_gen == 1
        assert second_gen == 2

    def test_manual_and_scheduled_run_share_project_lock(self, frozen_env, monkeypatch):
        """手工与调度 Run 创建都先锁定同一项目配置行。"""
        db, project, monkeypatch = frozen_env
        _save_setup(db, project, platform_codes=("molizhishu_doubao_web",))

        monkeypatch.setattr(
            "app.geo_monitoring.adapters.registry.validate_resolved_platforms_runtime",
            lambda *args, **kwargs: None,
        )
        calls: list[int] = []
        from app.geo_monitoring.services import project_configuration
        from app.geo_monitoring.services import runs as runs_service
        from app.geo_monitoring.services import schedules as schedules_service

        original = project_configuration.lock_project_configuration

        def _tracking_lock(session, project_id):
            calls.append(project_id)
            return original(session, project_id)

        monkeypatch.setattr(
            runs_service, "lock_project_configuration", _tracking_lock
        )
        monkeypatch.setattr(
            schedules_service, "lock_project_configuration", _tracking_lock
        )

        from app.geo_monitoring.schemas import RunCreate, RunCreateCollectionSource

        runs_service.prepare_run_create(
            db,
            RunCreate(
                project_id=project.id,
                platform_codes=["qwen"],
                collection_source=RunCreateCollectionSource.OFFICIAL,
            ),
        )
        assert calls == [project.id]

        from app.models.schedule import GeoSchedule

        schedule = GeoSchedule(
            scope_type="project",
            scope_id=project.id,
            managed_by="project",
            task_type="monitor_run",
            name="冻结调度",
            cron_expr="0 9 * * *",
            enabled=True,
        )
        db.add(schedule)
        db.flush()
        from datetime import datetime, timezone as dt_timezone

        schedules_service._create_scheduled_run(
            db,
            schedule,
            idempotency_key=f"test-{schedule.id}",
            planned_fire_time_utc=datetime.now(dt_timezone.utc),
            commit=False,
        )
        db.rollback()
        assert calls == [project.id, project.id]


class TestLegacyRunImmutability:
    def test_completed_legacy_run_without_snapshot_not_refrozen(self, frozen_env):
        """已完成且 match_aliases_snapshot=null 的旧 Run 不触发品牌事实重建。"""
        from app.geo_monitoring.observation_models import Observation

        db, project, monkeypatch = frozen_env
        _save_setup(db, project)
        run = _create_run(db, project, monkeypatch=monkeypatch)
        # 模拟上线前旧 Run：清除快照、清空事实版本并标记完成
        for row in _scope_rows(db, run.id):
            row.match_aliases_snapshot = None
        run.status = "completed"
        run.analysis_status = "completed"
        run.fact_schema_version = None
        db.flush()

        freeze_calls: list[int] = []
        from app.geo_monitoring.repositories import brand_facts as brand_fact_repo

        original_freeze = brand_fact_repo.freeze_run_brand_scope

        def _tracking_freeze(session, run_obj):
            freeze_calls.append(run_obj.id)
            return original_freeze(session, run_obj)

        monkeypatch.setattr(
            "app.geo_monitoring.services.fact_normalization.brand_facts_repo.freeze_run_brand_scope",
            _tracking_freeze,
        )
        from app.geo_monitoring.services.fact_normalization import (
            normalize_run_observation_facts,
        )

        observations = list(
            db.execute(select(Observation).where(Observation.run_id == run.id)).scalars()
        )
        for observation in observations:
            observation.status = "success"
            observation.normalized_text = "提到 目标品牌 与 竞品A"
        db.flush()
        assert run.fact_schema_version is None
        normalize_run_observation_facts(db, run.id)
        assert freeze_calls == []
        db.rollback()

    def test_new_run_missing_snapshot_raises_deterministic_error(self, frozen_env):
        """新 Run 配置品牌缺少必须快照时抛确定性错误，不回退当前配置。"""
        db, project, monkeypatch = frozen_env
        _save_setup(db, project)
        run = _create_run(db, project, monkeypatch=monkeypatch)
        for row in _scope_rows(db, run.id):
            row.match_aliases_snapshot = None
        db.flush()

        from app.geo_monitoring.observation_models import Observation
        from app.geo_monitoring.services.fact_normalization import (
            normalize_observation_brand_facts,
        )

        observations = list(
            db.execute(select(Observation).where(Observation.run_id == run.id)).scalars()
        )
        assert observations
        with pytest.raises(ValueError):
            normalize_observation_brand_facts(
                db,
                observations[0],
                collection_source="official",
                analysis_version=1,
                commit_failed_state=False,
            )
        db.rollback()


class TestProviderNameIndex:
    def test_provider_index_built_from_snapshot_only(self, frozen_env):
        """provider 名称索引只从 RunBrandScope 快照建立，不读累计别名。"""
        db, project, monkeypatch = frozen_env
        _save_setup(db, project)
        run = _create_run(db, project, monkeypatch=monkeypatch)
        scopes = _scope_rows(db, run.id)

        # 追加累计 BrandIdentityAlias（模拟历史累计），不得影响索引
        from app.core.id_generator_runtime import next_segment_id
        from app.geo_monitoring.observation_models import BrandIdentityAlias

        target_scope = next(s for s in scopes if s.brand_role == "target")
        db.add(
            BrandIdentityAlias(
                id=next_segment_id(),
                project_id=project.id,
                brand_identity_id=target_scope.brand_identity_id,
                raw_name="累计历史别名",
                normalized_alias_key="累计历史别名",
                alias_source="configured_alias",
                normalization_version=1,
            )
        )
        db.flush()

        from app.geo_monitoring.services.fact_normalization import (
            _build_provider_name_index_from_scopes,
        )

        index = _build_provider_name_index_from_scopes(db, scopes)
        assert index  # 快照中的名称映射到 brand_id
        normalized_keys = {name.lower() for name in index}
        assert "累计历史别名" not in normalized_keys
        target_brand_id = target_scope.configured_brand_id_snapshot
        assert any(v == target_brand_id for v in index.values())
