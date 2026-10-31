"""报告 LLM 信源优化服务测试：事实包、规划/单问题调用、确定性质量校验与展示转换。

覆盖：Schema 注册、输入 hash、合法输出、未知字段、候选外信源/平台、重复信源、
非法优先级、禁用技术状态词、占位文案、重复句/分句、建议语气、LLM 失败转换、
开关关闭、无候选完成语义、v1 只读适配与 v2 issues 展示。
测试输入与 fake LLM 仅使用脱敏聚合事实，不含完整 Prompt、回答正文或完整 URL。
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from app.geo_monitoring.agents.llm import (
    AgentLLMError,
    AgentLLMErrorCategory,
    AgentLLMFailure,
    AgentLLMResult,
)
from app.geo_monitoring.agents.prompts import render_prompt
from app.geo_monitoring.agents.schemas import (
    OUTPUT_SCHEMAS,
    ReportSourceOptimizationIssueOutput,
    ReportSourceOptimizationOutput,
    ReportSourceOptimizationPlanOutput,
)
from app.geo_monitoring.reports.report_source_optimization import (
    NO_PUBLISHED_SOURCE_MESSAGE,
    REPORT_SOURCE_OPTIMIZATION_SCHEMA_VERSION,
    ReportSourceOptimizationError,
    ReportSourceOptimizationValidationError,
    build_report_source_optimization_fact_snapshot,
    build_report_source_optimization_section,
    canonical_json_hash,
    generate_report_source_optimization_issue,
    generate_report_source_optimization_plan,
    validate_report_source_optimization_issue,
    validate_report_source_optimization_plan,
)
from app.geo_monitoring.reports import report_source_optimization as optimization_module

_REPORT = SimpleNamespace(id=1, project_id=7, tenant_id=None)


@pytest.fixture(autouse=True)
def validation_failure_records(monkeypatch):
    """隔离最终业务校验失败的外部审计写入；保留真实校验与记录构造。"""
    records = []
    monkeypatch.setattr(
        optimization_module, "build_llm_failure_sink", lambda: records.append, raising=False
    )
    return records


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


def _valid_plan_output() -> dict:
    return {
        "overall_analysis": "本期整体优化方向以补齐引用短板为主",
        "issue_plan": [{"source_key": "travel.example", "priority": "P0"}],
    }


def _valid_issue_output() -> dict:
    return {
        "problem": "travel.example 当前引用主要来自单一平台，覆盖不足",
        "how_to_optimize": "建议在 travel.example 补充目的地专题与实用问答内容",
        "article_plan": ["发布目的地选择方法文章", "发布高频问题实用问答"],
        "expected_platforms": ["qwen"],
        "recommendation": "建议优先补齐高频问题对应内容以提升引用覆盖",
    }


def _valid_v2_facts() -> dict:
    return {
        "schema_version": "2.0",
        "report": {"report_id": 1, "template_code": "competitive_periodic_v2"},
        "chapter1_metrics": {
            "platform_snapshots": [
                {"platform_code": "qwen", "platform_name": "通义千问"},
                {"platform_code": "deepseek", "platform_name": "DeepSeek"},
            ],
        },
        "chapter2_work_citations": {},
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
            }
        ],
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


def _issue_result_model(**overrides) -> AgentLLMResult:
    defaults = {
        "parsed": ReportSourceOptimizationIssueOutput.model_validate(
            _valid_issue_output()
        ),
        "prompt_version": "2.0.0",
        "input_metadata": {},
        "model": "fake-report-model",
        "prompt_tokens": 10,
        "completion_tokens": 20,
        "raw_text": json.dumps(_valid_issue_output(), ensure_ascii=False),
    }
    defaults.update(overrides)
    return AgentLLMResult(**defaults)


def _plan_result_model(**overrides) -> AgentLLMResult:
    defaults = {
        "parsed": ReportSourceOptimizationPlanOutput.model_validate(
            _valid_plan_output()
        ),
        "prompt_version": "2.0.0",
        "input_metadata": {},
        "model": "fake-report-model",
        "prompt_tokens": 10,
        "completion_tokens": 20,
        "raw_text": json.dumps(_valid_plan_output(), ensure_ascii=False),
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


def test_plan_and_issue_schemas_registered_in_output_schemas():
    from app.geo_monitoring.agents.schemas import (
        ReportSourceOptimizationIssueOutput,
        ReportSourceOptimizationPlanOutput,
    )

    assert (
        OUTPUT_SCHEMAS["report_source_optimization_plan"]
        is ReportSourceOptimizationPlanOutput
    )
    assert (
        OUTPUT_SCHEMAS["report_source_optimization_issue"]
        is ReportSourceOptimizationIssueOutput
    )
    # 旧整章 Prompt key 不再注册（不再发起整章请求）
    assert "report_source_optimization" not in OUTPUT_SCHEMAS


def test_canonical_json_hash_deterministic():
    payload = {"b": [1, 2], "a": {"c": "中文", "d": None}}
    assert canonical_json_hash(payload) == canonical_json_hash(payload)
    # 键序无关
    assert canonical_json_hash(payload) == canonical_json_hash(
        {"a": {"d": None, "c": "中文"}, "b": [1, 2]}
    )
    assert len(canonical_json_hash(payload)) == 64


def test_issue_schema_rejects_blank_or_extra_content():
    """单问题 Schema：extra=forbid；空白内容（min_length=8 由校验器执行）。"""
    with pytest.raises(ValidationError):
        ReportSourceOptimizationIssueOutput.model_validate(
            {
                "problem": "travel.example 当前引用覆盖不足",
                "how_to_optimize": "建议在 travel.example 补齐专题内容",
                "article_plan": ["发布目的地选择方法与实用问答文章"],
                "expected_platforms": ["qwen"],
                "recommendation": "建议优先补齐高频问题对应内容",
                "unexpected": "禁止",
            }
        )


# ---------- 规划输出校验 ----------


def test_plan_validation_accepts_legal_plan():
    validated = validate_report_source_optimization_plan(
        plan_json=_valid_plan_output(), fact_snapshot=_valid_v2_facts()
    )
    assert validated["issue_plan"][0]["source_key"] == "travel.example"
    assert validated["issue_plan"][0]["priority"] == "P0"
    assert validated["overall_analysis"]


def test_plan_validation_rejects_duplicate_source_key():
    plan = _valid_plan_output()
    plan["issue_plan"] = [
        {"source_key": "travel.example", "priority": "P0"},
        {"source_key": "travel.example", "priority": "P1"},
    ]
    with pytest.raises(ReportSourceOptimizationValidationError, match="重复"):
        validate_report_source_optimization_plan(
            plan_json=plan, fact_snapshot=_valid_v2_facts()
        )


def test_plan_validation_rejects_candidate_outside_facts():
    plan = _valid_plan_output()
    plan["issue_plan"] = [{"source_key": "unknown.example", "priority": "P0"}]
    with pytest.raises(ReportSourceOptimizationValidationError, match="候选"):
        validate_report_source_optimization_plan(
            plan_json=plan, fact_snapshot=_valid_v2_facts()
        )


def test_plan_validation_rejects_invalid_priority():
    plan = _valid_plan_output()
    plan["issue_plan"] = [{"source_key": "travel.example", "priority": "P3"}]
    with pytest.raises(ReportSourceOptimizationValidationError):
        validate_report_source_optimization_plan(
            plan_json=plan, fact_snapshot=_valid_v2_facts()
        )


def test_plan_validation_rejects_unknown_field():
    plan = _valid_plan_output()
    plan["unexpected"] = "禁止"
    with pytest.raises(ReportSourceOptimizationValidationError):
        validate_report_source_optimization_plan(
            plan_json=plan, fact_snapshot=_valid_v2_facts()
        )


# ---------- 单问题输出校验 ----------


def test_issue_validation_accepts_legal_output_and_trims():
    issue = _valid_issue_output()
    issue["problem"] = "  travel.example 当前引用主要来自单一平台，覆盖不足  "
    validated = validate_report_source_optimization_issue(
        issue_json=issue,
        fact_snapshot=_valid_v2_facts(),
        plan_item={"source_key": "travel.example", "priority": "P0"},
        accepted_issues=[],
    )
    assert validated["problem"] == "travel.example 当前引用主要来自单一平台，覆盖不足"
    assert validated["expected_platforms"] == ["qwen"]


def test_issue_validation_rejects_platform_outside_report():
    issue = _valid_issue_output()
    issue["expected_platforms"] = ["doubao"]
    with pytest.raises(ReportSourceOptimizationValidationError, match="平台"):
        validate_report_source_optimization_issue(
            issue_json=issue,
            fact_snapshot=_valid_v2_facts(),
            plan_item={"source_key": "travel.example", "priority": "P0"},
            accepted_issues=[],
        )


def test_issue_validation_rejects_empty_platforms():
    issue = _valid_issue_output()
    issue["expected_platforms"] = []
    # Pydantic min_length=1 先拦截（too_short），同样 fail-closed 拒绝
    with pytest.raises(ReportSourceOptimizationValidationError):
        validate_report_source_optimization_issue(
            issue_json=issue,
            fact_snapshot=_valid_v2_facts(),
            plan_item={"source_key": "travel.example", "priority": "P0"},
            accepted_issues=[],
        )


def test_issue_validation_rejects_extra_field():
    issue = _valid_issue_output()
    issue["unexpected"] = "禁止"
    with pytest.raises(ReportSourceOptimizationValidationError):
        validate_report_source_optimization_issue(
            issue_json=issue,
            fact_snapshot=_valid_v2_facts(),
            plan_item={"source_key": "travel.example", "priority": "P0"},
            accepted_issues=[],
        )


def test_issue_validation_rejects_forbidden_technical_term():
    issue = _valid_issue_output()
    issue["recommendation"] = "建议修复引用查询范围部分可用的问题"
    with pytest.raises(ReportSourceOptimizationValidationError, match="禁用"):
        validate_report_source_optimization_issue(
            issue_json=issue,
            fact_snapshot=_valid_v2_facts(),
            plan_item={"source_key": "travel.example", "priority": "P0"},
            accepted_issues=[],
        )


def test_issue_validation_rejects_vague_placeholder_text():
    issue = _valid_issue_output()
    issue["problem"] = "travel.example 相关数据暂无，待后续补充分析"
    with pytest.raises(ReportSourceOptimizationValidationError, match="占位"):
        validate_report_source_optimization_issue(
            issue_json=issue,
            fact_snapshot=_valid_v2_facts(),
            plan_item={"source_key": "travel.example", "priority": "P0"},
            accepted_issues=[],
        )


def test_issue_validation_rejects_absolute_promise_wording():
    issue = _valid_issue_output()
    issue["recommendation"] = "建议按此方案执行，保证提升引用覆盖"
    with pytest.raises(ReportSourceOptimizationValidationError, match="承诺"):
        validate_report_source_optimization_issue(
            issue_json=issue,
            fact_snapshot=_valid_v2_facts(),
            plan_item={"source_key": "travel.example", "priority": "P0"},
            accepted_issues=[],
        )


def test_issue_validation_rejects_non_advisory_recommendation():
    issue = _valid_issue_output()
    issue["recommendation"] = "本期已提升引用覆盖 10 个百分点"
    with pytest.raises(ReportSourceOptimizationValidationError, match="建议语气"):
        validate_report_source_optimization_issue(
            issue_json=issue,
            fact_snapshot=_valid_v2_facts(),
            plan_item={"source_key": "travel.example", "priority": "P0"},
            accepted_issues=[],
        )


def test_issue_validation_rejects_problem_without_source_reference():
    issue = _valid_issue_output()
    issue["problem"] = "当前引用主要来自单一平台，覆盖不足且缺少问答内容"
    with pytest.raises(ReportSourceOptimizationValidationError, match="信源"):
        validate_report_source_optimization_issue(
            issue_json=issue,
            fact_snapshot=_valid_v2_facts(),
            plan_item={"source_key": "travel.example", "priority": "P0"},
            accepted_issues=[],
        )


def test_issue_validation_rejects_duplicate_article_directions():
    issue = _valid_issue_output()
    issue["article_plan"] = ["发布目的地选择方法文章", " 发布目的地选择方法文章 "]
    with pytest.raises(ReportSourceOptimizationValidationError, match="重复"):
        validate_report_source_optimization_issue(
            issue_json=issue,
            fact_snapshot=_valid_v2_facts(),
            plan_item={"source_key": "travel.example", "priority": "P0"},
            accepted_issues=[],
        )


@pytest.mark.parametrize("field", ["problem", "how_to_optimize"])
def test_issue_validation_allows_duplicate_clause_across_current_fields(field):
    issue = _valid_issue_output()
    issue[field] = "travel.example 优化内容覆盖；补齐差异化信息"
    issue["article_plan"] = ["travel.example 优化内容覆盖"]
    validated = validate_report_source_optimization_issue(
        issue_json=issue,
        fact_snapshot=_valid_v2_facts(),
        plan_item={"source_key": "travel.example", "priority": "P0"},
        accepted_issues=[],
    )
    assert validated[field] == issue[field]


def test_issue_validation_allows_duplicate_text_across_current_non_article_fields():
    issue = _valid_issue_output()
    issue["how_to_optimize"] = "建议 travel.example 优化内容覆盖"
    issue["recommendation"] = "建议 travel.example 优化内容覆盖"
    validated = validate_report_source_optimization_issue(
        issue_json=issue,
        fact_snapshot=_valid_v2_facts(),
        plan_item={"source_key": "travel.example", "priority": "P0"},
        accepted_issues=[],
    )
    assert validated["recommendation"] == issue["recommendation"]


def test_issue_validation_allows_recommendation_duplicate_current_article_plan():
    issue = _valid_issue_output()
    issue["article_plan"] = ["建议 travel.example 优化内容覆盖"]
    issue["recommendation"] = "建议 travel.example 优化内容覆盖"
    validated = validate_report_source_optimization_issue(
        issue_json=issue,
        fact_snapshot=_valid_v2_facts(),
        plan_item={"source_key": "travel.example", "priority": "P0"},
        accepted_issues=[],
    )
    assert validated["recommendation"] == issue["recommendation"]


def test_issue_validation_rejects_duplicate_across_accepted_issues():
    accepted_issue = _valid_issue_output()
    issue = _valid_issue_output()
    issue["problem"] = accepted_issue["problem"] + "。"
    with pytest.raises(ReportSourceOptimizationValidationError, match="重复"):
        validate_report_source_optimization_issue(
            issue_json=issue,
            fact_snapshot=_valid_v2_facts(),
            plan_item={"source_key": "travel.example", "priority": "P0"},
            accepted_issues=[accepted_issue],
        )


# ---------- 报告 LLM 调用与失败转换 ----------


def test_generate_plan_returns_validated_result_and_audit_context():
    client = _FakeLLMClient(result=_plan_result_model())
    validated, result = asyncio.run(
        generate_report_source_optimization_plan(
            report=_REPORT, fact_snapshot=_valid_v2_facts(), llm_client=client
        )
    )
    assert result.model == "fake-report-model"
    assert validated["issue_plan"][0]["source_key"] == "travel.example"
    request = client.requests[0]
    assert request.template_key == "report_source_optimization_plan"
    assert request.agent_code == "report_source_optimization"
    assert request.request_id.startswith("report-1-source-optimization-plan-")
    assert request.failure_context.source.value == "geo_monitoring.report"
    assert request.failure_context.biz_type == "geo_report"
    assert request.failure_context.biz_id == "1"
    assert request.failure_context.project_id == 7


def test_generate_issue_sends_exactly_one_candidate_per_request():
    client = _FakeLLMClient(result=_issue_result_model())
    validated, _ = asyncio.run(
        generate_report_source_optimization_issue(
            report=SimpleNamespace(id=9, project_id=1, tenant_id=1),
            fact_snapshot=_valid_v2_facts(),
            plan_item={"source_key": "travel.example", "priority": "P0"},
            accepted_issues=[],
            llm_client=client,
        )
    )
    assert validated["problem"]
    assert len(client.requests) == 1
    request = client.requests[0]
    assert request.template_key == "report_source_optimization_issue"
    candidate = json.loads(request.variables["source_candidate_json"])
    assert candidate["source_key"] == "travel.example"
    assert "source_candidates" not in request.variables["source_candidate_json"]
    # 单问题请求只携带该问题规划与已使用文案摘要，不携带其他候选信源数据
    plan_item = json.loads(request.variables["issue_plan_json"])
    assert plan_item["source_key"] == "travel.example"
    used = json.loads(request.variables["used_texts_json"])
    assert isinstance(used, list)
    global_facts = json.loads(request.variables["global_facts_json"])
    assert "source_candidates" not in global_facts


def test_generate_issue_request_id_hides_raw_domain():
    client = _FakeLLMClient(result=_issue_result_model())
    asyncio.run(
        generate_report_source_optimization_issue(
            report=_REPORT,
            fact_snapshot=_valid_v2_facts(),
            plan_item={"source_key": "travel.example", "priority": "P0"},
            accepted_issues=[],
            llm_client=client,
        )
    )
    request_id = client.requests[0].request_id
    assert request_id.startswith("report-1-source-optimization-issue-")
    assert "travel.example" not in request_id


def test_generate_plan_converts_failure_to_error():
    failure = AgentLLMFailure(
        error_code="parse_failed",
        error_message="无法解析",
        prompt_version="2.0.0",
        input_metadata={},
        raw_text="{bad json",
        repair_attempted=True,
    )
    client = _FakeLLMClient(result=failure)
    with pytest.raises(ReportSourceOptimizationError):
        asyncio.run(
            generate_report_source_optimization_plan(
                report=_REPORT, fact_snapshot=_valid_v2_facts(), llm_client=client
            )
        )


def test_generate_issue_converts_transport_error():
    error = AgentLLMError(
        "timeout after retries", category=AgentLLMErrorCategory.TIMEOUT, attempts=2
    )
    client = _FakeLLMClient(raises=error)
    with pytest.raises(ReportSourceOptimizationError) as exc_info:
        asyncio.run(
            generate_report_source_optimization_issue(
                report=_REPORT,
                fact_snapshot=_valid_v2_facts(),
                plan_item={"source_key": "travel.example", "priority": "P0"},
                accepted_issues=[],
                llm_client=client,
            )
        )
    assert "timeout" in str(exc_info.value)


def test_generate_issue_rejects_candidate_outside_facts():
    issue = _valid_issue_output()
    client = _FakeLLMClient(result=_issue_result_model(parsed=ReportSourceOptimizationIssueOutput.model_validate(issue)))
    with pytest.raises(ReportSourceOptimizationError):
        asyncio.run(
            generate_report_source_optimization_issue(
                report=_REPORT,
                fact_snapshot=_valid_v2_facts(),
                plan_item={"source_key": "unknown.example", "priority": "P0"},
                accepted_issues=[],
                llm_client=client,
            )
        )


def test_generate_issue_disabled_switch_raises_config_error(monkeypatch):
    from app.core.config import get_settings

    get_settings.cache_clear()
    monkeypatch.setenv("REPORT_SOURCE_OPTIMIZATION_LLM_ENABLED", "false")
    get_settings.cache_clear()
    try:
        client = _FakeLLMClient(result=_issue_result_model())
        with pytest.raises(ReportSourceOptimizationError) as exc_info:
            asyncio.run(
                generate_report_source_optimization_issue(
                    report=_REPORT,
                    fact_snapshot=_valid_v2_facts(),
                    plan_item={"source_key": "travel.example", "priority": "P0"},
                    accepted_issues=[],
                    llm_client=client,
                )
            )
        assert "开关" in str(exc_info.value) or "ENABLED" in str(exc_info.value)
        assert client.requests == []  # 关闭时不发起任何 LLM 调用
    finally:
        get_settings.cache_clear()


# ---------- 平台允许列表：请求变量、严格子集与一次定向修正 ----------
# 回归：真实二期周报曾因 LLM 返回 platform_name（「DeepSeek移动端」）或简称（doubao）
# 而不是完整 platform_code，触发 expected_platforms 子集校验失败、报告 failed。
# 修复为「请求显式携带允许 code 列表 + 一次有界定向修正」：不删除、不替换、不放宽，
# 两次都不合法仍 fail-closed。


def _long_platform_facts() -> dict:
    """平台 code 使用真实模力指数长码；候选 platform_codes 故意为空。

    允许集合只来自 ``chapter1_metrics.platform_snapshots``；候选侧空列表既不是
    失败原因，也不得被当作允许集合。
    """
    return {
        "schema_version": "2.0",
        "report": {"report_id": 1, "template_code": "competitive_periodic_v2"},
        "chapter1_metrics": {
            "platform_snapshots": [
                {
                    "platform_code": "molizhishu_doubao_mobile",
                    "platform_name": "豆包移动端",
                },
                {
                    "platform_code": "molizhishu_deepseek_mobile",
                    "platform_name": "DeepSeek移动端",
                },
            ],
        },
        "chapter2_work_citations": {},
        "source_candidates": [
            {
                "source_key": "hk.trip.com",
                "source_name": "携程旅行网",
                "source_type": "ota_travel",
                "source_type_name": "OTA/旅行平台",
                "work_count": 2,
                "cited_work_count": 1,
                "citation_count": 3,
                "citation_rate": 0.5,
                "citing_prompt_count": 2,
                "platform_codes": [],
            }
        ],
    }


def _long_platform_issue_output() -> dict:
    return {
        "problem": "hk.trip.com 当前引用集中在单一移动端平台，覆盖不足需要补齐",
        "how_to_optimize": "建议在 hk.trip.com 补充目的地专题与实用问答内容",
        "article_plan": ["发布目的地选择方法文章", "发布高频问题实用问答"],
        "expected_platforms": ["molizhishu_deepseek_mobile"],
        "recommendation": "建议优先补齐高频问题对应内容以提升移动端引用覆盖",
    }


def _long_platform_plan_item() -> dict:
    return {"source_key": "hk.trip.com", "priority": "P0"}


class _SequenceIssueLLMClient:
    """按调用次序返回预设单问题输出；超出后重复最后一项，并记录全部请求。"""

    def __init__(self, outputs: list[dict]) -> None:
        self._outputs = list(outputs)
        self.requests = []

    async def generate_structured(self, request):
        self.requests.append(request)
        index = min(len(self.requests) - 1, len(self._outputs) - 1)
        output = self._outputs[index]
        return _issue_result_model(
            parsed=ReportSourceOptimizationIssueOutput.model_validate(output),
            raw_text=json.dumps(output, ensure_ascii=False),
        )


def _run_long_platform_issue(client) -> tuple[dict, AgentLLMResult]:
    return asyncio.run(
        generate_report_source_optimization_issue(
            report=_REPORT,
            fact_snapshot=_long_platform_facts(),
            plan_item=_long_platform_plan_item(),
            accepted_issues=[],
            llm_client=client,
        )
    )


def _run_long_platform_issue_expecting_error(client) -> str:
    with pytest.raises(ReportSourceOptimizationValidationError) as exc_info:
        _run_long_platform_issue(client)
    return str(exc_info.value)


def test_generate_issue_request_carries_exact_allowed_platform_codes():
    """detail 请求显式携带允许 code 列表；首次生成不带修正指令。"""
    client = _SequenceIssueLLMClient([_long_platform_issue_output()])
    _run_long_platform_issue(client)

    assert len(client.requests) == 1
    request = client.requests[0]
    assert request.template_key == "report_source_optimization_issue"
    variables = request.variables
    assert json.loads(variables["allowed_platform_codes_json"]) == [
        "molizhishu_deepseek_mobile",
        "molizhishu_doubao_mobile",
    ]
    assert variables["platform_retry_instruction"] == ""
    # 渲染后的提示词逐字包含允许 code，并要求逐字复制、禁止名称与简称
    _system_prompt, user_prompt, version = render_prompt(
        "report_source_optimization_issue", variables
    )
    assert "molizhishu_doubao_mobile" in user_prompt
    assert "molizhishu_deepseek_mobile" in user_prompt
    assert "platform_name" in user_prompt
    assert "不得输出允许列表之外" in user_prompt
    assert version == "2.2.0"


def test_issue_validation_accepts_long_platform_code_subset():
    validated = validate_report_source_optimization_issue(
        issue_json=_long_platform_issue_output(),
        fact_snapshot=_long_platform_facts(),
        plan_item=_long_platform_plan_item(),
        accepted_issues=[],
    )
    assert validated["expected_platforms"] == ["molizhishu_deepseek_mobile"]


def test_issue_validation_rejects_mixed_legal_and_illegal_platforms():
    """合法 code + 非法平台混合数组不得直接通过（不放宽为交集）。"""
    issue = _long_platform_issue_output()
    issue["expected_platforms"] = ["molizhishu_deepseek_mobile", "deepseek"]
    with pytest.raises(ReportSourceOptimizationValidationError, match="平台"):
        validate_report_source_optimization_issue(
            issue_json=issue,
            fact_snapshot=_long_platform_facts(),
            plan_item=_long_platform_plan_item(),
            accepted_issues=[],
        )


@pytest.mark.parametrize(
    "illegal_platforms",
    [
        ["DeepSeek移动端"],
        ["deepseek"],
        ["doubao"],
        ["molizhishu-deepseek-mobile"],
    ],
)
def test_generate_issue_platform_retry_recovers_with_verbatim_code(illegal_platforms):
    """首次返回名称 / 简称 / 别名：一次定向修正后按完整 code 通过。"""
    rejected = _long_platform_issue_output()
    rejected["expected_platforms"] = illegal_platforms
    client = _SequenceIssueLLMClient([rejected, _long_platform_issue_output()])

    validated, result = _run_long_platform_issue(client)

    assert validated["expected_platforms"] == ["molizhishu_deepseek_mobile"]
    assert len(client.requests) == 2
    first, retry = client.requests
    assert retry.template_key == first.template_key
    assert retry.request_id != first.request_id
    assert "hk.trip.com" not in retry.request_id
    # 修正请求携带同一允许列表与脱敏错误类别
    assert json.loads(retry.variables["allowed_platform_codes_json"]) == json.loads(
        first.variables["allowed_platform_codes_json"]
    )
    instruction = retry.variables["platform_retry_instruction"]
    assert instruction
    assert "平台" in instruction
    # 不复述 LLM 原文，也不回填被拒绝的平台名
    assert rejected["problem"] not in instruction
    assert json.dumps(rejected, ensure_ascii=False) not in instruction
    assert "DeepSeek移动端" not in instruction
    assert "豆包移动端" not in instruction
    # 返回修正后的结果（storage 据此记录模型）
    assert json.loads(result.raw_text)["expected_platforms"] == [
        "molizhishu_deepseek_mobile"
    ]


def test_generate_issue_platform_retry_is_bounded_and_fails_closed():
    """两次都不合法：有界（首次 + 一次修正）后抛出脱敏校验错误。"""
    rejected = _long_platform_issue_output()
    rejected["expected_platforms"] = ["DeepSeek移动端"]
    client = _SequenceIssueLLMClient([rejected])

    message = _run_long_platform_issue_expecting_error(client)

    assert len(client.requests) == 2  # 绝不无限重试
    assert "平台" in message
    for forbidden in ("DeepSeek移动端", "豆包移动端", "molizhishu", "hk.trip.com"):
        assert forbidden not in message


def test_generate_issue_platform_retry_does_not_silently_trim_illegal_values():
    """混合数组既不放行也不静默删除非法项；修正仍非法即失败。"""
    mixed = _long_platform_issue_output()
    mixed["expected_platforms"] = ["molizhishu_deepseek_mobile", "deepseek"]
    client = _SequenceIssueLLMClient([mixed])

    message = _run_long_platform_issue_expecting_error(client)

    assert len(client.requests) == 2
    assert "平台" in message
    assert "deepseek" not in message


def test_generate_issue_does_not_retry_platform_when_allowlist_missing():
    """事实包没有监测平台时不可修正：不发起修正调用，直接 fail-closed。"""
    facts = _long_platform_facts()
    facts["chapter1_metrics"]["platform_snapshots"] = []
    client = _SequenceIssueLLMClient([_long_platform_issue_output()])

    with pytest.raises(ReportSourceOptimizationValidationError, match="平台"):
        asyncio.run(
            generate_report_source_optimization_issue(
                report=_REPORT,
                fact_snapshot=facts,
                plan_item=_long_platform_plan_item(),
                accepted_issues=[],
                llm_client=client,
            )
        )
    assert len(client.requests) == 1


@pytest.mark.parametrize("field", ["problem", "how_to_optimize"])
def test_generate_issue_source_reference_retry_recovers(field, validation_failure_records):
    rejected = _long_platform_issue_output()
    rejected[field] = "建议补充目的地专题与实用问答内容，提高引用覆盖"
    client = _SequenceIssueLLMClient([rejected, _long_platform_issue_output()])

    validated, result = _run_long_platform_issue(client)

    assert "hk.trip.com" in validated[field]
    assert len(client.requests) == 2
    first, retry = client.requests
    assert first.variables["source_retry_instruction"] == ""
    instruction = retry.variables["source_retry_instruction"]
    assert field in instruction
    assert "source_key" in instruction
    assert "hk.trip.com" not in instruction
    assert rejected[field] not in instruction
    assert retry.variables["source_candidate_json"] == first.variables["source_candidate_json"]
    assert retry.variables["used_texts_json"] == first.variables["used_texts_json"]
    assert retry.failure_context.call_id != first.failure_context.call_id
    assert retry.failure_context.request_id == retry.request_id
    assert "hk.trip.com" not in retry.request_id
    assert result.parsed.model_dump(mode="json") == validated
    assert validation_failure_records == []


@pytest.mark.parametrize("field", ["problem", "how_to_optimize"])
def test_generate_issue_source_reference_retry_fails_closed(field, validation_failure_records):
    rejected = _long_platform_issue_output()
    rejected[field] = "建议补充目的地专题与实用问答内容，提高引用覆盖"
    client = _SequenceIssueLLMClient([rejected])

    message = _run_long_platform_issue_expecting_error(client)

    assert len(client.requests) == 2
    assert message == f"报告 LLM 输出校验失败（{field} 未指明对应信源）"
    assert "hk.trip.com" not in message
    assert len(validation_failure_records) == 1
    record = validation_failure_records[0]
    assert record.call_id == client.requests[1].failure_context.call_id
    assert record.request_id == client.requests[1].request_id
    assert record.source == "geo_monitoring.report"
    assert record.biz_type == "geo_report"
    assert record.biz_id == "1"
    assert record.project_id == 7
    assert record.failure_stage == "parse"
    assert record.error_category == "validation"
    assert record.error_code == "report_issue_validation_failed"
    assert record.error_message == message
    assert json.loads(record.raw_response)[field] == rejected[field]
    assert "hk.trip.com" in record.rendered_prompt
    assert record.model == "fake-report-model"
    assert record.finished_at >= record.started_at


@pytest.mark.parametrize("platform_first", [True, False])
def test_generate_issue_source_reference_and_platform_errors_share_retry_budget(platform_first):
    missing_source = _long_platform_issue_output()
    missing_source["how_to_optimize"] = "建议补齐旅游专题的内容结构，提高引用覆盖"
    illegal_platform = _long_platform_issue_output()
    illegal_platform["expected_platforms"] = ["DeepSeek移动端"]
    outputs = [illegal_platform, missing_source] if platform_first else [missing_source, illegal_platform]
    client = _SequenceIssueLLMClient([*outputs, _long_platform_issue_output()])

    message = _run_long_platform_issue_expecting_error(client)

    assert len(client.requests) == 2
    assert ("how_to_optimize" if platform_first else "expected_platforms") in message


def test_generate_issue_source_reference_retry_preserves_other_quality_checks():
    missing_source = _long_platform_issue_output()
    missing_source["how_to_optimize"] = "建议补齐旅游专题的内容结构，提高引用覆盖"
    duplicate_titles = _long_platform_issue_output()
    duplicate_titles["article_plan"] = ["旅游攻略专题", "旅游攻略专题"]
    client = _SequenceIssueLLMClient([missing_source, duplicate_titles])

    message = _run_long_platform_issue_expecting_error(client)

    assert len(client.requests) == 2
    assert "重复" in message


@pytest.mark.parametrize("sink_mode", ["disabled", "create_error", "write_error"])
def test_generate_issue_source_reference_audit_failure_keeps_original_error(monkeypatch, sink_mode):
    def broken_sink(_record):
        raise RuntimeError("private sink detail")

    def build_sink():
        if sink_mode == "create_error":
            raise RuntimeError("private sink detail")
        return None if sink_mode == "disabled" else broken_sink

    monkeypatch.setattr(optimization_module, "build_llm_failure_sink", build_sink, raising=False)
    rejected = _long_platform_issue_output()
    rejected["how_to_optimize"] = "建议补齐旅游专题的内容结构，提高引用覆盖"
    client = _SequenceIssueLLMClient([rejected])

    message = _run_long_platform_issue_expecting_error(client)

    assert len(client.requests) == 2
    assert message == "报告 LLM 输出校验失败（how_to_optimize 未指明对应信源）"


def test_issue_validation_accepts_registered_source_name():
    issue = _long_platform_issue_output()
    issue["problem"] = "携程旅行网当前引用覆盖不足，需完善旅游专题"
    issue["how_to_optimize"] = "建议在携程旅行网完善攻略内容结构并补充演出交通信息"
    client = _SequenceIssueLLMClient([issue])
    validated, _ = _run_long_platform_issue(client)
    assert validated["how_to_optimize"] == issue["how_to_optimize"]
    assert len(client.requests) == 1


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


def _v2_section_result() -> dict:
    return {
        "schema_version": "2.0",
        "status": "complete",
        "overall_analysis": "基于第 1、2 章事实的总体判断",
        "issue_plan": [{"source_key": "travel.example", "priority": "P0"}],
        "issues": [
            {
                "source_key": "travel.example",
                "priority": "P0",
                "problem": "travel.example 当前引用主要来自单一平台，覆盖不足",
                "how_to_optimize": "建议在 travel.example 补充目的地专题与实用问答内容",
                "article_plan": ["发布目的地选择方法文章", "发布高频问题实用问答"],
                "expected_platforms": ["qwen"],
                "recommendation": "建议优先补齐高频问题对应内容以提升引用覆盖",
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
    assert section["issues"] == []


def test_build_section_v2_issues_merge_deterministic_and_llm_fields():
    """v2 结果：3.1 与 3.2 复用同一 issues 对象，不再维护两套问题/建议文案。"""
    section = build_report_source_optimization_section(
        fact_snapshot=_candidate_facts(),
        result_json=_v2_section_result(),
        schema_version="2.0",
    )
    assert section["status"]["status"] == "complete"
    assert section["overall_analysis"] == "基于第 1、2 章事实的总体判断"
    issue = section["issues"][0]
    # 确定性列来自事实快照
    assert issue["source_key"] == "travel.example"
    assert issue["source_name"] == "旅行站"
    assert issue["source_type"] == "ota_travel"
    assert issue["source_type_name"] == "OTA/旅行平台"
    assert issue["citation_count"] == 3
    # 五项业务内容来自同一对象
    assert issue["priority"] == "P0"
    assert issue["problem"]
    assert issue["how_to_optimize"]
    assert issue["article_plan"]
    assert issue["expected_platforms"] == ["qwen"]
    assert issue["recommendation"]
    # 新文案：不再出现「建议目标」等旧标签
    assert "建议目标" not in section["note"]
    assert section["note"] == (
        "信源、类型与当前引用来自监测事实；总体分析与建议由报告 LLM 基于"
        "第 1、2 章事实生成；建议仅供后续优化执行参考。"
    )


def test_build_section_adapts_legacy_v1_result_readonly():
    """历史 Schema 1.0 结果：按 source_key 连接 priority_rows 与 source_strategies。"""
    result = _valid_result()
    result["source_strategies"][0]["expected_metric"] = "策略目标值"
    section = build_report_source_optimization_section(
        fact_snapshot=_candidate_facts(),
        result_json=result,
        schema_version="1.0",
    )
    assert section["status"]["status"] == "complete"
    assert section["overall_analysis"] == "基于第 1、2 章事实的总体判断"
    issue = section["issues"][0]
    # problem 优先取 source_problem，缺失时取 core_problem
    assert issue["problem"] == "信源问题"
    # recommendation 优先取策略 expected_metric，缺失时取优先级行 expected_metric
    assert issue["recommendation"] == "策略目标值"
    assert issue["how_to_optimize"] == "怎么优化"
    assert issue["article_plan"] == ["文旅攻略主题"]
    assert issue["priority"] == "P0"
    # 只读适配不改写原始结果
    assert result["source_strategies"][0]["expected_metric"] == "策略目标值"


def test_build_section_v1_falls_back_to_priority_row_fields():
    """v1 策略缺失问题/建议时回退到优先级行字段。"""
    result = _valid_result()
    result["source_strategies"][0].pop("source_problem")
    result["source_strategies"][0].pop("expected_metric")
    section = build_report_source_optimization_section(
        fact_snapshot=_candidate_facts(),
        result_json=result,
        schema_version="1.0",
    )
    issue = section["issues"][0]
    assert issue["problem"] == "引用主要来自单一平台"
    assert issue["recommendation"] == "提升 DeepSeek 端引用覆盖"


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
                    "change": "+10%",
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
                    "change": "+5%",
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
    # 范围状态不再进入 LLM 事实包（底层 context 的同名字段保留）
    assert "query_scope" not in snapshot["chapter2_work_citations"]
    assert "data_scope" not in candidate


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
    assert "data_scope" not in candidate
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


def test_fact_snapshot_omits_report_scope_statuses():
    """事实包 Schema 2.0：不得再携带 query_scope / data_scope / partial / completed。"""
    snapshot = build_report_source_optimization_fact_snapshot(
        report=SimpleNamespace(id=1), context=_sample_context()
    )
    serialized = json.dumps(snapshot, ensure_ascii=False)
    assert snapshot["schema_version"] == "2.0"
    for forbidden in ("query_scope", "data_scope", "partial", "completed"):
        assert forbidden not in serialized
