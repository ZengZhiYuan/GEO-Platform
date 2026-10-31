"""fetch_url_content 探查脚本：参数拼装与输出格式。"""

from __future__ import annotations

import asyncio
import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from app.geo_generate.clients.fetch_tool import FetchOutcome
from app.geo_generate.services.skeleton.classification_fetch import FetchContentsResult


_SCRIPT_PATH = (
    Path(__file__).resolve().parents[3]
    / "scripts"
    / "geo_generate"
    / "fetch_url_content.py"
)
_SPEC = importlib.util.spec_from_file_location("fetch_url_content", _SCRIPT_PATH)
assert _SPEC is not None and _SPEC.loader is not None
script = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = script
_SPEC.loader.exec_module(script)


def _args(**overrides):
    base = {
        "urls": ["https://example.com/a"],
        "quoted_text": ["引用片段"],
        "timeout_seconds": 3.5,
        "max_bytes": 1234,
        "max_chars": 456,
        "concurrency": 2,
        "debug_candidates": False,
        "force_playwright": False,
    }
    base.update(overrides)
    return SimpleNamespace(**base)


def test_run_fetch_passes_arguments_to_raw_fetcher(monkeypatch) -> None:
    captured = {}

    def fake_fetch_contents(*, items, fetcher_factory, runtime, options):
        captured["items"] = items
        captured["fetcher_factory"] = fetcher_factory
        captured["runtime"] = runtime
        captured["options"] = options
        return FetchContentsResult(
            content_by_url={"https://example.com/a": "正文内容"},
            outcome_by_url={
                "https://example.com/a": FetchOutcome.success(
                    url="https://example.com/a",
                    method="httpx",
                    text="正文内容",
                )
            },
        )

    monkeypatch.setattr(script, "fetch_contents", fake_fetch_contents)
    runtime = object()

    result = script.run_fetch(_args(), runtime=runtime)

    assert result.content_by_url == {"https://example.com/a": "正文内容"}
    assert captured["runtime"] is runtime
    assert captured["fetcher_factory"] is not None
    assert captured["options"].timeout_seconds == 3.5
    assert captured["options"].max_bytes == 1234
    assert captured["options"].max_chars == 456
    assert captured["options"].concurrency == 2
    assert len(captured["items"]) == 1
    assert captured["items"][0].url == "https://example.com/a"
    assert captured["items"][0].quoted_texts == ["引用片段"]


def test_raw_fetcher_returns_fetched_html_without_body_extraction() -> None:
    async def exercise() -> FetchOutcome:
        async def handler(request: httpx.Request) -> httpx.Response:
            assert str(request.url) == "https://example.com/a"
            return httpx.Response(
                200,
                headers={"content-type": "text/html; charset=utf-8"},
                text="<html><body><article>正文内容</article></body></html>",
            )

        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))

        class SecurityPolicy:
            async def validate_allowed_url(self, url: str) -> None:
                assert url == "https://example.com/a"

            async def validate_network_target(self, url: str) -> None:
                assert url == "https://example.com/a"

        try:
            fetcher = script.RawUrlContentFetcher(
                http_client=client,
                runtime=object(),
                security_policy=SecurityPolicy(),
                max_bytes=1000,
                max_chars=1000,
            )

            return await fetcher.fetch_once(
                "https://example.com/a",
                quoted_texts=("正文内容",),
            )
        finally:
            await client.aclose()

    outcome = asyncio.run(exercise())

    assert outcome.ok is True
    assert outcome.method == "httpx"
    assert outcome.text == "<html><body><article>正文内容</article></body></html>"


def test_build_text_and_json_output_include_ledger_and_content() -> None:
    result = FetchContentsResult(
        content_by_url={"https://example.com/a": "正文内容"},
        outcome_by_url={
            "https://example.com/a": FetchOutcome.success(
                url="https://example.com/a",
                method="playwright",
                title="页面标题",
                text="正文内容",
                primary_error="http_error",
            )
        },
    )

    text = script.build_text_output(["https://example.com/a"], result)
    json_text = script.build_json_output(["https://example.com/a"], result)

    assert "# URL: https://example.com/a" in text
    assert "ok: true" in text
    assert "method: playwright" in text
    assert "title: 页面标题" in text
    assert "primary_error: http_error" in text
    assert "content_chars: 4" in text
    assert "正文内容" in text
    assert '"url": "https://example.com/a"' in json_text
    assert '"content": "正文内容"' in json_text


def test_output_includes_raw_fetch_diagnostics_when_present() -> None:
    diagnostics = {
        "primary": {
            "method": "httpx",
            "content_chars": 4,
            "error": None,
        }
    }
    result = FetchContentsResult(
        content_by_url={"https://example.com/a": "正文内容"},
        outcome_by_url={
            "https://example.com/a": FetchOutcome.success(
                url="https://example.com/a",
                method="httpx",
                text="正文内容",
                diagnostics=diagnostics,
            )
        },
    )

    text = script.build_text_output(["https://example.com/a"], result)
    json_text = script.build_json_output(["https://example.com/a"], result)

    assert "## diagnostics" in text
    assert '"content_chars": 4' in text
    assert '"method": "httpx"' in json_text


def test_run_fetch_uses_custom_fetcher_when_debug_enabled(monkeypatch) -> None:
    captured = {}

    def fake_fetch_contents(*, items, fetcher_factory, runtime, options):
        captured["fetcher_factory"] = fetcher_factory
        return FetchContentsResult(
            content_by_url={},
            outcome_by_url={},
        )

    monkeypatch.setattr(script, "fetch_contents", fake_fetch_contents)

    script.run_fetch(_args(debug_candidates=True), runtime=object())

    assert captured["fetcher_factory"] is not None


@pytest.mark.parametrize(
    "field,value",
    [
        ("timeout_seconds", 0),
        ("max_bytes", 0),
        ("max_chars", 0),
        ("concurrency", 0),
    ],
)
def test_run_fetch_rejects_invalid_numeric_args(field: str, value: int) -> None:
    with pytest.raises(ValueError):
        script.run_fetch(_args(**{field: value}), runtime=object())
