# source_name 改用 site_name Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 信源分析 API 与 `SourceStat` 落库的 `source_name`（站点来源名称）统一取自 `geo_answer_citation.site_name`，为空时回退到规范化 `domain`。

**Architecture:** 读路径改 `_load_agg_rows_from_citations` 的 select/赋值；写路径在 `_upsert_source_stats` 按 run+platform 查 citation 众数 `site_name` 写入 `SourceStat.source_name`。不改表结构，不改 API 字段名。

**Tech Stack:** Python、SQLAlchemy、FastAPI、pytest（`backend/.venv`）

**Spec:** `docs/superpowers/specs/2026-07-11-source-name-from-site-name-design.md`

---

## File map

| File | Responsibility |
|------|----------------|
| `backend/app/geo_monitoring/services/source_analysis.py` | citation 聚合读路径：`source_name` ← `site_name` or `domain` |
| `backend/app/geo_monitoring/agents/nodes.py` | `_upsert_source_stats` 写入 `source_name` |
| `backend/tests/geo_monitoring/test_source_analysis_api.py` | 读路径 + analyze 落库断言 |
| `docs/change-notes/PA-source-name-from-site-name.md` | API 口径变更片段 |

可选小函数（若两处重复明显）：可放在 `source_analysis.py` 或 `analysis/sources.py` 的 `resolve_source_name(site_name, domain) -> str`；YAGNI 允许内联。

---

### Task 1: 信源分析 citation 读路径改用 site_name

**Files:**
- Modify: `backend/app/geo_monitoring/services/source_analysis.py`（`_load_agg_rows_from_citations`）
- Test: `backend/tests/geo_monitoring/test_source_analysis_api.py`

- [ ] **Step 1: Write the failing test**

在 `test_source_analysis_api.py` 末尾（`test_source_analysis_*` 区域附近）新增：

```python
def test_source_analysis_time_range_uses_site_name_not_title(client, session_factory):
    now = datetime.now(timezone.utc)
    with session_factory() as db:
        seeded = _seed_source_analysis_run(
            db, with_source_stats=False, with_answer_citations=True
        )
        citations = (
            db.query(AnswerCitation)
            .join(Answer, Answer.id == AnswerCitation.answer_id)
            .join(QueryTask, QueryTask.id == Answer.task_id)
            .filter(QueryTask.run_id == seeded["run_id"])
            .all()
        )
        by_domain = {c.domain: c for c in citations}
        by_domain["example.com"].site_name = "示例官网"
        by_domain["example.com"].title = "不应作为站点名的标题"
        by_domain["news.example.com"].site_name = None
        by_domain["news.example.com"].title = "行业报道标题"
        db.commit()

    response = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/source-analysis",
        params={
            "start_at": (now - timedelta(days=1)).isoformat(),
            "end_at": (now + timedelta(days=1)).isoformat(),
            "page_size": 100,
        },
    )
    body = response.json()
    assert body["code"] == 0
    items = body["data"]["sites"]["items"]
    by_domain_out = {item["domain"]: item["source_name"] for item in items}
    assert by_domain_out["example.com"] == "示例官网"
    assert by_domain_out["news.example.com"] == "news.example.com"
```

确保文件顶部已 import：`timedelta`、`AnswerCitation`（若缺失则补上）。`_seed_source_analysis_run` 已支持 `with_source_stats=False`。

- [ ] **Step 2: Run test to verify it fails**

```powershell
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$OutputEncoding = [System.Text.Encoding]::UTF8
chcp 65001 | Out-Null
$env:PYTHONIOENCODING = "utf-8"
$env:PYTHONUTF8 = "1"
backend\.venv\Scripts\python.exe -m pytest -v backend/tests/geo_monitoring/test_source_analysis_api.py::test_source_analysis_time_range_uses_site_name_not_title
```

Expected: FAIL — `source_name` 仍为 `title`（如「官方介绍」/「行业报道」），不是 `site_name` / `domain`。

- [ ] **Step 3: Minimal implementation**

在 `source_analysis.py` 的 `_load_agg_rows_from_citations`：

1. `select` 将 `AnswerCitation.title` 改为 `AnswerCitation.site_name`
2. 循环解包变量由 `title` 改为 `site_name`
3. 赋值改为：

