# 作品引用追踪数据库设计说明

> 文档状态：索引优化后当前实现基线
> 更新日期：2026-08-08
> 对应迁移：`geo_monitoring_0038` 作品结构扩展、`geo_monitoring_0039` 现有事实表与复检排序并发索引
> 事实来源：当前 Alembic 迁移、SQLAlchemy ORM 与自动化测试

> 文档入口见 [README.md](./README.md)，优化实施与延期决策见 [`DATABASE_OPTIMIZATION_PLAN.md`](./DATABASE_OPTIMIZATION_PLAN.md)。本文件描述优化后的代码与迁移设计；公共数据库尚未执行迁移。

## 1. 目标与范围

本设计支持“登记已发布作品，并判断这些作品是否被 AI 回答引用”。数据库只保存作品库存、作品 URL 别名以及监测侧已经产生的引用事实，不新增第二套采集结果或引用事件事实表。

本次涉及三张表：

| 表 | 变更类型 | 职责 |
| --- | --- | --- |
| `geo_tracked_work` | 新建 | 保存项目内正在追踪的作品主档、发布信源和链接检查状态 |
| `geo_tracked_work_url_alias` | 新建 | 保存一篇作品的提交、跳转和 Canonical URL，用于精确匹配 |
| `geo_observation_citation` | 扩展 | 在现有 AI 引用事实上增加版本化 URL 匹配键 |

不新增 `work_citation_event` 表。引用事件在查询时由作品别名与合格 Observation Citation 确定性连接得到，避免复制事实、重复计数和重跑同步问题。

## 2. 逻辑关系

```mermaid
erDiagram
    GEO_MONITOR_PROJECT ||--o{ GEO_TRACKED_WORK : "project_id"
    GEO_TRACKED_WORK ||--|{ GEO_TRACKED_WORK_URL_ALIAS : "work_id"
    GEO_TRACKED_WORK_URL_ALIAS }o--o{ GEO_OBSERVATION_CITATION : "URL version + hash + exact URL"
    GEO_OBSERVATION ||--o{ GEO_OBSERVATION_CITATION : "observation_id"

    GEO_TRACKED_WORK {
        bigint id PK
        bigint project_id
        varchar title
        text source_url
        text normalized_url
        integer url_match_version
        varchar url_match_hash
        varchar normalized_domain
        varchar link_status
        boolean is_deleted
    }

    GEO_TRACKED_WORK_URL_ALIAS {
        bigint id PK
        bigint project_id
        bigint work_id
        varchar alias_type
        text url
        text normalized_url
        integer url_match_version
        varchar url_match_hash
        boolean is_deleted
    }

    GEO_OBSERVATION_CITATION {
        bigint id PK
        bigint observation_id
        text url
        text normalized_url
        integer url_match_version
        varchar url_match_hash
        boolean is_citation
    }
```

这些是应用层逻辑关系。项目当前约定不为这些关系新增数据库外键和级联删除；服务层必须同时校验 `project_id`、`tenant_id` 和软删除状态。

## 3. 公共字段

两张新表继承项目 `BaseModel`，实际包含以下公共字段：

| 字段 | PostgreSQL 类型 | 可空 | 默认值 | 说明 |
| --- | --- | --- | --- | --- |
| `id` | `BIGINT` | 否 | 数据库自增 | 主键 |
| `created_at` | `TIMESTAMP` | 否 | `now()` | 创建时间 |
| `updated_at` | `TIMESTAMP` | 否 | `now()` | 最近更新时间 |
| `deleted_at` | `TIMESTAMP` | 是 | `NULL` | 软删除时间 |
| `is_deleted` | `BOOLEAN` | 否 | `false` | 软删除标记 |
| `tenant_id` | `BIGINT` | 是 | `NULL` | 租户隔离字段；鉴权开启时由服务写入 |
| `created_by` | `BIGINT` | 是 | `NULL` | 创建操作人 |
| `updated_by` | `BIGINT` | 是 | `NULL` | 最近更新操作人 |

数据库时间统一使用项目当前的无时区存储约定，API 边界负责时区转换。

## 4. `geo_tracked_work` 作品主表

### 4.1 用途

一行代表项目内一篇追踪作品。它是页面作品列表、作品详情、信源排行、链接状态及导出的库存主数据。

### 4.2 业务字段

