# 指定项目小红书作品引用标题匹配开发设计

**日期：** 2026-12-10

**状态：** 待实施设计。本文中的新增配置、字段、函数和响应值均为拟开发内容，尚未实现。

**范围：** GEO 监测域的作品引用追踪、相关导出、投影和报告取数。

**需求依据：** 本次对话已确定按项目配置、仅针对小红书、标题精确匹配；`quoted_text` 不参与匹配，同项目小红书作品同名时暂不自动归属。

## 1. 目标与范围

解决小红书同一篇文章因链接形式不同而无法命中已登记作品的问题。项目 ID 通过 `.env` 配置；在指定项目中，追踪作品和采集来源都确认为小红书时，比较标题，不要求 URL 或 URL 哈希相同。

本期实现以下行为：

1. 对指定项目的小红书作品启用整理后的标题精确匹配。
2. 对未配置项目以及未进入小红书标题分支的来源，保留现有 URL 匹配。
3. 对同一项目、同一租户内多篇同名小红书作品，跳过标题归属，避免一次来源同时计入多篇作品。
4. 概览、作品列表、详情、趋势、引用证据、导出和新生成报告使用同一匹配规则。
5. 切换规则和同名作品集合变化后，重建受影响的历史统计。

本期不包含正文或摘要匹配、`quoted_text` 匹配、模糊标题相似度、LLM 判断、联网抓取正文以及修改采集方的原始引用标记。`quoted_text` 继续按现有方式保存和展示。

作品 URL 继续用于作品入库去重、链接展示、链接检查和别名管理。标题匹配改变的是“引用来源属于哪篇作品”的判断，不改变作品登记的 URL 唯一约束。

## 2. 当前实现依据

以下内容来自本次核对的当前代码；历史设计中与当前代码不一致的部分不作为实施依据。

| 当前事实 | 代码入口 |
| --- | --- |
| URL 匹配同时核对版本、哈希和完整规范化 URL；历史无哈希记录使用完整 URL 兼容条件 | [统一匹配条件](../../../backend/app/geo_monitoring/services/work_citation_matching.py) |
| URL 规范化保留查询参数和路径，移除 fragment；链接形式变化仍可能无法相等 | [URL 规范化](../../../backend/app/geo_monitoring/services/citation_urls.py) |
| 作品表有标题、URL、域名、作者，没有正文或摘要；作品标题为 TEXT | [TrackedWork 模型](../../../backend/app/geo_monitoring/models.py) |
| 引用标题和摘要均可空；引用标题列为 VARCHAR(500) | [ObservationCitation 模型](../../../backend/app/geo_monitoring/observation_models.py) |
| 实时事件、证据查询和两种导出路径分别调用 URL 匹配条件 | [追踪服务](../../../backend/app/geo_monitoring/services/work_citation_tracking.py) |
| Run/作品投影分别有 SQLite 构建和 PostgreSQL 集合式暂存路径，当前投影版本为 2 | [投影服务](../../../backend/app/geo_monitoring/services/work_citation_projection.py) |
| 回填脚本也直接使用 URL 匹配；其预期值计算需要同步修改 | [回填与对账脚本](../../../backend/scripts/backfill_work_citation_projection.py) |
| 域名规则已经包含 xiaohongshu.com、xhslink.com；现有分类结果 content_social 同时涵盖多个网站 | [域名分类服务](../../../backend/app/geo_monitoring/services/domain_source_types.py) |
| 配置支持 .env，并支持 Nacos 覆盖；普通 .env 修改不等于所有进程即时更新 | [配置加载](../../../backend/app/core/config.py) |

事件唯一键继续为 `(work_id, observation_id)`。一个回答中的多条匹配来源只形成一个作品引用事件；`matched_citation_count` 保存匹配来源条数，`actual_matched_citation_count` 只计算其中 `is_citation=true` 的来源。

专项契约见[作品引用追踪前端对接接口文档](../../geo-monitor/作品引用追踪前端对接接口文档.md)；已有总/实际双口径见[变更记录](../../change-notes/work-citation-total-and-actual-metrics.md)。本设计仅覆盖匹配方式及其必要的重算和兼容处理，不替代现有统计范围、鉴权和生命周期契约。

## 3. 业务规则

### 3.1 匹配分支

