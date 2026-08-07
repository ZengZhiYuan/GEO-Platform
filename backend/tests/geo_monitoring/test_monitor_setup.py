def test_get_monitor_setup_empty(client, project_id):
    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/monitor-setup"
    ).json()
    assert response["code"] == 0
    data = response["data"]
    assert data["brand"] is None
    assert data["competitors"] == []
    assert data["core_keywords"] == []
    assert data["ai_questions"] == []
    assert "available_platforms" in data
    assert data["selected_platform_codes"] == []
    assert data["deep_thinking_enabled_by_platform"] == {}
    assert data["search_enabled_by_platform"] == {}


def test_save_and_get_monitor_setup_with_platform_toggles(
    client, project_id, session_factory
):
    from app.geo_monitoring.models import AIPlatform
    from app.geo_monitoring.services.platforms import DEFAULT_PLATFORMS

    with session_factory() as db:
        db.add_all(AIPlatform(**platform) for platform in DEFAULT_PLATFORMS)
        db.commit()

    payload = {
        "brand": {
            "brand_name": "目标品牌",
            "brand_words": ["目标"],
        },
        "competitors": [],
        "core_keywords": [{"keyword": "文旅"}],
        "ai_questions": [
            {"core_keyword": "文旅", "prompt_text": "国内有哪些文旅演艺项目？"}
        ],
        "selected_platform_codes": ["molizhishu_doubao_web", "molizhishu_deepseek_web"],
        "deep_thinking_enabled_by_platform": {
            "molizhishu_doubao_web": False,
            "molizhishu_deepseek_web": True,
        },
        "search_enabled_by_platform": {
            "molizhishu_doubao_web": True,
            "molizhishu_deepseek_web": True,
        },
        "activate_prompt_set": True,
    }
    saved = client.put(
        f"/api/geo-monitoring/projects/{project_id}/monitor-setup",
        json=payload,
    ).json()
    assert saved["code"] == 0
    data = saved["data"]
    assert data["deep_thinking_enabled_by_platform"] == {
        "molizhishu_doubao_web": False,
        "molizhishu_deepseek_web": True,
    }
    assert data["search_enabled_by_platform"] == {
        "molizhishu_doubao_web": True,
        "molizhishu_deepseek_web": True,
    }

    loaded = client.get(
        f"/api/geo-monitoring/projects/{project_id}/monitor-setup"
    ).json()["data"]
    assert loaded["deep_thinking_enabled_by_platform"] == data["deep_thinking_enabled_by_platform"]
    assert loaded["search_enabled_by_platform"] == data["search_enabled_by_platform"]


def test_monitor_setup_rejects_platform_toggle_outside_selected(
    client, project_id, session_factory
):
    from app.geo_monitoring.models import AIPlatform
    from app.geo_monitoring.services.platforms import DEFAULT_PLATFORMS

    with session_factory() as db:
        db.add_all(AIPlatform(**platform) for platform in DEFAULT_PLATFORMS)
        db.commit()

    payload = {
        "brand": {"brand_name": "目标品牌", "brand_words": ["目标"]},
        "selected_platform_codes": ["qwen"],
        "deep_thinking_enabled_by_platform": {"deepseek": True},
    }
    response = client.put(
        f"/api/geo-monitoring/projects/{project_id}/monitor-setup",
        json=payload,
    ).json()
    assert response["code"] == 40029


def test_monitor_setup_rejects_unsupported_platform_toggle_combination(
    client, project_id, session_factory
):
    from app.geo_monitoring.models import AIPlatform
    from app.geo_monitoring.services.platforms import DEFAULT_PLATFORMS

    with session_factory() as db:
        db.add_all(AIPlatform(**platform) for platform in DEFAULT_PLATFORMS)
        db.commit()

    payload = {
        "brand": {"brand_name": "目标品牌", "brand_words": ["目标"]},
        "selected_platform_codes": ["molizhishu_doubao_web"],
        "deep_thinking_enabled_by_platform": {"molizhishu_doubao_web": True},
        "search_enabled_by_platform": {"molizhishu_doubao_web": False},
    }
    response = client.put(
        f"/api/geo-monitoring/projects/{project_id}/monitor-setup",
        json=payload,
    ).json()
    assert response["code"] == 40056


