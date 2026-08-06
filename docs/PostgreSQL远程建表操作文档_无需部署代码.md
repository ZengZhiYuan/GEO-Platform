# PostgreSQL 远程建表操作文档（无需部署代码）

适用范围：GEO-Platform 后端当前 Alembic 迁移链，目标版本 `geo_monitoring_0031`（legacy-schema-contract 收敛后的最终 schema）。

本文档面向**尚未将项目代码部署到服务器、但已通过 Navicat 等工具连上远程 PostgreSQL** 的场景。你只需：

1. 在本地开发机生成建表 SQL 文件 `docs/geo-platform_schema.sql`（仓库中可能已有）；
2. 在 **Navicat 查询窗口** 中对该 SQL 执行一次；
3. 按本文档验收表结构与种子数据。

服务器上**不需要**安装本仓库、Python 或 Alembic。

与直接在服务器执行 Alembic 的方式不同：后者假设代码已部署到服务器并运行 `alembic upgrade head`；本文档以 **Navicat + 本地 SQL 文件** 完成建表。

---

## 1. 关于 `geo-platform_schema.sql` 的重要说明

### 1.1 文件中有什么

该文件由本地命令 `alembic upgrade head --sql` 生成，内容仅为 PostgreSQL **结构 DDL**，例如：

- `CREATE TABLE` / `CREATE INDEX` / `ALTER TABLE`
- 外键、唯一约束、检查约束
- `INSERT INTO geo_ai_platform` 默认平台种子数据
- `alembic_version` 版本记录

### 1.2 文件中没有什么（这是正常现象）

当前 Alembic 迁移**未定义** PostgreSQL 元数据注释，因此 SQL 中**不包含**：

- `COMMENT ON TABLE ...`
- `COMMENT ON COLUMN ...`

因此在 Navicat 中：

- **「设计表」里的「注释」列为空**，并不代表建表失败；
- 表名、字段名仍可从 SQL 或本文档 **附录 A** 对照理解；
- 若希望在 Navicat 里看到中文备注，需另行手工维护注释，或后续由 DBA 补充 `COMMENT ON` 语句（不影响应用运行）。

### 1.3 中文默认值/种子数据可能乱码

在 Windows 下生成 SQL 时，若终端编码不是 UTF-8，`geo_ai_platform.platform_name`、`geo_monitor_project.industry` 等中文内容可能出现乱码（如 `璞嗗寘` 而非 `豆包`）。

**处理方式（任选其一）：**

- 重新按第 3 节用 UTF-8 生成 SQL；或
- 建表完成后，在 Navicat 中执行第 5.2 节的修正 SQL。

---

## 2. 整体流程

```text
本地开发机                              你已通过 Navicat 连接的远程库
──────────                              ────────────────────────────
（可选）重新生成 geo-platform_schema.sql
  ↓
Navicat 打开该 SQL 并执行        ──→    空库 geo-platform 创建 28 张表
  ↓                                     写入 alembic_version
（可选）修正中文种子数据
  ↓
Navicat 查询窗口验收
  ↓
本地 .env 指向同一远程库，开始联调
```

建表过程**不依赖 Redis** 和 **Nacos**。本地生成 SQL 时，Alembic 会加载应用配置，需临时提供 `DATABASE_URL` 与 `REDIS_URL`（可为占位值，不要求数据库真实可达）。

---

## 3. Navicat 连接前置检查

你已完成 Navicat 连接时，执行建表前请确认：

| 检查项 | 说明 |
|--------|------|
| 连接可用 | Navicat 能正常打开目标连接，无超时或认证失败 |
| 目标数据库 | 选中待建表的库（下文示例库名为 `geo-platform`） |
| 空库 | `public` schema 下**尚无业务表**；若已有同名表，不要重复执行全量 SQL |
| 账号权限 | 当前用户能对 `public` schema 执行 `CREATE TABLE`；若无权限，请 DBA 执行授权 SQL（见 3.1） |

### 3.1 库名含连字符时的注意点

若数据库名包含 `-`（如 `geo-platform`），在 SQL 中须用**双引号**：

```sql
CREATE DATABASE "geo-platform" OWNER geo_app ENCODING 'UTF8';
```

Navicat 图形界面创建数据库时不受此限制；仅在手写 SQL 时需注意。

若库和用户尚未创建，可在 Navicat「查询」窗口用管理员账号执行：

