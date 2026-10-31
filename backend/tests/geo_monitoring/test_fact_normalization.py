"""Task 7：Observation 品牌 / 排名 / 引用事实归一化。"""

from __future__ import annotations

from dataclasses import dataclass

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.core.id_generator_runtime import next_segment_id, shutdown_id_generator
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
    CURRENT_NORMALIZATION_VERSION,
    BrandIdentity,
    BrandIdentityAlias,
    Observation,
    ObservationAnalysisState,
    ObservationBrand,
    ObservationCitation,
    RunBrandScope,
)
from app.geo_monitoring.repositories import brand_facts as brand_facts_repo
from app.geo_monitoring.services import fact_normalization
from tests.geo_monitoring.observation_factories import (
    ensure_fact_tables,
    init_segment_ids,
)


@dataclass
class _NormalizedBrandFact:
    rank_no: int | None
    run_brand_scope: RunBrandScope
    row: ObservationBrand


class FactHarness:
    """构造本地 / Provider 等价 Observation，并调用归一化写入。"""

    def __init__(
        self,
        db: Session,
        session_factory: sessionmaker[Session],
        *,
        project: MonitorProject,
        run: MonitorRun,
        prompt: Prompt,
        target: Brand,
        competitor: Brand,
        scopes_by_brand_id: dict[int, RunBrandScope],
    ) -> None:
        self.db = db
        self.session_factory = session_factory
        self.project = project
        self.run = run
        self.prompt = prompt
        self.target = target
        self.competitor = competitor
        self.scopes_by_brand_id = scopes_by_brand_id
        self._obs_seq = 0

    def _new_observation(
        self,
        *,
        text: str,
        collection_source: str = "official",
        raw_response_json: dict | None = None,
        platform_code: str | None = None,
    ) -> Observation:
        self._obs_seq += 1
        self.run.collection_source = collection_source
        observation = Observation(
            id=next_segment_id(),
            project_id=self.project.id,
            run_id=self.run.id,
            prompt_id=self.prompt.id,
            platform_code=platform_code or f"norm_p{self._obs_seq}",
            status="success",
            is_valid=True,
            contains_brand=False,
            raw_text=text,
            normalized_text=text,
            raw_response_json=raw_response_json,
            normalization_version=CURRENT_NORMALIZATION_VERSION,
        )
        self.db.add(observation)
        self.db.flush()
        return observation

    def normalize_local(self, *, rank: int = 2) -> _NormalizedBrandFact:
        """构造 first_position 相对排名为 ``rank`` 的本地回答并归一化。"""
        if rank < 1:
            raise ValueError("rank must be >= 1")
        # 竞品先出现，目标品牌排到第 2（默认）；rank=1 时目标先出现。
        if rank == 1:
            text = f"{self.target.brand_name} 很好，{self.competitor.brand_name} 其次。"
        elif rank == 2:
            text = f"{self.competitor.brand_name} 领先，随后是 {self.target.brand_name}。"
        else:
            raise ValueError("harness only supports rank 1 or 2 for local")
        observation = self._new_observation(text=text, collection_source="official")
        rows = fact_normalization.normalize_observation_brand_facts(
            self.db,
            observation,
            collection_source="official",
            analysis_version=CURRENT_NORMALIZATION_VERSION,
        )
        self.db.flush()
        target_scope = self.scopes_by_brand_id[self.target.id]
        row = next(r for r in rows if r.run_brand_scope_id == target_scope.id)
        return _NormalizedBrandFact(
            rank_no=row.rank_no,
            run_brand_scope=target_scope,
            row=row,
        )

    def normalize_provider(self, *, effective_rank: int = 2) -> _NormalizedBrandFact:
        """构造 provider allRankings 有效排名并归一化。"""
        text = f"{self.target.brand_name} 与 {self.competitor.brand_name} 都有提及。"
        raw = {
            "result": {
                "data": {
                    "mentionPosition": effective_rank,
                    "allRankings": [
                        {"name": self.target.brand_name, "rank": effective_rank},
                        {"name": self.competitor.brand_name, "rank": 1},
                    ],
                    "competitorRankings": [],
                }
            }
        }
        observation = self._new_observation(
            text=text,
            collection_source="molizhishu",
            raw_response_json=raw,
        )
        rows = fact_normalization.normalize_observation_brand_facts(
            self.db,
            observation,
            collection_source="molizhishu",
            analysis_version=CURRENT_NORMALIZATION_VERSION,
        )
        self.db.flush()
        target_scope = self.scopes_by_brand_id[self.target.id]
        row = next(r for r in rows if r.run_brand_scope_id == target_scope.id)
        return _NormalizedBrandFact(
            rank_no=row.rank_no,
            run_brand_scope=target_scope,
            row=row,
        )


