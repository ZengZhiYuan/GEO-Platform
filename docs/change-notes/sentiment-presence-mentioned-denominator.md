# 品牌正负面情感出现率改为“实际提及目标品牌的有效回答”分母

- 分支：`dev-fix/zzy-update_sentiment_rate_calculate_scope`
- 方案：`docs/superpowers/plans/2026-10-22-sentiment-presence-mentioned-denominator.md`
- 本 change-note 记录功能分支契约增量；**不**直接修改 `docs/API接口文档.md` 与 `docs/原型功能_API映射精简版.md`

## 契约变化

### 口径

`GET /api/geo-monitoring/brand-sentiment/overview` 与
`GET /api/geo-monitoring/brand-sentiment/trend` 中的正负面情感出现率改用新样本池
`target_brand_mentioned_valid`：

1. `Observation.status='success'` 且 `is_valid=true`；
2. Observation 级 `brand` 分析成功；
3. Run 冻结的 `RunBrandScope.brand_role='target'` 对应
   `ObservationBrand.is_mentioned=true`。

不筛选 `Observation.contains_brand`，不按 Prompt 文本或回答文本重新识别品牌。
因此全部 Prompt 为自然问题的项目，只要回答实际提及目标品牌，也能得到出现率。

计数定义（同一 ObservationScope、同一 SQL 聚合内产生）：

| 符号 | 含义 |
| --- | --- |
| D | 上述样本池内的去重回答数（`mentioned_answer_count`） |
| P | D 中 sentiment 分析成功且标签为 `positive` / `mixed` 的回答数 |
| N | D 中 sentiment 分析成功且标签为 `negative` / `mixed` 的回答数 |
| K | D 中 sentiment 分析成功且标签合法（正/中/负/混合）的回答数 |

- 正面出现率 = P/D，负面出现率 = N/D；仅当 D>0 且 K>0 时有值。
- `mixed` 同时计入 P、N，两者之和可能超过 100%，不能作为互斥占比。
- 回答内重复提及、重复短语或同一 Prompt 多平台回答：按 Observation 去重，
  一个回答只计一个样本；多平台、多 Run、多天先合并计数再相除。
- 情感失败/缺失仍保留在 D，但排除出 P、N、K；不能改用 K 作分母。
- D=0：出现率与覆盖率均为 `null`，状态 `unavailable`。
- D>0 且 K=0：出现率为 `null`，覆盖率为 `"0.0000"`，状态 `unavailable`；
  D、0、D 三个计数仍原样返回。
- D>0、K>0 且某方向分子为 0：该方向返回 `"0.0000"`。
- K<D 或请求范围内品牌分析覆盖不完整：状态 `incomplete`；否则 `complete`。

### 两个 presence 指标

- `sentiment_positive_presence_rate`、`sentiment_negative_presence_rate`
  的 `sample_scope` 改为 `target_brand_mentioned_valid`，`metric_version` 由 1 升为 2。
- 不升级事实版本、归一化版本、分析提取版本或竞品指标版本。
- 兼容历史 Run 在读取时按新公式现场重算，无需重新采集、补算或批量迁移。

### `GET /api/geo-monitoring/brand-sentiment/overview`

新增 `presence_sample`：

```json
{
  "sample_scope": "target_brand_mentioned_valid",
  "metric_version": 2,
  "mentioned_answer_count": 20,
  "analyzed_answer_count": 18,
  "unavailable_answer_count": 2,
  "coverage_rate": "0.9000",
  "brand_analysis_coverage_rate": "1.0000",
  "data_status": "incomplete"
}
```

- 计数字段直接来自同一次聚合的原始整数，**不得**由覆盖率或出现率反推。
- 空 scope、零提及同样返回完整对象（三个计数均为 0，状态 `unavailable`）。
- 顶层 `sentiment_positive_presence_rate` / `sentiment_negative_presence_rate`
  字段名不变，语义改为新分母。
- 顶层 `data_status`、`sentiment_coverage_rate` 保持六类诊断的兼容语义，
  **不是**新出现率的可用性开关；消费者展示新出现率时应读取 `presence_sample`。
- 六类 outcome（positive / neutral / negative / mixed / not_mentioned /
  unavailable）及其 `brand_directed_answer_count`、原分母完全不变。
  新出现率不得由六类旧分子拼装。

### `GET /api/geo-monitoring/brand-sentiment/trend`

- 保留 `items[].positive_rate` / `items[].negative_rate`，语义改为新分母。
- 每个 `items[]` 新增与 overview 同结构的 `presence_sample`。
- 每日先合并当天各 Run / 平台计数再相除，不平均每日或每平台比率。

### 词云与短语下钻

`/brand-sentiment/phrases` 与 `/brand-sentiment/phrases/{normalized_phrase}/answers`
本次不改变筛选和口径。新 presence 不要求每个计数样本都有可下钻短语；
Provider 只返回合法标签、没有短语的回答仍计入出现率。

## 原型影响

- 情感页正负出现率卡片与趋势图应展示“占提及目标品牌的有效回答比例”。
- 出现率不可用（D=0 或 K=0）时显示“暂无可用情感分析”，不得补 0，
  也不得把旧顶层 `data_status` 当作新出现率的开关。
- 有效的零值（某方向分子为 0）必须正常显示 0%。
- 数据不完整时展示实际出现率、覆盖率与不完整提示；调用方不得自行以 K 重算。
- 本次未修改 `frontend/`；实际调用方与页面联调结果待验收。
  后端已验证的状态并存场景：旧顶层 `data_status=unavailable`、
  `presence_sample.data_status=complete`、出现率有值可同时成立。

## 测试

- `backend/tests/geo_monitoring/analysis/test_metric_registry.py`
- `backend/tests/geo_monitoring/test_metric_engine.py`
- `backend/tests/geo_monitoring/test_brand_sentiment_analysis.py`
- `backend/tests/geo_monitoring/test_observation_scope.py`
- 四项专项回归：117 passed
- 监测域完整回归：`backend/tests/geo_monitoring`（2830 passed，24 skipped；
  之后新增的全中性接口用例已在 117 专项中复跑通过）
- 全量后端回归：`backend/tests`（5271 passed，39 skipped，14 failed）。
  14 项失败均为 `geo_generate/skeleton` 的 `SKELETON_ARTICLE_TYPES` 契约与
  `.env.example` skeleton 配置项缺失，与本变更文件无交集，未在本次修复。

## 生命周期 / README / 配置 / 部署

- 已更新 `docs/geo-monitor/分析任务生命周期说明.md` 的样本池表，并同步
  `docs/geo-monitor/设计文档.md` 中已失效的 presence 样本池描述。
- 不新增数据库表、迁移、配置项、依赖或 LLM 调用。
- 历史数据按新读取公式现场重算；已导出的历史报告文件不自动覆盖。
- 两份监测侧总文档由后续集成分支依据本 change-note 同步。
