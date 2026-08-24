# geo_generate 结构归位治理 · 规格说明书

## 1. 背景与目标

`2026-08-11-分层分包治理` 已把 `article_generation` / `optimization` / `skeleton` 三组收敛为 `services/` 子包。但此后的骨架组合程序提取、骨架 JSON v2、文章生成 AgenticRAG 等主题又在 `services/` 根新增了一批平铺文件，按能力归位的标准再次失守。当前 `geo_generate` 存在四类结构问题（按严重度）：

- **P0-1 骨架能力跨两层咬合**：`services/skeleton/` 子包（pipeline / combo_execution 等 9 文件）与 `services/` 根 6 个骨架专属文件（`skeleton_synthesize.py` / `skeleton_selection.py` / `skeleton_guide_schema.py` / `skeleton_context_budget.py` / `skeleton_body_extract.py` / `prompts.py`）互相 import，同一能力的代码要跨两个层级才能拼全；`prompts.py` 的命名完全看不出骨架归属。
- **P0-2 knowledge 族平铺 + 近义命名**：`knowledge.py`（品牌知识业务服务，864 行）与 `knowledge_base.py`（外部知识库 HTTP 客户端）名字近乎同义、职责迥异；另有 `knowledge_md.py` / `knowledge_prompt.py` / 域根 `knowledge_template.py`，一族 5 文件分散两层。
- **P1-1 `agents/` 名不副实**：包内没有一个 agent——`fetch_tool.py` / `fetch_security.py` / `playwright_runtime.py` / `chromium_process_runtime.py` / `doh_resolver.py` 全是网页抓取栈（客户端/运行时），`skeleton_agent.py` 只剩 4 个 dataclass（其 docstring 自述逻辑已迁往 `services/skeleton/`）。已核实 `agents/` 的全部消费者均为骨架相关代码与测试。
- **P1-2 死目录 `geo_generate/skeleton/`**：整棵目录只有 `__pycache__`，无任何 `.py`，未被 git 跟踪，纯重构残留。

已废弃的 `2026-08-13-领域优先分包治理`（领域优先整体重构，未实施）经用户拍板判定不合理，文档已删除。**本轮为窄范围归位：只修上述 P0 / P1，`api/` / `services/` / `repositories/` / `schemas/` 按层分包骨架保持不变，不做领域优先重组。** 全程纯结构平移，零对外行为变更。

## 2. 范围

### 2.1 包含

按 §4 映射完成 18 个文件的位置归位（`git mv` 保留历史）与全部受影响 import 改写：

1. **skeleton 归位（P0-1）**：`services/` 根 5 个 `skeleton_*` 文件中 4 个并入 `services/skeleton/`；`services/prompts.py`（骨架 Prompt 唯一事实源）并入 `services/skeleton/prompts.py`；`agents/skeleton_agent.py`（4 个组合流水线 dataclass）并入 `services/skeleton/combo_types.py`；`services/skeleton_body_extract.py` 移入 `clients/body_extract.py`（理由见 §3 决策表）。
2. **agents 改名（P1-1）**：`agents/` 整目录改名 `clients/`（5 个抓取栈文件），含义与内容一致。
3. **knowledge 收包（P0-2）**：`services/knowledge.py` / `knowledge_md.py` / `knowledge_prompt.py` / `knowledge_base.py` 与域根 `knowledge_template.py` 收进新包 `services/knowledge/`，包内按职责命名。
4. **死目录删除（P1-2）**：删除未跟踪的 `geo_generate/skeleton/` 残留目录。
5. **测试同步**：`backend/tests/**` 中 31 个引用受影响模块的测试文件改 import；3 处字符串形式 mock patch 路径（`app.geo_generate.agents.chromium_process_runtime._build_runtime`）改写；`test_layering_boundaries.py` 守护断言随新路径更新并新增反平铺断言。
6. **文档同步**：`docs/geo-generate/FEATURE_CHANGES.md` 追加一条内部重构说明条目。

### 2.2 不包含

