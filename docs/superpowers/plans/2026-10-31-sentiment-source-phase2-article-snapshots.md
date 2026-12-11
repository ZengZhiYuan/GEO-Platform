# 第二期：文章抓取与正文快照 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.
>
> 先读[总计划](2026-10-31-sentiment-source-article-analysis-implementation.md)，本期依赖一期验收。仅在用户授权实施后执行，不自动提交、部署或发起真实抓取。

**Goal:** 对确认的来源 URL 按需抓取正文、保存不可变版本，支持失败恢复、历史快照查询和经过授权的正文读取。

**Architecture:** 从生成域提取通用抓取基础设施，保留其引文门禁；监测域用独立适配完成中立正文抽取。以数据库持久任务和文章行锁实现去重、代次隔离及版本发布，外部网络和对象存储均在事务外执行。

**Tech Stack:** 现有 httpx、Playwright、正文抽取器、Dramatiq/Redis、SQLAlchemy、Alembic、OSS；不引入爬虫平台。

**Spec:** [方案 §4.2–4.4、§6–7、§9–11](../specs/2026-10-31-sentiment-source-article-analysis-design.md)。

## Global Constraints

- 继承总计划约束。新增文章、抓取任务和正文快照三张表；不改现有引用原始 URL/标题，不自动创建 TrackedWork。
- `SOURCE_ARTICLE_FETCH_ENABLED=false`、`SOURCE_ARTICLE_BROWSER_ENABLED=false`；默认按需触发，浏览器只有出网与硬截止时间验证后才可启用。
- 文章主正文与关键词、品牌和引用摘要无关；生成域当前“引文不命中则失败”行为必须保留。
- OSS 读取契约尚未在代码中实现，T2.2 必须取得可核验契约并测试后才能宣称二期可上线；一期不受此依赖影响。
- “失败页面不能覆盖最后一次有效正文”；“第一版不跨项目共享文章和缓存”。

## Review Focus

- 空引文的生成域回归与中立抽取分离：T2.1。
- 上传成功但确认/数据库发布失败：T2.2、T2.4，不能暴露半成品快照。
- 同文章多任务及旧 Worker 回写：T2.3、T2.4，任务租约与文章锁同时验证。
- 相同正文回退、标题变化、304 无缓存：T2.4，不能错误去重或伪造未变化。
- 抓取后项目删除、浏览器子请求与对象读取越权：T2.5、T2.6，执行与发布前都复查。

## 1. 持久化契约

所有新表注册于 `backend/app/geo_monitoring/source_article_models.py`，迁移文件见总计划。

| 表 | 固定字段与约束 |
| --- | --- |
| `geo_source_article` | 非空租户/项目、规范化 URL/域名、URL 版本/哈希、首次/最近发现时间、可空 `latest_snapshot_id`、`active_fetch_id`、`fetch_enabled=false`、`next_fetch_at`；唯一 `(tenant_id,project_id,url_match_version,url_match_hash)` |
| `geo_source_article_fetch` | 文章/租户/项目、幂等键、`queued/running/succeeded/unchanged/failed/blocked`、代次/租约/重试数/下次重试、时间、请求配置指纹、HTTP 元数据/跳转链、可空 snapshot ID、对象引用、稳定错误码；唯一 `(article_id,idempotency_key)`；恢复扫描索引 `(status,next_retry_at,lease_until)` |
| `geo_source_article_snapshot` | 文章/租户/项目、版本号/前一版本、首次观察时间、页面标题/作者/日期及来源、正文/段落对象引用、正文哈希、标题加正文指纹、抽取器/规范化版本、质量与完整性、`change_origin=observed_content/extractor_upgrade`；唯一 `(article_id,version_no)`，没有正文哈希全局唯一约束 |

`ObservationCitation.source_article_id` 新增可空，必须贯穿一期已修改的归一化与重建路径。引用重建可重新按 URL 键关联，不能仅把旧 ID 原样保留；文章身份在项目内独立于引用 ID 生命周期。迁移不访问公网，不批量抓历史 URL。

