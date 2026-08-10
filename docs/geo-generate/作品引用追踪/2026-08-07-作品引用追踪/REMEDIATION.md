# 作品引用追踪代码审核问题修改与执行记录

**文档状态：** 四轮审核整改均已完成；本文按轮次保留发现、修复与当轮验证证据，较早迁移编号以第四轮结论为准
**当前状态与导航：** [README.md](./README.md)

## 1. 目标与边界

本方案用于修复作品引用追踪后端代码审核中发现的生产安全、数据正确性、性能和运维问题。修改范围仅包含后端、数据库迁移、异步任务、部署配置、自动化测试与接口文档，不包含前端实现。

实施遵循以下原则：

- 默认关闭新功能，先完成数据库扩展、历史数据回填和验收，再显式启用。
- 引用次数只由确定性事实数据计算，不使用标题、域名或模糊文本推断引用。
- 外部网页请求与数据库事务隔离，链接检查与 AI 采集使用不同队列。
- 导入、查询和导出都设置明确的资源上限，避免通过用户输入放大内存或外部请求压力。
- 数据库变更采用 expand-first；应用回滚不自动 downgrade 数据库。

## 2. 问题与修改措施

| 优先级 | 问题 | 修改措施 | 验收方式 | 状态 |
| --- | --- | --- | --- | --- |
| P1 | 缺少功能总开关，迁移和历史回填未完成时接口可能提前暴露 | 新增 `WORK_CITATION_TRACKING_ENABLED`，默认关闭；整组路由统一门禁；补充 Expand → Backfill → Verify → Enable 流程 | 关闭时全部接口返回 `40400`；开启后原有接口测试通过 | 已完成 |
| P1 | 历史 `url_match_hash IS NULL` 引用无法命中兼容路径 | 资格事件查询允许哈希为空的历史行，仅使用规范化 URL 精确匹配兜底；回填脚本只处理真实引用行 | 构造无哈希历史引用，概览、列表和详情均可命中；回填 dry-run/apply 可重复执行 | 已完成 |
| P1 | 链接检查存在 DNS rebinding、IP 字面量、任意端口和代理信任边界风险 | 拒绝 IP 字面量、内部域名、非 80/443 端口及任何非公网 DNS 结果；生产强制使用经确认能逐跳阻断私网和 rebinding 的受控代理 | 地址安全单测、生产配置 fail-fast 测试 | 已完成 |
| P1 | 链接状态一次失败即失效、重复任务并发抓取、检查任务挤占采集队列 | 使用原子到期租约去重；瞬时失败累计三次、404 连续两次才失效，403 保持正常；新增独立 `work_tracking` 队列和专用 Worker | 状态阈值、重复租约、调度及部署契约测试 | 已完成 |
| P1 | 未验证 Canonical/最终 URL 即持久化，可能污染别名和信源域名 | Canonical/最终 URL 必须同站点且通过公网地址校验后才能写入；按被接受 URL 更新规范域名和同域信源分类 | 跨站/不安全 Canonical 与域名更新测试 | 已完成 |
| P1 | 列表、明细、概览先全量加载再分页或聚合，数据增长后内存和响应时间不可控 | 改为 SQL `COUNT + LIMIT/OFFSET`、CTE 和窗口聚合；导出先计数再加载；模板下载只做轻量项目权限检查 | 页外数据不参与当前页聚合；分页、排序、概览和导出测试 | 已完成 |
| P1 | XLSX 在解析前未限制解压规模，存在 ZIP bomb 风险 | 在 OpenPyXL 前限制 ZIP 成员数、总解压字节、单项压缩比，并继续拒绝宏、外链、公式和合并单元格 | 超解压预算、真 XLS/XLSX 和原子回滚测试 | 已完成 |
| P2 | 生产启用、回填、对账和回滚步骤不完整 | README 增加安全启用顺序、独立 Worker、检查项和回滚步骤；接口与原型映射文档同步 | 文档引用扫描和 `git diff --check` | 已完成 |
| P2 | 迁移时间字段缺少数据库端默认值 | 新表时间字段使用 `server_default=sa.func.now()` | Alembic 单 head 与离线升级 SQL 检查 | 已完成 |

## 3. 分步实施顺序

