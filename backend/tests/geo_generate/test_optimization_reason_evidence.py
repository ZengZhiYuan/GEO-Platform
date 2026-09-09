"""优化理由证据批量加载：范围、完整性、禁止字段与稳定顺序。"""

from __future__ import annotations

from dataclasses import fields
from datetime import datetime, timedelta

from sqlalchemy import select

from app.core.id_generator_runtime import next_segment_id
from app.geo_generate.services.optimization.reason_evidence import (
    load_optimization_reason_evidence,
)
from app.geo_monitoring.models import Brand, BrandAlias
from app.geo_monitoring.observation_models import (
    CURRENT_NORMALIZATION_VERSION,
    Observation,
    ObservationBrand,
    ObservationCitation,
    RunBrandScope,
)
from tests.geo_generate.optimization_analysis_factories import (
    DEFAULT_COMPLETED_AT,
    add_mentioned_competitor_fact,
    add_observation_citation,
    add_organic_observation,
    add_sentiment_observation,
    add_sentiment_phrase,
    create_eligible_run,
    seed_project_graph,
)


def _target_observation_brand_id(db, observation_id: int) -> int:
    scope_ids = select(RunBrandScope.id).where(RunBrandScope.brand_role == "target")
    row = db.execute(
        select(ObservationBrand).where(
            ObservationBrand.observation_id == observation_id,
            ObservationBrand.run_brand_scope_id.in_(scope_ids),
        )
    ).scalar_one()
    return int(row.id)


def _add_noise_observation(
    db,
    *,
    project_id: int,
    run_id: int,
    prompt_id: int,
    platform_code: str,
    status: str = "success",
    is_valid: bool = True,
) -> int:
    obs = Observation(
        id=next_segment_id(),
        project_id=project_id,
        run_id=run_id,
        prompt_id=prompt_id,
        platform_code=platform_code,
        status=status,
        is_valid=is_valid,
        contains_brand=False,
        raw_text=f"noise-{platform_code}-{run_id}",
        normalized_text=f"noise-{platform_code}-{run_id}",
        normalization_version=CURRENT_NORMALIZATION_VERSION,
        collected_at=DEFAULT_COMPLETED_AT,
    )
    db.add(obs)
    db.flush()
    return int(obs.id)


def test_evidence_loader_includes_all_success_valid_scope_answers(db):
    graph = seed_project_graph(
        db,
        platform_codes=("deepseek", "qwen"),
        platform_names=("DeepSeek", "通义千问"),
    )
    prompt_id = graph["prompt_ids"][0]
    run_a = create_eligible_run(
        db,
        project_id=graph["project_id"],
        prompt_set_id=graph["prompt_set_id"],
        platform_codes=graph["platform_codes"],
        run_no="EV-A",
        completed_at=DEFAULT_COMPLETED_AT,
    )
    run_b = create_eligible_run(
        db,
        project_id=graph["project_id"],
        prompt_set_id=graph["prompt_set_id"],
        platform_codes=graph["platform_codes"],
        run_no="EV-B",
        completed_at=DEFAULT_COMPLETED_AT + timedelta(minutes=1),
    )
    expected_ids = {
        add_organic_observation(
            db,
            project_id=graph["project_id"],
            run_id=run.id,
            prompt_id=prompt_id,
            platform_code=code,
            is_mentioned=True,
            collected_at=run.completed_at or DEFAULT_COMPLETED_AT,
        )
        for run in (run_a, run_b)
        for code in ("deepseek", "qwen")
    }

    # 窗口外干扰：同问题但不在 monitor_run_ids
    out_of_window = create_eligible_run(
        db,
        project_id=graph["project_id"],
        prompt_set_id=graph["prompt_set_id"],
        platform_codes=graph["platform_codes"],
        run_no="EV-OUT",
        completed_at=DEFAULT_COMPLETED_AT - timedelta(days=20),
    )
    _add_noise_observation(
        db,
        project_id=graph["project_id"],
        run_id=out_of_window.id,
        prompt_id=prompt_id,
        platform_code="deepseek",
    )
    # failed / invalid 干扰必须落在 monitor_run_ids 内（第三平台），
    # 否则断言 4 条只能证明 Run 范围，锁不住 status/is_valid 过滤。
    _add_noise_observation(
        db,
        project_id=graph["project_id"],
        run_id=run_a.id,
        prompt_id=prompt_id,
        platform_code="doubao",
        status="failed",
        is_valid=True,
    )
    _add_noise_observation(
        db,
        project_id=graph["project_id"],
        run_id=run_b.id,
        prompt_id=prompt_id,
        platform_code="doubao",
        status="success",
        is_valid=False,
    )
    db.commit()

    bundle = load_optimization_reason_evidence(
        db,
        project_id=graph["project_id"],
        target_brand_id=graph["target_brand_id"],
        monitor_run_ids=(run_a.id, run_b.id),
        prompt_ids=(prompt_id,),
    )
    observations = bundle.observations_by_prompt[prompt_id]
    assert len(observations) == 4
    assert {item.observation_id for item in observations} == expected_ids
    assert all(item.platform_code in {"deepseek", "qwen"} for item in observations)


