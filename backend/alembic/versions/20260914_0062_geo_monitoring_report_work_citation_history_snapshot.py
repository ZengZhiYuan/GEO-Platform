"""geo_monitoring: 周报 2.6 全部追踪文章历史引用的内部冻结快照列。

Revision ID: geo_monitoring_0062
Revises: geo_monitoring_0061
Create Date: 2026-09-14

为 ``geo_report`` 新增两个可空列（仅 ``competitive_periodic_v2`` 周报写入）：

- ``report_work_citation_history_snapshot``：2.6 完整结构化冻结事实（逐作品
  ``[TrackedWork.created_at, period_end)`` 的引用聚合、完整文章 URL 与完整问题文本）；
- ``report_work_citation_history_hash``：该快照规范 JSON 的 SHA-256（重试与强制
  再生的复用判据）。

设计约束：

- 该快照**不得**放入 ``data_scope_snapshot``（后者由普通报告列表/详情 API 直接返回），
  也不进入 ``report_llm_input_snapshot``、日志或错误详情；
- 历史已完成报告没有该快照，不回填、不扫描生产作品事实，保持 ``NULL``；
- 迁移只新增两个可空列，升级期间不需要停写作品引用事实；应用回滚到旧版本时新列被
  忽略，默认不 downgrade 数据库；
- downgrade 只删除这两列，不删除任何已经生成并上传的 PDF。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision = "geo_monitoring_0062"
down_revision = "geo_monitoring_0061"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE_NAME = "geo_report"


def upgrade() -> None:
    op.add_column(
        TABLE_NAME,
        sa.Column("report_work_citation_history_snapshot", sa.JSON(), nullable=True),
    )
    op.add_column(
        TABLE_NAME,
        sa.Column("report_work_citation_history_hash", sa.String(length=64), nullable=True),
    )


def downgrade() -> None:
    op.drop_column(TABLE_NAME, "report_work_citation_history_hash")
    op.drop_column(TABLE_NAME, "report_work_citation_history_snapshot")
