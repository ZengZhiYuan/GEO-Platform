"""geo_llm_call_log 泛化模型与共享失败记录器测试（统一 LLM 失败审计）。"""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import delete, func, select

from app.core.llm_failure_log import (
    DbLLMFailureSink,
    LLMCallContext,
    LLMCallFailureRecord,
    LLMFailureSource,
    purge_expired_llm_failure_logs,
)
from app.core.timezone import now_store
from app.models.llm_call_log import LLMCallLog


def test_report_llm_failure_source_registered_and_round_trip(session_factory):
    """报告 LLM 失败来源 geo_monitoring.report 已登记，并复用既有失败审计机制落库。"""
    source = LLMFailureSource.GEO_MONITORING_REPORT
    assert source.value == "geo_monitoring.report"
    context = LLMCallContext.new(
        source=source,
        operation="report_source_optimization",
        biz_type="geo_report",
        biz_id="7",
        project_id=3,
        tenant_id=9,
    )
    record = LLMCallFailureRecord.from_context(
        context,
        failure_stage="parse",
        error_category="parse",
        error_code="parse_failed",
        error_message="报告 LLM 输出校验失败",
        template_key="report_source_optimization",
        prompt_version="1.0.0",
        attempts=1,
        repair_attempted=False,
    )
    sink = DbLLMFailureSink(session_factory=session_factory)
    sink(record)
    with session_factory() as db:
        rows = db.execute(
            select(LLMCallLog).where(LLMCallLog.call_id == record.call_id)
        ).scalars().all()
    assert len(rows) == 1
    loaded = rows[0]
    assert loaded.source == "geo_monitoring.report"
    assert loaded.operation == "report_source_optimization"
    assert loaded.biz_type == "geo_report"
    assert loaded.biz_id == "7"
    assert loaded.template_key == "report_source_optimization"
    assert loaded.error_code == "parse_failed"


def test_unified_llm_call_log_round_trip(session_factory):
    row = LLMCallLog(
        call_id="7b9b4f3d-396d-4da9-8f41-dbf1ff0cf6a9",
        request_id="analysis-source-domain-1",
        source="geo_monitoring.analysis",
        operation="source_domain_classifier",
        biz_type="monitor_run",
        biz_id="7",
        project_id=3,
        run_id=7,
        tenant_id=9,
        platform_code="qwen",
        provider="openai_compatible",
        model="agent-model",
        template_key="classify_domain_source_types",
        prompt_version="1.0",
        failure_stage="invoke",
        error_category="timeout",
        error_code="timeout",
        error_message="request timed out",
        attempts=2,
        repair_attempted=False,
    )
    with session_factory() as db:
        db.add(row)
        db.commit()
        loaded = db.get(LLMCallLog, row.id)
    assert loaded.call_id == row.call_id
    assert loaded.source == "geo_monitoring.analysis"
    assert loaded.attempts == 2


def test_repair_diagnostics_round_trip_keeps_empty_string_and_none(session_factory):
    context = LLMCallContext.new(
        source=LLMFailureSource.GEO_MONITORING_ANALYSIS,
        operation="source_domain_classifier",
    )
    record = LLMCallFailureRecord.from_context(
        context,
        failure_stage="parse",
        error_category="validation",
        initial_parse_error="validation error: items",
        repair_raw_response="",
        repair_parse_error="json decode error",
    )
    DbLLMFailureSink(session_factory)(record)
    with session_factory() as db:
        loaded = db.scalar(
            select(LLMCallLog).where(LLMCallLog.call_id == context.call_id)
        )
    assert loaded.initial_parse_error == "validation error: items"
    assert loaded.repair_raw_response == ""
    assert loaded.repair_parse_error == "json decode error"

    # 未调用 repair 时三个字段保持 NULL，与空字符串可区分
    plain = LLMCallFailureRecord.from_context(
        LLMCallContext.new(
            source=LLMFailureSource.GEO_MONITORING_ANALYSIS,
            operation="source_domain_classifier",
        ),
        failure_stage="invoke",
        error_category="timeout",
    )
    DbLLMFailureSink(session_factory)(plain)
    with session_factory() as db:
        loaded_plain = db.scalar(
            select(LLMCallLog).where(LLMCallLog.call_id == plain.call_id)
        )
    assert loaded_plain.initial_parse_error is None
    assert loaded_plain.repair_raw_response is None
    assert loaded_plain.repair_parse_error is None


