def test_project_allows_only_one_target_brand(client, project_id):
    first = client.post(
        f"/api/geo-monitoring/projects/{project_id}/brands",
        json={"brand_name": "目标品牌", "brand_type": "target"},
    )
    second = client.post(
        f"/api/geo-monitoring/projects/{project_id}/brands",
        json={"brand_name": "另一个目标", "brand_type": "target"},
    )

    assert first.json()["code"] == 0
    assert second.json()["code"] == 40010


def test_brand_alias_must_be_unique_within_brand(client, target_brand_id):
    path = f"/api/geo-monitoring/brands/{target_brand_id}/aliases"

    first = client.post(path, json={"alias_name": "简称"})
    second = client.post(path, json={"alias_name": "简称"})

    assert first.json()["code"] == 0
    assert second.json()["code"] == 40011


def test_brand_and_alias_crud(client, project_id):
    brand = client.post(
        f"/api/geo-monitoring/projects/{project_id}/brands",
        json={"brand_name": "竞品 A", "brand_type": "competitor"},
    ).json()["data"]
    alias = client.post(
        f"/api/geo-monitoring/brands/{brand['id']}/aliases",
        json={
            "alias_name": "竞 A",
            "match_mode": "context",
            "context_keywords": ["景区", " 演艺 ", "景区"],
        },
    ).json()["data"]

    assert alias["context_keywords"] == ["景区", "演艺"]

    updated = client.put(
        f"/api/geo-monitoring/brands/{brand['id']}",
        json={"status": "disabled"},
    ).json()["data"]
    assert updated["status"] == "disabled"

    aliases = client.get(
        f"/api/geo-monitoring/brands/{brand['id']}/aliases"
    ).json()["data"]
    assert aliases["total"] == 1

    assert client.delete(
        f"/api/geo-monitoring/brand-aliases/{alias['id']}"
    ).json()["code"] == 0
    assert client.delete(
        f"/api/geo-monitoring/brands/{brand['id']}"
    ).json()["code"] == 0


def test_brand_recreate_after_delete_reuses_name(client, project_id):
    """软删品牌后同名重建应成功（回归直接 CRUD 误报 40012）。"""
    created = client.post(
        f"/api/geo-monitoring/projects/{project_id}/brands",
        json={"brand_name": "竞品 X", "brand_type": "competitor"},
    ).json()
    assert created["code"] == 0, created
    brand_id = created["data"]["id"]

    deleted = client.delete(f"/api/geo-monitoring/brands/{brand_id}").json()
    assert deleted["code"] == 0, deleted

    recreated = client.post(
        f"/api/geo-monitoring/projects/{project_id}/brands",
        json={"brand_name": "竞品 X", "brand_type": "competitor"},
    ).json()
    assert recreated["code"] == 0, recreated


def test_competitor_brand_mutation_does_not_refresh_prompt_contains_brand(
    client, project_id
):
    """竞品品牌变更不触发目标 Prompt.contains_brand 刷新。"""
    target = client.post(
        f"/api/geo-monitoring/projects/{project_id}/brands",
        json={"brand_name": "西安千古情", "brand_type": "target"},
    ).json()["data"]
    competitor = client.post(
        f"/api/geo-monitoring/projects/{project_id}/brands",
        json={"brand_name": "竞品B", "brand_type": "competitor"},
    ).json()["data"]

    prompt_set = client.post(
        f"/api/geo-monitoring/projects/{project_id}/prompt-sets",
        json={"set_name": "监测提示词 v1", "version_no": "v1"},
    ).json()["data"]
    prompt = client.post(
        f"/api/geo-monitoring/prompt-sets/{prompt_set['id']}/prompts",
        json={
            "prompt_code": "comp_brand",
            "prompt_text": "杭州千古情值得去吗",
            "prompt_type": "brand_visibility",
            "sort_order": 10,
        },
    ).json()["data"]
    assert prompt["contains_brand"] is False

    # 竞品更名含“千古情”也不应让目标分类变为 true
    client.put(
        f"/api/geo-monitoring/brands/{competitor['id']}",
        json={"brand_name": "杭州千古情竞品"},
    )
    listed = client.get(
        f"/api/geo-monitoring/prompt-sets/{prompt_set['id']}/prompts"
    ).json()["data"]
    refreshed = next(item for item in listed["items"] if item["id"] == prompt["id"])
    assert refreshed["contains_brand"] is False
    assert target["brand_type"] == "target"