标题分支必须同时满足：项目在配置列表中、作品来源确认为小红书、采集引用来源确认为小红书。

| 项目已配置 | 作品属于小红书 | 引用来源属于小红书 | 采用规则 |
| --- | --- | --- | --- |
| 否 | 任意 | 任意 | 现有 URL 规则 |
| 是 | 否 | 任意 | 现有 URL 规则 |
| 是 | 是 | 否或无法确认 | 现有 URL 规则 |
| 是 | 是 | 是 | 仅按标题规则 |

进入标题分支后，标题为空、标题不相等或存在同名歧义，都不命中，不能再通过 URL 相等兜底。这样才能保证启用后的判断确实按标题执行。

“小红书来源”指被引用文章的网站，不是生成 AI 回答的平台。`Observation.platform_code`、`source_type=content_social` 和 `site_name` 都不能单独作为小红书判据。

### 3.2 来源识别

- 认可 `xiaohongshu.com`、`xhslink.com`，以及具有域名边界的子域名，例如 `www.xiaohongshu.com`。
- 复用现有域名规范化能力，将大小写和末尾点等形式差异按既有规则处理；判断使用 `domain == root` 或 `domain.endswith('.' + root)`。
- `xiaohongshu.com.example.org`、`notxiaohongshu.com` 等不命中。
- 优先使用已规范化的域名。历史缺失值可通过现有规范化入口从已保存 URL 本地解析；不得为匹配发起网络请求，也不得仅凭 URL 字符串包含“小红书域名”判定来源。
- 小红书短链本身属于认可来源，不要求先成功展开链接。未知第三方跳转域名不能仅凭标题相同进入标题分支。
- 来源判断函数统一维护在现有匹配模块；复用域名规范化工具，不复制现有 URL 规范化实现。

### 3.3 标题整理

新增纯函数 `normalize_work_citation_title(value: str | None) -> str | None`，作品侧、引用侧以及历史派生值回填共用。

固定采用以下顺序：

1. 输入为空时返回 `None`。
2. 将全角 ASCII 字符 U+FF01～U+FF5E 转为对应半角字符，将全角空格 U+3000 转为空格。
3. 去除首尾空白，将连续空白字符（含换行、制表符）压成一个普通空格。
4. 结果为空时返回 `None`，否则保留完整结果。

保留大小写、标点、emoji、数字、词序及单个词间空格；不删除平台后缀、不做包含匹配、不做繁简转换，不截断标题。只转换指定全角字符，不使用会额外合并其他字符的宽泛 Unicode 兼容转换。

以下均为规则示例，不是业务数据：

| 作品标题 | 引用标题 | 结果 |
| --- | --- | --- |
| `杭州宋城游玩攻略` | 首尾有空格的同一标题 | 相等 |
| `杭州  宋城攻略` | `杭州 宋城攻略` | 相等 |
| `宋城（杭州）攻略` | `宋城(杭州)攻略` | 相等 |
| `杭州 宋城攻略` | `杭州宋城攻略` | 不相等 |
| `杭州宋城游玩攻略` | `杭州宋城游玩攻略…` | 不相等 |
| `宋城攻略A` | `宋城攻略a` | 不相等 |

作品标题仍保持现有长度契约。引用标题已经被采集方截断时，不通过截取作品标题补救，以免把不同文章归为同一篇。

### 3.4 同名歧义

同名候选集合由以下条件确定：相同项目、相同租户（空租户使用 NULL 安全相等）、未软删除、来源为小红书、整理后标题相同。

- 候选作品数为 1：允许标题匹配。
- 候选作品数大于 1：这些作品均不通过该标题自动获得引用。
- 链接状态为 checking、invalid 或 unknown 的作品仍参与同名判断；链接检查结果不能证明它与另一作品是同一篇文章。
- 按 `work_id` 去重作品候选，多条 URL 别名不能增加候选数。
- 必须先在项目完整作品集合中判断唯一性，再应用列表分页、关键词、平台、发布时间和待重建 work_id 等筛选。
- 不同项目、不同租户或非小红书作品同名，不构成本组歧义；已软删除作品不参与候选。

即使候选数为 1，也只能说明已登记作品中没有歧义，仍无法排除小红书其他作者的同名文章。本期接受这一准确性边界。

### 3.5 总引用与实际引用

