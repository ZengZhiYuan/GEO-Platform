"""iter_source_citation_url_facts 的 contains_brand 过滤维度。

生成域骨架分析 Stage A 依赖该口径统计「非目标导向问题（contains_brand=False）
的引用」；本文件直接锁定共用 API 的三种过滤行为（None 全量 / False 仅自然 /
True 仅品牌导向）。
"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from sqlalchemy.orm import sessionmaker

from app.core.id_generator_runtime import next_segment_id
from app.geo_monitoring.models import MonitorProject, MonitorRun, Prompt, PromptSet
from app.geo_monitoring.observation_models import (
    CURRENT_FACT_SCHEMA_VERSION,
    CURRENT_METRIC_VERSION,
    CURRENT_NORMALIZATION_VERSION,
    Observation,
    ObservationCitation,
)
from app.geo_monitoring.services.source_analysis import (
    iter_source_citation_url_facts,
    resolve_source_url_observation_scope,
)
from tests.geo_monitoring.observation_factories import (
    ensure_fact_tables,
    init_segment_ids,
)

START = datetime(2026, 7, 9)
END = datetime(2026, 8, 9)
MID = datetime(2026, 7, 20, 12, 0, 0)

DOMAIN = "m.toutiao.com"
ORGANIC_URL = "https://m.toutiao.com/organic"
BRAND_URL = "https://m.toutiao.com/brand"


def _seed_facts(db):
    ensure_fact_tables(db)
    init_segment_ids(
        sessionmaker(bind=db.get_bind(), future=True, expire_on_commit=False)
    )

    project = MonitorProject(project_name="引用事实品牌导向过滤", status="active")
    db.add(project)
    db.flush()

    prompt_set = PromptSet(
        project_id=project.id,
        set_name="facts-brand",
        version_no="v1",
        status="active",
    )
    db.add(prompt_set)
    db.flush()
    prompt = Prompt(
        prompt_set_id=prompt_set.id,
        prompt_code="p1",
        prompt_text="附近有哪些好玩的景区？",
    )
    db.add(prompt)
    db.flush()

    run = MonitorRun(
        run_no="RUN-FACTS-BRAND",
        project_id=project.id,
        prompt_set_id=prompt_set.id,
        prompt_set_version="v1",
        collection_source="official",
        platform_codes=["deepseek"],
        status="completed",
        collection_status="completed",
        analysis_status="completed",
        completed_at=MID,
        finished_at=MID,
        total_tasks=2,
        expected_query_count=2,
        succeeded_tasks=2,
        valid_answer_count=2,
        fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
        normalization_version=CURRENT_NORMALIZATION_VERSION,
        metric_version=CURRENT_METRIC_VERSION,
        fact_integrity_status="passed",
    )
    db.add(run)
    db.flush()

    def _add_obs(*, prompt_id: int, platform_code: str, contains_brand: bool):
        obs = Observation(
            id=next_segment_id(),
            project_id=project.id,
            run_id=run.id,
            prompt_id=prompt_id,
            platform_code=platform_code,
            status="success",
            is_valid=True,
            contains_brand=contains_brand,
            normalization_version=CURRENT_NORMALIZATION_VERSION,
            collected_at=MID,
        )
        db.add(obs)
        db.flush()
        return obs

    # 同域名两条引用：自然问题一条、品牌导向问题一条，便于验证行级过滤。
    prompt_brand = Prompt(
        prompt_set_id=prompt_set.id,
        prompt_code="p-brand",
        prompt_text="宋城演艺怎么样？",
    )
    db.add(prompt_brand)
    db.flush()
    obs_organic = _add_obs(
        prompt_id=prompt.id, platform_code="deepseek", contains_brand=False
    )
    obs_brand = _add_obs(
        prompt_id=prompt_brand.id, platform_code="deepseek", contains_brand=True
    )
    db.add_all(
        [
            ObservationCitation(
                id=next_segment_id(),
                observation_id=obs_organic.id,
                citation_no=1,
                title="自然引用",
                url=ORGANIC_URL,
                domain=DOMAIN,
                normalized_url=ORGANIC_URL,
                normalized_domain=DOMAIN,
                is_citation=True,
                source_type="web",
            ),
            ObservationCitation(
                id=next_segment_id(),
                observation_id=obs_brand.id,
                citation_no=1,
                title="品牌引用",
                url=BRAND_URL,
                domain=DOMAIN,
                normalized_url=BRAND_URL,
                normalized_domain=DOMAIN,
                is_citation=True,
                source_type="web",
            ),
        ]
    )
    db.commit()
    return project.id


def _facts_by_contains_brand(db, project_id: int, contains_brand) -> list[str]:
    _project, scope, _data_scope = resolve_source_url_observation_scope(
        db,
        project_id,
        run_id=None,
        run_ids=None,
        platform_codes=None,
        prompt_ids=None,
        start_at=START,
        end_at=END,
    )
    return [
        fact.normalized_url
        for fact in iter_source_citation_url_facts(
            db,
            scope,
            requested_domains=[DOMAIN],
            contains_brand=contains_brand,
        )
    ]


@pytest.mark.parametrize(
    ("contains_brand", "expected"),
    [
        (None, [ORGANIC_URL, BRAND_URL]),
        (False, [ORGANIC_URL]),
        (True, [BRAND_URL]),
    ],
)
def test_contains_brand_filter_scopes_facts(db, contains_brand, expected):
    project_id = _seed_facts(db)
    assert _facts_by_contains_brand(db, project_id, contains_brand) == expected
