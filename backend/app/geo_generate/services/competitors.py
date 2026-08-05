"""竞品信息跨表编排：Brand + CompetitorKb + 向量任务。"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import BusinessException
from app.geo_generate.models import BrandKbTask, CompetitorKb
from app.geo_generate.repositories import competitor_kb as competitor_kb_repo
from app.geo_generate.repositories import images as image_repo
from app.geo_generate.repositories import kb_tasks as kb_task_repo
from app.geo_generate.schemas.competitors import (
    CompetitorCreate,
    CompetitorDetail,
    CompetitorItem,
    CompetitorUpdate,
)
from app.geo_generate.services.kb_tasks import find_non_terminal_task
from app.geo_generate.services.oss_confirmation import commit_after_oss_delete
from app.geo_generate.services.scope import require_brand
from app.geo_generate.services.task_inputs import canonical_sha256, sha256_text
from app.geo_generate.task_types import resolve_task_type
from app.geo_monitoring.models import Brand
from app.geo_monitoring.repositories import brands as brand_repo
from app.geo_monitoring.services.tenant_access import (
    ensure_project_tenant_access,
    stamp_tenant_fields,
)


@dataclass
class CompetitorMutationResult:
    brand: Brand
    competitor: CompetitorKb
    task: BrandKbTask | None = None
    deleted: bool = False


def build_competitor_vector_content(
    *,
    brand_name: str,
    aliases: list[str] | None,
    description: str | None,
    url: str,
) -> str:
    lines = [f"竞品名称：{brand_name}"]
    if aliases:
        lines.append(f"竞品别名：{','.join(aliases)}")
    if description:
        lines.append(f"竞品描述：{description}")
    lines.append(f"竞品URL：{url}")
    return "\n".join(lines)


def normalize_aliases(values: list[str]) -> tuple[list[str], str | None]:
    normalized: list[str] = []
    for raw in values:
        value = raw.strip()
        if not value or "," in value:
            raise BusinessException("竞品别名格式错误", code=42212)
        if value not in normalized:
            normalized.append(value)
    return normalized, ",".join(normalized) or None


def _parse_aliases(stored: str | None) -> list[str]:
    if not stored:
        return []
    return [part for part in stored.split(",") if part]


def _to_item(
    brand: Brand,
    competitor: CompetitorKb,
    *,
    vector_task_status: str | None,
) -> CompetitorItem:
    return CompetitorItem(
        brand_id=brand.id,
        competitor_kb_id=competitor.id,
        brand_name=brand.brand_name,
        aliases=_parse_aliases(competitor.aliases),
        description=competitor.description,
        url=competitor.url,
        content_hash=competitor.content_hash,
        vector_task_status=vector_task_status,
        created_at=competitor.created_at,
        updated_at=competitor.updated_at,
    )


def _apply_content_fields(
    competitor: CompetitorKb,
    *,
    brand_name: str,
    aliases: list[str],
    aliases_joined: str | None,
    description: str | None,
    url: str,
) -> str:
    vector_content = build_competitor_vector_content(
        brand_name=brand_name,
        aliases=aliases,
        description=description,
        url=url,
    )
    competitor.aliases = aliases_joined
    competitor.description = description
    competitor.url = url
    competitor.vector_content = vector_content
    competitor.content_hash = sha256_text(vector_content)
    return competitor.content_hash


def _ensure_competitor_task(
    db: Session,
    *,
    project_id: int,
    brand_id: int,
    competitor: CompetitorKb,
    trigger_type: str,
    input_hash: str,
) -> BrandKbTask:
    task_type = resolve_task_type(trigger_type)
    existing = find_non_terminal_task(
        db,
        project_id=project_id,
        brand_id=brand_id,
        task_type=task_type,
        trigger_type=trigger_type,
        input_hash=input_hash,
    )
    if existing is not None:
        return existing
    return kb_task_repo.create_task(
        db,
        project_id=project_id,
        brand_id=brand_id,
        task_type=task_type,
        trigger_type=trigger_type,
        trigger_id=competitor.id,
        source_material_ids=[],
        input_hash=input_hash,
        status="pending",
        retry_count=0,
    )


def _resurrect_or_create_competitor_brand(
    db: Session, *, project_id: int, brand_name: str
) -> Brand:
    soft = brand_repo.find_soft_deleted_by_name(db, project_id, brand_name)
    if soft is not None:
        soft.is_deleted = False
        soft.deleted_at = None
        soft.brand_type = "competitor"
        soft.status = "active"
        soft.brand_name = brand_name
        db.add(soft)
        db.flush()
        return soft
    brand = Brand(
        project_id=project_id,
        brand_name=brand_name,
        brand_type="competitor",
        status="active",
    )
    stamp_tenant_fields(brand)
    brand_repo.add(db, brand)
    db.flush()
    return brand


def create_or_reactivate_competitor(
    db: Session, *, project_id: int, payload: CompetitorCreate
) -> CompetitorMutationResult:
    ensure_project_tenant_access(db, project_id)
    aliases, aliases_joined = normalize_aliases(payload.aliases)
    url = str(payload.url)
    brand_name = payload.brand_name

    active_id = brand_repo.find_duplicate_name(db, project_id, brand_name)
    if active_id is not None:
        brand = brand_repo.get_by_id(db, active_id)
        if brand is None or brand.brand_type != "competitor":
            raise BusinessException(message="项目内品牌名称不能重复", code=40012)
        existing_kb = competitor_kb_repo.get_by_brand_id_including_deleted(
            db, brand.id
        )
        if existing_kb is not None and not existing_kb.is_deleted:
            raise BusinessException(message="项目内品牌名称不能重复", code=40012)
        if existing_kb is None:
            competitor = competitor_kb_repo.create_competitor_kb(
                db,
                project_id=project_id,
                brand_id=brand.id,
                aliases=aliases_joined,
                description=payload.description,
                url=url,
                vector_content="",
                content_hash="0" * 64,
            )
            stamp_tenant_fields(competitor)
        else:
            competitor = existing_kb
            competitor.is_deleted = False
            competitor.deleted_at = None
            db.add(competitor)
        _apply_content_fields(
            competitor,
            brand_name=brand_name,
            aliases=aliases,
            aliases_joined=aliases_joined,
            description=payload.description,
            url=url,
        )
        db.flush()
        task = _ensure_competitor_task(
            db,
            project_id=project_id,
            brand_id=brand.id,
            competitor=competitor,
            trigger_type="competitor_created",
            input_hash=canonical_sha256(
                {
                    "competitor_kb_id": competitor.id,
                    "content_hash": competitor.content_hash,
                    "is_deleted": False,
                }
            ),
        )
        db.commit()
        db.refresh(brand)
        db.refresh(competitor)
        return CompetitorMutationResult(
            brand=brand, competitor=competitor, task=task
        )

    brand = _resurrect_or_create_competitor_brand(
        db, project_id=project_id, brand_name=brand_name
    )
    existing_kb = competitor_kb_repo.get_by_brand_id_including_deleted(db, brand.id)
    if existing_kb is None:
        competitor = competitor_kb_repo.create_competitor_kb(
            db,
            project_id=project_id,
            brand_id=brand.id,
            aliases=aliases_joined,
            description=payload.description,
            url=url,
            vector_content="",
            content_hash="0" * 64,
        )
        stamp_tenant_fields(competitor)
    else:
        competitor = existing_kb
        competitor.is_deleted = False
        competitor.deleted_at = None
        competitor.project_id = project_id
        db.add(competitor)
    _apply_content_fields(
        competitor,
        brand_name=brand_name,
        aliases=aliases,
        aliases_joined=aliases_joined,
        description=payload.description,
        url=url,
    )
    db.flush()
    task = _ensure_competitor_task(
        db,
        project_id=project_id,
        brand_id=brand.id,
        competitor=competitor,
        trigger_type="competitor_created",
        input_hash=canonical_sha256(
            {
                "competitor_kb_id": competitor.id,
                "content_hash": competitor.content_hash,
                "is_deleted": False,
            }
        ),
    )
    db.commit()
    db.refresh(brand)
    db.refresh(competitor)
    return CompetitorMutationResult(brand=brand, competitor=competitor, task=task)


def update_competitor(
    db: Session,
    *,
    project_id: int,
    brand_id: int,
    payload: CompetitorUpdate,
) -> CompetitorMutationResult:
    brand = require_brand(db, project_id, brand_id, brand_type="competitor")
    competitor = competitor_kb_repo.get_by_brand_id_for_update(db, brand_id)
    if competitor is None or competitor.project_id != project_id:
        raise BusinessException(message="竞品信息不存在", code=40400)

    aliases, aliases_joined = normalize_aliases(payload.aliases)
    url = str(payload.url)
    brand_name = payload.brand_name

    if brand_name != brand.brand_name:
        dup_id = brand_repo.find_duplicate_name(db, project_id, brand_name)
        if dup_id is not None and dup_id != brand.id:
            raise BusinessException(message="项目内品牌名称不能重复", code=40012)
        brand.brand_name = brand_name
        db.add(brand)

    old_hash = competitor.content_hash
    _apply_content_fields(
        competitor,
        brand_name=brand_name,
        aliases=aliases,
        aliases_joined=aliases_joined,
        description=payload.description,
        url=url,
    )
    db.add(competitor)
    db.flush()

    task: BrandKbTask | None = None
    if competitor.content_hash != old_hash:
        task = _ensure_competitor_task(
            db,
            project_id=project_id,
            brand_id=brand.id,
            competitor=competitor,
            trigger_type="competitor_updated",
            input_hash=canonical_sha256(
                {
                    "competitor_kb_id": competitor.id,
                    "content_hash": competitor.content_hash,
                    "is_deleted": False,
                }
            ),
        )
    db.commit()
    db.refresh(brand)
    db.refresh(competitor)
    return CompetitorMutationResult(brand=brand, competitor=competitor, task=task)


def list_competitors(
    db: Session,
    *,
    project_id: int,
    keyword: str | None,
    page: int,
    page_size: int,
) -> tuple[list[CompetitorItem], int]:
    ensure_project_tenant_access(db, project_id)
    rows, total = competitor_kb_repo.list_competitors(
        db,
        project_id=project_id,
        page=page,
        page_size=page_size,
        keyword=keyword,
    )
    brand_ids = [row.brand_id for row in rows]
    brands: dict[int, Brand] = {}
    if brand_ids:
        brands = {
            brand.id: brand
            for brand in db.execute(
                select(Brand).where(
                    Brand.id.in_(brand_ids),
                    Brand.is_deleted.is_(False),
                )
            )
            .scalars()
            .all()
        }
    status_by_brand = kb_task_repo.latest_task_status_by_brand(
        db,
        project_id=project_id,
        brand_ids=brand_ids,
        task_type="competitor_vectorize",
    )
    items: list[CompetitorItem] = []
    for row in rows:
        brand = brands.get(row.brand_id)
        if (
            brand is None
            or brand.project_id != project_id
            or brand.brand_type != "competitor"
        ):
            continue
        items.append(
            _to_item(
                brand,
                row,
                vector_task_status=status_by_brand.get(brand.id),
            )
        )
    return items, total


def get_competitor(
    db: Session, *, project_id: int, brand_id: int
) -> CompetitorDetail:
    brand = require_brand(db, project_id, brand_id, brand_type="competitor")
    competitor = competitor_kb_repo.get_by_brand_id(db, brand_id)
    if competitor is None or competitor.project_id != project_id:
        raise BusinessException(message="竞品信息不存在", code=40400)
    status_by_brand = kb_task_repo.latest_task_status_by_brand(
        db,
        project_id=project_id,
        brand_ids=[brand_id],
        task_type="competitor_vectorize",
    )
    return CompetitorDetail.model_validate(
        _to_item(
            brand,
            competitor,
            vector_task_status=status_by_brand.get(brand_id),
        )
    )


def delete_competitor_kb(
    db: Session, *, project_id: int, brand_id: int, oss_deleter
) -> CompetitorMutationResult:
    brand = require_brand(db, project_id, brand_id, brand_type="competitor")
    competitor = competitor_kb_repo.get_by_brand_id_for_update(db, brand_id)
    if competitor is None or competitor.project_id != project_id:
        raise BusinessException(message="竞品信息不存在", code=40400)

    images = image_repo.list_active_by_brand(
        db, project_id=project_id, brand_id=brand_id
    )
    oss_ids = [image.oss_id for image in images]
    try:
        oss_deleter.delete_many(oss_ids=oss_ids)
    except Exception as exc:
        db.rollback()
        raise BusinessException(
            message="OSS 对象删除失败",
            code=50221,
            status_code=502,
        ) from exc

    competitor_kb_repo.soft_delete_competitor_kb(db, competitor)
    for image in images:
        image_repo.soft_delete_image(db, image)

    task = _ensure_competitor_task(
        db,
        project_id=project_id,
        brand_id=brand.id,
        competitor=competitor,
        trigger_type="competitor_deleted",
        input_hash=canonical_sha256(
            {
                "competitor_kb_id": competitor.id,
                "is_deleted": True,
            }
        ),
    )
    commit_after_oss_delete(
        db,
        biz_id=competitor.id,
        oss_id=oss_ids[0] if oss_ids else "",
    )
    return CompetitorMutationResult(
        brand=brand,
        competitor=competitor,
        task=task,
        deleted=True,
    )