匹配成功后的统计沿用现有规则：总引用包含参考来源，实际引用只包含 `is_citation=true`。标题命中不能把 false 来源改成 true。

同一作品、同一回答命中多条标题相同的小红书来源时，引用事件仍只计一次；来源条数按不同 `citation_id` 去重。引用问题数、引用天数继续按现有定义计算，不累加日桶中的去重数。

## 4. 配置设计

拟新增配置：

```dotenv
# 以英文逗号分隔的项目 ID；留空表示所有项目使用现有 URL 规则。
WORK_CITATION_XHS_TITLE_MATCH_PROJECT_IDS=
```

例如 `101,205` 表示启用项目 101 和 205；这两个数字仅为格式示例，部署时替换为真实项目 ID。

在 `Settings` 中使用字符串承接，新增 `parsed_work_citation_xhs_title_match_project_ids() -> frozenset[int]`：空值返回空集合；允许数字两侧空白，重复 ID 去重；非正整数、超出数据库有符号 BIGINT 范围的 ID，以及非空配置中的空项均报配置错误。不得静默忽略错误项。

配置不授予任何资源访问权限，项目和租户鉴权继续执行。发布前在目标数据库核对 ID 存在；不同环境可以配置不同 ID。

沿用现有 `Nacos > 进程环境变量 > .env > 默认值` 优先级。API、投影 Worker、报告 Worker、Scheduler 和回填脚本必须使用一致配置。本期通过受控切换启用，Nacos 动态改值同样必须完成下述切换流程；仅收到配置更新不能宣称历史汇总已换成新规则。

## 5. 统一匹配实现

### 5.1 复用现有模块

扩展 `services/work_citation_matching.py`，保留原 `build_citation_alias_match_condition` 作为 URL 分支基础，不新建平行追踪服务。

拟提供：

- `normalize_work_citation_title(value)`：纯函数，返回完整整理后标题。
- `is_xhs_domain(domain)` 及其 SQL 等价条件：对相同边界样本给出一致结果。
- `WorkCitationMatchPolicy`：冻结一次请求或任务使用的项目 ID、规则代号和匹配代次。
- `build_work_citation_matches(project_id, *, policy, work_ids=None, observation_ids=None)`：返回可组合的 SQL SELECT，至少输出 `work_id`、`citation_id`、`matched_alias_type`，每个作品与来源事实组合只保留一行。

规则代号固定为 `url_v1` 和 `xhs_title_v1`；后者表示“小红书走标题，其他来源走原 URL”。一次查询或任务只读取一次规则快照，后续查询复用该快照。

关系内部使用互斥的 URL 分支和标题分支；标题候选先分组并 `HAVING COUNT(DISTINCT work_id) = 1`。SQL 负责筛选和连接，不在 Python 中遍历全部历史引用与作品两两比较。外层继续连接 Observation/Run，沿用成功、有效、完整性通过、分析终态、项目及租户等现有门禁。

```mermaid
flowchart TD
    A[项目、作品及引用来源] --> B{指定项目且双方均为小红书?}
    B -->|否| C[现有 URL 精确匹配]
    B -->|是| D{整理后标题非空且相等?}
    D -->|否| F[本次标题不归属]
    D -->|是| E{项目与租户内仅一篇同名小红书作品?}
    E -->|否| F
    E -->|是| G[生成作品与来源匹配关系]
    C --> G
    G --> H[按作品与回答去重事件]
    H --> I[总引用及实际引用汇总]
```

### 5.2 接入位置

| 位置 | 必须接入的入口 |
| --- | --- |
| `work_citation_tracking.py` | `_eligible_event_select`、`list_work_citations`、`get_export_citation_rows`、`_get_export_citation_rows_projected` |
| `work_citation_projection.py` | `_build_run_events`、`_build_work_events`、`_run_events_staging_select`、`_work_events_staging_select` |
| `backfill_work_citation_projection.py` | `_raw_expected_event_count`、`_expected_event_values` 以及间接依赖它们的总/实际对账 |
| `work_citation_projection_read.py` | 读取前检查规则和重建发布状态 |
| 作品写入与链接检查 | 写入标题派生值；来源或同名组变化时处理旧统计 |

投影事件不持久化另一套来源副本；原始 `geo_observation_citation.title` 仍是引用标题事实。报告复用现有追踪服务，不实现自己的标题匹配。

## 6. 数据库与索引

