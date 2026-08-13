"""Skeleton analysis Settings defaults (SPEC §9 / §14)."""

import pytest
from pydantic import ValidationError

from app.core.config import Settings


def test_skeleton_settings_defaults():
    settings = Settings(_env_file=None)
    assert settings.GEO_GENERATE_SKELETON_SELECT_K == 30
    assert settings.GEO_GENERATE_SKELETON_TOP_SOURCES == 20
    assert settings.GEO_GENERATE_SKELETON_WINDOW_DAYS == 30
    assert settings.GEO_GENERATE_SKELETON_AGENT_CONCURRENCY == 5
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
    assert settings.GEO_GENERATE_SKELETON_ACTOR_TIME_LIMIT_SECONDS == 1800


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
