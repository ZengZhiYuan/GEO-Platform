"""geo_monitoring: 竞品生命周期与指标作用域解耦（收缩迁移，不可自动回退）。

Revision ID: geo_monitoring_0052
Revises: geo_monitoring_0051
Create Date: 2026-08-27

三条版本轴落地（详见 docs/superpowers/specs/2026-08-27 设计）：

1. Prompt 定义轴：``geo_prompt_set.definition_fingerprint``（不含竞品），
   active 集按当前有效配置回填；``schema_fingerprint`` 删除。
2. 目标品牌兼容轴：``geo_monitor_project.target_scope_version`` 与
   ``geo_monitor_run.target_scope_version``；历史 Run 回填
   ``legacy:<原 brand_scope_version>``，``brand_scope_version`` 删除。
   项目 token 仅在能证明最新合格 active Run 后目标匹配语义未变时继承
   legacy token，否则生成新 token（宁可保守切断，不可错误合并）。
3. 竞品代次轴：``geo_brand.activation_generation``（>=1，回填 1）与
   ``geo_run_brand_scope.activation_generation_snapshot`` /
   ``match_aliases_snapshot``（配置品牌回填 1；上线前快照保持 NULL）。

同时：

- 物理删除 ``geo_project_draft`` 表、draft PromptSet 及其未发布 Prompt；
  存在 Run 引用 draft PromptSet 时迁移中止（precheck，不自动删除）；
- PromptSet status 检查约束收缩为 active/archived；
- 新增 ``ix_geo_run_brand_scope_brand_generation_run`` 复合索引。

本迁移为破坏性收缩：不提供自动 downgrade；回滚须恢复发布前备份并部署
对应旧版本应用。回填不查询 BrandIdentityAlias（无时间字段的累计集合
不能作为兼容证明）。
"""

from collections.abc import Sequence
from datetime import datetime, timezone
from hashlib import sha256
import json
import unicodedata
import re

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql, sqlite

revision = "geo_monitoring_0052"
down_revision = "geo_monitoring_0051"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _dialect_name() -> str:
    return op.get_bind().dialect.name


def _bool_expr(value: bool) -> str:
    """布尔字面量：PostgreSQL 不接受 boolean = integer（SQLite 隐含 0/1）。"""
    if _dialect_name() == "postgresql":
        return "TRUE" if value else "FALSE"
    return "1" if value else "0"


# ---------------------------------------------------------------------------
# 迁移内固定 canonical encoder（与运行时纯函数同一口径；parity 由
# test_competitor_scope_migration_contract 用同一 fixture 防漂移）
# ---------------------------------------------------------------------------


def _norm_brand_text(text: str) -> str:
    normalized = unicodedata.normalize("NFKC", text or "").casefold()
    normalized = normalized.replace("\r\n", "\n").replace("\r", "\n")
    normalized = re.sub(r"[ \t]+", " ", normalized)
    normalized = re.sub(r"\n{3,}", "\n\n", normalized)
    return normalized.strip()


def _norm_answer_text(text: str) -> str:
    normalized = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    normalized = re.sub(r"[ \t]+", " ", normalized)
    normalized = re.sub(r"\n{3,}", "\n\n", normalized)
    return normalized.strip()


