"""监测报告 API。"""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, Path, Query
from fastapi.responses import HTMLResponse, Response
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.database import get_db
from app.core.exceptions import BusinessException
from app.core.response import paginate, success
from app.core.timezone import format_utc_datetime, require_utc_datetime
from app.geo_monitoring.reports.competitive_periodic_context import (
    build_competitive_periodic_context,
)
from app.geo_monitoring.reports.competitive_periodic_renderer import (
    render_competitive_html,
)
from app.geo_monitoring.reports.html_renderer import render_structured_html
from app.geo_monitoring.reports.periodic_service import (
    PeriodicReportTriggerRequest as PeriodicReportServiceRequest,
    trigger_periodic_report_for_project,
)
from app.geo_monitoring.reports.renderer import build_report_context
from app.geo_monitoring.reports.storage import (
    GeoReport,
    ReportStorage,
    create_run_reports,
    delete_report,
    get_report,
    list_project_reports,
    list_run_reports,
    read_report_bytes,
)
from app.geo_monitoring.reports.template_builder import build_structured_report
from app.geo_monitoring.reports.template_registry import (
    COMPETITIVE_PERIODIC_V2,
    STRUCTURED,
    preferred_periodic_format,
    validate_template_for_report,
)
from app.geo_monitoring.models import MonitorRun
from app.geo_monitoring.services.runs import get_run
from app.geo_monitoring.services.tenant_access import ensure_project_tenant_access
from app.worker.actors.report import generate_report_task

router = APIRouter()

_CONTENT_TYPES = {
    "md": "text/markdown; charset=utf-8",
    "html": "text/html; charset=utf-8",
    "pdf": "application/pdf",
}

# 二期周期报告预览的响应头契约（设计 §9）：报告为完全自包含 HTML，第 1.2 章图表
# 依赖内联 <script> 与内联样式，因此必须显式放行 inline script/style；同时禁止一切
# 外部加载与网络能力（禁网环境打开下载文件仍可交互）。
_PERIODIC_PREVIEW_CSP = (
    "default-src 'none'; img-src data:; style-src 'unsafe-inline'; "
    "script-src 'unsafe-inline'; connect-src 'none'; font-src 'none'; "
    "base-uri 'none'; form-action 'none'; frame-ancestors 'self'"
)
_PERIODIC_PREVIEW_HEADERS = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": _PERIODIC_PREVIEW_CSP,
}

# Content-Disposition 安全编码：file_name 可能是纯中文（全部二期周期报告名与历史
# 「（第 N 版）」PDF 名），也可能来自历史脏数据（含 CR/LF 等控制字符）。Starlette
# 以 latin-1 写响应头：直接内插非 ASCII 会抛 UnicodeEncodeError（中文报告下载全部
# 失败），内插 CR/LF 则会注入响应头。ASCII 参数只保留可打印 ASCII 并剔除引号、
# 分隔符与控制字符；真实名以 RFC 5987/6266 的 filename*=UTF-8'' 百分号编码携带。
_DISPOSITION_UNSAFE_CHARS = frozenset({'"', "'", "\\", "/", ";", ","})
_DISPOSITION_FALLBACK_STEM = "report"


# 生成 ASCII 回退文件名：优先使用名称中保留下来的可打印 ASCII，纯非 ASCII 名称
# （如纯中文）回退为 report + 原扩展名；任何输入都返回非空可打印 ASCII。
def _ascii_file_name(name: str) -> str:
    cleaned = "".join(
        char
        for char in name
        if char.isascii()
        and char.isprintable()
        and char not in _DISPOSITION_UNSAFE_CHARS
    ).strip()
    if cleaned and not cleaned.startswith("."):
        return cleaned
    suffix = name.rsplit(".", 1)[-1] if "." in name else ""
    safe_suffix = "".join(char for char in suffix if char.isascii() and char.isalnum())
    if safe_suffix:
        return f"{_DISPOSITION_FALLBACK_STEM}.{safe_suffix}"
    return _DISPOSITION_FALLBACK_STEM


# 构造安全的 Content-Disposition：ASCII filename 参数 + RFC 5987/6266 filename*
# 参数（真实文件名 UTF-8 百分号编码）。对任何异常名称都不抛异常，也不输出 CR/LF：
# quote 使用 errors="replace"，孤立代理项等无法按 UTF-8 编码的码点会被替换而不是
# 抛 UnicodeEncodeError（否则会重演本任务修复的「下载 500」失效类别）。
def _attachment_disposition(file_name: str | None) -> str:
    name = f"{file_name or ''}".strip() or _DISPOSITION_FALLBACK_STEM
    return (
        f'attachment; filename="{_ascii_file_name(name)}"; '
        f"filename*=UTF-8''{quote(name, safe='', errors='replace')}"
    )


