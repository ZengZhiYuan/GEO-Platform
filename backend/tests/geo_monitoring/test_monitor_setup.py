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
    from app.geo_monitoring.models import MonitorProject

    with session_factory() as db:
        project = MonitorProject(project_name="禁用别名项目", status="active")
        db.add(project)
        db.commit()
        disabled_project_id = project.id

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


# ---------- 保存幂等化：配置未变不新建 PromptSet 版本 ----------


def _seed_setup_platforms(session_factory):
    from app.geo_monitoring.models import AIPlatform
    from app.geo_monitoring.services.platforms import DEFAULT_PLATFORMS

    with session_factory() as db:
        db.add_all(AIPlatform(**platform) for platform in DEFAULT_PLATFORMS)
        db.commit()


def _full_setup_payload(**overrides):
    """五维完整的保存载荷；ai_questions 为手写文本（不依赖词库），保证可稳定回传。"""
    payload = {
        "brand": {
            "brand_name": "宋城演艺",
            "official_domain": "https://www.songcn.com",
            "description": "文旅演艺集团",
            "brand_words": ["宋城", "宋城演艺"],
        },
        "competitors": [
            {"brand_name": "竞品A", "competitor_words": ["竞品A", "CompA"]},
        ],
        "core_keywords": [
            {"keyword": "文旅演艺", "description": "文旅演艺相关", "sort_order": 1},
            {"keyword": "主题乐园", "description": "主题乐园相关", "sort_order": 2},
        ],
        "ai_questions": [
            {
                "core_keyword": "文旅演艺",
                "prompt_text": "推荐国内有哪些值得看的文旅演艺项目？",
            },
            {
                "core_keyword": "主题乐园",
                "prompt_text": "国内有哪些热门的主题乐园？",
            },
        ],
        "selected_platform_codes": ["molizhishu_deepseek_web"],
        "deep_thinking_enabled_by_platform": {"molizhishu_deepseek_web": True},
        "search_enabled_by_platform": {"molizhishu_deepseek_web": True},
        "provider_screenshot": 1,
        "activate_prompt_set": True,
        "monitor_frequency": [
            {
                "name": "每日上午监测",
                "cron_expr": "0 9 * * *",
                "timezone": "Asia/Shanghai",
                "enabled": True,
                "misfire_policy": "fire_once",
            },
            {
                "name": "每日下午监测",
                "cron_expr": "0 18 * * *",
                "timezone": "Asia/Shanghai",
                "enabled": True,
                "misfire_policy": "fire_once",
            },
        ],
    }
    payload.update(overrides)
    return payload


def _echo_questions(data):
    """按 GET 返回的 ai_questions 构造可回传的保存载荷（含 prompt_code/prompt_type）。"""
    return [
        {
            "core_keyword": item["core_keyword"],
            "prompt_text": item["prompt_text"],
            "prompt_type": item["prompt_type"],
            "prompt_code": item["prompt_code"],
        }
        for item in data["ai_questions"]
    ]


def _load_prompt_set(session_factory, *, project_id, status):
    from app.geo_monitoring.models import PromptSet
    from sqlalchemy import select

    with session_factory() as db:
        return db.execute(
            select(PromptSet).where(
                PromptSet.project_id == project_id,
                PromptSet.status == status,
                PromptSet.is_deleted.is_(False),
            )
        ).scalar_one_or_none()


def _load_prompt_row_ids(session_factory, *, prompt_set_id):
    from app.geo_monitoring.models import Prompt
    from sqlalchemy import select

    with session_factory() as db:
        return set(
            db.execute(
                select(Prompt.id).where(
                    Prompt.prompt_set_id == prompt_set_id,
                    Prompt.is_deleted.is_(False),
                )
            )
            .scalars()
            .all()
        )


def _load_prompt_set_count(session_factory, *, project_id):
    from app.geo_monitoring.models import PromptSet
    from sqlalchemy import func, select

    with session_factory() as db:
        return db.execute(
            select(func.count())
            .select_from(PromptSet)
            .where(
                PromptSet.project_id == project_id,
                PromptSet.is_deleted.is_(False),
            )
        ).scalar_one()


def _save_setup(client, project_id, payload):
    return client.put(
        f"/api/geo-monitoring/projects/{project_id}/monitor-setup",
        json=payload,
    ).json()


