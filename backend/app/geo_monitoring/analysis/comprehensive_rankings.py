"""全品牌综合排名纯计算模块。"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP

from app.geo_monitoring.analysis.brands import BrandProfile, rank_value_for_position

_SCORE_QUANT = Decimal("0.000001")
_COVERAGE_QUANT = Decimal("0.0001")
_AVG_RANK_QUANT = Decimal("0.1")
_TARGET_CATEGORY = "target"


@dataclass(frozen=True)
class ProviderRankHistogram:
    brand_id: int | None
    brand_key: str
    brand_name: str
    effective_rank: int
    observation_count: int
    is_target: bool


@dataclass(frozen=True)
class ComprehensiveBrandRank:
    identity_key: str
    brand_id: int | None
    brand_key: str
    brand_name: str
    provider_brand_name: str | None
    is_configured: bool
    is_target: bool
    average_rank: Decimal | None
    rank_value_sum: Decimal
    rank_observation_count: int
    rank_denominator: int
    rank_coverage_rate: Decimal | None
    rank_score: Decimal | None
    top1_count: int
    top3_count: int
    top10_count: int
    comprehensive_rank: int | None


# 排名身份：配置品牌按 brand_id，未知品牌按归一化名称
def _ranking_identity(*, brand_id: int | None, brand_key: str) -> str:
    if brand_id is not None:
        return f"brand:{brand_id}"
    return f"provider:{brand_key}"


# 排序键：按 rank_score、覆盖率、观测数、平均排名 逐级倒序/正序
def metric_sort_key(
    *,
    rank_score: Decimal | None,
    rank_coverage_rate: Decimal | None,
    rank_observation_count: int,
    average_rank: Decimal | None,
) -> tuple[bool, Decimal, Decimal, int, bool, Decimal]:
    """综合排名使用的指标排序键。

    口径：rank_score 高在前、coverage 高在前、observation_count 多在前、average_rank 低在前。
    调用方可在配置集范围内复用该键（Task 3 官方采集分支把已聚合的配置品牌桶按同一键排名）。
    """
    return (
        rank_score is None,
        -(rank_score or Decimal("0")),
        -(rank_coverage_rate or Decimal("0")),
        -rank_observation_count,
        average_rank is None,
        average_rank or Decimal("0"),
    )


# 历史别名，保留模块内部引用兼容性
_metric_sort_key = metric_sort_key


def assign_competition_ranks(
    sorted_metric_keys: list[tuple],
) -> list[int]:
    """对已按 metric_sort_key 升序排序的键列表分配 competition ranking 名次。

    相邻相同的键共享名次（1, 1, 3, ...）。返回与输入同序的名次列表，长度一致。
    Task 1 与 Task 3 官方分支共享该逻辑，确保配置集内排名与全品牌排名使用同一口径。
    """
    ranks: list[int] = []
    previous_key: tuple | None = None
    for index, key in enumerate(sorted_metric_keys):
        if previous_key is None or key != previous_key:
            assigned_rank = index + 1
            previous_key = key
        ranks.append(assigned_rank)
    return ranks


def assign_dense_ranks(
    sorted_metric_keys: list[tuple],
) -> list[int]:
    """对已按 metric_sort_key 升序排序的键列表分配稠密排名（dense ranking）名次。

    与 competition ranking 相反，相邻相同的键共享名次，但**并列后不跳号**
    （1, 2, 2, 3, 3, 3, 3, 4 而非 1, 2, 2, 4, 4, 4, 4, 8）。
    仅用于展示用提及名次（mention_rank）；comprehensive_rank 仍走 competition ranking。
    返回与输入同序的名次列表，长度一致。
    """
    ranks: list[int] = []
    previous_key: tuple | None = None
    current_rank = 0
    for key in sorted_metric_keys:
        if previous_key is None or key != previous_key:
            current_rank += 1
            previous_key = key
        ranks.append(current_rank)
    return ranks


# 提及名次纯函数：仅按提及回答数 dense ranking，平均排名与 identity 仅稳定展示顺序
def order_by_mention_count(
    rows: list[ComprehensiveBrandRank],
) -> list[tuple[ComprehensiveBrandRank, int]]:
    """按提及回答数排序并分配提及名次。

    展示顺序（稳定）：提及数多在前、average_rank 非空在前、average_rank 小在前、identity_key 升序。
    名次（dense ranking）：相等判断只使用提及回答数，相同提及数共享名次且并列后不跳号（1, 1, 2, ...）。
    """
    ordered = sorted(
        rows,
        key=lambda row: (
            -row.rank_observation_count,
            row.average_rank is None,
            row.average_rank or Decimal("0"),
            row.identity_key,
        ),
    )
    ranks = assign_dense_ranks(
        [(-row.rank_observation_count,) for row in ordered]
    )
    return list(zip(ordered, ranks, strict=True))


# 计算全品牌综合排名：合并身份相同的直方图、为配置品牌补零分桶、按 6 位/4 位/1 位量化并分配 competition ranking 名次
def compute_comprehensive_brand_ranks(
    histograms: tuple[ProviderRankHistogram, ...],
    *,
    denominator_by_identity: dict[str, int],
    provider_default_denominator: int,
    configured_brands: tuple[BrandProfile, ...],
    decay_factor: Decimal,
    include_unobserved_configured: bool = True,
) -> list[ComprehensiveBrandRank]:
    """综合排名纯函数：配置品牌使用各自品牌专属分母，provider-only 使用公共分母。

    ``denominator_by_identity`` 以排名身份（``brand:{id}`` / ``provider:{key}``）
    为键；未列出的身份回退 ``provider_default_denominator``。分母为 0 的配置
    品牌保留行但 rank_score / coverage / comprehensive_rank 为 None，不参与
    名次排序（不占用名次）。
    """
    # 配置品牌映射始终保留：已观察配置品牌仍需获得 canonical brand_name、is_configured 与 is_target。
    configured_by_id = {profile.brand_id: profile for profile in configured_brands}

    aggregated: dict[str, dict] = {}

    def _identity_denominator(identity: str) -> int:
        return denominator_by_identity.get(identity, provider_default_denominator)

    def _ensure_entry(identity: str, *, hist: ProviderRankHistogram | None, profile: BrandProfile | None) -> dict:
        if identity in aggregated:
            return aggregated[identity]
        if profile is not None:
            brand_name = profile.brand_name
            brand_key = profile.brand_name
            # 调用方（如 Task 2 provider_brand_analysis）可对“有观察”的配置品牌按观察到的归一化名重新富化 brand_key / provider_brand_name。
            provider_brand_name = None
            is_configured = True
            is_target = profile.category == _TARGET_CATEGORY
            brand_id = profile.brand_id
        else:
            brand_name = hist.brand_name if hist is not None else ""
            brand_key = hist.brand_key if hist is not None else ""
            provider_brand_name = hist.brand_name if hist is not None else None
            is_configured = False
            is_target = hist.is_target if hist is not None else False
            brand_id = hist.brand_id if hist is not None else None
        entry = {
            "identity_key": identity,
            "brand_id": brand_id,
            "brand_key": brand_key,
            "brand_name": brand_name,
            "provider_brand_name": provider_brand_name,
            "is_configured": is_configured,
            "is_target": is_target,
            "rank_value_sum": Decimal("0"),
            "rank_observation_count": 0,
            "rank_sum": 0,
            "top1_count": 0,
            "top3_count": 0,
            "top10_count": 0,
        }
        aggregated[identity] = entry
        return entry

    # 累计相同身份的直方图行（未量化分子）
    for hist in histograms:
        identity = _ranking_identity(brand_id=hist.brand_id, brand_key=hist.brand_key)
        profile = configured_by_id.get(hist.brand_id) if hist.brand_id is not None else None
        entry = _ensure_entry(identity, hist=hist, profile=profile)
        unit_value = rank_value_for_position(hist.effective_rank, decay_factor=decay_factor)
        entry["rank_value_sum"] += unit_value * hist.observation_count
        entry["rank_observation_count"] += hist.observation_count
        entry["rank_sum"] += hist.effective_rank * hist.observation_count
        if hist.effective_rank <= 1:
            entry["top1_count"] += hist.observation_count
        if hist.effective_rank <= 3:
            entry["top3_count"] += hist.observation_count
        if hist.effective_rank <= 10:
            entry["top10_count"] += hist.observation_count

    # 为未出现的配置品牌补零分桶；开关关闭时跳过，仅保留已观察的配置/未知品牌。
    if include_unobserved_configured:
        for profile in configured_brands:
            identity = _ranking_identity(brand_id=profile.brand_id, brand_key=profile.brand_name)
            _ensure_entry(identity, hist=None, profile=profile)

    # 量化并构造行（comprehensive_rank 暂为 None，待排序后赋值）
    pre_rows: list[dict] = []
    for entry in aggregated.values():
        rank_value_sum_raw = entry["rank_value_sum"]
        rank_value_sum_q = rank_value_sum_raw.quantize(_SCORE_QUANT, rounding=ROUND_HALF_UP)
        observation_count = entry["rank_observation_count"]
        denominator = _identity_denominator(entry["identity_key"])

        if denominator > 0:
            rank_score = (rank_value_sum_raw / Decimal(denominator)).quantize(
                _SCORE_QUANT, rounding=ROUND_HALF_UP
            )
            coverage_rate = (Decimal(observation_count) / Decimal(denominator)).quantize(
                _COVERAGE_QUANT, rounding=ROUND_HALF_UP
            )
        else:
            rank_score = None
            coverage_rate = None

        if observation_count > 0:
            average_rank = (Decimal(entry["rank_sum"]) / Decimal(observation_count)).quantize(
                _AVG_RANK_QUANT, rounding=ROUND_HALF_UP
            )
        else:
            average_rank = None

        pre_rows.append(
            {
                **entry,
                "rank_denominator": denominator,
                "rank_value_sum": rank_value_sum_q,
                "average_rank": average_rank,
                "rank_coverage_rate": coverage_rate,
                "rank_score": rank_score,
                "comprehensive_rank": None,
            }
        )

    # 先按指标 6 元组排序，相同指标再用 identity_key 稳定排列展示顺序；
    # 零分母行（rank_score=None）自然落在有分母行之后。
    pre_rows.sort(
        key=lambda row: (
            metric_sort_key(
                rank_score=row["rank_score"],
                rank_coverage_rate=row["rank_coverage_rate"],
                rank_observation_count=row["rank_observation_count"],
                average_rank=row["average_rank"],
            ),
            row["identity_key"],
        )
    )

    # 仅在存在有效分母的行上分发 competition ranking 名次：
    # 零分母行保留展示但不占用名次（名次跳过它们继续编号）。
    rankable_keys = [
        metric_sort_key(
            rank_score=row["rank_score"],
            rank_coverage_rate=row["rank_coverage_rate"],
            rank_observation_count=row["rank_observation_count"],
            average_rank=row["average_rank"],
        )
        for row in pre_rows
        if row["rank_denominator"] > 0
    ]
    ranks = assign_competition_ranks(rankable_keys)
    rank_iter = iter(ranks)
    for row in pre_rows:
        if row["rank_denominator"] > 0:
            row["comprehensive_rank"] = next(rank_iter)

    return [
        ComprehensiveBrandRank(
            identity_key=row["identity_key"],
            brand_id=row["brand_id"],
            brand_key=row["brand_key"],
            brand_name=row["brand_name"],
            provider_brand_name=row["provider_brand_name"],
            is_configured=row["is_configured"],
            is_target=row["is_target"],
            average_rank=row["average_rank"],
            rank_value_sum=row["rank_value_sum"],
            rank_observation_count=row["rank_observation_count"],
            rank_denominator=row["rank_denominator"],
            rank_coverage_rate=row["rank_coverage_rate"],
            rank_score=row["rank_score"],
            top1_count=row["top1_count"],
            top3_count=row["top3_count"],
            top10_count=row["top10_count"],
            comprehensive_rank=row["comprehensive_rank"],
        )
        for row in pre_rows
    ]
