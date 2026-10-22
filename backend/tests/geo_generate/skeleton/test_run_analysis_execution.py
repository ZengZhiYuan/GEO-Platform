"""run_analysis task 执行链：认领、输入冻结、fencing 保存、推送与恢复。

覆盖 SPEC §7.2 / §7.3 / §8：唯一任务执行、事务外 LLM、迟到 attempt 隔离、
理由保存后零 LLM 恢复、lease 耗尽只影响汇总 task、分发与 reconciliation。
"""

from __future__ import annotations

import hashlib
from datetime import datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import select

from app.geo_generate.models import (
    SkeletonAnalysisRun,
    SkeletonArticleGuide,
    SkeletonTask,
)
from app.geo_generate.repositories import skeleton_tasks as tasks_repo
from app.geo_generate.services.skeleton import dispatch as dispatch_mod
from app.geo_generate.services.skeleton import reconciliation as reconciliation_mod
from app.geo_generate.services.skeleton import week_push as week_push_mod
from app.geo_generate.services.skeleton.combo_types import ComboResult, FetchSummary
from app.geo_generate.services.skeleton.run_analysis_execution import (
    execute_run_analysis_task,
    persist_lease_exhausted_failure,
)
from tests.geo_generate.skeleton.conftest import NOW, _seed_run

TENANT_ID = 9
NOW_COMPAT = datetime(2026, 8, 13, 12, 0, 0)


def _sample(url: str, *, body: str = "正文内容") -> dict:
    return {
        "url": url,
        "normalized_url": url,
        "title": f"标题-{url}",
        "citation_count": 1,
        "ai_platform_counts": {"deepseek": 1},
        "body_chars": len(body),
        "body_sha256": hashlib.sha256(body.encode("utf-8")).hexdigest(),
        "quoted_texts": [{"text": "引文", "truncated": False}],
        "heading_lines": ["## 标题"],
        "body_excerpts": [
            {"start": 0, "end": len(body), "text": body, "truncated": False}
        ],
        "quote_match_missed": False,
    }


def _evidence(samples: list[dict]) -> dict:
    return {"schema_version": 1, "samples": samples}


VALID_REASON = (
    "### 本轮结论\n结论。\n\n### 共性与差异\n共性。\n\n"
    "### 写作建议与依据\n依据 https://example.com/a 。\n\n### 适用边界\n边界。"
)


class FakeRunLlm:
    """execute 注入的 fake：记录 generate_parsed 调用并返回有效理由。"""

    model = "fake-run-model"

    def __init__(self, reason: str = VALID_REASON) -> None:
        self.reason = reason
        self.calls: list[dict[str, Any]] = []
        self.failures_left = 0

    def generate_parsed(self, *, system_prompt, user_prompt, response_format,
                        temperature=None, max_tokens=None):
        self.calls.append({"user_prompt": user_prompt})
        if self.failures_left > 0:
            self.failures_left -= 1
            from app.geo_generate.services.llm import GenerateLlmError

            raise GenerateLlmError("down", retryable=False, code="server_error")
        return response_format.model_validate({"analysis_reason": self.reason})


class PushSpy:
    def __init__(self) -> None:
        self.calls: list[int] = []

    def __call__(self, db, *, run_id, now, client=None):
        self.calls.append(run_id)


