# 骨架正文多源获取路由 PLAN

> 对应规格：[SPEC.md](./SPEC.md)
> 日期：2026-12-01

**Goal:** 为骨架分析 Stage B 补齐「数据库直供（小红书）+ EveryInfra 外部 API（知乎、抖音）+ 现有爬虫（默认）」三条正文获取路线，共用现有 7 天正文缓存与下游分类/合成链路；配套落地小红书单站 200 URL 上限与平台建议字数档位。

**Architecture:**
- 新增独立客户端 `EveryInfraClient`，内聚接口地址、鉴权、超时（45s）、并发（3）、瞬态重试与知乎/抖音路径校验；配置文件只新增一个 `EVERYINFR_APIKEY`。
- 在 Stage A（`citations.py`）增加按域名内置单站 URL 上限截断（`xiaohongshu.com: 200`）。
- 在 Stage B（`classification_fetch.py`、`classification_execution.py`）按域名分流到 `crawler` / `db_citation` / `everyinfra_api`，抽取公共缓存写入 helper 供三路复用；非爬虫路线不初始化 Playwright，外部 API 失败不回退爬虫。

## Global Constraints

- 遵循 Red-Green TDD：每个行为改动先写失败测试，再做最小实现。
- 严格复用现有能力：数据库直供复用监测域 `resolve_source_url_observation_scope` + `iter_source_citation_url_facts`；外部 API 与数据库直供复用 `FetchOutcome` 与现有缓存写入逻辑，外部 API 同步入口复用 `run_on_process_loop`（禁止 `asyncio.run`），不新建平行结构。
- 不修改数据库表结构，不做 Alembic 迁移。
- 不修改默认 `GEO_GENERATE_SKELETON_SOURCE_DOMAIN_WHITELIST`，不修改 Stage C / 整体分析 / 周推送 / 前端代码，不破坏 `fetch_contents` 签名。注意默认白名单已含 `zhuanlan.zhihu.com` 与 `iesdouyin.com`，发布前目标环境须确认已配置 `EVERYINFR_APIKEY`。
- 自动化测试全部离线（`httpx.MockTransport` + SQLite），不发起任何真实外部 HTTP 调用，不在测试或日志中写入真实密钥。
- 测试命令统一使用 `backend/.venv/bin/python -m pytest`（不传 `--timeout`）。

## File Structure

| 文件 | 动作 | 说明 |
| --- | --- | --- |
| `backend/app/core/config.py` | Modify | 新增 `EVERYINFR_APIKEY: str = ""` |
| `.env.example` | Modify | 新增 `EVERYINFR_APIKEY=` 占位项 |
| `backend/app/geo_generate/clients/everyinfra_client.py` | Create | EveryInfra 客户端（知乎 `content_detail` + 抖音 `video`、路径校验、并发、超时、重试、脱敏） |
| `backend/app/geo_generate/services/skeleton/citations.py` | Modify | 新增 `SOURCE_DOMAIN_URL_LIMITS`（`xiaohongshu.com: 200`）与排序后截断 |
| `backend/app/geo_generate/services/skeleton/classification_types.py` | Modify | `TaskContext` 增加 `window_start: datetime \| None = None`、`window_end: datetime \| None = None`（默认 `None` 保持向后兼容） |
| `backend/app/geo_generate/services/skeleton/classification_fetch.py` | Modify | 抽取公共缓存写入 helper（含 `url_hash` 去重）；新增 `resolve_content_source_route`、`fetch_and_cache_db_citation_contents`、`fetch_and_cache_everyinfra_contents` |
| `backend/app/geo_generate/services/skeleton/classification_execution.py` | Modify | `_load_context` / `_recover_context_from_claimed` / `_context_from_loaded_task` 三处透传窗口；Stage B 按路由分流，非爬虫路线不初始化 Playwright 且忽略 `fetcher_factory` |
| `backend/app/geo_generate/services/skeleton/prompts.py` | Modify | `SITE_WORD_COUNT_LIMITS` 补齐 `xiaohongshu.com`、`zhihu.com`、`douyin.com`、`m.douyin.com` |
| `backend/tests/geo_generate/skeleton/test_everyinfra_client.py` | Create | EveryInfra 客户端全路径单元测试 |
| `backend/tests/geo_generate/skeleton/test_skeleton_citations.py` | Modify | 补充单站 URL 上限截断用例 |
| `backend/tests/geo_generate/skeleton/test_skeleton_classification_fetch.py` | Modify | 补充路由判断、数据库直供与外部 API 缓存写入用例 |
| `backend/tests/geo_generate/skeleton/test_skeleton_classification_execution.py` | Modify | 补充三路分流、缓存命中跳过、不启动 Playwright、不回退爬虫端到端用例 |
| `backend/tests/geo_generate/skeleton/test_skeleton_config.py` | Modify | 补充 `EVERYINFR_APIKEY` 默认值与覆盖读取用例 |
| `backend/tests/geo_generate/skeleton/test_skeleton_synthesize_prompts.py` | Modify | 补充小红书（3 档）、知乎主站（5 档）、抖音（4 档）字数档位断言 |
| `docs/geo-generate/FEATURE_CHANGES.md` | Modify | 实施完成后新增 2026-12-01 功能变更条目 |

