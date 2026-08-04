# 四个项目历史数据回填 Observation 事实（生产）

**日期：** 2026-08-04

**状态：** 已确认（用户逐节批准）

**分支：** dev-restructure/zzy-restructure_all_schema_and_service_logic

**目标项目：** project_id 196、198、199、200（脚本 `--project-ids` 参数）

## 1. 背景与目标

统一事实模型（迁移 `geo_monitoring_0029`）已创建 `geo_observation` 等新表，
原设计文档（`2026-07-30-prompt-filter-unified-fact-model-design.md`）明确"不回填旧数据"。
本次用户确认改变决策范围：对 **4 个项目（196/198/199/200）** 做**生产正式回填**，
使其历史 Run 的确定性数据在新事实模型页面可见。

**目标：** 提供幂等、可审计的运维脚本 `backend/scripts/backfill_observation_facts.py`，
把目标项目的"已完成"历史 Run 回填为核心事实集，通过既有完整性门禁
（`fact_integrity_status=passed`）发布；"不遗漏"以数量对账报告验收。

**已确认决策：**

| 项 | 决策 |
| --- | --- |
| 目的与环境 | 生产正式回填 |
| Run 范围 | 仅已完成 Run（status/analysis_status 均终态） |
| 表范围 | 核心事实集（见 §2），不含 attempt/sentiment/insight |
| 不遗漏口径 | 数量对账（Run 级 + 回答/引用逐条对应），门禁 passed |
| 实现路线 | 方案 A：复用新归一化管线重算 |

## 2. 范围

**入选 Run：** `is_deleted=false AND status IN ('completed','partial_success')
AND analysis_status IN ('completed','partial_success')`，且该 Run 尚无
observation 事实（已回填的跳过；`--rebuild` 时重建）。

**覆盖表（写入）：**

| 表 | 数据来源 |
| --- | --- |
| `geo_observation` | 旧 `geo_query_task` + `geo_answer`（逐 task 一条） |
| `geo_observation_citation` | 旧 `geo_answer_citation` 直映射 |
| `geo_observation_brand` | 由归一化管线重算（不拷贝旧值） |
| `geo_brand_identity` / `geo_brand_identity_alias` | 复用 brand_facts 仓库从当前品牌配置构建 |
| `geo_run_brand_scope` | `freeze_run_brand_scope` 冻结 |
| `geo_observation_analysis_state` | 归一化管线写入 |
| `geo_monitor_run` | stamp `fact_schema_version` / `normalization_version` / `metric_version` / `brand_scope_version`，置 `fact_integrity_status=passed` |

**不回填：** `geo_collection_attempt`、`geo_observation_sentiment_phrase`、
`geo_platform_insight`（旧数据无完整对应物，非核心事实集）。

**不改动：** 旧表一律只读，不 drop、不 rename、不 update。

## 3. 方案选择

**方案 A（选定）：复用新归一化管线重算。**

- 品牌事实由 `normalize_run_observation_facts` 生成，与生产新 Run 同一代码路径，
  口径完全一致（Top1/3/10 提及门槛、provider 排名合并、本地相对排名）。
- ID 由 `next_segment_ids` 从环境 namespace 分配，与新 Run 同源。
- 完整性门禁（`validate_run_fact_integrity` + `publish_run_after_integrity_check`）
  直接复用，生产已验证。
- 历史页面上展示的数值会与新 Run 语义一致而非历史原值——符合
  CALCULATION_VERSION 3 已作废旧值的既定方向。

**方案 B（未选）：SQL 直接拷贝旧值。** 保留历史原值，但把旧口径
（未提及品牌也计入排名）带进新页面，与新 Run 不一致；且 provider 排名
"逐名行 → 每品牌最佳排名"的合并逻辑需在 SQL 重写，出错面大。

## 4. 数据映射（旧 → 新）

| 旧表字段 | 新表字段 | 说明 |
| --- | --- | --- |
| `geo_query_task`（逐条） | `geo_observation`（一条 task 一条） | 必须逐 task 建，保证总数 = `expected_query_count`，完整性门禁才能通过 |
| `geo_answer.raw_text` / `normalized_text` / `raw_response_json` | `raw_text` / `normalized_text` / `raw_response_json` | 直映射 |
| `geo_answer.model_name` / 三个 tokens / `latency_ms` / `collected_at` | 同名字段 | 直映射 |
| `geo_answer.page_screenshot_url` / `provider_sentiment` | 同名字段 | 直映射 |
| `geo_answer_reasoning` | `reasoning_summary` / `reasoning_content` | 直映射（旧 reasoning 表内容写入 observation） |
| `geo_query_task.request_json` | `contains_brand` | 复用 `read_contains_brand_snapshot`，与生产取值同源 |
| — | `contains_brand_match_json` | 置 `NULL`（旧数据无证据结构，字段可空） |
| task 状态 | `status` / `is_valid` | success → `success` / `is_valid=True`；failed/cancelled → 对应状态 / `is_valid=False`（无回答的 task 建无文本 observation，镜像新管线矩阵语义） |
| `geo_answer_citation` | `geo_observation_citation` | 字段直映射 + `next_segment_ids`；预写入后由管线重读复用（source_type 已冻结，不触发 LLM 分类） |
| `geo_brand` / `geo_brand_alias` | `geo_brand_identity` / `geo_brand_identity_alias` | 复用 `_get_or_create_identity` / `_ensure_identity_aliases`，`normalization_version=1` |
| — | `geo_run_brand_scope` | `freeze_run_brand_scope` 冻结（自动计算 `brand_scope_version`） |
| `geo_answer_brand_result` + `geo_answer_provider_brand_ranking` | `geo_observation_brand` | **不拷贝**，由 `normalize_observation_brand_facts` 重算（方案 A 核心） |
| — | `geo_observation_analysis_state` | 管线自动写 brand / citation analyzer 状态 |

