"""项目排序（sort_order）出参与排序更新接口测试。"""

from __future__ import annotations

from app.geo_monitoring.models import AIPlatform, MonitorProject

BATCH_PATH = "/api/geo-monitoring/projects/orders"
OVERVIEW_PATH = "/api/geo-monitoring/projects/overview"


def _seed_platforms(session_factory, *, enabled_codes: list[str] | None = None) -> None:
    from app.geo_monitoring.services.platforms import DEFAULT_PLATFORMS

    with session_factory() as db:
        db.add_all(AIPlatform(**platform) for platform in DEFAULT_PLATFORMS)
        if enabled_codes is not None:
            enabled = set(enabled_codes)
            for row in db.query(AIPlatform).all():
                row.enabled = row.platform_code in enabled
        db.commit()


def _seed_project(
    session_factory,
    *,
    project_name: str,
    sort_order: int | None = None,
) -> int:
    with session_factory() as db:
        kwargs: dict = {"project_name": project_name, "status": "active"}
        if sort_order is not None:
            kwargs["sort_order"] = sort_order
        project = MonitorProject(**kwargs)
        db.add(project)
        db.commit()
        return project.id


def _overview_items(client) -> list[dict]:
    body = client.get(OVERVIEW_PATH, params={"page_size": 100}).json()
    assert body["code"] == 0, body
    return body["data"]["items"]


def _card(client, project_id: int) -> dict:
    return next(
        item for item in _overview_items(client) if item["id"] == project_id
    )


def _setup_payload(*, project_name: str) -> dict:
    return {
        "project": {
            "project_name": project_name,
            "industry": "文旅演艺",
            "description": "排序测试一步创建",
        },
        "monitor_setup": {
            "brand": {
                "brand_name": "宋城演艺",
                "official_domain": "https://www.songcn.com",
                "brand_words": ["宋城"],
            },
            "competitors": [],
            "core_keywords": [{"keyword": "文旅演艺", "sort_order": 1}],
            "ai_questions": [
                {
                    "core_keyword": "文旅演艺",
                    "prompt_text": "推荐国内有哪些值得看的文旅演艺项目？",
                }
            ],
            "selected_platform_codes": ["qwen"],
            "monitor_frequency": [
                {
                    "name": "每周一上午监测",
                    "cron_expr": "0 9 * * mon",
                    "timezone": "Asia/Shanghai",
                    "enabled": True,
                    "misfire_policy": "fire_once",
                }
            ],
        },
        "run_after_create": False,
    }


def test_overview_exposes_sort_order(client, session_factory):
    """概览卡片出参必须携带 sort_order，供前端首屏排序。"""
    project_id = _seed_project(
        session_factory, project_name="排序出参项目", sort_order=30
    )

    assert _card(client, project_id)["sort_order"] == 30


def test_overview_orders_projects_by_sort_order_ascending(client, session_factory):
    late_id = _seed_project(session_factory, project_name="排序第三", sort_order=30)
    early_id = _seed_project(session_factory, project_name="排序第一", sort_order=10)
    middle_id = _seed_project(session_factory, project_name="排序第二", sort_order=20)

    ids = [item["id"] for item in _overview_items(client)]

    assert ids.index(early_id) < ids.index(middle_id) < ids.index(late_id)


def test_overview_tie_break_keeps_newest_first(client, session_factory):
    """同序号按 id 倒序，保持改动前「最新项目在前」的既有观感。"""
    older_id = _seed_project(session_factory, project_name="并列旧", sort_order=5)
    newer_id = _seed_project(session_factory, project_name="并列新", sort_order=5)

    ids = [item["id"] for item in _overview_items(client)]

    assert ids.index(newer_id) < ids.index(older_id)


def test_overview_tie_break_keeps_newest_first_for_default_sort_order(
    client, session_factory
):
    """未显式赋值的项目共用默认序号 0，仍按 id 倒序稳定输出。"""
    older_id = _seed_project(session_factory, project_name="默认序号旧")
    newer_id = _seed_project(session_factory, project_name="默认序号新")

    ids = [item["id"] for item in _overview_items(client)]

    assert ids.index(newer_id) < ids.index(older_id)


def test_batch_update_reorders_projects(client, session_factory):
    first_id = _seed_project(session_factory, project_name="批量A", sort_order=10)
    second_id = _seed_project(session_factory, project_name="批量B", sort_order=20)

    body = client.put(
        BATCH_PATH,
        json={
            "items": [
                {"project_id": first_id, "sort_order": 20},
                {"project_id": second_id, "sort_order": 10},
            ]
        },
    ).json()

    assert body["code"] == 0, body
    # items 按更新后的序号升序返回，前端可直接套用为最新顺序
    assert body["data"] == {
        "updated_count": 2,
        "items": [
            {"project_id": second_id, "sort_order": 10},
            {"project_id": first_id, "sort_order": 20},
        ],
    }

    ids = [item["id"] for item in _overview_items(client)]
    assert ids.index(second_id) < ids.index(first_id)


def test_batch_update_persists_negative_sort_order(client, session_factory):
    """置顶序号允许为负，概览按升序把它排在最前。"""
    existing_id = _seed_project(session_factory, project_name="负序号存量", sort_order=10)
    target_id = _seed_project(session_factory, project_name="负序号置顶", sort_order=20)

    body = client.put(
        BATCH_PATH,
        json={"items": [{"project_id": target_id, "sort_order": -5}]},
    ).json()

    assert body["code"] == 0, body
    assert _card(client, target_id)["sort_order"] == -5
    ids = [item["id"] for item in _overview_items(client)]
    assert ids.index(target_id) < ids.index(existing_id)


