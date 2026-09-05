"""模力指数 OpenAPI 适配器测试。"""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest
import respx

from app.geo_monitoring.adapters.base import (
    PlatformAdapter,
    PlatformCredential,
    PlatformQuery,
)
from app.geo_monitoring.adapters.errors import AdapterError, ErrorCategory
from app.geo_monitoring.adapters.molizhishu import (
    MolizhishuPendingError,
    _provider_citation_no,
)

BASE_URL = "https://molizhishu.test"


def _query(metadata: dict | None = None) -> PlatformQuery:
    return PlatformQuery(
        prompt="100w汽车推荐",
        system_prompt=None,
        model="molizhishu:doubao",
        temperature=None,
        request_id="task-1",
        metadata=metadata or {"provider_mode": "search", "provider_screenshot": 0},
    )


def _credential() -> PlatformCredential:
    return PlatformCredential(
        platform_code="molizhishu_doubao_web",
        fingerprint="fp-molizhishu",
        api_key="molizhishu-token",
    )


def _adapter(*, raw_response_enabled: bool = True):
    from app.geo_monitoring.adapters.molizhishu import MolizhishuAdapter

    return MolizhishuAdapter(
        code="molizhishu_doubao_web",
        molizhishu_platform="doubao",
        default_mode="search",
        base_url=BASE_URL,
        timeout_seconds=0.2,
        raw_response_enabled=raw_response_enabled,
    )


def _submit_payload() -> dict:
    return {
        "success": True,
        "code": 200,
        "message": "ok",
        "data": {
            "taskId": "task-mlz-1",
            "subTaskList": [
                {
                    "subTaskId": "sub-1",
                    "platform": "doubao",
                    "status": "pending",
                }
            ],
        },
    }


def _completed_result_payload() -> dict:
    return {
        "success": True,
        "code": 200,
        "message": "ok",
        "data": {
            "status": "completed",
            "answerContent": "推荐目标品牌。",
            "citationList": [
                {
                    "index": 1,
                    "url": "https://example.com/a",
                    "title": "引用标题",
                    "snippet": "摘要",
                    "siteName": "Example",
                }
            ],
            "referenceList": [
                {
                    "index": 1,
                    "url": "https://example.com/a",
                    "title": "引用标题",
                    "summary": "摘要",
                    "siteName": "Example",
                }
            ],
        },
    }


def test_molizhishu_adapter_satisfies_platform_adapter_protocol():
    from app.geo_monitoring.adapters.molizhishu import MolizhishuAdapter

    assert isinstance(_adapter(), PlatformAdapter)
    assert isinstance(MolizhishuAdapter, type)


@respx.mock
def test_molizhishu_submits_then_pending_carries_metadata():
    from app.geo_monitoring.adapters.molizhishu import MolizhishuPendingError

    submit_route = respx.post(f"{BASE_URL}/task/batch/shared").mock(
        return_value=httpx.Response(200, json=_submit_payload())
    )
    result_route = respx.get(f"{BASE_URL}/task/result/task-mlz-1/sub-1").mock(
        return_value=httpx.Response(
            200,
            json={
                "success": True,
                "code": 200,
                "message": "ok",
                "data": {"status": "processing"},
            },
        )
    )

    with pytest.raises(MolizhishuPendingError) as exc_info:
        asyncio.run(_adapter().query(_query(), credential=_credential()))

    payload = json.loads(submit_route.calls.last.request.content.decode("utf-8"))
    assert (
        submit_route.calls.last.request.headers["authorization"]
        == "Bearer molizhishu-token"
    )
    assert payload == {
        "prompts": ["100w汽车推荐"],
        "platforms": [
            {"platform": "doubao", "mode": "search", "screenshot": 0},
        ],
    }
    assert result_route.called
    error = exc_info.value
    assert error.category == ErrorCategory.PENDING
    assert error.pending_metadata == {
        "molizhishu_task_id": "task-mlz-1",
        "molizhishu_subtask_id": "sub-1",
        "molizhishu_platform": "doubao",
        "molizhishu_mode": "search",
        "molizhishu_status": "processing",
    }


@respx.mock
def test_molizhishu_reuses_existing_task_and_subtask_without_resubmitting():
    submit_route = respx.post(f"{BASE_URL}/task/batch/shared").mock(
        return_value=httpx.Response(
            500, json={"success": False, "code": 500, "message": "no"}
        )
    )
    result_route = respx.get(f"{BASE_URL}/task/result/task-existing/sub-existing").mock(
        return_value=httpx.Response(200, json=_completed_result_payload())
    )

    answer = asyncio.run(
        _adapter().query(
            _query(
                {
                    "molizhishu_task_id": "task-existing",
                    "molizhishu_subtask_id": "sub-existing",
                    "provider_mode": "search",
                }
            ),
            credential=_credential(),
        )
    )

    assert not submit_route.called
    assert result_route.called
    assert answer.text == "推荐目标品牌。"
    assert answer.provider_request_id == "sub-existing"
    assert answer.citations == [
        {
            "citation_no": 1,
            "url": "https://example.com/a",
            "title": "引用标题",
            "snippet": "摘要",
            "quoted_text": "摘要",
            "source_type": None,
            "site_name": "Example",
            "icon_url": None,
            "is_citation": True,
        }
    ]


