# 作品引用追踪迁移至监测域设计

**日期：** 2026-08-10
**状态：** 已实施，已完成 SQLite 非集成回归与静态迁移验证
**范围：** 后端领域归属、API 契约、ORM 模型、异步任务、测试和文档
**不在范围：** 前端页面实现、新引用事实源、统计口径调整、数据表重建

## 1. 背景与问题

当前作品引用追踪的 API、Schema、作品 ORM 模型、业务服务和链接检查服务位于
`backend/app/geo_generate/`，公开接口前缀为 `/api/geo-generate`。该归属与实际数据流、
数据库迁移、页面语义和仓库依赖规则不一致：

- 唯一引用事实源是监测域 `ObservationCitation`。
- 聚合数据依赖监测项目、Prompt、Run、Observation、平台与品牌事实。
- URL 规范化和哈希在监测采集链路写入，作品匹配是对该监测事实的确定性分析。
- 作品库存与匹配索引需要在远程基线 `geo_monitoring_0039` 之后新增
  `geo_monitoring_0040` / `geo_monitoring_0041`。
- 前端产品路由处于 `/monitoring/projects/:projectId/citation-tracking`。
- 生成域实现需要大量单向读取监测域，却没有独立的生成行为。

本迁移将作品引用追踪完整收口到 `geo_monitoring`，消除错误的双域语义和与远程
监测功能开发的文件、路由及文档冲突。

## 2. 已确认决策

1. 采用完整领域迁移，不采用“仅修改 API 前缀”或“新建共享中间层”。
2. 彻底移除 `/api/geo-generate/projects/{project_id}/citation-tracking`，不保留兼容别名。
3. 新契约同时挂载到：
   - `/api/geo-monitoring/projects/{project_id}/citation-tracking`
   - `/api/v1/geo-monitoring/projects/{project_id}/citation-tracking`
4. 使用 `geo_monitoring_0040` / `geo_monitoring_0041` 扩展数据库结构，不复制、重命名或删除存量业务数据。
5. 统计口径、安全边界、功能开关、导入导出与链接检查行为保持不变。
6. 生成域不得再包含或导入作品引用追踪实现。

## 3. 目标架构与依赖边界

### 3.1 目标模块

| 职责 | 目标位置 |
| --- | --- |
| API 路由 | `backend/app/geo_monitoring/api/work_citation_tracking.py` |
| 请求与响应 Schema | `backend/app/geo_monitoring/work_citation_schemas.py` |
| 作品聚合、明细与写入服务 | `backend/app/geo_monitoring/services/work_citation_tracking.py` |
| XLS/XLSX 导入、模板与导出 | `backend/app/geo_monitoring/services/work_citation_files.py` |
| 链接检查与租约状态机 | `backend/app/geo_monitoring/services/work_link_checker.py` |
| 作品及 URL 别名 ORM | `backend/app/geo_monitoring/models.py` |
| URL 规范化与匹配键 | 保留 `backend/app/geo_monitoring/services/citation_urls.py` |
| Dramatiq Actor | 保留 `backend/app/worker/actors/work_tracking.py`，改为导入监测服务 |
| Scheduler | 保留现有调度入口，仅改为导入监测模型/服务 |

`TrackedWork` 和 `TrackedWorkUrlAlias` 从 `geo_generate.models` 移至
`geo_monitoring.models`。本次是 Python 模块归属调整，`__tablename__` 及数据库实体不变。

### 3.2 依赖规则

- 引用追踪内部只依赖 `core`、`geo_monitoring` 和经批准的 Worker/Scheduler 边界。
- `geo_monitoring` 不导入 `app.geo_generate`。
- `geo_generate` 不再导入引用追踪的模型、Schema 或服务。
- 不为迁移新增无生产消费者的共享层或重复适配器。

## 4. API 契约

### 4.1 保留的操作

| 方法 | 相对路径 | 用途 |
| --- | --- | --- |
| GET | `/summary` | 概览、信源排行和数据范围 |
| POST | `/works/batch` | 1～100 条原子批量添加 |
| GET | `/works` | 筛选、排序和分页 |
| POST | `/works/import` | XLS/XLSX 原子导入 |
| GET | `/works/import-template` | 下载 XLS/XLSX 模板 |
| GET | `/works/export` | 导出作品汇总与引用明细 |
| GET | `/works/{work_id}` | 作品详情 |
| GET | `/works/{work_id}/citations` | 引用证据分页 |
| DELETE | `/works/{work_id}` | 软删除作品与别名 |

上述操作同时通过两个监测前缀提供，且使用现有 `require_api_auth`、统一响应 envelope、
分页格式和业务错误码。

### 4.2 删除的契约

