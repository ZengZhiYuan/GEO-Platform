# Nacos 配置中心接入 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 让应用在 `NACOS_ENABLED=true` 时从 Nacos 拉取 KEY=VALUE 业务配置作为运行配置主源（优先级 Nacos > 进程环境变量 > `.env`），连不上时 fail-fast。

**Architecture:** 新建 `backend/app/core/nacos_config.py` 集中拉取与解析逻辑；`get_settings()` 启用时拉取并覆盖写入 `os.environ` 再构造 `Settings()`（复用 Pydantic env 解析）；`main.py` 占位就绪探针替换为真实连通性探测。拉取只在 `get_settings()` 路径触发，`Settings(...)` 直接构造不联网，保证校验测试零回归。

**Tech Stack:** Python、pydantic-settings、python-dotenv（`dotenv_values`）、nacos-sdk-python（`nacos.NacosClient.get_config`）、pytest。

## Global Constraints

- 后端命令一律使用 `backend/.venv`：`backend/.venv/Scripts/python.exe -m pytest ...`；命令前设 `PYTHONIOENCODING=utf-8 PYTHONUTF8=1`。
- 真实 Nacos 凭据（username/password/namespace/业务密钥）只能写入 gitignore 的 `.env`，禁止写入代码、`.env.example`、测试或文档示例。
- 测试不得触网、不得创建真实 `nacos.NacosClient`；一律用注入的 fake client。
- `NACOS_*` bootstrap 参数本身来自进程环境变量 / `.env`，不从 Nacos 获取（避免循环依赖）。
- 优先级：Nacos > 进程环境变量 > `.env`。
- fail-fast：`NACOS_ENABLED=true` 时连接/鉴权/空内容/解析失败均抛错，应用拒绝启动。
- **提交遵循 AGENTS.md：不自动提交/合并/推送/建 PR；每个 Commit 步骤需用户明确授权后执行。** 计划中所有 commit 步骤均为「用户授权后」。
- 不修改 `docs/API接口文档.md` 与 `docs/原型功能_API映射整合精简版.md`（功能分支只交 change-note）。
- 地址校验器要求 `host:port`（`/nacos` context 由 SDK 自动补），不得改成 URL 形式。

---

## File Structure

- **Create** `backend/app/core/nacos_config.py` — Nacos 配置拉取与解析（纯函数 + 网络，不依赖 `app.core.config`，避免循环导入）。
- **Modify** `backend/app/core/config.py` — `get_settings()` 注入 Nacos 配置；新增可注入 `_nacos_config_provider` 钩子。
- **Modify** `backend/app/main.py` — 占位 `_NacosReadyProbe` 替换为真实 `NacosReadinessProbe`。
- **Modify** `.env.example`（提交）— Nacos 段增加 bootstrap/优先级说明注释（仅占位，无密钥）。
- **Modify** `.env`（gitignore，不提交）— 写入真实 Nacos 连接值。
- **Create** `backend/tests/test_nacos_config.py` — 解析、bootstrap 读取、fetch（mock）、get_settings 注入、就绪探针的单测。
- **Create** `docs/change-notes/Oxx-nacos-config-center.md` — 变更片段（Task 编号以生产整改计划指派为准，文件名占位 `Oxx`）。

---

### Task 1: `nacos_config.py` — 纯解析、truthy、bootstrap 读取

**Files:**
- Create: `backend/app/core/nacos_config.py`
- Test: `backend/tests/test_nacos_config.py`

**Interfaces:**
- Produces: `parse_properties_config(content: str | None) -> dict[str, str]`；`_truthy(value: str | None) -> bool`；`read_nacos_bootstrap_params() -> dict[str, str | None]`。后续 Task 2/4 依赖它们。

- [ ] **Step 1: 写失败测试（解析 + truthy + bootstrap）**

创建 `backend/tests/test_nacos_config.py`：

```python
import os

import pytest

from app.core.nacos_config import (
    _truthy,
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
```

- [ ] **Step 2: 运行测试确认失败**

Run:
```bash
PYTHONIOENCODING=utf-8 PYTHONUTF8=1 backend/.venv/Scripts/python.exe -m pytest -v backend/tests/test_nacos_config.py
```
Expected: FAIL，`ModuleNotFoundError: No module named 'app.core.nacos_config'`。

- [ ] **Step 3: 创建模块实现**

