"""跨环境 Observation 事实 staging 只读导入验证器。

不执行 INSERT/UPDATE/DELETE，不重编号 ID。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.orm import Session

ISSUE_CODES = (
    "ID_SEGMENT_STATE_MUST_NOT_BE_IMPORTED",
    "PRIMARY_KEY_CONFLICT",
    "NAMESPACE_CONFLICT",
    "ORPHAN_LOGICAL_PARENT",
    "CROSS_RUN_RELATION",
    "CROSS_PROJECT_RELATION",
    "BUSINESS_UNIQUE_CONFLICT",
)

NAMESPACE_FACTOR = 10_000_000_000

_FACT_TABLES_WITH_ID = (
    "geo_observation",
    "geo_collection_attempt",
    "geo_brand_identity",
    "geo_brand_identity_alias",
    "geo_run_brand_scope",
    "geo_observation_brand",
    "geo_observation_citation",
    "geo_observation_sentiment_phrase",
    "geo_observation_analysis_state",
    "geo_platform_insight",
)


@dataclass(frozen=True)
class StagedFactManifest:
    """描述 staging 导入内容与互迁命名空间契约。"""

    registered_namespaces: frozenset[int]
    target_namespace: int
    staging_prefix: str = "stg_"
    includes_id_segment: bool = False


@dataclass(frozen=True)
class FactImportValidationReport:
    passed: bool
    issue_counts: Mapping[str, int]
    sampled_ids: Mapping[str, tuple[int, ...]]


def validate_fact_import_staging(
    db: Session,
    manifest: StagedFactManifest,
) -> FactImportValidationReport:
    counts = {
        code: count_import_issue(db, manifest, code) for code in ISSUE_CODES
    }
    samples = {
        code: sample_import_issue_ids(db, manifest, code, limit=20)
        for code, count in counts.items()
        if count
    }
    return FactImportValidationReport(
        passed=not any(counts.values()),
        issue_counts=counts,
        sampled_ids=samples,
    )


def count_import_issue(
    db: Session, manifest: StagedFactManifest, code: str
) -> int:
    """只读统计单个 issue code 的冲突行数。"""
    if code == "ID_SEGMENT_STATE_MUST_NOT_BE_IMPORTED":
        if not manifest.includes_id_segment:
            return 0
        stg = f"{manifest.staging_prefix}geo_id_segment"
        return int(
            db.execute(text(f"SELECT count(*) FROM {stg}")).scalar_one()
        ) or 1

    if code == "PRIMARY_KEY_CONFLICT":
        total = 0
        for table in _FACT_TABLES_WITH_ID:
            stg = f"{manifest.staging_prefix}{table}"
            if not _table_exists(db, stg) or not _table_exists(db, table):
                continue
            total += int(
                db.execute(
                    text(
                        f"SELECT count(*) FROM {stg} s "
                        f"INNER JOIN {table} t ON t.id = s.id"
                    )
                ).scalar_one()
            )
        return total

    if code == "NAMESPACE_CONFLICT":
        return _count_namespace_conflicts(db, manifest)

    if code == "ORPHAN_LOGICAL_PARENT":
        return _count_orphans(db, manifest)

    if code == "CROSS_RUN_RELATION":
        return _count_cross_run(db, manifest)

    if code == "CROSS_PROJECT_RELATION":
        return _count_cross_project(db, manifest)

    if code == "BUSINESS_UNIQUE_CONFLICT":
        return _count_business_unique(db, manifest)

    raise ValueError(f"unknown issue code: {code}")


def sample_import_issue_ids(
    db: Session,
    manifest: StagedFactManifest,
    code: str,
    *,
    limit: int = 20,
) -> tuple[int, ...]:
    """只读抽样单个 issue code 的冲突 ID（最多 limit 条）。"""
    if code == "ID_SEGMENT_STATE_MUST_NOT_BE_IMPORTED":
        if not manifest.includes_id_segment:
            return ()
        stg = f"{manifest.staging_prefix}geo_id_segment"
        rows = db.execute(
            text(f"SELECT namespace FROM {stg} LIMIT :lim"),
            {"lim": limit},
        ).fetchall()
        return tuple(int(r[0]) for r in rows) or (manifest.target_namespace,)

    if code == "PRIMARY_KEY_CONFLICT":
        ids: list[int] = []
        for table in _FACT_TABLES_WITH_ID:
            if len(ids) >= limit:
                break
            stg = f"{manifest.staging_prefix}{table}"
            if not _table_exists(db, stg) or not _table_exists(db, table):
                continue
            rows = db.execute(
                text(
                    f"SELECT s.id FROM {stg} s "
                    f"INNER JOIN {table} t ON t.id = s.id "
                    f"LIMIT :lim"
                ),
                {"lim": limit - len(ids)},
            ).fetchall()
            ids.extend(int(r[0]) for r in rows)
        return tuple(ids)

    if code == "NAMESPACE_CONFLICT":
        return _sample_namespace_conflicts(db, manifest, limit=limit)

    if code == "ORPHAN_LOGICAL_PARENT":
        return _sample_orphans(db, manifest, limit=limit)

    if code == "CROSS_RUN_RELATION":
        return _sample_cross_run(db, manifest, limit=limit)

    if code == "CROSS_PROJECT_RELATION":
        return _sample_cross_project(db, manifest, limit=limit)

    if code == "BUSINESS_UNIQUE_CONFLICT":
        return _sample_business_unique(db, manifest, limit=limit)

    raise ValueError(f"unknown issue code: {code}")


def _table_exists(db: Session, name: str) -> bool:
    bind = db.get_bind()
    dialect = bind.dialect.name if bind is not None else ""
    try:
        if dialect == "sqlite":
            row = db.execute(
                text(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name=:name"
                ),
                {"name": name},
            ).first()
            return row is not None
        row = db.execute(
            text(
                "SELECT 1 FROM information_schema.tables "
                "WHERE table_name = :name LIMIT 1"
            ),
            {"name": name},
        ).first()
        return row is not None
    except Exception:
        db.rollback()
        try:
            db.execute(text(f"SELECT 1 FROM {name} LIMIT 1"))
            return True
        except Exception:
            db.rollback()
            return False


def _stg(manifest: StagedFactManifest, table: str) -> str:
    return f"{manifest.staging_prefix}{table}"


def _count_namespace_conflicts(db: Session, manifest: StagedFactManifest) -> int:
    registered = {
        int(r[0])
        for r in db.execute(
            text("SELECT namespace FROM geo_id_segment WHERE biz_tag = 'geo_fact_v1'")
        ).fetchall()
    }
    missing = len(manifest.registered_namespaces - registered)
    return _count_namespace_conflicts_precise(
        db, manifest, missing_count=missing
    )


def _count_namespace_conflicts_precise(
    db: Session, manifest: StagedFactManifest, *, missing_count: int
) -> int:
    total = missing_count
    allowed = sorted(
        n for n in manifest.registered_namespaces if n != manifest.target_namespace
    )
    allowed_sql = ",".join(str(n) for n in allowed) if allowed else "NULL"

    for table in _FACT_TABLES_WITH_ID:
        stg = _stg(manifest, table)
        if not _table_exists(db, stg):
            continue
        total += int(
            db.execute(
                text(
                    f"SELECT count(*) FROM {stg} "
                    f"WHERE CAST(id / :factor AS INTEGER) NOT IN ({allowed_sql})"
                ),
                {"factor": NAMESPACE_FACTOR},
            ).scalar_one()
        )
    return total


def _sample_namespace_conflicts(
    db: Session, manifest: StagedFactManifest, *, limit: int
) -> tuple[int, ...]:
    registered = {
        int(r[0])
        for r in db.execute(
            text("SELECT namespace FROM geo_id_segment WHERE biz_tag = 'geo_fact_v1'")
        ).fetchall()
    }
    missing = sorted(manifest.registered_namespaces - registered)
    ids: list[int] = list(missing[:limit])
    allowed = sorted(
        n for n in manifest.registered_namespaces if n != manifest.target_namespace
    )
    allowed_sql = ",".join(str(n) for n in allowed) if allowed else "NULL"
    for table in _FACT_TABLES_WITH_ID:
        if len(ids) >= limit:
            break
        stg = _stg(manifest, table)
        if not _table_exists(db, stg):
            continue
        rows = db.execute(
            text(
                f"SELECT id FROM {stg} "
                f"WHERE CAST(id / :factor AS INTEGER) NOT IN ({allowed_sql}) "
                f"LIMIT :lim"
            ),
            {"factor": NAMESPACE_FACTOR, "lim": limit - len(ids)},
        ).fetchall()
        ids.extend(int(r[0]) for r in rows)
    return tuple(ids[:limit])


def _count_orphans(db: Session, manifest: StagedFactManifest) -> int:
    stg_ob = _stg(manifest, "geo_observation_brand")
    stg_obs = _stg(manifest, "geo_observation")
    stg_scope = _stg(manifest, "geo_run_brand_scope")
    if not _table_exists(db, stg_ob):
        return 0
    # observation_id 孤儿：不在 staging 也不在目标
    q = text(
        f"""
        SELECT count(*) FROM {stg_ob} b
        WHERE NOT EXISTS (
            SELECT 1 FROM {stg_obs} o WHERE o.id = b.observation_id
        )
        AND NOT EXISTS (
            SELECT 1 FROM geo_observation o WHERE o.id = b.observation_id
        )
        """
        if _table_exists(db, stg_obs)
        else f"""
        SELECT count(*) FROM {stg_ob} b
        WHERE NOT EXISTS (
            SELECT 1 FROM geo_observation o WHERE o.id = b.observation_id
        )
        """
    )
    orphan_obs = int(db.execute(q).scalar_one())
    if _table_exists(db, stg_scope):
        orphan_scope = int(
            db.execute(
                text(
                    f"""
                    SELECT count(*) FROM {stg_ob} b
                    WHERE NOT EXISTS (
                        SELECT 1 FROM {stg_scope} s WHERE s.id = b.run_brand_scope_id
                    )
                    AND NOT EXISTS (
                        SELECT 1 FROM geo_run_brand_scope s
                        WHERE s.id = b.run_brand_scope_id
                    )
                    """
                )
            ).scalar_one()
        )
    else:
        orphan_scope = int(
            db.execute(
                text(
                    f"""
                    SELECT count(*) FROM {stg_ob} b
                    WHERE NOT EXISTS (
                        SELECT 1 FROM geo_run_brand_scope s
                        WHERE s.id = b.run_brand_scope_id
                    )
                    """
                )
            ).scalar_one()
        )
    return orphan_obs + orphan_scope


def _sample_orphans(
    db: Session, manifest: StagedFactManifest, *, limit: int
) -> tuple[int, ...]:
    stg_ob = _stg(manifest, "geo_observation_brand")
    stg_obs = _stg(manifest, "geo_observation")
    stg_scope = _stg(manifest, "geo_run_brand_scope")
    if not _table_exists(db, stg_ob):
        return ()
    ids: list[int] = []
    if _table_exists(db, stg_obs):
        rows = db.execute(
            text(
                f"""
                SELECT b.id FROM {stg_ob} b
                WHERE NOT EXISTS (
                    SELECT 1 FROM {stg_obs} o WHERE o.id = b.observation_id
                )
                AND NOT EXISTS (
                    SELECT 1 FROM geo_observation o WHERE o.id = b.observation_id
                )
                LIMIT :lim
                """
            ),
            {"lim": limit},
        ).fetchall()
        ids.extend(int(r[0]) for r in rows)
    if len(ids) < limit and _table_exists(db, stg_scope):
        rows = db.execute(
            text(
                f"""
                SELECT b.id FROM {stg_ob} b
                WHERE NOT EXISTS (
                    SELECT 1 FROM {stg_scope} s WHERE s.id = b.run_brand_scope_id
                )
                AND NOT EXISTS (
                    SELECT 1 FROM geo_run_brand_scope s
                    WHERE s.id = b.run_brand_scope_id
                )
                LIMIT :lim
                """
            ),
            {"lim": limit - len(ids)},
        ).fetchall()
        ids.extend(int(r[0]) for r in rows)
    return tuple(ids[:limit])


def _count_cross_run(db: Session, manifest: StagedFactManifest) -> int:
    stg_ob = _stg(manifest, "geo_observation_brand")
    stg_obs = _stg(manifest, "geo_observation")
    stg_scope = _stg(manifest, "geo_run_brand_scope")
    if not all(_table_exists(db, t) for t in (stg_ob, stg_obs, stg_scope)):
        return 0
    return int(
        db.execute(
            text(
                f"""
                SELECT count(*) FROM {stg_ob} b
                JOIN {stg_obs} o ON o.id = b.observation_id
                JOIN {stg_scope} s ON s.id = b.run_brand_scope_id
                WHERE o.run_id <> s.run_id
                """
            )
        ).scalar_one()
    )


def _sample_cross_run(
    db: Session, manifest: StagedFactManifest, *, limit: int
) -> tuple[int, ...]:
    stg_ob = _stg(manifest, "geo_observation_brand")
    stg_obs = _stg(manifest, "geo_observation")
    stg_scope = _stg(manifest, "geo_run_brand_scope")
    if not all(_table_exists(db, t) for t in (stg_ob, stg_obs, stg_scope)):
        return ()
    rows = db.execute(
        text(
            f"""
            SELECT b.id FROM {stg_ob} b
            JOIN {stg_obs} o ON o.id = b.observation_id
            JOIN {stg_scope} s ON s.id = b.run_brand_scope_id
            WHERE o.run_id <> s.run_id
            LIMIT :lim
            """
        ),
        {"lim": limit},
    ).fetchall()
    return tuple(int(r[0]) for r in rows)


def _count_cross_project(db: Session, manifest: StagedFactManifest) -> int:
    stg_obs = _stg(manifest, "geo_observation")
    if not _table_exists(db, stg_obs):
        return 0
    return int(
        db.execute(
            text(
                f"""
                SELECT count(*) FROM {stg_obs} o
                JOIN geo_monitor_run r ON r.id = o.run_id
                WHERE o.project_id <> r.project_id
                """
            )
        ).scalar_one()
    )


def _sample_cross_project(
    db: Session, manifest: StagedFactManifest, *, limit: int
) -> tuple[int, ...]:
    stg_obs = _stg(manifest, "geo_observation")
    if not _table_exists(db, stg_obs):
        return ()
    rows = db.execute(
        text(
            f"""
            SELECT o.id FROM {stg_obs} o
            JOIN geo_monitor_run r ON r.id = o.run_id
            WHERE o.project_id <> r.project_id
            LIMIT :lim
            """
        ),
        {"lim": limit},
    ).fetchall()
    return tuple(int(r[0]) for r in rows)


def _count_business_unique(db: Session, manifest: StagedFactManifest) -> int:
    stg = _stg(manifest, "geo_observation")
    if not _table_exists(db, stg) or not _table_exists(db, "geo_observation"):
        return 0
    return int(
        db.execute(
            text(
                f"""
                SELECT count(*) FROM {stg} s
                INNER JOIN geo_observation t
                  ON t.run_id = s.run_id
                 AND t.prompt_id = s.prompt_id
                 AND t.platform_code = s.platform_code
                 AND t.id <> s.id
                """
            )
        ).scalar_one()
    )


def _sample_business_unique(
    db: Session, manifest: StagedFactManifest, *, limit: int
) -> tuple[int, ...]:
    stg = _stg(manifest, "geo_observation")
    if not _table_exists(db, stg) or not _table_exists(db, "geo_observation"):
        return ()
    rows = db.execute(
        text(
            f"""
            SELECT s.id FROM {stg} s
            INNER JOIN geo_observation t
              ON t.run_id = s.run_id
             AND t.prompt_id = s.prompt_id
             AND t.platform_code = s.platform_code
             AND t.id <> s.id
            LIMIT :lim
            """
        ),
        {"lim": limit},
    ).fetchall()
    return tuple(int(r[0]) for r in rows)