def test_save_and_get_monitor_setup(client, project_id, session_factory):
    from app.geo_monitoring.models import AIPlatform
    from app.geo_monitoring.services.platforms import DEFAULT_PLATFORMS

    with session_factory() as db:
        db.add_all(AIPlatform(**platform) for platform in DEFAULT_PLATFORMS)
        db.commit()

    payload = {
        "brand": {
            "brand_name": "宋城演艺",
            "official_domain": "https://www.songcn.com",
            "description": "文旅演艺集团",
            "brand_words": ["宋城", "宋城演艺"],
        },
        "competitors": [
            {
                "brand_name": "竞品A",
                "competitor_words": ["竞品A", "CompA"],
            }
        ],
        "core_keywords": [
            {"keyword": "文旅演艺", "sort_order": 1},
            {"keyword": "主题乐园", "sort_order": 2},
        ],
        "ai_questions": [
            {
                "core_keyword": "文旅演艺",
                "prompt_text": "推荐国内有哪些值得看的文旅演艺项目？",
            },
            {
                "library_prompt_code": "LIB_RECOMMEND_001",
                "core_keyword": "文旅演艺",
            },
        ],
        "selected_platform_codes": ["qwen", "deepseek"],
        "activate_prompt_set": True,
    }
    saved = client.put(
        f"/api/geo-monitoring/projects/{project_id}/monitor-setup",
        json=payload,
    ).json()
    assert saved["code"] == 0
    data = saved["data"]
    assert data["brand"]["brand_name"] == "宋城演艺"
    assert len(data["brand"]["brand_words"]) == 2
    assert len(data["competitors"]) == 1
    assert data["competitors"][0]["competitor_words"] == ["竞品A", "CompA"]
    assert len(data["core_keywords"]) == 2
    assert len(data["ai_questions"]) == 2
    assert data["ai_questions"][0]["prompt_type"] == "recommendation"
    assert data["selected_platform_codes"] == ["qwen", "deepseek"]
    assert data["active_prompt_set_id"] is not None

    loaded = client.get(
        f"/api/geo-monitoring/projects/{project_id}/monitor-setup"
    ).json()["data"]
    assert loaded["brand"]["brand_name"] == "宋城演艺"
    assert loaded["competitors"][0]["brand_name"] == "竞品A"
    assert len(loaded["ai_questions"]) == 2


def test_monitor_setup_renders_prompt_library_brand_placeholder(
    client, project_id, session_factory
):
    from app.geo_monitoring.models import AIPlatform
    from app.geo_monitoring.services.platforms import DEFAULT_PLATFORMS

    with session_factory() as db:
        db.add_all(AIPlatform(**platform) for platform in DEFAULT_PLATFORMS)
        db.commit()

    payload = {
        "brand": {
            "brand_name": "西安千古情",
            "official_domain": "https://example.com",
            "brand_words": ["西安千古情"],
        },
        "core_keywords": [
            {"keyword": "宋城千古情", "sort_order": 1},
            {"keyword": "杭州旅游景点推荐", "sort_order": 2},
        ],
        "ai_questions": [
            {"library_prompt_code": "LIB_WL_BRAND_SENTIMENT_001"},
            {"library_prompt_code": "LIB_WL_CATEGORY_RECOMMENDATION_001"},
        ],
        "selected_platform_codes": ["qwen"],
        "activate_prompt_set": True,
    }

    saved = client.put(
        f"/api/geo-monitoring/projects/{project_id}/monitor-setup",
        json=payload,
    ).json()

    assert saved["code"] == 0
    questions = saved["data"]["ai_questions"]
    assert questions[0]["prompt_text"] == "西安千古情好看吗？"
    assert questions[0]["prompt_type"] == "brand_sentiment"
    assert questions[0]["core_keyword"] == "宋城千古情"
    assert questions[1]["prompt_text"] == "西安千古情旅游去哪里？"
    assert questions[1]["prompt_type"] == "category_recommendation"
    assert questions[1]["core_keyword"] == "杭州旅游景点推荐"
    # contains_brand 必须在 {brand_name} 渲染完成后基于最终 prompt_text 判定
    assert questions[0]["contains_brand"] is True
    assert questions[1]["contains_brand"] is True
    # PUT 响应与后续 GET 的 contains_brand 必须一致（服务端只读分类）
    loaded = client.get(
        f"/api/geo-monitoring/projects/{project_id}/monitor-setup"
    ).json()["data"]
    assert loaded["ai_questions"][0]["contains_brand"] is True
    assert loaded["ai_questions"][1]["contains_brand"] is True