class ReportCreateRequest(BaseModel):
    formats: list[str] = Field(default_factory=lambda: ["md", "html"])


class PeriodicReportCreateRequest(BaseModel):
    report_type: str
    period_start: datetime
    period_end: datetime
    enqueue: bool = True
    template_code: str = STRUCTURED
    prompt_ids: list[int] | None = None
    # 显式强制再生：为最新已完成合格报告创建下一代版本（默认关闭，保持幂等）
    force_regenerate: bool = False

    @field_validator("period_start", "period_end")
    @classmethod
    def _validate_utc_period_boundary(cls, value: datetime) -> datetime:
        return require_utc_datetime(value)


class PeriodicReportPreviewRequest(BaseModel):
    """二期周期报告预览：无副作用（不建记录、不投递、不上传 OSS、不调用 LLM）。"""

    report_type: str
    period_start: datetime
    period_end: datetime
    template_code: str = STRUCTURED

    @field_validator("period_start", "period_end")
    @classmethod
    def _validate_utc_period_boundary(cls, value: datetime) -> datetime:
        return require_utc_datetime(value)


# 将报告 ORM 行序列化为 API 响应字段。
# 版本字段（generation_no / supersedes_report_id / is_latest）集中在此维护，
# 确保单项、创建与列表响应不会各自漂移；LLM 内部审计字段继续排除。
def _report_payload(report: GeoReport) -> dict:
    return {
        "id": report.id,
        "project_id": report.project_id,
        "run_id": report.run_id,
        "report_type": report.report_type,
        "template_code": report.template_code,
        "data_completeness": report.data_completeness,
        "data_scope_snapshot": report.data_scope_snapshot,
        "period_start": format_utc_datetime(report.period_start) if report.period_start else None,
        "period_end": format_utc_datetime(report.period_end) if report.period_end else None,
        "oss_id": report.oss_id,
        "status": report.status,
        "format": report.format,
        "file_name": report.file_name,
        "relative_storage_path": report.relative_storage_path,
        "file_size": report.file_size,
        "checksum": report.checksum,
        "error_message": report.error_message,
        "completed_at": format_utc_datetime(report.completed_at) if report.completed_at else None,
        "created_at": format_utc_datetime(report.created_at),
        "updated_at": format_utc_datetime(report.updated_at),
        # 强制再生版本链：generation_no（默认 1）、直接前驱 ID（第一代为 null）、
        # is_latest 由调用方通过 ORM 瞬时标记提供（列表查询附带计算；单条为 null）
        "generation_no": report.generation_no,
        "supersedes_report_id": report.supersedes_report_id,
        "is_latest": getattr(report, "_is_latest", None),
    }


# 判断报告行是否为其逻辑周期内 generation_no 最大（创建响应 is_latest 用）。
# 逻辑键与报告中心一致：project_id + report_type + period_start + period_end +
# template_code；format 不参与（历史 PDF 与新 HTML 属于同一版本链，历史 PDF 行
# 在新 HTML 版本存在时不得被判为 latest）。
def _is_latest_report(db: Session, report: GeoReport | None) -> bool:
    if report is None:
        return False
    latest = db.execute(
        select(func.max(GeoReport.generation_no)).where(
            GeoReport.project_id == report.project_id,
            GeoReport.report_type == report.report_type,
            GeoReport.period_start == report.period_start,
            GeoReport.period_end == report.period_end,
            GeoReport.template_code == report.template_code,
            GeoReport.is_deleted.is_(False),
        )
    ).scalar()
    return latest == report.generation_no


# 基于配置创建报告文件存储实例
def _storage() -> ReportStorage:
    return ReportStorage(get_settings().REPORT_STORAGE_DIR)


def _mark_report_enqueue_failed(
    db: Session,
    reports: list[GeoReport],
    *,
    failed_from_index: int,
    exc: Exception,
) -> None:
    message = f"报告生成任务入队失败：{exc}"
    failed_reports = reports[failed_from_index:]
    for report in failed_reports:
        report.status = "failed"
        report.error_message = message
    if failed_reports:
        run = db.get(MonitorRun, failed_reports[0].run_id)
        if run is not None:
            run.report_status = "failed"
    db.commit()


@router.post("/runs/{run_id}/reports", summary="创建监测报告生成任务")
# 为运行创建报告记录并交由报告 worker 异步生成文件内容
def create_run_report(
    payload: ReportCreateRequest,
    run_id: int = Path(..., ge=1),
    db: Session = Depends(get_db),
) -> dict:
    reports = create_run_reports(db, run_id, formats=payload.formats)
    for index, report in enumerate(reports):
        try:
            generate_report_task.send(report.id)
        except Exception as exc:
            _mark_report_enqueue_failed(
                db,
                reports,
                failed_from_index=index,
                exc=exc,
            )
            raise
    return success(
        {"run_id": run_id, "reports": [_report_payload(item) for item in reports]}
    )


