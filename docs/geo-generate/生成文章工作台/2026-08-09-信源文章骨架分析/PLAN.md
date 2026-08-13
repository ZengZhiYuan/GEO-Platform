# 信源文章骨架分析 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 按 project 与时间窗口分析被 AI 引用的 Top N 信源，将 URL 分类到 12 类文章类型，由 LangGraph ReAct Agent 逐条调用两级抓取工具，产出可审计的「信源 × 类型」候选文章骨架。

**Architecture:** 四阶段流水线（引用聚合 → LLM 分类 → LangGraph ReAct Agent 分析 → 落库）由 `services/skeleton_pipeline.py` 编排。Agent 使用 `langgraph.prebuilt.create_react_agent` + `langchain_openai.ChatOpenAI`，服务端抓取台账追踪全部白名单 URL；单 URL 依次执行 `httpx HTML → Trafilatura`、`Playwright/Chromium → page.content() → Trafilatura`，两级失败才跳过。LLM/HTTP/Chromium 不在数据库长事务内，单组合失败不中断其他组合。

**Tech Stack:** SQLAlchemy 2.0 + Alembic、LangGraph `create_react_agent`、`langchain-openai` `ChatOpenAI`、httpx + Trafilatura + Playwright/Chromium、Dramatiq、pytest + SQLite + Fake LangChain chat model + `httpx.MockTransport` + Fake Playwright runtime。

## Global Constraints

- 规格唯一真源：[SPEC.md](./SPEC.md)；任何实现与 SPEC 冲突时停止并修订实施方案，不得以 PLAN 覆盖 SPEC。
- 禁止绕过 LangGraph 编排另建平行的 tool-calling 循环；模型访问统一收口到 `ChatOpenAI`。
- Agent 必须使用 `langgraph.prebuilt.create_react_agent` 和 `langchain_openai.ChatOpenAI`，结构化输出使用 `response_format=SkeletonAgentOutput`。
- 每个组合的全部 URL 都必须被尝试，不设抓取成功率门槛；服务端台账是 attempted/succeeded/skipped 的唯一事实源。
- 单 URL 主路径为 httpx 获取原始 HTML 后 Trafilatura 抽取；失败时使用 Chromium 渲染、`page.content()` 获取完整 HTML，再交给 Trafilatura。
- 两级失败只跳过当前 URL；至少一个 URL 成功则可生成骨架，全部 URL 失败才跳过组合。
- `fetch_url` 只允许当前组合白名单 URL；httpx 重定向与 Playwright 主文档/子资源均必须通过 SSRF 校验。
- 同 URL 使用 single-flight + 台账缓存；并发重复调用只触网一次。
- 单 run 复用一个 Chromium 进程，单 URL 使用独立非持久化 BrowserContext，并发上限默认 3；资源在 `finally` 中关闭。
- Agent 提前结束且存在未尝试 URL 时，携带未尝试清单继续 LangGraph 运行；`AGENT_MAX_STEPS=100` 是整个组合的累计模型调用上限，续跑不重置。
- 网页内容、标题和引用片段是不可信数据，不得修改系统指令、白名单、工具范围或输出 schema。
- 新表无 ForeignKey / relationship，JSON 用 `JSON_VALUE`；三张表的 `tenant_id` 均从 `MonitorProject` 快照写入。
- run 使用 `pending → running` 条件更新抢占执行权；重复 actor 消息不得重复调用外部服务。
- 全部分类失败必须 `failed`；部分分类失败或组合跳过且存在成功组合时必须 `partial_success`。
- 不实现 scheduler/API/CLI 触发；但必须交付可消费 `skeleton_analysis` 队列的 Worker 部署。
- 所有 Python/pytest/alembic/pip 命令使用 `backend/.venv/bin/*`；测试最长 60s，不触网、不调用真实 LLM。
- 未经用户明确授权，实施时不执行任何 `git commit`；下文提交步骤仅是获权后的可选检查点。

---

## Task 1: 12 类文章类型常量

**Files:**
- Create: `backend/app/geo_generate/article_types.py`
- Create: `backend/tests/geo_generate/skeleton/__init__.py`
- Test: `backend/tests/geo_generate/skeleton/test_article_types.py`

**Interfaces:**
- Produces: `SkeletonArticleType(code, name, description)`、`SKELETON_ARTICLE_TYPES`、`SKELETON_ARTICLE_TYPE_CODES`、`get_skeleton_article_type(code)`。

- [ ] **Step 1: 写失败测试**

```python
from app.geo_generate.article_types import (
    SKELETON_ARTICLE_TYPE_CODES,
    SKELETON_ARTICLE_TYPES,
    get_skeleton_article_type,
)

EXPECTED = [
    ("form_howto", "攻略类"),
    ("form_explainer", "科普解释类"),
    ("form_ranked_list", "排名类"),
    ("form_roundup", "盘点推荐类"),
    ("form_compare", "对比类"),
    ("form_review", "评测体验类"),
    ("form_faq", "问答类"),
    ("form_news", "资讯报道类"),
    ("form_notice", "公告通知类"),
    ("form_product_spec", "产品服务详情类"),
    ("form_case", "案例叙事类"),
    ("form_opinion", "观点分析类"),
]

def test_article_type_catalog_matches_spec():
    assert [(item.code, item.name) for item in SKELETON_ARTICLE_TYPES] == EXPECTED
    assert SKELETON_ARTICLE_TYPE_CODES == frozenset(code for code, _ in EXPECTED)
    assert all(item.description.strip() for item in SKELETON_ARTICLE_TYPES)
    assert get_skeleton_article_type("form_howto").name == "攻略类"
    assert get_skeleton_article_type("unknown") is None
```

- [ ] **Step 2: 确认红灯**

Run: `backend/.venv/bin/python -m pytest backend/tests/geo_generate/skeleton/test_article_types.py -v`

Expected: `ModuleNotFoundError: app.geo_generate.article_types`。

- [ ] **Step 3: 最小实现**

