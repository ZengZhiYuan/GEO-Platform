# 骨架 Agent 输出 Markdown Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Stage C 最终产出改为单份 Markdown，落库 `guide_markdown`，删除 JSON `guide` 与 `evidence_summary`，并去掉 LangGraph `response_format` 严格结构化输出。

**Architecture:** `create_react_agent` 不再传 `response_format`；台账完整性逻辑保持；成功时从 messages 抽取最后非空助手文本；空文允许一次修正后续跑。Pipeline 将文本写入新列；Alembic 删除旧列。

**Tech Stack:** LangGraph ReAct、ChatOpenAI、SQLAlchemy 2.0、Alembic、pytest。

## Global Constraints

- 决策以本目录 `SPEC.md` 为准（D1–D10）。
- `SKELETON_PROMPT_VERSION`：`1 → 2`。
- 后端 Python 一律 `backend/.venv/bin/python`；单次 pytest 建议 ≤60s。
- 文档落点：`docs/geo-generate/`；行为变更实施后写入 `FEATURE_CHANGES.md`。
- Commit 步骤仅在用户明确要求提交时执行（本计划仍列出可提交点，默认跳过）。
- 不改 Stage A/B、fetch 工具、发布候选过滤语义。

---

## File map

| 文件 | 动作 | 职责 |
| --- | --- | --- |
| `backend/app/geo_generate/agents/skeleton_prompts.py` | Modify | Prompt v2；MD 终稿；修正/续跑文案 |
| `backend/app/geo_generate/agents/skeleton_agent.py` | Modify | 去掉 `response_format`；MD 抽取；`ComboResult.markdown` |
| `backend/app/geo_generate/schemas/skeleton.py` | Delete | 原 `SkeletonAgentOutput` 树不再需要 |
| `backend/app/geo_generate/models.py` | Modify | `guide_markdown`；删 `guide`/`evidence_summary` |
| `backend/app/geo_generate/repositories/skeleton.py` | Modify | `insert_guides` 字段 |
| `backend/app/geo_generate/services/skeleton_pipeline.py` | Modify | `_guide_row` 写 `guide_markdown` |
| `backend/alembic/versions/20260810_****-geo_generate_0008_skeleton_guide_markdown.py` | Create | 加列 + 删旧列（`down_revision=geo_generate_0007`） |
| `backend/tests/geo_generate/skeleton/test_skeleton_schemas.py` | Delete | 随 schema 删除 |
| `backend/tests/geo_generate/skeleton/test_skeleton_agent.py` | Modify | MD 路径与 invalid_output |
| `backend/tests/geo_generate/skeleton/test_skeleton_pipeline.py` | Modify | 落库断言改 `guide_markdown` |
| `backend/tests/geo_generate/skeleton/test_skeleton_repository.py` | Modify | insert_guides 字段（若有） |
| `docs/geo-generate/生成文章工作台/2026-08-09-信源文章骨架分析/SPEC.md` | Modify | §7/§8 回改 + 指针 |
| `docs/geo-generate/FEATURE_CHANGES.md` | Modify | 实施完成后追加 |

---

### Task 1: Prompt v2（无 JSON schema）

**Files:**
- Modify: `backend/app/geo_generate/agents/skeleton_prompts.py`
- Test: `backend/tests/geo_generate/skeleton/test_skeleton_agent.py`（先改版本断言；完整 Agent 行为在 Task 2）

**Interfaces:**
- Produces: `SKELETON_PROMPT_VERSION == 2`；`build_system_prompt` / `build_user_prompt` / `build_missing_urls_prompt` / `build_invalid_output_prompt` 文案符合 SPEC §5。

- [ ] **Step 1: 写失败测试（版本与文案）**

在 `test_skeleton_agent.py` 将：

```python
assert SKELETON_PROMPT_VERSION == 1
```

改为期望 `2`，并新增：

