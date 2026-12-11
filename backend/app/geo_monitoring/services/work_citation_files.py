"""作品引用追踪的 XLS/XLSX 导入、模板与导出。"""

from __future__ import annotations

from datetime import datetime
from io import BytesIO
from pathlib import Path
import struct
from zipfile import BadZipFile, ZipFile
from zoneinfo import ZoneInfo

import openpyxl
import xlrd
from xlrd.compdoc import CompDoc, CompDocError
from openpyxl.styles import Alignment, Font, PatternFill
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.exceptions import BusinessException
from app.core.timezone import now_store
from app.geo_monitoring.work_citation_schemas import (
    TrackedWorkImportRow,
    parse_published_at_text,
)
from app.geo_monitoring.services import work_citation_tracking as tracking
from app.geo_monitoring.services.exports import format_export_datetime


XLS_SIGNATURE = bytes.fromhex("D0CF11E0A1B11AE1")
XLSX_SIGNATURE = b"PK"
REQUIRED_IMPORT_HEADERS = ("文章链接", "文章标题")
OPTIONAL_IMPORT_HEADERS = ("发稿时间", "作者")
IMPORT_HEADERS = REQUIRED_IMPORT_HEADERS + OPTIONAL_IMPORT_HEADERS
IMPORT_TEMPLATE_DIR = Path(__file__).resolve().parent.parent / "assets"
MAX_XLSX_ARCHIVE_MEMBERS = 200
MAX_XLSX_COMPRESSION_RATIO = 100
PUBLISHED_AT_SOURCE_LABELS = {
    "json_ld": "JSON-LD",
    "open_graph": "Open Graph",
    "html_meta": "HTML Meta",
    "article_record": "文章记录",
}


def _import_error(
    message: str,
    *,
    reason: str,
    row_no: int | None = None,
    field: str = "file",
) -> BusinessException:
    if row_no is not None:
        message = f"第 {row_no} 行：{message}"
    error = {"field": field, "reason": reason, "message": message}
    if row_no is not None:
        error["row_no"] = row_no
    return BusinessException(
        "作品导入校验失败",
        code=42215,
        data={"errors": [error]},
    )


def _text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value)).strip()
    return str(value).strip()


def _validate_table(rows: list[list[object]]) -> list[TrackedWorkImportRow]:
    if not rows:
        raise _import_error("未找到非空数据工作表", reason="invalid_header")
    headers = [_text(value) for value in rows[0]]
    nonempty_headers = [value for value in headers if value]
    if not set(REQUIRED_IMPORT_HEADERS) <= set(nonempty_headers) or any(
        value not in IMPORT_HEADERS for value in nonempty_headers
    ):
        raise _import_error(
            "表头必须包含：文章链接、文章标题；可选：发稿时间、作者",
            reason="invalid_header",
        )
    if len(set(nonempty_headers)) != len(nonempty_headers):
        raise _import_error("表头不能重复", reason="invalid_header")
    header_index = {
        name: headers.index(name) for name in IMPORT_HEADERS if name in nonempty_headers
    }
    allowed_columns = set(header_index.values())

    def _column(name: str) -> str:
        index = header_index.get(name)
        if index is None or index >= len(values):
            return ""
        return values[index]

    settings = get_settings()
    items: list[TrackedWorkImportRow] = []
    for row_no, row in enumerate(rows[1:], start=2):
        values = [_text(value) for value in row]
        if not any(values):
            continue
        if any(
            value for index, value in enumerate(values) if index not in allowed_columns
        ):
            raise _import_error(
                "不允许表头之外的业务列",
                reason="unexpected_column_data",
                row_no=row_no,
            )
        url = _column("文章链接")
        title = _column("文章标题")
        if not url:
            raise _import_error(
                "文章链接不能为空", reason="required_url", row_no=row_no, field="url"
            )
        # 标题非空与字符数校验延后到导入编排：文件内去重后只校验首次保留记录，
        # 后出现的文件内重复项可先被跳过，不校验其标题内容。
        published_at_raw = _column("发稿时间")
        published_at = None
        if published_at_raw:
            try:
                published_at = parse_published_at_text(published_at_raw)
            except ValueError as exc:
                raise _import_error(
                    str(exc),
                    reason="invalid_published_at",
                    row_no=row_no,
                    field="published_at",
                ) from exc
        items.append(
            TrackedWorkImportRow(
                row_no=row_no,
                title=title,
                url=url,
                author=_column("作者"),
                published_at=published_at,
            )
        )
        if len(items) > settings.WORK_TRACKING_IMPORT_MAX_ROWS:
            raise _import_error(
                f"导入数据不能超过 {settings.WORK_TRACKING_IMPORT_MAX_ROWS} 行",
                reason="workbook_limit_exceeded",
                row_no=row_no,
            )
    if not items:
        raise _import_error("导入文件没有作品数据", reason="empty_import")
    return items


