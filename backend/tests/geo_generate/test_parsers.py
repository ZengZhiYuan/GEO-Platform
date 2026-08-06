"""素材解析器纯函数单测：txt / markdown / docx / 未实现类型。"""

from __future__ import annotations

from io import BytesIO

import pytest
from docx import Document

from app.geo_generate.services.parsers import (
    UnsupportedMaterialTypeError,
    parse_material_content,
)


def test_txt_strips_bom_and_normalizes_crlf():
    content = "\ufeffhello\r\nworld\r!".encode("utf-8")
    result = parse_material_content(material_type="txt", content=content)
    assert result == "hello\nworld\n!"


def test_txt_empty_file_returns_empty_string():
    result = parse_material_content(material_type="txt", content=b"")
    assert result == ""


def test_txt_strips_leading_and_trailing_whitespace():
    content = b"  \n  line\n  \n"
    result = parse_material_content(material_type="txt", content=content)
    assert result == "line"


def test_markdown_keeps_heading_hierarchy_and_strips_markers():
    md = (
        "# Title\n"
        "## Subtitle\n"
        "\n"
        "Paragraph with **bold** and *italic*.\n"
        "\n"
        "- item one\n"
        "- item two\n"
        "\n"
        "Link [label](https://example.com) stays as text.\n"
    )
    result = parse_material_content(
        material_type="markdown",
        content=md.encode("utf-8"),
    )
    assert "Title" in result
    assert "Subtitle" in result
    assert "#" not in result
    assert "**" not in result
    assert "*" not in result
    assert "bold" in result
    assert "italic" in result
    assert "item one" in result
    assert "item two" in result
    assert result.index("Title") < result.index("Subtitle")
    assert result.index("Subtitle") < result.index("item one")
    assert "label" in result
    assert "https://example.com" not in result
    assert "[" not in result
    assert "]" not in result


def test_markdown_preserves_fenced_code_blocks_as_is():
    md = (
        "# Intro\n"
        "\n"
        "Before code.\n"
        "\n"
        "```python\n"
        "print('hello')\n"
        "# not a heading\n"
        "```\n"
        "\n"
        "After code.\n"
    )
    result = parse_material_content(
        material_type="markdown",
        content=md.encode("utf-8"),
    )
    assert "```python\nprint('hello')\n# not a heading\n```" in result
    assert "Intro" in result
    assert "Before code." in result
    assert "After code." in result
    # heading markers outside code blocks are stripped
    assert not result.lstrip().startswith("#")


def test_docx_extracts_paragraphs_and_table_cells():
    document = Document()
    document.add_paragraph("First paragraph")
    document.add_paragraph("Second paragraph")
    table = document.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "A1"
    table.cell(0, 1).text = "B1"
    table.cell(1, 0).text = "A2"
    table.cell(1, 1).text = "B2"
    buffer = BytesIO()
    document.save(buffer)

    result = parse_material_content(
        material_type="docx",
        content=buffer.getvalue(),
        file_name="sample.docx",
    )
    assert "First paragraph" in result
    assert "Second paragraph" in result
    assert "A1" in result
    assert "B1" in result
    assert "A2" in result
    assert "B2" in result
    # 段间空行分隔
    assert "First paragraph\n\nSecond paragraph" in result


@pytest.mark.parametrize("material_type", ["pdf", "doc", "unknown"])
def test_unsupported_material_type_raises(material_type: str):
    with pytest.raises(UnsupportedMaterialTypeError):
        parse_material_content(material_type=material_type, content=b"x")
