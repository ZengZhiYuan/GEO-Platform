from __future__ import annotations

import hashlib

import pytest

from app.geo_monitoring.services.citation_urls import (
    CITATION_URL_MATCH_VERSION,
    build_citation_url_match_key,
    normalize_citation_match_url,
)
from app.geo_monitoring.services.fact_normalization import (
    ClassifiedCitation,
    build_citation_rows,
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (
            " HTTPS://Example.COM:443/path/Article?b=2&a=1#section ",
            "https://example.com/path/Article?b=2&a=1",
        ),
        ("http://Example.com:80", "http://example.com/"),
        ("https://Example.com:8443/a/", "https://example.com:8443/a/"),
        ("https://例子.测试/文章", "https://xn--fsqu00a.xn--0zwm56d/文章"),
    ],
)
def test_normalize_citation_match_url_v1(raw: str, expected: str) -> None:
    assert normalize_citation_match_url(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "ftp://example.com/a",
        "https:///missing-host",
        "https://user:secret@example.com/a",
        "not-a-url",
        "https://example.com/" + "x" * 2048,
    ],
)
def test_normalize_citation_match_url_rejects_unsafe_or_invalid(raw: str) -> None:
    assert normalize_citation_match_url(raw) is None


def test_build_citation_url_match_key_is_versioned_and_deterministic() -> None:
    key = build_citation_url_match_key("https://EXAMPLE.com")

    assert key is not None
    assert key.version == CITATION_URL_MATCH_VERSION == 1
    assert key.normalized_url == "https://example.com/"
    assert key.sha256 == hashlib.sha256(key.normalized_url.encode("utf-8")).hexdigest()


def test_normalized_citation_fact_contains_versioned_work_match_key(
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        "app.geo_monitoring.services.fact_normalization.next_segment_ids",
        lambda count: [100_000_000_002],
    )
    rows = build_citation_rows(
        [
            ClassifiedCitation(
                citation_no=1,
                url="https://EXAMPLE.com/articles/one#source",
                normalized_url="https://example.com/articles/one",
                normalized_domain="example.com",
            )
        ],
        classifier_version=1,
        observation_id=100_000_000_001,
    )
    expected = build_citation_url_match_key("https://example.com/articles/one")
    assert expected is not None
    assert rows[0].url_match_version == expected.version
    assert rows[0].url_match_hash == expected.sha256


def test_normalized_citation_fact_stores_normalized_title_value(monkeypatch) -> None:
    monkeypatch.setattr(
        "app.geo_monitoring.services.fact_normalization.next_segment_ids",
        lambda count: [100_000_000_004, 100_000_000_005],
    )
    rows = build_citation_rows(
        [
            ClassifiedCitation(
                citation_no=1,
                title=" 宋城（杭州）\n攻略 ",
                url="https://example.com/a",
                normalized_domain="example.com",
            ),
            ClassifiedCitation(
                citation_no=2,
                title="   ",
                url="https://example.com/b",
                normalized_domain="example.com",
            ),
        ],
        classifier_version=1,
        observation_id=100_000_000_001,
    )

    assert rows[0].title == " 宋城（杭州）\n攻略 "
    assert rows[0].title_match_value == "宋城(杭州) 攻略"
    assert rows[1].title_match_value is None


def test_normalized_citation_fact_stores_the_match_key_full_url(monkeypatch) -> None:
    """哈希只是候选索引，事实表必须保存与哈希对应的完整规范 URL。"""
    monkeypatch.setattr(
        "app.geo_monitoring.services.fact_normalization.next_segment_ids",
        lambda count: [100_000_000_003],
    )
    rows = build_citation_rows(
        [
            ClassifiedCitation(
                citation_no=1,
                url="http://EXAMPLE.com#source",
                normalized_url="http://example.com",
                normalized_domain="example.com",
            )
        ],
        classifier_version=1,
        observation_id=100_000_000_001,
    )

    assert rows[0].normalized_url == "http://example.com/"