def test_evidence_loader_excludes_other_project_prompt_and_run(db):
    graph_a = seed_project_graph(db, project_name="ev-a", platform_codes=("deepseek",))
    graph_b = seed_project_graph(db, project_name="ev-b", platform_codes=("deepseek",))
    run_a = create_eligible_run(
        db,
        project_id=graph_a["project_id"],
        prompt_set_id=graph_a["prompt_set_id"],
        platform_codes=graph_a["platform_codes"],
        run_no="EV-PA",
    )
    run_b = create_eligible_run(
        db,
        project_id=graph_b["project_id"],
        prompt_set_id=graph_b["prompt_set_id"],
        platform_codes=graph_b["platform_codes"],
        run_no="EV-PB",
    )
    keep_id = add_organic_observation(
        db,
        project_id=graph_a["project_id"],
        run_id=run_a.id,
        prompt_id=graph_a["prompt_ids"][0],
        platform_code="deepseek",
        is_mentioned=True,
    )
    add_organic_observation(
        db,
        project_id=graph_b["project_id"],
        run_id=run_b.id,
        prompt_id=graph_b["prompt_ids"][0],
        platform_code="deepseek",
        is_mentioned=True,
    )
    db.commit()

    bundle = load_optimization_reason_evidence(
        db,
        project_id=graph_a["project_id"],
        target_brand_id=graph_a["target_brand_id"],
        monitor_run_ids=(run_a.id, run_b.id),
        prompt_ids=(graph_a["prompt_ids"][0], graph_b["prompt_ids"][0]),
    )
    assert list(bundle.observations_by_prompt[graph_a["prompt_ids"][0]])[0].observation_id == keep_id
    assert bundle.observations_by_prompt[graph_b["prompt_ids"][0]] == ()


def test_evidence_loader_prefers_normalized_then_falls_back_raw(db):
    graph = seed_project_graph(db, platform_codes=("deepseek", "qwen"))
    prompt_id = graph["prompt_ids"][0]
    run = create_eligible_run(
        db,
        project_id=graph["project_id"],
        prompt_set_id=graph["prompt_set_id"],
        platform_codes=graph["platform_codes"],
        run_no="EV-TEXT",
    )
    prefer_id = add_organic_observation(
        db,
        project_id=graph["project_id"],
        run_id=run.id,
        prompt_id=prompt_id,
        platform_code="deepseek",
        is_mentioned=True,
        raw_text="raw-should-not-win",
        normalized_text="normalized-wins",
    )
    fallback_id = add_organic_observation(
        db,
        project_id=graph["project_id"],
        run_id=run.id,
        prompt_id=prompt_id,
        platform_code="qwen",
        is_mentioned=True,
        raw_text="raw-fallback",
        normalized_text="",
    )
    db.commit()

    bundle = load_optimization_reason_evidence(
        db,
        project_id=graph["project_id"],
        target_brand_id=graph["target_brand_id"],
        monitor_run_ids=(run.id,),
        prompt_ids=(prompt_id,),
    )
    by_id = {item.observation_id: item for item in bundle.observations_by_prompt[prompt_id]}
    assert by_id[prefer_id].answer_text == "normalized-wins"
    assert by_id[fallback_id].answer_text == "raw-fallback"


def test_evidence_loader_keeps_valid_answer_with_missing_text(db):
    graph = seed_project_graph(db, platform_codes=("deepseek",))
    prompt_id = graph["prompt_ids"][0]
    run = create_eligible_run(
        db,
        project_id=graph["project_id"],
        prompt_set_id=graph["prompt_set_id"],
        platform_codes=graph["platform_codes"],
        run_no="EV-EMPTY",
    )
    obs_id = add_organic_observation(
        db,
        project_id=graph["project_id"],
        run_id=run.id,
        prompt_id=prompt_id,
        platform_code="deepseek",
        is_mentioned=False,
        raw_text="",
        normalized_text="",
    )
    db.commit()

    bundle = load_optimization_reason_evidence(
        db,
        project_id=graph["project_id"],
        target_brand_id=graph["target_brand_id"],
        monitor_run_ids=(run.id,),
        prompt_ids=(prompt_id,),
    )
    observations = bundle.observations_by_prompt[prompt_id]
    assert len(observations) == 1
    assert observations[0].observation_id == obs_id
    assert observations[0].answer_text is None


