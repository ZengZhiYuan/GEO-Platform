"""抓取台账 single-flight 与完整性。"""

from __future__ import annotations

import asyncio

import pytest

from app.geo_generate.skeleton.agents.fetch_security import FetchSecurityError
from app.geo_generate.skeleton.agents.fetch_tool import FetchLedger, FetchOutcome


def test_concurrent_duplicate_url_fetches_once() -> None:
    async def _run() -> None:
        calls = 0

        async def fetch_once(url: str) -> FetchOutcome:
            nonlocal calls
            calls += 1
            await asyncio.sleep(0)
            return FetchOutcome.success(url=url, method="trafilatura", text="body")

        ledger = FetchLedger({"https://example.com/a"})
        first, second = await asyncio.gather(
            ledger.get_or_fetch("https://example.com/a", fetch_once),
            ledger.get_or_fetch("https://example.com/a", fetch_once),
        )
        assert calls == 1
        assert first == second
        assert ledger.summary().attempted == 1

    asyncio.run(_run())


def test_failures_are_stored_as_outcome_failure() -> None:
    async def _run() -> None:
        async def fetch_once(url: str) -> FetchOutcome:
            raise FetchSecurityError("ssrf_blocked")

        ledger = FetchLedger({"https://example.com/a"})
        outcome = await ledger.get_or_fetch("https://example.com/a", fetch_once)
        assert outcome.ok is False
        assert outcome.attempted is True
        assert outcome.primary_error == "ssrf_blocked"
        assert ledger.summary().attempted == 1
        assert ledger.outcomes() == [outcome]

    asyncio.run(_run())


def test_missing_urls_are_never_created_tasks() -> None:
    async def _run() -> None:
        async def fetch_once(url: str) -> FetchOutcome:
            return FetchOutcome.success(url=url, method="trafilatura", text="ok")

        ledger = FetchLedger(
            {
                "https://example.com/a",
                "https://example.com/b",
                "https://example.com/c",
            }
        )
        await ledger.get_or_fetch("https://example.com/a", fetch_once)
        assert set(ledger.missing_urls()) == {
            "https://example.com/b",
            "https://example.com/c",
        }
        summary = ledger.summary()
        assert summary.total == 3
        assert summary.attempted == 1
        assert summary.succeeded == 1

    asyncio.run(_run())


def test_non_allowlisted_call_does_not_mutate_ledger() -> None:
    async def _run() -> None:
        calls = 0

        async def fetch_once(url: str) -> FetchOutcome:
            nonlocal calls
            calls += 1
            return FetchOutcome.success(url=url, method="trafilatura", text="body")

        ledger = FetchLedger({"https://example.com/a"})
        with pytest.raises(FetchSecurityError) as exc:
            await ledger.get_or_fetch("https://example.com/b", fetch_once)
        assert exc.value.code == "not_allowed"
        assert calls == 0
        assert ledger.summary().attempted == 0
        assert set(ledger.missing_urls()) == {"https://example.com/a"}
        assert ledger.outcomes() == []

    asyncio.run(_run())