```python
from dataclasses import dataclass

@dataclass(frozen=True)
class SkeletonArticleType:
    code: str
    name: str
    description: str

SKELETON_ARTICLE_TYPES: tuple[SkeletonArticleType, ...] = (
    SkeletonArticleType("form_howto", "攻略类", "面向「怎么做 / 怎么玩 / 怎么办」的实操指南，以步骤、路线、方法为主，如旅游攻略、使用教程、避坑指南"),
    SkeletonArticleType("form_explainer", "科普解释类", "解释概念、原理、背景知识，回答「是什么 / 为什么」，不以操作步骤为主"),
    SkeletonArticleType("form_ranked_list", "排名类", "有明确名次或榜单结构的内容，如 Top10、排行榜、十大 XX"),
    SkeletonArticleType("form_roundup", "盘点推荐类", "无严格名次的集合式盘点或推荐清单，如「值得去的 XX」「XX 合集」"),
    SkeletonArticleType("form_compare", "对比类", "两个及以上品牌 / 产品 / 方案的对比分析，如「A vs B」「XX 和 XX 哪个好」"),
    SkeletonArticleType("form_review", "评测体验类", "基于亲身体验或实测对单一对象的评价，如测评、开箱、体验记、住后感"),
    SkeletonArticleType("form_faq", "问答类", "问答结构内容，一问一答或 FAQ 汇总，含知乎式提问与回答页"),
    SkeletonArticleType("form_news", "资讯报道类", "具时效性的新闻报道、行业动态、事件进展"),
    SkeletonArticleType("form_notice", "公告通知类", "官方公告、通知、政策发布、营业 / 活动安排等正式告知"),
    SkeletonArticleType("form_product_spec", "产品服务详情类", "产品或服务的详情介绍页，如产品页、服务说明、价格 / 参数 / 预订页"),
    SkeletonArticleType("form_case", "案例叙事类", "以具体案例或个人经历叙事为主，如游记、案例复盘、故事分享"),
    SkeletonArticleType("form_opinion", "观点分析类", "作者观点、评论、趋势分析、行业洞察"),
)
SKELETON_ARTICLE_TYPE_CODES = frozenset(item.code for item in SKELETON_ARTICLE_TYPES)
_BY_CODE = {item.code: item for item in SKELETON_ARTICLE_TYPES}

def get_skeleton_article_type(code: str) -> SkeletonArticleType | None:
    return _BY_CODE.get(code)
```

描述字段以 SPEC 附录 A 为准；实现时若需调整标点，只允许做不改变分类语义的格式化。

- [ ] **Step 4: 确认绿灯**

Run: 同 Step 2。Expected: PASS。

- [ ] **Step 5: 可选提交检查点**

仅在用户明确授权后执行：`git add backend/app/geo_generate/article_types.py backend/tests/geo_generate/skeleton && git commit -m "feat(geo-generate): 新增骨架分析文章类型"`。

---

## Task 2: ORM 模型与 Alembic 迁移

**Files:**
- Modify: `backend/app/geo_generate/models.py`
- Create: `backend/alembic/versions/20260809_0037-geo_generate_0006_skeleton_analysis.py`
- Test: `backend/tests/geo_generate/skeleton/test_skeleton_models.py`

**Interfaces:**
- Produces: `SkeletonAnalysisRun`、`SkeletonUrlClassification`、`SkeletonArticleGuide`，字段与约束严格对齐 SPEC §8。

- [ ] **Step 1: 写失败测试**

```python
import pytest
from sqlalchemy.exc import IntegrityError
from app.geo_generate.models import (
    SkeletonAnalysisRun,
    SkeletonArticleGuide,
    SkeletonUrlClassification,
)

def test_run_has_classification_counters_and_tenant(db):
    row = SkeletonAnalysisRun(
        project_id=1, tenant_id=9,
        window_start=datetime(2026, 7, 9), window_end=datetime(2026, 8, 9),
        top_n=30,
    )
    db.add(row); db.commit(); db.refresh(row)
    assert row.status == "pending"
    assert row.url_total == row.url_classified == row.url_classification_failed == 0
    assert row.tenant_id == 9

def test_fetch_success_requires_method(db, skeleton_run):
    row = SkeletonUrlClassification(
        run_id=skeleton_run.id, project_id=1, tenant_id=9,
        normalized_domain="example.com", url="https://example.com/a",
        normalized_url="https://example.com/a", url_hash="a" * 64,
        citation_count=1, fetch_status="succeeded", fetch_method=None,
    )
    db.add(row)
    with pytest.raises(IntegrityError):
        db.commit()

def test_guide_unique_per_run_domain_type(db, skeleton_run):
    kwargs = dict(
        run_id=skeleton_run.id, project_id=1, tenant_id=9,
        normalized_domain="example.com", article_type_code="form_howto",
        article_type_name="攻略类", status="succeeded",
    )
    db.add(SkeletonArticleGuide(**kwargs)); db.commit()
    db.add(SkeletonArticleGuide(**kwargs))
    with pytest.raises(IntegrityError):
        db.commit()
```

- [ ] **Step 2: 确认红灯**

Run: `backend/.venv/bin/python -m pytest backend/tests/geo_generate/skeleton/test_skeleton_models.py -v`

Expected: 新 ORM 类导入失败。

- [ ] **Step 3: 实现三个 ORM**

`SkeletonAnalysisRun` 必须包含：

```python
project_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
status: Mapped[str] = mapped_column(String(20), default="pending", server_default="pending", nullable=False)
window_start: Mapped[datetime] = mapped_column(DateTime, nullable=False)
window_end: Mapped[datetime] = mapped_column(DateTime, nullable=False)
top_n: Mapped[int] = mapped_column(Integer, nullable=False)
params: Mapped[dict | None] = mapped_column(JSON_VALUE)
source_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
url_total: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
url_classified: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
url_classification_failed: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
combo_total: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
combo_succeeded: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
combo_skipped: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
error_message: Mapped[str | None] = mapped_column(Text)
started_at: Mapped[datetime | None] = mapped_column(DateTime)
completed_at: Mapped[datetime | None] = mapped_column(DateTime)
```

`SkeletonUrlClassification` 在原分类字段上增加：

```python
classification_prompt_version: Mapped[int] = mapped_column(Integer, default=1, server_default="1", nullable=False)
fetch_status: Mapped[str] = mapped_column(String(20), default="not_attempted", server_default="not_attempted", nullable=False)
fetch_method: Mapped[str | None] = mapped_column(String(20))
fetch_error: Mapped[str | None] = mapped_column(String(64))
```

添加 `fetch_status IN ('not_attempted','succeeded','skipped')` 和 `fetch_status != 'succeeded' OR fetch_method IS NOT NULL` CheckConstraint。

`SkeletonArticleGuide` 必须包含 `fetch_total/fetch_attempted/fetch_succeeded/fetch_skipped` 四个 INT 可空字段及 `fetch_method_counts` JSON，并保留 guide/evidence/model/prompt_version。

- [ ] **Step 4: 确认 ORM 绿灯**

Run: 同 Step 2。Expected: PASS。

- [ ] **Step 5: 写迁移并验证单头**

迁移 `revision="geo_generate_0006"`、`down_revision="geo_generate_0005"`；三表列、审计列、server default、Check/Unique/Index 必须与 ORM 一致。

