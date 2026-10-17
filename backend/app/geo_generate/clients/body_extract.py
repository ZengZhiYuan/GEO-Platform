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
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass, field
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
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "param",
        "source",
        "track",
        "wbr",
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

_TEXT_FIELD_NAMES = frozenset(
    {
        "articleBody",
        "body",
        "content",
        "description",
        "reviewBody",
        "reviewText",
        "summary",
        "text",
    }
)
_ARTICLE_TYPES = frozenset(
    {
        "Article",
        "BlogPosting",
        "DiscussionForumPosting",
        "NewsArticle",
        "Posting",
        "Review",
        "SocialMediaPosting",
    }
)
_SOCIAL_POST_TYPES = frozenset(
    {"DiscussionForumPosting", "Posting", "SocialMediaPosting"}
)
_COMMENT_TYPES = frozenset({"Comment", "UserComments"})
_JSON_SCRIPT_IDS = frozenset({"__NEXT_DATA__", "__NUXT_DATA__"})


@dataclass(frozen=True, slots=True)
class _Candidate:
    """候选：纯文本 + 来源类型，用于评分。"""

    text: str
    kind: str  # json_anchor/json_structured/dom_anchor/dom_main/sidebar/neutral/jsonld/main
    source: str = ""
    meta: dict[str, object] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class CandidateDiagnostic:
    """正文候选诊断信息：只暴露短预览，不返回完整候选正文。"""

    index: int
    kind: str
    chars: int
    score: int
    quoted_hits: int
    selected: bool
    preview: str


@dataclass(frozen=True, slots=True)
class ExtractionDiagnostic:
    """一次 HTML 正文抽取的候选评分结果。"""

    selected_index: int | None
    selected_kind: str | None
    selected_text: str | None
    candidates: list[CandidateDiagnostic]


def _normalize_text(text: str) -> str:
    """去控制字符、折叠空白并 strip，得到可评分的纯文本。"""
    text = html.unescape(text or "")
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


def _match_key(text: str) -> str:
    """正文/引用匹配键：忽略空白、标点、大小写与全半角差异。"""
    normalized = unicodedata.normalize("NFKC", _normalize_text(text)).casefold()
    return re.sub(r"[\s\W_]+", "", normalized, flags=re.UNICODE)


