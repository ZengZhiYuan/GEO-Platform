# 品牌知识库 API Implementation Plan

> **For agentic workers:** 本文件是总索引。按页面/功能拆分子计划后，使用 superpowers:subagent-driven-development（推荐）或 superpowers:executing-plans，**一次只执行一个子计划**。步骤 checkbox 在各子计划文件内跟踪。

**Goal:** 在 `/api/geo-generate` 下交付品牌素材、知识项、图片、链接、竞品和知识任务 API，并实现租户隔离、OSS 单对象确认和真实 pending 任务创建。

**Architecture:** Router 只处理 HTTP 契约，Pydantic Schema 定义输入输出，Service 负责项目/品牌归属、事务、状态机、OSS 确认和跨表编排，Repository 只负责 SQL。AI 生成、向量执行和素材解析执行器不在本计划中实现；API 只创建真实业务记录与 pending 任务。

**Tech Stack:** Python 3、FastAPI、Pydantic v2、SQLAlchemy 2.0、PostgreSQL、SQLite（测试）、pytest、项目现有 Bearer Token 与统一响应。

## Global Constraints

- API 契约真源：`docs/geo-generate/品牌知识库/2026-08-05-品牌知识库API设计/SPEC.md`
- 数据库字段真源：`docs/geo-generate/品牌知识库/目标品牌素材与知识库管理/目标品牌素材与知识库管理数据库设计说明书_V1.0.md`
- 前置条件：`docs/geo-generate/品牌知识库/2026-08-05-品牌知识库实体与数据访问层/PLAN.md` 已完成且测试通过
- API 前缀固定为 `/api/geo-generate`
- `geo_generate → geo_monitoring` 允许；反向依赖禁止
- 新增表关联由应用层维护，不新增数据库外键
- 所有后端 Python/pytest 命令使用 `backend/.venv/bin/python`
- 单次 pytest 命令超时不超过 60 秒
- 前端上传 OSS；后端接口不接收二进制
- 素材创建每个请求只确认一个 `oss_id`；图片创建按 `fileList` 逐张独立确认（部分成功）
- OSS confirm 失败必须回滚数据库事务
- AI、向量、文件解析执行器不提供 stub、fake 成功路径或规则兜底
- API 创建的异步任务保持真实 `pending`
- 未经用户明确要求，执行阶段不提交、推送或创建 PR

## 子计划索引（推荐执行顺序）

| 顺序 | 子计划 | 原 Task | 说明 |
| --- | --- | --- | --- |
| 0 | [`PLAN-00-基础设施.md`](./PLAN-00-基础设施.md) | Task 1–2 | 路由鉴权、公共 Schema、任务列表投影、非终态查重 helper、scope / OSS / 哈希 |
| 1 | [`PLAN-01-素材库.md`](./PLAN-01-素材库.md) | Task 3 | 素材 CRUD / 解析重试 / 删除受理（含幂等） |
| 2 | [`PLAN-02-品牌知识.md`](./PLAN-02-品牌知识.md) | Task 4–5 | 固定模板、人工编辑、AI 归纳；任务详情（复用 PLAN-00 去重） |
| 3 | [`PLAN-03-图片库.md`](./PLAN-03-图片库.md) | Task 6 | 图片分组与统一图片 API（目标品牌与竞品按 `brand_id` 归属） |
| 4 | [`PLAN-04-链接.md`](./PLAN-04-链接.md) | Task 7 | 链接 |
| 5 | [`PLAN-05-竞品.md`](./PLAN-05-竞品.md) | Task 8 | 竞品信息（竞品图片并入 PLAN-03 统一图片 API） |
| 6 | [`PLAN-06-契约收口.md`](./PLAN-06-契约收口.md) | Task 9 | 全量回归与文档收口 |

并行说明：素材库、图片库在基础设施完成后可并行；链接依赖 `assets` 模块文件；竞品依赖基础设施；非终态查重 helper 在 PLAN-00 落地，素材删除与 AI 归纳均复用；契约收口最后执行。

## File Structure（全集）

