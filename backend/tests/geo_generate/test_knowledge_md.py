"""知识项整份 Markdown 渲染与解析纯函数测试。"""

from app.geo_generate.services.knowledge.template import KNOWLEDGE_TEMPLATE
from app.geo_generate.services.knowledge.markdown import (
    parse_knowledge_markdown,
    render_knowledge_markdown,
)

# 五视角模板：键集合与顺序必须与 SPEC §3 完全一致。
_PRESET_KB_KEYS = (
    "brand.perspective",
    "brand.sales",
    "brand.reviews",
    "brand.official_materials",
    "brand.redlines",
)


def test_knowledge_template_matches_preset_table():
    assert [leaf.kb_key for leaf in KNOWLEDGE_TEMPLATE] == list(_PRESET_KB_KEYS)
    assert len(KNOWLEDGE_TEMPLATE) == 5
    by_key = {leaf.kb_key: leaf for leaf in KNOWLEDGE_TEMPLATE}
    assert by_key["brand.perspective"].title == "品牌视角"
    assert by_key["brand.perspective"].group_key == "brand.perspective"
    assert by_key["brand.perspective"].group_title == "品牌视角"
    assert by_key["brand.perspective"].sort_order == 10
    assert by_key["brand.sales"].title == "销售视角"
    assert by_key["brand.sales"].sort_order == 20
    assert by_key["brand.reviews"].title == "好评素材"
    assert by_key["brand.reviews"].sort_order == 30
    assert by_key["brand.official_materials"].title == "官方宣传物料"
    assert by_key["brand.official_materials"].sort_order == 40
    assert by_key["brand.redlines"].title == "红线事件"
    assert by_key["brand.redlines"].group_title == "红线事件"
    assert by_key["brand.redlines"].sort_order == 50


def test_render_uses_h1_only():
    md = render_knowledge_markdown(
        KNOWLEDGE_TEMPLATE,
        {"brand.perspective": "正文A", "brand.sales": "正文B"},
    )
    assert md.startswith("# 品牌视角\n")
    assert "## " not in md
    assert "# 销售视角\n" in md
    assert "# 好评素材\n" in md
    assert "# 官方宣传物料\n" in md
    assert "# 红线事件\n" in md
    assert "正文A" in md
    assert "正文B" in md


def test_render_sorts_by_sort_order():
    md = render_knowledge_markdown(KNOWLEDGE_TEMPLATE, {})
    assert md.index("# 品牌视角") < md.index("# 销售视角")
    assert md.index("# 销售视角") < md.index("# 好评素材")
    assert md.index("# 好评素材") < md.index("# 官方宣传物料")
    assert md.index("# 官方宣传物料") < md.index("# 红线事件")


def test_render_empty_item_keeps_title_placeholder():
    md = render_knowledge_markdown(KNOWLEDGE_TEMPLATE, {})
    for leaf in KNOWLEDGE_TEMPLATE:
        assert f"# {leaf.title}" in md
    assert "## " not in md


def test_parse_roundtrip_with_render():
    content_by_key = {
        "brand.perspective": "品牌视角正文",
        "brand.sales": "销售视角正文",
        "brand.redlines": "红线事件正文",
    }
    md = render_knowledge_markdown(KNOWLEDGE_TEMPLATE, content_by_key)
    blocks = parse_knowledge_markdown(md)
    parsed = {b.title: b.content for b in blocks}
    assert [b.title for b in blocks] == [
        leaf.title
        for leaf in sorted(KNOWLEDGE_TEMPLATE, key=lambda x: (x.sort_order, x.kb_key))
    ]
    assert parsed["品牌视角"] == "品牌视角正文"
    assert parsed["销售视角"] == "销售视角正文"
    assert parsed["红线事件"] == "红线事件正文"
    assert parsed["好评素材"] == ""
    assert parsed["官方宣传物料"] == ""


def test_parse_preserves_multi_line_content():
    md = """# 品牌视角

第一段。

第二段。
"""
    blocks = parse_knowledge_markdown(md)
    assert blocks[0].title == "品牌视角"
    assert blocks[0].content == "第一段。\n\n第二段。"


def test_parse_treats_h2_as_body_not_block():
    # 正文中出现 ## 不得切出新块
    md = """# 品牌视角

## 小节

正文内容
"""
    blocks = parse_knowledge_markdown(md)
    assert [b.title for b in blocks] == ["品牌视角"]
    assert "## 小节" in blocks[0].content
    assert "正文内容" in blocks[0].content


def test_parse_duplicate_title_appends_content():
    md = """# 品牌视角

第一段

# 品牌视角

第二段
"""
    blocks = parse_knowledge_markdown(md)
    assert len(blocks) == 1
    assert blocks[0].title == "品牌视角"
    assert blocks[0].content == "第一段\n\n第二段"
