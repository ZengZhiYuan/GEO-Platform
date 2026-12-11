"""周期报告强制再生：fresh 范围冻结与连续版本分配测试。

覆盖：默认请求幂等不变、force 每次受理都新建下一代（无论最新版本为 pending /
generating / failed / completed / 已软删除）、跨格式（历史 PDF → 新 HTML）版本序号
连续与 ASCII ``(N)`` 后缀、新版本不复制父报告冻结快照与 LLM 审计、请求受理后新增
Run 不进入已排队报告、唯一键冲突重试分配连续版本、no_data 与来源损坏的安全失败。
"""

from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from app.core.exceptions import BusinessException
from app.core.timezone import to_store
from app.geo_monitoring.reports.competitive_periodic_context import (
    build_competitive_periodic_context,
)
from app.geo_monitoring.reports.competitive_periodic_scope import (
    is_fresh_scope_snapshot,
)
from app.geo_monitoring.reports.competitive_periodic_work_citations import (
    build_work_citation_section,
)
from app.geo_monitoring.reports.oss_client import OSSUnrecoverableError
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
    HISTORY_PROMPT_SPECS,
    append_competitive_periodic_run,
    build_v2_scope_snapshot,
    seed_competitive_periodic_project,
    seed_history_cited_works,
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


def _attach_history_snapshot(db, report: GeoReport) -> None:
    """为「合格可再生来源」写入与报告身份一致的 2.6 冻结快照与规范 JSON hash。

    与真实首次正式生成同源（同一 builder + canonical_json_hash），因此既满足
    强制再生的新前置条件，也不让既有再生测试退化为非法来源用例。
    """
    from app.geo_monitoring.reports.competitive_periodic_work_citation_history import (
        build_work_citation_history_snapshot,
    )
    from app.geo_monitoring.reports.report_source_optimization import (
        canonical_json_hash,
    )

    payload = build_work_citation_history_snapshot(
        db, report.project_id, report.period_end, "Asia/Shanghai"
    )
    report.report_work_citation_history_snapshot = payload
    report.report_work_citation_history_hash = canonical_json_hash(payload)


def _seed_and_reports(session_factory):
    """建项目并完成首次生成（gen1 completed 历史 PDF，含 v2 快照、2.6 快照与 LLM 审计）。"""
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
        # 历史产物保持 PDF：新 HTML 版本必须与历史 PDF 共享同一版本链（序号跨格式连续）
        gen1.format = "pdf"
        gen1.file_name = "目标品牌 2026 年第 33 周品牌竞争分析报告.pdf"
        # 模拟已上传：文件元数据与完整 v2 冻结快照、2.6 历史引用快照、LLM 审计随行落库
        gen1.file_size = 12
        gen1.checksum = "abc123"
        gen1.data_scope_snapshot = build_v2_scope_snapshot(seed)
        for field, value in _LLM_AUDIT.items():
            setattr(gen1, field, value)
        _attach_history_snapshot(db, gen1)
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
    # 无历史版本：二期新报告按模板首选格式生成 HTML，第 1 版无数字后缀
    assert result.report.format == "html"
    assert result.report.file_name == "目标品牌 2026 年第 33 周品牌竞争分析报告.html"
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


_LATEST_STATES = ("pending", "generating", "failed", "completed", "deleted")


@pytest.mark.parametrize("latest_state", _LATEST_STATES)
def test_force_creates_new_generation_for_every_latest_state(
    session_factory, latest_state
):
    """最新版本无论 pending/generating/failed/completed/软删除，force 都新建下一代。

    强制重生成不接受“合并进行中版本”或“软删除屏障”：每次成功受理都按请求重新
    取数并创建 max(generation_no)+1，旧版本状态不被改写。
    """
    seed, gen1_id, dispatched = _seed_and_reports(session_factory)
    with session_factory() as db:
        gen2 = _trigger_force(db, seed, dispatched).report
        assert gen2 is not None
        assert gen2.generation_no == 2
        gen2_id = gen2.id
        if latest_state == "deleted":
            gen2.is_deleted = True
        else:
            gen2.status = latest_state
            if latest_state == "failed":
                gen2.error_message = "渲染失败"
        db.commit()
    with session_factory() as db:
        result3 = _trigger_force(db, seed, dispatched)
    assert result3.action == "regenerated"  # 绝不返回 reused/deleted/generating
    assert result3.report is not None
    assert result3.report.id != gen2_id
    assert result3.report.generation_no == 3
    assert result3.report.supersedes_report_id == gen2_id
    assert result3.source_report_id == gen2_id
    assert result3.report.status == "pending"
    # 每个报告只投递一次（不重复投递 Worker）
    assert dispatched == [gen1_id, gen2_id, result3.report.id]
    with session_factory() as db:
        rows = _reports_for(db, seed["project_id"])
        assert [r.generation_no for r in rows] == [1, 2, 3]
        gen2_row = db.get(GeoReport, gen2_id)
        assert gen2_row.is_deleted is (latest_state == "deleted")
        if latest_state != "deleted":
            assert gen2_row.status == latest_state


def test_force_suffix_and_format_switch_share_one_version_chain(session_factory):
    """历史 PDF 与新的 HTML 版本共享同一序号链：第 2/3 版为 ASCII ``(N).html``。

    ``format`` 不再是版本分组维度，文件名序号取同逻辑键最大 generation_no + 1；
    历史 PDF 不重命名、不改格式。
    """
    seed, gen1_id, _dispatched = _seed_and_reports(session_factory)
    with session_factory() as db:
        gen2 = _trigger_force(db, seed).report
        assert gen2 is not None
        assert gen2.format == "html"
        assert gen2.file_name == "目标品牌 2026 年第 33 周品牌竞争分析报告(2).html"
        gen3 = _trigger_force(db, seed).report
        assert gen3 is not None
        assert gen3.format == "html"
        assert gen3.file_name == "目标品牌 2026 年第 33 周品牌竞争分析报告(3).html"
        gen1 = db.get(GeoReport, gen1_id)
        assert gen1.format == "pdf"
        assert gen1.file_name == "目标品牌 2026 年第 33 周品牌竞争分析报告.pdf"
    with session_factory() as db:
        rows = _reports_for(db, seed["project_id"])
        assert [(r.generation_no, r.format) for r in rows] == [
            (1, "pdf"),
            (2, "html"),
            (3, "html"),
        ]


def test_force_ignores_legacy_or_invalid_source_snapshots(session_factory):
    """来源快照 v1 / 缺字段 / 元数据不一致都不再阻止 force：每次都新建 fresh 版本。

    设计 §1：新强制重生成取消“来源快照必须合格”的 40923 前置条件；新版本不复制
    任何来源冻结范围，来源快照是否合格与本次请求无关。
    """
    seed_for_snapshot = seed_competitive_periodic_project(
        session_factory, report_type="weekly"
    )
    base = build_v2_scope_snapshot(seed_for_snapshot)
    cases: list[dict] = [
        {**base, "scope_schema_version": 1},
        {**base, "current": {"run_ids": "not-a-list", "data_completeness": "complete"}},
        {**base, "period_end": "2026-08-18T00:00:00+08:00"},
        {**base, "previous": None},
        {**base, "current": None},
    ]
    for snapshot in cases:
        # 每个用例使用独立项目：force 每次都新建版本，避免用例间相互干扰
        seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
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
            gen1_id = gen1.id
            result = trigger_periodic_report_for_project(
                db,
                seed["project_id"],
                _request(force_regenerate=True),
                dispatch_report=lambda report_id: dispatched.append(report_id),
            )
        assert result.action == "regenerated", snapshot
        assert result.source_report_id == gen1_id, snapshot
        assert result.report is not None
        assert result.report.generation_no == 2, snapshot
        # 新版本使用本次请求重新解析的 v4 快照，不使用也不修改来源快照
        assert result.report.data_scope_snapshot["scope_schema_version"] == 4, snapshot
        assert result.report.data_scope_snapshot["scope_materialized"] is True, snapshot
        with session_factory() as db:
            rows = _reports_for(db, seed["project_id"])
            assert [r.generation_no for r in rows] == [1, 2]
            assert rows[0].data_scope_snapshot == snapshot  # 来源行保持不变


def test_force_rejects_non_v2_template(session_factory):
    """completed structured 周报保持既有行为：40923，不建行（一期不改写）。"""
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


