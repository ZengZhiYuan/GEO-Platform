# geo_generate 中文运维日志补齐 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 按骨架/优化分析标杆，为 `geo_generate` 的 services/agents 补齐密度适中的全中文运维日志，覆盖异步主链路与同步写路径，不改 API/落库语义。

**Architecture:** 不引入统一 logging facade；各模块 `logging.getLogger(__name__)` + 固定中文前缀。异步流水线打「开始→认领→阶段→终态」；同步写打「受理/完成/副作用失败」；读路径与 API/repo 不加。存量英文日志原地中文化。用 `caplog` 做表征测试钉死关键句子。

**Tech Stack:** Python stdlib `logging`、pytest `caplog`、现有 Dramatiq Stub 与 geo_generate fixtures。

## Global Constraints

- 严格遵循 [SPEC.md](./SPEC.md) §3–§4（前缀、级别、禁止项、必打清单）。
- 后端 Python 一律 `backend/.venv/bin/python`；单次 pytest `--timeout=60`。
- 不修改 `api/*`、`repositories/*` 业务日志；不新建 `services/logging_*.py` 一类抽象。
- 日志不得包含 prompt/正文/密钥；失败优先 `exc_type=`。
- Commit 步骤仅在用户明确要求时执行。
- 可测日志行为走 Red-Green：先写 caplog 断言失败，再补 logger 调用。

---

## File map

| 文件 | 动作 | 职责 |
| --- | --- | --- |
| `backend/app/geo_generate/services/article_generation.py` | Modify | 流水线阶段中文日志 |
| `backend/app/geo_generate/services/articles.py` | Modify | 创建/投递日志 |
| `backend/app/geo_generate/services/knowledge.py` | Modify | AI 归纳 / rebuild 阶段日志 |
| `backend/app/geo_generate/services/materials.py` | Modify | 素材写路径日志 |
| `backend/app/geo_generate/services/vectorize.py` | Modify | 向量化中文日志 |
| `backend/app/geo_generate/services/knowledge_base.py` | Modify | 客户端日志中文化 |
| `backend/app/geo_generate/services/competitors.py` | Modify | 竞品写路径日志 |
| `backend/app/geo_generate/services/profile.py` | Modify | 英文→中文 |
| `backend/app/geo_generate/services/oss_confirmation.py` | Modify | 英文→中文 |
| `backend/app/geo_generate/services/llm.py` | Modify | 英文→中文 |
| `backend/app/geo_generate/services/assets.py` 等写入口 | Modify | 按 SPEC 补写操作点（若有吞异常/外部调用） |
| `backend/app/geo_generate/agents/skeleton_agent.py` | Modify | 组合级日志 |
| `backend/app/geo_generate/agents/playwright_runtime.py` | Modify | 启动/超时失败 |
| `backend/app/geo_generate/agents/fetch_tool.py` | Modify | 安全拒绝/失败边界 |
| `backend/app/geo_generate/services/skeleton_pipeline.py` | Modify | 仅修契约冲突（可选） |
| `backend/app/geo_generate/services/optimization_analysis.py` | Modify | 仅修契约冲突（可选） |
| `backend/tests/geo_generate/**` | Modify/Create | caplog 表征测试 |
| `docs/geo-generate/FEATURE_CHANGES.md` | Modify | 变更条目 |

---

### Task 1: 文章生成流水线日志 + caplog

**Files:**
- Modify: `backend/app/geo_generate/services/article_generation.py`
- Modify: `backend/app/geo_generate/services/articles.py`（`create_generated_articles` 投递路径）
- Test: 优先扩展现有文章生成测试（如 `backend/tests/geo_generate/**/test_article_generation*.py`）；若无合适文件则 Create `backend/tests/geo_generate/test_article_generation_logging.py`

**Interfaces:**
- Consumes: 现有 `run_article_generation(...) -> Literal["succeeded","failed","skipped"]`；`create_generated_articles`
- Produces: 无 API 变化；日志前缀 `[文章生成]`

