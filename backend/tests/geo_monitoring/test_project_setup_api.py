"""Task P2-1：一步创建完整项目 API 测试。"""


def _seed_platforms(session_factory, *, enabled_codes: list[str] | None = None) -> None:
    from app.geo_monitoring.models import AIPlatform
    from app.geo_monitoring.services.platforms import AIDSO_PLATFORMS, DEFAULT_PLATFORMS

    with session_factory() as db:
        db.add_all(AIPlatform(**platform) for platform in DEFAULT_PLATFORMS)
        if enabled_codes is not None:
            enabled = set(enabled_codes)
            extra_codes = enabled - {platform["platform_code"] for platform in DEFAULT_PLATFORMS}
            if extra_codes:
                aidso_by_code = {platform["platform_code"]: platform for platform in AIDSO_PLATFORMS}
                db.add_all(
                    AIPlatform(**aidso_by_code[code])
                    for code in sorted(extra_codes)
                    if code in aidso_by_code
                )
            for row in db.query(AIPlatform).all():
                row.enabled = row.platform_code in enabled
        db.commit()


def _setup_payload(*, project_name: str = "一步创建项目", platform_codes: list[str] | None = None):
    return {
        "project": {
            "project_name": project_name,
            "industry": "文旅演艺",
            "description": "创建向导一步提交",
        },
        "monitor_setup": {
            "brand": {
                "brand_name": "宋城演艺",
                "official_domain": "https://www.songcn.com",
                "brand_words": ["宋城", "宋城演艺"],
            },
            "competitors": [
                {"brand_name": "竞品A", "competitor_words": ["竞品A"]},
            ],
            "core_keywords": [{"keyword": "文旅演艺", "sort_order": 1}],
            "ai_questions": [
                {
                    "core_keyword": "文旅演艺",
                    "prompt_text": "推荐国内有哪些值得看的文旅演艺项目？",
                }
            ],
            "selected_platform_codes": platform_codes or ["qwen"],
            "activate_prompt_set": True,
            "monitor_frequency": [
                {
                    "name": "每周一上午监测",
                    "cron_expr": "0 9 * * mon",
                    "timezone": "Asia/Shanghai",
                    "enabled": True,
                    "misfire_policy": "fire_once",
                },
                {
                    "name": "每周四上午监测",
                    "cron_expr": "0 9 * * thu",
                    "timezone": "Asia/Shanghai",
                    "enabled": True,
                    "misfire_policy": "fire_once",
                },
            ],
        },
        "run_after_create": False,
    }


def test_project_setup_activate_prompt_set_with_ai_questions_under_autoflush_false(
    client, session_factory
):
    """回归：autoflush=False 时 persist 后须 flush，否则 activate 查不到新 Prompt。"""
    _seed_platforms(session_factory, enabled_codes=["qwen"])

    response = client.post(
        "/api/geo-monitoring/projects:setup",
        json=_setup_payload(),
    ).json()
    assert response["code"] == 0, response
    data = response["data"]
    assert data["monitor_setup"]["active_prompt_set_id"] is not None
    assert len(data["monitor_setup"]["ai_questions"]) == 1

    from app.geo_monitoring.models import Prompt, PromptSet

    with session_factory() as db:
        prompt_set = db.get(PromptSet, data["monitor_setup"]["active_prompt_set_id"])
        assert prompt_set is not None
        assert prompt_set.status == "active"
        prompts = (
            db.query(Prompt)
            .filter(
                Prompt.prompt_set_id == prompt_set.id,
                Prompt.is_deleted.is_(False),
            )
            .all()
        )
        assert len(prompts) == 1
        assert prompts[0].enabled is True


def test_project_setup_creates_project_and_monitor_setup(client, session_factory):
    _seed_platforms(session_factory, enabled_codes=["qwen"])

    response = client.post(
        "/api/geo-monitoring/projects:setup",
        json=_setup_payload(),
    ).json()
    assert response["code"] == 0, response
    data = response["data"]
    assert data["project"]["project_name"] == "一步创建项目"
    assert data["project"]["status"] == "active"
    assert data["monitor_setup"]["brand"]["brand_name"] == "宋城演艺"
    assert len(data["monitor_setup"]["competitors"]) == 1
    assert len(data["monitor_setup"]["ai_questions"]) == 1
    assert data["monitor_setup"]["selected_platform_codes"] == ["qwen"]
    assert data["monitor_setup"]["active_prompt_set_id"] is not None
    assert data.get("run") is None

    project_id = data["project"]["id"]
    loaded = client.get(
        f"/api/geo-monitoring/projects/{project_id}/monitor-setup"
    ).json()["data"]
    assert loaded["brand"]["brand_name"] == "宋城演艺"


