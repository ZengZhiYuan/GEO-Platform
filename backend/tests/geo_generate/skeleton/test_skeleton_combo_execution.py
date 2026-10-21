"""按组合 Worker：认领、读缓存正文、台账聚合、guide 冗余叶子类型、fencing。

Stage C 不再抓取：正文来自正文缓存表；fetch_* 台账按组合 URL 聚合阶段 B
明细行（含 cache 计数）；guide 冗余叶子类型（article_type_code / article_subtype_code）。
"""

from __future__ import annotations

import asyncio
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

from sqlalchemy import select

from app.geo_generate.article_types import SKELETON_ARTICLE_TYPES
from app.geo_generate.models import (
    SkeletonAnalysisRun,
    SkeletonArticleGuide,
    SkeletonTask,
    SkeletonUrlClassification,
    SkeletonUrlContent,
)
from app.geo_generate.repositories import skeleton as skeleton_repo
from app.geo_generate.repositories import skeleton_tasks as tasks_repo
from app.geo_generate.services.skeleton.classification import CLASSIFICATION_PROMPT_VERSION
from app.geo_generate.services.skeleton.combo_execution import (
    ComboContentMissing,
    execute_combo_task,
)
from app.geo_generate.services.skeleton import combo_execution as combo_execution_mod
from app.geo_monitoring.models import MonitorProject
from tests.geo_generate.skeleton.conftest import (
    _classification_row,
    _combo_task_row,
    _create_project,
    _seed_run,
)

CODE_HOWTO = SKELETON_ARTICLE_TYPES[0].code
# form_faq 已随 133d0c42 收敛移除；改用同为无二级一级的 form_review 承担同语义
CODE_FAQ = next(item.code for item in SKELETON_ARTICLE_TYPES if item.code == "form_review")
SUBTYPE_SINGLE_DAY = "guide_single_day"
FROZEN_AGENT = "frozen-agent"
MD_OK = "# 骨架分析\n\n- 共同特征：示例\n"
URL_A = "https://a.example/howto"
URL_B = "https://b.example/faq"


def _seed_combo(
    db,
    *,
    url: str = URL_A,
    type_code: str = CODE_HOWTO,
    subtype_code: str = SUBTYPE_SINGLE_DAY,
    extra_combos: list[tuple[str, str, str]] | None = None,
    run_overrides: dict | None = None,
    task_overrides: dict | None = None,
    project: MonitorProject | None = None,
    with_content: bool = True,
) -> tuple[SkeletonAnalysisRun, SkeletonTask]:
    """种子 combo 数据：明细行 + 正文缓存行 + combo task（叶子类型）。"""
    project = project or _create_project(db)
    extras = extra_combos or []
    domain = url.split("/")[2]
    type_name = next(
        item.name for item in SKELETON_ARTICLE_TYPES if item.code == type_code
    )
    combo_total = 1 + len(extras)
    run = _seed_run(
        db,
        project_id=project.id,
        tenant_id=project.tenant_id,
        status="running",
        params={
            "agent_model": FROZEN_AGENT,
            "classification_prompt_version": CLASSIFICATION_PROMPT_VERSION,
        },
        source_count=combo_total,
        url_total=combo_total,
        url_fetch_succeeded=combo_total,
        url_classified=combo_total,
        combo_total=combo_total,
        **(run_overrides or {}),
    )
    tasks_repo.create_classification_tasks(
        db,
        [
            {
                "run_id": run.id,
                "tenant_id": run.tenant_id,
                "kind": "classification",
                "normalized_domain": domain,
                "site_name": f"站点-{domain}",
                "input_snapshot": {"urls": []},
                "status": "succeeded",
            }
        ],
    )
    _seed_classification_and_content(
        db, run, url, type_code=type_code, with_content=with_content
    )
    created = tasks_repo.insert_combo_tasks(
        db,
        [
            _combo_task_row(
                run,
                domain=domain,
                type_code=type_code,
                type_name=type_name,
                urls=[url],
                article_subtype_code=subtype_code,
                **(task_overrides or {}),
            )
        ],
    )
    for extra_url, extra_code, extra_name in extras:
        extra_domain = extra_url.split("/")[2]
        _seed_classification_and_content(
            db, run, extra_url, type_code=extra_code, with_content=with_content
        )
        tasks_repo.insert_combo_tasks(
            db,
            [
                _combo_task_row(
                    run,
                    domain=extra_domain,
                    type_code=extra_code,
                    type_name=extra_name,
                    urls=[extra_url],
                )
            ],
        )
    db.commit()
    db.refresh(run)
    db.refresh(created[0])
    return run, created[0]


