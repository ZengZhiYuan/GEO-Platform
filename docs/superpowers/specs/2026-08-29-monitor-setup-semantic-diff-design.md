# 监测设置语义差异化保存与历史运行兼容迁移设计

> 日期：2026-08-29
>
> 状态：已确认设计，待实施
>
> 范围：GEO 监测域的监测设置保存、PromptSet 版本、目标品牌兼容版本、历史 Run 数据迁移与数据大盘默认筛选
>
> 关联设计：`docs/superpowers/specs/2026-08-27-competitor-lifecycle-metric-scope-design.md` 第 6.5 节

## 1. 背景

`PUT /api/geo-monitoring/projects/{project_id}/monitor-setup` 是项目监测配置的完整保存入口。请求同时携带目标品牌、竞品、核心词、问题、平台和采集开关；其中只有目标品牌、平台、核心词和问题属于 Prompt 定义，竞品不属于 Prompt 定义。

现有实现先按请求写入目标品牌、竞品、别名和核心词，再计算 `definition_fingerprint` 并决定是否创建新的 PromptSet。这个顺序有两个问题：

1. 即使语义未变，也可能对 ORM 实体重复赋值，使审计时间产生无意义更新；
2. 发生“仅删除竞品”的保存时，若请求中的其他定义字段被客户端意外转换（例如空串与 `null`、遗漏字段、过期快照），后端会在写入后得到新指纹并切换 PromptSet。历史 Run 的 Observation 仍关联旧 Prompt ID；若数据大盘再携带当前 PromptSet 的 ID 作为筛选，所有历史 Observation 会被排除，页面显示为空。

已确认的产品规则保持不变：竞品增删改、别名修改、启停或恢复均不得改变 PromptSet 的 ID、版本号、定义指纹和 Prompt 行。目标品牌、平台、核心词或问题的真实语义变化仍必须创建新 PromptSet。

此外，`geo_monitoring_0056` 为安全起见将旧 Run 的品牌范围标记为 `legacy:*`，并在无法证明目标范围未变时为项目生成新的 `tsv_*` 目标范围版本。这避免了错误合并，但会让新逻辑上线前、仍符合旧版“当前 active PromptSet 版本相同即可连续统计”口径的历史数据被数据大盘排除。本设计增加一次性历史数据适配迁移，以恢复这部分覆盖；迁移不改变当前或未来的运行时业务逻辑。

## 2. 目标与非目标

### 2.1 目标

- 在任何数据库写入前，以服务端规范化后的事实比较当前配置与请求配置；
- 对无变化的实体不赋值、不产生 `updated_at` 更新；
- 仅竞品变化时，独立完成竞品生命周期变更，不滚动 PromptSet，也不更新 `target_scope_version`；
- 定义项真实变化时，继续在同一事务内创建完整的新 PromptSet 并归档旧版本；
- 保持 `PUT monitor-setup` 的全量保存语义和现有响应形状；
- 防止大盘“未选择问题”时因当前 Prompt ID 与历史 Run Prompt ID 不同而错误过滤历史数据；
- 对所有当前生效项目，适配新逻辑部署前符合旧 PromptSet 口径的 `legacy:*` 历史 Run，使多日数据大盘可在既有严格兼容判定下覆盖这些数据。

### 2.2 非目标

- 不把竞品重新纳入 Prompt 定义指纹；
- 不原地修改已激活 PromptSet、历史 Prompt 或历史 Observation；
- 不自动回滚已经错误换版的生产数据；受影响项目须在确认历史配置后进行单独、可审计的修复；
- 不通过前端比较来决定服务端是否写入；
- 本次不引入配置版本号 / ETag 的乐观并发协议。它可作为后续针对多个管理员并发编辑的独立增强；
- 不修改 `ObservationScope` 的版本兼容判定，不以查询时特判将任意 `legacy:*` 当作 `tsv_*`；
- 不修改项目当前配置、PromptSet、Prompt、Observation、确定性指标或非 `legacy:*` Run；
- 不将不同 `prompt_set_version`、采集来源、归一化版本或指标版本的 Run 强行并入同一 cohort。

## 3. 已确认决策与不变量

### 3.1 后端是唯一事实源

前端可比较本地表单以减少无效提交，但不可承担最终判断。后端持有项目行锁、当前数据库状态、归一化规则和完整事务边界，必须以其计算结果决定写入及版本滚动。

