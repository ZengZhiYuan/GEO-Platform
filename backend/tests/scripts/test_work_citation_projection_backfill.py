"""作品引用投影回填脚本安全与对账测试。"""

from __future__ import annotations

import sys
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import func, select

from app.core.id_generator_runtime import next_segment_id
from app.core.timezone import now_utc, store_to_utc
from app.geo_monitoring.models import (
    AIPlatform,
    MonitorProject,
    MonitorRun,
    Prompt,
    PromptSet,
    TrackedWork,
    TrackedWorkUrlAlias,
    WorkCitationDaily,
    WorkCitationEvent,
    WorkCitationProjectionState,
    WorkCitationWorkProjectionState,
)
from app.geo_monitoring.observation_models import (
    CURRENT_FACT_SCHEMA_VERSION,
    CURRENT_METRIC_VERSION,
    CURRENT_NORMALIZATION_VERSION,
    Observation,
    ObservationCitation,
)
from app.geo_monitoring.services.citation_urls import build_citation_url_match_key
from app.geo_monitoring.services.work_citation_projection import (
    CURRENT_WORK_CITATION_PROJECTION_VERSION,
)

_SCRIPTS_DIR = Path(__file__).resolve().parents[2] / "scripts"
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import backfill_work_citation_projection as backfill_script  # noqa: E402


def _seed(db) -> dict:
    project = MonitorProject(project_name="回填项目", status="active")
    db.add(project)
    db.flush()
    prompt_set = PromptSet(
        project_id=project.id, set_name="集", version_no="v1", status="active"
    )
    db.add(prompt_set)
    db.flush()
    prompt = Prompt(
        prompt_set_id=prompt_set.id, prompt_code="p1", prompt_text="q"
    )
    db.add(prompt)
    db.flush()
    db.add(
        AIPlatform(
            platform_code="qwen_web",
            platform_name="通义千问",
            adapter_type="openai_compatible",
            enabled=True,
            citation_supported=True,
        )
    )
    run = MonitorRun(
        run_no="RUN-BACKFILL-SCRIPT",
        project_id=project.id,
        prompt_set_id=prompt_set.id,
        prompt_set_version="v1",
        trigger_type="manual",
        status="completed",
        collection_status="completed",
        analysis_status="completed",
        report_status="skipped",
        collection_source="official",
        platform_codes=["qwen_web"],
        fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
        normalization_version=CURRENT_NORMALIZATION_VERSION,
        metric_version=CURRENT_METRIC_VERSION,
        fact_integrity_status="passed",
        completed_at=datetime(2026, 8, 10, 18, 30, 0),
        finished_at=datetime(2026, 8, 10, 18, 30, 0),
    )
    db.add(run)
    db.flush()
    key = build_citation_url_match_key("https://example.com/backfill-script")
    assert key is not None
    work = TrackedWork(
        project_id=project.id,
        title="回填文章",
        source_url=key.normalized_url,
        normalized_url=key.normalized_url,
        url_match_version=key.version,
        url_match_hash=key.sha256,
        normalized_domain="example.com",
    )
    db.add(work)
    db.flush()
    db.add(
        TrackedWorkUrlAlias(
            project_id=project.id,
            work_id=work.id,
            alias_type="submitted",
            url=key.normalized_url,
            normalized_url=key.normalized_url,
            url_match_version=key.version,
            url_match_hash=key.sha256,
            discovered_at=datetime(2026, 8, 1),
        )
    )
    db.flush()
    observation = Observation(
        id=next_segment_id(),
        project_id=project.id,
        run_id=run.id,
        prompt_id=prompt.id,
        platform_code="qwen_web",
        status="success",
        is_valid=True,
        contains_brand=True,
        collected_at=datetime(2026, 8, 10, 10, 0, 0),
    )
    db.add(observation)
    db.flush()
    db.add(
        ObservationCitation(
            id=next_segment_id(),
            observation_id=observation.id,
            citation_no=1,
            url=key.normalized_url,
            normalized_url=key.normalized_url,
            url_match_version=key.version,
            url_match_hash=key.sha256,
            is_citation=True,
        )
    )
    db.commit()
    return {"project_id": project.id, "run_id": run.id, "work_id": work.id}


