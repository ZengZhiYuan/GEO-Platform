"""模力指数第三方品牌排名归一化与合并纯函数测试。"""

from __future__ import annotations

import pytest

from app.geo_monitoring.analysis.provider_rankings import (
    NORMALIZATION_VERSION,
    ProviderBrandRankingItem,
    ProviderRankingPayload,
    merge_provider_rankings,
    normalize_provider_brand_name,
    parse_provider_ranking_payload,
)

TARGET_BRAND_ID = 10
COMPETITOR_BRAND_ID = 20


def _identity_map() -> dict[str, int]:
    """精确品牌名/别名 → brand_id 映射（采集期由 Brand + BrandAlias 构建）。"""
    return {
        normalize_provider_brand_name("目标品牌"): TARGET_BRAND_ID,
        normalize_provider_brand_name("目标别名"): TARGET_BRAND_ID,
        normalize_provider_brand_name("竞品A"): COMPETITOR_BRAND_ID,
    }


# ---------------------------------------------------------------------------
# normalize_provider_brand_name
# ---------------------------------------------------------------------------


def test_normalize_applies_nfkc_strip_fold_casefold():
    # 全角字母 → 半角；连续空白折叠为单个空格；前后空白去除；大小写归一
    assert normalize_provider_brand_name(" ＣＡＴ ") == "cat"
    assert normalize_provider_brand_name("a\t b\n c") == "a b c"


def test_normalize_empty_returns_empty_string():
    assert normalize_provider_brand_name("   ") == ""
    assert normalize_provider_brand_name("") == ""


# ---------------------------------------------------------------------------
# parse_provider_ranking_payload
# ---------------------------------------------------------------------------


def test_parse_payload_extracts_three_sources():
    payload = parse_provider_ranking_payload(
        {
            "mentionPosition": 1,
            "competitorRankings": [{"name": "竞品A", "rank": 2}],
            "allRankings": [
                {"name": "目标品牌", "rank": 1},
                {"name": "竞品A", "rank": 2},
            ],
        }
    )
    assert payload.mention_position == 1
    assert [entry.rank for entry in payload.competitor_rankings] == [2]
    assert [entry.rank for entry in payload.all_rankings] == [1, 2]


def test_parse_payload_accepts_brand_key_alias_for_name():
    # 既有数据 / 文档示例可能用 brand 而非 name
    payload = parse_provider_ranking_payload(
        {"competitorRankings": [{"brand": "竞品A", "rank": 3}]}
    )
    assert payload.competitor_rankings[0].provider_brand_name == "竞品A"


def test_parse_payload_null_mention_position_becomes_none():
    payload = parse_provider_ranking_payload({"mentionPosition": None})
    assert payload.mention_position is None


def test_parse_payload_coerces_integer_float_rank():
    payload = parse_provider_ranking_payload(
        {"mentionPosition": 2.0, "allRankings": [{"name": "X", "rank": 1.0}]}
    )
    assert payload.mention_position == 2
    assert payload.all_rankings[0].rank == 1


def test_parse_payload_rejects_non_positive_bool_and_invalid_rank():
    payload = parse_provider_ranking_payload(
        {
            "mentionPosition": True,  # bool 视为非法
            "competitorRankings": [
                {"name": "零", "rank": 0},  # 非正
                {"name": "负", "rank": -1},  # 非正
                {"name": "布尔", "rank": True},  # bool
                {"name": "小数", "rank": 1.5},  # 非整数
                {"name": "字符串", "rank": "2"},  # 字符串
                {"name": "合法", "rank": 3},
            ],
        }
    )
    assert payload.mention_position is None
    assert [(entry.provider_brand_name, entry.rank) for entry in payload.competitor_rankings] == [
        ("合法", 3)
    ]


def test_parse_payload_drops_empty_and_non_string_names():
    payload = parse_provider_ranking_payload(
        {
            "allRankings": [
                {"name": "  ", "rank": 1},  # 空名称
                {"name": 123, "rank": 2},  # 非字符串名称
                {"rank": 3},  # 缺名称
                {"name": "合法", "rank": 4},
            ]
        }
    )
    assert [entry.provider_brand_name for entry in payload.all_rankings] == ["合法"]


