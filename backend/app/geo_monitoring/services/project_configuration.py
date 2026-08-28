"""项目配置三轴版本领域服务。

三条独立版本轴（详见设计 2026-08-27-competitor-lifecycle-metric-scope）：

- ``definition_fingerprint``：Prompt 定义指纹（平台 / 目标品牌定义 / 核心词 /
  问题有序元组），明确排除全部竞品字段；
- ``target_scope_version``：目标品牌识别兼容版本，仅目标品牌匹配语义变化时更新；
- 竞品生效代次 ``activation_generation`` 由 :mod:`brand_scope` 与配置写入方维护。

本模块同时提供项目配置行锁，Monitor Setup 保存与 Run 创建共用同一把锁，
保证 Run 只能看到配置变更前或变更后的完整状态。
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from hashlib import sha256
import json
from typing import Any
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import BusinessException
from app.core.timezone import now_store
from app.geo_monitoring.models import (
    Brand,
    BrandAlias,
    MonitorProject,
    Prompt,
    PromptSet,
)
from app.geo_monitoring.repositories import prompts as prompt_repo
from app.geo_monitoring.services.brand_matcher import (
    normalize_answer_text,
    normalize_brand_match_text,
)


@dataclass(frozen=True)
class PromptDefinitionQuestion:
    """进入 Prompt 定义指纹的规范化问题元组。

    ``core_keyword_key`` 是核心词业务键（归一化文本），指纹只使用业务键；
    ``core_keyword_id`` 仅作写库追溯，不参与指纹。
    """

    prompt_code: str
    prompt_text: str
    prompt_type: str
    core_keyword_key: str | None
    core_keyword_id: int | None
    sort_order: int


@dataclass(frozen=True)
class TargetBrandDefinition:
    """定义指纹使用的目标品牌定义材料（不含竞品）。"""

    brand_name: str
    official_domain: str | None
    description: str | None
    enabled_brand_words: tuple[str, ...] = ()


@dataclass(frozen=True)
class CoreKeywordDefinition:
    keyword: str
    description: str | None
    sort_order: int
    enabled: bool


@dataclass(frozen=True)
class TargetAliasSemantics:
    """目标品牌识别语义中的单个别名匹配语义。"""

    normalized_key: str
    match_mode: str
    normalized_context_keys: tuple[str, ...] = ()


def _canonical_hash(payload: Any) -> str:
    return sha256(
        json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()


def _clean_optional(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


def _normalized_brand_keys(words: Sequence[str]) -> list[str]:
    keys = {
        normalize_brand_match_text(word)
        for word in words
        if normalize_brand_match_text(word)
    }
    return sorted(keys)


def compute_definition_fingerprint(
    *,
    platform_codes: Sequence[str],
    target: TargetBrandDefinition,
    core_keywords: Sequence[CoreKeywordDefinition],
    questions: Sequence[PromptDefinitionQuestion],
) -> str:
    """计算 Prompt 定义指纹；竞品不进入任何输入维度。

    归一化规则：平台与品牌词排序去重；文本字段去首尾空白；问题文本沿用
    ``normalize_answer_text`` 做空白收敛；核心词使用业务键文本而非 ORM ID；
    问题元组按 ``(sort_order, prompt_code)`` 稳定排序。
    """
    keywords_payload = sorted(
        (
            {
                "keyword": (item.keyword or "").strip(),
                "description": _clean_optional(item.description),
                "sort_order": int(item.sort_order),
                "enabled": bool(item.enabled),
            }
            for item in core_keywords
        ),
        key=lambda item: item["keyword"],
    )
    questions_payload = sorted(
        (
            {
                "prompt_code": item.prompt_code.strip(),
                "prompt_text": normalize_answer_text(item.prompt_text),
                "prompt_type": item.prompt_type.strip(),
                "core_keyword_key": (
                    item.core_keyword_key.strip() if item.core_keyword_key else None
                ),
                "sort_order": int(item.sort_order),
            }
            for item in questions
        ),
        key=lambda item: (item["sort_order"], item["prompt_code"]),
    )
    payload = {
        "platforms": sorted(
            {code.strip() for code in platform_codes if code.strip()}
        ),
        "target": {
            "brand_name": target.brand_name.strip(),
            "official_domain": _clean_optional(target.official_domain),
            "description": _clean_optional(target.description),
            "brand_words": _normalized_brand_keys(target.enabled_brand_words),
        },
        "core_keywords": keywords_payload,
        "questions": questions_payload,
    }
    return _canonical_hash(payload)


def compute_target_scope_version(
    *,
    brand_name: str,
    status: str,
    brand_role: str,
    aliases: Sequence[TargetAliasSemantics],
) -> str:
    """由目标品牌完整匹配语义派生稳定 target_scope_version。

    覆盖设计 4.2 的全部变化来源：名称、启停、角色、标准名与启用别名语义
    （归一化键 + match_mode + 上下文关键词归一化键）。``is_ambiguous`` 仅审计，
    不进入兼容版本。竞品不属于目标品牌语义。
    """
    aliases_payload = sorted(
        (
            {
                "key": item.normalized_key,
                "mode": item.match_mode,
                "context": sorted(set(item.normalized_context_keys)),
            }
            for item in aliases
        ),
        key=lambda item: (item["key"], item["mode"]),
    )
    payload = {
        "brand_name": normalize_brand_match_text(brand_name),
        "status": status,
        "brand_role": brand_role,
        "aliases": aliases_payload,
    }
    digest = _canonical_hash(payload)[:16]
    return f"tsv_{digest}"


def _load_target_alias_semantics(
    db: Session, brand: Brand
) -> tuple[TargetAliasSemantics, ...]:
    aliases = (
        db.execute(
            select(BrandAlias)
            .where(
                BrandAlias.brand_id == brand.id,
                BrandAlias.is_deleted.is_(False),
                BrandAlias.enabled.is_(True),
            )
            .order_by(BrandAlias.id.asc())
        )
        .scalars()
        .all()
    )
    return tuple(
        TargetAliasSemantics(
            normalized_key=normalize_brand_match_text(alias.alias_name),
            match_mode=alias.match_mode,
            normalized_context_keys=tuple(
                normalize_brand_match_text(keyword)
                for keyword in (alias.context_keywords or ())
            ),
        )
        for alias in aliases
    )


def sync_target_scope_version(db: Session, project: MonitorProject) -> bool:
    """按当前目标品牌匹配语义同步项目 target_scope_version。

    返回是否发生变化。项目暂无目标品牌时保持现状（首次配置目标品牌时再写入）。
    竞品变化不经过本函数，也不影响计算结果。
    """
    db.flush()
    brand_id = db.execute(
        select(Brand.id).where(
            Brand.project_id == project.id,
            Brand.brand_type == "target",
            Brand.is_deleted.is_(False),
        )
    ).scalar_one_or_none()
    if brand_id is None:
        return False
    brand = db.get(Brand, brand_id)
    token = compute_target_scope_version(
        brand_name=brand.brand_name,
        status=brand.status,
        brand_role=brand.brand_type,
        aliases=_load_target_alias_semantics(db, brand),
    )
    if project.target_scope_version == token:
        return False
    project.target_scope_version = token
    return True


def lock_project_configuration(db: Session, project_id: int) -> MonitorProject:
    """以 SELECT ... FOR UPDATE 锁定项目配置行并返回项目。

    Monitor Setup 保存与手工/调度 Run 创建必须共用该锁（SQLite 方言不渲染
    FOR UPDATE，语义由 PostgreSQL 保障）。项目不存在时抛业务异常。
    """
    project = db.execute(
        select(MonitorProject)
        .where(MonitorProject.id == project_id)
        .with_for_update()
    ).scalar_one_or_none()
    if project is None:
        raise BusinessException(message="监测项目不存在", code=40400)
    return project


def _prompt_content_hash(prompt_text: str) -> str:
    return sha256(prompt_text.encode("utf-8")).hexdigest()


def _prompt_set_checksum(
    questions: Sequence[PromptDefinitionQuestion],
) -> str:
    """按 prompt_code:content_hash:enabled:sort_order 有序集合计算 checksum。"""
    ordered = sorted(questions, key=lambda item: item.prompt_code)
    source = "\n".join(
        f"{item.prompt_code}:{_prompt_content_hash(item.prompt_text)}:"
        f"True:{int(item.sort_order)}"
        for item in ordered
    )
    return sha256(source.encode("utf-8")).hexdigest()


def activate_prompt_definition_if_changed(
    db: Session,
    *,
    project: MonitorProject,
    set_name: str,
    platform_codes: Sequence[str],
    target: TargetBrandDefinition,
    core_keywords: Sequence[CoreKeywordDefinition],
    questions: Sequence[PromptDefinitionQuestion],
    contains_brand_decider: Callable[[str], bool] | None = None,
    version_no_factory: Callable[[], str] | None = None,
) -> tuple[PromptSet, bool]:
    """在当前事务内按定义指纹维护唯一 active PromptSet。

    指纹未变时复用当前 active 集（返回 ``(active_set, False)``）；指纹变化时
    归档旧 active，创建包含全部 Prompt 行的新 active 集。调用方负责事务提交
    与缓存失效。缺少 active 集且问题列表为空时拒绝（不得生成空 active 集）。
    """
    fingerprint = compute_definition_fingerprint(
        platform_codes=platform_codes,
        target=target,
        core_keywords=core_keywords,
        questions=questions,
    )
    active_set = prompt_repo.find_active_prompt_set(db, project.id)
    if active_set is not None and active_set.definition_fingerprint == fingerprint:
        return active_set, False

    if not questions:
        raise BusinessException(
            message="缺少激活问题集：首次保存必须提供至少一个有效问题",
            code=40022,
        )

    if active_set is not None:
        active_set.status = "archived"

    version_no = (
        version_no_factory() if version_no_factory else f"setup-{uuid4().hex[:8]}"
    )
    prompt_set = PromptSet(
        project_id=project.id,
        set_name=set_name,
        version_no=version_no,
        status="active",
        prompt_count=len(questions),
        checksum=_prompt_set_checksum(questions),
        definition_fingerprint=fingerprint,
        activated_at=now_store(),
    )
    prompt_repo.add_prompt_set(db, prompt_set)
    db.flush()
    for item in questions:
        contains_brand = (
            contains_brand_decider(item.prompt_text)
            if contains_brand_decider is not None
            else False
        )
        prompt_repo.add_prompt(
            db,
            Prompt(
                prompt_set_id=prompt_set.id,
                prompt_code=item.prompt_code,
                prompt_text=item.prompt_text,
                prompt_type=item.prompt_type,
                core_keyword_id=item.core_keyword_id,
                contains_brand=contains_brand,
                sort_order=item.sort_order,
                content_hash=_prompt_content_hash(item.prompt_text),
            ),
        )
    db.flush()
    return prompt_set, True


def load_target_brand_definition(
    db: Session, project_id: int
) -> TargetBrandDefinition | None:
    """从当前数据库状态构造目标品牌定义输入（含启用别名）。"""
    brand_id = db.execute(
        select(Brand.id).where(
            Brand.project_id == project_id,
            Brand.brand_type == "target",
            Brand.is_deleted.is_(False),
        )
    ).scalar_one_or_none()
    if brand_id is None:
        return None
    brand = db.get(Brand, brand_id)
    alias_names = (
        db.execute(
            select(BrandAlias.alias_name)
            .where(
                BrandAlias.brand_id == brand.id,
                BrandAlias.is_deleted.is_(False),
                BrandAlias.enabled.is_(True),
            )
            .order_by(BrandAlias.id.asc())
        )
        .scalars()
        .all()
    )
    return TargetBrandDefinition(
        brand_name=brand.brand_name,
        official_domain=brand.official_domain,
        description=brand.description,
        enabled_brand_words=tuple(alias_names),
    )


def load_core_keyword_definitions(
    db: Session, project_id: int
) -> tuple[CoreKeywordDefinition, ...]:
    from app.geo_monitoring.models import CoreKeyword

    rows = (
        db.execute(
            select(CoreKeyword)
            .where(
                CoreKeyword.project_id == project_id,
                CoreKeyword.is_deleted.is_(False),
            )
            .order_by(CoreKeyword.id.asc())
        )
        .scalars()
        .all()
    )
    return tuple(
        CoreKeywordDefinition(
            keyword=row.keyword,
            description=row.description,
            sort_order=row.sort_order,
            enabled=row.enabled,
        )
        for row in rows
    )


def load_active_definition_questions(
    db: Session, project_id: int
) -> tuple[PromptDefinitionQuestion, ...]:
    """读取当前 active PromptSet 的未删除 Prompt 行作为定义问题元组。

    问题行按 (sort_order, id) 排序与 prompts 列表口径一致；核心词业务键经
    ID 映射回文本（含已软删行，保持问题行事实可追溯）。
    """
    active_set = prompt_repo.find_active_prompt_set(db, project_id)
    if active_set is None:
        return ()
    prompts: list[Prompt] = []
    page = 1
    while True:
        batch, total = prompt_repo.list_prompts(
            db, prompt_set_id=active_set.id, page=page, page_size=500
        )
        prompts.extend(batch)
        if len(prompts) >= total:
            break
        page += 1
    keyword_ids = {row.core_keyword_id for row in prompts if row.core_keyword_id}
    keyword_map: dict[int, str] = {}
    if keyword_ids:
        from app.geo_monitoring.models import CoreKeyword

        keyword_rows = (
            db.execute(
                select(CoreKeyword).where(CoreKeyword.id.in_(keyword_ids))
            )
            .scalars()
            .all()
        )
        keyword_map = {row.id: row.keyword for row in keyword_rows}
    return tuple(
        PromptDefinitionQuestion(
            prompt_code=row.prompt_code,
            prompt_text=row.prompt_text,
            prompt_type=row.prompt_type,
            core_keyword_key=keyword_map.get(row.core_keyword_id or -1),
            core_keyword_id=row.core_keyword_id,
            sort_order=row.sort_order,
        )
        for row in prompts
    )


def roll_prompt_definition_from_current_state(
    db: Session,
    project: MonitorProject,
    *,
    set_name: str = "监测设置问题集",
) -> tuple[PromptSet | None, bool]:
    """按数据库当前状态维护 active PromptSet（直接 Brand/别名/核心词写入口）。

    复用当前 active 问题行：定义指纹变化时创建携带相同问题的新 active 版本并
    重算 contains_brand；未变化时复用。项目缺少 active 集或目标品牌时不动作
    （首次完整保存由 monitor-setup 负责）。
    """
    db.flush()
    active_set = prompt_repo.find_active_prompt_set(db, project.id)
    if active_set is None:
        return None, False
    target = load_target_brand_definition(db, project.id)
    if target is None:
        return None, False
    questions = load_active_definition_questions(db, project.id)
    keywords = load_core_keyword_definitions(db, project.id)

    from app.geo_monitoring.services.prompts import (
        compute_prompt_contains_brand_for_text,
        load_prompt_contains_brand_match_context,
    )

    match_target, match_aliases = load_prompt_contains_brand_match_context(
        db, project_id=project.id
    )
    return activate_prompt_definition_if_changed(
        db,
        project=project,
        set_name=set_name,
        platform_codes=tuple(project.default_platform_codes or []),
        target=target,
        core_keywords=keywords,
        questions=questions,
        contains_brand_decider=lambda text: compute_prompt_contains_brand_for_text(
            text, target=match_target, aliases=match_aliases
        ),
    )
