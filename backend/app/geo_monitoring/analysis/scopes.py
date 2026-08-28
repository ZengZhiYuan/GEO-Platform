"""分析样本池与快照读取工具。

下游指标任务（Task 4+）需要区分两类样本池：

- 自然样本池（organic）：在 *不含* 品牌名的自然 prompt 下采集到的成功回答，
  用于反映 AIGC 对品牌/竞品的自然提及分布；
- 品牌导向样本池（brand-directed）：在 *显式包含* 品牌名的 prompt 下采集到的
  成功回答，用于评估给定品牌名后的引用率、推荐率等。

`contains_brand` 标记由采集期冻结为 Observation.contains_brand 事实列
（品牌导向判定在采集写入路径计算）。本模块负责 *读取* 该冻结快照
（通过 `read_contains_brand_snapshot` 解析快照结构），并提供基于快照
+ 有效回答过滤的双样本池视图。

为何使用严格 `type(value) is bool`：旧版本数据中 `request_json` 可能写入
`0/1/"false"/None` 等非严格 bool 值，宽松判断（`bool(value)`）会把这些脏数据
悄悄归一化，导致样本池口径漂移。这里对非严格 bool 一律抛错，强制历史数据修复。
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from app.geo_monitoring.analysis.dto import AnswerInput
from app.geo_monitoring.analysis.metrics import filter_valid_answers

# 指标计算口径版本号：当样本池/算法发生破坏性变更时递增，便于结果缓存失效
# 与跨周期对比。Task 3 起从 1 升到 2（引入 contains_brand 快照分池）；
# 3 = 排名类指标要求品牌被提及（严格文本口径）；
# 4 = 竞品指标按品牌专属 Run 集独立计算分母、SOV 改为提及率归一化。
# 注意：Run 冻结的 CURRENT_METRIC_VERSION 不随读取算法升级递增。
CALCULATION_VERSION = 4

# 品牌指标样本池标识：表示“自然样本池”（contains_brand is False）。
# 用于 PlatformMetricsOutput / BrandMetricsRow 的样本池标记与下游对比。
BRAND_METRIC_SCOPE = "organic_brand"

# 全量有效回答样本池标识：引用率 / 信源覆盖 / 情感 等指标仍基于全量有效回答
ALL_VALID_METRIC_SCOPE = "all_valid"


class ProviderAnswerScope(StrEnum):
    """Provider 品牌排名聚合的回答样本池作用域（Task 9）。

    molizhishu 第三方排名 SQL 聚合（``aggregate_all_observed_brand_rankings``）
    的两个调用方语义不同：

    - ``ALL_VALID``：Provider 原始排名榜 / 原始排名诊断趋势，展示 provider 侧
      全部有效观测，``contains_brand`` 快照不影响是否计入（``GET /provider-brand-rankings``、
      ``GET /provider-brand-rankings/trends``）。
    - ``ORGANIC_BRAND``：业务综合排名（竞品分析全品牌榜、Dashboard 业务排名趋势、
      快照写入 ``brand_comprehensive_rank``）只在自然样本池上聚合，等价于在
      ``Observation.contains_brand == False`` 上加 SQL 过滤。

    设为 StrEnum（不是 bool）以便未来扩展更多作用域（例如品牌导向专用榜）。
    作为 ``aggregate_all_observed_brand_rankings`` / ``_valid_answer_scope_conditions``
    的必填参数（无默认值），强制调用方显式选择，避免业务路径误用全量。
    """

    ALL_VALID = "all_valid"
    ORGANIC_BRAND = "organic_brand"

# request_json 中冻结的快照字段名
_CONTAINS_BRAND_KEY = "contains_brand"


def read_contains_brand_snapshot(request_json: object) -> bool:
    """严格读取 `request_json.contains_brand` 冻结快照。

    Args:
        request_json: 冻结快照字段值。

    Returns:
        原样的 True / False。

    Raises:
        ValueError: 当 request_json 非 dict、缺字段、或值非严格 bool
            （None / 0 / 1 / "false" / "true" 等）时抛出。错误信息包含
            字段名与“历史修复”提示，但 *不会* 输出完整 request_json，
            避免把其它请求字段写入错误日志。
    """
    if not isinstance(request_json, dict):
        raise ValueError(
            "contains_brand 快照缺失：request_json 不是 dict，"
            "需要历史修复补齐 request_json.contains_brand。"
        )
    if _CONTAINS_BRAND_KEY not in request_json:
        raise ValueError(
            "contains_brand 快照缺失：request_json 中没有 contains_brand 字段，"
            "需要历史修复补齐。"
        )
    value = request_json[_CONTAINS_BRAND_KEY]
    # 严格类型校验：拒绝 None / 0 / 1 / "false" / "true" 等可被 bool() 归一化的脏数据。
    if type(value) is not bool:
        raise ValueError(
            "contains_brand 快照不是严格 bool（疑似 None/0/1/字符串），"
            "需要历史修复为 True/False。"
        )
    return value


def filter_organic_brand_answers(
    answers: list[AnswerInput],
) -> list[AnswerInput]:
    """过滤出“自然样本池”中的有效回答。

    复用 `filter_valid_answers` 的有效性判定（success 且正文非空），
    再保留 `contains_brand is False`（严格身份比较，避免 0/None 漏网）。
    """
    return [
        answer
        for answer in filter_valid_answers(answers)
        if answer.contains_brand is False
    ]


def metric_snapshot_json(
    value: Any,
    *,
    metric_scope: str,
    counts: dict[str, int],
) -> dict[str, Any]:
    """统一构造 metric_json 载荷。

    - 通过 serialize_state 把 dataclass / Decimal 等结构序列化为 JSON 兼容字典；
    - 在原字段基础上注入 `calculation_version`、`metric_scope` 与三个样本池计数，
      保证后续趋势/对比分析读取到统一口径元数据；
    - 对非 dict 序列化结果（如 Decimal / int）回退到 `{"value": serialized}`，
      仍保留版本与计数三件套。

    Args:
        value: 任意可序列化指标值（RateMetric / RankCompetitivenessMetric / Decimal / int 等）。
        metric_scope: 样本池标识（`organic_brand` / `all_valid`）。
        counts: 三个样本池计数 `valid_answer_count`、`brand_metric_answer_count`、
            `excluded_brand_answer_count`。
    """
    # 延迟导入避免与 services.analysis 形成顶层循环依赖
    from app.geo_monitoring.services.analysis import serialize_state

    serialized = serialize_state({"value": value})["value"]
    payload = serialized if isinstance(serialized, dict) else {"value": serialized}
    return {
        **payload,
        "calculation_version": CALCULATION_VERSION,
        "metric_scope": metric_scope,
        **counts,
    }