| 路径 | 职责 | 归属子计划 |
| --- | --- | --- |
| `backend/app/geo_generate/api/__init__.py` | 生成域鉴权路由聚合 | 00 |
| `backend/app/geo_generate/api/materials.py` | 素材 API | 01 |
| `backend/app/geo_generate/api/knowledge.py` | 知识项与 AI 归纳 API | 02 |
| `backend/app/geo_generate/api/image_groups.py` | 图片分组 API | 03 |
| `backend/app/geo_generate/api/images.py` | 统一图片 API（目标品牌与竞品，按 `brand_id` 归属） | 03 / 05 |
| `backend/app/geo_generate/api/links.py` | 链接 API | 04 |
| `backend/app/geo_generate/api/competitors.py` | 竞品信息 API | 05 |
| `backend/app/geo_generate/api/kb_tasks.py` | 任务查询 API | 00（详情扩展在 02） |
| `backend/app/geo_generate/api/deps.py` | OSS confirmer / deleter 依赖注入 | 00 |
| `backend/tests/geo_generate/conftest.py` | 生成域共享 fixture | 00 |
| `backend/app/geo_generate/schemas/common.py` | 公共枚举、分页与基础输出 | 00 |
| `backend/app/geo_generate/schemas/materials.py` | 素材输入输出 | 01 |
| `backend/app/geo_generate/schemas/knowledge.py` | 知识项与归纳输入输出 | 02 |
| `backend/app/geo_generate/schemas/assets.py` | 分组、图片、链接输入输出 | 03 / 04 |
| `backend/app/geo_generate/schemas/competitors.py` | 竞品输入输出 | 05 |
| `backend/app/geo_generate/schemas/tasks.py` | 任务输入输出 | 00 / 02 |
| `backend/app/geo_generate/services/scope.py` | 租户、项目、品牌和资源归属 | 00 |
| `backend/app/geo_generate/services/oss_confirmation.py` | 单对象 OSS confirm 与确认后提交 | 00 |
| `backend/app/geo_generate/services/task_inputs.py` | 规范化输入与 SHA-256 | 00 |
| `backend/app/geo_generate/services/materials.py` | 素材状态与删除任务编排 | 01 |
| `backend/app/geo_generate/services/knowledge.py` | 模板初始化、人工编辑和归纳任务 | 02 |
| `backend/app/geo_generate/services/assets.py` | 分组、图片和链接服务（图片含竞品归属） | 03 / 04 / 05 |
| `backend/app/geo_generate/services/competitors.py` | 竞品跨表编排 | 05 |
| `backend/app/geo_generate/services/kb_tasks.py` | 任务查询、非终态查重 helper；详情在 02 | 00 / 02 |
| `backend/app/api/router.py` | include 生成域 router | 00 |
| `backend/tests/geo_generate/test_api_contract.py` | 前缀、鉴权、响应与 OpenAPI | 00 / 06 |
| `backend/tests/geo_generate/test_service_scope.py` | 租户和归属校验 | 00 |
| `backend/tests/geo_generate/test_oss_confirmation.py` | OSS 成功、失败和提交失败 | 00 |
| `backend/tests/geo_generate/test_material_api.py` | 素材 API | 01 / 06 |
| `backend/tests/geo_generate/test_knowledge_api.py` | 知识与归纳 API | 02 / 06 |
| `backend/tests/geo_generate/test_asset_api.py` | 分组、图片、链接 API | 03 / 04 / 06 |
| `backend/tests/geo_generate/test_competitor_api.py` | 竞品 API | 05 / 06 |
| `backend/tests/geo_generate/test_kb_task_api.py` | 任务 API | 02 / 06 |
| `docs/geo-generate/FEATURE_CHANGES.md` | 面向用户变更记录 | 06 |

## Execution Handoff

执行本计划前先完成并验收实体与数据访问层计划。执行方式：

1. Subagent-Driven：每个子计划（或子计划内每个 Task）使用独立实现与复核上下文。
2. Inline Execution：在当前会话按上表顺序执行，每个 Task 结束后运行专项测试。

无论选择哪种方式，都不得在本计划中实现品牌知识生成器、向量执行器或模拟成功路径。

原单体 `PLAN.md` 任务正文已迁入上表子计划文件；本文件仅作索引与全局约束。
