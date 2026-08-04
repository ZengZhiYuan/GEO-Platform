# 四个项目历史 Observation 事实回填实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 实现生产级运维脚本，把 project_id 196/198/199/200 的"已完成"历史 Run 回填为新事实表核心事实集（observation / brand / citation / identity / scope / analysis_state），通过既有完整性门禁发布，以数量对账证明"不遗漏"。

**Architecture:** 核心逻辑放在 `backend/app/geo_monitoring/services/observation_fact_backfill.py`（可测试的 service 模块），`backend/scripts/backfill_observation_facts.py` 只做 argparse + 会话引导的薄 CLI。品牌/引用事实不拷贝旧值，而是逐 task 建 Observation 后调用生产同款 `normalize_run_observation_facts` 重算；对账（reconcile）按 `(run, prompt, platform)` 计数比对旧表与新表，`fact_integrity_status=passed` 后才算该 Run 完成。

**Tech Stack:** Python 3（SQLAlchemy 2.0 ORM，同步 Session）、pytest（SQLite + StaticPool 内存库）、alembic 已有 0029/0030 迁移。

**Spec:** `docs/superpowers/specs/2026-08-04-backfill-observation-facts-design.md`

## Global Constraints

- 所有 pytest / python 命令使用 `backend/.venv` 显式可执行文件：`backend/.venv/Scripts/python.exe`（bash 下写 `backend/.venv/Scripts/python.exe`）。
- 文本与命令输出 UTF-8；Python 文件写 `encoding="utf-8"`（源代码默认即可，不得写回乱码）。
- 只读旧表：脚本绝不 INSERT/UPDATE/DELETE 旧表。失败 Run 语义对齐已批准 spec §5/§6：`publish_run_after_integrity_check` 内部 commit（fact_integrity.py:308）即为该 Run 的提交点——其前发生的异常整体回滚；analysis_state 失败态沿用管线既有语义独立提交（spec §5 已认可）；publish 之后对账未通过的 Run 计入 failed 列表（不进入 succeeded），修复根因后用 `--rebuild --run-ids <id>` 重建。
- 新事实 ID 一律来自 `app.core.id_generator_runtime.next_segment_ids`（环境 namespace 12 位），禁止自增/手写 ID。
- 复用既有函数（`normalize_run_observation_facts`、`publish_run_after_integrity_check`、`freeze_run_brand_scope`、`read_contains_brand_snapshot`），不新建平行实现。
- 测试环境默认 SQLite + Stub broker + 不连接真实平台；测试用 `ID_SEGMENT_NAMESPACE=12`（conftest 已设）。
- 目标项目 project_id：196、198、199、200；不遗漏验收 = 数量对账全绿 + 门禁 passed。
- 不回填 `geo_collection_attempt` / `geo_observation_sentiment_phrase` / `geo_platform_insight`。

---

## 文件结构

| 文件 | 职责 | 状态 |
| --- | --- | --- |
| `backend/app/geo_monitoring/services/observation_fact_backfill.py` | 回填核心：映射纯函数、单 Run 流程、编排与对账报告 | 新建 |
| `backend/scripts/backfill_observation_facts.py` | 薄 CLI：argparse + 会话 + 号段初始化 + 打印报告 | 新建 |
| `backend/tests/geo_monitoring/test_observation_fact_backfill.py` | 映射单测 + 旧模型 Run 夹具 + E2E 回填/对账/dry-run/rebuild | 新建 |

## 公共接口（各任务间依赖的精确签名）

```python
# observation_fact_backfill.py 对外暴露：

@dataclass(frozen=True)
class BackfillOptions:
    project_ids: tuple[int, ...]
    dry_run: bool = False
    rebuild: bool = False
    run_ids: tuple[int, ...] = ()  # 显式 Run 清单（权威：给出后不限终态，仍与 project_ids 取交集）

@dataclass(frozen=True)
class RunReconciliation:
    run_id: int
    task_count: int              # 旧 query_task 数（未删除）
    expected_query_count: int    # run.expected_query_count
    observation_count: int       # 新 observation 数
    answer_count: int            # 旧 answer 数
    success_observation_count: int
    old_citation_count: int
    new_citation_count: int
    integrity_status: str | None
    passed: bool                 # 全部对账条件通过

@dataclass(frozen=True)
class BackfillReport:
    dry_run: bool
    planned: dict[int, dict]                      # dry-run 计划：run_id -> {tasks, answers, citations, existing, contains_brand_missing, task_mismatch, action}
    succeeded: list[int]
    skipped: list[int]
    failed: dict[int, str]
    reconciliations: dict[int, RunReconciliation]
    def passed(self) -> bool                      # 无 failed 且全部对账 passed

def map_task_to_observation_status(task_status: str) -> tuple[str, bool, str | None]
    # -> (observation.status, is_valid, invalid_reason)

def build_observation_from_task(
    task, answer, *, project_id: int, normalization_version: int, fact_id: int,
) -> Observation

def build_citation_from_old(
    old_citation, *, observation_id: int, fact_id: int,
) -> ObservationCitation

def list_eligible_runs(db: Session, options: BackfillOptions) -> list[MonitorRun]
def plan_run(db: Session, run: MonitorRun) -> dict
def backfill_run(db: Session, run: MonitorRun) -> RunReconciliation
def reconcile_run(db: Session, run_id: int) -> RunReconciliation
def backfill_projects(db: Session, options: BackfillOptions) -> BackfillReport
```

---

### Task 1: 映射纯函数（状态映射 / Observation 构造 / 引用构造）

**Files:**
- Create: `backend/app/geo_monitoring/services/observation_fact_backfill.py`（仅纯函数 + 常量）
- Test: `backend/tests/geo_monitoring/test_observation_fact_backfill.py`（仅 Task 1 用例）

**Interfaces:**
- Consumes: `app.geo_monitoring.analysis.scopes.read_contains_brand_snapshot`、`app.geo_monitoring.observation_models.Observation/ObservationCitation`、`app.geo_monitoring.models.QueryTask/Answer/AnswerCitation`
- Produces: `map_task_to_observation_status`、`build_observation_from_task`、`build_citation_from_old`（签名见上）

- [ ] **Step 1: 写失败测试** `test_observation_fact_backfill.py`：