- 生成域不再注册引用追踪子路由。
- 所有 `/api/geo-generate/projects/{project_id}/citation-tracking/**` 请求返回 HTTP 404。
- 生成域 OpenAPI/Apifox 不再导出这 9 个操作。

## 5. 数据流与确定性口径

1. 采集链路持久化合格 Observation 及 `is_citation=true` 的 `ObservationCitation`。
2. 写入引用事实时继续生成版本化 URL 匹配键与 SHA-256 哈希。
3. 用户管理项目内的已发布作品和可审计 URL 别名。
4. 查询服务在项目和租户边界内将作品别名与引用事实精确匹配。
5. 引用事件按 `work_id + observation_id` 去重，引用问题按 `prompt_id` 去重。
6. 日期过滤继续作用于 `Observation.collected_at`，时间区间为左闭右开。
7. 所有数值由 SQL/Python 确定性计算，不引入 LLM 计算或 provider 覆盖。

迁移不创建新的 AI 采集任务，数据新鲜度仍由监测 Run 决定。

## 6. 数据库与发布安全

- 新增 `geo_monitoring_0040`，创建 `geo_tracked_work`、`geo_tracked_work_url_alias`，并为
  `geo_observation_citation` 增加 `url_match_version` 与 `url_match_hash`。
- 新增 `geo_monitoring_0041`，创建作品引用匹配和作品到期复查索引。
- 两个 revision 依次衔接远程现有 head `geo_monitoring_0039`，不改写已发布迁移。
- 不执行数据复制、重命名、表重建或存量数据删除。
- Alembic `env.py` 必须导入迁移后的 ORM 模型，保证 metadata 可见性不变。
- 已有哈希回填脚本及 dry-run/apply 幂等行为保持不变。

本地实施只生成和静态验证迁移，不对任何数据库执行 upgrade/downgrade。正式发布需在备份和
变更审批后先执行 0040/0041，再启用功能；应用代码回滚不默认 downgrade 数据库。

## 7. 错误处理与安全边界

- `WORK_CITATION_TRACKING_ENABLED=false` 时，两个监测前缀下的整组路由继续返回业务码 `40400`。
- 项目不可见、跨租户和作品不可见继续使用现有隐藏语义。
- 批量写入和文件导入继续原子提交；任一条失败时整批回滚。
- 文件大小、解压大小、ZIP 成员、压缩比、公式、宏、外链和合并单元格等限制不放宽。
- 链接检查继续遵守 SSRF 防护、逐跳公网地址验证、DNS rebinding 阻断和墙钟超时；DNS 与 rebinding 的强制校验由启用前已验收的受控代理承担，Worker 本地校验不执行无硬时限的 DNS 解析。
- 外部 HTTP 不进入数据库长事务，调度租约与有限并发行为不变。

## 8. 文件迁移映射

### 8.1 应移动的实现

| 源文件 | 目标文件 |
| --- | --- |
| `backend/app/geo_generate/api/work_citation_tracking.py` | `backend/app/geo_monitoring/api/work_citation_tracking.py` |
| `backend/app/geo_generate/schemas/work_citation_tracking.py` | `backend/app/geo_monitoring/work_citation_schemas.py` |
| `backend/app/geo_generate/services/work_citation_tracking.py` | `backend/app/geo_monitoring/services/work_citation_tracking.py` |
| `backend/app/geo_generate/services/work_citation_files.py` | `backend/app/geo_monitoring/services/work_citation_files.py` |
| `backend/app/geo_generate/services/work_link_checker.py` | `backend/app/geo_monitoring/services/work_link_checker.py` |

### 8.2 应编辑的注册与模型文件

- `backend/app/geo_generate/api/__init__.py`：删除引用追踪 router。
- `backend/app/geo_monitoring/api/__init__.py`：在 `_SUB_ROUTERS` 注册引用追踪 router。
- `backend/app/geo_generate/models.py`：删除 `TrackedWork` / `TrackedWorkUrlAlias` 及仅为它们存在的导入。
- `backend/app/geo_monitoring/models.py`：接收两个模型及所需 SQLAlchemy 导入。
- `backend/alembic/env.py`：如存在显式模型导入，调整至新位置。
- `backend/app/worker/actors/work_tracking.py`、Scheduler 和发布观测代码：替换旧域导入。

### 8.3 测试归属

- 引用追踪 API、链接检查及模型测试迁入 `backend/tests/geo_monitoring/`。
- 保留脚本、调度、安全、配置、迁移和发布观测测试的原目录归属。
- 领域边界测试调整为：实现存在于 `geo_monitoring`，生成域不存在引用追踪文件或导入。

## 9. 文档策略

当前是功能分支，按仓库规则不直接修改监测侧两份总文档。实施时：

1. 新增 `docs/change-notes/work-citation-tracking-monitoring-domain.md`，记录接口前缀、页面影响、测试、
   生命周期、配置、README 和部署影响。
