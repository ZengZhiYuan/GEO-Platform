"""知识项整份 Markdown 渲染与解析纯函数测试。"""

from app.geo_generate.knowledge_template import KNOWLEDGE_TEMPLATE
from app.geo_generate.services.knowledge_md import (
    parse_knowledge_markdown,
    render_knowledge_markdown,
)

# 控制器裁决的完整预设表（plan02-preset-template.md）：键集合与顺序必须完全一致。
_PRESET_KB_KEYS = (
    "brand.basic_info.introduction",
    "brand.basic_info.founded_at",
    "brand.basic_info.headquarters",
    "brand.basic_info.official_website",
    "brand.positioning.slogan",
    "brand.positioning.target_audience",
    "brand.positioning.differentiation",
    "brand.product.core_products",
    "brand.product.product_highlights",
    "brand.service.service_scope",
    "brand.service.service_promise",
    "brand.strength.honors",
    "brand.strength.milestones",
)


def test_knowledge_template_matches_preset_table():
    assert [leaf.kb_key for leaf in KNOWLEDGE_TEMPLATE] == list(_PRESET_KB_KEYS)
    assert len(KNOWLEDGE_TEMPLATE) == 13
    by_key = {leaf.kb_key: leaf for leaf in KNOWLEDGE_TEMPLATE}
    assert by_key["brand.basic_info.introduction"].title == "品牌介绍"
    assert by_key["brand.basic_info.introduction"].group_key == "brand.basic_info"
    assert by_key["brand.basic_info.introduction"].group_title == "基本信息"
    assert by_key["brand.basic_info.introduction"].sort_order == 10
    assert by_key["brand.strength.milestones"].title == "发展历程"
    assert by_key["brand.strength.milestones"].group_title == "企业实力"
    assert by_key["brand.strength.milestones"].sort_order == 130
    assert by_key["brand.positioning.target_audience"].sort_order == 60
    assert by_key["brand.product.core_products"].sort_order == 80
    assert by_key["brand.service.service_scope"].sort_order == 100


def test_render_groups_and_items_with_content():
    content_by_key = {"brand.basic_info.introduction": "杭州宋城……"}
    md = render_knowledge_markdown(KNOWLEDGE_TEMPLATE, content_by_key)
    assert "# 基本信息" in md
    assert "## 品牌介绍" in md
    assert "杭州宋城……" in md
    assert "# 品牌定位" in md
    assert "# 产品" in md
    assert "# 服务" in md
    assert "# 企业实力" in md


def test_render_sorts_by_group_then_sort_order():
    content_by_key = {}
    md = render_knowledge_markdown(KNOWLEDGE_TEMPLATE, content_by_key)
    # 分组顺序按组内最小 sort_order：基本信息 → 品牌定位 → 产品 → 服务 → 企业实力
    assert md.index("# 基本信息") < md.index("# 品牌定位")
    assert md.index("# 品牌定位") < md.index("# 产品")
    assert md.index("# 产品") < md.index("# 服务")
    assert md.index("# 服务") < md.index("# 企业实力")
    # 组内顺序：品牌介绍（10）先于成立时间（20）
    assert md.index("## 品牌介绍") < md.index("## 成立时间")
    assert md.index("## 目标受众") < md.index("## 差异化优势")
    assert md.index("## 荣誉资质") < md.index("## 发展历程")


def test_render_empty_item_keeps_title_placeholder():
    content_by_key = {}
    md = render_knowledge_markdown(KNOWLEDGE_TEMPLATE, content_by_key)
    assert "## 品牌介绍" in md
    for leaf in KNOWLEDGE_TEMPLATE:
        assert f"## {leaf.title}" in md
    idx_intro = md.index("## 品牌介绍")
    idx_founded = md.index("## 成立时间")
    assert idx_intro < idx_founded


def test_parse_roundtrip_with_render():
    content_by_key = {
        "brand.basic_info.introduction": "杭州宋城位于杭州西湖之南。",
        "brand.positioning.target_audience": "游客、研学团体",
        "brand.strength.honors": "国家5A级旅游景区",
    }
    md = render_knowledge_markdown(KNOWLEDGE_TEMPLATE, content_by_key)
    blocks = parse_knowledge_markdown(md)
    parsed = {b.title: b.content for b in blocks}
    assert parsed["品牌介绍"] == "杭州宋城位于杭州西湖之南。"
    assert parsed["目标受众"] == "游客、研学团体"
    assert parsed["荣誉资质"] == "国家5A级旅游景区"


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
