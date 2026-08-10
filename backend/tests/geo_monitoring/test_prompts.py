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


def _get_prompt(client, prompt_set_id: int, prompt_id: int) -> dict:
    listed = client.get(
        f"/api/geo-monitoring/prompt-sets/{prompt_set_id}/prompts"
    ).json()["data"]
    return next(item for item in listed["items"] if item["id"] == prompt_id)


def test_target_alias_mutation_refreshes_existing_prompt_contains_brand(client, project_id):
    """新增/禁用/删除目标别名后，既有 Prompt.contains_brand 同步刷新。"""
    brand = client.post(
        f"/api/geo-monitoring/projects/{project_id}/brands",
        json={"brand_name": "西安千古情", "brand_type": "target"},
    ).json()["data"]
    prompt_set = _create_prompt_set(client, project_id, "v1")
    prompt = _create_prompt(
        client, prompt_set["id"], "alias_refresh", "杭州千古情值得去吗"
    )
    assert prompt["contains_brand"] is False

    alias = client.post(
        f"/api/geo-monitoring/brands/{brand['id']}/aliases",
        json={"alias_name": "千古情", "match_mode": "contains"},
    ).json()["data"]
    refreshed = _get_prompt(client, prompt_set["id"], prompt["id"])
    assert refreshed["contains_brand"] is True

    disabled = client.put(
        f"/api/geo-monitoring/brand-aliases/{alias['id']}",
        json={"enabled": False},
    ).json()["data"]
    assert disabled["enabled"] is False
    after_disable = _get_prompt(client, prompt_set["id"], prompt["id"])
    assert after_disable["contains_brand"] is False

    # 重新启用以验证删除路径
    client.put(
        f"/api/geo-monitoring/brand-aliases/{alias['id']}",
        json={"enabled": True},
    )
    assert _get_prompt(client, prompt_set["id"], prompt["id"])["contains_brand"] is True

    assert client.delete(
        f"/api/geo-monitoring/brand-aliases/{alias['id']}"
    ).json()["code"] == 0
    after_delete = _get_prompt(client, prompt_set["id"], prompt["id"])
    assert after_delete["contains_brand"] is False


def test_competitor_alias_mutation_does_not_refresh_target_prompt_scope(client, project_id):
    """竞品别名变更不得刷新目标品牌口径下的 Prompt.contains_brand。"""
    _seed_target_brand(client, project_id, brand_name="西安千古情", aliases=[])
    competitor = client.post(
        f"/api/geo-monitoring/projects/{project_id}/brands",
        json={"brand_name": "竞品A", "brand_type": "competitor"},
    ).json()["data"]
    prompt_set = _create_prompt_set(client, project_id, "v1")
    prompt = _create_prompt(
        client, prompt_set["id"], "comp_alias", "杭州千古情值得去吗"
    )
    assert prompt["contains_brand"] is False

    client.post(
        f"/api/geo-monitoring/brands/{competitor['id']}/aliases",
        json={"alias_name": "千古情", "match_mode": "contains"},
    )
    after = _get_prompt(client, prompt_set["id"], prompt["id"])
    assert after["contains_brand"] is False


def test_target_brand_name_change_refreshes_existing_prompt_contains_brand(
    client, project_id
):
    """目标品牌名称变更会刷新既有 Prompt.contains_brand。"""
    brand = client.post(
        f"/api/geo-monitoring/projects/{project_id}/brands",
        json={"brand_name": "旧品牌名", "brand_type": "target"},
    ).json()["data"]
    prompt_set = _create_prompt_set(client, project_id, "v1")
    prompt = _create_prompt(
        client, prompt_set["id"], "rename_q", "杭州千古情值得去吗"
    )
    assert prompt["contains_brand"] is False

    client.put(
        f"/api/geo-monitoring/brands/{brand['id']}",
        json={"brand_name": "杭州千古情"},
    )
    refreshed = _get_prompt(client, prompt_set["id"], prompt["id"])
    assert refreshed["contains_brand"] is True


