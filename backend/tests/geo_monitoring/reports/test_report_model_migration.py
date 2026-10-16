"""geo_report 新增字段、约束与默认值测试。"""

from __future__ import annotations

from datetime import datetime

import pytest
from sqlalchemy.exc import IntegrityError

from app.geo_monitoring.reports.storage import GeoReport


def test_geo_report_has_period_and_oss_fields(db):
    report = GeoReport(
        project_id=1,
        run_id=None,  # 周期报告 run_id 可空
        status="pending",
        format="pdf",
        file_name="report-weekly.pdf",
        relative_storage_path=None,  # OSS-only 无本地路径
        report_type="weekly",
        period_start=datetime(2026, 7, 20, 0, 0, 0),
        period_end=datetime(2026, 7, 27, 0, 0, 0),
    )
    db.add(report)
    db.commit()
    db.refresh(report)
    assert report.report_type == "weekly"
    assert report.run_id is None
    assert report.relative_storage_path is None
    assert report.oss_id is None
    assert report.period_start == datetime(2026, 7, 20, 0, 0, 0)
    assert report.period_end == datetime(2026, 7, 27, 0, 0, 0)


def test_single_run_report_type_default(db):
    report = GeoReport(
        project_id=1,
        run_id=1,
        format="md",
        file_name="r.md",
        relative_storage_path="1/1/1.md",
    )
    db.add(report)
    db.commit()
    db.refresh(report)
    assert report.report_type == "single_run"


def test_periodic_unique_constraint_blocks_duplicate(db):
    bounds = dict(
        period_start=datetime(2026, 7, 20, 0, 0, 0),
        period_end=datetime(2026, 7, 27, 0, 0, 0),
    )
    db.add(
        GeoReport(
            project_id=1,
            run_id=None,
            format="pdf",
            file_name="a.pdf",
            report_type="weekly",
            **bounds,
        )
    )
    db.commit()
    db.add(
        GeoReport(
            project_id=1,
            run_id=None,
            format="pdf",
            file_name="b.pdf",
            report_type="weekly",
            **bounds,
        )
    )
    with pytest.raises(IntegrityError):
        db.commit()


def test_single_run_rows_not_blocked_by_period_unique(db):
    # single_run 周期字段为 NULL，不受周期唯一约束限制，可重复
    db.add(
        GeoReport(
            project_id=1,
            run_id=1,
            format="md",
            file_name="a.md",
            relative_storage_path="1/1/1.md",
        )
    )
    db.add(
        GeoReport(
            project_id=1,
            run_id=2,
            format="md",
            file_name="b.md",
            relative_storage_path="1/2/2.md",
        )
    )
    db.commit()  # 不应抛 IntegrityError


def test_single_run_requires_run_id(db):
    # single_run 必须有 run_id、周期字段为空
    db.add(
        GeoReport(
            project_id=1,
            run_id=None,
            format="md",
            file_name="bad.md",
            report_type="single_run",
        )
    )
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()


def test_periodic_requires_run_id_null_and_period_and_pdf(db):
    bounds = dict(
        period_start=datetime(2026, 7, 20, 0, 0, 0),
        period_end=datetime(2026, 7, 27, 0, 0, 0),
    )
    # 周期报告 + format=md 非法
    db.add(
        GeoReport(
            project_id=1, run_id=None, format="md", file_name="x.md",
            report_type="weekly", **bounds,
        )
    )
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()


def test_periodic_requires_non_null_period(db):
    # 周期报告缺 period 非法
    db.add(
        GeoReport(
            project_id=1, run_id=None, format="pdf", file_name="y.pdf",
            report_type="weekly", period_start=None, period_end=None,
        )
    )
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()


# ---------- 二期模板元数据：template_code / data_scope_snapshot / data_completeness ----------


def test_template_code_defaults_to_structured(db):
    report = GeoReport(
        project_id=1,
        run_id=1,
        format="md",
        file_name="r.md",
        relative_storage_path="1/1/1.md",
    )
    db.add(report)
    db.commit()
    db.refresh(report)
    assert report.template_code == "structured"


