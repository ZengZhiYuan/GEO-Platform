"""Task 7: analytics cache Redis client, key/revision, size limit, fault fallback, cache-aside."""

from __future__ import annotations

import inspect
import json
import logging
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from pydantic import SecretStr, ValidationError

from app.geo_monitoring.models import Brand, MonitorProject, MonitorRun, PromptSet
from app.geo_monitoring.services.analysis_scope import (
    AnalysisScope,
    resolve_metric_scope,
)
from app.geo_monitoring.services import analytics_cache as analytics_cache_module
from app.geo_monitoring.services.analytics_cache import (
    AnalyticsCache,
    build_analytics_cache_key,
    build_analytics_revision,
    cache_aside_get_or_build,
    canonical_window_days,
    is_canonical_endpoint_params,
    redacted_analytics_cache_target,
    standard_window_bounds,
)
from tests.test_config import make_settings


class FakeAnalyticsRedis:
    """In-memory Redis stand-in for analytics cache tests (no real Redis)."""

    def __init__(self, *, fail: bool = False) -> None:
        self._strings: dict[str, str] = {}
        self._expiry: dict[str, int] = {}
        self.fail = fail
        self.set_calls: list[dict[str, Any]] = []
        self.get_calls: list[str] = []
        self.closed = False

    def get(self, key: str) -> str | None:
        if self.fail:
            raise ConnectionError("redis unavailable")
        self.get_calls.append(key)
        return self._strings.get(key)

    def set(self, key: str, value: str, *, ex: int | None = None, nx: bool = False) -> bool:
        if self.fail:
            raise ConnectionError("redis unavailable")
        self.set_calls.append({"key": key, "value": value, "ex": ex, "nx": nx})
        if nx and key in self._strings:
            return False
        self._strings[key] = value
        if ex is not None:
            self._expiry[key] = ex
        return True

    def delete(self, key: str) -> int:
        if self.fail:
            raise ConnectionError("redis unavailable")
        if key in self._strings:
            del self._strings[key]
            self._expiry.pop(key, None)
            return 1
        return 0

    def ping(self) -> bool:
        if self.fail:
            raise ConnectionError("redis unavailable")
        return True

    def close(self) -> None:
        self.closed = True


def _enabled_cache_settings(**overrides) -> Any:
    values = {
        "ANALYTICS_CACHE_ENABLED": True,
        "ANALYTICS_CACHE_REDIS_HOST": "cache.example.test",
        "ANALYTICS_CACHE_REDIS_PORT": 6379,
        "ANALYTICS_CACHE_REDIS_DATABASE": 0,
        "ANALYTICS_CACHE_REDIS_USERNAME": "cache-user",
        "ANALYTICS_CACHE_REDIS_PASSWORD": "cache-secret",
        "ANALYTICS_CACHE_REDIS_TIMEOUT_MS": 10000,
        "ANALYTICS_CACHE_REDIS_SSL_ENABLED": False,
        "ANALYTICS_CACHE_TTL_SECONDS": 604800,
        "ANALYTICS_CACHE_LOCK_SECONDS": 300,
    }
    values.update(overrides)
    return make_settings(**values)


def _seed_project(db, *, name: str = "cache-project") -> tuple[MonitorProject, PromptSet]:
    project = MonitorProject(
        project_name=name,
        status="active",
        timezone="Asia/Shanghai",
        tenant_id=9,
    )
    db.add(project)
    db.flush()
    prompt_set = PromptSet(
        project_id=project.id,
        set_name="集",
        version_no="v1",
        status="active",
    )
    db.add(prompt_set)
    db.flush()
    return project, prompt_set


def _add_run(
    db,
    *,
    project: MonitorProject,
    prompt_set: PromptSet,
    completed_at: datetime,
    run_no: str = "R1",
) -> MonitorRun:
    run = MonitorRun(
        run_no=run_no,
        project_id=project.id,
        prompt_set_id=prompt_set.id,
        prompt_set_version="v1",
        collection_source="official",
        platform_codes=["qwen"],
        status="completed",
        collection_status="completed",
        analysis_status="completed",
        completed_at=completed_at,
        finished_at=completed_at,
        total_tasks=1,
        expected_query_count=1,
        succeeded_tasks=1,
        valid_answer_count=1,
    )
    db.add(run)
    db.flush()
    return run


def _add_brand(
    db,
    *,
    project: MonitorProject,
    name: str,
    brand_type: str = "target",
    status: str = "active",
) -> Brand:
    brand = Brand(
        project_id=project.id,
        brand_name=name,
        brand_type=brand_type,
        status=status,
    )
    db.add(brand)
    db.flush()
    return brand


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------


