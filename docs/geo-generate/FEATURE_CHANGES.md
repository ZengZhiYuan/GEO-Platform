# GEO 生成与分析功能变更

## 2026-12-03 整体分析输入预算默认值上调至 500000 字符

### 变更摘要

`GEO_GENERATE_SKELETON_RUN_ANALYSIS_MAX_PROMPT_CHARS` 默认 system+user 字符预算从 30000 上调为 500000，同步 Settings 默认值、run 创建快照回退、执行回退、探查脚本默认值与 `.env.example`。

触发背景：多信源、多骨架的大 run（如 22 套成功骨架）在 30000 下无法装入「全部骨架 + 每组一篇证据」，`run_analysis` 任务以 `context_budget_exceeded` 失败，父 run 保持 succeeded 而 `analysis_reason` 为空，周配置因此不推送。

### 影响范围

- [config.py](../../backend/app/core/config.py)、[pipeline.py](../../backend/app/geo_generate/services/skeleton/pipeline.py)、[run_analysis_execution.py](../../backend/app/geo_generate/services/skeleton/run_analysis_execution.py)、[skeleton_run_analysis_probe.py](../../backend/scripts/geo_generate/skeleton_run_analysis_probe.py)、[.env.example](../../.env.example)：默认值与回退值统一为 500000。
- 预算只是上限，不增加实际发送内容；仍未超限的 run 行为不变。
- 已创建 run 的预算冻结在 `params.run_analysis_max_prompt_chars`，默认值调整不回溯；这类 run 需运维单独调整参数后重跑。
- 无数据库迁移、无 API 契约变化。部署时应确认该值不超过实际模型窗口可容纳的输入长度。

### 验证方式

- 更新配置默认值断言，运行 `pytest backend/tests/geo_generate/skeleton/test_skeleton_config.py` 及 `run_analysis` 相关专项测试。

## 2026-12-02 暂停小红书（xiaohongshu.com）骨架生成

### 变更摘要

业务决定暂停小红书站点的骨架生成。Stage A 新增业务排除集合 `EXCLUDED_SOURCE_DOMAINS = {"xiaohongshu.com"}`：

- 即使部署环境的 `GEO_GENERATE_SKELETON_SOURCE_DOMAIN_WHITELIST` 包含该域名，也不会被选中；
- 新 run 的白名单快照不再写入该域名，`top_n` 按过滤后的候选数统计；
- 存量 pending run 的白名单快照即使包含该域名，Stage A 最终聚合时同样过滤，不产生分类任务。

`db_citation` 路由、单站 200 URL 上限与平台字数档位实现保留未删除，未来恢复时只需从 `EXCLUDED_SOURCE_DOMAINS` 移除该域名。

### 影响范围

- [citations.py](../../backend/app/geo_generate/services/skeleton/citations.py)：新增 `EXCLUDED_SOURCE_DOMAINS`，`_normalize_whitelist` 统一过滤配置与存量快照。
- [pipeline.py](../../backend/app/geo_generate/services/skeleton/pipeline.py)：创建 run 时过滤排除域名，不写入 `params.source_domain_whitelist` 与 `top_n`。
- 无数据库迁移、无 API 契约变化；已创建并已派发分类/组合 task 的 run 不会被回溯取消（如需清理由运维单独处理）。

### 验证方式

- 新增 `test_business_excluded_domain_never_selected`（白名单含小红书时不产生 SourceGroup）、`test_business_excluded_domains_constant_is_explicit`、`test_create_skeleton_run_filters_business_excluded_domain`（快照与 `top_n` 同步过滤）。
- 原小红书 200 截断与 URL 上限映射测试改用通用域名，继续覆盖通用机制。
- `pytest backend/tests/geo_generate/skeleton/test_skeleton_citations.py test_skeleton_pipeline.py test_skeleton_preparation.py`：45 passed。

## 2026-12-01 骨架正文按信源域名分流为三路获取（db_citation / everyinfra_api / crawler）

### 变更摘要

骨架分析 Stage B 的正文获取从「HTTP 抽取 → Playwright 兜底」单一爬虫路径，收敛为按信源域名分流的三条路线，共用现有 7 天正文缓存与下游分类/合成链路：

- 小红书 `xiaohongshu.com`：数据库直供（`db_citation`），复用监测引用表中窗口内非品牌导向引用的 `quoted_text`，取每个 URL 最长非空文本，不发网络请求、不启动 Playwright；无非空正文记 `failed / empty_content`。
- 知乎 `zhuanlan.zhihu.com`、`zhihu.com` 与抖音 `iesdouyin.com`、`douyin.com`、`m.douyin.com`：走新建的 `EveryInfraClient` 调用 EveryInfra Social API（知乎 `content_detail`、抖音 `video`）；失败、超时、缺密钥或正文为空时直接标该 URL 失败，不回退爬虫。
- 其他域名：保持现有爬虫路线（HTTP 抽取 → Playwright 兜底）。

EveryInfra 客户端边界（评审后补强）：

- `EVERYINFR_APIKEY` 在构造时去除首尾空白与换行，避免 `Authorization` 头非法；纯空白密钥等同未配置。
- 抖音仅放行带非空作品 ID 的单作品链接（`/(share/)?(video|note)/<id>`、`/shipin/<id>`），搜索页、用户主页子路径与空 ID 一律 `url_excluded`，不消耗付费调用。
- 知乎/抖音正文按每批 20 条分批调用并逐批写入 7 天缓存：任务超时或进程中断时，已付费拉回的正文不会全部丢失，重试可直接命中缓存。

配套变更：

- Stage A 新增内置单站 URL 上限 `SOURCE_DOMAIN_URL_LIMITS = {"xiaohongshu.com": 200}`，按 `(-citation_count, normalized_url)` 排序后截断；信源引用总数仍反映窗口全量。
- 骨架提示词 `SITE_WORD_COUNT_LIMITS` 补齐小红书（600 字 / 3 档）、知乎主站（1400 字 / 5 档）、抖音 `douyin.com` 与 `m.douyin.com`（800 字 / 4 档）。
- 新增配置 `EVERYINFR_APIKEY`（默认空字符串）；默认 `GEO_GENERATE_SKELETON_SOURCE_DOMAIN_WHITELIST` 不变。

### 影响范围

- 新增客户端 [everyinfra_client.py](../../backend/app/geo_generate/clients/everyinfra_client.py)：内置接口地址、45s 超时、并发 3、最多 1 次瞬态重试（429 / 可重试 503 / 超时与传输异常），退避上限 5s；不跟随重定向；不支持的知乎/抖音路径前置过滤为 `url_excluded`；日志与错误不包含密钥。
- Stage A：[citations.py](../../backend/app/geo_generate/services/skeleton/citations.py) 新增 `SOURCE_DOMAIN_URL_LIMITS` 与 `load_top_source_groups(url_limit_by_domain=...)`；显式传 `{}` 表示不限制，未配置域名不截断。
- Stage B：[classification_fetch.py](../../backend/app/geo_generate/services/skeleton/classification_fetch.py) 新增 `resolve_content_source_route`、`fetch_and_cache_db_citation_contents`、`fetch_and_cache_everyinfra_contents`、公开只读入口 `load_longest_quoted_texts` 与公共缓存写入 helper（按 `url_hash` 去重，但同 hash 的每个成功 URL 仍回填同一缓存行）；[classification_execution.py](../../backend/app/geo_generate/services/skeleton/classification_execution.py) 按信源域名分流，仅爬虫路线初始化 Playwright 并消费 `fetcher_factory`；`TaskContext` 透传 run 窗口（`store_to_utc` 归一）供数据库直供使用。
- 数据库直供窗口口径：`load_longest_quoted_texts` 先经 `to_store` 归一窗口，与 Stage A 引用口径一致，避免 naive UTC 被当项目本地时间导致 8 小时偏移。
- 提示词：[prompts.py](../../backend/app/geo_generate/services/skeleton/prompts.py) 的 `SITE_WORD_COUNT_LIMITS` 新增 4 个域名，查表统一经 `normalize_domain`（兼容 `www.`/大写/尾点写法）；`SKELETON_SYNTHESIZE_PROMPT_VERSION` 仍为 25，`SkeletonGuide` 仍为 v9。
- 数据库：无表结构变更、无 Alembic 迁移；`fetch_method` 新增值 `db_citation` / `everyinfra_api`（列宽 20 已满足）。
- 配置：[.env.example](../../.env.example) 新增 `EVERYINFR_APIKEY=`。默认白名单已含 `zhuanlan.zhihu.com` 与 `iesdouyin.com`，发布到已启用骨架分析的环境前须配置有效密钥；未配置时运行期按单 URL 软降级（`fetch_error="api_key_missing"`），不阻塞应用启动。
- 不改动 Stage C、整体分析、周配置推送契约与前端代码；`fetch_contents` 签名保持不变。
- 探查脚本 [skeleton_pipeline_probe.py](../../backend/scripts/geo_generate/skeleton_pipeline_probe.py) 同步三路分流：新增 `--allow-real-api`（知乎/抖音未授权时零请求，记 `real_api_not_authorized`），`classifications.csv` 新增 `fetch_route` 列，summary 输出路由与 `fetch_method_counts`；脚本仍只读，不写正文缓存。
- 探查脚本 Stage A 补上 `contains_brand=False`，与生产 Stage A 事实口径一致（此前会把品牌导向引用计入探查样本，导致小红书等域名出现生产不会选中的 URL）。

### 验证方式

- 新增 `test_everyinfra_client.py`（72 项）：知乎/抖音路径归一化与动作映射、不支持路径零请求过滤（含抖音搜索页/用户子路径/空作品 ID）、非法 JSON/空正文、429 与可重试 503 有界重试、`Retry-After` 解析与 5s 封顶（含错误体无效时回退响应头）、3xx/4xx/retryable=false 不重试、超时与传输异常、缺密钥脱敏、密钥首尾空白/换行归一、空批次短路、单条异常隔离、批量并发与单条隔离。
- 扩充 `test_skeleton_citations.py`（单站 200 截断、`{}` 关闭默认、未配置域名不截断、引用总数不变）、`test_skeleton_classification_fetch.py`（路由、数据库直供最长文本/截断/品牌过滤/窗口缺失/naive UTC 窗口与 Stage A 同口径、外部 API 缓存写入与仅透传 `max_chars`、分批落盘在后续批次异常时保留前序缓存、同 hash 重复 URL 不误标失败）、`test_skeleton_classification_execution.py`（小红书 db_citation 与缓存命中、知乎/抖音外部 API 且不回退、缺密钥软降级、爬虫路线不变、lease 耗尽窗口透传）、`test_skeleton_config.py` 与 `test_skeleton_synthesize_prompts.py`（新增域名归一命中档位用例）。
- `pytest backend/tests/geo_generate/skeleton -q`：863 passed / 11 failed；11 个失败与改动前基线完全一致（`test_article_types` 4 个、`test_skeleton_classification_execution` 3 个、`test_skeleton_synthesize` 1 个、`test_skeleton_synthesize_prompts` 3 个），非本次改动引入。
- `pytest backend/tests/geo_generate -q`：1574 passed / 12 failed；除上述 11 个 skeleton 基线失败外，另有 1 个既有基线失败 `test_article_generation_prompt.py::test_system_prompt_self_check_covers_contrast_and_itinerary_logic`（与本次改动无关）。
- 全部自动化测试离线运行（`httpx.MockTransport` + SQLite），未发起真实 EveryInfra 调用，也未写入真实密钥。
- probe 测试补充三路分流、未授权零请求、爬虫路线不变、`fetch_route` 列与小红书端到端 db_citation 用例；`test_skeleton_pipeline_probe.py` 23 passed。
- 按用户授权对测试库项目 1（杭州宋城）跑真实 A→B→C：小红书 4 条全部 `empty_content`（非品牌引用无 `quoted_text`，链路未启动 Playwright）；抖音 1 条成功并合成 1 个 combo；知乎问答 7 条中 5 条成功、2 条 `/pin/` 前置 `url_excluded`，4 个 combo 全部成功；知乎专栏 81 条全部成功，6 个 combo 全部成功。全程未写业务表。

## 2026-11-06 骨架分析定时批次排除项目 196

### 变更摘要

- 骨架分析定时周批次扫描 `active` 项目时，固定排除 `project_id = 196`，不为该项目创建新的骨架分析 run。
- 人工触发接口（`POST /projects/{project_id}/skeleton-analysis-runs`）不受影响，仍可按项目显式发起。

### 影响范围

- 实现：[pipeline.py](../../backend/app/geo_generate/services/skeleton/pipeline.py) 新增模块常量 `_EXCLUDED_SCHEDULED_PROJECT_IDS`，仅作用于 `enqueue_skeleton_batch` 的项目扫描查询。
- 无 API 契约、数据库结构、配置项与推送 payload 变化；不改动已创建或进行中的 run。

### 验证方式

- 新增 `test_enqueue_skips_special_excluded_project_ids`（排除项目不建 run、其他项目正常）与 `test_special_excluded_project_id_is_196`（守护排除集合）。
- `pytest backend/tests/geo_generate/skeleton`：736 passed / 11 failed，11 个失败与改动前既有基线完全一致（`test_article_types` 4 个、`test_skeleton_classification_execution` 3 个、`test_skeleton_synthesize` 1 个、`test_skeleton_synthesize_prompts` 3 个）。

## 2026-11-03 骨架字数档位扩为 6 档并按信源平台约束（Prompt v25 / guide v9）

### 变更摘要

骨架合成（Stage C）的 `wordCountLevel` 从中台码表的 5/6 两档扩展为完整 6 档，并按信源平台建议正文上限约束最高档位：

- 1 = 100–200 字，2 = 200–400 字，3 = 400–600 字，4 = 600–1000 字，5 = 1000–1400 字，6 = 1400–1800 字；
- 平台最高档位（按建议正文最大值落入档位）：Trip.com `tw.trip.com` / 携程 `m.ctrip.com` 1000 字 → 4 档；今日头条 `m.toutiao.com` 1200 字 → 5 档；抖音 `iesdouyin.com` 800 字 → 4 档；知乎 `zhuanlan.zhihu.com` 1400 字 → 5 档；未登记平台（含大众点评）按全局 6 档；
- 选择规则：先按样本 `body_chars` 与结构详略选档，再与平台最高档位取较小值；以字数少为准，无法判断时取平台最高档位与 5 的较小值；
- 平台上限只写入提示词，不做服务端硬校验。

### 影响范围

- 契约：`SkeletonGuide` v8 → v9，`wordCountLevel` 值域 `Literal[5, 6]` → `Literal[1, 2, 3, 4, 5, 6]`；布尔值显式拒绝。
- 提示词：v24 → v25，新增 6 档码表、`SITE_WORD_COUNT_LIMITS` 平台映射、user prompt「本平台最高字数档位」行、自检第 16 条。
- 推送：可推 guide 白名单扩至 `9`；合法档位 1–6 透传；历史 v4–v8 与异常值回退 5。
- 整体分析输入：白名单同步扩至 `9`。
- 无数据库迁移、无公共 API 变化、无新配置项；`guide_markdown` 与文章生成 prompt 不变。
- 同步更新[骨架分析字数档位 SPEC](生成文章工作台/2026-10-28-骨架分析字数档位/SPEC.md)与[推送主题 SPEC](生成文章工作台/2026-10-17-骨架周配置推送中台/SPEC.md)（D6 / D7 / §4 / §5 / §9）。

### 验证方式

- 更新测试：契约（v9、1–6 通过、0/7/-1/8/字符串/布尔/缺失拒绝、schema 枚举导出）、提示词（版本 25、6 档码表、平台上限文案、user prompt 注入）、平台映射（5 域名 + 未登记回退 6）、推送（v9 1–6 透传、v4–v8 与异常值回退 5）、整体分析输入（v9 纳入）。
- `pytest backend/tests/geo_generate/skeleton`：734 passed / 11 failed，失败项与改动前基线完全一致（4 个 `test_article_types`、3 个 `test_skeleton_classification_execution`、1 个 `test_skeleton_synthesize`、3 个 `test_skeleton_synthesize_prompts` 旧文案断言）。
- `pytest backend/tests/geo_generate`：1445 passed / 12 failed；除上述 11 个 skeleton 基线失败外，另有 1 个既有基线失败 `test_article_generation_prompt.py::test_system_prompt_self_check_covers_contrast_and_itinerary_logic`（文章生成提示词旧文案断言，与本次改动无关）。
- 未执行真实 LLM 调用与真实中台推送；建议用离线 probe 重跑样本，人工核验档位选择与 payload。

## 2026-10-30 maxDestinationCount 统一最小值并限定类型范围（Prompt v24）

### 变更摘要

骨架合成提示词对 `maxDestinationCount` 统一最小值并增加按文章类型的取值范围，解决输出值偏大或出现 0 的问题：

- 最小值统一为 2，禁止输出 0 或 1；骨架只围绕单一景区展开时也输出 2；
- 多日游类骨架在 2 到 5 之间；
- 榜单类骨架在 4 到 8 之间；
- 其他类型参照正文实际范围就近取小值，但不得小于 2，禁止夸大。

分析步骤「判断目的地范围」、字段规则与输出前自检第 8 条统一为同一口径，删除原「单一景区=0 / 多景区不小于 2」的旧表述。

### 影响范围

- [提示词](../../backend/app/geo_generate/services/skeleton/prompts.py)：Prompt v22 → v24，`maxDestinationCount` 分析步骤、字段规则与自检条目更新；无 schema、API、数据库变化，guide 仍为 v8，历史数据不回填。
- `guide_schema.py` 的 `maxDestinationCount` 仍允许 `ge=0`，历史 guide 中的 0 不会被改写；本次仅在提示词层约束新产出。

### 验证方式

- 更新 `test_skeleton_synthesize_prompts.py`：版本断言改为 24；`maxDestinationCount` 断言改为「最小值统一为 2」「多日游类骨架在 2 到 5」「榜单类骨架在 4 到 8」，并断言 system 中不再出现「输出 0」「目的地最大数量为 0」。
- `pytest backend/tests/geo_generate/skeleton`：711 passed / 11 failed，失败项与改动前基线完全一致（4 个 `test_article_types`、3 个 `test_skeleton_classification_execution`、4 个旧文案断言），非本次改动引入。

## 2026-10-28 骨架分析新增成稿字数档位（Prompt v22 / guide v8）

### 变更摘要

骨架合成（Stage C）新增整数枚举字段 `wordCountLevel`，与 `emoji` 等同为结构化判定字段：

- `5` = 成稿全文 1000–1400 字；
- `6` = 成稿全文 1400–1800 字；
- 没有更高或更低档位。以字数少为准：默认输出 `5`；仅当多数有效样本正文明显超过 1400 字、且骨架内容确实需要更大篇幅时才输出 `6`。

周配置推送的 `structures[].wordCountLevel` 从「固定 `5`」改为「透传 guide v8 字段」；历史 v4–v7 guide 与异常值仍回退 `5`，历史数据不改写。

### 影响范围

- [契约](../../backend/app/geo_generate/services/skeleton/guide_schema.py)：`SkeletonGuide` v7 → v8，新增必填 `wordCountLevel`（`Literal[5, 6]`）。
- [提示词](../../backend/app/geo_generate/services/skeleton/prompts.py)：Prompt v21 → v22，新增「判断字数档位」分析步骤与输出/自检要求；`body_chars` 说明由「不转换为字数」改为「据此选择字数档位」。
- [推送](../../backend/app/geo_generate/services/skeleton/week_push.py)：新增 `_resolve_word_count_level`，可推 guide 的 `schema_version` 白名单扩至 `8`，历史与异常值回退 `5`。
- [整体分析输入](../../backend/app/geo_generate/services/skeleton/run_analysis_input.py)：白名单同步扩至 `8`，v8 guide 进入 run 级整体分析。
- [模型注释](../../backend/app/geo_generate/models.py)：`guide_json` 现行版本说明更新为 v8。
- 无数据库迁移、无公共 API 变化、无新配置项；`guide_markdown` 与文章生成 prompt 不变，不联动下游。历史 guide 不回填。
- 同步更新 [骨架分析字数档位 SPEC](生成文章工作台/2026-10-28-骨架分析字数档位/SPEC.md)、[PLAN](生成文章工作台/2026-10-28-骨架分析字数档位/PLAN.md) 与 [推送主题 SPEC](生成文章工作台/2026-10-17-骨架周配置推送中台/SPEC.md)（D6 / D7 / §4）。

### 验证方式

- 新增/更新测试：`test_skeleton_guide_schema.py`（v8 必填、`5` / `6` 通过、`4` / `7` / 字符串 / 布尔 / 缺失拒绝、schema 整数枚举导出）、`test_skeleton_synthesize_prompts.py`（版本 22、码表与「以字数少为准」、user prompt 字段清单）、`test_week_push_payload.py`（v8 透传 `5` / `6`、v4–v7 与异常值回退 `5`）、`test_run_analysis_input.py`（v8 纳入整体分析）、`test_combo_execution.py` 与 `test_skeleton_synthesize.py`（v8 落库断言）。
- `pytest backend/tests/geo_generate/skeleton`：711 passed / 11 failed，失败项与改动前基线完全一致（4 个 `test_article_types`、3 个 `test_skeleton_classification_execution`、1 个 `test_skeleton_synthesize` 旧文案断言、3 个 `test_skeleton_synthesize_prompts` 旧文案断言）。
- 未执行真实 LLM 调用与真实中台推送；建议用 `skeleton_pipeline_probe` 离线重跑一套样本，人工核验 `wordCountLevel` 选择与推送 payload。

## 2026-10-26 骨架批次去除 7 天时长幂等

### 变更摘要

骨架分析定时批次不再按「距上次 run 是否满 N 天」跳过项目。批次改为对每个 active 项目直接建 pending run 并投递，只在同项目已有未删除的 `pending` / `running` run 时跳过。已结束的 run（`succeeded` / `partial_success` / `failed`）不再阻塞下一批次。

变更原因：调度 cron 由 `0 7 * * mon` 改为 `0 22 * * sun` 后，触发时刻提前约 9 小时，超出 10 分钟边界容差。迁移后首次触发时，上一周的 run 仍落在 7 天窗口内，全部项目被跳过，未建任何 run。

### 影响范围

- [批次编排](../../backend/app/geo_generate/services/skeleton/pipeline.py)：`enqueue_skeleton_batch` 的去重判据改为 `get_in_progress_run`；删除 `_RECENT_RUN_BOUNDARY_GRACE`；`SkeletonBatchEnqueueResult.skipped_recent` 改名 `skipped_in_progress`，批次完成日志的字段名同步变化。
- [仓库层](../../backend/app/geo_generate/repositories/skeleton.py)：删除 `has_recent_non_failed_run`。
- `GEO_GENERATE_SKELETON_SCHEDULE_INTERVAL_DAYS` 键名保留，但只决定每次 run 的数据窗口（`window_start = 触发时刻 - N 天`），不再参与批次去重。无数据库迁移、无公共 API 变化、无前端变化。
- 运维影响：触发频率只由 `geo_schedule` 平台行 `skeleton_analysis.daily` 的 cron 决定。手工重投 `run_skeleton_analysis_batch` Actor 时，仅当该项目仍处 `pending` / `running` 才跳过，其余会建新 run。

### 验证方式

- `backend/tests/geo_generate/skeleton/test_skeleton_batch.py`：`test_enqueue_creates_run_for_all_active_projects` 覆盖近期 `succeeded` 不再阻塞；`test_enqueue_skips_project_with_in_progress_run` 参数化覆盖 `pending` / `running` 跳过；`test_enqueue_creates_run_after_finished_run` 参数化覆盖 `succeeded` / `partial_success` / `failed` 均不阻塞。
- 同步更新 `test_skeleton_actor.py` 与 `test_skeleton_pipeline.py` 的计数字段断言。
- 未执行真实调度触发与生产库验证；上线后可用 `geo_skeleton_analysis_run` 按 `created_at` 核对下一批次是否按项目建 run。

## 2026-10-22 骨架周配置推送新增手动触发接口

### 变更摘要

新增 `POST /api/geo-generate/projects/{project_id}/skeleton-analysis-runs/{run_id}/week-config-push`，按 run 手动补推骨架分析结果到中台。接口固定绕过「同 run 已成功则跳过」的自动幂等，每次调用落新推送记录并同步返回本次记录摘要。推送内容与自动链路一致：run 冻结的 `weekStart`、已落库 guide、已生成的 `analysisReason`；不重算分析、不回填历史、不改自动推送链路。

失败映射：run 不存在或不属于该项目 `40400`；run 非终态或无可推 payload `40946`；中台配置未配齐 `50346`（`data.missing_keys`）；登录或 PUT 失败新增 `50347`（`data` 为推送记录摘要）。

### 影响范围

- [推送服务与编排](../../backend/app/geo_generate/services/skeleton/week_push.py)：`push_week_config_for_run` 新增 `force` 参数并返回本次记录；新增 `push_week_config_manually` 与 `build_push_record_summary`。
- [API 路由](../../backend/app/geo_generate/api/skeleton_analysis.py) 与 [响应 Schema](../../backend/app/geo_generate/schemas/articles.py)。
- [推送主题 SPEC](生成文章工作台/2026-10-17-骨架周配置推送中台/SPEC.md)（D12 / §5.1）、[PLAN](生成文章工作台/2026-10-17-骨架周配置推送中台/PLAN.md) 与 [API 接口文档](API接口文档.md)（§2.28 / §3.8 / §12.4 / 错误码）、[工作台独立 API 文档](生成文章工作台/API接口文档.md)（§2.5b / §4.4 / 附录 A）。
- 无数据库迁移、无新配置项、不改前端；自动推送触发点、幂等行为与推送记录表结构不变。

### 验证方式

- 新增 `backend/tests/geo_generate/skeleton/test_week_push_manual_api.py`：13 项（服务层 8 + API 5），覆盖强制重推、归属校验、状态校验、配置缺失、payload 不可用与上游失败映射、记录落库。
- 推送相关回归（execution / trigger / payload / 人工触发 API）49 passed；skeleton 专项 688 passed / 11 failed。11 条失败文件与本次改动无交集，按既有失败定向复现（详见 PLAN 执行记录）。
- 未执行真实中台推送与真实 LLM 调用；联调需用户显式授权。

## 2026-10-22 标题与正文骨架逻辑一致性（Prompt v21）

### 变更摘要

内部分析先确定正文的时间跨度、目的地范围和内容主轴，再归纳标题。明确要求 `title` 与本次 `sections` 及叶子类型一致：单日正文不得引导多日行程或多日住宿，多日正文不得引导单日游或当日往返；通用标题骨架不写死多日游的具体天数。

标题涉及目的地范围、推荐数量、路线形式或核心体验时，同样不得超出正文。禁止用互斥候选项同时适配单日与多日或备选清单与连续路线；发生冲突时依类型确定正文范围后改写标题，不为标题改变正文任务。输出前自检逐项核对。

### 影响范围

- [骨架合成提示词](../../backend/app/geo_generate/services/skeleton/prompts.py) 与版本标识测试：Prompt v20 → v21。guide_json v7、字段、保存、推送和正文既有约束保持不变；无公共 API、数据库、配置或前端变化。
- 同步[标题主题 SPEC](生成文章工作台/2026-10-22-骨架标题模式独立输出/SPEC.md) 和 [PLAN](生成文章工作台/2026-10-22-骨架标题模式独立输出/PLAN.md)。不回填历史结果。
- 延续本轮脚本试跑，使用本地携程正文快照验证单日游与多日游各一套，独立保存 v21 产物，不写库、不推送中台。

### 验证方式

- 本次为提示词文案修订，复用既有合成、结构、预算与 probe 专项，并对真实输出的 title / sections 成对人工核验，不以结构校验证明语义一致性。
- 5 个专项文件回归：136 passed / 4 failed，60 秒超时；4 条失败与 v20 已记录的既有失败一致，无新增失败。Ruff、`git diff --check` 与局部文档检查通过，CodeGraph 已同步。
- 真实模型 `qwen3.7-plus`：单日游与多日游 2/2 成功，v7 JSON 校验及 Markdown 渲染一致性通过，输出 `.tmp/probe-v21-title/`，成对原文见 `标题正文一致性对照.md`。人工核对：单日正文为一日行程，标题未引入多日承诺；多日标题明确为多日路线，正文按 Day1 至 DayN 展开并安排住宿衔接，未见单日与多日互斥承诺。
- 限制：单日标题仍未直接点明单日，表述较宽泛；仍有槽位堆叠与正文既有问题，不声称整体质量已解决或所有后续输出均无冲突。未生成最终成稿标题、不写库、不推送；因既有专项失败不强行提交。

## 2026-10-22 标题提取区分主导写法与阅读承诺（Prompt v20）

### 变更摘要

标题提取先清理站点前后缀、通用导航标题、SEO 堆叠及无关营销内容，再观察阅读收益、信息关系、吸引方式、句式和语气。选择与正文类型一致的主导写法，说明重要变体的适用条件，避免将多个标题模式拼成一条槽位公式。

`title` 输出可执行写作指导，避免单纯排列名词槽位和斜杠候选项；区分对象数量、行程天数与交通耗时，区分备选清单与连续行程。标题承诺需由正文与事实支持，标题情绪不直接由正文 `emotion` 推导。不增加占位符示例。

### 影响范围

- [合成提示词](../../backend/app/geo_generate/services/skeleton/prompts.py) 与版本标识测试：Prompt v19 → v20；guide_json v7、字段、保存、推送和其余骨架规则保持不变。
- 同步[标题主题 SPEC](生成文章工作台/2026-10-22-骨架标题模式独立输出/SPEC.md) 和 [PLAN](生成文章工作台/2026-10-22-骨架标题模式独立输出/PLAN.md)。无公共 API、数据库、配置或前端变化，不回填历史结果。
- 按用户授权，用现有 `skeleton_pipeline_probe.py --stage C --from-stage-b` 对本地携程快照的多日游、区域盘点、体验评价各试跑一套；独立保存 v20 产物，不写库、不推送中台。

### 验证方式

- 本次为提示词文案修订，复用既有合成、结构与预算专项及真实模型试跑，不新增镜像文案的断言。
- 5 个专项文件（提示词、合成、结构、预算、probe）：136 passed / 4 failed，60 秒超时；4 条失败与 v19 已复现的既有失败一致，无新增失败。Ruff 与 `git diff --check` 通过，CodeGraph 已同步。
- 真实模型 `qwen3.7-plus`：多日游、区域盘点、体验评价各一套，3/3 成功；3 份 JSON 通过 v7 契约校验，Markdown 与服务端渲染一致。输出在 `.tmp/probe-v20-title/`，原始标题对照见其中的 `标题提取试跑对照.md`。候选样本数分别为 26、1、12，实际输入受现有去重、选择和预算控制。
- 效果限制：输出补充了阅读收益，多日游不再强制加入目的地数量；仍保留模糊斜杠候选项与多种吸引方式，区域盘点提出“零踩雷”承诺且只有单篇候选，体验评价仍倾向极致评价。不能据此宣称标题质量问题已解决。未生成最终成稿标题，未验证发布效果；因既有专项失败保留工作区，不强行提交。

## 2026-10-22 骨架标题模式独立输出 title（Prompt v19 / guide_json v7）

### 变更摘要

恢复 Git 历史中曾有的标题模式提炼，新增非空文本字段 `title`，归纳有效样本中可迁移的标题结构与写法。按用户要求，不提供占位符示例，避免限制模型提取方式。

Stage C 继续单阶段合成，新结果使用 Prompt v19 / guide_json v7，标题骨架保存到 `geo_skeleton_article_guide.guide_json.title`。周配置按同名字段传到 `writingSnapshot.platforms[].genres[].structures[].title`，与 `emotion`、`emoji` 同层；`guide_markdown` 和 `writingOutline` 保持正文大纲，不混入标题骨架。

### 影响范围

- [合成提示词](../../backend/app/geo_generate/services/skeleton/prompts.py)、[结构化契约](../../backend/app/geo_generate/services/skeleton/guide_schema.py)、[周配置推送](../../backend/app/geo_generate/services/skeleton/week_push.py)及相关测试。
- run 整体分析和探查脚本接受 v7；历史 v4/v5/v6 继续可用，缺少有效 `title` 时省略该键，历史数据不回填。
- 无数据库结构、公共 API、前端、配置或部署变化，无需迁移。
- 规格与计划：[标题骨架 SPEC](生成文章工作台/2026-10-22-骨架标题模式独立输出/SPEC.md)、[PLAN](生成文章工作台/2026-10-22-骨架标题模式独立输出/PLAN.md)。

### 验证方式

- 先通过失败测试证明旧契约不接受标题、周配置和整体分析会过滤 v7，再验证最小实现后转绿。
- 覆盖标题长文本、引号和换行序列化，缺失与非法标题校验及重试，组合落库，中台同名字段透传，历史版本兼容与正文渲染隔离。
- 新增定向测试先出现 9 项预期失败，最小实现后 18 项全部通过；随后补齐标题缺失的重试和预算耗尽验证。
- 15 个受影响测试文件回归：341 passed / 4 failed（每轮 60 秒超时）。4 条失败已在独立进程加载 Git HEAD 原 prompt 定向复现，均为既有断言：`test_markdown_prompt_includes_bodies_and_skeleton_instructions`、`test_skeleton_synthesize_system_prompt_contrast_vs_list_consistency`、`test_skeleton_synthesize_system_prompt_has_downstream_hard_constraints`、`test_user_prompt_single_spot_and_destination_and_default_constraints`。本次不修改这些断言或旧分类。
- 应用代码 Ruff 通过；所有变更 Python 文件合并检查有 17 项既有问题，对照 Git HEAD 同样为 17 项，新增 0 项。`git diff --check`、Python AST 与局部文档检查通过，CodeGraph 已同步。统一审查未发现本轮新增 P0/P1/P2。
- 未调用真实 LLM，未执行中台真实推送；标题实际提取质量和中台真实接收效果尚未验收。专项仍有既有失败，按仓库约定保留工作区改动，不强行提交。

## 2026-10-20 骨架分析新增表达特征 perspective / emotion / emoji（Prompt v18 / guide_json v6）

### 变更摘要

Stage C 在 `sections`、`buzzwords`、`maxDestinationCount` 之外，新增三项结构化表达特征，随每套骨架输出：

- `perspective`：`first` 第一人称、`second` 第二人称、`third` 客观视角。按有效样本的主要人称选择；样本没有稳定共性时输出 `third`。
- `emotion`：`low` 低、`medium` 中、`high` 高。按有效样本的主要情绪强度选择；样本没有稳定共性时输出 `low`。
- `emoji`：`none` 无、`medium` 中、`many` 多。按有效样本的主要使用密度选择；样本没有稳定模式时输出 `none`。

`SkeletonGuide` 契约从 v5 升级为 v6（`schema_version=6`），三项字段必填并限定枚举。合成提示词从 v17 升级为 v18：新增 emoji 观察项、三项字段的输出规则和输出前自检。`guide_markdown` 仍只渲染 sections 与网感词，不写入这些结构化字段。

### 影响范围

- 代码：[guide_schema.py](../../backend/app/geo_generate/services/skeleton/guide_schema.py)（v6 枚举契约）、[prompts.py](../../backend/app/geo_generate/services/skeleton/prompts.py)（v18 提示词）、[week_push.py](../../backend/app/geo_generate/services/skeleton/week_push.py)（三字段透传）、[run_analysis_input.py](../../backend/app/geo_generate/services/skeleton/run_analysis_input.py)（继续接受 v4/v5/v6 成功 guide）。
- 周配置推送：`structures[]` 新增 `perspective`、`emotion`、`emoji`；v6 guide 透传，历史 v4/v5 guide 缺省时省略对应键。`maxDestinationCount` 对 v5/v6 透传，原 `writingOutline`、`buzzwords`、`wordCountLevel` 不变。
- 数据库：无迁移；历史 guide 不回填；新 guide 的 `prompt_version` 落 `18`。
- 无公共 API、配置、部署或前端变化；未执行真实推送联调。

### 验证方式

- 新增 v6 契约测试：3 × 3 × 3 组合法枚举组合通过；缺失字段、非法枚举值、其他 `schema_version` 均拒绝；JSON Schema 导出三项 enum 与 required。
- 合成与落库测试：`guide_json` 含三项表达特征，`guide_markdown` 不额外渲染这些字段；周推送对 v6 透传三字段，对历史 v5 省略三字段且保留 `maxDestinationCount`，对历史 v4 全部省略。
- 专项 9 个测试文件：193 passed / 4 failed；4 条失败为既有提示词文案断言，与本次改动无关。
- 全量 skeleton 专项：651 passed / 11 failed；其中 7 条（`test_article_types.py` 4 条、`test_skeleton_classification_execution.py` 3 条）已在 HEAD 临时工作树复跑确认同样失败，其余 4 条为上述既有提示词断言。
- Ruff 应用代码检查通过，`git diff --check` 通过。
- 未执行真实 LLM 重合成与中台真实推送；枚举取值效果需在下次骨架 run 或 probe 时人工核验。

## 2026-10-20 骨架目的地计数口径修正为按景区计（Prompt v17）

### 变更摘要

修正 `maxDestinationCount` 的计数口径：目的地按景区计，一个景区算一个目的地，不再按城市或区域计。同一景区内的多个景点或单日站点不分别计数。骨架只围绕单一景区展开时输出 `0`；多个景区时输出允许的最大数量且不小于 `2`。

字段名、`guide_json` v5 契约、持久化与周配置推送映射不变。合成提示词从 v16 升级为 v17（`SKELETON_SYNTHESIZE_PROMPT_VERSION = 17`），同步修改分析步骤、字段规则和输出前自检中的口径描述。

### 影响范围

- 代码：[prompts.py](../../backend/app/geo_generate/services/skeleton/prompts.py)（v17 口径文案）、[guide_schema.py](../../backend/app/geo_generate/services/skeleton/guide_schema.py)（字段说明）。
- 已落库 v5 guide 的 `maxDestinationCount` 不回填、不重算；后续新合成请求按 v17 口径产出。
- 周配置推送继续透传该整数，中台按「景区数量」解释；无数据库结构、公共 API、配置、部署或前端变化。

### 验证方式

- 提示词版本断言更新为 17；专项断言覆盖「按景区计」「单一景区为 0」「同一景区内的多个景点」。
- `test_skeleton_synthesize_prompts.py`、`test_skeleton_guide_schema.py`、`test_skeleton_synthesize.py`：59 passed / 4 failed；4 条为既有提示词文案断言，与本次口径修正无关。
- Ruff 应用代码检查通过，`git diff --check` 通过。
- 未执行真实 LLM 重合成；新口径下的实际产出需在下次骨架 run 或 probe 时人工核验。

## 2026-10-20 骨架分析新增目的地最大数量 maxDestinationCount（Prompt v16 / guide_json v5）

### 变更摘要

Stage C 骨架合成在 `sections`（写作大纲）和 `buzzwords`（网感词）之外，新增结构化字段 `maxDestinationCount`（目的地最大数量），随每套骨架单独输出：

