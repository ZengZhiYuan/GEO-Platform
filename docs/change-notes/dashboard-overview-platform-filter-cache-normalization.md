# Dashboard Overview 全量平台请求归一化接入 canonical 缓存

**分支：** `dev-fix/zzy-update_top10_calculate_logic`

**关联 spec：** `docs/superpowers/specs/2026-08-03-dashboard-overview-platform-filter-cache-design.md`

**关联计划：** `docs/superpowers/plans/2026-08-03-dashboard-overview-platform-filter-cache.md`

**关联历史 change-note：** `daily-latest-period-analytics-cache.md`（第 67 行"不缓存……平台筛选"契约为本变更的出处）

## 背景

大盘页 `GET /api/geo-monitoring/projects/{project_id}/dashboard/overview` 前端始终携带项目 `default_platform_codes`（固定 8 个平台，如 doubao/deepseek/qianwen/yuanbao/kimi 的 web+mobile）。旧契约下任何 `platform_codes` 都会使缓存参数偏离 canonical（`{"shape": "overview_preview_v2"}`）而绕过 Redis 直查数据库，全量平台请求每次都是冷查询。

本次变更将"请求平台集 == anchor run 实际全量采集平台集"的全量请求归一化为无过滤请求，复用无过滤 canonical 缓存 key 与预热 payload。

## 契约变化

原：任何平台筛选均不缓存（`daily-latest-period-analytics-cache.md`："不缓存：任意 `/trends`……非默认分页 / 关键词 / 平台筛选……"）。

新：`GET .../dashboard/overview` 请求平台集（排序去重后）等于 anchor run 实际全量采集集时，归一化为无过滤 canonical 缓存请求——同一缓存 key、同一预热 payload；子集 / 超集请求仍保持过滤，绕过缓存直接查库。

## 等价性依据

builder 中 `_resolve_platform_codes`（`backend/app/geo_monitoring/services/dashboard.py:2038`）对"传全量平台"与"不传"落到同一组平台：`platform_codes` 非空时直接返回，为空时返回 `run.platform_codes`。因此请求全量 == run 实际采集集时，过滤与无过滤 builder 的 payload 严格一致，共享缓存 key 无污染。

## 判定条件与边界

归一化判定位于 `build_dashboard_overview`（dashboard.py:2455-2473，`resolve_metric_scope` 之后、缓存 params 构建之前）：

```python
    # 请求平台 == anchor run 实际全量采集平台，且窗口内所有池化 Run 的平台集
    # 均为请求集子集时，过滤与无过滤语义等价（无过滤 KPI 汇总不受池外平台影响）：
    # 归一化为无过滤 canonical 缓存并复用预热 payload；否则保持过滤、绕过缓存。
    if (
        platform_codes
        and scope.anchor_run_id is not None
        and sorted(platform_codes)
        == sorted(get_run(db, scope.anchor_run_id).platform_codes or [])
        and _pooled_runs_within_platforms(db, scope.run_ids, platform_codes)
    ):
        platform_codes = None
```

归一化后 `params` 变为 `{"shape": "overview_preview_v2"}` 命中 canonical 缓存；未命中时由 builder 构建并写入，后续同 key 请求直接命中。

- **动态判定**：以当前 anchor run 的实际采集平台集为准（daily_latest 模式下 `scope.anchor_run_id` 恒有值），不硬编码平台列表；run 平台集与请求集不一致时自动降级绕过。
- **池化等价前提**：期间模式（daily_latest 多 Run 池）下无过滤 KPI 汇总会加载窗口内所有 Run 的分析行（`_load_platform_analyses_for_runs` 在 `platform_codes=None` 时不过滤平台），等价性还需窗口内所有池化 Run 的平台集均为请求集子集——`_pooled_runs_within_platforms`（dashboard.py，`_empty_overview_payload` 附近）按 `scope.run_ids` 一次查询各 Run 的 `platform_codes` 判定。
- **边界**：`anchor_run_id` 为 None（无候选 run，空 scope）判定短路；`scope.run_ids` 为空时池化条件恒真；`single_run` / `latest_run` 模式本就绕过缓存（`canonical_window_days` 返回 None），归一化无影响。
- **语义边界**：归一化只影响缓存参数与 builder 入参（builder 收到的 `platform_codes` 为归一化后的值，与缓存 payload 严格一致），不改变确定性指标计算。
- **副作用**：每次请求多一次 `get_run` 主键查询，且判定不满足时多一次 `MonitorRun.platform_codes` 池内查询（微秒级，可接受）。