```sql
CREATE USER geo_app WITH PASSWORD '<强密码>';
CREATE DATABASE "geo-platform" OWNER geo_app ENCODING 'UTF8';
GRANT ALL PRIVILEGES ON DATABASE "geo-platform" TO geo_app;

\c "geo-platform"
GRANT USAGE, CREATE ON SCHEMA public TO geo_app;
ALTER SCHEMA public OWNER TO geo_app;
```

> Navicat 若不支持 `\c`，请切换到 `geo-platform` 连接后再执行 `GRANT` 语句。

---

## 4. 本地生成或更新 SQL 文件（可选）

若 `docs/geo-platform_schema.sql` 已存在且迁移版本未变，可跳过本节，直接进入第 5 节。

### 4.1 前置条件

- 已克隆本仓库；
- 已安装 `backend/.venv` 及依赖。

```powershell
# Windows PowerShell，仓库根目录
python -m venv backend\.venv
backend\.venv\Scripts\python.exe -m pip install -r backend\requirements.txt
```

### 4.2 生成命令

请将 `<pgsql-host>`、`<URL编码后的密码>` 替换为实际值：

```powershell
chcp 65001 > $null
$env:PYTHONIOENCODING = 'utf-8'
$env:PYTHONUTF8 = '1'
$env:NACOS_ENABLED = 'false'
$env:DATABASE_URL = 'postgresql+psycopg2://geo_app:<URL编码后的密码>@<pgsql-host>:5432/geo-platform'
$env:REDIS_URL = 'redis://127.0.0.1:6379/0'

backend\.venv\Scripts\python.exe -m alembic -c backend\alembic.ini heads
backend\.venv\Scripts\python.exe -m alembic -c backend\alembic.ini upgrade head --sql 2>$null |
  Set-Content -Path docs\geo-platform_schema.sql -Encoding utf8
```

预期：

- `heads` 输出 `geo_monitoring_0031 (head)`；
- SQL 文件以 `BEGIN;` 开头、`COMMIT;` 结尾；
- 含 `INSERT INTO geo_ai_platform` 与 `geo_monitoring_0031` 版本更新。

---

## 5. 使用 Navicat 执行建表

### 5.1 执行步骤

1. 在 Navicat 左侧选中目标连接下的 **`geo-platform`** 数据库；
2. 菜单 **查询 → 新建查询**（或右键数据库 → **新建查询**）；
3. 点击 **打开** / **载入**，选择仓库文件 `docs/geo-platform_schema.sql`；
4. 确认脚本首尾为 `BEGIN;` 与 `COMMIT;`（整脚本在一个事务中，失败会整体回滚）；
5. 点击 **运行**（或 `F5` / `Ctrl+R`）；
6. 执行成功后，在左侧 **表** 节点上 **右键 → 刷新**。

### 5.2 修正 AI 平台中文名称（若出现乱码）

建表完成后，在 Navicat 查询窗口执行：