```python
"""四个项目历史 Observation 事实回填：映射纯函数与端到端。"""

from __future__ import annotations

import pytest

from app.geo_monitoring.models import Answer, AnswerCitation, QueryTask
from app.geo_monitoring.services.observation_fact_backfill import (
    build_citation_from_old,
    build_observation_from_task,
    map_task_to_observation_status,
)


@pytest.mark.parametrize(
    ("task_status", "expected"),
    [
        ("success", ("success", True, None)),
        ("failed", ("failed", False, "collection_failed")),
        ("cancelled", ("cancelled", False, "task_cancelled")),
        ("pending", ("failed", False, "task_not_terminal:pending")),
        ("queued", ("failed", False, "task_not_terminal:queued")),
        ("running", ("failed", False, "task_not_terminal:running")),
    ],
)
def test_map_task_to_observation_status(task_status, expected):
    assert map_task_to_observation_status(task_status) == expected


def test_build_observation_from_task_maps_fields():
    task = QueryTask(
        run_id=7, prompt_id=11, platform_code="bf_p1", status="success",
        idempotency_key="k1", request_json={"contains_brand": True},
    )
    answer = Answer(
        task_id=99, platform_code="bf_p1", prompt_id=11, raw_text="推荐目标品牌",
        normalized_text="推荐目标品牌", raw_response_json={"data": 1},
        page_screenshot_url="http://shot/1", provider_sentiment="positive",
        prompt_tokens=10, completion_tokens=5, total_tokens=15,
        latency_ms=300,
    )
    obs = build_observation_from_task(
        task, answer, project_id=196, normalization_version=1, fact_id=123456789012
    )
    assert obs.id == 123456789012
    assert obs.project_id == 196 and obs.run_id == 7
    assert obs.prompt_id == 11 and obs.platform_code == "bf_p1"
    assert obs.status == "success" and obs.is_valid is True
    assert obs.contains_brand is True
    assert obs.raw_text == "推荐目标品牌"
    assert obs.raw_response_json == {"data": 1}
    assert obs.page_screenshot_url == "http://shot/1"
    assert obs.provider_sentiment == "positive"
    assert obs.prompt_tokens == 10 and obs.total_tokens == 15
    assert obs.latency_ms == 300
    assert obs.normalization_version == 1


def test_build_observation_from_task_failed_without_answer():
    task = QueryTask(
        run_id=7, prompt_id=11, platform_code="bf_p2", status="failed",
        idempotency_key="k2", request_json={"contains_brand": False},
    )
    obs = build_observation_from_task(
        task, None, project_id=196, normalization_version=1, fact_id=123456789013
    )
    assert obs.status == "failed" and obs.is_valid is False
    assert obs.invalid_reason == "collection_failed"
    assert obs.raw_text is None and obs.raw_response_json is None


def test_build_observation_from_task_missing_snapshot_raises():
    task = QueryTask(
        run_id=7, prompt_id=11, platform_code="bf_p1", status="success",
        idempotency_key="k3", request_json={},
    )
    with pytest.raises(ValueError, match="contains_brand"):
        build_observation_from_task(
            task, None, project_id=196, normalization_version=1, fact_id=123456789014
        )


def test_build_citation_from_old_maps_fields():
    old = AnswerCitation(
        answer_id=99, citation_no=2, title="来源二", url="https://b.example.com/x",
        domain="b.example.com", source_type="news_media", quoted_text="引文",
        site_name="站点B", icon_url="http://icon/b", is_citation=True,
    )
    row = build_citation_from_old(
        old, observation_id=123456789012, fact_id=123456789015
    )
    assert row.id == 123456789015
    assert row.observation_id == 123456789012
    assert row.citation_no == 2
    assert row.title == "来源二"
    assert row.url == "https://b.example.com/x"
    assert row.domain == "b.example.com"
    assert row.source_type == "news_media"
    assert row.quoted_text == "引文"
    assert row.site_name == "站点B"
    assert row.icon_url == "http://icon/b"
    assert row.is_citation is True
```

- [ ] **Step 2: 运行测试确认失败**

Run: `backend/.venv/Scripts/python.exe -m pytest -q backend/tests/geo_monitoring/test_observation_fact_backfill.py -v`
Expected: FAIL（`ModuleNotFoundError: No module named 'app.geo_monitoring.services.observation_fact_backfill'`）

- [ ] **Step 3: 实现纯函数**，创建 `backend/app/geo_monitoring/services/observation_fact_backfill.py`：

```python
"""四个项目历史 Observation 事实回填核心（生产运维）。

回填路径：旧 query_task/answer → 新 observation（逐 task 一条）→ 调用生产同款
normalize_run_observation_facts 重算品牌/引用事实 → 既有完整性门禁发布。
旧表只读；新事实 ID 一律来自号段服务（12 位）。
"""

from __future__ import annotations

from app.geo_monitoring.analysis.scopes import read_contains_brand_snapshot
from app.geo_monitoring.models import AnswerCitation, QueryTask
from app.geo_monitoring.observation_models import Observation, ObservationCitation

# 终态 task 的确定映射；非终态一律按失败观测处理并给出原因
_TASK_TO_OBSERVATION: dict[str, tuple[str, bool, str | None]] = {
    "success": ("success", True, None),
    "failed": ("failed", False, "collection_failed"),
    "cancelled": ("cancelled", False, "task_cancelled"),
}


def map_task_to_observation_status(
    task_status: str,
) -> tuple[str, bool, str | None]:
    """task 状态 → (observation.status, is_valid, invalid_reason)。"""
    if task_status in _TASK_TO_OBSERVATION:
        return _TASK_TO_OBSERVATION[task_status]
    return ("failed", False, f"task_not_terminal:{task_status}")


def build_observation_from_task(
    task: QueryTask,
    answer,
    *,
    project_id: int,
    normalization_version: int,
    fact_id: int,
) -> Observation:
    """由一条旧 query_task（+ 可空 answer）构造新 Observation。"""
    status, is_valid, invalid_reason = map_task_to_observation_status(task.status)
    return Observation(
        id=fact_id,
        project_id=project_id,
        run_id=task.run_id,
        prompt_id=task.prompt_id,
        platform_code=task.platform_code,
        status=status,
        is_valid=is_valid,
        invalid_reason=invalid_reason,
        contains_brand=read_contains_brand_snapshot(task.request_json),
        contains_brand_match_json=None,  # 旧数据无证据结构，字段可空
        raw_text=answer.raw_text if answer is not None else None,
        normalized_text=answer.normalized_text if answer is not None else None,
        raw_response_json=answer.raw_response_json if answer is not None else None,
        model_name=answer.model_name if answer is not None else None,
        prompt_tokens=answer.prompt_tokens if answer is not None else None,
        completion_tokens=answer.completion_tokens if answer is not None else None,
        total_tokens=answer.total_tokens if answer is not None else None,
        latency_ms=answer.latency_ms if answer is not None else None,
        collected_at=answer.collected_at if answer is not None else None,
        page_screenshot_url=answer.page_screenshot_url if answer is not None else None,
        provider_sentiment=answer.provider_sentiment if answer is not None else None,
        reasoning_summary=(
            answer.reasoning.reasoning_summary
            if answer is not None and answer.reasoning is not None
            else None
        ),
        reasoning_content=(
            answer.reasoning.reasoning_content
            if answer is not None and answer.reasoning is not None
            else None
        ),
        normalization_version=normalization_version,
    )


def build_citation_from_old(
    old_citation: AnswerCitation,
    *,
    observation_id: int,
    fact_id: int,
) -> ObservationCitation:
    """由旧 answer_citation 行构造 ObservationCitation 骨架。

    normalized_url / normalized_domain / classifier_version 留空，
    由 normalize_run_observation_facts 重读时按既有分类逻辑补齐。
    """
    return ObservationCitation(
        id=fact_id,
        observation_id=observation_id,
        citation_no=old_citation.citation_no,
        title=old_citation.title,
        url=old_citation.url,
        domain=old_citation.domain,
        source_type=old_citation.source_type,
        quoted_text=old_citation.quoted_text,
        site_name=old_citation.site_name,
        icon_url=old_citation.icon_url,
        is_citation=old_citation.is_citation,
    )
```