def _parse_xlsx(content: bytes) -> list[TrackedWorkImportRow]:
    try:
        with ZipFile(BytesIO(content)) as archive:
            members = archive.infolist()
            if len(members) > MAX_XLSX_ARCHIVE_MEMBERS:
                raise _import_error(
                    "XLSX 压缩包文件项过多", reason="workbook_limit_exceeded"
                )
            total_uncompressed = 0
            max_uncompressed = (
                get_settings().WORK_TRACKING_IMPORT_MAX_UNCOMPRESSED_BYTES
            )
            for member in members:
                if member.flag_bits & 0x1:
                    raise _import_error(
                        "不允许加密的 XLSX 文件", reason="encrypted_workbook"
                    )
                total_uncompressed += member.file_size
                if total_uncompressed > max_uncompressed:
                    raise _import_error(
                        "XLSX 解压后大小超过安全限制",
                        reason="workbook_limit_exceeded",
                    )
                if member.file_size and (
                    member.compress_size == 0
                    or member.file_size
                    > member.compress_size * MAX_XLSX_COMPRESSION_RATIO
                ):
                    raise _import_error(
                        "XLSX 解压缩比例超过安全限制",
                        reason="workbook_limit_exceeded",
                    )
            names = {member.filename for member in members}
            if any(name.startswith("xl/externalLinks/") for name in names):
                raise _import_error(
                    "不允许包含外部链接", reason="external_links_not_allowed"
                )
            if any(name.lower().endswith("vbaproject.bin") for name in names):
                raise _import_error(
                    "不允许包含宏", reason="embedded_content_not_allowed"
                )
        workbook = openpyxl.load_workbook(
            BytesIO(content),
            read_only=False,
            data_only=False,
            keep_links=False,
        )
    except BusinessException:
        raise
    except (BadZipFile, OSError, ValueError, KeyError) as exc:
        raise _import_error("XLSX 文件损坏或格式不正确", reason="invalid_workbook") from exc
    if len(workbook.worksheets) > 5:
        raise _import_error(
            "工作表数量不能超过 5 个", reason="workbook_limit_exceeded"
        )
    nonempty: list = []
    for sheet in workbook.worksheets:
        if sheet.sheet_state != "visible":
            continue
        if sheet.merged_cells.ranges:
            raise _import_error("不允许合并单元格", reason="merged_cells_not_allowed")
        has_value = False
        for row in sheet.iter_rows(
            max_row=min(sheet.max_row, 1002), max_col=min(sheet.max_column, 11)
        ):
            for cell in row:
                if cell.data_type == "f":
                    raise _import_error(
                        "不允许公式单元格", reason="formula_not_allowed"
                    )
                if cell.value not in (None, ""):
                    has_value = True
        if has_value:
            nonempty.append(sheet)
    if len(nonempty) != 1:
        raise _import_error(
            "文件必须且只能包含一个非空可见工作表",
            reason="workbook_limit_exceeded",
        )
    sheet = nonempty[0]
    if sheet.max_row > 1001 or sheet.max_column > 10:
        raise _import_error(
            "工作表超出 1001 行或 10 列限制", reason="workbook_limit_exceeded"
        )
    rows = [[cell.value for cell in row] for row in sheet.iter_rows()]
    return _validate_table(rows)


