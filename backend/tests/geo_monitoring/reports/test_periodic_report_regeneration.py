"""周期报告强制再生服务状态机测试。

覆盖：默认请求幂等不变、合格 V2 完成报告创建下一代、进行中合并、失败复用、
不合格来源 40923、软删除屏障、并发唯一冲突回读与冻结/LLM 审计复制。
"""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from app.core.exceptions import BusinessException
from app.geo_monitoring.reports.competitive_periodic_context import (
    build_competitive_periodic_context,
)
from app.geo_monitoring.reports.competitive_periodic_work_citations import (
    build_work_citation_section,
)
from app.geo_monitoring.reports.periodic_service import (
    PeriodicReportTriggerRequest,
    PeriodicReportTriggerResult,
    trigger_periodic_report_for_project,
)
from app.geo_monitoring.reports.storage import (
    GeoReport,
    process_report_generation,
)
from app.geo_monitoring.reports.template_registry import (
    COMPETITIVE_PERIODIC_V2,
    STRUCTURED,
)
from tests.geo_monitoring.reports._competitive_periodic_seeds import (
    append_competitive_periodic_run,
    build_v2_scope_snapshot,
    seed_competitive_periodic_project,
)

SHANGHAI = ZoneInfo("Asia/Shanghai")
WEEK_START = datetime(2026, 8, 10, 0, 0, 0, tzinfo=SHANGHAI)
WEEK_END = datetime(2026, 8, 17, 0, 0, 0, tzinfo=SHANGHAI)

_LLM_AUDIT = {
    "report_llm_input_snapshot": {"schema_version": "1.0", "report": {"report_id": 7}},
    "report_llm_input_hash": "a" * 64,
    "report_llm_schema_version": "1.0",
    "report_llm_result_json": {"overall_analysis": "结论"},
    "report_llm_model": "fake-report-model",
}


def _request(*, force_regenerate: bool = False, **overrides) -> PeriodicReportTriggerRequest:
    kwargs = dict(
        report_type="weekly",
        period_start=WEEK_START,
        period_end=WEEK_END,
        template_code=COMPETITIVE_PERIODIC_V2,
        force_regenerate=force_regenerate,
    )
    kwargs.update(overrides)
    return PeriodicReportTriggerRequest(**kwargs)


def _seed_and_reports(session_factory):
    """建项目并完成首次生成（gen1 completed，含完整 v2 快照与 LLM 审计）。"""
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    dispatched: list[int] = []
    with session_factory() as db:
        result = trigger_periodic_report_for_project(
            db,
            seed["project_id"],
            _request(),
            dispatch_report=lambda report_id: dispatched.append(report_id),
        )
        gen1 = result.report
        assert gen1 is not None
        gen1.status = "completed"
        gen1.completed_at = datetime(2026, 8, 20, 2, 0, 0)
        # 模拟已上传：文件元数据与完整 v2 冻结快照、LLM 审计随行落库
        gen1.file_size = 12
        gen1.checksum = "abc123"
        gen1.data_scope_snapshot = build_v2_scope_snapshot(seed)
        for field, value in _LLM_AUDIT.items():
            setattr(gen1, field, value)
        db.commit()
    return seed, gen1.id, dispatched


def _reports_for(db, project_id: int) -> list[GeoReport]:
    return list(
        db.execute(
            select(GeoReport)
            .where(
                GeoReport.project_id == project_id,
                GeoReport.report_type == "weekly",
                GeoReport.period_start == WEEK_START,
                GeoReport.period_end == WEEK_END,
            )
            .order_by(GeoReport.generation_no.asc(), GeoReport.id.asc())
        )
        .scalars()
        .all()
    )


def test_force_false_creates_first_generation(session_factory):
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    dispatched: list[int] = []
    with session_factory() as db:
        result = trigger_periodic_report_for_project(
            db,
            seed["project_id"],
            _request(),
            dispatch_report=lambda report_id: dispatched.append(report_id),
        )
    assert result.action == "created"
    assert result.report is not None
    assert result.report.generation_no == 1
    assert result.report.supersedes_report_id is None
    assert result.source_report_id is None
    assert dispatched == [result.report.id]


def test_force_false_completed_idempotent_no_dispatch(session_factory):
    seed, gen1_id, dispatched = _seed_and_reports(session_factory)
    with session_factory() as db:
        result = trigger_periodic_report_for_project(
            db,
            seed["project_id"],
            _request(),
            dispatch_report=lambda report_id: dispatched.append(report_id),
        )
    assert result.action == "completed"
    assert result.report is not None
    assert result.report.id == gen1_id
    assert result.report.generation_no == 1
    assert dispatched == [gen1_id]  # 首次派发仍保留；completed 命中不新增派发