`fetch` 用作任务和最终观察，不额外建任务表；同任务的有上限尝试摘要存 JSON。`article.active_fetch_id` 在行锁内保证一个活跃抓取；同一请求重复提交复用任务，不同请求但已有有效活跃任务也返回该任务。终态后再次显式抓取允许创建新观察任务。

快照中 `body_object_key/paragraphs_object_key` 是应用层不透明持久引用，可对应服务返回的 ossId，并非承诺可控制对象路径或拼接下载 URL。只有授权适配器可以解析；文章数据与报告业务类型隔离，服务侧要求的 purpose/确认字段以 T2.2 的核验契约为准。fetch 行额外保存 `staged_objects_json`，在上传获得引用后短事务登记，确认与快照发布可重复恢复。

## 2. 内部接口与配置

新增 `backend/app/geo_monitoring/source_article_schemas.py` 与 `services/source_articles/types.py`，为下列接口定义不可变类型：

```python
def register_source_articles(db: Session, *, project_id: int,
                             citation_ids: Sequence[int]) -> dict[int, int]: ...
def request_article_fetch(db: Session, *, project_id: int, article_id: int,
                          idempotency_key: str) -> FetchRequestRead: ...
def claim_article_fetch(db: Session, *, fetch_id: int, now: datetime) -> FetchClaim | None: ...
async def fetch_article_document(*, claim: FetchClaim,
                                 transport: PublicWebTransport) -> FetchedDocument: ...
def publish_article_snapshot(db: Session, *, claim: FetchClaim,
                              document: StoredDocument) -> FetchResultRead: ...
def recover_article_fetches(db: Session, *, now: datetime, limit: int) -> list[int]: ...
```

`FetchClaim` 冻结任务/文章/项目/租户 ID、generation、URL、旧快照和缓存验证头、截止时间及配置；不携带 ORM 对象或凭证。`FetchedDocument` 含原始 HTML、最终 URL、状态、页面元数据、正文段落、抽取版本/质量/完整性；`StoredDocument` 保存已写入并确认的对象引用与哈希。

配置新增 HTTP 抓取总预算 10 秒、解压后响应 2,000,000 字节、正文最多 200,000 字符、最多 5 次重定向、单域名并发 1、全局 Worker 并发 2、最多 3 次尝试（含首次）、重试间隔 60/300 秒、租约 120 秒；均可配置且校验正数/上限关系。浏览器如启用，只能消费本次剩余的总预算，不重置重定向或渲染截止时间。超长正文拒绝发布，不静默截断成完整快照。

存储/配置未就绪返回总计划错误码，不回退到生产本地临时文件。测试通过依赖注入使用内存 Fake。

## Task T2.1：安全提取通用正文与抓取基础设施

**Files:** Create `backend/app/core/web_content/__init__.py`、`body_extract.py`、`fetch_security.py`、`playwright_runtime.py`、`transport.py`；Modify `backend/app/geo_generate/clients/body_extract.py`、`fetch_security.py`、`playwright_runtime.py`、`fetch_tool.py`；Create `backend/tests/test_web_content_transport.py`、`backend/tests/test_web_content_extraction.py`；复用 `backend/tests/geo_generate/skeleton/test_skeleton_body_extract.py`、`test_tiered_fetch_tool.py`、`test_fetch_security.py`、`test_playwright_runtime.py`。

**Interfaces:** `PublicWebTransport.fetch_html(url, *, deadline, validators) -> HtmlFetchResult` 负责网络和元数据；`extract_neutral_document(html, *, final_url) -> ExtractedDocument` 负责无引文偏置的完整正文。旧生成域模块保留同名导出与依赖注入兼容入口，不把 `quoted_texts=()` 传给旧 `TieredUrlFetcher` 当作中立抓取。