| 字段 | PostgreSQL 类型 | 可空 | 默认值 | 说明 |
| --- | --- | --- | --- | --- |
| `project_id` | `BIGINT` | 否 | 无 | 所属监测项目 |
| `title` | `VARCHAR(255)` | 否 | 无 | 作品标题，服务层去除首尾空白并校验非空 |
| `source_url` | `TEXT` | 否 | 无 | 用户提交的主 URL，用于“原文”跳转 |
| `normalized_url` | `TEXT` | 否 | 无 | 按当前算法规范化后的主 URL |
| `url_match_version` | `INTEGER` | 否 | `1` | URL 规范化算法版本 |
| `url_match_hash` | `VARCHAR(64)` | 否 | 无 | `normalized_url` 的 SHA-256 十六进制值 |
| `normalized_domain` | `VARCHAR(255)` | 否 | 无 | 规范化发布域名；检查前取提交 URL 域名 |
| `source_name` | `VARCHAR(255)` | 是 | `NULL` | 发布站点名称；展示时为空则回退域名 |
| `source_type` | `VARCHAR(50)` | 否 | `other` | 八类发布信源 code |
| `source_classifier_version` | `VARCHAR(50)` | 是 | `NULL` | 信源分类版本审计值 |
| `published_at` | `TIMESTAMP` | 是 | `NULL` | 从受控网页元数据确定性提取的发布时间 |
| `published_at_source` | `VARCHAR(20)` | 是 | `NULL` | 发布时间来源 |
| `link_status` | `VARCHAR(20)` | 否 | `checking` | 链接检查状态 |
| `last_http_status` | `INTEGER` | 是 | `NULL` | 最近一次 HTTP 状态码 |
| `last_checked_at` | `TIMESTAMP` | 是 | `NULL` | 最近一次检查完成时间 |
| `next_check_at` | `TIMESTAMP` | 是 | `NULL` | 下次允许检查时间，也是任务租约到期依据 |
| `link_check_dispatch_token` | `VARCHAR(32)` | 是 | `NULL` | Scheduler 原子投递令牌；Actor 只消费当前令牌，过期消息不得抢占新租约 |
| `consecutive_failures` | `INTEGER` | 否 | `0` | 连续失败次数，用于状态阈值 |
| `check_error_code` | `VARCHAR(64)` | 是 | `NULL` | 稳定且脱敏的检查错误码 |
| `resolved_url` | `TEXT` | 是 | `NULL` | 最近一次通过安全校验的最终跳转 URL |
| `canonical_url` | `TEXT` | 是 | `NULL` | 最近一次接受的同站点 Canonical URL |

### 4.3 枚举约束

`link_status`：

- `checking`：待检查或已领取检查任务。
- `normal`：最近检查结果可用。
- `invalid`：达到确定性失效阈值。
- `unknown`：暂时无法确认，仍可继续追踪引用。

`source_type`：

- `ota_travel`
- `government_official`
- `enterprise_official`
- `news_media`
- `content_social`
- `local_life`
- `encyclopedia_qa`
- `other`

`published_at_source` 允许为空，非空时只能为 `json_ld`、`open_graph`、`html_meta`、`article_record`。

数据库还约束 `url_match_version > 0`、`consecutive_failures >= 0`。

### 4.4 索引

| 索引 | 字段与条件 | 用途 |
| --- | --- | --- |
| `uq_geo_tracked_work_active_url_hash` | 唯一 `(project_id, url_match_version, url_match_hash) WHERE is_deleted=false` | 防止项目内活跃作品 URL 重复；软删除后允许重新添加 |
| `ix_geo_tracked_work_project_created` | `(project_id, is_deleted, created_at, id)` | 作品列表默认排序和分页 |
| `ix_geo_tracked_work_project_status_created` | `(project_id, link_status, is_deleted, created_at)` | 按链接状态筛选 |
| `ix_geo_tracked_work_project_domain` | `(project_id, normalized_domain, is_deleted)` | 发布信源聚合与检索 |
| `ix_geo_tracked_work_recheck` | PostgreSQL：`(next_check_at ASC NULLS FIRST, id) WHERE is_deleted=false`；SQLite：等价默认升序 | 覆盖 Scheduler 的首次优先、到期过滤及稳定排序；不再使用未参与扫描条件的 `link_status` 作为首列 |

唯一索引只以哈希做并发兜底。服务层在哈希命中后仍比较完整 `normalized_url`，理论哈希碰撞不得被当作重复作品。

## 5. `geo_tracked_work_url_alias` URL 别名表

### 5.1 用途