def test_force_true_creates_second_generation(session_factory):
    seed, gen1_id, dispatched = _seed_and_reports(session_factory)
    with session_factory() as db:
        result = trigger_periodic_report_for_project(
            db,
            seed["project_id"],
            _request(force_regenerate=True),
            dispatch_report=lambda report_id: dispatched.append(report_id),
        )
    assert result.action == "regenerated"
    assert result.source_report_id == gen1_id
    assert result.report is not None
    assert result.report.generation_no == 2
    assert result.report.supersedes_report_id == gen1_id
    assert result.report.status == "pending"
    assert dispatched == [gen1_id, result.report.id]  # 只派发新 ID
    with session_factory() as db:
        rows = _reports_for(db, seed["project_id"])
        assert [r.generation_no for r in rows] == [1, 2]
        gen1 = db.get(GeoReport, gen1_id)
        # 来源报告字段与文件标识保持不变
        assert gen1.status == "completed"
        assert gen1.oss_id is None
        assert gen1.file_name.endswith(".pdf")
        assert gen1.file_size == 12
        assert gen1.checksum == "abc123"


def test_force_again_creates_third_generation(session_factory):
    seed, gen1_id, dispatched = _seed_and_reports(session_factory)
    with session_factory() as db:
        result2 = trigger_periodic_report_for_project(
            db,
            seed["project_id"],
            _request(force_regenerate=True),
            dispatch_report=lambda report_id: dispatched.append(report_id),
        )
        assert result2.report is not None
        result2.report.status = "completed"
        db.commit()
        result3 = trigger_periodic_report_for_project(
            db,
            seed["project_id"],
            _request(force_regenerate=True),
            dispatch_report=lambda report_id: dispatched.append(report_id),
        )
    assert result3.action == "regenerated"
    assert result3.source_report_id == result2.report.id
    assert result3.report is not None
    assert result3.report.generation_no == 3
    assert result3.report.supersedes_report_id == result2.report.id


def test_force_merges_latest_in_progress(session_factory):
    """最新版本 pending/generating 时 force 合并，不新建、不重复派发。"""
    seed, gen1_id, dispatched = _seed_and_reports(session_factory)
    with session_factory() as db:
        result2 = trigger_periodic_report_for_project(
            db,
            seed["project_id"],
            _request(force_regenerate=True),
            dispatch_report=lambda report_id: dispatched.append(report_id),
        )
        gen2 = result2.report
        assert gen2 is not None
        # 再次 force（gen2 仍 pending）→ 合并该进行中版本
        result3 = trigger_periodic_report_for_project(
            db,
            seed["project_id"],
            _request(force_regenerate=True),
            dispatch_report=lambda report_id: dispatched.append(report_id),
        )
    assert result3.action == "reused"
    assert result3.report is not None
    assert result3.report.id == gen2.id
    assert result3.report.generation_no == 2
    # 合并只复用既有版本并按现有 reused 语义重新投递；不产生任何新版本派发
    assert set(dispatched) == {gen1_id, gen2.id}


def test_force_reuses_failed_latest_without_new_generation(session_factory):
    seed, gen1_id, dispatched = _seed_and_reports(session_factory)
    with session_factory() as db:
        result2 = trigger_periodic_report_for_project(
            db,
            seed["project_id"],
            _request(force_regenerate=True),
            dispatch_report=lambda report_id: dispatched.append(report_id),
        )
        gen2 = result2.report
        assert gen2 is not None
        gen2.status = "failed"
        gen2.error_message = "渲染失败"
        db.commit()
        result3 = trigger_periodic_report_for_project(
            db,
            seed["project_id"],
            _request(force_regenerate=True),
            dispatch_report=lambda report_id: dispatched.append(report_id),
        )
    assert result3.action == "reused"
    assert result3.report is not None
    assert result3.report.id == gen2.id
    assert result3.report.generation_no == 2  # 不创建 generation_no 加一
    with session_factory() as db:
        assert len(_reports_for(db, seed["project_id"])) == 2


