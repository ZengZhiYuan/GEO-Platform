"""素材文件解析器：TXT / Markdown / DOCX 与工厂入口。"""

from __future__ import annotations

import re
from io import BytesIO
from typing import Protocol

from docx import Document
from docx.oxml.ns import qn
from docx.table import Table
from docx.text.paragraph import Paragraph


class UnsupportedMaterialTypeError(Exception):
    """未实现的 material_type（如 pdf / doc）。"""


class FileParser(Protocol):
    def parse(self, *, content: bytes, file_name: str | None = None) -> str: ...


def normalize_parsed_text(text: str) -> str:
    """去 BOM、统一换行、去首尾空白。"""
    if text.startswith("\ufeff"):
        text = text.lstrip("\ufeff")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return text.strip()


class TxtParser:
    def parse(self, *, content: bytes, file_name: str | None = None) -> str:
        del file_name
        text = content.decode("utf-8-sig")
        return normalize_parsed_text(text)


_CODE_FENCE_RE = re.compile(r"(```[\s\S]*?```|~~~[\s\S]*?~~~)")
_HEADING_RE = re.compile(r"^(#{1,6})\s+")
_LIST_RE = re.compile(r"^(\s*)([-*+]|\d+\.)\s+")
_LINK_RE = re.compile(r"!\[([^\]]*)\]\([^)]+\)|\[([^\]]+)\]\([^)]+\)")
_BOLD_RE = re.compile(r"(\*\*|__)(.+?)\1")
_ITALIC_RE = re.compile(r"(\*|_)(.+?)\1")
_INLINE_CODE_RE = re.compile(r"`([^`]+)`")


def _strip_markdown_markers(text: str) -> str:
    lines: list[str] = []
    for line in text.splitlines():
        line = _HEADING_RE.sub("", line)
        line = _LIST_RE.sub(r"\1", line)
        line = _LINK_RE.sub(lambda m: m.group(1) if m.group(1) is not None else m.group(2), line)
        line = _BOLD_RE.sub(r"\2", line)
        line = _ITALIC_RE.sub(r"\2", line)
        line = _INLINE_CODE_RE.sub(r"\1", line)
        lines.append(line)
    return "\n".join(lines)


class MarkdownParser:
    def parse(self, *, content: bytes, file_name: str | None = None) -> str:
        del file_name
        text = content.decode("utf-8-sig")
        parts: list[str] = []
        pos = 0
        for match in _CODE_FENCE_RE.finditer(text):
            parts.append(_strip_markdown_markers(text[pos : match.start()]))
            parts.append(match.group(0))
            pos = match.end()
        parts.append(_strip_markdown_markers(text[pos:]))
        return normalize_parsed_text("".join(parts))


def _iter_block_items(document: Document):
    body = document.element.body
    for child in body.iterchildren():
        if child.tag == qn("w:p"):
            yield Paragraph(child, document)
        elif child.tag == qn("w:tbl"):
            yield Table(child, document)


class DocxParser:
    def parse(self, *, content: bytes, file_name: str | None = None) -> str:
        del file_name
        document = Document(BytesIO(content))
        blocks: list[str] = []
        for block in _iter_block_items(document):
            if isinstance(block, Paragraph):
                text = block.text.strip()
                if text:
                    blocks.append(text)
            else:
                rows: list[str] = []
                for row in block.rows:
                    cells = [cell.text.strip() for cell in row.cells if cell.text.strip()]
                    if cells:
                        rows.append("\t".join(cells))
                if rows:
                    blocks.append("\n".join(rows))
        return normalize_parsed_text("\n\n".join(blocks))


_PARSERS: dict[str, FileParser] = {
    "txt": TxtParser(),
    "markdown": MarkdownParser(),
    "docx": DocxParser(),
}


def parse_material_content(
    *,
    material_type: str,
    content: bytes,
    file_name: str | None = None,
) -> str:
    """工厂：按 material_type 选择解析器；未实现类型抛 UnsupportedMaterialTypeError。"""
    parser = _PARSERS.get(material_type)
    if parser is None:
        raise UnsupportedMaterialTypeError(
            f"unsupported material_type: {material_type}"
        )
    return parser.parse(content=content, file_name=file_name)
