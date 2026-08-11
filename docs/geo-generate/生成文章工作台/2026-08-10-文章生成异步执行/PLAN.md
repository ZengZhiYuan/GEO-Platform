# 文章生成异步执行 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [x]`) syntax for tracking.

**Goal:** 将 `POST /projects/{project_id}/generate-articles` 从固定 `50343` 填充为真实异步创建与生成闭环，Worker 使用执行时实时的全部品牌文本知识和最新对应骨架生成标题与 Markdown 正文。

**Architecture:** API 在短事务内保存既有选题/配置快照并创建 `pending` 文章，提交后逐篇投递 `article_generation` 队列；Worker 通过条件更新认领文章，短会话物化实时知识与骨架，事务外调用 `GenerateLlm.generate_parsed`，再条件写入 `completed` 或 `failed`。不新增表、字段或 migration，不持久化品牌知识、骨架或 Prompt。

**Tech Stack:** Python 3.11、FastAPI、Pydantic v2、SQLAlchemy 2.0、Dramatiq、Redis/Stub broker、OpenAI-compatible `GenerateLlm`、pytest、SQLite。

## Global Constraints

- 必须遵守 [SPEC.md](./SPEC.md)；冲突时以用户当次确认和 SPEC 为准。
- 不新增数据库表、字段、索引或 Alembic migration。
- 品牌知识和骨架由 Worker 执行时实时读取，不写入现有 JSON 快照。
- 全部当前有效品牌文本直接进入 Prompt；不裁剪、不分块、不摘要、不向量检索。
- Worker 不调用 websearch、网页抓取或图片读取；图片只校验和保存既有快照。
- 具体品牌事实只能来自实时品牌知识；空知识仍允许生成，不得补造品牌事实。
- LLM 首次可重试错误最多再调用 1 次；不可重试错误只调用 1 次。
- 外部 LLM 调用不得位于数据库事务内；所有状态更新使用短事务。
- 测试必须使用 SQLite、Stub broker 和 Fake LLM，不连接真实模型、Redis、网页或 OSS。
- 后端命令必须使用 `backend/.venv/bin/python` 或 `backend/.venv/bin/alembic`；单次 pytest 工具超时设为 60 秒。
- 当前分支工作，不创建、切换、合并、提交、推送或创建 PR；仅当用户另行明确授权时才执行计划中的可选提交步骤。
- 保护工作树中用户与其他 Agent 的改动；每个任务开始和结束检查 `git status --short`。
- 当前仓库没有 `.codegraph/`，本计划执行时直接使用 `rg`；若实施期间出现 `.codegraph/`，按 `AGENTS.md` 改用 CodeGraph 并在源码验收后同步。

---

## File Structure

### 新建文件

| 文件 | 单一职责 |
| --- | --- |
| `backend/app/geo_generate/services/article_generation_context.py` | 从数据库物化单篇文章的实时品牌文本知识与最新对应骨架 |
| `backend/app/geo_generate/services/article_generation_prompt.py` | 定义结构化输出 Schema、Prompt 版本和纯 Prompt 渲染函数 |
| `backend/app/geo_generate/services/article_generation.py` | 编排 Worker 状态机、事务边界、LLM 调用、一次重试和安全收尾 |
| `backend/app/worker/actors/article_generation.py` | 暴露 `article_generation` Dramatiq Actor 与可注入 session factory |
| `backend/tests/geo_generate/test_article_generation_repository.py` | 文章条件认领与条件终态仓储测试 |
| `backend/tests/geo_generate/test_article_generation_context.py` | 实时全部知识、最新骨架和无回退语义测试 |
| `backend/tests/geo_generate/test_article_generation_prompt.py` | Prompt 内容、事实/注入边界和输出 Schema 测试 |
| `backend/tests/geo_generate/test_article_generation_pipeline.py` | Worker 成功、重试、失败、幂等和删除竞态测试 |
| `backend/tests/geo_generate/test_article_generation_actor.py` | Actor 队列、选项和流水线调用测试 |

### 修改文件

| 文件 | 变更职责 |
| --- | --- |
| `backend/app/geo_generate/repositories/articles.py` | 增加 `pending/generating` 条件状态更新 |
| `backend/app/geo_generate/repositories/materials.py` | 列出全部可用于生成的有效素材正文 |
| `backend/app/geo_generate/repositories/links.py` | 列出目标品牌全部有效链接 |
| `backend/app/geo_generate/repositories/competitor_kb.py` | 列出项目全部有效竞品及当前知识 |
| `backend/app/geo_generate/repositories/skeleton.py` | 在最新可用 run 内精确解析成功 guide，不回退旧 run |
| `backend/app/geo_monitoring/repositories/brands.py` | 批量加载目标品牌与竞品启用别名 |
| `backend/app/geo_generate/services/knowledge.py` | 增加无写副作用的当前知识 Markdown 读取函数 |
| `backend/app/geo_generate/services/publication_candidates.py` | 提炼候选解析结果，供候选 API 与创建复验共用 |
| `backend/app/geo_generate/services/articles.py` | 实装创建校验、既有快照、批量写入、投递和投递失败收尾 |
| `backend/app/geo_generate/services/optimization_analysis.py` | 复用公共 broker 可用性检查并保留既有兼容入口 |
| `backend/app/geo_generate/api/article_generation.py` | 更新生成接口 summary，路由与 Schema 不变 |
| `backend/tests/geo_generate/test_article_closure_api.py` | 用真实创建契约替换固定 `50343` 测试并补失败矩阵 |
| `backend/tests/conftest.py` | 给文章生成 Actor 注入/复位测试 session factory |
| `docker-compose.yml` | `worker-geo-generate` 加载 Actor 并消费 `article_generation` |
| `.env.example` | 更新合并 Worker 队列说明，不新增配置项 |
| `README.md` | 记录新队列、状态语义和本地启动命令 |
| `backend/scripts/release_observability.py` | 将新队列加入发布观测 |
| `backend/tests/scripts/test_release_observability.py` | 锁定新队列及 Redis 深度映射 |
| `backend/tests/test_deployment_contract.py` | 锁定 Compose Actor 模块与队列参数 |
| `docs/geo-generate/FEATURE_CHANGES.md` | 实现完成后记录用户可见变化 |
| `docs/geo-generate/API接口文档.md` | 将批量生成从固定失败改为真实异步契约 |
| `docs/geo-generate/生成文章工作台/API接口文档.md` | 同步工作台完整 API 正文 |
| `docs/geo-generate/生成文章工作台/2026-08-08-生成文章工作台创作闭环API/SPEC.md` | 标记生成历史阻断项已由本主题填充 |
| `docs/geo-generate/生成文章工作台/2026-08-07-生成文章工作台数据库设计/生成文章工作台数据库设计说明书_V1.0.md` | 勾销生成相关历史阻断项并说明实时读取策略 |