def test_target_brand_delete_refreshes_prompt_contains_brand_to_false(
    client, project_id
):
    """删除目标品牌后，既有 Prompt.contains_brand 变为 false。"""
    brand = client.post(
        f"/api/geo-monitoring/projects/{project_id}/brands",
        json={"brand_name": "杭州千古情", "brand_type": "target"},
    ).json()["data"]
    prompt_set = client.post(
        f"/api/geo-monitoring/projects/{project_id}/prompt-sets",
        json={"set_name": "监测提示词 v1", "version_no": "v1"},
    ).json()["data"]
    prompt = client.post(
        f"/api/geo-monitoring/prompt-sets/{prompt_set['id']}/prompts",
        json={
            "prompt_code": "del_target",
            "prompt_text": "杭州千古情值得去吗",
            "prompt_type": "brand_visibility",
            "sort_order": 10,
        },
    ).json()["data"]
    assert prompt["contains_brand"] is True

    assert client.delete(f"/api/geo-monitoring/brands/{brand['id']}").json()["code"] == 0
    listed = client.get(
        f"/api/geo-monitoring/prompt-sets/{prompt_set['id']}/prompts"
    ).json()["data"]
    refreshed = next(item for item in listed["items"] if item["id"] == prompt["id"])
    assert refreshed["contains_brand"] is False


def test_target_brand_description_update_does_not_refresh_prompt_contains_brand(
    client, project_id, monkeypatch
):
    """目标品牌 description / official_domain 变更不应触发 Prompt 刷新。"""
    brand = client.post(
        f"/api/geo-monitoring/projects/{project_id}/brands",
        json={"brand_name": "杭州千古情", "brand_type": "target"},
    ).json()["data"]
    refresh_calls: list[int] = []

    def _tracking_refresh(db, *, project_id):  # type: ignore[no-untyped-def]
        refresh_calls.append(project_id)
        return 0

    monkeypatch.setattr(
        "app.geo_monitoring.services.prompts.refresh_project_prompt_contains_brand",
        _tracking_refresh,
    )

    assert (
        client.put(
            f"/api/geo-monitoring/brands/{brand['id']}",
            json={"description": "仅描述变更", "official_domain": "example.org"},
        ).json()["code"]
        == 0
    )
    assert refresh_calls == []

    # 对照：名称变更仍应刷新
    assert (
        client.put(
            f"/api/geo-monitoring/brands/{brand['id']}",
            json={"brand_name": "杭州千古情演艺"},
        ).json()["code"]
        == 0
    )
    assert refresh_calls == [project_id]


def test_resurrected_brand_retains_enabled_aliases_for_submit_context(
    client, project_id, db
):
    """软删品牌同名复活（create_brand 路径）保留其 enabled 别名，且仍进入模力指数提交上下文。

    锁定当前 by-design 语义：``delete_brand`` 不物理清理别名，``_resurrect_or_create_brand``
    复用原 id 时不重置别名，enabled 别名继续生效并被 ``load_molizhishu_submit_context``
    下发给 provider（与 a0d202c「复活=重新启用完整可提交品牌」一致）。若产品改为
    「复活=全新实体」语义，本测试需同步更新。
    """
    from app.geo_monitoring.services.molizhishu_submit_context import (
        load_molizhishu_submit_context,
    )

    created = client.post(
        f"/api/geo-monitoring/projects/{project_id}/brands",
        json={"brand_name": "宋城演艺", "brand_type": "competitor"},
    ).json()["data"]
    brand_id = created["id"]
    client.post(
        f"/api/geo-monitoring/brands/{brand_id}/aliases",
        json={"alias_name": "宋城"},
    )

    # 软删品牌（未被答案引用，允许删除）；别名行不被物理清理
    assert client.delete(f"/api/geo-monitoring/brands/{brand_id}").json()["code"] == 0

    # 同名重建 -> 复活原行并复用 id
    recreated = client.post(
        f"/api/geo-monitoring/projects/{project_id}/brands",
        json={"brand_name": "宋城演艺", "brand_type": "competitor"},
    ).json()["data"]
    assert recreated["id"] == brand_id

    # 复活后启用别名仍在
    aliases = client.get(
        f"/api/geo-monitoring/brands/{brand_id}/aliases"
    ).json()["data"]
    assert aliases["total"] == 1

    # 别名进入模力指数提交上下文（被 provider 下发）
    context = load_molizhishu_submit_context(db, project_id)
    competitor = next(
        (item for item in context.competitors if item.name == "宋城演艺"), None
    )
    assert competitor is not None
    assert "宋城" in competitor.aliases