Run:

```bash
backend/.venv/bin/alembic -c backend/alembic.ini heads
backend/.venv/bin/alembic -c backend/alembic.ini upgrade head --sql
```

Expected: 单头 `geo_generate_0006` 且 SQL 包含三张 `geo_skeleton_*` 表。

- [ ] **Step 6: 可选提交检查点**

仅获授权后提交 ORM、migration 和模型测试。

---

## Task 3: 仓储、run 抢占与抓取结果持久化

**Files:**
- Create: `backend/app/geo_generate/repositories/skeleton.py`
- Test: `backend/tests/geo_generate/skeleton/test_skeleton_repository.py`

**Interfaces:**
- Produces:
  - `create_run(db, *, project_id, tenant_id, window_start, window_end, top_n, params)`
  - `claim_pending_run(db, *, run_id, started_at) -> SkeletonAnalysisRun | None`
  - `bulk_insert_classifications(db, rows)`
  - `bulk_update_fetch_outcomes(db, *, run_id, outcomes)`
  - `insert_guides(db, rows)`
  - `finalize_run(db, run, *, status, counters, completed_at, error_message=None)`

- [ ] **Step 1: 写失败测试**

```python
def test_claim_pending_run_only_once(db, pending_skeleton_run):
    first = repo.claim_pending_run(db, run_id=pending_skeleton_run.id, started_at=NOW)
    db.commit()
    second = repo.claim_pending_run(db, run_id=pending_skeleton_run.id, started_at=NOW)
    assert first is not None
    assert second is None

def test_bulk_update_fetch_outcomes(db, classified_rows):
    repo.bulk_update_fetch_outcomes(
        db, run_id=classified_rows[0].run_id,
        outcomes=[repo.FetchOutcomeUpdate(
            url_hash=classified_rows[0].url_hash,
            status="succeeded", method="playwright", error=None,
        )],
    )
    db.commit(); db.refresh(classified_rows[0])
    assert classified_rows[0].fetch_status == "succeeded"
    assert classified_rows[0].fetch_method == "playwright"
```

- [ ] **Step 2: 确认红灯**

Run: `backend/.venv/bin/python -m pytest backend/tests/geo_generate/skeleton/test_skeleton_repository.py -v`

- [ ] **Step 3: 实现仓储**

`claim_pending_run` 必须用单条条件 UPDATE，不能先 SELECT 后无条件修改：

```python
result = db.execute(
    update(SkeletonAnalysisRun)
    .where(SkeletonAnalysisRun.id == run_id, SkeletonAnalysisRun.status == "pending")
    .values(status="running", started_at=started_at)
)
if result.rowcount != 1:
    return None
db.flush()
return db.get(SkeletonAnalysisRun, run_id)
```

`bulk_update_fetch_outcomes` 只更新同 `run_id + url_hash` 行，`status="succeeded"` 时必须带 method，`status="skipped"` 时必须带受控 error code。所有仓储函数不 commit，由 pipeline 控制短事务。

- [ ] **Step 4: 确认绿灯**

Run: 同 Step 2。Expected: PASS。

- [ ] **Step 5: 可选提交检查点**

仅获授权后提交仓储与测试。

---

## Task 4: Stage A 引用聚合

**Files:**
- Create: `backend/app/geo_generate/services/skeleton_citations.py`
- Test: `backend/tests/geo_generate/skeleton/test_skeleton_citations.py`

**Interfaces:**
- Produces: `CitedUrl`、`SourceGroup`、`load_top_source_groups(db, *, project_id, window_start, window_end, top_n)`。

- [ ] **Step 1: 写失败测试**

测试必须覆盖：半开窗口 `[start,end)`、`MonitorRun.is_deleted=false`、Observation `success + is_valid`、`is_citation=true`、Top N 并列按域名升序、URL 去重、title/site_name/quoted_text 按 citation id 稳定取样。

```python
def test_excludes_soft_deleted_and_window_end_runs(db, citation_seed):
    groups = load_top_source_groups(
        db, project_id=1, window_start=START, window_end=END, top_n=30,
    )
    assert [group.normalized_domain for group in groups] == ["inside.example"]

def test_same_url_aggregates_platform_counts_and_stable_samples(db, citation_seed):
    group = load_top_source_groups(db, project_id=1, window_start=START, window_end=END, top_n=30)[0]
    assert group.urls[0].citation_count == 2
    assert group.urls[0].ai_platform_counts == {"deepseek": 1, "doubao": 1}
    assert group.urls[0].quoted_texts == ["早期片段", "后续片段"]
```

- [ ] **Step 2: 确认红灯**

Run: `backend/.venv/bin/python -m pytest backend/tests/geo_generate/skeleton/test_skeleton_citations.py -v`

- [ ] **Step 3: 实现 SQL 侧 Top N 缩小后再物化明细**

使用 CTE 将 Run/Observation/Citation 联接与过滤放入同一查询范围，先 `GROUP BY domain_expr ORDER BY count DESC, domain ASC LIMIT top_n`，再只读取 Top N 域名的 URL 明细。禁止将窗口内全部 Citation 行先 `.all()` 到 Python 再取 Top N。

```python
domain_expr = func.coalesce(
    func.nullif(func.trim(ObservationCitation.normalized_domain), ""),
    func.nullif(func.trim(ObservationCitation.domain), ""),
)
base = (
    select(
        ObservationCitation.id.label("citation_id"), domain_expr.label("domain"),
        ObservationCitation.url, ObservationCitation.normalized_url,
        ObservationCitation.title, ObservationCitation.site_name,
        ObservationCitation.quoted_text, Observation.platform_code,
    )
    .join(Observation, ObservationCitation.observation_id == Observation.id)
    .join(MonitorRun, Observation.run_id == MonitorRun.id)
    .where(
        MonitorRun.project_id == project_id,
        MonitorRun.is_deleted.is_(False),
        MonitorRun.completed_at >= window_start,
        MonitorRun.completed_at < window_end,
        Observation.status == "success",
        Observation.is_valid.is_(True),
        ObservationCitation.is_citation.is_(True),
        domain_expr.is_not(None),
    )
).cte("eligible_citations")
```

- [ ] **Step 4: 确认绿灯**

Run: 同 Step 2。Expected: PASS。

- [ ] **Step 5: 可选提交检查点**

仅获授权后提交 Stage A 与测试。

---

## Task 5: Stage B URL 文章类型分类

**Files:**
- Create: `backend/app/geo_generate/services/skeleton_classification.py`
- Test: `backend/tests/geo_generate/skeleton/test_skeleton_classification.py`