@pytest.fixture
def facts(db, session_factory) -> FactHarness:
    ensure_fact_tables(db)
    init_segment_ids(session_factory)

    project = MonitorProject(project_name="事实归一化", status="active")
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
    db.add(
        BrandAlias(
            brand_id=target.id,
            alias_name="Songcheng",
            match_mode="contains",
            enabled=True,
        )
    )

    prompt_set = PromptSet(
        project_id=project.id,
        set_name="norm",
        version_no="v1",
        status="active",
        prompt_count=1,
    )
    db.add(prompt_set)
    db.flush()
    prompt = Prompt(
        prompt_set_id=prompt_set.id,
        prompt_code="n1",
        prompt_text="文旅推荐",
        contains_brand=False,
        enabled=True,
        sort_order=0,
    )
    db.add(prompt)
    db.add(
        AIPlatform(
            platform_code="norm_base",
            platform_name="归一化平台",
            model_name="norm-model",
            enabled=True,
        )
    )
    db.flush()

    run = MonitorRun(
        run_no="RUN-FACT-NORM",
        project_id=project.id,
        prompt_set_id=prompt_set.id,
        prompt_set_version="v1",
        platform_codes=["norm_base"],
        total_tasks=1,
        expected_query_count=1,
        status="analyzing",
        collection_status="completed",
        collection_source="official",
        fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
        normalization_version=CURRENT_NORMALIZATION_VERSION,
        metric_version=1,
        fact_integrity_status="pending",
    )
    db.add(run)
    db.flush()
    scopes = brand_facts_repo.freeze_run_brand_scope(db, run)
    db.commit()

    scopes_by_brand_id = {
        scope.configured_brand_id_snapshot: scope
        for scope in scopes
        if scope.configured_brand_id_snapshot is not None
    }
    try:
        yield FactHarness(
            db,
            session_factory,
            project=project,
            run=run,
            prompt=prompt,
            target=target,
            competitor=competitor,
            scopes_by_brand_id=scopes_by_brand_id,
        )
    finally:
        shutdown_id_generator()


def test_equivalent_local_and_provider_answers_produce_same_canonical_rank(facts):
    local = facts.normalize_local(rank=2)
    provider = facts.normalize_provider(effective_rank=2)
    assert local.rank_no == provider.rank_no == 2
    assert (
        local.run_brand_scope.brand_identity_id
        == provider.run_brand_scope.brand_identity_id
    )


def test_provider_aliases_merge_into_same_identity(facts):
    raw = {
        "result": {
            "data": {
                "allRankings": [
                    {"name": "宋城千古情", "rank": 3},
                    {"name": "Songcheng", "rank": 5},
                    {"name": "杭州宋城", "rank": 2},
                ],
                "competitorRankings": [],
            }
        }
    }
    observation = facts._new_observation(
        text="杭州宋城 宋城千古情 Songcheng",
        collection_source="molizhishu",
        raw_response_json=raw,
    )
    rows = fact_normalization.normalize_observation_brand_facts(
        facts.db,
        observation,
        collection_source="molizhishu",
        analysis_version=CURRENT_NORMALIZATION_VERSION,
    )
    facts.db.flush()
    target_scope = facts.scopes_by_brand_id[facts.target.id]
    matching = [r for r in rows if r.run_brand_scope_id == target_scope.id]
    assert len(matching) == 1
    assert matching[0].rank_no == 2  # 最优有效排名
    assert matching[0].is_mentioned is True


