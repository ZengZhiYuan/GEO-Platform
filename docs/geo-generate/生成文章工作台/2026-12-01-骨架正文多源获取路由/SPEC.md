# 骨架正文多源获取路由 SPEC

> 日期：2026-12-01
> 状态：已实施
> 前置文档：[信源文章骨架分析 SPEC](../2026-08-09-信源文章骨架分析/SPEC.md)、[骨架二级分类 SPEC](../2026-08-20-骨架二级分类/SPEC.md)、[骨架分析字数档位 SPEC](../2026-10-28-骨架分析字数档位/SPEC.md)

## 1. 背景与目标

现有骨架分析在 Stage B 仅支持「HTTP 抽取 → Playwright 兜底」单条爬虫路径，导致强反爬站点（知乎历史抓取 4,499 条全失败、小红书与抖音未接入）无法稳定获取正文产出骨架。

本规格将 Stage B 的正文获取统一收敛为**按信源域名分流的三条路线**，共用同一套 7 天正文缓存与下游分类/合成链路：

1. **爬虫路线（默认）**：沿用现有 HTTP 抽取 → Playwright 回退（携程、Trip.com、今日头条、大众点评等）。
2. **数据库直供路线**：小红书（`xiaohongshu.com`）直接复用监测引用表中已落库的 `quoted_text`（实测与 `raw_response_json.result.data.citationList[].summary` 5,834/5,834 完全一致，同 URL 100% 相同），不发起网络请求。
3. **外部 API 路线**：知乎（`zhuanlan.zhihu.com`、`zhihu.com`）与抖音（`iesdouyin.com`、`douyin.com`、`m.douyin.com`）通过新建的 `EveryInfraClient` 调用 EveryInfra Social API 获取原文，失败直接标该 URL 失败，不回退爬虫。

配套补齐小红书单轮 200 URL 试点上限与平台建议字数档位。

## 2. 交付边界

### 2.1 纳入

- 新建 `backend/app/geo_generate/clients/everyinfra_client.py`：内聚 EveryInfra 接口地址、鉴权头、默认超时（45s）、默认并发（3）、瞬态重试策略、知乎/抖音动作映射与不支持路径过滤。
- 配置仅新增 `EVERYINFR_APIKEY`（`backend/app/core/config.py` 与 `.env.example`）；代码默认 `GEO_GENERATE_SKELETON_SOURCE_DOMAIN_WHITELIST` 保持不变，由部署环境按需开启。
- Stage A（`citations.py`）支持按域名内置单站 URL 上限（`xiaohongshu.com` 限量 200，按被引次数降序截断）。
- Stage B（`classification_fetch.py`、`classification_execution.py`、`classification_types.py`）实现三路正文获取分流、数据库直供批量查询、外部 API 批量获取，统一写入现有正文缓存表（`geo_skeleton_url_content`），享 7 天 TTL 与分类复用。
- 骨架提示词（`prompts.py`）补齐 `SITE_WORD_COUNT_LIMITS`：`xiaohongshu.com`（小红书，600 字 / 第 3 档）、`zhihu.com`（知乎，1400 字 / 第 5 档）、`douyin.com` / `m.douyin.com`（抖音，800 字 / 第 4 档）。
- 完整单元测试（全量 mock HTTP 与 SQLite，不发起真实付费调用）及 `docs/geo-generate/FEATURE_CHANGES.md` 变更记录（实施阶段同步）。

### 2.2 明确不做

- 不改动数据库表结构，不新增 Alembic 迁移（`fetch_method` 列已为 `VARCHAR(20)` 且无枚举 `CHECK` 约束）。
- 不改动 Stage C 合成逻辑、run 级整体分析、周配置推送契约、监测域采集逻辑及前端页面。
- 不修改现有 `fetch_contents` 签名，保持 `backend/scripts/geo_generate/` 探查脚本兼容。
- 不接入抖音语音口播文稿接口（按已确认范围仅使用 `douyin / video` 的文案正文）。
- 不回填历史 run 或存量缓存数据。

## 3. 关键决策（已与用户确认）

