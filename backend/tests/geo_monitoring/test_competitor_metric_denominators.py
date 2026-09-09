"""竞品指标品牌专属分母 / SOV 归一化 / 版本契约测试（黄金数据集）。"""

from datetime import datetime
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.core.id_generator_runtime import next_segment_id
from app.geo_monitoring.models import (
    AIPlatform,
    Brand,
    BrandAlias,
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
    ObservationAnalysisState,
    ObservationBrand,
    RunBrandScope,
)
from app.geo_monitoring.services.observation_scope import (
    ObservationScopeRequest,
    attach_brand_comparison_scope,
    resolve_observation_scope,
)
from tests.geo_monitoring.observation_factories import ensure_fact_tables, init_segment_ids

_BRAND_METRIC_CODES = [
    "mention_rate",
    "top1_rate",
    "top3_rate",
    "top10_rate",
    "average_rank",
    "rank_coverage_rate",
    "rank_score",
    "share_of_voice",
    "brand_mention_total_count",
    "brand_text_occurrence_count",
    "comprehensive_rank",
]


class _GoldenDataset:
    """目标品牌 30 次、竞品A 10 次（提及 8）、竞品B 5 次（提及 1）。"""

    def __init__(self, db):
        self.db = db
        ensure_fact_tables(db)
        self.project = MonitorProject(
            project_name="黄金分母项目", status="active", timezone="Asia/Shanghai"
        )
        db.add(self.project)
        db.flush()
        prompt_set = PromptSet(
            project_id=self.project.id,
            set_name="集",
            version_no="v1",
            status="active",
        )
        db.add(prompt_set)
        db.flush()
        self.prompt = Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code="p1",
            prompt_text="文旅推荐",
            sort_order=1,
        )
        db.add(self.prompt)
        db.flush()
        # Observation 唯一键 (run_id, prompt_id, platform_code)：用 20 条 Prompt
        # 支持单 Run 内多条观测；携带核心词与意图供指标分组读取。
        from app.geo_monitoring.models import CoreKeyword

        core_keyword = CoreKeyword(
            project_id=self.project.id, keyword="文旅", sort_order=1, enabled=True
        )
        db.add(core_keyword)
        db.flush()
        self.prompts = [self.prompt]
        self.prompt.core_keyword_id = core_keyword.id
        self.prompt.prompt_type = "brand_recommendation"
        for index in range(2, 21):
            extra = Prompt(
                prompt_set_id=prompt_set.id,
                prompt_code=f"p{index}",
                prompt_text=f"文旅推荐 {index}",
                prompt_type="brand_recommendation",
                core_keyword_id=core_keyword.id,
                sort_order=index,
            )
            self.prompts.append(extra)
            db.add(extra)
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
        )
        self.comp_b = Brand(
            project_id=self.project.id,
            brand_name="竞品B",
            brand_type="competitor",
            status="active",
        )
        db.add_all([self.target, self.comp_a, self.comp_b])
        db.flush()
        self.target_alias = BrandAlias(
            brand_id=self.target.id, alias_name="目标别名", match_mode="contains"
        )
        db.add(self.target_alias)
        db.flush()
        self.aliases_by_brand = {self.target.id: [self.target_alias]}

    def add_run(
        self,
        *,
        run_no: str,
        completed_at: datetime,
        member_brands: dict,
        mention_counts: dict,
        obs_count: int,
    ) -> MonitorRun:
        """member_brands: brand -> generation；mention_counts: brand -> 提及条数。"""
        db = self.db
        run = MonitorRun(
            run_no=run_no,
            project_id=self.project.id,
            prompt_set_id=self.prompt.prompt_set_id,
            prompt_set_version="v1",
            target_scope_version="tsv-gold",
            collection_source="official",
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
            total_tasks=obs_count,
            expected_query_count=obs_count,
            succeeded_tasks=obs_count,
            valid_answer_count=obs_count,
        )
        db.add(run)
        db.flush()

        scope_rows: dict[int, RunBrandScope] = {}
        from app.geo_monitoring.services.brand_scope import build_match_aliases_snapshot

        for brand, generation in member_brands.items():
            row = RunBrandScope(
                id=next_segment_id(),
                run_id=run.id,
                brand_identity_id=next_segment_id(),
                configured_brand_id_snapshot=brand.id,
                brand_key_snapshot=brand.brand_name,
                display_name_snapshot=brand.brand_name,
                brand_role="target" if brand.brand_type == "target" else "competitor",
                is_configured=True,
                is_active=True,
                activation_generation_snapshot=generation,
                match_aliases_snapshot=build_match_aliases_snapshot(
                    brand, self.aliases_by_brand.get(brand.id, [])
                ),
            )
            db.add(row)
            scope_rows[brand.id] = row
        db.flush()

        mentions_left = dict(mention_counts)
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
            db.add(
                ObservationAnalysisState(
                    id=next_segment_id(),
                    observation_id=observation.id,
                    analyzer_code="brand",
                    status="success",
                )
            )
            for brand_id, scope_row in scope_rows.items():
                is_mentioned = mentions_left.get(brand_id, 0) > 0
                if is_mentioned:
                    mentions_left[brand_id] = mentions_left[brand_id] - 1
                db.add(
                    ObservationBrand(
                        id=next_segment_id(),
                        observation_id=observation.id,
                        run_brand_scope_id=scope_row.id,
                        is_mentioned=is_mentioned,
                        mention_count=1 if is_mentioned else 0,
                        rank_no=1 if is_mentioned else None,
                    )
                )
        db.flush()
        return run

    def build_golden(self):
        """run1: 5 obs（target+A+B），run2: 5 obs（target+A），run3: 20 obs（target）。"""
        day1 = datetime(2026, 7, 10, 2, 0, 0)
        day2 = datetime(2026, 7, 11, 2, 0, 0)
        self.run1 = self.add_run(
            run_no="G1",
            completed_at=day1,
            member_brands={self.target: 1, self.comp_a: 1, self.comp_b: 1},
            mention_counts={self.target.id: 3, self.comp_a.id: 4, self.comp_b.id: 1},
            obs_count=5,
        )
        self.run2 = self.add_run(
            run_no="G2",
            completed_at=day1,
            member_brands={self.target: 1, self.comp_a: 1},
            mention_counts={self.target.id: 3, self.comp_a.id: 4},
            obs_count=5,
        )
        self.run3 = self.add_run(
            run_no="G3",
            completed_at=day2,
            member_brands={self.target: 1},
            mention_counts={self.target.id: 9},
            obs_count=20,
        )
        self.db.commit()
        return self

    def scope(self):
        scope = resolve_observation_scope(
            self.db,
            ObservationScopeRequest(project_id=self.project.id),
        )
        assert scope.eligible.run_ids
        return attach_brand_comparison_scope(self.db, scope)


