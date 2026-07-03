from sqlalchemy import select

from app.core.exceptions import BusinessException
from app.geo_monitoring.models import AIPlatform
from app.geo_monitoring.services import platforms as platform_service
from app.geo_monitoring.services.platforms import (
    DEFAULT_PLATFORMS,
    MOLIZHISHU_PLATFORM_MAPPINGS,
    MOLIZHISHU_PLATFORMS,
    OFFICIAL_PLATFORMS,
)


def _sample_molizhishu_models_upstream() -> list[dict]:
    return [
        {
            "modelCode": "doubao",
            "modelName": "豆包",
            "description": "字节跳动的豆包大模型",
            "clientType": "web",
        },
        {
            "modelCode": "doubao_mobile",
            "modelName": "豆包移动端",
            "description": "豆包移动端 App",
            "clientType": "mobile",
        },
    ]


def _seed_platforms(session_factory) -> None:
    with session_factory() as db:
        db.add_all(AIPlatform(**platform) for platform in DEFAULT_PLATFORMS)
        db.commit()


def test_platform_list_and_update(client, session_factory):
    _seed_platforms(session_factory)

    listed = client.get(
        "/api/geo-monitoring/platforms", params={"page_size": 50}
    ).json()["data"]
    updated = client.put(
        "/api/geo-monitoring/platforms/deepseek",
        json={
            "model_name": "deepseek-chat",
            "max_concurrency": 4,
            "timeout_seconds": 90,
            "citation_supported": True,
        },
    ).json()["data"]

    assert listed["total"] == len(DEFAULT_PLATFORMS)
    assert {item["platform_code"] for item in listed["items"]} == {
        platform["platform_code"] for platform in DEFAULT_PLATFORMS
    }
    assert updated["model_name"] == "deepseek-chat"
    assert updated["max_concurrency"] == 4
    assert updated["citation_supported"] is True
    detail = client.get("/api/geo-monitoring/platforms/deepseek").json()["data"]
    assert detail["model_name"] == "deepseek-chat"


def test_molizhishu_platform_mappings_are_loaded_from_database(session_factory):
    with session_factory() as db:
        db.add(
            AIPlatform(
                platform_code="molizhishu_custom_web",
                platform_name="自定义模力平台",
                adapter_type="molizhishu",
                model_name="molizhishu:custom_provider",
                search_enabled=True,
                citation_supported=True,
                extra_config={
                    "molizhishu_platform": "custom_provider",
                    "base_platform": "custom",
                    "endpoint_type": "web",
                    "default_mode": "search",
                    "supported_modes": ["standard", "search"],
                },
            )
        )
        db.commit()

        mappings = platform_service.load_molizhishu_platform_mappings(db)

    assert set(mappings) == {"molizhishu_custom_web"}
    assert mappings["molizhishu_custom_web"]["molizhishu_platform"] == "custom_provider"
    assert mappings["molizhishu_custom_web"]["default_mode"] == "search"
    assert mappings["molizhishu_custom_web"]["supported_modes"] == ("standard", "search")


def test_molizhishu_platform_mapping_falls_back_to_model_name_without_extra_config():
    platform = AIPlatform(
        platform_code="molizhishu_custom_web",
        platform_name="自定义模力平台",
        adapter_type="molizhishu",
        model_name="molizhishu:custom_provider",
        extra_config={},
    )

    mapping = platform_service.serialize_molizhishu_platform_mapping(platform)

    assert mapping["molizhishu_platform"] == "custom_provider"
    assert mapping["base_platform"] == "custom_provider"
    assert mapping["default_mode"] == "search"
    assert mapping["supported_modes"] == ("standard", "search")


