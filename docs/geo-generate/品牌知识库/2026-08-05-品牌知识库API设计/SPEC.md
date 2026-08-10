# 品牌知识库 API 设计 SPEC

> 日期：2026-08-05（更新于 2026-08-06：向量服务接入——`KnowledgeBaseClient`、`material_vectorize` / `competitor_vectorize` 同步执行与素材删除向量清理已落地，详见 [`../2026-08-06-向量服务接入/SPEC.md`](../2026-08-06-向量服务接入/SPEC.md)；竞品别名智能生成预览接口已落地，详见 [`../2026-08-06-竞品别名智能生成/SPEC.md`](../2026-08-06-竞品别名智能生成/SPEC.md)；素材上传与解析解耦——`POST /parse` 改为 multipart `file`、删除 `/parse-retry` 与 OSS 下载依赖，详见 [`../2026-08-06-素材上传与解析解耦/SPEC.md`](../2026-08-06-素材上传与解析解耦/SPEC.md)；品牌形象 GET/PUT profile 已落地，详见 [`../2026-08-06-品牌形象编辑/SPEC.md`](../2026-08-06-品牌形象编辑/SPEC.md)；2026-08-05：移除后端文件大小限制；素材与图片删除改为先 OSS 删除后提交事务；链接 URL 校验归请求层 `422`，补充链接响应结构与归属校验；品牌知识改为整份 Markdown 读写；图片创建/列表/详情/删除合并为统一图片 API——按 `brand_id` 归属、`fileList` 批量上传、唯一 `delete` 删除接口；生成域 OSS 确认与删除：`confirm_batch` 整批原子图片创建、`delete-batch` 已落地、`image_ids` `1..50`、竞品关联图 >50 → `422`；素材解析与 AI 归纳执行器规格确认——解析器抽象层（txt/markdown/docx）、`POST /parse` 同步受理解析、`POST /ai-summaries` 同步执行 AI 归纳并全量覆盖写知识版本、生成域自有 LLM 封装与 `prompts.py`，详见 [`../2026-08-05-素材解析与AI归纳执行器/SPEC.md`](../2026-08-05-素材解析与AI归纳执行器/SPEC.md)）
>
> 状态：已确认
>
> API 前缀：`/api/geo-generate`
> 关联文档：
>
> - [目标品牌素材与知识库管理需求规格说明书_V1.0.md](../目标品牌素材与知识库管理/目标品牌素材与知识库管理需求规格说明书_V1.0.md)
> - [目标品牌素材与知识库管理数据库设计说明书_V1.0.md](../目标品牌素材与知识库管理/目标品牌素材与知识库管理数据库设计说明书_V1.0.md)
> - [品牌知识库页面功能说明.md](../目标品牌素材与知识库管理/品牌知识库页面功能说明.md)
> - [品牌知识库实体与数据访问层 SPEC](../2026-08-05-品牌知识库实体与数据访问层/SPEC.md)
> - [品牌形象编辑 SPEC](../2026-08-06-品牌形象编辑/SPEC.md)

## 1. 文档目标

本文档定义目标品牌素材与知识库管理第一版 HTTP API，以及 API 层需要保证的鉴权、租户隔离、状态校验、事务边界、OSS 业务确认和异步任务创建规则。

本期采用“资源 CRUD + 显式异步命令”，其中素材解析与 AI 归纳执行器已落地（同步受理语义，详见 [`../2026-08-05-素材解析与AI归纳执行器/SPEC.md`](../2026-08-05-素材解析与AI归纳执行器/SPEC.md)；解析字节来源见 [`../2026-08-06-素材上传与解析解耦/SPEC.md`](../2026-08-06-素材上传与解析解耦/SPEC.md)）：

- 素材、知识项、图片分组、图片、链接和竞品信息使用资源型 API。
- AI 归纳、素材解析和素材删除联动使用显式命令。
- 素材向量化、AI 归纳和竞品向量化统一创建真实的 `geo_brand_kb_task`。
- 素材解析全文是唯一需要向量化的目标品牌内容；AI 归纳与人工编辑产出的品牌知识正文不向量化。
- 平台不实现素材分片、Embedding 与向量索引写入：向量化执行器只需将待向量化内容（素材解析全文、竞品 `vector_content`）通过一个向量服务 API 调用传输过去，分片由向量服务端完成。
- 素材解析执行器（txt/markdown/docx）与品牌知识生成器（AI 归纳一次 LLM 调用）已落地（见 [`../2026-08-05-素材解析与AI归纳执行器/SPEC.md`](../2026-08-05-素材解析与AI归纳执行器/SPEC.md)；解析字节来源见 [`../2026-08-06-素材上传与解析解耦/SPEC.md`](../2026-08-06-素材上传与解析解耦/SPEC.md)）；素材向量化执行器与 `material_parsed` 任务已落地（见 [`../2026-08-06-向量服务接入/SPEC.md`](../2026-08-06-向量服务接入/SPEC.md)）。
- 暂缓能力不得返回模拟成功、伪造知识或伪造向量同步结果。

数据库字段、约束和物理枚举以数据库设计说明书为真源；本文档只定义 API 契约和应用服务行为。

## 2. 范围

### 2.1 本期 API 包含

1. 目标品牌素材创建、列表、详情、解析（multipart `file`）和删除受理。
2. 固定知识模板初始化、知识项整份 Markdown 查询、整体人工编辑和 AI 归纳（同步执行并写知识版本）。
3. 用户勾选素材后执行 AI 归纳（见 §8.4）。
4. 项目图片分组创建、列表和删除（不支持修改）。
5. 项目图片统一创建、列表、详情和批量删除（不支持修改）：目标品牌与竞品图片共用同一接口，按 `brand_id` 归属。
6. 链接创建、列表和删除。
7. 竞品信息创建、列表、详情、编辑、删除与同步关注竞品。
8. 品牌知识任务列表和详情查询。
9. 前端直传 OSS 后，后端保存业务记录并调用 OSS 业务确认。
10. 目标品牌形象查询与全量保存（名称、介绍、`logo_oss_id`；Logo OSS confirm_batch（bindings 单元素）/ 旧对象尽力删除）。
11. Bearer Token 鉴权、租户隔离、统一响应、分页和业务错误。

### 2.2 本期 API 不包含

- 创建接口接收文件二进制或代理上传 OSS（解析字节由 `POST /parse` 以 multipart `file` 提交，见 §7.4 与 [`../2026-08-06-素材上传与解析解耦/SPEC.md`](../2026-08-06-素材上传与解析解耦/SPEC.md)）。
- 文件预览、下载或临时签名 URL 生成。
- 解析时从 OSS 下载文件（含 `download_material_bytes` / `oss_download` 占位，已删除）。
- 向量知识库产品侧检索（`KnowledgeBaseClient.search` 契约已落地，工作台 RAG 调用仍不在本期，见 [`../2026-08-06-向量服务接入/SPEC.md`](../2026-08-06-向量服务接入/SPEC.md) §2.2）。
- 向量切片、Embedding 与索引写入（由向量服务端完成；平台经 Client 传输全文）。
- 链接抓取、解析和向量化。
- 目标品牌图片向量化。
- 知识项恢复为 `auto`（不提供单独手动接口；AI 归纳全量覆盖后自然置回 `auto`，见 §8.4）。
- 任务终态原地恢复。

### 2.3 API 与异步执行器边界

API 负责：

- 校验输入及资源归属。
- 计算确定性输入快照和哈希。
- 在业务事务内创建真实任务。
- 异步任务路径返回真实的 `pending` 状态；同步路径（素材解析、AI 归纳）返回终态或明确冲突码（见 §7.4 / §8.4）。
- 提供任务查询。
- 同步受理素材解析与 AI 归纳执行（见 §7.4 / §8.4）。

已落地的执行器（详见 [`../2026-08-05-素材解析与AI归纳执行器/SPEC.md`](../2026-08-05-素材解析与AI归纳执行器/SPEC.md)；解析字节来源见 [`../2026-08-06-素材上传与解析解耦/SPEC.md`](../2026-08-06-素材上传与解析解耦/SPEC.md)；向量化见 [`../2026-08-06-向量服务接入/SPEC.md`](../2026-08-06-向量服务接入/SPEC.md)）：