@pytest.fixture
def golden(db, session_factory):
    init_segment_ids(session_factory)
    return _GoldenDataset(db).build_golden()


def _key(brand):
    from app.geo_monitoring.services.brand_scope import configured_metric_key

    return configured_metric_key(brand.id)


def _brand_agg(golden, aggregates, code, brand):
    """单指标调用返回裸品牌键；多指标返回 ``code:key`` 前缀键。"""
    from app.geo_monitoring.services.brand_scope import configured_metric_key

    key = configured_metric_key(brand.id)
    return aggregates.get(key, aggregates.get(f"{code}:{key}"))


class TestPerBrandDenominators:
    def test_eligible_answer_counts_30_10_5(self, golden):
        from app.geo_monitoring.services.metric_engine import aggregate_brand_metrics

        scope = golden.scope()
        aggregates = aggregate_brand_metrics(
            golden.db, scope, ["mention_rate"], ()
        )
        assert _brand_agg(golden, aggregates, "mention_rate", golden.target).denominator == 30
        assert _brand_agg(golden, aggregates, "mention_rate", golden.comp_a).denominator == 10
        assert _brand_agg(golden, aggregates, "mention_rate", golden.comp_b).denominator == 5

    def test_rates_use_own_denominators(self, golden):
        from app.geo_monitoring.services.metric_engine import aggregate_brand_metrics

        scope = golden.scope()
        aggregates = aggregate_brand_metrics(
            golden.db, scope, ["mention_rate"], ()
        )
        target = _brand_agg(golden, aggregates, "mention_rate", golden.target)
        comp_a = _brand_agg(golden, aggregates, "mention_rate", golden.comp_a)
        comp_b = _brand_agg(golden, aggregates, "mention_rate", golden.comp_b)
        assert target.metric_value == Decimal(15) / Decimal(30)
        assert comp_a.metric_value == Decimal(8) / Decimal(10)
        assert comp_b.metric_value == Decimal(1) / Decimal(5)

    def test_sov_normalized_by_mention_rates(self, golden):
        from app.geo_monitoring.services.metric_engine import aggregate_brand_metrics

        scope = golden.scope()
        aggregates = aggregate_brand_metrics(
            golden.db, scope, ["share_of_voice"], ()
        )
        target = _brand_agg(golden, aggregates, "share_of_voice", golden.target)
        comp_a = _brand_agg(golden, aggregates, "share_of_voice", golden.comp_a)
        comp_b = _brand_agg(golden, aggregates, "share_of_voice", golden.comp_b)
        # 旧口径（提及次数归一）为 62.5% / 33.33% / 4.17%；新口径按提及率归一。
        assert target.metric_value == pytest.approx(Decimal("0.333333"), abs=Decimal("0.0001"))
        assert comp_a.metric_value == pytest.approx(Decimal("0.533333"), abs=Decimal("0.0001"))
        assert comp_b.metric_value == pytest.approx(Decimal("0.133333"), abs=Decimal("0.0001"))
        assert target.metric_value + comp_a.metric_value + comp_b.metric_value == pytest.approx(
            Decimal(1), abs=Decimal("0.0001")
        )

    def test_zero_mentions_with_denominator_returns_zero(self, golden):
        from app.geo_monitoring.services.metric_engine import aggregate_brand_metrics

        # 竞品B 分母 5、提及 1 → 改为 0 提及以验证零值路径
        golden.db.execute(
            select(ObservationBrand.id).where(
                ObservationBrand.is_mentioned.is_(True),
                ObservationBrand.run_brand_scope_id.in_(
                    select(RunBrandScope.id).where(
                        RunBrandScope.run_id == golden.run1.id,
                        RunBrandScope.configured_brand_id_snapshot == golden.comp_b.id,
                    )
                ),
            )
        )
        for row in (
            golden.db.query(ObservationBrand)
            .join(RunBrandScope, RunBrandScope.id == ObservationBrand.run_brand_scope_id)
            .filter(
                RunBrandScope.run_id == golden.run1.id,
                RunBrandScope.configured_brand_id_snapshot == golden.comp_b.id,
            )
            .all()
        ):
            row.is_mentioned = False
            row.mention_count = 0
            row.rank_no = None
        golden.db.commit()

        scope = golden.scope()
        aggregates = aggregate_brand_metrics(
            golden.db, scope, ["mention_rate"], ()
        )
        comp_b = _brand_agg(golden, aggregates, "mention_rate", golden.comp_b)
        assert comp_b.denominator == 5
        assert comp_b.metric_value == Decimal(0)
        assert comp_b.data_status != "unavailable"

    def test_active_competitor_without_samples_returns_null_row(self, golden):
        from app.geo_monitoring.models import Brand as BrandModel
        from app.geo_monitoring.services.metric_engine import aggregate_brand_metrics

        orphan = BrandModel(
            project_id=golden.project.id,
            brand_name="无样本竞品",
            brand_type="competitor",
            status="active",
        )
        golden.db.add(orphan)
        golden.db.commit()

        scope = golden.scope()
        aggregates = aggregate_brand_metrics(
            golden.db, scope, ["mention_rate", "average_rank", "share_of_voice"], ()
        )
        mention = _brand_agg(golden, aggregates, "mention_rate", orphan)
        assert mention.denominator is None or mention.denominator == 0
        assert mention.metric_value is None
        assert mention.data_status == "unavailable"
        average = _brand_agg(golden, aggregates, "average_rank", orphan)
        assert average.metric_value is None
        sov = _brand_agg(golden, aggregates, "share_of_voice", orphan)
        assert sov.metric_value is None
        # 不进入 SOV 归一化集合：其余品牌 SOV 仍归一到 1
        target = _brand_agg(golden, aggregates, "share_of_voice", golden.target)
        assert target.metric_value == pytest.approx(Decimal("0.333333"), abs=Decimal("0.0001"))

    def test_restored_competitor_reads_generation2_only(self, golden):
        from app.geo_monitoring.services.metric_engine import aggregate_brand_metrics

        # 竞品A 恢复为 generation 2；仅 run2 冻结 generation 2，run1 保留 generation 1
        golden.comp_a.activation_generation = 2
        run1_rbs_a = (
            golden.db.query(RunBrandScope)
            .filter(
                RunBrandScope.run_id == golden.run1.id,
                RunBrandScope.configured_brand_id_snapshot == golden.comp_a.id,
            )
            .one()
        )
        run1_rbs_a.activation_generation_snapshot = 1
        run2_rbs_a = (
            golden.db.query(RunBrandScope)
            .filter(
                RunBrandScope.run_id == golden.run2.id,
                RunBrandScope.configured_brand_id_snapshot == golden.comp_a.id,
            )
            .one()
        )
        run2_rbs_a.activation_generation_snapshot = 2
        golden.db.commit()

        scope = golden.scope()
        assert scope.brand_comparison_scope is not None
        gen_map = {
            member.brand_id: member.activation_generation
            for member in scope.brand_comparison_scope.competitors
        }
        assert gen_map[golden.comp_a.id] == 2

        aggregates = aggregate_brand_metrics(
            golden.db, scope, ["mention_rate"], ()
        )
        comp_a = _brand_agg(golden, aggregates, "mention_rate", golden.comp_a)
        # 只统计 generation 2 的 run2：分母 5，提及 4
        assert comp_a.denominator == 5
        assert comp_a.metric_value == Decimal(4) / Decimal(5)

    def test_by_day_recomputes_denominators(self, golden):
        from app.geo_monitoring.services.metric_engine import (
            aggregate_brand_metrics_by_day,
        )

        scope = golden.scope()
        by_day = aggregate_brand_metrics_by_day(
            golden.db, scope, ["mention_rate"]
        )
        days = sorted(by_day)
        assert len(days) == 2
        day1, day2 = days
        from app.geo_monitoring.services.brand_scope import configured_metric_key

        day1_target = by_day[day1][configured_metric_key(golden.target.id)]
        day2_target = by_day[day2][configured_metric_key(golden.target.id)]
        day1_a = by_day[day1][configured_metric_key(golden.comp_a.id)]
        day2_a = by_day[day2][configured_metric_key(golden.comp_a.id)]
        assert day1_target.denominator == 10
        assert day2_target.denominator == 20
        assert day1_a.denominator == 10
        # day2 无本代样本：保留行、分母 0、值 null
        assert day2_a.denominator in (None, 0)
        assert day2_a.metric_value is None