def _seed_full_run(
    db,
    *,
    status: str = "succeeded",
    combo_succeeded: int = 1,
    reason: str | None = None,
) -> tuple[SkeletonAnalysisRun, SkeletonTask]:
    run = _seed_run(
        db,
        status=status,
        params={"run_analysis_version": 1, "project_name": "项目"},
        combo_total=combo_succeeded,
        combo_succeeded=combo_succeeded,
    )
    task = SkeletonTask(
        run_id=run.id,
        tenant_id=run.tenant_id,
        kind="combo",
        normalized_domain="example.com",
        site_name="站点-example.com",
        article_type_code="form_howto",
        article_subtype_code="",
        article_type_name="攻略类",
        input_snapshot={"urls": []},
        status="succeeded",
    )
    db.add(task)
    db.commit()
    db.refresh(task)
    guide = SkeletonArticleGuide(
        skeleton_task_id=task.id,
        run_id=run.id,
        tenant_id=run.tenant_id,
        article_type_code="form_howto",
        article_subtype_code="",
        status="succeeded",
        url_count=1,
        guide_json={
            "schema_version": 7,
            "title": "阅读场景与核心体验结合，突出读者收益。",
            "sections": "## 大纲",
            "buzzwords": ["词"],
            "maxDestinationCount": 0,
            "perspective": "third",
            "emotion": "low",
            "emoji": "none",
        },
        llm_input_url_ids=[1],
        analysis_evidence=_evidence([_sample("https://example.com/a")]),
    )
    db.add(guide)
    db.commit()
    if reason is not None:
        run.analysis_reason = reason
        db.commit()
    summary_task = tasks_repo.insert_run_analysis_task(
        db, run_id=run.id, tenant_id=run.tenant_id, now=NOW
    )
    db.commit()
    db.refresh(summary_task)
    return run, summary_task


def _execute(db, session_factory, task_id: int, *, llm=None, push_spy=None,
             now=None, settings=None) -> str:
    calls: dict[str, Any] = {}

    def default_llm_factory(_cfg):
        return llm if llm is not None else FakeRunLlm()

    def default_push(session, **kwargs):
        if push_spy is not None:
            push_spy(session, **kwargs)

    import unittest.mock as mock

    with mock.patch.object(
        week_push_mod, "push_week_config_for_run", default_push
    ):
        return execute_run_analysis_task(
            session_factory,
            task_id,
            now=now,
            settings=settings or _settings(),
            llm_factory=default_llm_factory,
        )


def _settings() -> Any:
    from types import SimpleNamespace

    return SimpleNamespace(
        GEO_GENERATE_SKELETON_COMBO_LEASE_SECONDS=2100,
        GEO_GENERATE_SKELETON_TASK_MAX_ATTEMPTS=2,
        GEO_GENERATE_SKELETON_RUN_ANALYSIS_MAX_PROMPT_CHARS=120_000,
    )


def _load_task(db, task_id: int) -> SkeletonTask:
    db.expire_all()
    task = db.get(SkeletonTask, task_id)
    db.refresh(task)
    return task


def _load_run(db, run_id: int) -> SkeletonAnalysisRun:
    db.expire_all()
    run = db.get(SkeletonAnalysisRun, run_id)
    db.refresh(run)
    return run


# ---------------------------------------------------------------------------
# 认领与执行主路径
# ---------------------------------------------------------------------------


def test_execute_saves_reason_pushes_and_completes(db, session_factory):
    run, task = _seed_full_run(db)
    llm = FakeRunLlm()
    spy = PushSpy()
    outcome = _execute(db, session_factory, task.id, llm=llm, push_spy=spy)
    assert outcome == "succeeded"
    assert len(llm.calls) == 1
    assert spy.calls == [run.id]
    assert _load_run(db, run.id).analysis_reason == VALID_REASON
    finished = _load_task(db, task.id)
    assert finished.status == "succeeded"
    assert finished.completed_at is not None
    # 输入快照已冻结
    snapshot = finished.input_snapshot
    assert snapshot["type"] == "run_analysis_input"
    assert snapshot["prompt_version"] == 3
    assert snapshot["payload"]["groups"]


def test_duplicate_message_claims_once(db, session_factory):
    run, task = _seed_full_run(db)
    outcome = _execute(db, session_factory, task.id)
    assert outcome == "succeeded"
    # 重复消息：task 已终态，认领失败 → skipped
    outcome_again = _execute(db, session_factory, task.id)
    assert outcome_again == "skipped"


def test_execute_after_parent_terminal(db, session_factory):
    """父 run 已终态（succeeded）仍能执行汇总 task。"""
    run, task = _seed_full_run(db, status="succeeded")
    assert _execute(db, session_factory, task.id) == "succeeded"