- [ ] **Step 4: 运行测试确认通过**

Run: `backend/.venv/Scripts/python.exe -m pytest -q backend/tests/geo_monitoring/test_observation_fact_backfill.py -v`
Expected: 10 passed（6 个参数化状态映射 + 4 个构造用例）

- [ ] **Step 5: Commit**

```bash
git add backend/app/geo_monitoring/services/observation_fact_backfill.py backend/tests/geo_monitoring/test_observation_fact_backfill.py
git commit -m "feat(backfill): Observation 回填映射纯函数（状态映射/字段构造）
Co-Authored-By: Claude <noreply@anthropic.com>"
```

---

### Task 2: 单 Run 回填主流程（observation + citation + 重算 + 门禁）

**Files:**
- Modify: `backend/app/geo_monitoring/services/observation_fact_backfill.py`
- Test: `backend/tests/geo_monitoring/test_observation_fact_backfill.py`

**Interfaces:**
- Consumes: Task 1 纯函数；`app.core.id_generator_runtime.next_segment_ids`；`app.geo_monitoring.services.fact_normalization.normalize_run_observation_facts`；`app.geo_monitoring.services.fact_integrity.publish_run_after_integrity_check`；`app.geo_monitoring.repositories.observations.replace_citation_facts`；`tests.geo_monitoring.observation_factories.ensure_fact_tables / init_segment_ids`
- Produces: `backfill_run(db, run) -> RunReconciliation`、`reconcile_run(db, run_id) -> RunReconciliation`

- [ ] **Step 1: 写失败测试**（在 Task 1 的 import 块上追加；夹具与用例追加到文件末尾）：

```python
from datetime import datetime

from sqlalchemy import func, select

from app.core.id_generator_runtime import shutdown_id_generator
from app.geo_monitoring.models import (
    AIPlatform, Answer, AnswerCitation, Brand, BrandAlias, MonitorProject,
    MonitorRun, Prompt, PromptSet, QueryTask,
)
from app.geo_monitoring.observation_models import (
    Observation, ObservationAnalysisState, ObservationBrand, ObservationCitation,
    RunBrandScope,
)
from app.geo_monitoring.services.observation_fact_backfill import (
    BackfillOptions, backfill_run, list_eligible_runs, reconcile_run,
)
from tests.geo_monitoring.observation_factories import (
    ensure_fact_tables, init_segment_ids,
)
```

夹具与用例：

