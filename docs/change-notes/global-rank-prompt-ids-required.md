# 全品牌排名接口 prompt_ids 业务层必填

**分支：** `dev-fix/wzx-global-rank-prompt-ids-required`

## 变更接口

- `GET /api/geo-monitoring/projects/{project_id}/competitor-analysis/global-rank-competitiveness`（全部提及品牌排名分页榜）
- 同步覆盖 `/api/v1/geo-monitoring` 兼容前缀

本次为**入参语义破坏性变更**：命中数据范围（有 Run）后，`prompt_ids` 由可选改为业务必填；响应结构不变。

## 契约变化（Breaking）

`prompt_ids` 原为可选 Query，不传时返回该 Run 下全部 Prompt 并集的全品牌排名。变更后：

- **命中 Run**（`data_scope.anchor_run_id` 非 None）但**不传** `prompt_ids`（或传空）→ HTTP 200 + `code=422`，`message="prompt_ids 为必填参数"`。
- **无 Run**（项目下无任何可分析运行，`anchor_run_id` 为 None）→ 维持原容错，返回空榜（`ranking_scope="all_rankings"`、`items=[]`），不报 422。
- 传了合法 `prompt_ids`（至少一个）→ 行为与口径不变。

## 实现方式：业务层软必填

- 不改 FastAPI `Query(None)` 声明（保持框架层可选）。
- 在 API 路由层 `get_global_rank_competitiveness` 显式校验：`resolve_metric_scope(...)` 之后、构造缓存 `params` 之前，判断 `scope.anchor_run_id is not None and not prompt_ids` → 抛 `BusinessException(code=422)`。
- 校验在缓存查询之前：避免「空 prompt_ids + 有 Run」命中 canonical 全量缓存、返回全量数据而绕过报错。

## 为什么放路由层而非 service 层

service 层 `get_global_rank_competitiveness` 同时被缓存预热 actor（`backend/app/worker/actors/analytics_cache.py`，端点 `competitor_global_rank`）以 `prompt_ids=None` 调用，语义为「全量、不过滤」。若在 service 加「空则报错」，预热任务会失败。路由层校验只拦截 HTTP 入口，不影响预热与缓存架构。

service 层、`_build_global_rank_from_scope`、预热 actor、canonical 缓存配置（`_CANONICAL_ENDPOINT_PARAMS`）**均未改动**，`prompt_ids=None 表示全量` 的内部语义保持不变。

## 影响范围

- **API 文档：** `docs/API接口文档.md` §18.2 入参表补 `prompt_ids` 行并标必填（原文档该表未列出此参数）。
- **缓存与预热：** 无影响。canonical 全量缓存（默认 7/30 天窗口 + 默认分页）仍由预热写入；本变更只影响 HTTP 请求侧。
- **采集生命周期、配置、部署：** 无变化。
- **数据库：** 无 migration、无表/字段/索引变化。

## 测试

- 新增 `test_global_rank_competitiveness_requires_prompt_ids_when_run_exists`：有 Run 不传 / 传空 `prompt_ids` → `code==422`；传合法值 → `code==0`。
- 新增 `test_global_rank_competitiveness_no_run_still_returns_empty_envelope`：无 Run 不传 `prompt_ids` 仍返回空榜（容错不变）。
- 修正既有调用该接口但未传 `prompt_ids` 的测试：统一补上合法 `prompt_ids`（来自对应 seed fixture 新增返回的 `prompt_id` / `prompt_ids`）。

验证命令与结果：

```bash
backend/.venv/bin/python -m pytest -q backend/tests/geo_monitoring/test_competitor_analysis_api.py   # 62 passed
backend/.venv/bin/python -m pytest -q backend/tests/geo_monitoring/test_analytics_cache.py           # 25 passed
```