- **不移动任何业务逻辑**：函数、类、常量逐字平移，只改文件位置与 import 路径；`__init__.py` 仅保留模块 docstring，不做 re-export（沿用"显式全路径 import、无转发门面"既定政策）。
- **不做单文件内部重构**：`services/knowledge.py`（864 行）等大文件的职责级拆分不在本轮范围。
- **不收编 `services/kb_tasks.py`**：它是统一处理任务（BrandKbTask）的查询与查重 helper，唯一消费者是 `api/kb_tasks.py`，非知识专属，留在 `services/` 根（见 §3）。
- **不做领域优先分包**（顶层领域包、`core/` 下沉、`models.py` 拆分等均不做）；`models.py` 对 `geo_monitoring.models.JSON_VALUE` 的依赖上移、`repositories/skeleton.py` 与 `skeleton_tasks.py` 命名澄清等 P2 项留待后续。
- **不重排 `backend/tests/geo_generate` 目录结构**：测试只改 import 与字符串 patch 路径，文件位置不变。
- **不改历史文档**：历史 PLAN/SPEC 中的旧路径引用是历史记录，不更新。
- 任何 API 契约、路由、Pydantic schema、数据库结构、Alembic migration、Worker/Scheduler 行为变更；`geo_monitoring` 与前端不波及。

## 3. 决策

| 决策点 | 结论 |
| --- | --- |
| 治理范围 | 只修 P0/P1 四项，按层分包骨架不动；废弃的领域优先大方案不复活（用户拍板） |
| `skeleton_body_extract.py` 归属 | 移入 **`clients/body_extract.py`**：唯一 app 消费者是 `fetch_tool.py`，模块内部零项目内依赖（仅 trafilatura + 标准库）；随消费者归位可消除 `clients → services.skeleton` 这条反向依赖边，而非给 `services/skeleton/` 制造新入边 |
| `agents/skeleton_agent.py` 处置 | 并入 **`services/skeleton/combo_types.py`**：残留物仅 `ComboUrlInput` / `ComboInput` / `FetchSummary` / `ComboResult` 四个 frozen dataclass，全部是骨架组合流水线数据结构，消费者（synthesize / combo_execution / skeleton prompts）均在 skeleton 包 |
| `agents/` 新名 | **`clients/`**：移出 skeleton_agent 后包内 5 个文件清一色为对外抓取客户端与运行时（fetch_tool / fetch_security / playwright_runtime / chromium_process_runtime / doh_resolver），名实相符 |
| `services/prompts.py` 归属 | `services/skeleton/prompts.py`：其内容即骨架两阶段合成 Prompt（守护测试 `test_prompts_god_module_removed` 已确认其余子域 Prompt 全部拆出），消费者仅 skeleton 包与骨架测试 |
| knowledge 包内命名 | `service.py`（← knowledge.py，参照 `article_generation/service.py` 先例）、`markdown.py`（← knowledge_md.py）、`prompts.py`（← knowledge_prompt.py）、`client.py`（← knowledge_base.py，外部知识库 HTTP 客户端）、`template.py`（← 域根 knowledge_template.py） |
| `knowledge_base.py` 不下沉基础设施层 | 消费者虽遍布多域（materials / competitors / vectorize / article_generation / deps），但本轮不引入共享基础设施层概念；先随知识能力收包并改名 `client.py` 达意，未来若设基础设施主题再评估 |
| `kb_tasks.py` 处置 | 留在 `services/` 根不动：统一任务查询 helper，非知识专属；收进 knowledge 包反而误导 |
| 兼容策略 | 不设任何旧路径转发 shim；全部调用方一次性改新路径收口 |
| 测试组织 | `backend/tests/geo_generate` 目录结构不变，仅改 import 与字符串 mock patch 路径 |
| 回归防护 | 更新 `test_layering_boundaries.py`：prompt 唯一事实源路径断言改为 `services/skeleton/prompts.py`、抓取栈包名断言改 `clients/`，并新增反平铺断言（`services/` 根不得再出现 `skeleton_*.py` / `knowledge*.py`，`geo_generate` 根不得再出现 `knowledge_template.py`，顶层 `agents/` 目录不得复活） |
| 验证方式 | 纯结构平移、行为零变更：以现有全量回归保持全绿 + import 残留扫描 + 守护测试转红验证为验收，不新增业务测试（符合 AGENTS.md 纯重构政策） |