1. **建立安全门禁与回归基线**：先添加失败测试，覆盖总开关、历史无哈希匹配、地址安全、Canonical、状态语义、SQL 页内聚合和 XLSX 解压预算。
2. **修复确定性引用链路**：统一资格事件查询，恢复历史精确兼容，限制回填范围并补充脚本测试。
3. **修复链接检查链路**：完成 SSRF 输入校验、可信代理门禁、到期租约、状态阈值和 Canonical 校验。
4. **隔离任务资源**：将链接检查 Actor、Scheduler 和部署服务切换到独立 `work_tracking` 队列，补齐发布观测队列清单。
5. **治理数据库访问与文件资源**：列表/明细/概览下推 SQL，导入增加压缩包预算，模板下载移除重型概览查询。
6. **完善生产启用说明**：同步配置样例、README、GEO 生成域 API 文档、`FEATURE_CHANGES.md` 和本方案。
7. **执行验收**：运行专项回归、相邻链路回归、静态检查、迁移检查和文档差异检查。

## 4. 验收记录

- GEO 生成域回归：`backend/tests/geo_generate` 共 `299 passed, 10 skipped`。
- 全后端回归：`backend/tests` 共 `2247 passed, 254 skipped`，无失败；跳过项为按可选依赖或运行环境条件声明的用例。
- 静态检查：本次涉及的 Python 文件通过 Ruff；`git diff --check` 通过。
- 数据库迁移（当轮草稿编号记录，已由第 9 节纠正）：经明确授权，公共测试库当时从 `geo_monitoring_0036` 升至冲突草稿 `0038`，新表、字段及并发索引有效；未执行历史回填，功能开关保持关闭。当前正式迁移链与该库兼容升级结果见第 9 节。
- OpenAPI 导出：从应用重新生成，包含 `27` 条路径、`38` 个操作，其中作品引用追踪 `9` 个操作。
- 实际导入模板：使用当前解析器读取 `.xls` / `.xlsx` 模板成功，识别 `Sheet1` 的“文章链接/文章标题”两列表头；模板不附带业务示例行。

## 5. 上线与回滚

上线前必须完成数据库备份，并保持 `WORK_CITATION_TRACKING_ENABLED=false`。先升级迁移，再执行引用哈希回填的 dry-run 和 apply，对账剩余空哈希、重复作品、引用总量和典型项目，随后部署 `worker-work-tracking` 并完成容量验收，最后才开启总开关。链接检查需要单独开启，并且只有在受控代理已验证能够阻断私网、跨跳转和 DNS rebinding 后，才能设置代理安全确认开关。

出现异常时先关闭 `WORK_TRACKING_LINK_CHECK_ENABLED` 和 `WORK_CITATION_TRACKING_ENABLED`，停止 `worker-work-tracking`，保留已扩展数据库结构。应用可回滚到上一版本，但数据库不默认 downgrade；如需清理新增数据，应在备份和影响确认后另行执行受控脚本。

## 6. 2026-08-10 第二轮代码审核与完善计划

本轮按照 `docs/代码审核要求.md` 重新核对当前工作树、规格、接口、迁移、配置和自动化测试。审核确认无 P0，以下问题在生产启用前完成修复；每项均先补充能够证明现状不符合契约的失败测试，再做最小实现。

### Task 1：修复导入容量契约

**文件：**

- 修改 `backend/app/geo_generate/services/work_citation_tracking.py`
- 修改 `backend/app/geo_generate/services/work_citation_files.py`
- 测试 `backend/tests/geo_generate/test_work_citation_tracking_api.py`

- [x] 增加 101 条真实 XLSX 原子导入测试，证明导入没有错误复用手工批量的 100 条请求 Schema。
- [x] 将内部创建服务改为接受已验证作品列表；HTTP 手工接口仍保持 1～100 条，文件导入保持配置上限 1000 条。
- [x] 验证任一重复或非法行仍整批回滚。

### Task 2：修复排行、预览和品牌稳定排序

**文件：**

- 修改 `backend/app/geo_generate/services/work_citation_tracking.py`
- 测试 `backend/tests/geo_generate/test_work_citation_tracking_api.py`

- [x] 增加信源同引用数时按发布作品数降序、最后按域名升序的测试。
- [x] 平台按引用次数降序并以平台编码打破平局；问题按首次时间与 `prompt_id` 稳定选择。
- [x] 增加目标品牌优先，其余按排名、首次位置、名称和稳定 ID 排序的测试；接口继续返回完整品牌集合。