**必打文案（允许语序微调，关键字必须可被 caplog 匹配）：**

```text
[文章生成] 开始执行 article_id=%s
[文章生成] 认领跳过 article_id=%s
[文章生成] 认领成功 article_id=%s project_id=%s
[文章生成] 上下文已加载 article_id=%s
[文章生成] LLM 调用重试 article_id=%s attempt=2
[文章生成] 终态 succeeded article_id=%s
[文章生成] 终态 failed article_id=%s stage=%s exc_type=%s
[文章生成] 批量创建受理 project_id=%s count=%s
[文章生成] 投递成功 article_id=%s 队列=article_generation
[文章生成] 投递失败 article_id=%s stage=dispatch exc_type=%s
```

- [x] **Step 1: 写失败 caplog 测试**（认领跳过 + 成功路径至少各一；投递成功一条）

```python
def test_run_article_generation_logs_claim_skip(caplog, ...):
    with caplog.at_level(logging.INFO):
        outcome = run_article_generation(session_factory=..., article_id=999999)
    assert outcome == "skipped"
    assert any("[文章生成] 认领跳过" in r.message for r in caplog.records)


def test_run_article_generation_logs_success_milestones(caplog, ...):
    # 使用现有 fake LLM fixture
    with caplog.at_level(logging.INFO):
        outcome = run_article_generation(...)
    assert outcome == "succeeded"
    joined = "\n".join(r.message for r in caplog.records)
    assert "[文章生成] 开始执行" in joined
    assert "[文章生成] 认领成功" in joined
    assert "[文章生成] 终态 succeeded" in joined
```

- [x] **Step 2: 跑测确认失败**

```bash
backend/.venv/bin/python -m pytest -q --timeout=60 \
  backend/tests/geo_generate/test_article_generation_logging.py
```

Expected: FAIL（无对应日志）

- [x] **Step 3: 最小实现** — 在 `run_article_generation` / `_generate_with_one_retry` / `create_generated_articles` 插入上述 logger 调用；`logger = logging.getLogger(__name__)`。

- [x] **Step 4: 跑测通过**；并跑相关文章生成既有用例：

```bash
backend/.venv/bin/python -m pytest -q --timeout=60 \
  backend/tests/geo_generate -k article_generation
```

Expected: PASS

- [x] **Step 5: Commit**（仅用户要求时）

```bash
git add backend/app/geo_generate/services/article_generation.py \
  backend/app/geo_generate/services/articles.py \
  backend/tests/geo_generate/test_article_generation_logging.py
git commit -m "$(cat <<'EOF'
feat(geo-generate): add Chinese ops logs for article generation

EOF
)"
```

---

### Task 2: 品牌知识 / 素材 / 向量化 / KB 客户端

**Files:**
- Modify: `backend/app/geo_generate/services/knowledge.py`
- Modify: `backend/app/geo_generate/services/materials.py`
- Modify: `backend/app/geo_generate/services/vectorize.py`
- Modify: `backend/app/geo_generate/services/knowledge_base.py`
- Test: 扩展现有 `backend/tests/geo_generate/**` 中 AI 归纳 / material / vectorize 测试；或 Create `backend/tests/geo_generate/test_knowledge_ops_logging.py`

**Interfaces:**
- Consumes: `execute_ai_summary`、`_execute_claimed_kb_rebuild` / `execute_material_deleted_rebuild`、`parse_material`、`execute_material_vectorize`、`KnowledgeBaseClient.ingest/delete`
- Produces: 前缀 `[品牌知识]` `[素材]` `[向量化]` `[知识库客户端]`

**必打文案示例：**

