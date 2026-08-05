"""生成域作用域校验：项目租户与目标品牌寻址。"""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.core.exceptions import BusinessException
from app.geo_monitoring.models import Brand
from app.geo_monitoring.repositories import brands as brand_repo
from app.geo_monitoring.services.tenant_access import ensure_project_tenant_access


# 解析项目下的目标品牌：跨租户与不存在统一表现为 40400。
def require_target_brand(db: Session, project_id: int) -> Brand:
    ensure_project_tenant_access(db, project_id)
    brand_id = brand_repo.find_target_brand_id(db, project_id)
    brand = brand_repo.get_by_id(db, brand_id) if brand_id is not None else None
    if brand is None or brand.is_deleted or brand.status != "active":
        raise BusinessException(message="目标品牌不存在", code=40400)
    return brand


# 按项目 + 品牌类型校验归属；跨项目/类型不匹配/已删/非 active 一律 40400。
def require_brand(
    db: Session,
    project_id: int,
    brand_id: int,
    brand_type: str,
) -> Brand:
    ensure_project_tenant_access(db, project_id)
    brand = brand_repo.get_by_id(db, brand_id)
    if (
        brand is None
        or brand.is_deleted
        or brand.project_id != project_id
        or brand.brand_type != brand_type
        or brand.status != "active"
    ):
        raise BusinessException(message="品牌不存在", code=40400)
    return brand


# 图片 API 归属：项目内 target/competitor 且 active；无效/跨项目/跨租户 → 40400。
def require_kb_image_brand(db: Session, project_id: int, brand_id: int) -> Brand:
    ensure_project_tenant_access(db, project_id)
    brand = brand_repo.get_by_id(db, brand_id)
    if (
        brand is None
        or brand.is_deleted
        or brand.project_id != project_id
        or brand.brand_type not in ("target", "competitor")
        or brand.status != "active"
    ):
        raise BusinessException(message="品牌不存在", code=40400)
    return brand