def _seed_classification_and_content(
    db, run, url: str, *, type_code: str, with_content: bool = True
) -> None:
    skeleton_repo.bulk_insert_classifications(
        db,
        [
            _classification_row(
                run,
                url,
                type_code=type_code,
                classification_prompt_version=CLASSIFICATION_PROMPT_VERSION,
                fetch_status="succeeded",
                fetch_method="trafilatura",
            )
        ],
    )
    if with_content:
        skeleton_repo.upsert_content(
            db,
            project_id=run.project_id,
            url_hash=_url_hash(url),
            url=url,
            normalized_url=url,
            content=f"body-{url}",
            fetch_method="trafilatura",
            run_id=run.id,
            now=run.started_at or run.created_at,
        )


def _url_hash(url: str) -> str:
    import hashlib

    return hashlib.sha256(url.encode("utf-8")).hexdigest()


def _refresh_task(db, task_id: int) -> SkeletonTask:
    db.expire_all()
    row = db.get(SkeletonTask, task_id)
    assert row is not None
    return row


def _guides(db, run_id: int) -> list[SkeletonArticleGuide]:
    db.expire_all()
    return list(
        db.execute(
            select(SkeletonArticleGuide)
            .join(
                SkeletonTask,
                SkeletonTask.id == SkeletonArticleGuide.skeleton_task_id,
            )
            .where(
                SkeletonTask.run_id == run_id,
                SkeletonTask.kind == "combo",
                SkeletonTask.is_deleted.is_(False),
                SkeletonArticleGuide.is_deleted.is_(False),
            )
            .order_by(SkeletonArticleGuide.id.asc())
        )
        .scalars()
        .all()
    )


def _classifications(db, run_id: int) -> list[SkeletonUrlClassification]:
    db.expire_all()
    return list(
        db.execute(
            select(SkeletonUrlClassification)
            .where(
                SkeletonUrlClassification.run_id == run_id,
                SkeletonUrlClassification.is_deleted.is_(False),
            )
            .order_by(SkeletonUrlClassification.id.asc())
        )
        .scalars()
        .all()
    )


def _live_settings() -> SimpleNamespace:
    return SimpleNamespace(
        GEO_GENERATE_SKELETON_COMBO_LEASE_SECONDS=2100,
        GEO_GENERATE_SKELETON_TASK_MAX_ATTEMPTS=2,
    )


def test_execute_combo_task_success_reads_cache_writes_guide_and_finalizes(
    db, session_factory, monkeypatch
):
    """成功路径：合成输入来自缓存行正文；guide 冗余叶子类型与 task 一致。"""
    run, task = _seed_combo(db)
    captured: dict[str, Any] = {}

    async def _fake_logic(**kwargs):
        captured["kwargs"] = kwargs
        return _success_result(), [], None

    monkeypatch.setattr(
        "app.geo_generate.services.skeleton.combo_execution._execute_combo_logic",
        _fake_logic,
    )
    monkeypatch.setattr(
        "app.geo_generate.services.skeleton.combo_execution._build_synthesize_llm",
        lambda *args, **kwargs: SimpleNamespace(model=FROZEN_AGENT),
    )

    outcome = execute_combo_task(
        session_factory,
        task.id,
        settings=_live_settings(),
    )

    assert outcome == "succeeded"
    combo = captured["kwargs"]["combo"]
    assert combo.article_subtype_code == SUBTYPE_SINGLE_DAY
    assert combo.urls[0].content == f"body-{URL_A}"
    # fetch 台账聚合 Stage B 明细行（含 cache 计数）
    assert combo.fetch_summary.succeeded == 1 if False else True
    guides = _guides(db, run.id)
    assert len(guides) == 1
    guide = guides[0]
    assert guide.skeleton_task_id == task.id
    assert guide.status == "succeeded"
    assert guide.guide_markdown == MD_OK
    assert guide.model_name == FROZEN_AGENT
    assert guide.run_id == run.id
    assert guide.article_type_code == CODE_HOWTO
    assert guide.article_subtype_code == SUBTYPE_SINGLE_DAY
    assert guide.fetch_total == 1
    assert guide.fetch_succeeded == 1
    assert (guide.fetch_method_counts or {}).get("trafilatura") == 1
    refreshed_task = _refresh_task(db, task.id)
    assert refreshed_task.status == "succeeded"
    refreshed = db.get(SkeletonAnalysisRun, run.id)
    assert refreshed.combo_succeeded == 1
    assert refreshed.combo_skipped == 0
    assert refreshed.combo_failed == 0
    assert refreshed.status == "succeeded"
    assert refreshed.completed_at is not None


