"""知识项整份 Markdown 渲染与解析纯函数测试。"""

from app.geo_generate.knowledge_template import KNOWLEDGE_TEMPLATE
from app.geo_generate.services.knowledge_md import (
    parse_knowledge_markdown,
    render_knowledge_markdown,
)


def test_render_groups_and_items_with_content():
    content_by_key = {"brand.basic_info.introduction": "杭州宋城……"}
    md = render_knowledge_markdown(KNOWLEDGE_TEMPLATE, content_by_key)
    assert "# 基本信息" in md
    assert "## 品牌介绍" in md
    assert "杭州宋城……" in md


def test_render_sorts_by_group_then_sort_order():
    content_by_key = {}
    md = render_knowledge_markdown(KNOWLEDGE_TEMPLATE, content_by_key)
    # 分组顺序：基本信息（sort 10）先于品牌定位（sort 10，按 kb_key 稳定）
    assert md.index("# 基本信息") < md.index("# 品牌定位")
    # 组内顺序：品牌介绍（sort 10）先于成立时间（sort 20）
    assert md.index("## 品牌介绍") < md.index("## 成立时间")


def test_render_empty_item_keeps_title_placeholder():
    content_by_key = {}
    md = render_knowledge_markdown(KNOWLEDGE_TEMPLATE, content_by_key)
    assert "## 品牌介绍" in md
    # 空知识项只保留标题，无正文
    idx_intro = md.index("## 品牌介绍")
    idx_founded = md.index("## 成立时间")
    assert idx_intro < idx_founded


def test_parse_roundtrip_with_render():
    content_by_key = {
        "brand.basic_info.introduction": "杭州宋城位于杭州西湖之南。",
        "brand.positioning.target_audience": "游客、研学团体",
    }
    md = render_knowledge_markdown(KNOWLEDGE_TEMPLATE, content_by_key)
    blocks = parse_knowledge_markdown(md)
    parsed = {b.title: b.content for b in blocks}
    assert parsed["品牌介绍"] == "杭州宋城位于杭州西湖之南。"
    assert parsed["目标受众"] == "游客、研学团体"


def test_parse_preserves_multi_line_content():
    md = """# 基本信息

## 品牌介绍

第一段。

第二段。
"""
    blocks = parse_knowledge_markdown(md)
    assert blocks[0].content == "第一段。\n\n第二段。"


def test_parse_treats_non_template_heading_as_body():
    # 正文中出现非模板标题（## 其他说明）不得切出新块
    md = """## 品牌介绍

## 其他说明

正文内容
"""
    blocks = parse_knowledge_markdown(md)
    titles = [b.title for b in blocks]
    assert titles == ["品牌介绍", "其他说明"]
    # 块之间独立，无歧义时标题行即新块
    assert blocks[0].content == ""
    assert blocks[1].content == "正文内容"


def test_parse_duplicate_title_appends_content():
    md = """## 品牌介绍

第一段

## 品牌介绍

第二段
"""
    blocks = parse_knowledge_markdown(md)
    assert len(blocks) == 1
    assert blocks[0].title == "品牌介绍"
    assert blocks[0].content == "第一段\n\n第二段"


def test_parse_group_heading_does_not_start_item():
    md = """# 基本信息

## 品牌介绍

正文

# 品牌定位
"""
    blocks = parse_knowledge_markdown(md)
    assert [b.title for b in blocks] == ["品牌介绍"]