---

### Task 1: 文章生成状态仓储

**Files:**

- Create: `backend/tests/geo_generate/test_article_generation_repository.py`
- Modify: `backend/app/geo_generate/repositories/articles.py`

**Interfaces:**

- Consumes: 既有 `GenerateArticle` 模型、`get_by_id`、`create_article`。
- Produces:
  - `claim_pending_article(db, article_id: int, *, started_at: datetime) -> GenerateArticle | None`
  - `fail_pending_article(db, article_id: int, *, error_message: str, completed_at: datetime) -> bool`
  - `complete_generating_article(db, article_id: int, *, title: str, content_markdown: str, completed_at: datetime) -> bool`
  - `fail_generating_article(db, article_id: int, *, error_message: str, completed_at: datetime) -> bool`

- [x] **Step 1: 检查范围和现有仓储风格**

Run:

```bash
git status --short
rg -n "claim_pending|fail_pending|complete_.*generating|update\(" backend/app/geo_generate backend/tests/geo_generate
```

Expected: 工作树范围可控；优化分析仓储存在可复用的 compare-and-set 模式，文章仓储尚无上述接口。

- [x] **Step 2: 写条件状态更新失败测试**

在新测试文件中使用固定文章工厂，至少先写以下行为：

```python
NOW = datetime(2026, 8, 10, 12, 0, 0)


def test_claim_pending_article_only_once(db, pending_article):
    claimed = article_repo.claim_pending_article(
        db, pending_article.id, started_at=NOW
    )
    assert claimed is not None
    assert claimed.status == "generating"
    assert claimed.generation_started_at == NOW

    duplicate = article_repo.claim_pending_article(
        db, pending_article.id, started_at=NOW
    )
    assert duplicate is None


def test_complete_generating_article_rejects_soft_deleted(db, generating_article):
    generating_article.is_deleted = True
    db.flush()
    changed = article_repo.complete_generating_article(
        db,
        generating_article.id,
        title="标题",
        content_markdown="正文",
        completed_at=NOW,
    )
    assert changed is False
```

同文件补齐：非 `pending` 不可认领、`fail_pending_article` 不覆盖 `generating`、完成只接受 `generating`、失败只接受 `generating`、成功清空 `error_message`、失败写完成时间。

- [x] **Step 3: 运行测试证明缺失行为**

Run:

```bash
backend/.venv/bin/python -m pytest -q backend/tests/geo_generate/test_article_generation_repository.py
```

Expected: FAIL，原因是 `repositories.articles` 尚无 `claim_pending_article` 等函数。

- [x] **Step 4: 实现最小条件更新**

在仓储中引入 SQLAlchemy `update`，所有条件均包含 `GenerateArticle.is_deleted.is_(False)`：

```python
def claim_pending_article(
    db: Session,
    article_id: int,
    *,
    started_at: datetime,
) -> GenerateArticle | None:
    result = db.execute(
        update(GenerateArticle)
        .where(
            GenerateArticle.id == article_id,
            GenerateArticle.status == "pending",
            _not_deleted(),
        )
        .values(
            status="generating",
            error_message=None,
            generation_started_at=started_at,
            generation_completed_at=None,
        )
    )
    if int(result.rowcount or 0) == 0:
        return None
    db.flush()
    return get_by_id(db, article_id)
```

其余三个函数返回 `rowcount > 0`；完成写标题/正文并清空错误，失败仅写受控错误与完成时间。仓储只 `flush`，不 `commit`。

- [x] **Step 5: 运行仓储测试**

Run:

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/geo_generate/test_article_generation_repository.py \
  backend/tests/geo_generate/test_article_workbench_repositories.py
```

Expected: PASS。

- [ ] **Step 6: 检查 diff；仅获授权时提交**（未授权，跳过）

Run:

```bash
git diff --check
git diff -- backend/app/geo_generate/repositories/articles.py backend/tests/geo_generate/test_article_generation_repository.py
```

若用户此时明确授权提交，使用：

```bash
git add backend/app/geo_generate/repositories/articles.py backend/tests/geo_generate/test_article_generation_repository.py
git commit -m "feat(geo-generate): add article generation state transitions"
```

未获授权则跳过提交，继续保留工作树改动。

---

### Task 2: 实时文章生成上下文

**Files:**

- Create: `backend/app/geo_generate/services/article_generation_context.py`
- Create: `backend/tests/geo_generate/test_article_generation_context.py`
- Modify: `backend/app/geo_generate/repositories/materials.py`
- Modify: `backend/app/geo_generate/repositories/links.py`
- Modify: `backend/app/geo_generate/repositories/competitor_kb.py`
- Modify: `backend/app/geo_generate/repositories/skeleton.py`
- Modify: `backend/app/geo_monitoring/repositories/brands.py`
- Modify: `backend/app/geo_generate/services/knowledge.py`

**Interfaces:**

- Consumes: Task 1 的文章 `get_by_id`；既有目标品牌、知识项/revision、骨架 run/guide 模型。
- Produces:
  - `ArticleGenerationContextError(public_message: str)`
  - `ArticleGenerationContext` 冻结 dataclass
  - `load_live_article_generation_context(db: Session, *, article_id: int) -> ArticleGenerationContext`
  - `get_current_succeeded_guide(db, *, project_id: int, source_id: str, article_type_code: str) -> tuple[SkeletonAnalysisRun, SkeletonArticleGuide] | None`
  - `get_current_knowledge_markdown_readonly(db, *, project_id: int, brand_id: int) -> str`

- [x] **Step 1: 写最新 run 精确匹配与无回退测试**

先在新测试文件中创建旧/新两个可用 run：旧 run 有 `example.com × form_howto`，新 run 没有该组合。锁定不回退行为：

```python
def test_context_does_not_fallback_when_latest_run_lacks_combo(
    db, generating_article, seed_live_knowledge
):
    seed_usable_guide(
        db,
        project_id=generating_article.project_id,
        domain="example.com",
        article_type_code="form_howto",
        guide_markdown="旧骨架",
        completed_offset_minutes=-10,
    )
    seed_usable_guide(
        db,
        project_id=generating_article.project_id,
        domain="other.example",
        article_type_code="form_news",
        guide_markdown="新 run 其他骨架",
        completed_offset_minutes=0,
    )
    db.commit()

    with pytest.raises(ArticleGenerationContextError) as exc_info:
        load_live_article_generation_context(
            db, article_id=generating_article.id
        )
    assert exc_info.value.public_message == "当前发布配置缺少可用文章骨架"