一篇作品可能同时存在用户提交地址、HTTP 跳转后地址和网页 Canonical 地址。别名表将这些地址统一映射到一个 `work_id`，AI 引用其中任意受信地址时都能归到同一作品。

### 5.2 业务字段

| 字段 | PostgreSQL 类型 | 可空 | 默认值 | 说明 |
| --- | --- | --- | --- | --- |
| `project_id` | `BIGINT` | 否 | 无 | 冗余项目范围，用于租户安全连接和索引 |
| `work_id` | `BIGINT` | 否 | 无 | 逻辑关联 `geo_tracked_work.id` |
| `alias_type` | `VARCHAR(20)` | 否 | 无 | 别名来源类型 |
| `url` | `TEXT` | 否 | 无 | 发现时的原始 URL |
| `normalized_url` | `TEXT` | 否 | 无 | 规范化 URL |
| `url_match_version` | `INTEGER` | 否 | `1` | URL 规范化算法版本 |
| `url_match_hash` | `VARCHAR(64)` | 否 | 无 | 规范化 URL 的 SHA-256 |
| `discovered_at` | `TIMESTAMP` | 否 | 无 | 此别名被接受的时间 |

`alias_type` 只能为：

- `submitted`：用户手工或 Excel 提交的 URL。
- `redirect`：链接检查后的最终跳转 URL。
- `canonical`：页面声明且通过安全校验的 Canonical URL。

### 5.3 索引

| 索引 | 字段与条件 | 用途 |
| --- | --- | --- |
| `uq_geo_tracked_work_alias_active_hash` | 唯一 `(project_id, url_match_version, url_match_hash) WHERE is_deleted=false` | 同项目一个活跃 URL 只能归属一篇作品 |
| `ix_geo_tracked_work_alias_work` | `(work_id, is_deleted, alias_type, id)` | 查询作品全部别名及软删除 |
| `ix_geo_tracked_work_alias_match` | `(project_id, url_match_version, url_match_hash, work_id) WHERE is_deleted=false` | 与引用事实进行覆盖匹配 |

新增作品时，作品主记录与 `submitted` 别名在同一事务写入。删除作品时，主记录及全部活跃别名在同一事务软删除。

## 6. `geo_observation_citation` 扩展

该表是既有 AI 回答引用事实表，本次只新增：

| 字段 | PostgreSQL 类型 | 可空 | 默认值 | 说明 |
| --- | --- | --- | --- | --- |
| `url_match_version` | `INTEGER` | 是 | `NULL` | URL 无效或不是 HTTP(S) 时为空 |
| `url_match_hash` | `VARCHAR(64)` | 是 | `NULL` | 规范化 URL 的 SHA-256 |

新增部分索引：

```text
ix_geo_observation_citation_match_hash_observation
(url_match_version, url_match_hash, observation_id)
WHERE is_citation = true AND url_match_hash IS NOT NULL

ix_geo_observation_citation_legacy_url_observation
(substr(normalized_url, 1, 256), observation_id)
WHERE is_citation = true
  AND url_match_version IS NULL
  AND url_match_hash IS NULL
  AND normalized_url IS NOT NULL
```

legacy 分支先比较 256 字符前缀候选，再比较完整 `normalized_url`；前缀表达式把 PostgreSQL B-tree 索引项控制在安全大小，多字节长 URL 不会阻断迁移或后续事实写入，完整比较仍保证确定性。

选择可空字段的原因：

- 迁移对旧版本应用保持向后兼容。
- 添加字段时不要求一次性重写全部历史数据。
- 无效 URL、非 HTTP(S) URL 无法生成合法匹配键。
- 历史数据通过独立、可重复执行的脚本分批回填。

## 7. URL 匹配设计

匹配键计算过程：

```text
原始 URL
  → 校验 http/https、主机和长度
  → 主机名小写并转 IDNA
  → 去除默认端口
  → 去除 fragment
  → 保留路径大小写和查询参数原始顺序
  → normalized_url
  → SHA-256
  → (url_match_version=1, url_match_hash)
```

查询时先使用版本和哈希缩小候选集，再比较完整 `normalized_url`，不以标题、域名或相似文本推断引用。

一条引用事实匹配到同一作品的多个别名时，按 `(work_id, observation_id)` 去重，因此同一 AI 回答引用同一作品多个 URL 只计一次作品引用事件。

## 8. 数据写入与生命周期

### 8.1 新增作品

