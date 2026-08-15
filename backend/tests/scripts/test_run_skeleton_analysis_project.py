"""run_skeleton_analysis_project CLI：授权门禁与同步边界调用次数（Fake LLM 路径）。

不连接真实浏览器 / 公网；run_project 的 pipeline 调用以 async fake 注入。
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

from app.geo_monitoring.models import MonitorProject

_BACKEND_ROOT = Path(__file__).resolve().parents[2]
_SCRIPTS_DIR = _BACKEND_ROOT / "scripts"
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import run_skeleton_analysis_project as cli_mod  # noqa: E402

TENANT_ID = 9


def test_run_project_is_async_coroutine_function():
    """run_project 必须 async 化，供 main 经同步边界一次性 await。"""
    assert asyncio.iscoroutinefunction(cli_mod.run_project)


@pytest.mark.anyio
async def test_run_project_awaits_pipeline(monkeypatch, session_factory, db):
    """run_project async 执行：创建 run 后 await pipeline，再读取终态。"""
    project = MonitorProject(
        project_name="骨架 CLI",
        status="active",
        tenant_id=TENANT_ID,
    )
    db.add(project)
    db.commit()
    db.refresh(project)

    captured: dict = {}

    async def _fake_pipeline(*, session_factory, run_id, **kwargs):
        captured["session_factory"] = session_factory
        captured["run_id"] = run_id
        return "succeeded"

    monkeypatch.setattr(cli_mod, "SessionLocal", session_factory)
    monkeypatch.setattr(cli_mod, "run_skeleton_pipeline", _fake_pipeline)

    result = await cli_mod.run_project(project_id=project.id)

    assert captured["run_id"] == result["run_id"]
    assert captured["session_factory"] is session_factory
    # pipeline 为 fake，未真正执行，run 保持 pending
    assert result["status"] == "pending"


def test_main_unauthorized_creates_no_async_operation(monkeypatch, capsys):
    """未带 --allow-real-llm 时：不得创建 async operation（不调 run_project / 边界）。"""
    async def _run_project(**kwargs):
        raise AssertionError("未授权时不得执行 run_project")

    def _boundary(operation):
        raise AssertionError("未授权时不得调用同步边界")

    monkeypatch.setattr(cli_mod, "run_project", _run_project)
    monkeypatch.setattr(cli_mod, "run_async_from_sync", _boundary)

    rc = cli_mod.main(["--project-id", "1"])

    assert rc == 2
    err = capsys.readouterr().err
    assert "--allow-real-llm" in err


def test_main_authorized_calls_boundary_once(monkeypatch, capsys):
    """授权后：只经同步边界调用一次 async run_project。"""
    order: list[str] = []

    async def _run_project(*, project_id: int):
        order.append(f"run_project:{project_id}")
        return {"status": "succeeded", "run_id": 7}

    def _boundary(operation):
        order.append("boundary")
        return asyncio.run(operation())

    monkeypatch.setattr(cli_mod, "run_project", _run_project)
    monkeypatch.setattr(cli_mod, "run_async_from_sync", _boundary)

    rc = cli_mod.main(["--project-id", "1", "--allow-real-llm"])

    assert rc == 0
    assert order == ["boundary", "run_project:1"]
    out = capsys.readouterr().out
    assert '"status": "succeeded"' in out