### 6.1 标题派生值

为避免每次查询在大表上整理全部标题，拟在 `geo_tracked_work` 和 `geo_observation_citation` 各新增一个可空 TEXT 字段 `title_match_value`，值为本设计的标题整理结果。原 `title` 原样保留。

所有新作品和新引用写入时计算该字段；作品新增/导入统一接入现有创建入口，引用侧接入 `fact_normalization.build_citation_rows`。历史值分批回填。派生值为 NULL 可能表示未回填或空标题，不能据此判断来源不是小红书，也不能以此选择 URL 兜底。

拟新增部分索引：

- 引用：`(substr(title_match_value, 1, 128), observation_id)`，条件为 `title_match_value IS NOT NULL`。
- 作品：`(project_id, substr(title_match_value, 1, 128), id)`，条件为 `is_deleted=false AND title_match_value IS NOT NULL`。

匹配和唯一性查询同时校验标题前 128 个字符与完整 `title_match_value`；前缀只帮助索引查找，相同前缀不能视为标题相同。这复用现有历史 URL 的“前缀索引加完整值校验”方式，避免在任意长度 TEXT 上建立完整 B-tree 键。本方案不新增标题哈希，也不使用 URL 哈希决定标题命中。

PostgreSQL 和 SQLite 的 ORM/迁移定义同步。生产按现有迁移惯例并发建索引并支持中断重试，查询计划验收时确认可利用新增索引。历史派生值只补充可确定的数据，不修改原标题、原引文、`is_citation` 或品牌指标。

### 6.2 项目匹配切换状态

复用 `geo_work_citation_project_projection_state`，拟新增：

| 字段 | 类型与默认值 | 含义 |
| --- | --- | --- |
| `matching_policy_code` | VARCHAR(32)，非空，`url_v1` | 数据库登记的当前目标规则 |
| `matching_generation` | INTEGER，非空，0 | 当前规则或同名组变化对应的代次 |
| `matching_published_generation` | INTEGER，非空，0 | 已完成重建、对账并可供读取的代次 |

约束：规则代号仅允许本设计的两个值；`0 <= matching_published_generation <= matching_generation`。这些字段属于匹配控制状态，不代替现有事实 `source_generation`、请求代次、投影版本或时间覆盖字段。

未配置项目升级后仍以 `url_v1 / 0 / 0` 表示现有规则，保留原可用性判断，不触发全平台重建。已有成功快照的算法版本不因增加字段而直接改写。

本期保留当前通用投影版本 2，通过项目匹配规则和代次区分新口径。这样只配置一个项目时，不要求其他项目全部重投影。后续标题整理算法变化应更换规则代号，并执行同样的受控切换。

数据库结构变化必须新增 Alembic revision；实施时重新检查实际 head，再确定 revision 和文件名。新增可空列、状态默认值及索引，结构迁移阶段不执行无范围的大表标题回填。

## 7. 规则切换、同名组变化与并发

### 7.1 项目规则切换

首次启用、移出配置列表以及未来更换标题规则都采用相同流程：

1. 冻结项目及要覆盖的历史时间范围，核对配置、备份和派生值完整性。
2. 排空旧配置任务，统一相关进程配置；由受控回填入口登记目标规则并增加 `matching_generation`，保留旧发布代次。
3. 按新规则重建范围内事件、日桶和相应状态；即使新匹配结果为零，也必须删除该范围内旧事件并重建旧日桶。
4. 完成来源匹配、事件、日桶的总/实际双口径对账；确认重建期间没有新的规则或同名组变化。
5. 在短事务中核对代次未变化后，将 `matching_published_generation` 推进到本代，开放正常读取。

只改配置不执行切换时，进程期望规则与数据库登记规则不一致，引用统计应返回不可用，不能读取旧汇总并标为新结果。普通请求和旧配置 Worker 不得自行反复修改数据库中的目标规则。

### 7.2 同名作品集合变化

必须覆盖新增/导入、删除、批量 URL 修改，以及链接检查导致的来源域名变化。当前没有单独的标题修改 API，本期不新增；未来增加时也必须使用同一处理入口。

例如，A 原先是唯一同名作品且已记录引用；后来新增同名小红书作品 B：A、B 均进入歧义组，A 的旧引用必须清除。删除 B 后，A 恢复唯一，需要重新扫描历史来源。