def test_template_code_roundtrip_and_snapshot_fields(db):
    report = GeoReport(
        project_id=1,
        run_id=None,
        format="pdf",
        file_name="v2.pdf",
        relative_storage_path=None,
        report_type="weekly",
        period_start=datetime(2026, 8, 10, 0, 0, 0),
        period_end=datetime(2026, 8, 17, 0, 0, 0),
        template_code="competitive_periodic_v2",
        data_scope_snapshot={
            "report_type": "weekly",
            "timezone": "Asia/Shanghai",
            "run_ids": [1, 2],
            "prompt_ids": [3],
            "comparable": False,
        },
        data_completeness="partial",
    )
    db.add(report)
    db.commit()
    db.refresh(report)
    assert report.template_code == "competitive_periodic_v2"
    assert report.data_scope_snapshot["run_ids"] == [1, 2]
    assert report.data_scope_snapshot["timezone"] == "Asia/Shanghai"
    assert report.data_completeness == "partial"


def test_same_period_two_templates_can_coexist(db):
    bounds = dict(
        period_start=datetime(2026, 8, 10, 0, 0, 0),
        period_end=datetime(2026, 8, 17, 0, 0, 0),
    )
    db.add(
        GeoReport(
            project_id=1, run_id=None, format="pdf", file_name="a.pdf",
            report_type="weekly", template_code="structured", **bounds,
        )
    )
    db.add(
        GeoReport(
            project_id=1, run_id=None, format="pdf", file_name="b.pdf",
            report_type="weekly", template_code="competitive_periodic_v2", **bounds,
        )
    )
    db.commit()  # 同项目同周期、不同 template_code 可并存


def test_same_template_duplicate_still_blocked(db):
    bounds = dict(
        period_start=datetime(2026, 8, 10, 0, 0, 0),
        period_end=datetime(2026, 8, 17, 0, 0, 0),
    )
    db.add(
        GeoReport(
            project_id=1, run_id=None, format="pdf", file_name="a.pdf",
            report_type="weekly", template_code="competitive_periodic_v2", **bounds,
        )
    )
    db.commit()
    db.add(
        GeoReport(
            project_id=1, run_id=None, format="pdf", file_name="b.pdf",
            report_type="weekly", template_code="competitive_periodic_v2", **bounds,
        )
    )
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()


# ---------- 报告 LLM 审计列（geo_monitoring_0049） ----------


def test_report_llm_audit_columns_are_registered():
    """GeoReport 必须包含六个报告 LLM 审计列（迁移 0049 契约）。"""
    assert {
        "report_llm_input_snapshot",
        "report_llm_input_hash",
        "report_llm_schema_version",
        "report_llm_result_json",
        "report_llm_model",
        "report_llm_generated_at",
    }.issubset(set(GeoReport.__table__.c.keys()))


# ---------- 版本化唯一键与代际链（geo_monitoring_0051） ----------


def _periodic_report(**overrides) -> GeoReport:
    """同一逻辑周期的基础报告构造：六元组 + 默认 generation_no。"""
    defaults = dict(
        project_id=1,
        run_id=None,
        format="pdf",
        file_name="gen.pdf",
        relative_storage_path=None,
        report_type="weekly",
        period_start=datetime(2026, 8, 10, 0, 0, 0),
        period_end=datetime(2026, 8, 17, 0, 0, 0),
        template_code="competitive_periodic_v2",
    )
    defaults.update(overrides)
    return GeoReport(**defaults)


def test_two_generations_can_coexist_in_same_period(db):
    """相同逻辑身份下 generation_no 1 与 2 可同时写入。"""
    gen1 = _periodic_report(file_name="gen1.pdf")
    db.add(gen1)
    db.commit()
    gen2 = _periodic_report(file_name="gen2.pdf", generation_no=2)
    db.add(gen2)
    db.commit()
    assert gen1.generation_no == 1
    assert gen2.generation_no == 2


def test_same_generation_duplicate_still_blocked(db):
    """六元组 + 相同 generation_no 仍被数据库唯一约束拒绝。"""
    bounds = dict(
        period_start=datetime(2026, 8, 10, 0, 0, 0),
        period_end=datetime(2026, 8, 17, 0, 0, 0),
    )
    db.add(
        GeoReport(
            project_id=1, run_id=None, format="pdf", file_name="a.pdf",
            report_type="weekly", template_code="competitive_periodic_v2",
            generation_no=2, **bounds,
        )
    )
    db.commit()
    db.add(
        GeoReport(
            project_id=1, run_id=None, format="pdf", file_name="b.pdf",
            report_type="weekly", template_code="competitive_periodic_v2",
            generation_no=2, **bounds,
        )
    )
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()