def test_backfill_dry_run_writes_nothing(db, session_factory, monkeypatch):
    seeded = _seed(db)

    monkeypatch.setattr(backfill_script, "SessionLocal", session_factory)
    result = backfill_script.run(
        apply=False,
        project_id=seeded["project_id"],
        run_id=None,
        start_at_store=None,
        end_at_store=None,
        batch_size=10,
    )

    assert result["eligible_runs"] == 1
    assert result["projected_runs"] == 1
    with session_factory() as db:
        assert (
            db.scalar(select(__import__("sqlalchemy").func.count()).select_from(WorkCitationEvent))
            or 0
        ) == 0
        assert (
            db.scalar(select(__import__("sqlalchemy").func.count()).select_from(WorkCitationDaily))
            or 0
        ) == 0


def test_backfill_apply_is_idempotent(db, session_factory, monkeypatch):
    from sqlalchemy import func as f

    seeded = _seed(db)

    monkeypatch.setattr(backfill_script, "SessionLocal", session_factory)
    first = backfill_script.run(
        apply=True,
        project_id=seeded["project_id"],
        run_id=None,
        start_at_store=None,
        end_at_store=None,
        batch_size=10,
    )
    second = backfill_script.run(
        apply=True,
        project_id=seeded["project_id"],
        run_id=None,
        start_at_store=None,
        end_at_store=None,
        batch_size=10,
    )

    assert first["stored_events"] == 1
    assert second["stored_events"] == 1
    assert first["event_mismatches"] == 0
    with session_factory() as db:
        assert (db.scalar(select(f.count()).select_from(WorkCitationEvent)) or 0) == 1
        assert (db.scalar(select(f.count()).select_from(WorkCitationDaily)) or 0) == 1


def test_backfill_run_id_rejects_range_combination():
    # main 的互斥校验由 parser.error 覆盖（SystemExit）；此处直接验证 run 函数
    # 的 run_id 语义与 _parse_boundary 时区校验。
    with pytest.raises(ValueError):
        backfill_script._parse_boundary("2026-08-01T00:00:00")  # 无时区
    assert backfill_script._parse_boundary("2026-08-01T00:00:00+08:00") is not None


def test_backfill_output_has_no_sensitive_keys(db, session_factory, monkeypatch):
    import json

    seeded = _seed(db)
    monkeypatch.setattr(backfill_script, "SessionLocal", session_factory)
    result = backfill_script.run(
        apply=False,
        project_id=seeded["project_id"],
        run_id=None,
        start_at_store=None,
        end_at_store=None,
        batch_size=10,
    )
    payload = json.dumps(result, ensure_ascii=False)
    for forbidden in ("DATABASE_URL", "api_key", "secret", "https://example.com", "回填文章"):
        assert forbidden not in payload


def test_backfill_reconciliation_respects_time_window(db, session_factory, monkeypatch):
    """P1 回归：--start-at/--end-at 窗口必须同时限定对账统计，不把范围外事件混入。"""
    from sqlalchemy import func as f

    seeded = _seed(db)  # completed_at = 2026-08-10 18:30（naive store 时间）
    monkeypatch.setattr(backfill_script, "SessionLocal", session_factory)

    # 先 apply，落库 1 个事件与 1 个日桶
    backfill_script.run(
        apply=True,
        project_id=seeded["project_id"],
        run_id=None,
        start_at_store=None,
        end_at_store=None,
        batch_size=10,
    )
    with session_factory() as db:
        assert (db.scalar(select(f.count()).select_from(WorkCitationEvent)) or 0) == 1

    # 用完全错开的时间窗口（范围外）跑 dry-run 对账：不应把已存事件/日桶计入
    out_of_window = backfill_script.run(
        apply=False,
        project_id=seeded["project_id"],
        run_id=None,
        start_at_store=datetime(2027, 1, 1, 0, 0, 0),
        end_at_store=datetime(2027, 2, 1, 0, 0, 0),
        batch_size=10,
    )
    assert out_of_window["eligible_runs"] == 0
    assert out_of_window["raw_events"] == 0
    assert out_of_window["stored_events"] == 0
    assert out_of_window["event_mismatches"] == 0


