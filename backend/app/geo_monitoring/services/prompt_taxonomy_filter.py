"""分析范围筛选项与 Prompt ID 过滤。

- 选项接口：按 prompt_type / core_keyword_ids 返回核心词与监测问题
- 页面级聚合：仅按 ``prompt_ids`` 过滤
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.geo_monitoring.models import CoreKeyword, Prompt, PromptSet
from app.geo_monitoring.repositories import prompts as prompt_repo
from app.geo_monitoring.services.metadata import expand_prompt_type_compatible_values
from app.geo_monitoring.services.projects import require_active_project


def normalize_id_list(values: Collection[int] | None) -> list[int] | None:
    """空列表 / None → None（该维不过滤）；否则去重保序，忽略 ``<=0``。"""
    if values is None:
        return None
    normalized = list(
        dict.fromkeys(int(value) for value in values if int(value) >= 1)
    )
    return normalized or None


def prompt_ids_condition(prompt_ids: Collection[int] | None) -> list[Any]:
    """按 Prompt.id 过滤。

    - ``None``：不加条件（不过滤）
    - ``[]``：强制无匹配（已解析但无合法 ID，避免回退全量）
    - 非空：``IN``
    """
    if prompt_ids is None:
        return []
    ids = list(prompt_ids)
    if not ids:
        return [Prompt.id.in_(())]
    return [Prompt.id.in_(ids)]


def answer_prompt_ids_condition(prompt_ids: Collection[int] | None) -> list[Any]:
    """按 Answer.prompt_id 过滤（信源 / 大盘 Answer 路径）。语义同 ``prompt_ids_condition``。"""
    from app.geo_monitoring.models import Answer

    if prompt_ids is None:
        return []
    ids = list(prompt_ids)
    if not ids:
        return [Answer.prompt_id.in_(())]
    return [Answer.prompt_id.in_(ids)]


def taxonomy_cache_params(*, prompt_ids: Sequence[int] | None = None) -> dict[str, Any]:
    resolved = normalize_id_list(prompt_ids)
    if resolved is None:
        return {}
    return {"prompt_ids": sorted(resolved)}


def resolve_filtered_prompt_ids(
    db: Session,
    project_id: int,
    *,
    prompt_ids: Collection[int] | None = None,
) -> list[int] | None:
    """解析页面级 ``prompt_ids`` 筛选，并限制在当前项目 Prompt 域内。

    约定：
    - ``None``：不过滤（调用方应先把 HTTP 空数组经 ``normalize_id_list`` 转为 None）
    - ``[]``：显式空范围（保持空，禁止回退全量；供二次调用透传）
    - 非空：投影到本项目未删除 Prompt，全部非法则 ``[]``
    """
    if prompt_ids is None:
        return None
    resolved = list(dict.fromkeys(int(value) for value in prompt_ids if int(value) >= 1))
    if not resolved:
        return []
    owned = set(
        db.execute(
            select(Prompt.id)
            .join(PromptSet, PromptSet.id == Prompt.prompt_set_id)
            .where(
                PromptSet.project_id == project_id,
                PromptSet.is_deleted.is_(False),
                Prompt.is_deleted.is_(False),
                Prompt.id.in_(resolved),
            )
        )
        .scalars()
        .all()
    )
    return [prompt_id for prompt_id in resolved if prompt_id in owned]


def _resolve_prompt_set_id(db: Session, project_id: int) -> int | None:
    active = prompt_repo.find_active_prompt_set(db, project_id)
    if active is not None:
        return active.id
    draft = db.execute(
        select(PromptSet)
        .where(
            PromptSet.project_id == project_id,
            PromptSet.is_deleted.is_(False),
            PromptSet.status == "draft",
        )
        .order_by(PromptSet.id.desc())
        .limit(1)
    ).scalar_one_or_none()
    return draft.id if draft is not None else None


def list_analysis_filter_options(
    db: Session,
    project_id: int,
    *,
    prompt_type: str | None = None,
    core_keyword_ids: Collection[int] | None = None,
) -> dict[str, Any]:
    """按分析意图和/或核心词返回可选核心词与监测问题。

    ``core_keywords``: ``[{id, keyword}]``
    ``prompts``: ``[{id, prompt_text}]``
    """
    require_active_project(db, project_id)
    prompt_set_id = _resolve_prompt_set_id(db, project_id)
    if prompt_set_id is None:
        return {"core_keywords": [], "prompts": []}

    conditions: list[Any] = [
        Prompt.prompt_set_id == prompt_set_id,
        Prompt.is_deleted.is_(False),
        Prompt.enabled.is_(True),
    ]
    type_values = expand_prompt_type_compatible_values(prompt_type)
    if type_values is not None:
        if not type_values:
            return {"core_keywords": [], "prompts": []}
        conditions.append(Prompt.prompt_type.in_(type_values))
    keyword_ids = normalize_id_list(core_keyword_ids)
    if keyword_ids is not None:
        owned_keyword_ids = set(
            db.execute(
                select(CoreKeyword.id).where(
                    CoreKeyword.project_id == project_id,
                    CoreKeyword.is_deleted.is_(False),
                    CoreKeyword.id.in_(keyword_ids),
                )
            )
            .scalars()
            .all()
        )
        keyword_ids = [kid for kid in keyword_ids if kid in owned_keyword_ids]
        if not keyword_ids:
            return {"core_keywords": [], "prompts": []}
        conditions.append(Prompt.core_keyword_id.in_(keyword_ids))

    prompts = list(
        db.execute(
            select(Prompt)
            .where(*conditions)
            .order_by(Prompt.sort_order, Prompt.id)
        )
        .scalars()
        .all()
    )
    prompt_items = [
        {"id": prompt.id, "prompt_text": prompt.prompt_text} for prompt in prompts
    ]

    linked_keyword_ids = list(
        dict.fromkeys(
            int(prompt.core_keyword_id)
            for prompt in prompts
            if prompt.core_keyword_id is not None
        )
    )
    if not linked_keyword_ids:
        return {"core_keywords": [], "prompts": prompt_items}

    keywords = list(
        db.execute(
            select(CoreKeyword)
            .where(
                CoreKeyword.project_id == project_id,
                CoreKeyword.is_deleted.is_(False),
                CoreKeyword.id.in_(linked_keyword_ids),
            )
            .order_by(CoreKeyword.sort_order, CoreKeyword.id)
        )
        .scalars()
        .all()
    )
    # 保持与问题命中顺序一致：先按 linked 顺序，再补库内其余顺序字段
    by_id = {item.id: item for item in keywords}
    ordered = [by_id[kid] for kid in linked_keyword_ids if kid in by_id]
    return {
        "core_keywords": [
            {"id": item.id, "keyword": item.keyword} for item in ordered
        ],
        "prompts": prompt_items,
    }
