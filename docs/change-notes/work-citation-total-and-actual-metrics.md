# 作品引用追踪总引用与实际引用双口径

- 分支：`dev-feat/zzy-reference_and_citation_indicators`
- 涉及接口：`/api/geo-monitoring/projects/{project_id}/citation-tracking` 下 `summary`、
  `works`、`works/{work_id}`、`works/{work_id}/citations`、`works/{work_id}/trend`、
  `works/export`；`/api/v1/geo-monitoring` 兼容前缀同步。
- 涉及报告：竞争周期报告第 3 章、周报 2.6 历史引用冻结快照、周报运营复盘作品事实。

## 变更摘要

作品引用改为“总引用包含实际引用”的双口径：

- **总引用**：上传作品 URL / 有效别名与 `geo_observation_citation` 匹配即成立，不限制
  `is_citation`。
- **实际引用**：上述匹配结果中只统计 `is_citation=true`。
- 原有对应出参字段名称、位置、类型保持不变，含义改为总口径；实际口径以原字段前加
  `actual_` 输出。不新增 `total_citation_count`，不建平行参考事件表。
- 事件唯一键保持 `(work_id, observation_id)`：同一作品同一回答无论命中多少来源、多少别名、
  是否同时有 true/false，最多形成一个总事件和一个实际事件。
- 两套指标共用同一 `query_scope`（平台、业务时间、项目时区、左闭右开边界、冻结 Run
  范围）。作品数、Prompt 数、天数均在目标统计范围重新精确去重，不能把日桶或平台小计
  直接相加。
- 采集适配器与原始 `is_citation` 语义不变；其他监测 KPI、信源分析、情感证据与生成域采样
  口径不变。

## 接口契约变化

### GET `/summary`

| 原字段（改为总口径） | 新增实际口径 |
| --- | --- |
| `overview.cited_work_count` | `overview.actual_cited_work_count` |
| `overview.citation_count` | `overview.actual_citation_count` |
| `overview.citing_prompt_count` | `overview.actual_citing_prompt_count` |
| `source_performance[].cited_work_count` | `source_performance[].actual_cited_work_count` |
| `source_performance[].citation_count` | `source_performance[].actual_citation_count` |
| `data_scope.has_citation_data` | `data_scope.actual_has_citation_data` |

库存类 `tracked_work_count`、`period_tracked_work_count`、`published_work_count` 不变。

### GET `/works`

`items[].citation_summary` 原字段改为总口径，同位置新增：

- `actual_citation_count`
- `actual_citing_prompt_count`
- `actual_first_cited_at` / `actual_last_cited_at`
- `platforms[].actual_citation_count`
- `actual_citing_prompts_preview`
- `actual_remaining_prompt_count`

`data.total` 仍为作品库存分页总数，不增加 `actual_total`。

### GET `/works/{work_id}`

`citation_summary` 保持既有结构（仍无 `citation_count` / `actual_citation_count`），新增：

- `actual_citing_prompt_count`
- `actual_first_cited_at` / `actual_last_cited_at`
- `platforms[].actual_citation_count`
- `actual_citing_prompts_preview` / `actual_remaining_prompt_count`
- `actual_citation_days`

`citation_days` 改为全历史总引用天数，`actual_citation_days` 为全历史实际引用天数；
两者均不受本次时间/平台筛选影响。

### GET `/works/{work_id}/citations`

| 字段 | 变化 |
| --- | --- |
| `total` | 原实际匹配回答数 → 全部匹配回答数 |
| `actual_total` | 新增；整个查询范围的实际引用匹配回答数（不是当前页行数） |
| `items[]` | 全部匹配回答分页，一回答一行 |
| `items[].matched_citations` | 全部匹配来源（不再只含 true） |
| `items[].matched_citations[].is_citation` | 新增原始 true/false 事实标记 |

同一回答同时命中 true/false 来源时放在同一个 `matched_citations` 数组；同一 citation 经
多条别名重复连接只展示一次。`unavailable` 时 `total` 与 `actual_total` 均为 `null`。

### GET `/works/{work_id}/trend`

`items[]` 原字段改为总口径，新增：

- `actual_citation_count`
- `actual_citing_prompt_count`
- `actual_matched_citation_count`

日粒度 Prompt 数只保证单日内去重；跨日/跨平台精确去重看概览或作品摘要。零值补齐与
`unavailable` 返回空数组的既有语义不变。

### GET `/works/export`

两张工作表、原列名与顺序全部保留，新增列追加在原列之后：

- `作品汇总`（+6 列）：实际引用次数、实际引用问题数、首次实际引用时间、末次实际引用时间、
  实际引用平台、实际引用问题预览。
- `引用明细`（+4 列）：实际命中引用链接、实际引用标题、实际引用证据、是否实际引用。
  原命中链接/标题/证据改为全部匹配来源；实际三列只展示真实匹配子集并彼此对应。

新增单元格继续执行公式注入转义；`unavailable` 时统计单元格为空，不写 0。

## 数据库与投影

- `geo_work_citation_event` 新增 `actual_matched_citation_count`（NOT NULL），总/实际都按
  `citation_id` 去重。
- `geo_work_citation_daily` 新增 `actual_citation_count`、`actual_matched_citation_count`、
  `actual_daily_citing_prompt_count`、`actual_first_cited_at`、`actual_last_cited_at`；
  无实际事件时两个实际时间为 `NULL`。