class TestDataStatusMatrix:
    def test_unavailable_incomplete_complete(self, golden):
        from app.geo_monitoring.services.metric_engine import aggregate_brand_metrics

        # 构造不完整：run2 的一条 Observation 品牌分析失败
        state = (
            golden.db.query(ObservationAnalysisState)
            .join(Observation, Observation.id == ObservationAnalysisState.observation_id)
            .filter(Observation.run_id == golden.run2.id)
            .first()
        )
        state.status = "failed"
        golden.db.commit()

        scope = golden.scope()
        aggregates = aggregate_brand_metrics(
            golden.db, scope, ["mention_rate"], ()
        )
        comp_a = _brand_agg(golden, aggregates, "mention_rate", golden.comp_a)
        target = _brand_agg(golden, aggregates, "mention_rate", golden.target)
        # comp_a 专属范围内存在分析缺口 → incomplete；target 范围同样含 run2 → incomplete
        assert comp_a.data_status == "incomplete"
        assert target.data_status == "incomplete"

        # 恢复成功状态后 complete
        state.status = "success"
        golden.db.commit()
        scope2 = golden.scope()
        aggregates2 = aggregate_brand_metrics(
            golden.db, scope2, ["mention_rate"], ()
        )
        assert (
            _brand_agg(golden, aggregates2, "mention_rate", golden.target).data_status
            == "complete"
        )
        assert (
            _brand_agg(golden, aggregates2, "mention_rate", golden.comp_b).data_status
            == "complete"
        )