def test_brand_identity_unique_project_version_canonical_key(facts):
    identity = facts.db.execute(
        select(BrandIdentity).where(
            BrandIdentity.project_id == facts.project.id,
            BrandIdentity.normalization_version == CURRENT_NORMALIZATION_VERSION,
            BrandIdentity.canonical_key.isnot(None),
        )
    ).scalars().first()
    assert identity is not None
    facts.db.add(
        BrandIdentity(
            id=next_segment_id(),
            project_id=identity.project_id,
            configured_brand_id=None,
            canonical_key=identity.canonical_key,
            display_name="dup",
            identity_type="provider_only",
            normalization_version=identity.normalization_version,
        )
    )
    with pytest.raises(IntegrityError):
        facts.db.flush()
    facts.db.rollback()


def test_provider_only_identity_created_when_unconfigured(facts):
    raw = {
        "result": {
            "data": {
                "allRankings": [
                    {"name": "未知乐园X", "rank": 4},
                    {"name": facts.target.brand_name, "rank": 1},
                ],
                "competitorRankings": [],
            }
        }
    }
    observation = facts._new_observation(
        text="提到了未知乐园X",
        collection_source="molizhishu",
        raw_response_json=raw,
    )
    rows = fact_normalization.normalize_observation_brand_facts(
        facts.db,
        observation,
        collection_source="molizhishu",
        analysis_version=CURRENT_NORMALIZATION_VERSION,
    )
    facts.db.flush()
    provider_only_scopes = [
        scope
        for scope in brand_facts_repo.list_run_brand_scopes(facts.db, facts.run.id)
        if scope.brand_role == "provider_only"
    ]
    assert len(provider_only_scopes) == 1
    scope = provider_only_scopes[0]
    identity = facts.db.get(BrandIdentity, scope.brand_identity_id)
    assert identity is not None
    assert identity.identity_type == "provider_only"
    assert identity.configured_brand_id is None
    matched = next(r for r in rows if r.run_brand_scope_id == scope.id)
    assert matched.rank_no == 4
    assert matched.is_mentioned is True


def test_freeze_dedupes_cross_brand_alias_key_collision(facts):
    """P0：项目内两个品牌别名归一化撞键（竞品别名 == 目标本名）时，
    freeze 不得触发项目级唯一约束冲突；撞键别名只保留一份且本名优先。"""
    db = facts.db
    project = MonitorProject(project_name="别名撞键", status="active")
    db.add(project)
    db.flush()
    target = Brand(
        project_id=project.id,
        brand_name="方特",
        brand_type="target",
        status="active",
    )
    competitor = Brand(
        project_id=project.id,
        brand_name="竞品文旅",
        brand_type="competitor",
        status="active",
    )
    db.add_all([target, competitor])
    db.flush()
    db.add(
        BrandAlias(
            brand_id=competitor.id,
            alias_name="方特",
            match_mode="contains",
            enabled=True,
        )
    )
    db.flush()
    run = MonitorRun(
        run_no="RUN-ALIAS-COLLIDE",
        project_id=project.id,
        prompt_set_id=facts.prompt.prompt_set_id,
        prompt_set_version="v1",
        platform_codes=["norm_base"],
        total_tasks=1,
        expected_query_count=1,
        status="analyzing",
        collection_status="completed",
        collection_source="official",
        fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
        normalization_version=CURRENT_NORMALIZATION_VERSION,
        metric_version=1,
        fact_integrity_status="pending",
    )
    db.add(run)
    db.flush()

    scopes = brand_facts_repo.freeze_run_brand_scope(db, run)
    db.flush()

    assert len(scopes) == 2
    alias_keys = {
        (row.normalized_alias_key, row.alias_source, row.raw_name)
        for row in db.execute(
            select(BrandIdentityAlias).where(
                BrandIdentityAlias.project_id == project.id
            )
        ).scalars()
    }
    # 撞键别名只有一份：品牌本名（canonical）优先占位，竞品同名配置别名被跳过
    assert alias_keys == {
        ("方特", "canonical", "方特"),
        ("竞品文旅", "canonical", "竞品文旅"),
    }


