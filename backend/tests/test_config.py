import json
import os
import re
import subprocess
import sys
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.core.config import Settings, _parse_comma_separated_keys

_ENV_EXAMPLE_KEY_PATTERN = re.compile(r"^([A-Z][A-Z0-9_]*)=")

# Settings 字段名；对应 .env.example 中的部署配置键（DEBUG 映射为 APP_DEBUG）
_SETTINGS_FIELDS_IN_ENV_EXAMPLE = frozenset(
    {
        "APP_ENV",
        "DEBUG",
        "APP_TIMEZONE",
        "BACKEND_HOST",
        "BACKEND_PORT",
        "DATABASE_URL",
        "REDIS_URL",
        "DRAMATIQ_BROKER",
        "ID_SEGMENT_NAMESPACE",
        "ANALYTICS_CACHE_ENABLED",
        "ANALYTICS_CACHE_REDIS_HOST",
        "ANALYTICS_CACHE_REDIS_PORT",
        "ANALYTICS_CACHE_REDIS_DATABASE",
        "ANALYTICS_CACHE_REDIS_USERNAME",
        "ANALYTICS_CACHE_REDIS_PASSWORD",
        "ANALYTICS_CACHE_REDIS_TIMEOUT_MS",
        "ANALYTICS_CACHE_REDIS_SSL_ENABLED",
        "ANALYTICS_CACHE_TTL_SECONDS",
        "ANALYTICS_CACHE_LOCK_SECONDS",
        "ANALYTICS_CACHE_MAX_VALUE_BYTES",
        "ANALYTICS_CACHE_KEY_VERSION",
        "NACOS_ENABLED",
        "NACOS_SERVER_ADDRESSES",
        "NACOS_NAMESPACE",
        "NACOS_GROUP",
        "NACOS_USERNAME",
        "NACOS_PASSWORD",
        "NACOS_CONFIG_DATA_ID",
        "COLLECTION_REQUEST_TIMEOUT_SECONDS",
        "COLLECTION_MAX_ATTEMPTS",
        "COLLECTION_RETRY_BASE_SECONDS",
        "COLLECTION_AIDSO_MAX_POLLS",
        "COLLECTION_MAX_CONCURRENCY",
        "COLLECTION_RAW_RESPONSE_ENABLED",
        "WORK_CITATION_TRACKING_ENABLED",
        "WORK_CITATION_XHS_TITLE_MATCH_PROJECT_IDS",
        "WORK_TRACKING_IMPORT_MAX_BYTES",
        "WORK_TRACKING_IMPORT_MAX_UNCOMPRESSED_BYTES",
        "WORK_TRACKING_IMPORT_MAX_ROWS",
        "WORK_TRACKING_EXPORT_MAX_WORKS",
        "WORK_TRACKING_EXPORT_MAX_EVENTS",
        "WORK_TRACKING_LLM_SOURCE_CLASSIFY_ENABLED",
        "WORK_TRACKING_LINK_CHECK_ENABLED",
        "WORK_TRACKING_LINK_CHECK_PROXY_URL",
        "WORK_TRACKING_LINK_CHECK_PROXY_ENFORCES_SSRF",
        "WORK_TRACKING_LINK_CHECK_PROXY_ENFORCES_HARD_TIMEOUT",
        "WORK_TRACKING_LINK_CHECK_PROXY_DEADLINE_KEYS_FILE",
        "WORK_TRACKING_LINK_CHECK_TIMEOUT_SECONDS",
        "WORK_TRACKING_LINK_CHECK_MAX_REDIRECTS",
        "WORK_TRACKING_LINK_CHECK_MAX_RESPONSE_BYTES",
        "WORK_TRACKING_LINK_CHECK_MAX_CONCURRENCY",
        "WORK_TRACKING_LINK_CHECK_BATCH_SIZE",
        "WORK_TRACKING_LINK_CHECK_RECHECK_DAYS",
        "WORK_TRACKING_LINK_CHECK_RECHECK_WINDOW_DAYS",
        "WORK_TRACKING_LINK_CHECK_SCAN_SECONDS",
        "WORK_TRACKING_LINK_CHECK_JITTER_SECONDS",
        "WORK_TRACKING_LINK_CHECK_PER_DOMAIN_CONCURRENCY",
        "WORK_TRACKING_LINK_CHECK_PER_DOMAIN_MIN_INTERVAL_SECONDS",
        "WORK_CITATION_PROJECTION_ENABLED",
        "WORK_CITATION_WORK_STATE_ENABLED",
        "WORK_CITATION_PROJECTION_SCHEDULER_ENABLED",
        "WORK_CITATION_FINE_GRAINED_LOCK_ENABLED",
        "WORK_CITATION_PROJECTION_READ_ENABLED",
        "WORK_CITATION_PROJECTION_BATCH_SIZE",
        "WORK_CITATION_PROJECTION_MAX_IN_FLIGHT",
        "WORK_CITATION_PROJECTION_P1_RESERVED_SLOTS",
        "WORK_CITATION_PROJECTION_P0_RESERVED_SLOTS",
        "WORK_CITATION_PROJECTION_SAME_PROJECT_RUN_BARRIER_ENABLED",
        "WORK_CITATION_PROJECTION_DISPATCH_LEASE_SECONDS",
        "WORK_CITATION_PROJECTION_EXECUTION_LEASE_SECONDS",
        "WORK_CITATION_PROJECTION_RUN_BARRIER_LEASE_SECONDS",
        "WORK_CITATION_NEW_WORK_DEBOUNCE_SECONDS",
        "WORK_CITATION_RUN_MAX_AFFECTED_WORKS",
        "WORK_CITATION_MAINTENANCE_BATCH_SIZE",
        "WORK_CITATION_MAINTENANCE_MAX_CANDIDATES",
        "WORK_CITATION_PROJECTION_MAX_ATTEMPTS",
        "WORK_CITATION_PROJECTION_ACTOR_TIME_LIMIT_SECONDS",
        "WORK_CITATION_PROJECTION_STATEMENT_TIMEOUT_SECONDS",
        "WORK_CITATION_PROJECTION_LOCK_TIMEOUT_SECONDS",
        "WORK_CITATION_PROJECTION_RETRY_DELAYS_SECONDS",
        "WORK_CITATION_PROJECTION_BACKFILL_DAYS",
        "WORK_CITATION_WORK_BACKFILL_DAYS",
        "WORK_CITATION_RECONCILE_INCREMENTAL_LOOKBACK_HOURS",
        "WORK_CITATION_RECONCILE_DAILY_SAMPLE_PERCENT",
        "WORK_CITATION_RECONCILE_WEEKLY_FULL_DRY_RUN_ENABLED",
        "ANALYSIS_STALE_SECONDS",
        "ANALYSIS_MAX_AUTO_RETRIES",
        "ANALYSIS_LLM_MAX_CONCURRENCY",
        "DOUBAO_ENABLED",
        "DOUBAO_BASE_URL",
        "DOUBAO_MODEL",
        "DOUBAO_API_KEYS",
        "QWEN_ENABLED",
        "QWEN_BASE_URL",
        "QWEN_MODEL",
        "QWEN_API_KEYS",
        "YUANBAO_ENABLED",
        "YUANBAO_BASE_URL",
        "YUANBAO_MODEL",
        "YUANBAO_CREDENTIALS_JSON",
        "DEEPSEEK_ENABLED",
        "DEEPSEEK_BASE_URL",
        "DEEPSEEK_MODEL",
        "DEEPSEEK_API_KEYS",
        "KIMI_ENABLED",
        "KIMI_BASE_URL",
        "KIMI_MODEL",
        "KIMI_API_KEYS",
        "AIDSO_ENABLED",
        "AIDSO_BASE_URL",
        "AIDSO_API_TOKEN",
        "MOLIZHISHU_ENABLED",
        "MOLIZHISHU_BASE_URL",
        "MOLIZHISHU_API_TOKEN",
        "MOLIZHISHU_MODELS_URL",
        "MOLIZHISHU_REQUEST_TIMEOUT_SECONDS",
        "COLLECTION_MOLIZHISHU_MAX_POLLS",
        "COLLECTION_MOLIZHISHU_POLL_DELAY_SECONDS",
        "MOLIZHISHU_PROVIDER_BATCH_ENABLED",
        "MOLIZHISHU_PROVIDER_BATCH_MAX_SUBTASKS",
        "MOLIZHISHU_DEFAULT_SCREENSHOT",
        "MOLIZHISHU_CALLBACK_ENABLED",
        "MOLIZHISHU_CALLBACK_TOKEN",
        "MOLIZHISHU_REGIONS_URL",
        "MOLIZHISHU_REGIONS_CACHE_SECONDS",
        "AGENT_LLM_BASE_URL",
        "AGENT_LLM_API_KEY",
        "LLM_FAILURE_LOG_ENABLED",
        "LLM_FAILURE_LOG_MAX_CHARS",
        "LLM_FAILURE_LOG_RETENTION_DAYS",
        "HTTP_REQUEST_LOG_ENABLED",
        "HTTP_REQUEST_LOG_MAX_BODY_CHARS",
        "HTTP_REQUEST_LOG_MAX_CAPTURE_BYTES",
        "HTTP_REQUEST_LOG_SENSITIVE_FIELDS",
        "AGENT_LLM_MODEL",
        "AGENT_LLM_PROVIDER",
        "AGENT_LLM_TIMEOUT_SECONDS",
        "AGENT_LLM_MAX_ATTEMPTS",
        "AGENT_LLM_RETRY_BASE_SECONDS",
        "AGENT_LLM_RETRY_MAX_DELAY_SECONDS",
        "AGENT_LLM_RETRY_JITTER_SECONDS",
        "AGENT_LLM_DOMAIN_CLASSIFIER_JSON_MODE_ENABLED",
        "ANALYSIS_STALE_SECONDS",
        "ANALYSIS_MAX_AUTO_RETRIES",
        "ANALYSIS_LLM_MAX_CONCURRENCY",
        "RANK_COMPETITIVENESS_DECAY_FACTOR",
        "MIN_SENTIMENT_PHRASE_CONFIDENCE",
        "SENTIMENT_SOURCE_ENABLED",
        "AI_GENERATION_LLM_ENABLED",
        "AI_GENERATION_TIMEOUT_SECONDS",
        "AI_GENERATION_MAX_ATTEMPTS",
        "AI_GENERATION_MAX_INPUT_CHARS",
        "EVALUATION_TAGS_LLM_ENABLED",
        "EVALUATION_TAGS_LLM_MIN_ANSWERS",
        "EVALUATION_TAGS_LLM_MAX_ANSWERS",
        "EVALUATION_TAGS_LLM_TIMEOUT_SECONDS",
        "EVALUATION_TAGS_LLM_MAX_INPUT_CHARS",
        "API_AUTH_ENABLED",
        "API_AUTH_DEFAULT_TENANT_ID",
        "API_AUTH_BEARER_TOKENS",
        "API_AUTH_TOKEN_MAP_JSON",
        "SCHEDULER_ENABLED",
        "SCHEDULER_TIMEZONE",
        "SCHEDULER_POLL_SECONDS",
        "SCHEDULE_EXECUTION_LEASE_SECONDS",
        "SCHEDULE_EXECUTION_LOG_RETENTION_DAYS",
        "SCHEDULE_EXECUTION_LOG_PURGE_BATCH_SIZE",
        "METRICS_ENABLED",
        "METRICS_TOKEN",
        "METRICS_EXCLUDED_PATHS",
        "API_METRICS_HOST",
        "API_METRICS_PORT",
        "WORKER_METRICS_ENABLED",
        "WORKER_METRICS_HOST",
        "WORKER_METRICS_PORT",
        "WORKER_METRICS_DB_DIR",
        "SCHEDULER_METRICS_ENABLED",
        "SCHEDULER_METRICS_HOST",
        "SCHEDULER_METRICS_PORT",
        "STATE_EXPORTER_HOST",
        "STATE_EXPORTER_PORT",
        "STATE_EXPORTER_REFRESH_SECONDS",
        "STATE_EXPORTER_QUERY_TIMEOUT_SECONDS",
        "STATE_EXPORTER_STALE_AFTER_SECONDS",
        "OBSERVABILITY_BUSINESS_LOOKBACK_DAYS",
        "OBSERVABILITY_DRAMATIQ_NAMESPACE",
        "OBSERVABILITY_QUEUES",
        "OBSERVABILITY_STALL_RUN_PENDING_SECONDS",
        "OBSERVABILITY_STALL_COLLECTION_RUNNING_SECONDS",
        "OBSERVABILITY_STALL_ANALYSIS_PENDING_SECONDS",
        "OBSERVABILITY_STALL_ANALYSIS_RUNNING_SECONDS",
        "OBSERVABILITY_STALL_REPORT_PENDING_SECONDS",
        "OBSERVABILITY_STALL_REPORT_GENERATING_SECONDS",
        "OBSERVABILITY_STALL_PROVIDER_BATCH_SECONDS",
        "OBSERVABILITY_STALL_PROJECTION_PENDING_SECONDS",
        "OBSERVABILITY_STALL_WORK_TRACKING_DUE_SECONDS",
        "OBSERVABILITY_DAILY_RUN_LOOKBACK_HOURS",
        "OBSERVABILITY_RUN_CREATION_GRACE_SECONDS",
        "OBSERVABILITY_RUN_COLLECTION_TIMEOUT_SECONDS",
        "OBSERVABILITY_RUN_ANALYSIS_TIMEOUT_SECONDS",
        "OBSERVABILITY_WEEKLY_REPORT_TIMEOUT_SECONDS",
        "OBSERVABILITY_SCHEDULE_EXECUTION_LOOKBACK_HOURS",
        "OBSERVABILITY_SCHEDULE_LATEST_LOOKBACK_DAYS",
        "OBSERVABILITY_SCHEDULE_DISPATCH_GRACE_SECONDS",
        "OBSERVABILITY_MAX_SCHEDULES",
        "OBSERVABILITY_MAX_RUNS",
        "OBSERVABILITY_MAX_EXECUTION_LOGS",
        "OBSERVABILITY_MAX_SLOTS_PER_SCHEDULE",
        "OBSERVABILITY_TASK_DEFAULT_TIMEOUT_SECONDS",
        "OBSERVABILITY_TASK_TIMEOUT_OVERRIDES",
        "WEEKLY_OPERATIONS_CONFIRM_ENABLED",
        "WEEKLY_OPERATIONS_CONFIRM_ACTOR_IDS",
        "REPORT_STORAGE_DIR",
        "REPORT_PUBLIC_BASE_URL",
        "REPORT_RETENTION_DAYS",
        "REPORT_PDF_ENGINE",
        "REPORT_PDF_ENABLE_FALLBACK",
        "REPORT_CHROMIUM_EXECUTABLE_PATH",
        "REPORT_PDF_RENDER_TIMEOUT_MS",
        "REPORT_PREVIEW_ENABLED",
        "REPORT_SOURCE_OPTIMIZATION_LLM_ENABLED",
        "REPORT_SOURCE_OPTIMIZATION_LLM_TIMEOUT_SECONDS",
        "REPORT_SOURCE_OPTIMIZATION_LLM_MAX_ATTEMPTS",
        "OSS_BASE_URL",
        "OSS_CLIENT_ID",
        "OSS_USERNAME",
        "OSS_PASSWORD",
        "OSS_RSA_PUBLIC_KEY",
        "OSS_TENANT_ID",
        "OSS_CONNECT_TIMEOUT_SECONDS",
        "OSS_READ_TIMEOUT_SECONDS",
        "OSS_TOKEN_SAFETY_WINDOW_SECONDS",
        "OSS_UPLOAD_PURPOSE_CODE",
        "GEO_GENERATE_LLM_BASE_URL",
        "GEO_GENERATE_LLM_API_KEY",
        "GEO_GENERATE_LLM_MODEL",
        "GEO_GENERATE_LLM_TIMEOUT_SECONDS",
        "GEO_GENERATE_LLM_MAX_ATTEMPTS",
        "GEO_GENERATE_MATERIAL_PARSE_STALE_SECONDS",
        "GEO_GENERATE_AI_SUMMARY_STALE_SECONDS",
        "GEO_GENERATE_OPTIMIZATION_REASON_ENABLED",
        "GEO_GENERATE_OPTIMIZATION_REASON_CONCURRENCY",
        "GEO_GENERATE_KB_BASE_URL",
        "GEO_GENERATE_KB_API_KEY",
        "GEO_GENERATE_KB_TIMEOUT_SECONDS",
        "GEO_GENERATE_VECTORIZE_STALE_SECONDS",
        "GEO_GENERATE_SKELETON_SOURCE_DOMAIN_WHITELIST",
        "GEO_GENERATE_SKELETON_CLASSIFY_BATCH_SIZE",
        "GEO_GENERATE_SKELETON_CLASSIFY_TOKEN_BUDGET",
        "GEO_GENERATE_SKELETON_CONTENT_CACHE_TTL_DAYS",
        "GEO_GENERATE_SKELETON_FETCH_TIMEOUT_SECONDS",
        "GEO_GENERATE_SKELETON_PLAYWRIGHT_TIMEOUT_SECONDS",
        "GEO_GENERATE_SKELETON_PLAYWRIGHT_CONCURRENCY",
        "GEO_GENERATE_SKELETON_CHROMIUM_EXECUTABLE_PATH",
        "GEO_GENERATE_SKELETON_FETCH_MAX_BYTES",
        "GEO_GENERATE_SKELETON_FETCH_MAX_CHARS",
        "GEO_GENERATE_SKELETON_SELECT_K",
        "GEO_GENERATE_SKELETON_SCHEDULE_INTERVAL_DAYS",
        "GEO_GENERATE_SKELETON_CLASSIFY_ACTOR_TIME_LIMIT_SECONDS",
        "GEO_GENERATE_SKELETON_CLASSIFY_LEASE_SECONDS",
        "GEO_GENERATE_SKELETON_COMBO_ACTOR_TIME_LIMIT_SECONDS",
        "GEO_GENERATE_SKELETON_COMBO_LEASE_SECONDS",
        "GEO_GENERATE_SKELETON_TASK_MAX_ATTEMPTS",
        "GEO_GENERATE_SKELETON_RECONCILE_TASK_BATCH_SIZE",
        "GEO_GENERATE_SKELETON_RECONCILE_RUN_BATCH_SIZE",
        "GEO_GENERATE_SKELETON_RUN_ANALYSIS_MAX_PROMPT_CHARS",
        "GEO_GENERATE_COPYWRITING_BASE_URL",
        "GEO_GENERATE_COPYWRITING_CLIENT_ID",
        "GEO_GENERATE_COPYWRITING_USERNAME",
        "GEO_GENERATE_COPYWRITING_PASSWORD",
        "GEO_GENERATE_COPYWRITING_RSA_PUBLIC_KEY",
        "GEO_GENERATE_COPYWRITING_TENANT_ID",
        "GEO_GENERATE_COPYWRITING_TIMEOUT_SECONDS",
        "GEO_GENERATE_ARTICLE_AGENT_MAX_STEPS",
        "GEO_GENERATE_ARTICLE_ACTOR_TIME_LIMIT_SECONDS",
        "GEO_GENERATE_AGENT_TRACE_ENABLED",
        "GEO_GENERATE_AGENT_TRACE_DIR",
        "GEO_GENERATE_OPTIMIZATION_ANALYSIS_ACTOR_TIME_LIMIT_SECONDS",
        "COLLECTION_WORKER_PROCESSES",
        "COLLECTION_WORKER_THREADS",
        "WORK_TRACKING_WORKER_PROCESSES",
        "WORK_TRACKING_WORKER_THREADS",
        "ANALYSIS_WORKER_PROCESSES",
        "ANALYSIS_WORKER_THREADS",
        "REPORT_WORKER_PROCESSES",
        "REPORT_WORKER_THREADS",
        "ANALYTICS_CACHE_WORKER_PROCESSES",
        "ANALYTICS_CACHE_WORKER_THREADS",
    }
)