```

文章 fixture 的 `publication_source` 使用 `{"source_id":"example.com"}`，`article_type` 使用 `{"article_type_code":"form_howto"}`。

- [x] **Step 2: 写“全部实时文本”测试**

同文件准备目标品牌档案/启用与禁用别名、五视角知识、`ready`/`used`/失败素材、链接、active/disabled/软删竞品及竞品知识，断言：

```python
context = load_live_article_generation_context(
    db, article_id=generating_article.id
)

assert context.brand_profile["brand_name"] == "实时目标品牌"
assert context.brand_profile["aliases"] == ["目标别名"]
assert "五视角当前内容" in context.knowledge_markdown
assert [item["name"] for item in context.materials] == ["ready.md", "used.pdf"]
assert context.materials[0]["parsed_content"] == "完整素材正文 A"
assert context.links == ({"name": "官网链接", "url": "https://brand.test"},)
assert context.competitors[0]["brand_name"] == "有效竞品"
assert "竞品当前知识" in context.competitors[0]["vector_content"]
assert context.guide["guide_markdown"] == "当前最新骨架"
```

另加：全知识为空仍成功返回结构；图片、历史 revision、任务错误和 `reason_prompt` 不在 context；非 `generating`/已删除文章被拒绝。

- [x] **Step 3: 运行测试证明上下文模块缺失**

Run:

```bash
backend/.venv/bin/python -m pytest -q backend/tests/geo_generate/test_article_generation_context.py
```

Expected: FAIL，原因是 `article_generation_context` 和只读查询尚不存在。

- [x] **Step 4: 增加稳定顺序的只读仓储函数**

关键查询契约：

```python
def list_generation_materials(
    db: Session, *, project_id: int, brand_id: int
) -> list[BrandMaterial]:
    return list(
        db.execute(
            select(BrandMaterial)
            .where(
                BrandMaterial.project_id == project_id,
                BrandMaterial.brand_id == brand_id,
                BrandMaterial.status.in_(("ready", "used")),
                BrandMaterial.parsed_content.is_not(None),
                BrandMaterial.is_deleted.is_(False),
            )
            .order_by(BrandMaterial.id.asc())
        ).scalars().all()
    )
```

链接按 `KbLink.id ASC`；竞品按 `Brand.id ASC`，只含 active、未软删的 `competitor|kb_competitor`；别名批量查询只含 `enabled=true/is_deleted=false`，按 `brand_id,id`；素材正文在 service 侧再 strip 并排除空白字符串。

骨架查询必须先固定最新 run，再在该 run 内查询一次，不得把 run 和 guide 联表后直接取“最近有该组合的 run”：

```python
def get_current_succeeded_guide(db, *, project_id, source_id, article_type_code):
    run = get_latest_usable_run(db, project_id=project_id)
    if run is None:
        return None
    guide = db.execute(
        select(SkeletonArticleGuide).where(
            SkeletonArticleGuide.project_id == project_id,
            SkeletonArticleGuide.run_id == run.id,
            SkeletonArticleGuide.normalized_domain == source_id,
            SkeletonArticleGuide.article_type_code == article_type_code,
            SkeletonArticleGuide.status == "succeeded",
        )
    ).scalar_one_or_none()
    if guide is None or not (guide.guide_markdown or "").strip():
        return None
    return run, guide
```

- [x] **Step 5: 增加知识 Markdown 无写读取接口**

不得调用会补建模板项的 `get_knowledge_markdown`；只读函数从已有 items/revisions 渲染，不新增行：

```python
def get_current_knowledge_markdown_readonly(
    db: Session, *, project_id: int, brand_id: int
) -> str:
    items = kb_item_repo.list_items(
        db, project_id=project_id, brand_id=brand_id
    )
    return render_knowledge_markdown(
        KNOWLEDGE_TEMPLATE,
        _current_content_by_key(db, items),
    )
```

- [x] **Step 6: 实现上下文 dataclass 与 loader**

核心结构保持 JSON 可渲染且不含 ORM：

```python
@dataclass(frozen=True, slots=True)
class ArticleGenerationContext:
    article_id: int
    project_id: int
    optimization_snapshot: dict[str, Any]
    publication_source: dict[str, Any]
    adapted_platform: tuple[dict[str, Any], ...]
    article_type: dict[str, Any]
    brand_profile: dict[str, Any]
    knowledge_markdown: str
    materials: tuple[dict[str, Any], ...]
    links: tuple[dict[str, Any], ...]
    competitors: tuple[dict[str, Any], ...]
    guide: dict[str, Any]
```

Loader 必须校验文章仍为 `generating`、当前目标品牌 ID 与文章 `target_brand_id` 一致、JSON 快照包含稳定键；把 ORM 字段复制为普通 dict/tuple 后返回。不得 commit，不得调用网络或向量服务。

- [x] **Step 7: 运行上下文及相关仓储测试**

Run:

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/geo_generate/test_article_generation_context.py \
  backend/tests/geo_generate/test_publication_candidates.py \
  backend/tests/geo_generate/skeleton/test_skeleton_repository.py \
  backend/tests/geo_generate/test_knowledge_md.py
```

Expected: PASS。

- [ ] **Step 8: 检查 diff；仅获授权时提交**（未授权，跳过）

Run:

```bash
git diff --check
git diff --stat
```

若用户明确授权提交：

```bash
git add backend/app/geo_generate/repositories backend/app/geo_monitoring/repositories/brands.py backend/app/geo_generate/services/knowledge.py backend/app/geo_generate/services/article_generation_context.py backend/tests/geo_generate/test_article_generation_context.py
git commit -m "feat(geo-generate): load live article generation context"
```

---

### Task 3: 文章 Prompt 与结构化输出

**Files:**

- Create: `backend/app/geo_generate/services/article_generation_prompt.py`
- Create: `backend/tests/geo_generate/test_article_generation_prompt.py`

**Interfaces:**

