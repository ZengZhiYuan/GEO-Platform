"""骨架分析 reconciliation：补投、lease 回收、stale Planner、计数修复、遗漏 finalize。"""

from __future__ import annotations

import hashlib
from datetime import timedelta

from sqlalchemy import select

from app.geo_generate.models import (
    SkeletonAnalysisRun,
    SkeletonArticleGuide,
    SkeletonTask,
    SkeletonUrlClassification,
)
from app.geo_generate.repositories import skeleton as skeleton_repo
from app.geo_generate.repositories import skeleton_tasks as tasks_repo
from app.geo_generate.services.skeleton import reconciliation as recon
from app.geo_generate.services.skeleton.reconciliation import (
    ReconciliationResult,
    reconcile_skeleton_tasks,
)
from tests.geo_generate.skeleton.conftest import (
    NOW,
    WINDOW_END,
    WINDOW_START,
    _seed_run,
)

STALE_AFTER = timedelta(seconds=300)
CODE_HOWTO = "form_howto"
CODE_FAQ = "form_faq"


def _url_hash(url: str) -> str:
    return hashlib.sha256(url.encode("utf-8")).hexdigest()


def _snapshot_url(url: str) -> dict:
    return {
        "url": url,
        "normalized_url": url,
        "title": f"title-{url}",
        "citation_count": 1,
        "ai_platform_counts": {"deepseek": 1},
        "quoted_texts": [f"quote-{url}"],
    }


def _classification_task(run: SkeletonAnalysisRun, domain: str, **overrides) -> dict:
    urls = overrides.pop("urls", [])
    row = {
        "run_id": run.id,
        "tenant_id": run.tenant_id,
        "kind": "classification",
        "normalized_domain": domain,
        "site_name": domain,
        "input_snapshot": {
            "urls": [_snapshot_url(url) for url in urls],
        },
        "status": "pending",
    }
    row.update(overrides)
    return row


def _combo_task(
    run: SkeletonAnalysisRun, domain: str, article_type_code: str, **overrides
) -> dict:
    row = {
        "run_id": run.id,
        "tenant_id": run.tenant_id,
        "kind": "combo",
        "normalized_domain": domain,
        "article_type_code": article_type_code,
        "article_type_name": article_type_code,
        "input_snapshot": {"urls": []},
        "status": "pending",
    }
    row.update(overrides)
    return row


def _url_row(
    run: SkeletonAnalysisRun,
    url: str,
    *,
    article_type_code: str | None,
    fetch_status: str = "succeeded",
    fetch_method: str | None = "trafilatura",
) -> dict:
    domain = url.split("/")[2]
    return {
        "run_id": run.id,
        "project_id": run.project_id,
        "tenant_id": run.tenant_id,
        "normalized_domain": domain,
        "url": url,
        "normalized_url": url,
        "url_hash": _url_hash(url),
        "article_type_code": article_type_code,
        "citation_count": 1,
        "classification_prompt_version": 1,
        "fetch_status": fetch_status,
        "fetch_method": fetch_method,
    }


def _guide_row(
    task_id: int,
    *,
    status: str,
    tenant_id: int | None = 9,
) -> dict:
    return {
        "skeleton_task_id": task_id,
        "tenant_id": tenant_id,
        "status": status,
        "url_count": 1,
        "citation_count": 1,
    }


def _reconcile(
    session_factory,
    *,
    dispatched: list[int] | None = None,
    planners: list[int] | None = None,
    dispatch_tasks=None,
    dispatch_planner=None,
    task_limit: int = 200,
    run_limit: int = 50,
) -> ReconciliationResult:
    sent = dispatched if dispatched is not None else []
    planned = planners if planners is not None else []
    return reconcile_skeleton_tasks(
        session_factory,
        now=NOW,
        dispatch_tasks=dispatch_tasks or sent.extend,
        dispatch_planner=dispatch_planner or planned.append,
        task_limit=task_limit,
        run_limit=run_limit,
    )


def _refresh_run(db, run_id: int) -> SkeletonAnalysisRun:
    db.expire_all()
    row = db.get(SkeletonAnalysisRun, run_id)
    assert row is not None
    db.refresh(row)
    return row


def _refresh_task(db, task_id: int) -> SkeletonTask:
    db.expire_all()
    row = db.get(SkeletonTask, task_id)
    assert row is not None
    db.refresh(row)
    return row