- 素材解析（txt/markdown/docx）：`pending/parse_failed/超时 parsing -> parsing -> ready/parse_failed`，不创建 `geo_brand_kb_task`；未超时 `parsing` 拒绝重入（`40941`）；`ready` 后同请求内同步执行 `material_vectorize`。
- AI 归纳（`kb_rebuild` 一次 LLM 调用）：创建或超时回收非终态任务后同步执行到 `success/failed`；未超时非终态返回 `40943`；成功时写 `origin_type=ai` 知识版本并切换知识项指针（全量覆盖，含人工编辑项）。
- 素材向量化（`material_vectorize`）：`pending -> vectorizing -> success/failed`；成功写入 `vector_raw_id`；向量失败不回退素材 `parse_failed`。
- 素材删除重构（`kb_rebuild`，`material_deleted`）：OSS 删除后先向量清理（有 `vector_raw_id` 时），再同步执行知识重构到终态（见删除联动 SPEC）。
- 竞品向量化（`competitor_vectorize`）：create/update/delete 后同请求内同步执行到 `success/failed`；替换先删后写；删除清空 `vector_raw_id`。

未接入时，对应任务保持 `pending`。API、页面和测试不得把仍异步路径的 `pending` 解释为处理完成；不得把 AI 归纳同步路径的中间态 `rebuilding` 作为成功响应返回。

## 3. 总体架构

```text
FastAPI Router
    ↓ Pydantic 校验、统一响应
Application Service
    ↓ 租户/项目/品牌/状态/并发校验
Repository
    ↓ SQLAlchemy 事务
PostgreSQL / SQLite(test)

文件与图片创建：
前端 → OSS upload → oss_id → API → DB flush → OSS confirm_batch → DB commit

素材解析（同步受理）：
API → 素材（pending/parse_failed/超时 parsing）→ FOR UPDATE → 读取 multipart file → 置 parsing 提交 → 解析器（txt/markdown/docx）→ 落库解析全文 → ready/parse_failed（事务边界见 §13.2；超时回收见执行器 SPEC）

AI 归纳（同步受理）：
API → 勾选 ready 素材 → 短事务 FOR UPDATE 认领/创建 kb_rebuild 并置 rebuilding → 组装当前知识整份 md + 素材全文（事务外）→ LLM 归纳（生成域封装）→ 全量覆盖写 ai 版本 → 切换知识项指针 → 任务 success（事务边界见 §13.2；认领/超时见执行器 SPEC）

素材删除联动（同步）：
API → OSS delete → 素材 deleting → [事务外] 若 vector_raw_id：向量 delete → 向量失败则 deletion_failed 且不进入 kb_rebuild
  → 认领/创建 kb_rebuild(rebuilding) → 知识重构（有剩余则 LLM，无剩余则清空）→ 任务终态 + 素材 deleted/deletion_failed（见删除联动 SPEC 与向量 SPEC）
```

依赖方向保持：

```text
geo_generate → geo_monitoring（允许）
geo_monitoring ↛ geo_generate（禁止）
```

生成域可以读取监测域的项目和品牌主数据，但监测域服务不得 import 生成域模块。

## 4. 通用 API 约定

### 4.1 路由与鉴权

- 路由前缀：`/api/geo-generate`。
- 所有本模块 API 均依赖 `require_api_auth`。
- 鉴权开启时，通过 Bearer Token 获得 `tenant_id` 和 `actor_id`。
- 跨租户资源统一表现为“资源不存在”，不得泄露资源真实存在性。
- 新增和更新记录使用当前认证上下文写入 `tenant_id`、`created_by` 和 `updated_by`。

### 4.2 目标品牌寻址

现有 `geo_brand` 已保证每个项目最多一个未删除的目标品牌。目标品牌 API 使用：

```text
/projects/{project_id}/brand-kb/...
```

服务端根据 `project_id` 解析 `brand_type=target` 的有效品牌，响应中返回实际 `brand_id`。不存在目标品牌时返回明确业务错误。

竞品 API 使用竞品 `brand_id`：

```text
/projects/{project_id}/competitors/{competitor_brand_id}
```

### 4.2.1 图片品牌归属寻址

图片创建、列表、详情和批量删除统一按 `brand_id` 归属：请求必传 `brand_id`，须属于当前项目内**有效品牌**（`geo_brand.brand_type IN (target, competitor, kb_competitor)` 且未删除）。跨项目、跨租户或无效品牌一律返回 `40400`，不泄露资源真实存在性。

- `brand_type=target`：目标品牌图片，`group_id` 可选。
- `brand_type=competitor` 或 `kb_competitor`：竞品图片，`group_id` 固定为空（NULL），传非空 `group_id` 返回 `422`。知识库私有竞品类型见 [`../2026-08-07-知识库私有竞品隔离/SPEC.md`](../2026-08-07-知识库私有竞品隔离/SPEC.md)。

### 4.3 统一响应

成功：

```json
{
  "code": 0,
  "message": "success",
  "data": {}
}
```