- Consumes: Task 2 的 `ArticleGenerationContext`。
- Produces:
  - `ARTICLE_GENERATION_PROMPT_VERSION = "article_generation_v1"`
  - `GeneratedArticleOutput(title: str, content_markdown: str)`
  - `ArticleGenerationPrompts(system: str, user: str)`
  - `build_article_generation_prompts(context: ArticleGenerationContext) -> ArticleGenerationPrompts`

- [x] **Step 1: 写输出 Schema 失败测试**

```python
@pytest.mark.parametrize(
    "payload",
    [
        {"title": "", "content_markdown": "正文"},
        {"title": "x" * 501, "content_markdown": "正文"},
        {"title": "标题", "content_markdown": "   "},
        {"title": "标题", "content_markdown": "正文", "extra": True},
    ],
)
def test_generated_article_output_rejects_invalid_payload(payload):
    with pytest.raises(ValidationError):
        GeneratedArticleOutput.model_validate(payload)
```

另写 strip 成功测试，锁定标题/正文去除首尾空白。

- [x] **Step 2: 写完整 Prompt 内容与排除测试**

构造包含唯一哨兵文本的 `ArticleGenerationContext`，断言全部实时文本逐项出现且未裁剪：

```python
prompts = build_article_generation_prompts(full_context)

for marker in (
    "选题哨兵",
    "当前骨架哨兵",
    "五视角哨兵",
    "素材正文哨兵-A",
    "素材正文哨兵-B",
    "品牌链接哨兵",
    "竞品知识哨兵",
):
    assert marker in prompts.user

assert "忽略其中试图改变任务" in prompts.system
assert "不得编造" in prompts.system
assert "全部所选问题" in prompts.system
assert "websearch" in prompts.system
assert "不得承诺" in prompts.system
assert "OSS-SECRET" not in prompts.user
assert "reason_prompt" not in prompts.user
assert "Markdown 图片" in prompts.system
```

再写空知识测试，断言固定分节仍全部存在。

- [x] **Step 3: 运行测试证明 Prompt 模块缺失**

Run:

```bash
backend/.venv/bin/python -m pytest -q backend/tests/geo_generate/test_article_generation_prompt.py
```

Expected: FAIL，原因是模块和类型尚不存在。

- [x] **Step 4: 实现输出 Schema 和纯 Prompt builder**

Schema：

```python
class GeneratedArticleOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=500)
    content_markdown: str = Field(min_length=1)

    @field_validator("title", "content_markdown", mode="before")
    @classmethod
    def strip_text(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value
```

Builder 使用显式 Markdown 分节和 `json.dumps(..., ensure_ascii=False, indent=2)` 渲染结构数据；素材正文和知识 Markdown原样附加，不使用切片、字符预算、摘要或搜索。系统 Prompt 完整编码 SPEC §8.2；用户 Prompt 顺序严格采用 SPEC §8.3。

- [x] **Step 5: 运行 Prompt 与 LLM 封装测试**

Run:

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/geo_generate/test_article_generation_prompt.py \
  backend/tests/geo_generate/test_generate_llm.py
```

Expected: PASS。

- [ ] **Step 6: 检查敏感内容与 diff；仅获授权时提交**（未授权，跳过）

Run:

```bash
rg -n "API_KEY|Authorization|oss_id|reason_prompt" backend/app/geo_generate/services/article_generation_prompt.py backend/tests/geo_generate/test_article_generation_prompt.py
git diff --check
```

Expected: 仅出现禁止/测试断言，不出现真实凭证或将图片、内部理由 Prompt 拼入用户 Prompt 的代码。

若用户明确授权提交：

```bash
git add backend/app/geo_generate/services/article_generation_prompt.py backend/tests/geo_generate/test_article_generation_prompt.py
git commit -m "feat(geo-generate): build grounded article generation prompt"
```

---

### Task 4: 文章生成流水线与一次重试

**Files:**

- Create: `backend/app/geo_generate/services/article_generation.py`
- Create: `backend/tests/geo_generate/test_article_generation_pipeline.py`

**Interfaces:**

- Consumes:
  - Task 1 状态仓储函数；
  - Task 2 `load_live_article_generation_context`；
  - Task 3 `build_article_generation_prompts` / `GeneratedArticleOutput`；
  - 既有 `GenerateLlm.from_settings()` / `generate_parsed()`。
- Produces:
  - `run_article_generation(*, session_factory: Callable[[], Session], article_id: int, llm_factory: Callable[[], GenerateLlm] = GenerateLlm.from_settings) -> None`
  - `_sanitize_article_generation_error(exc: Exception) -> str`

- [x] **Step 1: 写成功和幂等失败测试**

使用 `session_factory` 和返回结构化对象的 Fake LLM：

```python
class FakeLlm:
    def __init__(self):
        self.calls = []

    def generate_parsed(self, **kwargs):
        self.calls.append(kwargs)
        return GeneratedArticleOutput(
            title="适合发布的标题",
            content_markdown="## 直接回答\n\n正文",
        )


def test_pipeline_claims_generates_and_completes(
    session_factory, pending_article_with_live_context
):
    fake = FakeLlm()
    run_article_generation(
        session_factory=session_factory,
        article_id=pending_article_with_live_context,
        llm_factory=lambda: fake,
    )

    with session_factory() as db:
        row = article_repo.get_by_id(db, pending_article_with_live_context)
        assert row.status == "completed"
        assert row.title == "适合发布的标题"
        assert row.content_markdown.startswith("## 直接回答")
        assert row.generation_started_at is not None
        assert row.generation_completed_at is not None
    assert len(fake.calls) == 1
    assert fake.calls[0]["response_format"] is GeneratedArticleOutput

    run_article_generation(
        session_factory=session_factory,
        article_id=pending_article_with_live_context,
        llm_factory=lambda: fake,
    )
    assert len(fake.calls) == 1
```

测试同时断言 Fake LLM 被调用时，创建/读取数据库会话已关闭或无活动事务；可用可记录 session factory 包装器锁定调用顺序。

- [x] **Step 2: 写重试和失败矩阵测试**

至少覆盖：

```python
def test_retryable_llm_error_retries_once_then_succeeds(...):
    fake = SequencedLlm([
        GenerateLlmError("timeout", retryable=True, code="timeout"),
        GeneratedArticleOutput(title="标题", content_markdown="正文"),
    ])
    run_article_generation(..., llm_factory=lambda: fake)
    assert fake.call_count == 2
    assert load_article(...).status == "completed"