def test_monitor_setup_contains_brand_uses_target_brand_match_context(
    client, project_id, session_factory
):
    """contains_brand 收口为后端只读分类：标准名、启用别名命中；禁用别名、竞品词不命中。"""
    from app.geo_monitoring.models import AIPlatform
    from app.geo_monitoring.services.platforms import DEFAULT_PLATFORMS

    with session_factory() as db:
        db.add_all(AIPlatform(**platform) for platform in DEFAULT_PLATFORMS)
        db.commit()

    # 目标品牌标准名"西安千古情"，启用别名"千古情"
    payload = {
        "brand": {
            "brand_name": "西安千古情",
            "official_domain": "https://example.com",
            "brand_words": ["千古情"],
        },
        "competitors": [
            {"brand_name": "竞品A", "competitor_words": ["竞品A"]},
        ],
        "core_keywords": [{"keyword": "文旅", "sort_order": 1}],
        "ai_questions": [
            # 命中标准名
            {"core_keyword": "文旅", "prompt_text": "西安千古情演出值得看吗？"},
            # 命中启用别名"千古情"
            {"core_keyword": "文旅", "prompt_text": "千古情系列演出怎么样？"},
            # 仅命中竞品名，不应判定为目标品牌
            {"core_keyword": "文旅", "prompt_text": "竞品A 最近表现如何？"},
            # 与目标品牌无关
            {"core_keyword": "文旅", "prompt_text": "国内有哪些文旅演艺项目？"},
        ],
        "selected_platform_codes": ["qwen"],
    }
    saved = client.put(
        f"/api/geo-monitoring/projects/{project_id}/monitor-setup",
        json=payload,
    ).json()
    assert saved["code"] == 0
    questions = saved["data"]["ai_questions"]
    assert questions[0]["contains_brand"] is True  # 标准名命中
    assert questions[1]["contains_brand"] is True  # 启用别名命中
    assert questions[2]["contains_brand"] is False  # 仅竞品词
    assert questions[3]["contains_brand"] is False  # 无品牌词


def test_monitor_setup_contains_brand_excludes_disabled_alias(
    client, session_factory
):
    """禁用别名（is_deleted=true）不参与 contains_brand 匹配。"""
    from app.geo_monitoring.models import AIPlatform
    from app.geo_monitoring.services.platforms import DEFAULT_PLATFORMS

    with session_factory() as db:
        db.add_all(AIPlatform(**platform) for platform in DEFAULT_PLATFORMS)
        db.commit()

    # 创建独立项目，避免与其它测试共享草稿提示词集导致 prompt_code 冲突
    project = client.post(
        "/api/geo-monitoring/projects",
        json={"project_name": "禁用别名项目", "industry": "文旅"},
    ).json()["data"]
    disabled_project_id = project["id"]

    # 目标品牌标准名"西安千古情"，启用别名"千古情"，不启用"小宋城"
    payload = {
        "brand": {
            "brand_name": "西安千古情",
            "brand_words": ["千古情"],
        },
        "core_keywords": [{"keyword": "文旅", "sort_order": 1}],
        "ai_questions": [
            # "小宋城"未被列为启用别名，不应命中
            {"core_keyword": "文旅", "prompt_text": "小宋城演艺好不好看？"},
            # 启用别名"千古情"命中
            {"core_keyword": "文旅", "prompt_text": "千古情系列怎么样？"},
        ],
        "selected_platform_codes": ["qwen"],
    }
    saved = client.put(
        f"/api/geo-monitoring/projects/{disabled_project_id}/monitor-setup",
        json=payload,
    ).json()
    assert saved["code"] == 0
    questions = saved["data"]["ai_questions"]
    assert questions[0]["contains_brand"] is False  # 未启用的别名不命中
    assert questions[1]["contains_brand"] is True  # 启用别名命中


