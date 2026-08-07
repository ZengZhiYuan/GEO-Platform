# 素材解析与 AI 归纳执行器 · 规格说明书

## 1. 背景与目标

品牌知识库第一版 API（`2026-08-05-品牌知识库API设计/SPEC.md`）定义了素材创建/列表/详情/删除与 AI 归纳受理，但执行链路缺失：

- 素材创建后停留在 `pending`，没有任何执行器将素材推进到 `ready`（无解析全文、无 `content_hash`、无 `parsed_at`）。
- `POST /ai-summaries` 只创建 `pending` 的 `kb_rebuild` 任务，从不执行，知识项永远不会被 AI 填充。

本规格收敛执行器缺口，与主 SPEC 同步交付：

1. **素材解析执行器**：按 `material_type` 选择解析器（txt / markdown / docx），产出解析全文并落库；`pending / parse_failed -> parsing -> ready / parse_failed`。
2. **AI 归纳执行**：`POST /ai-summaries` 同步执行一次 LLM 调用，生成整套品牌知识并写 `origin_type=ai` 版本、切换知识项指针；任务 `pending -> rebuilding -> success / failed`。
3. **生成域自有 LLM 封装**（不依赖 `geo_monitoring.agents.llm`）与 `prompts.py` 提示词管理。

暂缓（主 SPEC §18 保留）：素材向量化执行器、PDF / `doc` 解析器。**本版明确不做**任务阶段自动重试：LLM / 解析失败不在同请求内循环重试，单次失败即终态。

> **2026-08-06 更新**：解析字节由前端经 `POST /parse` 以 `multipart/form-data` 字段 `file` 提交，不再从 OSS 下载；`/parse-retry` 已删除，失败重试与首次解析同一接口。详见 [`../2026-08-06-素材上传与解析解耦/SPEC.md`](../2026-08-06-素材上传与解析解耦/SPEC.md)。

## 2. 范围

### 2.1 包含

- 解析器抽象层：`FileParser` 接口 + 工厂（按 `material_type` 选择）。
- 三个具体解析器：TXT（UTF-8 文本）、Markdown（文本提取）、Word（`docx`，python-docx 段落 + 表格）。
- `POST /projects/{project_id}/brand-kb/materials/{material_id}/parse`：同步受理解析；请求体 `multipart/form-data`，字段 `file` 携带待解析文件字节。
- `POST /projects/{project_id}/brand-kb/ai-summaries`：改为同步执行（校验 → 创建/复用任务 → LLM 归纳 → **全量覆盖**写版本切指针 → 任务 `success`）。
- 生成域 LLM 封装：`services/llm.py`（openai-compatible 同步 chat completion）、`services/prompts.py`（归纳提示词模板，输入含当前知识内容）。
- `python-docx`、`python-multipart` 依赖（`requirements.txt`）。

### 2.2 不包含

- 素材向量化执行器与 `material_parsed` 任务生成（主 SPEC §18，后续主题）。
- PDF / `doc`（Word 97）解析器（解析失败进入 `parse_failed`）。
- AI 归纳的候选版本/人工确认（LLM 输出直接写 `ai` 版本并切换指针）。
- 任务阶段自动重试与最终失败补偿循环（**本版明确不做**；`retry_count` 字段保留，本版恒为 `0`；LLM / 解析失败不在同请求内循环重试）。
- 后端代理上传 OSS / 文件预览下载。
- 解析时从 OSS 下载文件（含 `oss_download` 占位）。
- 调用 `geo_monitoring.agents.llm`。

## 3. 总体设计

### 3.1 素材解析链路

```text
POST /parse（pending / parse_failed / 超时 parsing）
  → FOR UPDATE 锁定素材 → 校验归属与可进入状态
  → 读取 multipart 字段 file 字节；缺 file 或空文件 → 422（不进入 parsing）
  → 素材置 parsing、清空 error_message、刷新 updated_at、提交状态
  → [事务外] 按 material_type 选择解析器（工厂）
  → [事务外] 解析全文（规范化：去 BOM、\r\n→\n、去首尾空白）
  → 成功：事务内写入 parsed_content / content_hash(sha256) / parsed_at，置 ready，提交
  → 失败（解析异常 / 空全文 / 未实现类型）：事务内置 parse_failed + error_message，提交
```

