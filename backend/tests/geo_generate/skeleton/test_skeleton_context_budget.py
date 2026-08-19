"""Task 8：上下文预算与 URL 淘汰（SPEC §7）。

覆盖：全部 fit 不淘汰；JSON 超预算淘汰尾部；Markdown 超预算也淘汰；
两阶段使用同一最终集合；被淘汰 URL 不标失败；0 条 fit 返回空列表；
淘汰顺序复用选择排序；无正文 URL 约定；恰好 fit 边界。
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

from app.geo_generate.services.skeleton.combo_types import ComboUrlInput
from app.geo_generate.services.skeleton.context_budget import fit_urls_to_context_budget


def _url(
    name: str,
    *,
    title: str | None = None,
    citation_count: int = 0,
    ai_platform_counts: dict[str, int] | None = None,
    quoted_texts: list[str] | None = None,
    normalized_domain: str | None = None,
) -> ComboUrlInput:
    """构造 ComboUrlInput；URL 固定为 https://example.com/<name>。"""
    return ComboUrlInput(
        url=f"https://example.com/{name}",
        title=title,
        citation_count=citation_count,
        ai_platform_counts=dict(ai_platform_counts or {}),
        quoted_texts=list(quoted_texts or []),
        normalized_domain=normalized_domain,
    )


def _bodies(*urls: ComboUrlInput) -> dict[str, str]:
    """构造 bodies：默认每个 URL 都有正文。"""
    return {u.url: f"body-{u.url}" for u in urls}


def _make_builder(*, base: int, per_url: int) -> Callable[[Sequence[ComboUrlInput]], str]:
    """构造 prompt 拼接 stub：长度 = base + per_url * 候选条数，精确可控。"""
    def build(urls: Sequence[ComboUrlInput]) -> str:
        return "x" * base + "".join("y" * per_url for _ in urls)
    return build


class TestAllFit:
    def test_all_fit_keeps_all_sorted(self):
        """两阶段都能放下全部 URL 时不淘汰，且返回排序顺序。"""
        selected = [
            _url("low", citation_count=1),
            _url("high", citation_count=3),
            _url("mid", citation_count=2),
        ]
        bodies = _bodies(*selected)
        final = fit_urls_to_context_budget(
            selected,
            bodies,
            build_json_prompt=_make_builder(base=10, per_url=5),
            build_markdown_prompt=_make_builder(base=10, per_url=5),
            max_prompt_chars=10_000,
        )
        assert [u.url for u in final] == [
            "https://example.com/high",
            "https://example.com/mid",
            "https://example.com/low",
        ]