分页：

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "items": [],
    "total": 0,
    "page": 1,
    "page_size": 10
  }
}
```

业务失败：

```json
{
  "code": 42210,
  "message": "知识内容不能为空",
  "data": null
}
```

参数校验失败沿用全局 `code=422`。未捕获异常不得返回内部堆栈、OSS Token、文件正文或数据库信息。

### 4.4 分页、排序与时间

- `page` 默认 `1`，最小 `1`。
- `page_size` 默认 `10`，范围 `1..100`。
- 图片列表前端可显式传 `page_size=12`。
- 素材、链接、竞品和任务默认按 `updated_at DESC, id DESC`。
- 图片分组按 `sort_order ASC, id ASC`。
- 图片按 `sort_order ASC, id ASC`。
- 时间使用项目统一 ISO 8601 JSON 格式。
- 列表响应不得为获取文件大小或图片信息逐条访问 OSS。

### 4.5 ID、枚举和空值

- 所有业务 ID 为 JSON 整数。
- `task_type` 使用数据库物理枚举：`material_vectorize`、`kb_rebuild`、`kb_manual`、`competitor_vectorize`。
- 创建任务时，服务只接收业务 `trigger_type` 并调用 `resolve_task_type(trigger_type)` 推导 `task_type`；调用方不得传入 `task_type`，也不得手写触发类型与任务类型组合。
- 推导映射为：`material_parsed → material_vectorize`，`ai_summarize`、`material_deleted → kb_rebuild`，`manual_edited → kb_manual`，`competitor_created`、`competitor_updated`、`competitor_deleted → competitor_vectorize`。
- 空字段使用 JSON `null`，不使用空字符串代替。
- 页面展示“—”由前端处理。
- 页面“待使用”映射为素材 `status=ready`，不是独立 API 枚举。

## 5. OSS 上传与确认契约

OSS 平台侧的具体调用（登录、上传、业务确认、对象删除的 HTTP 端点、参数与鉴权）由 OSS 客户端封装，本 API 主题只定义服务层编排：何时调用、失败如何回滚、成功后如何提交。

- 业务确认：生成域统一 `confirm_batch`（素材 / Logo 为 bindings 单元素；图片多文件一次批量）；禁止单对象 `/confirm`（见 [`../../2026-08-05-生成域OSS确认与删除/SPEC.md`](../../2026-08-05-生成域OSS确认与删除/SPEC.md)、[`../../2026-08-06-生成域OSS确认统一confirm-batch/SPEC.md`](../../2026-08-06-生成域OSS确认统一confirm-batch/SPEC.md)）。报告侧 `/confirm` 不在本变更范围。
- 对象删除：OSS 客户端已实现 `delete_batch` / `delete` / `delete_many`（单次 `oss_ids` ≤50）；服务层按「先 OSS 删除受理后提交、失败回滚」编排。

### 5.1 标准流程

文件和图片均由前端直接上传 OSS：

```text
1. 前端上传文件或图片到 OSS，取得 oss_id（图片可多文件直传后一次提交）。
2. 前端调用本模块创建接口。
3. 后端完成业务校验，创建记录并 flush，取得记录 id。
4. 素材 / Logo / 图片：经 `confirm_oss_entities` 一次 `confirm_batch`（素材 / Logo 为 bindings 单元素；图片 flush 全部行后 bindings 多元素）。
5. OSS 确认成功：提交数据库事务并返回创建成功。
6. OSS 确认失败：回滚数据库事务并返回失败（图片为整批回滚，见 §9.2）。
```

素材创建接口每次只接收一个 `oss_id`。图片创建接口接收 `fileList` 数组（每项一个 `oss_id`，长度 `1..50`），一次 `confirm_batch` 整批原子确认，失败则全部回滚（见 §9.2）。

### 5.2 短事务限制

包含 OSS confirm / confirm_batch 或 OSS delete 的事务只能执行：

- 必要的项目、品牌、分组和重复资源校验。
- 业务对象创建与 `flush`（素材为单行；图片批量创建可在同一事务内创建并 flush 全部行，见 §9.2；删除侧为软删除状态更新）。
- 一次 OSS confirm_batch（素材 / Logo 单条或多图片批量，bindings 长度 1..50），或一次 OSS delete / delete_batch（`oss_ids` ≤50，见 §9.4）。生成域禁止单对象 `confirm`。
- 该对象必须同步产生的确定性字段和任务写入。
- `commit` 或 `rollback`。

事务内禁止：

- 文件读取或解析。
- AI 调用。
- 向量调用。
- 循环单对象 `confirm` 替代 `confirm_batch`（图片多文件必须一次批量确认）。
- 非必要聚合查询。

OSS confirm / confirm_batch 使用既有客户端超时和鉴权策略。错误日志只能记录 `biz_id`、`oss_id`、受控错误摘要和 `X-Request-ID`，不得记录 Token。

### 5.3 分布式事务边界

OSS 提供上传、业务确认和对象删除接口，但删除接口没有取消/撤销能力，因此无法提供严格的跨系统原子事务。创建与删除两侧的边界如下。

创建侧：

- OSS confirm_batch 失败：数据库事务回滚，业务记录不存在。
- OSS confirm_batch 成功且数据库提交成功：创建成功。
- OSS confirm_batch 成功后数据库提交失败：OSS 侧可能保留没有对应数据库记录的业务关联。

删除侧：

- OSS delete 失败：数据库事务回滚，业务记录保持原状（素材保持 `ready`，图片保持未删除）。
- OSS delete 成功且数据库提交成功：删除成功。
- OSS delete 成功后数据库提交失败：OSS 对象已物理删除，但数据库记录仍存在；该记录对应的文件已不可用。

两侧"外部成功、数据库提交失败"的情况必须：

- API 返回失败，不得返回模拟成功。
- 记录 `biz_id + oss_id + request_id` 结构化错误日志。
- 进入运维对账，不在请求内静默重试成另一条记录或重新上传/重新删除。

### 5.4 OSS 删除

删除素材或图片必须先调用 OSS 删除接口，OSS 删除返回成功才算删除，随后在同一数据库事务内提交软删除或状态变更；OSS 删除失败必须回滚数据库事务并返回业务错误（`50221`）。OSS 删除成功但数据库提交失败返回 `50021` 并进入运维对账。

> 已实现：`OSSClient.delete_batch`（`POST .../delete-batch`，`ossIds` 长度 `1..50`）；`delete` / `delete_many` 为其薄封装。生成域经 `get_oss_deleter` 注入与报告侧共用的 `get_oss_client()`（`OSS_*` 账号）。完整契约见 [`../../2026-08-05-生成域OSS确认与删除/SPEC.md`](../../2026-08-05-生成域OSS确认与删除/SPEC.md)；配置合并见 [`../../2026-08-06-生成域OSS配置合并/SPEC.md`](../../2026-08-06-生成域OSS配置合并/SPEC.md)。

前端不得把数据库软删除解释为 OSS 对象已经物理删除；OSS 对象是否删除以后端调用 OSS 的结果为准。单对象删除每次调用传一个 `oss_id`；批量删除图片使用一次 OSS `delete-batch`（`oss_ids` 数组，≤50），全有或全无。

## 6. 资源与路由总览

### 6.1 素材

| Method | Path | 说明 |
| --- | --- | --- |
| GET | `/projects/{project_id}/brand-kb/materials` | 素材分页列表 |
| POST | `/projects/{project_id}/brand-kb/materials` | 创建单份素材并确认 OSS |
| GET | `/projects/{project_id}/brand-kb/materials/{material_id}` | 素材详情 |
| POST | `/projects/{project_id}/brand-kb/materials/{material_id}/parse` | 同步受理素材解析（multipart `file`） |
| DELETE | `/projects/{project_id}/brand-kb/materials/{material_id}` | 受理素材删除联动 |

### 6.2 品牌知识

| Method | Path | 说明 |
| --- | --- | --- |
| GET | `/projects/{project_id}/brand-kb/knowledge-items` | 查询品牌知识（首次幂等初始化模板，返回整份 Markdown） |
| PUT | `/projects/{project_id}/brand-kb/knowledge-items` | 整体保存品牌知识（提交整份 Markdown） |
| POST | `/projects/{project_id}/brand-kb/ai-summaries` | 使用勾选素材同步执行 AI 归纳并写知识版本 |

### 6.2.1 品牌形象

| Method | Path | 说明 |
| --- | --- | --- |
| GET | `/projects/{project_id}/brand-kb/profile` | 查询目标品牌形象 |
| PUT | `/projects/{project_id}/brand-kb/profile` | 全量保存目标品牌形象 |

按 `project_id` 解析唯一目标品牌，读写 `geo_brand.brand_name`、`description`、`logo_oss_id`。PUT 要求 `brand_name`、`description`（1–500）必填；`logo_oss_id` 键必出现（`null` 表示清空）。换 Logo 时经 `confirm_oss_entities` 对 `confirm_batch`（bindings 单元素，`bizId=brand.id`）确认新对象后 commit，再尽力删除旧 OSS 对象；旧对象删除失败不回滚、不新增错误码。不返回 Logo URL、不联动品牌知识 Markdown 知识项、不创建 `geo_brand_kb_task`。完整契约见 [`../2026-08-06-品牌形象编辑/SPEC.md`](../2026-08-06-品牌形象编辑/SPEC.md)。

### 6.3 图片分组和图片

| Method | Path | 说明 |
| --- | --- | --- |
| GET | `/projects/{project_id}/image-groups` | 分组列表 |
| POST | `/projects/{project_id}/image-groups` | 创建分组 |
| DELETE | `/projects/{project_id}/image-groups/{group_id}` | 删除空分组 |
| GET | `/projects/{project_id}/brand-kb/images` | 图片分页列表（按 `brand_id` 归属，支持 `group_id` 过滤） |
| POST | `/projects/{project_id}/brand-kb/images` | 批量创建图片，一次 `confirm-batch` 整批原子（按 `brand_id` 归属） |
| GET | `/projects/{project_id}/brand-kb/images/{image_id}` | 图片详情 |
| POST | `/projects/{project_id}/brand-kb/images/delete` | 批量软删除图片（全有或全无） |

### 6.4 链接

| Method | Path | 说明 |
| --- | --- | --- |
| GET | `/projects/{project_id}/brand-kb/links` | 链接分页列表 |
| POST | `/projects/{project_id}/brand-kb/links` | 创建链接 |
| DELETE | `/projects/{project_id}/brand-kb/links/{link_id}` | 删除链接 |

### 6.5 竞品

| Method | Path | 说明 |
| --- | --- | --- |
| GET | `/projects/{project_id}/competitors` | 竞品分页和搜索 |
| POST | `/projects/{project_id}/competitors` | 创建或重新启用竞品信息 |
| GET | `/projects/{project_id}/competitors/{competitor_brand_id}` | 竞品详情 |
| PUT | `/projects/{project_id}/competitors/{competitor_brand_id}` | 编辑竞品 |
| DELETE | `/projects/{project_id}/competitors/{competitor_brand_id}` | 删除竞品知识信息 |
| POST | `/projects/{project_id}/competitors/sync` | 同步关注竞品（从监测配置写入 KB） |
| POST | `/projects/{project_id}/competitors/generate-aliases` | 智能生成竞品别名（预览，不写库；须注册在动态 `{competitor_brand_id}` 之前） |

竞品图片不再提供独立路由，统一使用 §6.3 图片 API（按 `brand_id` 归属，`group_id` 恒为空）。

### 6.6 任务

| Method | Path | 说明 |
| --- | --- | --- |
| GET | `/projects/{project_id}/kb-tasks` | 任务分页列表 |
| GET | `/projects/{project_id}/kb-tasks/{task_id}` | 任务详情 |

第一版不提供手工“重试任务”接口。**本交付版不实现**任务阶段后台自动重试：同步执行路径单次尝试失败即写 `failed`（`retry_count` 恒为 `0`）。终态任务再次执行时由原业务操作按输入规则创建新任务（同 `input_hash` 的 `failed` 直返不重跑）。

## 7. 素材 API

### 7.1 创建素材

`POST /projects/{project_id}/brand-kb/materials`

请求：

```json
{
  "name": "杭州宋城品牌介绍.pdf",
  "material_type": "pdf",
  "file_size_bytes": 5242880,
  "oss_id": "OSS-OBJECT-ID",
  "source_url": null
}
```

字段规则：

| 字段 | 规则 |
| --- | --- |
| `name` | 必填，去除首尾空白后长度 `1..255` |
| `material_type` | `txt`、`markdown`、`pdf`、`doc`、`docx` |
| `file_size_bytes` | 必填，非负 |
| `oss_id` | 必填，去除首尾空白后长度 `1..128` |
| `source_url` | 可空，仅保存原始来源，不代替本期文件上传 |

大小限制：

- 第一版不对 `file_size_bytes` 做后端大小限制，由前端上传前限制；后端仅校验非负。

处理：

1. 校验项目租户和目标品牌。
2. 创建 `status=pending` 素材记录并 flush。
3. 经 `confirm_oss_entities` 调用 OSS confirm_batch（bindings 单元素，biz_id=素材 id）。
4. confirm_batch 成功后提交。
5. **不自动解析**；前端须另调 §7.4 `/parse` 并提交 multipart `file` 推进到 `ready` / `parse_failed`。

响应 `data` 使用 `MaterialDetail`。创建后素材为 `pending`；解析成功只切换为 `ready`，不得由本接口自动创建 AI 知识重构任务；素材解析全文的向量化在 `POST /parse` 成功后的同请求内以 `trigger_type=material_parsed` 同步执行（见 [`../2026-08-06-向量服务接入/SPEC.md`](../2026-08-06-向量服务接入/SPEC.md)），不在本接口创建。

### 7.2 素材列表

`GET /projects/{project_id}/brand-kb/materials`

查询参数：

| 参数 | 说明 |
| --- | --- |
| `keyword` | 可空，按素材名称模糊搜索 |
| `status` | 可空，素材物理状态枚举 |
| `page` | 页码 |
| `page_size` | 每页数量 |

列表项：

```json
{
  "id": 101,
  "project_id": 1,
  "brand_id": 10,
  "name": "杭州宋城品牌介绍.pdf",
  "material_type": "pdf",
  "file_size_bytes": 5242880,
  "oss_id": "OSS-OBJECT-ID",
  "status": "ready",
  "error_message": null,
  "parsed_at": "2026-08-05T10:00:00",
  "created_at": "2026-08-05T09:59:00",
  "updated_at": "2026-08-05T10:00:00"
}
```

列表返回 `oss_id`；不返回 `parsed_content`、`content_hash`、`source_url`。

### 7.3 素材详情

详情在列表字段基础上增加：

- `source_url`
- `parsed_content`
- `content_hash`

本接口只返回当前解析全文，不返回解析历史版本。

### 7.4 素材解析

`POST /projects/{project_id}/brand-kb/materials/{material_id}/parse`

请求：`Content-Type: multipart/form-data`，字段 `file`（必填，非空文件字节）。缺 `file` 或空文件 → 全局 `422`，不进入 `parsing`。

仅允许：

```text
pending -> parsing
parse_failed -> parsing
parsing（已超时）-> parsing
```

处理：

1. 校验项目租户与目标品牌归属；对素材行 `SELECT … FOR UPDATE`。
2. 状态门禁：`pending` / `parse_failed` 可进入；`parsing` 仅当 `now - updated_at >= MATERIAL_PARSE_STALE_SECONDS`（默认 300，见执行器 SPEC）时可超时回收重入；未超时 `parsing` 及其他状态返回 `40941`。
3. 读取 multipart 字段 `file` 字节；缺 `file` 或空文件 → `422`（不进入 `parsing`）。
4. 素材置 `parsing`（清空 `error_message`、刷新 `updated_at`）并提交，随后执行解析。
5. 按 `material_type` 选择解析器解析全文（映射见下表）。
6. 解析成功：写入 `parsed_content`、`content_hash`（sha256）与 `parsed_at`，素材置 `ready`。
7. 解析失败：置 `parse_failed` 并写入 `error_message`（解析器异常 / 空全文 / 未实现类型）。
8. 不创建 `geo_brand_kb_task`。
9. 不执行 AI 归纳；`ready` 后同请求内同步执行 `material_parsed` → `material_vectorize`（见 [`../2026-08-06-向量服务接入/SPEC.md`](../2026-08-06-向量服务接入/SPEC.md)）。

失败重试：再次调用本接口并重新提交 `file`（含 `parse_failed` 与超时 `parsing` 回收）。原 §7.5 `/parse-retry` 已删除，见解耦 SPEC。

解析器映射：

| `material_type` | 解析器 | 说明 |
| --- | --- | --- |
| `txt` | TXT 文本 | 按 UTF-8 解码（含 BOM） |
| `markdown` | Markdown | 文本提取，保留标题与正文层级 |
| `docx` | Word | 段落与表格文本（python-docx） |
| `doc` | 未实现 | 解析失败 `parse_failed`（待后续） |
| `pdf` | 未实现 | 解析失败 `parse_failed`（待后续） |

解析结果规范化：去除 BOM、`\r\n` / `\r` 归一为 `\n`、去除首尾空白；规范化后为空视为解析失败。解析器抽象与工厂见 [`../2026-08-05-素材解析与AI归纳执行器/SPEC.md`](../2026-08-05-素材解析与AI归纳执行器/SPEC.md)。

### 7.5 删除素材

`DELETE /projects/{project_id}/brand-kb/materials/{material_id}`

首次受理并**同步执行**（完整契约见 [`../2026-08-06-素材删除联动kb_rebuild/SPEC.md`](../2026-08-06-素材删除联动kb_rebuild/SPEC.md)）：

1. 只允许有效目标品牌下 `ready` 素材进入删除。
2. 调用 OSS 删除该素材 `oss_id`；OSS 删除失败则数据库事务回滚并返回 `50221`，素材保持 `ready`。
3. 素材更新为 `deleting`。
4. [事务外] 若 `vector_raw_id`：调用知识库 Client `delete`；失败则素材 `deletion_failed`（`accepted=true`），不进入 kb_rebuild。
5. 查询同品牌其他全部 `ready` 素材，生成排序后的 `source_material_ids` 和 `input_hash`。
6. 以 `trigger_type=material_deleted` 创建或复用任务（`task_type=resolve_task_type(...)` → `kb_rebuild`），认领为 `rebuilding`。
7. 同请求内同步执行知识重构到任务终态：有剩余素材则复用 AI 归纳 LLM 全量覆盖；无剩余则跳过 LLM、清空全部知识项。
8. 成功：任务 `success`，素材 `deleted`（含软删除）；失败：任务 `failed`，素材 `deletion_failed`。

响应（统一结构 `code` / `message` / `data`，见 §4.3）成功示例：

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "material_id": 101,
    "status": "deleted",
    "task_id": 9001,
    "accepted": true
  }
}
```