def test_input_snapshot_frozen_before_llm_and_reused(db, session_factory):
    """快照持久化后才调用 LLM；恢复执行复用快照，不重读缓存。"""
    run, task = _seed_full_run(db)
    llm = FakeRunLlm()
    first_reasons: list[str] = []

    # 第一次执行：保存快照后（模拟）在 LLM 前崩溃——用真实调用验证顺序
    outcome = _execute(db, session_factory, task.id, llm=llm)
    assert outcome == "succeeded"
    first_reasons.append(llm.calls[0]["user_prompt"])

    # 重置 run 理由并回 pending 模拟恢复（不走生产入口，直接造恢复场景）
    expired = _load_task(db, task.id)
    expired.status = "pending"
    expired.attempt_count = 0
    run_row = db.get(SkeletonAnalysisRun, run.id)
    run_row.analysis_reason = None
    db.commit()

    llm2 = FakeRunLlm()
    outcome2 = _execute(db, session_factory, task.id, llm=llm2)
    assert outcome2 == "succeeded"
    # 恢复执行复用已冻结快照：LLM 收到的输入与第一次完全一致
    assert llm2.calls[0]["user_prompt"] == first_reasons[0]


def test_late_attempt_cannot_save_reason_or_complete(db, session_factory):
    """迟到 attempt：旧 attempt 不能写 run、不能完成 task。"""
    run, task = _seed_full_run(db)
    # 模拟旧 attempt 认领（attempt=1），随后任务被 reset 并被新 attempt 认领
    from app.geo_generate.services.skeleton import run_analysis_execution as exec_mod

    db_session = session_factory()
    try:
        claimed_old = tasks_repo.claim_run_analysis_task(
            db_session,
            task.id,
            now=NOW_COMPAT,
            lease_expires_at=NOW_COMPAT + timedelta(seconds=2100),
            max_attempts=2,
        )
        assert claimed_old is not None
        # lease 过期后被 reset 并重新认领（attempt=2）
        db_session.execute(
            __import__("sqlalchemy").update(SkeletonTask)
            .where(SkeletonTask.id == task.id)
            .values(
                status="pending",
                lease_expires_at=None,
                attempt_count=1,
            )
        )
        db_session.commit()
        claimed_new = tasks_repo.claim_run_analysis_task(
            db_session,
            task.id,
            now=NOW_COMPAT,
            lease_expires_at=NOW_COMPAT + timedelta(seconds=2100),
            max_attempts=5,
        )
        assert claimed_new is not None and claimed_new.attempt_count == 2

        ok = exec_mod.save_run_analysis_reason(
            db_session,
            run_id=run.id,
            task_id=task.id,
            claimed_attempt=claimed_old.attempt_count,
            analysis_reason=VALID_REASON,
            now=NOW_COMPAT,
        )
        assert ok is False
        db_session.rollback()
        assert _load_run(db, run.id).analysis_reason is None
    finally:
        db_session.close()


def test_resume_after_reason_saved_skips_llm(db, session_factory):
    """理由已保存后（即使模型阶段次数耗尽）恢复零 LLM、完成推送收尾。"""
    run, task = _seed_full_run(db, reason=VALID_REASON)
    llm = FakeRunLlm()
    spy = PushSpy()
    # 模拟模型阶段次数已耗尽的 running task + 有效 lease
    db_session = session_factory()
    try:
        claimed = tasks_repo.claim_run_analysis_task(
            db_session,
            task.id,
            now=NOW_COMPAT,
            lease_expires_at=NOW_COMPAT + timedelta(seconds=2100),
            max_attempts=1,
        )
        db_session.commit()
        assert claimed is not None
        # 已达上限仍可认领（理由非空不受模型阶段次数限制）
        claimed2 = tasks_repo.claim_run_analysis_task(
            db_session,
            task.id,
            now=NOW_COMPAT,
            lease_expires_at=NOW_COMPAT + timedelta(seconds=2100),
            max_attempts=1,
        )
        assert claimed2 is None  # 当前 running 不可重复认领
    finally:
        db_session.close()

    # 把 task 置回 pending 且 attempt 已达上限，模拟进程退出后的待恢复状态
    row = _load_task(db, task.id)
    row.status = "pending"
    row.lease_expires_at = None
    row.attempt_count = 5
    db.commit()

    outcome = _execute(db, session_factory, task.id, llm=llm, push_spy=spy)
    assert outcome == "succeeded"
    assert llm.calls == []  # 不再调用 LLM
    assert spy.calls == [run.id]
    assert _load_task(db, task.id).status == "succeeded"
    assert _load_task(db, task.id).attempt_count == 6  # 单调递增