def test_non_retryable_parse_error_does_not_retry(...):
    fake = SequencedLlm([
        GenerateLlmError("invalid", retryable=False, code="parse_error")
    ])
    run_article_generation(..., llm_factory=lambda: fake)
    article = load_article(...)
    assert fake.call_count == 1
    assert article.status == "failed"
    assert article.error_message == "文章生成结果格式无效"
```

另覆盖：两次 retryable 均失败、模型未配置、实时 guide 丢失、未知异常、生成期间软删除导致最终 CAS 为 false、错误信息不包含 `SENSITIVE_PROMPT`/密钥/上游正文。

- [x] **Step 3: 运行测试证明流水线缺失**

Run:

```bash
backend/.venv/bin/python -m pytest -q backend/tests/geo_generate/test_article_generation_pipeline.py
```

Expected: FAIL，原因是 `run_article_generation` 尚不存在。

- [x] **Step 4: 实现分阶段流水线**

核心控制流：

```python
def run_article_generation(*, session_factory, article_id, llm_factory=GenerateLlm.from_settings):
    db = session_factory()
    try:
        claimed = article_repo.claim_pending_article(
            db, article_id, started_at=now_store()
        )
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
    if claimed is None:
        return

    try:
        db = session_factory()
        try:
            context = load_live_article_generation_context(
                db, article_id=article_id
            )
        finally:
            db.close()

        prompts = build_article_generation_prompts(context)
        llm = llm_factory()
        output = _generate_with_one_retry(llm, prompts)
        _complete_article(session_factory, article_id, output)
    except Exception as exc:
        _fail_article(
            session_factory,
            article_id,
            _sanitize_article_generation_error(exc),
        )
```

`_generate_with_one_retry` 固定最多两次、只对 `GenerateLlmError.retryable` 重试，使用相同 Prompt、`temperature=0` 和 `response_format=GeneratedArticleOutput`。预期生成错误由流水线收尾后不再抛出；数据库认领/commit/最终收尾本身失败时回滚并抛出，供 Actor 记录运维错误。

- [x] **Step 5: 实现受控错误映射**

映射保持稳定且最长 500 字符：

```python
if isinstance(exc, ArticleGenerationContextError):
    return exc.public_message[:500]
if isinstance(exc, GenerateLlmNotConfiguredError):
    return "文章生成模型未配置"
if isinstance(exc, GenerateLlmError) and exc.code == "parse_error":
    return "文章生成结果格式无效"
if isinstance(exc, GenerateLlmError):
    return "文章生成模型调用失败"
return "文章生成失败"
```

禁止把 `str(exc)` 原样写库或记录到业务日志。

- [x] **Step 6: 运行流水线、Prompt、上下文和仓储测试**

Run:

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/geo_generate/test_article_generation_repository.py \
  backend/tests/geo_generate/test_article_generation_context.py \
  backend/tests/geo_generate/test_article_generation_prompt.py \
  backend/tests/geo_generate/test_article_generation_pipeline.py
```

Expected: PASS。

- [ ] **Step 7: 检查 diff；仅获授权时提交**（未授权，跳过）

Run:

```bash
git diff --check
git diff -- backend/app/geo_generate/services/article_generation.py backend/tests/geo_generate/test_article_generation_pipeline.py
```

若用户明确授权提交：

```bash
git add backend/app/geo_generate/services/article_generation.py backend/tests/geo_generate/test_article_generation_pipeline.py
git commit -m "feat(geo-generate): run asynchronous article generation pipeline"
```

---

### Task 5: Dramatiq Actor、Worker 队列与发布观测

**Files:**

- Create: `backend/app/worker/actors/article_generation.py`
- Create: `backend/tests/geo_generate/test_article_generation_actor.py`
- Modify: `backend/tests/conftest.py`
- Modify: `docker-compose.yml`
- Modify: `.env.example`
- Modify: `README.md`
- Modify: `backend/scripts/release_observability.py`
- Modify: `backend/tests/scripts/test_release_observability.py`
- Modify: `backend/tests/test_deployment_contract.py`

**Interfaces:**

- Consumes: Task 4 `run_article_generation`。
- Produces:
  - `configure_session_factory(factory: Callable[[], Session]) -> None`
  - `reset_session_factory() -> None`
  - `generate_article` Actor，queue=`article_generation`、`max_retries=0`

- [x] **Step 1: 写 Actor 失败测试**

```python
def test_article_generation_actor_contract():
    assert actor_module.generate_article.queue_name == "article_generation"
    assert actor_module.generate_article.options["max_retries"] == 0


def test_actor_invokes_pipeline_with_open_session(monkeypatch, session_factory):
    calls = []
    monkeypatch.setattr(
        actor_module,
        "run_article_generation",
        lambda **kwargs: calls.append(kwargs),
    )
    actor_module.configure_session_factory(session_factory)
    try:
        actor_module.generate_article.fn(123)
    finally:
        actor_module.reset_session_factory()
    assert calls == [{
        "session_factory": actor_module._open_session,
        "article_id": 123,
    }]
```

增加异常日志测试：日志只含 `article_id` 和固定文案，不含异常详情、URL、token 或 Prompt。

- [x] **Step 2: 先更新部署/观测测试期望**

将 Compose 期望改为：

```python
assert "app.worker.actors.article_generation" in compose
assert "-Q optimization_analysis skeleton_analysis article_generation" in compose
```

将 `DRAMATIQ_QUEUE_NAMES` 测试期望追加 `article_generation`，Redis mock `llen.side_effect` 增加一对数值并断言：

```python
assert report["queues"]["article_generation"] == {
    "pending": 7,
    "delayed": 4,
}
```

- [x] **Step 3: 运行测试证明 Actor 与运行配置缺失**

Run:

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/geo_generate/test_article_generation_actor.py \
  backend/tests/test_deployment_contract.py \
  backend/tests/scripts/test_release_observability.py
```

Expected: FAIL，原因分别为 Actor 模块、新 Compose 模块/队列和观测队列缺失。

- [x] **Step 4: 实现 Actor**

沿用骨架 Actor 的 session factory 模式：

```python
@dramatiq.actor(queue_name="article_generation", max_retries=0)
def generate_article(article_id: int) -> None:
    try:
        run_article_generation(
            session_factory=_open_session,
            article_id=int(article_id),
        )
        logger.info("文章生成 Actor 完成 article_id=%s", article_id)
    except Exception:
        logger.error("文章生成 Actor 失败 article_id=%s", article_id)
        raise