def _quote_segments(quoted_texts: Sequence[str]) -> list[str]:
    """把平台引用拆成可匹配的高信息片段，避免整段省略号导致失配。"""
    segments: list[str] = []
    seen: set[str] = set()
    for quoted in quoted_texts:
        raw_parts = re.split(r"[\n\r]+|\.{2,}|…+", quoted or "")
        for raw in raw_parts:
            text = _normalize_text(raw)
            if len(_match_key(text)) < 4:
                continue
            pieces = re.split(r"[。！？!?；;|｜]", text)
            for piece in (text, *pieces):
                piece = _normalize_text(piece)
                key = _match_key(piece)
                if len(key) < 4:
                    continue
                variants = [piece]
                if len(key) > 40:
                    variants = [
                        piece[:48],
                        piece[len(piece) // 3 : len(piece) // 3 + 48],
                    ]
                for item in variants:
                    item_key = _match_key(item)
                    if len(item_key) >= 4 and item_key not in seen:
                        seen.add(item_key)
                        segments.append(item)
    return segments[:24]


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
        self._stack.append({"tag": tag, "kind": kind, "rank": rank, "buffer": []})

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


@dataclass(slots=True)
class _DomNode:
    """轻量 DOM 节点，仅保存正文抽取所需的标签、属性、文本和孩子。"""

    tag: str
    attrs: dict[str, str]
    parent: "_DomNode | None"
    children: list["_DomNode"] = field(default_factory=list)
    texts: list[str] = field(default_factory=list)

    def text_content(self) -> str:
        parts: list[str] = []

        def visit(node: _DomNode) -> None:
            parts.extend(node.texts)
            for child in node.children:
                visit(child)

        visit(self)
        return _normalize_text(" ".join(parts))

    def selector_hint(self) -> str:
        value = self.tag
        node_id = self.attrs.get("id", "")
        classes = self.attrs.get("class", "")
        if node_id:
            value += f"#{node_id[:60]}"
        if classes:
            value += "." + ".".join(classes.split()[:4])
        return value


class _AnchorContentParser(HTMLParser):
    """收集 JSON-LD / app-state JSON，同时构建轻量 DOM 文本树。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = _DomNode("document", {}, None)
        self._stack = [self.root]
        self.json_scripts: list[tuple[str, str]] = []
        self._script_kind: str | None = None
        self._script_buffer: list[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag, attrs):
        attrs_dict = {name: value or "" for name, value in attrs}
        if tag == "script":
            script_type = attrs_dict.get("type", "").lower()
            script_id = attrs_dict.get("id", "")
            if "application/ld+json" in script_type:
                self._script_kind = "jsonld"
                self._script_buffer = []
            elif "application/json" in script_type or script_id in _JSON_SCRIPT_IDS:
                self._script_kind = f"script:{script_id or script_type}"
                self._script_buffer = []
            else:
                self._script_kind = None
                self._skip_depth += 1
            return
        if tag == "style":
            self._skip_depth += 1
            return
        if tag in _VOID_TAGS:
            return
        parent = self._stack[-1]
        node = _DomNode(tag, attrs_dict, parent)
        parent.children.append(node)
        self._stack.append(node)

    def handle_startendtag(self, tag, attrs):
        if tag not in _VOID_TAGS and tag not in {"script", "style"}:
            self.handle_starttag(tag, attrs)
            self.handle_endtag(tag)

    def handle_data(self, data):
        if self._script_kind is not None:
            self._script_buffer.append(data)
            return
        if self._skip_depth:
            return
        if data.strip():
            self._stack[-1].texts.append(data)

    def handle_endtag(self, tag):
        if tag == "script":
            if self._script_kind is not None:
                self.json_scripts.append(
                    (self._script_kind, "".join(self._script_buffer))
                )
                self._script_kind = None
                self._script_buffer = []
            elif self._skip_depth:
                self._skip_depth -= 1
            return
        if tag == "style":
            if self._skip_depth:
                self._skip_depth -= 1
            return
        for index in range(len(self._stack) - 1, 0, -1):
            if self._stack[index].tag == tag:
                del self._stack[index:]
                return


def _load_script_json(kind: str, raw: str):
    text = html.unescape(raw).strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except (ValueError, RecursionError):
        pass
    match = re.search(r"=\s*({.*})\s*;?\s*$", text, flags=re.DOTALL)
    if not match:
        return None
    try:
        return json.loads(match.group(1))
    except (ValueError, RecursionError):
        return None


def _iter_json_objects(root) -> list[dict]:
    """显式栈遍历 JSON 对象，避免递归深度穿透。"""
    objects: list[dict] = []
    stack = [root]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            objects.append(node)
            stack.extend(reversed(list(node.values())))
        elif isinstance(node, list):
            stack.extend(reversed(node))
    return objects


def _type_names(node: dict) -> set[str]:
    value = node.get("@type") or node.get("type")
    if isinstance(value, str):
        return {value}
    if isinstance(value, list):
        return {str(item) for item in value}
    return set()


def _sibling_text_from_json_object(node: dict, field_name: str) -> str:
    preferred = (
        "articleBody",
        "text",
        "content",
        "body",
        "description",
        "summary",
        "reviewBody",
        "reviewText",
    )
    parts: list[str] = []
    for key in preferred:
        value = node.get(key)
        if isinstance(value, str) and value.strip():
            parts.append(value)
    if not parts and isinstance(node.get(field_name), str):
        parts.append(str(node[field_name]))
    return _normalize_text("\n".join(_strip_html_tags(item) for item in parts))


def _json_candidates(
    scripts: list[tuple[str, str]],
    quoted_texts: Sequence[str],
) -> list[_Candidate]:
    segments = _quote_segments(quoted_texts)
    candidates: list[_Candidate] = []
    for script_index, (kind, raw) in enumerate(scripts):
        data = _load_script_json(kind, raw)
        if data is None:
            continue
        for node_index, node in enumerate(_iter_json_objects(data)):
            node_types = _type_names(node)
            if node_types & _COMMENT_TYPES:
                continue
            present_fields = [
                field_name
                for field_name in (
                    "articleBody",
                    "text",
                    "content",
                    "body",
                    "description",
                    "summary",
                    "reviewBody",
                    "reviewText",
                )
                if isinstance(node.get(field_name), str) and node[field_name].strip()
            ]
            if not present_fields:
                continue
            text = _sibling_text_from_json_object(node, present_fields[0])
            if len(text) < 2:
                continue
            hits = _quoted_hits(text, segments)
            is_article = (
                bool(node_types & _ARTICLE_TYPES) or "articleBody" in present_fields
            )
            source_bonus = _JSON_LD_BONUS if is_article else 35
            if present_fields == ["description"] and not is_article:
                source_bonus = 20
            candidates.append(
                _Candidate(
                    text=text,
                    kind="json_anchor" if hits else "json_structured",
                    source=kind,
                    meta={
                        "fields": tuple(present_fields),
                        "types": tuple(sorted(node_types)),
                        "script_index": script_index,
                        "node_index": node_index,
                        "source_bonus": source_bonus,
                    },
                )
            )
    return candidates


def _node_bonus(node: _DomNode) -> tuple[str | None, int]:
    attrs = " ".join((node.attrs.get("id", ""), node.attrs.get("class", ""))).casefold()
    role = node.attrs.get("role", "").casefold()
    if (
        node.tag in ("aside", "nav", "footer")
        or role == "complementary"
        or any(word in attrs for word in _SIDEBAR_WORDS)
    ):
        return "sidebar", -_SIDEBAR_PENALTY
    if node.tag == "article":
        return "main", _MAIN_BONUS
    if node.tag == "main" or role == "main":
        return "main", _MAIN_BONUS
    if any(word in attrs for word in _MAIN_CONTENT_WORDS):
        return "main", _MAIN_BONUS
    return None, 0


def _iter_dom_nodes(root: _DomNode) -> list[_DomNode]:
    nodes: list[_DomNode] = []
    stack = [root]
    while stack:
        node = stack.pop()
        nodes.append(node)
        stack.extend(reversed(node.children))
    return nodes


def _dom_candidates(root: _DomNode, quoted_texts: Sequence[str]) -> list[_Candidate]:
    segments = _quote_segments(quoted_texts)
    candidates: list[_Candidate] = []
    seen_texts: set[str] = set()
    for node in _iter_dom_nodes(root):
        text = node.text_content()
        if not text:
            continue
        hits = _quoted_hits(text, segments)
        base_kind, bonus = _node_bonus(node)
        if base_kind is None and not hits:
            continue
        key = _match_key(text[:2000])
        if key in seen_texts:
            continue
        seen_texts.add(key)
        if base_kind == "sidebar":
            kind = "sidebar"
        elif hits:
            kind = "dom_anchor"
        else:
            kind = "dom_main"
        candidates.append(
            _Candidate(
                text=text,
                kind=kind,
                source=node.selector_hint(),
                meta={
                    "tag": node.tag,
                    "selector": node.selector_hint(),
                    "source_bonus": bonus,
                },
            )
        )
    return candidates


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


def _collect_candidates(
    html_text: str,
    quoted_texts: Sequence[str] = (),
) -> list[_Candidate]:
    """按候选来源顺序收集非空候选（顺序即并列时的优先级）。"""
    parser = _AnchorContentParser()
    parser.feed(html_text)
    parser.close()

    candidates: list[_Candidate] = []
    candidates.extend(_json_candidates(parser.json_scripts, quoted_texts))
    candidates.extend(_dom_candidates(parser.root, quoted_texts))

    md_text, txt_text = _extract_trafilatura_texts(html_text)
    if md_text:
        candidates.append(_Candidate(text=md_text, kind="neutral"))
    if txt_text:
        candidates.append(_Candidate(text=txt_text, kind="neutral"))

    return candidates


def _quoted_hits(text: str, quoted_texts: Sequence[str]) -> int:
    """候选文本命中的引用片段数（归一化后子串匹配，每片段至多一次）。"""
    if not quoted_texts:
        return 0
    segments = list(quoted_texts)
    if not segments:
        return 0
    normalized = _match_key(text)
    hits = 0
    for quoted in segments:
        quoted_norm = _match_key(quoted)
        if quoted_norm and quoted_norm in normalized:
            hits += 1
    return hits


def count_quoted_hits(text: str, *, quoted_texts: Sequence[str]) -> int:
    """文本对引用片段的命中数（与候选评分完全同口径）。

    供抓取层做「未命中引用即不采信正文」的闸门判断；空 quoted_texts
    返回 0（严格口径：无引文佐证视为未命中）。
    """
    return _quoted_hits(text, _quote_segments(quoted_texts))


def _score_candidate(candidate: _Candidate, quoted_texts: Sequence[str]) -> int:
    """候选评分：对数长度基准 + 类型权重 + quoted 命中加分。"""
    score = round(10 * math.log10(1 + len(candidate.text)))
    source_bonus = candidate.meta.get("source_bonus")
    if isinstance(source_bonus, int):
        score += source_bonus
    elif candidate.kind in ("jsonld", "json_structured"):
        score += _JSON_LD_BONUS
    elif candidate.kind == "json_anchor":
        score += _JSON_LD_BONUS + 15
    elif candidate.kind in ("main", "dom_main"):
        score += _MAIN_BONUS
    elif candidate.kind == "dom_anchor":
        score += 35
    elif candidate.kind == "sidebar":
        score -= _SIDEBAR_PENALTY
    score += _QUOTED_HIT_BONUS * _quoted_hits(candidate.text, quoted_texts)
    return score


def _is_social_json_candidate(candidate: _Candidate) -> bool:
    if not candidate.kind.startswith("json_"):
        return False
    raw_types = candidate.meta.get("types") or ()
    types = {str(item) for item in raw_types}
    return bool(types & _SOCIAL_POST_TYPES)


def _select_best_index(
    candidates: list[_Candidate],
    quoted_texts: Sequence[str],
) -> tuple[int | None, list[tuple[_Candidate, int, int]]]:
    best_index: int | None = None
    best_score = -10_000
    scored: list[tuple[_Candidate, int, int]] = []
    segments = _quote_segments(quoted_texts)
    for index, candidate in enumerate(candidates):
        score = _score_candidate(candidate, segments)
        hits = _quoted_hits(candidate.text, segments)
        scored.append((candidate, score, hits))
        if best_index is None or score > best_score:
            best_index = index
            best_score = score

    social_indices = [
        index
        for index, (candidate, _, _) in enumerate(scored)
        if _is_social_json_candidate(candidate)
    ]

    # 引文命中救援：评分最优候选零命中而存在命中候选时，改选命中最高者。
    # 结构化加分可能让 og:description 类短片段胜出（如头条移动 SSR 页），
    # 而引文命中是「该候选即被引正文」的直接证据；仅在本来会因未命中而
    # 失败的路径上改变选择，不影响已命中候选的既有排序。置于社交块之前，
    # 保留社交帖 JSON 对 DOM 噪声的最终权威。
    if segments:
        if best_index is None or scored[best_index][2] <= 0:
            hit_indices = [
                index for index, (_c, _s, hits) in enumerate(scored) if hits > 0
            ]
            if hit_indices:
                best_index = max(
                    hit_indices, key=lambda item: (scored[item][2], scored[item][1])
                )

    if social_indices:
        matched = [index for index in social_indices if scored[index][2] > 0]
        if matched:
            best_index = max(
                matched, key=lambda item: (scored[item][2], scored[item][1])
            )
        elif best_index is not None and candidates[best_index].kind == "dom_anchor":
            best_index = max(social_indices, key=lambda item: scored[item][1])

    return best_index, scored


def inspect_article_body_extraction(
    html_text: str,
    *,
    quoted_texts: Sequence[str] = (),
    preview_chars: int = 240,
) -> ExtractionDiagnostic:
    """诊断正文抽取候选与评分；不做 IO，不截断最终正文。

    供只读探查脚本解释「为什么最终选中了这段正文」。生产抓取默认仍只调用
    ``extract_article_body``，避免无诊断需求时构造候选预览。
    """
    if not html_text or not html_text.strip():
        return ExtractionDiagnostic(
            selected_index=None,
            selected_kind=None,
            selected_text=None,
            candidates=[],
        )

    candidates = _collect_candidates(html_text, quoted_texts)
    best_index, scored = _select_best_index(candidates, quoted_texts)

    diagnostics = [
        CandidateDiagnostic(
            index=index,
            kind=candidate.kind,
            chars=len(candidate.text),
            score=score,
            quoted_hits=hits,
            selected=index == best_index,
            preview=candidate.text[: max(0, preview_chars)],
        )
        for index, (candidate, score, hits) in enumerate(scored)
    ]
    selected = candidates[best_index] if best_index is not None else None
    return ExtractionDiagnostic(
        selected_index=best_index,
        selected_kind=selected.kind if selected is not None else None,
        selected_text=selected.text if selected is not None else None,
        candidates=diagnostics,
    )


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
    candidates = _collect_candidates(html_text, quoted_texts)
    best_index, _ = _select_best_index(candidates, quoted_texts)
    if best_index is not None:
        best = candidates[best_index]
    return best.text if best else None
