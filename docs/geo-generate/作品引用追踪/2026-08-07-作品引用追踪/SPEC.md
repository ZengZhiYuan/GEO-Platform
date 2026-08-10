# 作品引用追踪规格

**日期：** 2026-08-07
**状态：** 已确认，后端已实现并完成本地真实数据验收；前端不在本次交付范围
**所属域：** GEO 生成与分析
**API 前缀：** `/api/geo-generate`

**文档导航：** [README.md](./README.md)。本文件维护当前工程契约；产品说明、前端字段和历史实施记录分别由导航中对应文档维护。

## 1. 目标

在项目范围内管理已发布作品 URL，并基于监测域已经持久化的 `ObservationCitation` 事实，确定性统计作品是否被 AI 回答引用。功能覆盖概览、信源排行、作品分页、批量添加、XLS/XLSX 原子导入、模板下载、详情、引用证据、软删除和 XLSX 导出。

完整产品口径、页面字段、统计公式、URL 规则、安全边界和原型映射见同目录 [DESIGN.md](./DESIGN.md)。本规格以最新工程边界覆盖详细设计中较早形成的代码归属结论。

## 2. 领域边界

- API、作品模型、Schema、作品服务和链接检查服务归属 `backend/app/geo_generate/`。
- `geo_generate` 可单向依赖 `geo_monitoring` 的项目、平台、Run、Prompt、Observation、Citation、品牌事实和 URL 规范化能力；`geo_monitoring` 不得反向依赖 `geo_generate`。
- 路由只挂载到 `/api/geo-generate/projects/{project_id}/citation-tracking`，不新增 `/api/geo-monitoring` 或 `/api/v1/geo-monitoring` 兼容入口。
- 不创建新的 AI 采集任务；数据新鲜度继续由监测 Run 决定。
- 数据迁移归属监测能力并保留已发布的 `geo_monitoring_0037`（PromptSet 结构指纹）：`geo_monitoring_0038` 负责作品结构扩展，`geo_monitoring_0039` 负责现有引用事实表的哈希/历史 URL 索引及作品复检 NULL-first 排序索引的 PostgreSQL 并发构建。
- 监测域改动仅限 Citation URL 匹配键、确定性写入和历史回填支持；不新增引用事实源，不改变监测域指标公式，也不让监测域依赖生成域。
- 本地 PostgreSQL、独立 Worker/Scheduler、发布观测和部署配置属于运行可靠性支撑，不扩大业务 API 或前端产品范围。
- 本次不交付前端，不增加按标题、裸域名或语义的模糊归因，不增加第二套引用事实表、用户别名管理接口、自动生产启用或真实公网抓取。

## 3. 确定性口径

- 唯一引用事实源为合格 Observation 下 `is_citation=true` 的 `geo_observation_citation`。
- URL 使用版本化规范化结果和 SHA-256 精确匹配；历史哈希为空时只允许规范化 URL 精确兜底。
- 引用事件按 `work_id + observation_id` 去重；引用问题按 `prompt_id` 去重。
- 日期过滤对象是 `Observation.collected_at`，区间为左闭右开；默认项目时区近 7 个自然日。
- 追踪作品数和发布作品数是当前活跃库存，不受日期和平台过滤；引用派生指标受过滤影响。
- 数值由 SQL/Python 计算，不允许 LLM 或 provider 字段覆盖。

## 4. API 契约

基础路径：`/api/geo-generate/projects/{project_id}/citation-tracking`

| 方法 | 路径 | 用途 |
| --- | --- | --- |
| GET | `/summary` | 四项概览、信源排行和数据范围 |
| POST | `/works/batch` | 1～100 条原子批量添加 |
| GET | `/works` | 筛选、排序和分页 |
| POST | `/works/import` | XLS/XLSX 原子导入 |
| GET | `/works/import-template` | 下载 XLS 或 XLSX 模板 |
| GET | `/works/export` | 导出作品汇总与引用明细 |
| GET | `/works/{work_id}` | 作品详情 |
| GET | `/works/{work_id}/citations` | 引用证据分页 |
| DELETE | `/works/{work_id}` | 软删除作品与别名 |

普通响应使用统一 envelope，分页返回 `items/total/page/page_size`。总开关关闭、项目不可见、跨租户和作品不可见统一返回业务码 `40400`。

## 5. 安全与资源边界

- `WORK_CITATION_TRACKING_ENABLED=false` 为默认状态；历史回填和容量验收前不得开启。
- 文件导入限制上传字节、解压字节、ZIP 成员数、压缩比、工作表、行列、公式、宏、外链和合并单元格；任一错误整批回滚。
- 链接检查默认关闭，使用独立 `work_tracking` 队列、原子到期租约和有限并发。
- 生产链接检查必须通过能逐跳阻断非公网地址与 DNS rebinding、并为每次请求强制不可续期墙钟总时限的受控代理；两项能力分别显式确认。
- 外部 HTTP 不在数据库事务内；Canonical、跳转 URL 通过同站点和公网校验后才能成为别名。
- 查询采用 SQL 分页和聚合；同步导出超过作品或引用事件上限时明确失败，不截断。

## 6. 可观测性

至少提供以下进程内指标快照，供发布观测脚本、日志采集或后续 Prometheus 适配读取：

- API 查询次数、失败次数和累计耗时，按 endpoint 分类。
- 链接检查次数，按结果分类；当前到期数量和最老到期任务延迟。
- 导入行数，按结果分类；导出引用事件数。
- 历史引用哈希待回填数量由回填脚本输出并进入发布验收记录。

指标不得包含租户名称、URL、标题、Token 或其他高基数字段。

## 7. 验收标准

- 新前缀全部接口通过，旧监测前缀不存在。
- GEO 生成域可以读取监测事实，监测域源码不导入 `app.geo_generate`。
- 总开关、租户隔离、URL 精确匹配、历史兼容、SQL 分页、导入安全、导出上限、状态机和任务租约测试通过。
- Alembic 单 head，离线 SQL 可生成，回填 dry-run/apply 幂等。
- GEO 生成 API 文档、OpenAPI/Apifox、`FEATURE_CHANGES.md` 与 README 同步。
- 专项回归、`backend/tests/geo_generate`、受影响监测测试和完整后端回归通过；若环境限制导致完整回归未结束，必须如实记录。
