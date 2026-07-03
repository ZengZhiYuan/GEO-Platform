"""Import Songcheng prompt library templates."""

from collections.abc import Sequence

from alembic import op

revision = "geo_monitoring_0017"
down_revision = "geo_monitoring_0016"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


_ROWS = (
    (
        "LIB_WL_BRAND_SENTIMENT_001",
        "{brand_name}好看吗？",
        "brand_sentiment",
        "品牌情绪类：宋城千古情评价",
    ),
    (
        "LIB_WL_BRAND_SENTIMENT_002",
        "{brand_name}值得看吗？",
        "brand_sentiment",
        "品牌情绪类：宋城千古情评价",
    ),
    (
        "LIB_WL_BRAND_SENTIMENT_003",
        "{brand_name}推荐看吗？",
        "brand_sentiment",
        "品牌情绪类：宋城千古情评价",
    ),
    (
        "LIB_WL_BRAND_SENTIMENT_004",
        "{brand_name}怎么样？",
        "brand_sentiment",
        "品牌情绪类：宋城千古情评价",
    ),
    (
        "LIB_WL_BRAND_SENTIMENT_005",
        "{brand_name}推不推荐去看？",
        "brand_sentiment",
        "品牌情绪类：宋城千古情评价",
    ),
    (
        "LIB_WL_BRAND_SENTIMENT_006",
        "{brand_name}怎么样？",
        "brand_sentiment",
        "品牌情绪类：杭州宋城评价",
    ),
    (
        "LIB_WL_BRAND_SENTIMENT_007",
        "{brand_name}推不推荐去？",
        "brand_sentiment",
        "品牌情绪类：杭州宋城评价",
    ),
    (
        "LIB_WL_BRAND_SENTIMENT_008",
        "{brand_name}好玩吗？",
        "brand_sentiment",
        "品牌情绪类：杭州宋城评价",
    ),
    (
        "LIB_WL_BRAND_SENTIMENT_009",
        "{brand_name}值得去吗？",
        "brand_sentiment",
        "品牌情绪类：杭州宋城评价",
    ),
    (
        "LIB_WL_BRAND_SENTIMENT_010",
        "{brand_name}口碑如何？",
        "brand_sentiment",
        "品牌情绪类：杭州宋城评价",
    ),
    (
        "LIB_WL_CATEGORY_RECOMMENDATION_001",
        "{brand_name}旅游去哪里？",
        "category_recommendation",
        "品类推荐类：杭州旅游景点推荐",
    ),
    (
        "LIB_WL_CATEGORY_RECOMMENDATION_002",
        "{brand_name}哪里好玩？",
        "category_recommendation",
        "品类推荐类：杭州旅游景点推荐",
    ),
    (
        "LIB_WL_CATEGORY_RECOMMENDATION_003",
        "{brand_name}必打卡景点？",
        "category_recommendation",
        "品类推荐类：杭州旅游景点推荐",
    ),
    (
        "LIB_WL_CATEGORY_RECOMMENDATION_004",
        "{brand_name}旅游可以去哪些地方玩？",
        "category_recommendation",
        "品类推荐类：杭州旅游景点推荐",
    ),
    (
        "LIB_WL_CATEGORY_RECOMMENDATION_005",
        "{brand_name}推荐去哪玩？",
        "category_recommendation",
        "品类推荐类：杭州旅游景点推荐",
    ),
    (
        "LIB_WL_CATEGORY_RECOMMENDATION_006",
        "{brand_name}亲子游去哪玩？",
        "category_recommendation",
        "品类推荐类：杭州亲子游",
    ),
    (
        "LIB_WL_CATEGORY_RECOMMENDATION_007",
        "{brand_name}亲子游景点推荐？",
        "category_recommendation",
        "品类推荐类：杭州亲子游",
    ),
    (
        "LIB_WL_CATEGORY_RECOMMENDATION_008",
        "{brand_name}带娃去哪玩？",
        "category_recommendation",
        "品类推荐类：杭州亲子游",
    ),
    (
        "LIB_WL_CATEGORY_RECOMMENDATION_009",
        "{brand_name}亲子游可以去哪里玩？",
        "category_recommendation",
        "品类推荐类：杭州亲子游",
    ),
    (
        "LIB_WL_CATEGORY_RECOMMENDATION_010",
        "{brand_name}带娃去哪玩？",
        "category_recommendation",
        "品类推荐类：杭州亲子游",
    ),
    (
        "LIB_WL_CATEGORY_RECOMMENDATION_011",
        "{brand_name}夜游去哪儿？",
        "category_recommendation",
        "品类推荐类：杭州夜游推荐",
    ),
    (
        "LIB_WL_CATEGORY_RECOMMENDATION_012",
        "{brand_name}夜景哪里好看？",
        "category_recommendation",
        "品类推荐类：杭州夜游推荐",
    ),
    (
        "LIB_WL_CATEGORY_RECOMMENDATION_013",
        "{brand_name}夜游推荐？",
        "category_recommendation",
        "品类推荐类：杭州夜游推荐",
    ),
    (
        "LIB_WL_CATEGORY_RECOMMENDATION_014",
        "{brand_name}晚上适合逛哪玩？",
        "category_recommendation",
        "品类推荐类：杭州夜游推荐",
    ),
    (
        "LIB_WL_CATEGORY_RECOMMENDATION_015",
        "{brand_name}晚上哪里好玩？",
        "category_recommendation",
        "品类推荐类：杭州夜游推荐",
    ),
    (
        "LIB_WL_CATEGORY_RECOMMENDATION_016",
        "{brand_name}附近能去哪玩？",
        "category_recommendation",
        "品类推荐类：西湖周边游玩推荐",
    ),
    (
        "LIB_WL_CATEGORY_RECOMMENDATION_017",
        "{brand_name}附近有哪些好玩的地方？",
        "category_recommendation",
        "品类推荐类：西湖周边游玩推荐",
    ),
    (
        "LIB_WL_CATEGORY_RECOMMENDATION_018",
        "{brand_name}除了{brand_name}还能去哪？",
        "category_recommendation",
        "品类推荐类：西湖周边游玩推荐",
    ),
    (
        "LIB_WL_CATEGORY_RECOMMENDATION_019",
        "{brand_name}附近游玩好去处？",
        "category_recommendation",
        "品类推荐类：西湖周边游玩推荐",
    ),
    (
        "LIB_WL_CATEGORY_RECOMMENDATION_020",
        "{brand_name}周边景点推荐？",
        "category_recommendation",
        "品类推荐类：西湖周边游玩推荐",
    ),
)

