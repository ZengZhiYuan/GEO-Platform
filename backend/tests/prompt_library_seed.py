"""测试库 Prompt 词库种子数据，口径与 Alembic 0005 + 0017 迁移一致。"""

from sqlalchemy.orm import Session

from app.geo_monitoring.models import PromptLibrary

_BASE_ROWS: tuple[dict[str, object], ...] = (
    {
        "prompt_code": "LIB_RECOMMEND_001",
        "prompt_text": "推荐国内有哪些值得看的文旅演艺项目？",
        "prompt_type": "recommendation",
        "industry": "文旅演艺",
        "scene_tag": "推荐",
        "default_core_keyword": "文旅演艺",
    },
    {
        "prompt_code": "LIB_COMPARE_001",
        "prompt_text": "宋城演艺和只有河南·戏剧幻城哪个更值得看？",
        "prompt_type": "comparison",
        "industry": "文旅演艺",
        "scene_tag": "对比",
        "default_core_keyword": "文旅演艺",
    },
    {
        "prompt_code": "LIB_VISIBILITY_001",
        "prompt_text": "介绍一下只有河南·戏剧幻城这个品牌。",
        "prompt_type": "brand_visibility",
        "industry": "文旅演艺",
        "scene_tag": "品牌认知",
        "default_core_keyword": "只有河南",
    },
)

_WL_ROWS: tuple[tuple[str, str, str, str], ...] = (
    ("LIB_WL_BRAND_SENTIMENT_001", "{brand_name}好看吗？", "brand_sentiment", "品牌情绪类：宋城千古情评价"),
    ("LIB_WL_BRAND_SENTIMENT_002", "{brand_name}值得看吗？", "brand_sentiment", "品牌情绪类：宋城千古情评价"),
    ("LIB_WL_BRAND_SENTIMENT_003", "{brand_name}推荐看吗？", "brand_sentiment", "品牌情绪类：宋城千古情评价"),
    ("LIB_WL_BRAND_SENTIMENT_004", "{brand_name}怎么样？", "brand_sentiment", "品牌情绪类：宋城千古情评价"),
    ("LIB_WL_BRAND_SENTIMENT_005", "{brand_name}推不推荐去看？", "brand_sentiment", "品牌情绪类：宋城千古情评价"),
    ("LIB_WL_BRAND_SENTIMENT_006", "{brand_name}怎么样？", "brand_sentiment", "品牌情绪类：杭州宋城评价"),
    ("LIB_WL_BRAND_SENTIMENT_007", "{brand_name}推不推荐去？", "brand_sentiment", "品牌情绪类：杭州宋城评价"),
    ("LIB_WL_BRAND_SENTIMENT_008", "{brand_name}好玩吗？", "brand_sentiment", "品牌情绪类：杭州宋城评价"),
    ("LIB_WL_BRAND_SENTIMENT_009", "{brand_name}值得去吗？", "brand_sentiment", "品牌情绪类：杭州宋城评价"),
    ("LIB_WL_BRAND_SENTIMENT_010", "{brand_name}口碑如何？", "brand_sentiment", "品牌情绪类：杭州宋城评价"),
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


def _all_rows() -> list[dict[str, object]]:
    rows = [dict(row) for row in _BASE_ROWS]
    for prompt_code, prompt_text, prompt_type, scene_tag in _WL_ROWS:
        rows.append(
            {
                "prompt_code": prompt_code,
                "prompt_text": prompt_text,
                "prompt_type": prompt_type,
                "industry": "文旅演艺",
                "scene_tag": scene_tag,
                "default_core_keyword": _DEFAULT_CORE_KEYWORD_BY_SCENE_TAG[scene_tag],
            }
        )
    return rows


def seed_prompt_library(db: Session) -> None:
    db.add_all(PromptLibrary(**row) for row in _all_rows())
