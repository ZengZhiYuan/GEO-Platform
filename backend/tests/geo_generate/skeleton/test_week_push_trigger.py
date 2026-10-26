"""finalize → 周配置推送触发接线测试。

SPEC「2026-10-17-骨架周配置推送中台」§5：try_finalize_run 转终态且事务提交后
触发推送；failed 不推；推送异常不影响调用方返回值与 run 终态。
"""

from __future__ import annotations

from datetime import datetime

import pytest

from app.geo_generate.services.skeleton import week_push
from app.geo_generate.services.skeleton.week_push import maybe_push_after_finalize
from tests.geo_generate.skeleton.conftest import _seed_run
from tests.geo_generate.skeleton.test_combo_execution import (
    NOW,
    TENANT_ID,
    FakeLlm,
    _combo_and_snapshot,
    _insert_classifications,
    _persist,
    _run_execute,
    _seed_combo_task,
)
from app.geo_generate.models import SkeletonAnalysisRun, SkeletonTask
from app.geo_monitoring.models import MonitorProject

PUSH_NOW = datetime(2026, 10, 17, 12, 0, 0)


def _reload_run(db, run):
    """persist 内部 close 了 session，expire 后按主键重新加载。"""
    db.expire_all()
    return db.get(SkeletonAnalysisRun, run.id)


@pytest.fixture
def project(db) -> MonitorProject:
    row = MonitorProject(
        project_name="周配置推送接线",
        status="active",
        tenant_id=TENANT_ID,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


@pytest.fixture
def run(db, project) -> SkeletonAnalysisRun:
    return _seed_run(
        db,
        project_id=project.id,
        tenant_id=project.tenant_id,
        status="running",
        params=None,
        url_total=3,
        url_fetch_succeeded=3,
        url_classified=3,
        combo_total=1,
    )


# ---- maybe_push_after_finalize：terminal 过滤 -----------------------------


@pytest.fixture
def push_spy(monkeypatch):
    calls: list[dict] = []

    def _fake(db, *, run_id, now, client=None):
        calls.append({"run_id": run_id, "now": now})

    monkeypatch.setattr(week_push, "push_week_config_for_run", _fake)
    return calls


def test_maybe_push_after_finalize_pushes_terminal_states(push_spy, db):
    maybe_push_after_finalize(db, run_id=7, terminal="succeeded", now=PUSH_NOW)
    maybe_push_after_finalize(db, run_id=8, terminal="partial_success", now=PUSH_NOW)

    assert [c["run_id"] for c in push_spy] == [7, 8]


def test_maybe_push_after_finalize_ignores_failed_and_none(push_spy, db):
    maybe_push_after_finalize(db, run_id=7, terminal="failed", now=PUSH_NOW)
    maybe_push_after_finalize(db, run_id=8, terminal=None, now=PUSH_NOW)

    assert push_spy == []


# ---- 集成：combo 真实持久化路径（事务提交后触发） --------------------------


def _prepare_executable_combo(db, run, project):
    from tests.geo_generate.skeleton.test_combo_execution import URL_A, URL_B, _cited

    urls = [_cited(URL_A, citation_count=3), _cited(URL_B, citation_count=1)]
    _insert_classifications(db, run_id=run.id, project_id=project.id, urls=urls)
    combo, snapshot = _combo_and_snapshot(urls)
    task = _seed_combo_task(db, run=run, snapshot=snapshot)
    return combo, snapshot, task


def test_persist_success_finalizes_and_triggers_push(db, project, run, push_spy, monkeypatch):
    combo, snapshot, task = _prepare_executable_combo(db, run, project)
    result, llm_url_hashes, analysis_evidence = _run_execute(
        combo, snapshot, select_k=5, llm=FakeLlm(), run_id=run.id
    )
    assert result.status == "succeeded"

    outcome = _persist(
        db,
        lambda: db,
        run=run,
        task=task,
        combo=combo,
        snapshot=snapshot,
        result=result,
        llm_url_hashes=llm_url_hashes,
        analysis_evidence=analysis_evidence,
    )

    assert outcome == "succeeded"
    assert _reload_run(db, run).status == "succeeded"
    assert [c["run_id"] for c in push_spy] == [run.id]
    assert push_spy[0]["now"] == NOW


def test_persist_failure_finalizes_failed_without_push(db, project, run, push_spy):
    from app.geo_generate.services.skeleton.combo_execution import (
        _TaskContext,
        _persist_failure,
    )
    from tests.geo_generate.skeleton.test_combo_execution import URL_A, _cited

    urls = [_cited(URL_A, citation_count=1)]
    _insert_classifications(db, run_id=run.id, project_id=project.id, urls=urls)
    _combo, snapshot = _combo_and_snapshot(urls)
    task = _seed_combo_task(db, run=run, snapshot=snapshot)
    run.combo_total = 1
    db.commit()

    ctx = _TaskContext(
        task_id=task.id,
        run_id=run.id,
        project_id=run.project_id,
        tenant_id=run.tenant_id,
        normalized_domain="example.com",
        site_name="示例站",
        article_type_code="form_howto",
        article_subtype_code="guide_single_day",
        article_type_name="单日游攻略",
        snapshot=snapshot,
        params=dict(run.params or {}),
        unauthorized=False,
        run_missing=False,
    )
    outcome = _persist_failure(
        lambda: db,
        ctx=ctx,
        claimed_attempt=1,
        now=NOW,
        summary={"message": "llm_error"},
    )

    assert outcome == "failed"
    assert _reload_run(db, run).status == "failed"
    assert push_spy == []


def test_reconciliation_finalize_triggers_push(db, push_spy):
    """reconciliation 兜底 finalize 路径同样触发推送（failed 记录不阻断重试）。"""
    from app.geo_generate.services.skeleton import reconciliation

    run = _seed_run(
        db,
        status="running",
        url_total=1,
        url_fetch_succeeded=1,
        url_classified=1,
        combo_total=1,
        combo_succeeded=1,
    )
    task = SkeletonTask(
        run_id=run.id,
        tenant_id=run.tenant_id,
        kind="combo",
        normalized_domain="example.com",
        article_type_code="form_howto",
        article_subtype_code="guide_single_day",
        input_snapshot={"urls": []},
        status="succeeded",
    )
    db.add(task)
    db.commit()
    db.refresh(task)
    # integrity 校验要求 succeeded combo 必须有 guide 行
    from app.geo_generate.models import SkeletonArticleGuide

    db.add(
        SkeletonArticleGuide(
            skeleton_task_id=task.id,
            run_id=run.id,
            tenant_id=run.tenant_id,
            article_type_code="form_howto",
            article_subtype_code="guide_single_day",
            status="succeeded",
        )
    )
    db.commit()

    now = datetime(2026, 10, 17, 12, 0, 0)
    repaired, finalized = reconciliation._repair_and_finalize(
        lambda: db, run.id, now=now
    )

    assert finalized is True
    assert [c["run_id"] for c in push_spy] == [run.id]