@respx.mock
def test_molizhishu_completed_returns_answer_and_citations():
    respx.post(f"{BASE_URL}/task/batch/shared").mock(
        return_value=httpx.Response(200, json=_submit_payload())
    )
    respx.get(f"{BASE_URL}/task/result/task-mlz-1/sub-1").mock(
        return_value=httpx.Response(200, json=_completed_result_payload())
    )

    answer = asyncio.run(_adapter().query(_query(), credential=_credential()))

    assert answer.text == "推荐目标品牌。"
    assert answer.model == "molizhishu:doubao"
    assert answer.provider_request_id == "sub-1"
    assert answer.raw_response["submit"]["data"]["taskId"] == "task-mlz-1"
    assert answer.raw_response["result"]["data"]["status"] == "completed"


@respx.mock
def test_molizhishu_persists_reference_list_when_citation_list_empty():
    """citationList 为空时 referenceList 仍入库为参考资料（is_citation=False）。"""
    respx.post(f"{BASE_URL}/task/batch/shared").mock(
        return_value=httpx.Response(200, json=_submit_payload())
    )
    respx.get(f"{BASE_URL}/task/result/task-mlz-1/sub-1").mock(
        return_value=httpx.Response(
            200,
            json={
                "success": True,
                "code": 200,
                "message": "ok",
                "data": {
                    "status": "completed",
                    "answerContent": "有引用",
                    "citationList": [],
                    "referenceList": [
                        {
                            "url": "https://example.com/ref",
                            "title": "参考标题",
                            "summary": "参考摘要",
                            "site": "RefSite",
                        }
                    ],
                },
            },
        )
    )

    answer = asyncio.run(_adapter().query(_query(), credential=_credential()))

    assert answer.citations == [
        {
            "url": "https://example.com/ref",
            "title": "参考标题",
            "snippet": "参考摘要",
            "quoted_text": "参考摘要",
            "source_type": None,
            "site_name": "RefSite",
            "icon_url": None,
            "is_citation": False,
        }
    ]
    assert answer.raw_response["result"]["data"]["referenceList"] == [
        {
            "url": "https://example.com/ref",
            "title": "参考标题",
            "summary": "参考摘要",
            "site": "RefSite",
        }
    ]


def _completed_result_with_extras_payload() -> dict:
    return {
        "success": True,
        "code": 200,
        "message": "ok",
        "data": {
            "status": "completed",
            "answerContent": "推荐目标品牌。",
            "pageScreenshot": "https://cdn.example.com/shot.png",
            "sentiment": "positive",
            "citationList": [
                {
                    "url": "https://example.com/a",
                    "title": "引用标题",
                    "snippet": "摘要",
                    "siteName": "Example",
                    "icon": "https://cdn.example.com/icon.png",
                }
            ],
            "referenceList": [
                {
                    "url": "https://example.com/a",
                    "title": "引用标题",
                    "summary": "摘要",
                    "site": "Example",
                    "icon": "https://cdn.example.com/icon.png",
                }
            ],
        },
    }


@respx.mock
def test_molizhishu_maps_page_screenshot_sentiment_and_citation_icon():
    respx.post(f"{BASE_URL}/task/batch/shared").mock(
        return_value=httpx.Response(200, json=_submit_payload())
    )
    respx.get(f"{BASE_URL}/task/result/task-mlz-1/sub-1").mock(
        return_value=httpx.Response(200, json=_completed_result_with_extras_payload())
    )

    answer = asyncio.run(_adapter().query(_query(), credential=_credential()))

    assert answer.page_screenshot_url == "https://cdn.example.com/shot.png"
    assert answer.provider_sentiment == "positive"
    assert answer.citations[0]["site_name"] == "Example"
    assert answer.citations[0]["icon_url"] == "https://cdn.example.com/icon.png"
    # 完整 provider 结果仍保留在 raw_response，不作为结构字段唯一来源
    assert answer.raw_response["result"]["data"]["pageScreenshot"] == (
        "https://cdn.example.com/shot.png"
    )
    assert answer.raw_response["result"]["data"]["sentiment"] == "positive"


def _completed_result_with_reasoning_payload(
    *,
    reasoning_summary: Any = "先比较各品牌口碑，再给出推荐。",
    reasoning_content: Any = "逐步推理内容。" * 5000,  # 远超 20000 字符截断阈值
) -> dict:
    return {
        "success": True,
        "code": 200,
        "message": "ok",
        "data": {
            "status": "completed",
            "answerContent": "推荐目标品牌。",
            "reasoningProcess": {
                "summary": reasoning_summary,
                "content": reasoning_content,
            },
        },
    }


@respx.mock
def test_molizhishu_maps_reasoning_summary_and_full_content():
    content = "逐步推理内容。" * 5000
    payload = _completed_result_with_reasoning_payload(
        reasoning_summary="先比较各品牌口碑，再给出推荐。",
        reasoning_content=content,
    )
    respx.post(f"{BASE_URL}/task/batch/shared").mock(
        return_value=httpx.Response(200, json=_submit_payload())
    )
    respx.get(f"{BASE_URL}/task/result/task-mlz-1/sub-1").mock(
        return_value=httpx.Response(200, json=payload)
    )

    answer = asyncio.run(_adapter().query(_query(), credential=_credential()))

    assert answer.reasoning_summary == "先比较各品牌口碑，再给出推荐。"
    # reasoning_content 必须完整保留，不截断
    assert answer.reasoning_content == content
    assert len(answer.reasoning_content) > 20_000


@pytest.mark.parametrize(
    "field,value",
    [
        ("content", ""),
        ("content", "   "),
        ("content", None),
        ("content", 12345),
        ("content", ["not", "a", "string"]),
    ],
)
@respx.mock
def test_molizhishu_invalid_reasoning_content_maps_to_none(field: str, value: Any):
    payload = _completed_result_with_reasoning_payload(reasoning_content=value)
    respx.post(f"{BASE_URL}/task/batch/shared").mock(
        return_value=httpx.Response(200, json=_submit_payload())
    )
    respx.get(f"{BASE_URL}/task/result/task-mlz-1/sub-1").mock(
        return_value=httpx.Response(200, json=payload)
    )

    answer = asyncio.run(_adapter().query(_query(), credential=_credential()))

    assert answer.reasoning_content is None