def _parse_xls(content: bytes) -> list[TrackedWorkImportRow]:
    try:
        document = CompDoc(content)
        stream, offset, size = document.locate_named_stream("Workbook")
        if stream is None:
            stream, offset, size = document.locate_named_stream("Book")
        if stream is None:
            raise _import_error(
                "XLS 文件缺少 Workbook 流", reason="invalid_workbook"
            )
        workbook_stream = memoryview(stream)[offset : offset + size]
        position = 0
        while position + 4 <= len(workbook_stream):
            record_id, record_size = struct.unpack_from(
                "<HH", workbook_stream, position
            )
            payload_start = position + 4
            payload_end = payload_start + record_size
            if payload_end > len(workbook_stream):
                raise _import_error(
                    "XLS Workbook 流损坏", reason="invalid_workbook"
                )
            if record_id in {0x0006, 0x0206, 0x0406, 0x0606}:
                raise _import_error("不允许公式单元格", reason="formula_not_allowed")
            if record_id == 0x00E5:
                raise _import_error("不允许合并单元格", reason="merged_cells_not_allowed")
            if record_id == 0x005D:
                raise _import_error(
                    "不允许嵌入对象", reason="embedded_content_not_allowed"
                )
            if record_id == 0x01AE and record_size >= 4:
                # SUPBOOK 的 cch=0x0401/0x3A01 分别表示当前工作簿/加载项；
                # 其他值携带外部工作簿路径。
                character_count = struct.unpack_from(
                    "<H", workbook_stream, payload_start + 2
                )[0]
                if character_count not in {0x0401, 0x3A01}:
                    raise _import_error(
                        "不允许包含外部链接", reason="external_links_not_allowed"
                    )
            position = payload_end
    except BusinessException:
        raise
    except (CompDocError, OSError, ValueError, struct.error) as exc:
        raise _import_error("XLS 文件损坏或格式不正确", reason="invalid_workbook") from exc
    try:
        workbook = xlrd.open_workbook(file_contents=content, on_demand=True)
    except (xlrd.XLRDError, OSError, ValueError) as exc:
        raise _import_error("XLS 文件损坏或格式不正确", reason="invalid_workbook") from exc
    if workbook.nsheets > 5:
        raise _import_error(
            "工作表数量不能超过 5 个", reason="workbook_limit_exceeded"
        )
    nonempty = []
    for sheet in workbook.sheets():
        if sheet.nrows > 1001 or sheet.ncols > 10:
            raise _import_error(
                "工作表超出 1001 行或 10 列限制", reason="workbook_limit_exceeded"
            )
        if any(
            _text(sheet.cell_value(row, column))
            for row in range(sheet.nrows)
            for column in range(sheet.ncols)
        ):
            nonempty.append(sheet)
    if len(nonempty) != 1:
        raise _import_error(
            "文件必须且只能包含一个非空工作表", reason="workbook_limit_exceeded"
        )
    sheet = nonempty[0]
    rows = [sheet.row_values(row) for row in range(sheet.nrows)]
    return _validate_table(rows)


def parse_import_file(content: bytes, *, filename: str) -> list[TrackedWorkImportRow]:
    settings = get_settings()
    if not content:
        raise _import_error("上传文件为空", reason="empty_file")
    if len(content) > settings.WORK_TRACKING_IMPORT_MAX_BYTES:
        raise _import_error(
            f"上传文件不能超过 {settings.WORK_TRACKING_IMPORT_MAX_BYTES} 字节",
            reason="file_too_large",
        )
    lower_name = filename.strip().lower()
    if content.startswith(XLS_SIGNATURE) and lower_name.endswith(".xls"):
        return _parse_xls(content)
    if content.startswith(XLSX_SIGNATURE) and lower_name.endswith(".xlsx"):
        return _parse_xlsx(content)
    raise _import_error(
        "仅支持真实格式的 .xls 或 .xlsx 文件", reason="unsupported_file_format"
    )


