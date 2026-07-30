# trends overall 标量指标实时重算

**日期：** 2026-07-30  
**分支：** 功能分支（非总文档集成分支）  
**接口：** `GET /api/geo-monitoring/projects/{project_id}/trends`

## 契约变化

### 行为变更

| 参数组合 | 旧行为 | 新行为 |
| --- | --- | --- |
| `metric_code=share_of_voice` + `platform_scope=overall` | `40064` 不支持跨平台整体聚合 | `code=0`，基于 history scope 的 Run + 所选平台 Answer **并集实时重算** |
| `metric_code=average_mention_rank` + `platform_scope=overall` | 同上 `40064` | 同上，Answer 并集实时重算 |

### 不变

- 入参字段不变（`metric_code` / `platform_scope` / `platform_codes` / `brand_id` / `brand_ids` / 时间 / 分页）。
- `per_platform` 下 SOV / 平均排名仍读 `geo_metric_snapshot`。
- 比率类 overall（如 `brand_top1_mention_rate`）仍走快照 `sum(num)/sum(den)`。
- `brand_comprehensive_rank` 路径不变。
- 错误码：`40061`（overall + `platform_code`）、`40062`/`40063`（品牌）、`40065`（双平台参数）仍适用。

### 响应字段（overall 实时点）

与普通 overall 比率点对齐：

- `platform_code=null`，`platform_scope=overall`
- SOV：`numerator` / `denominator` 为合并池可加总事实；`metric_value` 为 `str(compute_share_of_voice)`（**6 位小数**）
- 平均排名：`numerator`/`denominator` 为 `null`；`metric_value` 为 `str(compute_average_mention_rank)`（**6 位**）
- **不返回** `is_comparable`（该字段仅 `brand_comprehensive_rank`）

### 计算口径

1. **时间轴**：`resolve_history_scope` 的 `run_ids` / `run_dates`（同 PromptSet、同 `collection_source`、按日去重）。**不读** metric 快照定候选。
2. **样本池**：`organic_brand`（`contains_brand is False` 的有效回答）。
3. **SOV 分母**：`_collect_brand_ids(organic, seed=target+competitor)`，并与请求品牌取并集；与分析链路 / 竞品分析一致。
4. **排名来源**：透传 `scope.collection_source`；molizhishu 用 provider `effective_rank`，其它用本地相对排名。
5. **只读**：不写、不更新、不删除 `geo_metric_snapshot`。
6. **completeness_rate**：实时路径为「所选平台 success 非空 Answer 对应 task 数 / 同过滤 task 总数」，与 per_platform 快照 completeness **不同源**。

## 实现落点

- 新增 `backend/app/geo_monitoring/services/trend_realtime.py`
- 修改 `backend/app/geo_monitoring/services/dashboard.py`（`build_project_trends` 分流；清空 `_OVERALL_UNSUPPORTED_METRICS` 中二者）
- 测试：
  - `backend/tests/geo_monitoring/test_trend_realtime.py`
  - `backend/tests/geo_monitoring/test_dashboard_api.py`（替换原 overall 标量 40064 断言）

## 文档影响

- 总文档 `docs/API接口文档.md` 中「标量指标 overall 恒 40064」表述需在 **test / 集成分支** 同步删除并改为「overall 实时重算」。
- 本功能分支不直接改总文档。

## 风险

- overall SOV 时间轴可能包含「从未写过 SOV 快照」的 run（有 Answer 则可算，无 Answer 则 `metric_value=null` 仍占点）。
- SOV 分母随 organic 中被提及品牌漂移（与分析链路一致，属预期）。
