"""品牌情绪分析 API。"""

from datetime import datetime

from fastapi import APIRouter, Depends, Path, Query
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.database import get_db
from app.core.exceptions import BusinessException
from app.core.response import success
from app.geo_monitoring.schemas import SentimentPresenceSampleRead
from app.geo_monitoring.services import brand_sentiment as brand_sentiment_service

router = APIRouter(prefix="/brand-sentiment", tags=["品牌情绪分析"])


def require_sentiment_source_enabled() -> None:
    """第一期来源能力默认关闭；关闭时新路由按 40400 隐藏。"""
    if not get_settings().SENTIMENT_SOURCE_ENABLED:
        raise BusinessException("评价词来源功能未启用", code=40400)
def _validated_presence_sample(payload: dict | None) -> dict | None:
    """在 API 边界按 Pydantic schema 校验 presence 样本对象。"""
    if payload is None:
        return None
    return SentimentPresenceSampleRead.model_validate(payload).model_dump(
        mode="json"
    )


@router.get("/filters", summary="品牌情绪分析筛选项")
def get_brand_sentiment_filters(
    project_id: int = Query(..., ge=1),
    db: Session = Depends(get_db),
) -> dict:
    data = brand_sentiment_service.get_brand_sentiment_filters(db, project_id)
    return success(data)


@router.get("/overview", summary="品牌导向情感六类结果分布")
def get_brand_sentiment_overview(
    project_id: int = Query(..., ge=1),
    run_id: int | None = Query(None, ge=1),
    start_at: datetime | None = Query(None),
    end_at: datetime | None = Query(None),
    platform_codes: list[str] | None = Query(None),
    prompt_ids: list[int] | None = Query(None),
    db: Session = Depends(get_db),
) -> dict:
    data = brand_sentiment_service.get_brand_sentiment_overview(
        db,
        project_id=project_id,
        run_id=run_id,
        start_at=start_at,
        end_at=end_at,
        platform_codes=platform_codes,
        prompt_ids=prompt_ids,
    )
    data["presence_sample"] = _validated_presence_sample(
        data.get("presence_sample")
    )
    return success(data)


@router.get("/trend", summary="品牌正负向情绪占比趋势")
def get_brand_sentiment_trend(
    project_id: int = Query(..., ge=1),
    start_at: datetime | None = Query(None),
    end_at: datetime | None = Query(None),
    platform_codes: list[str] | None = Query(None),
    prompt_ids: list[int] | None = Query(None),
    run_id: int | None = Query(None, ge=1),
    db: Session = Depends(get_db),
) -> dict:
    data = brand_sentiment_service.get_brand_sentiment_trend(
        db,
        project_id=project_id,
        start_at=start_at,
        end_at=end_at,
        platform_codes=platform_codes,
        prompt_ids=prompt_ids,
        run_id=run_id,
    )
    for item in data["items"]:
        item["presence_sample"] = _validated_presence_sample(
            item.get("presence_sample")
        )
    return success(data)


@router.get("/phrases", summary="品牌情绪词云数据")
def list_brand_sentiment_phrases(
    project_id: int = Query(..., ge=1),
    start_at: datetime | None = Query(None),
    end_at: datetime | None = Query(None),
    platform_codes: list[str] | None = Query(None),
    prompt_ids: list[int] | None = Query(None),
    sentiment: str | None = Query(None),
    keyword: str | None = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    run_id: int | None = Query(None, ge=1),
    db: Session = Depends(get_db),
) -> dict:
    data = brand_sentiment_service.list_brand_sentiment_phrases(
        db,
        project_id=project_id,
        start_at=start_at,
        end_at=end_at,
        platform_codes=platform_codes,
        prompt_ids=prompt_ids,
        sentiment=sentiment,
        keyword=keyword,
        page=page,
        page_size=page_size,
        run_id=run_id,
    )
    return success(
        {
            "items": data["items"],
            "total": data["total"],
            "page": data["page"],
            "page_size": data["page_size"],
            "data_scope": data.get("data_scope"),
        }
    )