### 3.2 比较采用语义快照，不比较原始 JSON

比较前统一执行已有的清洗和稳定排序规则：文本去首尾空白、问题文本空白收敛、平台去重排序、品牌词归一化去重、问题按 `(sort_order, prompt_code)` 排序。`null` 与空串按现有可选文本规则归一化。

不得以原始请求 JSON、前端数组顺序、ORM 的 `updated_at` 或数据库主键作为定义变化依据。

### 3.3 Prompt 定义变化的唯一判据

候选 `definition_fingerprint` 与当前 active PromptSet 的 `definition_fingerprint` 不同，或不存在 active PromptSet，才允许创建新 PromptSet。

`definition_fingerprint` 的输入继续严格限定为：平台、目标品牌定义、核心词定义与问题定义；竞品绝不参与。该规则由 `compute_definition_fingerprint()` 保持单一事实来源。

### 3.4 无效写入禁止

相同的全量 `PUT` 必须为幂等操作：不更新任何业务实体、不换 PromptSet、不换 `target_scope_version`、不产生新的 Prompt 行。只有实际变动的表行可进入 SQLAlchemy dirty 集合。

## 4. 方案概览

将 `persist_monitor_setup()` 重构为“计划（plan）→ 应用（apply）”两阶段，继续由现有 `lock_project_configuration()` 建立项目级事务锁。

```text
请求 payload + 当前数据库状态
            │
            ▼
构造规范化 MonitorSetupCandidate（无 ORM 写入）
            │
            ▼
计算 MonitorSetupDiff（无 ORM 写入）
            │
      ┌─────┴──────────────────┐
      ▼                        ▼
仅竞品 / 非定义变更          定义变更
按 diff 定向更新              更新定义实体 + 创建新 PromptSet
      └─────┬──────────────────┘
            ▼
仅在必要时同步 target_scope_version，提交后失效缓存
```

## 5. 候选快照与差异模型

### 5.1 `MonitorSetupCandidate`

新增内部不可变值对象，仅在服务层使用，不进入 API Schema：

- `definition`：平台、`TargetBrandDefinition`、`CoreKeywordDefinition[]`、`PromptDefinitionQuestion[]` 和计算出的 `definition_fingerprint`；
- `target_scope`：仅影响目标品牌识别范围的目标品牌标准名与启用别名，并附带候选 `target_scope_version`；
- `competitors`：以既有 `brand_id` 或规范化名称解析的期望 active 竞品集合及别名；
- `collection_options`：深度思考、联网搜索、截图等非 Prompt 定义采集选项；
- `schedules`：期望的调度集合。

候选构造阶段只读取数据库。品牌 ID 归属、名称冲突、平台有效性、问题与核心词关联等校验仍在此阶段完成；校验失败时零写入。

### 5.2 `MonitorSetupDiff`

差异对象至少提供下列布尔值和变更集合：

| 字段 | 含义 | 影响 |
| --- | --- | --- |
| `definition_changed` | 候选定义指纹与 active 指纹不同 | 创建新 PromptSet |
| `target_scope_changed` | 目标标准名或启用别名的识别范围变化 | 更新 `target_scope_version` |
| `target_changed` | 目标品牌定义任一持久化字段变化 | 更新目标品牌 / 别名 |
| `competitors_changed` | 竞品的新增、删除、恢复、改名、别名或状态变化 | 仅更新竞品生命周期数据 |
| `core_keywords_changed` | 核心词业务字段集合变化 | 更新核心词；同时应为定义变化 |
| `questions_changed` | 问题定义集合变化 | 仅在定义变化时创建新 Prompt 行 |
| `platforms_changed` | 选中平台集合变化 | 更新项目平台；同时应为定义变化 |
| `collection_options_changed` | 非定义采集开关变化 | 更新项目采集选项，不换 PromptSet |
| `schedules_changed` | 调度集合变化 | 调度协调，不换 PromptSet |

不变量：`target_scope_changed` 必须蕴含 `definition_changed`；`core_keywords_changed`、`questions_changed` 和 `platforms_changed` 也必须蕴含 `definition_changed`。竞品变化和采集开关 / 调度变化均不得蕴含 `definition_changed`。

## 6. 保存流程

### 6.1 计划阶段

