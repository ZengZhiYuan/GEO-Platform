# 作品引用追踪归属监测域

## 变更摘要

作品引用追踪完整迁入 `geo_monitoring`。功能继续以监测域已持久化的
`ObservationCitation` 为唯一引用事实源，不创建新的 AI 采集流程，不改变确定性统计口径。

公开契约调整为：

- 标准入口：`/api/geo-monitoring/projects/{project_id}/citation-tracking`
- v1 兼容入口：`/api/v1/geo-monitoring/projects/{project_id}/citation-tracking`
- 已删除：`/api/geo-generate/projects/{project_id}/citation-tracking`

## API 契约

两个监测前缀均提供以下 9 个操作：

| 方法 | 相对路径 | 用途 |
| --- | --- | --- |
| GET | `/summary` | 概览、信源排行和数据范围 |
| POST | `/works/batch` | 原子批量添加作品 |
| GET | `/works` | 筛选、排序和分页 |
| POST | `/works/import` | XLS/XLSX 原子导入 |
| GET | `/works/import-template` | 下载 XLS/XLSX 模板 |
| GET | `/works/export` | 导出作品汇总与引用明细 |
| GET | `/works/{work_id}` | 作品详情 |
| GET | `/works/{work_id}/citations` | 引用证据分页 |
| DELETE | `/works/{work_id}` | 软删除作品与 URL 别名 |

统一响应 envelope、分页字段、错误码、功能开关和租户隔离语义不变。旧生成域前缀返回 HTTP 404。

## 实现归属

- API：`backend/app/geo_monitoring/api/work_citation_tracking.py`
- Schema：`backend/app/geo_monitoring/work_citation_schemas.py`
- 聚合与写入：`backend/app/geo_monitoring/services/work_citation_tracking.py`
- 文件导入导出：`backend/app/geo_monitoring/services/work_citation_files.py`
- 链接检查：`backend/app/geo_monitoring/services/work_link_checker.py`
- ORM：`TrackedWork` 与 `TrackedWorkUrlAlias` 归入 `backend/app/geo_monitoring/models.py`
- Worker/Scheduler：保留原运行入口，改为依赖监测域模型与服务。

`geo_generate` 不再注册、实现或导出作品引用追踪。

## 数据与迁移影响

目标远程分支的迁移链当前止于 `geo_generate_0006`（其 `down_revision` 为 `geo_monitoring_0040`）。本功能分支因此新增两个顺序迁移：

- `geo_monitoring_0041`：新增 `geo_tracked_work`、`geo_tracked_work_url_alias`，并为
  `geo_observation_citation` 增加版本化 URL 匹配字段。
- `geo_monitoring_0042`：增加作品引用匹配与到期复查索引。
- 迁移只做结构扩展，不复制、重命名或删除存量业务数据。
- 本次实施与验证只检查 revision 图和 PostgreSQL 方言离线 SQL；未执行 `alembic upgrade`、
  回填脚本或任何远程数据库操作。

## 原型与前端影响

页面语义仍是 `/monitoring/projects/:projectId/citation-tracking`。本仓库不修改前端；前端 API client 需将
生成域前缀切换为监测前缀。独立前端对接文档已依据当前路由与 Schema 同步；监测总 API
文档和原型/API 映射已按用户本次明确要求同步更新。旧
`docs/geo-generate/作品引用追踪/` 保持删除，不再作为当前契约入口。

## 配置、生命周期与部署影响

- `WORK_CITATION_TRACKING_ENABLED` 继续默认关闭。
- 引用哈希回填、对账、查询计划与容量验收完成前不得开启。
- 链接检查开关、独立 `work_tracking` 队列、租约和并发边界不变；DNS/逐跳公网地址与 rebinding 校验明确由受控代理承担，Worker 本地不再执行可能突破墙钟时限的 DNS 解析。
- 默认扫描周期由 3600 秒调整为 300 秒；配合默认批次 100 条，理论容量从 2,400 条/天提升到 28,800 条/天。
- 应用发布时只切换代码与路由；不因本次领域迁移执行数据库 downgrade。

`.env.example` 已与 `backend/app/core/config.py` 逐项核对并补齐总开关、导入/导出容量、
链接检查、代理能力确认、超时、重定向、响应大小、并发、批次、复查周期和扫描周期配置。

## 文档同步

- 当前功能契约与前端联调：[作品引用追踪前端对接接口文档.md](../geo-monitor/作品引用追踪前端对接接口文档.md)
- 设计与口径：[设计文档.md](../geo-monitor/设计文档.md#11-作品引用追踪的确定性读取设计)
- 数据流与 ER：[数据流转说明.md](../geo-monitor/数据流转说明.md#71-作品引用追踪读取链)、[ER图.md](../geo-monitor/ER图.md)
- 操作与安全启用：[AI应用监测平台操作手册.md](../geo-monitor/AI应用监测平台操作手册.md#59-作品引用追踪)
- 领域迁移决策：[作品引用追踪监测域迁移设计](../superpowers/specs/2026-08-10-work-citation-tracking-monitoring-domain-migration-design.md)

监测总 API 文档、原型/API 映射和 `_integration-log.md` 已依据本 change-note 同步。
文档和代码验证均未连接本地或远程数据库，未运行
Alembic upgrade、回填脚本或真实 API/Provider 调用。

## 验证

- TDD Red：监测域目标文件不存在，且新监测路由返回 404。
- 迁移后审核发现并修复两项链接检查稳定性/隔离问题：
  - 外部网页的深层 JSON-LD 不再因递归遍历或解析器深度限制击穿 Actor；可安全遍历时继续确定性提取，解析器拒绝时忽略该元数据块。
  - `SessionLocal` 关闭 autoflush 时，域名分类会先持久化当前作品，再仅向同项目、同域名、同租户作品复用，避免当前分类丢失或更新其他租户脏数据。
- 与远程分支对齐后的领域、API、链接检查、Scheduler、发布观测、回填、配置、部署、迁移和安全专项：`337 passed`。
- 完整后端回归：`2728 passed, 255 skipped`；跳过项为仓库既有的可选集成/环境测试。
- 审核新增回归覆盖：canonical/redirect 同 URL 别名幂等、代理抓取不执行本地 DNS、并发索引失败重试安全、默认复查调度容量和 Jenkins 完整后端回归范围。
- Alembic revision 图：单 head `geo_monitoring_0042`；PostgreSQL 方言离线 SQL 从基线生成至 0042 成功。
- OpenAPI 路由矩阵：监测标准入口 `9`、监测 v1 入口 `9`、生成旧域入口 `0`。
- 所有候选 Python 文件通过 Ruff lint；仓库无 `.codegraph/`，因此未执行索引同步。
- 所有数据库相关测试强制使用 `sqlite+pysqlite:///:memory:`，并清除远程/迁移测试数据库环境变量；未连接或修改远程数据库。
