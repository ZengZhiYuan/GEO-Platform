def _create_prompt_set(client, project_id: int, version_no: str) -> dict:
    response = client.post(
        f"/api/geo-monitoring/projects/{project_id}/prompt-sets",
        json={"set_name": f"监测提示词 {version_no}", "version_no": version_no},
    )
    assert response.json()["code"] == 0
    return response.json()["data"]


def _create_prompt(client, prompt_set_id: int, code: str, text: str) -> dict:
    response = client.post(
        f"/api/geo-monitoring/prompt-sets/{prompt_set_id}/prompts",
        json={
            "prompt_code": code,
            "prompt_text": text,
            "prompt_type": "brand_visibility",
            "sort_order": 10,
        },
    )
    assert response.json()["code"] == 0
    return response.json()["data"]


# 为项目装配目标品牌及启用别名，供 contains_brand 服务端重算使用
def _seed_target_brand(client, project_id: int, *, brand_name: str, aliases: list[str]) -> int:
    brand = client.post(
        f"/api/geo-monitoring/projects/{project_id}/brands",
        json={"brand_name": brand_name, "brand_type": "target"},
    ).json()["data"]
    for index, alias_name in enumerate(aliases):
        client.post(
            f"/api/geo-monitoring/brands/{brand['id']}/aliases",
            json={"alias_name": alias_name, "match_mode": "contains"},
        )
    return brand["id"]


def test_prompt_set_activation_archives_previous_version(client, project_id):
    first = _create_prompt_set(client, project_id, "v1")
    second = _create_prompt_set(client, project_id, "v2")
    _create_prompt(client, first["id"], "visibility", "推荐本地文旅品牌")
    _create_prompt(client, second["id"], "visibility", "推荐热门文旅品牌")

    activated_first = client.post(
        f"/api/geo-monitoring/prompt-sets/{first['id']}/activate"
    ).json()["data"]
    activated_second = client.post(
        f"/api/geo-monitoring/prompt-sets/{second['id']}/activate"
    ).json()["data"]
    listed = client.get(
        f"/api/geo-monitoring/projects/{project_id}/prompt-sets"
    ).json()["data"]
    statuses = {item["id"]: item["status"] for item in listed["items"]}

    assert activated_first["status"] == "active"
    assert activated_first["checksum"]
    assert activated_second["status"] == "active"
    assert statuses[first["id"]] == "archived"
    assert statuses[second["id"]] == "active"


def test_only_draft_prompt_sets_can_be_mutated(client, project_id):
    prompt_set = _create_prompt_set(client, project_id, "v1")
    prompt = _create_prompt(client, prompt_set["id"], "visibility", "原始问题")
    client.post(f"/api/geo-monitoring/prompt-sets/{prompt_set['id']}/activate")

    update_prompt = client.put(
        f"/api/geo-monitoring/prompts/{prompt['id']}",
        json={"prompt_text": "修改后的问题"},
    ).json()
    add_prompt = client.post(
        f"/api/geo-monitoring/prompt-sets/{prompt_set['id']}/prompts",
        json={"prompt_code": "new", "prompt_text": "新增问题"},
    ).json()
    update_set = client.put(
        f"/api/geo-monitoring/prompt-sets/{prompt_set['id']}",
        json={"set_name": "不允许修改"},
    ).json()

    assert update_prompt["code"] == 40020
    assert add_prompt["code"] == 40020
    assert update_set["code"] == 40020


def test_prompt_count_hash_and_duplicate_code(client, project_id):
    prompt_set = _create_prompt_set(client, project_id, "v1")
    prompt = _create_prompt(client, prompt_set["id"], "visibility", "  品牌推荐  ")

    duplicate = client.post(
        f"/api/geo-monitoring/prompt-sets/{prompt_set['id']}/prompts",
        json={"prompt_code": "visibility", "prompt_text": "另一个问题"},
    ).json()
    refreshed = client.get(
        f"/api/geo-monitoring/prompt-sets/{prompt_set['id']}"
    ).json()["data"]

    assert prompt["prompt_text"] == "品牌推荐"
    assert len(prompt["content_hash"]) == 64
    assert duplicate["code"] == 40021
    assert refreshed["prompt_count"] == 1