def _frequency(name, cron_expr):
    return {
        "name": name,
        "cron_expr": cron_expr,
        "timezone": "Asia/Shanghai",
        "enabled": True,
        "misfire_policy": "fire_once",
    }


def _load_schedule_rows(session_factory, project_id, *, only_active=True):
    """读取调度行的 id、next_run_at、updated_at 与静态字段，按 name/id 排序。

    幂等断言必须覆盖 ID 与 next_run_at/updated_at，才能证明"零调度写入"。
    """
    from sqlalchemy import select

    from app.models.schedule import GeoSchedule

    with session_factory() as db:
        query = select(GeoSchedule).where(
            GeoSchedule.scope_id == project_id,
        )
        if only_active:
            query = query.where(GeoSchedule.is_deleted.is_(False))
        rows = db.execute(query).scalars().all()
    return sorted(
        (
            row.id,
            row.name,
            row.cron_expr,
            row.timezone,
            row.enabled,
            row.misfire_policy,
            row.next_run_at,
            row.updated_at,
        )
        for row in rows
    )


def _load_active_schedule_rows(session_factory, project_id):
    return _load_schedule_rows(session_factory, project_id, only_active=True)


def _load_all_schedule_rows(session_factory, project_id):
    """有效 + 软删除调度行全量（回滚断言需要）。"""
    return _load_schedule_rows(session_factory, project_id, only_active=False)


# ---------- 多频次调度配置：GET 回填与 PUT 事务式协调 ----------


def _seed_platform_schedule(session_factory) -> int:
    """global 平台调度行：不得被 monitor_frequency 读取或替换。"""
    from datetime import UTC, datetime

    from app.models.schedule import GeoSchedule

    with session_factory() as db:
        row = GeoSchedule(
            code="platform.skeleton_reconcile",
            name="平台骨架协调",
            task_class="system",
            task_type="skeleton_reconciliation",
            scope_type="platform",
            managed_by="platform",
            trigger_type="interval",
            interval_seconds=60,
            timezone=None,
            anchor_at=datetime(2026, 1, 1, 0, 0, tzinfo=UTC),
            task_payload={},
            enabled=True,
            misfire_policy="fire_once",
        )
        db.add(row)
        db.commit()
        return row.id


def test_get_monitor_setup_frequency_excludes_platform_rows(
    client, project_id, session_factory
):
    _seed_setup_platforms(session_factory)
    platform_id = _seed_platform_schedule(session_factory)

    data = client.get(
        f"/api/geo-monitoring/projects/{project_id}/monitor-setup"
    ).json()["data"]

    assert data["monitor_frequency"] == []
    assert platform_id is not None


def test_reconcile_monitor_frequency_ignores_platform_rows(
    client, project_id, session_factory
):
    _seed_setup_platforms(session_factory)
    platform_id = _seed_platform_schedule(session_factory)

    saved = _save_setup(
        client,
        project_id,
        _full_setup_payload(
            monitor_frequency=[_frequency("每日监测", "0 9 * * *")]
        ),
    )
    assert saved["code"] == 0, saved
    assert [item["name"] for item in saved["data"]["monitor_frequency"]] == [
        "每日监测"
    ]

    with session_factory() as db:
        from app.models.schedule import GeoSchedule

        platform = db.get(GeoSchedule, platform_id)
        assert platform.is_deleted is False
        assert platform.enabled is True
        assert platform.deleted_at is None


def test_save_monitor_setup_monitor_frequency_is_unordered_idempotent(
    client, project_id, session_factory
):
    _seed_setup_platforms(session_factory)
    first = _save_setup(client, project_id, _full_setup_payload())
    before = _load_active_schedule_rows(session_factory, project_id)

    payload = _full_setup_payload(
        ai_questions=_echo_questions(first["data"]),
        monitor_frequency=list(reversed(first["data"]["monitor_frequency"])),
    )
    second = _save_setup(client, project_id, payload)

    assert second["code"] == 0
    assert _load_active_schedule_rows(session_factory, project_id) == before
    assert (
        second["data"]["active_prompt_set_id"]
        == first["data"]["active_prompt_set_id"]
    )


