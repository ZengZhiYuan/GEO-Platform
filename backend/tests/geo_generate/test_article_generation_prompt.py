"""文章生成 Prompt 与结构化输出 Schema 测试。"""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from app.geo_generate.services.article_generation.context import ArticleGenerationContext
from app.geo_generate.services.article_generation.prompt import (
    ArticleGenerationPrompts,
    GeneratedArticleOutput,
    build_article_generation_prompts,
)

USER_SECTION_HEADERS = (
    "## 目标发布配置",
    "## 全部选题与优化依据",
    "## 当前信源文章骨架",
    "## 当前目标品牌档案",
    "## 五视角品牌知识大纲",
    "## 当前全部品牌链接",
    "## 当前项目竞品名单",
)


def _full_context(**overrides: Any) -> ArticleGenerationContext:
    fields: dict[str, Any] = dict(
        article_id=7001,
        project_id=42,
        target_brand_id=7,
        optimization_snapshot={
            "analysis": {"id": 10, "status": "succeeded"},
            "issues": [
                {
                    "id": 101,
                    "prompt_id": 201,
                    "prompt_text": "选题哨兵：如何选择合适的产品？",
                    "prompt_type": "scenario",
                    "prompt_type_label": "场景问题",
                    "core_keyword_id": 9,
                    "core_keyword": "核心词哨兵",
                    "contains_brand": True,
                    "platform_results": [
                        {
                            "platform_code": "deepseek",
                            "needs_optimization": True,
                            "severity": "high",
                        }
                    ],
                    "optimization_reason": "优化理由哨兵：回答未覆盖核心场景",
                    "priority": "high",
                    "analyzed_at": "2026-08-10T12:00:00",
                }
            ],
        },
        publication_source={
            "source_id": "example.com",
            "source_name": "Example媒体",
            "source_category_code": "media",
            "source_category_name": "媒体",
        },
        adapted_platform=(
            {"platform_code": "deepseek", "platform_name": "DeepSeek"},
        ),
        article_type={
            "article_type_code": "form_howto",
            "article_type_name": "攻略类",
        },
        brand_profile={
            "brand_name": "品牌哨兵",
            "aliases": ["别名哨兵"],
            "official_domain": "brand.example",
            "description": "品牌档案哨兵描述",
        },
        knowledge_markdown="# 产品与服务\n\n五视角哨兵：完整知识正文不得裁剪。\n",
        links=(
            {"name": "官网", "url": "https://brand.example/品牌链接哨兵"},
        ),
        competitors=(
            {
                "brand_id": 88,
                "brand_name": "竞品甲",
                "aliases": ["竞品别名"],
                "kb_aliases": ["kb别名"],
                "description": "竞品描述",
                "url": "https://competitor.example",
                "vector_content": "竞品知识哨兵：完整竞品资料正文",
            },
        ),
        guide={
            "run_id": 501,
            "normalized_domain": "example.com",
            "site_name": "Example",
            "article_type_code": "form_howto",
            "article_type_name": "攻略类",
            "guide_markdown": "# 结构\n\n当前骨架哨兵：完整骨架 Markdown。\n",
        },
    )
    fields.update(overrides)
    return ArticleGenerationContext(**fields)


def _section_body(prompt: str, header: str) -> str:
    """按 `## ` 标题切出对应 user prompt 分节正文（不含标题行）。"""
    start = prompt.index(header) + len(header)
    tail = prompt[start:]
    end = tail.find("\n## ")
    return tail if end == -1 else tail[:end]


@pytest.mark.parametrize(
    "payload",
    [
        {"title": "", "content_markdown": "正文"},
        {"title": "x" * 501, "content_markdown": "正文"},
        {"title": "标题", "content_markdown": "   "},
        {"title": "标题", "content_markdown": "正文", "extra": True},
    ],
)
def test_generated_article_output_rejects_invalid_payload(payload):
    with pytest.raises(ValidationError):
        GeneratedArticleOutput.model_validate(payload)


def test_generated_article_output_strips_title_and_content():
    output = GeneratedArticleOutput.model_validate(
        {"title": "  标题  ", "content_markdown": "  正文段落  "}
    )
    assert output.title == "标题"
    assert output.content_markdown == "正文段落"


def test_competitor_name_list_renders_only_name_metadata():
    """竞品名单节以 Markdown 列表渲染 brand_id / 名称 / 启用别名，不含描述、链接与知识正文。"""
    prompts = build_article_generation_prompts(_full_context())

    section = _section_body(prompts.user, "## 当前项目竞品名单")
    assert "- brand_id=88：竞品甲（别名：竞品别名）" in section

    for forbidden in (
        "brand_name",
        "aliases",
        "kb_aliases",
        "description",
        "url",
        "vector_content",
        "kb别名",
        "竞品描述",
        "https://competitor.example",
        "竞品知识哨兵",
        "{",
        "}",
    ):
        assert forbidden not in section