def test_dispatches_due_pending_classification_and_combo_skips_future(
    db, session_factory
):
    run = _seed_run(db, status="running")
    due_cls, future_cls = tasks_repo.create_classification_tasks(
        db,
        [
            _classification_task(
                run, "due-cls.example", next_dispatch_at=NOW - timedelta(seconds=1)
            ),
            _classification_task(
                run, "future-cls.example", next_dispatch_at=NOW + timedelta(hours=1)
            ),
        ],
    )
    due_combo, future_combo = tasks_repo.insert_combo_tasks(
        db,
        [
            _combo_task(
                run,
                "due-combo.example",
                CODE_HOWTO,
                next_dispatch_at=NOW,
            ),
            _combo_task(
                run,
                "future-combo.example",
                CODE_FAQ,
                next_dispatch_at=NOW + timedelta(minutes=5),
            ),
        ],
    )
    db.commit()
    dispatched: list[int] = []

    result = _reconcile(session_factory, dispatched=dispatched)

    assert dispatched == [due_cls.id, due_combo.id]
    assert result.dispatched == 2
    assert future_cls.id not in dispatched
    assert future_combo.id not in dispatched


def test_resets_expired_running_below_max_then_redispatches(db, session_factory):
    run = _seed_run(db, status="running")
    (task,) = tasks_repo.create_classification_tasks(
        db,
        [
            _classification_task(
                run,
                "expired.example",
                status="running",
                attempt_count=1,
                lease_expires_at=NOW - timedelta(seconds=1),
                dispatched_at=NOW - timedelta(minutes=10),
                next_dispatch_at=NOW + timedelta(hours=1),
            )
        ],
    )
    db.commit()
    dispatched: list[int] = []

    result = _reconcile(session_factory, dispatched=dispatched)

    refreshed = _refresh_task(db, task.id)
    assert refreshed.status == "pending"
    assert refreshed.lease_expires_at is None
    assert refreshed.dispatched_at is None
    assert refreshed.next_dispatch_at == NOW
    assert dispatched == [task.id]
    assert result.reset_expired == 1
    assert result.failed_expired == 0
    assert result.dispatched == 1


def test_expired_classification_at_max_attempts_writes_null_rows_no_combo(
    db, session_factory
):
    urls = ["https://max.example/a", "https://max.example/b"]
    run = _seed_run(
        db, status="running", url_total=2, url_fetch_succeeded=0,
        url_classified=0, url_classification_failed=0
    )
    (task,) = tasks_repo.create_classification_tasks(
        db,
        [
            _classification_task(
                run,
                "max.example",
                urls=urls,
                status="running",
                attempt_count=2,
                lease_expires_at=NOW - timedelta(seconds=1),
            )
        ],
    )
    db.commit()
    dispatched: list[int] = []

    result = _reconcile(session_factory, dispatched=dispatched)
    again = _reconcile(session_factory, dispatched=[])

    refreshed_task = _refresh_task(db, task.id)
    assert refreshed_task.status == "failed"
    assert refreshed_task.error_summary is not None
    rows = list(
        db.execute(
            select(SkeletonUrlClassification).where(
                SkeletonUrlClassification.run_id == run.id,
                SkeletonUrlClassification.is_deleted.is_(False),
            )
        )
        .scalars()
        .all()
    )
    assert {row.url: row.article_type_code for row in rows} == {
        "https://max.example/a": None,
        "https://max.example/b": None,
    }
    combos = list(
        db.execute(
            select(SkeletonTask).where(
                SkeletonTask.run_id == run.id,
                SkeletonTask.kind == "combo",
                SkeletonTask.is_deleted.is_(False),
            )
        )
        .scalars()
        .all()
    )
    refreshed_run = _refresh_run(db, run.id)
    assert combos == []
    # lease 耗尽且未抓取：全部 URL 计 fetch_failed 占位，分类计数为 0
    assert refreshed_run.url_fetch_failed == 2
    assert refreshed_run.url_classification_failed == 0
    assert refreshed_run.url_classified == 0
    assert refreshed_run.combo_total == 0
    assert dispatched == []
    assert result.failed_expired == 1
    assert again.failed_expired == 0
    assert refreshed_run.url_classification_failed == 0


