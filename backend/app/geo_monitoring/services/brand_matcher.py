"""品牌与别名提及规则匹配。"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from app.geo_monitoring.models import Brand, BrandAlias

_MAX_PROVIDER_TEXT_LENGTH = 2000
_MAX_PROVIDER_RANKINGS = 20
_SAFE_PROVIDER_RANKING_KEYS = frozenset({"brand", "name", "rank", "position"})


@dataclass(frozen=True)
class BrandMatchResult:
    brand_id: int
    is_mentioned: bool
    mention_count: int
    first_position: int | None
    context_json: dict


def normalize_answer_text(text: str) -> str:
    """将平台回答标准化为可用于规则分析的纯文本。"""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    normalized = re.sub(r"[ \t]+", " ", normalized)
    normalized = re.sub(r"\n{3,}", "\n\n", normalized)
    return normalized.strip()


def match_brands_in_text(
    text: str,
    brands: list[Brand],
    aliases_by_brand: dict[int, list[BrandAlias]],
) -> list[BrandMatchResult]:
    """对项目品牌及启用别名执行 exact / contains / context 规则匹配。

    同一品牌内若不同匹配模式的命中区间相互重叠，``mention_count`` 只计一次：
    优先保留更长的命中区间，长度相同时按更早出现稳定去重。不同品牌之间互不去重。

    ``first_position`` 取该品牌所有原始命中区间的最早起始位置（不受去重影响），
    以免短词早于长词的部分重叠场景把首次出现位置推迟、进而扭曲本地排名。
    """
    normalized = normalize_answer_text(text)
    lowered = normalized.lower()
    results: list[BrandMatchResult] = []

    for brand in brands:
        patterns = _brand_patterns(brand, aliases_by_brand.get(brand.id, ()))
        matched_terms: list[str] = []
        spans: list[tuple[int, int]] = []
        # 汇总各匹配模式命中的区间与术语
        for pattern in patterns:
            found = _find_matches(normalized, lowered, pattern)
            if found:
                matched_terms.append(pattern.term)
                spans.extend(found)
        deduped_spans = _dedup_overlapping_spans(spans)
        mention_count = len(deduped_spans)
        # first_position 用原始命中最早起始位置，去重只影响 mention_count
        first_position = min((start for start, _ in spans), default=None)
        results.append(
            BrandMatchResult(
                brand_id=brand.id,
                is_mentioned=mention_count > 0,
                mention_count=mention_count,
                first_position=first_position,
                context_json={"matched_terms": matched_terms},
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
    match_mode: str
    context_keywords: tuple[str, ...]


# 构建品牌名与启用别名的匹配模式列表
def _brand_patterns(brand: Brand, aliases: list[BrandAlias]) -> list[_MatchPattern]:
    # 品牌名默认 contains 匹配，再叠加启用别名的规则
    patterns = [
        _MatchPattern(term=brand.brand_name, match_mode="contains", context_keywords=())
    ]
    for alias in aliases:
        if not alias.enabled:
            continue
        patterns.append(
            _MatchPattern(
                term=alias.alias_name,
                match_mode=alias.match_mode,
                context_keywords=tuple(alias.context_keywords or ()),
            )
        )
    return patterns


# 按 match_mode 在文本中查找匹配区间 [start, end)
def _find_matches(
    normalized: str,
    lowered: str,
    pattern: _MatchPattern,
) -> list[tuple[int, int]]:
    term = pattern.term.strip()
    if not term:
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