def test_sink_keeps_one_row_per_call_id_and_allows_no_run(session_factory):
    context = LLMCallContext.new(
        source=LLMFailureSource.GEO_GENERATE_COMPETITOR_ALIAS,
        operation="generate_competitor_aliases",
        biz_type="project",
        biz_id="41",
        project_id=41,
        tenant_id=8,
    )
    record = LLMCallFailureRecord.from_context(
        context,
        failure_stage="setup",
        error_category="config",
        error_code="missing_configuration",
        error_message="missing model",
        attempts=0,
    )
    sink = DbLLMFailureSink(session_factory)
    sink(record)
    sink(record)
    with session_factory() as db:
        assert db.scalar(select(func.count()).select_from(LLMCallLog)) == 1
        stored = db.scalar(
            select(LLMCallLog).where(LLMCallLog.call_id == context.call_id)
        )
        assert stored.run_id is None
        assert stored.source == "geo_generate.competitor_alias"
        assert stored.attempts == 0
        assert stored.error_category == "config"


def test_sink_redacts_before_truncation(session_factory):
    secret = "sk-super-secret-value"
    context = LLMCallContext.new(
        source=LLMFailureSource.GEO_MONITORING_ANALYSIS,
        operation="source_domain_classifier",
    )
    # 构造跨截断边界的正文：先截断会残留密钥残片，先脱敏则整体替换
    message = f"failed calling llm with key {secret}" + "x" * 20000
    record = LLMCallFailureRecord.from_context(
        context,
        failure_stage="invoke",
        error_category="network",
        error_message=message,
        initial_parse_error=f"parse error with {secret}",
        repair_raw_response=f"raw with {secret}",
        repair_parse_error=f"repair error with {secret}",
    )
    sink = DbLLMFailureSink(session_factory, max_chars=200, secrets=[secret])
    sink(record)
    with session_factory() as db:
        stored = db.scalar(
            select(LLMCallLog).where(LLMCallLog.call_id == context.call_id)
        )
    assert "[REDACTED]" in stored.error_message
    assert secret not in stored.error_message
    assert len(stored.error_message) <= 200
    assert secret not in stored.initial_parse_error
    assert secret not in stored.repair_raw_response
    assert secret not in stored.repair_parse_error


def test_sink_default_secrets_include_generate_llm_api_key(
    session_factory, monkeypatch
):
    """Codex P0：生成域 API key 必须进入兜底脱敏 secrets，不在显式名单时也被替换。"""
    from app.core import config as core_config
    from tests.test_config import make_settings

    generate_key = "sk-generate-llm-secret"
    monkeypatch.setattr(
        core_config,
        "get_settings",
        lambda: make_settings(GEO_GENERATE_LLM_API_KEY=generate_key),
    )
    context = LLMCallContext.new(
        source=LLMFailureSource.GEO_GENERATE_KNOWLEDGE_SUMMARY,
        operation="execute_ai_summary",
    )
    record = LLMCallFailureRecord.from_context(
        context,
        failure_stage="setup",
        error_category="config",
        error_message=f"bad credential {generate_key} in message",
    )
    sink = DbLLMFailureSink(session_factory)  # 不传 secrets，走兜底
    sink(record)
    with session_factory() as db:
        stored = db.scalar(
            select(LLMCallLog).where(LLMCallLog.call_id == context.call_id)
        )
    assert generate_key not in stored.error_message
    assert "[REDACTED]" in stored.error_message