def test_force_rejects_legacy_or_invalid_sources(session_factory):
    """schema v1、缺字段、类型错误、元数据不一致均 40923，且不建行。"""
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    base = build_v2_scope_snapshot(seed)
    cases: list[dict] = [
        {**base, "scope_schema_version": 1},
        {**base, "current": {"run_ids": "not-a-list", "data_completeness": "complete"}},
        {**base, "period_end": "2026-08-18T00:00:00+08:00"},
        {**base, "previous": None},
        {**base, "current": None},
    ]
    for snapshot in cases:
        dispatched: list[int] = []
        with session_factory() as db:
            trigger_periodic_report_for_project(
                db,
                seed["project_id"],
                _request(),
                dispatch_report=lambda report_id: dispatched.append(report_id),
            )
            gen1 = db.execute(
                select(GeoReport).where(
                    GeoReport.project_id == seed["project_id"],
                    GeoReport.template_code == COMPETITIVE_PERIODIC_V2,
                    GeoReport.generation_no == 1,
                )
            ).scalars().first()
            gen1.status = "completed"
            gen1.data_scope_snapshot = snapshot
            db.commit()
            with pytest.raises(BusinessException) as exc:
                trigger_periodic_report_for_project(
                    db,
                    seed["project_id"],
                    _request(force_regenerate=True),
                    dispatch_report=lambda report_id: dispatched.append(report_id),
                )
        assert exc.value.code == 40923
        assert exc.value.status_code == 409
        details = exc.value.data or {}
        assert details.get("report_id") == gen1.id
        with session_factory() as db:
            assert len(_reports_for(db, seed["project_id"])) == 1  # 不创建错误版本


def test_force_rejects_non_v2_template(session_factory):
    """completed structured 周报不可再生：40923，不建行。"""
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    dispatched: list[int] = []
    with session_factory() as db:
        result = trigger_periodic_report_for_project(
            db,
            seed["project_id"],
            _request(template_code=STRUCTURED),
            dispatch_report=lambda report_id: dispatched.append(report_id),
        )
        assert result.report is not None
        result.report.status = "completed"
        db.commit()
        with pytest.raises(BusinessException) as exc:
            trigger_periodic_report_for_project(
                db,
                seed["project_id"],
                _request(force_regenerate=True, template_code=STRUCTURED),
                dispatch_report=lambda report_id: dispatched.append(report_id),
            )
    assert exc.value.code == 40923
    with session_factory() as db:
        rows = db.execute(
            select(GeoReport).where(
                GeoReport.project_id == seed["project_id"],
                GeoReport.template_code == STRUCTURED,
            )
        ).scalars().all()
        assert len(rows) == 1


def test_force_deleted_latest_is_barrier(session_factory):
    """最新同逻辑版本已软删除：返回 deleted，不复活、不新建。"""
    seed, gen1_id, dispatched = _seed_and_reports(session_factory)
    with session_factory() as db:
        gen1 = db.get(GeoReport, gen1_id)
        gen1.is_deleted = True
        db.commit()
        result = trigger_periodic_report_for_project(
            db,
            seed["project_id"],
            _request(force_regenerate=True),
            dispatch_report=lambda report_id: dispatched.append(report_id),
        )
    assert result.action == "deleted"
    with session_factory() as db:
        assert len(_reports_for(db, seed["project_id"])) == 1


def test_force_copy_preserves_frozen_snapshot_and_llm_audit(session_factory):
    """新版本深拷贝来源冻结快照与 LLM 审计，禁止共享可变对象。"""
    seed, gen1_id, dispatched = _seed_and_reports(session_factory)
    with session_factory() as db:
        result = trigger_periodic_report_for_project(
            db,
            seed["project_id"],
            _request(force_regenerate=True),
            dispatch_report=lambda report_id: dispatched.append(report_id),
        )
        gen1 = db.get(GeoReport, gen1_id)
        gen2 = result.report
        assert gen2 is not None
        # 强制再生子版本：Run/Prompt/平台/周期沿用来源，schema 升 v3 并按
        # 再生时点重新冻结品牌比较范围（不简单 deepcopy 整个来源快照）
        assert gen2.data_scope_snapshot["current"] == gen1.data_scope_snapshot["current"]
        assert gen2.data_scope_snapshot["previous"] == gen1.data_scope_snapshot["previous"]
        assert gen2.data_scope_snapshot["scope_schema_version"] == 3
        assert gen1.data_scope_snapshot["scope_schema_version"] == 2
        assert gen2.data_scope_snapshot["brand_comparison_scope"]["fingerprint"]
        assert gen2.data_scope_snapshot["metric_definition_fingerprint"]
        assert gen2.report_llm_input_snapshot == gen1.report_llm_input_snapshot
        assert gen2.report_llm_result_json == gen1.report_llm_result_json
        assert gen2.report_llm_model == gen1.report_llm_model
        assert gen2.report_llm_generated_at == gen1.report_llm_generated_at
        assert gen2.data_completeness == gen1.data_completeness
        # 独立对象：修改 gen1 快照不影响 gen2
        gen1.data_scope_snapshot["current"]["run_ids"].append(999)
        assert 999 not in gen2.data_scope_snapshot["current"]["run_ids"]
        # 版本化文件名：第 2 版后缀
        assert "（第 2 版）.pdf" in gen2.file_name
        assert gen2.file_name != gen1.file_name
        assert len(gen2.file_name) <= 255