1. 校验项目归属和租户。
2. 校验并规范化 URL，计算版本和哈希。
3. 检查批次内及项目内活跃 URL 是否重复。
4. 同一事务写入 `geo_tracked_work`。
5. 同一事务写入 `submitted` 类型别名。
6. 任一行失败时整个手工批次或 Excel 导入回滚。

新增事务不进行外部 HTTP 请求。

### 8.2 链接检查

1. 短事务原子领取到期作品并设置租约。
2. 释放数据库事务后，通过受控网络路径访问 URL。
3. 对最终 URL、Canonical、DNS/IP 和站点边界执行安全校验。
4. 新短事务写回状态、元数据及被接受的别名。

外部网络等待不得占用数据库长事务。

### 8.3 软删除

- `geo_tracked_work.is_deleted=true` 并记录 `deleted_at`。
- 同一事务软删除该作品全部活跃别名。
- 不删除 `geo_observation_citation`，因为它属于监测事实。
- 部分唯一索引只约束活跃记录，因此删除后允许重新登记相同 URL。

### 8.4 引用事实写入与回填

- 新采集成功和事实规范化路径直接写入版本化 URL 匹配键。
- 历史事实由 `backfill_observation_citation_url_hash.py` 按 ID 游标分批回填。
- dry-run 不写数据库；`--apply` 才提交。
- 回填只处理 `is_citation=true` 且匹配键为空的事实，可重复执行。

## 9. 查询与统计口径

引用查询必须同时满足：

- 作品及别名属于当前项目、当前租户且未软删除。
- Observation 属于当前项目、时间和平台范围。
- Observation 成功、有效、完整性门禁通过且事实版本兼容。
- Citation 的 `is_citation=true`。
- URL 版本、哈希和完整规范 URL 精确一致。

作品库存指标不受时间筛选影响；引用次数、被引用作品、引用问题和首次引用时间受时间与平台筛选影响。列表先分页作品，再只聚合当前页，避免全量作品加载和应用层分页。

## 10. 迁移设计与公共环境影响

### 10.1 优化后的索引决策

- `geo_tracked_work` 的 PostgreSQL 复检索引已调整为 `(next_check_at ASC NULLS FIRST, id) WHERE is_deleted=false`，与 Scheduler 的过滤和排序一致。
- 既有 `geo_observation_citation` 的版本化哈希索引与历史空哈希 `normalized_url` 兜底索引均在独立 revision 中并发创建，避免普通 DDL 长时间阻塞采集写入。
- 公共库迁移前仍必须评估引用表大小、锁等待、磁盘空间与复制延迟；不得在发布时临时手改 migration。
- 模糊搜索和页码分页保持当前行为，等待 PostgreSQL 压测达到触发阈值后再优化。

迁移链：

```text
geo_generate_0004
  → geo_monitoring_0036
  → geo_monitoring_0037（已发布：PromptSet 结构指纹）
  → geo_monitoring_0038（作品引用字段、新表、约束与新表索引）
  → geo_monitoring_0039（哈希/历史 URL 并发索引、复检 NULL 排序索引及冲突测试库兼容保护）
```

`upgrade` 执行顺序：

1. `0037` 给 `geo_prompt_set` 增加 `schema_fingerprint`，其已发布身份保持不变。
2. `0038` 给 `geo_observation_citation` 增加两个可空匹配字段，并创建 `geo_tracked_work`、`geo_tracked_work_url_alias` 及其约束和新表索引。
3. `0039` 在既有引用表并发创建版本化哈希索引和历史空哈希 URL 索引，并将 PostgreSQL 复检索引并发替换为 `next_check_at ASC NULLS FIRST, id`，与 Scheduler 排序完全一致；字段保护用于兼容曾执行冲突草稿 revision 的测试库。

迁移不执行历史数据回填，不删除、重命名或收紧现有字段。旧版本应用可以忽略新增字段和表。

公共数据库的主要风险是既有大表上的索引扫描。两个索引已拆入 `geo_monitoring_0039`，使用 Alembic autocommit block、PostgreSQL `CREATE INDEX CONCURRENTLY IF NOT EXISTS`、3 秒锁超时和 30 分钟语句超时；执行前仍须在低峰期核对表规模、长事务、锁等待、磁盘空间及复制延迟，并由唯一发布负责人操作。

## 11. 发布、回填与回滚

推荐顺序：

