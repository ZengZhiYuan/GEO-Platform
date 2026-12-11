# 评价词引用溯源与来源文章内容分析 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.
>
> 执行约束优先：本次仅编写计划；不自动开启子代理，不创建工作树或分支，不提交、不推送。后续执行方式以用户明确授权和实际可用技能为准；缺少所述执行技能时，不假装已加载，由当前会话按任务逐项实施。

**Goal:** 在不改变现有监测事实与指标口径的前提下，交付评价词来源溯源、来源文章正文版本和有原文依据的内容分析。

**Architecture:** 复用 `BrandSentimentPhrase`、`ObservationCitation` 与现有范围解析。按三个依赖递进但可独立验收的阶段增加五张业务表，抓取与 LLM 分析使用独立异步任务；每份分析绑定确定的正文快照与品牌范围。

**Tech Stack:** 现有 FastAPI、Pydantic、SQLAlchemy 2.0、Alembic、PostgreSQL/SQLite、Dramatiq/Redis、httpx、Playwright、正文抽取器、OSS 与 Fake Agent LLM；不新增数据库类型、向量库或微服务。

**Spec:** [设计方案](../specs/2026-10-31-sentiment-source-article-analysis-design.md)。本文件是总入口；具体实施步骤在三个子计划中，不能只执行本文件的摘要。

## Global Constraints

- 当前分支为 `test`，本次开始时仅有上一轮新增设计方案未跟踪，必须保留；未获明确要求不创建、切换、合并、提交、推送分支或创建 PR。
- “复用现有评价词和引用事实，不在评价词表重复保存 URL 数组。”
- “抓取和 LLM 调用不在数据库长事务内。”
- “已有评价词的正负面方向不能因文章分析结果被修改；文章态度也不能直接继承评价词方向。”
- “本能力属于监测域。”禁止监测域导入生成域；仅提取确有两个消费者的通用能力，保留原调用行为。
- 不改 `frontend/`；提供后端接口与前端对接契约，页面实施另行安排。
- 全部后端命令使用 `backend/.venv`；测试只用 SQLite、Stub broker、mock HTTP、Fake OSS 和 Fake LLM，真实付费 smoke 必须另获授权。
- 每期业务变更先 Red-Green；纯迁移与纯提取先做既有行为验证及迁移回归，不制造无意义失败。
- 本次文档未改变已发布行为，因此不新增 change-note、不修改 API 总文档；实施时按各期任务补齐。

## Review Focus

1. 引用归一化会整体替换引用 ID：第一期 T1.3 必须验证关联失效与重建，不仅检查评价词重算。
2. 现有生成域抓取要求命中 `quoted_texts`，空引文会失败：第二期 T2.1 保留原门禁，另提供与评价词无关的主正文抽取入口。
3. OSS 当前没有正文读取接口：第二期 T2.2 是外部契约验收任务，读取/授权/删除契约未核实时不启用生产抓取，不编造下载地址。
4. `A→B→A`、标题修改和抽取器升级：第二期 T2.4 验证时间顺序版本及技术重抽取，不能按历史哈希全局去重。
5. 补抓时间晚于 AI 回答：第三期 T3.3 必须输出事后快照语义；无法定位的模型引文必须被本地校验拒绝。

## 1. 阶段入口与依赖

| 顺序 | 子计划 | 独立交付物 | 本期新增表 |
| --- | --- | --- | --- |
| 1 | [第一期：评价词引用溯源](2026-10-31-sentiment-source-phase1-provenance.md) | 关键词下钻来源、来源统计、可重跑解析 | `geo_brand_sentiment_phrase_citation` |
| 2 | [第二期：文章抓取与正文快照](2026-10-31-sentiment-source-phase2-article-snapshots.md) | 去重抓取、失败恢复、授权正文读取、版本存档 | `geo_source_article`、`geo_source_article_fetch`、`geo_source_article_snapshot` |
| 3 | [第三期：观点、论据与内容变化](2026-10-31-sentiment-source-phase3-content-analysis.md) | 文章观点、评价一致性、版本差异、按需持续跟踪 | `geo_source_article_analysis` |

按 `T1.1→T1.2→T1.3→T1.4→T1.5`、`T2.1→T2.2→T2.3→T2.4→T2.5→T2.6`、`T3.1→T3.2→T3.3→T3.4` 执行。二期依赖一期验收，三期依赖二期验收；一期可单独上线。T2.2 的外部契约准备可提前进行，但不绕过其上线门禁。