2. 从 `docs/geo-generate/API接口文档.md`、Apifox 导出配置与产物中删除引用追踪。
3. 从 `docs/geo-generate/FEATURE_CHANGES.md` 移除该功能作为生成域功能的当前记录，保留与其他功能相关内容。
4. 移除 `docs/geo-generate/作品引用追踪/`；当前工程契约由本迁移设计、实施计划和监测侧 change-note 承接。
5. 更新 README、`.env.example` 或部署文档中的错误领域表述，但不改变开关默认值。
6. 总 API 文档和原型映射由 `test` 或指定文档集成分支根据 change-note 统一同步。

## 10. TDD 与实施顺序

### 10.1 Red：先证明旧行为错误

1. 领域边界测试要求引用追踪实现位于 `geo_monitoring`，当前代码应失败。
2. API 测试要求两个监测前缀成功，生成前缀 404，当前代码应失败。
3. 导入边界测试要求 `geo_monitoring` 与 Worker/Scheduler 不再引用生成域追踪实现。

### 10.2 Green：最小迁移

1. 迁移模型和内部导入。
2. 迁移 Schema、Service 和 API。
3. 调整 router、Worker、Scheduler、Alembic metadata 和发布观测导入。
4. 迁移测试目录并清理生成域残留。
5. 更新文档及 OpenAPI/Apifox 产物。

### 10.3 Refactor：收口与复核

- 删除仅因旧归属存在的导入、注释和领域描述。
- 全库搜索 `geo_generate.*work_citation`、生成域路由前缀和文档路径，只允许历史说明中必要的删除记录。
- 检查未引入重复实现或新的反向依赖。

## 11. 验证矩阵

### 11.1 专项验证

- 监测标准前缀 9 个操作通过。
- `/api/v1/geo-monitoring` 兼容前缀 9 个操作通过。
- 生成域引用追踪前缀与 OpenAPI 路径不存在。
- 功能开关、租户隔离、URL 精确匹配、历史哈希兼容、SQL 分页和统计口径通过。
- 批量添加、XLS/XLSX 导入安全、模板、导出上限和软删除通过。
- 链接检查的 SSRF 防护、状态机、租约、超时和并发边界通过。

### 11.2 受影响回归

- `backend/tests/geo_monitoring` 相关专项。
- `backend/tests/test_security.py`。
- Scheduler、Worker、配置、发布观测和回填脚本测试。
- 迁移 baseline、heads、离线 SQL 与 roundtrip 测试。
- 完整 `backend/tests` 回归。

所有 Python、pytest 和 Alembic 命令使用 `backend/.venv/Scripts/` 下的显式可执行文件。

### 11.3 静态和文档检查

- `rg` 检查旧模块导入、旧 API 前缀、错误领域文案和敏感信息。
- 检查 change-note 契约、内部链接与文档标题结构。
- 执行 `git diff --check`，复核最终 diff 不包含无关改动、凭证或乱码。
- 仓库当前无 `.codegraph/`，因此本次跳过 CodeGraph 同步。

## 12. 冲突处理与远程对齐

本地实施优先使用“新增监测域目标文件 + 删除生成域源文件”的明确迁移结果。Git 是否识别为
rename 不影响最终内容。处理远程冲突时遵守：

- 监测域已有同名文件时，以当前 `test`/远程监测实现为基底，逐项合并本分支已验证的引用追踪行为。
- 不用整文件覆盖忽略远程新增的监测功能。
- 迁移 ID 冲突时保留已发布身份，未发布迁移才允许追加新编号；不改写已执行迁移。
- 解决冲突后重新运行领域边界、API、安全、迁移和完整回归。

2026-08-10 已成功 fetch 目标远程分支；本地 HEAD 与
`origin/dev-feat/fqm-work_citation_tracking` 均为 `802a18f` 后再重放本功能改动。冲突解决保留了
目标分支新增的调度、发布观测和迁移链内容；未执行 push。

## 13. 完成标准

1. 引用追踪所有业务实现和 ORM 模型归属 `geo_monitoring`。
2. 两个监测 API 前缀功能对等且通过验证。
3. 生成域 API、OpenAPI、文档和源码不再对外呈现引用追踪。
4. 迁移图在 `geo_monitoring_0039` 后线性新增 0040/0041；既有数据和确定性口径不被改写。
5. 功能开关、租户、导入导出、SSRF、任务租约和发布观测边界无回归。
6. 监测侧 change-note 完整，生成域错误记录已清理，文档内部引用有效。
7. 专项、受影响回归与完整后端测试均通过，或对环境性未执行项给出可复现说明。
8. 最终 diff 无无关改动、敏感信息、乱码或未解决冲突标记。
