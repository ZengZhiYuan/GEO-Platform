"""品牌与品牌别名服务。"""

from enum import StrEnum

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.exceptions import BusinessException
from app.core.timezone import now_store
from app.geo_monitoring.models import Brand, BrandAlias
from app.geo_monitoring.repositories import brands as brand_repo
from app.geo_monitoring.schemas import (
    BrandAliasCreate,
    BrandAliasUpdate,
    BrandCreate,
    BrandUpdate,
)
from app.geo_monitoring.services.analytics_cache import invalidate_project_scope_cache
from app.geo_monitoring.services.project_configuration import (
    lock_project_configuration,
    roll_prompt_definition_from_current_state,
    sync_target_scope_version,
)
from app.geo_monitoring.services.projects import require_active_project
from app.geo_monitoring.services.tenant_access import ensure_project_tenant_access


def _sync_target_version_axes(db: Session, project_id: int) -> None:
    """目标品牌相关写入口统一的目标兼容版本与 Prompt 定义同步。

    调用前应已完成本事务内的全部品牌写入；提交由调用方负责。
    """
    project = lock_project_configuration(db, project_id)
    sync_target_scope_version(db, project)
    roll_prompt_definition_from_current_state(db, project)


def _brand_is_target(brand: Brand) -> bool:
    return brand.brand_type == "target"


# 提交数据库变更，唯一约束冲突时转为业务异常
def _commit_unique(db: Session, *, code: int, message: str) -> None:
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise BusinessException(message=message, code=code) from exc


# 按 ID 查询品牌，不存在则抛业务异常
def get_brand(db: Session, brand_id: int) -> Brand:
    brand = brand_repo.get_by_id(db, brand_id)
    if brand is None:
        raise BusinessException(message="品牌不存在", code=40400)
    ensure_project_tenant_access(db, brand.project_id)
    return brand


# 校验项目内尚未存在其他目标品牌
def _ensure_target_available(
    db: Session, project_id: int, *, exclude_brand_id: int | None = None
) -> None:
    if (
        brand_repo.find_target_brand_id(
            db, project_id, exclude_brand_id=exclude_brand_id
        )
        is not None
    ):
        raise BusinessException(message="每个项目只能配置一个目标品牌", code=40010)


# 分页列出项目下的品牌
def list_brands(
    db: Session,
    *,
    project_id: int,
    page: int,
    page_size: int,
    brand_name: str | None = None,
    brand_type: str | None = None,
    status: str | None = None,
) -> tuple[list[Brand], int]:
    require_active_project(db, project_id)
    return brand_repo.list_brands(
        db,
        project_id=project_id,
        page=page,
        page_size=page_size,
        brand_name=brand_name,
        brand_type=brand_type,
        status=status,
    )


# 复活同名的软删品牌（复用原 id）；不存在则新建。
# 调用方需先自行完成 active 同名校验（find_duplicate_name → 40012）。
# ``bump_generation``：竞品复活按"软删 → 恢复"递增一次生效代次；目标品牌恒为 1。
def _resurrect_or_create_brand(
    db: Session,
    *,
    project_id: int,
    brand_name: str,
    brand_type: str,
    official_domain: str | None = None,
    description: str | None = None,
    status: str | None = None,
    bump_generation: bool = False,
) -> Brand:
    soft = brand_repo.find_soft_deleted_by_name(db, project_id, brand_name)
    if soft is not None:
        soft.is_deleted = False
        soft.deleted_at = None
        soft.brand_type = brand_type
        soft.official_domain = official_domain
        soft.description = description
        # 复活语义为“重新启用”：调用方未显式指定 status 时重置为 active，
        # 避免历史 disabled 残留导致品牌被 load_molizhishu_submit_context 的
        # active 过滤排除（目标品牌缺失会让整批提交业务字段都不下发）。
        soft.status = status if status is not None else "active"
        if bump_generation:
            soft.activation_generation += 1
        return soft
    fields: dict[str, object] = {
        "project_id": project_id,
        "brand_name": brand_name,
        "brand_type": brand_type,
        "official_domain": official_domain,
        "description": description,
    }
    if status is not None:
        fields["status"] = status
    brand = Brand(**fields)  # type: ignore[arg-type]
    brand_repo.add(db, brand)
    return brand


# 创建品牌并校验名称与目标品牌唯一性
def create_brand(db: Session, project_id: int, payload: BrandCreate) -> Brand:
    require_active_project(db, project_id)
    lock_project_configuration(db, project_id)
    if payload.brand_type.value == "target":
        _ensure_target_available(db, project_id)
    if (
        brand_repo.find_duplicate_name(db, project_id, payload.brand_name)
        is not None
    ):
        raise BusinessException(message="项目内品牌名称不能重复", code=40012)

    brand = _resurrect_or_create_brand(
        db,
        project_id=project_id,
        brand_name=payload.brand_name,
        brand_type=payload.brand_type.value,
        official_domain=payload.official_domain,
        description=payload.description,
        status=payload.status.value,
        bump_generation=payload.brand_type.value == "competitor",
    )
    if brand.brand_type == "target":
        _sync_target_version_axes(db, project_id)
    _commit_unique(db, code=40012, message="项目内品牌名称不能重复")
    db.refresh(brand)
    # 品牌配置变更不在 analytics 双指纹修订范围内，必须显式失效缓存
    invalidate_project_scope_cache(project_id)
    return brand