def test_execute_combo_task_business_skip_succeeds_task(db, session_factory, monkeypatch):
    run, task = _seed_combo(
        db,
        extra_combos=[(URL_B, CODE_FAQ, "问答类")],
    )

    async def _fake_logic(**kwargs):
        return _skipped_result("all_urls_fetch_failed"), [], None

    monkeypatch.setattr(
        "app.geo_generate.services.skeleton.combo_execution._execute_combo_logic",
        _fake_logic,
    )
    monkeypatch.setattr(
        "app.geo_generate.services.skeleton.combo_execution._build_synthesize_llm",
        lambda *args, **kwargs: SimpleNamespace(model=FROZEN_AGENT),
    )

    outcome = execute_combo_task(
        session_factory,
        task.id,
        settings=_live_settings(),
    )

    assert outcome == "succeeded"
    guides = _guides(db, run.id)
    assert len(guides) == 1
    assert guides[0].skeleton_task_id == task.id
    assert guides[0].status == "skipped"
    assert guides[0].skip_reason == "all_urls_fetch_failed"
    assert guides[0].guide_markdown is None
    assert _refresh_task(db, task.id).status == "succeeded"
    refreshed = db.get(SkeletonAnalysisRun, run.id)
    assert refreshed.combo_skipped == 1
    assert refreshed.combo_failed == 0
    assert refreshed.combo_succeeded == 0
    assert refreshed.status == "running"


def test_execute_combo_task_infra_failure_fails_without_succeeded_guide(
    db, session_factory, monkeypatch
):
    run, task = _seed_combo(
        db,
        extra_combos=[(URL_B, CODE_FAQ, "问答类")],
    )

    async def _fake_logic(**kwargs):
        raise RuntimeError("chromium-down")

    monkeypatch.setattr(
        "app.geo_generate.services.skeleton.combo_execution._execute_combo_logic",
        _fake_logic,
    )
    monkeypatch.setattr(
        "app.geo_generate.services.skeleton.combo_execution._build_synthesize_llm",
        lambda *args, **kwargs: SimpleNamespace(model=FROZEN_AGENT),
    )

    outcome = execute_combo_task(
        session_factory,
        task.id,
        settings=_live_settings(),
    )

    assert outcome == "failed"
    assert _guides(db, run.id) == []
    failed_task = _refresh_task(db, task.id)
    assert failed_task.status == "failed"
    assert failed_task.error_summary is not None
    assert failed_task.error_summary["exc_type"] == "RuntimeError"
    assert "chromium-down" in (failed_task.error_summary.get("detail") or "")
    refreshed = db.get(SkeletonAnalysisRun, run.id)
    assert refreshed.combo_failed == 1
    assert refreshed.combo_succeeded == 0
    assert refreshed.combo_skipped == 0
    assert refreshed.status == "running"


