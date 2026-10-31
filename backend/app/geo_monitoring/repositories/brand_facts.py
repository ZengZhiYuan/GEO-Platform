"""Run 品牌范围与 BrandIdentity 事实仓储。"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.core.id_generator_runtime import next_segment_id, next_segment_ids
from app.geo_monitoring.models import Brand, BrandAlias, MonitorRun
from app.geo_monitoring.observation_models import (
    CURRENT_NORMALIZATION_VERSION,
    BrandIdentity,
    BrandIdentityAlias,
    BrandSentimentPhrase,
    Observation,
    ObservationBrand,
    RunBrandScope,
)
from app.geo_monitoring.repositories import brands as brand_repo
from app.geo_monitoring.repositories.observations import replace_rows_for_observation
from app.geo_monitoring.source_article_models import (
    BrandSentimentPhraseCitation,
)
from app.geo_monitoring.services.brand_matcher import normalize_brand_match_text
from app.geo_monitoring.services.brand_scope import build_match_aliases_snapshot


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
    # 唯一约束 uq_geo_brand_identity_alias_project_version_key 是项目级
    # (project_id, normalization_version, normalized_alias_key) 的，去重必须
    # 按项目查；只查本 identity 会让跨品牌别名归一化撞键（如竞品别名 ==
    # 目标本名）时第二个品牌插入触发 UniqueViolation，导致整次冻结回滚。
    existing_keys = {
        row.normalized_alias_key
        for row in db.execute(
            select(BrandIdentityAlias).where(
                BrandIdentityAlias.project_id == project_id,
                BrandIdentityAlias.normalization_version == normalization_version,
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


def _load_scoped_brand_aliases(
    db: Session, brand_ids: list[int]
) -> dict[int, list[BrandAlias]]:
    """一次性批量加载品牌别名（含禁用/软删行），避免逐品牌查询。"""
    if not brand_ids:
        return {}
    rows = list(
        db.execute(
            select(BrandAlias)
            .where(BrandAlias.brand_id.in_(brand_ids))
            .order_by(BrandAlias.brand_id.asc(), BrandAlias.id.asc())
        )
        .scalars()
        .all()
    )
    aliases_by_brand: dict[int, list[BrandAlias]] = {}
    for row in rows:
        aliases_by_brand.setdefault(row.brand_id, []).append(row)
    return aliases_by_brand


def freeze_run_brand_scope(db: Session, run: MonitorRun) -> list[RunBrandScope]:
    """冻结目标品牌与 active 竞品到 RunBrandScope；重复调用幂等。

    冻结内容：配置品牌 ID、品牌身份 ID、角色、生效代次（目标固定 1）、
    当时展示名与完整匹配别名快照（schema v1）。别名一次批量读取。
    """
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
    aliases_by_brand = _load_scoped_brand_aliases(
        db, [brand.id for brand in scoped]
    )

    rows: list[RunBrandScope] = []
    if not scoped:
        return rows

    scope_ids = next_segment_ids(len(scoped))
    # 第一遍：全部品牌先写 canonical 本名别名。项目级唯一键下，品牌本名
    # 必须优先于其他品牌的配置别名占位——否则本名会被竞品的同名配置别名
    # 抢先占用，导致该品牌自己的名字匹配失效。
    for _, brand in zip(scope_ids, scoped, strict=True):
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
            aliases=[],
            normalization_version=normalization_version,
        )
    # autoflush=False 的调用方下，第二遍的项目级查重必须看到本名占位
    db.flush()
    # 第二遍：配置别名（撞 canonical / 其他品牌已占键则跳过）+ scope 行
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
            activation_generation_snapshot=(
                1 if role == "target" else brand.activation_generation
            ),
            match_aliases_snapshot=build_match_aliases_snapshot(
                brand, aliases_by_brand.get(brand.id, [])
            ),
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
    # 标准名别名，便于后续映射；项目级唯一键下该键可能已被配置 identity
    # 占用（如 provider 名 == 其他品牌别名），已占则跳过，不触发冲突。
    key_taken = (
        db.execute(
            select(BrandIdentityAlias.id).where(
                BrandIdentityAlias.project_id == project_id,
                BrandIdentityAlias.normalization_version == normalization_version,
                BrandIdentityAlias.normalized_alias_key == canonical_key,
            )
        ).scalar_one_or_none()
        is not None
    )
    if not key_taken:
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
    # 品牌事实整体替换会重建 ObservationBrand ID；先清理其评价词与当前关联，
    # 防止旧 observation_brand_id 下的短语成为悬挂事实。
    old_brand_ids = select(ObservationBrand.id).where(
        ObservationBrand.observation_id == observation.id
    )
    old_phrase_ids = select(BrandSentimentPhrase.id).where(
        BrandSentimentPhrase.observation_brand_id.in_(old_brand_ids)
    )
    db.execute(
        delete(BrandSentimentPhraseCitation).where(
            BrandSentimentPhraseCitation.phrase_id.in_(old_phrase_ids)
        )
    )
    db.execute(
        delete(BrandSentimentPhrase).where(
            BrandSentimentPhrase.observation_brand_id.in_(old_brand_ids)
        )
    )
    replace_rows_for_observation(db, ObservationBrand, observation.id, rows)
    return rows