@router.get("/runs/{run_id}/reports/preview", summary="预览结构化 HTML 报告")
# 预览运行的结构化 HTML 报告，复用 run 权限与分析完成校验
def preview_run_report(
    run_id: int = Path(..., ge=1),
    template: str = Query("structured", description="预览模板，第一阶段仅支持 structured"),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    settings = get_settings()
    if not settings.REPORT_PREVIEW_ENABLED:
        raise BusinessException(message="报告预览已关闭", code=40320, status_code=403)
    if template != "structured":
        raise BusinessException(
            message=f"不支持的预览模板: {template}", code=40060, status_code=400
        )
    # 复用 run 查询：包含存在性校验与租户权限校验
    run = get_run(db, run_id)
    if run.analysis_status not in {"completed", "partial_success"}:
        raise BusinessException(
            message="分析尚未完成，暂不可预览报告",
            code=40920,
            status_code=409,
        )
    # 预览、HTML 导出、PDF 下载共用同一份 ReportDocument
    context = build_report_context(db, run_id)
    document = build_structured_report(context)
    html = render_structured_html(document)
    return HTMLResponse(content=html, headers={"Cache-Control": "no-store"})


@router.get("/runs/{run_id}/reports", summary="分页查询运行报告")
# 分页查询指定运行下的报告列表
def list_reports_for_run(
    run_id: int = Path(..., ge=1),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db),
) -> dict:
    items, total = list_run_reports(db, run_id, page=page, page_size=page_size)
    data = [_report_payload(item) for item in items]
    return paginate(data, total=total, page=page, page_size=page_size)


@router.post(
    "/projects/{project_id}/reports/periodic",
    summary="手动触发项目周期报告生成",
)
def create_periodic_report_for_project(
    payload: PeriodicReportCreateRequest,
    project_id: int = Path(..., ge=1),
    db: Session = Depends(get_db),
) -> dict:
    ensure_project_tenant_access(db, project_id)
    result = trigger_periodic_report_for_project(
        db,
        project_id,
        PeriodicReportServiceRequest(
            report_type=payload.report_type,
            period_start=payload.period_start,
            period_end=payload.period_end,
            enqueue=payload.enqueue,
            template_code=payload.template_code,
            prompt_ids=(
                tuple(payload.prompt_ids) if payload.prompt_ids else None
            ),
            force_regenerate=payload.force_regenerate,
        ),
        dispatch_report=generate_report_task.send,
    )
    report = result.report
    if report is not None:
        report._is_latest = _is_latest_report(db, report)  # noqa: SLF001
    return success(
        {
            "project_id": project_id,
            "action": result.action,
            "enqueue_failed": result.enqueue_failed,
            "error_message": result.error_message,
            # 强制再生创建新版本时指向直接来源报告；无前驱时为 null
            "source_report_id": result.source_report_id,
            "report": _report_payload(report) if report is not None else None,
        }
    )


@router.get("/projects/{project_id}/reports", summary="分页查询项目报告中心")
# 项目级报告中心：支持 report_type/template_code/status/周期相交/报告名称模糊筛选与租户隔离。
# status 默认 completed，避免报告中心混入 pending/generating/failed。
def list_reports_for_project(
    project_id: int = Path(..., ge=1),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    report_type: str | None = Query(None),
    template_code: str | None = Query(None, description="报告模板代码筛选"),
    status: str = Query("completed", description="报告状态；默认 completed"),
    start_at: datetime | None = Query(None),
    end_at: datetime | None = Query(None),
    keyword: str | None = Query(None, max_length=200, description="按报告名称 file_name 模糊搜索"),
    version_scope: Literal["all", "latest"] = Query(
        "all", description="all=全部版本；latest=每个逻辑周期只返回 generation_no 最大的未删除版本"
    ),
    db: Session = Depends(get_db),
) -> dict:
    ensure_project_tenant_access(db, project_id)
    items, total = list_project_reports(
        db,
        project_id,
        page=page,
        page_size=page_size,
        report_type=report_type,
        template_code=template_code,
        status=status,
        start_at=start_at,
        end_at=end_at,
        keyword=keyword,
        version_scope=version_scope,
    )
    data = [_report_payload(item) for item in items]
    return paginate(data, total=total, page=page, page_size=page_size)