```python
resolved_name = (site_name or "").strip() or resolved_domain
source_name = resolved_name
```

完整循环核心：

```python
rows = db.execute(
    select(
        Answer.platform_code,
        AnswerCitation.domain,
        AnswerCitation.site_name,
        AnswerCitation.source_type,
        AnswerCitation.url,
    )
    .join(Answer, Answer.id == AnswerCitation.answer_id)
    .join(QueryTask, QueryTask.id == Answer.task_id)
    .where(*conditions)
).all()

grouped: dict[tuple[str, str, str, str | None], int] = defaultdict(int)
for platform_code, domain, site_name, source_type, url in rows:
    resolved_domain = _domain_from_citation_row(domain, url)
    if not resolved_domain and not (url and url.strip()):
        continue
    if not resolved_domain:
        continue
    source_name = (site_name or "").strip() or resolved_domain
    key = (platform_code, resolved_domain, source_name, source_type)
    grouped[key] += 1
```

- [ ] **Step 4: Run test to verify it passes**

同一 pytest 命令。Expected: PASS。

- [ ] **Step 5: Commit（仅当用户要求提交时执行）**

---

### Task 2: 分析落库 SourceStat.source_name ← site_name 众数

**Files:**
- Modify: `backend/app/geo_monitoring/agents/nodes.py`（`_upsert_source_stats`）
- Test: `backend/tests/geo_monitoring/test_source_analysis_api.py`

- [ ] **Step 1: Write the failing test**

```python
def test_analyze_writes_source_stat_source_name_from_site_name(
    client, session_factory, monkeypatch
):
    patch_fake_llm_for_analyze(monkeypatch)
    with session_factory() as db:
        seeded = _seed_source_analysis_run(
            db, with_source_stats=False, with_answer_citations=True
        )
        citations = (
            db.query(AnswerCitation)
            .join(Answer, Answer.id == AnswerCitation.answer_id)
            .join(QueryTask, QueryTask.id == Answer.task_id)
            .filter(QueryTask.run_id == seeded["run_id"])
            .all()
        )
        by_domain = {c.domain: c for c in citations}
        by_domain["example.com"].site_name = "示例官网"
        by_domain["news.example.com"].site_name = None
        db.commit()
        run_id = seeded["run_id"]

    response = client.post(f"/api/geo-monitoring/runs/{run_id}/analyze")
    assert response.json()["code"] == 0

    with session_factory() as db:
        stats = {
            row.domain: row.source_name
            for row in db.query(SourceStat)
            .filter(SourceStat.run_id == run_id, SourceStat.is_deleted.is_(False))
            .all()
        }
    assert stats["example.com"] == "示例官网"
    assert stats["news.example.com"] == "news.example.com"
```

确认测试文件已 import `patch_fake_llm_for_analyze`（现有 `analyzed_source_run` fixture 已用）。

- [ ] **Step 2: Run test to verify it fails**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend/tests/geo_monitoring/test_source_analysis_api.py::test_analyze_writes_source_stat_source_name_from_site_name
```

Expected: FAIL — `SourceStat.source_name` 为 `None`（当前 `_upsert_source_stats` 不写该字段）。

- [ ] **Step 3: Minimal implementation**

在 `nodes.py` 的 `_upsert_source_stats` 内：

1. 增加辅助逻辑：按 `run_id` + 当前 `metrics.platform_code` 查询 citation 的 `(domain, site_name)`，对每个规范化 domain 取非空 `site_name` 众数；无非空则用 domain。
2. payload 增加 `"source_name": name_by_domain.get(row.domain, row.domain)`。

参考实现（放在 `_upsert_source_stats` 同文件、函数上方或内部）：

```python
def _site_name_by_domain_for_platform(
    db: Session, *, run_id: int, platform_code: str
) -> dict[str, str]:
    from app.geo_monitoring.analysis.sources import normalize_domain
    from app.geo_monitoring.models import Answer, AnswerCitation, QueryTask

    rows = db.execute(
        select(AnswerCitation.domain, AnswerCitation.url, AnswerCitation.site_name)
        .join(Answer, Answer.id == AnswerCitation.answer_id)
        .join(QueryTask, QueryTask.id == Answer.task_id)
        .where(
            QueryTask.run_id == run_id,
            Answer.platform_code == platform_code,
            AnswerCitation.is_deleted.is_(False),
            Answer.is_deleted.is_(False),
            QueryTask.is_deleted.is_(False),
        )
    ).all()
    counts: dict[str, dict[str, int]] = {}
    for domain, url, site_name in rows:
        resolved = normalize_domain(domain)
        if not resolved and url:
            from urllib.parse import urlparse

            resolved = normalize_domain(urlparse(url.strip()).hostname)
        if not resolved:
            continue
        name = (site_name or "").strip()
        if not name:
            continue
        counts.setdefault(resolved, {})
        counts[resolved][name] = counts[resolved].get(name, 0) + 1
    return {
        domain: max(bucket.items(), key=lambda item: item[1])[0]
        for domain, bucket in counts.items()
    }
