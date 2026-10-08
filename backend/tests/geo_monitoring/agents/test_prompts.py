"""Agent prompt template tests."""

from __future__ import annotations

import json

from app.geo_monitoring.agents.prompts import render_prompt


def test_generate_questions_prompt_treats_core_keyword_as_category_label():
    _system_prompt, user_prompt, version = render_prompt(
        "generate_questions",
        {
            "brand_name": "杭州宋城",
            "industry": "文旅演艺",
            "region": "杭州",
            "competitors": "印象西湖",
            "is_use_model": "是",
            "prompt_type": "全部五类意图",
            "core_keywords": "由你归纳",
            "reference_templates": (
                "- 核心词=杭州夜游推荐；类型=category_recommendation；"
                "场景=夜游；模板问题=杭州晚上去哪玩？"
            ),
            "limit": "5",
        },
    )

    assert version == "1.6.0"
    assert "输出字段：groups（数组，每项含 core_keyword、questions" in user_prompt
    assert "每个核心词的问题数量上限：5" in user_prompt
    assert "核心词是问题归类标签" in user_prompt
    assert "不要为了覆盖核心词而把核心词原样、生硬地塞进 prompt_text" in user_prompt
    assert "像真实用户在 AI 应用中的简短自然提问" in user_prompt


def test_generate_questions_prompt_distinguishes_inferred_keywords_from_prompt_types():
    _system_prompt, user_prompt, _version = render_prompt(
        "generate_questions",
        {
            "brand_name": "杭州宋城",
            "industry": "文旅演艺",
            "region": "杭州",
            "competitors": "印象西湖",
            "is_use_model": "否",
            "prompt_type": "全部五类意图",
            "core_keywords": "由你归纳",
            "reference_templates": "无",
            "limit": "5",
        },
    )

    assert "每类意图各归纳 1 个语义核心词" in user_prompt
    assert "core_keyword 应描述问题讨论的具体主题" in user_prompt
    assert "不得使用 brand_info、competitor_comparison 等 prompt_type 值" in user_prompt


def test_generate_questions_prompt_ignores_qianguqing_series_as_competitors():
    _system_prompt, user_prompt, _version = render_prompt(
        "generate_questions",
        {
            "brand_name": "杭州宋城",
            "industry": "文旅演艺",
            "region": "杭州",
            "competitors": "丽江千古情、印象西湖",
            "is_use_model": "否",
            "prompt_type": "全部五类意图",
            "core_keywords": "由你归纳",
            "reference_templates": "无",
            "limit": "5",
        },
    )

    assert "同品牌或同系列项目不属于竞品" in user_prompt
    assert "千古情系列项目之间不得作为竞品进行比较" in user_prompt
    assert "即使出现在 competitors 中也应忽略" in user_prompt


def test_generate_questions_prompt_adapts_template_keyword_to_current_region():
    _system_prompt, user_prompt, _version = render_prompt(
        "generate_questions",
        {
            "brand_name": "广州千古情",
            "industry": "文旅演艺",
            "region": "未知",
            "competitors": "长隆集团、华侨城",
            "is_use_model": "是",
            "prompt_type": "全部五类意图",
            "core_keywords": "由你归纳",
            "reference_templates": (
                "- 核心词=杭州亲子游；类型=category_recommendation；"
                "场景=亲子游；模板问题=带娃去哪玩？"
            ),
            "limit": "10",
        },
    )

    assert "模板仅用于参考问题主题" in user_prompt
    assert "不得沿用模板中不匹配的地域或品牌" in user_prompt
    assert "region 为空或为“未知”但 brand_name 含明确地域时使用该地域" in user_prompt
    assert "两者都无法确定时去掉地域限定" in user_prompt


def test_generate_brand_words_prompt_limits_candidates_to_brand_variants():
    system_prompt, user_prompt, version = render_prompt(
        "generate_brand_words",
        {
            "brand_name": "杭州宋城",
            "category": "文旅演艺",
            "official_domain": "songcn.com",
            "limit": "5",
        },
    )

    assert version == "1.1.0"
    assert "只生成能够指向同一品牌主体" in system_prompt
    assert "不得生成泛行业词" in user_prompt
    assert "首项必须是完整品牌名" in user_prompt
    assert "不得超过 5 个" in user_prompt