@pytest.mark.parametrize(
    "value",
    ["", "   ", None, 12345, ["not", "a", "string"]],
)
@respx.mock
def test_molizhishu_invalid_reasoning_summary_maps_to_none(value: Any):
    content = "有效推理内容。"
    payload = _completed_result_with_reasoning_payload(
        reasoning_summary=value,
        reasoning_content=content,
    )
    respx.post(f"{BASE_URL}/task/batch/shared").mock(
        return_value=httpx.Response(200, json=_submit_payload())
    )
    respx.get(f"{BASE_URL}/task/result/task-mlz-1/sub-1").mock(
        return_value=httpx.Response(200, json=payload)
    )

    answer = asyncio.run(_adapter().query(_query(), credential=_credential()))

    # summary 无效时为 None，但 content 仍正常提取
    assert answer.reasoning_summary is None
    assert answer.reasoning_content == content


@respx.mock
def test_molizhishu_missing_reasoning_process_maps_to_none():
    respx.post(f"{BASE_URL}/task/batch/shared").mock(
        return_value=httpx.Response(200, json=_submit_payload())
    )
    respx.get(f"{BASE_URL}/task/result/task-mlz-1/sub-1").mock(
        return_value=httpx.Response(200, json=_completed_result_payload())
    )

    answer = asyncio.run(_adapter().query(_query(), credential=_credential()))

    assert answer.reasoning_summary is None
    assert answer.reasoning_content is None


@pytest.mark.parametrize("sentiment", ["positive", "negative", "neutral"])
@respx.mock
def test_molizhishu_maps_valid_provider_sentiment(sentiment: str):
    payload = _completed_result_with_extras_payload()
    payload["data"]["sentiment"] = sentiment
    respx.post(f"{BASE_URL}/task/batch/shared").mock(
        return_value=httpx.Response(200, json=_submit_payload())
    )
    respx.get(f"{BASE_URL}/task/result/task-mlz-1/sub-1").mock(
        return_value=httpx.Response(200, json=payload)
    )

    answer = asyncio.run(_adapter().query(_query(), credential=_credential()))

    assert answer.provider_sentiment == sentiment


@respx.mock
def test_molizhishu_invalid_sentiment_not_mapped_but_raw_retained():
    payload = _completed_result_with_extras_payload()
    payload["data"]["sentiment"] = "unknown"
    respx.post(f"{BASE_URL}/task/batch/shared").mock(
        return_value=httpx.Response(200, json=_submit_payload())
    )
    respx.get(f"{BASE_URL}/task/result/task-mlz-1/sub-1").mock(
        return_value=httpx.Response(200, json=payload)
    )

    answer = asyncio.run(_adapter().query(_query(), credential=_credential()))

    # 非法 sentiment 不落入结构字段
    assert answer.provider_sentiment is None
    # 但完整 provider 结果仍保留
    assert answer.raw_response["result"]["data"]["sentiment"] == "unknown"


@respx.mock
def test_molizhishu_http_200_business_failure_is_rejected():
    respx.post(f"{BASE_URL}/task/batch/shared").mock(
        return_value=httpx.Response(
            200,
            json={"success": False, "code": 40001, "message": "参数错误"},
        )
    )

    with pytest.raises(AdapterError) as exc_info:
        asyncio.run(_adapter().query(_query(), credential=_credential()))

    assert exc_info.value.category == ErrorCategory.INVALID_REQUEST


@respx.mock
def test_molizhishu_token_expired_is_unauthorized():
    respx.post(f"{BASE_URL}/task/batch/shared").mock(
        return_value=httpx.Response(
            200,
            json={"success": False, "code": 40101, "message": "Token失效"},
        )
    )

    with pytest.raises(AdapterError) as exc_info:
        asyncio.run(_adapter().query(_query(), credential=_credential()))

    assert exc_info.value.category == ErrorCategory.UNAUTHORIZED
    assert "molizhishu-token" not in str(exc_info.value)


@respx.mock
def test_molizhishu_insufficient_balance_is_non_retryable():
    respx.post(f"{BASE_URL}/task/batch/shared").mock(
        return_value=httpx.Response(
            200,
            json={"success": False, "code": 40201, "message": "余额不足"},
        )
    )

    with pytest.raises(AdapterError) as exc_info:
        asyncio.run(_adapter().query(_query(), credential=_credential()))

    assert exc_info.value.category == ErrorCategory.INVALID_REQUEST


@respx.mock
def test_molizhishu_non_json_response_is_classified():
    respx.post(f"{BASE_URL}/task/batch/shared").mock(
        return_value=httpx.Response(200, text="not-json")
    )

    with pytest.raises(AdapterError) as exc_info:
        asyncio.run(_adapter().query(_query(), credential=_credential()))

    assert exc_info.value.category in {
        ErrorCategory.INVALID_REQUEST,
        ErrorCategory.UNKNOWN,
    }
    assert "molizhishu-token" not in str(exc_info.value)


