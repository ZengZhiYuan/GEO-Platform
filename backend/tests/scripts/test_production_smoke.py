"""Task O4：生产 smoke 分层脚本测试（dry-run / 付费门禁）。"""

from __future__ import annotations

import os
import importlib.util
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
PYTHON = Path(sys.executable)
MOLIZHISHU_SCRIPT = REPO_ROOT / "backend" / "scripts" / "molizhishu_smoke_test.py"
PRODUCTION_SMOKE_SCRIPT = REPO_ROOT / "backend" / "scripts" / "run_production_smoke_test.py"


def _load_production_smoke_module():
    spec = importlib.util.spec_from_file_location(
        "production_smoke_under_test", PRODUCTION_SMOKE_SCRIPT
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _run_script(script: Path, *args: str, env: dict | None = None) -> subprocess.CompletedProcess[str]:
    merged = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    if env:
        merged.update(env)
    return subprocess.run(
        [str(PYTHON), str(script.relative_to(REPO_ROOT)), *args],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=merged,
    )


def test_molizhishu_smoke_dry_run_without_token_fails():
    result = _run_script(
        MOLIZHISHU_SCRIPT,
        env={
            "MOLIZHISHU_ENABLED": "false",
            "MOLIZHISHU_API_TOKEN": "",
        },
    )
    assert result.returncode != 0
    assert "MOLIZHISHU" in (result.stdout + result.stderr)


def test_molizhishu_smoke_default_is_dry_run_without_paid_calls():
    result = _run_script(
        MOLIZHISHU_SCRIPT,
        env={
            "MOLIZHISHU_ENABLED": "true",
            "MOLIZHISHU_API_TOKEN": "test-smoke-token-value",
        },
    )
    output = result.stdout + result.stderr
    assert result.returncode == 0
    assert "dry-run" in output.lower() or "Dry-run" in output or "预检" in output
    assert "test-smoke-token-value" not in output
    assert "--allow-paid-provider" in output


def test_molizhishu_smoke_rejects_paid_without_explicit_flag():
    result = _run_script(
        MOLIZHISHU_SCRIPT,
        "--allow-paid-provider",
        env={
            "MOLIZHISHU_ENABLED": "true",
            "MOLIZHISHU_API_TOKEN": "test-smoke-token-value",
            "MOLIZHISHU_BASE_URL": "https://molizhishu.invalid.test",
        },
    )
    output = result.stdout + result.stderr
    assert "test-smoke-token-value" not in output
    assert result.returncode != 0 or "真实" in output or "adapter" in output.lower()


def test_production_smoke_default_preflight_only():
    result = _run_script(
        PRODUCTION_SMOKE_SCRIPT,
        env={
            "MOLIZHISHU_ENABLED": "false",
            "MOLIZHISHU_API_TOKEN": "",
            "AGENT_LLM_API_KEY": "",
        },
    )
    output = result.stdout + result.stderr
    assert "preflight" in output.lower() or "预检" in output
    assert "business-loop" in output.lower()
    assert result.returncode != 0


def test_production_smoke_business_loop_requires_allow_paid_flag():
    result = _run_script(
        PRODUCTION_SMOKE_SCRIPT,
        "--business-loop",
        env={
            "MOLIZHISHU_ENABLED": "true",
            "MOLIZHISHU_API_TOKEN": "test-smoke-token-value",
        },
    )
    output = result.stdout + result.stderr
    assert result.returncode != 0
    assert "allow-paid-provider" in output.lower() or "allow_paid" in output.lower()
    assert "test-smoke-token-value" not in output


def test_production_smoke_output_redacts_secrets():
    result = _run_script(
        PRODUCTION_SMOKE_SCRIPT,
        env={
            "MOLIZHISHU_ENABLED": "true",
            "MOLIZHISHU_API_TOKEN": "super-secret-molizhishu-token-xyz",
            "AGENT_LLM_API_KEY": "super-secret-agent-key-xyz",
        },
    )
    output = result.stdout + result.stderr
    assert "super-secret-molizhishu-token-xyz" not in output
    assert "super-secret-agent-key-xyz" not in output


def test_business_loop_finalizes_workflow_instead_of_bypassing_barrier(monkeypatch):
    """Break caught: production smoke calls /analyze before workflow finalize."""
    smoke = _load_production_smoke_module()
    requested: list[tuple[str, str]] = []

    def fake_req(_client, method, url, **_kwargs):
        requested.append((method, url))
        if url.endswith("/finalize"):
            return 200, {"code": 0, "data": {"analysis_status": "pending"}}, 1.0
        if url.endswith("/projects/3/citation-tracking/runs/7"):
            return 200, {"code": 0, "data": {"status": "completed"}}, 1.0
        if url.endswith("/runs/7"):
            return 200, {"code": 0, "data": {"analysis_status": "completed"}}, 1.0
        if url.endswith("/reports"):
            return 200, {"code": 0, "data": {"reports": [{"id": 9}]}}, 1.0
        if url.endswith("/download"):
            return 200, b"pdf", 1.0
        raise AssertionError(url)

    monkeypatch.setattr(smoke, "_req", fake_req)
    monkeypatch.setattr(
        smoke,
        "_wait_report_completed",
        lambda _client, _ctx, _report_id: (True, {"status": "completed"}),
    )
    monkeypatch.setattr(smoke.settings, "WORK_CITATION_TRACKING_ENABLED", True)
    ctx = smoke.SmokeContext(base_url="http://test", project_id=3, run_id=7)

    assert smoke._run_analysis_and_report(object(), ctx) is True
    assert requested[0] == (
        "POST",
        "http://test/api/geo-monitoring/runs/7/finalize",
    )
    assert requested[1] == (
        "GET",
        "http://test/api/geo-monitoring/runs/7",
    )
    assert requested[2] == (
        "GET",
        "http://test/api/geo-monitoring/projects/3/citation-tracking/runs/7",
    )
    assert all(not url.endswith("/analyze") for _method, url in requested)


def test_business_loop_fails_when_run_citation_tracking_fails(monkeypatch):
    smoke = _load_production_smoke_module()

    def fake_req(_client, _method, url, **_kwargs):
        if url.endswith("/finalize"):
            return 200, {"code": 0, "data": {"analysis_status": "completed"}}, 1.0
        if url.endswith("/projects/3/citation-tracking/runs/7"):
            return 200, {"code": 0, "data": {"status": "failed"}}, 1.0
        if url.endswith("/runs/7"):
            return 200, {"code": 0, "data": {"analysis_status": "completed"}}, 1.0
        raise AssertionError(url)

    monkeypatch.setattr(smoke, "_req", fake_req)
    monkeypatch.setattr(smoke.settings, "WORK_CITATION_TRACKING_ENABLED", True)
    ctx = smoke.SmokeContext(base_url="http://test", project_id=3, run_id=7)

    assert smoke._run_analysis_and_report(object(), ctx) is False
    assert any(
        step.name == "等待作品引用追踪终态" and not step.passed
        for step in ctx.steps
    )
