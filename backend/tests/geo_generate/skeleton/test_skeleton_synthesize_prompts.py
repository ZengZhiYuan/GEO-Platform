"""骨架 synthesize Prompt 约束测试。"""

from __future__ import annotations

import pytest

from app.geo_generate.article_types import get_skeleton_article_type
from app.geo_generate.services.skeleton.combo_types import ComboInput, ComboUrlInput
from app.geo_generate.services.skeleton.prompts import (
    SKELETON_SYNTHESIZE_PROMPT_VERSION,
    build_skeleton_synthesize_markdown_system_prompt,
    build_skeleton_synthesize_markdown_user_prompt,
    max_word_count_level_for_domain,
)


def test_skeleton_synthesize_prompt_version_is_25():
    assert SKELETON_SYNTHESIZE_PROMPT_VERSION == 25


def test_skeleton_synthesize_system_prompt_requires_json_output():
    """v19：输出契约为单个 JSON 对象（骨架 + 结构化和表达特征字段）。"""
    system = build_skeleton_synthesize_markdown_system_prompt(
        site_name="示例站",
        domain="example.com",
        article_type_name="特色主题攻略",
    )
    assert "JSON" in system
    assert "title" in system
    assert "sections" in system
    assert "buzzwords" in system
    assert "网感词" in system
    assert "maxDestinationCount" in system
    assert "perspective" in system
    assert "emotion" in system
    assert "emoji" in system
    assert "wordCountLevel" in system


def test_skeleton_synthesize_system_prompt_defines_max_destination_count():
    """目的地按景区计：最小值统一为 2；多日游 2–5、榜单类 4–8；禁止输出 0 或 1。"""
    system = build_skeleton_synthesize_markdown_system_prompt(
        site_name="示例站",
        domain="example.com",
        article_type_name="特色主题攻略",
    )
    assert "按景区计" in system
    assert "最小值" in system and "2" in system
    assert "输出 0" not in system
    assert "目的地最大数量为 0" not in system
    assert "多日游类骨架在 2 到 5" in system
    assert "榜单类骨架在 4 到 8" in system
    assert "同一景区内的多个景点" in system


def test_skeleton_synthesize_system_prompt_defines_style_enums():
    """三项表达特征只输出枚举值，并给出无稳定共性时的中性档。"""
    system = build_skeleton_synthesize_markdown_system_prompt(
        site_name="示例站",
        domain="example.com",
        article_type_name="特色主题攻略",
    )
    for token in (
        "first",
        "second",
        "third",
        "low",
        "medium",
        "high",
        "none",
        "many",
    ):
        assert token in system
    assert "样本没有稳定共性时输出 third" in system
    assert "样本没有稳定共性时输出 low" in system
    assert "样本没有稳定模式时输出 none" in system


def test_skeleton_synthesize_system_prompt_defines_word_count_levels():
    """字数档位覆盖中台 6 档码表，且以字数少为准。"""
    system = build_skeleton_synthesize_markdown_system_prompt(
        site_name="示例站",
        domain="example.com",
        article_type_name="特色主题攻略",
    )
    assert "wordCountLevel" in system
    for level in ("1", "2", "3", "4", "5", "6"):
        assert f"- {level}：" in system
    for limit in ("100–200", "200–400", "400–600", "600–1000", "1000–1400", "1400–1800"):
        assert limit in system
    assert "字数少" in system
    assert "1 到 6" in system


def test_skeleton_synthesize_system_prompt_limits_level_by_platform():
    """提示词约束档位不超过当前信源平台的最高档位。"""
    system = build_skeleton_synthesize_markdown_system_prompt(
        site_name="示例站",
        domain="tw.trip.com",
        article_type_name="特色主题攻略",
    )
    assert "本平台最高字数档位" in system
    assert "不得高于" in system
    assert "平台最高档位" in system


@pytest.mark.parametrize(
    ("domain", "expected"),
    [
        ("tw.trip.com", 4),
        ("m.ctrip.com", 4),
        ("m.toutiao.com", 5),
        ("iesdouyin.com", 4),
        ("zhuanlan.zhihu.com", 5),
        ("xiaohongshu.com", 3),
        ("zhihu.com", 5),
        ("douyin.com", 4),
        ("m.douyin.com", 4),
        ("m.dianping.com", 6),
        ("example.com", 6),
    ],
)
def test_site_word_count_level_limit_by_domain(domain, expected):
    """平台建议正文最大值按档位表映射为最高档位；未登记平台按全局 6 档。"""
    assert max_word_count_level_for_domain(domain) == expected


@pytest.mark.parametrize(
    "domain",
    ["www.xiaohongshu.com", "XiaoHongShu.com", "xiaohongshu.com."],
)
def test_site_word_count_level_normalizes_domain(domain):
    """带 www./大写/尾点的域名同样命中文档表，不得静默回退 6 档。"""
    assert max_word_count_level_for_domain(domain) == 3


def test_user_prompt_injects_platform_word_count_level():
    """user prompt 注入本平台最高档位：已登记平台给映射值，未登记平台给 6。"""
    trip = _combo_with_domain("tw.trip.com")
    trip_prompt = build_skeleton_synthesize_markdown_user_prompt(
        combo=trip, urls=trip.urls, bodies={"https://example.com/a": "正文"}
    )
    assert "本平台最高字数档位：4" in trip_prompt
    assert "1000" in trip_prompt

    unknown = _combo_with_domain("example.com")
    unknown_prompt = build_skeleton_synthesize_markdown_user_prompt(
        combo=unknown, urls=unknown.urls, bodies={"https://example.com/a": "正文"}
    )
    assert "本平台最高字数档位：6" in unknown_prompt