def test_force_unique_conflict_rolls_back_and_merges(session_factory, monkeypatch):
    """唯一键冲突后回滚重读：最新非终态则合并，不吞真实错误。"""
    import app.geo_monitoring.reports.periodic_service as svc

    seed, gen1_id, dispatched = _seed_and_reports(session_factory)
    # 模拟并发窗口：DB 中已存在 gen2（pending，另一请求创建），
    # 本请求的“最新版本”读取仍返回 gen1 → 尝试创建 gen2 → 唯一键冲突。
    with session_factory() as db:
        trigger_periodic_report_for_project(
            db,
            seed["project_id"],
            _request(force_regenerate=True),
            dispatch_report=lambda report_id: dispatched.append(report_id),
        )
        gen2_id = dispatched[-1]

    real_find_latest = svc._find_latest_report
    calls = {"n": 0}

    def _stale_latest(db, *, project_id, request):
        # 第一次（决策时）仍看到旧快照 gen1；回读时走真实逻辑
        calls["n"] += 1
        if calls["n"] == 1:
            return db.execute(
                select(GeoReport).where(
                    GeoReport.project_id == project_id,
                    GeoReport.report_type == request.report_type,
                    GeoReport.period_start == request.period_start,
                    GeoReport.period_end == request.period_end,
                    GeoReport.format == "pdf",
                    GeoReport.template_code == request.template_code,
                    GeoReport.generation_no == 1,
                )
            ).scalars().first()
        return real_find_latest(db, project_id=project_id, request=request)

    monkeypatch.setattr(svc, "_find_latest_report", _stale_latest)
    with session_factory() as db:
        result = trigger_periodic_report_for_project(
            db,
            seed["project_id"],
            _request(force_regenerate=True),
            dispatch_report=lambda report_id: dispatched.append(report_id),
        )
    monkeypatch.setattr(svc, "_find_latest_report", real_find_latest)
    assert calls["n"] >= 2  # 冲突后确实执行了重新读取
    # 回读最新（gen2 pending）→ 合并为 reused，派发既有 gen2，不创建 gen3
    assert result.action == "reused"
    assert result.report is not None
    assert result.report.id == gen2_id
    assert result.report.generation_no == 2
    with session_factory() as db:
        rows = _reports_for(db, seed["project_id"])
        assert [r.generation_no for r in rows] == [1, 2]


def test_force_unique_conflict_with_completed_latest_creates_next_generation(
    session_factory, monkeypatch
):
    """唯一键冲突后回读最新为 completed：以其为来源受控再生成，不抛 500。"""
    import app.geo_monitoring.reports.periodic_service as svc

    seed, gen1_id, dispatched = _seed_and_reports(session_factory)
    with session_factory() as db:
        # 并发请求已完成 gen2
        trigger_periodic_report_for_project(
            db,
            seed["project_id"],
            _request(force_regenerate=True),
            dispatch_report=lambda report_id: dispatched.append(report_id),
        )
        gen2 = db.get(GeoReport, dispatched[-1])
        gen2.status = "completed"
        db.commit()

    real_find_latest = svc._find_latest_report
    calls = {"n": 0}

    def _stale_latest(db, *, project_id, request):
        calls["n"] += 1
        if calls["n"] == 1:
            return db.execute(
                select(GeoReport).where(
                    GeoReport.project_id == project_id,
                    GeoReport.report_type == request.report_type,
                    GeoReport.period_start == request.period_start,
                    GeoReport.period_end == request.period_end,
                    GeoReport.format == "pdf",
                    GeoReport.template_code == request.template_code,
                    GeoReport.generation_no == 1,
                )
            ).scalars().first()
        return real_find_latest(db, project_id=project_id, request=request)

    monkeypatch.setattr(svc, "_find_latest_report", _stale_latest)
    with session_factory() as db:
        result = trigger_periodic_report_for_project(
            db,
            seed["project_id"],
            _request(force_regenerate=True),
            dispatch_report=lambda report_id: dispatched.append(report_id),
        )
    monkeypatch.setattr(svc, "_find_latest_report", real_find_latest)
    assert calls["n"] >= 2  # 冲突后确实执行了重新读取
    # 受控再生成：基于并发完成的 gen2 创建 gen3，不抛 500
    assert result.action == "regenerated"
    assert result.report is not None
    assert result.report.generation_no == 3
    assert result.source_report_id is not None
    with session_factory() as db:
        rows = _reports_for(db, seed["project_id"])
        assert [r.generation_no for r in rows] == [1, 2, 3]


