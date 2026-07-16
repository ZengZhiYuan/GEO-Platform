"""品牌匹配器 `match_brands_in_text` 的测试。

重点覆盖同一品牌内不同匹配模式命中区间重叠时的去重口径：
短词落在长词内部时，一次出现只计一次 `mention_count`。
"""

from __future__ import annotations

from app.geo_monitoring.models import Brand, BrandAlias
from app.geo_monitoring.services.brand_matcher import match_brands_in_text

SONG_BRAND_ID = 101


def _brand(brand_id: int, name: str) -> Brand:
    return Brand(id=brand_id, project_id=1, brand_name=name)


def _alias(
    brand_id: int,
    alias_name: str,
    *,
    match_mode: str = "contains",
    context_keywords: list[str] | None = None,
    enabled: bool = True,
) -> BrandAlias:
    return BrandAlias(
        brand_id=brand_id,
        alias_name=alias_name,
        match_mode=match_mode,
        context_keywords=list(context_keywords or []),
        enabled=enabled,
    )


def _song_brand_with_aliases() -> tuple[Brand, list[BrandAlias]]:
    """目标品牌“杭州宋城”，启用别名“宋城”与“宋城千古情”。"""
    brand = _brand(SONG_BRAND_ID, "杭州宋城")
    aliases = [
        _alias(SONG_BRAND_ID, "宋城"),
        _alias(SONG_BRAND_ID, "宋城千古情"),
    ]
    return brand, aliases


def _match(text, brands, aliases_by_brand):
    return {result.brand_id: result for result in match_brands_in_text(text, brands, aliases_by_brand)}


def test_brand_name_overlaps_shorter_alias_counts_once():
    # 品牌名“杭州宋城”自身包含别名“宋城”，正文只出现一次品牌全称
    brand = _brand(SONG_BRAND_ID, "杭州宋城")
    aliases = [_alias(SONG_BRAND_ID, "宋城")]
    result = _match("杭州宋城", [brand], {SONG_BRAND_ID: aliases})[SONG_BRAND_ID]

    assert result.mention_count == 1
    assert result.is_mentioned is True


def test_overlapping_alias_in_longer_phrase_counts_once():
    # “宋城千古情”同时命中“宋城”与“宋城千古情”，只算 1 次
    brand, aliases = _song_brand_with_aliases()
    result = _match("宋城千古情", [brand], {SONG_BRAND_ID: aliases})[SONG_BRAND_ID]

    assert result.mention_count == 1


def test_two_occurrences_of_overlapping_patterns_count_two():
    # 正文出现两次“宋城千古情”，最终应计 2 次（而非 4 次）
    brand, aliases = _song_brand_with_aliases()
    result = _match("宋城千古情，宋城千古情", [brand], {SONG_BRAND_ID: aliases})[SONG_BRAND_ID]

    assert result.mention_count == 2
    assert result.first_position == 0


def test_non_overlapping_occurrences_count_separately():
    # 独立的“宋城”和另一次“宋城千古情”不重叠，应计 2 次
    brand, aliases = _song_brand_with_aliases()
    result = _match("宋城是好地方，宋城千古情很精彩", [brand], {SONG_BRAND_ID: aliases})[SONG_BRAND_ID]

    assert result.mention_count == 2
    assert result.first_position == 0


def test_matched_terms_still_reflects_hit_patterns():
    # 去重后 matched_terms 仍要反映所有曾命中的词（“宋城”与“宋城千古情”都曾命中）
    brand, aliases = _song_brand_with_aliases()
    result = _match("宋城千古情", [brand], {SONG_BRAND_ID: aliases})[SONG_BRAND_ID]

    assert set(result.context_json["matched_terms"]) == {"宋城", "宋城千古情"}


def test_overlap_dedup_is_per_brand_only():
    # 不同品牌之间不去重：另一品牌名“宋城”虽落在“宋城千古情”内部，仍各自计数
    song_brand, song_aliases = _song_brand_with_aliases()
    other_brand = _brand(202, "宋城")
    results = _match(
        "宋城千古情",
        [song_brand, other_brand],
        {SONG_BRAND_ID: song_aliases, 202: []},
    )

    assert results[SONG_BRAND_ID].mention_count == 1
    assert results[202].mention_count == 1


def test_first_position_keeps_earliest_raw_hit_under_partial_overlap():
    # 短词（品牌名“杭州宋城”，起始 1）早于长词（别名“宋城千古情”，起始 3）且部分重叠：
    # mention_count 去重为 1，但 first_position 仍取所有原始命中的最早位置 1，
    # 而不是被去重推迟到长词起始 3（否则会扭曲 first_position 驱动的本地排名）。
    brand, aliases = _song_brand_with_aliases()
    result = _match("在杭州宋城千古情演出", [brand], {SONG_BRAND_ID: aliases})[SONG_BRAND_ID]

    assert result.mention_count == 1
    assert result.first_position == 1
