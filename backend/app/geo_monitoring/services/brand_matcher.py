"""品牌与别名提及规则匹配。"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Any

from app.geo_monitoring.models import Brand, BrandAlias

_MAX_PROVIDER_TEXT_LENGTH = 2000
_MAX_PROVIDER_RANKINGS = 20
_SAFE_PROVIDER_RANKING_KEYS = frozenset({"brand", "name", "rank", "position"})
_ASCII_WORD_RE = re.compile(r"^[A-Za-z0-9_]+$")
_CJK_CHAR_RE = re.compile(r"[\u4e00-\u9fff]")


@dataclass(frozen=True)
class BrandMatchResult:
    brand_id: int
    is_mentioned: bool
    mention_count: int
    first_position: int | None
    context_json: dict


@dataclass(frozen=True)
class BrandTextMatch:
    """单品牌文本匹配内核结果。

    供 Answer 层 ``match_brands_in_text`` 与 Prompt 层 ``contains_brand`` 共享，
    避免出现两套独立的子串匹配规则。
    """

    matched: bool
    matched_terms: tuple[str, ...]
    # 所有原始命中区间，用于保持 first_position 既有语义
    spans: tuple[tuple[int, int], ...]
    # 同品牌重叠区间去重结果，用于 mention_count
    deduped_spans: tuple[tuple[int, int], ...]
    hit_raw_term: str | None = None
    hit_normalized_term: str | None = None
    hit_match_type: str | None = None


def normalize_answer_text(text: str) -> str:
    """将平台回答标准化为可用于规则分析的纯文本。"""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    normalized = re.sub(r"[ \t]+", " ", normalized)
    normalized = re.sub(r"\n{3,}", "\n\n", normalized)
    return normalized.strip()


def normalize_brand_match_text(text: str) -> str:
    """公共品牌匹配内核使用的文本归一化。

    相比 ``normalize_answer_text`` 增加了 NFKC 与 casefold，让全角字母（如
    ``ＳＯＮＧＣＩＴＹ``）与半角小写（``songcity``）能互相命中。归一化顺序固定：
    NFKC → casefold → 回车换行收敛 → 连续水平空白收敛 → 多余空行收敛 → 去首尾空白。
    """
    normalized = unicodedata.normalize("NFKC", text or "").casefold()
    normalized = normalized.replace("\r\n", "\n").replace("\r", "\n")
    normalized = re.sub(r"[ \t]+", " ", normalized)
    normalized = re.sub(r"\n{3,}", "\n\n", normalized)
    return normalized.strip()


def match_brand_text(
    text: str,
    *,
    canonical_name: str,
    aliases: tuple[BrandAlias, ...] = (),
) -> BrandTextMatch:
    """单品牌文本匹配内核。

    将标准品牌名与各别名统一为 ``_MatchPattern`` 后，复用 ``_find_matches`` 与
    ``_dedup_overlapping_spans`` 作为唯一匹配实现。标准品牌名固定按 ``contains``
    模式匹配；别名沿用各自的 ``match_mode`` 与 ``context_keywords``。

    调用方需事先过滤掉 ``enabled=False`` / ``is_deleted=True`` 的别名，本函数不再
    重复过滤，以保持匹配内核无副作用、且与 Answer/Prompt 两侧一致。
    """
    normalized = normalize_brand_match_text(text)
    lowered = normalized.lower()
    patterns = _patterns_from_name_and_aliases(canonical_name, aliases)

    matched_terms: list[str] = []
    spans: list[tuple[int, int]] = []
    first_hit: _MatchPattern | None = None
    for pattern in patterns:
        found = _find_matches(normalized, lowered, pattern)
        if found:
            matched_terms.append(pattern.term)
            spans.extend(found)
            if first_hit is None:
                first_hit = pattern
    deduped_spans = _dedup_overlapping_spans(spans)
    return BrandTextMatch(
        matched=bool(deduped_spans),
        matched_terms=tuple(matched_terms),
        spans=tuple(spans),
        deduped_spans=tuple(deduped_spans),
        hit_raw_term=first_hit.raw_term if first_hit else None,
        hit_normalized_term=first_hit.term if first_hit else None,
        hit_match_type=first_hit.match_type if first_hit else None,
    )


def match_brands_in_text(
    text: str,
    brands: list[Brand],
    aliases_by_brand: dict[int, list[BrandAlias]],
) -> list[BrandMatchResult]:
    """对项目品牌及启用别名执行 exact / contains / context 规则匹配。

    每个品牌逐个调用 ``match_brand_text``（公共内核）并映射为既有
    ``BrandMatchResult``：``mention_count`` 取去重后区间数，``first_position``
    取所有原始命中区间的最早起始位置（不受去重影响）。不同品牌之间互不去重。
    """
    results: list[BrandMatchResult] = []
    for brand in brands:
        # 保留既有 Answer 侧过滤口径：仅 enabled 别名参与匹配（is_deleted 的过滤
        # 由数据加载层负责；本任务不扩大范围，避免改变现有 Answer 结果语义）。
        enabled_aliases = tuple(
            alias for alias in aliases_by_brand.get(brand.id, ()) if alias.enabled
        )
        match = match_brand_text(
            text,
            canonical_name=brand.brand_name,
            aliases=enabled_aliases,
        )
        results.append(
            BrandMatchResult(
                brand_id=brand.id,
                is_mentioned=match.matched,
                mention_count=len(match.deduped_spans),
                first_position=min((start for start, _ in match.spans), default=None),
                context_json={"matched_terms": list(match.matched_terms)},
            )
        )
    return results


def build_provider_brand_context(provider_payload: dict[str, Any] | None) -> dict[str, Any]:
    """提取模力指数 provider 品牌字段，不覆盖本地确定性指标。"""
    if not provider_payload:
        return {}
    context: dict[str, Any] = {}

    position = provider_payload.get("mentionPosition")
    if isinstance(position, (int, float)) and not isinstance(position, bool):
        context["provider_mention_position"] = (
            int(position) if isinstance(position, float) and position.is_integer() else position
        )

    for source_key, target_key in (
        ("mentionContext", "provider_mention_context"),
        ("sentiment", "provider_sentiment"),
    ):
        value = provider_payload.get(source_key)
        if isinstance(value, str) and value.strip():
            context[target_key] = _truncate_provider_text(value.strip())

    for source_key, target_key in (
        ("competitorRankings", "provider_competitor_rankings"),
        ("allRankings", "provider_all_rankings"),
    ):
        value = provider_payload.get(source_key)
        if isinstance(value, list):
            safe_rankings = _sanitize_provider_rankings(value)
            if safe_rankings:
                context[target_key] = safe_rankings
    return context


def _truncate_provider_text(value: str) -> str:
    if len(value) <= _MAX_PROVIDER_TEXT_LENGTH:
        return value
    return value[:_MAX_PROVIDER_TEXT_LENGTH]


def _sanitize_provider_rankings(items: list[Any]) -> list[dict[str, Any]]:
    safe_items: list[dict[str, Any]] = []
    for item in items[:_MAX_PROVIDER_RANKINGS]:
        if not isinstance(item, dict):
            continue
        row: dict[str, Any] = {}
        for key in _SAFE_PROVIDER_RANKING_KEYS:
            if key not in item:
                continue
            value = item[key]
            if isinstance(value, str) and value.strip():
                row[key] = _truncate_provider_text(value.strip())
            elif isinstance(value, (int, float)) and not isinstance(value, bool):
                row[key] = int(value) if isinstance(value, float) and value.is_integer() else value
        if row:
            safe_items.append(row)
    return safe_items


def merge_brand_context_with_provider(
    match_context: dict[str, Any],
    provider_context: dict[str, Any],
) -> dict[str, Any]:
    if not provider_context:
        return match_context
    merged = dict(match_context)
    merged.update(provider_context)
    return merged


@dataclass(frozen=True)
class _MatchPattern:
    term: str
    raw_term: str
    match_mode: str
    context_keywords: tuple[str, ...]
    match_type: str


# 公共内核用：标准名固定 contains，别名沿用各自 match_mode 与 context_keywords；
# 术语文本经与正文相同的 normalize_brand_match_text 归一化，使全角/大小写两侧对称
def _patterns_from_name_and_aliases(
    canonical_name: str,
    aliases: tuple[BrandAlias, ...],
) -> list[_MatchPattern]:
    patterns = [
        _MatchPattern(
            term=normalize_brand_match_text(canonical_name),
            raw_term=canonical_name,
            match_mode="contains",
            context_keywords=(),
            match_type="canonical_name",
        )
    ]
    for alias in aliases:
        patterns.append(
            _MatchPattern(
                term=normalize_brand_match_text(alias.alias_name),
                raw_term=alias.alias_name,
                match_mode=alias.match_mode,
                context_keywords=tuple(
                    normalize_brand_match_text(kw)
                    for kw in (alias.context_keywords or ())
                ),
                match_type="alias",
            )
        )
    return patterns


def _is_ascii_word_term(term: str) -> bool:
    return bool(term) and bool(_ASCII_WORD_RE.fullmatch(term))


def _is_single_cjk_char(term: str) -> bool:
    return len(term) == 1 and bool(_CJK_CHAR_RE.fullmatch(term))


# 按 match_mode 在文本中查找匹配区间 [start, end)
def _find_matches(
    normalized: str,
    lowered: str,
    pattern: _MatchPattern,
) -> list[tuple[int, int]]:
    term = pattern.term.strip()
    if not term:
        return []
    # 单字中文别名过短，禁止无边界子串误判
    if pattern.match_type == "alias" and _is_single_cjk_char(term):
        return []
    term_lower = term.lower()
    if pattern.match_mode == "exact":
        # 整词边界精确匹配
        regex = re.compile(rf"(?<!\w){re.escape(term_lower)}(?!\w)", re.IGNORECASE)
        return [(match.start(), match.end()) for match in regex.finditer(normalized)]
    if pattern.match_mode == "context":
        # 需同时出现上下文关键词
        if term_lower not in lowered:
            return []
        if pattern.context_keywords and not any(
            keyword.lower() in lowered for keyword in pattern.context_keywords
        ):
            return []
    # 拉丁 contains：ASCII 词边界，避免 AI ⊂ SAID
    if pattern.match_mode in {"contains", "context"} and _is_ascii_word_term(term_lower):
        regex = re.compile(
            rf"(?<![A-Za-z0-9_]){re.escape(term_lower)}(?![A-Za-z0-9_])",
            re.IGNORECASE,
        )
        return [(match.start(), match.end()) for match in regex.finditer(normalized)]
    # contains / context 命中后均按子串出现位置枚举区间
    length = len(term_lower)
    return [(start, start + length) for start in _find_substring_positions(lowered, term_lower)]


# 同一品牌内对重叠命中区间去重：优先保留更长区间，长度相同时按更早出现保留
def _dedup_overlapping_spans(spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    # 按长度降序、起始升序排序后贪心选择互不重叠的区间，最后按起始位置升序返回
    ordered = sorted(spans, key=lambda span: (-(span[1] - span[0]), span[0]))
    selected: list[tuple[int, int]] = []
    for start, end in ordered:
        if any(not (end <= sel_start or start >= sel_end) for sel_start, sel_end in selected):
            continue
        selected.append((start, end))
    selected.sort(key=lambda span: span[0])
    return selected


# 枚举小写文本中 needle 的所有起始位置
def _find_substring_positions(haystack_lower: str, needle_lower: str) -> list[int]:
    positions: list[int] = []
    start = 0
    while True:
        index = haystack_lower.find(needle_lower, start)
        if index < 0:
            break
        positions.append(index)
        start = index + max(len(needle_lower), 1)
    return positions
