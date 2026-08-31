import pytest
from types import SimpleNamespace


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


def _minimal_questions_payload(**overrides):
    """带最小问题集的轻量保存载荷：首次保存必须提供有效问题。"""
    payload = {
        "brand": {"brand_name": "目标品牌", "brand_words": ["目标"]},
        "competitors": [],
        "ai_questions": [
            {"prompt_text": "国内有哪些文旅演艺项目？", "prompt_code": "Q001"}
        ],
    }
    payload.update(overrides)
    return payload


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

    payload = _minimal_questions_payload(
        competitors=[{"brand_name": "龙之梦", "competitor_words": ["龙之梦"]}],
    )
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

    payload = _minimal_questions_payload(
        brand={"brand_name": "宋城演艺", "brand_words": ["宋城"]},
    )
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

    payload = _minimal_questions_payload(
        brand={"brand_name": "宋城演艺", "brand_words": ["宋城"]},
    )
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

    payload = _minimal_questions_payload(
        competitors=[{"brand_name": "龙之梦", "competitor_words": ["龙之梦"]}],
    )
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
        json=_minimal_questions_payload(
            brand={"brand_name": "西湖", "brand_words": ["西湖"]},
            competitors=[],
        ),
    ).json()
    assert setup["code"] == 0, setup

    resp = client.put(
        f"/api/geo-monitoring/projects/{project_id}/monitor-setup",
        json=_minimal_questions_payload(
            brand={"brand_name": "西湖", "brand_words": ["西湖"]},
            competitors=[{"brand_name": "西湖", "competitor_words": ["西湖"]}],
        ),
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
        json=_minimal_questions_payload(
            brand={"brand_name": "某目标", "brand_words": ["某目标"]},
            competitors=[{"brand_name": "耐克", "competitor_words": ["耐克"]}],
        ),
    ).json()
    assert first["code"] == 0, first

    resp = client.put(
        f"/api/geo-monitoring/projects/{project_id}/monitor-setup",
        json=_minimal_questions_payload(
            brand={"brand_name": "耐克", "brand_words": ["耐克"]},
            competitors=[],
        ),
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
        "competitors": [],
        "ai_questions": [
            {"prompt_text": "国内有哪些文旅演艺项目？", "prompt_code": "Q001"}
        ],
        "selected_platform_codes": ["molizhishu_doubao_web"],
        "provider_screenshot": 1,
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
            "competitors": [],
            "ai_questions": [
                {"prompt_text": "国内有哪些文旅演艺项目？", "prompt_code": "Q001"}
            ],
            "selected_platform_codes": ["molizhishu_doubao_web"],
            "provider_screenshot": 0,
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
        json=_minimal_questions_payload(
            brand={"brand_name": "目标品牌", "brand_words": ["目标"]},
            competitors=[],
        ),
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


# ---------- 语义差异化保存：审计快照与 no-op / 竞品隔离回归 ----------


def _load_target_brand(db, project_id):
    from app.geo_monitoring.models import Brand
    from sqlalchemy import select

    return db.execute(
        select(Brand).where(
            Brand.project_id == project_id,
            Brand.brand_type == "target",
            Brand.is_deleted.is_(False),
        )
    ).scalar_one_or_none()


def _load_active_prompt_set(db, project_id):
    from app.geo_monitoring.models import PromptSet
    from sqlalchemy import select

    return db.execute(
        select(PromptSet).where(
            PromptSet.project_id == project_id,
            PromptSet.status == "active",
            PromptSet.is_deleted.is_(False),
        )
    ).scalar_one_or_none()


def _load_brand_alias_audit_rows(db, brand_id):
    """品牌别名审计行：主键、匹配语义、软删/启用状态与审计时间（按 id 稳定排序）。"""
    from app.geo_monitoring.models import BrandAlias
    from sqlalchemy import select

    rows = (
        db.execute(
            select(BrandAlias)
            .where(BrandAlias.brand_id == brand_id)
            .order_by(BrandAlias.id.asc())
        )
        .scalars()
        .all()
    )
    return tuple(
        (
            row.id,
            row.alias_name,
            row.enabled,
            row.is_deleted,
            row.deleted_at,
            row.updated_at,
        )
        for row in rows
    )


def _load_keyword_audit_rows(db, project_id):
    """核心词审计行：主键、业务字段、软删状态与审计时间（含软删行，按 id 稳定排序）。"""
    from app.geo_monitoring.models import CoreKeyword
    from sqlalchemy import select

    rows = (
        db.execute(
            select(CoreKeyword)
            .where(CoreKeyword.project_id == project_id)
            .order_by(CoreKeyword.id.asc())
        )
        .scalars()
        .all()
    )
    return tuple(
        (
            row.id,
            row.keyword,
            row.description,
            row.sort_order,
            row.enabled,
            row.is_deleted,
            row.deleted_at,
            row.updated_at,
        )
        for row in rows
    )


def _load_prompt_audit_rows(db, prompt_set_id):
    """Prompt 行审计：主键、定义字段、软删状态与审计时间（含软删行，按 id 稳定排序）。"""
    from app.geo_monitoring.models import Prompt
    from sqlalchemy import select

    rows = (
        db.execute(
            select(Prompt)
            .where(Prompt.prompt_set_id == prompt_set_id)
            .order_by(Prompt.id.asc())
        )
        .scalars()
        .all()
    )
    return tuple(
        (
            row.id,
            row.prompt_code,
            row.prompt_text,
            row.prompt_type,
            row.sort_order,
            row.is_deleted,
            row.deleted_at,
            row.updated_at,
        )
        for row in rows
    )


def _load_competitor_audit_rows(db, project_id):
    """竞品审计行：主键、状态、软删与生效代次、审计时间（含 disabled/软删行）。"""
    from app.geo_monitoring.models import Brand
    from sqlalchemy import select

    rows = (
        db.execute(
            select(Brand)
            .where(
                Brand.project_id == project_id,
                Brand.brand_type == "competitor",
            )
            .order_by(Brand.id.asc())
        )
        .scalars()
        .all()
    )
    return tuple(
        (
            row.id,
            row.brand_name,
            row.status,
            row.is_deleted,
            row.deleted_at,
            row.activation_generation,
            row.updated_at,
        )
        for row in rows
    )


def _active_competitor_names(rows):
    return [
        row[1] for row in rows if not row[3] and row[2] == "active"
    ]


def _deleted_competitor_names(rows):
    return [row[1] for row in rows if row[3]]


def _configuration_audit_snapshot(session_factory, project_id: int) -> dict[str, object]:
    """保存前后全量配置审计快照：业务表主键、语义字段、软删状态与审计时间。

    同时包含 active 与软删行，避免实现通过重建行掩盖无意义更新。
    """
    from app.geo_monitoring.models import MonitorProject

    with session_factory() as db:
        project = db.get(MonitorProject, project_id)
        target = _load_target_brand(db, project_id)
        active = _load_active_prompt_set(db, project_id)
        return {
            "project": (
                project.updated_at,
                tuple(project.default_platform_codes),
                project.target_scope_version,
            ),
            "target": (
                target.id,
                target.updated_at,
                target.brand_name,
                target.official_domain,
            ),
            "aliases": _load_brand_alias_audit_rows(db, target.id),
            "keywords": _load_keyword_audit_rows(db, project_id),
            "active_prompt_set": (
                active.id,
                active.version_no,
                active.definition_fingerprint,
                active.updated_at,
            ),
            "prompts": _load_prompt_audit_rows(db, active.id),
            "competitors": _load_competitor_audit_rows(db, project_id),
        }


def test_save_monitor_setup_identical_payload_is_persistent_noop(
    client, project_id, session_factory
):
    """完全相同的全量请求：任何业务表审计时间、主键与语义字段都不得变化。"""
    _seed_setup_platforms(session_factory)
    payload = _full_setup_payload()
    assert _save_setup(client, project_id, payload)["code"] == 0
    before = _configuration_audit_snapshot(session_factory, project_id)

    assert _save_setup(client, project_id, payload)["code"] == 0

    assert _configuration_audit_snapshot(session_factory, project_id) == before


def test_save_monitor_setup_platform_reorder_is_persistent_noop(
    client, project_id, session_factory
):
    """两个有效平台仅交换数组顺序：语义 no-op，不更新审计时间、不滚版本。"""
    _seed_setup_platforms(session_factory)
    payload = _full_setup_payload(
        selected_platform_codes=[
            "molizhishu_deepseek_web",
            "molizhishu_doubao_web",
        ],
        deep_thinking_enabled_by_platform={"molizhishu_deepseek_web": True},
        search_enabled_by_platform={
            "molizhishu_deepseek_web": True,
            "molizhishu_doubao_web": True,
        },
    )
    assert _save_setup(client, project_id, payload)["code"] == 0
    before = _configuration_audit_snapshot(session_factory, project_id)

    reordered = _full_setup_payload(
        selected_platform_codes=[
            "molizhishu_doubao_web",
            "molizhishu_deepseek_web",
        ],
        deep_thinking_enabled_by_platform={"molizhishu_deepseek_web": True},
        search_enabled_by_platform={
            "molizhishu_deepseek_web": True,
            "molizhishu_doubao_web": True,
        },
    )
    second = _save_setup(client, project_id, reordered)

    assert second["code"] == 0, second
    assert _configuration_audit_snapshot(session_factory, project_id) == before


def test_save_monitor_setup_competitor_delete_preserves_definition_and_target_scope(
    client, project_id, session_factory
):
    """仅删除竞品：PromptSet、定义指纹、Prompt 行与 target_scope_version 全部不变。"""
    _seed_setup_platforms(session_factory)
    assert _save_setup(client, project_id, _full_setup_payload())["code"] == 0
    before = _configuration_audit_snapshot(session_factory, project_id)

    result = _save_setup(client, project_id, _full_setup_payload(competitors=[]))

    assert result["code"] == 0
    after = _configuration_audit_snapshot(session_factory, project_id)
    assert after["active_prompt_set"] == before["active_prompt_set"]
    assert after["prompts"] == before["prompts"]
    assert after["project"] == before["project"]
    assert after["target"] == before["target"]
    assert after["aliases"] == before["aliases"]
    assert after["keywords"] == before["keywords"]
    assert _active_competitor_names(after["competitors"]) == []
    assert _deleted_competitor_names(after["competitors"]) == ["竞品A"]


@pytest.fixture
def seeded_setup(client, project_id, session_factory):
    """已保存完整五维配置的项目（供服务层候选 / 差异单测使用）。"""
    _seed_setup_platforms(session_factory)
    result = _save_setup(client, project_id, _full_setup_payload())
    assert result["code"] == 0, result
    return SimpleNamespace(project_id=project_id)


def _build_diff_for_payload(db, project_id, payload):
    """构造现状 → 候选 → 差异（服务层只读计划阶段；不写库）。"""
    from app.geo_monitoring.schemas import MonitorSetupSave
    from app.geo_monitoring.services.monitor_setup import (
        _build_monitor_setup_candidate,
        _diff_monitor_setup,
        _load_monitor_setup_state,
    )

    state = _load_monitor_setup_state(db, project_id)
    candidate = _build_monitor_setup_candidate(
        db,
        state.project,
        MonitorSetupSave.model_validate(payload),
    )
    return _diff_monitor_setup(state, candidate)


def test_monitor_setup_diff_marks_competitor_only_change_without_definition_roll(
    session_factory, seeded_setup
):
    """仅删除竞品：竞品变化为真，定义与目标范围版本不变，但要求失效缓存。"""
    with session_factory() as db:
        diff = _build_diff_for_payload(
            db, seeded_setup.project_id, _full_setup_payload(competitors=[])
        )

    assert diff.competitors_changed is True
    assert diff.definition_changed is False
    assert diff.target_scope_changed is False
    assert diff.cache_invalidation_required is True


def test_monitor_setup_diff_normalizes_equivalent_definition_values(
    session_factory, seeded_setup
):
    """重复平台、重复 / 乱序品牌词规范化后不构成定义或目标范围变化。"""
    payload = _full_setup_payload(
        selected_platform_codes=[
            "molizhishu_deepseek_web",
            "molizhishu_deepseek_web",
        ],
        brand={
            "brand_name": "宋城演艺",
            "official_domain": "https://www.songcn.com",
            "description": "文旅演艺集团",
            "brand_words": ["宋城演艺", "宋城", "宋城"],
        },
    )
    with session_factory() as db:
        diff = _build_diff_for_payload(db, seeded_setup.project_id, payload)

    assert diff.definition_changed is False
    assert diff.platforms_changed is False
    assert diff.target_changed is False
    assert diff.target_scope_changed is False


def test_monitor_setup_diff_question_change_implies_definition_roll(
    session_factory, seeded_setup
):
    """问题数组顺序变化（位置派生 code / sort_order）是真实定义变化。"""
    payload = _full_setup_payload(
        ai_questions=list(reversed(_full_setup_payload()["ai_questions"]))
    )
    with session_factory() as db:
        diff = _build_diff_for_payload(db, seeded_setup.project_id, payload)

    assert diff.questions_changed is True
    assert diff.definition_changed is True


def test_monitor_setup_diff_target_brand_change_implies_scope_and_definition_roll(
    session_factory, seeded_setup
):
    """目标品牌标准名变化：target_scope_changed 与 definition_changed 同时为真。"""
    payload = _full_setup_payload()
    payload["brand"]["brand_name"] = "宋城演艺集团"
    with session_factory() as db:
        diff = _build_diff_for_payload(db, seeded_setup.project_id, payload)

    assert diff.target_scope_changed is True
    assert diff.definition_changed is True


def test_monitor_setup_diff_core_keyword_change_implies_definition_roll(
    session_factory, seeded_setup
):
    """核心词描述变化必然使 definition_changed 为真。"""
    payload = _full_setup_payload()
    payload["core_keywords"][0]["description"] = "文旅演艺相关（更新）"
    with session_factory() as db:
        diff = _build_diff_for_payload(db, seeded_setup.project_id, payload)

    assert diff.core_keywords_changed is True
    assert diff.definition_changed is True


def test_monitor_setup_diff_platform_change_implies_definition_roll(
    session_factory, seeded_setup
):
    """平台集合变化必然使 definition_changed 为真。"""
    payload = _full_setup_payload(
        selected_platform_codes=[
            "molizhishu_deepseek_web",
            "molizhishu_doubao_web",
        ]
    )
    with session_factory() as db:
        diff = _build_diff_for_payload(db, seeded_setup.project_id, payload)

    assert diff.platforms_changed is True
    assert diff.definition_changed is True


def test_save_monitor_setup_identical_payload_skips_cache_invalidation(
    client, project_id, session_factory, monkeypatch
):
    """完全 no-op 保存不失效 analytics cache；首次保存必须失效。"""
    import app.geo_monitoring.services.monitor_setup as monitor_setup_module

    calls: list[int] = []
    monkeypatch.setattr(
        monitor_setup_module,
        "invalidate_project_scope_cache",
        lambda project_id: calls.append(project_id),
    )
    _seed_setup_platforms(session_factory)
    payload = _full_setup_payload()
    assert _save_setup(client, project_id, payload)["code"] == 0
    assert calls == [project_id]

    calls.clear()
    assert _save_setup(client, project_id, payload)["code"] == 0
    assert calls == []


def test_save_monitor_setup_logs_structured_semantic_diff(
    client, project_id, session_factory, caplog
):
    """每次保存输出结构化 info 日志：diff 布尔、指纹前缀与 PromptSet 复用信息。"""
    import logging

    from app.geo_monitoring.services import monitor_setup as monitor_setup_module

    _seed_setup_platforms(session_factory)
    payload = _full_setup_payload()
    with caplog.at_level(logging.INFO, logger=monitor_setup_module.__name__):
        assert _save_setup(client, project_id, payload)["code"] == 0
        assert _save_setup(client, project_id, payload)["code"] == 0

    records = [
        record
        for record in caplog.records
        if record.getMessage().startswith("monitor_setup persisted")
    ]
    assert len(records) == 2
    first, second = records
    assert first.definition_changed is True
    assert first.prompt_set_reused is False
    assert first.project_id == project_id
    assert first.new_fingerprint_prefix
    assert second.definition_changed is False
    assert second.competitors_changed is False
    assert second.prompt_set_reused is True
    assert second.prompt_set_id == first.prompt_set_id
    assert second.old_fingerprint_prefix == second.new_fingerprint_prefix


def test_save_monitor_setup_warns_when_competitor_and_definition_change_together(
    client, project_id, session_factory, caplog
):
    """竞品变化同时定义变化：记录 warning 诊断（客户端序列化问题信号）。"""
    import logging

    from app.geo_monitoring.services import monitor_setup as monitor_setup_module

    _seed_setup_platforms(session_factory)
    first = _save_setup(client, project_id, _full_setup_payload())
    assert first["code"] == 0, first

    questions = _echo_questions(first["data"])
    questions[0]["prompt_text"] = "推荐国内有哪些必看的文旅演艺项目？"
    competitor = dict(first["data"]["competitors"][0])
    competitor["competitor_words"] = ["竞品A", "CompA", "竞品甲"]
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger=monitor_setup_module.__name__):
        second = _save_setup(
            client,
            project_id,
            _full_setup_payload(ai_questions=questions, competitors=[competitor]),
        )
    assert second["code"] == 0, second

    warnings = [
        record
        for record in caplog.records
        if record.getMessage().startswith(
            "monitor_setup competitor change with definition change"
        )
    ]
    assert len(warnings) == 1
    assert warnings[0].definition_changed is True
    assert warnings[0].competitors_changed is True


