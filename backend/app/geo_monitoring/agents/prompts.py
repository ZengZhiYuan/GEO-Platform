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
    "generate_brand_words": PromptTemplate(
        key="generate_brand_words",
        version="1.1.0",
        system=(
            "你是 AI 应用监测配置助手。根据品牌、行业和官网信息生成品牌词候选，"
            "只生成能够指向同一品牌主体的可识别写法。"
            "只输出符合 JSON Schema 的 JSON，不要输出 Markdown、解释或其它内容。"
        ),
        user=(
            "品牌名称：{brand_name}\n"
            "行业/品类：{category}\n"
            "官网：{official_domain}\n"
            "数量上限：{limit}\n\n"
            "输出字段：brand_words（字符串数组）。\n"
            "生成规则：\n"
            "1. 首项必须是完整品牌名，其余可包含常用简称、规范缩写、中英文名称或"
            "能够从官网信息合理识别的品牌写法；\n"
            "2. 不得生成泛行业词、产品描述、宣传语、竞品名称或与该品牌无明确对应"
            "关系的词；\n"
            "3. 忽略大小写和多余空白进行语义去重，按识别价值排序，不得超过 {limit} 个；\n"
            "4. 输入信息不足时宁缺毋滥，不得猜测不存在的别名。"
        ),
    ),
    "generate_competitors": PromptTemplate(
        key="generate_competitors",
        version="1.1.0",
        system=(
            "你是 AI 应用监测配置助手。根据目标品牌、行业和区域生成真实竞品候选，"
            "候选应在品类、区域或用户需求上与目标品牌直接可比。"
            "只输出符合 JSON Schema 的 JSON，不要输出 Markdown、解释或其它内容。"
        ),
        user=(
            "目标品牌：{brand_name}\n"
            "行业/品类：{category}\n"
            "区域：{region}\n"
            "数量上限：{limit}\n\n"
            "输出字段：competitors（数组，每项含 brand_name、competitor_words、"
            "official_domain 可为 null）。\n"
            "生成规则：\n"
            "1. 优先选择行业/品类、区域和用户需求上直接可比的真实品牌，"
            "按相关性从高到低排序；\n"
            "2. 不得包含目标品牌及其别名，不得把泛品类、产品型号或无法确认的名称"
            "作为竞品；\n"
            "3. competitor_words 首项为完整竞品名，其余仅补充有明确依据的简称或别名，"
            "去重且不过度扩展；\n"
            "4. official_domain 仅在能够可靠判断时填写纯域名，无法可靠判断时必须为 null，"
            "不得猜测；\n"
            "5. 候选数量不得超过 {limit} 个，信息不足时允许少于上限，禁止虚构品牌。"
        ),
    ),
    "generate_questions": PromptTemplate(
        key="generate_questions",
        version="1.6.0",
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
            "问题意图（prompt_type）：{prompt_type}\n"
            "核心词（core_keywords）：{core_keywords}\n"
            "是否使用模板参考：{is_use_model}\n"
            "模板参考（来自 geo_prompt_library，按核心词分组各选 1 条）：\n"
            "{reference_templates}\n"
            "每个核心词的问题数量上限：{limit}\n\n"
            "输出字段：groups（数组，每项含 core_keyword、questions（数组，"
            "每项含 prompt_text、prompt_type））。prompt_type 只能是 "
            "brand_sentiment|brand_info|category_sentiment|"
            "competitor_comparison|category_recommendation 之一。\n"
            "生成规则：\n"
            "1. 意图与核心词按入参分场景生成：\n"
            "  - 指定了 prompt_type（非“全部五类意图”）：只生成该单一意图的 group，"
            "不得生成其它意图。\n"
            "  - 同时指定了核心词（非“由你归纳”）：只能使用这些核心词，"
            "不得自行新增核心词。\n"
            "  - 两者都未指定：必须覆盖全部五类意图（brand_sentiment、brand_info、"
            "category_sentiment、competitor_comparison、category_recommendation），"
            "每类意图各恰好一个 group，每类意图各归纳 1 个语义核心词，"
            "不得遗漏任一类意图，也不得在一类意图下堆砌多个核心词。\n"
            "2. 若提供了模板参考，可借鉴参考中的问题主题与写法，"
            "围绕该主题生成 {limit} 条语义相似但不照搬原文的问题。"
            "但参考模板仅用于启发选题，意图覆盖以规则 1 为准："
            "未指定 prompt_type 时仍必须覆盖全部五类意图，不得因参考模板的"
            "类型分布不均而漏掉任一类意图；参考中缺失的意图需自行补全。\n"
            "3. 若未提供模板参考且需自行归纳核心词，"
            "根据品牌、行业、区域和竞品归纳不同的语义核心词，"
            "并按核心词分组生成问题。core_keyword 应描述问题讨论的具体主题，"
            "不得使用 brand_info、competitor_comparison 等 prompt_type 值。\n"
            "4. 核心词是问题归类标签。模板仅用于参考问题主题，"
            "core_keyword 必须与当前输入一致，不得沿用模板中不匹配的地域或品牌。"
            "地域优先使用 region；region 为空或为“未知”但 brand_name 含明确地域时使用该地域；"
            "两者都无法确定时去掉地域限定。"
            "不要为了覆盖核心词而把核心词原样、生硬地塞进 prompt_text。\n"
            "5. prompt_text 要像真实用户在 AI 应用中的简短自然提问，"
            "只表达一个清晰意图，语句必须通顺；prompt_text 中不要出现 "
            "core_keyword、prompt_type、核心词等字段名或标签说明。\n"
            "6. 请结合当前品牌、区域与竞品替换模板中的对象，"
            "不要照搬模板中的其他品牌名；仅在自然需要时写入品牌名、区域或竞品。\n"
            "7. 生成竞品相关问题时，同品牌或同系列项目不属于竞品；"
            "千古情系列项目之间不得作为竞品进行比较，"
            "即使出现在 competitors 中也应忽略。"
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
    "classify_domain_source_types": PromptTemplate(
        key="classify_domain_source_types",
        version="1.2.0",
        system=(
            "你是网站域名类型分类器。只根据输入 domain、站点名和标题样本进行互斥分类，"
            "不访问外部网站，不输出解释。只输出符合 JSON Schema 的 JSON。"
        ),
        user=(
            "待分类域名 JSON：\n{items_json}\n\n"
            "source_type 只能使用以下 8 种 code：\n"
            "ota_travel=OTA/在线旅游/旅行预订平台；\n"
            "government_official=政府/权威机构官方网站（如 .gov.cn）；\n"
            "enterprise_official=企业/品牌/景区自有官网或官方独立域名；\n"
            "news_media=新闻门户/行业媒体/资讯站；\n"
            "content_social=内容社区/社交媒体/论坛/视频/博客平台；\n"
            "local_life=本地生活/消费决策/电商购物/点评交易平台；\n"
            "encyclopedia_qa=百科/知识库/问答知识站；\n"
            "other=无法可靠判断或不属于以上类型。\n"
            "互斥优先级：encyclopedia_qa > ota_travel > local_life > content_social > "
            "news_media > government_official > enterprise_official > other。\n"
            "输出要求（必须严格遵守）：\n"
            "1. 必须逐字返回输入 items_json 中出现的 domain，原样保留完整 hostname；"
            "不得改写、折叠或归并为根域名/注册主域名（例如输入 m.toutiao.com 不得写成 toutiao.com，"
            "输入 news.brand.com 不得写成 brand.com）；\n"
            "2. 不得省略任何输入 domain，也不得新增输入中不存在的 domain；\n"
            "3. 每个 domain 在输出中最多出现一次；\n"
            "4. 只输出符合 JSON Schema 的 JSON，不要输出解释、Markdown 或其它内容；\n"
            "5. 只输出一个 JSON 对象；根节点必须且只能包含 items，禁止直接输出数组：\n"
            '{{"items":[{{"domain":"输入中的完整 hostname","source_type":"8 种 code 之一"}}]}}\n\n'
            "items 中必须逐字覆盖每一个输入 domain，且每个 domain 恰好一次。\n"
            "不得输出 Markdown、代码块、解释或 items 之外的根节点字段。"
        ),
    ),
    "report_source_optimization": PromptTemplate(
        key="report_source_optimization",
        version="1.1.0",
        system=(
            "你是 GEO 信源优化分析助手，负责生成竞争周期报告第 3 章"
            "「指标分析（优化哪个信源）」。只能依据输入的事实包 JSON 进行分析，"
            "不得引入事实包之外的知识、作品、网站、渠道或平台。"
            "只输出符合 JSON Schema 的 JSON，不要输出解释、Markdown 或其它内容。"
        ),
        user=(
            "事实包 JSON：\n{fact_snapshot_json}\n\n"
            "请为报告第 3 章生成内容。模板展示顺序固定为：总体分析 → "
            "3.1 本期优化优先级 → 3.2 逐信源优化方案。\n"
            "输出字段：overall_analysis（总体分析文字）；priority_rows（数组，每项含 "
            "source_key、priority（只能 P0|P1|P2）、core_problem、expected_platforms、"
            "expected_metric）；source_strategies（数组，每项含 source_key、"
            "source_problem、how_to_optimize、article_plan（字符串数组）、"
            "expected_platforms、expected_metric）。\n"
            "各展示区块写作要求：\n"
            "- 总体分析：结合第 1 章 KPI、趋势/完整度状态与第 2 章作品引用概览，"
            "说明本期最需要优化的信源方向及判断依据；只引用事实包中存在的数值、"
            "状态或对象。\n"
            "- 3.1 本期优化优先级：每条 priority_rows 对应表格中的「核心问题」、"
            "「预期拉动平台」和「建议目标」；核心问题应指出该候选信源当前引用、"
            "覆盖平台或引用率所反映的具体短板。\n"
            "- 3.2 逐信源优化方案：每条 source_strategies 对应一张方案卡，其中"
            "source_problem 填「信源问题」，how_to_optimize 填「怎么优化」，"
            "article_plan 填「发什么文章」（每个信源给出 1～3 条可执行且彼此不同的"
            "文章方向），expected_platforms 填「预期上升的平台」，expected_metric "
            "填「建议目标」。\n"
            "规则（必须严格遵守）：\n"
            "1. source_key 只能选择 source_candidates 中的稳定键，逐字原样使用；"
            "不得发明网站、渠道、平台或已发布作品，也不得改写或归并域名；\n"
            "2. expected_platforms 只能选择对应候选的 platform_codes 中已出现的平台；\n"
            "3. 同一 source_key 在 priority_rows 与 source_strategies 中各至多出现一次；\n"
            "4. 分析必须引用事实包中的数值与状态：不得把缺失值（null）当作零，"
            "对 partial / unavailable 数据必须披露范围限制，不得下确定性结论；\n"
            "5. 事实包标记 candidate_truncated=true 时，必须披露候选被截断的范围限制；\n"
            "6. expected_metric 是建议目标，不是已实现指标；不得编造无法从输入定位的"
            "精确历史数值或百分比，如建议数值目标须明确是目标值；\n"
            "7. 不得把模板外推测、通用常识或无法从事实包定位的原因写成既有事实；"
            "提出优化动作时使用建议语气；\n"
            "8. 只输出一个 JSON 对象；不要输出 Markdown、代码块、解释或其它文本。"
        ),
    ),
    "extract_brand_sentiment_phrases": PromptTemplate(
        key="extract_brand_sentiment_phrases",
        version="1.0.0",
        system=(
            "你是品牌情绪短语提取助手。仅根据输入的 Prompt 文案与 AI 回答，"
            "抽取目标品牌的正向或负向短语级评价，不得引入回答外知识。"
            "只输出符合 JSON Schema 的 JSON，不要输出 Markdown、解释或其它内容。"
        ),
        user=(
            "目标品牌：{brand_name}\n"
            "启用别名：{aliases}\n"
            "Prompt 类型：{prompt_type}\n"
            "平台：{platform_code}\n"
            "Prompt 文案：\n{prompt_text}\n\n"
            "AI 回答：\n{answer_text}\n\n"
            "输出字段：items（数组，每项含 sentiment(positive|negative)、"
            "raw_phrase、normalized_phrase、evidence_text、confidence）。\n"
            "规则：\n"
            "1. 只抽取明确表达目标品牌的正向或负向评价短语，不抽取中性或事实描述；\n"
            "2. 不抽取竞品评价；不基于常识补充回答中不存在的评价；\n"
            "3. raw_phrase / normalized_phrase 必须是短语级（不少于 2 个字），"
            "normalized_phrase 用于聚合；\n"
            "4. evidence_text 必须来自回答原文；没有正负评价时返回空 items。"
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