def test_project_setup_rolls_back_on_monitor_setup_failure(client, session_factory):
    _seed_platforms(session_factory, enabled_codes=["qwen"])

    before = client.get("/api/geo-monitoring/projects").json()["data"]["total"]
    payload = _setup_payload(
        project_name="应回滚的项目",
        platform_codes=["invalid_platform"],
    )
    response = client.post("/api/geo-monitoring/projects:setup", json=payload).json()
    assert response["code"] == 40025

    after = client.get("/api/geo-monitoring/projects").json()["data"]["total"]
    assert after == before


def test_project_setup_run_after_create(molizhishu_client, session_factory):
    _seed_platforms(session_factory, enabled_codes=["molizhishu_doubao_web"])

    payload = _setup_payload(
        project_name="创建并运行",
        platform_codes=["molizhishu_doubao_web"],
    )
    payload["run_after_create"] = True
    response = molizhishu_client.post(
        "/api/geo-monitoring/projects:setup", json=payload
    ).json()
    assert response["code"] == 0, response
    data = response["data"]
    assert data["run"] is not None
    assert data["run"]["project_id"] == data["project"]["id"]
    assert data["run"]["collection_source"] == "molizhishu"
    assert data["run"]["status"] in {"pending", "collecting"}


def test_project_setup_run_after_create_inherits_project_provider_screenshot(
    molizhishu_client, session_factory
):
    """一步创建并运行：run_after_create 经 create_run 继承 monitor-setup 的项目级截图策略。"""
    _seed_platforms(session_factory, enabled_codes=["molizhishu_doubao_web"])

    payload = _setup_payload(
        project_name="创建并运行-截图继承",
        platform_codes=["molizhishu_doubao_web"],
    )
    payload["monitor_setup"]["provider_screenshot"] = 1
    payload["run_after_create"] = True
    response = molizhishu_client.post(
        "/api/geo-monitoring/projects:setup", json=payload
    ).json()
    assert response["code"] == 0, response
    data = response["data"]
    assert data["run"] is not None
    assert data["run"]["collection_source"] == "molizhishu"
    # 项目级截图策略应落库并被新建运行继承
    assert data["monitor_setup"]["provider_screenshot"] == 1
    assert data["run"]["provider_screenshot"] == 1


def test_project_setup_run_after_create_requires_activate_prompt_set(
    client, session_factory
):
    _seed_platforms(session_factory, enabled_codes=["qwen"])

    before = client.get("/api/geo-monitoring/projects").json()["data"]["total"]
    payload = _setup_payload(project_name="未激活不应创建")
    payload["monitor_setup"]["activate_prompt_set"] = False
    payload["run_after_create"] = True
    response = client.post("/api/geo-monitoring/projects:setup", json=payload).json()
    assert response["code"] == 40055

    after = client.get("/api/geo-monitoring/projects").json()["data"]["total"]
    assert after == before


def test_project_setup_run_after_create_requires_questions(client, session_factory):
    _seed_platforms(session_factory, enabled_codes=["qwen"])

    before = client.get("/api/geo-monitoring/projects").json()["data"]["total"]
    payload = _setup_payload(project_name="无问题不应创建")
    payload["monitor_setup"]["ai_questions"] = []
    payload["run_after_create"] = True
    response = client.post("/api/geo-monitoring/projects:setup", json=payload).json()
    assert response["code"] == 40901

    after = client.get("/api/geo-monitoring/projects").json()["data"]["total"]
    assert after == before


def test_project_setup_run_after_create_rejects_aidso_platform_with_molizhishu_run(
    client, session_factory
):
    _seed_platforms(session_factory, enabled_codes=["aidso_doubao_web"])

    before = client.get("/api/geo-monitoring/projects").json()["data"]["total"]
    payload = _setup_payload(
        project_name="Aidso平台不应半成功",
        platform_codes=["aidso_doubao_web"],
    )
    payload["run_after_create"] = True
    response = client.post("/api/geo-monitoring/projects:setup", json=payload).json()
    assert response["code"] == 40031

    after = client.get("/api/geo-monitoring/projects").json()["data"]["total"]
    assert after == before