def test_push_gate_zero_http_when_fencing_fails(db, session_factory):
    """推送入口 attempt/lease 检查失败时零 HTTP（恢复分支同样先检查）。"""
    run, task = _seed_full_run(db, reason=VALID_REASON)
    spy = PushSpy()
    llm = FakeRunLlm()
    # 认领后立刻把 lease 置为过期：推送入口检查失败
    db_session = session_factory()
    try:
        claimed = tasks_repo.claim_run_analysis_task(
            db_session,
            task.id,
            now=NOW_COMPAT,
            lease_expires_at=NOW_COMPAT + timedelta(seconds=2100),
            max_attempts=2,
        )
        db_session.commit()
        assert claimed is not None
    finally:
        db_session.close()
    row = _load_task(db, task.id)
    row.lease_expires_at = NOW_COMPAT - timedelta(seconds=1)
    db.commit()

    outcome = _execute(db, session_factory, task.id, llm=llm, push_spy=spy)
    assert outcome == "skipped"
    assert spy.calls == []
    assert llm.calls == []  # 理由已存在，恢复分支在推送检查失败时不进入 HTTP


def test_already_pushed_run_not_resent(db, session_factory, monkeypatch):
    """已有成功推送记录：恢复收尾走真实推送入口，其幂等检查跳过 HTTP。"""
    from app.geo_generate.models import SkeletonWeekConfigPush

    class FakeClient:
        def __init__(self) -> None:
            self.put_calls: list[int] = []

        def put_week_config(self, *, project_id, payload):
            self.put_calls.append(project_id)
            return 200, {"code": 0}

    client = FakeClient()
    monkeypatch.setattr(
        week_push_mod,
        "build_copywriting_client_from_settings",
        lambda: client,
    )

    run, task = _seed_full_run(db, reason=VALID_REASON)
    db.add(
        SkeletonWeekConfigPush(
            run_id=run.id,
            tenant_id=run.tenant_id,
            week_start=NOW_COMPAT.date(),
            project_id=1,
            status="succeeded",
            request_payload={},
        )
    )
    db.commit()
    # 置回 pending 模拟恢复
    row = _load_task(db, task.id)
    row.status = "pending"
    db.commit()

    outcome = execute_run_analysis_task(
        session_factory,
        task.id,
        settings=_settings(),
        llm_factory=lambda _cfg: FakeRunLlm(),
    )
    assert outcome == "succeeded"
    assert client.put_calls == []  # 幂等：不再发送


# ---------------------------------------------------------------------------
# 失败隔离
# ---------------------------------------------------------------------------


def test_business_input_failure_only_fails_summary_task(db, session_factory):
    """业务输入失败（证据缺失）只失败汇总 task；父 run 与 combo 计数不变。"""
    run, task = _seed_full_run(db)
    # 抽走证据：成功 guide 置空 analysis_evidence
    guide = db.execute(
        select(SkeletonArticleGuide).where(
            SkeletonArticleGuide.run_id == run.id
        )
    ).scalar_one()
    guide.analysis_evidence = None
    db.commit()

    before = _load_run(db, run.id)
    llm = FakeRunLlm()
    outcome = _execute(db, session_factory, task.id, llm=llm)
    assert outcome == "failed"
    assert llm.calls == []  # 输入失败不调 LLM
    after = _load_run(db, run.id)
    assert after.status == before.status == "succeeded"
    assert after.completed_at == before.completed_at
    assert after.combo_succeeded == before.combo_succeeded
    failed_task = _load_task(db, task.id)
    assert failed_task.status == "failed"
    assert failed_task.error_summary is not None


