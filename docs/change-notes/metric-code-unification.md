# metric_code 统一（trends / competitor-analysis）

**日期：** 2026-07-30  
**分支：** 功能分支（非总文档集成分支）

## 契约变化

### 参数

| 接口 | 旧 | 新 |
| --- | --- | --- |
| trends | `metric_code` 开放字符串 + 长码/alias | `metric_code` 枚举 6 短码 |
| competitor-analysis | Query `metric` 枚举 5 值 | Query `metric_code` 枚举 5 值（无 SOV） |

### 公开短码

trends：`mention_rate` / `top1_rate` / `top3_rate` / `top10_rate` / `comprehensive_rank` / `share_of_voice`  
competitor：同上去掉 `share_of_voice`

### 硬切换（命名）

- 旧长码入参 422（含 `brand_visibility`、`brand_mention_rate`、`brand_top*_mention_rate`、`brand_comprehensive_rank` 等）
- competitor 旧参数名 `metric` 且缺 `metric_code` → 422（FastAPI 缺必填；未声明 query 被忽略）
- competitor `share_of_voice` 422

### 硬切换（指标集合收缩，非「不扩展」）

下列**现网 trends 有效入口**本次公开 422，属功能移除，联调方需确认无页面依赖：

- `average_mention_rank`（含 overall 实时重算）
- `brand_rank_score`、`brand_mention_total_count`、`recommendation_combined_rate`
- 以 `brand_visibility` 为入参的平台级 mention 趋势

### 品牌过滤（trends）

- 不传 `brand_id`/`brand_ids`：全部品牌（`brand_id` 非空）
- 传品牌：过滤；语义不变
- `comprehensive_rank` 不再强制品牌

### 响应

- items[].metric_code 回写请求短码（per_platform / overall 聚合 / comprehensive 预计算与 combo / SOV realtime 全路径）
- 快照存储长码不变

### 映射（读路径）

| 短码 | 快照 |
| --- | --- |
| mention_rate | brand_mention_rate |
| top1_rate | brand_top1_mention_rate |
| top3_rate | brand_top3_mention_rate |
| top10_rate | brand_top10_mention_rate |
| comprehensive_rank | brand_comprehensive_rank |
| share_of_voice | share_of_voice |

### mention_rate 数值口径

- 不再读 `brand_visibility` 平台行；统一读 `brand_mention_rate` 品牌行。
- 对比测试结论：on analyzed_run / qwen / brand_id=1，`mention_rate` 与目标品牌 visibility 均为 `"1.000000"`（一致）；trends 返回 `brand_mention_rate` 品牌行；无第二套公式。
- 以品牌行事实为准，trends 层无第二套公式。

### 性能备注

- 默认全品牌结果集变大；`comprehensive_rank` 多平台 combo 全品牌候选点随品牌数×run 数膨胀，本次不专项优化。

## 测试

- `test_public_metrics.py`
- `test_competitor_metric_api.py`
- `test_dashboard_api.py`（project_trends*，含口径对比与 overall 短码回写）
- `test_trend_realtime.py`

## 文档

- 总 API 文档 / 原型映射：集成分支根据本 note 同步
- 与 trends prompt 实时设计并行时：公开 metric 以本 note 短码为准