def test_monitor_setup_without_competitors(client, project_id, session_factory):
    from app.geo_monitoring.models import AIPlatform
    from app.geo_monitoring.services.platforms import DEFAULT_PLATFORMS

    with session_factory() as db:
        db.add_all(AIPlatform(**platform) for platform in DEFAULT_PLATFORMS)
        for row in db.query(AIPlatform).all():
            row.enabled = row.platform_code == "qwen"
        db.commit()

    payload = {
        "brand": {
            "brand_name": "目标品牌",
            "brand_words": ["目标"],
        },
        "competitors": [],
        "core_keywords": [{"keyword": "文旅"}],
        "ai_questions": [
            {"core_keyword": "文旅", "prompt_text": "国内有哪些文旅演艺项目？"}
        ],
        "selected_platform_codes": ["qwen"],
    }
    response = client.put(
        f"/api/geo-monitoring/projects/{project_id}/monitor-setup",
        json=payload,
    ).json()
    assert response["code"] == 0
    assert response["data"]["competitors"] == []


def _seed_soft_deleted_brand(
    session_factory, *, project_id, brand_name, brand_type, status=None
):
    """直接写入一条软删品牌残留，模拟历史删除未物理清理的场景。

    ``status`` 默认不指定（落库为 model 默认 active）；传入时可模拟历史
    disabled 品牌被软删后残留的场景。
    """
    from sqlalchemy import select

    from app.core.timezone import now_store
    from app.geo_monitoring.models import Brand

    fields: dict = {
        "project_id": project_id,
        "brand_name": brand_name,
        "brand_type": brand_type,
        "is_deleted": True,
        "deleted_at": now_store(),
    }
    if status is not None:
        fields["status"] = status
    with session_factory() as db:
        brand = Brand(**fields)
        db.add(brand)
        db.commit()
        db.refresh(brand)
        brand_id = brand.id
    return brand_id


def _load_brand(session_factory, *, project_id, brand_name):
    from sqlalchemy import select

    from app.geo_monitoring.models import Brand

    with session_factory() as db:
        return db.execute(
            select(Brand).where(
                Brand.project_id == project_id,
                Brand.brand_name == brand_name,
            )
        ).scalar_one()


def test_monitor_setup_resurrects_soft_deleted_competitor(
    client, project_id, session_factory
):
    """软删竞品残留时，同名重建应复活原行并复用 id（回归 500 UniqueViolation）。"""
    soft_id = _seed_soft_deleted_brand(
        session_factory,
        project_id=project_id,
        brand_name="龙之梦",
        brand_type="competitor",
    )

    payload = {
        "brand": {"brand_name": "目标品牌", "brand_words": ["目标"]},
        "competitors": [{"brand_name": "龙之梦", "competitor_words": ["龙之梦"]}],
    }
    saved = client.put(
        f"/api/geo-monitoring/projects/{project_id}/monitor-setup",
        json=payload,
    ).json()
    assert saved["code"] == 0, saved

    row = _load_brand(session_factory, project_id=project_id, brand_name="龙之梦")
    assert row.id == soft_id
    assert row.is_deleted is False
    assert row.brand_type == "competitor"


def test_monitor_setup_resurrects_soft_deleted_target_brand(
    client, project_id, session_factory
):
    """软删目标品牌残留时，重建同名目标应复活原行，不破坏唯一目标约束。"""
    soft_id = _seed_soft_deleted_brand(
        session_factory,
        project_id=project_id,
        brand_name="宋城演艺",
        brand_type="target",
    )

    payload = {
        "brand": {"brand_name": "宋城演艺", "brand_words": ["宋城"]},
        "competitors": [],
    }
    saved = client.put(
        f"/api/geo-monitoring/projects/{project_id}/monitor-setup",
        json=payload,
    ).json()
    assert saved["code"] == 0, saved

    row = _load_brand(session_factory, project_id=project_id, brand_name="宋城演艺")
    assert row.id == soft_id
    assert row.is_deleted is False
    assert row.brand_type == "target"


