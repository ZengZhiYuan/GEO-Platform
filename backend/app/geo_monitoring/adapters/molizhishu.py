"""模力指数 Business API 适配器。"""

from __future__ import annotations

import logging
import time
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

import httpx

from app.core.config import settings
from app.geo_monitoring.adapters.base import (
    PlatformAnswer,
    PlatformCredential,
    PlatformQuery,
)
from app.geo_monitoring.adapters.errors import (
    AdapterError,
    ErrorCategory,
    classify_http_status,
    classify_molizhishu_error,
)
from app.geo_monitoring.analysis.provider_rankings import (
    ProviderRankingPayload,
    parse_provider_ranking_payload,
)

_PENDING_STATUSES = frozenset({"pending", "assigned", "processing"})
_TERMINAL_FAILURE_STATUSES = frozenset({"failed", "error"})
# 仅接受 provider 返回的有效情感值，非法值不落入结构字段（仍保留在 raw_response）
_VALID_PROVIDER_SENTIMENTS = frozenset({"positive", "negative", "neutral"})
# icon 对象形式下可识别的 URL 字段，按优先级取第一个非空字符串
_ICON_OBJECT_URL_KEYS = ("url", "src", "href", "raw")
MOLIZHISHU_CALLBACK_PATH = "/api/geo-monitoring/provider-callbacks/molizhishu"
CALLBACK_TOKEN_HEADER = "X-Callback-Token"
MOLIZHISHU_MODELS_UNAVAILABLE_MESSAGE = "模力指数模型列表暂不可用，请稍后重试"
# collection 层把预构造的提交上下文（监控词/别名/竞品）放入 PlatformQuery.metadata，
# 供非 batch 单任务提交与 batch 提交复用同一构造结果，保证两条路径行为一致。
MOLIZHISHU_SUBMIT_CONTEXT_METADATA_KEY = "molizhishu_submit_context"

logger = logging.getLogger(__name__)


class MolizhishuPendingError(AdapterError):
    """模力指数子任务仍在执行，携带后续轮询所需状态。"""

    def __init__(self, *, pending_metadata: dict[str, Any]) -> None:
        super().__init__(
            "molizhishu result is still pending",
            category=ErrorCategory.PENDING,
            pending_metadata=pending_metadata,
        )