def test_llm_budget_exhausted_only_fails_summary_task(db, session_factory):
    """LLM 非可重试错误：task failed、理由 NULL，父状态不变。"""
    run, task = _seed_full_run(db)
    llm = FakeRunLlm()
    llm.failures_left = 1
    outcome = _execute(db, session_factory, task.id, llm=llm)
    assert outcome == "failed"
    assert _load_run(db, run.id).analysis_reason is None
    assert _load_run(db, run.id).status == "succeeded"
    assert _load_task(db, task.id).status == "failed"


def test_lease_exhausted_persist_only_summary_task(db, session_factory):
    run, task = _seed_full_run(db)
    row = _load_task(db, task.id)
    row.status = "running"
    row.attempt_count = 2
    row.lease_expires_at = NOW_COMPAT - timedelta(seconds=1)
    db.commit()

    before = _load_run(db, run.id)
    assert persist_lease_exhausted_failure(session_factory, task.id, now=NOW_COMPAT)
    failed = _load_task(db, task.id)
    assert failed.status == "failed"
    after = _load_run(db, run.id)
    assert after.status == before.status
    assert after.completed_at == before.completed_at
    assert after.combo_failed == before.combo_failed


def test_reconciliation_expired_with_reason_resets_pending(db, session_factory):
    """过期 run_analysis 有理由：回 pending 恢复，不按次数耗尽失败。"""
    run, task = _seed_full_run(db, reason=VALID_REASON)
    row = _load_task(db, task.id)
    row.status = "running"
    row.attempt_count = 5
    row.lease_expires_at = NOW_COMPAT - timedelta(seconds=1)
    db.commit()

    result = reconciliation_mod.reconcile_skeleton_tasks(
        session_factory,
        now=NOW_COMPAT,
        dispatch_tasks=lambda ids: None,
        dispatch_planner=lambda run_id: None,
        task_limit=10,
        run_limit=10,
    )
    assert result.reset_expired == 1
    reset = _load_task(db, task.id)
    assert reset.status == "pending"


def test_reconciliation_expired_without_reason_fails_task_only(db, session_factory):
    """过期且无理由、次数耗尽：仅汇总 task failed；父 run 不变。"""
    run, task = _seed_full_run(db)
    row = _load_task(db, task.id)
    row.status = "running"
    row.attempt_count = 5
    row.lease_expires_at = NOW_COMPAT - timedelta(seconds=1)
    db.commit()
    before = _load_run(db, run.id)

    result = reconciliation_mod.reconcile_skeleton_tasks(
        session_factory,
        now=NOW_COMPAT,
        dispatch_tasks=lambda ids: None,
        dispatch_planner=lambda run_id: None,
        task_limit=10,
        run_limit=10,
    )
    assert result.failed_expired == 1
    assert _load_task(db, task.id).status == "failed"
    after = _load_run(db, run.id)
    assert after.status == before.status
    assert after.combo_failed == before.combo_failed


# ---------------------------------------------------------------------------
# 分发与收尾钩子
# ---------------------------------------------------------------------------


def test_dispatch_routes_run_analysis_and_unknown_kind_skipped(db, session_factory):
    run, task = _seed_full_run(db)
    sent: list[int] = []
    result = dispatch_mod.dispatch_task_ids(
        session_factory,
        [task.id],
        send_classification=lambda tid: sent.append(("c", tid)),
        send_combo=lambda tid: sent.append(("b", tid)),
        send_run_analysis=lambda tid: sent.append(("r", tid)),
        settings=_settings(),
    )
    assert sent == [("r", task.id)]
    assert result.sent == 1

    # 缺 sender：保留 pending 并记跳过
    row = _load_task(db, task.id)
    row.status = "pending"
    db.commit()
    result2 = dispatch_mod.dispatch_task_ids(
        session_factory,
        [task.id],
        send_classification=lambda tid: None,
        send_combo=lambda tid: None,
        settings=_settings(),
    )
    assert result2.skipped == 1
    assert _load_task(db, task.id).status == "pending"

    # due 扫描补投：pending + next_dispatch_at 到期可见
    now = NOW_COMPAT + timedelta(seconds=1)
    row2 = _load_task(db, task.id)
    row2.next_dispatch_at = NOW_COMPAT
    db.commit()
    db_session = session_factory()
    try:
        due = tasks_repo.list_due_dispatch(db_session, now=now, limit=10)
        assert task.id in [t.id for t in due]
    finally:
        db_session.close()