1. 校验项目状态，并使用 `SELECT ... FOR UPDATE` 锁定项目；
2. 一次性加载当前目标品牌及别名、全部竞品（含软删 / disabled）、核心词、active PromptSet 及其 Prompt、项目采集配置和调度；
3. 规范化请求，解析候选问题和候选竞品身份；
4. 构造 `MonitorSetupCandidate`；
5. 计算 `MonitorSetupDiff`，此阶段不得添加、删除或修改 ORM 实体；
6. 若 `definition_changed=False`，要求候选定义指纹与当前 active 指纹相等，复用原 active PromptSet。

对于 `definition_fingerprint` 为空的历史 active PromptSet，沿用迁移后的兼容策略：先从当前持久化定义重建指纹后再比较；不得在一次保存中以空指纹强制创建新版本。

### 6.2 应用阶段

按 diff 定向调用现有生命周期逻辑，并将无条件赋值改为“新旧值不同才赋值”的辅助方法：

1. `target_changed` 时更新目标品牌和目标别名；否则完全跳过目标品牌与别名写入；
2. `competitors_changed` 时调用竞品状态机；否则跳过 `_replace_competitors()` 与竞品别名同步；
3. `core_keywords_changed` 时更新核心词；否则跳过核心词同步；
4. `platforms_changed`、`collection_options_changed` 时分别更新对应项目字段；
5. `schedules_changed` 时协调调度；
6. `target_scope_changed` 时才调用 `sync_target_scope_version()`；
7. `definition_changed` 时调用 `activate_prompt_definition_if_changed()`；否则直接复用计划阶段读取的 active PromptSet，绝不创建 Prompt 行；
8. 提交事务成功后，若竞品、定义或会影响大盘的采集配置变化，调用一次 `invalidate_project_scope_cache(project_id)`。

任何步骤异常都回滚整个事务；缓存失效继续保持 best-effort，不影响已提交的业务配置。

### 6.3 字段级 no-op 规则

- 目标品牌：仅在名称、官网、描述或别名实际变化时赋值；
- 品牌别名：仅对新增、软删、恢复、启停或匹配语义变化的别名修改行；
- 竞品：仅对集合差异、改名、恢复、状态或别名变化修改行；竞品软删不触碰 PromptSet；
- 核心词：仅对新增、删除、恢复、描述、排序或启用状态变化修改行；
- 项目：平台数组按规范化集合比较；深度思考、搜索、截图等 JSON 映射按规范化值比较；
- 调度：由现有 reconcile 逻辑继续处理，但必须保证相同集合不写入。

SQLAlchemy 的相等赋值检测只是一层保护，不作为设计正确性的依据；服务层必须先判定语义差异，避免无意义的同步函数调用及隐式副作用。

## 7. 数据大盘筛选协作

大盘 API 保持现有语义：`prompt_ids` 未传表示不按 Prompt 过滤；显式传空或非法 ID 才表示空范围。

前端规则：

1. 用户未显式选择问题时，禁止传递“当前 active PromptSet 的全部 Prompt ID”；
2. 仅在用户主动选择具体问题时传 `prompt_ids`；
3. PromptSet 确实换版后，清空旧问题筛选并要求用户重新选择，不能将新 Prompt ID 自动用于历史 Run；
4. 前端本地 diff 可用于禁用“无改动保存”按钮或减少请求，但不得替代后端 diff。

后端不得把新 Prompt ID 自动映射到历史 Prompt ID。显式问题筛选表达的是用户选择，自动映射会改变查询语义并掩盖真实的配置版本边界。

## 8. 错误处理与可观测性

- 计划阶段校验错误沿用现有业务错误码；任何错误都不得产生部分写入；
- 增加结构化 info 日志：`project_id`、各 diff 布尔值、`definition_changed`、旧 / 新指纹前 12 位、复用或新建的 PromptSet ID；不得记录 Prompt 原文、品牌隐私字段或凭证；
- 增加计数指标：`monitor_setup_noop_total`、`monitor_setup_competitor_only_total`、`monitor_setup_prompt_roll_total`；
- 若一次请求只包含竞品变化但 `definition_changed=True`，记录 warning 及候选定义字段差异摘要，便于发现客户端序列化问题。

上述 warning 是诊断信号，不得通过“忽略目标品牌变化”来强行阻止换版；若规范化后的目标、平台、核心词或问题确实不同，换版仍是正确行为。

