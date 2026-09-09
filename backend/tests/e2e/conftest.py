"""E2E mock test fixtures."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx
import pytest
import respx
from sqlalchemy import select

from app.geo_monitoring.models import AIPlatform
from app.geo_monitoring.observation_models import (
    CURRENT_FACT_SCHEMA_VERSION,
    Observation,
)
from app.geo_monitoring.services import collection as collection_service
from app.geo_monitoring.services.platforms import DEFAULT_PLATFORMS
from tests.geo_monitoring.agents.test_graph import FakeLLMClient


MOCK_QWEN_BASE = "https://qwen-mock.e2e.test/compatible-mode/v1"
MOCK_QWEN_KEY = "sk-e2e-mock-qwen-key"


def seed_qwen_platform(session_factory) -> None:
    with session_factory() as db:
        existing = {
            row.platform_code
            for row in db.execute(select(AIPlatform.platform_code)).scalars().all()
        }
        for platform in DEFAULT_PLATFORMS:
            code = platform["platform_code"]
            if code in existing:
                continue
            db.add(
                AIPlatform(
                    **platform,
                    enabled=code == "qwen",
                )
            )
        for row in db.execute(select(AIPlatform)).scalars().all():
            row.enabled = row.platform_code == "qwen"
        db.commit()


def active_prompt_setup(client, project_id: int, prompt_count: int = 1) -> dict:
    """通过 monitor-setup 直接建立 active PromptSet（Prompt 写 API 已删除）。"""
    saved = client.put(
        f"/api/geo-monitoring/projects/{project_id}/monitor-setup",
        json={
            "brand": {"brand_name": "目标品牌", "brand_words": ["目标"]},
            "competitors": [],
            "ai_questions": [
                {
                    "prompt_code": f"schedule_prompt_{index + 1}",
                    "prompt_text": f"调度问题 {index + 1}",
                }
                for index in range(prompt_count)
            ],
            "selected_platform_codes": [],
        },
    ).json()
    assert saved["code"] == 0, saved
    active_id = saved["data"]["active_prompt_set_id"]
    listed = client.get(
        f"/api/geo-monitoring/prompt-sets/{active_id}/prompts",
        params={"page": 1, "page_size": 500},
    ).json()["data"]
    prompt_ids = [item["id"] for item in listed["items"]]
    prompt_set = dict(saved["data"])
    prompt_set["id"] = active_id
    return {"prompt_set": prompt_set, "prompt_ids": prompt_ids}


def configure_molizhishu_collection_runtime(session_factory, monkeypatch) -> None:
    monkeypatch.setenv("MOLIZHISHU_ENABLED", "true")
    monkeypatch.setenv("MOLIZHISHU_API_TOKEN", "test-molizhishu-token")
    from app.core.config import get_settings

    get_settings.cache_clear()
    runtime_settings = get_settings()
    collection_service.configure_runtime(
        collection_service.build_default_runtime(
            session_factory=session_factory,
            runtime_settings=runtime_settings,
        )
    )


def seed_molizhishu_platform(session_factory, *, platform_code: str = "molizhishu_doubao_web") -> None:
    with session_factory() as db:
        existing = set(db.execute(select(AIPlatform.platform_code)).scalars().all())
        for platform in DEFAULT_PLATFORMS:
            code = platform["platform_code"]
            if code in existing:
                continue
            db.add(AIPlatform(**platform, enabled=False))
        for row in db.execute(select(AIPlatform)).scalars().all():
            row.enabled = row.platform_code == platform_code
        db.commit()


def configure_mock_collection_runtime(session_factory, monkeypatch) -> None:
    monkeypatch.setenv("QWEN_ENABLED", "true")
    monkeypatch.setenv("QWEN_MODEL", "qwen-max")
    monkeypatch.setenv("QWEN_API_KEYS", MOCK_QWEN_KEY)
    monkeypatch.setenv("QWEN_BASE_URL", MOCK_QWEN_BASE)
    from app.core.config import get_settings

    get_settings.cache_clear()
    runtime_settings = get_settings()
    collection_service.configure_runtime(
        collection_service.build_default_runtime(
            session_factory=session_factory,
            runtime_settings=runtime_settings,
        )
    )


def register_qwen_success_route(
    *,
    answer_text: str = "推荐目标品牌，官网 https://example.com/docs",
) -> respx.MockRouter:
    payload = {
        "id": "qwen-e2e",
        "model": "qwen-max",
        "choices": [{"message": {"content": answer_text}}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 8, "total_tokens": 18},
    }
    return respx.post(f"{MOCK_QWEN_BASE}/chat/completions").mock(
        return_value=httpx.Response(200, json=payload)
    )


async def drain_run_collection(session_factory, run_id: int) -> None:
    with session_factory() as db:
        observation_ids = list(
            db.execute(
                select(Observation.id).where(Observation.run_id == run_id)
            )
            .scalars()
            .all()
        )
    for observation_id in observation_ids:
        await collection_service.execute_observation(
            observation_id,
            fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
        )


def drain_run_collection_sync(session_factory, run_id: int) -> None:
    asyncio.run(drain_run_collection(session_factory, run_id))


@pytest.fixture
def e2e_project(client, session_factory, monkeypatch):
    configure_mock_collection_runtime(session_factory, monkeypatch)
    seed_qwen_platform(session_factory)

    from app.geo_monitoring.models import MonitorProject

    with session_factory() as db:
        project = MonitorProject(
            project_name="E2E 监测项目",
            status="active",
            official_domain="example.com",
        )
        db.add(project)
        db.commit()
        project_id = project.id

    client.post(
        f"/api/geo-monitoring/projects/{project_id}/brands",
        json={"brand_name": "目标品牌", "brand_type": "target"},
    )
    client.post(
        f"/api/geo-monitoring/projects/{project_id}/brands",
        json={"brand_name": "竞品B", "brand_type": "competitor"},
    )
    prompts = active_prompt_setup(client, project_id, prompt_count=2)
    return {"project_id": project_id, **prompts}


@pytest.fixture
def fake_llm(monkeypatch):
    from tests.geo_monitoring.analysis_support import patch_fake_llm_for_analyze

    return patch_fake_llm_for_analyze(monkeypatch)


class RecordingOSS:
    """记录上传/确认调用的伪 OSS 客户端（E2E 不连真实 OSS）。"""

    def __init__(self) -> None:
        self.uploaded: dict[str, bytes] = {}
        self.confirms: list[tuple[str, str]] = []

    def upload(self, *, file_name, content, content_type):
        self.uploaded[file_name] = content
        return f"OSS-E2E-{len(self.uploaded)}"

    def confirm(self, *, biz_id, oss_id):
        self.confirms.append((biz_id, oss_id))


@pytest.fixture
def fake_oss():
    """注入伪 OSS 客户端，供 E2E 报告 Actor 走 OSS-only 管线。"""
    from app.geo_monitoring.reports import oss_client

    instance = RecordingOSS()
    oss_client.configure_oss_client_factory(lambda: instance)
    try:
        yield instance
    finally:
        oss_client.reset_oss_client_factory()
