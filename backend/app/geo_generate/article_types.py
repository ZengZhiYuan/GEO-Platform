from dataclasses import dataclass


@dataclass(frozen=True)
class SkeletonArticleType:
    code: str
    name: str
    description: str


SKELETON_ARTICLE_TYPES: tuple[SkeletonArticleType, ...] = (
    SkeletonArticleType("form_howto", "攻略类", "面向「怎么做 / 怎么玩 / 怎么办」的实操指南，以步骤、路线、方法为主，如旅游攻略、使用教程、避坑指南"),
    SkeletonArticleType("form_explainer", "科普解释类", "解释概念、原理、背景知识，回答「是什么 / 为什么」，不以操作步骤为主"),
    SkeletonArticleType("form_ranked_list", "排名类", "有明确名次或榜单结构的内容，如 Top10、排行榜、十大 XX"),
    SkeletonArticleType("form_roundup", "盘点推荐类", "无严格名次的集合式盘点或推荐清单，如「值得去的 XX」「XX 合集」"),
    SkeletonArticleType("form_compare", "对比类", "两个及以上品牌 / 产品 / 方案的对比分析，如「A vs B」「XX 和 XX 哪个好」"),
    SkeletonArticleType("form_review", "评测体验类", "基于亲身体验或实测对单一对象的评价，如测评、开箱、体验记、住后感"),
    SkeletonArticleType("form_faq", "问答类", "问答结构内容，一问一答或 FAQ 汇总，含知乎式提问与回答页"),
    SkeletonArticleType("form_news", "资讯报道类", "具时效性的新闻报道、行业动态、事件进展"),
    SkeletonArticleType("form_notice", "公告通知类", "官方公告、通知、政策发布、营业 / 活动安排等正式告知"),
    SkeletonArticleType("form_product_spec", "产品服务详情类", "产品或服务的详情介绍页，如产品页、服务说明、价格 / 参数 / 预订页"),
    SkeletonArticleType("form_case", "案例叙事类", "以具体案例或个人经历叙事为主，如游记、案例复盘、故事分享"),
    SkeletonArticleType("form_opinion", "观点分析类", "作者观点、评论、趋势分析、行业洞察"),
)
SKELETON_ARTICLE_TYPE_CODES = frozenset(item.code for item in SKELETON_ARTICLE_TYPES)
_BY_CODE = {item.code: item for item in SKELETON_ARTICLE_TYPES}

# 各文章类型先验 section role（SPEC §9）：只作为 JSON 合成 Prompt 的内部结构参考，
# 不进入 v2 guide_json，也不约束输出枚举
TYPE_PRIOR_ROLES: dict[str, tuple[str, ...]] = {
    "form_howto": ("hook", "steps", "cautions", "faq"),
    "form_explainer": ("definition", "opinion", "cautions", "faq"),
    "form_ranked_list": ("criteria", "list_item_pattern", "closing"),
    "form_roundup": ("hook", "list_item_pattern", "closing"),
    "form_compare": ("hook", "comparison", "cautions"),
    "form_review": ("hook", "review_dims", "closing"),
    "form_faq": ("faq",),
    "form_news": ("news_lead", "opinion", "closing"),
    "form_notice": ("notice", "cautions"),
    "form_product_spec": ("hook", "specs", "faq"),
    "form_case": ("case_story", "closing"),
    "form_opinion": ("opinion", "cautions", "closing"),
}


def prior_roles_for(code: str) -> tuple[str, ...]:
    """返回给定文章类型 code 的先验 section role 元组；未知类型返回空元组。"""
    return TYPE_PRIOR_ROLES.get(code, ())


def get_skeleton_article_type(code: str) -> SkeletonArticleType | None:
    return _BY_CODE.get(code)