在作品写入的同一事务中完成旧/新分组识别；若变化影响既有作品的标题可匹配性，增加项目匹配代次，登记受影响作品及 Run 的重建请求。按作品 ID 锁定已有受影响成员，批量去重后请求重建，事务提交后仍由现有 Dispatcher 派发。新增唯一标题且不影响既有作品时沿用现有新作品回看流程。

旧/新分组的完整范围都要查询，不能只处理本次请求中的作品。Run 集合取已有受影响事件与原始来源候选所在 Run 的并集，包含以前没有命中事件的 Run；将相关旧任务 token/请求状态失效，防止旧任务恢复旧结果。重建失败时保持未发布状态，由既有重试和恢复入口处理。

### 7.3 并发与读取一致性

- 作品库存变更使用项目控制行短事务锁串行判断同名成员，避免两次并发导入分别认为自己是唯一作品；随后按作品 ID 升序锁定受影响的已有作品。
- Actor 的大查询和暂存仍在作品锁外执行。暂存输入冻结规则、匹配代次、作品标题和相关同名候选；最终交换时复核代次、作品输入及既有 token。原 `_load_alias_fingerprint` 应扩展或由统一输入指纹入口替代，历史回填 finalize 同步接入。
- Actor 不在锁外计算阶段持有项目独占锁。实施时核对写路径与交换路径的锁序，用 PostgreSQL 测试验证同组变化、零结果暂存、不同作品并行以及超时重试，避免只在 SQLite 下验证。
- 规则切换或歧义重建尚未发布时，所有相关统计接口通过统一范围入口返回 `query_scope.status=unavailable`、`calculated_period=null`、`reason=matching_rebuild_pending`；配置不一致时 reason 使用 `matching_policy_mismatch`。引用计数为 null，趋势为空，不伪造 0。作品库存和链接状态仍按现有接口返回。
- 实时读取模式也检查同一切换状态，防止与汇总读取、导出或报告混用两种口径。一次多查询请求应在结束前复核代次；发生变化则丢弃本次统计，返回统一不可用结果。
- 正常发布后继续遵守现有 `query_scope` 的 complete/partial/unavailable 与时间水位契约。项目级暂停只覆盖匹配规则变化的重建阶段，不把“一个作品尚未完成普通首次回看”扩展为全项目暂停。

## 8. API、导出与报告契约

### 8.1 API

接口路径、入参、分页和统计字段保持现有定义。匹配条件统一接入以下已有能力：概览、作品列表、作品详情、引用明细、作品趋势、导出、投影重试，以及消费它们的报告。

引用明细 `matched_citations[].matched_alias_type` 当前是字符串，文档枚举为 `submitted/redirect/canonical`。本期扩展一个值 `title`：

| 值 | 含义 |
| --- | --- |
| `submitted/redirect/canonical` | 原 URL 别名匹配，沿用现有选择规则 |
| `title` | 小红书标题命中；不代表新增了一条 URL 别名 |

保留历史字段名以减少结构变更，更新 schema 注释和文档枚举。数据库 `TrackedWorkUrlAlias.alias_type` 仍只保存原三种 URL 别名，禁止写入 `title`。标题命中不能伪装成 `submitted`。本期不额外新增功能相同的 `match_method` 字段。

前端或外部调用方如对枚举做穷尽判断，需要接入新值；仅在实际存在此类依赖时做必要联动，不顺带修改页面。`quoted_text` 原样输出，但不构成命中依据。

### 8.2 导出与报告

- 导出继续使用现有“作品汇总”“引用明细”两张工作表，命中标题、链接和证据来自同一来源集合，不增加另一套统计。
- 新生成报告及读取实时数据的预览使用已发布的新规则；重建阶段沿用已有 unavailable 处理，不把不可用解释成零引用。
- 已冻结报告继续展示原冻结事实，规则切换不修改历史文件或快照。沿用历史快照的再生继续保留原口径；采用新事实生成的新版本按现有 fresh 语义处理。
- 新冻结的内部事实元数据记录匹配规则与代次，供审计使用，不把技术控制字段放入报告正文。

监测侧功能分支实施时新增 `docs/change-notes/work-citation-xhs-title-matching.md`，同步专项前端对接文档、README 和 `.env.example`。两份监测总文档由集成分支按 change-note 同步，本次设计交付不直接修改总文档。

