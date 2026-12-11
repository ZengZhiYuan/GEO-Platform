"""run_analysis task 执行链：认领、冻结整体输入、事务外 LLM、fencing 保存与推送收尾。

SPEC（骨架运行整体分析理由）§7.2 / §7.3 / §8：
- 认领复用 skeleton_task 队列 CAS 与 lease fencing；理由非空时不受模型阶段
  次数限制（收尾恢复路径），attempt_count 单调递增；
- 整体输入在数据库短事务内构建并冻结到 task.input_snapshot，提交后才调用
  LLM；恢复执行复用快照，不重读可变缓存；
- 保存理由前在短事务内校验 task 归属 / attempt / lease；推送入口与完成
  task 前再次检查；检查后关闭事务再发外部 HTTP（不承诺 exactly-once）；
- 汇总失败只影响 run_analysis task：父 run 终态、completed_at、combo 计数
  与 guide 均保持不变。
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any, Literal

from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.timezone import now_store
from app.geo_generate.models import SkeletonAnalysisRun, SkeletonTask
from app.geo_generate.repositories import skeleton_tasks as tasks_repo
from app.geo_generate.services.error_summary import build_error_summary
from app.geo_generate.services.skeleton.prompts import (
    SKELETON_RUN_ANALYSIS_PROMPT_VERSION,
    build_skeleton_run_analysis_system_prompt,
    build_skeleton_run_analysis_user_prompt,
)
from app.geo_generate.services.skeleton import week_push
from app.geo_generate.services.skeleton.run_analysis import (
    RunAnalysisBudgetExhausted,
    synthesize_run_analysis,
)
from app.geo_generate.services.skeleton.run_analysis_input import (
    RunAnalysisInputError,
    fit_run_analysis_input,
    load_run_analysis_input,
)
from app.geo_generate.services.llm import GenerateLlm, GenerateLlmError

logger = logging.getLogger(__name__)

_DEFAULT_LEASE_SECONDS = 2100
_DEFAULT_MAX_ATTEMPTS = 2
# 快照类型标记：task.input_snapshot 中区分「初始占位快照」与「已冻结整体输入」
_SNAPSHOT_TYPE = "run_analysis_input"


def _settings_int(settings: Any, name: str, default: int) -> int:
    value = getattr(settings, name, default)
    if value is None:
        return default
    return int(value)


def _cfg(settings: Any | None) -> Any:
    if settings is not None:
        return settings
    return get_settings()


def _build_run_analysis_llm(
    cfg: Any, *, run_id: int, project_id: int, tenant_id: int | None
) -> GenerateLlm:
    """整体分析默认 LLM：failure_context 携带调用链，生产强制配置。"""
    from app.core.llm_failure_log import (
        LLMCallContext,
        LLMFailureSource,
        build_llm_failure_sink,
    )

    context = LLMCallContext.new(
        source=LLMFailureSource.GEO_GENERATE_SKELETON_RUN_ANALYSIS,
        operation="synthesize_run_analysis",
        biz_type="skeleton_analysis_run",
        biz_id=str(run_id),
        project_id=project_id,
        run_id=run_id,
        tenant_id=tenant_id,
    )
    return GenerateLlm.from_settings(
        cfg,
        failure_context=context,
        failure_sink=build_llm_failure_sink(),
    )


def _load_context(
    session_factory: Callable[[], Session], *, task_id: int, claimed_run_id: int
) -> dict[str, Any] | None:
    """读取 task 与 run 上下文（归属 / 租户校验 + 已有理由 + 已冻结快照）。"""
    db = session_factory()
    try:
        task = db.get(SkeletonTask, task_id)
        if task is None or task.is_deleted or task.kind != "run_analysis":
            return None
        run = db.get(SkeletonAnalysisRun, int(task.run_id))
        unauthorized = run is None or run.is_deleted
        tenant_id = task.tenant_id
        project_id: int | None = None
        params: dict = {}
        if not unauthorized:
            if int(run.id) != int(claimed_run_id):
                unauthorized = True
            if run.tenant_id is not None and task.tenant_id != run.tenant_id:
                unauthorized = True
            project_id = int(run.project_id)
            params = dict(run.params or {})
            tenant_id = run.tenant_id
        return {
            "task_id": int(task.id),
            "run_id": int(task.run_id),
            "project_id": project_id,
            "tenant_id": tenant_id,
            "params": params,
            "analysis_reason": (run.analysis_reason or "").strip()
            if run is not None and not run.is_deleted
            else None,
            "snapshot": dict(task.input_snapshot or {}),
            "unauthorized": unauthorized,
        }
    finally:
        db.close()


def _freeze_input_snapshot(
    session_factory: Callable[[], Session],
    *,
    ctx: dict[str, Any],
    claimed_attempt: int,
    settings: Any,
    now: datetime,
) -> dict[str, Any]:
    """构建并冻结整体输入快照；已有快照直接复用（SPEC §6 恢复语义）。

    在同一短事务内完成读取、拟合与 CAS 保存，提交后返回 payload；
    失败抛 RunAnalysisInputError（执行层转 task failed）。
    """
    existing = ctx["snapshot"]
    if existing.get("type") == _SNAPSHOT_TYPE and "payload" in existing:
        return existing["payload"]

    budget = _settings_int(
        settings,
        "GEO_GENERATE_SKELETON_RUN_ANALYSIS_MAX_PROMPT_CHARS",
        int(ctx["params"].get("run_analysis_max_prompt_chars") or 500_000),
    )
    # run.params 冻结预算优先：与创建时口径一致，仅当缺失时回退当前配置
    budget = int(ctx["params"].get("run_analysis_max_prompt_chars") or budget)

    def _render(payload: Any) -> tuple[str, str]:
        return (
            build_skeleton_run_analysis_system_prompt(),
            build_skeleton_run_analysis_user_prompt(payload),
        )

    db = session_factory()
    try:
        payload = load_run_analysis_input(db, run_id=int(ctx["run_id"]))
        fitted = fit_run_analysis_input(
            payload, max_prompt_chars=budget, render=_render
        )
        snapshot = {
            "schema_version": 1,
            "type": _SNAPSHOT_TYPE,
            "prompt_version": SKELETON_RUN_ANALYSIS_PROMPT_VERSION,
            "max_prompt_chars": budget,
            "payload": fitted,
        }
        saved = tasks_repo.save_run_analysis_input(
            db,
            task_id=int(ctx["task_id"]),
            claimed_attempt=claimed_attempt,
            snapshot=snapshot,
            now=now,
        )
        if not saved:
            db.rollback()
            raise RunAnalysisInputError(
                "input_integrity_error", "输入快照保存时 attempt 已失效"
            )
        db.commit()
        return fitted
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def _fail_after_claim(
    session_factory: Callable[[], Session],
    *,
    task_id: int,
    claimed_attempt: int,
    now: datetime,
    message: str,
    exc: BaseException | None = None,
) -> Literal["failed", "skipped"]:
    db = session_factory()
    try:
        ok = tasks_repo.complete_running_attempt(
            db,
            task_id,
            claimed_attempt=claimed_attempt,
            status="failed",
            now=now,
            error_summary=build_error_summary(
                message=message, stage="run_analysis", exc=exc
            ),
        )
        if not ok:
            db.rollback()
            return "skipped"
        db.commit()
        return "failed"
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def execute_run_analysis_task(
    session_factory: Callable[[], Session],
    task_id: int,
    *,
    now: datetime | None = None,
    settings: Any | None = None,
    llm_factory: Callable[..., GenerateLlm] | None = None,
) -> Literal["succeeded", "failed", "skipped"]:
    """run_analysis task 主执行：认领 → 冻结输入 → LLM → 保存理由 → 推送 → 完成。

    认领失败 / 迟到 attempt 返回 skipped；业务输入失败、LLM 预算耗尽或
    非可重试错误返回 failed（只影响汇总 task）；推送失败不改变返回值。
    """
    cfg = _cfg(settings)
    moment = now or now_store()
    lease_seconds = _settings_int(
        cfg, "GEO_GENERATE_SKELETON_COMBO_LEASE_SECONDS", _DEFAULT_LEASE_SECONDS
    )
    max_attempts = _settings_int(
        cfg, "GEO_GENERATE_SKELETON_TASK_MAX_ATTEMPTS", _DEFAULT_MAX_ATTEMPTS
    )

    db = session_factory()
    try:
        claimed = tasks_repo.claim_run_analysis_task(
            db,
            task_id,
            now=moment,
            lease_expires_at=moment + timedelta(seconds=lease_seconds),
            max_attempts=max_attempts,
        )
        if claimed is None:
            db.rollback()
            return "skipped"
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()

    ctx = _load_context(
        session_factory, task_id=task_id, claimed_run_id=claimed.run_id
    )
    if ctx is None or ctx["unauthorized"]:
        return _fail_after_claim(
            session_factory,
            task_id=task_id,
            claimed_attempt=claimed.attempt_count,
            now=now_store(),
            message="run_or_project_unavailable",
        )

    reason: str | None = ctx["analysis_reason"]
    llm_calls = 0
    if not reason:
        try:
            payload = _freeze_input_snapshot(
                session_factory,
                ctx=ctx,
                claimed_attempt=claimed.attempt_count,
                settings=cfg,
                now=now_store(),
            )
        except RunAnalysisInputError as exc:
            logger.warning(
                "[骨架分析] 整体分析输入失败 run_id=%s code=%s",
                claimed.run_id,
                exc.code,
            )
            return _fail_after_claim(
                session_factory,
                task_id=task_id,
                claimed_attempt=claimed.attempt_count,
                now=now_store(),
                message=exc.code,
                exc=exc,
            )

        factory = llm_factory or (
            lambda c: _build_run_analysis_llm(
                c,
                run_id=int(ctx["run_id"]),
                project_id=int(ctx["project_id"] or 0),
                tenant_id=ctx["tenant_id"],
            )
        )
        llm = factory(cfg)
        from app.geo_generate.clients.chromium_process_runtime import (
            run_on_process_loop,
        )

        # LLM 在数据库事务外执行：快照已提交，恢复时复用
        try:
            reason = run_on_process_loop(
                synthesize_run_analysis(input_payload=payload, llm=llm)
            )
            llm_calls = 1
        except RunAnalysisBudgetExhausted as exc:
            return _fail_after_claim(
                session_factory,
                task_id=task_id,
                claimed_attempt=claimed.attempt_count,
                now=now_store(),
                message="run_analysis_budget_exhausted",
                exc=exc,
            )
        except GenerateLlmError as exc:
            return _fail_after_claim(
                session_factory,
                task_id=task_id,
                claimed_attempt=claimed.attempt_count,
                now=now_store(),
                message="run_analysis_llm_error",
                exc=exc,
            )

        saved = _save_reason_fenced(
            session_factory,
            run_id=int(ctx["run_id"]),
            task_id=task_id,
            claimed_attempt=claimed.attempt_count,
            analysis_reason=reason,
        )
        if not saved:
            return "skipped"

    # 推送阶段：短事务检查当前 attempt + lease，检查后关闭事务再发 HTTP
    check_at = now_store()
    db = session_factory()
    try:
        current = tasks_repo.is_current_run_analysis_attempt(
            db, task_id=task_id, claimed_attempt=claimed.attempt_count, now=check_at
        )
    finally:
        db.close()
    if not current:
        logger.warning(
            "[骨架分析] 整体分析推送前 fencing 失败 run_id=%s task_id=%s",
            claimed.run_id,
            task_id,
        )
        return "skipped"
    push_db = session_factory()
    try:
        # 推送内部自带记录短事务与全异常自吞；失败不影响汇总成功
        week_push.push_week_config_for_run(push_db, run_id=int(ctx["run_id"]), now=now_store())
    finally:
        push_db.close()

    complete_at = now_store()
    db = session_factory()
    try:
        still_current = tasks_repo.is_current_run_analysis_attempt(
            db,
            task_id=task_id,
            claimed_attempt=claimed.attempt_count,
            now=complete_at,
        )
        if not still_current:
            db.rollback()
            return "skipped"
        ok = tasks_repo.complete_running_attempt(
            db,
            task_id,
            claimed_attempt=claimed.attempt_count,
            status="succeeded",
            now=complete_at,
        )
        if not ok:
            db.rollback()
            return "skipped"
        db.commit()
        return "succeeded"
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def _save_reason_fenced(
    session_factory: Callable[[], Session],
    *,
    run_id: int,
    task_id: int,
    claimed_attempt: int,
    analysis_reason: str,
) -> bool:
    """fencing 保存理由：短事务内校验 attempt/lease → 写 run（已有不覆盖）。"""
    db = session_factory()
    try:
        ok = save_run_analysis_reason(
            db,
            run_id=run_id,
            task_id=task_id,
            claimed_attempt=claimed_attempt,
            analysis_reason=analysis_reason,
            now=now_store(),
        )
        if not ok:
            db.rollback()
            return False
        db.commit()
        return True
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def save_run_analysis_reason(
    db: Session,
    *,
    run_id: int,
    task_id: int,
    claimed_attempt: int,
    analysis_reason: str,
    now: datetime,
) -> bool:
    """条件写 run.analysis_reason：当前 running attempt + 有效 lease 才允许。

    run 已有理由时不覆盖（返回 True，视为已达成）；迟到 attempt 返回 False。
    仅 flush 不 commit；事务边界由调用方控制。
    """
    current = tasks_repo.is_current_run_analysis_attempt(
        db, task_id=task_id, claimed_attempt=claimed_attempt, now=now
    )
    if not current:
        return False
    run = db.get(SkeletonAnalysisRun, run_id)
    if run is None or run.is_deleted:
        return False
    if (run.analysis_reason or "").strip():
        return True
    run.analysis_reason = analysis_reason
    db.flush()
    return True


def persist_lease_exhausted_failure(
    session_factory: Callable[[], Session], task_id: int, *, now: datetime
) -> bool:
    """lease 耗尽（理由未保存）：仅 CAS 失败汇总 task，不改父 run 与 combo 计数。"""
    db = session_factory()
    try:
        task = tasks_repo.get_by_id(db, task_id)
        if task is None or task.is_deleted or task.kind != "run_analysis":
            db.rollback()
            return False
        summary = build_error_summary(
            message="lease_exhausted", stage="run_analysis"
        )
        if not tasks_repo.fail_expired_task(
            db, task_id, now=now, error_summary=summary
        ):
            db.rollback()
            return False
        db.commit()
        return True
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


__all__ = [
    "execute_run_analysis_task",
    "persist_lease_exhausted_failure",
    "save_run_analysis_reason",
]