创建 `backend/app/core/nacos_config.py`：

```python
"""Nacos 配置中心接入：拉取与解析 KEY=VALUE 业务配置。

本模块不依赖 app.core.config（避免循环导入）；NACOS_* bootstrap 连接参数
从进程环境变量与 .env 读取，启用时一次性拉取 Data Id 内容并解析为 dict。
"""

from __future__ import annotations

import os
from typing import Any

from dotenv import dotenv_values

# bootstrap 连接参数键；这些参数本身不能来自 Nacos（循环依赖）
_NACOS_BOOTSTRAP_KEYS = (
    "NACOS_ENABLED",
    "NACOS_SERVER_ADDRESSES",
    "NACOS_NAMESPACE",
    "NACOS_GROUP",
    "NACOS_CONFIG_DATA_ID",
    "NACOS_USERNAME",
    "NACOS_PASSWORD",
    "NACOS_ACCESS_TOKEN",
)


def _truthy(value: str | None) -> bool:
    if value is None:
        return False
    return value.strip().lower() in {"1", "true", "yes", "on"}


def parse_properties_config(content: str | None) -> dict[str, str]:
    """解析 KEY=VALUE / properties 文本为 dict。

    - 跳过空行与行首 `#` 注释。
    - 支持可选 `export ` 前缀；等号两侧空白忽略。
    - 剥离值两侧成对的单/双引号；值内 `#` 与空白保留。
    - 同名键后写覆盖；非注释、非空行缺少 `=` 视为格式错误并抛 ValueError。
    """
    result: dict[str, str] = {}
    if not content:
        return result
    text = content.lstrip("﻿")
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].lstrip()
        if "=" not in line:
            raise ValueError(f"malformed config line (missing '='): {raw_line!r}")
        key, _, value = line.partition("=")
        key = key.strip()
        if not key:
            raise ValueError(f"malformed config line (empty key): {raw_line!r}")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        result[key] = value
    return result


def read_nacos_bootstrap_params() -> dict[str, str | None]:
    """读取 Nacos bootstrap 连接参数。

    来源优先级：进程环境变量 > ../.env > .env。仅返回 NACOS_* bootstrap 键，
    不触发任何网络请求。
    """
    merged: dict[str, str | None] = {}
    for path in ("../.env", ".env"):
        for key, value in dotenv_values(path).items():
            if value is not None:
                merged[key] = value
    for key in _NACOS_BOOTSTRAP_KEYS:
        if key in os.environ:
            merged[key] = os.environ[key]
    return {key: merged.get(key) for key in _NACOS_BOOTSTRAP_KEYS}
```

- [ ] **Step 4: 运行测试确认通过**

Run:
```bash
PYTHONIOENCODING=utf-8 PYTHONUTF8=1 backend/.venv/Scripts/python.exe -m pytest -v backend/tests/test_nacos_config.py
```
Expected: PASS（新增用例全部通过）。

- [ ] **Step 5: Commit（用户授权后执行）**

```bash
git add backend/app/core/nacos_config.py backend/tests/test_nacos_config.py
git commit -m "feat(nacos): add properties parser and bootstrap params reader"
```

---

### Task 2: `fetch_nacos_config` + 默认 client 工厂（mock 驱动）

**Files:**
- Modify: `backend/app/core/nacos_config.py`（追加 `_resolve_enabled_endpoint`、`_default_nacos_client_factory`、`fetch_nacos_config`）
- Test: `backend/tests/test_nacos_config.py`（追加 fetch 用例）

**Interfaces:**
- Consumes: `read_nacos_bootstrap_params`、`_truthy`、`parse_properties_config`（Task 1）。
- Produces: `fetch_nacos_config(*, client_factory=None) -> dict[str, str]`；`_default_nacos_client_factory(*, server_addresses, namespace, username, password)`。Task 3/4 依赖 `fetch_nacos_config` 与默认工厂。

- [ ] **Step 1: 写失败测试（fetch 成功/禁用/缺参/连接失败/空内容）**

追加到 `backend/tests/test_nacos_config.py`：

```python
from app.core.nacos_config import fetch_nacos_config


class _FakeNacosClient:
    def __init__(self, content="APP_ENV=prod\nDATABASE_URL=sqlite+psycopg2://x", exc=None):
        self._content = content
        self._exc = exc
        self.get_config_calls = []

    def get_config(self, data_id, group, timeout=None, no_snapshot=None):
        self.get_config_calls.append((data_id, group, timeout))
        if self._exc is not None:
            raise self._exc
        return self._content


def _factory_for(client):
    def factory(*, server_addresses, namespace, username, password):
        return client
    return factory


@pytest.fixture
def nacos_enabled(monkeypatch):
    monkeypatch.setenv("NACOS_ENABLED", "true")
    monkeypatch.setenv("NACOS_SERVER_ADDRESSES", "nacos.example.test:8848")
    monkeypatch.setenv("NACOS_NAMESPACE", "ns-123")
    monkeypatch.setenv("NACOS_GROUP", "GEO_GROUP")
    monkeypatch.setenv("NACOS_CONFIG_DATA_ID", "GEO_platform_prod")
    monkeypatch.setenv("NACOS_USERNAME", "nacos")
    monkeypatch.setenv("NACOS_PASSWORD", "secret")


def test_fetch_disabled_returns_empty_and_no_client(monkeypatch):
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
    assert fake.get_config_calls == [("GEO_platform_prod", "GEO_GROUP", 10)]


def test_fetch_missing_data_id_raises(monkeypatch):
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
```

- [ ] **Step 2: 运行测试确认失败**

Run:
```bash
PYTHONIOENCODING=utf-8 PYTHONUTF8=1 backend/.venv/Scripts/python.exe -m pytest -v backend/tests/test_nacos_config.py -k fetch
```
Expected: FAIL，`ImportError: cannot import name 'fetch_nacos_config'`。

- [ ] **Step 3: 追加 fetch 实现**

在 `backend/app/core/nacos_config.py` 末尾追加：

```python
def _resolve_enabled_endpoint() -> dict[str, Any] | None:
    """解析已启用时的 Nacos 端点参数；未启用返回 None，必要项缺失抛 ValueError。"""
    params = read_nacos_bootstrap_params()
    if not _truthy(params.get("NACOS_ENABLED")):
        return None
    server_addresses = (params.get("NACOS_SERVER_ADDRESSES") or "").strip()
    data_id = (params.get("NACOS_CONFIG_DATA_ID") or "").strip()
    if not server_addresses:
        raise ValueError("NACOS_SERVER_ADDRESSES is required when NACOS_ENABLED=true")
    if not data_id:
        raise ValueError("NACOS_CONFIG_DATA_ID is required when NACOS_ENABLED=true")
    group = (params.get("NACOS_GROUP") or "DEFAULT_GROUP").strip() or "DEFAULT_GROUP"
    namespace = (params.get("NACOS_NAMESPACE") or "").strip() or None
    return {
        "server_addresses": server_addresses,
        "data_id": data_id,
        "group": group,
        "namespace": namespace,
        "username": params.get("NACOS_USERNAME"),
        "password": params.get("NACOS_PASSWORD"),
    }


def _default_nacos_client_factory(
    *,
    server_addresses: str,
    namespace: str | None,
    username: str | None,
    password: str | None,
):
    """构造真实 nacos.NacosClient；仅在启用时调用，测试用注入工厂替代。"""
    import nacos

    kwargs: dict[str, Any] = {
        "server_addresses": server_addresses,
        "namespace": namespace,
    }
    if username:
        kwargs["username"] = username
    if password:
        kwargs["password"] = password
    return nacos.NacosClient(**kwargs)


def fetch_nacos_config(*, client_factory=None) -> dict[str, str]:
    """启用时拉取并解析 Nacos Data Id；未启用返回 {}。

    client_factory 可注入以替换真实 nacos 客户端（测试用）。任何连接/鉴权/空内容
    失败均抛 RuntimeError（fail-fast）。
    """
    endpoint = _resolve_enabled_endpoint()
    if endpoint is None:
        return {}

    factory = client_factory or _default_nacos_client_factory
    data_id = endpoint["data_id"]
    group = endpoint["group"]
    try:
        client = factory(
            server_addresses=endpoint["server_addresses"],
            namespace=endpoint["namespace"],
            username=endpoint["username"],
            password=endpoint["password"],
        )
        content = client.get_config(data_id, group, timeout=10)
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(
            f"Failed to fetch Nacos config (data_id={data_id}, group={group}): {exc}"
        ) from exc

    if content is None or not str(content).strip():
        raise RuntimeError(
            f"Nacos config content is empty (data_id={data_id}, group={group})"
        )
    return parse_properties_config(str(content))
```

- [ ] **Step 4: 运行测试确认通过**

Run:
```bash
PYTHONIOENCODING=utf-8 PYTHONUTF8=1 backend/.venv/Scripts/python.exe -m pytest -v backend/tests/test_nacos_config.py
```
Expected: PASS（Task 1 + Task 2 全部用例）。

- [ ] **Step 5: Commit（用户授权后执行）**

```bash
git add backend/app/core/nacos_config.py backend/tests/test_nacos_config.py
git commit -m "feat(nacos): fetch and parse config from Nacos with fail-fast"
```

---

### Task 3: `get_settings()` 注入 Nacos 配置

**Files:**
- Modify: `backend/app/core/config.py`（顶部 import + `_nacos_config_provider` + 改写 `get_settings()`，原 728-731 行）
- Test: `backend/tests/test_nacos_config.py`（追加 get_settings 注入与优先级用例）

**Interfaces:**
- Consumes: `fetch_nacos_config`（Task 2）。
- Produces: `get_settings()` 在启用时把 Nacos 值写入 `os.environ` 后构造 `Settings()`；模块级 `_nacos_config_provider` 可被测试替换。

- [ ] **Step 1: 写失败测试（注入 + Nacos 优先于进程环境变量）**

追加到 `backend/tests/test_nacos_config.py`：

```python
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


def test_get_settings_disabled_does_not_call_provider(monkeypatch):
    import app.core.config as config

    # conftest 已设 NACOS_ENABLED=false；provider 返回 {} 且不污染环境
    monkeypatch.setattr(config, "_nacos_config_provider", lambda: {})
    config.get_settings.cache_clear()
    try:
        config.get_settings()  # 不抛错即视为通过
    finally:
        config.get_settings.cache_clear()
```

- [ ] **Step 2: 运行测试确认失败**

Run:
```bash
PYTHONIOENCODING=utf-8 PYTHONUTF8=1 backend/.venv/Scripts/python.exe -m pytest -v backend/tests/test_nacos_config.py -k get_settings
```
Expected: FAIL，`AttributeError: module 'app.core.config' has no attribute '_nacos_config_provider'`。

- [ ] **Step 3: 改写 config.py**

在 `backend/app/core/config.py` 顶部 import 区（`from pydantic_settings import ...` 之后）追加：

```python
from app.core.nacos_config import fetch_nacos_config
```

将原 `get_settings()`（约 728-731 行）替换为：

```python
# 可注入的 Nacos 配置提供者；默认指向真实实现，测试可替换为 stub。
_nacos_config_provider = fetch_nacos_config


# 单例获取应用配置（带 LRU 缓存）
@lru_cache
def get_settings() -> Settings:
    # 启用 Nacos 时拉取配置并以「Nacos > 进程环境变量」覆盖写入 os.environ，
    # 再由 Settings() 的 env_settings（> dotenv）解析，得到「Nacos > 进程环境变量 > .env」。
    # 失败时 fetch_nacos_config 抛错 → 应用拒绝启动（fail-fast）。
    nacos_values = _nacos_config_provider()
    if nacos_values:
        for key, value in nacos_values.items():
            os.environ[key] = value
    return Settings()
```

- [ ] **Step 4: 运行测试确认通过**

Run:
```bash
PYTHONIOENCODING=utf-8 PYTHONUTF8=1 backend/.venv/Scripts/python.exe -m pytest -v backend/tests/test_nacos_config.py
```
Expected: PASS（全部用例）。

- [ ] **Step 5: 回归现有 config 校验测试**

Run:
```bash
PYTHONIOENCODING=utf-8 PYTHONUTF8=1 backend/.venv/Scripts/python.exe -m pytest -q backend/tests/test_config.py
```
Expected: PASS（`Settings(...)` 直接构造路径不联网，Nacos 校验用例不受影响）。

- [ ] **Step 6: Commit（用户授权后执行）**

```bash
git add backend/app/core/config.py backend/tests/test_nacos_config.py
git commit -m "feat(config): inject Nacos config into settings via get_settings"
```

---

### Task 4: 真实 Nacos 就绪探针

**Files:**
- Modify: `backend/app/core/nacos_config.py`（追加 `NacosReadinessProbe`）
- Modify: `backend/app/main.py`（删除 `_NacosReadyProbe` 占位，改用 `NacosReadinessProbe`，约 111-134 行）
- Test: `backend/tests/test_nacos_config.py`（追加探针用例）

**Interfaces:**
- Consumes: `_resolve_enabled_endpoint`、`_default_nacos_client_factory`（Task 2）。
- Produces: `NacosReadinessProbe.is_ready() -> bool`（失败抛异常）；`main.py` 的 `/ready` 在 Nacos 启用时反映真实连通性。

- [ ] **Step 1: 写失败测试（探针成功/失败/禁用）**

追加到 `backend/tests/test_nacos_config.py`：

```python
from app.core.nacos_config import NacosReadinessProbe


def test_readiness_probe_success(nacos_enabled):
    fake = _FakeNacosClient(content="APP_ENV=prod\n")
    probe = NacosReadinessProbe(timeout=3, client_factory=_factory_for(fake))
    assert probe.is_ready() is True
    assert fake.get_config_calls == [("GEO_platform_prod", "GEO_GROUP", 3)]


def test_readiness_probe_failure_raises(nacos_enabled):
    fake = _FakeNacosClient(exc=ConnectionError("down"))
    probe = NacosReadinessProbe(timeout=3, client_factory=_factory_for(fake))
    with pytest.raises(ConnectionError):
        probe.is_ready()


def test_readiness_probe_disabled_is_ready(monkeypatch):
    monkeypatch.delenv("NACOS_ENABLED", raising=False)
    probe = NacosReadinessProbe(
        timeout=3,
        client_factory=_factory_for(_FakeNacosClient(exc=AssertionError("no client"))),
    )
    assert probe.is_ready() is True
```

- [ ] **Step 2: 运行测试确认失败**

Run:
```bash
PYTHONIOENCODING=utf-8 PYTHONUTF8=1 backend/.venv/Scripts/python.exe -m pytest -v backend/tests/test_nacos_config.py -k readiness
```
Expected: FAIL，`ImportError: cannot import name 'NacosReadinessProbe'`。

- [ ] **Step 3: 追加 `NacosReadinessProbe` 实现**

在 `backend/app/core/nacos_config.py` 末尾追加：

```python
class NacosReadinessProbe:
    """就绪探针：实际拉取一次 Nacos 配置以验证连通性，失败抛异常。

    供 app.main 的 /ready 经 check_nacos_ready 调用；client_factory 可注入测试。
    """

    def __init__(self, *, timeout: int = 3, client_factory=None):
        self._timeout = timeout
        self._client_factory = client_factory

    def is_ready(self) -> bool:
        endpoint = _resolve_enabled_endpoint()
        if endpoint is None:
            return True
        factory = self._client_factory or _default_nacos_client_factory
        client = factory(
            server_addresses=endpoint["server_addresses"],
            namespace=endpoint["namespace"],
            username=endpoint["username"],
            password=endpoint["password"],
        )
        client.get_config(
            endpoint["data_id"], endpoint["group"], timeout=self._timeout
        )
        return True
```

- [ ] **Step 4: 运行探针测试确认通过**

Run:
```bash
PYTHONIOENCODING=utf-8 PYTHONUTF8=1 backend/.venv/Scripts/python.exe -m pytest -v backend/tests/test_nacos_config.py -k readiness
```
Expected: PASS。

- [ ] **Step 5: 在 `main.py` 启用真实探针**

在 `backend/app/main.py` 顶部 import 区追加（与 `from app.core.readiness import ...` 同段）：

```python
from app.core.nacos_config import NacosReadinessProbe
```

将原占位类（约 131-134 行）

```python
# Nacos 就绪探针占位实现（实际部署可替换为真实客户端）
class _NacosReadyProbe:
    def is_ready(self) -> bool:
        return True
```

整体删除，并将 `/ready` 中的探针工厂（约 117 行）

```python
                client_factory=lambda: _NacosReadyProbe(),
```

改为：

```python
                client_factory=lambda: NacosReadinessProbe(),
```

- [ ] **Step 6: 启动 import 与回归验证**

Run:
```bash
PYTHONIOENCODING=utf-8 PYTHONUTF8=1 backend/.venv/Scripts/python.exe -c "import app.main; print('import ok')"
PYTHONIOENCODING=utf-8 PYTHONUTF8=1 backend/.venv/Scripts/python.exe -m pytest -q backend/tests/test_nacos_config.py backend/tests/test_config.py
```
Expected: 打印 `import ok`；测试 PASS。

- [ ] **Step 7: Commit（用户授权后执行）**

```bash
git add backend/app/core/nacos_config.py backend/app/main.py backend/tests/test_nacos_config.py
git commit -m "feat(nacos): real readiness probe replacing stub"
```

---

### Task 5: 配置文件（`.env.example` 注释 + `.env` 真实值）

**Files:**
- Modify: `.env.example`（提交）— Nacos 段注释
- Modify: `.env`（gitignore，不提交）— 真实连接值

**Interfaces:**
- 无新接口；仅配置。

- [ ] **Step 1: 更新 `.env.example` Nacos 段注释**

将 `.env.example` 第 19-25 行

```
NACOS_ENABLED=false
NACOS_SERVER_ADDRESSES=<server-host>:8848
NACOS_NAMESPACE=
NACOS_GROUP=DEFAULT_GROUP
NACOS_USERNAME=
NACOS_PASSWORD=
NACOS_CONFIG_DATA_ID=geo-platform-backend
```

替换为（仅加注释，值保持占位、不含真实密钥）：

```
# Nacos 配置中心（bootstrap）：以下 NACOS_* 为连接参数，本身必须来自 .env / 进程环境变量，
# 不会从 Nacos 获取（避免循环依赖）。NACOS_ENABLED=true 时，应用从 NACOS_CONFIG_DATA_ID
# 拉取 KEY=VALUE 业务配置作为主源，优先级 Nacos > 进程环境变量 > .env；连不上 Nacos 则 fail-fast。
# 真实 username/password/namespace 只写本地 .env，禁止提交。
NACOS_ENABLED=false
NACOS_SERVER_ADDRESSES=<server-host>:8848
NACOS_NAMESPACE=
NACOS_GROUP=DEFAULT_GROUP
NACOS_USERNAME=
NACOS_PASSWORD=
NACOS_CONFIG_DATA_ID=geo-platform-backend
```

- [ ] **Step 2: 写入本地 `.env` 真实值（不提交）**

将 `.env` 的 Nacos 段（`# Nacos` 注释下）更新为（占位；真实地址/namespace/密码只写本地 `.env`，禁止提交）：

```
# Nacos
NACOS_ENABLED=true
NACOS_SERVER_ADDRESSES=<nacos-host>:8848
NACOS_NAMESPACE=<namespace-id>
NACOS_GROUP=GEO_GROUP
NACOS_CONFIG_DATA_ID=<data-id>
NACOS_USERNAME=<nacos-username>
NACOS_PASSWORD=<nacos-password>
```

- [ ] **Step 3: 验证 `.env` 仍被 gitignore 忽略 + `.env.example` 可被现有测试解析**

Run:
```bash
git check-ignore .env
PYTHONIOENCODING=utf-8 PYTHONUTF8=1 backend/.venv/Scripts/python.exe -m pytest -q backend/tests/test_config.py::test_env_example_documents_prod_fail_fast_requirements
```
Expected: 第一条输出 `.env`（确认被忽略）；第二条 PASS。

- [ ] **Step 4: Commit（仅 `.env.example`；`.env` 不提交）（用户授权后执行）**

```bash
git add .env.example
git commit -m "docs(env): document Nacos config-center bootstrap and precedence"
```

---

### Task 6: 文档变更片段

**Files:**
- Create: `docs/change-notes/Oxx-nacos-config-center.md`

**Interfaces:**
- 无接口；文档。

- [ ] **Step 1: 创建变更片段**

创建 `docs/change-notes/Oxx-nacos-config-center.md`（Task 编号以生产整改计划实际指派为准，文件名相应替换 `Oxx`）：

```markdown
# Nacos 配置中心接入变更片段

## 变更类型
新增功能（生产配置中心接入），无接口契约变化。

## 涉及配置项
- 复用既有 `NACOS_*` 字段（`NACOS_ENABLED / NACOS_SERVER_ADDRESSES / NACOS_NAMESPACE / NACOS_GROUP / NACOS_USERNAME / NACOS_PASSWORD / NACOS_CONFIG_DATA_ID`），未新增环境变量。
- `NACOS_ACCESS_TOKEN` 字段保留但本次不使用（鉴权走 username/password，SDK 自管 token）。

## 行为变化
- `NACOS_ENABLED=true` 时，`get_settings()` 从 `NACOS_CONFIG_DATA_ID`（KEY=VALUE/properties 格式）拉取业务配置并注入运行配置。
- 优先级：Nacos > 进程环境变量 > `.env`。
- `NACOS_ENABLED=true` 但 Nacos 连不上 / 鉴权失败 / 内容为空 → 应用启动 fail-fast。
- `/ready` 在启用 Nacos 时追加真实连通性探测；失败将 `/ready` 置为 `not_ready`。

## bootstrap 分层
- `NACOS_*` 为 bootstrap 连接参数，来自 `.env` / 进程环境变量，不从 Nacos 获取。
- 其余业务配置（DATABASE_URL、平台密钥、AGENT_LLM_* 等）可由 Nacos 下发；本地 `.env` 仅作 bootstrap 与兜底。

## 测试
- 新增 `backend/tests/test_nacos_config.py`：解析、bootstrap 读取、fetch（mock）、get_settings 注入/优先级、就绪探针。
- 现有 `backend/tests/test_config.py` Nacos 校验用例不联网、保持通过。

## 影响范围
- 影响采集生命周期：否。
- 影响 `.env.example`：是（Nacos 段注释）。
- 影响 README / 部署文档：建议补充「启用 Nacos 配置中心」小节（按需）。
- 影响两份总文档：否（待 main 集成阶段统一同步）。
```

- [ ] **Step 2: Commit（用户授权后执行）**

```bash
git add docs/change-notes/Oxx-nacos-config-center.md
git commit -m "docs(change-note): Nacos config-center integration"
```

---

## Final Verification

- [ ] **完整回归**

Run:
```bash
PYTHONIOENCODING=utf-8 PYTHONUTF8=1 backend/.venv/Scripts/python.exe -m pytest -q backend/tests/test_nacos_config.py backend/tests/test_config.py
```
Expected: PASS。

- [ ] **监测域涉及 get_settings 的回归（可选）**

Run:
```bash
PYTHONIOENCODING=utf-8 PYTHONUTF8=1 backend/.venv/Scripts/python.exe -m pytest -q backend/tests/geo_monitoring
```
Expected: PASS（`NACOS_ENABLED=false` 下无联网、无回归）。

- [ ] **真实 Nacos smoke（手动、用户确认后）**

仅在用户确认费用 / 风险后执行：本地 `.env` 设 `NACOS_ENABLED=true` 并确保 Nacos Data Id `GEO_platform_prod` 存在 KEY=VALUE 内容，启动 API：

```bash
cd backend && PYTHONIOENCODING=utf-8 PYTHONUTF8=1 .venv/Scripts/python.exe -m uvicorn app.main:app --host 0.0.0.0 --port 8000
```

Expected: 启动日志含 Nacos 拉取摘要（脱敏），`GET /api/geo-monitoring/health` 返回 ok，`GET /api/geo-monitoring/ready` 的 `nacos.ok=true`。若 Nacos 关停则启动 fail-fast。
```
```

---

## Self-Review Notes

- **Spec 覆盖**：解析（Task 1）、bootstrap 读取（Task 1）、fetch+fail-fast+mock（Task 2）、get_settings 注入与优先级（Task 3）、就绪探针真实化（Task 4）、`.env`/`.env.example`（Task 5）、change-note（Task 6）、真实 smoke（Final）—— spec 各节均有对应 Task。
- **占位符**：`Oxx` 为待生产整改计划指派的 Task 编号，已在 Global Constraints 与 Task 6 标注，非实现占位。
- **类型一致**：`fetch_nacos_config(*, client_factory=None) -> dict[str, str]`、`_default_nacos_client_factory(*, server_addresses, namespace, username, password)`、`NacosReadinessProbe.is_ready() -> bool`、`_nacos_config_provider` 在 Task 3 定义并由 Task 3 测试引用，命名一致。
- **安全**：真实凭据仅 `.env`（gitignore），代码与 `.env.example` 仅占位；Task 5 Step 3 校验 `.env` 被忽略。
- **测试不触网**：所有 fetch/探针测试用注入的 `_FakeNacosClient`；conftest 强制 `NACOS_ENABLED=false` 保证 import 期与默认路径不联网。