| # | 决策项 | 结论 |
| --- | --- | --- |
| D1 | 客户端边界 | 新建独立 `EveryInfraClient`，将 API 地址、超时、并发数、重试与路径规则内聚在客户端内；环境变量只新增 `EVERYINFR_APIKEY`。 |
| D2 | 路由配置方式 | 路由规则与站点数据结构强绑定，内置为代码映射表，不新增额外路由环境变量：小红书走数据库直供，知乎/抖音走外部 API，其余走爬虫。 |
| D3 | 小红书短文本阈值 | 不设最低字数阈值，只要有非空 `quoted_text` 即作为正文入缓存；全空记 `empty_content` 失败。 |
| D4 | 小红书单轮限量 | 内置单站 URL 上限 `xiaohongshu.com: 200`，在 Stage A 按引用数降序截取前 200 条（契合单批 200 条 / 256k token 分类预算）。 |
| D5 | 外部 API 失败策略 | 外部 API 调用失败、超时、缺密钥或正文为空时，直接标记该 URL `fetch_status='failed'`，绝不回退爬虫或启动 Playwright。 |
| D6 | 知乎与抖音域名覆盖 | 知乎同时覆盖 `zhuanlan.zhihu.com` 与 `zhihu.com`；抖音同时覆盖 `iesdouyin.com`、`douyin.com`、`m.douyin.com`。 |
| D7 | 平台建议字数上限 | 小红书登记为 600 字（第 3 档 `400–600 字`）；同步补齐 `zhihu.com`（1400 字 / 第 5 档）与 `douyin.com`、`m.douyin.com`（800 字 / 第 4 档）。 |
| D8 | 白名单默认值 | 代码默认白名单不新增 `xiaohongshu.com` / `zhihu.com` / `douyin.com`，由生产环境变量按需配置生效。 |

## 4. 总体架构与数据流

```text
Stage A（citations.py / preparation.py）
  按白名单聚合非品牌导向引用（contains_brand=False）
  → 按 (-citation_count, normalized_url) 排序
  → 若命中单站上限（xiaohongshu.com → 200），截取前 N 条
  → 建 classification task（input_snapshot 仅保留 URL 元数据与引用证据，不塞全文）
        ↓
Stage B（classification_execution.py / classification_fetch.py）
  1. 查历史分类复用 + 7 天正文缓存（geo_skeleton_url_content）
     ├─ 双命中 → 免获取、免分类（fetch_method='cache'），续期缓存
     ├─ 仅正文命中 → 用缓存正文进分类（fetch_method='cache'），续期缓存
     └─ 正文未命中 → 进入 pending_fetch，按域名路由分流：
        ├─ crawler（默认）         → 现有 httpx + Playwright（仅此路线初始化 Playwright）
        ├─ db_citation（小红书）    → 查本轮项目+窗口内监测引用，取每 URL 最长非空 quoted_text
        └─ everyinfra_api（知乎/抖音）→ 调 EveryInfraClient 批量获取原文
  2. 三条路线统一产出 FetchOutcome，共享同一缓存写入函数 upsert 到 geo_skeleton_url_content
     - 成功：fetch_status='succeeded'，fetch_method ∈ {'trafilatura','playwright','db_citation','everyinfra_api'}
     - 失败：fetch_status='failed'，fetch_method=None，记录 fetch_error，不进分类
  3. 成功获取正文的 URL 进入现有两级分类 LLM → 落库明细 → 按叶子类型建 combo task
        ↓
Stage C / 整体分析 / 周推送（完全不变，从缓存表读正文，聚合台账自动兼容新 fetch_method）
```

## 5. 详细设计

### 5.1 路由映射与常量

路由函数 `resolve_content_source_route(domain: str) -> Literal["crawler", "db_citation", "everyinfra_api"]`：内部先经 `normalize_domain(domain)` 归一（小写、去尾点、去 `www.`，非法值回退空串），再按归一化域名精确匹配映射表：

| 路由标识 | 命中域名 | `fetch_method` 落库值 | 是否初始化 Playwright |
| --- | --- | --- | --- |
| `db_citation` | `xiaohongshu.com` | `db_citation` | 否 |
| `everyinfra_api` | `zhuanlan.zhihu.com`、`zhihu.com`、`iesdouyin.com`、`douyin.com`、`m.douyin.com` | `everyinfra_api` | 否 |
| `crawler` | 其他所有域名 | `trafilatura` / `playwright` | 是 |

