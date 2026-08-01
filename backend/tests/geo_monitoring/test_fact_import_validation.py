"""跨环境 staging 只读导入验证：稳定 issue code。"""

from __future__ import annotations

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool


ISSUE_CODES = (
    "ID_SEGMENT_STATE_MUST_NOT_BE_IMPORTED",
    "PRIMARY_KEY_CONFLICT",
    "NAMESPACE_CONFLICT",
    "ORPHAN_LOGICAL_PARENT",
    "CROSS_RUN_RELATION",
    "CROSS_PROJECT_RELATION",
    "BUSINESS_UNIQUE_CONFLICT",
)


def _require_validator():
    from scripts.validate_observation_fact_import import (
        FactImportValidationReport,
        StagedFactManifest,
        validate_fact_import_staging,
    )

    return FactImportValidationReport, StagedFactManifest, validate_fact_import_staging


def _build_db():
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    # 目标库最小表 + staging 镜像，仅覆盖验证器所需列
    ddl = """
    CREATE TABLE geo_id_segment (
        biz_tag VARCHAR(64) NOT NULL,
        namespace INTEGER NOT NULL,
        range_start BIGINT NOT NULL,
        range_end BIGINT NOT NULL,
        next_value BIGINT NOT NULL,
        segment_size BIGINT NOT NULL,
        version BIGINT NOT NULL,
        updated_at DATETIME NOT NULL,
        PRIMARY KEY (biz_tag, namespace)
    );
    CREATE TABLE geo_monitor_project (
        id INTEGER PRIMARY KEY,
        project_name VARCHAR(100)
    );
    CREATE TABLE geo_monitor_run (
        id INTEGER PRIMARY KEY,
        project_id INTEGER NOT NULL
    );
    CREATE TABLE geo_observation (
        id BIGINT PRIMARY KEY,
        project_id INTEGER NOT NULL,
        run_id INTEGER NOT NULL,
        prompt_id INTEGER NOT NULL,
        platform_code VARCHAR(32) NOT NULL
    );
    CREATE TABLE geo_run_brand_scope (
        id BIGINT PRIMARY KEY,
        run_id INTEGER NOT NULL,
        brand_identity_id BIGINT NOT NULL
    );
    CREATE TABLE geo_observation_brand (
        id BIGINT PRIMARY KEY,
        observation_id BIGINT NOT NULL,
        run_brand_scope_id BIGINT NOT NULL
    );
    CREATE TABLE geo_brand_identity (
        id BIGINT PRIMARY KEY,
        project_id INTEGER NOT NULL,
        canonical_key VARCHAR(255) NOT NULL,
        normalization_version INTEGER NOT NULL
    );

    CREATE TABLE stg_geo_observation (
        id BIGINT PRIMARY KEY,
        project_id INTEGER NOT NULL,
        run_id INTEGER NOT NULL,
        prompt_id INTEGER NOT NULL,
        platform_code VARCHAR(32) NOT NULL
    );
    CREATE TABLE stg_geo_run_brand_scope (
        id BIGINT PRIMARY KEY,
        run_id INTEGER NOT NULL,
        brand_identity_id BIGINT NOT NULL
    );
    CREATE TABLE stg_geo_observation_brand (
        id BIGINT PRIMARY KEY,
        observation_id BIGINT NOT NULL,
        run_brand_scope_id BIGINT NOT NULL
    );
    CREATE TABLE stg_geo_brand_identity (
        id BIGINT PRIMARY KEY,
        project_id INTEGER NOT NULL,
        canonical_key VARCHAR(255) NOT NULL,
        normalization_version INTEGER NOT NULL
    );
    CREATE TABLE stg_geo_id_segment (
        biz_tag VARCHAR(64) NOT NULL,
        namespace INTEGER NOT NULL,
        PRIMARY KEY (biz_tag, namespace)
    );
    """
    with engine.begin() as conn:
        for stmt in ddl.strip().split(";"):
            s = stmt.strip()
            if s:
                conn.execute(text(s))
    factory = sessionmaker(bind=engine, autoflush=False, future=True)
    return factory, engine


@pytest.fixture
def db_session():
    factory, engine = _build_db()
    session = factory()
    try:
        # 目标环境 namespace=12 已登记；可互迁另有 13
        session.execute(
            text(
                "INSERT INTO geo_id_segment "
                "(biz_tag, namespace, range_start, range_end, next_value, "
                "segment_size, version, updated_at) VALUES "
                "('geo_fact_v1', 12, 120000000000, 129999999999, 120000000000, "
                "10000, 0, CURRENT_TIMESTAMP)"
            )
        )
        session.execute(
            text(
                "INSERT INTO geo_id_segment "
                "(biz_tag, namespace, range_start, range_end, next_value, "
                "segment_size, version, updated_at) VALUES "
                "('geo_fact_v1', 13, 130000000000, 139999999999, 130000000000, "
                "10000, 0, CURRENT_TIMESTAMP)"
            )
        )
        session.execute(text("INSERT INTO geo_monitor_project (id, project_name) VALUES (1, 'p1')"))
        session.execute(text("INSERT INTO geo_monitor_project (id, project_name) VALUES (2, 'p2')"))
        session.execute(text("INSERT INTO geo_monitor_run (id, project_id) VALUES (100, 1)"))
        session.execute(text("INSERT INTO geo_monitor_run (id, project_id) VALUES (200, 2)"))
        session.commit()
        yield session
    finally:
        session.close()
        engine.dispose()


