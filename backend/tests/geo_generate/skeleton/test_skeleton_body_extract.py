"""Task 5：HTML 正文抽取纯函数（SPEC §6）。

覆盖：JSON-LD 正文优先、主容器、quoted 命中加权、侧栏降权、无标题仍返回、
空 HTML 返回 None，以及候选评分交互（同长容器权重排序、quoted 命中加分、
JSON-LD 最高优先级）。

评分模型（与模块 docstring 一致）：
- 基准分 = round(10 * log10(1 + 文本长度))，对数压缩避免长文本喧宾夺主；
- JSON-LD +80（结构化权威正文，强优先；quoted 命中加权可反超）；
- 主容器（article/main/role=main/常见内容容器）+8；
- 侧栏容器（aside/nav/footer/role=complementary/id-class 含侧栏词）-25；
- 每条 quoted_texts 命中 +12（去空白规范化后子串匹配）。

说明：quoted 命中加权与侧栏降权都是相对权重。由于 trafilatura 输出通常是
主容器文本的超集，quoted 命中无法在主容器与 trafilatura 之间制造决定性差异，
因此「quoted 命中加权」以直接单测 _score_candidate 的方式验证（评分交互），
并用端到端用例验证「侧栏容器同时命中引用句子时，加权足以翻转降权」。
"""

from __future__ import annotations

import pytest

from app.geo_generate.clients.body_extract import (
    _Candidate,
    _score_candidate,
    extract_article_body,
    inspect_article_body_extraction,
)

# 侧栏降权 / quoted 翻转用例用到的固定文本
_CONTENT_TEXT = "产品核心功能说明与使用场景。" * 30  # 约 90 字符的主容器正文
_SIDEBAR_TEXT = "相关推荐内容" * 2000  # 约 12000 字符的侧栏文本（远超正文）


def _side_fixture(aside_inner: str, content: str = _CONTENT_TEXT) -> str:
    """正文容器 + 侧栏容器的 HTML；aside 会被 trafilatura 丢弃，仅本函数收集。"""
    return (
        "<html><body>"
        f'<div id="content"><p>{content}</p></div>'
        f'<aside class="related">{aside_inner}</aside>'
        "</body></html>"
    )