def test_expired_combo_at_max_attempts_increments_combo_failed_once(
    db, session_factory
):
    run = _seed_run(
        db,
        status="running",
        url_total=1,
        url_fetch_succeeded=1,
        url_classified=1,
        combo_total=1,
        combo_failed=0,
    )
    (task,) = tasks_repo.insert_combo_tasks(
        db,
        [
            _combo_task(
                run,
                "combo-max.example",
                CODE_HOWTO,
                status="running",
                attempt_count=2,
                lease_expires_at=NOW - timedelta(seconds=5),
            )
        ],
    )
    db.commit()

    result = _reconcile(session_factory, dispatched=[])
    again = _reconcile(session_factory, dispatched=[])

    refreshed_task = _refresh_task(db, task.id)
    refreshed_run = _refresh_run(db, run.id)
    assert refreshed_task.status == "failed"
    assert refreshed_run.combo_failed == 1
    assert refreshed_run.combo_total == 1
    assert result.failed_expired == 1
    assert again.failed_expired == 0
    assert refreshed_run.combo_failed == 1


def test_pending_run_without_tasks_dispatches_planner_when_started_at_null(
    db, session_factory
):
    run = _seed_run(db, status="pending", started_at=None)
    planners: list[int] = []

    result = _reconcile(session_factory, planners=planners)

    assert planners == [run.id]
    assert result.planners_dispatched == 1
    assert _refresh_run(db, run.id).started_at is None


def test_stale_planner_clears_started_at_then_dispatches(db, session_factory):
    run = _seed_run(
        db,
        status="pending",
        started_at=NOW - STALE_AFTER - timedelta(seconds=1),
    )
    planners: list[int] = []

    result = _reconcile(session_factory, planners=planners)

    refreshed = _refresh_run(db, run.id)
    assert refreshed.started_at is None
    assert refreshed.status == "pending"
    assert planners == [run.id]
    assert result.planners_dispatched == 1


def test_young_planner_is_not_preempted(db, session_factory):
    run = _seed_run(
        db,
        status="pending",
        started_at=NOW - timedelta(seconds=30),
    )
    planners: list[int] = []

    result = _reconcile(session_factory, planners=planners)

    refreshed = _refresh_run(db, run.id)
    assert refreshed.started_at == NOW - timedelta(seconds=30)
    assert planners == []
    assert result.planners_dispatched == 0


def test_repairs_drifted_parent_counters_from_terminal_tasks(db, session_factory):
    run = _seed_run(
        db,
        status="running",
        url_total=3,
        url_fetch_succeeded=0,
        url_classified=0,
        url_classification_failed=0,
        combo_total=0,
        combo_succeeded=0,
        combo_skipped=0,
        combo_failed=0,
    )
    tasks_repo.create_classification_tasks(
        db,
        [
            _classification_task(run, "ok.example", status="succeeded"),
            _classification_task(run, "bad.example", status="failed"),
        ],
    )
    combos = tasks_repo.insert_combo_tasks(
        db,
        [
            _combo_task(run, "ok.example", CODE_HOWTO, status="succeeded"),
            _combo_task(run, "ok.example", CODE_FAQ, status="succeeded"),
            _combo_task(run, "ok.example", "form_news", status="failed"),
        ],
    )
    skeleton_repo.bulk_insert_classifications(
        db,
        [
            _url_row(run, "https://ok.example/a", article_type_code=CODE_HOWTO),
            _url_row(run, "https://ok.example/b", article_type_code=CODE_FAQ),
            _url_row(run, "https://bad.example/a", article_type_code=None),
        ],
    )
    skeleton_repo.insert_guides(
        db,
        [
            _guide_row(combos[0].id, status="succeeded"),
            _guide_row(combos[1].id, status="skipped"),
        ],
    )
    db.commit()

    result = _reconcile(session_factory)

    refreshed = _refresh_run(db, run.id)
    assert refreshed.url_classified == 2
    assert refreshed.url_classification_failed == 1
    assert refreshed.combo_total == 3
    assert refreshed.combo_succeeded == 1
    assert refreshed.combo_skipped == 1
    assert refreshed.combo_failed == 1
    assert result.counters_repaired == 1
    assert refreshed.status == "partial_success"
    assert result.runs_finalized == 1