```sql
UPDATE geo_ai_platform SET platform_name = '豆包'    WHERE platform_code = 'doubao';
UPDATE geo_ai_platform SET platform_name = '通义千问' WHERE platform_code = 'qwen';
UPDATE geo_ai_platform SET platform_name = '腾讯元宝' WHERE platform_code = 'yuanbao';
UPDATE geo_ai_platform SET platform_name = 'DeepSeek' WHERE platform_code = 'deepseek';
UPDATE geo_ai_platform SET platform_name = 'Kimi'     WHERE platform_code = 'kimi';
UPDATE geo_ai_platform SET platform_name = '豆包 Web 端'        WHERE platform_code = 'aidso_doubao_web';
UPDATE geo_ai_platform SET platform_name = '豆包 App 端'        WHERE platform_code = 'aidso_doubao_app';
UPDATE geo_ai_platform SET platform_name = 'DeepSeek Web 端'    WHERE platform_code = 'aidso_deepseek_web';
UPDATE geo_ai_platform SET platform_name = 'DeepSeek App 端'    WHERE platform_code = 'aidso_deepseek_app';
UPDATE geo_ai_platform SET platform_name = 'Kimi Web 端'        WHERE platform_code = 'aidso_kimi_web';
UPDATE geo_ai_platform SET platform_name = '元宝 Web 端'        WHERE platform_code = 'aidso_yuanbao_web';
UPDATE geo_ai_platform SET platform_name = '元宝 App 端'        WHERE platform_code = 'aidso_yuanbao_app';
UPDATE geo_ai_platform SET platform_name = '千问 Web 端'        WHERE platform_code = 'aidso_qwen_web';
UPDATE geo_ai_platform SET platform_name = '千问 App 端'        WHERE platform_code = 'aidso_qwen_app';
UPDATE geo_ai_platform SET platform_name = '百度 AI'             WHERE platform_code = 'aidso_baidu_web';
UPDATE geo_ai_platform SET platform_name = '抖音 AI'             WHERE platform_code = 'aidso_douyin_web';
UPDATE geo_ai_platform SET platform_name = '文心一言'            WHERE platform_code = 'aidso_wenxin_web';
UPDATE geo_ai_platform SET platform_name = 'DeepSeek 网页端'     WHERE platform_code = 'molizhishu_deepseek_web';
UPDATE geo_ai_platform SET platform_name = 'DeepSeek 手机端'     WHERE platform_code = 'molizhishu_deepseek_mobile';
UPDATE geo_ai_platform SET platform_name = '豆包网页端'          WHERE platform_code = 'molizhishu_doubao_web';
UPDATE geo_ai_platform SET platform_name = '豆包手机端'          WHERE platform_code = 'molizhishu_doubao_mobile';
UPDATE geo_ai_platform SET platform_name = '腾讯元宝'            WHERE platform_code = 'molizhishu_yuanbao_web';
UPDATE geo_ai_platform SET platform_name = 'Kimi'                WHERE platform_code = 'molizhishu_kimi_web';
UPDATE geo_ai_platform SET platform_name = '通义千问'            WHERE platform_code = 'molizhishu_qianwen_web';
UPDATE geo_ai_platform SET platform_name = '夸克 AI'             WHERE platform_code = 'molizhishu_quark_web';
UPDATE geo_ai_platform SET platform_name = '百度文心'            WHERE platform_code = 'molizhishu_baiduai_web';
UPDATE geo_ai_platform SET platform_name = '微博智搜'            WHERE platform_code = 'molizhishu_weibo_zhisou_web';
UPDATE geo_ai_platform SET platform_name = '文心一言'            WHERE platform_code = 'molizhishu_wenxinyiyan_web';
```

### 5.3 执行注意

- 只对**空库**执行全量脚本；
- 若报错 `relation already exists`，说明库中已有表，需先备份后清库或联系 DBA；
- 执行账号必须是第 3 节中有 `CREATE` 权限的用户（如 `geo_app`）。

---

## 6. Navicat 验收

在 Navicat **查询** 窗口依次执行以下 SQL。

### 6.1 Alembic 版本

```sql
SELECT version_num FROM alembic_version;
```

预期：`geo_monitoring_0031`

### 6.2 表数量

```sql
SELECT count(*) AS table_count
FROM information_schema.tables
WHERE table_schema = 'public' AND table_type = 'BASE TABLE';
```

预期：`28`（27 张业务表 + `alembic_version`）

### 6.3 业务表清单

```sql
SELECT tablename
FROM pg_tables
WHERE schemaname = 'public'
ORDER BY tablename;
```

应包含：

```text
alembic_version
geo_agent_execution
geo_ai_platform
geo_brand
geo_brand_alias
geo_brand_identity
geo_brand_identity_alias
geo_brand_sentiment_phrase
geo_collection_attempt
geo_core_keyword
geo_domain_source_type
geo_id_segment
geo_monitor_project
geo_monitor_run
geo_monitor_schedule
geo_monitor_schedule_execution_log
geo_observation
geo_observation_analysis_state
geo_observation_brand
geo_observation_citation
geo_platform_insight
geo_prompt
geo_prompt_library
geo_prompt_set
geo_project_draft
geo_provider_batch
geo_report
geo_run_brand_scope
```

也可在 Navicat 左侧展开 **表**，目视确认上述表均存在。

### 6.4 默认 AI 平台种子数据

```sql
SELECT platform_code, platform_name, adapter_type
FROM geo_ai_platform
ORDER BY platform_code;
```

预期 28 条：官方平台 5 条（`deepseek`、`doubao`、`kimi`、`qwen`、`yuanbao`）、历史 Aidso 只读兼容平台 12 条、模力指数平台 11 条，且 `platform_name` 中文正常。

---

## 7. 本地联调配置

建表完成后，在仓库根目录 `.env` 中将 `DATABASE_URL` 指向**同一远程库**（与 Navicat 连接信息一致）：

```dotenv
DATABASE_URL=postgresql+psycopg2://geo_app:<URL编码后的密码>@<pgsql-host>:5432/geo-platform
REDIS_URL=redis://:<redis-password>@<redis-host>:6379/0
```

此后可在本地启动 API / worker 进行联调，仍无需把代码部署到 PostgreSQL 服务器。

---