```python
@pytest.fixture
def seg_ids(session_factory):
    init_segment_ids(session_factory)
    yield
    shutdown_id_generator()


@pytest.fixture
def old_run_graph(db):
    """旧模型已完成 Run：1 成功回答（含引用）+ 1 失败 task；品牌/别名齐全。"""
    ensure_fact_tables(db)
    project = MonitorProject(project_name="回填测试项目", status="active")
    db.add(project)
    db.flush()
    target = Brand(
        project_id=project.id, brand_name="目标品牌",
        brand_type="target", status="active",
    )
    competitor = Brand(
        project_id=project.id, brand_name="竞品品牌",
        brand_type="competitor", status="active",
    )
    db.add_all([target, competitor])
    db.flush()
    db.add(BrandAlias(
        brand_id=target.id, alias_name="目标别名", match_mode="contains", enabled=True,
    ))
    prompt_set = PromptSet(
        project_id=project.id, set_name="回填提示词集", version_no="v1",
        status="active", prompt_count=1,
    )
    db.add(prompt_set)
    db.flush()
    prompt = Prompt(
        prompt_set_id=prompt_set.id, prompt_code="p01",
        prompt_text="目标品牌怎么样？", content_hash="a" * 64,
        contains_brand=True, enabled=True, sort_order=0,
    )
    db.add(prompt)
    p1 = AIPlatform(
        platform_code="bf_p1", platform_name="回填平台一",
        adapter_type="openai_compatible", model_name="bf-model", enabled=True,
    )
    p2 = AIPlatform(
        platform_code="bf_p2", platform_name="回填平台二",
        adapter_type="openai_compatible", model_name="bf-model", enabled=True,
    )
    db.add_all([p1, p2])
    db.flush()
    run = MonitorRun(
        run_no=f"BF-{project.id}", project_id=project.id,
        prompt_set_id=prompt_set.id, prompt_set_version="v1",
        status="completed", collection_status="completed",
        analysis_status="completed", report_status="skipped",
        collection_source="official",
        platform_codes=["bf_p1", "bf_p2"],
        expected_query_count=2, success_query_count=1, failed_query_count=1,
        valid_answer_count=1,
        completed_at=datetime(2026, 7, 1, 10, 0),
        finished_at=datetime(2026, 7, 1, 11, 0),
    )
    db.add(run)
    db.flush()
    task_ok = QueryTask(
        run_id=run.id, prompt_id=prompt.id, platform_code="bf_p1",
        idempotency_key=f"ok-{run.id}", status="success",
        request_json={"contains_brand": True},
    )
    db.add(task_ok)
    db.flush()
    answer = Answer(
        task_id=task_ok.id, platform_code="bf_p1", prompt_id=prompt.id,
        raw_text="推荐目标品牌，价格合理",
        normalized_text="推荐目标品牌，价格合理",
        raw_response_json=None, page_screenshot_url=None, provider_sentiment=None,
    )
    db.add(answer)
    db.flush()
    db.add(AnswerCitation(
        answer_id=answer.id, citation_no=1, title="来源一",
        url="https://example.com/a", domain="example.com",
        source_type="news_media", quoted_text="引文",
    ))
    task_fail = QueryTask(
        run_id=run.id, prompt_id=prompt.id, platform_code="bf_p2",
        idempotency_key=f"fail-{run.id}", status="failed",
        request_json={"contains_brand": False},
    )
    db.add(task_fail)
    db.commit()
    return {
        "project_id": project.id, "run_id": run.id,
        "target_brand_id": target.id, "competitor_brand_id": competitor.id,
    }


def test_backfill_run_writes_facts_and_passes_gate(db, seg_ids, old_run_graph):
    run_id = old_run_graph["run_id"]
    run = db.get(MonitorRun, run_id)
    rec = backfill_run(db, run)

    observations = list(
        db.execute(
            select(Observation).where(Observation.run_id == run_id)
        ).scalars().all()
    )
    assert len(observations) == 2
    success_obs = next(o for o in observations if o.status == "success")
    failed_obs = next(o for o in observations if o.status == "failed")
    assert success_obs.is_valid is True
    assert success_obs.raw_text == "推荐目标品牌，价格合理"
    assert success_obs.contains_brand is True
    assert failed_obs.is_valid is False
    assert failed_obs.invalid_reason == "collection_failed"
    assert failed_obs.contains_brand is False
    # 失败 observation 无品牌/引用事实（管线只处理 status=="success"）
    failed_brand_count = db.scalar(
        select(func.count()).select_from(ObservationBrand).where(
            ObservationBrand.observation_id == failed_obs.id
        )
    ) or 0
    failed_citation_count = db.scalar(
        select(func.count()).select_from(ObservationCitation).where(
            ObservationCitation.observation_id == failed_obs.id
        )
    ) or 0
    assert failed_brand_count == 0
    assert failed_citation_count == 0

    brand_rows = list(
        db.execute(
            select(ObservationBrand).where(
                ObservationBrand.observation_id == success_obs.id
            )
        ).scalars().all()
    )
    assert len(brand_rows) == 2  # target + competitor 各一 scope
    assert {r.run_brand_scope_id for r in brand_rows} == {
        r.id for r in db.execute(
            select(RunBrandScope).where(RunBrandScope.run_id == run_id)
        ).scalars().all()
    }

    citations = list(
        db.execute(
            select(ObservationCitation).where(
                ObservationCitation.observation_id == success_obs.id
            )
        ).scalars().all()
    )
    assert len(citations) == 1
    assert citations[0].citation_no == 1
    assert citations[0].normalized_domain == "example.com"
    assert citations[0].source_type == "news_media"

    states = list(
        db.execute(
            select(ObservationAnalysisState).where(
                ObservationAnalysisState.observation_id == success_obs.id
            )
        ).scalars().all()
    )
    assert {s.analyzer_code for s in states} == {"brand", "citation"}
    assert all(s.status == "success" for s in states)

    assert run.fact_schema_version == 1
    assert run.normalization_version == 1
    assert run.metric_version == 1
    assert run.brand_scope_version is not None
    assert run.fact_integrity_status == "passed"
    assert run.fact_integrity_report_json is not None

    assert rec.passed is True
    assert rec.observation_count == 2
    assert rec.task_count == 2
    assert rec.expected_query_count == 2
    assert rec.success_observation_count == 1
    assert rec.answer_count == 1
    assert rec.old_citation_count == 1
    assert rec.new_citation_count == 1
    assert rec.integrity_status == "passed"


def test_list_eligible_runs_filters(db, seg_ids, old_run_graph):
    project_id = old_run_graph["project_id"]
    run_id = old_run_graph["run_id"]
    runs = list_eligible_runs(
        db, BackfillOptions(project_ids=(project_id,))
    )
    assert [r.id for r in runs] == [run_id]
    # 不相关的项目不入选
    assert list_eligible_runs(db, BackfillOptions(project_ids=(999,))) == []
    # 非终态分析 Run 不入选
    db.execute(
        select(MonitorRun).where(MonitorRun.id == run_id)
    ).scalar_one().analysis_status = "failed"
    db.commit()
    assert list_eligible_runs(db, BackfillOptions(project_ids=(project_id,))) == []


def test_reconcile_run_reports_counts(db, seg_ids, old_run_graph):
    run_id = old_run_graph["run_id"]
    rec = reconcile_run(db, run_id)
    assert rec.task_count == 2
    assert rec.expected_query_count == 2
    assert rec.observation_count == 0
    assert rec.answer_count == 1
    assert rec.success_observation_count == 0
    assert rec.old_citation_count == 1
    assert rec.new_citation_count == 0
    assert rec.integrity_status is None
    assert rec.passed is False
```

- [ ] **Step 2: 运行测试确认失败**

Run: `backend/.venv/Scripts/python.exe -m pytest -q backend/tests/geo_monitoring/test_observation_fact_backfill.py -v`
Expected: FAIL（`ImportError: cannot import name 'backfill_run'` 等）

- [ ] **Step 3: 实现主流程**，追加到 service 模块：

