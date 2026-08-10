"""竞品展示范围解析。"""

from __future__ import annotations

from typing import Any, Protocol


class _BrandLike(Protocol):
    id: int
    brand_type: str



class _AnswerLike(Protocol):
    brand_results: list[Any]


def resolve_competitor_brand_ids(
    *,
    brands: list[_BrandLike],
    target_brand_id: int,
    answers: list[_AnswerLike],
) -> tuple[int, ...]:
    configured = [
        brand.id
        for brand in brands
        if brand.brand_type == "competitor" and brand.id != target_brand_id
    ]
    if configured:
        return tuple(sorted(configured))

    # 无配置品牌时 brand_results 恒空（仅记录 run-brand-scope 内的品牌提及），
    # 故 discovered 分支在当前采集/分析数据模型下不可达，保留以兼容历史 Answer 模型。
    discovered: set[int] = set()
    for answer in answers:
        for mention in answer.brand_results:
            if (
                mention.brand_id != target_brand_id
                and getattr(mention, "is_mentioned", False)
            ):
                discovered.add(mention.brand_id)
    if discovered:
        return tuple(sorted(discovered))

    fallback = [
        brand.id
        for brand in brands
        if brand.brand_type in {"competitor", "candidate"}
        and brand.id != target_brand_id
    ]
    return tuple(sorted(fallback))