## 8. 迁移版本更新后

当仓库 Alembic head 升级时：

1. 拉取最新代码并更新 `backend/.venv`；
2. 重新执行第 4 节生成新的 `geo-platform_schema.sql`；
3. 对**新的空库**在 Navicat 中再次执行；已有业务数据的库勿重复执行全量 SQL。

---

## 9. 常见问题

### Navicat 里表/字段「注释」为空

见第 1.2 节。结构 DDL 不含 `COMMENT ON`；字段含义见 **附录 A**，或在 Navicat 设计表中手工填写备注。

### `Field required: DATABASE_URL` / `REDIS_URL`

本地生成 SQL 前未设置环境变量，见第 4.2 节。

### 执行报 `permission denied for schema public`

用管理员在目标库执行第 3.1 节 `GRANT` / `ALTER SCHEMA` 后重试。

### 执行报 `relation already exists`

目标库非空。无业务数据时可删库重建；有数据时勿直接重跑全量 SQL。

### 中文乱码

见第 1.3 节与第 5.2 节修正 SQL。

### 已有部分表但没有 `alembic_version`

勿直接执行全量 SQL。先备份，核对结构后再决定清库重建或 `alembic stamp`（生产库慎用）。

---

## 10. 回滚说明

新库建表失败且无业务数据：在 Navicat 或管理员账号下删除并重建数据库，再从第 5 节执行。

生产库或已有数据的库，不要直接 `DROP DATABASE`；先备份再评估。

---

## 11. 后续代码部署到服务器

正式部署后，服务器上也可使用 `alembic upgrade head` 做增量迁移。若远程库已通过本文档建好且 `alembic_version = geo_monitoring_0031`，首次部署不会重复建表；后续新增迁移只会从当前版本向后执行。

---

## 附录 A：表与字段说明（供 Navicat 对照）

以下说明对应 `geo-platform_schema.sql` 将创建的表结构。除 `alembic_version`、**Observation 事实族**（`geo_observation` 及其品牌/引用/分析子表，见 A.3）和 `geo_id_segment` 外，业务表均继承一组**公共字段**。

### A.1 公共字段（业务表通用）

| 字段 | 类型 | 说明 |
|------|------|------|
| id | BIGINT | 主键，自增 |
| created_at | TIMESTAMP WITHOUT TIME ZONE | 创建时间 |
| updated_at | TIMESTAMP WITHOUT TIME ZONE | 更新时间 |
| deleted_at | TIMESTAMP WITHOUT TIME ZONE | 软删除时间，未删除时为 NULL |
| is_deleted | BOOLEAN | 是否已软删除，默认 false |
| tenant_id | BIGINT | 租户 ID，预留 |
| created_by | BIGINT | 创建人 ID，预留 |
| updated_by | BIGINT | 更新人 ID，预留 |

---

### A.2 配置域（迁移 geo_monitoring_0001）

#### alembic_version

| 字段 | 说明 |
|------|------|
| version_num | 当前 Alembic 迁移版本号，预期 `geo_monitoring_0031` |

#### geo_monitor_project — 监测项目

| 字段 | 说明 |
|------|------|
| project_name | 项目名称 |
| industry | 所属行业，默认「文旅演艺」 |
| description | 项目描述 |
| timezone | 时区，默认 Asia/Shanghai |
| status | 状态：`active` / `disabled` / `archived` |
| official_domain | 官方域名 |
| report_title | 报告标题 |
| report_subtitle | 报告副标题 |
| default_platform_codes | 项目默认平台列表（JSONB，监测设置保存） |
| deep_thinking_enabled_by_platform | 各平台深度思考开关（JSONB，键为 platform_code） |
| search_enabled_by_platform | 各平台联网搜索开关（JSONB，键为 platform_code） |
| monitoring_paused | 是否暂停监测，暂停后禁止创建新 Run |

#### geo_brand — 品牌

| 字段 | 说明 |
|------|------|
| project_id | 所属项目 ID |
| brand_name | 品牌名称 |
| brand_type | 类型：`target`（目标，每项目唯一）/ `competitor` / `candidate` |
| official_domain | 品牌官方域名 |
| description | 品牌描述 |
| status | 状态：`active` / `disabled` |

#### geo_brand_alias — 品牌别名

| 字段 | 说明 |
|------|------|
| brand_id | 所属品牌 ID |
| alias_name | 别名文本 |
| match_mode | 匹配模式：`exact` / `contains` / `context` |
| is_ambiguous | 是否歧义别名 |
| context_keywords | 上下文关键词（JSONB 数组） |
| enabled | 是否启用 |

