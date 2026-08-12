# geo_generate 中文运维日志补齐 · 规格说明书

## 1. 背景与目标

`backend/app/geo_generate/` 约 79 个 Python 文件中，仅少数模块有日志；可观测性高度集中在骨架分析与优化分析两条链路。文章生成流水线、品牌知识 AI 归纳/重建、素材解析与向量化、竞品写操作、抓取 Agent 等关键路径几乎静默，排障依赖落库状态与猜测。

**标杆：** `worker/actors/skeleton_analysis.py` + `services/skeleton_pipeline.py`，以及 `worker/actors/optimization_analysis.py` + `services/optimization_analysis.py`。

**目标：** 在不改变对外 API / 落库语义 / Worker 状态机的前提下，按标杆风格为 `geo_generate` 的 **services / agents**（及已有 actor 信封对齐）补齐全中文运维日志：密度适中，覆盖关键写路径与外部调用，避免读路径与正文噪声。

## 2. 范围

### 2.1 包含

- **日志契约**：统一前缀、级别、字段、中文文案、禁止项（见第 3–4 节）。
- **异步主链路补齐：**
  - 文章生成：`services/article_generation.py`；投递侧 `services/articles.py::create_generated_articles`（及投递失败路径）。
  - Actor 信封：`article_generation` / `skeleton_analysis` / `optimization_analysis` 保持现有 `[geo-generate] queue=...` 格式；若有英文残留则中文化（当前已基本中文）。
- **品牌知识写路径：**
  - `services/knowledge.py`：AI 归纳、kb_rebuild、material_deleted rebuild 的 claim / 阶段 / 终态。
  - `services/materials.py`：创建、解析进入/结果、删除受理（写操作）。
  - `services/vectorize.py`：素材/竞品向量化 claim、成功、失败（现有英文 warning 改中文）。
  - `services/knowledge_base.py`：HTTP/ingest/delete 日志中文化。
  - `services/competitors.py`：别名生成、同步关注竞品、创建/更新/删除（写操作）。
- **其它写路径 / 外部依赖：**
  - `services/profile.py`、`services/oss_confirmation.py`、`services/llm.py`：现有英文日志改中文；写失败保留 `exception`。
  - `services/assets.py`（及 images / image_groups / links / publication 等相关写入口，若存在副作用失败吞掉或外部调用）：按第 4 节写操作规则补点。
  - `agents/skeleton_agent.py`、`fetch_tool.py`、`playwright_runtime.py`：组合级/启动失败/超时等关键节点（不打每步 ReAct）。
- **骨架 / 优化已有日志：** 原则上不动；仅修正明显不一致（缺业务前缀、英文残留、与契约冲突）。
- **测试：** 对新增关键里程碑用 `caplog` 断言中文关键字与关键 id 字段；不要求为每条 info 单独造全链路用例。
- **文档：** 本主题 `SPEC.md` / `PLAN.md`；完成后在 `FEATURE_CHANGES.md` 追加运维可观测性条目。

### 2.2 不包含

- `api/*`、`repositories/*`、`schemas/*`、`models.py` 不加业务日志（HTTP access / 统一异常处理已覆盖请求层）。
- `kb_tasks.py` 等纯 list/get 查询服务不加成功 info。
- Prompt 全文、文章/知识库 markdown 正文、素材原文、完整 HTTP body、API Key / token / OSS 凭证。
- 新建统一 logging facade / 装饰器框架（禁止平行抽象）。
- 数据库结构、Alembic、API 契约、前端、监测域 (`geo_monitoring`) 日志改造。
- 作品引用追踪产品（尚未落地实现）不预先打桩日志。

## 3. 决策

| 决策点 | 结论 |
| --- | --- |
| 覆盖策略 | **分层契约（范围 C 的可执行解释）**：异步/LLM/外部调用打阶段里程碑；同步**写**打受理 + 成功/失败；同步**读**默认不打；API/repo 不加 |
| logger | `logging.getLogger(__name__)`，不新增全局 helper 模块 |
| 语言 | 日志 message **全中文**；结构化字段名可用英文 snake_case（与标杆一致，如 `run_id` / `project_id` / `exc_type`） |
| Actor 终态格式 | 保持：`[geo-generate] queue=<q> biz_id=%s stage=- status=succeeded\|failed exc_type=...` |
| 业务前缀 | 见 §4.1；骨架/优化已用前缀不得改名 |
| 级别 | info=里程碑；warning=冲突/跳过/可预期降级；error=失败终态/投递失败；exception=需堆栈的未预期异常 |
| 循环粒度 | 允许「按批次/信源/组合」进度汇总（骨架 Stage B/C 现状可保留）；禁止「每 URL 成功正文」或「每 tool call」 |
| 与 BusinessException | 向上抛出、由 API 转响应的预期业务错误：**不**在 service 再打 error（避免双记）；**吞掉**或转义失败、投递失败、外部调用失败必须打 |
| 存量英文 | `knowledge_base` / `vectorize` / `llm` / `oss_confirmation` / `profile` 等一并中文化 |
| 验证 | 行为无 API 变化；以 caplog 表征测试 + 现有回归全绿为主 |

