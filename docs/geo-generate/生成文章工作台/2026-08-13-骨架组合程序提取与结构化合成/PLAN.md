# 骨架组合程序提取与结构化合成 Implementation Plan

**Goal:** 把 Stage C 从「ReAct 对 combo 内 URL 调工具 + 自由 Markdown」改为「快照选 URL → 抓正文 → 预算兜底淘汰 URL → 两阶段 LLM 产出 `guide_json` 与纯文本 `guide_markdown`」，供文章生成按结构化骨架和完整写作指导展开。

**Architecture:** 认领、lease、finalize 与 Stage A/B 不动。`execute_combo_task` 在事务外完成 URL 选择、抓取、上下文预算计算与两阶段 LLM；短事务只写抓取台账、`guide_json`、`guide_markdown`、最终参与 LLM 的 URL 集合和 combo 终态。删除组合路径上的 LangGraph ReAct、`fetch_url` 工具调用、map/reduce 正常路径和内容类业务校验。

**Tech Stack:** Python 3.11、FastAPI、SQLAlchemy 2.0、Alembic、Dramatiq、httpx、Trafilatura、Playwright（仅入选且 httpx 失败）、OpenAI JSON object mode、Pydantic v2、pytest、SQLite。

## Global Constraints

- 必须遵守 [SPEC.md](./SPEC.md)；冲突时以 SPEC 与用户当次确认口径为准。
- 代码实现前先按任务写失败测试；文档、配置说明和迁移基线按风险做替代验证。
- LLM、网页抓取、Playwright、Dramatiq send 不得位于数据库写事务内。
- 禁止 ReAct，禁止按 URL 调 LLM，禁止把 Markdown 包成 JSON wrapper。
- 禁止正常路径 map/reduce；1M 上下文下 JSON 阶段按一次完成设计，超预算兜底为 URL 尾部淘汰。
- 禁止对 `guide_json` 或 `guide_markdown` 做内容类业务校验，包括「保证排名提升」、`schema.org`、因果承诺、引用率承诺等。
- JSON 阶段只做结构校验；Markdown 阶段只做非空和可存储校验。
- LLM 失败日志保持现有全量策略，不为本功能单独裁剪 prompt / response。
- 测试只使用 SQLite、Stub broker、Fake LLM、`httpx.MockTransport` 与 Fake Playwright，不连接真实 Redis、真实 LLM、真实浏览器或公网。
- 所有后端命令使用 `backend/.venv/bin/python` 或 `backend/.venv/bin/alembic`；单次 pytest 预算不超过 60 秒。
- 保护当前工作树中其他未提交改动；未经用户明确要求，不创建/切换分支，不 commit、push 或创建 PR。
- 源码验收通过后执行 `codegraph status && codegraph sync && codegraph status`；索引失败单独报告，不推翻已通过测试。
- 实施迁移前先运行 `backend/.venv/bin/alembic -c backend/alembic.ini heads`，按当前单头确定新 revision，不能硬编码过期 head。

## Locked Contracts

### `guide_json`

新建正式 `schema_version=1`，无外部旧消费者兼容要求。

Pydantic 模型使用 `extra="forbid"`，服务端校验：

| 路径 | 类型 | 约束 |
| --- | --- | --- |
| `schema_version` | `Literal[1]` | 必须为 1 |
| `title_pattern.template` | str | 非空 |
| `title_pattern.examples` | `list[str]` | 1–8 条，每条非空 |
| `title_pattern.notes` | str | 非空 |
| `sections` | `list[GuideSection]` | 至少 1 条；`order` 必须为 `1..n` 连续不重复 |
| `sections[].role` | `SECTION_ROLES` | 禁止自造 |
| `sections[].heading_pattern` | str | 非空 |
| `sections[].purpose` | str | 非空 |
| `sections[].fill.information_types` | `list[str]` | 至少 1 条 |
| `sections[].fill.sentence_patterns` | `list[str]` | 至少 1 条 |
| `sections[].fill.evidence_usage` | `list[str]` | 至少 1 条 |
| `sections[].citation_hotspot.is_hotspot` | bool | |
| `sections[].citation_hotspot.evidence` | str | 非空 |
| `sections[].dropped_from_prior` | bool | 默认 false |
| `overall_fill_guidance` | `list[str]` | 至少 1 条 |
| `source_observations` | `list[str]` | 至少 1 条 |

`SECTION_ROLES`：

