"""Task 3: 排除品牌导向问题的核心词 × 平台趋势数据集契约测试。"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import event, select

from app.core.id_generator_runtime import next_segment_id, shutdown_id_generator
from app.geo_monitoring.models import (
    AIPlatform,
    Brand,
    CoreKeyword,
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
)
from app.geo_monitoring.reports.report_trend_dataset import (
    REPORT_TREND_METRIC_CODES,
    ReportTrendFilterGroup,
    build_report_trend_dataset,
)
from app.geo_monitoring.repositories import brand_facts as brand_facts_repo
from app.geo_monitoring.services.brand_scope import configured_metric_key
from app.geo_monitoring.services.observation_scope import (
    ObservationScopeRequest,
    attach_brand_comparison_scope,
    resolve_observation_scope,
)
from tests.geo_monitoring.observation_factories import ensure_fact_tables, init_segment_ids

_TIMEZONE = "Asia/Shanghai"
_GOLDEN_CURRENT_START = date(2026, 9, 8)
_GOLDEN_DAYS = (date(2026, 9, 1), _GOLDEN_CURRENT_START)
_PLATFORM_NAMES = {"qwen": "通义千问", "deepseek": "DeepSeek", "doubao": "豆包"}
_UNCLASSIFIED_VALUE = "0"

# 依赖契约的字面量八指标与顺序（Task 4 只按这八项渲染）。
# 刻意不引用被测模块的常量：常量自身也必须等于该字面量，二者不能相互“自证”。
_CONTRACT_METRIC_CODES = (
    "mention_rate",
    "top1_rate",
    "top3_rate",
    "top10_rate",
    "share_of_voice",
    "average_rank",
    "rank_score",
    "comprehensive_rank",
)


def _eligible_run(
    db,
    *,
    project: MonitorProject,
    prompt_set: PromptSet,
    platform_codes: Sequence[str],
    run_no: str,
    completed_at: datetime,
) -> MonitorRun:
    run = MonitorRun(
        run_no=run_no,
        project_id=project.id,
        prompt_set_id=prompt_set.id,
        prompt_set_version="v1",
        collection_source="official",
        normalization_version=CURRENT_NORMALIZATION_VERSION,
        metric_version=CURRENT_METRIC_VERSION,
        fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
        fact_integrity_status="passed",
        platform_codes=list(platform_codes),
        status="completed",
        collection_status="completed",
        analysis_status="completed",
        completed_at=completed_at,
        finished_at=completed_at,
        total_tasks=len(platform_codes),
        expected_query_count=len(platform_codes),
        succeeded_tasks=len(platform_codes),
        valid_answer_count=len(platform_codes),
    )
    db.add(run)
    db.flush()
    return run


def _answer(
    db,
    *,
    project: MonitorProject,
    run: MonitorRun,
    prompt: Prompt,
    platform_code: str,
    scopes_by_brand_id: dict[int, Any],
    brand_ids: dict[str, int],
    contains_brand: bool = False,
    target_rank: int | None = None,
    competitor_rank: int | None = None,
    competitor2_rank: int | None = None,
) -> Observation:
    """一条有效回答 + 品牌分析成功状态 + 目标/竞品提及事实。"""
    obs = Observation(
        id=next_segment_id(),
        project_id=project.id,
        run_id=run.id,
        prompt_id=prompt.id,
        platform_code=platform_code,
        status="success",
        is_valid=True,
        contains_brand=contains_brand,
        raw_text=f"answer-{prompt.prompt_code}",
        normalized_text=f"answer-{prompt.prompt_code}",
        normalization_version=CURRENT_NORMALIZATION_VERSION,
        collected_at=run.completed_at,
    )
    db.add(obs)
    db.flush()
    db.add(
        ObservationAnalysisState(
            id=next_segment_id(),
            observation_id=obs.id,
            observation_brand_id=None,
            analyzer_code="brand",
            status="success",
            analysis_version=CURRENT_NORMALIZATION_VERSION,
        )
    )
    ranks = {
        "target": target_rank,
        "competitor": competitor_rank,
        "competitor2": competitor2_rank,
    }
    for role, rank_no in ranks.items():
        brand_id = brand_ids.get(role)
        scope = scopes_by_brand_id.get(brand_id) if brand_id is not None else None
        if scope is None:
            continue
        db.add(
            ObservationBrand(
                id=next_segment_id(),
                observation_id=obs.id,
                run_brand_scope_id=scope.id,
                is_mentioned=rank_no is not None,
                mention_count=1 if rank_no is not None else 0,
                first_position=0 if rank_no is not None else None,
                rank_no=rank_no,
                analysis_version=CURRENT_NORMALIZATION_VERSION,
            )
        )
    db.flush()
    return obs


def _seed_project(
    session_factory,
    *,
    prompt_specs: Sequence[tuple[str, str | None]],
    platform_codes: Sequence[str],
    days: Sequence[date],
    answers: Sequence[dict[str, Any]],
    with_competitor2: bool = False,
) -> dict[str, Any]:
    """按显式回答清单构造跨日、跨平台、跨核心词的监测项目并解析合并 scope。"""
    with session_factory() as setup:
        ensure_fact_tables(setup)
        setup.commit()
    init_segment_ids(session_factory)

    with session_factory() as db:
        project = MonitorProject(
            project_name="trend-dataset", status="active", timezone=_TIMEZONE
        )
        db.add(project)
        db.flush()
        brands: dict[str, Brand] = {
            "target": Brand(
                project_id=project.id,
                brand_name="目标品牌",
                brand_type="target",
                status="active",
            ),
            "competitor": Brand(
                project_id=project.id,
                brand_name="竞品A",
                brand_type="competitor",
                status="active",
            ),
        }
        if with_competitor2:
            brands["competitor2"] = Brand(
                project_id=project.id,
                brand_name="竞品B",
                brand_type="competitor",
                status="active",
            )
        db.add_all(list(brands.values()))
        db.flush()
        brand_ids = {role: brand.id for role, brand in brands.items()}

        keywords: dict[str, CoreKeyword] = {}
        for name in sorted(
            {keyword for _code, keyword in prompt_specs if keyword is not None}
        ):
            row = CoreKeyword(project_id=project.id, keyword=name, enabled=True)
            db.add(row)
            db.flush()
            keywords[name] = row

        prompt_set = PromptSet(
            project_id=project.id,
            set_name="trend-dataset",
            version_no="v1",
            status="active",
            prompt_count=len(prompt_specs),
        )
        db.add(prompt_set)
        db.flush()
        prompts: dict[str, Prompt] = {}
        for index, (code, keyword_name) in enumerate(prompt_specs):
            row = Prompt(
                prompt_set_id=prompt_set.id,
                prompt_code=code,
                prompt_text=f"问题 {code}",
                contains_brand=code.startswith("dir"),
                core_keyword_id=(
                    keywords[keyword_name].id if keyword_name is not None else None
                ),
                enabled=True,
                sort_order=index,
            )
            db.add(row)
            db.flush()
            prompts[code] = row

        for code in platform_codes:
            existing = db.execute(
                select(AIPlatform).where(AIPlatform.platform_code == code)
            ).scalar_one_or_none()
            if existing is None:
                db.add(
                    AIPlatform(
                        platform_code=code,
                        platform_name=_PLATFORM_NAMES.get(code, code),
                        adapter_type="openai_compatible",
                        enabled=True,
                    )
                )
            else:
                existing.platform_name = _PLATFORM_NAMES.get(code, code)
        db.flush()

        runs: dict[date, MonitorRun] = {}
        scopes_by_day: dict[date, dict[int, Any]] = {}
        for index, day in enumerate(days):
            run = _eligible_run(
                db,
                project=project,
                prompt_set=prompt_set,
                platform_codes=list(platform_codes),
                run_no=f"TREND-{project.id}-{index + 1:02d}",
                completed_at=datetime(day.year, day.month, day.day, 10, 0, 0),
            )
            runs[day] = run
            scopes_by_day[day] = {
                int(row.configured_brand_id_snapshot): row
                for row in brand_facts_repo.freeze_run_brand_scope(db, run)
                if row.configured_brand_id_snapshot is not None
            }

        for spec in answers:
            day = days[spec["day"]]
            _answer(
                db,
                project=project,
                run=runs[day],
                prompt=prompts[spec["prompt"]],
                platform_code=spec["platform"],
                scopes_by_brand_id=scopes_by_day[day],
                brand_ids=brand_ids,
                contains_brand=spec.get("contains_brand", False),
                target_rank=spec.get("target_rank"),
                competitor_rank=spec.get("competitor_rank"),
                competitor2_rank=spec.get("competitor2_rank"),
            )
        db.commit()

        scope = resolve_observation_scope(
            db,
            ObservationScopeRequest(
                project_id=project.id,
                start_at=datetime.combine(min(days), datetime.min.time()),
                end_at=datetime.combine(
                    max(days) + timedelta(days=1), datetime.min.time()
                ),
                end_exclusive=True,
            ),
        )
        scope = attach_brand_comparison_scope(db, scope)
        return {
            "session_factory": session_factory,
            "project_id": project.id,
            "scope": scope,
            "prompt_set_id": prompt_set.id,
            "prompt_ids": {code: prompt.id for code, prompt in prompts.items()},
            "keyword_ids": {name: row.id for name, row in keywords.items()},
            "brand_ids": brand_ids,
            "target_key": configured_metric_key(brand_ids["target"]),
            "runs": runs,
            "days": tuple(days),
        }


def _groups(seed: dict[str, Any], specs: Sequence[tuple[str, str, Sequence[str]]]):
    return tuple(
        ReportTrendFilterGroup(
            value=value,
            label=label,
            prompt_ids=tuple(seed["prompt_ids"][code] for code in codes),
        )
        for value, label, codes in specs
    )


_GOLDEN_PROMPT_SPECS = (
    ("p31a", "文旅演艺"),
    ("p31b", "文旅演艺"),
    ("p32a", "主题乐园"),
    ("p32b", "主题乐园"),
    ("pnone", None),
    ("dir31", "文旅演艺"),
)

# 对比期（09-01）：目标在核心词 31 × 全平台领先；本期（09-08）：核心词 32 × qwen
# 出现「竞品 A/竞品 B 同分并列第 1、目标第 3」的 1,1,3 名次形态。
_GOLDEN_ANSWERS = (
    {"prompt": "p31a", "platform": "qwen", "day": 0, "target_rank": 1, "competitor_rank": 1},
    {"prompt": "p31b", "platform": "qwen", "day": 0, "target_rank": 3, "competitor_rank": 1},
    {"prompt": "p31a", "platform": "deepseek", "day": 0, "competitor_rank": 1},
    {"prompt": "p32a", "platform": "deepseek", "day": 0, "target_rank": 1, "competitor_rank": 3},
    {"prompt": "pnone", "platform": "qwen", "day": 0, "target_rank": 2, "competitor_rank": 1},
    {"prompt": "p31a", "platform": "qwen", "day": 1, "target_rank": 1, "competitor_rank": 1},
    {"prompt": "p31b", "platform": "qwen", "day": 1},
    {
        "prompt": "dir31",
        "platform": "qwen",
        "day": 1,
        "contains_brand": True,
        "target_rank": 1,
    },
    {"prompt": "p31a", "platform": "deepseek", "day": 1, "competitor_rank": 1},
    {
        "prompt": "p32a",
        "platform": "qwen",
        "day": 1,
        "target_rank": 2,
        "competitor_rank": 1,
        "competitor2_rank": 1,
    },
    {
        "prompt": "p32b",
        "platform": "qwen",
        "day": 1,
        "competitor_rank": 1,
        "competitor2_rank": 1,
    },
    {"prompt": "p32a", "platform": "deepseek", "day": 1, "target_rank": 1, "competitor_rank": 2},
    {"prompt": "pnone", "platform": "qwen", "day": 1, "target_rank": 1},
    {
        "prompt": "pnone",
        "platform": "deepseek",
        "day": 1,
        "contains_brand": True,
        "target_rank": 1,
    },
)


@pytest.fixture
def golden_dataset(session_factory) -> dict[str, Any]:
    seed = _seed_project(
        session_factory,
        prompt_specs=_GOLDEN_PROMPT_SPECS,
        platform_codes=("qwen", "deepseek"),
        days=_GOLDEN_DAYS,
        with_competitor2=True,
        answers=_GOLDEN_ANSWERS,
    )
    try:
        yield seed
    finally:
        shutdown_id_generator()


def _golden_groups(seed: dict[str, Any]):
    return _groups(
        seed,
        (
            (
                str(seed["keyword_ids"]["文旅演艺"]),
                "文旅演艺",
                ("p31a", "p31b", "dir31"),
            ),
            (str(seed["keyword_ids"]["主题乐园"]), "主题乐园", ("p32a", "p32b")),
            (_UNCLASSIFIED_VALUE, "未归类", ("pnone",)),
        ),
    )


def _build(seed: dict[str, Any], groups=None, **overrides) -> dict[str, Any]:
    kwargs: dict[str, Any] = {
        "metric_codes": REPORT_TREND_METRIC_CODES,
        "core_keyword_groups": groups if groups is not None else _golden_groups(seed),
        "platform_codes": ("qwen", "deepseek"),
        "timezone": _TIMEZONE,
        "current_period_start": _GOLDEN_CURRENT_START,
    }
    kwargs.update(overrides)
    with seed["session_factory"]() as db:
        return build_report_trend_dataset(db, seed["scope"], **kwargs)


def _points(dataset: dict[str, Any], key: str) -> list[dict[str, Any]]:
    assert key in dataset["series_by_filter"], key
    return dataset["series_by_filter"][key]


def _point_on(points: Sequence[dict[str, Any]], day: date) -> dict[str, Any]:
    matches = [point for point in points if point["date"] == day.isoformat()]
    assert matches, f"missing point for {day}"
    return matches[0]


def test_dataset_covers_every_filter_combination(session_factory):
    """四类筛选组合 × 全部核心词 × 全部平台全部生成，无静默截断。"""
    specs = (("kw1", "文旅演艺"), ("kw2", "主题乐园"), ("knone", None))
    seed = _seed_project(
        session_factory,
        prompt_specs=specs,
        platform_codes=("qwen", "deepseek"),
        days=(date(2026, 9, 1), date(2026, 9, 2)),
        answers=tuple(
            {
                "prompt": code,
                "platform": platform,
                "day": day,
                "target_rank": 1,
                "competitor_rank": 2,
            }
            for code, _name in specs
            for platform in ("qwen", "deepseek")
            for day in (0, 1)
        ),
    )
    try:
        groups = _groups(
            seed,
            (
                (str(seed["keyword_ids"]["文旅演艺"]), "文旅演艺", ("kw1",)),
                (str(seed["keyword_ids"]["主题乐园"]), "主题乐园", ("kw2",)),
                (_UNCLASSIFIED_VALUE, "未归类", ("knone",)),
            ),
        )
        dataset = _build(seed, groups, current_period_start=None)

        expected_keys = {
            f"{metric}|{keyword}|{platform}"
            for metric in _CONTRACT_METRIC_CODES
            for keyword in ("*", *(group.value for group in groups))
            for platform in ("*", "qwen", "deepseek")
        }
        assert set(dataset["series_by_filter"]) == expected_keys

        axis = (date(2026, 9, 1), date(2026, 9, 2))
        for key in sorted(expected_keys):
            points = _points(dataset, key)
            assert [point["date"] for point in points] == [
                day.isoformat() for day in axis
            ], key
            # 每个单元格都有自然样本 → 不应出现空点
            assert all(point["value"] is not None for point in points), key

        assert dataset["core_keywords"] == [
            {"value": group.value, "label": group.label} for group in groups
        ]
        assert dataset["platforms"] == [
            {"value": "deepseek", "label": "DeepSeek"},
            {"value": "qwen", "label": "通义千问"},
        ]
    finally:
        shutdown_id_generator()


def _point_sum(points: Sequence[dict[str, Any]], field: str) -> int | None:
    """点集合的分子/分母求和；全部为 null 时返回 None（缺日不参与求和）。"""
    values = [point[field] for point in points if point[field] is not None]
    return sum(int(value) for value in values) if values else None


def test_overall_by_filter_covers_every_combination_per_period(golden_dataset):
    """总体对比覆盖全部筛选组合：每组合给出本期与对比期两条聚合，与点集合同源。"""
    dataset = _build(golden_dataset)
    overall = dataset["overall_by_filter"]

    assert set(overall) == set(dataset["series_by_filter"])
    assert overall["mention_rate|*|*"]["metric_code"] == "mention_rate"
    assert overall["top3_rate|*|*"]["metric_code"] == "top3_rate"

    for key in sorted(overall):
        entry = overall[key]
        points = _points(dataset, key)
        for period in ("current", "comparison"):
            expected_points = [p for p in points if p["period"] == period]
            assert expected_points, (key, period)
            value = entry[period]
            # 比率类指标：分子分母各自求和后重算（不是每日指标值的平均）
            if entry["metric_code"] in {
                "mention_rate",
                "top1_rate",
                "top3_rate",
                "top10_rate",
                "average_rank",
            }:
                numerator = _point_sum(expected_points, "numerator")
                denominator = _point_sum(expected_points, "denominator")
                assert value["numerator"] == (
                    None if numerator is None else str(numerator)
                ), (key, period)
                assert value["denominator"] == (
                    None if denominator is None else str(denominator)
                ), (key, period)
                expected = (
                    None
                    if not denominator
                    else str(Decimal(numerator) / Decimal(denominator))
                )
                assert value["value"] == expected, (key, period)
            # 自然样本与排除计数同样按周期求和
            assert value["organic_answer_count"] == sum(
                p["organic_answer_count"] for p in expected_points
            ), (key, period)
            assert value["excluded_brand_directed_count"] == sum(
                p["excluded_brand_directed_count"] for p in expected_points
            ), (key, period)


def test_overall_by_filter_recomputes_rank_inside_each_period(golden_dataset):
    """综合排名在各自周期内重算：单日周期必须与当日值一致，不做跨期合并。"""
    dataset = _build(golden_dataset)
    entry = dataset["overall_by_filter"]["comprehensive_rank|*|*"]

    for period in ("current", "comparison"):
        points = [
            point
            for point in _points(dataset, "comprehensive_rank|*|*")
            if point["period"] == period
        ]
        day_values = [point["value"] for point in points if point["value"] is not None]
        # 每期只有一个自然日：周期名次必须等于该日的名次
        assert day_values, period
        assert entry[period]["value"] == day_values[0], period
        assert entry[period]["numerator"] is None
        assert entry[period]["denominator"] is None


def test_overall_by_filter_pools_questions_not_daily_rates(session_factory):
    """本期跨两个自然日且自然分母不等：池化 1/4，按日均值会得到 0.5。"""
    specs = (("k1", "文旅演艺"), ("k2", "文旅演艺"), ("k3", "文旅演艺"))
    seed = _seed_project(
        session_factory,
        prompt_specs=specs,
        platform_codes=("qwen",),
        days=(date(2026, 9, 1), date(2026, 9, 8), date(2026, 9, 9)),
        answers=(
            # 对比期：2 条自然回答，目标被提及 1 次
            {"prompt": "k1", "platform": "qwen", "day": 0, "target_rank": 1},
            {"prompt": "k2", "platform": "qwen", "day": 0},
            # 本期 8 日：1 条自然回答且被提及（当日 1/1）
            {"prompt": "k1", "platform": "qwen", "day": 1, "target_rank": 1},
            # 本期 9 日：3 条自然回答均未被提及（当日 0/3）
            {"prompt": "k1", "platform": "qwen", "day": 2},
            {"prompt": "k2", "platform": "qwen", "day": 2},
            {"prompt": "k3", "platform": "qwen", "day": 2},
        ),
    )
    try:
        groups = _groups(
            seed,
            ((str(seed["keyword_ids"]["文旅演艺"]), "文旅演艺", ("k1", "k2", "k3")),),
        )
        dataset = _build(seed, groups, current_period_start=date(2026, 9, 8))
        points = [
            point
            for point in _points(dataset, "mention_rate|*|*")
            if point["period"] == "current" and point["value"] is not None
        ]
        daily_values = [Decimal(point["value"]) for point in points]
        assert daily_values == [Decimal("1"), Decimal("0")]

        entry = dataset["overall_by_filter"]["mention_rate|*|*"]
        assert entry["current"]["numerator"] == "1"
        assert entry["current"]["denominator"] == "4"
        assert entry["current"]["value"] == "0.25"
        assert entry["comparison"]["value"] == "0.5"
        # 池化值与「每日比率的平均」必须可区分，否则本用例不足以证明口径
        assert sum(daily_values) / len(daily_values) == Decimal("0.5")
    finally:
        shutdown_id_generator()


def test_overall_by_filter_absent_without_period_split(golden_dataset):
    """未传入本期起点时没有可比窗口：不产出总体对比，也不臆测对比期。"""
    assert _build(golden_dataset, current_period_start=None)["overall_by_filter"] == {}


def test_overall_by_filter_comparison_nulls_when_no_comparison_runs(golden_dataset):
    """对比窗口没有 Run 时本期仍有值，对比期为全 null 点（不是 0 行）。"""
    dataset = _build(golden_dataset, current_period_start=date(2026, 9, 1))
    entry = dataset["overall_by_filter"]["mention_rate|*|*"]
    assert entry["current"]["value"] is not None
    assert entry["comparison"] == {
        "value": None,
        "numerator": None,
        "denominator": None,
        "organic_answer_count": 0,
        "excluded_brand_directed_count": 0,
        "data_status": "unavailable",
    }


def test_metric_metadata_and_default_selection(golden_dataset):
    seed = golden_dataset
    dataset = _build(seed)

    # 冻结契约：字面量八指标与顺序（Task 4 依赖），不引用被测常量本身
    assert [item["code"] for item in dataset["metrics"]] == list(
        _CONTRACT_METRIC_CODES
    )
    # 模块常量本身同样必须等于该字面量，防止契约与常量相互“自证”而漂移
    assert list(REPORT_TREND_METRIC_CODES) == list(_CONTRACT_METRIC_CODES)
    metadata = {item["code"]: item for item in dataset["metrics"]}
    assert metadata["mention_rate"]["unit"] == "percent"
    assert metadata["mention_rate"]["direction"] == "higher"
    assert metadata["mention_rate"]["axis_reversed"] is False
    assert metadata["average_rank"]["unit"] == "rank"
    assert metadata["average_rank"]["direction"] == "lower"
    assert metadata["comprehensive_rank"]["unit"] == "rank_int"
    # rank_score 是得分 u(r)=p**(r-1)（越高越好），不是名次位置，不反向
    assert metadata["rank_score"]["unit"] == "score"
    assert metadata["rank_score"]["direction"] == "higher"
    for code, item in metadata.items():
        assert item["label"], code
        assert item["axis_reversed"] is (
            code in {"average_rank", "comprehensive_rank"}
        ), code

    assert dataset["default_selection"] == {
        "metric_code": "mention_rate",
        "core_keyword_id": None,
        "platform_code": None,
    }
    assert dataset["core_keywords"][0] == {
        "value": str(seed["keyword_ids"]["文旅演艺"]),
        "label": "文旅演艺",
    }
    assert dataset["core_keywords"][-1] == {
        "value": _UNCLASSIFIED_VALUE,
        "label": "未归类",
    }


def test_points_carry_period_counts_and_decimal_strings(golden_dataset):
    seed = golden_dataset
    dataset = _build(seed)
    keyword_value = str(seed["keyword_ids"]["文旅演艺"])

    points = _points(dataset, f"mention_rate|{keyword_value}|qwen")
    assert [point["date"] for point in points] == [
        (date(2026, 9, 1) + timedelta(days=offset)).isoformat() for offset in range(8)
    ]
    current = _point_on(points, _GOLDEN_CURRENT_START)
    assert current == {
        "date": "2026-09-08",
        "period": "current",
        "value": "0.5",
        "numerator": "1",
        "denominator": "2",
        "organic_answer_count": 2,
        "excluded_brand_directed_count": 1,
        "data_status": "complete",
    }
    comparison = _point_on(points, date(2026, 9, 1))
    assert comparison["period"] == "comparison"
    assert comparison["value"] == "1"
    assert comparison["numerator"] == "2"
    assert comparison["denominator"] == "2"
    assert comparison["excluded_brand_directed_count"] == 0

    # 每个点都携带完整契约字段，数值为 decimal 字符串
    for key, series in dataset["series_by_filter"].items():
        for point in series:
            assert set(point) == {
                "date",
                "period",
                "value",
                "numerator",
                "denominator",
                "organic_answer_count",
                "excluded_brand_directed_count",
                "data_status",
            }, key
            assert point["period"] in {"current", "comparison"}, key
            assert isinstance(point["organic_answer_count"], int), key
            assert isinstance(point["excluded_brand_directed_count"], int), key
            for field in ("value", "numerator", "denominator"):
                assert point[field] is None or isinstance(point[field], str), key

    # 维度真实参与分组：核心词 31 与 32 的 deepseek 本期序列不同
    other = _points(
        dataset, f"mention_rate|{seed['keyword_ids']['主题乐园']}|deepseek"
    )
    same_platform = _points(dataset, f"mention_rate|{keyword_value}|deepseek")
    assert _point_on(other, _GOLDEN_CURRENT_START)["value"] != _point_on(
        same_platform, _GOLDEN_CURRENT_START
    )["value"]


def test_organic_pool_counts_and_exclusions_are_reported(golden_dataset):
    seed = golden_dataset
    dataset = _build(seed)

    current = _point_on(_points(dataset, "mention_rate|*|*"), _GOLDEN_CURRENT_START)
    # 本期全部组合：7 条自然回答（目标被提及 4 次）、2 条品牌导向回答
    assert current["organic_answer_count"] == 7
    assert current["excluded_brand_directed_count"] == 2
    assert current["numerator"] == "4"
    assert current["denominator"] == "7"

    # 核心词 31 × 全平台：品牌导向问题不进入分子（目标提及只有 1 次）
    keyword_value = str(seed["keyword_ids"]["文旅演艺"])
    assert (
        _point_on(
            _points(dataset, f"mention_rate|{keyword_value}|*"), _GOLDEN_CURRENT_START
        )["numerator"]
        == "1"
    )
    # 未归类 × deepseek 只有一条品牌导向回答：分母缺失 → null，排除计数单独保留
    unclassified = _point_on(
        _points(dataset, "mention_rate|0|deepseek"), _GOLDEN_CURRENT_START
    )
    assert unclassified["value"] is None
    assert unclassified["numerator"] is None
    assert unclassified["denominator"] is None
    assert unclassified["organic_answer_count"] == 0
    assert unclassified["excluded_brand_directed_count"] == 1
    assert unclassified["data_status"] == "unavailable"


def test_missing_dates_stay_null_points(golden_dataset):
    seed = golden_dataset
    dataset = _build(seed)
    keyword_value = str(seed["keyword_ids"]["文旅演艺"])

    points = _points(dataset, f"mention_rate|{keyword_value}|qwen")
    gap = _point_on(points, date(2026, 9, 3))
    assert gap["value"] is None
    assert gap["numerator"] is None
    assert gap["denominator"] is None
    assert gap["organic_answer_count"] == 0
    assert gap["excluded_brand_directed_count"] == 0
    assert gap["period"] == "comparison"
    assert gap["data_status"] == "unavailable"

    # 缺口保留为点以占住横轴位置（渲染层跳过空点并以单调三次曲线平滑连接）
    assert sum(1 for point in points if point["value"] is None) == 6


def test_comprehensive_rank_uses_frozen_member_set_with_ties(golden_dataset):
    seed = golden_dataset
    dataset = _build(seed)
    keyword_value = str(seed["keyword_ids"]["文旅演艺"])
    other_value = str(seed["keyword_ids"]["主题乐园"])

    # 本期核心词 31 × qwen：目标与竞品 A 同分并列第 1
    tied = _point_on(
        _points(dataset, f"comprehensive_rank|{keyword_value}|qwen"),
        _GOLDEN_CURRENT_START,
    )
    assert tied["value"] == "1"
    assert tied["numerator"] is None
    assert tied["denominator"] is None

    # 本期核心词 32 × qwen：竞品 A 与竞品 B 同分并列第 1，目标第 3（1, 1, 3）
    behind = _point_on(
        _points(dataset, f"comprehensive_rank|{other_value}|qwen"),
        _GOLDEN_CURRENT_START,
    )
    assert behind["value"] == "3"

    # 对比期核心词 31 × qwen：竞品在 rank_score 与覆盖度上胜出 → 目标第 2
    previous = _point_on(
        _points(dataset, f"comprehensive_rank|{keyword_value}|qwen"),
        date(2026, 9, 1),
    )
    assert previous["value"] == "2"


def test_rank_metrics_are_axis_reversed(golden_dataset):
    """Y 轴反向只用于「值即名次」的指标：average_rank 与 comprehensive_rank。

    ``rank_score``（排名竞争力）是得分 ``u(r) = p**(r-1)``（p∈(0.5,1)，第 1 名
    得 1.0 且越高越好），方向为 higher，反向会把最优值画到图底，故不反向。
    """
    dataset = _build(golden_dataset)
    metadata = {item["code"]: item for item in dataset["metrics"]}
    reversed_codes = {
        code for code, item in metadata.items() if item["axis_reversed"]
    }
    assert reversed_codes == {"average_rank", "comprehensive_rank"}
    # 平均排名与综合排名方向同为「越小越好」
    assert metadata["average_rank"]["direction"] == "lower"
    assert metadata["comprehensive_rank"]["direction"] == "lower"
    # 排名竞争力是分值：越高越好，不反向
    assert metadata["rank_score"]["direction"] == "higher"
    assert metadata["rank_score"]["axis_reversed"] is False
    assert metadata["rank_score"]["unit"] == "score"


def _member(brand_id: int) -> Any:
    from app.geo_monitoring.services.metric_engine import _BrandMember

    return _BrandMember(
        key=configured_metric_key(brand_id),
        brand_id=brand_id,
        display_name=f"品牌{brand_id}",
        brand_role="competitor",
        activation_generation=1,
    )


def _rank_input(code: str, *, value: str | None, denominator: str | None) -> Any:
    from app.geo_monitoring.services.metric_engine import MetricAggregate, MetricQuality

    return MetricAggregate(
        metric_code=code,
        metric_version=2,
        group_key=(),
        numerator=None,
        denominator=None if denominator is None else Decimal(denominator),
        metric_value=None if value is None else Decimal(value),
        data_status="complete" if denominator is not None else "unavailable",
        quality=MetricQuality(
            expected_count=1,
            collected_answer_count=1,
            valid_answer_count=1,
            organic_answer_count=1,
            brand_directed_answer_count=0,
            collection_completeness_rate=None,
            answer_validity_rate=None,
            usable_answer_rate=None,
            analyzer_coverage={},
        ),
    )


def test_member_ranks_follow_competition_ranking_with_ties():
    """两组同分成员共享第 1 名、下一名跳到第 3 名；零分母成员不占名次。"""
    from app.geo_monitoring.services.metric_engine import _member_comprehensive_ranks

    first, second, third, unobserved = (
        _member(1),
        _member(2),
        _member(3),
        _member(4),
    )
    aggregates = {
        "rank_score": {
            first.key: _rank_input("rank_score", value="0.5", denominator="2"),
            second.key: _rank_input("rank_score", value="0.5", denominator="2"),
            third.key: _rank_input("rank_score", value="0.25", denominator="2"),
            unobserved.key: _rank_input(
                "rank_score", value=None, denominator=None
            ),
        },
        "rank_coverage_rate": {
            first.key: _rank_input("rank_coverage_rate", value="0.5", denominator="2"),
            second.key: _rank_input("rank_coverage_rate", value="0.5", denominator="2"),
            third.key: _rank_input("rank_coverage_rate", value="0.5", denominator="2"),
            unobserved.key: _rank_input(
                "rank_coverage_rate", value=None, denominator=None
            ),
        },
        "average_rank": {
            # 平均排名的分母即有效排名观测数
            first.key: _rank_input("average_rank", value="1", denominator="1"),
            second.key: _rank_input("average_rank", value="1", denominator="1"),
            third.key: _rank_input("average_rank", value="2", denominator="1"),
            unobserved.key: _rank_input("average_rank", value=None, denominator=None),
        },
    }

    ranks = _member_comprehensive_ranks(
        (first, second, third, unobserved), aggregates
    )
    assert ranks[first.key].metric_value == Decimal("1")
    assert ranks[second.key].metric_value == Decimal("1")
    assert ranks[third.key].metric_value == Decimal("3")
    assert ranks[unobserved.key].metric_value is None
    assert ranks[unobserved.key].numerator is None
    assert ranks[unobserved.key].denominator is None


def test_dataset_is_deterministic(golden_dataset):
    seed = golden_dataset
    first = _build(seed)
    second = _build(seed)
    assert first == second
    assert list(first["series_by_filter"]) == list(second["series_by_filter"])


def test_without_period_split_every_point_is_current(golden_dataset):
    """未传入本期起点时按单期处理，不在缺少边界信息时臆测对比期。"""
    dataset = _build(golden_dataset, current_period_start=None)
    periods = {
        point["period"]
        for series in dataset["series_by_filter"].values()
        for point in series
    }
    assert periods == {"current"}


def _count_selects(seed: dict[str, Any], builder: Callable[[dict[str, Any]], Any]) -> int:
    """统计一次构建实际执行的读查询条数（SELECT 与 CTE 开头的 WITH 语句）。"""
    engine = seed["session_factory"].kw["bind"]
    statements: list[str] = []

    def _record(_conn, _cursor, statement, _params, _context, _many) -> None:
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", _record)
    try:
        builder(seed)
    finally:
        event.remove(engine, "before_cursor_execute", _record)
    return sum(
        1
        for statement in statements
        if statement.lstrip().upper().startswith(("SELECT", "WITH"))
    )


def test_dataset_query_count_is_fixed_across_dimensions(session_factory):
    """查询数固定：不随核心词 × 平台 × 指标数 × 日期数增长。"""

    def _seed(keywords, platforms: tuple[str, ...], days: tuple[date, ...]):
        specs = tuple((f"kw{index}", name) for index, name in enumerate(keywords))
        return _seed_project(
            session_factory,
            prompt_specs=specs,
            platform_codes=platforms,
            days=days,
            answers=tuple(
                {
                    "prompt": code,
                    "platform": platform,
                    "day": day,
                    "target_rank": 1,
                    "competitor_rank": 2,
                }
                for code, _name in specs
                for platform in platforms
                for day in range(len(days))
            ),
        )

    def _builder(groups_factory, platforms, metric_codes, current_period_start=None):
        def _build_one(seed: dict[str, Any]):
            return _build(
                seed,
                groups_factory(seed),
                metric_codes=metric_codes,
                platform_codes=platforms,
                current_period_start=current_period_start,
            )

        return _build_one

    def _narrow_groups(seed: dict[str, Any]):
        return _groups(
            seed, ((str(seed["keyword_ids"]["文旅演艺"]), "文旅演艺", ("kw0",)),)
        )

    def _wide_groups(seed: dict[str, Any]):
        return _groups(
            seed,
            (
                (str(seed["keyword_ids"]["文旅演艺"]), "文旅演艺", ("kw0",)),
                (str(seed["keyword_ids"]["主题乐园"]), "主题乐园", ("kw1",)),
                (_UNCLASSIFIED_VALUE, "未归类", ("knone",)),
            ),
        )

    narrow = _seed(("文旅演艺",), ("qwen",), (date(2026, 9, 1),))
    wide = _seed(
        ("文旅演艺", "主题乐园"),
        ("qwen", "deepseek"),
        (date(2026, 9, 1), date(2026, 9, 2), date(2026, 9, 3)),
    )
    # 宽数据集额外补一个无核心词 Prompt，覆盖「未归类」分组
    wide_extra = _seed_project(
        session_factory,
        prompt_specs=(("kw0", "文旅演艺"), ("kw1", "主题乐园"), ("knone", None)),
        platform_codes=("qwen", "deepseek"),
        days=(date(2026, 9, 1), date(2026, 9, 2), date(2026, 9, 3)),
        answers=(),
    )
    try:
        baseline = _count_selects(
            narrow,
            _builder(
                _narrow_groups, ("qwen",), REPORT_TREND_METRIC_CODES
            ),
        )
        # 指标数从 8 项降到 1 项不改变查询次数（形状固定）
        assert (
            _count_selects(
                narrow,
                _builder(_narrow_groups, ("qwen",), ("mention_rate",)),
            )
            == baseline
        )
        # 核心词 1 → 3、平台 1 → 2、日期 1 → 3 也不改变查询次数
        wide_count = _count_selects(
            wide,
            _builder(
                _narrow_groups, ("qwen", "deepseek"), REPORT_TREND_METRIC_CODES
            ),
        )
        assert wide_count == baseline
        full_count = _count_selects(
            wide_extra,
            _builder(
                _wide_groups, ("qwen", "deepseek"), REPORT_TREND_METRIC_CODES
            ),
        )
        assert full_count == baseline
        # 固定 14 条：四个分组形状各 3 条（分母集合 + 成员统计 + 每单元格质量）
        # + 1 条平台展示名 + 1 条核心词 Prompt 归属；不随筛选组合增长
        assert baseline == 14

        # 需要本期/对比期总体对比时再按同一四形状聚合一遍（+12），仍然固定
        split_count = _count_selects(
            wide,
            _builder(
                _narrow_groups,
                ("qwen", "deepseek"),
                REPORT_TREND_METRIC_CODES,
                current_period_start=date(2026, 9, 1),
            ),
        )
        assert split_count == baseline + 12
    finally:
        shutdown_id_generator()


def test_empty_prompt_group_fails_loudly(golden_dataset):
    """空 prompt_ids 的核心词组是调用方 bug：显式失败，不产出永远为空的序列。"""
    seed = golden_dataset
    empty_group = ReportTrendFilterGroup(
        value="9", label="空核心词", prompt_ids=()
    )
    with pytest.raises(ValueError, match="has no prompt_ids"):
        _build(seed, (empty_group,))
    # 其余筛选组也无法掩盖该错误：同一组合内仍然失败
    with pytest.raises(ValueError, match="has no prompt_ids"):
        _build(seed, (*_golden_groups(seed), empty_group))


def test_prompt_group_with_unknown_prompt_ids_fails_loudly(golden_dataset):
    """prompt_ids 全部或部分指向不存在的 Prompt：显式失败，不静默丢弃。"""
    seed = golden_dataset
    missing_group = ReportTrendFilterGroup(
        value="9", label="未知核心词", prompt_ids=(999_999_999_999,)
    )
    with pytest.raises(ValueError, match="references unknown prompt ids"):
        _build(seed, (missing_group,))
    # 有效 Prompt 与未知 Prompt 混在同一组：未知 ID 不得被静默忽略
    mixed_group = ReportTrendFilterGroup(
        value=str(seed["keyword_ids"]["文旅演艺"]),
        label="文旅演艺",
        prompt_ids=(seed["prompt_ids"]["p31a"], 999_999_999_999),
    )
    with pytest.raises(ValueError, match="references unknown prompt ids"):
        _build(seed, (mixed_group,))


def test_declared_cell_group_skips_live_resolution(golden_dataset):
    """``cell_declared=True``：用声明的单元格，不按当前归类解析、不做跨核心词校验。"""
    seed = golden_dataset
    keyword_id = seed["keyword_ids"]["文旅演艺"]
    # 同一声明的分组里混入「当前挂在另一个核心词上」的 Prompt：声明为权威，
    # 不得抛「spans multiple core_keyword_id values」，且序列按声明单元格聚合
    declared = ReportTrendFilterGroup(
        value=str(keyword_id),
        label="文旅演艺",
        prompt_ids=(seed["prompt_ids"]["p31a"], seed["prompt_ids"]["p32a"]),
        core_keyword_id=keyword_id,
        cell_declared=True,
    )
    unclassified = ReportTrendFilterGroup(
        value="0",
        label="未归类",
        prompt_ids=(seed["prompt_ids"]["pnone"],),
        core_keyword_id=None,
        cell_declared=True,
    )
    dataset = _build(seed, (declared, unclassified))
    assert dataset["core_keywords"] == [
        {"value": str(keyword_id), "label": "文旅演艺"},
        {"value": "0", "label": "未归类"},
    ]
    # 声明组的单元格 = 声明 id：只统计仍落在该核心词上的 Prompt
    declared_points = dataset["series_by_filter"][f"mention_rate|{keyword_id}|*"]
    unclassified_points = dataset["series_by_filter"]["mention_rate|0|*"]
    declared_denominator = sum(
        int(point["denominator"] or 0)
        for point in declared_points
        if point["value"] is not None
    )
    unclassified_denominator = sum(
        int(point["denominator"] or 0)
        for point in unclassified_points
        if point["value"] is not None
    )
    assert declared_denominator > 0
    assert unclassified_denominator > 0
    # 声明的未归类单元格为 NULL（不受实时 Prompt 归类影响）
    assert dataset["default_selection"]["core_keyword_id"] is None


def test_declared_cell_group_still_requires_prompt_ids(golden_dataset):
    """声明单元格不豁免非空校验：空 prompt_ids 仍然显式失败。"""
    seed = golden_dataset
    with pytest.raises(ValueError, match="has no prompt_ids"):
        _build(
            seed,
            (
                ReportTrendFilterGroup(
                    value="9",
                    label="空核心词",
                    prompt_ids=(),
                    core_keyword_id=9,
                    cell_declared=True,
                ),
            ),
        )


def test_undeclared_group_keeps_live_validation(golden_dataset):
    """未声明单元格的分组保持原行为：跨核心词 / 未知 Prompt 仍然显式失败。"""
    seed = golden_dataset
    with pytest.raises(ValueError, match="spans multiple core_keyword_id values"):
        _build(
            seed,
            (
                ReportTrendFilterGroup(
                    value="mixed",
                    label="跨核心词",
                    prompt_ids=(
                        seed["prompt_ids"]["p31a"],
                        seed["prompt_ids"]["p32a"],
                    ),
                ),
            ),
        )
    with pytest.raises(ValueError, match="references unknown prompt ids"):
        _build(
            seed,
            (
                ReportTrendFilterGroup(
                    value="unknown",
                    label="未知 Prompt",
                    prompt_ids=(999_999_999_999,),
                ),
            ),
        )


def test_dataset_requires_brand_comparison_scope(golden_dataset):
    """未附加冻结品牌比较范围时显式失败，不回退到其它品牌口径。"""
    seed = golden_dataset
    with seed["session_factory"]() as db:
        scope = resolve_observation_scope(
            db,
            ObservationScopeRequest(
                project_id=seed["project_id"],
                start_at=datetime(2026, 9, 1, 0, 0, 0),
                end_at=datetime(2026, 9, 9, 0, 0, 0),
                end_exclusive=True,
            ),
        )
        with pytest.raises(ValueError, match="brand_comparison_scope"):
            build_report_trend_dataset(
                db,
                scope,
                metric_codes=REPORT_TREND_METRIC_CODES,
                core_keyword_groups=_golden_groups(seed),
                platform_codes=("qwen",),
                timezone=_TIMEZONE,
            )