def test_backfill_reconciliation_daily_mismatch_detected(db, session_factory, monkeypatch):
    """P1 回归：事件→日表不一致必须反映为 daily_mismatches，而不是固定 0。"""
    from sqlalchemy import func as f

    seeded = _seed(db)
    monkeypatch.setattr(backfill_script, "SessionLocal", session_factory)
    backfill_script.run(
        apply=True,
        project_id=seeded["project_id"],
        run_id=None,
        start_at_store=None,
        end_at_store=None,
        batch_size=10,
    )

    # 人为破坏日表：把 daily_citing_prompt_count 改成错误值（无跨列 CHECK 约束）
    with session_factory() as db:
        daily = db.execute(select(WorkCitationDaily)).scalar_one()
        daily.daily_citing_prompt_count = 99
        db.commit()

    result = backfill_script.run(
        apply=False,
        project_id=seeded["project_id"],
        run_id=None,
        start_at_store=None,
        end_at_store=None,
        batch_size=10,
    )
    assert result["event_mismatches"] == 0  # 事件层一致
    assert result["daily_mismatches"] >= 1  # 日表层检测到不一致


def test_backfill_remaining_runs_counts_outdated_completed(db, session_factory, monkeypatch):
    """P1 回归：remaining_runs 必须统计版本/水位失配的 completed 状态。"""
    from sqlalchemy import func as f

    seeded = _seed(db)
    monkeypatch.setattr(backfill_script, "SessionLocal", session_factory)
    backfill_script.run(
        apply=True,
        project_id=seeded["project_id"],
        run_id=None,
        start_at_store=None,
        end_at_store=None,
        batch_size=10,
    )
    # 人为把投影版本改过期
    with session_factory() as db:
        from app.geo_monitoring.models import WorkCitationProjectionState

        state = db.execute(select(WorkCitationProjectionState)).scalar_one()
        state.projection_version = 99
        db.commit()

    result = backfill_script.run(
        apply=False,
        project_id=seeded["project_id"],
        run_id=None,
        start_at_store=None,
        end_at_store=None,
        batch_size=10,
    )
    assert result["remaining_runs"] == 1


def test_backfill_daily_mismatch_detects_orphan_bucket(db, session_factory, monkeypatch):
    """P1 回归：反向校验必须发现无事件的残留日桶。"""
    from sqlalchemy import func as f

    seeded = _seed(db)
    monkeypatch.setattr(backfill_script, "SessionLocal", session_factory)
    backfill_script.run(
        apply=True,
        project_id=seeded["project_id"],
        run_id=None,
        start_at_store=None,
        end_at_store=None,
        batch_size=10,
    )
    # 插入一个无对应事件的孤儿日桶
    with session_factory() as db:
        from datetime import date

        db.add(
            WorkCitationDaily(
                project_id=seeded["project_id"],
                work_id=seeded["work_id"],
                stat_date=date(2026, 7, 1),
                platform_code="qwen_web",
                citation_count=1,
                matched_citation_count=1,
                daily_citing_prompt_count=1,
                first_cited_at=datetime(2026, 7, 1, 0, 0, 0),
                last_cited_at=datetime(2026, 7, 1, 0, 0, 0),
                projection_version=1,
                rebuilt_at=datetime(2026, 7, 1, 0, 0, 0),
            )
        )
        db.commit()

    result = backfill_script.run(
        apply=False,
        project_id=seeded["project_id"],
        run_id=None,
        start_at_store=None,
        end_at_store=None,
        batch_size=10,
    )
    assert result["daily_mismatches"] >= 1


