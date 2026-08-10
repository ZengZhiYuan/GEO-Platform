# 作品引用追踪详细设计说明书

**日期：** 2026-08-07

**状态：** 后端已实现，待前端联调与生产配置验收

**所属模块：** GEO 生成与分析 / 作品引用追踪（页面仍可从 AI 监测中心进入）

**事实基线：** `test` 分支 `a67968adc8bba184a553a4ce4021a9498bb79822`

**原型依据：** 用户提供的作品引用追踪页面设计图及在线交互原型；原型用于确定页面结构、字段、筛选和交互，演示数据不作为业务口径

**导入模板依据：** 用户提供的真实 BIFF8 `.xls` 模板《作品导入模版(1).xls》（SHA-256：`2462037AE7508503C71656CC3A46D0D6367016656439A6763A57A5A350B3BDA3`）；本文只记录结构契约，不复制其中的非生产示例 URL

> 文档边界：本文保留完整设计推导和原设计阶段的确认记录。当前状态与阅读入口见 [README.md](./README.md)；若本文与当前实现存在差异，以当前代码、自动化测试、[SPEC.md](./SPEC.md) 和专项数据库/前端文档为准。

## 1. 文档目的

本文档给出“作品引用追踪”从产品口径到后端落地的完整设计，覆盖：

- 页面字段与真实数据的映射。
- 引用识别边界、指标公式和时间范围。
- 与现有监测采集、统一引用事实、平台元数据和信源分类的关系。
- 数据模型、URL 匹配、链接有效性检查、批量添加、Excel 导入与导出。
- API 契约、权限隔离、事务边界、并发幂等、错误处理和可观测性。
- 数据迁移、历史回填、测试方案、分阶段发布和验收标准。

本文档现作为后端实现与前端联调依据。后端接口、数据表、导入导出、URL 匹配和受控链接检查已落地；前端页面不在本次开发范围，生产启用链接检查仍需配置专用受控出网代理并完成环境验收。

## 2. 评审结论摘要

以下口径是本设计能够进入开发的前提，也是产品评审时应优先确认的内容。

| 编号 | 设计结论 |
| --- | --- |
| D-01 | 作品引用追踪复用现有真实监测结果，不创建独立的付费 AI 采集任务。数据新鲜度由项目监测 Run 的执行频率决定。 |
| D-02 | 唯一引用事实源为 `geo_observation_citation`；只统计成功、有效、完整性门禁通过的 Observation 中 `is_citation=true` 的正文引用。 |
| D-03 | 页面日期范围过滤 `Observation.collected_at`，表示“AI 回答采集时间”，不表示作品发布时间或添加追踪时间。 |
| D-04 | “追踪作品”与“发布作品”是当前有效作品库存数，不受日期和 AI 平台筛选影响；其余引用指标受顶部日期和平台筛选影响。 |
| D-05 | 一次引用事件的业务粒度为 `追踪作品 × Observation`。同一回答中同一作品 URL 重复出现多次，仍只计 1 次。 |
| D-06 | “引用 AI 问题数”按 `Observation.prompt_id` 去重。同一问题在多个 Run 或平台被引用仍算 1 个问题；Prompt 版本变化产生的新 Prompt 记录按新问题计算。 |
| D-07 | URL 匹配采用保守的、版本化的精确匹配；不使用标题、正文、域名或 LLM 做模糊归因，避免把同站点其他文章误判为当前作品。 |
| D-08 | HTTP 跳转最终地址和页面 `rel=canonical` 只有经过安全检查后才能成为作品 URL 别名；别名仍执行精确匹配。 |
| D-09 | 新增作品可回看系统已保留的历史监测引用；不是从“创建追踪时间”起才开始计数。 |
| D-10 | 生成文章工作台当前只有需求文档、尚无文章主表。第一期追踪记录独立保存标题和已发布 URL，不依赖虚构的文章 ID；文章表落地后再以兼容字段关联。 |
| D-11 | 发布信源类型复用现有 `GET /api/geo-monitoring/source-types` 八类字典，不把原型示例值固化成新的枚举。 |
| D-12 | 链接状态检查必须走受控出网和 SSRF 防护，不允许 API 进程直接无约束访问用户提交的 URL。 |
| D-13 | 实际导入模板是旧版 BIFF8 `.xls`，数据表头为 `文章链接`、`文章标题`。因此 `.xls` 是第一期硬性兼容格式，`.xlsx` 使用同一字段契约。 |
| D-14 | 页面可按原型挂载在“AI 监测 → 监测中心”，但领域实现归入 GEO 生成与分析，接口固定为 `/api/geo-generate`；生成文章工作台只是后续可选来源，不是第一期运行依赖。 |
| D-15 | 详情中的“发布时间”保存为可空 `published_at`，由受控链接检查 Worker 从可信网页元数据确定性提取；无法确认时显示 `—`，不猜测。 |
| D-16 | 详情“提及品牌”复用 `ObservationBrand + RunBrandScope` 已落库事实，只返回 `is_mentioned=true` 的品牌，不重新解析回答、不调用 LLM。 |
| D-17 | 列表引用问题按原型只展示 1 条预览，并显示 `+N`；详情的引用平台筛选精确到网页/手机端点。 |
| D-18 | 页面链接状态筛选固定为“全部、正常、失效”；内部 `checking/unknown` 统一展示“待检查”，仅包含在“全部”中。 |

## 3. 背景与当前实现事实

### 3.1 当前可复用能力

仓库已经具备以下稳定事实和服务：

1. `geo_observation` 保存一次 Run 下 `Prompt × Platform` 的回答事实，包含项目、问题、平台、状态、有效性和 `collected_at`。
2. `geo_observation_citation` 保存回答引用事实，包含原始 URL、规范化 URL、域名、信源类型、引用摘要、站点名和 `is_citation`。
3. 采集阶段由 `persist_observation_success()` 写入引用骨架；分析阶段完成引用分类和事实完整性门禁。
4. `geo_ai_platform` 和 `GET /api/geo-monitoring/platform-endpoints` 已提供平台、基础平台、网页/App 端点、Logo 和引用能力元数据。
5. `geo_domain_source_type`、`classify_domain_by_rule()` 和 `GET /api/geo-monitoring/source-types` 已提供统一信源分类及展示字典。
6. `geo_observation_brand` 与 `geo_run_brand_scope` 已提供回答内提及品牌及当次 Run 的品牌名快照，可直接生成详情“提及品牌”。
7. `GET /api/geo-monitoring/answers/{answer_id}` 已提供“查看回答”所需的正文、引用与品牌识别详情。
8. 现有租户访问使用 `ensure_project_tenant_access()`，创建数据使用 `stamp_tenant_fields()`。
9. 现有导出能力已支持 OpenPyXL 生成 XLSX，可扩展为多工作表导出。

### 3.2 实施前缺口（本次后端已补齐）

当前没有：

- 追踪作品主表。
- 一个作品对应多个可匹配 URL 的别名表。
- 面向作品 URL 的引用聚合接口。
- 链接可达性、安全校验和 Canonical 地址发现任务。
- 可审计的网页发布时间元数据提取与保存。
- 手工批量添加、Excel 导入模板、导入校验和作品引用导出。
- `ObservationCitation` 上适合高效等值连接的 URL 匹配哈希与索引。

### 3.3 与生成文章工作台的边界

《生成文章工作台需求说明书》定义了文章创作、编辑和导出，但对应文章实体及接口尚未实现。因此本期按以下边界处理：

- 已发布作品通过“标题 + 公开 URL”进入追踪，不要求作品必须由本系统生成。
- 不在数据库中预留一个没有事实来源的强制 `article_id`。
- 后续文章模块落地后，可新增可空的 `origin_article_id`，或新增关系表；追踪核心仍以已发布 URL 为准。
- “原文”操作直接打开保存的公开 URL，不读取尚未落地的文章正文表。

## 4. 目标与非目标

### 4.1 目标

- 管理项目内需要追踪的已发布 AI 文章。
- 从真实 AI 回答的结构化引用中识别作品是否被引用。
- 按时间范围和 AI 平台统计作品数、被引用作品数、引用次数和引用问题数。
- 按发布信源展示发布作品、被引用作品和引用次数排行。
- 提供作品列表、引用明细、原文跳转、删除和数据导出。
- 按原型提供作品详情弹窗，展示发布时间、首次引用、引用平台端点和回答已提及品牌，并复用现有答案详情完成“查看回答”。
- 支持手工批量添加和 `.xls` / `.xlsx` 文件导入。
- 保证多租户隔离、确定性统计、URL 匹配可审计和生产安全。

### 4.2 非目标

- 不主动向 AI 平台新发问题，不新增付费采集量。
- 不爬取搜索引擎收录结果，不判断普通网页是否已被搜索引擎索引。
- 不把 AI 回答中的无链接提及、相似表述或转述认定为作品引用。
- 不统计 `is_citation=false` 的参考资料。
- 不用 LLM 生成或修改引用次数等确定性指标。
- 不提供作品正文编辑、发布、撤回或发布平台账号管理。
- 不修改现有信源分析指标口径。
- 不在第一期提供追踪作品恢复站、人工合并或 URL 模糊归并。

## 5. 业务概念

