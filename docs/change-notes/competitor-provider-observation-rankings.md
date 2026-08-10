# Change note — competitor / provider rankings Observation cutover

## Summary

竞品分析配置榜、全品牌提及榜与 Provider 全品牌排名切换为 `ObservationScope` + Metric Engine / brand ranking engine。Provider-only 行返回 `brand_identity_id`（12 位），不再伪造 `brand_id`。

## Contract

- `GET /projects/{id}/provider-brand-rankings` items：新增可空 `brand_identity_id`；配置品牌为 `null`，Provider-only 为 12 位 Identity ID，且 `brand_id` 保持 `null`。
- `GET /projects/{id}/competitor-analysis/global-rank-competitiveness` items：同样新增可空 `brand_identity_id`。
- API `brand_ids` 仍只接受配置 `geo_brand.id`；Provider-only 身份不冒充配置品牌 ID。
- 业务指标只读 canonical `ObservationBrand.rank_no`；Provider 诊断可读 `source_rank_json`，不得用 AnswerProviderBrandRanking / PromptCompetitiveness / 旧快照作业务 fallback。

## Prototype impact

Provider 全品牌榜 / 竞品全品牌提及榜需识别 `brand_identity_id` 以展示未配置品牌；配置品牌继续用 `brand_id`。

## Tests

- `test_provider_brand_rankings_api.py`：Observation 身份 / 分页综合名次 / cohort / Dashboard 一致性。
- 旧 Answer / AnswerProviderBrandRanking 口径回归：`@pytest.mark.skip`（Task 14 cutover）。

## Other

无 0031；不改总 API 文档 / `_integration-log`（集成分支再同步）。