1. 保持 `WORK_CITATION_TRACKING_ENABLED=false`。
2. 备份数据库，确认没有并发迁移和重型采集任务。
3. 执行 `alembic heads`，要求单一 `geo_monitoring_0039` head；`0037` 为既有 PromptSet 指纹，作品引用由 `0038` / `0039` 提供。
4. 先审核 `alembic upgrade head --sql`，再由负责人执行正式迁移。
5. 部署对应后端代码，使新引用开始双写匹配键。
6. 执行历史回填 dry-run、备份、`--apply` 和二次 dry-run。
7. 完成数据对账与查询验收后开启功能总开关。
8. 链接检查继续保持关闭，直到受控代理和容量验收完成。

故障时优先关闭功能总开关和链接检查开关，然后回滚应用。新增结构和已回填数据保留，不默认 downgrade。

`downgrade` 会删除两张作品表、引用匹配索引和两个新增字段，可能永久丢失作品库存与匹配数据，只能在完成备份、确认数据影响和明确维护窗口后执行。

## 12. 验收 SQL（只读）

确认迁移版本：

```sql
SELECT version_num FROM alembic_version;
```

确认新增表：

```sql
SELECT table_name
FROM information_schema.tables
WHERE table_schema = 'public'
  AND table_name IN ('geo_tracked_work', 'geo_tracked_work_url_alias')
ORDER BY table_name;
```

确认引用表字段：

```sql
SELECT column_name, data_type, is_nullable
FROM information_schema.columns
WHERE table_schema = 'public'
  AND table_name = 'geo_observation_citation'
  AND column_name IN ('url_match_version', 'url_match_hash')
ORDER BY column_name;
```

确认索引：

```sql
SELECT tablename, indexname
FROM pg_indexes
WHERE schemaname = 'public'
  AND indexname IN (
    'ix_geo_observation_citation_match_hash_observation',
    'uq_geo_tracked_work_active_url_hash',
    'ix_geo_tracked_work_project_created',
    'ix_geo_tracked_work_project_status_created',
    'ix_geo_tracked_work_project_domain',
    'ix_geo_tracked_work_recheck',
    'uq_geo_tracked_work_alias_active_hash',
    'ix_geo_tracked_work_alias_work',
    'ix_geo_tracked_work_alias_match'
  )
ORDER BY tablename, indexname;
```

确认复检索引字段顺序和部分条件：

```sql
SELECT indexdef
FROM pg_indexes
WHERE schemaname = 'public'
  AND indexname = 'ix_geo_tracked_work_recheck';
```

预期定义包含：

```text
(next_check_at NULLS FIRST, id) WHERE (is_deleted = false)
```

数据一致性审计：

```sql
SELECT COUNT(*) AS orphan_aliases
FROM geo_tracked_work_url_alias a
LEFT JOIN geo_tracked_work w ON w.id = a.work_id
WHERE a.is_deleted = false
  AND (w.id IS NULL OR w.is_deleted = true);

SELECT COUNT(*) AS project_mismatches
FROM geo_tracked_work_url_alias a
JOIN geo_tracked_work w ON w.id = a.work_id
WHERE a.project_id <> w.project_id;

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

三项结果都应为 `0`。发布观测脚本同步输出 `orphan_alias_count`、`alias_project_mismatch_count` 和 `missing_submitted_alias_count`；严格预检模式下非零值进入阻断告警。

回填后检查仍缺少匹配键的真实引用：

```sql
SELECT COUNT(*) AS remaining_without_match_key
FROM geo_observation_citation
WHERE is_citation = true
  AND url IS NOT NULL
  AND (url_match_version IS NULL OR url_match_hash IS NULL);
```

最后一条结果不强制为零：无法规范化的历史 URL 会继续为空，应结合回填脚本输出的 `invalid` 样本审计。

## 13. 实现位置

- ORM：`backend/app/geo_generate/models.py`、`backend/app/geo_monitoring/observation_models.py`
- Alembic：`backend/alembic/versions/20260810_0038-geo_monitoring_0038_work_citation_tracking.py`
- 并发索引：`backend/alembic/versions/20260810_0039-geo_monitoring_0039_work_citation_match_index.py`
- URL 规范化：`backend/app/geo_monitoring/services/citation_urls.py`
- 引用查询：`backend/app/geo_generate/services/work_citation_tracking.py`
- 链接检查：`backend/app/geo_generate/services/work_link_checker.py`
- 历史回填：`backend/scripts/backfill_observation_citation_url_hash.py`