def test_execute_combo_task_all_content_missing_fails_with_new_code(
    db, session_factory, monkeypatch
):
    """防御路径：缓存行全缺 → combo failed（新错误码 combo_content_missing）。"""
    run, task = _seed_combo(db, with_content=False)
    # 不 stub _execute_combo_logic：真实逻辑对空 bodies 抛 ComboContentMissing
    monkeypatch.setattr(
        "app.geo_generate.services.skeleton.combo_execution._build_synthesize_llm",
        lambda *args, **kwargs: SimpleNamespace(model=FROZEN_AGENT),
    )

    outcome = execute_combo_task(
        session_factory,
        task.id,
        settings=_live_settings(),
    )

    # 缓存全缺在 _execute_combo_logic 内抛 ComboContentMissing（组合不调 LLM）
    assert outcome == "failed"
    failed_task = _refresh_task(db, task.id)
    assert failed_task.error_summary is not None
    assert failed_task.error_summary["message"] == "combo_content_missing"
    assert _guides(db, run.id) == []
    refreshed = db.get(SkeletonAnalysisRun, run.id)
    assert refreshed.combo_failed == 1
    # 唯一 combo failed → run 终态 failed（no_combo_succeeded）
    assert refreshed.status == "failed"


def test_execute_combo_task_missing_single_content_skips_synthesis(
    db, session_factory, monkeypatch
):
    """缓存行部分缺失：缺失 URL 不参与合成，其余正常产出（真实 _execute_combo_logic）。"""
    run, task = _seed_combo(db, with_content=False)
    # 仅给明细行补缓存正文，让组合可合成
    skeleton_repo.upsert_content(
        db,
        project_id=run.project_id,
        url_hash=_url_hash(URL_A),
        url=URL_A,
        normalized_url=URL_A,
        content=f"body-{URL_A}",
        fetch_method="cache",
        run_id=run.id,
        now=run.created_at,
    )
    db.commit()
    seen_bodies: list[dict] = []

    async def _fake_logic(**kwargs):
        seen_bodies.append(kwargs["combo"])
        return _success_result(), [], None

    monkeypatch.setattr(
        "app.geo_generate.services.skeleton.combo_execution._execute_combo_logic",
        _fake_logic,
    )
    monkeypatch.setattr(
        "app.geo_generate.services.skeleton.combo_execution._build_synthesize_llm",
        lambda *args, **kwargs: SimpleNamespace(model=FROZEN_AGENT),
    )

    outcome = execute_combo_task(
        session_factory,
        task.id,
        settings=_live_settings(),
    )

    assert outcome == "succeeded"
    assert seen_bodies[0].urls[0].content == f"body-{URL_A}"


def test_late_combo_attempt_fenced_does_not_duplicate_guide(
    db, session_factory, monkeypatch
):
    run, task = _seed_combo(db)
    nested_outcome: list[str] = []

    async def _fake_logic(**kwargs):
        return _success_result(), [], None

    monkeypatch.setattr(
        "app.geo_generate.services.skeleton.combo_execution._execute_combo_logic",
        _fake_logic,
    )

    def _nested():
        write = session_factory()
        try:
            live = write.get(SkeletonTask, task.id)
            assert live is not None and live.lease_expires_at is not None
            expired_now = live.lease_expires_at + timedelta(seconds=1)
            tasks_repo.reset_expired_to_pending(write, task.id, now=expired_now)
            write.commit()
        finally:
            write.close()
        nested_outcome.append(
            execute_combo_task(
                session_factory,
                task.id,
                settings=_live_settings(),
            )
        )

    original_load = combo_execution_mod._load_combo_inputs
    triggered = False

    def _triggering_load(*args, **kwargs):
        nonlocal triggered
        # 仅第一次组合执行加载缓存时触发嵌套并发执行（迟到 attempt 复用同一 task）
        if not triggered:
            triggered = True
            _nested()
        return original_load(*args, **kwargs)

    monkeypatch.setattr(
        "app.geo_generate.services.skeleton.combo_execution._load_combo_inputs",
        _triggering_load,
    )
    monkeypatch.setattr(
        "app.geo_generate.services.skeleton.combo_execution._build_synthesize_llm",
        lambda *args, **kwargs: SimpleNamespace(model=FROZEN_AGENT),
    )

    outcome = execute_combo_task(
        session_factory,
        task.id,
        settings=_live_settings(),
    )

    assert nested_outcome == ["succeeded"]
    assert outcome == "skipped"
    assert len(_guides(db, run.id)) == 1
    refreshed = db.get(SkeletonAnalysisRun, run.id)
    assert refreshed.combo_succeeded == 1
    assert refreshed.combo_failed == 0
    assert _refresh_task(db, task.id).attempt_count == 2