#### geo_prompt_set — Prompt 集（版本）

| 字段 | 说明 |
|------|------|
| project_id | 所属项目 ID |
| set_name | Prompt 集名称 |
| version_no | 版本号 |
| status | 状态：`draft` / `active` / `archived`（每项目仅一个 active） |
| prompt_count | Prompt 数量 |
| checksum | 内容校验和 |
| activated_at | 激活时间 |

#### geo_prompt — 监测问题

| 字段 | 说明 |
|------|------|
| prompt_set_id | 所属 Prompt 集 ID |
| prompt_code | Prompt 编码，集内唯一 |
| prompt_text | 问题正文 |
| prompt_type | 问题类型，默认 generic |
| scene_tag | 场景标签 |
| contains_brand | 问题是否包含品牌词 |
| core_keyword_id | 关联核心词，可为空 |
| enabled | 是否启用 |
| sort_order | 排序 |
| content_hash | 内容哈希 |

#### geo_ai_platform — AI 平台配置

| 字段 | 说明 |
|------|------|
| platform_code | 平台编码（主业务引用键），如 doubao、qwen |
| platform_name | 平台显示名称 |
| adapter_type | 适配器类型：openai_compatible / tencent 等 |
| base_url | API 基础地址 |
| model_name | 默认模型名 |
| search_enabled | 是否启用联网搜索 |
| citation_supported | 是否支持引用来源 |
| max_concurrency | 最大并发数 |
| timeout_seconds | 超时秒数 |
| enabled | 是否启用 |
| extra_config | 扩展配置（JSONB） |

种子数据：官方平台 5 条、历史 Aidso 平台 12 条、模力指数平台 11 条，共 28 条。新建第三方采集使用 `collection_source=molizhishu` 与 `molizhishu_*` 平台码；`aidso_*` 仅用于历史数据只读兼容。

#### geo_monitor_run — 监测运行

| 字段 | 说明 |
|------|------|
| run_no | 运行编号，全局唯一 |
| project_id | 项目 ID |
| prompt_set_id | 使用的 Prompt 集 ID |
| prompt_set_version | Prompt 集版本号（趋势对比口径） |
| trigger_type | 触发方式：`manual` / `schedule` / `retry` |
| triggered_by | 触发人 ID |
| status | 总状态：pending → collecting → analyzing → reporting → completed 等 |
| collection_status | 采集阶段状态 |
| analysis_status | 分析阶段状态 |
| report_status | 报告阶段状态 |
| collection_source | 采集来源：`official` / `aidso` / `molizhishu`；新建 Run 禁止 `aidso` |
| aidso_thinking_enabled_by_platform | 历史 Aidso 兼容字段（JSONB） |
| provider_mode_by_platform | 模力指数各平台 mode 配置（JSONB） |
| provider_screenshot | 模力指数截图策略：0 / 1 / 2 |
| provider_callback_url | 模力指数回调地址 |
| region_code | 模力指数区域编码 |
| platform_codes | 参与平台列表（JSONB） |
| expected_query_count | 预期查询数 |
| success_query_count | 成功查询数 |
| failed_query_count | 失败查询数 |
| valid_answer_count | 有效回答数 |
| data_completeness_rate | 数据完整率 |
| total_tasks / succeeded_tasks / failed_tasks / cancelled_tasks | 任务计数 |
| result_json | 运行结果摘要（JSONB） |
| error_message / error_summary | 错误信息 |
| started_at / completed_at / finished_at | 各阶段时间 |

### A.3 采集域与事实矩阵（迁移 geo_monitoring_0029）

> Observation 事实族（`geo_observation` 及其品牌/引用/分析子表）为 SegmentIdBaseModel：ID 由 `geo_id_segment` 分配段号（100000000000–999999999999），表间均为**逻辑关联，无外键**。0031 将 `geo_observation_sentiment_phrase` 重命名为 `geo_brand_sentiment_phrase`（列与约束不变）。

#### geo_observation — 回答观测（事实矩阵核心）