def test_generate_competitors_prompt_requires_comparable_real_brands():
    system_prompt, user_prompt, version = render_prompt(
        "generate_competitors",
        {
            "brand_name": "杭州宋城",
            "category": "文旅演艺",
            "region": "杭州",
            "limit": "5",
        },
    )

    assert version == "1.1.0"
    assert "直接可比" in system_prompt
    assert "不得包含目标品牌及其别名" in user_prompt
    assert "无法可靠判断时必须为 null" in user_prompt
    assert "不得超过 5 个" in user_prompt


def test_report_source_optimization_prompts_are_itemized_and_business_facing():
    """规划 Prompt 只选问题与优先级；单问题 Prompt 覆盖五项业务标签且无技术状态词。"""
    from app.geo_monitoring.agents.prompts import PROMPT_TEMPLATES

    plan_prompt = PROMPT_TEMPLATES["report_source_optimization_plan"].user
    issue_prompt = PROMPT_TEMPLATES["report_source_optimization_issue"].user
    for label in ("问题", "怎么优化", "发什么文章", "预期上升平台", "建议"):
        assert label in issue_prompt
    for forbidden in ("建议目标", "partial", "completed", "query_scope"):
        assert forbidden not in plan_prompt
        assert forbidden not in issue_prompt
    assert "issue_plan" in plan_prompt
    assert "source_candidate_json" in issue_prompt
    # 平台字段必须逐字取自请求携带的允许 code 列表，禁止名称/简称/别名
    assert "{allowed_platform_codes_json}" in issue_prompt
    assert "{platform_retry_instruction}" in issue_prompt
    assert "必须非空" in issue_prompt
    assert "逐字复制" in issue_prompt
    assert "platform_name" in issue_prompt
    assert "不得输出允许列表之外" in issue_prompt
    assert PROMPT_TEMPLATES["report_source_optimization_plan"].version == "2.0.0"
    assert PROMPT_TEMPLATES["report_source_optimization_issue"].version == "2.2.0"


def test_report_source_optimization_prompt_requires_both_source_references():
    """实际渲染的 detail 指令与两个字段的信源校验保持一致。"""
    _system, prompt, version = render_prompt(
        "report_source_optimization_issue",
        {
            "global_facts_json": "{}",
            "source_candidate_json": '{"source_key":"travel.example"}',
            "issue_plan_json": '{"source_key":"travel.example","priority":"P0"}',
            "used_texts_json": "[]",
            "allowed_platform_codes_json": '["qwen"]',
            "platform_retry_instruction": "",
            "source_retry_instruction": "修正 how_to_optimize 的信源指向",
        },
    )
    assert "problem 和 how_to_optimize 必须各自" in prompt
    assert "逐字包含" in prompt
    assert "source_key" in prompt
    assert "修正 how_to_optimize 的信源指向" in prompt
    assert version == "2.2.0"


def test_classify_domain_source_types_prompt_enforces_items_root_object():
    system_prompt, user_prompt, version = render_prompt(
        "classify_domain_source_types",
        {
            "items_json": json.dumps(
                [
                    {"domain": "gsb.qybk.cn", "site_name": "示例", "title": "标题"},
                    {
                        "domain": "foyochinatrip.com",
                        "site_name": "示例2",
                        "title": "标题2",
                    },
                ],
                ensure_ascii=False,
            )
        },
    )

    assert version == "1.2.0"
    assert "根节点必须且只能包含 items" in user_prompt
    assert "禁止直接输出数组" in user_prompt
    assert "完整 hostname" in user_prompt
    assert "恰好一次" in user_prompt
    assert "不得输出 Markdown" in user_prompt
    assert "gsb.qybk.cn" in user_prompt
    assert "foyochinatrip.com" in user_prompt