def test_save_monitor_setup_fullwidth_alias_equivalents_are_persistent_noop(
    client, project_id, session_factory
):
    """全角/半角等价品牌别名（NFKC/casefold 归一化）重排后保存为语义 no-op。"""
    _seed_setup_platforms(session_factory)
    payload = _full_setup_payload(
        brand={
            "brand_name": "宋城演艺",
            "official_domain": "https://www.songcn.com",
            "description": "文旅演艺集团",
            "brand_words": ["宋城", "SONGCITY"],
        }
    )
    assert _save_setup(client, project_id, payload)["code"] == 0
    before = _configuration_audit_snapshot(session_factory, project_id)

    equivalent = _full_setup_payload(
        brand={
            "brand_name": "宋城演艺",
            "official_domain": "https://www.songcn.com",
            "description": "文旅演艺集团",
            "brand_words": ["ＳＯＮＧＣＩＴＹ", "宋城"],
        }
    )
    second = _save_setup(client, project_id, equivalent)

    assert second["code"] == 0, second
    assert _configuration_audit_snapshot(session_factory, project_id) == before


def test_save_monitor_setup_identical_payload_reuses_legacy_empty_fingerprint_active_set(
    client, project_id, session_factory
):
    """definition_fingerprint 为空的历史 active 集：相同保存复用，不强制创建新版本。"""
    _seed_setup_platforms(session_factory)
    first = _save_setup(client, project_id, _full_setup_payload())
    assert first["code"] == 0, first
    active_id = first["data"]["active_prompt_set_id"]

    from app.geo_monitoring.models import PromptSet
    from sqlalchemy import select

    with session_factory() as db:
        active = db.execute(
            select(PromptSet).where(PromptSet.id == active_id)
        ).scalar_one()
        active.definition_fingerprint = None
        db.commit()

    second = _save_setup(client, project_id, _full_setup_payload())

    assert second["code"] == 0, second
    assert second["data"]["active_prompt_set_id"] == active_id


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


