from dataclasses import dataclass


@dataclass(frozen=True)
class SkeletonArticleType:
    code: str
    name: str
    description: str


# 2026-08-20 起切换为产品一级分类体系（5 类）；code 沿用语义最近似的旧值，
# 仍作为骨架表业务键，一经使用不得改名。二级分类后续扩展，当前不落库。
SKELETON_ARTICLE_TYPES: tuple[SkeletonArticleType, ...] = (
    SkeletonArticleType("form_howto", "攻略类", "面向「怎么玩 / 怎么安排」的实操指引，含单日游、多日游、单景点游玩、目的地综合与特色主题玩法，以行程路线、步骤、实用贴士为主"),
    SkeletonArticleType("form_review", "游玩体验评价", "基于亲身游玩经历对景区、项目或服务的评价与体验分享，如体验记、游记式记录、好评 / 差评、避坑反馈等"),
    SkeletonArticleType("form_ranked_list", "榜单排名类", "以榜单或排名形式组织的景区与游玩推荐，含区域属地榜单与特色主题榜单，如「杭州十大必去景点」「亲子游 Top5」「情侣游 Top5」等"),
    SkeletonArticleType("form_faq", "景区与服务问答", "围绕景区、服务设施等的问答内容，一问一答或 FAQ 汇总"),
    SkeletonArticleType("form_news", "资讯类", "城市文旅新闻与景区 / 品牌信息介绍，含行业动态、官方公告、活动信息与品牌介绍页"),
)
SKELETON_ARTICLE_TYPE_CODES = frozenset(item.code for item in SKELETON_ARTICLE_TYPES)
_BY_CODE = {item.code: item for item in SKELETON_ARTICLE_TYPES}


def get_skeleton_article_type(code: str) -> SkeletonArticleType | None:
    return _BY_CODE.get(code)