| 字段 | 说明 |
|------|------|
| id | 段号 ID（geo_id_segment 分配） |
| project_id / run_id | 项目与运行（逻辑关联 geo_monitor_project / geo_monitor_run） |
| prompt_id | Prompt ID（逻辑关联 geo_prompt，无外键） |
| platform_code | 平台编码（逻辑关联 geo_ai_platform，无外键） |
| status | `pending` / `running` / `success` / `failed` / `cancelled` |
| is_valid / invalid_reason | 有效性判定与原因 |
| contains_brand / contains_brand_match_json | 是否含品牌词及匹配信息（JSONB） |
| raw_text / normalized_text | 原始与规范化文本 |
| model_name / prompt_tokens / completion_tokens / total_tokens / latency_ms | 模型与 Token 用量 |
| collected_at | 采集时间 |
| page_screenshot_url | 模力指数对话原文截图 URL |
| provider_sentiment | provider 返回的整体情感，仅结构化保存合法值 |
| reasoning_summary / reasoning_content | 推理摘要与完整推理内容 |
| search_keywords / raw_response_json | 搜索关键词与原始响应（JSONB） |
| normalization_version | 归一化版本 |

约束：`run_id + prompt_id + platform_code` 唯一。

#### geo_collection_attempt — 采集尝试

| 字段 | 说明 |
|------|------|
| observation_id | 所属 Observation ID（逻辑关联，无外键） |
| attempt_no | 尝试序号，observation 内唯一 |
| provider_batch_id | 关联 `geo_provider_batch`（逻辑关联） |
| provider_request_id / provider_task_id / provider_subtask_id | provider 请求 / 任务 / 子任务标识 |
| provider_platform_code / provider_mode | provider 平台与模式 |
| request_json / provider_result_json | 请求与结果原文（JSONB） |
| response_http_status / provider_status | HTTP 状态码与 provider 状态 |
| error_code / error_message | 错误信息 |
| started_at / finished_at | 起止时间 |

#### geo_observation_citation — 回答引用来源

| 字段 | 说明 |
|------|------|
| observation_id | 所属 Observation ID（逻辑关联，无外键） |
| citation_no | 引用序号，observation 内唯一 |
| title / url / domain | 来源标题、URL、域名 |
| normalized_url / normalized_domain | 归一化 URL 与域名 |
| source_type | 来源类型 |
| classifier_version | 分类器版本 |
| quoted_text / site_name / icon_url | 引用片段、站点名称、站点图标 |
| is_citation | 是否为正文引用；`false` 表示参考资料来源 |

#### geo_brand_identity — 品牌身份（归一化品牌字典）

| 字段 | 说明 |
|------|------|
| project_id | 项目 ID |
| configured_brand_id | 关联配置品牌 `geo_brand.id`，可为空（逻辑关联） |
| canonical_key | 规范化品牌键，项目 + 归一化版本内唯一 |
| display_name | 展示名 |
| identity_type | `configured`（配置品牌）/ `provider_only`（仅 provider 出现） |
| normalization_version | 归一化版本 |

#### geo_brand_identity_alias — 品牌身份别名

| 字段 | 说明 |
|------|------|
| project_id / brand_identity_id | 项目与品牌身份（逻辑关联，无外键） |
| raw_name | provider 原始品牌名 |
| normalized_alias_key | 规范化别名键，项目 + 版本内唯一 |
| alias_source | 别名来源 |
| normalization_version | 归一化版本 |

#### geo_run_brand_scope — Run 品牌范围快照

| 字段 | 说明 |
|------|------|
| run_id | 运行 ID |
| brand_identity_id | 品牌身份 ID（逻辑关联，无外键） |
| configured_brand_id_snapshot / brand_key_snapshot / display_name_snapshot | 配置快照 |
| brand_role | `target` / `competitor` / `provider_only` |
| is_configured / is_active | 是否配置、是否激活 |

#### geo_observation_brand — Observation × 品牌识别结果

| 字段 | 说明 |
|------|------|
| observation_id / run_brand_scope_id | 观测与品牌范围（逻辑关联，无外键） |
| is_mentioned / mention_count | 是否提及与提及次数 |
| first_position / rank_no / rank_source / rank_source_detail | 首现位置与排名 |
| in_provider_global_ranking | 是否出现在 provider 全局排名 |
| sentiment_label | 情感标签 |
| source_rank_json | 来源排名原文（JSONB） |
| analysis_version | 分析版本 |

#### geo_brand_sentiment_phrase — 品牌情感短语

| 字段 | 说明 |
|------|------|
| observation_brand_id | 所属观测品牌（逻辑关联，无外键） |
| sentiment | `positive` / `negative` / `neutral` |
| raw_phrase / normalized_phrase | 原始与规范化短语 |
| evidence_text | 证据文本 |
| confidence | 置信度 |
| extraction_model_provider / extraction_model_name / extraction_version | 抽取模型与版本 |

#### geo_observation_analysis_state — 观测分析状态