class MolizhishuAdapter:
    def __init__(
        self,
        *,
        code: str,
        molizhishu_platform: str,
        default_mode: str,
        base_url: str = settings.MOLIZHISHU_BASE_URL,
        timeout_seconds: float = settings.MOLIZHISHU_REQUEST_TIMEOUT_SECONDS,
        raw_response_enabled: bool = settings.COLLECTION_RAW_RESPONSE_ENABLED,
    ) -> None:
        self.code = code
        self._molizhishu_platform = molizhishu_platform
        self._default_mode = default_mode
        self._base_url = base_url.rstrip("/")
        self._timeout_seconds = timeout_seconds
        self._raw_response_enabled = raw_response_enabled

    async def query(
        self,
        request: PlatformQuery,
        *,
        credential: PlatformCredential,
    ) -> PlatformAnswer:
        """调用模力指数 batch/result API 并返回统一答案结构。"""
        api_key = _require_api_key(credential)
        started = time.perf_counter()
        metadata = request.metadata
        mode = _resolve_mode(metadata, self._default_mode)
        screenshot = _resolve_screenshot(metadata)
        region_code = _metadata_text(metadata, "region_code")
        task_id = _metadata_text(metadata, "molizhishu_task_id")
        subtask_id = _metadata_text(metadata, "molizhishu_subtask_id")
        if subtask_id and not task_id:
            raise AdapterError(
                "molizhishu metadata missing taskId for existing subTaskId",
                category=ErrorCategory.INVALID_REQUEST,
                secrets=(api_key,),
            )
        submit_data: dict[str, Any] | None = None

        if not subtask_id:
            submit_data = await self._submit_task(
                request.prompt,
                api_key=api_key,
                mode=mode,
                screenshot=screenshot,
                region_code=region_code,
                metadata=metadata,
            )
            task_id = _extract_task_id(submit_data)
            subtask_id = _extract_subtask_id(submit_data)

        result_data = await self._get_result(
            task_id,
            subtask_id,
            api_key=api_key,
            mode=mode,
            last_status=_metadata_text(metadata, "molizhishu_status"),
        )
        status = _result_status(result_data)
        pending_metadata = {
            "molizhishu_task_id": task_id,
            "molizhishu_subtask_id": subtask_id,
            "molizhishu_platform": self._molizhishu_platform,
            "molizhishu_mode": mode,
            "molizhishu_status": status or "unknown",
        }
        text = _extract_answer_content(result_data)
        # processing 阶段的 answerContent 可能尚未附带完整引用列表，不能提前落库。
        # 统一等待 completed，确保正文与结构化引用来自同一最终结果。
        if status in _PENDING_STATUSES:
            raise MolizhishuPendingError(pending_metadata=pending_metadata)
        elif status == "stopped":
            error_message = _result_error_message(result_data)
            raise AdapterError(
                f"molizhishu subtask stopped: {error_message}",
                category=ErrorCategory.CANCELLED,
                secrets=(api_key,),
                pending_metadata=pending_metadata,
            )
        elif status in _TERMINAL_FAILURE_STATUSES:
            error_message = _result_error_message(result_data)
            raise AdapterError(
                f"molizhishu subtask failed: {error_message}",
                category=ErrorCategory.INVALID_REQUEST,
                secrets=(api_key,),
                provider_error_message=error_message,
                pending_metadata=pending_metadata,
            )
        elif status != "completed":
            raise AdapterError(
                f"molizhishu returned unsupported status: {status or 'unknown'}",
                category=ErrorCategory.UNKNOWN,
                secrets=(api_key,),
            )

        if not text.strip():
            raise AdapterError(
                "molizhishu returned empty answer",
                category=ErrorCategory.INVALID_REQUEST,
                secrets=(api_key,),
            )

        latency_ms = int((time.perf_counter() - started) * 1000)
        raw_response = None
        if self._raw_response_enabled:
            raw_response = {"submit": submit_data, "result": result_data}
        return PlatformAnswer(
            text=text,
            citations=_extract_citations(result_data),
            model=request.model or f"molizhishu:{self._molizhishu_platform}",
            usage={},
            latency_ms=latency_ms,
            provider_request_id=subtask_id,
            raw_response=raw_response,
            page_screenshot_url=_extract_page_screenshot(result_data),
            provider_sentiment=_extract_provider_sentiment(result_data),
            provider_keyword_evaluations=_extract_provider_keyword_evaluations(
                result_data
            ),
            reasoning_summary=_extract_reasoning_summary(result_data),
            reasoning_content=_extract_reasoning_content(result_data),
            provider_ranking=_extract_provider_ranking(result_data),
        )

    async def _submit_task(
        self,
        prompt: str,
        *,
        api_key: str,
        mode: str,
        screenshot: int,
        region_code: str | None,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "prompts": [prompt],
            "platforms": [
                {
                    "platform": self._molizhishu_platform,
                    "mode": mode,
                    "screenshot": screenshot,
                }
            ],
        }
        if region_code:
            payload["regionCode"] = [region_code]
        payload.update(_submit_context_fields(metadata))
        callback = resolve_molizhishu_submit_callback(metadata or {})
        if callback is not None:
            callback_url, callback_headers = callback
            payload["callbackUrl"] = callback_url
            payload["callbackHeaders"] = callback_headers
        response = await _request(
            "POST",
            f"{self._base_url}/task/batch/shared",
            api_key=api_key,
            timeout_seconds=self._timeout_seconds,
            json_payload=payload,
        )
        data = _json_response(response, api_key=api_key)
        _raise_for_envelope(response, data, api_key=api_key)
        return data

    async def _get_result(
        self,
        task_id: str,
        subtask_id: str,
        *,
        api_key: str,
        mode: str,
        last_status: str | None = None,
    ) -> dict[str, Any]:
        response = await _request(
            "GET",
            f"{self._base_url}/task/result/{task_id}/{subtask_id}",
            api_key=api_key,
            timeout_seconds=self._timeout_seconds,
        )
        try:
            parsed = response.json()
        except ValueError as exc:
            # 轮询阶段上游偶发返回 HTML/空体等非 JSON，按 pending 续跑而非终止采集。
            raise MolizhishuPendingError(
                pending_metadata={
                    "molizhishu_task_id": task_id,
                    "molizhishu_subtask_id": subtask_id,
                    "molizhishu_platform": self._molizhishu_platform,
                    "molizhishu_mode": mode,
                    "molizhishu_status": last_status or "unknown",
                }
            ) from exc
        data = parsed if isinstance(parsed, dict) else {"data": parsed}
        _raise_for_envelope(response, data, api_key=api_key)
        return data

    async def stop_task(
        self,
        task_id: str,
        *,
        credential: PlatformCredential,
    ) -> None:
        """调用模力指数 stop API 停止主任务。"""
        api_key = _require_api_key(credential)
        normalized_task_id = task_id.strip()
        if not normalized_task_id:
            raise AdapterError(
                "molizhishu task id is required",
                category=ErrorCategory.INVALID_REQUEST,
                secrets=(api_key,),
            )
        response = await _request(
            "PUT",
            f"{self._base_url}/task/{normalized_task_id}/stop",
            api_key=api_key,
            timeout_seconds=min(self._timeout_seconds, 10.0),
        )
        data = _json_response(response, api_key=api_key)
        _raise_for_envelope(response, data, api_key=api_key)


