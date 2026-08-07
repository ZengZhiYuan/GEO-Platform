"""geo_generate: add used to brand material status CHECK.

Revision ID: geo_generate_0003
Revises: geo_generate_0002
Create Date: 2026-08-07

只改约束、不改数据：
- ck_geo_brand_material_status 增加 status='used'
"""

from collections.abc import Sequence

from alembic import op

revision = "geo_generate_0003"
down_revision = "geo_generate_0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_constraint("ck_geo_brand_material_status", "geo_brand_material", type_="check")
    op.create_check_constraint(
        "ck_geo_brand_material_status",
        "geo_brand_material",
        "status IN ('pending','parsing','ready','used','parse_failed',"
        "'deleting','deleted','deletion_failed')",
    )


def downgrade() -> None:
    # 若库中存在 status='used' 的行，PostgreSQL 重建不含 used 的 CHECK 会失败。
    # 需先将 used 归并回 ready（不静默改数据），再执行 downgrade。
    op.drop_constraint("ck_geo_brand_material_status", "geo_brand_material", type_="check")
    op.create_check_constraint(
        "ck_geo_brand_material_status",
        "geo_brand_material",
        "status IN ('pending','parsing','ready','parse_failed',"
        "'deleting','deleted','deletion_failed')",
    )
