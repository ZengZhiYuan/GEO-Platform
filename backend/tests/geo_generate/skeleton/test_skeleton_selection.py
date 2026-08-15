"""Task 4/5：combo 快照 URL 选择纯函数（SPEC §5）。

覆盖：排序键、并列决胜、标题近重复跳过、回填、不足 N、排序稳定性、
不以引用覆盖率提前停，以及 select_k 边界、缺失字段健壮性、入参不可变；
Task 5 起返回 ``SelectedComboUrl`` 值对象（selection_rank / normalized_url）。
"""

from __future__ import annotations

from typing import Any

import pytest

from app.geo_generate.services.skeleton_selection import (
    SelectedComboUrl,
    select_combo_urls,
)


def _url(
    url: str,
    *,
    normalized_url: str | None = None,
    title: str | None = None,
    citation_count: int = 0,
    ai_platform_counts: dict[str, int] | None = None,
    quoted_texts: list[str] | None = None,
    **extra: Any,
) -> dict[str, Any]:
    """构造组合分类成功 URL 快照；normalized_url 缺省与 url 相同。"""
    return {
        "url": url,
        "normalized_url": normalized_url if normalized_url is not None else url,
        "title": title,
        "citation_count": citation_count,
        "ai_platform_counts": dict(ai_platform_counts or {}),
        "quoted_texts": list(quoted_texts or []),
        **extra,
    }


def _urls(*urls: dict[str, Any]) -> list[dict[str, Any]]:
    return list(urls)