async def submit_molizhishu_shared_batch(
    *,
    prompts: list[str],
    platforms: list[dict[str, Any]],
    api_key: str,
    base_url: str,
    timeout_seconds: float,
    region_code: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """向模力指数 batch/shared 提交多 prompt × 多 platform 任务。"""
    payload: dict[str, Any] = {
        "prompts": prompts,
        "platforms": platforms,
    }
    if region_code:
        payload["regionCode"] = [region_code]
    payload.update(_submit_context_fields(metadata))
    callback = resolve_molizhishu_submit_callback(metadata or {})
    if callback is not None:
        callback_url, callback_headers = callback
        payload["callbackUrl"] = callback_url
        payload["callbackHeaders"] = callback_headers
    response = await _request(
        "POST",
        f"{base_url.rstrip('/')}/task/batch/shared",
        api_key=api_key,
        timeout_seconds=timeout_seconds,
        json_payload=payload,
    )
    data = _json_response(response, api_key=api_key)
    _raise_for_envelope(response, data, api_key=api_key)
    return data


async def get_molizhishu_task_status(
    task_id: str,
    *,
    api_key: str,
    base_url: str,
    timeout_seconds: float,
) -> dict[str, Any]:
    """查询模力指数主任务状态。"""
    response = await _request(
        "GET",
        f"{base_url.rstrip('/')}/task/status/{task_id.strip()}",
        api_key=api_key,
        timeout_seconds=timeout_seconds,
    )
    data = _json_response(response, api_key=api_key)
    _raise_for_envelope(response, data, api_key=api_key)
    return data


async def get_molizhishu_subtask_result(
    task_id: str,
    subtask_id: str,
    *,
    api_key: str,
    base_url: str,
    timeout_seconds: float,
    molizhishu_platform: str,
    mode: str,
    last_status: str | None = None,
) -> dict[str, Any]:
    """查询模力指数单个子任务结果。"""
    response = await _request(
        "GET",
        f"{base_url.rstrip('/')}/task/result/{task_id.strip()}/{subtask_id.strip()}",
        api_key=api_key,
        timeout_seconds=timeout_seconds,
    )
    try:
        parsed = response.json()
    except ValueError as exc:
        raise MolizhishuPendingError(
            pending_metadata={
                "molizhishu_task_id": task_id,
                "molizhishu_subtask_id": subtask_id,
                "molizhishu_platform": molizhishu_platform,
                "molizhishu_mode": mode,
                "molizhishu_status": last_status or "unknown",
            }
        ) from exc
    data = parsed if isinstance(parsed, dict) else {"data": parsed}
    _raise_for_envelope(response, data, api_key=api_key)
    return data


def extract_molizhishu_subtask_list(submit_data: dict[str, Any]) -> list[dict[str, Any]]:
    payload = submit_data.get("data") if isinstance(submit_data.get("data"), dict) else {}
    subtasks = payload.get("subTaskList") if isinstance(payload, dict) else None
    if not isinstance(subtasks, list):
        raise AdapterError(
            "molizhishu response missing subTaskList",
            category=ErrorCategory.INVALID_REQUEST,
        )
    normalized: list[dict[str, Any]] = []
    for item in subtasks:
        if isinstance(item, dict):
            normalized.append(item)
    if len(normalized) != len(subtasks):
        raise AdapterError(
            "molizhishu response has invalid subTaskList entries",
            category=ErrorCategory.INVALID_REQUEST,
        )
    return normalized


def _require_api_key(credential: PlatformCredential) -> str:
    if not credential.api_key:
        raise AdapterError(
            "molizhishu api token is required",
            category=ErrorCategory.UNAUTHORIZED,
        )
    return credential.api_key


async def _request(
    method: str,
    url: str,
    *,
    api_key: str,
    timeout_seconds: float,
    json_payload: dict[str, Any] | None = None,
) -> httpx.Response:
    try:
        async with httpx.AsyncClient(timeout=timeout_seconds) as client:
            return await client.request(
                method,
                url,
                json=json_payload,
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                },
            )
    except httpx.TimeoutException as exc:
        raise AdapterError(
            "molizhishu request timed out",
            category=ErrorCategory.NETWORK_ERROR,
            secrets=(api_key,),
        ) from exc
    except httpx.RequestError as exc:
        raise AdapterError(
            f"molizhishu request failed: {exc}",
            category=ErrorCategory.NETWORK_ERROR,
            secrets=(api_key,),
        ) from exc