| 概念 | 定义 |
| --- | --- |
| 追踪作品 | 当前项目中由用户添加、尚未软删除的一个公开发布作品。 |
| 主 URL | 用户添加时提交的作品 URL，作为“原文”跳转地址。 |
| URL 别名 | 经验证的主 URL、跳转最终 URL或安全 Canonical URL；任一别名可用于精确匹配引用。 |
| 引用事实 | `ObservationCitation.is_citation=true` 的结构化正文引用记录。 |
| 引用事件 | 同一追踪作品在同一 Observation 中至少有一条 URL 别名命中的引用事实。 |
| 发布信源 | 作品 URL 所属站点，以规范化域名为稳定分组键。 |
| 链接状态 | 系统对主 URL 最近一次安全检查的结果，不等同于“是否被引用”。 |
| 引用问题 | 产生引用事件的 Observation 对应 Prompt。 |

## 6. 页面与交互设计映射

### 6.1 页面入口与项目上下文

- 前端路由为 `/monitoring/projects/{project_id}/citation-tracking`，在主导航“AI 监测”的“监测中心”分组中显示“作品引用追踪”。
- 面包屑沿用监测管理台层级；项目选择器的值必须与路由 `project_id` 一致。
- 切换项目时导航到新项目路由，清空标题、信源、状态、分页和排序等页内状态，并重新应用目标项目的默认时间与平台筛选。
- 页面初始化并行请求平台端元数据和作品引用概览；作品列表在筛选参数确定后请求。任一局部接口失败时对应卡片显示可重试错误，不用演示数据兜底。
- 原型中的宋城名称、平台数量、指标数值、作品标题、日期和品牌均为演示数据，生产页面只能显示当前项目真实返回值。

### 6.2 顶部筛选

页面提供：

- 近 7 天、近 30 天、近 90 天。
- 自定义日期。
- AI 平台多选。

时间范围统一转换为项目时区下的左闭右开区间 `[start_at, end_at)`：

- “近 7 天”包含今天和之前 6 个自然日。
- 自定义结束日期包含当天，前端传参时转换为下一日 00:00 的 `end_at`。
- 后端按项目 `timezone` 解释并在响应 `data_scope` 中回显实际范围。
- 自定义范围最大 366 天；更大范围返回参数错误，避免不可控全表扫描。

平台选择复用 `/api/geo-monitoring/platform-endpoints?enabled=true`：

- 页面以基础平台分组展示。
- 请求仍发送真实 `platform_codes`；选择一个基础平台时，前端展开成其已选端点编码。
- 只展示 `citation_supported=true` 的端点作为推荐选项；不传 `platform_codes` 时统计范围内全部历史平台。
- 页面首次进入时，默认选择项目 `default_platform_codes` 中仍启用且支持引用的端点；交集为空时默认全选当前启用且支持引用的端点。用户清空全部选项等价于“不限制平台”，前端省略该参数。

### 6.3 数据概览

| 原型指标 | API 字段 | 口径 |
| --- | --- | --- |
| 追踪作品 | `tracked_work_count` | 项目当前有效作品数，不受顶部日期和平台筛选影响。 |
| 被引用作品 | `cited_work_count` | 筛选范围内至少产生 1 个引用事件的作品数。 |
| 作品引用次数 | `citation_count` | 筛选范围内引用事件数。 |
| 引用 AI 问题数 | `citing_prompt_count` | 筛选范围内产生引用事件的 `prompt_id` 去重数。 |

页面 Tooltip 必须明确以上口径，尤其说明“引用次数”不是同一回答内重复 citation 行数量。

### 6.4 发布信源引用表现

以作品的 `normalized_domain` 分组，返回：

- 排名。
- 发布信源名称。
- 信源类型 code 与中文名称。
- 发布作品数。
- 被引用作品数。
- 引用次数。

排序为：

1. `citation_count DESC`。
2. `cited_work_count DESC`。
3. `published_work_count DESC`。
4. `source_domain ASC`。

排名使用连续序号，不因并列值跳号。即使某信源在筛选范围内引用次数为 0，只要有有效追踪作品，仍显示在列表末尾。

### 6.5 追踪作品记录

列表字段与行为：

| 字段/操作 | 设计 |
| --- | --- |
| 作品标题 | 用户提交的当前标题。第一期不提供编辑入口。 |
| 发布信源 | `source_name`；为空时回退 `normalized_domain`。 |
| 链接状态 | 内部保存 `checking/normal/invalid/unknown`；页面映射为待检查、正常、失效、待检查。筛选项按原型只提供全部、正常、失效。 |
| 创建追踪时间 | 作品 `created_at`，按项目时区展示。 |
| 首次引用时间 | 当前顶部筛选范围内最早引用事件的 `collected_at`；无引用为 `null`。 |
| 引用 AI 平台 | 当前筛选范围内发生引用的平台集合及次数。 |
| 引用问题 | 当前筛选范围内只展示最早命中的 1 条问题预览；剩余数量显示 `+N`，总数来自去重问题数。 |
| 原文 | 前端在新窗口打开主 URL，并设置 `noopener noreferrer`。 |
| 详情 | 点击作品标题或“详情”均打开作品引用详情弹窗，并分页加载引用证据。 |
| 删除 | 二次确认后软删除作品和其 URL 别名；不删除监测事实。 |

列表支持：

- 标题关键词包含匹配。
- 发布信源名称或域名关键词包含匹配。
- 链接状态筛选：全部、正常、失效；待检查记录只出现在“全部”。
- 按创建追踪时间或首次引用时间排序。
- `10 / 20 / 50` 分页。

### 6.6 添加追踪作品

#### 手动添加

- 默认显示 5 行，可以删除或继续添加。
- 一次提交 1–100 行。
- 每行必须同时填写作品标题和作品链接。
- 提交采用整批原子校验：任一行失败，整批不写入，并返回全部可发现的行级错误。

#### 上传添加

- 支持真实 BIFF8 `.xls` 和 OOXML `.xlsx`，不得通过改扩展名伪造格式。
- 实际模板的数据工作表为 `Sheet1`，固定列顺序为 A 列 `文章链接`、B 列 `文章标题`；接口内部映射到 `url`、`title`。
- 导入按表头名定位字段，允许两列互换，但不允许缺列、重复表头或额外业务列；下载模板始终保持上述 A/B 顺序。
- 实际模板的第 2 行是一条非生产示例记录，`Sheet2`、`Sheet3` 为空。发布版模板推荐删除示例数据，仅保留表头；若产品决定保留示例，必须在页面和模板中明确提示用户覆盖或删除。
- 解析器不得硬编码示例 URL 或标题并静默跳过；从第 2 行起的所有非空行都按真实导入数据校验。
- 单文件最大 5 MiB、最多 1000 条有效数据行。
- 导入同样采用整批原子校验，不静默跳过错误行、不产生部分成功。

### 6.7 导出数据

导出与当前页面使用相同的时间、平台、标题、信源和链接状态筛选，生成一个 XLSX：

- 工作表“作品汇总”：一行一作品，包含页面字段和完整聚合值。
- 工作表“引用明细”：一行一引用事件，包含问题、平台、采集时间、证据 URL、引用标题、引用摘要和 Observation ID。

“作品汇总”同时包含可空的发布时间及其来源；“引用明细”包含该回答已提及品牌名称列表。

导出不访问外部 URL、不触发链接检查、不触发 AI 采集。

### 6.8 作品引用详情弹窗

详情弹窗严格对应原型，分为作品摘要和引用记录两部分。

作品摘要字段：

| 原型字段/操作 | 设计 |
| --- | --- |
| 作品标题 | 展示追踪作品 `title`。 |
| 查看原文 | 新窗口打开 `source_url`，设置 `noopener noreferrer`。 |
| 发布信源 | 展示信源图标/简称与 `source_name`，为空回退域名。 |
| 链接状态 | 使用页面状态映射：待检查、正常、失效。 |
| 发布时间 | 展示 `published_at` 的项目时区日期；无法可靠提取时展示 `—`。 |
| 首次引用 | 当前顶部时间和平台范围内的 `first_cited_at`；无引用展示 `—`。 |
| 引用 AI 平台 | 按 `base_platform` 去重展示 Logo，悬浮显示平台名称。 |

引用记录区域：

- 继承页面顶部时间范围和基础平台选择。
- 提供端点级单选筛选，选项来自 `GET /api/geo-monitoring/platform-endpoints?enabled=true`；只列出顶部已选基础平台下 `citation_supported=true` 的网页/手机端。
- 未选择具体端点时显示“全部 N 个端”，`N` 为当前可选端点数，不硬编码为 6；选择一个端点后只传对应 `platform_code`。
- 表格列固定为 AI 问题、对话时间、对话平台、提及品牌、操作。
- 对话平台展示基础平台名称、Logo 和端点标签“网页/手机”。
- 提及品牌只使用该 Observation 已落库的 `ObservationBrand.is_mentioned=true` 事实；目标品牌优先，其余按回答内排名、首次位置和名称稳定排序。页面最多直接展示 3 个品牌，超出部分以省略提示展示，完整集合保留在接口响应和悬浮层中。
- “查看回答”使用返回的 `answer_id` 调用现有 `GET /api/geo-monitoring/answers/{answer_id}`，不复制答案详情实现。
- 引用记录默认按 `collected_at DESC, observation_id DESC`，支持 `10/20/50` 分页。

## 7. 统计数据范围

### 7.1 合格 Run

作品引用追踪只读取当前 Observation 事实模型。Run 必须同时满足：

- 属于当前项目和当前租户。
- `fact_schema_version` 为当前受支持版本。
- `analysis_status IN ('completed', 'partial_success')`。
- `fact_integrity_status='passed'`。
- 未软删除。