- 骨架只围绕单一目的地展开时输出 `0`。
- 骨架允许跨多个目的地组合时，输出该骨架允许的目的地最大数量，且不小于 `2`。
- 目的地按城市、区域或独立游览地计；同一目的地内的多个景区、景点和单日站点不分别计数。
- 该字段只描述骨架允许的范围，不要求下游写满，也不改变骨架结构。

系统提示词从 v15 升级为 v16（`SKELETON_SYNTHESIZE_PROMPT_VERSION = 16`）：新增「判断目的地范围」分析步骤、字段规则、输出前自检和 JSON 输出格式约束。`SkeletonGuide` 契约从 v4 升级为 v5，`schema_version` 固定 `5`，新字段必填且不允许负数。服务端渲染 `guide_markdown` 仍只包含 sections 与网感词，不写入该字段。

### 影响范围

- 代码：[guide_schema.py](../../backend/app/geo_generate/services/skeleton/guide_schema.py)（v5 契约与字段）、[prompts.py](../../backend/app/geo_generate/services/skeleton/prompts.py)（v16 提示词）、[week_push.py](../../backend/app/geo_generate/services/skeleton/week_push.py)（v5 guide 透传字段）、[run_analysis_input.py](../../backend/app/geo_generate/services/skeleton/run_analysis_input.py)（继续接受 v4/v5 成功 guide）。
- 周配置推送：`structures[]` 新增 `maxDestinationCount`；历史 v4 guide 缺该字段时省略该键，不补 `0`。原 `writingOutline`、`buzzwords`、`wordCountLevel` 不变。
- 数据库：无迁移；`guide_json` 为 JSON 列，历史 v4 行不回填；新 guide 的 `prompt_version` 落 `16`。
- 无公共 API、配置、部署或前端变化；未执行真实推送联调。

### 验证方式

- 新增 v5 契约测试：0 / 3 合法，缺失字段、负数、其他 `schema_version` 拒绝；JSON Schema 导出包含必填 `maxDestinationCount` 且 `minimum=0`。
- 合成与落库测试：`guide_json` 含 `maxDestinationCount`，`guide_markdown` 不额外渲染该字段；周推送对 v5 透传该值，对历史 v4 省略该键。
- 专项 9 个测试文件：153 passed / 4 failed；4 条失败为既有提示词文案断言（`test_markdown_prompt_includes_bodies_and_skeleton_instructions`、`..._contrast_vs_list_consistency`、`..._has_downstream_hard_constraints`、`test_user_prompt_single_spot_and_destination_and_default_constraints`），与本次改动无关。
- 全量 skeleton 专项：611 passed / 11 failed；其中 7 条（`test_article_types.py` 4 条、`test_skeleton_classification_execution.py` 3 条）已在 HEAD 临时工作树复跑确认同样失败，其余 4 条为上述既有提示词断言。
- Ruff 检查本次修改的应用代码无新增问题；变更文件集合中的 17 条既有问题（未使用导入、脚本 E402）与本次无关，未一并修改。`git diff --check` 通过。
- 未执行真实 LLM 重合成与中台真实推送（外部调用需单独授权）；字段效果需在下次骨架 run 或 probe 重合成时人工核验。

## 2026-10-20 骨架提取补充语气人称与句法观察（Prompt v15）

### 变更摘要

在 v14 的表达观察基础上，明确分析人称视角、口语与正式程度、情绪强度，以及长短句、设问、反问、祈使、强调句和标点的组织方式。句法只作定性观察，不编造比例或频次。仅将有样本支持、可迁移的规律融入对应章节要点，无稳定共性时省略；不强制统一人称、句式、标点或使用频率，不复刻作者身份与口头禅。

### 影响范围

- 代码：[骨架合成提示词](../../backend/app/geo_generate/services/skeleton/prompts.py) 与既有版本标识测试，提示词版本从 14 升为 15。
- 新执行的 Stage C 合成请求生效；保持单阶段调用和 v4 `sections + buzzwords` 契约。无公共 API、数据库结构、配置或前端变化。
- 使用现有 `skeleton_pipeline_probe.py --stage C --from-stage-b` 复用最近使用的携程移动站正文快照，重生成全部 7 套骨架到独立 v15 目录；不回填数据库，不推送中台，不覆盖旧产物。

### 验证方式

- 修改前专项基线为 61 passed / 4 failed；失败与 v14 条目记录一致。本次仅调整提示词文案，不新增镜像文案的断言，以既有合成、结构与预算回归及真实重生成检查验证。
- 修改后相同 4 个专项文件仍为 61 passed / 4 failed（60 秒超时），失败用例与修改前一致，无新增失败；Ruff、`git diff --check`、本条目标题与 UTF-8 / 局部引用检查通过，CodeGraph 已同步。按验证失败不强行提交的约定保留工作区改动。
- 真实重生成：现有脚本复用 `.tmp/stage_b`，模型 `qwen3.7-plus`，7/7 组合成功，输出 `.tmp/probe-v15-all/`；7 份 JSON 通过 `SkeletonGuide` v4 校验，7 份 Markdown 与服务端渲染结果一致，文件集合与 v14 的 7 套一致。汇总见 `.tmp/probe-v15-all/全部骨架.md`，旧产物保留。
- 内容检查限制：主题攻略仍出现具体举例，多套攻略仍包含固定避坑栏目，单景区攻略出现预算要求和演出时间表式规划，与现有约束存在冲突。体验评价保留个人视角、主题攻略保留感性表达，但本轮未见明确归纳的句法与标点规律，不能宣称新增两个维度已充分提取。结果仅供人工复核，不写数据库、不推送中台；本次不验证发布后的 AI 引用效果。

## 2026-10-20 骨架提取细化表达观察与要点编写（Prompt v14）

### 变更摘要

骨架合成提示词从 v13 升级为 v14。按实际输入数量分析样本，删除“约 30 篇”的预设；在既有结构归纳中细化开头、节内展开、信息衔接、阅读节奏、语气修辞和结尾的观察维度。这些维度仅供内部分析，不要求逐项输出。

每节要点围绕读者任务说明信息选择、组织顺序与表达重点。类型和业务硬约束、样本表达偏好、条件性写法分别使用明确要求、建议和适用条件，避免将作者习惯或稀疏样本泛化为通用规范。新增空泛要点、机械句式、跨对象迁移与事实补造自检；表达方法融入对应章节，不新增风格分析等正文主章节。

### 影响范围

- 代码：[骨架合成提示词](../../backend/app/geo_generate/services/skeleton/prompts.py) 与既有版本标识测试。单阶段调用、v4 `sections + buzzwords` 输出契约、主题定位、网感词及事实边界规则沿用现有实现。
- 生效范围：升级后执行的新合成请求；已落库骨架不回填。run 级整体分析、分类、抓取与下游文章生成逻辑不变。
- 无公共 API、数据库结构、配置、部署或前端变化。

### 验证方式

- 本次为提示词文案调整，采用既有合成、输出结构和上下文预算回归，并人工核对批准文本、硬约束与输出协议；不以提示词字符串断言代替模型效果验证。
- 修改前专项基线为 61 passed / 4 failed。既有失败涉及反差旧措辞、下游约束旧措辞、已停用的 `guide_single_spot` 类型和“精炼”旧措辞；本次不修改这些断言或分类定义。
- 修改后对 `test_skeleton_synthesize_prompts.py`、`test_skeleton_synthesize.py`、`test_skeleton_guide_schema.py`、`test_skeleton_context_budget.py` 执行相同专项（60 秒超时），仍为 61 passed / 4 failed，另有 1 条既有依赖弃用警告，无新增失败。既有失败用例为 `test_skeleton_synthesize_system_prompt_contrast_vs_list_consistency`、`test_skeleton_synthesize_system_prompt_has_downstream_hard_constraints`、`test_user_prompt_single_spot_and_destination_and_default_constraints`、`test_markdown_prompt_includes_bodies_and_skeleton_instructions`。
- Ruff 与 `git diff --check` 通过；静态对照确认骨架编写原则、禁示例规则、特殊内容、主题定位、网感词、叶子硬约束、用户提示词和 run 级整体分析未变。system 提示词由 4167 增至 4911 字符。新增文档引用与 UTF-8 检查通过，CodeGraph 已同步。
- 未执行真实 LLM 对照，不声称成稿质量已改善。专项仍有既有失败，按验证失败不强行提交的约定保留工作区改动。

## 2026-10-20 骨架分析改为每周日 22:00，weekStart 按触发类型取值

### 变更摘要

骨架分析平台调度从每周一 07:00 改为每周日 22:00（Asia/Shanghai）。稳定 code `skeleton_analysis.daily` 与显示名「骨架分析（每周）」保留不变。

Scheduler 将计划触发时刻传给批次 Actor，避免 Worker 排队跨午夜后丢失“周日自动触发”语义。run 创建时冻结 `params.week_start`：仅周日自动触发取次日周一；手动触发及非周日自动触发取所在周周一。后续分析跨午夜、延迟补推或重试均使用冻结值，不再按推送时刻重算。

### 影响范围

- 代码：`backend/app/scheduler/platform_schedules.py`（默认 cron）；`backend/app/scheduler/handlers/geo_generate.py` 与 `backend/app/worker/actors/skeleton_analysis.py`（传递并使用计划触发时刻）；`backend/app/geo_generate/services/skeleton/pipeline.py`（增加触发类型并冻结 `week_start`）；`backend/app/geo_generate/services/skeleton/week_push.py`（优先读取冻结值，历史 run 回退创建时刻所在周周一）。
- 数据库：新增 `geo_generate_0014` 数据迁移，更新存量 `skeleton_analysis.daily` 平台行的 `cron_expr` 为 `0 22 * * sun`；Scheduler 下一轮同步重算 `next_run_at`。无表结构变化。
- 文档：README、`.env.example`、本文件及骨架周配置推送主题 SPEC / PLAN 同步。
- 无公共 API 变化；`GEO_GENERATE_SKELETON_SCHEDULE_INTERVAL_DAYS` 仍应保持 7 天。

### 验证方式

- Red-Green TDD：新增周日自动触发、手动周日、自动非周日与手动周一的冻结值测试；新增延迟补推仍使用冻结 `weekStart` 的测试。
- 迁移测试：SQLite 在线执行升级与回滚，确认只更新未删除的平台行，其他来源行和软删行不变。
- 专项回归：skeleton pipeline / batch / week_push、平台调度迁移及 Alembic 单一 head 测试。

## 2026-10-19 周配置推送 projectId 改为取 run 的本平台项目 ID

### 变更摘要

周配置推送中台的 PUT 路径参数 `projectId` 改取 run 的 `SkeletonAnalysisRun.project_id`（本平台监测项目 ID），不再读取配置项 `GEO_GENERATE_COPYWRITING_PROJECT_ID`，该配置项已删除。

背景：生产环境推送发出 `projectId=1`，中台返回 `code=500 GEO项目未绑定当前租户的有效景区`。该 `1` 只是配置默认值——线上从未显式配置该项，而中台按本平台项目编号建立对应 GEO 项目。取 run 的 `project_id` 可消除配置与 run 不一致导致推错项目的风险。

同时修正 run 不存在时的行为：`push_week_config_for_run` 现在先加载 run，缺失时记日志后直接返回，不落推送记录（此前会绕过取不到项目 ID 的问题，落一条无意义的跳过记录）。

### 影响范围

- 代码：`backend/app/geo_generate/services/skeleton/week_push.py`（`push_week_config_for_run` 与 `_record_skip` 的 projectId 来源）、`backend/app/geo_generate/models.py`（`SkeletonWeekConfigPush.project_id` 注释）、`backend/app/core/config.py`（删除 `GEO_GENERATE_COPYWRITING_PROJECT_ID`）。
- 联调脚本：`backend/scripts/geo_generate/push_week_config_to_copywriting.py` 的 `--force` 分支与配置状态输出改用 `run.project_id`；未传 `--run-id` / `--project-id` 时取全局最新终态 run。
- 配置：`GEO_GENERATE_COPYWRITING_*` 由 8 项减为 7 项；`.env.example` 同步删除。线上残留该键会被 Settings 的 `extra="ignore"` 忽略，不影响启动。
- 数据库：零迁移。`geo_skeleton_week_config_push.project_id` 保持 `INTEGER`，仅语义改为本平台项目 ID。
- 无公共 API 变化。

### 验证方式

- Red-Green TDD：`test_week_push_execution.py` 用 `project_id=200` 造 run，断言 `client.calls[0]["project_id"] == 200` 与推送记录 `project_id == 200`；新增 run 不存在不落记录用例。修改前 4 例失败，修改后 10 例通过。
- 配置测试：`test_config.py` 删除该键的默认值与正数校验参数，`.env.example` 键集合测试同步。
- 待线上验证：部署后重跑推送，PUT 路径应为 `.../projects/{run.project_id}/weeks`。

## 2026-10-19 周配置推送跳过与失败保留完整原始信息

### 变更摘要

周配置推送的可追溯性补齐三项：

- 跳过分支不再只打一行日志。凭据未配齐与无可用 payload 时各落一行 `failed` 推送记录，`error_message` 以 `skipped:` 前缀写明原因；凭据未配齐额外列出缺失的配置键名，无可用 payload 额外记录 run 状态、`run_analysis_version` 与理由是否已生成。
- 已成功推送的幂等跳过只记日志，不新增记录；日志带出原成功记录的 `id`、HTTP 状态、业务码与上游 msg。
- 业务失败保留完整响应。`CopywritingPushError` 新增 `response_body`；HTTP 非 2xx、非 JSON、业务码非 200 与登录缺 token 四类失败都携带脱敏后的响应原文。推送记录 `error_message` 写入完整异常摘要与 `upstream_response`，`response_summary` 写入不截断的上游 msg。日志同步输出完整原文。

同 run 最近一条 `failed` 记录的 `error_message` 完全相同时不再重复落行，避免多路径收尾反复触发刷表。

### 影响范围

- 代码：`backend/app/geo_generate/services/skeleton/week_push.py`（跳过落库、完整响应落库、幂等查询复用）、`backend/app/geo_generate/services/skeleton/copywriting_client.py`（`response_body`、`missing_copywriting_config_keys`）。
- 测试：`test_week_push_execution.py`、`test_copywriting_client.py`。
- 数据库：零迁移。跳过记录复用 `status='failed'` 与既有 `error_message` / `request_payload` 列。副作用是 `failed` 记录不再等同于「真实推送失败」，需按 `error_message` 是否以 `skipped:` 开头区分。
- 无配置变化、无公共 API 变化、无表结构变化。

### 验证方式

- Red-Green TDD：新增跳过与原始信息用例在修改前失败（跳过分支无记录、响应被截断、缺键名不可见），修改后通过。
- 专项回归：`test_copywriting_client.py`、`test_week_push_execution.py`、`test_week_push_payload.py`、`test_week_push_trigger.py`、`test_run_analysis_execution.py` 共 55 passed。
- Ruff 对改动文件无新增问题。
- 未验证：中台失败响应超长文本的真实落库体积；本次改动前已发生的 `failed` 记录无法回溯补全。

## 2026-10-19 骨架分析改为每周一 07:00 调度

### 变更摘要

骨架分析的平台调度行从每日 03:00 改为每周一 07:00（Asia/Shanghai）。显示名同步改为「骨架分析（每周）」；稳定 code `skeleton_analysis.daily` 保留不变。

项目级触发间隔建议同步改为 7 天。该配置同时决定数据窗口，因此每次分析取最近 7 天引用。若环境仍显式配置 30 天，周扫描仍会被间隔判定拦住。

间隔判定增加 10 分钟边界容差。周级调度在整点触发，run 创建时刻会比计划时刻晚数秒；没有容差时，上周同一时刻的 run 会被判为「间隔内」，导致隔周跳过。

### 影响范围

- 代码：`backend/app/scheduler/platform_schedules.py`（默认 cron 与显示名）、`backend/app/geo_generate/services/skeleton/pipeline.py`（近期 run 判定容差）。
- 测试：`backend/tests/scheduler/test_platform_schedule_migration.py`、`backend/tests/geo_generate/skeleton/test_skeleton_batch.py`。
- 配置：`GEO_GENERATE_SKELETON_SCHEDULE_INTERVAL_DAYS` 应设为 7；Nacos 显式配置优先于 `.env`，改后需重启 `worker-geo-generate`。
- 数据库：代码默认只影响新环境初始化；存量 `geo_schedule` 平台行需单独更新 `cron_expr` / `name`，Scheduler 下一轮同步会重算 `next_run_at`。
- 无 API 变化、无数据库迁移；「窗口 = 间隔」语义不变。

### 验证方式

- Red-Green TDD：新增周级边界用例在修改前失败（上周同刻 run 被误判为近期）；修改后 `test_skeleton_batch.py` 11 passed。
- `test_platform_schedule_migration.py` 17 passed，默认 cron 断言已同步为 `0 7 * * mon`。
- 测试库核对：`skeleton_analysis.daily` 行为 `cron_expr=0 7 * * mon`、`timezone=Asia/Shanghai`、`next_run_at=2026-10-26 07:00 +08:00`。
- 未验证：Scheduler 与 Worker 重启后的真实定时触发；Nacos 配置与部署环境需按上述影响范围同步。

## 2026-10-19 周配置推送按中台真实契约收敛请求字段（真实联调）

### 变更摘要

骨架周配置推送的请求体按中台真实契约收敛为三个顶层字段：`weekStart`、`writingSnapshot`、`analysisReason`。

- 删除 `generationConfigs`（含 `customerSegmentId`）。2026-10-17 的「客群 ID 必填」结论被真实联调推翻：中台对多余顶层字段直接 400，返回「请求参数格式错误：周配置仅支持weekStart、writingSnapshot和analysisReason，请移除其他字段」。
- run 级整体分析理由 `analysisReason` 从 `writingSnapshot.analysisReason` 上移到请求体顶层；历史 run 仍不带该键。
- `weekStart`、`platforms` / `genres` / `structures` 映射与 `wordCountLevel` 不变。

### 影响范围

- 代码：`backend/app/geo_generate/services/skeleton/week_push.py`（`build_week_config_payload` 的顶层字段集合）。
- 测试：`test_week_push_payload.py` 改为断言顶层字段集合；`test_run_analysis_execution.py` 端到端断言顶层理由。
- 文档：本文件与《2026-10-19-骨架运行整体分析理由》SPEC §9 / §10、《2026-10-17-骨架周配置推送中台》SPEC D3 / D7 / §4 / §9 同步。
- 无新配置、无迁移、无公共 API 变化。

### 验证方式

- 真实中台联调（用户显式授权，2026-10-19）：用 run 41 真实数据构建可推送数据集（14 套 v4 骨架、3 域名、468 字符 run 级理由），走生产 `build_week_config_payload` + `CopywritingClient` 一次登录 + 一次 PUT：
  - 首次按旧字段形态发送 → HTTP 200 / code=400（中台指出多余字段）。
  - 收敛字段后重发 → HTTP 200 / code=200 / msg=`操作成功`，推送记录落 `succeeded`。
- 回归：`test_week_push_payload.py` 11 passed；`test_week_push_execution.py` + `test_week_push_trigger.py` 13 passed；`test_run_analysis_execution.py` 19 passed。
- 未验证：理由长度上限、理由内来源链接、历史 run 缺该字段时的中台行为。

## 2026-10-19 整体分析理由精简输入（Prompt v3）

### 变更摘要

整体分析保留全部成功骨架、大纲原文、网感词、分类定义和覆盖统计。每组按冻结顺序只提供一篇精简证据：标题、一个公共 URL、引用次数、首段引文前 150 字符、正文摘录前 500 字符。不再用剩余预算补齐所有证据。

### 影响范围

- 模型输入使用紧凑 JSON 和 E1 / E2 短号关联，去掉内部 ID、hash、重复链接、原文位置和平台引用明细。完整证据仍保存在 guide，所选原始证据及审计信息保留在 task 快照。
- 默认 system+user 预算从 120000 降为 30000 字符，同步配置、run 创建、执行回退和 probe 默认值；既有显式配置与 run 冻结预算不覆盖。必需内容放不下时仍明确失败，不删骨架、不拆为多次汇总。
- 预算拟合与实际调用共用同一业务投影和渲染。旧全量快照恢复时也精简发送，原快照和已保存理由不重写；新建最终快照记录实际 Prompt v3。
- 输入区分冻结证据总数与实际提供数，并明确抽样、摘录及长度限制。输出仍由模型自由组织 Markdown；run 级存储、中台映射和组合合成 Prompt 不变。

### 验证方式

- Red-Green TDD 覆盖每组固定一篇、完整骨架保留、证据关联、内部字段剔除、原文裁剪、冻结总数保留、旧大快照和预算精确边界。六个专项文件 77 passed，含两条既有依赖弃用警告。
- 离线重放现有 v1～v5 输入：system+user 均由 118997 降为 25446 字符，减少约 78.6%；14 套骨架与网感词完整，实际提供 14 篇精简证据。仅验证输入体积与完整性，不代表已验证模型效果。
- 加入配置与推送回归后，十文件共 276 passed，含两条既有依赖弃用警告。独立审查未发现本轮实质问题；Python AST、文档局部检查、`git diff --check` 和 CodeGraph 同步通过。Ruff 无新增问题（修改前 16 条，当前 15 条既有问题）。
- 补入当前全部分类定义后，离线输入 26352 字符，仍在默认预算内。未调用真实模型、中台或数据库。

## 2026-10-19 整体分析理由放开表达结构（Prompt v2）

### 变更摘要

run 级整体分析理由由固定四个三级标题、固定顺序和 400～600 字目标，改为模型根据实际骨架与证据自主选择分析角度、标题、段落和顺序。要求结论有依据、内容简短完整、重要限制清楚；JSON `analysis_reason` 字段及事实约束保持不变。

### 影响范围

- `services/skeleton/prompts.py` 的 `SKELETON_RUN_ANALYSIS_PROMPT_VERSION` 由 1 升至 2，只调整 run 级 system Prompt；组合合成 Prompt、整体输入、预算、存储和中台映射不变。
- 同步本主题 SPEC / PLAN 与相关测试。取消固定四段和字数的测试断言；调用与解析回归使用自由组织的 Markdown。已保存理由不重写。

### 验证方式

- 提示词文案调整，沿用输入渲染、结构化解析、重试和执行链路回归，不通过关键词断言模拟模型语义效果。`test_run_analysis_prompts.py`、`test_run_analysis.py`、`test_run_analysis_input.py`、`test_run_analysis_execution.py` 共 57 passed，含两条既有依赖弃用警告。
- 未调用真实模型或中台。整体输入体积另做离线诊断，本条不表示已实现输入压缩。

## 2026-10-19 骨架运行整体分析理由（run 级 analysisReason）

### 变更摘要

新版骨架 run（创建时冻结 `params.run_analysis_version=1`）在全部组合结束后，由一次独立的无工具 LLM 整体分析生成唯一一份 Markdown 理由（`analysis_reason`），概括本轮内容观察、骨架选择依据、写作策略与适用边界；并随中台周快照以请求体顶层 `analysisReason` 透传（2026-10-19 真实联调确认字段位置，见上方条目）。

- **生成时机**：父 run 终态（`succeeded` / `partial_success` 且有成功骨架）与唯一 `run_analysis` task 同事务落库；组合成功时从实际输入 URL 冻结原始证据（`guide.analysis_evidence`，含正文摘录、标题、引用元数据）供整体分析读取，不依赖可变正文缓存。
- **输入与预算**：整体输入 = run 范围与窗口、覆盖统计（含失败分布）、全部成功 v4 骨架、按组轮询抽样的冻结证据；`GEO_GENERATE_SKELETON_RUN_ANALYSIS_MAX_PROMPT_CHARS`（默认 120000 字符，run 创建时快照）超预算明确失败，不静默丢组。
- **任务化**：`SkeletonTask` 新增 `kind=run_analysis`（每 run 唯一部分唯一索引），复用 skeleton_task 队列、分发、lease 与 fencing；LLM 调用、broker send、中台 HTTP 均在数据库事务外；理由已保存后恢复零 LLM 直接收尾推送。
- **失败隔离**：汇总失败只影响 `run_analysis` task（理由保持 NULL、不推送新版周快照）；父 run 终态、combo 计数、既有骨架均不变。历史 run 不回填、不新增模型请求、推送行为不变。
- **推送**：新版 run 收尾钩子不再立即推送（等理由）；理由就绪后由 `run_analysis` task 完成一次携带理由的推送；中台未配置时理由照常生成。历史 run 旧 payload 形态不变。

### 影响范围

- 代码：`models.py`（`run.analysis_reason`、`guide.analysis_evidence`、`run_analysis` kind 与唯一索引）、`repositories/skeleton.py`（finalize 同事务建汇总任务）、`repositories/skeleton_tasks.py`（run_analysis 认领/快照/fencing）、`services/skeleton/` 新增 `run_analysis_input.py`、`run_analysis.py`、`run_analysis_execution.py`（`prompts.py` 新增 run 级 Prompt v1）、`combo_execution.py`（证据冻结透传）、`dispatch.py` / `reconciliation.py` / `week_push.py`、`worker/actors/skeleton_analysis.py`（新 Actor）、`core/config.py`（新配置）与 `core/llm_failure_log.py`（新失败来源）。
- 配置：`GEO_GENERATE_SKELETON_RUN_ANALYSIS_MAX_PROMPT_CHARS=120000`（正整数）；`.env.example` 同步。
- 数据库：迁移 `geo_generate_0013`（down `geo_generate_0012`）——两列可空新增、`geo_skeleton_task` 两个 check 扩展与部分唯一索引；不回填。
- 中台契约：`analysisReason` 已确认位于请求体顶层（2026-10-19 联调）；字段长度 / 链接 / 旧版缺字段行为仍未验证。请求体同时不再发送 `generationConfigs`。
- 不新增查询 / 补跑 API，不改前端，不把理由注入文章生成。

### 验证方式

- TDD 先红后绿：新增 `test_run_analysis_input.py`（21）、`test_run_analysis.py`（7）、`test_run_analysis_prompts.py`（8）、`test_run_analysis_execution.py`（19）专项 + 任务 1 模型 / 仓储 / pipeline / 迁移基线 13 例；骨架全目录回归 590+ 通过，失败仅剩 11 个与本次无关的既有基线失败（article_types / classification_execution / synthesize，HEAD 基线 worktree 复现确认）。
- 迁移：`alembic heads` 单头 `geo_generate_0013`；`upgrade geo_generate_0012:geo_generate_0013 --sql` 人工核对 DDL。
- 端到端：partial_success 场景「多组合 → 唯一整体任务 → 一次 LLM → 理由落库 → 一次携带理由的推送」，覆盖推送失败保留理由、中台未配置照常生成、理由保存后零 LLM 恢复、迟到 attempt 隔离、lease 耗尽只影响汇总 task。
- 待联调（需中台确认字段位置与真实凭据）：真实模型效果评估与中台 PUT 验证。

## 2026-10-19 骨架周配置推送 weekStart 改为当周周一

### 变更摘要

骨架分析收尾后推送中台周配置的 `weekStart` 字段，从「触发当天日期」改为「触发当周的周一日期」（`YYYY-MM-DD`）。周口径与优化分析对齐：Asia/Shanghai 自然周、周一为一周之始（周日晚触发仍归上周一，周一凌晨触发即新一周）。落库字段 `geo_skeleton_week_config_push.week_start` 同步改为当周周一，与 payload 保持一致。

### 影响范围

- 代码：`backend/app/geo_generate/services/skeleton/week_push.py`（新增 `_week_start_date`，payload `weekStart` 与落库 `week_start` 两处统一取用）；`backend/app/geo_generate/models.py` 仅注释同步，无结构变化。
- 对中台契约无字段增删，仅取值口径变化；无新配置、无迁移、无前端改动。

### 验证方式

- TDD 先红后绿：新增「周六 / 周日晚 / 周一凌晨三边界取周一」专项测试并调整既有断言（2026-10-17 周六触发 → `2026-10-12`）；week_push 相关 3 个测试文件 24 用例全部通过。

## 2026-10-17 骨架周配置自动推送中台（文案生成系统）

### 变更摘要

骨架分析 run 收尾（`try_finalize_run` 转为 `succeeded` / `partial_success`）且事务提交后，自动把本轮骨架产出组装为周写作配置并推送到中台（文案生成系统）：加密登录拿 token → `PUT /copywriting/internal/geoGeneration/projects/{projectId}/weeks`。`failed` 的 run 不推；中台凭据未配置时整体跳过（功能默认关闭）。

- **推送内容**：`platforms[].domain` = 信源白名单 6 域名（按白名单序）；`genres` = 一级大类、`structures` = 二级分类（无二级的一级用一级自身充当 structure，同名同描述）；`writingOutline` = `guide_json` v4 `sections` 原文、`buzzwords` = 网感词以「、」拼接（空列表传空串）、`wordCountLevel` 固定 5；`weekStart` = 触发当天（Asia/Shanghai 自然日，2026-10-19 起改为当周周一）；~~`generationConfigs` 只含 `customerSegmentId: [""]`~~（2026-10-19 真实联调后已整块移除，中台只接受三个顶层字段，见上方条目）。仅 `status='succeeded'` 且 `schema_version=4` 的 guide 参与组装；某域名无可推数据时不进 `platforms`。
- **可追溯**：新表 `geo_skeleton_week_config_push`，一次推送尝试一行（含登录失败），存实际发出的完整 payload、HTTP 状态、业务码、脱敏响应摘要 / 错误。失败路径同样落上游 msg（`response_summary`，对账事实源，不只进日志）。幂等：同 run 已有 `succeeded` 记录则跳过；`failed` 记录不阻断后续路径重试（reconciliation 兜底即天然重试）。
- **失败隔离**：推送全程异常自吞，不影响 run 终态与调用方返回值；客户端无重试、无 token 缓存（一次尝试 = 一次登录 + 一次 PUT）。
- **登录加密**：与监测侧 OSS 网关同源，直接复用 `app/core/oss_login_crypto`，零新加密代码；`encrypt-key` 请求头（OpenAPI 未写、以中台加密脚本为真实契约）。

### 影响范围

- 代码：`backend/app/geo_generate/services/skeleton/copywriting_client.py`（新，中台客户端）、`week_push.py`（新，payload 组装 + 推送编排 + 落库）、`combo_execution.py` / `classification_execution.py` / `reconciliation.py`（6 个 `try_finalize_run` 调用点接线：接住终态，`db.commit()` 后触发钩子；`_apply_failure_rows` 返回值由 `bool` 改为终态 `str | None`）、`backend/app/core/config.py`（新配置）。
- 配置：`GEO_GENERATE_COPYWRITING_*` 8 项（`BASE_URL` / `CLIENT_ID` / `USERNAME` / `PASSWORD` / `RSA_PUBLIC_KEY` / `TENANT_ID=000000` / `PROJECT_ID=1` / `TIMEOUT_SECONDS=30`）；前 5 项任一为空 = 功能关闭。`.env.example` 同步占位；真实凭据由中台方提供，只进 `.env` / Nacos。
- 数据库：迁移 `geo_generate_0012`（down `geo_generate_0011`）新建 `geo_skeleton_week_config_push`，仅建表无回填。
- 分类体系适配：组装按 `article_types.py` 常量树数据驱动，树怎么改推送自动跟随（当前工作树分类收敛中的增删不影响本功能映射逻辑）。
- 不修改监测侧 `OSSClient` 与报告上传链路；不做重试队列、补推 API、推送记录查询 API；不改前端。

### 验证方式

- TDD 先红后绿，新增 5 个测试文件 34 用例全绿：`test_week_config_push_model.py`（表结构 / ck / 无外键）、`test_copywriting_client.py`（MockTransport 登录头与密文体、code 判定、工厂未配齐返回 None）、`test_week_push_payload.py`（映射 / 排序 / 一级兜底 / v3 跳过 / 零数据域名剔除）、`test_week_push_execution.py`（成功与失败落库、幂等、failed 不阻断、全异常自吞）、`test_week_push_trigger.py`（combo 成功路径触发、失败路径不触发、reconciliation 兜底触发）。
- 迁移：`alembic heads` 单头 `geo_generate_0012`；`upgrade geo_generate_0011:geo_generate_0012 --sql` 人工核对 DDL（JSONB / ck / 索引 / 审计字段）。
- 待联调（需中台凭据）：真实环境跑通登录 + PUT，验证 PUT 成功响应契约（推定 HTTP 2xx 且 `code==200`）。

## 2026-10-17 骨架抓取修复：头条移动 UA 分流与引文命中救援

### 变更摘要

修复头条信源在骨架 Stage B「全部 URL 抓取失败 → 零分类 → 零 combo」的问题（run 38 实测：m.toutiao.com 6 条 URL 全部 `quoted_not_matched`、zhuanlan.zhihu.com 85 条全部 `playwright_http_error`）。两处修复 + 一项不可修结论：

- **根因一（UA 分流缺失）**：`m.toutiao.com` 不在移动 UA 分流名单（原仅 ctrip/trip），桌面 UA 被 302 跳 `www.toutiao.com` PC 端 JS 空壳（「您需要允许该网站执行 JavaScript」，21 字符非空文本）→ 引文闸门 0 命中 → `quoted_not_matched` 直接失败，Playwright 回退不触发。修复：`DEFAULT_MOBILE_UA_DOMAIN_SUFFIXES` 增加 `toutiao.com`，移动 UA 直取 m 站 SSR 全文（run38 全部 5 条 URL 实测 200，含微头条 `/w/`）。
- **根因二（候选选错）**：即使拿到 SSR 全文，正文候选评分也会让约 118 字的结构化短片段（og:description 类，+80 结构化加分）压过含 3 处引文命中的千字 DOM 正文候选，闸门必然失败。修复：`body_extract._select_best_index` 新增**引文命中救援**——评分最优候选零命中而存在命中候选时，改选（命中数, 评分）最高者；仅在本来会因未命中失败的路径上改变选择，不影响已命中结果的既有排序；置于社交帖救援块之前，保留社交帖 JSON 对 DOM 噪声的最终权威。
- **知乎结论（不修，接受降级）**：`zhuanlan.zhihu.com` 实测 httpx 任意 UA 均 403（风控码 40362）；headless Playwright 默认 UA 403；加固对抗（真实 Chrome UA + `disable-blink-features=AutomationControlled` + 移除 `navigator.webdriver` + locale/viewport）仍 403 落「安全验证-知乎」登录墙；内容 API `v4/articles` 403（需签名参数）。代码层无解，知乎信源继续按抓取失败降级（不出骨架）；如需突破须登录 Cookie 或代理池基础设施专项。

### 影响范围

- 代码：`backend/app/geo_generate/clients/fetch_tool.py`（移动 UA 分流常量）、`backend/app/geo_generate/clients/body_extract.py`（候选选择救援）。
- 测试：`test_skeleton_classification_fetch.py`（头条域名移动 UA 断言）、`test_skeleton_body_extract.py`（救援正反用例 4 条）。
- 无新配置、无迁移；对既有信源（trip/ctrip 等）零影响——救援仅在原失败路径激活，主路径成功页面的选择结果不变。

### 验证方式

- TDD 先红后绿：修复前 3 红（2 救援 + 1 UA 分流），修复后 `test_skeleton_body_extract.py` + `test_skeleton_classification_fetch.py` + `test_tiered_fetch_tool.py` 共 62 passed。
- `pytest tests/geo_generate`：1191 passed / 1 failed（`test_article_generation_prompt` 既有基线失败，与本次无关）。
- run38 真实 URL 端到端离线冒烟（`fetch_contents` 生产链路、真实网络）：5 条头条 URL 5/5 成功且全部走 httpx 主路径（零 Playwright 渲染开销），知乎 URL 按预期干净降级（`http_error/playwright_http_error`）。

## 2026-10-16 骨架分析信源选择改为固定白名单 × 非目标导向引用

### 变更摘要

骨架分析 Stage A（信源选择）从「窗口内全量域名按引用数取 Top N（默认 20）」改为两条硬口径：

- **固定信源域名白名单全取**：默认 6 个业务信源平台（`tw.trip.com`、`m.toutiao.com`、`m.dianping.com`、`iesdouyin.com`、`m.ctrip.com`、`zhuanlan.zhihu.com`），由新配置 `GEO_GENERATE_SKELETON_SOURCE_DOMAIN_WHITELIST` 控制（逗号分隔，条目按 `normalize_domain` 归一化去重，输出保持白名单顺序）；不做 Top N 排序截断，窗口内无引用的白名单域名自然缺席；**白名单清空 = 本次 run 选不到信源（零信源成功结束）**。
- **只统计非目标导向问题的引用**：每个信源的引用计数与 URL 明细仅统计 `Observation.contains_brand=false`（冻结列，自然/非品牌导向问题）的引用，与指标引擎「排除品牌导向问题」同口径——品牌导向问题的引用天然偏向品牌自有内容，不作为骨架归纳素材。

配套调整：`GEO_GENERATE_SKELETON_TOP_SOURCES` 配置删除（Settings `extra=ignore` 兼容存量 Nacos 键，无需清理）；run 行 `top_n` 列保留（无迁移），语义改为「候选信源数 = 白名单长度」；白名单快照进 `run.params["source_domain_whitelist"]`（创建时冻结），改造前创建的存量 pending run 缺该键时回退读当前配置；监测域共用只读 API `iter_source_citation_url_facts` 新增可选 `contains_brand` 过滤参数（默认 `None` 不影响现有调用方，SQL 层过滤命中现有部分索引）。

### 影响范围

- 代码：`backend/app/geo_monitoring/services/source_analysis.py`（`contains_brand` 过滤参数）、`backend/app/geo_generate/services/skeleton/citations.py`（Stage A 白名单重构）、`pipeline.py`（`_settings_csv_list` 与白名单快照、`top_n=len(白名单)`）、`preparation.py`（白名单快照读取 + 缺键回退）、`backend/app/core/config.py`（新配置 + 删 TOP_SOURCES）。
- 脚本：`backend/scripts/query_project_citations.py` 改用构建块自行聚合，保留其「全量引用 Top N 域名」诊断语义不变；离线分析脚本族（`analyze_brand_groups_*`）品牌关键词分组口径不受影响。
- 部署：`.env.example` 同步；Nacos 如显式配置过 `GEO_GENERATE_SKELETON_TOP_SOURCES` 可留存（会被忽略），新增 `GEO_GENERATE_SKELETON_SOURCE_DOMAIN_WHITELIST` 可覆盖默认白名单；无数据库迁移。

### 验证方式

- `pytest tests/geo_generate/skeleton/`：476 passed（含白名单全取/空白名单零信源/品牌导向排除/归一化去重、params 冻结、prepare 透传与缺键回退新用例）。
- `pytest tests/geo_monitoring/test_source_url_facts_contains_brand.py`：3 passed（None/False/True 三态过滤）。
- `pytest tests/test_config.py`：172 passed（含 `.env.example` 与 Settings 字段同步断言；顺带修复该测试既有基线失败——`CLASSIFY_TOKEN_BUDGET`/`CONTENT_CACHE_TTL_DAYS` 此前加入 `.env.example` 时漏更清单）。