def test_publication_section_renders_markdown_without_internal_codes():
    """目标发布配置渲染为 Markdown 列表：仅名称，剔除 source/article_type/platform 内部编码。"""
    prompts = build_article_generation_prompts(_full_context())

    section = _section_body(prompts.user, "## 目标发布配置")
    assert "- 目标信源：Example媒体（媒体）" in section
    assert "- 文章类型：攻略类" in section
    assert "- 适配平台：DeepSeek" in section
    for forbidden in (
        "source_id",
        "source_category_code",
        "article_type_code",
        "platform_code",
        "example.com",
        "form_howto",
        "{",
        "}",
    ):
        assert forbidden not in section


def test_issues_section_renders_markdown_with_whitelisted_fields():
    """每条选题仅渲染问题/核心词/优化依据 + priority/类型标签；内部 ID、时间戳与平台指标不注入。"""
    prompts = build_article_generation_prompts(_full_context())

    section = _section_body(prompts.user, "## 全部选题与优化依据")
    assert "### 选题 1（优先级：high｜类型：场景问题）" in section
    assert "- 问题：选题哨兵：如何选择合适的产品？" in section
    assert "- 核心词：核心词哨兵" in section
    assert "- 优化依据：优化理由哨兵：回答未覆盖核心场景" in section
    for forbidden in (
        "platform_results",
        "needs_optimization",
        "severity",
        "analyzed_at",
        "contains_brand",
        "prompt_id",
        "core_keyword_id",
        "analysis",
        "monitor_run_ids",
        "{",
        "}",
    ):
        assert forbidden not in section


def test_issues_section_numbers_multiple_issues():
    """多条选题按序编号；缺 priority/类型时标题不带括号。"""
    snapshot = {
        "issues": [
            {"prompt_text": "问题甲", "priority": "high"},
            {"prompt_text": "问题乙"},
        ]
    }
    prompts = build_article_generation_prompts(
        _full_context(optimization_snapshot=snapshot)
    )

    section = _section_body(prompts.user, "## 全部选题与优化依据")
    assert "### 选题 1（优先级：high）" in section
    assert "\n### 选题 2\n" in section
    assert section.index("### 选题 1") < section.index("### 选题 2")


def test_issues_section_skips_issues_without_prompt_text_and_handles_empty():
    """无 prompt_text 的选题整条跳过；跳过或 issues 为空时段落显示（无）。"""
    prompts = build_article_generation_prompts(
        _full_context(
            optimization_snapshot={"issues": [{"id": 1, "core_keyword": "孤儿核心词"}]}
        )
    )
    section = _section_body(prompts.user, "## 全部选题与优化依据")
    assert "孤儿核心词" not in section
    assert "（无）" in section


def test_brand_profile_section_renders_markdown():
    """品牌档案渲染为 Markdown 列表：品牌名/别名/官方域名/简介。"""
    prompts = build_article_generation_prompts(_full_context())

    section = _section_body(prompts.user, "## 当前目标品牌档案")
    assert "- 品牌名：品牌哨兵" in section
    assert "- 启用别名：别名哨兵" in section
    assert "- 官方域名：brand.example" in section
    assert "- 品牌简介：品牌档案哨兵描述" in section
    assert "{" not in section


def test_brand_profile_section_omits_empty_optional_fields():
    """别名为空、域名与简介缺失时对应行不渲染，仅保留品牌名。"""
    prompts = build_article_generation_prompts(
        _full_context(
            brand_profile={
                "brand_name": "品牌哨兵",
                "aliases": [],
                "official_domain": "",
                "description": "",
            }
        )
    )
    section = _section_body(prompts.user, "## 当前目标品牌档案")
    assert "- 品牌名：品牌哨兵" in section
    assert "启用别名" not in section
    assert "官方域名" not in section
    assert "品牌简介" not in section


def test_links_section_renders_markdown():
    """品牌链接渲染为 Markdown 纯文本列表（名称：URL），不使用 JSON 或 []() 链接格式。"""
    prompts = build_article_generation_prompts(_full_context())

    section = _section_body(prompts.user, "## 当前全部品牌链接")
    assert "- 官网：https://brand.example/品牌链接哨兵" in section
    assert "{" not in section
    assert "](" not in section


