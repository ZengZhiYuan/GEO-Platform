"""Task P2-3 / O6：高频评价标签聚类接口测试。"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
import pytest
from openai import APITimeoutError

from app.geo_monitoring.agents.llm import AgentLLMConfig, create_agent_llm_client
from app.geo_monitoring.models import (
    AIPlatform,
    MonitorProject,
    MonitorRun,
    Prompt,
    PromptSet,
)
from app.geo_monitoring.schemas import EvaluationTagsOut
from app.geo_monitoring.services import evaluation_tags as evaluation_tags_service
from tests.geo_monitoring.agents.test_llm import FakeTransport, _completion
from tests.test_config import make_settings

_LLM_API_KEY = "sk-agent-test-secret"
_LLM_BASE_URL = "https://agent-llm.test/v1"
_LLM_MODEL = "agent-model"


def _llm_settings(**overrides: Any):
    return make_settings(
        AGENT_LLM_BASE_URL=_LLM_BASE_URL,
        AGENT_LLM_API_KEY=_LLM_API_KEY,
        AGENT_LLM_MODEL=_LLM_MODEL,
        EVALUATION_TAGS_LLM_ENABLED=True,
        EVALUATION_TAGS_LLM_MIN_ANSWERS=3,
        EVALUATION_TAGS_LLM_TIMEOUT_SECONDS=5,
        **overrides,
    )


def _llm_client(responses: list[Any]):
    config = AgentLLMConfig(
        base_url=_LLM_BASE_URL,
        api_key=_LLM_API_KEY,
        model=_LLM_MODEL,
        timeout_seconds=5.0,
        max_attempts=1,
        max_input_chars=8000,
    )
    return create_agent_llm_client(config, transport=FakeTransport(responses))


def _seed_prompt_with_tagged_answers(db) -> dict[str, Any]:
    """Task 5：事实 schema Run + 每平台 1 条 all_valid Observation。"""
    from app.core.id_generator_runtime import next_segment_ids
    from app.geo_monitoring.observation_models import (
        CURRENT_FACT_SCHEMA_VERSION,
        CURRENT_METRIC_VERSION,
        CURRENT_NORMALIZATION_VERSION,
        Observation,
    )

    project = MonitorProject(
        project_name="评价标签测试",
        industry="文旅演艺",
        status="active",
    )
    db.add(project)
    db.flush()

    prompt_set = PromptSet(
        project_id=project.id,
        set_name="标签集",
        version_no="v1",
        status="active",
    )
    db.add(prompt_set)
    db.flush()

    prompt = Prompt(
        prompt_set_id=prompt_set.id,
        prompt_code="q1",
        prompt_text="宋城演艺怎么样？",
        prompt_type="brand_sentiment",
    )
    db.add(prompt)
    db.flush()

    for code in ("qwen", "deepseek"):
        db.add(
            AIPlatform(
                platform_code=code,
                platform_name=code,
                model_name=f"{code}-model",
                enabled=True,
            )
        )

    now = datetime.now(timezone.utc)
    run = MonitorRun(
        run_no="RUN-TAGS",
        project_id=project.id,
        prompt_set_id=prompt_set.id,
        prompt_set_version="v1",
        platform_codes=["qwen", "deepseek"],
        status="completed",
        collection_status="completed",
        analysis_status="completed",
        total_tasks=2,
        expected_query_count=2,
        succeeded_tasks=2,
        valid_answer_count=2,
        completed_at=now,
        finished_at=now,
        collection_source="official",
        fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
        normalization_version=CURRENT_NORMALIZATION_VERSION,
        metric_version=CURRENT_METRIC_VERSION,
        fact_integrity_status="passed",
    )
    db.add(run)
    db.flush()

    answer_texts = (
        "宋城演艺演出非常精彩，舞台视觉效果震撼，票价性价比也不错。",
        "交通很方便，演出质量高，适合全家一起观看，沉浸体验很好。",
    )
    for platform_code, text in zip(("qwen", "deepseek"), answer_texts, strict=True):
        db.add(
            Observation(
                id=next_segment_ids(1)[0],
                project_id=project.id,
                run_id=run.id,
                prompt_id=prompt.id,
                platform_code=platform_code,
                status="success",
                is_valid=True,
                contains_brand=True,
                raw_text=text,
                normalized_text=text,
                model_name=f"{platform_code}-model",
                normalization_version=CURRENT_NORMALIZATION_VERSION,
                collected_at=now,
            )
        )
    db.commit()
    return {"project_id": project.id, "prompt_id": prompt.id, "run_id": run.id}


def _seed_prompt_with_neutral_answers(db, *, answer_count: int = 3) -> dict[str, Any]:
    """Task 5：事实 schema Run + 每平台 1 条 all_valid Observation。"""
    from app.core.id_generator_runtime import next_segment_ids
    from app.geo_monitoring.observation_models import (
        CURRENT_FACT_SCHEMA_VERSION,
        CURRENT_METRIC_VERSION,
        CURRENT_NORMALIZATION_VERSION,
        Observation,
    )

    project = MonitorProject(
        project_name="评价标签 LLM 测试",
        industry="文旅演艺",
        status="active",
    )
    db.add(project)
    db.flush()

    prompt_set = PromptSet(
        project_id=project.id,
        set_name="标签集",
        version_no="v1",
        status="active",
    )
    db.add(prompt_set)
    db.flush()

    prompt = Prompt(
        prompt_set_id=prompt_set.id,
        prompt_code="q-neutral",
        prompt_text="某品牌整体评价如何？",
        prompt_type="brand_sentiment",
    )
    db.add(prompt)
    db.flush()

    platform_codes = ("qwen", "deepseek", "kimi")[:answer_count]
    for code in platform_codes:
        db.add(
            AIPlatform(
                platform_code=code,
                platform_name=code,
                model_name=f"{code}-model",
                enabled=True,
            )
        )

    now = datetime.now(timezone.utc)
    run = MonitorRun(
        run_no="RUN-TAGS-NEUTRAL",
        project_id=project.id,
        prompt_set_id=prompt_set.id,
        prompt_set_version="v1",
        platform_codes=list(platform_codes),
        status="completed",
        collection_status="completed",
        analysis_status="completed",
        total_tasks=answer_count,
        expected_query_count=answer_count,
        succeeded_tasks=answer_count,
        valid_answer_count=answer_count,
        completed_at=now,
        finished_at=now,
        collection_source="official",
        fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
        normalization_version=CURRENT_NORMALIZATION_VERSION,
        metric_version=CURRENT_METRIC_VERSION,
        fact_integrity_status="passed",
    )
    db.add(run)
    db.flush()

    for index in range(answer_count):
        platform_code = platform_codes[index]
        db.add(
            Observation(
                id=next_segment_ids(1)[0],
                project_id=project.id,
                run_id=run.id,
                prompt_id=prompt.id,
                platform_code=platform_code,
                status="success",
                is_valid=True,
                contains_brand=True,
                raw_text=f"这是第 {index + 1} 条普通用户反馈，没有预置关键词。",
                normalized_text=f"这是第 {index + 1} 条普通用户反馈，没有预置关键词。",
                model_name=f"{platform_code}-model",
                normalization_version=CURRENT_NORMALIZATION_VERSION,
                collected_at=now,
            )
        )
    db.commit()
    return {"project_id": project.id, "prompt_id": prompt.id, "run_id": run.id}


def test_evaluation_tags_clusters_rule_based_tags(client, session_factory):
    seeded = _seed_prompt_with_tagged_answers(session_factory())
    response = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/"
        f"conversation-questions/{seeded['prompt_id']}/evaluation-tags",
    )
    payload = response.json()
    assert payload["code"] == 0, payload
    data = payload["data"]
    assert data["run_id"] == seeded["run_id"]
    assert data["prompt_id"] == seeded["prompt_id"]
    assert data["cluster_method"] == "rule"
    assert data["answer_count"] == 2
    tags = {item["tag"]: item for item in data["items"]}
    assert "演出质量" in tags
    assert "性价比" in tags
    assert "交通便利" in tags
    assert tags["演出质量"]["count"] >= 2
    assert tags["演出质量"]["share_rate"] is not None


def test_evaluation_tags_respects_limit(client, session_factory):
    seeded = _seed_prompt_with_tagged_answers(session_factory())
    payload = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/"
        f"conversation-questions/{seeded['prompt_id']}/evaluation-tags",
        params={"limit": 2},
    ).json()
    assert payload["code"] == 0, payload
    assert len(payload["data"]["items"]) <= 2


def test_evaluation_tags_unknown_prompt_returns_404(client, session_factory):
    seeded = _seed_prompt_with_tagged_answers(session_factory())
    payload = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/"
        "conversation-questions/999999/evaluation-tags",
    ).json()
    assert payload["code"] == 40400


def test_evaluation_tags_platform_codes_filter(client, session_factory):
    seeded = _seed_prompt_with_tagged_answers(session_factory())
    payload = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/"
        f"conversation-questions/{seeded['prompt_id']}/evaluation-tags",
        params={"platform_codes": ["qwen"]},
    ).json()
    assert payload["code"] == 0, payload
    data = payload["data"]
    assert data["answer_count"] == 1
    tags = {item["tag"] for item in data["items"]}
    assert "演出质量" in tags
    assert "性价比" in tags
    assert "交通便利" not in tags
    EvaluationTagsOut.model_validate(data)


def test_evaluation_tags_run_id_filter(client, session_factory):
    with session_factory() as db:
        from app.core.id_generator_runtime import next_segment_ids
        from app.geo_monitoring.observation_models import (
            CURRENT_FACT_SCHEMA_VERSION,
            CURRENT_METRIC_VERSION,
            CURRENT_NORMALIZATION_VERSION,
            Observation,
        )

        seeded = _seed_prompt_with_tagged_answers(db)
        older_run = db.get(MonitorRun, seeded["run_id"])
        older_run.status = "completed"
        older_run.analysis_status = "completed"
        older_run.completed_at = datetime(2026, 1, 1, tzinfo=timezone.utc)

        now = datetime(2026, 6, 1, tzinfo=timezone.utc)
        newer_run = MonitorRun(
            run_no="RUN-TAGS-NEW",
            project_id=seeded["project_id"],
            prompt_set_id=older_run.prompt_set_id,
            prompt_set_version="v1",
            platform_codes=["qwen"],
            status="completed",
            collection_status="completed",
            analysis_status="completed",
            total_tasks=1,
            expected_query_count=1,
            succeeded_tasks=1,
            valid_answer_count=1,
            completed_at=now,
            finished_at=now,
            collection_source="official",
            fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
            normalization_version=CURRENT_NORMALIZATION_VERSION,
            metric_version=CURRENT_METRIC_VERSION,
            fact_integrity_status="passed",
        )
        db.add(newer_run)
        db.flush()
        db.add(
            Observation(
                id=next_segment_ids(1)[0],
                project_id=seeded["project_id"],
                run_id=newer_run.id,
                prompt_id=seeded["prompt_id"],
                platform_code="qwen",
                status="success",
                is_valid=True,
                contains_brand=True,
                raw_text="交通便利，停车方便。",
                normalized_text="交通便利，停车方便。",
                model_name="qwen-model",
                normalization_version=CURRENT_NORMALIZATION_VERSION,
                collected_at=now,
            )
        )
        db.commit()
        newer_run_id = newer_run.id

    payload = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/"
        f"conversation-questions/{seeded['prompt_id']}/evaluation-tags",
        params={"run_id": newer_run_id},
    ).json()
    assert payload["code"] == 0, payload
    data = payload["data"]
    assert data["run_id"] == newer_run_id
    assert data["answer_count"] == 1
    assert {item["tag"] for item in data["items"]} == {"交通便利"}


def test_evaluation_tags_run_id_belongs_to_other_project(client, session_factory):
    with session_factory() as db:
        seeded = _seed_prompt_with_tagged_answers(db)
        other_project = MonitorProject(
            project_name="其他项目",
            status="active",
        )
        db.add(other_project)
        db.commit()

    payload = client.get(
        f"/api/geo-monitoring/projects/{other_project.id}/"
        f"conversation-questions/{seeded['prompt_id']}/evaluation-tags",
        params={"run_id": seeded["run_id"]},
    ).json()
    assert payload["code"] == 40400


def test_evaluation_tags_time_range_filter(client, session_factory):
    with session_factory() as db:
        from app.geo_monitoring.observation_models import Observation

        seeded = _seed_prompt_with_tagged_answers(db)
        observations = (
            db.query(Observation)
            .filter(Observation.prompt_id == seeded["prompt_id"])
            .all()
        )
        by_platform = {obs.platform_code: obs for obs in observations}
        early_time = datetime(2026, 1, 1, 10, 0, tzinfo=timezone.utc)
        late_time = datetime(2026, 1, 2, 10, 0, tzinfo=timezone.utc)
        by_platform["qwen"].collected_at = early_time
        by_platform["deepseek"].collected_at = late_time
        db.commit()

    payload = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/"
        f"conversation-questions/{seeded['prompt_id']}/evaluation-tags",
        params={
            "run_id": seeded["run_id"],
            "start_at": early_time.isoformat(),
            "end_at": (early_time + timedelta(hours=1)).isoformat(),
        },
    ).json()
    assert payload["code"] == 0, payload
    data = payload["data"]
    assert data["answer_count"] == 1
    assert "交通便利" not in {item["tag"] for item in data["items"]}


def test_evaluation_tags_no_matching_tags_returns_empty_items(client, session_factory):
    with session_factory() as db:
        from app.geo_monitoring.observation_models import Observation

        seeded = _seed_prompt_with_tagged_answers(db)
        for obs in db.query(Observation).filter(
            Observation.prompt_id == seeded["prompt_id"]
        ):
            obs.raw_text = "没有任何评价关键词的普通回复。"
            obs.normalized_text = obs.raw_text
        db.commit()

    payload = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/"
        f"conversation-questions/{seeded['prompt_id']}/evaluation-tags",
    ).json()
    assert payload["code"] == 0, payload
    data = payload["data"]
    assert data["answer_count"] == 2
    assert data["items"] == []
    assert data["total"] == 0


def test_evaluation_tags_cluster_method_rule_explicit(client, session_factory):
    seeded = _seed_prompt_with_tagged_answers(session_factory())
    payload = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/"
        f"conversation-questions/{seeded['prompt_id']}/evaluation-tags",
        params={"cluster_method": "rule"},
    ).json()
    assert payload["code"] == 0, payload
    assert payload["data"]["cluster_method"] == "rule"


def test_evaluation_tags_rejects_invalid_cluster_method(client, session_factory):
    seeded = _seed_prompt_with_tagged_answers(session_factory())
    payload = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/"
        f"conversation-questions/{seeded['prompt_id']}/evaluation-tags",
        params={"cluster_method": "semantic"},
    ).json()
    assert payload["code"] == 42200


def test_evaluation_tags_llm_success(client, session_factory, monkeypatch):
    seeded = _seed_prompt_with_neutral_answers(session_factory(), answer_count=3)
    llm_payload = {
        "items": [
            {"tag": "整体满意度", "answer_indexes": [0, 1, 2]},
            {"tag": "服务态度", "answer_indexes": [1]},
        ]
    }
    transport = FakeTransport(
        [_completion(json.dumps(llm_payload, ensure_ascii=False))]
    )
    monkeypatch.setattr(
        evaluation_tags_service,
        "_build_evaluation_tags_llm_client",
        lambda *args, **kwargs: create_agent_llm_client(
            AgentLLMConfig(
                base_url=_LLM_BASE_URL,
                api_key=_LLM_API_KEY,
                model=_LLM_MODEL,
                timeout_seconds=5.0,
                max_attempts=1,
                max_input_chars=8000,
            ),
            transport=transport,
        ),
    )
    monkeypatch.setattr(
        evaluation_tags_service,
        "_get_evaluation_tags_settings",
        lambda settings=None: _llm_settings(),
    )

    payload = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/"
        f"conversation-questions/{seeded['prompt_id']}/evaluation-tags",
        params={"cluster_method": "llm"},
    ).json()
    assert payload["code"] == 0, payload
    data = payload["data"]
    assert data["cluster_method"] == "llm"
    tags = {item["tag"]: item for item in data["items"]}
    assert tags["整体满意度"]["count"] == 3
    assert tags["服务态度"]["count"] == 1


def test_evaluation_tags_llm_client_preserves_agent_llm_retry_policy(monkeypatch):
    captured: dict[str, AgentLLMConfig] = {}
    sentinel = object()

    def fake_create_agent_llm_client(config: AgentLLMConfig, **kwargs):
        captured["config"] = config
        return sentinel

    monkeypatch.setattr(
        evaluation_tags_service,
        "create_agent_llm_client",
        fake_create_agent_llm_client,
    )

    client = evaluation_tags_service._build_evaluation_tags_llm_client(
        _llm_settings(
            AGENT_LLM_MAX_ATTEMPTS=4,
            AGENT_LLM_RETRY_BASE_SECONDS=0.1,
            AGENT_LLM_RETRY_MAX_DELAY_SECONDS=0.2,
            AGENT_LLM_RETRY_JITTER_SECONDS=0.03,
        )
    )

    assert client is sentinel
    config = captured["config"]
    assert config.max_attempts == 4
    assert config.retry_base_seconds == pytest.approx(0.1)
    assert config.retry_max_delay_seconds == pytest.approx(0.2)
    assert config.retry_jitter_seconds == pytest.approx(0.03)


def test_evaluation_tags_llm_failure_falls_back_to_rule(client, session_factory, monkeypatch):
    seeded = _seed_prompt_with_tagged_answers(session_factory())
    request = httpx.Request("POST", f"{_LLM_BASE_URL}/chat/completions")
    monkeypatch.setattr(
        evaluation_tags_service,
        "_build_evaluation_tags_llm_client",
        lambda *args, **kwargs: _llm_client([APITimeoutError(request)]),
    )
    monkeypatch.setattr(
        evaluation_tags_service,
        "_get_evaluation_tags_settings",
        lambda settings=None: _llm_settings(),
    )

    payload = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/"
        f"conversation-questions/{seeded['prompt_id']}/evaluation-tags",
        params={"cluster_method": "llm"},
    ).json()
    assert payload["code"] == 0, payload
    data = payload["data"]
    assert data["cluster_method"] == "rule"
    assert "演出质量" in {item["tag"] for item in data["items"]}


def test_evaluation_tags_auto_prefers_rule_when_rules_match(client, session_factory):
    seeded = _seed_prompt_with_tagged_answers(session_factory())
    payload = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/"
        f"conversation-questions/{seeded['prompt_id']}/evaluation-tags",
        params={"cluster_method": "auto"},
    ).json()
    assert payload["code"] == 0, payload
    assert payload["data"]["cluster_method"] == "rule"
    assert payload["data"]["items"]


def test_evaluation_tags_auto_uses_llm_when_rules_miss_and_sample_enough(
    client, session_factory, monkeypatch
):
    seeded = _seed_prompt_with_neutral_answers(session_factory(), answer_count=3)
    llm_payload = {
        "items": [{"tag": "用户反馈", "answer_indexes": [0, 1, 2]}]
    }
    transport = FakeTransport(
        [_completion(json.dumps(llm_payload, ensure_ascii=False))]
    )
    monkeypatch.setattr(
        evaluation_tags_service,
        "_build_evaluation_tags_llm_client",
        lambda *args, **kwargs: create_agent_llm_client(
            AgentLLMConfig(
                base_url=_LLM_BASE_URL,
                api_key=_LLM_API_KEY,
                model=_LLM_MODEL,
                timeout_seconds=5.0,
                max_attempts=1,
                max_input_chars=8000,
            ),
            transport=transport,
        ),
    )
    monkeypatch.setattr(
        evaluation_tags_service,
        "_get_evaluation_tags_settings",
        lambda settings=None: _llm_settings(),
    )

    payload = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/"
        f"conversation-questions/{seeded['prompt_id']}/evaluation-tags",
        params={"cluster_method": "auto"},
    ).json()
    assert payload["code"] == 0, payload
    data = payload["data"]
    assert data["cluster_method"] == "llm"
    assert data["items"][0]["tag"] == "用户反馈"


def test_evaluation_tags_llm_cache_avoids_repeat_requests(
    client, session_factory, monkeypatch
):
    seeded = _seed_prompt_with_neutral_answers(session_factory(), answer_count=3)
    llm_payload = {
        "items": [{"tag": "缓存标签", "answer_indexes": [0, 1, 2]}]
    }
    transport = FakeTransport(
        [_completion(json.dumps(llm_payload, ensure_ascii=False))]
    )
    monkeypatch.setattr(
        evaluation_tags_service,
        "_build_evaluation_tags_llm_client",
        lambda *args, **kwargs: create_agent_llm_client(
            AgentLLMConfig(
                base_url=_LLM_BASE_URL,
                api_key=_LLM_API_KEY,
                model=_LLM_MODEL,
                timeout_seconds=5.0,
                max_attempts=1,
                max_input_chars=8000,
            ),
            transport=transport,
        ),
    )
    monkeypatch.setattr(
        evaluation_tags_service,
        "_get_evaluation_tags_settings",
        lambda settings=None: _llm_settings(),
    )

    path = (
        f"/api/geo-monitoring/projects/{seeded['project_id']}/"
        f"conversation-questions/{seeded['prompt_id']}/evaluation-tags"
    )
    first = client.get(path, params={"cluster_method": "llm"}).json()
    second = client.get(path, params={"cluster_method": "llm"}).json()

    assert first["code"] == 0, first
    assert second["code"] == 0, second
    assert first["data"]["cluster_method"] == "llm"
    assert second["data"]["items"] == first["data"]["items"]
    assert len(transport.calls) == 1


def test_evaluation_tags_llm_error_does_not_leak_api_key(
    client, session_factory, monkeypatch, caplog
):
    seeded = _seed_prompt_with_neutral_answers(session_factory(), answer_count=3)
    request = httpx.Request("POST", f"{_LLM_BASE_URL}/chat/completions")
    monkeypatch.setattr(
        evaluation_tags_service,
        "_build_evaluation_tags_llm_client",
        lambda *args, **kwargs: _llm_client([APITimeoutError(request)]),
    )
    monkeypatch.setattr(
        evaluation_tags_service,
        "_get_evaluation_tags_settings",
        lambda settings=None: _llm_settings(),
    )

    with caplog.at_level("WARNING"):
        payload = client.get(
            f"/api/geo-monitoring/projects/{seeded['project_id']}/"
            f"conversation-questions/{seeded['prompt_id']}/evaluation-tags",
            params={"cluster_method": "llm"},
        ).json()

    assert payload["code"] == 0, payload
    joined = " ".join(record.message for record in caplog.records)
    assert _LLM_API_KEY not in joined


# ---------------------------------------------------------------------------
# Task 5: selection_fingerprint 缓存隔离 + LLM 输入截断
# ---------------------------------------------------------------------------


def _seed_five_run_neutral_answers(db) -> dict[str, Any]:
    """五日各 1 条回答（Observation 事实），供构造相同 min/max ID、不同中间集合的 scope。"""
    from app.core.id_generator_runtime import next_segment_ids
    from app.geo_monitoring.observation_models import (
        CURRENT_FACT_SCHEMA_VERSION,
        CURRENT_METRIC_VERSION,
        CURRENT_NORMALIZATION_VERSION,
        Observation,
    )

    project = MonitorProject(
        project_name="评价标签期间缓存",
        industry="文旅演艺",
        status="active",
        timezone="Asia/Shanghai",
    )
    db.add(project)
    db.flush()

    prompt_set = PromptSet(
        project_id=project.id,
        set_name="标签期间集",
        version_no="v1",
        status="active",
    )
    db.add(prompt_set)
    db.flush()

    prompt = Prompt(
        prompt_set_id=prompt_set.id,
        prompt_code="q-period-tags",
        prompt_text="某品牌整体评价如何？",
        prompt_type="brand_sentiment",
    )
    db.add(prompt)
    db.flush()

    db.add(
        AIPlatform(
            platform_code="qwen",
            platform_name="qwen",
            model_name="qwen-model",
            enabled=True,
        )
    )

    run_ids: list[int] = []
    observation_ids: list[int] = []
    for day in range(1, 6):
        completed_at = datetime(2026, 7, day, 12, 0, 0)
        run = MonitorRun(
            run_no=f"RUN-TAGS-PERIOD-{day}",
            project_id=project.id,
            prompt_set_id=prompt_set.id,
            prompt_set_version="v1",
            platform_codes=["qwen"],
            status="completed",
            collection_status="completed",
            analysis_status="completed",
            total_tasks=1,
            expected_query_count=1,
            succeeded_tasks=1,
            valid_answer_count=1,
            completed_at=completed_at,
            finished_at=completed_at,
            collection_source="official",
            fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
            normalization_version=CURRENT_NORMALIZATION_VERSION,
            metric_version=CURRENT_METRIC_VERSION,
            fact_integrity_status="passed",
        )
        db.add(run)
        db.flush()
        run_ids.append(run.id)
        observation = Observation(
            id=next_segment_ids(1)[0],
            project_id=project.id,
            run_id=run.id,
            prompt_id=prompt.id,
            platform_code="qwen",
            status="success",
            is_valid=True,
            contains_brand=True,
            raw_text=f"第 {day} 天普通反馈，无预置关键词。",
            normalized_text=f"第 {day} 天普通反馈，无预置关键词。",
            model_name="qwen-model",
            normalization_version=CURRENT_NORMALIZATION_VERSION,
            collected_at=completed_at,
        )
        db.add(observation)
        db.flush()
        observation_ids.append(observation.id)

    db.commit()
    return {
        "project_id": project.id,
        "prompt_id": prompt.id,
        "run_ids": run_ids,
        "observation_ids": observation_ids,
        "anchor_run_id": run_ids[-1],
    }


def test_evaluation_tags_llm_cache_misses_for_scopes_with_same_answer_id_bounds(
    session_factory, monkeypatch
):
    """相同 min/max Observation ID、不同中间集合的 scope 不得命中同一 LLM 缓存。"""
    from app.core.id_generator_runtime import shutdown_id_generator
    from tests.geo_monitoring.observation_factories import init_segment_ids

    init_segment_ids(session_factory)
    try:
        with session_factory() as db:
            seeded = _seed_five_run_neutral_answers(db)
            observation_ids = seeded["observation_ids"]
            run_ids = seeded["run_ids"]
    finally:
        shutdown_id_generator()

    # 集合 A: ids[0], ids[1], ids[4]；集合 B: ids[0], ids[3], ids[4]
    # 二者 len/min/max 相同，旧 fingerprint 会碰撞。
    set_a = (run_ids[0], run_ids[1], run_ids[4])
    set_b = (run_ids[0], run_ids[3], run_ids[4])
    assert {observation_ids[0], observation_ids[1], observation_ids[4]} != {
        observation_ids[0],
        observation_ids[3],
        observation_ids[4],
    }
    assert min(observation_ids[0], observation_ids[1], observation_ids[4]) == min(
        observation_ids[0], observation_ids[3], observation_ids[4]
    )
    assert max(observation_ids[0], observation_ids[1], observation_ids[4]) == max(
        observation_ids[0], observation_ids[3], observation_ids[4]
    )

    llm_payload = {"items": [{"tag": "缓存隔离标签", "answer_indexes": [0, 1, 2]}]}
    transport = FakeTransport(
        [
            _completion(json.dumps(llm_payload, ensure_ascii=False)),
            _completion(json.dumps(llm_payload, ensure_ascii=False)),
        ]
    )
    monkeypatch.setattr(
        evaluation_tags_service,
        "_build_evaluation_tags_llm_client",
        lambda *args, **kwargs: create_agent_llm_client(
            AgentLLMConfig(
                base_url=_LLM_BASE_URL,
                api_key=_LLM_API_KEY,
                model=_LLM_MODEL,
                timeout_seconds=5.0,
                max_attempts=1,
                max_input_chars=8000,
            ),
            transport=transport,
        ),
    )
    monkeypatch.setattr(
        evaluation_tags_service,
        "_get_evaluation_tags_settings",
        lambda settings=None: _llm_settings(),
    )

    with session_factory() as db:
        first = evaluation_tags_service.cluster_evaluation_tags(
            db,
            seeded["project_id"],
            seeded["prompt_id"],
            run_id=seeded["anchor_run_id"],
            run_ids=set_a,
            selection_fingerprint="scope-a-fingerprint",
            cluster_method="llm",
        )
        second = evaluation_tags_service.cluster_evaluation_tags(
            db,
            seeded["project_id"],
            seeded["prompt_id"],
            run_id=seeded["anchor_run_id"],
            run_ids=set_b,
            selection_fingerprint="scope-b-fingerprint",
            cluster_method="llm",
        )

    assert first["cluster_method"] == "llm"
    assert second["cluster_method"] == "llm"
    assert len(transport.calls) == 2


def test_evaluation_tags_llm_input_capped_by_max_answers(
    client, session_factory, monkeypatch
):
    with session_factory() as db:
        from app.geo_monitoring.observation_models import Observation

        seeded = _seed_prompt_with_neutral_answers(db, answer_count=3)
        observations = (
            db.query(Observation)
            .filter(Observation.prompt_id == seeded["prompt_id"])
            .order_by(Observation.id)
            .all()
        )
        base = datetime(2026, 7, 1, 12, 0, 0, tzinfo=timezone.utc)
        # 最旧 / 中间 / 最新：截断后应只保留最新 2 条（collected_at DESC, id DESC）
        observations[0].collected_at = base
        observations[1].collected_at = base + timedelta(hours=1)
        observations[2].collected_at = base + timedelta(hours=2)
        db.commit()
        newest_ids = {observations[2].id, observations[1].id}

    transport = FakeTransport(
        [
            _completion(
                json.dumps(
                    {"items": [{"tag": "截断标签", "answer_indexes": [0, 1]}]},
                    ensure_ascii=False,
                )
            )
        ]
    )
    monkeypatch.setattr(
        evaluation_tags_service,
        "_build_evaluation_tags_llm_client",
        lambda *args, **kwargs: create_agent_llm_client(
            AgentLLMConfig(
                base_url=_LLM_BASE_URL,
                api_key=_LLM_API_KEY,
                model=_LLM_MODEL,
                timeout_seconds=5.0,
                max_attempts=1,
                max_input_chars=8000,
            ),
            transport=transport,
        ),
    )
    monkeypatch.setattr(
        evaluation_tags_service,
        "_get_evaluation_tags_settings",
        lambda settings=None: _llm_settings(EVALUATION_TAGS_LLM_MAX_ANSWERS=2),
    )

    payload = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/"
        f"conversation-questions/{seeded['prompt_id']}/evaluation-tags",
        params={"run_id": seeded["run_id"], "cluster_method": "llm"},
    ).json()
    assert payload["code"] == 0, payload
    assert payload["data"]["cluster_method"] == "llm"
    assert payload["data"]["data_scope"]["mode"] == "single_run"
    assert len(transport.calls) == 1
    user_content = next(
        message["content"]
        for message in transport.calls[0]["messages"]
        if message["role"] == "user"
    )
    # snippets 按 collected_at DESC, id DESC 截断；最旧回答不得进入 LLM 输入
    assert "这是第 3 条普通用户反馈" in user_content
    assert "这是第 2 条普通用户反馈" in user_content
    assert "这是第 1 条普通用户反馈" not in user_content
    assert user_content.count("[0]") == 1
    assert user_content.count("[1]") == 1
    assert "[2]" not in user_content
    assert newest_ids  # newest two answers must be the ones truncated into LLM input


# ---------------------------------------------------------------------------
# Task 5（读取回退单一化）：evaluation-tags 数据源迁移到 Observation 事实
# ---------------------------------------------------------------------------


def _seed_evaluation_observation_run(db) -> dict[str, Any]:
    """纯 Observation 事实种子：2 个 Run × 各 1 条 qwen Observation（1 条命中规则标签）。

    geo_observation 有 (run_id, prompt_id, platform_code) 唯一约束，同一
    Run 下同平台只能有 1 条 Observation，故用 2 个 Run 表达 2 条回答。
    Task 6 后 legacy Answer / QueryTask 已删除，evaluation-tags 只可能走
    Observation 事实链（test_evaluation_tags_read_observations_not_answers）。
    """
    from app.core.id_generator_runtime import next_segment_ids
    from app.geo_monitoring.observation_models import (
        CURRENT_FACT_SCHEMA_VERSION,
        CURRENT_METRIC_VERSION,
        CURRENT_NORMALIZATION_VERSION,
        Observation,
    )

    project = MonitorProject(
        project_name="评价标签 Observation 测试",
        industry="文旅演艺",
        status="active",
    )
    db.add(project)
    db.flush()

    prompt_set = PromptSet(
        project_id=project.id,
        set_name="标签集",
        version_no="v1",
        status="active",
    )
    db.add(prompt_set)
    db.flush()

    prompt = Prompt(
        prompt_set_id=prompt_set.id,
        prompt_code="q1",
        prompt_text="宋城演艺怎么样？",
        prompt_type="brand_sentiment",
    )
    db.add(prompt)
    db.flush()

    db.add(
        AIPlatform(
            platform_code="qwen",
            platform_name="qwen",
            model_name="qwen-model",
            enabled=True,
        )
    )

    now = datetime.now(timezone.utc)
    run_ids: list[int] = []
    for day_offset, text in (
        (2, "交通便利，停车方便，地铁直达。"),
        (1, "没有任何评价关键词的普通回复。"),
    ):
        completed_at = now - timedelta(days=day_offset)
        run = MonitorRun(
            run_no=f"RUN-TAGS-OBS-{day_offset}",
            project_id=project.id,
            prompt_set_id=prompt_set.id,
            prompt_set_version="v1",
            platform_codes=["qwen"],
            status="completed",
            collection_status="completed",
            analysis_status="completed",
            total_tasks=1,
            expected_query_count=1,
            succeeded_tasks=1,
            valid_answer_count=1,
            completed_at=completed_at,
            finished_at=completed_at,
            collection_source="official",
            fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
            normalization_version=CURRENT_NORMALIZATION_VERSION,
            metric_version=CURRENT_METRIC_VERSION,
            fact_integrity_status="passed",
        )
        db.add(run)
        db.flush()
        run_ids.append(run.id)
        db.add(
            Observation(
                id=next_segment_ids(1)[0],
                project_id=project.id,
                run_id=run.id,
                prompt_id=prompt.id,
                platform_code="qwen",
                status="success",
                is_valid=True,
                contains_brand=True,
                raw_text=text,
                normalized_text=text,
                normalization_version=CURRENT_NORMALIZATION_VERSION,
                collected_at=completed_at,
            )
        )
    db.commit()
    return {
        "project_id": project.id,
        "prompt_id": prompt.id,
        "run_id": run_ids[-1],
        "obs_count": 2,
        "tagged_count": 1,
    }


def test_evaluation_tags_read_observations_not_answers(client, session_factory):
    """Task 5：evaluation-tags 数据源必须是 Observation 事实而非 legacy Answer。

    时间边界让 scope 收敛为两 Run 完整 cohort：无边界时 latest_snapshot 只取
    锚点 Run，2 条 qwen Observation（分属 2 Run，因 geo_observation 的
    (run_id, prompt_id, platform_code) 唯一约束）无法同时入窗。
    """
    with session_factory() as db:
        seeded = _seed_evaluation_observation_run(db)
        now = datetime.now(timezone.utc)
        start_at = (now - timedelta(days=3)).isoformat()
        end_at = now.isoformat()
    payload = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/"
        f"conversation-questions/{seeded['prompt_id']}/evaluation-tags",
        params={"platform_codes": "qwen", "start_at": start_at, "end_at": end_at},
    ).json()
    assert payload["code"] == 0, payload
    data = payload["data"]
    assert data["answer_count"] == seeded["obs_count"]
    assert sum(item["count"] for item in data["items"]) == seeded["tagged_count"]
    assert data["items"][0]["tag"] == "交通便利"


def _seed_legacy_only_project(db) -> dict[str, Any]:
    """仅含未回填旧 Run（fact_schema_version=None、无 Observation 事实）的项目。"""
    project = MonitorProject(
        project_name="评价标签 legacy 窗口",
        industry="文旅演艺",
        status="active",
    )
    db.add(project)
    db.flush()

    prompt_set = PromptSet(
        project_id=project.id,
        set_name="旧集",
        version_no="v1",
        status="active",
    )
    db.add(prompt_set)
    db.flush()

    prompt = Prompt(
        prompt_set_id=prompt_set.id,
        prompt_code="q1",
        prompt_text="宋城演艺怎么样？",
    )
    db.add(prompt)
    db.flush()

    db.add(
        AIPlatform(
            platform_code="qwen",
            platform_name="qwen",
            model_name="qwen-model",
            enabled=True,
        )
    )

    now = datetime.now(timezone.utc)
    run = MonitorRun(
        run_no="RUN-TAGS-LEGACY",
        project_id=project.id,
        prompt_set_id=prompt_set.id,
        prompt_set_version="v1",
        platform_codes=["qwen"],
        status="completed",
        collection_status="completed",
        analysis_status="completed",
        total_tasks=1,
        expected_query_count=1,
        succeeded_tasks=1,
        valid_answer_count=1,
        completed_at=now,
        finished_at=now,
    )
    db.add(run)
    db.flush()
    # Task 6：legacy QueryTask/Answer 已删除；unavailable 由「无 fact 版本且无
    # Observation 事实」表达，不再需要 legacy 行。
    db.commit()
    return {"project_id": project.id, "prompt_id": prompt.id, "run_id": run.id}


def test_legacy_only_window_returns_unavailable(client, session_factory):
    """Task 5：仅含 legacy（未回填）Run 的窗口不得静默回退旧表读取，返回 unavailable。"""
    with session_factory() as db:
        seeded = _seed_legacy_only_project(db)
    payload = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/dashboard/overview"
    ).json()
    assert payload["code"] == 0, payload
    assert payload["data"]["data_status"] == "unavailable"


def test_default_evaluation_tags_client_wires_failure_sink(monkeypatch):
    """默认评价标签客户端必须接共享失败 sink（Codex P0：此前直接 create，失败不落库）。"""
    captured: dict[str, Any] = {}
    monkeypatch.setattr(
        evaluation_tags_service,
        "create_agent_llm_client",
        lambda config, **kwargs: captured.update(kwargs) or object(),
    )
    client = evaluation_tags_service._build_evaluation_tags_llm_client(
        settings=_llm_settings()
    )
    assert client is not None
    assert captured["failure_sink"] is not None


def test_default_evaluation_tags_client_disables_sink_when_log_disabled(monkeypatch):
    captured: dict[str, Any] = {}
    monkeypatch.setattr(
        evaluation_tags_service,
        "create_agent_llm_client",
        lambda config, **kwargs: captured.update(kwargs) or object(),
    )
    evaluation_tags_service._build_evaluation_tags_llm_client(
        settings=_llm_settings(LLM_FAILURE_LOG_ENABLED=False)
    )
    assert captured["failure_sink"] is None