class TestJsonLdPriority:
    def test_jsonld_article_body_returned(self):
        """JSON-LD articleBody 非空时直接作为正文返回。"""
        html = (
            '<html><head><script type="application/ld+json">'
            '{"@context":"https://schema.org","@type":"NewsArticle",'
            '"headline":"H","articleBody":"JSON-LD 结构化正文。这是平台引用的句子。"}'
            "</script></head>"
            "<body><article><p>普通正文内容。</p></article></body></html>"
        )
        assert extract_article_body(html) == "JSON-LD 结构化正文。这是平台引用的句子。"

    def test_jsonld_beats_much_longer_main_container(self):
        """JSON-LD 即使很短也优先于长主容器。"""
        html = (
            '<html><head><script type="application/ld+json">'
            '{"@type":"Article","articleBody":"JSON-LD 结构化正文优先。"}'
            "</script></head>"
            "<body><article><p>"
            + "长正文内容段落。" * 300
            + "</p></article></body></html>"
        )
        assert extract_article_body(html) == "JSON-LD 结构化正文优先。"

    def test_malformed_jsonld_ignored(self):
        """无法解析的 JSON-LD 不影响主容器候选。"""
        html = (
            '<html><head><script type="application/ld+json">not-json{{</script></head>'
            "<body><article><p>正文内容来自主容器。</p></article></body></html>"
        )
        assert extract_article_body(html) == "正文内容来自主容器。"

    def test_jsonld_without_article_body_ignored(self):
        """非文章类型 JSON-LD（无 articleBody 字段）不作为正文。"""
        html = (
            '<html><head><script type="application/ld+json">'
            '{"@type":"Organization","name":"ACME"}</script></head>'
            "<body><article><p>正文内容来自主容器。</p></article></body></html>"
        )
        assert extract_article_body(html) == "正文内容来自主容器。"

    def test_jsonld_discussion_forum_posting_text_returned(self):
        """Trip Moment 类页面使用 DiscussionForumPosting.text 作为正文。"""
        html = (
            '<html><head><script type="application/ld+json">'
            '{"@type":"DiscussionForumPosting","headline":"宋城攻略",'
            '"text":"寶子們!春日逛宋城不用瞎做功課啦。核心主秀必看。",'
            '"comment":[{"@type":"Comment","text":"真美"}]}'
            "</script></head>"
            "<body><article>宋城攻略 作者分享的 Trip Moment 30 天前發布 今日天氣</article>"
            "</body></html>"
        )
        assert extract_article_body(html) == "寶子們!春日逛宋城不用瞎做功課啦。核心主秀必看。"

    def test_jsonld_comment_text_does_not_override_article_text(self):
        """Comment.text 不能作为主正文候选压过文章正文。"""
        html = (
            '<html><head><script type="application/ld+json">'
            '{"@type":"DiscussionForumPosting","text":"文章正文内容。",'
            '"comment":[{"@type":"Comment","text":"评论内容非常长非常长非常长"}]}'
            "</script></head><body></body></html>"
        )
        assert extract_article_body(html, quoted_texts=["评论内容非常长"]) == "文章正文内容。"

    def test_article_json_preferred_when_quote_matches_outer_dom_noise(self):
        """quoted_text 混入页面元信息时，详情页仍优先文章型 JSON 正文。"""
        html = (
            '<html><head><script type="application/ld+json">'
            '{"@type":"DiscussionForumPosting","text":"真正的笔记正文，包含游玩路线和避坑建议。"}'
            "</script></head>"
            '<body><div class="content">'
            "作者分享的 Trip Moment 30 天前發布 今日天氣。"
            "真正的笔记正文，包含游玩路线和避坑建议。"
            "</div></body></html>"
        )
        result = extract_article_body(
            html,
            quoted_texts=["作者分享的 Trip Moment 30 天前發布 今日天氣"],
        )
        assert result == "真正的笔记正文，包含游玩路线和避坑建议。"

    def test_jsonld_entity_unescaped(self):
        """JSON-LD 中的 HTML 实体在解析前被还原。"""
        html = (
            '<html><head><script type="application/ld+json">'
            '{"@type":"Article","articleBody":"实体 &amp; 符号被还原。"}'
            "</script></head><body></body></html>"
        )
        assert extract_article_body(html) == "实体 & 符号被还原。"

    def test_jsonld_article_body_html_stripped(self):
        """JSON-LD articleBody 内嵌 HTML 标签时剥离为纯文本（纯文本契约）。

        真实站点 articleBody 常带 ``<p>``/``<strong>``/``<a>`` 等标签，
        返回正文不得带标记噪声进入后续 LLM 结构化归纳。
        """
        html = (
            '<html><head><script type="application/ld+json">'
            '{"@type":"Article","articleBody":'
            '"<p>第一段正文。</p><p>第二段含<strong>强调</strong>与'
            '<a href=\\"https://example.com\\">链接文本</a>。</p>"}'
            "</script></head><body></body></html>"
        )
        result = extract_article_body(html)
        assert result is not None
        assert "<" not in result and ">" not in result  # 无任何标签残留
        assert "第一段正文" in result and "第二段含" in result
        assert "强调" in result and "链接文本" in result

    def test_jsonld_article_body_stripped_tags_and_entities(self):
        """剥离标签后再还原实体，两者组合得到纯文本。"""
        html = (
            '<html><head><script type="application/ld+json">'
            '{"@type":"Article","articleBody":'
            '"<p>AT&amp;T 与<strong>新版本</strong>对比</p>"}'
            "</script></head><body></body></html>"
        )
        result = extract_article_body(html)
        assert result is not None
        assert "<" not in result and ">" not in result
        assert "AT&T" in result and "新版本" in result

    def test_deeply_nested_jsonld_does_not_raise(self):
        """深层嵌套 JSON-LD 不抛 RecursionError：返回正文或回退到其他候选。

        articleBody 位于嵌套底部，遍历必须先穿过全部层级；无论解析成功
        （显式栈迭代）还是 json.loads 抛 RecursionError（捕获后忽略），
        函数都必须正常返回，不得把异常泄漏给调用方。
        """
        depth = 2000
        inner = '{"articleBody":"嵌套底部的正文。"}'
        payload = '{"a":' + '{"n":' * depth + inner + "}" * depth + "}"
        html = (
            '<html><head><script type="application/ld+json">' + payload + "</script></head>"
            "<body><article><p>主容器正文回退。</p></article></body></html>"
        )
        result = extract_article_body(html)  # 必须不抛异常
        assert result is not None
        assert result in {"嵌套底部的正文。", "主容器正文回退。"}