## 9. 测试设计

### 9.1 服务层单元测试

- 完全相同的全量请求：所有业务表 `updated_at` 不变，active PromptSet 和 Prompt ID 不变；
- 仅删除一个或多个竞品：仅对应竞品及其必要别名变更，PromptSet ID、版本号、定义指纹、Prompt ID、`target_scope_version` 均不变；
- 仅新增、改名、改别名、disabled / 恢复竞品：验证既有 `activation_generation` 规则，且不换 PromptSet；
- 分别改变目标品牌、平台、核心词、问题：每种场景精确创建一个新 PromptSet，并归档旧 active；
- 仅修改截图、搜索 / 深度思考开关或调度：更新对应配置，但不换 PromptSet；
- 空串 / `null`、数组重排、重复平台和品牌词：规范化后判定为无定义变化。

### 9.2 API 与 PostgreSQL 集成测试

- 两次相同 `PUT` 的第二次不产生定义 / 品牌 / 核心词 UPDATE；
- `PUT` 仅删除竞品后，`GET monitor-setup` 正确返回剩余 active 竞品，历史 Run 仍可被 `dashboard/overview`（无 `prompt_ids`）读取；
- 真实换版后，默认大盘仍能读取最近合格 Run；显式传新 Prompt ID 查询旧 Run 返回 `unavailable`，符合筛选语义；
- 并发保存时，项目锁保证最终结果来自串行化的完整事务，无半成品 PromptSet 或竞品集合；
- 缓存开启时，变更后的首次大盘请求不得命中变更前数据。

### 9.3 历史运行兼容迁移测试

- 当前 active 项目中，符合候选条件且 `prompt_set_version` 与当前 active PromptSet 的 `version_no` 相等的 `legacy:*` Run，被改为该项目现有 `tsv_*`；迁移后 7 天和 30 天 scope 均能纳入这些 Run；
- 提示词集版本不同的 `legacy:*` Run 保持不变；`tsv_*` Run 保持不变；
- inactive 项目、已删除 Run、未完成 / 分析未完成、完整性失败、缺失事实架构 / 归一化 / 指标版本的 Run 保持不变；
- 一个项目存在候选 Run 却没有唯一 active PromptSet，或项目当前 `target_scope_version` 不是 `tsv_*` 时，迁移在任何更新前失败并整体回滚；
- 重复执行迁移时更新数为零，结果不变；
- PostgreSQL 与 SQLite 在线迁移均覆盖；`alembic upgrade head --sql` 可以输出等价的 PostgreSQL 预检和更新 SQL，不依赖运行时服务连接。

## 10. 历史运行兼容迁移

### 10.1 定位与边界

新增一次性的 `geo_monitoring_0057` Alembic **数据迁移**。它只适配新目标范围版本逻辑部署前遗留的 `legacy:*` Run；不修改任何服务、接口、定时任务、新 Run 创建路径或 `ObservationScope._is_version_compatible()` 的判断。

因此迁移后，查询仍按既有五条版本轴（PromptSet、目标范围、采集来源、归一化版本、指标版本）严格筛选。历史数据之所以能够重新覆盖，是因为其中唯一过渡性的 `legacy:*` 目标范围标记被校准为当前项目已经生效的 `tsv_*` 版本，而不是放宽了兼容规则。

### 10.2 全局候选规则

迁移遍历所有状态为 `active` 且未删除的项目。对每个项目，只处理同时满足下列条件的 Run：

1. `target_scope_version` 以 `legacy:` 开头；这是“新逻辑部署前的旧范围标记”的唯一识别条件，不依赖部署日期或 Run ID；
2. Run 符合当前 `ObservationScope._is_candidate_eligible()` 的数据大盘候选条件：未删除、运行和分析均为 `completed` 或 `partial_success`、完整性为 `passed`、已完成，且事实架构、归一化版本和指标版本均非空；
3. Run 的快照 `prompt_set_version` 精确等于该项目当前唯一 active、未删除 PromptSet 的 `version_no`；这是对旧业务统计口径的直接表达，比较版本号而非 PromptSet 主键；
4. 项目当前 `target_scope_version` 以 `tsv_` 开头。

命中后仅执行：

```text
geo_monitor_run.target_scope_version = geo_monitor_project.target_scope_version
```