本功能的绝对计数允许跨 PromptSet 版本聚合，因此不使用趋势指标的“同一 Prompt 集兼容 cohort”限制。响应必须在 `data_scope` 中返回实际命中的 `run_ids` 数量和版本集合，方便审计。

时间范围内的所有合格 Run 都进入统计，不采用“每日最新 Run”去重。同一问题在同一天被多个真实 Run 重复采集并分别产生引用时，每个 `Prompt × Platform × Run` Observation 都是一次独立引用机会。

### 7.2 合格 Observation

Observation 必须满足：

- `project_id` 等于当前项目。
- 关联到合格 Run。
- `status='success'`。
- `is_valid=true`。
- `collected_at >= start_at AND collected_at < end_at`。
- 传入平台筛选时，`platform_code IN platform_codes`。

### 7.3 合格引用

ObservationCitation 必须满足：

- `is_citation=true`。
- URL 可以按当前匹配版本规范化。
- URL 匹配版本和哈希与作品的一个有效 URL 别名一致。
- 哈希命中后再次比较完整规范化 URL，防止理论哈希碰撞或错误数据。

### 7.4 引用事件去重

设：

- `W` 为当前有效追踪作品。
- `A` 为作品有效 URL 别名。
- `O` 为筛选范围内合格 Observation。
- `C` 为 `O` 下合格引用。

引用事件集合：

```text
E = DISTINCT(work_id, observation_id)
    WHERE work.alias_url 精确匹配 citation.url_match_key
```

所有指标基于 `E` 计算：

```text
tracked_work_count = COUNT(W)
cited_work_count   = COUNT(DISTINCT E.work_id)
citation_count     = COUNT(E)
citing_prompt_count = COUNT(DISTINCT O.prompt_id WHERE O.id IN E.observation_id)
```

同一 Citation 不允许匹配到同项目的多个有效作品。URL 别名唯一约束负责阻止这种二义性。

### 7.5 空数据与完整性

- 没有追踪作品：四项指标均为 0，信源和作品列表为空。
- 有作品但没有合格 Run：追踪作品数正常，其余引用指标为 0；`has_observation_data=false`。
- 有合格回答但没有正文引用：引用指标为 0；`has_citation_data=false`。
- 平台不提供结构化引用时，不尝试从回答正文猜测 URL。
- 分析失败或完整性门禁未通过的 Run 不进入结果，不以部分事实补零。

## 8. URL 规范化与匹配

### 8.1 单一实现

新增中立工具模块，例如：

```text
backend/app/geo_monitoring/services/citation_urls.py
```

该模块成为引用 URL 匹配的单一实现，提供：

- `normalize_citation_match_url(raw_url) -> str | None`
- `build_citation_url_match_key(raw_url) -> {version, normalized_url, sha256}`

采集写引用、分析期替换引用、历史回填和追踪作品添加都必须调用同一函数。不得为作品追踪复制一套不同的 URL 规则。

### 8.2 V1 规范化规则

按以下顺序处理：

1. 去除首尾空白。
2. 只接受 `http` / `https` 绝对 URL。
3. 拒绝缺少 hostname、带 userinfo、语法无效或长度超过 2048 的 URL。
4. scheme 转小写。
5. hostname 转小写并按 IDNA 规范化。
6. 删除默认端口 `http:80` 和 `https:443`，保留其他合法端口。
7. 删除 fragment。
8. 空 path 统一为 `/`。
9. 保留 path 的大小写、百分号编码和尾部斜杠。
10. 保留 query 的参数名、顺序和值；不擅自删除 `utm_*` 等参数。

最后对 UTF-8 编码的规范化 URL 计算 SHA-256 十六进制字符串。

保留 path/query 原始语义是为了避免将同一站点的不同文章误合并。任何规则变更都必须提高 `match_version` 并执行显式回填，禁止静默改变历史匹配结果。

### 8.3 URL 别名来源

| `alias_type` | 来源 | 是否参与匹配 |
| --- | --- | --- |
| `submitted` | 用户提交的主 URL | 是，创建事务内写入。 |
| `redirect` | 安全链接检查得到的最终跳转 URL | 是，通过全部安全检查后写入。 |
| `canonical` | HTML `rel=canonical` | 是，满足同站点和安全约束后写入。 |

Canonical 地址只有满足以下条件才可写入：

- 是合法公开 HTTP(S) URL。
- 与最终响应 URL 属于同一规范化域名，或属于经确认的直接站点跳转链。
- 经过与主 URL 相同的 SSRF 检查。
- 未被同项目另一个有效作品占用。

### 8.4 明确不匹配的情况

- 仅标题相同。
- 仅域名相同。
- URL path 不同。
- query 语义不同。
- AI 回答正文提到标题但没有结构化引用。
- Canonical 声明跨到无关站点。

这些情况宁可漏报，也不制造错误引用。未来如需内容指纹或语义归因，应作为带人工复核的新版本能力单独设计。

## 9. 链接状态检查与 SSRF 防护

### 9.1 状态机

```mermaid
stateDiagram-v2
    [*] --> checking: 添加作品
    checking --> normal: 检查成功
    checking --> invalid: 明确永久失败
    checking --> unknown: 连续瞬时失败
    normal --> normal: 定期复检成功
    normal --> invalid: 连续两次明确永久失败
    normal --> unknown: 连续三次瞬时失败
    invalid --> normal: 后续复检恢复
    unknown --> normal: 后续复检成功
    unknown --> invalid: 后续确认永久失败
```

状态定义：

| 状态 | 含义 |
| --- | --- |
| `checking` | 新增后尚无检查结果，或正在检查。 |
| `normal` | 最近一次检查确认目标可达；2xx，或能证明资源存在的 401/403/405/429。 |
| `invalid` | 404/410、非法跳转、被 SSRF 策略阻断，或连续两次确认的永久错误。 |
| `unknown` | DNS、超时、TLS、5xx 等瞬时故障连续三次，无法可靠判定。 |

链接状态只描述 URL 可达性。作品即使 `invalid`，历史引用事实仍保留并参与统计，直到用户删除作品。

### 9.2 执行方式

- 添加作品的数据库事务不调用外部网络。
- 事务提交后投递 `check_tracked_work_link(work_id)` 到独立 `work_tracking` 队列。
- 投递失败不回滚已成功添加的作品；作品保持 `checking`，周期扫描会补偿。
- Scheduler 定期扫描 `next_check_at <= now` 的作品，分批投递复检任务。
- Worker 在网络调用前完成短事务认领，释放数据库连接后再访问外部 URL，最后用新短事务写回。
- 同一作品用行锁或带版本条件的更新防止重复检查和旧结果覆盖新结果。

### 9.3 出网安全

生产环境启用链接检查时，必须配置受控出网代理或专用 URL 检查服务。每一个初始地址和跳转地址都必须：

- 仅允许 `http` / `https`。
- 禁止 URL userinfo。
- 禁止 `localhost`、`.local`、`.internal` 和 IP 字面量。
- DNS 解析后阻止 loopback、private、link-local、multicast、reserved、unspecified 等地址。
- 限制端口为 80/443，除非运维显式维护安全允许列表。
- 每次跳转重新执行完整检查，最多 5 跳。
- 防止 DNS rebinding；连接目标必须与安全解析结果绑定，不能解析后再由普通客户端重新解析。
- 不转发内部 Cookie、Authorization、代理凭证或用户请求头。
- 响应正文最多读取 1 MiB，只解析 HTML 头部元数据，不保存页面正文。
- 连接超时默认 5 秒、总超时默认 10 秒；并限制全局及同域并发。

检查器优先发送 HEAD；目标不支持 HEAD 时，再发送受大小限制的 GET。301/302/303/307/308 按逐跳安全校验规则跟随；不带 Location 的异常跳转不能直接判定为正常。

测试环境只使用 Fake verifier，不连接真实站点。

### 9.4 元数据提取

检查成功时可从有限 HTML 中确定性提取：

- `og:site_name`，作为 `source_name` 首选。
- 最终跳转 URL。
- 安全 `rel=canonical` URL。
- JSON-LD `datePublished`、Open Graph `article:published_time` 或明确 HTML meta 发布日期，按优先级写入可空 `published_at` 与 `published_at_source`。

未取得站点名时回退规范化域名；未取得可靠发布日期时保持 `published_at=null`。站点名和发布时间均不使用 LLM 生成或猜测。

`normalized_domain` 在创建时取 submitted URL 域名；安全检查成功后，优先更新为已接受 Canonical URL 的域名，其次取最终跳转 URL 域名。主 `source_url` 不改写，确保“原文”仍忠实对应用户提交值；信源分组和分类则使用确认后的实际发布站点。

### 9.5 信源分类

复用当前分类链路，顺序为：

1. 项目或目标品牌官方域名规则。
2. `geo_domain_source_type` 当前有效缓存。
3. `classify_domain_by_rule()` 静态规则。
4. 可选的现有域名分类 Agent；必须在数据库事务外执行。
5. 降级为 `other`。

分类只产生 `source_type`，不影响引用是否命中。分类失败不得让作品添加失败，也不得改写引用次数。

## 10. 总体架构

```mermaid
flowchart LR
    UI["AI 监测 / 作品引用追踪页面"] --> API["geo_monitoring tracking API"]
    API --> W["geo_tracked_work"]
    API --> A["geo_tracked_work_url_alias"]
    API --> Q["确定性聚合查询"]
    Q --> O["geo_observation"]
    Q --> C["geo_observation_citation"]
    Q --> P["geo_prompt / geo_ai_platform"]
    Q --> R["geo_observation_brand / geo_run_brand_scope"]
    C --> K["URL match hash"]
    A --> K
    API --> B["work_tracking broker queue"]
    B --> V["受控链接检查 Worker"]
    V --> W
    V --> A
    S["Scheduler 补偿与周期复检"] --> B
```

