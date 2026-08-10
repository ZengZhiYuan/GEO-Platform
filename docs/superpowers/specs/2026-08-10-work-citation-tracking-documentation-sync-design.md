# 作品引用追踪文档全量同步设计

**日期：** 2026-08-10
**状态：** 功能分支局部实施；监测总文档待 `test` 集成
**范围：** 监测域接口、前端对接、原型映射、架构、数据流、ER、操作与发布文档
**不在范围：** 业务代码、前端实现、数据库迁移、远程数据库操作

## 1. 背景

作品引用追踪已经从 `geo_generate` 完整迁入 `geo_monitoring`。当前公开入口为：

- `/api/geo-monitoring/projects/{project_id}/citation-tracking`
- `/api/v1/geo-monitoring/projects/{project_id}/citation-tracking`

旧 `/api/geo-generate/projects/{project_id}/citation-tracking` 已删除且不提供兼容入口。功能分支
新增 0040/0041 结构迁移；确定性统计口径、功能开关、导入导出和链接检查行为不变。

现有迁移改动已删除 `docs/geo-generate/作品引用追踪/` 并建立监测侧 change-note。功能分支同步
架构、数据流、ER、操作手册及专门前端联调资料；监测总 API、原型映射和集成日志按仓库规则
留待 `test` 集成阶段同步。

## 2. 目标

1. 所有当前文档统一声明作品引用追踪归属监测域。
2. 前端能够仅依赖专门联调文档完成 9 个接口对接。
3. 架构、数据流、ER 和操作手册在功能分支提供完整事实；总 API 与原型映射由集成阶段承接。
4. 避免在多份文档重复维护大段请求/响应 Schema。
5. 旧生成域专题目录保持删除，不恢复历史入口。
6. 历史迁移设计和计划可保留“旧入口已删除”的审计说明，但不得被当作当前接口入口。

## 3. 单一事实来源与文档职责

| 文档 | 职责 | 内容边界 |
| --- | --- | --- |
| `docs/API接口文档.md` | 监测 REST 总契约 | 由 `test` 集成阶段同步两个前缀和 9 个操作 |
| `docs/geo-monitor/作品引用追踪前端对接接口文档.md` | 前端联调手册 | 调用顺序、完整示例、字段解释、TypeScript 类型、上传下载和错误处理 |
| `docs/原型功能_API映射整合精简版.md` | 页面与 API 映射 | 由 `test` 集成阶段同步页面、动作和状态展示映射 |
| `docs/geo-monitor/设计文档.md` | 领域与组件设计 | 监测域归属、模块边界、确定性统计、异步链接检查 |
| `docs/geo-monitor/数据流转说明.md` | 数据流 | ObservationCitation → URL 匹配 → 作品聚合/明细/导出流程 |
| `docs/geo-monitor/ER图.md` | 数据关系 | TrackedWork、URL Alias 与监测事实表的逻辑关系 |
| `docs/geo-monitor/AI应用监测平台操作手册.md` | 操作与运维 | 安全启用顺序、Worker/Scheduler、导入导出、排错和验收 |
| `docs/change-notes/work-citation-tracking-monitoring-domain.md` | 功能分支增量 | 契约迁移、原型影响、数据影响、配置/部署和实际验证结果 |
| `docs/change-notes/_integration-log.md` | 总文档同步记录 | 由 `test` 集成阶段记录同步结果 |
| `README.md` | 项目入口 | 当前领域归属、功能入口和上述文档导航 |

`.env.example` 仅在现有作品引用追踪配置缺项或领域描述错误时修改；不得复制完整操作手册。

## 4. 当前 API 契约

两个监测前缀均提供以下 9 个操作：

| 方法 | 相对路径 | 用途 |
| --- | --- | --- |
| GET | `/summary` | 数据范围、四项概览和信源排行 |
| POST | `/works/batch` | 原子添加 1～100 条作品 |
| GET | `/works` | 筛选、排序和分页 |
| POST | `/works/import` | XLS/XLSX 原子导入 |
| GET | `/works/import-template` | 下载 XLS/XLSX 模板 |
| GET | `/works/export` | 导出作品汇总和引用明细 |
| GET | `/works/{work_id}` | 作品详情、别名和引用汇总 |
| GET | `/works/{work_id}/citations` | 引用证据分页 |
| DELETE | `/works/{work_id}` | 软删除作品及 URL 别名 |

