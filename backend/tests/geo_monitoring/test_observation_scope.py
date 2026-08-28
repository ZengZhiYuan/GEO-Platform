"""Task 10: version cohort, ObservationScope, dual fingerprints."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import pytest

from app.core.exceptions import BusinessException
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
    ObservationAnalysisState,
)
from app.geo_monitoring.services.brand_sentiment import CURRENT_SENTIMENT_ANALYSIS_VERSION
from app.geo_monitoring.services.observation_scope import (
    ObservationScopeRequest,
    resolve_observation_scope,
)
from tests.geo_monitoring.observation_factories import ensure_fact_tables, init_segment_ids


@dataclass
class ScopeFactory:
    db: Any
    project: MonitorProject
    prompt_set: PromptSet
    prompts: list[Prompt]
    brands: list[Brand]
    platforms: list[AIPlatform]
    _run_seq: int = 0
    _running_observation: Observation | None = None
    _default_start: datetime = field(
        default_factory=lambda: datetime(2026, 7, 1, 0, 0, 0)
    )
    _default_end: datetime = field(
        default_factory=lambda: datetime(2026, 7, 31, 23, 59, 59)
    )

    def request(
        self,
        *,
        run_id: int | None = None,
        anchor_run_id: int | None = None,
        start_at: datetime | None = None,
        end_at: datetime | None = None,
        prompt_ids: list[int] | None = None,
        platform_codes: list[str] | None = None,
        brand_ids: list[int] | None = None,
        require_sentiment_compatible: bool = False,
        required_collection_source: str | None = None,
        latest_snapshot: bool = False,
        unbound: bool = False,
    ) -> ObservationScopeRequest:
        if unbound:
            resolved_start = None
            resolved_end = None
        else:
            resolved_start = (
                self._default_start
                if start_at is None and run_id is None
                else start_at
            )
            resolved_end = (
                self._default_end if end_at is None and run_id is None else end_at
            )
        return ObservationScopeRequest(
            project_id=self.project.id,
            run_id=run_id,
            anchor_run_id=anchor_run_id,
            start_at=resolved_start,
            end_at=resolved_end,
            prompt_ids=prompt_ids,
            platform_codes=platform_codes,
            brand_ids=brand_ids,
            require_sentiment_compatible=require_sentiment_compatible,
            required_collection_source=required_collection_source,
            latest_snapshot=latest_snapshot,
        )

    def eligible_run(
        self,
        *,
        metric_version: int = CURRENT_METRIC_VERSION,
        completed_at: datetime | None = None,
        prompt_set_version: str = "v1",
        target_scope_version: str = "tsv-v1",
        collection_source: str = "official",
        normalization_version: int = CURRENT_NORMALIZATION_VERSION,
        fact_schema_version: int | None = CURRENT_FACT_SCHEMA_VERSION,
        fact_integrity_status: str | None = "passed",
        status: str = "completed",
        analysis_status: str = "completed",
        sentiment_analysis_version: int | None = None,
        run_no: str | None = None,
    ) -> MonitorRun:
        self._run_seq += 1
        stamp = completed_at or datetime(2026, 7, 10, 10, self._run_seq, 0)
        run = MonitorRun(
            run_no=run_no or f"SCOPE-{self._run_seq}",
            project_id=self.project.id,
            prompt_set_id=self.prompt_set.id,
            prompt_set_version=prompt_set_version,
            target_scope_version=target_scope_version,
            collection_source=collection_source,
            normalization_version=normalization_version,
            metric_version=metric_version,
            fact_schema_version=fact_schema_version,
            fact_integrity_status=fact_integrity_status,
            platform_codes=[p.platform_code for p in self.platforms],
            status=status,
            collection_status="completed",
            analysis_status=analysis_status,
            completed_at=stamp,
            finished_at=stamp,
            total_tasks=1,
            expected_query_count=1,
            succeeded_tasks=1,
            valid_answer_count=1,
        )
        self.db.add(run)
        self.db.flush()
        if sentiment_analysis_version is not None:
            self._attach_sentiment_version(run, sentiment_analysis_version)
        return run

    def eligible_runs(self, *, count: int, metric_version: int = CURRENT_METRIC_VERSION) -> list[MonitorRun]:
        return [
            self.eligible_run(
                metric_version=metric_version,
                completed_at=datetime(2026, 7, 10, 10, index, 0),
            )
            for index in range(1, count + 1)
        ]

    def running_run_with_successful_observation(
        self, *, metric_version: int = CURRENT_METRIC_VERSION
    ) -> MonitorRun:
        self._run_seq += 1
        run = MonitorRun(
            run_no=f"RUNNING-{self._run_seq}",
            project_id=self.project.id,
            prompt_set_id=self.prompt_set.id,
            prompt_set_version="v1",
            target_scope_version="tsv-v1",
            collection_source="official",
            normalization_version=CURRENT_NORMALIZATION_VERSION,
            metric_version=metric_version,
            fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
            fact_integrity_status="pending",
            platform_codes=[self.platforms[0].platform_code],
            status="analyzing",
            collection_status="completed",
            analysis_status="running",
            completed_at=datetime(2026, 7, 10, 12, 0, 0),
            finished_at=None,
            total_tasks=1,
            expected_query_count=1,
            succeeded_tasks=1,
            valid_answer_count=1,
        )
        self.db.add(run)
        self.db.flush()
        obs = Observation(
            id=next_segment_id(),
            project_id=self.project.id,
            run_id=run.id,
            prompt_id=self.prompts[0].id,
            platform_code=self.platforms[0].platform_code,
            status="success",
            is_valid=True,
            contains_brand=False,
            raw_text="running answer v1",
            normalized_text="running answer v1",
        )
        self.db.add(obs)
        self.db.flush()
        self._running_observation = obs
        return run

    def update_running_observation_text(self, text: str = "running answer mutated") -> None:
        assert self._running_observation is not None
        self._running_observation.raw_text = text
        self._running_observation.normalized_text = text
        self.db.flush()

    def _attach_sentiment_version(self, run: MonitorRun, version: int) -> None:
        from app.geo_monitoring.observation_models import ObservationBrand

        obs = Observation(
            id=next_segment_id(),
            project_id=self.project.id,
            run_id=run.id,
            prompt_id=self.prompts[0].id,
            platform_code=self.platforms[0].platform_code,
            status="success",
            is_valid=True,
            contains_brand=True,
            raw_text="sentiment probe",
            normalized_text="sentiment probe",
        )
        self.db.add(obs)
        self.db.flush()
        brand_row_id = next_segment_id()
        self.db.add(
            ObservationBrand(
                id=brand_row_id,
                observation_id=obs.id,
                run_brand_scope_id=next_segment_id(),
                is_mentioned=True,
                mention_count=1,
                first_position=0,
                rank_no=1,
                sentiment_label="neutral",
            )
        )
        self.db.flush()
        self.db.add(
            ObservationAnalysisState(
                id=next_segment_id(),
                observation_id=obs.id,
                observation_brand_id=brand_row_id,
                analyzer_code="sentiment",
                status="success",
                analysis_version=version,
            )
        )
        self.db.flush()


@pytest.fixture
def scope_factory(db, session_factory):
    ensure_fact_tables(db)
    init_segment_ids(session_factory)
    project = MonitorProject(
        project_name="observation-scope",
        status="active",
        timezone="Asia/Shanghai",
    )
    db.add(project)
    db.flush()
    prompt_set = PromptSet(
        project_id=project.id,
        set_name="scope-set",
        version_no="v1",
        status="active",
        prompt_count=2,
    )
    db.add(prompt_set)
    db.flush()
    prompts = [
        Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code="p1",
            prompt_text="文旅推荐",
            contains_brand=False,
            enabled=True,
            sort_order=1,
        ),
        Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code="p2",
            prompt_text="杭州宋城怎么样",
            contains_brand=True,
            enabled=True,
            sort_order=2,
        ),
    ]
    db.add_all(prompts)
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
    platform = AIPlatform(
        platform_code="qwen",
        platform_name="通义",
        adapter_type="openai_compatible",
        enabled=True,
    )
    other_platform = AIPlatform(
        platform_code="doubao",
        platform_name="豆包",
        adapter_type="openai_compatible",
        enabled=True,
    )
    db.add_all([platform, other_platform])
    db.flush()
    factory = ScopeFactory(
        db=db,
        project=project,
        prompt_set=prompt_set,
        prompts=prompts,
        brands=[target, competitor],
        platforms=[platform, other_platform],
    )
    yield factory
    from app.core.id_generator_runtime import shutdown_id_generator

    shutdown_id_generator()


def test_history_uses_all_compatible_runs_and_reports_incompatible(scope_factory):
    scope_factory.eligible_run(
        metric_version=2,
        completed_at=datetime(2026, 7, 1, 10, 0, 0),
    )
    compatible = scope_factory.eligible_runs(count=3, metric_version=1)
    scope_factory.running_run_with_successful_observation(metric_version=1)
    scope_factory.db.commit()

    scope = resolve_observation_scope(scope_factory.db, scope_factory.request())
    assert scope.eligible.run_ids == tuple(run.id for run in compatible)
    assert scope.eligible.exclusions.incompatible == 1
    assert scope.eligible.exclusions.in_progress == 1


def test_running_observation_content_does_not_change_data_fingerprint(scope_factory):
    scope_factory.eligible_run(metric_version=1)
    scope_factory.running_run_with_successful_observation(metric_version=1)
    scope_factory.db.commit()

    first = resolve_observation_scope(scope_factory.db, scope_factory.request())
    scope_factory.update_running_observation_text()
    scope_factory.db.commit()
    second = resolve_observation_scope(scope_factory.db, scope_factory.request())
    assert first.data_fingerprint == second.data_fingerprint
    assert first.eligible.scope_meta_fingerprint == second.eligible.scope_meta_fingerprint


def test_explicit_unready_run_returns_40910(scope_factory):
    running = scope_factory.running_run_with_successful_observation()
    scope_factory.db.commit()

    with pytest.raises(BusinessException) as exc_info:
        resolve_observation_scope(
            scope_factory.db,
            scope_factory.request(run_id=running.id, start_at=None, end_at=None),
        )
    assert exc_info.value.code == 40910


def test_time_range_uses_latest_candidate_as_anchor(scope_factory):
    older = scope_factory.eligible_run(
        metric_version=1,
        completed_at=datetime(2026, 7, 5, 10, 0, 0),
    )
    newer = scope_factory.eligible_run(
        metric_version=2,
        completed_at=datetime(2026, 7, 20, 10, 0, 0),
        prompt_set_version="v2",
        target_scope_version="tsv-v2",
    )
    scope_factory.db.commit()

    scope = resolve_observation_scope(scope_factory.db, scope_factory.request())
    assert scope.eligible.anchor_run_id == newer.id
    assert scope.eligible.run_ids == (newer.id,)
    assert older.id not in scope.eligible.run_ids
    assert scope.eligible.exclusions.incompatible == 1


def test_explicit_anchor_run_id_selects_cohort(scope_factory):
    v1_a = scope_factory.eligible_run(
        metric_version=1,
        completed_at=datetime(2026, 7, 5, 10, 0, 0),
    )
    v1_b = scope_factory.eligible_run(
        metric_version=1,
        completed_at=datetime(2026, 7, 6, 10, 0, 0),
    )
    v2 = scope_factory.eligible_run(
        metric_version=2,
        completed_at=datetime(2026, 7, 20, 10, 0, 0),
    )
    scope_factory.db.commit()

    scope = resolve_observation_scope(
        scope_factory.db,
        scope_factory.request(anchor_run_id=v1_a.id),
    )
    assert scope.eligible.anchor_run_id == v1_a.id
    assert scope.eligible.run_ids == (v1_a.id, v1_b.id)
    assert v2.id not in scope.eligible.run_ids
    assert scope.eligible.exclusions.incompatible == 1


def test_same_day_all_compatible_runs_included(scope_factory):
    day = datetime(2026, 7, 15, 0, 0, 0)
    runs = [
        scope_factory.eligible_run(
            metric_version=1,
            # SQLite fixture 按 UTC 存储，对应同一上海自然日的 08/12/18 点。
            completed_at=datetime(2026, 7, 15, hour, 0, 0),
        )
        for hour in (0, 4, 10)
    ]
    scope_factory.db.commit()

    scope = resolve_observation_scope(
        scope_factory.db,
        scope_factory.request(
            start_at=day,
            end_at=datetime(2026, 7, 15, 23, 59, 59),
        ),
    )
    assert scope.eligible.run_ids == tuple(run.id for run in runs)


def test_null_version_integrity_failed_and_terminal_failures_excluded(scope_factory):
    good = scope_factory.eligible_run(metric_version=1)
    scope_factory.eligible_run(
        metric_version=1,
        fact_schema_version=None,
        fact_integrity_status=None,
        completed_at=datetime(2026, 7, 11, 10, 0, 0),
        run_no="NULL-VER",
    )
    scope_factory.eligible_run(
        metric_version=1,
        fact_integrity_status="failed",
        completed_at=datetime(2026, 7, 12, 10, 0, 0),
        run_no="INT-FAIL",
    )
    scope_factory.eligible_run(
        metric_version=1,
        status="failed",
        analysis_status="failed",
        fact_integrity_status="passed",
        completed_at=datetime(2026, 7, 13, 10, 0, 0),
        run_no="FAILED",
    )
    scope_factory.eligible_run(
        metric_version=1,
        status="cancelled",
        analysis_status="failed",
        fact_integrity_status="passed",
        completed_at=datetime(2026, 7, 14, 10, 0, 0),
        run_no="CANCELLED",
    )
    scope_factory.db.commit()

    scope = resolve_observation_scope(scope_factory.db, scope_factory.request())
    assert scope.eligible.run_ids == (good.id,)
    assert scope.eligible.exclusions.integrity_failed == 1


def test_prompt_platform_brand_filters_belong_to_project(scope_factory):
    run = scope_factory.eligible_run(metric_version=1)
    scope_factory.db.commit()
    own_prompt = scope_factory.prompts[0].id
    own_brand = scope_factory.brands[0].id

    scope = resolve_observation_scope(
        scope_factory.db,
        scope_factory.request(
            prompt_ids=[own_prompt],
            platform_codes=["qwen"],
            brand_ids=[own_brand],
        ),
    )
    assert scope.prompt_ids == (own_prompt,)
    assert scope.platform_codes == ("qwen",)
    assert scope.configured_brand_ids == (own_brand,)
    assert scope.eligible.run_ids == (run.id,)


def test_empty_filter_lists_do_not_fallback_to_all(scope_factory):
    scope_factory.eligible_run(metric_version=1)
    scope_factory.db.commit()

    scope = resolve_observation_scope(
        scope_factory.db,
        scope_factory.request(prompt_ids=[], platform_codes=[], brand_ids=[]),
    )
    assert scope.prompt_ids == ()
    assert scope.platform_codes == ()
    assert scope.configured_brand_ids == ()


def test_sentiment_version_incompatible_excluded(scope_factory):
    scope_factory.eligible_run(
        metric_version=1,
        sentiment_analysis_version=CURRENT_SENTIMENT_ANALYSIS_VERSION + 1,
        completed_at=datetime(2026, 7, 9, 10, 0, 0),
    )
    compatible = scope_factory.eligible_run(
        metric_version=1,
        sentiment_analysis_version=CURRENT_SENTIMENT_ANALYSIS_VERSION,
        completed_at=datetime(2026, 7, 11, 10, 0, 0),
    )
    scope_factory.db.commit()

    scope = resolve_observation_scope(
        scope_factory.db,
        scope_factory.request(require_sentiment_compatible=True),
    )
    assert scope.eligible.run_ids == (compatible.id,)
    assert scope.eligible.exclusions.incompatible == 1
    assert scope.eligible.versions is not None
    assert (
        scope.eligible.versions.sentiment_analysis_version
        == CURRENT_SENTIMENT_ANALYSIS_VERSION
    )


def test_latest_without_bounds_requires_current_schema(scope_factory):
    current = scope_factory.eligible_run(
        metric_version=1,
        fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
        completed_at=datetime(2026, 7, 10, 10, 0, 0),
    )
    scope_factory.eligible_run(
        metric_version=1,
        fact_schema_version=CURRENT_FACT_SCHEMA_VERSION + 1,
        completed_at=datetime(2026, 7, 20, 10, 0, 0),
        run_no="FUTURE-SCHEMA",
    )
    scope_factory.db.commit()

    scope = resolve_observation_scope(
        scope_factory.db,
        scope_factory.request(unbound=True, latest_snapshot=True),
    )
    assert scope.eligible.anchor_run_id == current.id
    assert scope.eligible.run_ids == (current.id,)


# ---------- Task 4：目标品牌兼容版本轴与品牌比较范围 ----------


def test_competitor_change_does_not_split_cohort(scope_factory):
    """竞品变化不再切断 cohort：旧 brand_scope_version 残留不同的 Run 同算。

    模拟竞品增删改前后的两个 Run：prompt/target/采集/归一化/指标版本完全一致，
    仅有历史遗留的 brand_scope_version 差异（新代码不再写该字段）。
    """
    before = scope_factory.eligible_run(
        metric_version=CURRENT_METRIC_VERSION,
        completed_at=datetime(2026, 7, 5, 10, 0, 0),
    )
    before._legacy_bs = "bs-old"
    after = scope_factory.eligible_run(
        metric_version=CURRENT_METRIC_VERSION,
        completed_at=datetime(2026, 7, 6, 10, 0, 0),
    )
    after._legacy_bs = "bs-new"
    scope_factory.db.commit()

    scope = resolve_observation_scope(scope_factory.db, scope_factory.request())
    assert scope.eligible.run_ids == (before.id, after.id)
    assert scope.eligible.exclusions.incompatible == 0


def test_target_scope_version_change_splits_cohort(scope_factory):
    older = scope_factory.eligible_run(
        metric_version=CURRENT_METRIC_VERSION,
        target_scope_version="tsv-a",
        completed_at=datetime(2026, 7, 5, 10, 0, 0),
    )
    newer = scope_factory.eligible_run(
        metric_version=CURRENT_METRIC_VERSION,
        target_scope_version="tsv-b",
        completed_at=datetime(2026, 7, 6, 10, 0, 0),
    )
    scope_factory.db.commit()

    scope = resolve_observation_scope(scope_factory.db, scope_factory.request())
    assert scope.eligible.anchor_run_id == newer.id
    assert scope.eligible.run_ids == (newer.id,)
    assert scope.eligible.exclusions.incompatible == 1
    assert scope.eligible.versions.target_scope_version == "tsv-b"


def test_data_scope_payload_reports_target_scope_version(scope_factory):
    from app.geo_monitoring.services.observation_scope import (
        observation_scope_payload,
    )

    scope_factory.eligible_run()
    scope_factory.db.commit()

    scope = resolve_observation_scope(scope_factory.db, scope_factory.request())
    payload = observation_scope_payload(
        scope, mode="compatible_cohort", timezone="Asia/Shanghai"
    )
    assert "target_scope_version" in payload
    assert "brand_scope_version" not in payload
    assert payload["target_scope_version"] == "tsv-v1"


def test_attach_brand_comparison_scope_resolves_current(scope_factory):
    from app.geo_monitoring.services.observation_scope import (
        attach_brand_comparison_scope,
    )

    target, competitor = scope_factory.brands[0], scope_factory.brands[1]
    scope_factory.eligible_run()
    scope_factory.db.commit()

    scope = resolve_observation_scope(scope_factory.db, scope_factory.request())
    assert scope.brand_comparison_scope is None

    attached = attach_brand_comparison_scope(scope_factory.db, scope)
    assert attached.brand_comparison_scope is not None
    assert attached.brand_comparison_scope.target.brand_id == target.id
    assert [
        member.brand_id for member in attached.brand_comparison_scope.competitors
    ] == [competitor.id]
    # 附加范围参与 scope_meta_fingerprint
    assert attached.scope_meta_fingerprint != scope.eligible.scope_meta_fingerprint


def test_attach_brand_comparison_scope_accepts_frozen(scope_factory):
    from app.geo_monitoring.services.brand_scope import BrandScopeMember, build_brand_comparison_scope
    from app.geo_monitoring.services.observation_scope import (
        attach_brand_comparison_scope,
    )

    scope_factory.eligible_run()
    scope_factory.db.commit()

    frozen = build_brand_comparison_scope(
        target=BrandScopeMember(
            brand_id=1, activation_generation=1, display_name="冻结目标", brand_role="target"
        ),
        competitors=(
            BrandScopeMember(
                brand_id=2,
                activation_generation=3,
                display_name="冻结竞品",
                brand_role="competitor",
            ),
        ),
    )
    scope = resolve_observation_scope(scope_factory.db, scope_factory.request())
    attached = attach_brand_comparison_scope(
        scope_factory.db, scope, frozen_scope=frozen
    )
    assert attached.brand_comparison_scope == frozen
    assert attached.brand_comparison_scope.competitors[0].activation_generation == 3


def test_scope_meta_fingerprint_combines_brand_and_metric_fingerprints(scope_factory):
    from app.geo_monitoring.services.brand_scope import BrandScopeMember, build_brand_comparison_scope
    from app.geo_monitoring.services.observation_scope import (
        attach_brand_comparison_scope,
    )

    scope_factory.eligible_run()
    scope_factory.db.commit()
    scope = resolve_observation_scope(scope_factory.db, scope_factory.request())

    frozen_a = build_brand_comparison_scope(
        target=BrandScopeMember(
            brand_id=1, activation_generation=1, display_name="目标", brand_role="target"
        ),
        competitors=(),
    )
    frozen_b = build_brand_comparison_scope(
        target=BrandScopeMember(
            brand_id=1, activation_generation=1, display_name="目标", brand_role="target"
        ),
        competitors=(
            BrandScopeMember(
                brand_id=9,
                activation_generation=1,
                display_name="另一个竞品集合",
                brand_role="competitor",
            ),
        ),
    )
    attached_a = attach_brand_comparison_scope(
        scope_factory.db, scope, frozen_scope=frozen_a
    )
    attached_b = attach_brand_comparison_scope(
        scope_factory.db, scope, frozen_scope=frozen_b
    )
    # 公共 cohort 相同，仅品牌比较范围不同 → meta 指纹不同
    assert attached_a.eligible.run_ids == attached_b.eligible.run_ids
    assert attached_a.scope_meta_fingerprint != attached_b.scope_meta_fingerprint
    # 同一 frozen 范围重复附加 → 稳定
    attached_a2 = attach_brand_comparison_scope(
        scope_factory.db, scope, frozen_scope=frozen_a
    )
    assert attached_a2.scope_meta_fingerprint == attached_a.scope_meta_fingerprint


def test_sub_scope_construction_preserves_attached_fields(scope_factory):
    """手工构造平台/日期/Prompt 子 scope 必须复制品牌范围与指标指纹字段。"""
    import dataclasses

    from app.geo_monitoring.services.observation_scope import (
        attach_brand_comparison_scope,
    )

    scope_factory.eligible_run()
    scope_factory.db.commit()
    scope = resolve_observation_scope(scope_factory.db, scope_factory.request())
    attached = attach_brand_comparison_scope(scope_factory.db, scope)

    sub = dataclasses.replace(attached, platform_codes=("qwen",))
    assert sub.brand_comparison_scope == attached.brand_comparison_scope
    assert sub.metric_definition_fingerprint == attached.metric_definition_fingerprint
    assert sub.scope_meta_fingerprint == attached.scope_meta_fingerprint
