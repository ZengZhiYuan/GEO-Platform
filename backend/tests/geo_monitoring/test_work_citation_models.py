"""作品引用追踪监测域模型回归测试。"""

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.core.database import Base
from app.geo_monitoring import models as monitoring_models  # noqa: F401
from app.geo_monitoring.models import MonitorRun, TrackedWork
from app.geo_monitoring.observation_models import ObservationCitation
from app.geo_monitoring.schemas import MonitorRunOut, RunDetailRead, RunProgressOut


def test_work_tracking_tables_belong_to_monitoring_metadata():
    assert "geo_tracked_work" in Base.metadata.tables
    assert "geo_tracked_work_url_alias" in Base.metadata.tables


def test_tracked_work_recheck_indexes_match_scheduler_due_scan():
    table = Base.metadata.tables["geo_tracked_work"]
    indexes = {index.name: index for index in table.indexes}

    postgres_index = indexes["ix_geo_tracked_work_recheck"]
    assert str(postgres_index.expressions[0]) == "next_check_at ASC NULLS FIRST"
    assert postgres_index.expressions[1].name == "id"
    assert str(postgres_index.dialect_options["postgresql"]["where"]) == (
        "is_deleted = false"
    )

    sqlite_index = indexes["ix_geo_tracked_work_recheck_sqlite"]
    assert [column.name for column in sqlite_index.expressions] == [
        "next_check_at",
        "id",
    ]
    assert str(sqlite_index.dialect_options["sqlite"]["where"]) == ("is_deleted = 0")


def test_work_and_citation_models_expose_dispatch_and_match_indexes():
    work_table = Base.metadata.tables["geo_tracked_work"]
    assert "link_check_dispatch_token" in work_table.c

    citation_indexes = {
        index.name: index for index in ObservationCitation.__table__.indexes
    }
    assert "ix_geo_observation_citation_match_hash_observation" in citation_indexes

    legacy_index = citation_indexes[
        "ix_geo_observation_citation_legacy_url_observation"
    ]
    assert str(legacy_index.expressions[0]) == "substr(normalized_url, 1, 256)"
    assert legacy_index.expressions[1].name == "observation_id"
    assert "url_match_version IS NULL" in str(
        legacy_index.dialect_options["postgresql"]["where"]
    )


def test_tracked_work_defaults_to_normal_before_any_link_check():
    engine = create_engine("sqlite://")
    TrackedWork.__table__.create(engine)
    work = TrackedWork(
        id=1,
        project_id=1,
        title="默认正常作品",
        source_url="https://example.com/default-normal",
        normalized_url="https://example.com/default-normal",
        url_match_version=1,
        url_match_hash="a" * 64,
        normalized_domain="example.com",
    )

    with Session(engine) as session:
        session.add(work)
        session.flush()
        assert work.link_status == "normal"
        assert work.last_checked_at is None


def test_monitor_run_workflow_finalization_defaults_and_output_fields():
    """新运行以 pending 开始，三个运行出参均暴露工作流与引用追踪状态。"""
    engine = create_engine("sqlite://")
    MonitorRun.__table__.create(engine)
    run = MonitorRun(
        id=1,
        run_no="workflow-finalization-default",
        project_id=1,
        prompt_set_id=1,
        prompt_set_version="v1",
        platform_codes=[],
    )

    with Session(engine) as session:
        session.add(run)
        session.flush()
        assert run.citation_tracking_status == "pending"

    for schema in (MonitorRunOut, RunDetailRead, RunProgressOut):
        assert {
            "workflow_finalized_at",
            "citation_tracking_status",
            "citation_tracking_started_at",
            "citation_tracking_finished_at",
        } <= set(schema.model_fields)