def test_sink_swallows_session_factory_failure():
    def broken_factory():
        raise RuntimeError("db down")

    context = LLMCallContext.new(
        source=LLMFailureSource.GEO_MONITORING_EVALUATION_TAGS,
        operation="cluster_evaluation_tags",
    )
    record = LLMCallFailureRecord.from_context(
        context,
        failure_stage="invoke",
        error_category="timeout",
        error_message="boom",
    )
    # 日志写入失败不得向调用方抛出
    DbLLMFailureSink(broken_factory)(record)


def test_purge_expired_llm_failure_logs_hard_deletes_only_expired_rows(session_factory):
    old_context = LLMCallContext.new(
        source=LLMFailureSource.GEO_MONITORING_ANALYSIS, operation="source_domain_classifier"
    )
    fresh_context = LLMCallContext.new(
        source=LLMFailureSource.GEO_MONITORING_ANALYSIS, operation="source_domain_classifier"
    )
    sink = DbLLMFailureSink(session_factory)
    sink(
        LLMCallFailureRecord.from_context(
            old_context,
            failure_stage="invoke",
            error_category="timeout",
            error_message="old failure",
            finished_at=now_store() - timedelta(days=100),
        )
    )
    sink(
        LLMCallFailureRecord.from_context(
            fresh_context,
            failure_stage="invoke",
            error_category="timeout",
            error_message="fresh failure",
            finished_at=now_store(),
        )
    )
    with session_factory() as db:
        deleted = purge_expired_llm_failure_logs(db, retention_days=90)
        assert deleted == 1
        assert db.scalar(select(func.count()).select_from(LLMCallLog)) == 1
        assert (
            db.scalar(
                select(LLMCallLog).where(LLMCallLog.call_id == fresh_context.call_id)
            )
            is not None
        )
        assert (
            db.scalar(
                select(LLMCallLog).where(LLMCallLog.call_id == old_context.call_id)
            )
            is None
        )


def test_purge_disabled_when_retention_days_zero(session_factory):
    context = LLMCallContext.new(
        source=LLMFailureSource.GEO_MONITORING_ANALYSIS, operation="source_domain_classifier"
    )
    DbLLMFailureSink(session_factory)(
        LLMCallFailureRecord.from_context(
            context,
            failure_stage="invoke",
            error_category="timeout",
            error_message="old failure",
            finished_at=now_store() - timedelta(days=365),
        )
    )
    with session_factory() as db:
        assert purge_expired_llm_failure_logs(db, retention_days=0) == 0
        assert db.scalar(select(func.count()).select_from(LLMCallLog)) == 1


def _capturing_failing_client(captured):
    """传输层超时失败并捕获失败记录的 Agent 客户端。"""
    import httpx
    from openai import APITimeoutError

    from app.geo_monitoring.agents.llm import AgentLLMConfig, create_agent_llm_client
    from tests.geo_monitoring.agents.test_llm import FakeTransport

    config = AgentLLMConfig(
        base_url="https://agent-llm.test/v1",
        api_key="sk-agent-test-secret",
        model="agent-model",
        timeout_seconds=5.0,
        max_attempts=1,
    )
    request = httpx.Request("POST", "https://agent-llm.test/v1/chat/completions")
    return create_agent_llm_client(
        config,
        transport=FakeTransport([APITimeoutError(request)]),
        failure_sink=captured.append,
    )


