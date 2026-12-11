"""周报运营复盘输入 API：读取最新/指定修订，确认并追加修订。

GET 使用项目访问权限（租户隔离）；POST 在此基础上额外要求「运营确认权限」：
``WEEKLY_OPERATIONS_CONFIRM_ENABLED`` 必须显式开启，鉴权启用时操作者还必须在
``WEEKLY_OPERATIONS_CONFIRM_ACTOR_IDS`` 白名单内。两层校验分别返回 404 / 403，
不把项目存在性泄露给无项目访问权限的调用方。
"""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, Path, Query, Request
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.database import get_db
from app.core.exceptions import BusinessException
from app.core.response import success
from app.core.security import get_current_auth
from app.core.timezone import require_utc_datetime
from app.geo_monitoring.services.tenant_access import ensure_project_tenant_access
from app.geo_monitoring.services.weekly_report_inputs import (
    append_weekly_report_input,
    can_generate_from_input,
    get_weekly_report_input,
)
from app.geo_monitoring.weekly_report_input_models import (
    WEEKLY_REPORT_INPUT_MAX_BODY_BYTES,
)
from app.geo_monitoring.weekly_report_input_schemas import (
    WeeklyReportInputSubmit,
    weekly_report_input_payload,
)

router = APIRouter()

_BODY_TOO_LARGE_CODE = 41301
_CONFIRM_FORBIDDEN_CODE = 40305


def _invalid(message: str, *, data=None) -> BusinessException:
    return BusinessException(message=message, code=40066, data=data)


def _utc_boundary(value: datetime, field: str) -> datetime:
    try:
        return require_utc_datetime(value)
    except ValueError:
        raise _invalid(f"{field} 必须使用 UTC 偏移（Z 或 +00:00）", data={"field": field})


def _ensure_confirm_permission() -> None:
    settings = get_settings()
    if not settings.WEEKLY_OPERATIONS_CONFIRM_ENABLED:
        raise BusinessException(
            message="周报运营材料确认入口未开启",
            code=_CONFIRM_FORBIDDEN_CODE,
            status_code=403,
        )
    auth = get_current_auth()
    if not auth.enabled:
        return
    allowed = settings.weekly_operations_confirm_actor_ids
    if not allowed or auth.actor_id not in allowed:
        raise BusinessException(
            message="无周报运营材料确认权限",
            code=_CONFIRM_FORBIDDEN_CODE,
            status_code=403,
        )


async def _read_limited_body(request: Request) -> bytes:
    """按实际字节计数限制请求体，覆盖无 Content-Length 的分块请求。"""
    declared = request.headers.get("content-length")
    if declared:
        try:
            if int(declared) > WEEKLY_REPORT_INPUT_MAX_BODY_BYTES:
                raise _body_too_large()
        except ValueError:
            raise _invalid("Content-Length 非法")
    body = await request.body()
    if len(body) > WEEKLY_REPORT_INPUT_MAX_BODY_BYTES:
        raise _body_too_large()
    if not body:
        raise _invalid("请求体不能为空")
    return body


def _body_too_large() -> BusinessException:
    return BusinessException(
        message="周报运营输入超过 1 MiB 上限",
        code=_BODY_TOO_LARGE_CODE,
        status_code=413,
    )


@router.get(
    "/projects/{project_id}/reports/weekly-inputs",
    summary="查询周报运营复盘输入（默认最新修订）",
)
def read_weekly_report_input(
    project_id: int = Path(..., ge=1),
    period_start: datetime = Query(...),
    period_end: datetime = Query(...),
    revision_no: int | None = Query(None, ge=1),
    db: Session = Depends(get_db),
) -> dict:
    start = _utc_boundary(period_start, "period_start")
    end = _utc_boundary(period_end, "period_end")
    row = get_weekly_report_input(db, project_id, start, end, revision_no)
    if row is None:
        raise BusinessException(
            message="周报运营输入不存在",
            code=40421,
            status_code=404,
        )
    return success(
        weekly_report_input_payload(
            row, can_generate=can_generate_from_input(row)
        )
    )


@router.post(
    "/projects/{project_id}/reports/weekly-inputs",
    summary="确认并追加周报运营复盘输入修订",
)
async def create_weekly_report_input(
    request: Request,
    project_id: int = Path(..., ge=1),
    db: Session = Depends(get_db),
) -> dict:
    # 1) 项目访问权限（租户隔离）：无权限统一 404，不泄露项目存在性
    ensure_project_tenant_access(db, project_id)
    # 2) 运营确认权限：与项目访问分离；未开启或操作者不在白名单返回 403
    _ensure_confirm_permission()
    body = await _read_limited_body(request)
    try:
        submit = WeeklyReportInputSubmit.model_validate_json(body)
    except ValidationError as exc:
        raise _invalid(
            "周报运营输入参数校验失败",
            data={
                "errors": [
                    {"loc": list(error.get("loc", ())), "type": error.get("type")}
                    for error in exc.errors()
                ]
            },
        )
    row = append_weekly_report_input(db, project_id, submit)
    return success(
        weekly_report_input_payload(
            row, can_generate=can_generate_from_input(row)
        )
    )