文档必须从当前 FastAPI 路由、Pydantic Schema、服务异常和测试断言提取字段与示例，不从已删除专题目录直接复制过时契约。

## 5. 前端对接文档结构

专门联调文档至少包含：

1. 基础 URL、鉴权 Header、统一成功/失败 envelope。
2. 项目 ID、时间区间、平台多选、分页和枚举的公共约定。
3. 推荐页面加载与刷新顺序。
4. 9 个接口的请求参数、响应字段及可复制示例。
5. XLS/XLSX 上传、模板下载和导出文件名处理。
6. `checking/normal/invalid/unknown` 的前端展示映射。
7. `40400`、`40944`、`40945`、`422`、`42215` 的处理建议。
8. 可直接使用的 TypeScript 接口、查询参数和分页类型。
9. 空数据、无监测事实、部分平台无数据和功能开关关闭的展示建议。
10. 旧生成域前缀禁止继续使用的迁移提示。

## 6. 架构、数据流与 ER 表达

- 作品库存由 `geo_tracked_work` 与 `geo_tracked_work_url_alias` 管理。
- 唯一引用事实源为合格 Observation 下 `is_citation=true` 的 `geo_observation_citation`。
- URL 通过版本化规范化结果和哈希精确匹配；历史哈希为空时只按规范化 URL 精确兜底。
- 引用事件按 `work_id + observation_id` 去重，引用问题按 `prompt_id` 去重。
- 作品及别名与 Citation 是查询时的逻辑匹配关系，不新增数据库外键或第二套引用表。
- 链接检查通过独立 `work_tracking` 队列、Scheduler 到期领取和受控 HTTP 链路运行。
- 数据表和 `geo_monitoring_0040` / `geo_monitoring_0041` 不因本次文档同步发生变化。

## 7. 文档更新策略

1. 以当前工作树已有文档改动为基底做增量编辑，不整文件覆盖。
2. 功能分支由前端联调文档维护完整字段契约、详细示例和 TypeScript 类型；集成后总 API 文档维护精简正式契约。
3. 设计、数据流、ER、操作手册和原型映射使用摘要与链接，避免复制完整 Schema。
4. 从生成域当前文档、Apifox 和导航中移除引用追踪；历史迁移说明允许保留旧路径作为删除记录。
5. `docs/geo-generate/作品引用追踪/` 保持删除，不在其他位置恢复其中的历史冗余文档。
6. 对现有 change-note 的验证数字只引用已实际执行的结果，不推测或改写测试结论。

## 8. 验证

文档完成后执行：

- 检查 9 个接口与当前 FastAPI/OpenAPI 路由一致。
- 检查公开前缀只包含两个监测入口，旧生成入口仅出现在删除/迁移语境。
- 检查字段名、分页结构、枚举和错误码与 Schema/测试一致。
- 检查 Markdown 内部链接、标题结构、表格和 Mermaid 语法。
- 检查 `docs/geo-generate/作品引用追踪/` 未恢复。
- 检查文档不包含数据库凭证、Token、真实远程地址或其他敏感信息。
- 执行 `git diff --check -- docs README.md .env.example` 并人工复核最终文档 diff。
- 文档任务不连接数据库，不执行 Alembic upgrade、回填或真实 API 调用。

## 9. 完成标准

1. 前端可以根据专门联调文档完成列表、详情、引用明细、批量新增、导入、模板、导出和删除对接。
2. 功能分支 change-note 已明确总 API 与原型映射的待集成项。
3. 设计、数据流、ER 和操作手册能够解释功能归属、事实来源、表关系和运行方式。
4. README 与 change-note 能导航到当前文档；集成日志由 `test` 阶段更新。
5. 生成域当前文档和 Apifox 不再暴露作品引用追踪。
6. 所有链接与静态检查通过，未修改业务代码或数据库。