def test_evaluation_tags_failure_records_run_context(session_factory):
    import asyncio

    import pytest

    from app.geo_monitoring.agents.llm import AgentLLMError
    from app.geo_monitoring.models import MonitorRun
    from app.geo_monitoring.services import evaluation_tags as evaluation_tags_service
    from tests.geo_monitoring.agents.test_graph import _seed_run
    from tests.geo_monitoring.observation_factories import init_segment_ids

    init_segment_ids(session_factory)
    captured = []
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))
        run = db.get(MonitorRun, seeded["run_id"])
        run.tenant_id = 9
        with pytest.raises(AgentLLMError):
            asyncio.run(
                evaluation_tags_service._call_llm_cluster(
                    client=_capturing_failing_client(captured),
                    prompt_text="哪个品牌更好？",
                    observations=[],
                    limit=5,
                    max_answers=3,
                    run=run,
                )
            )
    assert len(captured) == 1
    assert (
        captured[0].source == LLMFailureSource.GEO_MONITORING_EVALUATION_TAGS.value
    )
    assert captured[0].operation == "cluster_evaluation_tags"
    assert captured[0].biz_type == "monitor_run"
    assert captured[0].biz_id == str(seeded["run_id"])
    assert captured[0].run_id == seeded["run_id"]
    assert captured[0].project_id == seeded["project_id"]
    assert captured[0].tenant_id == 9


def test_domain_classifier_failure_records_run_context(session_factory):
    from app.geo_monitoring.models import MonitorRun
    from app.geo_monitoring.services.domain_source_types import (
        classify_run_source_types,
    )
    from tests.geo_monitoring.observation_factories import init_segment_ids
    from tests.geo_monitoring.test_domain_source_type_classifier import (
        _CitationSpec,
        _seed_classifier_run,
    )

    init_segment_ids(session_factory)
    captured = []
    with session_factory() as db:
        seeded = _seed_classifier_run(
            db,
            citations=[
                _CitationSpec(domain="unknown-a.test", url="https://unknown-a.test/x"),
            ],
        )
        run = db.get(MonitorRun, seeded["run_id"])
        run.tenant_id = 9
        classify_run_source_types(
            db, seeded["run_id"], llm_client=_capturing_failing_client(captured)
        )
    assert len(captured) == 1
    assert captured[0].source == LLMFailureSource.GEO_MONITORING_ANALYSIS.value
    assert captured[0].operation == "source_domain_classifier"
    assert captured[0].biz_type == "monitor_run"
    assert captured[0].biz_id == str(seeded["run_id"])
    assert captured[0].run_id == seeded["run_id"]
    assert captured[0].project_id == seeded["project_id"]
    assert captured[0].tenant_id == 9
    assert captured[0].platform_code is None


def _seed_unified_log(
    session_factory,
    *,
    source="geo_generate.competitor_alias",
    operation="generate_competitor_aliases",
    biz_type="project",
    biz_id="41",
    project_id=41,
    run_id=None,
    tenant_id=8,
    request_id=None,
    failure_stage="invoke",
    error_category="timeout",
    started_at=None,
    finished_at=None,
    raw_response="raw-response-1",
    initial_parse_error=None,
    repair_raw_response=None,
    repair_parse_error=None,
) -> str:
    """经共享 sink 写入一条泛化失败日志，返回 call_id。"""
    context = LLMCallContext.new(
        source=LLMFailureSource(source),
        operation=operation,
        request_id=request_id,
        biz_type=biz_type,
        biz_id=biz_id,
        project_id=project_id,
        run_id=run_id,
        tenant_id=tenant_id,
    )
    record = LLMCallFailureRecord.from_context(
        context,
        failure_stage=failure_stage,
        error_category=error_category,
        error_code="sdk_timeout",
        error_message="request timed out",
        rendered_prompt="prompt-1",
        raw_response=raw_response,
        attempts=2,
        started_at=started_at,
        finished_at=finished_at,
        initial_parse_error=initial_parse_error,
        repair_raw_response=repair_raw_response,
        repair_parse_error=repair_parse_error,
    )
    DbLLMFailureSink(session_factory)(record)
    return context.call_id