# 更新品牌字段并校验目标品牌约束
def update_brand(db: Session, brand_id: int, payload: BrandUpdate) -> Brand:
    brand = get_brand(db, brand_id)
    lock_project_configuration(db, brand.project_id)
    old_is_target = _brand_is_target(brand)
    old_status = brand.status
    data = payload.model_dump(exclude_unset=True)
    if data.get("brand_type") == "target" or getattr(
        data.get("brand_type"), "value", None
    ) == "target":
        _ensure_target_available(db, brand.project_id, exclude_brand_id=brand.id)
    for field, value in data.items():
        setattr(brand, field, value.value if isinstance(value, StrEnum) else value)
    new_is_target = _brand_is_target(brand)
    # 竞品 disabled → active 属于"恢复"：原子递增一次生效代次
    if (
        brand.brand_type == "competitor"
        and old_status == "disabled"
        and brand.status == "active"
    ):
        brand.activation_generation += 1
    if old_is_target or new_is_target:
        _sync_target_version_axes(db, brand.project_id)
    _commit_unique(db, code=40012, message="项目内品牌名称不能重复")
    db.refresh(brand)
    # 品牌配置变更不在 analytics 双指纹修订范围内，必须显式失效缓存
    invalidate_project_scope_cache(brand.project_id)
    return brand


# 软删除品牌
def delete_brand(db: Session, brand_id: int) -> None:
    brand = get_brand(db, brand_id)
    was_target = _brand_is_target(brand)
    lock_project_configuration(db, brand.project_id)
    brand.is_deleted = True
    brand.deleted_at = now_store()
    if was_target:
        _sync_target_version_axes(db, brand.project_id)
    db.commit()
    # 品牌配置变更不在 analytics 双指纹修订范围内，必须显式失效缓存
    invalidate_project_scope_cache(brand.project_id)


# 按 ID 查询品牌别名，不存在则抛业务异常
def get_alias(db: Session, alias_id: int) -> BrandAlias:
    alias = brand_repo.get_alias_by_id(db, alias_id)
    if alias is None:
        raise BusinessException(message="品牌别名不存在", code=40400)
    brand = brand_repo.get_by_id(db, alias.brand_id)
    if brand is None:
        raise BusinessException(message="品牌别名不存在", code=40400)
    ensure_project_tenant_access(db, brand.project_id)
    return alias


# 分页列出品牌下的别名
def list_aliases(
    db: Session, *, brand_id: int, page: int, page_size: int
) -> tuple[list[BrandAlias], int]:
    get_brand(db, brand_id)
    return brand_repo.list_aliases(
        db, brand_id=brand_id, page=page, page_size=page_size
    )


# 创建品牌别名并校验同品牌内不重复
def create_alias(
    db: Session, brand_id: int, payload: BrandAliasCreate
) -> BrandAlias:
    brand = get_brand(db, brand_id)
    lock_project_configuration(db, brand.project_id)
    if (
        brand_repo.find_duplicate_alias(db, brand_id, payload.alias_name)
        is not None
    ):
        raise BusinessException(message="品牌内别名不能重复", code=40011)
    alias = BrandAlias(
        brand_id=brand_id,
        **{
            key: value.value if isinstance(value, StrEnum) else value
            for key, value in payload.model_dump().items()
        },
    )
    brand_repo.add_alias(db, alias)
    if _brand_is_target(brand):
        _sync_target_version_axes(db, brand.project_id)
    _commit_unique(db, code=40011, message="品牌内别名不能重复")
    db.refresh(alias)
    # 品牌配置变更不在 analytics 双指纹修订范围内，必须显式失效缓存
    invalidate_project_scope_cache(brand.project_id)
    return alias


# 更新品牌别名字段
def update_alias(
    db: Session, alias_id: int, payload: BrandAliasUpdate
) -> BrandAlias:
    alias = get_alias(db, alias_id)
    brand = get_brand(db, alias.brand_id)
    lock_project_configuration(db, brand.project_id)
    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(alias, field, value.value if isinstance(value, StrEnum) else value)
    if _brand_is_target(brand):
        _sync_target_version_axes(db, brand.project_id)
    _commit_unique(db, code=40011, message="品牌内别名不能重复")
    db.refresh(alias)
    # 品牌配置变更不在 analytics 双指纹修订范围内，必须显式失效缓存
    invalidate_project_scope_cache(brand.project_id)
    return alias


# 软删除品牌别名
def delete_alias(db: Session, alias_id: int) -> None:
    alias = get_alias(db, alias_id)
    brand = get_brand(db, alias.brand_id)
    lock_project_configuration(db, brand.project_id)
    alias.is_deleted = True
    alias.deleted_at = now_store()
    if _brand_is_target(brand):
        _sync_target_version_axes(db, brand.project_id)
    db.commit()
    # 品牌配置变更不在 analytics 双指纹修订范围内，必须显式失效缓存
    invalidate_project_scope_cache(brand.project_id)
