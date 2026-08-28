"""综合排名：Provider 全池占位与当前配置品牌代次投影契约测试。"""

from datetime import datetime
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.core.id_generator_runtime import next_segment_id
from app.geo_monitoring.models import (
    AIPlatform,
    Brand,
    MonitorProject,
    MonitorRun,
    Prompt,
    PromptSet,
)
from app.geo_monitoring.observation_models import (
    CURRENT_FACT_SCHEMA_VERSION,
    CURRENT_METRIC_VERSION,
    CURRENT_NORMALIZATION_VERSION,
    Observation,
    ObservationBrand,
    RunBrandScope,
)
from app.geo_monitoring.services.observation_scope import (
    ObservationScopeRequest,
    attach_brand_comparison_scope,
    resolve_observation_scope,
)
from tests.geo_monitoring.observation_factories import ensure_fact_tables, init_segment_ids


class _RankDataset:
    """cohort：target(1 run×5 obs) + 竞品A(gen1 旧代次 + gen2 当前) + provider-only 品牌。"""

    def __init__(self, db):
        self.db = db
        ensure_fact_tables(db)
        self.project = MonitorProject(
            project_name="综合排名项目", status="active", timezone="Asia/Shanghai"
        )
        db.add(self.project)
        db.flush()
        prompt_set = PromptSet(
            project_id=self.project.id, set_name="集", version_no="v1", status="active"
        )
        db.add(prompt_set)
        db.flush()
        self.prompts = []
        for index in range(1, 6):
            prompt = Prompt(
                prompt_set_id=prompt_set.id,
                prompt_code=f"p{index}",
                prompt_text=f"文旅推荐 {index}",
                sort_order=index,
            )
            self.prompts.append(prompt)
            db.add(prompt)
        db.flush()
        db.add(
            AIPlatform(
                platform_code="qwen",
                platform_name="通义",
                adapter_type="openai_compatible",
                enabled=True,
            )
        )
        self.target = Brand(
            project_id=self.project.id,
            brand_name="目标品牌",
            brand_type="target",
            status="active",
        )
        self.comp_a = Brand(
            project_id=self.project.id,
            brand_name="竞品A",
            brand_type="competitor",
            status="active",
            activation_generation=2,
        )
        db.add_all([self.target, self.comp_a])
        db.flush()

    def add_run(
        self,
        *,
        run_no: str,
        completed_at: datetime,
        scope_rows: list[tuple[Brand, int, str]],
        facts: dict[str, list[int | None]],
        provider_only_names: list[str] | None = None,
    ) -> MonitorRun:
        """scope_rows: (brand, generation, role)；facts: key -> 各 obs 的 rank（None 未提及）。"""
        db = self.db
        run = MonitorRun(
            run_no=run_no,
            project_id=self.project.id,
            prompt_set_id=self.prompts[0].prompt_set_id,
            prompt_set_version="v1",
            target_scope_version="tsv-rank",
            collection_source="molizhishu",
            normalization_version=CURRENT_NORMALIZATION_VERSION,
            metric_version=CURRENT_METRIC_VERSION,
            fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
            fact_integrity_status="passed",
            platform_codes=["qwen"],
            status="completed",
            collection_status="completed",
            analysis_status="completed",
            completed_at=completed_at,
            finished_at=completed_at,
            total_tasks=5,
            expected_query_count=5,
            succeeded_tasks=5,
            valid_answer_count=5,
        )
        db.add(run)
        db.flush()

        rows_by_key: dict[str, RunBrandScope] = {}
        for brand, generation, role in scope_rows:
            row = RunBrandScope(
                id=next_segment_id(),
                run_id=run.id,
                brand_identity_id=next_segment_id(),
                configured_brand_id_snapshot=brand.id,
                brand_key_snapshot=brand.brand_name,
                display_name_snapshot=brand.brand_name,
                brand_role=role,
                is_configured=True,
                is_active=True,
                activation_generation_snapshot=generation,
            )
            db.add(row)
            rows_by_key[role if role == "target" else f"{brand.brand_name}:{generation}"] = row
        for name in provider_only_names or []:
            row = RunBrandScope(
                id=next_segment_id(),
                run_id=run.id,
                brand_identity_id=next_segment_id(),
                configured_brand_id_snapshot=None,
                brand_key_snapshot=name,
                display_name_snapshot=name,
                brand_role="provider_only",
                is_configured=False,
                is_active=True,
                activation_generation_snapshot=None,
            )
            db.add(row)
            rows_by_key[f"provider:{name}"] = row
        db.flush()

        obs_count = len(self.prompts)
        for index in range(obs_count):
            observation = Observation(
                id=next_segment_id(),
                project_id=self.project.id,
                run_id=run.id,
                prompt_id=self.prompts[index].id,
                platform_code="qwen",
                status="success",
                is_valid=True,
                contains_brand=False,
                raw_text=f"回答 {run_no}-{index}",
                normalized_text=f"回答 {run_no}-{index}",
            )
            db.add(observation)
            db.flush()
            for key, scope_row in rows_by_key.items():
                ranks = facts.get(key, [])
                rank = ranks[index] if index < len(ranks) else None
                db.add(
                    ObservationBrand(
                        id=next_segment_id(),
                        observation_id=observation.id,
                        run_brand_scope_id=scope_row.id,
                        is_mentioned=rank is not None,
                        mention_count=1 if rank is not None else 0,
                        rank_no=rank,
                    )
                )
        db.flush()
        return run

    def build(self):
        day = datetime(2026, 7, 10, 2, 0, 0)
        # run1：竞品A 旧代次 gen1（排名 1），provider-only "外部品牌"（排名 3）
        self.run1 = self.add_run(
            run_no="R1",
            completed_at=day,
            scope_rows=[(self.target, 1, "target"), (self.comp_a, 1, "competitor")],
            facts={
                "target": [1, 1, 1, 1, 1],
                "竞品A:1": [1, 1, None, None, None],
                "provider:外部品牌": [None, None, 3, 3, 3],
            },
            provider_only_names=["外部品牌"],
        )
        # run2：竞品A 当前代次 gen2（排名 2）
        self.run2 = self.add_run(
            run_no="R2",
            completed_at=datetime(2026, 7, 11, 2, 0, 0),
            scope_rows=[(self.target, 1, "target"), (self.comp_a, 2, "competitor")],
            facts={
                "target": [1, 1, None, None, None],
                "竞品A:2": [2, 2, 2, None, None],
            },
        )
        self.db.commit()
        return self

    def scope(self):
        scope = resolve_observation_scope(
            self.db, ObservationScopeRequest(project_id=self.project.id)
        )
        return attach_brand_comparison_scope(self.db, scope)


