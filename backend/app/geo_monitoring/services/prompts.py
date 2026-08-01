"""提示词集与提示词服务。"""

from datetime import datetime
from dataclasses import dataclass
from hashlib import sha256
from typing import Any, Sequence

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.exceptions import BusinessException
from app.core.timezone import now_store
from app.geo_monitoring.models import Brand, BrandAlias, Prompt, PromptSet
from app.geo_monitoring.repositories import brands as brand_repo
from app.geo_monitoring.repositories import prompts as prompt_repo
from app.geo_monitoring.schemas import (
    PromptCreate,
    PromptSetCreate,
    PromptSetUpdate,
    PromptUpdate,
)
from app.geo_monitoring.services.brand_matcher import match_brand_text
from app.geo_monitoring.services.projects import require_active_project
from app.geo_monitoring.services.tenant_access import ensure_project_tenant_access


@dataclass(frozen=True)
class PromptBrandMatch:
    """Run 创建时冻结的 Prompt 目标品牌导向标记与证据。"""

    contains_brand: bool
    evidence: dict[str, Any] | None


def freeze_prompt_target_brand_match(
    prompt_text: str,
    *,
    manual_contains_brand: bool,
    canonical_name: str | None,
    aliases: Sequence[BrandAlias] = (),
    normalization_version: int,
) -> PromptBrandMatch:
    """按冻结目标品牌范围计算 contains_brand 与审计证据。

    规则：``manual OR auto_match``；自动匹配只能提升，不能覆盖人工 true。
    """
    enabled_aliases = tuple(
        alias
        for alias in aliases
        if getattr(alias, "enabled", True) and not getattr(alias, "is_deleted", False)
    )
    auto = None
    if canonical_name:
        auto = match_brand_text(
            prompt_text,
            canonical_name=canonical_name,
            aliases=enabled_aliases,
        )
    auto_hit = bool(auto and auto.matched)
    contains_brand = bool(manual_contains_brand or auto_hit)
    if not contains_brand:
        return PromptBrandMatch(contains_brand=False, evidence=None)

    evidence: dict[str, Any] = {
        "manual_flag": bool(manual_contains_brand),
        "normalization_version": normalization_version,
        "raw_term": auto.hit_raw_term if auto_hit and auto else None,
        "normalized_term": auto.hit_normalized_term if auto_hit and auto else None,
        "match_type": auto.hit_match_type if auto_hit and auto else None,
    }
    return PromptBrandMatch(contains_brand=True, evidence=evidence)


# 计算提示词文本的 SHA256 内容哈希
def _content_hash(prompt_text: str) -> str:
    return sha256(prompt_text.encode("utf-8")).hexdigest()


# 提交数据库变更，唯一约束冲突时转为业务异常
def _commit_unique(db: Session, *, code: int, message: str) -> None:
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise BusinessException(message=message, code=code) from exc


# 按项目加载活动目标品牌（status=active、未删除）
def _get_target_brand(db: Session, project_id: int) -> Brand | None:
    brand_id = brand_repo.find_target_brand_id(db, project_id)
    if brand_id is None:
        return None
    brand = brand_repo.get_by_id(db, brand_id)
    if brand is None or brand.status != "active":
        return None
    return brand


# 重新加载目标品牌当前 enabled=true、is_deleted=false 的别名，供 contains_brand 匹配。
# match_brand_text 信任调用方预过滤，因此此处必须显式过滤两层口径。
def _load_enabled_aliases(db: Session, brand_id: int) -> tuple[BrandAlias, ...]:
    return tuple(
        db.execute(
            select(BrandAlias)
            .where(
                BrandAlias.brand_id == brand_id,
                BrandAlias.is_deleted.is_(False),
                BrandAlias.enabled.is_(True),
            )
            .order_by(BrandAlias.id.asc())
        )
        .scalars()
        .all()
    )


# 基于 prompt_text 与目标品牌匹配上下文计算 contains_brand 服务端事实
def compute_prompt_contains_brand_for_text(
    prompt_text: str,
    *,
    target: Brand | None,
    aliases: tuple[BrandAlias, ...] = (),
) -> bool:
    """在已加载的目标品牌/别名上下文上计算 contains_brand（无额外查询）。"""
    if target is None:
        return False
    return match_brand_text(
        prompt_text,
        canonical_name=target.brand_name,
        aliases=aliases,
    ).matched


def load_prompt_contains_brand_match_context(
    db: Session, *, project_id: int
) -> tuple[Brand | None, tuple[BrandAlias, ...]]:
    """加载项目当前活动目标品牌及启用别名，供批量计算复用。"""
    target = _get_target_brand(db, project_id)
    if target is None:
        return None, ()
    return target, _load_enabled_aliases(db, target.id)