def test_analytics_cache_defaults_disabled_and_leaves_broker_redis_untouched(tmp_path):
    settings = make_settings(REPORT_STORAGE_DIR=str(tmp_path))

    assert settings.ANALYTICS_CACHE_ENABLED is False
    assert settings.ANALYTICS_CACHE_TTL_SECONDS == 604800
    assert settings.ANALYTICS_CACHE_MAX_VALUE_BYTES == 8 * 1024 * 1024
    assert settings.ANALYTICS_CACHE_KEY_VERSION == "v1"
    assert settings.REDIS_URL == "redis://test-redis.invalid:6379/15"
    assert settings.DRAMATIQ_BROKER == "stub"


def test_analytics_cache_enabled_requires_host_username_password(tmp_path):
    with pytest.raises(ValidationError, match="ANALYTICS_CACHE_REDIS_HOST"):
        make_settings(
            REPORT_STORAGE_DIR=str(tmp_path),
            ANALYTICS_CACHE_ENABLED=True,
            ANALYTICS_CACHE_REDIS_HOST=None,
            ANALYTICS_CACHE_REDIS_USERNAME="u",
            ANALYTICS_CACHE_REDIS_PASSWORD="p",
        )

    with pytest.raises(ValidationError, match="ANALYTICS_CACHE_REDIS_USERNAME"):
        make_settings(
            REPORT_STORAGE_DIR=str(tmp_path),
            ANALYTICS_CACHE_ENABLED=True,
            ANALYTICS_CACHE_REDIS_HOST="cache.example.test",
            ANALYTICS_CACHE_REDIS_USERNAME=None,
            ANALYTICS_CACHE_REDIS_PASSWORD="p",
        )

    with pytest.raises(ValidationError, match="ANALYTICS_CACHE_REDIS_PASSWORD"):
        make_settings(
            REPORT_STORAGE_DIR=str(tmp_path),
            ANALYTICS_CACHE_ENABLED=True,
            ANALYTICS_CACHE_REDIS_HOST="cache.example.test",
            ANALYTICS_CACHE_REDIS_USERNAME="u",
            ANALYTICS_CACHE_REDIS_PASSWORD=None,
        )


@pytest.mark.parametrize(
    ("field_name", "value"),
    [
        ("ANALYTICS_CACHE_REDIS_PORT", 0),
        ("ANALYTICS_CACHE_REDIS_PORT", 65536),
        ("ANALYTICS_CACHE_REDIS_DATABASE", -1),
        ("ANALYTICS_CACHE_REDIS_TIMEOUT_MS", 0),
        ("ANALYTICS_CACHE_REDIS_TIMEOUT_MS", -1),
        ("ANALYTICS_CACHE_TTL_SECONDS", 3600),
    ],
)
def test_analytics_cache_numeric_ranges_and_fixed_ttl(tmp_path, field_name, value):
    with pytest.raises(ValidationError):
        _enabled_cache_settings(
            REPORT_STORAGE_DIR=str(tmp_path),
            **{field_name: value},
        )


def test_prod_analytics_cache_rejects_empty_password_localhost_and_test_hosts(
    tmp_path, monkeypatch
):
    from tests.test_config import _apply_prod_baseline_env, _prod_required_overrides

    _apply_prod_baseline_env(monkeypatch)
    base = {
        **_prod_required_overrides(),
        "REPORT_STORAGE_DIR": str(tmp_path),
        "ANALYTICS_CACHE_ENABLED": True,
        "ANALYTICS_CACHE_REDIS_USERNAME": "u",
        "ANALYTICS_CACHE_REDIS_PASSWORD": "secret",
        "ANALYTICS_CACHE_REDIS_HOST": "cache.prod.example.com",
    }

    with pytest.raises(ValidationError, match="(?i)password"):
        make_settings(**{**base, "ANALYTICS_CACHE_REDIS_PASSWORD": ""})

    with pytest.raises(ValidationError, match="(?i)localhost|host"):
        make_settings(**{**base, "ANALYTICS_CACHE_REDIS_HOST": "localhost"})

    with pytest.raises(ValidationError, match="(?i)host"):
        make_settings(**{**base, "ANALYTICS_CACHE_REDIS_HOST": "cache.test"})


