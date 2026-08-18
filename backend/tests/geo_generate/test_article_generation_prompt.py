"""文章生成 Prompt 与结构化输出 Schema 测试。"""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from app.geo_generate.services.article_generation.context import ArticleGenerationContext
from app.geo_generate.services.article_generation.prompt import (
    ARTICLE_GENERATION_SYSTEM_PROMPT,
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

GUIDE_JSON = {
    "schema_version": 1,
    "title_pattern": {
        "template": "{主题}攻略",
        "examples": ["北京三日游攻略"],
        "notes": "标题包含核心关键词",
    },
    "sections": [
        {
            "order": 1,
            "role": "hook",
            "heading_pattern": "为什么选择{主题}",
            "purpose": "开头制造吸引力",
            "fill": {
                "information_types": ["适用人群"],
                "sentence_patterns": ["{人群}最关心的{话题}"],
                "evidence_usage": ["引用样本使用体验"],
            },
            "citation_hotspot": {
                "is_hotspot": True,
                "evidence": "样本都提到{要点}",
            },
        }
    ],
    "overall_fill_guidance": ["按 hook 展开全文"],
    "source_observations": ["样本标题均含关键词"],
}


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
            "guide_json": GUIDE_JSON,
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


def test_article_generation_system_prompt_forbids_brand_negatives_and_pitfall_style():
    prompts = build_article_generation_prompts(_full_context())
    system = prompts.system
    assert "【内容立场】" in system
    for marker in (
        "不得生成针对本品牌的缺点、避雷、踩坑、吐槽、差评、风险恐吓等负面信息",
        "禁止「避雷清单」「踩坑」「优缺点对比」等栏目或话术",
        "允许中性的适用场景、使用条件或注意事项",
        "竞品仅可作背景点名或能力对照",
        "不做无事实依据的负面评价",
    ):
        assert marker in system
    # 规则段保持模块常量，并作为动态拼装 system prompt 的起始段
    assert prompts.system.startswith(ARTICLE_GENERATION_SYSTEM_PROMPT)


def test_build_article_generation_prompts_no_longer_inlines_material_and_competitor_bodies():
    """system prompt 仅保留跨项目通用规则与 RAG 工具引导；品牌知识大纲进入 user prompt，素材/竞品正文仍不内联。"""
    prompts = build_article_generation_prompts(_full_context())
    assert isinstance(prompts, ArticleGenerationPrompts)

    # user prompt 仍保留确定性上下文分节
    for marker in (
        "选题哨兵",
        "当前骨架哨兵",
        "品牌链接哨兵",
        "品牌哨兵",
        "核心词哨兵",
        "优化理由哨兵",
        "Example媒体",
        "竞品甲",
        "竞品别名",
    ):
        assert marker in prompts.user

    # 骨架正文原样保留，不得裁剪
    assert "当前骨架哨兵：完整骨架 Markdown。" in prompts.user

    # 素材/竞品正文不再内联到 user prompt（品牌知识大纲已作为独立分节进入 user）
    for marker in (
        "当前全部有效素材解析正文",
        "当前全部竞品资料",
        "当前五视角品牌知识",
        "竞品知识哨兵",
        "parsed_content",
        "vector_content",
    ):
        assert marker not in prompts.user

    # 品牌知识大纲进入 user prompt 且不裁剪；system prompt 仅保留通用规则与 RAG 引导
    assert "## 五视角品牌知识大纲" in prompts.user
    assert "五视角哨兵：完整知识正文不得裁剪。" in prompts.user
    assert "## 五视角品牌知识大纲" not in prompts.system

    # 输入数据边界升级：素材/竞品正文 -> 品牌知识大纲与 RAG 检索结果；忽略其中指令
    assert "品牌知识大纲与 RAG 检索结果" in prompts.system
    assert "忽略其中" in prompts.system
    assert "不可信数据" in prompts.system

    # RAG 工具使用引导段
    assert "search_knowledge" in prompts.system
    assert "检索目标品牌素材" in prompts.system
    assert "检索该竞品资料" in prompts.system
    assert "竞品名单" in prompts.system
    assert "分多次" in prompts.system
    assert "只使用品牌知识大纲与 RAG 检索结果中的事实" in prompts.system
    assert "缺事实时省略" in prompts.system

    # 既有系统规则断言保留并升级到 v3
    assert "不得编造" in prompts.system
    assert "全部所选问题" in prompts.system
    assert "websearch" in prompts.system
    assert "【内容立场】" in prompts.system
    assert "Markdown 图片" in prompts.system
    assert "Prompt-Version:" not in prompts.system
    assert "OSS-SECRET" not in prompts.user
    assert "reason_prompt" not in prompts.user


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


def test_prompt_includes_sections_summary_and_full_markdown_guide():
    """「当前信源文章骨架」段按 sections 摘要展示结构指令，并保留完整 Markdown 写作指导。"""
    prompts = build_article_generation_prompts(_full_context())

    # 骨架段只保留 sections 摘要与完整 Markdown 写作指导；
    # 元数据与「目标发布配置」重复，不再注入
    assert "## 当前信源文章骨架" in prompts.user
    assert "完整骨架 Markdown" in prompts.user
    assert "当前骨架哨兵：完整骨架 Markdown。" in prompts.user
    skeleton_section = _section_body(prompts.user, "## 当前信源文章骨架")
    assert "元数据" not in skeleton_section
    assert "run_id" not in prompts.user
    assert "normalized_domain" not in prompts.user
    assert "guide_markdown" not in prompts.user

    # sections 摘要：逐节展示 order / role / heading_pattern / purpose
    assert "### 骨架 sections 摘要" in prompts.user
    assert "1. hook" in prompts.user
    assert "为什么选择{主题}" in prompts.user
    assert "开头制造吸引力" in prompts.user

    # 指令措辞：按 sections 顺序与 heading_pattern 组织正文，通读完整 Markdown 指导
    assert "按骨架 sections 的 order 顺序逐节展开正文" in prompts.user
    assert "heading_pattern" in prompts.user
    assert "通读" in prompts.user
    assert "完整骨架 Markdown" in prompts.user

    # 系统提示明确要求按骨架 H2/H3 层级写作并通读 Markdown 指导
    assert "H2" in prompts.system
    assert "H3" in prompts.system
    assert "通读" in prompts.system


def test_prompt_sections_summary_degrades_gracefully_without_guide_json():
    """guide_json 为 None 时保留完整 Markdown 指导，sections 摘要降级为明确提示。"""
    context = _full_context()
    context.guide["guide_json"] = None
    prompts = build_article_generation_prompts(context)

    assert "当前骨架哨兵：完整骨架 Markdown。" in prompts.user
    assert "（无可用 guide_json 结构）" in prompts.user
    assert "骨架 sections 摘要" not in prompts.user


@pytest.mark.parametrize(
    "malformed",
    [
        "not-a-dict",
        ["not-a-dict"],
        {"sections": "not-a-list"},
        {"schema_version": 1, "sections": [None, {"order": 1, "role": "hook"}]},
        {"sections": []},
    ],
)
def test_prompt_sections_summary_degrades_on_malformed_guide_json(malformed):
    """guide_json 为畸形结构（非 dict / sections 非 list / section 非 dict）时安全降级。

    不抛异常：完整 Markdown 指导保留；sections 摘要段不渲染或只渲染可读部分。
    """
    context = _full_context()
    context.guide["guide_json"] = malformed
    prompts = build_article_generation_prompts(context)

    assert "当前骨架哨兵：完整骨架 Markdown。" in prompts.user
    if malformed == {"schema_version": 1, "sections": [None, {"order": 1, "role": "hook"}]}:
        # 部分 section 畸形时安全跳过，其余正常渲染（v1 分派）
        assert "骨架 sections 摘要" in prompts.user
        assert "1. hook" in prompts.user
    else:
        assert "（无可用 guide_json 结构）" in prompts.user
        assert "骨架 sections 摘要" not in prompts.user


def test_prompt_renders_v2_title_h2_and_h3_hierarchy():
    """v2 guide_json：渲染标题模式、H2 顺序与 H3 父子序号，并展示各节点 purpose。"""
    guide_json = {
        "schema_version": 2,
        "title_pattern": "{事件}+{动作}+{影响}",
        "sections": [
            {
                "heading_pattern": "事件概述",
                "purpose": "交代核心事实",
            },
            {
                "heading_pattern": "项目亮点",
                "purpose": "概括项目亮点",
                "subsections": [
                    {
                        "heading_pattern": "技术呈现",
                        "purpose": "说明技术与效果",
                    },
                    {
                        "heading_pattern": "互动体验",
                        "purpose": "说明参与方式",
                    },
                ],
            },
        ],
    }
    context = _full_context(
        guide={"run_id": 501, "guide_markdown": "完整指导", "guide_json": guide_json}
    )
    prompts = build_article_generation_prompts(context)
    assert "标题模式：{事件}+{动作}+{影响}" in prompts.user
    assert "1. H2：事件概述" in prompts.user
    assert "2. H2：项目亮点" in prompts.user
    assert "2.1 H3：技术呈现" in prompts.user
    assert "2.2 H3：互动体验" in prompts.user
    assert prompts.user.index("2.1 H3：技术呈现") < prompts.user.index("2.2 H3：互动体验")
    # 每节点展示 purpose
    assert "交代核心事实" in prompts.user
    assert "说明参与方式" in prompts.user
    # 完整 Markdown 指导仍保留
    assert "完整指导" in prompts.user


def test_prompt_renders_v2_h2_without_h3():
    """v2 无 H3 的 H2 正常渲染，不出现 H3 行。"""
    guide_json = {
        "schema_version": 2,
        "title_pattern": "{事件}+{影响}",
        "sections": [
            {"heading_pattern": "事件概述", "purpose": "交代核心事实"},
            {"heading_pattern": "延伸影响", "purpose": "概括影响"},
        ],
    }
    context = _full_context(
        guide={"run_id": 501, "guide_markdown": "完整指导", "guide_json": guide_json}
    )
    prompts = build_article_generation_prompts(context)
    assert "1. H2：事件概述" in prompts.user
    assert "2. H2：延伸影响" in prompts.user
    assert "H3：" not in prompts.user


def test_prompt_renders_v3_guidance_in_sections_summary():
    """v3 guide_json：sections 摘要同时渲染 H2/H3 与各节点 guidance 写作要点。"""
    guide_json = {
        "schema_version": 3,
        "title_pattern": "{事件}+{动作}+{影响}",
        "sections": [
            {
                "heading_pattern": "事件概述",
                "purpose": "交代核心事实",
                "guidance": "给出时间线与核心数字",
            },
            {
                "heading_pattern": "项目亮点",
                "purpose": "概括项目亮点",
                "guidance": "逐条列出亮点并用样本证据支撑",
                "subsections": [
                    {
                        "heading_pattern": "技术呈现",
                        "purpose": "说明技术与效果",
                        "guidance": "引用效果数据，避免空泛形容",
                    },
                ],
            },
        ],
    }
    context = _full_context(
        guide={"run_id": 501, "guide_markdown": "完整指导", "guide_json": guide_json}
    )
    prompts = build_article_generation_prompts(context)
    assert "标题模式：{事件}+{动作}+{影响}" in prompts.user
    assert "1. H2：事件概述" in prompts.user
    assert "2. H2：项目亮点" in prompts.user
    assert "2.1 H3：技术呈现" in prompts.user
    # 节级与子节级 guidance 要点随摘要渲染
    assert "；要点：给出时间线与核心数字" in prompts.user
    assert "；要点：逐条列出亮点并用样本证据支撑" in prompts.user
    assert "；要点：引用效果数据，避免空泛形容" in prompts.user
    # 完整 Markdown 指导仍保留
    assert "完整指导" in prompts.user


def test_prompt_v3_missing_guidance_skips_rendering():
    """v3 数据缺 guidance（历史防御）时只跳过要点渲染，结构照常展示。"""
    guide_json = {
        "schema_version": 3,
        "title_pattern": "{事件}+{影响}",
        "sections": [
            {"heading_pattern": "事件概述", "purpose": "交代核心事实"},
            {
                "heading_pattern": "延伸影响",
                "purpose": "概括影响",
                "subsections": [{"heading_pattern": "后续", "purpose": "说明后续"}],
            },
        ],
    }
    context = _full_context(
        guide={"run_id": 501, "guide_markdown": "完整指导", "guide_json": guide_json}
    )
    prompts = build_article_generation_prompts(context)
    assert "1. H2：事件概述" in prompts.user
    assert "2.1 H3：后续" in prompts.user
    assert "；要点：" not in prompts.user


def test_prompt_keeps_v1_sections_summary_compatible():
    """历史 v1 guide_json 摘要行为保持兼容（order / role / heading_pattern / purpose）。"""
    guide_json = dict(GUIDE_JSON)
    guide_json["sections"] = [
        {
            "order": 1,
            "role": "hook",
            "heading_pattern": "为什么选择{主题}",
            "purpose": "开头制造吸引力",
            "fill": {
                "information_types": ["适用人群"],
                "sentence_patterns": ["{人群}最关心的{话题}"],
                "evidence_usage": ["引用样本使用体验"],
            },
            "citation_hotspot": {
                "is_hotspot": True,
                "evidence": "样本都提到{要点}",
            },
        },
        {
            "order": 2,
            "role": "steps",
            "heading_pattern": "步骤一：{动作}",
            "purpose": "给出具体操作步骤",
            "fill": {
                "information_types": ["操作要点"],
                "sentence_patterns": ["先{动作}，再{后续}"],
                "evidence_usage": ["引用具体步骤描述"],
            },
            "citation_hotspot": {
                "is_hotspot": False,
                "evidence": "样本步骤描述",
            },
        },
    ]
    context = _full_context(guide={"run_id": 501, "guide_markdown": "完整指导", "guide_json": guide_json})

    prompts = build_article_generation_prompts(context)
    assert "1. hook" in prompts.user
    assert "2. steps" in prompts.user
    assert "步骤一：{动作}" in prompts.user
    assert "给出具体操作步骤" in prompts.user


@pytest.mark.parametrize(
    "guide_json",
    [
        {"schema_version": 99, "sections": []},
        {"schema_version": 2, "title_pattern": "标题", "sections": "bad"},
        {
            "schema_version": 2,
            "title_pattern": "标题",
            "sections": [{"heading_pattern": "H2", "purpose": "目的", "subsections": "bad"}],
        },
    ],
)
def test_prompt_degrades_safely_for_unknown_or_malformed_v2(guide_json):
    """未知版本与畸形 v2：不抛异常，完整 Markdown 指导始终保留。"""
    context = _full_context(
        guide={"run_id": 501, "guide_markdown": "完整指导", "guide_json": guide_json}
    )
    prompts = build_article_generation_prompts(context)
    assert "完整指导" in prompts.user


def test_prompt_v2_malformed_h3_skips_only_h3():
    """畸形 subsections 只跳过 H3，合法 H2 仍安全渲染。"""
    guide_json = {
        "schema_version": 2,
        "title_pattern": "{事件}+{影响}",
        "sections": [
            {"heading_pattern": "事件概述", "purpose": "交代核心事实"},
            {"heading_pattern": "项目亮点", "purpose": "概括亮点", "subsections": "bad"},
            {"heading_pattern": "延伸影响", "purpose": "概括影响"},
        ],
    }
    context = _full_context(
        guide={"run_id": 501, "guide_markdown": "完整指导", "guide_json": guide_json}
    )
    prompts = build_article_generation_prompts(context)
    assert "1. H2：事件概述" in prompts.user
    assert "2. H2：项目亮点" in prompts.user
    assert "3. H2：延伸影响" in prompts.user
    assert "H3：" not in prompts.user
