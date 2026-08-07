# 移除分析完成后的 7/30 天缓存自动预热

## 变更摘要

分析 Actor（`worker/actors/analysis.py`）在分析成功（`completed` / `partial_success`）后不再自动投递 `warm_project_analytics` 预热任务。标准 7/30 天 analytics 页面缓存改由 **Cache-Aside 读路径** 兜底：首次访问时回源计算并写入 Redis，品牌 / 竞品配置变更仍显式失效缓存。

## 影响范围

- **接口契约**：无变化。API 入参、出参、错误码均不变。
- **功能行为**：
  - 删除 `_maybe_enqueue_analytics_cache_warm` 及其调用；`analyze_run` 不再依赖 `ANALYTICS_CACHE_ENABLED`。
  - 页面首次访问（无缓存）由 `cache_aside_get_or_build`（[analytics_cache.py:477](../backend/app/geo_monitoring/services/analytics_cache.py#L477)）回源计算并写缓存，首访延迟略有增加，后续命中不变。
  - **保留**：`warm_project_analytics` Actor、`scripts/warm_analytics_cache.py` 手动全量预热脚本、`ANALYTICS_CACHE_ENABLED` 等配置、readiness 探针与失效逻辑全部不变。
- **页面 / 原型**：无影响。
- **采集生命周期**：无影响。
- **配置 / 部署**：无影响；无需新增或调整配置。

## 测试

- `tests/worker/test_analysis_actor.py`：原 6 个预热投递测试改为 1 个回归用例 `test_analyze_run_no_longer_sends_warm`（分析成功 + 缓存启用 → 不投递；测试自包含初始化 id generator，不再依赖文件内测试顺序）。
- `tests/worker/test_analysis_actor.py` 19 passed；`tests/worker/test_analytics_cache_actor.py` + `tests/geo_monitoring/test_analytics_cache.py` 46 passed（预热 Actor 与缓存读路径回归）。

## 文档

- `docs/geo-monitor/分析任务生命周期说明.md`：移除「分析缓存预热」联动行、序列图与流程伪代码中的预热步骤；实现边界改为 Cache-Aside 首访回源 + 脚本预热。
- `docs/geo-monitor/数据流转说明.md`：§6.5「读取缓存预热」改为「读取侧缓存（Cache-Aside）」说明。