```python
SECTION_ROLES = (
    "hook", "steps", "cautions", "faq", "definition", "opinion",
    "criteria", "list_item_pattern", "closing", "comparison",
    "review_dims", "news_lead", "notice", "specs", "case_story",
)
```

### 类型先验

```python
TYPE_PRIOR_ROLES: dict[str, tuple[str, ...]] = {
    "form_howto": ("hook", "steps", "cautions", "faq"),
    "form_explainer": ("definition", "opinion", "cautions", "faq"),
    "form_ranked_list": ("criteria", "list_item_pattern", "closing"),
    "form_roundup": ("hook", "list_item_pattern", "closing"),
    "form_compare": ("hook", "comparison", "cautions"),
    "form_review": ("hook", "review_dims", "closing"),
    "form_faq": ("faq",),
    "form_news": ("news_lead", "opinion", "closing"),
    "form_notice": ("notice", "cautions"),
    "form_product_spec": ("hook", "specs", "faq"),
    "form_case": ("case_story", "closing"),
    "form_opinion": ("opinion", "cautions", "closing"),
}
```

### `guide_markdown`

`guide_markdown` 是第二次 LLM 返回的纯 Markdown 文本。实现只做 `strip()` 后非空和可存储校验，不做内容扫描、不做结构化解析。

### URL 集合

`llm_input_url_ids` 保存最终实际参与 JSON 与 Markdown 两阶段 LLM 输入的 URL id 集合。抓取成功但因上下文预算淘汰的 URL 不进入该集合。

## File Structure

### 新增文件

| 文件 | 职责 |
| --- | --- |
| `backend/app/geo_generate/services/llm_retry.py` | 生成域统一 LLM transport retry helper |
| `backend/app/geo_generate/services/skeleton_selection.py` | combo 快照选 ≤N：排序、标题近重复、回填 |
| `backend/app/geo_generate/services/skeleton_body_extract.py` | 从 HTML 打分选取正文 |
| `backend/app/geo_generate/services/skeleton_guide_schema.py` | `guide_json` Pydantic schema 与 JSON Schema 导出 |
| `backend/app/geo_generate/services/skeleton_context_budget.py` | 基于实际 prompt 预算淘汰低优先级 URL |
| `backend/app/geo_generate/services/skeleton_synthesize.py` | 两阶段无工具 LLM 合成 |
| Alembic migration 文件 | `geo_skeleton_article_guide.guide_json` 与 `llm_input_url_ids`；实施时先查当前 head，再按仓库序号命名 |
| `backend/tests/geo_generate/test_llm_retry.py` | 统一 retry helper |
| `backend/tests/geo_generate/skeleton/test_skeleton_selection.py` | URL 选择 |
| `backend/tests/geo_generate/skeleton/test_skeleton_body_extract.py` | 正文抽取 |
| `backend/tests/geo_generate/skeleton/test_skeleton_guide_schema.py` | schema 不变量 |
| `backend/tests/geo_generate/skeleton/test_skeleton_context_budget.py` | URL 淘汰兜底 |
| `backend/tests/geo_generate/skeleton/test_skeleton_synthesize.py` | 两阶段 LLM、JSON 修正、Markdown 纯文本 |
| `backend/tests/geo_generate/skeleton/test_skeleton_guide_json_migration.py` | 新字段与迁移 |

### 修改文件

