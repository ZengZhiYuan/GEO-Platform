"""geo_llm_call_log 模型与查询 API 测试。"""

from __future__ import annotations

from datetime import datetime

import httpx
import pytest
from openai import APITimeoutError

from app.core.config import Settings
from app.geo_monitoring.agents.llm import (
    LLMCallFailureRecord,
    create_agent_llm_client,
)
from app.geo_monitoring.services import analysis as analysis_module
from app.geo_monitoring.services.analysis import (
    DbLLMFailureSink,
    LLMCallLog,
    build_agent_llm_config,
    run_analysis,
)
from tests.geo_monitoring.agents.test_graph import _seed_run
from tests.test_config import make_settings


def test_llm_call_log_round_trip(session_factory):
    with session_factory() as db:
        log = LLMCallLog(
            run_id=1,
            agent_code="assess_risk",
            platform_code="qwen",
            template_key="assess_risk",
            request_id="run-1-qwen-assess_risk",
            prompt_version="1.0",
            error_category="timeout",
            error_message="agent llm failed after 2 attempts",
            rendered_prompt="system: ...",
            raw_response=None,
            repair_attempted=False,
            attempts=2,
        )
        db.add(log)
        db.commit()
        log_id = log.id

    with session_factory() as db:
        row = db.get(LLMCallLog, log_id)
        assert row.run_id == 1
        assert row.error_category == "timeout"
        assert row.attempts == 2
        assert row.rendered_prompt == "system: ..."


def test_db_sink_inserts_then_upserts_same_request_id(session_factory):
    sink = DbLLMFailureSink(session_factory)
    record = LLMCallFailureRecord(
        run_id=7,
        agent_code="assess_risk",
        platform_code="qwen",
        template_key="assess_risk",
        request_id="run-7-qwen-assess_risk",
        prompt_version="1.0",
        error_category="timeout",
        error_message="agent llm failed after 2 attempts",
        rendered_prompt="system prompt",
        raw_response=None,
        repair_attempted=False,
        attempts=2,
        prompt_tokens=None,
        completion_tokens=None,
        started_at=datetime(2026, 8, 7, 10, 0, 0),
        finished_at=datetime(2026, 8, 7, 10, 0, 1),
    )
    sink(record)
    with session_factory() as db:
        from sqlalchemy import func, select

        assert (
            db.scalar(
                select(func.count()).select_from(LLMCallLog).where(LLMCallLog.run_id == 7)
            )
            == 1
        )

    sink(record)  # 同 request_id 再次失败：upsert 覆盖，不新增行
    with session_factory() as db:
        from sqlalchemy import func, select

        assert (
            db.scalar(
                select(func.count()).select_from(LLMCallLog).where(LLMCallLog.run_id == 7)
            )
            == 1
        )


def test_db_sink_skips_record_without_run_id(session_factory):
    """无 run 上下文的失败记录直接跳过，不落库（sink 只记录分析链路失败）。"""
    sink = DbLLMFailureSink(session_factory)
    record = LLMCallFailureRecord(
        run_id=None,
        agent_code="assess_risk",
        platform_code=None,
        template_key="assess_risk",
        request_id="r-no-run",
        prompt_version="1.0",
        error_category="provider",
        error_message="boom",
        rendered_prompt=None,
        raw_response=None,
        repair_attempted=False,
        attempts=1,
        prompt_tokens=None,
        completion_tokens=None,
        started_at=datetime(2026, 8, 7, 10, 0, 0),
        finished_at=datetime(2026, 8, 7, 10, 0, 1),
    )
    sink(record)  # 直接返回，不抛异常
    with session_factory() as db:
        from sqlalchemy import func, select

        assert (
            db.scalar(
                select(func.count())
                .select_from(LLMCallLog)
                .where(LLMCallLog.request_id == "r-no-run")
            )
            == 0
        )


def test_db_sink_swallows_write_errors(session_factory):
    def _broken_factory():
        raise RuntimeError("db down")

    sink = DbLLMFailureSink(_broken_factory)
    record = LLMCallFailureRecord(
        run_id=1,
        agent_code="assess_risk",
        platform_code=None,
        template_key="assess_risk",
        request_id="r1",
        prompt_version="1.0",
        error_category="provider",
        error_message="boom",
        rendered_prompt=None,
        raw_response=None,
        repair_attempted=False,
        attempts=1,
        prompt_tokens=None,
        completion_tokens=None,
        started_at=datetime(2026, 8, 7, 10, 0, 0),
        finished_at=datetime(2026, 8, 7, 10, 0, 1),
    )
    sink(record)  # 不抛异常


