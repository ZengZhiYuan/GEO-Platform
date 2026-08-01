"""Run 品牌范围与 BrandIdentity 事实仓储。"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from hashlib import sha256

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.id_generator_runtime import next_segment_id, next_segment_ids
from app.geo_monitoring.models import Brand, BrandAlias, MonitorRun
from app.geo_monitoring.observation_models import (
    CURRENT_NORMALIZATION_VERSION,
    BrandIdentity,
    BrandIdentityAlias,
    Observation,
    ObservationBrand,
    RunBrandScope,
)
from app.geo_monitoring.repositories import brands as brand_repo
from app.geo_monitoring.repositories.observations import replace_rows_for_observation
from app.geo_monitoring.services.brand_matcher import normalize_brand_match_text


@dataclass(frozen=True)
class BrandFactInput:
    run_brand_scope_id: int
    is_mentioned: bool
    mention_count: int = 0
    first_position: int | None = None
    rank_no: int | None = None
    rank_source: str | None = None
    rank_source_detail: str | None = None
    in_provider_global_ranking: bool = False
    source_rank_json: dict | None = None


def list_run_brand_scopes(db: Session, run_id: int) -> list[RunBrandScope]:
    return list(
        db.execute(
            select(RunBrandScope)
            .where(RunBrandScope.run_id == run_id)
            .order_by(RunBrandScope.id.asc())
        )
        .scalars()
        .all()
    )


def compute_brand_scope_version(
    brands: list[Brand],
    aliases_by_brand: dict[int, list[BrandAlias]],
    *,
    normalization_version: int,
) -> str:
    """由当时配置品牌 + 启用别名 + 归一化版本派生稳定 brand_scope_version。"""
    parts: list[str] = [f"nv={normalization_version}"]
    for brand in sorted(brands, key=lambda item: item.id):
        alias_names = sorted(
            alias.alias_name
            for alias in aliases_by_brand.get(brand.id, ())
            if alias.enabled and not alias.is_deleted
        )
        parts.append(
            f"{brand.id}:{brand.brand_type}:{brand.brand_name}:{brand.status}:"
            f"{','.join(alias_names)}"
        )
    digest = sha256("|".join(parts).encode("utf-8")).hexdigest()[:16]
    return f"bs_{digest}"


def _get_or_create_identity(
    db: Session,
    *,
    project_id: int,
    brand: Brand,
    normalization_version: int,
) -> BrandIdentity:
    canonical_key = normalize_brand_match_text(brand.brand_name)
    existing = db.execute(
        select(BrandIdentity).where(
            BrandIdentity.project_id == project_id,
            BrandIdentity.normalization_version == normalization_version,
            BrandIdentity.canonical_key == canonical_key,
        )
    ).scalar_one_or_none()
    if existing is not None:
        return existing

    identity = BrandIdentity(
        id=next_segment_id(),
        project_id=project_id,
        configured_brand_id=brand.id,
        canonical_key=canonical_key,
        display_name=brand.brand_name,
        identity_type="configured",
        normalization_version=normalization_version,
    )
    db.add(identity)
    db.flush()
    return identity


def _ensure_identity_aliases(
    db: Session,
    *,
    project_id: int,
    identity: BrandIdentity,
    brand: Brand,
    aliases: list[BrandAlias],
    normalization_version: int,
) -> None:
    existing_keys = {
        row.normalized_alias_key
        for row in db.execute(
            select(BrandIdentityAlias).where(
                BrandIdentityAlias.brand_identity_id == identity.id
            )
        )
        .scalars()
        .all()
    }
    # 标准名也作为 alias_source=canonical 写入，便于后续匹配审计
    candidates: list[tuple[str, str, str]] = [
        (brand.brand_name, normalize_brand_match_text(brand.brand_name), "canonical")
    ]
    for alias in aliases:
        if not alias.enabled or alias.is_deleted:
            continue
        candidates.append(
            (
                alias.alias_name,
                normalize_brand_match_text(alias.alias_name),
                "configured_alias",
            )
        )

    to_create = [
        (raw, key, source)
        for raw, key, source in candidates
        if key and key not in existing_keys
    ]
    if not to_create:
        return
    ids = next_segment_ids(len(to_create))
    for fact_id, (raw, key, source) in zip(ids, to_create, strict=True):
        db.add(
            BrandIdentityAlias(
                id=fact_id,
                project_id=project_id,
                brand_identity_id=identity.id,
                raw_name=raw,
                normalized_alias_key=key,
                alias_source=source,
                normalization_version=normalization_version,
            )
        )
        existing_keys.add(key)


def freeze_run_brand_scope(db: Session, run: MonitorRun) -> list[RunBrandScope]:
    """冻结目标品牌与 active 竞品到 RunBrandScope；重复调用幂等。"""
    existing = list_run_brand_scopes(db, run.id)
    if existing:
        return existing

    normalization_version = (
        run.normalization_version or CURRENT_NORMALIZATION_VERSION
    )
    brands, _ = brand_repo.list_brands(
        db,
        project_id=run.project_id,
        page=1,
        page_size=500,
        status="active",
    )
    scoped = [
        brand
        for brand in brands
        if brand.brand_type in {"target", "competitor"} and brand.status == "active"
    ]
    aliases_by_brand: dict[int, list[BrandAlias]] = {}
    for brand in scoped:
        aliases, _ = brand_repo.list_aliases(
            db, brand_id=brand.id, page=1, page_size=500
        )
        aliases_by_brand[brand.id] = aliases

    if run.brand_scope_version is None:
        run.brand_scope_version = compute_brand_scope_version(
            scoped,
            aliases_by_brand,
            normalization_version=normalization_version,
        )

    rows: list[RunBrandScope] = []
    if not scoped:
        return rows

    scope_ids = next_segment_ids(len(scoped))
    for fact_id, brand in zip(scope_ids, scoped, strict=True):
        identity = _get_or_create_identity(
            db,
            project_id=run.project_id,
            brand=brand,
            normalization_version=normalization_version,
        )
        _ensure_identity_aliases(
            db,
            project_id=run.project_id,
            identity=identity,
            brand=brand,
            aliases=aliases_by_brand.get(brand.id, []),
            normalization_version=normalization_version,
        )
        role = "target" if brand.brand_type == "target" else "competitor"
        row = RunBrandScope(
            id=fact_id,
            run_id=run.id,
            brand_identity_id=identity.id,
            configured_brand_id_snapshot=brand.id,
            brand_key_snapshot=identity.canonical_key,
            display_name_snapshot=brand.brand_name,
            brand_role=role,
            is_configured=True,
            is_active=True,
        )
        db.add(row)
        rows.append(row)
    db.flush()
    return rows


def get_or_create_provider_only_identity(
    db: Session,
    *,
    project_id: int,
    display_name: str,
    normalization_version: int,
) -> BrandIdentity:
    canonical_key = normalize_brand_match_text(display_name)
    if not canonical_key:
        raise ValueError("provider-only brand requires non-empty canonical_key")
    existing = db.execute(
        select(BrandIdentity).where(
            BrandIdentity.project_id == project_id,
            BrandIdentity.normalization_version == normalization_version,
            BrandIdentity.canonical_key == canonical_key,
        )
    ).scalar_one_or_none()
    if existing is not None:
        return existing
    identity = BrandIdentity(
        id=next_segment_id(),
        project_id=project_id,
        configured_brand_id=None,
        canonical_key=canonical_key,
        display_name=display_name,
        identity_type="provider_only",
        normalization_version=normalization_version,
    )
    db.add(identity)
    db.flush()
    # 标准名别名，便于后续映射
    db.add(
        BrandIdentityAlias(
            id=next_segment_id(),
            project_id=project_id,
            brand_identity_id=identity.id,
            raw_name=display_name,
            normalized_alias_key=canonical_key,
            alias_source="provider",
            normalization_version=normalization_version,
        )
    )
    db.flush()
    return identity


def ensure_provider_only_run_brand_scope(
    db: Session,
    run: MonitorRun,
    *,
    display_name: str,
    normalization_version: int | None = None,
) -> RunBrandScope:
    """幂等补充 Provider-only RunBrandScope 成员。"""
    version = normalization_version or (
        run.normalization_version or CURRENT_NORMALIZATION_VERSION
    )
    identity = get_or_create_provider_only_identity(
        db,
        project_id=run.project_id,
        display_name=display_name,
        normalization_version=version,
    )
    existing = db.execute(
        select(RunBrandScope).where(
            RunBrandScope.run_id == run.id,
            RunBrandScope.brand_identity_id == identity.id,
        )
    ).scalar_one_or_none()
    if existing is not None:
        return existing
    row = RunBrandScope(
        id=next_segment_id(),
        run_id=run.id,
        brand_identity_id=identity.id,
        configured_brand_id_snapshot=None,
        brand_key_snapshot=identity.canonical_key,
        display_name_snapshot=display_name,
        brand_role="provider_only",
        is_configured=False,
        is_active=True,
    )
    db.add(row)
    db.flush()
    return row


def replace_brand_facts(
    db: Session,
    observation: Observation,
    facts: Sequence[BrandFactInput],
    *,
    analysis_version: int,
) -> list[ObservationBrand]:
    ids = iter(next_segment_ids(len(facts))) if facts else iter(())
    rows = [
        ObservationBrand(
            id=next(ids),
            observation_id=observation.id,
            run_brand_scope_id=fact.run_brand_scope_id,
            is_mentioned=fact.is_mentioned,
            mention_count=fact.mention_count,
            first_position=fact.first_position,
            rank_no=fact.rank_no,
            rank_source=fact.rank_source,
            rank_source_detail=fact.rank_source_detail,
            in_provider_global_ranking=fact.in_provider_global_ranking,
            source_rank_json=fact.source_rank_json,
            analysis_version=analysis_version,
        )
        for fact in facts
    ]
    replace_rows_for_observation(db, ObservationBrand, observation.id, rows)
    return rows