```python
def test_system_prompt_asks_for_markdown_not_json():
    text = build_system_prompt(
        site_name="示例站",
        domain="example.com",
        article_type_name="攻略",
    )
    assert "Markdown" in text or "markdown" in text.lower()
    assert '"skeleton"' not in text
    assert "response_format" not in text


def test_invalid_output_prompt_asks_markdown_only():
    text = build_invalid_output_prompt()
    assert "Markdown" in text or "markdown" in text.lower()
    assert "JSON" in text or "json" in text.lower()
```

- [ ] **Step 2: 跑测确认失败**

Run:

```bash
cd backend && .venv/bin/python -m pytest -q \
  tests/geo_generate/skeleton/test_skeleton_agent.py::test_system_prompt_asks_for_markdown_not_json \
  tests/geo_generate/skeleton/test_skeleton_agent.py::test_invalid_output_prompt_asks_markdown_only \
  -k "PROMPT_VERSION or prompt"
```

（若原版本断言测试名不同，直接跑含 `SKELETON_PROMPT_VERSION` 的用例。）Expected: FAIL。

- [ ] **Step 3: 改 Prompt**

- `SKELETON_PROMPT_VERSION = 2`
- 按 SPEC §5.1 替换系统提示「输出 schema」段为 Markdown 终稿约定
- `build_user_prompt` 末尾改为要求 Markdown、禁止 JSON
- `build_missing_urls_prompt`：完成后给出 Markdown 终稿
- `build_invalid_output_prompt`：只输出完整 Markdown

- [ ] **Step 4: 跑测确认通过**

Run: 同上相关用例。Expected: PASS。

- [ ] **Step 5: Commit**（仅用户要求时）

```bash
git add backend/app/geo_generate/agents/skeleton_prompts.py \
  backend/tests/geo_generate/skeleton/test_skeleton_agent.py
git commit -m "$(cat <<'EOF'
feat(geo-generate): 骨架 Agent Prompt 改为 Markdown 终稿

EOF
)"
```

---

### Task 2: Agent 改为抽取 Markdown（TDD）

**Files:**
- Modify: `backend/app/geo_generate/agents/skeleton_agent.py`
- Modify: `backend/tests/geo_generate/skeleton/test_skeleton_agent.py`
- Delete: `backend/app/geo_generate/schemas/skeleton.py`（若无其它引用）
- Delete: `backend/tests/geo_generate/skeleton/test_skeleton_schemas.py`

**Interfaces:**
- Produces:

```python
@dataclass(frozen=True, slots=True)
class ComboResult:
    status: str
    skip_reason: str | None
    markdown: str | None
    fetch_summary: FetchSummary

def _extract_assistant_markdown(messages: list[Any]) -> str | None:
    """自后向前取最后非空助手文本；无则 None。"""
```

- `analyze_combo`：**不传** `response_format`
- 台账齐全且 `succeeded>=1` 且 markdown 非空 → `succeeded`
- markdown 空：一次修正后续跑；仍空 → `invalid_output`
- 抓取类 skip_reason 不变

- [ ] **Step 1: 改测试夹具为 Markdown**

将原 `structured_response=SkeletonAgentOutput...` 的 Fake graph 改为返回 messages，最后一条助手 content 为 MD 字符串，例如：

```python
MD_OK = "# 骨架分析\n\n- 共同特征：...\n"

def fake_graph_returning_markdown(md: str = MD_OK):
    async def ainvoke(state, config=None):
        return {
            "messages": [
                HumanMessage(content="user"),
                AIMessage(content=md),
            ]
        }
    return SimpleNamespace(ainvoke=ainvoke)
```

并全面替换断言：`result.output` → `result.markdown`；删除对 `SkeletonAgentOutput` / `valid_output_payload` 的依赖。

新增/改写用例（名称可微调）：

```python
async def test_analyze_combo_succeeds_with_markdown_from_last_ai_message():
    # fetch 全部成功（或 fake ledger 齐全且 succeeded>=1）
    result = await analyze_combo(...)
    assert result.status == "succeeded"
    assert result.markdown and result.markdown.startswith("#")


async def test_empty_markdown_retries_once_then_invalid_output():
    # 第一次返回空助手文本，第二次仍空
    assert result.status == "skipped"
    assert result.skip_reason == "invalid_output"


async def test_empty_markdown_recovers_on_correction():
    # 第一次空，第二次有 MD → succeeded
    assert result.status == "succeeded"
```