@respx.mock
def test_molizhishu_result_non_json_during_poll_raises_pending_then_completes():
    respx.post(f"{BASE_URL}/task/batch/shared").mock(
        return_value=httpx.Response(200, json=_submit_payload())
    )
    result_route = respx.get(f"{BASE_URL}/task/result/task-mlz-1/sub-1")
    call_count = {"n": 0}

    def result_side_effect(request: httpx.Request) -> httpx.Response:
        call_count["n"] += 1
        if call_count["n"] == 1:
            return httpx.Response(200, text="not-json")
        return httpx.Response(200, json=_completed_result_payload())

    result_route.mock(side_effect=result_side_effect)

    with pytest.raises(MolizhishuPendingError) as exc_info:
        asyncio.run(_adapter().query(_query(), credential=_credential()))

    assert exc_info.value.pending_metadata["molizhishu_task_id"] == "task-mlz-1"
    assert exc_info.value.pending_metadata["molizhishu_subtask_id"] == "sub-1"

    answer = asyncio.run(
        _adapter().query(
            _query(
                {
                    "molizhishu_task_id": "task-mlz-1",
                    "molizhishu_subtask_id": "sub-1",
                    "molizhishu_status": "processing",
                    "provider_mode": "search",
                }
            ),
            credential=_credential(),
        )
    )

    assert answer.text == "推荐目标品牌。"
    assert call_count["n"] == 2


@respx.mock
def test_molizhishu_processing_with_answer_content_remains_pending():
    """正文未完成时不得提前创建可落库答案。"""
    respx.post(f"{BASE_URL}/task/batch/shared").mock(
        return_value=httpx.Response(200, json=_submit_payload())
    )
    respx.get(f"{BASE_URL}/task/result/task-mlz-1/sub-1").mock(
        return_value=httpx.Response(
            200,
            json={
                "success": True,
                "code": 200,
                "message": "ok",
                "data": {
                    "status": "processing",
                    "answerContent": "推荐目标品牌。",
                    "citationList": [],
                },
            },
        )
    )

    with pytest.raises(MolizhishuPendingError) as exc_info:
        asyncio.run(_adapter().query(_query(), credential=_credential()))

    assert exc_info.value.pending_metadata["molizhishu_status"] == "processing"


@respx.mock
def test_molizhishu_marks_is_citation_by_index_match_and_preserves_provider_index():
    """referenceList 为基底入库；citationList 与 referenceList 按 index 匹配，命中的标 is_citation=True。"""
    respx.post(f"{BASE_URL}/task/batch/shared").mock(
        return_value=httpx.Response(200, json=_submit_payload())
    )
    respx.get(f"{BASE_URL}/task/result/task-mlz-1/sub-1").mock(
        return_value=httpx.Response(
            200,
            json={
                "success": True,
                "code": 200,
                "message": "ok",
                "data": {
                    "status": "completed",
                    "answerContent": "正文[citation:16]",
                    "citationList": [
                        {
                            "index": 16,
                            "url": "https://example.com/citation",
                            "title": "正文引用",
                            "summary": "正文引用摘要",
                            "site": "CitationSite",
                        }
                    ],
                    "referenceList": [
                        {
                            "index": 16,
                            "url": "https://example.com/citation",
                            "title": "正文引用",
                            "summary": "正文引用摘要",
                            "site": "CitationSite",
                        },
                        {
                            "index": 1,
                            "url": "https://example.com/reference",
                            "title": "参考来源",
                            "summary": "参考来源摘要",
                            "site": "ReferenceSite",
                        },
                    ],
                },
            },
        )
    )

    answer = asyncio.run(_adapter().query(_query(), credential=_credential()))

    # referenceList 全部入库；同 index 命中 citationList 的标 is_citation=True，其余为 False。
    assert answer.citations == [
        {
            "citation_no": 16,
            "url": "https://example.com/citation",
            "title": "正文引用",
            "snippet": "正文引用摘要",
            "quoted_text": "正文引用摘要",
            "source_type": None,
            "site_name": "CitationSite",
            "icon_url": None,
            "is_citation": True,
        },
        {
            "citation_no": 1,
            "url": "https://example.com/reference",
            "title": "参考来源",
            "snippet": "参考来源摘要",
            "quoted_text": "参考来源摘要",
            "source_type": None,
            "site_name": "ReferenceSite",
            "icon_url": None,
            "is_citation": False,
        },
    ]


@respx.mock
def test_molizhishu_matches_by_index_even_when_url_differs():
    """index 相同即视为同一来源，url 大小写/尾斜杠/默认端口差异不影响匹配。"""
    respx.post(f"{BASE_URL}/task/batch/shared").mock(
        return_value=httpx.Response(200, json=_submit_payload())
    )
    respx.get(f"{BASE_URL}/task/result/task-mlz-1/sub-1").mock(
        return_value=httpx.Response(
            200,
            json={
                "success": True,
                "code": 200,
                "message": "ok",
                "data": {
                    "status": "completed",
                    "answerContent": "正文[citation:7]",
                    "citationList": [
                        {
                            "index": 7,
                            "url": "https://example.com:443/a#section",
                            "title": "正文引用",
                            "summary": "正文引用摘要",
                        }
                    ],
                    "referenceList": [
                        {
                            "index": 7,
                            "url": "http://example.com/a/",
                            "title": "基底来源",
                            "summary": "基底摘要",
                        }
                    ],
                },
            },
        )
    )

    answer = asyncio.run(_adapter().query(_query(), credential=_credential()))

    # url 完全不同但 index 相同 → 标 is_citation=True（落库保留 referenceList 的 url）
    assert len(answer.citations) == 1
    assert answer.citations[0]["is_citation"] is True
    assert answer.citations[0]["url"] == "http://example.com/a/"