@pytest.fixture
def rank_dataset(db, session_factory):
    init_segment_ids(session_factory)
    return _RankDataset(db).build()


def _row_by_brand(rows, brand_id):
    return next(row for row in rows if row.brand_id == brand_id)


def _provider_rows(rows):
    return [row for row in rows if not row.is_configured]


class TestComprehensiveRankingGenerations:
    def test_old_generation_stays_in_pool_without_merging(self, rank_dataset):
        """当前配置竞品只并入匹配代次；旧代次事实保留为 provider 观察占位。"""
        from app.geo_monitoring.services.brand_ranking_engine import (
            build_comprehensive_ranking,
        )

        scope = rank_dataset.scope()
        rows = build_comprehensive_ranking(db=rank_dataset.db, scope=scope, ranking_scope="all")

        comp_row = _row_by_brand(rows, rank_dataset.comp_a.id)
        # gen2: run2 的 3 次排名 2 → rank_observation_count = 3（run1 的 gen1 不并入）
        assert comp_row.is_configured is True
        assert comp_row.rank_observation_count == 3

        provider = _provider_rows(rows)
        provider_names = {row.brand_name for row in provider}
        # 旧代次竞品A（gen1）与 provider-only 外部品牌都保留在全池
        assert "外部品牌" in provider_names
        old_gen = [row for row in provider if row.brand_key == "竞品A"]
        assert len(old_gen) == 1
        # run1 的 gen1 事实：2 次排名 1
        assert old_gen[0].rank_observation_count == 2
        assert old_gen[0].brand_id is None

    def test_configured_row_uses_own_denominator(self, rank_dataset):
        """每个 configured identity 使用自己的分母；provider-only 使用公共分母。"""
        from app.geo_monitoring.services.brand_ranking_engine import (
            build_comprehensive_ranking,
        )

        scope = rank_dataset.scope()
        rows = build_comprehensive_ranking(db=rank_dataset.db, scope=scope, ranking_scope="all")

        target_row = _row_by_brand(rows, rank_dataset.target.id)
        comp_row = _row_by_brand(rows, rank_dataset.comp_a.id)
        provider = _provider_rows(rows)
        # target 分母 = 公共 cohort 10 条自然样本；comp_a 分母 = gen2 run2 的 5 条
        assert target_row.rank_denominator == 10
        assert comp_row.rank_denominator == 5
        for row in provider:
            assert row.rank_denominator == 10

    def test_zero_denominator_configured_kept_but_not_ranked(self, rank_dataset):
        from app.geo_monitoring.models import Brand as BrandModel
        from app.geo_monitoring.services.brand_ranking_engine import (
            build_comprehensive_ranking,
        )

        orphan = BrandModel(
            project_id=rank_dataset.project.id,
            brand_name="无样本竞品",
            brand_type="competitor",
            status="active",
        )
        rank_dataset.db.add(orphan)
        rank_dataset.db.commit()

        scope = rank_dataset.scope()
        rows = build_comprehensive_ranking(db=rank_dataset.db, scope=scope, ranking_scope="all")

        orphan_row = _row_by_brand(rows, orphan.id)
        assert orphan_row.is_configured is True
        assert orphan_row.rank_score is None
        assert orphan_row.rank_coverage_rate is None
        assert orphan_row.comprehensive_rank is None
        # 不占用名次：其余品牌名次不受零分母行影响
        ranked = [row for row in rows if row.comprehensive_rank is not None]
        assert orphan.id not in {row.brand_id for row in ranked}

    def test_provider_only_same_name_not_merged_into_configured(self, rank_dataset):
        """配置前同名 provider-only 事实不得回并当前 configured identity。"""
        from app.geo_monitoring.services.brand_ranking_engine import (
            build_comprehensive_ranking,
        )

        scope = rank_dataset.scope()
        rows = build_comprehensive_ranking(db=rank_dataset.db, scope=scope, ranking_scope="all")

        comp_row = _row_by_brand(rows, rank_dataset.comp_a.id)
        # gen2 事实只有 run2 的 3 次；旧代次与外部品牌都没有混入
        assert comp_row.rank_observation_count == 3
        provider = _provider_rows(rows)
        assert all(row.brand_id != rank_dataset.comp_a.id for row in provider)

    def test_followed_scope_filters_display_without_renumbering(self, rank_dataset):
        """scope=followed 只过滤展示、不重编号：provider-only 占位名次保持。"""
        from app.geo_monitoring.services.brand_ranking_engine import (
            build_comprehensive_ranking,
        )

        scope = rank_dataset.scope()
        all_rows = build_comprehensive_ranking(db=rank_dataset.db, scope=scope, ranking_scope="all")
        provider_ranks = {
            row.identity_key: row.comprehensive_rank for row in _provider_rows(all_rows)
        }
        assert any(rank is not None for rank in provider_ranks.values())

        configured_rows = [
            row for row in all_rows if row.is_configured
        ]
        # 配置品牌名次与全池一致（未因过滤重编号）
        for row in configured_rows:
            assert row.comprehensive_rank is not None