def test_empty_prompt_set_cannot_be_activated(client, project_id):
    prompt_set = _create_prompt_set(client, project_id, "v1")

    response = client.post(
        f"/api/geo-monitoring/prompt-sets/{prompt_set['id']}/activate"
    ).json()

    assert response["code"] == 40022


def test_prompt_create_recompute_contains_brand_from_canonical_name(client, project_id):
    """创建 Prompt 时根据目标品牌标准名计算 contains_brand。"""
    _seed_target_brand(client, project_id, brand_name="西安千古情", aliases=["千古情"])
    prompt_set = _create_prompt_set(client, project_id, "v1")
    prompt = _create_prompt(
        client, prompt_set["id"], "brand_q", "西安千古情演出好看吗？"
    )
    assert prompt["contains_brand"] is True


def test_prompt_create_recompute_contains_brand_from_enabled_alias(client, project_id):
    """创建 Prompt 时根据启用别名命中 contains_brand。"""
    _seed_target_brand(client, project_id, brand_name="西安千古情", aliases=["千古情"])
    prompt_set = _create_prompt_set(client, project_id, "v1")
    prompt = _create_prompt(
        client, prompt_set["id"], "alias_q", "千古情系列怎么样？"
    )
    assert prompt["contains_brand"] is True


def test_prompt_create_contains_brand_false_for_only_competitor(client, project_id):
    """仅含竞品名时 contains_brand 为 false。"""
    _seed_target_brand(client, project_id, brand_name="西安千古情", aliases=["千古情"])
    client.post(
        f"/api/geo-monitoring/projects/{project_id}/brands",
        json={"brand_name": "竞品A", "brand_type": "competitor"},
    )
    prompt_set = _create_prompt_set(client, project_id, "v1")
    prompt = _create_prompt(client, prompt_set["id"], "comp_q", "竞品A 最近好吗？")
    assert prompt["contains_brand"] is False


def test_prompt_update_recomputes_contains_brand_from_final_text(client, project_id):
    """更新 prompt_text 后以最终文本重新计算 contains_brand。"""
    _seed_target_brand(client, project_id, brand_name="西安千古情", aliases=["千古情"])
    prompt_set = _create_prompt_set(client, project_id, "v1")
    prompt = _create_prompt(client, prompt_set["id"], "upd_q", "国内文旅推荐？")
    assert prompt["contains_brand"] is False

    updated = client.put(
        f"/api/geo-monitoring/prompts/{prompt['id']}",
        json={"prompt_text": "西安千古情值得推荐吗？"},
    ).json()["data"]
    assert updated["contains_brand"] is True


def test_prompt_client_supplied_contains_brand_is_ignored(client, project_id):
    """请求体携带错误的 contains_brand 也不能覆盖后端结果。"""
    _seed_target_brand(client, project_id, brand_name="西安千古情", aliases=["千古情"])
    prompt_set = _create_prompt_set(client, project_id, "v1")

    # 服务端事实为 true，但客户端伪造 false
    forged_false = client.post(
        f"/api/geo-monitoring/prompt-sets/{prompt_set['id']}/prompts",
        json={
            "prompt_code": "forge_false",
            "prompt_text": "西安千古情好看吗？",
            "contains_brand": False,
        },
    ).json()["data"]
    assert forged_false["contains_brand"] is True

    # 服务端事实为 false，但客户端伪造 true
    forged_true = client.post(
        f"/api/geo-monitoring/prompt-sets/{prompt_set['id']}/prompts",
        json={
            "prompt_code": "forge_true",
            "prompt_text": "国内有哪些文旅项目？",
            "contains_brand": True,
        },
    ).json()["data"]
    assert forged_true["contains_brand"] is False


def test_prompt_schemas_no_longer_declare_contains_brand_input():
    """PromptCreate / PromptUpdate 输入 schema 不再声明 contains_brand。"""
    from app.geo_monitoring.schemas import PromptCreate, PromptUpdate

    assert "contains_brand" not in PromptCreate.model_fields
    assert "contains_brand" not in PromptUpdate.model_fields
