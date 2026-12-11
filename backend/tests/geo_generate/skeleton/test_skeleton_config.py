"""Skeleton analysis Settings defaults（SPEC §9 select_k / §14 逐任务化配置）。"""

import pytest
from pydantic import ValidationError

from app.core.config import Settings

_TASK_WORKER_COMPOSE_KEYS = (
    "GEO_GENERATE_SKELETON_TASK_WORKER_PROCESSES",
    "GEO_GENERATE_SKELETON_TASK_WORKER_THREADS",
)


def test_skeleton_settings_defaults():
    settings = Settings(_env_file=None)
    assert settings.GEO_GENERATE_SKELETON_SELECT_K == 30
    assert (
        settings.GEO_GENERATE_SKELETON_SOURCE_DOMAIN_WHITELIST
        == "tw.trip.com,m.toutiao.com,m.dianping.com,iesdouyin.com,m.ctrip.com,zhuanlan.zhihu.com"
    )
    # Top N 信源配置已随白名单口径移除（extra=ignore 兼容存量 Nacos 键）
    assert "GEO_GENERATE_SKELETON_TOP_SOURCES" not in Settings.model_fields
    assert settings.GEO_GENERATE_SKELETON_CLASSIFY_BATCH_SIZE == 200
    assert settings.GEO_GENERATE_SKELETON_CLASSIFY_TOKEN_BUDGET == 256000
    assert settings.GEO_GENERATE_SKELETON_CONTENT_CACHE_TTL_DAYS == 7
    assert settings.GEO_GENERATE_SKELETON_FETCH_TIMEOUT_SECONDS == 20
    assert settings.GEO_GENERATE_SKELETON_PLAYWRIGHT_TIMEOUT_SECONDS == 30
    assert settings.GEO_GENERATE_SKELETON_PLAYWRIGHT_CONCURRENCY == 3
    assert settings.GEO_GENERATE_SKELETON_CHROMIUM_EXECUTABLE_PATH == ""
    assert settings.GEO_GENERATE_SKELETON_FETCH_MAX_BYTES == 2_000_000
    assert settings.GEO_GENERATE_SKELETON_FETCH_MAX_CHARS == 20_000
    assert settings.GEO_GENERATE_SKELETON_SCHEDULE_INTERVAL_DAYS == 7
    assert settings.GEO_GENERATE_SKELETON_CLASSIFY_ACTOR_TIME_LIMIT_SECONDS == 900
    assert settings.GEO_GENERATE_SKELETON_CLASSIFY_LEASE_SECONDS == 1200
    assert settings.GEO_GENERATE_SKELETON_COMBO_ACTOR_TIME_LIMIT_SECONDS == 1800
    assert settings.GEO_GENERATE_SKELETON_COMBO_LEASE_SECONDS == 2100
    assert settings.GEO_GENERATE_SKELETON_TASK_MAX_ATTEMPTS == 2
    # Task 16 已删除 GEO_GENERATE_SKELETON_RECONCILE_INTERVAL_SECONDS：
    # 调和触发时间由 geo_schedule 平台行 skeleton.reconciliation 控制
    assert settings.GEO_GENERATE_SKELETON_RECONCILE_TASK_BATCH_SIZE == 200
    assert settings.GEO_GENERATE_SKELETON_RECONCILE_RUN_BATCH_SIZE == 50
    # run 级整体分析输入字符预算（run 创建时快照冻结）
    assert settings.GEO_GENERATE_SKELETON_RUN_ANALYSIS_MAX_PROMPT_CHARS == 500_000


def test_skeleton_everyinfr_apikey_defaults_to_empty():
    """EveryInfra 密钥缺省为空：缺失时运行期按单 URL 软降级，不阻塞启动。"""
    assert Settings(_env_file=None).EVERYINFR_APIKEY == ""


def test_skeleton_everyinfr_apikey_reads_environment(monkeypatch):
    monkeypatch.setenv("EVERYINFR_APIKEY", "env-everyinfr-key")
    assert Settings(_env_file=None).EVERYINFR_APIKEY == "env-everyinfr-key"


def test_skeleton_run_analysis_prompt_chars_rejects_non_positive():
    with pytest.raises(ValidationError):
        Settings(_env_file=None, GEO_GENERATE_SKELETON_RUN_ANALYSIS_MAX_PROMPT_CHARS=0)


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


def test_skeleton_task_worker_compose_vars_are_not_settings():
    for name in _TASK_WORKER_COMPOSE_KEYS:
        assert name not in Settings.model_fields