- [ ] Step 1：先跑上述四个生成域回归文件保存基线；读其 monkeypatch/运行时 fixture，提取过程中保持被替换对象实际作用域兼容，避免 re-export 后测试补丁失效。纯搬移无须制造红灯。
- [ ] Step 2：写新行为测试并运行 `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\test_web_content_extraction.py backend\tests\test_web_content_transport.py --basetemp .pytest-tmp-source-p2`：同 HTML 无论评价词如何均有同一主正文；空引文可中立抽取；原生成域空引文仍失败；HTTP 元数据/304/charset/解压大小/总预算/逐跳校验有精确断言。证明新增接口尚不存在而失败。
- [ ] Step 3：把通用纯抽取、安全和浏览器部件最小提取至 core；生成域保留引文候选评分、命中门禁、排除规则和原调用接口。监测适配使用中立候选，质量失败明确返回，不能把页面导航或登录表单当正文。网络传输供两个消费者复用，不引入同义抓取器。
- [ ] Step 4：重跑新测试与四个生成域回归；测试 HTTP 主路径成功不启动浏览器、受控失败才允许浏览器回退、浏览器关闭时不启动运行时。静态检查 core 无监测/生成域反向 import。
- [ ] Step 5：核对实际解压流大小、跳转最终 URL 和原始正文没有被旧 `max_chars` 截断；提交前置仅指可审查 diff，不执行 git commit。

## Task T2.2：落实 OSS 读取、确认和对象生命周期契约

**Files:** Create `backend/app/core/object_storage.py`、`backend/app/geo_monitoring/services/source_articles/storage.py`、`backend/tests/test_article_object_storage.py`、`docs/geo-monitor/来源文章对象存储接入契约.md`；Modify `backend/app/geo_monitoring/reports/oss_client.py` 仅限已验证的通用能力提取；复用 `backend/tests/geo_monitoring/reports/test_oss_client.py`、`test_report_generation_oss.py`。

**Interfaces:** `ArticleObjectStore.put(*, scope, name, content, content_type) -> StoredObject`、`confirm(*, scope, objects)`、`read(*, scope, object_ref) -> bytes`、`delete(*, scope, object_refs)`；`StoredObject` 包含不透明持久引用、SHA-256 和大小。Scope 含非空租户/项目，不允许调用方传任意外部下载 URL。

- [ ] Step 1：核对现有报告 OSS 的上传/确认/删除实现及脱敏契约；从服务维护的正式接口定义取得读取或授权下载方式、purpose、权限、保留与幂等规则，写入接入契约和脱敏 mock 响应 fixture。该步交付的是可核验契约和 fixture，不能以猜测 GET 路径完成。拿不到读取能力时，记录二期上线阻塞，继续不依赖真实服务的任务，不把占位适配器标成生产可用。
- [ ] 核对上传与落库间崩溃窗口：服务必须提供“未确认对象自动到期”或可按受控业务前缀/业务身份列举回收的契约。若两者均没有，不能声称可完整回收未知孤儿；在契约未解决前保持生产抓取关闭，不为掩盖缺口新增同义业务表。
- [ ] Step 2：写 `test_store_round_trip_scoped_and_hash_verified`、`test_cross_project_object_ref_rejected`、`test_confirm_retry_does_not_upload_twice`、`test_read_failure_never_returns_empty_body`、`test_orphan_cleanup_respects_grace_period`；执行 `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\test_article_object_storage.py --basetemp .pytest-tmp-source-p2`，证明能力缺失导致失败。
- [ ] Step 3：依据核验契约实现唯一适配；复用现有登录、token 刷新、脱敏和重试。若服务返回短期下载地址，只由受信任服务响应获得、校验存储域名后内部读取，地址不落库；页面读取通过项目鉴权返回纯文本。上游如仅支持 ossId，使用持久引用，不虚构 bucket/key 权限。
- [ ] Step 4：重跑新存储测试与两个报告 OSS 回归；验证上传/确认/读取失败各自可重试且不泄露凭证、签名地址或正文。Fake round-trip 通过不等同真实服务契约验证通过。
- [ ] Step 5：在接入契约写清可用能力、已有证据和未完成外部验证；未核验项只阻止生产启用，不阻止一期交付。

