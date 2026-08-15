"""Task 6/8：真实 Prepared Request 上下文预算与 URL 淘汰（SPEC §7/§10，D12 稳定顺序）。

覆盖：全部 fit 不淘汰且保持输入顺序；JSON 超预算从尾部淘汰；Markdown
超预算也淘汰；两阶段使用同一最终集合；被淘汰 URL 不标失败；0 条 fit
返回空列表；先过滤空正文、再从尾部淘汰；恰好 fit 边界。

预算契约（SPEC §10.1）：
- 回调返回将被实际执行的 ``PreparedLlmRequest``，比较 ``request.prompt_chars``；
- JSON 预留 = 固定修正模板长度 + ``MAX_LLM_PARSE_ERROR_SUMMARY_CHARS``（2,000）；
- Markdown 预留 = ``MAX_GUIDE_JSON_SERIALIZED_CHARS``（20,000）+ guide 固定包装 20 字符
  （``## 已校验 guide_json`` 标题、换行与尾部空行，与真实 request 构造同口径）。
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

import pytest

from app.geo_generate.agents.skeleton_agent import ComboInput, ComboUrlInput
from app.geo_generate.article_types import get_skeleton_article_type
from app.geo_generate.services.llm import PreparedLlmRequest
from app.geo_generate.services.prompts import (
    GUIDE_JSON_WRAPPER_CHARS,
    build_skeleton_synthesize_json_request,
    build_skeleton_synthesize_markdown_request,
    render_untrusted_source_block,
)
from app.geo_generate.services.skeleton_context_budget import (
    JSON_CORRECTION_RESERVED_CHARS,
    MAX_GUIDE_JSON_SERIALIZED_CHARS,
    fit_urls_to_context_budget,
)
from app.geo_generate.services.skeleton_guide_schema import GuideJson
from app.geo_generate.services.skeleton_selection import SelectedComboUrl

R = JSON_CORRECTION_RESERVED_CHARS  # JSON 阶段修正预留（固定模板 + 2,000 摘要）
G = MAX_GUIDE_JSON_SERIALIZED_CHARS  # Markdown 阶段 guide 预留（20,000）
W = GUIDE_JSON_WRAPPER_CHARS  # guide 嵌入的固定包装开销（20 字符）


def _selected(
    name: str,
    *,
    rank: int = 0,
    url: str | None = None,
    normalized_url: str | None = None,
    title: str | None = None,
    citation_count: int = 0,
    ai_platform_counts: dict[str, int] | None = None,
    quoted_texts: list[str] | None = None,
) -> SelectedComboUrl:
    """构造选中项；URL 固定为 https://example.com/<name>，normalized_url 缺省同 URL。"""
    raw_url = url or f"https://example.com/{name}"
    return SelectedComboUrl(
        selection_rank=rank,
        normalized_url=normalized_url or raw_url,
        value=ComboUrlInput(
            url=raw_url,
            title=title,
            citation_count=citation_count,
            ai_platform_counts=dict(ai_platform_counts or {}),
            quoted_texts=list(quoted_texts or []),
        ),
    )


def _bodies(*items: SelectedComboUrl) -> dict[str, str]:
    """构造 bodies：默认每个 URL 都有正文。"""
    return {item.value.url: f"body-{item.value.url}" for item in items}


def _make_builder(
    *, system_base: int, user_base: int, per_url: int
) -> Callable[[Sequence[SelectedComboUrl]], PreparedLlmRequest]:
    """构造 prepared request 拼接 stub：prompt_chars = system_base + user_base + per_url*n。"""

    def build(urls: Sequence[SelectedComboUrl]) -> PreparedLlmRequest:
        return PreparedLlmRequest(
            system_prompt="x" * system_base,
            user_prompt="y" * (user_base + per_url * len(urls)),
            response_format=None,
            response_model=None,
            temperature=None,
            max_tokens=None,
        )

    return build


class TestAllFit:
    def test_all_fit_keeps_input_order(self):
        """两阶段都能放下全部 URL 时不淘汰，且保持输入（选择）顺序。"""
        selected = [
            _selected("low", rank=0, citation_count=1),
            _selected("high", rank=1, citation_count=3),
            _selected("mid", rank=2, citation_count=2),
        ]
        bodies = _bodies(*selected)
        final = fit_urls_to_context_budget(
            selected,
            bodies,
            build_json_request=_make_builder(system_base=10, user_base=10, per_url=5),
            build_markdown_request=_make_builder(system_base=10, user_base=10, per_url=5),
            max_prompt_chars=100_000,
        )
        assert [item.selection_rank for item in final] == [0, 1, 2]
        assert [item.value.url for item in final] == [
            "https://example.com/low",
            "https://example.com/high",
            "https://example.com/mid",
        ]