设计原则：

- 监测采集和作品追踪分域，引用事实只有一个来源。
- 页面指标在 SQL/Python 中确定性计算。
- 链接检查与数据库事务分离。
- 不建立重复的采集、回答或 Citation 表。
- 第一阶段不持久化聚合快照，以免产生同步和失效问题。

## 11. 数据模型

数据库专项说明、实际字段类型、完整索引、迁移影响和只读验收 SQL 见同目录 [`DATABASE_DESIGN.md`](./DATABASE_DESIGN.md)。本节保留总体设计口径；发生差异时以当前 ORM、Alembic 迁移和专项说明为准。

监测域继续遵循当前约束：业务关联由应用层维护，不新增数据库外键或级联；实体继承 `BaseModel`，自动具备租户、审计和软删除字段。

### 11.1 `geo_tracked_work`

| 字段 | 类型 | 空 | 说明 |
| --- | --- | --- | --- |
| `id` | BIGINT | 否 | 主键。 |
| `project_id` | BIGINT | 否 | 项目 ID。 |
| `title` | VARCHAR(255) | 否 | 作品标题，去首尾空白后非空。 |
| `source_url` | TEXT | 否 | 用户提交的主 URL，用于原文跳转。 |
| `normalized_url` | TEXT | 否 | V1 规范化主 URL。 |
| `url_match_version` | INTEGER | 否 | 当前为 1。 |
| `url_match_hash` | VARCHAR(64) | 否 | 规范化主 URL 的 SHA-256。 |
| `normalized_domain` | VARCHAR(255) | 否 | 当前确认的发布站点规范化域名，作为信源稳定键；检查前暂取 submitted URL 域名。 |
| `source_name` | VARCHAR(255) | 是 | 站点名；查询展示时为空回退域名。 |
| `source_type` | VARCHAR(50) | 否 | 复用八类 code，默认 `other`。 |
| `source_classifier_version` | VARCHAR(50) | 是 | 分类版本审计。 |
| `published_at` | DATETIME | 是 | 作品发布时间；只能由受控 Worker 从可信网页元数据确定性提取，无法确认时为空。 |
| `published_at_source` | VARCHAR(20) | 是 | `json_ld/open_graph/html_meta/article_record`；当前第一期主要使用前三类，文章主表落地后可使用 `article_record`。 |
| `link_status` | VARCHAR(20) | 否 | `checking/normal/invalid/unknown`。 |
| `last_http_status` | INTEGER | 是 | 最近一次 HTTP 状态。 |
| `last_checked_at` | DATETIME | 是 | 最近检查结束时间。 |
| `next_check_at` | DATETIME | 是 | 下次复检时间。 |
| `consecutive_failures` | INTEGER | 否 | 连续失败次数，默认 0。 |
| `check_error_code` | VARCHAR(64) | 是 | 脱敏、稳定的错误 code。 |
| `resolved_url` | TEXT | 是 | 最近一次安全检查的最终 URL。 |
| `canonical_url` | TEXT | 是 | 最近一次接受的 Canonical URL。 |
| BaseModel 字段 | - | - | `created_at/updated_at/deleted_at/is_deleted/tenant_id/created_by/updated_by`。 |

约束与索引：

- `CHECK link_status IN ('checking','normal','invalid','unknown')`。
- `CHECK source_type` 与现有八类字典一致。
- `CHECK published_at_source IN ('json_ld','open_graph','html_meta','article_record') OR published_at_source IS NULL`。
- `CHECK url_match_version > 0`。
- `CHECK consecutive_failures >= 0`。
- 活跃记录部分唯一索引：`(project_id, url_match_version, url_match_hash) WHERE is_deleted=false`。
- 列表索引：`(project_id, is_deleted, created_at, id)`。
- 状态筛选索引：`(project_id, link_status, is_deleted, created_at)`。
- 信源聚合索引：`(project_id, normalized_domain, is_deleted)`。
- 复检扫描索引：PostgreSQL 使用 `(next_check_at ASC NULLS FIRST, id) WHERE is_deleted=false`，SQLite 使用其默认 NULL-first 升序语义，与 Scheduler 的首次优先、到期过滤和稳定排序一致。

唯一索引命中后，服务层仍比较完整 `normalized_url`。如果发现理论哈希碰撞，拒绝写入并记录内部错误，不把不同 URL 当作重复作品。

### 11.2 `geo_tracked_work_url_alias`

| 字段 | 类型 | 空 | 说明 |
| --- | --- | --- | --- |
| `id` | BIGINT | 否 | 主键。 |
| `project_id` | BIGINT | 否 | 冗余项目范围，便于安全连接和索引。 |
| `work_id` | BIGINT | 否 | 逻辑关联追踪作品。 |
| `alias_type` | VARCHAR(20) | 否 | `submitted/redirect/canonical`。 |
| `url` | TEXT | 否 | 发现时的 URL。 |
| `normalized_url` | TEXT | 否 | 规范化 URL。 |
| `url_match_version` | INTEGER | 否 | 当前为 1。 |
| `url_match_hash` | VARCHAR(64) | 否 | SHA-256。 |
| `discovered_at` | DATETIME | 否 | 发现时间。 |
| BaseModel 字段 | - | - | 租户、审计和软删除字段。 |

约束与索引：

- `CHECK alias_type IN ('submitted','redirect','canonical')`。
- 活跃别名部分唯一索引：`(project_id, url_match_version, url_match_hash) WHERE is_deleted=false`，保证同项目一个 URL 只归属一个作品。
- 作品查询索引：`(work_id, is_deleted, alias_type, id)`。
- 匹配覆盖索引：`(project_id, url_match_version, url_match_hash, work_id) WHERE is_deleted=false`。

新增作品时，主记录和 `submitted` 别名在同一事务中写入。删除作品时，主记录及其全部别名在同一事务中软删除。

### 11.3 扩展 `geo_observation_citation`

新增：

| 字段 | 类型 | 空 | 说明 |
| --- | --- | --- | --- |
| `url_match_version` | INTEGER | 是 | 无有效 HTTP(S) URL 时为空。 |
| `url_match_hash` | VARCHAR(64) | 是 | 规范化 URL SHA-256。 |

新增部分索引：

```text
(url_match_version, url_match_hash, observation_id)
WHERE is_citation=true AND url_match_hash IS NOT NULL
```

写入点必须全部补齐：

- 采集阶段 `persist_observation_success()`。
- 分析阶段 `build_classified_observation_citations()` 及任何 replace 路径。
- Provider 轮询、回调和晚到结果恢复最终复用的同一成功写入路径。
- 历史回填脚本。

### 11.4 不新增引用事件表的原因

本期不建立 `work_citation_event` 物化表，原因是：

- 引用事件可由两个稳定哈希索引做确定性连接得到。
- 新增作品后可以立即回看历史，不需要为每个作品复制历史事实。
- Observation 晚到恢复或分析重跑不会产生事件同步问题。
- 删除作品无需清理派生事件。

如果生产压测证明实时连接不满足 SLA，再以现有查询作为真值，设计可重建的物化层；不能先引入第二事实源。

### 11.5 逻辑关系

```mermaid
erDiagram
    GEO_MONITOR_PROJECT ||--o{ GEO_TRACKED_WORK : "project_id"
    GEO_TRACKED_WORK ||--|{ GEO_TRACKED_WORK_URL_ALIAS : "work_id"
    GEO_TRACKED_WORK_URL_ALIAS }o--o{ GEO_OBSERVATION_CITATION : "version + hash + exact URL"
    GEO_OBSERVATION ||--o{ GEO_OBSERVATION_CITATION : "observation_id"
    GEO_PROMPT ||--o{ GEO_OBSERVATION : "prompt_id"
    GEO_MONITOR_RUN ||--o{ GEO_OBSERVATION : "run_id"
```

这些均为应用层逻辑关系，不新增数据库 ForeignKey。

## 12. 查询与聚合设计

### 12.1 查询顺序

所有页面查询先：

1. `ensure_project_tenant_access()` 校验项目。
2. 将时间边界转换为项目时区和存储时区。
3. 校验平台编码存在；不要求历史平台仍处于 enabled。
4. 选择合格 Run 和 Observation。
5. 以追踪作品别名哈希连接引用事实。
6. 哈希命中后比较完整规范化 URL。
7. 在数据库中按 `work_id, observation_id` 去重。
8. 聚合概览、信源、作品列表或详情。

### 12.2 概览与信源

概览和信源表现由一个请求返回，避免页面重复扫描相同范围。实现使用 CTE：

```text
eligible_observations
  -> matched_citations
  -> citation_events DISTINCT(work_id, observation_id)
  -> overview aggregates
  -> source aggregates
```

所有计数一次 SQL 或固定数量 SQL 完成，禁止按作品逐条查询。

信源稳定分组键始终是 `normalized_domain`。同一域名的展示值按以下方式确定：

- `source_name` 取最近一次成功链接检查得到的非空站点名，时间并列取最小 work ID；均为空时回退域名。
- `source_type` 取该域名当前有效的统一分类结果；域名分类更新时，同批更新当前项目该域名下的有效作品，避免同一信源出现多个类型。
- 分类仅改变展示与信源类型标签，不改变历史 URL 匹配和引用事件。

