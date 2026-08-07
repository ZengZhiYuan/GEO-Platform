# 素材上传与解析解耦 · 规格说明书

> 日期：2026-08-06  
> 状态：已确认（头脑风暴收敛）  
> API 前缀：`/api/geo-generate`

关联文档：

- [`../2026-08-05-品牌知识库API设计/SPEC.md`](../2026-08-05-品牌知识库API设计/SPEC.md) §7（素材 API；本规格修正 §7.1 措辞与 §7.4 字节来源，删除 §7.5）
- [`../2026-08-05-素材解析与AI归纳执行器/SPEC.md`](../2026-08-05-素材解析与AI归纳执行器/SPEC.md)（解析状态机与解析器；本规格将「OSS 下载」替换为「请求体 multipart 文件」）
- [`../../2026-08-05-生成域OSS确认与删除/SPEC.md`](../../2026-08-05-生成域OSS确认与删除/SPEC.md)（创建素材仍走 OSS confirm）
- [`../目标品牌素材与知识库管理/品牌知识库页面功能说明.md`](../目标品牌素材与知识库管理/品牌知识库页面功能说明.md)
- [`../../FEATURE_CHANGES.md`](../../FEATURE_CHANGES.md)

## 1. 背景与目标

当前链路已将「创建素材」与「解析」拆成两个接口，但解析执行器依赖 `download_material_bytes(oss_id)`，而 AI 中台下载端点未就绪，真实 `/parse` 无法到达 `ready`。同时存在语义重叠的 `/parse-retry`。

产品确认：

1. **上传与解析解耦**：客户端直传 OSS → 后端创建素材（confirm + `pending`）→ 前端再调解析接口。
2. **解析字节由前端提供**：`/parse` 使用 `multipart/form-data` 接收文件，**不再**从 OSS 下载。
3. **失败重试与首次解析同一接口**：删除 `/parse-retry`。

本规格收敛上述契约变更，并裁定创建接口**无需改字段/行为**。

## 2. 范围

### 2.1 包含

- 明确前端调用顺序：OSS 直传 → `POST .../materials` → `POST .../materials/{id}/parse`（带 `file`）。
- 确认创建素材接口保持现状（字段、OSS confirm、`pending`、不自动解析）。
- 改造 `POST .../parse`：`multipart/form-data` 字段 `file`；事务外用请求字节解析。
- 合并重试：删除 `POST .../parse-retry`；`parse_failed` 与超时 `parsing` 均走 `/parse`。
- 移除解析路径对 `oss_download` / AI 中台下载端点的依赖。
- 同步回写执行器 SPEC、主 SPEC、联调 API 文档 / OpenAPI、`FEATURE_CHANGES.md`。
- 后端实现与测试按本契约调整（见后续 `PLAN.md`）。

### 2.2 不包含

- 后端代理上传文件到 OSS。
- 解析时从 OSS 下载文件（含保留双路径兼容）。
- 创建成功后由后端自动触发解析。
- 解析成功后自动 AI 归纳或创建 `material_parsed` 向量化任务。
- 后端文件大小硬上限；与创建时 `file_size_bytes` / 文件名 / 扩展名的强一致校验。
- 新增 `pdf` / `doc` 解析器（未实现类型仍落 `parse_failed`）。
- 前端页面实现（仅约定调用顺序与接口形态）。
- 数据库表结构变更 / migration。

## 3. 决策记录（产品确认）

| 决策 | 结论 |
| --- | --- |
| 上传形态 | 客户端直传 OSS；后端仅「创建素材」+ confirm（方案 A） |
| 创建接口 | **不改**字段与行为；仅文档澄清「不自动解析」 |
| 解析字节来源 | 前端在 `/parse` 提交二进制，不用 OSS 下载 |
| 传文件方式 | `multipart/form-data`，字段名 `file`（方案 A） |
| 元数据校验 | 弱校验：仅要求非空文件；解析器按素材 `material_type`；不强制 `file_size_bytes` 相等（方案 B） |
| 重试接口 | 删除 `/parse-retry`，统一 `/parse`（方案 A） |
| 总体方案 | 改现有 `/parse` 入参并收口契约（方案 1） |

## 4. 端到端流程

```text
1. 前端直传文件到 AI 中台 OSS → 获得 oss_id
2. POST /projects/{project_id}/brand-kb/materials
     { name, material_type, file_size_bytes, oss_id, source_url? }
     → OSS confirm → 素材 status=pending → 返回 MaterialDetail（含 id）
3. POST /projects/{project_id}/brand-kb/materials/{material_id}/parse
     Content-Type: multipart/form-data
     file=<与上传时同一份本地文件>
     → pending|parse_failed|超时 parsing → parsing → ready|parse_failed
4. （可选，另接口）勾选 ready 素材 → POST .../ai-summaries
```

约束：

- 步骤 2 **不得**触发步骤 3。
- 步骤 3 **不得**触发 AI 归纳或向量化任务。
- 失败重试：再次调用步骤 3，并再次提交 `file`。

## 5. 创建素材（上传侧）— 不改契约

`POST /projects/{project_id}/brand-kb/materials`

| 项 | 规格 |
| --- | --- |
| 请求 | JSON：`name`、`material_type`、`file_size_bytes`、`oss_id`、`source_url?`（规则同主 SPEC §7.1） |
| 处理 | 校验项目/目标品牌 → 建 `pending` → OSS confirm → commit |
| 解析 | **不解析、不派发解析、不调用 LLM** |
| 响应 | `MaterialDetail`（`status=pending`） |

文档修正（主 SPEC §7.1）：删除易误解的「事务提交后才允许派发解析」；改为「本接口不触发解析；前端创建成功后另行调用 `/parse` 并提交文件二进制」。

