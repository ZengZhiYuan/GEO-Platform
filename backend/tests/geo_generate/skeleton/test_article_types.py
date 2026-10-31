import app.geo_generate.article_types as article_types_module

from app.geo_generate.article_types import (
    SKELETON_ARTICLE_SUBTYPE_CODES,
    SKELETON_ARTICLE_TYPE_CODES,
    SKELETON_ARTICLE_TYPES,
    get_skeleton_article_subtype,
    get_skeleton_article_type,
    get_skeleton_leaf_type,
    iter_leaf_types,
)

EXPECTED = [
    ("form_howto", "攻略类"),
    ("form_review", "游玩体验评价"),
    ("form_ranked_list", "榜单排名类"),
    ("form_faq", "景区与服务问答"),
    ("form_news", "资讯类"),
]

# SPEC 附录 A：二级分类清单（一级 code, 二级 code, 二级名）
EXPECTED_SUBTYPES = [
    ("form_howto", "guide_single_day", "单日游攻略"),
    ("form_howto", "guide_multi_day", "多日游攻略"),
    ("form_howto", "guide_single_spot", "单点攻略"),
    ("form_howto", "guide_destination", "目的地综合攻略"),
    ("form_howto", "guide_theme", "特色主题攻略"),
    ("form_ranked_list", "ranking_region", "区域属地榜单"),
    ("form_ranked_list", "ranking_theme", "特色主题榜单"),
    ("form_news", "news_city", "城市文旅新闻"),
    ("form_news", "news_brand", "景区与品牌信息介绍"),
]


def test_article_type_catalog_matches_spec():
    assert [(item.code, item.name) for item in SKELETON_ARTICLE_TYPES] == EXPECTED
    assert SKELETON_ARTICLE_TYPE_CODES == frozenset(code for code, _ in EXPECTED)
    assert all(item.description.strip() for item in SKELETON_ARTICLE_TYPES)
    assert get_skeleton_article_type("form_howto").name == "攻略类"
    assert get_skeleton_article_type("unknown") is None


def test_article_type_children_match_spec():
    children = {
        item.code: [(child.code, child.name) for child in item.children]
        for item in SKELETON_ARTICLE_TYPES
    }
    assert children["form_howto"] == [
        (code, name)
        for parent, code, name in EXPECTED_SUBTYPES
        if parent == "form_howto"
    ]
    assert children["form_ranked_list"] == [
        (code, name)
        for parent, code, name in EXPECTED_SUBTYPES
        if parent == "form_ranked_list"
    ]
    assert children["form_news"] == [
        (code, name)
        for parent, code, name in EXPECTED_SUBTYPES
        if parent == "form_news"
    ]
    # 无子类一级：children 为空元组，阶段 B 对其跳过二级判定
    assert children["form_review"] == []
    assert children["form_faq"] == []
    # 二级自身不再挂子类
    assert all(
        not child.children for item in SKELETON_ARTICLE_TYPES for child in item.children
    )
    assert all(
        child.description.strip()
        for item in SKELETON_ARTICLE_TYPES
        for child in item.children
    )


def test_get_skeleton_article_subtype():
    hit = get_skeleton_article_subtype("form_howto", "guide_single_day")
    assert hit is not None
    assert hit.name == "单日游攻略"
    # 挂错一级返回 None
    assert get_skeleton_article_subtype("form_news", "guide_single_day") is None
    # 未知 code 返回 None
    assert get_skeleton_article_subtype("form_howto", "unknown") is None
    assert get_skeleton_article_subtype("unknown", "guide_single_day") is None
    # 无子类一级任何二级均不命中
    assert get_skeleton_article_subtype("form_review", "guide_single_day") is None


def test_subtype_namespace_disjoint_from_type_namespace():
    assert SKELETON_ARTICLE_SUBTYPE_CODES == frozenset(
        code for _parent, code, _name in EXPECTED_SUBTYPES
    )
    assert not (SKELETON_ARTICLE_SUBTYPE_CODES & SKELETON_ARTICLE_TYPE_CODES)


def test_iter_leaf_types():
    leaves = list(iter_leaf_types())
    # 叶子 = 有二级取二级，否则取一级：9 个二级 + 2 个无子类一级
    assert [leaf.code for leaf in leaves] == [
        "guide_single_day",
        "guide_multi_day",
        "guide_single_spot",
        "guide_destination",
        "guide_theme",
        "form_review",
        "ranking_region",
        "ranking_theme",
        "form_faq",
        "news_city",
        "news_brand",
    ]


def test_get_skeleton_leaf_type():
    """按叶子 code 解析：二级优先；无子类一级本身；有子类的一级返回一级本体。"""
    leaf = get_skeleton_leaf_type("guide_single_day")
    assert leaf is not None
    assert leaf.name == "单日游攻略"
    assert "一天" in leaf.description

    review = get_skeleton_leaf_type("form_review")
    assert review is not None
    assert review.name == "游玩体验评价"

    parent = get_skeleton_leaf_type("form_howto")
    assert parent is not None
    assert parent.name == "攻略类"

    assert get_skeleton_leaf_type("unknown") is None
    assert get_skeleton_leaf_type("") is None
    assert get_skeleton_leaf_type("  ") is None


def test_prior_roles_removed():
    """类型先验已整体移除：不再导出任何先验符号。

    先验 role 曾作为合成 Prompt 的内部结构参考，现由模型直接从被引样本归纳，
    避免人写先验诱导结构趋同。
    """
    assert not hasattr(article_types_module, "TYPE_PRIOR_ROLES")
    assert not hasattr(article_types_module, "prior_roles_for")
