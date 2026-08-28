"""竞品指标缓存口径：namespace v3 + 品牌范围/指标指纹进键。"""

from datetime import datetime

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
    RunBrandScope,
)
from app.geo_monitoring.services.analytics_cache import build_analytics_cache_key
from app.geo_monitoring.services.observation_scope import (
    ObservationScopeRequest,
    attach_brand_comparison_scope,
    resolve_observation_scope,
)
from tests.geo_monitoring.observation_factories import ensure_fact_tables, init_segment_ids


def _project(db):
    ensure_fact_tables(db)
    project = MonitorProject(
        project_name="缓存口径项目", status="active", timezone="Asia/Shanghai"
    )
    db.add(project)
    db.flush()
    prompt_set = PromptSet(
        project_id=project.id, set_name="集", version_no="v1", status="active"
    )
    db.add(prompt_set)
    db.flush()
    prompt = Prompt(
        prompt_set_id=prompt_set.id, prompt_code="p1", prompt_text="推荐", sort_order=1
    )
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
    target = Brand(
        project_id=project.id, brand_name="目标品牌", brand_type="target", status="active"
    )
    db.add(target)
    db.flush()
    run = MonitorRun(
        run_no="CACHE-R1",
        project_id=project.id,
        prompt_set_id=prompt_set.id,
        prompt_set_version="v1",
        target_scope_version="tsv-c",
        collection_source="official",
        normalization_version=CURRENT_NORMALIZATION_VERSION,
        metric_version=CURRENT_METRIC_VERSION,
        fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
        fact_integrity_status="passed",
        platform_codes=["qwen"],
        status="completed",
        collection_status="completed",
        analysis_status="completed",
        completed_at=datetime(2026, 7, 10, 2, 0, 0),
        finished_at=datetime(2026, 7, 10, 2, 0, 0),
        total_tasks=1,
        expected_query_count=1,
        succeeded_tasks=1,
        valid_answer_count=1,
    )
    db.add(run)
    db.flush()
    db.add(
        RunBrandScope(
            id=next_segment_id(),
            run_id=run.id,
            brand_identity_id=next_segment_id(),
            configured_brand_id_snapshot=target.id,
            brand_key_snapshot="目标品牌",
            display_name_snapshot="目标品牌",
            brand_role="target",
            is_configured=True,
            is_active=True,
            activation_generation_snapshot=1,
            match_aliases_snapshot=None,
        )
    )
    db.commit()
    return project


def test_cache_key_uses_v3_namespace(db, session_factory):
    init_segment_ids(session_factory)
    project = _project(db)
    scope = resolve_observation_scope(
        db, ObservationScopeRequest(project_id=project.id)
    )
    key = build_analytics_cache_key(
        project=project,
        window_days=7,
        revision="r",
        endpoint="dashboard_overview",
        params={},
        data_fingerprint=scope.data_fingerprint,
        scope_meta_fingerprint=scope.eligible.scope_meta_fingerprint,
    )
    assert key.startswith("geo:analytics:v3:")
    assert "geo:analytics:v2" not in key


def test_brand_scope_fingerprint_changes_cache_key(db, session_factory):
    init_segment_ids(session_factory)
    project = _project(db)

    def key_with_competitor(competitor_name):
        db.add(
            Brand(
                project_id=project.id,
                brand_name=competitor_name,
                brand_type="competitor",
                status="active",
            )
        )
        db.commit()
        scope = attach_brand_comparison_scope(
            db,
            resolve_observation_scope(
                db, ObservationScopeRequest(project_id=project.id)
            ),
        )
        return build_analytics_cache_key(
            project=project,
            window_days=7,
            revision="r",
            endpoint="competitor_analysis",
            params={},
            data_fingerprint=scope.data_fingerprint,
            scope_meta_fingerprint=scope.scope_meta_fingerprint,
        )

    first = key_with_competitor("竞品甲")
    second = key_with_competitor("竞品乙")
    assert first != second
    # 指标定义指纹参与 scope meta
    from app.geo_monitoring.analysis.metric_registry import (
        compute_metric_definition_fingerprint,
    )

    scope = attach_brand_comparison_scope(
        db,
        resolve_observation_scope(
            db, ObservationScopeRequest(project_id=project.id)
        ),
    )
    assert (
        scope.metric_definition_fingerprint
        == compute_metric_definition_fingerprint()
    )