class TestMainContainer:
    @pytest.mark.parametrize(
        ("container_open", "container_close"),
        [
            ("<article>", "</article>"),
            ("<main>", "</main>"),
            ('<div role="main">', "</div>"),
            ('<div id="content">', "</div>"),
            ('<div class="post-entry">', "</div>"),
        ],
        ids=["article", "main", "role-main", "id-content", "class-post-entry"],
    )
    def test_main_container_extraction(self, container_open, container_close):
        """article / main / role=main / 常见内容容器均可作为主容器候选。"""
        body_text = "产品正文段落内容。功能说明与操作步骤。" * 8
        html = (
            "<html><body>"
            f"{container_open}<h1>标题</h1><p>{body_text}</p>{container_close}"
            "<nav><p>导航链接</p></nav>"
            "</body></html>"
        )
        assert extract_article_body(html) == f"标题 {body_text}"

    def test_no_title_still_returns(self):
        """无标题（无 h1/title 语义）不构成失败。"""
        html = "<html><body><article><p>没有标题的正文段落。</p></article></body></html>"
        assert extract_article_body(html) == "没有标题的正文段落。"

    def test_no_h2_still_returns(self):
        """无 H2 不构成失败，正文照常返回。"""
        html = (
            "<html><body><article><h3>小节标题</h3><p>正文内容段落。</p></article>"
            "</body></html>"
        )
        assert extract_article_body(html) == "小节标题 正文内容段落。"

    def test_plain_div_without_container_uses_trafilatura(self):
        """无任何语义容器的页面回退到 trafilatura 纯文本。"""
        html = "<html><body><div><p>无语义容器的普通页面正文。</p></div></body></html>"
        assert extract_article_body(html) == "无语义容器的普通页面正文。"

    def test_next_data_content_matched_by_quote_returned(self):
        """前端状态 JSON 中命中 quoted_text 的 content 可作为正文。"""
        html = (
            '<html><body><script id="__NEXT_DATA__" type="application/json">'
            '{"props":{"pageProps":{"items":[{"content":"集合页卡片正文，包含富春桃源游玩路线。"}]}}}'
            "</script><main>页面标题和导航</main></body></html>"
        )
        assert extract_article_body(
            html,
            quoted_texts=["富春桃源游玩路线"],
        ) == "集合页卡片正文，包含富春桃源游玩路线。"


class TestSidebarDemotion:
    def test_sidebar_demotion_main_container_wins(self):
        """侧栏文本远超正文时仍因降权落败，主容器胜出。

        该侧栏约 12000 字符，若仅按长度计算基准分会高于约 90 字符的正文；
        -25 降权使其得分低于主容器（主容器另有 +8 加成）。
        """
        html = _side_fixture(f"<p>{_SIDEBAR_TEXT}</p>")
        result = extract_article_body(html)
        assert result == _CONTENT_TEXT