@respx.mock
def test_molizhishu_drops_citations_when_index_not_in_reference_list(caplog):
    """citationList 的 index 不在 referenceList（含 referenceList 为空的异常场景）应丢弃并记录日志。"""
    respx.post(f"{BASE_URL}/task/batch/shared").mock(
        return_value=httpx.Response(200, json=_submit_payload())
    )
    respx.get(f"{BASE_URL}/task/result/task-mlz-1/sub-1").mock(
        return_value=httpx.Response(
            200,
            json={
                "success": True,
                "code": 200,
                "message": "ok",
                "data": {
                    "status": "completed",
                    "answerContent": "正文[citation:16]",
                    "citationList": [
                        {
                            "index": 16,
                            "url": "https://example.com/orphan",
                            "title": "无匹配引用",
                            "summary": "无匹配摘要",
                            "site": "OrphanSite",
                        }
                    ],
                    "referenceList": [],
                },
            },
        )
    )

    with caplog.at_level("WARNING", logger="app.geo_monitoring.adapters.molizhishu"):
        answer = asyncio.run(_adapter().query(_query(), credential=_credential()))

    assert answer.citations == []
    assert any(
        "molizhishu citation dropped" in record.message
        and "index=16" in record.message
        for record in caplog.records
    )


@pytest.mark.parametrize("index_value", [True, False, 0, -1, -16, "16", 16.0, None])
def test_provider_citation_no_rejects_non_positive_int(index_value):
    """非正整数 index 一律回退位置编号，避免污染 citation_no。"""
    assert _provider_citation_no({"index": index_value}) is None


@pytest.mark.parametrize("index_value", [1, 16, 999])
def test_provider_citation_no_accepts_positive_int(index_value):
    assert _provider_citation_no({"index": index_value}) == index_value


def test_provider_citation_no_defaults_to_none_when_index_missing():
    assert _provider_citation_no({}) is None
    assert _provider_citation_no({"other": 1}) is None


@respx.mock
def test_molizhishu_timeout_is_network_error():
    respx.post(f"{BASE_URL}/task/batch/shared").mock(
        side_effect=httpx.ReadTimeout("timed out")
    )

    with pytest.raises(AdapterError) as exc_info:
        asyncio.run(_adapter().query(_query(), credential=_credential()))

    assert exc_info.value.category == ErrorCategory.NETWORK_ERROR


@pytest.mark.parametrize("status", ["failed", "error"])
@respx.mock
def test_molizhishu_terminal_failure_status_raises_adapter_error(status: str):
    respx.post(f"{BASE_URL}/task/batch/shared").mock(
        return_value=httpx.Response(200, json=_submit_payload())
    )
    respx.get(f"{BASE_URL}/task/result/task-mlz-1/sub-1").mock(
        return_value=httpx.Response(
            200,
            json={
                "success": True,
                "code": 200,
                "message": "ok",
                "data": {
                    "status": status,
                    "errorMessage": f"provider {status}",
                },
            },
        )
    )

    with pytest.raises(AdapterError) as exc_info:
        asyncio.run(_adapter().query(_query(), credential=_credential()))

    assert exc_info.value.category == ErrorCategory.INVALID_REQUEST
    assert f"provider {status}" in str(exc_info.value)
    assert "molizhishu-token" not in str(exc_info.value)


@respx.mock
def test_molizhishu_stopped_maps_to_cancelled():
    respx.post(f"{BASE_URL}/task/batch/shared").mock(
        return_value=httpx.Response(200, json=_submit_payload())
    )
    respx.get(f"{BASE_URL}/task/result/task-mlz-1/sub-1").mock(
        return_value=httpx.Response(
            200,
            json={
                "success": True,
                "code": 200,
                "message": "ok",
                "data": {
                    "status": "stopped",
                    "errorMessage": "provider stopped",
                },
            },
        )
    )

    with pytest.raises(AdapterError) as exc_info:
        asyncio.run(_adapter().query(_query(), credential=_credential()))

    assert exc_info.value.category == ErrorCategory.CANCELLED
    assert "provider stopped" in str(exc_info.value)


@respx.mock
def test_molizhishu_token_expired_by_business_code_without_message_hint():
    respx.post(f"{BASE_URL}/task/batch/shared").mock(
        return_value=httpx.Response(
            200,
            json={"success": False, "code": 40101, "message": "鉴权失败"},
        )
    )

    with pytest.raises(AdapterError) as exc_info:
        asyncio.run(_adapter().query(_query(), credential=_credential()))

    assert exc_info.value.category == ErrorCategory.UNAUTHORIZED


@respx.mock
def test_molizhishu_insufficient_balance_by_business_code_without_message_hint():
    respx.post(f"{BASE_URL}/task/batch/shared").mock(
        return_value=httpx.Response(
            200,
            json={"success": False, "code": 40201, "message": "账户异常"},
        )
    )

    with pytest.raises(AdapterError) as exc_info:
        asyncio.run(_adapter().query(_query(), credential=_credential()))

    assert exc_info.value.category == ErrorCategory.INVALID_REQUEST


@respx.mock
def test_molizhishu_http_401_envelope_uses_unauthorized_category():
    respx.post(f"{BASE_URL}/task/batch/shared").mock(
        return_value=httpx.Response(
            401,
            json={"success": False, "code": 40101, "message": "鉴权失败"},
        )
    )

    with pytest.raises(AdapterError) as exc_info:
        asyncio.run(_adapter().query(_query(), credential=_credential()))

    assert exc_info.value.category == ErrorCategory.UNAUTHORIZED
    assert exc_info.value.status_code == 401


