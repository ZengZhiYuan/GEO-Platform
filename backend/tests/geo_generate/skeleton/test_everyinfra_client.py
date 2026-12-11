"""EveryInfra Social API 客户端：路由、解析、重试、并发与脱敏（全程离线）。

知乎 content_detail / 抖音 video 的成功与失败路径均用 `httpx.MockTransport`
断言请求形态，零延迟 `sleep` 注入避免测试等待。
"""

from __future__ import annotations

import asyncio
import json
import logging

import httpx
import pytest
from app.geo_generate.clients.everyinfra_client import (
    DEFAULT_CONCURRENCY,
    DEFAULT_MAX_CHARS,
    DEFAULT_MAX_RETRIES,
    DEFAULT_MAX_RETRY_DELAY_SECONDS,
    DEFAULT_TIMEOUT_SECONDS,
    EVERYINFRA_BASE_URL,
    EveryInfraClient,
)


def _success_payload(text: str, title: str | None = None) -> dict:
    results: dict = {"text": text}
    if title is not None:
        results["title"] = title
    return {"results": results}


def _client(handler, *, api_key: str = "test-key", sleep=None, **kwargs) -> EveryInfraClient:
    kwargs.setdefault("sleep", sleep if sleep is not None else _no_sleep)
    return EveryInfraClient(
        api_key=api_key,
        transport=httpx.MockTransport(handler),
        **kwargs,
    )


async def _no_sleep(_delay: float) -> None:
    return None


class _RecordingSleep:
    def __init__(self) -> None:
        self.delays: list[float] = []

    async def __call__(self, delay: float) -> None:
        self.delays.append(delay)


class _Recorder:
    def __init__(self, responses) -> None:
        self.responses = list(responses)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        response = self.responses[min(len(self.requests) - 1, len(self.responses) - 1)]
        if isinstance(response, Exception):
            raise response
        return response


def test_client_protocol_constants():
    assert EVERYINFRA_BASE_URL == "https://api.everyinfra.com/api/v1/social"
    assert DEFAULT_TIMEOUT_SECONDS == 45.0
    assert DEFAULT_CONCURRENCY == 3
    assert DEFAULT_MAX_RETRIES == 1
    assert DEFAULT_MAX_RETRY_DELAY_SECONDS == 5.0
    assert DEFAULT_MAX_CHARS == 20_000


@pytest.mark.parametrize(
    "url",
    [
        "https://zhuanlan.zhihu.com/p/123456?utm_source=x#frag",
        "https://www.zhihu.com/question/123/answer/456",
        "https://zhihu.com/question/123/answer/456/",
        "https://www.zhihu.com/zvideo/789",
        "https://www.zhihu.com/column/p/321",
    ],
)
def test_zhihu_urls_success_and_request_shape(url):
    recorder = _Recorder([httpx.Response(200, json=_success_payload("知乎正文", "知乎标题"))])

    outcome = asyncio.run(_client(recorder).fetch_one(url))

    assert outcome.ok is True
    assert outcome.method == "everyinfra_api"
    assert outcome.text == "知乎正文"
    assert outcome.title == "知乎标题"
    request = recorder.requests[0]
    assert str(request.url) == EVERYINFRA_BASE_URL
    assert request.method == "POST"
    assert request.headers["Authorization"] == "Bearer test-key"
    assert json.loads(request.content) == {
        "platform": "zhihu",
        "action": "content_detail",
        "params": {"url": url},
    }


@pytest.mark.parametrize(
    "url",
    [
        "https://www.douyin.com/video/7300000000000000001",
        "https://www.iesdouyin.com/share/video/7300000000000000002",
        "https://m.douyin.com/share/video/7300000000000000003",
        "https://www.douyin.com/note/7300000000000000004",
        "https://www.douyin.com/share/note/7300000000000000005",
        "https://www.douyin.com/shipin/7300000000000000006",
        "https://www.douyin.com/Share/Video/7300000000000000007",
    ],
)
def test_douyin_urls_success_and_request_shape(url):
    recorder = _Recorder([httpx.Response(200, json=_success_payload("抖音文案"))])

    outcome = asyncio.run(_client(recorder).fetch_one(url))

    assert outcome.ok is True
    assert outcome.method == "everyinfra_api"
    assert outcome.text == "抖音文案"
    assert outcome.title is None
    assert json.loads(recorder.requests[0].content)["platform"] == "douyin"
    assert json.loads(recorder.requests[0].content)["action"] == "video"