class TestOverBudget:
    def test_json_over_budget_evicts_tail(self):
        """JSON 阶段超预算时，从尾部（最高 selection_rank）逐个淘汰直到 fit。"""
        selected = [
            _selected("first", rank=0),
            _selected("second", rank=1),
            _selected("third", rank=2),
        ]
        bodies = _bodies(*selected)
        # JSON system=50_000、每 URL 10_000；Markdown 很小。
        # 3 条 JSON=80_010+R > 70_010+R；2 条 JSON=70_010+R 恰好 fit。
        final = fit_urls_to_context_budget(
            selected,
            bodies,
            build_json_request=_make_builder(system_base=50_000, user_base=10, per_url=10_000),
            build_markdown_request=_make_builder(system_base=10, user_base=10, per_url=50),
            max_prompt_chars=70_010 + R,
        )
        assert [item.selection_rank for item in final] == [0, 1]
        assert [item.value.url for item in final] == [
            "https://example.com/first",
            "https://example.com/second",
        ]

    def test_markdown_over_budget_evicts_tail(self):
        """即使 JSON 阶段 fit，Markdown 阶段（含 20,000 guide 预留）超预算同样触发尾部淘汰。"""
        selected = [
            _selected("first", rank=0),
            _selected("second", rank=1),
            _selected("third", rank=2),
        ]
        bodies = _bodies(*selected)
        # Markdown system=50_000、每 URL 10_000；JSON 很小。
        # 3 条 Markdown=80_010+G > 70_010+G+W；2 条=70_010+G 恰好 fit。
        final = fit_urls_to_context_budget(
            selected,
            bodies,
            build_json_request=_make_builder(system_base=10, user_base=10, per_url=50),
            build_markdown_request=_make_builder(system_base=50_000, user_base=10, per_url=10_000),
            max_prompt_chars=70_010 + G + W,
        )
        assert [item.selection_rank for item in final] == [0, 1]
        assert [item.value.url for item in final] == [
            "https://example.com/first",
            "https://example.com/second",
        ]

    def test_both_stages_share_same_final_set(self):
        """返回的最终集合对 JSON 与 Markdown 两阶段（含各自预留）都 fit。"""
        selected = [
            _selected("first", rank=0),
            _selected("second", rank=1),
            _selected("third", rank=2),
        ]
        bodies = _bodies(*selected)
        json_builder = _make_builder(system_base=50_000, user_base=10, per_url=10_000)
        md_builder = _make_builder(system_base=49_000, user_base=10, per_url=10_000)
        max_chars = 90_000
        final = fit_urls_to_context_budget(
            selected,
            bodies,
            build_json_request=json_builder,
            build_markdown_request=md_builder,
            max_prompt_chars=max_chars,
        )
        # 3 条：JSON=80_010+R ≈ 82_160、Markdown=79_010+G=99_010 > 90_000 → 淘汰到 2 条
        assert [item.selection_rank for item in final] == [0, 1]
        assert [item.value.url for item in final] == [
            "https://example.com/first",
            "https://example.com/second",
        ]
        json_final = json_builder(final)
        assert json_final.prompt_chars + R <= max_chars
        md_final = md_builder(final)
        assert md_final.prompt_chars + G + W <= max_chars

    def test_evicted_urls_not_marked_failed(self):
        """被淘汰 URL 不标失败：返回列表仅含保留 URL，无副作用、无失败语义。"""
        selected = [
            _selected("first", rank=0),
            _selected("second", rank=1),
            _selected("third", rank=2),
        ]
        bodies = _bodies(*selected)
        selected_snapshot = list(selected)
        bodies_snapshot = dict(bodies)
        final = fit_urls_to_context_budget(
            selected,
            bodies,
            build_json_request=_make_builder(system_base=50_000, user_base=10, per_url=10_000),
            build_markdown_request=_make_builder(system_base=10, user_base=10, per_url=50),
            max_prompt_chars=70_010 + R,
        )
        assert [item.selection_rank for item in final] == [0, 1]
        # 返回元素是原对象，不含被淘汰者；不产生任何失败标记
        evicted = [u for u in selected if u not in final]
        assert [u.selection_rank for u in evicted] == [2]
        # 入参未修改
        assert selected == selected_snapshot
        assert bodies == bodies_snapshot

    def test_zero_fit_returns_empty(self):
        """连 1 条 URL 都无法 fit 时返回空列表（上层转 skipped）。"""
        selected = [
            _selected("a", rank=0),
            _selected("b", rank=1),
            _selected("c", rank=2),
        ]
        bodies = _bodies(*selected)
        # JSON 1 条=60_010+R ≤ 100_000 可 fit，但 Markdown 1 条=110_010+G > 100_000
        final = fit_urls_to_context_budget(
            selected,
            bodies,
            build_json_request=_make_builder(system_base=50_000, user_base=10, per_url=10_000),
            build_markdown_request=_make_builder(system_base=100_000, user_base=10, per_url=10_000),
            max_prompt_chars=100_000,
        )
        assert final == []

    def test_eviction_tail_only_in_rank_order(self):
        """淘汰顺序=输入 rank 反序：从尾部（最高 rank）逐个淘汰，保留 rank 前缀。

        即使尾部元素的排序键（citation_count）更高也不改选，证明不按
        combo_url_sort_key 二次排序。
        """
        selected = [
            _selected("r0", rank=0, citation_count=1),
            _selected("r1", rank=1, citation_count=4),
            _selected("r2", rank=2, citation_count=3),
            _selected("r3", rank=3, citation_count=2),
        ]
        bodies = _bodies(*selected)
        # 每 URL 贡献 50_000：4 条 Markdown=200_020+G > 170_020+G+W；3 条=150_020+G 恰好 fit
        final = fit_urls_to_context_budget(
            selected,
            bodies,
            build_json_request=_make_builder(system_base=10, user_base=10, per_url=50_000),
            build_markdown_request=_make_builder(system_base=10, user_base=10, per_url=50_000),
            max_prompt_chars=150_020 + G + W,
        )
        assert [item.selection_rank for item in final] == [0, 1, 2]
        assert [item.value.url for item in final] == [
            "https://example.com/r0",
            "https://example.com/r1",
            "https://example.com/r2",
        ]

    def test_multiple_evictions_keep_rank_prefix(self):
        """需连续淘汰多条（递减循环多次迭代）：保留最高优先级 rank 前缀。"""
        selected = [
            _selected("r0", rank=0),
            _selected("r1", rank=1),
            _selected("r2", rank=2),
            _selected("r3", rank=3),
        ]
        bodies = _bodies(*selected)
        # 每 URL 贡献 50_000：4 条 Markdown=200_020+G > 120_020+G+W、3 条=150_020+G 超；
        # 2 条=100_020+G 恰好 fit
        final = fit_urls_to_context_budget(
            selected,
            bodies,
            build_json_request=_make_builder(system_base=10, user_base=10, per_url=50_000),
            build_markdown_request=_make_builder(system_base=10, user_base=10, per_url=50_000),
            max_prompt_chars=100_020 + G + W,
        )
        assert [item.selection_rank for item in final] == [0, 1]
        assert [item.value.url for item in final] == [
            "https://example.com/r0",
            "https://example.com/r1",
        ]


