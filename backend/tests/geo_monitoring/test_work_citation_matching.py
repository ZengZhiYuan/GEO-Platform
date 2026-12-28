"""作品引用标题匹配：标题整理、小红书域名边界与统一匹配关系。"""

from __future__ import annotations

from sqlalchemy import create_engine, literal, select

from app.geo_monitoring.services.work_citation_matching import (
    build_xhs_domain_condition,
    is_xhs_domain,
    normalize_work_citation_title,
)


def test_normalize_title_empty_values_return_none():
    assert normalize_work_citation_title(None) is None
    assert normalize_work_citation_title("") is None
    assert normalize_work_citation_title("   \n\t ") is None


def test_normalize_title_fullwidth_and_whitespace():
    assert normalize_work_citation_title(" 宋城（杭州）\n攻略 ") == "宋城(杭州) 攻略"
    assert normalize_work_citation_title("杭州　宋城") == "杭州 宋城"
    assert normalize_work_citation_title("杭州 \t\n 宋城") == "杭州 宋城"


def test_normalize_title_preserves_case_punctuation_emoji_and_word_boundaries():
    assert normalize_work_citation_title("A/a 😀") == "A/a 😀"
    assert normalize_work_citation_title("杭州 宋城") != normalize_work_citation_title(
        "杭州宋城"
    )
    assert normalize_work_citation_title("宋城攻略A") != normalize_work_citation_title(
        "宋城攻略a"
    )
    long_title = "前缀" * 500 + "结尾"
    assert normalize_work_citation_title(long_title) == long_title


def test_is_xhs_domain_accepts_roots_subdomains_and_short_links():
    assert is_xhs_domain("xiaohongshu.com") is True
    assert is_xhs_domain("XIAOHONGSHU.COM.") is True
    assert is_xhs_domain("www.xiaohongshu.com") is True
    assert is_xhs_domain("xhslink.com") is True
    assert is_xhs_domain("www.xhslink.com") is True


def test_is_xhs_domain_rejects_lookalikes_and_unknowns():
    assert is_xhs_domain("xiaohongshu.com.example.org") is False
    assert is_xhs_domain("notxiaohongshu.com") is False
    assert is_xhs_domain("xhslink.com.evil.cn") is False
    assert is_xhs_domain("example.com") is False
    assert is_xhs_domain(None) is False
    assert is_xhs_domain("") is False


def test_sql_xhs_domain_condition_matches_pure_function_for_boundary_samples():
    samples = [
        "xiaohongshu.com",
        "XIAOHONGSHU.COM.",
        "www.xiaohongshu.com",
        "xhslink.com",
        "www.xhslink.com",
        "xiaohongshu.com.example.org",
        "notxiaohongshu.com",
        "example.com",
        "",
        None,
    ]
    engine = create_engine("sqlite+pysqlite:///:memory:")
    try:
        with engine.connect() as conn:
            for sample in samples:
                sql_value = conn.scalar(
                    select(build_xhs_domain_condition(literal(sample)))
                )
                assert bool(sql_value) is is_xhs_domain(sample)
    finally:
        engine.dispose()
