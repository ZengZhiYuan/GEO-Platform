# 作品引用追踪数据库优化解决方案

> 文档状态：P1 索引与迁移优化已实施；回填 dry-run 和一致性审计已完成，P2 等待备份、正式回填及查询计划证据
> 更新日期：2026-08-08
> 适用范围：作品引用追踪 `geo_monitoring_0038`、`geo_monitoring_0039` 及其查询、调度链路
> 前置事实：当前 `.env` 连接公共测试库，未经负责人确认不得执行迁移、回填或真实写入测试

> 文档边界：本文是数据库优化的分阶段方案和实施记录，其中测试数字对应各阶段当时的验证结果。当前状态与最近验证汇总见 [README.md](./README.md)，当前结构以 ORM、Alembic 迁移和 [DATABASE_DESIGN.md](./DATABASE_DESIGN.md) 为准。

## 1. 目标

在不改变作品引用追踪产品口径、不形成第二引用事实源、不影响其他团队发版的前提下，优化当前数据库设计的索引匹配、迁移锁风险和历史 URL 兼容查询，并为未来规模增长预留可验证的升级路径。

本方案遵循：

- 先用证据确认问题，再调整迁移或索引。
- 迁移一旦被任一共享环境执行，不得重写原 revision。
- 数据库只做向后兼容扩展；功能总开关默认关闭。
- 公共测试库和生产库由唯一发布负责人执行迁移。
- 任何新索引都必须对应真实查询和 `EXPLAIN (ANALYZE, BUFFERS)`。
- 应用回滚不默认 downgrade 数据库。

## 2. 当前结论

三表设计总体成立，不需要推翻：

| 对象 | 结论 |
| --- | --- |
| `geo_tracked_work` | 继续作为作品库存和链接状态主表 |
| `geo_tracked_work_url_alias` | 继续作为提交、跳转和 Canonical URL 的统一匹配入口 |
| `geo_observation_citation` | 继续作为唯一引用事实源，只扩展版本化 URL 匹配键 |
| 引用事件 | 继续实时确定性连接，不新增 `work_citation_event` 第二事实表 |

需要优先优化的是索引和迁移方式，而不是重新拆表。

### 2.1 2026-08-08 实施结果

- 已将 PostgreSQL ORM 与 `geo_monitoring_0039` 中 `ix_geo_tracked_work_recheck` 调整为 `(next_check_at ASC NULLS FIRST, id) WHERE is_deleted=false`；SQLite 保留等价的默认 NULL-first 升序索引。
- 已将现有 `geo_observation_citation` 的哈希及历史 URL 匹配索引拆入 `geo_monitoring_0039`，使用 Alembic autocommit block、`CREATE INDEX CONCURRENTLY IF NOT EXISTS`、3 秒锁超时和 30 分钟语句超时。
- 已补充迁移契约测试、ORM 索引测试及 Scheduler 首次/到期/未来/软删除数据分布测试，并完成 Red-Green TDD。
- 已在发布观测聚合中增加三项只读一致性指标：孤儿别名、项目错配、缺少 submitted 别名；严格预检模式下非零值进入告警/阻断。
- 历史上曾经用户明确授权在公共测试库执行过冲突草稿编号 `0037/0038`；当前正式链保留已提交的 `0037` PromptSet 指纹，并由 `0039` 以幂等字段保护和 `IF NOT EXISTS` 索引修复该测试库。正式发布仍须先备份并核验实际 schema/revision。
- 已执行回填 dry-run：`scanned=6165`、`updated_or_updatable=6165`、`invalid=0`、`remaining=6165`；尚未执行 `--apply`、Worker、Scheduler 或功能启用。
- 三项一致性审计均为 `0`；目标索引无无效状态。公共测试库当前没有追踪作品或别名，目标哈希索引扫描次数为 `0`，暂无代表性查询计划可用于触发 P2 改写。
- 历史 URL 兜底、模糊搜索和分页优化没有达到证据门槛，本轮保持现有行为。

## 3. 问题清单与优先级

