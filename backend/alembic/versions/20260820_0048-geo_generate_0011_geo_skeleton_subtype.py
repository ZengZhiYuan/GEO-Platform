"""geo_generate: 骨架二级分类（正文缓存表与叶子类型列）。

Revision ID: geo_generate_0011
Revises: geo_monitoring_0046
Create Date: 2026-08-20

- geo_skeleton_analysis_run 新增 url_fetch_succeeded / url_fetch_failed
  （NOT NULL DEFAULT 0），计数器 ck 改为 fetch/classified 两段口径：
  fetch 计数 ≤ url_total，classified 计数 ≤ fetch_succeeded
  ；历史 run 的旧链路不记录正文抓取结果，升级时兼容映射为
  url_fetch_succeeded=url_total、url_fetch_failed=0
 ；online 升级若存在 pending/running 骨架 run 则拒绝
- geo_skeleton_url_classification 新增 article_subtype_code（NULL）与
  content_id（NULL，逻辑关联正文缓存行，无外键）；fetch_status ck 扩
  'failed'；新增 ix(...project_id, url_hash, classification_prompt_version)
- 新建 geo_skeleton_url_content 正文缓存表：project × url_hash 唯一，
  不做物理/逻辑删除（TTL 仅读取复用时判定），过期由下次重抓 upsert 覆盖
- geo_skeleton_task 新增 article_subtype_code（NOT NULL DEFAULT ''），
  ck 改写（classification 要求两类型列空、combo 要求一级非空）；combo
  唯一索引改为四列 (run_id, normalized_domain, article_type_code,
  article_subtype_code)（部分索引条件不变）
- geo_skeleton_article_guide 新增冗余 article_type_code / article_subtype_code
  （写入时从 task 推导，与 run_id 冗余同模式）：online 升级先以可空列添加
  article_type_code，按 skeleton_task_id 从 task 回填后收紧 NOT NULL，
  残留 NULL（无匹配 task）时 fail-fast；新增 (run_id, article_type_code,
  article_subtype_code) 索引
- offline --sql 只输出 DDL，不读取 guide 回填计数

downgrade 反向删除全部新增列、索引、ck 与新表。
"""

import logging
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

logger = logging.getLogger("alembic.runtime.migration")

revision = "geo_generate_0011"
down_revision = "geo_monitoring_0046"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# 与 geo_generate/models.py 的 JSON_VALUE（JSONB / SQLite JSON 变体）保持一致
JSON_VALUE = postgresql.JSONB().with_variant(sa.JSON(), "sqlite")

_OLD_RUN_COUNTERS_CK = "ck_geo_skeleton_analysis_run_counters"
_NEW_RUN_COUNTERS_CK = "ck_geo_skeleton_analysis_run_counters"
_OLD_FETCH_STATUS_CK = "ck_geo_skeleton_url_classification_fetch_status"
_OLD_TASK_TYPE_CK = "ck_geo_skeleton_task_article_type_by_kind"
_OLD_COMBO_UNIQUE = "uq_geo_skeleton_task_combo_domain_type"

_BACKFILL_RUN_FETCH_COUNTERS = """
    UPDATE geo_skeleton_analysis_run
    SET url_fetch_succeeded = url_total,
        url_fetch_failed = 0
"""

_BACKFILL_GUIDE_TYPE = """
    UPDATE geo_skeleton_article_guide AS g
    SET article_type_code = (
        SELECT t.article_type_code FROM geo_skeleton_task t
        WHERE t.id = g.skeleton_task_id
    )
"""

_ORPHAN_GUIDE_TYPE_COUNT = """
    SELECT COUNT(*) FROM geo_skeleton_article_guide WHERE article_type_code IS NULL
"""


def _refuse_in_progress_runs() -> None:
    """online 拒绝旧 Worker 仍可能写入旧计数口径的非终态 run。"""
    context = op.get_context()
    if context.as_sql:
        context.impl.static_output(
            "-- geo_generate_0011 skips pending/running run guard in offline "
            "SQL mode; run this migration online to enforce it."
        )
        return

    count = int(
        op.get_bind()
        .execute(
            sa.text(
                "SELECT COUNT(*) FROM geo_skeleton_analysis_run "
                "WHERE is_deleted = :not_deleted "
                "AND status IN ('pending', 'running')"
            ),
            {"not_deleted": False},
        )
        .scalar()
        or 0
    )
    if count:
        raise RuntimeError(
            f"geo_generate_0011 拒绝升级：存在 {count} 条 pending/running "
            "骨架分析 run。请先停止旧消费者并等待非终态 run 结束。"
        )