def test_provider_only_identity_skips_taken_alias_key(facts):
    """P0：provider-only 品牌名与既有配置别名归一化撞键（夹具中目标品牌
    「杭州宋城」已冻结别名「宋城千古情」）时，不得触发项目级唯一约束冲突；
    撞键别名跳过，键保持归属配置 identity。"""
    db = facts.db
    scope = brand_facts_repo.ensure_provider_only_run_brand_scope(
        db,
        facts.run,
        display_name="宋城千古情",
        normalization_version=CURRENT_NORMALIZATION_VERSION,
    )
    db.flush()
    target_identity_id = facts.scopes_by_brand_id[facts.target.id].brand_identity_id
    assert scope.brand_identity_id != target_identity_id
    alias_rows = db.execute(
        select(BrandIdentityAlias).where(
            BrandIdentityAlias.project_id == facts.project.id,
            BrandIdentityAlias.normalized_alias_key == "宋城千古情",
        )
    ).scalars().all()
    # 键只有一份，且仍归属配置 identity（目标品牌）
    assert len(alias_rows) == 1
    assert alias_rows[0].brand_identity_id == target_identity_id


def test_unmentioned_configured_brands_get_zero_facts(facts):
    observation = facts._new_observation(
        text="今天天气不错，没有品牌。",
        collection_source="official",
    )
    rows = fact_normalization.normalize_observation_brand_facts(
        facts.db,
        observation,
        collection_source="official",
        analysis_version=CURRENT_NORMALIZATION_VERSION,
    )
    facts.db.flush()
    assert len(rows) == 2  # target + competitor
    assert all(r.is_mentioned is False for r in rows)
    assert all(r.mention_count == 0 for r in rows)
    assert all(r.rank_no is None for r in rows)
    stored = facts.db.execute(
        select(ObservationBrand).where(
            ObservationBrand.observation_id == observation.id
        )
    ).scalars().all()
    assert len(stored) == 2


def test_duplicate_provider_aliases_take_best_rank(facts):
    raw = {
        "result": {
            "data": {
                "allRankings": [
                    {"name": "宋城千古情", "rank": 7},
                    {"name": "杭州宋城", "rank": 2},
                ],
                "competitorRankings": [
                    {"name": "Songcheng", "rank": 3},
                ],
            }
        }
    }
    observation = facts._new_observation(
        text="杭州宋城",
        collection_source="molizhishu",
        raw_response_json=raw,
    )
    rows = fact_normalization.normalize_observation_brand_facts(
        facts.db,
        observation,
        collection_source="molizhishu",
        analysis_version=CURRENT_NORMALIZATION_VERSION,
    )
    facts.db.flush()
    target_scope = facts.scopes_by_brand_id[facts.target.id]
    row = next(r for r in rows if r.run_brand_scope_id == target_scope.id)
    assert row.rank_no == 2


def test_citation_url_domain_source_type_frozen(facts):
    observation = facts._new_observation(text="引用测试")
    classified = [
        fact_normalization.ClassifiedCitation(
            citation_no=1,
            title="官方站",
            url="https://Example.COM/Path?q=1#frag",
            domain="Example.COM",
            normalized_url="https://example.com/Path?q=1",
            normalized_domain="example.com",
            source_type="enterprise_official",
            site_name="Example",
            is_citation=True,
        )
    ]
    fact_normalization.normalize_observation_citations(
        facts.db,
        observation,
        classified,
        classifier_version=1,
    )
    facts.db.flush()
    row = facts.db.execute(
        select(ObservationCitation).where(
            ObservationCitation.observation_id == observation.id
        )
    ).scalar_one()
    assert row.normalized_url == "https://example.com/Path?q=1"
    assert row.normalized_domain == "example.com"
    assert row.source_type == "enterprise_official"
    assert row.classifier_version == 1

    # 整体替换：再次写入应替换而非累加
    fact_normalization.normalize_observation_citations(
        facts.db,
        observation,
        [
            fact_normalization.ClassifiedCitation(
                citation_no=1,
                title="新闻",
                url="https://news.example.com/a",
                domain="news.example.com",
                normalized_url="https://news.example.com/a",
                normalized_domain="news.example.com",
                source_type="news_media",
                is_citation=True,
            )
        ],
        classifier_version=1,
    )
    facts.db.flush()
    rows = facts.db.execute(
        select(ObservationCitation).where(
            ObservationCitation.observation_id == observation.id
        )
    ).scalars().all()
    assert len(rows) == 1
    assert rows[0].source_type == "news_media"