def test_global_llm_call_logs_list_is_summary_only_and_filters(client, session_factory):
    _seed_unified_log(
        session_factory,
        source="geo_generate.competitor_alias",
        biz_id="41",
        initial_parse_error="validation error: items",
        repair_raw_response="",
        repair_parse_error="json decode error",
    )
    response = client.get(
        "/api/geo-monitoring/llm-call-logs",
        params={"source": "geo_generate.competitor_alias"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["code"] == 0
    item = body["data"]["items"][0]
    assert item["source"] == "geo_generate.competitor_alias"
    assert item["has_rendered_prompt"] is True
    assert "rendered_prompt" not in item
    # repair 诊断：列表只输出存在标记，不返回正文
    assert item["has_initial_parse_error"] is True
    assert item["has_repair_raw_response"] is True
    assert item["has_repair_parse_error"] is True
    assert "initial_parse_error" not in item
    assert "repair_raw_response" not in item
    assert "repair_parse_error" not in item

    detail = client.get(f"/api/geo-monitoring/llm-call-logs/{item['call_id']}")
    assert detail.status_code == 200
    assert detail.json()["data"]["rendered_prompt"] == "prompt-1"
    assert detail.json()["data"]["initial_parse_error"] == "validation error: items"
    assert detail.json()["data"]["repair_raw_response"] == ""
    assert detail.json()["data"]["repair_parse_error"] == "json decode error"
    assert "has_initial_parse_error" not in detail.json()["data"]

    # 标准与 /v1 兼容前缀均可访问
    legacy = client.get(
        "/api/v1/geo-monitoring/llm-call-logs",
        params={"source": "geo_generate.competitor_alias"},
    )
    assert legacy.json()["code"] == 0
    assert legacy.json()["data"]["items"][0]["call_id"] == item["call_id"]


def test_empty_raw_response_kept_not_none_in_list_and_detail(client, session_factory):
    # 主调用成功但返回空文本：raw_response 必须持久化为 "" 而非 NULL，
    # 列表存在标记为 True，详情返回空字符串正文（与「传输失败无响应」区分）
    call_id = _seed_unified_log(
        session_factory,
        source="geo_monitoring.analysis",
        operation="source_domain_classifier",
        raw_response="",
        initial_parse_error="json decode error: Expecting value",
        repair_raw_response="",
        repair_parse_error="json decode error: Expecting value",
    )

    response = client.get(
        "/api/geo-monitoring/llm-call-logs",
        params={"operation": "source_domain_classifier"},
    )
    assert response.status_code == 200
    item = response.json()["data"]["items"][0]
    assert item["call_id"] == call_id
    assert item["has_raw_response"] is True
    assert item["has_initial_parse_error"] is True
    assert item["has_repair_raw_response"] is True
    assert "raw_response" not in item

    detail = client.get(f"/api/geo-monitoring/llm-call-logs/{call_id}")
    assert detail.status_code == 200
    data = detail.json()["data"]
    assert data["raw_response"] == ""
    assert data["initial_parse_error"] == "json decode error: Expecting value"
    assert data["repair_raw_response"] == ""
    assert "has_raw_response" not in data


def test_global_llm_call_logs_combined_filters_order_and_pagination(
    client, session_factory
):
    base = now_store()
    older = _seed_unified_log(
        session_factory,
        error_category="timeout",
        started_at=base - timedelta(days=2),
        finished_at=base - timedelta(days=2),
    )
    newer = _seed_unified_log(
        session_factory,
        error_category="rate_limited",
        started_at=base - timedelta(days=1),
        finished_at=base - timedelta(days=1),
    )
    _seed_unified_log(
        session_factory,
        source="geo_monitoring.analysis",
        operation="source_domain_classifier",
        biz_type="monitor_run",
        biz_id="7",
        error_category="timeout",
        started_at=base,
        finished_at=base,
    )

    # (source, error_category, start_at/end_at) 组合筛选
    filtered = client.get(
        "/api/geo-monitoring/llm-call-logs",
        params={
            "source": "geo_generate.competitor_alias",
            "error_category": "timeout",
            "start_at": (base - timedelta(days=3)).isoformat(),
            "end_at": base.isoformat(),
        },
    )
    data = filtered.json()["data"]
    assert data["total"] == 1
    assert [item["call_id"] for item in data["items"]] == [older]
    assert data["page"] == 1
    assert data["page_size"] == 50

    # 排序 finished_at DESC, id DESC
    ordered = client.get(
        "/api/geo-monitoring/llm-call-logs",
        params={"source": "geo_generate.competitor_alias"},
    )
    assert [item["call_id"] for item in ordered.json()["data"]["items"]] == [
        newer,
        older,
    ]

    # 分页
    paged = client.get(
        "/api/geo-monitoring/llm-call-logs",
        params={
            "source": "geo_generate.competitor_alias",
            "page": 2,
            "page_size": 1,
        },
    )
    assert paged.json()["data"]["total"] == 2
    assert [item["call_id"] for item in paged.json()["data"]["items"]] == [older]


def test_run_llm_call_logs_maps_agent_code_to_operation(client, session_factory):
    from app.geo_monitoring.models import MonitorRun
    from tests.geo_monitoring.agents.test_graph import _seed_run
    from tests.geo_monitoring.observation_factories import init_segment_ids

    init_segment_ids(session_factory)
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))
        run = db.get(MonitorRun, seeded["run_id"])
        run.tenant_id = 8
        db.commit()
    call_id = _seed_unified_log(
        session_factory,
        source="geo_monitoring.analysis",
        operation="source_domain_classifier",
        biz_type="monitor_run",
        biz_id=str(seeded["run_id"]),
        project_id=seeded["project_id"],
        run_id=seeded["run_id"],
        tenant_id=8,
    )

    # 旧 agent_code 参数映射为 operation 筛选；兼容响应保留 agent_code 字段
    response = client.get(
        f"/api/geo-monitoring/runs/{seeded['run_id']}/llm-call-logs",
        params={"agent_code": "source_domain_classifier"},
    )
    assert response.status_code == 200
    item = response.json()["data"]["items"][0]
    assert item["call_id"] == call_id
    assert item["agent_code"] == "source_domain_classifier"
    assert item["operation"] == "source_domain_classifier"
    assert item["source"] == "geo_monitoring.analysis"
    assert item["has_rendered_prompt"] is True
    assert "rendered_prompt" not in item

    # run 不存在 → 40400
    missing = client.get("/api/geo-monitoring/runs/99999/llm-call-logs")
    assert missing.json()["code"] == 40400