def test_default_request_returns_latest_generation(session_factory):
    """第 2 代 completed 后，普通（force=false）请求返回第 2 代。"""
    seed, gen1_id, dispatched = _seed_and_reports(session_factory)
    with session_factory() as db:
        result2 = trigger_periodic_report_for_project(
            db,
            seed["project_id"],
            _request(force_regenerate=True),
            dispatch_report=lambda report_id: dispatched.append(report_id),
        )
        assert result2.report is not None
        result2.report.status = "completed"
        db.commit()
        result = trigger_periodic_report_for_project(
            db,
            seed["project_id"],
            _request(),
            dispatch_report=lambda report_id: dispatched.append(report_id),
        )
    assert result.action == "completed"
    assert result.report is not None
    assert result.report.generation_no == 2
    assert result.report.id == result2.report.id


def test_versioned_file_name_respects_length_budget():
    """255 字符品牌名的第 2 / 第 10 代文件名始终不超过数据库上限。"""
    from app.geo_monitoring.reports.periodic_service import (
        PERIODIC_FILE_NAME_MAX_LEN,
        _versioned_file_name,
        periodic_file_name,
    )

    brand = "长" * 255
    base = periodic_file_name(
        "weekly",
        WEEK_START,
        WEEK_END,
        brand_name=brand,
        template_code=COMPETITIVE_PERIODIC_V2,
    )
    assert len(base) == PERIODIC_FILE_NAME_MAX_LEN
    for generation_no in (2, 10):
        name = _versioned_file_name(base, generation_no)
        assert len(name) <= PERIODIC_FILE_NAME_MAX_LEN
        assert f"（第 {generation_no} 版）.pdf" in name
    # 第 10 代与第 2 代文件名不同，且都保留 .pdf 扩展名
    assert _versioned_file_name(base, 2) != _versioned_file_name(base, 10)


# ---------- Worker 离线渲染与 LLM 复用（Task 4） ----------


class _FakeOSS:
    def __init__(self):
        self.uploads = []
        self.confirms = []

    def upload(self, *, file_name, content, content_type):
        self.uploads.append((file_name, len(content)))
        return f"OSS-{len(self.uploads)}"

    def confirm(self, *, biz_id, oss_id):
        self.confirms.append((biz_id, oss_id))


def _make_regenerated_child(session_factory, seed, gen1_id, dispatched):
    """创建 gen2（pending，复制冻结快照与 LLM 审计）并返回其 ID。"""
    with session_factory() as db:
        result = trigger_periodic_report_for_project(
            db,
            seed["project_id"],
            _request(force_regenerate=True),
            dispatch_report=lambda report_id: dispatched.append(report_id),
        )
        assert result.report is not None
        return result.report.id


