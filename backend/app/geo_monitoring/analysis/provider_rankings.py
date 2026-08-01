"""模力指数第三方品牌排名归一化与合并纯函数。

将 provider 返回的 mentionPosition / competitorRankings / allRankings 归一化为
结构化排名载荷，并按品牌身份合并为可落库的排名观测项。该模块为纯函数，不依赖
数据库或 provider 网络调用，供 adapter 与采集服务复用。

排名合并优先级（见 docs/change-notes/M-provider-brand-rankings.md）::

    effective_rank =
        all_rank
        ?? 目标品牌的 mention_position   # 仅目标品牌适用
        ?? competitor_rank
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from app.geo_monitoring.analysis.dto import (
    RANK_SOURCE_LOCAL,
    RANK_SOURCE_MOLIZHISHU,
    BrandMentionInput,
)

# 品牌名称标准化版本；归一化算法变更时递增，用于历史数据可比性判断。
NORMALIZATION_VERSION = 1

# 有效排名来源标识，与 geo_answer_provider_brand_ranking.effective_rank_source 对齐。
SOURCE_ALL_RANKINGS = "all_rankings"
SOURCE_MENTION_POSITION = "mention_position"
SOURCE_COMPETITOR_RANKINGS = "competitor_rankings"

_WHITESPACE_RE = re.compile(r"\s+")


# ---------------------------------------------------------------------------
# 品牌名称标准化
# ---------------------------------------------------------------------------


def normalize_provider_brand_name(name: str) -> str:
    """品牌名称标准化：Unicode NFKC → 连续空白折叠 → strip → casefold。

    返回值可能为空字符串（调用方需自行过滤空名称）。
    """
    nfkc = unicodedata.normalize("NFKC", str(name))
    folded = _WHITESPACE_RE.sub(" ", nfkc)
    return folded.strip().casefold()


# ---------------------------------------------------------------------------
# 排名载荷解析
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ProviderRankingEntry:
    """单一来源（allRankings 或 competitorRankings）的一条原始排名。"""

    provider_brand_name: str
    rank: int


@dataclass(frozen=True)
class ProviderRankingPayload:
    """模力指数子任务结果中的第三方排名载荷。"""

    mention_position: int | None
    competitor_rankings: tuple[ProviderRankingEntry, ...]
    all_rankings: tuple[ProviderRankingEntry, ...]


def _coerce_positive_int_rank(value: object) -> int | None:
    """仅接受正整数（含整数浮点）排名；bool、零、负数、小数、字符串一律拒绝。"""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    if isinstance(value, float):
        if value.is_integer():
            integer = int(value)
            return integer if integer > 0 else None
        return None
    return None


def _extract_ranking_name(item: Mapping[str, object]) -> str | None:
    """从 ranking 元素提取品牌名，兼容 name / brand 键；空名称返回 None。"""
    for key in ("name", "brand"):
        value = item.get(key)
        if isinstance(value, str):
            normalized = normalize_provider_brand_name(value)
            if normalized:
                # 保留原始大小写与内部空格，仅去除首尾空白，作为 provider 原始名展示
                return value.strip()
    return None


def _parse_ranking_list(raw: object) -> tuple[ProviderRankingEntry, ...]:
    """解析 competitorRankings / allRankings 列表，完整保留（不截断）。"""
    if not isinstance(raw, list):
        return ()
    entries: list[ProviderRankingEntry] = []
    for item in raw:
        if not isinstance(item, Mapping):
            continue
        name = _extract_ranking_name(item)
        rank = _coerce_positive_int_rank(item.get("rank"))
        if name is None or rank is None:
            continue
        entries.append(ProviderRankingEntry(provider_brand_name=name, rank=rank))
    return tuple(entries)


def parse_provider_ranking_payload(data: Mapping[str, object] | None) -> ProviderRankingPayload:
    """从模力指数子任务结果 data 提取并校验三个排名来源。"""
    if not isinstance(data, Mapping):
        return ProviderRankingPayload(
            mention_position=None,
            competitor_rankings=(),
            all_rankings=(),
        )
    return ProviderRankingPayload(
        mention_position=_coerce_positive_int_rank(data.get("mentionPosition")),
        competitor_rankings=_parse_ranking_list(data.get("competitorRankings")),
        all_rankings=_parse_ranking_list(data.get("allRankings")),
    )


# ---------------------------------------------------------------------------
# 排名合并
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ProviderBrandRankingItem:
    """一个 Answer 中一个品牌的第三方排名观测（合并后）。"""

    provider_brand_name: str
    normalized_brand_name: str
    mention_position: int | None
    competitor_rank: int | None
    all_rank: int | None
    effective_rank: int | None
    effective_rank_source: str | None
    rank_conflict: bool
    in_all_rankings: bool
    in_competitor_rankings: bool
    is_target: bool
    brand_id: int | None


def _build_item(
    *,
    provider_brand_name: str,
    normalized_brand_name: str,
    mention_position: int | None,
    competitor_rank: int | None,
    all_rank: int | None,
    is_target: bool,
    brand_id: int | None,
    in_all_rankings: bool,
    in_competitor_rankings: bool,
) -> ProviderBrandRankingItem:
    # 收集所有非空来源值，用于冲突判定
    source_values: list[int] = []
    if all_rank is not None:
        source_values.append(all_rank)
    if is_target and mention_position is not None:
        source_values.append(mention_position)
    if competitor_rank is not None:
        source_values.append(competitor_rank)

    # 有效排名优先级：allRankings > 目标 mentionPosition > competitorRankings
    if all_rank is not None:
        effective_rank: int | None = all_rank
        effective_rank_source: str | None = SOURCE_ALL_RANKINGS
    elif is_target and mention_position is not None:
        effective_rank = mention_position
        effective_rank_source = SOURCE_MENTION_POSITION
    elif competitor_rank is not None:
        effective_rank = competitor_rank
        effective_rank_source = SOURCE_COMPETITOR_RANKINGS
    else:
        effective_rank = None
        effective_rank_source = None

    rank_conflict = len(set(source_values)) > 1

    return ProviderBrandRankingItem(
        provider_brand_name=provider_brand_name,
        normalized_brand_name=normalized_brand_name,
        mention_position=mention_position if is_target else None,
        competitor_rank=competitor_rank,
        all_rank=all_rank,
        effective_rank=effective_rank,
        effective_rank_source=effective_rank_source,
        rank_conflict=rank_conflict,
        in_all_rankings=in_all_rankings,
        in_competitor_rankings=in_competitor_rankings,
        is_target=is_target,
        brand_id=brand_id,
    )


def merge_provider_rankings(
    payload: ProviderRankingPayload,
    *,
    brand_id_by_name: Mapping[str, int],
    target_brand_id: int,
    target_brand_name: str,
) -> list[ProviderBrandRankingItem]:
    """按标准化品牌名将三来源排名合并为可落库观测项。

    - 同一标准化名称的 allRankings 与 competitorRankings 合并为一行。
    - brand_id 由 ``brand_id_by_name``（精确品牌名/别名映射）解析，未配置为 None。
    - mentionPosition 仅属于目标品牌；目标品牌在 rankings 中出现则附加到对应行，
      否则合成一条目标行（即使 effective_rank 为 null，保证目标行始终存在）。
    - 每个 Answer 至多一条 is_target=True 行。
    """
    all_by_name: dict[str, ProviderRankingEntry] = {}
    for entry in payload.all_rankings:
        norm = normalize_provider_brand_name(entry.provider_brand_name)
        if not norm or norm in all_by_name:
            continue
        all_by_name[norm] = entry

    competitor_by_name: dict[str, ProviderRankingEntry] = {}
    for entry in payload.competitor_rankings:
        norm = normalize_provider_brand_name(entry.provider_brand_name)
        if not norm or norm in competitor_by_name:
            continue
        competitor_by_name[norm] = entry

    # 保持 allRankings 在前、competitorRankings 新增在后，且去重
    ordered_names: list[str] = []
    for norm in (*all_by_name.keys(), *competitor_by_name.keys()):
        if norm not in ordered_names:
            ordered_names.append(norm)

    # 目标品牌在 rankings 中命中的标准化名称（至多取第一个，保证唯一 is_target）
    target_norm_in_rankings: str | None = None
    for norm in ordered_names:
        if brand_id_by_name.get(norm) == target_brand_id:
            target_norm_in_rankings = norm
            break

    mention_position = payload.mention_position

    items: list[ProviderBrandRankingItem] = []
    for norm in ordered_names:
        all_entry = all_by_name.get(norm)
        competitor_entry = competitor_by_name.get(norm)
        provider_brand_name = (
            all_entry.provider_brand_name
            if all_entry is not None
            else competitor_entry.provider_brand_name
        )
        is_target = norm == target_norm_in_rankings
        items.append(
            _build_item(
                provider_brand_name=provider_brand_name,
                normalized_brand_name=norm,
                mention_position=mention_position,
                competitor_rank=competitor_entry.rank if competitor_entry else None,
                all_rank=all_entry.rank if all_entry else None,
                is_target=is_target,
                brand_id=brand_id_by_name.get(norm),
                in_all_rankings=all_entry is not None,
                in_competitor_rankings=competitor_entry is not None,
            )
        )

    if target_norm_in_rankings is None:
        # 目标品牌未出现在 rankings：合成目标行，保留 mentionPosition（可能为 null）
        target_normalized = normalize_provider_brand_name(target_brand_name)
        items.append(
            _build_item(
                provider_brand_name=target_brand_name,
                normalized_brand_name=target_normalized,
                mention_position=mention_position,
                competitor_rank=None,
                all_rank=None,
                is_target=True,
                brand_id=target_brand_id,
                in_all_rankings=False,
                in_competitor_rankings=False,
            )
        )

    return items


# ---------------------------------------------------------------------------
# ORM → DTO 适配：把 provider 排名注入 BrandMentionInput / rank_source
# ---------------------------------------------------------------------------


def rank_source_for(collection_source: str | None) -> str:
    """根据采集来源返回排名口径标识。"""
    return RANK_SOURCE_MOLIZHISHU if collection_source == "molizhishu" else RANK_SOURCE_LOCAL


def build_brand_mentions(
    answer: Any,
    *,
    collection_source: str | None,
) -> tuple[BrandMentionInput, ...]:
    """从 Answer ORM 构建 BrandMentionInput 列表。

    molizhishu 运行时，按 brand_id 将 geo_answer_provider_brand_ranking 的
    effective_rank 注入对应品牌；其它来源 effective_rank 留空，使用本地排名口径。
    """
    if collection_source == "molizhishu":
        # 同一 Answer 下一个 brand_id 可能映射多条 provider 别名排名行；
        # 取最小有效 effective_rank（最优名次），None 行不参与覆盖。
        rank_by_brand: dict[int, int] = {}
        for row in getattr(answer, "provider_brand_rankings", None) or []:
            if row.brand_id is None or row.effective_rank is None:
                continue
            current = rank_by_brand.get(row.brand_id)
            if current is None or row.effective_rank < current:
                rank_by_brand[row.brand_id] = row.effective_rank
    else:
        rank_by_brand = {}
    return tuple(
        BrandMentionInput(
            brand_id=result.brand_id,
            is_mentioned=result.is_mentioned,
            mention_count=result.mention_count,
            first_position=result.first_position,
            sentiment=result.sentiment,
            effective_rank=rank_by_brand.get(result.brand_id),
        )
        for result in (getattr(answer, "brand_results", None) or [])
    )


def extract_provider_ranking_payload(
    raw_response_json: Mapping[str, object] | None,
) -> ProviderRankingPayload:
    """从 Observation.raw_response_json 提取第三方排名载荷。"""
    if not isinstance(raw_response_json, Mapping):
        return ProviderRankingPayload(
            mention_position=None,
            competitor_rankings=(),
            all_rankings=(),
        )

    candidates: list[Mapping[str, object]] = [raw_response_json]
    result = raw_response_json.get("result")
    if isinstance(result, Mapping):
        candidates.append(result)
        data = result.get("data")
        if isinstance(data, Mapping):
            candidates.append(data)
    data_top = raw_response_json.get("data")
    if isinstance(data_top, Mapping):
        candidates.append(data_top)

    for candidate in candidates:
        if any(
            key in candidate
            for key in ("allRankings", "competitorRankings", "mentionPosition")
        ):
            return parse_provider_ranking_payload(candidate)
    return ProviderRankingPayload(
        mention_position=None,
        competitor_rankings=(),
        all_rankings=(),
    )


def best_effective_rank_by_brand_id(
    items: Sequence[ProviderBrandRankingItem],
) -> dict[int, ProviderBrandRankingItem]:
    """同一 brand_id 的多别名行取最优（最小）effective_rank。"""
    best: dict[int, ProviderBrandRankingItem] = {}
    for item in items:
        if item.brand_id is None:
            continue
        current = best.get(item.brand_id)
        if current is None:
            best[item.brand_id] = item
            continue
        if item.effective_rank is None:
            continue
        if current.effective_rank is None or item.effective_rank < current.effective_rank:
            best[item.brand_id] = item
    return best