### Task 3：修复链接别名和发布时间写回

**文件：**

- 修改 `backend/app/geo_generate/services/work_link_checker.py`
- 测试 `backend/tests/geo_generate/test_work_link_checker.py`

- [x] 增加跨规范化域名最终跳转不得成为别名、不得改变信源域名的测试。
- [x] 只接受与 submitted URL 同规范化域名的 redirect/final/canonical 别名；跨站最终地址仅保留为检查结果，不参与引用归因。
- [x] 增加发布时间来源降级、异常早期日期和超过检查时间 24 小时的未来日期测试。
- [x] 按 `article_record > json_ld > open_graph > html_meta` 更新来源；有效年份从 1990 年开始，未来容差为 24 小时，元数据消失不清空旧值。
- [x] 将租约覆盖时间调整为全部允许跳转请求的最坏超时加安全余量，防止长跳转链被并发重复抓取。

### Task 4：补齐确定性 URL 二次比较

**文件：**

- 修改 `backend/app/geo_monitoring/services/collection.py`
- 修改 `backend/app/geo_monitoring/services/fact_normalization.py`
- 修改 `backend/app/geo_generate/services/work_citation_tracking.py`
- 测试 `backend/tests/geo_monitoring/test_work_citation_urls.py`
- 测试 `backend/tests/geo_generate/test_work_citation_tracking_api.py`

- [x] 统一新写 Citation 的 `normalized_url` 为版本化匹配键中的完整规范化 URL。
- [x] 哈希候选命中后继续比较完整 `normalized_url`，历史无哈希行仍只走完整 URL 精确兜底。
- [x] 对同哈希、不同完整 URL 的异常数据拒绝归因，并补充回归测试。

### Task 5：将列表和详情聚合下推 SQL

**文件：**

- 修改 `backend/app/geo_generate/services/work_citation_tracking.py`
- 测试 `backend/tests/geo_generate/test_work_citation_tracking_api.py`

- [x] 增加列表/详情不得调用全量 `_eligible_events()` 的测试。
- [x] 用固定数量 SQL 分组计算引用次数、问题数、首次/最后时间、平台次数和首条问题预览。
- [x] 保持首次引用排序发生在分页前；只有引用明细接口加载当前页事件。

### Task 6：补齐安全、完整的 XLSX 导出

**文件：**

- 修改 `backend/app/geo_generate/services/work_citation_tracking.py`
- 修改 `backend/app/geo_generate/services/work_citation_files.py`
- 测试 `backend/tests/geo_generate/test_work_citation_tracking_api.py`

- [x] 增加作品汇总发布时间/来源、完整聚合字段测试。
- [x] 增加引用明细标题、URL、摘要和提及品牌名称测试。
- [x] 增加以空白、制表符或换行开头的公式注入文本测试，所有外部文本进入 Excel 前统一转义。
- [x] 在计数与加载之间发生并发增长时再次检查作品和事件实际长度，禁止超过上限后静默导出。

### Task 7：验证与文档收口

**文件：**

- 修改 `docs/geo-generate/FEATURE_CHANGES.md`
- 修改 `docs/geo-generate/作品引用追踪/2026-08-07-作品引用追踪/功能说明.md`
- 修改本文件验收记录

- [x] 运行作品引用追踪专项、完整 `backend/tests/geo_generate` 和受影响配置/调度/迁移测试。
- [x] 运行 Ruff、Alembic 单 head、离线升级 SQL、文档引用检查和 `git diff --check`。
- [x] 复核最终差异不包含前端改动、敏感信息、乱码或无关用户改动。

### 第二轮验收记录

- 作品引用追踪专项：`53 passed`。
- GEO 生成域完整回归：`318 passed, 10 skipped`。
- 受影响配置、调度、迁移、部署、发布观测、日志与安全测试：`192 passed`。
- Ruff：本轮涉及的服务与测试文件全部通过。
- Alembic：单一 head 为 `geo_monitoring_0038`，`upgrade head --sql` 成功生成离线 SQL。
- 文档主题目录、`SPEC.md` / `PLAN.md`、内部引用和 `FEATURE_CHANGES.md` 同步检查通过；`git diff --check` 通过。
- 本次后端整改未修改 `frontend/`，且未发现真实凭证或敏感配置值；作品引用追踪前端仍由独立前端项目按[前端交接说明](./前端交接说明.md)接入。