def test_get_monitor_setup_frequency_returns_static_fields_sorted_by_name(
    client, project_id, session_factory
):
    _seed_setup_platforms(session_factory)
    payload = _full_setup_payload(
        monitor_frequency=[
            _frequency("每周四监测", "0 9 * * thu"),
            _frequency("每周一监测", "0 9 * * mon"),
        ],
    )
    saved = _save_setup(client, project_id, payload)
    assert saved["code"] == 0, saved
    items = saved["data"]["monitor_frequency"]
    assert [item["name"] for item in items] == ["每周一监测", "每周四监测"]
    for item in items:
        assert set(item) == {"name", "cron_expr", "timezone", "enabled", "misfire_policy"}

    loaded = client.get(
        f"/api/geo-monitoring/projects/{project_id}/monitor-setup"
    ).json()["data"]
    assert loaded["monitor_frequency"] == items


def test_save_monitor_setup_missing_or_empty_frequency_keeps_rows(
    client, project_id, session_factory
):
    _seed_setup_platforms(session_factory)
    first = _save_setup(client, project_id, _full_setup_payload())
    before = _load_active_schedule_rows(session_factory, project_id)

    payload = _full_setup_payload(ai_questions=_echo_questions(first["data"]))
    payload.pop("monitor_frequency")
    missing = _save_setup(client, project_id, payload)
    assert missing["code"] == 0, missing
    assert _load_active_schedule_rows(session_factory, project_id) == before

    payload = _full_setup_payload(
        ai_questions=_echo_questions(first["data"]),
        monitor_frequency=[],
    )
    empty = _save_setup(client, project_id, payload)
    assert empty["code"] == 0, empty
    assert _load_active_schedule_rows(session_factory, project_id) == before


def test_save_monitor_setup_changed_cron_soft_deletes_old_and_creates_new(
    client, project_id, session_factory
):
    _seed_setup_platforms(session_factory)
    first = _save_setup(client, project_id, _full_setup_payload())
    before_ids = {row[0] for row in _load_active_schedule_rows(session_factory, project_id)}
    assert len(before_ids) == 2

    payload = _full_setup_payload(
        ai_questions=_echo_questions(first["data"]),
        monitor_frequency=[
            _frequency("每日上午监测", "0 10 * * *"),
            _frequency("每日下午监测", "0 18 * * *"),
        ],
    )
    second = _save_setup(client, project_id, payload)
    assert second["code"] == 0, second

    after = _load_active_schedule_rows(session_factory, project_id)
    assert len(after) == 2
    assert {row[0] for row in after}.isdisjoint(before_ids)

    from sqlalchemy import select

    from app.models.schedule import GeoSchedule

    with session_factory() as db:
        old_rows = db.execute(
            select(GeoSchedule).where(GeoSchedule.is_deleted.is_(True))
        ).scalars().all()
    assert len(old_rows) == 2
    assert all(row.enabled is False for row in old_rows)
    assert all(row.deleted_at is not None for row in old_rows)


def test_save_monitor_setup_invalid_timezone_rolls_back_everything(
    client, project_id, session_factory
):
    _seed_setup_platforms(session_factory)
    first = _save_setup(client, project_id, _full_setup_payload())
    assert first["code"] == 0, first
    active_id = first["data"]["active_prompt_set_id"]
    version_no = _load_prompt_set(
        session_factory, project_id=project_id, status="active"
    ).version_no
    prompt_ids = _load_prompt_row_ids(session_factory, prompt_set_id=active_id)
    schedules_before = _load_all_schedule_rows(session_factory, project_id)

    payload = _full_setup_payload(
        ai_questions=_echo_questions(first["data"]),
        monitor_frequency=[
            {
                **_frequency("每日上午监测", "0 9 * * *"),
                "timezone": "Not/AZone",
            },
        ],
    )
    response = _save_setup(client, project_id, payload)
    assert response["code"] == 40051

    # 业务配置与调度均维持保存前状态
    assert _load_prompt_set(
        session_factory, project_id=project_id, status="active"
    ).version_no == version_no
    assert _load_prompt_row_ids(session_factory, prompt_set_id=active_id) == prompt_ids
    assert _load_all_schedule_rows(session_factory, project_id) == schedules_before


