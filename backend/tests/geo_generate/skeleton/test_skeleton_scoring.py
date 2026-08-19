"""多维度骨架的确定性引用评分与跨信源选样。"""

from __future__ import annotations

from decimal import Decimal

from app.geo_generate.services.skeleton.scoring import (
    CitationMetrics,
    ScoredUrl,
    champion_fetch_candidates,
    rank_global_champions,
    score_source_urls,
    select_cross_source_type_urls,
)


def _url(
    domain: str,
    suffix: str,
    *,
    citations: int,
    prompts: int,
    platforms: int,
    runs: int,
    source: CitationMetrics,
    title: str | None = None,
) -> ScoredUrl:
    return ScoredUrl(
        normalized_domain=domain,
        normalized_url=f"https://{domain}/{suffix}",
        url=f"https://{domain}/{suffix}",
        title=title or f"{domain}-{suffix}",
        metrics=CitationMetrics(
            citation_count=citations,
            prompt_coverage_count=prompts,
            platform_coverage_count=platforms,
            run_coverage_count=runs,
        ),
        source_metrics=source,
    )


def test_source_score_uses_source_local_denominators() -> None:
    """删除信源内分母或改变权重后，此代表文章排序必须失败。"""
    source = CitationMetrics(10, 4, 2, 3)

    ranked = score_source_urls(
        [
            _url(
                "a.example",
                "leader",
                citations=6,
                prompts=3,
                platforms=2,
                runs=2,
                source=source,
            ),
            _url(
                "a.example",
                "other",
                citations=4,
                prompts=1,
                platforms=1,
                runs=1,
                source=source,
            ),
        ]
    )

    assert [item.normalized_url for item in ranked] == [
        "https://a.example/leader",
        "https://a.example/other",
    ]
    assert ranked[0].source_score == Decimal("72.750")
    assert ranked[0].score_breakdown["components"]["citation_share"] == "0.600000"


def test_global_score_ranks_only_source_winners_with_project_metrics() -> None:
    """把全局分母换成单信源分母时，b.example 不再是全局冠军。"""
    first = score_source_urls(
        [
            _url(
                "a.example",
                "winner",
                citations=6,
                prompts=3,
                platforms=2,
                runs=2,
                source=CitationMetrics(10, 4, 2, 3),
            )
        ]
    )[0]
    second = score_source_urls(
        [
            _url(
                "b.example",
                "winner",
                citations=5,
                prompts=4,
                platforms=3,
                runs=3,
                source=CitationMetrics(8, 4, 3, 3),
            )
        ]
    )[0]

    ranked = rank_global_champions(
        [first, second], project_metrics=CitationMetrics(0, 5, 3, 4)
    )

    assert [item.normalized_domain for item in ranked] == ["b.example", "a.example"]
    assert ranked[0].global_score == Decimal("84.667")
    assert ranked[0].rank == 1


def test_champion_candidates_allow_exact_five_points_but_reject_rank_four() -> None:
    """扩大 5 分窗口或去掉前 3 名上限时，此抓取兜底边界必须失败。"""
    source = CitationMetrics(40, 4, 2, 2)
    ranked = [
        _url("a.example", "one", citations=10, prompts=4, platforms=2, runs=2, source=source),
        _url("b.example", "two", citations=9, prompts=3, platforms=2, runs=2, source=source),
        _url("c.example", "three", citations=8, prompts=3, platforms=2, runs=2, source=source),
        _url("d.example", "four", citations=7, prompts=3, platforms=2, runs=2, source=source),
    ]
    ranked = [
        item.with_global_score(Decimal(score), rank=index + 1)
        for index, (item, score) in enumerate(
            zip(ranked, ("95.000", "92.000", "90.000", "94.000"), strict=True)
        )
    ]

    candidates = champion_fetch_candidates(
        ranked, max_gap=Decimal("5.000"), max_rank=3
    )

    assert [item.rank for item in candidates] == [1, 2, 3]