## Task T2.3：文章注册、持久任务和并发去重

**Files:** Modify `backend/app/geo_monitoring/source_article_models.py`、`backend/app/geo_monitoring/observation_models.py`、`backend/app/geo_monitoring/services/fact_normalization.py`、`backend/app/geo_monitoring/services/domain_source_types.py`；Create 二期 migration、`services/source_articles/__init__.py`、`types.py`、`registry.py`、`fetch_jobs.py`、`backend/tests/geo_monitoring/test_source_article_registry.py`、`test_source_article_fetch_jobs.py`、`test_source_article_postgres.py`、`test_source_article_migration.py`。

**Interfaces:** 实现上文注册、request、claim、recover 接口。`register_source_articles` 只接受当前项目内的有效确认关联引用；复用版本化 URL 键并核对哈希碰撞，返回 citation ID→article ID。

- [ ] Step 1：读原作品 URL 与 PostgreSQL 并发 fixture。新增测试：同项目同 URL 不重复、query 不删除、不同项目不共享、无租户拒绝、同 URL 多引用只形成一个活跃任务、引用重算后关联保持、重复 claim 返回 None、过期租约回收 generation 加一；跨事务并发只创建一个身份/活跃抓取。
- [ ] Step 2：执行 `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_source_article_registry.py backend\tests\geo_monitoring\test_source_article_fetch_jobs.py --basetemp .pytest-tmp-source-p2`，确认缺失注册与 claim 行为失败。
- [ ] Step 3：实现模型/迁移、唯一键冲突在 savepoint 内重查、文章行锁下的任务创建与 CAS claim；Worker 先 claim commit 再网络，重试扫描通过状态/时间索引选取有界候选。事务内不得发 broker 消息，提交后投递失败由扫描恢复。
- [ ] Step 4：运行模型/任务测试及 opt-in PostgreSQL 并发测试；迁移 `heads` 与离线 SQL；确保引用重建往返不丢 `source_article_id`，既有来源指标不受新列影响。
- [ ] Step 5：核对本期默认 `fetch_enabled=false` 仅用于持续跟踪；按需请求仍可在全局能力开启时工作，不把两个开关混为一谈。

## Task T2.4：事务外抓取、对象发布与不可变版本

**Files:** Create `services/source_articles/fetching.py`、`snapshots.py`、`backend/tests/geo_monitoring/test_source_article_fetching.py`、`test_source_article_snapshots.py`；Modify `storage.py`、`fetch_jobs.py` 和 `types.py`。

**Interfaces:** 实现 `fetch_article_document`、`publish_article_snapshot`；发布前重新校验当前项目有效、`active_fetch_id`、claim generation 和旧快照。事务外完成对象 put/confirm/read 哈希确认后才进入发布锁；网络截止时间不包含后续 DB/OSS 时间，但整任务有单独租约保护。

