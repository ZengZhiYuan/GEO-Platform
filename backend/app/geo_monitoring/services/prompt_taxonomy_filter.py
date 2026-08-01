"""分析范围筛选项与 Prompt ID 过滤。

- 选项接口：一次返回项目意图→核心词→问题整树（前端本地联动）
- 页面级聚合：仅按 ``prompt_ids`` 过滤
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection, Sequence
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.geo_monitoring.models import CoreKeyword, Prompt, PromptSet
from app.geo_monitoring.repositories import prompts as prompt_repo
from app.geo_monitoring.services.metadata import (
    expand_prompt_type_compatible_values,
    list_prompt_types,
    resolve_prompt_type_label,
)
from app.geo_monitoring.services.projects import require_active_project


def normalize_id_list(values: Collection[int] | None) -> list[int] | None:
    """``None`` → 不过滤；显式空 / 全非法 → ``[]``（禁止回退全量）；否则去重保序。"""
    if values is None:
        return None
    return list(dict.fromkeys(int(value) for value in values if int(value) >= 1))


def normalize_string_list(values: Collection[str] | None) -> list[str] | None:
    """``None`` → 不过滤；显式空 → ``[]``；否则去重保序并去掉空白。"""
    if values is None:
        return None
    return list(
        dict.fromkeys(str(value).strip() for value in values if str(value).strip())
    )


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
    - ``None``：不过滤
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


def _canonical_prompt_type(prompt_type: str | None) -> tuple[str, str]:
    """将存储层 prompt_type 归一为字典 code + 展示标签。"""
    raw = (prompt_type or "").strip()
    if not raw:
        return "", ""
    expanded = expand_prompt_type_compatible_values(raw)
    if expanded:
        code = str(expanded[0])
        return code, resolve_prompt_type_label(code)
    return raw, resolve_prompt_type_label(raw)


def _prompt_type_codes() -> list[str]:
    return [str(item["code"]) for item in list_prompt_types().get("items", [])]


def _keyword_sort_key(
    kid: int | None, *, keywords_by_id: dict[int, CoreKeyword]
) -> tuple[int, int, int]:
    if kid is None:
        return (1, 10**9, 10**9)
    item = keywords_by_id.get(kid)
    if item is None:
        return (1, 10**9, kid)
    return (0, int(item.sort_order or 0), int(item.id))


def list_analysis_filter_options(
    db: Session,
    project_id: int,
) -> dict[str, Any]:
    """返回当前项目创建时配置的意图→核心词→监测问题整树。

    数据来自 active（无则 draft）Prompt 集中 enabled 且未删除的问题；
    兼容历史 ``recommendation`` 等别名，归并到字典意图 code。
    前端本地做级联；本接口不做 ``prompt_type`` / ``core_keyword_ids`` 过滤。
    """
    require_active_project(db, project_id)
    prompt_set_id = _resolve_prompt_set_id(db, project_id)
    if prompt_set_id is None:
        return {"intents": []}

    prompts = list(
        db.execute(
            select(Prompt)
            .where(
                Prompt.prompt_set_id == prompt_set_id,
                Prompt.is_deleted.is_(False),
                Prompt.enabled.is_(True),
            )
            .order_by(Prompt.sort_order, Prompt.id)
        )
        .scalars()
        .all()
    )
    if not prompts:
        return {"intents": []}

    keyword_ids = list(
        dict.fromkeys(
            int(prompt.core_keyword_id)
            for prompt in prompts
            if prompt.core_keyword_id is not None
        )
    )
    keywords_by_id: dict[int, CoreKeyword] = {}
    if keyword_ids:
        keywords = list(
            db.execute(
                select(CoreKeyword).where(
                    CoreKeyword.project_id == project_id,
                    CoreKeyword.is_deleted.is_(False),
                    CoreKeyword.id.in_(keyword_ids),
                )
            )
            .scalars()
            .all()
        )
        keywords_by_id = {item.id: item for item in keywords}

    # intent_code -> keyword_id(or None) -> [prompt dict]
    nested: dict[str, dict[int | None, list[dict[str, Any]]]] = defaultdict(
        lambda: defaultdict(list)
    )
    intent_labels: dict[str, str] = {}
    for prompt in prompts:
        intent_code, intent_label = _canonical_prompt_type(prompt.prompt_type)
        if not intent_code:
            continue
        intent_labels[intent_code] = intent_label
        keyword_id = (
            int(prompt.core_keyword_id)
            if prompt.core_keyword_id is not None
            else None
        )
        if keyword_id is not None and keyword_id not in keywords_by_id:
            keyword_id = None
        nested[intent_code][keyword_id].append(
            {"id": prompt.id, "prompt_text": prompt.prompt_text}
        )

    type_codes = _prompt_type_codes()

    def _intent_sort_key(prompt_type: str) -> tuple[int, str]:
        try:
            return type_codes.index(prompt_type), prompt_type
        except ValueError:
            return len(type_codes), prompt_type

    intents: list[dict[str, Any]] = []
    for intent_code in sorted(nested.keys(), key=_intent_sort_key):
        keyword_map = nested[intent_code]
        core_keywords: list[dict[str, Any]] = []
        for kid in sorted(
            keyword_map.keys(),
            key=lambda value: _keyword_sort_key(
                value, keywords_by_id=keywords_by_id
            ),
        ):
            if kid is None:
                core_keywords.append(
                    {
                        "id": None,
                        "keyword": None,
                        "prompts": keyword_map[kid],
                    }
                )
                continue
            item = keywords_by_id[kid]
            core_keywords.append(
                {
                    "id": item.id,
                    "keyword": item.keyword,
                    "prompts": keyword_map[kid],
                }
            )
        intents.append(
            {
                "prompt_type": intent_code,
                "prompt_type_label": intent_labels.get(
                    intent_code, resolve_prompt_type_label(intent_code)
                ),
                "core_keywords": core_keywords,
            }
        )
    return {"intents": intents}