## Steps

### Task 1：配置项与平台字数档位（TDD）

- [x] 先在 `test_skeleton_config.py` 新增 `EVERYINFR_APIKEY` 默认空字符串与环境变量覆盖测试；在 `test_skeleton_synthesize_prompts.py` 新增 `xiaohongshu.com → 3`、`zhihu.com → 5`、`douyin.com / m.douyin.com → 4` 及对应提示词约束行测试，运行确认失败。
- [x] 修改 `backend/app/core/config.py` 新增 `EVERYINFR_APIKEY: str = ""`；同步更新 `.env.example`。
- [x] 修改 `backend/app/geo_generate/services/skeleton/prompts.py` 的 `SITE_WORD_COUNT_LIMITS` 补齐 4 个域名。
- [x] 运行两份定向测试确认转绿。

### Task 2：Stage A 单站 URL 上限截断（TDD）

- [x] 先在 `test_skeleton_citations.py` 新增测试：
  - `xiaohongshu.com` 超过上限时按 `(-citation_count, normalized_url)` 降序截取前 200 条（可用 `url_limit_by_domain` 或构造超限样本验证默认 `SOURCE_DOMAIN_URL_LIMITS["xiaohongshu.com"] == 200`）；
  - 显式传 `url_limit_by_domain={}` 时，`xiaohongshu.com` 超过上限**不**截断（防止 `or` 误回退默认值）；
  - 未配置上限的域名（如 `tw.trip.com`）不截断；
  - `SourceGroup.citation_count` 仍反映窗口总引用数。
- [x] 修改 `backend/app/geo_generate/services/skeleton/citations.py` 实现 `SOURCE_DOMAIN_URL_LIMITS`（判断 `if url_limit_by_domain is None:` 并对 key 做 `normalize_domain`）与截断逻辑。
- [x] 运行 `test_skeleton_citations.py` 确认转绿。

### Task 3：新建 `EveryInfraClient`（TDD）

- [x] 创建 `backend/tests/geo_generate/skeleton/test_everyinfra_client.py`，基于 `httpx.MockTransport` 与零延迟 `sleep` 覆盖：
  - 知乎专栏（`zhuanlan.zhihu.com/p/{id}`，含 query 参数）与回答（含 `www.zhihu.com/question/{id}/answer/{id}`）归一化主机名后成功返回 `method="everyinfra_api"`、正文与标题；
  - 抖音（含 `www.douyin.com` / `www.iesdouyin.com` / `m.douyin.com`）`video`、`share/video`、`note`、`share/note`、`shipin` 成功返回正文，超 `max_chars` 截断；
  - 不支持路径（知乎 `/pin/`、`/question/{id}`、`/topic/`、`/people/`；抖音用户主页/搜索页；未登记域名）前置返回 `url_excluded` 且不发任何 HTTP 请求；
  - HTTP 200 返回非法 JSON / 非 dict 顶层返回 `api_invalid_json`；`results` 为空、非 dict 或 `text` 非字符串/空字符串返回 `empty_content`；
  - 429 与 `retryable=true` 的 503 重试 1 次后成功；重试仍失败返回 `api_http_503`；`retry_after=60` 被上限封顶（<= 5s）；`Retry-After` 为非数字（HTTP-date）或负数时回退默认 2.0s；
  - 3xx（`follow_redirects=False` 不跟随）、4xx（401/400/422）或 `retryable=false` 不重试直接失败（`api_http_3xx` / `api_http_4xx`）；超时/网络异常重试后返回受控错误码；
  - 缺少 `api_key` 不发请求直接返回 `api_key_missing`，日志与错误中不包含密钥值；
  - `fetch_batch` 并发控制生效且单 URL 异常相互隔离。
- [x] 创建 `backend/app/geo_generate/clients/everyinfra_client.py` 实现上述协议与方法。
- [x] 运行 `test_everyinfra_client.py` 确认全绿。

### Task 4：Stage B 三路正文获取与公共缓存写入（TDD）

- [x] 先在 `test_skeleton_classification_fetch.py` 补测：
  - `resolve_content_source_route` 对小红书、知乎（2 域）、抖音（3 域）、默认爬虫域，以及带 `www.` / 大写域名的路由结果；
  - `fetch_and_cache_db_citation_contents`：从监测引用表按窗口 + `contains_brand=False` 取每 URL 最长非空 `quoted_text`，按 `max_chars` 截断并写入 `geo_skeleton_url_content`（`fetch_method="db_citation"`）；空文本记 `empty_content`；窗口缺失（`window_start/end` 为 `None`）记 `window_missing` 且不查库；品牌导向引用不混入；
  - `fetch_and_cache_everyinfra_contents`：调用客户端并批量写入缓存（`fetch_method="everyinfra_api"`），失败项不写缓存并保留失败 `FetchOutcome`；传入爬虫 `FetchOptions(timeout_seconds=20)` 时不覆盖客户端内置 45s 超时，仅应用 `max_chars`。