def test_does_not_rewrite_historical_terminal_parent_counters(db, session_factory):
    run = _seed_run(
        db,
        status="succeeded",
        url_total=10,
        url_fetch_succeeded=10,
        url_classified=9,
        url_classification_failed=1,
        combo_total=5,
        combo_succeeded=5,
        combo_skipped=0,
        combo_failed=0,
        completed_at=NOW - timedelta(days=3),
    )
    db.commit()

    result = _reconcile(session_factory)

    refreshed = _refresh_run(db, run.id)
    assert refreshed.url_classified == 9
    assert refreshed.url_classification_failed == 1
    assert refreshed.combo_total == 5
    assert refreshed.combo_succeeded == 5
    assert refreshed.status == "succeeded"
    assert result.counters_repaired == 0
    assert result.runs_finalized == 0
    assert result.planners_dispatched == 0


def test_finalizes_running_parent_when_all_tasks_terminal(db, session_factory):
    run = _seed_run(
        db,
        status="running",
        url_total=2,
        url_fetch_succeeded=2,
        url_classified=2,
        url_classification_failed=0,
        combo_total=2,
        combo_succeeded=2,
        combo_skipped=0,
        combo_failed=0,
    )
    tasks_repo.create_classification_tasks(
        db,
        [
            _classification_task(run, "a.example", status="succeeded"),
            _classification_task(run, "b.example", status="succeeded"),
        ],
    )
    combos = tasks_repo.insert_combo_tasks(
        db,
        [
            _combo_task(run, "a.example", CODE_HOWTO, status="succeeded"),
            _combo_task(run, "b.example", CODE_HOWTO, status="succeeded"),
        ],
    )
    skeleton_repo.bulk_insert_classifications(
        db,
        [
            _url_row(run, "https://a.example/1", article_type_code=CODE_HOWTO),
            _url_row(run, "https://b.example/1", article_type_code=CODE_HOWTO),
        ],
    )
    skeleton_repo.insert_guides(
        db,
        [
            _guide_row(combos[0].id, status="succeeded"),
            _guide_row(combos[1].id, status="succeeded"),
        ],
    )
    db.commit()

    result = _reconcile(session_factory)

    refreshed = _refresh_run(db, run.id)
    assert refreshed.status == "succeeded"
    assert refreshed.completed_at == NOW
    assert result.runs_finalized == 1


def test_task_and_run_batch_limits_use_stable_sort(db, session_factory):
    run = _seed_run(db, status="running", project_id=1)
    later, earlier, newest = tasks_repo.create_classification_tasks(
        db,
        [
            _classification_task(
                run, "later.example", next_dispatch_at=NOW - timedelta(seconds=1)
            ),
            _classification_task(
                run, "earlier.example", next_dispatch_at=NOW - timedelta(minutes=2)
            ),
            _classification_task(run, "newest.example", next_dispatch_at=NOW),
        ],
    )
    pending_runs = [
        _seed_run(db, status="pending", project_id=10 + index, started_at=None)
        for index in range(3)
    ]
    db.commit()
    dispatched: list[int] = []
    planners: list[int] = []

    result = _reconcile(
        session_factory,
        dispatched=dispatched,
        planners=planners,
        task_limit=2,
        run_limit=2,
    )

    assert dispatched == [earlier.id, later.id]
    assert newest.id not in dispatched
    assert planners == [pending_runs[0].id, pending_runs[1].id]
    assert pending_runs[2].id not in planners
    assert result.dispatched == 2
    assert result.planners_dispatched == 2


def test_per_item_failure_does_not_abort_batch(db, session_factory):
    due_run = _seed_run(db, status="running", project_id=1)
    first_due, second_due = tasks_repo.create_classification_tasks(
        db,
        [
            _classification_task(
                due_run, "first-due.example", next_dispatch_at=NOW - timedelta(minutes=2)
            ),
            _classification_task(
                due_run, "second-due.example", next_dispatch_at=NOW - timedelta(minutes=1)
            ),
        ],
    )
    planner_a = _seed_run(db, status="pending", project_id=21, started_at=None)
    planner_b = _seed_run(db, status="pending", project_id=22, started_at=None)
    db.commit()
    dispatched: list[int] = []
    planners: list[int] = []

    def _flaky_tasks(ids):
        dispatched.extend(list(ids))
        raise RuntimeError("broker down")

    def _flaky_planner(run_id: int) -> None:
        if run_id == planner_a.id:
            raise RuntimeError("planner send failed")
        planners.append(run_id)

    result = reconcile_skeleton_tasks(
        session_factory,
        now=NOW,
        dispatch_tasks=_flaky_tasks,
        dispatch_planner=_flaky_planner,
        task_limit=200,
        run_limit=50,
    )

    assert first_due.id in dispatched
    assert second_due.id in dispatched
    assert planner_b.id in planners
    assert planner_a.id not in planners
    assert result.dispatched == 0
    assert result.planners_dispatched == 1