## 9. 历史派生值、重建和回滚

复用 `backend/scripts/backfill_work_citation_projection.py` 承载标题派生值检查/回填、匹配规则切换、重建和对账；新增操作参数在实施计划中落实，保留现有参数和输出键。默认 dry-run，只有显式 `--apply` 才能写数据库。

dry-run 至少报告：目标项目、当前/目标规则、覆盖起止、缺失标题派生值数量、空标题数量、无法确认来源数量、同名组及作品数量、旧/新预期事件差异、总/实际对账差异。空标题本身是允许的缺失证据，不能与“有原始标题但尚未回填派生值”混为一类。

范围必须覆盖要保留并对外提供的历史统计，不可仅使用普通作品默认的 30 天回看就宣称全部历史已经切换。现有 Run 补偿默认窗口为 180 天；更早数据需显式起止范围。规则切换发布前，覆盖所有仍会被接口查询或新报告读取的旧事件；范围外确有保留数据时先纳入重建或明确保持不可用，禁止混合发布。

所有增量补到切换发布前的确定上界，并保持既有 Run 门禁与水位；重建期间新到达的合格 Run 也必须使用同一代规则完成投影。候选 Run 不能仅从旧事件表取得，还需覆盖原始来源中可能产生新命中的合格 Run。重新执行同一范围不增加重复事件，失败后可通过既有状态/游标恢复。

移出项目配置列表属于切回 `url_v1`，同样要重算并对账。应用代码需要回退到不认识本设计字段的旧版本时，先使用新版本完成 URL 规则恢复和统计对账，再回退应用；只删除配置或回退代码无法恢复原统计。生产数据库默认保留新增列和索引，不自动 downgrade。

## 10. 文件改动范围与实施顺序

本节是开发拆分建议，不表示以下内容已实施；不包含自动提交、合并或发布。

| 阶段 | 文件范围 | 交付与验证 |
| --- | --- | --- |
| 1. 配置与标题基础 | `backend/app/core/config.py`、`.env.example`、`models.py`、`observation_models.py`、`services/work_citation_matching.py`、新增 Alembic revision | 配置解析、来源边界、标题整理、字段和索引；先失败测试，再最小实现 |
| 2. 写入与统一匹配 | `services/fact_normalization.py`、`services/work_citation_tracking.py`、`services/work_link_checker.py`、匹配模块 | 新写入派生值、同名唯一关系、实时/明细/导出统一匹配 |
| 3. 投影与切换控制 | `services/work_citation_projection.py`、`work_citation_projection_state.py`、`work_citation_projection_read.py`、按需调整既有 dispatch/maintenance | 两种数据库构建路径、旧任务拒绝发布、同名组变化和统一读取状态 |
| 4. 历史与报告 | 既有回填脚本、受影响报告冻结元数据/测试 | 派生值分批回填、全范围替换、总/实际对账、报告历史兼容 |
| 5. 契约与验收 | `work_citation_schemas.py`、专项测试、专项对接文档、README、监测侧 change-note | 新枚举、切换 reason、跨接口一致性和部署步骤 |

需要写入业务代码时遵循仓库 Red-Green TDD。先阅读同模块 fixture，再为目标行为写失败测试；修复后运行针对性回归。新增字段迁移、SQL 索引和操作脚本另外完成结构与 dry-run 验证。所有后端命令使用 `backend/.venv`，自动化测试使用 SQLite/mock，不访问真实采集平台。

## 11. 验收用例