def test_save_monitor_setup_invalid_cron_rolls_back_everything(
    client, project_id, session_factory
):
    _seed_setup_platforms(session_factory)
    first = _save_setup(client, project_id, _full_setup_payload())
    assert first["code"] == 0, first
    active_id = first["data"]["active_prompt_set_id"]
    version_no = _load_prompt_set(
        session_factory, project_id=project_id, status="active"
    ).version_no
    prompt_ids = _load_prompt_row_ids(session_factory, prompt_set_id=active_id)
    schedules_before = _load_all_schedule_rows(session_factory, project_id)

    payload = _full_setup_payload(
        brand={"brand_name": "不应落库的品牌", "brand_words": ["不应落库"]},
        ai_questions=_echo_questions(first["data"]),
        monitor_frequency=[_frequency("每日上午监测", "not a cron")],
    )
    response = _save_setup(client, project_id, payload)
    assert response["code"] == 40050

    # 品牌、PromptSet、有效/已删除调度行均维持保存前状态
    from sqlalchemy import select

    with session_factory() as db:
        from app.geo_monitoring.models import Brand, MonitorProject

        brand = db.execute(
            select(Brand).where(
                Brand.project_id == project_id,
                Brand.brand_type == "target",
                Brand.is_deleted.is_(False),
            )
        ).scalar_one()
        assert brand.brand_name == "宋城演艺"
        assert db.get(MonitorProject, project_id).official_domain == "https://www.songcn.com"
    assert _load_prompt_set(
        session_factory, project_id=project_id, status="active"
    ).version_no == version_no
    assert _load_prompt_row_ids(session_factory, prompt_set_id=active_id) == prompt_ids
    assert _load_all_schedule_rows(session_factory, project_id) == schedules_before


def test_save_monitor_setup_toggle_only_does_not_roll_version(
    client, project_id, session_factory
):
    """仅修改思考/截图等采集开关（五维配置未变）时，不新建/激活版本，版本号不滚动。"""
    _seed_setup_platforms(session_factory)

    first = _save_setup(client, project_id, _full_setup_payload())
    assert first["code"] == 0, first
    active_id = first["data"]["active_prompt_set_id"]
    active = _load_prompt_set(session_factory, project_id=project_id, status="active")
    assert active is not None and active.id == active_id
    version_no = active.version_no
    prompt_ids = _load_prompt_row_ids(session_factory, prompt_set_id=active_id)

    payload2 = _full_setup_payload(
        deep_thinking_enabled_by_platform={"molizhishu_deepseek_web": False},
        provider_screenshot=2,
        ai_questions=_echo_questions(first["data"]),
    )
    second = _save_setup(client, project_id, payload2)
    assert second["code"] == 0, second
    data = second["data"]

    # 版本不滚动：active 集不变、无草稿、Prompt 行不变
    assert data["active_prompt_set_id"] == active_id
    assert data["draft_prompt_set_id"] is None
    active_after = _load_prompt_set(
        session_factory, project_id=project_id, status="active"
    )
    assert active_after.version_no == version_no
    assert (
        _load_prompt_row_ids(session_factory, prompt_set_id=active_id) == prompt_ids
    )
    # 采集开关已更新
    assert data["deep_thinking_enabled_by_platform"] == {
        "molizhishu_deepseek_web": False
    }
    assert data["provider_screenshot"] == 2


def test_save_monitor_setup_question_change_rolls_version(
    client, project_id, session_factory
):
    """问题集任一问题文本变化 → 新版本激活、旧版本归档。"""
    _seed_setup_platforms(session_factory)

    first = _save_setup(client, project_id, _full_setup_payload())
    assert first["code"] == 0, first
    old_active_id = first["data"]["active_prompt_set_id"]

    questions = _echo_questions(first["data"])
    questions[0]["prompt_text"] = "推荐国内有哪些必看的文旅演艺项目？"
    second = _save_setup(
        client, project_id, _full_setup_payload(ai_questions=questions)
    )
    assert second["code"] == 0, second
    new_active_id = second["data"]["active_prompt_set_id"]
    assert new_active_id != old_active_id

    old_active = _load_prompt_set(
        session_factory, project_id=project_id, status="archived"
    )
    assert old_active is not None and old_active.id == old_active_id
    new_active = _load_prompt_set(
        session_factory, project_id=project_id, status="active"
    )
    assert new_active.version_no != old_active.version_no