class TestStableOrder:
    def test_empty_body_filtered_before_eviction(self):
        """先过滤空正文：rank 1 空正文（即使排序键更高）先被排除，剩余保持输入顺序。"""
        selected = [
            _selected("a", rank=0, citation_count=0),
            _selected("b", rank=1, citation_count=99),  # 空正文：不可用
            _selected("c", rank=2, citation_count=0),
        ]
        bodies = {
            "https://example.com/a": "body-a",
            # b 缺失键：视为无正文
            "https://example.com/c": "body-c",
        }
        final = fit_urls_to_context_budget(
            selected,
            bodies,
            build_json_request=_make_builder(system_base=10, user_base=10, per_url=5),
            build_markdown_request=_make_builder(system_base=10, user_base=10, per_url=5),
            max_prompt_chars=100_000,
        )
        assert [item.selection_rank for item in final] == [0, 2]
        assert [item.value.url for item in final] == [
            "https://example.com/a",
            "https://example.com/c",
        ]

    def test_evicts_tail_only_preserving_selection_rank(self):
        """过滤后只从尾部淘汰：尾部排序键更高也不改选，返回顺序=输入顺序。"""
        selected = [
            _selected("a", rank=0, citation_count=1),
            _selected("b", rank=1, citation_count=0),  # 空正文：先被过滤
            _selected("c", rank=2, citation_count=100),  # 排序键最高但位于尾部
        ]
        bodies = {
            "https://example.com/a": "body-a",
            "https://example.com/c": "body-c",
        }
        # 过滤后 [rank 0, rank 2]；只容 1 条 → 从尾部淘汰 rank 2 → 保留 rank 0
        final = fit_urls_to_context_budget(
            selected,
            bodies,
            build_json_request=_make_builder(system_base=10, user_base=10, per_url=50_000),
            build_markdown_request=_make_builder(system_base=10, user_base=10, per_url=50_000),
            max_prompt_chars=50_020 + G + W,
        )
        assert [item.selection_rank for item in final] == [0]
        assert final[0].value.url == "https://example.com/a"

    def test_budget_keeps_rank0_not_raw_url_reselection(self):
        """预算只容纳一条时保留 rank 0：raw URL 排序相反时也不改选 rank 1。"""
        selected = [
            _selected(
                "A",
                rank=0,
                url="https://z.example/A",
                normalized_url="https://a.example/a",
            ),
            _selected(
                "B",
                rank=1,
                url="https://a.example/Z",
                normalized_url="https://z.example/z",
            ),
        ]
        bodies = _bodies(*selected)
        # 每 URL 贡献 50_000：2 条 Markdown=100_020+G > 50_020+G+W；1 条=50_020+G 恰好 fit
        final = fit_urls_to_context_budget(
            selected,
            bodies,
            build_json_request=_make_builder(system_base=10, user_base=10, per_url=50_000),
            build_markdown_request=_make_builder(system_base=10, user_base=10, per_url=50_000),
            max_prompt_chars=50_020 + G + W,
        )
        assert [item.selection_rank for item in final] == [0]
        assert final[0].value.url == "https://z.example/A"