建议当前先实施第一期；二、三期有明确计划，但不因文档列出就自动执行真实网页抓取或模型调用。

三个子计划的 `Files` 中，连续文件名省略的目录沿用同一项最近一个完整目录；`services/source_articles/` 一律指 `backend/app/geo_monitoring/services/source_articles/`，同模块测试一律指 `backend/tests/geo_monitoring/`。T2.1 的通用模块指 `backend/app/core/web_content/`；这是一项明确的路径展开规则，不允许按名称搜索后修改其他同名文件。

## 2. 代码与文档职责

| 路径 | 职责 |
| --- | --- |
| `backend/app/geo_monitoring/observation_models.py` | 现有引用与评价词新增可空字段 |
| `backend/app/geo_monitoring/source_article_models.py`（新） | 五张新增表，按阶段逐步添加，不提前建空表 |
| `backend/app/geo_monitoring/sentiment_source_schemas.py`（新） | 溯源和来源统计契约 |
| `backend/app/geo_monitoring/source_article_schemas.py`（新） | 文章、任务、快照与分析契约 |
| `backend/app/geo_monitoring/services/sentiment_sources.py`（新） | 确定性解析、关联发布和来源查询 |
| `backend/app/geo_monitoring/services/source_articles/`（新包） | 注册、抓取、存储、版本、分析、维护各自独立模块 |
| `backend/app/core/web_content/`（新包） | 从生成域安全提取的正文抽取、浏览器与抓取通用部分 |
| `backend/app/core/object_storage.py`（新） | 与报告兼容的对象存储协议和经核验的适配 |
| `backend/app/worker/actors/source_articles.py`（新） | `source_article_fetch`、`source_article_analysis` 及恢复任务 |
| `backend/app/geo_monitoring/api/source_articles.py`（新） | 项目内文章、快照、任务、分析 API |
| `docs/change-notes/sentiment-source-*.md`（实施时新增） | 各期监测契约与页面影响 |
| `docs/geo-monitor/来源文章分析前端对接接口文档.md`（实施时新增） | 汇总已实施接口、状态、时间与证据语义 |

## 3. 迁移、ID 与权限约定

已执行只读命令 `backend\.venv\Scripts\alembic.exe -c backend\alembic.ini heads`，当前唯一 head 为 `geo_generate_0014`。计划迁移如下：

| 阶段 | 新文件 | revision / down_revision |
| --- | --- | --- |
| 一期 | `backend/alembic/versions/20261031_0068-geo_monitoring_0065_sentiment_sources.py` | `geo_monitoring_0065` / `geo_generate_0014` |
| 一期兼容修订 | `backend/alembic/versions/20261103_0069-geo_monitoring_0066_sentiment_source_nullable_tenant.py` | `geo_monitoring_0066` / `geo_monitoring_0065` |
| 二期（暂定） | 实施时按当日日期和下一个文件序号命名 | `geo_monitoring_0067` / `geo_monitoring_0066` |
| 三期（暂定） | 实施时按当日日期和下一个文件序号命名 | `geo_monitoring_0068` / `geo_monitoring_0067` |

实施时先重新检查 head 和文件是否冲突；若已有新迁移，调整文件序号及父版本保持单 head，不创建平行迁移链，不按过期编号强行落库。

新表使用 `SegmentIdBaseModel` 和 `next_segment_ids()`，12 位 ID 检查复用现有常量；显式保存非空 `tenant_id/project_id`，JSON 兼容 PostgreSQL JSONB 与 SQLite。新业务表时间沿用 `now_store()` / `DateTime(timezone=True)` 项目惯例，API 使用 `format_utc_datetime()`，不改既有表时间类型。

租户取自已校验的 `MonitorProject.tenant_id`，Worker 不依赖 HTTP ContextVar。匿名开发模式的项目如没有租户，返回 `40970 / tenant_scope_missing`，后台跳过新能力并保留原因；不得自动造租户或修改原项目。新测试 fixture 显式设定租户；旧功能照常工作。跨租户资源沿用 `40400` 隐藏存在性。

一期初始租户规则已被 [0066 兼容修订](../../change-notes/sentiment-source-null-tenant.md)更新。关联表保留项目的租户值（允许 NULL），分析和回填均支持空租户项目。查询按当前项目鉴权规则处理，鉴权关闭时支持空租户项目。二、三期实施时按现行项目访问规则确认各表的租户列约束。