```text
[品牌知识] 开始执行 AI归纳 task_id=%s project_id=%s
[品牌知识] 认领跳过 task_id=%s
[品牌知识] 认领成功 task_id=%s
[品牌知识] LLM 归纳完成 task_id=%s
[品牌知识] 终态 succeeded|failed task_id=%s
[品牌知识] 开始执行 kb_rebuild task_id=%s project_id=%s
[素材] 创建受理 project_id=%s material_id=%s
[素材] 开始解析 material_id=%s
[素材] 解析完成 material_id=%s
[素材] 删除受理 material_id=%s
[向量化] 开始执行 material_id=%s task_id=%s
[向量化] 认领跳过 ...
[向量化] 终态 failed ... exc_type=%s
[知识库客户端] 上传成功 raw_id=%s resource_type=%s
[知识库客户端] 接口错误 step=%s status=%s code=%s
```

将 `vectorize.py` / `knowledge_base.py` 现有英文 `material_vectorize_failed` / `kb_ingest_ok` 等替换为上表中文，避免中英双轨。

- [x] **Step 1: 写失败 caplog 测试**（至少：AI 归纳或 rebuild 一条；`knowledge_base` ingest 成功中文一条；vectorize 失败 warning 中文一条）

- [x] **Step 2: 跑测确认失败**

```bash
backend/.venv/bin/python -m pytest -q --timeout=60 \
  backend/tests/geo_generate/test_knowledge_ops_logging.py
```

- [x] **Step 3: 实现日志点并中文化存量英文**

- [x] **Step 4: 跑测 + 相关回归**

```bash
backend/.venv/bin/python -m pytest -q --timeout=60 \
  backend/tests/geo_generate -k "knowledge or material or vectorize or kb_"
```

- [x] **Step 5: Commit**（仅用户要求时）

---

### Task 3: 竞品 / 品牌形象 / OSS / LLM 中文化与写路径

**Files:**
- Modify: `backend/app/geo_generate/services/competitors.py`
- Modify: `backend/app/geo_generate/services/profile.py`
- Modify: `backend/app/geo_generate/services/oss_confirmation.py`
- Modify: `backend/app/geo_generate/services/llm.py`
- Modify: `backend/app/geo_generate/services/assets.py`（及 images/links 等写入口，仅当存在吞异常或外部副作用时）
- Test: 扩展既有 competitors/profile 测试或 Create `backend/tests/geo_generate/test_competitor_ops_logging.py`

**必打文案示例：**

```text
[竞品] 开始生成别名 project_id=%s brand_name=%s
[竞品] 别名生成完成 project_id=%s count=%s
[竞品] 别名生成失败 project_id=%s exc_type=%s
[竞品] 同步关注完成 project_id=%s created=%s updated=%s skipped=%s
[竞品] 创建完成 project_id=%s competitor_brand_id=%s
[竞品] 更新完成 competitor_brand_id=%s
[竞品] 删除完成 competitor_brand_id=%s
[品牌形象] 旧 Logo OSS 删除失败 brand_id=%s oss_id=%s
[OSS] 已确认但数据库提交失败 biz_id=%s oss_id=%s
[LLM] 调用失败 ...（保留既有语义，改中文）
```

`list_competitors` / `get_competitor` **不加**成功 info。

- [x] **Step 1: 写/扩展 caplog 测试**（别名生成或 sync 完成一条；OSS 或 profile 中文 exception 文案一条）

- [x] **Step 2: 跑测确认失败**

- [x] **Step 3: 实现**

- [x] **Step 4: 回归**

```bash
backend/.venv/bin/python -m pytest -q --timeout=60 \
  backend/tests/geo_generate -k "competitor or profile or oss or llm"
```

- [x] **Step 5: Commit**（仅用户要求时）

---

### Task 4: Agent 抓取边界日志

**Files:**
- Modify: `backend/app/geo_generate/agents/skeleton_agent.py`
- Modify: `backend/app/geo_generate/agents/playwright_runtime.py`
- Modify: `backend/app/geo_generate/agents/fetch_tool.py`
- Test: 扩展骨架 agent / fetch 相关测试；或 Create `backend/tests/geo_generate/test_skeleton_agent_logging.py`

**必打文案示例：**

