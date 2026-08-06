"""竞品信息跨表编排：Brand + CompetitorKb + 向量任务。"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import BusinessException
from app.geo_generate.models import BrandKbTask, CompetitorKb
from app.geo_generate.repositories import competitor_kb as competitor_kb_repo
from app.geo_generate.repositories import images as image_repo
from app.geo_generate.repositories import kb_tasks as kb_task_repo
from app.geo_generate.schemas.competitors import (
    CompetitorAliasGenerateRequest,
    CompetitorAliasGenerateResult,
    CompetitorCreate,
    CompetitorDetail,
    CompetitorItem,
    CompetitorSyncItem,
    CompetitorSyncResult,
    CompetitorUpdate,
)
from app.geo_generate.services.kb_tasks import find_non_terminal_task
from app.geo_generate.services.llm import (
    GenerateLlm,
    GenerateLlmError,
    GenerateLlmNotConfiguredError,
)
from app.geo_generate.services.oss_confirmation import commit_after_oss_delete
from app.geo_generate.services.prompts import (
    COMPETITOR_ALIAS_SYSTEM_PROMPT,
    build_competitor_alias_user_prompt,
)
from app.geo_generate.services.scope import require_brand
from app.geo_generate.services.task_inputs import canonical_sha256, sha256_text
from app.geo_generate.task_types import resolve_task_type
from app.geo_monitoring.models import Brand, BrandAlias
from app.geo_monitoring.repositories import brands as brand_repo
from app.geo_monitoring.services.tenant_access import (
    ensure_project_tenant_access,
    stamp_tenant_fields,
    stamp_updated_by,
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
    url: str | None,
) -> str:
    lines = [f"竞品名称：{brand_name}"]
    if aliases:
        lines.append(f"竞品别名：{','.join(aliases)}")
    if description:
        lines.append(f"竞品描述：{description}")
    if url:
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


GENERATED_ALIAS_MAX_COUNT = 8
GENERATED_ALIAS_MAX_LEN = 64

_JSON_FENCE_RE = re.compile(
    r"^```(?:json)?\s*\n?(.*?)\n?```\s*$",
    re.DOTALL | re.IGNORECASE,
)


def _strip_json_fence(text: str) -> str:
    match = _JSON_FENCE_RE.match(text)
    if match:
        return match.group(1).strip()
    return text


def parse_alias_json_list(raw: str) -> list[str]:
    text = _strip_json_fence(raw.strip())
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError("LLM alias output is not valid JSON") from exc
    if not isinstance(parsed, list):
        raise ValueError("LLM alias output root must be a JSON array")
    return [item for item in parsed if isinstance(item, str)]


def normalize_generated_aliases(*, brand_name: str, values: list[str]) -> list[str]:
    normalized_brand = brand_name.strip()
    normalized: list[str] = []
    for raw in values:
        value = raw.strip()
        if not value or "," in value:
            continue
        if value == normalized_brand:
            continue
        if len(value) > GENERATED_ALIAS_MAX_LEN:
            continue
        if value not in normalized:
            normalized.append(value)
        if len(normalized) >= GENERATED_ALIAS_MAX_COUNT:
            break
    return normalized


def generate_competitor_aliases(
    db: Session,
    *,
    project_id: int,
    payload: CompetitorAliasGenerateRequest,
    llm: GenerateLlm,
) -> CompetitorAliasGenerateResult:
    """租户校验后结束读事务，再同步调用 LLM 生成别名建议（不写库）。"""
    ensure_project_tenant_access(db, project_id)
    # 读侧校验完毕：显式结束事务后再调 LLM（对齐 AI 归纳事务外工作）
    db.commit()

    url_str = str(payload.url) if payload.url is not None else None
    try:
        raw = llm.generate_text(
            system_prompt=COMPETITOR_ALIAS_SYSTEM_PROMPT,
            user_prompt=build_competitor_alias_user_prompt(
                brand_name=payload.brand_name,
                description=payload.description,
                url=url_str,
            ),
        )
        values = parse_alias_json_list(raw)
    except GenerateLlmNotConfiguredError as exc:
        raise BusinessException(
            message="生成服务未配置", code=50340, status_code=503
        ) from exc
    except (GenerateLlmError, ValueError) as exc:
        raise BusinessException(
            message="别名生成失败", code=50341, status_code=503
        ) from exc

    aliases = normalize_generated_aliases(
        brand_name=payload.brand_name, values=values
    )
    if not aliases:
        raise BusinessException(
            message="别名生成失败", code=50341, status_code=503
        )
    return CompetitorAliasGenerateResult(aliases=aliases)


def _parse_aliases(stored: str | None) -> list[str]:
    if not stored:
        return []
    return [part for part in stored.split(",") if part]


# 竞品别名出参拆分：英文逗号存储 → list；空串视为 []。
def parse_aliases(stored: str | None) -> list[str]:
    return _parse_aliases(stored)


# 写响应/详情统一取该品牌最新竞品向量任务状态（一次批量查询防 N+1）。
def latest_task_statuses(
    db: Session, *, project_id: int, brand_ids: list[int]
) -> dict[int, str]:
    return kb_task_repo.latest_task_status_by_brand(
        db,
        project_id=project_id,
        brand_ids=brand_ids,
        task_type="competitor_vectorize",
    )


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
    url: str | None,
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


def _list_all_active_competitor_brands(db: Session, project_id: int) -> list[Brand]:
    """枚举项目下全部活动竞品 Brand，按 id 升序，禁止分页截断。"""
    return list(
        db.execute(
            select(Brand)
            .where(
                Brand.project_id == project_id,
                Brand.is_deleted.is_(False),
                Brand.brand_type == "competitor",
                Brand.status == "active",
            )
            .order_by(Brand.id.asc())
        )
        .scalars()
        .all()
    )


def _normalize_sync_aliases(values: list[str]) -> tuple[list[str], str | None]:
    """同步路径别名规范化：strip、去重；含逗号项丢弃，不抛 42212。"""
    normalized: list[str] = []
    for raw in values:
        value = raw.strip()
        if not value or "," in value:
            continue
        if value not in normalized:
            normalized.append(value)
    return normalized, ",".join(normalized) or None


def _map_description_from_monitoring(description: str | None) -> str | None:
    if description is None:
        return None
    value = description.strip()
    if not value:
        return None
    return value[:500]


def _map_url_from_official_domain(official_domain: str | None) -> str | None:
    if official_domain is None:
        return None
    value = official_domain.strip()
    if not value:
        return None
    lower = value.lower()
    if lower.startswith("http://") or lower.startswith("https://"):
        return value
    return None


def _map_from_monitoring(
    db: Session, brand: Brand
) -> tuple[list[str], str | None, str | None, str | None]:
    alias_names = list(
        db.execute(
            select(BrandAlias.alias_name)
            .where(
                BrandAlias.brand_id == brand.id,
                BrandAlias.is_deleted.is_(False),
            )
            .order_by(BrandAlias.id.asc())
        )
        .scalars()
        .all()
    )
    aliases, aliases_joined = _normalize_sync_aliases(alias_names)
    description = _map_description_from_monitoring(brand.description)
    url = _map_url_from_official_domain(brand.official_domain)
    return aliases, aliases_joined, description, url


def _to_sync_item(brand: Brand, competitor: CompetitorKb) -> CompetitorSyncItem:
    return CompetitorSyncItem(
        brand_id=brand.id,
        brand_name=brand.brand_name,
        aliases=_parse_aliases(competitor.aliases),
        description=competitor.description,
        url=competitor.url,
    )


def sync_watched_competitors(db: Session, *, project_id: int) -> CompetitorSyncResult:
    """将项目配置中的活动竞品 Brand 同步为 CompetitorKb（新建或软删复活）。"""
    ensure_project_tenant_access(db, project_id)
    brands = _list_all_active_competitor_brands(db, project_id)
    created = reactivated = skipped = 0
    items: list[CompetitorSyncItem] = []
    for brand in brands:
        kb = competitor_kb_repo.get_by_brand_id_including_deleted(db, brand.id)
        if kb is not None and not kb.is_deleted:
            skipped += 1
            continue
        if kb is None:
            aliases, aliases_joined, description, url = _map_from_monitoring(db, brand)
            kb = competitor_kb_repo.create_competitor_kb(
                db,
                project_id=project_id,
                brand_id=brand.id,
                aliases=aliases_joined,
                description=description,
                url=url,
                vector_content="",
                content_hash="0" * 64,
            )
            stamp_tenant_fields(kb)
            _apply_content_fields(
                kb,
                brand_name=brand.brand_name,
                aliases=aliases,
                aliases_joined=aliases_joined,
                description=description,
                url=url,
            )
            created += 1
            items.append(_to_sync_item(brand, kb))
        else:
            kb.is_deleted = False
            kb.deleted_at = None
            kb.project_id = project_id
            _apply_content_fields(
                kb,
                brand_name=brand.brand_name,
                aliases=[],
                aliases_joined=None,
                description=None,
                url=None,
            )
            stamp_updated_by(kb)
            db.add(kb)
            reactivated += 1
            items.append(_to_sync_item(brand, kb))
    db.commit()
    return CompetitorSyncResult(
        created_count=created,
        reactivated_count=reactivated,
        skipped_count=skipped,
        items=items,
    )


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
    task = kb_task_repo.create_task(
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
    stamp_tenant_fields(task)
    return task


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
    stamp_updated_by(competitor)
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
    if len(oss_ids) > 50:
        raise BusinessException(
            message="竞品关联活动图片数量超过 50，无法删除",
            code=422,
        )
    # 有关联图片时一次 delete_many（底层 delete-batch，≤50；上文已拦截 >50）
    if oss_ids:
        try:
            oss_deleter.delete_many(oss_ids=oss_ids)
        except Exception as exc:
            db.rollback()
            raise BusinessException(
                message="OSS 对象删除失败",
                code=50221,
                status_code=502,
            ) from exc

    stamp_updated_by(competitor)
    competitor_kb_repo.soft_delete_competitor_kb(db, competitor)
    for image in images:
        stamp_updated_by(image)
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