### 12.3 作品列表

作品分页先对 `geo_tracked_work` 应用库存筛选和分页，再只为当前页作品聚合引用。这样避免对全部作品先生成大结果集。

平台集合和问题预览在批量查询中完成：

- 平台按引用次数降序、平台 code 升序。
- 问题预览按首次引用时间升序、`prompt_id` 升序，只返回 1 条。
- 同时返回真实 `citing_prompt_count` 和 `remaining_prompt_count=max(citing_prompt_count-1, 0)`，前端据此展示 `+N`。

排序 `first_cited_at` 时必须在分页前聚合该字段；此路径使用独立 CTE，不得先分页再排序。

### 12.4 作品详情

详情的引用记录以引用事件为分页粒度。一个事件返回该 Observation 中命中的全部 Citation 证据，按 `citation_no` 排序。

每页引用事件通过固定数量批量 SQL 预加载提及品牌：

- 连接 `ObservationBrand.observation_id = Observation.id` 与 `RunBrandScope.id = ObservationBrand.run_brand_scope_id`。
- 只保留 `ObservationBrand.is_mentioned=true`，名称读取 `RunBrandScope.display_name_snapshot`，角色读取 `brand_role`。
- 禁止从 `raw_response_json`、正文文本或 Provider 临时字段再次识别品牌。
- 必须按当前页 Observation ID 集合批量加载，禁止逐事件查询。

详情不得复制或重新解析 AI 回答。需要查看完整回答时，前端使用引用事件响应中的 `answer_id` 调用现有答案详情接口；`observation_id` 继续保留用于证据审计：

```http
GET /api/geo-monitoring/answers/{answer_id}
```

作品发布时间在链接检查 Worker 已受控获取的页面内容中提取，优先级为：

1. JSON-LD `datePublished`。
2. Open Graph `article:published_time`。
3. 明确的 HTML 发布日期 meta 字段。

只接受可解析、不过度超前且不早于合理业务年份的日期；只有日期没有时区时按页面显式时区解释，页面也未提供时区时按项目时区解释并记录来源。低置信度正文日期、文件修改时间、HTTP `Last-Modified` 和 LLM 推断均不使用。重复检查只在原值为空或发现更高优先级来源时更新；元数据暂时消失不清空已确认值。

## 13. API 设计

### 13.1 路由与响应规范

新增路由文件：

```text
backend/app/geo_generate/api/work_citation_tracking.py
```

在 `backend/app/geo_monitoring/api/__init__.py` 注册，完整前缀为：

```text
/api/geo-generate/projects/{project_id}/citation-tracking
```

该 Router 仅挂载生成域前缀，不提供监测域或 v1 兼容入口。前端页面可以继续位于“AI 监测 → 监测中心”，但必须调用生成域 API。

`/works/import`、`/works/import-template` 和 `/works/export` 等静态路径必须先于 `/works/{work_id}` 注册，避免被动态路径误匹配。

JSON 接口沿用：

```json
{"code": 0, "message": "success", "data": {}}
```

分页接口的 `data` 顶层包含 `items/total/page/page_size`。文件下载接口返回真实文件响应，不套 JSON。

### 13.2 接口清单

| 方法 | 路径 | 用途 |
| --- | --- | --- |
| GET | `/summary` | 数据概览 + 发布信源引用表现。 |
| GET | `/works` | 作品分页列表。 |
| POST | `/works/batch` | 手工原子批量添加。 |
| POST | `/works/import` | Excel 原子导入。 |
| GET | `/works/import-template` | 下载 XLS/XLSX 模板。 |
| GET | `/works/export` | 导出筛选后的作品汇总与引用明细。 |
| GET | `/works/{work_id}` | 作品基础信息和筛选范围汇总。 |
| GET | `/works/{work_id}/citations` | 引用事件分页明细。 |
| DELETE | `/works/{work_id}` | 软删除作品及别名。 |

### 13.3 通用引用筛选参数

| 参数 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `start_at` | datetime | 否 | 与 `end_at` 同传；不传时默认近 7 个项目自然日。 |
| `end_at` | datetime | 否 | 左闭右开结束时刻。 |
| `platform_codes` | string[] | 否 | 可重复 Query 参数；省略表示全部。空字符串非法。 |

约束：

- `start_at < end_at`。
- 两个时间参数必须同时提供或同时省略。
- 最大范围 366 天。
- 时间必须带时区；无时区输入返回 `422`，不猜测客户端时区。

### 13.4 查询概览与信源

```http
GET /api/geo-generate/projects/1001/citation-tracking/summary
  ?start_at=2026-08-01T00:00:00%2B08:00
  &end_at=2026-08-08T00:00:00%2B08:00
  &platform_codes=qwen
  &platform_codes=deepseek
```

成功响应：

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "data_scope": {
      "timezone": "Asia/Shanghai",
      "start_at": "2026-08-01T00:00:00+08:00",
      "end_at": "2026-08-08T00:00:00+08:00",
      "platform_codes": ["qwen", "deepseek"],
      "eligible_run_count": 4,
      "eligible_observation_count": 120,
      "fact_schema_versions": [1],
      "has_observation_data": true,
      "has_citation_data": true,
      "latest_collected_at": "2026-08-07T09:30:00+08:00"
    },
    "overview": {
      "tracked_work_count": 4,
      "cited_work_count": 2,
      "citation_count": 3,
      "citing_prompt_count": 3
    },
    "source_performance": [
      {
        "rank_no": 1,
        "source_domain": "example.com",
        "source_name": "示例官网",
        "source_type": "enterprise_official",
        "source_type_name": "企业/景区官网",
        "published_work_count": 3,
        "cited_work_count": 1,
        "citation_count": 2
      }
    ]
  }
}
```

### 13.5 作品分页列表

```http
GET /api/geo-generate/projects/1001/citation-tracking/works
  ?keyword=开放时间
  &source_keyword=示例官网
  &link_status=normal
  &sort_by=first_cited_at
  &sort_order=desc
  &page=1
  &page_size=10
```

除通用引用筛选外，支持：

| 参数 | 约束 |
| --- | --- |
| `keyword` | 标题包含匹配，trim 后最大 100。 |
| `source_keyword` | 信源名或域名包含匹配，trim 后最大 100。 |
| `link_status` | API 接受 `normal/invalid`，对应原型“正常/失效”；省略表示全部并包含内部 `checking/unknown`。内部状态不作为独立页面筛选值。 |
| `sort_by` | `created_at/first_cited_at`，默认 `created_at`。 |
| `sort_order` | `asc/desc`，默认 `desc`。 |
| `page` | `>=1`。 |
| `page_size` | `10/20/50`，默认 10。 |

列表项示例：

```json
{
  "id": 9001,
  "title": "示例景区开放时间",
  "source_url": "https://example.com/articles/opening-hours",
  "source": {
    "domain": "example.com",
    "name": "示例官网",
    "type": "enterprise_official",
    "type_name": "企业/景区官网"
  },
  "link_status": "normal",
  "created_at": "2026-07-26T10:00:00+08:00",
  "citation_summary": {
    "citation_count": 2,
    "first_cited_at": "2026-07-26T16:20:00+08:00",
    "platforms": [
      {
        "platform_code": "qwen",
        "platform_name": "通义千问",
        "base_platform": "qwen",
        "base_platform_label": "通义千问",
        "endpoint_type": "web",
        "endpoint_label": "通义千问 网页端",
        "logo_url": null,
        "citation_count": 2
      }
    ],
    "citing_prompt_count": 2,
    "citing_prompts_preview": [
      {"prompt_id": 301, "prompt_text": "示例景区什么时候开放？"}
    ],
    "remaining_prompt_count": 1
  }
}
```

### 13.6 手工批量添加

```http
POST /api/geo-generate/projects/1001/citation-tracking/works/batch
Content-Type: application/json
```

```json
{
  "items": [
    {
      "title": "示例景区开放时间",
      "url": "https://example.com/articles/opening-hours"
    }
  ]
}
```

成功：

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "created_count": 1,
    "items": [
      {
        "row_no": 1,
        "work_id": 9001,
        "title": "示例景区开放时间",
        "link_status": "checking"
      }
    ],
    "link_check_queued": true
  }
}
```

整批校验失败时不写入任何行：

```json
{
  "code": 42215,
  "message": "作品批次校验失败",
  "data": {
    "errors": [
      {
        "row_no": 2,
        "field": "url",
        "reason": "duplicate_in_project",
        "message": "作品链接已在当前项目追踪"
      }
    ]
  }
}
```

实现可以在该路由直接返回 `fail(..., data=...)`，无需为全局异常体系引入不相关重构。

### 13.7 Excel 导入与模板

#### 13.7.1 实际模板基线

对用户提供的《作品导入模版(1).xls》进行只读结构检查，确认其不是改扩展名的 XLSX，而是真实 OLE Compound File / BIFF8 工作簿。导入契约如下：

| 项目 | 实际值 | 实现约束 |
| --- | --- | --- |
| 文件格式 | BIFF8 `.xls` | 通过文件签名和解析结果确认，不只判断扩展名。 |
| 数据工作表 | `Sheet1` | 读取第一个可见且非空的工作表；发布模板保持名称 `Sheet1`。 |
| 表头 | `A1=文章链接`、`B1=文章标题` | 两列均必需；映射到 API 的 `url`、`title`。 |
| 数据起始行 | 第 2 行 | 空白行可清理，任一非空业务行必须同时提供链接和标题。 |
| 示例数据 | 当前源模板第 2 行含一条非生产示例 | 只用于说明填写方式，不作为系统默认值或自动忽略规则；发布版推荐移除。 |
| 其他工作表 | `Sheet2`、`Sheet3` 均为空 | 允许空白辅助工作表；发现第二个非空工作表时按文件级错误拒绝，避免数据范围不明确。 |
| 公式 | 数据区域无公式 | 导入数据单元格出现公式时拒绝。 |