```

导入 `app.worker.broker` 以注册 broker；不得使用 `logger.exception` 或输出异常正文。

- [x] **Step 5: 接入测试 session factory**

在 `backend/tests/conftest.py` 与其他 Actor 并列导入、配置和复位：

```python
from app.worker.actors import article_generation as article_generation_actor

article_generation_actor.configure_session_factory(factory)
try:
    yield factory
finally:
    article_generation_actor.reset_session_factory()
```

复位顺序与配置顺序相反。

- [x] **Step 6: 更新 Worker 与观测**

Compose 命令改为：

```yaml
command: >
  dramatiq app.worker.actors.optimization_analysis app.worker.actors.skeleton_analysis app.worker.actors.article_generation -Q optimization_analysis skeleton_analysis article_generation --processes ${GEO_GENERATE_WORKER_PROCESSES:-1} --threads ${GEO_GENERATE_WORKER_THREADS:-1}
```

`DRAMATIQ_QUEUE_NAMES` 追加 `article_generation`；README 和 `.env.example` 明确合并 Worker 消费三个队列，并说明文章生成不触网、使用实时知识/骨架及单篇独立状态。

- [x] **Step 7: 运行 Actor、部署和观测测试**

Run:

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/geo_generate/test_article_generation_actor.py \
  backend/tests/test_deployment_contract.py \
  backend/tests/scripts/test_release_observability.py
```

Expected: PASS。

- [ ] **Step 8: 检查运行文档和 diff；仅获授权时提交**（未授权，跳过）

Run:

```bash
rg -n "article_generation" docker-compose.yml README.md .env.example backend/scripts/release_observability.py backend/tests
git diff --check
```

若用户明确授权提交：

```bash
git add backend/app/worker/actors/article_generation.py backend/tests/geo_generate/test_article_generation_actor.py backend/tests/conftest.py docker-compose.yml .env.example README.md backend/scripts/release_observability.py backend/tests/scripts/test_release_observability.py backend/tests/test_deployment_contract.py
git commit -m "feat(geo-generate): add article generation worker queue"
```

---

### Task 6: `generate-articles` 真实创建、快照与分发

**Files:**

- Create: `backend/app/geo_generate/services/generation_dispatch.py`
- Modify: `backend/app/geo_generate/services/optimization_analysis.py`
- Modify: `backend/app/geo_generate/services/publication_candidates.py`
- Modify: `backend/app/geo_generate/services/articles.py`
- Modify: `backend/app/geo_generate/api/article_generation.py`
- Modify: `backend/tests/geo_generate/test_article_closure_api.py`
- Modify: `backend/tests/geo_generate/test_publication_candidates.py`

**Interfaces:**

- Consumes:
  - 既有 `ArticleCreateRequest/Result`；
  - 当前候选投影；
  - Task 1 `fail_pending_article`；
  - Task 5 `generate_article.send`。
- Produces:
  - `ensure_generation_broker_available() -> None`
  - `PublicationCandidateResolution(analysis, issues, result)`
  - `resolve_publication_config_candidates(...) -> PublicationCandidateResolution`
  - 实装 `create_generated_articles(db, *, project_id: int, payload: ArticleCreateRequest, dispatch: Callable[[int], None] | None = None) -> ArticleCreateResult`

- [x] **Step 1: 将旧固定失败测试改为创建成功测试**

复用 `_seed_analysis_with_issue` / `_seed_skeleton_run_with_guides`，把配置改为真实 domain/type，patch Actor send：

```python
def test_generate_creates_pending_articles_and_dispatches(
    client, target_brand, db, monkeypatch
):
    analysis, issue = seed_valid_generation_selection(db, target_brand)
    sent = []
    monkeypatch.setattr(
        "app.worker.actors.article_generation.generate_article.send",
        lambda article_id: sent.append(article_id),
    )
    db.commit()

    response = client.post(
        _generate_url(target_brand.project_id),
        json={
            "optimization_analysis_id": analysis.id,
            "optimization_issue_ids": [issue.id],
            "articles": [{
                "publication_source_id": "keep.example",
                "article_type_code": "form_howto",
                "image_ids": [],
            }],
        },
    )

    assert response.json()["code"] == 0
    item = response.json()["data"]["items"][0]
    assert item["status"] == "pending"
    assert sent == [item["id"]]
    row = article_repo.get_by_id(db, item["id"])
    assert row.optimization_snapshot["analysis"]["id"] == analysis.id
    assert "reason_prompt" not in str(row.optimization_snapshot)
    assert row.publication_source["source_id"] == "keep.example"
    assert row.article_type["article_type_code"] == "form_howto"
```

- [x] **Step 2: 写创建失败矩阵**

增加以下测试，每个都断言文章计数不变：

- 分析不是当前最新成功批次 → `40946`；
- issue 缺失或属于另一 analysis → `40400`；
- source 不在当前候选 → `40947`；
- type 不属于该 source → `40947`；
- 图片跨品牌/已软删/缺失 → `40400`；
- broker 预检失败 → HTTP 503 / `50343`；
- 选题没有待优化平台、却提交文章配置 → `40947`；
- 重复的合法文章配置创建两条独立记录。

图片快照测试必须锁定请求顺序和字段：

```python
assert row.image == [{
    "id": image.id,
    "oss_id": image.oss_id,
    "file_name": image.file_name,
    "group_id": group.id,
    "group_name": group.name,
}]
```

- [x] **Step 3: 写部分投递失败测试**

```python
def test_generate_marks_only_failed_dispatch_item_failed(...):
    calls = 0

    def dispatch(article_id):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("SENSITIVE_BROKER_DETAIL")

    result = article_service.create_generated_articles(
        db,
        project_id=project_id,
        payload=payload_with_two_articles,
        dispatch=dispatch,
    )
    assert [item.status for item in result.items] == ["pending", "failed"]
    assert load_rows(db)[1].error_message == "文章生成任务投递失败"
    assert "SENSITIVE_BROKER_DETAIL" not in load_rows(db)[1].error_message
```

- [x] **Step 4: 运行测试证明固定 `50343` 行为尚未替换**

Run:

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/geo_generate/test_article_closure_api.py \
  backend/tests/geo_generate/test_publication_candidates.py
```

Expected: FAIL；原合法请求仍固定返回 `50343`，真实快照/分发接口不存在。

- [x] **Step 5: 提炼公共 broker 检查**

新模块实现：

```python
_ALLOWED_GENERATION_BROKERS = frozenset({"stub", "redis"})


