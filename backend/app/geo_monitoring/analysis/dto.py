"""分析指标输入/输出 DTO。"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

# 排名口径来源（与 AnswerInput.rank_source 对齐）
RANK_SOURCE_LOCAL = "local"
RANK_SOURCE_MOLIZHISHU = "molizhishu"


@dataclass(frozen=True)
class BrandMentionInput:
    brand_id: int
    is_mentioned: bool
    mention_count: int = 0
    first_position: int | None = None
    sentiment: str | None = None
    # 第三方（模力指数）有效排名；仅 collection_source=molizhishu 由 provider 排名表填充
    effective_rank: int | None = None


@dataclass(frozen=True)
class CitationInput:
    citation_no: int
    url: str | None = None
    domain: str | None = None
    title: str | None = None
    source_type: str | None = None


@dataclass(frozen=True)
class AnswerInput:
    answer_id: int
    prompt_id: int
    platform_code: str
    task_status: str
    normalized_text: str
    # 样本池标记：True=品牌导向 prompt（显式含品牌名）；False=自然 prompt。
    # 由 Task 2 在 QueryTask 创建时冻结进 request_json.contains_brand，
    # Task 5+ 读取快照后在构造 AnswerInput 时显式传入，运行期不依赖默认值。
    contains_brand: bool
    brand_mentions: tuple[BrandMentionInput, ...] = ()
    citations: tuple[CitationInput, ...] = ()
    agent_recommendation: bool | None = None
    # 排名口径来源：local（本地 first_position 相对排名）/ molizhishu（provider effective_rank）
    rank_source: str = "local"


@dataclass(frozen=True)
class RateMetric:
    numerator: int
    denominator: int
    rate: Decimal | None


@dataclass(frozen=True)
class RecommendationMetric:
    numerator: int
    denominator: int
    rate: Decimal | None
    rule_numerator: int
    rule_rate: Decimal | None
    agent_numerator: int
    agent_rate: Decimal | None
    combined_numerator: int
    combined_rate: Decimal | None


@dataclass(frozen=True)
class SourceStatRow:
    platform_code: str
    domain: str
    citation_count: int
    answer_coverage_count: int
    share_rate: Decimal | None
    rank_no: int


@dataclass(frozen=True)
class CompetitorRow:
    brand_id: int
    brand_name: str
    mention_answer_count: int
    visibility_rate: Decimal | None


@dataclass(frozen=True)
class PromptCompetitivenessRow:
    prompt_id: int
    platform_code: str
    target_rank: int | None
    target_first: bool | None
    competitiveness_score: Decimal | None
    competitors_json: tuple[dict[str, object], ...]
    position_label: str | None


@dataclass(frozen=True)
class RankCompetitivenessMetric:
    rank_value_sum: Decimal
    observation_count: int
    denominator: int
    coverage_rate: Decimal | None
    score: Decimal | None
    decay_factor: Decimal


@dataclass(frozen=True)
class BrandMetricsRow:
    brand_id: int
    brand_name: str
    brand_category: str
    mention_count: int
    mention_conversation_count: int
    mention_rate: RateMetric
    mention_rate_percent: Decimal | None
    brand_top1_mention_rate: RateMetric
    brand_top3_mention_rate: RateMetric
    brand_top10_mention_rate: RateMetric
    average_mention_rank: Decimal | None
    rank_competitiveness: RankCompetitivenessMetric
    share_of_voice: Decimal | None
    positive_neutral_sentiment_percent: Decimal | None
    brand_score: Decimal | None
    include_in_avg_rank_display: bool


@dataclass(frozen=True)
class PlatformMetricsOutput:
    platform_code: str
    valid_answer_count: int
    # 品牌指标样本池统计：brand_metric_answer_count=自然样本池大小，
    # excluded_brand_answer_count=全量池中被排除（品牌导向）的回答数。
    # 二者均为必填，强制所有构造点显式提供，保证口径一致性。
    brand_metric_answer_count: int
    excluded_brand_answer_count: int
    brand_visibility: RateMetric
    brand_top1_mention_rate: RateMetric
    brand_top3_mention_rate: RateMetric
    brand_top10_mention_rate: RateMetric
    citation_rate: RateMetric
    recommendation: RecommendationMetric
    source_coverage: RateMetric
    competitor_advantage_gap: Decimal | None
    top_competitors: tuple[CompetitorRow, ...]
    source_stats: tuple[SourceStatRow, ...]
    prompt_competitiveness_rows: tuple[PromptCompetitivenessRow, ...]
    average_mention_rank: Decimal | None
    rank_competitiveness: RankCompetitivenessMetric
    share_of_voice: Decimal | None
    brand_mention_total_count: int
    positive_rate: RateMetric
    neutral_rate: RateMetric
    negative_rate: RateMetric
    brand_metrics: tuple[BrandMetricsRow, ...] = ()