class TestMetricVersions:
    def test_competitor_metric_codes_constant(self):
        from app.geo_monitoring.analysis.metric_registry import (
            COMPETITOR_METRIC_CODES,
        )

        assert set(COMPETITOR_METRIC_CODES) == set(_BRAND_METRIC_CODES)

    def test_metric_versions_and_calculation_version(self):
        from app.geo_monitoring.analysis.metric_registry import METRIC_DEFINITIONS
        from app.geo_monitoring.analysis.scopes import CALCULATION_VERSION
        from app.geo_monitoring.observation_models import (
            CURRENT_METRIC_VERSION as RUN_METRIC_VERSION,
        )

        assert CALCULATION_VERSION == 4
        assert RUN_METRIC_VERSION == 1
        for code in _BRAND_METRIC_CODES:
            assert METRIC_DEFINITIONS[code].metric_version == 2, code
        # 其他指标版本不变
        assert METRIC_DEFINITIONS["citation_rate"].metric_version == 1
        assert METRIC_DEFINITIONS["sentiment_neutral_rate"].metric_version == 1

    def test_metric_definition_fingerprint_stable_and_versioned(self):
        from app.geo_monitoring.analysis.metric_registry import (
            compute_metric_definition_fingerprint,
        )

        first = compute_metric_definition_fingerprint()
        assert first == compute_metric_definition_fingerprint()
        assert len(first) == 64

    def test_scope_meta_fingerprint_includes_metric_definition(self, golden):
        from app.geo_monitoring.analysis.metric_registry import (
            compute_metric_definition_fingerprint,
        )

        scope = golden.scope()
        assert (
            scope.metric_definition_fingerprint
            == compute_metric_definition_fingerprint()
        )

    def test_attach_without_scope_leaves_metric_fingerprint_none(self, golden):
        scope = resolve_observation_scope(
            golden.db,
            ObservationScopeRequest(project_id=golden.project.id),
        )
        assert scope.metric_definition_fingerprint is None