## 2026-10-16 Stage C 骨架合成输出改 JSON 契约（v4：大纲文本 + 网感词）

### 变更摘要

Stage C 骨架合成（`synthesize_combo`）LLM 输出从自由 Markdown 文本改为 JSON 契约，system prompt 升级 v12 → v13（`SKELETON_SYNTHESIZE_PROMPT_VERSION = 13`）：

- **输出契约 v4（`SkeletonGuide`）**：只含两个字段——`sections`（骨架写作大纲原文，Markdown 文本，`##`/`###` + 每节「要点：」）与 `buzzwords`（网感词数组，上限 8，样本无稳定网感表达时可为空数组）。标题模式、字数档位、适用客群不在契约内。
- **调用方式**：`generate_text` → `generate_parsed`（既有 json_object 通路：prompt 注入 JSON Schema + Pydantic 校验，分类阶段同款）；temperature 0.5 → 0；不设置 `max_tokens`（思考模型下限制输出上限会截断 JSON）。
- **重试语义**：空文本 `empty_content` 重试改为 `parse_error`（空内容 / JSON 解析失败 / schema 校验失败的统一错误码）按预算重试，预算耗尽仍为 `skipped / invalid_output`。
- **guide_markdown 转为服务端渲染**：`render_skeleton_markdown` 确定性渲染——`sections` 原样置顶，`buzzwords` 非空时追加「## 网感词」小节；下游文章生成消费 `guide_markdown` 全文的契约不变。
- **guide_json 恢复落库**：单阶段化后 guide_json 恒为空，本次起成功时写入 v4 payload；数据库 `guide_json` 列为无约束 JSON，无需迁移。guide 可用性判定仍只看 `guide_markdown` 非空。

归纳原则、禁价格/金额、禁示例、叶子类型硬约束等 v12 既有规则全部保留，仅输出形态改变。

### 影响范围

- 代码：`backend/app/geo_generate/services/skeleton/guide_schema.py`（新增 `SkeletonGuide` / `render_skeleton_markdown` / `dump_skeleton_guide`，v3 `GuideJson` 保留不动）、`prompts.py`（v13 system 模板，产出/输出格式段改 JSON 指令）、`synthesize.py`（`generate_parsed` 切换与重试判定）、`repositories/skeleton.py`（可用性判定注释更新，逻辑不变）。
- 测试：`test_skeleton_synthesize.py`（JSON 契约、渲染、parse_error 重试）、`test_skeleton_synthesize_prompts.py`（版本 13、JSON 指令断言）、`test_combo_execution.py`（FakeLlm 补 `generate_parsed`、guide_json 落库断言）、`conftest.py`（`valid_skeleton_guide` 默认产出）。
- 既有 run 的 guide_markdown / 空 guide_json 不回溯；新 run 起生效。

### 验证方式

- `pytest tests/geo_generate/skeleton/`：467 passed（含修复既有基线失败 `test_single_call_generates_markdown_with_temperature_zero`——代码 0.5 与测试期望 0 不一致，本次按测试意图对齐为 0）。
- `pytest -q tests/geo_generate/`：1178 passed / 1 failed（`test_article_generation_prompt.py::test_system_prompt_self_check_covers_contrast_and_itinerary_logic`），经核对为 HEAD 既有失败（prompt 文案缺「反差地点」，工作树无该文件改动），与本次无关。
- 真实模型效果建议用 `skeleton_pipeline_probe --stage C --from-stage-b` 离线重合成人工核验 JSON 与渲染质量。

## 2026-10-16 骨架合成 prompt v11→v12：去写法参数与标题模式、禁示例、字数取低档

### 变更摘要

Stage C 骨架合成 system prompt 升级 v10 → v12（`SKELETON_SYNTHESIZE_PROMPT_VERSION = 12`），四处行为变化：

- **删除「## 写法参数」块**（v11）：不再归纳组织 / 语感 / 高频词 / 篇幅四条形式参数，「归纳原则」中强调写法规律共性的条款随之删除。
- **删除「# 标题模式」输出块**（v12）：产出只保留正文结构——直接以「##」章节标题 + 每节「要点：」构成，不再单独输出标题模式行；`guide_multi_day` 叶子约束的「标题模式用『[天数]』占位」条目随之删除（天数约束保留在日程节的 Day1…DayN 要点中）。
- **禁止示例性内容**（v11）：原规则允许样本具体名称「以『如××』形式作为示例附在要点末尾」，现改为禁止输出「例如」「如××」类示例，样本具体名称（景区、演出、活动、设施、交通线路等）不得以任何形式写入骨架；`guide_multi_day` 叶子约束同步收紧为「禁止给出示例天数」。
- **字数档位指引**（v11）：新增一行篇幅指引——成稿全文总字数取各样本 body_chars 中最低一档至中间档的区间（不取高档），章节数量与详略据此从简（替代原「取集中区间/主档」规则），骨架整体定位从「简短」改为「精炼」。

禁价格/金额、反差句式一致性（改为约束章节标题与开头）、节目单规避等既有硬约束不变。生成端对 `guide_markdown` 为整段注入、无结构解析，删除输出块无兼容影响。

### 影响范围

- 代码：`backend/app/geo_generate/services/skeleton/prompts.py`（system prompt 模板、叶子约束、版本号 12）。
- 测试：`test_skeleton_synthesize_prompts.py`（版本断言、删除已失效的风格池断言、硬约束断言对齐）、`test_skeleton_synthesize.py`（「精炼」措辞对齐、「# 标题模式」不再出现）。
- 既有 run 的 guide_markdown 不回溯改写；新 run 起生效。

### 验证方式

- `pytest tests/geo_generate/skeleton/`：464 passed，仅剩 `test_single_call_generates_markdown_with_temperature_zero` 一个失败——该失败为分支既有基线（代码 temperature=0.5、测试仍断言 0，前次改动遗留），与本次无关；本次另将基线失败的 `hard_constraints` 断言对齐实现后修复为通过。
- prompt 效果属文案变更，按约定不新增断言测试，以既有回归兜底；如需实证可用 `skeleton_combo_probe` 探查脚本人工核验。

## 2026-10-16 骨架分析窗口期默认 30 天改为 7 天

### 变更摘要

- `GEO_GENERATE_SKELETON_SCHEDULE_INTERVAL_DAYS` 默认值从 30 改为 7。该配置按既有设计同时决定两件事：每次骨架分析 run 的数据窗口（取近 N 天引用），以及定时批次的项目级触发间隔（间隔内存在非 failed run 则跳过）。本次保持「窗口 = 一个调度周期」的合并语义不变，仅缩短周期：骨架分析从每月一批、每批取近 30 天数据，变为每周一批、每批取近 7 天数据。
- 未新增/删除配置键，无 API、数据库结构变化；run 行的 `window_start` / `window_end` / `params.window_days` 随新默认值缩小，存量 run 数据不受影响。

### 影响范围

- 代码：`backend/app/core/config.py`（默认值）、`backend/app/geo_generate/services/skeleton/pipeline.py`（`create_skeleton_run` 与 `enqueue_skeleton_batch` 两处 fallback）。
- 配置与文档：`.env.example`、`README.md`（两处默认值描述）。
- 部署注意：测试/生产环境若在 Nacos 或 `.env` 中显式配置过 `GEO_GENERATE_SKELETON_SCHEDULE_INTERVAL_DAYS=30`，默认值变更不生效，需同步调整显式配置并重启 worker。

### 验证方式

- `pytest tests/geo_generate/skeleton/ tests/test_config.py`：635 passed；3 个失败（`test_skeleton_synthesize` 2 个、`test_env_example_keys_match_settings_deployment_whitelist` 1 个）经 `git stash` 对照确认为分支既有基线失败，与本次改动无关。

## 2026-08-31 离线引用分析与仿写生成脚本族

### 变更摘要

- 新增 `backend/scripts/geo_generate/analysis/` 脚本族（只读数据库，不写库）：`analyze_brand_groups_per_domain_top1`（品牌分组 × 平台 Top1 逐篇骨架分析）、`analyze_brand_groups_top_cited_types`（组内高引类型归纳，固定 2 次 LLM 调用）、`generate_articles_from_analyses`（基于分析报告仿写生成原创文章）；分析输出对齐 Stage C 骨架格式，可直接作为 `article_gen_probe --skeleton-md` 输入。
- 共用基建：`_fetch_file_cache`（抓取正文本地文件缓存，TTL 30 天，防重复抓取触发反爬）、`_versioned_output`（vN 自增版本输出，自动定位上游最新版本产物）。
- `query_project_citations.py` 扩展品牌分组与信源维度；新增 `query_prompt_citations.py` 按 Prompt 维度查询引用。

### 影响范围

- 代码：`backend/scripts/`（离线分析工具，不影响线上服务、API 契约与数据库结构）。
- 脚本数据库连接串一律环境变量占位符，真实凭据仅经 `.env` 注入。

### 验证方式

- `pytest -q backend/tests/geo_generate/test_fetch_file_cache.py backend/tests/geo_generate/test_versioned_output.py`。
- 脚本已在本地对只读库实证，产物见 `docs/geo-generate/生成文章工作台/2026-08-28-按Prompt信源引用分析报告.md`。

## 2026-09-14 骨架 Stage A 与作品引用投影失败用例修复（内部修复说明）

### 变更摘要

修复全量回归中的 11 个失败用例（`geo_generate/skeleton` 9 个 + `worker/test_work_citation_projection_actor.py` 2 个）。其中 9 个即 `docs/change-notes/unified-geo-schedule.md` 记录的「骨架日历漂移既有失败」，本次定位为三个独立根因，全部修复：

- **Stage A 读不到引用（9 个用例）**：
  1. `tests/geo_generate/skeleton/conftest.py::_seed_citations` 造数的 MonitorRun 未写 `fact_integrity_status`，而候选 Run 门禁要求该字段为 `"passed"`，引用虽在窗口内仍被判非候选；补齐为 `"passed"`（与 `observation_factories`、`test_skeleton_citations.py` 既有造数一致）。
  2. `prepare_skeleton_run` 从 Run 行读出的 `window_start` / `window_end` 是存储时区时间，SQLite 读回为 naive 后被下游按「naive 即项目本地时区」解释，窗口整体前移 8 小时（Asia/Shanghai），把窗口末尾的 Run 排除；改为经 `store_to_utc` 归一化为 aware UTC 后再交给窗口解析（PostgreSQL timestamptz 读回本就 aware，该调用为恒等变换，生产行为不变）。
- **断言值回归（1 个用例）**：`test_prepare_skeleton_run_creates_classification_manifest` 的 `source_count` 断言在「生成域测试精简治理」中被误改为 10，与同用例的 `domains=20`、`url_total == 60`、`len(tasks) == 20` 自相矛盾；恢复为 20（该用例最初版本即为 20）。
- **作品投影窗口漂移（2 个用例）**：作品投影窗口自 `requested_at` 起回看 `WORK_CITATION_WORK_BACKFILL_DAYS`（30 天），两个用例的造数固定在 2026-08-10，真实时钟越过窗口后投影事件归零；`_request_and_dispatch` 新增 `requested_at` 参数，两用例显式传入 `REQUESTED_AT`（2026-08-11T00:00Z）冻结窗口起点。

### 影响范围

- 源码仅 `services/skeleton/preparation.py` 一处窗口归一化：生成域内部路径，无 API / Schema / 配置 / Alembic migration 变化；生产 PostgreSQL 路径行为不变。
- 测试改动三个文件：`skeleton/conftest.py`（造数）、`test_skeleton_preparation.py`（断言值）、`worker/test_work_citation_projection_actor.py`（请求时刻）。
- 骨架分类结果语义、Actor 队列、投影口径与既有文档契约不变。

### 验证方式

- `pytest -q backend/tests`：4714 passed / 277 skipped / 0 failed（修复前同一命令基线为 11 failed）。
- 定向：`pytest -q backend/tests/geo_generate/skeleton`、`backend/tests/worker/test_work_citation_projection_actor.py` 全绿。
- 注意：`tests/test_migrations.py` 两个 SQL 渲染用例在设置 `PYTHONIOENCODING=utf-8` 时，会因 subprocess 读取使用本地编码解码而失败，与本修复无关；不设置该变量时通过。

## 2026-08-26 探查脚本自定义骨架同步叶子文章类型

### 变更摘要

- `article_gen_probe`：`--skeleton-md` 使用 Stage C 命名（如 `form_howto__guide_single_day.md`）时，除覆盖 `guide_markdown` 外，同步将 `article_type` / `guide.article_type_*` 改为对应叶子类型名与 code。
- 非约定文件名的自定义骨架仍保留文章快照类型，行为不变。

### 影响范围

- 代码：`backend/scripts/geo_generate/article_gen_probe.py`
- 行为：仅影响本地探查批次；线上文章生成仍按文章快照类型

### 验证方式

- `test_article_gen_probe.py`

## 2026-08-26 文章生成系统提示注入叶子类型说明

### 变更摘要

- 文章生成 system prompt 在角色句后注入 `article_types` 叶子类型的 `description`（「类型说明：…」）。
- 按 guide / 文章快照的 `article_type_code` 经 `get_skeleton_leaf_type` 解析；未知 code 不输出空说明行。
- 用户提示「目标发布配置」仍只渲染类型名称，不附 description。

### 影响范围

- 代码：`article_types.py`、`article_generation/prompt.py`
- 行为：新文章生成立即带上类型语义约束；不改骨架合成

### 验证方式

- `test_article_generation_prompt.py`、`skeleton/test_article_types.py`

## 2026-08-26 骨架写法参数改为风格池（降低成稿同质化）

### 变更摘要

- 骨架合成：写法参数改为「风格参考池」（组织主形态非唯一、句式可轮换、高频词选用子集），禁止把单一句式/整包词/固定 Emoji 清单写成必备要点；`SKELETON_SYNTHESIZE_PROMPT_VERSION` 9→10。
- 文章生成 Agent 采样温度为 `0.7`（与既有实现一致；专项测试对齐该契约）。

### 影响范围

- 代码：`skeleton/prompts.py`；测试对齐 `article_generation/agent.py` 温度契约
- 行为：新合成骨架减少写法锁；已落库骨架需重跑后更新

### 验证方式

- `skeleton/test_skeleton_synthesize_prompts.py`、`test_article_generation_agent.py`（温度契约）

## 2026-08-26 骨架合成对齐叶子类型与下游禁价约束

### 变更摘要

- 骨架合成 system 增加「下游成稿硬约束」：禁止要求价格/金额、禁止劝退排雷必备栏目、禁止把单点深挖升格为不符叶子类型的主节、禁止空的「## 正文结构」。
- user 注入叶子「类型定义」与按 code 的「本叶子类型硬约束」（多日游/单点/目的地有专条，其余走默认）；有二级时按二级叶子展示。
- `SKELETON_SYNTHESIZE_PROMPT_VERSION` 8→9（已落库骨架需重跑后才更新）。

### 影响范围

- 代码：`skeleton/prompts.py`
- 行为：仅影响新合成的 guide；文章生成禁价规则不变

### 验证方式

- `skeleton/test_skeleton_synthesize_prompts.py`

## 2026-08-26 优化分析 / 骨架日扫与调和迁入统一调度表控

### 变更摘要

优化分析（每周）、骨架分析日扫（每日 03:00）与确定性 Planner / reconciliation（调和）的**触发来源**从 `backend/app/scheduler/main.py` 静态注册迁入统一定时调度表 `geo_schedule`（平台行 code：`optimization_analysis.weekly`、`skeleton_analysis.daily`、`skeleton.reconciliation`）。Scheduler 进程不再静态注册任何领域任务，只做「同步 → 注册 Trigger → 按计划时刻投递」，Handler 仍只投递既有领域 Actor（优化分析 / 骨架分析 / 调和 Actor 与 Worker 队列不变）。

### 影响范围

- 调度时间来源变化：旧触发 Settings 键已删除——`GEO_GENERATE_SKELETON_RECONCILE_INTERVAL_SECONDS`（调和间隔改由 `skeleton.reconciliation` 平台行 interval 60 秒控制）；优化分析 / 骨架日扫时间改由对应平台行 cron 控制。业务内部执行参数保留：`GEO_GENERATE_SKELETON_RECONCILE_TASK_BATCH_SIZE` / `GEO_GENERATE_SKELETON_RECONCILE_RUN_BATCH_SIZE`、`GEO_GENERATE_SKELETON_SCHEDULE_INTERVAL_DAYS`（项目级触发间隔与数据窗口）。
- 领域幂等与 Actor 队列不变：优化分析批次、骨架批次扫描 / 分类 / 组合、调和任务仍由生成域 Actor 与 Worker（`worker-geo-generate` / `worker-skeleton-task`）消费，调度投递失败由 Worker 既有重试与领域幂等兜底，不改变生成结果语义。
- 本主题是跨域调度基础设施改造（监测侧 change-note 见 `docs/change-notes/unified-geo-schedule.md`），不新建 GEO Generate 产品主题目录；历史归档的规格 / 计划（2026-08-08 优化分析执行、2026-08-10 骨架定时调度、2026-08-12/13 逐任务化等）不做批量改写。

### 验证方式

- `pytest -q backend/tests/scheduler`（同步器 / 执行器 / 观察语义全绿）
- `pytest -q backend/tests/geo_generate/skeleton backend/tests/geo_generate/test_optimization_analysis_actors.py`（9 个日历漂移既有失败除外，见交付报告）
- `pytest -q backend/tests/geo_monitoring/reports/test_competitive_periodic_subscription.py`
- `pytest -q backend/tests/test_config.py backend/tests/test_nacos_config.py backend/tests/test_deployment_contract.py`（六旧触发键删除与 maintenance Worker 部署契约）
- `alembic heads` 单一 `geo_monitoring_0055`；`alembic upgrade head --sql` 离线渲染通过

## 2026-08-25 标题反差与推荐清单一致性

### 变更摘要

- 文章生成 system prompt：标题/开头反差点名的地标不得作为推荐清单独立条目，仅允许行程搭配一笔带过。
- 骨架归纳 system prompt 同步增加同口径规则；`SKELETON_SYNTHESIZE_PROMPT_VERSION` 7→8（已落库骨架需重跑后才更新）。

### 影响范围

- 代码：`article_generation/prompt.py`、`skeleton/prompts.py`
- 行为：新文章生成立即受约束；新骨架合成产出新版本 guide

### 验证方式

- `test_article_generation_prompt.py`、`skeleton/test_skeleton_synthesize_prompts.py`

## 2026-08-25 统一骨架探查脚本阶段入口

### 变更摘要

- 新增 `backend/scripts/geo_generate/skeleton_pipeline_probe.py`，统一骨架信源探查的 Stage A / B / C。
- 新增 `--stage A|AB|ABC`：A 只聚合引用 URL，AB 追加正文缓存复用/抓取与 URL 分类，ABC 追加组合合成。
- 统一输出 `summary.json`、`stage_a/`、`stage_b/`、`stage_c/`；数据库保持只读，不写正文缓存、分类记录或 guide 表。
- 删除旧的三个阶段入口及对应测试；统一入口为 `skeleton_pipeline_probe.py`。
- LLM 配置改为读取项目 Settings / 环境变量，脚本不再保存硬编码凭证；阶段选择即代表执行真实抓取或 LLM 调用，不再提供额外授权开关。

### 验证方式

- `backend/tests/geo_generate/skeleton/test_skeleton_pipeline_probe.py` 覆盖 A、AB、ABC 编排、同批结果传递和部分失败退出码。
- 运行阶段脚本专项测试、`git diff --check`、旧路径引用扫描和 CodeGraph 同步。

## 2026-08-25 文章生成探查按文章 ID 和类型隔离输出

### 变更摘要

- `article_gen_probe.py` 未传 `--out` 时，默认输出目录按 `--article-id`、一级类型和二级类型编码命名为 `.tmp/article_<article_id>_<article_type_code>_<article_subtype_code>`；无二级类型时省略二级段，不再使用固定目录名。
- 当 `--skeleton-md` 文件名符合 Stage C 的 `一级类型__二级类型.md` 格式时，输出目录优先使用骨架文件名中的类型；无法解析时回退到文章配置。
- 显式传入 `--out` 时仍完全使用用户指定的输出目录。

### 验证方式

- `test_article_gen_probe.py` 覆盖不同文章 ID / 类型的默认目录隔离，以及显式 `--out` 保持不变。

## 2026-08-24 骨架抓取新增引文命中闸门（未命中 quoted_texts 不采信正文）

### 变更摘要

- `TieredUrlFetcher.fetch_once` 新增引文闸门：抽取出的正文必须至少命中一条 `quoted_texts` 引用片段，否则判抓取失败，错误码 `quoted_not_matched`。
- 严格口径：`quoted_texts` 为空列表同样视为未命中——没有引文佐证的 URL 不产出正文。
- 主路径（httpx）未命中时直接失败，不再触发 Playwright 渲染回退，避免为注定失败的页面白跑 Chromium；Playwright 渲染层抽出正文后走同一闸门，渲染层未命中记 `fallback_error='quoted_not_matched'`。
- 失败 URL 沿用既有「抓取失败」路径：明细行 `fetch_status='failed'`、不进分类批次、不进 combo 合成，run 计数器计入 `url_fetch_failed`。
- 新增公开辅助 `body_extract.count_quoted_hits`（与候选评分完全同口径：片段切分 + 归一化子串匹配）；`extract_article_body` / `inspect_article_body_extraction` 纯函数语义不变。
- 新增不可分析 URL 排除规则（`fetch_tool.EXCLUDED_URL_RULES`）：`tw.trip.com` / `hk.trip.com` 路径含 `/poi-`、`m.ctrip.com` 路径含 `/xranking/cranking` 的 URL 直接判抓取失败（错误码 `url_excluded`），**不发起任何请求**（含 Playwright 渲染）——POI 详情页与榜单页无法产出可分析正文。
- `skeleton_pipeline_probe.py --stage AB` 复用生产同款链路：Stage A 聚合 `include_evidence=True` 取回引用文本（quoted 前缀去重 / ≤5 条 / ≤300 字符，与生产同口径），Stage B 抓取改走 `fetch_contents` 生产 `TieredUrlFetcher`（引文闸门 + Playwright 回退 + SSRF/DoH 校验），并继续进入分类；不写库。

### 影响范围

- 代码：`backend/app/geo_generate/clients/fetch_tool.py`、`backend/app/geo_generate/clients/body_extract.py`、`backend/scripts/geo_generate/skeleton_pipeline_probe.py`。
- 行为变化：骨架 Stage B 抓取失败口径收紧。只有正文能命中平台实际引用句子的 URL 才进入分类与合成；`skeleton_pipeline_probe.py --stage AB` 与生产 fetcher 路径同步，`fetch_url_content.py` 使用自有 Raw fetcher。
- `skeleton_pipeline_probe.py` 的 Stage AB 参数包含 `--fetch-max-chars`、`--fetch-concurrency`，并将抓取、分类明细统一写入 `stage_b/`。
- 数据库结构、API 契约、配置项均无变化。

### 验证方式

- Red-Green TDD：`tests/geo_generate/skeleton/test_tiered_fetch_tool.py` 新增 4 个闸门用例（主路径未命中跳过回退、空引文不提取、主路径未命中但渲染层命中放行、渲染层未命中失败），并适配既有默认无引文用例；新增 3 个排除规则用例（tw/hk.trip.com `/poi-`、m.ctrip.com `/xranking/cranking` 不发请求直接失败，同域名非排除 URL 照常抓取）。
- `test_skeleton_pipeline_probe.py` 覆盖 Stage A/AB/ABC 编排、阶段输出和 Settings 配置读取。
- 专项：16 passed（tiered fetch）+ 8 passed（probe）；skeleton 全目录 453 passed。
- 生成域全量回归：1148 passed。

## 2026-08-24 移除无消费者的报告投影发布

### 变更摘要

文章生成完成、优化分析成功后不再向监测域写入 `geo_report_generation_projection` 脱敏快照。当前竞争周期报告不读取该表，报告第 3 章仅基于监测域确定性事实与报告专用 LLM 结果生成；删除该 best-effort 写入不会改变文章或优化分析的成功/失败语义。

### 影响范围

- 代码：删除 `services/report_projection.py`、优化分析与文章生成完成后的投影发布调用，以及历史回填脚本。
- 数据库：监测域 `geo_monitoring_0050` 删除 `geo_report_generation_projection`；同一迁移兼容清理早期草稿迁移可能遗留的 `geo_report_operational_action`。升级永久删除可能存在的历史快照/行动项数据，生产升级前须按部署规范备份。
- API、文章与优化分析的请求/响应契约、前端均无变化。

### 验证方式

- Alembic 离线升级 SQL 断言投影表与历史行动项表清理，并验证升级迁移链。
- 运行生成域、竞争周期报告和订阅专项回归，确保业务生成、报告与订阅调度不受影响。

## 2026-08-22 文章生成探查脚本支持自定义 Markdown 骨架

### 变更摘要

- `backend/scripts/geo_generate/article_gen_probe.py` 新增 `--skeleton-md <path>`，支持将用户指定的 UTF-8 Markdown 文件原样注入「当前信源文章骨架」。
- 自定义骨架模式不再要求数据库存在当前成功骨架；文章选题、品牌、发布配置、知识、链接与竞品上下文仍按 `article_id` 从数据库只读加载。
- 不传 `--skeleton-md` 时保持原有数据库骨架精确匹配行为。
- 自定义骨架文件缺失、不是普通文件、非 UTF-8 或内容为空时，在 LLM / 知识库调用前受控失败。
- 默认输出目录改为仓库根目录 `.tmp/article_<article_id>_<article_type_code>_<article_subtype_code>`；无二级类型时省略二级段，不再随启动时工作目录漂移或在不同文章配置间共用。

### 影响范围

- 脚本仍复用生产 `build_article_generation_prompts`、`build_article_chat_model`、`HttpKnowledgeBaseClient` 和 `run_article_agent`。
- 脚本仍为只读探查：不更新文章状态或正文，不写数据库，不投递 broker / Worker。
- API 契约、数据库结构、Alembic 迁移、生产 Worker 和前端无变化。

### 验证方式

- 新增 `test_article_gen_probe.py`：覆盖 CLI 参数与默认输出、原文保留、四类非法文件、无数据库骨架的自定义注入，以及原数据库骨架回退。
- 脚本专项：8 passed。
- 文章生成 context / prompt / agent / pipeline 相关回归：76 passed。
- 生成域全量回归：1110 passed。
- Ruff check / format check 通过。

## 2026-08-21 骨架二级分类体系落地（正文抓取缓存 + 叶子类型）

### 变更摘要

在既有 5 类一级分类体系上落地产品两级分类（SPEC：`docs/geo-generate/生成文章工作台/2026-08-20-骨架二级分类/`）：

- 类型常量树形化：一级 5 类下挂 9 个二级 code（攻略 5、榜单 2、资讯 2），`article_types.py` 提供层级解析与叶子遍历。
- 阶段 B（classification task）改造：逐 URL 查正文缓存（命中免抓并续期）→ 未中真实抓取（复用 combo 抓取设施：UA / 并发 / DNS/SSRF / httpx→playwright 回退）→ 单次 LLM 调用输出 (一级, 二级|null)；分类输入从 url/title/quoted_text 采样升级为 url/title/全量正文。
- 分类 prompt 升 version 3：两级树清单、层级约束、动态分批（token 预算默认 256000，1 字符 ≈ 1.5 token；单批 URL 数上限为第二道闸门）。
- 新建正文缓存表 `geo_skeleton_url_content`（project × url_hash 唯一；不做物理/逻辑删除，TTL 默认 7 天仅在读取复用时判定，过期由重抓 upsert 覆盖）。
- 分类复用与正文缓存绑定（D8）：双命中免抓免分类；仅正文命中用缓存正文重分类；正文未中必抓必分类。
- combo 建组键改为 (域名, 一级, 二级)，`article_type_name` 取叶子名；无子类一级与二级判不出统一为一级粒度组（`article_subtype_code=''`）。
- 阶段 C（combo task）不再抓取：按快照 url_hash 读正文缓存合成，正文缺失 URL 不参与合成、全缺 combo failed（新错误码 `combo_content_missing`）；抓取台账改聚合阶段 B 明细行（含 cache 计数）。
- guide 冗余叶子类型列（article_type_code / article_subtype_code，写入时从 task 推导，与 run_id 冗余同模式）。
- run 计数器改为 fetch/classified 两段口径：`url_fetch_succeeded` / `url_fetch_failed`（缓存命中计入 succeeded），`url_classified + url_classification_failed <= url_fetch_succeeded`。
- 发布候选按 guide 叶子类型二元组取最优（契约字段名不变，`article_type_code` 值变细为二级 code）。
- 文章生成上下文支持用发布候选返回的二级 code 反查 guide，并兼容仅保存一级 code 的历史 guide，避免候选可选但生成阶段报“骨架指南不存在”。
- 正文抓取最大字符数统一调整为 20000；单 URL 抓取抛出未预期异常时仅将该 URL 标记为 `fetch_failed`，其余 URL 继续抓取和分类。
- 同一分类任务中抓取成功的正文改为批量 upsert，并将抓取/缓存和内部数据类型从 `classification_execution.py` 拆分，减少主编排模块职责。

### 影响范围

- 代码：`article_types.py`、`services/skeleton/classification*.py`、`combo_execution.py`、`combo_types.py`、`repositories/skeleton.py`、`services/publication_candidates.py`、`geo_generate/models.py`、`core/config.py`、`worker/actors/skeleton_analysis.py`（时间限额默认值下调）。
- 数据库：Alembic 迁移 `geo_generate_0011`：run/明细/task/guide 加列、正文缓存新表、combo 唯一索引四列版；历史 run 的旧链路没有正文抓取计数，升级时兼容回填 `url_fetch_succeeded=url_total`、`url_fetch_failed=0` 后再创建新约束，且 online 升级存在 `pending/running` 骨架 run 时在 DDL 前拒绝执行。
- 配置：新增 `GEO_GENERATE_SKELETON_CLASSIFY_TOKEN_BUDGET`（默认 256000）、`GEO_GENERATE_SKELETON_CONTENT_CACHE_TTL_DAYS`（默认 7）；`GEO_GENERATE_SKELETON_FETCH_MAX_CHARS` 默认值调整为 20000。
- 行为变化：分类历史结果仅在与正文缓存双命中且 version 3 时复用（正文重抓必重分类）；combo 建组粒度变细，同一信源按二级出多份骨架；combo 执行不再触网抓取；单 URL 抓取异常不再导致整个 classification task 失败。

### 验证方式

- `pytest -q backend/tests/geo_generate`：1096 passed（无基线失败）。
- `pytest -q backend/tests/geo_monitoring`（排除环境相关 `test_report_volume_permissions`）：1965 passed。
- Alembic：`APP_TIMEZONE=UTC alembic heads` 核对目标 revision；`upgrade geo_monitoring_0046:geo_generate_0011 --sql` 人工核查完整 SQL 与回填顺序。
- 迁移回归：离线 SQL 断言历史 fetch 计数回填位于新增列与替换约束之间；`upgrade()` 断言非终态 run 在 DDL 前被拒绝；`pytest -q backend/tests/test_migrations.py`：55 passed。
- prompt 文案不加断言测试（既定规则），二级准确率由 `skeleton_pipeline_probe.py` 真实域名实证人工核对（SPEC §13 开放项回填）。
- 修复专项：`test_skeleton_classification_execution.py` 20 passed；`test_skeleton_config.py` 与 `test_tiered_fetch_tool.py` 11 passed；文章生成叶子类型反查、正文批量 upsert 均有对应回归测试。

## 2026-08-20 信源 URL 分类提示词结构化优化

### 变更摘要

骨架 Stage B 分类的 system / user / 纠错三段提示词重写：

- system 由四句平铺改为「任务 / 输入字段 / 判定规则 / 输出约束 / 类型清单」五节；补充 `quoted_text` 的业务语义（AI 回答引用该页的原文片段）与证据冲突取舍规则（`quoted_text` > `title` > `url`），并明确跨类内容按正文主体主要意图归类。
- user 标注本批 index 覆盖范围（0 到 N），与 system 的覆盖约束呼应。
- 纠错 prompt 由一句笼统的「未通过业务校验」改为两项自查清单（条目数与 index 覆盖、code 白名单），并显式给出期望条目数。
- 类型清单渲染由 `code | name | description` 竖线分隔改为 `code（name）：description`；URL 块空引用标注由 `(none)` 改为「（无）」。

5 类类型体系、code 白名单、业务校验与重试策略不变；`CLASSIFICATION_PROMPT_VERSION` 保持 2（类型体系未变，历史分类结果语义仍有效，继续复用，不触发全量重分类）。

### 影响范围

- 代码：`services/skeleton/classification.py` 三个模板与对应拼装函数（清单渲染格式、user 增传 `last_index`、纠错增传 `expected_n`）。
- API 契约、数据库结构、迁移、前端无变化。

### 验证方式

- `pytest -q backend/tests/geo_generate`：1065 passed（含既有基线，本次无新增失败）；三段提示词拼装结果人工核对无占位符残留。

## 2026-08-20 信源 URL 分类体系切换为产品一级分类（5 类）

### 变更摘要

骨架 Stage B 信源 URL 分类的文章类型清单由旧 12 类切换为产品定义的一级分类体系 5 类：攻略类 / 游玩体验评价 / 榜单排名类 / 景区与服务问答 / 资讯类。二级分类（单日游、多日游、单点、目的地综合、特色主题、区域属地榜单等）后续独立讨论，本次不落库、不进 Prompt。

code 沿用语义最近似的旧值（`form_howto` / `form_review` / `form_ranked_list` / `form_faq` / `form_news`），仍作为骨架表业务键，name 与 description 按新体系更新；删除 `form_explainer` / `form_roundup` / `form_compare` / `form_notice` / `form_product_spec` / `form_case` / `form_opinion` 共 7 类。

`classification_prompt_version` 由 1 升为 2：该版本号是分类结果复用键的一部分，升级后旧 12 类体系下的历史分类结果不再被复用，新 run 全部按 5 类重新分类。

### 影响范围

- 代码：`backend/app/geo_generate/article_types.py`（常量 12→5，code 沿用）；`services/skeleton/classification.py`（prompt version 1→2，system 与修正 prompt 中的类型数量由写死「12 类」改为随常量动态渲染）。
- 下游 combo 合成、发布候选、文章生成均以 code 透传或查常量表，无改动。
- 历史数据：已删除的 7 个旧 code 分类明细不再被复用（版本号隔离）；对应 combo 任务若被重跑会按 unknown code 报错，但 run 不可重跑，无实际触发路径；文章生成读取名称快照，不受影响。
- 测试：`tests/geo_generate/skeleton/test_article_types.py` 目录快照更新为 5 类；`test_skeleton_classification_execution.py`、`test_skeleton_combo_execution.py` 中对 FAQ 类型的索引引用改为按 code 查找。
- API 契约、数据库结构、迁移、前端无变化。

### 验证方式

- `pytest -q backend/tests/geo_generate`：1055 passed，9 failed 均为既有基线失败（`test_skeleton_preparation.py` 7 个、`test_skeleton_manual_trigger_api.py` 2 个，stash 还原改动后同样失败），本次改动未引入回归。

## 2026-08-20 骨架引用文本采样去重口径改为「前缀判重取最长」

### 变更摘要

骨架 Stage A 引用聚合（`CitedUrl.quoted_texts`）的引用文本去重口径由「strip 后精确去重」改为「**去掉首尾空白后，前 10 字相同视为同源重复，重复组内保留完整文本最长的一份**」。

背景：同一 URL 被平台多次引用时，返回的引用片段常是同一段正文的不同截断版本（如 `AAAABBBCCCC` 与 `AAAABBBCCCCCCC`），旧精确去重会把它们判为不同而全部保留，产生大量同源短片段；新口径将它们合并为一份信息最全的长版本，提升下游分类 prompt 输入质量。实测（`tw.trip.com` 近 30 天 Top 10 URL，237 条原始引用）从精确去重 71 条收敛到前缀判重 49 条。

保留既有约束：**最多采样 5 条**（自 `_QUOTED_TEXT_MAX_SAMPLES` 3 提至 5）、每条存储截断 300 字；**比长用未截断的完整长度**，避免截断后误判。

### 影响范围

- 代码：`services/skeleton/citations.py` `_UrlAcc`——新增 `_QUOTED_TEXT_PREFIX_LEN = 10`，`_seen_quotes`（精确去重 set）替换为 `_by_prefix`（前缀 → 下标）与 `_raw_lens`（平行完整长度）；`quoted_texts` 输出契约变为最多 5 条、每条 ≤300 字。
- 脚本：`scripts/geo_generate/skeleton_pipeline_probe.py` 复刻的 `_UrlAcc` 同步该口径，避免与生产漂移。
- 测试：`tests/geo_generate/skeleton/test_skeleton_citations.py` 新增 `test_quoted_text_prefix_dedup_keeps_longest`（长版替换短版、短版后到不替换、不同前缀各自保留、最多 5 条）与 `test_quoted_text_prefix_dedup_truncates_longest_to_300`（按完整长度比长、存储截断 300）。
- API 契约、数据库结构、迁移、前端无变化。

### 验证方式

- `pytest -q tests/geo_generate/skeleton/test_skeleton_citations.py`：新增 2 个。
- `tests/geo_generate/skeleton` 全量：9 个失败均为既有基线失败（`test_skeleton_preparation.py` 7 个、`test_skeleton_manual_trigger_api.py` 2 个，stash 还原后同样失败），本次改动未引入回归。

## 2026-08-19 文章列表接口返回文章类型 article_type

### 变更摘要

文章分页列表接口（`GET /api/geo-generate/projects/{project_id}/articles`）的列表项新增 `article_type` 字段，输出结构归一为 `{ "name": 中文展示名, "type": 稳定业务编码 }`：

- `name`：取自文章存储的 `article_type_name`（如「攻略类」），写入时快照；
- `type`：取自文章存储的 `article_type_code`（如 `form_howto`），稳定业务编码，一经使用不得改名。

底层 `GenerateArticle.article_type` 为 `{"article_type_code", "article_type_name"}`（非空），此前列表响应模型 `ArticleListItem` 未暴露该字段而被静默丢弃，现通过 `ArticleListItem` 的 `field_validator("article_type", mode="before")` 将存储结构映射为对外 `{name, type}` 结构。详情接口（`ArticleDetail`）不受影响，仍不返回 `article_type`。

### 影响范围

- 代码：`schemas/articles.py`（`ArticleTypeRef`、`ArticleListItem.article_type`、`_map_article_type` 校验器）。
- 文档：`docs/geo-generate/API接口文档.md` §2.22 新增 `article_type` 字段说明。
- 测试：`tests/geo_generate/test_article_api.py` 修正原「列表不含 article_type」断言为「列表含 article_type 且结构为 {name, type}」，并将文章类型 fixture 由旧结构 `{code, name}` 对齐为生产结构 `{article_type_code, article_type_name}`。
- API 契约、数据库结构、迁移、前端无变化。