def test_force_without_any_history_returns_created(session_factory):
    """无任何历史版本时 force 仍是首版创建语义：action=created、无前驱、无数字后缀。

    设计 §2.2：响应保持 ``action=regenerated``（首版无历史时仍沿用 ``created``），
    ``source_report_id`` 等于直接前驱 ID（无前驱时为 null）。
    """
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    dispatched: list[int] = []
    with session_factory() as db:
        result = trigger_periodic_report_for_project(
            db,
            seed["project_id"],
            _request(force_regenerate=True),
            dispatch_report=dispatched.append,
        )
    assert result.action == "created"
    assert result.source_report_id is None
    assert result.report is not None
    assert result.report.generation_no == 1
    assert result.report.supersedes_report_id is None
    assert result.report.status == "pending"
    assert result.report.format == "html"
    # 第 1 版文件名无 ``(N)`` 后缀，与默认建档命名完全一致
    assert result.report.file_name == "目标品牌 2026 年第 33 周品牌竞争分析报告.html"
    assert "(" not in result.report.file_name
    assert dispatched == [result.report.id]
    with session_factory() as db:
        rows = _reports_for(db, seed["project_id"])
        assert [r.generation_no for r in rows] == [1]


def test_force_deleted_latest_is_not_a_barrier(session_factory):
    """最新同逻辑版本已软删除：force 仍新建下一代，不复活旧行；默认请求仍尊重屏障。"""
    seed, gen1_id, dispatched = _seed_and_reports(session_factory)
    with session_factory() as db:
        gen1 = db.get(GeoReport, gen1_id)
        gen1.is_deleted = True
        db.commit()
        result = _trigger_force(db, seed, dispatched)
    assert result.action == "regenerated"
    assert result.report is not None
    assert result.report.generation_no == 2
    assert result.report.supersedes_report_id == gen1_id
    with session_factory() as db:
        rows = _reports_for(db, seed["project_id"])
        assert [r.generation_no for r in rows] == [1, 2]
        assert rows[0].is_deleted is True  # 旧行保持软删除
        # 普通（非 force）请求仍尊重软删除屏障：最新版本自身已软删除 → deleted，不新建
        gen2 = db.get(GeoReport, result.report.id)
        gen2.is_deleted = True
        db.commit()
        again = trigger_periodic_report_for_project(
            db, seed["project_id"], _request(), dispatch_report=lambda _id: None
        )
        assert again.action == "deleted"
        assert again.report is None
        assert again.source_report_id is None
    with session_factory() as db:
        # 软删除屏障不创建任何新行，也不复活旧行
        rows = _reports_for(db, seed["project_id"])
        assert [r.generation_no for r in rows] == [1, 2]
        assert all(r.is_deleted for r in rows)


def test_fresh_generation_does_not_copy_parent_audit_fields(session_factory):
    """新版本按请求重新取数，且不复制父报告冻结快照、2.6 快照与全部 LLM 审计字段。"""
    seed, gen1_id, dispatched = _seed_and_reports(session_factory)
    # force 之前周期内新增合格 Run：新版本必须纳入（重新取数）
    new_run_id = append_competitive_periodic_run(session_factory, seed, target_rank=5)
    with session_factory() as db:
        parent = db.get(GeoReport, gen1_id)
        parent_scope = deepcopy(parent.data_scope_snapshot)
        result = _trigger_force(db, seed, dispatched)
        child = result.report
        assert child is not None
        assert result.action == "regenerated"
        assert result.source_report_id == gen1_id
        assert child.supersedes_report_id == gen1_id
        snapshot = child.data_scope_snapshot
        assert snapshot["scope_schema_version"] == 4
        assert snapshot["scope_origin"] == "fresh_period_request"
        assert snapshot["scope_materialized"] is True
        assert snapshot["template_code"] == COMPETITIVE_PERIODIC_V2
        assert snapshot["report_type"] == "weekly"
        assert new_run_id in snapshot["current"]["run_ids"]
        assert new_run_id not in parent_scope["current"]["run_ids"]
        assert set(snapshot["current"]["run_ids"]) != set(
            parent_scope["current"]["run_ids"]
        )
        assert snapshot["previous"]["run_ids"]
        assert snapshot["trend_filter_scope"]["platforms"]
        # 不复制父报告字段：作品引用历史快照 / hash 与全部 report_llm_*
        assert child.report_work_citation_history_snapshot is None
        assert child.report_work_citation_history_hash is None
        for field in _LLM_AUDIT:
            assert getattr(child, field) is None, field
        assert child.data_completeness == snapshot["data_completeness"]
        assert child.oss_id is None and child.file_size is None
        # 父报告完全不变
        parent_now = db.get(GeoReport, gen1_id)
        assert parent_now.data_scope_snapshot == parent_scope
        assert parent_now.report_llm_result_json == _LLM_AUDIT["report_llm_result_json"]
        assert parent_now.report_work_citation_history_snapshot is not None
        assert parent_now.status == "completed"
        assert parent_now.generation_no == 1


def test_queued_fresh_scope_ignores_runs_added_after_acceptance(session_factory):
    """受理后新增的 Run 不进入已排队报告；再次 force 才会创建包含它的新版本。

    ``enqueue=false`` 仍创建独立 pending 行但不投递 Worker（任务重试与“用户再次强制
    生成”语义分离：前者用本行冻结范围，后者重新取数并新建版本）。
    """
    seed, gen1_id, dispatched = _seed_and_reports(session_factory)
    with session_factory() as db:
        queued = trigger_periodic_report_for_project(
            db,
            seed["project_id"],
            _request(force_regenerate=True, enqueue=False),
            dispatch_report=dispatched.append,
        )
        assert queued.report is not None
        queued_id = queued.report.id
        assert queued.report.status == "pending"
        frozen_current = list(queued.report.data_scope_snapshot["current"]["run_ids"])
    assert queued_id not in dispatched  # enqueue=false 不投递 Worker

    new_run_id = append_competitive_periodic_run(session_factory, seed, target_rank=5)
    with session_factory() as db:
        row = db.get(GeoReport, queued_id)
        assert row.data_scope_snapshot["current"]["run_ids"] == frozen_current
        assert new_run_id not in frozen_current
        # 再次 force：重新取数并新建下一代版本，才包含新增 Run
        again = _trigger_force(db, seed)
        assert again.action == "regenerated"
        assert again.report is not None
        assert again.report.generation_no == 3
        assert new_run_id in again.report.data_scope_snapshot["current"]["run_ids"]
        assert row.data_scope_snapshot["current"]["run_ids"] == frozen_current


def test_fresh_generation_freezes_request_prompt_selection(session_factory):
    """请求勾选的 prompt_ids 与订阅封面在受理时冻结进 v4 快照，Worker 不再重读。"""
    from app.geo_monitoring.models import GeoReportTemplateSubscription

    seed, gen1_id, dispatched = _seed_and_reports(session_factory)
    with session_factory() as db:
        db.add(
            GeoReportTemplateSubscription(
                project_id=seed["project_id"],
                template_code=COMPETITIVE_PERIODIC_V2,
                report_type="weekly",
                location_label="杭州",
                display_title="冻结标题",
                display_subtitle="冻结副标题",
            )
        )
        db.commit()
        result = trigger_periodic_report_for_project(
            db,
            seed["project_id"],
            _request(force_regenerate=True, prompt_ids=(seed["prompt_id"],)),
            dispatch_report=dispatched.append,
        )
    child = result.report
    assert child is not None
    snapshot = child.data_scope_snapshot
    assert snapshot["prompt_ids"] == [seed["prompt_id"]]
    assert snapshot["subscription"] == {
        "location_label": "杭州",
        "display_title": "冻结标题",
        "display_subtitle": "冻结副标题",
    }


