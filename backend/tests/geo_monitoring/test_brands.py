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


def test_competitor_brand_mutation_does_not_refresh_target_contains_brand(
    client, project_id
):
    """竞品品牌变更不触发目标 Prompt.contains_brand 刷新（版本轴语义）。"""
    saved = client.put(
        f"/api/geo-monitoring/projects/{project_id}/monitor-setup",
        json={
            "brand": {"brand_name": "西安千古情", "brand_words": []},
            "competitors": [{"brand_name": "竞品B"}],
            "ai_questions": [
                {
                    "prompt_code": "comp_brand",
                    "prompt_text": "杭州千古情值得去吗",
                }
            ],
            "selected_platform_codes": [],
        },
    ).json()
    assert saved["code"] == 0, saved
    active_id = saved["data"]["active_prompt_set_id"]
    listed = client.get(
        f"/api/geo-monitoring/prompt-sets/{active_id}/prompts",
        params={"page": 1, "page_size": 100},
    ).json()["data"]["items"]
    prompt = next(item for item in listed if item["prompt_code"] == "comp_brand")
    assert prompt["contains_brand"] is False

    # 竞品更名含"千古情"也不应让目标分类变为 true（PromptSet 不滚版本）
    competitor_id = next(
        item["id"]
        for item in saved["data"]["competitors"]
        if item["brand_name"] == "竞品B"
    )
    renamed = client.put(
        f"/api/geo-monitoring/brands/{competitor_id}",
        json={"brand_name": "杭州千古情竞品"},
    ).json()
    assert renamed["code"] == 0, renamed
    assert saved["data"]["active_prompt_set_id"] == active_id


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


# ---------- 直接 Brand/BrandAlias 写入口的版本同步与竞品代次 ----------


def _seed_active_setup(client, project_id, session_factory):
    """建立带目标品牌、竞品与问题的 active PromptSet，返回保存后的 data。"""
    from app.geo_monitoring.models import AIPlatform
    from app.geo_monitoring.services.platforms import DEFAULT_PLATFORMS

    with session_factory() as db:
        db.add_all(AIPlatform(**platform) for platform in DEFAULT_PLATFORMS)
        db.commit()

    saved = client.put(
        f"/api/geo-monitoring/projects/{project_id}/monitor-setup",
        json={
            "brand": {"brand_name": "目标品牌", "brand_words": ["目标"]},
            "competitors": [{"brand_name": "竞品A", "competitor_words": ["竞品A"]}],
            "core_keywords": [{"keyword": "文旅", "sort_order": 1}],
            "ai_questions": [
                {"core_keyword": "文旅", "prompt_text": "国内有哪些文旅演艺项目？"}
            ],
            "selected_platform_codes": [],
        },
    ).json()
    assert saved["code"] == 0, saved
    return saved["data"]


def _load_project_row(session_factory, project_id):
    from app.geo_monitoring.models import MonitorProject

    with session_factory() as db:
        return db.get(MonitorProject, project_id)


def _current_active_prompt_set_id(client, project_id):
    return client.get(
        f"/api/geo-monitoring/projects/{project_id}/monitor-setup"
    ).json()["data"]["active_prompt_set_id"]


def test_target_rename_via_brand_api_rolls_prompt_set_and_target_scope(
    client, project_id, session_factory
):
    """目标品牌改名：target_scope_version 更新并按定义规则滚新 active 版本。"""
    data = _seed_active_setup(client, project_id, session_factory)
    target_id = data["brand"]["id"]
    active_id = data["active_prompt_set_id"]
    token_before = _load_project_row(session_factory, project_id).target_scope_version

    renamed = client.put(
        f"/api/geo-monitoring/brands/{target_id}",
        json={"brand_name": "新目标品牌"},
    ).json()
    assert renamed["code"] == 0, renamed

    assert _current_active_prompt_set_id(client, project_id) != active_id
    project_row = _load_project_row(session_factory, project_id)
    assert project_row.target_scope_version != token_before