def test_target_brand_status_change_refreshes_existing_prompt_contains_brand(
    client, project_id
):
    """目标品牌禁用后，既有 Prompt.contains_brand 全部为 false。"""
    brand = client.post(
        f"/api/geo-monitoring/projects/{project_id}/brands",
        json={"brand_name": "杭州千古情", "brand_type": "target"},
    ).json()["data"]
    prompt_set = _create_prompt_set(client, project_id, "v1")
    prompt = _create_prompt(
        client, prompt_set["id"], "status_q", "杭州千古情值得去吗"
    )
    assert prompt["contains_brand"] is True

    client.put(
        f"/api/geo-monitoring/brands/{brand['id']}",
        json={"status": "disabled"},
    )
    refreshed = _get_prompt(client, prompt_set["id"], prompt["id"])
    assert refreshed["contains_brand"] is False


def test_creating_target_brand_refreshes_existing_prompt_contains_brand(
    client, project_id
):
    """原先无目标品牌时创建目标品牌，会刷新既有 Prompt.contains_brand。"""
    prompt_set = _create_prompt_set(client, project_id, "v1")
    prompt = _create_prompt(
        client, prompt_set["id"], "new_target", "杭州千古情值得去吗"
    )
    assert prompt["contains_brand"] is False

    client.post(
        f"/api/geo-monitoring/projects/{project_id}/brands",
        json={"brand_name": "杭州千古情", "brand_type": "target"},
    )
    refreshed = _get_prompt(client, prompt_set["id"], prompt["id"])
    assert refreshed["contains_brand"] is True


def test_brand_type_switch_between_target_and_competitor_refreshes_contains_brand(
    client, project_id
):
    """目标↔竞品类型切换会刷新既有 Prompt.contains_brand。"""
    # competitor -> target
    brand = client.post(
        f"/api/geo-monitoring/projects/{project_id}/brands",
        json={"brand_name": "杭州千古情", "brand_type": "competitor"},
    ).json()["data"]
    prompt_set = _create_prompt_set(client, project_id, "v1")
    prompt = _create_prompt(
        client, prompt_set["id"], "type_switch", "杭州千古情值得去吗"
    )
    assert prompt["contains_brand"] is False

    client.put(
        f"/api/geo-monitoring/brands/{brand['id']}",
        json={"brand_type": "target"},
    )
    assert _get_prompt(client, prompt_set["id"], prompt["id"])["contains_brand"] is True

    # target -> competitor：无活动目标后应为 false
    client.put(
        f"/api/geo-monitoring/brands/{brand['id']}",
        json={"brand_type": "competitor"},
    )
    assert (
        _get_prompt(client, prompt_set["id"], prompt["id"])["contains_brand"] is False
    )


def test_target_alias_name_and_match_mode_update_refreshes_contains_brand(
    client, project_id
):
    """目标别名名称与 match_mode 更新会刷新既有 Prompt.contains_brand。"""
    brand = client.post(
        f"/api/geo-monitoring/projects/{project_id}/brands",
        json={"brand_name": "西安千古情", "brand_type": "target"},
    ).json()["data"]
    alias = client.post(
        f"/api/geo-monitoring/brands/{brand['id']}/aliases",
        json={"alias_name": "无关别名", "match_mode": "contains"},
    ).json()["data"]
    prompt_set = _create_prompt_set(client, project_id, "v1")
    prompt = _create_prompt(
        client, prompt_set["id"], "alias_upd", "杭州千古情值得去吗"
    )
    assert prompt["contains_brand"] is False

    # 别名改为命中词 → true
    client.put(
        f"/api/geo-monitoring/brand-aliases/{alias['id']}",
        json={"alias_name": "千古情"},
    )
    assert _get_prompt(client, prompt_set["id"], prompt["id"])["contains_brand"] is True

    # contains → exact：中文邻接字会破坏整词边界，应变回 false
    client.put(
        f"/api/geo-monitoring/brand-aliases/{alias['id']}",
        json={"match_mode": "exact"},
    )
    assert (
        _get_prompt(client, prompt_set["id"], prompt["id"])["contains_brand"] is False
    )