def test_concurrent_force_requests_allocate_distinct_consecutive_generations(
    session_factory, monkeypatch
):
    """并发 force：唯一键冲突后重新读取最大版本并再次插入，两行序号连续且不同。

    SQLite 测试库不支持目标行锁（``FOR UPDATE`` 被忽略），因此并发窗口由“本请求
    受理时读取到旧版本”模拟：本请求分配到的 gen2 已被并发请求占用 → 数据库唯一键
    抛出真实 ``IntegrityError`` → 只重试版本分配与插入，绝不返回 ``reused``、绝不
    与并发行合并，也绝不把唯一键错误泄漏给调用方。

    同时锁定“范围只在受理时冻结一次”的契约（设计 §4：并发冲突只重试版本分配与
    插入）：``_fresh_scope_snapshot`` 必须恰好执行一次，重试不得重新取数。
    """
    import app.geo_monitoring.reports.periodic_service as svc

    seed, gen1_id, dispatched = _seed_and_reports(session_factory)
    # 并发请求先提交 gen2
    with session_factory() as db:
        first = _trigger_force(db, seed, dispatched)
        gen2_id = first.report.id
        assert first.report.generation_no == 2

    real_allocate = svc.allocate_periodic_generation
    real_fresh_scope = svc._fresh_scope_snapshot
    calls = {"n": 0}
    scope_calls = {"n": 0}

    def _stale_allocate(
        db, *, project_id, report_type, period_start, period_end, template_code
    ):
        calls["n"] += 1
        if calls["n"] == 1:
            # 受理时读到的最新版本仍是 gen1 → 分配 gen2（与并发请求撞号）
            return 2, gen1_id
        return real_allocate(
            db,
            project_id=project_id,
            report_type=report_type,
            period_start=period_start,
            period_end=period_end,
            template_code=template_code,
        )

    def _counting_fresh_scope(db, project_id, request):
        # 计数包装：并发冲突重试不得再次解析/冻结请求范围
        scope_calls["n"] += 1
        return real_fresh_scope(db, project_id, request)

    monkeypatch.setattr(svc, "allocate_periodic_generation", _stale_allocate)
    monkeypatch.setattr(svc, "_fresh_scope_snapshot", _counting_fresh_scope)
    with session_factory() as db:
        second = _trigger_force(db, seed, dispatched)
    monkeypatch.setattr(svc, "allocate_periodic_generation", real_allocate)
    monkeypatch.setattr(svc, "_fresh_scope_snapshot", real_fresh_scope)

    assert scope_calls["n"] == 1  # 一次受理只冻结一次范围，重试不重新取数
    assert calls["n"] >= 2  # 冲突后确实重新读取最大版本
    assert second.action == "regenerated"  # 绝不返回 reused
    assert second.report is not None
    assert second.report.id != gen2_id
    assert second.report.generation_no == 3
    assert second.report.supersedes_report_id == gen2_id
    assert second.source_report_id == gen2_id
    # 每个报告只投递一次（不重复触发 Worker）
    assert sorted(dispatched) == sorted([gen1_id, gen2_id, second.report.id])
    assert len(set(dispatched)) == 3
    with session_factory() as db:
        rows = _reports_for(db, seed["project_id"])
        assert [r.generation_no for r in rows] == [1, 2, 3]


def test_unexpected_integrity_error_is_not_swallowed(session_factory, monkeypatch):
    """非周期版本唯一键的完整性错误必须原样上抛，绝不伪装成并发重试或成功。"""
    from sqlalchemy.exc import IntegrityError

    import app.geo_monitoring.reports.periodic_service as svc

    seed, gen1_id, _dispatched = _seed_and_reports(session_factory)
    real_create = svc._create_fresh_generation

    def _create_invalid(db, project_id, request, source, snapshot, *, generation_no):
        report = real_create(
            db, project_id, request, source, snapshot, generation_no=generation_no
        )
        report.generation_no = 0  # 违反 ck_geo_report_generation_no
        return report

    monkeypatch.setattr(svc, "_create_fresh_generation", _create_invalid)
    with session_factory() as db:
        with pytest.raises(IntegrityError):
            _trigger_force(db, seed)


def test_two_force_requests_in_sequence_never_merge_or_reuse(session_factory):
    """两次各自提交的 force 请求：版本连续、行互不相同，各自只投递自己的 ID。"""
    seed, gen1_id, dispatched = _seed_and_reports(session_factory)
    with session_factory() as db:
        first = _trigger_force(db, seed, dispatched)
    with session_factory() as db:
        second = _trigger_force(db, seed, dispatched)
    assert first.action == second.action == "regenerated"
    assert {first.report.id, second.report.id} == set(dispatched[1:])
    assert first.report.generation_no == 2
    assert second.report.generation_no == 3
    assert second.report.supersedes_report_id == first.report.id
    assert second.source_report_id == first.report.id
    with session_factory() as db:
        rows = _reports_for(db, seed["project_id"])
        assert [r.generation_no for r in rows] == [1, 2, 3]
        assert len({r.id for r in rows}) == 3


def test_allocation_locks_project_row_and_reads_max_generation(
    session_factory, monkeypatch
):
    """版本分配复用共享项目行锁读取 max(generation_no)，且该锁语句为 FOR UPDATE。

    锁复用 Monitor Setup / Run 创建使用的 ``lock_project_configuration``（不另建
    平行实现）；此处记录实际下发的锁语句并用 PostgreSQL 方言验证 ``FOR UPDATE``。
    """
    import app.geo_monitoring.reports.periodic_service as svc
    from sqlalchemy.dialects import postgresql

    seed, gen1_id, _dispatched = _seed_and_reports(session_factory)

    locked: list[int] = []
    real_lock = svc.lock_project_configuration

    def _spy_lock(db, project_id):
        locked.append(project_id)
        return real_lock(db, project_id)

    class _RecordingSession:
        """转发到真实 Session，并记录 execute 收到的语句（用于断言行锁语句）。"""

        def __init__(self, real):
            self._real = real
            self.statements: list = []

        def execute(self, statement, *args, **kwargs):
            self.statements.append(statement)
            return self._real.execute(statement, *args, **kwargs)

        def __getattr__(self, name):
            return getattr(self._real, name)

    monkeypatch.setattr(svc, "lock_project_configuration", _spy_lock)
    with session_factory() as db:
        recorder = _RecordingSession(db)
        next_no, latest_id = svc.allocate_periodic_generation(
            recorder,
            project_id=seed["project_id"],
            report_type="weekly",
            period_start=WEEK_START,
            period_end=WEEK_END,
            template_code=COMPETITIVE_PERIODIC_V2,
        )
        statements = list(recorder.statements)
        assert (next_no, latest_id) == (2, gen1_id)
    assert locked == [seed["project_id"]]  # 分配窗口确实取了共享项目行锁
    lock_statements = [s for s in statements if "geo_monitor_project" in str(s)]
    assert lock_statements, "版本分配必须先锁定项目行"
    assert "FOR UPDATE" in str(
        lock_statements[0].compile(dialect=postgresql.dialect())
    )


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


def test_versioned_file_name_uses_ascii_suffix_within_length_budget():
    """第 1 版无后缀，第 N 版为 ASCII ``(N)`` 且始终不超过数据库字段上限。"""
    from app.geo_monitoring.reports.periodic_service import (
        PERIODIC_FILE_NAME_MAX_LEN,
        periodic_file_name,
        versioned_file_name,
    )

    brand = "长" * 255
    base = periodic_file_name(
        "weekly",
        WEEK_START,
        WEEK_END,
        brand_name=brand,
        template_code=COMPETITIVE_PERIODIC_V2,
        fmt="html",
    )
    assert base.endswith(".html")
    assert len(base) <= PERIODIC_FILE_NAME_MAX_LEN
    stem = base[: -len(".html")]
    # 第 1 版：不追加任何数字后缀
    assert versioned_file_name(stem, 1, ".html") == base
    for generation_no in (2, 10):
        name = versioned_file_name(stem, generation_no, ".html")
        assert len(name) <= PERIODIC_FILE_NAME_MAX_LEN
        assert name.endswith(f"({generation_no}).html")
        assert "（第" not in name  # 新版本不再使用全角“（第 N 版）”后缀
    # 不同代文件名互不相同，且都保留 .html 扩展名
    assert versioned_file_name(stem, 2, ".html") != versioned_file_name(
        stem, 10, ".html"
    )
    # 历史 PDF 扩展名同样受长度预算约束
    pdf = versioned_file_name("品" * 255, 3, ".pdf")
    assert len(pdf) <= PERIODIC_FILE_NAME_MAX_LEN
    assert pdf.endswith("(3).pdf")


# ---------- Worker 离线渲染与 LLM 复用（Task 4） ----------


class _FakeOSS:
    """极简 OSS 假客户端：记录上传/确认，可注入上传失败并保留已上传对象。

    ``on_upload`` 在上传前执行（用于探测上传那一刻的数据库状态）；
    ``objects`` 保存已上传产物（``download`` 模拟按 oss_id 取回旧版本对象）。
    """

    def __init__(self, *, fail_uploads: int = 0, on_upload=None):
        self.uploads = []
        self.confirms = []
        self.objects: dict[str, tuple[str, bytes, str]] = {}
        self._fail_left = fail_uploads
        self._on_upload = on_upload

    def upload(self, *, file_name, content, content_type):
        if self._on_upload is not None:
            self._on_upload()
        if self._fail_left > 0:
            self._fail_left -= 1
            raise OSSUnrecoverableError("upload failed")
        self.uploads.append((file_name, content, content_type))
        oss_id = f"OSS-{len(self.uploads)}"
        self.objects[oss_id] = (file_name, content, content_type)
        return oss_id

    def confirm(self, *, biz_id, oss_id):
        self.confirms.append((biz_id, oss_id))

    def download(self, oss_id: str) -> bytes:
        return self.objects[oss_id][1]


