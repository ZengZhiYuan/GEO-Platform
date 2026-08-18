# AI 对话记录默认最新 Run

## 契约变化

GET /projects/{project_id}/conversation-questions 不传 run_id、start_at、end_at 时，从全历史有效回答改为最新合格监测 Run 的有效 Observation 回答。顶层 data.run_id 为该 Run，data.data_scope.mode=latest_run。

## 时间筛选

- 不传 run_id、传任一时间边界：按项目时区选择窗口内兼容合格 Run，data_scope.mode=compatible_cohort；无命中返回空结果且不回退。
- 传 run_id：固定该 Run，按 Observation.collected_at 裁剪回答，data_scope.mode=single_run。

## 原型影响

AI 对话记录页默认只展示最新批次；前端读取 data_scope，并用行内 items[].run_id 请求详情以保持同一批次。

## 测试

以下命令均为 backend\.venv\Scripts\python.exe 实际执行：

- 基线：`-m pytest -q backend/tests/geo_monitoring/test_conversations_api.py -k conversation_observation_period_data_scope_and_export` → PASS（1 passed）
- Red-Green 失败证据：`-m pytest -q backend/tests/geo_monitoring/test_conversations_api.py -k default_uses_latest_eligible_run`
  - 旧实现（路由未改动前）：FAIL，`assert data["run_id"] == seeded["run2_id"]` → `assert None == 3`（无参数默认返回全历史，run_id 为 None）
  - 路由接入统一 scope 后（未加 data_scope 修正前）：FAIL，`assert 'single_run' == 'latest_run'`（数据已收敛到最新 Run，但 mode 标签仍为 single_run）
  - 完成修复后：PASS
- 现有路径回归：`-m pytest -q backend/tests/geo_monitoring/test_conversations_api.py -k "conversation_observation_period_data_scope_and_export or single_run_filters_collected_at or empty_period_does_not_fall_back"` → PASS（3 passed，含新增单 Run 时间窗与空窗不回退用例）
- 合格性回归（Codex 审核补充）：`-m pytest -q backend/tests/geo_monitoring/test_conversations_api.py -k "skips_ineligible_latest_run or empty_when_no_eligible_run"` → PASS（2 passed：最新 Run 运行中/完整性失败被跳过并返回最近合格 Run；无合格 Run 时返回 200 空 latest_run scope 且 excluded_integrity_failed_run_count=1，不回退历史数据）
- 会话接口完整文件：`-m pytest -q backend/tests/geo_monitoring/test_conversations_api.py` → PASS（15 passed, 30 skipped，skip 为既有废弃 Answer/QueryTask 用例）
- 分析缓存专项：`-m pytest -q backend/tests/geo_monitoring/test_analytics_cache.py` → PASS（34 passed），确认主表仍经 shared scope builder（_build_conversation_questions_from_scope）而非公共 API wrapper

## 其他影响

answers 与 export 默认语义不变；无数据库迁移、配置、README、生命周期和部署影响。