# docker-compose 专用变量，写入 .env.example 供部署参考，但不进入 Settings。
_DEPLOYMENT_ONLY_ENV_EXAMPLE_KEYS = frozenset(
    {
        "GEO_PLAYWRIGHT_BASE_IMAGE",
        "COLLECTION_WORKER_PROCESSES",
        "COLLECTION_WORKER_THREADS",
        "WORK_TRACKING_WORKER_PROCESSES",
        "WORK_TRACKING_WORKER_THREADS",
        "WORK_LINK_CHECK_WORKER_PROCESSES",
        "WORK_LINK_CHECK_WORKER_THREADS",
        "LINK_CHECK_PROXY_IMAGE",
        "LINK_CHECK_DEADLINE_KEYS_FILE",
        "LINK_CHECK_FIREWALL_BACKEND",
        "LINK_CHECK_CONTROL_ALLOW_FILE",
        "ANALYSIS_WORKER_PROCESSES",
        "ANALYSIS_WORKER_THREADS",
        "REPORT_WORKER_PROCESSES",
        "REPORT_WORKER_THREADS",
        "ANALYTICS_CACHE_WORKER_PROCESSES",
        "ANALYTICS_CACHE_WORKER_THREADS",
        "GEO_GENERATE_WORKER_PROCESSES",
        "GEO_GENERATE_WORKER_THREADS",
        "GEO_GENERATE_SKELETON_TASK_WORKER_PROCESSES",
        "GEO_GENERATE_SKELETON_TASK_WORKER_THREADS",
        "MAINTENANCE_WORKER_PROCESSES",
        "MAINTENANCE_WORKER_THREADS",
    }
)


def _env_var_name_for_settings_field(field_name: str) -> str:
    if field_name == "DEBUG":
        return "APP_DEBUG"
    return field_name


def _settings_env_var_names() -> frozenset[str]:
    names = {_env_var_name_for_settings_field(name) for name in Settings.model_fields}
    return frozenset(names)


def _expected_env_example_keys() -> frozenset[str]:
    settings_keys = frozenset(
        _env_var_name_for_settings_field(name)
        for name in _SETTINGS_FIELDS_IN_ENV_EXAMPLE
    )
    return settings_keys | _DEPLOYMENT_ONLY_ENV_EXAMPLE_KEYS


def _parse_env_example_keys(text: str) -> frozenset[str]:
    keys: set[str] = set()
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        match = _ENV_EXAMPLE_KEY_PATTERN.match(stripped)
        if match is None:
            raise AssertionError(f"invalid .env.example line: {line!r}")
        keys.add(match.group(1))
    return frozenset(keys)