def _forbid_pdf_render(*_args, **_kwargs):
    """新建 HTML 版本不得调用 Chromium PDF 渲染器。"""
    raise AssertionError("新建 HTML 版本不得调用 Chromium PDF 渲染器")


def _forbid_report_llm_client(*_args, **_kwargs):
    """重试验证：本行已有持久化 LLM 结果时不得再创建报告 LLM 客户端。"""
    raise AssertionError("已有持久化结果的版本不得重新创建报告 LLM 客户端")


def _make_regenerated_child(session_factory, seed, gen1_id, dispatched):
    """创建 gen2（fresh v4 快照，pending，不复制父报告事实）并返回其 ID。"""
    with session_factory() as db:
        result = trigger_periodic_report_for_project(
            db,
            seed["project_id"],
            _request(force_regenerate=True),
            dispatch_report=lambda report_id: dispatched.append(report_id),
        )
        assert result.report is not None
        return result.report.id


def test_fresh_generation_renders_from_its_own_frozen_scope(
    session_factory, monkeypatch, report_storage
):
    """Worker 处理 force 新版本：只用本行冻结 Run、不触发实时快照构建、不覆盖冻结快照。"""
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
    # 新版本按报告行格式产出 UTF-8 HTML：绝不调用 Chromium PDF 渲染器
    monkeypatch.setattr(
        storage_module, "render_competitive_periodic_pdf", _forbid_pdf_render
    )
    fake = _FakeOSS()
    with session_factory() as db:
        out = process_report_generation(db, gen2_id, oss_client=fake, storage=report_storage)

    assert out.status == "completed"
    assert out.oss_id is not None
    assert out.format == "html"
    assert len(fake.uploads) == 1 and len(fake.confirms) == 1
    file_name, content, content_type = fake.uploads[0]
    assert file_name == out.file_name and file_name.endswith(".html")
    assert content_type == "text/html; charset=utf-8"
    assert content.lstrip().startswith(b"<!DOCTYPE html>")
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
        # Worker 不得用 context 重建的 data_scope 覆盖本行冻结快照：
        # 冻结 Run 集合仍是受理时解析的本行 v4 范围（追加的新 Run 不在其中）
        assert gen2.data_scope_snapshot["scope_schema_version"] == 4
        assert gen2.data_scope_snapshot["scope_materialized"] is True
        assert gen2.data_scope_snapshot["current"]["run_ids"] == list(
            seed["current_run_ids"]
        )
        assert gen2.data_scope_snapshot["previous"]["run_ids"] == list(
            seed["previous_run_ids"]
        )
        assert gen2.data_scope_snapshot["brand_comparison_scope"]["fingerprint"]
        assert gen2.data_completeness == gen2.data_scope_snapshot["data_completeness"]


def test_fresh_generation_does_not_inherit_parent_llm_result(
    session_factory, monkeypatch, report_storage
):
    """新版本不继承父报告 LLM 审计：自建本行事实包（无候选信源时结果保持为空）。"""
    import app.geo_monitoring.reports.storage as storage_module
    from app.geo_monitoring.reports.report_source_optimization import (
        REPORT_SOURCE_OPTIMIZATION_SCHEMA_VERSION,
        canonical_json_hash,
    )

    seed, gen1_id, dispatched = _seed_and_reports(session_factory)
    gen2_id = _make_regenerated_child(session_factory, seed, gen1_id, dispatched)
    with session_factory() as db:
        parent = db.get(GeoReport, gen1_id)
        parent_audit = {
            "report_llm_input_snapshot": deepcopy(parent.report_llm_input_snapshot),
            "report_llm_result_json": deepcopy(parent.report_llm_result_json),
            "report_llm_model": parent.report_llm_model,
        }
        assert parent_audit["report_llm_result_json"] is not None
        gen2 = db.get(GeoReport, gen2_id)
        assert gen2.report_llm_input_snapshot is None
        assert gen2.report_llm_result_json is None
        assert gen2.report_llm_model is None
        assert gen2.report_llm_generated_at is None

    # 无候选信源：不得调用第 3 章模型；自动运营归纳仍独立执行。
    _forbid_report_llm(monkeypatch)
    monkeypatch.setattr(
        storage_module, "render_competitive_periodic_pdf", _forbid_pdf_render
    )
    fake = _FakeOSS()
    with session_factory() as db:
        out = process_report_generation(db, gen2_id, oss_client=fake, storage=report_storage)
    assert out.status == "completed"
    # 本行自建事实包（与父报告复制的审计内容不同），无候选信源时不生成自身结果
    assert out.report_llm_input_snapshot is not None
    assert out.report_llm_input_snapshot != parent_audit["report_llm_input_snapshot"]
    assert out.report_llm_input_hash == canonical_json_hash(
        out.report_llm_input_snapshot
    )
    assert out.report_llm_schema_version == REPORT_SOURCE_OPTIMIZATION_SCHEMA_VERSION
    assert (out.report_llm_input_snapshot or {}).get("source_candidates") == []
    assert out.report_llm_result_json is None
    assert out.report_llm_model is None
    # 父报告审计逐项不变
    with session_factory() as db:
        parent_after = db.get(GeoReport, gen1_id)
        assert (
            parent_after.report_llm_input_snapshot
            == parent_audit["report_llm_input_snapshot"]
        )
        assert (
            parent_after.report_llm_result_json == parent_audit["report_llm_result_json"]
        )
        assert parent_after.report_llm_model == parent_audit["report_llm_model"]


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
    """周期内新增带引用事件的 Run：fresh 新版本的作品引用章节不混入新 Run 数据。"""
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

    # 有候选信源的新版本自行生成第 3 章结果：注入 Fake LLM（不访问网络）
    _stub_report_llm(monkeypatch)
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
    """旧 Run 与新 Run 使用不同平台：冻结样例引用平台只含旧 Run 平台。"""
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
        for name in sample["citing_platforms"]
    }
    assert "DeepSeek" in live_names  # 实时路径确实纳入了新 Run 平台
    frozen_names = {
        name
        for sample in frozen["samples"]
        for name in sample["citing_platforms"]
    }
    assert frozen_names == {"通义千问"}  # 冻结样例只含旧 Run 平台
    assert "DeepSeek" not in frozen_names


# ---------- 2.6 历史引用快照：首次冻结、失败重试复用与快照完整性 ----------


def _seed_weekly_with_history(session_factory, *, count: int = 2):
    """周报项目 + ``count`` 篇入库后被引用的作品（作品发布在当前周期之外）。"""
    seed = seed_competitive_periodic_project(
        session_factory, report_type="weekly", prompt_specs=HISTORY_PROMPT_SPECS
    )
    work_ids = seed_history_cited_works(session_factory, seed, count=count)
    return seed, work_ids


def _create_pending_weekly_report(session_factory, project_id: int) -> int:
    with session_factory() as db:
        result = trigger_periodic_report_for_project(
            db, project_id, _request(), dispatch_report=lambda report_id: None
        )
        assert result.report is not None
        return result.report.id


def _insert_citation_after_frozen_window(session_factory, seed, work_id: int) -> None:
    """为同一作品补一条周期右边界之后的引用事件（不得进入 2.6 冻结快照）。"""
    from app.geo_monitoring.models import WorkCitationEvent

    when = WEEK_END + timedelta(days=1)
    with session_factory() as db:
        db.add(
            WorkCitationEvent(
                project_id=seed["project_id"],
                work_id=work_id,
                observation_id=work_id * 10000 + 9,
                run_id=seed["current_run_ids"][0],
                prompt_id=seed["prompt_ids"][0],
                platform_code="qwen",
                business_at=when,
                stat_date=when.date(),
                matched_citation_count=1,
                projection_version=1,
                source_fact_schema_version=1,
            )
        )
        db.commit()


def _forbid_report_llm(monkeypatch) -> None:
    """只允许新增自动运营归纳，禁止 2.6/无候选信源触发第 3 章 LLM。"""
    import app.geo_monitoring.reports.storage as storage_module
    from app.geo_monitoring.agents.llm import AgentLLMResult

    class OperationsOnlyLLM:
        async def aclose(self):
            pass

        async def generate_structured(self, request):
            assert request.template_key in {"weekly_operations_work", "weekly_operations_changes", "weekly_operations_actions"}, (
                "2.6 与无候选场景不得调用第 3 章 LLM"
            )
            return AgentLLMResult(
                parsed=request.output_schema(), model="fake-operations-model",
                prompt_version="1.0.0", input_metadata={},
                prompt_tokens=None, completion_tokens=None, raw_text="",
            )

    monkeypatch.setattr(storage_module, "_resolve_report_llm_client", OperationsOnlyLLM)