```python
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.id_generator_runtime import next_segment_ids
from app.geo_monitoring.models import Answer, AnswerCitation, MonitorRun, QueryTask
from app.geo_monitoring.observation_models import (
    CURRENT_FACT_SCHEMA_VERSION,
    CURRENT_METRIC_VERSION,
    CURRENT_NORMALIZATION_VERSION,
    Observation,
    ObservationCitation,
)
from app.geo_monitoring.repositories.observations import replace_citation_facts
from app.geo_monitoring.services.fact_integrity import (
    publish_run_after_integrity_check,
)
from app.geo_monitoring.services.fact_normalization import (
    normalize_run_observation_facts,
)


@dataclass(frozen=True)
class BackfillOptions:
    project_ids: tuple[int, ...]
    dry_run: bool = False
    rebuild: bool = False
    run_ids: tuple[int, ...] = ()


@dataclass(frozen=True)
class RunReconciliation:
    run_id: int
    task_count: int
    expected_query_count: int
    observation_count: int
    answer_count: int
    success_observation_count: int
    old_citation_count: int
    new_citation_count: int
    integrity_status: str | None
    passed: bool


def list_eligible_runs(db: Session, options: BackfillOptions) -> list[MonitorRun]:
    """入选 Run（按 id 升序）：指定 run_ids 时以显式清单为准（不再要求终态，
    用户指定为权威），仍与 project_ids 取交集、排除 is_deleted；
    未指定时取已完成且分析终态、未删除的历史 Run。"""
    stmt = (
        select(MonitorRun)
        .where(
            MonitorRun.project_id.in_(options.project_ids),
            MonitorRun.is_deleted.is_(False),
        )
        .order_by(MonitorRun.id)
    )
    if options.run_ids:
        stmt = stmt.where(MonitorRun.id.in_(options.run_ids))
    else:
        stmt = stmt.where(
            MonitorRun.status.in_(("completed", "partial_success")),
            MonitorRun.analysis_status.in_(("completed", "partial_success")),
        )
    return list(db.execute(stmt).scalars().all())


def _count(db: Session, stmt) -> int:
    return int(db.execute(stmt).scalar_one() or 0)


def reconcile_run(db: Session, run_id: int) -> RunReconciliation:
    """数量对账：旧表 vs 新表，全部满足才算 passed。"""
    run = db.get(MonitorRun, run_id)
    task_count = _count(
        db,
        select(func.count())
        .select_from(QueryTask)
        .where(QueryTask.run_id == run_id, QueryTask.is_deleted.is_(False)),
    )
    answer_count = _count(
        db,
        select(func.count())
        .select_from(Answer)
        .join(QueryTask, QueryTask.id == Answer.task_id)
        .where(QueryTask.run_id == run_id, QueryTask.is_deleted.is_(False)),
    )
    observation_count = _count(
        db,
        select(func.count())
        .select_from(Observation)
        .where(Observation.run_id == run_id),
    )
    success_observation_count = _count(
        db,
        select(func.count())
        .select_from(Observation)
        .where(Observation.run_id == run_id, Observation.status == "success"),
    )
    old_citation_count = _count(
        db,
        select(func.count())
        .select_from(AnswerCitation)
        .join(Answer, Answer.id == AnswerCitation.answer_id)
        .join(QueryTask, QueryTask.id == Answer.task_id)
        .where(QueryTask.run_id == run_id, QueryTask.is_deleted.is_(False)),
    )
    new_citation_count = _count(
        db,
        select(func.count())
        .select_from(ObservationCitation)
        .join(Observation, Observation.id == ObservationCitation.observation_id)
        .where(Observation.run_id == run_id),
    )
    integrity_status = run.fact_integrity_status if run is not None else None
    passed = (
        observation_count == task_count
        and observation_count == (run.expected_query_count if run else 0)
        and success_observation_count == answer_count
        and new_citation_count == old_citation_count
        and integrity_status == "passed"
    )
    return RunReconciliation(
        run_id=run_id,
        task_count=task_count,
        expected_query_count=run.expected_query_count if run else 0,
        observation_count=observation_count,
        answer_count=answer_count,
        success_observation_count=success_observation_count,
        old_citation_count=old_citation_count,
        new_citation_count=new_citation_count,
        integrity_status=integrity_status,
        passed=passed,
    )


def backfill_run(
    db: Session, run: MonitorRun,
) -> RunReconciliation:
    """单 Run 回填：建 Observation/引用 → 重算 → 门禁发布 → 对账。"""
    # stamp 版本字段（normalize 只处理 fact_schema_version=1 的 Run；
    # brand_scope_version 由 freeze_run_brand_scope 在 normalize 内自动计算）
    run.fact_schema_version = CURRENT_FACT_SCHEMA_VERSION
    run.normalization_version = CURRENT_NORMALIZATION_VERSION
    run.metric_version = CURRENT_METRIC_VERSION

    tasks = list(
        db.execute(
            select(QueryTask)
            .where(QueryTask.run_id == run.id, QueryTask.is_deleted.is_(False))
            .order_by(QueryTask.id)
        )
        .scalars()
        .all()
    )
    answers = {
        row.task_id: row
        for row in db.execute(
            select(Answer).where(Answer.task_id.in_([t.id for t in tasks]))
        )
        .scalars()
        .all()
    }
    citations_by_task: dict[int, list[AnswerCitation]] = {}
    if answers:
        # 必须按 answer_id 关联本 Run 自己的 answer（不能拿 task_id 过滤：
        # 旧库不同表自增序列独立，其他 Run 的 answer.id 可能恰等于本 Run 的
        # task.id，按 task_id 过滤会串入外部引用或漏写全部引用——测试环境
        # 实跑复现，见 ledger 修复记录）
        answer_by_id = {a.id: a for a in answers.values()}
        citation_rows = (
            db.execute(
                select(AnswerCitation).where(
                    AnswerCitation.answer_id.in_(list(answer_by_id))
                )
            )
            .scalars()
            .all()
        )
        for row in citation_rows:
            answer = answer_by_id[row.answer_id]
            citations_by_task.setdefault(answer.task_id, []).append(row)

    ids = next_segment_ids(len(tasks))
    observations = [
        build_observation_from_task(
            task,
            answers.get(task.id),
            project_id=run.project_id,
            normalization_version=run.normalization_version,
            fact_id=fact_id,
        )
        for task, fact_id in zip(tasks, ids, strict=True)
    ]
    db.add_all(observations)
    db.flush()

    for obs, task in zip(observations, tasks, strict=True):
        old_citations = citations_by_task.get(task.id)
        if not old_citations:
            continue
        citation_ids = next_segment_ids(len(old_citations))
        rows = [
            build_citation_from_old(
                old, observation_id=obs.id, fact_id=fact_id,
            )
            for old, fact_id in zip(old_citations, citation_ids, strict=True)
        ]
        replace_citation_facts(db, obs.id, rows)

    # 生产同款管线：重算品牌事实、引用分类复用、写 analysis_state
    normalize_run_observation_facts(db, run.id)

    # 既有完整性门禁：通过则置 fact_integrity_status=passed
    publish_run_after_integrity_check(db, run.id)

    return reconcile_run(db, run.id)
```

- [ ] **Step 4: 运行测试确认通过**

Run: `backend/.venv/Scripts/python.exe -m pytest -q backend/tests/geo_monitoring/test_observation_fact_backfill.py -v`
Expected: 通过（含 Task 1 的 13 个用例）

- [ ] **Step 5: Commit**

```bash
git add backend/app/geo_monitoring/services/observation_fact_backfill.py backend/tests/geo_monitoring/test_observation_fact_backfill.py
git commit -m "feat(backfill): 单 Run 回填主流程（observation/引用重算+完整性门禁）
Co-Authored-By: Claude <noreply@anthropic.com>"
```

---

### Task 3: 编排（eligible / skip / rebuild / dry-run / 对账报告）

**Files:**
- Modify: `backend/app/geo_monitoring/services/observation_fact_backfill.py`
- Test: `backend/tests/geo_monitoring/test_observation_fact_backfill.py`

**Interfaces:**
- Consumes: Task 2 的 `backfill_run` / `reconcile_run` / `list_eligible_runs` / `BackfillOptions`
- Produces: `plan_run(db, run) -> dict`、`backfill_projects(db, options) -> BackfillReport`

- [ ] **Step 1: 写失败测试**（追加；同时把文件顶部 import 块的 `from sqlalchemy import func, select` 改为 `from sqlalchemy import delete, func, select`）：