def test_evidence_loader_orders_platform_time_observation_stably(db):
    graph = seed_project_graph(db, platform_codes=("qwen", "deepseek"))
    prompt_id = graph["prompt_ids"][0]
    run = create_eligible_run(
        db,
        project_id=graph["project_id"],
        prompt_set_id=graph["prompt_set_id"],
        platform_codes=graph["platform_codes"],
        run_no="EV-ORD",
    )
    t0 = datetime(2026, 8, 5, 10, 0, 0)
    t1 = datetime(2026, 8, 5, 11, 0, 0)
    later_deepseek = add_organic_observation(
        db,
        project_id=graph["project_id"],
        run_id=run.id,
        prompt_id=prompt_id,
        platform_code="deepseek",
        is_mentioned=True,
        collected_at=t1,
    )
    # 同平台同时间：再开一个 Run 以满足唯一键，验证 observation_id ASC
    run2 = create_eligible_run(
        db,
        project_id=graph["project_id"],
        prompt_set_id=graph["prompt_set_id"],
        platform_codes=graph["platform_codes"],
        run_no="EV-ORD-2",
        completed_at=DEFAULT_COMPLETED_AT + timedelta(minutes=3),
    )
    earlier_deepseek = add_organic_observation(
        db,
        project_id=graph["project_id"],
        run_id=run2.id,
        prompt_id=prompt_id,
        platform_code="deepseek",
        is_mentioned=True,
        collected_at=t0,
    )
    qwen_id = add_organic_observation(
        db,
        project_id=graph["project_id"],
        run_id=run.id,
        prompt_id=prompt_id,
        platform_code="qwen",
        is_mentioned=True,
        collected_at=t0,
    )
    db.commit()

    bundle = load_optimization_reason_evidence(
        db,
        project_id=graph["project_id"],
        target_brand_id=graph["target_brand_id"],
        monitor_run_ids=(run.id, run2.id),
        prompt_ids=(prompt_id,),
    )
    ordered_ids = [item.observation_id for item in bundle.observations_by_prompt[prompt_id]]
    assert ordered_ids == [earlier_deepseek, later_deepseek, qwen_id]


def test_evidence_loader_includes_target_aliases_and_project_industry(db):
    graph = seed_project_graph(db, platform_codes=("deepseek",))
    project = graph["project"]
    project.industry = "文旅演艺"
    prompt = graph["prompts"][0]
    prompt.scene_tag = "家庭出游"
    db.add(
        BrandAlias(
            brand_id=graph["target_brand_id"],
            alias_name="宋城演艺",
            enabled=True,
        )
    )
    db.add(
        BrandAlias(
            brand_id=graph["target_brand_id"],
            alias_name="宋城千古情",
            enabled=True,
        )
    )
    db.add(
        BrandAlias(
            brand_id=graph["target_brand_id"],
            alias_name="停用别名",
            enabled=False,
        )
    )
    run = create_eligible_run(
        db,
        project_id=graph["project_id"],
        prompt_set_id=graph["prompt_set_id"],
        platform_codes=graph["platform_codes"],
        run_no="EV-ALIAS",
    )
    add_organic_observation(
        db,
        project_id=graph["project_id"],
        run_id=run.id,
        prompt_id=prompt.id,
        platform_code="deepseek",
        is_mentioned=True,
    )
    db.commit()

    bundle = load_optimization_reason_evidence(
        db,
        project_id=graph["project_id"],
        target_brand_id=graph["target_brand_id"],
        monitor_run_ids=(run.id,),
        prompt_ids=(prompt.id,),
    )
    assert bundle.target_brand_name == "杭州宋城"
    assert bundle.project_industry == "文旅演艺"
    assert bundle.target_brand_aliases == ("宋城演艺", "宋城千古情")
    assert bundle.scene_tag_by_prompt[prompt.id] == "家庭出游"
    assert "official_domain" not in {f.name for f in fields(bundle)}


