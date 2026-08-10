"""品牌匹配器 `match_brands_in_text` 与公共内核 `match_brand_text` 的测试。

重点覆盖同一品牌内不同匹配模式命中区间重叠时的去重口径：
短词落在长词内部时，一次出现只计一次 `mention_count`。
"""

from __future__ import annotations

from app.geo_monitoring.models import Brand, BrandAlias
from app.geo_monitoring.services.brand_matcher import (
    match_brand_text,
    match_brands_in_text,
    normalize_brand_match_text,
)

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


# ---------------------------------------------------------------------------
# 公共内核 match_brand_text / normalize_brand_match_text
# ---------------------------------------------------------------------------


def test_normalize_brand_match_text_nfkc_casefold_and_whitespace():
    # 全角字母经 NFKC + casefold 后归一为小写半角
    assert normalize_brand_match_text("ＳＯＮＧＣＩＴＹ") == "songcity"
    # 连续水平空白收敛为单个空格、3 个及以上换行收敛为 2 个、回车统一为换行
    assert normalize_brand_match_text("a\t\tb\r\n\r\n\r\nc") == "a b\n\nc"


def test_match_brand_text_canonical_name_hit():
    # 标准品牌名按 contains 模式命中
    match = match_brand_text("我在杭州宋城玩了一天", canonical_name="杭州宋城")

    assert match.matched is True
    assert match.matched_terms == ("杭州宋城",)
    assert match.deduped_spans == ((2, 6),)
    assert match.spans == ((2, 6),)


def test_match_brand_text_nfkc_fullwidth_songcity_matches_ascii():
    # ＳＯＮＧＣＩＴＹ 与 songcity 经 NFKC + casefold 后互相命中
    match = match_brand_text("推荐去ＳＯＮＧＣＩＴＹ", canonical_name="songcity")

    assert match.matched is True
    assert match.matched_terms == ("songcity",)


def test_match_brand_text_whitespace_newline_normalized_hit():
    # 连续水平空白（含制表符）归一化为单个空格后仍能命中品牌名
    match = match_brand_text("杭州\t 宋城", canonical_name="杭州 宋城")

    assert match.matched is True
    assert match.matched_terms == ("杭州 宋城",)


def test_match_brand_text_newline_is_preserved_not_collapsed():
    # 归一化保留换行（\r\n/\r→\n，\n{3,}→\n\n，但不把换行折叠为空格）。
    # 规范名 "杭州宋城" 不含换行，故正文 "杭州\n宋城" 归一化后为 "杭州\n宋城"，
    # 与 "杭州宋城" 不构成子串匹配——明确这一点让 "归一化后命中" 的边界可预期。
    assert normalize_brand_match_text("杭州\n宋城") == "杭州\n宋城"
    match = match_brand_text("杭州\n宋城", canonical_name="杭州宋城")

    assert match.matched is False
    assert match.matched_terms == ()


def test_match_brand_text_enabled_contains_alias_hits():
    # 启用的 contains 别名命中
    alias = _alias(SONG_BRAND_ID, "宋城千古情", match_mode="contains")
    match = match_brand_text("宋城千古情很精彩", canonical_name="杭州宋城", aliases=(alias,))

    assert match.matched is True
    assert set(match.matched_terms) == {"宋城千古情"}


def test_match_brand_text_disabled_alias_does_not_hit():
    # 禁用别名不参与匹配：内核 match_brand_text 不再过滤 enabled（由调用方负责），
    # 因此这里通过 match_brands_in_text 验证端到端的禁用过滤口径。
    brand = _brand(SONG_BRAND_ID, "杭州宋城")
    alias = _alias(SONG_BRAND_ID, "宋城千古情", match_mode="contains", enabled=False)
    result = _match("宋城千古情很精彩", [brand], {SONG_BRAND_ID: [alias]})[SONG_BRAND_ID]

    assert result.is_mentioned is False
    assert result.mention_count == 0
    assert result.context_json["matched_terms"] == []


def test_match_brand_text_exact_alias_word_boundary():
    # exact 别名保持整词边界语义：嵌入更长词时不应命中
    alias = _alias(SONG_BRAND_ID, "宋城", match_mode="exact")
    embedded = match_brand_text("杭州宋城千古情", canonical_name="other", aliases=(alias,))
    isolated = match_brand_text("杭州 宋城 演出", canonical_name="other", aliases=(alias,))

    assert embedded.matched is False
    assert isolated.matched is True
    assert isolated.matched_terms == ("宋城",)


def test_match_brand_text_context_alias_with_keyword_hits():
    # context 别名在上下文关键词出现时命中
    alias = _alias(
        SONG_BRAND_ID,
        "宋城",
        match_mode="context",
        context_keywords=["演出"],
    )
    match = match_brand_text("宋城演出很精彩", canonical_name="杭州宋城", aliases=(alias,))

    assert match.matched is True
    assert set(match.matched_terms) == {"宋城"}


def test_match_brand_text_context_alias_without_keyword_misses():
    # context 别名缺少上下文关键词时不命中（标准名也故意不在文本里）
    alias = _alias(
        SONG_BRAND_ID,
        "宋城",
        match_mode="context",
        context_keywords=["演出"],
    )
    match = match_brand_text("宋城风景不错", canonical_name="杭州宋城", aliases=(alias,))

    assert match.matched is False
    assert match.matched_terms == ()


def test_match_brand_text_overlap_keeps_spans_and_dedupes():
    # 标准名“杭州宋城”与短别名“宋城”重叠：
    # - deduped_spans 去重为 1 个区间（保留更长的“杭州宋城”）
    # - spans 保留所有原始命中区间（含被去重掉的“宋城”）
    # - matched_terms 保留全部曾命中的词
    alias = _alias(SONG_BRAND_ID, "宋城", match_mode="contains")
    match = match_brand_text("杭州宋城", canonical_name="杭州宋城", aliases=(alias,))

    assert match.matched is True
    assert set(match.matched_terms) == {"杭州宋城", "宋城"}
    # 去重后只剩更长区间（“杭州宋城”起始 0、长度 4）
    assert match.deduped_spans == ((0, 4),)
    # 原始区间需同时包含两个命中：长词区间 (0,4) 与短词区间 (2,4)
    assert sorted(match.spans) == [(0, 4), (2, 4)]


def test_match_brand_text_latin_contains_uses_ascii_word_boundary():
    # 拉丁 contains 采用 ASCII 词边界，避免短别名误判（AI ⊂ SAID）
    alias = _alias(SONG_BRAND_ID, "AI", match_mode="contains")
    embedded = match_brand_text("SAID nothing", canonical_name="杭州宋城", aliases=(alias,))
    isolated = match_brand_text("try AI travel", canonical_name="杭州宋城", aliases=(alias,))

    assert embedded.matched is False
    assert isolated.matched is True
    assert isolated.hit_match_type == "alias"
    assert isolated.hit_raw_term == "AI"


def test_match_brand_text_rejects_single_char_cjk_alias():
    # 单字中文别名过短，禁止无边界子串误判（城 ⊂ 城市）
    alias = _alias(SONG_BRAND_ID, "城", match_mode="contains")
    match = match_brand_text("城市文旅推荐", canonical_name="杭州宋城", aliases=(alias,))

    assert match.matched is False


def test_match_brand_text_exposes_canonical_hit_evidence_fields():
    match = match_brand_text("推荐杭州宋城", canonical_name="杭州宋城")

    assert match.matched is True
    assert match.hit_match_type == "canonical_name"
    assert match.hit_raw_term == "杭州宋城"
    assert match.hit_normalized_term == normalize_brand_match_text("杭州宋城")
