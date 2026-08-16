"""Skeleton analysis Settings defaults（SPEC §9 select_k / §14 逐任务化配置）。"""

import pytest
from pydantic import ValidationError

from app.core.config import Settings

_REMOVED_SKELETON_SETTINGS = (
    "GEO_GENERATE_SKELETON_AGENT_CONCURRENCY",
    "GEO_GENERATE_SKELETON_ACTOR_TIME_LIMIT_SECONDS",
)

_TASK_WORKER_COMPOSE_KEYS = (
    "GEO_GENERATE_SKELETON_TASK_WORKER_PROCESSES",
    "GEO_GENERATE_SKELETON_TASK_WORKER_THREADS",
)


def test_skeleton_settings_defaults():
    settings = Settings(_env_file=None)
    assert settings.GEO_GENERATE_SKELETON_SELECT_K == 30
    assert settings.GEO_GENERATE_SKELETON_TOP_SOURCES == 20
    assert settings.GEO_GENERATE_SKELETON_WINDOW_DAYS == 30
    assert settings.GEO_GENERATE_SKELETON_CLASSIFY_BATCH_SIZE == 200
    assert settings.GEO_GENERATE_SKELETON_FETCH_TIMEOUT_SECONDS == 20
    assert settings.GEO_GENERATE_SKELETON_PLAYWRIGHT_TIMEOUT_SECONDS == 30
    assert settings.GEO_GENERATE_SKELETON_PLAYWRIGHT_CONCURRENCY == 3
    assert settings.GEO_GENERATE_SKELETON_CHROMIUM_EXECUTABLE_PATH == ""
    assert settings.GEO_GENERATE_SKELETON_FETCH_MAX_BYTES == 2_000_000
    assert settings.GEO_GENERATE_SKELETON_FETCH_MAX_CHARS == 8_000
    assert settings.GEO_GENERATE_SKELETON_AGENT_MAX_STEPS == 100
    assert settings.GEO_GENERATE_SKELETON_LLM_MODEL == ""
    assert settings.GEO_GENERATE_SKELETON_SCHEDULE_INTERVAL_DAYS == 30
    assert settings.GEO_GENERATE_SKELETON_CLASSIFY_ACTOR_TIME_LIMIT_SECONDS == 900
    assert settings.GEO_GENERATE_SKELETON_CLASSIFY_LEASE_SECONDS == 1200
    assert settings.GEO_GENERATE_SKELETON_COMBO_ACTOR_TIME_LIMIT_SECONDS == 1800
    assert settings.GEO_GENERATE_SKELETON_COMBO_LEASE_SECONDS == 2100
    assert settings.GEO_GENERATE_SKELETON_TASK_MAX_ATTEMPTS == 2
    assert settings.GEO_GENERATE_SKELETON_RECONCILE_INTERVAL_SECONDS == 60
    assert settings.GEO_GENERATE_SKELETON_RECONCILE_TASK_BATCH_SIZE == 200
    assert settings.GEO_GENERATE_SKELETON_RECONCILE_RUN_BATCH_SIZE == 50


def test_skeleton_settings_select_k_accepts_boundaries():
    assert (
        Settings(_env_file=None, GEO_GENERATE_SKELETON_SELECT_K=1)
        .GEO_GENERATE_SKELETON_SELECT_K
        == 1
    )
    assert (
        Settings(_env_file=None, GEO_GENERATE_SKELETON_SELECT_K=200)
        .GEO_GENERATE_SKELETON_SELECT_K
        == 200
    )


@pytest.mark.parametrize("invalid", [0, -1, 201])
def test_skeleton_settings_select_k_rejects_invalid(invalid):
    with pytest.raises(ValidationError):
        Settings(_env_file=None, GEO_GENERATE_SKELETON_SELECT_K=invalid)


def test_removed_skeleton_settings_are_gone():
    settings = Settings(_env_file=None)
    for name in _REMOVED_SKELETON_SETTINGS:
        assert name not in Settings.model_fields
        assert not hasattr(settings, name)


def test_skeleton_task_worker_compose_vars_are_not_settings():
    for name in _TASK_WORKER_COMPOSE_KEYS:
        assert name not in Settings.model_fields
