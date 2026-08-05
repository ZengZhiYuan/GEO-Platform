# 素材解析与 AI 归纳执行器 Implementation Plan

**契约真源:** [`SPEC.md`](./SPEC.md)

**Goal:** 交付素材解析执行器（txt/markdown/docx 解析器抽象 + `POST /parse` 同步受理 + `parse-retry` 复用）与 AI 归纳执行（`POST /ai-summaries` 同步调用生成域 LLM 并**全量覆盖**写知识版本、`update_mode` 置回 `auto`），使素材可到达 `ready`、知识库可被 AI 填充。归纳输入含当前知识内容（用户确认：G1 全量覆盖、G2 输入含既有内容）。

**Architecture:** 生成域 `geo_generate` 内新增 `services/parsers.py`（解析器抽象 + 工厂）、`services/oss_download.py`（下载 TODO 占位）、`services/llm.py`（自有 LLM 封装）、`services/prompts.py`（提示词）；`services/materials.py` 增加解析服务函数；`services/knowledge.py` 将 AI 归纳从「创建 pending 任务」改为「同步执行」；API 层增加 `POST /parse` 并让 `ai-summaries` 复用同步执行；`app/core/config.py` 增加生成域 LLM 配置（prod 显式校验）；`requirements.txt` 增加 `python-docx`。

**Tech Stack:** Python 3、FastAPI、Pydantic v2、SQLAlchemy 2.0、OpenAI SDK（openai-compatible）、python-docx、pytest、`backend/.venv`。

## Global Constraints

- 后端命令必须使用 `backend/.venv/bin/python`（Windows 等价路径 `backend\.venv\Scripts\python.exe`）。
- Red-Green TDD：先写失败测试，再最小实现；测试默认 SQLite + fake OSS + fake LLM。
- 不依赖 `geo_monitoring.agents.llm`；不修改监测域模块（`geo_monitoring ↛ geo_generate` 反向禁止）。
- 不修改前端；不改 `geo_brand_kb_task` 表结构与数据库设计（无迁移）。
- 解析/归纳不创建 `material_parsed` 素材向量化任务（延后）；不创建模拟成功结果。
- 敏感信息（LLM key）不入库、不入日志、不入文档示例，仅走配置。
- 完成前运行与改动匹配的 pytest；文档改动同步 `FEATURE_CHANGES.md` 与局部目录检查。

## File Structure

| 路径 | 职责 |
| --- | --- |
| `backend/app/geo_generate/services/parsers.py` | `FileParser` 协议、TXT/Markdown/Docx 解析器、`parse_material_content` 工厂、异常类型 |
| `backend/app/geo_generate/services/oss_download.py` | `download_material_bytes(oss_id) -> bytes` TODO 占位（抛 `UnsupportedMaterialSourceError`） |
| `backend/app/geo_generate/services/llm.py` | `GenerateLlm`（openai-compatible 同步）、`GenerateLlmError` / `GenerateLlmNotConfiguredError` |
| `backend/app/geo_generate/services/prompts.py` | `AI_SUMMARIZE_SYSTEM_PROMPT`、`build_ai_summarize_user_prompt` |
| `backend/app/geo_generate/services/materials.py` | `parse_material` 服务函数（状态机 + 下载 + 解析 + 落库）、`retry_parse` 复用 |
| `backend/app/geo_generate/services/knowledge.py` | `create_ai_summary_task` 改为同步执行 `execute_ai_summary`（LLM + 写版本切指针 + 任务终态） |
| `backend/app/geo_generate/api/materials.py` | `POST .../parse` 路由；`parse-retry` 复用解析链路 |
| `backend/app/geo_generate/api/knowledge.py` | `POST ai-summaries` 依赖注入生成域 LLM，返回终态任务 |
| `backend/app/geo_generate/schemas/knowledge.py` | ai-summaries 响应 `status` 由 `pending` 改为 `success` / `failed`（终态任务） |
| `backend/app/core/config.py` | 生成域 LLM 配置项 + prod 校验 |
| `backend/requirements.txt` | 增加 `python-docx` |
| `backend/tests/geo_generate/test_parsers.py` | 解析器纯函数单测 |
| `backend/tests/geo_generate/test_material_parse_api.py` | 素材解析链路 API 测试 |
| `backend/tests/geo_generate/test_ai_summary_api.py` | AI 归纳同步执行测试 |
| `docs/geo-generate/2026-08-05-素材解析与AI归纳执行器/` | 本目录 `SPEC.md` / `PLAN.md` |
| `docs/geo-generate/FEATURE_CHANGES.md` | 功能变更记录 |

## Tasks

- [ ] **T1 文档先行**：本目录 `SPEC.md` / `PLAN.md` 已创建并确认；主 SPEC（`2026-08-05-品牌知识库API设计/SPEC.md`）已同步 §2/§3/§7/§8/§17/§18 与顶部更新记录（执行器措辞统一为「规格确认、代码待实施」，`40941` 描述补充 parse 场景）；本 SPEC 已补齐事务边界（§3.1/§3.2，对齐主 SPEC §13.2）、任务复用与重试语义（§3.2）、`content_hash` 口径与 OSS 下载依赖声明（§2.2）；`FEATURE_CHANGES.md` 交付时补充变更条目。

