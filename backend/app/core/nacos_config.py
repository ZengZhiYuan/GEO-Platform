"""Nacos 配置中心接入：拉取与解析 KEY=VALUE 业务配置。

本模块不依赖 app.core.config（避免循环导入）；NACOS_* bootstrap 连接参数
从进程环境变量与 .env 读取，启用时一次性拉取 Data Id 内容并解析为 dict。
"""

from __future__ import annotations

import logging
import os
from typing import Any

from dotenv import dotenv_values

logger = logging.getLogger(__name__)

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

    - 跳过空行与行首 ``#`` 注释。
    - 支持可选 ``export `` 前缀；等号两侧空白忽略。
    - 剥离值两侧成对的单/双引号；值内 ``#`` 与空白保留。
    - 同名键后写覆盖；非注释、非空行缺少 ``=`` 视为格式错误并抛 ValueError。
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

    来源优先级：进程环境变量 > ``.env`` > ``../.env``（与 Settings 的
    ``env_file=("../.env", ".env")`` 后者优先一致；从工作区根启动时本工作区
    ``.env`` 优先于上级仓库 ``.env``）。仅返回 NACOS_* bootstrap 键，不触发任何网络请求。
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
    """启用时拉取并解析 Nacos Data Id；未启用返回 ``{}``。

    ``client_factory`` 可注入以替换真实 nacos 客户端（测试用）。任何连接/鉴权/空内容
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
        # no_snapshot=True：避免把含密钥的配置写入本地 snapshot 目录，且 Nacos 不可达时
        # 直接抛错而非回退本地快照（与 fail-fast 设计一致）。
        content = client.get_config(data_id, group, timeout=10, no_snapshot=True)
    except Exception as exc:  # noqa: BLE001
        # 启动期 get_settings() 早于 configure_logging，Python 默认 lastResort 处理器不做
        # 脱敏；因此只记录异常类型，不拼接原始异常文本，并用 ``from None`` 丢弃异常链，
        # 避免 traceback 暴露 SDK/代理异常中可能包含的 accessToken/内部地址等敏感上下文。
        logger.warning(
            "Nacos config fetch failed (data_id=%s, group=%s): %s",
            data_id,
            group,
            type(exc).__name__,
        )
        raise RuntimeError(
            f"Failed to fetch Nacos config (data_id={data_id}, group={group})"
        ) from None

    if content is None or not str(content).strip():
        raise RuntimeError(
            f"Nacos config content is empty (data_id={data_id}, group={group})"
        )
    return parse_properties_config(str(content))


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
        content = client.get_config(
            endpoint["data_id"],
            endpoint["group"],
            timeout=self._timeout,
            no_snapshot=True,
        )
        # 空配置（Data Id 被删/清空，SDK 返回 None 或空白）视为未就绪，
        # 与启动期 fail-fast 语义一致，避免编排系统把实例误判为可用。
        if content is None or not str(content).strip():
            raise RuntimeError(
                f"Nacos config content is empty (data_id={endpoint['data_id']}, "
                f"group={endpoint['group']})"
            )
        return True