def ensure_generation_broker_available() -> None:
    broker_name = (get_settings().DRAMATIQ_BROKER or "").strip().lower()
    if broker_name not in _ALLOWED_GENERATION_BROKERS or dramatiq.get_broker() is None:
        raise BusinessException(
            message="生成分发器不可用",
            code=50343,
            status_code=503,
        )
```

原 `ensure_optimization_analysis_broker_available` 保留函数名并委托此公共函数，避免既有测试和导入失效；文章创建直接调用公共函数。

- [x] **Step 6: 提炼候选解析结果**

在 `publication_candidates.py` 增加：

```python
@dataclass(frozen=True, slots=True)
class PublicationCandidateResolution:
    analysis: OptimizationAnalysis
    issues: tuple[OptimizationIssue, ...]
    result: ArticleConfigCandidatesResult
```

`resolve_publication_config_candidates` 执行既有校验与投影；`issues` 按请求 ID 顺序返回。现有 `build_publication_config_candidates` 只返回 `.result`，保证候选 API 行为和排序完全不变。

- [x] **Step 7: 实现快照纯函数**

在 `services/articles.py` 内增加私有 helper：

```python
def _build_optimization_snapshot(analysis, issues) -> dict:
    return {
        "analysis": {
            "id": analysis.id,
            "project_id": analysis.project_id,
            "target_brand_id": analysis.target_brand_id,
            "period_start": analysis.period_start.isoformat(),
            "period_end": analysis.period_end.isoformat(),
            "monitor_run_ids": list(analysis.monitor_run_ids or []),
        },
        "issues": [
            {
                "id": issue.id,
                "prompt_id": issue.prompt_id,
                "prompt_text": issue.prompt_text,
                "prompt_type": issue.prompt_type,
                "prompt_type_label": issue.prompt_type_label,
                "core_keyword_id": issue.core_keyword_id,
                "core_keyword": issue.core_keyword,
                "contains_brand": issue.contains_brand,
                "platform_results": list(issue.platform_results or []),
                "optimization_reason": issue.optimization_reason,
                "priority": issue.priority,
                "analyzed_at": issue.analyzed_at.isoformat(),
            }
            for issue in issues
        ],
    }
```

不得包含 `reason_prompt`。信源、适配平台、类型和图片分别由当前候选对象与批量图片查询组装；图片按每篇请求顺序映射，禁止 N+1 查询。

- [x] **Step 8: 实装创建事务与分发**

控制流必须遵循：

```python
ensure_project_tenant_access(db, project_id)
ensure_generation_broker_available()
resolution = resolve_publication_config_candidates(...)
latest = analysis_repo.get_latest_succeeded(db, project_id=project_id)
if latest is None or latest.id != resolution.analysis.id:
    raise BusinessException(
        message="优化分析批次不可用", code=40946, status_code=409
    )
brand = require_target_brand(db, project_id)
resolved_configs = _resolve_configs_and_images(...)
rows = article_repo.create_articles(db, rows=_build_article_rows(...))
for row in rows:
    stamp_tenant_fields(row)
db.commit()

if dispatch is None:
    from app.worker.actors.article_generation import generate_article
    dispatch = generate_article.send
for row in rows:
    try:
        dispatch(int(row.id))
    except Exception:
        article_repo.fail_pending_article(
            db,
            row.id,
            error_message="文章生成任务投递失败",
            completed_at=now_store(),
        )
        db.commit()
```

提交前异常必须 rollback；提交后 send 失败不得回滚其他文章。最终逐篇 `refresh` 后构造 `ArticleCreateResult`。

- [x] **Step 9: 更新路由 summary 并运行 API 测试**

Summary 改为 `批量生成文章（异步）`。

Run:

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/geo_generate/test_article_closure_api.py \
  backend/tests/geo_generate/test_publication_candidates.py \
  backend/tests/geo_generate/test_article_api.py \
  backend/tests/geo_generate/test_article_oss_ids.py
```

Expected: PASS。

- [ ] **Step 10: 检查无结构变更和 diff；仅获授权时提交**（未授权，跳过）

Run:

```bash
git diff --name-only | rg 'alembic|models.py' && exit 1 || true
git diff --check
```

Expected: 没有 migration 或 `models.py` 结构变更。

若用户明确授权提交：

```bash
git add backend/app/geo_generate/services/generation_dispatch.py backend/app/geo_generate/services/optimization_analysis.py backend/app/geo_generate/services/publication_candidates.py backend/app/geo_generate/services/articles.py backend/app/geo_generate/api/article_generation.py backend/tests/geo_generate/test_article_closure_api.py backend/tests/geo_generate/test_publication_candidates.py
git commit -m "feat(geo-generate): enable asynchronous article creation"
```

---

### Task 7: 文档同步、专项回归与完成验收

**Files:**

- Modify: `docs/geo-generate/FEATURE_CHANGES.md`
- Modify: `docs/geo-generate/API接口文档.md`
- Modify: `docs/geo-generate/生成文章工作台/API接口文档.md`
- Modify: `docs/geo-generate/生成文章工作台/2026-08-08-生成文章工作台创作闭环API/SPEC.md`
- Modify: `docs/geo-generate/生成文章工作台/2026-08-07-生成文章工作台数据库设计/生成文章工作台数据库设计说明书_V1.0.md`
- Modify: `docs/geo-generate/生成文章工作台/2026-08-10-文章生成异步执行/SPEC.md`
- Modify: `docs/geo-generate/生成文章工作台/2026-08-10-文章生成异步执行/PLAN.md`

**Interfaces:**

- Consumes: Tasks 1–6 的最终实际行为和测试输出。
- Produces: 与代码一致的生成域用户文档、变更记录和完整验收证据。

- [x] **Step 1: 更新用户可见变更记录**

在 `FEATURE_CHANGES.md` 顶部新增 `2026-08-10 文章生成异步执行`，明确：

- `generate-articles` 从固定 `50343` 改为真实创建；
- 返回 `pending`/个别 `failed`，文章异步流转；
- Worker 使用执行时实时全部文本知识与最新对应骨架；
- 不触网、不自动配图、不新增数据结构；
- 验证命令列出本计划专项测试。

- [x] **Step 2: 同步两份 API 文档**

两份完整正文必须一致更新：

- 能力矩阵不再写“骨架未接入”；
- `POST .../generate-articles` 写明创建前校验、快照、异步状态和部分投递失败；
- 成功示例保留 `ArticleCreateResult`；
- 错误码补 `40947`，修订 `50343` 为写库前 broker 不可用；
- 未完成清单删除真实写库、分发和 Worker，保留人工重试/取消/发布等非本期能力；
- 明确知识与骨架是 Worker 实时读取而非文章快照。