```python
def test_backfill_projects_skip_and_rebuild(db, seg_ids, old_run_graph):
    project_id = old_run_graph["project_id"]
    options = BackfillOptions(project_ids=(project_id,))

    report1 = backfill_projects(db, options)
    assert report1.succeeded == [old_run_graph["run_id"]]
    assert report1.failed == {}
    assert report1.skipped == []
    assert report1.passed() is True

    # 已回填的 Run 再次执行 → 跳过，不重复写
    report2 = backfill_projects(db, options)
    assert report2.skipped == [old_run_graph["run_id"]]
    assert report2.succeeded == []

    # --rebuild 重建，结果与首次一致
    report3 = backfill_projects(
        db, BackfillOptions(project_ids=(project_id,), rebuild=True)
    )
    assert report3.succeeded == [old_run_graph["run_id"]]
    rec3 = report3.reconciliations[old_run_graph["run_id"]]
    assert rec3.passed is True
    assert rec3.observation_count == 2
    assert rec3.new_citation_count == 1
    # 无残留孤儿子事实（三个子表）
    for model in (ObservationBrand, ObservationCitation, ObservationAnalysisState):
        orphan = db.scalar(
            select(func.count())
            .select_from(model)
            .outerjoin(Observation, Observation.id == model.observation_id)
            .where(Observation.id.is_(None))
        )
        assert orphan == 0


def test_dry_run_writes_nothing(db, seg_ids, old_run_graph):
    project_id = old_run_graph["project_id"]
    report = backfill_projects(
        db, BackfillOptions(project_ids=(project_id,), dry_run=True)
    )
    assert report.dry_run is True
    planned = report.planned[old_run_graph["run_id"]]
    assert planned["tasks"] == 2
    assert planned["answers"] == 1
    assert planned["citations"] == 1
    obs_count = db.scalar(
        select(func.count()).select_from(Observation)
    ) or 0
    assert obs_count == 0
    run = db.get(MonitorRun, old_run_graph["run_id"])
    assert run.fact_schema_version is None
    assert run.fact_integrity_status is None


def test_backfill_run_failure_rolls_back(db, seg_ids, old_run_graph):
    project_id = old_run_graph["project_id"]
    run_id = old_run_graph["run_id"]
    # 人为破坏：删掉 task 的 request_json → contains_brand 快照读取抛 ValueError
    db.execute(
        select(QueryTask).where(QueryTask.run_id == run_id)
    ).scalars().first().request_json = None
    db.commit()
    report = backfill_projects(db, BackfillOptions(project_ids=(project_id,)))
    assert run_id in report.failed
    assert "contains_brand" in report.failed[run_id]
    assert report.passed() is False
    # 事务回滚：无残留 observation
    assert db.scalar(
        select(func.count()).select_from(Observation)
    ) == 0
    run = db.get(MonitorRun, run_id)
    assert run.fact_schema_version is None


def test_reconcile_failure_routed_to_failed(db, seg_ids, old_run_graph):
    """对账不通过（成功 task 无 answer）→ 该 Run 计入 failed，不进 succeeded。"""
    project_id = old_run_graph["project_id"]
    run_id = old_run_graph["run_id"]
    # 删除成功回答 → success_observation_count(1) != answer_count(0)
    db.execute(delete(Answer))
    db.commit()
    report = backfill_projects(db, BackfillOptions(project_ids=(project_id,)))
    assert run_id in report.failed
    assert "reconcile_failed" in report.failed[run_id]
    assert report.succeeded == []
    assert report.passed() is False
    # publish 在管线内已提交：事实保留（该 Run 提交点语义），仅对账失败
    assert db.scalar(select(func.count()).select_from(Observation)) == 2
    run = db.get(MonitorRun, run_id)
    assert run.fact_integrity_status == "passed"
    # 再次执行不带 --rebuild：不得假绿——对账未过 → failed（existing_facts_failed_reconcile）
    report2 = backfill_projects(db, BackfillOptions(project_ids=(project_id,)))
    assert run_id in report2.failed
    assert "existing_facts_failed_reconcile" in report2.failed[run_id]
    assert run_id not in report2.skipped
    assert report2.succeeded == []
    assert report2.passed() is False
```

- [ ] **Step 2: 运行测试确认失败**

Run: `backend/.venv/Scripts/python.exe -m pytest -q backend/tests/geo_monitoring/test_observation_fact_backfill.py -v`
Expected: FAIL（`ImportError: cannot import name 'backfill_projects'` / `plan_run` 缺失）

- [ ] **Step 3: 实现编排**，追加到 service 模块：

```python
@dataclass(frozen=True)
class BackfillReport:
    dry_run: bool
    planned: dict[int, dict]
    succeeded: list[int]
    skipped: list[int]
    failed: dict[int, str]
    reconciliations: dict[int, RunReconciliation]

    def passed(self) -> bool:
        return not self.failed and all(
            rec.passed for rec in self.reconciliations.values()
        )


def _count_missing_contains_brand(db: Session, run_id: int) -> int:
    """统计 request_json 无法通过严格 contains_brand 快照读取的 task 数。"""
    rows = (
        db.execute(
            select(QueryTask.request_json).where(
                QueryTask.run_id == run_id, QueryTask.is_deleted.is_(False)
            )
        )
        .scalars()
        .all()
    )
    missing = 0
    for request_json in rows:
        if not isinstance(request_json, dict):
            missing += 1
            continue
        value = request_json.get("contains_brand")
        if type(value) is not bool:
            missing += 1
    return missing


def plan_run(db: Session, run: MonitorRun) -> dict:
    """dry-run：只读统计该 Run 的计划行数、ID 用量与执行期风险，不写库。"""
    task_count = _count(
        db,
        select(func.count())
        .select_from(QueryTask)
        .where(QueryTask.run_id == run.id, QueryTask.is_deleted.is_(False)),
    )
    answer_count = _count(
        db,
        select(func.count())
        .select_from(Answer)
        .join(QueryTask, QueryTask.id == Answer.task_id)
        .where(QueryTask.run_id == run.id, QueryTask.is_deleted.is_(False)),
    )
    citation_count = _count(
        db,
        select(func.count())
        .select_from(AnswerCitation)
        .join(Answer, Answer.id == AnswerCitation.answer_id)
        .join(QueryTask, QueryTask.id == Answer.task_id)
        .where(QueryTask.run_id == run.id, QueryTask.is_deleted.is_(False)),
    )
    existing = _count(
        db,
        select(func.count())
        .select_from(Observation)
        .where(Observation.run_id == run.id),
    )
    return {
        "run_id": run.id,
        "project_id": run.project_id,
        "status": run.status,
        "analysis_status": run.analysis_status,
        "tasks": task_count,
        "answers": answer_count,
        "citations": citation_count,
        "expected_query_count": run.expected_query_count,
        "existing": existing,
        "contains_brand_missing": _count_missing_contains_brand(db, run.id),
        "task_mismatch": task_count != run.expected_query_count,
    }


def _delete_run_facts(db: Session, run_id: int) -> None:
    """--rebuild：删除该 Run 既有新事实（子表 → 主表 → scope）。"""
    obs_ids = select(Observation.id).where(Observation.run_id == run_id).scalar_subquery()
    db.execute(
        ObservationAnalysisState.__table__.delete().where(
            ObservationAnalysisState.observation_id.in_(obs_ids)
        )
    )
    db.execute(
        ObservationBrand.__table__.delete().where(
            ObservationBrand.observation_id.in_(obs_ids)
        )
    )
    db.execute(
        ObservationCitation.__table__.delete().where(
            ObservationCitation.observation_id.in_(obs_ids)
        )
    )
    db.execute(
        Observation.__table__.delete().where(Observation.run_id == run_id)
    )
    db.execute(
        RunBrandScope.__table__.delete().where(RunBrandScope.run_id == run_id)
    )


def backfill_projects(
    db: Session, options: BackfillOptions,
) -> BackfillReport:
    """主循环：dry-run 只规划；实跑逐 Run 独立事务 + 对账 + 报告。"""
    report = BackfillReport(
        dry_run=options.dry_run,
        planned={},
        succeeded=[],
        skipped=[],
        failed={},
        reconciliations={},
    )
    runs = list_eligible_runs(db, options)
    for run in runs:
        if options.dry_run:
            planned = plan_run(db, run)
            if planned["existing"] and not options.rebuild:
                planned["action"] = "skip"
            elif planned["existing"]:
                planned["action"] = "rebuild"
            else:
                planned["action"] = "backfill"
            report.planned[run.id] = planned
            continue
        if not options.rebuild:
            existing = _count(
                db,
                select(func.count())
                .select_from(Observation)
                .where(Observation.run_id == run.id),
            )
            if existing:
                rec = reconcile_run(db, run.id)
                if not rec.passed:
                    report.failed[run.id] = (
                        "existing_facts_failed_reconcile: "
                        f"observation={rec.observation_count}/{rec.task_count} "
                        f"success_obs={rec.success_observation_count}/{rec.answer_count} "
                        f"citation={rec.new_citation_count}/{rec.old_citation_count} "
                        f"integrity={rec.integrity_status}"
                    )
                    continue
                report.skipped.append(run.id)
                continue
        try:
            if options.rebuild:
                _delete_run_facts(db, run.id)
                run.fact_integrity_status = None
                run.fact_integrity_checked_at = None
                run.fact_integrity_report_json = None
                run.brand_scope_version = None
                db.flush()
            rec = backfill_run(db, run)
            report.reconciliations[run.id] = rec
            if not rec.passed:
                # publish 已在管线内提交（该 Run 提交点，见 Global Constraints）；
                # 对账未通过按失败处理，修复根因后以 --rebuild --run-ids <id> 重建
                report.failed[run.id] = (
                    "reconcile_failed: "
                    f"observation={rec.observation_count}/{rec.task_count} "
                    f"success_obs={rec.success_observation_count}/{rec.answer_count} "
                    f"citation={rec.new_citation_count}/{rec.old_citation_count} "
                    f"integrity={rec.integrity_status}"
                )
                continue
            report.succeeded.append(run.id)
        except Exception as exc:  # noqa: BLE001 — 运维脚本逐 Run 容错
            db.rollback()
            report.failed[run.id] = f"{type(exc).__name__}: {exc}"
    return report
```