def test_success_text_truncated_to_max_chars():
    recorder = _Recorder([httpx.Response(200, json=_success_payload("0123456789"))])
    outcome = asyncio.run(_client(recorder, max_chars=5).fetch_one("https://zhuanlan.zhihu.com/p/1"))
    assert outcome.ok is True
    assert outcome.text == "01234"


def test_success_text_and_title_are_stripped():
    recorder = _Recorder(
        [httpx.Response(200, json=_success_payload("  正文  ", "  标题  "))]
    )
    outcome = asyncio.run(_client(recorder).fetch_one("https://zhuanlan.zhihu.com/p/1"))
    assert outcome.text == "正文"
    assert outcome.title == "标题"


@pytest.mark.parametrize(
    "url",
    [
        # 知乎不支持路径
        "https://www.zhihu.com/pin/123",
        "https://www.zhihu.com/question/123",
        "https://www.zhihu.com/topic/1",
        "https://www.zhihu.com/people/someone",
        # 抖音非单作品链接
        "https://www.douyin.com/user/abc",
        "https://www.douyin.com/search/keyword",
        "https://www.douyin.com/",
        # 未登记域名 / 非法 URL
        "https://example.com/article",
        "not-a-url",
        "",
    ],
)
def test_unsupported_urls_excluded_without_http(url):
    def _must_not_call(request):  # pragma: no cover - 调用即失败
        raise AssertionError(f"不应发起 HTTP 请求: {request.url}")

    outcome = asyncio.run(_client(_must_not_call).fetch_one(url))

    assert outcome.ok is False
    assert outcome.method is None
    assert outcome.primary_error == "url_excluded"


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, text="not-json"),
        httpx.Response(200, json=[1, 2, 3]),
        httpx.Response(200, json="plain-string"),
    ],
)
def test_http_200_invalid_json_or_non_dict_fails(response):
    recorder = _Recorder([response])
    outcome = asyncio.run(_client(recorder).fetch_one("https://zhuanlan.zhihu.com/p/1"))
    assert outcome.ok is False
    assert outcome.primary_error == "api_invalid_json"


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"results": {}},
        {"results": []},
        {"results": "text"},
        {"results": {"text": 123}},
        {"results": {"text": ""}},
        {"results": {"text": "   "}},
    ],
)
def test_missing_or_blank_text_is_empty_content(payload):
    recorder = _Recorder([httpx.Response(200, json=payload)])
    outcome = asyncio.run(_client(recorder).fetch_one("https://zhuanlan.zhihu.com/p/1"))
    assert outcome.ok is False
    assert outcome.primary_error == "empty_content"


def test_retries_once_on_429_then_succeeds():
    recorder = _Recorder(
        [
            httpx.Response(429, json={"retry_after": 1}),
            httpx.Response(200, json=_success_payload("ok")),
        ]
    )
    sleep = _RecordingSleep()
    outcome = asyncio.run(_client(recorder, sleep=sleep).fetch_one("https://zhuanlan.zhihu.com/p/1"))
    assert outcome.ok is True
    assert outcome.text == "ok"
    assert len(recorder.requests) == 2
    assert sleep.delays == [1.0]


def test_retries_once_on_retryable_503_then_succeeds():
    recorder = _Recorder(
        [
            httpx.Response(503, json={"retryable": True}),
            httpx.Response(200, json=_success_payload("ok")),
        ]
    )
    outcome = asyncio.run(_client(recorder).fetch_one("https://zhuanlan.zhihu.com/p/1"))
    assert outcome.ok is True
    assert len(recorder.requests) == 2


def test_retry_exhausted_returns_http_503():
    recorder = _Recorder([httpx.Response(503, text="busy")])
    outcome = asyncio.run(_client(recorder).fetch_one("https://zhuanlan.zhihu.com/p/1"))
    assert outcome.ok is False
    assert outcome.primary_error == "api_http_503"
    assert len(recorder.requests) == 2


@pytest.mark.parametrize(
    ("response", "expected"),
    [
        (httpx.Response(429, headers={"Retry-After": "60"}), 5.0),
        (httpx.Response(429, json={"retry_after": 60}), 5.0),
        (httpx.Response(429, headers={"Retry-After": "1.5"}), 1.5),
        # 非数字（HTTP-date）与负数/零回退默认 2.0s
        (httpx.Response(429, headers={"Retry-After": "Wed, 21 Oct 2015 07:28:00 GMT"}), 2.0),
        (httpx.Response(429, headers={"Retry-After": "-3"}), 2.0),
        (httpx.Response(429, json={"retry_after": 0}), 2.0),
        (httpx.Response(429), 2.0),
    ],
)
def test_retry_delay_parsing_and_capping(response, expected):
    recorder = _Recorder(
        [response, httpx.Response(200, json=_success_payload("ok"))]
    )
    sleep = _RecordingSleep()
    outcome = asyncio.run(
        _client(recorder, sleep=sleep).fetch_one("https://zhuanlan.zhihu.com/p/1")
    )
    assert outcome.ok is True
    assert sleep.delays == [expected]