```text
[骨架Agent] 组合开始 run_id=%s domain=%s url_count=%s
[骨架Agent] 组合结束 run_id=%s domain=%s status=succeeded|skipped reason=%s
[骨架Agent] 步骤预算耗尽 run_id=%s domain=%s
[骨架Agent] Playwright 启动失败 exc_type=%s
[骨架Agent] 抓取拒绝 host=%s reason=%s
```

禁止：每轮 tool call info、HTML/markdown 正文。

- [x] **Step 1: 写失败 caplog 测试**（组合 skip 或 budget 一条即可）

- [x] **Step 2: 跑测确认失败**

- [x] **Step 3: 实现**

- [x] **Step 4: 回归**

```bash
backend/.venv/bin/python -m pytest -q --timeout=60 \
  backend/tests/geo_generate -k "skeleton_agent or fetch or playwright"
```

- [x] **Step 5: Commit**（仅用户要求时）

---

### Task 5: 契约扫尾 + FEATURE_CHANGES + 全量回归

**Files:**
- Modify: `backend/app/geo_generate/services/skeleton_pipeline.py`（仅当存在英文或与 SPEC 冲突的日志）
- Modify: `backend/app/geo_generate/services/optimization_analysis.py`（同上）
- Modify: `docs/geo-generate/FEATURE_CHANGES.md`

**扫尾检查命令：**

```bash
# 不应在 api/repositories 新增 logger
rg "logger\.(info|warning|error|exception)" backend/app/geo_generate/api backend/app/geo_generate/repositories || true

# 抽查残留英文业务句（人工审阅命中）
rg "logger\.(info|warning|error|exception)\(\s*\"[A-Za-z]" backend/app/geo_generate
```

FEATURE_CHANGES 条目模板：

```markdown
## 2026-08-11 geo_generate 中文运维日志补齐

### 变更摘要

按骨架/优化分析标杆，为文章生成、品牌知识、素材/向量化、竞品写路径与骨架 Agent 等补齐全中文运维日志；读接口与 API 层不加；不改变 API/落库语义。

### 影响范围

- 代码：`geo_generate/services/*`、`geo_generate/agents/*`（见主题 SPEC）
- 测试：caplog 表征测试
- 文档：本文件；`docs/geo-generate/2026-08-11-中文运维日志补齐/`
- API / 迁移 / 前端：无

### 验证方式

\`\`\`bash
backend/.venv/bin/python -m pytest -q --timeout=60 backend/tests/geo_generate
\`\`\`
```

- [x] **Step 1: 执行扫尾 rg，修复残留英文业务日志**

- [x] **Step 2: 追加 FEATURE_CHANGES**

- [x] **Step 3: 全量 geo_generate 回归**

```bash
backend/.venv/bin/python -m pytest -q --timeout=60 backend/tests/geo_generate
```

Expected: PASS

- [x] **Step 4: 若改动了 worker actor 断言，补跑**

```bash
backend/.venv/bin/python -m pytest -q --timeout=60 backend/tests/worker -k "skeleton or optimization or article_generation"
```

- [x] **Step 5: Commit**（仅用户要求时）

---

## Spec coverage（自检）

| SPEC 要求 | 对应 Task |
| --- | --- |
| 文章生成流水线 + 投递 | Task 1 |
| 品牌知识 / 素材 / 向量化 / KB 客户端 | Task 2 |
| 竞品 / profile / OSS / LLM / 资产写 | Task 3 |
| Agent 边界 | Task 4 |
| 骨架/优化仅修冲突；FEATURE_CHANGES；验收 rg | Task 5 |
| 不加 API/repo；禁止正文/密钥 | Global Constraints + 各 Task 文案 |
| 中文化存量英文 | Task 2–3、5 |

## 执行方式

Plan 已保存到 `docs/geo-generate/2026-08-11-中文运维日志补齐/PLAN.md`。

**1. Subagent-Driven（推荐）** — 每 Task 新开子代理，任务间复审
**2. Inline Execution** — 本会话按 Task 连续执行并设检查点

选哪种？
