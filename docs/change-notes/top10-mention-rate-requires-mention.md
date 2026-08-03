# TopN 提及率收紧为“文本被提及 且 排名进前 N”

## 背景

`brand_top1/3/10_mention_rate`（TopN 提及率）与 `brand_visibility`（提及率）共用同一分母（自然样本池 `organic_brand` 的有效回答数），但 TopN 的分子来源不同：

- 提及率分子：回答中品牌**被文本检测到提及**（`is_mentioned=True`）；
- TopN 分子：品牌**排名 ≤ N** 的回答数。molizhishu（模力指数）口径下排名取 provider `effective_rank`，且不校验 `is_mentioned`。

`effective_rank` 来自 provider 返回的 allRankings / competitorRankings / mentionPosition，与本地文本匹配是两个独立来源；每个成功落库的 molizhishu Answer 都会创建目标品牌排名行（即使未被提及）。因此存在“正文未提及目标品牌、但 provider 排名 ≤ N”的回答：提及率不计入，TopN 却计入，导致 **TopN 率大于提及率**，违反“TopN 应小于等于提及率”的直觉。

## 口径变化

TopN 口径收紧为：

```text
TopN 分子 = 文本被提及（is_mentioned=True） 且 排名 ≤ N 的有效回答数
```

- `compute_brand_rank_rate`（`analysis/metrics.py`）新增 `_brand_mentioned` 校验；local（官方）口径本来就要求 `is_mentioned` 且 `first_position` 非空，行为不变。
- molizhishu 下排名仍只认 `effective_rank`，不回退本地相对排名；“提及但无 provider 排名”的回答仍不计入 TopN 分子（维持既有不回退语义）。
- 影响指标：`brand_top1_mention_rate`、`brand_top3_mention_rate`、`brand_top10_mention_rate`（平台级 `PlatformMetricsOutput` 与品牌行 `BrandMetricsRow` 两处，及公开指标码 `top1_rate` / `top3_rate` / `top10_rate`）。
- 不受影响：`average_mention_rank`、`rank_competitiveness`（`rank_score`/覆盖率/观测数）等其它排名指标仍按 provider 排名观测处理，`coverage_rate` 与 `mention_rate` 允许不同（见 `rank-competitiveness-score.md`）。

`CALCULATION_VERSION` 从 2 升到 3（`analysis/scopes.py`），破坏性口径变更，历史趋势/对比以新口径为准。

## 代码结构

- `analysis/metrics.py`：`compute_brand_rank_rate` 分子条件增加 `_brand_mentioned(answer, target_brand_id)` 与文档注释。无其他函数改动。

## API 变化

接口路径、字段名、错误码不变；仅 `data` 中 `brand_top1/3/10_mention_rate` 的 `numerator` / `rate` 数值可能变小（未提及但 provider 排名 ≤ N 的回答不再计入）。

## 原型影响

无页面结构变化；展示名仍为“Top1/Top3/Top10 提及率”，数值口径收紧。

## 测试

TDD Red-Green：先新增/修改失败测试，确认因旧行为失败后再实现。

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\analysis\test_metrics.py -k "brand_rank_rate"
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_collection_contract.py -k "molizhishu"
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\analysis backend\tests\geo_monitoring\test_dashboard_api.py backend\tests\scripts\test_audit_period_fact_coverage.py
```

覆盖：新增 `test_brand_rank_rate_molizhishu_excludes_unmentioned_answers`（未提及 + provider 排名 1/10 均不计入 Top1/Top10）；`test_brand_rank_rate_uses_effective_rank_for_molizhishu` 重构为“提及 + effective_rank=5 命中 Top10、不回退本地 first_position=0、无 provider 排名不计入”；`test_molizhishu_metrics_rank_requires_mention_without_local_fallback`（原契约测试）断言未提及时 provider 排名 2 不进入 Top3 分子。

## 其他影响

- 无 Alembic migration、无数据库结构变化；不涉及采集生命周期、Docker、部署或 README 配置。
- 旧开发快照中按旧口径计算的 TopN 值与新计算不一致，需要重新执行分析生成。
- 本分支不直接修改 `docs/API接口文档.md` 与 `docs/原型功能_API映射整合精简版.md`，待合入 `test` 文档集成分支后统一同步并登记 `docs/change-notes/_integration-log.md`。