def test_default_platform_catalog_counts_official_and_molizhishu():
    assert len(OFFICIAL_PLATFORMS) == 5
    assert len(MOLIZHISHU_PLATFORM_MAPPINGS) == 11
    assert len(MOLIZHISHU_PLATFORMS) == 11
    assert len(DEFAULT_PLATFORMS) == 16

    codes = [platform["platform_code"] for platform in DEFAULT_PLATFORMS]
    assert len(codes) == len(set(codes))

    expected_molizhishu_codes = {
        "molizhishu_deepseek_web",
        "molizhishu_deepseek_mobile",
        "molizhishu_doubao_web",
        "molizhishu_doubao_mobile",
        "molizhishu_yuanbao_web",
        "molizhishu_kimi_web",
        "molizhishu_qianwen_web",
        "molizhishu_quark_web",
        "molizhishu_baiduai_web",
        "molizhishu_weibo_zhisou_web",
        "molizhishu_wenxinyiyan_web",
    }
    assert set(MOLIZHISHU_PLATFORM_MAPPINGS) == expected_molizhishu_codes


def test_molizhishu_platform_mappings_use_exact_provider_codes():
    assert MOLIZHISHU_PLATFORM_MAPPINGS["molizhishu_qianwen_web"]["molizhishu_platform"] == "qianwen"
    assert (
        MOLIZHISHU_PLATFORM_MAPPINGS["molizhishu_baiduai_web"]["molizhishu_platform"]
        == "baiduai"
    )
    assert (
        MOLIZHISHU_PLATFORM_MAPPINGS["molizhishu_weibo_zhisou_web"]["molizhishu_platform"]
        == "weibo_zhisou"
    )
    assert (
        MOLIZHISHU_PLATFORM_MAPPINGS["molizhishu_doubao_mobile"]["molizhishu_platform"]
        == "doubao_mobile"
    )


def test_molizhishu_platform_seed_fields(client, session_factory):
    _seed_platforms(session_factory)

    listed = client.get(
        "/api/geo-monitoring/platforms", params={"page_size": 50}
    ).json()["data"]
    by_code = {item["platform_code"]: item for item in listed["items"]}

    platform = by_code["molizhishu_deepseek_web"]
    assert platform["adapter_type"] == "molizhishu"
    assert platform["model_name"] == "molizhishu:deepseek"
    assert platform["search_enabled"] is True
    assert platform["citation_supported"] is True

    extra = platform["extra_config"]
    assert extra["molizhishu_platform"] == "deepseek"
    assert extra["base_platform"] == "deepseek"
    assert extra["endpoint_type"] == "web"
    assert extra["default_mode"] == "reasoning_search"
    assert "reasoning_search" in extra["supported_modes"]


def test_platform_catalog_includes_molizhishu_endpoint_platforms(client, session_factory):
    _seed_platforms(session_factory)

    listed = client.get(
        "/api/geo-monitoring/platforms", params={"page_size": 50}
    ).json()["data"]
    codes = {item["platform_code"] for item in listed["items"]}

    assert "molizhishu_doubao_web" in codes
    assert "molizhishu_doubao_mobile" in codes
    assert "molizhishu_qianwen_web" in codes
    assert "aidso_doubao_web" not in codes


def test_platform_update_validates_limits(client, session_factory):
    _seed_platforms(session_factory)

    invalid = client.put(
        "/api/geo-monitoring/platforms/deepseek",
        json={"max_concurrency": 0, "timeout_seconds": 0},
    ).json()
    missing = client.put(
        "/api/geo-monitoring/platforms/not-found",
        json={"enabled": False},
    ).json()

    assert invalid["code"] == 422
    assert missing["code"] == 40400


def test_platform_list_without_refresh_does_not_call_remote(client, session_factory, monkeypatch):
    _seed_platforms(session_factory)
    calls = {"count": 0}

    def _fetch() -> list[dict]:
        calls["count"] += 1
        return _sample_molizhishu_models_upstream()

    monkeypatch.setattr(
        "app.geo_monitoring.services.platforms.fetch_molizhishu_available_models",
        _fetch,
    )

    payload = client.get(
        "/api/geo-monitoring/platforms", params={"page_size": 50}
    ).json()

    assert payload["code"] == 0
    assert payload["data"]["total"] == len(DEFAULT_PLATFORMS)
    assert calls["count"] == 0