当路由为 `db_citation` 或 `everyinfra_api` 时，Stage B 必须完全隔离爬虫设施：既不调用 `chromium_provider` 初始化 Playwright，也不消费 `fetcher_factory`。

### 5.2 Stage A 单站 URL 上限

在 `backend/app/geo_generate/services/skeleton/citations.py` 中维护：

- `SOURCE_DOMAIN_URL_LIMITS: dict[str, int] = {"xiaohongshu.com": 200}`
- `load_top_source_groups` 增加可选参数 `url_limit_by_domain: Mapping[str, int] | None = None`：
  - 仅在 `url_limit_by_domain is None` 时回退 `SOURCE_DOMAIN_URL_LIMITS`（显式传入 `{}` 表示“不限制”，不得用 `or` 误回退默认值）；
  - 传入映射表的 key 统一经 `normalize_domain` 归一化。
- 在 `_materialize_source_groups` 完成 `(-citation_count, normalized_url)` 排序后，若域名命中正整数上限 `limit`，仅保留 `urls[:limit]`。
- `SourceGroup.citation_count` 保持该信源窗口内的总引用数；`preparation.py` 的 `url_total` 与任务快照中的 `urls` 自然按截断后数量统计，与 Stage B 待处理量完全一致。

> **实施补充（2026-12-02）**：业务决定暂停小红书骨架生成。Stage A 通过 `EXCLUDED_SOURCE_DOMAINS` 强制排除 `xiaohongshu.com`，配置白名单与存量 run 快照均不生效；上述路由与单站上限实现保留，恢复时从排除集合移除即可。

### 5.3 数据库直供路线（`db_citation`）

1. `TaskContext`（`classification_types.py`）补齐 `window_start: datetime | None = None` 与 `window_end: datetime | None = None`（带默认值保持向后兼容）。`classification_execution.py` 中的三处上下文构造（`_load_context`、`_recover_context_from_claimed`、`_context_from_loaded_task`）在 `run` 有效时统一通过 `store_to_utc` 归一为 UTC aware 透传，避免 `persist_lease_exhausted_failure` 等路径漏参。
2. 当 `pending_fetch` 非空且路由为 `db_citation` 时，调用 `fetch_and_cache_db_citation_contents(...)`：
   - 若 `window_start is None or window_end is None`，不查询数据库，直接为每条 URL 返回 `FetchOutcome.failure(url=item.url, primary_error="window_missing")`。
   - 否则在独立只读短会话中复用监测域查询 `resolve_source_url_observation_scope` 与 `iter_source_citation_url_facts(db, scope, requested_domains=[normalized_domain], include_evidence=True, contains_brand=False)`（与 Stage A 100% 同一事实口径，无重复 SQL 逻辑），读取完毕立即关闭会话再进入缓存写入事务。窗口参数先经 `to_store` 归一为 UTC，避免 naive 值被当作项目本地时间造成偏移。只读入口收敛为公开函数 `load_longest_quoted_texts`（供探查脚本复用，不再跨模块引用私有名）。
   - 仅收集 `normalized_url` 落在 `pending_fetch` 集合中的记录，按 `normalized_url` 保留去首尾空白后长度最长的非空 `quoted_text`。
   - 若命中非空文本：按 `options.max_chars`（默认 20,000）截断，生成 `FetchOutcome.success(url=item.url, method="db_citation", text=body)`。
   - 若无非空文本：生成 `FetchOutcome.failure(url=item.url, primary_error="empty_content")`。
   - 经公共缓存写入 helper 批量 upsert 至 `geo_skeleton_url_content`（`fetch_method="db_citation"`）；公共 helper 内按 `url_hash` 去重以防异常重复输入触发写入冲突。

### 5.4 外部 API 客户端（`EveryInfraClient`）

新建 `backend/app/geo_generate/clients/everyinfra_client.py`：