## 测试

新增（`backend/tests/geo_monitoring/test_dashboard_api.py`）：

- `test_dashboard_overview_full_platform_set_normalizes_to_unfiltered_cache_params`：全量平台请求（乱序传入）→ 缓存 params 归一化为 `{"shape": "overview_preview_v2"}`。
- `test_dashboard_overview_non_full_platform_set_keeps_filtered_cache_params`（parametrize）：子集 `["qwen"]` / 超集 `["qwen", "deepseek", "baiduai"]` → params 保留 `platform_codes`（排序后），继续绕过缓存。
- `test_dashboard_overview_pooled_run_superset_platform_set_keeps_filtered_cache_params`（异质池守卫）：窗口内 anchor（qwen+deepseek）与旧 Run（qwen+deepseek+baiduai）并存时，请求 anchor 全量集 → 不得归一化（池化等价前提不成立），params 保留 `platform_codes`；旧条件（仅比对 anchor run 平台集）下该用例失败，收紧后转绿。
- `test_dashboard_overview_full_platform_filter_equals_unfiltered_payload`（API 级等价性）：全量平台过滤（乱序 `["deepseek", "qwen"]` 传入）响应 `data` 与无过滤响应完全一致——归一化共享缓存 key 的正确性前提。

回归：`test_dashboard_api.py` + `test_analytics_cache.py` + `backend/tests/worker/test_analytics_cache_actor.py` 全部通过；`test_global_rank_prompt_filter_is_not_canonical_cache_params` gate 回归单独确认通过。

**对 spec 计划的一处偏差：** spec 原计划修改 `test_analytics_cache.py`（约 710-723 行）的 gate 回归断言。核实后 `is_canonical_endpoint_params` gate 本身不改动，该测试（`competitor_global_rank` 的 `prompt_ids` / 平台筛选绕过断言）仍成立、保持不变；归一化是新行为，测试落在 service / API 层。

## 影响

- 无 Alembic 迁移、无配置、无预热 Actor 改动；预热 Actor、缓存 key 结构、TTL、`is_canonical_endpoint_params` gate 与其他 endpoint（competitor / source / conversations 等）均未改动。
- 两份总文档（`docs/API接口文档.md`、`docs/原型功能_API映射整合精简版.md`）不在功能分支修改。

## 已知行为

run 少采平台（实际采集集为请求全量的子集）时判定不成立，自动降级为绕过缓存直查数据库——只损失加速，不损失正确性。run 平台集为请求全量的超集时同样绕过。窗口内存在平台集为请求集超集的旧 Run 时（期间模式异质池），判定同样不成立：无过滤 KPI 汇总会包含该旧 Run 的池外平台分析行，与过滤语义不等价，保持过滤直查数据库——只损失加速，不损失正确性。缓存 payload 仍由确定性 builder 生成，归一化前后 payload 相同。

## 集成阶段待同步

- 本功能分支未修改两份总文档；`test` 或指定集成分支依据本 change-note 将"平台筛选不缓存"契约更新为"全量平台请求归一化复用 canonical 缓存"。
- 集成时需在 `docs/change-notes/_integration-log.md` 记录同步结果。

## 相关测试

- `backend/tests/geo_monitoring/test_dashboard_api.py`
- `backend/tests/geo_monitoring/test_analytics_cache.py`
- `backend/tests/worker/test_analytics_cache_actor.py`