## 7. 2026-08-10 第三轮代码审核与完善记录

本轮曾按 `docs/代码审核要求.md` 使用临时前端验收页面检查下载错误契约。该页面及其修复、测试和构建配置随后因后端-only 交付边界全部清理；本节只保留历史审计证据，不属于当前提交内容。

### 已修复问题

| 优先级 | 问题 | 根因 | 修复与测试 |
| --- | --- | --- | --- |
| P1 | 模板/导出超过上限时无法显示后端 `40945` 业务消息，并会出现重复错误提示 | 下载请求使用 `responseType=blob`，Axios 将非 2xx JSON 错误体包装为 Blob；通用拦截器和同步错误归一化都无法读取其中的 `code/message` | 先增加两个失败测试，分别证明 Blob 被通用 toast 处理和业务错误未解码；随后让通用拦截器把 Blob 错误留给下载调用方，并在下载 API 边界安全解析 JSON Blob。新增测试转绿后，前端全量 `13 passed` |

### 保留建议

- 原 P2 前端分包建议随临时页面清理而退出本次后端交付；若独立前端项目采用类似实现，应在其仓库重新评估包体积和首屏指标。

### 第三轮验收记录

- 后端受影响专项：`253 passed`；Ruff 通过。
- PostgreSQL 迁移往返与约束：隔离库 `6 passed`；Alembic 单一 head 为 `geo_monitoring_0038`。
- 临时前端验收（相关实现已清理）：`13 passed`；TypeScript/Vite 生产构建和 ESLint 通过。
- 完整后端回归在 10 分钟工具上限时运行至约 `84%`，期间无失败输出；由于命令未自然结束，本轮不将其记录为完整通过，合并前仍应由 CI 完成全量回归。
- 未执行真实公网链接检查；生产启用仍须完成受控代理、历史哈希回填和容量验收。

## 8. 2026-08-10 远程分支对齐与迁移冲突处理（过渡方案，已被第四轮纠正）

> 本节保留当时处理过程作为审计记录。第四轮确认 PromptSet `geo_monitoring_0037` 已进入提交历史，不能改写；当前正式迁移身份与发布操作一律以第 9 节为准。

将未提交改动（含未跟踪文件）完整备份后，工作树切换到远程
`dev-feat/fqm-work_citation_tracking` 最新提交并恢复本地修改。Git 文本合并无冲突，但迁移图检查发现
远程 PromptSet 结构指纹迁移与已在公共测试库执行的作品引用结构迁移同时占用
`geo_monitoring_0037`，造成重复 revision 和 Alembic 多 head。

为避免改写已执行迁移，保留作品引用 `geo_monitoring_0037` / `geo_monitoring_0038` 不变，将尚未
进入集成基线的 PromptSet 结构指纹迁移顺延为 `geo_monitoring_0039`，并设置
`down_revision = "geo_monitoring_0038"`。迁移图由此恢复为单一线性链。

### 对齐验收记录

- 分支提交基线：本地与 `origin/dev-feat/fqm-work_citation_tracking` 左右差异为 `0 / 0`；无未合并文件。
- 迁移冲突 Red：迁移基线 `3 failed, 10 passed`，明确复现重复 `geo_monitoring_0037` 和双 head。
- 迁移冲突 Green：迁移基线 `14 passed`；Alembic 单一 head 为 `geo_monitoring_0039`。
- PostgreSQL 迁移往返与约束：隔离库 `6 passed`。
- 监测设置与作品引用受影响回归：`209 passed`。
- 临时前端验收（相关实现已清理）：`13 passed`；TypeScript/Vite 生产构建和 ESLint 通过。构建当时仍有主包超过
  500 kB 的非阻塞告警。
- 本轮迁移与测试文件 Ruff 通过；`git diff --check` 通过。

## 9. 2026-08-10 第四轮全功能代码审核与完善

本轮再次按 `docs/代码审核要求.md` 对 API、Schema、引用资格 SQL、文件导入导出、链接检查、Scheduler/Actor、迁移、OpenAPI 和交接文档进行全链路复核。范围仅含后端、数据库、测试与文档，`frontend/` 保持零改动。

### 已修复问题

