# 指定项目小红书作品引用标题匹配

**日期：** 2026-12-10

**范围：** 监测域作品引用追踪、投影、导出与报告取数。

## 1. 功能摘要

为配置项目的小红书作品新增整理后标题精确匹配：同一篇文章使用不同链接形式时，不再要求
URL 或 URL 哈希相同。仅当项目在配置中、追踪作品来源为小红书、采集引用来源也为小红书时
进入标题分支；其他组合继续使用原 URL 精确匹配。

- 标题整理只做全角 ASCII/全角空格转半角、首尾空白去除、连续空白压缩；保留大小写、
  标点、emoji、数字、词序和单个词间空格，不截断、不模糊匹配。
- 进入标题分支后，标题为空、不相等或存在同名歧义均不命中，不回落 URL。
- 同一项目、NULL 安全相同租户内，整理后标题只对应一篇未删除小红书作品时才允许命中；
  多篇同名作品暂不自动归属。
- `quoted_text` 不参与匹配，继续按原方式保存、展示和导出。
- 作品 URL 仍用于入库去重、展示、验活与别名管理；标题命中不会写入新的 URL 别名。

## 2. 配置

新增 `WORK_CITATION_XHS_TITLE_MATCH_PROJECT_IDS`（`.env.example` 默认空）：

```dotenv
# 英文逗号分隔项目 ID；留空表示所有项目使用现有 URL 规则。
WORK_CITATION_XHS_TITLE_MATCH_PROJECT_IDS=
```

空/全空白关闭；合法重复 ID 去重；非正整数、超出有符号 BIGINT 范围或非空列表中的空项
在 Settings 构造阶段直接报错，不静默忽略。配置沿用 `Nacos > 进程环境变量 > .env >
默认值` 优先级，API、投影 Worker、报告 Worker、Scheduler 与回填脚本必须一致。

**只修改配置不会自动切换历史统计。** 进程期望规则与数据库登记目标不一致时，引用统计
返回 `matching_policy_mismatch`；目标已登记但重建未发布时返回
`matching_rebuild_pending`。两者均为 `query_scope.status=unavailable`、
`calculated_period=null`，引用计数为 `null`，趋势/证据为空；作品库存和链接状态保持原契约。

## 3. 接口与契约变化

- 未新增 API 路径、入参或分页字段。
- 引用证据 `matched_citations[].matched_alias_type` 新增枚举值 `title`；原
  `submitted/redirect/canonical` 语义不变。`title` 表示小红书标题命中，不代表新增 URL
  别名；数据库 `geo_tracked_work_url_alias.alias_type` 仍只保存原三种。
- `query_scope.reason` 新增 `matching_policy_mismatch`、`matching_rebuild_pending`。
  前端如对枚举做穷尽判断需接入；本次不修改页面。
- 新报告内部冻结元数据新增 `matching_policy={code,generation}`（只记录已发布代次，
  不进入报告正文）；旧 V1/V2 快照解引用、规范 hash 与父快照复用保持不变。
- 周报运营事实包 schema 从 2 升为 3，根对象增加 `matching_policy`；通用作品引用投影
  版本仍为 2。

## 4. 数据库迁移

新增 Alembic revision `geo_monitoring_0070`
（`backend/alembic/versions/20261210_0073-geo_monitoring_0070_xhs_title_matching.py`，
父版本 `geo_monitoring_0069`）：

- `geo_tracked_work.title_match_value`、`geo_observation_citation.title_match_value`
  可空 TEXT 派生值；原 `title` 不变。
- `geo_work_citation_project_projection_state` 增加
  `matching_policy_code`（`url_v1`/`xhs_title_v1`，默认 `url_v1`）、
  `matching_generation`、`matching_published_generation`（默认 0），并增加规则枚举与
  `0 <= published <= generation` 约束。
- 部分索引：引用 `(substr(title_match_value,1,128), observation_id)`；作品
  `(project_id, substr(title_match_value,1,128), id)`。前缀只帮助查找，匹配与唯一性
  比较完整标题。
- 结构迁移不回填大表标题；历史派生值由回填脚本分批补齐。生产 PostgreSQL 并发建索引，
  应用回滚默认不 downgrade 数据库。

## 5. 历史回填与规则切换

复用 `backend/scripts/backfill_work_citation_projection.py`，原参数和输出键保持不变：