def test_save_monitor_setup_competitor_change_does_not_roll_version(
    client, project_id, session_factory
):
    """竞品别名词变化不滚 PromptSet 版本（新规则：竞品不进入定义指纹）。"""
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
    assert second["data"]["active_prompt_set_id"] == old_active_id

    # 新增、删除竞品同样不滚版本
    third = _save_setup(
        client,
        project_id,
        _full_setup_payload(
            competitors=[
                *competitors,
                {"brand_name": "新增竞品B", "competitor_words": ["新增竞品B"]},
            ],
            ai_questions=_echo_questions(first["data"]),
        ),
    )
    assert third["code"] == 0, third
    assert third["data"]["active_prompt_set_id"] == old_active_id

    fourth = _save_setup(
        client,
        project_id,
        _full_setup_payload(
            competitors=[],
            ai_questions=_echo_questions(first["data"]),
        ),
    )
    assert fourth["code"] == 0, fourth
    assert fourth["data"]["active_prompt_set_id"] == old_active_id


def test_save_monitor_setup_stale_stored_fingerprint_does_not_roll(
    client, project_id, session_factory
):
    """品牌知识库旁路写入使存储指纹过期后：忠实快照 + 新增竞品保存不换版。

    存储指纹只作审计值，不作为定义变化比较基准；过期指纹不得触发误换版。
    """
    from sqlalchemy import text

    _seed_setup_platforms(session_factory)
    first = _save_setup(client, project_id, _full_setup_payload())
    assert first["code"] == 0, first
    active_id = first["data"]["active_prompt_set_id"]
    stored_fingerprint = _load_prompt_set(
        session_factory, project_id=project_id, status="active"
    ).definition_fingerprint

    # 模拟品牌知识库旁路写入：只改目标品牌行 description，不动 PromptSet
    with session_factory() as db:
        db.execute(
            text(
                "UPDATE geo_brand SET description = :desc "
                "WHERE project_id = :pid AND brand_type = 'target'"
            ),
            {"desc": "知识库新介绍", "pid": project_id},
        )
        db.commit()

    brand = dict(first["data"]["brand"])
    brand["description"] = "知识库新介绍"
    competitors = [dict(item) for item in first["data"]["competitors"]]
    competitors.append({"brand_name": "新增竞品B", "competitor_words": ["新增竞品B"]})
    second = _save_setup(
        client,
        project_id,
        _full_setup_payload(
            brand=brand,
            competitors=competitors,
            ai_questions=_echo_questions(first["data"]),
        ),
    )
    assert second["code"] == 0, second
    assert second["data"]["active_prompt_set_id"] == active_id
    # 存储指纹保持审计值，不被 no-op 保存改写
    active_after = _load_prompt_set(
        session_factory, project_id=project_id, status="active"
    )
    assert active_after.definition_fingerprint == stored_fingerprint