def _stub_report_llm(monkeypatch):
    """有候选信源的新生成版本必须生成自身第 3 章结果：注入 Fake LLM（不访问网络）。"""
    import app.geo_monitoring.reports.storage as storage_module
    from tests.geo_monitoring.reports.test_competitive_periodic_api import (
        _FakeReportLLM,
    )

    fake = _FakeReportLLM()
    monkeypatch.setattr(storage_module, "_resolve_report_llm_client", fake)
    return fake


def test_work_citation_history_snapshot_frozen_on_first_render_and_reused_on_retry(
    session_factory, monkeypatch, report_storage
):
    """首次生成在外部渲染/上传前冻结 2.6；模拟上传失败后修改作品与补事件，重试仍用原快照。"""
    import app.geo_monitoring.reports.storage as storage_module
    from app.geo_monitoring.models import WorkCitationEvent
    from app.geo_monitoring.reports.report_source_optimization import (
        canonical_json_hash,
    )

    seed, work_ids = _seed_weekly_with_history(session_factory, count=2)
    report_id = _create_pending_weekly_report(session_factory, seed["project_id"])
    _forbid_report_llm(monkeypatch)

    def _probe_snapshot_committed():
        # 用独立会话探测：外部调用（上传）时快照必须已经提交（短事务先于渲染/上传）
        with session_factory() as probe:
            row = probe.get(GeoReport, report_id)
            assert row.report_work_citation_history_snapshot is not None
            assert row.report_work_citation_history_hash

    # 首次生成按报告行格式（二期新建报告为 html）渲染，用首次上传失败模拟外部失败
    fake = _FakeOSS(fail_uploads=1, on_upload=_probe_snapshot_committed)
    with session_factory() as db:
        out = process_report_generation(
            db, report_id, oss_client=fake, storage=report_storage
        )
    assert out.status == "failed"
    assert out.oss_id is None
    assert fake.uploads == []

    with session_factory() as db:
        report = db.get(GeoReport, report_id)
        first_snapshot = deepcopy(report.report_work_citation_history_snapshot)
        assert first_snapshot is not None
        assert report.report_work_citation_history_hash == canonical_json_hash(
            first_snapshot
        )
        assert first_snapshot["schema_version"] == "2.0"
        assert first_snapshot["project_id"] == seed["project_id"]
        assert first_snapshot["section"]["historically_cited_work_count"] == 2
        # 内部快照不进入对外 data_scope_snapshot，也不进入报告 LLM 事实包
        assert "report_work_citation_history_snapshot" not in (
            report.data_scope_snapshot or {}
        )
        assert "work_citation_history" not in (report.data_scope_snapshot or {})
        assert "report_work_citation_history_snapshot" not in (
            report.report_llm_input_snapshot or {}
        )
        assert "work_citation_history" not in (report.report_llm_input_snapshot or {})

    # 软删除第一篇作品，并为第二篇补一条周期内引用事件（实时重建会产生不同 2.6）
    from app.geo_monitoring.models import TrackedWork

    with session_factory() as db:
        db.get(TrackedWork, work_ids[0]).is_deleted = True
        extra_at = datetime(2026, 8, 15, 1, 0, 0, tzinfo=timezone.utc)
        db.add(
            WorkCitationEvent(
                project_id=seed["project_id"],
                work_id=work_ids[1],
                observation_id=999999,
                run_id=seed["current_run_ids"][0],
                prompt_id=seed["prompt_ids"][0],
                platform_code="qwen",
                business_at=extra_at,
                stat_date=extra_at.date(),
                matched_citation_count=1,
                projection_version=1,
                source_fact_schema_version=1,
            )
        )
        db.commit()

    captured: dict = {}
    real_build = storage_module.build_competitive_periodic_context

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
    with session_factory() as db:
        out = process_report_generation(
            db, report_id, oss_client=fake, storage=report_storage
        )
    assert out.status == "completed"
    assert out.format == "html"
    assert fake.uploads and fake.uploads[0][2] == "text/html; charset=utf-8"
    # 重试输出与首次冻结完全一致：软删除与补算事件不改变 2.6
    assert captured["context"]["work_citation_history"] == first_snapshot["section"]
    with session_factory() as db:
        report = db.get(GeoReport, report_id)
        assert report.report_work_citation_history_snapshot == first_snapshot
        assert report.report_work_citation_history_hash == canonical_json_hash(
            first_snapshot
        )


def test_work_citation_history_snapshot_retry_rejects_tampered_snapshot(
    session_factory, monkeypatch, report_storage
):
    """已保存快照损坏或 hash 不匹配：40923，绝不重算实时历史事实。"""
    import app.geo_monitoring.reports.storage as storage_module
    from app.geo_monitoring.reports.competitive_periodic_work_citation_history import (
        build_work_citation_history_snapshot,
    )

    seed, _work_ids = _seed_weekly_with_history(session_factory, count=1)
    report_id = _create_pending_weekly_report(session_factory, seed["project_id"])
    _forbid_report_llm(monkeypatch)

    with session_factory() as db:
        report = db.get(GeoReport, report_id)
        report.report_work_citation_history_snapshot = (
            build_work_citation_history_snapshot(
                db, seed["project_id"], report.period_end, "Asia/Shanghai"
            )
        )
        report.report_work_citation_history_hash = "b" * 64  # 与快照不符
        db.commit()

    monkeypatch.setattr(
        storage_module,
        "build_work_citation_history_snapshot",
        lambda *a, **k: (_ for _ in ()).throw(
            AssertionError("快照损坏时不得重算实时历史事实")
        ),
    )
    fake = _FakeOSS()
    with session_factory() as db:
        out = process_report_generation(
            db, report_id, oss_client=fake, storage=report_storage
        )
    assert out.status == "failed"
    assert out.oss_id is None
    assert fake.uploads == []

    with session_factory() as db:
        report = db.get(GeoReport, report_id)
        _set_broken = {"schema_version": "9.9", "section": {}}
        report.report_work_citation_history_snapshot = _set_broken
        report.report_work_citation_history_hash = "c" * 64
        db.commit()
    with session_factory() as db:
        out = process_report_generation(
            db, report_id, oss_client=fake, storage=report_storage
        )
    assert out.status == "failed"
    assert fake.uploads == []


# ---------- 2.6 强制再生：来源校验、fresh 重建与实时查询隔离 ----------


def _trigger_force(db, seed, dispatched: list[int] | None = None):
    return trigger_periodic_report_for_project(
        db,
        seed["project_id"],
        _request(force_regenerate=True),
        dispatch_report=(
            dispatched.append if dispatched is not None else (lambda report_id: None)
        ),
    )


def test_fresh_generation_does_not_copy_work_citation_history_snapshot(
    session_factory,
):
    """新版本不复制来源的 2.6 快照与 hash：由本行首次生成时自行冻结。"""
    seed, gen1_id, _dispatched = _seed_and_reports(session_factory)
    with session_factory() as db:
        source = db.get(GeoReport, gen1_id)
        assert source.report_work_citation_history_snapshot is not None
        source_snapshot = deepcopy(source.report_work_citation_history_snapshot)
        source_hash = source.report_work_citation_history_hash
        result = _trigger_force(db, seed)
        child = result.report
        assert child is not None
        assert child.report_work_citation_history_snapshot is None
        assert child.report_work_citation_history_hash is None
        # 来源快照与 hash 保持不变（新版本不复制、不清空来源事实）
        assert source.report_work_citation_history_snapshot == source_snapshot
        assert source.report_work_citation_history_hash == source_hash


def test_force_ignores_source_missing_work_citation_history_snapshot(
    session_factory,
):
    """legacy 来源无 2.6 快照不再阻止 force：新版本按请求取数并另行冻结自身快照。"""
    seed, gen1_id, _dispatched = _seed_and_reports(session_factory)
    with session_factory() as db:
        source = db.get(GeoReport, gen1_id)
        source.report_work_citation_history_snapshot = None
        source.report_work_citation_history_hash = None
        db.commit()
        result = _trigger_force(db, seed)
        child = result.report
        assert child is not None
        assert child.generation_no == 2
        assert child.report_work_citation_history_snapshot is None
    with session_factory() as db:
        assert len(_reports_for(db, seed["project_id"])) == 2  # 新建版本，来源行保留