@pytest.mark.parametrize(
    ("response", "expected"),
    [
        (httpx.Response(302, headers={"Location": "https://elsewhere.example"}), "api_http_302"),
        (httpx.Response(401, json={"message": "unauthorized"}), "api_http_401"),
        (httpx.Response(400, text="bad"), "api_http_400"),
        (httpx.Response(422, json={}), "api_http_422"),
        # retryable=false 的 503 不重试
        (httpx.Response(503, json={"retryable": False}), "api_http_503"),
        # 非 503 的 5xx 不重试
        (httpx.Response(500, text="boom"), "api_http_500"),
    ],
)
def test_permanent_failures_do_not_retry(response, expected):
    recorder = _Recorder([response])
    outcome = asyncio.run(_client(recorder).fetch_one("https://zhuanlan.zhihu.com/p/1"))
    assert outcome.ok is False
    assert outcome.primary_error == expected
    assert len(recorder.requests) == 1


def test_timeout_retries_then_returns_controlled_code():
    recorder = _Recorder([httpx.ConnectTimeout("slow")])
    outcome = asyncio.run(_client(recorder).fetch_one("https://zhuanlan.zhihu.com/p/1"))
    assert outcome.ok is False
    assert outcome.primary_error == "api_timeout"
    assert len(recorder.requests) == 2


def test_transport_error_retries_then_returns_controlled_code():
    recorder = _Recorder([httpx.ConnectError("refused")])
    outcome = asyncio.run(_client(recorder).fetch_one("https://zhuanlan.zhihu.com/p/1"))
    assert outcome.ok is False
    assert outcome.primary_error == "api_request_error"
    assert len(recorder.requests) == 2


def test_timeout_then_success_returns_ok():
    recorder = _Recorder(
        [httpx.ReadTimeout("slow"), httpx.Response(200, json=_success_payload("ok"))]
    )
    outcome = asyncio.run(_client(recorder).fetch_one("https://zhuanlan.zhihu.com/p/1"))
    assert outcome.ok is True
    assert outcome.text == "ok"


def test_missing_api_key_returns_without_request_or_leak(caplog):
    secret = "super-secret-key"
    calls: list[httpx.Request] = []

    def _handler(request):  # pragma: no cover - 不应被调用
        calls.append(request)
        return httpx.Response(200, json=_success_payload("ok"))

    with caplog.at_level(logging.WARNING):
        outcomes = asyncio.run(
            _client(_handler, api_key="").fetch_batch(
                ["https://zhuanlan.zhihu.com/p/1", "https://www.douyin.com/video/1"]
            )
        )

    assert calls == []
    assert outcomes["https://zhuanlan.zhihu.com/p/1"].primary_error == "api_key_missing"
    assert outcomes["https://www.douyin.com/video/1"].primary_error == "api_key_missing"
    assert secret not in caplog.text
    assert "Bearer" not in caplog.text


def test_logs_never_contain_api_key(caplog):
    secret = "another-secret-value"

    def _handler(request):
        return httpx.Response(401, json={"message": "unauthorized"})

    with caplog.at_level(logging.WARNING):
        outcome = asyncio.run(
            _client(_handler, api_key=secret).fetch_one("https://zhuanlan.zhihu.com/p/1")
        )

    assert outcome.primary_error == "api_http_401"
    assert secret not in caplog.text
    assert secret not in str(outcome)


def test_fetch_batch_controls_concurrency_and_isolates_requests():
    in_flight = 0
    max_in_flight = 0

    async def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal in_flight, max_in_flight
        in_flight += 1
        max_in_flight = max(max_in_flight, in_flight)
        try:
            await asyncio.sleep(0.01)
            payload = json.loads(request.content)
            if payload["params"]["url"].endswith("/p/999"):
                raise RuntimeError("unexpected handler failure")
            return httpx.Response(200, json=_success_payload("ok"))
        finally:
            in_flight -= 1

    urls = [
        f"https://zhuanlan.zhihu.com/p/{index}" for index in range(3)
    ] + ["https://zhuanlan.zhihu.com/p/999"]

    outcomes = asyncio.run(
        _client(_handler, concurrency=2).fetch_batch(urls)
    )

    assert max_in_flight <= 2
    assert outcomes["https://zhuanlan.zhihu.com/p/0"].ok is True
    assert outcomes["https://zhuanlan.zhihu.com/p/1"].ok is True
    assert outcomes["https://zhuanlan.zhihu.com/p/2"].ok is True
    boom = outcomes["https://zhuanlan.zhihu.com/p/999"]
    assert boom.ok is False
    assert boom.primary_error == "api_request_error"


