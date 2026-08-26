"""骨架 synthesize Prompt 约束测试。"""

from __future__ import annotations

from app.geo_generate.services.skeleton.prompts import (
    SKELETON_SYNTHESIZE_PROMPT_VERSION,
    build_skeleton_synthesize_markdown_system_prompt,
)


def test_skeleton_synthesize_prompt_version_is_8():
    assert SKELETON_SYNTHESIZE_PROMPT_VERSION == 8


def test_skeleton_synthesize_system_prompt_contrast_vs_list_consistency():
    """反差对象不得被归纳为正文盘点条目；仅允许出现在路线搭配类要点。"""
    system = build_skeleton_synthesize_markdown_system_prompt(
        site_name="示例站",
        domain="example.com",
        article_type_name="特色主题攻略",
    )
    assert "反差" in system
    assert "盘点条目" in system
    assert "路线搭配" in system