- **内置协议常量**：
  - `EVERYINFRA_BASE_URL = "https://api.everyinfra.com/api/v1/social"`
  - `DEFAULT_TIMEOUT_SECONDS = 45.0`（实测知乎 7.5–9.5s，抖音 1.3–5.5s）
  - `DEFAULT_CONCURRENCY = 3`（账号限流 60 RPM，结合 2 个 worker 进程，并发 3 可将峰值压在安全阈值内）
  - `DEFAULT_MAX_RETRIES = 1`
  - `DEFAULT_MAX_RETRY_DELAY_SECONDS = 5.0`（重试退避上限，防止 `retry_after=60` 拖垮 900s 单任务超时）
  - `DEFAULT_MAX_CHARS = 20_000`
- **参数边界与事件循环**：
  - `fetch_and_cache_everyinfra_contents` 仅向 `EveryInfraClient` 透传正文截断上限 `max_chars`；超时（45s）、并发（3）、重试（1）与退避上限（5s）统一由 `EveryInfraClient` 内置常量掌控，**不得**被爬虫的 `FetchOptions(timeout_seconds=20)` 覆盖。
  - 正文按每批 20 条分批调用客户端并逐批写入 7 天缓存：任务超时或进程中断时已付费获取的正文不丢，重试可直接命中缓存；批量入口对空 URL 列表短路，不创建 HTTP 客囷端。
  - `fetch_and_cache_everyinfra_contents` 同步入口必须复用 `run_on_process_loop(...)`（与现有 `fetch_and_cache_contents` 一致，禁止使用 `asyncio.run` 关闭进程级 event loop 影响同进程 Playwright 单例）；`fetch_batch` 每次调用使用独立的 `async with httpx.AsyncClient(follow_redirects=False, ...)` 生命周期，避免跨任务残留连接与 3xx 重定向跳转。
  - `execute_classification_task` 支持可选注入 `everyinfra_client_factory` 方便测试；未注入时默认按 `cfg.EVERYINFR_APIKEY` 与 `max_chars` 构造 `EveryInfraClient`。
- **域名归一化与平台动作映射**：
  - 解析输入 `url` 时必须先经 `normalize_domain(urlsplit(url).hostname)` 归一化主机名（小写、去尾点、去 `www.`），再匹配映射表（保证 `www.zhihu.com`、`www.douyin.com`、`www.iesdouyin.com` 等真实带 `www.` 链接正常路由）：
    - `zhuanlan.zhihu.com` → `("zhihu", "content_detail")`
    - `zhihu.com` → `("zhihu", "content_detail")`
    - `iesdouyin.com`、`douyin.com`、`m.douyin.com` → `("douyin", "video")`
  - 未命中映射表或 URL 非法时直接返回 `FetchOutcome.failure(url=url, primary_error="url_excluded")`，不发 HTTP 请求。
- **前置路径支持校验（不发请求即过滤，忽略 query / fragment）**：
  - 知乎 `content_detail` 仅支持专栏文章、回答与视频：
    - `zhuanlan.zhihu.com`：路径正则匹配 `^/p/\d+/?$`
    - `zhihu.com`：路径正则匹配 `^/question/\d+/answer/\d+/?$`、`^/zvideo/\d+/?$`、`^/column/p/\d+/?$`；其余（`/pin/`、`/question/<digits>`、`/topic/`、`/people/` 等）直接返回 `FetchOutcome.failure(url=url, primary_error="url_excluded")`。
  - 抖音 `video` 仅支持单作品链接：
    - 路径（忽略大小写）必须匹配 `^/(?:share/)?(?:video|note)/<非空作品ID>/?$` 或 `^/shipin/<非空作品ID>/?$`；用户主页、搜索页、用户主页子路径与无 ID 路径等均返回 `url_excluded`。
