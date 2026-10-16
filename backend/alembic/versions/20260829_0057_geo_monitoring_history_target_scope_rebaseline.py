"""geo_monitoring: 历史 Run 目标范围重基线（一次性数据迁移，不可自动回退）。

Revision ID: geo_monitoring_0057
Revises: geo_monitoring_0056
Create Date: 2026-08-29

``geo_monitoring_0056`` 为安全起见把旧 Run 的品牌范围标记为 ``legacy:*``，并在
无法证明目标范围未变时为项目生成新的 ``tsv_*`` 目标范围版本。本迁移只校准
新逻辑部署前遗留的 ``legacy:*`` Run：

- 仅处理 active、未删除项目中可进入数据大盘（``_is_candidate_eligible`` 等价
  SQL 条件）且 ``prompt_set_version`` 等于该项目当前唯一 active、未删除
  PromptSet 的 ``version_no`` 的 Run；
- 仅更新 ``geo_monitor_run.target_scope_version = geo_monitor_project.target_scope_version``，
  不修改 PromptSet、Prompt、Observation、Run 状态或其他版本轴；
- 对存在候选 Run 的项目先整体预检：active PromptSet 必须唯一、``version_no``
  非空、项目目标范围为 ``tsv_*``；任一失败则任何项目的数据都不得改写；
- 更新条件始终保留 ``target_scope_version LIKE 'legacy:%'``，重复执行更新数为零；
- 不修改 ``ObservationScope._is_version_compatible()``，运行时五轴兼容判定不变。

本迁移为数据校准：原始 ``legacy:*`` 值不在业务表另存副本，不提供自动
downgrade；回退须恢复发布前数据库备份并部署对应旧版本应用。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision = "geo_monitoring_0057"
down_revision = "geo_monitoring_0056"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# 数据大盘候选条件：与 ObservationScope._is_candidate_eligible() 同口径。
# ``alias`` 为运行表 SQL 别名前缀（EXISTS 子查询内为 r，UPDATE 内为空串）。
_CANDIDATE_TERMINAL = "('completed', 'partial_success')"


def _candidate_run_conditions(alias: str = "r") -> str:
    prefix = f"{alias}." if alias else ""
    return (
        f"  AND {prefix}is_deleted = false\n"
        f"  AND {prefix}status IN {_CANDIDATE_TERMINAL}\n"
        f"  AND {prefix}analysis_status IN {_CANDIDATE_TERMINAL}\n"
        f"  AND {prefix}fact_integrity_status = 'passed'\n"
        f"  AND {prefix}completed_at IS NOT NULL\n"
        f"  AND {prefix}fact_schema_version IS NOT NULL\n"
        f"  AND {prefix}normalization_version IS NOT NULL\n"
        f"  AND {prefix}metric_version IS NOT NULL"
    )


def _load_legacy_candidate_projects(bind) -> list[tuple[int, str | None]]:
    """候选项目：active、未删除，且存在满足大盘候选条件的 ``legacy:*`` Run。"""
    rows = bind.execute(
        sa.text(
            "SELECT p.id, p.target_scope_version\n"
            "FROM geo_monitor_project p\n"
            "WHERE p.status = 'active'\n"
            "  AND p.is_deleted = false\n"
            "  AND EXISTS (\n"
            "      SELECT 1 FROM geo_monitor_run r\n"
            "      WHERE r.project_id = p.id\n"
            "        AND r.target_scope_version LIKE 'legacy:%'\n"
            + _candidate_run_conditions(alias="r")
            + "\n  )"
        )
    ).all()
    return [(int(row[0]), row[1]) for row in rows]


def _preflight_candidate_projects(
    bind, candidates: list[tuple[int, str | None]]
) -> None:
    """写入前整体预检：任一候选项目不满足前置条件则整体失败并回滚。"""
    failures: list[str] = []
    for project_id, target_scope_version in candidates:
        active_count = bind.execute(
            sa.text(
                "SELECT count(*) FROM geo_prompt_set\n"
                "WHERE project_id = :pid\n"
                "  AND status = 'active'\n"
                "  AND is_deleted = false"
            ),
            {"pid": project_id},
        ).scalar_one()
        if active_count != 1:
            failures.append(
                f"project {project_id} must have exactly one active PromptSet "
                f"(found {active_count})"
            )
        else:
            empty_version = bind.execute(
                sa.text(
                    "SELECT count(*) FROM geo_prompt_set\n"
                    "WHERE project_id = :pid\n"
                    "  AND status = 'active'\n"
                    "  AND is_deleted = false\n"
                    "  AND (version_no IS NULL OR version_no = '')"
                ),
                {"pid": project_id},
            ).scalar_one()
            if empty_version:
                failures.append(
                    f"project {project_id} active PromptSet version_no is empty"
                )
        if not target_scope_version or not target_scope_version.startswith("tsv_"):
            failures.append(
                f"project {project_id} target_scope_version is not tsv_*"
            )
    if failures:
        raise RuntimeError(
            "geo_monitoring_0057 preflight failed; no run target scope was "
            "updated: " + "; ".join(failures)
        )


def _rebase_legacy_run_target_scopes(
    bind, candidates: list[tuple[int, str | None]]
) -> list[tuple[int, int]]:
    """按项目校准候选 Run 的目标范围版本；返回每项目更新数。"""
    updated_by_project: list[tuple[int, int]] = []
    for project_id, target_scope_version in candidates:
        result = bind.execute(
            sa.text(
                "UPDATE geo_monitor_run\n"
                "SET target_scope_version = :tsv\n"
                "WHERE project_id = :pid\n"
                "  AND target_scope_version LIKE 'legacy:%'\n"
                "  AND prompt_set_version = (\n"
                "      SELECT version_no FROM geo_prompt_set\n"
                "      WHERE project_id = :pid\n"
                "        AND status = 'active'\n"
                "        AND is_deleted = false\n"
                "  )\n"
                + _candidate_run_conditions(alias="")
            ),
            {"tsv": target_scope_version, "pid": project_id},
        )
        updated_by_project.append((project_id, int(result.rowcount or 0)))
    return updated_by_project


def _write_migration_summary(updated_by_project: list[tuple[int, int]]) -> None:
    total = sum(count for _, count in updated_by_project)
    config = op.get_context().config
    if config is None:
        # 独立 MigrationContext（契约测试）无 config；真实 alembic 运行必有
        return
    config.print_stdout(
        f"geo_monitoring_0057 rebaselined {total} legacy run(s) "
        f"across {len(updated_by_project)} project(s)"
    )
    for project_id, count in updated_by_project:
        config.print_stdout(f"  project {project_id}: {count} run(s)")


def _dialect_name() -> str:
    return op.get_bind().dialect.name


def _tsv_prefix_predicate(column: str) -> str:
    """PostgreSQL 字面前缀谓词：等价于在线路径的 Python ``startswith("tsv_")``。

    不得使用 ``LIKE 'tsv_%'``——``_`` 是 LIKE 通配符，会把 ``tsvX...`` 误认为
    ``tsv_*``，从而放宽预检并错误校准历史 Run。
    """

    return f"starts_with({column}, 'tsv_')"


def _emit_postgresql_offline_sql() -> None:
    """离线 --sql 生成：PostgreSQL 预检 DO 块 + 同一更新条件的 UPDATE。

    离线生成只产出脚本，不视为已经执行数据校准。
    """
    if _dialect_name() != "postgresql":
        raise RuntimeError(
            "offline --sql for geo_monitoring_0057 supports the PostgreSQL "
            "dialect only (repo baseline uses JSONB)"
        )
    op.execute(
        "DO $$\n"
        "DECLARE\n"
        "    bad_projects BIGINT[];\n"
        "BEGIN\n"
        "    SELECT array_agg(p.id)\n"
        "    INTO bad_projects\n"
        "    FROM geo_monitor_project p\n"
        "    WHERE p.status = 'active'\n"
        "      AND p.is_deleted = false\n"
        "      AND EXISTS (\n"
        "          SELECT 1 FROM geo_monitor_run r\n"
        "          WHERE r.project_id = p.id\n"
        "            AND r.target_scope_version LIKE 'legacy:%'\n"
        + _candidate_run_conditions(alias="r")
        + "\n      )\n"
        "      AND (\n"
        "          (SELECT count(*) FROM geo_prompt_set s\n"
        "           WHERE s.project_id = p.id AND s.status = 'active'\n"
        "             AND s.is_deleted = false) <> 1\n"
        "          OR EXISTS (\n"
        "              SELECT 1 FROM geo_prompt_set s\n"
        "              WHERE s.project_id = p.id AND s.status = 'active'\n"
        "                AND s.is_deleted = false\n"
        "                AND (s.version_no IS NULL OR s.version_no = '')\n"
        "          )\n"
        "          OR NOT " + _tsv_prefix_predicate("p.target_scope_version") + "\n"
        "      );\n"
        "    IF bad_projects IS NOT NULL THEN\n"
        "        RAISE EXCEPTION\n"
        "            'geo_monitoring_0057 preflight failed; no run target "
        "scope was updated: projects %', bad_projects;\n"
        "    END IF;\n"
        "END $$;\n"
    )
    op.execute(
        "UPDATE geo_monitor_run r\n"
        "SET target_scope_version = p.target_scope_version\n"
        "FROM geo_monitor_project p\n"
        "WHERE r.project_id = p.id\n"
        "  AND p.status = 'active'\n"
        "  AND p.is_deleted = false\n"
        "  AND " + _tsv_prefix_predicate("p.target_scope_version") + "\n"
        "  AND r.target_scope_version LIKE 'legacy:%'\n"
        "  AND r.prompt_set_version = (\n"
        "      SELECT s.version_no FROM geo_prompt_set s\n"
        "      WHERE s.project_id = p.id\n"
        "        AND s.status = 'active'\n"
        "        AND s.is_deleted = false\n"
        "  )\n"
        + _candidate_run_conditions(alias="r")
    )


def upgrade() -> None:
    if op.get_context().as_sql:
        _emit_postgresql_offline_sql()
        return
    bind = op.get_bind()
    candidates = _load_legacy_candidate_projects(bind)
    _preflight_candidate_projects(bind, candidates)
    updated_by_project = _rebase_legacy_run_target_scopes(bind, candidates)
    _write_migration_summary(updated_by_project)


def downgrade() -> None:
    raise RuntimeError(
        "geo_monitoring_0057 changes historical target scope values; "
        "restore the pre-release database backup to roll back"
    )
