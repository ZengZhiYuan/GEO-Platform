"""Agent prompt template tests."""

from __future__ import annotations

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
            "reference_templates": (
                "- 核心词=杭州夜游推荐；类型=category_recommendation；"
                "场景=夜游；模板问题=杭州晚上去哪玩？"
            ),
            "limit": "5",
        },
    )

    assert version == "1.3.0"
    assert "输出字段：groups（数组，每项含 core_keyword、questions" in user_prompt
    assert "每个核心词的问题数量上限：5" in user_prompt
    assert "核心词是问题归类标签" in user_prompt
    assert "不要为了覆盖核心词而把核心词原样、生硬地塞进 prompt_text" in user_prompt
    assert "像真实用户在 AI 应用中的简短自然提问" in user_prompt