def test_force_ignores_source_mismatched_work_citation_history_snapshot(
    session_factory,
):
    """来源 2.6 快照 hash / 身份不符也不再阻止 force：新版本另行冻结自身事实。

    设计 §1：force 只按请求范围取数；来源快照是否合格与本次请求无关，既不复制
    来源数据，也不把来源的 URL / 问题正文带入新版本或错误信息。
    """
    from app.geo_monitoring.reports.report_source_optimization import (
        canonical_json_hash,
    )

    leak_url = "https://secret.example/leak"
    leak_question = "完整历史问题-不得泄露"

    def _payload(source, project_id=None, period_end=None):
        snapshot = {
            "schema_version": "1.0",
            "project_id": project_id or source.project_id,
            "period_end": (period_end or source.period_end).isoformat(),
            "captured_at": "2026-08-20T02:00:00Z",
            "section": {
                "status": {
                    "status": "complete",
                    "reason_code": "complete",
                    "reason": "历史引用数据已计算",
                },
                "as_of": "2026-08-17 00:00:00",
                "active_tracked_work_count": 1,
                "historically_cited_work_count": 1,
                "works": [
                    {
                        "work_id": 1,
                        "work_title": "历史文章",
                        "tracking_started_at": "2026-08-01T00:00:00Z",
                        "publish_platform": "示例来源",
                        "published_at": "2026-07-01 10:00:00",
                        "url": leak_url,
                        "citing_platforms": ["通义千问"],
                        "question_count": 1,
                        "questions": [leak_question],
                        "citation_count": 2,
                        "last_cited_at": "2026-08-13 09:00:00",
                    }
                ],
            },
        }
        return snapshot

    # payload 身份取自来源报告行本身（与真实 builder 同源），只篡改被测的那一项
    cases = [
        # hash 不匹配：内容合法但 hash 不符
        ("hash_mismatch", lambda source: (_payload(source), "b" * 64)),
        # project_id 不一致：hash 按该 payload 正确计算，只有身份不符
        (
            "project_id_mismatch",
            lambda source: (
                (p := _payload(source, project_id=source.project_id + 999)),
                canonical_json_hash(p),
            ),
        ),
        # period_end 不一致：hash 正确，只有周期边界不符
        (
            "period_end_mismatch",
            lambda source: (
                (p := _payload(source, period_end=source.period_end + timedelta(days=7))),
                canonical_json_hash(p),
            ),
        ),
    ]

    for reason, build_case in cases:
        seed, gen1_id, _dispatched = _seed_and_reports(session_factory)
        with session_factory() as db:
            source = db.get(GeoReport, gen1_id)
            payload, hash_value = build_case(source)
            source.report_work_citation_history_snapshot = payload
            source.report_work_citation_history_hash = hash_value
            db.commit()
            result = _trigger_force(db, seed)
            child = result.report
            assert result.action == "regenerated", reason
            assert child is not None
            assert child.generation_no == 2, reason
            # 新版本不复制来源快照，也不把来源正文带入自身冻结范围
            assert child.report_work_citation_history_snapshot is None, reason
            assert child.report_work_citation_history_hash is None, reason
            serialized = f"{child.data_scope_snapshot}"
            assert leak_url not in serialized, reason
            assert leak_question not in serialized, reason
        with session_factory() as db:
            assert len(_reports_for(db, seed["project_id"])) == 2, reason


def test_fresh_generation_builds_and_freezes_its_own_work_citation_history(
    session_factory, monkeypatch, report_storage
):
    """新版本首次生成时自行构建并冻结 2.6 快照；来源改写不影响本行，重试复用本行快照。"""
    import app.geo_monitoring.reports.storage as storage_module

    seed, gen1_id, dispatched = _seed_and_reports(session_factory)
    # 本行冻结窗口内被引用的作品 + 一条窗口之后的引用事件（不得进入 2.6）
    work_ids = seed_history_cited_works(session_factory, seed, count=1)
    _insert_citation_after_frozen_window(session_factory, seed, work_ids[0])
    with session_factory() as db:
        gen2_id = _trigger_force(db, seed).report.id
    # 来源快照在库内被改写：新版本必须自行构建，而不是沿用来源内容
    with session_factory() as db:
        source = db.get(GeoReport, gen1_id)
        source.report_work_citation_history_snapshot["section"][
            "historically_cited_work_count"
        ] = 987
        source.report_work_citation_history_snapshot["section"]["works"] = []
        db.commit()

    built: list[tuple[int, object]] = []
    real_builder = storage_module.build_work_citation_history_snapshot

    def _spy_builder(db, project_id, period_end, timezone_name):
        payload = real_builder(db, project_id, period_end, timezone_name)
        built.append((project_id, period_end))
        return payload

    monkeypatch.setattr(
        storage_module, "build_work_citation_history_snapshot", _spy_builder
    )
    captured: dict = {}
    real_build = storage_module.build_competitive_periodic_context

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
        storage_module,
        "render_competitive_periodic_pdf",
        lambda html, context: b"fake-pdf-bytes",
    )
    fake = _FakeOSS()
    with session_factory() as db:
        out = process_report_generation(
            db, gen2_id, oss_client=fake, storage=report_storage
        )
    assert out.status == "completed"
    # 本行缺失 2.6 快照时自行构建（不接受 supersedes 非空即 40923 的旧语义）
    assert [project_id for project_id, _period_end in built] == [seed["project_id"]]
    with session_factory() as db:
        child = db.get(GeoReport, gen2_id)
        frozen_section = deepcopy(child.report_work_citation_history_snapshot["section"])
        frozen_hash = child.report_work_citation_history_hash
        assert frozen_section is not None
        # 聚合窗口锚定本行自身冻结范围（不是实时范围解析）
        assert is_fresh_scope_snapshot(child.data_scope_snapshot)
        assert to_store(built[0][1]) == to_store(child.period_end)
        # 窗口内 1 篇作品（2 次引用）；窗口之后的引用事件不计入冻结快照
        assert frozen_section["historically_cited_work_count"] == 1
        assert frozen_section["works"][0]["citation_count"] == 2
    # 本行自建快照与来源（已被改写）不同
    assert frozen_section["historically_cited_work_count"] != 987
    assert captured["context"]["work_citation_history"] == frozen_section

    # 重试：不再构建实时历史事实，只读本行已冻结快照
    monkeypatch.setattr(
        storage_module,
        "build_work_citation_history_snapshot",
        lambda *a, **k: (_ for _ in ()).throw(
            AssertionError("重试不得重新构建实时历史引用事实")
        ),
    )
    with session_factory() as db:
        child = db.get(GeoReport, gen2_id)
        child.status = "failed"
        db.commit()
    with session_factory() as db:
        out2 = process_report_generation(
            db, gen2_id, oss_client=fake, storage=report_storage
        )
    assert out2.status == "completed"
    assert captured["context"]["work_citation_history"] == frozen_section
    with session_factory() as db:
        child = db.get(GeoReport, gen2_id)
        assert child.report_work_citation_history_snapshot["section"] == frozen_section
        assert child.report_work_citation_history_hash == frozen_hash


