"""品牌知识服务：模板幂等初始化、整份 Markdown 读取与整体保存。

人工编辑采用"整份 Markdown 整体保存"契约（API SPEC §8）：PUT 提交
整份 md，后端解析回各知识项后逐项保存。单请求单事务、一次 commit。

容错规则（用户确认）：
- 缺块（md 未含某模板项）：该项保留原内容，响应 warnings 记录。
- 多余块（标题不匹配模板）：忽略不保存，响应 warnings 记录。
- 标题在但正文为空：清空该项（置回 empty 初始态，历史版本保留）。
- 正文与当前内容哈希一致：跳过（幂等）。

并发：放弃逐项乐观锁（40930 从知识接口移除），靠内容哈希幂等与
后写覆盖；网络重试相同 md 时零副作用。

AI 归纳与删除联动 kb_rebuild：短事务认领 rebuilding → 组装后结束事务 →
事务外 LLM（无剩余素材则跳过并清空知识）→ 要求 LLM md 含全部模板叶标题，
缺块则 failed 且不改知识 → 短事务全量覆盖写 ai 版本并切指针，任务终态
success/failed。删除成功另将素材置 deleted（见删除联动 SPEC）。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.exceptions import BusinessException
from app.core.llm_failure_log import LLMCallContext, LLMFailureSource
from app.core.timezone import now_store
from app.geo_generate.knowledge_template import KNOWLEDGE_TEMPLATE
from app.geo_generate.models import BrandKbItem, BrandKbRevision, BrandKbTask
from app.geo_generate.repositories import kb_items as kb_item_repo
from app.geo_generate.repositories import kb_revisions as kb_revision_repo
from app.geo_generate.repositories import kb_tasks as kb_task_repo
from app.geo_generate.repositories import materials as material_repo
from app.geo_generate.services.knowledge_md import (
    parse_knowledge_markdown,
    render_knowledge_markdown,
)
from app.geo_generate.services.llm import (
    AsyncGenerateLlmFactory,
    GenerateLlmError,
    prepare_text_request,
)
from app.geo_generate.services.prompts import (
    AI_SUMMARIZE_SYSTEM_PROMPT,
    build_ai_summarize_user_prompt,
)
from app.geo_generate.services.scope import require_target_brand
from app.geo_generate.services.task_inputs import (
    canonical_sha256,
    material_input_hash,
    sha256_text,
)
from app.geo_generate.task_types import resolve_task_type
from app.geo_monitoring.services.tenant_access import (
    stamp_tenant_fields,
    stamp_updated_by,
)

logger = logging.getLogger(__name__)

_TERMINAL_TASK_STATUSES = frozenset({"success", "failed"})
_NON_TERMINAL_TASK_STATUSES = frozenset({"pending", "rebuilding", "vectorizing"})


@dataclass(frozen=True)
class KbRebuildInput:
    """已认领重建的纯值输入：LLM await 期间禁止读取旧 BrandKbTask / material ORM 属性。

    阶段 1 同步短事务组装并 commit 后，阶段 2/3 只依赖本 DTO 的标量值。
    """

    task_id: int
    claimed_updated_at: datetime
    template_md: str
    material_texts: list[str]
    context: LLMCallContext


# 按模板幂等补齐缺失知识项；只插入缺失 kb_key，不覆盖已有项。
# 并发唯一冲突时回滚后重新查询，由并发方保留其插入结果。
def ensure_template_items(db: Session, project_id: int, brand_id: int) -> list[BrandKbItem]:
    existing = {
        item.kb_key: item
        for item in kb_item_repo.list_items(
            db, project_id=project_id, brand_id=brand_id
        )
    }
    missing = [
        leaf for leaf in KNOWLEDGE_TEMPLATE if leaf.kb_key not in existing
    ]
    try:
        for leaf in missing:
            item = kb_item_repo.create_item(
                db,
                project_id=project_id,
                brand_id=brand_id,
                kb_key=leaf.kb_key,
                title=leaf.title,
            )
            stamp_tenant_fields(item)
    except IntegrityError:
        # 并发方已插入部分/全部模板项：回滚本次插入后重查
        db.rollback()
    return kb_item_repo.list_items(db, project_id=project_id, brand_id=brand_id)


# 加载知识项当前生效版本内容，返回 kb_key -> content（无内容为 None）
def _current_content_by_key(
    db: Session, items: list[BrandKbItem]
) -> dict[str, str | None]:
    revision_ids = [
        item.current_revision_id for item in items if item.current_revision_id is not None
    ]
    revisions = kb_revision_repo.get_many_by_ids(db, revision_ids)
    return {
        item.kb_key: revisions[item.current_revision_id].content
        if item.current_revision_id in revisions
        else None
        for item in items
    }


# 读取整份 md：首次访问幂等初始化模板，随后按模板渲染当前内容。
def get_knowledge_markdown(db: Session, *, project_id: int) -> str:
    brand = require_target_brand(db, project_id)
    items = ensure_template_items(db, project_id, brand.id)
    content_by_key = _current_content_by_key(db, items)
    return render_knowledge_markdown(KNOWLEDGE_TEMPLATE, content_by_key)


# 文章生成只读：仅渲染已有 items/revisions，不补建模板项、不写库。
def get_current_knowledge_markdown_readonly(
    db: Session, *, project_id: int, brand_id: int
) -> str:
    items = kb_item_repo.list_items(
        db, project_id=project_id, brand_id=brand_id
    )
    return render_knowledge_markdown(
        KNOWLEDGE_TEMPLATE,
        _current_content_by_key(db, items),
    )


# 人工编辑原子写入：kb_manual 任务 + 不可变 manual 版本 + 切换指针。
def _apply_manual_edit(
    db: Session, item: BrandKbItem, content: str, content_hash: str
) -> BrandKbTask:
    trigger_type = "manual_edited"
    task = BrandKbTask(
        project_id=item.project_id,
        brand_id=item.brand_id,
        task_type=resolve_task_type(trigger_type),
        trigger_type=trigger_type,
        trigger_id=item.id,
        source_material_ids=[],
        status="pending",
        retry_count=0,
        # 事务内临时哈希仅用于满足非空与长度约束，最终哈希含 revision_id
        input_hash=canonical_sha256(
            {"kb_item_id": item.id, "content_hash": content_hash}
        ),
    )
    stamp_tenant_fields(task)
    db.add(task)
    db.flush()
    revision = BrandKbRevision(
        kb_item_id=item.id,
        task_id=task.id,
        origin_type="manual",
        content=content,
        content_hash=content_hash,
        status="ready",
    )
    stamp_tenant_fields(revision)
    db.add(revision)
    db.flush()
    # 覆盖为数据库设计规定的最终哈希（含 revision_id）后再切指针
    task.input_hash = canonical_sha256(
        {
            "kb_item_id": item.id,
            "revision_id": revision.id,
            "content_hash": content_hash,
        }
    )
    kb_item_repo.update_item_fields(
        db,
        item,
        current_revision_id=revision.id,
        status="active",
        update_mode="manual_locked",
    )
    return task


# 整体保存整份 md：解析后逐项处理，返回保存结果与容错警告。
def save_knowledge_markdown(
    db: Session, *, project_id: int, content: str
) -> dict:
    brand = require_target_brand(db, project_id)
    content = content.strip()
    if not content:
        raise BusinessException(message="知识内容不能为空", code=42210)

    items = ensure_template_items(db, project_id, brand.id)
    item_by_key = {item.kb_key: item for item in items}
    current_content_by_key = _current_content_by_key(db, items)

    title_to_key = {leaf.title: leaf.kb_key for leaf in KNOWLEDGE_TEMPLATE}
    template_titles = set(title_to_key)
    leaves = sorted(
        KNOWLEDGE_TEMPLATE, key=lambda leaf: (leaf.sort_order, leaf.kb_key)
    )

    blocks = parse_knowledge_markdown(content)
    parsed_by_title = {block.title: block.content for block in blocks}

    warnings: list[dict] = []
    saved_item_ids: list[int] = []
    task_ids: list[int] = []
    saved_count = 0

    # 多余块：标题不匹配模板，忽略并记录
    for title in parsed_by_title:
        if title not in template_titles:
            warnings.append({"kb_key": title, "reason": "unknown_block"})

    for leaf in leaves:
        item = item_by_key[leaf.kb_key]
        if leaf.title not in parsed_by_title:
            # 缺块：保留原内容
            warnings.append({"kb_key": leaf.kb_key, "reason": "missing_block"})
            continue
        new_content = parsed_by_title[leaf.title]
        current_content = current_content_by_key.get(leaf.kb_key) or ""
        if not new_content:
            # 空正文：清空置回初始态，历史版本保留
            if item.status == "empty" and not current_content:
                continue
            kb_item_repo.update_item_fields(
                db,
                item,
                status="empty",
                update_mode="auto",
                current_revision_id=None,
            )
            saved_count += 1
            saved_item_ids.append(item.id)
            continue
        if new_content == current_content:
            # 内容未变化：幂等跳过
            continue
        content_hash = sha256_text(new_content)
        task = _apply_manual_edit(db, item, new_content, content_hash)
        saved_count += 1
        saved_item_ids.append(item.id)
        task_ids.append(task.id)

    return {
        "saved_count": saved_count,
        "saved_item_ids": saved_item_ids,
        "task_ids": task_ids,
        "warnings": warnings,
    }


def _validate_ai_summary_materials(
    db: Session, *, project_id: int, material_ids: list[int]
) -> tuple[Any, list[Any], list[int], str]:
    brand = require_target_brand(db, project_id)
    if len(set(material_ids)) != len(material_ids):
        raise BusinessException(message="素材 ID 不得重复", code=42211)

    rows = material_repo.list_by_ids_for_brand(
        db,
        project_id=project_id,
        brand_id=brand.id,
        material_ids=material_ids,
    )
    if len(rows) != len(material_ids):
        raise BusinessException(message="素材不存在或不属于当前品牌", code=40400)
    if any(row.status not in ("ready", "used") for row in rows):
        raise BusinessException(
            message="只有待使用或已使用素材可以执行 AI 归纳",
            code=40941,
            status_code=409,
        )
    source_material_ids, input_hash = material_input_hash(rows)
    return brand, rows, source_material_ids, input_hash


def _claim_ai_summary_task(
    db: Session,
    *,
    project_id: int,
    brand_id: int,
    source_material_ids: list[int],
    input_hash: str,
) -> tuple[BrandKbTask, bool]:
    """短事务认领：返回 (task, should_execute)。终态直返时 should_execute=False。"""
    trigger_type = "ai_summarize"
    task_type = resolve_task_type(trigger_type)
    existing = kb_task_repo.find_task_by_input_hash(
        db,
        project_id=project_id,
        brand_id=brand_id,
        task_type=task_type,
        trigger_type=trigger_type,
        input_hash=input_hash,
        for_update=True,
    )
    if existing is not None:
        if existing.status in _TERMINAL_TASK_STATUSES:
            return existing, False
        if existing.status in _NON_TERMINAL_TASK_STATUSES:
            stale_seconds = get_settings().GEO_GENERATE_AI_SUMMARY_STALE_SECONDS
            age = now_store() - existing.updated_at
            if age < timedelta(seconds=stale_seconds):
                raise BusinessException(
                    message="AI 归纳任务执行中",
                    code=40943,
                    status_code=409,
                )
            # 超时回收：复用任务，不递增 retry_count
            claim_time = now_store()
            existing.status = "rebuilding"
            existing.error_message = None
            existing.updated_at = claim_time
            stamp_updated_by(existing)
            db.add(existing)
            db.commit()
            db.refresh(existing)
            return existing, True
        # 未知状态按冲突处理，避免双跑
        raise BusinessException(
            message="AI 归纳任务执行中",
            code=40943,
            status_code=409,
        )

    claim_time = now_store()
    task = kb_task_repo.create_task(
        db,
        project_id=project_id,
        brand_id=brand_id,
        task_type=task_type,
        trigger_type=trigger_type,
        trigger_id=None,
        source_material_ids=source_material_ids,
        input_hash=input_hash,
        status="rebuilding",
        retry_count=0,
        updated_at=claim_time,
    )
    stamp_tenant_fields(task)
    db.commit()
    db.refresh(task)
    return task, True


def _apply_ai_revision(
    db: Session, *, item: BrandKbItem, task: BrandKbTask, content: str
) -> None:
    content_hash = sha256_text(content)
    revision = BrandKbRevision(
        kb_item_id=item.id,
        task_id=task.id,
        origin_type="ai",
        content=content,
        content_hash=content_hash,
        status="ready",
    )
    stamp_tenant_fields(revision)
    db.add(revision)
    db.flush()
    kb_item_repo.update_item_fields(
        db,
        item,
        current_revision_id=revision.id,
        status="active",
        update_mode="auto",
    )


def _parse_complete_ai_knowledge_md(llm_md: str) -> dict[str, str]:
    """解析 LLM md；要求每个模板叶标题均出现，否则视为不可解析。

    标题在但正文为空 → 该项映射为空串（调用方清空为 empty）。
    标题整块缺失 → 抛 GenerateLlmError，调用方不得改写知识项。
    """
    title_map = {leaf.title: leaf.kb_key for leaf in KNOWLEDGE_TEMPLATE}
    blocks = parse_knowledge_markdown(llm_md)
    parsed_by_key: dict[str, str] = {}
    for block in blocks:
        kb_key = title_map.get(block.title)
        if kb_key is not None:
            parsed_by_key[kb_key] = block.content

    missing_titles = [
        leaf.title for leaf in KNOWLEDGE_TEMPLATE if leaf.kb_key not in parsed_by_key
    ]
    if missing_titles:
        raise GenerateLlmError(
            f"LLM 输出不可解析：缺少模板知识项标题（{len(missing_titles)}）"
        )
    return parsed_by_key


def _apply_ai_summary_result(
    db: Session, *, task: BrandKbTask, project_id: int, brand_id: int, llm_md: str
) -> None:
    """全量覆盖：写 ai 版本/切指针/清空；含 manual_locked，update_mode 置回 auto。"""
    items = ensure_template_items(db, project_id, brand_id)
    item_by_key = {item.kb_key: item for item in items}
    current_content_by_key = _current_content_by_key(db, items)
    parsed_by_key = _parse_complete_ai_knowledge_md(llm_md)

    leaves = sorted(KNOWLEDGE_TEMPLATE, key=lambda leaf: (leaf.sort_order, leaf.kb_key))
    for leaf in leaves:
        item = item_by_key[leaf.kb_key]
        new_content = parsed_by_key[leaf.kb_key]
        current_content = current_content_by_key.get(leaf.kb_key) or ""
        if not new_content:
            # 标题在、正文空：清空置 empty（全量覆盖）
            if item.status == "empty" and not current_content:
                continue
            kb_item_repo.update_item_fields(
                db,
                item,
                status="empty",
                update_mode="auto",
                current_revision_id=None,
            )
            continue
        if new_content == current_content:
            # 内容未变化：跳过写版本，但仍确保 update_mode=auto（覆盖人工锁）
            if item.update_mode != "auto" or item.status != "active":
                kb_item_repo.update_item_fields(
                    db,
                    item,
                    status="active",
                    update_mode="auto",
                )
            continue
        _apply_ai_revision(db, item=item, task=task, content=new_content)


def _mark_task_terminal(
    db: Session,
    task: BrandKbTask,
    *,
    status: str,
    error_message: str | None = None,
) -> BrandKbTask:
    task.status = status
    task.error_message = error_message
    task.completed_at = now_store()
    stamp_updated_by(task)
    db.add(task)
    db.commit()
    db.refresh(task)
    return task


def _require_kb_rebuild_claim(
    db: Session, *, task_id: int, claimed_updated_at: datetime
) -> tuple[BrandKbTask, bool]:
    """终态写入前校验认领世代。

    返回 (task, owns_claim)。owns_claim=False 且 task 已终态时，调用方直接返回该任务；
    仍为非终态但世代不匹配（另一请求已回收）时抛 40943。
    """
    task = kb_task_repo.get_by_id(db, task_id, for_update=True)
    if task is None:
        raise BusinessException(message="知识重构任务不存在", code=40400)
    # expire_on_commit=False 时需显式 refresh，避免读到认领后的会话缓存
    db.refresh(task)
    if task.status == "rebuilding" and task.updated_at == claimed_updated_at:
        return task, True
    if task.status in _TERMINAL_TASK_STATUSES:
        return task, False
    raise BusinessException(
        message="知识重构任务执行中",
        code=40943,
        status_code=409,
    )


def _clear_all_knowledge_items(
    db: Session, *, project_id: int, brand_id: int
) -> None:
    """删除最后一份素材：全量清空模板知识项（历史版本保留）。"""
    items = ensure_template_items(db, project_id, brand_id)
    for item in items:
        if item.status == "empty" and item.current_revision_id is None:
            if item.update_mode != "auto":
                kb_item_repo.update_item_fields(db, item, update_mode="auto")
            continue
        kb_item_repo.update_item_fields(
            db,
            item,
            status="empty",
            update_mode="auto",
            current_revision_id=None,
        )


async def _execute_claimed_kb_rebuild(
    db: Session,
    *,
    project_id: int,
    brand_id: int,
    task: BrandKbTask,
    claimed_updated_at: datetime,
    material_rows: list[Any],
    llm_factory: AsyncGenerateLlmFactory,
    failure_context: LLMCallContext,
) -> BrandKbTask:
    """已认领任务：有素材则 LLM 全量覆盖；无素材则清空知识。

    按三个明确阶段组织，LLM await 期间不持有任何数据库事务：
    1. 同步短事务组装 KbRebuildInput 后 commit；
    2. 无活动事务时 await LLM 与完整性预检；
    3. 重新 _require_kb_rebuild_claim 后应用 revision 或写 failed。
    """
    task_id = task.id

    if not material_rows:
        task, owns = _require_kb_rebuild_claim(
            db, task_id=task_id, claimed_updated_at=claimed_updated_at
        )
        if not owns:
            return task
        try:
            _clear_all_knowledge_items(db, project_id=project_id, brand_id=brand_id)
            terminal = _mark_task_terminal(db, task, status="success")
            logger.info("[品牌知识] 终态 succeeded task_id=%s", task_id)
            return terminal
        except Exception as exc:  # noqa: BLE001
            db.rollback()
            message = str(exc) or type(exc).__name__
            task, owns = _require_kb_rebuild_claim(
                db, task_id=task_id, claimed_updated_at=claimed_updated_at
            )
            if not owns:
                return task
            terminal = _mark_task_terminal(
                db, task, status="failed", error_message=message
            )
            logger.error(
                "[品牌知识] 终态 failed task_id=%s exc_type=%s",
                task_id,
                type(exc).__name__,
            )
            return terminal

    # 阶段 1：同步短事务组装输入（读取 ORM 素材/template）后结束事务
    try:
        ensure_template_items(db, project_id, brand_id)
        template_md = get_knowledge_markdown(db, project_id=project_id)
        ordered_rows = sorted(material_rows, key=lambda m: m.id)
        material_texts = [
            (row.parsed_content or "").strip() for row in ordered_rows
        ]
        db.commit()
    except Exception as exc:  # noqa: BLE001 — 组装失败统一落 failed，不改知识
        # 先 rollback：commit/flush/SQL 失败后 Session 处于 pending rollback，
        # 不清理就继续查询会抛 PendingRollbackError，任务卡在 rebuilding（审查 P1-5）。
        db.rollback()
        message = str(exc) or type(exc).__name__
        task, owns = _require_kb_rebuild_claim(
            db, task_id=task_id, claimed_updated_at=claimed_updated_at
        )
        if not owns:
            return task
        terminal = _mark_task_terminal(
            db, task, status="failed", error_message=message
        )
        logger.error(
            "[品牌知识] 终态 failed task_id=%s exc_type=%s",
            task_id,
            type(exc).__name__,
        )
        return terminal
    rebuild_input = KbRebuildInput(
        task_id=task_id,
        claimed_updated_at=claimed_updated_at,
        template_md=template_md,
        material_texts=material_texts,
        context=failure_context,
    )

    # 阶段 2：无活动事务时 await LLM 与完整性预检（不得持有开放事务）
    llm_md = ""
    try:
        user_prompt = build_ai_summarize_user_prompt(
            template_md=rebuild_input.template_md,
            material_texts=rebuild_input.material_texts,
        )
        llm = await llm_factory(rebuild_input.context)
        async with llm:
            llm_md = await llm.generate_text(
                prepare_text_request(
                    system_prompt=AI_SUMMARIZE_SYSTEM_PROMPT,
                    user_prompt=user_prompt,
                ),
                failure_context=rebuild_input.context,
            )
            if not (llm_md or "").strip():
                raise GenerateLlmError("LLM 输出为空")
            try:
                _parse_complete_ai_knowledge_md(llm_md)
            except GenerateLlmError as exc:
                # LLM 调用成功但输出校验失败（缺失模板标题）：同 call_id 补记
                await llm.report_business_failure(
                    failure_context=rebuild_input.context,
                    error_category="validation",
                    code="missing_template_title",
                    message=str(exc),
                    raw_response=llm_md,
                )
                raise
        logger.info("[品牌知识] LLM 归纳完成 task_id=%s", task_id)
    except Exception as exc:  # noqa: BLE001 — LLM/解析失败统一落 failed，不改知识
        message = str(exc) or type(exc).__name__
        task, owns = _require_kb_rebuild_claim(
            db, task_id=task_id, claimed_updated_at=claimed_updated_at
        )
        if not owns:
            return task
        terminal = _mark_task_terminal(
            db, task, status="failed", error_message=message
        )
        logger.error(
            "[品牌知识] 终态 failed task_id=%s exc_type=%s",
            task_id,
            type(exc).__name__,
        )
        return terminal

    # 阶段 3：重新认领后应用 revision 或写 failed（只依赖 rebuild_input 与新鲜查询）
    task, owns = _require_kb_rebuild_claim(
        db,
        task_id=rebuild_input.task_id,
        claimed_updated_at=rebuild_input.claimed_updated_at,
    )
    if not owns:
        return task
    try:
        _apply_ai_summary_result(
            db,
            task=task,
            project_id=project_id,
            brand_id=brand_id,
            llm_md=llm_md,
        )
        terminal = _mark_task_terminal(db, task, status="success")
        logger.info("[品牌知识] 终态 succeeded task_id=%s", task_id)
        return terminal
    except Exception as exc:  # noqa: BLE001 — 落库失败亦置 failed，避免卡在 rebuilding
        db.rollback()
        message = str(exc) or type(exc).__name__
        task, owns = _require_kb_rebuild_claim(
            db, task_id=rebuild_input.task_id, claimed_updated_at=rebuild_input.claimed_updated_at
        )
        if not owns:
            return task
        terminal = _mark_task_terminal(
            db, task, status="failed", error_message=message
        )
        logger.error(
            "[品牌知识] 终态 failed task_id=%s exc_type=%s",
            task_id,
            type(exc).__name__,
        )
        return terminal


def _claim_material_deleted_task(
    db: Session,
    *,
    project_id: int,
    brand_id: int,
    trigger_id: int,
    source_material_ids: list[int],
    input_hash: str,
) -> tuple[BrandKbTask, bool]:
    """删除联动认领：pending 可认领；failed 新建；rebuilding 未超时冲突。"""
    trigger_type = "material_deleted"
    task_type = resolve_task_type(trigger_type)
    existing = kb_task_repo.find_task_by_input_hash(
        db,
        project_id=project_id,
        brand_id=brand_id,
        task_type=task_type,
        trigger_type=trigger_type,
        input_hash=input_hash,
        for_update=True,
    )
    # success 短路仅限同 trigger_id（同素材幂等）；跨世代同 input_hash 必须新建执行
    if (
        existing is not None
        and existing.status == "success"
        and existing.trigger_id == trigger_id
    ):
        return existing, False

    if existing is not None and existing.status == "pending":
        claim_time = now_store()
        existing.status = "rebuilding"
        existing.error_message = None
        existing.trigger_id = trigger_id
        existing.updated_at = claim_time
        stamp_updated_by(existing)
        db.add(existing)
        db.commit()
        db.refresh(existing)
        return existing, True

    if existing is not None and existing.status == "rebuilding":
        stale_seconds = get_settings().GEO_GENERATE_AI_SUMMARY_STALE_SECONDS
        age = now_store() - existing.updated_at
        if age < timedelta(seconds=stale_seconds):
            raise BusinessException(
                message="知识重构任务执行中",
                code=40943,
                status_code=409,
            )
        claim_time = now_store()
        existing.status = "rebuilding"
        existing.error_message = None
        existing.trigger_id = trigger_id
        existing.updated_at = claim_time
        stamp_updated_by(existing)
        db.add(existing)
        db.commit()
        db.refresh(existing)
        return existing, True

    if existing is not None and existing.status == "vectorizing":
        raise BusinessException(
            message="知识重构任务执行中",
            code=40943,
            status_code=409,
        )

    # 未命中，或同 input_hash 的 failed：新建 rebuilding（删除失败可重试）
    claim_time = now_store()
    task = kb_task_repo.create_task(
        db,
        project_id=project_id,
        brand_id=brand_id,
        task_type=task_type,
        trigger_type=trigger_type,
        trigger_id=trigger_id,
        source_material_ids=source_material_ids,
        input_hash=input_hash,
        status="rebuilding",
        retry_count=0,
        updated_at=claim_time,
    )
    stamp_tenant_fields(task)
    db.commit()
    db.refresh(task)
    return task, True


async def execute_material_deleted_rebuild(
    db: Session,
    *,
    project_id: int,
    brand_id: int,
    trigger_id: int,
    source_material_ids: list[int],
    input_hash: str,
    llm_factory: AsyncGenerateLlmFactory,
) -> BrandKbTask:
    """异步删除联动 kb_rebuild：认领 → 重构/清空 → 任务终态。"""
    task, should_execute = _claim_material_deleted_task(
        db,
        project_id=project_id,
        brand_id=brand_id,
        trigger_id=trigger_id,
        source_material_ids=source_material_ids,
        input_hash=input_hash,
    )
    if not should_execute:
        logger.info("[品牌知识] 认领跳过 task_id=%s", task.id)
        return task

    logger.info(
        "[品牌知识] 开始执行 kb_rebuild task_id=%s project_id=%s",
        task.id,
        project_id,
    )
    logger.info("[品牌知识] 认领成功 task_id=%s", task.id)

    claimed_updated_at = task.updated_at
    rows = material_repo.list_by_ids_for_brand(
        db,
        project_id=project_id,
        brand_id=brand_id,
        material_ids=source_material_ids,
    )
    # 仅使用仍为 ready 的素材；软删/非 ready 不参与（输入快照以认领时 ids 为准）
    rows = [row for row in rows if row.status == "ready"]
    context = LLMCallContext.new(
        source=LLMFailureSource.GEO_GENERATE_MATERIAL_DELETE_REBUILD,
        operation="execute_material_deleted_rebuild",
        biz_type="brand_kb_task",
        biz_id=str(task.id),
        project_id=project_id,
        tenant_id=task.tenant_id,
    )
    return await _execute_claimed_kb_rebuild(
        db,
        project_id=project_id,
        brand_id=brand_id,
        task=task,
        claimed_updated_at=claimed_updated_at,
        material_rows=rows,
        llm_factory=llm_factory,
        failure_context=context,
    )


def _apply_used_material_states(
    db: Session,
    *,
    project_id: int,
    brand_id: int,
    used_ids: list[int],
) -> None:
    """成功归纳后按勾选集幂等重算素材 used/ready（独立短事务，一次 commit）。

    降级：品牌内既有 used 但不在本次勾选集 → ready。
    升级：本次勾选集内仍为 ready 的有效行 → used。
    其它状态（deleting/deleted/deletion_failed/parsing/parse_failed/pending）
    不触碰，防御性跳过而非报错，保持幂等收敛。
    """
    selected = set(used_ids)
    for material in material_repo.list_by_status_for_brand(
        db,
        project_id=project_id,
        brand_id=brand_id,
        status="used",
        for_update=True,
    ):
        if material.id not in selected:
            material.status = "ready"
            stamp_updated_by(material)
            db.add(material)
    rows = material_repo.list_by_ids_for_brand(
        db,
        project_id=project_id,
        brand_id=brand_id,
        material_ids=sorted(selected),
    )
    for material in rows:
        if material.status == "ready" and material.id in selected:
            material.status = "used"
            stamp_updated_by(material)
            db.add(material)
    db.commit()


async def execute_ai_summary(
    db: Session,
    *,
    project_id: int,
    material_ids: list[int],
    llm_factory: AsyncGenerateLlmFactory,
) -> BrandKbTask:
    """异步 AI 归纳：认领 → 事务外 LLM → 全量覆盖写版本 → 任务终态 → used/ready 重算。"""
    brand, rows, source_material_ids, input_hash = _validate_ai_summary_materials(
        db, project_id=project_id, material_ids=material_ids
    )
    task, should_execute = _claim_ai_summary_task(
        db,
        project_id=project_id,
        brand_id=brand.id,
        source_material_ids=source_material_ids,
        input_hash=input_hash,
    )
    logger.info(
        "[品牌知识] 开始执行 AI归纳 task_id=%s project_id=%s",
        task.id,
        project_id,
    )
    if should_execute:
        logger.info("[品牌知识] 认领成功 task_id=%s", task.id)
        context = LLMCallContext.new(
            source=LLMFailureSource.GEO_GENERATE_KNOWLEDGE_SUMMARY,
            operation="execute_ai_summary",
            biz_type="brand_kb_task",
            biz_id=str(task.id),
            project_id=project_id,
            tenant_id=task.tenant_id,
        )
        task = await _execute_claimed_kb_rebuild(
            db,
            project_id=project_id,
            brand_id=brand.id,
            task=task,
            claimed_updated_at=task.updated_at,
            material_rows=rows,
            llm_factory=llm_factory,
            failure_context=context,
        )
    else:
        logger.info("[品牌知识] 认领跳过 task_id=%s", task.id)
    # 终态 success（正常执行成功或去重命中既有 success）后按本次勾选集幂等重算
    if task.status == "success":
        _apply_used_material_states(
            db,
            project_id=project_id,
            brand_id=brand.id,
            used_ids=source_material_ids,
        )
    return task