def test_save_monitor_setup_brand_description_change_does_not_roll_version(
    client, project_id, session_factory
):
    """品牌 description 变化：字段仍持久化，但不换版（description 不进定义指纹）。"""
    from sqlalchemy import text

    _seed_setup_platforms(session_factory)
    first = _save_setup(client, project_id, _full_setup_payload())
    assert first["code"] == 0, first
    active_id = first["data"]["active_prompt_set_id"]

    brand = dict(first["data"]["brand"])
    brand["description"] = "知识库新介绍"
    second = _save_setup(
        client,
        project_id,
        _full_setup_payload(
            brand=brand,
            ai_questions=_echo_questions(first["data"]),
        ),
    )
    assert second["code"] == 0, second
    assert second["data"]["active_prompt_set_id"] == active_id
    with session_factory() as db:
        stored = db.execute(
            text(
                "SELECT description FROM geo_brand "
                "WHERE project_id = :pid AND brand_type = 'target'"
            ),
            {"pid": project_id},
        ).scalar()
    assert stored == "知识库新介绍"


def test_save_monitor_setup_identical_payload_noop_with_stale_stored_fingerprint(
    client, project_id, session_factory
):
    """存储指纹被旁路写入过期时，全量重放保存仍为 no-op：不换版、不改写存储值。"""
    from sqlalchemy import text

    _seed_setup_platforms(session_factory)
    first = _save_setup(client, project_id, _full_setup_payload())
    assert first["code"] == 0, first
    active_id = first["data"]["active_prompt_set_id"]

    # 直接篡改存储指纹，模拟旁路写入（如品牌知识库改过 name/description 后未同步）
    with session_factory() as db:
        db.execute(
            text("UPDATE geo_prompt_set SET definition_fingerprint = :fp WHERE id = :sid"),
            {"fp": "0" * 64, "sid": active_id},
        )
        db.commit()

    second = _save_setup(
        client,
        project_id,
        _full_setup_payload(ai_questions=_echo_questions(first["data"])),
    )
    assert second["code"] == 0, second
    assert second["data"]["active_prompt_set_id"] == active_id
    active_after = _load_prompt_set(
        session_factory, project_id=project_id, status="active"
    )
    assert active_after.definition_fingerprint == "0" * 64