@pytest.mark.parametrize(
    ("domain", "expected_rule"),
    [
        ("xiaohongshu.com", "3 档（小红书 建议正文不超过 600 字）"),
        ("zhihu.com", "5 档（知乎 建议正文不超过 1400 字）"),
        ("douyin.com", "4 档（抖音 建议正文不超过 800 字）"),
        ("m.douyin.com", "4 档（抖音 建议正文不超过 800 字）"),
    ],
)
def test_user_prompt_injects_new_site_word_count_rule(domain, expected_rule):
    """新登记平台在 user prompt 渲染各自档位与建议字数上限。"""
    combo = _combo_with_domain(domain)
    prompt = build_skeleton_synthesize_markdown_user_prompt(
        combo=combo, urls=combo.urls, bodies={"https://example.com/a": "正文"}
    )
    assert f"本平台最高字数档位：{expected_rule}" in prompt


def test_user_prompt_requests_word_count_level():
    user = build_skeleton_synthesize_markdown_user_prompt(
        combo=_combo(subtype="guide_single_day"),
        urls=_combo(subtype="guide_single_day").urls,
        bodies={"https://example.com/a": "正文"},
    )
    assert "wordCountLevel" in user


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


def test_skeleton_synthesize_system_prompt_has_downstream_hard_constraints():
    system = build_skeleton_synthesize_markdown_system_prompt(
        site_name="示例站",
        domain="example.com",
        article_type_name="多日游攻略",
    )
    assert "下游成稿硬约束" in system
    assert "价格" in system
    assert "金额" in system
    assert "正文结构" in system
    assert "禁止价格金额" in system


def _combo(*, subtype: str = "") -> ComboInput:
    article_type = get_skeleton_article_type("form_howto")
    assert article_type is not None
    return ComboInput(
        normalized_domain="example.com",
        site_name="示例站",
        article_type=article_type,
        article_subtype_code=subtype,
        urls=[
            ComboUrlInput(
                url="https://example.com/a",
                title="t",
                citation_count=1,
                ai_platform_counts={"deepseek": 1},
                quoted_texts=["片段"],
            )
        ],
    )


def _combo_with_domain(domain: str) -> ComboInput:
    article_type = get_skeleton_article_type("form_howto")
    assert article_type is not None
    return ComboInput(
        normalized_domain=domain,
        site_name="示例站",
        article_type=article_type,
        article_subtype_code="",
        urls=[
            ComboUrlInput(
                url="https://example.com/a",
                title="t",
                citation_count=1,
                ai_platform_counts={"deepseek": 1},
                quoted_texts=["片段"],
            )
        ],
    )


def test_user_prompt_multi_day_injects_leaf_definition_and_constraints():
    user = build_skeleton_synthesize_markdown_user_prompt(
        combo=_combo(subtype="guide_multi_day"),
        urls=_combo(subtype="guide_multi_day").urls,
        bodies={"https://example.com/a": "正文"},
    )
    assert "类型定义：" in user
    assert "2-5 日" in user or "2-5日" in user
    assert "本叶子类型硬约束" in user
    assert "Day1" in user and "DayN" in user
    assert "核心景区深度拆解" in user
    assert "guide_multi_day" in user
    assert "多日游攻略" in user


def test_user_prompt_single_spot_and_destination_and_default_constraints():
    spot = build_skeleton_synthesize_markdown_user_prompt(
        combo=_combo(subtype="guide_single_spot"),
        urls=_combo(subtype="guide_single_spot").urls,
        bodies={"https://example.com/a": "正文"},
    )
    assert "单景区" in spot or "单个景区" in spot
    assert "价格" in spot

    dest = build_skeleton_synthesize_markdown_user_prompt(
        combo=_combo(subtype="guide_destination"),
        urls=_combo(subtype="guide_destination").urls,
        bodies={"https://example.com/a": "正文"},
    )
    assert "劝退" in dest or "排雷" in dest

    # 无二级：用一级本身 + 默认硬约束
    root = get_skeleton_article_type("form_review")
    assert root is not None
    review_combo = ComboInput(
        normalized_domain="example.com",
        site_name="示例站",
        article_type=root,
        article_subtype_code="",
        urls=_combo().urls,
    )
    review = build_skeleton_synthesize_markdown_user_prompt(
        combo=review_combo,
        urls=review_combo.urls,
        bodies={"https://example.com/a": "正文"},
    )
    assert "类型定义：" in review
    assert "本叶子类型硬约束" in review
    assert "类型为准" in review or "类型定义" in review


def test_user_prompt_requests_structured_fields():
    user = build_skeleton_synthesize_markdown_user_prompt(
        combo=_combo(subtype="guide_multi_day"),
        urls=_combo(subtype="guide_multi_day").urls,
        bodies={"https://example.com/a": "正文"},
    )
    for field in (
        "title",
        "maxDestinationCount",
        "perspective",
        "emotion",
        "emoji",
    ):
        assert field in user
