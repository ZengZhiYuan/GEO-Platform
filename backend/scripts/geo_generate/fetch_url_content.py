"""只读抓取 URL 内容：直接输出 HTTP 或 Playwright 抓取后的页面内容。

用法（仓库根目录）::

    backend/.venv/bin/python backend/scripts/geo_generate/fetch_url_content.py \
      "https://tw.trip.com/moments/detail/hangzhou-14-144933083/" \
      --quoted-text "平台引用片段" \
      --output .tmp/fetch-url-content.txt
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Sequence
from urllib.parse import urljoin

import httpx

_BACKEND_ROOT = Path(__file__).resolve().parents[2]
if str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))

# app 依赖可能读取基础配置；本脚本不使用数据库，给只读探查提供安全默认值。
os.environ.setdefault("APP_TIMEZONE", "UTC")
os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")
os.environ.setdefault(
    "GEO_GENERATE_AGENT_TRACE_DIR",
    str(Path.cwd() / ".tmp" / "geo-generate-agent-trace"),
)

from app.geo_generate.clients.chromium_process_runtime import (  # noqa: E402
    get_process_playwright_runtime,
)
from app.geo_generate.clients.fetch_security import FetchSecurityError  # noqa: E402
from app.geo_generate.clients.fetch_tool import FetchOutcome  # noqa: E402
from app.geo_generate.clients.playwright_runtime import (  # noqa: E402
    PlaywrightFetchError,
)
from app.geo_generate.services.skeleton.citations import CitedUrl  # noqa: E402
from app.geo_generate.services.skeleton.classification_fetch import (  # noqa: E402
    DEFAULT_FETCH_CONCURRENCY,
    DEFAULT_FETCH_MAX_BYTES,
    DEFAULT_FETCH_MAX_CHARS,
    DEFAULT_FETCH_TIMEOUT_SECONDS,
    FetchContentsResult,
    FetchOptions,
    fetch_contents,
)

_MAX_REDIRECTS = 5


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="只读抓取 URL，并直接输出抓取后的页面内容。",
    )
    parser.add_argument("urls", nargs="+", help="待抓取 URL，可传多个")
    parser.add_argument(
        "--quoted-text",
        action="append",
        default=[],
        help="兼容旧参数；直接抓取模式不使用引用片段做正文抽取",
    )
    parser.add_argument(
        "--timeout-seconds",
        type=float,
        default=DEFAULT_FETCH_TIMEOUT_SECONDS,
        help=f"HTTP 抓取超时秒数，默认 {DEFAULT_FETCH_TIMEOUT_SECONDS}",
    )
    parser.add_argument(
        "--max-bytes",
        type=int,
        default=DEFAULT_FETCH_MAX_BYTES,
        help=f"单页最大响应字节数，默认 {DEFAULT_FETCH_MAX_BYTES}",
    )
    parser.add_argument(
        "--max-chars",
        type=int,
        default=DEFAULT_FETCH_MAX_CHARS,
        help=f"输出内容最大字符数，默认 {DEFAULT_FETCH_MAX_CHARS}",
    )
    parser.add_argument(
        "--concurrency",
        type=int,
        default=DEFAULT_FETCH_CONCURRENCY,
        help=f"并发抓取数，默认 {DEFAULT_FETCH_CONCURRENCY}",
    )
    parser.add_argument(
        "--output",
        type=Path,
        help="输出文件路径；不传则输出到 stdout",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="以 JSON 输出抓取台账与内容；默认输出文本",
    )
    parser.add_argument(
        "--debug-candidates",
        action="store_true",
        help="输出原始抓取路径诊断；不再输出正文抽取候选",
    )
    parser.add_argument(
        "--force-playwright",
        action="store_true",
        help="即使 httpx 主路径抓到非空内容，也继续使用 Playwright 渲染结果",
    )
    return parser


def _validate_args(args: argparse.Namespace) -> None:
    if args.timeout_seconds <= 0:
        raise ValueError("--timeout-seconds must be > 0")
    if args.max_bytes < 1:
        raise ValueError("--max-bytes must be >= 1")
    if args.max_chars < 1:
        raise ValueError("--max-chars must be >= 1")
    if args.concurrency < 1:
        raise ValueError("--concurrency must be >= 1")


def _settings_from_args(args: argparse.Namespace) -> SimpleNamespace:
    """构造 Playwright runtime 所需最小配置，避免依赖全局 Settings。"""
    return SimpleNamespace(
        GEO_GENERATE_SKELETON_CHROMIUM_EXECUTABLE_PATH="",
        GEO_GENERATE_SKELETON_PLAYWRIGHT_TIMEOUT_SECONDS=args.timeout_seconds,
        GEO_GENERATE_SKELETON_PLAYWRIGHT_CONCURRENCY=args.concurrency,
        GEO_GENERATE_SKELETON_FETCH_MAX_BYTES=args.max_bytes,
    )


def _cited_urls(urls: Sequence[str], quoted_texts: Sequence[str]) -> list[CitedUrl]:
    """脚本输入转分类抓取工具需要的 CitedUrl，保持 URL 原样作为 normalized_url。"""
    return [
        CitedUrl(
            url=url,
            normalized_url=url,
            title=None,
            citation_count=1,
            ai_platform_counts={},
            quoted_texts=list(quoted_texts),
        )
        for url in urls
    ]


def _is_html_content_type(value: str) -> bool:
    mime = value.split(";", 1)[0].strip().lower()
    return mime in {"text/html", "application/xhtml+xml"}


class RawUrlContentFetcher:
    """脚本专用 URL 抓取器：只做安全校验和抓取，不做正文抽取。"""

    def __init__(
        self,
        *,
        http_client: httpx.AsyncClient,
        runtime: Any,
        security_policy: Any,
        max_bytes: int,
        max_chars: int,
        include_diagnostics: bool = False,
        force_playwright: bool = False,
    ) -> None:
        self._http = http_client
        self._runtime = runtime
        self._security = security_policy
        self._max_bytes = max_bytes
        self._max_chars = max_chars
        self._include_diagnostics = include_diagnostics
        self._force_playwright = force_playwright

    async def _fetch_http_content(self, url: str) -> tuple[str | None, str | None]:
        current = url
        for hop in range(_MAX_REDIRECTS + 1):
            try:
                await self._security.validate_network_target(current)
            except FetchSecurityError as exc:
                return None, exc.code

            try:
                async with self._http.stream(
                    "GET",
                    current,
                    follow_redirects=False,
                ) as response:
                    if response.is_redirect:
                        if hop >= _MAX_REDIRECTS:
                            return None, "too_many_redirects"
                        location = response.headers.get("location")
                        if not location:
                            return None, "redirect_missing_location"
                        current = urljoin(current, location)
                        continue

                    if not 200 <= response.status_code < 300:
                        return None, "http_error"

                    content_type = response.headers.get("content-type", "")
                    if not _is_html_content_type(content_type):
                        return None, "non_html"

                    chunks: list[bytes] = []
                    total = 0
                    async for chunk in response.aiter_bytes():
                        total += len(chunk)
                        if total > self._max_bytes:
                            return None, "response_too_large"
                        chunks.append(chunk)
                    return b"".join(chunks).decode("utf-8", errors="replace"), None
            except httpx.TimeoutException:
                return None, "timeout"
            except httpx.HTTPError:
                return None, "http_error"

        return None, "too_many_redirects"

    async def fetch_once(
        self,
        url: str,
        *,
        quoted_texts: Sequence[str] = (),
    ) -> FetchOutcome:
        del quoted_texts
        await self._security.validate_allowed_url(url)

        diagnostics: dict[str, Any] | None = {} if self._include_diagnostics else None
        primary_error: str | None = None
        if not self._force_playwright:
            content, primary_error = await self._fetch_http_content(url)
            if diagnostics is not None:
                diagnostics["primary"] = {
                    "method": "httpx",
                    "content_chars": len(content or ""),
                    "error": primary_error,
                }
            if content:
                return FetchOutcome.success(
                    url=url,
                    method="httpx",
                    text=content[: self._max_chars],
                    diagnostics=diagnostics,
                )
        else:
            primary_error = "forced_playwright"

        try:
            rendered = await self._runtime.render_html(
                url,
                security_policy=self._security,
            )
            content = rendered.html or ""
            if diagnostics is not None:
                diagnostics["playwright"] = {
                    "method": "playwright",
                    "content_chars": len(content),
                    "error": None if content else "empty_content",
                }
            if content:
                return FetchOutcome.success(
                    url=url,
                    method="playwright",
                    title=rendered.title,
                    text=content[: self._max_chars],
                    primary_error=primary_error,
                    diagnostics=diagnostics,
                )
            fallback_error = "empty_content"
        except (FetchSecurityError, PlaywrightFetchError) as exc:
            fallback_error = exc.code

        return FetchOutcome.failure(
            url=url,
            primary_error=primary_error,
            fallback_error=fallback_error,
            diagnostics=diagnostics,
        )


def _fetcher_factory_from_args(args: argparse.Namespace):
    def _factory(**kwargs):
        return RawUrlContentFetcher(
            http_client=kwargs["http_client"],
            runtime=kwargs["runtime"],
            security_policy=kwargs["security_policy"],
            max_bytes=args.max_bytes,
            max_chars=args.max_chars,
            include_diagnostics=args.debug_candidates,
            force_playwright=args.force_playwright,
        )

    return _factory


def run_fetch(
    args: argparse.Namespace,
    *,
    runtime: Any | None = None,
) -> FetchContentsResult:
    _validate_args(args)
    resolved_runtime = runtime
    if resolved_runtime is None:
        resolved_runtime = get_process_playwright_runtime(_settings_from_args(args))
    return fetch_contents(
        items=_cited_urls(args.urls, args.quoted_text),
        fetcher_factory=_fetcher_factory_from_args(args),
        runtime=resolved_runtime,
        options=FetchOptions(
            timeout_seconds=args.timeout_seconds,
            max_bytes=args.max_bytes,
            max_chars=args.max_chars,
            concurrency=args.concurrency,
        ),
    )


def _outcome_payload(
    url: str,
    outcome: FetchOutcome | None,
    content: str | None,
) -> dict:
    primary_error = (
        outcome.primary_error if outcome is not None else "missing_outcome"
    )
    return {
        "url": url,
        "ok": bool(outcome.ok) if outcome is not None else False,
        "method": outcome.method if outcome is not None else None,
        "title": outcome.title if outcome is not None else None,
        "primary_error": primary_error,
        "fallback_error": outcome.fallback_error if outcome is not None else None,
        "content_chars": len(content or ""),
        "content": content or "",
        "diagnostics": outcome.diagnostics if outcome is not None else None,
    }


def build_json_output(urls: Sequence[str], result: FetchContentsResult) -> str:
    payload = [
        _outcome_payload(
            url,
            result.outcome_by_url.get(url),
            result.content_by_url.get(url),
        )
        for url in urls
    ]
    return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"


def build_text_output(urls: Sequence[str], result: FetchContentsResult) -> str:
    chunks: list[str] = []
    for index, url in enumerate(urls):
        outcome = result.outcome_by_url.get(url)
        content = result.content_by_url.get(url) or ""
        payload = _outcome_payload(url, outcome, content)
        if index:
            chunks.append("\n" + "=" * 80 + "\n")
        chunks.extend(
            [
                f"# URL: {payload['url']}",
                f"ok: {str(payload['ok']).lower()}",
                f"method: {payload['method'] or ''}",
                f"title: {payload['title'] or ''}",
                f"primary_error: {payload['primary_error'] or ''}",
                f"fallback_error: {payload['fallback_error'] or ''}",
                f"content_chars: {payload['content_chars']}",
                "",
                "## content",
                content,
            ]
        )
        if payload["diagnostics"]:
            chunks.extend(
                [
                    "",
                    "## diagnostics",
                    json.dumps(
                        payload["diagnostics"],
                        ensure_ascii=False,
                        indent=2,
                    ),
                ]
            )
    return "\n".join(chunks).rstrip() + "\n"


def _write_output(text: str, output: Path | None) -> None:
    if output is None:
        sys.stdout.write(text)
        return
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(text, encoding="utf-8")


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(list(argv) if argv is not None else None)
    try:
        result = run_fetch(args)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    text = (
        build_json_output(args.urls, result)
        if args.json
        else build_text_output(args.urls, result)
    )
    _write_output(text, args.output)
    return 0 if all(result.content_by_url.get(url) for url in args.urls) else 1


if __name__ == "__main__":
    raise SystemExit(main())