执行失败时 `status=deletion_failed`、`accepted=true`、带 `task_id`。执行中冲突为 HTTP `409` / `40943`。

幂等规则：

- 已为 `deleting`：不重复调用 OSS；按认领规则继续同步执行或收敛终态。
- 已为 `deleted`：返回 `accepted=false` 和 `status=deleted`。
- `deletion_failed`：不重复调用 OSS；重建/认领任务后再次同步执行。
- 其他不允许状态返回冲突。

## 8. 品牌知识 API

品牌知识采用**整份 Markdown 读写**：GET 一次返回整套品牌知识（模板结构与当前正文渲染成的 md），PUT 一次提交整份 md，后端解析回各知识项后逐项保存。前端不再用 JSON 拼接 md，后端不再返回逐项结构化 JSON。

### 8.1 固定模板初始化

首次查询目标品牌知识项时，服务在短事务中幂等补齐当前固定模板的内容单元：

```text
status=empty
update_mode=auto
current_revision_id=null
```

初始化只插入缺失 `kb_key`，不得删除或覆盖已存在知识项。固定模板定义位于生成域代码 `knowledge_template.py`，API 不接受客户端自定义 `kb_key`。

**现行模板真源**：[../2026-08-07-品牌知识模板五视角重定义/SPEC.md](../2026-08-07-品牌知识模板五视角重定义/SPEC.md) §3（5 个平行内容单元：品牌视角 / 销售视角 / 好评素材 / 官方宣传物料 / 红线事件）。`group_key` / `group_title` 与各单元 `kb_key` / `title` 对齐占位，不参与 Markdown 分组层渲染。无数据迁移；旧键残留不参与读写，依赖清库/重建。