### 验证方式

- `pytest -q backend/tests/geo_generate/test_article_api.py`：21 passed。

## 2026-08-18 文章生成 system prompt 首句改为文章类型角色定位

### 变更摘要

文章生成 system prompt 首句由「你是 GEO 文章创作助手。目标是创作能够提高被 AI websearch 检索和引用的文章。」改为按文章类型名注入的角色定位「你是「{文章类型}」创作大师。目标是创作结构清晰、内容可信、能切实解答读者问题的高质量文章。」，不再直白点出「被 AI 检索引用」的元目的。文章类型名取上下文 `article_type_name`，为空时回退「文章」。

### 影响范围

- 代码：`services/article_generation/prompt.py`（system prompt 首句模板化，改为 `build_article_generation_prompts` 时渲染；删除 `ARTICLE_GENERATION_SYSTEM_PROMPT` 模块常量）。
- 规则段（输入边界 / 选题覆盖 / 结构质量 / 内容立场 / 禁止行为 / 输出格式）与 RAG 工具使用引导段一字未动。
- 测试：`test_article_generation_prompt.py` 断言同步为「首句以文章类型名开头」；API、数据库结构、迁移、前端无变化。

### 验证方式

- 提示词文案变更不新增测试；以既有回归兜底：文章生成 prompt / context / agent / pipeline 等专项 94 passed。

## 2026-08-18 骨架合成提示词新增写法参数归纳（prompt 升 v7）

### 变更摘要

骨架组合单阶段合成的产出契约从「标题模式 + 正文结构」两块扩为三块，新增「## 写法参数」节，要求模型从样本归纳四条形式参数：

- **组织**：整体结构形态（板块分块 / 时间推进 / 清单 / 问答 / 对照等）、开头怎么切入、节内怎么展开（是否编号与小标题、每条几句）、节间过渡、结尾怎么收；
- **语感**：人称与视角、口语化程度、情绪浓度、典型句式；
- **高频词**：样本标题与正文中反复出现的 5-8 个口语词 / 网感词，避开广告法极限词（最 / 第一 / 唯一 / 必去等）；
- **篇幅**：全文总字数只给一档，取样本 `body_chars` 集中区间（明显分档时取主档、忽略离群档），并给出详略分配（哪几节重笔墨、哪几节点到即止）。

配套调整：

- 归纳原则新增「写法规律与内容模块同等重要」：开头方式、段落形态、语感、篇幅均为必须归纳的共性；
- 「怎么写」从一刀切禁止写作指导，精确化为「要点必须带可执行写法约束（条目数 / 句式 / 是否给数字与位置），但不写成逐段脚本」，并新增「章节数量与篇幅匹配」约束（轻量篇幅合并相近节、不强行凑满章节）；
- URL 清单每篇新增 `body_chars` 正文字数，为篇幅归纳提供数据锚点；
- 文章生成 system prompt 规则 7 配套软化：骨架标注详略或篇幅时，重笔墨章节必须完整覆盖，非核心章节可按篇幅裁剪或合并，全文篇幅落在骨架给定区间内，不为凑齐章节把每节写成空壳；骨架未标注时按章节顺序完整覆盖（兼容历史骨架）；「按对应 purpose 写作」同步对齐为「按对应要点写作」；
- **Prompt 版本**：`SKELETON_SYNTHESIZE_PROMPT_VERSION` 6→7。

### 影响范围

- 代码：`services/skeleton/prompts.py`（system prompt 模板、URL 清单渲染、版本号）、`services/article_generation/prompt.py`（规则 7 软化）。
- 下游：`guide_markdown` 原样注入文章生成 prompt，新增写法参数块不涉及解析器变更。
- API、数据库结构、迁移、前端无变化；既有骨架产物不受影响，新合成的骨架按 v7 行为产出。

### 验证方式

- 提示词文案变更不新增测试；以既有回归兜底：骨架专项 + 文章生成 prompt / context 专项共 397 passed / 9 既有基线失败（`test_skeleton_preparation.py` 7 个与 `test_skeleton_manual_trigger_api.py` 2 个，stash 验证与本改动无关）。
- 实证验证：可用 `backend/scripts/geo_generate/skeleton_pipeline_probe.py --stage ABC` 重跑对比（真实 LLM 调用）。
- 文档：骨架 JSON 结构精简 SPEC §11 已补 v7 版本记录。

## 2026-08-18 文章生成不再消费 guide_json，仅注入骨架 Markdown

### 变更摘要

骨架合成单阶段化后 `guide_json` 不再产出，且存量历史 guide 行已确认不再用于生成文章。文章生成随之移除对 `guide_json` 的消费：生成上下文 `guide` 不再携带 `guide_json` 字段，user prompt「当前信源文章骨架」段只注入完整 `guide_markdown`，删除按 `schema_version` 分派渲染的「骨架 sections 摘要」（v1/v2/v3）及「（无可用 guide_json 结构）」降级提示。数据库 `guide_json` 列保留不动，仅作历史数据存档。

### 影响范围

- 代码：`services/article_generation/context.py`（guide 字段）、`services/article_generation/prompt.py`（删除 v1/v2/v3 摘要渲染与降级路径）。
- 测试：删除 guide_json 摘要渲染与降级共 9 个用例，骨架段断言改为「只注入完整骨架 Markdown」。
- API、数据库结构、迁移、前端无变化；历史 guide 行数据不受影响。

### 验证方式

- 专项回归：`test_article_generation_prompt.py`、`test_article_generation_context.py` 共 26 passed。
- 文档：骨架 JSON 结构精简 SPEC §13 已补修订说明（13.1–13.3 标记为历史基线）。

## 2026-08-18 骨架引用聚合与监测信源 URL 明细对齐

### 变更摘要

骨架分析 Stage A 的引用事实改为复用监测域项目级信源 URL 明细（`source-urls`）的读取与规范化口径，不再自行按已完成 Run 和存储字段聚合。

- **Run 资格**：仅纳入监测域 `ObservationScope` 选出的合格 Run（终态、分析终态、事实完整性通过及版本信息完整）。
- **域名与 URL**：域名字段缺失时从 URL host 回退；URL 按信源 URL 明细规则规范化后去重（统一 scheme/host、移除 fragment）。
- **combo 语义不变**：仍为「域名 × 文章类型」下全部分类成功 URL 的引用次数之和，不受选样、抓取或上下文淘汰影响。

### 影响范围

- 代码：`geo_monitoring/services/source_analysis.py` 提供可复用的规范化 URL 引用事实；`geo_generate/services/skeleton/citations.py` 直接复用。
- API、数据库结构、迁移、前端无变化；新运行的骨架分析与监测信源 URL 明细可按同一窗口核对。历史已落库的骨架 guide 不回填。

### 验证方式

- Red-Green TDD：新增事实完整性失败 Run 排除、空域名 URL host 回退、URL 大小写/fragment 合并用例。
- 专项回归：`test_source_analysis_api.py`、`test_skeleton_citations.py` 与 `test_combo_execution.py` 共 26 passed、37 skipped。

## 2026-08-18 骨架合成提示词新增引用权重指引（prompt 升 v6）

### 变更摘要

骨架组合单阶段合成的 system prompt「注意」新增引用权重指引：每个 URL 的 `citation_count`（被 AI 回答实际引用次数）与 `ai_platform_counts`（引用平台分布）本就随 user prompt 的 URL 清单注入，此前提示词未说明其用途；v6 起显式告知模型——引用次数越高、覆盖平台越多，代表文章越受 AI 认可，归纳骨架时权重可相应放大，低引用样本仅作补充参考。

- **Prompt 版本**：`SKELETON_SYNTHESIZE_PROMPT_VERSION` 5→6。

### 影响范围

- 代码：`services/skeleton/prompts.py`（system prompt 模板与版本号）；URL 清单渲染（数据注入）无变化。
- API、数据库结构、迁移、前端无变化；既有骨架产物不受影响，新合成的骨架按 v6 行为产出。

### 验证方式

- 提示词文案变更不新增测试；以既有回归兜底：骨架专项 378 passed / 1 既有基线失败（`test_skeleton_preparation.py` URL 计数，与本改动无关）。
- 实证验证：可用 `backend/scripts/geo_generate/skeleton_pipeline_probe.py --stage ABC` 重跑对比（真实 LLM 调用）。
- 文档：骨架 JSON 结构精简 SPEC §11 已补 v6 版本记录。

## 2026-08-18 骨架合成提示词抽象化（prompt 升 v5）

### 变更摘要

骨架组合单阶段合成的 system prompt 新增「归纳原则」：骨架定位为可复用写作模板，要求归纳「这类文章普遍怎么写」而非复述样本具体内容；章节标题与要点用信息类型表达；样本中的具体名称（景区、演出、活动、设施、交通线路等）只允许以「如××」示例附在要点末尾，不得写死为必备内容。同时「要点直接来自正文与引用片段」改为「要点基于正文与引用片段归纳：信息类型取自样本共性」。

背景：骨架样本来自本项目监测运行中 AI 实际引用的 URL，按引用量降序取样后常集中于同一对象（如单一景区项目），v4 纯归纳且无抽象化指令，产出的骨架会把该对象的专有名词固化进结构，复用到其他选题时错配。

- **Prompt 版本**：`SKELETON_SYNTHESIZE_PROMPT_VERSION` 4→5。

### 影响范围

- 代码：`services/skeleton/prompts.py`（system prompt 模板与版本号）；user prompt、取样、抓取、预算与持久化逻辑均无变化。
- API、数据库结构、迁移、前端无变化；既有骨架产物不受影响，新合成的骨架按 v5 行为产出。

### 验证方式

- 提示词文案变更不新增测试；以既有回归兜底：骨架专项 378 passed / 1 既有基线失败（`test_skeleton_preparation.py` URL 计数，干净工作树同样失败，与本改动无关）。
- 实证验证：可用 `backend/scripts/geo_generate/skeleton_pipeline_probe.py --stage ABC` 重跑同一 run 对比 v4/v5 骨架（真实 LLM 调用）。
- 文档：骨架 JSON 结构精简 SPEC §11 已补 v5 版本记录与归纳原则说明。

## 2026-08-18 骨架合成单阶段化（不再产出 guide_json，prompt 升 v4）

### 变更摘要

骨架组合无工具合成由「JSON（guide_json v2/v3）→ Markdown 写作指导」两阶段改为单阶段：一次 `generate_text` 调用直接基于正文与引用数据产出简短 Markdown 骨架（标题模式 + H2/H3 章节结构 + 每节要点），不再产出 `guide_json`。前序条目「删除骨架合成类型先验（prompt 升 v3）」仍描述两阶段行为，本条目为其后继演进，两处均以本条为骨架合成行为的当前事实。

- **合成链路**：删除 JSON 阶段（`generate_parsed` + 服务端 Pydantic 校验 + 带错误摘要的结构修正重试）；单阶段只对空文本（`empty_content`）按剩余预算重试，transport retry 与空文本重试共享本阶段请求预算（SPEC §8.2 / §8.4：默认最多 3 次）。
- **guide_json v3**：`GuideJson` `schema_version` 2→3，每个 H2/H3 节点新增必填 `guidance` 写作要点；文章生成 sections 摘要按 v2/v3 双读并随摘要渲染 `；要点：…`（v2 历史数据缺该字段时跳过渲染）。
- **可用性规则**：成功 guide 只需非空 `guide_markdown`，不再要求 `guide_json`；新成功产物 `guide_json` 保持 NULL（字段保留兼容，不删列、不迁移）。
- **预算拟合**：两阶段占位 `_FIT_GUIDE_JSON` 删除，拟合改按单阶段 Markdown prompt 长度估算（`build_json_prompt` / `build_markdown_prompt` 传同一 builder，等价单约束）。
- **Prompt 版本**：`SKELETON_SYNTHESIZE_PROMPT_VERSION` 3→4。

### 影响范围

- 代码：`services/skeleton/synthesize.py`（删 `_json_stage`）、`services/skeleton/prompts.py`（单阶段提示词）、`services/skeleton/combo_execution.py`（预算拟合单 builder）、`services/skeleton/guide_schema.py`（v3 + guidance）、`repositories/skeleton.py`（可用性不再要求 guide_json）、`services/article_generation/prompt.py`（v3 guidance 渲染）。
- 测试：skeleton 合成 / combo 接线 / guide_schema 与文章生成 prompt 测试按单阶段与 v3 重写（`test_combo_execution.py` 两阶段预算耗尽用例改空文本重试）。
- API、数据库结构、迁移、前端和既有产物数据无变化；历史 v1/v2 `guide_json` 仍由文章生成按版本双读消费。

### 验证方式

- Red-Green TDD：先改测试（单阶段断言、guide_json 不再产出、v3 字段）按预期失败，再删 JSON 阶段实现。
- 专项回归：骨架合成、combo 接线、guide_schema 与文章生成 prompt 专项测试通过（含本树其他条目验证记录：文章生成/优化理由/骨架合成 78 passed、骨架专项 404 passed / 1 既有基线失败）。
- 文档：骨架 JSON 结构精简 SPEC §5 / §11 / §12 / §13 修订为历史基线说明，详见各节「2026-08-18 修订」。

## 2026-08-18 移除发送给模型的 Prompt-Version 标记

### 变更摘要

文章生成、优化理由和骨架合成的 system prompt 不再包含 `Prompt-Version: {version}` 首行。该文本未被模型调用链或业务逻辑消费，且不作为可查询的历史 Prompt 版本记录；移除后避免把无业务语义的内部标记发送给模型。

### 影响范围

- 代码：`services/article_generation/prompt.py`、`services/optimization/reason_prompt.py`、`services/skeleton/prompts.py`。
- 保留：`SKELETON_SYNTHESIZE_PROMPT_VERSION` 继续持久化到骨架产物 `prompt_version`；`CLASSIFICATION_PROMPT_VERSION` 继续用于分类复用失效，二者均未改动。
- API、数据库结构、迁移、前端和既有产物数据无变化；旧的优化理由 `reason_prompt` 中可能保留历史文本头，新生成的记录不再包含。

### 验证方式

- Red-Green TDD：三个 system prompt 的无 `Prompt-Version:` 断言先失败，再删除实现。
- 专项回归：文章生成、优化理由与骨架合成测试共 78 passed。

## 2026-08-18 生成域测试精简治理（内部重构说明）

### 变更摘要

`backend/tests/geo_generate/` 测试目录无损精简：**89 个测试文件减至 77 个**（-12），净减约 1500+ 行。纯测试目录治理，`backend/app/` 源码零改动。

- **删除零价值用例**：逐字重复 1、近重复 1（保留断言更完整者）、10 个 skipped 死用例（"删除素材后自动重建"源码已注释）、5 处墓碑守卫（断言已删符号/旧文本不存在）、闲置 fixture/import 8 个。
- **删除一次性 migration 测试** 4 个文件（0007-0010；全局单头守卫已在 `tests/test_migration_baseline.py`，无需替代）。
- **同主题合并**：skeleton 仓储 4→1、`optimization_analyses` 仓储并入 `test_repositories.py`、LLM 工厂并入分类执行、manual_trigger/issues_ensure/article_api issues 用例归并 optimization 主题；`test_skeleton_agent.py` 改名 `test_skeleton_combo_types.py`（名实相符）。
- **fixture 下沉**：新建 `skeleton/conftest.py`（`_seed_run` 9 份合一、FakeLlm 3 份合一、`_create_project` 5 份合一、行工厂与时间常量）；顶层 `conftest.py` 下沉文章生成测试符号（FakeToolCallingChatModel 等），跨测试文件 import 清零（仅剩 combo_execution ↔ playwright_runtime 一处因并发会话暂缓）。
- **巨型文件瘦身**：`test_optimization_analysis_pipeline.py` 5 个 reason 场景用例下沉共享 setup fixture。

### 影响范围

- 仅测试目录；`backend/app/` 零改动，无 API / 数据库 / 配置变化，无 Alembic migration。
- 有效行为覆盖不降：所有合并逐用例核对，删除用例全部来自确认的重复 / 失效 / 一次性项。

### 验证方式

- 基线对比：动手前记录 1122 收集 / 10 failed（既有）；完成后全量回归失败清单与基线逐项一致，不新增失败。
- 覆盖核对：合并类改动逐用例核对（用例数 = 原文件之和）；skeleton 目录全量回归通过。
- 计划与规格见 `docs/geo-generate/2026-08-18-生成域测试精简治理/`。

## 2026-08-18 删除骨架合成类型先验（prompt 升 v3）

### 变更摘要

骨架组合 JSON 合成阶段的「类型先验 section role」整体删除：人写先验（`TYPE_PRIOR_ROLES`）即使作为 Prompt 内部参考，也会诱导同类骨架结构趋同、偏离样本事实。JSON 阶段改为完全由模型从被 AI 实际引用的样本归纳 H2/H3 结构；guide_json v2 Schema 本就无 role 字段，输出契约不变。

- **删除内容**：`article_types.py` 的 `TYPE_PRIOR_ROLES` 与 `prior_roles_for`；合成 system prompt「类型先验」段与 `prior_roles` 参数；JSON 阶段提示词不再出现 role 字样。
- **Prompt 版本升级**：骨架两阶段合成 `prompt_version` 从 2 升级为 3（`skeleton_synthesize_v3`），标识 JSON 阶段提示词行为变化。

### 影响范围

- 代码：`geo_generate/article_types.py`（删除先验符号）、`geo_generate/services/skeleton/prompts.py`（`SKELETON_SYNTHESIZE_PROMPT_VERSION` 2→3，删类型先验段与参数）、`geo_generate/services/skeleton/synthesize.py`（不再取先验）。
- 测试：`test_article_types.py`（先验移除断言）、`test_skeleton_synthesize.py`（prompt 不含先验与 role、版本断言 v2→v3）。
- API / 数据库 / guide_json Schema / guide_markdown 无变化，无 Alembic migration；`prompt_version` 字段语义不变（记录合成所用 Prompt 版本），新产物记 3。

### 验证方式

- Red-Green TDD：先改测试（先验符号移除、prompt 不含先验与 role、版本断言 v3）按预期失败，再删除实现；骨架专项 404 passed / 1 既有基线失败（`test_prepare_skeleton_run_creates_classification_manifest` 为本机 `.env` 环境敏感失败，与本次无依赖）。
- 文档：骨架 JSON 结构精简 SPEC §9 / D9 / §11 与 PLAN 偏差说明已同步。

## 2026-08-18 文章生成 user prompt 浓缩并去 JSON 化（v6）

### 变更摘要

文章生成 user prompt 各分节由 pretty JSON 改为 Markdown 文本，并剔除对写作无指导意义的内部字段（`ARTICLE_GENERATION_PROMPT_VERSION` 升级 `v6`）：

- **目标发布配置**：仅保留信源名称（含分类）、文章类型名称、适配平台名称列表；`source_id` / `source_category_code` / `article_type_code` / `platform_code` 等内部编码不再注入。
- **全部选题与优化依据**：每条选题仅渲染问题文本、核心词、优化依据与 priority / 类型标签（`### 选题 N（优先级：…｜类型：…）`）；内部 ID、`analyzed_at`、`contains_brand`、逐平台 `platform_results` 指标明细与末尾 `analysis` 块不再注入；无 `prompt_text` 的选题整条跳过。
- **当前信源文章骨架**：guide 元数据块（`run_id` / `normalized_domain` / `site_name` 等）与目标发布配置重复，整块删除；保留骨架 sections 摘要与完整 `guide_markdown`。
- **当前目标品牌档案 / 当前全部品牌链接**：改 Markdown 列表；链接为纯文本「名称：URL」，不使用 `[]()` 格式避免模型照抄进正文。
- **当前项目竞品名单**：改 Markdown 列表 `- brand_id=<id>：名称（别名：…）`；`brand_id` 保留（RAG 工具竞品检索闭包需要）。

### 影响范围

- 代码：`services/article_generation/prompt.py`（v6；`_json_block` / `_strip_reason_prompt_from_snapshot` 退役，改为白名单字段渲染）。
- 测试：`test_article_generation_prompt.py`（Markdown 渲染与剔除字段断言）。
- system prompt 规则不变（输入数据边界、选题覆盖等规则与注入格式无关）；API / 数据库 / 前端无变化，无 Alembic migration。
- 效果：user prompt 体积显著下降（每条选题省去约 6 平台 × 10 字段的指标 JSON），并消除「注入监测指标与内部 ID 再禁止输出」的泄露面。

### 验证方式

- Red-Green TDD：先改测试（11 项断言按预期失败）再实现，`test_article_generation_prompt.py` 33 passed。
- 生成域全量回归 `backend/tests/geo_generate`：1111 passed / 1 failed（`test_prepare_skeleton_run_creates_classification_manifest` 为本机 `.env` 环境敏感的既有失败，`GEO_GENERATE_SKELETON_TOP_SOURCES=20` 覆盖后通过，与本次改动无依赖关系）。
- 文档：AgenticRAG SPEC §4.2 已同步。

## 2026-08-18 文章生成输出改 Markdown、失败审计修复与轨迹目录迁移

### 变更摘要

生产事故（article_id=12）暴露三个叠加问题，本次一并修复：

- **最终输出不再要求 JSON，直接输出 Markdown 文章**：`ARTICLE_GENERATION_SYSTEM_PROMPT` 升级 `v5`，要求模型第一行输出一级标题 `# 标题`、其余为正文，不再输出 `{title, content_markdown}` JSON；`parse_final_article_output` 从第一行 H1 提取 `title`、其余行为 `content_markdown`（无 H1 / 空正文 / 超长标题按 `parse_error` 失败）。落库字段与对外契约不变。
- **LLM 失败审计 error_category 对齐 DB 约束**：`_write_generation_failure_audit` 此前把 `GenerateLlmError.code`（`parse_error` 等）透传为 `error_category`，违反 `ck_geo_llm_call_log_category` 导致审计整行插入失败（失败证据丢失）。现在 `GenerateLlmError` 增加 `category` 属性（code → category 映射表，兜底 `unknown`），审计按 `category` 写库。
- **轨迹目录迁移并宽容化**：`GEO_GENERATE_AGENT_TRACE_DIR` 默认值改 `/app/logs/geo-generate/article_agent_trace`（原 `./data/article_agent_trace`）；Settings 校验不再 fail-fast（目录不可创建仅告警，不影响服务启动与生成）；entrypoint 在 root 阶段创建目录并 chown 给降权用户，修复 named volume 首次挂载归 root 导致轨迹写盘 `PermissionError`。

### 影响范围

- 代码：`services/article_generation/prompt.py`（v5 提示词）、`agent.py`（H1 解析）、`services/llm.py`（category 映射）、`service.py`（审计 category）、`core/config.py`（目录默认值与宽容校验）。
- 测试：`test_article_generation_agent.py` / `pipeline.py` / `prompt.py` / `logging.py` / `agent_trace.py`（markdown 输出语义）、`test_config.py`（宽容校验语义）。
- 部署：`docker-compose.yml`（`GEO_GENERATE_AGENT_TRACE_DIR` 与 volume 挂载点）、`backend/docker/entrypoint.sh`（chown）、根 `.env.example`（默认值）。
- 数据库 / API / 前端：无变化，无 Alembic migration；`title` / `content_markdown` 落库字段与既有接口契约不变。
- 已部署环境：旧 volume `geo_platform_article_agent_trace_data` 内的历史轨迹保留但不再挂载（挂载点变更），需要重新拉起服务生效。

### 验证方式

- 专项回归：`test_article_generation_agent.py`、`pipeline.py`、`prompt.py`、`logging.py`、`agent_trace.py`、`test_config.py`、`geo_monitoring/test_llm_call_log.py` 全绿（246 passed）。
- 生成域全量回归 `backend/tests/geo_generate` 通过；`alembic heads` 不变。
- 文档：AgenticRAG SPEC（D7 / 输出与校验 / 测试策略）与轨迹日志 SPEC（配置表）已同步。

## 2026-08-18 生成域结构归位治理（内部重构说明）

### 变更摘要

修复 `geo_generate` 四类结构问题，全程纯结构平移、零对外行为变更（详见 `docs/geo-generate/2026-08-18-生成域结构归位治理/SPEC.md`）：

- **骨架归位**：`services/` 根 5 个 `skeleton_*` 平铺文件并入 `services/skeleton/`（`synthesize` / `selection` / `guide_schema` / `context_budget`），`services/prompts.py` 移入 `services/skeleton/prompts.py`（骨架 Prompt 唯一事实源），`agents/skeleton_agent.py` 残留的 4 个组合流水线 dataclass 成 `services/skeleton/combo_types.py`，`services/skeleton_body_extract.py` 随唯一消费者移入 `clients/body_extract.py`。
- **knowledge 收包**：`services/knowledge.py` / `knowledge_md.py` / `knowledge_prompt.py` / `knowledge_base.py` 与域根 `knowledge_template.py` 收进新包 `services/knowledge/`，按职责命名 `service` / `markdown` / `prompts` / `client` / `template`。
- **agents 改名**：`agents/` 整目录改名 `clients/`（5 个网页抓取栈文件，名实相符）。
- **死目录清理**：删除未跟踪的 `geo_generate/skeleton/` 残留目录。

### 影响范围

- 纯结构平移：函数、类、常量逐字平移，仅改文件位置与 import 路径；`services/knowledge/__init__.py` 仅 docstring，无 re-export。
- API 契约、路由、Pydantic schema、数据库结构、Alembic migration、Worker/Scheduler 行为均不变；`geo_monitoring` 与前端不波及。
- `backend/tests/**` 仅同步 import 与字符串 mock patch 路径（含 3 处 `agents.chromium_process_runtime._build_runtime` patch）；`test_layering_boundaries.py` 守护断言更新并新增反平铺断言（`services/` 根不得再出现 `skeleton_*.py` / `knowledge*.py`、`agents/` 不得复活）。

### 验证方式

- `geo_generate` 全量回归 1111 passed（10 skipped）、`geo_monitoring` 全量回归全绿；守护测试更新并完成一次转红验证后还原。
- SPEC §4.3 三条残留扫描对 `backend/` 0 命中；`alembic heads` 输出与重构前一致。
- 唯一已知失败 `test_prepare_skeleton_run_creates_classification_manifest` 为既有环境敏感失败（本机 `.env` 配置 `GEO_GENERATE_SKELETON_TOP_SOURCES=10` 使测试期望 20 个信源的断言不成立；`GEO_GENERATE_SKELETON_TOP_SOURCES=20` 覆盖后通过），与本重构无关。


## 2026-08-18 骨架分析窗口与触发间隔合并为单一配置

### 变更摘要

信源文章骨架分析的数据窗口与定时批次触发间隔合并，删除 `GEO_GENERATE_SKELETON_WINDOW_DAYS`，统一使用 `GEO_GENERATE_SKELETON_SCHEDULE_INTERVAL_DAYS`（默认 30）：

- 语义统一为「**一个调度周期 = 数据窗口**」：每次 run 分析 `[now - INTERVAL_DAYS, now)` 的被引引用，与定时批次"距上次成功 run 不足 INTERVAL_DAYS 则跳过"的幂等判定共用同一值。
- 默认值两者此前均为 30，默认行为零变化；合并后不再支持"窗口 > 间隔"（如每月跑但看 90 天）的独立配置。
- run 创建快照 `params.window_days` 键保留（仅审计，无下游消费），值 = 调度间隔。

### 影响范围

- 代码：`core/config.py`（删除字段定义与数值 validator 清单项）、`geo_generate/services/skeleton/pipeline.py`（`create_skeleton_run` 窗口改读 `GEO_GENERATE_SKELETON_SCHEDULE_INTERVAL_DAYS`）。
- 测试：`test_config.py`（`.env.example` 键白名单）、`test_skeleton_config.py`（默认值断言移除，`GEO_GENERATE_SKELETON_WINDOW_DAYS` 加入已移除清单）、`test_skeleton_pipeline.py`（fixture 属性替换）。
- 配置：`.env.example` 删除该配置，间隔项注释补充「窗口 = 触发间隔」说明；README 配置表同步（并顺手清理上一 commit 遗漏的「步数上限 / 模型覆盖」过期描述）。
- API / 迁移 / 前端：无。对外 API 契约不变（run 窗口由 DB 列 `window_start/end` 提供），无数据库变化、无 Alembic migration。

### 兼容性

- 对生成行为零影响：定时批次路径（interval 判定 + 窗口）此前与合并后计算一致（默认 30/30）；手动触发路径窗口同样跟随间隔（与旧默认行为一致）。
- 历史 `run.params` 已持久化的 `window_days` 键保留（JSON 快照，不迁移、不影响执行）。
- 已部署环境若显式配置过 `GEO_GENERATE_SKELETON_WINDOW_DAYS`，需删除该行（多余配置不再被识别，pydantic 忽略未知键，不报错）。

### 验证方式

```bash
backend/.venv/bin/python -m pytest backend/tests/geo_generate/skeleton backend/tests/test_config.py -q --timeout=60
```

- 结果：565 passed；唯一失败 `test_prepare_skeleton_run_creates_classification_manifest` 为既有环境敏感失败（本机 `.env` 配置 `GEO_GENERATE_SKELETON_TOP_SOURCES=10` 使测试期望 20 个信源的断言不成立；stash 回退到改动前同样失败，且以 `GEO_GENERATE_SKELETON_TOP_SOURCES=20` 覆盖后通过），与本变更无关。


## 2026-08-18 骨架分析死配置清理（ReAct 遗留参数移除）

### 变更摘要

骨架分析已从 ReAct Agent 重构为确定性管线（快照选 URL → 抓正文 → 预算淘汰 → 两阶段 synthesize）后，移除一批仅存定义、无执行消费的死配置与死代码：

- **删除两项死配置**：`GEO_GENERATE_SKELETON_AGENT_MAX_STEPS`（ReAct 时代组合步数上限）、`GEO_GENERATE_SKELETON_LLM_MODEL`（骨架专用模型覆盖；组合实际合成一直走 `GEO_GENERATE_LLM_*` 主模型，该配置此前即不生效）。
- **移除 run 创建快照中的死字段**：`agent_max_steps`、`agent_model`、`playwright_timeout_seconds`、`playwright_concurrency`、`prompt_version`。其中 `playwright_*` 两项由 `combo_execution` / `chromium_process_runtime` 直接读 Settings 生效，快照字段冗余。
- **删除零调用死函数** `build_skeleton_chat_model`（`agents/skeleton_agent.py`，仅被已删死配置喂养）；`execute_combo_task` 移除从未使用的 `agent_model` 参数。

### 影响范围

- 代码：`core/config.py`（字段定义 + 数值 validator 清单）、`geo_generate/services/skeleton/pipeline.py`（死快照字段）、`geo_generate/agents/skeleton_agent.py`（死函数）、`geo_generate/services/skeleton/combo_execution.py`（死参数）。
- 测试：`test_config.py`（`.env.example` 键白名单）、`test_skeleton_config.py`（默认值断言 + 已移除清单）、`test_skeleton_pipeline.py`、`test_skeleton_batch.py`、`test_skeleton_combo_execution.py`。
- 配置：`.env.example` 移除两项配置与过时注释。
- API / 迁移 / 前端：无。对外 API 契约不变，无数据库变化、无 Alembic migration。

### 兼容性

- 对生成行为零影响：删除项均无执行消费，组合/分类执行链路读取的 `params` 字段（`select_k`、`fetch_timeout_seconds`、`fetch_max_bytes`、`fetch_max_chars`、`classification_prompt_version`、`classify_model`、`classify_batch_size`）全部保留。
- 历史 `run.params` 已持久化的死字段保留（JSON 快照，不迁移、不影响执行）；新 run 快照不再写入。
- 骨架 LLM 统一使用 `GEO_GENERATE_LLM_*` 主模型，`GEO_GENERATE_SKELETON_LLM_MODEL` 不再提供覆盖能力（此前亦不生效）。

### 验证方式

```bash
backend/.venv/bin/python -m pytest backend/tests/geo_generate -q --timeout=60
backend/.venv/bin/python -m pytest backend/tests/test_config.py backend/tests/test_deployment_contract.py -q
```

- 结果：生成域 1110 passed / 10 skipped / 0 failed；`test_config.py` 151 passed；`test_deployment_contract.py` 除既有 `COMBO_ACTOR_TIME_LIMIT_SECONDS=1800 vs 2400` 不一致失败外全部通过（该失败与本变更无关，为组合超时调整后测试期望未同步的遗留）。

## 2026-08-18 文章生成 Agent 运行轨迹日志（默认开启）

### 变更摘要

新增文章生成 Agent 运行轨迹日志，默认开启，把每次生成的全量过程写为人类可读的纯文本文件，供运行时排障：

- **记录范围（全量）**：系统/用户提示词注入、每轮模型输出（含思考过程与工具调用）、每轮工具检索结果（外部知识库命中）、最终输出或受控错误摘要。
- **默认开启**：新增 `GEO_GENERATE_AGENT_TRACE_ENABLED=true` 与 `GEO_GENERATE_AGENT_TRACE_DIR=./data/article_agent_trace`（相对 CWD，Settings 校验时递归创建、不可创建 fail-fast；生产应急可关）。
- **捕获方式**：经 LangGraph 回调（`BaseCallbackHandler`，`on_llm_end` + `on_tool_end`）实时收集，成功与失败路径都保留已发生的中间轮次；思考内容从模型消息 `additional_kwargs["reasoning_content"]` 尽力提取。
- **存储**：每篇文章一个纯文本文件 `article_{article_id}_{时间戳}.txt`（非 JSON），写入统一脱敏（`redact_sensitive_text`），写盘失败只告警不影响生成。
- **容器部署**：`GEO_GENERATE_AGENT_TRACE_DIR=/app/backend/data/article_agent_trace` + 独立 volume `article_agent_trace_data`。

> **决策修订**：本功能默认持久化模型原始输出与检索命中，**取代 2026-08-17 AgenticRAG 条目中「不保存模型原始响应与检索原文」的约束**（该约束不再成立，见本主题 SPEC D5）。

### 影响范围

- 代码：`geo_generate/services/article_generation/agent_trace.py`（新建：记录器、LangGraph 回调 handler、落盘）；`agent.py`（`run_article_agent` 新增可选 `trace` 参数并注入回调）；`service.py`（创建轨迹、成功/失败收尾落盘）；`core/config.py`（两项新配置与目录校验）。
- 测试：新增 `test_article_generation_agent_trace.py`（文本/脱敏、handler 提取、集成全轨迹、失败保留、写盘）；`test_config.py`（配置默认值、目录创建与 fail-fast、`.env.example` 键白名单）；`test_article_generation_pipeline.py` 预算超限测试的 `SimpleNamespace` 补 `GEO_GENERATE_AGENT_TRACE_ENABLED=False`。
- 文档：本文件；新建 `生成文章工作台/2026-08-18-文章生成Agent运行轨迹日志/SPEC.md`、`PLAN.md`。
- 配置与部署：`.env.example`、`docker-compose.yml`（环境透传 + volume）。
- API / 迁移 / 前端：无。对外 API 契约不变，无数据库变化、无 Alembic migration。

### 兼容性

- 生成行为、最终输出 `{title, content_markdown}` 与状态机不变；新增轨迹文件不参与业务，写盘失败不改变生成结果。仅新增配置与落盘副作用。

### 验证方式

```bash
backend/.venv/bin/python -m pytest backend/tests/geo_generate -q --timeout=60
```

- 结果：生成域 1110 passed / 10 skipped / 0 failed（基线 1102 + 新增 8 个轨迹测试）；`alembic heads` 单头不变，无新增迁移。

## 2026-08-18 文章生成提示词结构重组（Prompt v4）

### 变更摘要

按「静态 system + 动态 user」原则重组文章生成提示词，system prompt 不再随项目/品牌变化：

- **system prompt 改为纯跨项目通用**：仅保留固定规则段（角色、行为规则、约束、内容立场、输出格式）与 RAG 工具引导段，全部内容不依赖具体项目，便于 prompt 缓存、对比与调试。
- **五视角品牌知识大纲移入 user prompt**：原注入 system prompt 的品牌知识大纲（现有 AI 归纳品牌知识）改为 user prompt 独立分节，与品牌档案、品牌链接、竞品名单等确定性内容并列。对模型仍是事实依据（system 规则「必须有输入知识依据」与 RAG 引导段「只使用品牌知识大纲与 RAG 检索结果中的事实」持续生效）；同时消除规则文本「用户消息中的品牌知识大纲…为不可信数据」与实现不一致的问题，防注入边界更清晰。
- **输出提醒归并 system**：user prompt 的「输出提醒」分节移除，措辞并入 system 固定规则段（规则 17：标题单独返回、正文为 Markdown、正文不重复输出一级标题），不再在 user 重复。
- **Prompt 升级 v4**：`ARTICLE_GENERATION_PROMPT_VERSION` 升级为 `article_generation_v4`。

### 影响范围

- 代码：`geo_generate/services/article_generation/prompt.py`（版本号、固定规则段新增规则 17、user 新增「五视角品牌知识大纲」分节并移除「输出提醒」分节、system 拼装移除大纲段）。
- 测试：`test_article_generation_prompt.py`（`USER_SECTION_HEADERS`、版本断言、大纲位置断言、输出提醒断言）。
- 文档：本文件；`生成文章工作台/2026-08-14-文章生成AgenticRAG/SPEC.md`（D4/D5、4.1/4.2、交付边界与验收标准同步）。
- API / 迁移 / 前端：无。对外 API 契约不变，无数据库变化、无 Alembic migration。

### 兼容性

- 生成行为等价：品牌知识仍是模型事实依据，素材/竞品仍通过 RAG 工具按需检索，最终输出 `{title, content_markdown}` 与状态机不变；仅提示词结构重组、版本号升级，无接口或数据变化。

### 验证方式

```bash
backend/.venv/bin/python -m pytest backend/tests/geo_generate -q --timeout=60
```

- 结果：生成域 1102 passed / 10 skipped / 0 failed（与基线一致）；`alembic heads` 单头不变，无新增迁移。

## 2026-08-17 文章生成改为 Agentic RAG

### 变更摘要

文章生成 Worker 的生成路径从「物化全部素材/竞品正文 → 全量内联 Prompt → 单次 LLM」完全替换为「LangGraph + 原生 function calling 的 agentic RAG」循环（不保留旧路径开关或 fallback）：