def _json_response(response: httpx.Response, *, api_key: str) -> dict[str, Any]:
    try:
        data = response.json()
    except ValueError as exc:
        raise AdapterError(
            "molizhishu returned non-json response",
            category=classify_http_status(response.status_code, message=response.text),
            status_code=response.status_code,
            secrets=(api_key,),
        ) from exc
    return data if isinstance(data, dict) else {"data": data}


def _raise_for_envelope(
    response: httpx.Response,
    data: dict[str, Any],
    *,
    api_key: str,
) -> None:
    message = str(data.get("message") or data.get("msg") or data)
    business_code = data.get("code")
    if response.status_code >= 400:
        category = classify_http_status(response.status_code, message=message)
        if category == ErrorCategory.INVALID_REQUEST:
            category = classify_molizhishu_error(message=message, code=business_code)
        raise AdapterError(
            f"molizhishu request failed: {message}",
            category=category,
            status_code=response.status_code,
            secrets=(api_key,),
        )
    if data.get("success") is True and data.get("code") == 200:
        return
    category = classify_molizhishu_error(message=message, code=business_code)
    raise AdapterError(
        f"molizhishu request failed: {message}",
        category=category,
        status_code=response.status_code,
        secrets=(api_key,),
    )


def _extract_task_id(data: dict[str, Any]) -> str:
    payload = data.get("data") if isinstance(data.get("data"), dict) else {}
    task_id = payload.get("taskId") if isinstance(payload, dict) else None
    if not isinstance(task_id, str) or not task_id.strip():
        raise AdapterError(
            "molizhishu response missing taskId",
            category=ErrorCategory.INVALID_REQUEST,
        )
    return task_id.strip()


def _extract_subtask_id(data: dict[str, Any]) -> str:
    payload = data.get("data") if isinstance(data.get("data"), dict) else {}
    subtasks = payload.get("subTaskList") if isinstance(payload, dict) else None
    if not isinstance(subtasks, list) or not subtasks:
        raise AdapterError(
            "molizhishu response missing subTaskList",
            category=ErrorCategory.INVALID_REQUEST,
        )
    first = subtasks[0]
    if not isinstance(first, dict):
        raise AdapterError(
            "molizhishu response missing subTaskId",
            category=ErrorCategory.INVALID_REQUEST,
        )
    subtask_id = first.get("subTaskId")
    if not isinstance(subtask_id, str) or not subtask_id.strip():
        raise AdapterError(
            "molizhishu response missing subTaskId",
            category=ErrorCategory.INVALID_REQUEST,
        )
    return subtask_id.strip()


def _result_payload(data: dict[str, Any]) -> dict[str, Any]:
    payload = data.get("data")
    return payload if isinstance(payload, dict) else {}


def _result_status(data: dict[str, Any]) -> str | None:
    status = _result_payload(data).get("status")
    return status if isinstance(status, str) else None