def test_repair_skips_when_parent_counters_change_concurrently(
    db, session_factory, monkeypatch
):
    run = _seed_run(
        db,
        status="running",
        url_total=1,
        url_fetch_succeeded=1,
        url_classified=1,
        url_classification_failed=0,
        combo_total=1,
        combo_succeeded=0,
        combo_skipped=0,
        combo_failed=0,
    )
    tasks_repo.create_classification_tasks(
        db, [_classification_task(run, "ok.example", status="succeeded")]
    )
    combos = tasks_repo.insert_combo_tasks(
        db, [_combo_task(run, "ok.example", CODE_HOWTO, status="succeeded")]
    )
    skeleton_repo.bulk_insert_classifications(
        db, [_url_row(run, "https://ok.example/1", article_type_code=CODE_HOWTO)]
    )
    skeleton_repo.insert_guides(
        db, [_guide_row(combos[0].id, status="succeeded")]
    )
    db.commit()

    from app.geo_generate.services.skeleton import reconciliation as recon

    original = skeleton_repo.replace_running_counters

    def _racy_replace(db, *, run_id, counters, **kwargs):
        other = session_factory()
        try:
            skeleton_repo.atomic_increment_after_classification(
                other,
                run_id=run_id,
                classified_delta=0,
                failed_delta=0,
                combo_delta=1,
            )
            other.commit()
        finally:
            other.close()
        return original(db, run_id=run_id, counters=counters, **kwargs)

    monkeypatch.setattr(recon.skeleton_repo, "replace_running_counters", _racy_replace)

    result = _reconcile(session_factory)
    refreshed = _refresh_run(db, run.id)
    assert refreshed.status == "running"
    assert refreshed.combo_total == 2
    assert refreshed.combo_succeeded == 0
    assert result.counters_repaired == 0
    assert result.runs_finalized == 0


def test_young_planners_do_not_starve_running_finalize(db, session_factory):
    for index in range(51):
        _seed_run(
            db,
            status="pending",
            project_id=100 + index,
            started_at=NOW - timedelta(seconds=30),
        )
    run = _seed_run(
        db,
        status="running",
        project_id=200,
        url_total=1,
        url_fetch_succeeded=1,
        url_classified=1,
        url_classification_failed=0,
        combo_total=1,
        combo_succeeded=1,
        combo_skipped=0,
        combo_failed=0,
    )
    tasks_repo.create_classification_tasks(
        db, [_classification_task(run, "done.example", status="succeeded")]
    )
    combos = tasks_repo.insert_combo_tasks(
        db, [_combo_task(run, "done.example", CODE_HOWTO, status="succeeded")]
    )
    skeleton_repo.bulk_insert_classifications(
        db, [_url_row(run, "https://done.example/1", article_type_code=CODE_HOWTO)]
    )
    skeleton_repo.insert_guides(
        db, [_guide_row(combos[0].id, status="succeeded")]
    )
    db.commit()
    planners: list[int] = []

    result = _reconcile(session_factory, planners=planners, run_limit=50)

    refreshed = _refresh_run(db, run.id)
    assert refreshed.status == "succeeded"
    assert result.runs_finalized == 1
    assert planners == []
    assert result.planners_dispatched == 0