注意：Step 3 需要把 `RunBrandScope`、`ObservationAnalysisState`、`ObservationBrand` 加入 import（Task 3 的 `_delete_run_facts` 使用），在现有 import 块追加：

```python
from app.geo_monitoring.observation_models import (
    CURRENT_FACT_SCHEMA_VERSION,
    CURRENT_METRIC_VERSION,
    CURRENT_NORMALIZATION_VERSION,
    Observation,
    ObservationAnalysisState,
    ObservationBrand,
    ObservationCitation,
    RunBrandScope,
)
```

- [ ] **Step 4: 运行测试确认通过**

Run: `backend/.venv/Scripts/python.exe -m pytest -q backend/tests/geo_monitoring/test_observation_fact_backfill.py -v`
Expected: 全部通过

- [ ] **Step 5: Commit**

```bash
git add backend/app/geo_monitoring/services/observation_fact_backfill.py backend/tests/geo_monitoring/test_observation_fact_backfill.py
git commit -m "feat(backfill): 多 Run 编排与对账报告（skip/rebuild/dry-run/失败回滚）
Co-Authored-By: Claude <noreply@anthropic.com>"
```

---

### Task 4: CLI 脚本 + 回归验证

**Files:**
- Create: `backend/scripts/backfill_observation_facts.py`

**Interfaces:**
- Consumes: `app.core.database.SessionLocal`、`app.core.id_generator_runtime.initialize_id_generator / shutdown_id_generator`、Task 3 的 `BackfillOptions / BackfillReport / backfill_projects`

- [ ] **Step 1: 创建 CLI 脚本**

