def test_core_keyword_crud(client, project_id):
    create = client.post(
        f"/api/geo-monitoring/projects/{project_id}/core-keywords",
        json={"keyword": "文旅演艺", "sort_order": 1},
    ).json()
    assert create["code"] == 0
    keyword_id = create["data"]["id"]

    listed = client.get(
        f"/api/geo-monitoring/projects/{project_id}/core-keywords"
    ).json()
    assert listed["code"] == 0
    assert listed["data"]["total"] == 1
    assert listed["data"]["items"][0]["keyword"] == "文旅演艺"

    updated = client.put(
        f"/api/geo-monitoring/core-keywords/{keyword_id}",
        json={"keyword": "沉浸式演艺", "sort_order": 2},
    ).json()
    assert updated["code"] == 0
    assert updated["data"]["keyword"] == "沉浸式演艺"

    duplicate = client.post(
        f"/api/geo-monitoring/projects/{project_id}/core-keywords",
        json={"keyword": "沉浸式演艺"},
    ).json()
    assert duplicate["code"] == 40024

    deleted = client.delete(
        f"/api/geo-monitoring/core-keywords/{keyword_id}"
    ).json()
    assert deleted["code"] == 0


def test_prompt_library_list(client):
    response = client.get("/api/geo-monitoring/prompt-library").json()
    assert response["code"] == 0
    assert response["data"]["total"] >= 1
    assert any(item.get("prompt_text") for item in response["data"]["items"])
    imported = {
        item["prompt_code"]: item for item in response["data"]["items"]
    }
    assert (
        imported["LIB_WL_BRAND_SENTIMENT_001"]["prompt_text"]
        == "{brand_name}好看吗？"
    )
    assert (
        imported["LIB_WL_CATEGORY_RECOMMENDATION_001"]["prompt_text"]
        == "{brand_name}旅游去哪里？"
    )
    assert imported["LIB_WL_BRAND_SENTIMENT_001"]["prompt_type"] == "brand_sentiment"
    assert (
        imported["LIB_WL_BRAND_SENTIMENT_001"]["default_core_keyword"]
        == "宋城千古情"
    )
    assert (
        imported["LIB_WL_BRAND_SENTIMENT_006"]["default_core_keyword"]
        == "杭州宋城"
    )
    assert (
        imported["LIB_WL_CATEGORY_RECOMMENDATION_001"]["prompt_type"]
        == "category_recommendation"
    )
    assert (
        imported["LIB_WL_CATEGORY_RECOMMENDATION_001"]["default_core_keyword"]
        == "杭州旅游景点推荐"
    )
    assert (
        imported["LIB_WL_CATEGORY_RECOMMENDATION_006"]["default_core_keyword"]
        == "杭州亲子游"
    )
    assert (
        imported["LIB_WL_CATEGORY_RECOMMENDATION_011"]["default_core_keyword"]
        == "杭州夜游推荐"
    )
    assert (
        imported["LIB_WL_CATEGORY_RECOMMENDATION_016"]["default_core_keyword"]
        == "西湖周边游玩推荐"
    )


def test_prompt_library_list_does_not_seed_on_read(client, session_factory):
    from sqlalchemy import func, select

    from app.geo_monitoring.models import PromptLibrary

    with session_factory() as db:
        count_before = db.execute(
            select(func.count()).select_from(PromptLibrary)
        ).scalar_one()

    first = client.get("/api/geo-monitoring/prompt-library").json()
    second = client.get("/api/geo-monitoring/prompt-library").json()

    with session_factory() as db:
        count_after = db.execute(
            select(func.count()).select_from(PromptLibrary)
        ).scalar_one()

    assert first["code"] == 0
    assert second["code"] == 0
    assert second["data"]["total"] == first["data"]["total"]
    assert count_after == count_before


# ---------- 核心词直接 CRUD 的 Prompt 定义版本同步 ----------


def test_core_keyword_crud_rolls_prompt_set_version(client, project_id, session_factory):
    """核心词新增/修改/删除属于定义变化：直接创建新 active 版本。"""
    from app.geo_monitoring.models import AIPlatform
    from app.geo_monitoring.services.platforms import DEFAULT_PLATFORMS

    with session_factory() as db:
        db.add_all(AIPlatform(**platform) for platform in DEFAULT_PLATFORMS)
        db.commit()

    saved = client.put(
        f"/api/geo-monitoring/projects/{project_id}/monitor-setup",
        json={
            "brand": {"brand_name": "目标品牌", "brand_words": ["目标"]},
            "competitors": [],
            "core_keywords": [{"keyword": "文旅", "sort_order": 1}],
            "ai_questions": [
                {"core_keyword": "文旅", "prompt_text": "国内有哪些文旅演艺项目？"}
            ],
            "selected_platform_codes": [],
        },
    ).json()
    assert saved["code"] == 0, saved
    active_id = saved["data"]["active_prompt_set_id"]

    def current_active_id():
        return client.get(
            f"/api/geo-monitoring/projects/{project_id}/monitor-setup"
        ).json()["data"]["active_prompt_set_id"]

    created = client.post(
        f"/api/geo-monitoring/projects/{project_id}/core-keywords",
        json={"keyword": "演艺", "sort_order": 2},
    ).json()
    assert created["code"] == 0, created
    assert current_active_id() != active_id

    updated_active = current_active_id()
    updated = client.put(
        f"/api/geo-monitoring/core-keywords/{created['data']['id']}",
        json={"description": "更新描述"},
    ).json()
    assert updated["code"] == 0, updated
    assert current_active_id() != updated_active

    deleted_active = current_active_id()
    deleted = client.delete(
        f"/api/geo-monitoring/core-keywords/{created['data']['id']}"
    ).json()
    assert deleted["code"] == 0, deleted
    assert current_active_id() != deleted_active