def test_run_normalization_preserves_citation_numbering_source(facts):
    """Run 级引用预加载与 build_citation_rows 不得丢失原始编号来源。"""
    observation = facts._new_observation(text="杭州宋城 很好")
    facts.db.flush()
    fact_normalization.normalize_observation_citations(
        facts.db,
        observation,
        [
            fact_normalization.ClassifiedCitation(
                citation_no=3,
                provider_index=3,
                citation_no_source="provider_index",
                title="来源A",
                url="https://example.com/a",
                normalized_url="https://example.com/a",
                is_citation=True,
            ),
            fact_normalization.ClassifiedCitation(
                citation_no=4,
                provider_index=3,
                citation_no_source="generated",
                title="来源B",
                url="https://example.com/b",
                normalized_url="https://example.com/b",
                is_citation=True,
            ),
        ],
        classifier_version=1,
    )
    facts.db.commit()

    with facts.session_factory() as db:
        fact_normalization.normalize_run_observation_facts(db, facts.run.id)
        db.commit()

    with facts.session_factory() as db:
        rows = list(
            db.execute(
                select(ObservationCitation)
                .where(ObservationCitation.observation_id == observation.id)
                .order_by(ObservationCitation.citation_no)
            ).scalars()
        )
        assert [
            (row.citation_no, row.provider_index, row.citation_no_source)
            for row in rows
        ] == [(3, 3, "provider_index"), (4, 3, "generated")]


def test_analyzer_failed_state_without_treating_missing_as_zero(facts):
    observation = facts._new_observation(text="分析失败样本")
    fact_normalization.set_observation_analysis_state(
        facts.db,
        observation.id,
        analyzer_code="brand",
        status="failed",
        analysis_version=CURRENT_NORMALIZATION_VERSION,
        error_code="brand_matcher_error",
        error_message="boom",
    )
    facts.db.flush()
    state = facts.db.execute(
        select(ObservationAnalysisState).where(
            ObservationAnalysisState.observation_id == observation.id,
            ObservationAnalysisState.analyzer_code == "brand",
        )
    ).scalar_one()
    assert state.status == "failed"
    assert state.error_code == "brand_matcher_error"
    brands = facts.db.execute(
        select(ObservationBrand).where(
            ObservationBrand.observation_id == observation.id
        )
    ).scalars().all()
    assert brands == []


def test_brand_analyzer_failed_state_survives_outer_rollback(facts, monkeypatch):
    """P1-1：失败 AnalysisState 必须在外层 rollback 后仍可见。"""
    observation = facts._new_observation(text="杭州宋城 很好")
    facts.db.commit()
    observation_id = observation.id
    run_id = facts.run.id

    def _boom(*args, **kwargs):
        raise RuntimeError("forced brand normalize failure")

    monkeypatch.setattr(
        fact_normalization,
        "_normalize_local_brand_facts",
        _boom,
    )

    with facts.session_factory() as db:
        fact_normalization.normalize_run_observation_facts(db, run_id)
        db.rollback()

    with facts.session_factory() as db:
        state = db.execute(
            select(ObservationAnalysisState).where(
                ObservationAnalysisState.observation_id == observation_id,
                ObservationAnalysisState.analyzer_code == "brand",
            )
        ).scalar_one()
        assert state.status == "failed"
        assert state.error_code == "RuntimeError"
        brands = db.execute(
            select(ObservationBrand).where(
                ObservationBrand.observation_id == observation_id
            )
        ).scalars().all()
        assert brands == []