def test_project_setup_available_on_v1_prefix(client, session_factory):
    _seed_platforms(session_factory, enabled_codes=["qwen"])

    response = client.post(
        "/api/v1/geo-monitoring/projects:setup",
        json=_setup_payload(project_name="v1前缀创建"),
    ).json()
    assert response["code"] == 0, response
    assert response["data"]["project"]["project_name"] == "v1前缀创建"


from sqlalchemy import select

from app.geo_monitoring.models import MonitorSchedule


def test_setup_project_creates_submitted_monitor_frequencies(client, session_factory):
    _seed_platforms(session_factory, enabled_codes=["qwen"])
    payload = _setup_payload(project_name="一步创建自定义调度项目")
    payload["monitor_setup"]["monitor_frequency"] = [
        {"name": "周二上午", "cron_expr": "0 9 * * tue"},
        {"name": "周五下午", "cron_expr": "30 15 * * fri", "enabled": False},
    ]

    body = client.post("/api/geo-monitoring/projects:setup", json=payload).json()

    assert body["code"] == 0
    # 响应与提交一致，缺省时区/misfire_policy 按默认值回填
    assert body["data"]["monitor_setup"]["monitor_frequency"] == [
        {
            "name": "周二上午",
            "cron_expr": "0 9 * * tue",
            "timezone": "Asia/Shanghai",
            "enabled": True,
            "misfire_policy": "fire_once",
        },
        {
            "name": "周五下午",
            "cron_expr": "30 15 * * fri",
            "timezone": "Asia/Shanghai",
            "enabled": False,
            "misfire_policy": "fire_once",
        },
    ]
    project_id = body["data"]["project"]["id"]

    # 数据库恰有两条有效调度，均不叫默认名，next_run_at 非空
    with session_factory() as db:
        schedules = list(
            db.execute(
                select(MonitorSchedule)
                .where(
                    MonitorSchedule.project_id == project_id,
                    MonitorSchedule.is_deleted.is_(False),
                )
                .order_by(MonitorSchedule.name)
            )
            .scalars()
            .all()
        )

    assert [(item.name, item.cron_expr, item.enabled) for item in schedules] == [
        ("周二上午", "0 9 * * tue", True),
        ("周五下午", "30 15 * * fri", False),
    ]
    assert all(item.next_run_at is not None for item in schedules)


def test_setup_project_requires_monitor_frequency(client, session_factory):
    _seed_platforms(session_factory, enabled_codes=["qwen"])

    for missing in (None, []):
        before = client.get("/api/geo-monitoring/projects").json()["data"]["total"]
        payload = _setup_payload(project_name="无频次不应创建")
        if missing is None:
            payload["monitor_setup"].pop("monitor_frequency")
        else:
            payload["monitor_setup"]["monitor_frequency"] = []
        body = client.post("/api/geo-monitoring/projects:setup", json=payload).json()

        assert body["code"] == 422, body
        after = client.get("/api/geo-monitoring/projects").json()["data"]["total"]
        assert after == before


def test_setup_project_rejects_null_monitor_frequency(client, session_factory):
    _seed_platforms(session_factory, enabled_codes=["qwen"])
    before = client.get("/api/geo-monitoring/projects").json()["data"]["total"]

    payload = _setup_payload(project_name="null频次不应创建")
    payload["monitor_setup"]["monitor_frequency"] = None
    body = client.post("/api/geo-monitoring/projects:setup", json=payload).json()

    assert body["code"] == 422
    after = client.get("/api/geo-monitoring/projects").json()["data"]["total"]
    assert after == before


def test_setup_project_rejects_duplicate_frequency_names(client, session_factory):
    _seed_platforms(session_factory, enabled_codes=["qwen"])
    before = client.get("/api/geo-monitoring/projects").json()["data"]["total"]

    payload = _setup_payload(project_name="重复频次名称不应创建")
    payload["monitor_setup"]["monitor_frequency"] = [
        {"name": "每周监测", "cron_expr": "0 9 * * mon"},
        {"name": "  每周监测  ", "cron_expr": "0 9 * * thu"},
    ]
    body = client.post("/api/geo-monitoring/projects:setup", json=payload).json()

    assert body["code"] == 422
    after = client.get("/api/geo-monitoring/projects").json()["data"]["total"]
    assert after == before