### 8.2 知识项查询（整份 Markdown）

`GET /projects/{project_id}/brand-kb/knowledge-items`

首次访问触发模板初始化（§8.1）。响应 `data` 直接为整份 Markdown 字符串（统一响应结构不变，`code`/`message` 包裹），按模板 `sort_order` 渲染：

- `# {title}` 内容单元标题，空行后为该单元当前生效正文（`current_revision.content`）。
- 空单元（无当前版本）只渲染标题占位、正文为空，保证所见即所得、可直接回传编辑。
- **不再输出** `##` 知识项标题层。

`group_key`、`group_title` 和 `sort_order` 来自固定模板，不新增数据库字段。

### 8.3 人工编辑（整体保存整份 Markdown）

`PUT /projects/{project_id}/brand-kb/knowledge-items`

请求：

```json
{
  "content": "# 品牌视角\n\n人工维护后的品牌视角\n\n# 销售视角\n\n……"
}
```

`content` 必填，去除首尾空白后不得为空。

**解析**：按行扫描，以一级 `# `（且非 `##`）切内容单元，标题必须与模板 `title` 精确一致才回映射到 `kb_key`；其余行（含 `##` / 更深标题）属于当前单元正文。

**保存**（单请求单事务，逐项处理、一次 commit）：

1. **缺块**（md 未含某模板项）：该项保留原内容不更新，响应 `warnings` 记录 `{kb_key, reason:"missing_block"}`。
2. **多余块**（标题不匹配模板）：忽略不保存，响应 `warnings` 记录 `{kb_key, reason:"unknown_block"}`。
3. **空正文**（标题在但正文为空）：清空该项——`status=empty`、`update_mode=auto`、`current_revision_id=null`（历史版本保留，AI 归纳可再填充）。
4. **内容未变化**（与当前正文一致）：跳过，幂等。
5. **内容变化**：复用原子事务——以 `trigger_type=manual_edited` 创建任务，`task_type=resolve_task_type(trigger_type)` 得 `kb_manual`；flush 时使用基于 `{kb_item_id, content_hash}` 的事务内临时哈希（不得提交或对外暴露）；创建 `origin_type=manual`、`status=ready` 的不可变版本并 flush；按 `{kb_item_id, revision_id, content_hash}` 覆盖任务最终 `input_hash`；切换 `current_revision_id`、置 `status=active`、`update_mode=manual_locked`。

**响应** `data`：

```json
{
  "saved_count": 5,
  "saved_item_ids": [201, 202, 203, 204, 205],
  "task_ids": [9001, 9002, 9003, 9004, 9005],
  "warnings": []
}
```

- `saved_count` / `saved_item_ids`：本次实际保存（新增版本或清空）的知识项。
- `task_ids`：本次新增人工版本关联的 `kb_manual` 任务；全部保持真实 `pending`。人工编辑任务只承担版本归属与审计，不进入 `rebuilding`，也不向量化人工版本正文（品牌知识正文不写入向量知识库）。
- `warnings`：容错处理明细，前端必须展示，不得静默忽略。

**并发**：放弃逐项乐观锁（`40940` 不再用于知识接口），靠内容哈希幂等 + 后写覆盖；相同 md 的网络重试零副作用，不会重复创建版本或任务。

### 8.4 AI 归纳

`POST /projects/{project_id}/brand-kb/ai-summaries`

请求：

```json
{
  "material_ids": [101, 102]
}
```

规则：

- 至少一个 ID。
- 去重后数量必须与请求数量一致；重复 ID 返回参数错误。
- 所有素材属于当前项目目标品牌。
- 所有素材 `status=ready` 且未软删除。
- 按素材 ID 升序保存 `source_material_ids`。
- `input_hash` 严格根据所选素材的 `id + content_hash` 计算。
- 不自动加入未勾选的 `ready` 素材。

执行（同步；细则见执行器 SPEC §3.2）：

1. 校验后短事务内按相同品牌 + `trigger_type=ai_summarize` + `input_hash` 查找任务，并对命中行 `SELECT … FOR UPDATE` 认领或创建：

```text
trigger_type=ai_summarize
task_type=resolve_task_type(trigger_type)  # kb_rebuild
trigger_id=null
status=rebuilding
source_material_ids=[...]
input_hash=<sha256>
```

2. 认领结果：
   - **终态**（`success` / `failed`）：直接返回该任务，不执行 LLM。
   - **非终态且未超时**（`now - updated_at < AI_SUMMARY_STALE_SECONDS`）：返回 `40943`（执行中），禁止双跑。
   - **非终态且已超时**：回收同一任务，置/保持 `rebuilding` 并刷新 `updated_at`，提交后同步执行到终态。
   - **未命中**：创建任务并置 `rebuilding`（同事务直接落库，`pending` 可不观察），提交后同步执行到终态。
3. 组装归纳输入：模板渲染的当前知识整份 md（含既有内容，标题结构见 `knowledge_template.py`）拼接所选素材解析全文（输入口径见执行器 SPEC）。
4. 调用生成域 LLM 一次（封装见执行器 SPEC），Prompt 要求按固定模板输出完整品牌知识 Markdown。
5. **全量覆盖**：每个模板知识项按 LLM 输出写 `origin_type=ai`、`status=ready` 版本并切换知识项指针；`update_mode=manual_locked` 的人工编辑项同样覆盖，覆盖后 `update_mode` 置回 `auto`；空内容项清空置 `empty`（历史版本保留）；内容未变化跳过。
6. 任务置 `success`（`completed_at` 记录）。
7. LLM 调用失败 / 输出不可解析：任务置 `failed` 并写入 `error_message`；不改动任何知识项。

响应（统一结构 `code` / `message` / `data`，见 §4.3）：

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "task_id": 9002,
    "status": "success",
    "source_material_ids": [101, 102],
    "accepted": true
  }
}
```

执行到终态失败时 `status=failed`、`accepted=true`。执行中冲突为 HTTP `409` / `40943`。重构产出的品牌知识正文不向量化。任务重试：终态任务不原地恢复；同 `input_hash` 的 `failed` 再次调用直接返回原任务；用户调整素材后按新 `input_hash` 创建新任务。

全量覆盖语义：AI 归纳是自动流程接管整套品牌知识，不对人工编辑项做跳过保护；「知识项恢复为 `auto`」（见 §2.2）不提供单独手动接口，仅由 AI 归纳覆盖自然达成。

## 9. 图片分组与图片 API

### 9.1 图片分组

创建请求：

```json
{
  "name": "景区",
  "sort_order": 10
}
```

规则：

- `name` 去除首尾空白后长度 `1..64`。
- 同项目未删除分组名称唯一。
- `sort_order` 为整数。
- 分组不支持修改：创建后只能删除，删除前存在未删除图片时拒绝。
- 页面“全部”不创建数据库记录。

### 9.2 创建图片

`POST /projects/{project_id}/brand-kb/images`

请求：

```json
{
  "brand_id": 501,
  "group_id": null,
  "fileList": [
    { "oss_id": "OSS-IMAGE-1", "file_name": "宋城景区入口.webp" },
    { "oss_id": "OSS-IMAGE-2", "file_name": "宋城夜景.webp" }
  ]
}
```

字段规则：

| 字段 | 规则 |
| --- | --- |
| `brand_id` | 必填，属于当前项目内有效品牌（`target` 或 `competitor`，见 §4.2.1） |
| `group_id` | 可空；仅对目标品牌生效，省略或空表示不分组；竞品图片固定为空，传非空返回 `422` |
| `fileList` | 必填，非空数组，长度 `1..50`；项内 `oss_id` 必填（`1..128`），`file_name` 必填（长度 `1..255`，扩展名只允许 `.jpg`、`.jpeg`、`.png`、`.webp`，不区分大小写）；同项目内 `oss_id` 不得重复 |

`description` 与 `sort_order` 不入参，数据库暂留空（`description=NULL`、`sort_order=0`），为后续扩展预留。图片不支持修改：归属与展示信息的变更通过删除后重新创建实现，不提供 PUT 接口。

处理：

1. 请求级校验 `brand_id` 归属、`group_id` 规则与 `fileList`（含同项目 `oss_id` 去重）。
2. 同一事务内创建全部 `KbImage` 并 flush，取得全部记录 id。
3. 一次 OSS `confirm_batch(bindings=[{biz_id: image.id, oss_id}, ...])`；成功则一次 commit，失败则整批 rollback 并返回 `50220`。
4. confirm_batch 成功后 commit 失败返回 `50020`（对账）。

目标品牌图片与竞品图片均**不创建向量任务**。

成功响应（整批原子，无 `failed`）：

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "items": [
      { "oss_id": "OSS-IMAGE-1", "image_id": 601, "file_name": "宋城景区入口.webp" },
      { "oss_id": "OSS-IMAGE-2", "image_id": 602, "file_name": "宋城夜景.webp" }
    ]
  }
}
```

