"""HTTP 请求入参的安全采集、脱敏与截断。

本模块只做参数解析与清洗，不写日志；写日志统一由
``app.core.logging.log_http_request`` 完成。任何解析异常都降级为
``body_type="omitted"``，不向中间件抛错，也不影响下游请求处理。
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from typing import Any

from fastapi import Request
from starlette.datastructures import UploadFile

from app.core.logging import redact_sensitive_text

_REDACTED = "[REDACTED]"
_TRUNCATED_SUFFIX = "...[TRUNCATED]"

# camelCase / PascalCase 单词边界（如 apiKey -> api_Key）
_CAMEL_BOUNDARY_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
# 缩写驼峰边界：连续大写后的末位大写后接小写（如 APIKey -> API_Key、xAPIKey -> x_API_Key）
_ACRONYM_BOUNDARY_RE = re.compile(r"(?<=[A-Z])(?=[A-Z][a-z])")

# 内建强制敏感字段名（统一归一化为小写下划线形式）；字段名归一化后等于
# 任一项、或包含其中任一项的整值替换为 [REDACTED]。该集合不能通过配置
# 关闭，只能追加。
_BUILTIN_SENSITIVE_FIELD_NAMES = frozenset(
    {
        "authorization",
        "cookie",
        "password",
        "passwd",
        "pwd",
        "token",
        "secret",
        "api_key",
        "access_key",
        "private_key",
        "client_secret",
    }
)


def _normalize_field_name(name: str) -> str:
    """统一字段名比较形式：camelCase/缩写驼峰边界插入 _、转小写、- 替换为 _。

    使 apiKey / APIKey / xAPIKey / API_KEY / api-key 等常见变体命中同一内建名。
    """
    normalized = _CAMEL_BOUNDARY_RE.sub("_", name)
    normalized = _ACRONYM_BOUNDARY_RE.sub("_", normalized)
    return normalized.strip().lower().replace("-", "_")


@dataclass(frozen=True)
class RequestParameterSnapshot:
    route: str | None = None
    path_params: dict[str, Any] = field(default_factory=dict)
    query_params: dict[str, list[str]] = field(default_factory=dict)
    body_type: str = "none"
    body: Any = None
    files: list[dict[str, Any]] = field(default_factory=list)


def parse_sensitive_field_names(raw: str) -> frozenset[str]:
    """合并内建敏感字段名与配置追加字段（逗号分隔，归一化后入集合）。"""
    extra = frozenset(
        _normalize_field_name(part)
        for part in (raw or "").split(",")
        if part.strip()
    )
    return _BUILTIN_SENSITIVE_FIELD_NAMES | extra


def _is_sensitive_field_name(name: str, sensitive_names: frozenset[str]) -> bool:
    normalized = _normalize_field_name(name)
    # 全大写形态（APIKEY、XAPIKEY 等）归一化后没有下划线可精确命中，
    # 用去下划线紧凑形式补齐比对。
    compact = normalized.replace("_", "")
    # 内建集合始终兜底生效，不受调用方传入集影响
    names = frozenset(sensitive_names) | _BUILTIN_SENSITIVE_FIELD_NAMES
    for member in names:
        member_compact = member.replace("_", "")
        if any(
            variant in candidate
            for variant in (member, member_compact)
            for candidate in (normalized, compact)
        ):
            return True
    return False


def _redact_value(name: str, value: Any, sensitive_names: frozenset[str]) -> Any:
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, dict):
        return {
            key: _redact_value(key, item, sensitive_names)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [_redact_value(name, item, sensitive_names) for item in value]
    if isinstance(value, (int, float)):
        return value
    if isinstance(value, bytes):
        # 二进制正文只允许安全占位，禁止输出原始字节
        return _REDACTED
    if isinstance(value, str):
        if _is_sensitive_field_name(name, sensitive_names):
            return _REDACTED
        return redact_sensitive_text(value)
    # 未知对象只输出经文本脱敏后的字符串表示，禁止 repr() 泄漏内部状态
    return redact_sensitive_text(str(value))


def _collect_multi(mapping: dict[str, Any], key: str, value: str) -> None:
    """重复表单键累积为值列表，保留全部取值。"""
    if key in mapping:
        existing = mapping[key]
        if isinstance(existing, list):
            existing.append(value)
        else:
            mapping[key] = [existing, value]
    else:
        mapping[key] = value


def _compute_upload_size(upload: UploadFile) -> int:
    """从 spool 计算文件字节数，不读取内容；结束后恢复原游标位置。"""
    spool = upload.file
    current = spool.tell()
    try:
        spool.seek(0, os.SEEK_END)
        return spool.tell()
    finally:
        spool.seek(current)


def _file_metadata(field_name: str, upload: UploadFile) -> dict[str, Any]:
    return {
        "field_name": field_name,
        "filename": upload.filename,
        "content_type": upload.content_type,
        "size_bytes": _compute_upload_size(upload),
    }


def _truncate_if_needed(body: Any, max_body_chars: int) -> Any:
    serialized = json.dumps(body, ensure_ascii=False, default=str)
    if len(serialized) <= max_body_chars:
        return body
    return serialized[:max_body_chars] + _TRUNCATED_SUFFIX


async def capture_request_body(
    request: Request,
    *,
    max_body_chars: int,
    max_capture_bytes: int,
    sensitive_field_names: frozenset[str],
) -> RequestParameterSnapshot:
    """在 call_next 前调用；复用 Starlette 请求体缓存，不消费下游 stream。

    路径参数不在此阶段读取（尚未路由），由 complete_request_snapshot 补齐。
    """
    query: dict[str, list[str]] = {}
    for key, value in request.query_params.multi_items():
        query.setdefault(key, []).append(value)
    query_params = {
        key: [_redact_value(key, item, sensitive_field_names) for item in items]
        for key, items in query.items()
    }

    # 正文长度的头部判定矩阵（均不读取正文、不缓存，保证下游收到完整请求流；
    # 有界流式读取会在 chunk 中途丢弃字节，破坏下游正文完整性，故不可用）：
    #   Transfer-Encoding 存在（分块传输等）  -> omitted（长度不定）
    #   无 TE 且无 Content-Length              -> none（RFC 7230 §3.3.2 长度恒为 0）
    #   无 TE 且 Content-Length 非法           -> omitted（无法安全判定）
    #   无 TE 且 Content-Length 超限           -> omitted
    transfer_encoding = request.headers.get("transfer-encoding")
    if transfer_encoding is not None:
        return RequestParameterSnapshot(
            body_type="omitted",
            body=None,
            query_params=query_params,
        )
    content_length = request.headers.get("content-length")
    if content_length is None:
        return RequestParameterSnapshot(
            body_type="none",
            body=None,
            query_params=query_params,
        )
    try:
        declared_length = int(content_length)
    except (TypeError, ValueError):
        return RequestParameterSnapshot(
            body_type="omitted",
            body=None,
            query_params=query_params,
        )
    if declared_length > max_capture_bytes:
        return RequestParameterSnapshot(
            body_type="omitted",
            body=None,
            query_params=query_params,
        )

    try:
        raw_body = await request.body()
    except Exception:
        return RequestParameterSnapshot(body_type="omitted")
    if not raw_body:
        return RequestParameterSnapshot(
            body_type="none", body=None, query_params=query_params
        )

    content_type = (
        request.headers.get("content-type", "").split(";")[0].strip().lower()
    )
    try:
        if content_type == "application/json" or content_type.endswith("+json"):
            try:
                parsed = json.loads(raw_body.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                return RequestParameterSnapshot(
                    body_type="invalid_json",
                    body=None,
                    query_params=query_params,
                )
            body = _redact_value("", parsed, sensitive_field_names)
            return RequestParameterSnapshot(
                body_type="json",
                body=_truncate_if_needed(body, max_body_chars),
                query_params=query_params,
            )
        if content_type == "application/x-www-form-urlencoded":
            form = await request.form()
            collected: dict[str, Any] = {}
            for name in form.keys():
                for value in form.getlist(name):
                    _collect_multi(collected, name, value)
            body = _redact_value("", collected, sensitive_field_names)
            return RequestParameterSnapshot(
                body_type="form",
                body=_truncate_if_needed(body, max_body_chars),
                query_params=query_params,
            )
        if content_type.startswith("multipart/form-data"):
            form = await request.form()
            collected = {}
            files: list[dict[str, Any]] = []
            for name in form.keys():
                for value in form.getlist(name):
                    if isinstance(value, UploadFile):
                        files.append(_file_metadata(name, value))
                    else:
                        _collect_multi(collected, name, value)
            body = _redact_value("", collected, sensitive_field_names)
            return RequestParameterSnapshot(
                body_type="multipart",
                body=_truncate_if_needed(body, max_body_chars),
                files=files,
                query_params=query_params,
            )
        if content_type.startswith("text/"):
            try:
                text = raw_body.decode("utf-8")
            except UnicodeDecodeError:
                return RequestParameterSnapshot(
                    body_type="binary", body=None, query_params=query_params
                )
            text = redact_sensitive_text(text)
            if len(text) > max_body_chars:
                text = text[:max_body_chars] + _TRUNCATED_SUFFIX
            return RequestParameterSnapshot(
                body_type="text", body=text, query_params=query_params
            )
        return RequestParameterSnapshot(
            body_type="binary", body=None, query_params=query_params
        )
    except Exception:
        # 任何解析/序列化异常都降级为 omitted，不得泄漏给中间件或下游
        return RequestParameterSnapshot(body_type="omitted", query_params=query_params)


def complete_request_snapshot(
    request: Request,
    body_snapshot: RequestParameterSnapshot,
    *,
    sensitive_field_names: frozenset[str],
) -> RequestParameterSnapshot:
    """在 call_next 完成后读取已路由数据并脱敏路径参数。

    未匹配请求安全降级为 route=None、path_params={}。
    """
    route_obj = request.scope.get("route")
    route = getattr(route_obj, "path", None) if route_obj is not None else None
    raw_path_params = request.scope.get("path_params") or {}
    path_params = {
        str(key): _redact_value(key, value, sensitive_field_names)
        for key, value in raw_path_params.items()
    }
    return RequestParameterSnapshot(
        route=route,
        path_params=path_params,
        query_params=body_snapshot.query_params,
        body_type=body_snapshot.body_type,
        body=body_snapshot.body,
        files=body_snapshot.files,
    )