- [x] 修改 `backend/app/geo_generate/services/skeleton/classification_fetch.py`：
  - 提取公共 `_cache_fetched_outcomes(...)`（按 `url_hash` 去重）供爬虫、数据库直供、外部 API 三条路线共用；
  - 实现 `resolve_content_source_route`（内含 `normalize_domain`）、`fetch_and_cache_db_citation_contents`（只读短会话关闭后再写缓存）、`fetch_and_cache_everyinfra_contents`（通过 `run_on_process_loop` 执行）；
  - 保持 `fetch_contents` 与 `fetch_and_cache_contents` 现有签名完全兼容。
- [x] 运行 `test_skeleton_classification_fetch.py` 确认转绿。

### Task 5：Stage B 任务执行层接线（TDD）

- [x] 先在 `test_skeleton_classification_execution.py` 补测：
  - `xiaohongshu.com` 缓存未命中走 `db_citation`、不调用 `chromium_provider` 且忽略 `fetcher_factory`、明细 `fetch_method="db_citation"`、正常进分类并建 combo；二次运行命中 7 天缓存（`fetch_method="cache"`）且不再查引用正文；
  - `zhuanlan.zhihu.com` / `zhihu.com` / `iesdouyin.com` 走 `everyinfra_api`、不调用 `chromium_provider` 且忽略 `fetcher_factory`；单条失败记 `fetch_status="failed"` 且绝不回退爬虫；二次运行命中缓存不重复调 API；
  - 未传 `everyinfra_client_factory` 时正确从 `settings.EVERYINFR_APIKEY` 构造客户端；缺少 `EVERYINFR_APIKEY` 时全部 URL 落 `fetch_status="failed", fetch_error="api_key_missing"`，任务可控收尾不崩溃；
  - `persist_lease_exhausted_failure`（经 `_context_from_loaded_task`）正常收敛失败不抛 `TypeError`；
  - 现有爬虫站点（如 `tw.trip.com`）行为不变。
- [x] 修改 `classification_types.py` 与 `classification_execution.py`：
  - `TaskContext` 新增 `window_start: datetime | None = None`、`window_end: datetime | None = None`，并在 `_load_context`、`_recover_context_from_claimed`、`_context_from_loaded_task` 三处透传（`store_to_utc` 归一）；
  - `pending_fetch` 按 `resolve_content_source_route(source.normalized_domain)` 分流；支持可选注入 `everyinfra_client_factory` 方便测试。
- [x] 运行 `test_skeleton_classification_execution.py` 确认转绿。

### Task 6：文档同步与全量回归验证

- [x] 更新 `docs/geo-generate/FEATURE_CHANGES.md`，新增 `2026-12-01` 条目（变更摘要、影响范围、验证方式）。
- [x] 更新本目录 [SPEC.md](./SPEC.md) 状态为「已实施」。
- [x] 运行专项与模块回归测试：
  ```bash
  cd backend
  .venv/bin/python -m pytest tests/geo_generate/skeleton -q
  .venv/bin/python -m pytest tests/geo_generate -q
  ```
- [x] 执行局部检查：确认 `docs/geo-generate/` 命名、引用有效、无敏感信息、`git diff --check` 通过；若仓库存在 `.codegraph/` 则同步索引。

### Task 7：代码评审后补强（已完成）

- [x] `EveryInfraClient`：`api_key` 构造时剔首尾空白与换行（纯空白等同未配置），避免 `Authorization` 头非法；`fetch_batch` 空列表短路；`fetch_one` 补单条异常隔离；429/503 响应体只解析一次 JSON，错误体 `retry_after` 无效时继续读 `Retry-After` 头。
- [x] 抖音路径校验改为正则锚定单作品链接（要求非空作品 ID），搜索页、用户主页子路径与空 ID 前置返回 `url_excluded`。
- [x] `load_longest_quoted_texts`（原私有 `_load_longest_quoted_texts`）：窗口先经 `to_store` 归一，与 Stage A 同口径；转为公开只读入口并同步 `backend/scripts/geo_generate/skeleton_pipeline_probe.py`。
- [x] `_cache_fetched_outcomes`：去重只作用于写库行数，同 `url_hash` 的每个成功 URL 均回填同一缓存行，不再误标 `fetch_failed`。
- [x] `fetch_and_cache_everyinfra_contents`：按每批 20 条分批调用并逐批落盘缓存，任务中断不丢已付费正文。
- [x] `prompts.py` 字数档位查表统一经 `normalize_domain`；`classification_execution.py` 三处窗口透传补 `None` 防御。
- [x] 补充回归测试（时区边界、同 hash 映射、分批落盘、密钥去空白、抖音反例、空批次、单条异常、退避回退响应头、域名归一），清理本次改动的 ruff 告警。