| 字段 | 说明 |
|------|------|
| observation_id / observation_brand_id | 观测与品牌；brand / citation 分析 brand_id 为空，sentiment 分析非空 |
| analyzer_code | `brand` / `citation` / `sentiment` |
| status | `pending` / `running` / `success` / `failed` / `skipped` |
| analysis_version / error_code / error_message | 分析版本与错误 |
| started_at / finished_at | 起止时间 |

---

### A.4 分析域与 ID 号段（迁移 geo_monitoring_0003 / 0029）

#### geo_agent_execution — Agent 执行记录

| 字段 | 说明 |
|------|------|
| run_id | 运行 ID |
| platform_code | 平台编码，可为空表示全局 Agent |
| agent_code | Agent 编码 |
| status | pending / running / success / failed / skipped |
| schema_version | 输出 Schema 版本 |
| input_snapshot / output_json | 输入输出快照（JSONB） |
| model_provider / model_name | 使用的 LLM |
| prompt_version | Prompt 版本 |
| prompt_tokens / completion_tokens | Token 用量 |
| error_message | 错误信息 |
| started_at / finished_at | 执行时间 |

#### geo_platform_insight — 平台级洞察

| 字段 | 说明 |
|------|------|
| run_id / platform_code | 运行与平台（逻辑关联，无外键） |
| insight_code | 洞察编码，run + 平台 + 分析版本内唯一 |
| analysis_version | 分析版本 |
| status | `pending` / `running` / `success` / `failed` / `skipped` |
| content_json | 洞察内容（JSONB） |
| model_provider / model_name | 使用的 LLM |
| error_code / error_message | 错误信息 |

#### geo_id_segment — ID 号段（事实矩阵段号分配）

| 字段 | 说明 |
|------|------|
| biz_tag / namespace | 业务标签与号段命名空间（10-99），联合主键 |
| range_start / range_end | 号段范围，`range_start = namespace × 10^10` |
| next_value | 下一可用值 |
| segment_size | 段大小（固定 10000） |
| version | 乐观锁版本 |
| updated_at | 更新时间 |

---

### A.5 调度与报告（迁移 geo_monitoring_0004）

#### geo_monitor_schedule — 定时监测调度

| 字段 | 说明 |
|------|------|
| project_id | 项目 ID |
| name | 调度名称，项目内唯一 |
| cron_expr | Cron 表达式 |
| timezone | 时区 |
| enabled | 是否启用 |
| next_run_at / last_run_at | 下次/上次执行时间 |
| misfire_policy | 错过策略：`fire_once` / `ignore` |

#### geo_report — 监测报告

| 字段 | 说明 |
|------|------|
| project_id / run_id | 项目与运行 |
| status | pending / generating / completed / failed |
| format | 报告格式：md / html / pdf |
| file_name | 文件名 |
| relative_storage_path | 相对存储路径 |
| file_size | 文件大小（字节） |
| checksum | 文件校验和 |
| error_message | 生成失败原因 |
| completed_at | 完成时间 |

---

### A.6 监测设置与创建向导（迁移 geo_monitoring_0005 / 0010）

#### geo_core_keyword — 项目核心词

| 字段 | 说明 |
|------|------|
| project_id | 所属项目 ID |
| keyword | 核心词，项目内唯一 |
| description | 描述 |
| sort_order | 排序 |
| enabled | 是否启用 |

#### geo_prompt_library — Prompt 词库模板

| 字段 | 说明 |
|------|------|
| prompt_code | 词库编码，全局唯一 |
| prompt_text | 模板问题正文 |
| prompt_type | 问题类型 |
| industry | 适用行业 |
| scene_tag | 场景标签 |
| default_core_keyword | 推荐核心词 |
| enabled | 是否启用 |

#### geo_project_draft — 创建向导草稿

| 字段 | 说明 |
|------|------|
| draft_key | 前端草稿键，可用于无项目 ID 的向导续填 |
| current_step | 当前步骤，1–3 |
| project_data | 项目基础信息草稿（JSONB） |
| monitor_setup_data | 品牌、竞品、核心词、问题、平台选择草稿（JSONB） |

---

### A.7 第三方 ProviderBatch（迁移 geo_monitoring_0012）

#### geo_provider_batch — 模力指数批量任务

