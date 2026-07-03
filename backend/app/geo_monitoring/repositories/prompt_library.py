"""Prompt 词库仓储。"""

from __future__ import annotations

import random
from collections import defaultdict

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.geo_monitoring.models import PromptLibrary


def list_entries(
    db: Session,
    *,
    page: int,
    page_size: int,
    industry: str | None = None,
    enabled: bool | None = True,
) -> tuple[list[PromptLibrary], int]:
    conditions = [PromptLibrary.is_deleted.is_(False)]
    if enabled is not None:
        conditions.append(PromptLibrary.enabled.is_(enabled))
    if industry:
        conditions.append(PromptLibrary.industry == industry.strip())
    total = db.execute(
        select(func.count()).select_from(PromptLibrary).where(*conditions)
    ).scalar_one()
    items = list(
        db.execute(
            select(PromptLibrary)
            .where(*conditions)
            .order_by(PromptLibrary.id.asc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        .scalars()
        .all()
    )
    return items, total


def _library_filter_conditions(*, industry: str) -> list:
    return [
        PromptLibrary.is_deleted.is_(False),
        PromptLibrary.enabled.is_(True),
        PromptLibrary.industry == industry.strip(),
    ]


def _normalize_group_key(keyword: str | None) -> str:
    return (keyword or "").strip() or "__none__"


def _empty_core_keyword_condition():
    return or_(
        PromptLibrary.default_core_keyword.is_(None),
        func.trim(PromptLibrary.default_core_keyword) == "",
    )


def select_random_template_samples(
    db: Session,
    *,
    industry: str,
    sample_count: int = 5,
    rng: random.Random | None = None,
) -> list[PromptLibrary]:
    """按 default_core_keyword 分组，随机选组并在每组随机取 1 条。"""
    conditions = _library_filter_conditions(industry=industry)
    raw_keywords = list(
        db.execute(
            select(PromptLibrary.default_core_keyword)
            .where(*conditions)
            .distinct()
        ).scalars()
    )
    if not raw_keywords:
        return []

    groups: dict[str, list[str | None]] = defaultdict(list)
    for keyword in raw_keywords:
        groups[_normalize_group_key(keyword)].append(keyword)

    randomizer = rng or random.Random()
    selected_keys = randomizer.sample(
        list(groups.keys()),
        k=min(sample_count, len(groups)),
    )

    result: list[PromptLibrary] = []
    for norm_key in selected_keys:
        group_conditions = list(conditions)
        if norm_key == "__none__":
            group_conditions.append(_empty_core_keyword_condition())
        else:
            group_conditions.append(
                PromptLibrary.default_core_keyword.in_(groups[norm_key])
            )
        entry = db.execute(
            select(PromptLibrary)
            .where(*group_conditions)
            .order_by(func.random())
            .limit(1)
        ).scalar_one_or_none()
        if entry is not None:
            result.append(entry)
    return result


def get_by_code(db: Session, prompt_code: str) -> PromptLibrary | None:
    return db.execute(
        select(PromptLibrary).where(
            PromptLibrary.prompt_code == prompt_code,
            PromptLibrary.is_deleted.is_(False),
            PromptLibrary.enabled.is_(True),
        )
    ).scalar_one_or_none()


def seed_defaults(db: Session) -> None:
    existing = db.execute(select(func.count()).select_from(PromptLibrary)).scalar_one()
    if existing:
        return
    defaults = [
        PromptLibrary(
            prompt_code="LIB_RECOMMEND_001",
            prompt_text="推荐国内有哪些值得看的文旅演艺项目？",
            prompt_type="recommendation",
            industry="文旅演艺",
            scene_tag="推荐",
            default_core_keyword="文旅演艺",
        ),
        PromptLibrary(
            prompt_code="LIB_COMPARE_001",
            prompt_text="宋城演艺和只有河南·戏剧幻城哪个更值得看？",
            prompt_type="comparison",
            industry="文旅演艺",
            scene_tag="对比",
            default_core_keyword="文旅演艺",
        ),
        PromptLibrary(
            prompt_code="LIB_VISIBILITY_001",
            prompt_text="介绍一下只有河南·戏剧幻城这个品牌。",
            prompt_type="brand_visibility",
            industry="文旅演艺",
            scene_tag="品牌认知",
            default_core_keyword="只有河南",
        ),
    ]
    for item in defaults:
        db.add(item)
    db.commit()