| 文件 | 变更职责 |
| --- | --- |
| `backend/app/core/config.py` | 新增 `GEO_GENERATE_SKELETON_SELECT_K`、`GEO_GENERATE_LLM_MAX_ATTEMPTS`；同步 Nacos 动态配置白名单 |
| `backend/app/core/nacos_config.py` | 若存在独立白名单则同步 |
| `.env.example` / `README.md` | 配置说明 |
| `backend/app/geo_generate/services/llm.py` | 让 parse/schema 错误保留可供调用方做 JSON 修正的错误摘要 |
| `backend/app/geo_generate/services/article_generation.py` | 迁移到统一 retry helper |
| `backend/app/geo_generate/services/optimization_reason.py` | 迁移到统一 retry helper |
| `backend/app/geo_generate/services/skeleton_classification.py` | transport retry 迁移到统一 helper，业务纠错仍保留本模块控制 |
| `backend/app/geo_generate/article_types.py` | 增加 `TYPE_PRIOR_ROLES` 与查询函数 |
| `backend/app/geo_generate/models.py` | 增加 `guide_json` 与 `llm_input_url_ids` |
| `backend/app/geo_generate/services/skeleton_pipeline.py` | 冻结 `select_k`；接线选 N、抓取、预算淘汰、两阶段合成、持久化 |
| `backend/app/geo_generate/services/prompts.py` | Prompt 升级：JSON Schema、两阶段、无工具、纯 Markdown；文章生成 Prompt 消费 `guide_json` |
| `backend/app/geo_generate/agents/fetch_tool.py` | `fetch_once` 接收 `quoted_texts` 并调用正文抽取；删除 LangChain tool |
| `backend/app/geo_generate/agents/skeleton_agent.py` | 删除 ReAct 路径，仅保留必要数据结构或兼容 facade |
| `backend/app/geo_generate/repositories/skeleton.py` | 可用 guide 必须同时有非空 `guide_json` 与 `guide_markdown` |
| `backend/app/geo_generate/services/article_generation_context.py` | guide 字典带 `guide_json` |
| 既有 skeleton / config / generation / deployment 测试 | 更新断言，删除 ReAct、map/reduce、内容校验用例 |
| `docs/geo-generate/FEATURE_CHANGES.md` | 实施完成后同步功能变更记录 |

## Task 1: 统一 LLM transport retry

**Files:**

- Create: `backend/app/geo_generate/services/llm_retry.py`
- Modify: `backend/app/core/config.py`
- Modify: `.env.example`
- Modify: `README.md`
- Create: `backend/tests/geo_generate/test_llm_retry.py`
- Modify: `backend/tests/test_config.py`
- Modify: `backend/tests/test_deployment_contract.py`

**Interfaces:**

```python
async def run_llm_with_transport_retry(
    operation: Callable[[], Awaitable[T]] | Callable[[], T],
    *,
    max_attempts: int,
    base_delay_seconds: float = 2.0,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> T:
    ...
```

`GEO_GENERATE_LLM_MAX_ATTEMPTS` 默认 3，`ge=1`。不新增 retry delay 配置项。指数退避：2、4。

- [x] 写 RED：retryable `GenerateLlmError` 重试到成功；非 retryable 不重试；超过预算抛最后一次异常；sleep 收到 `[2.0, 4.0]`。
- [x] 跑 RED：

```bash
backend/.venv/bin/python -m pytest -v --timeout=60 \
  backend/tests/geo_generate/test_llm_retry.py \
  backend/tests/test_config.py \
  backend/tests/test_deployment_contract.py
```

- [x] 实现 helper 与配置。
- [x] 跑 GREEN，同上。

## Task 2: Settings 冻结 `select_k`

**Files:**

- Modify: `backend/app/core/config.py`
- Modify: `backend/app/core/nacos_config.py`（如有独立白名单）
- Modify: `backend/app/geo_generate/services/skeleton_pipeline.py`
- Modify: `.env.example`
- Modify: `README.md`
- Modify: `backend/tests/geo_generate/skeleton/test_skeleton_config.py`
- Modify: `backend/tests/geo_generate/skeleton/test_skeleton_pipeline.py`

**Interfaces:**

- `Settings.GEO_GENERATE_SKELETON_SELECT_K: int`，默认 30，`ge=1, le=200`。
- `prepare_skeleton_run` 写入 `params.select_k`，combo Worker 只读冻结值。

- [x] 写 RED：默认值、边界、`.env.example`、README 配置表、run params 冻结。
- [x] 跑 RED：

```bash
backend/.venv/bin/python -m pytest -v --timeout=60 \
  backend/tests/geo_generate/skeleton/test_skeleton_config.py \
  backend/tests/geo_generate/skeleton/test_skeleton_pipeline.py
```

- [x] 实现配置与冻结逻辑。
- [x] 跑 GREEN，同上。

## Task 3: `guide_json` 与最终 URL 集合持久化

**Files:**

- Modify: `backend/app/geo_generate/models.py`
- Create: Alembic migration 文件（实施时先查当前 head，再按仓库序号命名）
- Create: `backend/tests/geo_generate/skeleton/test_skeleton_guide_json_migration.py`
- Modify: `backend/tests/geo_generate/skeleton/test_skeleton_models.py`
- Modify: `backend/tests/test_migration_baseline.py`

**Interfaces:**

- `SkeletonArticleGuide.guide_json: Mapped[dict | None]`，JSON 类型，nullable。
- `SkeletonArticleGuide.llm_input_url_ids: Mapped[list[int] | None]`，JSON 类型，nullable。
- 历史行 `guide_json=NULL`，不回填。