| 优先级 | 问题 | 影响 | 建议 |
| --- | --- | --- | --- |
| P1 | 复检索引字段及 NULL 排序与 Scheduler 查询不匹配 | 作品增长后到期扫描可能退化为扫描、排序 | 已实施：PostgreSQL `(next_check_at ASC NULLS FIRST, id) WHERE is_deleted=false` |
| P1 | 在已有引用事实大表上普通创建索引 | 公共环境可能出现 DDL 锁等待和写入阻塞 | 已实施：拆分为 `geo_monitoring_0039` 并发索引迁移 |
| P2 | 哈希匹配与历史 URL 兜底使用 `OR` 连接 | 可能削弱索引选择并扩大连接成本 | 回填后压测；需要时改为 `UNION ALL` 或增加临时部分索引 |
| P2 | 标题/信源使用 `%keyword%` 模糊搜索 | 数据量大时普通 B-tree 无法加速 | 达到阈值后评审 `pg_trgm` GIN 索引 |
| P2 | `OFFSET/LIMIT` 深分页 | 页码很深时扫描丢弃行增加 | 达到阈值后改游标分页，不在第一期提前改契约 |
| P2 | 无数据库外键 | 理论上可产生别名孤儿或项目范围不一致 | 已增加只读一致性观测；保持项目约定，不立即加 FK |

## 4. P1-1：复检索引优化

### 4.1 证据

Scheduler 查询：

```sql
WHERE is_deleted = false
  AND (next_check_at IS NULL OR next_check_at <= :now)
ORDER BY next_check_at ASC NULLS FIRST, id
LIMIT :batch_size
```

当前索引：

```text
(link_status, next_check_at) WHERE is_deleted=false
```

查询没有 `link_status` 条件，并且排序还需要 `id`。当前索引的首列与过滤条件不一致，不能稳定覆盖到期扫描。

### 4.2 目标设计

将：

```text
ix_geo_tracked_work_recheck
(link_status, next_check_at) WHERE is_deleted=false
```

调整为：

```text
ix_geo_tracked_work_recheck
(next_check_at ASC NULLS FIRST, id) WHERE is_deleted=false
```

索引名可以保持不变，但字段定义必须在 ORM、Alembic 和迁移测试中保持一致。

### 4.3 验收

准备至少以下分布的脱敏测试数据：

- `next_check_at IS NULL` 的首次检查作品。
- `next_check_at <= now()` 的到期作品。
- `next_check_at > now()` 的未到期作品。
- `is_deleted=true` 的作品。

执行：

```sql
EXPLAIN (ANALYZE, BUFFERS)
SELECT id
FROM geo_tracked_work
WHERE is_deleted = false
  AND (next_check_at IS NULL OR next_check_at <= now())
ORDER BY next_check_at ASC NULLS FIRST, id
LIMIT 100;
```

验收关注：

- 返回集合和排序与修改前一致。
- 删除记录不进入结果。
- 计划能够使用新部分索引；若 PostgreSQL 因数据量小选择顺序扫描，应增加代表性数据后再判断。
- 扫描行数、排序内存和耗时不高于原设计。

## 5. P1-2：已有引用表索引的迁移风险

### 5.1 目标索引

```text
ix_geo_observation_citation_match_hash_observation
(url_match_version, url_match_hash, observation_id)
WHERE is_citation=true AND url_match_hash IS NOT NULL
```

该索引建立在已有 `geo_observation_citation` 上。普通 `CREATE INDEX` 会扫描现有表，并可能阻塞写入。

### 5.2 只读评估

负责人先在公共测试库执行：

```sql
SELECT
    pg_size_pretty(pg_total_relation_size('geo_observation_citation')) AS total_size,
    reltuples::BIGINT AS estimated_rows
FROM pg_class
WHERE relname = 'geo_observation_citation';
```

同时确认当前数据库迁移版本：

```sql
SELECT version_num FROM alembic_version;
```

### 5.3 决策树

#### 路径 A：作品引用结构迁移尚未在任何共享环境执行

允许修改尚未发布的迁移，但必须重新生成离线 SQL并完整测试。

- 新表上的索引继续在建表迁移中普通创建，因为表初始为空。
- 既有引用大表的索引根据规模二选一：
  - 数据规模小且维护窗口允许：保留普通索引，但必须在低峰执行并监控锁等待。
  - 数据规模大：从结构 migration 移出，新增后续 revision，使用 Alembic autocommit block 和 PostgreSQL concurrent index。

#### 路径 B：任一既有 revision 已在共享环境执行

禁止修改或覆盖已发布 revision；当前 `geo_monitoring_0037` 为 PromptSet 指纹，作品引用只能从 `0038` 起追加。

- 所有调整新增后续 migration。
- 若现有索引已经正确创建，不为形式重复重建。
- 若需要改为并发重建，必须先验证删除旧索引的收益和风险，并使用独立维护窗口。

### 5.4 并发索引实现约束

