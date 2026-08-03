# 排名类指标要求「品牌被提及」前置校验（严格文本口径）

日期：2026-08-03

## 契约变化

- `brand_top1/3/10_mention_rate`、`average_mention_rank`、`rank_competitiveness`、
  Prompt 竞争力（`target_rank`/`target_first`）统一要求品牌被本地文本匹配
  （`is_mentioned=True`）才计入排名类指标分子。
- molizhishu 场景：provider `effective_rank` 仅提供排名值，文本未提及的品牌
  （即使 provider 给出第 1 名）不再计入 Top N 分子、平均排名与排名竞争力。
- 本地口径行为不变（本地分支原本就要求「提及且有位置」）。

## 快照与趋势影响

- `CALCULATION_VERSION` 2 → 3：v2 指标快照按既有机制自动失效并触发整组 Answer 重算，
  无需数据迁移；跨周期趋势对比不再混入新旧口径。
- 重算后 molizhishu 的 Top1/3/10、平均排名、排名竞争力数值可能低于 v2 口径。

## 测试

- 反转：`test_brands.py::test_average_mention_rank_requires_mention_for_molizhishu`、
  `test_brands.py::test_rank_competitiveness_requires_mention_for_molizhishu`、
  `test_collection_contract.py::test_molizhishu_metrics_ignore_provider_rank_without_text_mention`。
- 新增：`test_metrics.py::test_compute_brand_rank_rate_requires_mention_for_molizhishu`、
  `test_competitors.py::test_prompt_competitiveness_ignores_unmentioned_brand_for_molizhishu`。
- 版本：test_scopes / test_dashboard_api / test_competitor_analysis_api / test_audit_period_fact_coverage
  的快照版本夹具更新为 3。

## 文档与集成影响

- `docs/API接口文档.md` 中 Top10 提及率定义（「目标品牌相对排名 ≤10 的有效回答占比」）
  需在集成分支补充「且品牌被文本提及」前提。
- 前端 / 报告：schema 不变，仅 molizhishu 数值收紧，无需前端改动。
