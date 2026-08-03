# 修复 brand_comprehensive_rank 回填测试中遗留的旧 metric_code 长码

## 背景

`feat(metric-code)!`（2026-07-31，`f45577e`）统一 trends / competitor-analysis 的 `metric_code` 为公开短码枚举（`PublicMetricCode`），旧长码入参按设计返回 422（含 `brand_comprehensive_rank`，见 `metric-code-unification.md`）。

该 breaking change 更新了 `test_dashboard_api.py` 等测试，但漏迁移 `test_brand_comprehensive_rank_backfill.py`：

- `test_backfill_preserves_historical_run_dates_for_trends` 直接调用 `build_project_trends(metric_code="brand_comprehensive_rank")`，把**快照长码**当作**公开短码**传入；
- `to_snapshot_metric_code` 只接受短码，抛 `ValueError` → `BusinessException 422: unsupported public metric_code: brand_comprehensive_rank`；
- 该测试自 breaking change 起持续失败（本分支工作树改动未涉及 `dashboard.py` / `public_metrics.py`，非本分支引入）。

## 修改

纯测试修复，仅 1 行，无生产代码改动：

- `backend/tests/geo_monitoring/test_brand_comprehensive_rank_backfill.py`：`metric_code="brand_comprehensive_rank"` → `metric_code="comprehensive_rank"`。

修复后与当前契约一致：API 层 `PublicMetricCode` 枚举、`_OVERALL_PRECOMPUTED_SCALAR_METRICS`、`build_project_trends` docstring（入口必须为公开短码）均为短码口径；`comprehensive_rank` 走预计算整体快照路径（`platform_code IS NULL`），测试断言不变。

## API 变化

无。接口路径、字段名、错误码均不变（本修复不改变任何契约，只把测试迁到已有短码契约）。

## 原型影响

无。

## 测试

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_brand_comprehensive_rank_backfill.py
```

- 本文件：8 passed（原 1 failed 7 passed → 全绿）。
- 相关回归：`test_dashboard_api.py` + `analysis/` + `test_competitor_analysis_api.py` 共 278 passed。
- 全量 `backend\tests\geo_monitoring`：1488 passed。

## 其他影响

- 无 Alembic migration、无数据库结构变化；不涉及采集生命周期、Docker、部署或 README 配置。
- 本分支不直接修改 `docs/API接口文档.md` 与 `docs/原型功能_API映射整合精简版.md`，待合入 `test` 文档集成分支后统一同步并登记 `docs/change-notes/_integration-log.md`。