def test_legacy_child_missing_work_citation_history_snapshot_fails_40923(
    session_factory, monkeypatch, report_storage
):
    """legacy replay（v2/v3 继承行）缺少必需 2.6 快照：维持既有 40923 安全失败。

    断言必须锁定「走的是既有 40923 冻结快照保护」这一事实：仅断言 ``status == failed``
    无法区分「保护生效」与「实时重建被尝试（并被测试哨兵打断）」。因此这里同时断言
    （1）Worker 落库的 error_message 就是该保护的文案，
    （2）直接在冻结入口捕获 BusinessException 且 code == 40923。
    删除 legacy 保护（``_is_legacy_replay`` 恒为 False）时两处都会变成实时重建哨兵的
    AssertionError，本用例随之失败。
    """
    import app.geo_monitoring.reports.storage as storage_module
    from app.geo_monitoring.reports.competitive_periodic_work_citation_history import (
        WORK_CITATION_HISTORY_UNAVAILABLE_MESSAGE,
    )
    from app.geo_monitoring.services.observation_scope import (
        FROZEN_SCOPE_UNAVAILABLE_CODE,
    )

    seed, gen1_id, dispatched = _seed_and_reports(session_factory)
    with session_factory() as db:
        # legacy 继承行：supersedes 非空且携带历史 v2 冻结快照（非 fresh v4）
        legacy = GeoReport(
            project_id=seed["project_id"],
            run_id=None,
            status="pending",
            format="pdf",
            file_name="legacy-child.pdf",
            report_type="weekly",
            template_code=COMPETITIVE_PERIODIC_V2,
            period_start=WEEK_START,
            period_end=WEEK_END,
            generation_no=2,
            supersedes_report_id=gen1_id,
            data_scope_snapshot=build_v2_scope_snapshot(seed),
        )
        db.add(legacy)
        db.commit()
        legacy_id = legacy.id
    _live_rebuild_attempted: list[int] = []

    def _forbid_live_rebuild(*_args, **_kwargs):
        _live_rebuild_attempted.append(1)
        raise AssertionError("legacy 缺失快照时不得构建实时历史引用事实")

    monkeypatch.setattr(
        storage_module, "build_work_citation_history_snapshot", _forbid_live_rebuild
    )
    fake = _FakeOSS()
    with session_factory() as db:
        out = process_report_generation(
            db, legacy_id, oss_client=fake, storage=report_storage
        )
    assert out.status == "failed"
    assert out.oss_id is None
    assert fake.uploads == []
    # 失败原因必须是既有 40923 保护的文案，而不是「尝试实时重建」被哨兵打断
    assert not _live_rebuild_attempted, "legacy 缺失快照时不得尝试实时重建"
    assert out.error_message == WORK_CITATION_HISTORY_UNAVAILABLE_MESSAGE
    # 冻结入口本身抛出的就是既有 40923 领域错误（code / 文案单点维护）
    with session_factory() as db:
        row = db.get(GeoReport, legacy_id)
        with pytest.raises(BusinessException) as exc_info:
            storage_module._ensure_report_work_citation_history_snapshot(db, row)
    assert exc_info.value.code == FROZEN_SCOPE_UNAVAILABLE_CODE
    assert exc_info.value.message == WORK_CITATION_HISTORY_UNAVAILABLE_MESSAGE
    # 安全错误：details 只含本行报告 ID、字段路径与稳定 reason，不含 Run ID / 快照正文
    assert set(exc_info.value.data) == {"report_id", "fields", "reason"}
    assert exc_info.value.data["report_id"] == legacy_id
    assert exc_info.value.data["fields"] == ["report_work_citation_history_snapshot"]
    assert exc_info.value.data["reason"] == "missing"
    # Worker 落库的错误信息同样只有该保护的文案（无 Run ID、无快照正文）
    assert str(seed["current_run_ids"][0]) not in (out.error_message or "")


# ---------- Worker 分流：fresh 自身 LLM 事实、稳定重试与失败隔离 ----------

_OLD_PDF_BYTES = b"%PDF-1.4 completed previous artifact"
_OLD_PDF_NAME = "目标品牌 2026 年第 33 周品牌竞争分析报告.pdf"


def _mark_parent_version_uploaded(session_factory, gen1_id: int) -> _FakeOSS:
    """把 gen1 标记为「已完成且已上传」的旧版本，并返回预置该对象的假 OSS。"""
    with session_factory() as db:
        gen1 = db.get(GeoReport, gen1_id)
        gen1.status = "completed"
        gen1.format = "pdf"
        gen1.file_name = _OLD_PDF_NAME
        gen1.oss_id = "OSS-OLD"
        gen1.file_size = len(_OLD_PDF_BYTES)
        gen1.checksum = hashlib.sha256(_OLD_PDF_BYTES).hexdigest()
        db.commit()
    fake = _FakeOSS()
    fake.objects["OSS-OLD"] = (_OLD_PDF_NAME, _OLD_PDF_BYTES, "application/pdf")
    return fake


def _assert_old_version_untouched(db, gen1_id: int) -> None:
    """旧完成版本的行标识与产物元数据逐项不变（可按 oss_id 继续下载）。"""
    gen1 = db.get(GeoReport, gen1_id)
    assert gen1.status == "completed"
    assert gen1.format == "pdf"
    assert gen1.file_name == _OLD_PDF_NAME
    assert gen1.oss_id == "OSS-OLD"
    assert gen1.file_size == len(_OLD_PDF_BYTES)
    assert gen1.checksum == hashlib.sha256(_OLD_PDF_BYTES).hexdigest()
    assert gen1.error_message is None


def _add_published_work_candidates(session_factory, seed) -> None:
    """为本行冻结 Run 增加已发布作品与引用事件（产生可分析候选信源）。"""
    from tests.geo_monitoring.reports.test_competitive_periodic_api import (
        _seed_v2_works_with_events,
    )

    _seed_v2_works_with_events(
        session_factory, seed["project_id"], run_id=seed["current_run_ids"][0]
    )


def test_fresh_generation_generates_own_llm_result_and_reuses_on_retry(
    session_factory, monkeypatch, report_storage
):
    """fresh v4 自行生成并持久化第 3 章结果；重试只复用自身结果，不读父报告、不再调用 LLM。"""
    import app.geo_monitoring.reports.storage as storage_module
    from app.geo_monitoring.reports.report_source_optimization import (
        canonical_json_hash,
    )
    from tests.geo_monitoring.reports.test_competitive_periodic_api import (
        _FakeReportLLM,
    )

    seed, gen1_id, dispatched = _seed_and_reports(session_factory)
    # 父报告持有独立的 LLM 审计：新版本既不得复制也不得当作自身结果
    with session_factory() as db:
        parent = db.get(GeoReport, gen1_id)
        parent.report_llm_result_json = {"overall_analysis": "父报告结论"}
        parent.report_llm_model = "parent-model"
        db.commit()
    _add_published_work_candidates(session_factory, seed)
    gen2_id = _make_regenerated_child(session_factory, seed, gen1_id, dispatched)

    fake_llm = _FakeReportLLM()
    monkeypatch.setattr(storage_module, "_resolve_report_llm_client", fake_llm)
    monkeypatch.setattr(
        storage_module, "render_competitive_periodic_pdf", _forbid_pdf_render
    )

    # 首次：本行 LLM 结果已持久化，但上传失败 → 仅本行 failed
    with session_factory() as db:
        first = process_report_generation(
            db, gen2_id, oss_client=_FakeOSS(fail_uploads=1), storage=report_storage
        )
    assert first.status == "failed"
    assert first.oss_id is None
    llm_calls = fake_llm.call_count
    assert llm_calls >= 2  # 规划 + 至少一个候选问题
    first_result = deepcopy(first.report_llm_result_json)
    assert first_result and first_result["status"] == "complete"
    assert first.report_llm_model == "fake-report-model"
    assert first.report_llm_input_snapshot["source_candidates"]
    input_hash = first.report_llm_input_hash
    assert input_hash == canonical_json_hash(first.report_llm_input_snapshot)

    # 重试：本行已有完整结果 → 不创建 LLM 客户端、不再调用，直接复用
    monkeypatch.setattr(
        storage_module, "_resolve_report_llm_client", _forbid_report_llm_client
    )
    retry = _FakeOSS()
    with session_factory() as db:
        out = process_report_generation(
            db, gen2_id, oss_client=retry, storage=report_storage
        )
    assert out.status == "completed"
    assert fake_llm.call_count == llm_calls
    assert out.report_llm_result_json == first_result
    assert out.report_llm_input_hash == input_hash
    assert out.report_llm_model == "fake-report-model"
    # 上传产物为 UTF-8 HTML，且不含父报告结论
    assert retry.uploads[0][2] == "text/html; charset=utf-8"
    assert "父报告结论" not in retry.uploads[0][1].decode("utf-8")
    with session_factory() as db:
        parent_after = db.get(GeoReport, gen1_id)
        assert parent_after.report_llm_result_json == {"overall_analysis": "父报告结论"}
        assert parent_after.report_llm_model == "parent-model"