class TestNoBodyConvention:
    def test_urls_without_body_skipped(self):
        """bodies 缺失键或空串正文的 URL 均视为不可用，不参与最终集合。"""
        selected = [
            _selected("a", rank=0),
            _selected("b", rank=1),
            _selected("c", rank=2),
            _selected("d", rank=3),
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
            build_json_request=_make_builder(system_base=10, user_base=10, per_url=5),
            build_markdown_request=_make_builder(system_base=10, user_base=10, per_url=5),
            max_prompt_chars=100_000,
        )
        assert [item.selection_rank for item in final] == [0, 3]
        assert [item.value.url for item in final] == [
            "https://example.com/a",
            "https://example.com/d",
        ]

    def test_all_without_body_returns_empty(self):
        """全部 URL 无正文时返回空列表。"""
        selected = [_selected("a", rank=0), _selected("b", rank=1)]
        final = fit_urls_to_context_budget(
            selected,
            {},
            build_json_request=_make_builder(system_base=10, user_base=10, per_url=5),
            build_markdown_request=_make_builder(system_base=10, user_base=10, per_url=5),
            max_prompt_chars=100_000,
        )
        assert final == []


class TestBoundary:
    def test_exact_boundary_fits(self):
        """prompt 长度（含预留）恰好等于预算上限时视为 fit，不淘汰。"""
        selected = [
            _selected("a", rank=0),
            _selected("b", rank=1),
            _selected("c", rank=2),
        ]
        bodies = _bodies(*selected)
        # 3 条 Markdown = 10+10+50*3 = 170，+G+W 后恰好 = max_prompt_chars
        final = fit_urls_to_context_budget(
            selected,
            bodies,
            build_json_request=_make_builder(system_base=10, user_base=10, per_url=50),
            build_markdown_request=_make_builder(system_base=10, user_base=10, per_url=50),
            max_prompt_chars=170 + G + W,
        )
        assert len(final) == 3

    def test_first_also_over_budget_returns_empty(self):
        """即使 JSON 恰好放下，Markdown 放不下首条时仍返回空（两阶段都必须 fit）。"""
        selected = [_selected("a", rank=0), _selected("b", rank=1)]
        bodies = _bodies(*selected)
        # 1 条 JSON=60_010+R ≤ 70_000 恰好 fit，但 Markdown=60_010+G > 70_000 → 0 条 fit
        final = fit_urls_to_context_budget(
            selected,
            bodies,
            build_json_request=_make_builder(system_base=50_000, user_base=10, per_url=10_000),
            build_markdown_request=_make_builder(system_base=50_000, user_base=10, per_url=10_000),
            max_prompt_chars=70_000,
        )
        assert final == []

    def test_empty_selected_returns_empty(self):
        """selected 为空时返回空列表。"""
        final = fit_urls_to_context_budget(
            [],
            {},
            build_json_request=_make_builder(system_base=10, user_base=10, per_url=5),
            build_markdown_request=_make_builder(system_base=10, user_base=10, per_url=5),
            max_prompt_chars=100_000,
        )
        assert final == []