| 优先级 | 问题 | 修复与验证 |
| --- | --- | --- |
| P1 | 已发布 PromptSet `geo_monitoring_0037` 被作品迁移复用，已执行旧 revision 的数据库可能跳过真实结构 | 恢复原 `0037` 文件与身份，作品结构/索引顺延为 `0038/0039`；迁移身份测试先失败后通过；`0039` 对冲突草稿测试库增加幂等字段和索引保护 |
| P1 | 引用资格 SQL 仅校验 Alias 项目，脏 Alias 可把其他项目或已删除作品计入概览 | 资格查询强制关联同项目、同租户且未删除的 TrackedWork；跨项目脏数据测试由 `2` 次错误引用转为 `0` |
| P1 | 显式新版本但哈希为空的数据会误走 legacy URL 兜底 | legacy 分支要求 `url_match_version` 与 `url_match_hash` 同时为空，概览/列表/导出共用条件同步修复 |
| P1 | `async` 导入路由在事件循环执行同步 Excel 解析和 SQLAlchemy 操作 | 改为同步路由并从 `UploadFile.file` 限量读取，由 FastAPI 线程池执行；导入容量与原子性回归通过 |
| P1 | HTTPX 单阶段超时无法限制持续滴流响应的总时长 | 使用单调时钟建立总 deadline，在跳转、响应头和每个流块处检查；滴流测试先失败后通过 |
| P1 | Scheduler 投递前不留痕，Worker 停机时相同最老批次重复入队并使后续作品饥饿 | 新增可过期投递令牌；Scheduler 原子保留后再发送，Actor 只接受当前令牌，发送失败释放未投递保留；连续扫描测试第二轮投递为 `0` |
| P1 | legacy URL OR 分支没有可用索引 | `0039` 并发新增 `(normalized_url, observation_id)` 部分索引，并严格限定真实引用、版本/哈希为空和 URL 非空 |
| P2 | 历史无哈希证据无法返回实际 canonical/redirect 别名类型 | legacy 证据按完整 `normalized_url` 映射别名，回归测试返回真实类型 |
| P2 | JSON OpenAPI 响应退化为任意 object，文件接口缺少二进制媒体类型 | 7 个 JSON 接口增加 Pydantic 响应模型，模板/导出声明 XLS/XLSX 媒体类型；品牌身份 ID 收紧为必填 |

### 当前正式迁移链

```text
geo_monitoring_0036
  → geo_monitoring_0037  PromptSet schema_fingerprint（已发布，禁止改写）
  → geo_monitoring_0038  作品引用字段、新表、约束和新表索引
  → geo_monitoring_0039  哈希/legacy URL 并发索引与冲突草稿测试库兼容保护
```

### 发布边界

- 功能开关和链接检查开关继续默认关闭。
- 正式启用前必须完成数据库备份、`0038/0039` 迁移、历史哈希回填、数据对账、PostgreSQL 查询计划和容量验收。
- 曾执行冲突草稿 `0037/0038` 的测试库不得手工改写 `alembic_version`；备份后执行当前 `0039` 并重新核验 PromptSet 字段、作品表、两个引用索引与 revision。
- 本轮没有修改、提交或交付任何前端源码。

### 验收记录

- 作品引用及受影响配置、调度、安全、发布观测专项：`266 passed`。
- GEO 生成域完整回归：`337 passed, 10 skipped`。
- PostgreSQL 迁移往返、迁移辅助与迁移基线：`21 passed`。
- Ruff：本轮涉及的 API、Schema、服务、模型、调度、Actor、迁移和测试文件通过。
- Alembic：单一 head 为 `geo_monitoring_0039`，离线 SQL 包含两个 `CREATE INDEX CONCURRENTLY IF NOT EXISTS`。
- 本地冲突草稿库从旧 `0038` 兼容升级至当前 `0039`；PromptSet 字段、投递令牌和两个引用索引均已核验，原有 `13` 条作品、`13` 条别名、`64` 条 Observation、`333` 条 Citation 保留。
- OpenAPI：`27` 条路径、`38` 个操作，其中作品引用追踪 `9` 个；品牌身份 ID 为必填。
- 主题目录共 `10` 份 Markdown 的内部链接检查无缺失；前端目录无内容差异。

## 10. 2026-08-10 远程对齐、边界确认与提交前独立复核

### 远程对齐结果

