# change-note：legacy-schema-contract（旧 Schema 物理清理）

> 状态：**已完成**（Task 0-8 全部完成；测试环境 0031 演练证据待 Step 5 结果补充）
> 分支：`dev-restructure/zzy-restructure_all_schema_and_service_logic`
> 日期：2026-08-05

## 一、背景与目标

物理删除旧 Schema（12 张 legacy 表）并重命名情感表，使 **Observation 事实矩阵成为唯一事实来源**。代码先完成读写归零（Task 1-6），0031 迁移负责物理删除（Task 7），生产数据迁移在部署阶段统一执行（Task 8 重定义）。

## 二、契约变化清单

### 1. query-tasks 接口恒空存根

- `GET .../query-tasks`（`list_query_tasks`）与 `retry_failed_tasks` 保留但恒返回空列表，`QueryTaskStatus` 枚举保留用于筛选参数兼容。
- 前端契约不变；数据层面 `geo_query_task` 在 0031 后物理删除。

### 2. GEO_FACT_WRITE_ENABLED 配置删除

- 新 Schema 下 Observation 写路径为唯一权威，开关已移除：`.env.example`、`core/config.py`、`tests/test_config.py` 同步删除。
- 存量 `.env` 中该键会被忽略（config 不再读取），无启动错误。

### 3. stop_monitoring 响应字段改名与语义漂移

- `affected_observation_count`：语义从「受影响的旧 query_task 数」漂移为「受影响的 Observation 行数」；字段名同步变更（原 `affected_query_task_count`）。

### 4. 0031 破坏性迁移（12 DROP + 1 RENAME）

- DROP：`geo_answer_citation`、`geo_answer_brand_result`、`geo_answer_reasoning`、`geo_answer_provider_brand_ranking`、`geo_brand_sentiment_extraction`、`geo_brand_sentiment_phrase`、`geo_answer`、`geo_query_task`、`geo_metric_snapshot`、`geo_platform_analysis`、`geo_source_stat`、`geo_prompt_competitiveness`。
- RENAME：`geo_observation_sentiment_phrase` → `geo_brand_sentiment_phrase`（列与约束不变，`ck_/uq_/ix_geo_observation_sentiment_phrase_*` 名称保留）。
- **downgrade 抛 `NotImplementedError`**（破坏性迁移，恢复=从备份恢复）。因此：downgrade 集成测试与 0011 迁移的旧断言失效，`test_migration_roundtrip.py` 已同步。
- 部署守卫（Jenkinsfile / Jenkinsfile.prod）采集检查由 `geo_query_task WHERE status='running'` 改为 `geo_observation WHERE status='running'`。

### 5. 生产回填脚本恢复并适配（Task 8）

- Task 6 曾删除 `scripts/backfill_observation_facts.py` 与 `services/observation_fact_backfill.py`（前提：回填已完成）。用户部署工作流需要在新代码上运行回填，**已恢复并适配**：旧表读改为 SQLAlchemy Core（独立 MetaData，不注册迁移检查），公共接口（`backfill_projects`/`BackfillOptions`/`BackfillReport`/`map_task_to_observation_status`）不变。
- `scripts/verify_backfill_observation_facts.py`（只读对账）**不恢复**（对账能力由 backfill 报告内置）。
- **部署完成后删除**这两个恢复文件（见部署手册第 6 步），并在 `_integration-log.md` 记录删除。

## 三、部署手册（生产数据迁移时序）

> 时序：**测试环境验证 → 合并 main → 同步代码 → 回填数据 → 0031 表迁移 → 部署服务 → 清理脚本**。生产表结构变更只在测试环境验证通过后执行。

### 0. 测试环境验证（用户执行）

1. 测试库备份。
2. `alembic upgrade head`（应用 0031）。
3. 核对：12 张旧表不存在；`geo_brand_sentiment_phrase` 存在且列/约束与迁移前 `geo_observation_sentiment_phrase` 一致；`alembic_version = geo_monitoring_0031`。
4. 空库初始化：`scripts/init_geo_monitoring.sql` 初始化后 `alembic upgrade head` 为 no-op。
5. 若需回滚：从备份恢复（0031 无 downgrade）。

### 1. 合并 main 并同步生产代码