def compute_prompt_contains_brand(
    db: Session, *, project_id: int, prompt_text: str
) -> bool:
    target, aliases = load_prompt_contains_brand_match_context(
        db, project_id=project_id
    )
    # 项目缺少活动目标品牌：Prompt 创建路径不强制要求目标品牌，
    # contains_brand 视为 false（与"无目标品牌即不可命中"的判定语义一致，
    # 但不抛业务异常、不阻断创建；监测设置保存路径另行在 brand 为空时抛 40028）。
    return compute_prompt_contains_brand_for_text(
        prompt_text, target=target, aliases=aliases
    )


# 按当前活动目标品牌/启用别名刷新项目下未删除 Prompt 的 contains_brand。
# 调用方负责事务提交；本函数仅 flush 可见性并返回变更行数。
def refresh_project_prompt_contains_brand(db: Session, *, project_id: int) -> int:
    db.flush()
    target, aliases = load_prompt_contains_brand_match_context(
        db, project_id=project_id
    )
    prompts = (
        db.execute(
            select(Prompt)
            .join(PromptSet, Prompt.prompt_set_id == PromptSet.id)
            .where(
                PromptSet.project_id == project_id,
                Prompt.is_deleted.is_(False),
            )
        )
        .scalars()
        .all()
    )
    changed = 0
    for prompt in prompts:
        new_value = compute_prompt_contains_brand_for_text(
            prompt.prompt_text, target=target, aliases=aliases
        )
        if prompt.contains_brand is not new_value:
            prompt.contains_brand = new_value
            changed += 1
    return changed

# 按 ID 查询提示词集，不存在则抛业务异常
def get_prompt_set(db: Session, prompt_set_id: int) -> PromptSet:
    prompt_set = prompt_repo.get_prompt_set_by_id(db, prompt_set_id)
    if prompt_set is None:
        raise BusinessException(message="提示词集不存在", code=40400)
    ensure_project_tenant_access(db, prompt_set.project_id)
    return prompt_set


# 校验提示词集处于 draft 状态才允许修改
def _require_draft(prompt_set: PromptSet) -> None:
    if prompt_set.status != "draft":
        raise BusinessException(message="只有草稿提示词集允许修改", code=40020)


# 分页列出项目下的提示词集
def list_prompt_sets(
    db: Session,
    *,
    project_id: int,
    page: int,
    page_size: int,
    status: str | None = None,
) -> tuple[list[PromptSet], int]:
    require_active_project(db, project_id)
    return prompt_repo.list_prompt_sets(
        db,
        project_id=project_id,
        page=page,
        page_size=page_size,
        status=status,
    )


# 创建草稿提示词集并校验版本号唯一
def create_prompt_set(
    db: Session, project_id: int, payload: PromptSetCreate
) -> PromptSet:
    require_active_project(db, project_id)
    if (
        prompt_repo.find_duplicate_version(db, project_id, payload.version_no)
        is not None
    ):
        raise BusinessException(message="项目内提示词版本不能重复", code=40023)
    prompt_set = PromptSet(project_id=project_id, **payload.model_dump())
    prompt_repo.add_prompt_set(db, prompt_set)
    _commit_unique(db, code=40023, message="项目内提示词版本不能重复")
    db.refresh(prompt_set)
    return prompt_set


# 更新草稿提示词集字段
def update_prompt_set(
    db: Session, prompt_set_id: int, payload: PromptSetUpdate
) -> PromptSet:
    prompt_set = get_prompt_set(db, prompt_set_id)
    _require_draft(prompt_set)
    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(prompt_set, field, value)
    db.commit()
    db.refresh(prompt_set)
    return prompt_set


# 软删除草稿提示词集，已被运行引用则拒绝
def delete_prompt_set(db: Session, prompt_set_id: int) -> None:
    prompt_set = get_prompt_set(db, prompt_set_id)
    if prompt_repo.has_runs(db, prompt_set_id):
        raise BusinessException(
            message="提示词集已被监测运行引用，无法删除",
            code=40906,
            status_code=409,
        )
    _require_draft(prompt_set)
    prompt_set.is_deleted = True
    prompt_set.deleted_at = now_store()
    db.commit()