实际模板的字段名是“文章链接、文章标题”，不是此前方案假设的“作品链接、作品标题”。页面可以继续使用“作品”文案，但 Excel 文件契约必须以实际模板表头为准。

#### 13.7.2 导入接口

导入：

```http
POST /api/geo-generate/projects/1001/citation-tracking/works/import
Content-Type: multipart/form-data

file=<作品引用追踪.xlsx>
```

成功响应与手工批量添加一致，另返回：

```json
{
  "file_name": "作品引用追踪.xlsx",
  "parsed_row_count": 20,
  "created_count": 20
}
```

#### 13.7.3 模板下载

模板：

```http
GET /api/geo-generate/projects/1001/citation-tracking/works/import-template?format=xlsx
GET /api/geo-generate/projects/1001/citation-tracking/works/import-template?format=xls
```

XLS 与 XLSX 下载文件必须都使用 `文章链接`、`文章标题` 两列表头，且能被同一导入接口再次导入。默认只输出表头，不携带源文件中的非生产示例数据。导入解析按表头名而不是列序号定位；缺列、多列、重复表头、合并单元格或公式单元格均返回行级/文件级错误。

### 13.8 作品详情

```http
GET /api/geo-generate/projects/1001/citation-tracking/works/9001
```

支持通用引用筛选，返回：

```json
{
  "id": 9001,
  "title": "示例景区开放时间",
  "source_url": "https://example.com/articles/opening-hours",
  "source": {
    "domain": "example.com",
    "name": "示例官网",
    "type": "enterprise_official",
    "type_name": "企业/景区官网"
  },
  "link_status": "normal",
  "link_status_label": "正常",
  "published_at": "2026-07-23T00:00:00+08:00",
  "published_at_source": "json_ld",
  "created_at": "2026-07-26T10:00:00+08:00",
  "aliases": [],
  "citation_summary": {
    "citation_count": 2,
    "citing_prompt_count": 2,
    "first_cited_at": "2026-07-26T16:20:00+08:00",
    "last_cited_at": "2026-08-07T09:30:00+08:00",
    "platforms": []
  },
  "data_scope": {}
}
```

`published_at` 为空时前端显示 `—`；`platforms` 按基础平台去重渲染 Logo。`checking/unknown` 的 `link_status_label` 均为“待检查”。

跨项目、跨租户、已删除或不存在统一返回 `40400`。

### 13.9 引用事件明细

```http
GET /api/geo-generate/projects/1001/citation-tracking/works/9001/citations
  ?platform_codes=qwen_web&page=1&page_size=20
```

支持通用引用筛选，分页项：

```json
{
  "answer_id": 100000001234,
  "observation_id": 100000001234,
  "run_id": 7001,
  "prompt_id": 301,
  "prompt_text": "示例景区什么时候开放？",
  "platform": {
    "platform_code": "qwen",
    "platform_name": "通义千问",
    "base_platform": "qwen",
    "base_platform_label": "通义千问",
    "endpoint_type": "web",
    "endpoint_label": "通义千问 网页端",
    "logo_url": null
  },
  "collected_at": "2026-08-07T09:30:00+08:00",
  "mentioned_brands": [
    {
      "brand_identity_id": 8801,
      "brand_name": "示例景区",
      "brand_role": "target"
    },
    {
      "brand_identity_id": 8802,
      "brand_name": "示例竞品",
      "brand_role": "competitor"
    }
  ],
  "matched_citations": [
    {
      "citation_id": 100000008888,
      "citation_no": 1,
      "title": "示例景区开放时间",
      "url": "https://example.com/articles/opening-hours",
      "matched_alias_type": "submitted",
      "site_name": "示例官网",
      "quoted_text": "景区每日开放时间为……"
    }
  ]
}
```

默认按 `collected_at DESC, observation_id DESC` 排序。

端点下拉选项通过现有 `/api/geo-monitoring/platform-endpoints?enabled=true` 生成。顶部基础平台选择先展开成端点集合；详情选择“全部 N 个端”时传该集合，选择具体端点时只传一个 `platform_code`。`mentioned_brands` 返回完整集合，页面直接展示前 3 个并对其余项提供完整悬浮提示。

### 13.10 删除作品

```http
DELETE /api/geo-generate/projects/1001/citation-tracking/works/9001
```

成功：

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "work_id": 9001,
    "deleted": true
  }
}
```

行为：

- 校验项目、租户和作品归属。
- 同一事务软删除作品和 URL 别名。
- 不删除 Observation、Citation、Prompt 或 Run。
- 对已删除作品重复调用返回 `40400`，不泄露历史存在性。

### 13.11 导出

```http
GET /api/geo-generate/projects/1001/citation-tracking/works/export?...filters
```

- 格式固定为 XLSX。
- 文件名：`work-citation-tracking-{project_id}-{yyyyMMddHHmmss}.xlsx`。
- 汇总最多 10,000 个作品，引用明细最多 50,000 个事件。
- 超过上限返回 `40945`，提示缩小日期或平台范围；不静默截断。
- 生成失败不返回空文件。

## 14. Excel 解析安全与原子性

### 14.1 格式支持

- `.xlsx` 可继续使用现有 OpenPyXL。
- 用户提供的基线模板已确认是 OLE Compound File / BIFF8 `.xls`；`.xls` 为第一期硬性兼容格式。
- `.xls` 需要新增受控解析与生成适配器；实现阶段选择支持 BIFF8 的库、固定安全版本并纳入依赖安全评审，不得把改扩展名的 XLSX 当作 XLS。
- XLS 下载模板必须生成真实 BIFF8 格式；若候选依赖无法通过安全审查，属于实施阻塞项，应升级评审解决，不能静默取消格式、伪造文件或降级为 XLSX。
- 通过文件签名和实际解析结果校验格式，不只相信扩展名或 Content-Type。

### 14.2 防护

- 文件最大 5 MiB。
- 工作表数量最大 5，只读取第一个可见且非空的工作表；其余工作表必须为空。
- 最多读取 1001 行和 10 列，超过立即停止。
- 禁止宏、外部链接、公式和嵌入对象；标题或 URL 单元格以 `= + - @` 开头时，作为普通文本前必须显式转义，避免后续导出公式注入。
- 不记录原始文件内容和完整 URL 到普通日志。
- 临时文件写到工作区受控临时目录，请求结束后清理。

### 14.3 校验顺序

1. 文件级格式与大小。
2. 表头。
3. 空行清理。
4. 字段长度和 URL 语法。
5. 文件内规范化 URL 重复。
6. 与当前项目活跃作品重复。
7. 所有行通过后，在一个数据库事务中批量写入作品和 submitted 别名。

并发请求仍由数据库部分唯一索引兜底；发生竞态时回滚整批并返回重复链接错误。

## 15. 生命周期、事务与幂等

### 15.1 添加

```mermaid
sequenceDiagram
    participant U as User
    participant A as API
    participant D as Database
    participant B as Broker
    participant W as Link Worker
    participant E as Safe Egress

    U->>A: 批量提交标题 + URL
    A->>A: 完整批次校验
    A->>D: 短事务写 Work + submitted Alias
    D-->>A: commit
    A->>B: 投递 link check
    A-->>U: Work(link_status=checking)
    B->>W: 消费任务
    W->>D: 短事务认领后释放连接
    W->>E: 安全检查 URL（事务外）
    E-->>W: 最终 URL / canonical / metadata
    W->>D: 短事务写状态与别名