def test_cross_source_selection_keeps_one_per_source_and_caps_large_source() -> None:
    """移除保底或动态限额时，大站样本会吞没其他信源。"""
    source_a = CitationMetrics(100, 10, 4, 5)
    source_b = CitationMetrics(10, 3, 2, 2)
    source_c = CitationMetrics(10, 3, 2, 2)
    urls = score_source_urls(
        [
            *[
                _url("a.example", f"a-{index}", citations=10 - index, prompts=5, platforms=3, runs=3, source=source_a)
                for index in range(6)
            ],
            _url("b.example", "b-1", citations=6, prompts=2, platforms=2, runs=2, source=source_b),
            _url("c.example", "c-1", citations=6, prompts=2, platforms=2, runs=2, source=source_c),
        ]
    )

    selection = select_cross_source_type_urls(urls, select_k=4)

    assert {item.normalized_domain for item in selection.selected} == {
        "a.example",
        "b.example",
        "c.example",
    }
    assert sum(item.normalized_domain == "a.example" for item in selection.selected) <= 2
    assert selection.k_effective == 4
    assert selection.per_source_cap == 2


def test_source_score_zero_denominators_are_zero() -> None:
    item = _url(
        "a.example",
        "empty",
        citations=0,
        prompts=0,
        platforms=0,
        runs=0,
        source=CitationMetrics(0, 0, 0, 0),
    )

    ranked = score_source_urls([item])

    assert ranked[0].source_score == Decimal("0.000")
    assert ranked[0].score_breakdown["components"] == {
        "citation_share": "0.000000",
        "prompt_coverage": "0.000000",
        "platform_coverage": "0.000000",
        "run_stability": "0.000000",
    }


def test_cross_source_selection_deduplicates_representatives_and_refills() -> None:
    source_a = CitationMetrics(10, 4, 2, 3)
    source_b = CitationMetrics(10, 4, 2, 3)
    urls = score_source_urls(
        [
            _url("a.example", "same", citations=6, prompts=3, platforms=2, runs=2, source=source_a, title="同一标题"),
            _url("a.example", "backup", citations=5, prompts=2, platforms=2, runs=2, source=source_a, title="A 备选"),
            _url("b.example", "same", citations=6, prompts=3, platforms=2, runs=2, source=source_b, title="同一标题"),
            _url("b.example", "backup", citations=5, prompts=2, platforms=2, runs=2, source=source_b, title="B 备选"),
        ]
    )

    selection = select_cross_source_type_urls(urls, select_k=3)

    assert {item.title for item in selection.selected} == {"同一标题", "A 备选", "B 备选"}
    assert len({item.title for item in selection.selected}) == 3


def test_cross_source_selection_uses_near_title_dedup_and_unique_audit() -> None:
    source = CitationMetrics(20, 4, 2, 3)
    urls = score_source_urls(
        [
            _url("a.example", "leader", citations=8, prompts=4, platforms=2, runs=3, source=source, title="GEO攻略：2026版"),
            _url("a.example", "duplicate", citations=7, prompts=3, platforms=2, runs=3, source=source, title="GEO攻略 2026版"),
            _url("a.example", "extra", citations=6, prompts=3, platforms=2, runs=2, source=source, title="A 独立稿"),
            _url("b.example", "leader", citations=8, prompts=4, platforms=2, runs=3, source=source, title="B 独立稿"),
        ]
    )

    selection = select_cross_source_type_urls(urls, select_k=3)

    selected_urls = {item.normalized_url for item in selection.selected}
    rejected_urls = [item.normalized_url for item in selection.rejected]
    assert "https://a.example/duplicate" not in selected_urls
    assert len(rejected_urls) == len(set(rejected_urls))
    assert selection.rejection_reasons["https://a.example/duplicate"] == "duplicate_title"
    assert set(selection.representative_urls) == {
        "https://a.example/leader",
        "https://b.example/leader",
    }


def test_cross_source_selection_raises_effective_k_to_cover_all_sources() -> None:
    urls = score_source_urls(
        [
            _url(
                f"{index}.example",
                "article",
                citations=1,
                prompts=1,
                platforms=1,
                runs=1,
                source=CitationMetrics(1, 1, 1, 1),
            )
            for index in range(5)
        ]
    )

    selection = select_cross_source_type_urls(urls, select_k=2)

    assert selection.k_effective == 5
    assert len(selection.selected) == 5