- 合并 `dev-restructure/zzy-restructure_all_schema_and_service_logic` 到 main；部署目录同步新代码（磁盘更新，服务未重启或已停）。

### 2. 备份

- 备份数据库（含旧表数据——回填的数据源）+ 报告目录。

### 3. 数据回填（新代码上运行）

- 先 dry-run 审阅计划（只读）：

  ```bash
  cd backend
  PYTHONIOENCODING=utf-8 PYTHONUTF8=1 .venv/bin/python scripts/backfill_observation_facts.py \
    --project-ids 196,198,199,200 \
    --run-ids "196:69,71,73,76,79;198:72,75,77,78;199:80;200:81" \
    --dry-run
  ```

- 审阅 `=== dry-run 计划 ===` 输出（每个 run 的 tasks/answers/citations/expected_query_count/contains_brand_missing/task_mismatch），确认无风险 Run 后实跑：

  ```bash
  PYTHONIOENCODING=utf-8 PYTHONUTF8=1 .venv/bin/python scripts/backfill_observation_facts.py \
    --project-ids 196,198,199,200 \
    --run-ids "196:69,71,73,76,79;198:72,75,77,78;199:80;200:81"
  ```

- 核对 `=== 回填结果 ===`：成功/跳过/失败；`对账全部通过：True`；退出码 0。
- 注：`--run-ids` 分组 key 为项目 ID（`项目ID:run1,run2`），最终与 `--project-ids` 取交集；非终态 task 按失败观测处理（`task_not_terminal:*`）。

### 4. 0031 表结构迁移

- 执行 `alembic upgrade head`（应用 0031：12 DROP + 1 RENAME，同一事务）。
- 迁移后核对：旧表不存在；`geo_brand_sentiment_phrase` 存在；`alembic_version = geo_monitoring_0031`。

### 5. 部署服务

- 部署新代码并重启服务；确认部署守卫（无 running Observation）通过。

### 6. 清理

- 删除 `backend/scripts/backfill_observation_facts.py` 与 `backend/app/geo_monitoring/services/observation_fact_backfill.py`，在 `_integration-log.md` 记录。

## 四、测试

- 迁移专项：`test_expand_schema_compatibility.py`（3 个 Contract 0031 测试）、`test_migration_baseline.py`（EXPECTED_MIGRATIONS 追加）、`test_migration_roundtrip.py`（删旧断言）、`test_deployment_contract.py`（守卫断言，23 passed）。
- 回填专项：`test_observation_fact_backfill.py`（恢复+Core 适配，23 passed；含引用撞号回归、provider-only scope 包含判定、reasoning 映射）。
- 全量回归（Task 8 后最终态）：`backend/tests` **1869 passed / 244 skipped / 0 failed**（204s，SQLite + Stub + mock + Fake LLM）；`git diff --check` 干净。

## 五、生命周期 / README / 配置影响

- 采集任务生命周期：`docs/采集任务生命周期说明.md` 已整体改写为 Observation 单一事实流程（query-task 概念下线，采集工作单元为 Observation/Attempt；旧路径压缩为历史数据回填说明）。
- README：已更新（异步运行/路由标注/采集队列/GEO_FACT_WRITE_ENABLED 删除/Contract 完成段落改写）。
- `.env.example`：GEO_FACT_WRITE_ENABLED 已删除。
- 部署守卫：Jenkinsfile / Jenkinsfile.prod 采集检查改查 `geo_observation`（prod 变体移除 `is_deleted` 过滤，因该列不存在）。
- 数据库文档三份同步（final review 阻塞项）：
  - `docs/geo-platform_schema.sql`：替换为 0031 空库转录（与 `scripts/init_geo_monitoring.sql` 逐字一致，28 表 + rename + alembic_version=0031）。
  - `docs/ER图.md`：重写为当前 28 表（删 8 旧实体，补 Observation 事实族与 geo_id_segment 等），事实矩阵关系线标注「逻辑关系（无外键）」。
  - `docs/PostgreSQL远程建表操作文档_无需部署代码.md`：目标版本 0024→0031、表数 27→28、6.3 清单换新表；附录删 geo_query_task / geo_answer 族 / 4 张分析快照表 / A.11 整节，A.3 重写为采集域与事实矩阵、A.4 并入 geo_platform_insight 与 geo_id_segment、A.14 关系树重写。