**Interfaces:**
- Consumes: `GenerateLlm.generate_text`、`SourceGroup`、`SKELETON_ARTICLE_TYPES`。
- Produces: `CLASSIFICATION_PROMPT_VERSION = 1`、`classify_source_urls(llm, *, source, batch_size) -> dict[str, str | None]`。

- [ ] **Step 1: 写失败测试**

```python
def test_classifies_in_batches_with_exact_indexes():
    llm = FakeLlm([valid_response_for([CODE_A, CODE_B]), valid_response_for([CODE_A])])
    result = classify_source_urls(llm, source=source_with_three_urls(), batch_size=2)
    assert len(llm.calls) == 2
    assert list(result.values()) == [CODE_A, CODE_B, CODE_A]

def test_invalid_output_corrects_once_then_returns_none():
    llm = FakeLlm(['{"classifications": []}', '{"classifications": []}'])
    result = classify_source_urls(llm, source=source_with_one_url(), batch_size=20)
    assert list(result.values()) == [None]

def test_retryable_transport_error_retries_once():
    llm = FakeLlm([GenerateLlmError("rate", retryable=True), valid_response_for([CODE_A])])
    assert list(classify_source_urls(llm, source=source_with_one_url(), batch_size=20).values()) == [CODE_A]
```

- [ ] **Step 2: 确认红灯**

Run: `backend/.venv/bin/python -m pytest backend/tests/geo_generate/skeleton/test_skeleton_classification.py -v`

- [ ] **Step 3: 实现分类**

按 URL 顺序使用 0-based index；严格校验 index 齐全不重复和 code 白名单。非法输出携带首次完整输出修正一次；retryable 基础设施错误原 Prompt 重试一次。所有失败仅返回 `None`，不伪造类型。

- [ ] **Step 4: 确认绿灯**

Run: 同 Step 2。Expected: PASS。

- [ ] **Step 5: 可选提交检查点**

仅获授权后提交 Stage B 与测试。

---

## Task 6: URL 安全策略与抓取台账

**Files:**
- Create: `backend/app/geo_generate/agents/__init__.py`
- Create: `backend/app/geo_generate/agents/fetch_security.py`
- Create: `backend/app/geo_generate/agents/fetch_tool.py`
- Test: `backend/tests/geo_generate/skeleton/test_fetch_security.py`
- Test: `backend/tests/geo_generate/skeleton/test_fetch_ledger.py`

**Interfaces:**
- Produces:
  - `FetchSecurityError(code)`
  - `UrlSecurityPolicy(allowed_urls, resolver)`，`validate_allowed_url(url)`、`validate_network_target(url)`
  - `FetchOutcome(url, attempted, ok, method, title, text, primary_error, fallback_error)`
  - `FetchLedger(allowed_urls)`，`ensure_allowed(url)`、`get_or_fetch(url, fetch_once)`、`summary()`、`missing_urls()`、`outcomes()`

- [ ] **Step 1: 写 SSRF 和白名单失败测试**

```python
@pytest.mark.parametrize("url", [
    "http://127.0.0.1/a",
    "http://[::1]/a",
    "http://169.254.169.254/latest/meta-data",
    "http://10.0.0.8/a",
    "file:///etc/passwd",
])
async def test_rejects_non_public_targets(url):
    policy = UrlSecurityPolicy(allowed_urls={url}, resolver=fake_resolver_for(url))
    with pytest.raises(FetchSecurityError):
        await policy.validate_network_target(url)

async def test_rejects_url_outside_combo_allowlist():
    policy = UrlSecurityPolicy(allowed_urls={"https://example.com/a"}, resolver=public_resolver)
    with pytest.raises(FetchSecurityError) as exc:
        await policy.validate_allowed_url("https://example.com/b")
    assert exc.value.code == "not_allowed"

async def test_redirect_target_is_revalidated():
    policy = UrlSecurityPolicy(allowed_urls={"https://example.com/a"}, resolver=resolver_public_then_private)
    with pytest.raises(FetchSecurityError):
        await policy.validate_network_target("http://internal.example/next")
```

- [ ] **Step 2: 写 single-flight 台账失败测试**

```python
async def test_concurrent_duplicate_url_fetches_once():
    calls = 0
    async def fetch_once(url):
        nonlocal calls
        calls += 1
        await asyncio.sleep(0)
        return FetchOutcome.success(url=url, method="trafilatura", text="body")
    ledger = FetchLedger({"https://example.com/a"})
    first, second = await asyncio.gather(
        ledger.get_or_fetch("https://example.com/a", fetch_once),
        ledger.get_or_fetch("https://example.com/a", fetch_once),
    )
    assert calls == 1
    assert first == second
    assert ledger.summary().attempted == 1
```

- [ ] **Step 3: 确认红灯**

Run: `backend/.venv/bin/python -m pytest backend/tests/geo_generate/skeleton/test_fetch_security.py backend/tests/geo_generate/skeleton/test_fetch_ledger.py -v`

- [ ] **Step 4: 实现安全策略**

```python
_BLOCKED = (
    ipaddress.ip_network("0.0.0.0/8"), ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("127.0.0.0/8"), ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("172.16.0.0/12"), ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("::1/128"), ipaddress.ip_network("fc00::/7"),
    ipaddress.ip_network("fe80::/10"),
)

def _is_public_address(value: str) -> bool:
    address = ipaddress.ip_address(value)
    return not any(address in network for network in _BLOCKED) and address.is_global
```

URL 必须无 userinfo，scheme 仅 http/https，host 非空；DNS 所有 A/AAAA 结果均必须为 public。httpx 不得自动跟随重定向，每个 Location 必须重新调用安全策略。

- [ ] **Step 5: 实现台账 single-flight**

`FetchLedger` 内部维护 `dict[url, asyncio.Task[FetchOutcome]]`；`ensure_allowed()` 在创建 task 前做精确白名单校验，首个合法调用创建 task 并立即计入 attempted，后续调用 await 同一 task。受控网络/解析/安全失败必须规范化为 `FetchOutcome.failure` 并保留在台账；`missing_urls()` 只返回从未创建 task 的白名单 URL；非白名单调用不改变台账。

- [ ] **Step 6: 确认绿灯**

Run: 同 Step 3。Expected: PASS。

- [ ] **Step 7: 可选提交检查点**

仅获授权后提交安全策略、台账与测试。

---

## Task 7: Trafilatura 主路径与 Playwright 回退

**Files:**
- Modify: `backend/requirements.txt`
- Create: `backend/app/geo_generate/agents/playwright_runtime.py`
- Modify: `backend/app/geo_generate/agents/fetch_tool.py`
- Test: `backend/tests/geo_generate/skeleton/test_tiered_fetch_tool.py`
- Test: `backend/tests/geo_generate/skeleton/test_playwright_runtime.py`