## 4. 目标结构

```
backend/app/geo_generate/
├── __init__.py
├── article_types.py            # 不动
├── task_types.py               # 不动
├── models.py                   # 不动
├── clients/                    # ← agents/ 整目录改名（抓取栈）
│   ├── __init__.py
│   ├── fetch_tool.py           # ← agents/fetch_tool.py
│   ├── fetch_security.py       # ← agents/fetch_security.py
│   ├── playwright_runtime.py   # ← agents/playwright_runtime.py
│   ├── chromium_process_runtime.py  # ← agents/chromium_process_runtime.py
│   ├── doh_resolver.py         # ← agents/doh_resolver.py
│   └── body_extract.py         # ← services/skeleton_body_extract.py
├── api/  repositories/  schemas/   # 不动
└── services/
    ├── kb_tasks.py             # 不动（统一任务查询 helper，非知识专属）
    ├── …其余未列名平铺文件不动
    ├── article_generation/  optimization/   # 不动
    ├── skeleton/               # 收编 6 个文件
    │   ├── __init__.py         # 仅 docstring，不 re-export
    │   ├── （现有 9 文件不动：pipeline / preparation / dispatch /
    │   │   reconciliation / citations / classification /
    │   │   classification_execution / combo_execution / __init__）
    │   ├── synthesize.py       # ← services/skeleton_synthesize.py
    │   ├── selection.py        # ← services/skeleton_selection.py
    │   ├── guide_schema.py     # ← services/skeleton_guide_schema.py
    │   ├── context_budget.py   # ← services/skeleton_context_budget.py
    │   ├── prompts.py          # ← services/prompts.py（骨架 Prompt 唯一事实源）
    │   └── combo_types.py      # ← agents/skeleton_agent.py（4 个 dataclass）
    └── knowledge/              # 新包
        ├── __init__.py         # 仅 docstring，不 re-export
        ├── service.py          # ← services/knowledge.py
        ├── markdown.py         # ← services/knowledge_md.py
        ├── prompts.py          # ← services/knowledge_prompt.py
        ├── client.py           # ← services/knowledge_base.py
        └── template.py         # ← knowledge_template.py（域根）
```

### 4.1 模块路径映射（旧 → 新）

| 旧路径 | 新路径 |
| --- | --- |
| `geo_generate.services.skeleton_synthesize` | `geo_generate.services.skeleton.synthesize` |
| `geo_generate.services.skeleton_selection` | `geo_generate.services.skeleton.selection` |
| `geo_generate.services.skeleton_guide_schema` | `geo_generate.services.skeleton.guide_schema` |
| `geo_generate.services.skeleton_context_budget` | `geo_generate.services.skeleton.context_budget` |
| `geo_generate.services.prompts` | `geo_generate.services.skeleton.prompts` |
| `geo_generate.services.skeleton_body_extract` | `geo_generate.clients.body_extract` |
| `geo_generate.agents.fetch_tool` | `geo_generate.clients.fetch_tool` |
| `geo_generate.agents.fetch_security` | `geo_generate.clients.fetch_security` |
| `geo_generate.agents.playwright_runtime` | `geo_generate.clients.playwright_runtime` |
| `geo_generate.agents.chromium_process_runtime` | `geo_generate.clients.chromium_process_runtime` |
| `geo_generate.agents.doh_resolver` | `geo_generate.clients.doh_resolver` |
| `geo_generate.agents.skeleton_agent` | `geo_generate.services.skeleton.combo_types` |
| `geo_generate.services.knowledge`（模块） | `geo_generate.services.knowledge.service`（包内模块） |
| `geo_generate.services.knowledge_md` | `geo_generate.services.knowledge.markdown` |
| `geo_generate.services.knowledge_prompt` | `geo_generate.services.knowledge.prompts` |
| `geo_generate.services.knowledge_base` | `geo_generate.services.knowledge.client` |
| `geo_generate.knowledge_template` | `geo_generate.services.knowledge.template` |