def test_compute_counters_joins_task_for_combo_guides(db):
    """计数重算经 task JOIN 过滤 run，succeeded/skipped 从 guide 取，failed 从 task 取。"""
    run = _seed_run(
        db,
        status="running",
        url_total=3,
        url_fetch_succeeded=0,
        url_classified=0,
        url_classification_failed=0,
        combo_total=3,
        combo_succeeded=0,
        combo_skipped=0,
        combo_failed=0,
    )
    tasks_repo.create_classification_tasks(
        db, [_classification_task(run, "s.example", status="succeeded")]
    )
    combos = tasks_repo.insert_combo_tasks(
        db,
        [
            _combo_task(run, "s.example", CODE_HOWTO, status="succeeded"),
            _combo_task(run, "s.example", CODE_FAQ, status="succeeded"),
            _combo_task(run, "s.example", "form_news", status="failed"),
        ],
    )
    skeleton_repo.insert_guides(
        db,
        [
            _guide_row(combos[0].id, status="succeeded"),
            _guide_row(combos[1].id, status="skipped"),
        ],
    )
    db.commit()

    counters = recon._compute_counters(db, run.id)
    assert counters["combo_total"] == 3
    assert counters["combo_succeeded"] == 1
    assert counters["combo_skipped"] == 1
    assert counters["combo_failed"] == 1

    # 另一 run 的 guide 不计入本 run
    other = _seed_run(db, status="running", project_id=2)
    other_combos = tasks_repo.insert_combo_tasks(
        db, [_combo_task(other, "x.example", CODE_HOWTO, status="succeeded")]
    )
    skeleton_repo.insert_guides(
        db, [_guide_row(other_combos[0].id, status="succeeded")]
    )
    db.commit()
    counters2 = recon._compute_counters(db, run.id)
    assert counters2["combo_succeeded"] == 1


def test_validate_run_integrity_detects_logical_issues(db):
    """完整性检查能检测非 combo 关联、租户不一致、终态矛盾与缺失 guide。"""
    run = _seed_run(
        db,
        status="running",
        url_total=4,
        url_fetch_succeeded=4,
        url_classified=4,
        url_classification_failed=0,
        combo_total=4,
        combo_succeeded=0,
        combo_skipped=0,
        combo_failed=0,
    )
    tasks_repo.create_classification_tasks(
        db, [_classification_task(run, "s.example", status="succeeded")]
    )
    classification_task = db.execute(
        select(SkeletonTask).where(
            SkeletonTask.run_id == run.id,
            SkeletonTask.kind == "classification",
        )
    ).scalar_one()
    combos = tasks_repo.insert_combo_tasks(
        db,
        [
            # succeeded 无 guide
            _combo_task(run, "s.example", CODE_HOWTO, status="succeeded"),
            # 非 combo task 关联 guide
            _combo_task(run, "s.example", CODE_FAQ, status="succeeded"),
            # tenant 不一致
            _combo_task(run, "s.example", "form_news", status="succeeded"),
            # failed task 却存在 guide
            _combo_task(run, "s.example", "form_news2", status="failed"),
        ],
    )
    skeleton_repo.insert_guides(
        db,
        [
            # 关联到 classification task：guide_task_not_combo
            _guide_row(classification_task.id, status="succeeded"),
            _guide_row(combos[1].id, status="succeeded"),
            # guide 与 task 租户不一致
            _guide_row(combos[2].id, status="succeeded", tenant_id=999),
            _guide_row(combos[3].id, status="succeeded"),
        ],
    )
    task_with_tenant = db.get(SkeletonTask, combos[2].id)
    assert task_with_tenant is not None
    task_with_tenant.tenant_id = 888
    db.commit()

    issues = recon._validate_run_integrity(db, run.id)
    assert "guide_task_not_combo" in issues
    assert "tenant_mismatch" in issues
    assert "guide_task_tenant_mismatch" in issues
    assert "succeeded_task_without_guide" in issues
    assert "failed_task_with_guide" in issues


def test_orphan_scans_find_dangling_guides_and_tasks(db):
    """无法推导 run 的孤立 guide/task 由全局扫描统计，不猜测修复。"""
    _seed_run(db, status="running", project_id=3)
    orphan_guide = SkeletonArticleGuide(
        skeleton_task_id=999999,
        run_id=888888,  # 占位批次 id；孤儿语义由 skeleton_task_id 无匹配 task 表达
        tenant_id=9,
        article_type_code=CODE_HOWTO,
        status="succeeded",
        citation_count=1,
    )
    db.add(orphan_guide)
    orphan_task = SkeletonTask(
        run_id=777777,  # 不存在的 run
        tenant_id=9,
        kind="combo",
        normalized_domain="ghost.example",
        article_type_code=CODE_HOWTO,
        article_type_name=CODE_HOWTO,
        input_snapshot={"urls": []},
        status="succeeded",
    )
    db.add(orphan_task)
    db.commit()

    assert recon._count_orphan_guides(db) == 1
    assert recon._count_orphan_tasks(db) == 1