class TestQuotedWeighting:
    def test_quoted_hits_can_flip_to_cited_sidebar(self):
        """quoted 命中加权足以翻转侧栏降权：命中引文的侧栏成为胜出候选。

        侧栏同时命中两条 quoted_texts（+12×2=24），叠加长度优势后压过主容器；
        trafilatura 会丢弃 aside，无法覆盖该命中。
        """
        quoted = ["被引用句子甲", "被引用句子乙"]
        html = _side_fixture(f"<p>{_SIDEBAR_TEXT} {quoted[0]} {quoted[1]}</p>")
        result = extract_article_body(html, quoted_texts=quoted)
        assert result is not None
        assert quoted[0] in result and quoted[1] in result
        assert result != _CONTENT_TEXT

    def test_quoted_texts_empty_has_no_effect(self):
        """quoted_texts 为空或全未命中不影响主流程。"""
        html = "<html><body><article><p>这里包含 被引用句子内容。</p></article></body></html>"
        assert extract_article_body(html) == "这里包含 被引用句子内容。"
        assert extract_article_body(html, quoted_texts=[]) == "这里包含 被引用句子内容。"
        assert extract_article_body(html, quoted_texts=["不存在的引用"]) == (
            "这里包含 被引用句子内容。"
        )

    def test_quoted_hits_end_to_end_overtake_jsonld(self):
        """端到端：quoted 命中加权使主容器反超 JSON-LD 成为正文来源。

        构造短 JSON-LD articleBody（无 quoted 命中，+80）与长主容器文本
        （命中 5 条 quoted，+12×5=60 + 长度 base + 主容器 +8），
        extract_article_body 应返回主容器文本而非权威 JSON-LD。
        """
        jsonld_text = "权威正文。"
        quoted = ["引用句甲", "引用句乙", "引用句丙", "引用句丁", "引用句戊"]
        body = "主容器长正文。" * 300 + "".join(quoted)
        html = (
            '<html><head><script type="application/ld+json">'
            f'{{"@type":"Article","articleBody":"{jsonld_text}"}}</script></head>'
            f'<body><div id="content"><p>{body}</p></div></body></html>'
        )
        result = extract_article_body(html, quoted_texts=quoted)
        assert result is not None
        assert result == body  # 精确返回主容器文本（trafilatura 输出即其超集）
        assert jsonld_text not in result

    def test_inspect_article_body_extraction_reports_scores_and_selection(self):
        """诊断接口返回候选评分、引用命中与最终选中项。"""
        html = (
            "<html><body>"
            "<article><p>正文包含 平台引用句子。</p></article>"
            "<aside>侧栏内容</aside>"
            "</body></html>"
        )
        diagnostic = inspect_article_body_extraction(
            html,
            quoted_texts=["平台引用句子"],
            preview_chars=8,
        )

        assert diagnostic.selected_text == "正文包含 平台引用句子。"
        assert diagnostic.selected_kind == "dom_anchor"
        assert diagnostic.selected_index is not None
        selected = diagnostic.candidates[diagnostic.selected_index]
        assert selected.kind == "dom_anchor"
        assert selected.quoted_hits == 1
        assert selected.selected is True
        assert selected.preview == "正文包含 平台引"


class TestQuotedHitRescue:
    """引文命中救援：评分最优候选零命中而存在命中候选时，改选命中最优。

    真实形态（头条移动 SSR 页）：短结构化片段（og:description 类，
    +80 结构化加分）以评分压过含引文命中的 DOM 正文候选，导致抓取层
    引文闸门误杀（quoted_not_matched）。救援以引文命中为「该候选即被引
    正文」的直接证据，仅在评分最优候选零命中时改变选择。
    """

    def test_rescue_picks_quoted_hit_candidate_over_short_json(self):
        quoted = ["被引用的关键句子内容甲"]
        body = "开篇导语补充。" * 40 + quoted[0] + "结尾说明文字。" * 40
        html = (
            '<html><head><script type="application/ld+json">'
            '{"@type":"Article","articleBody":"短结构化摘要。"}'
            "</script></head>"
            f'<body><article><p>{body}</p></article></body></html>'
        )
        # 无 quoted 时结构化片段按评分胜出（既有行为不变）
        assert extract_article_body(html) == "短结构化摘要。"
        result = extract_article_body(html, quoted_texts=quoted)
        assert result is not None
        assert quoted[0] in result
        assert result != "短结构化摘要。"

    def test_no_rescue_when_best_candidate_already_hits(self):
        """评分最优候选已命中引文时，救援不改变选择。"""
        quoted = ["结构化正文包含被引用句子。"]
        html = (
            '<html><head><script type="application/ld+json">'
            '{"@type":"Article","articleBody":"结构化正文包含被引用句子。"}'
            "</script></head>"
            "<body><article><p>普通长正文段落，不含引文内容。" * 50
            + "</p></article></body></html>"
        )
        assert extract_article_body(html, quoted_texts=quoted) == quoted[0]

    def test_no_rescue_when_no_candidate_hits(self):
        """全部候选零命中时保持评分选择（救援不制造幻觉命中）。"""
        html = (
            '<html><head><script type="application/ld+json">'
            '{"@type":"Article","articleBody":"短结构化摘要。"}'
            "</script></head>"
            "<body><article><p>正文内容完全不相关。</p></article></body></html>"
        )
        assert (
            extract_article_body(html, quoted_texts=["完全不存在的引用句子"])
            == "短结构化摘要。"
        )

    def test_rescue_prefers_more_hits_then_score(self):
        """多个命中候选时取（命中数, 评分）最高者。"""
        quoted = ["命中句子甲", "命中句子乙", "命中句子丙"]
        long_body = "铺垫内容。" * 30 + "".join(quoted)  # 命中 3 条的长正文
        short_body = "另一段正文。" * 5 + quoted[0]  # 命中 1 条的短正文
        html = (
            '<html><head><script type="application/ld+json">'
            '{"@type":"Article","articleBody":"短结构化摘要。"}'
            "</script></head>"
            "<body>"
            f'<div class="short"><p>{short_body}</p></div>'
            f'<article><p>{long_body}</p></article>'
            "</body></html>"
        )
        result = extract_article_body(html, quoted_texts=quoted)
        assert result is not None
        assert all(q in result for q in quoted)


