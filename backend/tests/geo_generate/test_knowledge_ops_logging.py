"""品牌知识 / 向量化 / KB 客户端中文运维日志表征测试。"""

from __future__ import annotations

import logging
from unittest.mock import Mock

import httpx

from app.geo_generate.services.knowledge import execute_ai_summary
from app.geo_generate.services.knowledge_base import HttpKnowledgeBaseClient
from app.geo_generate.services.vectorize import execute_material_vectorize
from tests.geo_generate.test_ai_summary_api import _ai_md, ready_material  # noqa: F401
from tests.geo_generate.test_knowledge_base_client import (
    API_KEY,
    BASE_URL,
    TENANT_ID,
    _sample_doc,
)
from tests.geo_generate.test_vectorize import _FailIngestClient, _ready_material


def test_execute_ai_summary_logs_milestones(db, ready_material, caplog):
    from unittest.mock import AsyncMock

    from app.geo_generate.services.async_boundary import run_async_from_sync

    llm = AsyncMock()
    llm.generate_text.return_value = _ai_md()

    async def _factory(context):
        return llm

    with caplog.at_level(logging.INFO):
        task = run_async_from_sync(
            lambda: execute_ai_summary(
                db,
                project_id=ready_material.project_id,
                material_ids=[ready_material.id],
                llm_factory=_factory,
            )
        )

    assert task.status == "success"
    joined = "\n".join(r.message for r in caplog.records)
    assert "[品牌知识] 开始执行 AI归纳" in joined
    assert "[品牌知识] 认领成功" in joined
    assert "[品牌知识] 终态 succeeded" in joined or "[品牌知识] 终态 success" in joined


def test_http_kb_ingest_logs_chinese_success(caplog):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path.endswith("/raw-data/upload"):
            return httpx.Response(
                200,
                json={"code": 0, "message": "ok", "data": {"id": "uuid-log-1"}},
            )
        if request.method == "POST" and "/slice" in request.url.path:
            return httpx.Response(200, json={"code": 0, "message": "ok", "data": {}})
        raise AssertionError(f"unexpected {request.method} {request.url}")

    client = HttpKnowledgeBaseClient(
        base_url=BASE_URL,
        tenant_id=TENANT_ID,
        api_key=API_KEY,
        timeout_seconds=5.0,
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    with caplog.at_level(logging.INFO):
        client.ingest(_sample_doc())

    assert any("[知识库客户端] 上传成功" in r.message for r in caplog.records)


def test_material_vectorize_failure_logs_chinese_warning(db, caplog):
    material = _ready_material(db, vector_raw_id="old-raw-log")
    client = _FailIngestClient()

    with caplog.at_level(logging.WARNING):
        task = execute_material_vectorize(
            db,
            project_id=material.project_id,
            material_id=material.id,
            kb_client=client,
        )

    assert task.status == "failed"
    joined = "\n".join(r.message for r in caplog.records)
    assert "[向量化]" in joined
    assert "终态 failed" in joined or "失败" in joined
    assert "exc_type=" in joined or "KnowledgeBaseError" in joined