- **请求与响应解析**：
  - `POST https://api.everyinfra.com/api/v1/social`（`follow_redirects=False`）
  - Header：`Authorization: Bearer <api_key>`、`Content-Type: application/json`
  - Body：`{"platform": platform, "action": action, "params": {"url": url}}`
  - 响应体解析：HTTP 200 但响应非合法 JSON 或顶层非 `dict` → 返回 `api_invalid_json`；`results` 为空、非 `dict`，或 `results.get("text")` 非字符串 / 去首尾空白为空（如抖音纯图无文案作品）→ 返回 `empty_content`。
  - 成功判定：`text` 去首尾空白后非空，按 `max_chars` 截断；`title` 仅在 `results.get("title")` 为非空字符串时取 `strip()`（否则 `None`）；返回 `FetchOutcome.success(url=url, method="everyinfra_api", text=text, title=title)`。
- **错误与重试规则**：
  - 密钥缺失（`not api_key.strip()`）：不发网络请求，记录一次 warning（不含密钥），逐 URL 返回 `FetchOutcome.failure(url=url, primary_error="api_key_missing")`。
  - 瞬态重试：仅对 HTTP `429`、`503`（且错误体未明确声明 `retryable=false`）以及网络超时/传输错误（`httpx.TimeoutException` / `httpx.TransportError`）重试最多 `max_retries`（默认 1）次。
  - 退避等待解析：优先读取错误体 `retry_after` 或响应头 `Retry-After`；仅接受有限正数，非数字（如 HTTP-date）、`<= 0` 或解析失败均回退默认 `2.0s`（错误体值无效时继续尝试响应头），最终等待时间为 `min(delay, max_retry_delay_seconds)`（上限 5.0s）；同一响应只解析 JSON 一次。
  - 永久失败 / 重试耗尽：其他非 200 状态码（含 3xx 不跟随、4xx、`retryable=false` 的 503、非 503 的 5xx）直接返回 `api_http_<status_code>`；超时/传输异常耗尽返回 `api_timeout` / `api_request_error`；未预期单 URL 异常捕获隔离返回 `api_request_error`，不放大为整个信源分类任务失败，**不回退爬虫**。
- **安全约束**：
  - `api_key` 在构造时剔除首尾空白与换行（纯空白等同未配置），避免 `Authorization` 头非法导致 `h11` 协议错误并污染全部 URL 结果。
  - 绝不在任何日志、异常消息、健康检查摘要或 `fetch_error` 中记录 `api_key` 或 `Authorization` 头。
  - 客户端支持 `transport` 与 `sleep` 注入，单元测试 100% 离线运行；`fetch_one` 与 `fetch_batch` 均对单 URL 未预期异常做隔离（返回 `api_request_error`，不向调用方抛出）。

### 5.5 平台字数规范更新（`prompts.py`）

`SITE_WORD_COUNT_LIMITS` 新增条目（保持现有 5 条不变）；查表统一经 `normalize_domain`（兼容 `www.`、大写与尾点写法）：

| 归一化域名 | 平台名 | 建议正文上限 | 最高档位 |
| --- | --- | --- | --- |
| `xiaohongshu.com` | 小红书 | 600 | 3（400–600 字） |
| `zhihu.com` | 知乎 | 1400 | 5（1000–1400 字） |
| `douyin.com` | 抖音 | 800 | 4（600–1000 字） |
| `m.douyin.com` | 抖音 | 800 | 4（600–1000 字） |

不改动提示词正文模板与结构化输出契约，因此 `SKELETON_SYNTHESIZE_PROMPT_VERSION` 保持 `25`、`SkeletonGuide` 保持 `v9`。

### 5.6 配置项变更

- `backend/app/core/config.py`：在骨架分析配置段新增 `EVERYINFR_APIKEY: str = ""`（变量名与现有部署 `.env` 约定保持一致，不输出到日志或运行时摘要）。
- `.env.example`：在骨架分析配置段新增 `EVERYINFR_APIKEY=`（空值占位）。
- **上线前置条件与降级策略**：
  - 当前默认 `GEO_GENERATE_SKELETON_SOURCE_DOMAIN_WHITELIST` 已包含 `zhuanlan.zhihu.com` 与 `iesdouyin.com`。本版本上线后，**即使不修改默认白名单**，这两个站点也会立即切走 `everyinfra_api` 且绝不回退爬虫；因此所有运行骨架分析的环境发布前都**必须**确认已配置有效的 `EVERYINFR_APIKEY`。
  - `APP_ENV=prod` 下不对 `EVERYINFR_APIKEY` 做进程启动 fail-fast（避免阻塞应用启动与其他白名单站点正常分析）；若运行期漏配密钥，外部 API 路由按单 URL 软降级记 `fetch_status='failed' / fetch_error='api_key_missing'` 并输出脱敏 warning。
  - 若需额外启用小红书（`xiaohongshu.com`）、知乎问答（`zhihu.com`）或抖音主站/移动站（`douyin.com`、`m.douyin.com`），再按需调整环境 `.env` 的 `GEO_GENERATE_SKELETON_SOURCE_DOMAIN_WHITELIST`。