- 获取远程 `dev-feat/fqm-work_citation_tracking` 后，本地 HEAD 与远程均为 `08d9ce46359288b9d1b9a5ca18e817f53f207e3a`，ahead/behind 为 `0 / 0`。
- 全部已跟踪和未跟踪修改先保存到 `codex-backup-before-remote-align-2026-08-10`，再以 `stash apply --index` 恢复；恢复无文本冲突，备份 stash 保留。
- 当前工作树继续承载用户原有修改；未提交、未推送、未合并，`frontend/` 保持零内容差异。

### 独立复核确认并修复的问题

| 优先级 | 问题 | 修复与 Red-Green 证据 |
| --- | --- | --- |
| P1 | 同项目但错误租户的 Work/Alias 组合可进入概览，脏租户 Alias 可在详情显示或被删除 | 作品与别名查询统一追加当前租户、项目和软删除条件；Red 实际出现 `citation_count=2` 和额外别名，Green 后概览为 `0`、详情隐藏且删除不修改其他租户别名 |
| P1 | PostgreSQL 升序默认 `NULLS LAST`，首次检查任务可能被到期积压长期饿死 | Scheduler 显式 `NULLS FIRST`；PostgreSQL Red 选中到期行，Green 在 batch size 1 时优先选中首次检查行 |
| P1 | legacy 完整 `Text` B-tree 键存在多字节长 URL 索引项风险 | `0039` 改为 `substr(normalized_url, 1, 256)` 表达式候选索引，所有 legacy 查询先比较前缀、再比较完整 URL；PostgreSQL 迁移和迁移后长 URL 写入通过 |
| P1 | 应用总 deadline 无法覆盖阻塞在慢响应头内部的硬墙钟时限 | 明确应用预算与代理硬时限边界；生产开启链接检查时新增 `WORK_TRACKING_LINK_CHECK_PROXY_ENFORCES_HARD_TIMEOUT=true` fail-fast，必须与 SSRF/DNS rebinding 代理确认同时满足 |
| P1 | `url=NULL, normalized_url!=NULL` 的历史事实不进入回填和发布观测 | 候选条件改为两者任一存在；normalized-only dry-run/apply/remaining 和发布观测 Red-Green 通过 |
| P2 | 导出计数后并发增长时会先全量加载再拒绝 | `_eligible_events` 在 SQL 层只读取 `max_events + 1`，保留竞态复核但限制内存物化 |
| P2 | Actor 的 Dramatiq 重试无法越过已经推进的认领租约 | Actor `max_retries=0`，失败补偿统一由 Scheduler 到期扫描负责，避免误导和无效重试 |
| P2 | 导入配置允许 10,000 行，但解析器安全上限固定 1,000 行 | 配置上限收紧为 1,000，与 XLS/XLSX 的表头加 1,000 数据行保持一致 |
| P2 | README 队列数量仍是旧描述 | 更新为包含 `work_tracking` 的五队列，并同步发布检查说明 |
| P2 | Scheduler 已使用 `NULLS FIRST`，但 PostgreSQL 复检索引仍为默认 `NULLS LAST` | ORM 按方言声明等价索引；`0039` 并发替换为 `(next_check_at ASC NULLS FIRST, id)`；模型契约先失败后通过，PostgreSQL 迁移往返通过 |

### 范围边界结论

- 当前新增内容均是九个后端 API 的确定性、安全、迁移、异步可靠性和本地/发布验收支撑，没有增加新的页面、AI 采集、模糊/语义引用归因、第二套事实表或用户别名管理 API。
- 应用代码不自动运行历史回填、不自动开启总开关或链接检查、不执行真实公网付费/抓取；这些继续属于发布后置条件。
- 前端仅按既有交接契约接入；本轮没有前端源码、依赖、路由或配置差异。

### 本轮分项验证

- GEO 生成域完整回归：`341 passed, 10 skipped`。
- 配置、调度、安全、发布观测、监测 URL、部署、日志与迁移基线：`205 passed`。
- PostgreSQL 迁移往返、迁移辅助与迁移基线：`23 passed`；包含首次任务公平性和多字节长 URL 表达式索引场景。
- 最终代码树完整后端回归：`2316 passed, 248 skipped`。
- 本地 `geo_platform` 保持 `geo_monitoring_0039`，重建 legacy 表达式索引及复检 NULL-first 索引后仍保留 `13` 条作品和 `333` 条 Citation。
- Ruff、OpenAPI、文档链接、敏感信息、最终 Git/远程状态与前端零差异均纳入提交就绪门禁。