class TestRealRequestBudget:
    """Step 2 RED：真实请求预算（短 user/长 system、guide 预留、schema 单次注入）。"""

    def test_full_request_counts_not_just_user(self):
        """短 user、长 system/schema：只算 user 可放下，算完整 request 必须淘汰。"""
        selected = [
            _selected("first", rank=0),
            _selected("second", rank=1),
        ]
        bodies = _bodies(*selected)
        # system 很长（模拟完整 JSON Schema），user 很短
        json_builder = _make_builder(system_base=50_000, user_base=10, per_url=500)
        md_builder = _make_builder(system_base=10, user_base=10, per_url=50)
        # 1 条 JSON=50_510+R 恰好 fit
        max_chars = 50_000 + 10 + 500 + R
        two = selected[:2]
        # 只算 user：2 条仅 1,010 字符，远小于预算
        assert json_builder(two).user_prompt == "y" * 1_010
        assert len(json_builder(two).user_prompt) <= max_chars
        final = fit_urls_to_context_budget(
            selected,
            bodies,
            build_json_request=json_builder,
            build_markdown_request=md_builder,
            max_prompt_chars=max_chars,
        )
        # 完整 request（system+user+预留）2 条超预算 → 必须淘汰 1 条
        assert [item.selection_rank for item in final] == [0]
        assert [item.value.url for item in final] == ["https://example.com/first"]

    def test_markdown_raw_fits_but_guide_reservation_evicts(self):
        """Markdown 原始 prompt 可放下、加 20,000 guide 预留后必须淘汰。"""
        selected = [
            _selected("first", rank=0),
            _selected("second", rank=1),
        ]
        bodies = _bodies(*selected)
        md_builder = _make_builder(system_base=10, user_base=10, per_url=25_000)
        json_builder = _make_builder(system_base=10, user_base=10, per_url=100)
        max_chars = 60_000
        two = selected[:2]
        # 原始 prompt（不含预留）2 条 = 50,010 ≤ 60,000 可放下
        assert md_builder(two).prompt_chars <= max_chars
        final = fit_urls_to_context_budget(
            selected,
            bodies,
            build_json_request=json_builder,
            build_markdown_request=md_builder,
            max_prompt_chars=max_chars,
        )
        # 加 20,000 guide 预留：2 条 = 70,010 > 60,000 → 淘汰到 1 条
        assert [item.selection_rank for item in final] == [0]
        assert [item.value.url for item in final] == ["https://example.com/first"]

    def test_json_prepared_system_schema_marker_appears_once(self):
        """JSON prepared system 中目标 schema 标记只出现一次（唯一注入点）。"""
        article_type = get_skeleton_article_type("form_howto")
        assert article_type is not None
        selected = [
            _selected("a", rank=0, title="标题A", quoted_texts=["被引片段A"]),
            _selected("b", rank=1, title="标题B", quoted_texts=["被引片段B"]),
        ]
        bodies = _bodies(*selected)
        combo = ComboInput(
            normalized_domain="example.com",
            site_name="示例站",
            article_type=article_type,
            urls=[u.value for u in selected],
        )
        request = build_skeleton_synthesize_json_request(
            combo=combo, urls=[u.value for u in selected], bodies=bodies
        )
        # schema 文本只经 prepared parsed builder 注入一次，system builder 不内嵌：
        # "dropped_from_prior" 只出现在 schema 的 $defs 中（不在 required 列表），
        # 计数为 1 证明 schema 只注入一次；注入包装文本也只出现一次。
        assert '"schema_version"' in request.system_prompt
        assert request.system_prompt.count('"dropped_from_prior"') == 1
        assert request.system_prompt.count("JSON 对象必须符合以下 JSON Schema") == 1
        assert request.response_format == {"type": "json_object"}
        assert request.response_model is GuideJson
        # JSON 与 Markdown 使用同一渲染函数：两个 user prompt 中 URL 块相同
        markdown_request = build_skeleton_synthesize_markdown_request(
            combo=combo, urls=[u.value for u in selected], bodies=bodies
        )
        block = render_untrusted_source_block(
            title="标题A",
            url="https://example.com/a",
            quoted_texts=["被引片段A"],
            body="body-https://example.com/a",
        )
        assert block in request.user_prompt
        assert block in markdown_request.user_prompt