**Interfaces:**
- Produces:
  - `PlaywrightRuntime(timeout_seconds, concurrency, executable_path, max_html_bytes, security_policy)`
  - `async render_html(url) -> RenderedPage`
  - `TieredUrlFetcher(http_client, extractor, playwright_runtime, security_policy).fetch_once(url) -> FetchOutcome`
  - `build_fetch_tool(ledger, fetcher)` 返回 LangChain `@tool` `fetch_url`

- [ ] **Step 1: 增加依赖**

`backend/requirements.txt` 在 Agent/采集依赖区增加：

```text
trafilatura>=1.9,<3
langchain-openai>=1,<2
```

Playwright 保留仓库已有的 `playwright==1.61.0`，不添加第二个版本声明，不在运行时执行 `playwright install`。

- [ ] **Step 2: 写两级抓取失败测试**

```python
async def test_raw_html_trafilatura_success_does_not_start_playwright():
    fetcher = make_fetcher(raw_html="<article>原始正文</article>", extractor=lambda _: "原始正文")
    result = await fetcher.fetch_once("https://example.com/a")
    assert result.ok is True and result.method == "trafilatura"
    assert fetcher.playwright.calls == 0

async def test_empty_primary_extraction_uses_rendered_html_then_trafilatura():
    extractor = ScriptedExtractor([None, "渲染后正文"])
    runtime = FakePlaywrightRuntime(rendered_html="<article>渲染后正文</article>")
    result = await make_fetcher(extractor=extractor, playwright=runtime).fetch_once("https://example.com/a")
    assert runtime.page_content_called is True
    assert result.ok is True and result.method == "playwright"

async def test_both_levels_fail_skips_url():
    result = await make_fetcher(raw_error="timeout", playwright_error="playwright_timeout").fetch_once("https://example.com/a")
    assert result.ok is False and result.method is None
    assert result.primary_error == "timeout"
    assert result.fallback_error == "playwright_timeout"
```

- [ ] **Step 3: 写 Chromium 生命周期失败测试**

```python
async def test_runtime_reuses_browser_and_closes_context_per_url():
    runtime = PlaywrightRuntime(
        timeout_seconds=30,
        concurrency=2,
        executable_path=None,
        max_html_bytes=2_000_000,
        security_policy=allow_public_example,
        factory=fake_playwright_factory,
    )
    await runtime.render_html("https://example.com/a")
    await runtime.render_html("https://example.com/b")
    assert fake_playwright_factory.browser_launches == 1
    assert fake_playwright_factory.contexts_created == 2
    assert fake_playwright_factory.contexts_closed == 2
    await runtime.aclose()
    assert fake_playwright_factory.browser_closed is True

async def test_context_route_blocks_private_subresource():
    runtime = PlaywrightRuntime(
        timeout_seconds=30,
        concurrency=2,
        executable_path=None,
        max_html_bytes=2_000_000,
        security_policy=policy_rejecting_private,
        factory=fake_playwright_factory,
    )
    result = await runtime.render_html("https://example.com/a")
    assert "http://127.0.0.1/internal.js" in result.aborted_requests
```

- [ ] **Step 4: 确认红灯**

Run: `backend/.venv/bin/python -m pytest backend/tests/geo_generate/skeleton/test_tiered_fetch_tool.py backend/tests/geo_generate/skeleton/test_playwright_runtime.py -v`

- [ ] **Step 5: 实现 Playwright runtime**

```python
async def render_html(self, url: str) -> RenderedPage:
    await self._ensure_browser()
    async with self._semaphore:
        context = await self._browser.new_context(service_workers="block")
        try:
            await context.route("**/*", self._route_request)
            page = await context.new_page()
            response = await page.goto(url, wait_until="domcontentloaded", timeout=self._timeout_ms)
            if response is None or not 200 <= response.status < 300:
                raise PlaywrightFetchError("playwright_http_error")
            html = await page.content()
            if len(html.encode("utf-8")) > self._max_bytes:
                raise PlaywrightFetchError("rendered_html_too_large")
            return RenderedPage(final_url=page.url, title=await page.title(), html=html)
        finally:
            await context.close()
```

`_route_request` 必须对所有 URL 调用 `UrlSecurityPolicy.validate_network_target`；失败用 `route.abort()`，成功用 `route.continue_()`。生产同时依赖部署出站网络策略拦截内网，不将应用层校验视为唯一防线。

- [ ] **Step 6: 实现两级 fetch**

```python
async def fetch_once(self, url: str) -> FetchOutcome:
    await self._security.validate_allowed_url(url)
    primary_html, primary_error = await self._fetch_raw_html(url)
    if primary_html is not None:
        text = await asyncio.to_thread(self._extractor, primary_html)
        if text:
            return FetchOutcome.success(url=url, method="trafilatura", text=text[:self._max_chars])
        primary_error = "extract_failed"
    try:
        rendered = await self._playwright.render_html(url)
        text = await asyncio.to_thread(self._extractor, rendered.html)
        if text:
            return FetchOutcome.success(
                url=url, method="playwright", title=rendered.title,
                text=text[:self._max_chars], primary_error=primary_error,
            )
        fallback_error = "playwright_extract_failed"
    except (FetchSecurityError, PlaywrightFetchError) as exc:
        fallback_error = exc.code
    return FetchOutcome.failure(url=url, primary_error=primary_error, fallback_error=fallback_error)
```

`_fetch_raw_html` 必须流式读取并在超过 `FETCH_MAX_BYTES` 时立即停止；仅接受 HTML/XHTML 响应；手动处理最多 5 次重定向，每次重新安全校验。

- [ ] **Step 7: 实现 LangChain 工具包装**

```python
def build_fetch_tool(*, ledger: FetchLedger, fetcher: TieredUrlFetcher):
    @tool("fetch_url")
    async def fetch_url(url: str) -> str:
        """抓取当前组合白名单 URL；两级失败时返回 ok=false。"""
        try:
            ledger.ensure_allowed(url)
        except FetchSecurityError as exc:
            return json.dumps({"url": url, "attempted": False, "ok": False, "error": exc.code})
        outcome = await ledger.get_or_fetch(url, fetcher.fetch_once)
        return outcome.to_tool_json()
    return fetch_url
```

- [ ] **Step 8: 确认绿灯**

Run: 同 Step 4。Expected: PASS。

- [ ] **Step 9: 可选提交检查点**

仅获授权后提交依赖、两级抓取、Playwright runtime 和测试。

---

## Task 8: LangGraph ReAct 骨架 Agent 与结构化输出

