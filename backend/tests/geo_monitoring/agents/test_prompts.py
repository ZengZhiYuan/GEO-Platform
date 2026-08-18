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


def test_classify_recommendation_prompt_defines_intent_boundaries():
    system_prompt, user_prompt, version = render_prompt(
        "classify_recommendation",
        {"answer_text": "值得优先选择。", "platform_code": "deepseek"},
    )

    assert version == "1.1.0"
    assert "不要假定具体品牌" in system_prompt
    assert "strong_recommend" in user_prompt
    assert "明确劝退或否定" in user_prompt
    assert "最小充分依据" in user_prompt


def test_assess_risk_prompt_uses_only_deterministic_metric_summary():
    system_prompt, user_prompt, version = render_prompt(
        "assess_risk",
        {
            "metrics_summary": (
                "valid_answers=10; brand_visibility=0.5; citation_rate=0.2; "
                "recommendation_rate=0.3; competitor_gap=-0.1"
            )
        },
    )

    assert version == "1.1.0"
    assert "仅依据输入的指标摘要" in system_prompt
    assert "不把缺失值当作 0" in user_prompt
    assert "不得补充指标之外的原因" in user_prompt


def test_generate_insights_prompt_preserves_metrics_and_prioritizes_actions():
    system_prompt, user_prompt, version = render_prompt(
        "generate_insights",
        {
            "metrics_summary": (
                "valid_answers=10; brand_visibility=0.5; citation_rate=0.2; "
                "recommendation_rate=0.3; competitor_gap=-0.1"
            ),
            "platform_code": "deepseek",
        },
    )

    assert version == "1.1.0"
    assert "不得重算或修改确定性指标" in system_prompt
    assert "P0" in user_prompt and "P1" in user_prompt and "P2" in user_prompt
    assert "信息不足时减少条目" in user_prompt
    assert "不得虚构信源" in user_prompt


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