def _valid_guide() -> GuideJson:
    """schema 合法的小 guide：紧凑序列化远小于 20,000 上限。"""
    return GuideJson.model_validate(
        {
            "schema_version": 1,
            "title_pattern": {
                "template": "{主题}攻略",
                "examples": ["北京三日游攻略"],
                "notes": "标题包含核心关键词并点明攻略属性",
            },
            "sections": [
                {
                    "order": 1,
                    "role": "hook",
                    "heading_pattern": "为什么选择{主题}",
                    "purpose": "开头制造吸引力",
                    "fill": {
                        "information_types": ["适用人群"],
                        "sentence_patterns": ["{人群}最关心的{话题}"],
                        "evidence_usage": ["引用样本中的使用体验"],
                    },
                    "citation_hotspot": {
                        "is_hotspot": True,
                        "evidence": "多家样本都提到{要点}",
                    },
                }
            ],
            "overall_fill_guidance": ["按 hook 展开全文"],
            "source_observations": ["样本标题均含关键词"],
        }
    )


class TestGuideWrapperBudget:
    """P1-2：Markdown 真实请求与预算模型同口径（guide 固定包装 20 字符）。

    预算阶段回调不带 guide_json，其长度用 G + W 预留；真实请求带 guide 时
    实际开销 = guide 序列化长度 + W。本组断言两口径一致，并验证恰好边界。
    """

    def _combo(self, selected: Sequence[SelectedComboUrl]) -> ComboInput:
        article_type = get_skeleton_article_type("form_howto")
        assert article_type is not None
        return ComboInput(
            normalized_domain="example.com",
            site_name="示例站",
            article_type=article_type,
            urls=[u.value for u in selected],
        )

    def test_real_guide_embedding_matches_budget_model(self):
        """真实 guide 嵌入的开销 = 序列化长度 + 固定包装 W，与预算预留同口径。"""
        selected = [
            _selected("first", rank=0),
            _selected("second", rank=1),
        ]
        bodies = _bodies(*selected)
        combo = self._combo(selected)
        guide = _valid_guide()
        guide_chars = len(guide.model_dump_json(exclude_none=False))
        real = build_skeleton_synthesize_markdown_request(
            combo=combo, urls=[u.value for u in selected], bodies=bodies, guide_json=guide
        )
        no_guide = build_skeleton_synthesize_markdown_request(
            combo=combo, urls=[u.value for u in selected], bodies=bodies, guide_json=None
        )
        # 包装恒等：差值 = guide 序列化 + W（``## 已校验 guide_json`` 标题/换行/尾部空行）
        assert len(real.user_prompt) - len(no_guide.user_prompt) == guide_chars + W

    def test_exact_boundary_with_guide_reservation(self):
        """预算 = 无 guide prompt + G + W 恰好放下全部；少 1 字符则尾部淘汰。"""
        selected = [
            _selected("first", rank=0),
            _selected("second", rank=1),
        ]
        bodies = _bodies(*selected)
        combo = self._combo(selected)
        guide = _valid_guide()

        def md_builder(urls: Sequence[SelectedComboUrl]) -> PreparedLlmRequest:
            return build_skeleton_synthesize_markdown_request(
                combo=combo, urls=[u.value for u in urls], bodies=bodies, guide_json=None
            )

        def json_builder(urls: Sequence[SelectedComboUrl]) -> PreparedLlmRequest:
            return build_skeleton_synthesize_json_request(
                combo=combo, urls=[u.value for u in urls], bodies=bodies
            )

        no_guide_two = md_builder(selected)
        exact_max = no_guide_two.prompt_chars + G + W
        final = fit_urls_to_context_budget(
            selected,
            bodies,
            build_json_request=json_builder,
            build_markdown_request=md_builder,
            max_prompt_chars=exact_max,
        )
        assert len(final) == 2
        # 最终真实请求（含 guide 段）不超过预算模型（guide 长度 ≤ G 时恒成立）
        real_final = build_skeleton_synthesize_markdown_request(
            combo=combo, urls=[u.value for u in final], bodies=bodies, guide_json=guide
        )
        assert real_final.prompt_chars <= exact_max
        # 恰好少 1 字符：Markdown 放不下 2 条 → 从尾部淘汰 1 条
        final_less = fit_urls_to_context_budget(
            selected,
            bodies,
            build_json_request=json_builder,
            build_markdown_request=md_builder,
            max_prompt_chars=exact_max - 1,
        )
        assert [item.selection_rank for item in final_less] == [0]
