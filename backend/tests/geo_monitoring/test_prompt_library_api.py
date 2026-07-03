def test_prompt_library_crud(client):
    created = client.post(
        "/api/geo-monitoring/prompt-library",
        json={
            "prompt_code": "LIB_ADMIN_001",
            "prompt_text": "{brand_name}值得去吗？",
            "prompt_type": "brand_sentiment",
            "industry": "文旅演艺",
            "scene_tag": "品牌情绪类：测试评价",
            "default_core_keyword": "测试核心词",
            "enabled": True,
        },
    ).json()
    assert created["code"] == 0
    entry_id = created["data"]["id"]
    assert created["data"]["prompt_code"] == "LIB_ADMIN_001"
    assert created["data"]["prompt_text"] == "{brand_name}值得去吗？"

    detail = client.get(f"/api/geo-monitoring/prompt-library/{entry_id}").json()
    assert detail["code"] == 0
    assert detail["data"]["scene_tag"] == "品牌情绪类：测试评价"

    updated = client.put(
        f"/api/geo-monitoring/prompt-library/{entry_id}",
        json={
            "prompt_text": "{brand_name}好玩吗？",
            "enabled": False,
        },
    ).json()
    assert updated["code"] == 0
    assert updated["data"]["prompt_text"] == "{brand_name}好玩吗？"
    assert updated["data"]["enabled"] is False

    listed = client.get(
        "/api/geo-monitoring/prompt-library",
        params={"enabled": False, "keyword": "LIB_ADMIN"},
    ).json()
    assert listed["code"] == 0
    assert listed["data"]["total"] == 1
    assert listed["data"]["items"][0]["id"] == entry_id

    deleted = client.delete(f"/api/geo-monitoring/prompt-library/{entry_id}").json()
    assert deleted["code"] == 0
    assert deleted["data"]["id"] == entry_id

    missing = client.get(f"/api/geo-monitoring/prompt-library/{entry_id}").json()
    assert missing["code"] == 40400


def test_prompt_library_rejects_duplicate_code(client):
    payload = {
        "prompt_code": "LIB_ADMIN_DUP",
        "prompt_text": "测试问题",
        "prompt_type": "generic",
    }
    first = client.post("/api/geo-monitoring/prompt-library", json=payload).json()
    second = client.post("/api/geo-monitoring/prompt-library", json=payload).json()
    assert first["code"] == 0
    assert second["code"] == 40057


def test_prompt_library_update_rejects_duplicate_code(client):
    first = client.post(
        "/api/geo-monitoring/prompt-library",
        json={
            "prompt_code": "LIB_ADMIN_A",
            "prompt_text": "问题 A",
            "prompt_type": "generic",
        },
    ).json()["data"]
    second = client.post(
        "/api/geo-monitoring/prompt-library",
        json={
            "prompt_code": "LIB_ADMIN_B",
            "prompt_text": "问题 B",
            "prompt_type": "generic",
        },
    ).json()["data"]

    response = client.put(
        f"/api/geo-monitoring/prompt-library/{second['id']}",
        json={"prompt_code": first["prompt_code"]},
    ).json()
    assert response["code"] == 40057