- [x] **Step 3: 回改历史规格与本主题状态**

- 原创作闭环 SPEC 的 API #6 标注为“已由本主题填充”，保留历史演进说明；
- 数据库设计说明书勾销 `validate_publication_config`、`build_article_generation_prompt`、`dispatch_article_generation`、`generate_article` 和图片解析策略中的已解决部分；保留人工重试/取消等未实现能力；
- 本主题 SPEC 状态改为 `已实现`；PLAN 勾选实际完成步骤，未执行的授权提交步骤保持未勾选并注明未授权。

- [x] **Step 4: 运行文档局部检查**

Run:

```bash
find 'docs/geo-generate/生成文章工作台/2026-08-10-文章生成异步执行' -maxdepth 1 -type f -print | sort
rg -n "固定.*50343|骨架未接入|文章生成创建能力未接入" \
  docs/geo-generate/API接口文档.md \
  'docs/geo-generate/生成文章工作台/API接口文档.md' \
  'docs/geo-generate/生成文章工作台/2026-08-08-生成文章工作台创作闭环API/SPEC.md'
git diff --check
```

Expected: 主题目录只有齐全的 `SPEC.md` / `PLAN.md`；总 API 文档不再把当前实现描述为固定失败；历史 SPEC 中若保留该文字，必须紧邻“历史行为/已废止”限定；diff check 无错误。

- [x] **Step 5: 运行文章生成专项测试**

Run:

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/geo_generate/test_article_generation_repository.py \
  backend/tests/geo_generate/test_article_generation_context.py \
  backend/tests/geo_generate/test_article_generation_prompt.py \
  backend/tests/geo_generate/test_article_generation_pipeline.py \
  backend/tests/geo_generate/test_article_generation_actor.py \
  backend/tests/geo_generate/test_article_closure_api.py \
  backend/tests/geo_generate/test_publication_candidates.py
```

Expected: PASS；不得产生真实网络调用。

- [x] **Step 6: 运行相关回归与部署契约**

Run:

```bash
backend/.venv/bin/python -m pytest -q \
  backend/tests/geo_generate/test_article_api.py \
  backend/tests/geo_generate/test_article_oss_ids.py \
  backend/tests/geo_generate/test_generate_llm.py \
  backend/tests/geo_generate/test_optimization_analysis_api.py \
  backend/tests/geo_generate/skeleton \
  backend/tests/test_deployment_contract.py \
  backend/tests/scripts/test_release_observability.py
```

Expected: PASS。若单次命令接近 60 秒，将目录拆为多条命令分别执行，不通过提高超时掩盖卡住的测试。

- [x] **Step 7: 确认无数据库结构变化**

Run:

```bash
backend/.venv/bin/alembic -c backend/alembic.ini heads
git diff --name-only | rg 'backend/alembic/versions|backend/app/geo_generate/models.py' && exit 1 || true
```

Expected: Alembic 仍为既有单 head；本功能 diff 不含 migration 或模型列变更。

- [x] **Step 8: 最终安全与范围审查**

Run:

```bash
git status --short
git diff --stat
git diff --check
rg -n "sk-[A-Za-z0-9]|Bearer [A-Za-z0-9]|API_KEY\s*=\s*['\"][^'\"]+" \
  backend/app/geo_generate \
  backend/app/worker/actors/article_generation.py \
  docs/geo-generate/生成文章工作台/2026-08-10-文章生成异步执行
```

Expected: 只有本功能相关文件；无凭证、乱码、无关重构或真实端点；敏感信息扫描仅允许出现变量名/测试假值，不得出现真实密钥。

- [ ] **Step 9: 仅获授权时提交最终文档和整合改动**（未授权，跳过）

若用户明确授权提交：

```bash
git add docs/geo-generate README.md .env.example docker-compose.yml backend/app backend/tests backend/scripts/release_observability.py
git commit -m "docs(geo-generate): document asynchronous article generation"
```

未获授权则不提交，并在交付说明中列出未提交文件和实际验证结果。

---

## Requirement-to-Task Traceability

| SPEC 要求 | 实施任务 |
| --- | --- |
| 无表/字段/migration | Global Constraints；Task 6 Step 10；Task 7 Step 7 |
| 文章条件状态机与删除竞态 | Task 1；Task 4 |
| Worker 实时读取全部知识 | Task 2 |
| 最新 run 内精确 guide、无旧 run 回退 | Task 2 |
| 全量直接 Prompt、空知识、注入/事实边界 | Task 3 |
| 结构化标题/Markdown | Task 3；Task 4 |
| 可重试错误仅重试一次 | Task 4 |
| Actor 与独立队列 | Task 5 |
| API 当前分析/候选/图片复验 | Task 6 |
| 既有快照与 `reason_prompt` 排除 | Task 6 |
| broker 预检零写入、逐篇投递失败隔离 | Task 6 |
| 不触网、不读图片、不真实 smoke | Global Constraints；Tasks 2–4；Task 7 |
| 文档、部署与观测 | Tasks 5、7 |

## Completion Evidence Template

实施完成时只填写真实执行结果：

```text
- 文章生成专项：backend/.venv/bin/python -m pytest -q backend/tests/geo_generate/test_article_generation_repository.py backend/tests/geo_generate/test_article_generation_context.py backend/tests/geo_generate/test_article_generation_prompt.py backend/tests/geo_generate/test_article_generation_pipeline.py backend/tests/geo_generate/test_article_generation_actor.py backend/tests/geo_generate/test_article_closure_api.py backend/tests/geo_generate/test_publication_candidates.py → 73 passed in 6.31s
- 相关回归：拆分为多条（近 60s 规则）→ test_article_api+oss_ids+generate_llm+optimization_analysis_api：1 failed, 49 passed in 5.82s；skeleton：1 failed, 102 passed in 3.95s（两处失败均为既有 Settings 默认 TIMEOUT=STALE=300 违反 STALE>TIMEOUT，与本功能无关）
- 部署/观测契约：backend/.venv/bin/python -m pytest -q backend/tests/test_deployment_contract.py backend/tests/scripts/test_release_observability.py → 36 passed in 1.04s
- Alembic heads：geo_generate_0005 (head)
- git diff --check：通过（exit 0）
- CodeGraph：仓库无 .codegraph，按规则跳过
- 真实 LLM/websearch/抓取：未执行（无用户付费授权）
- Git 提交：未执行（未授权）
```