PostgreSQL `CREATE INDEX CONCURRENTLY` 不能在普通事务块中执行。实现时必须：

- 使用 Alembic `autocommit_block()`。
- 使用 `postgresql_concurrently=True`。
- downgrade 对应使用并发删除或明确维护窗口。
- 自动化测试仍需验证 SQLite 路径；PostgreSQL 专属参数不得破坏测试环境。
- 迁移失败后检查无效索引 `indisvalid=false`，不能直接假定可重跑。

## 6. P2-1：历史 URL 兜底连接优化（已实施索引保护）

当前逻辑：

```text
(citation.version = alias.version AND citation.hash = alias.hash)
OR
(citation.version IS NULL AND citation.hash IS NULL
 AND substr(citation.normalized_url, 1, 256)
     = substr(alias.normalized_url, 1, 256)
 AND citation.normalized_url = alias.normalized_url)
```

第二分支用于兼容历史未回填事实，不能在未完成数据验收前直接删除。

### 6.1 第一阶段

保持现有行为，先完成：

1. 回填 dry-run。
2. 数据库备份。
3. 分批 `--apply`。
4. 二次 dry-run，要求 `updated_or_updatable=0`。
5. 审计 `invalid` 是否均为无法规范化的历史 URL。
6. 获取概览、作品列表、首次引用排序和引用详情的 PostgreSQL 执行计划。

### 6.2 已实施保护与继续观测条件

`geo_monitoring_0039` 已并发创建 `(substr(normalized_url, 1, 256), observation_id)` 部分表达式索引，条件同时限定真实引用、版本/哈希为空和 URL 非空。256 字符前缀只用于索引候选，查询仍进行完整 URL 二次比较；这样避免多字节长 URL 超过 PostgreSQL B-tree 索引项上限。满足任一条件时再评估拆分查询：

- 标准 30 天概览冷查询 P95 超过 2 秒。
- 查询计划对 Citation 产生大范围顺序扫描。
- `OR` 条件导致哈希部分索引未被采用。
- 扫描行数明显高于合格 Observation/Citation 范围。

### 6.3 后续可选实现

优先顺序：

1. 将哈希分支与历史分支拆成 `UNION ALL`，外层按 `(work_id, observation_id)` 去重。
2. 当前已实施历史部分索引：

```text
(substr(normalized_url, 1, 256), observation_id)
WHERE is_citation=true
  AND url_match_hash IS NULL
  AND url_match_version IS NULL
  AND normalized_url IS NOT NULL
```

3. 当所有可匹配历史事实已经回填且不存在旧版本写入者时，再单独评审是否移除热路径兜底；不能与本次索引优化捆绑删除兼容行为。

## 7. P2-2：模糊搜索与分页的延期策略

### 7.1 模糊搜索

当前标题、信源名称和域名使用 `%keyword%`。第一期同步导出上限为 10,000 篇作品，在没有慢查询证据时不增加 `pg_trgm` 依赖。

满足以下条件再评审：

- 单项目活跃作品超过 50,000；或
- 模糊搜索 P95 超过 500ms；或
- 执行计划显示大范围顺序扫描并影响数据库负载。

届时可评估：

- `CREATE EXTENSION IF NOT EXISTS pg_trgm` 的环境权限。
- `title`、`source_name` 是否分别建立 GIN trigram 索引。
- `source_name OR normalized_domain` 是否拆查询，避免为低频字段堆叠索引。

### 7.2 深分页

当前 API 契约使用页码和 `OFFSET/LIMIT`，先保持不变。满足以下条件再设计游标分页：

- 单项目活跃作品超过 100,000；或
- 深页查询 P95 超过 1 秒；或
- 产品允许改变分页契约。

游标应至少包含稳定排序键 `(created_at, id)`；首次引用排序需要对应的聚合排序键，不能仅以作品 ID 游标代替。

## 8. 数据一致性审计

项目当前不新增数据库外键，因此上线验收增加以下只读检查。

别名孤儿：

```sql
SELECT COUNT(*) AS orphan_aliases
FROM geo_tracked_work_url_alias a
LEFT JOIN geo_tracked_work w ON w.id = a.work_id
WHERE a.is_deleted = false
  AND (w.id IS NULL OR w.is_deleted = true);
```

项目范围不一致：

```sql
SELECT COUNT(*) AS project_mismatches
FROM geo_tracked_work_url_alias a
JOIN geo_tracked_work w ON w.id = a.work_id
WHERE a.project_id <> w.project_id;
```