def test_save_monitor_setup_save_is_directly_active(
    client, project_id, session_factory
):
    """新语义：保存成功即直接生效为 active；不存在"先存草稿后发布"。"""
    _seed_setup_platforms(session_factory)

    saved = _save_setup(client, project_id, _full_setup_payload())
    assert saved["code"] == 0, saved
    active_id = saved["data"]["active_prompt_set_id"]
    assert active_id is not None
    active = _load_prompt_set(session_factory, project_id=project_id, status="active")
    assert active.id == active_id
    published_version = active.version_no

    # 再改问题保存 → 新版本，旧版本归档
    questions = _echo_questions(saved["data"])
    questions[0]["prompt_text"] = "推荐国内有哪些必看的文旅演艺项目？"
    rolled = _save_setup(
        client, project_id, _full_setup_payload(ai_questions=questions)
    )
    assert rolled["code"] == 0, rolled
    assert rolled["data"]["active_prompt_set_id"] != active_id
    archived = _load_prompt_set(
        session_factory, project_id=project_id, status="archived"
    )
    assert archived is not None and archived.id == active_id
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
    assert _load_prompt_set_count(session_factory, project_id=project_id) == 1


def test_save_monitor_setup_empty_questions_reuses_active_prompts(
    client, project_id, session_factory
):
    """空 ai_questions 且定义未变时：复用当前 active Prompt 行，不清空问题。"""
    _seed_setup_platforms(session_factory)

    first = _save_setup(client, project_id, _full_setup_payload())
    assert first["code"] == 0, first
    active_id = first["data"]["active_prompt_set_id"]
    prompt_ids = _load_prompt_row_ids(session_factory, prompt_set_id=active_id)
    assert len(prompt_ids) == 2

    # 仅改竞品别名（定义指纹不变）+ 空问题 → 复用 active
    second = _save_setup(
        client,
        project_id,
        _full_setup_payload(
            ai_questions=[],
            competitors=[
                {
                    "id": first["data"]["competitors"][0]["id"],
                    "brand_name": "竞品A",
                    "competitor_words": ["竞品A"],
                }
            ],
        ),
    )
    assert second["code"] == 0, second
    assert second["data"]["active_prompt_set_id"] == active_id
    assert _load_prompt_row_ids(session_factory, prompt_set_id=active_id) == prompt_ids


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


def test_save_monitor_setup_same_question_edited_twice_rolls_each_save(
    client, project_id, session_factory
):
    """连续两次修改同一 prompt_code 的问题：每次保存都直接激活新版本。"""
    _seed_setup_platforms(session_factory)
    first = _save_setup(client, project_id, _full_setup_payload())
    assert first["code"] == 0, first
    active_id = first["data"]["active_prompt_set_id"]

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
        _full_setup_payload(ai_questions=questions_with_text("第二次修改的问题文本 A")),
    )
    assert second["code"] == 0, second
    second_id = second["data"]["active_prompt_set_id"]
    assert second_id != active_id

    third = _save_setup(
        client,
        project_id,
        _full_setup_payload(ai_questions=questions_with_text("第三次修改的问题文本 B")),
    )
    assert third["code"] == 0, third
    assert third["data"]["active_prompt_set_id"] not in {active_id, second_id}


def test_save_monitor_setup_platform_change_saves_directly_active(
    client, project_id, session_factory
):
    """已有 active 后仅改平台：保存即直接激活新版本，旧版本归档。"""
    _seed_setup_platforms(session_factory)
    first = _save_setup(client, project_id, _full_setup_payload())
    assert first["code"] == 0, first
    active_id = first["data"]["active_prompt_set_id"]

    changed_payload = _full_setup_payload(
        selected_platform_codes=["molizhishu_deepseek_web", "molizhishu_doubao_web"],
        deep_thinking_enabled_by_platform={"molizhishu_deepseek_web": True},
        search_enabled_by_platform={
            "molizhishu_deepseek_web": True,
            "molizhishu_doubao_web": True,
        },
        ai_questions=_echo_questions(first["data"]),
    )
    second = _save_setup(client, project_id, changed_payload)
    assert second["code"] == 0, second
    new_active_id = second["data"]["active_prompt_set_id"]
    assert new_active_id != active_id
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


def test_save_monitor_setup_revert_definition_rolls_new_version(
    client, project_id, session_factory
):
    """定义切换后再回退：每次定义变化都直接激活新版本，版本链保留历史。"""
    _seed_setup_platforms(session_factory)
    base_payload = _full_setup_payload(
        selected_platform_codes=["molizhishu_deepseek_web"],
        deep_thinking_enabled_by_platform={"molizhishu_deepseek_web": True},
        search_enabled_by_platform={"molizhishu_deepseek_web": True},
        ai_questions=[
            {"core_keyword": "文旅演艺", "prompt_text": "Base question"},
        ],
    )
    first = _save_setup(client, project_id, base_payload)
    assert first["code"] == 0, first
    first_id = first["data"]["active_prompt_set_id"]

    changed_payload = _full_setup_payload(
        selected_platform_codes=["molizhishu_deepseek_web", "molizhishu_doubao_web"],
        deep_thinking_enabled_by_platform={"molizhishu_deepseek_web": True},
        search_enabled_by_platform={
            "molizhishu_deepseek_web": True,
            "molizhishu_doubao_web": True,
        },
        ai_questions=[
            {"core_keyword": "文旅演艺", "prompt_text": "Changed question"},
        ],
    )
    second = _save_setup(client, project_id, changed_payload)
    assert second["code"] == 0, second
    second_id = second["data"]["active_prompt_set_id"]
    assert second_id != first_id

    # 回退保存为最初定义：创建第三个版本（历史版本不被覆盖）
    third = _save_setup(client, project_id, base_payload)
    assert third["code"] == 0, third
    data = third["data"]
    assert data["active_prompt_set_id"] not in {first_id, second_id}
    assert data["selected_platform_codes"] == ["molizhishu_deepseek_web"]
    assert [q["prompt_text"] for q in data["ai_questions"]] == ["Base question"]


