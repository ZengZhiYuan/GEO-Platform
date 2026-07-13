"""专项复测脚本：删除 fixture 保护逻辑测试。"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest.mock import MagicMock

import httpx

_SCRIPTS_DIR = Path(__file__).resolve().parents[2] / "scripts"
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import run_api_focused_retest as focused  # noqa: E402


def _json_response(payload: dict, status_code: int = 200) -> httpx.Response:
    return httpx.Response(
        status_code,
        headers={"content-type": "application/json"},
        content=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
    )


def test_create_isolated_project_with_run_fails_when_run_create_errors(monkeypatch):
    calls: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        path = request.url.path
        if request.method == "POST" and path.endswith("/projects"):
            return _json_response({"code": 0, "message": "success", "data": {"id": 101}})
        if request.method == "POST" and path.endswith("/brands"):
            return _json_response({"code": 0, "message": "success", "data": {"id": 1}})
        if request.method == "POST" and path.endswith("/prompt-sets"):
            return _json_response({"code": 0, "message": "success", "data": {"id": 11}})
        if request.method == "POST" and "/prompts" in path:
            return _json_response({"code": 0, "message": "success", "data": {"id": 21}})
        if request.method == "POST" and path.endswith("/activate"):
            return _json_response({"code": 0, "message": "success", "data": {"id": 11}})
        if request.method == "GET" and path.endswith("/platforms"):
            return _json_response(
                {
                    "code": 0,
                    "message": "success",
                    "data": {
                        "items": [{"platform_code": "doubao", "enabled": True}],
                        "total": 1,
                        "page": 1,
                        "page_size": 20,
                    },
                }
            )
        if request.method == "POST" and path.endswith("/runs"):
            return _json_response(
                {"code": 40902, "message": "无可用平台", "data": None},
                status_code=409,
            )
        if request.method == "DELETE" and path.endswith("/projects/101"):
            return _json_response({"code": 0, "message": "success", "data": {"id": 101}})
        raise AssertionError(f"unexpected request: {request.method} {path}")

    transport = httpx.MockTransport(handler)
    with httpx.Client(transport=transport, base_url="http://testserver") as client:
        # 脚本内部使用绝对 URL，需 monkeypatch GEO/BASE 对应请求路径
        monkeypatch.setattr(focused, "BASE", "http://testserver")
        monkeypatch.setattr(focused, "GEO", "http://testserver/api/geo-monitoring")
        project_id, error = focused._create_isolated_project_with_run(client)

    assert project_id is None
    assert "create run failed" in error
    assert ("DELETE", "/api/geo-monitoring/projects/101") in calls


def test_retest_delete_scenarios_requires_run_count(monkeypatch):
    ctx = focused.FocusContext()
    created = {"project": False, "deleted_without_run": False}

    def fake_create(_client):
        created["project"] = True
        return 202, ""

    def fake_req(client, method, url, *, json_body=None, params=None):
        if method == "GET" and url.endswith("/delete-check"):
            body = {
                "code": 0,
                "message": "success",
                "data": {
                    "project_id": 202,
                    "run_count": 0,
                    "report_count": 0,
                    "schedule_count": 2,
                    "can_delete": True,
                    "blocking_reasons": [],
                },
            }
            return 200, body, 1.0
        if method == "DELETE" and url.endswith("/projects/202"):
            created["deleted_without_run"] = True
            return 200, {"code": 0, "message": "success", "data": {"id": 202}}, 1.0
        if method == "DELETE" and url.endswith("/prompts/999999"):
            return 200, {"code": 40400, "message": "not found", "data": None}, 1.0
        if method == "GET" and "/platforms" in url:
            return 200, {"code": 0, "data": {"items": []}}, 1.0
        return 200, {"code": 0, "data": {}}, 1.0

    monkeypatch.setattr(focused, "_destructive_retest_allowed", lambda **_: (True, "local"))
    monkeypatch.setattr(focused, "_create_isolated_project_with_run", fake_create)
    monkeypatch.setattr(focused, "req", fake_req)

    focused.retest_delete_scenarios(MagicMock(), ctx, allow_destructive=True)

    assert created["project"] is True
    assert created["deleted_without_run"] is True  # cleanup only
    check_records = [r for r in ctx.results if "删除检查隔离项目" in r.name]
    delete_records = [
        r for r in ctx.results if "删除隔离 fixture 项目（级联软删除" in r.name
    ]
    assert check_records and check_records[0].passed is False
    assert delete_records == []


def test_destructive_retest_requires_env_for_non_local(monkeypatch):
    monkeypatch.setattr(focused, "BASE", "http://example.com:8000")
    monkeypatch.delenv(focused.DESTRUCTIVE_ENV, raising=False)
    allowed, reason = focused._destructive_retest_allowed(allow_destructive=True)
    assert allowed is False
    assert focused.DESTRUCTIVE_ENV in reason

    monkeypatch.setenv(focused.DESTRUCTIVE_ENV, "1")
    allowed, _ = focused._destructive_retest_allowed(allow_destructive=True)
    assert allowed is True
