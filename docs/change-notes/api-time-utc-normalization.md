# 新增接口时间处理统一 UTC 归一化

## 变更摘要

项目全量时间采用 UTC 语义（见 `utc-timestamptz-migration.md`）。本次修复两个新增 API 模块中未正确归一化 UTC 的时间处理：

### LLM 失败审计日志（`/llm-call-logs`、`/llm-call-logs/{call_id}`、`/runs/{run_id}/llm-call-logs`）

- **出参**：`started_at` / `finished_at` 统一为 UTC `Z` 格式（RFC 3339）。修复前直接 `isoformat()` 输出：PostgreSQL 下为 `+00:00`、SQLite 测试库下为无偏移裸时间。
- **入参**：`start_at` / `end_at` 必须带时区偏移（`Z` 或 `+00:00` 等任意偏移均可）；裸时间返回项目统一参数校验响应 `code=422`（消息含"必须包含时区偏移"）。带偏移时间统一归一化到 UTC 后参与筛选，不再依赖数据库会话时区解释。

### 品牌情感分析（`/brand-sentiment/overview`、`/brand-sentiment/trend`、`/brand-sentiment/phrases`、`/brand-sentiment/phrases/{normalized_phrase}/answers`）

- **入参**：`start_at` / `end_at` 必须带时区偏移，裸时间返回 `code=422`。修复前裸时间被静默按项目本地时区（如 `Asia/Shanghai`）解释，存在错解风险。
- **出参**：`data_scope.start_at` / `end_at` 归一化为 UTC `Z` 回显（修复前原样回显入参偏移，如 `+08:00` 入参则 `+08:00` 出参）；`phrases` 的 `latest_seen_at`、`phrases/{phrase}/answers` 的 `run_completed_at` 统一 UTC `Z` 格式（修复前直接输出数据库原始值）。

## 影响范围

- 监测侧 2 个新增 API 模块（LLM 失败审计日志 3 个接口、品牌情感分析 4 个接口）。
- 不带时间参数、只传 `run_id` 的调用不受影响。
- 共享的 `ObservationScope`（`observation_scope.py`）与其他既有分析接口行为不变：本次校验只在 `brand_sentiment` 专属入口执行，避免破坏既有接口对裸时间的兼容。
- 出参格式由 `+00:00` / 裸时间统一为 `Z`：前端按 ISO 8601 解析展示无变化（UTC 展示由前端自行转换）。

## 测试

- `test_llm_call_log.py`：新增出参 `Z` 格式断言、裸时间入参 `422` 断言。
- `test_brand_sentiment_analysis.py`：既有用例时间入参改为带偏移；新增裸时间 `422`、`data_scope` 归一化 UTC 回显、`latest_seen_at` / `run_completed_at` `Z` 格式断言。

## 生命周期 / 配置

- 无 migration、无 `.env` 变更、无部署影响；总文档（`docs/API接口文档.md`）由集成阶段按本 change-note 同步。