def test_analytics_cache_client_uses_dedicated_kwargs_not_redis_url(tmp_path, monkeypatch):
    settings = _enabled_cache_settings(
        REPORT_STORAGE_DIR=str(tmp_path),
        ANALYTICS_CACHE_REDIS_TIMEOUT_MS=10000,
        ANALYTICS_CACHE_REDIS_SSL_ENABLED=False,
    )
    captured: dict[str, Any] = {}

    class CapturingRedis:
        def __init__(self, **kwargs):
            captured.update(kwargs)

        @classmethod
        def from_url(cls, *args, **kwargs):
            raise AssertionError("must not use Redis.from_url for analytics cache")

    monkeypatch.setattr(analytics_cache_module, "Redis", CapturingRedis)

    cache = AnalyticsCache(settings=settings)
    _ = cache.client

    assert captured["host"] == "cache.example.test"
    assert captured["port"] == 6379
    assert captured["db"] == 0
    assert captured["username"] == "cache-user"
    assert captured["password"] == "cache-secret"
    assert captured["decode_responses"] is True
    assert captured["socket_connect_timeout"] == 10.0
    assert captured["socket_timeout"] == 10.0
    assert captured["ssl"] is False
    assert "cache-secret" not in repr(redacted_analytics_cache_target(settings))
    assert "cache-user" not in repr(redacted_analytics_cache_target(settings))


def test_set_json_signature_rejects_custom_ttl_parameter():
    signature = inspect.signature(AnalyticsCache.set_json)
    assert "ttl" not in signature.parameters
    assert "ex" not in signature.parameters


def test_set_json_always_uses_fixed_ttl_and_skips_oversized_payload(caplog):
    fake = FakeAnalyticsRedis()
    settings = _enabled_cache_settings()
    cache = AnalyticsCache(client=fake, settings=settings)

    assert cache.set_json("k1", {"ok": True}) is True
    assert fake.set_calls[0]["ex"] == 604800
    assert json.loads(fake._strings["k1"]) == {"ok": True}

    huge = {"blob": "x" * (settings.ANALYTICS_CACHE_MAX_VALUE_BYTES + 1)}
    with caplog.at_level(logging.WARNING):
        assert cache.set_json("k2", huge) is False
    assert "k2" not in fake._strings
    assert "cache-secret" not in caplog.text
    assert "cache-user" not in caplog.text


def test_get_json_and_set_json_return_miss_on_redis_errors(caplog):
    fake = FakeAnalyticsRedis(fail=True)
    cache = AnalyticsCache(client=fake, settings=_enabled_cache_settings())

    with caplog.at_level(logging.WARNING):
        assert cache.get_json("missing") is None
        assert cache.set_json("k", {"a": 1}) is False
        assert cache.acquire_lock("lock", ttl=30) is False
    assert "cache-secret" not in caplog.text


def test_acquire_lock_uses_nx_and_caller_ttl():
    fake = FakeAnalyticsRedis()
    cache = AnalyticsCache(client=fake, settings=_enabled_cache_settings())

    assert cache.acquire_lock("lock-a", ttl=300) is True
    assert fake.set_calls[0] == {
        "key": "lock-a",
        "value": "1",
        "ex": 300,
        "nx": True,
    }
    assert cache.acquire_lock("lock-a", ttl=300) is False


# ---------------------------------------------------------------------------
# Key / revision / canonical window
# ---------------------------------------------------------------------------