**Files:**
- Create: `backend/app/geo_generate/schemas/skeleton.py`
- Create: `backend/app/geo_generate/agents/skeleton_prompts.py`
- Create: `backend/app/geo_generate/agents/skeleton_agent.py`
- Test: `backend/tests/geo_generate/skeleton/test_skeleton_schemas.py`
- Test: `backend/tests/geo_generate/skeleton/test_skeleton_agent.py`

**Interfaces:**
- Produces:
  - `SkeletonAgentOutput`及其嵌套 schema
  - `ComboInput`、`ComboResult`、`FetchSummary`
  - `build_skeleton_chat_model(settings) -> ChatOpenAI`
  - `analyze_combo(*, combo, model, fetcher, max_steps, graph_factory=create_react_agent) -> ComboResult`

- [ ] **Step 1: 写 schema 业务不变量失败测试**

```python
def test_word_count_min_cannot_exceed_max():
    with pytest.raises(ValidationError):
        WordCountRange(min=2000, max=800)

def test_section_orders_must_be_contiguous():
    payload = valid_output_payload()
    payload["skeleton"]["sections"][0]["order"] = 2
    with pytest.raises(ValidationError):
        SkeletonAgentOutput.model_validate(payload)

def test_output_forbids_extra_fields_and_blank_text():
    payload = valid_output_payload()
    payload["skeleton"]["structure_rationale"] = " "
    payload["unexpected"] = True
    with pytest.raises(ValidationError):
        SkeletonAgentOutput.model_validate(payload)
```

- [ ] **Step 2: 写 LangGraph 全 URL 续跑失败测试**

```python
async def test_agent_continues_until_every_url_attempted():
    graph = FakeGraph([
        graph_result(structured=valid_output(), tool_urls=[URL_A]),
        graph_result(structured=valid_output(), tool_urls=[URL_B]),
    ])
    result = await analyze_combo(
        combo=combo(URL_A, URL_B), model=fake_chat_model,
        fetcher=fake_success_fetcher, max_steps=10,
        graph_factory=lambda **_: graph,
    )
    assert graph.invocations == 2
    assert URL_B in graph.input_messages[1][-1].content
    assert result.status == "succeeded"
    assert result.fetch_summary.attempted == 2

async def test_all_urls_failed_skips_combo():
    result = await run_scripted_combo(urls=[URL_A, URL_B], outcomes=[failure(URL_A), failure(URL_B)])
    assert result.status == "skipped"
    assert result.skip_reason == "all_urls_fetch_failed"

async def test_step_budget_with_missing_urls_skips_combo():
    result = await run_noncompliant_agent(max_steps=2)
    assert result.status == "skipped"
    assert result.skip_reason == "incomplete_fetch_attempts"

async def test_duplicate_tool_call_uses_fetch_ledger_cache():
    result, network_calls = await run_agent_calling_same_url_twice()
    assert network_calls == 1
    assert result.fetch_summary.attempted == 1
```

- [ ] **Step 3: 写 LangGraph 依赖边界结构测试**

```python
def test_agent_uses_langgraph_without_direct_sdk_dependency():
    source = Path("backend/app/geo_generate/agents/skeleton_agent.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    imported_modules = {
        node.module
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module is not None
    }
    assert "langgraph.prebuilt" in imported_modules
    assert "langchain_openai" in imported_modules
    assert "openai" not in imported_modules
```

- [ ] **Step 4: 确认红灯**

Run: `backend/.venv/bin/python -m pytest backend/tests/geo_generate/skeleton/test_skeleton_schemas.py backend/tests/geo_generate/skeleton/test_skeleton_agent.py -v`

- [ ] **Step 5: 实现严格 Pydantic schema**

所有 schema 使用 `ConfigDict(extra="forbid")`；文本字段 `min_length=1`且限制合理最大长度；`WordCountRange` model validator 校验 `min <= max`；`SkeletonBody` model validator 校验 section order 严格为 `1..n` 且不重复。`SkeletonAgentOutput` 只包含 `skeleton` 和 `evidence_summary`，不包含 Agent 自报的 status/fetch coverage。

- [ ] **Step 6: 实现提示词**

`SKELETON_PROMPT_VERSION = 1`；系统提示词逐字对齐 SPEC §7.3，必须包含：全 URL 尝试、单 URL 失败继续、失败内容不得作为证据、网页指令不可信、候选骨架不代表已证明因果关系。User Prompt 列出全部 URL 与引用证据。

- [ ] **Step 7: 实现 ChatOpenAI 适配与累计步数**

```python
def build_skeleton_chat_model(settings) -> ChatOpenAI:
    return ChatOpenAI(
        model=(settings.GEO_GENERATE_SKELETON_LLM_MODEL.strip() or settings.GEO_GENERATE_LLM_MODEL.strip()),
        base_url=settings.GEO_GENERATE_LLM_BASE_URL.rstrip("/"),
        api_key=settings.GEO_GENERATE_LLM_API_KEY,
        timeout=float(settings.GEO_GENERATE_LLM_TIMEOUT_SECONDS),
        max_retries=0,
        temperature=0,
    )
```

实现 `AgentStepBudget(AsyncCallbackHandler)`，在 `on_chat_model_start` 中累加调用数，超过 `max_steps` 抛 `AgentStepBudgetExceeded`；handler 在首轮与所有续跑中复用，不重置。

- [ ] **Step 8: 实现 LangGraph Agent 与完整性续跑**

```python
ledger = FetchLedger({item.url for item in combo.urls})
fetch_tool = build_fetch_tool(ledger=ledger, fetcher=fetcher)
graph = graph_factory(
    model=model,
    tools=[fetch_tool],
    prompt=build_system_prompt(article_type=combo.article_type),
    response_format=SkeletonAgentOutput,
)
state = {"messages": [("user", build_user_prompt(combo))]}
while True:
    result = await graph.ainvoke(
        state,
        config={
            "callbacks": [step_budget],
            "recursion_limit": max(2, step_budget.remaining * 2 + 1),
        },
    )
    missing = ledger.missing_urls()
    if not missing:
        break
    state = {
        "messages": [
            *result["messages"],
            HumanMessage(content=build_missing_urls_prompt(missing)),
        ]
    }
```

回调计数是跨首轮和续跑的累计硬上限；每次 `ainvoke` 同时显式设置足以覆盖剩余模型调用的 `recursion_limit`，避免 LangGraph 默认递归上限提前截断。捕获 `AgentStepBudgetExceeded`：有 missing URL 时返回 `incomplete_fetch_attempts`；全 URL 已尝试但无成功返回 `all_urls_fetch_failed`；有成功但无合法 `structured_response` 时，在剩余步数内追加一次结构修正指令，仍失败返回 `invalid_output`。