def test_platform_list_refresh_molizhishu_models_syncs_remote_catalog(
    client, session_factory, monkeypatch
):
    _seed_platforms(session_factory)
    monkeypatch.setattr(
        "app.geo_monitoring.services.platforms.fetch_molizhishu_available_models",
        lambda: _sample_molizhishu_models_upstream(),
    )

    payload = client.get(
        "/api/geo-monitoring/platforms",
        params={"page_size": 50, "refresh_molizhishu_models": True},
    ).json()

    assert payload["code"] == 0
    by_code = {item["platform_code"]: item for item in payload["data"]["items"]}

    web = by_code["molizhishu_doubao_web"]
    mobile = by_code["molizhishu_doubao_mobile"]
    assert web["platform_name"] == "豆包"
    assert mobile["platform_name"] == "豆包移动端"
    assert web["model_name"] == "molizhishu:doubao"
    assert mobile["model_name"] == "molizhishu:doubao_mobile"
    assert web["extra_config"]["molizhishu_platform"] == "doubao"
    assert web["extra_config"]["base_platform"] == "doubao"
    assert web["extra_config"]["endpoint_type"] == "web"
    assert web["extra_config"]["provider_description"] == "字节跳动的豆包大模型"
    assert web["extra_config"]["provider_client_type"] == "web"
    assert web["extra_config"]["remote_available"] is True
    assert web["extra_config"]["provider_synced"] is True
    assert mobile["extra_config"]["base_platform"] == "doubao"
    assert mobile["extra_config"]["endpoint_type"] == "app"
    assert mobile["extra_config"]["provider_client_type"] == "mobile"


def test_platform_list_refresh_molizhishu_models_returns_upstream_error(
    client, session_factory, monkeypatch
):
    _seed_platforms(session_factory)

    def _raise() -> list[dict]:
        raise BusinessException(
            code=50210,
            message="模力指数模型列表暂不可用，请稍后重试",
        )

    monkeypatch.setattr(
        "app.geo_monitoring.services.platforms.fetch_molizhishu_available_models",
        _raise,
    )

    with session_factory() as db:
        before = {
            platform.platform_code: platform.platform_name
            for platform in db.execute(select(AIPlatform)).scalars().all()
        }

    payload = client.get(
        "/api/geo-monitoring/platforms",
        params={"refresh_molizhishu_models": True},
    ).json()

    assert payload["code"] == 50210
    assert "模型列表" in payload["message"]

    with session_factory() as db:
        after = {
            platform.platform_code: platform.platform_name
            for platform in db.execute(select(AIPlatform)).scalars().all()
        }
    assert after == before


def test_platform_list_refresh_preserves_local_operational_fields(
    client, session_factory, monkeypatch
):
    _seed_platforms(session_factory)
    client.put(
        "/api/geo-monitoring/platforms/molizhishu_doubao_web",
        json={"enabled": False, "max_concurrency": 7, "timeout_seconds": 180},
    )
    monkeypatch.setattr(
        "app.geo_monitoring.services.platforms.fetch_molizhishu_available_models",
        lambda: _sample_molizhishu_models_upstream(),
    )

    payload = client.get(
        "/api/geo-monitoring/platforms",
        params={"page_size": 50, "refresh_molizhishu_models": True},
    ).json()
    platform = next(
        item
        for item in payload["data"]["items"]
        if item["platform_code"] == "molizhishu_doubao_web"
    )

    assert platform["enabled"] is False
    assert platform["max_concurrency"] == 7
    assert platform["timeout_seconds"] == 180
    assert platform["extra_config"]["default_mode"] == "search"
    assert "search" in platform["extra_config"]["supported_modes"]