def test_regenerated_child_renders_from_frozen_scope(
    session_factory, monkeypatch, report_storage
):
    """Worker 处理再生子版本：只用冻结 Run、不触发实时快照构建、不覆盖冻结快照。"""
    import app.geo_monitoring.reports.competitive_periodic_context as ctx_module
    import app.geo_monitoring.reports.storage as storage_module

    seed, gen1_id, dispatched = _seed_and_reports(session_factory)
    gen2_id = _make_regenerated_child(session_factory, seed, gen1_id, dispatched)
    # 追加新的合格 Run：实时路径会纳入，冻结路径必须忽略
    append_competitive_periodic_run(session_factory, seed, target_rank=5)

    # 实时快照构建一律失败；context 必须走冻结入口
    def _forbid_live(*_args, **_kwargs):
        raise AssertionError("再生路径不得调用实时快照构建")

    monkeypatch.setattr(ctx_module, "build_competitive_scope_snapshot", _forbid_live)
    real_build = storage_module.build_competitive_periodic_context
    captured = {}

    def _wrapped(db, project_id, report_type, period_start, period_end, **kwargs):
        assert kwargs.get("frozen_scope_snapshot") is not None, "再生版本必须传冻结快照"
        context = real_build(
            db,
            project_id,
            report_type,
            period_start,
            period_end,
            options=kwargs.get("options"),
            frozen_scope_snapshot=kwargs.get("frozen_scope_snapshot"),
        )
        captured["context"] = context
        return context

    monkeypatch.setattr(storage_module, "build_competitive_periodic_context", _wrapped)
    monkeypatch.setattr(
        storage_module, "render_competitive_periodic_pdf", lambda html, context: b"fake-pdf-bytes"
    )
    fake = _FakeOSS()
    with session_factory() as db:
        out = process_report_generation(db, gen2_id, oss_client=fake, storage=report_storage)

    assert out.status == "completed"
    assert out.oss_id is not None
    assert fake.uploads == [(out.file_name, len(b"fake-pdf-bytes"))]
    assert len(fake.confirms) == 1
    # 冻结范围：统计与快照仍来自原 current / previous Run ID
    assert captured["context"]["data_scope"]["current"]["run_ids"] == list(
        seed["current_run_ids"]
    )
    assert captured["context"]["data_scope"]["previous"]["run_ids"] == list(
        seed["previous_run_ids"]
    )
    assert captured["context"]["sample_coverage"]["run_count"] == len(
        seed["current_run_ids"]
    )
    with session_factory() as db:
        gen2 = db.get(GeoReport, gen2_id)
        gen1 = db.get(GeoReport, gen1_id)
        # Worker 不得用 context 重建的 data_scope 覆盖子版本冻结快照：
        # 冻结 Run 集合沿用来源，schema 升 v3 并保留再生时冻结的品牌范围
        assert gen2.data_scope_snapshot["current"] == gen1.data_scope_snapshot["current"]
        assert gen2.data_scope_snapshot["previous"] == gen1.data_scope_snapshot["previous"]
        assert gen2.data_scope_snapshot["scope_schema_version"] == 3
        assert gen2.data_scope_snapshot["brand_comparison_scope"]["fingerprint"]
        assert gen2.data_completeness == gen1.data_completeness


def test_regenerated_child_reuses_llm_result_without_llm_call(
    session_factory, monkeypatch, report_storage
):
    """LLM 客户端替换为抛异常：再生子版本仍成功，未触发 LLM，审计结果保持。"""
    import app.geo_monitoring.reports.storage as storage_module

    seed, gen1_id, dispatched = _seed_and_reports(session_factory)
    gen2_id = _make_regenerated_child(session_factory, seed, gen1_id, dispatched)

    def _forbid_llm(*_args, **_kwargs):
        raise AssertionError("再生路径不得调用报告 LLM")

    monkeypatch.setattr(storage_module, "_resolve_report_llm_client", _forbid_llm)
    monkeypatch.setattr(
        storage_module, "render_competitive_periodic_pdf", lambda html, context: b"fake-pdf-bytes"
    )
    fake = _FakeOSS()
    with session_factory() as db:
        out = process_report_generation(db, gen2_id, oss_client=fake, storage=report_storage)
    assert out.status == "completed"
    assert out.report_llm_result_json == _LLM_AUDIT["report_llm_result_json"]
    assert out.report_llm_model == _LLM_AUDIT["report_llm_model"]
    assert out.report_llm_input_snapshot == _LLM_AUDIT["report_llm_input_snapshot"]


def test_regenerated_child_keeps_source_report_untouched(
    session_factory, monkeypatch, report_storage
):
    """来源报告 status / 文件标识 / 冻结快照 / LLM 审计在子版本处理后逐项不变。"""
    import app.geo_monitoring.reports.storage as storage_module

    seed, gen1_id, dispatched = _seed_and_reports(session_factory)
    gen2_id = _make_regenerated_child(session_factory, seed, gen1_id, dispatched)
    monkeypatch.setattr(
        storage_module, "render_competitive_periodic_pdf", lambda html, context: b"fake-pdf-bytes"
    )
    with session_factory() as db:
        before = db.get(GeoReport, gen1_id)
        snapshot_before = dict(before.data_scope_snapshot)
        llm_before = dict(before.report_llm_result_json)
    fake = _FakeOSS()
    with session_factory() as db:
        process_report_generation(db, gen2_id, oss_client=fake, storage=report_storage)
    with session_factory() as db:
        after = db.get(GeoReport, gen1_id)
    assert after.status == "completed"
    assert after.oss_id is None
    assert after.file_name.endswith(".pdf")
    assert after.file_size == 12
    assert after.checksum == "abc123"
    assert after.data_scope_snapshot == snapshot_before
    assert after.report_llm_result_json == llm_before
    assert after.generation_no == 1
    assert after.supersedes_report_id is None