主记录缺少 submitted 别名：

```sql
SELECT COUNT(*) AS missing_submitted_alias
FROM geo_tracked_work w
WHERE w.is_deleted = false
  AND NOT EXISTS (
    SELECT 1
    FROM geo_tracked_work_url_alias a
    WHERE a.work_id = w.id
      AND a.project_id = w.project_id
      AND a.alias_type = 'submitted'
      AND a.is_deleted = false
  );
```

以上结果都应为 `0`。如果非零，先修复服务写入或数据，再讨论是否引入数据库外键。

## 9. 实施步骤

### 阶段 0：确认权限与状态

1. 不修改公共 `.env` 功能开关。
2. 不启动本地 Worker/Scheduler 连接公共测试库。
3. 负责人确认当前 revision 与实际表/索引状态；发现历史冲突草稿库时按 `0039` 兼容保护核验，不得手工改写 `alembic_version`。
4. 负责人提供脱敏表规模和允许的维护窗口。

### 阶段 1：Red-Green TDD

1. 添加迁移契约测试，断言 PostgreSQL 复检索引字段为 `next_check_at ASC NULLS FIRST, id`，部分条件为活跃记录。
2. 添加 Scheduler 数据分布测试，证明首次、到期、未来、软删除作品的选择和顺序。
3. 先运行测试并证明旧索引契约失败。
4. 最小修改 ORM 和尚未发布迁移，或新增后续迁移。
5. 运行专项测试转绿。

### 阶段 2：迁移安全验证

1. `alembic heads`：单一 head。
2. `alembic upgrade head --sql`：人工审核 SQL。
3. 在独立 PostgreSQL 副本执行 upgrade。
4. 验证表、字段、索引、约束和 downgrade 风险。
5. 记录迁移耗时、锁等待、CPU、IO 和引用表写入延迟。

### 阶段 3：查询压测

至少覆盖：

- Scheduler 首次检查和到期复查扫描。
- 7/30 天 summary。
- 作品普通分页和首次引用排序。
- 单作品引用明细分页。
- 回填前少量空哈希与回填后零可回填数据。

保存脱敏的 `EXPLAIN (ANALYZE, BUFFERS)`，禁止记录业务正文、URL、Token 或数据库密码。

### 阶段 4：公共测试库发布

1. 数据库备份。
2. 暂停并发迁移和重型任务。
3. 保持 `WORK_CITATION_TRACKING_ENABLED=false`。
4. 由唯一负责人执行迁移。
5. 部署对应后端。
6. 执行回填 dry-run、apply、二次 dry-run和一致性审计。
7. 验收 API、队列和慢查询后开启功能。

## 10. 测试与验收命令

Windows 下必须使用项目虚拟环境：

```powershell
backend\.venv\Scripts\python.exe -m pytest -q `
  backend\tests\test_migration_baseline.py `
  backend\tests\scheduler\test_schedule_jobs.py `
  backend\tests\geo_generate\test_work_citation_tracking_api.py `
  backend\tests\geo_generate\test_work_link_checker.py

backend\.venv\Scripts\alembic.exe -c backend\alembic.ini heads
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini upgrade head --sql
```

还必须执行：

- 本次修改 Python 文件 Ruff。
- `git diff --check`。
- `docs/geo-generate/作品引用追踪/2026-08-07-作品引用追踪/` 内部链接检查。
- 迁移副本环境实测；SQLite 自动化测试不能替代 PostgreSQL DDL 锁与执行计划验收。

## 11. 完成标准

- 复检索引与 Scheduler 查询字段、排序一致。
- Alembic 单一 head，迁移链无重复 revision。
- 已执行 migration 不被重写。
- 迁移前后业务结果一致，功能开关关闭时接口不开放。
- 历史空哈希兼容行为未被无证据删除。
- 公共测试库迁移耗时、锁等待和回填结果有记录。
- 三项一致性审计均为零。
- 专项自动化测试、Ruff、离线 SQL和文档检查通过。
- 未经用户明确指令，不提交或推送远程。

## 12. 可复制执行提示词