def test_platform_list_refresh_marks_missing_remote_models_unavailable(
    client, session_factory, monkeypatch
):
    _seed_platforms(session_factory)
    with session_factory() as db:
        kimi = db.execute(
            select(AIPlatform).where(AIPlatform.platform_code == "molizhishu_kimi_web")
        ).scalar_one()
        extra = dict(kimi.extra_config or {})
        extra["provider_synced"] = True
        extra["remote_available"] = True
        kimi.extra_config = extra
        db.commit()

    monkeypatch.setattr(
        "app.geo_monitoring.services.platforms.fetch_molizhishu_available_models",
        lambda: _sample_molizhishu_models_upstream(),
    )

    client.get(
        "/api/geo-monitoring/platforms",
        params={"refresh_molizhishu_models": True},
    )

    payload = client.get(
        "/api/geo-monitoring/platforms",
        params={"page_size": 50},
    ).json()
    kimi = next(
        item
        for item in payload["data"]["items"]
        if item["platform_code"] == "molizhishu_kimi_web"
    )

    assert kimi["enabled"] is True
    assert kimi["extra_config"]["remote_available"] is False
    assert kimi["extra_config"]["provider_synced"] is True


def test_platform_list_refresh_skips_remote_model_with_overlong_platform_code(
    client, session_factory, monkeypatch
):
    _seed_platforms(session_factory)
    long_model_code = "a" * 22
    monkeypatch.setattr(
        "app.geo_monitoring.services.platforms.fetch_molizhishu_available_models",
        lambda: [
            {
                "modelCode": long_model_code,
                "modelName": "超长模型",
                "description": "应被跳过",
                "clientType": "web",
            },
            *_sample_molizhishu_models_upstream(),
        ],
    )

    payload = client.get(
        "/api/geo-monitoring/platforms",
        params={"page_size": 50, "refresh_molizhishu_models": True},
    ).json()

    assert payload["code"] == 0
    codes = {item["platform_code"] for item in payload["data"]["items"]}
    assert f"molizhishu_{long_model_code}_web" not in codes
    assert "molizhishu_doubao_web" in codes


def test_platform_list_refresh_skips_remote_model_with_invalid_platform_code(
    client, session_factory, monkeypatch
):
    _seed_platforms(session_factory)
    monkeypatch.setattr(
        "app.geo_monitoring.services.platforms.fetch_molizhishu_available_models",
        lambda: [
            {
                "modelCode": "bad-model",
                "modelName": "非法字符模型",
                "description": "应被跳过",
                "clientType": "web",
            },
            *_sample_molizhishu_models_upstream(),
        ],
    )

    payload = client.get(
        "/api/geo-monitoring/platforms",
        params={"page_size": 50, "refresh_molizhishu_models": True},
    ).json()

    assert payload["code"] == 0
    codes = {item["platform_code"] for item in payload["data"]["items"]}
    assert "molizhishu_bad-model_web" not in codes
    assert "molizhishu_doubao_web" in codes


def test_platform_list_refresh_skips_remote_model_with_non_ascii_platform_code(
    client, session_factory, monkeypatch
):
    _seed_platforms(session_factory)
    monkeypatch.setattr(
        "app.geo_monitoring.services.platforms.fetch_molizhishu_available_models",
        lambda: [
            {
                "modelCode": "豆包",
                "modelName": "Unicode 模型码",
                "description": "应被跳过",
                "clientType": "web",
            },
            *_sample_molizhishu_models_upstream(),
        ],
    )

    payload = client.get(
        "/api/geo-monitoring/platforms",
        params={"page_size": 50, "refresh_molizhishu_models": True},
    ).json()

    assert payload["code"] == 0
    codes = {item["platform_code"] for item in payload["data"]["items"]}
    assert "molizhishu_豆包_web" not in codes
    assert "molizhishu_doubao_web" in codes