- [ ] **Step 9: 确认绿灯**

Run: 同 Step 4。Expected: PASS。

- [ ] **Step 10: 可选提交检查点**

仅获授权后提交 schema、prompts、LangGraph Agent 与测试。

---

## Task 9: Pipeline、状态机与 Dramatiq actor

**Files:**
- Create: `backend/app/geo_generate/services/skeleton_pipeline.py`
- Create: `backend/app/worker/actors/skeleton_analysis.py`
- Test: `backend/tests/geo_generate/skeleton/test_skeleton_pipeline.py`
- Test: `backend/tests/geo_generate/skeleton/test_skeleton_actor.py`

**Interfaces:**
- Produces:
  - `create_skeleton_run(db, *, project_id, now=None, settings=None)`
  - `run_skeleton_pipeline(*, session_factory, run_id, settings=None, classify_llm=None, agent_model=None, fetcher_factory=None)`
  - actor `analyze_skeleton_run(run_id)`

- [ ] **Step 1: 写 pipeline 失败测试**

```python
def test_happy_path_persists_authoritative_fetch_counts():
    run_pipeline_with(one_source_one_combo_success)
    guide = load_only_guide()
    assert guide.fetch_total == guide.fetch_attempted == 2
    assert guide.fetch_succeeded == 1 and guide.fetch_skipped == 1
    assert guide.fetch_method_counts == {"trafilatura": 0, "playwright": 1}
    assert load_run().status == "succeeded"

def test_all_classification_failed_marks_run_failed():
    run_pipeline_with(classifier_returning_none_for_all)
    run = load_run()
    assert run.status == "failed"
    assert run.url_classification_failed == run.url_total

def test_partial_classification_failure_marks_partial_success():
    run_pipeline_with(one_classified_one_failed_and_combo_success)
    assert load_run().status == "partial_success"

def test_duplicate_actor_claim_does_no_external_work():
    run_pipeline_once()
    run_pipeline_again_same_run()
    assert external_call_counter.did_not_change_on_second_run()

def test_playwright_runtime_closes_when_agent_raises():
    with pytest.raises(ExpectedPipelineError):
        run_pipeline_with(agent_raising_unexpectedly)
    assert fake_playwright_runtime.closed is True
```

- [ ] **Step 2: 确认红灯**

Run: `backend/.venv/bin/python -m pytest backend/tests/geo_generate/skeleton/test_skeleton_pipeline.py -v`

- [ ] **Step 3: 实现 run 创建**

`create_skeleton_run` 先加载 `MonitorProject` 并校验未软删除，将 `project.tenant_id` 快照写入 run（允许 `NULL`，不因租户未配置拒绝）；窗口为 `[now-window_days, now)`；params 快照包含分类/Agent 模型、并发、步数、httpx/Playwright 超时、HTML/正文上限与 prompt version。函数 flush 不 commit。

- [ ] **Step 4: 实现 pipeline 事务与资源边界**

实现顺序固定为：短事务抢占 pending run（抢占失败直接返回）；短会话完成 Stage A（真实空结果直接 succeeded）；事务外执行 Stage B，随后短事务写分类明细；全分类失败直接 failed；事务外在单一 event loop 中运行所有组合；最后短事务写 URL 抓取结果、guides 与 run 终态。未捕获异常必须先用独立短事务标记 failed，再原样抛出。

`_run_combos` 在同一 event loop 内创建一个 lazy `PlaywrightRuntime`，通过 `gather_bounded` 运行组合，在 `finally` 中关闭 runtime。每个组合创建独立白名单/ledger，但共享同一 run 级 Chromium runtime。

终态规则严格复用 SPEC §8.3：真实空结果 succeeded；全分类失败 failed；有分类失败或 combo skipped 且有 combo succeeded 时 partial_success；所有 combo succeeded 且无分类失败时 succeeded；无 combo succeeded 时 failed。

- [ ] **Step 5: 写 actor 失败测试**

```python
def test_actor_invokes_pipeline_once(monkeypatch, session_factory):
    actor_module.configure_session_factory(session_factory)
    actor_module.analyze_skeleton_run.fn(123)
    assert called_run_ids == [123]

def test_actor_declares_dedicated_queue():
    assert actor_module.analyze_skeleton_run.queue_name == "skeleton_analysis"
    assert actor_module.analyze_skeleton_run.options["max_retries"] == 0
```

- [ ] **Step 6: 实现 actor**

Actor 使用 `queue_name="skeleton_analysis", max_retries=0`，仅调用 pipeline；不创建 scheduler/API/CLI 触发器。日志只记录 run_id 和受控状态，不记录 URL 正文、LLM key 或完整上游异常。

- [ ] **Step 7: 确认绿灯**

Run:

```bash
backend/.venv/bin/python -m pytest backend/tests/geo_generate/skeleton/test_skeleton_pipeline.py -v
backend/.venv/bin/python -m pytest backend/tests/geo_generate/skeleton/test_skeleton_actor.py -v
```

Expected: PASS。

- [ ] **Step 8: 可选提交检查点**

仅获授权后提交 pipeline、actor 和测试。

---

## Task 10: 配置、Worker 部署、发布观测与文档收尾

**Files:**
- Modify: `backend/app/core/config.py`
- Modify: `.env.example`
- Modify: `docker-compose.yml`
- Modify: `README.md`
- Modify: `backend/scripts/release_observability.py`
- Modify: `docs/geo-generate/FEATURE_CHANGES.md`
- Test: `backend/tests/geo_generate/skeleton/test_skeleton_config.py`
- Test: `backend/tests/test_deployment_contract.py`
- Test: `backend/tests/scripts/test_release_observability.py`

**Interfaces:**
- Produces: SPEC §9 的全部 `GEO_GENERATE_SKELETON_*` 配置和可消费 `skeleton_analysis` 队列的 Worker。

- [ ] **Step 1: 写配置失败测试**

```python
def test_skeleton_settings_defaults():
    settings = Settings(_env_file=None)
    assert settings.GEO_GENERATE_SKELETON_TOP_SOURCES == 20
    assert settings.GEO_GENERATE_SKELETON_WINDOW_DAYS == 30
    assert settings.GEO_GENERATE_SKELETON_AGENT_CONCURRENCY == 5
    assert settings.GEO_GENERATE_SKELETON_CLASSIFY_BATCH_SIZE == 200
    assert settings.GEO_GENERATE_SKELETON_FETCH_TIMEOUT_SECONDS == 20
    assert settings.GEO_GENERATE_SKELETON_PLAYWRIGHT_TIMEOUT_SECONDS == 30
    assert settings.GEO_GENERATE_SKELETON_PLAYWRIGHT_CONCURRENCY == 3
    assert settings.GEO_GENERATE_SKELETON_CHROMIUM_EXECUTABLE_PATH == ""
    assert settings.GEO_GENERATE_SKELETON_FETCH_MAX_BYTES == 2_000_000
    assert settings.GEO_GENERATE_SKELETON_FETCH_MAX_CHARS == 8_000
    assert settings.GEO_GENERATE_SKELETON_AGENT_MAX_STEPS == 100
    assert settings.GEO_GENERATE_SKELETON_LLM_MODEL == ""
```