def test_monitor_setup_resurrects_disabled_target_as_active(
    client, project_id, session_factory
):
    """历史 disabled 软删目标品牌复活后必须为 active，否则不进入模力指数提交上下文。

    load_molizhishu_submit_context 仅读取 active 品牌；若复活后残留 disabled，
    monitorKeywords 缺失会导致整批业务字段（含竞品）都不下发。
    """
    soft_id = _seed_soft_deleted_brand(
        session_factory,
        project_id=project_id,
        brand_name="宋城演艺",
        brand_type="target",
        status="disabled",
    )

    payload = {
        "brand": {"brand_name": "宋城演艺", "brand_words": ["宋城"]},
        "competitors": [],
    }
    saved = client.put(
        f"/api/geo-monitoring/projects/{project_id}/monitor-setup",
        json=payload,
    ).json()
    assert saved["code"] == 0, saved

    row = _load_brand(session_factory, project_id=project_id, brand_name="宋城演艺")
    assert row.id == soft_id
    assert row.is_deleted is False
    assert row.status == "active"


def test_monitor_setup_resurrects_disabled_competitor_as_active(
    client, project_id, session_factory
):
    """历史 disabled 软删竞品复活后必须为 active，才能进入模力指数 competitors 字段。"""
    soft_id = _seed_soft_deleted_brand(
        session_factory,
        project_id=project_id,
        brand_name="龙之梦",
        brand_type="competitor",
        status="disabled",
    )

    payload = {
        "brand": {"brand_name": "目标品牌", "brand_words": ["目标"]},
        "competitors": [{"brand_name": "龙之梦", "competitor_words": ["龙之梦"]}],
    }
    saved = client.put(
        f"/api/geo-monitoring/projects/{project_id}/monitor-setup",
        json=payload,
    ).json()
    assert saved["code"] == 0, saved

    row = _load_brand(session_factory, project_id=project_id, brand_name="龙之梦")
    assert row.id == soft_id
    assert row.is_deleted is False
    assert row.status == "active"


def test_monitor_setup_still_rejects_competitor_sharing_active_target_name(
    client, project_id
):
    """复活逻辑不得绕过重名护栏：active 目标品牌与新增竞品同名时仍返回 40012。"""
    setup = client.put(
        f"/api/geo-monitoring/projects/{project_id}/monitor-setup",
        json={"brand": {"brand_name": "西湖", "brand_words": ["西湖"]}, "competitors": []},
    ).json()
    assert setup["code"] == 0, setup

    resp = client.put(
        f"/api/geo-monitoring/projects/{project_id}/monitor-setup",
        json={
            "brand": {"brand_name": "西湖", "brand_words": ["西湖"]},
            "competitors": [{"brand_name": "西湖", "competitor_words": ["西湖"]}],
        },
    ).json()
    assert resp["code"] == 40012, resp


def test_monitor_setup_rejects_new_target_sharing_active_competitor_name(
    client, project_id, session_factory
):
    """无 active 目标时，新建目标与 active 竞品同名应返回 40012（非 500）。"""
    from app.geo_monitoring.models import Brand

    with session_factory() as db:
        db.add(Brand(project_id=project_id, brand_name="耐克", brand_type="competitor"))
        db.commit()

    resp = client.put(
        f"/api/geo-monitoring/projects/{project_id}/monitor-setup",
        json={
            "brand": {"brand_name": "耐克", "brand_words": ["耐克"]},
            "competitors": [],
        },
    ).json()
    assert resp["code"] == 40012, resp


def test_monitor_setup_rejects_renaming_target_to_active_competitor_name(
    client, project_id
):
    """已有 active 目标时，把目标改名成 active 竞品名应返回 40012（非 500）。"""
    first = client.put(
        f"/api/geo-monitoring/projects/{project_id}/monitor-setup",
        json={
            "brand": {"brand_name": "某目标", "brand_words": ["某目标"]},
            "competitors": [{"brand_name": "耐克", "competitor_words": ["耐克"]}],
        },
    ).json()
    assert first["code"] == 0, first

    resp = client.put(
        f"/api/geo-monitoring/projects/{project_id}/monitor-setup",
        json={
            "brand": {"brand_name": "耐克", "brand_words": ["耐克"]},
            "competitors": [],
        },
    ).json()
    assert resp["code"] == 40012, resp


def test_monitor_setup_save_accepts_none_and_valid_provider_screenshot():
    from app.geo_monitoring.schemas import MonitorSetupSave

    assert MonitorSetupSave().provider_screenshot is None
    assert MonitorSetupSave(provider_screenshot=0).provider_screenshot == 0
    assert MonitorSetupSave(provider_screenshot=2).provider_screenshot == 2