- [x] 先跑 `backend/.venv/bin/alembic -c backend/alembic.ini heads` 确认当前单头。
- [x] 写 RED：`guide_json` roundtrip、历史行 nullable、`llm_input_url_ids` roundtrip、Alembic 单头。
- [x] 跑 RED：

```bash
backend/.venv/bin/python -m pytest -v --timeout=60 \
  backend/tests/geo_generate/skeleton/test_skeleton_models.py \
  backend/tests/geo_generate/skeleton/test_skeleton_guide_json_migration.py \
  backend/tests/test_migration_baseline.py
```

- [x] 实现 ORM 与 migration。
- [x] 跑 GREEN，同上，并跑 Alembic heads。

## Task 4: 快照选择

**Files:**

- Create: `backend/app/geo_generate/services/skeleton_selection.py`
- Create: `backend/tests/geo_generate/skeleton/test_skeleton_selection.py`

**Interfaces:**

```python
def select_combo_urls(
    urls: Sequence[Mapping[str, Any]],
    *,
    select_k: int,
) -> list[dict[str, Any]]:
    ...
```

排序键按 SPEC §5。`select_k < 1` raise `ValueError`。函数无 IO，不修改入参。

- [x] 写 RED：排序、并列、近重复跳过、回填、不足 N、稳定性、不以覆盖率提前停。
- [x] 跑 RED：

```bash
backend/.venv/bin/python -m pytest -v --timeout=60 \
  backend/tests/geo_generate/skeleton/test_skeleton_selection.py
```

- [x] 实现纯函数。
- [x] 跑 GREEN。

## Task 5: HTML 正文抽取

**Files:**

- Create: `backend/app/geo_generate/services/skeleton_body_extract.py`
- Create: `backend/tests/geo_generate/skeleton/test_skeleton_body_extract.py`

**Interfaces:**

```python
def extract_article_body(html: str, *, quoted_texts: Sequence[str] = ()) -> str | None:
    """返回最高分非空候选；全部为空才 None。"""
```

候选来源与评分按 SPEC §6。无标题、无 H2 不构成失败。

- [x] 写 RED：JSON-LD 正文优先、主容器、quoted 命中、侧栏降权、无标题仍返回、空 HTML 返回 None。
- [x] 跑 RED：

```bash
backend/.venv/bin/python -m pytest -v --timeout=60 \
  backend/tests/geo_generate/skeleton/test_skeleton_body_extract.py
```

- [x] 实现抽取函数，不引入新依赖。
- [x] 跑 GREEN。

## Task 6: 抓取器接入正文抽取并删除工具路径

**Files:**

- Modify: `backend/app/geo_generate/agents/fetch_tool.py`
- Modify: `backend/tests/geo_generate/skeleton/test_tiered_fetch_tool.py`
- Modify: `backend/tests/geo_generate/skeleton/test_fetch_ledger.py`
- Modify: `backend/tests/geo_generate/skeleton/test_skeleton_agent.py`

**Interfaces:**

```python
async def fetch_once(
    self,
    url: str,
    *,
    quoted_texts: Sequence[str] = (),
) -> FetchOutcome:
    ...
```

httpx 成功拿到 HTML 后用 `extract_article_body`；失败或正文 None 才 Playwright。删除 `build_fetch_tool` 和 LangChain tool import。

- [x] 写 RED：httpx HTML 抽正文成功不调用 Playwright；quoted_texts 传入有效；源码不再出现 `langchain_core.tools` / `build_fetch_tool`。
- [x] 跑 RED：

```bash
backend/.venv/bin/python -m pytest -v --timeout=60 \
  backend/tests/geo_generate/skeleton/test_tiered_fetch_tool.py \
  backend/tests/geo_generate/skeleton/test_fetch_ledger.py
```

- [x] 实现签名和调用链。
- [x] 跑 GREEN。

## Task 7: guide schema 与 JSON Schema 导出

**Files:**

- Create: `backend/app/geo_generate/services/skeleton_guide_schema.py`
- Create: `backend/tests/geo_generate/skeleton/test_skeleton_guide_schema.py`
- Modify: `backend/app/geo_generate/article_types.py`
- Modify: `backend/tests/geo_generate/skeleton/test_article_types.py`

**Interfaces:**