def test_canonical_window_days_matches_7_and_30_only():
    now = datetime(2026, 7, 25, 15, 30, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
    start7, end7 = standard_window_bounds("Asia/Shanghai", 7, now=now)
    start30, end30 = standard_window_bounds("Asia/Shanghai", 30, now=now)

    scope7 = AnalysisScope(
        mode="daily_latest",
        project_id=1,
        tenant_id=1,
        anchor_run_id=1,
        run_ids=(1,),
        run_dates=(),
        requested_start_at=start7,
        requested_end_at=end7,
        answer_start_at=None,
        answer_end_at=None,
        timezone="Asia/Shanghai",
        prompt_set_version="v1",
        collection_source="official",
        selection_fingerprint="fp",
    )
    assert canonical_window_days(scope7, now=now) == 7

    scope30 = AnalysisScope(
        **{**scope7.__dict__, "requested_start_at": start30, "requested_end_at": end30}
    )
    assert canonical_window_days(scope30, now=now) == 30

    custom = AnalysisScope(
        **{
            **scope7.__dict__,
            "requested_start_at": start7 + timedelta(days=1),
            "requested_end_at": end7,
        }
    )
    assert canonical_window_days(custom, now=now) is None

    latest = AnalysisScope(
        **{
            **scope7.__dict__,
            "mode": "latest_run",
            "requested_start_at": None,
            "requested_end_at": None,
        }
    )
    assert canonical_window_days(latest, now=now) is None


def test_build_analytics_revision_changes_with_run_brand_project_and_decay(db, tmp_path):
    project, prompt_set = _seed_project(db)
    _add_run(
        db,
        project=project,
        prompt_set=prompt_set,
        completed_at=datetime(2026, 7, 20, 12, 0, 0),
    )
    brand = _add_brand(db, project=project, name="目标")
    _add_brand(db, project=project, name="竞品A", brand_type="competitor")

    now = datetime(2026, 7, 25, 12, 0, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
    start, end = standard_window_bounds("Asia/Shanghai", 7, now=now)
    scope = resolve_metric_scope(
        db,
        project.id,
        run_id=None,
        start_at=start,
        end_at=end,
    )

    settings_a = _enabled_cache_settings(
        REPORT_STORAGE_DIR=str(tmp_path),
        RANK_COMPETITIVENESS_DECAY_FACTOR=Decimal("0.65"),
        ANALYTICS_CACHE_KEY_VERSION="v1",
    )
    rev_a = build_analytics_revision(db, project, scope, settings=settings_a)

    project.updated_at = project.updated_at + timedelta(seconds=1)
    db.flush()
    rev_project = build_analytics_revision(db, project, scope, settings=settings_a)
    assert rev_project != rev_a

    brand.status = "disabled"
    db.flush()
    rev_brand = build_analytics_revision(db, project, scope, settings=settings_a)
    assert rev_brand != rev_project

    settings_decay = _enabled_cache_settings(
        REPORT_STORAGE_DIR=str(tmp_path),
        RANK_COMPETITIVENESS_DECAY_FACTOR=Decimal("0.70"),
        ANALYTICS_CACHE_KEY_VERSION="v1",
    )
    rev_decay = build_analytics_revision(db, project, scope, settings=settings_decay)
    assert rev_decay != rev_brand

    settings_ver = _enabled_cache_settings(
        REPORT_STORAGE_DIR=str(tmp_path),
        RANK_COMPETITIVENESS_DECAY_FACTOR=Decimal("0.70"),
        ANALYTICS_CACHE_KEY_VERSION="v2",
    )
    rev_ver = build_analytics_revision(db, project, scope, settings=settings_ver)
    assert rev_ver != rev_decay


def test_build_analytics_cache_key_format(db, tmp_path):
    project, prompt_set = _seed_project(db)
    _add_run(
        db,
        project=project,
        prompt_set=prompt_set,
        completed_at=datetime(2026, 7, 20, 12, 0, 0),
    )
    _add_brand(db, project=project, name="目标")

    now = datetime(2026, 7, 25, 12, 0, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
    start, end = standard_window_bounds("Asia/Shanghai", 7, now=now)
    scope = resolve_metric_scope(
        db, project.id, run_id=None, start_at=start, end_at=end
    )
    settings = _enabled_cache_settings(REPORT_STORAGE_DIR=str(tmp_path))
    revision = build_analytics_revision(db, project, scope, settings=settings)
    key = build_analytics_cache_key(
        project=project,
        window_days=7,
        revision=revision,
        endpoint="dashboard_overview",
        params={},
    )

    assert key.startswith(
        f"geo:analytics:v2:{project.tenant_id}:{project.id}:7:{revision}:dashboard_overview:"
    )
    # geo:analytics:v2:tenant:project:window:revision:endpoint:params_hash
    assert key.count(":") == 8


# ---------------------------------------------------------------------------
# Cache-aside
# ---------------------------------------------------------------------------


def test_cache_aside_bypasses_non_canonical_and_disabled_cache(db, tmp_path):
    project, prompt_set = _seed_project(db)
    _add_run(
        db,
        project=project,
        prompt_set=prompt_set,
        completed_at=datetime(2026, 7, 20, 12, 0, 0),
    )
    fake = FakeAnalyticsRedis()
    settings = make_settings(
        REPORT_STORAGE_DIR=str(tmp_path),
        ANALYTICS_CACHE_ENABLED=False,
    )
    cache = AnalyticsCache(client=fake, settings=settings)
    scope = resolve_metric_scope(
        db, project.id, run_id=None, start_at=None, end_at=None
    )
    builds: list[int] = []

    def builder() -> dict[str, Any]:
        builds.append(1)
        return {"source": "db"}

    result = cache_aside_get_or_build(
        db,
        project=project,
        scope=scope,
        endpoint="dashboard_overview",
        params={},
        builder=builder,
        cache=cache,
        settings=settings,
        now=datetime(2026, 7, 25, 12, 0, 0, tzinfo=ZoneInfo("Asia/Shanghai")),
    )
    assert result == {"source": "db"}
    assert builds == [1]
    assert fake.get_calls == []
    assert fake.set_calls == []


def test_cache_aside_hit_miss_and_redis_fault_fallback(db, tmp_path):
    project, prompt_set = _seed_project(db)
    _add_run(
        db,
        project=project,
        prompt_set=prompt_set,
        completed_at=datetime(2026, 7, 20, 12, 0, 0),
    )
    _add_brand(db, project=project, name="目标")

    now = datetime(2026, 7, 25, 12, 0, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
    start, end = standard_window_bounds("Asia/Shanghai", 7, now=now)
    scope = resolve_metric_scope(
        db, project.id, run_id=None, start_at=start, end_at=end
    )
    assert canonical_window_days(scope, now=now) == 7

    settings = _enabled_cache_settings(REPORT_STORAGE_DIR=str(tmp_path))
    fake = FakeAnalyticsRedis()
    cache = AnalyticsCache(client=fake, settings=settings)
    builds: list[str] = []

    def builder() -> dict[str, Any]:
        builds.append("db")
        return {"source": "db", "value": 1}

    miss = cache_aside_get_or_build(
        db,
        project=project,
        scope=scope,
        endpoint="dashboard_overview",
        params={"shape": "overview_preview_v2"},
        builder=builder,
        cache=cache,
        settings=settings,
        now=now,
    )
    assert miss == {"source": "db", "value": 1}
    assert builds == ["db"]
    assert len(fake.set_calls) == 1
    assert fake.set_calls[0]["ex"] == 604800

    hit = cache_aside_get_or_build(
        db,
        project=project,
        scope=scope,
        endpoint="dashboard_overview",
        params={"shape": "overview_preview_v2"},
        builder=builder,
        cache=cache,
        settings=settings,
        now=now,
    )
    assert hit == {"source": "db", "value": 1}
    assert builds == ["db"]

    fake.fail = True
    fallback = cache_aside_get_or_build(
        db,
        project=project,
        scope=scope,
        endpoint="dashboard_overview",
        params={"shape": "overview_preview_v2"},
        builder=builder,
        cache=cache,
        settings=settings,
        now=now,
    )
    assert fallback == {"source": "db", "value": 1}
    assert builds == ["db", "db"]


def test_password_not_in_secret_str_repr_and_target_summary(tmp_path):
    settings = _enabled_cache_settings(REPORT_STORAGE_DIR=str(tmp_path))
    assert isinstance(settings.ANALYTICS_CACHE_REDIS_PASSWORD, SecretStr)
    assert "cache-secret" not in repr(settings.ANALYTICS_CACHE_REDIS_PASSWORD)
    target = redacted_analytics_cache_target(settings)
    assert target == {
        "host": "cache.example.test",
        "port": 6379,
        "database": 0,
        "ssl": False,
    }
    assert "cache-user" not in repr(target)
    assert "cache-secret" not in repr(target)


def test_standard_window_bounds_use_project_local_calendar():
    now = datetime(2026, 7, 25, 10, 0, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
    start, end = standard_window_bounds("Asia/Shanghai", 7, now=now)
    # 返回项目本地 aware，供 resolve_metric_scope 直接使用（禁止预 to_store）。
    assert start == datetime(2026, 7, 19, 0, 0, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
    assert end == datetime(
        2026, 7, 25, 23, 59, 59, 999999, tzinfo=ZoneInfo("Asia/Shanghai")
    )


def test_standard_window_bounds_and_canonical_match_non_shanghai_timezone():
    """非 Shanghai 项目：标准窗口与 canonical 比较不得二次时区偏移。"""
    zone = ZoneInfo("America/New_York")
    now = datetime(2026, 7, 25, 15, 0, 0, tzinfo=zone)
    start, end = standard_window_bounds("America/New_York", 7, now=now)
    assert start.tzinfo == zone
    assert start == datetime(2026, 7, 19, 0, 0, 0, tzinfo=zone)
    assert end == datetime(2026, 7, 25, 23, 59, 59, 999999, tzinfo=zone)

    scope = AnalysisScope(
        mode="daily_latest",
        project_id=1,
        tenant_id=1,
        anchor_run_id=1,
        run_ids=(1,),
        run_dates=((1, date(2026, 7, 25)),),
        requested_start_at=start,
        requested_end_at=end,
        answer_start_at=None,
        answer_end_at=None,
        timezone="America/New_York",
        prompt_set_version="v1",
        collection_source="official",
        selection_fingerprint="x",
    )
    assert canonical_window_days(scope, now=now) == 7


def test_page_scope_builders_exist_for_warm_actor_import():
    """Task 8 warm actor must import shared sole-DB builders (not public APIs)."""
    from app.geo_monitoring.services import competitor_analysis as competitor_svc
    from app.geo_monitoring.services import conversations as conversations_svc
    from app.geo_monitoring.services import dashboard as dashboard_svc
    from app.geo_monitoring.services import provider_brand_analysis as provider_svc
    from app.geo_monitoring.services import source_analysis as source_svc

    for name, mod in (
        ("_build_dashboard_overview_from_scope", dashboard_svc),
        ("_build_competitor_analysis_from_scope", competitor_svc),
        ("_build_competitor_metric_from_scope", competitor_svc),
        ("_build_global_rank_from_scope", competitor_svc),
        ("_build_conversation_questions_from_scope", conversations_svc),
        ("_build_source_analysis_from_scope", source_svc),
        ("_build_provider_brand_rankings_from_scope", provider_svc),
    ):
        assert callable(getattr(mod, name)), name


def test_cache_aside_apis_call_scope_builders_not_public_wrappers():
    from app.geo_monitoring.api import competitor_analysis as competitor_api
    from app.geo_monitoring.api import conversations as conversations_api
    from app.geo_monitoring.api import provider_brand_analysis as provider_api
    from app.geo_monitoring.api import source_analysis as source_api

    cases = (
        (
            conversations_api.list_conversation_questions,
            "_build_conversation_questions_from_scope",
            "conversations_service.list_conversation_questions(",
        ),
        (
            source_api.get_source_analysis,
            "_build_source_analysis_from_scope",
            "source_analysis_service.get_source_analysis(",
        ),
        (
            provider_api.get_provider_brand_rankings,
            "_build_provider_brand_rankings_from_scope",
            "provider_brand_service.get_provider_brand_rankings(",
        ),
        (
            competitor_api.get_global_rank_competitiveness,
            "_build_global_rank_from_scope",
            "competitor_analysis_service.get_global_rank_competitiveness(",
        ),
    )
    for handler, builder_name, forbidden_public in cases:
        src = inspect.getsource(handler)
        assert builder_name in src
        assert "cache_aside_get_or_build" in src
        assert forbidden_public not in src

    # 公开竞品分析路由已替换为精简 /competitor-analysis：不再走 cache-aside，
    # 也不再委托旧 _build_competitor_analysis_from_scope，改用 _build_competitor_metric_from_scope。
    competitor_src = inspect.getsource(competitor_api.get_competitor_analysis)
    assert "_build_competitor_metric_from_scope" in competitor_src
    assert "cache_aside_get_or_build" not in competitor_src
    assert "_build_competitor_analysis_from_scope" not in competitor_src


def test_global_rank_prompt_filter_is_not_canonical_cache_params():
    """全品牌榜默认分页仍命中 canonical 7/30 天缓存；任何 prompt/平台筛选
    使参数偏离 canonical -> 绕过缓存（最高风险回归：默认路径不得带 platform_codes/
    prompt_ids 键，否则所有用户的标准缓存失效）。"""
    assert is_canonical_endpoint_params(
        "competitor_global_rank",
        {"page": 1, "page_size": 20},
    )
    assert not is_canonical_endpoint_params(
        "competitor_global_rank",
        {
            "page": 1,
            "page_size": 20,
            "platform_codes": [],
            "prompt_ids": [1, 2],
        },
    )

def test_dual_fingerprint_cache_key_changes_only_on_run_stage_transition(db, session_factory):
    """data_fingerprint + scope_meta_fingerprint both in key; observation text no-op."""
    from datetime import datetime
    from app.core.id_generator_runtime import next_segment_id, shutdown_id_generator
    from app.geo_monitoring.models import AIPlatform, Brand, MonitorProject, MonitorRun, Prompt, PromptSet
    from app.geo_monitoring.observation_models import (
        CURRENT_FACT_SCHEMA_VERSION,
        CURRENT_METRIC_VERSION,
        CURRENT_NORMALIZATION_VERSION,
        Observation,
    )
    from app.geo_monitoring.services.observation_scope import (
        ObservationScopeRequest,
        resolve_observation_scope,
    )
    from tests.geo_monitoring.observation_factories import ensure_fact_tables, init_segment_ids

    ensure_fact_tables(db)
    init_segment_ids(session_factory)
    project = MonitorProject(project_name="fp-cache", status="active", timezone="Asia/Shanghai")
    db.add(project)
    db.flush()
    prompt_set = PromptSet(project_id=project.id, set_name="s", version_no="v1", status="active", prompt_count=1)
    db.add(prompt_set)
    db.flush()
    prompt = Prompt(prompt_set_id=prompt_set.id, prompt_code="p1", prompt_text="q", contains_brand=False, enabled=True, sort_order=0)
    db.add(prompt)
    db.flush()
    platform = AIPlatform(platform_code="qwen", platform_name="通义", adapter_type="openai_compatible", enabled=True)
    db.add(platform)
    db.flush()
    eligible = MonitorRun(
        run_no="FP-1", project_id=project.id, prompt_set_id=prompt_set.id,
        prompt_set_version="v1", brand_scope_version="bs-v1", collection_source="official",
        normalization_version=CURRENT_NORMALIZATION_VERSION, metric_version=CURRENT_METRIC_VERSION,
        fact_schema_version=CURRENT_FACT_SCHEMA_VERSION, fact_integrity_status="passed",
        platform_codes=["qwen"], status="completed", collection_status="completed",
        analysis_status="completed", completed_at=datetime(2026, 7, 10, 10, 0, 0),
        finished_at=datetime(2026, 7, 10, 10, 0, 0), total_tasks=1, expected_query_count=1,
        succeeded_tasks=1, valid_answer_count=1,
    )
    running = MonitorRun(
        run_no="FP-R", project_id=project.id, prompt_set_id=prompt_set.id,
        prompt_set_version="v1", brand_scope_version="bs-v1", collection_source="official",
        normalization_version=CURRENT_NORMALIZATION_VERSION, metric_version=CURRENT_METRIC_VERSION,
        fact_schema_version=CURRENT_FACT_SCHEMA_VERSION, fact_integrity_status="pending",
        platform_codes=["qwen"], status="analyzing", collection_status="completed",
        analysis_status="running", completed_at=datetime(2026, 7, 10, 12, 0, 0),
        finished_at=None, total_tasks=1, expected_query_count=1, succeeded_tasks=1, valid_answer_count=1,
    )
    db.add_all([eligible, running])
    db.flush()
    obs = Observation(
        id=next_segment_id(), project_id=project.id, run_id=running.id, prompt_id=prompt.id,
        platform_code="qwen", status="success", is_valid=True, contains_brand=False,
        raw_text="v1", normalized_text="v1",
    )
    db.add(obs)
    db.commit()

    def key():
        scope = resolve_observation_scope(
            db,
            ObservationScopeRequest(
                project_id=project.id,
                start_at=datetime(2026, 7, 10, 0, 0, 0),
                end_at=datetime(2026, 7, 10, 23, 59, 59),
            ),
        )
        return build_analytics_cache_key(
            project=project, window_days=7, revision="x",
            endpoint="dashboard_overview", params={},
            data_fingerprint=scope.data_fingerprint,
            scope_meta_fingerprint=scope.scope_meta_fingerprint,
        )

    first = key()
    assert first.count(":") >= 8
    obs.raw_text = "mutated"
    obs.normalized_text = "mutated"
    db.commit()
    assert key() == first
    running.status = "completed"
    running.analysis_status = "completed"
    running.fact_integrity_status = "passed"
    running.finished_at = datetime(2026, 7, 10, 12, 30, 0)
    db.commit()
    assert key() != first
    shutdown_id_generator()


# ——— reset_client & Nacos reload hook ———


def test_reset_client_closes_old_and_rebuilds():
    """reset_client 关闭旧连接；下次 client 访问时用最新 settings 重建。"""
    fake1 = FakeAnalyticsRedis()
    settings = _enabled_cache_settings()
    cache = AnalyticsCache(client=fake1, settings=settings)
    cache._owns_client = True
    assert cache.client is fake1

    fake2 = FakeAnalyticsRedis()
    # 手动替换 _build_client 让它返回 fake2（模拟 settings 变更后重建）
    original_build = cache._build_client
    cache._build_client = lambda: fake2

    cache.reset_client()
    assert fake1.closed is True

    # 下次访问 client → 调用 _build_client → 返回 fake2
    assert cache.client is fake2
    # 恢复
    cache._build_client = original_build
    cache.close()


def test_reset_client_without_client_is_noop():
    """尚未构建 client 时 reset_client 不抛错。"""
    settings = _enabled_cache_settings()
    cache = AnalyticsCache(settings=settings)
    cache._owns_client = True
    # 不应抛错
    cache.reset_client()
    cache.close()


def test_reset_client_does_not_close_injected_client():
    """外部注入的 client（_owns_client=False）reset 时不 close。"""
    fake = FakeAnalyticsRedis()
    settings = _enabled_cache_settings()
    cache = AnalyticsCache(client=fake, settings=settings)
    assert cache._owns_client is False
    cache.reset_client()
    assert fake.closed is False  # 外部 client 不被关闭
    cache.close()


def test_reload_hook_resets_on_host_change(monkeypatch, tmp_path):
    """ANALYTICS_CACHE_REDIS_HOST 变更时 reload hook 触发 reset_client。"""
    import app.core.config as config

    monkeypatch.chdir(tmp_path)

    # 清理：移除已有的 analytics cache hook
    from app.geo_monitoring.services.analytics_cache import (
        _analytics_cache_fingerprint,
        _on_settings_reloaded,
    )
    original_hooks = list(config._settings_reload_hooks)
    for h in original_hooks:
        config._settings_reload_hooks.remove(h)

    try:
        fake = FakeAnalyticsRedis()
        settings = _enabled_cache_settings()
        cache = AnalyticsCache(client=fake, settings=settings)
        cache._owns_client = True
        assert cache.client is fake

        # 构造 new settings（host 变化）
        new_settings = _enabled_cache_settings(
            ANALYTICS_CACHE_REDIS_HOST="new-host.example.test"
        )
        _on_settings_reloaded(settings, new_settings)
        assert fake.closed is True
        cache.close()
    finally:
        config._settings_reload_hooks[:] = original_hooks
        config.get_settings.cache_clear()


def test_reload_hook_noop_without_host_change(monkeypatch, tmp_path):
    """host 未变时 reload hook 不触发 reset。"""
    import app.core.config as config

    monkeypatch.chdir(tmp_path)

    original_hooks = list(config._settings_reload_hooks)
    for h in original_hooks:
        config._settings_reload_hooks.remove(h)

    try:
        fake = FakeAnalyticsRedis()
        settings = _enabled_cache_settings()
        cache = AnalyticsCache(client=fake, settings=settings)
        cache._owns_client = True

        # 相同 settings → fingerprint 不变
        same_settings = _enabled_cache_settings()
        from app.geo_monitoring.services.analytics_cache import (
            _on_settings_reloaded,
        )
        _on_settings_reloaded(settings, same_settings)
        assert fake.closed is False
        cache.close()
    finally:
        config._settings_reload_hooks[:] = original_hooks
        config.get_settings.cache_clear()


def test_reload_hook_resets_on_enabled_to_disabled(monkeypatch, tmp_path):
    """ANALYTICS_CACHE_ENABLED 从 true→false 时 reload hook 关闭连接。"""
    import app.core.config as config

    monkeypatch.chdir(tmp_path)

    original_hooks = list(config._settings_reload_hooks)
    for h in original_hooks:
        config._settings_reload_hooks.remove(h)

    try:
        fake = FakeAnalyticsRedis()
        settings = _enabled_cache_settings()
        cache = AnalyticsCache(client=fake, settings=settings)
        cache._owns_client = True

        # disabled settings
        disabled = _enabled_cache_settings(
            ANALYTICS_CACHE_ENABLED=False,
            ANALYTICS_CACHE_REDIS_HOST="unused.example.test",
            ANALYTICS_CACHE_REDIS_USERNAME="unused",
            ANALYTICS_CACHE_REDIS_PASSWORD="unused",
        )
        from app.geo_monitoring.services.analytics_cache import (
            _on_settings_reloaded,
        )
        _on_settings_reloaded(settings, disabled)
        assert fake.closed is True
        cache.close()
    finally:
        config._settings_reload_hooks[:] = original_hooks
        config.get_settings.cache_clear()


def test_analytics_cache_fingerprint_disabled_is_none():
    """ANALYTICS_CACHE_ENABLED=False 时 fingerprint 返回 None。"""
    from app.geo_monitoring.services.analytics_cache import (
        _analytics_cache_fingerprint,
    )
    settings = _enabled_cache_settings(ANALYTICS_CACHE_ENABLED=False)
    assert _analytics_cache_fingerprint(settings) is None


def test_analytics_cache_fingerprint_includes_all_connection_params():
    """fingerprint 包含 host/port/db/user/pass/ssl 六个维度。"""
    from app.geo_monitoring.services.analytics_cache import (
        _analytics_cache_fingerprint,
    )
    s1 = _enabled_cache_settings()
    fp1 = _analytics_cache_fingerprint(s1)
    assert fp1 is not None
    assert len(fp1) == 6

    s2 = _enabled_cache_settings(ANALYTICS_CACHE_REDIS_PORT=6380)
    assert _analytics_cache_fingerprint(s2) != fp1

    s3 = _enabled_cache_settings(ANALYTICS_CACHE_REDIS_DATABASE=1)
    assert _analytics_cache_fingerprint(s3) != fp1

    s4 = _enabled_cache_settings(ANALYTICS_CACHE_REDIS_SSL_ENABLED=True)
    assert _analytics_cache_fingerprint(s4) != fp1