## 4. 日志契约

### 4.1 业务前缀

| 前缀 | 适用模块 |
| --- | --- |
| `[文章生成]` | `article_generation.py`、`articles.py` 投递相关 |
| `[品牌知识]` | `knowledge.py` |
| `[素材]` | `materials.py` |
| `[向量化]` | `vectorize.py` |
| `[知识库客户端]` | `knowledge_base.py` |
| `[竞品]` | `competitors.py` |
| `[品牌形象]` | `profile.py` |
| `[OSS]` | `oss_confirmation.py` |
| `[LLM]` | `llm.py` |
| `[骨架分析]` | `skeleton_*`、骨架 agent（已有） |
| `[优化分析]` | `optimization_*`（已有） |
| `[骨架Agent]` | `skeleton_agent.py` / playwright / fetch 失败边界 |
| `[geo-generate]` | 仅 Actor 终态信封 |

资产/链接/配图等写操作使用清晰中文前缀，例如 `[素材图片]` / `[外链]`，与上表风格一致即可。

### 4.2 必打节点模板

**异步流水线（文章生成 / 知识任务 / 向量化）：**

1. 开始执行（业务 id）
2. 认领跳过 / 认领成功（含 `project_id` 若可得）
3. 外部调用阶段开始/完成或失败（LLM / KB HTTP / 解析），带计数或 `exc_type`，不带正文
4. 终态：`succeeded` / `failed` / `skipped`（与返回值或落库一致）

**同步写操作：**

1. 受理：`info` + 关键 id（如 `project_id`、实体 id）
2. 成功：`info`（可与受理合并为一条「完成」，若操作极短）
3. 副作用失败（如旧 OSS 删除失败）：`exception` 或 `error`，不阻断主流程时须写明「不影响主流程」语义

**投递：**

- 成功：`info` + `队列=` + biz id
- 失败：`error` + `stage=dispatch` + `exc_type=`

### 4.3 禁止项（硬约束）

- 日志中不得出现：完整 system/user prompt、生成正文、知识库 markdown、素材解析全文、Authorization / API Key / token。
- 不得把 `str(exc)` 原样打到 info（可能含上游 HTML）；失败用 `exc_type=`，必要时 `error`/`exception` 由 logging 附带堆栈。
- 不得为 `list_*` / `get_*` / 只读投影函数增加成功 info。

### 4.4 模块必打清单（验收对照）

| 模块 | 必打点 |
| --- | --- |
| `article_generation.run_article_generation` | 开始；认领跳过；认领成功；上下文就绪；LLM 重试；成功/失败终态 |
| `articles.create_generated_articles` | 创建受理（篇数）；每篇或汇总投递成功/失败 |
| `knowledge.execute_ai_summary` 及 rebuild 路径 | 开始；claim 跳过/成功；LLM/应用结果；终态 |
| `materials.parse_material` / `create_material` / `accept_material_deletion` | 受理；解析结果；联动任务触发结果 |
| `vectorize.execute_*` | claim；ingest 成功/失败；终态（中文） |
| `knowledge_base` | 传输/业务错误 warning；ingest/delete 成功 info（中文） |
| `competitors` 写路径 | 别名生成开始/成功/失败；sync 完成 counts；create/update/delete 完成 |
| `profile` / `oss_confirmation` / `llm` | 现有点中文化 |
| `skeleton_agent.analyze_combo` | 组合开始；结束（succeeded/skipped）+ 简要原因；预算耗尽 warning |
| `playwright_runtime` / `fetch_tool` | 启动失败、超时、安全拒绝：warning/error，不打响应体 |
| 骨架/优化 pipeline | 保持现状；仅修契约冲突 |

## 5. 验收

1. §4.4 清单中每个模块至少有对应中文前缀日志；`rg "logger\.(info\|warning\|error\|exception)"` 抽查无新增英文业务句子（专有名词/队列名/exc_type 除外）。
2. `api/`、`repositories/` 无新增业务 logger 调用。
3. 新增或扩展的 caplog 测试覆盖：文章生成流水线关键节点、知识 AI 归纳或 rebuild 至少一条主路径、向量化或 knowledge_base 中文化至少一处。
4. `backend/tests/geo_generate` 与相关 `backend/tests/worker` 回归通过（`--timeout=60`）。
5. `FEATURE_CHANGES.md` 已追加本变更条目；无 API/迁移/前端 diff。
6. 敏感样例不得出现在日志断言期望字符串中。

## 6. 文档同步

- 本目录 `SPEC.md`（本文件）与 `PLAN.md`。
- `docs/geo-generate/FEATURE_CHANGES.md`：实施完成后追加「运维日志补齐」条目（摘要 / 影响范围 / 验证命令）。
- 不修改监测侧总文档、README、`.env.example`（无配置项变更）。