- [ ] **T2 依赖与配置**
  - `requirements.txt` 增加 `python-docx`，安装到 `backend/.venv`。
  - `app/core/config.py` 增加 `GEO_GENERATE_LLM_BASE_URL` / `GEO_GENERATE_LLM_API_KEY` / `GEO_GENERATE_LLM_MODEL` / `GEO_GENERATE_LLM_TIMEOUT_SECONDS`；`APP_ENV=prod` 时 base_url/key/model 必填。
  - 验证：`backend/.venv/bin/python -c "import docx"`；`get_settings()` 加载配置。

- [ ] **T3 解析器抽象层（Red-Green）**
  - 测试先行（`tests/geo_generate/test_parsers.py`）：txt（BOM/CRLF/空文件）、markdown（标题/列表/代码块）、docx（段落+表格）、未实现类型抛错。
  - 实现 `services/parsers.py`：`parse_material_content` 工厂 + 三个解析器 + 规范化（去 BOM、`\r\n`/`\r`→`\n`、去首尾空白）。
  - 验证：解析器单测通过。

- [ ] **T4 OSS 下载占位（Red-Green）**
  - 实现 `services/oss_download.py::download_material_bytes(oss_id) -> bytes`，抛 `UnsupportedMaterialSourceError`（注释说明待 AI 中台下载端点）。
  - 测试：调用抛 `UnsupportedMaterialSourceError`。

- [ ] **T5 素材解析链路（Red-Green）**
  - 测试先行（`tests/geo_generate/test_material_parse_api.py`）：`pending -> parse -> ready`（含全文/哈希/parsed_at）、`parse_failed -> parse-retry -> ready`、`ready` 拒绝再解析（40941）、下载不可用 → `parse_failed`（留 error_message）、空全文 → `parse_failed`、非当前品牌素材 404。
  - 实现 `services/materials.py::parse_material`：状态机 + `download_material_bytes` 注入 + 工厂解析 + 落库；`retry_parse` 复用同一执行函数；`api/materials.py` 增加 `POST .../parse`。
  - 验证：素材解析测试 + 既有 `test_material_api.py` 回归。

- [ ] **T6 生成域 LLM 封装与提示词（Red-Green）**
  - 实现 `services/llm.py::GenerateLlm`（openai-compatible 同步 `chat.completions.create`，返回文本；未配置/调用失败分别抛错）。
  - 实现 `services/prompts.py`：系统提示词（严格按模板输出、不编造）+ `build_ai_summarize_user_prompt`（模板 md + 素材全文，长度裁剪）。
  - 测试：fake transport 断言请求（system/user/model）、未配置抛错。

- [ ] **T7 AI 归纳同步执行（Red-Green）**
  - 测试先行（`tests/geo_generate/test_ai_summary_api.py`）：成功 → 写 `origin_type=ai` 版本 + 切指针 + 任务 `success`；**覆盖 `manual_locked` 项并置回 `auto`**；空项清空置 `empty`；LLM 失败 → 任务 `failed` 且知识项不动；非终态任务复用**并同步执行到终态**（非跳过）；命中终态任务返回原任务；素材非 `ready` 拒绝；响应 `status` 为 `success/failed`。
  - 实现 `services/knowledge.py`：`execute_ai_summary`（创建/复用任务 → `rebuilding` → 组装输入（**当前知识整份 md + 素材全文**）→ LLM → `parse_knowledge_markdown` → 写 ai 版本/切指针/清空，**全量覆盖不跳过 `manual_locked`** → `success`；失败 `failed` 不落知识；终态任务复用返回原任务）；`api/knowledge.py` 依赖注入 `GenerateLlm`。
  - 验证：AI 归纳测试 + 既有 `test_kb_task_api.py` / `test_knowledge_api.py` 回归（旧「创建 pending 任务」断言同步更新）。

- [ ] **T8 文档与验收**
  - `FEATURE_CHANGES.md` 新增变更条目（摘要/影响范围/验证方式）。
  - 局部目录检查：新目录 `SPEC.md`/`PLAN.md` 齐全、主 SPEC 引用有效。
  - 全量验证：`backend/.venv/bin/python -m pytest -q backend/tests/geo_generate`；`git diff --check`；`git status` 无无关改动。

## Verification

- 解析器：txt/markdown/docx 单测；未实现类型 `doc`/`pdf` 走 `parse_failed` 链路测试。
- 解析链路：`pending -> ready`、`parse_failed -> parse-retry -> ready`、`ready` 拒绝、下载占位失败路径。
- AI 归纳：成功落版本切指针、失败任务 `failed` 知识不动、任务复用、租户/归属校验。
- 回归：`backend/.venv/bin/python -m pytest -q backend/tests/geo_generate`。
- 文档：`git diff --check`；局部目录检查；`FEATURE_CHANGES.md` 同步。