def _result_error_message(data: dict[str, Any]) -> str:
    message = _result_payload(data).get("errorMessage")
    if isinstance(message, str) and message.strip():
        return message.strip()
    status = _result_status(data) or "unknown"
    return f"status={status}"


def _extract_answer_content(data: dict[str, Any]) -> str:
    content = _result_payload(data).get("answerContent")
    return content if isinstance(content, str) else ""


def _extract_page_screenshot(data: dict[str, Any]) -> str | None:
    screenshot = _result_payload(data).get("pageScreenshot")
    return screenshot if isinstance(screenshot, str) and screenshot.strip() else None


def _extract_provider_sentiment(data: dict[str, Any]) -> str | None:
    sentiment = _result_payload(data).get("sentiment")
    if isinstance(sentiment, str):
        normalized = sentiment.strip()
        if normalized in _VALID_PROVIDER_SENTIMENTS:
            return normalized
    return None


_KEYWORD_EVALUATION_KEYS = ("keyword", "nature", "context")


def _extract_provider_keyword_evaluations(
    data: dict[str, Any],
) -> list[dict[str, Any]] | None:
    """data.keywordEvaluations 白名单快照；业务校验留在分析服务。"""
    raw = _result_payload(data).get("keywordEvaluations")
    if not isinstance(raw, list):
        return None
    return [
        {key: item[key] for key in _KEYWORD_EVALUATION_KEYS if key in item}
        if isinstance(item, dict)
        else {}
        for item in raw
    ]


def _reasoning_process(data: dict[str, Any]) -> dict[str, Any]:
    process = _result_payload(data).get("reasoningProcess")
    return process if isinstance(process, dict) else {}


def _extract_reasoning_summary(data: dict[str, Any]) -> str | None:
    summary = _reasoning_process(data).get("summary")
    if isinstance(summary, str) and summary.strip():
        return summary.strip()
    return None


def _extract_reasoning_content(data: dict[str, Any]) -> str | None:
    # 完整保留推理内容，不做截断（截断仅用于 raw_response_safe 展示）
    content = _reasoning_process(data).get("content")
    if isinstance(content, str) and content.strip():
        return content
    return None


def _extract_provider_ranking(data: dict[str, Any]) -> ProviderRankingPayload:
    # data 可能是完整信封（含 data 键），也可能直接是结果子树；统一取 data 子树解析。
    return parse_provider_ranking_payload(_result_payload(data))


def _extract_icon_url(item: dict[str, Any]) -> str | None:
    """从 citation/reference 项提取 icon URL，兼容字符串与对象形式。"""
    icon = item.get("icon")
    if isinstance(icon, str) and icon.strip():
        return icon.strip()
    if isinstance(icon, dict):
        for key in _ICON_OBJECT_URL_KEYS:
            value = icon.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return None


def _extract_citations(data: dict[str, Any]) -> list[dict[str, Any]]:
    """以 referenceList 为基底提取来源列表，citationList 仅用于按 index 标记正文引用。

    - referenceList 全部入库（is_citation=False），代表"参考资料"。
    - citationList 是 referenceList 的子集（业务常态）：以 citationList 各项的 index
      作为匹配键，把 referenceList 中相同 index 的项置 is_citation=True（正文引用）。
      同 index 允许一对多匹配，所有命中的 reference 行均标 True。
    - referenceList 中 index 缺失或非正整数的项仍入库为 reference，因 citationList 不
      可能有同值 index 命中，天然保持 is_citation=False。
    - citationList 中 index 不在 referenceList 的项视为 provider 异常，丢弃并记录
      warning 日志，便于监控。
    """
    payload = _result_payload(data)
    reference_list = payload.get("referenceList")
    citation_list = payload.get("citationList")
    references = reference_list if isinstance(reference_list, list) else []
    citations = citation_list if isinstance(citation_list, list) else []

    # citationList 的合法 index 集合（正整数），作为 reference 标记的匹配键。
    citation_index_set = {
        _provider_citation_no(item)
        for item in citations
        if isinstance(item, dict) and _provider_citation_no(item) is not None
    }
    # referenceList 的合法 index 集合，用于判断 citationList 是否有孤儿 index。
    reference_index_set = {
        _provider_citation_no(item)
        for item in references
        if isinstance(item, dict) and _provider_citation_no(item) is not None
    }

    result: list[dict[str, Any]] = []
    for item in references:
        if not isinstance(item, dict):
            continue
        ref_index = _provider_citation_no(item)
        is_citation = ref_index is not None and ref_index in citation_index_set
        result.append(_map_single_citation(item, is_citation=is_citation))

    # citationList 中 index 未在 referenceList 命中的项视为 provider 异常，丢弃并记录日志。
    for item in citations:
        if not isinstance(item, dict):
            continue
        cite_index = _provider_citation_no(item)
        if cite_index is None or cite_index in reference_index_set:
            continue
        logger.warning(
            "molizhishu citation dropped: index=%s not found in referenceList",
            cite_index,
        )
    return result