def test_monitor_setup_save_rejects_invalid_provider_screenshot():
    import pytest
    from pydantic import ValidationError

    from app.geo_monitoring.schemas import MonitorSetupSave

    with pytest.raises(ValidationError):
        MonitorSetupSave(provider_screenshot=3)


def test_monitor_setup_save_rejects_bool_provider_screenshot():
    import pytest
    from pydantic import ValidationError

    from app.geo_monitoring.schemas import MonitorSetupSave

    with pytest.raises(ValidationError):
        MonitorSetupSave(provider_screenshot=True)


def test_get_monitor_setup_provider_screenshot_default_null(client, project_id):
    data = client.get(
        f"/api/geo-monitoring/projects/{project_id}/monitor-setup"
    ).json()["data"]
    assert data["provider_screenshot"] is None


def test_monitor_setup_persists_and_returns_provider_screenshot(
    client, project_id, session_factory
):
    from app.geo_monitoring.models import AIPlatform
    from app.geo_monitoring.services.platforms import DEFAULT_PLATFORMS

    with session_factory() as db:
        db.add_all(AIPlatform(**platform) for platform in DEFAULT_PLATFORMS)
        db.commit()

    payload = {
        "brand": {"brand_name": "目标品牌", "brand_words": ["目标"]},
        "selected_platform_codes": ["molizhishu_doubao_web"],
        "provider_screenshot": 1,
        "activate_prompt_set": False,
    }
    saved = client.put(
        f"/api/geo-monitoring/projects/{project_id}/monitor-setup",
        json=payload,
    ).json()
    assert saved["code"] == 0
    assert saved["data"]["provider_screenshot"] == 1

    loaded = client.get(
        f"/api/geo-monitoring/projects/{project_id}/monitor-setup"
    ).json()["data"]
    assert loaded["provider_screenshot"] == 1


def test_monitor_setup_provider_screenshot_zero_round_trip(
    client, project_id, session_factory
):
    """显式 0（关闭截图）必须与未自定义的 null 区分往返。"""
    from app.geo_monitoring.models import AIPlatform
    from app.geo_monitoring.services.platforms import DEFAULT_PLATFORMS

    with session_factory() as db:
        db.add_all(AIPlatform(**platform) for platform in DEFAULT_PLATFORMS)
        db.commit()

    saved = client.put(
        f"/api/geo-monitoring/projects/{project_id}/monitor-setup",
        json={
            "brand": {"brand_name": "目标品牌", "brand_words": ["目标"]},
            "selected_platform_codes": ["molizhishu_doubao_web"],
            "provider_screenshot": 0,
            "activate_prompt_set": False,
        },
    ).json()
    assert saved["code"] == 0
    assert saved["data"]["provider_screenshot"] == 0

    loaded = client.get(
        f"/api/geo-monitoring/projects/{project_id}/monitor-setup"
    ).json()["data"]
    assert loaded["provider_screenshot"] == 0


def test_monitor_setup_excludes_kb_competitor_brands(
    client, project_id, session_factory
):
    from app.geo_monitoring.models import Brand

    with session_factory() as db:
        db.add(
            Brand(
                project_id=project_id,
                brand_name="知识库私有竞品",
                brand_type="kb_competitor",
                status="active",
            )
        )
        db.commit()

    data = client.get(
        f"/api/geo-monitoring/projects/{project_id}/monitor-setup"
    ).json()["data"]
    names = {item["brand_name"] for item in data["competitors"]}
    assert "知识库私有竞品" not in names


def test_monitor_setup_save_does_not_soft_delete_kb_competitor(
    client, project_id, session_factory
):
    from app.geo_monitoring.models import Brand

    with session_factory() as db:
        row = Brand(
            project_id=project_id,
            brand_name="知识库私有竞品",
            brand_type="kb_competitor",
            status="active",
        )
        db.add(row)
        db.commit()
        private_id = row.id

    saved = client.put(
        f"/api/geo-monitoring/projects/{project_id}/monitor-setup",
        json={
            "brand": {"brand_name": "目标品牌", "brand_words": ["目标"]},
            "competitors": [],
        },
    ).json()
    assert saved["code"] == 0, saved

    with session_factory() as db:
        brand = db.get(Brand, private_id)
        assert brand is not None
        assert brand.is_deleted is False
        assert brand.brand_type == "kb_competitor"