def test_target_alias_crud_via_alias_api_rolls_prompt_set_and_target_scope(
    client, project_id, session_factory
):
    data = _seed_active_setup(client, project_id, session_factory)
    target_id = data["brand"]["id"]
    active_id = data["active_prompt_set_id"]
    token_before = _load_project_row(session_factory, project_id).target_scope_version

    created = client.post(
        f"/api/geo-monitoring/brands/{target_id}/aliases",
        json={"alias_name": "新目标别名", "match_mode": "contains"},
    ).json()
    assert created["code"] == 0, created

    assert _current_active_prompt_set_id(client, project_id) != active_id
    assert (
        _load_project_row(session_factory, project_id).target_scope_version
        != token_before
    )


def test_competitor_rename_via_brand_api_keeps_prompt_set_and_generation(
    client, project_id, session_factory
):
    """竞品改名：不滚 PromptSet 版本、不递增代次。"""
    data = _seed_active_setup(client, project_id, session_factory)
    comp_id = data["competitors"][0]["id"]
    active_id = data["active_prompt_set_id"]

    renamed = client.put(
        f"/api/geo-monitoring/brands/{comp_id}",
        json={"brand_name": "竞品A新名"},
    ).json()
    assert renamed["code"] == 0, renamed

    assert _current_active_prompt_set_id(client, project_id) == active_id
    from app.geo_monitoring.models import Brand

    with session_factory() as db:
        row = db.get(Brand, comp_id)
        assert row.brand_name == "竞品A新名"
        assert row.activation_generation == 1


def test_competitor_disable_via_brand_api_keeps_generation(
    client, project_id, session_factory
):
    data = _seed_active_setup(client, project_id, session_factory)
    comp_id = data["competitors"][0]["id"]

    disabled = client.put(
        f"/api/geo-monitoring/brands/{comp_id}", json={"status": "disabled"}
    ).json()
    assert disabled["code"] == 0, disabled

    from app.geo_monitoring.models import Brand

    with session_factory() as db:
        row = db.get(Brand, comp_id)
        assert row.status == "disabled"
        assert row.activation_generation == 1


def test_competitor_reenable_via_brand_api_bumps_generation_once(
    client, project_id, session_factory
):
    data = _seed_active_setup(client, project_id, session_factory)
    comp_id = data["competitors"][0]["id"]
    client.put(f"/api/geo-monitoring/brands/{comp_id}", json={"status": "disabled"})

    reenabled = client.put(
        f"/api/geo-monitoring/brands/{comp_id}", json={"status": "active"}
    ).json()
    assert reenabled["code"] == 0, reenabled

    from app.geo_monitoring.models import Brand

    with session_factory() as db:
        row = db.get(Brand, comp_id)
        assert row.activation_generation == 2


def test_competitor_resurrect_via_brand_create_bumps_generation(
    client, project_id, session_factory
):
    data = _seed_active_setup(client, project_id, session_factory)
    comp_id = data["competitors"][0]["id"]
    deleted = client.delete(f"/api/geo-monitoring/brands/{comp_id}").json()
    assert deleted["code"] == 0, deleted

    recreated = client.post(
        f"/api/geo-monitoring/projects/{project_id}/brands",
        json={"brand_name": "竞品A", "brand_type": "competitor"},
    ).json()
    assert recreated["code"] == 0, recreated
    assert recreated["data"]["id"] == comp_id

    from app.geo_monitoring.models import Brand

    with session_factory() as db:
        row = db.get(Brand, comp_id)
        assert row.activation_generation == 2
        assert row.is_deleted is False


def test_competitor_alias_crud_via_alias_api_keeps_prompt_set(
    client, project_id, session_factory
):
    """竞品别名增删改：不滚 PromptSet 版本。"""
    data = _seed_active_setup(client, project_id, session_factory)
    comp_id = data["competitors"][0]["id"]
    active_id = data["active_prompt_set_id"]

    created = client.post(
        f"/api/geo-monitoring/brands/{comp_id}/aliases",
        json={"alias_name": "竞品新词", "match_mode": "contains"},
    ).json()
    assert created["code"] == 0, created

    assert _current_active_prompt_set_id(client, project_id) == active_id