def make_settings(**overrides) -> Settings:
    values = {
        "APP_ENV": "test",
        "DATABASE_URL": "sqlite+pysqlite:///:memory:",
        "REDIS_URL": "redis://test-redis.invalid:6379/15",
        "DRAMATIQ_BROKER": "stub",
        "NACOS_ENABLED": False,
        "ID_SEGMENT_NAMESPACE": 12,
        "REPORT_STORAGE_DIR": overrides.pop(
            "REPORT_STORAGE_DIR",
            str(Path(__file__).parent / "_tmp_reports"),
        ),
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


def test_work_tracking_default_scheduler_capacity_covers_default_export_scale(
    tmp_path,
) -> None:
    """默认扫描容量至少应在一天内覆盖默认支持的 1 万作品规模。"""
    settings = make_settings(REPORT_STORAGE_DIR=str(tmp_path))
    daily_capacity = (
        settings.WORK_TRACKING_LINK_CHECK_BATCH_SIZE
        * 86_400
        // settings.WORK_TRACKING_LINK_CHECK_SCAN_SECONDS
    )

    assert daily_capacity >= settings.WORK_TRACKING_EXPORT_MAX_WORKS


def test_sentiment_phrase_confidence_threshold_default_and_override(tmp_path):
    default_settings = make_settings(REPORT_STORAGE_DIR=str(tmp_path))
    override_settings = make_settings(
        REPORT_STORAGE_DIR=str(tmp_path),
        MIN_SENTIMENT_PHRASE_CONFIDENCE="0.45",
    )

    assert default_settings.MIN_SENTIMENT_PHRASE_CONFIDENCE == Decimal("0.40")
    assert override_settings.MIN_SENTIMENT_PHRASE_CONFIDENCE == Decimal("0.45")


@pytest.mark.parametrize("value", ["0", "1"])
def test_sentiment_phrase_confidence_accepts_interval_boundaries(value, tmp_path):
    settings = make_settings(
        REPORT_STORAGE_DIR=str(tmp_path),
        MIN_SENTIMENT_PHRASE_CONFIDENCE=value,
    )

    assert settings.MIN_SENTIMENT_PHRASE_CONFIDENCE == Decimal(value)


@pytest.mark.parametrize(
    "value",
    ["-0.01", "1.01", "-0.1", "1.5", "not-a-number", ""],
)
def test_sentiment_phrase_confidence_rejects_out_of_range_or_invalid(value, tmp_path):
    with pytest.raises(ValidationError):
        make_settings(
            REPORT_STORAGE_DIR=str(tmp_path),
            MIN_SENTIMENT_PHRASE_CONFIDENCE=value,
        )


def _valid_oss_rsa_public_key() -> str:
    fixture = (
        Path(__file__).resolve().parent
        / "geo_monitoring"
        / "reports"
        / "fixtures"
        / "oss_login_postman_contract.json"
    )
    return json.loads(fixture.read_text(encoding="utf-8"))["fixture"][
        "rsa_public_key_pem"
    ]


def test_settings_no_longer_expose_fact_write_switch():
    """Contract：GEO_FACT_WRITE_ENABLED 开关已删除，配置模型不存在该字段。"""
    assert "GEO_FACT_WRITE_ENABLED" not in Settings.model_fields
    assert not hasattr(make_settings(), "GEO_FACT_WRITE_ENABLED")


_LEGACY_TRIGGER_SETTINGS_KEYS = (
    "GEO_GENERATE_SKELETON_RECONCILE_INTERVAL_SECONDS",
    "WORK_CITATION_PROJECTION_SCAN_SECONDS",
    "WORK_CITATION_MAINTENANCE_ENABLED",
    "WORK_CITATION_MAINTENANCE_HOUR",
    "WORK_CITATION_MAINTENANCE_MINUTE",
    "WORK_CITATION_MAINTENANCE_TIMEZONE",
)


def test_scheduler_legacy_trigger_settings_removed_but_internal_params_retained(
    tmp_path,
):
    """Task 16：六个旧触发 Settings 键已从模型移除；调度系统参数与业务内部参数保留。"""
    for key in _LEGACY_TRIGGER_SETTINGS_KEYS:
        assert key not in Settings.model_fields
        assert not hasattr(make_settings(REPORT_STORAGE_DIR=str(tmp_path)), key)
    settings = make_settings(REPORT_STORAGE_DIR=str(tmp_path))
    # 调度系统参数保留
    assert settings.SCHEDULER_POLL_SECONDS == 30
    assert settings.SCHEDULE_EXECUTION_LEASE_SECONDS == 60
    assert settings.SCHEDULE_EXECUTION_LOG_RETENTION_DAYS == 90
    # 业务内部执行参数保留
    assert settings.WORK_CITATION_PROJECTION_ENABLED is False
    assert settings.WORK_CITATION_PROJECTION_BATCH_SIZE == 100
    assert settings.WORK_CITATION_MAINTENANCE_BATCH_SIZE == 100
    assert settings.WORK_CITATION_MAINTENANCE_MAX_CANDIDATES == 5000
    assert settings.GEO_GENERATE_SKELETON_RECONCILE_TASK_BATCH_SIZE == 200
    assert settings.GEO_GENERATE_SKELETON_RECONCILE_RUN_BATCH_SIZE == 50


def test_work_citation_projection_config_defaults(tmp_path):
    settings = make_settings(REPORT_STORAGE_DIR=str(tmp_path))

    assert settings.WORK_CITATION_PROJECTION_ENABLED is False
    assert settings.WORK_CITATION_PROJECTION_READ_ENABLED is False
    assert settings.WORK_CITATION_PROJECTION_BATCH_SIZE == 100
    assert settings.WORK_CITATION_PROJECTION_DISPATCH_LEASE_SECONDS == 120
    assert settings.WORK_CITATION_PROJECTION_MAX_ATTEMPTS == 4
    assert settings.WORK_CITATION_PROJECTION_BACKFILL_DAYS == 180


def test_projection_concurrency_defaults(tmp_path):
    settings = make_settings(REPORT_STORAGE_DIR=str(tmp_path))

    assert settings.WORK_CITATION_PROJECTION_MAX_IN_FLIGHT == 8
    assert settings.WORK_CITATION_PROJECTION_P1_RESERVED_SLOTS == 7
    assert settings.WORK_CITATION_PROJECTION_P0_RESERVED_SLOTS == 1
    assert settings.WORK_CITATION_PROJECTION_DISPATCH_LEASE_SECONDS == 120
    assert settings.WORK_CITATION_PROJECTION_EXECUTION_LEASE_SECONDS == 360
    assert settings.WORK_CITATION_PROJECTION_BACKFILL_DAYS == 180


def test_work_tracking_llm_source_classify_enabled_defaults_true(tmp_path, monkeypatch):
    # 测试环境 conftest 默认写入 false；默认值断言需移除该进程环境变量
    monkeypatch.delenv("WORK_TRACKING_LLM_SOURCE_CLASSIFY_ENABLED", raising=False)
    settings = make_settings(REPORT_STORAGE_DIR=str(tmp_path))

    assert settings.WORK_TRACKING_LLM_SOURCE_CLASSIFY_ENABLED is True
    assert settings.WORK_CITATION_WORK_BACKFILL_DAYS == 30
    assert settings.WORK_CITATION_PROJECTION_RETRY_DELAYS_SECONDS == "30,120,300"


def test_projection_concurrency_removed_single_lease_key():
    assert "WORK_CITATION_PROJECTION_LEASE_SECONDS" not in Settings.model_fields
    assert "WORK_TRACKING_LINK_CHECK_RECHECK_HOURS" not in Settings.model_fields


def test_projection_retry_delays_parsed_as_ascending_seconds(tmp_path):
    settings = make_settings(REPORT_STORAGE_DIR=str(tmp_path))

    assert settings.parsed_work_citation_projection_retry_delays() == [30, 120, 300]


def test_projection_execution_lease_must_exceed_actor_time_limit(tmp_path):
    with pytest.raises(ValidationError, match="execution lease must exceed actor time"):
        make_settings(
            REPORT_STORAGE_DIR=str(tmp_path),
            WORK_CITATION_PROJECTION_ACTOR_TIME_LIMIT_SECONDS=360,
            WORK_CITATION_PROJECTION_EXECUTION_LEASE_SECONDS=360,
        )


def test_projection_run_barrier_lease_must_cover_execution_lease(tmp_path):
    with pytest.raises(ValidationError, match="run barrier lease must cover"):
        make_settings(
            REPORT_STORAGE_DIR=str(tmp_path),
            WORK_CITATION_PROJECTION_EXECUTION_LEASE_SECONDS=400,
            WORK_CITATION_PROJECTION_RUN_BARRIER_LEASE_SECONDS=399,
        )


def test_projection_p0_p1_reserved_slots_must_equal_max_in_flight(tmp_path):
    with pytest.raises(ValidationError, match="reserved slots must equal max in flight"):
        make_settings(
            REPORT_STORAGE_DIR=str(tmp_path),
            WORK_CITATION_PROJECTION_MAX_IN_FLIGHT=8,
            WORK_CITATION_PROJECTION_P1_RESERVED_SLOTS=6,
            WORK_CITATION_PROJECTION_P0_RESERVED_SLOTS=1,
        )


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("WORK_CITATION_PROJECTION_BATCH_SIZE", 0),
        ("WORK_CITATION_PROJECTION_BATCH_SIZE", 1001),
        ("WORK_CITATION_PROJECTION_DISPATCH_LEASE_SECONDS", 0),
        ("WORK_CITATION_PROJECTION_MAX_ATTEMPTS", 0),
        ("WORK_CITATION_PROJECTION_MAX_ATTEMPTS", 21),
        ("WORK_CITATION_PROJECTION_BACKFILL_DAYS", 0),
        ("WORK_CITATION_PROJECTION_BACKFILL_DAYS", 3661),
    ],
)
def test_work_citation_projection_config_rejects_out_of_bounds(tmp_path, field, value):
    with pytest.raises(ValidationError):
        make_settings(REPORT_STORAGE_DIR=str(tmp_path), **{field: value})


def test_work_citation_projection_read_requires_write_enabled(tmp_path):
    with pytest.raises(ValidationError):
        make_settings(
            REPORT_STORAGE_DIR=str(tmp_path),
            WORK_CITATION_PROJECTION_READ_ENABLED=True,
            WORK_CITATION_PROJECTION_ENABLED=False,
        )
    settings = make_settings(
        REPORT_STORAGE_DIR=str(tmp_path),
        WORK_CITATION_PROJECTION_READ_ENABLED=True,
        WORK_CITATION_PROJECTION_ENABLED=True,
    )
    assert settings.WORK_CITATION_PROJECTION_READ_ENABLED is True


def test_xhs_title_project_ids_are_strict_and_deduplicated(tmp_path):
    cfg = make_settings(
        REPORT_STORAGE_DIR=str(tmp_path),
        WORK_CITATION_XHS_TITLE_MATCH_PROJECT_IDS=" 101,205,101 ",
    )
    assert cfg.parsed_work_citation_xhs_title_match_project_ids() == frozenset(
        {101, 205}
    )


def test_xhs_title_project_ids_default_is_closed(tmp_path):
    cfg = make_settings(REPORT_STORAGE_DIR=str(tmp_path))
    assert cfg.WORK_CITATION_XHS_TITLE_MATCH_PROJECT_IDS == ""
    assert cfg.parsed_work_citation_xhs_title_match_project_ids() == frozenset()
    blank = make_settings(
        REPORT_STORAGE_DIR=str(tmp_path),
        WORK_CITATION_XHS_TITLE_MATCH_PROJECT_IDS="   ",
    )
    assert blank.parsed_work_citation_xhs_title_match_project_ids() == frozenset()


@pytest.mark.parametrize(
    "raw",
    ["0", "-1", "x", "101,,205", "101,", ",101", "9223372036854775808", "1.5"],
)
def test_xhs_title_project_ids_reject_invalid_input(tmp_path, raw):
    with pytest.raises(ValidationError):
        make_settings(
            REPORT_STORAGE_DIR=str(tmp_path),
            WORK_CITATION_XHS_TITLE_MATCH_PROJECT_IDS=raw,
        )