```text
请根据仓库 AGENTS.md 和
docs/geo-generate/作品引用追踪/2026-08-07-作品引用追踪/DATABASE_OPTIMIZATION_PLAN.md
实施作品引用追踪数据库优化。

边界：
1. 先检查当前分支、工作树、origin/test 差异和 Alembic heads，保护所有现有未提交修改。
2. 当前 .env 指向公共测试库；未经我明确确认，不得执行 alembic upgrade、回填、Worker、Scheduler 或任何真实数据库写入。
3. 保留已发布 `geo_monitoring_0037` 身份；作品引用使用新增 `0038/0039`，不得覆盖历史 migration。
4. 使用 Red-Green TDD，先添加失败测试证明复检索引与 Scheduler 查询不匹配，再做最小修复。
5. 将 PostgreSQL 复检索引调整为 `(next_check_at ASC NULLS FIRST, id) WHERE is_deleted=false`，并同步 ORM、Alembic、迁移契约测试和数据库设计文档。
6. 只读评估 geo_observation_citation 规模；没有负责人提供的 PostgreSQL 规模和维护窗口时，不擅自引入或执行 concurrent index。
7. 历史空哈希精确 URL 兜底不得直接删除；需要优化 OR 查询时，先提供 EXPLAIN 证据，再设计 UNION ALL 或临时部分索引。
8. 运行专项 pytest、本次文件 Ruff、alembic heads、upgrade head --sql、git diff --check 和文档链接检查。
9. 输出 findings-first 中文结果、实际测试命令与结果、仍需公共 PostgreSQL 验收的项目。
10. 未经我明确指令，不得 commit、push、创建远程分支或操作公共测试数据库。
```

## 13. 相关文档与实现

- 数据库设计：[`DATABASE_DESIGN.md`](./DATABASE_DESIGN.md)
- 总体设计：[`DESIGN.md`](./DESIGN.md)
- 规格：[`SPEC.md`](./SPEC.md)
- 结构迁移：`backend/alembic/versions/20260810_0038-geo_monitoring_0038_work_citation_tracking.py`
- 并发索引迁移：`backend/alembic/versions/20260810_0039-geo_monitoring_0039_work_citation_match_index.py`
- ORM：`backend/app/geo_generate/models.py`
- Scheduler：`backend/app/scheduler/jobs.py`
- 引用查询：`backend/app/geo_generate/services/work_citation_tracking.py`

## 14. 本轮验证记录

本轮先完成代码、SQLite/Stub 自动化测试和 Alembic 离线 SQL；经用户明确授权后，于 2026-08-08 对当前 `.env` 指向的公共测试 PostgreSQL 执行真实迁移。

- Red 阶段：ORM 与迁移索引契约按预期失败，Scheduler 数据分布 characterization 通过；一致性指标因字段缺失按预期失败。
- Green 阶段直接受影响回归：`42 passed`。
- 完整 `backend/tests/geo_generate`：`302 passed, 10 skipped`。
- 本次全部变更 Python 文件 Ruff：通过。
- Alembic：单一 `geo_monitoring_0039` head。
- `alembic upgrade head --sql`：离线 SQL 生成通过，包含 `(next_check_at ASC NULLS FIRST, id)` 优化索引和 `CREATE INDEX CONCURRENTLY`。
- 公共测试 PostgreSQL 历史记录：曾从 `geo_monitoring_0036` 升至冲突草稿 `0038`，引用事实表当时约 `9,431` 行、`144,351,232` 字节；该记录不再代表正式迁移链完成，必须在备份后执行当前 `0039` 兼容升级并重新核验字段、索引和 `alembic_version`。
- 迁移后核验：两张新表和两个可空匹配字段存在；`ix_geo_observation_citation_match_hash_observation` 为 `valid=true`、`ready=true`；等待锁为 `0`。未执行历史哈希回填，新表和历史哈希行均为 `0`，功能开关保持关闭。
- 回填 dry-run：`scanned=6165`、`updated_or_updatable=6165`、`invalid=0`、`remaining=6165`。正式回填仍等待数据库备份确认。
- 一致性审计：`orphan_alias_count=0`、`alias_project_mismatch_count=0`、`missing_submitted_alias_count=0`；目标索引无无效状态。
- P2 证据门槛：公共测试库当前追踪作品与别名均为 `0`，哈希索引扫描次数为 `0`，且最近一小时没有新引用事实写入；不能据此删除历史兜底或实施 `UNION ALL`、`pg_trgm`、游标分页。
- Scheduler 查询 `EXPLAIN (ANALYZE, BUFFERS)`：空表下返回 `0` 行、执行时间 `0.016ms`、共享命中 `6`、物理读取 `0`，计划包含顺序扫描和排序；由于没有代表性作品分布，该结果不构成索引失效证据，需在测试项目产生数据后复测。
