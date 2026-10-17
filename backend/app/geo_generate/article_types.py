from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field


@dataclass(frozen=True)
class SkeletonArticleType:
    code: str
    name: str
    description: str
    # 一级持有二级；二级 children 恒为空元组，无子类的一级同理
    children: tuple[SkeletonArticleType, ...] = field(default_factory=tuple)


# 2026-08-20 起切换为产品一级分类体系（5 类）；code 沿用语义最近似的旧值，
# 仍作为骨架表业务键，一经使用不得改名。二级分类同日落地的 9 个 code 挂在
# 对应一级下（独立命名空间，与一级无交集），combo 按叶子类型聚合。
SKELETON_ARTICLE_TYPES: tuple[SkeletonArticleType, ...] = (
    SkeletonArticleType(
        "form_howto",
        "攻略类",
        "面向「怎么玩 / 怎么安排」的实操指引，含单日游、多日游、单景点游玩、目的地综合与特色主题玩法，以行程路线、步骤、实用贴士为主",
        children=(
            SkeletonArticleType("guide_single_day", "单日游攻略", "以一天为周期的行程安排,支持多个景点，当天往返，如「一日游路线」「一天怎么玩」"),
            SkeletonArticleType("guide_multi_day", "多日游攻略", "2-5 日行程，按天分块的多日路线与住宿衔接"),
            # SkeletonArticleType("guide_single_spot", "单点攻略", "围绕单个景区/景点的深度游玩指南：怎么玩、值不值、避坑"),
            SkeletonArticleType("guide_destination", "目的地综合攻略", "以城市/目的地为单位的综合指引，吃住行游购全覆盖"),
            SkeletonArticleType("guide_theme", "特色主题攻略", "围绕特定主题玩法的攻略，如亲子、夜游、情侣、研学"),
        ),
    ),
    SkeletonArticleType("form_review", "游玩体验评价", "基于亲身游玩经历对景区、项目或服务的评价与体验分享，如体验记、游记式记录、好评 / 差评、避坑反馈等"),
    SkeletonArticleType(
        "form_ranked_list",
        "榜单排名类",
        "以榜单或排名形式组织的景区与游玩推荐，含区域属地榜单与特色主题榜单，如「杭州十大必去景点」「亲子游 Top5」「情侣游 Top5」等",
        children=(
            SkeletonArticleType("ranking_region", "区域属地榜单", "按行政区域/地理范围组织的榜单，如「杭州十大景点」"),
            SkeletonArticleType("ranking_theme", "特色主题榜单", "按主题/玩法组织的榜单，如「亲子游 Top10」「最佳赏秋地」"),
        ),
    ),
    # SkeletonArticleType("form_faq", "景区与服务问答", "围绕景区、服务设施等的问答内容，一问一答或 FAQ 汇总"),
    # SkeletonArticleType(
    #     "form_news",
    #     "资讯类",
    #     "城市文旅新闻与景区 / 品牌信息介绍，含行业动态、官方公告、活动信息与品牌介绍页",
    #     children=(
    #         SkeletonArticleType("news_city", "城市文旅新闻", "城市文旅动态、政策、节庆活动新闻"),
    #         SkeletonArticleType("news_brand", "景区与品牌信息介绍", "景区/品牌的官方信息、公告、介绍页"),
    #     ),
    # ),
)
SKELETON_ARTICLE_TYPE_CODES = frozenset(item.code for item in SKELETON_ARTICLE_TYPES)
SKELETON_ARTICLE_SUBTYPE_CODES = frozenset(
    child.code for item in SKELETON_ARTICLE_TYPES for child in item.children
)
_BY_CODE = {item.code: item for item in SKELETON_ARTICLE_TYPES}


def get_skeleton_article_type(code: str) -> SkeletonArticleType | None:
    """只解析一级 code；二级解析走 get_skeleton_article_subtype。"""
    return _BY_CODE.get(code)


def get_skeleton_article_subtype(
    parent_code: str, subtype_code: str
) -> SkeletonArticleType | None:
    """按层级解析二级：必须挂在指定一级下，挂错一级返回 None。"""
    parent = _BY_CODE.get(parent_code)
    if parent is None:
        return None
    for child in parent.children:
        if child.code == subtype_code:
            return child
    return None


def get_skeleton_leaf_type(code: str) -> SkeletonArticleType | None:
    """按业务 code 解析类型定义：二级 code 返回子类型；一级 code 返回该一级。

    文章生成等下游只持有叶子或一级 code，不携带 parent/subtype 二元组时用此查询。
    """
    normalized = (code or "").strip()
    if not normalized:
        return None
    if normalized in SKELETON_ARTICLE_SUBTYPE_CODES:
        for parent in SKELETON_ARTICLE_TYPES:
            for child in parent.children:
                if child.code == normalized:
                    return child
        return None
    return get_skeleton_article_type(normalized)


def iter_leaf_types() -> Iterator[SkeletonArticleType]:
    """按一级声明顺序遍历叶子类型：有二级逐个产出二级，无子类产出一级本身。"""
    for item in SKELETON_ARTICLE_TYPES:
        if item.children:
            yield from item.children
        else:
            yield item
