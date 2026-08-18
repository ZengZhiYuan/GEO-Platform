"""HTML 正文抽取纯函数（SPEC §6）。

从单个页面 HTML 中按候选评分选出一份正文纯文本；无 IO、无网络、不依赖 DB，
供抓取链路（httpx 拿到 HTML 后）优先使用，正文为 None 时才走 Playwright 回退。

候选来源（按文档顺序收集，各自提取为纯文本后参与评分）：
1. JSON-LD ``articleBody``：解析 ``<script type="application/ld+json">`` 中
   含 ``articleBody`` 字段的 Article 类型 JSON，取首个非空值（原始 HTML 实体
   先还原；内嵌 HTML 标签先剥离为纯文本再进入评分）。它是结构化权威正文，
   采用最高权重（+80）作为强优先候选；但不是无条件恒优先——当其他候选命中
   多条 ``quoted_texts`` 且长度优势足够大时，其得分可反超 JSON-LD，此时按
   「得分最高者胜出」规则选择该候选（SPEC §6 允许 quoted 加权，反超路径是
   合法行为，已在评分交互测试中锁定）。
2. 主容器：``<article>`` / ``<main>`` / ``[role=main]``，以及 id/class 含
   ``content|article|post|entry|main`` 的常见内容容器兜底（保守选择器列表，
   含侧栏词的容器除外）；同优先级多个元素按文档顺序拼接。主容器 +8。
3. 侧栏容器：``aside`` / ``nav`` / ``footer`` / ``[role=complementary]`` 及
   id/class 含 ``sidebar|nav|menu|footer|related|comment`` 的容器。侧栏是
   SPEC 明确要降权的来源，单独成候选参与评分，-25；否则 trafilatura 不会丢弃
   nav/footer/sidebar 类 div，降权将无从生效。
4. Trafilatura markdown：``trafilatura.extract(html, output_format="markdown")``，
   轻量去 Markdown 标记后作为中性候选。
5. Trafilatura 纯文本：``trafilatura.extract(html, output_format="txt")``，
   作为中性候选。

评分规则（需在 docstring 与测试中保持一致）：
- 基准分 = round(10 * log10(1 + 文本长度))：对数压缩，长度轻微加权，
  既避免侧栏短文本喧宾夺主，也不过度惩罚短文。
- JSON-LD +80（结构化权威正文，强优先；quoted 命中加权可反超）；主容器 +8；
  侧栏容器 -25。
- ``quoted_texts`` 命中：候选文本（去空白规范化后）包含某条引用文本
  （同样规范化）即 +12，多条命中等比累计；引用为空或未命中不影响。
- 得分最高且非空者返回；全部候选为空返回 None。并列时先收集者胜
  （JSON-LD 最优先，其次主容器）。

边界：
- 空 HTML / 纯空白返回 None；无标题、无 H2 不构成失败，不据此拒绝候选。
- 返回纯文本（去 HTML 标签、规范化空白、strip）。长度上限由调用方
  （fetch 的 max_chars）负责，本函数不截断。
- 禁止把 HTML 或正文作为业务数据持久化是持久化约束，本函数只返回文本。

实现说明：容器提取用标准库 ``html.parser``（单遍流式解析 + 浏览器式
未闭合恢复），不引入新依赖；JSON-LD 解析失败静默忽略，不影响其他候选；
trafilatura 调用异常按候选为空处理，保证函数全函数式（total）。
"""

from __future__ import annotations

import html
import json
import math
import re
from collections.abc import Sequence
from dataclasses import dataclass
from html.parser import HTMLParser

import trafilatura

# 评分权重（测试按此断言）
_JSON_LD_BONUS = 80  # 结构化权威正文：强优先，但可被 quoted 命中加权反超
_MAIN_BONUS = 8  # 主容器轻微加分
_SIDEBAR_PENALTY = 25  # 侧栏/导航/页脚容器降权
_QUOTED_HIT_BONUS = 12  # 每条 quoted_texts 命中加分