def test_parse_payload_keeps_all_rankings_without_truncation():
    # 不得沿用 _MAX_PROVIDER_RANKINGS=20 的截断；allRankings 必须完整保留
    raw = [{"name": f"品牌{i}", "rank": i} for i in range(1, 31)]
    payload = parse_provider_ranking_payload({"allRankings": raw})
    assert len(payload.all_rankings) == 30


def test_parse_payload_missing_fields_yield_empty_payload():
    payload = parse_provider_ranking_payload({})
    assert payload.mention_position is None
    assert payload.competitor_rankings == ()
    assert payload.all_rankings == ()


# ---------------------------------------------------------------------------
# merge_provider_rankings
# ---------------------------------------------------------------------------


def _find(items: list[ProviderBrandRankingItem], normalized: str) -> ProviderBrandRankingItem:
    norm = normalize_provider_brand_name(normalized)
    for item in items:
        if item.normalized_brand_name == norm:
            return item
    raise AssertionError(f"ranking item {normalized!r} not found in {items}")


def test_merge_all_rankings_takes_priority_for_target():
    payload = parse_provider_ranking_payload(
        {
            "mentionPosition": 5,
            "competitorRankings": [{"name": "目标品牌", "rank": 2}],
            "allRankings": [{"name": "目标品牌", "rank": 1}],
        }
    )
    items = merge_provider_rankings(
        payload,
        brand_id_by_name=_identity_map(),
        target_brand_id=TARGET_BRAND_ID,
        target_brand_name="目标品牌",
    )
    target = _find(items, "目标品牌")
    assert target.is_target is True
    assert target.brand_id == TARGET_BRAND_ID
    assert target.all_rank == 1
    assert target.mention_position == 5
    assert target.competitor_rank == 2
    assert target.effective_rank == 1
    assert target.effective_rank_source == "all_rankings"
    # 三个来源都给了名次但 all_rank 与其它不同 → 冲突
    assert target.rank_conflict is True


def test_merge_target_falls_back_to_mention_position_when_absent_from_all_rankings():
    payload = parse_provider_ranking_payload(
        {
            "mentionPosition": 3,
            "allRankings": [{"name": "其它品牌", "rank": 1}],
        }
    )
    items = merge_provider_rankings(
        payload,
        brand_id_by_name=_identity_map(),
        target_brand_id=TARGET_BRAND_ID,
        target_brand_name="目标品牌",
    )
    target = _find(items, "目标品牌")
    assert target.is_target is True
    assert target.all_rank is None
    assert target.mention_position == 3
    assert target.effective_rank == 3
    assert target.effective_rank_source == "mention_position"


def test_merge_competitor_falls_back_to_competitor_rankings():
    payload = parse_provider_ranking_payload(
        {
            "allRankings": [{"name": "目标品牌", "rank": 1}],
            "competitorRankings": [{"name": "竞品A", "rank": 4}],
        }
    )
    items = merge_provider_rankings(
        payload,
        brand_id_by_name=_identity_map(),
        target_brand_id=TARGET_BRAND_ID,
        target_brand_name="目标品牌",
    )
    competitor = _find(items, "竞品A")
    assert competitor.is_target is False
    assert competitor.brand_id == COMPETITOR_BRAND_ID
    assert competitor.all_rank is None
    assert competitor.competitor_rank == 4
    assert competitor.effective_rank == 4
    assert competitor.effective_rank_source == "competitor_rankings"


def test_merge_conflict_flag_when_all_and_competitor_ranks_differ():
    payload = parse_provider_ranking_payload(
        {
            "allRankings": [{"name": "竞品A", "rank": 2}],
            "competitorRankings": [{"name": "竞品A", "rank": 3}],
        }
    )
    items = merge_provider_rankings(
        payload,
        brand_id_by_name=_identity_map(),
        target_brand_id=TARGET_BRAND_ID,
        target_brand_name="目标品牌",
    )
    competitor = _find(items, "竞品A")
    assert competitor.effective_rank == 2
    assert competitor.effective_rank_source == "all_rankings"
    assert competitor.rank_conflict is True


def test_merge_no_conflict_when_sources_agree():
    payload = parse_provider_ranking_payload(
        {
            "mentionPosition": 2,
            "allRankings": [{"name": "目标品牌", "rank": 2}],
            "competitorRankings": [{"name": "目标品牌", "rank": 2}],
        }
    )
    items = merge_provider_rankings(
        payload,
        brand_id_by_name=_identity_map(),
        target_brand_id=TARGET_BRAND_ID,
        target_brand_name="目标品牌",
    )
    target = _find(items, "目标品牌")
    assert target.rank_conflict is False
    assert target.effective_rank == 2


