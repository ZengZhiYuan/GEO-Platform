"""调度测试夹具。"""

from datetime import datetime, timedelta, timezone

import pytest

from app.core.config import get_settings
from app.geo_monitoring.models import AIPlatform
from app.geo_monitoring.services import collection as collection_service
from app.geo_monitoring.services.platforms import DEFAULT_PLATFORMS

MOLIZHISHU_SCHEDULE_PLATFORM = "molizhishu_doubao_web"

#: interval_schedule 夹具的 anchor（test_schedule_bootstrap.NOW 前 5 分钟，
#: 保证 ``get_next_fire_time(None, NOW)`` 恰好落在 NOW）。
_INTERVAL_ANCHOR = datetime(2026, 8, 26, 11, 55, 0, tzinfo=timezone.utc)


@pytest.fixture
def scheduler():
    """未启动的 BackgroundScheduler（pending Job 仍可查询/增删）。"""
    from apscheduler.schedulers.background import BackgroundScheduler

    scheduler = BackgroundScheduler(timezone="UTC")
    try:
        yield scheduler
    finally:
        # 同步类测试在未 start 的 scheduler 上工作；未启动时 shutdown 抛错
        if scheduler.running:
            scheduler.shutdown(wait=False)


@pytest.fixture
def interval_schedule(session_factory):
    """interval + global 的骨架调和行（TaskRegistry 内合法，60 秒）。"""
    from app.models.schedule import GeoSchedule

    with session_factory() as db:
        row = GeoSchedule(
            name="reconcile-every-60s",
            task_type="skeleton_reconciliation",
            scope_type="global",
            managed_by="system",
            trigger_type="interval",
            interval_seconds=60,
            anchor_at=_INTERVAL_ANCHOR,
            enabled=True,
            misfire_policy="fire_once",
        )
        db.add(row)
        db.commit()
        return row


def seed_platforms(session_factory, disabled: set[str] | None = None) -> None:
    disabled = disabled or set()
    with session_factory() as db:
        db.add_all(
            AIPlatform(
                **platform,
                enabled=platform["platform_code"] not in disabled,
            )
            for platform in DEFAULT_PLATFORMS
        )
        db.commit()


def _configure_molizhishu_runtime(session_factory, monkeypatch) -> None:
    # monkeypatch 负责在测试结束后还原 MOLIZHISHU 环境变量，避免污染后续测试。
    monkeypatch.setenv("MOLIZHISHU_ENABLED", "true")
    monkeypatch.setenv("MOLIZHISHU_API_TOKEN", "test-molizhishu-token")
    get_settings.cache_clear()
    collection_service.configure_runtime(
        collection_service.build_default_runtime(
            session_factory=session_factory,
            runtime_settings=get_settings(),
        )
    )


def active_prompt_setup(client, project_id: int, prompt_count: int = 1) -> dict:
    """通过 monitor-setup 直接建立 active PromptSet（Prompt 写 API 已删除）。"""
    saved = client.put(
        f"/api/geo-monitoring/projects/{project_id}/monitor-setup",
        json={
            "brand": {"brand_name": "目标品牌", "brand_words": ["目标"]},
            "competitors": [],
            "ai_questions": [
                {
                    "prompt_code": f"schedule_prompt_{index + 1}",
                    "prompt_text": f"调度问题 {index + 1}",
                }
                for index in range(prompt_count)
            ],
            "selected_platform_codes": [],
        },
    ).json()
    assert saved["code"] == 0, saved
    active_id = saved["data"]["active_prompt_set_id"]
    listed = client.get(
        f"/api/geo-monitoring/prompt-sets/{active_id}/prompts",
        params={"page": 1, "page_size": 500},
    ).json()["data"]
    prompt_ids = [item["id"] for item in listed["items"]]
    prompt_set = dict(saved["data"])
    prompt_set["id"] = active_id
    return {"prompt_set": prompt_set, "prompt_ids": prompt_ids}


@pytest.fixture
def schedule_setup(client, session_factory, project_id, monkeypatch):
    _configure_molizhishu_runtime(session_factory, monkeypatch)
    disabled = {
        platform["platform_code"]
        for platform in DEFAULT_PLATFORMS
        if platform["platform_code"] != MOLIZHISHU_SCHEDULE_PLATFORM
    }
    seed_platforms(session_factory, disabled=disabled)
    prompts = active_prompt_setup(client, project_id, prompt_count=1)
    return {"project_id": project_id, **prompts}