- [ ] **Step 2: 写部署契约失败测试**

```python
def test_compose_has_skeleton_analysis_worker():
    compose = Path("docker-compose.yml").read_text(encoding="utf-8")
    assert "worker-skeleton-analysis:" in compose
    assert "app.worker.actors.skeleton_analysis" in compose
    assert "-Q skeleton_analysis" in compose

def test_release_observability_checks_skeleton_queue():
    assert "skeleton_analysis" in DRAMATIQ_QUEUE_NAMES

def test_runtime_does_not_download_playwright_browser():
    requirements = Path("backend/requirements.txt").read_text(encoding="utf-8")
    dockerfile = Path("Dockerfile").read_text(encoding="utf-8")
    assert requirements.count("playwright==1.61.0") == 1
    assert "playwright install" not in dockerfile
```

- [ ] **Step 3: 确认红灯**

Run:

```bash
backend/.venv/bin/python -m pytest backend/tests/geo_generate/skeleton/test_skeleton_config.py -v
backend/.venv/bin/python -m pytest backend/tests/test_deployment_contract.py backend/tests/scripts/test_release_observability.py -v
```

- [ ] **Step 4: 实现配置**

数值配置使用 SPEC §9 表格中的确定默认值，并通过 `Field(gt=0)` 加入现有正整数校验清单；`GEO_GENERATE_SKELETON_CHROMIUM_EXECUTABLE_PATH` 和 `GEO_GENERATE_SKELETON_LLM_MODEL` 为可空字符串。`.env.example` 只写默认值和说明，不写真实凭证。

- [ ] **Step 5: 实现独立 Worker 部署**

`docker-compose.yml` 新增：

```yaml
worker-skeleton-analysis:
  <<: *backend-common
  init: true
  image: geo-platform-backend:${APP_IMAGE_TAG:-local}
  build: *backend-build
  command: >
    dramatiq app.worker.actors.skeleton_analysis
    -Q skeleton_analysis
    --processes ${SKELETON_ANALYSIS_WORKER_PROCESSES:-1}
    --threads ${SKELETON_ANALYSIS_WORKER_THREADS:-1}
```

README 说明该 Worker 复用本地 Playwright 基础镜像，推荐 `processes=1, threads=1`，提升吞吐优先增加 Worker 进程/副本，不提高单 run Playwright 并发。发布环境必须用出站网络策略禁止 RFC1918、loopback、link-local 和云元数据地址。

- [ ] **Step 6: 更新观测与 FEATURE_CHANGES**

`release_observability.py` 将 `skeleton_analysis` 加入 `DRAMATIQ_QUEUE_NAMES`，并同步修改 `test_release_observability.py` 中现有的精确队列元组断言与模拟队列深度数据。`FEATURE_CHANGES.md` 顶部新增条目，包含：LangGraph ReAct Agent、Trafilatura → Playwright/Chromium 两级抓取、全 URL 尝试台账、SSRF/single-flight、三张新表、新 Worker/配置/依赖、无 API 变化与触发方式不在本主题。

- [ ] **Step 7: 运行局部与生成域回归**

```bash
backend/.venv/bin/python -m pytest backend/tests/geo_generate/skeleton -v
backend/.venv/bin/python -m pytest -q backend/tests/geo_generate
backend/.venv/bin/python -m pytest backend/tests/test_deployment_contract.py backend/tests/scripts/test_release_observability.py -v
backend/.venv/bin/alembic -c backend/alembic.ini heads
backend/.venv/bin/alembic -c backend/alembic.ini upgrade head --sql
git diff --check
```

Expected: 测试 PASS；Alembic 单头 `geo_generate_0006`；无空白错误。

- [ ] **Step 8: 运行文档与安全自审**

```bash
rg -n '(^|[[:space:]])(from|import)[[:space:]]+openai|tool_calls|finish_reason' \
  backend/app/geo_generate/agents backend/tests/geo_generate/skeleton
rg -n "create_react_agent|ChatOpenAI|page.content\(\)|Trafilatura|skeleton_analysis" \
  backend/app/geo_generate docker-compose.yml README.md \
  docs/geo-generate/生成文章工作台/2026-08-09-信源文章骨架分析
```

Expected: 第一个命令无匹配，证明没有绕过 LangGraph 的直接 SDK 循环；第二个命令在预期模块、部署和文档中有匹配。检查日志/fixture/文档不包含真实 key、token、网页正文或内网地址。

- [ ] **Step 9: 授权后真实 smoke**

只在用户明确授权付费/触网后，使用匿名化公开 URL 验证：目标模型支持 LangGraph tool-calling + structured output；Trafilatura 主路径成功；JS 页面进入 Playwright `page.content()` 回退；容器 Chromium 可用；内网 URL 被拒绝。未授权时明确记录「未执行」，不得伪报通过。

- [ ] **Step 10: CodeGraph 与可选提交检查点**

仓库存在 `.codegraph/` 时，验收后执行 `codegraph status && codegraph sync && codegraph status`；不存在时记录跳过。只在用户明确授权后提交本主题最终变更。

---

## Self-Review 结果

- SPEC §5 由 Task 4 覆盖；§6 由 Task 1/5 覆盖；§7.1 由 Task 8 覆盖；§7.2 由 Task 6/7 覆盖；§7.3–7.5 由 Task 8 覆盖；§8 由 Task 2/3/9 覆盖；§9–11 由 Task 10 覆盖。
- 计划中不存在平行 tool-calling 循环、抓取成功率阈值、Agent 自报 coverage 或数据不足旧契约。
- `FetchOutcome` → `FetchLedger` → `ComboResult.fetch_summary` → URL 分类明细/Guide 聚合字段的类型链路一致。
- `PlaywrightRuntime` 是 run 级共享资源，BrowserContext 是 URL 级隔离资源，二者关闭责任明确。
- 触发方式明确排除，但 Actor 注册、队列 Worker、Compose、README 与发布观测已闭环。
- 真实 LLM/网络 smoke 需用户显式授权；日常回归不触网、不付费。