def test_llm_call_log_timestamps_serialized_as_utc(client, session_factory):
    """时间出参必须归一化为 UTC Z 格式，不得输出 naive 裸时间。"""
    base = now_store()
    _seed_unified_log(
        session_factory,
        started_at=base - timedelta(days=1),
        finished_at=base - timedelta(days=1),
    )
    response = client.get(
        "/api/geo-monitoring/llm-call-logs",
        params={"source": "geo_generate.competitor_alias"},
    )
    assert response.status_code == 200
    item = response.json()["data"]["items"][0]
    assert item["started_at"].endswith("Z"), item["started_at"]
    assert item["finished_at"].endswith("Z"), item["finished_at"]


def test_llm_call_log_time_filter_rejects_naive_datetime(client, session_factory):
    """时间筛选必须带时区偏移，裸时间返回 422。"""
    _seed_unified_log(session_factory)
    response = client.get(
        "/api/geo-monitoring/llm-call-logs",
        params={
            "start_at": "2026-07-16T00:00:00",
            "end_at": "2026-07-16T23:59:59",
        },
    )
    assert response.json()["code"] == 422


def test_llm_call_log_detail_missing_returns_40400(client, session_factory):
    response = client.get(
        "/api/geo-monitoring/llm-call-logs/00000000-0000-0000-0000-000000000000"
    )
    assert response.json()["code"] == 40400


_AUTH_TOKEN_MAP = (
    '[{"token":"tenant-a-token","tenant_id":100,"actor_id":1001},'
    '{"token":"tenant-b-token","tenant_id":200,"actor_id":2001}]'
)