def test_evidence_loader_includes_target_and_competitor_brand_facts(db):
    graph = seed_project_graph(db, platform_codes=("deepseek",))
    prompt_id = graph["prompt_ids"][0]
    run = create_eligible_run(
        db,
        project_id=graph["project_id"],
        prompt_set_id=graph["prompt_set_id"],
        platform_codes=graph["platform_codes"],
        run_no="EV-BRAND",
    )
    obs_id = add_organic_observation(
        db,
        project_id=graph["project_id"],
        run_id=run.id,
        prompt_id=prompt_id,
        platform_code="deepseek",
        is_mentioned=True,
    )
    add_mentioned_competitor_fact(
        db,
        run_id=run.id,
        observation_id=obs_id,
        display_name="竞品乐园",
        mention_count=2,
        rank_no=3,
    )
    db.commit()

    bundle = load_optimization_reason_evidence(
        db,
        project_id=graph["project_id"],
        target_brand_id=graph["target_brand_id"],
        monitor_run_ids=(run.id,),
        prompt_ids=(prompt_id,),
    )
    obs = bundle.observations_by_prompt[prompt_id][0]
    assert obs.target_brand is not None
    assert obs.target_brand.name == "杭州宋城"
    assert obs.target_brand.role == "target"
    assert obs.target_brand.is_mentioned is True
    assert len(obs.mentioned_brands) == 1
    assert obs.mentioned_brands[0].name == "竞品乐园"
    assert obs.mentioned_brands[0].mention_count == 2
    assert obs.mentioned_brands[0].rank_no == 3


def test_evidence_loader_includes_validated_sentiment_phrases(db):
    graph = seed_project_graph(db, platform_codes=("deepseek",))
    prompt_id = graph["prompt_ids"][0]
    run = create_eligible_run(
        db,
        project_id=graph["project_id"],
        prompt_set_id=graph["prompt_set_id"],
        platform_codes=graph["platform_codes"],
        run_no="EV-SENT",
    )
    obs_id = add_sentiment_observation(
        db,
        project_id=graph["project_id"],
        run_id=run.id,
        prompt_id=prompt_id,
        platform_code="deepseek",
        outcome="positive",
        raw_text="服务很好体验佳",
        normalized_text="服务很好体验佳",
    )
    brand_id = _target_observation_brand_id(db, obs_id)
    add_sentiment_phrase(
        db,
        observation_brand_id=brand_id,
        sentiment="positive",
        raw_phrase="服务很好",
        evidence_text="服务很好体验佳",
    )
    db.commit()

    bundle = load_optimization_reason_evidence(
        db,
        project_id=graph["project_id"],
        target_brand_id=graph["target_brand_id"],
        monitor_run_ids=(run.id,),
        prompt_ids=(prompt_id,),
    )
    phrases = bundle.observations_by_prompt[prompt_id][0].sentiment_evidence
    assert len(phrases) == 1
    assert phrases[0].sentiment == "positive"
    assert phrases[0].raw_phrase == "服务很好"
    assert phrases[0].evidence_text == "服务很好体验佳"


def test_evidence_loader_accepts_nullable_confidence_provider_phrase(db):
    """Provider 无置信度评价词（confidence=None）进入目标品牌优化理由证据。"""
    graph = seed_project_graph(db, platform_codes=("deepseek",))
    prompt_id = graph["prompt_ids"][0]
    run = create_eligible_run(
        db,
        project_id=graph["project_id"],
        prompt_set_id=graph["prompt_set_id"],
        platform_codes=graph["platform_codes"],
        run_no="EV-SENT-PROVIDER",
    )
    obs_id = add_sentiment_observation(
        db,
        project_id=graph["project_id"],
        run_id=run.id,
        prompt_id=prompt_id,
        platform_code="deepseek",
        outcome="neutral",
        raw_text="杭州宋城位置便利",
        normalized_text="杭州宋城位置便利",
    )
    brand_id = _target_observation_brand_id(db, obs_id)
    add_sentiment_phrase(
        db,
        observation_brand_id=brand_id,
        sentiment="neutral",
        raw_phrase="位置便利",
        evidence_text="杭州宋城位置便利",
        confidence=None,
        model_provider="molizhishu",
    )
    db.commit()

    bundle = load_optimization_reason_evidence(
        db,
        project_id=graph["project_id"],
        target_brand_id=graph["target_brand_id"],
        monitor_run_ids=(run.id,),
        prompt_ids=(prompt_id,),
    )
    evidence = bundle.observations_by_prompt[prompt_id][0].sentiment_evidence
    assert [(item.sentiment, item.raw_phrase, item.evidence_text) for item in evidence] == [
        ("neutral", "位置便利", "杭州宋城位置便利")
    ]