```

然后在 `_upsert_source_stats`：

```python
def _upsert_source_stats(
    db: Session, *, run_id: int, metrics: PlatformMetricsOutput
) -> None:
    name_by_domain = _site_name_by_domain_for_platform(
        db, run_id=run_id, platform_code=metrics.platform_code
    )
    for row in metrics.source_stats:
        # ... existing select existing ...
        payload = {
            "run_id": run_id,
            "platform_code": metrics.platform_code,
            "domain": row.domain,
            "source_name": name_by_domain.get(row.domain, row.domain),
            "source_type": "web",
            "citation_count": row.citation_count,
            "brand_related_count": row.answer_coverage_count,
            "share_rate": _decimal(row.share_rate),
            "rank_no": row.rank_no,
        }
        # ... existing insert/update ...
```

注意：`nodes.py` 顶部若已有 `Answer`/`AnswerCitation`/`QueryTask`/`select`/`normalize_domain` 导入则复用，避免重复 import；优先把 import 提到模块顶层。

- [ ] **Step 4: Run test to verify it passes**

同一 pytest 命令。Expected: PASS。

- [ ] **Step 5: Commit（仅当用户要求提交时执行）**

---

### Task 3: 回归 + change-notes

**Files:**
- Create: `docs/change-notes/PA-source-name-from-site-name.md`
- Verify: 现有 source analysis 测试

- [ ] **Step 1: Run regression**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend/tests/geo_monitoring/test_source_analysis_api.py
```

Expected: 全部 PASS。若 `test_source_analysis_same_domain_different_source_name` 等仍依赖手工写入的 `SourceStat.source_name`，应继续通过（未改该路径语义）。

- [ ] **Step 2: Write change-notes**

创建 `docs/change-notes/PA-source-name-from-site-name.md`：

```markdown
# PA: source_name 改用 citation.site_name

## 变更摘要

信源分析与 `SourceStat` 落库中「站点来源名称」`source_name` 改为取自 `geo_answer_citation.site_name`；为空时回退规范化 `domain`。不再使用 citation `title`。

## 接口影响

- 修改：`GET /api/geo-monitoring/projects/{project_id}/source-analysis` 的 `sites[].source_name` 语义
- 字段名不变；取值来源变更
- 无新错误码

## 原型映射

- 信源分析页「站点来源名称」展示口径与采集 `site_name` 对齐

## 相关测试

- `backend/tests/geo_monitoring/test_source_analysis_api.py::test_source_analysis_time_range_uses_site_name_not_title`
- `backend/tests/geo_monitoring/test_source_analysis_api.py::test_analyze_writes_source_stat_source_name_from_site_name`

## 其他文档

- 不影响采集生命周期
- 不改 `.env.example` / README
- 总文档 `docs/API接口文档.md` 由集成阶段同步
```

- [ ] **Step 3: Final verification**

再次跑 Task 3 Step 1 的 pytest。若仓库根目录存在 `.codegraph/`，执行：

```powershell
codegraph status
codegraph sync
codegraph status
```

- [ ] **Step 4: Commit（仅当用户要求提交时执行）**

---

## Spec coverage checklist

| Spec 要求 | Task |
|-----------|------|
| 读路径 `site_name` or `domain` | Task 1 |
| 不再用 `title` | Task 1 |
| 写路径众数 `site_name` 写入 SourceStat | Task 2 |
| 无非空 site_name 回退 domain | Task 1 + 2 |
| 不改表结构 / API 字段名 | 全程遵守 |
| 测试 + change-notes | Task 1–3 |