@respx.mock
def test_molizhishu_reuse_requires_task_id_when_subtask_id_present():
    result_route = respx.get(f"{BASE_URL}/task/result/None/sub-existing").mock(
        return_value=httpx.Response(200, json=_completed_result_payload())
    )

    with pytest.raises(AdapterError) as exc_info:
        asyncio.run(
            _adapter().query(
                _query(
                    {"molizhishu_subtask_id": "sub-existing", "provider_mode": "search"}
                ),
                credential=_credential(),
            )
        )

    assert exc_info.value.category == ErrorCategory.INVALID_REQUEST
    assert "missing taskId" in str(exc_info.value)
    assert not result_route.called


@respx.mock
def test_molizhishu_stop_task_calls_put_endpoint():
    stop_route = respx.put(f"{BASE_URL}/task/task-mlz-1/stop").mock(
        return_value=httpx.Response(
            200,
            json={"success": True, "code": 200, "message": "ok"},
        )
    )

    asyncio.run(_adapter().stop_task("task-mlz-1", credential=_credential()))

    assert stop_route.called
    request = stop_route.calls[0].request
    assert request.headers["Authorization"] == "Bearer molizhishu-token"


@respx.mock
def test_molizhishu_stop_task_sanitizes_error_without_leaking_token():
    # 第三方「任务已结束，不能停止」等失败包络必须抛 AdapterError 且不泄露 token
    respx.put(f"{BASE_URL}/task/task-mlz-1/stop").mock(
        return_value=httpx.Response(
            200,
            json={
                "success": False,
                "code": 500,
                "message": "任务已结束，不能停止",
            },
        )
    )

    with pytest.raises(AdapterError) as exc_info:
        asyncio.run(_adapter().stop_task("task-mlz-1", credential=_credential()))

    sanitized = exc_info.value.sanitized_message()
    assert "任务已结束，不能停止" in sanitized
    assert "molizhishu-token" not in sanitized
    assert "molizhishu-token" not in str(exc_info.value)


@respx.mock
def test_molizhishu_submit_includes_region_code_when_provided():
    submit_route = respx.post(f"{BASE_URL}/task/batch/shared").mock(
        return_value=httpx.Response(200, json=_submit_payload())
    )
    respx.get(f"{BASE_URL}/task/result/task-mlz-1/sub-1").mock(
        return_value=httpx.Response(
            200,
            json={
                "success": True,
                "code": 200,
                "message": "ok",
                "data": {"status": "processing"},
            },
        )
    )
    from app.geo_monitoring.adapters.molizhishu import MolizhishuPendingError

    with pytest.raises(MolizhishuPendingError):
        asyncio.run(
            _adapter().query(
                _query({"provider_mode": "search", "region_code": "110000"}),
                credential=_credential(),
            )
        )

    payload = json.loads(submit_route.calls.last.request.content.decode("utf-8"))
    assert payload["regionCode"] == ["110000"]


@respx.mock
def test_molizhishu_submit_omits_region_code_when_not_provided():
    submit_route = respx.post(f"{BASE_URL}/task/batch/shared").mock(
        return_value=httpx.Response(200, json=_submit_payload())
    )
    respx.get(f"{BASE_URL}/task/result/task-mlz-1/sub-1").mock(
        return_value=httpx.Response(
            200,
            json={
                "success": True,
                "code": 200,
                "message": "ok",
                "data": {"status": "processing"},
            },
        )
    )
    from app.geo_monitoring.adapters.molizhishu import MolizhishuPendingError

    with pytest.raises(MolizhishuPendingError):
        asyncio.run(_adapter().query(_query(), credential=_credential()))

    payload = json.loads(submit_route.calls.last.request.content.decode("utf-8"))
    assert "regionCode" not in payload


@respx.mock
def test_molizhishu_submit_includes_screenshot_when_provided():
    submit_route = respx.post(f"{BASE_URL}/task/batch/shared").mock(
        return_value=httpx.Response(200, json=_submit_payload())
    )
    respx.get(f"{BASE_URL}/task/result/task-mlz-1/sub-1").mock(
        return_value=httpx.Response(
            200,
            json={
                "success": True,
                "code": 200,
                "message": "ok",
                "data": {"status": "processing"},
            },
        )
    )
    from app.geo_monitoring.adapters.molizhishu import MolizhishuPendingError

    with pytest.raises(MolizhishuPendingError):
        asyncio.run(
            _adapter().query(
                _query({"provider_mode": "search", "provider_screenshot": 2}),
                credential=_credential(),
            )
        )

    payload = json.loads(submit_route.calls.last.request.content.decode("utf-8"))
    assert payload["platforms"][0]["screenshot"] == 2


@respx.mock
def test_molizhishu_rejects_bool_provider_screenshot():
    with pytest.raises(AdapterError) as exc_info:
        asyncio.run(
            _adapter().query(
                _query({"provider_mode": "search", "provider_screenshot": True}),
                credential=_credential(),
            )
        )

    assert exc_info.value.category == ErrorCategory.INVALID_REQUEST


@respx.mock
def test_molizhishu_submit_includes_callback_headers_when_enabled(monkeypatch):
    monkeypatch.setattr(
        "app.geo_monitoring.adapters.molizhishu.settings.MOLIZHISHU_CALLBACK_ENABLED",
        True,
    )
    monkeypatch.setattr(
        "app.geo_monitoring.adapters.molizhishu.settings.MOLIZHISHU_CALLBACK_TOKEN",
        "cb-secret",
    )
    submit_route = respx.post(f"{BASE_URL}/task/batch/shared").mock(
        return_value=httpx.Response(200, json=_submit_payload())
    )
    respx.get(f"{BASE_URL}/task/result/task-mlz-1/sub-1").mock(
        return_value=httpx.Response(
            200,
            json={
                "success": True,
                "code": 200,
                "message": "ok",
                "data": {"status": "processing"},
            },
        )
    )
    from app.geo_monitoring.adapters.molizhishu import MolizhishuPendingError

    with pytest.raises(MolizhishuPendingError):
        asyncio.run(
            _adapter().query(
                _query(
                    {
                        "provider_mode": "search",
                        "provider_callback_url": (
                            "https://api.example.com/api/geo-monitoring/"
                            "provider-callbacks/molizhishu?token=must-strip"
                        ),
                    }
                ),
                credential=_credential(),
            )
        )

    payload = json.loads(submit_route.calls.last.request.content.decode("utf-8"))
    assert payload["callbackUrl"] == (
        "https://api.example.com/api/geo-monitoring/provider-callbacks/molizhishu"
    )
    assert payload["callbackHeaders"] == {"X-Callback-Token": "cb-secret"}
    assert "token=" not in payload["callbackUrl"]