@router.get(
    "/phrases/{normalized_phrase}/answers",
    summary="评价词对应的原始 AI 问答记录",
)
def list_brand_sentiment_phrase_answers(
    normalized_phrase: str = Path(..., min_length=1),
    project_id: int = Query(..., ge=1),
    start_at: datetime | None = Query(None),
    end_at: datetime | None = Query(None),
    platform_codes: list[str] | None = Query(None),
    prompt_ids: list[int] | None = Query(None),
    prompt_type: str | None = Query(None),
    sentiment: str | None = Query(None),
    keyword: str | None = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    run_id: int | None = Query(None, ge=1),
    db: Session = Depends(get_db),
) -> dict:
    data = brand_sentiment_service.list_brand_sentiment_phrase_answers(
        db,
        project_id=project_id,
        normalized_phrase=normalized_phrase,
        start_at=start_at,
        end_at=end_at,
        platform_codes=platform_codes,
        prompt_ids=prompt_ids,
        prompt_type=prompt_type,
        sentiment=sentiment,
        keyword=keyword,
        page=page,
        page_size=page_size,
        run_id=run_id,
    )
    return success(
        {
            "items": data["items"],
            "total": data["total"],
            "page": data["page"],
            "page_size": data["page_size"],
            "data_scope": data.get("data_scope"),
        }
    )


@router.get(
    "/phrases/{normalized_phrase}/sources",
    summary="评价词已确认来源列表（按 URL 去重）",
    dependencies=[Depends(require_sentiment_source_enabled)],
)
def list_brand_sentiment_phrase_sources(
    normalized_phrase: str = Path(..., min_length=1),
    project_id: int = Query(..., ge=1),
    start_at: datetime | None = Query(None),
    end_at: datetime | None = Query(None),
    platform_codes: list[str] | None = Query(None),
    prompt_ids: list[int] | None = Query(None),
    prompt_type: str | None = Query(None),
    sentiment: str | None = Query(None),
    keyword: str | None = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    run_id: int | None = Query(None, ge=1),
    db: Session = Depends(get_db),
) -> dict:
    data = brand_sentiment_service.list_brand_sentiment_phrase_sources(
        db,
        project_id=project_id,
        normalized_phrase=normalized_phrase,
        start_at=start_at,
        end_at=end_at,
        platform_codes=platform_codes,
        prompt_ids=prompt_ids,
        prompt_type=prompt_type,
        sentiment=sentiment,
        keyword=keyword,
        page=page,
        page_size=page_size,
        run_id=run_id,
    )
    return success(data)


@router.get(
    "/phrases/{normalized_phrase}/sources/summary",
    summary="评价词来源与解析覆盖摘要",
    dependencies=[Depends(require_sentiment_source_enabled)],
)
def get_brand_sentiment_phrase_source_summary(
    normalized_phrase: str = Path(..., min_length=1),
    project_id: int = Query(..., ge=1),
    start_at: datetime | None = Query(None),
    end_at: datetime | None = Query(None),
    platform_codes: list[str] | None = Query(None),
    prompt_ids: list[int] | None = Query(None),
    prompt_type: str | None = Query(None),
    sentiment: str | None = Query(None),
    keyword: str | None = Query(None),
    run_id: int | None = Query(None, ge=1),
    db: Session = Depends(get_db),
) -> dict:
    data = brand_sentiment_service.get_brand_sentiment_phrase_source_summary(
        db,
        project_id=project_id,
        normalized_phrase=normalized_phrase,
        start_at=start_at,
        end_at=end_at,
        platform_codes=platform_codes,
        prompt_ids=prompt_ids,
        prompt_type=prompt_type,
        sentiment=sentiment,
        keyword=keyword,
        run_id=run_id,
    )
    return success(data)