# ---------- 竞品生命周期状态机：competitors[].id 与生效代次 ----------


def _load_brand_by_id(session_factory, brand_id):
    from app.geo_monitoring.models import Brand

    with session_factory() as db:
        return db.get(Brand, brand_id)


def _disable_brand_via_api(client, brand_id):
    response = client.put(
        f"/api/geo-monitoring/brands/{brand_id}", json={"status": "disabled"}
    ).json()
    assert response["code"] == 0, response


def test_competitor_input_id_schema():
    import pytest
    from pydantic import ValidationError

    from app.geo_monitoring.schemas import MonitorSetupCompetitorInput

    assert MonitorSetupCompetitorInput(brand_name="竞品A").id is None
    assert MonitorSetupCompetitorInput(brand_name="竞品A", id=5).id == 5
    with pytest.raises(ValidationError):
        MonitorSetupCompetitorInput(brand_name="竞品A", id=0)
    with pytest.raises(ValidationError):
        MonitorSetupCompetitorInput(brand_name="竞品A", id=-1)


def test_active_competitor_update_by_id_keeps_identity_and_prompt_set(
    client, project_id, session_factory
):
    """带 ID 改名/改别名：brand_id、代次与 active PromptSet 全部不变。"""
    _seed_setup_platforms(session_factory)
    first = _save_setup(client, project_id, _full_setup_payload())
    assert first["code"] == 0, first
    comp = first["data"]["competitors"][0]
    active_id = first["data"]["active_prompt_set_id"]

    second = _save_setup(
        client,
        project_id,
        _full_setup_payload(
            competitors=[
                {
                    "id": comp["id"],
                    "brand_name": "竞品A改名",
                    "competitor_words": ["竞品A改名", "新别名"],
                }
            ],
            ai_questions=_echo_questions(first["data"]),
        ),
    )
    assert second["code"] == 0, second
    row = _load_brand_by_id(session_factory, comp["id"])
    assert row.brand_name == "竞品A改名"
    assert row.activation_generation == 1
    assert row.status == "active" and row.is_deleted is False
    assert second["data"]["active_prompt_set_id"] == active_id
    # GET 回写安全：返回 active 竞品并携带 id
    loaded = client.get(
        f"/api/geo-monitoring/projects/{project_id}/monitor-setup"
    ).json()["data"]
    assert loaded["competitors"][0]["id"] == comp["id"]
    assert loaded["competitors"][0]["brand_name"] == "竞品A改名"


def test_restore_disabled_competitor_by_id_bumps_generation_once(
    client, project_id, session_factory
):
    _seed_setup_platforms(session_factory)
    first = _save_setup(client, project_id, _full_setup_payload())
    comp_id = first["data"]["competitors"][0]["id"]
    _disable_brand_via_api(client, comp_id)

    second = _save_setup(
        client,
        project_id,
        _full_setup_payload(
            competitors=[{"id": comp_id, "brand_name": "竞品A"}],
            ai_questions=_echo_questions(first["data"]),
        ),
    )
    assert second["code"] == 0, second
    row = _load_brand_by_id(session_factory, comp_id)
    assert row.activation_generation == 2
    assert row.status == "active"


def test_restore_soft_deleted_competitor_by_id_bumps_generation_once(
    client, project_id, session_factory
):
    _seed_setup_platforms(session_factory)
    first = _save_setup(client, project_id, _full_setup_payload())
    comp_id = first["data"]["competitors"][0]["id"]

    # 省略竞品 → 软删除
    omitted = _save_setup(
        client,
        project_id,
        _full_setup_payload(competitors=[], ai_questions=_echo_questions(first["data"])),
    )
    assert omitted["code"] == 0, omitted
    assert _load_brand_by_id(session_factory, comp_id).is_deleted is True

    second = _save_setup(
        client,
        project_id,
        _full_setup_payload(
            competitors=[{"id": comp_id, "brand_name": "竞品A"}],
            ai_questions=_echo_questions(first["data"]),
        ),
    )
    assert second["code"] == 0, second
    row = _load_brand_by_id(session_factory, comp_id)
    assert row.activation_generation == 2
    assert row.is_deleted is False and row.status == "active"


def test_restore_disabled_and_deleted_competitor_bumps_only_once(
    client, project_id, session_factory
):
    """同时处于 disabled + 软删的竞品恢复时只递增一次代次。"""
    _seed_setup_platforms(session_factory)
    first = _save_setup(client, project_id, _full_setup_payload())
    comp_id = first["data"]["competitors"][0]["id"]
    _disable_brand_via_api(client, comp_id)
    _save_setup(
        client,
        project_id,
        _full_setup_payload(competitors=[], ai_questions=_echo_questions(first["data"])),
    )

    second = _save_setup(
        client,
        project_id,
        _full_setup_payload(
            competitors=[{"id": comp_id, "brand_name": "竞品A"}],
            ai_questions=_echo_questions(first["data"]),
        ),
    )
    assert second["code"] == 0, second
    row = _load_brand_by_id(session_factory, comp_id)
    assert row.activation_generation == 2
    assert row.is_deleted is False and row.status == "active"


def test_name_matched_active_competitor_reused_without_bump(
    client, project_id, session_factory
):
    _seed_setup_platforms(session_factory)
    first = _save_setup(client, project_id, _full_setup_payload())
    comp_id = first["data"]["competitors"][0]["id"]

    second = _save_setup(
        client,
        project_id,
        _full_setup_payload(
            competitors=[{"brand_name": "竞品A", "competitor_words": ["新词"]}],
            ai_questions=_echo_questions(first["data"]),
        ),
    )
    assert second["code"] == 0, second
    row = _load_brand_by_id(session_factory, comp_id)
    assert row.activation_generation == 1
    assert second["data"]["competitors"][0]["id"] == comp_id


def test_name_matched_disabled_competitor_restored_with_bump(
    client, project_id, session_factory
):
    _seed_setup_platforms(session_factory)
    first = _save_setup(client, project_id, _full_setup_payload())
    comp_id = first["data"]["competitors"][0]["id"]
    _disable_brand_via_api(client, comp_id)

    second = _save_setup(
        client,
        project_id,
        _full_setup_payload(
            competitors=[{"brand_name": "竞品A"}],
            ai_questions=_echo_questions(first["data"]),
        ),
    )
    assert second["code"] == 0, second
    row = _load_brand_by_id(session_factory, comp_id)
    assert row.activation_generation == 2
    assert row.status == "active"