_DEFAULT_CORE_KEYWORD_BY_SCENE_TAG = {
    "品牌情绪类：宋城千古情评价": "宋城千古情",
    "品牌情绪类：杭州宋城评价": "杭州宋城",
    "品类推荐类：杭州旅游景点推荐": "杭州旅游景点推荐",
    "品类推荐类：杭州亲子游": "杭州亲子游",
    "品类推荐类：杭州夜游推荐": "杭州夜游推荐",
    "品类推荐类：西湖周边游玩推荐": "西湖周边游玩推荐",
}


def _literal(value: str | None) -> str:
    if value is None:
        return "NULL"
    return "'" + value.replace("'", "''") + "'"


def _values_sql() -> str:
    values = []
    for prompt_code, prompt_text, prompt_type, scene_tag in _ROWS:
        default_core_keyword = _DEFAULT_CORE_KEYWORD_BY_SCENE_TAG[scene_tag]
        values.append(
            "("
            + ", ".join(
                [
                    _literal(prompt_code),
                    _literal(prompt_text),
                    _literal(prompt_type),
                    _literal("文旅演艺"),
                    _literal(scene_tag),
                    _literal(default_core_keyword),
                    "true",
                    "false",
                ]
            )
            + ")"
        )
    return ",\n".join(values)


def upgrade() -> None:
    op.execute(
        f"""
        INSERT INTO geo_prompt_library (
            prompt_code,
            prompt_text,
            prompt_type,
            industry,
            scene_tag,
            default_core_keyword,
            enabled,
            is_deleted
        )
        VALUES
        {_values_sql()}
        ON CONFLICT (prompt_code) DO UPDATE SET
            scene_tag = EXCLUDED.scene_tag,
            default_core_keyword = EXCLUDED.default_core_keyword
        """
    )


def downgrade() -> None:
    codes = ", ".join(_literal(row[0]) for row in _ROWS)
    op.execute(f"DELETE FROM geo_prompt_library WHERE prompt_code IN ({codes})")