def test_fresh_retry_ignores_runs_prompts_and_answers_added_between_attempts(
    session_factory, monkeypatch, report_storage
):
    """首次失败后新增 Run / Prompt / 回答：重试仍消费同一冻结 Run 集与同一趋势数据。

    边界（已确认、当前不作为断言）：冻结粒度是 **Run 集合 + 筛选维度**（设计 §4
    「只用本行冻结 Run 和筛选维度重建」）。本用例新增的「回答」属于**新增 Run**，因此
    必然被冻结范围排除。若把回答追加到**已在冻结集合内**的 Run，指标层按
    ``Observation.run_id IN (frozen run_ids)`` 取数且没有受理时刻谓词，重试会看到该
    回答并改变分母——schema v4 未定义受理时刻字段，修它属于 schema 扩展，因此这里
    只记录不编码为断言。
    """
    import app.geo_monitoring.reports.storage as storage_module
    from app.geo_monitoring.models import Prompt

    seed, gen1_id, dispatched = _seed_and_reports(session_factory)
    gen2_id = _make_regenerated_child(session_factory, seed, gen1_id, dispatched)
    _forbid_report_llm(monkeypatch)  # 无候选信源：不创建报告 LLM 客户端
    monkeypatch.setattr(
        storage_module, "render_competitive_periodic_pdf", _forbid_pdf_render
    )

    contexts: list[dict] = []
    real_build = storage_module.build_competitive_periodic_context

    def _capture(db, project_id, report_type, period_start, period_end, **kwargs):
        context = real_build(
            db,
            project_id,
            report_type,
            period_start,
            period_end,
            options=kwargs.get("options"),
            frozen_scope_snapshot=kwargs.get("frozen_scope_snapshot"),
        )
        contexts.append(context)
        return context

    monkeypatch.setattr(storage_module, "build_competitive_periodic_context", _capture)

    with session_factory() as db:
        first = process_report_generation(
            db, gen2_id, oss_client=_FakeOSS(fail_uploads=1), storage=report_storage
        )
    assert first.status == "failed" and first.oss_id is None
    first_context = contexts[0]

    # 首次尝试之后：新增 Run（含回答）、新增 Prompt 与答案
    later_run_id = append_competitive_periodic_run(session_factory, seed, target_rank=6)
    with session_factory() as db:
        later_prompt = Prompt(
            prompt_set_id=seed["prompt_set_id"],
            prompt_code="p-later",
            prompt_text="首次尝试之后新增的问题",
            prompt_type="brand_recommendation",
            enabled=True,
            sort_order=99,
        )
        db.add(later_prompt)
        db.commit()
        later_prompt_id = later_prompt.id

    with session_factory() as db:
        out = process_report_generation(
            db, gen2_id, oss_client=_FakeOSS(), storage=report_storage
        )
    assert out.status == "completed"
    assert len(contexts) == 2
    retry_context = contexts[1]
    # 冻结事实逐项不变：双周期范围、趋势数据、2.6 与第 3 章
    for key in (
        "data_scope",
        "trend_series",
        "trend_interactive",
        "work_citation_history",
        "platform_snapshots",
        "competitor_board",
        "source_optimization",
    ):
        assert retry_context[key] == first_context[key], key
    # 新增 Run / Prompt / 回答都不进入本行冻结事实
    assert later_run_id not in retry_context["data_scope"]["current"]["run_ids"]
    assert later_run_id not in retry_context["data_scope"]["previous"]["run_ids"]
    assert later_prompt_id not in (retry_context["data_scope"].get("prompt_ids") or [])
    assert "首次尝试之后新增的问题" not in json.dumps(
        retry_context, ensure_ascii=False
    )
    with session_factory() as db:
        child = db.get(GeoReport, gen2_id)
        assert child.data_scope_snapshot["current"]["run_ids"] == list(
            seed["current_run_ids"]
        )
        assert child.data_scope_snapshot["previous"]["run_ids"] == list(
            seed["previous_run_ids"]
        )
        assert later_prompt_id not in (child.data_scope_snapshot.get("prompt_ids") or [])


def test_fresh_llm_failure_marks_only_new_version_failed(
    session_factory, monkeypatch, report_storage
):
    """报告 LLM 失败：只把新版本置 failed，不渲染不上传；旧完成版本仍可下载。"""
    import app.geo_monitoring.reports.storage as storage_module
    from tests.geo_monitoring.reports.test_competitive_periodic_api import (
        _FakeReportLLM,
    )

    seed, gen1_id, dispatched = _seed_and_reports(session_factory)
    _add_published_work_candidates(session_factory, seed)
    gen2_id = _make_regenerated_child(session_factory, seed, gen1_id, dispatched)
    fake = _mark_parent_version_uploaded(session_factory, gen1_id)

    fake_llm = _FakeReportLLM(raises=RuntimeError("llm unavailable"))
    monkeypatch.setattr(storage_module, "_resolve_report_llm_client", fake_llm)
    monkeypatch.setattr(
        storage_module, "render_competitive_periodic_pdf", _forbid_pdf_render
    )

    with session_factory() as db:
        out = process_report_generation(
            db, gen2_id, oss_client=fake, storage=report_storage
        )
    assert out.status == "failed"
    assert out.oss_id is None
    assert out.error_message and "llm unavailable" in out.error_message
    # LLM 失败不渲染、不上传任何对象
    assert fake.uploads == [] and fake.confirms == []
    with session_factory() as db:
        _assert_old_version_untouched(db, gen1_id)
        # 旧版本产物对象仍可按 oss_id 下载，且与落库 checksum 一致
        assert fake.download("OSS-OLD") == _OLD_PDF_BYTES
        assert hashlib.sha256(fake.download("OSS-OLD")).hexdigest() == (
            db.get(GeoReport, gen1_id).checksum
        )


def test_legacy_replay_reuses_copied_llm_result_without_llm_call(
    session_factory, monkeypatch, report_storage
):
    """legacy replay（v2 继承行）继续复用来源复制的 LLM 审计：不调用 LLM、不重建事实包。

    复制的来源结果刻意保持**未完成**（``status=in_progress`` 的 v2 检查点）且携带候选
    信源：如果 legacy 分支被删除，``_ensure_competitive_report_llm_result`` 不会在
    「schema 1.0 / status complete」处提前返回，而是继续创建 LLM 客户端（本用例注入的
    哨兵会立即报错）并进入重试/重算路径。也就是说本用例锁定的正是「因为本行是 legacy
    replay 才复用复制结果」，而不是「结果恰好完整所以短路」。
    """
    import app.geo_monitoring.reports.storage as storage_module

    seed, gen1_id, _dispatched = _seed_and_reports(session_factory)
    with session_factory() as db:
        source = db.get(GeoReport, gen1_id)
        copied_input = {
            "schema_version": "2.0",
            "report": {"report_id": gen1_id},
            "source_candidates": [
                {
                    "source_key": "travel.example",
                    "source_name": "travel.example",
                    "source_type": "ota_travel",
                    "citation_count": 3,
                }
            ],
        }
        copied_result = {
            "schema_version": "2.0",
            "status": "in_progress",
            "overall_analysis": "父报告进行中的总体判断",
            "issue_plan": [{"source_key": "travel.example", "priority": "P0"}],
            "issues": [],
        }
        legacy = GeoReport(
            project_id=seed["project_id"],
            run_id=None,
            status="pending",
            format="pdf",
            file_name="legacy-child.pdf",
            report_type="weekly",
            template_code=COMPETITIVE_PERIODIC_V2,
            period_start=WEEK_START,
            period_end=WEEK_END,
            generation_no=2,
            supersedes_report_id=gen1_id,
            data_scope_snapshot=build_v2_scope_snapshot(seed),
            report_work_citation_history_snapshot=deepcopy(
                source.report_work_citation_history_snapshot
            ),
            report_work_citation_history_hash=source.report_work_citation_history_hash,
            report_llm_input_snapshot=deepcopy(copied_input),
            report_llm_input_hash="legacy-input-hash",
            report_llm_schema_version="2.0",
            report_llm_result_json=deepcopy(copied_result),
            report_llm_model="parent-model",
        )
        db.add(legacy)
        db.commit()
        legacy_id = legacy.id
        copied_audit = {
            "report_llm_input_snapshot": deepcopy(legacy.report_llm_input_snapshot),
            "report_llm_input_hash": legacy.report_llm_input_hash,
            "report_llm_schema_version": legacy.report_llm_schema_version,
            "report_llm_result_json": deepcopy(legacy.report_llm_result_json),
            "report_llm_model": legacy.report_llm_model,
        }
        # 复制结果未完成且带候选信源：删除 legacy 分支时必然继续调用 LLM
        assert copied_audit["report_llm_result_json"]["status"] == "in_progress"
        assert copied_audit["report_llm_input_snapshot"]["source_candidates"]

    monkeypatch.setattr(
        storage_module, "_resolve_report_llm_client", _forbid_report_llm_client
    )
    monkeypatch.setattr(
        storage_module,
        "render_competitive_periodic_pdf",
        lambda html, context: b"%PDF-legacy",
    )
    fake = _FakeOSS()
    with session_factory() as db:
        out = process_report_generation(
            db, legacy_id, oss_client=fake, storage=report_storage
        )

    assert out.status == "completed"
    assert out.format == "pdf"
    assert len(fake.uploads) == 1
    file_name, content, content_type = fake.uploads[0]
    assert file_name == "legacy-child.pdf"
    assert content == b"%PDF-legacy"
    assert content_type == "application/pdf"
    # 复制的 LLM 审计原样保留：既不重新调用 LLM，也不改写成自身结果
    assert out.report_llm_input_snapshot == copied_audit["report_llm_input_snapshot"]
    assert out.report_llm_input_hash == copied_audit["report_llm_input_hash"]
    assert out.report_llm_schema_version == copied_audit["report_llm_schema_version"]
    assert out.report_llm_result_json == copied_audit["report_llm_result_json"]
    assert out.report_llm_model == copied_audit["report_llm_model"]
    assert out.report_llm_model == copied_audit["report_llm_model"]