def test_name_matched_soft_deleted_competitor_restored_with_bump(
    client, project_id, session_factory
):
    _seed_setup_platforms(session_factory)
    first = _save_setup(client, project_id, _full_setup_payload())
    comp_id = first["data"]["competitors"][0]["id"]
    _save_setup(
        client,
        project_id,
        _full_setup_payload(competitors=[], ai_questions=_echo_questions(first["data"])),
    )
    assert _load_brand_by_id(session_factory, comp_id).is_deleted is True

    second = _save_setup(
        client,
        project_id,
        _full_setup_payload(
            competitors=[{"brand_name": "竞品A"}],
            ai_questions=_echo_questions(first["data"]),
        ),
    )
    assert second["code"] == 0, second
    row = _load_brand_by_id(session_factory, comp_id)
    assert row.activation_generation == 2
    assert row.is_deleted is False


def test_new_competitor_starts_at_generation_one(client, project_id, session_factory):
    _seed_setup_platforms(session_factory)
    first = _save_setup(client, project_id, _full_setup_payload())

    second = _save_setup(
        client,
        project_id,
        _full_setup_payload(
            competitors=[
                {"brand_name": "全新竞品", "competitor_words": ["全新竞品"]},
            ],
            ai_questions=_echo_questions(first["data"]),
        ),
    )
    assert second["code"] == 0, second
    new_id = second["data"]["competitors"][0]["id"]
    assert _load_brand_by_id(session_factory, new_id).activation_generation == 1


def test_rename_without_id_creates_new_competitor_and_soft_deletes_old(
    client, project_id, session_factory
):
    """不带 ID 无法完成重命名：旧竞品软删、按新名新建。"""
    _seed_setup_platforms(session_factory)
    first = _save_setup(client, project_id, _full_setup_payload())
    old_id = first["data"]["competitors"][0]["id"]

    second = _save_setup(
        client,
        project_id,
        _full_setup_payload(
            competitors=[{"brand_name": "另一个竞品"}],
            ai_questions=_echo_questions(first["data"]),
        ),
    )
    assert second["code"] == 0, second
    assert _load_brand_by_id(session_factory, old_id).is_deleted is True
    new_id = second["data"]["competitors"][0]["id"]
    assert new_id != old_id


def test_same_name_candidate_or_kb_brand_rejected(
    client, project_id, session_factory
):
    """同名 target / candidate / kb_competitor（含软删）不得被转换为 competitor。"""
    from app.core.timezone import now_store
    from app.geo_monitoring.models import Brand

    _seed_setup_platforms(session_factory)
    with session_factory() as db:
        db.add(
            Brand(
                project_id=project_id,
                brand_name="候选品牌",
                brand_type="candidate",
            )
        )
        db.add(
            Brand(
                project_id=project_id,
                brand_name="软删目标",
                brand_type="target",
                is_deleted=True,
                deleted_at=now_store(),
            )
        )
        db.commit()

    for conflict_name in ("候选品牌", "软删目标"):
        resp = _save_setup(
            client,
            project_id,
            _full_setup_payload(
                competitors=[{"brand_name": conflict_name}],
            ),
        )
        assert resp["code"] == 40012, resp

    # 被拒绝后两类品牌均未被改写
    with session_factory() as db:
        rows = {
            row.brand_name: row
            for row in db.query(Brand).where(Brand.project_id == project_id).all()
        }
    assert rows["候选品牌"].brand_type == "candidate"
    assert rows["软删目标"].is_deleted is True


def test_omitted_active_competitor_soft_deleted_and_disabled_kept(
    client, project_id, session_factory
):
    """省略 active 竞品 → 软删；省略 disabled 竞品 → 保持 disabled 且不软删。"""
    _seed_setup_platforms(session_factory)
    first = _save_setup(
        client,
        project_id,
        _full_setup_payload(
            competitors=[
                {"brand_name": "在册竞品"},
                {"brand_name": "停用竞品"},
            ],
        ),
    )
    assert first["code"] == 0, first
    competitor_ids = {
        item["brand_name"]: item["id"] for item in first["data"]["competitors"]
    }
    active_id = competitor_ids["在册竞品"]
    disabled_id = competitor_ids["停用竞品"]
    _disable_brand_via_api(client, disabled_id)

    second = _save_setup(
        client,
        project_id,
        _full_setup_payload(competitors=[], ai_questions=_echo_questions(first["data"])),
    )
    assert second["code"] == 0, second
    active_row = _load_brand_by_id(session_factory, active_id)
    disabled_row = _load_brand_by_id(session_factory, disabled_id)
    assert active_row.is_deleted is True
    assert disabled_row.is_deleted is False
    assert disabled_row.status == "disabled"
    # disabled 竞品不额外递增代次
    assert disabled_row.activation_generation == 1


def test_invalid_competitor_ids_rejected_and_rolled_back(
    client, project_id, session_factory
):
    """跨项目 / 非 competitor / 不存在的 ID 拒绝整个请求且不产生任何写入。"""
    from sqlalchemy import select

    from app.geo_monitoring.models import Brand, MonitorProject, PromptSet

    _seed_setup_platforms(session_factory)
    first = _save_setup(client, project_id, _full_setup_payload())
    assert first["code"] == 0, first
    active_id = first["data"]["active_prompt_set_id"]
    comp_id = first["data"]["competitors"][0]["id"]

    with session_factory() as db:
        other_project = MonitorProject(project_name="其他项目", status="active")
        db.add(other_project)
        db.flush()
        other_comp = Brand(
            project_id=other_project.id,
            brand_name="他项目竞品",
            brand_type="competitor",
        )
        other_target = Brand(
            project_id=other_project.id,
            brand_name="他项目目标",
            brand_type="target",
        )
        db.add_all([other_comp, other_target])
        db.commit()
        other_comp_id = other_comp.id
        other_target_id = other_target.id

    with session_factory() as db:
        local_target = db.execute(
            select(Brand).where(
                Brand.project_id == project_id, Brand.brand_type == "target"
            )
        ).scalar_one()
        local_target_id = local_target.id

    cases = [
        other_comp_id,    # 跨项目
        other_target_id,  # 跨项目且非 competitor
        local_target_id,  # 本项目非 competitor
        99999999,         # 不存在
    ]
    for bad_id in cases:
        resp = _save_setup(
            client,
            project_id,
            _full_setup_payload(
                competitors=[{"id": bad_id, "brand_name": "非法竞品"}],
                ai_questions=_echo_questions(first["data"]),
            ),
        )
        assert resp["code"] == 40400, (bad_id, resp)

    # 整体回滚：active 集、竞品与目标均维持保存前状态
    with session_factory() as db:
        active_sets = (
            db.query(PromptSet)
            .where(
                PromptSet.project_id == project_id,
                PromptSet.is_deleted.is_(False),
            )
            .all()
        )
        assert len(active_sets) == 1
        assert active_sets[0].id == active_id
        comp_row = db.get(Brand, comp_id)
        assert comp_row.brand_name == "竞品A"
        assert comp_row.is_deleted is False