- `geo_work_citation_work_projection_state` 新增 `completed_projection_version` 与
  `coverage_through_at`：区分“当前请求算法版本”与“上一次成功快照版本/扫描上界”。
- 来源 URL 哈希与 legacy URL 两项部分索引移除 `is_citation=true` 谓词，覆盖 true/false
  全部来源；SQLite 与 PostgreSQL 同步。
- Alembic 迁移：`geo_monitoring_0068`（文件
  `20261114_0071-geo_monitoring_0068_work_citation_total_actual_metrics.py`）。
  旧事件/日桶 actual 值初始化为各自旧实际字段；旧成功状态
  `completed_projection_version` 初始化为旧版本，`coverage_through_at` 保持 `NULL`；
  不把旧 Run/Event/Daily/WorkState 版本直接改成 2。
- `CURRENT_WORK_CITATION_PROJECTION_VERSION` 升为 2。旧版本投影不会被读取层宣称为新口径
  完整快照，只作为 stale 诊断。

## 报告与冻结快照

- 竞争周期报告第 3 章新增 `actual_cited_work_count`、`actual_citation_count`、
  `actual_citation_rate`、作品/样例 `actual_citation_count` 等；总引用叙述明确“总引用包含
  仅参考来源”。
- 周报 2.6 快照 `WORK_CITATION_HISTORY_SCHEMA_VERSION` 升为 `2.0`：作品卡片新增
  `actual_citation_count`、`actual_last_cited_at`、`actual_citing_platforms`、
  `actual_question_count/questions`，允许总引用 > 0、实际引用 = 0 的仅参考作品。
- V1 历史快照继续按 `1.0` 解码，原字段、原值、原实际引用口径与规范 hash 不变；强制再生
  复用父报告冻结版本与事实，缺失/损坏快照继续返回 `40923`，不回退实时历史查询。
- 周报运营复盘事实包 schema 升为 v2，新增 `actual_cited_work_count`、
  `actual_matched_answer_count`；范围 schema 不随本需求升级。

## 历史回填

改造既有 `backend/scripts/backfill_work_citation_projection.py`，不新增平行脚本：

- 保留 `--project-id`、`--run-id`、`--start-at`、`--end-at`、`--batch-size`、`--apply`、
  `--bootstrap-work-states`、`--resume-cursor`、`--max-candidates` 及原输出键。
- 新增 `--finalize-work-coverage`：仅 `--project-id` + 显式 `--start-at/--end-at`，禁止与
  `--run-id` 组合；全部批次与双口径对账成功后，逐作品通过状态服务受控发布成功版本和
  覆盖区间。覆盖上界取显式 end 与脚本冻结截止点的较早者。
- 新增输出键：`actual_raw_events`、`actual_stored_events`、`actual_event_mismatches`、
  `actual_daily_mismatches`、`work_coverage_finalized`、`work_coverage_conflicts`、
  `work_coverage_failed`、`coverage_start_at`、`coverage_through_at`、稳定
  `coverage_error_code`。
- 对账按 `(work_id, observation_id)` 键和数值比较，不只比较总行数；可识别“总事件数相等
  但 true/false 分布对调”。
- 范围内旧 `completed` Run 也重算；单个失败批次回滚，已提交批次保留；同参数重跑幂等。
- 存在有效租约、新请求、删除/purge、来源代次或别名指纹变化时不覆盖，计入冲突。
- 默认 dry-run 会执行模拟 DELETE/INSERT、日桶重建后回滚，不是纯只读检查。
- 单作品重试默认 30 天、批量脚本默认 180 天；显式 start/end 才代表真实历史范围。
- 历史来源事实缺失时如实报告，不猜测补造，不重新付费采集。

## 影响范围与验证

- 专项测试：
  `backend/tests/geo_monitoring/test_work_citation_projection_models.py`、
  `test_work_citation_total_actual_migration.py`、
  `test_work_citation_projection_service.py`、
  `test_work_citation_projection_state.py`、
  `test_work_citation_projection_maintenance.py`、
  `test_work_citation_projection_dispatch.py`、
  `test_work_citation_projection_api.py`、
  `test_work_citation_tracking_api.py`、
  `test_work_citation_projection_performance_contract.py`、
  `backend/tests/scripts/test_work_citation_projection_backfill.py`、
  `backend/tests/worker/test_work_citation_projection_actor.py`、
  `backend/tests/geo_monitoring/reports/` 下作品引用与周报事实/再生专项、
  `backend/tests/test_migrations.py`、`test_migration_roundtrip.py`、
  `test_migration_baseline.py`。
- 完整回归结果见交付说明；PostgreSQL 临时表、并发与索引查询计划需在隔离 PostgreSQL
  环境执行，SQLite 通过不能替代。
- 生命周期、操作手册、README、`.env.example`、Docker 与部署说明无新增开关或配置项；
  生产实施步骤更新见 `docs/geo-monitor/作品引用追踪生产环境实施说明.md`。
- 前端专项接口文档已同步：
  `docs/geo-monitor/作品引用追踪前端对接接口文档.md`。
- 监测总文档 `docs/API接口文档.md`、`docs/原型功能_API映射整合精简版.md` 与
  `docs/change-notes/_integration-log.md` 由集成阶段统一同步，本功能分支不直接修改。
