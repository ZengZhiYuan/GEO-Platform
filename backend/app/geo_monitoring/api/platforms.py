"""AI 平台 API。"""

from fastapi import APIRouter, Depends, Path, Query
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.response import paginate, success
from app.geo_monitoring.repositories import platforms as platform_repo
from app.geo_monitoring.schemas import AIPlatformOut, AIPlatformUpdate
from app.geo_monitoring.services import platforms as platform_service

router = APIRouter()


@router.get("/platforms", summary="分页查询 AI 平台")
# 分页查询 AI 平台配置列表
def list_platforms(
    page: int = Query(1, ge=1),
    page_size: int = Query(10, ge=1, le=100),
    enabled: bool | None = Query(None),
    refresh_molizhishu_models: bool = Query(False),
    db: Session = Depends(get_db),
) -> dict:
    newly_synced: set[str] = set()
    if refresh_molizhishu_models:
        newly_synced = platform_service.refresh_molizhishu_platform_catalog(db)
    items, total = platform_service.list_platforms(
        db, page=page, page_size=page_size, enabled=enabled
    )
    if newly_synced:
        item_codes = {item.platform_code for item in items}
        appended: list = []
        for platform_code in sorted(newly_synced):
            if platform_code in item_codes:
                continue
            platform = platform_repo.get_by_code(db, platform_code)
            if platform is None:
                continue
            appended.append(platform)
            item_codes.add(platform_code)
        if appended:
            items = sorted([*items, *appended], key=lambda item: item.id)
            total += len(appended)
    data = [AIPlatformOut.model_validate(item).model_dump(mode="json") for item in items]
    return paginate(data, total=total, page=page, page_size=page_size)


@router.put("/platforms/{platform_code}", summary="更新 AI 平台配置")
# 更新指定 AI 平台的配置
def update_platform(
    payload: AIPlatformUpdate,
    platform_code: str = Path(..., min_length=1, max_length=32),
    db: Session = Depends(get_db),
) -> dict:
    platform = platform_service.update_platform(db, platform_code, payload)
    return success(AIPlatformOut.model_validate(platform).model_dump(mode="json"))


@router.get("/platforms/{platform_code}", summary="获取 AI 平台配置")
# 按平台编码获取 AI 平台详情
def get_platform(
    platform_code: str = Path(..., min_length=1, max_length=32),
    db: Session = Depends(get_db),
) -> dict:
    platform = platform_service.get_platform(db, platform_code)
    return success(AIPlatformOut.model_validate(platform).model_dump(mode="json"))
