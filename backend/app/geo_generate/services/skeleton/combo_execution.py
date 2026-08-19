"""单组合 Worker：认领、事务外单阶段合成与抓取、带 fencing 的成功/失败短事务。

Stage C 组合算法（SPEC §6/§7/§8）：快照选 N → 只抓入选 → 上下文预算兜底淘汰 →
单阶段无工具 synthesize（直接生成 Markdown 骨架）。
任务化外壳（认领 / lease / 恢复 / 计数 / 终态）保留自骨架分析逐任务化。
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any, Literal

import httpx
from sqlalchemy.orm import Session

from app.core.timezone import now_store
from app.geo_generate.clients.chromium_process_runtime import (
    get_process_playwright_runtime,
    run_on_process_loop,
)
from app.geo_generate.clients.doh_resolver import DohDnsResolver
from app.geo_generate.clients.fetch_security import UrlSecurityPolicy
from app.geo_generate.clients.fetch_tool import (
    FetchOutcome,
    TieredUrlFetcher,
)
from app.geo_generate.clients.playwright_runtime import PlaywrightRuntime
from app.geo_generate.services.skeleton.combo_types import (
    ComboInput,
    ComboResult,
    ComboUrlInput,
    FetchSummary,
)
from app.geo_generate.article_types import SkeletonArticleType, get_skeleton_article_type
from app.geo_generate.models import SkeletonAnalysisRun, SkeletonTask
from app.geo_generate.repositories import skeleton as skeleton_repo
from app.geo_generate.repositories import skeleton_tasks as tasks_repo
from app.geo_generate.services.error_summary import build_error_summary
from app.geo_generate.services.llm import GenerateLlm, GenerateLlmError
from app.geo_generate.services.skeleton.prompts import (
    SKELETON_SYNTHESIZE_PROMPT_VERSION,
    build_skeleton_synthesize_markdown_user_prompt,
)
from app.geo_generate.services.skeleton.context_budget import (
    fit_urls_to_context_budget,
)
from app.geo_generate.services.skeleton.selection import select_combo_urls
from app.geo_generate.services.skeleton.synthesize import synthesize_combo
from app.geo_monitoring.models import MonitorProject

logger = logging.getLogger(__name__)

FetcherFactory = Callable[..., Any]

_DEFAULT_LEASE_SECONDS = 2700
_DEFAULT_MAX_ATTEMPTS = 2
_DEFAULT_SELECT_K = 30
# 组合级抓取并发上限（与 GEO_GENERATE_SKELETON_PLAYWRIGHT_CONCURRENCY 对齐；
# playwright 渲染内部另有自身信号量，此处限制 httpx 主路径并发）
_DEFAULT_FETCH_CONCURRENCY = 3
_DEFAULT_FETCH_TIMEOUT = 20
_DEFAULT_MAX_BYTES = 2_000_000
_DEFAULT_MAX_CHARS = 8000
# 页面抓取必须携带浏览器 UA：trip.com 系站点由 Whaleguard WAF 防护，
# 无 UA 请求直接 432 拦截，导致组合级 all_urls_fetch_failed。
_DEFAULT_FETCH_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-TW,zh;q=0.9,en;q=0.8",
}


def _build_fetch_http_client(timeout: httpx.Timeout) -> httpx.AsyncClient:
    """组合抓取 httpx 客户端：手动重定向 + 浏览器 UA 头。"""
    return httpx.AsyncClient(
        follow_redirects=False,
        timeout=timeout,
        headers=_DEFAULT_FETCH_HEADERS,
    )

# 上下文预算上限（SPEC §7 暂不开放配置）
_DEFAULT_MAX_PROMPT_CHARS = 60_000

_DNS_RESOLVER = DohDnsResolver()

# 预算拟合：骨架合成已单阶段化（一次调用直接产出简短 Markdown 骨架），
# 拟合只按该阶段 prompt 长度估算（含正文渲染）；两个回调传同一 builder，
# 等价于「单阶段 prompt 不超过预算」的单约束拟合（SPEC §12）。


@dataclass(frozen=True, slots=True)
class _TaskContext:
    task_id: int
    run_id: int
    project_id: int | None
    tenant_id: int | None
    normalized_domain: str
    site_name: str | None
    article_type_code: str | None
    article_type_name: str | None
    snapshot: dict
    params: dict
    unauthorized: bool
    run_missing: bool


class _RecordingFetcher:
    """包装 fetcher，收集 per-URL 台账供落库；透传 quoted_texts 给内层抽取。"""

    def __init__(self, inner: Any) -> None:
        self._inner = inner
        self.outcomes: list[FetchOutcome] = []

    async def fetch_once(
        self,
        url: str,
        *,
        quoted_texts: tuple[str, ...] = (),
    ) -> FetchOutcome:
        outcome = await self._inner.fetch_once(url, quoted_texts=quoted_texts)
        self.outcomes.append(outcome)
        return outcome


async def _default_dns_resolver(host: str) -> list[str]:
    return await _DNS_RESOLVER.resolve(host)


def _url_hash(normalized_url: str) -> str:
    return hashlib.sha256(normalized_url.encode("utf-8")).hexdigest()


def _cfg(settings: Any | None) -> Any:
    """解析执行配置：调用方未注入（如 Actor 无参调用）时回退全局 Settings。

    与 pipeline._resolve_settings 语义一致；空 SimpleNamespace 会让
    GenerateLlm.from_settings 访问 GEO_GENERATE_LLM_BASE_URL 时抛 AttributeError。
    """
    if settings is not None:
        return settings
    from app.core.config import get_settings

    return get_settings()


def _settings_int(settings: Any, name: str, default: int) -> int:
    value = getattr(settings, name, default)
    if value is None:
        return default
    return int(value)


def _params_int(params: dict, name: str, default: int) -> int:
    value = params.get(name)
    if value is None:
        return default
    return int(value)


def _claim(
    session_factory: Callable[[], Session],
    task_id: int,
    *,
    now: datetime,
    settings: Any,
) -> tasks_repo.ClaimedSkeletonTask | None:
    lease_seconds = _settings_int(
        settings, "GEO_GENERATE_SKELETON_COMBO_LEASE_SECONDS", _DEFAULT_LEASE_SECONDS
    )
    max_attempts = _settings_int(
        settings, "GEO_GENERATE_SKELETON_TASK_MAX_ATTEMPTS", _DEFAULT_MAX_ATTEMPTS
    )
    db = session_factory()
    try:
        claimed = tasks_repo.claim_pending_task(
            db,
            task_id,
            kind="combo",
            now=now,
            lease_expires_at=now + timedelta(seconds=lease_seconds),
            max_attempts=max_attempts,
        )
        if claimed is None:
            db.rollback()
            return None
        db.commit()
        return claimed
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def _load_context(
    session_factory: Callable[[], Session],
    *,
    task_id: int,
    claimed_run_id: int,
) -> _TaskContext | None:
    db = session_factory()
    try:
        task = db.get(SkeletonTask, task_id)
        if task is None or task.is_deleted:
            return None
        snapshot = dict(task.input_snapshot or {})
        run = db.get(SkeletonAnalysisRun, int(task.run_id))
        run_missing = run is None or bool(run.is_deleted)
        unauthorized = task.kind != "combo"
        params: dict = {}
        project_id: int | None = None
        tenant_id = task.tenant_id
        if run_missing:
            unauthorized = True
        else:
            # guide/URL classification 的 project_id 从有效 run 上下文获取；
            # project 软删仅置 unauthorized。
            project_id = int(run.project_id)
            params = dict(run.params or {})
            if int(run.id) != int(claimed_run_id):
                unauthorized = True
            if run.tenant_id is not None and task.tenant_id != run.tenant_id:
                unauthorized = True
            project = db.get(MonitorProject, int(run.project_id))
            if project is None or project.is_deleted:
                unauthorized = True
            else:
                tenant_id = project.tenant_id
        return _TaskContext(
            task_id=int(task.id),
            run_id=int(task.run_id),
            project_id=project_id,
            tenant_id=tenant_id,
            normalized_domain=str(task.normalized_domain or ""),
            site_name=task.site_name,
            article_type_code=task.article_type_code,
            article_type_name=task.article_type_name,
            snapshot=snapshot,
            params=params,
            unauthorized=unauthorized,
            run_missing=run_missing,
        )
    finally:
        db.close()


def _recover_context_from_claimed(
    session_factory: Callable[[], Session],
    claimed: tasks_repo.ClaimedSkeletonTask,
) -> _TaskContext | None:
    """认领后 _load_context 不可用时，仅在 task 行仍可 fencing 时重建上下文。"""
    db = session_factory()
    try:
        task = db.get(SkeletonTask, claimed.task_id)
        if task is None or task.is_deleted:
            return None
        run = db.get(SkeletonAnalysisRun, int(task.run_id))
        run_missing = run is None or bool(run.is_deleted)
        params = dict(run.params or {}) if run is not None and not run.is_deleted else {}
        return _TaskContext(
            task_id=int(task.id),
            run_id=int(task.run_id),
            project_id=(
                int(run.project_id)
                if run is not None and not run.is_deleted
                else None
            ),
            tenant_id=task.tenant_id,
            normalized_domain=str(task.normalized_domain or ""),
            site_name=task.site_name,
            article_type_code=task.article_type_code,
            article_type_name=task.article_type_name,
            snapshot=dict(task.input_snapshot or {}),
            params=params,
            unauthorized=True,
            run_missing=run_missing,
        )
    finally:
        db.close()


def _combo_from_context(ctx: _TaskContext) -> ComboInput:
    """从 task 顶层身份字段重建 combo 输入，忽略 snapshot 根级历史同名键。"""
    type_code = str(ctx.article_type_code or "")
    article_type = get_skeleton_article_type(type_code)
    if article_type is None:
        article_type = SkeletonArticleType(
            code="champion_single_article",
            name="冠军文章单篇拆解",
            description="只分析最终采用的一篇冠军文章，不进行多文章归纳",
        )
    urls: list[ComboUrlInput] = []
    for item in ctx.snapshot.get("urls") or []:
        url = str(item["url"])
        urls.append(
            ComboUrlInput(
                url=url,
                title=item.get("title"),
                citation_count=int(item.get("citation_count") or 0),
                ai_platform_counts=dict(item.get("ai_platform_counts") or {}),
                quoted_texts=list(item.get("quoted_texts") or []),
                normalized_domain=(
                    str(item["normalized_domain"])
                    if item.get("normalized_domain")
                    else None
                ),
            )
        )
    return ComboInput(
        normalized_domain=ctx.normalized_domain or "multi-source",
        site_name=ctx.site_name or ctx.normalized_domain or "多信源",
        article_type=article_type,
        urls=urls,
        analysis_dimension=str(ctx.snapshot.get("analysis_dimension") or "source_type"),
    )


def _build_synthesize_llm(
    cfg: Any,
    *,
    run_id: int,
    project_id: int,
    tenant_id: int | None,
) -> GenerateLlm:
    """骨架组合单阶段合成的默认 LLM：failure_context 携带调用链，生产强制配置。"""
    from app.core.llm_failure_log import (
        LLMCallContext,
        LLMFailureSource,
        build_llm_failure_sink,
    )

    synthesize_context = LLMCallContext.new(
        source=LLMFailureSource.GEO_GENERATE_SKELETON_SYNTHESIZE,
        operation="synthesize_combo",
        biz_type="skeleton_analysis_run",
        biz_id=str(run_id),
        project_id=project_id,
        run_id=run_id,
        tenant_id=tenant_id,
    )
    return GenerateLlm.from_settings(
        cfg,
        failure_context=synthesize_context,
        failure_sink=build_llm_failure_sink(),
    )


def _combo_url_snapshot(item: ComboUrlInput, normalized_url: str) -> dict[str, Any]:
    """ComboUrlInput → selection 快照 dict（含 selection 需要的全部字段）。"""
    return {
        "url": item.url,
        "normalized_url": normalized_url,
        "title": item.title,
        "citation_count": item.citation_count,
        "ai_platform_counts": dict(item.ai_platform_counts),
        "quoted_texts": list(item.quoted_texts),
        "normalized_domain": item.normalized_domain,
    }


def _build_fetch_summary(outcomes: list[FetchOutcome]) -> FetchSummary:
    """从真实抓取台账聚合 guide 行 fetch_* 字段（SPEC §6 服务端台账事实）。

    - total = 入选并尝试抓取的 URL 数（fetcher.outcomes 条数，含成功与失败）；
    - attempted / succeeded / skipped 从 outcome.ok 统计；
    - method_counts 按 outcome.method 聚合（succeeded 必带 method）。
    未入选 URL 未尝试（not_attempted），不计入任何计数。
    """
    succeeded = sum(1 for outcome in outcomes if outcome.ok)
    total = len(outcomes)
    method_counts: dict[str, int] = {}
    for outcome in outcomes:
        if outcome.ok and outcome.method:
            method_counts[outcome.method] = method_counts.get(outcome.method, 0) + 1
    return FetchSummary(
        total=total,
        attempted=total,
        succeeded=succeeded,
        skipped=total - succeeded,
        method_counts=method_counts,
    )


async def _execute_champion_logic(
    *,
    snapshot: dict,
    combo: ComboInput,
    fetcher: _RecordingFetcher,
    llm: GenerateLlm,
    max_attempts: int,
    max_prompt_chars: int,
    run_id: int,
) -> tuple[ComboResult, list[FetchOutcome], list[str]]:
    """冠军维度严格按快照排名逐篇尝试，成功后只把一篇文章交给合成。"""
    normalized_by_url = {
        str(item["url"]): str(item.get("normalized_url") or item["url"])
        for item in snapshot.get("urls") or []
    }
    for item in combo.urls[:3]:
        outcome = await fetcher.fetch_once(
            item.url, quoted_texts=tuple(item.quoted_texts or ())
        )
        if not outcome.ok or not outcome.text or not outcome.text.strip():
            continue
        bodies = {item.url: outcome.text}
        final_urls = fit_urls_to_context_budget(
            [item],
            bodies,
            build_json_prompt=lambda urls: build_skeleton_synthesize_markdown_user_prompt(
                combo=combo, urls=urls, bodies=bodies
            ),
            build_markdown_prompt=lambda urls: build_skeleton_synthesize_markdown_user_prompt(
                combo=combo, urls=urls, bodies=bodies
            ),
            max_prompt_chars=max_prompt_chars,
        )
        if not final_urls:
            return (
                ComboResult(
                    status="skipped",
                    skip_reason="context_budget_exceeded",
                    markdown=None,
                    fetch_summary=_build_fetch_summary(list(fetcher.outcomes)),
                ),
                list(fetcher.outcomes),
                [],
            )
        result = await synthesize_combo(
            combo=combo,
            final_urls=final_urls,
            bodies=bodies,
            llm=llm,
            max_attempts=max_attempts,
            fetch_summary=_build_fetch_summary(list(fetcher.outcomes)),
        )
        hashes = []
        if result.status == "succeeded":
            hashes = [_url_hash(normalized_by_url.get(item.url, item.url))]
        return result, list(fetcher.outcomes), hashes
    return (
        ComboResult(
            status="skipped",
            skip_reason="champion_fetch_failed",
            markdown=None,
            fetch_summary=_build_fetch_summary(list(fetcher.outcomes)),
        ),
        list(fetcher.outcomes),
        [],
    )


async def _execute_combo_logic(
    *,
    snapshot: dict,
    combo: ComboInput,
    fetcher: _RecordingFetcher,
    llm: GenerateLlm,
    select_k: int,
    max_attempts: int,
    max_prompt_chars: int,
    fetch_concurrency: int = _DEFAULT_FETCH_CONCURRENCY,
    run_id: int,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> tuple[ComboResult, list[FetchOutcome], list[str]]:
    """组合事务外执行：选 N → 只抓入选 → 预算淘汰 → 单阶段合成。

    可测中间层：Stage C worker 调用本函数，测试直接注入 stub fetcher / Fake LLM。
    - 未入选 URL 不抓取（fetch_status 保持 not_attempted，由落库端不改动）。
    - 抓取失败或正文为空不入 bodies；预算淘汰从低优先级尾部剔除，
      被淘汰 URL 不标失败（台账仍记抓取成功，不进最终 URL 集）。
    - 0 最终 URL / JSON invalid_output / 非 retryable LLM 错误均落到
      ComboResult.status ∈ {succeeded, skipped}（models 约束仅这两态）。
    - 返回 (result, fetch_outcomes, llm_url_hashes)；llm_url_hashes 为最终
      参与单阶段 LLM 输入的 URL 的 SHA-256(normalized_url)，供落库反查 id。
    """
    if snapshot.get("analysis_dimension") in {"source_champion", "global_champion"}:
        return await _execute_champion_logic(
            snapshot=snapshot,
            combo=combo,
            fetcher=fetcher,
            llm=llm,
            max_attempts=max_attempts,
            max_prompt_chars=max_prompt_chars,
            run_id=run_id,
        )

    normalized_by_url = {
        str(item["url"]): str(item.get("normalized_url") or item["url"])
        for item in snapshot.get("urls") or []
    }

    # cross_source_type 已在清单阶段冻结 K_effective 和各信源代表，不再二次截断。
    frozen_snapshots = [
        _combo_url_snapshot(item, normalized_by_url.get(item.url, item.url))
        for item in combo.urls
    ]
    snapshots = (
        frozen_snapshots
        if snapshot.get("analysis_dimension") == "cross_source_type"
        else select_combo_urls(frozen_snapshots, select_k=select_k)
    )

    # 2) 并发抓入选 URL（信号量限制并发防过载；结果按 URL 落 bodies，
    #    与完成顺序无关。quoted_texts 透传供正文抽取加权）
    fetch_semaphore = asyncio.Semaphore(max(1, fetch_concurrency))

    async def _fetch_one(snapshot_item: dict) -> tuple[str, str | None]:
        url = snapshot_item["url"]
        async with fetch_semaphore:
            outcome = await fetcher.fetch_once(
                url,
                quoted_texts=tuple(snapshot_item.get("quoted_texts") or ()),
            )
        if outcome.ok and outcome.text and outcome.text.strip():
            return url, outcome.text
        return url, None

    fetched = await asyncio.gather(*(_fetch_one(item) for item in snapshots))
    bodies = {url: text for url, text in fetched if text is not None}

    # 3) 预算淘汰：骨架 Markdown 单阶段使用同一最终 URL 集
    final_urls = fit_urls_to_context_budget(
        combo.urls,
        bodies,
        build_json_prompt=lambda urls: build_skeleton_synthesize_markdown_user_prompt(
            combo=combo, urls=urls, bodies=bodies
        ),
        build_markdown_prompt=lambda urls: build_skeleton_synthesize_markdown_user_prompt(
            combo=combo, urls=urls, bodies=bodies
        ),
        max_prompt_chars=max_prompt_chars,
        min_distinct_domains=(
            2 if snapshot.get("analysis_dimension") == "cross_source_type" else 1
        ),
        protected_urls=set(
            (snapshot.get("selection") or {}).get("representative_urls") or ()
        ),
    )

    # 4) 单阶段合成；非 retryable LLM 错误映射为 skipped（models 仅允许
    #    succeeded/skipped，SPEC §13「failed 或现有等价失败态」）。
    #    fetch_summary 用真实抓取台账（含失败），guide 行 fetch_* 保持台账事实。
    fetch_summary = _build_fetch_summary(list(fetcher.outcomes))
    if snapshot.get("analysis_dimension") == "cross_source_type":
        remaining_domains = {
            item.normalized_domain
            for item in final_urls
            if item.normalized_domain
        }
        if len(remaining_domains) < 2:
            return (
                ComboResult(
                    status="skipped",
                    skip_reason="insufficient_sources_after_fetch_or_budget",
                    markdown=None,
                    fetch_summary=fetch_summary,
                ),
                list(fetcher.outcomes),
                [],
            )
    try:
        result = await synthesize_combo(
            combo=combo,
            final_urls=final_urls,
            bodies=bodies,
            llm=llm,
            max_attempts=max_attempts,
            fetch_summary=fetch_summary,
            sleep=sleep,
        )
    except GenerateLlmError as exc:
        logger.warning(
            "骨架阶段C组合LLM失败 run_id=%s 域名=%s 类型=%s code=%s "
            "message=%s 已映射为 skipped/llm_error",
            run_id,
            combo.normalized_domain,
            combo.article_type.code,
            exc.code,
            str(exc)[:200],
        )
        result = ComboResult(
            status="skipped",
            skip_reason="llm_error",
            markdown=None,
            fetch_summary=fetch_summary,
        )
    llm_url_hashes: list[str] = []
    if result.status == "succeeded":
        llm_url_hashes = [
            _url_hash(normalized_by_url.get(u.url, u.url))
            for u in final_urls
        ]

    return result, list(fetcher.outcomes), llm_url_hashes


def _normalize_method_counts(raw: dict[str, int] | None) -> dict[str, int]:
    counts = dict(raw or {})
    return {
        "trafilatura": int(counts.get("trafilatura", 0)),
        "playwright": int(counts.get("playwright", 0)),
    }


def _merge_platform_counts(urls: list[ComboUrlInput]) -> dict[str, int]:
    merged: dict[str, int] = {}
    for item in urls:
        for platform, count in item.ai_platform_counts.items():
            merged[platform] = merged.get(platform, 0) + int(count)
    return merged


def _hash_by_url(snapshot: dict) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for item in snapshot.get("urls") or []:
        url = str(item["url"])
        normalized = str(item.get("normalized_url") or url)
        mapping[url] = _url_hash(normalized)
    return mapping


def _fetch_outcome_updates(
    snapshot: dict, outcomes: list[FetchOutcome]
) -> list[skeleton_repo.FetchOutcomeUpdate]:
    hashes = _hash_by_url(snapshot)
    updates: list[skeleton_repo.FetchOutcomeUpdate] = []
    for outcome in outcomes:
        url_hash = hashes.get(outcome.url)
        if not url_hash:
            continue
        if outcome.ok and outcome.method:
            updates.append(
                skeleton_repo.FetchOutcomeUpdate(
                    url_hash=url_hash,
                    status="succeeded",
                    method=outcome.method,
                    error=None,
                )
            )
            continue
        error = outcome.fallback_error or outcome.primary_error or "fetch_failed"
        updates.append(
            skeleton_repo.FetchOutcomeUpdate(
                url_hash=url_hash,
                status="skipped",
                method=None,
                error=error[:64],
            )
        )
    return updates


def _guide_row(
    *,
    ctx: _TaskContext,
    combo: ComboInput,
    result: ComboResult,
    model_name: str | None,
    llm_url_hashes: list[str],
    fetch_outcomes: list[FetchOutcome],
    url_id_by_hash: Mapping[str, int] | None = None,
) -> dict[str, Any]:
    """组装 guide 行；新结果 guide_json 为空，llm_input_url_ids 仅成功时有值。"""
    summary = result.fetch_summary
    guide_markdown = result.markdown if result.status == "succeeded" else None
    guide_json = result.guide_json if result.status == "succeeded" else None
    llm_input_url_ids: list[int] | None = None
    if result.status == "succeeded" and url_id_by_hash:
        llm_input_url_ids = [
            url_id_by_hash[url_hash]
            for url_hash in llm_url_hashes
            if url_hash in url_id_by_hash
        ]
        if not llm_input_url_ids:
            llm_input_url_ids = None
    selection_summary = dict(ctx.snapshot.get("selection") or {})
    selection_summary["attempts"] = [
        {
            "url": outcome.url,
            "ok": outcome.ok,
            "method": outcome.method,
            "error": outcome.fallback_error or outcome.primary_error,
        }
        for outcome in fetch_outcomes
    ]
    guide_urls = combo.urls
    if ctx.snapshot.get("analysis_dimension") in {"source_champion", "global_champion"}:
        candidates = list(ctx.snapshot.get("candidates") or ctx.snapshot.get("urls") or [])
        original = (ctx.snapshot.get("selection") or {}).get("original_champion")
        selected = next(
            (outcome.url for outcome in fetch_outcomes if outcome.ok), None
        )
        rank = next(
            (
                int(item.get("rank") or index)
                for index, item in enumerate(candidates, start=1)
                if selected and str(item.get("url")) == selected
            ),
            None,
        )
        original_score = next(
            (
                item.get("global_score") or item.get("source_score")
                for item in candidates
                if str(item.get("normalized_url")) == str(original)
            ),
            None,
        )
        selected_score = next(
            (
                item.get("global_score") or item.get("source_score")
                for item in candidates
                if selected and str(item.get("url")) == selected
            ),
            None,
        )
        gap = None
        if original_score is not None and selected_score is not None:
            gap = str(
                (Decimal(str(original_score)) - Decimal(str(selected_score))).quantize(
                    Decimal("0.001")
                )
            )
        selection_summary.update(
            {
                "original_champion": original,
                "selected_article": selected,
                "fallback_rank": rank,
                "score_gap": gap,
                "selection_reason": (
                "top_ranked"
                if selected and str(selected) == str(next((item.get("url") for item in candidates), ""))
                else "near_top_fallback" if selected else "no_eligible_fallback"
                ),
            }
        )
        guide_urls = [item for item in combo.urls if item.url == selected]
    return {
        "skeleton_task_id": ctx.task_id,
        "tenant_id": ctx.tenant_id,
        "status": result.status,
        "skip_reason": result.skip_reason,
        "url_count": len(guide_urls),
        "citation_count": sum(int(item.citation_count) for item in guide_urls),
        "ai_platform_counts": _merge_platform_counts(guide_urls),
        "fetch_total": summary.total,
        "fetch_succeeded": summary.succeeded,
        "fetch_method_counts": _normalize_method_counts(summary.method_counts),
        "guide_markdown": guide_markdown,
        "guide_json": guide_json,
        "llm_input_url_ids": llm_input_url_ids,
        "selection_summary": selection_summary,
        "model_name": model_name,
        "prompt_version": SKELETON_SYNTHESIZE_PROMPT_VERSION,
    }


def _persist_success(
    session_factory: Callable[[], Session],
    *,
    ctx: _TaskContext,
    claimed_attempt: int,
    combo: ComboInput,
    result: ComboResult,
    fetch_outcomes: list[FetchOutcome],
    llm_url_hashes: list[str],
    model_name: str | None,
    now: datetime,
) -> Literal["succeeded", "skipped"]:
    updates = _fetch_outcome_updates(ctx.snapshot, fetch_outcomes)
    skipped = result.status != "succeeded"
    db = session_factory()
    try:
        if not tasks_repo.complete_running_attempt(
            db,
            ctx.task_id,
            claimed_attempt=claimed_attempt,
            status="succeeded",
            now=now,
        ):
            db.rollback()
            return "skipped"
        if updates:
            skeleton_repo.bulk_update_fetch_outcomes(
                db, run_id=ctx.run_id, outcomes=updates
            )
        # 短事务内反查最终 URL 的 classification id，组装 guide.llm_input_url_ids
        url_id_by_hash: dict[str, int] = {}
        if not skipped and llm_url_hashes:
            url_id_by_hash = skeleton_repo.list_url_classification_ids(
                db, run_id=ctx.run_id, url_hashes=llm_url_hashes
            )
            if len(url_id_by_hash) < len(set(llm_url_hashes)):
                logger.warning(
                    "骨架组合反查分类行未全覆盖 run_id=%s task_id=%s "
                    "请求hash=%d 命中=%d（数据不一致时 llm_input_url_ids 降级）",
                    ctx.run_id,
                    ctx.task_id,
                    len(set(llm_url_hashes)),
                    len(url_id_by_hash),
                )
        skeleton_repo.insert_guides(
            db,
            [
                _guide_row(
                    ctx=ctx,
                    combo=combo,
                    result=result,
                    model_name=model_name,
                    llm_url_hashes=llm_url_hashes,
                    fetch_outcomes=fetch_outcomes,
                    url_id_by_hash=url_id_by_hash,
                )
            ],
        )
        increment_ok = skeleton_repo.atomic_increment_after_combo(
            db,
            run_id=ctx.run_id,
            succeeded_delta=0 if skipped else 1,
            skipped_delta=1 if skipped else 0,
        )
        if not increment_ok:
            db.rollback()
            return "skipped"
        skeleton_repo.try_finalize_run(db, run_id=ctx.run_id, now=now)
        db.commit()
        return "succeeded"
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def _persist_failure(
    session_factory: Callable[[], Session],
    *,
    ctx: _TaskContext,
    claimed_attempt: int,
    now: datetime,
    summary: dict,
) -> Literal["failed", "skipped"]:
    db = session_factory()
    try:
        if not tasks_repo.complete_running_attempt(
            db,
            ctx.task_id,
            claimed_attempt=claimed_attempt,
            status="failed",
            now=now,
            error_summary=summary,
        ):
            db.rollback()
            return "skipped"
        if ctx.run_missing:
            db.commit()
            return "failed"
        if not skeleton_repo.atomic_increment_after_combo(
            db, run_id=ctx.run_id, failed_delta=1
        ):
            db.rollback()
            return "skipped"
        skeleton_repo.try_finalize_run(db, run_id=ctx.run_id, now=now)
        db.commit()
        return "failed"
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def persist_lease_exhausted_failure(
    session_factory: Callable[[], Session],
    task_id: int,
    *,
    now: datetime,
) -> bool:
    """lease 耗尽：CAS 失败 combo task 并计 combo_failed。"""
    db = session_factory()
    try:
        task = tasks_repo.get_by_id(db, task_id)
        if task is None or task.is_deleted or task.kind != "combo":
            db.rollback()
            return False
        run = db.get(SkeletonAnalysisRun, int(task.run_id))
        run_missing = run is None or bool(run.is_deleted)
        summary = build_error_summary(message="lease_exhausted", stage="pipeline")
        if not tasks_repo.fail_expired_task(
            db, task_id, now=now, error_summary=summary
        ):
            db.rollback()
            return False
        parent_running = (
            not run_missing and run is not None and run.status == "running"
        )
        if parent_running and not skeleton_repo.atomic_increment_after_combo(
            db, run_id=int(task.run_id), failed_delta=1
        ):
            db.rollback()
            return False
        if parent_running:
            skeleton_repo.try_finalize_run(db, run_id=int(task.run_id), now=now)
        db.commit()
        return True
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def _fail_after_claim(
    session_factory: Callable[[], Session],
    *,
    ctx: _TaskContext,
    claimed_attempt: int,
    now: datetime,
    message: str,
    stage: str,
    exc: BaseException | None = None,
) -> Literal["failed", "skipped"]:
    return _persist_failure(
        session_factory,
        ctx=ctx,
        claimed_attempt=claimed_attempt,
        now=now,
        summary=build_error_summary(message=message, stage=stage, exc=exc),
    )


async def _analyze_combo_async(
    *,
    snapshot: dict,
    combo: ComboInput,
    llm: GenerateLlm,
    runtime: PlaywrightRuntime,
    fetcher_factory: FetcherFactory | None,
    fetch_timeout: float,
    max_bytes: int,
    max_chars: int,
    run_id: int,
    select_k: int,
    max_attempts: int,
    max_prompt_chars: int,
    fetch_concurrency: int = _DEFAULT_FETCH_CONCURRENCY,
) -> tuple[ComboResult, list[FetchOutcome], list[str]]:
    allowed = {item.url for item in combo.urls}
    policy = UrlSecurityPolicy(allowed, _default_dns_resolver)
    timeout = httpx.Timeout(fetch_timeout)
    async with _build_fetch_http_client(timeout) as http_client:
        if fetcher_factory is not None:
            inner = fetcher_factory(
                runtime=runtime,
                security_policy=policy,
                http_client=http_client,
                allowed_urls=allowed,
            )
        else:
            inner = TieredUrlFetcher(
                http_client=http_client,
                playwright_runtime=runtime,
                security_policy=policy,
                max_bytes=max_bytes,
                max_chars=max_chars,
            )
        fetcher = _RecordingFetcher(inner)
        return await _execute_combo_logic(
            snapshot=snapshot,
            combo=combo,
            fetcher=fetcher,
            llm=llm,
            select_k=select_k,
            max_attempts=max_attempts,
            max_prompt_chars=max_prompt_chars,
            fetch_concurrency=fetch_concurrency,
            run_id=run_id,
        )


def execute_combo_task(
    session_factory: Callable[[], Session],
    task_id: int,
    *,
    fetcher_factory: FetcherFactory | None = None,
    chromium_provider: Callable[[], PlaywrightRuntime] | None = None,
    settings: Any | None = None,
) -> Literal["succeeded", "failed", "skipped"]:
    cfg = _cfg(settings)
    now = now_store()
    claimed = _claim(session_factory, task_id, now=now, settings=cfg)
    if claimed is None:
        return "skipped"

    ctx: _TaskContext | None = None
    combo: ComboInput | None = None
    result: ComboResult | None = None
    fetch_outcomes: list[FetchOutcome] = []
    try:
        ctx = _load_context(
            session_factory, task_id=task_id, claimed_run_id=claimed.run_id
        )
        if ctx is None:
            ctx = _recover_context_from_claimed(session_factory, claimed)
            if ctx is None:
                return "skipped"
            return _fail_after_claim(
                session_factory,
                ctx=ctx,
                claimed_attempt=claimed.attempt_count,
                now=now,
                message="run_or_project_unavailable",
                stage="context",
            )
        if ctx.unauthorized:
            return _fail_after_claim(
                session_factory,
                ctx=ctx,
                claimed_attempt=claimed.attempt_count,
                now=now,
                message="run_or_project_unavailable",
                stage="context",
            )

        combo = _combo_from_context(ctx)
        logger.info(
            "[骨架分析] 组合开始 task_id=%s run_id=%s 域名=%s 类型=%s URL总数=%d",
            task_id,
            ctx.run_id,
            combo.normalized_domain,
            combo.article_type.code,
            len(combo.urls),
        )
        select_k = _params_int(ctx.params, "select_k", _DEFAULT_SELECT_K)
        if select_k < 1:
            select_k = _DEFAULT_SELECT_K
        max_attempts = _settings_int(cfg, "GEO_GENERATE_LLM_MAX_ATTEMPTS", 3)
        fetch_concurrency = _settings_int(
            cfg, "GEO_GENERATE_SKELETON_PLAYWRIGHT_CONCURRENCY", _DEFAULT_FETCH_CONCURRENCY
        )
        fetch_timeout = float(
            _params_int(ctx.params, "fetch_timeout_seconds", _DEFAULT_FETCH_TIMEOUT)
        )
        max_bytes = _params_int(ctx.params, "fetch_max_bytes", _DEFAULT_MAX_BYTES)
        max_chars = _params_int(ctx.params, "fetch_max_chars", _DEFAULT_MAX_CHARS)
        llm = _build_synthesize_llm(
            cfg,
            run_id=ctx.run_id,
            project_id=ctx.project_id,
            tenant_id=ctx.tenant_id,
        )
        provider = chromium_provider or (
            lambda: get_process_playwright_runtime(settings)
        )
        runtime = provider()
        result, fetch_outcomes, llm_hashes = run_on_process_loop(
            _analyze_combo_async(
                snapshot=ctx.snapshot,
                combo=combo,
                llm=llm,
                runtime=runtime,
                fetcher_factory=fetcher_factory,
                fetch_timeout=fetch_timeout,
                max_bytes=max_bytes,
                max_chars=max_chars,
                run_id=ctx.run_id,
                select_k=select_k,
                max_attempts=max_attempts,
                max_prompt_chars=_DEFAULT_MAX_PROMPT_CHARS,
                fetch_concurrency=fetch_concurrency,
            )
        )
    except Exception as exc:
        logger.exception(
            "[骨架分析] 组合基础设施失败 task_id=%s run_id=%s",
            claimed.task_id,
            claimed.run_id,
        )
        if ctx is None:
            ctx = _recover_context_from_claimed(session_factory, claimed)
            if ctx is None:
                return "skipped"
        return _fail_after_claim(
            session_factory,
            ctx=ctx,
            claimed_attempt=claimed.attempt_count,
            now=now,
            message="combo_failed",
            stage="context",
            exc=exc,
        )

    assert combo is not None
    assert result is not None
    fetch_summary = result.fetch_summary
    logger.info(
        "[骨架分析] 组合执行完成 task_id=%s run_id=%s 域名=%s 类型=%s status=%s "
        "skip_reason=%s URL总数=%d 最终URL=%d 抓取成功=%d/%d",
        claimed.task_id,
        ctx.run_id,
        combo.normalized_domain,
        combo.article_type.code,
        result.status,
        result.skip_reason,
        len(combo.urls),
        len(llm_hashes),
        fetch_summary.succeeded,
        fetch_summary.total,
    )
    try:
        return _persist_success(
            session_factory,
            ctx=ctx,
            claimed_attempt=claimed.attempt_count,
            combo=combo,
            result=result,
            fetch_outcomes=fetch_outcomes,
            llm_url_hashes=llm_hashes,
            model_name=llm.model,
            now=now,
        )
    except Exception as exc:
        logger.exception(
            "[骨架分析] 组合成功事务失败 task_id=%s run_id=%s",
            ctx.task_id,
            ctx.run_id,
        )
        return _fail_after_claim(
            session_factory,
            ctx=ctx,
            claimed_attempt=claimed.attempt_count,
            now=now,
            message="combo_persist_failed",
            stage="persist",
            exc=exc,
        )