事务边界：素材置 `parsing` 先提交；读取文件与解析在事务外执行（对应主 SPEC §13.2「文件读取和解析」）；最终 `ready` / `parse_failed` 状态与解析全文在短事务内落库。

`content_hash` 取**规范化后解析全文**的 SHA-256（与主 SPEC §7.4 一致）。

**`parsing` 超时回收**（常量 `MATERIAL_PARSE_STALE_SECONDS`，默认 `300`，配置项 `GEO_GENERATE_MATERIAL_PARSE_STALE_SECONDS`）：

- 判定时钟：进入 / 重新认领 `parsing` 时刷新的 `updated_at`（`BaseModel.updated_at`）。
- `status=parsing` 且 `now - updated_at < MATERIAL_PARSE_STALE_SECONDS`：视为解析进行中，返回 `409`（`40941`），不打断进行中的请求。
- `status=parsing` 且已超时：允许 `/parse` **回收重入**（再次置 `parsing`、清空 `error_message`、刷新 `updated_at` 后走同一解析链路），用于进程崩溃或中断后的自愈。
- `parse_failed` 与超时 `parsing` 的重试均走 `/parse`（再次提交 `file`）。

- 不创建 `geo_brand_kb_task`。
- 解析异常、空全文统一视为解析失败，不允许产生 `ready` 且空全文的素材。
- 解析成功不触发 AI 归纳、不触发向量化。

### 3.2 AI 归纳链路

```text
POST /ai-summaries（勾选 ready 素材）
  → 校验（去重 / 归属 / status=ready）
  → 短事务：按 input_hash 查找任务 → 认领/创建并置 rebuilding（见下方复用规则）→ 提交
  → [事务外] 组装输入：模板渲染的当前知识整份 md（含既有内容，标题结构见 knowledge_template.py）
      + 所选素材解析全文
  → [事务外] 生成域 LLM 一次调用（services/llm.py + prompts.py）
  → [事务外] 解析 LLM 输出（整份 md，复用 knowledge_md.parse_knowledge_markdown）
  → 成功：事务内全量覆盖——每个模板知识项按 LLM 输出写 origin_type=ai 版本并切换指针
      （含 update_mode=manual_locked 的人工编辑项，覆盖后 update_mode 置回 auto）；
      空内容项清空置 empty（历史版本保留）；内容未变化跳过；任务置 success + completed_at，提交
  → LLM 失败 / 输出不可解析：事务内任务置 failed + error_message，不改动知识项，提交
```

事务边界：任务创建/认领与置 `rebuilding` 先提交（**不得**在持有行锁的事务内调用 LLM）；输入组装、LLM 调用与输出解析在事务外执行（对应主 SPEC §13.2「AI 品牌知识生成」）；知识版本写入、指针切换与任务终态在同一短事务内落库。

全量覆盖语义（用户确认）：AI 归纳是自动流程接管整套品牌知识，不对人工编辑项做跳过保护；归纳覆盖人工内容后知识项 `update_mode` 统一置回 `auto`。主 SPEC §2.2 的「知识项恢复为 `auto`」不提供单独手动接口，仅由 AI 归纳覆盖自然达成。

任务复用、并发与重试（明确语义；与主 SPEC §8.4 / §13.3 对齐）：

同步接口必须返回终态 `success` / `failed`，因此**禁止**「命中非终态后直接返回、跳过执行」——否则崩溃留存的 `rebuilding` / 旧 `pending` 会永久卡住，且响应会出现非契约状态。

认领规则（短事务内对任务行 `SELECT … FOR UPDATE`）：