def test_evidence_loader_exposes_citation_metadata_without_content_or_url(db):
    graph = seed_project_graph(db, platform_codes=("deepseek",))
    prompt_id = graph["prompt_ids"][0]
    run = create_eligible_run(
        db,
        project_id=graph["project_id"],
        prompt_set_id=graph["prompt_set_id"],
        platform_codes=graph["platform_codes"],
        run_no="EV-CITE",
    )
    obs_id = add_organic_observation(
        db,
        project_id=graph["project_id"],
        run_id=run.id,
        prompt_id=prompt_id,
        platform_code="deepseek",
        is_mentioned=True,
    )
    add_observation_citation(
        db,
        observation_id=obs_id,
        citation_no=1,
        title="股东增持相关报道",
        domain="example.com",
        normalized_domain="example.com",
        site_name="示例站",
        source_type="news",
        quoted_text="证券日报网讯……关于股东增持等事项",
        url="https://example.com/private/path?q=1",
    )
    # 非 citation 不应进入证据
    db.add(
        ObservationCitation(
            id=next_segment_id(),
            observation_id=obs_id,
            citation_no=2,
            title="参考链接",
            domain="ref.example",
            normalized_domain="ref.example",
            is_citation=False,
            quoted_text="不应出现",
            url="https://ref.example/x",
        )
    )
    db.commit()

    bundle = load_optimization_reason_evidence(
        db,
        project_id=graph["project_id"],
        target_brand_id=graph["target_brand_id"],
        monitor_run_ids=(run.id,),
        prompt_ids=(prompt_id,),
    )
    citations = bundle.observations_by_prompt[prompt_id][0].citations
    assert len(citations) == 1
    citation = citations[0]
    assert citation.title == "股东增持相关报道"
    assert citation.domain == "example.com"
    assert citation.site_name == "示例站"
    assert citation.source_type == "news"
    assert not hasattr(citation, "quoted_text")
    assert not hasattr(citation, "url")
    assert "official_domain" not in {f.name for f in fields(bundle)}


def test_evidence_loader_marks_target_official_domain(db):
    graph = seed_project_graph(db, platform_codes=("deepseek",))
    target = db.get(Brand, graph["target_brand_id"])
    assert target is not None
    target.official_domain = "https://www.songcn.com"
    prompt_id = graph["prompt_ids"][0]
    run = create_eligible_run(
        db,
        project_id=graph["project_id"],
        prompt_set_id=graph["prompt_set_id"],
        platform_codes=graph["platform_codes"],
        run_no="EV-OFFICIAL",
    )
    obs_id = add_organic_observation(
        db,
        project_id=graph["project_id"],
        run_id=run.id,
        prompt_id=prompt_id,
        platform_code="deepseek",
        is_mentioned=True,
    )
    add_observation_citation(
        db,
        observation_id=obs_id,
        citation_no=1,
        title="官网",
        domain="www.songcn.com",
        normalized_domain="songcn.com",
        site_name="宋城官网",
        source_type="official_site",
        quoted_text="证券日报网讯……关于股东增持等事项",
        url="https://example.com/private/path?q=1",
    )
    add_observation_citation(
        db,
        observation_id=obs_id,
        citation_no=2,
        title="第三方",
        domain="news.example",
        normalized_domain="news.example",
        site_name="新闻站",
        source_type="news",
        quoted_text="证券日报网讯……关于股东增持等事项",
        url="https://example.com/private/path?q=1",
    )
    db.commit()

    bundle = load_optimization_reason_evidence(
        db,
        project_id=graph["project_id"],
        target_brand_id=graph["target_brand_id"],
        monitor_run_ids=(run.id,),
        prompt_ids=(prompt_id,),
    )
    citations = bundle.observations_by_prompt[prompt_id][0].citations
    assert citations[0].is_target_official_domain is True
    assert citations[1].is_target_official_domain is False
    assert "official_domain" not in {f.name for f in fields(bundle)}

    # 目标品牌无可解析官方域名时全部为未知（None）
    target.official_domain = None
    db.commit()
    bundle_unknown = load_optimization_reason_evidence(
        db,
        project_id=graph["project_id"],
        target_brand_id=graph["target_brand_id"],
        monitor_run_ids=(run.id,),
        prompt_ids=(prompt_id,),
    )
    for citation in bundle_unknown.observations_by_prompt[prompt_id][0].citations:
        assert citation.is_target_official_domain is None