```

### 15.2 新监测数据

新 ObservationCitation 写入 `url_match_version/hash` 后，无需额外同步任务。下一次页面查询会自动匹配，因此：

- 官方直连、ProviderBatch、回调和晚到恢复使用同一结果。
- 分析重跑替换 Citation 后也不会留下旧事件。
- 不存在“事件 Actor 丢消息导致永远漏计”的问题。

### 15.3 幂等

- 同项目相同规范化主 URL 只允许一个有效作品。
- 同一作品每个规范化 URL 只允许一个有效别名。
- 引用事件使用 `DISTINCT(work_id, observation_id)`，查询天然幂等。
- 链接检查 Actor 可重复执行；写回前验证作品仍有效且 URL 版本未变化。
- 周期扫描补偿 API 提交后 broker 投递失败。

## 16. 权限与数据隔离

- 全部路由继承 `geo_monitoring` 路由级 `require_api_auth`，主前缀与兼容前缀执行同一鉴权和租户校验。
- 所有入口先调用 `ensure_project_tenant_access(db, project_id)`。
- Work 和 Alias 创建使用 `stamp_tenant_fields()`。
- Work ID 查询必须同时带 `project_id`、`tenant_id`（鉴权开启时）和 `is_deleted=false` 条件。
- 引用聚合必须由当前项目的 Observation 起始，禁止只凭 URL 哈希跨项目连接。
- 相同公开 URL 可以被不同租户或项目分别追踪，各自只统计本项目监测回答。
- 跨租户、跨项目和不存在统一返回 `40400`。
- 导出、详情和删除执行同等权限校验。

## 17. 错误码

新增 code 使用监测域现有错误码约定，实施时同步全局 API 文档和错误码表。

| code | HTTP | 场景 |
| --- | --- | --- |
| `40400` | 200 | 项目或追踪作品不存在；跨项目/跨租户同等。 |
| `40944` | 409 | 当前项目已追踪同一规范化 URL，或并发创建命中唯一约束。 |
| `40945` | 409 | 导出行数超过同步导出上限。 |
| `422` | 200 | Pydantic 参数、时间、枚举、分页或文件结构基础校验失败。 |
| `42214` | 200 | 单个作品标题或 URL 业务格式无效。 |
| `42215` | 200 | 批量/导入校验失败；`data.errors` 返回行级问题，整批未写入。 |

链接检查中的站点 404、超时或 DNS 错误是作品状态结果，不作为添加 API 错误返回。

## 18. 配置设计

建议新增配置：

| 配置 | 默认 | 说明 |
| --- | --- | --- |
| `WORK_CITATION_TRACKING_ENABLED` | `false` | 总开关；历史回填验收后才能开启。 |
| `WORK_TRACKING_LINK_CHECK_ENABLED` | `false` | 链接检查开关。prod 开启时要求安全出网配置有效。 |
| `WORK_TRACKING_LINK_CHECK_PROXY_URL` | 空 | 专用安全出网服务或代理地址，不在代码中回退测试 URL。 |
| `WORK_TRACKING_LINK_CHECK_PROXY_ENFORCES_SSRF` | `false` | 代理自身具备私网阻断与 DNS rebinding 防护的显式运维确认。 |
| `WORK_TRACKING_LINK_CHECK_PROXY_ENFORCES_HARD_TIMEOUT` | `false` | 代理为每次请求强制不可续期墙钟总时限的显式运维确认；生产开启链接检查时必填 `true`。 |
| `WORK_TRACKING_LINK_CHECK_RECHECK_HOURS` | `24` | 正常链接复检周期。 |
| `WORK_TRACKING_LINK_CHECK_BATCH_SIZE` | `100` | Scheduler 单批投递量。 |
| `WORK_TRACKING_LINK_CHECK_MAX_CONCURRENCY` | `4` | Worker 外部请求并发。 |
| `WORK_TRACKING_LINK_CHECK_TIMEOUT_SECONDS` | `10` | 应用侧跳转链/响应体总预算与 HTTP 阶段超时；连接和响应头硬总时限由受控代理保证。 |
| `WORK_TRACKING_LINK_CHECK_MAX_REDIRECTS` | `5` | 最大跳转。 |
| `WORK_TRACKING_LINK_CHECK_MAX_RESPONSE_BYTES` | `1048576` | 最大响应读取字节。 |
| `WORK_TRACKING_IMPORT_MAX_BYTES` | `5242880` | 导入文件上限。 |
| `WORK_TRACKING_IMPORT_MAX_UNCOMPRESSED_BYTES` | `20971520` | XLSX ZIP 总解压大小上限。 |
| `WORK_TRACKING_IMPORT_MAX_ROWS` | `1000` | 导入行上限。 |
| `WORK_TRACKING_EXPORT_MAX_EVENTS` | `50000` | 同步导出事件上限。 |
| `WORK_TRACKING_MAX_WINDOW_DAYS` | `366` | 查询最大日期范围。 |

配置进入 `.env.example` / Nacos 映射时只写占位值，不写真实凭证。prod 不允许使用测试代理、Stub verifier 或测试域名兜底。

`APP_ENV=prod` 且同时开启作品追踪与链接检查时，安全出网配置缺失或非法必须在启动阶段 fail-fast；不得等到用户添加作品后才把配置问题降级为普通站点错误。

## 19. 性能与缓存

### 19.1 查询策略

- 以 URL SHA-256 做窄索引等值连接，再核对完整 URL。
- 先限定项目、Run、时间和平台，再连接 Citation。
- 列表只聚合当前页作品；按首次引用排序除外。
- 平台和 Prompt 批量加载，禁止 N+1。
- 汇总与信源排行共享引用事件 CTE。
- 默认近 7 天，最大 366 天。

### 19.2 第一阶段缓存决策

第一阶段不接入现有 analytics cache：

- 新增或删除作品会立刻改变库存和匹配结果。
- 作品级筛选组合较多。
- 先用索引和压测确定真实瓶颈。

若需要缓存，key 至少包含租户、项目、作品数据版本、Run 数据指纹、时间、平台和筛选项；新增/删除作品和新 Run 完整性发布都必须失效。不得只按日期缓存造成跨租户或陈旧结果。

### 19.3 性能门槛

实现验收数据集建议：

- 单项目 1000 个追踪作品。
- 100 万条 ObservationCitation。
- 90 天范围、5 个平台。

目标：

- summary p95 不高于 800 ms。
- 作品列表第一页 p95 不高于 800 ms。
- 单作品引用明细 p95 不高于 500 ms。
- 无慢查询全表扫描；执行计划命中项目/时间和 URL 哈希索引。

性能门槛需在接近 PostgreSQL 生产配置下测量，SQLite 单测不能替代。

## 20. 可观测性与运维

### 20.1 指标

建议暴露：

- `work_tracking_query_duration_seconds{endpoint}`。
- `work_tracking_link_checks_total{result}`。
- `work_tracking_link_check_queue_lag_seconds`。
- `work_tracking_link_check_due_total`。
- `work_tracking_import_rows_total{result}`。
- `work_tracking_export_events_total`。
- `work_tracking_citation_hash_backfill_remaining`。

### 20.2 日志

结构化日志只记录：

- tenant/project/work ID。
- URL hash 和规范化域名。
- 状态、错误 code、耗时、HTTP 状态。
- 导入文件名、大小、行数和错误数量。

不记录：

- 完整 URL query 中可能携带的 token。
- 页面正文。
- 用户上传的完整表格内容。
- API Key、代理凭证、Cookie 或 Authorization。

### 20.3 告警

- 待检查任务积压超过两个周期。
- 安全出网依赖连续失败。
- 链接检查 SSRF 阻断率异常上升。
- Citation URL hash 回填剩余数不下降。
- summary p95 或数据库扫描行数超过门槛。

## 21. 代码落点

本次后端实际文件范围（前端后续另行对接）：

```text
backend/app/geo_generate/models.py
backend/app/geo_generate/api/work_citation_tracking.py
backend/app/geo_generate/api/__init__.py
backend/app/geo_generate/schemas/work_citation_tracking.py
backend/app/geo_generate/services/work_citation_tracking.py
backend/app/geo_generate/services/work_citation_files.py
backend/app/geo_generate/services/work_link_checker.py
backend/app/geo_generate/services/work_tracking_metrics.py
backend/app/geo_monitoring/services/citation_urls.py
backend/app/geo_monitoring/services/collection.py
backend/app/geo_monitoring/services/fact_normalization.py
backend/app/geo_monitoring/observation_models.py
backend/app/worker/actors/work_tracking.py
backend/alembic/versions/20260810_0038-geo_monitoring_0038_work_citation_tracking.py
backend/alembic/versions/20260810_0039-geo_monitoring_0039_work_citation_match_index.py
backend/scripts/backfill_observation_citation_url_hash.py
backend/tests/geo_generate/test_work_citation_*.py
```

实施时应先确认最新 Alembic head，再选择 revision；不得在并行分支中硬编码本文档编写时推测的下一个编号。

## 22. 迁移与发布方案

### 22.1 Expand

1. 新增两张追踪表。
2. 给 `geo_observation_citation` 新增可空匹配版本和哈希。
3. 新增部分索引。
4. 部署所有 Citation 写入路径的双写代码。
5. 保持 `WORK_CITATION_TRACKING_ENABLED=false`。

迁移只改结构，不在 Alembic 事务中扫描并哈希全部历史 Citation，避免生产长锁和不可控升级时间。

### 22.2 历史回填

提供显式脚本，要求：

- 必须使用 `DATABASE_URL`。
- 默认 `--dry-run`，写入必须显式 `--apply`。
- 按 ID 游标和固定 batch 提交，可安全续跑。
- 只处理 `url_match_hash IS NULL` 且 URL 可规范化的行。
- 输出扫描、成功、无效、失败和剩余计数。
- 日志不输出完整 URL。
- 失败批次回滚，不影响已提交批次。

回填验收 SQL/脚本必须证明：所有可规范化且 `is_citation=true` 的当前 Citation 都有版本和哈希；随机抽样重算一致。

### 22.3 Enable

1. 完成回填和查询压测。
2. 部署 `work_tracking` Worker，并确认 Scheduler 能投递。
3. 配置安全出网依赖。
4. 开启后端功能开关。
5. 上线前端入口。
6. 观察队列、DB、查询 p95 和 SSRF 阻断指标。

### 22.4 回滚

- 应用回滚：关闭功能开关和页面入口；新增表与列保留，不自动 downgrade。
- Worker 回滚：停止新的链接检查任务，已有作品数据仍可保留。
- 数据库 downgrade 只在备份、确认数据影响和明确操作窗口后执行。
- 删除追踪表会丢失用户维护的作品库存，不得作为普通应用回滚步骤。

## 23. 测试设计

实现必须采用 Red-Green TDD。测试默认 SQLite、Stub broker、Fake link verifier 和 Fake Agent LLM，不连接真实平台或真实站点。

### 23.1 URL 单元测试

- scheme/host 大小写、默认端口、fragment、空 path。
- path 大小写、尾斜杠和 query 不被错误归并。
- IDNA 域名。
- 非 HTTP(S)、userinfo、非法 IPv6、超长 URL。
- 同输入稳定生成相同 version/hash。
- 哈希命中后完整 URL 二次比较。
- redirect/canonical 别名冲突时不双归属。

### 23.2 指标测试

- 同一回答重复引用同一作品只计一次。
- 同一问题跨 Run/平台的引用问题数去重。
- 同一作品跨平台、跨问题的引用次数正确。
- `is_citation=false` 排除。
- failed/invalid Observation 排除。
- 未通过完整性门禁的 Run 排除。
- 跨 PromptSet 版本绝对计数可聚合。
- 日期左闭右开和项目时区边界。
- 平台过滤。
- 删除作品后指标立即移除，但监测事实未删除。

### 23.3 API 契约测试

- 统一响应和分页字段。
- 概览、信源排序和零值。
- 列表筛选、两种排序、问题预览。
- 列表只返回一条问题预览并正确计算 `remaining_prompt_count`。
- 详情发布时间及空值、基础平台 Logo 去重、端点筛选和证据分页。
- 详情提及品牌只读取 `ObservationBrand.is_mentioned=true`，目标品牌优先且无 N+1。
- “查看回答”的 `answer_id` 能直接调用现有答案详情接口。
- 原子批量添加。
- 项目内重复 URL 和并发唯一冲突。
- 跨租户/跨项目统一 404。
- 软删除幂等边界。
- 主前缀 `/api/geo-generate` 全部接口可用，旧 `/api/geo-monitoring` 与 `/api/v1/geo-monitoring` 对应路径均不存在。

### 23.4 Excel 与导出测试

- 真实 `.xls` / `.xlsx` 模板可再次导入。
- XLS 基线验证 `Sheet1!A1:B1` 为 `文章链接`、`文章标题`，并验证空白 `Sheet2`、`Sheet3` 不影响导入。
- 发布模板不包含源文件的非生产示例记录，解析器也不通过硬编码示例内容跳行。
- 文件签名与扩展名不一致。
- 表头、空行、重复、超行、超大小。
- 公式、外部链接、合并单元格和恶意单元格。
- 任一行失败整批不落库。
- 导出两张工作表、中文、时间和 URL 单元格安全。
- 超过导出上限明确失败且不返回截断文件。

### 23.5 Worker 与安全测试

- API 事务内不访问网络。
- broker 投递失败后周期扫描补偿。
- worker 重复消费幂等。
- 删除后的作品任务安全退出。
- 私网、回环、保留地址、DNS rebinding 和恶意跳转被阻断。
- 响应大小、超时和跳转上限。
- 404/410、403、429、5xx、TLS、DNS 对应状态机。
- Canonical 跨站点不接受。
- 发布时间只从允许的结构化元数据提取；正文日期、HTTP `Last-Modified` 和 LLM 推断不采纳。
- 发布时间来源优先级、时区解释、重复检查升级来源和元数据消失保留原值。
- Fake verifier 确保自动测试零真实网络调用。

### 23.6 迁移与回填测试

- Alembic 单 head。
- `upgrade head --sql` 可生成。
- 新增约束和索引存在。
- 回填 dry-run 不写库。
- apply 可续跑且重复执行幂等。
- 分析重跑替换 Citation 后哈希仍存在。

### 23.7 前端与原型交互测试（后续前端联调范围）

- 路由 `/monitoring/projects/{project_id}/citation-tracking`、侧栏菜单高亮和项目切换。
- 顶部基础平台多选正确展开网页/手机端点，切换筛选会重置列表页码。
- 状态下拉只出现全部、正常、失效；`checking/unknown` 行展示“待检查”。
- 列表引用问题只展示一条并正确显示 `+N`，作品标题和“详情”打开同一弹窗。
- 手动添加默认 5 行，支持增删行、必填提示、整批错误展示和防重复提交。
- 上传区只接受 `.xls/.xlsx`，模板按钮分别下载真实格式，导入错误显示到具体行。
- 详情显示发布时间空值、平台 Logo、动态“全部 N 个端”、端点筛选、提及品牌溢出提示和“查看回答”。
- loading、局部失败、空列表、无引用、无发布时间和无提及品牌均有明确空态，不显示原型演示数据。
- 扩展现有路由测试并运行 `npm test`、`npm run build`；对上述关键交互增加自动化浏览器验收。

## 24. 验收标准

### 24.1 页面

- 顶部 7/30/90 天、自定义日期和 AI 平台筛选能驱动全部引用派生数据。
- 四项概览与本文口径一致。
- 信源排行、作品列表、分页和筛选与真实数据一致。
- 页面入口位于“AI 监测 → 监测中心”，页面与接口都使用当前项目上下文。
- 列表问题列按原型展示一条问题和 `+N`；状态筛选只有全部、正常、失效。
- “原文”打开正确 URL；“详情”展示发布时间、首次引用、平台 Logo、端点筛选和提及品牌，并能追溯到回答与引用证据。
- 删除二次确认，成功后作品和指标立即消失。

### 24.2 添加与导入

- 手工可添加、删除行和扩展到上限。
- 真实 BIFF8 XLS 与 OOXML XLSX 模板均可下载，并使用 `文章链接`、`文章标题` 表头成功导入。
- 错误返回具体行和字段，任何错误都不产生部分数据。
- 重复 URL 无论串行或并发都只存在一条有效作品。

### 24.3 引用准确性

- 所有计数都能反查到 `ObservationCitation.is_citation=true` 的证据。
- 同一回答重复 citation 不重复计数。
- 不通过标题、域名或 LLM 猜测引用。
- 历史和新增 Citation 使用同一 URL 版本与哈希算法。
- 回调晚到、分析重跑和新增作品历史回看结果一致。

### 24.4 安全与生产

- 跨租户、跨项目无数据泄露。
- 外部链接检查不在数据库事务内。
- SSRF 用例全部通过，生产无测试 URL/Stub 回退。
- 自动测试不连接真实 AI 平台或网站。
- 配置、日志、fixture 和文档无真实凭证。
- 迁移前有备份说明，历史回填可 dry-run、续跑和对账。

### 24.5 文档与交付

实现阶段必须：

- 更新 `docs/API接口文档.md` 的监测域接口契约。
- 在 `docs/change-notes/` 新增契约与页面映射增量。
- 在 `test` 集成时同步 `docs/API接口文档.md` 和 `docs/原型功能_API映射整合精简版.md`。
- 更新 `.env.example`、README/部署说明、Worker 队列说明和必要的生命周期文档。
- 运行与改动风险匹配的后端测试、Alembic heads/SQL 校验和 CodeGraph 同步（若届时存在索引）。

## 25. 风险与取舍

| 风险 | 影响 | 设计缓解 |
| --- | --- | --- |
| AI 平台未返回结构化引用 | 实际被引用但系统无法证明 | 明确能力边界，不做正文猜测；展示数据范围和平台引用能力。 |
| URL 参数或发布平台跳转导致漏匹配 | 同一文章存在不同地址 | 安全保存 redirect/canonical 别名；不做高风险宽松规则。 |
| 链接检查引入 SSRF | 访问内网或云元数据 | 独立受控出网、逐跳校验、DNS rebinding 防护、限流和响应限制。 |
| 历史 Citation 规模大 | 迁移时间和查询性能 | 结构迁移与数据回填分离、分批续跑、功能开关后置、哈希索引。 |
| 相同 URL 被重复添加 | 双计数 | 项目级活跃哈希唯一索引 + 事务回滚。 |
| 平台/Prompt 版本变化 | 统计理解偏差 | 绝对事件跨版本聚合，问题按 prompt_id 去重，响应回显 data_scope。 |
| 实时查询成本增长 | 页面变慢 | 窄索引、范围上限、CTE、页内聚合、PostgreSQL 压测；必要时再引入可重建物化层。 |
| 源类型分类变化 | 信源排行分组展示变化 | 域名为稳定分组键，类型只作展示分类并记录版本。 |
| 网页没有可靠发布日期 | 详情无法展示发布时间 | `published_at` 保持 `null` 并显示 `—`，禁止正文猜测或 LLM 补全。 |
| 回答提及品牌较多 | 详情表格拥挤 | 接口返回完整集合，页面展示前 3 个并提供完整悬浮提示。 |

## 26. 后续可选能力

以下不属于第一期，但当前设计保留兼容空间：

- 文章工作台发布成功后“一键加入追踪”。
- 关联正式 `origin_article_id`。
- 用户手工补充或修正 URL 别名并经过审核。
- 大规模异步导出与导出中心。
- 可重建的日级作品引用聚合表。
- 引用增长趋势、首次/最近引用提醒和通知。
- 在明确预算、问题集和权限后，增加专用作品追踪 Run。
- 对无链接提及进行独立的“疑似引用”识别，并与确定引用严格分栏。

## 27. 原设计阶段待产品确认事项（历史）

开发前只剩以下产品选择需要最终签字；本文已给出推荐默认值：

1. 顶部日期是否按 AI 回答采集时间过滤（推荐：是）。
2. “追踪作品/发布作品”库存数是否不受日期与平台过滤（推荐：不受影响）。
3. 新增作品是否回看已有历史引用（推荐：回看全部保留历史）。
4. 同一作品同一 AI 回答重复引用是否只计 1 次（推荐：是）。
5. 下载模板是否保留一条示例数据（推荐：不保留，只在上传弹窗展示填写示例；若保留，必须显著标记并要求用户覆盖或删除）。

若以上均采用推荐值，本设计无需再次变更即可进入实施计划和 Red-Green TDD。