def _map_single_citation(item: dict[str, Any], *, is_citation: bool) -> dict[str, Any]:
    snippet = item.get("snippet") or item.get("summary")
    citation = {
        "url": _text_or_none(item.get("url")),
        "title": _text_or_none(item.get("title")),
        "snippet": _text_or_none(snippet),
        "quoted_text": _text_or_none(snippet),
        "source_type": None,
        "site_name": _text_or_none(item.get("siteName") or item.get("site")),
        "icon_url": _extract_icon_url(item),
        "is_citation": is_citation,
    }
    citation_no = _provider_citation_no(item)
    if citation_no is not None:
        citation["citation_no"] = citation_no
    return citation


def _provider_citation_no(item: dict[str, Any]) -> int | None:
    """保留模力指数来源的原始编号，供正文引用标记精确关联。"""
    value = item.get("index")
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    return None


def _resolve_mode(metadata: dict[str, Any], default_mode: str) -> str:
    for key in ("provider_mode", "molizhishu_mode"):
        value = _metadata_text(metadata, key)
        if value:
            return value
    return default_mode


def _resolve_screenshot(metadata: dict[str, Any]) -> int:
    value = metadata.get("provider_screenshot")
    if isinstance(value, bool):
        raise AdapterError(
            "provider_screenshot must be an integer 0, 1, or 2",
            category=ErrorCategory.INVALID_REQUEST,
        )
    if isinstance(value, int):
        if value not in (0, 1, 2):
            raise AdapterError(
                "provider_screenshot must be 0, 1, or 2",
                category=ErrorCategory.INVALID_REQUEST,
            )
        return value
    if isinstance(value, str) and value.strip().isdigit():
        parsed = int(value.strip())
        if parsed not in (0, 1, 2):
            raise AdapterError(
                "provider_screenshot must be 0, 1, or 2",
                category=ErrorCategory.INVALID_REQUEST,
            )
        return parsed
    return 0


def _metadata_text(metadata: dict[str, Any], key: str) -> str | None:
    value = metadata.get(key)
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _strip_callback_token_query(url: str) -> str:
    parsed = urlparse(url.strip())
    if not parsed.query:
        return url.strip()
    query = [
        (key, value)
        for key, value in parse_qsl(parsed.query, keep_blank_values=True)
        if key.lower() != "token"
    ]
    return urlunparse(
        (
            parsed.scheme,
            parsed.netloc,
            parsed.path,
            parsed.params,
            urlencode(query),
            "",
        )
    )