## 6. 影响范围与兼容性

- **数据库与迁移**：无表结构变更，无 Alembic 迁移；`geo_skeleton_url_classification.fetch_method` 与 `geo_skeleton_url_content.fetch_method` 均为 `VARCHAR(20)`，`"db_citation"`（11 字符）与 `"everyinfra_api"`（14 字符）均满足约束。
- **现有台账聚合**：`combo_execution._build_fetch_summary_from_ledger` 与 `_normalize_method_counts` 原样按 `fetch_method` 聚合计数，自动支持新来源方式。
- **周配置推送中台兼容性**：`week_push.py` 按 `task.normalized_domain` 原样输出 `platforms[].domain`，本需求不改动其推送契约；后续在生产白名单中新增 `xiaohongshu.com`、`zhihu.com`、`douyin.com`、`m.douyin.com` 前，需由运维/业务方确认中台已登记对应域名标识（注意 `zhuanlan.zhihu.com` 与 `zhihu.com`、`iesdouyin.com` 与 `douyin.com` / `m.douyin.com` 会作为不同 `domain` 条目分别推送）。
- **现有探查脚本**：`fetch_contents` 函数签名与行为保持不变，不影响 `backend/scripts/geo_generate/` 下的 3 个脚本。
- **性能与超时评估**：
  - 小红书（200 URL，数据库直供）：一次批量查询，毫秒至秒级入缓存，后续单批分类完成。
  - 知乎（近 7 天单项目最大约 144 URL，并发 3，约 8s/条）：首次无缓存约 380–430s，低于 900s 单任务时限；7 天内复用缓存后大幅缩短。
  - 抖音（近 7 天单项目量级较低，约 1.5–2s/条）：安全落在时限与 60 RPM 限流内。

## 7. 验收标准

1. `xiaohongshu.com` 在 Stage A 超过 200 URL 时按被引次数降序截断为 200 条；其他未设限域名不截断。
2. Stage B 命中 7 天正文缓存时，三条路线均跳过正文获取并续期缓存，不查监测引用表也不调 EveryInfra API。
3. `xiaohongshu.com` 缓存未命中时走 `db_citation` 批量读取监测引用最长非空 `quoted_text` 写入缓存，不启动 Playwright；无非空正文记 `failed / empty_content`。
4. 知乎（`zhuanlan.zhihu.com`、`zhihu.com`）与抖音（`iesdouyin.com`、`douyin.com`、`m.douyin.com`）缓存未命中时走 `EveryInfraClient`：
   - 合法 URL 成功写入缓存（`fetch_method="everyinfra_api"`），超过 `max_chars` 自动截断；
   - 不支持路径前置返回 `url_excluded`，不发 HTTP 请求；
   - 空正文返回 `empty_content`；
   - 429 / 可重试 503 触发 1 次有界退避重试；失败后直接记 `failed`，绝不回退爬虫、不启动 Playwright；
   - 缺少 `EVERYINFR_APIKEY` 时记 `api_key_missing` 且不泄露任何密钥。
5. 其余站点（携程、Trip.com、今日头条等）行为与现有爬虫路径完全一致。
6. `max_word_count_level_for_domain` 返回：`xiaohongshu.com` → `3`，`zhihu.com` → `5`，`douyin.com` / `m.douyin.com` → `4`。
7. 实施完成后同步更新 [FEATURE_CHANGES.md](../../FEATURE_CHANGES.md)，并通过骨架专项与生成域回归测试（详见 [PLAN.md](./PLAN.md)）。