def _backfill_guide_type() -> None:
    """online：按 skeleton_task_id 回填 guide 叶子类型，孤儿行 fail-fast。

    孤儿指 skeleton_task_id 无法匹配任何 task 或对应 task 无一级 code 的
    guide 行；0009 已物理删除孤儿，残留即数据异常，必须人工介入。
    offline --sql 不读查询结果，回填不进入离线 DDL 输出。
    """
    context = op.get_context()
    if context.as_sql:
        context.impl.static_output(
            "-- geo_generate_0011 skips guide article_type_code backfill in "
            "offline SQL mode; run this migration online to apply it."
        )
        return

    bind = op.get_bind()
    total = int(
        bind.execute(
            sa.text("SELECT COUNT(*) FROM geo_skeleton_article_guide")
        ).scalar_one()
    )
    if total == 0:
        return

    bind.execute(sa.text(_BACKFILL_GUIDE_TYPE))
    orphan_count = int(bind.execute(sa.text(_ORPHAN_GUIDE_TYPE_COUNT)).scalar_one())
    if orphan_count:
        raise RuntimeError(
            f"geo_generate_0011: {orphan_count} guide rows have no matching "
            "skeleton task with article_type_code; investigate before re-running."
        )


def upgrade() -> None:
    _refuse_in_progress_runs()

    # 1) run 计数器：先加列并兼容回填历史口径，再整体替换 ck
    op.add_column(
        "geo_skeleton_analysis_run",
        sa.Column(
            "url_fetch_succeeded", sa.Integer(), server_default="0", nullable=False
        ),
    )
    op.add_column(
        "geo_skeleton_analysis_run",
        sa.Column("url_fetch_failed", sa.Integer(), server_default="0", nullable=False),
    )
    # 旧链路没有独立抓取阶段，不能把历史分类失败误记为 fetch_failed；
    # 将旧 url_total 视作已进入旧分类输入，保留原分类计数的业务含义。
    op.execute(sa.text(_BACKFILL_RUN_FETCH_COUNTERS))
    op.drop_constraint(_OLD_RUN_COUNTERS_CK, "geo_skeleton_analysis_run", type_="check")
    op.create_check_constraint(
        _NEW_RUN_COUNTERS_CK,
        "geo_skeleton_analysis_run",
        "source_count >= 0 AND url_total >= 0"
        " AND url_fetch_succeeded >= 0 AND url_fetch_failed >= 0"
        " AND url_fetch_succeeded + url_fetch_failed <= url_total"
        " AND url_classified >= 0 AND url_classification_failed >= 0"
        " AND url_classified + url_classification_failed <= url_fetch_succeeded"
        " AND combo_total >= 0 AND combo_succeeded >= 0"
        " AND combo_skipped >= 0 AND combo_failed >= 0"
        " AND combo_succeeded + combo_skipped + combo_failed <= combo_total",
    )

    # 2) 分类明细：二级列 + 内容关联列 + fetch_status 扩 failed + 复用索引
    op.add_column(
        "geo_skeleton_url_classification",
        sa.Column("article_subtype_code", sa.String(64), nullable=True),
    )
    op.add_column(
        "geo_skeleton_url_classification",
        sa.Column("content_id", sa.BigInteger(), nullable=True),
    )
    op.drop_constraint(
        _OLD_FETCH_STATUS_CK, "geo_skeleton_url_classification", type_="check"
    )
    op.create_check_constraint(
        "ck_geo_skeleton_url_classification_fetch_status",
        "geo_skeleton_url_classification",
        "fetch_status IN ('not_attempted','succeeded','failed','skipped')",
    )
    op.create_index(
        "ix_geo_skeleton_url_classification_reuse",
        "geo_skeleton_url_classification",
        ["project_id", "url_hash", "classification_prompt_version"],
    )

    # 3) 新建正文缓存表（公共审计字段与模型基类一致）
    op.create_table(
        "geo_skeleton_url_content",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "is_deleted", sa.Boolean(), server_default=sa.false(), nullable=False
        ),
        sa.Column("tenant_id", sa.BigInteger(), nullable=True),
        sa.Column("created_by", sa.BigInteger(), nullable=True),
        sa.Column("updated_by", sa.BigInteger(), nullable=True),
        sa.Column("project_id", sa.BigInteger(), nullable=False),
        sa.Column("url_hash", sa.String(64), nullable=False),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("normalized_url", sa.Text(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("content_chars", sa.Integer(), nullable=False),
        sa.Column("fetch_method", sa.String(20), nullable=False),
        sa.Column("source_run_id", sa.BigInteger(), nullable=False),
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            "project_id",
            "url_hash",
            name="uq_geo_skeleton_url_content_project_url_hash",
        ),
    )

    # 4) task：二级列（NOT NULL DEFAULT ''）+ ck 改写 + combo 唯一索引四列版
    op.add_column(
        "geo_skeleton_task",
        sa.Column(
            "article_subtype_code", sa.String(64), server_default="", nullable=False
        ),
    )
    op.drop_constraint(_OLD_TASK_TYPE_CK, "geo_skeleton_task", type_="check")
    op.create_check_constraint(
        "ck_geo_skeleton_task_article_type_by_kind",
        "geo_skeleton_task",
        "(kind = 'classification' AND article_type_code IS NULL AND"
        " article_subtype_code = '')"
        " OR (kind = 'combo' AND article_type_code IS NOT NULL)",
    )
    op.drop_index(_OLD_COMBO_UNIQUE, table_name="geo_skeleton_task")
    op.create_index(
        _OLD_COMBO_UNIQUE,
        "geo_skeleton_task",
        ["run_id", "normalized_domain", "article_type_code", "article_subtype_code"],
        unique=True,
        postgresql_where=sa.text("kind = 'combo' AND is_deleted = false"),
        sqlite_where=sa.text("kind = 'combo' AND is_deleted = 0"),
    )

    # 5) guide：冗余叶子类型列（先可空回填再收紧）+ 叶子类型索引
    op.add_column(
        "geo_skeleton_article_guide",
        sa.Column("article_type_code", sa.String(64), nullable=True),
    )
    op.add_column(
        "geo_skeleton_article_guide",
        sa.Column(
            "article_subtype_code", sa.String(64), server_default="", nullable=False
        ),
    )
    _backfill_guide_type()
    with op.batch_alter_table("geo_skeleton_article_guide") as batch_op:
        batch_op.alter_column("article_type_code", nullable=False)
        batch_op.create_index(
            "ix_geo_skeleton_article_guide_run_leaf_type",
            ["run_id", "article_type_code", "article_subtype_code"],
        )