不得更新 Run 的 `prompt_set_version`、采集来源、归一化 / 指标 / 事实架构版本、完成时间、状态、Observation 或项目配置。提示词集版本不相同的历史 Run 继续隔离；即使目标范围被校准，既有运行时逻辑仍会阻止采集来源、归一化版本或指标版本不同的 Run 合并。

### 10.3 预检、原子性与审计

- 对不存在候选 `legacy:*` Run 的项目，不做任何校验或更新；
- 对存在候选 Run 的项目，若 active PromptSet 不是唯一记录、其 `version_no` 为空，或项目当前目标范围不是 `tsv_*`，迁移必须在写入前报错并整体回滚，不能猜测版本或静默跳过；
- 升级事务内先完成全局预检，再执行更新；任一项目不满足前置条件时，任何项目的数据均不得被改写；
- 迁移输出总候选数、总更新数和每项目更新数，但不得输出品牌文本、Prompt 原文或连接凭证；
- 更新条件始终保留 `target_scope_version LIKE 'legacy:%'`，故升级重试或重复执行不会二次改写已经校准为 `tsv_*` 的 Run；
- 原始 `legacy:*` 值不在业务表另存副本。因此没有自动 downgrade；生产执行前必须备份数据库，回退依赖备份恢复和对应版本的应用程序。

### 10.4 迁移兼容性与缓存

迁移不引入表结构，也不调用运行时服务或外部 Redis。新的 eligible Run 集合会生成不同的 scope / data fingerprint，旧分析缓存键不会被复用；过期缓存可按现有 TTL 自然淘汰。

该迁移必须同时支持 PostgreSQL 与测试使用的 SQLite 在线升级。生成 PostgreSQL 离线 SQL 时，预检和 `UPDATE ... FROM`（或等价相关子查询）必须完整输出；离线生成只产出脚本，不视为已经执行了数据校准。

## 11. 发布与数据修复

1. 在生产数据库备份完成后，先在同结构的脱敏副本执行迁移预检，确认候选 / 更新数符合预期；
2. 发布包含差异化保存逻辑、前端默认不传 `prompt_ids` 调整和 `geo_monitoring_0057` 的版本；历史兼容迁移不改变该发布中任何运行时判定；
3. 执行 Alembic 在线升级并记录每项目更新数；若预检失败，停止发布并修复异常项目配置，禁止人工改写历史 Run 绕过预检；
4. 对有候选历史数据的项目，验证 7 天、30 天大盘的 `run_ids` 覆盖迁移前被排除的 Run，且 `excluded_incompatible_run_count` 按预期下降；
5. 验证提示词集版本不同及其他版本轴不同的 Run 仍被排除；
6. 生产验收包含“仅竞品删除后大盘可读取历史 Run”的真实数据库只读验证。

## 12. 影响文件与完成标准

预期主要改动：

- `backend/app/geo_monitoring/services/monitor_setup.py`：候选快照、diff、定向写入与 no-op 赋值；
- `backend/app/geo_monitoring/services/project_configuration.py`：复用 / 补充规范化定义和目标范围的纯函数；
- `backend/app/geo_monitoring/services/dashboard.py` 与相关前端调用：仅在默认问题筛选行为需要调整时修改；
- `backend/alembic/versions/`：新增 `geo_monitoring_0057` 的全局历史 Run 兼容数据迁移；
- `backend/tests/geo_monitoring/test_monitor_setup.py`、`test_project_configuration.py`、`test_dashboard_api.py`、`test_competitor_scope_migration_contract.py`：补充上述回归与迁移契约测试；
- `docs/change-notes/`：实施时记录监测侧行为和前端筛选契约影响。

完成必须同时满足：

- 仅竞品变更后 active PromptSet、定义指纹和目标兼容版本均稳定；
- 重复相同保存不产生无意义 UPDATE；
- 定义项真实变更仍可靠换版；
- 默认大盘不因当前 PromptSet 与历史 Run 的 Prompt ID 不同而清空数据；
- 不变更运行时兼容逻辑的前提下，符合当前 active PromptSet 版本的 `legacy:*` 历史 Run 可在多日大盘范围内被覆盖；
- 其他版本轴不同、非 `legacy:*` 或不符合候选完整性条件的 Run 仍被严格隔离；
- 专项测试、相关监测回归、`git diff --check` 与 CodeGraph 同步均通过。