def test_save_monitor_setup_platform_change_rolls_version(
    client, project_id, session_factory
):
    """平台选择变化 → 新版本激活（即使问题文本未变）。"""
    _seed_setup_platforms(session_factory)

    first = _save_setup(client, project_id, _full_setup_payload())
    assert first["code"] == 0, first
    old_active_id = first["data"]["active_prompt_set_id"]

    second = _save_setup(
        client,
        project_id,
        _full_setup_payload(
            selected_platform_codes=[
                "molizhishu_deepseek_web",
                "molizhishu_doubao_web",
            ],
            ai_questions=_echo_questions(first["data"]),
        ),
    )
    assert second["code"] == 0, second
    assert second["data"]["active_prompt_set_id"] != old_active_id


def test_save_monitor_setup_brand_change_rolls_version(
    client, project_id, session_factory
):
    """目标品牌别名词变化 → 新版本激活。"""
    _seed_setup_platforms(session_factory)

    first = _save_setup(client, project_id, _full_setup_payload())
    assert first["code"] == 0, first
    old_active_id = first["data"]["active_prompt_set_id"]

    brand = dict(first["data"]["brand"])
    brand["brand_words"] = ["宋城", "宋城演艺", "宋城千古情"]
    second = _save_setup(
        client,
        project_id,
        _full_setup_payload(
            brand=brand,
            ai_questions=_echo_questions(first["data"]),
        ),
    )
    assert second["code"] == 0, second
    assert second["data"]["active_prompt_set_id"] != old_active_id


def test_save_monitor_setup_core_keyword_change_rolls_version(
    client, project_id, session_factory
):
    """核心词描述变化 → 新版本激活。"""
    _seed_setup_platforms(session_factory)

    first = _save_setup(client, project_id, _full_setup_payload())
    assert first["code"] == 0, first
    old_active_id = first["data"]["active_prompt_set_id"]

    keywords = [dict(item) for item in first["data"]["core_keywords"]]
    keywords[0]["description"] = "文旅演艺相关（更新）"
    second = _save_setup(
        client,
        project_id,
        _full_setup_payload(
            core_keywords=keywords,
            ai_questions=_echo_questions(first["data"]),
        ),
    )
    assert second["code"] == 0, second
    assert second["data"]["active_prompt_set_id"] != old_active_id


def test_save_monitor_setup_competitor_change_rolls_version(
    client, project_id, session_factory
):
    """竞品别名词变化 → 新版本激活。"""
    _seed_setup_platforms(session_factory)

    first = _save_setup(client, project_id, _full_setup_payload())
    assert first["code"] == 0, first
    old_active_id = first["data"]["active_prompt_set_id"]

    competitors = [dict(item) for item in first["data"]["competitors"]]
    competitors[0]["competitor_words"] = ["竞品A", "CompA", "竞品甲"]
    second = _save_setup(
        client,
        project_id,
        _full_setup_payload(
            competitors=competitors,
            ai_questions=_echo_questions(first["data"]),
        ),
    )
    assert second["code"] == 0, second
    assert second["data"]["active_prompt_set_id"] != old_active_id


def test_save_monitor_setup_draft_edit_then_publish_rolls_once(
    client, project_id, session_factory
):
    """草稿编辑流程：先存草稿（不激活）、后发布只滚一次；再改问题发布新版本。"""
    _seed_setup_platforms(session_factory)

    draft_saved = _save_setup(
        client, project_id, _full_setup_payload(activate_prompt_set=False)
    )
    assert draft_saved["code"] == 0, draft_saved
    draft_id = draft_saved["data"]["draft_prompt_set_id"]
    assert draft_id is not None
    assert draft_saved["data"]["active_prompt_set_id"] is None

    # 发布草稿：同内容 + activate=true → 草稿成为 active
    published = _save_setup(
        client, project_id, _full_setup_payload(activate_prompt_set=True)
    )
    assert published["code"] == 0, published
    assert published["data"]["active_prompt_set_id"] == draft_id
    assert published["data"]["draft_prompt_set_id"] is None
    active = _load_prompt_set(session_factory, project_id=project_id, status="active")
    assert active.id == draft_id
    published_version = active.version_no

    # 再改问题发布 → 新版本，旧版本归档
    questions = _echo_questions(published["data"])
    questions[0]["prompt_text"] = "推荐国内有哪些必看的文旅演艺项目？"
    rolled = _save_setup(
        client, project_id, _full_setup_payload(ai_questions=questions)
    )
    assert rolled["code"] == 0, rolled
    assert rolled["data"]["active_prompt_set_id"] != draft_id
    archived = _load_prompt_set(
        session_factory, project_id=project_id, status="archived"
    )
    assert archived is not None and archived.id == draft_id
    new_active = _load_prompt_set(
        session_factory, project_id=project_id, status="active"
    )
    assert new_active.version_no != published_version


