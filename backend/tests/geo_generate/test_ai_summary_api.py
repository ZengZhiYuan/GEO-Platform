"""AI 归纳同步执行 API：认领、LLM、全量覆盖写版本与任务终态。"""

from __future__ import annotations

from datetime import timedelta
import pytest
from sqlalchemy import func, select

from app.core.timezone import now_store
from app.geo_generate.knowledge_template import KNOWLEDGE_TEMPLATE
from app.geo_generate.models import BrandKbItem, BrandKbRevision, BrandKbTask, BrandMaterial
from app.geo_generate.services.knowledge_md import render_knowledge_markdown
from app.geo_generate.services.llm import GenerateLlmError
from app.geo_generate.services.task_inputs import material_input_hash


_AI_CONTENT_BY_KEY = {
    "brand.perspective": "AI 品牌视角",
    "brand.sales": "AI 销售视角",
    "brand.reviews": "AI 好评素材",
    "brand.official_materials": "AI 官方宣传物料",
    "brand.redlines": "AI 红线事件",
}


def _ai_md(*, clear_keys: set[str] | None = None) -> str:
    content = dict(_AI_CONTENT_BY_KEY)
    for key in clear_keys or ():
        content[key] = ""
    return render_knowledge_markdown(KNOWLEDGE_TEMPLATE, content)