def test_fetch_batch_deduplicates_same_url():
    counter = {"calls": 0}

    def _handler(request):
        counter["calls"] += 1
        return httpx.Response(200, json=_success_payload("ok"))

    url = "https://zhuanlan.zhihu.com/p/1"
    outcomes = asyncio.run(_client(_handler).fetch_batch([url, url]))

    assert counter["calls"] == 1
    assert outcomes[url].ok is True


@pytest.mark.parametrize("raw_key", [" test-key ", "test-key\n", "\ttest-key\r\n"])
def test_api_key_is_trimmed_before_use(raw_key):
    """密钥首尾空白/换行必须剔除，否则 Authorization 头非法（h11 报协议错误）。"""
    recorder = _Recorder([httpx.Response(200, json=_success_payload("ok"))])

    outcome = asyncio.run(
        _client(recorder, api_key=raw_key).fetch_one("https://zhuanlan.zhihu.com/p/1")
    )

    assert outcome.ok is True
    assert recorder.requests[0].headers["Authorization"] == "Bearer test-key"


def test_whitespace_only_api_key_is_missing_key():
    """只有空白字符的密钥等同未配置：不发请求，直接 api_key_missing。"""
    calls: list[httpx.Request] = []

    def _handler(request):  # pragma: no cover - 不应被调用
        calls.append(request)
        return httpx.Response(200, json=_success_payload("ok"))

    outcome = asyncio.run(
        _client(_handler, api_key="  \n ").fetch_one("https://zhuanlan.zhihu.com/p/1")
    )

    assert calls == []
    assert outcome.primary_error == "api_key_missing"


@pytest.mark.parametrize(
    "url",
    [
        # 搜索页 / 用户主页子路径 / 空作品 ID / 非单作品前缀
        "https://www.douyin.com/search/video/foo",
        "https://www.douyin.com/user/MS4wLjAB/video/",
        "https://www.douyin.com/video/",
        "https://www.douyin.com/note/",
        "https://www.douyin.com/shipin/",
        "https://www.douyin.com/discover/video/7300000000000000001",
        "https://www.iesdouyin.com/share/user/123",
    ],
)
def test_douyin_non_single_work_urls_excluded_without_http(url):
    """仅放行单作品链接；搜索页、用户子路径与空 ID 不得消耗付费 API。"""

    def _must_not_call(request):  # pragma: no cover - 调用即失败
        raise AssertionError(f"不应发起 HTTP 请求: {request.url}")

    outcome = asyncio.run(_client(_must_not_call).fetch_one(url))

    assert outcome.ok is False
    assert outcome.primary_error == "url_excluded"


def test_fetch_batch_empty_urls_returns_early(caplog):
    """空批次：不建 HTTP 客户端，也不因缺密钥打出误导 warning。"""

    def _must_not_call(request):  # pragma: no cover - 调用即失败
        raise AssertionError("空批次不得发起 HTTP 请求")

    with caplog.at_level(logging.WARNING):
        outcomes = asyncio.run(_client(_must_not_call, api_key="").fetch_batch([]))

    assert outcomes == {}
    assert caplog.text == ""


def test_fetch_one_isolates_unexpected_exception():
    """单条入口遇非传输类异常时返回受控错误码，不向调用方抛出。"""

    def _handler(request):
        raise RuntimeError("boom")

    outcome = asyncio.run(_client(_handler).fetch_one("https://zhuanlan.zhihu.com/p/1"))

    assert outcome.ok is False
    assert outcome.primary_error == "api_request_error"


def test_retry_delay_falls_back_to_header_when_body_value_invalid():
    """错误体 retry_after 无效时继续读 Retry-After 头，而不是直接落到默认值。"""
    recorder = _Recorder(
        [
            httpx.Response(
                429, json={"retry_after": 0}, headers={"Retry-After": "1.5"}
            ),
            httpx.Response(200, json=_success_payload("ok")),
        ]
    )
    sleep = _RecordingSleep()

    outcome = asyncio.run(
        _client(recorder, sleep=sleep).fetch_one("https://zhuanlan.zhihu.com/p/1")
    )

    assert outcome.ok is True
    assert sleep.delays == [1.5]
