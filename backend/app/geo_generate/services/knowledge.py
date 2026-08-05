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
"""

from __future__ import annotations

import hashlib
import json

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.exceptions import BusinessException
from app.geo_generate.knowledge_template import KNOWLEDGE_TEMPLATE
from app.geo_generate.models import BrandKbItem, BrandKbRevision, BrandKbTask
from app.geo_generate.repositories import kb_items as kb_item_repo
from app.geo_generate.repositories import kb_revisions as kb_revision_repo
from app.geo_generate.repositories import kb_tasks as kb_task_repo
from app.geo_generate.repositories import materials as material_repo
from app.geo_generate.services.kb_tasks import find_non_terminal_task
from app.geo_generate.services.knowledge_md import (
    parse_knowledge_markdown,
    render_knowledge_markdown,
)
from app.geo_generate.services.scope import require_target_brand
from app.geo_generate.services.task_inputs import material_input_hash
from app.geo_generate.task_types import resolve_task_type


def _canonical_sha256(payload: object) -> str:
    """规范化 JSON 哈希：排序键、紧凑分隔符，SHA-256 hex。"""
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _sha256_text(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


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
            kb_item_repo.create_item(
                db,
                project_id=project_id,
                brand_id=brand_id,
                kb_key=leaf.kb_key,
                title=leaf.title,
            )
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
        input_hash=_canonical_sha256(
            {"kb_item_id": item.id, "content_hash": content_hash}
        ),
    )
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
    db.add(revision)
    db.flush()
    # 覆盖为数据库设计规定的最终哈希（含 revision_id）后再切指针
    task.input_hash = _canonical_sha256(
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
        content_hash = _sha256_text(new_content)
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


# 受理 AI 归纳：严格校验勾选 ready 素材，创建/复用 pending 任务，不调用 AI、不写知识版本。
def create_ai_summary_task(
    db: Session, *, project_id: int, material_ids: list[int]
) -> BrandKbTask:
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
    if any(row.status != "ready" for row in rows):
        raise BusinessException(
            message="只有待使用素材可以执行 AI 归纳",
            code=40941,
            status_code=409,
        )

    source_material_ids, input_hash = material_input_hash(rows)
    trigger_type = "ai_summarize"
    task_type = resolve_task_type(trigger_type)
    existing = find_non_terminal_task(
        db,
        project_id=project_id,
        brand_id=brand.id,
        task_type=task_type,
        trigger_type=trigger_type,
        input_hash=input_hash,
    )
    if existing is not None:
        return existing
    return kb_task_repo.create_task(
        db,
        project_id=project_id,
        brand_id=brand.id,
        task_type=task_type,
        trigger_type=trigger_type,
        trigger_id=None,
        source_material_ids=source_material_ids,
        input_hash=input_hash,
        status="pending",
        retry_count=0,
    )