**Run 版本字段 stamp：** `fact_schema_version=1`、`normalization_version=1`、
`metric_version=1`、`brand_scope_version`（freeze 时计算）。在调用
`normalize_run_observation_facts` **之前** stamp——该函数对
`fact_schema_version != CURRENT_FACT_SCHEMA_VERSION` 的 Run 直接返回。

## 5. 回填流程（单 Run）

```text
1. 预检：入选条件 + 无既有 observation（--rebuild 除外）
2. 品牌身份：确保 project 的 BrandIdentity / Alias 存在（复用仓库函数）
3. stamp Run 版本字段
4. 建 Observation：逐 query_task 一条（字段映射 + contains_brand 快照 + ID 分配）
5. 建 ObservationCitation：旧 answer_citation 直映射预写入
6. normalize_run_observation_facts(run_id)  ← 生产同款管线
   → 重算品牌事实、复用引用分类、写 analysis_state
7. validate_run_fact_integrity(run_id)
8. passed → publish_run_after_integrity_check（status=passed）
9. 输出该 Run 对账报告
```

**失败语义：** 任一步失败，该 Run 所在事务整体回滚（不含独立提交的
analysis_state 失败态，沿用管线既有语义），计入"失败"列表，可单独重跑。

## 6. 幂等与安全

- **事务边界：** 每 Run 一个事务；默认跳过已有事实的 Run。
- **`--rebuild`：** 先删该 Run 既有 observation / 子事实再重建，重复执行结果一致。
- **`--dry-run`：** 只读执行 1–9 的规划部分（不写库），输出每 Run 计划行数、
  预计 ID 数、对账预期，供生产执行前人工审阅。
- **生产前备份数据库**（AGENTS.md 要求），脚本只 INSERT 新表 + 更新 run 版本字段，
  不碰旧表。
- **ID：** `next_segment_ids` 从生产环境 `ID_SEGMENT_NAMESPACE` 号段分配，
  12 位严格十进制，与 staging 导入的互迁命名空间契约一致；与旧表自增 ID 无冲突。

## 7. 验收：数量对账（"不遗漏"）

脚本最终报告逐项通过才算迁移完成：

| 对账项 | 规则 |
| --- | --- |
| Run 级总数 | 新 observation 数 == 旧 query_task 数 == `run.expected_query_count` |
| 成功回答 | 旧 answer 数 == status=success 的 observation 数（逐 Run） |
| 引用 | 新 citation 行数 == 旧 answer_citation 行数 |
| 品牌事实 | 每 observation 的 brand analyzer=success；配置品牌范围全覆盖（由门禁 `CONFIGURED_BRAND_FACT_COVERAGE_MISMATCH` 保证；品牌行数不做新旧一一比对——重算口径本来就会变） |
| 门禁 | 每 Run `fact_integrity_status=passed` |
| 全局 | 目标 Run 集合 == 回填成功 Run 集合（无遗漏 Run） |

品牌事实为何不比新旧行数：重算后 `is_mentioned` 依当前别名口径，行数可能增减，
属预期。"不遗漏"保证回答级数据一条不丢（observation / citation 逐条对应），
品牌事实靠完整性门禁覆盖校验兜底。

## 8. 脚本形态

- 位置：`backend/scripts/backfill_observation_facts.py`
- 参数：`--project-ids 196,198,199,200`、`--dry-run`、`--rebuild`、
  `--run-ids 123,456`（指定单个或多个 Run 重跑，可与 `--rebuild` 组合）
- 启动模式复用 `backfill_provider_brand_rankings.py` 惯例：
  `sys.path` 引导 + `app.core.database.SessionLocal` + argparse
- 最终报告：成功 / 跳过 / 失败 计数 + 每 Run 对账明细；失败 Run 清单与原因，
  可用 `--run-ids` 单独重跑

## 9. 测试

- **映射纯函数单测**：task 状态 → observation 状态 / is_valid 映射、字段直映射、
  `contains_brand` 快照读取（缺 key 时的严格失败语义按既有
  `read_contains_brand_snapshot` 行为）。
- **SQLite 端到端冒烟**：构造一个旧模型 Run 的完整夹具
  （query_task + answer + citation + brand_result + provider_ranking + run 终态）
  → 执行脚本（dry-run 不写库，实跑写库）→ 断言对账全绿、门禁 passed、
  幂等重跑结果一致。
- **生产验证**：dry-run 报告人工审阅 → 备份 → 实跑 → 对账报告确认
  （数据库在目标环境执行，需用户显式授权）。

## 10. 文档与影响

- 新脚本 + 本设计文档；无接口 / 字段 / 错误码 / 页面覆盖契约变化，
  不新增 change-note；如执行，建议在 `docs/change-notes/_integration-log.md`
  追加一行执行记录（时间、项目、Run 数、对账结果）。
- 不影响采集 / 分析 / 报告既有生命周期；不触发旧表聚合改动。
- 前端无改动。

## 11. 明确不在范围

- 不回填 `geo_collection_attempt` / `geo_observation_sentiment_phrase` / `geo_platform_insight`
- 不迁移失败或未分析的 Run
- 不做全字段逐行 diff 对账（按用户确认取数量对账）
- 不删除旧表、不修改旧表数据
- 不改变新 Run 采集 / 归一化 / 指标管线本身