def test_generation_no_below_one_rejected(db):
    """generation_no < 1 违反检查约束。"""
    db.add(_periodic_report(file_name="gen0.pdf", generation_no=0))
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()


def test_supersedes_report_id_links_previous_generation(db):
    """supersedes_report_id 引用同表旧版本，可从 ORM 读取其 ID。"""
    gen1 = _periodic_report(file_name="gen1.pdf")
    db.add(gen1)
    db.commit()
    gen2 = _periodic_report(
        file_name="gen2.pdf", generation_no=2, supersedes_report_id=gen1.id
    )
    db.add(gen2)
    db.commit()
    db.refresh(gen2)
    assert gen2.supersedes_report_id == gen1.id


def test_report_helper_defaults_generation_one(db):
    """既有 _insert_report 默认仍建立 generation_no 1，未改回归不受影响。"""
    from tests.geo_monitoring.reports.conftest import _insert_report

    report = _insert_report(
        db,
        project_id=1,
        run_id=None,
        fmt="pdf",
        report_type="weekly",
        period_start=datetime(2026, 8, 10, 0, 0, 0),
        period_end=datetime(2026, 8, 17, 0, 0, 0),
    )
    assert report.generation_no == 1
    assert report.supersedes_report_id is None


def test_report_llm_audit_columns_roundtrip(db):
    report = GeoReport(
        project_id=1,
        run_id=None,
        status="pending",
        format="pdf",
        file_name="llm-audit.pdf",
        relative_storage_path=None,
        report_type="weekly",
        template_code="competitive_periodic_v2",
        period_start=datetime(2026, 8, 10, 0, 0, 0),
        period_end=datetime(2026, 8, 17, 0, 0, 0),
        report_llm_input_snapshot={
            "schema_version": "1.0",
            "report": {"report_id": 1},
        },
        report_llm_input_hash="a" * 64,
        report_llm_schema_version="1.0",
        report_llm_result_json={"overall_analysis": "结论"},
        report_llm_model="fake-report-model",
        report_llm_generated_at=datetime(2026, 8, 24, 2, 0, 0),
    )
    db.add(report)
    db.commit()
    db.refresh(report)
    assert report.report_llm_input_snapshot["report"]["report_id"] == 1
    assert report.report_llm_input_hash == "a" * 64
    assert report.report_llm_schema_version == "1.0"
    assert report.report_llm_result_json["overall_analysis"] == "结论"
    assert report.report_llm_model == "fake-report-model"
    assert report.report_llm_generated_at is not None


# ---------- 跨格式逻辑版本唯一键与 HTML 周期报告（geo_monitoring_0064） ----------


def test_periodic_format_constraint_allows_v2_html_weekly(db):
    """格式检查约束允许二期 HTML 周报（新生成报告的首选格式）。"""
    report = _periodic_report(format="html", file_name="gen.html")
    db.add(report)
    db.commit()
    db.refresh(report)
    assert report.format == "html"
    assert report.generation_no == 1


def test_same_generation_cannot_be_reused_across_formats(db):
    """同一逻辑周期不能用不同 format 复用同一 generation_no。

    逻辑版本键不含 format：project_id + report_type + period_start +
    period_end + template_code + generation_no。
    """
    db.add(_periodic_report(format="pdf", file_name="gen1.pdf"))
    db.commit()
    db.add(_periodic_report(format="html", file_name="gen1.html"))
    with pytest.raises(IntegrityError) as excinfo:
        db.commit()
    # 必须由版本唯一键拒绝；若报的是格式检查约束，说明 html 行根本插不进去，
    # 本用例就没有覆盖到「format 不再参与版本唯一键」这条契约。
    assert "CHECK constraint failed" not in str(excinfo.value)
    assert "UNIQUE" in str(excinfo.value)
    db.rollback()


def test_generation_numbers_are_continuous_across_formats(db):
    """同一逻辑周期允许 generation_no=1 与 generation_no=2 分别为 PDF、HTML。"""
    gen1 = _periodic_report(format="pdf", file_name="第38周.pdf")
    db.add(gen1)
    db.commit()
    gen2 = _periodic_report(
        format="html",
        file_name="第38周(2).html",
        generation_no=2,
        supersedes_report_id=gen1.id,
    )
    db.add(gen2)
    db.commit()
    db.refresh(gen2)
    assert (gen1.format, gen1.generation_no) == ("pdf", 1)
    assert (gen2.format, gen2.generation_no) == ("html", 2)
    assert gen2.supersedes_report_id == gen1.id