def test_partial_flush_rolled_back_when_observation_normalize_fails(
    facts, monkeypatch
):
    """Fix2 P1：flush 部分行后失败 → savepoint 回滚，外层 commit 不得留下残缺事实。"""
    observation = facts._new_observation(text="杭州宋城 很好")
    facts.db.commit()
    observation_id = observation.id
    run_id = facts.run.id

    real_replace = fact_normalization.replace_brand_facts

    def _flush_partial_then_fail(db, obs, brand_facts, *, analysis_version):
        rows = real_replace(db, obs, brand_facts, analysis_version=analysis_version)
        db.flush()
        assert (
            db.execute(
                select(ObservationBrand).where(
                    ObservationBrand.observation_id == obs.id
                )
            )
            .scalars()
            .first()
            is not None
        )
        raise RuntimeError("fail after partial brand flush")

    monkeypatch.setattr(
        fact_normalization, "replace_brand_facts", _flush_partial_then_fail
    )

    with facts.session_factory() as db:
        fact_normalization.normalize_run_observation_facts(db, run_id)
        db.commit()

    with facts.session_factory() as db:
        brands = (
            db.execute(
                select(ObservationBrand).where(
                    ObservationBrand.observation_id == observation_id
                )
            )
            .scalars()
            .all()
        )
        citations = (
            db.execute(
                select(ObservationCitation).where(
                    ObservationCitation.observation_id == observation_id
                )
            )
            .scalars()
            .all()
        )
        state = db.execute(
            select(ObservationAnalysisState).where(
                ObservationAnalysisState.observation_id == observation_id,
                ObservationAnalysisState.analyzer_code == "brand",
            )
        ).scalar_one()
        assert brands == []
        assert citations == []
        assert state.status == "failed"
        assert state.error_code == "RuntimeError"


def test_citation_failure_keeps_successful_brand_facts(facts, monkeypatch):
    """Fix3 P1：citation SAVEPOINT 失败不得回滚已成功的 brand 事实与 brand=success。"""
    from app.core.id_generator_runtime import next_segment_id
    from app.geo_monitoring.services.domain_source_types import (
        CURRENT_CITATION_CLASSIFIER_VERSION,
    )

    observation = facts._new_observation(text="杭州宋城 很好")
    facts.db.add(
        ObservationCitation(
            id=next_segment_id(),
            observation_id=observation.id,
            citation_no=1,
            title="骨架引用",
            url="https://example.com/a",
            domain="example.com",
            normalized_url="https://example.com/a",
            normalized_domain="example.com",
            source_type=None,
            is_citation=True,
        )
    )
    facts.db.commit()
    observation_id = observation.id
    run_id = facts.run.id
    target_scope_id = facts.scopes_by_brand_id[facts.target.id].id

    real_replace = fact_normalization.replace_citation_facts

    def _flush_citation_then_fail(db, obs_id, rows):
        real_replace(db, obs_id, rows)
        db.flush()
        assert (
            db.execute(
                select(ObservationCitation).where(
                    ObservationCitation.observation_id == obs_id,
                    ObservationCitation.classifier_version.is_not(None),
                )
            )
            .scalars()
            .first()
            is not None
        )
        raise RuntimeError("fail after partial citation flush")

    monkeypatch.setattr(
        fact_normalization, "replace_citation_facts", _flush_citation_then_fail
    )

    with facts.session_factory() as db:
        fact_normalization.normalize_run_observation_facts(db, run_id)
        db.commit()

    with facts.session_factory() as db:
        brands = (
            db.execute(
                select(ObservationBrand).where(
                    ObservationBrand.observation_id == observation_id
                )
            )
            .scalars()
            .all()
        )
        assert len(brands) == 2
        target_row = next(b for b in brands if b.run_brand_scope_id == target_scope_id)
        assert target_row.is_mentioned is True

        brand_state = db.execute(
            select(ObservationAnalysisState).where(
                ObservationAnalysisState.observation_id == observation_id,
                ObservationAnalysisState.analyzer_code == "brand",
            )
        ).scalar_one()
        assert brand_state.status == "success"

        frozen_citations = (
            db.execute(
                select(ObservationCitation).where(
                    ObservationCitation.observation_id == observation_id,
                    ObservationCitation.classifier_version
                    == CURRENT_CITATION_CLASSIFIER_VERSION,
                )
            )
            .scalars()
            .all()
        )
        assert frozen_citations == []

        citation_state = db.execute(
            select(ObservationAnalysisState).where(
                ObservationAnalysisState.observation_id == observation_id,
                ObservationAnalysisState.analyzer_code == "citation",
            )
        ).scalar_one()
        assert citation_state.status == "failed"
        assert citation_state.error_code == "RuntimeError"