| 字段 | 说明 |
|------|------|
| run_id | 所属监测运行 |
| provider_name | provider 名称，当前为 `molizhishu` |
| provider_task_id | provider 主任务 ID |
| batch_no | Run 内批次号，`run_id + batch_no` 唯一 |
| status | `pending` / `submitted` / `processing` / `completed` / `partial_completed` / `failed` / `cancelled` |
| total_items / completed_items / failed_items | 批次内子任务计数 |
| submitted_at / completed_at | 提交与完成时间 |
| raw_submit_json / raw_status_json / raw_result_json | 提交、轮询、回调或结果原文（JSONB） |
| error_message | 批次级错误信息 |

`geo_collection_attempt.provider_batch_id` 指向该表（逻辑关联）；ProviderBatch 启用时，worker 可按批次提交、轮询，并刷新 run / Observation 聚合。

---

### A.8 租户索引（迁移 geo_monitoring_0013）

`geo_monitor_project.tenant_id`、`geo_monitor_run.tenant_id`、`geo_report.tenant_id` 已分别建立索引，配合业务 Bearer token 的租户隔离查询。`tenant_id` 仍来自公共字段，不需要额外建表。

---

### A.9 项目平台采集开关（迁移 geo_monitoring_0014）

`geo_monitor_project` 新增 `deep_thinking_enabled_by_platform`、`search_enabled_by_platform` 两个 JSONB 字段，用于监测设置中按平台保存深度思考与联网搜索开关；创建 `collection_source=molizhishu` 的运行时会继承并转换为 `provider_mode_by_platform`。

---

### A.10 调度执行日志（迁移 geo_monitoring_0018）

#### geo_monitor_schedule_execution_log — 调度执行日志

| 字段 | 说明 |
|------|------|
| schedule_id | 调度 ID |
| project_id | 项目 ID |
| planned_fire_time / actual_fire_time | 计划触发与实际触发时间 |
| finished_at | 执行结束时间 |
| status | `started` / `success` / `skipped` / `failed` |
| skip_reason | 跳过原因 |
| run_id | 调度实际创建的运行，可为空 |
| blocking_run_id | 阻塞本次调度的运行 ID |
| idempotency_key | 调度执行幂等键，全局唯一 |
| error_code / error_message | 失败信息 |
| details_json | 扩展诊断信息（JSONB） |

---

### A.12 全局域名来源类型缓存（迁移 geo_monitoring_0022 / 0023）

#### geo_domain_source_type — 域名来源类型缓存

| 字段 | 说明 |
|------|------|
| domain | 规范化域名，全局唯一 |
| source_type | 来源类型：`ota_travel` / `government_official` / `enterprise_official` / `news_media` / `content_social` / `local_life` / `encyclopedia_qa` / `other` |
| classification_source | 分类来源：`rule` / `llm` / `manual` / `provider` |
| classifier_version | 分类器版本 |
| model_name | LLM 模型名，可为空 |
| classified_at | 分类时间 |

---

### A.13 正文引用标记（迁移 geo_monitoring_0024）

`geo_observation_citation.is_citation` 标记来源是否为正文引用：`true` 表示正文引用，`false` 表示参考资料来源。历史行通过默认值 `true` 对齐既有口径（0031 后旧 `geo_answer_citation` 已删除）。

---

### A.14 表关系概览

```text
geo_monitor_project
  ├── geo_brand → geo_brand_alias
  ├── geo_core_keyword
  ├── geo_prompt_set → geo_prompt
  ├── geo_monitor_schedule → geo_monitor_schedule_execution_log
  ├── geo_report
  └── geo_monitor_run
        ├── geo_provider_batch
        ├── geo_agent_execution
        └── geo_report

Observation 事实矩阵（逻辑关联，无外键；id 由 geo_id_segment 分配段号）
geo_monitor_run ── geo_observation ── geo_collection_attempt → geo_provider_batch
                          ├── geo_observation_citation
                          ├── geo_observation_brand ── geo_brand_sentiment_phrase
                          ├── geo_observation_analysis_state
                          └── geo_platform_insight（直接关联 run）
geo_brand_identity → geo_brand_identity_alias → geo_run_brand_scope → geo_observation_brand
  （geo_brand_identity.configured_brand_id 逻辑关联 geo_brand）

geo_ai_platform ← geo_observation.platform_code 逻辑引用
geo_prompt ← geo_observation.prompt_id 逻辑引用
geo_prompt_library ← 监测设置保存时可作为问题模板来源
geo_domain_source_type ← 全局域名来源类型缓存，分析阶段复用
geo_project_draft ← 创建向导草稿，按 draft_key 读取/更新，不直接外键关联项目
```

更完整的领域规则见 `docs/API接口文档.md`、`docs/采集任务生命周期说明.md` 与 `backend/app/geo_monitoring/models.py`。