- `items`：全部成功图片的 `oss_id`、`image_id`、`file_name`。
- 不返回 `failed`；任一张确认失败则整请求失败，数据库无任何本次创建行。
- 禁止循环单对象 `confirm` 或「部分成功 / 部分失败」混合结果。

### 9.3 图片列表和详情

列表查询：

`GET /projects/{project_id}/brand-kb/images`

| 参数 | 说明 |
| --- | --- |
| `brand_id` | 必填，属于当前项目内有效品牌（§4.2.1） |
| `group_id` | 可空；省略表示全部分组；竞品图片分组为空，`group_id` 过滤恒无结果 |
| `page` | 页码 |
| `page_size` | 每页数量 |

列表项包含：

- `id`
- `project_id`
- `brand_id`
- `group_id`
- `file_name`
- `description`
- `oss_id`
- `sort_order`
- `created_at`
- `updated_at`

详情：`GET /projects/{project_id}/brand-kb/images/{image_id}?brand_id=...`，`image_id` 须属于该 `brand_id` 与项目，否则 `40400`。API 不生成 OSS 访问 URL。

### 9.4 删除

唯一删除接口为批量删除（单张删除通过传入单元素 `image_ids` 实现）。

`POST /projects/{project_id}/brand-kb/images/delete`

请求：

```json
{
  "brand_id": 501,
  "image_ids": [601, 602]
}
```

规则：

- `brand_id` 必填，属于当前项目内有效品牌（§4.2.1）；`image_ids` 非空、无重复、长度 `1..50`。
- 所有图片必须属于当前项目且属于该 `brand_id`；任一 ID 不存在或越权时整批失败，不允许部分删除。
- 使用一次 OSS `delete-batch` 删除全部 `oss_id`（≤50）；OSS 删除失败则数据库事务回滚并返回 `50221`，整批图片保持未删除。
- 在同一事务内全部软删除。
- 不创建向量任务。

响应：`data` 返回 `{"deleted": true, "deleted_count": 2}`。

## 10. 链接 API

创建请求：

```json
{
  "name": "杭州宋城官方网站",
  "url": "https://example.com"
}
```

规则：

- `name` 去除首尾空白后长度 `1..255`。
- `url` 必填，只允许绝对 `http` 或 `https` URL。URL 格式校验由请求层 Pydantic `AnyHttpUrl` 完成，非法 URL 返回全局 `422`，不映射到 `4221x` 业务错误码（§14）。
- 第一版允许同一目标品牌保存重复 URL，不增加未确认的唯一规则。
- 列表不提供搜索。
- 删除为软删除。
- 不抓取、不解析、不向量化。
- 创建与删除前，服务端按 SPEC §4.2 解析当前项目有效目标品牌；解析不到目标品牌、或链接不属于当前项目目标品牌（含跨项目/跨租户）一律返回 `40400`，不泄露资源真实存在性。

URL 入库前转为字符串（AnyHttpUrl 会小写 scheme/host、去除默认端口）；入库与响应值保持一致。

响应：

- 创建：`data` 返回链接详情，含 `id`、`project_id`、`brand_id`、`name`、`url`、`created_at`、`updated_at`。
- 列表：`data` 为标准分页结构，`items` 为链接列表项（不含 `parsed` 类派生字段）。
- 删除：`data` 返回 `{"link_id": 123, "deleted": true}`。

## 11. 竞品 API

### 11.1 竞品标识

竞品资源路径使用 `geo_brand.id`，响应同时返回：

- `brand_id`
- `competitor_kb_id`

竞品名称保存在 `geo_brand.brand_name`；别名、描述和 URL 保存在 `geo_competitor_kb`。

### 11.2 创建或重新启用竞品

`POST /projects/{project_id}/competitors`

请求：

```json
{
  "brand_name": "乌镇景区",
  "aliases": ["乌镇", "Wuzhen"],
  "description": "竞品描述",
  "url": "https://example.com"
}
```

规则：

- `brand_name` 必填，去除首尾空白后长度 `1..255`。
- `aliases` 可空；每项去除首尾空白、去重、不得包含逗号，最终使用英文逗号连接保存。
- `description` 可空，最长 500 字符。
- 页面创建入口 `url` 必填，必须为绝对 `http` 或 `https` URL。
- 项目内活动品牌名称不得重复；冲突返回监测侧既有码 `40012`。

处理：

1. 已存在活动竞品品牌（`competitor` / `kb_competitor`）且已有活动竞品信息：返回名称重复错误。
2. 已存在活动竞品品牌但竞品信息已软删除：复用并恢复原 `geo_competitor_kb`（监测侧 `competitor` 保持原类型；知识库私有保持 `kb_competitor`）。
3. 同名品牌已整体软删除：复用原品牌 ID 和竞品信息 ID，并将 `brand_type` 写为 `kb_competitor`。
4. 不存在时创建 `brand_type=kb_competitor` 品牌和竞品信息（不进项目配置；见 [`../2026-08-07-知识库私有竞品隔离/SPEC.md`](../2026-08-07-知识库私有竞品隔离/SPEC.md)）。
5. 确定性生成 `vector_content` 和 `content_hash`。
6. 以 `trigger_type=competitor_created` 创建任务，并在写入前执行 `task_type = resolve_task_type(trigger_type)`，得到 `competitor_vectorize`；同请求内同步执行到终态。

创建接口不接收图片数组。竞品创建成功后，前端通过统一图片 API（§9.2）以该竞品 `brand_id` 上传（`fileList`，一次 `confirm-batch`）。

### 11.3 列表、搜索和详情

列表查询参数：

- `keyword`：按竞品名称或 URL 模糊搜索。
- `page`
- `page_size`

响应项：

```json
{
  "brand_id": 701,
  "competitor_kb_id": 801,
  "brand_name": "乌镇景区",
  "aliases": ["乌镇", "Wuzhen"],
  "description": "竞品描述",
  "url": "https://example.com",
  "content_hash": "64字符SHA-256 hexdigest",
  "vector_task_status": "pending",
  "created_at": "2026-08-05T12:00:00",
  "updated_at": "2026-08-05T12:00:00"
}
```

`vector_content` 是服务端派生缓存，默认不对页面返回。详情不返回关联图片列表：图片由前端通过统一图片 API（§9.3）按 `brand_id` 拉取。

竞品列表的 `vector_task_status` 必须通过一次批量查询获取各竞品最新任务状态，不得逐条查询造成 N+1。

### 11.4 编辑竞品

`PUT /projects/{project_id}/competitors/{competitor_brand_id}`

请求字段与创建相同。编辑页面要求 URL 非空。

在同一事务内：

1. 校验竞品品牌和竞品信息归属。
2. 更新 `geo_brand.brand_name` 和竞品普通字段。
3. 由品牌名、别名、描述和 URL 重新计算 `vector_content`（不含图片；图片不参与竞品派生内容）。
4. 计算新的 `content_hash`。
5. 内容哈希有变化时创建 `competitor_updated` 任务并同请求内同步执行 `competitor_vectorize` 到终态。
6. 内容无变化时不创建重复任务。

### 11.5 删除竞品知识

删除操作：

- 收集该竞品全部活动图片 `oss_id` 后一次 OSS `delete-batch`；若数量 **>50**，在调用 OSS 前返回 `422`，不切块、不静默截断。
- OSS 删除失败则数据库事务回滚并返回 `50221`。
- 软删除 `geo_competitor_kb`。
- 软删除该竞品下所有图片。
- 保留监测侧 `geo_brand`，不影响监测关注关系。
- 创建 `competitor_deleted` 任务并同请求内同步执行向量清理到终态；成功清空 `vector_raw_id`。
- 删除任务输入哈希使用 `{competitor_kb_id, is_deleted:true}`。