| 参数 | 说明 |
| --- | --- |
| `--backfill-title-values` | 检查/回填作品与合格 Run 范围内引用的标题派生值；补充可确定的缺失来源域名并报告 `unknown_sources`；默认 dry-run |
| `--switch-matching-policy {url_v1,xhs_title_v1}` | 目标规则必须与当前进程配置一致；默认 dry-run；成功重建、审计零差异后才发布 |
| `--expected-matching-generation N` | switch apply 必填；N 来自最新 dry-run 的当前代次 |

两种新模式都要求 `--project-id` 与显式带时区起止时间、`start < end <= 当前时刻`，
与 `--run-id`、bootstrap、finalize 互斥；只有显式 `--apply` 写库。switch 输出新增
`matching` 对象，包含前后规则、代次、派生值/空标题/未知来源/同名组统计、前后预期
事件与覆盖区间，以及审计差异和发布结果。

部署顺序、同名组后台自动恢复与回切步骤见
[作品引用追踪生产环境实施说明 §11](../geo-monitor/作品引用追踪生产环境实施说明.md)。

## 6. 同名组变化

新增/导入、删除、批量 URL 修改和链接检查导致来源域名进入/退出小红书时，在同一事务内：

- 先锁项目匹配控制行，再按 `work_id` 升序锁受影响作品；
- 比较完整旧/新同名组，只在既有作品可匹配性变化时增加 `matching_generation`；
- 登记受影响作品（`matching_changed`，P2）与候选 Run（旧事件与原始来源并集）；
- 窗口取旧事件、旧任务窗口与候选 Run 的最早时间，不缩短历史范围；
- 旧任务 token/请求代次失效，提交后由现有 Dispatcher 派发；每日维护在发现未发布代次
  且审计零差异时自动发布，不新增平行 Scheduler，不要求人工反复运行脚本。

链接状态不佳、软删除、其他租户或非小红书同名作品按设计规则参与/不参与唯一性判断。

## 7. 验证

- 新增/扩展：`test_work_citation_matching.py`、`test_work_citation_xhs_title_migration.py`、
  `test_work_citation_projection_service.py`、`test_work_citation_projection_state.py`、
  `test_work_citation_projection_api.py`、`test_work_citation_tracking_api.py`、
  `test_work_citation_projection_backfill.py`、报告专项与配置/Nacos 测试。
- 覆盖：配置严格性、标题整理、来源边界、同 URL 不同/空标题不回落、同名组与筛选隔离、
  多来源总/actual 去重、增加/删除同名成员、180 天以前历史、零结果旧日桶清理、
  dry-run 零写入、重复 apply、规则/匹配/事实代次竞争、旧 V1/V2 快照 hash、V3 元数据、
  跨接口不可用契约、标题命中证据与 XLSX 导出一致性、后台维护自动发布。
- PostgreSQL 并发/索引计划与隔离迁移验证需在已确认的一次性测试库执行；
  缺少 `MIGRATION_TEST_DATABASE_URL` 时单列未执行项，不以 SQLite 通过代替。

## 8. 影响文件（主要）

- `backend/app/core/config.py`、`.env.example`
- `backend/app/geo_monitoring/models.py`、`observation_models.py`
- `backend/app/geo_monitoring/services/work_citation_matching.py`、
  `work_citation_tracking.py`、`work_citation_projection.py`、
  `work_citation_projection_state.py`、`work_citation_projection_read.py`、
  `work_citation_projection_maintenance.py`、`work_link_checker.py`、
  `fact_normalization.py`、`collection.py`
- `backend/app/geo_monitoring/work_citation_schemas.py`
- `backend/app/geo_monitoring/reports/competitive_periodic_work_citation_history.py`、
  `competitive_periodic_work_citations.py`、`weekly_operations_facts.py`
- `backend/scripts/backfill_work_citation_projection.py`
- 新增 `backend/alembic/versions/20261210_0073-geo_monitoring_0070_xhs_title_matching.py`
- `README.md`、`docs/geo-monitor/作品引用追踪前端对接接口文档.md`、
  `docs/geo-monitor/作品引用追踪生产环境实施说明.md`

## 9. 已知边界

- 标题相同不等于文章身份相同；本期只能避免已登记同名作品之间的自动多重归属，无法
  排除站内未登记同名文章。
- 标题改写、采集方截断、或无法确认小红书来源时可能漏记；不通过模糊匹配或引文推断补齐。
- `unknown_sources` 仅为 NULL 域名且无法从已保存 URL 本地解析的历史引用；不联网展开短链，
  也不凭 `site_name=小红书` 或 AI 平台代码判定来源。