def _with_equal_scores(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """把前五级排序键全部置为并列值，仅保留第 6 档（normalized_url）决胜。"""
    return [
        dict(row, citation_count=0, ai_platform_counts={}, quoted_texts=[])
        for row in rows
    ]


class TestSorting:
    def test_citation_count_desc_primary(self):
        """第 1 档：citation_count 降序主导。"""
        urls = _urls(
            _url("https://example.com/low", citation_count=1),
            _url("https://example.com/high", citation_count=9),
            _url("https://example.com/mid", citation_count=5),
        )
        result = select_combo_urls(urls, select_k=3)
        assert [item.value.url for item in result] == [
            "https://example.com/high",
            "https://example.com/mid",
            "https://example.com/low",
        ]

    def test_platform_count_break_tie(self):
        """第 2 档：citation_count 并列时按 ai_platform_counts 数量降序。"""
        urls = _urls(
            _url(
                "https://example.com/one",
                citation_count=2,
                ai_platform_counts={"deepseek": 1},
            ),
            _url(
                "https://example.com/three",
                citation_count=2,
                ai_platform_counts={"deepseek": 1, "doubao": 1, "kimi": 1},
            ),
            _url(
                "https://example.com/two",
                citation_count=2,
                ai_platform_counts={"deepseek": 1, "doubao": 1},
            ),
        )
        result = select_combo_urls(urls, select_k=3)
        assert [item.value.url for item in result] == [
            "https://example.com/three",
            "https://example.com/two",
            "https://example.com/one",
        ]

    def test_has_quoted_texts_priority(self):
        """第 3 档：有非空 quoted_texts 优先于无引用文本。"""
        urls = _urls(
            _url("https://example.com/noquote", quoted_texts=[]),
            _url("https://example.com/withquote", quoted_texts=["片段"]),
        )
        result = select_combo_urls(urls, select_k=2)
        assert [item.value.url for item in result] == [
            "https://example.com/withquote",
            "https://example.com/noquote",
        ]

    def test_quoted_text_count_break_tie(self):
        """第 4 档：quoted_texts 条数降序。"""
        urls = _urls(
            _url("https://example.com/one", quoted_texts=["a"]),
            _url("https://example.com/three", quoted_texts=["a", "b", "c"]),
            _url("https://example.com/two", quoted_texts=["a", "b"]),
        )
        result = select_combo_urls(urls, select_k=3)
        assert [item.value.url for item in result] == [
            "https://example.com/three",
            "https://example.com/two",
            "https://example.com/one",
        ]

    def test_quoted_text_chars_break_tie(self):
        """第 5 档：quoted_texts 去空白总字符数降序。"""
        urls = _urls(
            _url("https://example.com/short", quoted_texts=["abc"]),
            _url("https://example.com/long", quoted_texts=["ab c", "de\tf"]),
        )
        result = select_combo_urls(urls, select_k=2)
        # short=3 字符；long 去空白后 "abc"+ "def" = 6 字符
        assert [item.value.url for item in result] == [
            "https://example.com/long",
            "https://example.com/short",
        ]

    def test_normalized_url_asc_final(self):
        """第 6 档：前 5 档全并列时按 normalized_url 升序（最终决胜键）。"""
        urls = _urls(
            _url("https://example.com/z"),
            _url("https://example.com/a"),
            _url("https://example.com/m"),
        )
        result = select_combo_urls(urls, select_k=3)
        assert [item.value.url for item in result] == [
            "https://example.com/a",
            "https://example.com/m",
            "https://example.com/z",
        ]

    def test_url_fallback_when_normalized_url_missing(self):
        """第 6 档：缺 normalized_url 时用 url 升序。"""
        urls = [
            {"url": "https://example.com/z", "citation_count": 0},
            {"url": "https://example.com/a", "citation_count": 0},
        ]
        result = select_combo_urls(urls, select_k=2)
        assert [item.value.url for item in result] == [
            "https://example.com/a",
            "https://example.com/z",
        ]

    def test_normalized_url_tie_break_uses_normalized_not_raw(self):
        """第 6 档决胜键为 normalized_url：raw URL 与 normalized URL 排序相反时以 normalized 为准。

        两条前五级并列、raw URL 与 normalized URL 顺序相反；结果必须按
        normalized_url 升序，且 selection_rank 从 0 连续递增。
        """
        rows = [
            {"url": "https://z.example/A", "normalized_url": "https://a.example/a", "title": "甲"},
            {"url": "https://a.example/Z", "normalized_url": "https://z.example/z", "title": "乙"},
        ]
        selected = select_combo_urls(_with_equal_scores(rows), select_k=2)
        assert [item.value.url for item in selected] == [
            "https://z.example/A",
            "https://a.example/Z",
        ]
        assert [item.selection_rank for item in selected] == [0, 1]


class TestNearDuplicate:
    def test_skip_identical_title(self):
        """归一化后标题相同的条目只保留排序更高者。"""
        urls = _urls(
            _url("https://example.com/first", title="同题", citation_count=1),
            _url("https://example.com/second", title="同题", citation_count=5),
        )
        result = select_combo_urls(urls, select_k=2)
        assert [item.value.url for item in result] == ["https://example.com/second"]

    def test_skip_containing_title(self):
        """归一化后标题互为包含视为近重复：第一遍保留排序更高者。

        不足 N 时回填放行该包含变体（归一化不同，与已入选集合不重复）。
        """
        urls = _urls(
            _url("https://example.com/short", title="完全覆盖", citation_count=1),
            _url(
                "https://example.com/long", title="完全覆盖和更多内容", citation_count=5
            ),
        )
        result = select_combo_urls(urls, select_k=2)
        # 第一遍仅 long；short 与其近重复被拒，回填放行 → 全取
        assert [item.value.url for item in result] == [
            "https://example.com/long",
            "https://example.com/short",
        ]

    def test_punctuation_and_whitespace_normalized(self):
        """归一化忽略空白、常见标点与括号：两端标题实质相同视为近重复。"""
        urls = _urls(
            _url(
                "https://example.com/punct",
                title="AI 写 作指南（2026）！",
                citation_count=1,
            ),
            _url("https://example.com/plain", title="ai写作指南2026", citation_count=5),
        )
        result = select_combo_urls(urls, select_k=2)
        assert [item.value.url for item in result] == ["https://example.com/plain"]

    def test_missing_title_not_pruned(self):
        """缺失 title 的条目不参与近重复剔除，正常入选。"""
        urls = _urls(
            _url("https://example.com/with-title", title="同题", citation_count=1),
            _url("https://example.com/no-title", title=None, citation_count=2),
            _url("https://example.com/another", title="同题", citation_count=3),
        )
        result = select_combo_urls(urls, select_k=3)
        # no-title 不剔除；with-title 被 another 剔除
        assert [item.value.url for item in result] == [
            "https://example.com/another",
            "https://example.com/no-title",
        ]

    def test_refill_after_skip(self):
        """第一遍不足 N 时，回填放行归一化不同的包含变体（真实回填）。"""
        # 排序：a(5)、b(4)、c(3)、a-prime(1)；a-prime 与 a 互为包含但归一化不同
        urls = _urls(
            _url(
                "https://example.com/a-prime",
                title="完整指南（升级版）",
                citation_count=1,
            ),
            _url("https://example.com/c", title="C标题", citation_count=3),
            _url("https://example.com/a", title="完整指南", citation_count=5),
            _url("https://example.com/b", title="B标题", citation_count=4),
        )
        result = select_combo_urls(urls, select_k=4)
        # 第一遍：a、b、c；a-prime 与 a 近重复被拒 → 不足 4，回填放行 a-prime
        assert [item.value.url for item in result] == [
            "https://example.com/a",
            "https://example.com/b",
            "https://example.com/c",
            "https://example.com/a-prime",
        ]

    def test_refill_fills_up_to_k(self):
        """回填放行多个包含变体，直到凑满 N。"""
        # 排序：a(4)、b(3)、a1(2)、a2(1)；a1/a2 与 a 互为包含但归一化各不相同
        urls = _urls(
            _url("https://example.com/a1", title="总指南（方法篇）", citation_count=2),
            _url("https://example.com/a2", title="总指南（技巧篇）", citation_count=1),
            _url("https://example.com/a", title="总指南", citation_count=4),
            _url("https://example.com/b", title="B标题", citation_count=3),
        )
        result = select_combo_urls(urls, select_k=4)
        # 第一遍仅 a、b；a1/a2 被拒 → 回填依次放行两者，凑满 4
        assert [item.value.url for item in result] == [
            "https://example.com/a",
            "https://example.com/b",
            "https://example.com/a1",
            "https://example.com/a2",
        ]

    def test_refill_excludes_identical_title(self):
        """回填时归一化完全相同的条目仍被排除（防完全重复）。"""
        urls = _urls(
            _url("https://example.com/dup", title="同一题", citation_count=1),
            _url("https://example.com/a", title="同一题", citation_count=4),
            _url("https://example.com/b", title="B标题", citation_count=3),
        )
        result = select_combo_urls(urls, select_k=4)
        # 第一遍 a、b；dup 与 a 归一化完全相同被拒，回填仍不放行 → 不足 N
        assert [item.value.url for item in result] == [
            "https://example.com/a",
            "https://example.com/b",
        ]

    def test_refill_exhausts_rejected_list(self):
        """被拒列表耗尽仍不足 N 时，输出可不足 N。"""
        urls = _urls(
            _url("https://example.com/dup1", title="同题", citation_count=2),
            _url("https://example.com/dup2", title="同题", citation_count=1),
            _url("https://example.com/a", title="同题", citation_count=4),
            _url("https://example.com/b", title="B标题", citation_count=3),
        )
        result = select_combo_urls(urls, select_k=5)
        # 第一遍 a、b；dup1/dup2 与 a 归一化完全相同被拒，回填均不放行 → 2 条
        assert [item.value.url for item in result] == [
            "https://example.com/a",
            "https://example.com/b",
        ]


class TestCount:
    def test_fewer_than_k_takes_all(self):
        """不足 N 时全取，且仍按排序键排序。"""
        urls = _urls(
            _url("https://example.com/a", citation_count=0),
            _url("https://example.com/b", citation_count=2),
        )
        result = select_combo_urls(urls, select_k=10)
        assert [item.value.url for item in result] == [
            "https://example.com/b",
            "https://example.com/a",
        ]

    def test_more_than_k_keeps_top_k(self):
        """超过 N 时只保留排序后的前 N 条。"""
        urls = _urls(
            *[
                _url(f"https://example.com/{i}", citation_count=i)
                for i in range(20, 0, -1)
            ]
        )
        result = select_combo_urls(urls, select_k=3)
        assert [item.value.url for item in result] == [
            "https://example.com/20",
            "https://example.com/19",
            "https://example.com/18",
        ]

    def test_select_k_one_keeps_single(self):
        urls = _urls(
            _url("https://example.com/a", citation_count=1),
            _url("https://example.com/b", citation_count=2),
        )
        assert [item.value.url for item in select_combo_urls(urls, select_k=1)] == [
            "https://example.com/b"
        ]

    def test_no_early_stop_on_coverage(self):
        """不以引用覆盖率提前停：即使已覆盖平台，N 大于候选数时仍全取。"""
        urls = _urls(
            _url(
                "https://example.com/a",
                citation_count=1,
                ai_platform_counts={"deepseek": 1, "doubao": 1},
                quoted_texts=["q1"],
            ),
            _url(
                "https://example.com/b",
                citation_count=1,
                ai_platform_counts={"deepseek": 1},
                quoted_texts=["q2"],
            ),
            _url(
                "https://example.com/c",
                citation_count=1,
                ai_platform_counts={"deepseek": 1},
                quoted_texts=["q3"],
            ),
        )
        result = select_combo_urls(urls, select_k=3)
        # 全取 3 条，不因平台覆盖充分而少取
        assert len(result) == 3
        assert [item.value.url for item in result] == [
            "https://example.com/a",
            "https://example.com/b",
            "https://example.com/c",
        ]


class TestStability:
    def test_deterministic_under_input_reorder(self):
        """相同快照内容、不同输入顺序 → 相同输出顺序（排序确定性）。"""
        base = [
            _url("https://example.com/z", citation_count=1),
            _url("https://example.com/a", citation_count=3),
            _url("https://example.com/m", citation_count=2),
        ]
        shuffled = list(reversed(base))
        assert [item.value.url for item in select_combo_urls(base, select_k=3)] == [
            "https://example.com/a",
            "https://example.com/m",
            "https://example.com/z",
        ]
        assert [item.value.url for item in select_combo_urls(shuffled, select_k=3)] == [
            "https://example.com/a",
            "https://example.com/m",
            "https://example.com/z",
        ]


class TestSelectedValueObject:
    def test_selection_rank_consecutive_in_final_order(self):
        """selection_rank 从 0 连续递增，等于最终输出顺序下标（回填后重排也连续）。"""
        urls = _urls(
            _url("https://example.com/z", citation_count=1),
            _url("https://example.com/a", citation_count=3),
            _url("https://example.com/m", citation_count=2),
        )
        result = select_combo_urls(urls, select_k=3)
        assert [item.selection_rank for item in result] == [0, 1, 2]
        assert [item.value.url for item in result] == [
            "https://example.com/a",
            "https://example.com/m",
            "https://example.com/z",
        ]

    def test_selection_rank_consecutive_after_refill(self):
        """回填场景：rank 仍在最终顺序上从 0 连续递增。"""
        urls = _urls(
            _url("https://example.com/a-prime", title="完整指南（升级版）", citation_count=1),
            _url("https://example.com/c", title="C标题", citation_count=3),
            _url("https://example.com/a", title="完整指南", citation_count=5),
            _url("https://example.com/b", title="B标题", citation_count=4),
        )
        result = select_combo_urls(urls, select_k=4)
        assert [item.selection_rank for item in result] == [0, 1, 2, 3]
        assert [item.value.url for item in result] == [
            "https://example.com/a",
            "https://example.com/b",
            "https://example.com/c",
            "https://example.com/a-prime",
        ]

    def test_normalized_url_snapshotted_or_raw_fallback(self):
        """normalized_url 从快照保留；快照缺失或为空时回退 raw URL。"""
        urls = _urls(
            _url("https://example.com/a", normalized_url="https://norm.example/a"),
            {"url": "https://example.com/b"},  # 缺 normalized_url
            {"url": "https://example.com/c", "normalized_url": "", "citation_count": 0},
        )
        result = select_combo_urls(urls, select_k=3)
        assert [item.normalized_url for item in result] == [
            "https://example.com/b",
            "https://example.com/c",
            "https://norm.example/a",
        ]
        assert [item.value.url for item in result] == [
            "https://example.com/b",
            "https://example.com/c",
            "https://example.com/a",
        ]


class TestRobustness:
    def test_select_k_invalid(self):
        """select_k < 1 时 raise ValueError。"""
        urls = _urls(_url("https://example.com/a"))
        for bad in (0, -1):
            with pytest.raises(ValueError):
                select_combo_urls(urls, select_k=bad)

    def test_empty_candidates(self):
        """候选为空时返回空列表，不报错。"""
        assert select_combo_urls([], select_k=5) == []

    def test_missing_fields_use_defaults(self):
        """缺失快照字段按等价默认值参与排序：citation_count=0、平台 {}、引用 []。"""
        urls = [
            # 仅 url，其余排序字段全缺
            {"url": "https://example.com/bare"},
            # 显式零值
            {
                "url": "https://example.com/zero",
                "citation_count": 0,
                "ai_platform_counts": {},
                "quoted_texts": [],
            },
            # 有引用文本者应排前
            {
                "url": "https://example.com/rich",
                "citation_count": 1,
                "ai_platform_counts": {"deepseek": 1},
                "quoted_texts": ["q"],
            },
        ]
        result = select_combo_urls(urls, select_k=3)
        assert [item.value.url for item in result] == [
            "https://example.com/rich",
            "https://example.com/bare",
            "https://example.com/zero",
        ]

    def test_returns_value_objects_and_keeps_input_untouched(self):
        """返回 SelectedComboUrl 值对象：保留排序字段内容、不修改入参、返回新列表。"""
        original = [
            _url(
                "https://example.com/a",
                citation_count=2,
                ai_platform_counts={"deepseek": 2},
                quoted_texts=["q1", "q2"],
            ),
            _url("https://example.com/b", citation_count=1),
        ]
        input_snapshot = [{k: v for k, v in item.items()} for item in original]
        result = select_combo_urls(original, select_k=2)

        # 输出是 SelectedComboUrl 值对象（含 selection_rank / normalized_url），非入参 dict
        assert all(isinstance(item, SelectedComboUrl) for item in result)
        assert [item.value.url for item in result] == [
            "https://example.com/a",
            "https://example.com/b",
        ]
        assert result[0].value.ai_platform_counts == {"deepseek": 2}
        assert result[0].value.quoted_texts == ["q1", "q2"]
        assert result[0].normalized_url == "https://example.com/a"
        # 入参未被修改
        assert original == input_snapshot
        # 返回列表也是新对象
        assert result is not original