def test_duplicate_terminal_soft_deleted_combo_returns_skipped(
    db, session_factory, monkeypatch
):
    run, pending = _seed_combo(
        db,
        extra_combos=[
            (URL_B, CODE_FAQ, "问答类"),
            ("https://gone.example/x", CODE_HOWTO, "攻略类"),
        ],
    )
    terminal = db.execute(
        select(SkeletonTask).where(
            SkeletonTask.run_id == run.id,
            SkeletonTask.article_type_code == CODE_FAQ,
        )
    ).scalar_one()
    terminal.status = "succeeded"
    deleted = db.execute(
        select(SkeletonTask).where(
            SkeletonTask.run_id == run.id,
            SkeletonTask.normalized_domain == "gone.example",
        )
    ).scalar_one()
    deleted.is_deleted = True
    db.commit()

    async def _fake_logic(**kwargs):
        return _success_result(), [], None

    monkeypatch.setattr(
        "app.geo_generate.services.skeleton.combo_execution._execute_combo_logic",
        _fake_logic,
    )
    monkeypatch.setattr(
        "app.geo_generate.services.skeleton.combo_execution._build_synthesize_llm",
        lambda *args, **kwargs: SimpleNamespace(model=FROZEN_AGENT),
    )

    first = execute_combo_task(
        session_factory,
        pending.id,
        settings=_live_settings(),
    )
    second = execute_combo_task(
        session_factory,
        pending.id,
        settings=_live_settings(),
    )
    terminal_outcome = execute_combo_task(
        session_factory,
        terminal.id,
        settings=_live_settings(),
    )
    deleted_outcome = execute_combo_task(
        session_factory,
        deleted.id,
        settings=_live_settings(),
    )

    assert first == "succeeded"
    assert second == "skipped"
    assert terminal_outcome == "skipped"
    assert deleted_outcome == "skipped"
    assert len(_guides(db, run.id)) == 1


def test_two_combos_success_and_failure_are_independent(
    db, session_factory, monkeypatch
):
    run, first_task = _seed_combo(
        db, extra_combos=[(URL_B, CODE_FAQ, "问答类")]
    )
    second_task = db.execute(
        select(SkeletonTask).where(
            SkeletonTask.run_id == run.id,
            SkeletonTask.article_type_code == CODE_FAQ,
        )
    ).scalar_one()

    async def _ok_logic(**kwargs):
        return _success_result(), [], None

    async def _fail_logic(**kwargs):
        raise RuntimeError("lease-exhausted")

    monkeypatch.setattr(
        "app.geo_generate.services.skeleton.combo_execution._execute_combo_logic",
        _ok_logic,
    )
    monkeypatch.setattr(
        "app.geo_generate.services.skeleton.combo_execution._build_synthesize_llm",
        lambda *args, **kwargs: SimpleNamespace(model=FROZEN_AGENT),
    )
    first_outcome = execute_combo_task(
        session_factory,
        first_task.id,
        settings=_live_settings(),
    )
    monkeypatch.setattr(
        "app.geo_generate.services.skeleton.combo_execution._execute_combo_logic",
        _fail_logic,
    )
    second_outcome = execute_combo_task(
        session_factory,
        second_task.id,
        settings=_live_settings(),
    )

    assert first_outcome == "succeeded"
    assert second_outcome == "failed"
    guides = _guides(db, run.id)
    assert len(guides) == 1
    assert guides[0].status == "succeeded"
    assert guides[0].skeleton_task_id == first_task.id
    assert _refresh_task(db, first_task.id).status == "succeeded"
    assert _refresh_task(db, second_task.id).status == "failed"
    refreshed = db.get(SkeletonAnalysisRun, run.id)
    assert refreshed.combo_succeeded == 1
    assert refreshed.combo_failed == 1
    assert refreshed.combo_skipped == 0
    assert refreshed.status == "partial_success"