def _base_manifest(StagedFactManifest, **overrides):
    kwargs = dict(
        staging_prefix="stg_",
        registered_namespaces=frozenset({12, 13}),
        target_namespace=12,
        includes_id_segment=False,
    )
    kwargs.update(overrides)
    return StagedFactManifest(**kwargs)


def test_validate_rejects_id_segment_in_manifest(db_session):
    FactImportValidationReport, StagedFactManifest, validate = _require_validator()
    db_session.execute(
        text("INSERT INTO stg_geo_id_segment (biz_tag, namespace) VALUES ('geo_fact_v1', 13)")
    )
    db_session.commit()
    report = validate(
        db_session,
        _base_manifest(StagedFactManifest, includes_id_segment=True),
    )
    assert isinstance(report, FactImportValidationReport)
    assert report.passed is False
    assert report.issue_counts["ID_SEGMENT_STATE_MUST_NOT_BE_IMPORTED"] >= 1
    assert "ID_SEGMENT_STATE_MUST_NOT_BE_IMPORTED" in report.sampled_ids


def test_validate_rejects_primary_key_conflict(db_session):
    _, StagedFactManifest, validate = _require_validator()
    fact_id = 130000000001
    db_session.execute(
        text(
            "INSERT INTO geo_observation "
            "(id, project_id, run_id, prompt_id, platform_code) "
            "VALUES (:id, 1, 100, 1, 'qwen')"
        ),
        {"id": fact_id},
    )
    db_session.execute(
        text(
            "INSERT INTO stg_geo_observation "
            "(id, project_id, run_id, prompt_id, platform_code) "
            "VALUES (:id, 1, 100, 1, 'deepseek')"
        ),
        {"id": fact_id},
    )
    db_session.commit()
    report = validate(db_session, _base_manifest(StagedFactManifest))
    assert report.passed is False
    assert report.issue_counts["PRIMARY_KEY_CONFLICT"] >= 1
    assert fact_id in report.sampled_ids["PRIMARY_KEY_CONFLICT"]


def test_validate_rejects_namespace_conflict_when_target_namespace_mixed(db_session):
    _, StagedFactManifest, validate = _require_validator()
    # 混入目标 namespace=12 的 ID
    db_session.execute(
        text(
            "INSERT INTO stg_geo_observation "
            "(id, project_id, run_id, prompt_id, platform_code) "
            "VALUES (120000000001, 1, 100, 1, 'qwen')"
        )
    )
    db_session.commit()
    report = validate(db_session, _base_manifest(StagedFactManifest))
    assert report.passed is False
    assert report.issue_counts["NAMESPACE_CONFLICT"] >= 1


def test_validate_rejects_foreign_namespace_when_allowed_set_empty(db_session):
    """registered == {target} 时不得用 NOT IN (NULL) 漏检外环境 ID。"""
    _, StagedFactManifest, validate = _require_validator()
    foreign_id = 130000000001
    db_session.execute(
        text(
            "INSERT INTO stg_geo_observation "
            "(id, project_id, run_id, prompt_id, platform_code) "
            "VALUES (:id, 1, 100, 1, 'qwen')"
        ),
        {"id": foreign_id},
    )
    db_session.commit()
    report = validate(
        db_session,
        _base_manifest(
            StagedFactManifest,
            registered_namespaces=frozenset({12}),
            target_namespace=12,
        ),
    )
    assert report.passed is False
    assert report.issue_counts["NAMESPACE_CONFLICT"] >= 1
    assert foreign_id in report.sampled_ids["NAMESPACE_CONFLICT"]


def test_table_exists_probe_failure_preserves_uncommitted_staging(db_session):
    """目录探测异常时不得 db.rollback() 清掉调用方未提交 staging。"""
    from scripts.validate_observation_fact_import import _table_exists

    marker_id = 130000000777
    db_session.execute(
        text(
            "INSERT INTO stg_geo_observation "
            "(id, project_id, run_id, prompt_id, platform_code) "
            "VALUES (:id, 1, 100, 1, 'qwen')"
        ),
        {"id": marker_id},
    )
    # 故意不 commit。伪造非 sqlite dialect，迫使 information_schema 探测失败。
    bind = db_session.get_bind()
    original_name = bind.dialect.name
    rollback_calls = {"n": 0}
    original_rollback = db_session.rollback

    def _spy_rollback(*args, **kwargs):
        rollback_calls["n"] += 1
        return original_rollback(*args, **kwargs)

    db_session.rollback = _spy_rollback  # type: ignore[method-assign]
    try:
        bind.dialect.name = "postgresql"
        assert _table_exists(db_session, "stg_geo_observation") is True
        assert rollback_calls["n"] == 0
        still = db_session.execute(
            text("SELECT id FROM stg_geo_observation WHERE id = :id"),
            {"id": marker_id},
        ).scalar_one()
        assert still == marker_id
    finally:
        bind.dialect.name = original_name
        db_session.rollback = original_rollback  # type: ignore[method-assign]


