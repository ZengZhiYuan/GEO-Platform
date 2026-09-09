# 新增作品待检查与近 30 天链接周期复查

**日期：** 2026-09-08

**主题：** `work-link-checking-recent-recheck`

## 契约变化

- 手工新增与批量导入的作品初始 `link_status` 由 `normal` 改为 `checking`（`link_status_label=待检查`）；创建/导入响应与列表、详情在首次检查完成前展示「待检查」，首次检查成功后才写 `normal`。`link_status` 枚举与筛选入参（仅 `normal|invalid`）不变。
- 初始状态不依赖链接检查开关或直接投递结果：直接入队失败（`link_check_queued=false`）时作品仍已提交并保持 `checking`，由既有 60 秒首次检查恢复扫描（`work_link_check_scan_callback`，条件基于 `last_checked_at IS NULL` 与租约，不依赖 `link_status`）补派。
- 链接状态转换（写回逻辑）：
  - HTTP 2xx、401、403、405、429：`normal` 且 `consecutive_failures=0`（允许从 `checking`/`unknown`/`invalid` 恢复）；
  - `unsafe_url`：立即 `invalid`；
  - 首次 404/410：`consecutive_failures` 加 1 后 < 2 时保持原状态（初始 `checking` 不再被误判失效），达到 2 时 `invalid`；
  - 瞬时请求失败：前两次保持原状态，连续第三次 `unknown`。

## 配置与生命周期

- 新增 `WORK_TRACKING_LINK_CHECK_RECHECK_WINDOW_DAYS`（Pydantic 默认 30，允许 1～365）；与 `WORK_TRACKING_LINK_CHECK_RECHECK_DAYS` 职责分离——后者控制同一作品两次周期复查之间的维护业务日数，前者控制每日周期复查覆盖的作品创建时间范围，两者不得混用。
- 每日 04:00 周期复查候选在既有谓词基础上增加 `created_at >= maintenance_boundary - timedelta(days=窗口天数)`（左闭区间，精确边界纳入）；候选 SELECT 与预订 token 的 UPDATE/CAS 复用同一组完整条件；`next_check_at` 排序、单次候选上限与确定性抖动不变。
- 窗口只约束每日周期复查：新增作品的首次直接检查、`work_link_check_scan_callback` 的首次检查恢复均不受创建时间限制；已合法预订、因抖动延迟到窗口外才消费的消息仍允许执行。
- 超过窗口的作品保留最后 `link_status`、`last_http_status`、`last_checked_at`、`check_error_code`、`resolved_url`/`canonical_url`、连续失败数与 `next_check_at`，不再进入每日周期复查；不批量改写存量数据。
- 无数据库结构变化、无 Alembic migration、无新队列或调度任务；不修改链接检查代理、防火墙与 deadline 签名协议。

## 前端影响

- 创建/导入弹窗关闭后列表展示「待检查」直至首次检查成功；`checking`/`unknown` 只在「全部」结果中出现，状态筛选下拉仍只传 `normal|invalid`；`link_check_queued=false` 不代表创建失败，也不表示链接无效。

## 验证

实际执行并全部通过（Windows PowerShell 使用 `backend\.venv\Scripts\python.exe`；自动化测试使用 SQLite、Stub broker、fake fetch/mock HTTP，不访问公网或真实平台）：

```powershell
# 专项：配置与链接检查/创建/维护（Windows 下必须带工作区 --basetemp）
backend\.venv\Scripts\python.exe -m pytest -q `
  backend\tests\test_config.py `
  backend\tests\geo_monitoring\test_work_citation_tracking_api.py `
  backend\tests\geo_monitoring\test_work_link_checker.py `
  backend\tests\geo_monitoring\test_work_citation_projection_maintenance.py `
  --basetemp .pytest-tmp\work-link-recheck
# → 352 passed（含窗口配置 45 天边界测试）

# 完整监测回归
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring `
  --basetemp .pytest-tmp\work-link-recheck
# → 2509 passed, 259 skipped（0 failed）
```

覆盖场景：`WORK_TRACKING_LINK_CHECK_RECHECK_WINDOW_DAYS` 默认 30、覆盖值 45 与非法值 0/366；窗口天数按配置取值（45 天边界纳入、窗口外排除），不写死 30；手工新增/批量导入初始 `checking`（待检查）；直接投递失败后作品已提交、保持 `checking`、`link_check_queued=false` 且恢复扫描可补派；`checking`/`normal` 第一次 404/410 保持原状态、第二次 `invalid`；瞬时失败前两次保持原状态、第三次 `unknown`；`unsafe_url` 立即 `invalid`；403 等可达响应从 `checking`/`unknown`/`invalid` 恢复 `normal` 并清零失败数；每日周期复查仅派发 `created_at >= 维护边界 - 窗口天数`（左闭）的到期作品、窗口外作品不预订且状态与 `next_check_at` 不变；从未完成首次检查的 2020 年老作品仍由恢复扫描选中；token CAS 丢失（UPDATE 零行）不发送任何消息；周期消息仍携带维护日期/时区、确定性抖动与候选上限不变；每日投影维护其他分支回归通过。
