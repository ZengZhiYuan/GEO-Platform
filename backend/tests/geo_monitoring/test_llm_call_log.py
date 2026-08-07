"""geo_llm_call_log 模型与查询 API 测试。"""

from __future__ import annotations

from app.geo_monitoring.services.analysis import LLMCallLog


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