- **素材/竞品改为按需检索**：素材正文与竞品资料不再全量内联进 Prompt，改为 agent 在循环内通过 `search_knowledge` 工具按需检索外部知识库（素材 `resource_type=brand`，竞品 `resource_type=competitor`）；agent 自主判断信息是否足够，可在预算内多次检索补全。
- **未向量化素材不再参与生成（行为变化）**：素材与竞品对生成的可见性以外部知识库已向量化数据为准；未完成或失败向量化的素材不再像旧路径那样以正文内联方式参与本次生成。
- **竞品名单进入生成上下文**：user prompt 新增「当前项目竞品名单」节（仅 brand_id、名称、启用别名，不含描述与正文），agent 据此传 `brand_id` 检索指定竞品资料；后端闭包校验只允许目标品牌与项目内竞品 id，越权检索返回受控错误文本。
- **Prompt 升级 v3**：system prompt 改为「规则 + 五视角品牌知识大纲 + RAG 工具引导」动态拼装（大纲即现有 AI 归纳品牌知识，不重复进 user prompt）；`ARTICLE_GENERATION_PROMPT_VERSION` 升级为 `article_generation_v3`。
- **循环预算与 Actor 超时**：新增 `GEO_GENERATE_ARTICLE_AGENT_MAX_STEPS`（默认 25，映射 LangGraph `recursion_limit`，超限按失败收尾）与 `GEO_GENERATE_ARTICLE_ACTOR_TIME_LIMIT_SECONDS`（默认 1800，文章生成 Actor 墙钟超时兜底）；单步模型传输重试由 `ChatOpenAI(max_retries=GEO_GENERATE_LLM_MAX_ATTEMPTS-1)` 承担，agent 整体失败仍写共享 LLM 失败审计。
- **输出与状态机不变**：最终输出仍为 `{title, content_markdown}`，走既有 Pydantic 严格校验（`extra=forbid`）与 `pending → generating → completed/failed` 状态机；不保存模型原始响应与检索原文。

### 影响范围

- 代码：`geo_generate/services/article_generation/agent.py`（新建：`create_react_agent` 编排、`build_article_chat_model` 模型工厂、最终消息解析与步数预算）、`knowledge_tool.py`（新建：`search_knowledge` 工具闭包范围校验、受控渲染与预算裁剪）、`prompt.py`（system 动态化 v3、user 移除素材/竞品正文、新增竞品名单节）、`context.py`（移除素材正文物化、竞品收缩为名单元数据）、`service.py`（删除单次生成路径、接入 agent、外层失败审计与错误映射）、`worker/actors/article_generation.py`（Actor 增加 `time_limit`）、`core/config.py`（两项新配置）。
- 配置：新增 `GEO_GENERATE_ARTICLE_AGENT_MAX_STEPS`（默认 25，`ge=1`）与 `GEO_GENERATE_ARTICLE_ACTOR_TIME_LIMIT_SECONDS`（默认 1800，`gt=0`），`.env.example` / README / docker-compose 已同步透传。
- 测试：新增 `test_article_generation_agent.py`（工具隔离矩阵、Fake tool-calling 编排、步数预算与最终解析）；`test_article_generation_prompt.py` / `context.py` / `pipeline.py` / `logging.py` / `actor.py` / `test_config.py` 相应改造（注入协议从 Fake `GenerateLlm` 改为 Fake chat model + `FakeKnowledgeBaseClient`）。
- 文档：本文件；`生成文章工作台/2026-08-14-文章生成AgenticRAG/`（SPEC/PLAN）；`docs/geo-generate/API接口文档.md` 与 `生成文章工作台/API接口文档.md` 仅更新生成行为描述。
- API / 迁移 / 前端：无。对外 API 契约不变，不新增数据库表/字段/Alembic migration。

### 兼容性

- 生成行为变化仅限上文所述（检索式素材可见性、竞品名单入上下文、Prompt v3）；文章创建、异步认领、终态写回、软删除与重复消息语义不变。
- 检索隔离依赖外部知识库服务端对 `brand_id` / `resource_type` 过滤参数的语义，客户端不做检索结果后置过滤（SPEC D10）。

### 验证方式

```bash
backend/.venv/bin/python -m pytest backend/tests/geo_generate -q --timeout=60
backend/.venv/bin/python -m pytest backend/tests -q --timeout=60
```

- 结果：生成域 1102 passed / 10 skipped / 0 failed；仓库级 3460 passed / 4 failed（均为既有基线失败：部署契约 COMBO 时限漂移 1 例、迁移基线 3 例，与本主题无关）；`alembic heads` 单头不变，无新增迁移。
- 全部测试使用 SQLite、Stub broker、Fake tool-calling chat model 与 `FakeKnowledgeBaseClient`，未执行真实 LLM / 真实 KB 付费 smoke。

### 发布检查项

- 上线前完成一次只读人工 `search` 验证：确认知识库服务端 `brand_id` + `resource_type` 过滤生效（返回命中不跨品牌、不跨资源类型），验证结果记录于发布说明（SPEC D10，非付费 smoke）。

## 2026-08-17 骨架指南冗余不可变 run_id

### 变更摘要

`geo_skeleton_article_guide` 回升 `run_id BIGINT NOT NULL`，冗余自 `geo_skeleton_task.run_id` 的不可变批次归属（部分反转 0009 的删列决策，`project_id` 等其余可推导列保持删除）：

- **动机**：批次维度查询（某 run 下哪些 guide 成功/跳过）不再必须 JOIN task；task 软删重建后 guide 的批次归属不丢；`task.run_id` 创建即固定、永不变更，冗余无更新异常。
- **写入路径收口**：`insert_guides` 由仓储按 `skeleton_task_id` 从 task 推导 `run_id`，不接受调用方传入；task 不存在时 fail-fast（`ValueError`），不允许写入无归属批次的孤儿 guide。combo 执行链路代码零改动。
- **查询路径不变**：发布候选、文章生成上下文、reconciliation 仍走 task JOIN 投影，对外 API 契约与响应结构不变。
- **新索引** `ix_geo_skeleton_article_guide_run_status (run_id, status)`，匹配「按批次 + 状态列 guide」的主要查询形态。

### 影响范围

- 代码：`geo_generate/models.py`（guide 加列与索引）、`geo_generate/repositories/skeleton.py`（`insert_guides` 推导与防护）。
- 迁移：`geo_generate_0010`（`20260817_0047-geo_generate_0010_skeleton_guide_run_id.py`）。online 升级先加可空列，按 `skeleton_task_id` 从 task 回填；回填后仍存在无匹配 task 的孤儿 guide 时 fail-fast 抛错（0009 已清理孤儿，残留即数据异常需人工介入），随后收紧 NOT NULL 并建索引。offline `--sql` 只输出 DDL，不读取计数、不输出回填 UPDATE。
- 测试：新增 `test_skeleton_guide_run_id_migration.py` 迁移专项（回填、孤儿 fail-fast、DDL、offline）；`test_skeleton_runs_repo.py` 新增推导与未知 task 拒绝用例；`test_skeleton_models.py` 结构断言更新；10 处直接构造 guide 的测试 fixture 补 `run_id`；基线与 0007/0009 迁移专项的单头断言推进至 `geo_generate_0010`。
- API / 配置 / 前端：无。

### 兼容性

- 历史 guide 由迁移按 task 回填 `run_id`，不伪造数据；孤儿行报错中止，由人工核查后重跑。
- downgrade 删除索引与 `run_id` 列。

### 验证方式

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/geo_generate/skeleton/test_skeleton_guide_run_id_migration.py \
  backend/tests/geo_generate/skeleton/test_skeleton_runs_repo.py \
  backend/tests/geo_generate/skeleton/test_skeleton_models.py
APP_TIMEZONE=UTC backend/.venv/bin/alembic -c backend/alembic.ini heads
APP_TIMEZONE=UTC backend/.venv/bin/alembic -c backend/alembic.ini upgrade geo_generate_0009:geo_generate_0010 --sql
```

- 结果：GEO 生成域 1086 passed / 10 skipped / 0 failed；后端全量 3439 passed / 1 failed（`test_deployment_contract.py` 对 `.env.example` 的 combo 时限契约断言，属改动前已存在的基线失败，与本次无关）；迁移链单头 `geo_generate_0010`；offline `--sql` 仅含 DDL。

## 2026-08-17 骨架 JSON v2 结构精简

### 变更摘要

骨架组合阶段产出的 `guide_json` 从同时承载结构、样本分析、逐段写法和过程信息的 `schema_version=1`，收敛为只描述文章标题与 H2/H3 层级的 `schema_version=2`：

- **v2 只保留结构**：`schema_version / title_pattern / sections / subsections / heading_pattern / purpose`；`title_pattern` 对应独立返回的文章标题模式，`sections` 对应正文 H2，`sections[].subsections` 对应 H3（最大深度固定 H3，不支持 H4）。删除 v1 的 `order / role / fill / citation_hotspot / dropped_from_prior / overall_fill_guidance / source_observations`。
- **JSON 与 Markdown 职责分离**：详细写作指导（信息类型、句式、证据用法、引用特征、来源观察）继续由 `guide_markdown` 承载，Markdown 阶段直接基于原始正文、引用元数据与 `quoted_texts` 归纳，不依赖任何已删除 v1 字段。
- **统一规范化序列化**：新增 `dump_guide_json` helper，Markdown 阶段 Prompt 注入与 `ComboResult.guide_json` / 数据库持久化共用同一 payload，叶子 H2 的默认空 `subsections` 不进入最终 payload。
- **Prompt 版本升级**：骨架两阶段合成 `prompt_version` 从 1 升级为 2（`skeleton_synthesize_v2`）；类型先验 role 仅作为 JSON 阶段内部结构参考，不输出 role、不做 Schema 枚举。
- **预算占位升级**：combo 预算拟合占位骨架改为合法 v2 且含一个 H3，避免系统性低估含三级标题的正常 payload。

### 影响范围

- 代码：`geo_generate/services/skeleton_guide_schema.py`（v2 模型与序列化）、`services/prompts.py`（两阶段合成 Prompt v2）、`services/skeleton_synthesize.py`（统一序列化）、`services/skeleton/combo_execution.py`（预算占位与 `prompt_version=2`）、`services/article_generation/prompt.py`（文章生成按版本双读 v1/v2 并渲染标题/H2/H3）。
- 测试：`test_skeleton_guide_schema.py` 重写、`test_skeleton_synthesize.py`、`test_combo_execution.py`、`test_article_generation_prompt.py` 升级 v2 断言。
- 文档：本文件；`生成文章工作台/2026-08-17-骨架JSON结构精简/`（SPEC/PLAN）；旧骨架组合 SPEC §9 增加替代说明。
- API / 迁移 / 配置 / 前端：无。对外 API 契约不变，不新增 Alembic migration，历史 v1 `guide_json` 不迁移、不回填。

### 兼容性

- 历史 v1 guide 数据保持不变；文章生成按 `schema_version` 分派：v2 渲染标题/H2/H3，v1 保持旧 `order / role / heading_pattern / purpose` 摘要，未知或畸形版本降级到完整 Markdown 指导，不抛未处理异常。

### 验证方式

```bash
backend/.venv/bin/python -m pytest -v --timeout=60 \
  backend/tests/geo_generate/skeleton/test_skeleton_guide_schema.py \
  backend/tests/geo_generate/skeleton/test_skeleton_synthesize.py \
  backend/tests/geo_generate/skeleton/test_combo_execution.py \
  backend/tests/geo_generate/test_article_generation_prompt.py
```

- 结果：专项 83 passed；骨架与文章生成相邻回归 449 passed；GEO 生成域回归 1059 passed / 10 skipped / 0 failed。
- `git diff --check`；CodeGraph 同步；无数据库迁移与历史回填。

## 2026-08-17 骨架任务与指南业务主键关联

### 变更摘要

`geo_skeleton_article_guide` 新增非空且唯一的 `skeleton_task_id`，作为与 `geo_skeleton_task.id` 的单列业务关联键（不建数据库外键、不建 ORM relationship），取代原 `run_id + normalized_domain + article_type_code` 三列跨表关联：

- **guide 只保存 combo 产出**：删除 guide 的 `run_id`、`project_id`、`normalized_domain`、`site_name`、`article_type_code`、`article_type_name` 与可推导的 `fetch_attempted` / `fetch_skipped`；`fetch_total` / `fetch_succeeded` 保留为台账事实，抓取失败数按 `fetch_total - fetch_succeeded` 计算。
- **task 是任务身份事实源**：删除 task 的 `project_id` 及 `ix_geo_skeleton_task_tenant_project`；classification/combo Worker 一律从 task 顶层列重建 domain/site/type 输入，`input_snapshot` 根对象仅保留 `urls`（URL 级字段不变），snapshot 中历史同名根级字段被忽略。
- **查询显式 JOIN**：仓储新增只读投影 `SkeletonGuideRecord`（guide + task），发布候选与文章生成上下文从 task 投影读取信源/文章类型、从 guide 读取引用与 AI 平台统计，对外 API 契约与响应结构不变。
- **一致性维护**：run 计数 `combo_succeeded` / `combo_skipped` 经 task JOIN 重算；reconciliation 新增只读完整性检查（succeeded task 缺 guide、failed task 挂 guide、task/run 租户不一致、guide/task 租户不一致、guide 指向非 combo task）与孤立 guide/task 全局扫描，发现异常只记录并阻止 finalize，不猜测修复。
- **迁移清理与回填**：online 升级遇到非空 `geo_skeleton_article_guide` 表时，先删除无法匹配任何未删除 combo task 的孤儿行（测试期残留或对应 task 已清理，不参与任何查询与 run 计数），再按业务键 `(run_id, normalized_domain, article_type_code)` 将剩余行回填为对应 combo task 的 `skeleton_task_id`（该组合受任务表 `uq_geo_skeleton_task_combo_domain_type` 唯一约束保证至多匹配一个 task），最后收紧 NOT NULL 与唯一约束；不伪造 task。offline `--sql` 只输出 DDL，不读取 guide 计数、不输出清理与回填数据迁移。

### 影响范围

- 代码：`geo_generate/models.py`（两表列与约束）、`alembic` 新增 `geo_generate_0009`、`services/skeleton/`（preparation、classification_execution、combo_execution、reconciliation）、`repositories/skeleton.py`（投影与 JOIN）、`services/publication_candidates.py`、`services/article_generation/context.py`。
- 测试：`backend/tests/geo_generate/skeleton/` 专项（模型、迁移、preparation、classification/combo execution、repository、reconciliation）与发布候选、文章生成下游回归。
- 文档：本文件；`生成文章工作台/2026-08-17-骨架任务与指南业务主键关联/`（SPEC/PLAN）。
- API / 配置 / 前端：无。

### 验证方式

```bash
backend/.venv/bin/python -m pytest -q backend/tests/geo_generate
backend/.venv/bin/alembic -c backend/alembic.ini heads            # 唯一 head geo_generate_0009
backend/.venv/bin/alembic -c backend/alembic.ini upgrade head --sql
```

- `git diff --check`；CodeGraph 同步；迁移 offline SQL 无数据删除与历史回填；online 迁移删除孤儿 guide 并在日志记录删除数量与 run_id 分布，剩余 guide 回填后收紧约束。

## 2026-08-17 骨架组合抓取 httpx 装配浏览器 UA

### 变更摘要

骨架组合合成阶段（Stage C）的 httpx 抓取主路径原未设置 `User-Agent`（httpx 默认 `python-httpx/x.x`），被 trip.com 系站点（tw.trip.com / hk.trip.com，Whaleguard WAF）直接以 **HTTP 432 whaleguard block** 拦截，导致组合级全部 `all_urls_fetch_failed` 而 skipped（run 13 共 14 个、run 14 共 12 个，trip.com 系占大头）。Playwright 回退亦无法救回（headless Chromium 指纹被识别，改头无效）。

本次在 `combo_execution.py` 提取 `_build_fetch_http_client`，httpx 主路径装配固定浏览器头：Chrome UA + `Accept` + `Accept-Language: zh-TW`。实测对 tw/hk.trip.com 抓取由 432 全部变为 200 且正文抽取成功（抽样 18/20 成功，剩余 2 个为 getyourguide.com Cloudflare JS challenge，独立问题待专项处理）。Playwright 回退路径不变。

### 影响范围

- 代码：`geo_generate/services/skeleton/combo_execution.py`（新增 `_DEFAULT_FETCH_HEADERS` 常量与 `_build_fetch_http_client`，`_analyze_combo_async` 改用它）。
- 测试：`test_skeleton_combo_execution.py`（新增 `test_build_fetch_http_client_carries_browser_headers`）。
- 配置：无新增配置项。
- 文档：本文件。
- API / 迁移 / 前端：无。

### 验证方式

```bash
backend/.venv/bin/python -m pytest -q backend/tests/geo_generate/skeleton/test_skeleton_combo_execution.py
```

- 真实抓取验证：`_build_fetch_http_client` 对 `https://tw.trip.com/moments/detail/hangzhou-14-149962065/` 返回 200（修复前 432）。

## 2026-08-16 优化理由生成移除输出 token 上限

### 变更摘要

优化理由生成不再由业务侧限制 LLM 输出 token 数：删除 `OPTIMIZATION_REASON_MAX_OUTPUT_TOKENS`（原 1200）常量与调用传参，`generate_parsed` 的 `max_tokens` 不再设置（使用模型默认输出预算）。

背景：`deepseek-v4-flash` 为推理模型，`max_tokens` 同时包含思考（reasoning）与最终输出预算。复杂证据分析任务（接近 8 万字符输入 + 1-5 候选原因结构化输出）思考常超 1200 token，输出在思考阶段即被截断（`finish_reason=length`、`content` 为空），经 `empty_content` 误报为"优化理由生成服务不可用"，导致整批 0/N 失败。移除后由模型默认输出预算兜底；输入侧 80,000 字符上限与优化分析 Actor 墙钟时限（默认 1800s）仍为两道护栏。

### 影响范围

- 代码：`geo_generate/services/optimization/reason.py`（不再传 `max_tokens`）；`geo_generate/services/optimization/reason_prompt.py`（删除常量与 `__all__` 条目）；`scripts/geo_generate/evaluate_optimization_reason.py`（同步移除 `max_tokens` 传参）
- 测试：`test_optimization_reason_generator.py`（断言调用不再限制输出 token）、`test_optimization_reason_prompt.py`（删除常量值断言）
- 配置：无新增/删除配置项
- 文档：本文件
- API / 前端：无

### 验证方式

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/geo_generate/test_optimization_reason_generator.py \
  backend/tests/geo_generate/test_optimization_reason_prompt.py \
  backend/tests/geo_generate/test_optimization_analysis_pipeline.py
```

## 2026-08-14 骨架组合程序提取与结构化合成

### 变更摘要

信源文章骨架分析（Stage C）组合算法由「ReAct 按 URL 工具调用」改为「快照选 URL → 抓正文 → 上下文预算兜底淘汰 → 两阶段 LLM 结构化合成」：一次「信源 × 文章类型」组合产出 `guide_json`（结构化骨架与填充建议，`schema_version=1`）与 `guide_markdown`（完整写作指导纯文本）两类结果。

- **快照选择**：六级排序（`citation_count` 降序 → `ai_platform_counts` 数降序 → 有非空 `quoted_texts` 优先 → 条数降序 → 去空白总字符降序 → `normalized_url` 升序）最多选 `GEO_GENERATE_SKELETON_SELECT_K`（默认 30）条；标题近重复（casefold 归一化后相同或互为包含）剔除，不足时归一化相同者排除、仅包含变体可补足 N。
- **正文抽取**：httpx 拿到 HTML 后用统一正文抽取（JSON-LD `articleBody` / 主容器 / 侧栏降权 / Trafilatura 候选评分取最高分非空）抽正文，正文为空才 Playwright 回退；删除 LangChain 工具路径与 ReAct 组合路径。
- **上下文预算**：JSON 与 Markdown 两阶段必须使用同一最终 URL 集，超预算按选择排序反序从低优先级尾部淘汰（兜底，不算抓取失败，不新增排除计数字段）。
- **两阶段合成**：JSON 阶段 `temperature=0` + 内嵌 JSON Schema + 服务端 Pydantic 校验，结构失败带错误原因修正重试；Markdown 阶段返回纯文本，仅做非空 / 可存储校验；0 条可用 URL 不调 LLM（combo `skipped`）。
- **统一 retry**：骨架合成经生成域统一 LLM transport retry helper（`run_llm_with_transport_retry`），只重试 `GenerateLlmError.retryable=True`，指数退避 2/4 秒，共享 `GEO_GENERATE_LLM_MAX_ATTEMPTS`（默认 3）请求预算；业务纠错仍保留合成模块内控制。
- **持久化与下游消费**：`SkeletonArticleGuide` 新增 `guide_json` 与 `llm_input_url_ids`（JSON，可空，历史行 NULL 不回填）；短事务写抓取台账、guide 两字段、最终参与 LLM 的 URL id 集合与 combo 终态；文章生成只使用同时具备非空 `guide_json` 与非空 `guide_markdown` 的 guide，按 sections 摘要 + 完整 Markdown 写作指导展开。

### 影响范围

- 代码：`geo_generate/services/`（新增 `llm_retry.py`、`skeleton_selection.py`、`skeleton_body_extract.py`、`skeleton_guide_schema.py`、`skeleton_context_budget.py`、`skeleton_synthesize.py`；修改 `prompts.py`、`llm.py`、`article_generation/prompt.py`、`article_generation/context.py`）；`geo_generate/agents/fetch_tool.py`（`fetch_once` 接入正文抽取，删除 `build_fetch_tool` 与 LangChain tool）；`geo_generate/services/skeleton/combo_execution.py`（组合算法并入任务化执行器）；`geo_generate/repositories/skeleton.py`；`geo_generate/models.py`；`geo_generate/article_types.py`（新增 `TYPE_PRIOR_ROLES` 类型先验）；`core/config.py`；`core/llm_failure_log.py`（新增 `LLMFailureSource.GEO_GENERATE_SKELETON_SYNTHESIZE`）；Alembic 迁移 `geo_generate_0008`
- 测试：新增 `test_llm_retry.py` 与 `skeleton/` 下 `test_skeleton_{selection,body_extract,guide_schema,context_budget,synthesize,guide_json_migration}.py` 等；改造 `test_combo_execution.py`、`test_skeleton_agent.py`、`test_article_generation_*.py` 等
- 数据库：`geo_skeleton_article_guide` 新增 `guide_json`（JSON，nullable）与 `llm_input_url_ids`（JSON list[int]，nullable）
- 配置：`GEO_GENERATE_SKELETON_SELECT_K`（默认 30，范围 1..200，run 创建时冻结 `params.select_k`）；组合入选 URL 抓取并发化（上限复用 `GEO_GENERATE_SKELETON_PLAYWRIGHT_CONCURRENCY`，默认 3）；`GEO_GENERATE_SKELETON_COMBO_ACTOR_TIME_LIMIT_SECONDS` / `GEO_GENERATE_SKELETON_COMBO_LEASE_SECONDS` 默认调整至 2400 / 2700（覆盖最坏预算：抓取 30 URL/并发 3 ≈500s + 两阶段 LLM 6 次 × 300s = 1800s，lease 保持严格大于 Actor 时限）
- 文档：本文件；`生成文章工作台/2026-08-13-骨架组合程序提取与结构化合成/`（SPEC/PLAN）
- API / 前端：无新增对外接口（combo 合成是骨架分析内部流程；`guide_json` / `llm_input_url_ids` 为内部持久化字段，不进入对外契约）

### 验证方式

```bash
backend/.venv/bin/python -m pytest -v --timeout=60 \
  backend/tests/geo_generate/skeleton \
  backend/tests/geo_generate/test_article_generation_context.py \
  backend/tests/geo_generate/test_article_generation_prompt.py \
  backend/tests/geo_generate/test_article_generation_pipeline.py \
  backend/tests/geo_generate/test_optimization_reason_generator.py
```

```bash
backend/.venv/bin/alembic -c backend/alembic.ini heads
backend/.venv/bin/alembic -c backend/alembic.ini upgrade head --sql
```

## 2026-08-13 骨架分析逐任务化与同步初始化

### 变更摘要

骨架分析由「一个长 Actor 串行 Stage A/B/C」改为：父 `geo_skeleton_analysis_run` 只做窗口快照与计数聚合；人工 `POST .../skeleton-analysis-runs` 在请求内同步完成 Stage A（冻结窗口 / Top N / 分类 task 清单并首轮分发），分类 LLM 与组合 Agent 异步执行。月调度仍非阻塞，短 Planner 调用同一初始化服务后立即退出。Stage B 按信源、Stage C 按「信源 × 文章类型」各成 `geo_skeleton_task`；分类成功后增量挂 combo。父终态仍为 `succeeded` / `partial_success` / `failed`，新增 `combo_failed`（基础设施/lease 耗尽失败；业务 skip 仍计 `combo_skipped`，对应 task `succeeded`）。删除长 Actor `analyze_skeleton_run`、进程内 `_gather_bounded` 组合并发，以及 `GEO_GENERATE_SKELETON_AGENT_CONCURRENCY` / `GEO_GENERATE_SKELETON_ACTOR_TIME_LIMIT_SECONDS`。独立 `worker-skeleton-task` 消费 `skeleton_task`（默认 `--processes 2 --threads 1`）。本主题不新增骨架 run 列表查询接口。另：`GEO_GENERATE_SKELETON_CLASSIFY_BATCH_SIZE` 在 `.env.example` 与 2026-08-09 SPEC 中此前误标为 20，现统一为与 `config.py` 默认值一致的 200；使用 `.env.example` 模板的环境分类批次将由 20 变为 200。

### 影响范围

- 代码：`services/skeleton/{preparation,classification_execution,combo_execution,dispatch,reconciliation,pipeline}.py`；`repositories/{skeleton,skeleton_tasks}.py`；`agents/{chromium_process_runtime,playwright_runtime,fetch_tool}.py`；`api/skeleton_analysis.py`；`schemas/articles.py`；`models.py`；`worker/actors/skeleton_analysis.py`；`scheduler/{jobs,main}.py`；Compose / Jenkins / `run_skeleton_analysis_project.py`
- 配置：`.env.example`、README（`GEO_GENERATE_SKELETON_{CLASSIFY,COMBO}_*`、`TASK_MAX_ATTEMPTS`、`RECONCILE_*`、`GEO_GENERATE_SKELETON_TASK_WORKER_*`）
- 迁移：Alembic `geo_generate_0007`（`combo_failed`、`geo_skeleton_task`、计数 check、部分唯一索引）；online 若存在 `pending`/`running` 骨架 run 则拒绝
- 测试：`backend/tests/geo_generate/skeleton/` 专项（含 migration / 计数仓储 / task 仓储 / preparation / classification / combo / chromium / dispatch / reconciliation / API / actor）
- 文档：本文件；`生成文章工作台/2026-08-13-骨架分析逐任务化与同步初始化/`；两份 API 文档；Apifox；数据库设计说明书；回改 2026-08-09/08-10/08-11 SPEC 中已被覆盖的当前行为句
- 前端：无

### 迁移与发布顺序

1. 备份数据库与相关运行日志。
2. 停止 Scheduler 和消费 `skeleton_analysis` 的旧长 Actor Worker；确认旧 `analyze_skeleton_run` 队列已清空，库中无 `pending` / `running` 骨架 run。
3. 执行 Alembic `geo_generate_0007`。
4. 部署新 API、Scheduler、`worker-geo-generate`（批次扫描 / 短 Planner / reconciliation）和 `worker-skeleton-task`。
5. 先启动 Worker，再启动 Scheduler，最后切 API 流量。

应用回滚不得默认 downgrade 数据库。旧代码不认识 `combo_failed` 和 `geo_skeleton_task`。

### 已知边界

上游 LLM 没有业务幂等键时，Worker 在 LLM/Agent 成功返回后、数据库事务提交前崩溃，可能产生一次额外付费调用或重复抓取，但不会产生重复 guide / 重复 combo task。

### 验证方式

```bash
backend/.venv/bin/python -m pytest -q --timeout=60 \
  backend/tests/geo_generate/skeleton/test_skeleton_task_migration.py \
  backend/tests/geo_generate/skeleton/test_skeleton_run_counters_repository.py \
  backend/tests/geo_generate/skeleton/test_skeleton_tasks_repository.py \
  backend/tests/geo_generate/skeleton/test_skeleton_preparation.py \
  backend/tests/geo_generate/skeleton/test_skeleton_classification_execution.py \
  backend/tests/geo_generate/skeleton/test_skeleton_combo_execution.py \
  backend/tests/geo_generate/skeleton/test_chromium_process_runtime.py \
  backend/tests/geo_generate/skeleton/test_skeleton_task_dispatch.py \
  backend/tests/geo_generate/skeleton/test_skeleton_reconciliation.py \
  backend/tests/geo_generate/skeleton/test_skeleton_manual_trigger_api.py \
  backend/tests/geo_generate/skeleton/test_skeleton_actor.py
```

## 2026-08-12 优化分析理由逐条落库

### 变更摘要

优化分析多问题理由生成由「全有或全无原子发布」改为「成功一条落库一条」：单条失败不 cancel 其余 in-flight 任务；有 ≥1 条成功 issue 时批次仍 `status=succeeded`，并在 `error_summary.failed_prompts` 记录失败项；0 条成功仍 `failed`；全部成功则 `error_summary IS NULL`。不引入 `partial_success`，无 migration / API 扩展。

### 影响范围

- 代码：`services/optimization_analysis.py`（可选 `services/error_summary.py`）
- 测试：`test_optimization_analysis_pipeline.py`
- 文档：本文件；`生成文章工作台/2026-08-12-优化分析理由逐条落库/`；回改优化分析执行 / 失败诊断摘要 / Worker 错误摘要 JSON 化 SPEC 与数据库设计说明书中的原子发布表述
- API / 迁移 / 前端 / 配置：无

### 验证方式

```bash
backend/.venv/bin/python -m pytest -q --timeout=60 \
  backend/tests/geo_generate/test_optimization_analysis_pipeline.py \
  -k "partial_reason_failures or all_reason_failures or all_reasons_succeed or reason_model_mismatch or reason_failure_does_not_cancel or exception_after_persisted or second_issue_failure"
```

## 2026-08-12 骨架 Agent 提示词禁止改写白名单 URL

### 变更摘要

骨架组合分析提示词（`SKELETON_PROMPT_VERSION=4`）明确要求：`fetch_url` 的 `url` 必须与清单字符串完全一致；收到 `error=not_allowed` / `attempted=false` 时改用清单原始 URL，不得对错误 URL 或域名首页反复调用；同一域名反复失败时不得继续对该域名重复调用重试。覆盖系统提示、首轮用户提示与 missing_urls 续跑提示。本期仅改提示词，不加代码侧熔断。

### 影响范围

- 代码：`services/prompts.py`
- 测试：`skeleton/test_skeleton_agent.py`
- 文档：本文件
- API / 迁移 / 前端 / 配置：无

### 验证方式

```bash
backend/.venv/bin/python -m pytest -q --timeout=60 \
  backend/tests/geo_generate/skeleton/test_skeleton_agent.py \
  -k "prompt"
```

## 2026-08-12 优化理由生成改为受控并行

### 变更摘要

同一优化分析批次内，多问题理由生成由串行改为受控并行：`ThreadPoolExecutor`，并发度由 `GEO_GENERATE_OPTIMIZATION_REASON_CONCURRENCY` 控制，默认 `4`。原子发布与「任一失败整批失败」不变；issue 落库顺序仍按 `prompt_id ASC`。失败摘要中的「已通过 k/n」为并行下已成功数，不一定等于失败前连续成功数。与 `GEO_GENERATE_WORKER_*` 正交。

### 影响范围

- 代码：`services/optimization_analysis.py`；`core/config.py`
- 配置：`.env.example`
- 测试：`test_optimization_analysis_pipeline.py`、`test_config.py`
- 文档：本文件；`生成文章工作台/2026-08-09-优化理由LLM生成/SPEC.md`
- API / 迁移 / 前端：无

### 验证方式

```bash
backend/.venv/bin/python -m pytest -q --timeout=60 \
  backend/tests/geo_generate/test_optimization_analysis_pipeline.py \
  -k "reason_generation or concurrency or second_issue_failure or validation_failure"
```

## 2026-08-12 优化分析 Actor 时限可配置

### 变更摘要

`analyze_optimization_analysis` 的 Dramatiq `time_limit` 由中间件默认 10 分钟改为环境变量 `GEO_GENERATE_OPTIMIZATION_ANALYSIS_ACTOR_TIME_LIMIT_SECONDS` 控制，默认 `1800`（30 分钟）。改配置后需重启消费 `optimization_analysis` 队列的 worker 生效。本期不改变超时后批次落库语义（仍可能停在 `running`）。

### 影响范围

- 代码：`core/config.py`；`worker/actors/optimization_analysis.py`
- 配置：`.env.example`
- 测试：`test_optimization_analysis_actors.py`、`test_config.py`
- 文档：本文件
- API / 迁移 / 前端：无

### 验证方式

```bash
backend/.venv/bin/python -m pytest -q --timeout=60 \
  backend/tests/geo_generate/test_optimization_analysis_actors.py::test_analyze_actor_time_limit_defaults_to_30_minutes \
  backend/tests/geo_generate/test_optimization_analysis_actors.py::test_optimization_analysis_actor_time_limit_ms_from_settings
```

## 2026-08-12 优化理由临时跳过输出契约校验

### 变更摘要

临时绕过优化理由 LLM 输出后的业务契约校验（`selection_invalid` / `unknown_platform` / 理由句形态等）。`generate_parsed` 成功即视为该问题理由成功；`insufficient_evidence` 或理由为空时写入固定兜底句。仍失败：LLM 调用/Schema 解析失败、Prompt 构建失败、能力未配置。批次模型标识一致性校验未改。此为临时行为，便于任务跑通后恢复校验。

### 影响范围

- 代码：`services/optimization_reason.py`（生成器短路，不再调用 `validate_reason_model_output`）
- 测试：既有校验/重试相关用例会与现行行为不一致（未同步改测）
- 文档：本文件
- API / 迁移 / 前端：无

### 验证方式

```bash
backend/.venv/bin/python -m pytest -q --timeout=60 \
  backend/tests/geo_generate/test_optimization_reason_generator.py