def migration_definition_fingerprint(
    *,
    platform_codes,
    target_payload,
    keywords_payload,
    questions_payload,
) -> str:
    payload = {
        "platforms": sorted({code.strip() for code in platform_codes if code.strip()}),
        "target": target_payload,
        "core_keywords": keywords_payload,
        "questions": sorted(
            questions_payload, key=lambda item: (item["sort_order"], item["prompt_code"])
        ),
    }
    return sha256(
        json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()


# ---------------------------------------------------------------------------
# 工具
# ---------------------------------------------------------------------------


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _new_target_token(project_id) -> str:
    digest = sha256(f"{project_id}:{_now_iso()}".encode("utf-8")).hexdigest()[:16]
    return f"tsv_{digest}"


def _add_column_if_missing(table_name: str, column: sa.Column) -> None:
    """幂等加列：列已存在（如测试库按新 ORM 建表）时跳过。"""
    insp = sa.inspect(op.get_bind())
    existing = {col["name"] for col in insp.get_columns(table_name)}
    if column.name in existing:
        return
    op.add_column(table_name, column)


def _drop_column_if_present(table_name: str, column_name: str) -> None:
    insp = sa.inspect(op.get_bind())
    existing = {col["name"] for col in insp.get_columns(table_name)}
    if column_name not in existing:
        return
    with op.batch_alter_table(table_name) as batch:
        batch.drop_column(column_name)


def _create_index_if_missing(
    table_name: str, index_name: str, columns: list[str]
) -> None:
    insp = sa.inspect(op.get_bind())
    existing = {idx["name"] for idx in insp.get_indexes(table_name)}
    if index_name in existing:
        return
    op.create_index(index_name, table_name, columns)


def _is_offline() -> bool:
    return bool(op.get_context().as_sql)


def _upgrade_sqlite_or_common() -> None:
    if _is_offline():
        _emit_offline_sql()
        return

    bind = op.get_bind()

    # --- precheck：Run 引用 draft PromptSet 则中止 ---
    draft_run_count = bind.execute(
        sa.text(
            "SELECT COUNT(*) FROM geo_monitor_run r "
            "JOIN geo_prompt_set p ON p.id = r.prompt_set_id "
            "WHERE p.status = 'draft'"
        )
    ).scalar_one()
    if draft_run_count:
        raise RuntimeError(
            f"geo_monitoring_0052 precheck failed: {draft_run_count} run(s) "
            "reference draft prompt sets; refusing to delete draft data"
        )

    # --- 1) 新增 nullable 列 ---
    _add_column_if_missing(
        "geo_prompt_set",
        sa.Column("definition_fingerprint", sa.String(length=64), nullable=True),
    )
    _add_column_if_missing(
        "geo_monitor_project",
        sa.Column("target_scope_version", sa.String(length=64), nullable=True),
    )
    _add_column_if_missing(
        "geo_monitor_run",
        sa.Column("target_scope_version", sa.String(length=64), nullable=True),
    )
    _add_column_if_missing(
        "geo_brand",
        sa.Column(
            "activation_generation",
            sa.Integer(),
            server_default="1",
            nullable=True,
        ),
    )
    _add_column_if_missing(
        "geo_run_brand_scope",
        sa.Column("activation_generation_snapshot", sa.Integer(), nullable=True),
    )
    _add_column_if_missing(
        "geo_run_brand_scope",
        sa.Column("match_aliases_snapshot", sa.JSON(), nullable=True),
    )

    # --- 2) 回填 ---
    # 2.1 所有 Brand 代次 1
    bind.execute(
        sa.text("UPDATE geo_brand SET activation_generation = 1 WHERE activation_generation IS NULL")
    )
    # 2.2 配置品牌 RBS 代次快照 1（provider-only 保持 NULL；历史别名快照保持 NULL）
    bind.execute(
        sa.text(
            "UPDATE geo_run_brand_scope SET activation_generation_snapshot = 1 "
            f"WHERE is_configured = {_bool_expr(True)} "
            "AND activation_generation_snapshot IS NULL"
        )
    )
    # 2.3 历史 Run target token：legacy:<原 brand_scope_version>；空值用 missing
    bind.execute(
        sa.text(
            "UPDATE geo_monitor_run SET target_scope_version = "
            "CASE WHEN brand_scope_version IS NULL OR brand_scope_version = '' "
            "THEN 'legacy:missing:' || id "
            "ELSE 'legacy:' || brand_scope_version END "
            "WHERE target_scope_version IS NULL"
        )
    )

    # 2.4 项目 target token：保守继承最新合格 active Run 的 legacy token
    projects = bind.execute(
        sa.text("SELECT id FROM geo_monitor_project")
    ).scalars().all()
    for project_id in projects:
        inherited = _resolve_project_target_token(bind, project_id)
        bind.execute(
            sa.text(
                "UPDATE geo_monitor_project SET target_scope_version = :token "
                "WHERE id = :pid"
            ),
            {"token": inherited, "pid": project_id},
        )

    # 2.5 active PromptSet 定义指纹：按当前有效配置回填
    _backfill_prompt_definition_fingerprints(bind)

    # --- 3) 收缩：删除草稿数据/表/旧列/旧约束 ---
    # 3.1 删除 draft PromptSet 的未发布 Prompt 行与 PromptSet 行
    bind.execute(
        sa.text(
            "DELETE FROM geo_prompt WHERE prompt_set_id IN "
            "(SELECT id FROM geo_prompt_set WHERE status = 'draft')"
        )
    )
    bind.execute(sa.text("DELETE FROM geo_prompt_set WHERE status = 'draft'"))
    # 3.2 物理 geo_project_draft
    op.drop_index(
        "ix_geo_project_draft_key_updated", table_name="geo_project_draft"
    )
    op.drop_table("geo_project_draft")
    # 3.3 删除旧列
    _drop_column_if_present("geo_prompt_set", "schema_fingerprint")
    _drop_column_if_present("geo_monitor_run", "brand_scope_version")
    # 3.4 PromptSet status 约束收缩
    with op.batch_alter_table("geo_prompt_set") as batch:
        batch.drop_constraint("ck_geo_prompt_set_status", type_="check")
        batch.create_check_constraint(
            "ck_geo_prompt_set_status",
            "status IN ('active', 'archived')",
        )
    # 3.5 Brand 代次约束与索引
    with op.batch_alter_table("geo_brand") as batch:
        batch.drop_constraint("ck_geo_brand_activation_generation", type_="check")
        batch.create_check_constraint(
            "ck_geo_brand_activation_generation",
            "activation_generation >= 1",
        )
        batch.alter_column(
            "activation_generation", existing_type=sa.Integer(), nullable=False
        )
    _create_index_if_missing(
        "geo_run_brand_scope",
        "ix_geo_run_brand_scope_brand_generation_run",
        ["configured_brand_id_snapshot", "activation_generation_snapshot", "run_id"],
    )


def _resolve_project_target_token(bind, project_id: str) -> str:
    """保守继承：仅当最新合格 active Run 的目标身份/名称一致且目标品牌与
    全部别名（含未启用/软删）审计时间都不晚于该 Run 创建时间时，才继承其
    legacy token；否则生成新 token。

    明确不查询 BrandIdentityAlias（无时间字段，不能证明兼容）。
    """
    run_row = bind.execute(
        sa.text(
            "SELECT r.id, r.created_at FROM geo_monitor_run r "
            "JOIN geo_prompt_set p ON p.id = r.prompt_set_id "
            "WHERE r.project_id = :pid AND p.status = 'active' "
            "AND r.status IN ('completed', 'partial_success') "
            "AND r.analysis_status IN ('completed', 'partial_success') "
            "AND r.fact_integrity_status = 'passed' "
            "ORDER BY r.completed_at DESC, r.id DESC LIMIT 1"
        ),
        {"pid": project_id},
    ).first()
    if run_row is None:
        return _new_target_token(project_id)
    run_id, run_created_at = run_row[0], run_row[1]

    target_row = bind.execute(
        sa.text(
            "SELECT b.id, b.brand_name FROM geo_brand b "
            "WHERE b.project_id = :pid AND b.brand_type = 'target' "
            f"AND b.is_deleted = {_bool_expr(False)} LIMIT 1"
        ),
        {"pid": project_id},
    ).first()
    if target_row is None:
        return _new_target_token(project_id)
    target_brand_id, target_name = target_row[0], target_row[1]

    rbs = bind.execute(
        sa.text(
            "SELECT configured_brand_id_snapshot, display_name_snapshot "
            "FROM geo_run_brand_scope WHERE run_id = :rid AND brand_role = 'target' "
            "ORDER BY id DESC LIMIT 1"
        ),
        {"rid": run_id},
    ).first()
    if rbs is None:
        return _new_target_token(project_id)
    if rbs[0] != target_brand_id:
        return _new_target_token(project_id)
    if _norm_brand_text(rbs[1] or "") != _norm_brand_text(target_name or ""):
        return _new_target_token(project_id)

    # 目标品牌 + 全部别名（含未启用/软删）的审计时间不得晚于 Run 创建时间
    audit_rows = bind.execute(
        sa.text(
            "SELECT b.created_at, b.updated_at, b.deleted_at FROM geo_brand b "
            "WHERE b.id = :bid "
            "UNION ALL "
            "SELECT a.created_at, a.updated_at, a.deleted_at FROM geo_brand_alias a "
            "WHERE a.brand_id = :bid"
        ),
        {"bid": target_brand_id},
    ).fetchall()
    if not audit_rows:
        return _new_target_token(project_id)
    for created_at, updated_at, deleted_at in audit_rows:
        for ts in (created_at, updated_at, deleted_at):
            if ts is None:
                # 审计字段缺失视为无法证明
                return _new_target_token(project_id)
            if run_created_at is not None and str(ts) > str(run_created_at):
                return _new_target_token(project_id)

    legacy = bind.execute(
        sa.text(
            "SELECT target_scope_version FROM geo_monitor_run WHERE id = :rid"
        ),
        {"rid": run_id},
    ).scalar_one_or_none()
    if not legacy:
        return _new_target_token(project_id)
    return legacy


def _backfill_prompt_definition_fingerprints(bind) -> None:
    """为每个项目的 active PromptSet 计算当前有效配置的定义指纹。

    输入与运行时 ``compute_definition_fingerprint`` 同口径：平台 =
    ``geo_monitor_project.default_platform_codes``；目标品牌 = 未删除
    target 行 + 启用别名；核心词 = 未删除行；问题 = 该 PromptSet 未删除
    Prompt 行（核心词业务键按 keyword 文本回映射，含软删行）。
    """
    rows = bind.execute(
        sa.text(
            "SELECT ps.id, ps.project_id FROM geo_prompt_set ps "
            f"WHERE ps.status = 'active' AND ps.is_deleted = {_bool_expr(False)}"
        )
    ).fetchall()
    for prompt_set_id, project_id in rows:
        project = bind.execute(
            sa.text(
                "SELECT default_platform_codes FROM geo_monitor_project WHERE id = :pid"
            ),
            {"pid": project_id},
        ).first()
        platform_codes = _load_json_column(project[0]) if project else []
        target = bind.execute(
            sa.text(
                "SELECT brand_name, official_domain, description FROM geo_brand "
                f"WHERE project_id = :pid AND brand_type = 'target' "
                f"AND is_deleted = {_bool_expr(False)} LIMIT 1"
            ),
            {"pid": project_id},
        ).first()
        if target is None:
            # 无目标品牌：无法构成完整定义，指纹保持 NULL（按已变化处理）
            continue
        aliases = bind.execute(
            sa.text(
                "SELECT alias_name FROM geo_brand_alias a "
                "JOIN geo_brand b ON b.id = a.brand_id "
                "WHERE b.project_id = :pid AND b.brand_type = 'target' "
                f"AND a.is_deleted = {_bool_expr(False)} AND a.enabled = {_bool_expr(True)} "
                "ORDER BY a.id"
            ),
            {"pid": project_id},
        ).scalars().all()
        target_payload = {
            "brand_name": (target[0] or "").strip(),
            "official_domain": (target[1] or "").strip() or None,
            "description": (target[2] or "").strip() or None,
            "brand_words": sorted({_norm_brand_text(a) for a in aliases if _norm_brand_text(a)}),
        }
        keywords = bind.execute(
            sa.text(
                "SELECT keyword, description, sort_order, enabled "
                f"FROM geo_core_keyword WHERE project_id = :pid "
                f"AND is_deleted = {_bool_expr(False)}"
            ),
            {"pid": project_id},
        ).fetchall()
        keywords_payload = sorted(
            (
                {
                    "keyword": (row[0] or "").strip(),
                    "description": (row[1] or "").strip() or None,
                    "sort_order": int(row[2] or 0),
                    "enabled": bool(row[3]),
                }
                for row in keywords
            ),
            key=lambda item: item["keyword"],
        )
        keyword_map = dict(
            bind.execute(
                sa.text(
                    "SELECT id, keyword FROM geo_core_keyword WHERE project_id = :pid"
                ),
                {"pid": project_id},
            ).fetchall()
        )
        prompts = bind.execute(
            sa.text(
                "SELECT prompt_code, prompt_text, prompt_type, core_keyword_id, "
                "sort_order FROM geo_prompt "
                f"WHERE prompt_set_id = :psid AND is_deleted = {_bool_expr(False)} "
                "ORDER BY sort_order, id"
            ),
            {"psid": prompt_set_id},
        ).fetchall()
        questions_payload = [
            {
                "prompt_code": (row[0] or "").strip(),
                "prompt_text": _norm_answer_text(row[1] or ""),
                "prompt_type": (row[2] or "").strip(),
                "core_keyword_key": (
                    (keyword_map.get(row[3]) or "").strip() if row[3] else None
                ),
                "sort_order": int(row[4] or 0),
            }
            for row in prompts
        ]
        fingerprint = migration_definition_fingerprint(
            platform_codes=platform_codes or [],
            target_payload=target_payload,
            keywords_payload=keywords_payload,
            questions_payload=questions_payload,
        )
        bind.execute(
            sa.text(
                "UPDATE geo_prompt_set SET definition_fingerprint = :fp WHERE id = :psid"
            ),
            {"fp": fingerprint, "psid": prompt_set_id},
        )


def _load_json_column(value):
    if value is None:
        return []
    if isinstance(value, list):
        return value
    try:
        parsed = json.loads(value)
        return parsed if isinstance(parsed, list) else []
    except (TypeError, ValueError):
        return []


def _upgrade_postgresql() -> None:
    if _is_offline():
        _emit_offline_sql()
        return

    bind = op.get_bind()
    draft_run_count = bind.execute(
        sa.text(
            "SELECT COUNT(*) FROM geo_monitor_run r "
            "JOIN geo_prompt_set p ON p.id = r.prompt_set_id "
            "WHERE p.status = 'draft'"
        )
    ).scalar_one()
    if draft_run_count:
        raise RuntimeError(
            f"geo_monitoring_0052 precheck failed: {draft_run_count} run(s) "
            "reference draft prompt sets; refusing to delete draft data"
        )

    op.add_column(
        "geo_prompt_set",
        sa.Column("definition_fingerprint", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "geo_monitor_project",
        sa.Column("target_scope_version", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "geo_monitor_run",
        sa.Column("target_scope_version", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "geo_brand",
        sa.Column(
            "activation_generation",
            sa.Integer(),
            server_default="1",
            nullable=True,
        ),
    )
    op.add_column(
        "geo_run_brand_scope",
        sa.Column("activation_generation_snapshot", sa.Integer(), nullable=True),
    )
    op.add_column(
        "geo_run_brand_scope",
        sa.Column(
            "match_aliases_snapshot",
            postgresql.JSONB(),
            nullable=True,
        ),
    )

    bind.execute(
        sa.text("UPDATE geo_brand SET activation_generation = 1 WHERE activation_generation IS NULL")
    )
    bind.execute(
        sa.text(
            "UPDATE geo_run_brand_scope SET activation_generation_snapshot = 1 "
            "WHERE is_configured AND activation_generation_snapshot IS NULL"
        )
    )
    bind.execute(
        sa.text(
            "UPDATE geo_monitor_run SET target_scope_version = "
            "CASE WHEN brand_scope_version IS NULL OR brand_scope_version = '' "
            "THEN 'legacy:missing:' || id::text "
            "ELSE 'legacy:' || brand_scope_version END "
            "WHERE target_scope_version IS NULL"
        )
    )
    projects = bind.execute(
        sa.text("SELECT id FROM geo_monitor_project")
    ).scalars().all()
    for project_id in projects:
        token = _resolve_project_target_token(bind, project_id)
        bind.execute(
            sa.text(
                "UPDATE geo_monitor_project SET target_scope_version = :token "
                "WHERE id = :pid"
            ),
            {"token": token, "pid": project_id},
        )
    _backfill_prompt_definition_fingerprints(bind)

    bind.execute(
        sa.text(
            "DELETE FROM geo_prompt WHERE prompt_set_id IN "
            "(SELECT id FROM geo_prompt_set WHERE status = 'draft')"
        )
    )
    bind.execute(sa.text("DELETE FROM geo_prompt_set WHERE status = 'draft'"))
    op.drop_index("ix_geo_project_draft_key_updated", table_name="geo_project_draft")
    op.drop_table("geo_project_draft")
    op.drop_column("geo_prompt_set", "schema_fingerprint")
    op.drop_column("geo_monitor_run", "brand_scope_version")
    op.drop_constraint(
        "ck_geo_prompt_set_status", "geo_prompt_set", type_="check"
    )
    op.create_check_constraint(
        "ck_geo_prompt_set_status", "geo_prompt_set", "status IN ('active', 'archived')"
    )
    op.create_check_constraint(
        "ck_geo_brand_activation_generation",
        "geo_brand",
        "activation_generation >= 1",
    )
    op.alter_column(
        "geo_brand",
        "activation_generation",
        existing_type=sa.Integer(),
        nullable=False,
    )
    _create_index_if_missing(
        "geo_run_brand_scope",
        "ix_geo_run_brand_scope_brand_generation_run",
        ["configured_brand_id_snapshot", "activation_generation_snapshot", "run_id"],
    )


def _emit_offline_sql() -> None:
    """离线 --sql 生成：DDL + 静态回填语句原样输出。

    数据依赖回填（项目 target token 保守继承、active PromptSet 定义指纹）
    依赖逐行计算，仅在线升级执行；离线脚本中对应列保持 NULL，由运行时
    按"已变化"处理（宁可保守切断，不可错误合并）。
    """
    op.add_column(
        "geo_prompt_set",
        sa.Column("definition_fingerprint", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "geo_monitor_project",
        sa.Column("target_scope_version", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "geo_monitor_run",
        sa.Column("target_scope_version", sa.String(length=64), nullable=True),
    )
    if _dialect_name() == "postgresql":
        op.add_column(
            "geo_brand",
            sa.Column(
                "activation_generation",
                sa.Integer(),
                server_default="1",
                nullable=True,
            ),
        )
        op.add_column(
            "geo_run_brand_scope",
            sa.Column("activation_generation_snapshot", sa.Integer(), nullable=True),
        )
        op.add_column(
            "geo_run_brand_scope",
            sa.Column("match_aliases_snapshot", postgresql.JSONB(), nullable=True),
        )
        op.execute(
            "UPDATE geo_brand SET activation_generation = 1 "
            "WHERE activation_generation IS NULL"
        )
        op.execute(
            "UPDATE geo_run_brand_scope SET activation_generation_snapshot = 1 "
            "WHERE is_configured AND activation_generation_snapshot IS NULL"
        )
        op.execute(
            "UPDATE geo_monitor_run SET target_scope_version = "
            "'legacy:' || brand_scope_version "
            "WHERE target_scope_version IS NULL AND brand_scope_version IS NOT NULL "
            "AND brand_scope_version <> ''"
        )
        op.execute(
            "UPDATE geo_monitor_run SET target_scope_version = "
            "'legacy:missing:' || id::text "
            "WHERE target_scope_version IS NULL"
        )
        op.execute(
            "DELETE FROM geo_prompt WHERE prompt_set_id IN "
            "(SELECT id FROM geo_prompt_set WHERE status = 'draft')"
        )
        op.execute("DELETE FROM geo_prompt_set WHERE status = 'draft'")
        op.drop_index(
            "ix_geo_project_draft_key_updated", table_name="geo_project_draft"
        )
        op.drop_table("geo_project_draft")
        op.drop_column("geo_prompt_set", "schema_fingerprint")
        op.drop_column("geo_monitor_run", "brand_scope_version")
        op.drop_constraint(
            "ck_geo_prompt_set_status", "geo_prompt_set", type_="check"
        )
        op.create_check_constraint(
            "ck_geo_prompt_set_status",
            "geo_prompt_set",
            "status IN ('active', 'archived')",
        )
        op.create_check_constraint(
            "ck_geo_brand_activation_generation",
            "geo_brand",
            "activation_generation >= 1",
        )
        op.alter_column(
            "geo_brand",
            "activation_generation",
            existing_type=sa.Integer(),
            nullable=False,
        )
        op.create_index(
            "ix_geo_run_brand_scope_brand_generation_run",
            "geo_run_brand_scope",
            ["configured_brand_id_snapshot", "activation_generation_snapshot", "run_id"],
        )
    else:
        # SQLite 离线生成不适用于本仓库全量迁移链（基线含 JSONB），
        # 这里只为单步生成提供与在线路径同形的静态语句。
        raise RuntimeError(
            "offline --sql for geo_monitoring_0052 supports the PostgreSQL "
            "dialect only (repo baseline uses JSONB)"
        )


def upgrade() -> None:
    if _dialect_name() == "postgresql":
        _upgrade_postgresql()
    else:
        _upgrade_sqlite_or_common()


def downgrade() -> None:
    raise RuntimeError(
        "geo_monitoring_0052 is a destructive shrink migration: no automatic "
        "downgrade; restore the pre-release database backup and deploy the "
        "matching previous application version instead"
    )