```python
"""四个项目历史 Observation 事实回填运维脚本（生产）。

用法（backend/ 目录下，使用 .venv）::

    .venv\\Scripts\\python.exe scripts\\backfill_observation_facts.py \\
        --project-ids 196,198,199,200 --dry-run
    .venv\\Scripts\\python.exe scripts\\backfill_observation_facts.py \\
        --project-ids 196,198,199,200
    .venv\\Scripts\\python.exe scripts\\backfill_observation_facts.py \\
        --project-ids 196,198,199,200 --run-ids 123,456 --rebuild

只读旧表；新事实 ID 来自生产号段（ID_SEGMENT_NAMESPACE）。执行前请先备份数据库；
先 --dry-run 审阅计划，再实跑并以对账报告确认"不遗漏"。退出码 0 = 全部对账通过。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

# 允许以 `python scripts/backfill_observation_facts.py` 直接运行
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.database import SessionLocal  # noqa: E402
from app.core.id_generator_runtime import (  # noqa: E402
    initialize_id_generator,
    shutdown_id_generator,
)
from app.geo_monitoring.services.observation_fact_backfill import (  # noqa: E402
    BackfillOptions,
    backfill_projects,
)


def _parse_id_list(raw: str, arg_name: str) -> tuple[int, ...]:
    """解析逗号分隔的 ID 列表；空或畸形输入报 argparse 错而非 traceback。"""
    try:
        ids = tuple(int(part) for part in raw.split(",") if part.strip())
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            f"{arg_name} 必须是逗号分隔的整数"
        ) from exc
    if not ids:
        raise argparse.ArgumentTypeError(f"{arg_name} 不能为空")
    return ids


def _parse_run_ids(raw: str) -> tuple[int, ...]:
    """解析 --run-ids：平铺（123,456）或按项目分组（196:1,2;198:3,4）。

    分组形式仅用于组织与可读性（审计）；最终以 run_id 集合与
    --project-ids 取交集。空或畸形输入报 argparse 错而非 traceback。
    """
    parts = [part.strip() for part in raw.split(";") if part.strip()]
    if not parts:
        raise argparse.ArgumentTypeError("--run-ids 不能为空")
    run_ids: list[int] = []
    for part in parts:
        if ":" in part:
            project_part, _, ids_part = part.partition(":")
            try:
                int(project_part.strip())
            except ValueError as exc:
                raise argparse.ArgumentTypeError(
                    "--run-ids 分组格式须为 项目ID:run1,run2（如 196:1,2）"
                ) from exc
            for item in ids_part.split(","):
                item = item.strip()
                if not item:
                    continue
                try:
                    run_ids.append(int(item))
                except ValueError as exc:
                    raise argparse.ArgumentTypeError(
                        "--run-ids 必须是逗号分隔的整数"
                    ) from exc
        else:
            for item in part.split(","):
                item = item.strip()
                if not item:
                    continue
                try:
                    run_ids.append(int(item))
                except ValueError as exc:
                    raise argparse.ArgumentTypeError(
                        "--run-ids 必须是逗号分隔的整数"
                    ) from exc
    if not run_ids:
        raise argparse.ArgumentTypeError("--run-ids 不能为空")
    return tuple(run_ids)


def _print_report(report) -> None:
    if report.dry_run:
        print("=== dry-run 计划（不写库）===")
        for run_id, planned in sorted(report.planned.items()):
            print(
                f"run_id={run_id} project_id={planned['project_id']} "
                f"status={planned['status']}/{planned['analysis_status']} "
                f"action={planned['action']} "
                f"tasks={planned['tasks']} answers={planned['answers']} "
                f"citations={planned['citations']} "
                f"expected_query_count={planned['expected_query_count']} "
                f"contains_brand_missing={planned['contains_brand_missing']} "
                f"task_mismatch={planned['task_mismatch']}"
            )
        risky = [
            run_id for run_id, planned in sorted(report.planned.items())
            if planned["contains_brand_missing"] or planned["task_mismatch"]
        ]
        if risky:
            print(f"⚠️ 风险 Run（实跑会失败或需人工审阅，见 --rebuild/补救说明）：{risky}")
        print(f"计划 Run 数：{len(report.planned)}")
        return
    print("=== 回填结果 ===")
    print(f"成功：{report.succeeded}")
    print(f"跳过（已有事实）：{report.skipped}")
    print(f"失败：{report.failed}")
    for run_id, rec in sorted(report.reconciliations.items()):
        print(
            f"run_id={run_id} passed={rec.passed} "
            f"observation={rec.observation_count}/{rec.task_count} "
            f"success_obs={rec.success_observation_count}/{rec.answer_count} "
            f"citation={rec.new_citation_count}/{rec.old_citation_count} "
            f"expected={rec.expected_query_count} "
            f"integrity={rec.integrity_status}"
        )
    print(f"对账全部通过：{report.passed()}")


def main() -> int:
    parser = argparse.ArgumentParser(description="四个项目历史 Observation 事实回填")
    parser.add_argument(
        "--project-ids",
        required=True,
        type=lambda raw: _parse_id_list(raw, "--project-ids"),
        help="逗号分隔的项目 ID，例如 196,198,199,200",
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="只读规划，不写库"
    )
    parser.add_argument(
        "--rebuild", action="store_true", help="重建已有事实（先删后建）"
    )
    parser.add_argument(
        "--run-ids", default=None,
        type=_parse_run_ids,
        help="Run ID 清单：平铺（123,456）或按项目分组（196:1,2;198:3,4）；"
             "给出后仅处理这些 Run（不再要求状态终态，以清单为准）",
    )
    args = parser.parse_args()

    project_ids = args.project_ids
    run_ids = args.run_ids or ()
    options = BackfillOptions(
        project_ids=project_ids,
        dry_run=args.dry_run,
        rebuild=args.rebuild,
        run_ids=run_ids,
    )

    db = SessionLocal()
    try:
        initialize_id_generator(SessionLocal)
        report = backfill_projects(db, options)
        _print_report(report)
        return 0 if report.passed() else 1
    finally:
        shutdown_id_generator()
        db.close()


if __name__ == "__main__":
    sys.exit(main())
```

- [ ] **Step 2: 脚本静态验证**

Run: `backend/.venv/Scripts/python.exe -m py_compile backend/scripts/backfill_observation_facts.py`
Expected: 无输出、退出码 0

- [ ] **Step 3: 全量回归**

Run: `backend/.venv/Scripts/python.exe -m pytest -q backend/tests/geo_monitoring/test_observation_fact_backfill.py`
Expected: 全部通过（Task 1–3 用例，现 20 个；含测试环境实跑后新增的引用按
answer_id 关联用例）
Run: `backend/.venv/Scripts/python.exe -m pytest -q backend/tests/geo_monitoring`
Expected: 无回归（既有 geo_monitoring 套件全绿）

- [ ] **Step 4: 检查 diff 与编码**

Run: `git diff --check && git status --short`
Expected: 无 whitespace 错误；改动仅含本计划三个文件

- [ ] **Step 5: CodeGraph 同步**（若根目录存在 `.codegraph/`）

Run: `codegraph status` → 若有源码变更待索引：`codegraph sync` → `codegraph status`；索引失败单独报告，不推翻已通过测试

- [ ] **Step 6: Commit**

```bash
git add backend/scripts/backfill_observation_facts.py
git commit -m "feat(backfill): 历史 Observation 事实回填 CLI 脚本
Co-Authored-By: Claude <noreply@anthropic.com>"
```

---

## 生产执行（不在代码任务内，计划完成后由用户显式授权）

1. 备份数据库（AGENTS.md 要求）。
2. `backend\.venv\Scripts\python.exe scripts\backfill_observation_facts.py --project-ids 196,198,199,200 --run-ids "196:...;198:...;199:...;200:..." --dry-run` 审阅计划（`--run-ids` 按项目分组指定目标 Run 清单，可省略以回退到"已完成 Run"入选条件）：核对每 Run `tasks` 与 `expected_query_count` 一致、`contains_brand_missing` 与 `task_mismatch` 为 0；有风险 Run 先修复历史数据（如补齐 `request_json.contains_brand` 为严格 bool）再实跑。
3. 实跑 `... --project-ids 196,198,199,200 --run-ids "196:...;198:...;199:...;200:..."`，确认最终报告"对账全部通过：True"。
4. 失败 Run 修复原因后以 `--rebuild --run-ids <id>` 单独重跑（skip 路径会先对账——已存在但对账不通过的 Run 报 `existing_facts_failed_reconcile`，不会假绿）。
5. 部分成功 Run（task_count < expected_query_count）按设计进入 failed：人工确认数据后，显式授权修正 `expected_query_count` 或调整入选范围，再 `--rebuild` 重跑。
6. 在 `docs/change-notes/_integration-log.md` 追加一行执行记录（时间、项目、Run 数、对账结果）。

## 自审记录（对照 spec）

- §2 入选条件（status/analysis_status 终态、跳过已有；`--run-ids` 指定时以显式清单为准）→ Task 3 `list_eligible_runs` + skip 分支 ✅
- §4 映射（逐 task、contains_brand 快照、citation 直映射、版本 stamp）→ Task 1/2 ✅
- §5 流程 1–9 → Task 2 `backfill_run` ✅
- §6 幂等与安全（事务、rebuild、dry-run、备份）→ Task 3 + 生产执行段 ✅
- §7 数量对账六项 → Task 2 `reconcile_run` + Task 3 报告 ✅
- §8 脚本形态（参数/启动模式）→ Task 4 ✅
- §9 测试（映射单测 + SQLite E2E + dry-run/幂等）→ Task 1–3 ✅
- §10 无契约变化、不新增 change-note → 生产执行段仅记录 _integration-log ✅
