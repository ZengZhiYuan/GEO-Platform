import logging
import os

import pytest

from app.core.nacos_config import NacosConfigWatcher, _resolve_enabled_endpoint


# ——— 可注入 fake client ———

class _WatcherFakeClient:
    """Fake Nacos 客户端：记录调用并支持 fire(content) 模拟 SDK watcher 回调。"""

    def __init__(self, content="APP_ENV=prod\n", exc=None):
        self._content = content
        self._exc = exc
        self.get_config_calls: list[tuple] = []
        self.add_watcher_calls: list[tuple] = []
        self.remove_watcher_calls: list[tuple] = []
        self._watcher_cb = None
        self.no_snapshot = False  # NacosConfigWatcher.start() 会 setattr 为 True

    def get_config(self, data_id, group, timeout=None, no_snapshot=None):
        self.get_config_calls.append((data_id, group, timeout, no_snapshot))
        if self._exc is not None:
            raise self._exc
        return self._content

    def add_config_watcher(self, data_id, group, cb, content=None):
        self.add_watcher_calls.append((data_id, group, cb, content))
        self._watcher_cb = cb

    def remove_config_watcher(self, data_id, group, cb):
        self.remove_watcher_calls.append((data_id, group, cb))
        self._watcher_cb = None

    def fire(self, content: str) -> None:
        """模拟 SDK watcher 回调线程触发。"""
        if self._watcher_cb is None:
            return
        params = {
            "data_id": "GEO_platform_prod",
            "group": "GEO_GROUP",
            "namespace": "ns-123",
            "raw_content": content,
            "content": content,
        }
        self._watcher_cb(params)


def _factory_for(client):
    def factory(*, server_addresses, namespace, username, password):
        return client
    return factory


# ——— 夹具 ———

@pytest.fixture
def watcher_enabled(monkeypatch, tmp_path):
    """与 test_nacos_config.py 的 nacos_enabled 一致：启用 Nacos 的干净环境。"""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("NACOS_ENABLED", "true")
    monkeypatch.setenv("NACOS_SERVER_ADDRESSES", "nacos.example.test:8848")
    monkeypatch.setenv("NACOS_NAMESPACE", "ns-123")
    monkeypatch.setenv("NACOS_GROUP", "GEO_GROUP")
    monkeypatch.setenv("NACOS_CONFIG_DATA_ID", "GEO_platform_prod")
    monkeypatch.setenv("NACOS_USERNAME", "nacos")
    monkeypatch.setenv("NACOS_PASSWORD", "secret")


# ——— disabled / no-op ———

def test_watcher_disabled_is_noop(monkeypatch, tmp_path):
    """NACOS_ENABLED 未设置时 start() 什么都不做。"""
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("NACOS_ENABLED", raising=False)
    factory_called = []

    def factory(**kwargs):
        factory_called.append(kwargs)
        raise AssertionError("should not create client when disabled")

    w = NacosConfigWatcher(on_change=lambda v: True, client_factory=factory)
    w.start()
    w.stop()
    assert factory_called == []


# ——— start ———

def test_watcher_start_fetches_baseline_and_registers_watcher(watcher_enabled):
    """start() 拉取一次配置，强制 no_snapshot，然后用同一 content 注册 watcher。"""
    baseline = "APP_ENV=prod\nREPORT_RETENTION_DAYS=42\n"
    fake = _WatcherFakeClient(content=baseline)
    w = NacosConfigWatcher(
        on_change=lambda v: True,
        client_factory=_factory_for(fake),
    )
    try:
        w.start()
        # no_snapshot 被强制设为 True
        assert fake.no_snapshot is True
        # get_config 调用使用 no_snapshot=True
        assert fake.get_config_calls == [
            ("GEO_platform_prod", "GEO_GROUP", 10, True)
        ]
        # add_config_watcher 传入了基线 content（避免 SDK 内部二次 fetch）
        assert len(fake.add_watcher_calls) == 1
        watcher_call = fake.add_watcher_calls[0]
        assert watcher_call[0] == "GEO_platform_prod"
        assert watcher_call[1] == "GEO_GROUP"
        assert watcher_call[3] == baseline
    finally:
        w.stop()


def test_watcher_start_empty_baseline_raises(watcher_enabled):
    """基线配置为空时抛 RuntimeError，与 fetch 期 fail-fast 语义一致。"""
    fake = _WatcherFakeClient(content="   \n")
    w = NacosConfigWatcher(
        on_change=lambda v: True,
        client_factory=_factory_for(fake),
    )
    with pytest.raises(RuntimeError, match="baseline config is empty"):
        w.start()
    # 未 start 成功，stop 应为 no-op
    w.stop()


def test_watcher_start_none_baseline_raises(watcher_enabled):
    """基线配置为 None 时抛 RuntimeError。"""
    fake = _WatcherFakeClient(content=None)
    w = NacosConfigWatcher(
        on_change=lambda v: True,
        client_factory=_factory_for(fake),
    )
    with pytest.raises(RuntimeError, match="baseline config is empty"):
        w.start()
    w.stop()


# ——— fire (change callback) ———

def test_watcher_forwards_parsed_change_to_handler(watcher_enabled):
    """SDK 回调触发后 watcher 解析 content 并转发给 on_change。"""
    baseline = "APP_ENV=prod\nREPORT_RETENTION_DAYS=42\n"
    fake = _WatcherFakeClient(content=baseline)
    received: list = []

    def handler(values):
        received.append(values)
        return True

    w = NacosConfigWatcher(
        on_change=handler,
        client_factory=_factory_for(fake),
    )
    try:
        w.start()
        fake.fire("REPORT_RETENTION_DAYS=99\nNEW_KEY=hello\n")
        assert len(received) == 1
        assert received[0] == {"REPORT_RETENTION_DAYS": "99", "NEW_KEY": "hello"}
    finally:
        w.stop()