## 4. 新 API 公共约定

统一监测前缀与兼容前缀、普通鉴权 router、Pydantic 请求/响应、`code/message/data` 封装。列表为 `items/total/page/page_size`，默认 20、最大 100；沿用 `project_id/run_id/platform_codes/prompt_ids/start_at/end_at/sentiment/keyword`，不得另造不同时间筛选语义。

本计划拟新增错误码在当前代码和总文档检索中未发现占用：`40970` 输入范围不可处理，`40971` 快照/正文不可用，`40972` 输入已失效，`40973` 预算超限，`50370` 抓取出网未就绪，`50371` 存储契约或配置未就绪。每个错误附稳定 `reason`；实施时再次核验冲突并在 change-note 登记。LLM 缺配置继续用 `50301`，非法参数用既有 `40001` 或 Pydantic 422，功能关闭和越权资源用 `40400`。

异步提交返回 HTTP 202、普通响应封装与任务 ID；幂等命中同一有效任务时仍返回 202，并带 `reused=true`。GET 不触发解析、抓取、LLM 或写入。失败状态不能伪装成空数据或零覆盖率。

## 5. 全阶段验收与发布纪律

- [ ] 每个任务按子计划先执行列出的目标测试；红阶段必须因目标行为缺失失败，而不是因文件路径、环境或 fixture 错误失败。修正环境后再证明行为红灯。
- [ ] 使用 Fake 外部依赖完成该期闭环；一期纯本地，二期无 LLM，三期 Fake LLM。PostgreSQL 并发测试只读取显式的 `MIGRATION_TEST_DATABASE_URL`，未配置即 SKIP，发布前须在隔离 PostgreSQL 环境补跑。
- [ ] 每期运行 `backend\.venv\Scripts\alembic.exe -c backend\alembic.ini heads` 与 `upgrade head --sql`；多 head 时不得继续使用有歧义的 `head`。
- [ ] 验证数据迁移的空库/已有数据/旧行可空兼容、索引唯一性与离线 SQL；生产不自动 downgrade。
- [ ] 各期专项绿灯后做一次 `backend\.venv\Scripts\python.exe -m pytest -q backend\tests --basetemp .pytest-tmp-source-release`；未执行或 SKIP 必须如实登记，不把计划命令写成已通过。
- [ ] 源码变更后、继续查图前执行 `codegraph sync`；验收后执行 `codegraph status`、`codegraph sync`、`codegraph status`。索引失败单独报告。
- [ ] 更新该期 change-note、受影响生命周期、README、配置和部署文档；在 `test` 集成时依据已实施契约同步两份总文档并登记 `_integration-log.md`，不得把未来接口提前写成已实现。
- [ ] 首次发布前备份数据库及新正文对象元数据，先迁移、部署关闭功能的程序，再逐期启用；回滚关闭新能力、停止相应任务并保留历史事实与对象，不执行 `down -v`。
- [ ] 检查 `git diff --check`、最终 diff、敏感信息和 UTF-8。不擅自执行提交、推送、部署或真实收费调用。

## 6. 本次计划文档的验收

仅验证 Markdown 结构、内部引用、现有路径与新增路径标注、三个子计划的接口一致性、任务依赖和设计需求覆盖，不运行业务 pytest、不应用迁移、不执行抓取。执行实施计划时重新收集运行证据。

## 7. 需求覆盖自查

| 设计需求 | 执行任务 |
| --- | --- |
| 编号保真、直接标记、参考资料/歧义分离 | T1.1、T1.2 |
| 评价词/引用/品牌事实重建、代次保护 | T1.3、T3.1 |
| 下钻来源、去重统计、解析覆盖与历史回填 | T1.4、T1.5 |
| 复用生成域通用代码且不反向依赖 | T2.1 |
| OSS 实际读写契约、授权与对象发布 | T2.2、T2.4、T2.5 |
| URL 身份、持久任务、失败/并发恢复 | T2.3、T2.6 |
| 不可变版本、304、A→B→A、抽取器版本 | T2.4 |
| 受控出网、独立队列、删除/回收、运维 | T2.5、T2.6 |
| 品牌范围冻结、缓存、引文/长文覆盖 | T3.1、T3.2 |
| 观点、论据、一致性和确定性版本差异 | T3.2、T3.3 |
| 补抓时间语义、历史证据、部分成功 | T3.3 |
| 预算、显式持续跟踪、停止与发布 | T3.4 及每期验收 |