1. 命中**终态**（`success` / `failed`）：直接返回该任务，不新建、不执行 LLM。
2. 命中**非终态**且**未超时**（`now - updated_at < AI_SUMMARY_STALE_SECONDS`）：其他请求正在执行，返回 `409`（`40943`），不双跑 LLM。
3. 命中**非终态**且**已超时**：本请求**回收认领**——复用该任务、置/保持 `rebuilding`、刷新 `updated_at`，提交后同步执行到终态（不新建任务、不递增 `retry_count`）。
4. 未命中：创建任务并置 `rebuilding`（逻辑上经历 `pending`，同事务直接落 `rebuilding`，`pending` 可不落库观察），提交后同步执行到终态。

超时常量 `AI_SUMMARY_STALE_SECONDS` 默认 `300`，配置项 `GEO_GENERATE_AI_SUMMARY_STALE_SECONDS`；**必须**大于 `GEO_GENERATE_LLM_TIMEOUT_SECONDS`（默认建议 LLM 超时 ≤120s），避免正常执行中被误回收导致双跑。

重试路径：`failed` 且 `input_hash` 不变时再次调用返回原 `failed` 任务（不重复执行）；用户调整勾选素材或素材重解析导致 `content_hash` / `input_hash` 变化后，以新 `input_hash` 创建新任务。

### 3.3 解析器抽象

```python
class FileParser(Protocol):
    def parse(self, *, content: bytes, file_name: str | None = None) -> str: ...

def parse_material_content(*, material_type: str, content: bytes, file_name: str | None = None) -> str:
    """工厂：按 material_type 选择解析器；未实现类型抛 UnsupportedMaterialTypeError。"""
```

- `txt` → 解码 UTF-8（含 BOM）。
- `markdown` → 文本提取：保留标题与正文层级，剥离 Markdown 标记符号，代码块保留原样。
- `docx` → python-docx 读取段落与表格单元格文本，段间空行分隔。

### 3.4 LLM 封装（生成域自有）

```python
class GenerateLlmError(Exception): ...

class GenerateLlm:
    def __init__(self, *, base_url: str, api_key: str, model: str, timeout_seconds: float) -> None: ...
    def generate_text(self, *, system_prompt: str, user_prompt: str) -> str: ...
```

- 使用 OpenAI SDK 同步 `chat.completions.create`（openai-compatible），不依赖 `geo_monitoring.agents.llm`。
- 配置独立于监测域：`GEO_GENERATE_LLM_BASE_URL` / `GEO_GENERATE_LLM_API_KEY` / `GEO_GENERATE_LLM_MODEL`，未配置时抛未配置错误。
- 测试使用显式 fake（依赖注入），不连接真实服务。

### 3.5 提示词管理

`services/prompts.py` 集中管理：

- `AI_SUMMARIZE_SYSTEM_PROMPT`：角色与输出规则（严格按固定模板标题输出整份 md、只输出 md 正文、不编造）。
- `build_ai_summarize_user_prompt(*, template_md: str, material_texts: list[str])`：拼接知识模板整份 md（含当前既有内容）与所选素材解析全文，限定输入长度。提示词明确要求：在既有知识基础上结合素材更新内容，人工编辑内容允许被覆盖（全量覆盖语义）。

归纳输入口径（用户确认）：LLM 输入 = 固定模板标题结构（含当前知识内容）+ 所选素材解析全文。

## 4. 接口契约

### 4.1 素材解析

`POST /projects/{project_id}/brand-kb/materials/{material_id}/parse`

请求：`Content-Type: multipart/form-data`，字段 `file`（必填，非空文件字节）。

- 缺 `file` 或空文件：全局 `422`（HTTP 200），**不**进入 `parsing`。
- 弱校验：不强制与创建时 `file_size_bytes` / 文件名一致；解析器按素材记录 `material_type` 选择。

允许进入：

```text
pending -> parsing
parse_failed -> parsing
parsing（已超时）-> parsing   # 超时回收，见 §3.1
```

