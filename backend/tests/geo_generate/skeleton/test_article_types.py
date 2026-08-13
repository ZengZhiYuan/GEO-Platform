from app.geo_generate.skeleton.article_types import (
    SKELETON_ARTICLE_TYPE_CODES,
    SKELETON_ARTICLE_TYPES,
    get_skeleton_article_type,
)

EXPECTED = [
    ("form_howto", "攻略类"),
    ("form_explainer", "科普解释类"),
    ("form_ranked_list", "排名类"),
    ("form_roundup", "盘点推荐类"),
    ("form_compare", "对比类"),
    ("form_review", "评测体验类"),
    ("form_faq", "问答类"),
    ("form_news", "资讯报道类"),
    ("form_notice", "公告通知类"),
    ("form_product_spec", "产品服务详情类"),
    ("form_case", "案例叙事类"),
    ("form_opinion", "观点分析类"),
]


def test_article_type_catalog_matches_spec():
    assert [(item.code, item.name) for item in SKELETON_ARTICLE_TYPES] == EXPECTED
    assert SKELETON_ARTICLE_TYPE_CODES == frozenset(code for code, _ in EXPECTED)
    assert all(item.description.strip() for item in SKELETON_ARTICLE_TYPES)
    assert get_skeleton_article_type("form_howto").name == "攻略类"
    assert get_skeleton_article_type("unknown") is None