@pytest.fixture
def ready_material(db, target_brand):
    row = BrandMaterial(
        project_id=target_brand.project_id,
        brand_id=target_brand.id,
        name="ai-material.txt",
        material_type="txt",
        file_size_bytes=20,
        oss_id="OSS-AI-SUM",
        status="ready",
        content_hash="a" * 64,
        parsed_content="素材全文：宋城演艺与主题公园。",
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def _ai_url(project_id: int) -> str:
    return f"/api/geo-generate/projects/{project_id}/brand-kb/ai-summaries"


@pytest.fixture
def ai_summary_llm(fake_llm):
    """本文件专用：覆盖默认 Fake 输出为固定 AI 内容字典。"""
    fake_llm.generate_text.return_value = _ai_md()
    return fake_llm


def test_ai_summary_success_writes_ai_revisions_and_success_task(
    client, db, ready_material, ai_summary_llm
):
    body = client.post(
        _ai_url(ready_material.project_id),
        json={"material_ids": [ready_material.id]},
    ).json()

    assert body["code"] == 0
    data = body["data"]
    assert data["accepted"] is True
    assert data["status"] == "success"
    assert data["source_material_ids"] == [ready_material.id]

    task = db.get(BrandKbTask, data["task_id"])
    assert task is not None
    assert task.status == "success"
    assert task.task_type == "kb_rebuild"
    assert task.trigger_type == "ai_summarize"
    assert task.retry_count == 0
    assert task.completed_at is not None
    assert task.error_message is None

    items = db.scalars(select(BrandKbItem)).all()
    assert len(items) == len(KNOWLEDGE_TEMPLATE)
    for item in items:
        assert item.status == "active"
        assert item.update_mode == "auto"
        assert item.current_revision_id is not None
        revision = db.get(BrandKbRevision, item.current_revision_id)
        assert revision is not None
        assert revision.origin_type == "ai"
        assert revision.status == "ready"
        assert revision.task_id == task.id
        assert revision.content == _AI_CONTENT_BY_KEY[item.kb_key]

    ai_summary_llm.generate_text.assert_called_once()
    request = ai_summary_llm.generate_text.call_args.args[0]
    assert "素材全文：宋城演艺与主题公园。" in request.user_prompt
    assert "# 品牌视角" in request.user_prompt


def test_ai_summary_overwrites_manual_locked_and_sets_auto(
    client, db, ready_material, ai_summary_llm
):
    path = (
        f"/api/geo-generate/projects/{ready_material.project_id}"
        "/brand-kb/knowledge-items"
    )
    put_body = client.put(
        path,
        json={
            "content": render_knowledge_markdown(
                KNOWLEDGE_TEMPLATE,
                {
                    leaf.kb_key: (
                        "人工锁定介绍"
                        if leaf.kb_key == "brand.perspective"
                        else f"人工-{leaf.title}"
                    )
                    for leaf in KNOWLEDGE_TEMPLATE
                },
            )
        },
    ).json()
    assert put_body["code"] == 0

    intro = db.scalar(
        select(BrandKbItem).where(BrandKbItem.kb_key == "brand.perspective")
    )
    assert intro.update_mode == "manual_locked"
    manual_revision_id = intro.current_revision_id

    body = client.post(
        _ai_url(ready_material.project_id),
        json={"material_ids": [ready_material.id]},
    ).json()
    assert body["code"] == 0
    assert body["data"]["status"] == "success"

    db.refresh(intro)
    assert intro.update_mode == "auto"
    assert intro.current_revision_id != manual_revision_id
    revision = db.get(BrandKbRevision, intro.current_revision_id)
    assert revision.origin_type == "ai"
    assert revision.content == "AI 品牌视角"
    # 历史人工版本保留
    assert db.get(BrandKbRevision, manual_revision_id) is not None


def test_ai_summary_empty_llm_block_clears_item(
    client, db, ready_material, ai_summary_llm
):
    ai_summary_llm.generate_text.return_value = _ai_md(
        clear_keys={"brand.perspective"}
    )

    # 先写入一项内容，再被 AI 清空
    client.put(
        f"/api/geo-generate/projects/{ready_material.project_id}/brand-kb/knowledge-items",
        json={
            "content": render_knowledge_markdown(
                KNOWLEDGE_TEMPLATE,
                {
                    leaf.kb_key: (
                        "将被清空"
                        if leaf.kb_key == "brand.perspective"
                        else f"保留-{leaf.title}"
                    )
                    for leaf in KNOWLEDGE_TEMPLATE
                },
            )
        },
    )

    body = client.post(
        _ai_url(ready_material.project_id),
        json={"material_ids": [ready_material.id]},
    ).json()
    assert body["code"] == 0
    assert body["data"]["status"] == "success"

    intro = db.scalar(
        select(BrandKbItem).where(BrandKbItem.kb_key == "brand.perspective")
    )
    assert intro.status == "empty"
    assert intro.update_mode == "auto"
    assert intro.current_revision_id is None
    # 历史版本保留
    assert db.scalar(select(func.count()).select_from(BrandKbRevision)) >= 1


def test_ai_summary_llm_failure_marks_task_failed_without_knowledge_mutation(
    client, db, ready_material, ai_summary_llm
):
    ai_summary_llm.generate_text.side_effect = GenerateLlmError("boom")

    before_revisions = db.scalar(select(func.count()).select_from(BrandKbRevision)) or 0
    before_items = db.scalar(select(func.count()).select_from(BrandKbItem)) or 0

    body = client.post(
        _ai_url(ready_material.project_id),
        json={"material_ids": [ready_material.id]},
    ).json()

    assert body["code"] == 0
    assert body["data"]["accepted"] is True
    assert body["data"]["status"] == "failed"

    task = db.get(BrandKbTask, body["data"]["task_id"])
    assert task.status == "failed"
    assert task.completed_at is not None
    assert task.error_message
    assert "boom" in task.error_message

    assert db.scalar(select(func.count()).select_from(BrandKbRevision)) == before_revisions
    # ensure_template 可能补齐知识项，但不应产生 ai 版本
    ai_count = db.scalar(
        select(func.count())
        .select_from(BrandKbRevision)
        .where(BrandKbRevision.origin_type == "ai")
    )
    assert ai_count == 0
    assert (db.scalar(select(func.count()).select_from(BrandKbItem)) or 0) >= before_items


def test_ai_summary_incomplete_llm_md_fails_without_knowledge_mutation(
    client, db, ready_material, ai_summary_llm
):
    """缺模板标题 → 不可解析：任务 failed，知识项不被清空/改写。"""
    seed_md = render_knowledge_markdown(
        KNOWLEDGE_TEMPLATE,
        {
            leaf.kb_key: (
                "保留介绍"
                if leaf.kb_key == "brand.perspective"
                else f"保留-{leaf.title}"
            )
            for leaf in KNOWLEDGE_TEMPLATE
        },
    )
    put_body = client.put(
        f"/api/geo-generate/projects/{ready_material.project_id}/brand-kb/knowledge-items",
        json={"content": seed_md},
    ).json()
    assert put_body["code"] == 0

    items_before = {
        item.kb_key: (
            item.status,
            item.update_mode,
            item.current_revision_id,
        )
        for item in db.scalars(select(BrandKbItem)).all()
    }
    revisions_before = db.scalar(select(func.count()).select_from(BrandKbRevision))

    # 仅含一个模板标题，其余标题整块缺失（不是空正文）
    ai_summary_llm.generate_text.return_value = "# 品牌视角\n\n不完整输出\n"

    body = client.post(
        _ai_url(ready_material.project_id),
        json={"material_ids": [ready_material.id]},
    ).json()

    assert body["code"] == 0
    assert body["data"]["status"] == "failed"
    task = db.get(BrandKbTask, body["data"]["task_id"])
    assert task is not None
    assert task.status == "failed"
    assert task.error_message
    assert "不可解析" in task.error_message or "缺少" in task.error_message

    items_after = {
        item.kb_key: (
            item.status,
            item.update_mode,
            item.current_revision_id,
        )
        for item in db.scalars(select(BrandKbItem)).all()
    }
    assert items_after == items_before
    assert db.scalar(select(func.count()).select_from(BrandKbRevision)) == revisions_before
    ai_count = db.scalar(
        select(func.count())
        .select_from(BrandKbRevision)
        .where(BrandKbRevision.origin_type == "ai")
    )
    assert ai_count == 0


@pytest.mark.anyio
async def test_ai_summary_llm_runs_outside_db_transaction(db, ready_material):
    """组装 template_md/material_texts 后 commit 结束读事务，再调 LLM。"""
    from unittest.mock import AsyncMock

    from app.geo_generate.services.knowledge import execute_ai_summary

    llm = AsyncMock()
    llm.report_business_failure = AsyncMock()
    llm.aclose = AsyncMock()
    saw_open_txn = {"value": False}

    async def _generate_text(request, *, failure_context):
        # 与请求共用同一 Session 时才能断言；API 层另开 session 故直调服务
        if db.in_transaction():
            saw_open_txn["value"] = True
        return _ai_md()

    llm.generate_text.side_effect = _generate_text

    async def _factory(context):
        return llm

    task = await execute_ai_summary(
        db,
        project_id=ready_material.project_id,
        material_ids=[ready_material.id],
        llm_factory=_factory,
    )

    assert task.status == "success"
    llm.generate_text.assert_awaited_once()
    assert saw_open_txn["value"] is False


@pytest.mark.anyio
async def test_ai_summary_llm_blocked_keeps_rebuilding_visible_then_success(
    db, session_factory, ready_material
):
    """LLM 阻塞期间：短会话必须可见 rebuilding，且知识版本不得切换；
    放行后任务 success 且素材置 used。"""
    import asyncio
    from unittest.mock import AsyncMock

    import anyio

    from app.geo_generate.services.knowledge import execute_ai_summary

    gate = anyio.Event()
    release = anyio.Event()

    async def _generate_text(request, *, failure_context):
        assert not db.in_transaction()
        gate.set()
        await release.wait()
        return _ai_md()

    llm = AsyncMock()
    llm.generate_text.side_effect = _generate_text
    llm.report_business_failure = AsyncMock()
    llm.aclose = AsyncMock()

    async def _factory(context):
        return llm

    pending = asyncio.create_task(
        execute_ai_summary(
            db,
            project_id=ready_material.project_id,
            material_ids=[ready_material.id],
            llm_factory=_factory,
        )
    )
    await gate.wait()

    # LLM 未返回：另一短会话读取任务必须已是 rebuilding，且无任何 ai 版本
    with session_factory() as short:
        task = short.scalars(
            select(BrandKbTask).where(BrandKbTask.trigger_type == "ai_summarize")
        ).one()
        assert task.status == "rebuilding"
        assert task.completed_at is None
        assert (
            short.scalar(
                select(func.count())
                .select_from(BrandKbRevision)
                .where(BrandKbRevision.origin_type == "ai")
            )
            or 0
        ) == 0
    assert (db.scalar(select(func.count()).select_from(BrandKbRevision)) or 0) == 0

    release.set()
    result = await pending
    assert result.status == "success"
    db.refresh(ready_material)
    assert ready_material.status == "used"
    ai_count = db.scalar(
        select(func.count())
        .select_from(BrandKbRevision)
        .where(BrandKbRevision.origin_type == "ai")
    )
    assert ai_count == len(KNOWLEDGE_TEMPLATE)


@pytest.mark.anyio
async def test_ai_summary_llm_blocked_failure_keeps_original_knowledge(
    db, session_factory, ready_material, target_brand
):
    """LLM 阻塞期间任务 rebuilding；LLM 异常后任务 failed 且原知识不动。"""
    import asyncio
    from unittest.mock import AsyncMock

    import anyio

    from app.geo_generate.services.knowledge import execute_ai_summary
    from app.geo_generate.services.llm import GenerateLlmError

    seed_md = render_knowledge_markdown(
        KNOWLEDGE_TEMPLATE,
        {leaf.kb_key: f"保留-{leaf.title}" for leaf in KNOWLEDGE_TEMPLATE},
    )
    from app.geo_generate.services.knowledge import save_knowledge_markdown

    save_knowledge_markdown(
        db, project_id=target_brand.project_id, content=seed_md
    )
    db.commit()
    items_before = {
        item.kb_key: (item.status, item.update_mode, item.current_revision_id)
        for item in db.scalars(select(BrandKbItem)).all()
    }
    revisions_before = db.scalar(select(func.count()).select_from(BrandKbRevision))

    gate = anyio.Event()
    release = anyio.Event()

    async def _generate_text(request, *, failure_context):
        gate.set()
        await release.wait()
        raise GenerateLlmError("boom after block")

    llm = AsyncMock()
    llm.generate_text.side_effect = _generate_text
    llm.report_business_failure = AsyncMock()
    llm.aclose = AsyncMock()

    async def _factory(context):
        return llm

    pending = asyncio.create_task(
        execute_ai_summary(
            db,
            project_id=ready_material.project_id,
            material_ids=[ready_material.id],
            llm_factory=_factory,
        )
    )
    await gate.wait()
    with session_factory() as short:
        task = short.scalars(
            select(BrandKbTask).where(BrandKbTask.trigger_type == "ai_summarize")
        ).one()
        assert task.status == "rebuilding"
        assert task.completed_at is None
        assert (
            short.scalar(select(func.count()).select_from(BrandKbRevision)) or 0
        ) == revisions_before

    release.set()
    result = await pending
    assert result.status == "failed"
    assert result.error_message
    assert "boom" in result.error_message

    items_after = {
        item.kb_key: (item.status, item.update_mode, item.current_revision_id)
        for item in db.scalars(select(BrandKbItem)).all()
    }
    assert items_after == items_before
    assert db.scalar(select(func.count()).select_from(BrandKbRevision)) == revisions_before


@pytest.mark.anyio
async def test_ai_summary_failure_records_brand_kb_task_context(db, ready_material):
    from unittest.mock import AsyncMock

    from app.core.llm_failure_log import LLMFailureSource
    from app.geo_generate.services.knowledge import execute_ai_summary
    from app.geo_generate.services.llm import GenerateLlmError

    captured_contexts = []

    async def _failing_factory(context):
        captured_contexts.append(context)
        llm = AsyncMock()
        llm.generate_text.side_effect = GenerateLlmError("boom")
        return llm

    task = await execute_ai_summary(
        db,
        project_id=ready_material.project_id,
        material_ids=[ready_material.id],
        llm_factory=_failing_factory,
    )

    assert task.status == "failed"
    assert len(captured_contexts) == 1
    context = captured_contexts[0]
    assert context.source is LLMFailureSource.GEO_GENERATE_KNOWLEDGE_SUMMARY
    assert context.biz_type == "brand_kb_task"
    assert context.biz_id == str(task.id)
    assert context.project_id == ready_material.project_id
    assert context.tenant_id == task.tenant_id


@pytest.mark.anyio
async def test_ai_summary_missing_template_title_records_validation_failure(
    db, ready_material
):
    """Codex P1：LLM 成功但缺模板标题（校验失败）必须同 call_id 补记 validation 记录。"""
    from types import SimpleNamespace

    from app.geo_generate.knowledge_template import KNOWLEDGE_TEMPLATE
    from app.geo_generate.services.knowledge import execute_ai_summary
    from app.geo_generate.services.llm import AsyncGenerateLlm

    captured = []
    # 只含前两个模板标题，其余整块缺失 → _parse_complete_ai_knowledge_md 不可解析
    incomplete_md = "\n".join(
        f"# {leaf.title}" for leaf in KNOWLEDGE_TEMPLATE[:2]
    ) + "\n"

    class _FakeCompletions:
        async def create(self, **kwargs):
            return SimpleNamespace(
                choices=[
                    SimpleNamespace(message=SimpleNamespace(content=incomplete_md))
                ]
            )

    class _FakeChat:
        chat = SimpleNamespace(completions=_FakeCompletions())

    factory_contexts = []

    async def _factory(context):
        factory_contexts.append(context)
        return AsyncGenerateLlm(
            base_url="https://llm.test/v1",
            api_key="sk-test",
            model="gpt-test",
            timeout_seconds=5,
            client=_FakeChat(),
            failure_sink=captured.append,
        )

    task = await execute_ai_summary(
        db,
        project_id=ready_material.project_id,
        material_ids=[ready_material.id],
        llm_factory=_factory,
    )

    assert task.status == "failed"
    assert len(factory_contexts) == 1
    context = factory_contexts[0]
    assert len(captured) == 1
    assert captured[0].call_id == context.call_id
    assert captured[0].failure_stage == "parse"
    assert captured[0].error_category == "validation"
    assert captured[0].error_code == "missing_template_title"
    assert captured[0].raw_response == incomplete_md


def test_ai_summary_unchanged_content_still_unlocks_manual_locked(
    client, db, ready_material, ai_summary_llm
):
    """内容哈希未变但项为 manual_locked 时，全量覆盖仍应解锁为 auto。"""
    same_as_ai = render_knowledge_markdown(
        KNOWLEDGE_TEMPLATE,
        {leaf.kb_key: _AI_CONTENT_BY_KEY[leaf.kb_key] for leaf in KNOWLEDGE_TEMPLATE},
    )
    put_body = client.put(
        f"/api/geo-generate/projects/{ready_material.project_id}/brand-kb/knowledge-items",
        json={"content": same_as_ai},
    ).json()
    assert put_body["code"] == 0

    intro = db.scalar(
        select(BrandKbItem).where(BrandKbItem.kb_key == "brand.perspective")
    )
    assert intro.update_mode == "manual_locked"
    locked_revision_id = intro.current_revision_id

    body = client.post(
        _ai_url(ready_material.project_id),
        json={"material_ids": [ready_material.id]},
    ).json()
    assert body["code"] == 0
    assert body["data"]["status"] == "success"

    db.refresh(intro)
    assert intro.update_mode == "auto"
    assert intro.status == "active"
    # 内容未变：不新建版本，仅解锁
    assert intro.current_revision_id == locked_revision_id


def test_ai_summary_non_stale_non_terminal_returns_40943(
    client, db, ready_material, ai_summary_llm, target_brand
):
    _, input_hash = material_input_hash([ready_material])
    task = BrandKbTask(
        project_id=target_brand.project_id,
        brand_id=target_brand.id,
        task_type="kb_rebuild",
        trigger_type="ai_summarize",
        trigger_id=None,
        source_material_ids=[ready_material.id],
        input_hash=input_hash,
        status="rebuilding",
        retry_count=0,
        updated_at=now_store(),
    )
    db.add(task)
    db.commit()
    db.refresh(task)

    response = client.post(
        _ai_url(ready_material.project_id),
        json={"material_ids": [ready_material.id]},
    )
    assert response.status_code == 409
    assert response.json()["code"] == 40943
    ai_summary_llm.generate_text.assert_not_called()
    db.refresh(task)
    assert task.status == "rebuilding"
    assert task.completed_at is None


def test_ai_summary_stale_non_terminal_reclaims_and_runs_to_terminal(
    client, db, ready_material, ai_summary_llm, target_brand
):
    from app.core.config import get_settings

    _, input_hash = material_input_hash([ready_material])
    # updated_at 回拨超过当前配置阈值以触发回收（避免本地 .env 覆盖默认 300）
    stale_seconds = get_settings().GEO_GENERATE_AI_SUMMARY_STALE_SECONDS
    stale_at = now_store() - timedelta(seconds=stale_seconds + 1)
    task = BrandKbTask(
        project_id=target_brand.project_id,
        brand_id=target_brand.id,
        task_type="kb_rebuild",
        trigger_type="ai_summarize",
        trigger_id=None,
        source_material_ids=[ready_material.id],
        input_hash=input_hash,
        status="rebuilding",
        retry_count=0,
        updated_at=stale_at,
    )
    db.add(task)
    db.commit()
    db.refresh(task)
    # 显式再写一次，避免 create 默认值覆盖
    task.updated_at = stale_at
    db.add(task)
    db.commit()
    db.refresh(task)
    task_id = task.id

    body = client.post(
        _ai_url(ready_material.project_id),
        json={"material_ids": [ready_material.id]},
    ).json()

    assert body["code"] == 0
    assert body["data"]["task_id"] == task_id
    assert body["data"]["status"] == "success"
    assert db.scalar(select(func.count()).select_from(BrandKbTask)) == 1

    db.refresh(task)
    assert task.status == "success"
    assert task.retry_count == 0
    assert task.completed_at is not None
    ai_summary_llm.generate_text.assert_called_once()


def test_ai_summary_returns_existing_terminal_task_without_llm(
    client, db, ready_material, ai_summary_llm, target_brand
):
    _, input_hash = material_input_hash([ready_material])
    task = BrandKbTask(
        project_id=target_brand.project_id,
        brand_id=target_brand.id,
        task_type="kb_rebuild",
        trigger_type="ai_summarize",
        trigger_id=None,
        source_material_ids=[ready_material.id],
        input_hash=input_hash,
        status="failed",
        retry_count=0,
        error_message="previous",
        completed_at=now_store(),
    )
    db.add(task)
    db.commit()
    db.refresh(task)

    body = client.post(
        _ai_url(ready_material.project_id),
        json={"material_ids": [ready_material.id]},
    ).json()

    assert body["code"] == 0
    assert body["data"]["task_id"] == task.id
    assert body["data"]["status"] == "failed"
    assert body["data"]["accepted"] is True
    ai_summary_llm.generate_text.assert_not_called()
    assert db.scalar(select(func.count()).select_from(BrandKbTask)) == 1
    assert db.scalar(select(func.count()).select_from(BrandKbRevision)) == 0


def test_ai_summary_finalize_rejects_newer_reclaim(
    client, db, ready_material, ai_summary_llm
):
    """终态/写知识前若认领世代被覆盖，不得覆写，返回 40943。"""

    def llm_and_reclaim(*_args, **_kwargs) -> str:
        task = db.scalars(select(BrandKbTask)).one()
        assert task.status == "rebuilding"
        # 模拟另一请求超时回收：刷新 updated_at 世代
        task.updated_at = now_store() + timedelta(seconds=1)
        db.add(task)
        db.commit()
        return _ai_md()

    ai_summary_llm.generate_text.side_effect = llm_and_reclaim

    response = client.post(
        _ai_url(ready_material.project_id),
        json={"material_ids": [ready_material.id]},
    )
    assert response.status_code == 409
    assert response.json()["code"] == 40943

    task = db.scalars(select(BrandKbTask)).one()
    assert task.status == "rebuilding"
    assert task.completed_at is None
    assert db.scalar(select(func.count()).select_from(BrandKbRevision)) == 0


def test_ai_summary_rejects_non_ready_material(client, db, target_brand, ai_summary_llm):
    row = BrandMaterial(
        project_id=target_brand.project_id,
        brand_id=target_brand.id,
        name="pending.txt",
        material_type="txt",
        file_size_bytes=10,
        oss_id="OSS-PENDING-AI",
        status="pending",
        content_hash="b" * 64,
    )
    db.add(row)
    db.commit()
    db.refresh(row)

    response = client.post(
        _ai_url(row.project_id),
        json={"material_ids": [row.id]},
    )
    assert response.status_code == 409
    body = response.json()
    assert body["code"] == 40941
    assert body["message"] == "只有待使用或已使用素材可以执行 AI 归纳"
    ai_summary_llm.generate_text.assert_not_called()


def _make_material(
    db,
    target_brand,
    *,
    name: str,
    oss_id: str,
    status: str,
    content_hash: str,
    parsed_content: str | None = None,
    brand_id: int | None = None,
) -> BrandMaterial:
    row = BrandMaterial(
        project_id=target_brand.project_id,
        brand_id=brand_id if brand_id is not None else target_brand.id,
        name=name,
        material_type="txt",
        file_size_bytes=20,
        oss_id=oss_id,
        status=status,
        content_hash=content_hash,
        parsed_content=parsed_content,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def test_ai_summary_success_recomputes_used_and_ready(
    client, db, target_brand, ai_summary_llm
):
    """成功归纳后：勾选集 → used；同品牌旧 used 未勾选 → ready；无关素材不变。"""
    from app.geo_monitoring.models import Brand, MonitorProject

    selected = _make_material(
        db, target_brand,
        name="selected.txt", oss_id="OSS-SEL", status="ready",
        content_hash="1" * 64, parsed_content="被勾选素材全文。",
    )
    prior_used = _make_material(
        db, target_brand,
        name="prior-used.txt", oss_id="OSS-PRIOR", status="used",
        content_hash="2" * 64, parsed_content="上一轮已使用素材。",
    )
    other_ready = _make_material(
        db, target_brand,
        name="other-ready.txt", oss_id="OSS-OTHER", status="ready",
        content_hash="3" * 64, parsed_content="未勾选的待使用素材。",
    )
    failed = _make_material(
        db, target_brand,
        name="failed.txt", oss_id="OSS-FAIL", status="parse_failed",
        content_hash="4" * 64,
    )
    # 跨项目/品牌隔离：另一项目品牌的 used 素材不得被重算触及
    other_project = MonitorProject(
        project_name="隔离项目", status="active", tenant_id=100
    )
    db.add(other_project)
    db.flush()
    other_brand = Brand(
        project_id=other_project.id,
        brand_name="隔离目标品牌",
        brand_type="target",
        status="active",
        tenant_id=100,
    )
    db.add(other_brand)
    db.commit()
    db.refresh(other_brand)
    cross_used = BrandMaterial(
        project_id=other_project.id,
        brand_id=other_brand.id,
        name="cross.txt",
        material_type="txt",
        file_size_bytes=20,
        oss_id="OSS-CROSS",
        status="used",
        content_hash="5" * 64,
        parsed_content="其它品牌已使用素材。",
    )
    db.add(cross_used)
    db.commit()
    db.refresh(cross_used)

    body = client.post(
        _ai_url(target_brand.project_id),
        json={"material_ids": [selected.id]},
    ).json()
    assert body["code"] == 0
    assert body["data"]["status"] == "success"

    for row in (selected, prior_used, other_ready, failed, cross_used):
        db.refresh(row)
    assert selected.status == "used"
    assert prior_used.status == "ready"
    assert other_ready.status == "ready"
    assert failed.status == "parse_failed"
    assert cross_used.status == "used"


def test_ai_summary_failure_leaves_material_states_unchanged(
    client, db, target_brand, ai_summary_llm
):
    """归纳失败（任务 failed）时不做任何素材状态变更。"""
    ai_summary_llm.generate_text.side_effect = GenerateLlmError("boom")

    selected = _make_material(
        db, target_brand,
        name="selected.txt", oss_id="OSS-SEL-F", status="ready",
        content_hash="6" * 64, parsed_content="被勾选素材全文。",
    )
    prior_used = _make_material(
        db, target_brand,
        name="prior-used.txt", oss_id="OSS-PRIOR-F", status="used",
        content_hash="7" * 64, parsed_content="上一轮已使用素材。",
    )

    body = client.post(
        _ai_url(target_brand.project_id),
        json={"material_ids": [selected.id]},
    ).json()
    assert body["code"] == 0
    assert body["data"]["status"] == "failed"

    db.refresh(selected)
    db.refresh(prior_used)
    assert selected.status == "ready"
    assert prior_used.status == "used"


def test_ai_summary_dedup_success_hit_recomputes_states_idempotently(
    client, db, target_brand, ai_summary_llm
):
    """命中既有 success 任务（去重）时不重跑知识重构，但仍按勾选集幂等重算。"""
    selected = _make_material(
        db, target_brand,
        name="selected.txt", oss_id="OSS-SEL-D", status="ready",
        content_hash="8" * 64, parsed_content="被勾选素材全文。",
    )
    prior_used = _make_material(
        db, target_brand,
        name="prior-used.txt", oss_id="OSS-PRIOR-D", status="used",
        content_hash="9" * 64, parsed_content="上一轮已使用素材。",
    )

    body1 = client.post(
        _ai_url(target_brand.project_id),
        json={"material_ids": [selected.id]},
    ).json()
    assert body1["data"]["status"] == "success"
    task_id = body1["data"]["task_id"]
    db.refresh(selected)
    db.refresh(prior_used)
    assert selected.status == "used"
    assert prior_used.status == "ready"

    # 制造漂移，随后同一勾选集重复提交应命中 success 并收敛回目标态
    ai_summary_llm.generate_text.reset_mock()
    selected.status = "ready"
    prior_used.status = "used"
    db.add_all([selected, prior_used])
    db.commit()

    body2 = client.post(
        _ai_url(target_brand.project_id),
        json={"material_ids": [selected.id]},
    ).json()
    assert body2["data"]["status"] == "success"
    assert body2["data"]["task_id"] == task_id
    ai_summary_llm.generate_text.assert_not_called()

    db.refresh(selected)
    db.refresh(prior_used)
    assert selected.status == "used"
    assert prior_used.status == "ready"


def test_ai_summary_accepts_used_material(client, db, target_brand, ai_summary_llm):
    """已使用素材可勾选执行 AI 归纳，不得因 status 返回 40941。"""
    row = BrandMaterial(
        project_id=target_brand.project_id,
        brand_id=target_brand.id,
        name="used-material.txt",
        material_type="txt",
        file_size_bytes=20,
        oss_id="OSS-USED-AI",
        status="used",
        content_hash="c" * 64,
        parsed_content="已使用素材全文：可再次勾选归纳。",
    )
    db.add(row)
    db.commit()
    db.refresh(row)

    response = client.post(
        _ai_url(row.project_id),
        json={"material_ids": [row.id]},
    )
    body = response.json()
    assert body["code"] != 40941
    assert body["code"] == 0
    assert body["data"]["accepted"] is True
    assert body["data"]["source_material_ids"] == [row.id]
    ai_summary_llm.generate_text.assert_called_once()


@pytest.mark.anyio
async def test_ai_summary_stage1_failure_rolls_back_and_marks_failed(
    db, ready_material, monkeypatch
):
    """阶段 1 组装/commit 异常：先 rollback 再查库落 failed，不抛 PendingRollbackError。

    审查 P1-5：except 未 rollback 时 Session 处于 pending rollback，_require_kb_rebuild_claim
    的查询会抛 PendingRollbackError，任务卡在 rebuilding。
    """
    from unittest.mock import AsyncMock

    from app.geo_generate.services import knowledge as knowledge_mod
    from app.geo_generate.services.knowledge import execute_ai_summary

    def _boom(db, project_id, brand_id):
        # 业务组装异常（如素材/template 读取失败）；测试通过 rollback 调用计数
        # 验证 except 入口先清理 Session（PG 下 DBAPI 错误会使 Session 进入
        # rollback-only，不 rollback 直接查询会抛 PendingRollbackError）。
        raise RuntimeError("template prepare failed")

    monkeypatch.setattr(knowledge_mod, "ensure_template_items", _boom)

    llm = AsyncMock()
    llm.report_business_failure = AsyncMock()
    llm.aclose = AsyncMock()

    async def _factory(context):
        return llm

    # 记录阶段 1 异常后 rollback 是否被调用（修复核心：except 入口先清理 Session）
    rollback_calls: list[int] = []
    original_rollback = db.rollback

    def _counting_rollback():
        rollback_calls.append(1)
        return original_rollback()

    monkeypatch.setattr(db, "rollback", _counting_rollback)

    task = await execute_ai_summary(
        db,
        project_id=ready_material.project_id,
        material_ids=[ready_material.id],
        llm_factory=_factory,
    )

    assert rollback_calls == [1]

    # 异常被阶段 1 吞掉并转业务终态：failed 而非 PendingRollbackError 上抛
    assert task.status == "failed"
    assert task.completed_at is not None
    assert "template prepare failed" in (task.error_message or "")
    # LLM 不得被调用
    llm.generate_text.assert_not_awaited()
