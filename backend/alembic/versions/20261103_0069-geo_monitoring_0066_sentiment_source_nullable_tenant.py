"""允许未启用租户的项目保存评价词引用关联。

Revision ID: geo_monitoring_0066
Revises: geo_monitoring_0065
"""

import sqlalchemy as sa
from alembic import op

revision = "geo_monitoring_0066"
down_revision = "geo_monitoring_0065"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("geo_brand_sentiment_phrase_citation") as batch_op:
        batch_op.alter_column("tenant_id", existing_type=sa.BigInteger(), nullable=True)


def downgrade() -> None:
    raise RuntimeError(
        "geo_monitoring_0066 can contain links with NULL tenant_id; "
        "restore the pre-release database backup to downgrade."
    )