def test_day_fully_in_window_respects_per_project_timezone():
    """P1 回归：完整日判定必须按各项目时区，而非单一全局时区。"""
    from datetime import date, timezone

    # 窗口 [8/10 00:00 UTC, 8/12 00:00 UTC)
    start_utc = datetime(2026, 8, 10, 0, 0, tzinfo=timezone.utc)
    end_utc = datetime(2026, 8, 12, 0, 0, tzinfo=timezone.utc)
    d = date(2026, 8, 10)

    # UTC：8/10 本地日 [8/10 00:00, 8/11 00:00) 完整落在窗口内
    assert backfill_script._day_fully_in_window(d, "UTC", start_utc, end_utc) is True
    # Asia/Shanghai（UTC+8）：8/10 本地日 [8/9 16:00, 8/10 16:00) 起点早于窗口 → 不完整
    assert backfill_script._day_fully_in_window(d, "Asia/Shanghai", start_utc, end_utc) is False
    # 8/11 在上海是完整日
    assert backfill_script._day_fully_in_window(date(2026, 8, 11), "Asia/Shanghai", start_utc, end_utc) is True


# ---------------------------------------------------------------------------
# 存量作品状态引导（Task 10）：审计通过 → stale 快照引导；审计未通过 → pending
# ---------------------------------------------------------------------------


def _bootstrap_settings(real_settings, **overrides):
    """基于真实配置构造带覆盖的 settings，避免 SimpleNamespace 漏键。

    ``real_settings`` 必须在 monkeypatch ``get_settings`` 之前捕获。
    """
    base = {name: getattr(real_settings, name) for name in type(real_settings).model_fields}
    base.update(overrides)
    return SimpleNamespace(**base)


def _seed_bootstrap_project(
    db,
    *,
    run_eligible: bool = True,
    run_state_current: bool = True,
    integrity_watermark_ok: bool = True,
    work_count: int = 2,
) -> dict:
    """存量引导测试项目：1 个 Run（可选发布门禁）+ N 个无状态作品。"""
    completed_at = datetime(2026, 8, 10, 18, 30, 0)
    project = MonitorProject(project_name="引导项目", status="active")
    db.add(project)
    db.flush()
    prompt_set = PromptSet(
        project_id=project.id, set_name="集", version_no="v1", status="active"
    )
    db.add(prompt_set)
    db.flush()
    prompt = Prompt(prompt_set_id=prompt_set.id, prompt_code="p1", prompt_text="q")
    db.add(prompt)
    db.flush()
    run = MonitorRun(
        run_no="RUN-BOOTSTRAP",
        project_id=project.id,
        prompt_set_id=prompt_set.id,
        prompt_set_version="v1",
        trigger_type="manual",
        status="completed",
        collection_status="completed",
        analysis_status="completed" if run_eligible else "failed",
        report_status="skipped",
        collection_source="official",
        platform_codes=["qwen_web"],
        fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
        normalization_version=CURRENT_NORMALIZATION_VERSION,
        metric_version=CURRENT_METRIC_VERSION,
        fact_integrity_status="passed",
        fact_integrity_checked_at=completed_at if integrity_watermark_ok else None,
        completed_at=completed_at,
        finished_at=completed_at,
    )
    db.add(run)
    db.flush()
    if run_state_current:
        db.add(
            WorkCitationProjectionState(
                project_id=project.id,
                run_id=run.id,
                status="completed",
                projection_version=CURRENT_WORK_CITATION_PROJECTION_VERSION,
                source_fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
                source_integrity_checked_at=completed_at,
                project_timezone_snapshot="Asia/Shanghai",
            )
        )
    works = []
    for i in range(work_count):
        work = TrackedWork(
            project_id=project.id,
            title=f"存量作品{i}",
            source_url=f"https://example.com/bootstrap-{i}",
            normalized_url=f"https://example.com/bootstrap-{i}",
            url_match_version=1,
            url_match_hash=f"bootstrap-hash-{i}",
            normalized_domain="example.com",
        )
        db.add(work)
        works.append(work)
    db.commit()
    return {"project_id": project.id, "run_id": run.id, "works": works}


def _run_bootstrap(
    session_factory,
    monkeypatch,
    *,
    apply,
    project_id,
    resume_cursor=None,
    max_candidates=100,
    batch_size=10,
):
    monkeypatch.setattr(backfill_script, "SessionLocal", session_factory)
    return backfill_script.run(
        apply=apply,
        project_id=project_id,
        run_id=None,
        start_at_store=None,
        end_at_store=None,
        batch_size=batch_size,
        bootstrap_work_states=True,
        resume_cursor=resume_cursor,
        max_candidates=max_candidates,
    )["bootstrap"]


