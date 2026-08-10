# 作品引用追踪实施计划

**状态：** 后端主体、代码审核整改和本地数据验收已完成；生产发布验收待执行

**规格真源：** [SPEC.md](./SPEC.md)

**文档导航：** [README.md](./README.md)

**执行方式：** Red-Green TDD，小步迁移，保持监测事实契约不变

**完成证据：** [代码审核整改记录](./REMEDIATION.md)

## 1. 已完成交付步骤

1. 作品引用追踪只接受 `/api/geo-generate`，并通过旧监测前缀不存在和依赖方向测试。
2. API、Schema、作品模型、作品服务、文件服务和链接检查服务归入 `app.geo_generate`。
3. 监测域只保留 URL 规范化、Citation 匹配键双写和历史回填支持，生成域单向复用。
4. 链接检查使用独立 `work_tracking` 队列；Scheduler 以到期租约投递专用 Actor。
5. 保留已发布的 `geo_monitoring_0037`；`0038` 完成作品结构扩展，`0039` 使用 autocommit、锁超时和 PostgreSQL concurrent index 构建已有事实表索引。
6. 发布观测脚本提供作品库存、到期积压、最老延迟、哈希回填余量和三项一致性指标；不保留无生产消费者的进程内计数器。
7. GEO API 文档、Apifox OpenAPI、`FEATURE_CHANGES.md`、README 和专题文档已同步。
8. 专项、生成域、受影响监测、部署、PostgreSQL 迁移、Ruff、Alembic 和文档结构验证已纳入验收。

## 2. 关键文件

- `backend/app/geo_generate/api/work_citation_tracking.py`
- `backend/app/geo_generate/schemas/work_citation_tracking.py`
- `backend/app/geo_generate/services/work_citation_tracking.py`
- `backend/app/geo_generate/services/work_citation_files.py`
- `backend/app/geo_generate/services/work_link_checker.py`
- `backend/app/geo_generate/models.py`
- `backend/app/worker/actors/work_tracking.py`
- `backend/alembic/versions/20260810_0038-geo_monitoring_0038_work_citation_tracking.py`
- `backend/alembic/versions/20260810_0039-geo_monitoring_0039_work_citation_match_index.py`
- `backend/scripts/backfill_observation_citation_url_hash.py`
- `backend/scripts/release_observability.py`
- `backend/tests/geo_generate/test_work_citation_tracking_api.py`
- `backend/tests/geo_generate/test_work_link_checker.py`

## 3. 当前交付边界

- **纳入：** 后端九个 API、确定性引用匹配、导入导出、链接检查异步链路、`0038/0039`、历史哈希回填、本地 PostgreSQL 迁移验证、发布观测和文档。
- **不纳入：** `frontend/` 源码、依赖、路由和配置；曾用于本地真实数据验收的临时页面仅保留在 Git 历史和交接文档中。
- **不扩充：** 不创建监测 Run，不增加 AI 平台采集、模糊或语义引用匹配、第二套引用事实、用户别名管理 API、自动生产启用或未受控公网抓取。
- **发布后置条件：** 数据库备份、迁移、历史哈希回填、对账、查询计划、容量和受控代理验收均由发布阶段执行。

## 4. 发布与回滚

1. 保持 `WORK_CITATION_TRACKING_ENABLED=false` 和 `WORK_TRACKING_LINK_CHECK_ENABLED=false`。
2. 备份数据库并核验实际 revision、字段、索引与历史冲突草稿状态。
3. 由唯一负责人执行 `0038/0039`，部署哈希双写代码，完成 dry-run、正式回填和二次 dry-run。
4. 三项一致性指标、查询计划、API、Worker 和 Scheduler 验收通过后，再显式开启总开关。
5. 回滚时先关闭总开关和链接检查并停止 `worker-work-tracking`；扩展表、字段及回填数据保留，不自动 downgrade。

任何真实数据库写入、数据清理、功能启用、提交或推送都必须由用户明确授权。