| 分类 | 场景 | 预期 |
| --- | --- | --- |
| 配置 | 空列表、空白、重复 ID、非法 ID、空项、越界 ID | 空列表关闭；合法去重；非法配置明确报错 |
| 隔离 | 未配置项目中同标题不同 URL | 继续按旧规则，不新增标题命中 |
| 隔离 | 已配置项目中的非小红书文章 | 保留 URL 结果 |
| 来源 | 主域、子域、xhslink 短链、伪造后缀、未知域名、仅 site_name=小红书 | 仅确认域名的来源进入标题分支 |
| 标题 | 小红书同标题不同 URL/不同 URL 参数 | 唯一作品可命中 |
| 标题 | 小红书相同 URL 但标题不同/为空 | 不命中，不回落 URL |
| 整理 | 首尾空白、连续空白、全角 ASCII、标点/大小写差异、超长标题 | 按 §3.3 精确处理，无截断或额外模糊匹配 |
| 引文 | 任意修改或清空 quoted_text | 不改变匹配结果 |
| 歧义 | 同项目两篇同名小红书作品；仅请求其中一篇/一页 | 两篇标题分支均不计入，筛选不改变唯一性判断 |
| 歧义 | 多条别名、同名非小红书作品、其他项目/租户同名、空租户 | 候选数与隔离规则准确 |
| 变更 | 唯一 A 已有历史引用，再新增同名 B | A 旧事件被清除，A/B 不再标题命中 |
| 变更 | 删除 B、变更来源域名、并发导入同名作品 | 重算旧/新组，唯一成员恢复匹配，无双计 |
| 去重 | 同回答多来源、多别名、true/false 混合 | 一件作品一个总事件，actual 只由 true 决定 |
| 门禁 | 无效/失败回答、未通过完整性或分析门禁 Run | 不生成事件 |
| 一致性 | 实时、投影、概览、明细、趋势、XLSX、报告 | 同一范围下匹配来源及总/实际结果可对账 |
| 并发 | 配置切换、同名组变化、暂存零结果、旧任务延迟提交 | 旧结果不能作为新代发布；无死锁或跨作品错误覆盖 |
| 历史 | 超过 30/180 天、匹配由有变无、重复执行、回填中断 | 全声明范围替换，清理旧日桶，幂等且可恢复 |
| 可用性 | 配置与数据库不一致、重建失败、发布中代次再次变化 | 统一 unavailable/null，不伪造零值或 complete |
| 报告 | 已冻结历史报告与新规则新报告 | 历史事实不变，新报告使用已发布规则 |
| 性能 | 同标题长前缀、大量作品、分页大小变化、PostgreSQL 查询计划 | 完整标题防误匹配；无逐作品额外查询；索引可利用 |

可新增 `backend/tests/geo_monitoring/test_work_citation_matching.py` 聚焦规则单测，其他用例优先扩展现有 `test_work_citation_tracking_api.py`、`test_work_citation_projection_service.py`、`test_work_citation_projection_postgres.py`、`test_work_citation_projection_performance_contract.py`、`test_work_citation_projection_api.py` 及迁移、配置、报告专项测试，不另建平行 fixture 系统。

以下为实施后的建议验证命令，并非本次文档交付已执行：

```powershell
# 在仓库根目录执行；新增 matching 测试文件须先落地。
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\test_config.py backend\tests\geo_monitoring\test_work_citation_matching.py backend\tests\geo_monitoring\test_work_citation_tracking_api.py backend\tests\geo_monitoring\test_work_citation_projection_service.py backend\tests\geo_monitoring\test_work_citation_projection_api.py backend\tests\geo_monitoring\test_work_citation_projection_performance_contract.py --basetemp .pytest-tmp-xhs-title
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini heads
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini upgrade head --sql
git diff --check
```

随后按改动补跑配置重载、同名组维护、回填、迁移 roundtrip 和报告专项测试。PostgreSQL 并发、索引计划与迁移在隔离测试数据库验证；缺少测试连接而跳过时必须单独说明，不能以 SQLite 通过代替。

## 12. 完成标准与边界

- 配置范围、标题整理、来源判断和同名处理均与本文一致；`quoted_text` 不参与判断。
- 统一匹配关系覆盖实时、投影、证据、导出、回填对账和报告消费。
- 规则变更后的旧汇总不会以新口径完整结果对外提供，声明范围有重建和对账证据。
- 新增/删除同名成员能够改变既有作品的历史归属；旧任务无法恢复旧结果。
- 原作品 URL 去重、鉴权/租户隔离、Run 门禁、总/实际双口径及历史报告兼容保持有效。
- 数据库迁移、专项文档、监测侧 change-note、配置示例和验证记录齐全。

准确性边界：标题相同不等于文章身份相同；本期只能避免已登记同名作品之间的自动多重归属，无法消除站内未登记同名文章的误匹配。标题改写、截断或无法确认小红书来源也可能漏记。这些情况不通过模糊匹配或引文推断补齐。

实际项目 ID 与历史重建起止范围由部署时的目标数据确定，不在本文编造或写死。本文交付不执行业务开发、数据库迁移、生产回填或发布。