def test_build_article_generation_prompts_excludes_image_and_reason_prompt():
    context = _full_context(
        optimization_snapshot={
            "analysis": {"id": 10},
            "issues": [
                {
                    "id": 101,
                    "prompt_text": "选题哨兵",
                    "reason_prompt": "内部理由提示词-不得出现",
                }
            ],
        }
    )
    # 上下文层已剥离 reason_prompt；builder 也不得主动拼入该键名或图片快照字段
    prompts = build_article_generation_prompts(context)
    assert "reason_prompt" not in prompts.user
    assert "内部理由提示词-不得出现" not in prompts.user
    assert "oss_id" not in prompts.user
    assert "OSS-SECRET" not in prompts.user


def test_build_article_generation_prompts_keeps_sections_when_knowledge_empty():
    prompts = build_article_generation_prompts(
        _full_context(
            knowledge_markdown="",
            links=(),
            competitors=(),
        )
    )
    for header in USER_SECTION_HEADERS:
        assert header in prompts.user

    positions = [prompts.user.index(header) for header in USER_SECTION_HEADERS]
    assert positions == sorted(positions)


def test_build_article_generation_prompts_section_order_with_full_context():
    prompts = build_article_generation_prompts(_full_context())
    positions = [prompts.user.index(header) for header in USER_SECTION_HEADERS]
    assert positions == sorted(positions)
    # 输出提醒并入 system 通用规则（v5 规则 16/17：第一行 H1 即标题）
    assert "第一行必须是文章标题" in prompts.system
    assert "不得重复输出一级标题" in prompts.system


def test_system_prompt_self_check_covers_contrast_and_itinerary_logic():
    """成稿自检覆盖反差点混用与行程/骨架兑现等逻辑核对。"""
    prompts = build_article_generation_prompts(_full_context())
    assert "成稿自检" in prompts.system
    assert "反差地点" in prompts.system
    assert "标题承诺与正文覆盖" in prompts.system


def test_system_prompt_includes_leaf_article_type_description():
    """系统提示按 guide 叶子 code 注入 article_types.description。"""
    from app.geo_generate.article_types import get_skeleton_article_subtype

    leaf = get_skeleton_article_subtype("form_howto", "guide_single_day")
    assert leaf is not None

    prompts = build_article_generation_prompts(
        _full_context(
            article_type={
                "article_type_code": "guide_single_day",
                "article_type_name": "单日游攻略",
            },
            guide={
                "run_id": 501,
                "normalized_domain": "example.com",
                "site_name": "Example",
                "article_type_code": "guide_single_day",
                "article_type_name": "单日游攻略",
                "guide_markdown": "# 结构\n\n当前骨架哨兵。\n",
            },
        )
    )
    assert f"你是「单日游攻略」创作大师" in prompts.system
    assert f"类型说明：{leaf.description}" in prompts.system
    # description 只进 system，不进用户「目标发布配置」
    assert "类型说明：" not in prompts.user


def test_system_prompt_omits_type_description_when_code_unknown():
    """未知类型 code 时不输出空的「类型说明」行。"""
    prompts = build_article_generation_prompts(
        _full_context(
            article_type={
                "article_type_code": "unknown_type_xyz",
                "article_type_name": "未知类型",
            },
            guide={
                "run_id": 501,
                "normalized_domain": "example.com",
                "site_name": "Example",
                "article_type_code": "unknown_type_xyz",
                "article_type_name": "未知类型",
                "guide_markdown": "# 结构\n\n当前骨架哨兵。\n",
            },
        )
    )
    assert "你是「未知类型」创作大师" in prompts.system
    assert "类型说明：" not in prompts.system


def test_prompt_includes_full_markdown_guide():
    """「当前信源文章骨架」段直接注入完整骨架 Markdown；guide_json 不再消费。"""
    prompts = build_article_generation_prompts(_full_context())

    # 骨架段只保留完整骨架 Markdown；元数据与「目标发布配置」重复，不再注入
    assert "## 当前信源文章骨架" in prompts.user
    skeleton_section = _section_body(prompts.user, "## 当前信源文章骨架")
    assert "当前骨架哨兵：完整骨架 Markdown。" in skeleton_section
    assert "元数据" not in skeleton_section
    assert "run_id" not in prompts.user
    assert "normalized_domain" not in prompts.user
    assert "guide_markdown" not in prompts.user
    # guide_json 已不产出也不再消费：sections 摘要与降级提示均不再出现
    assert "骨架 sections 摘要" not in prompts.user
    assert "无可用 guide_json" not in prompts.user

    # 系统提示明确要求按骨架 H2/H3 层级写作并通读 Markdown 指导
    assert "H2" in prompts.system
    assert "H3" in prompts.system
    assert "通读" in prompts.system
