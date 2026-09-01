import app.geo_generate.article_types as article_types_module

from app.geo_generate.article_types import (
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


def test_prior_roles_removed():
    """类型先验已整体移除：不再导出任何先验符号。

    先验 role 曾作为合成 Prompt 的内部结构参考，现由模型直接从被引样本归纳，
    避免人写先验诱导结构趋同。
    """
    assert not hasattr(article_types_module, "TYPE_PRIOR_ROLES")
    assert not hasattr(article_types_module, "prior_roles_for")