# 主容器标签优先级：article 最具体，其次 main，role=main，最后 id/class 兜底
_MAIN_TAG_RANK = {"article": 1, "main": 2}
# id/class 兜底命中词（常见站点主内容容器）
_MAIN_CONTENT_WORDS = ("content", "article", "post", "entry", "main")
# 侧栏/导航/页脚相关词：命中即归为侧栏候选（不参与主容器兜底）
_SIDEBAR_WORDS = (
    "sidebar",
    "nav",
    "menu",
    "footer",
    "related",
    "comment",
    "aside",
    "pager",
)
# HTML 空元素：HTMLParser 会按 starttag 回调，入栈后无 endtag 会破坏恢复链
_VOID_TAGS = frozenset(
    {
        "area", "base", "br", "col", "embed", "hr", "img", "input",
        "link", "meta", "param", "source", "track", "wbr",
    }
)

# 文本清洗
_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\u200b-\u200f\ufeff]")
_WS_RE = re.compile(r"\s+")
_TAG_RE = re.compile(r"<[^>]+>")
# Markdown 轻量清洗：链接保文本、去标题/强调/代码/引用/列表标记
_MD_LINK_RE = re.compile(r"\[([^\]]*)\]\([^)]*\)")
_MD_MARKERS_RE = re.compile(r"(?:\*{1,}|_{1,}|`{1,}|#{1,}|>{1,}|~{1,})")
_MD_LIST_RE = re.compile(r"^\s*(?:[-*+]\s+|\d+[.)]\s+)", flags=re.M)


@dataclass(frozen=True, slots=True)
class _Candidate:
    """候选：纯文本 + 来源类型，用于评分。"""

    text: str
    kind: str  # "jsonld" | "main" | "sidebar" | "neutral"


def _normalize_text(text: str) -> str:
    """去控制字符、折叠空白并 strip，得到可评分的纯文本。"""
    text = _CTRL_RE.sub("", text)
    text = _WS_RE.sub(" ", text)
    return text.strip()


def _strip_html_tags(text: str) -> str:
    """去 HTML 标签并还原实体，得到纯文本。

    标签替换为单个空格（块级/内联统一处理，再经 _normalize_text 折叠），
    避免 ``<p>`` 等块级标签之间的文字粘连；实体经 html.unescape 还原。
    供 JSON-LD articleBody 等内嵌 HTML 的来源剥离标记用。
    """
    text = _TAG_RE.sub(" ", text)
    return html.unescape(text)


def _markdown_to_text(markdown: str) -> str:
    """把 Trafilatura markdown 轻量转纯文本（去常见标记）。"""
    text = _MD_LINK_RE.sub(r"\1", markdown)
    text = _MD_MARKERS_RE.sub(" ", text)
    text = _MD_LIST_RE.sub("", text)
    return _normalize_text(text)


def _attr_value(attrs: Sequence[tuple[str, str | None]], key: str) -> str:
    """取 HTMLParser 属性值（键已小写）；缺失返回空串。"""
    for name, value in attrs:
        if name == key:
            return (value or "").strip()
    return ""