def test_normalization_uses_frozen_aliases_after_live_alias_deleted(facts):
    """P1-2：冻结后删除 live 别名，仍按 BrandIdentityAlias / snapshot 匹配。"""
    from app.core.timezone import now_store

    # 冻结时已有别名「宋城千古情」；删除 live 别名并软删品牌不应影响历史匹配
    live_aliases = facts.db.execute(
        select(BrandAlias).where(BrandAlias.brand_id == facts.target.id)
    ).scalars().all()
    assert any(alias.alias_name == "宋城千古情" for alias in live_aliases)
    for alias in live_aliases:
        alias.enabled = False
        alias.is_deleted = True
        alias.deleted_at = now_store()
    facts.target.is_deleted = True
    facts.target.deleted_at = now_store()
    facts.db.flush()

    observation = facts._new_observation(
        text="游客都在夸 宋城千古情，周末很热闹。",
        collection_source="official",
    )
    rows = fact_normalization.normalize_observation_brand_facts(
        facts.db,
        observation,
        collection_source="official",
        analysis_version=CURRENT_NORMALIZATION_VERSION,
    )
    facts.db.flush()
    target_scope = facts.scopes_by_brand_id[facts.target.id]
    row = next(r for r in rows if r.run_brand_scope_id == target_scope.id)
    assert row.is_mentioned is True
    assert row.rank_no == 1
    # 竞品未提及仍应补零（不因 target soft-delete 被跳过）
    assert len(rows) == 2


def test_normalize_run_observation_facts_writes_brands_citations_and_states(facts):
    """P1-3：新 schema Run 成功 Observation → Run 级归一化落库。"""
    from app.core.id_generator_runtime import next_segment_id
    from app.geo_monitoring.services.domain_source_types import (
        CURRENT_CITATION_CLASSIFIER_VERSION,
    )

    observation = facts._new_observation(
        text=f"{facts.competitor.brand_name} 领先，随后是 {facts.target.brand_name}。",
        collection_source="official",
    )
    facts.db.add(
        ObservationCitation(
            id=next_segment_id(),
            observation_id=observation.id,
            citation_no=1,
            title="官方介绍",
            url="https://Example.COM/intro",
            domain="Example.COM",
            normalized_url="https://example.com/intro",
            normalized_domain="example.com",
            source_type=None,
            is_citation=True,
        )
    )
    facts.db.commit()

    with facts.session_factory() as db:
        fact_normalization.normalize_run_observation_facts(db, facts.run.id)
        db.commit()

    with facts.session_factory() as db:
        brands = db.execute(
            select(ObservationBrand).where(
                ObservationBrand.observation_id == observation.id
            )
        ).scalars().all()
        assert len(brands) == 2
        target_scope = facts.scopes_by_brand_id[facts.target.id]
        target_row = next(b for b in brands if b.run_brand_scope_id == target_scope.id)
        assert target_row.is_mentioned is True
        assert target_row.rank_no == 2
        assert target_row.rank_source == "local"

        citation = db.execute(
            select(ObservationCitation).where(
                ObservationCitation.observation_id == observation.id
            )
        ).scalar_one()
        assert citation.normalized_domain == "example.com"
        assert citation.source_type is not None
        assert citation.classifier_version == CURRENT_CITATION_CLASSIFIER_VERSION

        brand_state = db.execute(
            select(ObservationAnalysisState).where(
                ObservationAnalysisState.observation_id == observation.id,
                ObservationAnalysisState.analyzer_code == "brand",
            )
        ).scalar_one()
        citation_state = db.execute(
            select(ObservationAnalysisState).where(
                ObservationAnalysisState.observation_id == observation.id,
                ObservationAnalysisState.analyzer_code == "citation",
            )
        ).scalar_one()
        assert brand_state.status == "success"
        assert citation_state.status == "success"