class TestOverBudget:
    def test_cross_source_budget_preserves_distinct_source_representatives(self):
        selected = [
            _url("a-high", citation_count=10, normalized_domain="a.example"),
            _url("a-mid", citation_count=9, normalized_domain="a.example"),
            _url("b-low", citation_count=1, normalized_domain="b.example"),
        ]
        bodies = _bodies(*selected)

        final = fit_urls_to_context_budget(
            selected,
            bodies,
            build_json_prompt=_make_builder(base=10, per_url=50),
            build_markdown_prompt=_make_builder(base=10, per_url=50),
            max_prompt_chars=110,
            min_distinct_domains=2,
        )

        assert [item.normalized_domain for item in final] == ["a.example", "b.example"]

    def test_cross_source_budget_evicts_extras_before_all_representatives(self):
        selected = [
            _url("a-high", citation_count=10, normalized_domain="a.example"),
            _url("a-extra", citation_count=9, normalized_domain="a.example"),
            _url("b-low", citation_count=2, normalized_domain="b.example"),
            _url("c-low", citation_count=1, normalized_domain="c.example"),
        ]
        bodies = _bodies(*selected)

        final = fit_urls_to_context_budget(
            selected,
            bodies,
            build_json_prompt=_make_builder(base=10, per_url=50),
            build_markdown_prompt=_make_builder(base=10, per_url=50),
            max_prompt_chars=160,
            min_distinct_domains=2,
            protected_urls={selected[0].url, selected[2].url, selected[3].url},
        )

        assert [item.normalized_domain for item in final] == [
            "a.example",
            "b.example",
            "c.example",
        ]

    def test_json_over_budget_evicts_low_priority_tail(self):
        """JSON 阶段超预算时，从低优先级尾部淘汰直到 fit。"""
        selected = [
            _url("low", citation_count=1),
            _url("high", citation_count=3),
            _url("mid", citation_count=2),
        ]
        bodies = _bodies(*selected)
        # JSON base=100、每 URL 50；Markdown base=10、每 URL 50。
        # 3 条 JSON=250 > 200 超预算；2 条 JSON=200 恰好 fit；Markdown 始终 fit。
        final = fit_urls_to_context_budget(
            selected,
            bodies,
            build_json_prompt=_make_builder(base=100, per_url=50),
            build_markdown_prompt=_make_builder(base=10, per_url=50),
            max_prompt_chars=200,
        )
        assert [u.url for u in final] == [
            "https://example.com/high",
            "https://example.com/mid",
        ]

    def test_markdown_over_budget_evicts_tail(self):
        """即使 JSON 阶段 fit，Markdown 阶段超预算同样触发淘汰。"""
        selected = [
            _url("low", citation_count=1),
            _url("high", citation_count=3),
            _url("mid", citation_count=2),
        ]
        bodies = _bodies(*selected)
        # 与上一个用例互换 base：Markdown base=100、每 URL 50；JSON base=10。
        # 3 条 Markdown=250 > 200 超预算；2 条 Markdown=200 恰好 fit。
        final = fit_urls_to_context_budget(
            selected,
            bodies,
            build_json_prompt=_make_builder(base=10, per_url=50),
            build_markdown_prompt=_make_builder(base=100, per_url=50),
            max_prompt_chars=200,
        )
        assert [u.url for u in final] == [
            "https://example.com/high",
            "https://example.com/mid",
        ]

    def test_both_stages_share_same_final_set(self):
        """返回的最终集合对 JSON 与 Markdown 两阶段都 fit。"""
        selected = [
            _url("low", citation_count=1),
            _url("high", citation_count=3),
            _url("mid", citation_count=2),
        ]
        bodies = _bodies(*selected)
        json_builder = _make_builder(base=100, per_url=50)
        md_builder = _make_builder(base=90, per_url=50)
        final = fit_urls_to_context_budget(
            selected,
            bodies,
            build_json_prompt=json_builder,
            build_markdown_prompt=md_builder,
            max_prompt_chars=210,
        )
        # 3 条：JSON=250 > 210、Markdown=240 > 210 → 淘汰到 2 条（JSON=200、Markdown=190）
        assert [u.url for u in final] == [
            "https://example.com/high",
            "https://example.com/mid",
        ]
        assert len(json_builder(final)) <= 210
        assert len(md_builder(final)) <= 210

    def test_evicted_urls_not_marked_failed(self):
        """被淘汰 URL 不标失败：返回列表仅含保留 URL，无副作用、无失败语义。"""
        selected = [
            _url("low", citation_count=1),
            _url("high", citation_count=3),
            _url("mid", citation_count=2),
        ]
        bodies = _bodies(*selected)
        selected_snapshot = list(selected)
        bodies_snapshot = dict(bodies)
        final = fit_urls_to_context_budget(
            selected,
            bodies,
            build_json_prompt=_make_builder(base=100, per_url=50),
            build_markdown_prompt=_make_builder(base=10, per_url=50),
            max_prompt_chars=200,
        )
        assert [u.url for u in final] == [
            "https://example.com/high",
            "https://example.com/mid",
        ]
        # 返回元素是原对象，不含被淘汰者；不产生任何失败标记
        evicted = [u for u in selected if u not in final]
        assert [u.url for u in evicted] == ["https://example.com/low"]
        # 入参未修改
        assert selected == selected_snapshot
        assert bodies == bodies_snapshot

    def test_zero_fit_returns_empty(self):
        """连 1 条 URL 都无法 fit 时返回空列表（上层转 skipped）。"""
        selected = [
            _url("a", citation_count=3),
            _url("b", citation_count=2),
            _url("c", citation_count=1),
        ]
        bodies = _bodies(*selected)
        # 1 条 JSON=150 > 40、Markdown=60 > 40 → 0 条 fit
        final = fit_urls_to_context_budget(
            selected,
            bodies,
            build_json_prompt=_make_builder(base=100, per_url=50),
            build_markdown_prompt=_make_builder(base=10, per_url=50),
            max_prompt_chars=40,
        )
        assert final == []

    def test_eviction_order_reuses_selection_sort(self):
        """淘汰顺序复用选择排序：低 citation_count 的 URL 先被淘汰。"""
        selected = [
            _url("d", citation_count=1),
            _url("a", citation_count=4),
            _url("b", citation_count=3),
            _url("c", citation_count=2),
        ]
        bodies = _bodies(*selected)
        # 每 URL 贡献 50：4 条=210 > 160；3 条=160 恰好 fit
        final = fit_urls_to_context_budget(
            selected,
            bodies,
            build_json_prompt=_make_builder(base=10, per_url=50),
            build_markdown_prompt=_make_builder(base=10, per_url=50),
            max_prompt_chars=160,
        )
        assert [u.url for u in final] == [
            "https://example.com/a",
            "https://example.com/b",
            "https://example.com/c",
        ]

    def test_multiple_evictions_keep_top_prefix(self):
        """需连续淘汰多条（递减循环多次迭代）：保留最高优先级前缀。"""
        selected = [
            _url("d", citation_count=1),
            _url("a", citation_count=4),
            _url("b", citation_count=3),
            _url("c", citation_count=2),
        ]
        bodies = _bodies(*selected)
        # 每 URL 贡献 50：4 条=210 > 120、3 条=160 > 120 → 淘汰 2 条；
        # 2 条=110 <= 120 恰好 fit
        final = fit_urls_to_context_budget(
            selected,
            bodies,
            build_json_prompt=_make_builder(base=10, per_url=50),
            build_markdown_prompt=_make_builder(base=10, per_url=50),
            max_prompt_chars=120,
        )
        assert [u.url for u in final] == [
            "https://example.com/a",
            "https://example.com/b",
        ]