`parsing` 未超时、或 `ready` / `deleting` / `deleted` / `deletion_failed`：返回 `409`（`40941`）。

响应 `data` 使用 `MaterialDetail`（含 `parsed_content` / `content_hash` / `parsed_at`）。

失败重试：再次调用本接口并重新提交 `file`（含 `parse_failed` 与超时 `parsing` 回收）。

### 4.2 AI 归纳

`POST /projects/{project_id}/brand-kb/ai-summaries`

请求与校验规则沿用主 SPEC §8.4；执行行为见本文 §3.2。响应沿用统一结构（`code` / `message` / `data`，见主 SPEC §4.3）：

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

成功受理并执行到终态时：`status` 为 `success` / `failed`，`accepted` 为 `true`。
命中未超时非终态（执行中）时：HTTP `409`、`code=40943`，不返回上述 `data` 成功体。
命中终态直接返回时：`status` 为该终态，`accepted` 为 `true`（表示受理查得既有结果，未必再次执行 LLM）。

## 5. 状态与幂等

- 素材：`pending / parse_failed / 超时 parsing -> parsing -> ready / parse_failed`；未超时 `parsing` 与 `ready` / `deleting` / `deleted` / `deletion_failed` 不允许再解析（`40941`）。
- 任务：终态按 `input_hash` 直接返回；未超时非终态 → `40943`；超时非终态 → 回收并同步执行到终态（见 §3.2）。
- LLM 失败不改动任何知识项（任务 `failed`）；同 `input_hash` 的 `failed` 不原地重跑；变更 `input_hash` 后创建新任务。

## 6. 依赖与配置

- `python-docx`、`python-multipart`：新增至 `backend/requirements.txt`（生产运行期依赖）。
- 配置（`backend/app/core/config.py`）：
  - `GEO_GENERATE_LLM_BASE_URL` / `GEO_GENERATE_LLM_API_KEY` / `GEO_GENERATE_LLM_MODEL` / `GEO_GENERATE_LLM_TIMEOUT_SECONDS`
  - `GEO_GENERATE_MATERIAL_PARSE_STALE_SECONDS`（默认 `300`）
  - `GEO_GENERATE_AI_SUMMARY_STALE_SECONDS`（默认 `300`，且必须 `> GEO_GENERATE_LLM_TIMEOUT_SECONDS`）
  - `APP_ENV=prod` 下 LLM base_url / key / model 显式配置校验；两档 stale 秒数须为正整数。
- 测试：Fake LLM 注入（依赖覆盖），不连接真实服务。

## 7. 测试要求

- 解析器纯函数单测：txt（含 BOM / CRLF / 空文件）、markdown（标题层级 / 列表 / 代码块）、docx（段落 + 表格）、未实现类型抛错。
- 解析链路：`pending + file -> ready`、`parse_failed + file -> ready`（重试走 `/parse`）、`ready` 拒绝重复解析、未超时 `parsing` → `40941`、超时 `parsing` + file → `/parse` 回收成功、缺 `file` / 空文件 → `422` 且不进入 `parsing`。
- AI 归纳：成功写 `ai` 版本并切指针（含覆盖 `manual_locked` 项，`update_mode` 置回 `auto`）、空项清空、LLM 失败任务 `failed` 且知识不动、超时非终态回收并执行到终态、未超时非终态 → `40943`、命中终态直接返回、素材非 `ready` 拒绝。
- 现有回归：`backend/tests/geo_generate` 全量。

## 8. 关联文档

- 主契约：`../2026-08-05-品牌知识库API设计/SPEC.md`（§7.4 / §8.4 / §18）
- 上传与解析解耦：`../2026-08-06-素材上传与解析解耦/SPEC.md`
- 页面功能：`../目标品牌素材与知识库管理/品牌知识库页面功能说明.md`
- 实体与数据访问：`../2026-08-05-品牌知识库实体与数据访问层/SPEC.md`
- 变更记录：`../../FEATURE_CHANGES.md`