def downgrade() -> None:
    with op.batch_alter_table("geo_skeleton_article_guide") as batch_op:
        batch_op.drop_index("ix_geo_skeleton_article_guide_run_leaf_type")
        batch_op.drop_column("article_subtype_code")
        batch_op.drop_column("article_type_code")

    op.drop_index(_OLD_COMBO_UNIQUE, table_name="geo_skeleton_task")
    op.create_index(
        _OLD_COMBO_UNIQUE,
        "geo_skeleton_task",
        ["run_id", "normalized_domain", "article_type_code"],
        unique=True,
        postgresql_where=sa.text("kind = 'combo' AND is_deleted = false"),
        sqlite_where=sa.text("kind = 'combo' AND is_deleted = 0"),
    )
    op.drop_constraint(
        "ck_geo_skeleton_task_article_type_by_kind", "geo_skeleton_task", type_="check"
    )
    op.create_check_constraint(
        "ck_geo_skeleton_task_article_type_by_kind",
        "geo_skeleton_task",
        "(kind = 'classification' AND article_type_code IS NULL)"
        " OR (kind = 'combo' AND article_type_code IS NOT NULL)",
    )
    op.drop_column("geo_skeleton_task", "article_subtype_code")

    op.drop_table("geo_skeleton_url_content")

    op.drop_index(
        "ix_geo_skeleton_url_classification_reuse",
        table_name="geo_skeleton_url_classification",
    )
    op.drop_constraint(
        "ck_geo_skeleton_url_classification_fetch_status",
        "geo_skeleton_url_classification",
        type_="check",
    )
    op.create_check_constraint(
        "ck_geo_skeleton_url_classification_fetch_status",
        "geo_skeleton_url_classification",
        "fetch_status IN ('not_attempted','succeeded','skipped')",
    )
    op.drop_column("geo_skeleton_url_classification", "content_id")
    op.drop_column("geo_skeleton_url_classification", "article_subtype_code")

    op.drop_constraint(
        "ck_geo_skeleton_analysis_run_counters",
        "geo_skeleton_analysis_run",
        type_="check",
    )
    op.create_check_constraint(
        "ck_geo_skeleton_analysis_run_counters",
        "geo_skeleton_analysis_run",
        "source_count >= 0 AND url_total >= 0 AND url_classified >= 0"
        " AND url_classification_failed >= 0"
        " AND url_classified + url_classification_failed <= url_total"
        " AND combo_total >= 0 AND combo_succeeded >= 0"
        " AND combo_skipped >= 0 AND combo_failed >= 0"
        " AND combo_succeeded + combo_skipped + combo_failed <= combo_total",
    )
    op.drop_column("geo_skeleton_analysis_run", "url_fetch_failed")
    op.drop_column("geo_skeleton_analysis_run", "url_fetch_succeeded")
