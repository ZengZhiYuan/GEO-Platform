"""单组合 Worker：认领、读缓存正文、事务外两阶段合成、带 fencing 的成功/失败短事务。

Stage C 组合算法（SPEC §6/§7）：快照选 N → 读正文缓存（不再抓取）→
上下文预算兜底淘汰 → 单阶段无工具 synthesize（Markdown 骨架）。
抓取台账由 Stage B 明细行聚合（fetch_total/succeeded/method_counts）。
任务化外壳（认领 / lease / 恢复 / 计数 / 终态）保留自骨架分析逐任务化。
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal

from sqlalchemy.orm import Session

from app.core.timezone import now_store
from app.geo_generate.clients.chromium_process_runtime import run_on_process_loop
from app.geo_generate.article_types import get_skeleton_article_type
from app.geo_generate.models import SkeletonAnalysisRun, SkeletonTask
from app.geo_generate.repositories import skeleton as skeleton_repo
from app.geo_generate.repositories import skeleton_tasks as tasks_repo
from app.geo_generate.services.error_summary import build_error_summary
from app.geo_generate.services.llm import GenerateLlm, GenerateLlmError
from app.geo_generate.services.skeleton import week_push
from app.geo_generate.services.skeleton.combo_types import (
    ComboInput,
    ComboResult,
    ComboUrlInput,
    FetchSummary,
)
from app.geo_generate.services.skeleton.prompts import (
    SKELETON_SYNTHESIZE_PROMPT_VERSION,
    build_skeleton_synthesize_markdown_user_prompt,
)
from app.geo_generate.services.skeleton.run_analysis_input import (
    build_combo_analysis_evidence,
)
from app.geo_generate.services.skeleton.context_budget import (
    fit_urls_to_context_budget,
)
from app.geo_generate.services.skeleton.selection import select_combo_urls
from app.geo_generate.services.skeleton.synthesize import synthesize_combo
from app.geo_monitoring.models import MonitorProject

logger = logging.getLogger(__name__)

_DEFAULT_LEASE_SECONDS = 2100
_DEFAULT_MAX_ATTEMPTS = 2
_DEFAULT_SELECT_K = 30
# 上下文预算上限（SPEC §7 暂不开放配置）
_DEFAULT_MAX_PROMPT_CHARS = 60_000


@dataclass(frozen=True, slots=True)
class _TaskContext:
    task_id: int
    run_id: int
    project_id: int | None
    tenant_id: int | None
    normalized_domain: str
    site_name: str | None
    article_type_code: str | None
    article_subtype_code: str
    article_type_name: str | None
    snapshot: dict
    params: dict
    unauthorized: bool
    run_missing: bool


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
            article_subtype_code=str(task.article_subtype_code or ""),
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
            article_subtype_code=str(task.article_subtype_code or ""),
            article_type_name=task.article_type_name,
            snapshot=dict(task.input_snapshot or {}),
            params=params,
            unauthorized=True,
            run_missing=run_missing,
        )
    finally:
        db.close()


def _combo_from_context(
    ctx: _TaskContext, content_by_hash: Mapping[str, skeleton_repo.ContentCacheHit]
) -> ComboInput:
    """从 task 顶层身份字段重建 combo 输入；正文取自缓存行（Stage C 不再抓取）。

    缓存行缺失的 URL content=None（不参与合成，防御路径）。
    """
    type_code = str(ctx.article_type_code or "")
    article_type = get_skeleton_article_type(type_code)
    if article_type is None:
        raise ValueError(f"unknown article_type_code: {type_code}")
    urls: list[ComboUrlInput] = []
    for item in ctx.snapshot.get("urls") or []:
        url = str(item["url"])
        normalized_url = str(item.get("normalized_url") or url)
        hit = content_by_hash.get(_url_hash(normalized_url))
        urls.append(
            ComboUrlInput(
                url=url,
                title=item.get("title"),
                citation_count=int(item.get("citation_count") or 0),
                ai_platform_counts=dict(item.get("ai_platform_counts") or {}),
                quoted_texts=list(item.get("quoted_texts") or []),
                content=hit.content if hit is not None else None,
            )
        )
    return ComboInput(
        normalized_domain=ctx.normalized_domain,
        site_name=ctx.site_name or ctx.normalized_domain,
        article_type=article_type,
        article_subtype_code=ctx.article_subtype_code,
        urls=urls,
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
    }


def _build_fetch_summary_from_ledger(
    *,
    url_hashes: list[str],
    ledger: Mapping[str, tuple[str, str | None, str | None]],
) -> FetchSummary:
    """从 Stage B 明细行台账聚合 guide fetch_* 字段（SPEC §7 口径）。

    - total = 组合 URL 数（尝试抓取的 URL 数，含成功与缓存命中）；
    - succeeded = fetch_status='succeeded' 的 URL 数（缓存命中计入）；
    - skipped = total - succeeded（异常路径，理论 0）；
    - method_counts 按 fetch_method 聚合（含 'cache'）。
    """
    succeeded = 0
    method_counts: dict[str, int] = {}
    for url_hash in url_hashes:
        status, method, _error = ledger.get(url_hash, ("not_attempted", None, None))
        if status == "succeeded":
            succeeded += 1
            if method:
                method_counts[method] = method_counts.get(method, 0) + 1
    total = len(url_hashes)
    return FetchSummary(
        total=total,
        attempted=total,
        succeeded=succeeded,
        skipped=total - succeeded,
        method_counts=method_counts,
    )


def _normalize_method_counts(raw: dict[str, int] | None) -> dict[str, int]:
    counts = dict(raw or {})
    normalized: dict[str, int] = {}
    for method, count in counts.items():
        normalized[str(method)] = int(count)
    return normalized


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


def _guide_row(
    *,
    ctx: _TaskContext,
    combo: ComboInput,
    result: ComboResult,
    model_name: str | None,
    llm_url_hashes: list[str],
    url_id_by_hash: Mapping[str, int] | None = None,
    analysis_evidence: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """组装 guide 行；guide_json / llm_input_url_ids / analysis_evidence 仅 succeeded 有值。"""
    summary = result.fetch_summary
    guide_markdown = result.markdown if result.status == "succeeded" else None
    guide_json = result.guide_json if result.status == "succeeded" else None
    evidence = analysis_evidence if result.status == "succeeded" else None
    llm_input_url_ids: list[int] | None = None
    if result.status == "succeeded" and url_id_by_hash:
        llm_input_url_ids = [
            url_id_by_hash[url_hash]
            for url_hash in llm_url_hashes
            if url_hash in url_id_by_hash
        ]
        if not llm_input_url_ids:
            llm_input_url_ids = None
    return {
        "skeleton_task_id": ctx.task_id,
        "tenant_id": ctx.tenant_id,
        "status": result.status,
        "skip_reason": result.skip_reason,
        "url_count": len(combo.urls),
        "citation_count": sum(int(item.citation_count) for item in combo.urls),
        "ai_platform_counts": _merge_platform_counts(combo.urls),
        "fetch_total": summary.total,
        "fetch_succeeded": summary.succeeded,
        "fetch_method_counts": _normalize_method_counts(summary.method_counts),
        "guide_markdown": guide_markdown,
        "guide_json": guide_json,
        "llm_input_url_ids": llm_input_url_ids,
        "analysis_evidence": evidence,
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
    llm_url_hashes: list[str],
    model_name: str | None,
    now: datetime,
    analysis_evidence: dict[str, Any] | None = None,
) -> Literal["succeeded", "skipped"]:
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
                    url_id_by_hash=url_id_by_hash,
                    analysis_evidence=analysis_evidence,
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
        terminal = skeleton_repo.try_finalize_run(db, run_id=ctx.run_id, now=now)
        db.commit()
        # 推送在事务提交后执行（外部 HTTP 不进事务）；异常自吞不影响返回值
        week_push.maybe_push_after_finalize(
            db, run_id=ctx.run_id, terminal=terminal, now=now
        )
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
        terminal = skeleton_repo.try_finalize_run(db, run_id=ctx.run_id, now=now)
        db.commit()
        week_push.maybe_push_after_finalize(
            db, run_id=ctx.run_id, terminal=terminal, now=now
        )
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
            terminal = skeleton_repo.try_finalize_run(
                db, run_id=int(task.run_id), now=now
            )
        db.commit()
        if parent_running:
            week_push.maybe_push_after_finalize(
                db, run_id=int(task.run_id), terminal=terminal, now=now
            )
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


class ComboContentMissing(Exception):
    """防御路径：组合全部 URL 无缓存正文（理论不发生，数据异常时明确失败）。"""


async def _execute_combo_logic(
    *,
    snapshot: dict,
    combo: ComboInput,
    llm: GenerateLlm,
    select_k: int,
    max_attempts: int,
    max_prompt_chars: int,
    fetch_summary: FetchSummary,
    run_id: int,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> tuple[ComboResult, list[str], dict[str, Any] | None]:
    """组合事务外执行：选 N → 读缓存正文 → 预算淘汰 → 单阶段合成。

    可测中间层：Stage C worker 调用本函数，测试直接注入 Fake LLM。
    - 正文来自 combo.urls[].content（Stage B 缓存落库，Stage C 不再抓取）；
    - 缓存缺失的 URL 不参与合成；全部缺失 → ComboContentMissing（combo failed）；
    - 预算淘汰从低优先级尾部剔除，被淘汰 URL 不标失败；
    - 返回 (result, llm_url_hashes, analysis_evidence)；llm_url_hashes 为最终
      参与合成 LLM 输入的 URL 的 SHA-256(normalized_url)，供落库反查 id；
      analysis_evidence 为冻结的实际输入证据，仅 succeeded 非 None。
    """
    normalized_by_url = {
        str(item["url"]): str(item.get("normalized_url") or item["url"])
        for item in snapshot.get("urls") or []
    }

    bodies = {item.url: item.content for item in combo.urls if item.content}
    if not bodies:
        raise ComboContentMissing(
            f"combo 全部 URL 无缓存正文 run_id={run_id} 域名={combo.normalized_domain}"
        )

    # 1) 选 N：快照 → select_combo_urls（纯快照，不抓取、不调 LLM）；
    #    未入选 URL 不参与合成（Stage C 无抓取动作，等价于不读其正文）
    snapshots = select_combo_urls(
        [
            _combo_url_snapshot(item, normalized_by_url.get(item.url, item.url))
            for item in combo.urls
        ],
        select_k=select_k,
    )
    selected_urls = {snapshot["url"] for snapshot in snapshots}

    # 2) 预算淘汰：骨架 Markdown 单阶段使用同一最终 URL 集
    final_urls = fit_urls_to_context_budget(
        [u for u in combo.urls if u.url in selected_urls],
        bodies,
        build_json_prompt=lambda urls: build_skeleton_synthesize_markdown_user_prompt(
            combo=combo, urls=urls, bodies=bodies
        ),
        build_markdown_prompt=lambda urls: build_skeleton_synthesize_markdown_user_prompt(
            combo=combo, urls=urls, bodies=bodies
        ),
        max_prompt_chars=max_prompt_chars,
    )

    # 3) 单阶段合成；非 retryable LLM 错误映射为 skipped（models 仅允许
    #    succeeded/skipped）。fetch_summary 用 Stage B 明细台账（含 cache 计数）。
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
    analysis_evidence: dict[str, Any] | None = None
    if result.status == "succeeded":
        llm_url_hashes = [
            _url_hash(normalized_by_url.get(u.url, u.url))
            for u in final_urls
            if bodies.get(u.url)
        ]
        # 冻结实际输入证据（纯函数）：与 guide 同事务保存，供 run 级整体分析
        analysis_evidence = build_combo_analysis_evidence(
            combo=combo,
            final_urls=[u for u in final_urls if bodies.get(u.url)],
            bodies=bodies,
            normalized_by_url=normalized_by_url,
        )

    return result, llm_url_hashes, analysis_evidence


def _load_combo_inputs(
    session_factory: Callable[[], Session],
    *,
    project_id: int,
    run_id: int,
    snapshot: dict,
) -> tuple[dict[str, skeleton_repo.ContentCacheHit], FetchSummary]:
    """读取组合正文缓存与 Stage B 明细台账（同步段，非事务内）。"""
    url_hashes = [
        _url_hash(str(item.get("normalized_url") or item["url"]))
        for item in snapshot.get("urls") or []
    ]
    db = session_factory()
    try:
        content_by_hash = skeleton_repo.lookup_contents_by_hashes(
            db, project_id=project_id, url_hashes=url_hashes
        )
        ledger = skeleton_repo.list_classification_fetch_ledger(
            db, run_id=run_id, url_hashes=url_hashes
        )
        return content_by_hash, _build_fetch_summary_from_ledger(
            url_hashes=url_hashes, ledger=ledger
        )
    finally:
        db.close()


def execute_combo_task(
    session_factory: Callable[[], Session],
    task_id: int,
    *,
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

        content_by_hash, fetch_summary = _load_combo_inputs(
            session_factory,
            project_id=ctx.project_id,
            run_id=ctx.run_id,
            snapshot=ctx.snapshot,
        )
        combo = _combo_from_context(ctx, content_by_hash)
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
        llm = _build_synthesize_llm(
            cfg,
            run_id=ctx.run_id,
            project_id=ctx.project_id,
            tenant_id=ctx.tenant_id,
        )
        result, llm_hashes, analysis_evidence = run_on_process_loop(
            _execute_combo_logic(
                snapshot=ctx.snapshot,
                combo=combo,
                llm=llm,
                select_k=select_k,
                max_attempts=max_attempts,
                max_prompt_chars=_DEFAULT_MAX_PROMPT_CHARS,
                fetch_summary=fetch_summary,
                run_id=ctx.run_id,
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
            message="combo_content_missing"
            if isinstance(exc, ComboContentMissing)
            else "combo_failed",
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
            llm_url_hashes=llm_hashes,
            model_name=llm.model,
            now=now,
            analysis_evidence=analysis_evidence,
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