def _submit_context_fields(metadata: dict[str, Any] | None) -> dict[str, Any]:
    """从 metadata 提取提交上下文业务字段（监控词/别名/竞品）。

    字段口径以官方 submit-task 文档为准：
    - ``monitorKeywords``：单个非空字符串（目标品牌监控词）。
    - ``monitorKeywordAliases``：非空字符串数组（监控词别名）。
    - ``competitors``：``{name, aliases?}`` 对象数组（竞品词，name 非空）。

    上下文由 collection 层预构造并放在 ``MOLIZHISHU_SUBMIT_CONTEXT_METADATA_KEY``。
    空值省略（不发空数组/空串），忽略非法结构。官方规则：``competitors`` 依赖
    ``monitorKeywords``，无监控词时丢弃竞品与别名，避免 provider 因缺 ``monitorKeywords`` 拒绝。
    """
    if not isinstance(metadata, dict):
        return {}
    context = metadata.get(MOLIZHISHU_SUBMIT_CONTEXT_METADATA_KEY)
    if not isinstance(context, dict):
        return {}

    keyword = context.get("monitorKeywords")
    if not isinstance(keyword, str) or not keyword.strip():
        # 无监控词时不下发任何品牌分析字段（竞品依赖 monitorKeywords）。
        return {}

    fields: dict[str, Any] = {"monitorKeywords": keyword.strip()}

    aliases = context.get("monitorKeywordAliases")
    if isinstance(aliases, list):
        cleaned_aliases = [
            item.strip() for item in aliases if isinstance(item, str) and item.strip()
        ]
        if cleaned_aliases:
            fields["monitorKeywordAliases"] = cleaned_aliases

    competitors = context.get("competitors")
    if isinstance(competitors, list):
        cleaned_competitors: list[dict[str, Any]] = []
        for competitor in competitors:
            if not isinstance(competitor, dict):
                continue
            name = competitor.get("name")
            if not isinstance(name, str) or not name.strip():
                continue
            entry: dict[str, Any] = {"name": name.strip()}
            competitor_aliases = competitor.get("aliases")
            if isinstance(competitor_aliases, list):
                cleaned = [
                    item.strip()
                    for item in competitor_aliases
                    if isinstance(item, str) and item.strip()
                ]
                if cleaned:
                    entry["aliases"] = cleaned
            cleaned_competitors.append(entry)
        if cleaned_competitors:
            fields["competitors"] = cleaned_competitors

    return fields


def resolve_molizhishu_submit_callback(
    metadata: dict[str, Any],
) -> tuple[str, dict[str, str]] | None:
    """解析提交任务时的回调 URL 与 Header 鉴权（token 不放 query）。"""
    if not settings.MOLIZHISHU_CALLBACK_ENABLED:
        return None
    token = settings.MOLIZHISHU_CALLBACK_TOKEN.strip()
    if not token:
        return None
    callback_url = _metadata_text(metadata, "provider_callback_url")
    if not callback_url:
        base_url = settings.REPORT_PUBLIC_BASE_URL.strip()
        if not base_url:
            return None
        callback_url = f"{base_url.rstrip('/')}{MOLIZHISHU_CALLBACK_PATH}"
    callback_url = _strip_callback_token_query(callback_url)
    return callback_url, {CALLBACK_TOKEN_HEADER: token}