# ---------------------------------------------------------------------------
# Task 4：freeze_prompt_target_brand_match 冻结证据
# ---------------------------------------------------------------------------


def test_freeze_prompt_match_canonical_name_evidence():
    from app.geo_monitoring.services.prompts import freeze_prompt_target_brand_match

    match = freeze_prompt_target_brand_match(
        "杭州宋城值得去吗",
        manual_contains_brand=False,
        canonical_name="杭州宋城",
        aliases=(),
        normalization_version=1,
    )
    assert match.contains_brand is True
    assert match.evidence["manual_flag"] is False
    assert match.evidence["raw_term"] == "杭州宋城"
    assert match.evidence["normalized_term"]
    assert match.evidence["match_type"] == "canonical_name"
    assert match.evidence["normalization_version"] == 1


def test_freeze_prompt_match_enabled_alias_evidence():
    from app.geo_monitoring.models import BrandAlias
    from app.geo_monitoring.services.prompts import freeze_prompt_target_brand_match

    alias = BrandAlias(
        brand_id=1,
        alias_name="宋城千古情",
        match_mode="contains",
        enabled=True,
    )
    match = freeze_prompt_target_brand_match(
        "宋城千古情好看吗",
        manual_contains_brand=False,
        canonical_name="杭州宋城",
        aliases=(alias,),
        normalization_version=1,
    )
    assert match.contains_brand is True
    assert match.evidence["match_type"] == "alias"
    assert match.evidence["raw_term"] == "宋城千古情"


def test_freeze_prompt_manual_flag_or_auto_match():
    from app.geo_monitoring.services.prompts import freeze_prompt_target_brand_match

    # 人工 true + 文本未命中：保留 manual，自动匹配不能覆盖为 false
    manual_only = freeze_prompt_target_brand_match(
        "国内文旅推荐",
        manual_contains_brand=True,
        canonical_name="杭州宋城",
        aliases=(),
        normalization_version=1,
    )
    assert manual_only.contains_brand is True
    assert manual_only.evidence["manual_flag"] is True
    assert manual_only.evidence["match_type"] is None

    # 人工 false + 自动命中：提升为 true
    auto_lift = freeze_prompt_target_brand_match(
        "杭州宋城怎么样",
        manual_contains_brand=False,
        canonical_name="杭州宋城",
        aliases=(),
        normalization_version=1,
    )
    assert auto_lift.contains_brand is True
    assert auto_lift.evidence["manual_flag"] is False


def test_freeze_prompt_competitor_name_does_not_auto_mark():
    from app.geo_monitoring.services.prompts import freeze_prompt_target_brand_match

    match = freeze_prompt_target_brand_match(
        "竞品乐园最近好吗",
        manual_contains_brand=False,
        canonical_name="杭州宋城",
        aliases=(),
        normalization_version=1,
    )
    assert match.contains_brand is False
    assert match.evidence is None


def test_freeze_prompt_nfkc_casefold_hit():
    from app.geo_monitoring.services.prompts import freeze_prompt_target_brand_match

    match = freeze_prompt_target_brand_match(
        "推荐去ＳＯＮＧＣＩＴＹ",
        manual_contains_brand=False,
        canonical_name="songcity",
        aliases=(),
        normalization_version=1,
    )
    assert match.contains_brand is True
    assert match.evidence["match_type"] == "canonical_name"


def test_freeze_prompt_disabled_alias_ignored():
    from app.geo_monitoring.models import BrandAlias
    from app.geo_monitoring.services.prompts import freeze_prompt_target_brand_match

    # 调用方应过滤 disabled；若误传入，freeze 层也应忽略 enabled=False
    disabled = BrandAlias(
        brand_id=1,
        alias_name="宋城千古情",
        match_mode="contains",
        enabled=False,
    )
    match = freeze_prompt_target_brand_match(
        "宋城千古情好看吗",
        manual_contains_brand=False,
        canonical_name="杭州宋城",
        aliases=(disabled,),
        normalization_version=1,
    )
    assert match.contains_brand is False