### 4.2 import 改写规则

- 全仓绝对 import、无相对 import；逐条按 §4.1 映射改写，禁止全局 sed 盲替（`geo_monitoring.services.prompts` 等同名模块存在，误伤风险真实）。
- **经包命名空间导入必须改深路径**：如 `from app.geo_generate.services import knowledge as knowledge_service`（`api/knowledge.py:18`）在 knowledge 变包后会拿到包对象而非模块，必须改为 `from app.geo_generate.services.knowledge import service as knowledge_service`；`services/knowledge.py` 内部对 `knowledge_md` / `knowledge_prompt` / `knowledge_template` 的引用同步改为包内模块路径。
- `clients/` 包内互引（fetch_tool → fetch_security / playwright_runtime / chromium_process_runtime / doh_resolver）同步从 `geo_generate.agents.*` 改为 `geo_generate.clients.*`；`clients/fetch_tool.py` 对 `skeleton_body_extract` 的引用改为包内 `clients.body_extract`。
- `services/skeleton/combo_execution.py` 等对新入包模块的引用改为包内路径（`skeleton.synthesize` / `skeleton.selection` / `skeleton.guide_schema` / `skeleton.context_budget` / `skeleton.combo_types`）。
- 字符串形式 mock patch 路径（`"app.geo_generate.agents.chromium_process_runtime._build_runtime"`，3 处）按映射逐条核销。

### 4.3 残留扫描

平移完成后，下列扫描对 `backend/`（代码与测试）必须 **0 命中**（文档与历史 PLAN/SPEC 允许命中）：

```
rg -n "app\.geo_generate\.(services\.(skeleton_synthesize|skeleton_selection|skeleton_guide_schema|skeleton_context_budget|skeleton_body_extract|prompts|knowledge_md|knowledge_prompt|knowledge_base)\b|agents\b|knowledge_template\b)" backend/
rg -n "app\.geo_generate\.services import (knowledge|prompts|skeleton_)" backend/
rg -n "app\.geo_generate\.services\.knowledge\b" backend/
```

（第三条为辅助人工核查：knowledge 变包后 `services.knowledge` 单独出现只应作为 `.service` / `.markdown` / `.prompts` / `.client` / `.template` 的包前缀，逐条目验。）

## 5. 验收

1. §4.3 残留扫描 0 命中；`find backend/app/geo_generate -maxdepth 1 -type d` 中 `agents/` 与 `skeleton/`（死目录）不存在，`clients/` 存在；`services/` 根无 `skeleton_*.py` / `knowledge*.py`，域根无 `knowledge_template.py`。
2. `backend/tests/geo_generate` 全量、`backend/tests/geo_monitoring` 全量（改动涉及跨域共享测试与 conftest）通过，无 `ImportError` / `ModuleNotFoundError`；pytest `--timeout=60` 为单用例上限，套件墙钟不按 60s 截断。
3. 更新后的 `test_layering_boundaries.py` 全绿，且对任一断言可人工转红后还原（验证一次）。
4. `backend/.venv/bin/alembic -c backend/alembic.ini heads` 输出与重构前一致（未动 models，无新迁移）。
5. `git status` / `git diff` 不含无关改动、无敏感信息、无乱码；`git diff --check` 通过；平移文件可 `git log --follow` 追踪。

## 6. 文档同步

- 本目录 `SPEC.md`（本文件）；确认后创建 `PLAN.md`。
- 实施完成后在 `docs/geo-generate/FEATURE_CHANGES.md` 追加一条"内部重构说明"条目（结构变更摘要、影响范围、验证方式）；本主题无功能或行为变化，不写成面向用户的功能条目。
- API 文档（`docs/geo-generate/API接口文档.md` 与工作台分文档）头部路径表述不涉及 `services/` / `agents/` 内部结构，不修改；`AGENTS.md` 注册路径规则不变。
- 历史 PLAN/SPEC 中的路径引用不更新（历史记录）。
- 已删除的 `2026-08-13-领域优先分包治理` 无任何文档引用（删除前已核实），无死链清理负担。