class TestEmptyInput:
    @pytest.mark.parametrize(
        "empty",
        ["", "   \n\t ", "<html></html>", "<html><body></body></html>"],
        ids=["empty", "whitespace", "empty-html", "empty-body"],
    )
    def test_empty_html_returns_none(self, empty):
        assert extract_article_body(empty) is None

    def test_only_empty_containers_returns_none(self):
        """候选全部为空时返回 None。"""
        html = "<html><body><article></article><nav></nav></body></html>"
        assert extract_article_body(html) is None

    def test_script_without_article_body_returns_none(self):
        """仅有 JSON-LD 但无 articleBody 字段时返回 None。"""
        html = (
            '<html><body><script type="application/ld+json">'
            '{"@type":"Thing"}</script></body></html>'
        )
        assert extract_article_body(html) is None


class TestScoringInteraction:
    """评分交互：直接验证 _score_candidate 的加权模型。"""

    @staticmethod
    def _cand(text: str, kind: str = "neutral") -> _Candidate:
        return _Candidate(text=text, kind=kind)

    def test_same_length_kind_ordering(self):
        """等长文本下权重排序：sidebar < neutral < main < jsonld。"""
        text = "等长文本用于比较候选权重。"
        scores = {
            kind: _score_candidate(self._cand(text, kind), [])
            for kind in ("sidebar", "neutral", "main", "jsonld")
        }
        assert scores["sidebar"] < scores["neutral"] < scores["main"] < scores["jsonld"]

    def test_quoted_hits_increase_score(self):
        """quoted 命中加分，未命中不累计。"""
        cand = self._cand("正文包含 被引用句子 的内容。", "main")
        base = _score_candidate(cand, [])
        one_hit = _score_candidate(cand, ["被引用句子"])
        assert one_hit > base
        assert one_hit == _score_candidate(cand, ["被引用句子", "未命中的句子"])

    def test_jsonld_bonus_beats_long_main(self):
        """JSON-LD 加权使极短 JSON-LD 也高于超长主容器。"""
        short_jsonld = self._cand("短", "jsonld")
        long_main = self._cand("正" * 5000, "main")
        assert _score_candidate(short_jsonld, []) > _score_candidate(long_main, [])

    def test_quoted_hits_can_overtake_jsonld(self):
        """quoted 命中加权可反超 JSON-LD：权威 JSON-LD 被更高分候选取代。

        JSON-LD 是强优先候选而非无条件恒优先（SPEC §6 允许 quoted 加权）。
        评分模型下单条命中（+12）需主容器长度 base 差 >60 才能反超
        JSON-LD（+80），测试规模内改用多条命中等比累计制造真实反超。
        """
        quoted = ["引用句一", "引用句二", "引用句三", "引用句四", "引用句五", "引用句六"]
        jsonld_cand = self._cand("JSON-LD 权威正文。", "jsonld")
        quoted_main = self._cand("主容器正文。" + "".join(quoted), "main")
        # 命中 6 条（+72）叠加长度 base 优势，压过无命中的 JSON-LD（+80）
        assert _score_candidate(quoted_main, quoted) > _score_candidate(
            jsonld_cand, quoted
        )
        # 同一候选集无 quoted 命中时仍由 JSON-LD 领先
        assert _score_candidate(jsonld_cand, []) > _score_candidate(quoted_main, [])

    def test_quoted_match_normalizes_whitespace(self):
        """quoted 命中匹配忽略候选与引用文本的空白差异。"""
        cand = self._cand("正文 有 空白 的句子。", "neutral")
        assert _score_candidate(cand, ["有 空白 的"]) > _score_candidate(cand, [])

    def test_empty_quoted_texts_no_score_effect(self):
        """空 quoted_texts 等价于无命中。"""
        cand = self._cand("文本内容。", "neutral")
        assert _score_candidate(cand, []) == _score_candidate(cand, ())
        assert _score_candidate(cand, [""]) == _score_candidate(cand, [])
