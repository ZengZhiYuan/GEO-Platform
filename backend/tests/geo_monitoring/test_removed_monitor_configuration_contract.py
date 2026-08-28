"""删除项目草稿与 Prompt 草稿/写能力后的 HTTP 契约测试。"""

import pytest


@pytest.fixture
def seeded_platforms(session_factory):
    from app.geo_monitoring.models import AIPlatform
    from app.geo_monitoring.services.platforms import DEFAULT_PLATFORMS

    with session_factory() as db:
        db.add_all(AIPlatform(**p, enabled=True) for p in DEFAULT_PLATFORMS)
        db.commit()


def _minimal_payload(**overrides):
    payload = {
        "brand": {"brand_name": "目标品牌", "brand_words": ["目标"]},
        "competitors": [],
        "ai_questions": [
            {"prompt_text": "国内有哪些文旅演艺项目？", "prompt_code": "Q001"}
        ],
        "selected_platform_codes": [],
    }
    payload.update(overrides)
    return payload


class TestProjectDraftRoutesRemoved:
    def test_all_project_draft_routes_return_404(self, client, project_id):
        paths = [
            ("post", "/api/geo-monitoring/project-drafts"),
            ("put", "/api/geo-monitoring/project-drafts"),
            ("put", "/api/geo-monitoring/project-drafts/current"),
            ("get", "/api/geo-monitoring/project-drafts/current"),
            ("put", "/api/geo-monitoring/project-drafts/1"),
            ("get", "/api/geo-monitoring/project-drafts/1"),
        ]
        for method, path in paths:
            kwargs = {"json": {}} if method != "get" else {}
            response = getattr(client, method)(path, **kwargs)
            assert response.status_code in (404, 405), (method, path)

    def test_project_draft_service_and_repo_removed(self):
        import importlib

        for module_name in (
            "app.geo_monitoring.api.project_drafts",
            "app.geo_monitoring.services.project_drafts",
            "app.geo_monitoring.repositories.project_drafts",
        ):
            assert importlib.util.find_spec(module_name) is None, module_name


class TestPromptWriteRoutesRemoved:
    def test_prompt_write_routes_return_404(self, client, project_id):
        paths = [
            ("post", f"/api/geo-monitoring/projects/{project_id}/prompt-sets"),
            ("put", "/api/geo-monitoring/prompt-sets/1"),
            ("delete", "/api/geo-monitoring/prompt-sets/1"),
            ("post", "/api/geo-monitoring/prompt-sets/1/activate"),
            ("post", "/api/geo-monitoring/prompt-sets/1/prompts"),
            ("put", "/api/geo-monitoring/prompts/1"),
            ("delete", "/api/geo-monitoring/prompts/1"),
        ]
        for method, path in paths:
            kwargs = {"json": {}} if method in ("post", "put") else {}
            response = getattr(client, method)(path, **kwargs)
            assert response.status_code in (404, 405), (method, path)

    def test_prompt_read_routes_still_available(self, client, project_id):
        listed = client.get(
            f"/api/geo-monitoring/projects/{project_id}/prompt-sets"
        ).json()
        assert listed["code"] == 0
        detail = client.get("/api/geo-monitoring/prompt-sets/1")
        # 不存在 → 40400 业务错误（路由仍注册），而不是路由级 404
        assert detail.json()["code"] == 40400


class TestMonitorSetupContract:
    def test_removed_request_fields_return_422(
        self, client, project_id, seeded_platforms
    ):
        response = client.put(
            f"/api/geo-monitoring/projects/{project_id}/monitor-setup",
            json=_minimal_payload(activate_prompt_set=True),
        )
        # 项目约定：Pydantic 校验错误为 HTTP 200 + code=422
        assert response.json()["code"] == 422

    def test_get_has_no_draft_prompt_set_id(self, client, project_id):
        data = client.get(
            f"/api/geo-monitoring/projects/{project_id}/monitor-setup"
        ).json()["data"]
        assert "draft_prompt_set_id" not in data
        assert "active_prompt_set_id" in data

    def test_setup_without_questions_rejected_and_active_only_after_full_save(
        self, client, project_id, seeded_platforms
    ):
        # 首次保存未提供问题 → 拒绝且项目仍未完成
        response = client.put(
            f"/api/geo-monitoring/projects/{project_id}/monitor-setup",
            json=_minimal_payload(ai_questions=[]),
        ).json()
        assert response["code"] == 40022

        data = client.get(
            f"/api/geo-monitoring/projects/{project_id}/monitor-setup"
        ).json()["data"]
        assert data["active_prompt_set_id"] is None

        # 提交完整问题 → 直接创建 active PromptSet
        saved = client.put(
            f"/api/geo-monitoring/projects/{project_id}/monitor-setup",
            json=_minimal_payload(),
        ).json()
        assert saved["code"] == 0, saved
        assert saved["data"]["active_prompt_set_id"] is not None


class TestOneStepSetupDirectlyActive:
    def test_projects_setup_creates_active_prompt_set(self, client, seeded_platforms):
        payload = {
            "project": {"project_name": "一步创建项目"},
            "monitor_setup": _minimal_payload(
                selected_platform_codes=[],
                monitor_frequency=[
                    {
                        "name": "每周一监测",
                        "cron_expr": "0 9 * * mon",
                        "timezone": "Asia/Shanghai",
                        "enabled": True,
                        "misfire_policy": "fire_once",
                    }
                ],
            ),
            "run_after_create": False,
        }
        response = client.post(
            "/api/geo-monitoring/projects:setup", json=payload
        ).json()
        assert response["code"] == 0, response
        setup = response["data"]["monitor_setup"]
        assert setup["active_prompt_set_id"] is not None
        assert "draft_prompt_set_id" not in setup

    def test_activation_error_branch_40055_unreachable(
        self, client, seeded_platforms
    ):
        payload = {
            "project": {"project_name": "无激活标志项目"},
            "monitor_setup": _minimal_payload(
                selected_platform_codes=[],
                monitor_frequency=[
                    {
                        "name": "每周一监测",
                        "cron_expr": "0 9 * * mon",
                        "timezone": "Asia/Shanghai",
                        "enabled": True,
                        "misfire_policy": "fire_once",
                    }
                ],
            ),
            "run_after_create": True,
        }
        response = client.post(
            "/api/geo-monitoring/projects:setup", json=payload
        ).json()
        # 不再要求 activate_prompt_set：缺少的只是运行时平台/调度前置
        assert response["code"] in (0, 40902, 40908)
        assert response["code"] != 40055


class TestPromptSetStatusSchema:
    def test_status_filter_rejects_draft(self, client, project_id):
        response = client.get(
            f"/api/geo-monitoring/projects/{project_id}/prompt-sets",
            params={"status": "draft"},
        )
        assert response.json()["code"] == 422
