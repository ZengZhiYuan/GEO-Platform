"""CSV / Excel 导出辅助。"""

from __future__ import annotations

import csv
import io
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Iterable
from zoneinfo import ZoneInfo

from fastapi.responses import Response
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

CSV_UTF8_BOM = "\ufeff"
XLSX_MEDIA_TYPE = (
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
)

# 文本列左对齐；其余数值/比率列右对齐
_LEFT_ALIGN_HEADERS = frozenset(
    {
        "问题文本",
        "问题类型",
        "对话时间",
        "是否包含品牌",
        "AI平台",
        "端点",
        "意图",
        "核心词",
        "问题内容",
        "监测时间",
        "是否提及品牌",
        "情绪倾向",
        "域名",
        "站点名",
        "信源类型",
    }
)


def format_export_rate_percent(value: Any) -> str:
    """将 decimal 比率字符串格式化为导出用百分比（×100，保留 1 位小数）。"""
    if value is None or value == "":
        return ""
    try:
        percent = (Decimal(str(value)) * Decimal("100")).quantize(Decimal("0.1"))
    except (InvalidOperation, ValueError):
        return str(value)
    return f"{percent}%"


# 导出文件统一按上海时区展示（业务侧习惯显示时间）
_EXPORT_TIMEZONE = ZoneInfo("Asia/Shanghai")


def format_export_datetime(value: Any) -> str:
    """将 ISO8601 / datetime 格式化为导出用 YYYY-MM-DD HH:MM:SS。

    存储为 UTC 的时间统一转换为上海时区（UTC+8）后展示，粒度到秒（无毫秒）。
    """
    if value is None or value == "":
        return ""
    if isinstance(value, datetime):
        dt = value
    else:
        text = str(value).strip()
        if not text:
            return ""
        try:
            dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return text
    if dt.tzinfo is None or dt.utcoffset() is None:
        # 兼容 SQLite 测试库与无偏移字符串：视为已按 UTC 存储
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(_EXPORT_TIMEZONE).strftime("%Y-%m-%d %H:%M:%S")


def rows_to_csv_text(headers: list[str], rows: Iterable[list[Any]]) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(headers)
    for row in rows:
        writer.writerow(row)
    return buffer.getvalue()


def rows_to_xlsx_bytes(
    headers: list[str],
    rows: Iterable[list[Any]],
    *,
    sheet_title: str = "导出",
) -> bytes:
    """生成带样式的 xlsx：灰表头、细边框、文本左对齐/数值右对齐、冻结首行。"""
    materialised = [list(row) for row in rows]
    wb = Workbook()
    ws = wb.active
    ws.title = sheet_title[:31] or "导出"

    header_fill = PatternFill("solid", fgColor="D9D9D9")
    header_font = Font(name="微软雅黑", size=11, bold=True, color="000000")
    body_font = Font(name="微软雅黑", size=11, color="000000")
    thin = Side(style="thin", color="BFBFBF")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    left_align = Alignment(horizontal="left", vertical="center", wrap_text=False)
    right_align = Alignment(horizontal="right", vertical="center")
    center_align = Alignment(horizontal="center", vertical="center")

    for col, header in enumerate(headers, start=1):
        cell = ws.cell(row=1, column=col, value=header)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = center_align
        cell.border = border

    for row_idx, row in enumerate(materialised, start=2):
        for col_idx, value in enumerate(row, start=1):
            header = headers[col_idx - 1]
            cell = ws.cell(
                row=row_idx,
                column=col_idx,
                value="" if value is None else value,
            )
            cell.font = body_font
            cell.border = border
            cell.alignment = (
                left_align if header in _LEFT_ALIGN_HEADERS else right_align
            )

    ws.row_dimensions[1].height = 22
    for col_idx, header in enumerate(headers, start=1):
        max_len = len(str(header))
        for row in materialised:
            if col_idx - 1 < len(row):
                max_len = max(max_len, len(str(row[col_idx - 1] or "")))
        if header in {"问题文本", "问题内容", "域名", "站点名"}:
            width = min(max(max_len + 2, 28), 56)
        else:
            width = min(max(max_len + 2, 10), 18)
        ws.column_dimensions[get_column_letter(col_idx)].width = width

    ws.freeze_panes = "A2"
    if headers:
        last_col = get_column_letter(len(headers))
        last_row = max(1, len(materialised) + 1)
        ws.auto_filter.ref = f"A1:{last_col}{last_row}"

    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


def csv_file_response(
    *, filename: str, headers: list[str], rows: Iterable[list[Any]]
) -> Response:
    content = CSV_UTF8_BOM + rows_to_csv_text(headers, rows)
    return Response(
        content=content,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


def xlsx_file_response(
    *,
    filename: str,
    headers: list[str],
    rows: Iterable[list[Any]],
    sheet_title: str = "导出",
) -> Response:
    content = rows_to_xlsx_bytes(headers, rows, sheet_title=sheet_title)
    return Response(
        content=content,
        media_type=XLSX_MEDIA_TYPE,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