- [ ] Step 1：写状态测试：内容 A→A 复用快照、A→B→A 产生版本 1/2/3、只改标题也新版本、抽取器升级标记技术变更；304 有有效缓存指向旧快照，304 无缓存不能成功。加入空正文/登录页/验证码/截断/超长/不同 URL canonical 不合并测试。写过期 Worker 上传后丢失发布资格、OSS 成功 DB 失败、抓取中项目删除时不发布的测试。
- [ ] Step 2：执行 `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_source_article_fetching.py backend\tests\geo_monitoring\test_source_article_snapshots.py --basetemp .pytest-tmp-source-p2`，证明版本规则/失败隔离未实现导致失败。
- [ ] Step 3：实现正文与段落规范化 V1：换行统一、去 BOM、稳定段落边界，不改词义/删限定句；段落 ID 由快照版本与段内顺序确定，字符区间左闭右开。以同抽取/规范化版本的当前内容指纹判断未变化，禁止跨全部历史哈希唯一去重。快照对象引用不可变，文章只更新最新有效指针。
- [ ] 关键断言：`test_content_reverts_to_a_creates_third_version` 固定版本正文哈希序列等于 `[hash_a, hash_b, hash_a]` 且版本号等于 `[1, 2, 3]`；`test_failed_publication_resumes_staged_objects` 验证重试复用 fetch 中已登记对象，不重新上传已确认对象。
- [ ] Step 4：执行上述测试和 T2.3 的 PostgreSQL 发布竞争测试；断言 HTTP/浏览器/OSS 调用时 DB 无活跃事务；无权发布的对象进入孤儿清理范围，不能错误删除被成功任务引用的同内容对象。
- [ ] Step 5：确认每个失败有 fetch 记录、旧快照仍可读；页面发布时间只能来自明确元数据并保留来源，抓取时间来自服务器。

## Task T2.5：异步 API、专用 Worker 与受控出网

**Files:** Create `backend/app/geo_monitoring/api/source_articles.py`、`services/source_articles/queries.py`、`backend/app/worker/actors/source_articles.py`、`backend/app/worker/preflight/source_article_fetch.py`、`backend/tests/geo_monitoring/test_source_article_api.py`、`backend/tests/worker/test_source_article_actors.py`、`test_source_article_preflight.py`；Modify `backend/app/geo_monitoring/api/__init__.py`、`backend/app/core/config.py`、`.env.example`、`docker-compose.yml`、`Dockerfile`（仅需打包已存在运行依赖时）和受控代理配置/部署校验脚本中实际受影响文件。

**Interfaces:** 路由注册在普通鉴权 router；全都要求 `project_id`，提交只引用服务端已有 ID：

部署修改限定于 `ops/link-check-proxy/config.yml`、`ops/link-check-proxy/firewall/iptables.sh`、`ops/link-check-proxy/firewall/nftables.nft`、`ops/link-check-proxy/firewall/refresh-control-allow.sh`、`ops/link-check-proxy/firewall/tests/firewall.bats` 与 `ops/link-check-proxy/firewall/HOST_ACCEPTANCE.md`：将新增 fetch Worker 受控身份接入既有规则生成/验证，不创建平行防火墙脚本，不修改 fork/vendor；未使用的防火墙后端不要求实际执行，但配置和测试保持一致。

| 接口 | 请求与响应 |
| --- | --- |
| `POST /source-articles/register` | `citation_ids` 1–100，纯本地注册，返回 ID 映射 |
| `GET /source-articles` | 现有范围筛选，通过 eligible 引用关联筛选文章，返回分页文章与最近抓取状态 |
| `POST /source-articles/{article_id}/fetches` | 有界 `Idempotency-Key` 请求头（1–128 字符），返回 202 和 fetch ID、状态、reused |
| `GET /source-articles/{article_id}` | 文章元数据、最新有效快照及抓取摘要 |
| `GET /source-articles/{article_id}/fetches` | 抓取记录分页，明确失败与未变化 |
| `GET /source-articles/{article_id}/snapshots` | 按 version_no 倒序分页 |
| `GET /source-articles/{article_id}/snapshots/{snapshot_id}/body` | 校验文章/快照/项目一致后返回有上限纯文本与段落，不返回原始 HTML |

Actor `fetch_source_article(fetch_id: int)` 消费 `source_article_fetch`。POST 从不接收任意 URL，不等待网络；GET 不创建任务。按需注册不局限负面词，正面/中性同样支持；默认优先策略不改变输入权限。

