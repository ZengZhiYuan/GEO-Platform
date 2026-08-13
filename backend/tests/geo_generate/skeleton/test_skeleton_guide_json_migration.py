"""SkeletonArticleGuide guide_json / llm_input_url_ids 迁移专项测试。

通过文件内容断言验证迁移链与列定义（与 test_migration_baseline 一致），
避免重库成本。历史行语义：仅 add_column，无数据回填、无 server_default、
无索引/约束变更。
"""

from pathlib import Path

VERSIONS_DIR = Path(__file__).parents[3] / "alembic" / "versions"
SKELETON_GUIDE_JSON_NAME = (
    "20260813_0044-geo_generate_0007_skeleton_article_guide_json.py"
)


def test_skeleton_guide_json_migration_chain():
    migration = (VERSIONS_DIR / SKELETON_GUIDE_JSON_NAME).read_text(
        encoding="utf-8"
    )

    assert 'revision = "geo_generate_0007"' in migration
    assert 'down_revision = "geo_monitoring_0042"' in migration


def test_skeleton_guide_json_migration_adds_json_columns_without_backfill():
    migration = (VERSIONS_DIR / SKELETON_GUIDE_JSON_NAME).read_text(
        encoding="utf-8"
    )

    assert '"geo_skeleton_article_guide"' in migration
    assert 'sa.Column("guide_json", JSON_VALUE, nullable=True)' in migration
    assert 'sa.Column("llm_input_url_ids", JSON_VALUE, nullable=True)' in migration
    assert 'op.drop_column("geo_skeleton_article_guide", "guide_json")' in migration
    assert (
        'op.drop_column("geo_skeleton_article_guide", "llm_input_url_ids")'
        in migration
    )
    # 仅 add_column：无数据回填、无 server_default、无索引/约束变更
    assert migration.count("op.add_column") == 2
    assert migration.count("op.drop_column") == 2
    assert "op.execute" not in migration
    assert "server_default" not in migration
    assert "op.create_index" not in migration
    assert "op.create_table" not in migration
    assert "op.drop_table" not in migration