def import_works(
    db: Session,
    project_id: int,
    *,
    content: bytes,
    filename: str,
) -> dict:
    rows = parse_import_file(content, filename=filename)
    result = tracking.create_import_works(db, project_id, rows)
    result.update({"file_name": filename, "parsed_row_count": len(rows)})
    return result


def build_import_template(file_format: str) -> tuple[bytes, str, str]:
    """读取仓库内冻结的真实 XLS/XLSX 模板，不在请求时生成 Workbook。"""
    if file_format == "xls":
        filename = "works-import-template.xls"
        media_type = "application/vnd.ms-excel"
    else:
        filename = "works-import-template.xlsx"
        media_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    return (
        (IMPORT_TEMPLATE_DIR / filename).read_bytes(),
        filename,
        media_type,
    )


def _safe_excel_text(value: object) -> object:
    if not isinstance(value, str):
        return value
    candidate = value.lstrip(" \t\r\n")
    if value.startswith(("\t", "\r", "\n")) or candidate.startswith(
        ("=", "+", "-", "@")
    ):
        return "'" + value
    return value


def _style_export_sheet(sheet, widths: list[int]) -> None:
    fill = PatternFill("solid", fgColor="149447")
    for cell in sheet[1]:
        cell.fill = fill
        cell.font = Font(color="FFFFFF", bold=True)
        cell.alignment = Alignment(horizontal="center", vertical="center")
    for index, width in enumerate(widths, start=1):
        sheet.column_dimensions[openpyxl.utils.get_column_letter(index)].width = width
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions


def build_export_workbook(
    db: Session,
    project_id: int,
    *,
    start_at: datetime | None,
    end_at: datetime | None,
    platform_codes: list[str] | None,
    keyword: str | None,
    source_keyword: str | None,
    link_status: str | None,
) -> tuple[bytes, str]:
    settings = get_settings()
    list_result = tracking.list_works(
        db,
        project_id,
        start_at=start_at,
        end_at=end_at,
        platform_codes=platform_codes,
        keyword=keyword,
        source_name=source_keyword,
        link_status=link_status,
        sort_by="created_at",
        sort_order="desc",
        page=1,
        page_size=settings.WORK_TRACKING_EXPORT_MAX_WORKS + 1,
    )
    if (
        list_result.total > settings.WORK_TRACKING_EXPORT_MAX_WORKS
        or len(list_result.items) > settings.WORK_TRACKING_EXPORT_MAX_WORKS
    ):
        raise BusinessException(
            "导出作品数超过上限，请缩小筛选范围",
            code=40945,
            status_code=409,
        )

    item_by_id = {item["id"]: item for item in list_result.items}
    # 明细与汇总共用同一共享范围；不允许导出链重新依据 start/end 解析
    citation_rows = tracking.get_export_citation_rows(
        db,
        project_id,
        work_ids=list(item_by_id),
        scope=list_result.query_scope,
        platform_codes=platform_codes,
        max_events=settings.WORK_TRACKING_EXPORT_MAX_EVENTS,
    )
    workbook = openpyxl.Workbook()
    summary = workbook.active
    summary.title = "作品汇总"
    summary.append(
        [
            "作品标题",
            "作品链接",
            "作者",
            "发布信源",
            "链接状态",
            "发布时间",
            "发布时间来源",
            "创建追踪时间",
            "引用次数",
            "引用问题数",
            "首次引用时间",
            "末次引用时间",
            "引用平台",
            "引用问题预览",
            "实际引用次数",
            "实际引用问题数",
            "首次实际引用时间",
            "末次实际引用时间",
            "实际引用平台",
            "实际引用问题预览",
        ]
    )
    for item in list_result.items:
        citation = item["citation_summary"]
        if citation is None:
            # 投影读路径无快照或查询越界：作品级统计尚未计算，导出为空单元格而非零
            platform_labels = ""
            prompt_previews = ""
            actual_platform_labels = ""
            actual_prompt_previews = ""
            counts = ("", "", "", "")
            actual_counts = ("", "", "", "")
        else:
            platform_labels = "、".join(
                platform["base_platform_label"]
                for platform in citation["platforms"]
            )
            prompt_previews = "\n".join(
                prompt["prompt_text"] for prompt in citation["citing_prompts_preview"]
            )
            actual_platform_labels = "、".join(
                platform["base_platform_label"]
                for platform in citation["platforms"]
                if platform["actual_citation_count"] > 0
            )
            actual_prompt_previews = "\n".join(
                prompt["prompt_text"]
                for prompt in citation["actual_citing_prompts_preview"]
            )
            counts = (
                citation["citation_count"],
                citation["citing_prompt_count"],
                format_export_datetime(citation["first_cited_at"]),
                format_export_datetime(citation["last_cited_at"]),
            )
            actual_counts = (
                citation["actual_citation_count"],
                citation["actual_citing_prompt_count"],
                format_export_datetime(citation["actual_first_cited_at"]),
                format_export_datetime(citation["actual_last_cited_at"]),
            )
        summary.append(
            [
                _safe_excel_text(item["title"]),
                _safe_excel_text(item["source_url"]),
                _safe_excel_text(item["author"] or ""),
                _safe_excel_text(item["source_name"]),
                item["link_status_label"],
                format_export_datetime(item["published_at"]),
                PUBLISHED_AT_SOURCE_LABELS.get(
                    item["published_at_source"], item["published_at_source"]
                ),
                format_export_datetime(item["created_at"]),
                *counts,
                _safe_excel_text(platform_labels),
                _safe_excel_text(prompt_previews),
                *actual_counts,
                _safe_excel_text(actual_platform_labels),
                _safe_excel_text(actual_prompt_previews),
            ]
        )
    _style_export_sheet(
        summary,
        [32, 55, 14, 28, 14, 24, 18, 24, 12, 14, 24, 24, 28, 48, 14, 16, 24, 24, 28, 48],
    )

    details = workbook.create_sheet("引用明细")
    details.append(
        [
            "作品标题",
            "作品链接",
            "引用时间",
            "数据到达时间",
            "是否晚到",
            "AI 平台",
            "引用问题",
            "回答ID",
            "命中引用链接",
            "引用标题",
            "引用证据",
            "提及品牌",
            "实际命中引用链接",
            "实际引用标题",
            "实际引用证据",
            "是否实际引用",
        ]
    )
    for event in citation_rows:
        item = item_by_id[event["work_id"]]
        monitoring_at = event.get("monitoring_at") or event.get("collected_at")
        source_collected_at = event.get("source_collected_at") or event.get(
            "collected_at"
        )
        is_late_arrival = "是" if event.get("is_late_arrival") else "否"
        details.append(
            [
                _safe_excel_text(item["title"]),
                _safe_excel_text(item["source_url"]),
                format_export_datetime(monitoring_at),
                format_export_datetime(source_collected_at),
                is_late_arrival,
                _safe_excel_text(event["platform_name"]),
                _safe_excel_text(event["prompt_text"]),
                str(event["answer_id"]),
                _safe_excel_text("\n".join(event["matched_urls"])),
                _safe_excel_text("\n".join(event["citation_titles"])),
                _safe_excel_text("\n".join(event["quoted_texts"])),
                _safe_excel_text("、".join(event["mentioned_brand_names"])),
                _safe_excel_text("\n".join(event["actual_matched_urls"])),
                _safe_excel_text("\n".join(event["actual_citation_titles"])),
                _safe_excel_text("\n".join(event["actual_quoted_texts"])),
                "是" if event["has_actual_citation"] else "否",
            ]
        )
    _style_export_sheet(
        details,
        [32, 55, 24, 24, 10, 18, 48, 20, 55, 36, 55, 32, 55, 36, 55, 10],
    )
    for row in details.iter_rows(min_row=2):
        for cell in row:
            cell.alignment = Alignment(vertical="top", wrap_text=True)

    output = BytesIO()
    workbook.save(output)
    # 文件名时间同样按上海时区展示（now_store 为 UTC aware）
    filename = (
        f"work-citation-tracking-{project_id}-"
        f"{now_store().astimezone(ZoneInfo('Asia/Shanghai')).strftime('%Y%m%d%H%M%S')}.xlsx"
    )
    return output.getvalue(), filename
