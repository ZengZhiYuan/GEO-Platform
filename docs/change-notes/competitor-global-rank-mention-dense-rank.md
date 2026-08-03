# 全品牌排名接口 mention_rank 改为稠密排名

**分支：** `dev-fix/wzx-mention-dense-rank`

## 变更接口

- `GET /api/geo-monitoring/projects/{project_id}/competitor-analysis/global-rank-competitiveness`（全部提及品牌排名分页榜）
- 同步覆盖 `/api/v1/geo-monitoring` 兼容前缀

本次为 `items[].mention_rank` 的**名次口径破坏性变更**：从竞赛排名（competition ranking，并列跳号）改为稠密排名（dense ranking，并列不跳号）。

## 契约变化（Breaking）

`mention_rank` 原按提及回答数（`rank_observation_count`）分配**竞赛排名**：相同提及数共享名次，但并列后跳号，典型序列如 `1, 2, 2, 4, 4, 4, 4, 8`。变更后改为**稠密排名**：相同提及数共享名次，且并列后不跳号，对应序列为 `1, 2, 2, 3, 3, 3, 3, 4`。

- 排序键、并列判断口径不变：仍仅以提及回答数判定相等，平均排名与 `identity_key` 只作稳定展示顺序的次级键。
- 无并列场景下（如仅两个品牌、提及数各不相同）两类排名结果相同，行为不变。

## 不受影响

- `items[].comprehensive_rank`（全局综合排名）**口径不变**，仍保持竞赛排名（`assign_competition_ranks`），按 `rank_score` 维度分配。
- `mention_answer_count`、`mention_rate`、`average_rank`、`rank_score` 等其余字段不变。
- 响应结构（字段集合、分页、`cohort_size`、`ranking_scope`、`data_scope`）不变。
- 入参语义、鉴权、缓存预热、采集生命周期、配置与部署：无变化。
- 数据库：无 migration、无表/字段/索引变化。

## 实现方式

- `backend/app/geo_monitoring/analysis/comprehensive_rankings.py` 新增纯函数 `assign_dense_ranks(sorted_metric_keys)`：稠密排名（遇到新键 `current_rank += 1`，而非跳到 `index + 1`）。
- `order_by_mention_count` 由调用 `assign_competition_ranks` 改为 `assign_dense_ranks`，函数 docstring 与模块注释同步更新为 dense ranking 口径。
- `assign_competition_ranks` 保留不变，继续服务 `comprehensive_rank` 两路（`compute_comprehensive_brand_ranks`、`_compute_configured_comprehensive_ranks`），确保综合名次口径不被牵连。

## 测试

- `test_comprehensive_rankings.py::test_order_by_mention_count_assigns_dense_ranks_and_stable_order`：由 competition 断言（`A=1, B=1, C=3`）改为 dense 断言（`A=1, B=1, C=2`），函数名与注释同步更新。
- 新增 `test_assign_dense_ranks_does_not_skip_after_ties`：精确回归用户反馈序列 `1,2,2,4,4,4,4,8 → 1,2,2,3,3,3,3,4`。
- 既有 `test_competitor_analysis_api.py` 中无并列场景的 `mention_rank` 断言（如 A=1、B=2、跨页延续）在新口径下结果不变，无需调整。

验证命令与结果：

```bash
backend/.venv/bin/python -m pytest -q backend/tests/geo_monitoring/analysis/test_comprehensive_rankings.py  # 6 passed
backend/.venv/bin/python -m pytest -q backend/tests/geo_monitoring/test_competitor_analysis_api.py         # 全部通过
```

## 备注

`test_dashboard_api.py::test_analyze_persists_extended_metric_snapshots` 在 `origin/test` 基线上即失败（与 metric snapshot 写入相关），非本次改动引入。