def test_platform_list_refresh_enabled_true_includes_newly_synced_platforms(
    client, session_factory, monkeypatch
):
    _seed_platforms(session_factory)
    monkeypatch.setattr(
        "app.geo_monitoring.services.platforms.fetch_molizhishu_available_models",
        lambda: [
            {
                "modelCode": "qianwen_mobile",
                "modelName": "通义千问手机端",
                "description": "千问移动端",
                "clientType": "mobile",
            },
            *_sample_molizhishu_models_upstream(),
        ],
    )

    payload = client.get(
        "/api/geo-monitoring/platforms",
        params={
            "page": 1,
            "page_size": 16,
            "enabled": True,
            "refresh_molizhishu_models": True,
        },
    ).json()

    assert payload["code"] == 0
    codes = {item["platform_code"] for item in payload["data"]["items"]}
    assert "molizhishu_qianwen_mobile" in codes
    mobile = next(
        item
        for item in payload["data"]["items"]
        if item["platform_code"] == "molizhishu_qianwen_mobile"
    )
    assert mobile["enabled"] is True
    assert mobile["extra_config"]["default_mode"] == "reasoning_search"
    assert mobile["extra_config"]["supported_modes"] == [
        "standard",
        "reasoning",
        "search",
        "reasoning_search",
    ]


def test_platform_list_refresh_new_remote_model_defaults_enabled(
    client, session_factory, monkeypatch
):
    _seed_platforms(session_factory)
    monkeypatch.setattr(
        "app.geo_monitoring.services.platforms.fetch_molizhishu_available_models",
        lambda: [
            {
                "modelCode": "new_provider",
                "modelName": "新发现模型",
                "description": "远程新增",
                "clientType": "web",
            },
            *_sample_molizhishu_models_upstream(),
        ],
    )

    payload = client.get(
        "/api/geo-monitoring/platforms",
        params={"page_size": 50, "refresh_molizhishu_models": True},
    ).json()
    platform = next(
        item
        for item in payload["data"]["items"]
        if item["platform_code"] == "molizhishu_new_provider_web"
    )

    assert platform["enabled"] is True
    assert platform["extra_config"]["remote_available"] is True
    assert platform["extra_config"]["default_mode"] == "reasoning_search"
    assert platform["extra_config"]["supported_modes"] == [
        "standard",
        "reasoning",
        "search",
        "reasoning_search",
    ]


def test_platform_list_refresh_preserves_capability_fields(
    client, session_factory, monkeypatch
):
    _seed_platforms(session_factory)
    client.put(
        "/api/geo-monitoring/platforms/molizhishu_doubao_web",
        json={"search_enabled": False, "citation_supported": False},
    )
    monkeypatch.setattr(
        "app.geo_monitoring.services.platforms.fetch_molizhishu_available_models",
        lambda: _sample_molizhishu_models_upstream(),
    )

    payload = client.get(
        "/api/geo-monitoring/platforms",
        params={"page_size": 50, "refresh_molizhishu_models": True},
    ).json()
    platform = next(
        item
        for item in payload["data"]["items"]
        if item["platform_code"] == "molizhishu_doubao_web"
    )

    assert platform["search_enabled"] is False
    assert platform["citation_supported"] is False


def test_platform_endpoints_groups_refreshed_molizhishu_models(
    client, session_factory, monkeypatch
):
    _seed_platforms(session_factory)
    monkeypatch.setattr(
        "app.geo_monitoring.services.platforms.fetch_molizhishu_available_models",
        lambda: _sample_molizhishu_models_upstream(),
    )

    client.get(
        "/api/geo-monitoring/platforms",
        params={"refresh_molizhishu_models": True},
    )
    payload = client.get("/api/geo-monitoring/platform-endpoints").json()["data"]
    groups = {group["base_platform"]: group for group in payload["groups"]}

    doubao_codes = {item["platform_code"] for item in groups["doubao"]["endpoints"]}
    assert {"molizhishu_doubao_web", "molizhishu_doubao_mobile"}.issubset(doubao_codes)
    web = next(
        item
        for item in groups["doubao"]["endpoints"]
        if item["platform_code"] == "molizhishu_doubao_web"
    )
    app = next(
        item
        for item in groups["doubao"]["endpoints"]
        if item["platform_code"] == "molizhishu_doubao_mobile"
    )
    assert web["endpoint_type"] == "web"
    assert app["endpoint_type"] == "app"