class _ContainerCollector(HTMLParser):
    """单遍流式解析：收集主容器 / 侧栏容器 / JSON-LD 脚本。

    文本归属采用「最内层有归属容器」规则：数据段落入栈顶向下遇到的第一个
    ``main`` / ``sidebar`` / ``script-jsonld`` 容器，避免嵌套容器重复计数、
    避免侧栏文本污染主容器。``script`` / ``style`` 内容不透传给父容器。
    未闭合标签按浏览器方式恢复：endtag 时弹出到匹配的开标签为止。
    """

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._stack: list[dict] = []
        self.main_elements: list[tuple[int, str]] = []  # (优先级, 文本)
        self.sidebar_elements: list[str] = []
        self.jsonld_raw: list[str] = []

    def _classify(self, tag: str, attrs: Sequence[tuple[str, str | None]]):
        """按标签/属性分类容器，返回 (kind, rank)；无归属返回 (None, None)。"""
        if tag == "script":
            script_type = _attr_value(attrs, "type").lower()
            if "application/ld+json" in script_type:
                return "script-jsonld", None
            return "script-other", None
        if tag == "style":
            return "script-other", None
        if tag in _MAIN_TAG_RANK:
            return "main", _MAIN_TAG_RANK[tag]
        if tag in ("aside", "nav", "footer"):
            return "sidebar", None
        role = _attr_value(attrs, "role").lower()
        if role == "main":
            return "main", 3
        if role == "complementary":
            return "sidebar", None
        ids_class = " ".join(
            (_attr_value(attrs, "id"), _attr_value(attrs, "class"))
        ).casefold()
        if any(word in ids_class for word in _SIDEBAR_WORDS):
            return "sidebar", None
        if any(word in ids_class for word in _MAIN_CONTENT_WORDS):
            return "main", 4
        return None, None

    def _push(self, tag: str, attrs: Sequence[tuple[str, str | None]]) -> None:
        kind, rank = self._classify(tag, attrs)
        # 位于侧栏容器内部的所有元素视为侧栏（如侧栏里的 <article> 推荐卡片）
        if kind not in ("script-other", "script-jsonld"):
            for scope in reversed(self._stack):
                inner_kind = scope["kind"]
                if inner_kind == "sidebar":
                    kind, rank = "sidebar", None
                    break
                if inner_kind in ("main", "script-jsonld", "script-other"):
                    break
        self._stack.append(
            {"tag": tag, "kind": kind, "rank": rank, "buffer": []}
        )

    def handle_starttag(self, tag, attrs):
        if tag in _VOID_TAGS:
            return
        self._push(tag, attrs)

    def handle_startendtag(self, tag, attrs):
        if tag in _VOID_TAGS:
            return
        self._push(tag, attrs)
        self._pop()

    def handle_data(self, data):
        # 从栈顶向下找第一个有归属的容器：main/sidebar 收文本、jsonld 收原文、
        # 其它 script/style 内容丢弃；无归属（body 直挂文本）丢弃。
        for scope in reversed(self._stack):
            kind = scope["kind"]
            if kind in ("main", "sidebar"):
                scope["buffer"].append(data)
                return
            if kind == "script-jsonld":
                scope["buffer"].append(data)
                return
            if kind == "script-other":
                return
        # 无归属容器：丢弃

    def handle_endtag(self, tag):
        # 浏览器式恢复：找到匹配的开标签，弹出其上所有未闭合节点
        for index in range(len(self._stack) - 1, -1, -1):
            if self._stack[index]["tag"] == tag:
                for _ in range(len(self._stack) - 1, index - 1, -1):
                    self._pop()
                return

    def close(self):
        super().close()
        while self._stack:
            self._pop()

    def _pop(self):
        scope = self._stack.pop()
        kind = scope["kind"]
        if kind == "main":
            # 块级数据块以单个空格拼接，等效于 trafilatura 的换行归一化
            text = _normalize_text(" ".join(scope["buffer"]))
            if text:
                self.main_elements.append((scope["rank"], text))
        elif kind == "sidebar":
            text = _normalize_text(" ".join(scope["buffer"]))
            if text:
                self.sidebar_elements.append(text)
        elif kind == "script-jsonld":
            raw = "".join(scope["buffer"])
            if raw.strip():
                self.jsonld_raw.append(raw)
        # script-other / None 丢弃


def _iter_article_bodies(root) -> list[str]:
    """显式栈深度遍历 JSON，产出所有非空字符串 articleBody 值（文档序）。

    用显式栈替代递归，避免深层嵌套 JSON 触发 RecursionError 穿透到调用方；
    孩子节点逆序入栈，保证与先前的递归版一致的先序遍历顺序
    （节点自身 articleBody 先于其子孙，兄弟按文档序）。
    """
    bodies: list[str] = []
    stack = [root]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            body = node.get("articleBody")
            if isinstance(body, str) and body.strip():
                bodies.append(body)
            stack.extend(reversed(node.values()))
        elif isinstance(node, list):
            stack.extend(reversed(node))
    return bodies


def _extract_jsonld_bodies(collector: _ContainerCollector) -> str | None:
    """取首个非空 JSON-LD articleBody；解析失败或非文章类型静默忽略。

    articleBody 内嵌 HTML 标签时先剥离标签再规范化（真实站点常见），
    保证候选是纯文本而非带标记噪声的原文。
    """
    for raw in collector.jsonld_raw:
        try:
            data = json.loads(html.unescape(raw).strip())
        except (ValueError, RecursionError):
            # JSONDecodeError 是 ValueError 子类；RecursionError 来自超深层
            # 嵌套导致的解析器栈溢出。畸形 JSON 整体忽略该脚本块。
            continue
        for body in _iter_article_bodies(data):
            normalized = _normalize_text(_strip_html_tags(body))
            if normalized:
                return normalized
    return None