- `GuideJson`：只包含结构化 JSON。
- `guide_json_schema_for_prompt() -> dict[str, Any]`：供 prompt 内嵌。
- `TYPE_PRIOR_ROLES` 与 `prior_roles_for(code: str)`。

- [x] 写 RED：字段必填、role 闭合、order 连续、extra forbid、JSON Schema 可导出、类型先验完整。
- [x] 跑 RED：

```bash
backend/.venv/bin/python -m pytest -v --timeout=60 \
  backend/tests/geo_generate/skeleton/test_skeleton_guide_schema.py \
  backend/tests/geo_generate/skeleton/test_article_types.py
```

- [x] 实现 Pydantic 模型、schema 导出和类型先验。
- [x] 跑 GREEN。

## Task 8: 上下文预算与 URL 淘汰

**Files:**

- Create: `backend/app/geo_generate/services/skeleton_context_budget.py`
- Create: `backend/tests/geo_generate/skeleton/test_skeleton_context_budget.py`

**Interfaces:**

```python
def fit_urls_to_context_budget(
    selected: Sequence[ComboUrlInput],
    bodies: Mapping[str, str],
    *,
    build_json_prompt: Callable[[Sequence[ComboUrlInput]], str],
    build_markdown_prompt: Callable[[Sequence[ComboUrlInput]], str],
    max_prompt_chars: int,
) -> list[ComboUrlInput]:
    ...
```

函数复用选择排序反序淘汰低优先级 URL。JSON 与 Markdown prompt 都必须 fit。0 条 fit 时返回空列表，由上层转 skipped。

- [x] 写 RED：全部 fit 不淘汰；JSON 超预算淘汰尾部；Markdown 超预算也淘汰；两个 prompt 使用同一最终集合；被淘汰 URL 不标失败。
- [x] 跑 RED：

```bash
backend/.venv/bin/python -m pytest -v --timeout=60 \
  backend/tests/geo_generate/skeleton/test_skeleton_context_budget.py
```

- [x] 实现预算函数。
- [x] 跑 GREEN。

## Task 9: 两阶段 synthesize

**Files:**

- Modify: `backend/app/geo_generate/services/prompts.py`
- Create: `backend/app/geo_generate/services/skeleton_synthesize.py`
- Modify: `backend/app/geo_generate/agents/skeleton_agent.py`
- Create: `backend/tests/geo_generate/skeleton/test_skeleton_synthesize.py`
- Rewrite: `backend/tests/geo_generate/skeleton/test_skeleton_agent.py`

**Interfaces:**

```python
def synthesize_combo(
    *,
    combo: ComboInput,
    final_urls: Sequence[ComboUrlInput],
    bodies: Mapping[str, str],
    llm: GenerateLlm,
    max_attempts: int,
) -> ComboResult:
    ...
```

JSON 阶段调用 JSON object 模式，prompt 内嵌 JSON Schema。parse/schema 失败走带错误原因的修正重试。Markdown 阶段直接取纯文本。两阶段都通过 `run_llm_with_transport_retry` 执行 transport retry。

- [x] 写 RED：0 URL 不调 LLM；JSON 阶段使用 JSON object；prompt 含 JSON Schema；JSON schema 错误带错误原因修正；Markdown 纯文本不解析；Markdown 内容不扫描；默认最坏 6 次实际请求；无 `fetch_url`。
- [x] 跑 RED：

```bash
backend/.venv/bin/python -m pytest -v --timeout=60 \
  backend/tests/geo_generate/skeleton/test_skeleton_synthesize.py \
  backend/tests/geo_generate/skeleton/test_skeleton_agent.py
```

- [x] 实现 prompts 与 synthesize。
- [x] 跑 GREEN。

## Task 10: combo execution 接线

**Files:**

- Modify: `backend/app/geo_generate/services/skeleton_pipeline.py`
- Modify: `backend/app/geo_generate/repositories/skeleton.py`
- Modify: `backend/tests/geo_generate/skeleton/test_combo_execution.py`
- Modify: `backend/tests/geo_generate/skeleton/test_skeleton_runs_repo.py`

**Behavior:**

事务外：选 N → 抓取 → 预算淘汰 → 两阶段 LLM。短事务：写抓取台账、`guide_json`、`guide_markdown`、最终 URL id 集合、combo 终态。

- [x] 写 RED：未入选不 attempted；抓取成功但预算淘汰不进入最终 URL 集；部分抓取失败不阻断；0 最终 URL skipped；JSON invalid_output skipped；成功时 guide 两字段落库。
- [x] 跑 RED：