def test_validate_rejects_unregistered_migratable_namespace(db_session):
    _, StagedFactManifest, validate = _require_validator()
    db_session.execute(
        text(
            "INSERT INTO stg_geo_observation "
            "(id, project_id, run_id, prompt_id, platform_code) "
            "VALUES (140000000001, 1, 100, 1, 'qwen')"
        )
    )
    db_session.commit()
    # 声明 14 为可互迁但目标库未登记
    report = validate(
        db_session,
        _base_manifest(
            StagedFactManifest,
            registered_namespaces=frozenset({12, 13, 14}),
        ),
    )
    assert report.passed is False
    assert report.issue_counts["NAMESPACE_CONFLICT"] >= 1


def test_validate_rejects_orphan_logical_parent(db_session):
    _, StagedFactManifest, validate = _require_validator()
    db_session.execute(
        text(
            "INSERT INTO stg_geo_observation_brand "
            "(id, observation_id, run_brand_scope_id) "
            "VALUES (130000000010, 130000000099, 130000000088)"
        )
    )
    db_session.commit()
    report = validate(db_session, _base_manifest(StagedFactManifest))
    assert report.passed is False
    assert report.issue_counts["ORPHAN_LOGICAL_PARENT"] >= 1


def test_validate_rejects_cross_run_relation(db_session):
    _, StagedFactManifest, validate = _require_validator()
    db_session.execute(
        text(
            "INSERT INTO stg_geo_observation "
            "(id, project_id, run_id, prompt_id, platform_code) "
            "VALUES (130000000001, 1, 100, 1, 'qwen')"
        )
    )
    db_session.execute(
        text(
            "INSERT INTO stg_geo_run_brand_scope "
            "(id, run_id, brand_identity_id) "
            "VALUES (130000000002, 200, 130000000003)"
        )
    )
    db_session.execute(
        text(
            "INSERT INTO stg_geo_observation_brand "
            "(id, observation_id, run_brand_scope_id) "
            "VALUES (130000000004, 130000000001, 130000000002)"
        )
    )
    db_session.commit()
    report = validate(db_session, _base_manifest(StagedFactManifest))
    assert report.passed is False
    assert report.issue_counts["CROSS_RUN_RELATION"] >= 1


def test_validate_rejects_cross_project_relation(db_session):
    _, StagedFactManifest, validate = _require_validator()
    # observation.project_id=1 但 run 200 属于 project 2
    db_session.execute(
        text(
            "INSERT INTO stg_geo_observation "
            "(id, project_id, run_id, prompt_id, platform_code) "
            "VALUES (130000000001, 1, 200, 1, 'qwen')"
        )
    )
    db_session.commit()
    report = validate(db_session, _base_manifest(StagedFactManifest))
    assert report.passed is False
    assert report.issue_counts["CROSS_PROJECT_RELATION"] >= 1


def test_validate_rejects_business_unique_conflict(db_session):
    _, StagedFactManifest, validate = _require_validator()
    db_session.execute(
        text(
            "INSERT INTO geo_observation "
            "(id, project_id, run_id, prompt_id, platform_code) "
            "VALUES (120000000050, 1, 100, 7, 'qwen')"
        )
    )
    db_session.execute(
        text(
            "INSERT INTO stg_geo_observation "
            "(id, project_id, run_id, prompt_id, platform_code) "
            "VALUES (130000000050, 1, 100, 7, 'qwen')"
        )
    )
    db_session.commit()
    report = validate(db_session, _base_manifest(StagedFactManifest))
    assert report.passed is False
    assert report.issue_counts["BUSINESS_UNIQUE_CONFLICT"] >= 1


def test_validate_passes_clean_staging(db_session):
    _, StagedFactManifest, validate = _require_validator()
    db_session.execute(
        text(
            "INSERT INTO stg_geo_observation "
            "(id, project_id, run_id, prompt_id, platform_code) "
            "VALUES (130000000001, 1, 100, 1, 'qwen')"
        )
    )
    db_session.execute(
        text(
            "INSERT INTO stg_geo_brand_identity "
            "(id, project_id, canonical_key, normalization_version) "
            "VALUES (130000000002, 1, 'acme', 1)"
        )
    )
    db_session.execute(
        text(
            "INSERT INTO stg_geo_run_brand_scope "
            "(id, run_id, brand_identity_id) "
            "VALUES (130000000003, 100, 130000000002)"
        )
    )
    db_session.execute(
        text(
            "INSERT INTO stg_geo_observation_brand "
            "(id, observation_id, run_brand_scope_id) "
            "VALUES (130000000004, 130000000001, 130000000003)"
        )
    )
    db_session.commit()
    report = validate(db_session, _base_manifest(StagedFactManifest))
    assert report.passed is True
    assert all(v == 0 for v in report.issue_counts.values())
    assert report.sampled_ids == {}