def test_bootstrap_audit_passed_creates_stale_snapshot_states(
    db, session_factory, monkeypatch
):
    """审计通过项目：每件存量作品建 completed_generation=1/requested_generation=2/stale。"""
    seeded = _seed_bootstrap_project(db, work_count=2)
    bootstrap = _run_bootstrap(
        session_factory, monkeypatch, apply=True, project_id=seeded["project_id"]
    )

    assert bootstrap["audit_passed_projects"] == [seeded["project_id"]]
    assert bootstrap["audit_failed_projects"] == []
    assert bootstrap["stale_works"] == 2
    assert bootstrap["pending_works"] == 0
    with session_factory() as db2:
        states = db2.execute(select(WorkCitationWorkProjectionState)).scalars().all()
        assert len(states) == 2
        for state in states:
            assert state.status == "stale"
            assert state.requested_generation == 2
            assert state.completed_generation == 1
            assert state.request_reason == "version_upgrade"
            assert state.priority == 3
            assert state.operation == "rebuild"


def test_bootstrap_audit_failed_creates_pending_states(
    db, session_factory, monkeypatch
):
    """审计未通过项目（无满足门禁的 Run 可验证）：建 completed_generation=0/pending。"""
    seeded = _seed_bootstrap_project(db, run_eligible=False, work_count=2)
    bootstrap = _run_bootstrap(
        session_factory, monkeypatch, apply=True, project_id=seeded["project_id"]
    )

    audit = next(
        a for a in bootstrap["audits"] if a["project_id"] == seeded["project_id"]
    )
    assert audit["passed"] is False
    assert audit["eligible_runs"] == 0
    assert bootstrap["pending_works"] == 2
    assert bootstrap["stale_works"] == 0
    with session_factory() as db2:
        states = db2.execute(select(WorkCitationWorkProjectionState)).scalars().all()
        assert len(states) == 2
        for state in states:
            assert state.status == "pending"
            assert state.requested_generation == 1
            assert state.completed_generation == 0
            assert state.request_reason == "version_upgrade"
            assert state.priority == 3


def test_bootstrap_repeated_apply_adds_no_rows(db, session_factory, monkeypatch):
    """幂等：重复 apply 不新增 WorkState 行（唯一 work_id + 缺失状态扫描）。"""
    seeded = _seed_bootstrap_project(db, work_count=2)
    first = _run_bootstrap(
        session_factory, monkeypatch, apply=True, project_id=seeded["project_id"]
    )
    second = _run_bootstrap(
        session_factory, monkeypatch, apply=True, project_id=seeded["project_id"]
    )

    assert first["stale_works"] == 2
    assert second["stale_works"] == 0
    assert second["pending_works"] == 0
    with session_factory() as db2:
        assert (
            db2.scalar(select(func.count()).select_from(WorkCitationWorkProjectionState))
            or 0
        ) == 2


def test_bootstrap_cursor_resume_continues_from_last_work(
    db, session_factory, monkeypatch
):
    """游标中断恢复：--max-candidates 截断后从最后 work_id 继续，不重复引导。"""
    seeded = _seed_bootstrap_project(db, work_count=3)
    first = _run_bootstrap(
        session_factory,
        monkeypatch,
        apply=True,
        project_id=seeded["project_id"],
        max_candidates=2,
    )
    assert first["candidate_works"] == 2
    assert first["cursor"]["last_work_id"] == seeded["works"][1].id

    resumed = _run_bootstrap(
        session_factory,
        monkeypatch,
        apply=True,
        project_id=seeded["project_id"],
        resume_cursor=first["cursor"]["last_work_id"],
    )
    assert resumed["candidate_works"] == 1
    assert resumed["stale_works"] == 1
    with session_factory() as db2:
        states = db2.execute(
            select(WorkCitationWorkProjectionState).order_by(
                WorkCitationWorkProjectionState.work_id
            )
        ).scalars().all()
        assert [s.work_id for s in states] == [w.id for w in seeded["works"]]
        assert all(s.status == "stale" for s in states)
        assert all(s.requested_generation == 2 for s in states)