def _extract_main_container_text(collector: _ContainerCollector) -> str | None:
    """主容器候选：取优先级最高的容器类型，同优先级元素按文档序拼接。"""
    if not collector.main_elements:
        return None
    best_rank = min(rank for rank, _ in collector.main_elements)
    parts = [text for rank, text in collector.main_elements if rank == best_rank]
    return "\n".join(parts)


def _extract_sidebar_text(collector: _ContainerCollector) -> str | None:
    """侧栏候选：全部侧栏/导航/页脚元素按文档序拼接。"""
    if not collector.sidebar_elements:
        return None
    return "\n".join(collector.sidebar_elements)


def _extract_trafilatura_texts(html_text: str) -> tuple[str | None, str | None]:
    """Trafilatura markdown 与纯文本候选；异常按空处理。"""
    try:
        md_raw = trafilatura.extract(html_text, output_format="markdown")
        txt_raw = trafilatura.extract(html_text, output_format="txt")
    except Exception:  # noqa: BLE001 — 保底全函数式，异常不阻断其他候选
        return None, None
    md = _markdown_to_text(md_raw) if md_raw else None
    txt = _normalize_text(txt_raw) if txt_raw else None
    return (md or None), (txt or None)


def _collect_candidates(html_text: str) -> list[_Candidate]:
    """按候选来源顺序收集非空候选（顺序即并列时的优先级）。"""
    collector = _ContainerCollector()
    collector.feed(html_text)
    collector.close()

    candidates: list[_Candidate] = []

    jsonld_body = _extract_jsonld_bodies(collector)
    if jsonld_body:
        candidates.append(_Candidate(text=jsonld_body, kind="jsonld"))

    main_text = _extract_main_container_text(collector)
    if main_text:
        candidates.append(_Candidate(text=main_text, kind="main"))

    sidebar_text = _extract_sidebar_text(collector)
    if sidebar_text:
        candidates.append(_Candidate(text=sidebar_text, kind="sidebar"))

    md_text, txt_text = _extract_trafilatura_texts(html_text)
    if md_text:
        candidates.append(_Candidate(text=md_text, kind="neutral"))
    if txt_text:
        candidates.append(_Candidate(text=txt_text, kind="neutral"))

    return candidates


def _quoted_hits(text: str, quoted_texts: Sequence[str]) -> int:
    """候选文本命中的引用条目数（去空白规范化后子串匹配，每条至多一次）。"""
    normalized = " ".join(text.split())
    hits = 0
    for quoted in quoted_texts:
        quoted_norm = " ".join(quoted.split())
        if quoted_norm and quoted_norm in normalized:
            hits += 1
    return hits


def _score_candidate(candidate: _Candidate, quoted_texts: Sequence[str]) -> int:
    """候选评分：对数长度基准 + 类型权重 + quoted 命中加分。"""
    score = round(10 * math.log10(1 + len(candidate.text)))
    if candidate.kind == "jsonld":
        score += _JSON_LD_BONUS
    elif candidate.kind == "main":
        score += _MAIN_BONUS
    elif candidate.kind == "sidebar":
        score -= _SIDEBAR_PENALTY
    score += _QUOTED_HIT_BONUS * _quoted_hits(candidate.text, quoted_texts)
    return score


def extract_article_body(
    html_text: str,
    *,
    quoted_texts: Sequence[str] = (),
) -> str | None:
    """从 HTML 抽取正文纯文本；返回最高分非空候选，全部为空返回 None。

    Args:
        html_text: 页面原始 HTML 字符串。
        quoted_texts: 平台实际引用的句子列表，命中加权（每条 +12）；
            为空或未命中不影响主流程。

    Returns:
        规范化空白并 strip 的正文纯文本；无可用候选返回 None。
        本函数不截断长度（上限由调用方 max_chars 负责）。
    """
    if not html_text or not html_text.strip():
        return None

    best: _Candidate | None = None
    best_score = -1
    for candidate in _collect_candidates(html_text):
        score = _score_candidate(candidate, quoted_texts)
        if best is None or score > best_score:
            best = candidate
            best_score = score
    return best.text if best else None
