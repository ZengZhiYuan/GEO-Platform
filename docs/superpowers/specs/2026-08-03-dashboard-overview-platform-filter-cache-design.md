# Dashboard Overview 平台过滤请求接入 analytics 缓存 — 设计

- 日期：2026-08-03
- 分支：`dev-fix/zzy-update_top10_calculate_logic`
- 状态：已确认设计，待实施

## 背景与问题

大盘页请求 `GET /api/geo-monitoring/projects/{id}/dashboard/overview` 时始终携带固定的 8 个 `platform_codes`（项目 `default_platform_codes`，如 doubao/deepseek/qianwen/yuanbao/kimi 的 web+mobile）。当前缓存策略（`cache_aside_get_or_build`）要求参数与 canonical 配置**完全相等**（`dashboard_overview` 为 `{"shape": "overview_preview_v2"}`），任何 `platform_codes` 都会使 `is_canonical_endpoint_params` 返回 False，直接绕过 Redis 走完整 DB builder —— 每次调用都是冷查询。

需求：固定 8 平台的全量平台请求也命中缓存。

## 结论（方案 A：全量平台请求归一化）

当请求的 `platform_codes` 与 anchor run 的**实际全量采集平台集**相同时，过滤版本与无过滤版本的 payload 语义完全等价（builder 中 `_resolve_platform_codes` 对"传全量"与"不传"落到同一组平台）。因此在构建缓存 params 前将该类请求归一化为无过滤请求，复用现有无过滤 canonical 缓存 key 与预热 payload。

**零改动项**：预热 Actor、缓存 key 结构、TTL、`is_canonical_endpoint_params` gate、其他 endpoint。

## 实现

### 1. `backend/app/geo_monitoring/services/dashboard.py` — `build_dashboard_overview`

在 `resolve_metric_scope` 之后、构建 `params` 之前插入归一化判定：

```python
platform_codes = _normalize_platform_codes(platform_codes)
project = require_active_project(db, project_id)
scope = resolve_metric_scope(db, project_id, run_id=run_id, start_at=start_at, end_at=end_at)
# 请求平台 == anchor run 实际全量采集平台 → 与无过滤语义等价，
# 丢弃 platform_codes，复用无过滤 canonical 缓存与预热 payload。
if (
    platform_codes
    and scope.anchor_run_id is not None
    and sorted(platform_codes)
    == sorted(get_run(db, scope.anchor_run_id).platform_codes or [])
):
    platform_codes = None
```

归一化后 `params` 变为 `{"shape": "overview_preview_v2"}`，命中 canonical 缓存；未命中时由 builder 构建并写入，后续同 key 请求直接命中。

`get_run` 已在模块顶部导入（dashboard.py:53），无需新增导入。

### 2. 判定条件与安全性

- **等价性依据**：请求全量 == run 采集全量时，过滤与无过滤 builder 落到同一组平台，payload 一致，共享 key 无污染。
- **动态判定**：以当前 anchor run 的实际平台集为准（`scope.anchor_run_id` 在 daily_latest 模式下恒有值），不硬编码平台列表；run 平台集为超集/子集时自动降级为绕过缓存，语义始终正确。
- **副作用**：每次请求多一次 `get_run` 主键查询（微秒级，可接受）。
- **边界**：`single_run` / `latest_run` 模式本就走 bypass（`canonical_window_days` 返回 None），归一化无害；空 scope（无候选 run）走 empty payload，`anchor_run_id is None` 时判定短路。
- 归一化只影响缓存参数，不改变传入 builder 的 `platform_codes` 语义边界；builder 收到的 `platform_codes` 为归一化后的值，与缓存 payload 严格一致。

### 3. 测试

- **改** `backend/tests/geo_monitoring/test_analytics_cache.py`（约 710-723 行）：原"任何平台筛选必绕过 canonical 缓存"断言改为——全量平台筛选等于 canonical 等价；子集/超集仍绕过。
- **新增**：
  - dashboard overview 带全量 `platform_codes` + canonical 7 天窗口 → 命中缓存且 payload 与无过滤一致
  - 带子集 → 绕过（builder 直连）
  - anchor run 平台集为超集（如 11 个平台）→ 绕过
- **回归**：`test_dashboard_api.py`、`test_analytics_cache.py`、`test_analytics_cache_actor.py`。

### 4. 文档

- 新增 `docs/change-notes/<task>.md`：更新"不缓存平台筛选"契约为"请求平台集等于 anchor run 全量采集集时归一化为无过滤缓存"，说明等价性依据、边界、测试与影响。
- 两份总文档（`API接口文档.md`、`原型功能_API映射整合精简版.md`）不修改（功能分支规则）。

## 明确不做

- 不改预热 Actor、缓存 key 结构、TTL、`is_canonical_endpoint_params`、其他 endpoint（competitor / source / conversations 等；同样的归一化思路后续可复用）。
- 不放开任意平台组合的缓存（组合空间无界，YAGNI）。

## 风险与接受的行为

- 唯一依赖：前端全量请求 == run 实际采集集。若 run 少采了平台，降级为绕过缓存——只损失加速，不损失正确性（用户已确认接受）。
- 该变更不影响指标正确性：缓存 payload 仍由确定性 builder 生成，归一化前后 payload 相同。