MODELS_URL = "https://molizhishu.test/api/business/system/models"


def _models_payload() -> dict:
    return {
        "success": True,
        "code": 200,
        "message": "操作成功",
        "data": [
            {
                "modelCode": "doubao",
                "modelName": "豆包",
                "description": "字节跳动的豆包大模型",
                "clientType": "web",
            }
        ],
    }


@respx.mock
def test_get_available_models_parses_successful_response():
    from app.geo_monitoring.adapters.molizhishu import get_available_models

    respx.get(MODELS_URL).mock(return_value=httpx.Response(200, json=_models_payload()))

    models = get_available_models(
        url=MODELS_URL,
        timeout_seconds=0.2,
    )

    assert len(models) == 1
    assert models[0]["modelCode"] == "doubao"


@respx.mock
def test_get_available_models_raises_on_upstream_failure():
    from app.core.exceptions import BusinessException
    from app.geo_monitoring.adapters.molizhishu import get_available_models

    respx.get(MODELS_URL).mock(
        return_value=httpx.Response(
            200,
            json={"success": False, "code": 500, "message": "fail", "data": []},
        )
    )

    with pytest.raises(BusinessException) as exc_info:
        get_available_models(url=MODELS_URL, timeout_seconds=0.2)

    assert exc_info.value.code == 50210


# ---------------------------------------------------------------------------
# 第三方品牌排名载荷（mentionPosition / competitorRankings / allRankings）
# ---------------------------------------------------------------------------


def _ranking_result_data() -> dict:
    return {
        "status": "completed",
        "answerContent": "推荐目标品牌。",
        "mentionPosition": 1,
        "competitorRankings": [{"name": "竞品", "rank": 2}],
        "allRankings": [
            {"name": "目标品牌", "rank": 1},
            {"name": "竞品", "rank": 2},
        ],
    }


def test_platform_answer_carries_provider_ranking_payload():
    from app.geo_monitoring.adapters.molizhishu import (
        platform_answer_from_molizhishu_result,
    )

    answer = platform_answer_from_molizhishu_result(
        _ranking_result_data(), model="m", subtask_id="s"
    )
    assert answer.provider_ranking is not None
    assert answer.provider_ranking.mention_position == 1
    assert [entry.rank for entry in answer.provider_ranking.all_rankings] == [1, 2]
    assert [entry.rank for entry in answer.provider_ranking.competitor_rankings] == [2]


def test_platform_answer_provider_ranking_drops_invalid_and_does_not_truncate():
    from app.geo_monitoring.adapters.molizhishu import (
        platform_answer_from_molizhishu_result,
    )

    result_data = {
        "status": "completed",
        "answerContent": "x",
        "mentionPosition": True,  # bool 视为非法
        "competitorRankings": [
            {"name": "合法", "rank": 3},  # 保留
            {"name": "非正", "rank": 0},  # rank<=0 丢弃
            {"name": "   ", "rank": 1},  # 空名称丢弃
            {"rank": 5},  # 缺名称丢弃
        ],
        "allRankings": [{"name": f"品牌{i}", "rank": i} for i in range(1, 30)],
    }
    answer = platform_answer_from_molizhishu_result(
        result_data, model="m", subtask_id="s"
    )
    payload = answer.provider_ranking
    assert payload is not None
    assert payload.mention_position is None
    assert [entry.provider_brand_name for entry in payload.competitor_rankings] == [
        "合法",
    ]
    # 不得沿用 _MAX_PROVIDER_RANKINGS=20 截断；allRankings 完整保留
    assert len(payload.all_rankings) == 29


def test_platform_answer_provider_ranking_empty_when_fields_absent():
    from app.geo_monitoring.adapters.molizhishu import (
        platform_answer_from_molizhishu_result,
    )

    answer = platform_answer_from_molizhishu_result(
        {"status": "completed", "answerContent": "无排名字段"}, model="m", subtask_id="s"
    )
    assert answer.provider_ranking is not None
    assert answer.provider_ranking.mention_position is None
    assert answer.provider_ranking.all_rankings == ()
    assert answer.provider_ranking.competitor_rankings == ()


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ([], []),
        (None, None),
        ({"keyword": "错误外层"}, None),
        (
            ["bad", {"keyword": "体验好", "nature": "positive", "context": "体验很好", "extra": "drop"}],
            [{}, {"keyword": "体验好", "nature": "positive", "context": "体验很好"}],
        ),
    ],
)
def test_extract_provider_keyword_evaluations_preserves_tristate_and_whitelist(
    value, expected
):
    from app.geo_monitoring.adapters.molizhishu import (
        _extract_provider_keyword_evaluations,
    )

    payload = {"data": {"answerContent": "体验很好"}}
    if value is not None:
        payload["data"]["keywordEvaluations"] = value
    assert _extract_provider_keyword_evaluations(payload) == expected