- [ ] Step 1：新增鉴权/越权/关闭开关/重复提交/非同文章快照/任务未知状态测试。preflight 测试 HTTP 与 HTTPS 重定向、所有 DNS 地址、DNS rebinding、私网/元数据、响应解压上限、伪造/过期总预算签名、浏览器子请求和下载绕过均被拒绝；未声明并实测强制出网能力时 fail-fast。
- [ ] Step 2：执行 `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_source_article_api.py backend\tests\worker\test_source_article_actors.py backend\tests\worker\test_source_article_preflight.py --basetemp .pytest-tmp-source-p2`，证明未实现接口/门禁失败。
- [ ] Step 3：实现 API/查询和 Actor；专用 fetch Worker 沿用现有验活的网络隔离/签名截止设计，但独立身份、并发和 readiness，不占用验活队列。只校验代理声明不算完成，部署检查同时验证真实阻断与 Worker 无直连路径。HTTP 可独立上线；浏览器 gate 未通过则保持关闭并返回受控失败，不能悄悄转直连。
- [ ] Step 4：运行目标测试、现有链接验活回归及容器配置静态检查；验证 broker 发送失败保留 queued 任务供恢复。正文 GET 限长并校验哈希，对象引用不可猜测越权读取；前端不收到可执行 HTML。
- [ ] Step 5：核对新 Worker 没有测试/研究脚本、凭证不进镜像；生产网络验证按现有部署手册在授权环境实施并单独留证，静态测试不能替代网络验收。

## Task T2.6：恢复扫描、对象回收与二期验收

**Files:** Create `services/source_articles/maintenance.py`、`backend/tests/geo_monitoring/test_source_article_maintenance.py`、`docs/change-notes/sentiment-source-article-snapshots.md`；Modify `backend/app/scheduler/task_registry.py`、`handlers/maintenance.py`、`platform_schedules.py`、`backend/app/worker/actors/source_articles.py`、`backend/app/geo_monitoring/services/projects.py`、`README.md`、`docs/geo-monitor/来源文章分析前端对接接口文档.md`；Create `docs/geo-monitor/来源文章抓取部署与运维说明.md`。

**Interfaces:** 新维护 task type/code `source_article.recovery`，使用当前表控调度，间隔 60 秒、时区 `Asia/Shanghai`、默认 disabled；启用抓取的部署检查要求恢复调度已初始化并启用。每轮最多处理 200 项，分页游标；恢复投递 Actor 在专用队列执行。运维使用现有平台调度初始化入口，不新增代码定时器。

- [ ] Step 1：写测试：broker 丢消息/租约过期恢复、同轮重复扫描不重发活跃 claim、达到三次尝试停止、项目删除后拒绝新抓取/发布、项目级对象不被跨项目引用；只清理已超过 24 小时宽限且无有效 DB 引用的孤儿对象。默认快照不自动过期，删除项目先阻止访问、取消/失效任务，24 小时后有界回收其新能力数据。
- [ ] Step 2：执行 `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_source_article_maintenance.py --basetemp .pytest-tmp-source-p2`，确认恢复/回收行为缺失失败。
- [ ] Step 3：接入现有 TaskRegistry、平台调度 specs 和 handler；任务 payload 禁止含任意 Python 路径或凭证。回收先查可达引用再删除对象，DB 失败不立即删除有效对象。项目软删除钩子仅失效新能力任务，实际回收在独立维护路径进行。
- [ ] Step 4：运行二期全部专项、生成域抓取/抽取/OSS回归、scheduler 注册/handler/平台调度测试；完成单 head 与离线 SQL、Fake 网络→对象→快照→授权读取闭环。生产启用必须另有 T2.2 存储契约及 T2.5 出网验证证据。
- [ ] Step 5：交付 change-note 和运维文档，列出任务积压、失败率、正文质量拒绝、版本变化、存储失败、租约回收指标；说明停用 fetch Worker 与功能开关的回滚步骤。按总计划做一次风险匹配的完整回归，不开始真实 LLM 分析。
