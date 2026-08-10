# 作品引用追踪实施计划

**状态：** 后端主体与本地数据验收已完成；前端任务已撤出本次交付；生产发布验收待执行
**规格真源：** [SPEC.md](./SPEC.md)
**文档导航：** [README.md](./README.md)
**执行方式：** Red-Green TDD，小步迁移，保持监测事实契约不变
**完成证据：** [代码审核整改记录](./REMEDIATION.md)

## 1. 已完成交付步骤

1. 修改契约测试，使作品引用追踪只接受 `/api/geo-generate`，并增加旧监测前缀不存在和依赖方向测试；先观察失败。
2. 将 API、Schema、作品模型、作品服务、文件服务和链接检查服务迁入 `app.geo_generate`；在生成域路由注册。
3. 保留监测域 URL 规范化及 ObservationCitation 哈希双写，因为它们属于监测事实生产链路；生成域仅单向复用。
4. 将链接检查 Actor 从 collection actor 模块拆出，保持独立 `work_tracking` 队列；Scheduler 读取生成域作品模型并投递新 Actor。
5. 将迁移归属监测能力并保留远程已发布的 `geo_monitoring_0037`：`geo_monitoring_0038` 完成作品结构扩展，`geo_monitoring_0039` 使用 autocommit、锁超时和 PostgreSQL concurrent index 构建哈希、历史 URL 及复检 NULL-first 排序索引；业务 API 与服务仍保留在生成域。
6. 增加低基数、线程安全的进程内观测快照并在查询、导入、导出和链接检查路径记录；发布观测脚本读取数据库积压与回填情况。
7. 从监测总文档和 change-note 中移除本功能，更新 GEO API 文档、Apifox OpenAPI、`FEATURE_CHANGES.md`、README 与原型契约。
8. 运行专项、生成域、受影响监测、部署、完整后端、Ruff、Alembic 和文档结构验证。

## 2. 关键文件

- `backend/app/geo_generate/api/work_citation_tracking.py`
- `backend/app/geo_generate/schemas/work_citation_tracking.py`
- `backend/app/geo_generate/services/work_citation_tracking.py`
- `backend/app/geo_generate/services/work_citation_files.py`
- `backend/app/geo_generate/services/work_link_checker.py`
- `backend/app/geo_generate/services/work_tracking_metrics.py`
- `backend/app/geo_generate/models.py`
- `backend/app/worker/actors/work_tracking.py`
- `backend/alembic/versions/20260810_0038-geo_monitoring_0038_work_citation_tracking.py`
- `backend/alembic/versions/20260810_0039-geo_monitoring_0039_work_citation_match_index.py`
- `docs/geo-generate/作品引用追踪/2026-08-07-作品引用追踪/DATABASE_DESIGN.md`
- `docs/geo-generate/作品引用追踪/2026-08-07-作品引用追踪/DATABASE_OPTIMIZATION_PLAN.md`
- `backend/tests/geo_generate/test_work_citation_tracking_api.py`
- `backend/tests/geo_generate/test_work_link_checker.py`

## 3. 回滚

先关闭 `WORK_TRACKING_LINK_CHECK_ENABLED` 与 `WORK_CITATION_TRACKING_ENABLED`，停止 `worker-work-tracking`；应用可回滚，扩展表和哈希字段保留，不自动 downgrade。任何数据清理必须在备份和影响确认后单独执行。

## 4. 临时前端验收执行记录（2026-08-10，不纳入交付）

> **边界变更：** 本节仅保留 2026-08-10 曾执行的临时验收轨迹，不是待提交的前端实施计划。根据后端-only 交付要求，任务 2～5 产生的页面、组件、类型、API 封装、路由、测试依赖和配置均已清理；后续前端实现由独立前端项目负责。

**当时目标：** 用一次性本地页面验证原型中的操作列、详情、引用记录、查看回答和删除闭环，并使用本地 PostgreSQL 数据校验后端契约。

**最终处理：** 后端补测和类型修正保留；所有前端实现均清理。本文中的前端文件清单仅用于历史审计，不能作为当前仓库代码落点。

**技术栈：** React 18、TypeScript 5、Ant Design 5、Axios、Vite、Vitest、React Testing Library、FastAPI、SQLAlchemy、pytest。

### 任务 1：补齐删除与整组功能开关测试，并修正类型标注

**文件：**

- 修改 `backend/tests/geo_generate/test_work_citation_tracking_api.py`
- 修改 `backend/app/geo_generate/services/work_citation_tracking.py`

**步骤：**

- [x] 增加删除成功测试，断言作品和全部别名软删除、列表/详情不可见、相同 URL 可重新添加。
- [x] 增加重复删除、跨项目删除和跨租户删除测试。
- [x] 将功能关闭测试参数化覆盖 summary、列表、新增、导入、模板、导出、详情、引用明细和删除九个入口。
- [x] 运行新增测试，确认既有实现行为；若失败，仅按失败证据修复最小生产代码。
- [x] 将 `seen` 类型改为 `set[tuple[int, str, str]]`。
- [x] 运行作品引用追踪专项、租户隔离和 Ruff。

### 任务 2：建立前端行为测试、类型和 API 边界

**文件：**

- 修改 `frontend/package.json`、`frontend/package-lock.json`
- 创建 `frontend/src/types/workCitationTracking.ts`
- 创建 `frontend/src/api/workCitationTracking.ts`
- 创建 `frontend/src/utils/citationTracking.ts`
- 创建 `frontend/src/utils/citationTracking.test.ts`
- 创建 `frontend/src/test/setup.ts`
- 修改 `frontend/vite.config.ts`

**接口：**