def _run_with_observation_count(
    facts: FactHarness, observation_count: int, *, with_citation: bool
) -> int:
    """构造带指定数量成功 Observation 的独立 Run，返回 normalize 期间 SELECT 计数。"""
    import sqlalchemy as sa
    from app.core.id_generator_runtime import next_segment_id

    run = MonitorRun(
        run_no=f"RUN-SELECT-{observation_count}-{'c' if with_citation else 'n'}",
        project_id=facts.project.id,
        prompt_set_id=facts.run.prompt_set_id,
        prompt_set_version="v1",
        platform_codes=["norm_base"],
        total_tasks=observation_count,
        expected_query_count=observation_count,
        status="analyzing",
        collection_status="completed",
        collection_source="official",
        fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
        normalization_version=CURRENT_NORMALIZATION_VERSION,
        metric_version=1,
        fact_integrity_status="pending",
    )
    facts.db.add(run)
    facts.db.flush()
    for index in range(observation_count):
        observation = Observation(
            id=next_segment_id(),
            project_id=facts.project.id,
            run_id=run.id,
            prompt_id=facts.prompt.id,
            platform_code=f"sel_p{observation_count}_{index}",
            status="success",
            is_valid=True,
            contains_brand=False,
            raw_text=f"{facts.competitor.brand_name} 领先，随后是 {facts.target.brand_name}。",
            normalized_text=(
                f"{facts.competitor.brand_name} 领先，随后是 {facts.target.brand_name}。"
            ),
            normalization_version=CURRENT_NORMALIZATION_VERSION,
        )
        facts.db.add(observation)
        if with_citation:
            facts.db.add(
                ObservationCitation(
                    id=next_segment_id(),
                    observation_id=observation.id,
                    citation_no=1,
                    title="官方介绍",
                    url="https://Example.COM/intro",
                    domain="Example.COM",
                    normalized_url="https://example.com/intro",
                    normalized_domain="example.com",
                    source_type=None,
                    is_citation=True,
                )
            )
    brand_facts_repo.freeze_run_brand_scope(facts.db, run)
    facts.db.commit()

    counter = {"count": 0}

    def _before(
        _conn, _cursor, statement, _parameters, _context, _executemany
    ):
        sql = str(statement).lstrip().lower()
        if sql.startswith(("select", "with")):
            counter["count"] += 1

    engine = facts.db.get_bind()
    sa.event.listen(engine, "before_cursor_execute", _before)
    try:
        with facts.session_factory() as db:
            fact_normalization.normalize_run_observation_facts(db, run.id)
            db.commit()
    finally:
        sa.event.remove(engine, "before_cursor_execute", _before)
    return counter["count"]


def test_normalize_run_observation_facts_select_count_is_bounded(facts):
    """Run 级预加载：品牌归一化 SELECT 计数固定，不随 Observation 数线性增长。"""
    single = _run_with_observation_count(facts, 1, with_citation=False)
    multiple = _run_with_observation_count(facts, 4, with_citation=False)
    assert single <= 12, f"1 个 Observation 基线 SELECT 过多: {single}"
    assert multiple <= single + 2, (
        f"SELECT 随 Observation 数线性增长: {single} -> {multiple}"
    )


def test_normalize_run_observation_facts_citation_preload_is_bounded(facts):
    """Run 级预加载：引用归一化 SELECT 计数固定，不随 Observation 数线性增长。"""
    single = _run_with_observation_count(facts, 1, with_citation=True)
    multiple = _run_with_observation_count(facts, 4, with_citation=True)
    assert single <= 14, f"1 个带引用 Observation 基线 SELECT 过多: {single}"
    assert multiple <= single + 2, (
        f"带引用 SELECT 随 Observation 数线性增长: {single} -> {multiple}"
    )