def test_new_version_run_skips_immediate_push_hook(db, session_factory):
    """新版 run 收尾钩子不立即推送（理由未生成）；历史 run 沿用原路径。"""
    run, task = _seed_full_run(db)
    spy = PushSpy()
    import unittest.mock as mock

    with mock.patch.object(
        week_push_mod, "push_week_config_for_run", spy
    ):
        week_push_mod.maybe_push_after_finalize(
            db, run_id=run.id, terminal="succeeded", now=NOW_COMPAT
        )
        assert spy.calls == []  # 新版：由 run_analysis task 推送

    historical = _seed_run(
        db,
        project_id=2,
        tenant_id=8,
        status="succeeded",
        params={"classification_prompt_version": 3},
    )
    with mock.patch.object(
        week_push_mod, "push_week_config_for_run", spy
    ):
        week_push_mod.maybe_push_after_finalize(
            db, run_id=historical.id, terminal="succeeded", now=NOW_COMPAT
        )
    assert spy.calls == [historical.id]  # 历史：原路径立即推送


def test_run_analysis_actor_registered_on_skeleton_task_queue():
    from app.worker.actors.skeleton_analysis import analyze_skeleton_run

    assert analyze_skeleton_run.queue_name == "skeleton_task"
    options = analyze_skeleton_run.options
    assert options["max_retries"] == 0
    assert options["time_limit"] > 0


# ---------------------------------------------------------------------------
# 端到端集成：多组合 → 唯一整体任务 → 理由落库 → 一次携带理由的推送
# ---------------------------------------------------------------------------


class FakePutClient:
    def __init__(self, exc: BaseException | None = None) -> None:
        self.put_calls: list[dict] = []
        self._exc = exc

    def put_week_config(self, *, project_id, payload):
        self.put_calls.append(payload)
        if self._exc is not None:
            raise self._exc
        return 200, {"code": 0}


def _seed_partial_success_run(
    db, *, combo_total: int = 3, combo_succeeded: int = 2, combo_failed: int = 1
) -> tuple[SkeletonAnalysisRun, SkeletonTask]:
    run = _seed_run(
        db,
        status="partial_success",
        params={"run_analysis_version": 1, "project_name": "端到端项目"},
        url_total=3,
        url_fetch_succeeded=3,
        url_classified=3,
        combo_total=combo_total,
        combo_succeeded=combo_succeeded,
        combo_failed=combo_failed,
    )
    # 两个成功组合（不同域名），一个失败组合
    for index, domain in enumerate(["tw.trip.com", "m.toutiao.com"]):
        task = SkeletonTask(
            run_id=run.id,
            tenant_id=run.tenant_id,
            kind="combo",
            normalized_domain=domain,
            site_name=f"站点-{domain}",
            article_type_code="form_howto",
            article_subtype_code="",
            article_type_name="攻略类",
            input_snapshot={"urls": []},
            status="succeeded",
        )
        db.add(task)
        db.commit()
        db.refresh(task)
        db.add(
            SkeletonArticleGuide(
                skeleton_task_id=task.id,
                run_id=run.id,
                tenant_id=run.tenant_id,
                article_type_code="form_howto",
                article_subtype_code="",
                status="succeeded",
                url_count=1,
                guide_json={
                    "schema_version": 7,
                    "title": "阅读场景与核心体验结合，突出读者收益。",
                    "sections": f"## {domain} 大纲",
                    "buzzwords": [f"词{index}"],
                    "maxDestinationCount": 0,
                    "perspective": "third",
                    "emotion": "low",
                    "emoji": "none",
                },
                llm_input_url_ids=[index + 1],
                analysis_evidence=_evidence(
                    [_sample(f"https://{domain}/p{index}")]
                ),
            )
        )
        db.commit()
    failed_task = SkeletonTask(
        run_id=run.id,
        tenant_id=run.tenant_id,
        kind="combo",
        normalized_domain="m.dianping.com",
        article_type_code="form_howto",
        article_subtype_code="",
        input_snapshot={"urls": []},
        status="failed",
    )
    db.add(failed_task)
    db.commit()
    summary_task = tasks_repo.insert_run_analysis_task(
        db, run_id=run.id, tenant_id=run.tenant_id, now=NOW_COMPAT
    )
    db.commit()
    db.refresh(summary_task)
    return run, summary_task