def test_merge_unknown_brand_has_null_brand_id():
    payload = parse_provider_ranking_payload(
        {"allRankings": [{"name": "未知品牌", "rank": 5}]}
    )
    items = merge_provider_rankings(
        payload,
        brand_id_by_name=_identity_map(),
        target_brand_id=TARGET_BRAND_ID,
        target_brand_name="目标品牌",
    )
    unknown = _find(items, "未知品牌")
    assert unknown.brand_id is None
    assert unknown.is_target is False
    assert unknown.effective_rank == 5


def test_merge_resolves_target_via_exact_alias():
    payload = parse_provider_ranking_payload(
        {"allRankings": [{"name": "目标别名", "rank": 1}], "mentionPosition": 1}
    )
    items = merge_provider_rankings(
        payload,
        brand_id_by_name=_identity_map(),
        target_brand_id=TARGET_BRAND_ID,
        target_brand_name="目标品牌",
    )
    target = _find(items, "目标别名")
    assert target.is_target is True
    assert target.brand_id == TARGET_BRAND_ID


def test_merge_does_not_use_contains_identity_mapping():
    # "竞品A" 是已配置竞品，但 provider 返回 "竞品ABC"（仅前缀相同）不得关联
    identity = {normalize_provider_brand_name("竞品A"): COMPETITOR_BRAND_ID}
    payload = parse_provider_ranking_payload(
        {"allRankings": [{"name": "竞品ABC", "rank": 1}]}
    )
    items = merge_provider_rankings(
        payload,
        brand_id_by_name=identity,
        target_brand_id=TARGET_BRAND_ID,
        target_brand_name="目标品牌",
    )
    item = _find(items, "竞品ABC")
    assert item.brand_id is None
    assert item.is_target is False


def test_merge_always_creates_target_row_even_when_not_mentioned():
    # 目标品牌既不在 rankings，mentionPosition 也为 null → 仍创建目标行（effective_rank=None）
    payload = parse_provider_ranking_payload(
        {"allRankings": [{"name": "其它品牌", "rank": 1}]}
    )
    items = merge_provider_rankings(
        payload,
        brand_id_by_name=_identity_map(),
        target_brand_id=TARGET_BRAND_ID,
        target_brand_name="目标品牌",
    )
    target = _find(items, "目标品牌")
    assert target.is_target is True
    assert target.brand_id == TARGET_BRAND_ID
    assert target.mention_position is None
    assert target.effective_rank is None
    assert target.effective_rank_source is None


def test_merge_deduplicates_same_normalized_name():
    # allRankings 与 competitorRankings 都出现同一标准化名称 → 合并为一行
    payload = parse_provider_ranking_payload(
        {
            "allRankings": [{"name": " ＣＡＴ ", "rank": 1}],
            "competitorRankings": [{"name": "cat", "rank": 1}],
        }
    )
    items = merge_provider_rankings(
        payload,
        brand_id_by_name={},
        target_brand_id=TARGET_BRAND_ID,
        target_brand_name="目标品牌",
    )
    # 两个名称标准化后都是 "cat" → 仅一行；目标行另行合成
    cat_items = [item for item in items if item.normalized_brand_name == "cat"]
    assert len(cat_items) == 1
    assert cat_items[0].all_rank == 1
    assert cat_items[0].competitor_rank == 1


def test_merge_flags_in_all_and_in_competitor_membership():
    payload = parse_provider_ranking_payload(
        {
            "allRankings": [{"name": "甲", "rank": 1}],
            "competitorRankings": [{"name": "乙", "rank": 2}],
        }
    )
    items = merge_provider_rankings(
        payload,
        brand_id_by_name={},
        target_brand_id=TARGET_BRAND_ID,
        target_brand_name="目标品牌",
    )
    by_name = {item.provider_brand_name: item for item in items}
    assert by_name["甲"].in_all_rankings is True
    assert by_name["甲"].in_competitor_rankings is False
    assert by_name["乙"].in_all_rankings is False
    assert by_name["乙"].in_competitor_rankings is True


def test_normalization_version_is_positive_constant():
    assert NORMALIZATION_VERSION > 0
    assert isinstance(NORMALIZATION_VERSION, int)
