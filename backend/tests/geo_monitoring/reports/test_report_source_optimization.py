"""报告 LLM 信源优化服务测试：事实包、结构化校验、候选越界与展示转换。

覆盖：Schema 注册、输入 hash、合法输出、未知字段、候选外信源/平台、重复信源、
非法优先级、超长文本、LLM 失败转换、开关关闭、无候选完成语义与展示合并。
测试输入与 fake LLM 仅使用脱敏聚合事实，不含完整 Prompt、回答正文或完整 URL。
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from app.geo_monitoring.agents.llm import (
    AgentLLMError,
    AgentLLMErrorCategory,
    AgentLLMFailure,
    AgentLLMResult,
)
from app.geo_monitoring.agents.schemas import (
    OUTPUT_SCHEMAS,
    ReportSourceOptimizationOutput,
)
from app.geo_monitoring.reports.report_source_optimization import (
    NO_PUBLISHED_SOURCE_MESSAGE,
    REPORT_SOURCE_OPTIMIZATION_SCHEMA_VERSION,
    REPORT_SOURCE_OPTIMIZATION_TEMPLATE_KEY,
    ReportSourceOptimizationError,
    ReportSourceOptimizationValidationError,
    build_report_source_optimization_fact_snapshot,
    build_report_source_optimization_section,
    canonical_json_hash,
    generate_report_source_optimization,
    validate_report_source_optimization,
)

_REPORT = SimpleNamespace(id=1, project_id=7, tenant_id=None)


def _valid_result() -> dict:
    return {
        "overall_analysis": "基于第 1、2 章事实的总体判断",
        "priority_rows": [
            {
                "source_key": "travel.example",
                "priority": "P0",
                "core_problem": "引用主要来自单一平台",
                "expected_platforms": ["qwen"],
                "expected_metric": "提升 DeepSeek 端引用覆盖",
            }
        ],
        "source_strategies": [
            {
                "source_key": "travel.example",
                "source_problem": "信源问题",
                "how_to_optimize": "怎么优化",
                "article_plan": ["文旅攻略主题"],
                "expected_platforms": ["qwen"],
                "expected_metric": "建议目标值",
            }
        ],
    }


def _valid_facts() -> dict:
    return {
        "source_candidates": [
            {
                "source_key": "travel.example",
                "platform_codes": ["qwen"],
            }
        ]
    }


def _result_model(**overrides) -> AgentLLMResult:
    defaults = {
        "parsed": ReportSourceOptimizationOutput.model_validate(_valid_result()),
        "prompt_version": "1.0.0",
        "input_metadata": {},
        "model": "fake-report-model",
        "prompt_tokens": 10,
        "completion_tokens": 20,
        "raw_text": json.dumps(_valid_result(), ensure_ascii=False),
    }
    defaults.update(overrides)
    return AgentLLMResult(**defaults)


class _FakeLLMClient:
    def __init__(self, result=None, *, raises=None):
        self.result = result
        self.raises = raises
        self.requests = []

    async def generate_structured(self, request):
        self.requests.append(request)
        if self.raises is not None:
            raise self.raises
        return self.result


# ---------- Schema 注册与输入 hash ----------


def test_schema_registered_in_output_schemas():
    assert OUTPUT_SCHEMAS[REPORT_SOURCE_OPTIMIZATION_TEMPLATE_KEY] is (
        ReportSourceOptimizationOutput
    )


def test_canonical_json_hash_deterministic():
    payload = {"b": [1, 2], "a": {"c": "中文", "d": None}}
    assert canonical_json_hash(payload) == canonical_json_hash(payload)
    # 键序无关
    assert canonical_json_hash(payload) == canonical_json_hash(
        {"a": {"d": None, "c": "中文"}, "b": [1, 2]}
    )
    assert len(canonical_json_hash(payload)) == 64


# ---------- 结构化校验 ----------


def test_validate_accepts_legal_output_and_sorts_by_priority():
    result = _valid_result()
    result["priority_rows"] = [
        {**result["priority_rows"][0], "source_key": "travel.example", "priority": "P2"},
        {
            "source_key": "news.example",
            "priority": "P0",
            "core_problem": "问题二",
            "expected_platforms": ["qwen"],
            "expected_metric": "目标二",
        },
    ]
    facts = {
        "source_candidates": [
            {"source_key": "travel.example", "platform_codes": ["qwen"]},
            {"source_key": "news.example", "platform_codes": ["qwen"]},
        ]
    }
    validated = validate_report_source_optimization(result_json=result, fact_snapshot=facts)
    assert [r["priority"] for r in validated["priority_rows"]] == ["P0", "P2"]
    assert validated["overall_analysis"] == "基于第 1、2 章事实的总体判断"


def test_validate_rejects_unknown_field():
    result = _valid_result()
    result["extra_field"] = "未知字段"
    with pytest.raises(ReportSourceOptimizationValidationError):
        validate_report_source_optimization(result_json=result, fact_snapshot=_valid_facts())


def test_validate_rejects_source_and_platform_outside_fact_snapshot():
    """候选外信源与候选外平台同时出现必须被拒绝（计划 Task 2 示例）。"""
    result = {
        "overall_analysis": "结论",
        "priority_rows": [
            {
                "source_key": "unknown.example",
                "priority": "P0",
                "core_problem": "问题",
                "expected_platforms": ["deepseek"],
                "expected_metric": "建议目标",
            }
        ],
        "source_strategies": [],
    }
    with pytest.raises(ReportSourceOptimizationValidationError):
        validate_report_source_optimization(result_json=result, fact_snapshot=_valid_facts())


def test_validate_rejects_duplicate_source_key_in_priority_rows():
    result = _valid_result()
    result["priority_rows"].append(
        {
            "source_key": "travel.example",
            "priority": "P1",
            "core_problem": "重复信源",
            "expected_platforms": [],
            "expected_metric": "目标",
        }
    )
    with pytest.raises(ReportSourceOptimizationValidationError):
        validate_report_source_optimization(result_json=result, fact_snapshot=_valid_facts())


def test_validate_rejects_duplicate_source_key_in_strategies():
    result = _valid_result()
    result["source_strategies"].append(
        {
            "source_key": "travel.example",
            "source_problem": "重复策略",
            "how_to_optimize": "方案",
            "article_plan": ["主题"],
            "expected_platforms": [],
            "expected_metric": "目标",
        }
    )
    with pytest.raises(ReportSourceOptimizationValidationError):
        validate_report_source_optimization(result_json=result, fact_snapshot=_valid_facts())


def test_validate_rejects_platform_outside_candidate_platforms():
    result = _valid_result()
    result["priority_rows"][0]["expected_platforms"] = ["doubao"]
    with pytest.raises(ReportSourceOptimizationValidationError):
        validate_report_source_optimization(result_json=result, fact_snapshot=_valid_facts())


def test_validate_rejects_invalid_priority():
    result = _valid_result()
    result["priority_rows"][0]["priority"] = "P3"
    with pytest.raises(ReportSourceOptimizationValidationError):
        validate_report_source_optimization(result_json=result, fact_snapshot=_valid_facts())


def test_validate_rejects_overlong_text():
    result = _valid_result()
    result["overall_analysis"] = "长" * 2001
    with pytest.raises(ReportSourceOptimizationValidationError):
        validate_report_source_optimization(result_json=result, fact_snapshot=_valid_facts())


# ---------- 报告 LLM 调用与失败转换 ----------


def test_generate_returns_validated_result_and_audit_context():
    client = _FakeLLMClient(result=_result_model())
    validated, result = asyncio.run(
        generate_report_source_optimization(
            report=_REPORT, fact_snapshot=_valid_facts(), llm_client=client
        )
    )
    assert result.model == "fake-report-model"
    assert validated["priority_rows"][0]["source_key"] == "travel.example"
    request = client.requests[0]
    assert request.template_key == REPORT_SOURCE_OPTIMIZATION_TEMPLATE_KEY
    assert request.agent_code == "report_source_optimization"
    assert request.request_id.startswith("report-1-source-optimization-")
    assert request.failure_context.source.value == "geo_monitoring.report"
    assert request.failure_context.biz_type == "geo_report"
    assert request.failure_context.biz_id == "1"
    assert request.failure_context.project_id == 7


def test_generate_converts_failure_to_error():
    failure = AgentLLMFailure(
        error_code="parse_failed",
        error_message="无法解析",
        prompt_version="1.0.0",
        input_metadata={},
        raw_text="{bad json",
        repair_attempted=True,
    )
    client = _FakeLLMClient(result=failure)
    with pytest.raises(ReportSourceOptimizationError):
        asyncio.run(
            generate_report_source_optimization(
                report=_REPORT, fact_snapshot=_valid_facts(), llm_client=client
            )
        )


def test_generate_converts_transport_error():
    error = AgentLLMError(
        "timeout after retries", category=AgentLLMErrorCategory.TIMEOUT, attempts=2
    )
    client = _FakeLLMClient(raises=error)
    with pytest.raises(ReportSourceOptimizationError) as exc_info:
        asyncio.run(
            generate_report_source_optimization(
                report=_REPORT, fact_snapshot=_valid_facts(), llm_client=client
            )
        )
    assert "timeout" in str(exc_info.value)


def test_generate_rejects_candidate_outside_facts():
    result = _valid_result()
    result["priority_rows"][0]["source_key"] = "unknown.example"
    client = _FakeLLMClient(result=_result_model(parsed=ReportSourceOptimizationOutput.model_validate(result)))
    with pytest.raises(ReportSourceOptimizationError):
        asyncio.run(
            generate_report_source_optimization(
                report=_REPORT, fact_snapshot=_valid_facts(), llm_client=client
            )
        )


def test_generate_disabled_switch_raises_config_error(monkeypatch):
    from app.core.config import get_settings

    get_settings.cache_clear()
    monkeypatch.setenv("REPORT_SOURCE_OPTIMIZATION_LLM_ENABLED", "false")
    get_settings.cache_clear()
    try:
        client = _FakeLLMClient(result=_result_model())
        with pytest.raises(ReportSourceOptimizationError) as exc_info:
            asyncio.run(
                generate_report_source_optimization(
                    report=_REPORT, fact_snapshot=_valid_facts(), llm_client=client
                )
            )
        assert "开关" in str(exc_info.value) or "ENABLED" in str(exc_info.value)
        assert client.requests == []  # 关闭时不发起任何 LLM 调用
    finally:
        get_settings.cache_clear()


# ---------- 展示 section 转换 ----------


def _candidate_facts() -> dict:
    return {
        "schema_version": REPORT_SOURCE_OPTIMIZATION_SCHEMA_VERSION,
        "report": {"report_id": 1},
        "chapter1_metrics": {"data_completeness": "complete"},
        "chapter2_work_citations": {"query_scope": "complete"},
        "source_candidates": [
            {
                "source_key": "travel.example",
                "source_name": "旅行站",
                "source_type": "ota_travel",
                "source_type_name": "OTA/旅行平台",
                "work_count": 2,
                "cited_work_count": 1,
                "citation_count": 3,
                "citation_rate": 0.5,
                "citing_prompt_count": 2,
                "platform_codes": ["qwen"],
                "data_scope": "complete",
            }
        ],
    }


def test_build_section_not_configured_without_result_and_candidates():
    section = build_report_source_optimization_section(
        fact_snapshot={"source_candidates": []}, result_json=None
    )
    assert section["status"]["status"] == "not_configured"
    assert section["status"]["reason_code"] == "no_published_source_candidates"
    assert section["note"] == NO_PUBLISHED_SOURCE_MESSAGE
    assert section["overall_analysis"] is None
    assert section["priority_rows"] == []
    assert section["strategy_cards"] == []


def test_build_section_merges_deterministic_and_llm_fields():
    result = _valid_result()
    section = build_report_source_optimization_section(
        fact_snapshot=_candidate_facts(), result_json=result
    )
    assert section["status"]["status"] == "complete"
    assert section["overall_analysis"] == "基于第 1、2 章事实的总体判断"
    row = section["priority_rows"][0]
    # 确定性列来自事实快照
    assert row["source_key"] == "travel.example"
    assert row["source_name"] == "旅行站"
    assert row["source_type"] == "ota_travel"
    assert row["source_type_name"] == "OTA/旅行平台"
    assert row["citation_count"] == 3
    # LLM 只提供分析与建议字段
    assert row["priority"] == "P0"
    assert row["core_problem"] == "引用主要来自单一平台"
    assert row["expected_platforms"] == ["qwen"]
    assert row["expected_metric"] == "提升 DeepSeek 端引用覆盖"
    card = section["strategy_cards"][0]
    assert card["source_problem"] == "信源问题"
    assert card["how_to_optimize"] == "怎么优化"
    assert card["article_plan"] == ["文旅攻略主题"]


def test_build_section_raises_when_candidates_but_no_result():
    with pytest.raises(ReportSourceOptimizationError):
        build_report_source_optimization_section(
            fact_snapshot=_candidate_facts(), result_json=None
        )


# ---------- 事实包构造 ----------


def _sample_context() -> dict:
    return {
        "report_meta": {
            "title": "GEO 品牌竞争分析周报",
            "period_label": "2026 年第 33 周",
            "report_type": "weekly",
            "period_start": "2026-08-10 00:00:00",
            "period_end": "2026-08-16 23:59:59",
            "timezone": "Asia/Shanghai",
        },
        "data_scope": {
            "data_completeness": "complete",
            "run_ids": [1],
            "template_code": "competitive_periodic_v2",
        },
        "overview": {
            "kpis": [
                {
                    "key": "brand_mention_rate",
                    "label": "提及率",
                    "current": "50%",
                    "previous": "40%",
                    "change": "+10 个百分点",
                    "comparable": True,
                    "reason": None,
                }
            ]
        },
        "periodic_comparison": {
            "comparable": True,
            "reason_code": None,
            "rows": [
                {
                    "key": "share_of_voice",
                    "label": "声量占比 SOV",
                    "current": "20%",
                    "previous": "15%",
                    "change": "+5 个百分点",
                    "comparable": True,
                }
            ],
        },
        "trend_series": {"gaps": 0},
        "platform_snapshots": {
            "platforms": [
                {
                    "platform_code": "qwen",
                    "platform_name": "通义千问",
                    "analysis": {"brand_mention_rate": "50%"},
                    "best": True,
                    "weak": False,
                }
            ]
        },
        "competitor_board": {
            "target": {"brand_name": "目标品牌", "mention_rate": "50%"},
            "competitors": [{"brand_name": "竞品A", "mention_rate": "60%"}],
            "rows": [],
        },
        "work_citation_tracking": {
            "overview": {"work_count": 2, "cited_work_count": 1, "citation_count": 3},
            "query_scope": {"status": "complete"},
            "source_stats": [
                {
                    "source_key": "travel.example",
                    "source_name": "旅行站",
                    "source_type": "ota_travel",
                    "source_type_name": "OTA/旅行平台",
                    "work_count": 2,
                    "cited_work_count": 1,
                    "citation_count": 3,
                    "citation_rate": 0.5,
                    "citing_prompt_count": 2,
                    "platform_codes": ["qwen"],
                    "data_scope": "complete",
                }
            ],
        },
    }


def test_fact_snapshot_has_fixed_root_nodes_and_candidates():
    snapshot = build_report_source_optimization_fact_snapshot(
        report=_REPORT, context=_sample_context()
    )
    assert set(snapshot) == {
        "schema_version",
        "report",
        "chapter1_metrics",
        "chapter2_work_citations",
        "source_candidates",
    }
    assert snapshot["schema_version"] == REPORT_SOURCE_OPTIMIZATION_SCHEMA_VERSION
    assert snapshot["report"]["report_id"] == 1
    candidate = snapshot["source_candidates"][0]
    assert candidate["source_key"] == "travel.example"
    assert candidate["citation_count"] == 3
    assert snapshot["chapter2_work_citations"]["query_scope"] == "complete"


def test_fact_snapshot_omits_sensitive_fields():
    context = _sample_context()
    context["work_citation_tracking"]["works"] = [
        {"title": "作品", "source_url": "https://example.com/secret-url"}
    ]
    context["overview"]["kpis"][0]["prompt_text"] = "完整 Prompt 正文"
    snapshot = build_report_source_optimization_fact_snapshot(
        report=_REPORT, context=context
    )
    raw = json.dumps(snapshot, ensure_ascii=False)
    for forbidden in ("source_url", "prompt_text", "raw_text", "api_key", "token"):
        assert forbidden not in raw


def test_fact_snapshot_from_real_context(session_factory, monkeypatch):
    """真实种子 + 作品/引用事件：候选 source_key = normalized_domain，且不含 URL/Prompt 原文。"""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from app.geo_monitoring.models import TrackedWork, WorkCitationEvent
    from app.geo_monitoring.reports.competitive_periodic_context import (
        build_competitive_periodic_context,
    )
    from tests.geo_monitoring.reports._competitive_periodic_seeds import (
        seed_competitive_periodic_project,
    )

    sh = ZoneInfo("Asia/Shanghai")
    monkeypatch.setenv("WORK_CITATION_PROJECTION_READ_ENABLED", "false")
    monkeypatch.setenv("WORK_CITATION_PROJECTION_ENABLED", "false")
    from app.core.config import get_settings

    get_settings.cache_clear()
    try:
        seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
        with session_factory() as db:
            work = TrackedWork(
                project_id=seed["project_id"], title="本期发布作品",
                source_url="https://travel.example/in-period",
                normalized_url="https://travel.example/in-period",
                url_match_version=1, url_match_hash="hash-in",
                normalized_domain="travel.example", source_name="旅行站",
                source_type="ota_travel",
                published_at=datetime(2026, 8, 12, 10, 0, 0, tzinfo=sh),
                published_at_source="article_record", link_status="normal",
            )
            db.add(work)
            db.flush()
            db.add(
                WorkCitationEvent(
                    project_id=seed["project_id"], work_id=work.id,
                    observation_id=work.id * 1000 + 1, run_id=1, prompt_id=1,
                    platform_code="qwen",
                    business_at=datetime(2026, 8, 13, 9, 0, 0, tzinfo=sh),
                    stat_date=datetime(2026, 8, 13).date(), matched_citation_count=1,
                    projection_version=1, source_fact_schema_version=1,
                )
            )
            db.commit()
            context = build_competitive_periodic_context(
                db, seed["project_id"], "weekly", seed["current_start"], seed["period_end"]
            )
        snapshot = build_report_source_optimization_fact_snapshot(
            report=_REPORT, context=context
        )
    finally:
        get_settings.cache_clear()
    candidate = snapshot["source_candidates"][0]
    assert candidate["source_key"] == "travel.example"
    assert candidate["source_name"] == "旅行站"
    assert candidate["citation_count"] == 1
    assert candidate["data_scope"] == "complete"
    raw = json.dumps(snapshot, ensure_ascii=False)
    for forbidden in ("source_url", "normalized_url", "raw_text", "prompt_text"):
        assert forbidden not in raw


def test_fact_snapshot_truncates_candidates_over_input_limit():
    stats = []
    for idx in range(60):
        stats.append(
            {
                "source_key": f"site-{idx:02d}.example",
                "source_name": "长名称" * 80,
                "source_type": "news_media",
                "source_type_name": "新闻/行业媒体",
                "work_count": 1,
                "cited_work_count": 1,
                "citation_count": 60 - idx,
                "citation_rate": 1.0,
                "citing_prompt_count": 1,
                "platform_codes": ["qwen"],
                "data_scope": "complete",
            }
        )
    context = _sample_context()
    context["work_citation_tracking"]["source_stats"] = stats
    snapshot = build_report_source_optimization_fact_snapshot(
        report=_REPORT, context=context
    )
    meta = snapshot["chapter2_work_citations"]
    assert meta.get("candidate_truncated") is True
    assert meta["candidate_original_count"] == 60
    assert meta["candidate_retained_count"] < 60
    # 截断后整体仍不超 Agent LLM 全局输入上限
    assert len(json.dumps(snapshot, ensure_ascii=False)) < 12_000
