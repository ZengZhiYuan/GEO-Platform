"""Adjust website source_type enum to new 8-class taxonomy."""

from collections.abc import Sequence

from alembic import op

revision = "geo_monitoring_0023"
down_revision = "geo_monitoring_0022"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 网站类型枚举口径变更：旧 8 类 → 新 8 类。配合分类器版本升级
    # (domain-source-type-v1.1.0) 清空全局缓存，新 Run 将按新口径重新分类。
    op.execute("DELETE FROM geo_domain_source_type")
    op.drop_constraint(
        "ck_geo_domain_source_type_source_type",
        "geo_domain_source_type",
        type_="check",
    )
    op.create_check_constraint(
        "ck_geo_domain_source_type_source_type",
        "geo_domain_source_type",
        "source_type IN ('ota_travel', 'government_official', 'enterprise_official', "
        "'news_media', 'content_social', 'local_life', 'encyclopedia_qa', 'other')",
    )


def downgrade() -> None:
    op.drop_constraint(
        "ck_geo_domain_source_type_source_type",
        "geo_domain_source_type",
        type_="check",
    )
    op.create_check_constraint(
        "ck_geo_domain_source_type_source_type",
        "geo_domain_source_type",
        "source_type IN ('official_site', 'industry_vertical', "
        "'authority_media', 'social_forum', 'video_platform', "
        "'ecommerce_ota', 'encyclopedia', 'other')",
    )
