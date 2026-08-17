import pytest

from app.geo_generate.article_types import (
    SKELETON_ARTICLE_TYPE_CODES,
    SKELETON_ARTICLE_TYPES,
    TYPE_PRIOR_ROLES,
    get_skeleton_article_type,
    prior_roles_for,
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


def test_type_prior_roles_keys_match_codes():
    assert set(TYPE_PRIOR_ROLES) == set(SKELETON_ARTICLE_TYPE_CODES)
    assert len(TYPE_PRIOR_ROLES) == len(SKELETON_ARTICLE_TYPE_CODES) == len(EXPECTED)


def test_type_prior_roles_values_are_valid():
    """先验 role 值合法：非空字符串且单类型内不重复（SPEC §9 内部结构参考）。"""
    for code, roles in TYPE_PRIOR_ROLES.items():
        assert isinstance(roles, tuple), f"{code} 先验必须是 tuple"
        assert roles, f"{code} 先验至少 1 个 role"
        assert all(isinstance(role, str) and role.strip() for role in roles), (
            f"{code} 含空 role"
        )
        assert len(set(roles)) == len(roles), f"{code} 先验 role 重复"


def test_prior_roles_for_known_type():
    assert prior_roles_for("form_howto") == (
        "hook", "steps", "cautions", "faq",
    )
    assert prior_roles_for("form_explainer") == (
        "definition", "opinion", "cautions", "faq",
    )
    assert prior_roles_for("form_faq") == ("faq",)
    assert prior_roles_for("form_opinion") == (
        "opinion", "cautions", "closing",
    )


def test_prior_roles_for_unknown_returns_empty_tuple():
    assert prior_roles_for("unknown") == ()
    assert prior_roles_for("") == ()


def test_prior_role_tuples_are_immutable():
    for roles in TYPE_PRIOR_ROLES.values():
        with pytest.raises(TypeError):
            roles[0] = "hook"  # type: ignore[index]