def test_regenerated_child_with_invalid_frozen_snapshot_fails_safely(
    session_factory, monkeypatch, report_storage
):
    """不可信任务携带损坏冻结快照进入 Worker：明确失败，绝不回退实时数据。"""
    import app.geo_monitoring.reports.storage as storage_module

    seed, gen1_id, dispatched = _seed_and_reports(session_factory)
    gen2_id = _make_regenerated_child(session_factory, seed, gen1_id, dispatched)
    with session_factory() as db:
        gen2 = db.get(GeoReport, gen2_id)
        gen2.data_scope_snapshot = {
            "scope_schema_version": 1,
            "run_ids": [seed["current_run_ids"][0]],
        }
        db.commit()
    monkeypatch.setattr(
        storage_module, "render_competitive_periodic_pdf", lambda html, context: b"fake-pdf-bytes"
    )
    fake = _FakeOSS()
    with session_factory() as db:
        out = process_report_generation(db, gen2_id, oss_client=fake, storage=report_storage)
    assert out.status == "failed"
    assert out.oss_id is None
    assert fake.uploads == []
    assert out.error_message
    # 安全错误：不泄露 Run ID
    assert str(seed["current_run_ids"][0]) not in (out.error_message or "")


# ---------- P0：再生报告的作品引用章节冻结（WorkCitationEvent 按来源 Run 过滤） ----------


def _insert_work(session_factory, seed) -> int:
    """建一个发布在当前周期内的作品，返回 work_id。"""
    from datetime import timedelta

    from app.geo_monitoring.models import TrackedWork

    with session_factory() as db:
        work = TrackedWork(
            project_id=seed["project_id"],
            title="冻结作品",
            source_url="https://example.com/frozen",
            normalized_url="https://example.com/frozen",
            url_match_version=1,
            url_match_hash="hash-frozen",
            normalized_domain="example.com",
            source_name="示例站点",
            source_type="news_media",
            published_at=seed["current_start"] + timedelta(days=1),
            published_at_source="article_record",
            link_status="normal",
        )
        db.add(work)
        db.commit()
        return work.id


def _insert_citation_event(session_factory, seed, run_id, work_id) -> None:
    """为指定 Run 插入一条引用事件（引用统计 / 样例 / 趋势的数据源）。"""
    from datetime import timedelta

    from app.geo_monitoring.models import WorkCitationEvent

    with session_factory() as db:
        when = seed["current_start"] + timedelta(days=2)
        db.add(
            WorkCitationEvent(
                project_id=seed["project_id"],
                work_id=work_id,
                observation_id=run_id * 1000 + 1,
                run_id=run_id,
                prompt_id=seed["prompt_id"],
                platform_code="qwen",
                business_at=when,
                stat_date=when.date(),
                matched_citation_count=1,
                projection_version=1,
                source_fact_schema_version=1,
            )
        )
        db.commit()


def _total_citation_count(context) -> int:
    """作品引用章节的引用总次数（works 明细 citation_count 求和）。"""
    section = context["work_citation_tracking"]
    return sum(
        int(item.get("citation_count") or 0) for item in (section.get("works") or [])
    )


