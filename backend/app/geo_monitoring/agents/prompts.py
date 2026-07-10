"""Agent Prompt 模板与版本管理。"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class PromptTemplate:
    key: str
    version: str
    system: str
    user: str


PROMPT_TEMPLATES: dict[str, PromptTemplate] = {
    "classify_recommendation": PromptTemplate(
        key="classify_recommendation",
        version="1.0.0",
        system=(
            "你是 AI 应用监测分析助手。判断回答是否推荐目标品牌。"
            "只输出符合 JSON Schema 的 JSON，不要输出其它内容。"
        ),
        user=(
            "回答文本：\n{answer_text}\n\n"
            "输出字段：intent(strong_recommend|recommend|neutral|not_recommend|unclear)、"
            "confidence(0-1)、evidence。"
        ),
    ),
    "assess_risk": PromptTemplate(
        key="assess_risk",
        version="1.0.0",
        system=(
            "你是 AI 应用监测分析助手。根据指标摘要评估品牌在该平台的风险。"
            "只输出符合 JSON Schema 的 JSON，不要输出其它内容。"
        ),
        user=(
            "指标摘要：\n{metrics_summary}\n\n"
            "输出字段：level(low|medium|high)、topics(字符串数组)、summary。"
        ),
    ),
    "generate_insights": PromptTemplate(
        key="generate_insights",
        version="1.0.0",
        system=(
            "你是 AI 应用监测分析助手。根据平台指标生成改进洞察。"
            "只输出符合 JSON Schema 的 JSON，不要输出其它内容。"
        ),
        user=(
            "平台：{platform_code}\n"
            "指标摘要：\n{metrics_summary}\n\n"
            "输出字段：platform_summary、key_gaps(字符串数组)、"
            "suggestions(数组，每项含 priority(P0|P1|P2)、title、detail)。"
        ),
    ),
    "generate_brand_words": PromptTemplate(
        key="generate_brand_words",
        version="1.0.0",
        system=(
            "你是 AI 应用监测配置助手。根据品牌与行业信息生成监测品牌词候选。"
            "只输出符合 JSON Schema 的 JSON，不要输出其它内容。"
        ),
        user=(
            "品牌名称：{brand_name}\n"
            "行业/品类：{category}\n"
            "官网：{official_domain}\n"
            "数量上限：{limit}\n\n"
            "输出字段：brand_words（字符串数组，去重，首项应包含完整品牌名）。"
        ),
    ),
    "generate_competitors": PromptTemplate(
        key="generate_competitors",
        version="1.0.0",
        system=(
            "你是 AI 应用监测配置助手。根据目标品牌与行业信息生成竞品候选。"
            "只输出符合 JSON Schema 的 JSON，不要输出其它内容。"
        ),
        user=(
            "目标品牌：{brand_name}\n"
            "行业/品类：{category}\n"
            "区域：{region}\n"
            "数量上限：{limit}\n\n"
            "输出字段：competitors（数组，每项含 brand_name、competitor_words、"
            "official_domain 可为 null）。不得包含目标品牌本身。"
        ),
    ),
    "generate_questions": PromptTemplate(
        key="generate_questions",
        version="1.3.0",
        system=(
            "你是 AI 应用监测配置助手。根据品牌、行业、区域、竞品与问题词库模板参考，"
            "生成用于 AI 平台监测的真实用户自然提问候选。"
            "核心词只用于问题归类和选题约束，不是必须出现在问题文本中的关键词。"
            "只输出符合 JSON Schema 的 JSON，不要输出其它内容。"
        ),
        user=(
            "品牌名称：{brand_name}\n"
            "适用行业：{industry}\n"
            "区域：{region}\n"
            "竞品：{competitors}\n"
            "是否使用模板参考：{is_use_model}\n"
            "模板参考（来自 geo_prompt_library，按核心词分组各选 1 条）：\n"
            "{reference_templates}\n"
            "每个核心词的问题数量上限：{limit}\n\n"
            "输出字段：groups（数组，每项含 core_keyword、questions（数组，"
            "每项含 prompt_text、prompt_type））。prompt_type 只能是 "
            "brand_sentiment|brand_info|category_sentiment|"
            "competitor_comparison|category_recommendation 之一。\n"
            "生成规则：\n"
            "1. 若提供了模板参考，每个 group 对应参考中的一个核心词，"
            "围绕该核心词生成 {limit} 条语义相似但不照搬原文的问题；"
            "groups 数量与参考的核心词数量一致，不得编造参考中不存在的核心词。\n"
            "2. 若未提供模板参考，按你归纳的核心词分组，每个 group 生成 {limit} 条问题。\n"
            "3. 核心词是问题归类标签；基于某条模板参考生成时，"
            "core_keyword 字段沿用该参考行的核心词。"
            "不要为了覆盖核心词而把核心词原样、生硬地塞进 prompt_text。\n"
            "4. prompt_text 要像真实用户在 AI 应用中的简短自然提问，"
            "只表达一个清晰意图，语句必须通顺；prompt_text 中不要出现 "
            "core_keyword、prompt_type、核心词等字段名或标签说明。\n"
            "5. 请结合当前品牌、区域与竞品替换模板中的对象，"
            "不要照搬模板中的其他品牌名；仅在自然需要时写入品牌名、区域或竞品。"
        ),
    ),
    "generate_core_keyword_questions": PromptTemplate(
        key="generate_core_keyword_questions",
        version="1.0.0",
        system=(
            "你是 AI 应用监测配置助手。根据给定核心词，"
            "生成用于 AI 平台监测的真实用户自然提问候选。"
            "只输出符合 JSON Schema 的 JSON，不要输出其它内容。"
        ),
        user=(
            "核心词：{core_keyword}\n"
            "适用行业：{industry}\n"
            "问题数量上限：{limit}\n\n"
            "输出字段：groups（数组，含 1 个 group，"
            "其 core_keyword 为传入的核心词，"
            "questions 含 {limit} 条；每项含 prompt_text、prompt_type）。"
            "prompt_type 只能是 "
            "brand_sentiment|brand_info|category_sentiment|"
            "competitor_comparison|category_recommendation 之一，"
            "由你根据核心词语义判断归类。\n"
            "生成规则：\n"
            "1. 围绕核心词从不同角度（介绍、评价、推荐、对比等）"
            "生成 {limit} 条语义多样的自然提问。\n"
            "2. prompt_text 要像真实用户在 AI 应用中的简短自然提问，"
            "只表达一个清晰意图，语句必须通顺；"
            "不要出现 core_keyword、prompt_type 等字段名或标签说明。\n"
            "3. 核心词是问题归类标签；"
            "不要为了覆盖核心词而把它原样、生硬地塞进 prompt_text。"
        ),
    ),
    "cluster_evaluation_tags": PromptTemplate(
        key="cluster_evaluation_tags",
        version="1.0.0",
        system=(
            "你是 AI 应用监测分析助手。根据用户问题与多条平台回答，"
            "归纳高频评价标签（如演出质量、性价比、交通便利等）。"
            "只输出符合 JSON Schema 的 JSON，不要输出其它内容。"
        ),
        user=(
            "监测问题：{prompt_text}\n"
            "回答数量：{answer_count}\n"
            "标签数量上限：{limit}\n\n"
            "回答列表（方括号内为 answer_index）：\n{answer_snippets}\n\n"
            "输出字段：items（数组，每项含 tag、answer_indexes）。"
            "answer_indexes 为命中该标签的回答索引，必须来自上方列表。"
        ),
    ),
}

REPAIR_PROMPT_VERSION = "1.0.0"
REPAIR_SYSTEM_PROMPT = (
    "你是 JSON 修复助手。根据校验错误修正输出，使其满足给定 JSON Schema。"
    "只输出合法 JSON，不要输出其它内容。"
)
REPAIR_USER_TEMPLATE = (
    "原始输出：\n{raw_text}\n\n"
    "校验错误：\n{validation_errors}\n\n"
    "目标 Schema：\n{schema_hint}\n\n"
    "请输出修正后的 JSON。"
)


# 按模板键获取 Prompt 模板定义
def get_prompt_template(template_key: str) -> PromptTemplate:
    try:
        return PROMPT_TEMPLATES[template_key]
    except KeyError as exc:
        raise KeyError(f"unknown prompt template: {template_key}") from exc


def render_prompt(template_key: str, variables: dict[str, str]) -> tuple[str, str, str]:
    """渲染 Prompt，返回 (system_prompt, user_prompt, prompt_version)。"""
    template = get_prompt_template(template_key)
    try:
        user_prompt = template.user.format(**variables)
    except KeyError as exc:
        raise KeyError(
            f"missing prompt variable {exc.args[0]} for template {template_key}"
        ) from exc
    return template.system, user_prompt, template.version
