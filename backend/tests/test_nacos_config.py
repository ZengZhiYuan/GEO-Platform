import logging
import os

import pytest

from app.core.nacos_config import (
    NacosReadinessProbe,
    _truthy,
    fetch_nacos_config,
    parse_properties_config,
    read_nacos_bootstrap_params,
)


def test_parse_empty_returns_empty():
    assert parse_properties_config("") == {}
    assert parse_properties_config(None) == {}


def test_parse_skips_comments_blanks_and_export_prefix():
    content = """
# a comment line

export APP_ENV = prod
   # indented comment
DATABASE_URL=postgres://x
"""
    result = parse_properties_config(content)
    assert result == {"APP_ENV": "prod", "DATABASE_URL": "postgres://x"}


def test_parse_strips_quotes_and_keeps_inline_hash():
    content = (
        'APP_NAME="my app"\n'
        "SLOGAN='hello # world'\n"
        "NOTE=keep # inline hash\n"
    )
    result = parse_properties_config(content)
    assert result["APP_NAME"] == "my app"
    assert result["SLOGAN"] == "hello # world"
    assert result["NOTE"] == "keep # inline hash"


def test_parse_duplicate_key_last_wins():
    assert parse_properties_config("K=1\nK=2\n") == {"K": "2"}


def test_parse_malformed_line_raises():
    with pytest.raises(ValueError, match="missing '='"):
        parse_properties_config("GOOD=1\nNOT_A_LINE\n")


def test_parse_strips_leading_bom():
    assert parse_properties_config("﻿APP_ENV=prod") == {"APP_ENV": "prod"}


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("true", True), ("True", True), ("1", True), ("yes", True), ("ON", True),
        ("false", False), ("0", False), ("", False), (None, False), ("maybe", False),
    ],
)
def test_truthy(value, expected):
    assert _truthy(value) is expected


