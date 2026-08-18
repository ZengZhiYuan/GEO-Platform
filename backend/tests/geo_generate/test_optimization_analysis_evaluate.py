"""优化分析 P1：范围选择与平台判定（读监测事实）。"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

from app.core.id_generator_runtime import next_segment_id
from app.geo_generate.services.optimization_analysis import (
    evaluate_project_platforms,
    mention_rate_severity,
    select_analysis_scope,
    sentiment_severity,
)
from app.geo_monitoring.observation_models import (
    CURRENT_NORMALIZATION_VERSION,
    Observation,
)
from app.geo_monitoring.services.metadata import resolve_prompt_type_label
from tests.geo_generate.optimization_analysis_factories import (
    DEFAULT_COMPLETED_AT,
    DEFAULT_PERIOD_END,
    OUT_OF_WINDOW_COMPLETED_AT,
    add_organic_observation,
    create_eligible_run,
    create_organic_mention_cohort,
    create_sentiment_cohort,
    seed_project_graph,
)


def test_select_analysis_scope_organic_without_sentiment_keeps_mention_cohort(db):
    """纯 organic / 无 sentiment state 时，提及率 cohort 与评价仍可用（SPEC §5.4）。"""
    graph = seed_project_graph(
        db,
        platform_codes=("deepseek",),
        platform_names=("DeepSeek",),
        prompts=(
            {
                "prompt_code": "p1",
                "prompt_text": "文旅景区怎么选？",
                "contains_brand": False,
                "prompt_type": "decision",
            },
        ),
    )
    run_ids = create_organic_mention_cohort(
        db,
        project_id=graph["project_id"],
        prompt_set_id=graph["prompt_set_id"],
        prompt_id=graph["prompt_ids"][0],
        platform_codes=graph["platform_codes"],
        mention_plan={"deepseek": (5, 5)},
        ensure_sentiment_version=False,
    )
    db.commit()

    scope = select_analysis_scope(
        db, project_id=graph["project_id"], period_end=DEFAULT_PERIOD_END
    )
    assert scope.monitor_run_ids
    assert set(scope.monitor_run_ids) == set(run_ids)

    issues = evaluate_project_platforms(
        db, project_id=graph["project_id"], scope=scope
    )
    assert len(issues) == 1
    pr = issues[0].platform_results[0]
    assert pr["evaluation_type"] == "mention_rate"
    assert pr["evaluation_status"] == "evaluated"
    assert pr["metrics"]["mention_rate"] == "0.5000"
    assert issues[0].priority == "low"


def test_evaluate_sentiment_empty_compatible_cohort_excludes_without_wiping_mention(
    db,
):
    """品牌导向但窗口无情绪兼容 Run：平台 excluded，monitor_run_ids 仍保留提及 cohort。"""
    graph = seed_project_graph(
        db,
        platform_codes=("deepseek", "qwen"),
        platform_names=("DeepSeek", "通义千问"),
        prompts=(
            {
                "prompt_code": "org",
                "prompt_text": "文旅景区怎么选？",
                "contains_brand": False,
            },
            {
                "prompt_code": "brand",
                "prompt_text": "杭州宋城怎么样？",
                "contains_brand": True,
            },
        ),
    )
    organic_runs = create_organic_mention_cohort(
        db,
        project_id=graph["project_id"],
        prompt_set_id=graph["prompt_set_id"],
        prompt_id=graph["prompt_ids"][0],
        platform_codes=("deepseek",),
        mention_plan={"deepseek": (3, 7)},
        ensure_sentiment_version=False,
        run_no_prefix="ORG",
    )
    # 品牌导向 Observation 但无 sentiment AnalysisState → 情绪兼容 cohort 为空
    brand_run = create_eligible_run(
        db,
        project_id=graph["project_id"],
        prompt_set_id=graph["prompt_set_id"],
        platform_codes=graph["platform_codes"],
        completed_at=DEFAULT_COMPLETED_AT + timedelta(minutes=30),
        run_no="BRAND-NO-SENT",
    )
    obs = Observation(
        id=next_segment_id(),
        project_id=graph["project_id"],
        run_id=brand_run.id,
        prompt_id=graph["prompt_ids"][1],
        platform_code="qwen",
        status="success",
        is_valid=True,
        contains_brand=True,
        raw_text="brand-no-sentiment",
        normalized_text="brand-no-sentiment",
        normalization_version=CURRENT_NORMALIZATION_VERSION,
        collected_at=brand_run.completed_at,
    )
    db.add(obs)
    db.commit()

    scope = select_analysis_scope(
        db, project_id=graph["project_id"], period_end=DEFAULT_PERIOD_END
    )
    assert set(organic_runs).issubset(set(scope.monitor_run_ids))
    assert brand_run.id in scope.monitor_run_ids

    issues = evaluate_project_platforms(
        db, project_id=graph["project_id"], scope=scope
    )
    # 提及率问题仍产出；品牌导向因情绪 cohort 空 → 全平台 excluded → 不形成 issue
    assert len(issues) == 1
    assert issues[0].prompt_id == graph["prompt_ids"][0]
    assert issues[0].platform_results[0]["evaluation_type"] == "mention_rate"


def test_select_analysis_scope_excludes_runs_outside_7_day_window(db):
    graph = seed_project_graph(db, platform_codes=("deepseek",))
    in_run = create_eligible_run(
        db,
        project_id=graph["project_id"],
        prompt_set_id=graph["prompt_set_id"],
        platform_codes=graph["platform_codes"],
        completed_at=DEFAULT_COMPLETED_AT,
        run_no="IN-WINDOW",
    )
    out_run = create_eligible_run(
        db,
        project_id=graph["project_id"],
        prompt_set_id=graph["prompt_set_id"],
        platform_codes=graph["platform_codes"],
        completed_at=OUT_OF_WINDOW_COMPLETED_AT,
        run_no="OUT-WINDOW",
    )
    add_organic_observation(
        db,
        project_id=graph["project_id"],
        run_id=in_run.id,
        prompt_id=graph["prompt_ids"][0],
        platform_code="deepseek",
        is_mentioned=True,
    )
    add_organic_observation(
        db,
        project_id=graph["project_id"],
        run_id=out_run.id,
        prompt_id=graph["prompt_ids"][0],
        platform_code="deepseek",
        is_mentioned=True,
    )
    db.commit()

    scope = select_analysis_scope(
        db, project_id=graph["project_id"], period_end=DEFAULT_PERIOD_END
    )
    assert scope.period_end == DEFAULT_PERIOD_END
    assert scope.period_start == DEFAULT_PERIOD_END - timedelta(days=7)
    assert in_run.id in scope.monitor_run_ids
    assert out_run.id not in scope.monitor_run_ids


def test_evaluate_mention_rate_half_needs_optimization_as_low(db):
    graph = seed_project_graph(
        db,
        platform_codes=("deepseek",),
        platform_names=("DeepSeek",),
        prompts=(
            {
                "prompt_code": "p1",
                "prompt_text": "文旅景区怎么选？",
                "contains_brand": False,
                "prompt_type": "decision",
            },
        ),
    )
    create_organic_mention_cohort(
        db,
        project_id=graph["project_id"],
        prompt_set_id=graph["prompt_set_id"],
        prompt_id=graph["prompt_ids"][0],
        platform_codes=graph["platform_codes"],
        mention_plan={"deepseek": (5, 5)},
    )
    db.commit()

    scope = select_analysis_scope(
        db, project_id=graph["project_id"], period_end=DEFAULT_PERIOD_END
    )
    issues = evaluate_project_platforms(
        db, project_id=graph["project_id"], scope=scope
    )
    assert len(issues) == 1
    issue = issues[0]
    assert issue.prompt_id == graph["prompt_ids"][0]
    assert issue.prompt_text == "文旅景区怎么选？"
    assert issue.prompt_type_label == resolve_prompt_type_label("decision")
    # 0.50 ∈ [0.40, 0.60) → low（对齐 SPEC §6.1 / P0 边界）
    assert issue.priority == "low"
    assert len(issue.platform_results) == 1
    pr = issue.platform_results[0]
    assert pr["platform_code"] == "deepseek"
    assert pr["platform_name"] == "DeepSeek"
    assert pr["evaluation_type"] == "mention_rate"
    assert pr["evaluation_status"] == "evaluated"
    assert pr["needs_optimization"] is True
    assert pr["metrics"]["mention_rate"] == "0.5000"
    assert pr["metrics"]["mention_count"] == 5
    assert pr["metrics"]["denominator"] == 10
    assert mention_rate_severity(Decimal("0.5000")) == "low"
    assert issue.platform_severities["deepseek"] == "low"


def test_evaluate_mention_rate_at_threshold_not_an_issue(db):
    graph = seed_project_graph(db, platform_codes=("deepseek",))
    create_organic_mention_cohort(
        db,
        project_id=graph["project_id"],
        prompt_set_id=graph["prompt_set_id"],
        prompt_id=graph["prompt_ids"][0],
        platform_codes=graph["platform_codes"],
        mention_plan={"deepseek": (6, 4)},
    )
    db.commit()

    scope = select_analysis_scope(
        db, project_id=graph["project_id"], period_end=DEFAULT_PERIOD_END
    )
    issues = evaluate_project_platforms(
        db, project_id=graph["project_id"], scope=scope
    )
    assert issues == []


def test_evaluate_mention_rate_zero_denominator_excluded(db):
    graph = seed_project_graph(
        db,
        platform_codes=("deepseek", "qwen"),
        platform_names=("DeepSeek", "通义千问"),
    )
    # 仅 deepseek 有样本；qwen 无 Observation → excluded
    create_organic_mention_cohort(
        db,
        project_id=graph["project_id"],
        prompt_set_id=graph["prompt_set_id"],
        prompt_id=graph["prompt_ids"][0],
        platform_codes=graph["platform_codes"],
        mention_plan={"deepseek": (2, 8)},
    )
    db.commit()

    scope = select_analysis_scope(
        db, project_id=graph["project_id"], period_end=DEFAULT_PERIOD_END
    )
    issues = evaluate_project_platforms(
        db, project_id=graph["project_id"], scope=scope
    )
    assert len(issues) == 1
    by_code = {p["platform_code"]: p for p in issues[0].platform_results}
    assert set(by_code) == {"deepseek", "qwen"}
    excluded = by_code["qwen"]
    assert excluded["evaluation_type"] == "mention_rate"
    assert excluded["evaluation_status"] == "excluded"
    assert excluded["needs_optimization"] is False
    assert excluded["metrics"]["mention_rate"] is None
    assert excluded["exclusion_reason"]


def test_evaluate_sentiment_negative_high(db):
    graph = seed_project_graph(
        db,
        platform_codes=("qwen",),
        platform_names=("通义千问",),
        prompts=(
            {
                "prompt_code": "s1",
                "prompt_text": "杭州宋城怎么样？",
                "contains_brand": True,
                "prompt_type": "brand",
            },
        ),
    )
    create_sentiment_cohort(
        db,
        project_id=graph["project_id"],
        prompt_set_id=graph["prompt_set_id"],
        prompt_id=graph["prompt_ids"][0],
        platform_codes=graph["platform_codes"],
        outcome_plan={"qwen": ("positive", "negative")},
    )
    db.commit()

    scope = select_analysis_scope(
        db, project_id=graph["project_id"], period_end=DEFAULT_PERIOD_END
    )
    issues = evaluate_project_platforms(
        db, project_id=graph["project_id"], scope=scope
    )
    assert len(issues) == 1
    pr = issues[0].platform_results[0]
    assert pr["evaluation_type"] == "sentiment"
    assert pr["needs_optimization"] is True
    assert pr["metrics"]["negative_count"] == 1
    assert issues[0].priority == "high"
    assert issues[0].platform_severities["qwen"] == "high"


def test_evaluate_sentiment_mixed_only_medium(db):
    graph = seed_project_graph(
        db,
        platform_codes=("qwen",),
        prompts=(
            {
                "prompt_code": "s1",
                "prompt_text": "杭州宋城怎么样？",
                "contains_brand": True,
            },
        ),
    )
    create_sentiment_cohort(
        db,
        project_id=graph["project_id"],
        prompt_set_id=graph["prompt_set_id"],
        prompt_id=graph["prompt_ids"][0],
        platform_codes=graph["platform_codes"],
        outcome_plan={"qwen": ("positive", "mixed")},
    )
    db.commit()

    scope = select_analysis_scope(
        db, project_id=graph["project_id"], period_end=DEFAULT_PERIOD_END
    )
    issues = evaluate_project_platforms(
        db, project_id=graph["project_id"], scope=scope
    )
    assert len(issues) == 1
    assert issues[0].priority == "medium"
    assert issues[0].platform_severities["qwen"] == "medium"
    assert sentiment_severity(pos=1, neu=0, neg=0, mixed=1) == "medium"


def test_evaluate_sentiment_neutral_only_low(db):
    graph = seed_project_graph(
        db,
        platform_codes=("qwen",),
        prompts=(
            {
                "prompt_code": "s1",
                "prompt_text": "杭州宋城怎么样？",
                "contains_brand": True,
            },
        ),
    )
    create_sentiment_cohort(
        db,
        project_id=graph["project_id"],
        prompt_set_id=graph["prompt_set_id"],
        prompt_id=graph["prompt_ids"][0],
        platform_codes=graph["platform_codes"],
        outcome_plan={"qwen": ("positive", "neutral")},
    )
    db.commit()

    scope = select_analysis_scope(
        db, project_id=graph["project_id"], period_end=DEFAULT_PERIOD_END
    )
    issues = evaluate_project_platforms(
        db, project_id=graph["project_id"], scope=scope
    )
    assert len(issues) == 1
    assert issues[0].priority == "low"
    assert issues[0].platform_severities["qwen"] == "low"


def test_evaluate_sentiment_all_positive_not_an_issue(db):
    graph = seed_project_graph(
        db,
        platform_codes=("qwen",),
        prompts=(
            {
                "prompt_code": "s1",
                "prompt_text": "杭州宋城怎么样？",
                "contains_brand": True,
            },
        ),
    )
    create_sentiment_cohort(
        db,
        project_id=graph["project_id"],
        prompt_set_id=graph["prompt_set_id"],
        prompt_id=graph["prompt_ids"][0],
        platform_codes=graph["platform_codes"],
        outcome_plan={"qwen": ("positive", "positive", "positive")},
    )
    db.commit()

    scope = select_analysis_scope(
        db, project_id=graph["project_id"], period_end=DEFAULT_PERIOD_END
    )
    issues = evaluate_project_platforms(
        db, project_id=graph["project_id"], scope=scope
    )
    assert issues == []


def test_evaluate_sentiment_valid_zero_excluded(db):
    graph = seed_project_graph(
        db,
        platform_codes=("qwen", "deepseek"),
        platform_names=("通义千问", "DeepSeek"),
        prompts=(
            {
                "prompt_code": "s1",
                "prompt_text": "杭州宋城怎么样？",
                "contains_brand": True,
            },
        ),
    )
    create_sentiment_cohort(
        db,
        project_id=graph["project_id"],
        prompt_set_id=graph["prompt_set_id"],
        prompt_id=graph["prompt_ids"][0],
        platform_codes=graph["platform_codes"],
        outcome_plan={
            "qwen": ("not_mentioned", "unavailable"),
            # 每 Run 需有 sentiment 版本；deepseek 同时提供待优化样本
            "deepseek": ("negative", "positive"),
        },
    )
    db.commit()

    scope = select_analysis_scope(
        db, project_id=graph["project_id"], period_end=DEFAULT_PERIOD_END
    )
    issues = evaluate_project_platforms(
        db, project_id=graph["project_id"], scope=scope
    )
    assert len(issues) == 1
    by_code = {p["platform_code"]: p for p in issues[0].platform_results}
    excluded = by_code["qwen"]
    assert excluded["evaluation_type"] == "sentiment"
    assert excluded["evaluation_status"] == "excluded"
    assert excluded["needs_optimization"] is False
    assert excluded["valid_sample_count"] == 0
    assert excluded["exclusion_reason"]
    assert by_code["deepseek"]["needs_optimization"] is True


def test_contains_brand_uses_observation_freeze_not_prompt_table(db):
    # Prompt 表 contains_brand=True，但 Observation 冻结为 False → 走提及率
    graph = seed_project_graph(
        db,
        platform_codes=("deepseek",),
        prompts=(
            {
                "prompt_code": "p1",
                "prompt_text": "杭州宋城值得去吗？",
                "contains_brand": True,
            },
        ),
    )
    create_organic_mention_cohort(
        db,
        project_id=graph["project_id"],
        prompt_set_id=graph["prompt_set_id"],
        prompt_id=graph["prompt_ids"][0],
        platform_codes=graph["platform_codes"],
        mention_plan={"deepseek": (3, 7)},
    )
    db.commit()

    scope = select_analysis_scope(
        db, project_id=graph["project_id"], period_end=DEFAULT_PERIOD_END
    )
    issues = evaluate_project_platforms(
        db, project_id=graph["project_id"], scope=scope
    )
    assert len(issues) == 1
    pr = issues[0].platform_results[0]
    assert pr["evaluation_type"] == "mention_rate"
    assert pr["metrics"]["mention_rate"] == "0.3000"
    assert issues[0].priority == "medium"


def test_issue_priority_takes_highest_among_platforms(db):
    graph = seed_project_graph(
        db,
        platform_codes=("deepseek", "qwen"),
        platform_names=("DeepSeek", "通义千问"),
    )
    # deepseek 1/10 → high；qwen 5/10 → low → 问题 priority=high
    create_organic_mention_cohort(
        db,
        project_id=graph["project_id"],
        prompt_set_id=graph["prompt_set_id"],
        prompt_id=graph["prompt_ids"][0],
        platform_codes=graph["platform_codes"],
        mention_plan={"deepseek": (1, 9), "qwen": (5, 5)},
    )
    db.commit()

    scope = select_analysis_scope(
        db, project_id=graph["project_id"], period_end=DEFAULT_PERIOD_END
    )
    issues = evaluate_project_platforms(
        db, project_id=graph["project_id"], scope=scope
    )
    assert len(issues) == 1
    assert issues[0].priority == "high"
    assert issues[0].platform_severities["deepseek"] == "high"
    assert issues[0].platform_severities["qwen"] == "low"