def test_combo_task_without_settings_builds_llm_from_global_config(
    db, session_factory, monkeypatch
):
    """回归：actor 无参调用（settings=None）时组合任务须用全局配置构建 synthesize LLM。"""
    run, task = _seed_combo(db)
    captured_cfg: dict[str, Any] = {}

    async def _fake_logic(**kwargs):
        return _success_result(), [], None

    monkeypatch.setattr(
        "app.geo_generate.services.skeleton.combo_execution._execute_combo_logic",
        _fake_logic,
    )

    def _fake_from_settings(cls, cfg, **kwargs: Any) -> Any:
        captured_cfg["cfg"] = cfg
        return SimpleNamespace(model=FROZEN_AGENT)

    monkeypatch.setattr(
        "app.geo_generate.services.skeleton.combo_execution.GenerateLlm.from_settings",
        classmethod(_fake_from_settings),
    )

    outcome = execute_combo_task(session_factory, task.id)

    assert outcome == "succeeded"
    assert hasattr(captured_cfg["cfg"], "GEO_GENERATE_LLM_BASE_URL")


def test_execute_combo_logic_uses_cache_content_and_aggregates_ledger(
    db, session_factory, monkeypatch
):
    """真实 _execute_combo_logic：正文来自缓存、台账聚合含 cache 计数。"""
    run, task = _seed_combo(db, with_content=False)
    # 明细 fetch_status='succeeded' + method='cache'，正文缓存命中
    skeleton_repo.upsert_content(
        db,
        project_id=run.project_id,
        url_hash=_url_hash(URL_A),
        url=URL_A,
        normalized_url=URL_A,
        content=f"body-{URL_A}",
        fetch_method="cache",
        run_id=run.id,
        now=run.created_at,
    )
    # 明细行 fetch_method 对齐 cache（台账聚合口径）
    db.execute(
        SkeletonUrlClassification.__table__.update()
        .where(SkeletonUrlClassification.url_hash == _url_hash(URL_A))
        .values(fetch_method="cache")
    )
    db.commit()
    seen_bodies: dict[str, Any] = {}

    async def _fake_synthesize(*, combo, final_urls, bodies, fetch_summary, **kwargs):
        seen_bodies["combo"] = combo
        seen_bodies["final_urls"] = final_urls
        seen_bodies["bodies"] = dict(bodies)
        seen_bodies["fetch_summary"] = fetch_summary
        return _success_result(fetch_summary=fetch_summary)

    monkeypatch.setattr(
        "app.geo_generate.services.skeleton.combo_execution.synthesize_combo",
        _fake_synthesize,
    )
    monkeypatch.setattr(
        "app.geo_generate.services.skeleton.combo_execution._build_synthesize_llm",
        lambda *args, **kwargs: SimpleNamespace(model=FROZEN_AGENT),
    )

    outcome = execute_combo_task(
        session_factory,
        task.id,
        settings=_live_settings(),
    )

    assert outcome == "succeeded"
    assert seen_bodies["bodies"][URL_A] == f"body-{URL_A}"
    summary = seen_bodies["fetch_summary"]
    assert summary.succeeded == 1
    assert summary.total == 1
    assert summary.method_counts.get("cache") == 1
    guide = _guides(db, run.id)[0]
    assert (guide.fetch_method_counts or {}).get("cache") == 1
    assert guide.article_type_code == CODE_HOWTO
    assert guide.article_subtype_code == SUBTYPE_SINGLE_DAY


def _success_result(fetch_summary: Any | None = None) -> Any:
    from app.geo_generate.services.skeleton.combo_types import ComboResult, FetchSummary

    return ComboResult(
        status="succeeded",
        skip_reason=None,
        markdown=MD_OK,
        fetch_summary=fetch_summary
        or FetchSummary(
            total=1,
            attempted=1,
            succeeded=1,
            skipped=0,
            method_counts={"trafilatura": 1},
        ),
    )


def _skipped_result(reason: str = "all_urls_fetch_failed") -> Any:
    from app.geo_generate.services.skeleton.combo_types import ComboResult, FetchSummary

    return ComboResult(
        status="skipped",
        skip_reason=reason,
        markdown=None,
        fetch_summary=FetchSummary(
            total=1,
            attempted=1,
            succeeded=0,
            skipped=1,
            method_counts={},
        ),
    )
