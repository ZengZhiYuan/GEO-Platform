"""Run 品牌范围与 BrandIdentity 事实仓储。"""

from __future__ import annotations

from hashlib import sha256

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.id_generator_runtime import next_segment_id, next_segment_ids
from app.geo_monitoring.models import Brand, BrandAlias, MonitorRun
from app.geo_monitoring.observation_models import (
    CURRENT_NORMALIZATION_VERSION,
    BrandIdentity,
    BrandIdentityAlias,
    RunBrandScope,
)
from app.geo_monitoring.repositories import brands as brand_repo
from app.geo_monitoring.services.brand_matcher import normalize_brand_match_text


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
