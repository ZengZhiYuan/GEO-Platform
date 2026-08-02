"""答案 API。"""

from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query
from pydantic import Field
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.response import paginate, success
from app.geo_monitoring.observation_models import MAX_FACT_ID, MIN_FACT_ID
from app.geo_monitoring.schemas import AnswerRead
from app.geo_monitoring.services import answers as answer_service

router = APIRouter()

# 答案 ID：Cutover 后为 12 位 Observation ID；非法位数返回 422。
AnswerId = Annotated[int, Field(ge=MIN_FACT_ID, le=MAX_FACT_ID)]


@router.get("/runs/{run_id}/answers", summary="分页查询运行答案")
# 分页查询指定运行下的采集答案
def list_run_answers(
    run_id: int = Path(..., ge=1),
    page: int = Query(1, ge=1),
    page_size: int = Query(10, ge=1, le=100),
    db: Session = Depends(get_db),
) -> dict:
    items, total = answer_service.list_run_answers(
        db, run_id=run_id, page=page, page_size=page_size
    )
    data = [item.model_dump(mode="json") for item in items]
    return paginate(data, total=total, page=page, page_size=page_size)


@router.get("/answers", summary="批量获取答案详情")
# 按多个 ID 批量获取答案详情（含引用与品牌识别）
def list_answers_by_ids(
    answer_ids: list[AnswerId] = Query(..., min_length=1),
    db: Session = Depends(get_db),
) -> dict:
    items = answer_service.list_answer_details(db, answer_ids)
    return success(
        {"items": [item.model_dump(mode="json") for item in items]}
    )


@router.get("/answers/{answer_id}", summary="获取答案详情")
# 按 ID 获取答案详情（含引用与品牌识别）
def get_answer(
    answer_id: Annotated[int, Path(ge=MIN_FACT_ID, le=MAX_FACT_ID)],
    db: Session = Depends(get_db),
) -> dict:
    answer = answer_service.get_answer_detail(db, answer_id)
    return success(answer.model_dump(mode="json"))