def test_regenerated_child_work_citations_stay_frozen(
    session_factory, monkeypatch, report_storage
):
    """周期内新增带引用事件的 Run：再生报告的作品引用章节不混入新 Run 数据。"""
    import app.geo_monitoring.reports.competitive_periodic_context as ctx_module
    import app.geo_monitoring.reports.competitive_periodic_work_citations as wc_module
    import app.geo_monitoring.reports.storage as storage_module

    seed, gen1_id, dispatched = _seed_and_reports(session_factory)
    work_id = _insert_work(session_factory, seed)
    _insert_citation_event(session_factory, seed, seed["current_run_ids"][0], work_id)
    # 投影读路径未配置时使用实时 complete 等价范围（保证 baseline 可统计）
    monkeypatch.setattr(wc_module, "_projection_read_enabled", lambda: False)

    with session_factory() as db:
        live_before = build_competitive_periodic_context(
            db, seed["project_id"], "weekly", seed["current_start"], seed["period_end"]
        )
    baseline = _total_citation_count(live_before)
    assert baseline > 0  # 冻结 Run 的引用事实存在

    gen2_id = _make_regenerated_child(session_factory, seed, gen1_id, dispatched)
    # 追加新 Run 并为其插入引用事件（实时路径会纳入）
    new_run_id = append_competitive_periodic_run(session_factory, seed, target_rank=5)
    _insert_citation_event(session_factory, seed, new_run_id, work_id)

    with session_factory() as db:
        live_after = build_competitive_periodic_context(
            db, seed["project_id"], "weekly", seed["current_start"], seed["period_end"]
        )
    assert _total_citation_count(live_after) > baseline  # 实时路径确实纳入了新事件

    # 冻结渲染：禁用实时引用范围解析 + 实时快照构建，Worker 仍须成功
    monkeypatch.setattr(
        wc_module, "resolve_citation_query_scope",
        lambda *a, **k: (_ for _ in ()).throw(
            AssertionError("冻结路径不得解析实时引用范围")
        ),
    )
    monkeypatch.setattr(
        ctx_module, "build_competitive_scope_snapshot",
        lambda *a, **k: (_ for _ in ()).throw(
            AssertionError("冻结路径不得调用实时快照构建")
        ),
    )
    real_build = storage_module.build_competitive_periodic_context
    captured = {}

    def _wrapped(db, project_id, report_type, period_start, period_end, **kwargs):
        context = real_build(
            db,
            project_id,
            report_type,
            period_start,
            period_end,
            options=kwargs.get("options"),
            frozen_scope_snapshot=kwargs.get("frozen_scope_snapshot"),
        )
        captured["context"] = context
        return context

    monkeypatch.setattr(storage_module, "build_competitive_periodic_context", _wrapped)
    monkeypatch.setattr(
        storage_module, "render_competitive_periodic_pdf", lambda html, context: b"fake-pdf-bytes"
    )
    fake = _FakeOSS()
    with session_factory() as db:
        out = process_report_generation(db, gen2_id, oss_client=fake, storage=report_storage)
    assert out.status == "completed"
    assert _total_citation_count(captured["context"]) == baseline
    # 样例与总览统计同样来自冻结 Run
    section = captured["context"]["work_citation_tracking"]
    for sample in section.get("samples") or []:
        assert sample.get("query_scope") == "complete"
    assert section.get("query_scope", {}).get("is_complete") is True


def test_frozen_citation_samples_platforms_stay_frozen(
    session_factory, monkeypatch
):
    """旧 Run 与新 Run 使用不同平台：冻结样例 platform_names 只含旧 Run 平台。"""
    from datetime import timedelta

    import app.geo_monitoring.reports.competitive_periodic_work_citations as wc_module
    from app.geo_monitoring.models import WorkCitationEvent

    seed, gen1_id, dispatched = _seed_and_reports(session_factory)
    work_id = _insert_work(session_factory, seed)
    # 旧 Run 引用事件平台：qwen（通义千问）
    _insert_citation_event(session_factory, seed, seed["current_run_ids"][0], work_id)
    # 新 Run 使用不同平台 deepseek，并插入引用事件
    new_run_id = append_competitive_periodic_run(
        session_factory, seed, platform_codes=("deepseek",), target_rank=5
    )
    with session_factory() as db:
        when = seed["current_start"] + timedelta(days=3)
        db.add(
            WorkCitationEvent(
                project_id=seed["project_id"],
                work_id=work_id,
                observation_id=new_run_id * 1000 + 2,
                run_id=new_run_id,
                prompt_id=seed["prompt_id"],
                platform_code="deepseek",
                business_at=when,
                stat_date=when.date(),
                matched_citation_count=1,
                projection_version=1,
                source_fact_schema_version=1,
            )
        )
        db.commit()
    # 投影读路径未配置时使用实时 complete 等价范围（保证实时样例可对比）
    monkeypatch.setattr(wc_module, "_projection_read_enabled", lambda: False)

    with session_factory() as db:
        frozen = build_work_citation_section(
            db,
            seed["project_id"],
            seed["current_start"],
            seed["period_end"],
            run_ids=tuple(seed["current_run_ids"]),
        )
        live = build_work_citation_section(
            db, seed["project_id"], seed["current_start"], seed["period_end"]
        )
    live_names = {
        name
        for sample in live["samples"]
        for name in sample["insight_facts"].get("platform_names", [])
    }
    assert "DeepSeek" in live_names  # 实时路径确实纳入了新 Run 平台
    frozen_names = {
        name
        for sample in frozen["samples"]
        for name in sample["insight_facts"].get("platform_names", [])
    }
    assert frozen_names == {"通义千问"}  # 冻结样例只含旧 Run 平台
    assert "DeepSeek" not in frozen["samples"][0]["insight"]