class TestNoBodyConvention:
    def test_urls_without_body_skipped(self):
        """bodies 缺失键或空串正文的 URL 均视为不可用，不参与最终集合。"""
        selected = [
            _url("a", citation_count=4),
            _url("b", citation_count=3),
            _url("c", citation_count=2),
            _url("d", citation_count=1),
        ]
        bodies = {
            "https://example.com/a": "body-a",
            "https://example.com/b": "",  # 空串正文：视为无正文
            "https://example.com/d": "body-d",
            # c 缺失键：视为无正文
        }
        final = fit_urls_to_context_budget(
            selected,
            bodies,
            build_json_prompt=_make_builder(base=10, per_url=5),
            build_markdown_prompt=_make_builder(base=10, per_url=5),
            max_prompt_chars=10_000,
        )
        assert [u.url for u in final] == [
            "https://example.com/a",
            "https://example.com/d",
        ]

    def test_all_without_body_returns_empty(self):
        """全部 URL 无正文时返回空列表。"""
        selected = [_url("a", citation_count=3), _url("b", citation_count=2)]
        final = fit_urls_to_context_budget(
            selected,
            {},
            build_json_prompt=_make_builder(base=10, per_url=5),
            build_markdown_prompt=_make_builder(base=10, per_url=5),
            max_prompt_chars=10_000,
        )
        assert final == []


class TestBoundary:
    def test_exact_boundary_fits(self):
        """prompt 长度恰好等于预算上限时视为 fit，不淘汰。"""
        selected = [
            _url("a", citation_count=3),
            _url("b", citation_count=2),
            _url("c", citation_count=1),
        ]
        bodies = _bodies(*selected)
        # 3 条 JSON=100+150=250，恰好 = max_prompt_chars
        final = fit_urls_to_context_budget(
            selected,
            bodies,
            build_json_prompt=_make_builder(base=100, per_url=50),
            build_markdown_prompt=_make_builder(base=10, per_url=50),
            max_prompt_chars=250,
        )
        assert len(final) == 3

    def test_first_also_over_budget_returns_empty(self):
        """即使 JSON 恰好放下，Markdown 放不下首条时仍返回空（两阶段都必须 fit）。"""
        selected = [_url("a", citation_count=3), _url("b", citation_count=2)]
        bodies = _bodies(*selected)
        # 1 条 Markdown=60 ≤ 60 恰好 fit，但 JSON=150 > 60 → 0 条 fit
        final = fit_urls_to_context_budget(
            selected,
            bodies,
            build_json_prompt=_make_builder(base=100, per_url=50),
            build_markdown_prompt=_make_builder(base=10, per_url=50),
            max_prompt_chars=60,
        )
        assert final == []

    def test_empty_selected_returns_empty(self):
        """selected 为空时返回空列表。"""
        final = fit_urls_to_context_budget(
            [],
            {},
            build_json_prompt=_make_builder(base=10, per_url=5),
            build_markdown_prompt=_make_builder(base=10, per_url=5),
            max_prompt_chars=100,
        )
        assert final == []