def test_bootstrap_params_process_env_overrides_env_file(monkeypatch, tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "NACOS_ENABLED=true\n"
        "NACOS_SERVER_ADDRESSES=from-file:8848\n"
        "NACOS_NAMESPACE=ns-from-file\n"
        "NACOS_GROUP=GEO_GROUP\n"
        "NACOS_CONFIG_DATA_ID=geo\n"
        "NACOS_USERNAME=file-user\n"
        "NACOS_PASSWORD=file-pass\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("NACOS_ENABLED", "true")
    monkeypatch.setenv("NACOS_SERVER_ADDRESSES", "from-env:8848")
    monkeypatch.setenv("NACOS_PASSWORD", "env-pass")
    monkeypatch.delenv("NACOS_NAMESPACE", raising=False)

    params = read_nacos_bootstrap_params()
    assert params["NACOS_ENABLED"] == "true"
    assert params["NACOS_SERVER_ADDRESSES"] == "from-env:8848"  # 进程环境变量赢
    assert params["NACOS_PASSWORD"] == "env-pass"               # 进程环境变量赢
    assert params["NACOS_NAMESPACE"] == "ns-from-file"          # 文件兜底
    assert params["NACOS_GROUP"] == "GEO_GROUP"


class _FakeNacosClient:
    def __init__(self, content="APP_ENV=prod\nDATABASE_URL=sqlite+psycopg2://x", exc=None):
        self._content = content
        self._exc = exc
        self.get_config_calls = []

    def get_config(self, data_id, group, timeout=None, no_snapshot=None):
        self.get_config_calls.append((data_id, group, timeout, no_snapshot))
        if self._exc is not None:
            raise self._exc
        return self._content


def _factory_for(client):
    def factory(*, server_addresses, namespace, username, password):
        return client
    return factory


@pytest.fixture
def nacos_enabled(monkeypatch, tmp_path):
    # chdir 到空临时目录，隔离工作区/上级仓库 .env 对 bootstrap 读取的污染
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("NACOS_ENABLED", "true")
    monkeypatch.setenv("NACOS_SERVER_ADDRESSES", "nacos.example.test:8848")
    monkeypatch.setenv("NACOS_NAMESPACE", "ns-123")
    monkeypatch.setenv("NACOS_GROUP", "GEO_GROUP")
    monkeypatch.setenv("NACOS_CONFIG_DATA_ID", "GEO_platform_prod")
    monkeypatch.setenv("NACOS_USERNAME", "nacos")
    monkeypatch.setenv("NACOS_PASSWORD", "secret")


def test_fetch_disabled_returns_empty_and_no_client(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("NACOS_ENABLED", raising=False)
    calls = []

    def factory(**kwargs):
        calls.append(kwargs)
        raise AssertionError("should not create client when disabled")

    assert fetch_nacos_config(client_factory=factory) == {}
    assert calls == []


def test_fetch_success_parses_content(nacos_enabled):
    fake = _FakeNacosClient(content="APP_ENV=prod\nREPORT_RETENTION_DAYS=42\n")
    result = fetch_nacos_config(client_factory=_factory_for(fake))
    assert result == {"APP_ENV": "prod", "REPORT_RETENTION_DAYS": "42"}
    # no_snapshot=True：不把含密钥的配置落盘，且 Nacos 不可达时直接抛错（fail-fast）
    assert fake.get_config_calls == [("GEO_platform_prod", "GEO_GROUP", 10, True)]


def test_fetch_missing_data_id_raises(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("NACOS_ENABLED", "true")
    monkeypatch.setenv("NACOS_SERVER_ADDRESSES", "h:8848")
    monkeypatch.delenv("NACOS_CONFIG_DATA_ID", raising=False)
    with pytest.raises(ValueError, match="NACOS_CONFIG_DATA_ID"):
        fetch_nacos_config(client_factory=_factory_for(_FakeNacosClient()))


def test_fetch_connection_failure_wrapped(nacos_enabled):
    fake = _FakeNacosClient(exc=ConnectionError("boom"))
    with pytest.raises(RuntimeError, match="Failed to fetch Nacos config"):
        fetch_nacos_config(client_factory=_factory_for(fake))


def test_fetch_empty_content_raises(nacos_enabled):
    fake = _FakeNacosClient(content="   \n")
    with pytest.raises(RuntimeError, match="content is empty"):
        fetch_nacos_config(client_factory=_factory_for(fake))


def test_fetch_does_not_leak_sensitive_exception(nacos_enabled, caplog):
    # SDK/代理异常原文可能含 accessToken、内部地址等敏感上下文
    sensitive = "GET http://internal-host:8848/nacos/v1/cs/configs?accessToken=xyz-secret password=p@ss"
    fake = _FakeNacosClient(exc=RuntimeError(sensitive))
    with caplog.at_level(logging.WARNING, logger="app.core.nacos_config"):
        with pytest.raises(RuntimeError) as excinfo:
            fetch_nacos_config(client_factory=_factory_for(fake))

    msg = str(excinfo.value)
    assert "Failed to fetch Nacos config" in msg
    # 启动错误消息不含敏感原文
    assert "xyz-secret" not in msg
    assert "p@ss" not in msg
    assert "accessToken" not in msg
    assert "internal-host" not in msg
    # 不保留原始异常链（from None）
    assert excinfo.value.__cause__ is None
    # 受控日志同样不含敏感原文（仅记录异常类型）
    assert "xyz-secret" not in caplog.text
    assert "p@ss" not in caplog.text
    assert "accessToken" not in caplog.text


def test_get_settings_applies_nacos_values(monkeypatch):
    import app.core.config as config

    injected = {"REPORT_RETENTION_DAYS": "123"}
    monkeypatch.setattr(config, "_nacos_config_provider", lambda: injected)
    config.get_settings.cache_clear()
    original = os.environ.get("REPORT_RETENTION_DAYS")
    try:
        assert config.get_settings().REPORT_RETENTION_DAYS == 123
    finally:
        if original is None:
            os.environ.pop("REPORT_RETENTION_DAYS", None)
        else:
            os.environ["REPORT_RETENTION_DAYS"] = original
        config.get_settings.cache_clear()


def test_get_settings_nacos_overrides_process_env(monkeypatch):
    import app.core.config as config

    monkeypatch.setenv("REPORT_RETENTION_DAYS", "45")  # 进程环境变量
    monkeypatch.setattr(
        config, "_nacos_config_provider", lambda: {"REPORT_RETENTION_DAYS": "123"}
    )
    config.get_settings.cache_clear()
    try:
        assert config.get_settings().REPORT_RETENTION_DAYS == 123  # Nacos 赢
    finally:
        config.get_settings.cache_clear()
    # monkeypatch 自动还原 setenv（覆盖回原值/移除），无需手动清理


def test_get_settings_default_provider_is_fetch(monkeypatch):
    import app.core.config as config
    from app.core.nacos_config import fetch_nacos_config

    # import 期默认 provider 必须指向真实实现（先断言，再覆盖）
    assert config._nacos_config_provider is fetch_nacos_config


def test_get_settings_tolerates_empty_provider_result(monkeypatch):
    """provider 返回空字典（Nacos 禁用或无内容）时：get_settings 不抛错、不发生注入。"""
    import app.core.config as config

    monkeypatch.setattr(config, "_nacos_config_provider", lambda: {})
    config.get_settings.cache_clear()
    sentinel = "REPORT_RETENTION_DAYS"
    original = os.environ.get(sentinel)
    try:
        config.get_settings()  # 不抛错即视为通过
        # 空结果 → 未注入，该键与调用前一致
        assert os.environ.get(sentinel) == original
    finally:
        config.get_settings.cache_clear()


def test_readiness_probe_success(nacos_enabled):
    fake = _FakeNacosClient(content="APP_ENV=prod\n")
    probe = NacosReadinessProbe(timeout=3, client_factory=_factory_for(fake))
    assert probe.is_ready() is True
    assert fake.get_config_calls == [("GEO_platform_prod", "GEO_GROUP", 3, True)]


def test_readiness_probe_failure_raises(nacos_enabled):
    fake = _FakeNacosClient(exc=ConnectionError("down"))
    probe = NacosReadinessProbe(timeout=3, client_factory=_factory_for(fake))
    with pytest.raises(ConnectionError):
        probe.is_ready()


def test_readiness_probe_disabled_is_ready(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("NACOS_ENABLED", raising=False)
    probe = NacosReadinessProbe(
        timeout=3,
        client_factory=_factory_for(_FakeNacosClient(exc=AssertionError("no client"))),
    )
    assert probe.is_ready() is True


def test_readiness_probe_empty_content_raises(nacos_enabled):
    fake = _FakeNacosClient(content="   \n")
    probe = NacosReadinessProbe(timeout=3, client_factory=_factory_for(fake))
    with pytest.raises(RuntimeError, match="content is empty"):
        probe.is_ready()


def test_readiness_probe_none_content_raises(nacos_enabled):
    fake = _FakeNacosClient(content=None)
    probe = NacosReadinessProbe(timeout=3, client_factory=_factory_for(fake))
    with pytest.raises(RuntimeError, match="content is empty"):
        probe.is_ready()


def test_get_settings_does_not_inject_nacos_bootstrap_keys(monkeypatch):
    import app.core.config as config

    injected = {
        "NACOS_ENABLED": "false",
        "NACOS_SERVER_ADDRESSES": "evil:8848",
        "NACOS_NAMESPACE": "evil-ns",
        "REPORT_RETENTION_DAYS": "77",
    }
    monkeypatch.setattr(config, "_nacos_config_provider", lambda: injected)
    config.get_settings.cache_clear()
    try:
        config.get_settings()
        # bootstrap 键绝不被 Nacos 下发覆盖
        assert os.environ.get("NACOS_SERVER_ADDRESSES") != "evil:8848"
        assert os.environ.get("NACOS_NAMESPACE") != "evil-ns"
        # 非 bootstrap 键仍正常注入
        assert os.environ.get("REPORT_RETENTION_DAYS") == "77"
    finally:
        os.environ.pop("REPORT_RETENTION_DAYS", None)
        config.get_settings.cache_clear()


def test_bootstrap_params_local_dotenv_beats_parent(monkeypatch, tmp_path):
    # 工作目录 work：.env=work/.env，../.env=tmp_path/.env；本地 .env 应优先
    work = tmp_path / "work"
    work.mkdir()
    (work / ".env").write_text("NACOS_CONFIG_DATA_ID=from-local\n", encoding="utf-8")
    (tmp_path / ".env").write_text("NACOS_CONFIG_DATA_ID=from-parent\n", encoding="utf-8")
    monkeypatch.chdir(work)
    monkeypatch.delenv("NACOS_CONFIG_DATA_ID", raising=False)
    params = read_nacos_bootstrap_params()
    assert params["NACOS_CONFIG_DATA_ID"] == "from-local"


def test_ready_nacos_failure_response_is_redacted(client, monkeypatch):
    import app.main as main_module
    from types import SimpleNamespace

    monkeypatch.setattr(
        main_module,
        "settings",
        SimpleNamespace(
            APP_ENV="test",
            NACOS_ENABLED=True,
            NACOS_SERVER_ADDRESSES="nacos.test:8848",
            HTTP_REQUEST_LOG_ENABLED=False,
        ),
    )
    monkeypatch.setattr(
        main_module,
        "check_readiness",
        lambda: {"status": "ready", "database": {"ok": True}, "redis": {"ok": True}},
    )
    monkeypatch.setattr(
        main_module,
        "check_platform_runtime_diagnostics",
        lambda db: {"collection_ready": True},
    )

    class _BoomProbe:
        def is_ready(self):
            raise RuntimeError("password=supersecret token=xyz internal-host:8848")

    monkeypatch.setattr(main_module, "NacosReadinessProbe", _BoomProbe)

    resp = client.get("/api/geo-monitoring/ready")
    assert resp.status_code == 503
    nacos = resp.json()["data"]["nacos"]
    assert nacos["ok"] is False
    assert nacos["error"] == "nacos probe failed"
    assert "supersecret" not in resp.text
    assert "token=xyz" not in resp.text
    assert "internal-host" not in resp.text


# ——— SettingsProxy ———


def test_settings_proxy_delegates_attributes():
    """SettingsProxy.__getattr__ 透明委托给当前快照。"""
    import app.core.config as config

    snapshot = config.get_settings()
    proxy = config.SettingsProxy(snapshot)
    # 字段访问
    assert proxy.APP_ENV == snapshot.APP_ENV
    # property 访问
    assert proxy.APP_DEBUG == snapshot.APP_DEBUG
    # 方法访问
    assert proxy.parsed_api_keys("a,b") == snapshot.parsed_api_keys("a,b")


def test_settings_proxy_current_returns_snapshot():
    """current property 返回当前快照引用。"""
    import app.core.config as config

    snapshot = config.get_settings()
    proxy = config.SettingsProxy(snapshot)
    assert proxy.current is snapshot


def test_settings_proxy_reload_swaps_snapshot():
    """reload() 替换快照后 __getattr__ 读取新值。"""
    import app.core.config as config

    old = config.get_settings()
    proxy = config.SettingsProxy(old)

    # 修改 env → 重建 Settings → reload
    original = os.environ.get("REPORT_RETENTION_DAYS")
    try:
        os.environ["REPORT_RETENTION_DAYS"] = "999"
        new = config.Settings()
        proxy.reload(new)
        assert proxy.current is new
        assert proxy.REPORT_RETENTION_DAYS == 999
    finally:
        if original is None:
            os.environ.pop("REPORT_RETENTION_DAYS", None)
        else:
            os.environ["REPORT_RETENTION_DAYS"] = original


# ——— handle_nacos_config_change ———


def test_reload_updates_proxy_and_env(monkeypatch, tmp_path):
    """handle_nacos_config_change 更新 env 与 proxy 快照。"""
    import app.core.config as config

    monkeypatch.chdir(tmp_path)
    original = os.environ.get("REPORT_RETENTION_DAYS")
    try:
        assert config.handle_nacos_config_change(
            {"REPORT_RETENTION_DAYS": "42"}
        ) is True
        assert os.environ.get("REPORT_RETENTION_DAYS") == "42"
        assert config.settings.REPORT_RETENTION_DAYS == 42
    finally:
        if original is None:
            os.environ.pop("REPORT_RETENTION_DAYS", None)
        else:
            os.environ["REPORT_RETENTION_DAYS"] = original
        config.get_settings.cache_clear()


def test_reload_clears_get_settings_cache(monkeypatch, tmp_path):
    """handle_nacos_config_change 成功后 get_settings() 返回新值。"""
    import app.core.config as config

    monkeypatch.chdir(tmp_path)
    original = os.environ.get("REPORT_RETENTION_DAYS")
    try:
        config.get_settings.cache_clear()
        config.handle_nacos_config_change({"REPORT_RETENTION_DAYS": "77"})
        # cache_clear 后 get_settings() 重建，使用当前 env（含 Nacos 值）
        assert config.get_settings().REPORT_RETENTION_DAYS == 77
    finally:
        if original is None:
            os.environ.pop("REPORT_RETENTION_DAYS", None)
        else:
            os.environ["REPORT_RETENTION_DAYS"] = original
        config.get_settings.cache_clear()


def test_reload_clears_get_settings_cache_for_sentiment_phrase_confidence(
    monkeypatch, tmp_path
):
    """Nacos 下发 MIN_SENTIMENT_PHRASE_CONFIDENCE 后热更新生效。"""
    import app.core.config as config
    from decimal import Decimal

    monkeypatch.chdir(tmp_path)
    original = os.environ.get("MIN_SENTIMENT_PHRASE_CONFIDENCE")
    try:
        config.get_settings.cache_clear()
        assert (
            config.handle_nacos_config_change(
                {"MIN_SENTIMENT_PHRASE_CONFIDENCE": "0.55"}
            )
            is True
        )
        # cache_clear 后 get_settings() 重建，使用当前 env（含 Nacos 值）
        assert (
            config.get_settings().MIN_SENTIMENT_PHRASE_CONFIDENCE == Decimal("0.55")
        )
    finally:
        if original is None:
            os.environ.pop("MIN_SENTIMENT_PHRASE_CONFIDENCE", None)
        else:
            os.environ["MIN_SENTIMENT_PHRASE_CONFIDENCE"] = original
        config.get_settings.cache_clear()


def test_reload_does_not_override_bootstrap_keys(monkeypatch, tmp_path):
    """handle_nacos_config_change 不覆盖 NACOS_* bootstrap 键。"""
    import app.core.config as config

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("NACOS_SERVER_ADDRESSES", "real:8848")
    try:
        config.handle_nacos_config_change(
            {"NACOS_SERVER_ADDRESSES": "evil:8848", "REPORT_RETENTION_DAYS": "33"}
        )
        # bootstrap 键不被注入
        assert os.environ.get("NACOS_SERVER_ADDRESSES") == "real:8848"
        # 非 bootstrap 键正常注入
        assert os.environ.get("REPORT_RETENTION_DAYS") == "33"
    finally:
        os.environ.pop("REPORT_RETENTION_DAYS", None)
        config.get_settings.cache_clear()


def test_reload_removes_deleted_keys(monkeypatch, tmp_path):
    """上次下发、本次消失的键被从 env 删除（回退到进程 env > .env > 默认值）。"""
    import app.core.config as config

    monkeypatch.chdir(tmp_path)
    original = os.environ.get("REPORT_RETENTION_DAYS")
    try:
        # 第一次下发
        config.handle_nacos_config_change({"REPORT_RETENTION_DAYS": "88"})
        assert os.environ.get("REPORT_RETENTION_DAYS") == "88"

        # 第二次下发：该键消失 → 应删除
        config.handle_nacos_config_change({"OTHER_KEY": "x"})
        assert "REPORT_RETENTION_DAYS" not in os.environ
        assert os.environ.get("OTHER_KEY") == "x"
    finally:
        if original is not None:
            os.environ["REPORT_RETENTION_DAYS"] = original
        os.environ.pop("OTHER_KEY", None)
        config.get_settings.cache_clear()


def test_reload_deletion_respects_manual_override(monkeypatch, tmp_path):
    """env 值被人工修改后，Nacos 下发删除不再回退该键。"""
    import app.core.config as config

    monkeypatch.chdir(tmp_path)
    original = os.environ.get("REPORT_RETENTION_DAYS")
    try:
        # Nacos 下发
        config.handle_nacos_config_change({"REPORT_RETENTION_DAYS": "88"})
        assert os.environ.get("REPORT_RETENTION_DAYS") == "88"

        # 人工覆盖
        os.environ["REPORT_RETENTION_DAYS"] = "manual"

        # Nacos 下发删除 → 人工覆盖应保留
        config.handle_nacos_config_change({"OTHER_KEY": "x"})
        assert os.environ.get("REPORT_RETENTION_DAYS") == "manual"

        # Nacos 再次下发同一键 → 覆盖人工值
        config.handle_nacos_config_change(
            {"REPORT_RETENTION_DAYS": "99", "OTHER_KEY": "x"}
        )
        assert os.environ.get("REPORT_RETENTION_DAYS") == "99"
    finally:
        if original is not None:
            os.environ["REPORT_RETENTION_DAYS"] = original
        else:
            os.environ.pop("REPORT_RETENTION_DAYS", None)
        os.environ.pop("OTHER_KEY", None)
        config.get_settings.cache_clear()


def test_reload_invalid_settings_rolls_back(monkeypatch, tmp_path):
    """Settings() 校验失败时 env 回滚，proxy 不变，返回 False。"""
    import app.core.config as config

    monkeypatch.chdir(tmp_path)
    original_db = os.environ.get("DATABASE_URL")

    # 确保初始设置合法
    if original_db is None:
        monkeypatch.setenv("DATABASE_URL", "sqlite:///test.db")

    old_snapshot = config.settings.current
    try:
        result = config.handle_nacos_config_change(
            {"DATABASE_URL": "not-a-valid-url"}  # 不含 scheme
        )
        assert result is False
        # env 未变更（DATABASE_URL 未被覆盖）
        assert os.environ.get("DATABASE_URL") != "not-a-valid-url"
        # proxy 快照不变
        assert config.settings.current is old_snapshot
    finally:
        config.get_settings.cache_clear()


def test_reload_empty_values_rejected(monkeypatch, tmp_path):
    """空字典被拒绝，返回 False。"""
    import app.core.config as config

    monkeypatch.chdir(tmp_path)
    old_snapshot = config.settings.current
    assert config.handle_nacos_config_change({}) is False
    assert config.settings.current is old_snapshot


def test_reload_invokes_hooks(monkeypatch, tmp_path):
    """reload 成功后调用所有注册的 hook，hook 抛异常不中断流程。"""
    import app.core.config as config

    monkeypatch.chdir(tmp_path)
    original = os.environ.get("REPORT_RETENTION_DAYS")
    called: list = []
    called_boom: list = []

    def good_hook(old, new):
        called.append((old, new))

    def boom_hook(old, new):
        called_boom.append(1)
        raise RuntimeError("boom")

    config.register_settings_reload_hook(good_hook)
    config.register_settings_reload_hook(boom_hook)

    try:
        config.handle_nacos_config_change({"REPORT_RETENTION_DAYS": "55"})
        assert len(called) == 1
        assert called[0][0] is not called[0][1]  # old != new
        assert called[0][1].REPORT_RETENTION_DAYS == 55
        assert len(called_boom) == 1  # boom hook 也被调用了
    finally:
        if original is None:
            os.environ.pop("REPORT_RETENTION_DAYS", None)
        else:
            os.environ["REPORT_RETENTION_DAYS"] = original
        config._settings_reload_hooks[:] = [
            h for h in config._settings_reload_hooks
            if h not in (good_hook, boom_hook)
        ]
        config.get_settings.cache_clear()


def test_reload_sequential_changes(monkeypatch, tmp_path):
    """连续两次 reload：后一次胜出；删除后添加。"""
    import app.core.config as config

    monkeypatch.chdir(tmp_path)
    results = set()
    try:
        # 首次
        results.add(config.handle_nacos_config_change({"K1": "v1", "K2": "v2"}))
        assert os.environ.get("K1") == "v1"
        assert os.environ.get("K2") == "v2"

        # 二次：修改 K1、删除 K2、新增 K3
        results.add(config.handle_nacos_config_change({"K1": "v1-new", "K3": "v3"}))
        assert os.environ.get("K1") == "v1-new"
        assert "K2" not in os.environ
        assert os.environ.get("K3") == "v3"

        # 所有调用均成功
        assert results == {True}
    finally:
        for k in ("K1", "K2", "K3"):
            os.environ.pop(k, None)
        config.get_settings.cache_clear()


def test_register_settings_reload_hook_appends():
    """register_settings_reload_hook 追加回调到列表末尾。"""
    import app.core.config as config

    hooks_before = len(config._settings_reload_hooks)

    def dummy(old, new):
        pass

    config.register_settings_reload_hook(dummy)
    try:
        assert len(config._settings_reload_hooks) == hooks_before + 1
        assert config._settings_reload_hooks[-1] is dummy
    finally:
        config._settings_reload_hooks.remove(dummy)


_SKELETON_NACOS_DYNAMIC_KEYS = (
    "GEO_GENERATE_SKELETON_CLASSIFY_ACTOR_TIME_LIMIT_SECONDS",
    "GEO_GENERATE_SKELETON_CLASSIFY_LEASE_SECONDS",
    "GEO_GENERATE_SKELETON_COMBO_ACTOR_TIME_LIMIT_SECONDS",
    "GEO_GENERATE_SKELETON_COMBO_LEASE_SECONDS",
    "GEO_GENERATE_SKELETON_TASK_MAX_ATTEMPTS",
    "GEO_GENERATE_SKELETON_RECONCILE_INTERVAL_SECONDS",
    "GEO_GENERATE_SKELETON_RECONCILE_TASK_BATCH_SIZE",
    "GEO_GENERATE_SKELETON_RECONCILE_RUN_BATCH_SIZE",
)

_REMOVED_SKELETON_NACOS_KEYS = (
    "GEO_GENERATE_SKELETON_AGENT_CONCURRENCY",
    "GEO_GENERATE_SKELETON_ACTOR_TIME_LIMIT_SECONDS",
)

_SKELETON_TASK_WORKER_KEYS = (
    "GEO_GENERATE_SKELETON_TASK_WORKER_PROCESSES",
    "GEO_GENERATE_SKELETON_TASK_WORKER_THREADS",
)


def test_skeleton_task_settings_are_nacos_injectable():
    """新骨架 task 配置属于 Settings，可经 Nacos 动态注入。"""
    import app.core.config as config

    for key in _SKELETON_NACOS_DYNAMIC_KEYS:
        assert key in config.Settings.model_fields


def test_removed_skeleton_keys_are_not_nacos_injectable():
    import app.core.config as config

    for key in _REMOVED_SKELETON_NACOS_KEYS:
        assert key not in config.Settings.model_fields


def test_skeleton_task_worker_keys_are_not_nacos_or_settings_fields():
    """Compose processes/threads 不进入 Settings，因此也不经 Nacos 热更新。"""
    import app.core.config as config

    for key in _SKELETON_TASK_WORKER_KEYS:
        assert key not in config.Settings.model_fields


def test_nacos_reload_applies_skeleton_classify_lease(monkeypatch, tmp_path):
    """Nacos 下发分类 lease 后热更新生效。"""
    import app.core.config as config

    monkeypatch.chdir(tmp_path)
    original = os.environ.get("GEO_GENERATE_SKELETON_CLASSIFY_LEASE_SECONDS")
    try:
        config.get_settings.cache_clear()
        assert (
            config.handle_nacos_config_change(
                {"GEO_GENERATE_SKELETON_CLASSIFY_LEASE_SECONDS": "1500"}
            )
            is True
        )
        assert config.get_settings().GEO_GENERATE_SKELETON_CLASSIFY_LEASE_SECONDS == 1500
    finally:
        if original is None:
            os.environ.pop("GEO_GENERATE_SKELETON_CLASSIFY_LEASE_SECONDS", None)
        else:
            os.environ["GEO_GENERATE_SKELETON_CLASSIFY_LEASE_SECONDS"] = original
        config.get_settings.cache_clear()



_WORK_CITATION_SCHEDULER_NACOS_KEYS = (
    "WORK_CITATION_PROJECTION_ENABLED",
    "WORK_CITATION_PROJECTION_SCAN_SECONDS",
    "WORK_CITATION_MAINTENANCE_ENABLED",
    "WORK_CITATION_MAINTENANCE_HOUR",
    "WORK_CITATION_MAINTENANCE_MINUTE",
    "WORK_CITATION_MAINTENANCE_TIMEZONE",
    "WORK_CITATION_MAINTENANCE_BATCH_SIZE",
    "WORK_CITATION_MAINTENANCE_MAX_CANDIDATES",
)


def test_work_citation_scheduler_settings_are_nacos_injectable():
    """60 秒兜底与 04:00 维护配置属于 Settings，可经 Nacos 动态注入。"""
    import app.core.config as config

    for key in _WORK_CITATION_SCHEDULER_NACOS_KEYS:
        assert key in config.Settings.model_fields


def _register_work_citation_scheduler_jobs(scheduler, session_factory=None):
    """用真实 Settings 注册 60 秒兜底与 04:00 维护两个系统 Job。"""
    from app.scheduler import jobs as scheduler_jobs

    scheduler_jobs.register_work_citation_projection_job(scheduler, session_factory)
    scheduler_jobs.register_work_citation_maintenance_job(scheduler, session_factory)
    return scheduler_jobs


def test_scheduler_reload_hook_reschedules_scan_interval(monkeypatch, tmp_path, session_factory):
    """Nacos 修改扫描周期后：固定 ID 的 60 秒 Job trigger 使用新 interval。"""
    import app.core.config as config

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("WORK_CITATION_PROJECTION_ENABLED", "true")
    monkeypatch.setenv("WORK_CITATION_PROJECTION_SCAN_SECONDS", "60")
    monkeypatch.setenv("WORK_CITATION_MAINTENANCE_ENABLED", "true")
    config.get_settings.cache_clear()

    from apscheduler.schedulers.background import BackgroundScheduler

    from app.scheduler.main import install_scheduler_settings_reload_hook

    scheduler = BackgroundScheduler(timezone="UTC")
    scheduler_jobs = _register_work_citation_scheduler_jobs(scheduler, session_factory)
    install_scheduler_settings_reload_hook(scheduler, session_factory)
    hook = config._settings_reload_hooks[-1]
    try:
        config.get_settings.cache_clear()
        assert (
            config.handle_nacos_config_change(
                {
                    "WORK_CITATION_PROJECTION_SCAN_SECONDS": "120",
                    "WORK_CITATION_PROJECTION_ENABLED": "true",
                    "WORK_CITATION_MAINTENANCE_ENABLED": "true",
                }
            )
            is True
        )
        job = scheduler.get_job(scheduler_jobs.WORK_CITATION_PROJECTION_JOB_ID)
        assert job is not None
        assert job.trigger.interval.total_seconds() == 120
        # 维护 Cron 不受影响
        assert scheduler.get_job(scheduler_jobs.WORK_CITATION_MAINTENANCE_JOB_ID) is not None
    finally:
        config._settings_reload_hooks[:] = [
            h for h in config._settings_reload_hooks if h is not hook
        ]
        config.get_settings.cache_clear()


def test_scheduler_reload_hook_reschedules_maintenance_cron(monkeypatch, tmp_path, session_factory):
    """Nacos 修改维护时间后：维护 Cron trigger 使用新的小时/分钟。"""
    import app.core.config as config

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("WORK_CITATION_PROJECTION_ENABLED", "false")
    monkeypatch.setenv("WORK_CITATION_MAINTENANCE_ENABLED", "true")
    config.get_settings.cache_clear()

    from apscheduler.schedulers.background import BackgroundScheduler

    from app.scheduler.main import install_scheduler_settings_reload_hook

    scheduler = BackgroundScheduler(timezone="UTC")
    scheduler_jobs = _register_work_citation_scheduler_jobs(scheduler, session_factory)
    install_scheduler_settings_reload_hook(scheduler, session_factory)
    hook = config._settings_reload_hooks[-1]
    try:
        config.get_settings.cache_clear()
        assert (
            config.handle_nacos_config_change(
                {
                    "WORK_CITATION_MAINTENANCE_HOUR": "5",
                    "WORK_CITATION_MAINTENANCE_MINUTE": "30",
                    "WORK_CITATION_MAINTENANCE_ENABLED": "true",
                    "WORK_CITATION_PROJECTION_ENABLED": "false",
                }
            )
            is True
        )
        job = scheduler.get_job(scheduler_jobs.WORK_CITATION_MAINTENANCE_JOB_ID)
        assert job is not None
        trigger_text = str(job.trigger)
        assert "hour='5'" in trigger_text
        assert "minute='30'" in trigger_text
    finally:
        config._settings_reload_hooks[:] = [
            h for h in config._settings_reload_hooks if h is not hook
        ]
        config.get_settings.cache_clear()


def test_scheduler_reload_hook_pauses_and_resumes_on_enabled_flags(
    monkeypatch, tmp_path, session_factory
):
    """Nacos enabled 关闭 → 固定 ID Job 暂停；重新开启 → 恢复。"""
    import app.core.config as config

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("WORK_CITATION_PROJECTION_ENABLED", "true")
    monkeypatch.setenv("WORK_CITATION_PROJECTION_SCAN_SECONDS", "60")
    monkeypatch.setenv("WORK_CITATION_MAINTENANCE_ENABLED", "true")
    config.get_settings.cache_clear()

    from apscheduler.schedulers.background import BackgroundScheduler

    from app.scheduler.main import install_scheduler_settings_reload_hook

    scheduler = BackgroundScheduler(timezone="UTC")
    scheduler_jobs = _register_work_citation_scheduler_jobs(scheduler, session_factory)
    install_scheduler_settings_reload_hook(scheduler, session_factory)
    hook = config._settings_reload_hooks[-1]
    try:
        config.get_settings.cache_clear()
        # 扫描 Job：关闭 → 暂停
        assert (
            config.handle_nacos_config_change(
                {
                    "WORK_CITATION_PROJECTION_ENABLED": "false",
                    "WORK_CITATION_MAINTENANCE_ENABLED": "true",
                }
            )
            is True
        )
        scan_job = scheduler.get_job(scheduler_jobs.WORK_CITATION_PROJECTION_JOB_ID)
        assert scan_job.next_run_time is None
        # 重新开启 → 恢复
        assert (
            config.handle_nacos_config_change(
                {
                    "WORK_CITATION_PROJECTION_ENABLED": "true",
                    "WORK_CITATION_MAINTENANCE_ENABLED": "true",
                }
            )
            is True
        )
        assert scheduler.get_job(scheduler_jobs.WORK_CITATION_PROJECTION_JOB_ID).next_run_time is not None
        # 维护 Job：关闭 → 暂停；开启 → 恢复
        assert (
            config.handle_nacos_config_change(
                {
                    "WORK_CITATION_PROJECTION_ENABLED": "true",
                    "WORK_CITATION_MAINTENANCE_ENABLED": "false",
                }
            )
            is True
        )
        assert scheduler.get_job(scheduler_jobs.WORK_CITATION_MAINTENANCE_JOB_ID).next_run_time is None
        assert (
            config.handle_nacos_config_change(
                {
                    "WORK_CITATION_PROJECTION_ENABLED": "true",
                    "WORK_CITATION_MAINTENANCE_ENABLED": "true",
                }
            )
            is True
        )
        assert scheduler.get_job(scheduler_jobs.WORK_CITATION_MAINTENANCE_JOB_ID).next_run_time is not None
    finally:
        config._settings_reload_hooks[:] = [
            h for h in config._settings_reload_hooks if h is not hook
        ]
        config.get_settings.cache_clear()