响应表示业务软删与向量清理已在同请求内执行到终态（或 `deletion_failed` 类失败由任务 `failed` 反映）。

### 11.6 同步关注竞品

`POST /projects/{project_id}/competitors/sync`

无请求体。将项目监测配置中活动竞品 Brand（`brand_type=competitor`、`status=active`、未删除）同步为 `geo_competitor_kb` 记录，供竞品页列表展示与后续编辑。

要点：

- **显式同步**：不在 GET 竞品列表为空时自动回填。
- **已有活动 KB**：跳过，不覆盖字段。
- **软删 KB**：复活并复用原 `competitor_kb_id`；`aliases` / `description` / `url` **清空**（不回填监测字段）。
- **首次新建**：写入名称对应 KB；尽量从监测侧回填别名、`description`、`official_domain`（URL 须带 `http://` 或 `https://` scheme，否则 `url=null`）。
- **向量任务**：不创建 `geo_brand_kb_task`。
- **响应**：`created_count`、`reactivated_count`、`skipped_count`；`items` 仅含本次新建或复活项（UI 列 + `brand_id`）。配置无竞品时三计数为 0、`items=[]`，仍 `code=0`。

完整契约、字段映射与测试验收见 [`../2026-08-05-同步关注竞品/SPEC.md`](../2026-08-05-同步关注竞品/SPEC.md)。

### 11.7 智能生成竞品别名

`POST /projects/{project_id}/competitors/generate-aliases`

根据表单草稿同步调用生成域 LLM，返回规范化后的别名建议；**不写库**、**不创建** `geo_brand_kb_task`。添加/编辑竞品弹窗「智能生成」使用；用户点「确定」仍走 §11.2 创建或 §11.4 编辑落库。

请求：

```json
{
  "brand_name": "西湖景区",
  "description": "杭州著名景点",
  "url": "https://example.com"
}
```

| 字段 | 必填 | 说明 |
| --- | --- | --- |
| `brand_name` | 是 | strip 后 1–255 |
| `description` | 否 | strip 后空视为 `null`；非空 1–500 |
| `url` | 否 | 省略或 `null` 允许；若提供须为合法 `http`/`https` URL |

禁止未声明额外字段（`extra=forbid`）。

响应 `data`：

```json
{
  "aliases": ["杭州西湖", "西湖景区", "西湖"]
}
```

| 字段 | 说明 |
| --- | --- |
| `aliases` | 规范化后的建议别名，至少 1 个、至多 8 个；顺序即展示顺序 |

前端约定：成功时用 `aliases` **整表替换**别名字段（逗号拼接展示）；失败展示 `message`，不改动现有别名。

错误码：`40400`（跨租户/项目不可见）、`422`（Body 校验）、`50340`（生成域 LLM 未配置）、`50341`（LLM 调用失败、输出不可解析或规范化后为空）。不复用 `42212`（模型输出非法项丢弃，仅最终列表为空时升 `50341`）。

完整契约、规范化规则与测试验收见 [`../2026-08-06-竞品别名智能生成/SPEC.md`](../2026-08-06-竞品别名智能生成/SPEC.md)。

### 11.8 竞品图片

竞品图片不再提供独立接口，统一使用 §9 图片 API：创建、列表、详情与批量删除均按竞品 `brand_id` 归属（§4.2.1），`group_id` 恒为空（NULL），传非空 `group_id` 返回 `422`。

- 竞品图片创建：§9.2，`brand_id` 传竞品品牌 ID，`group_id` 省略或空。
- 竞品图片列表/详情：§9.3，`brand_id` 传竞品品牌 ID；`group_id` 过滤对竞品恒无结果。
- 竞品图片删除：§9.4 批量删除，`brand_id` 传竞品品牌 ID，单张删除传单元素 `image_ids`。

竞品图片增删只维护 `geo_kb_image` 记录，**不刷新**竞品 `vector_content` / `content_hash`，**不创建** `competitor_updated` 任务。

图片不支持修改：删除后重新创建。

## 12. 任务 API

### 12.1 列表

`GET /projects/{project_id}/kb-tasks`

查询参数：

| 参数 | 枚举或说明 |
| --- | --- |
| `brand_id` | 可空 |
| `task_type` | `material_vectorize`、`kb_rebuild`、`kb_manual`、`competitor_vectorize` |
| `status` | `pending`、`rebuilding`、`vectorizing`、`success`、`failed` |
| `page` | 页码 |
| `page_size` | 每页数量 |

列表项：

```json
{
  "id": 9002,
  "project_id": 1,
  "brand_id": 10,
  "task_type": "kb_rebuild",
  "trigger_type": "ai_summarize",
  "trigger_id": null,
  "status": "pending",
  "retry_count": 0,
  "error_message": null,
  "completed_at": null,
  "created_at": "2026-08-05T12:10:00",
  "updated_at": "2026-08-05T12:10:00"
}
```

列表默认不返回 `source_material_ids` 和 `input_hash`。

### 12.2 详情

详情增加：

- `source_material_ids`
- `input_hash`

失败任务返回受控的 `error_message`，不得包含密钥、完整提示词、素材全文或向量服务原始响应。

### 12.3 非终态去重

任务创建服务按以下条件查找已有非终态任务：

```text
project_id
brand_id
task_type
trigger_type
input_hash
status IN (pending, rebuilding, vectorizing)
is_deleted = false
```

完全相同时：异步创建路径返回已有任务；AI 归纳同步路径按 §8.4 认领（未超时 → `40943`，超时 → 回收执行）。输入不同时允许再创建任务。第一版不做全库唯一索引互斥；同步路径以行锁 + stale 秒数防双跑。

## 13. 事务与一致性

### 13.1 事务内完成

- 素材创建记录和 OSS confirm_batch 成功提交。
- 素材 OSS 删除成功、素材进入 `deleting` 与删除任务创建。
- 人工知识版本、当前指针、锁定状态和 `kb_manual` 任务创建（整份 md 逐项保存一次 commit）。
- 竞品字段、派生正文、哈希和任务创建。
- 图片批量创建：同一事务 flush 全部行后一次 `confirm_batch`，整批提交或整批回滚（见 §9.2）。
- 图片 OSS `delete-batch` 受理成功与图片软删除（含竞品整体删除联动删图；关联图 >50 时拒绝）。
- 图片批量删除的 OSS `delete-batch` 成功与全有或全无软删除（`image_ids` ≤50）。

### 13.2 事务外执行

- 文件读取和解析。
- AI 品牌知识生成。
- 向量切片、Embedding 和向量库调用。
- 任务执行重试。
- OSS 文件上传。

OSS confirm 与 OSS delete 是用户确认的特殊短事务步骤，严格受第 5.2 节限制。

### 13.3 并发

- 写操作在修改前重新查询并锁定直接业务对象。
- 知识人工编辑采用整份 Markdown 内容哈希幂等（§8.3）：内容未变化零副作用，内容变化后写覆盖，不做逐项乐观锁。
- 删除分组与创建图片必须通过数据库锁和最终占用查询避免竞态。
- 竞品信息变更与竞品整体删除串行锁定同一 `geo_competitor_kb`。
- 相同输入的非终态任务应用层去重；**AI 归纳同步路径**对任务行加锁认领：未超时非终态返回 `40943`，超时非终态由本请求回收并执行到终态（见 §8.4 / 执行器 SPEC），禁止持锁调用 LLM。
- 素材解析对素材行加锁；未超时 `parsing` 返回 `40941`，超时 `parsing` 由 `/parse` 回收重入（见 §7.4 / 执行器 SPEC）。
- 后续异步执行器发布前仍须按任务输入快照复算哈希。

## 14. 错误码

本主题错误码与监测侧共用全局 `code` 空间，**禁止复用**已占用的 `40930`（历史分析事实不可恢复）与 `42200`（对话 `contains_brand` 不一致等）。生成域新增号段：`40070`（唯一性）、`40940+`（状态/并发冲突）、`42210+`（服务层业务字段校验）、`50220+` / `50020+`（OSS 编排）。