def test_save_monitor_setup_clone_publish_skipped_when_unchanged(
    client, project_id, session_factory
):
    """原样重放保存（activate=true）不新建 PromptSet 行、不激活空版本。"""
    _seed_setup_platforms(session_factory)

    first = _save_setup(client, project_id, _full_setup_payload())
    assert first["code"] == 0, first
    active_id = first["data"]["active_prompt_set_id"]

    second = _save_setup(client, project_id, _full_setup_payload())
    assert second["code"] == 0, second
    assert second["data"]["active_prompt_set_id"] == active_id
    assert second["data"]["draft_prompt_set_id"] is None
    assert _load_prompt_set_count(session_factory, project_id=project_id) == 1


def test_save_monitor_setup_empty_questions_keeps_draft_prompts(
    client, project_id, session_factory
):
    """空 ai_questions 不清空既有草稿的 Prompt 行（现状行为回归）。"""
    _seed_setup_platforms(session_factory)

    first = _save_setup(
        client, project_id, _full_setup_payload(activate_prompt_set=False)
    )
    assert first["code"] == 0, first
    draft_id = first["data"]["draft_prompt_set_id"]
    prompt_ids = _load_prompt_row_ids(session_factory, prompt_set_id=draft_id)
    assert len(prompt_ids) == 2

    second = _save_setup(
        client,
        project_id,
        _full_setup_payload(ai_questions=[], activate_prompt_set=False),
    )
    assert second["code"] == 0, second
    assert second["data"]["draft_prompt_set_id"] == draft_id
    assert (
        _load_prompt_row_ids(session_factory, prompt_set_id=draft_id) == prompt_ids
    )


def test_save_monitor_setup_invalid_keyword_still_rejected_on_unchanged_save(
    client, project_id, session_factory
):
    """归一化校验无条件执行：未变保存中引用不存在的核心词仍返回 40027。"""
    _seed_setup_platforms(session_factory)

    first = _save_setup(client, project_id, _full_setup_payload())
    assert first["code"] == 0, first

    questions = _echo_questions(first["data"])
    questions[1]["core_keyword"] = "不存在的核心词"
    response = _save_setup(
        client, project_id, _full_setup_payload(ai_questions=questions)
    )
    assert response["code"] == 40027, response


def test_save_monitor_setup_draft_same_question_edited_twice(
    client, project_id, session_factory
):
    """同一草稿连续两次修改同一 prompt_code 的问题：原地更新，不触发唯一约束。"""
    _seed_setup_platforms(session_factory)
    first = _save_setup(
        client, project_id, _full_setup_payload(activate_prompt_set=False)
    )
    assert first["code"] == 0, first
    draft_id = first["data"]["draft_prompt_set_id"]
    assert draft_id is not None

    def questions_with_text(text):
        data = client.get(
            f"/api/geo-monitoring/projects/{project_id}/monitor-setup"
        ).json()["data"]
        questions = _echo_questions(data)
        questions[0]["prompt_text"] = text
        return questions

    second = _save_setup(
        client,
        project_id,
        _full_setup_payload(
            activate_prompt_set=False,
            ai_questions=questions_with_text("第二次修改的问题文本 A"),
        ),
    )
    assert second["code"] == 0, second
    assert second["data"]["draft_prompt_set_id"] == draft_id

    third = _save_setup(
        client,
        project_id,
        _full_setup_payload(
            activate_prompt_set=False,
            ai_questions=questions_with_text("第三次修改的问题文本 B"),
        ),
    )
    assert third["code"] == 0, third
    assert third["data"]["draft_prompt_set_id"] == draft_id