@pytest.fixture
def auth_enabled_client(session_factory, monkeypatch):
    """等价 test_security.auth_enabled_client，供跨租户日志隔离测试。"""
    monkeypatch.setenv("APP_DEBUG", "false")
    monkeypatch.setenv("API_AUTH_ENABLED", "true")
    monkeypatch.setenv("API_AUTH_TOKEN_MAP_JSON", _AUTH_TOKEN_MAP)
    from fastapi.testclient import TestClient

    from app.core.config import get_settings
    from app.core.database import get_db
    from app.geo_monitoring.services import collection as collection_service
    from app.main import create_app

    get_settings.cache_clear()
    app = create_app()
    collection_service.configure_runtime(
        collection_service.build_default_runtime(session_factory=session_factory)
    )

    def override_get_db():
        session = session_factory()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = override_get_db
    try:
        with TestClient(app, raise_server_exceptions=False) as test_client:
            yield test_client
    finally:
        app.dependency_overrides.clear()
        collection_service.reset_runtime()
        get_settings.cache_clear()


def test_llm_call_log_detail_and_list_are_tenant_scoped(
    auth_enabled_client, session_factory
):
    call_id = _seed_unified_log(
        session_factory,
        tenant_id=100,
        biz_id="41",
        initial_parse_error="validation error: items",
        repair_raw_response="",
        repair_parse_error="json decode error",
    )

    cross = auth_enabled_client.get(
        f"/api/geo-monitoring/llm-call-logs/{call_id}",
        headers={"Authorization": "Bearer tenant-b-token"},
    )
    assert cross.json()["code"] == 40400

    own = auth_enabled_client.get(
        f"/api/geo-monitoring/llm-call-logs/{call_id}",
        headers={"Authorization": "Bearer tenant-a-token"},
    )
    assert own.json()["code"] == 0
    assert own.json()["data"]["rendered_prompt"] == "prompt-1"
    assert own.json()["data"]["repair_raw_response"] == ""

    other_list = auth_enabled_client.get(
        "/api/geo-monitoring/llm-call-logs",
        headers={"Authorization": "Bearer tenant-b-token"},
    )
    assert other_list.json()["data"]["total"] == 0


def test_sentiment_failure_records_run_context(session_factory):
    import asyncio

    from app.geo_monitoring.models import MonitorRun
    from app.geo_monitoring.services.brand_sentiment import (
        extract_observation_brand_sentiments_for_run,
    )
    from tests.geo_monitoring.observation_factories import init_segment_ids
    from tests.geo_monitoring.test_brand_sentiment_analysis import (
        _seed_fact_sentiment_observation,
    )

    init_segment_ids(session_factory)
    captured = []
    with session_factory() as db:
        seeded = _seed_fact_sentiment_observation(db)
        run = db.get(MonitorRun, seeded["run_id"])
        run.tenant_id = 9
        asyncio.run(
            extract_observation_brand_sentiments_for_run(
                db,
                run_id=seeded["run_id"],
                llm_client=_capturing_failing_client(captured),
                brand_names={
                    seeded["target_brand_id"]: "杭州宋城",
                    seeded["competitor_brand_id"]: "竞品乐园",
                },
                target_brand_id=seeded["target_brand_id"],
                target_aliases=("宋城千古情",),
                competitor_brand_ids=(seeded["competitor_brand_id"],),
            )
        )
    # 目标与竞品品牌各产生一个 job，均失败并各自记录
    assert len(captured) == 2
    assert all(
        record.source == LLMFailureSource.GEO_MONITORING_ANALYSIS.value
        and record.operation == "extract_brand_sentiment_phrases"
        and record.biz_type == "monitor_run"
        and record.biz_id == str(seeded["run_id"])
        and record.run_id == seeded["run_id"]
        and record.project_id == seeded["project_id"]
        and record.tenant_id == 9
        and record.platform_code == "sent_fact"
        for record in captured
    )