```bash
backend/.venv/bin/python -m pytest -v --timeout=60 \
  backend/tests/geo_generate/skeleton/test_combo_execution.py \
  backend/tests/geo_generate/skeleton/test_skeleton_runs_repo.py
```

- [x] 实现接线，删除 ReAct 组合路径。
- [x] 跑 GREEN。

## Task 11: 下游生成消费 `guide_json`

**Files:**

- Modify: `backend/app/geo_generate/services/article_generation_context.py`
- Modify: `backend/app/geo_generate/services/prompts.py`
- Modify: `backend/tests/geo_generate/test_article_generation_context.py`
- Modify: `backend/tests/geo_generate/test_article_generation_prompt.py`

**Behavior:**

生成链路只使用同时具备非空 `guide_json` 与非空 `guide_markdown` 的 guide。Prompt 要求按 `sections` 展开，并通读 Markdown 写作指导。

- [x] 写 RED：无 `guide_json` 的历史行不可用；prompt 含 sections 摘要和完整 markdown 指导。
- [x] 跑 RED：

```bash
backend/.venv/bin/python -m pytest -v --timeout=60 \
  backend/tests/geo_generate/test_article_generation_context.py \
  backend/tests/geo_generate/test_article_generation_prompt.py
```

- [x] 实现消费逻辑。
- [x] 跑 GREEN。

## Task 12: 迁移既有 LLM 调用重试

> **状态回写（2026-08-16）：范围收缩，未实施。** 本轮仅骨架组合两阶段 synthesize
> 迁移到 `run_llm_with_transport_retry`（见 Task 9）；文章生成、optimization reason、
> 骨架分类三个既有调用方仍保留各自固定重试逻辑，`GEO_GENERATE_LLM_MAX_ATTEMPTS`
> 当前只作用于骨架组合。与 SPEC §8.1「后续迁移」措辞对齐，统一迁移留待后续任务。

**Files:**

- Modify: `backend/app/geo_generate/services/article_generation/service.py`
- Modify: `backend/app/geo_generate/services/optimization/reason.py`
- Modify: `backend/app/geo_generate/services/skeleton/classification.py`
- Modify: 对应测试文件

**Behavior:**

把 transport retry 迁移到 `run_llm_with_transport_retry`。骨架分类的业务纠错仍保留模块内控制，但每个实际请求消耗统一预算。

- [ ] 写 RED：文章生成、optimization reason、骨架分类在 retryable 错误时使用统一退避；非 retryable 不重试；业务纠错不突破 `GEO_GENERATE_LLM_MAX_ATTEMPTS`。
- [ ] 跑相关专项测试：

```bash
backend/.venv/bin/python -m pytest -v --timeout=60 \
  backend/tests/geo_generate/test_article_generation_pipeline.py \
  backend/tests/geo_generate/test_optimization_reason_generator.py \
  backend/tests/geo_generate/skeleton/test_skeleton_classification.py
```

- [ ] 实现迁移。
- [ ] 跑 GREEN。

## Task 13: 文档与功能变更记录

**Files:**

- Modify: `docs/geo-generate/FEATURE_CHANGES.md`
- Modify: 本目录 `SPEC.md` / `PLAN.md`（仅当实施中发现需回写）
- Modify: 受影响 API / README / 配置说明文档

- [x] 记录变更摘要、影响范围、验证方式。
- [x] 检查主题目录命名为 `YYYY-MM-DD-中文功能名`。
- [x] 检查 `SPEC.md` / `PLAN.md` 齐全。
- [x] 检查内部相对链接有效。

## Final Verification

```bash
backend/.venv/bin/python -m pytest -v --timeout=60 \
  backend/tests/geo_generate/test_llm_retry.py \
  backend/tests/geo_generate/skeleton \
  backend/tests/geo_generate/test_article_generation_context.py \
  backend/tests/geo_generate/test_article_generation_prompt.py \
  backend/tests/geo_generate/test_article_generation_pipeline.py \
  backend/tests/geo_generate/test_optimization_reason_generator.py
```

```bash
backend/.venv/bin/alembic -c backend/alembic.ini heads
backend/.venv/bin/alembic -c backend/alembic.ini upgrade head --sql
```

```bash
git diff --check
codegraph status
codegraph sync
codegraph status
```

文档-only 修改阶段只需执行目录结构、内部链接、敏感信息、`git diff --check` 与最终 diff 检查；实施完成后再执行完整验证。
