"""Stage A 引用聚合：窗口过滤、信源白名单与非目标导向引用。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.core.id_generator_runtime import next_segment_id
from app.geo_generate.services.skeleton.citations import (
    EXCLUDED_SOURCE_DOMAINS,
    SOURCE_DOMAIN_URL_LIMITS,
    load_top_source_groups,
)
from app.geo_monitoring.services.source_analysis import get_project_source_urls
from app.geo_monitoring.models import MonitorProject, MonitorRun, Prompt, PromptSet
from app.geo_monitoring.observation_models import (
    CURRENT_FACT_SCHEMA_VERSION,
    CURRENT_METRIC_VERSION,
    CURRENT_NORMALIZATION_VERSION,
    Observation,
    ObservationCitation,
)
from tests.geo_monitoring.observation_factories import (
    ensure_fact_tables,
    init_segment_ids,
)

START = datetime(2026, 7, 9)
END = datetime(2026, 8, 9)
MID = datetime(2026, 7, 20, 12, 0, 0)


def _add_run(
    db,
    *,
    project_id: int,
    prompt_set_id: int,
    run_no: str,
    completed_at: datetime | None,
    is_deleted: bool = False,
    fact_integrity_status: str | None = "passed",
) -> MonitorRun:
    run = MonitorRun(
        run_no=run_no,
        project_id=project_id,
        prompt_set_id=prompt_set_id,
        prompt_set_version="v1",
        collection_source="official",
        platform_codes=["deepseek", "doubao"],
        status="completed",
        collection_status="completed",
        analysis_status="completed",
        completed_at=completed_at,
        finished_at=completed_at,
        total_tasks=1,
        expected_query_count=1,
        succeeded_tasks=1,
        valid_answer_count=1,
        fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
        normalization_version=CURRENT_NORMALIZATION_VERSION,
        metric_version=CURRENT_METRIC_VERSION,
        fact_integrity_status=fact_integrity_status,
        is_deleted=is_deleted,
    )
    db.add(run)
    db.flush()
    return run


def _add_obs(
    db,
    *,
    project_id: int,
    run_id: int,
    prompt_id: int,
    platform_code: str,
    status: str = "success",
    is_valid: bool = True,
    contains_brand: bool = False,
) -> Observation:
    obs = Observation(
        id=next_segment_id(),
        project_id=project_id,
        run_id=run_id,
        prompt_id=prompt_id,
        platform_code=platform_code,
        status=status,
        is_valid=is_valid,
        contains_brand=contains_brand,
        normalization_version=CURRENT_NORMALIZATION_VERSION,
        collected_at=MID,
    )
    db.add(obs)
    db.flush()
    return obs


def _add_citation(
    db,
    *,
    observation_id: int,
    citation_no: int,
    url: str,
    domain: str | None,
    normalized_domain: str | None = None,
    normalized_url: str | None = None,
    title: str | None = None,
    site_name: str | None = None,
    quoted_text: str | None = None,
    is_citation: bool = True,
) -> ObservationCitation:
    row = ObservationCitation(
        id=next_segment_id(),
        observation_id=observation_id,
        citation_no=citation_no,
        title=title,
        url=url,
        domain=domain,
        normalized_url=normalized_url or url,
        normalized_domain=normalized_domain,
        site_name=site_name,
        quoted_text=quoted_text,
        is_citation=is_citation,
        source_type="web",
    )
    db.add(row)
    db.flush()
    return row


@pytest.fixture
def citation_seed(db):
    """装配窗口内外 / 软删 / 非法 Observation / 同 URL 多样本。"""
    ensure_fact_tables(db)
    init_segment_ids(
        sessionmaker(bind=db.get_bind(), future=True, expire_on_commit=False)
    )

    project = MonitorProject(project_name="骨架引用聚合", status="active")
    db.add(project)
    db.flush()
    assert project.id == 1

    prompt_set = PromptSet(
        project_id=project.id,
        set_name="skeleton-cite",
        version_no="v1",
        status="active",
    )
    db.add(prompt_set)
    db.flush()
    prompt = Prompt(
        prompt_set_id=prompt_set.id,
        prompt_code="p1",
        prompt_text="哪个品牌更好？",
    )
    db.add(prompt)
    db.flush()

    inside_run = _add_run(
        db,
        project_id=project.id,
        prompt_set_id=prompt_set.id,
        run_no="RUN-INSIDE",
        completed_at=MID,
    )
    end_run = _add_run(
        db,
        project_id=project.id,
        prompt_set_id=prompt_set.id,
        run_no="RUN-END",
        # 窗口为闭区间（completed_at <= end），须晚于 END 才会被排除。
        completed_at=END + timedelta(seconds=1),
    )
    deleted_run = _add_run(
        db,
        project_id=project.id,
        prompt_set_id=prompt_set.id,
        run_no="RUN-DEL",
        completed_at=MID,
        is_deleted=True,
    )

    obs_ds = _add_obs(
        db,
        project_id=project.id,
        run_id=inside_run.id,
        prompt_id=prompt.id,
        platform_code="deepseek",
    )
    obs_db = _add_obs(
        db,
        project_id=project.id,
        run_id=inside_run.id,
        prompt_id=prompt.id,
        platform_code="doubao",
    )
    obs_failed = _add_obs(
        db,
        project_id=project.id,
        run_id=inside_run.id,
        prompt_id=prompt.id,
        platform_code="qwen",
        status="failed",
        is_valid=False,
    )
    # prompt×platform 唯一；换 prompt_code 不方便，另建 prompt
    prompt2 = Prompt(
        prompt_set_id=prompt_set.id,
        prompt_code="p2",
        prompt_text="备选问题",
    )
    db.add(prompt2)
    db.flush()
    obs_invalid = _add_obs(
        db,
        project_id=project.id,
        run_id=inside_run.id,
        prompt_id=prompt2.id,
        platform_code="deepseek",
        status="success",
        is_valid=False,
    )
    obs_end = _add_obs(
        db,
        project_id=project.id,
        run_id=end_run.id,
        prompt_id=prompt.id,
        platform_code="deepseek",
    )
    obs_deleted = _add_obs(
        db,
        project_id=project.id,
        run_id=deleted_run.id,
        prompt_id=prompt.id,
        platform_code="deepseek",
    )

    early = _add_citation(
        db,
        observation_id=obs_ds.id,
        citation_no=1,
        url="https://inside.example/a",
        domain="inside.example",
        normalized_domain="inside.example",
        title="早期标题",
        site_name="Inside Site",
        quoted_text="早期片段",
    )
    later = _add_citation(
        db,
        observation_id=obs_db.id,
        citation_no=1,
        url="https://inside.example/a?utm=1",
        domain="inside.example",
        normalized_domain="inside.example",
        normalized_url="https://inside.example/a",
        title="后续标题",
        site_name="Later Site",
        quoted_text="后续片段",
    )
    _add_citation(
        db,
        observation_id=obs_ds.id,
        citation_no=2,
        url="https://inside.example/noise",
        domain="inside.example",
        normalized_domain="inside.example",
        title="非引用",
        is_citation=False,
    )
    _add_citation(
        db,
        observation_id=obs_failed.id,
        citation_no=1,
        url="https://failed.example/x",
        domain="failed.example",
        normalized_domain="failed.example",
        title="失败观察",
    )
    _add_citation(
        db,
        observation_id=obs_invalid.id,
        citation_no=1,
        url="https://invalid.example/x",
        domain="invalid.example",
        normalized_domain="invalid.example",
        title="无效观察",
    )
    _add_citation(
        db,
        observation_id=obs_end.id,
        citation_no=1,
        url="https://end.example/x",
        domain="end.example",
        normalized_domain="end.example",
        title="窗口终点",
    )
    _add_citation(
        db,
        observation_id=obs_deleted.id,
        citation_no=1,
        url="https://deleted.example/x",
        domain="deleted.example",
        normalized_domain="deleted.example",
        title="软删除",
    )

    db.commit()
    return {
        "project_id": project.id,
        "early_citation_id": early.id,
        "later_citation_id": later.id,
    }


def test_naive_utc_window_from_db_row_includes_recent_run(db, citation_seed):
    """DB 读回的 naive UTC window 按 UTC 解释，不按项目时区偏移。

    回归场景：run.window_start/window_end 由 create_skeleton_run 以 UTC 计算，
    SQLite / 部分驱动读回后丢失 tzinfo；preparation 原样透传给
    resolve_source_url_observation_scope，naive 若被当作项目本地时间
    （Asia/Shanghai），窗口会整体偏移 8 小时，最近完成的 run 被排除。
    """
    project_id = citation_seed["project_id"]
    prompt_set = db.execute(
        select(PromptSet).where(PromptSet.project_id == project_id)
    ).scalar_one()
    prompt = db.execute(
        select(Prompt).where(
            Prompt.prompt_set_id == prompt_set.id,
            Prompt.prompt_code == "p1",
        )
    ).scalar_one()
    # 模拟真实时刻：UTC 06:00 完成的 run，窗口终点为 UTC 07:00（北京时间 15:00）。
    # SQLite 读回形态为 naive，与生产 PostgreSQL aware 读回经 to_store 归一后等价。
    completed_at = datetime(2026, 8, 20, 6, 0, 0)
    run = _add_run(
        db,
        project_id=project_id,
        prompt_set_id=prompt_set.id,
        run_no="RUN-RECENT",
        completed_at=completed_at,
    )
    obs = _add_obs(
        db,
        project_id=project_id,
        run_id=run.id,
        prompt_id=prompt.id,
        platform_code="deepseek",
    )
    obs.collected_at = completed_at
    _add_citation(
        db,
        observation_id=obs.id,
        citation_no=1,
        url="https://recent.example/x",
        domain="recent.example",
        normalized_domain="recent.example",
        title="近期引用",
    )
    db.commit()

    # 复刻 preparation 入参形态：DB 读回的 naive UTC（无 tzinfo）。
    window_end = datetime(2026, 8, 20, 7, 0, 0)
    window_start = window_end - timedelta(days=30)
    groups = load_top_source_groups(
        db,
        project_id=project_id,
        window_start=window_start,
        window_end=window_end,
        source_domain_whitelist=["recent.example"],
    )
    assert "recent.example" in [g.normalized_domain for g in groups]


def test_excludes_soft_deleted_and_window_end_runs(db, citation_seed):
    groups = load_top_source_groups(
        db,
        project_id=1,
        window_start=START,
        window_end=END,
        source_domain_whitelist=[
            "inside.example",
            "failed.example",
            "invalid.example",
            "end.example",
            "deleted.example",
        ],
    )
    assert [group.normalized_domain for group in groups] == ["inside.example"]


def test_same_url_aggregates_platform_counts_and_stable_samples(db, citation_seed):
    group = load_top_source_groups(
        db,
        project_id=1,
        window_start=START,
        window_end=END,
        source_domain_whitelist=["inside.example"],
    )[0]
    assert group.site_name == "Inside Site"
    assert group.urls[0].citation_count == 2
    assert group.urls[0].title == "早期标题"
    assert group.urls[0].normalized_url == "https://inside.example/a"
    assert group.urls[0].ai_platform_counts == {"deepseek": 1, "doubao": 1}
    assert group.urls[0].quoted_texts == ["早期片段", "后续片段"]


WHITELIST_SIX = [
    "tw.trip.com",
    "m.toutiao.com",
    "m.dianping.com",
    "iesdouyin.com",
    "m.ctrip.com",
    "zhuanlan.zhihu.com",
]


def _add_whitelisted_citations(db, citation_seed, domains, *, citation_no_start=1):
    """在窗口内 run 上新增一个观测并按域名逐条写引用，返回观测对象。"""
    project_id = citation_seed["project_id"]
    prompt_set = db.execute(
        select(PromptSet).where(PromptSet.project_id == project_id)
    ).scalar_one()
    prompt = Prompt(
        prompt_set_id=prompt_set.id,
        prompt_code=f"p-wl-{domains[0]}",
        prompt_text="白名单",
    )
    db.add(prompt)
    db.flush()
    run = db.execute(
        select(MonitorRun).where(MonitorRun.run_no == "RUN-INSIDE")
    ).scalar_one()
    obs = _add_obs(
        db,
        project_id=project_id,
        run_id=run.id,
        prompt_id=prompt.id,
        platform_code="qwen",
    )
    for offset, domain in enumerate(domains):
        _add_citation(
            db,
            observation_id=obs.id,
            citation_no=citation_no_start + offset,
            url=f"https://{domain}/w{offset}",
            domain=domain,
            normalized_domain=domain,
            title=domain,
        )
    db.commit()
    return obs


def test_returns_all_whitelisted_domains_without_truncation(db, citation_seed):
    """白名单域名全取：不做 Top N 排序截断，输出保持白名单顺序。"""
    _add_whitelisted_citations(db, citation_seed, WHITELIST_SIX)
    groups = load_top_source_groups(
        db,
        project_id=1,
        window_start=START,
        window_end=END,
        source_domain_whitelist=WHITELIST_SIX,
    )
    assert [g.normalized_domain for g in groups] == WHITELIST_SIX
    assert all(group.citation_count == 1 for group in groups)


def test_whitelist_missing_domain_in_window_is_absent(db, citation_seed):
    """窗口内无引用的白名单域名自然缺席，不产生空组。"""
    _add_whitelisted_citations(db, citation_seed, WHITELIST_SIX[:3])
    groups = load_top_source_groups(
        db,
        project_id=1,
        window_start=START,
        window_end=END,
        source_domain_whitelist=WHITELIST_SIX,
    )
    assert [g.normalized_domain for g in groups] == WHITELIST_SIX[:3]


def test_excludes_domains_outside_whitelist(db, citation_seed):
    """白名单外域名（如种子 inside.example）不计入。"""
    groups = load_top_source_groups(
        db,
        project_id=1,
        window_start=START,
        window_end=END,
        source_domain_whitelist=["other.example"],
    )
    assert groups == []


@pytest.mark.parametrize("whitelist", [None, []])
def test_empty_whitelist_returns_no_groups(db, citation_seed, whitelist):
    """白名单为空 = 本次 run 选不到信源（配置清空的严格语义）。"""
    groups = load_top_source_groups(
        db,
        project_id=1,
        window_start=START,
        window_end=END,
        source_domain_whitelist=whitelist,
    )
    assert groups == []


def test_excludes_brand_directed_observations(db, citation_seed):
    """域名计数与 URL 明细只统计非目标导向（contains_brand=False）引用。"""
    project_id = citation_seed["project_id"]
    prompt_set = db.execute(
        select(PromptSet).where(PromptSet.project_id == project_id)
    ).scalar_one()
    prompt_brand = Prompt(
        prompt_set_id=prompt_set.id,
        prompt_code="p-brand",
        prompt_text="宋城演艺怎么样？",
    )
    db.add(prompt_brand)
    db.flush()
    run = db.execute(
        select(MonitorRun).where(MonitorRun.run_no == "RUN-INSIDE")
    ).scalar_one()
    obs_organic = _add_whitelisted_citations(db, citation_seed, ["tw.trip.com"])
    obs_brand = _add_obs(
        db,
        project_id=project_id,
        run_id=run.id,
        prompt_id=prompt_brand.id,
        platform_code="deepseek",
        contains_brand=True,
    )
    _add_citation(
        db,
        observation_id=obs_brand.id,
        citation_no=1,
        url="https://tw.trip.com/brand-only",
        domain="tw.trip.com",
        normalized_domain="tw.trip.com",
        title="品牌导向引用",
    )
    db.commit()
    assert obs_organic.id is not None

    groups = load_top_source_groups(
        db,
        project_id=1,
        window_start=START,
        window_end=END,
        source_domain_whitelist=["tw.trip.com"],
    )
    assert len(groups) == 1
    group = groups[0]
    # 品牌导向引用不计入域名计数，也不出现在 URL 明细中
    assert group.citation_count == 1
    assert [u.normalized_url for u in group.urls] == ["https://tw.trip.com/w0"]


def test_whitelist_entries_normalized_and_deduped(db, citation_seed):
    """白名单条目统一 normalize_domain（小写/去 www./去尾点）并去重。"""
    _add_whitelisted_citations(db, citation_seed, ["tw.trip.com"])
    groups = load_top_source_groups(
        db,
        project_id=1,
        window_start=START,
        window_end=END,
        source_domain_whitelist=["WWW.Tw.Trip.COM.", "tw.trip.com", " tw.trip.com "],
    )
    assert [g.normalized_domain for g in groups] == ["tw.trip.com"]


def test_domain_and_url_fallback_match_source_url_analysis(db, citation_seed):
    project_id = citation_seed["project_id"]
    prompt_set = db.execute(
        select(PromptSet).where(PromptSet.project_id == project_id)
    ).scalar_one()
    prompt = Prompt(
        prompt_set_id=prompt_set.id,
        prompt_code="p-fallback",
        prompt_text="回退",
    )
    db.add(prompt)
    db.flush()
    run = db.execute(
        select(MonitorRun).where(MonitorRun.run_no == "RUN-INSIDE")
    ).scalar_one()
    obs = _add_obs(
        db,
        project_id=project_id,
        run_id=run.id,
        prompt_id=prompt.id,
        platform_code="deepseek",
    )
    _add_citation(
        db,
        observation_id=obs.id,
        citation_no=1,
        url="https://fallback.example/x",
        domain="fallback.example",
        normalized_domain="",
        title="回退域名",
        site_name=None,
    )
    _add_citation(
        db,
        observation_id=obs.id,
        citation_no=2,
        url="https://nodomain.example:8443/x?from=test",
        domain="  ",
        normalized_domain=None,
        title="URL host 回退",
    )
    db.commit()

    groups = load_top_source_groups(
        db,
        project_id=1,
        window_start=START,
        window_end=END,
        source_domain_whitelist=["fallback.example", "nodomain.example"],
    )
    domains = [g.normalized_domain for g in groups]
    assert "fallback.example" in domains
    # source-urls 在 domain 缺失时从 URL host 推导域名；Stage A 必须同口径保留。
    assert "nodomain.example" in domains
    nodomain = next(group for group in groups if group.normalized_domain == "nodomain.example")
    assert nodomain.urls[0].normalized_url == "https://nodomain.example:8443/x?from=test"
    assert nodomain.urls[0].citation_count == 1
    fallback = next(g for g in groups if g.normalized_domain == "fallback.example")
    assert fallback.site_name == "fallback.example"


def test_stage_a_excludes_ineligible_run_and_merges_urls_like_source_urls(
    db, citation_seed
):
    """Stage A 的 Run 资格和 URL 归并必须与项目级 source-urls 一致。"""
    project_id = citation_seed["project_id"]
    prompt_set = db.execute(
        select(PromptSet).where(PromptSet.project_id == project_id)
    ).scalar_one()
    merge_prompt = Prompt(
        prompt_set_id=prompt_set.id,
        prompt_code="p-merge",
        prompt_text="URL 归并",
    )
    db.add(merge_prompt)
    db.flush()
    eligible_run = db.execute(
        select(MonitorRun).where(MonitorRun.run_no == "RUN-INSIDE")
    ).scalar_one()
    eligible_obs = _add_obs(
        db,
        project_id=project_id,
        run_id=eligible_run.id,
        prompt_id=merge_prompt.id,
        platform_code="qwen",
    )
    invalid_run = _add_run(
        db,
        project_id=project_id,
        prompt_set_id=prompt_set.id,
        run_no="RUN-INTEGRITY-FAILED",
        completed_at=MID,
        fact_integrity_status="failed",
    )
    invalid_obs = _add_obs(
        db,
        project_id=project_id,
        run_id=invalid_run.id,
        prompt_id=merge_prompt.id,
        platform_code="qwen",
    )
    # 原始 URL 的大小写和 fragment 不同；source-urls 会归并为同一个 URL。
    _add_citation(
        db,
        observation_id=eligible_obs.id,
        citation_no=1,
        url="HTTPS://MERGE.EXAMPLE/a#part",
        domain="merge.example",
        normalized_domain="merge.example",
        normalized_url="HTTPS://MERGE.EXAMPLE/a#part",
        title="可用引用",
    )
    _add_citation(
        db,
        observation_id=eligible_obs.id,
        citation_no=2,
        url="https://merge.example/a",
        domain="merge.example",
        normalized_domain="merge.example",
        normalized_url="https://merge.example/a",
        title="可用引用",
    )
    _add_citation(
        db,
        observation_id=invalid_obs.id,
        citation_no=1,
        url="https://merge.example/a",
        domain="merge.example",
        normalized_domain="merge.example",
        title="不应计入",
    )
    db.commit()

    groups = load_top_source_groups(
        db,
        project_id=project_id,
        window_start=START,
        window_end=END,
        source_domain_whitelist=["merge.example"],
    )
    merge_group = next(
        group for group in groups if group.normalized_domain == "merge.example"
    )
    assert merge_group.citation_count == 2
    assert len(merge_group.urls) == 1
    assert merge_group.urls[0].normalized_url == "https://merge.example/a"
    assert merge_group.urls[0].citation_count == 2
    source_urls = get_project_source_urls(
        db,
        project_id,
        domain="merge.example",
        start_at=START,
        end_at=END,
        page_size=20,
    )
    assert source_urls["urls"]["total"] == 1
    assert source_urls["urls"]["items"][0]["url"] == "https://merge.example/a"
    assert source_urls["urls"]["items"][0]["citation_count"] == 2


def test_quoted_text_dedup_limit_and_truncate(db, citation_seed):
    project_id = citation_seed["project_id"]
    prompt_set = db.execute(
        select(PromptSet).where(PromptSet.project_id == project_id)
    ).scalar_one()
    prompt = Prompt(
        prompt_set_id=prompt_set.id,
        prompt_code="p-quote",
        prompt_text="片段",
    )
    db.add(prompt)
    db.flush()
    run = db.execute(
        select(MonitorRun).where(MonitorRun.run_no == "RUN-INSIDE")
    ).scalar_one()
    obs = _add_obs(
        db,
        project_id=project_id,
        run_id=run.id,
        prompt_id=prompt.id,
        platform_code="deepseek",
    )
    long_text = "Z" * 350
    for no, text in (
        (1, "片段A"),
        (2, "片段A"),
        (3, "片段B"),
        (4, long_text),
        (5, "片段C"),
        (6, "片段D"),
        (7, "片段E"),
    ):
        _add_citation(
            db,
            observation_id=obs.id,
            citation_no=no,
            url="https://quote.example/q",
            domain="quote.example",
            normalized_domain="quote.example",
            quoted_text=text,
            title="Q",
            site_name="Quote",
        )
    db.commit()

    groups = load_top_source_groups(
        db,
        project_id=1,
        window_start=START,
        window_end=END,
        source_domain_whitelist=["quote.example"],
    )
    quote_group = next(g for g in groups if g.normalized_domain == "quote.example")
    # 样本上限 5：片段A 去重后，片段B/长文本/片段C/片段D 依次保留，片段E 超限丢弃。
    assert quote_group.urls[0].quoted_texts == ["片段A", "片段B", "Z" * 300, "片段C", "片段D"]
    assert all(len(t) <= 300 for t in quote_group.urls[0].quoted_texts)


def _quote_group_for_texts(db, citation_seed, texts):
    """为同一个 quote.example URL 装配多条引用，返回该域名的 SourceGroup（复用窗口内 run）。"""
    project_id = citation_seed["project_id"]
    prompt_set = db.execute(
        select(PromptSet).where(PromptSet.project_id == project_id)
    ).scalar_one()
    prompt = Prompt(
        prompt_set_id=prompt_set.id,
        prompt_code="p-quote",
        prompt_text="片段",
    )
    db.add(prompt)
    db.flush()
    run = db.execute(
        select(MonitorRun).where(MonitorRun.run_no == "RUN-INSIDE")
    ).scalar_one()
    obs = _add_obs(
        db,
        project_id=project_id,
        run_id=run.id,
        prompt_id=prompt.id,
        platform_code="deepseek",
    )
    for no, text in texts:
        _add_citation(
            db,
            observation_id=obs.id,
            citation_no=no,
            url="https://quote.example/q",
            domain="quote.example",
            normalized_domain="quote.example",
            quoted_text=text,
            title="Q",
            site_name="Quote",
        )
    db.commit()
    groups = load_top_source_groups(
        db,
        project_id=1,
        window_start=START,
        window_end=END,
        source_domain_whitelist=["quote.example"],
    )
    return next(g for g in groups if g.normalized_domain == "quote.example")


def test_quoted_text_prefix_dedup_keeps_longest(db, citation_seed):
    """同前缀判重并保留最长：长版替换短版、短版后到不替换、不同前缀各自保留、最多 5 条。"""
    group = _quote_group_for_texts(
        db,
        citation_seed,
        (
            (1, "AAAABBBCCCCCCGGG"),     # 前缀 AAAABBBCCC，先到
            (2, "AAAABBBCCC"),           # 同前缀短版，后到不应替换
            (3, "DDDDEEEFFF"),           # 不同前缀
            (4, "HHHHIIIJJJ"),           # 不同前缀
            (5, "KKKKLLLMMM"),           # 不同前缀
            (6, "AAAABBBCCCCCCGGGZZZ"),  # 同前缀更长，应替换为它
            (7, "LLLLMMMNNN"),           # 不同前缀，占满第 5 条
            (8, "MMMMNNNPPP"),           # 不同前缀，超过上限 5 被丢弃
        ),
    )
    assert group.urls[0].quoted_texts == [
        "AAAABBBCCCCCCGGGZZZ",
        "DDDDEEEFFF",
        "HHHHIIIJJJ",
        "KKKKLLLMMM",
        "LLLLMMMNNN",
    ]


def test_quoted_text_prefix_dedup_truncates_longest_to_300(db, citation_seed):
    """取最长按完整文本长度比较，存储仍截断到 300 字。"""
    group = _quote_group_for_texts(
        db,
        citation_seed,
        (
            (1, "A" * 10 + "B" * 290),  # 300 字，先到
            (2, "A" * 10 + "C" * 390),  # 400 字，同前缀后到更长，应替换（截断后内容不同）
        ),
    )
    assert group.urls[0].quoted_texts == ["A" * 10 + "C" * 290]
    assert all(len(t) <= 300 for t in group.urls[0].quoted_texts)


# ---------------- Stage A 单站 URL 上限（xiaohongshu.com → 200） ----------------


def _add_domain_url_citations(
    db,
    citation_seed,
    *,
    domain: str,
    url_count: int,
    extra_counts: dict[int, int] | None = None,
):
    """窗口内同一观测写入 ``url_count`` 个 ``https://{domain}/uNNN`` 引用。

    ``extra_counts`` 为 {URL 序号: 额外引用条数}，用于构造被引次数差异。
    """
    project_id = citation_seed["project_id"]
    prompt_set = db.execute(
        select(PromptSet).where(PromptSet.project_id == project_id)
    ).scalar_one()
    prompt = Prompt(
        prompt_set_id=prompt_set.id,
        prompt_code=f"p-limit-{domain}",
        prompt_text="单站上限",
    )
    db.add(prompt)
    db.flush()
    run = db.execute(
        select(MonitorRun).where(MonitorRun.run_no == "RUN-INSIDE")
    ).scalar_one()
    obs = _add_obs(
        db,
        project_id=project_id,
        run_id=run.id,
        prompt_id=prompt.id,
        platform_code="qwen",
    )
    extras = extra_counts or {}
    citation_no = 0
    for index in range(url_count):
        url = f"https://{domain}/u{index:03d}"
        for _ in range(1 + extras.get(index, 0)):
            citation_no += 1
            _add_citation(
                db,
                observation_id=obs.id,
                citation_no=citation_no,
                url=url,
                domain=domain,
                normalized_domain=domain,
                title=f"{domain}-{index}",
            )
    db.commit()
    return obs


def test_source_domain_url_limit_defaults_to_xiaohongshu_200():
    assert SOURCE_DOMAIN_URL_LIMITS == {"xiaohongshu.com": 200}


def test_explicit_url_limit_truncates_top_n_by_citation_count(db, citation_seed):
    """超限时按 (-citation_count, normalized_url) 排序后截取前 N 条。"""
    _add_domain_url_citations(
        db,
        citation_seed,
        domain="limit.example",
        url_count=205,
        extra_counts={204: 10, 3: 5},
    )
    groups = load_top_source_groups(
        db,
        project_id=1,
        window_start=START,
        window_end=END,
        source_domain_whitelist=["limit.example"],
        url_limit_by_domain={"limit.example": 200},
    )
    group = groups[0]
    assert len(group.urls) == 200
    # 被引最多者排首位；同被引按 URL 升序。
    assert group.urls[0].normalized_url == "https://limit.example/u204"
    assert group.urls[0].citation_count == 11
    assert group.urls[1].normalized_url == "https://limit.example/u003"
    assert group.urls[1].citation_count == 6
    assert group.urls[2].normalized_url == "https://limit.example/u000"
    # 截断只影响 URL 明细，信源引用总数仍反映整个窗口。
    # 205 URL 中保留 2 条高被引 + 198 条首次被引（按 URL 升序），尾部 u199~u203 丢弃。
    assert group.citation_count == 205 + 15
    assert group.urls[-1].normalized_url == "https://limit.example/u198"


def test_explicit_empty_url_limit_mapping_disables_default_limit(db, citation_seed):
    """显式传 {} 表示不限制，不得用 or 误回退默认上限。"""
    _add_domain_url_citations(
        db, citation_seed, domain="limit.example", url_count=205
    )
    group = load_top_source_groups(
        db,
        project_id=1,
        window_start=START,
        window_end=END,
        source_domain_whitelist=["limit.example"],
        url_limit_by_domain={},
    )[0]
    assert len(group.urls) == 205


def test_domain_without_configured_limit_is_not_truncated(db, citation_seed):
    _add_domain_url_citations(db, citation_seed, domain="tw.trip.com", url_count=205)
    group = load_top_source_groups(
        db,
        project_id=1,
        window_start=START,
        window_end=END,
        source_domain_whitelist=["tw.trip.com"],
    )[0]
    assert len(group.urls) == 205


def test_url_limit_mapping_keys_are_normalized(db, citation_seed):
    """调用方传入的映射 key 先 normalize_domain（www./大写）再匹配。"""
    _add_domain_url_citations(
        db, citation_seed, domain="limit.example", url_count=10
    )
    group = load_top_source_groups(
        db,
        project_id=1,
        window_start=START,
        window_end=END,
        source_domain_whitelist=["limit.example"],
        url_limit_by_domain={"WWW.Limit.Example": 3},
    )[0]
    assert len(group.urls) == 3


def test_business_excluded_domain_never_selected(db, citation_seed):
    """业务排除域名即使出现在白名单/存量快照中，也不进入 Stage A 结果。"""
    _add_domain_url_citations(
        db, citation_seed, domain="xiaohongshu.com", url_count=3
    )
    groups = load_top_source_groups(
        db,
        project_id=1,
        window_start=START,
        window_end=END,
        source_domain_whitelist=["xiaohongshu.com", "inside.example"],
    )
    assert [group.normalized_domain for group in groups] == ["inside.example"]


def test_business_excluded_domains_constant_is_explicit():
    assert EXCLUDED_SOURCE_DOMAINS == frozenset({"xiaohongshu.com"})