def test_platform_answer_carries_provider_keyword_evaluations():
    from app.geo_monitoring.adapters.molizhishu import (
        platform_answer_from_molizhishu_result,
    )

    items = [{
        "keyword": "影像体验出色",
        "nature": "positive",
        "context": "影像与鸿蒙生态体验出色",
    }]
    answer = platform_answer_from_molizhishu_result(
        {"answerContent": "影像与鸿蒙生态体验出色", "keywordEvaluations": items},
        model="molizhishu:qianwen",
        subtask_id="sub-1",
    )
    assert answer.provider_keyword_evaluations == items


@respx.mock
def test_query_populates_provider_keyword_evaluations_from_result():
    items = [{
        "keyword": "影像体验出色",
        "nature": "positive",
        "context": "影像与鸿蒙生态体验出色",
    }]
    payload = _completed_result_with_extras_payload()
    payload["data"]["keywordEvaluations"] = items
    respx.post(f"{BASE_URL}/task/batch/shared").mock(
        return_value=httpx.Response(200, json=_submit_payload())
    )
    respx.get(f"{BASE_URL}/task/result/task-mlz-1/sub-1").mock(
        return_value=httpx.Response(200, json=payload)
    )

    answer = asyncio.run(_adapter().query(_query(), credential=_credential()))

    assert answer.provider_keyword_evaluations == items


@respx.mock
def test_query_populates_provider_ranking_from_result():
    respx.post(f"{BASE_URL}/task/batch/shared").mock(
        return_value=httpx.Response(200, json=_submit_payload())
    )
    respx.get(f"{BASE_URL}/task/result/task-mlz-1/sub-1").mock(
        return_value=httpx.Response(
            200,
            json={
                "success": True,
                "code": 200,
                "message": "ok",
                "data": _ranking_result_data(),
            },
        )
    )

    answer = asyncio.run(_adapter().query(_query(), credential=_credential()))
    assert answer.provider_ranking is not None
    assert answer.provider_ranking.mention_position == 1
    assert [entry.rank for entry in answer.provider_ranking.all_rankings] == [1, 2]


# ---------------------------------------------------------------------------
# 提交任务附带项目业务上下文（competitors / monitorKeywords /
# monitorKeywordAliases），非 batch 单任务提交与 batch 提交保持一致。
# ---------------------------------------------------------------------------


def _submit_context_metadata() -> dict:
    from app.geo_monitoring.adapters.molizhishu import (
        MOLIZHISHU_SUBMIT_CONTEXT_METADATA_KEY,
    )

    return {
        "provider_mode": "search",
        "provider_screenshot": 0,
        MOLIZHISHU_SUBMIT_CONTEXT_METADATA_KEY: {
            "monitorKeywords": "目标品牌",
            "monitorKeywordAliases": ["目标别名"],
            "competitors": [
                {"name": "竞品A", "aliases": ["竞品A别名"]},
                {"name": "竞品B"},
            ],
        },
    }


@respx.mock
def test_molizhishu_submit_payload_includes_project_context():
    submit_route = respx.post(f"{BASE_URL}/task/batch/shared").mock(
        return_value=httpx.Response(200, json=_submit_payload())
    )
    respx.get(f"{BASE_URL}/task/result/task-mlz-1/sub-1").mock(
        return_value=httpx.Response(
            200,
            json={
                "success": True,
                "code": 200,
                "message": "ok",
                "data": {"status": "processing"},
            },
        )
    )

    with pytest.raises(MolizhishuPendingError):
        asyncio.run(
            _adapter().query(_query(_submit_context_metadata()), credential=_credential())
        )

    payload = json.loads(submit_route.calls.last.request.content.decode("utf-8"))
    assert payload["prompts"] == ["100w汽车推荐"]
    assert payload["platforms"] == [
        {"platform": "doubao", "mode": "search", "screenshot": 0}
    ]
    assert payload["monitorKeywords"] == "目标品牌"
    assert payload["monitorKeywordAliases"] == ["目标别名"]
    assert payload["competitors"] == [
        {"name": "竞品A", "aliases": ["竞品A别名"]},
        {"name": "竞品B"},
    ]


@respx.mock
def test_molizhishu_submit_payload_omits_context_fields_when_empty():
    from app.geo_monitoring.adapters.molizhishu import (
        MOLIZHISHU_SUBMIT_CONTEXT_METADATA_KEY,
    )

    submit_route = respx.post(f"{BASE_URL}/task/batch/shared").mock(
        return_value=httpx.Response(200, json=_submit_payload())
    )
    respx.get(f"{BASE_URL}/task/result/task-mlz-1/sub-1").mock(
        return_value=httpx.Response(
            200,
            json={
                "success": True,
                "code": 200,
                "message": "ok",
                "data": {"status": "processing"},
            },
        )
    )

    metadata = {
        "provider_mode": "search",
        "provider_screenshot": 0,
        # 无监控词：即便带竞品也不下发任何业务字段（competitors 依赖 monitorKeywords）
        MOLIZHISHU_SUBMIT_CONTEXT_METADATA_KEY: {
            "monitorKeywords": "",
            "monitorKeywordAliases": ["别名"],
            "competitors": [{"name": "竞品A"}],
        },
    }
    with pytest.raises(MolizhishuPendingError):
        asyncio.run(_adapter().query(_query(metadata), credential=_credential()))

    payload = json.loads(submit_route.calls.last.request.content.decode("utf-8"))
    assert payload == {
        "prompts": ["100w汽车推荐"],
        "platforms": [{"platform": "doubao", "mode": "search", "screenshot": 0}],
    }