# 按 ID 查询提示词，不存在则抛业务异常
def get_prompt(db: Session, prompt_id: int) -> Prompt:
    prompt = prompt_repo.get_prompt_by_id(db, prompt_id)
    if prompt is None:
        raise BusinessException(message="提示词不存在", code=40400)
    prompt_set = prompt_repo.get_prompt_set_by_id(db, prompt.prompt_set_id)
    if prompt_set is None:
        raise BusinessException(message="提示词不存在", code=40400)
    ensure_project_tenant_access(db, prompt_set.project_id)
    return prompt


# 分页列出提示词集下的提示词
def list_prompts(
    db: Session,
    *,
    prompt_set_id: int,
    page: int,
    page_size: int,
) -> tuple[list[Prompt], int]:
    get_prompt_set(db, prompt_set_id)
    return prompt_repo.list_prompts(
        db, prompt_set_id=prompt_set_id, page=page, page_size=page_size
    )


# 在草稿提示词集中创建提示词并更新计数
def create_prompt(
    db: Session, prompt_set_id: int, payload: PromptCreate
) -> Prompt:
    prompt_set = get_prompt_set(db, prompt_set_id)
    _require_draft(prompt_set)
    if (
        prompt_repo.find_duplicate_prompt_code(
            db, prompt_set_id, payload.prompt_code
        )
        is not None
    ):
        raise BusinessException(message="提示词编码不能重复", code=40021)
    data = payload.model_dump()
    # contains_brand 收口为后端只读分类：始终根据 prompt_text 与目标品牌匹配上下文计算，
    # 客户端不再可写入（schema 已移除该字段）。
    contains_brand = compute_prompt_contains_brand(
        db, project_id=prompt_set.project_id, prompt_text=data["prompt_text"]
    )
    prompt = Prompt(
        prompt_set_id=prompt_set_id,
        **data,
        contains_brand=contains_brand,
        content_hash=_content_hash(data["prompt_text"]),
    )
    prompt_repo.add_prompt(db, prompt)
    prompt_set.prompt_count += 1
    _commit_unique(db, code=40021, message="提示词编码不能重复")
    db.refresh(prompt)
    return prompt


# 更新草稿提示词集内的提示词，文本变更时重算哈希
def update_prompt(db: Session, prompt_id: int, payload: PromptUpdate) -> Prompt:
    prompt = get_prompt(db, prompt_id)
    prompt_set = get_prompt_set(db, prompt.prompt_set_id)
    _require_draft(prompt_set)
    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(prompt, field, value)
    if payload.prompt_text is not None:
        prompt.content_hash = _content_hash(payload.prompt_text)
    # contains_brand 即使本次未修改 prompt_text 也以更新后的最终文本重新计算，保持服务端事实一致
    prompt.contains_brand = compute_prompt_contains_brand(
        db, project_id=prompt_set.project_id, prompt_text=prompt.prompt_text
    )
    _commit_unique(db, code=40021, message="提示词编码不能重复")
    db.refresh(prompt)
    return prompt


# 软删除提示词并递减提示词集计数
def delete_prompt(db: Session, prompt_id: int) -> None:
    prompt = get_prompt(db, prompt_id)
    prompt_set = get_prompt_set(db, prompt.prompt_set_id)
    _require_draft(prompt_set)
    if prompt_repo.has_query_tasks(db, prompt_id):
        raise BusinessException(
            message="提示词已被监测任务引用，无法删除",
            code=40907,
            status_code=409,
        )
    prompt.is_deleted = True
    prompt.deleted_at = now_store()
    prompt_set.prompt_count = max(0, prompt_set.prompt_count - 1)
    db.commit()


# 激活草稿提示词集：归档旧 active 版本并写入校验和
def activate_prompt_set(
    db: Session, prompt_set_id: int, *, commit: bool = True
) -> PromptSet:
    prompt_set = get_prompt_set(db, prompt_set_id)
    _require_draft(prompt_set)
    prompts = prompt_repo.list_prompts_for_activation(db, prompt_set_id)
    if not prompts:
        raise BusinessException(message="空提示词集不能激活", code=40022)

    # 将项目内原 active 版本归档
    previous = prompt_repo.find_active_prompt_set(
        db, prompt_set.project_id, exclude_id=prompt_set.id
    )
    if previous is not None:
        previous.status = "archived"

    # 根据全部提示词内容生成校验和并激活
    checksum_source = "\n".join(
        f"{item.prompt_code}:{item.content_hash}:{item.enabled}:{item.sort_order}"
        for item in prompts
    )
    prompt_set.checksum = sha256(checksum_source.encode("utf-8")).hexdigest()
    prompt_set.status = "active"
    prompt_set.activated_at = now_store()
    if commit:
        db.commit()
        db.refresh(prompt_set)
    return prompt_set