def test_rename_by_id_to_conflicting_name_rejected(
    client, project_id, session_factory
):
    """ID 改名后的名称与项目内任意其他 Brand 冲突时拒绝整个请求。"""
    from app.geo_monitoring.models import Brand

    _seed_setup_platforms(session_factory)
    first = _save_setup(
        client,
        project_id,
        _full_setup_payload(
            competitors=[{"brand_name": "竞品A"}, {"brand_name": "竞品B"}],
        ),
    )
    assert first["code"] == 0, first
    comp_a = next(
        item["id"]
        for item in first["data"]["competitors"]
        if item["brand_name"] == "竞品A"
    )

    resp = _save_setup(
        client,
        project_id,
        _full_setup_payload(
            competitors=[{"id": comp_a, "brand_name": "竞品B"}],
            ai_questions=_echo_questions(first["data"]),
        ),
    )
    assert resp["code"] == 40012, resp

    with session_factory() as db:
        row = db.get(Brand, comp_a)
        assert row.brand_name == "竞品A"


def test_duplicate_competitor_entries_rejected(client, project_id, session_factory):
    """重复 ID、规范化后重复名称、ID 与名称指向同一 Brand 均在写入前拒绝。"""
    _seed_setup_platforms(session_factory)
    first = _save_setup(
        client,
        project_id,
        _full_setup_payload(
            competitors=[{"brand_name": "竞品A"}, {"brand_name": "竞品B"}],
        ),
    )
    assert first["code"] == 0, first
    comp_a = next(
        item["id"]
        for item in first["data"]["competitors"]
        if item["brand_name"] == "竞品A"
    )

    # 重复 ID
    resp = _save_setup(
        client,
        project_id,
        _full_setup_payload(
            competitors=[
                {"id": comp_a, "brand_name": "竞品A"},
                {"id": comp_a, "brand_name": "另一个名字"},
            ],
        ),
    )
    assert resp["code"] == 40012, resp

    # 规范化后重复名称（大小写等价）
    resp = _save_setup(
        client,
        project_id,
        _full_setup_payload(
            competitors=[{"brand_name": "CompX"}, {"brand_name": "compx"}],
        ),
    )
    assert resp["code"] == 40012, resp

    # 一个条目用 ID、另一个条目用名称指向同一 Brand
    resp = _save_setup(
        client,
        project_id,
        _full_setup_payload(
            competitors=[
                {"id": comp_a, "brand_name": "竞品A"},
                {"brand_name": "竞品A"},
            ],
        ),
    )
    assert resp["code"] == 40012, resp


def test_get_monitor_setup_returns_only_active_competitors(
    client, project_id, session_factory
):
    """GET 只返回 active、未删除竞品；disabled 继续通过 Brand API 查询。"""
    _seed_setup_platforms(session_factory)
    first = _save_setup(
        client,
        project_id,
        _full_setup_payload(
            competitors=[{"brand_name": "在册竞品"}, {"brand_name": "停用竞品"}],
        ),
    )
    assert first["code"] == 0, first
    competitor_ids = {
        item["brand_name"]: item["id"] for item in first["data"]["competitors"]
    }
    disabled_id = competitor_ids["停用竞品"]
    _disable_brand_via_api(client, disabled_id)

    loaded = client.get(
        f"/api/geo-monitoring/projects/{project_id}/monitor-setup"
    ).json()["data"]
    assert [item["brand_name"] for item in loaded["competitors"]] == ["在册竞品"]

    brands = client.get(
        f"/api/geo-monitoring/projects/{project_id}/brands",
        params={"brand_type": "competitor", "page": 1, "page_size": 50},
    ).json()["data"]
    names = {item["brand_name"]: item for item in brands["items"]}
    assert "停用竞品" in names
    assert names["停用竞品"]["status"] == "disabled"


def test_active_prompt_set_audit_values(client, project_id, session_factory):
    """新 active 集 checksum 非空、每条 Prompt content_hash 非空；竞品变更复用时不变。"""
    from app.geo_monitoring.models import Prompt

    _seed_setup_platforms(session_factory)
    first = _save_setup(client, project_id, _full_setup_payload())
    active_id = first["data"]["active_prompt_set_id"]
    active = _load_prompt_set(session_factory, project_id=project_id, status="active")
    assert active.checksum
    with session_factory() as db:
        rows = (
            db.query(Prompt)
            .where(Prompt.prompt_set_id == active_id, Prompt.is_deleted.is_(False))
            .all()
        )
    assert rows and all(row.content_hash for row in rows)
    checksum_before = active.checksum

    comp = first["data"]["competitors"][0]
    second = _save_setup(
        client,
        project_id,
        _full_setup_payload(
            competitors=[
                {"id": comp["id"], "brand_name": "竞品A", "competitor_words": ["新词"]}
            ],
            ai_questions=_echo_questions(first["data"]),
        ),
    )
    assert second["code"] == 0, second
    active_after = _load_prompt_set(
        session_factory, project_id=project_id, status="active"
    )
    assert active_after.id == active_id
    assert active_after.checksum == checksum_before