| code | HTTP | 场景 |
| --- | --- | --- |
| `40101` | 401 | 租户上下文无效（鉴权开启但无租户）；token 缺失或无效走全局 `code=401` |
| `40400` | 200 | 项目、目标品牌、图片品牌或业务资源不存在；跨租户同样返回该错误；资源不属于当前品牌/项目时也返回该码（不使用校验码） |
| `40012` | 200 | 项目内品牌名称重复（**复用**监测侧既有码，竞品创建/编辑与监测品牌主数据一致） |
| `40070` | 200 | 同项目图片分组名称重复 |
| `40941` | 409 | 素材当前状态不允许该操作（如非 `ready` 不可删除、`ready`/`deleting`/`deleted` 不可再解析、未超时 `parsing` 不可重入） |
| `40942` | 409 | 图片分组仍有图片占用，禁止删除 |
| `40943` | 409 | AI 归纳任务执行中（相同 `input_hash` 存在未超时非终态任务） |
| `42210` | 200 | 知识内容不能为空（去除首尾空白后） |
| `42211` | 200 | 请求中的素材 ID 列表存在重复 |
| `42212` | 200 | 竞品别名格式错误（含逗号等非法字符） |
| `42213` | 200 | 服务层不支持的素材/文件类型（Schema 枚举未覆盖时的兜底；优先走全局 `422`） |
| `50220` | 502 | OSS 业务确认失败，数据库已回滚 |
| `50020` | 500 | OSS 已确认但数据库提交失败，需要运维对账 |
| `50221` | 502 | OSS 对象删除失败，数据库已回滚 |
| `50021` | 500 | OSS 对象已删除但数据库提交失败，需要运维对账 |
| `50340` | 503 | 生成域 LLM 未配置（`GEO_GENERATE_LLM_*` 缺失） |
| `50341` | 503 | LLM 调用失败、输出不可解析为字符串数组、或规范化后别名为空 |

Pydantic / FastAPI 结构与类型校验仍使用全局 `code=422`（HTTP 200），包括非法绝对 URL、枚举取值、长度与必填字段。URL 与 `material_type` 等能由 Schema 表达的规则不得再抛 `4221x`。

业务错误通过 `BusinessException` 抛出；上表未另行标明时默认 HTTP 200。冲突类 `4094x` 使用 HTTP 409；OSS 编排失败使用 HTTP 502/500。不得使用监测侧已占用的 `42200` / `40930` 表达本主题业务语义。

非终态任务去重（§12.3）在**异步创建路径**上输入完全相同时返回已有任务，不抛冲突码。AI 归纳同步路径例外：未超时非终态返回 `40943`，超时非终态回收执行（§8.4）。品牌类型与操作不匹配（如对竞品品牌调用目标品牌知识接口）按资源不可用处理，返回 `40400`。

## 15. 代码结构

```text
backend/app/geo_generate/
├── api/
│   ├── __init__.py
│   ├── materials.py
│   ├── knowledge.py
│   ├── image_groups.py
│   ├── images.py
│   ├── links.py
│   ├── competitors.py
│   └── kb_tasks.py
├── schemas/
│   ├── __init__.py
│   ├── common.py
│   ├── materials.py
│   ├── knowledge.py
│   ├── assets.py
│   ├── competitors.py
│   └── tasks.py
├── services/
│   ├── __init__.py
│   ├── scope.py
│   ├── oss_confirmation.py
│   ├── task_inputs.py
│   ├── materials.py
│   ├── knowledge.py
│   ├── assets.py
│   ├── competitors.py
│   └── kb_tasks.py
├── repositories/
└── models.py
```

职责：

- Router：HTTP 参数、Schema 转换和统一响应。
- Schema：输入、输出、枚举和长度校验。
- Service：事务、归属、状态机、OSS 确认和任务编排。
- Repository：SQL 查询和简单持久化，不调用 OSS，不创建跨表业务流程。

## 16. 安全和可观测性

- 所有正文、哈希、OSS ID 和任务必须按租户、项目、品牌隔离。
- 素材列表不返回全文，详情才返回。
- 日志不得记录 `parsed_content`、知识正文、Authorization、OSS Token 或完整外部错误响应。
- OSS 确认、OSS 删除、任务创建、删除受理记录 `request_id`、资源 ID、任务 ID 和受控结果。
- API 成功只表示数据库操作和本接口承诺的外部确认成功；异步任务是否成功以任务状态为准。

## 17. 测试与验收

### 17.1 API 契约

- `/api/geo-generate` 路由受鉴权保护。
- 响应和分页符合统一格式。
- OpenAPI 中请求、响应和枚举可见。
- 目标品牌接口只需 `project_id`，响应返回解析后的 `brand_id`。

### 17.2 OSS

- 前端上传后的单个 `oss_id` 可以创建素材；图片经 `fileList` 一次创建。
- 素材 / Logo / 图片 `confirm_batch` 使用 flush 后的业务记录 ID（生成域统一编排，禁止单对象 `confirm`）。
- 确认失败时数据库不存在对应记录（图片为整批无残留）。
- 确认成功后才提交记录。
- 模拟“确认成功、commit 失败”时返回 `50020` 并记录对账字段。
- OSS 删除走真实 `delete-batch`（≤50）；创建接口不接收二进制文件。

### 17.3 素材和知识

- 素材解析成功不创建知识任务。
- 素材创建不受后端文件大小限制，仅校验非负。
- AI 归纳任务只保存用户勾选的 ready 素材。
- 素材删除任务排除待删除素材。
- 素材删除前调用 OSS 删除，OSS 删除失败时素材保持 `ready` 且不创建删除任务。
- 删除受理不宣告删除完成。
- 知识项首次查询幂等初始化模板，不重复插入。
- GET 返回整份 Markdown（含分组标题与空项占位），可直接回传编辑。
- PUT 提交整份 md 后按知识项拆分保存：缺块保留原内容、多余块忽略、空正文清空、内容未变化幂等跳过。
- 人工编辑生成新版本并锁定知识项；相同 md 重复提交不重复创建版本与任务。
- 空正文清空知识项后 `status=empty`、指针释放，历史版本保留。
- AI 归纳同步执行：短事务认领/创建任务并置 `rebuilding` 后调用一次 LLM；成功全量覆盖写 `ai` 版本并切换指针、任务置 `success`；失败任务置 `failed` 且不改动知识项；未超时非终态返回 `40943`；超时非终态可回收执行。
- 素材解析：未超时 `parsing` 返回 `40941`；超时 `parsing` 可由 `/parse` 回收重入。

### 17.4 图片、链接和竞品

- 分组有图片时拒绝删除。
- 图片创建必传有效 `brand_id`；目标品牌图片 `group_id` 可选，竞品图片 `group_id` 恒为空。
- 图片批量创建一次 `confirm_batch` 整批原子，成功仅返回 `items`，失败整请求错误且无残留行。
- 图片批量删除 `image_ids` `1..50`，全有或全无；OSS `delete-batch` 失败时整批保持未删除；删除须校验图片属于 `brand_id` 与项目。
- 链接不创建任何任务。
- 竞品和竞品信息变化刷新确定性正文并创建 pending 任务；竞品图片增删不刷新正文、不创建任务。
- 删除竞品信息不删除监测侧品牌；关联活动图片 >50 时删除前返回 `422`。

### 17.5 租户和失败

- 跨租户读取、编辑和删除均失败。
- OSS、AI、向量服务在测试中全部使用显式 fake/mock，不连接真实服务。
- 不存在模拟成功、规则兜底知识或静默降级。

## 18. 后续实现边界

以下能力保留稳定接口，但不在本 API 主题中实现：

1. PDF / `doc`（Word 97）解析器（txt/markdown/docx 规格已确认）。
2. 生成文章工作台等产品侧调用 `KnowledgeBaseClient.search` 做 RAG（Client 契约与 HTTP 映射已落地，见 [`../2026-08-06-向量服务接入/SPEC.md`](../2026-08-06-向量服务接入/SPEC.md)）。
3. 任务阶段自动重试和最终失败处理（**本版确认暂缓**）：当前行为为单次执行 → `success` / `failed`；`retry_count` 保留且本版恒为 `0`，不在同请求内循环重试。

素材解析、AI 归纳、素材/竞品向量化与素材删除向量清理已落地（见执行器 SPEC、向量 SPEC 与删除联动 SPEC）；品牌知识正文（AI 归纳与人工编辑产物）不写入向量知识库。

后续实现必须复用本文的任务、输入哈希和查询契约，不得新建平行任务表或返回模拟结果。