- `buildTrackingQuery(filters): URLSearchParams`：生成带时区、重复 `platform_codes` 的查询参数。
- `normalizeApiError(error): NormalizedApiError`：统一业务 body 与 AxiosError。
- API 封装覆盖 summary、works、batch、import、template、export、detail、citations、delete 和 answer detail。

**步骤：**

- [x] 安装 Vitest、jsdom、React Testing Library 与 ESLint 所需开发依赖。
- [x] 先写日期、重复平台参数、空筛选、错误归一化和下载文件名测试。
- [x] 运行测试并确认因工具/API 尚未实现而失败。
- [x] 添加类型、纯工具函数和 API 封装，使测试通过。
- [x] 运行 `npm run test`、`npm run build` 和 `npm run lint`。

### 任务 3：实现作品引用追踪主页面

**文件：**

- 创建 `frontend/src/pages/CitationTrackingPage.tsx`
- 创建 `frontend/src/pages/CitationTrackingPage.test.tsx`
- 创建 `frontend/src/pages/CitationTrackingPage.css`
- 创建 `frontend/src/components/citation-tracking/AddWorksModal.tsx`

**页面能力：** 日期快捷项和自定义日期、平台多选、四项概览、信源排行、标题/信源/状态筛选、排序、分页、添加、导入、模板下载和导出。

**步骤：**

- [x] 先写页面加载、空库存、真实列表、筛选参数、添加成功刷新和错误状态测试。
- [x] 运行测试并确认页面组件缺失导致失败。
- [x] 实现页面数据状态和请求取消，summary 与 works 并行加载。
- [x] 实现筛选、分页、排序、添加、导入、模板和导出交互。
- [x] 运行页面测试、构建和 lint。

### 任务 4：实现操作列、详情、回答与删除闭环

**文件：**

- 创建 `frontend/src/components/citation-tracking/WorkDetailDrawer.tsx`
- 创建 `frontend/src/components/citation-tracking/AnswerDetailDrawer.tsx`
- 修改 `frontend/src/pages/CitationTrackingPage.tsx`
- 修改 `frontend/src/pages/CitationTrackingPage.test.tsx`

**步骤：**

- [x] 先写“原文使用 `source_url` 且安全打开”“详情并行加载”“平台筛选复用”“查看回答使用 `answer_id`”“删除二次确认并刷新”的失败测试。
- [x] 实现固定操作列和安全外链。
- [x] 实现详情抽屉、引用证据分页、品牌折叠和回答详情抽屉。
- [x] 实现删除确认、关闭详情、清空引用数据和页码校正。
- [x] 运行组件测试、前端完整测试、构建和 lint。

### 任务 5：接入路由、导航和本地项目

**文件：**

- 修改 `frontend/src/router/index.tsx`
- 修改 `frontend/src/layout/MainLayout.tsx`
- 修改 `frontend/.env.example`
- 修改 `frontend/scripts/test-routes.mjs`

**步骤：**

- [x] 先扩展路由测试，要求 `/monitoring/projects/:projectId/citation-tracking` 和“作品引用追踪”菜单存在。
- [x] 运行路由测试并确认失败。
- [x] 注册页面路由；菜单使用 `VITE_DEFAULT_PROJECT_ID`，本地缺省为项目 `5`。
- [x] 运行路由测试和前端完整验证。

### 任务 6：本地真实数据与浏览器全流程验收

**范围：** 本地项目 `5`，不连接公共测试库，不启用真实公网链接检查。

**步骤：**

- [x] 从现有 Citation 中选择可精确命中的 URL，通过 API 添加一条带唯一测试标题的作品。
- [x] 启动或复用本地 API、Redis、前端开发服务器；确认 PostgreSQL 健康。
- [x] 使用浏览器验证页面加载、原文安全打开、详情、引用记录、平台筛选和查看回答。
- [x] 在页面执行删除并确认列表、概览、详情同步刷新；该步骤同时清理本轮测试作品。
- [x] 运行后端专项、前端 test/build/lint、文档引用与 `git diff --check`。
- [x] 更新 `SPEC.md`、`功能说明.md`、`前端交接说明.md`、主题 `README.md` 和 `FEATURE_CHANGES.md` 的当前状态与验证记录。

### 执行与清理结果（2026-08-10）

- 后端任务 1 的删除、租户、功能开关测试和类型标注修正保留在本次后端交付中。
- 临时页面曾完成项目 5 的真实 Citation URL 验证：命中 4 个引用事件、1 个问题、3 个端，并覆盖 30 天统计、详情证据、引用原文、完整回答、新增、搜索、删除和空态。
- 任务 2～5 的前端源码、测试、依赖、路由、环境变量和 Vite 代理配置随后全部清理，不参与提交，也不影响现有前端壳层。
- 临时作品已软删除，验收后活动作品库存恢复为 0；未删除任何监测事实。
- 后续前端团队只需遵循《前端交接说明》的稳定 API 与字段契约，无需继承临时页面实现。

## 5. 当前提交范围确认（2026-08-10）

- **纳入：** 后端 API、Schema、服务、模型，监测 Citation URL 匹配键写入，`0038/0039` 迁移，回填与发布观测脚本，独立 Worker/Scheduler，本地 PostgreSQL 测试支持，自动化测试和项目文档。
- **不纳入：** `frontend/` 下任何源码、依赖、路由、配置或构建产物；第 4 节任务 2～5 只保留为已清理临时验收的历史记录。
- **不扩充：** 不创建监测 Run，不增加 AI 平台采集、模糊/语义引用匹配、第二套引用事实、用户别名管理 API、自动生产启用或真实公网抓取。
- **发布后置条件：** 数据库备份、`0038/0039` 迁移、历史哈希回填、对账、查询计划与容量验收、受控代理安全验收由发布阶段执行；不得因代码合入自动开启开关。