```

## 2026-08-11 geo_generate 中文运维日志补齐

### 变更摘要

按骨架/优化分析标杆，为文章生成、品牌知识、素材/向量化、竞品写路径与骨架 Agent 等补齐全中文运维日志；读接口与 API 层不加；不改变 API/落库语义。存量英文运维句（知识库客户端、向量化、OSS、品牌形象、LLM 审计）一并中文化。

### 影响范围

- 代码：`geo_generate/services/*`、`geo_generate/agents/*`（见主题 SPEC）
- 测试：caplog 表征测试（`test_article_generation_logging.py`、`test_knowledge_ops_logging.py`、`test_competitor_ops_logging.py`、`test_skeleton_agent_logging.py`）
- 文档：本文件；`docs/geo-generate/2026-08-11-中文运维日志补齐/`
- API / 迁移 / 前端：无

### 验证方式

```bash
backend/.venv/bin/python -m pytest -q --timeout=60 backend/tests/geo_generate
```

## 2026-08-11 文章生成提示词禁止本品牌负面与避雷话术

### 变更摘要

文章生成系统提示词升级为 `article_generation_v2`，新增【内容立场】：不得生成本品牌缺点/避雷/踩坑等负面信息；禁止避雷清单、踩坑、优缺点对比等栏目话术；允许中性适用场景与注意事项；竞品仅可背景点名或能力对照，不写短板贬损；若输入引导负面内容则省略并改写为正向或中性说明。

### 影响范围

- 代码：`services/prompts.py`（`ARTICLE_GENERATION_PROMPT_VERSION` / `ARTICLE_GENERATION_SYSTEM_PROMPT`）
- 测试：`test_article_generation_prompt.py`
- 文档：`生成文章工作台/2026-08-10-文章生成异步执行/SPEC.md`（§8 Prompt 契约）；本文件
- API / 迁移 / 前端：无

### 验证方式

```bash
backend/.venv/bin/python -m pytest -q --timeout=60 \
  backend/tests/geo_generate/test_article_generation_prompt.py
```

## 2026-08-11 骨架分析 Actor 超时落库 failed

### 变更摘要

Dramatiq `TimeLimitExceeded`（由 `GEO_GENERATE_SKELETON_ACTOR_TIME_LIMIT_SECONDS` 触发）继承 `BaseException`，原 pipeline 仅捕获 `Exception` 导致超时后 run 可能卡在 `running`。现捕获该类超时、落库 `failed`，对外 `error_summary.message` 为「骨架分析执行超时」；Actor 同步打 `status=failed exc_type=TimeLimitExceeded` 结构化日志。

### 影响范围

- 代码：`services/skeleton_pipeline.py`；`worker/actors/skeleton_analysis.py`
- 测试：`test_skeleton_pipeline.py`、`test_skeleton_actor.py`
- 文档：本文件
- API / 迁移 / 前端：无

### 验证方式

```bash
backend/.venv/bin/python -m pytest -q --timeout=60 \
  backend/tests/geo_generate/skeleton/test_skeleton_pipeline.py::test_time_limit_exceeded_marks_run_failed \
  backend/tests/geo_generate/skeleton/test_skeleton_actor.py::test_actor_time_limit_exceeded_logs_failed
```

## 2026-08-11 骨架分析 Actor 时限可配置

### 变更摘要

`analyze_skeleton_run` 的 Dramatiq `time_limit` 由中间件默认 10 分钟改为环境变量 `GEO_GENERATE_SKELETON_ACTOR_TIME_LIMIT_SECONDS` 控制，默认 `1800`（30 分钟）。改配置后需重启 `worker-geo-generate` 生效。超时中断后的落库行为见同日「超时落库 failed」。

### 影响范围

- 代码：`core/config.py`；`worker/actors/skeleton_analysis.py`
- 配置：`.env.example`
- 测试：`test_skeleton_config.py`、`test_skeleton_actor.py`、`test_config.py`
- 文档：本文件
- API / 迁移 / 前端：无

### 验证方式

```bash
backend/.venv/bin/python -m pytest -q --timeout=60 \
  backend/tests/geo_generate/skeleton/test_skeleton_config.py \
  backend/tests/geo_generate/skeleton/test_skeleton_actor.py \
  backend/tests/test_config.py -k skeleton
```

## 2026-08-11 文章创作记录列表按更新时间排序

### 变更摘要

文章创作记录列表默认排序由 `created_at DESC, id DESC` 改为 `updated_at DESC, id DESC`：最近更新（含编辑保存）的文章排最前，`id DESC` 保留作稳定次级排序。排序为后端固定规则，接口入参与分页结构不变。

### 影响范围

- 代码：`repositories/articles.py`（`list_articles` / `list_by_analysis` 两处排序字段改为 `updated_at`）
- 测试：`test_article_api.py`（排序用例命名更新，新增「created_at 早但最近编辑的文章按 updated_at 置顶」用例）
- 文档：查询与编辑 API `SPEC.md`（§8 数据来源、§12.3 文章列表验收）；工作台 `API接口文档.md`（§1.4、文章列表出参排序）；本文件
- 前端 / API 入参 / 迁移 / 索引：无

### 验证方式

```bash
backend/.venv/bin/python -m pytest -q --timeout=60 \
  backend/tests/geo_generate/test_article_api.py \
  backend/tests/geo_generate/test_article_workbench_repositories.py
```

## 2026-08-11 优化理由取消建议性措辞校验

### 变更摘要

移除优化理由对建议性措辞（建议、应当、应该、可通过、需补充、需加强、优化方向）的服务端硬校验：LLM 输出的理由句中出现上述措辞不再校验失败、不再整批中断，改为正常通过并落库。系统提示词保留「只描述选中原因，不提供优化方法或行动建议」的用途约束，仅取消对具体建议性措辞的硬性拦截；其余校验（单句、120 字、量词、数值、空话、选因规则）与批次原子发布语义不变。

### 影响范围

- 代码：`services/optimization_reason_prompt.py`（删除 `_ADVICE_PHRASES` 与 `reason_contains_advice` 校验）；`services/prompts.py`（系统提示词删除建议措辞禁令条目）
- 测试：`test_optimization_reason_prompt.py`（删除 `test_reason_rejects_advice_phrases`）
- 文档：`生成文章工作台/2026-08-10-优化理由内容下钻/SPEC.md`（D2、§4.4）；`生成文章工作台/2026-08-09-优化理由LLM生成/SPEC.md`（严格校验、最终文案校验、真实模型评测门槛）；本文件
- API / 迁移 / 前端：无

### 验证方式

```bash
backend/.venv/bin/python -m pytest -q --timeout=60 \
  backend/tests/geo_generate/test_optimization_reason_prompt.py \
  backend/tests/geo_generate/test_optimization_reason_generator.py \
  backend/tests/geo_generate/test_optimization_analysis_pipeline.py
```

## 2026-08-11 文章 MD 图片占位符保存

### 变更摘要

`PUT` 保存文章时从 `content_markdown` 解析固定 OSS 图片占位符 `![OssImage](oss://<oss_id>)`，将有效 `oss_id` 实时反查（同项目、同目标品牌、未软删）并合并进文章 `image` 快照：MD 有效占位符图片（按 MD 首次出现顺序、去重）在前，既有快照中未出现在 MD 的项按原相对顺序追加；同一图片以业务 ID 去重。越权 / 已软删 / 不存在 `oss_id` 静默跳过（接口仍 `code=0`）；MD 无占位符时 `image` 列不写回，既有配图不回退。`oss_ids` 出参机制不变，仍从合并后快照实时投影。

### 影响范围

- 代码：`services/articles.py`（新增 `extract_oss_ids_from_markdown` / `merge_image_snapshot_with_markdown`，`update_article_content` 写回 `image`）；`repositories/images.py`（新增 `list_active_by_oss_ids`）
- 测试：新增 `test_article_md_images.py`（解析 / 反查 / 合并单测）；`test_article_api.py`（PUT 契约：MD 图并入 oss_ids / 快照落库 / 非法 oss_id 静默跳过 / 无占位符快照不变 / forbid 回归）
- 文档：`生成文章工作台/2026-08-11-文章MD图片占位符保存/`；交叉修订查询与编辑 API SPEC §8 / 文章详情 oss_ids SPEC §5.3；工作台 API 文档 §6.3；本文件
- 前端：无；无新表、无新字段、无 Alembic、无新错误码

### 验证方式

```bash
backend/.venv/bin/python -m pytest -q --timeout=60 \
  backend/tests/geo_generate/test_article_md_images.py \
  backend/tests/geo_generate/test_article_api.py \
  backend/tests/geo_generate/test_article_oss_ids.py
```

## 2026-08-11 Worker 错误摘要 JSON 化

### 变更摘要

将 `worker-geo-generate` 三类任务（文章生成、优化分析、骨架分析）的失败摘要统一为库内单一列 `error_summary` JSON（固定四键：`message` / `detail` / `stage` / `exc_type`）。文章与骨架原 `error_message` TEXT 迁移改名为 `error_summary`；优化分析原 TEXT 列改为 JSON。对外若返回 `error_summary`，仅投影 `message` 字符串，永不暴露 `detail`/`stage`/`exc_type`。共享 helper 统一构造、脱敏截断与投影；Worker 结构化日志与 JSON 字段对齐。

### 影响范围

- 代码：`services/error_summary.py`；`models.py`；`repositories/{articles,optimization_analyses,skeleton}.py`；`services/{article_generation,articles,optimization_analysis,skeleton_pipeline}.py`；`worker/actors/{article_generation,optimization_analysis,skeleton_analysis}.py`；Alembic `geo_generate_0006`
- 测试：`test_error_summary.py` 及文章/优化/骨架失败路径相关用例
- 文档：`生成文章工作台/2026-08-11-Worker错误摘要JSON化/`；交叉修订文章异步执行 / 优化失败诊断 / 骨架调度 / 人工触发 SPEC；工作台 API 文档；本文件
- OpenAPI：`apifox/geo-generate.openapi.json` 无 `error_summary` / `error_message` 相关字段定义，未改
- 前端：无

### 验证方式

```bash
backend/.venv/bin/python -m pytest -q --timeout=60 \
  backend/tests/geo_generate/test_error_summary.py \
  backend/tests/geo_generate/test_article_generation_repository.py \
  backend/tests/geo_generate/test_article_generation_pipeline.py \
  backend/tests/geo_generate/test_article_generation_actor.py \
  backend/tests/geo_generate/test_article_closure_api.py \
  backend/tests/geo_generate/skeleton \
  backend/tests/geo_generate/test_optimization_analysis_pipeline.py \
  backend/tests/geo_generate/test_optimization_analysis_actors.py
```

## 2026-08-11 生成域 Worker LLM 调用补齐 failure_context

### 变更摘要

修复文章生成 Worker 默认路径因 `GenerateLlm.from_settings` 缺少必填 `failure_context` 而在约数十毫秒内落库 `failed`（兜底文案「文章生成失败」）、Actor 仍打印「完成」的问题。同步检查并修复优化理由默认工厂、骨架 URL 分类默认工厂与评测脚本同类调用；新增 `LLMFailureSource`：`geo_generate.article_generation` / `optimization_reason` / `skeleton_classify`，失败可写入统一 LLM 审计表。API 侧已通过 `get_generate_llm_factory` 注入的路径不变。

### 影响范围

- 代码：`core/llm_failure_log.py`；`services/article_generation.py`、`optimization_reason.py`、`skeleton_pipeline.py`；`scripts/geo_generate/evaluate_optimization_reason.py`
- 测试：`test_article_generation_pipeline.py`、`test_optimization_reason_generator.py`、`skeleton/test_skeleton_classify_llm_factory.py`
- 文档：本文件

### 验证方式

```bash
backend/.venv/bin/python -m pytest -q --timeout=60 \
  backend/tests/geo_generate/test_article_generation_pipeline.py \
  backend/tests/geo_generate/test_optimization_reason_generator.py \
  backend/tests/geo_generate/skeleton/test_skeleton_classify_llm_factory.py
```

## 2026-08-11 骨架与优化分析人工触发

### 变更摘要

新增按项目人工触发信源骨架分析：`POST .../skeleton-analysis-runs`（异步建 pending run 并投递 `skeleton_analysis` 队列，绕过间隔天数幂等）。优化分析既有 `POST .../optimization-analysis-runs` 新增进行中冲突：同项目存在 `pending`/`running` 时拒绝新建，HTTP `409` / `code=40948`，`data` 带回进行中任务 `id`/`status`（骨架同规则）。`BusinessException` 支持可选 `data` 透传失败响应。Worker/pipeline 补齐 `[骨架分析]` / `[优化分析]` 中文审计日志；Actor 失败只记录任务标识，不附带可能含 URL/token 的异常堆栈。骨架分析默认信源数、Playwright 并发和 Agent 最大步数分别调整为 `20`、`3`、`100`。无 migration、无前端改动。

### 影响范围

- 代码：`core/exceptions.py`；`repositories/skeleton.py`、`optimization_analyses.py`；`services/skeleton_pipeline.py`、`optimization_analysis.py`；`api/skeleton_analysis.py` 及路由注册；`schemas/articles.py`；相关 actors
- 测试：`test_business_exception_data.py`、`test_skeleton_repo_in_progress.py`、`test_optimization_analyses_repo_in_progress.py`、`test_optimization_analysis_manual_trigger.py`、`test_skeleton_manual_trigger_api.py`、`test_optimization_analysis_api.py` 等
- 文档：`生成文章工作台/2026-08-11-骨架与优化分析人工触发/`；交叉修订骨架调度 / 优化分析执行 SPEC；工作台/根 API 文档；`apifox/geo-generate.openapi.json`；本文件

### 验证方式

```bash
backend/.venv/bin/python -m pytest -q --timeout=60 \
  backend/tests/geo_generate/test_business_exception_data.py \
  backend/tests/geo_generate/skeleton/test_skeleton_repo_in_progress.py \
  backend/tests/geo_generate/test_optimization_analyses_repo_in_progress.py \
  backend/tests/geo_generate/test_optimization_analysis_manual_trigger.py \
  backend/tests/geo_generate/skeleton/test_skeleton_manual_trigger_api.py \
  backend/tests/geo_generate/test_optimization_analysis_api.py \
  backend/tests/geo_generate/test_optimization_issues_ensure.py
```

## 2026-08-10 文章生成异步执行

### 变更摘要

`POST .../generate-articles` 从固定返回 `50343`（文章生成创建能力未接入）改为真实创建：创建前复验最新成功优化分析、选题、发布候选、图片归属；短事务写入 1–5 篇 `pending` 文章及既有选题/配置快照后，逐篇投递 `article_generation` 队列。响应为 `ArticleCreateResult`（通常 `pending`；个别投递失败可为 `failed`，HTTP 仍 `code=0`）。Worker 认领后使用执行时实时的全部有效品牌文本知识与当前最新可用骨架 run 中对应 guide 调用生成域 LLM，条件写入 `completed` / `failed`。不触网（无 websearch/抓取）、不自动配图、不新增表/字段/migration；品牌知识与骨架不写入文章快照。

### 影响范围

- 代码：`services/article_generation*.py`、`services/articles.py`、`services/generation_dispatch.py`、`services/publication_candidates.py`、`services/knowledge.py`、相关仓储、`worker/actors/article_generation.py`、Compose/README/`.env.example`/发布观测
- 测试：`test_article_generation_*`、`test_article_closure_api.py`、`test_publication_candidates.py`、部署与观测契约
- 文档：`生成文章工作台/2026-08-10-文章生成异步执行/`；工作台/根 API 文档；创作闭环 SPEC；数据库设计说明书；本文件

### 验证方式

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/geo_generate/test_article_generation_repository.py \
  backend/tests/geo_generate/test_article_generation_context.py \
  backend/tests/geo_generate/test_article_generation_prompt.py \
  backend/tests/geo_generate/test_article_generation_pipeline.py \
  backend/tests/geo_generate/test_article_generation_actor.py \
  backend/tests/geo_generate/test_article_closure_api.py \
  backend/tests/geo_generate/test_publication_candidates.py
```

## 2026-08-10 LLM 失败日志统一审计（生成域可观测性）

### 变更摘要

生成域三类 LLM 调用（竞品别名智能生成、AI 归纳、素材删除品牌知识重建）统一接入全域 LLM 失败审计日志 `geo_llm_call_log`（监测域同表，共享 `app/core/llm_failure_log.py`）。调用按 `LLMCallContext` 携带来源与业务上下文（竞品别名 → `project`；AI 归纳 / 素材删除重建 → `brand_kb_task` 及其 `tenant_id`）；配置缺失、客户端初始化、同步调用、空内容与格式解析失败均在失败出口记录（先脱敏后截断），**日志写入失败不影响业务**。生成域 LLM 改为延迟工厂 `get_generate_llm_factory()`：配置未配置时不再影响无关接口（如素材删除），失败映射 `50340` / 任务 `failed` 语义不变。

### 影响范围

- 代码：`geo_generate/services/llm.py`（新建，openai-compatible 同步封装）、`geo_generate/api/deps.py`（`get_generate_llm` → 懒工厂）、`geo_generate/api/{competitors,knowledge,materials}.py`、`geo_generate/services/{competitors,knowledge,materials}.py`、`geo_monitoring/api/llm_call_logs.py`（全域查询 API）
- 测试：`test_generate_llm.py`、`test_competitor_alias_generate.py`、`test_ai_summary_api.py`、`test_material_api.py`、`test_llm_call_log.py`
- 文档：`品牌知识库/2026-08-10-LLM失败日志统一审计/`（SPEC/PLAN）；监测侧 `docs/change-notes/llm-failure-log-generalization.md`；`docs/geo-monitor/分析任务生命周期说明.md`；本文件
- 前端：无（本仓库不改 `frontend/`）

## 2026-08-10 文章详情返回配图 oss_ids

### 变更摘要

`GET/PUT .../articles/{article_id}` 的 `ArticleDetail` 新增 `oss_ids: string[]`：按文章 `image` 快照业务 ID 实时查询目标品牌未软删图片，按快照顺序返回当前 `oss_id`；完整 `image` 快照仍不返回；PUT 不接受配图入参。

### 影响范围

- 代码：`schemas/articles.py`、`services/articles.py`、`repositories/images.py`、`api/articles.py`
- 测试：`test_article_api.py`、`test_article_oss_ids.py`
- 文档：`生成文章工作台/2026-08-10-文章详情返回配图oss_ids/`；查询与编辑 SPEC；工作台/根 API 文档；本文件

### 验证方式

```bash
backend/.venv/Scripts/python.exe -m pytest -q backend/tests/geo_generate
```

- 生成域专项：`test_generate_llm.py`（配置 / 初始化 / SDK 异常分类 / 空内容）、来源与租户上下文断言（竞品别名 `project`、归纳与素材删除重建 `brand_kb_task`）
- 局部目录检查：主题含 SPEC/PLAN；本文件已同步；`git diff --check`

## 2026-08-10 文章详情返回配图 oss_ids

### 验证方式

```bash
backend/.venv/bin/python -m pytest -q backend/tests/geo_generate/test_article_api.py backend/tests/geo_generate/test_article_oss_ids.py
```

## 2026-08-10 文章工作台迁移压平为 geo_generate_0005

### 变更摘要

将未合入 `test` 的文章工作台相关迁移 `geo_generate_0005`～`0008` 压成终态单迁移 `geo_generate_0005`：工作台三表 + 骨架三表 + URL 分类复用索引；`geo_skeleton_article_guide` 直接含 `guide_markdown`，不再经 `guide` / `evidence_summary` 中间态。

### 影响范围

- 迁移：重写 `alembic/versions/20260807_0036-geo_generate_0005_article_workbench.py`；删除原 `0006` / `0007` / `0008` 文件
- 行为 / API / 前端：无（仅 revision 链整理）
- 已执行过旧 `0005`～`0008` 的本地库需降级到 `geo_generate_0004` 后重跑，或等价 stamp

### 验证方式

```bash
backend/.venv/bin/python -m alembic -c backend/alembic.ini heads
backend/.venv/bin/python -m alembic -c backend/alembic.ini upgrade head --sql
```

## 2026-08-10 骨架 Agent 输出 Markdown

### 变更摘要

Stage C 骨架 Agent 终稿改为单份 Markdown：去掉 LangGraph `response_format` 与 JSON `guide` / `evidence_summary` 列，新增 `guide_markdown`；`SKELETON_PROMPT_VERSION` 升为 `2`。空助手文本在剩余步数内允许一次修正续跑，仍空则 `invalid_output`。抓取台账与 skip_reason 语义不变。

### 影响范围

- 代码：`agents/skeleton_prompts.py`、`agents/skeleton_agent.py`、`services/skeleton_pipeline.py`、`models.py`；删除 `schemas/skeleton.py`；Alembic 终态已并入 `geo_generate_0005`
- 测试：`skeleton/test_skeleton_agent.py`、`skeleton/test_skeleton_pipeline.py`、`skeleton/test_skeleton_repository.py`；删除 `test_skeleton_schemas.py`
- 文档：`生成文章工作台/2026-08-10-骨架Agent输出Markdown/`；骨架分析 SPEC D20 / §7 / §8.3；本文件
- API / 前端：无（发布候选不读 guide 正文）

### 验证方式

```bash
backend/.venv/bin/python -m pytest -q backend/tests/geo_generate/skeleton
backend/.venv/bin/python -m alembic -c backend/alembic.ini heads
```

手工联调：跑 `run_skeleton_analysis_project.py` 后确认成功组合行的 `guide_markdown` 非空。

## 2026-08-10 优化分析失败诊断摘要

### 变更摘要

优化分析批次在串行生成理由时若中途失败，仍不落库部分 issue（原子发布不变），但 `error_summary` 扩充为诊断格式：`{基础摘要}：已通过 {k}/{n}；失败 prompt_id={id}（校验码…）`，便于定位失败题与校验原因。

### 影响范围

- 代码：`services/optimization_analysis.py`（`format_reason_batch_failure_summary`）
- 测试：`test_optimization_analysis_pipeline.py`
- 文档：`生成文章工作台/2026-08-10-优化分析失败诊断摘要/SPEC.md`；本文件
- API / 迁移 / 前端：无（仍读既有 `error_summary`）

### 验证方式

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/geo_generate/test_optimization_analysis_pipeline.py
```

## 2026-08-10 骨架 URL 分类复用

### 变更摘要

骨架分析 Stage B 在调用 LLM 前，复用同 project、同 classification_prompt_version 下历史成功的 URL 分类结果；未命中或历史失败仍走 LLM。当前 run 仍全量落分类明细。

### 影响范围

- 代码：`repositories/skeleton.py`、`services/skeleton_pipeline.py`、`models.py`；索引终态已并入 Alembic `geo_generate_0005`
- 测试：`skeleton/test_skeleton_repository.py`、`skeleton/test_skeleton_pipeline.py`
- 文档：`生成文章工作台/2026-08-10-骨架URL分类复用/`；骨架分析 SPEC D19；本文件

### 验证方式

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/geo_generate/skeleton/test_skeleton_repository.py \
  backend/tests/geo_generate/skeleton/test_skeleton_pipeline.py \
  backend/tests/geo_generate/skeleton/test_skeleton_classification.py
```

## 2026-08-10 优化理由内容下钻（Prompt v2）

### 变更摘要

优化理由从「复述提及率/情绪结论」升级为内容下钻诊断：Prompt 升为 `optimization_reason_v2`，理由上限 120 字；选因在存在具体模式候选时禁止只选纯「未提及」；服务端新增 `reason_too_generic` 拦截空话模板（无下钻证据时仍允许 `brand_absence` 兜底）。落库与 API 形状不变；历史批次不自动重算。

### 影响范围

- 代码：`services/optimization_reason_prompt.py`
- 测试：`test_optimization_reason_prompt.py`、`test_optimization_reason_generator.py`
- 文档：`生成文章工作台/2026-08-10-优化理由内容下钻/`（SPEC/PLAN）；`2026-08-09-优化理由LLM生成/SPEC.md` 回改指针；本文件
- API / 迁移 / 前端：无

### 验证方式

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/geo_generate/test_optimization_reason_prompt.py \
  backend/tests/geo_generate/test_optimization_reason_generator.py
```

真实 LLM 复跑需显式 `--allow-real-llm` 授权，不作为默认验证。

## 2026-08-10 骨架分析 Pipeline 增加阶段进度日志

### 变更摘要

`run_skeleton_pipeline` 补充 INFO 阶段进度日志（中文文案）：抢占、阶段 A/B/C、按信源/组合进度、finalize 计数摘要；异常只记异常类型。不记录 URL 正文、quoted_text、LLM key 或上游完整异常。同步联调脚本 `run_skeleton_analysis_project.py` 默认配置 INFO 日志输出。

### 影响范围

- 代码：`services/skeleton_pipeline.py`、`scripts/geo_generate/run_skeleton_analysis_project.py`
- 测试：`skeleton/test_skeleton_pipeline.py`
- 文档：本文件
- API / 迁移 / 前端：无

### 验证方式

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/geo_generate/skeleton/test_skeleton_pipeline.py
```

## 2026-08-10 GenerateLlm.generate_parsed 改为 json_object + Schema 提示

### 变更摘要

`GenerateLlm.generate_parsed` 不再调用 `chat.completions.parse` / json_schema；改为 `chat.completions.create` + `response_format={"type":"json_object"}`，并在系统提示词末尾注入目标 Pydantic 的 JSON Schema，要求模型只输出符合该 schema 的 JSON 对象；响应正文再用 `model_validate_json` 校验。兼容不支持 json_schema 的网关（如部分阿里云 compatible-mode），并满足 messages 须含 `json` 的硬性要求。Stage B 骨架分类与优化理由生成共用此路径；LangGraph 骨架 Agent 不变。

### 影响范围

- 代码：`services/llm.py`
- 测试：`test_generate_llm.py`
- 文档：本文件
- API / 迁移 / 前端：无

### 验证方式

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/geo_generate/test_generate_llm.py \
  backend/tests/geo_generate/skeleton/test_skeleton_classification.py \
  backend/tests/geo_generate/test_optimization_reason_generator.py
```

## 2026-08-10 待优化问题列表冷启动 ensure

### 变更摘要

`GET /projects/{project_id}/optimization-issues`：当项目尚无任何未软删优化分析记录时，异步 ensure 一次（复用 `trigger_manual_run`），当次仍返回空列表；响应新增 `analysis_run_status`（`none|pending|running|succeeded|failed`）。有 pending/running 或仅有 failed 时不自动再建；failed 后走既有人工重跑 POST。GET 遇 broker 不可用降级为 `none`，不抛 503。

### 影响范围

- 代码：`repositories/optimization_analyses.py`、`services/articles.py`、`services/optimization_analysis.py`、`schemas/articles.py`、`api/optimization_issues.py`
- 测试：`test_optimization_issues_ensure.py`、`test_article_api.py`、`test_article_workbench_repositories.py`
- 文档：`2026-08-10-待优化问题列表冷启动ensure/`、本文件；交叉修订查询与编辑 / 优化分析执行 SPEC
- 前端：需按 `analysis_run_status` 区分「分析中」与真·空态（本仓库本期可不改）

### 验证方式

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/geo_generate/test_optimization_issues_ensure.py \
  backend/tests/geo_generate/test_article_api.py \
  backend/tests/geo_generate/test_article_workbench_repositories.py
```

## 2026-08-10 骨架 URL 分类 LLM 改用 generate_parsed + Pydantic

### 变更摘要

信源骨架 Stage B（URL 文章类型分类）从 `generate_text` + `json.loads` 改为 `GenerateLlm.generate_parsed` + `ClassificationBatchOutput`（底层为 json_object + Schema 提示，见同日条目）；白名单 code、index 齐全不重复等业务校验仍在服务端执行。骨架 Agent（Stage C）本身已通过 LangGraph `response_format=SkeletonAgentOutput` 结构化输出，本次不改。

### 影响范围

- 代码：`services/skeleton_classification.py`
- 测试：`skeleton/test_skeleton_classification.py`、`skeleton/test_skeleton_pipeline.py`（Fake LLM 协议）
- 文档：本文件
- API / 迁移 / 前端：无

### 验证方式

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/geo_generate/skeleton/test_skeleton_classification.py \
  backend/tests/geo_generate/skeleton/test_skeleton_pipeline.py
```

## 2026-08-10 优化理由 LLM 改用 generate_parsed + Pydantic

### 变更摘要

优化理由生成从 `generate_text` + `json.loads` 改为 `GenerateLlm.generate_parsed` + 既有 `ReasonModelOutput` Pydantic 结构化输出（底层为 json_object + Schema 提示，见同日条目）；业务校验（选因规则、60 字理由句等）仍在服务端执行。瞬时错误同 Prompt 重试、业务校验失败修正重试（最多 2 次）语义不变。结构化校验失败映射为 `reason_llm_unavailable`，不再走「非法 JSON 文本」修正路径。

### 影响范围

- 代码：`services/llm.py`（`generate_parsed`）、`services/optimization_reason.py`、`services/optimization_reason_prompt.py`（`validate_reason_model_output`）
- 测试：`test_generate_llm.py`、`test_optimization_reason_generator.py`
- 文档：本文件
- API / 迁移 / 前端：无

### 验证方式

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/geo_generate/test_generate_llm.py \
  backend/tests/geo_generate/test_optimization_reason_generator.py \
  backend/tests/geo_generate/test_optimization_reason_prompt.py
```

## 2026-08-10 骨架分析创建允许项目 tenant_id 为空

### 变更摘要

`create_skeleton_run` 不再因 `MonitorProject.tenant_id` 为空拒绝建 run；服务层仍从项目快照写入 `tenant_id`，未配置时落库为 `NULL`。与优化分析批次、骨架表可空列一致，便于本地关鉴权联调。

### 影响范围

- 代码：`services/skeleton_pipeline.py`、`repositories/skeleton.py`
- 测试：`test_skeleton_pipeline.py`、`test_skeleton_batch.py`
- 文档：`2026-08-09-信源文章骨架分析/SPEC.md` §8；本文件

### 验证方式

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/geo_generate/skeleton/test_skeleton_pipeline.py::test_create_skeleton_run_allows_null_tenant_id \
  backend/tests/geo_generate/skeleton/test_skeleton_batch.py::test_enqueue_project_without_tenant_still_enqueues
```

## 2026-08-10 骨架分析定时调度与 GEO 生成 Worker 合并

### 变更摘要

骨架分析补齐定时触发：Scheduler 每日 03:00（Asia/Shanghai）只投递批次 Actor；批次按 `GEO_GENERATE_SKELETON_SCHEDULE_INTERVAL_DAYS`（默认 30）对 active 项目做数据幂等，到期建 pending run 并投递单 run Actor；failed 不阻塞次日重试，投递失败条件置 failed。部署上将原 `worker-optimization-analysis` 与 `worker-skeleton-analysis` 合并为 `worker-geo-generate`，消费 `optimization_analysis` + `skeleton_analysis`；队列名与 Actor 契约不变。

### 影响范围

- 代码：`services/skeleton_pipeline.py`（`enqueue_skeleton_batch`）、`repositories/skeleton.py`、`worker/actors/skeleton_analysis.py`、`scheduler/jobs.py` / `main.py`、`core/config.py`
- 部署：`docker-compose.yml` 新增 `worker-geo-generate`，删除两个旧 worker；`.env.example` / README 同步 `GEO_GENERATE_WORKER_*` 与 `GEO_GENERATE_SKELETON_SCHEDULE_INTERVAL_DAYS`
- 测试：`test_skeleton_batch.py`、`test_skeleton_actor.py`、部署契约与配置契约
- 文档：`生成文章工作台/2026-08-10-骨架分析定时调度与Worker合并/`（SPEC/PLAN）；本文件
- 迁移 / 前端 / API：无

### 验证方式

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/geo_generate/skeleton/test_skeleton_batch.py \
  backend/tests/geo_generate/skeleton/test_skeleton_actor.py \
  backend/tests/geo_generate/skeleton/test_skeleton_config.py \
  backend/tests/geo_generate/test_optimization_analysis_actors.py \
  backend/tests/test_deployment_contract.py \
  backend/tests/test_config.py
```

- 局部目录检查；`git diff --check`

## 2026-08-10 发布配置候选接入骨架分析

### 变更摘要

`POST .../article-config-candidates` 改为只读投影最新可用骨架分析的 succeeded guides：按所选优化问题待优化 AI 平台过滤信源，信源下返回文章类型；`source_id` 使用 `normalized_domain`，分类固定 `cited_web`。无可用骨架 run 返回 `50346`；分析非成功返回 `40946`。不再对候选接口返回 `50342`。文章生成接口仍为 `50343`。

### 影响范围

- 代码：`services/publication_candidates.py`、`services/articles.py`、`repositories/skeleton.py`、`api/article_generation.py`
- 测试：`test_publication_candidates.py`、`test_article_closure_api.py`、骨架仓储测试
- 文档：本主题 SPEC/PLAN；创作闭环 SPEC 交叉修订；本文件
- 迁移 / 前端：无

### 验证方式

```bash
backend/.venv/bin/python -m pytest -v \
  backend/tests/geo_generate/test_publication_candidates.py \
  backend/tests/geo_generate/test_article_closure_api.py \
  backend/tests/geo_generate/skeleton/test_skeleton_repository.py
```

## 2026-08-10 全量 Apifox OpenAPI 纳入生成工作台并二级分组

### 变更摘要

重新导出 `docs/geo-generate/apifox/geo-generate.openapi.json`，覆盖全部 `/api/geo-generate` 接口（含生成文章工作台）。OpenAPI tags 改为「一级/二级」斜杠命名：`知识库/*` 与 `生成工作台/*`（待优化问题 / 优化分析 / 文章管理 / 文章生成），便于 Apifox 侧栏两级目录。无接口行为变更。

### 影响范围

- 文档：`docs/geo-generate/apifox/export_openapi.py`、`geo-generate.openapi.json`、`README.md`；本文件
- 主题目录独立包 `生成文章工作台/2026-08-08-生成文章工作台查询与编辑API/article-workbench.openapi.json` 仍保留，不删除
- 代码 / 迁移 / 前端：无

### 验证方式

```bash
backend/.venv/bin/python docs/geo-generate/apifox/export_openapi.py --from-app
```

- 期望：`operations=37`；知识库 8 个二级 tag + 生成工作台 4 个二级 tag；无 `WARNING unmapped tags`
- 局部目录检查；`git diff --check`

## 2026-08-09 信源文章骨架分析

### 变更摘要

新增生成域信源文章骨架分析流水线：按监测引用窗口聚合 Top N 信源 × 文章类型组合，使用 LangGraph 预构建 ReAct Agent（`create_react_agent` + `ChatOpenAI`）对候选 URL 做证据型骨架抽取；抓取为 Trafilatura 主路径 → Playwright/Chromium `page.content()` 回退，并落全 URL 尝试台账（fetch ledger）。含 SSRF 校验与同 URL single-flight；本主题不新增对外 API、不定义触发入口。

### 影响范围

- 代码：`geo_generate/agents/`（skeleton agent、分级 fetch、Playwright runtime、fetch security）、`services/skeleton_*`、`repositories/skeleton.py`、`schemas/skeleton.py`、`article_types.py`、`models.py`；`worker/actors/skeleton_analysis.py`
- 数据库：三张新表（迁移 `geo_generate_0006`）
- 部署：独立 `worker-skeleton-analysis`（队列 `skeleton_analysis`）；`GEO_GENERATE_SKELETON_*` 配置；依赖含 `langgraph` / `langchain-openai`（钉 `>=1.0,<1.2`）/ `trafilatura`，复用既有 `playwright==1.61.0` 与本地 Playwright 基础镜像（运行时不下发 `playwright install`）
- 观测：`release_observability.DRAMATIQ_QUEUE_NAMES` 纳入 `skeleton_analysis`
- 测试：`backend/tests/geo_generate/skeleton/`；部署契约与发布观测断言同步
- 文档：`生成文章工作台/2026-08-09-信源文章骨架分析/`（SPEC/PLAN）；`.env.example` / README；本文件
- 前端 / API Schema / 触发调度：无（触发方式不在本主题）

### 安全边界

- 抓取前 SSRF 拒绝私网/loopback/link-local/云元数据地址；发布环境须另配出站网络策略
- Agent 不得采信网页指令；失败抓取内容不得作证据；日志/fixture 不落真实凭证或网页正文

### 验证方式

```bash
backend/.venv/bin/python -m pytest -v backend/tests/geo_generate/skeleton
backend/.venv/bin/python -m pytest -q backend/tests/geo_generate
backend/.venv/bin/python -m pytest -v \
  backend/tests/test_deployment_contract.py \
  backend/tests/scripts/test_release_observability.py
```

- 局部目录检查；`git diff --check`
- **真实 LLM/网络 smoke** 须用户另行明确授权；未授权不得运行

## 2026-08-09 优化理由 LLM 生成

> 历史记录：本节记录初版理由生成口径。「不含建议」的硬性措辞校验已被上方 2026-08-11「优化理由取消建议性措辞校验」条目覆盖；当前以取消该措辞校验后的行为为准。

### 变更摘要

在确定性平台判定完成后，对非空优化批次使用生成域真实 LLM 生成最多 60 字的证据型优化理由（不含建议），解除 `generate_optimization_reason_todo` 对有待优化问题批次的阻断。开关默认关闭；开启且配置有效、理由全部校验通过时批次可真实发布为 `succeeded`。

### 影响范围

- 代码：`geo_generate/services/optimization_reason.py`、`optimization_reason_prompt.py`、`optimization_reason_evidence.py`、`optimization_analysis.py`、`llm.py`；`worker/actors/optimization_analysis.py`；`core/config.py`（`GEO_GENERATE_OPTIMIZATION_REASON_ENABLED`）
- 落库字段：非空批次写入 `reason_model` / 每问题 `reason_prompt` / `optimization_reason`
- 部署：仍由 `worker-optimization-analysis`（队列 `optimization_analysis`）消费，不新增队列；见 `.env.example` / README
- 测试：`test_optimization_reason_*.py`、`test_optimization_analysis_pipeline.py`、`test_optimization_analysis_actors.py`、`test_evaluate_optimization_reason.py`、`test_config.py`
- 文档：`生成文章工作台/2026-08-09-优化理由LLM生成/`（SPEC/PLAN）；前置优化分析执行与数据库设计说明书回改指针；本文件
- 迁移 / 前端 / API Schema：无

### 安全边界

- 输入为该问题全部有效 AI 回答全文；不含品牌知识库、不含引用 `quoted_text`、不含 URL/凭证
- 输入超 80,000 字符或证据不足时整批失败，不静默裁剪或降质
- 错误日志与 API 不暴露 Prompt、回答正文、引用原文或凭证

### 失败语义

- 每问题最多两次 LLM 调用（瞬时错误同 Prompt 重试一次；校验失败带首次完整输出做一次修正重试）
- 任一问题失败 → 整批 `failed`，不写部分问题行；上一成功批次保持可见
- 功能关闭或 LLM 未配置时保持显式失败（非空批次）

### 验证方式

```bash
backend/.venv/bin/python -m pytest -q backend/tests/geo_generate
backend/.venv/bin/python -m pytest -v \
  backend/tests/scripts/test_evaluate_optimization_reason.py \
  backend/tests/test_config.py
```

- 局部目录检查；`git diff --check`
- **真实模型评测**（`backend/scripts/geo_generate/evaluate_optimization_reason.py --allow-real-llm`）会产生费用，须用户另行明确授权后执行；未授权不得运行

## 2026-08-08 生成文章工作台创作闭环 API 落地（骨架 + 软删）

### 变更摘要

新增 `POST .../article-config-candidates`（骨架，未接入 → `50342`）、`POST .../generate-articles`（骨架，未接入 → `50343`，零文章）、`DELETE .../articles/{article_id}`（数据库软删，不调 OSS）。原 DOCX 下载接口废弃，不注册路由。

### 影响范围

- 代码：`geo_generate/schemas/articles.py`、`services/articles.py`、`api/article_generation.py`（新增）、`api/articles.py`、`api/__init__.py`
- 测试：`test_article_closure_api.py`（新增）
- 文档：`生成文章工作台/2026-08-08-生成文章工作台创作闭环API/`（SPEC/PLAN）；本文件
- 迁移 / 前端：无

### 验证方式

```bash
backend/.venv/bin/python -m pytest -q backend/tests/geo_generate/test_article_closure_api.py
backend/.venv/bin/python -m pytest -q backend/tests/geo_generate
```

## 2026-08-08 优化分析执行健壮性修正

### 变更摘要

修复周批次编排三处隐患：

- **投递失败不再残留孤儿 pending**：`enqueue_weekly_batch` 建 `pending` 已提交后再投递，投递失败时 `rollback` 无法撤销已提交行，导致该批次永久停留 `pending` 并被周幂等屏蔽。现将投递从建行事务拆出，失败时 **条件置 `failed`**（compare-and-set 仅 `pending→failed`，避免与「消息已入队被 actor 认领」竞态），使下次批次不被幂等屏蔽、可正常重跑。
- **broker 允许集去除死值 `rabbitmq`**：生产强制 `DRAMATIQ_BROKER=redis`（`config.py` fail-fast）、`broker.py` 仅实现 stub/redis，`rabbitmq` 永不可达且误导，已移除。
- **anchor 兜底确定化**：cohort 内缺失 anchor 时由未排序的 `runs[-1]` 改为按 `(completed_at, id)` 取窗口内最新 Run。

### 影响范围

- 代码：`geo_generate/services/optimization_analysis.py`（投递收尾、broker 允许集、anchor 兜底）；`geo_generate/repositories/optimization_analyses.py`（新增 `fail_pending_analysis` 条件置终态）
- 测试：`test_optimization_analysis_batch.py`（改 dispatch 失败断言为置 `failed`，新增重投回归）
- 文档：本文件
- 前端 / 迁移：无

### 验证方式

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/geo_generate/test_optimization_analysis_batch.py
backend/.venv/bin/python -m pytest -q backend/tests/geo_generate backend/tests/worker
```

- 专项 57 passed；`geo_generate` + `worker` 417 passed, 10 skipped；ruff + `git diff --check` 通过

## 2026-08-08 生成文章工作台优化分析执行

### 变更摘要

落地周期性优化分析执行：每周一 06:00（Asia/Shanghai）Cron + 两级 Dramatiq（`optimization_analysis` 队列）+ 7 天窗口范围选择 + 确定性 platform_results/优先级 + 人工异步重跑 API。情绪规则变更为「仅全部正面不优化」。优化理由 LLM 仍为 TODO（有待优化问题时批次 failed）。

### 影响范围

- 代码：`geo_generate/services/optimization_analysis.py`、`optimization_reason.py`；`api/optimization_analysis.py`；worker actors；scheduler jobs；compose worker
- 测试：`test_optimization_analysis_*.py`
- 文档：需求说明书 §9/§21/BR-003/§22；数据库设计 §8.3/§18；本文件；主题 `生成文章工作台/2026-08-08-生成文章工作台优化分析执行/`
- 前端 / 迁移：无

### 验证方式

```bash
# 规则纯函数
backend/.venv/bin/python -m pytest -v backend/tests/geo_generate/test_optimization_analysis_rules.py

# 判定 + 编排 + 批量
backend/.venv/bin/python -m pytest -v \
  backend/tests/geo_generate/test_optimization_analysis_evaluate.py \
  backend/tests/geo_generate/test_optimization_analysis_pipeline.py \
  backend/tests/geo_generate/test_optimization_analysis_batch.py

# API + 既有工作台回归
backend/.venv/bin/python -m pytest -v \
  backend/tests/geo_generate/test_optimization_analysis_api.py \
  backend/tests/geo_generate/test_article_api.py

# 生成域回归
backend/.venv/bin/python -m pytest -q backend/tests/geo_generate
```

- 局部目录检查；`git diff --check`

## 2026-08-08 文章详情编辑回显瘦身

### 变更摘要

文章详情与保存响应改为仅返回编辑回显字段：`id`、`title`、`content_markdown`、`status`、`updated_at`。发布信源、适配平台等展示信息只在列表接口返回；选题/配置快照继续落库但不经详情外泄。同步修正需求说明书编辑器展示口径。

### 影响范围

- 代码：`geo_generate/schemas/articles.py`（`ArticleDetail` 不再继承列表项）
- 测试：`test_article_api.py` 详情/保存响应键集断言
- 文档：`生成文章工作台/2026-08-08-生成文章工作台查询与编辑API/`（SPEC/PLAN/API接口文档/OpenAPI）；`生成文章工作台需求说明书.md` §13.1；本文件
- 前端 / 迁移：无（本仓库不改 `frontend/`；无 Alembic；库内快照结构不变）

### 验证方式

```bash
backend/.venv/bin/python -m pytest -q backend/tests/geo_generate/test_article_api.py
backend/.venv/bin/python \
  docs/geo-generate/生成文章工作台/2026-08-08-生成文章工作台查询与编辑API/export_openapi.py \
  --from-app
```

- 局部目录检查：主题文档与 OpenAPI 已同步；`git diff --check`

## 2026-08-08 生成文章工作台创作闭环 API 规格（修订）

### 变更摘要

修订创作闭环 API 规格：`POST .../article-config-candidates` 与 `POST .../generate-articles`（原草案创建路径 `/articles` 改名）本期只交付 API 骨架，业务未接入时分别返回 `50342` / `50343`；`DELETE .../articles/{article_id}` 实装数据库软删除（不删 OSS，文章不进 OSS）；原 DOCX 下载接口明确废弃。`delete_article_todo` 决议为软删。

### 影响范围

- 文档：`生成文章工作台/2026-08-08-生成文章工作台创作闭环API/SPEC.md`；本文件
- 代码 / 测试 / 迁移 / 前端：无（规格修订；`PLAN.md` 待 SPEC 确认后创建）
- 既有接口：不修改已实现的待优化问题、文章列表、文章详情和文章内容保存接口

### 验证方式

- 局部目录检查：主题目录命名符合规则；`SPEC.md` 已按修订更新；`PLAN.md` 待确认后创建
- 检查关联文档引用、标题结构、显式 TODO、敏感信息和最终 diff
- `git diff --check`

## 2026-08-08 生成文章工作台查询与编辑 API

### 变更摘要

落地生成文章工作台 4 个查询/编辑 HTTP API：待优化问题完整列表、文章分页列表、文章详情、`completed` 文章标题/正文覆盖保存。复用已有 ORM/仓储与 `ensure_project_tenant_access` 项目租户隔离；零 DB 迁移。响应不返回 `platform_results` / `reason_prompt`；`optimization_platforms` 由 `needs_optimization=true` 投影；非 `completed` 保存返回 `40944`。文章详情后续已瘦身为编辑回显五字段（见同日「文章详情编辑回显瘦身」条目）。

### 影响范围

- 代码：`geo_generate/schemas/articles.py`；`services/articles.py`；`api/articles.py`、`api/optimization_issues.py`；`api/__init__.py` 注册
- 测试：`test_article_api.py`；`test_api_contract.py`（鉴权与 OpenAPI 挂载）
- 文档：主题 `生成文章工作台/2026-08-08-生成文章工作台查询与编辑API/`（SPEC/PLAN；独立 `API接口文档.md`；独立 Apifox OpenAPI `article-workbench.openapi.json` + `export_openapi.py`）；本文件
- 说明：本主题联调文档与 OpenAPI **不合并**进 `docs/geo-generate/API接口文档.md` / `docs/geo-generate/apifox/geo-generate.openapi.json`
- 前端 / 迁移：无（本仓库不改 `frontend/`；无 Alembic）

### 验证方式

```bash
backend/.venv/bin/python -m pytest -q backend/tests/geo_generate/test_article_api.py
backend/.venv/bin/python -m pytest -q backend/tests/geo_generate
backend/.venv/bin/python \
  docs/geo-generate/生成文章工作台/2026-08-08-生成文章工作台查询与编辑API/export_openapi.py \
  --from-app
```

- 局部目录检查：主题含 SPEC/PLAN/API接口文档/`article-workbench.openapi.json`；本文件已同步；`git diff --check`；导出 `operations=4`（待优化问题 1 + 生成文章 3）

## 2026-08-07 知识库私有竞品隔离

### 变更摘要

知识库「添加竞品」新建/软删复活的 Brand 使用 `brand_type=kb_competitor`，不再出现在监测项目配置，也不进入监测分析/报告/采集的配置竞品范围。项目配置竞品仍为 `competitor`，「同步关注竞品」只消费该类。同名活动监测竞品可继续被添加接口复用（类型保持 `competitor`）。存量不做自动迁移。已落地：`geo_generate_0004` 扩展 `ck_geo_brand_type`；竞品/图片/向量化 scope 接受双类型。

### 影响范围

- 代码：`geo_monitoring/models.py`；`alembic/...geo_generate_0004_brand_type_kb_competitor.py`；`geo_generate/services/{scope,competitors,vectorize,assets}.py`；`task_types.py`
- 测试：`test_competitor_api.py`、`test_monitor_setup.py`、`test_task_types.py`
- 文档：`品牌知识库/2026-08-07-知识库私有竞品隔离/`（SPEC/PLAN）；同步关注竞品 / 品牌知识库 API 设计交叉引用；`API接口文档.md`；本文件
- 前端：无（本仓库不改 `frontend/`）

### 验证方式

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/geo_generate/test_competitor_api.py \
  backend/tests/geo_generate/test_task_types.py \
  backend/tests/geo_monitoring/test_monitor_setup.py
```

- 局部目录检查：主题含 SPEC/PLAN；本文件已同步；`git diff --check`

## 2026-08-07 品牌知识模板五视角重定义

### 变更摘要

固定知识模板由原 13 叶子项（基本信息/品牌定位/产品/服务/企业实力）替换为 5 个平行内容单元：品牌视角、销售视角、好评素材、官方宣传物料、红线事件。整份 Markdown 协议改为仅用一级 `# {title}` 切块与渲染，不再输出/解析 `##` 模板骨架；正文内 `##` 及更深标题视为正文。无 DB migration、无旧键清理；旧 `kb_key` 行可能残留但不参与 GET/PUT/AI 读写。

### 影响范围

- 代码：`backend/app/geo_generate/knowledge_template.py`、`services/knowledge_md.py`、`services/prompts.py`
- 测试：`test_knowledge_md.py`、`test_knowledge_api.py`、`test_ai_summary_api.py`、`test_kb_task_api.py` 等
- 文档：主题 `品牌知识库/2026-08-07-品牌知识模板五视角重定义/`（SPEC/PLAN）；`API接口文档.md` §5；`2026-08-05-品牌知识库API设计/SPEC.md` §8；本文件
- 前端：本仓库不改 `frontend/`；若按旧 `##` 拼装需联调适配

### 验证方式

```bash
backend/.venv/bin/python -m pytest -q backend/tests/geo_generate
```

- 局部目录检查：主题含 SPEC/PLAN；本文件已同步；`git diff --check`

## 2026-08-07 生成文章工作台数据库设计

### 变更摘要

生成文章工作台数据访问层已落地（方案 B）：三张表 `geo_optimization_analysis` / `geo_optimization_issue` / `geo_generate_article` 的 ORM、Alembic 迁移 `geo_generate_0005`（无 DB 级 FOREIGN KEY），以及函数式仓储 `optimization_analyses` / `optimization_issues` / `articles`（含最新成功批次、唯一约束行为、文章分页 / keyword / 软删原语）。不包含 service / API / §18 TODO 实装；不保存 `analysis_rule_version` 等无消费方冗余字段。列名统一 `optimization_snapshot`；revision 链自 `geo_generate_0004`。

### 影响范围

- 代码：`backend/app/geo_generate/models.py`；`repositories/optimization_analyses.py`、`optimization_issues.py`、`articles.py`
- 迁移：`alembic/versions/20260807_0036-geo_generate_0005_article_workbench.py`（`geo_generate_0005`）
- 测试：`test_models.py`；`test_article_workbench_repositories.py`
- 文档：主题 `生成文章工作台/2026-08-07-生成文章工作台数据库设计/`（SPEC/PLAN/说明书）；本文件
- 前端 / API：无（本期不交付接口）

### 验证方式

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/geo_generate/test_models.py \
  backend/tests/geo_generate/test_article_workbench_repositories.py
backend/.venv/bin/alembic -c backend/alembic.ini heads
backend/.venv/bin/alembic -c backend/alembic.ini upgrade head --sql
```

- 局部目录检查：主题含 SPEC/PLAN/说明书；说明书「对应规格」指向 `./SPEC.md`；本文件已同步；`git diff --check`

## 2026-08-07 素材已使用状态

### 变更摘要

素材全生命周期新增 `MaterialStatus.used`（页面「已使用」），表示属于当前生效品牌知识的素材集合（最近一次成功 `ai_summarize` 勾选集）。AI 归纳勾选由仅 `ready` 放宽为 `ready ∪ used`；任务终态 `success`（含命中 `input_hash` 去重的既有成功任务）后幂等重算：勾选集 → `used`，同品牌原 `used` 未勾选者 → `ready`；失败不改素材状态。`used` 删除路径与 `ready` 一致，不可再触发 `/parse`。本交付为后端；前端文案映射 `ready→待使用`、`used→已使用` 已登记为契约。

### 影响范围

- 代码：`backend/app/geo_generate/schemas/common.py`、`models.py`、`repositories/materials.py`、`services/knowledge.py`、`services/materials.py`
- 迁移：`geo_generate_0003`（`ck_geo_brand_material_status` 增加 `'used'`；文件 `20260807_0034-geo_generate_0003_material_used_status.py`）
- 测试：`test_ai_summary_api.py`、`test_material_api.py`、`test_material_parse_api.py`、`test_models.py`
- 文档：主题 `品牌知识库/2026-08-07-素材已使用状态/`（SPEC/PLAN）；`API接口文档.md`；库设 `status` 枚举/CHECK；`品牌知识库页面功能说明.md` §6.3；本文件
- 前端：本仓库后端任务不改 `frontend/`；列表展示与勾选放宽待前端对接

### 验证方式

```bash
backend/.venv/bin/python -m pytest -q backend/tests/geo_generate
backend/.venv/bin/alembic -c backend/alembic.ini heads
backend/.venv/bin/alembic -c backend/alembic.ini upgrade head --sql
```

- 局部目录检查：`2026-08-07-素材已使用状态/` 含 SPEC/PLAN；本文件已同步；`git diff --check`

## 2026-08-07 图片库列表排序统一为 updated_at 降序

### 变更摘要

图片库分页列表 `GET .../brand-kb/images` 排序由 `sort_order ASC, id ASC` 统一为 `updated_at DESC, id DESC`，与素材库、链接库一致：最近上传/更新的图片排最前。原图片 `sort_order` 恒为 0 且无接口维护，改动前实际等价于 `id ASC`；`sort_order` 列仍保留在图片输出 schema 中，仅不再参与列表排序。

### 影响范围

- 代码：`backend/app/geo_generate/repositories/images.py`、`backend/app/geo_generate/models.py`
- 迁移：**待 rebase**（索引变更计划为后续 revision，如 `geo_generate_0004`（`down_revision = geo_generate_0003`）：删除 `ix_geo_kb_image_brand_sort`，新增 `ix_geo_kb_image_brand_updated(brand_id, updated_at)`；迁移文件尚未合入 `backend/alembic/versions/`，暂存 `.superpowers/sdd/parked/`）
- 测试：`backend/tests/geo_generate/test_repositories.py`

### 验证方式

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/geo_generate/test_repositories.py \
  -k "image_list"
```

## 2026-08-06 素材列表返回 oss_id

### 变更摘要

素材分页列表 `GET .../brand-kb/materials` 的 `MaterialListItem` 增加返回 `oss_id`，便于列表直接拼装 OSS 访问；仍不返回 `parsed_content` / `content_hash` / `source_url`（详情接口不变）。

### 影响范围

- 代码：`backend/app/geo_generate/schemas/materials.py`
- 测试：`backend/tests/geo_generate/test_material_api.py`
- 文档：`docs/geo-generate/API接口文档.md`；`PLAN-01-素材库.md`；本文件；OpenAPI 导出

### 验证方式

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/geo_generate/test_material_api.py \
  -k "material_list or material_detail"
```

## 2026-08-06 向量服务接入

### 变更摘要

已落地 GEO 知识库 HTTP 客户端与同步向量化执行器（详见 [`2026-08-06-向量服务接入/SPEC.md`](品牌知识库/2026-08-06-向量服务接入/SPEC.md)）：

- **`KnowledgeBaseClient`**：`ingest`（upload→slice）/ `delete` / `search` / `health`；`HttpKnowledgeBaseClient` + `FakeKnowledgeBaseClient`；业务层禁止直接拼 raw-data URL。
- **配置**：`GEO_GENERATE_KB_BASE_URL` / `GEO_GENERATE_KB_TENANT_ID` / `GEO_GENERATE_KB_API_KEY` / `GEO_GENERATE_KB_TIMEOUT_SECONDS` / `GEO_GENERATE_VECTORIZE_STALE_SECONDS`；`APP_ENV=prod` 缺 KB 配置 fail-fast。
- **数据**：`geo_brand_material.vector_raw_id`、`geo_competitor_kb.vector_raw_id`（Alembic `geo_generate_0002`）；页面 API 默认不返回。
- **素材**：`POST .../parse` 成功后同请求内同步执行 `material_vectorize`（`trigger_type=material_parsed`）；成功写入 `vector_raw_id`；向量失败不回退 `parse_failed`。
- **竞品**：create / update / delete 后同请求内同步执行 `competitor_vectorize` 到终态；替换先删后写。
- **素材删除**：OSS 删除后、**先**向量 `delete`（有 `vector_raw_id` 时），再 `kb_rebuild`；向量失败 → `deletion_failed`，不假成功；无 ID 跳过远端 delete。
- **`search`**：客户端契约与 HTTP 映射已落地并有单测；**生成文章工作台等产品检索调用仍不在本期**。

### 影响范围

- 代码：`services/knowledge_base.py`、`services/vectorize.py`、`services/materials.py`、`services/competitors.py`、`services/knowledge.py`、`api/deps.py`、`core/config.py`；迁移 `geo_generate_0002`
- 测试：`test_knowledge_base_client.py`、`test_vectorize.py`、`test_material_api.py`、`test_competitor_api.py`、`test_config.py`
- 文档：本主题 SPEC/PLAN；主 SPEC §2.2 / §18；删除联动 SPEC；`API接口文档.md`；库设 §8；本文件「素材删除联动」条目

### 验证方式

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/geo_generate/test_knowledge_base_client.py \
  backend/tests/geo_generate/test_vectorize.py \
  backend/tests/geo_generate/test_material_api.py \
  backend/tests/geo_generate/test_competitor_api.py \
  --timeout=60
```

- 局部目录检查（`2026-08-06-向量服务接入/` 含 SPEC/PLAN、内部引用有效）；`git diff --check`

## 2026-08-06 生成域 OSS 确认统一 confirm-batch

### 变更摘要

- 生成域弃用单对象 OSS `confirm`：素材创建、品牌 Logo、图片创建统一调用 `confirm-batch`。
- `confirm_oss_entity` 替换为 `confirm_oss_entities`（add → flush → 一次 `confirm_batch`）。
- 报告侧 `/confirm` 行为不变。

### 影响范围

- 代码：`oss_confirmation.py`、`materials.py`、`profile.py`、`assets.py`
- 测试：`test_oss_confirmation.py`、`test_material_api.py`、`test_profile_api.py`、`test_asset_api.py`
- 文档：本主题 SPEC/PLAN；旧 OSS SPEC；品牌知识库 API SPEC；API 接口文档；本文件

### 验证方式

- pytest：`tests/geo_generate`（或上述专项）
- 局部目录检查；`git diff --check`

## 2026-08-06 任务阶段自动重试本版暂缓

### 变更摘要

- **本交付版不做**品牌知识库任务阶段后端自动重试与最终失败补偿循环（含 AI 归纳 / 删除联动 `kb_rebuild` 的「最多 3 次」、素材解析后台自动重试）。
- 同步执行路径保持单次尝试后写终态；`retry_count` 字段与 `0..3` 约束保留，本版恒为 `0`、不递增。
- 失败后的人工路径不变：素材再调 `POST .../parse`；同 `input_hash` 的 `failed` 任务直返不重跑；变更输入后创建新任务；删除失败可再调 `DELETE`。

### 影响范围

- 代码：无改动
- 文档：品牌知识库 API SPEC §6.6 / §18；执行器 SPEC §1 / §2.2；API 接口文档；需求说明书实现边界；库设 `retry_count` 口径；本文件

### 验证方式

- 局部目录检查；`git diff --check`

## 2026-08-06 素材删除联动 kb_rebuild 同步执行

### 变更摘要

- `DELETE .../brand-kb/materials/{id}` 在 OSS 删除受理后，同请求内同步执行 `trigger_type=material_deleted` → `task_type=kb_rebuild`（复用 AI 归纳全量覆盖路径）。
- 成功：任务 `success`，素材 `deleted`（含软删除）；失败：任务 `failed`，素材 `deletion_failed`（可再次 DELETE 重试，不重复调 OSS）。
- 删除品牌下最后一份 ready 素材时跳过 LLM，全量清空知识项为 `empty`。
- 向量清理已随 [`2026-08-06-向量服务接入`](品牌知识库/2026-08-06-向量服务接入/SPEC.md) 落地：有 `vector_raw_id` 时先远端 `delete`，失败 → `deletion_failed` 且不进入 `kb_rebuild`；无 ID 跳过远端 delete。
- 不引入异步 worker。
- **补丁：** `success` 短路须 `trigger_id` 与当前素材一致，避免跨世代同 `input_hash`（含 empty-hash）误跳过重构/清空；`find_task_by_input_hash` 按 `id DESC` 取最新。

### 影响范围

- 代码：`services/knowledge.py`、`services/materials.py`、`api/materials.py`、`repositories/kb_tasks.py`
- 测试：`test_material_api.py`（及 AI 归纳回归）
- 文档：`2026-08-06-素材删除联动kb_rebuild/` SPEC/PLAN；主 SPEC §7.5；API 接口文档 §1.6/§4.5/§C.3；本文件

### 验证方式

- pytest：`backend/tests/geo_generate/test_material_api.py`、`test_ai_summary_api.py`（含跨世代 empty-hash）
- 局部目录检查；`git diff --check`

## 2026-08-06 竞品别名智能生成

### 变更摘要

- 新增预览接口 `POST /api/geo-generate/projects/{project_id}/competitors/generate-aliases`：根据表单草稿（`brand_name` 必填，`description` / `url` 可选）同步调用生成域 LLM，返回规范化后的 `{ "aliases": string[] }`。
- **不写库**、**不创建** `geo_brand_kb_task`；用户点「确定」仍走既有创建/编辑竞品接口落库。
- 前端约定：成功时用返回的 `aliases` **整表替换**别名字段。
- 错误码：`40400`（跨租户）、`422`（Body 校验）、`50340`（LLM 未配置）、`50341`（LLM/解析/规范化后为空）。

### 影响范围

- 代码：`api/competitors.py`、`services/competitors.py`、`services/prompts.py`、`schemas/competitors.py`、`api/deps.py`
- 测试：`test_competitor_alias_generate.py`
- 文档：本主题 SPEC/PLAN；主 SPEC §2.2/§6.5/§11.7；API 接口文档；OpenAPI；页面功能说明 §9.4；本文件

### 验证方式

- pytest：`backend/tests/geo_generate/test_competitor_alias_generate.py`（或 `-k generate_aliases`）
- 局部目录检查；`git diff --check`

## 2026-08-06 生成域 OSS 配置合并

### 变更摘要

- 删除 `GEO_GENERATE_OSS_*`；生成域素材/图片 confirm、delete 与报告侧共用 `OSS_*`。
- `get_oss_confirmer` / `get_oss_deleter` 改为返回同一 `get_oss_client()`（同一 token 缓存）。
- 生产 fail-fast 不再额外要求生成域独立 OSS 账号。

### 影响范围

- 代码：`config.py`、`oss_client.py`、`geo_generate/api/deps.py`
- 测试：`test_config.py`、`test_oss_client.py`
- 文档：本主题 SPEC/PLAN；生成域 OSS SPEC；品牌知识库 API SPEC；需求说明书配置段；`.env.example`；`README.md`；本文件

### 验证方式

- pytest：`test_config.py`（含 env.example 白名单）、`test_oss_client.py`、`tests/geo_generate`
- 局部目录检查；`git diff --check`

## 2026-08-06 素材上传与解析解耦

### 变更摘要

- 创建素材接口不变（OSS confirm → `pending`，不自动解析）。
- `POST .../parse` 改为 multipart 字段 `file` 提交二进制；不再从 OSS 下载。
- 删除 `POST .../parse-retry`；失败重试与首次解析同一接口。
- 移除 `oss_download` 占位依赖。

### 影响范围

- 代码：`services/materials.py`、`api/materials.py`、`api/deps.py`；删除 `oss_download.py`
- 测试：`test_material_parse_api.py`、`test_material_api.py`；删除 `test_oss_download.py`
- 文档：本主题 SPEC/PLAN；执行器 SPEC；主 SPEC；API接口文档；OpenAPI；本文件

### 验证方式

- pytest geo_generate（含 multipart pending→ready、空文件 422、parse-retry 404）
- 局部目录检查；`git diff --check`

## 2026-08-06 生成文章工作台标准需求说明书

### 变更摘要

依据新版线上原型及确认后的业务口径，退役原 `SPEC.md`，形成面向产品、研发和测试的《生成文章工作台需求说明书》：

- **逐平台判断**：提及率或情绪结论按 AI 平台分别计算，问题只展示未达到标准的平台；不再以跨平台综合结果替代平台级判断。
- **多选题综合创作**：一次选择 1–5 个待优化问题、生成 1–5 篇文章；每篇文章综合全部已选问题，不建立问题与文章的一一映射。
- **发布配置候选接口边界**：发布信源、适配平台和文章类型均由正式产品接口返回；当前只保留显式 `TODO`，不在需求中预设候选计算、映射或校验逻辑，也不使用页面固定值、默认值或模拟结果。
- **文章主记录**：移除“创作记录”页面和创作任务级产品状态；每篇文章独立保存完整选题分析快照、发布信源、适配平台、文章类型和配图。
- **前端筛选与固定分类栏**：后端返回当前项目完整待优化问题数据；意图 / 核心词 / 优先级 / 文本筛选由前端执行；左侧意图和核心词从原始响应生成，筛选过程中不隐藏选项、不改变选项集合或原始数量。
- **新版页面行为**：补充五项选择上限、1–5 篇文章数量、文章标题搜索、10 / 20 / 50 分页、富文本工具栏、图片库选择及新增、DOCX 导出和不可恢复删除确认。
- **删除旧配置**：取消目标字数档位和期望图片数量；文章配图改为每篇直接选择多张图片且允许不配置。
- **业务流程细化**：补充业务角色、前置条件、数据依赖、总体流转图、待优化分析、前端选题筛选、发布配置候选接口边界、三步创作、生成状态、编辑、导出、删除、异常分支、规则矩阵、数据留痕和验收要求。

### 影响范围

- `docs/geo-generate/生成文章工作台/生成文章工作台需求说明书.md`
- 原 `docs/geo-generate/2026-08-05-生成文章工作台/SPEC.md` 已退役。
- 本次只更新产品需求文档，不包含数据库、API、前后端实现或测试变更。

### 验证方式

- 对照线上原型核对文章列表、三步创作向导、配图选择、在线编辑、DOCX 导出和删除确认。
- 检查待优化平台与适配平台定义不混用。
- 检查选题数量、文章数量、前端筛选边界和发布配置候选接口 `TODO` 在正文与验收标准中一致。
- 检查 Mermaid 流程、业务规则、异常分支和验收标准可相互追溯。
- 检查内部结构、敏感信息、`git diff --check` 和最终 diff。

## 2026-08-06 品牌形象编辑

### 变更摘要

已落地品牌知识库页「品牌形象」专用接口：

- **查询**：`GET /api/geo-generate/projects/{project_id}/brand-kb/profile` 按项目解析唯一目标品牌，返回 `brand_name`、`description`、`logo_oss_id`、`updated_at`；不返回 Logo URL。
- **保存**：`PUT .../profile` 全量提交 `brand_name`（1–255）、`description`（1–500，必填）、`logo_oss_id`（键必出现，`null` 清空）；同项目重名 → `40012`。
- **Logo OSS 编排**：换 Logo 时 confirm 新对象（`biz_id=brand.id`）后 commit，再尽力删除旧对象；旧对象删除失败只记日志，接口仍成功；新对象 confirm 失败回滚 → `50220`。
- **边界**：不联动品牌知识 Markdown 知识项、不创建 `geo_brand_kb_task`、无新 migration（复用 `geo_brand.logo_oss_id`）。

### 影响范围

- 代码：`backend/app/geo_generate/api/profile.py`、`services/profile.py`、`schemas/profile.py`；`api/__init__.py` 注册 router
- 测试：`backend/tests/geo_generate/test_profile_api.py`（12 项）
- 规格：`docs/geo-generate/品牌知识库/2026-08-06-品牌形象编辑/`（`SPEC.md`、`PLAN.md`）；主契约 `docs/geo-generate/品牌知识库/2026-08-05-品牌知识库API设计/SPEC.md`（§2.2 移除排除项、§6.2.1 profile 路由）
- 联调文档：`docs/geo-generate/API接口文档.md`（§2.15 BrandProfile、§3.3 / §6 品牌形象；接口规模 29）；`docs/geo-generate/apifox/`（OpenAPI 含 profile，`operations=29`）

### 验证方式

```bash
backend/.venv/bin/python -m pytest -q backend/tests/geo_generate/test_profile_api.py
```

- GET：返回目标品牌字段；无目标品牌 / 跨租户 → `40400`
- PUT：文案更新；Logo 不变不 confirm/delete；换 Logo confirm+delete 旧；`logo_oss_id=null` 清空并 delete 旧；confirm 失败 → `50220` 且库未改；旧 delete 失败仍 `code=0`；重名（含软删同名撞唯一约束）→ `40012`；介绍空/超 500 → `422`
- 局部目录检查：`2026-08-06-品牌形象编辑` 含 `SPEC.md` / `PLAN.md`；`FEATURE_CHANGES.md` 已同步；`git diff --check`

## 2026-08-05 素材解析与 AI 归纳执行器

### 变更摘要

已落地素材解析与 AI 归纳执行器：

- **解析器抽象层**：`services/parsers.py`（txt / markdown / docx 工厂 + 规范化）；`requirements.txt` 新增 `python-docx`。
- **素材解析**：`POST /api/geo-generate/projects/{project_id}/brand-kb/materials/{material_id}/parse` 同步受理解析（`pending / parse_failed / 超时 parsing → parsing → ready / parse_failed`，不创建任务）；`parse-retry` 复用同一链路（仅 `parse_failed`）；未超时 `parsing` / `ready` 等 → `40941`；超时 `parsing` 由 `/parse` 回收重入。
- **AI 归纳**：`POST /api/geo-generate/projects/{project_id}/brand-kb/ai-summaries` 同步执行一次生成域 LLM 调用并**全量覆盖**写 `origin_type=ai` 知识版本、切换知识项指针（含覆盖 `manual_locked` 人工项后 `update_mode` 置回 `auto`）；响应 `status` 为终态 `success` / `failed`。
- **同步认领**：禁止「命中非终态后跳过执行」；未超时非终态 → `40943`；超时非终态 / 超时 `parsing` → 回收并执行到终态。
- **生成域 LLM**：`services/llm.py`（`GEO_GENERATE_LLM_*`，openai-compatible，不依赖 `geo_monitoring.agents.llm`）与 `services/prompts.py`。
- **OSS 下载占位**：`services/oss_download.py::download_material_bytes` 暂抛 `UnsupportedMaterialSourceError`（待 AI 中台下载端点）；**该端点是端到端将素材推进到 `ready` 的前置依赖**，解析链路与单测通过 fake 注入覆盖。

### 影响范围

- 代码：`backend/app/geo_generate/services/parsers.py`、`oss_download.py`、`llm.py`、`prompts.py`、`materials.py`、`knowledge.py`；`api/materials.py`（`/parse`）、`api/knowledge.py`、`api/deps.py`；`backend/app/core/config.py`；`backend/requirements.txt`（`python-docx`）
- 测试：`backend/tests/geo_generate/test_parsers.py`、`test_material_parse_api.py`、`test_ai_summary_api.py`、`test_generate_llm.py`、`test_oss_download.py`；既有 `test_material_api.py` / `test_knowledge_api.py` / `test_kb_task_api.py` 断言同步更新
- 规格：`docs/geo-generate/品牌知识库/2026-08-05-素材解析与AI归纳执行器/`（`SPEC.md`、`PLAN.md`）；主契约 `docs/geo-generate/品牌知识库/2026-08-05-品牌知识库API设计/SPEC.md`（§2.3 / §3 / §7.4 / §7.5 / §8.4 / §12.3 / §13.3 / §14 `40943` / §17.3 / §18）
- 联调文档：`docs/geo-generate/API接口文档.md`（§1.6 / §2.5 / §3.1 / §4.4–§4.5 / §5.3 / 附录 A `40943` / 附录 C.3；接口规模 27）；`docs/geo-generate/apifox/`（OpenAPI 含 `/parse`，素材库 6 个接口）
- 配置：`GEO_GENERATE_LLM_BASE_URL` / `GEO_GENERATE_LLM_API_KEY` / `GEO_GENERATE_LLM_MODEL` / `GEO_GENERATE_LLM_TIMEOUT_SECONDS`（默认 120）、`GEO_GENERATE_MATERIAL_PARSE_STALE_SECONDS`（默认 300）、`GEO_GENERATE_AI_SUMMARY_STALE_SECONDS`（默认 300，须 `> LLM_TIMEOUT`）；`APP_ENV=prod` 下 LLM base_url / key / model 必填

### 验证方式

```bash
backend/.venv/bin/python -m pytest -q backend/tests/geo_generate
```

- 解析器纯函数单测（txt BOM/CRLF/空文件、markdown、docx 段落+表格、未实现类型抛错）
- 解析链路：`pending -> parse -> ready`、`parse_failed -> parse-retry -> ready`、`ready`/未超时 `parsing` → 40941、超时 `parsing` → `/parse` 回收、下载不可用 → `parse_failed`
- AI 归纳：成功写 `ai` 版本切指针（含覆盖 `manual_locked` 置回 `auto`）、空项清空、LLM 失败任务 `failed` 且知识不动、未超时非终态 → 40943、超时非终态回收执行、终态直返、素材非 `ready` 拒绝
- 局部目录检查：`2026-08-05-素材解析与AI归纳执行器` 含 `SPEC.md` / `PLAN.md`、主 SPEC 引用有效；`API接口文档.md` 路由总览与 OpenAPI `operations=27` 一致；`git diff --check`

> **运维注意**：生产环境须配置 `GEO_GENERATE_LLM_*`；AI 中台素材 OSS 下载端点未就绪前，真实 `/parse` 会因下载不可用进入 `parse_failed`，素材无法到达 `ready`。

## 2026-08-05 生成域 OSS 确认与删除

### 变更摘要

已落地生成域 OSS 确认与删除：扩展 `OSSClient` 支持 `confirm_batch` / `delete_batch`；生成域独立账号 `GEO_GENERATE_OSS_*`（与报告侧 token 缓存隔离）；素材创建走单对象 `confirm`；图片创建改为一次 `confirm-batch` + 整批原子（响应仅 `items`，无 `failed` 部分成功）；素材/图片/竞品删图走真实 `delete-batch`；`image_ids` 上限 `1..50`；竞品关联活动图片 >50 时删除前返回 `422`。

### 影响范围

- 代码：`backend/app/geo_monitoring/reports/oss_client.py`、`backend/app/core/config.py`、`backend/app/geo_generate/api/deps.py`、`schemas/assets.py`、`services/assets.py`、`services/competitors.py`、相关测试与 `.env.example`
- 规格：`docs/geo-generate/2026-08-05-生成域OSS确认与删除/`（`SPEC.md`、`PLAN.md`）
- 文档：`docs/geo-generate/品牌知识库/2026-08-05-品牌知识库API设计/SPEC.md`（§5 / §9 / 验收）、`docs/geo-generate/API接口文档.md`、`docs/geo-generate/apifox/geo-generate.openapi.json`、需求规格说明书 §3.0 等（已先修订）

### 验证方式

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/geo_monitoring/reports/test_oss_client.py \
  backend/tests/test_config.py \
  backend/tests/geo_generate/test_asset_api.py \
  backend/tests/geo_generate/test_material_api.py \
  backend/tests/geo_generate/test_competitor_api.py \
  backend/tests/geo_generate/test_oss_confirmation.py
```

- `backend/.venv/bin/python docs/geo-generate/apifox/export_openapi.py --from-app`
- 局部目录检查：`2026-08-05-生成域OSS确认与删除` 含 `SPEC.md` / `PLAN.md`；`FEATURE_CHANGES.md` 已同步

## 2026-08-05 同步关注竞品 API

### 变更摘要

新增显式同步接口 `POST /api/geo-generate/projects/{project_id}/competitors/sync`：将项目监测配置中的活动竞品 Brand 同步为 `geo_competitor_kb`，供竞品页列表展示与后续编辑。

- **显式同步**：不在 GET 竞品列表为空时自动回填。
- **已有活动 KB**：跳过，不覆盖。
- **软删 KB**：复活并复用原 `competitor_kb_id`；`aliases` / `description` / `url` 清空。
- **首次新建**：尽量回填监测别名 / `description` / `official_domain`（URL 须带 scheme）。
- **不创建**向量任务（`geo_brand_kb_task`）。

### 影响范围

- 接口：`POST /api/geo-generate/projects/{project_id}/competitors/sync`
- 代码：`backend/app/geo_generate/api/competitors.py`、`services/competitors.py`、`schemas/competitors.py`
- 规格：`docs/geo-generate/品牌知识库/2026-08-05-同步关注竞品/`（`SPEC.md`、`PLAN.md`）
- 文档：`docs/geo-generate/品牌知识库/2026-08-05-品牌知识库API设计/SPEC.md`（§2.2 / §6.5 / §11.6）、`docs/geo-generate/API接口文档.md`（§2.12 / §3.5 / §9.6）
- Apifox：`docs/geo-generate/apifox/`（OpenAPI 含 sync；竞品 tag 6 个接口；总 26 operations）

### 验证方式

- `backend/.venv/bin/python -m pytest -q backend/tests/geo_generate/test_competitor_api.py -k sync`（含新建、跳过、复活清空、跨租户、空配置、GET 无自动回填）
- `backend/.venv/bin/python docs/geo-generate/apifox/export_openapi.py --from-app` → `operations=26`，竞品 tag 含 `POST .../competitors/sync`
- 局部目录检查：`2026-08-05-同步关注竞品` 目录含 `SPEC.md` / `PLAN.md`；`FEATURE_CHANGES.md` 已同步

## 2026-08-05 GEO 生成域 Apifox OpenAPI：按页面模块分组 tags

### 变更摘要

导出脚本按页面模块写入独立 OpenAPI tags（素材库 / 品牌知识 / 图片分组 / 图片库 / 链接 / 竞品 / 处理任务），并降级为 OpenAPI `3.0.3`（`anyOf+null` → `nullable`），便于 Apifox 按目录分组显示。重新导入 `geo-generate.openapi.json` 即可。无接口行为变更。

### 影响范围

- 文档：`docs/geo-generate/apifox/geo-generate.openapi.json`、`export_openapi.py`、`README.md`

### 验证方式

- tags 共 7 组、operation 合计以当前导出为准（同步关注竞品落地后为 **26**）；`openapi` 字段为 `3.0.3`
- Apifox「导入数据 → OpenAPI/Swagger」后侧栏按上述目录分组

## 2026-08-05 新增 GEO 生成域 Apifox OpenAPI 导入包

### 变更摘要

新增 Apifox 可导入的 OpenAPI JSON 与导出脚本：从运行中的 FastAPI `/openapi.json` 过滤 `/api/geo-generate`（25 个接口），输出 `docs/geo-generate/apifox/geo-generate.openapi.json`；附 `export_openapi.py` 与导入说明。无接口行为变更。

### 影响范围

- 文档：`docs/geo-generate/apifox/`（`geo-generate.openapi.json`、`export_openapi.py`、`README.md`）
- 交叉引用：`docs/geo-generate/API接口文档.md` 文首增加 Apifox 导入入口

### 验证方式

- JSON 含 16 条 path、25 个 operation；Apifox「导入 → OpenAPI」可加载
- `backend/.venv/bin/python docs/geo-generate/apifox/export_openapi.py --from-url http://127.0.0.1:8000/openapi.json` 可重生成

## 2026-08-05 新增 GEO 生成侧 API 接口文档

### 变更摘要

新增面向联调与集成的接口总文档 `docs/geo-generate/API接口文档.md`，体例对齐监测侧 `docs/API接口文档.md`：覆盖 `/api/geo-generate` 下素材、品牌知识、图片分组、图片、链接、竞品、统一处理任务共 25 个接口，以及公共模型、错误码、枚举与 OSS/异步边界说明。无接口行为变更。

### 影响范围

- 文档：`docs/geo-generate/API接口文档.md`（新建）
- 事实来源：当前 `backend/app/geo_generate/` 源码与 schema；规格引用 `docs/geo-generate/品牌知识库/2026-08-05-品牌知识库API设计/SPEC.md`

### 验证方式

- 对照 OpenAPI Tag「GEO 生成与分析」路径清单与文档第 3 章路由总览一致（25 个接口）
- 文档内部锚点与 `FEATURE_CHANGES.md` / SPEC 引用可解析；`git diff --check` 通过

## 2026-08-05 生成文章工作台 PRD 定稿

> 历史记录：本节记录第一版 PRD 口径。其中信源聚合规则已被上方 2026-08-06 V1.1 口径覆盖；当前以“发布信源和文章类型由 `TODO` 接口返回”为准。

### 变更摘要

完成生成文章工作台第一版产品需求收敛：

- 优化任务按“项目 × 问题 × 所有 AI 平台”综合分析，仅纳入非品牌导向且目标品牌提及率低于 60% 的问题，以及品牌导向且情绪为“褒贬不一”或“纯负面”的问题。
- 采用“当前优化任务 + 创作任务快照”结构，保留精确 `run_ids`、监测时间范围、综合指标、优化依据和文章配置历史事实。
- 信源平台按规范化域名去重，并返回引用该信源的 AI 平台集合；每篇文章只能选择一个信源平台。
- 本期交付范围收敛为文章创作配置、在线编辑、手动保存和单篇 DOCX 导出。
- 文章生成执行、调度与 Run 选择、文章模板、图片自动插入和排版均保留为显式 TODO，不构造模拟成功路径。

### 影响范围

- 原第一版规格已由 `docs/geo-generate/生成文章工作台/生成文章工作台需求说明书.md` 替代。
- 后端、前端、数据库和 API 尚未实施；待 PRD 最终审阅后另行形成实施计划。

### 验证方式

- 检查规格与已确认的优化准入、信源聚合、创作快照、编辑和 DOCX 导出规则一致。
- 检查目录命名、标题结构、TODO 边界和内部引用。
- 执行 `git diff --check`。

## 2026-08-05 品牌知识库 API 审查问题修复：审计字段、分组归属、OSS 空删除与写响应状态

### 变更摘要

按代码审查结论修复品牌知识库 API 的契约与功能问题：

- **审计字段补齐（SPEC §4.1）**：素材、图片分组、图片、知识项、`kb_manual` 任务、知识版本、素材/AI 归纳/竞品任务的创建统一 `stamp_tenant_fields`（写入 `tenant_id` / `created_by` / `updated_by`）；解析重试、素材删除受理、图片批量删除、竞品编辑与整体删除等更新/软删路径刷新 `updated_by`（新增 `stamp_updated_by`，不覆盖 `created_by` / `tenant_id`）。
- **图片创建归属校验前置**：`group_id` 归属与竞品非空校验提到 `fileList` 逐张短事务前，无效分组整请求 `40400`（不再落入 `failed` 部分成功）；移除逐张循环内的重复校验。
- **OSS 空删除跳过**：竞品删除与图片批量删除在无关联 `oss_id` 时跳过 OSS `delete_many` 调用；有对象才调用。OSS delete HTTP 客户端仍为 SPEC §5.4 TODO。
- **竞品写响应状态回填**：创建/编辑响应与列表/详情一致，统一按最新任务状态回填 `vector_task_status`（无任务为 `null`）；复用 `parse_aliases` / `latest_task_statuses`，消除别名拆分重复实现。
- **哈希工具去重**：知识服务复用 `task_inputs.canonical_sha256` / `sha256_text`，移除本地重复实现。
- **文档修正**：接口前缀清单中 `brand-kb/image-groups` 更正为 `image-groups`。

### 影响范围

- 代码：`backend/app/geo_monitoring/services/tenant_access.py`（新增 `stamp_updated_by`）、`backend/app/geo_generate/services/`（materials / assets / knowledge / competitors）、`backend/app/geo_generate/api/competitors.py`。
- 测试：`backend/tests/geo_generate/test_material_api.py`、`test_asset_api.py`、`test_knowledge_api.py`、`test_competitor_api.py`（新增审计字段、无图竞品删除、无效分组整请求失败、幂等 PUT 状态回填断言）。

### 验证方式

- `backend/.venv/bin/python -m pytest -q backend/tests/geo_generate`（187 passed）
- `backend/.venv/bin/python -m pytest -q backend/tests/test_security.py backend/tests/test_api_contract.py`（26 passed）
- `git diff --check` 通过。

## 2026-08-05 品牌知识库 API 交付收口

### 变更摘要

新增 `/api/geo-generate` 品牌知识库 API 全量交付并完成契约收口：

- **能力范围**：素材库、知识 Markdown 整份读写、图片分组与统一图片（按 `brand_id`）、链接、竞品信息、统一处理任务查询与 AI 归纳受理。
- **上传与 OSS**：前端直传 OSS；后端单对象 confirm（素材）与 `fileList` 逐张独立 confirm（图片）；删除走后端 OSS delete / delete_many，失败回滚数据库事务（`50220` / `50221`）。
- **无伪执行**：AI 归纳、向量化与素材解析执行器未交付；API 仅创建真实业务记录与 `pending` 任务（`retry_count=0`、`completed_at=null`），AI 归纳不新增 `BrandKbRevision`。
- **租户隔离**：跨租户访问项目下素材/任务/图片删除/竞品等资源统一 `40400`，不泄露资源存在性。

### 影响范围

- 接口前缀：`/api/geo-generate/projects/{project_id}/...`（`brand-kb/materials`、`brand-kb/knowledge-items`、`brand-kb/ai-summaries`、`image-groups`、`brand-kb/images`、`brand-kb/links`、`competitors`、`kb-tasks`）。
- 代码：`backend/app/geo_generate/`（api / schemas / services / repositories）、`backend/app/api/router.py`。
- 测试：`backend/tests/geo_generate/`（含 `test_api_contract.py` 跨租户参数化、`test_knowledge_api.py` / `test_kb_task_api.py` / `test_competitor_api.py` 无伪执行断言等）。
- 规格与计划：`docs/geo-generate/品牌知识库/2026-08-05-品牌知识库API设计/`（`SPEC.md`、`PLAN.md`、`PLAN-00`～`PLAN-06`）。

### 验证方式

- `backend/.venv/bin/python -m pytest -q backend/tests/geo_generate`
- `backend/.venv/bin/python -m pytest -q backend/tests/test_security.py backend/tests/test_api_contract.py`
- 文档局部检查：`SPEC.md` / `PLAN.md` / `PLAN-00`～`PLAN-06` 齐全；内部 `.md` 引用目标存在；模拟/伪造/静默降级仅出现在禁止性语义；`git diff --check` 通过。

## 2026-08-05 品牌知识库图片 API 收敛：统一图片接口（按 brand_id 归属、fileList 批量、唯一批量删除）

### 变更摘要

目标品牌图片与竞品图片合并为统一图片 API，按 `brand_id` 归属：

- **归属寻址**：图片创建/列表/详情/批量删除请求必传 `brand_id`，须属于当前项目内有效品牌（`brand_type ∈ {target, competitor}`）；无效、跨项目、跨租户一律 `40400`。目标品牌图片 `group_id` 可选（省略 = 不分组）；竞品图片 `group_id` 恒为空，传非空返回 `422`。
- **创建**：`POST /projects/{project_id}/brand-kb/images` 接收 `fileList` 数组（每项仅 `oss_id` + `file_name`）；`description` / `sort_order` 不入参，数据库留空（`NULL` / `0`）作后续冗余。每张图片独立短事务（创建 + flush + 一次 OSS confirm），单张失败不影响其它图片，响应 `items` / `failed` 部分成功。目标品牌与竞品图片均不创建向量任务。
- **删除**：唯一删除接口为 `POST /brand-kb/images/delete`（`brand_id` + `image_ids`，全有或全无，一次 OSS 批量删除，失败回滚 `50221`）；移除原单删 `DELETE /brand-kb/images/{image_id}` 与竞品独立图片路由。
- **竞品图片**：移除 `competitors/{competitor_brand_id}/images` 独立接口；竞品图片增删不再刷新竞品 `vector_content` / `content_hash`、不再创建 `competitor_updated` 任务；竞品 `vector_content` 改为仅由品牌名/别名/描述/URL 生成（不含图片）。竞品详情不再内嵌图片列表，由前端按 `brand_id` 调统一图片列表拉取。竞品整体删除仍联动批量删除其全部图片。
- **列表**：`GET /brand-kb/images` 增加必填 `brand_id`，支持可选 `group_id` 过滤；响应项移除 `group_name`。

### 影响范围

- `docs/geo-generate/品牌知识库/2026-08-05-品牌知识库API设计/SPEC.md`：§2.1 范围、§4.2.1 图片品牌归属寻址、§5.1/5.2 图片批量 confirm、§6.3 图片路由表、§6.5 竞品路由（移除图片）、§9 图片分组与图片 API 重写、§11.3（详情移除内嵌图片列表）、§11.4（vector_content 不含图片）、§11.6（竞品图片归统一接口）、§13 事务、§14 错误码（40400）、§17.4 测试验收。
- `docs/geo-generate/品牌知识库/2026-08-05-品牌知识库API设计/PLAN.md`：Global Constraints、子计划索引、File Structure 归属。
- `docs/geo-generate/品牌知识库/2026-08-05-品牌知识库API设计/PLAN-03-图片库.md`：Task 6 重写为统一图片 API（含 `fileList` 部分成功、归属测试）。
- `docs/geo-generate/品牌知识库/2026-08-05-品牌知识库API设计/PLAN-05-竞品.md`：Task 8 移除竞品图片接口与派生刷新，竞品图片归 PLAN-03。
- 实体层无需改动：`KbImage` 字段与索引保持不变（`description` / `sort_order` 留空使用）。

### 验证方式

- 局部目录检查（目录命名、`SPEC.md` / `PLAN.md` 齐全、内部引用有效）。
- `rg` 确认 SPEC 与子计划中不再残留竞品图片独立接口、单删 `DELETE /images/{image_id}`、`image_names` 派生正文引用。
- `git diff --check` 通过。

## 2026-08-05 品牌知识库 API：基础设施与素材库

### 变更摘要

落地 `/api/geo-generate` 鉴权路由与素材库第一版 API：

- **基础设施**：公共 Schema（`MaterialStatus` / `KbTaskType` / `KbTaskStatus`）、任务列表投影（不含 `source_material_ids` / `input_hash`）、租户/目标品牌 scope、`canonical_sha256` / `material_input_hash`、非终态五维查重 helper、单对象 OSS confirm/delete 事务编排（delete HTTP 客户端仍为 TODO）。
- **素材库**：创建（`pending` + OSS confirm）、列表/详情投影、解析重试（`parse_failed → parsing`）、删除受理（先 OSS 再 `deleting`，§7.5 幂等；删除任务经 `resolve_task_type` + `find_non_terminal_task` 去重）。
- **错误码**：素材状态冲突统一为 `40941`；OSS confirm/delete 失败为 `50220` / `50221`，提交对账为 `50020` / `50021`。

### 影响范围

- `backend/app/geo_generate/api/`、`schemas/`、`services/`、`repositories/materials.py`、`repositories/kb_tasks.py`
- `docs/geo-generate/品牌知识库/2026-08-05-品牌知识库API设计/SPEC.md` §7 / §14
- `docs/geo-generate/品牌知识库/2026-08-05-品牌知识库API设计/PLAN-00-基础设施.md`、`PLAN-01-素材库.md`

### 验证方式

- `backend/.venv/bin/python -m pytest -q backend/tests/geo_generate`（含契约、scope/OSS、素材 API）

## 2026-08-05 品牌知识 API：知识项改为整份 Markdown 读写

### 变更摘要

品牌知识人工编辑契约由「逐项 JSON + 乐观锁」改为「整份 Markdown 整体读写」：

- **GET `/projects/{project_id}/brand-kb/knowledge-items`**：首次访问幂等初始化固定模板后，`data` 直接返回整份 Markdown（`# 分组标题` + `## 知识项标题` + 当前正文，按模板分组与 `sort_order` 渲染，空知识项只渲染标题占位），不再返回逐项结构化 JSON。
- **PUT `/projects/{project_id}/brand-kb/knowledge-items`（无 `item_id`）**：入参为整份 md，后端按行解析回各知识项（标题精确匹配模板 `title`）后逐项保存，单请求单事务、一次 commit。放弃逐项乐观锁（`40940` 不再用于知识接口），改为内容哈希幂等 + 后写覆盖：相同 md 重复提交零副作用。
- **容错规则**：缺块（md 未含某模板项）保留原内容并记录 `warnings`；多余块（标题不匹配模板）忽略并记录 `warnings`；标题在但正文为空则清空该项（`status=empty`、`update_mode=auto`、`current_revision_id=null`，历史版本保留）；内容未变化幂等跳过。
- **保存机制不变**：内容变化时仍原子写 `manual_edited → kb_manual` 任务（事务内临时哈希 → 建 manual ready 版本 → 覆盖最终 `input_hash` 后切指针），任务保持真实 `pending`。
- **移除** `GET /knowledge-items/{item_id}` 详情接口（md 化后无增量信息）；错误码示例改用 `42210`（知识内容为空）。
- 代码交付：`knowledge_template.py`、`services/scope.py`、`services/knowledge_md.py`、`services/knowledge.py`、`schemas/knowledge.py`、`api/knowledge.py`、`api/__init__.py`（`/api/geo-generate` 聚合路由），并接入 `app/api/router.py`。模板常量按需求规格 5 示例键占位落地，完整表仍待产品确认（阻塞门维持）。

### 影响范围

- `docs/geo-generate/品牌知识库/2026-08-05-品牌知识库API设计/SPEC.md`：§2.1、§6.2 路由表、§8 品牌知识 API（整份 md 读写）、§13.1/§13.3 事务与并发、§14 错误码示例、§17.3 测试验收。
- `docs/geo-generate/品牌知识库/2026-08-05-品牌知识库API设计/PLAN-02-品牌知识.md`：Task 4 重写为整份 md 契约；Task 5（AI 归纳/任务详情）保留待后续实施。
- `backend/app/geo_generate/`：新增知识模板、scope、md 渲染/解析、知识服务、knowledge API 与路由聚合；`repositories/kb_revisions.py` 新增 `get_many_by_ids`。
- `backend/app/api/router.py`：include `/api/geo-generate`。
- 前端展示与编辑需按整份 md 适配（另行安排）。

### 验证方式

- `backend/.venv/bin/python -m pytest -v backend/tests/geo_generate/test_knowledge_api.py backend/tests/geo_generate/test_knowledge_md.py`（18 用例，含幂等、缺块保留、空正文清空、多余块忽略、无伪执行断言）。
- `backend/.venv/bin/python -m pytest -q backend/tests/geo_generate` 与 `backend/tests/test_api_contract.py backend/tests/test_security.py` 回归通过。
- 文档局部检查（SPEC / PLAN-02 / FEATURE_CHANGES 存在、内部引用有效）。
- `git diff --check` 通过。

## 2026-08-05 品牌知识库链接 API：契约细化（错误码归位、归属校验、响应结构）

### 变更摘要

细化 `2026-08-05-品牌知识库API设计` 链接子计划（`PLAN-04-链接.md`）与 SPEC §10 的链接契约，消除实施歧义：

- **URL 校验归请求层**：`url` 使用 Pydantic `AnyHttpUrl`，非法绝对 URL（`javascript:`、相对路径、`ftp://` 等）返回全局 `code=422`（HTTP 200），不映射 `4221x` 业务码。
- **归属校验补全**：创建与删除前按 SPEC §4.2 解析当前项目有效目标品牌；解析不到目标品牌、或链接不属于当前项目目标品牌（含跨项目/跨租户）一律返回 `40400`，与 §14 `40400` 行（资源不属于当前品牌/项目）对齐，消除仓储 `get_by_id` 不带项目/品牌过滤的越权路径。
- **响应结构定义**：创建返回链接详情（含 `id`、`project_id`、`brand_id`、`name`、`url`、时间字段）；列表为标准分页；删除返回 `{"link_id": 123, "deleted": true}`。URL 入库前 `str()` 归一化（AnyHttpUrl 小写 scheme/host、去默认端口）。
- **PLAN-04 测试规范**：新增归属校验测试、名称边界测试、列表排序/分页测试；"不创建任务"测试统计范围限定当前项目；`target_brand` fixture 归属本计划模块级定义（与 PLAN-03 共用 `test_asset_api.py`，避免重复定义）。

### 影响范围

- `docs/geo-generate/品牌知识库/2026-08-05-品牌知识库API设计/SPEC.md`：§10 链接 API（URL 校验、归属校验、响应结构）、头部更新注记。
- `docs/geo-generate/品牌知识库/2026-08-05-品牌知识库API设计/PLAN-04-链接.md`：Step 1–7 测试与实现说明重排。
- 实现代码尚未落地；链接 API 属于第一版交付范围。

### 验证方式

- `rg` 确认 `42200` / `40930` 不再出现在链接 API 契约中（说明性「禁止复用」除外）。
- 局部目录检查（目录命名、`SPEC.md`/`PLAN.md` 齐全、内部引用有效）。
- `git diff --check` 通过。

## 2026-08-05 品牌知识库 API：错误码与监测侧全局空间对齐

### 变更摘要

修订 `2026-08-05-品牌知识库API设计` 错误码，避免占用监测侧已有语义，并拆分原先笼统的校验桶：

- **禁止复用**监测侧 `40930`（历史分析事实不可恢复）、`42200`（对话 `contains_brand` 不一致等）。
- 冲突类改用 `40940`（知识版本乐观锁）、`40941`（素材状态不允许）、`40942`（分组仍有图片）；HTTP **409**。非终态任务去重仍返回已有任务，不另设冲突码。
- 唯一性：图片分组重名 `40070`；项目内品牌重名**复用**监测侧 `40012`。
- 服务层业务校验拆为 `42210`（知识内容为空）、`42211`（素材 ID 重复）、`42212`（竞品别名格式）、`42213`（服务层文件类型兜底）；Schema 可表达的规则（含绝对 URL、`material_type` 枚举）继续全局 `code=422`。
- OSS 编排码 `50220` / `50020` / `50221` / `50021` 不变；错误码表补齐 HTTP 列。
- 同步修正 `2026-08-05-品牌知识库任务类型重定义/SPEC.md`：品牌类型不匹配改为 `40400`。

### 影响范围

- `docs/geo-generate/品牌知识库/2026-08-05-品牌知识库API设计/SPEC.md`：§4.3 失败示例、§11 竞品名称冲突、§14 错误码表。
- `docs/geo-generate/品牌知识库/2026-08-05-品牌知识库API设计/PLAN-01`～`PLAN-05`：示例 `BusinessException` / 断言中的业务码与 HTTP status。
- `docs/geo-generate/品牌知识库/2026-08-05-品牌知识库任务类型重定义/SPEC.md`：品牌类型校验错误码。
- 实现代码尚未按新码落地时，以本 SPEC 为契约真源。

### 验证方式

- `rg` 确认 API 设计目录内业务抛错不再使用 `40930`–`40935` / `42200`（说明性「禁止复用」除外）。
- 局部目录检查（目录命名、`SPEC.md`/`PLAN.md` 齐全、内部引用有效）。
- `git diff --check` 通过。

## 2026-08-05 品牌知识库图片库收敛：图片与分组不支持修改

### 变更摘要

按产品收敛决策，图片库范围缩窄——**图片只允许上传、删除，不支持修改；图片分组不支持修改，只允许删除和新建**。涉及目标品牌图片与竞品图片：

- **图片分组**：只保留创建、列表、删除；移除「重命名 / 调整排序」（PUT）。名称唯一校验 `40070`、分组占用删除拒绝 `40942`（见同日「错误码与监测侧全局空间对齐」）。
- **目标品牌图片**：只保留创建、列表、详情、单删、批量删除；移除「编辑图片分组和展示信息」（PUT）。
- **竞品图片**：只保留创建、列表、详情、删除；移除「编辑竞品图片展示信息」（PUT）及其派生内容刷新 / 任务创建逻辑。
- 图片归属与展示信息的变更统一通过「删除后重新创建」实现；删除流程（先 OSS 删除成功再软删，失败回滚 `50221`）与 OSS delete 客户端 TODO 边界不变。

### 影响范围

- `docs/geo-generate/品牌知识库/2026-08-05-品牌知识库API设计/SPEC.md`：§2.1 范围、§6.3 图片分组与目标品牌图片路由表、§6.5 竞品路由表、§9.1 图片分组规则（移除更新请求示例）、删除 §9.5 编辑图片、§11.6 竞品图片规则（移除编辑与派生刷新）。
- `docs/geo-generate/品牌知识库/2026-08-05-品牌知识库API设计/PLAN-03-图片库.md`：Goal、Interfaces、Step 1（删除接口拒绝编辑字段测试）、Step 4（编辑 oss_id 拒绝 → 删除重命名拒绝）、Step 6/7（分组与图片实现移除 PUT）、`-k` 测试选择器保留 `group or target_image`。
- `docs/geo-generate/品牌知识库/2026-08-05-品牌知识库API设计/PLAN-05-竞品.md`：Goal、Interfaces（移除 `update_competitor_image`）、Step 7 竞品图片编辑逻辑移除。
- 实体层与迁移无需改动：`KbImage` / `KbImageGroup` 字段与索引保持不变，仅不再提供修改接口。

### 验证方式

- `rg` 确认三个子计划与 SPEC 中不再残留图片 / 分组 PUT 编辑接口与 `update_competitor_image` 引用。
- 局部目录检查（目录命名、`SPEC.md`/`PLAN.md` 齐全、内部引用有效）。
- `git diff --check` 通过。

## 2026-08-05 品牌知识库 API：移除后端文件大小限制，删除改为先 OSS 删除后提交事务

### 变更摘要

修订 `2026-08-05-品牌知识库API设计` 主题的 API 契约（SPEC 与子计划），两项行为变化：

**素材大小不再后端限制**：第一版不对 `file_size_bytes` 做后端大小限制，由前端上传前限制；后端仅校验非负。原 txt/markdown ≤1MiB、pdf/doc/docx ≤10MiB 的规则移除。

**删除必须先调用 OSS 删除，成功才算删除**：素材删除受理、目标品牌图片单删/批量删除、竞品删除、竞品图片删除，均先调用 OSS 删除接口（批量使用一次 `oss_ids` 批量调用），OSS 删除失败则数据库事务回滚并返回 `50221`（OSS 对象删除失败，数据库已回滚）；OSS 删除成功但数据库提交失败返回 `50021`（需运维对账）。素材删除受理时同步删除 OSS 对象，`deleting` / `deletion_failed` 幂等重试不重复调用 OSS 删除。

**遗留一致性问题修复**：

- 错误码 `40101` 更正为「租户上下文无效（鉴权开启但无租户）」，token 缺失/无效走全局 `code=401`，与既有 `require_api_auth` 行为一致。
- 知识/竞品哈希措辞由「64位」更正为「64字符 SHA-256 hexdigest」，含人工编辑事务内临时哈希。

**OSS 具体调用边界**：OSS 客户端的具体调用列为 TODO——现有 `oss_client.py` 仅具备 upload / confirm，对象删除（含批量 `oss_ids` 删除）的 HTTP 接口、参数与鉴权需 OSS 平台提供删除接口契约后由客户端补齐。本主题只实现服务层编排（何时调用、失败回滚 `50221`、提交失败 `50021`、幂等规则），不实现 OSS 平台侧调用。

### 影响范围

- `docs/geo-generate/品牌知识库/2026-08-05-品牌知识库API设计/SPEC.md`：范围、OSS 契约（5.2–5.4，含 delete 客户端调用 TODO 边界）、素材创建与删除（7.1/7.5）、图片删除（9.4）、竞品删除与图片删除（11.5/11.6）、事务边界（13）、错误码（14）、可观测性（16）、测试验收（17）。
- `docs/geo-generate/品牌知识库/2026-08-05-品牌知识库API设计/PLAN-00-基础设施.md`：OSS delete 服务层编排、失败回滚测试与客户端调用 TODO。
- `docs/geo-generate/品牌知识库/2026-08-05-品牌知识库API设计/PLAN-01-素材库.md`、`PLAN-03-图片库.md`、`PLAN-05-竞品.md`：删除编排逻辑与测试同步。
- 实体层与迁移无需改动（`material_parsed` 等枚举已落地，本次不新增枚举）。

### 验证方式

- 核对 SPEC §5.3/§5.4 分布式事务边界、§14 错误码表与各删除接口逻辑一致。
- 核对 PLAN-00 新增 OSS 删除失败回滚测试，PLAN-01/03/05 删除步骤引用 `50221`。
- 局部目录检查（目录命名、`SPEC.md`/`PLAN.md` 齐全、内部引用有效、禁止性语义仅否定形式出现）。
- `git diff --check` 通过。

## 2026-08-05 品牌知识库 task_type 重定义为任务种类

### 变更摘要

已完成 `geo_brand_kb_task.task_type` 从品牌侧别名到任务种类的代码与文档交付。旧值 `target_kb` / `competitor_kb` 已废弃，任务创建按 `trigger_type` 确定性推导新值：

| `task_type` | `trigger_type` |
| --- | --- |
| `material_vectorize` | `material_parsed` |
| `kb_rebuild` | `ai_summarize`、`material_deleted` |
| `kb_manual` | `manual_edited` |
| `competitor_vectorize` | `competitor_created`、`competitor_updated`、`competitor_deleted` |

品牌侧只通过 `brand_id → geo_brand.brand_type` 表达：前三类任务要求 `target`，`competitor_vectorize` 要求 `competitor`。第一版执行态互斥仍暂缓，不恢复 `uq_geo_brand_kb_task_running`；普通查询索引保留。`geo_competitor_kb` 仍是竞品信息表名，不因任务类型重定义改名。

### 影响范围

- `docs/geo-generate/品牌知识库/2026-08-05-品牌知识库任务类型重定义/SPEC.md`
- `docs/geo-generate/品牌知识库/2026-08-05-品牌知识库任务类型重定义/PLAN.md`
- `docs/geo-generate/品牌知识库/目标品牌素材与知识库管理/目标品牌素材与知识库管理数据库设计说明书_V1.0.md`
- `docs/geo-generate/品牌知识库/目标品牌素材与知识库管理/目标品牌素材与知识库管理需求规格说明书_V1.0.md`
- `docs/geo-generate/品牌知识库/2026-08-05-品牌知识库API设计/SPEC.md`、`PLAN.md`、`PLAN-00-基础设施.md`、`PLAN-01-素材库.md`、`PLAN-02-品牌知识.md`、`PLAN-05-竞品.md`
- `docs/geo-generate/品牌知识库/2026-08-05-品牌知识库实体与数据访问层/SPEC.md`、`PLAN.md`
- `backend/app/geo_generate/task_types.py`、`models.py`、`repositories/kb_tasks.py`
- `backend/alembic/versions/20260805_0031-geo_generate_0001_brand_kb.py`
- `backend/tests/geo_generate/test_task_types.py`、`test_models.py`、`test_repositories.py`

### 验证方式

- `backend/.venv/bin/python -m pytest -q backend/tests/geo_generate`
- `rg -n "task_type.?=.?['\"]target_kb|task_type.?=.?['\"]competitor_kb|IN \\('target_kb'" backend/app/geo_generate backend/tests/geo_generate backend/alembic/versions`
- 核对任务类型重定义主题的 `SPEC.md` / `PLAN.md` 存在。
- `git diff --check`

## 2026-08-05 品牌知识库向量化边界澄清：仅素材解析内容向量化，知识正文不向量化

> **命名更正：** 下文示例中的 `task_type=target_kb` / `competitor_kb` 已由同日「task_type 重定义为任务种类」条目取代。当前物理枚举为 `material_vectorize` / `kb_rebuild` / `kb_manual` / `competitor_vectorize`；本条向量化边界结论仍然有效。

### 变更摘要

明确两个关键边界并同步修订全部品牌知识库文档与落地代码：

**分片边界**：平台不执行分片、Embedding 与向量索引写入；向量化执行器只需将待向量化内容（素材解析全文、竞品 `vector_content`）通过一个向量服务 API 调用传输过去，分片由向量服务端完成。

**向量化对象**：AI 归纳与人工编辑产出的品牌知识正文不再向量化，只有素材解析后的 `parsed_content` 需要向量化。建模方式为复用目标品牌任务新增 `material_parsed` 触发：

- 素材解析成功后创建 `task_type=material_vectorize`、`trigger_type=material_parsed` 的素材向量化任务，路径 `pending -> vectorizing -> success/failed`。
- AI 归纳（`ai_summarize`）与素材删除（`material_deleted`）任务只执行整套 AI 知识重构（`task_type=kb_rebuild`），路径 `pending -> rebuilding -> success/failed`，不再进入 `vectorizing`。
- 人工编辑（`manual_edited`）任务只承担版本归属与审计（`task_type=kb_manual`），路径 `pending -> success`，不重构也不向量化。
- 竞品向量化（`task_type=competitor_vectorize`）保持不变，路径 `pending -> vectorizing -> success/failed`。
- 第一版暂不做任务执行态互斥（不建 `uq_geo_brand_kb_task_running`）；仍保留相同输入非终态去重与输入变化失败规则。

### 影响范围

- `docs/geo-generate/品牌知识库/目标品牌素材与知识库管理/目标品牌素材与知识库管理需求规格说明书_V1.0.md`：范围边界、总体/删除流程图、MAT/KNW/CMP 需求、任务状态机（12.3/12.4/12.6/12.7）、数据模型枚举、向量知识库（14）、异常与一致性（17）、非功能（18）、验收（19）、明确不做（20）、实施顺序（21）、交付判定（22）。
- `docs/geo-generate/品牌知识库/目标品牌素材与知识库管理/目标品牌素材与知识库管理数据库设计说明书_V1.0.md`：表职责（6.4.1）、触发枚举（6.4.3）、任务路径（6.4.4）、触发对象映射（6.4.5）、输入快照（6.4.6）、输入哈希（6.4.7）、重试约束（6.4.8）、触发-品牌匹配（6.4.9）、一致性规则（7.2–7.5）、向量文档 ID 与元数据（8）、应用服务保证（9.2）、设计验收清单（12）。
- `docs/geo-generate/品牌知识库/2026-08-05-品牌知识库API设计/SPEC.md`：文档目标、执行器边界（2.3）、素材创建/解析重试、人工编辑与 AI 归纳响应语义、后续实现边界（18）。
- `backend/app/geo_generate/models.py` 与 `backend/alembic/versions/20260805_0031-geo_generate_0001_brand_kb.py`：`geo_brand_kb_task.trigger_type` CHECK 约束新增 `material_parsed`（migration 仅本地功能分支、未推送，直接修改文件）。
- 各子 PLAN（00–06）无需改动：仅断言 `status=pending`，`REBUILDING`/`VECTORIZING` 状态枚举保留。

### 验证方式

- `backend/.venv/bin/python -m pytest -q backend/tests/geo_generate`（实体层与仓储测试已通过）。
- 核对需求规格、数据库设计与 API SPEC 三处任务状态机表述一致。
- 局部目录检查（目录命名、`SPEC.md`/`PLAN.md` 齐全、`FEATURE_CHANGES.md` 已同步、内部引用有效）。
- `git diff --check` 通过。

### 后续补丁（同日）

- 修正数据库设计 §6.1.3 / §6.1.4 残留旧规则：进入 `ready` 后创建 `material_parsed`；向量化不依赖勾选；知识重构仅 `ai_summarize` / `material_deleted` 输入集合。
- 收敛需求规格 KNW-016 / §12.3 / §13.9 / §14 与删除流程措辞：按触发类型区分是否进入 `vectorizing`；平台不分片，删除按业务 ID 调用向量服务。
- 任务执行态互斥暂缓：移除 ORM/migration 中 `uq_geo_brand_kb_task_running`，并同步需求 §12.7、库设 §6.4.10、API SPEC 任务去重说明。

## 2026-08-05 品牌知识库 API 实施计划按页面拆分

### 变更摘要

将 `2026-08-05-品牌知识库API设计/PLAN.md` 从单体实施计划改为总索引 + 按页面/功能拆分的子计划：

- `PLAN.md`：全局约束、文件结构全集、推荐执行顺序与子计划索引。
- `PLAN-00-基础设施.md`：路由鉴权、公共 Schema、任务列表底座、scope / OSS / 哈希（原 Task 1–2）。
- `PLAN-01-素材库.md`：素材 API（原 Task 3）。
- `PLAN-02-品牌知识.md`：固定模板、人工编辑、AI 归纳与任务详情/去重（原 Task 4–5）。
- `PLAN-03-图片库.md`：图片分组与目标品牌图片（原 Task 6）。
- `PLAN-04-链接.md`：链接 API（原 Task 7）。
- `PLAN-05-竞品.md`：竞品信息与竞品图片（原 Task 8）。
- `PLAN-06-契约收口.md`：全量回归与文档收口（原 Task 9）。

`SPEC.md` 契约真源不变；任务正文从单体 PLAN 迁入对应子计划，不改变实施范围。

### 影响范围

- `docs/geo-generate/品牌知识库/2026-08-05-品牌知识库API设计/PLAN.md`
- `docs/geo-generate/品牌知识库/2026-08-05-品牌知识库API设计/PLAN-00-基础设施.md`～`PLAN-06-契约收口.md`

### 验证方式

- 核对子计划覆盖原 Task 1–9，且索引表链接有效。
- 核对目录仍含 `SPEC.md` / `PLAN.md`。
- `git diff --check` 通过。

## 2026-08-05 品牌知识库实体与数据访问层落地

### 变更摘要

按 `2026-08-05-品牌知识库实体与数据访问层` 主题完成实体与数据访问层实现（衔接同日期「规格与计划」条目，该条目描述范围与约定，本条记录代码交付）：

- 新建 `backend/app/geo_generate/` 包（含 `models.py`、函数式仓储）；允许依赖 `geo_monitoring`，禁止反向依赖。
- 八张业务表 ORM：`geo_brand_material`、`geo_brand_kb_item`、`geo_brand_kb_revision`、`geo_brand_kb_task`、`geo_competitor_kb`、`geo_kb_image_group`、`geo_kb_image`、`geo_kb_link`；新表不创建数据库外键，关联由应用层维护。
- 复用 `geo_brand` 新增 `logo_oss_id` 列；设计书哈希列 `CHAR(64)` 调整为 `VARCHAR(64)` 与监测侧一致。
- Alembic migration `geo_generate_0001`；`conftest` / `alembic env` 已注册 `geo_generate` 模型。
- 本阶段不含 API / service / worker / AI 任务执行。

### 影响范围

- `backend/app/geo_generate/`（包、模型、仓储）
- `backend/app/geo_monitoring/models.py`（`Brand.logo_oss_id`）
- `backend/alembic/versions/20260805_0031-geo_generate_0001_brand_kb.py`
- `backend/tests/geo_generate/`、`backend/tests/conftest.py`
- `docs/geo-generate/品牌知识库/2026-08-05-品牌知识库实体与数据访问层/SPEC.md`、`PLAN.md`

### 验证方式

- `backend/.venv/bin/python -m pytest -v backend/tests/geo_generate`
- `backend/.venv/bin/alembic -c backend/alembic.ini heads`（单 head：`geo_generate_0001`）
- 确认 migration 与 ORM 未声明数据库外键约束
- `git diff --check` 通过

## 2026-08-05 品牌知识库实体与数据访问层规格与计划

### 变更摘要

新增实施主题目录，确认后端落地方式：

- 新建 `backend/app/geo_generate/` 包承载 GEO 生成与分析；允许依赖 `geo_monitoring`，禁止反向依赖。
- 后续 API 前缀约定为 `/api/geo-generate`。
- 本阶段范围：八张业务表 ORM、`geo_brand.logo_oss_id`、Alembic migration、函数式仓储；不做 API / service / AI 任务执行。
- 新表不创建数据库外键，关联由应用层维护。

### 影响范围

- `docs/geo-generate/品牌知识库/2026-08-05-品牌知识库实体与数据访问层/SPEC.md`
- `docs/geo-generate/品牌知识库/2026-08-05-品牌知识库实体与数据访问层/PLAN.md`
- 代码交付见同日期「品牌知识库实体与数据访问层落地」条目；字段真源仍为数据库设计说明书。

### 验证方式

- 核对目录命名符合 `YYYY-MM-DD-中文功能名`，且含 `SPEC.md` / `PLAN.md`。
- 核对 SPEC 交付范围与 PLAN Task 1–6 覆盖一致。
- `git diff --check` 通过。

## 2026-08-05 品牌知识库 OSS 字段与任务一致性设计调整

### 变更摘要

同步更新目标品牌素材与知识库管理需求规格和数据库设计：

- 复用现有 `geo_brand`，新增 `logo_oss_id` 保存 OSS 上传接口返回的品牌 Logo `data.ossId`；不保存 URL，品牌形象独立 API 与页面维护仍不在第一版范围。
- 素材新增 `file_size_bytes`，素材和图片的 OSS 标识统一由 `storage_key` 改为 `oss_id`。
- 后台解析自动重试期间素材保持 `parsing`，页面继续展示「上传中」且不写 `error_message`；最终失败才进入 `parse_failed` 并记录错误。
- 发布前严格按任务 `source_material_ids` 复算输入哈希，`ai_summarize` 不得扩展为用户未勾选的素材。
- 保留本模块不创建数据库外键、由应用服务维护关联一致性的设计。

### 影响范围

- `docs/geo-generate/品牌知识库/目标品牌素材与知识库管理/目标品牌素材与知识库管理需求规格说明书_V1.0.md`
- `docs/geo-generate/品牌知识库/目标品牌素材与知识库管理/目标品牌素材与知识库管理数据库设计说明书_V1.0.md`
- 字段与状态规则调整已随同日期「品牌知识库实体与数据访问层落地」条目交付：`geo_brand.logo_oss_id`、素材 `file_size_bytes`、`oss_id` 已随 migration `geo_generate_0001` 落地；接口与页面仍不在第一版交付范围。

### 验证方式

- 核对需求规格与数据库设计中不再存在 `storage_key`。
- 核对 `geo_brand.logo_oss_id`、素材 `file_size_bytes`、后台解析重试状态及任务输入哈希规则前后一致。
- 检查文档内部引用、敏感信息、`git diff --check` 与最终 diff。

## 2026-08-04 品牌知识库资产范围同步到需求规格

### 变更摘要

同步更新《目标品牌素材与知识库管理需求规格说明书_V1.0》，与数据库设计说明书对齐：

- 范围纳入图片库、链接库、竞品信息管理，不再将三者标为“不在本规格范围”。
- 新增业务规则 3.7 / 3.8，以及第 9–11 章功能需求。
- 数据模型补充 `competitor_info`、`image_group`、`image`、`link`，明确竞品不用 JSON 快照、图片用 `file_name`、分组仅 `project_id`。
- 验收、明确不做、实施顺序与交付判定同步覆盖上述资产。

此前数据库设计说明书已完成对应表结构调整。

### 影响范围

- `docs/geo-generate/品牌知识库/目标品牌素材与知识库管理/目标品牌素材与知识库管理需求规格说明书_V1.0.md`
- `docs/geo-generate/品牌知识库/目标品牌素材与知识库管理/目标品牌素材与知识库管理数据库设计说明书_V1.0.md`
- 实现尚未开始；品牌形象、竞品智能生成、链接向量化仍不在第一版交付硬范围。

### 验证方式

- 核对 SPEC 第 2.4 节页面模块映射与第 9–11、13.5–13.8、19.7–19.8 节。
- 核对设计书八张新增表与 SPEC 核心对象物理表映射一致。
- `git diff --check` 通过。

## 2026-08-04 品牌知识库资产表设计调整

### 变更摘要

更新《目标品牌素材与知识库管理数据库设计说明书_V1.0》：

- `geo_competitor_kb` 取消 `kb_content` JSON 快照，改为 `aliases` / `description` / `url` 普通列，并保留 `vector_content` / `content_hash`。
- 新增 `geo_kb_image_group`（仅 `project_id`）、`geo_kb_image`（`file_name`，目标品牌 `group_id` 必填、竞品可空）、`geo_kb_link`（含 `brand_id`）。

### 影响范围

- 文档：`docs/geo-generate/品牌知识库/目标品牌素材与知识库管理/目标品牌素材与知识库管理数据库设计说明书_V1.0.md`

### 验证方式

- 核对设计书表清单为八张新增表。
- 核对 ER 图、6.5–6.8 节字段与约束、7.6/7.7 一致性规则、迁移顺序与验收清单。