def test_watcher_malformed_change_ignored(watcher_enabled, caplog):
    """解析失败的变更只记录 warning，不调用 handler。"""
    baseline = "APP_ENV=prod\n"
    fake = _WatcherFakeClient(content=baseline)
    received: list = []

    w = NacosConfigWatcher(
        on_change=lambda v: received.append(v) or True,
        client_factory=_factory_for(fake),
    )
    try:
        w.start()
        with caplog.at_level(logging.WARNING, logger="app.core.nacos_config"):
            fake.fire("NOT_A_VALID_LINE\n")
        assert len(received) == 0
        assert "malformed" in caplog.text.lower()
    finally:
        w.stop()


def test_watcher_empty_change_ignored(watcher_enabled, caplog):
    """空/空白 content 变更只记录 warning，不调用 handler。"""
    baseline = "APP_ENV=prod\n"
    fake = _WatcherFakeClient(content=baseline)
    received: list = []

    w = NacosConfigWatcher(
        on_change=lambda v: received.append(v) or True,
        client_factory=_factory_for(fake),
    )
    try:
        w.start()
        with caplog.at_level(logging.WARNING, logger="app.core.nacos_config"):
            fake.fire("   \n")
        assert len(received) == 0
        assert "empty content" in caplog.text.lower()
    finally:
        w.stop()


def test_watcher_content_none_ignored(watcher_enabled, caplog):
    """content=None 变更只记录 warning，不调用 handler。"""
    baseline = "APP_ENV=prod\n"
    fake = _WatcherFakeClient(content=baseline)

    class _NoneFirer:
        """覆盖 _handle_change 直接传 content=None（不走 fire）"""
        def __init__(self, fake_client):
            self._fc = fake_client
        def __getattr__(self, name):
            return getattr(self._fc, name)
        def fire_none(self):
            if self._fc._watcher_cb is not None:
                self._fc._watcher_cb({"data_id": "x", "group": "x", "content": None})

    wrapper = _NoneFirer(fake)
    received: list = []

    w = NacosConfigWatcher(
        on_change=lambda v: received.append(v) or True,
        client_factory=_factory_for(wrapper),
    )
    try:
        w.start()
        with caplog.at_level(logging.WARNING, logger="app.core.nacos_config"):
            wrapper.fire_none()
        assert len(received) == 0
        assert "empty content" in caplog.text.lower()
    finally:
        w.stop()


def test_watcher_handler_exception_is_swallowed(watcher_enabled, caplog):
    """on_change 抛异常不传播（SDK 线程池回调不能抛），记录 exception 日志。"""
    baseline = "APP_ENV=prod\n"
    fake = _WatcherFakeClient(content=baseline)

    def handler(values):
        raise RuntimeError("handler boom")

    w = NacosConfigWatcher(
        on_change=handler,
        client_factory=_factory_for(fake),
    )
    try:
        w.start()
        with caplog.at_level(logging.ERROR, logger="app.core.nacos_config"):
            fake.fire("REPORT_RETENTION_DAYS=1\n")
        assert "handler failed" in caplog.text.lower()
    finally:
        w.stop()


def test_watcher_no_on_change_handler_noop(watcher_enabled):
    """未提供 on_change 时 fire 不抛错。"""
    baseline = "APP_ENV=prod\n"
    fake = _WatcherFakeClient(content=baseline)

    w = NacosConfigWatcher(client_factory=_factory_for(fake))
    try:
        w.start()
        # 不应抛错
        fake.fire("REPORT_RETENTION_DAYS=1\n")
    finally:
        w.stop()


# ——— stop ———

def test_watcher_stop_removes_watcher(watcher_enabled):
    """stop() 注销 watcher 后 fire 不再触发 handler。"""
    baseline = "APP_ENV=prod\n"
    fake = _WatcherFakeClient(content=baseline)
    received: list = []

    w = NacosConfigWatcher(
        on_change=lambda v: received.append(v) or True,
        client_factory=_factory_for(fake),
    )
    w.start()
    # 缓存绑定方法引用：add/remove 传入的 cb 必须是同一对象
    assert w._watcher_cb is not None
    add_cb = fake.add_watcher_calls[0][2]
    assert add_cb is w._watcher_cb

    w.stop()

    assert len(fake.remove_watcher_calls) == 1
    remove_cb = fake.remove_watcher_calls[0][2]
    assert remove_cb is add_cb
    assert w._watcher_cb is None  # stop 清理引用

    # stop 后 fire 不触发 handler
    fake.fire("REPORT_RETENTION_DAYS=1\n")
    assert len(received) == 0


def test_watcher_stop_without_start_is_noop():
    """未 start 直接 stop 不抛错。"""
    w = NacosConfigWatcher()
    w.stop()  # no-op


def test_watcher_stop_is_idempotent(watcher_enabled):
    """重复 stop 不抛错。"""
    baseline = "APP_ENV=prod\n"
    fake = _WatcherFakeClient(content=baseline)

    w = NacosConfigWatcher(
        on_change=lambda v: True,
        client_factory=_factory_for(fake),
    )
    w.start()
    w.stop()
    w.stop()  # 不应抛错
    assert len(fake.remove_watcher_calls) == 1  # 只调用了一次


# ——— fetch_timeout ———

def test_watcher_respects_fetch_timeout(watcher_enabled):
    """fetch_timeout 参数传递给 get_config。"""
    fake = _WatcherFakeClient()
    w = NacosConfigWatcher(
        on_change=lambda v: True,
        client_factory=_factory_for(fake),
        fetch_timeout=5,
    )
    try:
        w.start()
        assert fake.get_config_calls[0][2] == 5  # timeout arg
    finally:
        w.stop()