保留既有：`all_urls_fetch_failed`、`incomplete_fetch_attempts`、预算耗尽映射。

- [ ] **Step 2: 跑 Agent 测试确认失败**

Run:

```bash
cd backend && .venv/bin/python -m pytest -q tests/geo_generate/skeleton/test_skeleton_agent.py
```

Expected: FAIL（接口未改齐前）。

- [ ] **Step 3: 实现 Agent**

要点：

```python
graph = graph_factory(
    model=model,
    tools=[fetch_tool],
    prompt=build_system_prompt(...),
    # 无 response_format
)

# 台账齐全且 succeeded>=1 后：
md = _extract_assistant_markdown(last_result.get("messages") or [])
if md:
    return ComboResult(status="succeeded", skip_reason=None, markdown=md, ...)
# 一次 correction_used + build_invalid_output_prompt
# 仍空 → invalid_output
```

`_extract_assistant_markdown`：识别 `AIMessage` / `type=="ai"`；`content` 为 list 时拼接 text blocks。

删除对 `schemas.skeleton` 的 import；确认无其它引用后删除 `schemas/skeleton.py` 与 `test_skeleton_schemas.py`。

- [ ] **Step 4: 跑测确认通过**

Run:

```bash
cd backend && .venv/bin/python -m pytest -q tests/geo_generate/skeleton/test_skeleton_agent.py
```

Expected: PASS。

- [ ] **Step 5: Commit**（仅用户要求时）

```bash
git add backend/app/geo_generate/agents/skeleton_agent.py \
  backend/tests/geo_generate/skeleton/test_skeleton_agent.py \
  backend/app/geo_generate/schemas/skeleton.py \
  backend/tests/geo_generate/skeleton/test_skeleton_schemas.py
git commit -m "$(cat <<'EOF'
feat(geo-generate): 骨架 Agent 终稿改为 Markdown 抽取

EOF
)"
```

---

### Task 3: ORM + Migration（删旧列，加 `guide_markdown`）

**Files:**
- Modify: `backend/app/geo_generate/models.py`
- Create: `backend/alembic/versions/20260810_0039-geo_generate_0008_skeleton_guide_markdown.py`（序号以当时 heads 为准）

**Interfaces:**
- `SkeletonArticleGuide.guide_markdown: Mapped[str | None]`
- 移除 `guide`、`evidence_summary`

- [ ] **Step 1: 改 ORM**

```python
guide_markdown: Mapped[str | None] = mapped_column(Text)
# 删除 guide / evidence_summary 字段定义
```

- [ ] **Step 2: 写 migration**

```python
revision = "geo_generate_0008"
down_revision = "geo_generate_0007"  # 分类复用索引

def upgrade():
    op.add_column(
        "geo_skeleton_article_guide",
        sa.Column("guide_markdown", sa.Text(), nullable=True),
    )
    op.drop_column("geo_skeleton_article_guide", "guide")
    op.drop_column("geo_skeleton_article_guide", "evidence_summary")

def downgrade():
    op.add_column(..., "evidence_summary", sa.Text(), nullable=True)
    op.add_column(..., "guide", JSON_VALUE / JSON, nullable=True)
    op.drop_column(..., "guide_markdown")
```

`JSON_VALUE` 类型写法对齐 `geo_generate_0006` 原 migration。

- [ ] **Step 3: 校验 heads**

Run:

```bash
cd backend && .venv/bin/python -m alembic -c alembic.ini heads
```

Expected: 单一 head 含 `geo_generate_0008`。

- [ ] **Step 4: Commit**（仅用户要求时）

---

### Task 4: Repository + Pipeline 落库（TDD）