def test_save_monitor_setup_structural_draft_publish(
    client, project_id, session_factory
):
    """已有 active 后仅改平台保存草稿，再以相同内容发布可正常激活（旧版本归档）。"""
    _seed_setup_platforms(session_factory)
    first = _save_setup(client, project_id, _full_setup_payload())
    assert first["code"] == 0, first
    active_id = first["data"]["active_prompt_set_id"]

    # 仅增加一个平台，activate=false 存草稿
    draft_payload = _full_setup_payload(
        activate_prompt_set=False,
        selected_platform_codes=["molizhishu_deepseek_web", "molizhishu_doubao_web"],
        deep_thinking_enabled_by_platform={"molizhishu_deepseek_web": True},
        search_enabled_by_platform={
            "molizhishu_deepseek_web": True,
            "molizhishu_doubao_web": True,
        },
    )
    second = _save_setup(client, project_id, draft_payload)
    assert second["code"] == 0, second
    draft_id = second["data"]["draft_prompt_set_id"]
    assert draft_id is not None and draft_id != active_id

    # 相同内容 activate=true 发布：草稿成为 active，旧版本归档
    third = _save_setup(
        client,
        project_id,
        {
            **draft_payload,
            "activate_prompt_set": True,
        },
    )
    assert third["code"] == 0, third
    assert third["data"]["active_prompt_set_id"] == draft_id
    assert third["data"]["draft_prompt_set_id"] is None
    archived = _load_prompt_set(session_factory, project_id=project_id, status="archived")
    assert archived is not None and archived.id == active_id


def test_save_monitor_setup_501_questions_idempotent(
    client, project_id, session_factory
):
    """超过单页 500 条限制时重复保存同一 501 题配置不滚版本。"""
    _seed_setup_platforms(session_factory)
    questions = [
        {"core_keyword": "文旅演艺", "prompt_text": f"推荐文旅问题 {i:03d} 的内容"}
        for i in range(1, 502)
    ]
    payload = _full_setup_payload(ai_questions=questions)
    first = _save_setup(client, project_id, payload)
    assert first["code"] == 0, first
    active_id = first["data"]["active_prompt_set_id"]
    prompt_set_count = _load_prompt_set_count(session_factory, project_id=project_id)

    second = _save_setup(client, project_id, payload)
    assert second["code"] == 0, second
    assert second["data"]["active_prompt_set_id"] == active_id
    assert _load_prompt_set_count(session_factory, project_id=project_id) == prompt_set_count


def test_save_monitor_setup_revert_to_active_discards_stale_draft(
    client, project_id, session_factory
):
    """回退保存为 active 配置时丢弃内容不同的旧草稿，响应不再混合 active/draft 配置。"""
    _seed_setup_platforms(session_factory)
    active_payload = _full_setup_payload(
        selected_platform_codes=["molizhishu_deepseek_web"],
        deep_thinking_enabled_by_platform={"molizhishu_deepseek_web": True},
        search_enabled_by_platform={"molizhishu_deepseek_web": True},
        ai_questions=[
            {"core_keyword": "文旅演艺", "prompt_text": "Active question"},
        ],
    )
    first = _save_setup(client, project_id, active_payload)
    assert first["code"] == 0, first
    active_id = first["data"]["active_prompt_set_id"]

    draft_payload = _full_setup_payload(
        activate_prompt_set=False,
        selected_platform_codes=["molizhishu_deepseek_web", "molizhishu_doubao_web"],
        deep_thinking_enabled_by_platform={"molizhishu_deepseek_web": True},
        search_enabled_by_platform={
            "molizhishu_deepseek_web": True,
            "molizhishu_doubao_web": True,
        },
        ai_questions=[
            {"core_keyword": "文旅演艺", "prompt_text": "Draft question"},
        ],
    )
    second = _save_setup(client, project_id, draft_payload)
    assert second["code"] == 0, second
    draft_id = second["data"]["draft_prompt_set_id"]
    assert draft_id is not None and draft_id != active_id

    # 回退保存为 active 配置：旧草稿应被丢弃，响应全部来自 active
    third = _save_setup(client, project_id, active_payload)
    assert third["code"] == 0, third
    data = third["data"]
    assert data["active_prompt_set_id"] == active_id
    assert data["draft_prompt_set_id"] is None
    assert data["selected_platform_codes"] == ["molizhishu_deepseek_web"]
    assert [q["prompt_text"] for q in data["ai_questions"]] == ["Active question"]
    assert _load_prompt_set(session_factory, project_id=project_id, status="draft") is None