def test_resolve_agent_llm_client_wires_sink_when_enabled(monkeypatch):
    captured: dict = {}

    def _fake_create(config, *, transport=None, failure_sink=None):
        captured["failure_sink"] = failure_sink
        return object()

    monkeypatch.setattr(analysis_module, "create_agent_llm_client", _fake_create)
    monkeypatch.setattr(analysis_module, "build_agent_llm_config", lambda s: object())

    settings = make_settings(LLM_FAILURE_LOG_ENABLED=True)
    analysis_module.resolve_agent_llm_client(settings)
    assert captured["failure_sink"] is not None

    captured.clear()
    settings = make_settings(LLM_FAILURE_LOG_ENABLED=False)
    analysis_module.resolve_agent_llm_client(settings)
    assert captured["failure_sink"] is None


class FailingTransport:
    async def create_chat_completion(self, **kwargs):
        request = httpx.Request("POST", "http://llm.test/chat/completions")
        raise APITimeoutError(request)


def test_run_analysis_with_failing_llm_writes_llm_call_log(session_factory):
    from sqlalchemy import select

    from app.core.id_generator_runtime import (
        next_segment_id,
        shutdown_id_generator,
    )
    from app.geo_monitoring.observation_models import Observation, ObservationCitation
    from tests.geo_monitoring.observation_factories import init_segment_ids

    init_segment_ids(session_factory)
    try:
        with session_factory() as db:
            seeded = _seed_run(db, platforms=("qwen",))
            run_id = seeded["run_id"]
            # 未知域名（不与项目 official_domain=example.com 同后缀）强制
            # source_domain_classifier 走 LLM，验证失败记录落表
            obs = db.execute(
                select(Observation).where(Observation.run_id == run_id)
            ).scalar_one()
            db.add(
                ObservationCitation(
                    id=next_segment_id(),
                    observation_id=obs.id,
                    citation_no=1,
                    title="未知来源",
                    url="https://unknown-site.net/a",
                    domain="unknown-site.net",
                    is_citation=True,
                )
            )
            db.commit()

        settings = make_settings(
            AGENT_LLM_BASE_URL="https://llm.test/v1",
            AGENT_LLM_API_KEY="sk-test-key",
            AGENT_LLM_MODEL="test-model",
            LLM_FAILURE_LOG_ENABLED=True,
        )
        client = create_agent_llm_client(
            build_agent_llm_config(settings),
            transport=FailingTransport(),
            failure_sink=DbLLMFailureSink(session_factory),
        )
        with session_factory() as db:
            result = run_analysis(db, run_id, llm_client=client)

        assert result["analysis_status"] == "partial_success"
        with session_factory() as db:
            from sqlalchemy import select

            rows = db.scalars(
                select(LLMCallLog).where(LLMCallLog.run_id == run_id)
            ).all()
            assert rows
            assert all(row.error_category == "timeout" for row in rows)
            assert any(row.agent_code == "source_domain_classifier" for row in rows)
    finally:
        shutdown_id_generator()


def _seed_log_rows(session_factory, run_id: int) -> None:
    with session_factory() as db:
        for i, (agent, category) in enumerate(
            [
                ("assess_risk", "timeout"),
                ("generate_insights", "parse"),
                ("classify_recommendation", "provider"),
            ],
            start=1,
        ):
            db.add(
                LLMCallLog(
                    run_id=run_id,
                    agent_code=agent,
                    platform_code="qwen",
                    template_key=agent,
                    request_id=f"req-{i}",
                    prompt_version="1.0",
                    error_category=category,
                    error_message=f"err-{category}",
                    rendered_prompt=f"prompt-{i}",
                    raw_response=f"raw-{i}",
                    repair_attempted=False,
                    attempts=1,
                    started_at=datetime(2026, 8, 7, 10, 0, 0),
                    finished_at=datetime(2026, 8, 7, 10, 0, 1),
                )
            )
        db.commit()


def test_list_llm_call_logs_paginates_and_filters(client, session_factory):
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))
        run_id = seeded["run_id"]
    _seed_log_rows(session_factory, run_id)

    response = client.get(
        f"/api/geo-monitoring/runs/{run_id}/llm-call-logs",
        params={"agent_code": "assess_risk"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["code"] == 0
    assert body["data"]["total"] == 1
    item = body["data"]["items"][0]
    assert item["agent_code"] == "assess_risk"
    assert item["error_category"] == "timeout"
    assert item["rendered_prompt"] == "prompt-1"
    assert item["raw_response"] == "raw-1"
    assert item["started_at"].startswith("2026-08-07")

    response = client.get(
        f"/api/geo-monitoring/runs/{run_id}/llm-call-logs",
        params={"error_category": "parse", "page_size": 1},
    )
    assert response.json()["data"]["total"] == 1
    assert response.json()["data"]["items"][0]["agent_code"] == "generate_insights"


def test_list_llm_call_logs_404_for_missing_run(client):
    # 项目契约：业务异常统一 HTTP 200 + 非零 code（见 app/core/exceptions.py）；
    # 不存在的 Run 由 get_run 抛 BusinessException(code=40400)，全库沿用该约定。
    response = client.get("/api/geo-monitoring/runs/999999/llm-call-logs")
    assert response.status_code == 200
    assert response.json()["code"] == 40400