**Files:**
- Modify: `backend/app/geo_generate/repositories/skeleton.py`
- Modify: `backend/app/geo_generate/services/skeleton_pipeline.py`
- Modify: `backend/tests/geo_generate/skeleton/test_skeleton_pipeline.py`
- Modify: `backend/tests/geo_generate/skeleton/test_skeleton_repository.py`（若 insert 断言含旧字段）

**Interfaces:**
- `_guide_row`：`guide_markdown=result.markdown`（skipped 时 `None`）
- `insert_guides` 接收含 `guide_markdown` 的 dict，不再含 `guide`/`evidence_summary`

- [ ] **Step 1: 改 pipeline 测试夹具**

```python
def _success_combo_result() -> ComboResult:
    return ComboResult(
        status="succeeded",
        skip_reason=None,
        markdown="# 骨架\n\n内容",
        fetch_summary=FetchSummary(...),
    )
```

断言：

```python
guide = _load_only_guide(db, pending_run.id)
assert guide.guide_markdown.startswith("# 骨架")
assert guide.status == "succeeded"
# 无 guide / evidence_summary 属性
```

进度日志用例保持；不依赖旧 JSON。

- [ ] **Step 2: 跑 pipeline 测试确认失败**

Run:

```bash
cd backend && .venv/bin/python -m pytest -q tests/geo_generate/skeleton/test_skeleton_pipeline.py
```

Expected: FAIL。

- [ ] **Step 3: 最小实现**

```python
# _guide_row
guide_markdown = result.markdown if result.status == "succeeded" else None
return {
    ...
    "guide_markdown": guide_markdown,
    # 无 guide / evidence_summary
}
```

同步 `insert_guides` 与 repository 测试造数。

- [ ] **Step 4: 跑骨架测试包**

Run:

```bash
cd backend && .venv/bin/python -m pytest -q tests/geo_generate/skeleton
```

Expected: PASS。

- [ ] **Step 5: Commit**（仅用户要求时）

---

### Task 5: 文档回改与 FEATURE_CHANGES

**Files:**
- Modify: `docs/geo-generate/生成文章工作台/2026-08-09-信源文章骨架分析/SPEC.md`
- Modify: `docs/geo-generate/FEATURE_CHANGES.md`
- Modify: 本目录 `SPEC.md` 状态 → 已实施（实施完成后）

- [ ] **Step 1: 回改骨架分析 SPEC**

- §7.1：删除 `response_format=SkeletonAgentOutput`，改为 Markdown 终稿抽取
- §7.3：替换输出 schema 为 SPEC §5.1 文本
- §7.5：成功条件改为非空 Markdown；`invalid_output` 对应空文
- §8.3：`guide`/`evidence_summary` → `guide_markdown`
- 增加决策指针：输出形态见 `2026-08-10-骨架Agent输出Markdown`

- [ ] **Step 2: FEATURE_CHANGES**

追加条目：摘要（Stage C 改 MD、删 JSON 列）、影响范围、验证方式（skeleton 测试 + 手工跑 script 看 `guide_markdown`）。

- [ ] **Step 3: 局部目录检查**

确认主题目录命名、`SPEC.md`/`PLAN.md` 齐全、内部链接有效。

- [ ] **Step 4: Commit**（仅用户要求时）

---

## Spec coverage checklist

| SPEC 项 | Task |
| --- | --- |
| D1/D2/D5 Prompt 与无 JSON | Task 1–2 |
| D4/D9 删旧列 + `guide_markdown` | Task 3–4 |
| D6 抓取 skip 语义不变 | Task 2 保留用例 |
| D7 空文一次修正 → invalid_output | Task 2 |
| D8 prompt_version=2 | Task 1 |
| D10 不改 A/B/UI | 无任务触碰 |
| 文档回改 | Task 5 |

## 执行方式

文档已就绪。可选：

1. **Subagent-Driven（推荐）** — 每 Task 新开 subagent，任务间复核  
2. **本会话 Inline** — 按 Task 顺序在本对话直接改代码  

要我从哪一种开始实施？