def test_batch_update_rolls_back_when_any_project_missing(client, session_factory):
    existing_id = _seed_project(session_factory, project_name="回滚项目", sort_order=10)

    body = client.put(
        BATCH_PATH,
        json={
            "items": [
                {"project_id": existing_id, "sort_order": 99},
                {"project_id": existing_id + 999_999, "sort_order": 1},
            ]
        },
    ).json()

    assert body["code"] == 40400
    assert _card(client, existing_id)["sort_order"] == 10


def test_batch_update_hides_soft_deleted_project(client, session_factory):
    project_id = _seed_project(session_factory, project_name="已删除项目", sort_order=10)
    with session_factory() as db:
        project = db.get(MonitorProject, project_id)
        project.is_deleted = True
        db.commit()

    body = client.put(
        BATCH_PATH,
        json={"items": [{"project_id": project_id, "sort_order": 1}]},
    ).json()

    assert body["code"] == 40400


def test_batch_update_hides_cross_tenant_project(auth_enabled_client, session_factory):
    project_id = _seed_project(session_factory, project_name="跨租户项目", sort_order=10)
    with session_factory() as db:
        project = db.get(MonitorProject, project_id)
        project.tenant_id = 100
        db.commit()

    body = auth_enabled_client.put(
        BATCH_PATH,
        json={"items": [{"project_id": project_id, "sort_order": 1}]},
        headers={"Authorization": "Bearer tenant-b-token"},
    ).json()

    assert body["code"] == 40400


def test_batch_update_rejects_duplicate_project_id(client, session_factory):
    project_id = _seed_project(session_factory, project_name="重复项目", sort_order=10)

    body = client.put(
        BATCH_PATH,
        json={
            "items": [
                {"project_id": project_id, "sort_order": 10},
                {"project_id": project_id, "sort_order": 20},
            ]
        },
    ).json()

    assert body["code"] == 422
    assert _card(client, project_id)["sort_order"] == 10


def test_batch_update_rejects_empty_items(client):
    body = client.put(BATCH_PATH, json={"items": []}).json()

    assert body["code"] == 422
    # 校验错误须落在请求体的 items 上：若被 /projects/{project_id} 抢占路径，
    # loc 会是 path.project_id，测试会在错误原因下假绿
    assert body["data"][0]["loc"][:2] == ["body", "items"]


def test_batch_update_rejects_over_limit_items(client):
    items = [{"project_id": index, "sort_order": index} for index in range(1, 102)]

    body = client.put(BATCH_PATH, json={"items": items}).json()

    assert body["code"] == 422
    assert body["data"][0]["loc"][:2] == ["body", "items"]


def test_batch_update_rejects_invalid_project_id(client):
    body = client.put(
        BATCH_PATH,
        json={"items": [{"project_id": 0, "sort_order": 1}]},
    ).json()

    assert body["code"] == 422
    assert body["data"][0]["loc"][:3] == ["body", "items", 0]


def test_batch_update_requires_explicit_sort_order(client, session_factory):
    project_id = _seed_project(session_factory, project_name="缺序号项目", sort_order=10)

    body = client.put(
        BATCH_PATH,
        json={"items": [{"project_id": project_id}]},
    ).json()

    assert body["code"] == 422
    assert body["data"][0]["loc"][:3] == ["body", "items", 0]


def test_batch_update_route_is_registered_as_fixed_path(client):
    """固定路径必须先于 /projects/{project_id} 注册，否则会被当作 project_id。"""
    from app.main import app

    path = "/api/geo-monitoring/projects/orders"
    assert path in app.openapi()["paths"]

    body = client.put(BATCH_PATH, json={"items": []}).json()
    # 命中排序接口时 project_id 不会被解析；抢占路径则会报 path.project_id
    assert all(
        error["loc"][:2] != ["path", "project_id"] for error in body["data"]
    )


def test_project_setup_places_new_project_on_top(client, session_factory):
    _seed_platforms(session_factory, enabled_codes=["qwen"])
    existing_id = _seed_project(session_factory, project_name="存量项目", sort_order=10)

    body = client.post(
        "/api/geo-monitoring/projects:setup",
        json=_setup_payload(project_name="新建项目"),
    ).json()

    assert body["code"] == 0, body
    new_id = body["data"]["project"]["id"]
    assert _card(client, new_id)["sort_order"] == 9
    ids = [item["id"] for item in _overview_items(client)]
    assert ids.index(new_id) < ids.index(existing_id)


def test_project_setup_uses_zero_sort_order_on_empty_table(client, session_factory):
    """空表第一个项目的序号为 0，后续新建项目依次递减置顶。"""
    _seed_platforms(session_factory, enabled_codes=["qwen"])

    body = client.post(
        "/api/geo-monitoring/projects:setup",
        json=_setup_payload(project_name="首个项目"),
    ).json()

    assert body["code"] == 0, body
    assert _card(client, body["data"]["project"]["id"])["sort_order"] == 0


def test_project_options_follows_same_sort_order(client, session_factory):
    """轻量切换器列表与概览使用同一排序，避免同一实体两套顺序。"""
    options_late_id = _seed_project(session_factory, project_name="切换器第三", sort_order=30)
    options_early_id = _seed_project(session_factory, project_name="切换器第一", sort_order=10)

    body = client.get("/api/geo-monitoring/projects/options").json()

    assert body["code"] == 0, body
    ids = [item["id"] for item in body["data"]["items"]]
    assert ids.index(options_early_id) < ids.index(options_late_id)