def test_fresh_process_imports_config_with_valid_oss_rsa_public_key(tmp_path):
    """配置模块初始化不得因 OSS 公钥校验触发报告包的循环导入。"""
    env = os.environ.copy()
    env.update(
        {
            "APP_ENV": "test",
            "DATABASE_URL": "sqlite+pysqlite:///:memory:",
            "REDIS_URL": "redis://test-redis.invalid:6379/15",
            "DRAMATIQ_BROKER": "stub",
            "NACOS_ENABLED": "false",
            "ID_SEGMENT_NAMESPACE": "12",
            "REPORT_STORAGE_DIR": str(tmp_path / "reports"),
            "OSS_RSA_PUBLIC_KEY": _valid_oss_rsa_public_key(),
        }
    )

    result = subprocess.run(
        [sys.executable, "-c", "import app.core.config"],
        cwd=Path(__file__).parents[1],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr


def _prod_required_overrides() -> dict[str, object]:
    return {
        "APP_ENV": "prod",
        "DRAMATIQ_BROKER": "redis",
        "AGENT_LLM_BASE_URL": "https://agent.example.test/v1",
        "AGENT_LLM_API_KEY": "agent-key",
        "AGENT_LLM_MODEL": "agent-model",
        "GEO_GENERATE_LLM_BASE_URL": "https://geo-generate-llm.example.test/v1",
        "GEO_GENERATE_LLM_API_KEY": "geo-generate-key",
        "GEO_GENERATE_LLM_MODEL": "geo-generate-model",
        "GEO_GENERATE_KB_BASE_URL": "https://kb.example.test",
        "API_AUTH_ENABLED": True,
        "API_AUTH_TOKEN_MAP_JSON": (
            '[{"token":"prod-token","tenant_id":1,"actor_id":1}]'
        ),
        "OSS_BASE_URL": "https://oss.example.test",
        "OSS_CLIENT_ID": "prod-client-id",
        "OSS_USERNAME": "prod-user",
        "OSS_PASSWORD": "prod-pass",
        "OSS_RSA_PUBLIC_KEY": _valid_oss_rsa_public_key(),
    }


def _apply_prod_baseline_env(monkeypatch) -> None:
    """prod 最小配置测试所需的显式环境变量（隔离其他测试对 os.environ 的污染）。"""
    _apply_prod_auth_env(monkeypatch)
    monkeypatch.setenv("MOLIZHISHU_ENABLED", "false")
    monkeypatch.setenv("MOLIZHISHU_API_TOKEN", "")
    monkeypatch.setenv("MOLIZHISHU_PROVIDER_BATCH_ENABLED", "false")


def _apply_prod_auth_env(monkeypatch) -> None:
    monkeypatch.setenv("API_AUTH_ENABLED", "true")
    monkeypatch.setenv(
        "API_AUTH_TOKEN_MAP_JSON",
        '[{"token":"prod-token","tenant_id":1,"actor_id":1}]',
    )


def test_prod_rejects_stub_dramatiq_broker(tmp_path):
    overrides = _prod_required_overrides()
    overrides["DRAMATIQ_BROKER"] = "stub"
    with pytest.raises(ValidationError, match="DRAMATIQ_BROKER"):
        make_settings(REPORT_STORAGE_DIR=str(tmp_path), **overrides)


@pytest.mark.parametrize(
    "field_name",
    ["AGENT_LLM_BASE_URL", "AGENT_LLM_API_KEY", "AGENT_LLM_MODEL"],
)
def test_prod_requires_agent_llm_configuration(tmp_path, field_name):
    overrides = _prod_required_overrides()
    overrides[field_name] = ""
    with pytest.raises(ValidationError, match=field_name):
        make_settings(REPORT_STORAGE_DIR=str(tmp_path), **overrides)


def test_prod_accepts_valid_minimal_configuration(tmp_path, monkeypatch):
    _apply_prod_baseline_env(monkeypatch)
    settings = make_settings(
        REPORT_STORAGE_DIR=str(tmp_path),
        **_prod_required_overrides(),
    )

    assert settings.APP_ENV == "prod"
    assert settings.DRAMATIQ_BROKER == "redis"
    assert settings.AGENT_LLM_MODEL == "agent-model"
    assert settings.API_AUTH_ENABLED is True


def test_prod_link_checker_requires_controlled_proxy(tmp_path, monkeypatch):
    _apply_prod_baseline_env(monkeypatch)
    with pytest.raises(ValidationError, match="WORK_TRACKING_LINK_CHECK_PROXY_URL"):
        make_settings(
            REPORT_STORAGE_DIR=str(tmp_path),
            **_prod_required_overrides(),
            WORK_CITATION_TRACKING_ENABLED=True,
            WORK_TRACKING_LINK_CHECK_ENABLED=True,
        )


def test_prod_link_checker_accepts_controlled_proxy(tmp_path, monkeypatch):
    _apply_prod_baseline_env(monkeypatch)
    settings = make_settings(
        REPORT_STORAGE_DIR=str(tmp_path),
        **_prod_required_overrides(),
        WORK_CITATION_TRACKING_ENABLED=True,
        WORK_TRACKING_LINK_CHECK_ENABLED=True,
        WORK_TRACKING_LINK_CHECK_PROXY_URL="https://egress-proxy.example.test",
        WORK_TRACKING_LINK_CHECK_PROXY_ENFORCES_SSRF=True,
        WORK_TRACKING_LINK_CHECK_PROXY_ENFORCES_HARD_TIMEOUT=True,
        WORK_TRACKING_LINK_CHECK_PROXY_DEADLINE_KEYS_FILE=str(
            tmp_path / "deadline_keys.json"
        ),
    )
    assert settings.WORK_TRACKING_LINK_CHECK_ENABLED is True


def test_prod_link_checker_rejects_proxy_without_ssrf_guarantee(
    tmp_path, monkeypatch
):
    _apply_prod_baseline_env(monkeypatch)
    with pytest.raises(
        ValidationError, match="WORK_TRACKING_LINK_CHECK_PROXY_ENFORCES_SSRF"
    ):
        make_settings(
            REPORT_STORAGE_DIR=str(tmp_path),
            **_prod_required_overrides(),
            WORK_CITATION_TRACKING_ENABLED=True,
            WORK_TRACKING_LINK_CHECK_ENABLED=True,
            WORK_TRACKING_LINK_CHECK_PROXY_URL="https://generic-proxy.example.test",
        )


def test_prod_link_checker_rejects_proxy_without_hard_timeout_guarantee(
    tmp_path, monkeypatch
):
    _apply_prod_baseline_env(monkeypatch)
    with pytest.raises(
        ValidationError,
        match="WORK_TRACKING_LINK_CHECK_PROXY_ENFORCES_HARD_TIMEOUT",
    ):
        make_settings(
            REPORT_STORAGE_DIR=str(tmp_path),
            **_prod_required_overrides(),
            WORK_CITATION_TRACKING_ENABLED=True,
            WORK_TRACKING_LINK_CHECK_ENABLED=True,
            WORK_TRACKING_LINK_CHECK_PROXY_URL="https://generic-proxy.example.test",
            WORK_TRACKING_LINK_CHECK_PROXY_ENFORCES_SSRF=True,
        )


def test_prod_link_checker_requires_deadline_keys_file(tmp_path, monkeypatch):
    _apply_prod_baseline_env(monkeypatch)
    with pytest.raises(
        ValidationError, match="WORK_TRACKING_LINK_CHECK_PROXY_DEADLINE_KEYS_FILE"
    ):
        make_settings(
            REPORT_STORAGE_DIR=str(tmp_path),
            **_prod_required_overrides(),
            WORK_CITATION_TRACKING_ENABLED=True,
            WORK_TRACKING_LINK_CHECK_ENABLED=True,
            WORK_TRACKING_LINK_CHECK_PROXY_URL="https://egress-proxy.example.test",
            WORK_TRACKING_LINK_CHECK_PROXY_ENFORCES_SSRF=True,
            WORK_TRACKING_LINK_CHECK_PROXY_ENFORCES_HARD_TIMEOUT=True,
        )


def test_prod_link_checker_accepts_deadline_keys_file_path_without_reading_it(
    tmp_path, monkeypatch
):
    """仅给出非空路径即可构造 Settings；全局配置阶段不读取密钥文件内容。"""
    _apply_prod_baseline_env(monkeypatch)
    keys_file = str(tmp_path / "missing_deadline_keys.json")
    settings = make_settings(
        REPORT_STORAGE_DIR=str(tmp_path),
        **_prod_required_overrides(),
        WORK_CITATION_TRACKING_ENABLED=True,
        WORK_TRACKING_LINK_CHECK_ENABLED=True,
        WORK_TRACKING_LINK_CHECK_PROXY_URL="https://egress-proxy.example.test",
        WORK_TRACKING_LINK_CHECK_PROXY_ENFORCES_SSRF=True,
        WORK_TRACKING_LINK_CHECK_PROXY_ENFORCES_HARD_TIMEOUT=True,
        WORK_TRACKING_LINK_CHECK_PROXY_DEADLINE_KEYS_FILE=keys_file,
    )
    assert settings.WORK_TRACKING_LINK_CHECK_PROXY_DEADLINE_KEYS_FILE == keys_file


def test_work_tracking_import_rows_cannot_exceed_parser_safety_limit():
    with pytest.raises(ValidationError, match="WORK_TRACKING_IMPORT_MAX_ROWS"):
        make_settings(WORK_TRACKING_IMPORT_MAX_ROWS=1001)


def test_work_link_recheck_window_days_default_and_override(tmp_path):
    default_settings = make_settings(REPORT_STORAGE_DIR=str(tmp_path))
    custom_settings = make_settings(
        REPORT_STORAGE_DIR=str(tmp_path),
        WORK_TRACKING_LINK_CHECK_RECHECK_WINDOW_DAYS="45",
    )

    assert default_settings.WORK_TRACKING_LINK_CHECK_RECHECK_WINDOW_DAYS == 30
    assert custom_settings.WORK_TRACKING_LINK_CHECK_RECHECK_WINDOW_DAYS == 45


@pytest.mark.parametrize("value", [0, 366])
def test_work_link_recheck_window_days_rejects_out_of_bounds(tmp_path, value):
    with pytest.raises(ValidationError):
        make_settings(
            REPORT_STORAGE_DIR=str(tmp_path),
            WORK_TRACKING_LINK_CHECK_RECHECK_WINDOW_DAYS=value,
        )


def test_prod_accepts_bearer_tokens_without_token_map_json(tmp_path, monkeypatch):
    _apply_prod_baseline_env(monkeypatch)
    monkeypatch.setenv("API_AUTH_BEARER_TOKENS", "prod-bearer-token")
    monkeypatch.delenv("API_AUTH_TOKEN_MAP_JSON", raising=False)

    settings = make_settings(
        REPORT_STORAGE_DIR=str(tmp_path),
        APP_ENV="prod",
        DRAMATIQ_BROKER="redis",
        AGENT_LLM_BASE_URL="https://agent.example.test/v1",
        AGENT_LLM_API_KEY="agent-key",
        AGENT_LLM_MODEL="agent-model",
        GEO_GENERATE_LLM_BASE_URL="https://geo-generate-llm.example.test/v1",
        GEO_GENERATE_LLM_API_KEY="geo-generate-key",
        GEO_GENERATE_LLM_MODEL="geo-generate-model",
        GEO_GENERATE_KB_BASE_URL="https://kb.example.test",
        API_AUTH_ENABLED=True,
        API_AUTH_BEARER_TOKENS="prod-bearer-token",
        API_AUTH_TOKEN_MAP_JSON="[]",
        OSS_BASE_URL="https://oss.example.test",
        OSS_CLIENT_ID="prod-client-id",
        OSS_USERNAME="prod-user",
        OSS_PASSWORD="prod-pass",
        OSS_RSA_PUBLIC_KEY=_valid_oss_rsa_public_key(),
    )

    entries = settings.parsed_api_auth_token_entries()
    assert len(entries) == 1
    assert entries[0].token == "prod-bearer-token"


def test_prod_molizhishu_requires_explicit_env_vars(tmp_path, monkeypatch):
    _apply_prod_auth_env(monkeypatch)
    monkeypatch.setenv("MOLIZHISHU_ENABLED", "true")
    monkeypatch.setenv("MOLIZHISHU_API_TOKEN", "molizhishu-token")

    with pytest.raises(ValidationError, match="MOLIZHISHU_PROVIDER_BATCH_ENABLED"):
        make_settings(
            REPORT_STORAGE_DIR=str(tmp_path),
            **_prod_required_overrides(),
            MOLIZHISHU_ENABLED=True,
            MOLIZHISHU_API_TOKEN="molizhishu-token",
        )


def test_prod_molizhishu_accepts_explicit_env_vars(tmp_path, monkeypatch):
    _apply_prod_auth_env(monkeypatch)
    monkeypatch.setenv("MOLIZHISHU_ENABLED", "true")
    monkeypatch.setenv("MOLIZHISHU_API_TOKEN", "molizhishu-token")
    monkeypatch.setenv("MOLIZHISHU_PROVIDER_BATCH_ENABLED", "true")

    settings = make_settings(
        REPORT_STORAGE_DIR=str(tmp_path),
        **_prod_required_overrides(),
        MOLIZHISHU_ENABLED=True,
        MOLIZHISHU_API_TOKEN="molizhishu-token",
        MOLIZHISHU_PROVIDER_BATCH_ENABLED=True,
    )

    assert settings.MOLIZHISHU_ENABLED is True
    assert settings.MOLIZHISHU_PROVIDER_BATCH_ENABLED is True


def test_prod_without_geo_generate_oss_keys_still_loads(tmp_path, monkeypatch):
    """生成域不再要求独立 OSS 账号；仅 OSS_* 即可。"""
    _apply_prod_baseline_env(monkeypatch)
    overrides = _prod_required_overrides()
    assert "GEO_GENERATE_OSS_CLIENT_ID" not in overrides
    settings = make_settings(REPORT_STORAGE_DIR=str(tmp_path), **overrides)
    assert settings.OSS_CLIENT_ID == "prod-client-id"
    assert not hasattr(settings, "GEO_GENERATE_OSS_CLIENT_ID")


def test_runtime_summary_geo_generate_oss_reuses_report_credentials():
    settings = make_settings(
        OSS_CLIENT_ID="cid",
        OSS_USERNAME="u",
        OSS_PASSWORD="p",
        OSS_RSA_PUBLIC_KEY=_valid_oss_rsa_public_key(),
    )
    summary = settings.runtime_summary()
    assert summary["geo_generate"]["oss"]["has_credentials"] is True
    assert summary["report"]["oss"]["has_credentials"] is True


def test_llm_failure_log_retention_days_defaults_and_allows_zero():
    assert make_settings().LLM_FAILURE_LOG_RETENTION_DAYS == 90
    assert make_settings(LLM_FAILURE_LOG_RETENTION_DAYS=0).LLM_FAILURE_LOG_RETENTION_DAYS == 0


def test_http_request_log_settings_defaults_and_custom_sensitive_fields():
    settings = make_settings(
        HTTP_REQUEST_LOG_SENSITIVE_FIELDS="mobile, session_id"
    )
    assert settings.HTTP_REQUEST_LOG_ENABLED is True
    assert settings.HTTP_REQUEST_LOG_MAX_BODY_CHARS == 20000
    assert settings.HTTP_REQUEST_LOG_SENSITIVE_FIELDS == "mobile, session_id"


def test_http_request_log_max_body_chars_rejects_non_positive():
    with pytest.raises(
        ValidationError, match="HTTP_REQUEST_LOG_MAX_BODY_CHARS"
    ):
        make_settings(HTTP_REQUEST_LOG_MAX_BODY_CHARS=0)


def test_http_request_log_max_capture_bytes_default_and_validation():
    assert make_settings().HTTP_REQUEST_LOG_MAX_CAPTURE_BYTES == 1048576
    with pytest.raises(
        ValidationError, match="HTTP_REQUEST_LOG_MAX_CAPTURE_BYTES"
    ):
        make_settings(HTTP_REQUEST_LOG_MAX_CAPTURE_BYTES=0)


def test_llm_failure_log_retention_days_rejects_negative(tmp_path):
    with pytest.raises(ValidationError, match="LLM_FAILURE_LOG_RETENTION_DAYS"):
        make_settings(
            REPORT_STORAGE_DIR=str(tmp_path), LLM_FAILURE_LOG_RETENTION_DAYS=-1
        )


def test_geo_generate_llm_settings_defaults():
    settings = make_settings()
    assert settings.GEO_GENERATE_LLM_BASE_URL == ""
    assert settings.GEO_GENERATE_LLM_API_KEY == ""
    assert settings.GEO_GENERATE_LLM_MODEL == ""
    assert settings.GEO_GENERATE_LLM_TIMEOUT_SECONDS == 300
    assert settings.GEO_GENERATE_LLM_MAX_ATTEMPTS == 3
    assert settings.GEO_GENERATE_MATERIAL_PARSE_STALE_SECONDS == 300
    assert settings.GEO_GENERATE_AI_SUMMARY_STALE_SECONDS == 600


def test_geo_generate_llm_max_attempts_default_and_ge_one_boundary():
    """GEO_GENERATE_LLM_MAX_ATTEMPTS 默认 3；ge=1 允许 1、拒绝 0。"""
    assert make_settings(GEO_GENERATE_LLM_MAX_ATTEMPTS=1).GEO_GENERATE_LLM_MAX_ATTEMPTS == 1
    with pytest.raises(ValidationError, match="GEO_GENERATE_LLM_MAX_ATTEMPTS"):
        make_settings(GEO_GENERATE_LLM_MAX_ATTEMPTS=0)
    with pytest.raises(ValidationError, match="GEO_GENERATE_LLM_MAX_ATTEMPTS"):
        make_settings(GEO_GENERATE_LLM_MAX_ATTEMPTS=-1)


def test_optimization_reason_llm_enabled_by_default():
    settings = make_settings()
    assert settings.GEO_GENERATE_OPTIMIZATION_REASON_ENABLED is True


@pytest.mark.parametrize(
    "field_name",
    [
        "GEO_GENERATE_LLM_BASE_URL",
        "GEO_GENERATE_LLM_API_KEY",
        "GEO_GENERATE_LLM_MODEL",
    ],
)
def test_prod_requires_geo_generate_llm_configuration(tmp_path, field_name, monkeypatch):
    _apply_prod_baseline_env(monkeypatch)
    overrides = _prod_required_overrides()
    overrides[field_name] = ""
    with pytest.raises(ValidationError, match=field_name):
        make_settings(REPORT_STORAGE_DIR=str(tmp_path), **overrides)


@pytest.mark.parametrize(
    ("field_name", "value"),
    [
        ("GEO_GENERATE_LLM_TIMEOUT_SECONDS", 0),
        ("GEO_GENERATE_LLM_MAX_ATTEMPTS", 0),
        ("GEO_GENERATE_MATERIAL_PARSE_STALE_SECONDS", 0),
        ("GEO_GENERATE_AI_SUMMARY_STALE_SECONDS", 0),
        ("ANALYSIS_LLM_MAX_CONCURRENCY", 0),
    ],
)
def test_geo_generate_positive_int_settings_reject_non_positive(
    tmp_path, field_name, value
):
    with pytest.raises(ValidationError, match=field_name):
        make_settings(REPORT_STORAGE_DIR=str(tmp_path), **{field_name: value})


def test_geo_generate_ai_summary_stale_must_exceed_llm_timeout(tmp_path):
    with pytest.raises(ValidationError, match="GEO_GENERATE_AI_SUMMARY_STALE_SECONDS"):
        make_settings(
            REPORT_STORAGE_DIR=str(tmp_path),
            GEO_GENERATE_LLM_TIMEOUT_SECONDS=120,
            GEO_GENERATE_AI_SUMMARY_STALE_SECONDS=120,
        )


def test_geo_generate_kb_settings_defaults():
    settings = make_settings()
    assert settings.GEO_GENERATE_KB_BASE_URL == ""
    assert "GEO_GENERATE_KB_TENANT_ID" not in type(settings).model_fields
    assert settings.GEO_GENERATE_KB_API_KEY == ""
    assert settings.GEO_GENERATE_KB_TIMEOUT_SECONDS == 60
    assert settings.GEO_GENERATE_VECTORIZE_STALE_SECONDS == 300


def test_prod_requires_geo_generate_kb_base_url(tmp_path, monkeypatch):
    _apply_prod_baseline_env(monkeypatch)
    overrides = _prod_required_overrides()
    overrides["GEO_GENERATE_KB_BASE_URL"] = ""
    with pytest.raises(ValidationError, match="GEO_GENERATE_KB_BASE_URL"):
        make_settings(REPORT_STORAGE_DIR=str(tmp_path), **overrides)


@pytest.mark.parametrize(
    ("field_name", "value"),
    [
        ("GEO_GENERATE_KB_TIMEOUT_SECONDS", 0),
        ("GEO_GENERATE_VECTORIZE_STALE_SECONDS", 0),
    ],
)
def test_geo_generate_kb_positive_int_settings_reject_non_positive(
    tmp_path, field_name, value
):
    with pytest.raises(ValidationError, match=field_name):
        make_settings(REPORT_STORAGE_DIR=str(tmp_path), **{field_name: value})


@pytest.mark.parametrize(
    "field_name",
    [
        "GEO_GENERATE_SKELETON_CLASSIFY_ACTOR_TIME_LIMIT_SECONDS",
        "GEO_GENERATE_SKELETON_CLASSIFY_LEASE_SECONDS",
        "GEO_GENERATE_SKELETON_COMBO_ACTOR_TIME_LIMIT_SECONDS",
        "GEO_GENERATE_SKELETON_COMBO_LEASE_SECONDS",
        "GEO_GENERATE_SKELETON_TASK_MAX_ATTEMPTS",
        "GEO_GENERATE_SKELETON_RECONCILE_TASK_BATCH_SIZE",
        "GEO_GENERATE_SKELETON_RECONCILE_RUN_BATCH_SIZE",
    ],
)
def test_skeleton_task_positive_int_settings_reject_non_positive(tmp_path, field_name):
    with pytest.raises(ValidationError, match=field_name):
        make_settings(REPORT_STORAGE_DIR=str(tmp_path), **{field_name: 0})


def test_skeleton_classify_lease_must_exceed_actor_time_limit(tmp_path):
    with pytest.raises(
        ValidationError, match="GEO_GENERATE_SKELETON_CLASSIFY_LEASE_SECONDS"
    ):
        make_settings(
            REPORT_STORAGE_DIR=str(tmp_path),
            GEO_GENERATE_SKELETON_CLASSIFY_ACTOR_TIME_LIMIT_SECONDS=900,
            GEO_GENERATE_SKELETON_CLASSIFY_LEASE_SECONDS=900,
        )


# ---------------------------------------------------------------------------
# 骨架周配置推送中台：前 5 项任一为空 = 功能关闭（跳过推送）；
# 默认值见 SPEC「2026-10-17-骨架周配置推送中台」§6。
# ---------------------------------------------------------------------------


def test_copywriting_push_defaults_disable_feature(tmp_path):
    settings = make_settings(REPORT_STORAGE_DIR=str(tmp_path))

    assert settings.GEO_GENERATE_COPYWRITING_BASE_URL == ""
    assert settings.GEO_GENERATE_COPYWRITING_CLIENT_ID == ""
    assert settings.GEO_GENERATE_COPYWRITING_USERNAME == ""
    assert settings.GEO_GENERATE_COPYWRITING_PASSWORD.get_secret_value() == ""
    assert settings.GEO_GENERATE_COPYWRITING_RSA_PUBLIC_KEY == ""
    assert settings.GEO_GENERATE_COPYWRITING_TENANT_ID == "000000"
    assert settings.GEO_GENERATE_COPYWRITING_TIMEOUT_SECONDS == 30


def test_copywriting_positive_int_settings_reject_non_positive(tmp_path):
    with pytest.raises(
        ValidationError, match="GEO_GENERATE_COPYWRITING_TIMEOUT_SECONDS"
    ):
        make_settings(
            REPORT_STORAGE_DIR=str(tmp_path),
            GEO_GENERATE_COPYWRITING_TIMEOUT_SECONDS=0,
        )


def test_skeleton_combo_lease_must_exceed_actor_time_limit(tmp_path):
    with pytest.raises(
        ValidationError, match="GEO_GENERATE_SKELETON_COMBO_LEASE_SECONDS"
    ):
        make_settings(
            REPORT_STORAGE_DIR=str(tmp_path),
            GEO_GENERATE_SKELETON_COMBO_ACTOR_TIME_LIMIT_SECONDS=1800,
            GEO_GENERATE_SKELETON_COMBO_LEASE_SECONDS=1800,
        )


def test_removed_skeleton_settings_are_not_on_model():
    assert "GEO_GENERATE_SKELETON_AGENT_CONCURRENCY" not in Settings.model_fields
    assert "GEO_GENERATE_SKELETON_ACTOR_TIME_LIMIT_SECONDS" not in Settings.model_fields
    assert "GEO_GENERATE_SKELETON_TASK_WORKER_PROCESSES" not in Settings.model_fields
    assert "GEO_GENERATE_SKELETON_TASK_WORKER_THREADS" not in Settings.model_fields


def test_oss_settings_defaults_optional():
    settings = make_settings()
    assert settings.OSS_BASE_URL == ""
    assert settings.OSS_CLIENT_ID == ""
    assert settings.OSS_UPLOAD_PURPOSE_CODE == "geo-document"
    assert settings.OSS_TOKEN_SAFETY_WINDOW_SECONDS == 60
    assert settings.OSS_CONNECT_TIMEOUT_SECONDS == 5
    assert settings.OSS_READ_TIMEOUT_SECONDS == 30


def test_oss_prod_requires_credentials(tmp_path, monkeypatch):
    _apply_prod_baseline_env(monkeypatch)
    overrides = _prod_required_overrides()
    overrides.pop("OSS_BASE_URL")
    with pytest.raises(ValidationError, match="OSS_BASE_URL"):
        make_settings(REPORT_STORAGE_DIR=str(tmp_path), **overrides)


def test_oss_prod_requires_password(tmp_path, monkeypatch):
    _apply_prod_baseline_env(monkeypatch)
    overrides = _prod_required_overrides()
    overrides.pop("OSS_PASSWORD")
    with pytest.raises(ValidationError, match="OSS_PASSWORD"):
        make_settings(REPORT_STORAGE_DIR=str(tmp_path), **overrides)


def test_oss_prod_rejects_malformed_rsa_public_key(tmp_path, monkeypatch):
    _apply_prod_baseline_env(monkeypatch)
    overrides = _prod_required_overrides()
    overrides["OSS_RSA_PUBLIC_KEY"] = (
        "-----BEGIN PUBLIC KEY-----\nnot-a-real-key\n-----END PUBLIC KEY-----"
    )
    with pytest.raises(ValidationError, match="OSS_RSA_PUBLIC_KEY"):
        make_settings(REPORT_STORAGE_DIR=str(tmp_path), **overrides)


def test_oss_nonempty_rsa_public_key_must_be_parseable_outside_prod(tmp_path):
    with pytest.raises(ValidationError, match="OSS_RSA_PUBLIC_KEY"):
        make_settings(
            REPORT_STORAGE_DIR=str(tmp_path),
            OSS_RSA_PUBLIC_KEY="-----BEGIN PUBLIC KEY-----\nbad\n-----END PUBLIC KEY-----",
        )


def test_oss_prod_accepts_full_credentials(tmp_path, monkeypatch):
    _apply_prod_baseline_env(monkeypatch)
    settings = make_settings(REPORT_STORAGE_DIR=str(tmp_path), **_prod_required_overrides())
    assert settings.OSS_BASE_URL == "https://oss.example.test"
    assert settings.OSS_USERNAME == "prod-user"
    assert settings.OSS_PASSWORD.get_secret_value() == "prod-pass"


def test_runtime_summary_oss_block_desensitized():
    settings = make_settings(
        OSS_BASE_URL="https://oss.example.test",
        OSS_CLIENT_ID="cid",
        OSS_USERNAME="secret-user",
        OSS_PASSWORD="secret-pass",
        OSS_RSA_PUBLIC_KEY=_valid_oss_rsa_public_key(),
    )
    summary = settings.runtime_summary()
    oss = summary["report"]["oss"]
    assert oss["base_url"] == "https://oss.example.test"
    assert oss["purpose_code"] == "geo-document"
    assert oss["has_credentials"] is True
    rendered = repr(summary)
    assert "secret-pass" not in rendered and "secret-user" not in rendered


def test_runtime_summary_includes_molizhishu_runtime_flags(tmp_path):
    settings = make_settings(
        REPORT_STORAGE_DIR=str(tmp_path),
        MOLIZHISHU_ENABLED=True,
        MOLIZHISHU_API_TOKEN="molizhishu-token",
        MOLIZHISHU_PROVIDER_BATCH_ENABLED=False,
        MOLIZHISHU_CALLBACK_ENABLED=True,
        MOLIZHISHU_REGIONS_CACHE_SECONDS=600,
    )

    molizhishu_summary = settings.runtime_summary()["platforms"]["molizhishu"]

    assert molizhishu_summary["provider_batch_enabled"] is False
    assert molizhishu_summary["callback_enabled"] is True
    assert molizhishu_summary["regions_cache_seconds"] == 600
    assert "molizhishu-token" not in repr(molizhishu_summary)


def test_env_example_documents_prod_fail_fast_requirements():
    text = (Path(__file__).parents[2] / ".env.example").read_text(encoding="utf-8")

    assert "APP_ENV=prod" in text or "APP_ENV=dev" in text
    assert "生产环境" in text and "APP_ENV=prod" in text
    assert "DRAMATIQ_BROKER" in text and "redis" in text
    assert "AGENT_LLM_BASE_URL" in text
    assert "MOLIZHISHU_PROVIDER_BATCH_ENABLED" in text
    assert "ANALYTICS_CACHE_ENABLED=false" in text
    assert "ANALYTICS_CACHE_REDIS_HOST=<dedicated-cache-host>" in text
    assert "ANALYTICS_CACHE_REDIS_USERNAME=<from-nacos-or-secret-store>" in text
    assert "ANALYTICS_CACHE_REDIS_PASSWORD=<from-nacos-or-secret-store>" in text
    assert "ANALYTICS_CACHE_TTL_SECONDS=604800" in text
    assert "REDIS_URL=redis://" in text
    assert "DRAMATIQ_BROKER=redis" in text


def test_analytics_cache_ttl_accepts_env_string_604800(monkeypatch, tmp_path):
    """.env 写入的是字符串；必须先完成 str→int 再强制等于 604800。"""
    monkeypatch.setenv("ANALYTICS_CACHE_TTL_SECONDS", "604800")
    settings = Settings(
        _env_file=None,
        APP_ENV="test",
        DATABASE_URL="sqlite+pysqlite:///:memory:",
        REDIS_URL="redis://test-redis.invalid:6379/15",
        DRAMATIQ_BROKER="stub",
        NACOS_ENABLED=False,
        REPORT_STORAGE_DIR=str(tmp_path),
    )
    assert settings.ANALYTICS_CACHE_TTL_SECONDS == 604800


def test_analytics_cache_ttl_rejects_env_string_other_than_604800(monkeypatch, tmp_path):
    monkeypatch.setenv("ANALYTICS_CACHE_TTL_SECONDS", "3600")
    with pytest.raises(ValidationError, match="604800"):
        Settings(
            _env_file=None,
            APP_ENV="test",
            DATABASE_URL="sqlite+pysqlite:///:memory:",
            REDIS_URL="redis://test-redis.invalid:6379/15",
            DRAMATIQ_BROKER="stub",
            NACOS_ENABLED=False,
            REPORT_STORAGE_DIR=str(tmp_path),
        )


def test_database_and_redis_urls_are_required_without_env_file(monkeypatch, tmp_path):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("REDIS_URL", raising=False)

    with pytest.raises(ValidationError) as exc_info:
        Settings(
            _env_file=None,
            APP_ENV="test",
            DRAMATIQ_BROKER="stub",
            ID_SEGMENT_NAMESPACE=12,
            REPORT_STORAGE_DIR=str(tmp_path),
        )

    errors = {error["loc"][0] for error in exc_info.value.errors()}
    assert {"DATABASE_URL", "REDIS_URL"} <= errors


@pytest.mark.parametrize("namespace", [10, 12, 99])
def test_id_segment_namespace_accepts_registered_bounds(tmp_path, namespace):
    settings = make_settings(
        REPORT_STORAGE_DIR=str(tmp_path),
        ID_SEGMENT_NAMESPACE=namespace,
    )
    assert settings.ID_SEGMENT_NAMESPACE == namespace


@pytest.mark.parametrize("namespace", [9, 100, 0, -1])
def test_id_segment_namespace_rejects_out_of_range(tmp_path, namespace):
    with pytest.raises(ValidationError, match="ID_SEGMENT_NAMESPACE"):
        make_settings(
            REPORT_STORAGE_DIR=str(tmp_path),
            ID_SEGMENT_NAMESPACE=namespace,
        )


def test_id_segment_namespace_is_required(tmp_path, monkeypatch):
    monkeypatch.delenv("ID_SEGMENT_NAMESPACE", raising=False)
    with pytest.raises(ValidationError) as exc_info:
        Settings(
            _env_file=None,
            APP_ENV="test",
            DATABASE_URL="sqlite+pysqlite:///:memory:",
            REDIS_URL="redis://test-redis.invalid:6379/15",
            DRAMATIQ_BROKER="stub",
            REPORT_STORAGE_DIR=str(tmp_path),
        )
    errors = {error["loc"][0] for error in exc_info.value.errors()}
    assert "ID_SEGMENT_NAMESPACE" in errors


@pytest.mark.parametrize(
    ("field_name", "value"),
    [
        ("DATABASE_URL", "not-a-url"),
        ("REDIS_URL", "http://redis.example.test:6379/0"),
        ("REDIS_URL", "redisx://redis.example.test:6379/0"),
    ],
)
def test_invalid_connection_urls_are_rejected(tmp_path, field_name, value):
    with pytest.raises(ValidationError):
        make_settings(REPORT_STORAGE_DIR=str(tmp_path), **{field_name: value})


def test_ai_generation_max_attempts_must_be_positive(tmp_path):
    with pytest.raises(ValidationError, match="AI_GENERATION_MAX_ATTEMPTS"):
        make_settings(REPORT_STORAGE_DIR=str(tmp_path), AI_GENERATION_MAX_ATTEMPTS=0)


def test_nacos_can_be_disabled_without_server_addresses(tmp_path):
    settings = make_settings(
        REPORT_STORAGE_DIR=str(tmp_path),
        NACOS_ENABLED=False,
        NACOS_SERVER_ADDRESSES=None,
    )

    assert settings.NACOS_ENABLED is False
    assert settings.NACOS_SERVER_ADDRESSES is None


def test_global_debug_environment_variable_does_not_override_app_debug(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("DEBUG", "release")
    monkeypatch.setenv("APP_DEBUG", "false")

    settings = make_settings(REPORT_STORAGE_DIR=str(tmp_path))

    assert settings.DEBUG is False


def test_nacos_enabled_requires_valid_server_addresses(tmp_path):
    with pytest.raises(ValidationError):
        make_settings(
            REPORT_STORAGE_DIR=str(tmp_path),
            NACOS_ENABLED=True,
            NACOS_SERVER_ADDRESSES=None,
        )

    with pytest.raises(ValidationError):
        make_settings(
            REPORT_STORAGE_DIR=str(tmp_path),
            NACOS_ENABLED=True,
            NACOS_SERVER_ADDRESSES="http://nacos.example.test:8848",
        )

    settings = make_settings(
        REPORT_STORAGE_DIR=str(tmp_path),
        NACOS_ENABLED=True,
        NACOS_SERVER_ADDRESSES="nacos.example.test:8848,10.0.0.10:8848",
    )

    assert settings.NACOS_SERVER_ADDRESSES == "nacos.example.test:8848,10.0.0.10:8848"


@pytest.mark.parametrize(
    ("prefix", "model_field", "keys_field"),
    [
        ("DOUBAO", "DOUBAO_MODEL", "DOUBAO_API_KEYS"),
        ("QWEN", "QWEN_MODEL", "QWEN_API_KEYS"),
        ("DEEPSEEK", "DEEPSEEK_MODEL", "DEEPSEEK_API_KEYS"),
        ("KIMI", "KIMI_MODEL", "KIMI_API_KEYS"),
    ],
)
def test_enabled_platform_requires_model_and_api_keys(
    tmp_path, prefix, model_field, keys_field
):
    with pytest.raises(ValidationError, match=f"{prefix}_MODEL"):
        make_settings(
            REPORT_STORAGE_DIR=str(tmp_path),
            **{f"{prefix}_ENABLED": True, model_field: "", keys_field: "key-a"},
        )

    with pytest.raises(ValidationError, match=f"{prefix}_API_KEYS"):
        make_settings(
            REPORT_STORAGE_DIR=str(tmp_path),
            **{f"{prefix}_ENABLED": True, model_field: "model-a", keys_field: ""},
        )


def test_enabled_yuanbao_requires_credentials_and_model(tmp_path):
    with pytest.raises(ValidationError, match="YUANBAO_MODEL"):
        make_settings(
            REPORT_STORAGE_DIR=str(tmp_path),
            YUANBAO_ENABLED=True,
            YUANBAO_MODEL="",
            YUANBAO_CREDENTIALS_JSON=[
                {"secret_id": "sid", "secret_key": "skey"},
            ],
        )

    with pytest.raises(ValidationError, match="YUANBAO_CREDENTIALS_JSON"):
        make_settings(
            REPORT_STORAGE_DIR=str(tmp_path),
            YUANBAO_ENABLED=True,
            YUANBAO_MODEL="hunyuan-model",
            YUANBAO_CREDENTIALS_JSON=[],
        )


def test_enabled_aidso_requires_token(tmp_path):
    with pytest.raises(ValidationError, match="AIDSO_API_TOKEN"):
        make_settings(
            REPORT_STORAGE_DIR=str(tmp_path),
            AIDSO_ENABLED=True,
            AIDSO_API_TOKEN="",
        )


def test_enabled_molizhishu_requires_token(tmp_path):
    with pytest.raises(ValidationError, match="MOLIZHISHU_API_TOKEN"):
        make_settings(
            REPORT_STORAGE_DIR=str(tmp_path),
            MOLIZHISHU_ENABLED=True,
            MOLIZHISHU_API_TOKEN="",
        )


def test_molizhishu_disabled_without_token_starts_ok(tmp_path):
    settings = make_settings(
        REPORT_STORAGE_DIR=str(tmp_path),
        MOLIZHISHU_ENABLED=False,
        MOLIZHISHU_API_TOKEN="",
    )

    assert settings.MOLIZHISHU_ENABLED is False
    assert settings.MOLIZHISHU_API_TOKEN == ""


@pytest.mark.parametrize("screenshot_value", [-1, 3, 99])
def test_molizhishu_default_screenshot_rejects_invalid_values(
    tmp_path, screenshot_value
):
    with pytest.raises(ValidationError, match="MOLIZHISHU_DEFAULT_SCREENSHOT"):
        make_settings(
            REPORT_STORAGE_DIR=str(tmp_path),
            MOLIZHISHU_DEFAULT_SCREENSHOT=screenshot_value,
        )


def test_molizhishu_default_screenshot_accepts_zero_one_two(tmp_path):
    for value in (0, 1, 2):
        settings = make_settings(
            REPORT_STORAGE_DIR=str(tmp_path / str(value)),
            MOLIZHISHU_DEFAULT_SCREENSHOT=value,
        )
        assert settings.MOLIZHISHU_DEFAULT_SCREENSHOT == value


def test_api_keys_are_trimmed_deduped_and_empty_values_removed():
    assert _parse_comma_separated_keys(" key-a , key-b, key-a , , key-c ") == [
        "key-a",
        "key-b",
        "key-c",
    ]


def test_yuanbao_credentials_json_parses_and_validates(tmp_path):
    settings = make_settings(
        REPORT_STORAGE_DIR=str(tmp_path),
        YUANBAO_CREDENTIALS_JSON=json.dumps(
            [
                {"secret_id": " sid-1 ", "secret_key": " skey-1 "},
                {"secret_id": "sid-2", "secret_key": "skey-2"},
            ]
        ),
    )

    credentials = settings.parsed_yuanbao_credentials()
    assert credentials[0].secret_id == "sid-1"
    assert credentials[0].secret_key == "skey-1"

    with pytest.raises(ValidationError, match="YUANBAO_CREDENTIALS_JSON"):
        make_settings(
            REPORT_STORAGE_DIR=str(tmp_path),
            YUANBAO_ENABLED=True,
            YUANBAO_MODEL="hunyuan-model",
            YUANBAO_CREDENTIALS_JSON='[{"secret_id":"sid"}]',
        )


def test_yuanbao_default_base_url_matches_tc3_hunyuan_api(tmp_path):
    settings = make_settings(REPORT_STORAGE_DIR=str(tmp_path))

    assert settings.YUANBAO_BASE_URL == "https://hunyuan.tencentcloudapi.com"


def test_report_storage_dir_must_be_creatable(tmp_path, monkeypatch):
    target = tmp_path / "reports"

    def fail_mkdir(self, *args, **kwargs):
        raise OSError(13, "Permission denied")

    monkeypatch.setattr(Path, "mkdir", fail_mkdir)

    with pytest.raises(ValidationError, match="REPORT_STORAGE_DIR is not creatable"):
        make_settings(REPORT_STORAGE_DIR=str(target))


def test_connection_summary_redacts_credentials_and_tokens(tmp_path):
    settings = make_settings(
        REPORT_STORAGE_DIR=str(tmp_path),
        DATABASE_URL=(
            "postgresql+psycopg2://db_user:db_password@db.example.test:5432/app"
        ),
        REDIS_URL="redis://:redis_password@redis.example.test:6379/0",
        NACOS_ENABLED=True,
        NACOS_SERVER_ADDRESSES="nacos.example.test:8848",
        NACOS_USERNAME="nacos_user",
        NACOS_PASSWORD="nacos_password",
        NACOS_ACCESS_TOKEN="nacos_token",
    )

    summary = settings.connection_targets_summary()
    rendered = repr(summary)

    assert "db.example.test:5432" in rendered
    assert "redis.example.test:6379" in rendered
    assert "nacos.example.test:8848" in rendered
    assert "db_user" not in rendered
    assert "db_password" not in rendered
    assert "redis_password" not in rendered
    assert "nacos_user" not in rendered
    assert "nacos_password" not in rendered
    assert "nacos_token" not in rendered


def test_runtime_summary_redacts_all_secrets(tmp_path):
    settings = make_settings(
        REPORT_STORAGE_DIR=str(tmp_path),
        DATABASE_URL=(
            "postgresql+psycopg2://db_user:db_password@db.example.test:5432/app"
        ),
        REDIS_URL="redis://:redis_password@redis.example.test:6379/0",
        DOUBAO_ENABLED=False,
        DOUBAO_API_KEYS="doubao-key-1,doubao-key-2",
        QWEN_ENABLED=False,
        QWEN_API_KEYS="qwen-key",
        DEEPSEEK_ENABLED=False,
        DEEPSEEK_API_KEYS="deepseek-key",
        KIMI_ENABLED=False,
        KIMI_API_KEYS="kimi-key",
        YUANBAO_ENABLED=False,
        YUANBAO_CREDENTIALS_JSON=[
            {"secret_id": "yuanbao-id", "secret_key": "yuanbao-secret"},
        ],
        AIDSO_ENABLED=True,
        AIDSO_API_TOKEN="aidso-secret-token",
        MOLIZHISHU_ENABLED=True,
        MOLIZHISHU_API_TOKEN="molizhishu-secret-token",
        MOLIZHISHU_CALLBACK_ENABLED=True,
        MOLIZHISHU_CALLBACK_TOKEN="molizhishu-callback-secret",
        AGENT_LLM_API_KEY="agent-secret-key",
    )

    rendered = repr(settings.runtime_summary())

    assert "doubao-key" not in rendered
    assert "qwen-key" not in rendered
    assert "deepseek-key" not in rendered
    assert "kimi-key" not in rendered
    assert "yuanbao-id" not in rendered
    assert "yuanbao-secret" not in rendered
    assert "aidso-secret-token" not in rendered
    assert "molizhishu-secret-token" not in rendered
    assert "molizhishu-callback-secret" not in rendered
    assert "agent-secret-key" not in rendered
    assert settings.runtime_summary()["platforms"]["doubao"]["api_key_count"] == 0
    assert settings.runtime_summary()["platforms"]["qwen"]["api_key_count"] == 0
    assert settings.runtime_summary()["platforms"]["yuanbao"]["credential_count"] == 0
    assert settings.runtime_summary()["platforms"]["aidso"]["enabled"] is True
    assert settings.runtime_summary()["platforms"]["aidso"]["has_token"] is True
    molizhishu_summary = settings.runtime_summary()["platforms"]["molizhishu"]
    assert molizhishu_summary == {
        "enabled": True,
        "base_url": settings.MOLIZHISHU_BASE_URL,
        "has_token": True,
        "provider_batch_enabled": settings.MOLIZHISHU_PROVIDER_BATCH_ENABLED,
        "callback_enabled": settings.MOLIZHISHU_CALLBACK_ENABLED,
        "regions_cache_seconds": settings.MOLIZHISHU_REGIONS_CACHE_SECONDS,
    }
    assert "molizhishu-secret-token" not in repr(molizhishu_summary)
    assert "molizhishu-callback-secret" not in rendered
    assert settings.runtime_summary()["collection"]["aidso_max_polls"] == 120
    assert settings.runtime_summary()["collection"]["molizhishu_max_polls"] == 360
    assert settings.runtime_summary()["collection"]["molizhishu_poll_delay_seconds"] == 8
    assert settings.runtime_summary()["agent_llm"]["has_api_key"] is True


def test_agent_llm_provider_accepts_supported_values():
    openai_settings = make_settings(AGENT_LLM_PROVIDER="openai_compatible")
    dashscope_settings = make_settings(AGENT_LLM_PROVIDER="dashscope")

    assert openai_settings.AGENT_LLM_PROVIDER == "openai_compatible"
    assert dashscope_settings.AGENT_LLM_PROVIDER == "dashscope"


def test_agent_llm_provider_rejects_unknown_value():
    with pytest.raises(ValidationError):
        make_settings(AGENT_LLM_PROVIDER="unknown")


@pytest.mark.parametrize(
    ("field_name", "value"),
    [
        ("AGENT_LLM_RETRY_BASE_SECONDS", 0),
        ("AGENT_LLM_RETRY_MAX_DELAY_SECONDS", -0.1),
        ("AGENT_LLM_RETRY_JITTER_SECONDS", -0.1),
    ],
)
def test_agent_llm_retry_delay_settings_validate_bounds(tmp_path, field_name, value):
    with pytest.raises(ValidationError, match=field_name):
        make_settings(REPORT_STORAGE_DIR=str(tmp_path), **{field_name: value})


def test_agent_llm_retry_settings_defaults_and_runtime_summary(tmp_path):
    settings = make_settings(
        REPORT_STORAGE_DIR=str(tmp_path),
        AGENT_LLM_API_KEY="sk-agent-summary-secret",
        AGENT_LLM_RETRY_JITTER_SECONDS=0,
    )

    assert settings.AGENT_LLM_MAX_ATTEMPTS == 3
    assert settings.AGENT_LLM_RETRY_BASE_SECONDS == pytest.approx(0.5)
    assert settings.AGENT_LLM_RETRY_MAX_DELAY_SECONDS == pytest.approx(2.0)
    assert settings.AGENT_LLM_RETRY_JITTER_SECONDS == pytest.approx(0)
    summary = settings.runtime_summary()["agent_llm"]
    assert summary["max_attempts"] == 3
    assert summary["retry_base_seconds"] == pytest.approx(0.5)
    assert summary["retry_max_delay_seconds"] == pytest.approx(2.0)
    assert summary["retry_jitter_seconds"] == pytest.approx(0)
    assert "sk-agent-summary-secret" not in str(summary)


def test_domain_classifier_json_mode_switch_defaults_off_and_summary(tmp_path):
    settings = make_settings(
        REPORT_STORAGE_DIR=str(tmp_path),
        AGENT_LLM_API_KEY="sk-agent-summary-secret",
    )
    assert settings.AGENT_LLM_DOMAIN_CLASSIFIER_JSON_MODE_ENABLED is False
    assert (
        settings.runtime_summary()["agent_llm"][
            "domain_classifier_json_mode_enabled"
        ]
        is False
    )

    enabled = make_settings(
        REPORT_STORAGE_DIR=str(tmp_path),
        AGENT_LLM_DOMAIN_CLASSIFIER_JSON_MODE_ENABLED=True,
    )
    assert enabled.AGENT_LLM_DOMAIN_CLASSIFIER_JSON_MODE_ENABLED is True
    assert (
        enabled.runtime_summary()["agent_llm"][
            "domain_classifier_json_mode_enabled"
        ]
        is True
    )


def test_app_timezone_defaults_to_asia_shanghai(tmp_path):
    settings = make_settings(REPORT_STORAGE_DIR=str(tmp_path))

    assert settings.APP_TIMEZONE == "UTC"


def test_app_timezone_rejects_invalid_value(tmp_path):
    with pytest.raises(ValidationError, match="timezone is invalid"):
        make_settings(REPORT_STORAGE_DIR=str(tmp_path), APP_TIMEZONE="Invalid/Zone")


def test_app_timezone_rejects_non_utc_value(tmp_path):
    with pytest.raises(ValidationError, match="APP_TIMEZONE must be 'UTC'"):
        make_settings(
            REPORT_STORAGE_DIR=str(tmp_path), APP_TIMEZONE="Asia/Shanghai"
        )


def test_configure_process_timezone_sets_env_and_returns_zoneinfo():
    from app.core.timezone import configure_process_timezone

    tz = configure_process_timezone("Asia/Shanghai")

    assert tz.key == "Asia/Shanghai"
    assert os.environ["TZ"] == "Asia/Shanghai"


def test_env_example_uses_placeholders_without_real_connection_values():
    text = (Path(__file__).parents[2] / ".env.example").read_text(encoding="utf-8")

    assert "<server-host>" in text
    assert "<user>" in text
    assert "<password>" in text
    assert "121.40.156.97" not in text
    assert "admin123" not in text
    assert "ark-" not in text
    assert "sk-" not in text
    assert "AGENT_LLM_PROVIDER=openai_compatible" in text
    assert "AGENT_LLM_DOMAIN_CLASSIFIER_JSON_MODE_ENABLED=false" in text
    assert "APP_TIMEZONE=UTC" in text
    assert "MOLIZHISHU_ENABLED=false" in text
    assert "MOLIZHISHU_BASE_URL=" in text
    assert "MOLIZHISHU_API_TOKEN=" in text
    assert "COLLECTION_MOLIZHISHU_MAX_POLLS=360" in text
    assert "COLLECTION_MOLIZHISHU_POLL_DELAY_SECONDS=8" in text
    assert "MOLIZHISHU_PROVIDER_BATCH_ENABLED=true" in text
    assert "MOLIZHISHU_PROVIDER_BATCH_MAX_SUBTASKS=100" in text
    assert "MOLIZHISHU_DEFAULT_SCREENSHOT=0" in text
    assert "MOLIZHISHU_CALLBACK_ENABLED=false" in text
    assert "MOLIZHISHU_CALLBACK_TOKEN=" in text
    assert "MOLIZHISHU_REQUEST_TIMEOUT_SECONDS=30" in text
    assert "MOLIZHISHU_REGIONS_URL=" in text
    assert "MOLIZHISHU_REGIONS_CACHE_SECONDS=300" in text
    assert "COLLECTION_AIDSO_MAX_POLLS=120" in text


def test_env_example_is_utf8_without_bom():
    content = (Path(__file__).parents[2] / ".env.example").read_bytes()

    assert not content.startswith(b"\xef\xbb\xbf")


def test_env_example_keys_match_settings_deployment_whitelist():
    text = (Path(__file__).parents[2] / ".env.example").read_text(encoding="utf-8")
    parsed_keys = _parse_env_example_keys(text)
    expected_keys = _expected_env_example_keys()

    assert parsed_keys == expected_keys, (
        "missing="
        f"{sorted(expected_keys - parsed_keys)!r}, "
        f"extra={sorted(parsed_keys - expected_keys)!r}"
    )


def test_env_example_keys_map_to_settings_fields():
    text = (Path(__file__).parents[2] / ".env.example").read_text(encoding="utf-8")
    parsed_keys = _parse_env_example_keys(text)
    settings_keys = _settings_env_var_names()

    unknown_keys = parsed_keys - settings_keys - _DEPLOYMENT_ONLY_ENV_EXAMPLE_KEYS
    assert not unknown_keys, f"unknown .env.example keys: {sorted(unknown_keys)!r}"


# ---------------------------------------------------------------------------
# 排名竞争力衰减因子 RANK_COMPETITIVENESS_DECAY_FACTOR：
# 指数排名价值 u(r)=p**(r-1) 的 p，复用现有 Nacos>进程环境变量>.env>默认 配置链路。
# ---------------------------------------------------------------------------


def test_rank_decay_factor_defaults_to_point_65(tmp_path, monkeypatch):
    monkeypatch.delenv("RANK_COMPETITIVENESS_DECAY_FACTOR", raising=False)
    settings = make_settings(REPORT_STORAGE_DIR=str(tmp_path))

    assert settings.RANK_COMPETITIVENESS_DECAY_FACTOR == Decimal("0.65")


def test_rank_decay_factor_process_env_overrides_default(tmp_path, monkeypatch):
    monkeypatch.setenv("RANK_COMPETITIVENESS_DECAY_FACTOR", "0.70")
    settings = make_settings(REPORT_STORAGE_DIR=str(tmp_path))

    assert settings.RANK_COMPETITIVENESS_DECAY_FACTOR == Decimal("0.70")


def test_rank_decay_factor_env_string_parsed_as_decimal(tmp_path, monkeypatch):
    monkeypatch.setenv("RANK_COMPETITIVENESS_DECAY_FACTOR", "0.70")
    settings = make_settings(REPORT_STORAGE_DIR=str(tmp_path))

    assert isinstance(settings.RANK_COMPETITIVENESS_DECAY_FACTOR, Decimal)
    assert settings.RANK_COMPETITIVENESS_DECAY_FACTOR == Decimal("0.70")


@pytest.mark.parametrize(
    "value",
    ["0.5", "1", "0", "1.5", "0.499", "-0.1", "not-a-number", ""],
)
def test_rank_decay_factor_rejects_out_of_range_or_invalid(value, tmp_path):
    with pytest.raises(ValidationError):
        make_settings(
            REPORT_STORAGE_DIR=str(tmp_path),
            RANK_COMPETITIVENESS_DECAY_FACTOR=value,
        )


def test_rank_decay_factor_nacos_overrides_process_env(monkeypatch, tmp_path):
    """Nacos 下发值覆盖进程环境变量；测试用注入 provider，不连接真实 Nacos。"""
    import app.core.config as config_module

    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("DATABASE_URL", "sqlite+pysqlite:///:memory:")
    monkeypatch.setenv("REDIS_URL", "redis://test-redis.invalid:6379/15")
    monkeypatch.setenv("DRAMATIQ_BROKER", "stub")
    monkeypatch.setenv("REPORT_STORAGE_DIR", str(tmp_path))
    monkeypatch.setenv("RANK_COMPETITIVENESS_DECAY_FACTOR", "0.80")
    monkeypatch.setattr(
        config_module,
        "_nacos_config_provider",
        lambda: {"RANK_COMPETITIVENESS_DECAY_FACTOR": "0.70"},
    )

    config_module.get_settings.cache_clear()
    previous = os.environ.get("RANK_COMPETITIVENESS_DECAY_FACTOR")
    try:
        settings = config_module.get_settings()
        assert settings.RANK_COMPETITIVENESS_DECAY_FACTOR == Decimal("0.70")
    finally:
        config_module.get_settings.cache_clear()
        if previous is None:
            os.environ.pop("RANK_COMPETITIVENESS_DECAY_FACTOR", None)
        else:
            os.environ["RANK_COMPETITIVENESS_DECAY_FACTOR"] = previous


def test_runtime_summary_exposes_rank_decay_factor_as_string(tmp_path):
    settings = make_settings(
        REPORT_STORAGE_DIR=str(tmp_path),
        RANK_COMPETITIVENESS_DECAY_FACTOR=Decimal("0.65"),
    )

    analysis = settings.runtime_summary()["analysis"]
    assert analysis["rank_competitiveness_decay_factor"] == "0.65"
    assert isinstance(analysis["rank_competitiveness_decay_factor"], str)


# ---------------------------------------------------------------------------
# 生成文章工作台 agentic RAG：agent 循环预算与 Actor 墙钟兜底（职责不混用）
# ---------------------------------------------------------------------------


def test_article_generation_agent_settings_defaults(tmp_path):
    settings = make_settings(REPORT_STORAGE_DIR=str(tmp_path))

    assert settings.GEO_GENERATE_ARTICLE_AGENT_MAX_STEPS == 25
    assert settings.GEO_GENERATE_ARTICLE_ACTOR_TIME_LIMIT_SECONDS == 1800


def test_article_generation_agent_trace_settings_defaults(tmp_path):
    settings = make_settings(
        REPORT_STORAGE_DIR=str(tmp_path),
        GEO_GENERATE_AGENT_TRACE_DIR=str(tmp_path / "trace"),
    )
    assert settings.GEO_GENERATE_AGENT_TRACE_ENABLED is True
    assert settings.GEO_GENERATE_AGENT_TRACE_DIR == str(tmp_path / "trace")


def test_article_generation_agent_trace_dir_created_and_tolerates_blocked(tmp_path):
    created = tmp_path / "trace_created"
    settings = make_settings(
        REPORT_STORAGE_DIR=str(tmp_path),
        GEO_GENERATE_AGENT_TRACE_DIR=str(created),
    )
    assert created.is_dir()
    # 轨迹目录是辅助诊断日志：不可创建仅告警，不阻止服务启动（与 REPORT_STORAGE_DIR 的 fail-fast 不同）
    blocked = tmp_path / "blocked"
    blocked.write_text("x", encoding="utf-8")
    settings = make_settings(
        REPORT_STORAGE_DIR=str(tmp_path),
        GEO_GENERATE_AGENT_TRACE_DIR=str(blocked / "sub"),
    )
    assert settings.GEO_GENERATE_AGENT_TRACE_DIR == str(blocked / "sub")


@pytest.mark.parametrize(
    "field_name",
    [
        "GEO_GENERATE_ARTICLE_AGENT_MAX_STEPS",
        "GEO_GENERATE_ARTICLE_ACTOR_TIME_LIMIT_SECONDS",
    ],
)
@pytest.mark.parametrize("invalid", [0, -1])
def test_article_generation_agent_settings_reject_non_positive(
    field_name, invalid, tmp_path
):
    with pytest.raises(ValidationError):
        make_settings(REPORT_STORAGE_DIR=str(tmp_path), **{field_name: invalid})


def test_analysis_stale_seconds_covers_analyze_run_actor_time_limit(tmp_path):
    """死锁回归：stale 阈值必须 >= analyze_run actor 的 time_limit。

    stale 阈值低于 actor time_limit 时，仍在正常运行（未超时被杀）的分析会被
    误判 stale 重复入队；同一 Run 并发分析在引用回写阶段会因分批 UPDATE 锁序
    不同触发 PostgreSQL 死锁（见
    docs/change-notes/analysis-stage-citation-backfill-deadlock.md）。
    """
    from app.worker.actors.analysis import analyze_run

    settings = make_settings(REPORT_STORAGE_DIR=str(tmp_path))
    assert (
        settings.ANALYSIS_STALE_SECONDS * 1000
        >= analyze_run.options["time_limit"]
    )


# ---------- 报告 LLM 信源优化配置（REPORT_SOURCE_OPTIMIZATION_LLM_*） ----------


def test_report_source_optimization_llm_defaults(tmp_path):
    settings = make_settings(REPORT_STORAGE_DIR=str(tmp_path))
    assert settings.REPORT_SOURCE_OPTIMIZATION_LLM_ENABLED is True
    assert settings.REPORT_SOURCE_OPTIMIZATION_LLM_TIMEOUT_SECONDS > 0
    assert settings.REPORT_SOURCE_OPTIMIZATION_LLM_MAX_ATTEMPTS >= 1


@pytest.mark.parametrize(
    "overrides",
    [
        {"REPORT_SOURCE_OPTIMIZATION_LLM_TIMEOUT_SECONDS": 0},
        {"REPORT_SOURCE_OPTIMIZATION_LLM_TIMEOUT_SECONDS": -1},
        {"REPORT_SOURCE_OPTIMIZATION_LLM_MAX_ATTEMPTS": 0},
        {"REPORT_SOURCE_OPTIMIZATION_LLM_MAX_ATTEMPTS": 6},
    ],
)
def test_report_source_optimization_llm_rejects_invalid_values(tmp_path, overrides):
    with pytest.raises(ValidationError):
        make_settings(REPORT_STORAGE_DIR=str(tmp_path), **overrides)


def test_runtime_summary_report_llm_block_desensitized():
    settings = make_settings()
    report_llm = settings.runtime_summary()["report"]["source_optimization_llm"]
    assert report_llm["enabled"] is True
    assert report_llm["timeout_seconds"] > 0
    assert report_llm["max_attempts"] >= 1
    assert "api_key" not in repr(report_llm)


# ---------------------------------------------------------------------------
# 调度执行租约与执行日志保留（Task 5）：
# SCHEDULE_EXECUTION_LEASE_SECONDS 10～600 默认 60；
# SCHEDULE_EXECUTION_LOG_RETENTION_DAYS 必须大于 0 默认 90；
# SCHEDULE_EXECUTION_LOG_PURGE_BATCH_SIZE 1～10000 默认 1000。
# runtime_summary()["scheduler"] 只输出数值，不输出 payload 或执行日志正文。
# ---------------------------------------------------------------------------


def test_schedule_execution_settings_defaults(tmp_path):
    settings = make_settings(REPORT_STORAGE_DIR=str(tmp_path))

    assert settings.SCHEDULE_EXECUTION_LEASE_SECONDS == 60
    assert settings.SCHEDULE_EXECUTION_LOG_RETENTION_DAYS == 90
    assert settings.SCHEDULE_EXECUTION_LOG_PURGE_BATCH_SIZE == 1000


def test_schedule_execution_lease_seconds_bounds(tmp_path):
    make_settings(REPORT_STORAGE_DIR=str(tmp_path), SCHEDULE_EXECUTION_LEASE_SECONDS=10)
    make_settings(REPORT_STORAGE_DIR=str(tmp_path), SCHEDULE_EXECUTION_LEASE_SECONDS=600)
    with pytest.raises(ValidationError):
        make_settings(REPORT_STORAGE_DIR=str(tmp_path), SCHEDULE_EXECUTION_LEASE_SECONDS=9)
    with pytest.raises(ValidationError):
        make_settings(REPORT_STORAGE_DIR=str(tmp_path), SCHEDULE_EXECUTION_LEASE_SECONDS=601)


def test_schedule_execution_log_retention_days_must_be_positive(tmp_path):
    make_settings(REPORT_STORAGE_DIR=str(tmp_path), SCHEDULE_EXECUTION_LOG_RETENTION_DAYS=1)
    with pytest.raises(ValidationError):
        make_settings(REPORT_STORAGE_DIR=str(tmp_path), SCHEDULE_EXECUTION_LOG_RETENTION_DAYS=0)


def test_schedule_execution_log_purge_batch_size_bounds(tmp_path):
    make_settings(REPORT_STORAGE_DIR=str(tmp_path), SCHEDULE_EXECUTION_LOG_PURGE_BATCH_SIZE=1)
    make_settings(REPORT_STORAGE_DIR=str(tmp_path), SCHEDULE_EXECUTION_LOG_PURGE_BATCH_SIZE=10000)
    with pytest.raises(ValidationError):
        make_settings(REPORT_STORAGE_DIR=str(tmp_path), SCHEDULE_EXECUTION_LOG_PURGE_BATCH_SIZE=0)
    with pytest.raises(ValidationError):
        make_settings(REPORT_STORAGE_DIR=str(tmp_path), SCHEDULE_EXECUTION_LOG_PURGE_BATCH_SIZE=10001)


def test_runtime_summary_scheduler_block_is_numeric_only(tmp_path):
    settings = make_settings(REPORT_STORAGE_DIR=str(tmp_path))

    scheduler_summary = settings.runtime_summary()["scheduler"]
    assert scheduler_summary == {
        "enabled": settings.SCHEDULER_ENABLED,
        "timezone": settings.SCHEDULER_TIMEZONE,
        "poll_seconds": settings.SCHEDULER_POLL_SECONDS,
        "execution_lease_seconds": 60,
        "execution_log_retention_days": 90,
        "execution_log_purge_batch_size": 1000,
    }
    assert all(
        not isinstance(value, dict) for value in scheduler_summary.values()
    )
