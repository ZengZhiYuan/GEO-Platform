"""品牌比较范围领域服务。

统一描述"目标品牌 + 当前 active、未删除竞品"的比较范围：

- ``BrandComparisonScope`` 是 Dashboard、竞品分析、趋势、报告与 Agent 输入
  共享的单一品牌范围事实，成员按 ``brand_id`` 稳定排序并携带生效代次；
- ``match_aliases_snapshot`` 是 Run 级标准名与启用别名的完整匹配快照
  （schema v1），历史读取只解析快照、绝不回查当前 Brand/BrandAlias；
- ``configured:{brand_id}`` 是配置品牌的稳定内部指标键。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from hashlib import sha256
import json
from typing import Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import BusinessException
from app.geo_monitoring.models import Brand, BrandAlias
from app.geo_monitoring.services.brand_matcher import normalize_brand_match_text

MATCH_ALIASES_SNAPSHOT_SCHEMA_VERSION = 1

_BRAND_ROLES = frozenset({"target", "competitor"})


@dataclass(frozen=True)
class FrozenMatchAlias:
    """Run 级快照中的单条匹配词。

    ``is_ambiguous`` 仅作审计冻结，当前匹配算法只使用 ``match_mode`` 与
    上下文关键词，不因审计值隐式改变匹配结果。
    """

    raw_name: str
    normalized_key: str
    source: str
    match_mode: str
    context_keywords: tuple[str, ...]
    normalized_context_keys: tuple[str, ...]
    is_ambiguous: bool


@dataclass(frozen=True)
class BrandScopeMember:
    brand_id: int
    activation_generation: int
    display_name: str
    brand_role: Literal["target", "competitor"]


@dataclass(frozen=True)
class BrandComparisonScope:
    target: BrandScopeMember
    competitors: tuple[BrandScopeMember, ...]
    fingerprint: str


def build_match_aliases_snapshot(
    brand: Brand, aliases: Sequence[BrandAlias]
) -> dict:
    """构造 Run 级匹配别名快照（schema v1）。

    标准名固定冻结为 ``contains``、空上下文、``is_ambiguous=false``；配置别名
    完整复制当时的 ``match_mode``、``context_keywords`` 与 ``is_ambiguous``；
    只收录当时启用、未删除的别名（因此不重复保存 enabled / is_deleted）。
    """
    items: list[dict] = [
        {
            "raw_name": brand.brand_name,
            "normalized_key": normalize_brand_match_text(brand.brand_name),
            "source": "canonical",
            "match_mode": "contains",
            "context_keywords": [],
            "normalized_context_keys": [],
            "is_ambiguous": False,
        }
    ]
    enabled_aliases = [
        alias
        for alias in aliases
        if alias.enabled and not alias.is_deleted
    ]
    enabled_aliases.sort(key=lambda alias: (alias.alias_name, alias.id))
    for alias in enabled_aliases:
        context_keywords = [str(keyword) for keyword in (alias.context_keywords or [])]
        items.append(
            {
                "raw_name": alias.alias_name,
                "normalized_key": normalize_brand_match_text(alias.alias_name),
                "source": "configured_alias",
                "match_mode": alias.match_mode,
                "context_keywords": context_keywords,
                "normalized_context_keys": [
                    normalize_brand_match_text(keyword) for keyword in context_keywords
                ],
                "is_ambiguous": bool(alias.is_ambiguous),
            }
        )
    return {
        "schema_version": MATCH_ALIASES_SNAPSHOT_SCHEMA_VERSION,
        "items": items,
    }


def parse_match_aliases_snapshot(
    snapshot: dict | None,
) -> tuple[FrozenMatchAlias, ...] | None:
    """解析 Run 级匹配快照；``None`` 表示上线前旧 Run，返回 None 不查库。"""
    if snapshot is None:
        return None
    version = snapshot.get("schema_version")
    if version != MATCH_ALIASES_SNAPSHOT_SCHEMA_VERSION:
        raise ValueError(
            f"不支持的匹配别名快照 schema_version: {version!r}"
        )
    items = snapshot.get("items")
    if not isinstance(items, list):
        raise ValueError("匹配别名快照缺少 items 列表")
    parsed: list[FrozenMatchAlias] = []
    for item in items:
        match_mode = item.get("match_mode")
        if match_mode not in {"exact", "contains", "context"}:
            raise ValueError(f"非法 match_mode: {match_mode!r}")
        parsed.append(
            FrozenMatchAlias(
                raw_name=str(item["raw_name"]),
                normalized_key=str(item["normalized_key"]),
                source=str(item.get("source", "configured_alias")),
                match_mode=match_mode,
                context_keywords=tuple(
                    str(keyword) for keyword in (item.get("context_keywords") or ())
                ),
                normalized_context_keys=tuple(
                    str(keyword)
                    for keyword in (item.get("normalized_context_keys") or ())
                ),
                is_ambiguous=bool(item.get("is_ambiguous", False)),
            )
        )
    return tuple(parsed)


def _member_payload(member: BrandScopeMember) -> list:
    return [
        int(member.brand_id),
        int(member.activation_generation),
        member.display_name,
        member.brand_role,
    ]


def compute_brand_comparison_fingerprint(
    *,
    target: BrandScopeMember,
    competitors: Sequence[BrandScopeMember],
) -> str:
    """由目标品牌与排序后竞品的 (brand_id, generation, display_name, role) 派生指纹。"""
    payload = {
        "target": _member_payload(target),
        "competitors": [
            _member_payload(member)
            for member in sorted(competitors, key=lambda item: item.brand_id)
        ],
    }
    return sha256(
        json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()


def build_brand_comparison_scope(
    *,
    target: BrandScopeMember,
    competitors: Sequence[BrandScopeMember],
) -> BrandComparisonScope:
    """构造品牌比较范围；竞品按 brand_id 稳定排序并计算指纹。"""
    ordered = tuple(sorted(competitors, key=lambda item: item.brand_id))
    return BrandComparisonScope(
        target=target,
        competitors=ordered,
        fingerprint=compute_brand_comparison_fingerprint(
            target=target, competitors=ordered
        ),
    )


def resolve_current_brand_comparison_scope(
    db: Session, project_id: int
) -> BrandComparisonScope:
    """解析查询时当前生效的品牌比较范围。

    target 要求 ``brand_type=target + status=active + 未删除``；竞品要求
    ``brand_type=competitor + status=active + 未删除``。disabled/软删/旧代次
    品牌与 provider-only 身份均不进入当前范围。
    """
    rows = (
        db.execute(
            select(Brand)
            .where(
                Brand.project_id == project_id,
                Brand.is_deleted.is_(False),
                Brand.status == "active",
                Brand.brand_type.in_(("target", "competitor")),
            )
            .order_by(Brand.id.asc())
        )
        .scalars()
        .all()
    )
    targets = [brand for brand in rows if brand.brand_type == "target"]
    if not targets:
        raise BusinessException(
            message="项目缺少启用的目标品牌，无法解析品牌比较范围", code=40028
        )
    target = targets[0]
    members = [
        BrandScopeMember(
            brand_id=brand.id,
            activation_generation=brand.activation_generation,
            display_name=brand.brand_name,
            brand_role="competitor",
        )
        for brand in rows
        if brand.brand_type == "competitor"
    ]
    return build_brand_comparison_scope(
        target=BrandScopeMember(
            brand_id=target.id,
            activation_generation=target.activation_generation,
            display_name=target.brand_name,
            brand_role="target",
        ),
        competitors=members,
    )


def serialize_brand_comparison_scope(scope: BrandComparisonScope) -> dict:
    """序列化为报告快照/缓存可持久化 payload（设计 5.6 结构）。"""
    return {
        "target": {
            "brand_id": scope.target.brand_id,
            "activation_generation": scope.target.activation_generation,
            "display_name": scope.target.display_name,
            "brand_role": scope.target.brand_role,
        },
        "competitors": [
            {
                "brand_id": member.brand_id,
                "activation_generation": member.activation_generation,
                "display_name": member.display_name,
                "brand_role": member.brand_role,
            }
            for member in scope.competitors
        ],
        "fingerprint": scope.fingerprint,
    }


def _parse_member(payload: dict, *, expected_role: str) -> BrandScopeMember:
    if not isinstance(payload, dict):
        raise ValueError("品牌成员必须是对象")
    brand_id = payload.get("brand_id")
    generation = payload.get("activation_generation")
    display_name = payload.get("display_name")
    brand_role = payload.get("brand_role")
    if not isinstance(brand_id, int) or isinstance(brand_id, bool) or brand_id <= 0:
        raise ValueError("brand_id 必须为正整数")
    if (
        not isinstance(generation, int)
        or isinstance(generation, bool)
        or generation < 1
    ):
        raise ValueError("activation_generation 必须为 >= 1 的整数")
    if not isinstance(display_name, str) or not display_name:
        raise ValueError("display_name 不能为空")
    if brand_role not in _BRAND_ROLES or brand_role != expected_role:
        raise ValueError(f"非法品牌角色: {brand_role!r}")
    return BrandScopeMember(
        brand_id=brand_id,
        activation_generation=generation,
        display_name=display_name,
        brand_role=brand_role,
    )


def parse_brand_comparison_scope(payload: dict) -> BrandComparisonScope:
    """解析并校验持久化的品牌比较范围 payload。

    校验 target 唯一、成员角色、正整数、brand_id 唯一与指纹一致性；
    任一不满足都抛 ``ValueError``，禁止静默修补。
    """
    if not isinstance(payload, dict):
        raise ValueError("品牌比较范围 payload 必须是对象")
    target_payload = payload.get("target")
    if target_payload is None:
        raise ValueError("品牌比较范围缺少 target")
    target = _parse_member(target_payload, expected_role="target")
    competitors_payload = payload.get("competitors")
    if competitors_payload is None:
        competitors_payload = []
    if not isinstance(competitors_payload, list):
        raise ValueError("competitors 必须是列表")
    competitors = tuple(
        _parse_member(item, expected_role="competitor")
        for item in competitors_payload
    )
    seen_ids = {target.brand_id}
    for member in competitors:
        if member.brand_id in seen_ids:
            raise ValueError(f"品牌比较范围 brand_id 重复: {member.brand_id}")
        seen_ids.add(member.brand_id)
    scope = build_brand_comparison_scope(target=target, competitors=competitors)
    fingerprint = payload.get("fingerprint")
    if fingerprint != scope.fingerprint:
        raise ValueError("品牌比较范围指纹不一致")
    return scope


def configured_metric_key(brand_id: int) -> str:
    """配置品牌的稳定内部指标键；公开响应仍返回 brand_id/brand_name。"""
    return f"configured:{brand_id}"