def _text_or_none(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def parse_molizhishu_callback_payload(
    payload: dict[str, Any],
) -> tuple[str, str, dict[str, Any]]:
    """从模力指数回调体解析 taskId、subTaskId 与子任务结果数据。"""
    if not isinstance(payload, dict):
        raise ValueError("callback payload must be an object")
    data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
    if not isinstance(data, dict):
        raise ValueError("callback payload missing result data")
    task_id = data.get("taskId")
    subtask_id = data.get("subTaskId")
    if not isinstance(task_id, str) or not task_id.strip():
        raise ValueError("callback payload missing taskId")
    if not isinstance(subtask_id, str) or not subtask_id.strip():
        raise ValueError("callback payload missing subTaskId")
    return task_id.strip(), subtask_id.strip(), data


def try_parse_molizhishu_batch_callback_payload(
    payload: dict[str, Any],
) -> tuple[str, list[dict[str, Any]]] | None:
    """解析 batch 回调：taskId + subTaskList（无顶层 subTaskId）。"""
    if not isinstance(payload, dict):
        return None
    data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
    if not isinstance(data, dict):
        return None
    if isinstance(data.get("subTaskId"), str) and data.get("subTaskId", "").strip():
        return None
    task_id = data.get("taskId")
    if not isinstance(task_id, str) or not task_id.strip():
        return None
    subtask_list = data.get("subTaskList")
    if not isinstance(subtask_list, list) or not subtask_list:
        return None
    normalized = [item for item in subtask_list if isinstance(item, dict)]
    if not normalized:
        return None
    return task_id.strip(), normalized


def extract_molizhishu_task_status_payload(status_data: dict[str, Any]) -> str | None:
    payload = status_data.get("data") if isinstance(status_data.get("data"), dict) else {}
    status = payload.get("status") if isinstance(payload, dict) else None
    return status.strip() if isinstance(status, str) and status.strip() else None


def platform_answer_from_molizhishu_result(
    result_data: dict[str, Any],
    *,
    model: str,
    subtask_id: str,
    raw_response: dict[str, Any] | None = None,
) -> PlatformAnswer:
    """将模力指数子任务结果归一化为 PlatformAnswer。"""
    envelope = {"data": result_data}
    text = _extract_answer_content(envelope)
    if not text.strip():
        raise AdapterError(
            "molizhishu callback returned empty answer",
            category=ErrorCategory.INVALID_REQUEST,
        )
    return PlatformAnswer(
        text=text,
        citations=_extract_citations(envelope),
        model=model,
        usage={},
        latency_ms=0,
        provider_request_id=subtask_id,
        raw_response=raw_response or {"result": envelope},
        page_screenshot_url=_extract_page_screenshot(envelope),
        provider_sentiment=_extract_provider_sentiment(envelope),
        provider_keyword_evaluations=_extract_provider_keyword_evaluations(envelope),
        reasoning_summary=_extract_reasoning_summary(envelope),
        reasoning_content=_extract_reasoning_content(envelope),
        provider_ranking=_extract_provider_ranking(envelope),
    )


def molizhishu_callback_result_status(result_data: dict[str, Any]) -> str | None:
    status = result_data.get("status")
    return status.strip() if isinstance(status, str) and status.strip() else None


def molizhishu_provider_lookup_filters(
    *,
    provider_task_id: str,
    provider_subtask_id: str,
    provider_mode: str | None = None,
) -> tuple:
    """构建 CollectionAttempt Provider 唯一键查询条件（供 find_attempt 复用）。"""
    from app.geo_monitoring.observation_models import CollectionAttempt

    filters = [
        CollectionAttempt.provider_task_id == provider_task_id,
        CollectionAttempt.provider_subtask_id == provider_subtask_id,
    ]
    if provider_mode is not None:
        filters.append(CollectionAttempt.provider_mode == provider_mode)
    return tuple(filters)


def get_available_models(
    *,
    url: str | None = None,
    timeout_seconds: float | None = None,
) -> list[dict[str, Any]]:
    """查询模力指数支持的模型列表（无需认证）。"""
    from app.core.exceptions import BusinessException

    resolved_url = (url or settings.MOLIZHISHU_MODELS_URL).strip()
    if not resolved_url:
        raise BusinessException(
            code=50210,
            message=MOLIZHISHU_MODELS_UNAVAILABLE_MESSAGE,
        )
    timeout = max(
        float(
            timeout_seconds
            if timeout_seconds is not None
            else settings.MOLIZHISHU_REQUEST_TIMEOUT_SECONDS
        ),
        1.0,
    )
    try:
        with httpx.Client(timeout=timeout) as client:
            response = client.get(resolved_url)
    except httpx.TimeoutException as exc:
        raise BusinessException(
            code=50210,
            message="模力指数模型列表请求超时，请稍后重试",
        ) from exc
    except httpx.RequestError as exc:
        raise BusinessException(
            code=50210,
            message=MOLIZHISHU_MODELS_UNAVAILABLE_MESSAGE,
        ) from exc

    try:
        data = response.json()
    except ValueError as exc:
        raise BusinessException(
            code=50210,
            message="模力指数模型列表返回无效响应",
        ) from exc
    if not isinstance(data, dict):
        raise BusinessException(
            code=50210,
            message="模力指数模型列表返回无效响应",
        )
    if response.status_code >= 400 or data.get("success") is not True or data.get("code") != 200:
        message = str(
            data.get("message") or data.get("msg") or MOLIZHISHU_MODELS_UNAVAILABLE_MESSAGE
        )
        raise BusinessException(code=50210, message=message)

    raw_items = data.get("data")
    if not isinstance(raw_items, list):
        raise BusinessException(
            code=50210,
            message="模力指数模型列表返回无效数据",
        )

    models: list[dict[str, Any]] = []
    for entry in raw_items:
        if not isinstance(entry, dict):
            continue
        model_code = entry.get("modelCode")
        model_name = entry.get("modelName")
        if not isinstance(model_code, str) or not model_code.strip():
            continue
        if not isinstance(model_name, str) or not model_name.strip():
            continue
        models.append(entry)
    return models