## 6. 素材解析（解析侧）

### 6.1 接口

| 项目 | 说明 |
| --- | --- |
| 方法 / 路径 | `POST /projects/{project_id}/brand-kb/materials/{material_id}/parse` |
| Content-Type | `multipart/form-data` |
| 表单字段 | `file`（必填）：文件本体 |
| 响应 `data` | `MaterialDetail`（含 `parsed_content` / `content_hash` / `parsed_at`） |

### 6.2 请求校验（进入状态机前）

| 条件 | 结果 |
| --- | --- |
| 缺少 `file` 或文件大小为 0 字节 | 全局 `code=422`，**不**将素材置为 `parsing` |
| 素材不存在或不属于当前项目目标品牌 | `40400` |
| 状态不允许（见 §6.3） | `40941` |

弱校验：

- 不校验 `len(file)` 与创建时 `file_size_bytes` 是否相等。
- 不校验上传文件名 / `Content-Type` 与 `material_type` 是否匹配。
- 解析器选择**仅**依据素材记录的 `material_type`。
- `file` 的原始文件名仅可作为解析器可选提示（如 docx），**不**写回素材 `name`。

### 6.3 状态门禁

允许进入：

```text
pending      → parsing
parse_failed → parsing
parsing（已超时）→ parsing   # 超时回收；时钟为认领时刷新的 updated_at
```

拒绝（`40941`）：未超时的 `parsing`、`ready`、`deleting`、`deleted`、`deletion_failed`。

超时常量沿用 `GEO_GENERATE_MATERIAL_PARSE_STALE_SECONDS`（默认 300）。

### 6.4 执行与事务边界

```text
FOR UPDATE 锁定素材 → 门禁
  → 置 parsing、清空 error_message、刷新 updated_at、提交
  → [事务外] 读取 multipart file 字节
  → [事务外] parse_material_content(material_type, bytes, file_name?)
  → 成功：短事务写 parsed_content / content_hash(sha256) / parsed_at，置 ready
  → 失败：短事务置 parse_failed + error_message
```

- `content_hash`：规范化后解析全文的 SHA-256（与执行器 SPEC 一致）。
- 空全文、解析异常、未实现类型（`pdf`/`doc` 等）→ `parse_failed`（接口仍返回成功外壳 + 终态素材详情，与现网解析失败语义一致）。
- 认领世代校验：落库前若 `status != parsing` 或 `updated_at` 已变，返回 `40941`，不得覆写。
- 不创建 `geo_brand_kb_task`；不触发 AI 归纳；不创建 `material_parsed` 向量化任务。

### 6.5 删除的接口与模块

| 删除项 | 说明 |
| --- | --- |
| `POST .../parse-retry` | 不再提供；重试改调 `/parse` 并再次传 `file` |
| `services/oss_download.py` 作为解析依赖 | 解析路径移除；实现阶段删除模块及测试中的 download 注入（除非其它主题复用，当前无） |

### 6.6 错误码（不新增）

| code | HTTP | 说明 |
| --- | --- | --- |
| `422` | 200 | 缺文件 / 空文件等请求层校验 |
| `40400` | 200 | 素材/项目/目标品牌不可见或不存在 |
| `40941` | 409 | 素材当前状态不允许解析（含未超时 `parsing`、`ready`、删除相关状态） |

主 SPEC §14 中 `40941` 关于「非 `parse_failed` 不可重试解析」的表述改为「当前状态不可解析」。

## 7. 与既有规格的关系

| 文档 | 变更要点 |
| --- | --- |
| 执行器 SPEC | §3.1 / §4：字节来源改为 multipart `file`；删除 OSS 下载占位与「下载不可用 → parse_failed」验收前提；§4.2 `parse-retry` 整节删除；测试用例改为带文件的 `/parse` |
| 主 SPEC §7.1 | 澄清创建不触发解析 |
| 主 SPEC §7.4 | 步骤改为读请求文件；删除 download 描述 |
| 主 SPEC §7.5 | 删除「解析重试」独立接口 |
| 联调 `API接口文档.md` / OpenAPI | `/parse` 改为 multipart；移除 `parse-retry`；更新 curl 与接口计数 |
| `FEATURE_CHANGES.md` | 记录契约与行为变更 |

AI 归纳（`POST .../ai-summaries`）、解析器实现（txt/markdown/docx）、生成域 LLM 封装**不在本主题重开设计**，仍以执行器 SPEC 为准。

## 8. 测试要求（实现阶段）

- 创建后素材为 `pending`，且创建响应/副作用中无解析全文、无自动 `/parse`。
- `/parse` 带非空 `file`：`pending → ready`（txt/markdown/docx 各至少一条）。
- `/parse` 缺 `file` 或空文件 → `422`，素材仍为原状态。
- `parse_failed` 再次 `/parse` 带文件 → 可到 `ready`。
- 未超时 `parsing` → `40941`；超时 `parsing` → `/parse` 可回收。
- `ready` 再解析 → `40941`。
- 未实现类型 → `parse_failed`。
- 路由层：`/parse-retry` 不存在（404）。
- 回归：`backend/tests/geo_generate` 中素材/解析相关用例全部改为 multipart，去掉 OSS download fake 依赖。

## 9. 验收标准

1. 创建与解析两个接口职责清晰：创建只到 `pending`；解析必须带 `file`。
2. 真实环境不再因「OSS 下载不可用」而无法解析（前提是前端能提交文件字节）。
3. 仅保留一个解析入口；文档与 OpenAPI 无 `/parse-retry`。
4. 主 SPEC / 执行器 SPEC / 联调文档 / `FEATURE_CHANGES.md` 与实现一致。