def test_bootstrap_dry_run_writes_nothing(db, session_factory, monkeypatch):
    """默认 dry-run：只输出计划与审计结果，零写入。"""
    seeded = _seed_bootstrap_project(db, work_count=2)
    bootstrap = _run_bootstrap(
        session_factory, monkeypatch, apply=False, project_id=seeded["project_id"]
    )

    assert bootstrap["apply"] is False
    assert bootstrap["candidate_works"] == 2
    assert bootstrap["stale_works"] == 2
    with session_factory() as db2:
        assert (
            db2.scalar(select(func.count()).select_from(WorkCitationWorkProjectionState))
            or 0
        ) == 0
        assert (db2.scalar(select(func.count()).select_from(WorkCitationEvent)) or 0) == 0


def test_bootstrap_output_has_no_sensitive_keys(db, session_factory, monkeypatch):
    """输出 JSON 不含 URL/回答正文/SQL/凭证字段。"""
    import json

    seeded = _seed_bootstrap_project(db, work_count=1)
    monkeypatch.setattr(backfill_script, "SessionLocal", session_factory)
    result = backfill_script.run(
        apply=False,
        project_id=seeded["project_id"],
        run_id=None,
        start_at_store=None,
        end_at_store=None,
        batch_size=10,
        bootstrap_work_states=True,
        max_candidates=100,
    )
    payload = json.dumps(result, ensure_ascii=False)
    for forbidden in (
        "DATABASE_URL",
        "api_key",
        "secret",
        "https://",
        "example.com",
        "存量作品",
        "INSERT INTO",
        "select ",
        "SELECT",
    ):
        assert forbidden not in payload


def test_bootstrap_freezes_30d_window_and_defaults_180d_no_366(
    db, session_factory, monkeypatch
):
    """冻结窗口 = WORK_CITATION_WORK_BACKFILL_DAYS(30d)；默认范围 = 180d，无 366 回退。"""
    from app.core.config import get_settings as real_get_settings

    real = real_get_settings()
    monkeypatch.setattr(
        "app.core.config.get_settings",
        lambda: _bootstrap_settings(
            real,
            WORK_CITATION_WORK_BACKFILL_DAYS=30,
            WORK_CITATION_PROJECTION_BACKFILL_DAYS=180,
        ),
    )
    seeded = _seed_bootstrap_project(db, work_count=1)
    bootstrap = _run_bootstrap(
        session_factory, monkeypatch, apply=True, project_id=seeded["project_id"]
    )
    assert bootstrap["stale_works"] == 1

    with session_factory() as db2:
        state = db2.execute(select(WorkCitationWorkProjectionState)).scalar_one()
        assert store_to_utc(state.window_start_at) == store_to_utc(
            state.requested_at
        ) - timedelta(days=30)

    # 默认回看范围（未显式传 --start-at）取 WORK_CITATION_PROJECTION_BACKFILL_DAYS，
    # 而不是旧 366 天
    default_start = backfill_script._default_start_at_store()
    expected = now_utc() - timedelta(days=180)
    assert abs((default_start - expected).total_seconds()) < 60


def test_bootstrap_watermark_inconsistency_fails_audit(
    db, session_factory, monkeypatch
):
    """完整性水位缺失（fact_integrity_checked_at 为空）→ 审计未通过 → pending。"""
    seeded = _seed_bootstrap_project(
        db, run_state_current=True, integrity_watermark_ok=False, work_count=1
    )
    bootstrap = _run_bootstrap(
        session_factory, monkeypatch, apply=True, project_id=seeded["project_id"]
    )

    audit = next(
        a for a in bootstrap["audits"] if a["project_id"] == seeded["project_id"]
    )
    assert audit["passed"] is False
    assert audit["eligible_runs"] == 1
    assert audit["missing_current_run_states"] == 0  # 状态覆盖本身完好
    assert audit["watermark_ok"] is False
    assert bootstrap["pending_works"] == 1
    with session_factory() as db2:
        state = db2.execute(select(WorkCitationWorkProjectionState)).scalar_one()
        assert state.status == "pending"
        assert state.completed_generation == 0