@router.post(
    "/projects/{project_id}/reports/periodic/preview",
    summary="预览二期竞争周期报告 HTML（无副作用）",
)
# 预览周期报告：只构建 context 并渲染 HTML，不创建 GeoReport、不投递 Worker、
# 不上传 OSS、不调用 LLM。现有单 Run preview 端点保持不变。
def preview_periodic_report_for_project(
    payload: PeriodicReportPreviewRequest,
    project_id: int = Path(..., ge=1),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    settings = get_settings()
    if not settings.REPORT_PREVIEW_ENABLED:
        raise BusinessException(message="报告预览已关闭", code=40320, status_code=403)
    ensure_project_tenant_access(db, project_id)
    # 预览按模板首选格式校验（competitive_periodic_v2 → html）；禁止在 API 内硬编码
    # 产物格式，模板与格式的合法组合只在 template_registry 中定义
    validate_template_for_report(
        payload.template_code,
        payload.report_type,
        preferred_periodic_format(payload.template_code),
    )
    if payload.template_code != COMPETITIVE_PERIODIC_V2:
        # 一期周期预览暂不提供：单 Run 预览保持 template=structured 既有行为
        raise BusinessException(
            message="周期预览当前仅支持 competitive_periodic_v2 模板",
            code=40060,
            status_code=400,
        )
    # 与创建接口一致的校验：预览也必须为对应类型的自然周/月/季边界
    from app.geo_monitoring.reports.period import is_natural_period

    if not is_natural_period(
        payload.report_type, payload.period_start, payload.period_end
    ):
        raise BusinessException(message="非法自然周期边界", code=40060, status_code=400)
    context = build_competitive_periodic_context(
        db,
        project_id,
        payload.report_type,
        payload.period_start,
        payload.period_end,
    )
    # 实时预览：只读最新已确认运营材料，构建确定性事实与展示模型；
    # 不创建报告、不写快照、不投递 Worker、不调用 LLM。
    if payload.report_type == "weekly":
        from types import SimpleNamespace

        from app.geo_monitoring.reports.weekly_operations_facts import (
            build_weekly_operations_facts,
            freeze_weekly_operations_scope,
        )
        from app.geo_monitoring.reports.weekly_operations_narrative import (
            build_weekly_operations_sections,
        )
        from app.geo_monitoring.services.weekly_report_inputs import (
            get_latest_weekly_report_input,
        )

        input_row = get_latest_weekly_report_input(
            db, project_id, payload.period_start, payload.period_end
        )
        if input_row is not None:
            preview_report = SimpleNamespace(
                id=None,
                project_id=project_id,
                report_type=payload.report_type,
                template_code=payload.template_code,
                period_start=payload.period_start,
                period_end=payload.period_end,
                generation_no=1,
                data_scope_snapshot=None,
            )
            frozen_scope = freeze_weekly_operations_scope(
                db, preview_report, input_row
            )
            facts = build_weekly_operations_facts(
                db, preview_report, frozen_scope, context
            )
            context["weekly_operations_sections"] = (
                build_weekly_operations_sections(facts, is_preview=True)
            )
    html = render_competitive_html(context)
    # 交互 HTML 预览的完整加固响应头；单 Run structured 预览保持原状（设计非目标）
    return HTMLResponse(content=html, headers=dict(_PERIODIC_PREVIEW_HEADERS))


@router.get("/reports/{report_id}", summary="获取报告状态与元数据")
# 按 ID 获取报告状态与元数据
def get_report_detail(
    report_id: int = Path(..., ge=1),
    db: Session = Depends(get_db),
) -> dict:
    report = get_report(db, report_id)
    return success(_report_payload(report))


@router.get("/reports/{report_id}/download", summary="按报告 ID 下载文件")
# 下载报告文件二进制内容：媒体类型只由持久化的 report.format 决定（不信任查询参数、
# 文件名或磁盘扩展名）；HTML 强制 attachment，用户下载后本地打开即可交互，
# 不新增任何绕过对象存储鉴权的公开 URL。
def download_report(
    report_id: int = Path(..., ge=1),
    db: Session = Depends(get_db),
) -> Response:
    report = get_report(db, report_id)
    content = read_report_bytes(report, storage=_storage())
    media_type = _CONTENT_TYPES.get(report.format, "application/octet-stream")
    return Response(
        content=content,
        media_type=media_type,
        headers={
            "Content-Disposition": _attachment_disposition(report.file_name),
        },
    )


@router.delete("/reports/{report_id}", summary="删除报告")
# 删除报告记录及对应存储文件
def remove_report(
    report_id: int = Path(..., ge=1),
    db: Session = Depends(get_db),
) -> dict:
    report = delete_report(db, report_id, storage=_storage())
    return success(_report_payload(report))
