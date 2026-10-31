"""评价词引用溯源 PostgreSQL 隔离契约（opt-in）。

SQLite 无法证明行锁/事务隔离；本文件仅在显式配置
``MIGRATION_TEST_DATABASE_URL`` 时运行，否则明确 SKIP，绝不回退到
``DATABASE_URL`` 或任何其他数据库。
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.geo_monitoring.models import (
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
    BrandSentimentPhrase,
    Observation,
    ObservationBrand,
    ObservationCitation,
    RunBrandScope,
)
from app.geo_monitoring.services.analysis_guard import (
    AnalysisExecutionFenced,
    persist_analysis_write,
)
from app.geo_monitoring.services.sentiment_sources import (
    rebuild_brand_phrase_sources,
)
from app.geo_monitoring.source_article_models import (
    BrandSentimentPhraseCitation,
)
from tests.geo_monitoring.test_work_citation_projection_performance_contract import (
    _pg_engine_url,
    _pg_factory,
)

pytestmark = pytest.mark.integration

_PROJECT_TENANT = 100
_SCOPE_ID = 810000000001
_OBSERVATION_ID = 810000000002
_BRAND_ID = 810000000003
_PHRASE_ID = 810000000004
_CITATION_ID = 810000000005
_ANSWER = "目标品牌很好[citation:3]"


def _seed_pg_source_run(factory, *, token: str) -> dict:
    with factory() as db:
        project = MonitorProject(
            project_name="PG 溯源",
            status="active",
            tenant_id=_PROJECT_TENANT,
        )
        db.add(project)
        db.flush()
        brand = Brand(
            project_id=project.id,
            brand_name="目标品牌",
            brand_type="target",
            status="active",
        )
        db.add(brand)
        db.flush()
        prompt_set = PromptSet(
            project_id=project.id,
            set_name="PG 溯源问题集",
            version_no="v1",
            status="active",
            prompt_count=1,
        )
        db.add(prompt_set)
        db.flush()
        prompt = Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code="pg1",
            prompt_text="目标品牌怎么样？",
            contains_brand=True,
            enabled=True,
        )
        db.add(prompt)
        db.flush()
        run = MonitorRun(
            run_no="RUN-PG-SOURCE",
            project_id=project.id,
            prompt_set_id=prompt_set.id,
            prompt_set_version="v1",
            status="completed",
            collection_status="completed",
            analysis_status="completed",
            report_status="skipped",
            collection_source="molizhishu",
            platform_codes=["molizhishu_qianwen_web"],
            normalization_version=CURRENT_NORMALIZATION_VERSION,
            metric_version=CURRENT_METRIC_VERSION,
            fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
            fact_integrity_status="passed",
            result_json={"analysis_runtime": {"execution_token": token}},
        )
        db.add(run)
        db.flush()
        db.add(
            RunBrandScope(
                id=_SCOPE_ID,
                run_id=run.id,
                brand_identity_id=810000000099,
                configured_brand_id_snapshot=brand.id,
                brand_key_snapshot="目标品牌",
                display_name_snapshot="目标品牌",
                brand_role="target",
                is_configured=True,
                is_active=True,
                activation_generation_snapshot=1,
            )
        )
        db.add(
            Observation(
                id=_OBSERVATION_ID,
                project_id=project.id,
                run_id=run.id,
                prompt_id=prompt.id,
                platform_code="molizhishu_qianwen_web",
                status="success",
                is_valid=True,
                contains_brand=True,
                raw_text=_ANSWER,
                normalized_text=_ANSWER,
                normalization_version=CURRENT_NORMALIZATION_VERSION,
            )
        )
        db.add(
            ObservationBrand(
                id=_BRAND_ID,
                observation_id=_OBSERVATION_ID,
                run_brand_scope_id=_SCOPE_ID,
                is_mentioned=True,
                mention_count=1,
            )
        )
        db.add(
            ObservationCitation(
                id=_CITATION_ID,
                observation_id=_OBSERVATION_ID,
                citation_no=3,
                provider_index=3,
                citation_no_source="provider_index",
                title="来源",
                url="https://example.com/a",
                normalized_url="https://example.com/a",
                normalized_domain="example.com",
                is_citation=True,
            )
        )
        db.add(
            BrandSentimentPhrase(
                id=_PHRASE_ID,
                observation_brand_id=_BRAND_ID,
                sentiment="positive",
                raw_phrase="很好",
                normalized_phrase="很好",
                evidence_text="很好[citation:3]",
            )
        )
        db.commit()
        return {"run_id": run.id, "project_id": project.id}


def _require_pg_factory():
    url = _pg_engine_url()
    if not url:
        pytest.skip(
            "未配置 MIGRATION_TEST_DATABASE_URL，跳过评价词溯源 PostgreSQL 隔离契约"
        )
    return _pg_factory(url)


def test_stale_token_cannot_publish_after_new_claim():
    factory = _require_pg_factory()
    seeded = _seed_pg_source_run(factory, token="tok-old")

    # 新执行认领：替换 token 视为 stale 接管。
    with factory() as db:
        run = db.get(MonitorRun, seeded["run_id"])
        result_json = dict(run.result_json or {})
        result_json["analysis_runtime"] = {"execution_token": "tok-new"}
        run.result_json = result_json
        db.commit()

    with factory() as db:
        with pytest.raises(AnalysisExecutionFenced):
            persist_analysis_write(
                db,
                seeded["run_id"],
                "tok-old",
                lambda session: rebuild_brand_phrase_sources(
                    session,
                    observation_brand_id=_BRAND_ID,
                    execution_token="tok-old",
                ),
            )

    with factory() as db:
        assert (
            db.execute(select(BrandSentimentPhraseCitation)).scalars().all() == []
        )
        phrase = db.get(BrandSentimentPhrase, _PHRASE_ID)
        assert phrase.citation_resolution_json is None


def test_stale_token_cannot_attach_to_replaced_citation():
    factory = _require_pg_factory()
    seeded = _seed_pg_source_run(factory, token="tok-old")

    # 新执行：删除旧引用、写新 token（模拟引用 ID 整体替换）。
    with factory() as db:
        run = db.get(MonitorRun, seeded["run_id"])
        result_json = dict(run.result_json or {})
        result_json["analysis_runtime"] = {"execution_token": "tok-new"}
        run.result_json = result_json
        db.delete(db.get(ObservationCitation, _CITATION_ID))
        db.commit()

    with factory() as db:
        with pytest.raises(AnalysisExecutionFenced):
            persist_analysis_write(
                db,
                seeded["run_id"],
                "tok-old",
                lambda session: rebuild_brand_phrase_sources(
                    session,
                    observation_brand_id=_BRAND_ID,
                    execution_token="tok-old",
                ),
            )

    with factory() as db:
        links = db.execute(select(BrandSentimentPhraseCitation)).scalars().all()
        assert links == []
        assert db.get(ObservationCitation, _CITATION_ID) is None