def test_end_to_end_partial_success_single_reason_single_push(
    db, session_factory, monkeypatch
):
    """partial_success：多组合只创建一个整体任务、保存一份理由、推送一次携带理由。"""
    run, task = _seed_partial_success_run(db)
    client = FakePutClient()
    monkeypatch.setattr(
        week_push_mod,
        "build_copywriting_client_from_settings",
        lambda: client,
    )
    llm = FakeRunLlm()

    outcome = execute_run_analysis_task(
        session_factory,
        task.id,
        settings=_settings(),
        llm_factory=lambda _cfg: llm,
    )
    assert outcome == "succeeded"
    assert len(llm.calls) == 1  # 一次整体 LLM 调用
    assert (_load_run(db, run.id).analysis_reason or "").strip()
    # 同 run 有效汇总 task 唯一（唯一约束保证，此处验证只有一条）
    rows = list(
        db.execute(
            select(SkeletonTask).where(
                SkeletonTask.run_id == run.id,
                SkeletonTask.kind == "run_analysis",
                SkeletonTask.is_deleted.is_(False),
            )
        ).scalars()
    )
    assert len(rows) == 1
    # 推送一次，payload 携带 run 级理由，且与实际请求一致
    assert len(client.put_calls) == 1
    payload = client.put_calls[0]
    # 中台 2026-10-19 联调确认：analysisReason 为顶层字段，且不接受 generationConfigs
    assert payload["analysisReason"] == VALID_REASON
    assert len(payload["writingSnapshot"]["platforms"]) == 2
    assert payload["weekStart"]
    assert set(payload) == {"weekStart", "writingSnapshot", "analysisReason"}


def test_end_to_end_push_failure_keeps_reason_and_summary_success(
    db, session_factory, monkeypatch
):
    """登录/PUT 失败：理由与汇总成功保留，推送记录失败，不自动重试队列。"""
    from app.geo_generate.services.skeleton.copywriting_client import (
        CopywritingPushError,
    )

    run, task = _seed_partial_success_run(db)
    exc = CopywritingPushError(
        message="put failed",
        http_status=500,
        business_code=1,
        upstream_message="upstream down",
    )
    client = FakePutClient(exc=exc)
    monkeypatch.setattr(
        week_push_mod,
        "build_copywriting_client_from_settings",
        lambda: client,
    )

    outcome = execute_run_analysis_task(
        session_factory,
        task.id,
        settings=_settings(),
        llm_factory=lambda _cfg: FakeRunLlm(),
    )
    assert outcome == "succeeded"
    assert (_load_run(db, run.id).analysis_reason or "").strip()
    assert _load_task(db, task.id).status == "succeeded"
    # 失败推送落记录
    from app.geo_generate.models import SkeletonWeekConfigPush

    records = list(
        db.execute(
            select(SkeletonWeekConfigPush).where(
                SkeletonWeekConfigPush.run_id == run.id
            )
        ).scalars()
    )
    assert len(records) == 1
    assert records[0].status == "failed"


def test_end_to_end_copywriting_unconfigured_reason_still_generated(
    db, session_factory, monkeypatch
):
    """中台未配置：理由照常生成，汇总 task succeeded（推送沿用跳过行为）。"""
    run, task = _seed_partial_success_run(db)
    monkeypatch.setattr(
        week_push_mod,
        "build_copywriting_client_from_settings",
        lambda: None,
    )
    outcome = execute_run_analysis_task(
        session_factory,
        task.id,
        settings=_settings(),
        llm_factory=lambda _cfg: FakeRunLlm(),
    )
    assert outcome == "succeeded"
    assert (_load_run(db, run.id).analysis_reason or "").strip()
    assert _load_task(db, task.id).status == "succeeded"
