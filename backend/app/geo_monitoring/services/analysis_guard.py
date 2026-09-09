"""分析阶段并发写保护：advisory lock + execution token fencing + 有限死锁重试。

生产死锁根因（psycopg2 DeadlockDetected, e3q8）：同一 Run 至少两个分析事务
并发执行（stale 自动重入队后旧 worker 仍在跑；补录 force 重算），写阶段
（DomainSourceType 缓存 upsert、ObservationCitation 回写、AgentExecution /
PlatformInsight / run 状态）之间没有数据库级互斥，多语句加锁顺序随执行交错
变化形成循环等待。单条 CASE UPDATE 只能保证单语句加锁顺序，不能消除跨语句
死锁。

本模块约定：

- ``pg_advisory_xact_lock``（63 位稳定哈希键，命名空间 + run_id 映射，见
  ``_analysis_advisory_lock_key``）只覆盖短写事务：进入临界区后先做 execution
  token 校验再执行写函数，commit 时自动释放锁。LLM 调用必须在锁外（调用方
  保证：compute 阶段与 persist 阶段拆开）。
- execution token 在 ``begin_run_analysis`` 认领时写入
  ``result_json.analysis_runtime.execution_token``（行锁内，原子）；stale 接管
  产生新执行时旧 token 失效。写入引用 / 缓存 / 分析状态 / 执行记录前必须持有
  当前 token，否则抛 :class:`AnalysisExecutionFenced` 安全退出。
- **校验与写入原子化（防 TOCTOU）**：token 校验以 ``SELECT ... FOR UPDATE``
  锁定 MonitorRun 行并持有至 commit，与 ``begin_run_analysis`` 的认领行锁互斥。
  旧执行校验通过后，新执行无法在旧执行提交前完成认领——旧执行写入必发生在
  新执行认领之前（作为当时的 current 执行），新执行随后覆盖；新执行先认领
  时旧执行的校验直接 fenced。不存在“校验通过后再被换 token”的窗口。
- 死锁（SQLSTATE 40P01 / psycopg2 DeadlockDetected）仅对短写事务有限重试：
  rollback 后指数退避，最多 ``max_retries`` 次；不重试 LLM 分类、整轮 LangGraph
  分析或非死锁错误。
- SQLite 测试环境没有 advisory lock / FOR UPDATE：跳过加锁 SQL，保留 token
  校验语义。
"""

from __future__ import annotations

import hashlib
import logging
import time
from contextlib import contextmanager
from typing import Any, Callable

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.geo_monitoring.models import MonitorRun

logger = logging.getLogger(__name__)

# advisory lock 键命名空间前缀（与 run_id 组合哈希为 63 位 bigint 锁键）。
# 与 schedules.py / work_citation_projection_dispatch.py 的锁键映射约定一致。
_ADVISORY_LOCK_NAMESPACE = "analysis-write"


def _analysis_advisory_lock_key(run_id: int) -> int:
    """把 run_id 稳定映射为 63 位 advisory lock 键（SHA-256 截断哈希）。

    MonitorRun 主键是 BIGINT：不能缩窄为 int4（run_id > 2^31-1 时
    pg_advisory_xact_lock 抛 integer out of range）。截断哈希不是无损映射：
    极端情况下不同 run_id 可能碰撞到同一键，只造成同键额外串行化
    （安全方向），概率可忽略。
    """
    digest = hashlib.sha256(
        f"{_ADVISORY_LOCK_NAMESPACE}:{run_id}".encode("utf-8")
    ).digest()[:8]
    return int.from_bytes(digest, "big") & 0x7FFFFFFFFFFFFFFF


class AnalysisExecutionFenced(Exception):
    """当前分析的 execution token 已被更新的执行取代，必须安全退出。

    旧 worker 不得再写引用、缓存、分析状态或执行记录；调用方捕获后应记日志
    并静默返回，不再把新执行的状态改写为 failed。
    """


def _is_deadlock(exc: BaseException) -> bool:
    """判断异常是否为 PostgreSQL DeadlockDetected（SQLSTATE 40P01）。"""
    try:
        from psycopg2.errors import DeadlockDetected
    except ImportError:  # 非 PG 环境未安装 psycopg2
        DeadlockDetected = None
    if DeadlockDetected is not None and isinstance(exc, DeadlockDetected):
        return True
    orig = getattr(exc, "orig", None)
    if orig is None:
        return False
    if DeadlockDetected is not None and isinstance(orig, DeadlockDetected):
        return True
    return getattr(orig, "pgcode", None) == "40P01"


def current_execution_token(db: Session, run_id: int) -> str | None:
    """读取 run 当前 execution token（全新 SELECT，避免 identity map 旧快照）。

    以 ``FOR UPDATE`` 锁定 MonitorRun 行并持有至事务提交：与
    ``begin_run_analysis`` 的认领行锁互斥，保证「校验 token」与「本事务内后续
    写入」相对认领原子化（防 TOCTOU）。run 不存在或无 analysis_runtime 时
    返回 None（视为无认领/legacy）。SQLite 下 FOR UPDATE 为 no-op。
    """
    row = db.execute(
        select(MonitorRun.result_json)
        .where(MonitorRun.id == run_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if row is None:
        return None
    runtime = (row or {}).get("analysis_runtime") or {}
    return runtime.get("execution_token")


def require_execution_token(db: Session, run_id: int, execution_token: str | None) -> None:
    """校验 ``execution_token`` 仍是 run 的当前 token；否则抛 fenced。

    token 为 None 且 run 无 token（无认领的 legacy/测试直调）时放行；
    run 已有 token 时无 token 调用必须被 fence，避免盲写覆盖新执行。
    """
    if current_execution_token(db, run_id) != execution_token:
        raise AnalysisExecutionFenced(
            f"analysis execution superseded run_id={run_id} token={execution_token}"
        )


@contextmanager
def analysis_write_lock(
    db: Session,
    run_id: int,
    execution_token: str | None,
):
    """advisory lock（仅 PostgreSQL）+ execution token 校验的写临界区。

    锁在事务内自动生效、commit/rollback 自动释放；进入临界区后必须重新校验
    token：新执行认领发生在锁外，只有持有当前 token 的执行才允许写入。
    token 校验以 FOR UPDATE 锁定 MonitorRun 行并持有至 commit，与认领互斥，
    消除「校验通过后被换 token」的 TOCTOU 窗口。
    """
    if db.get_bind().dialect.name == "postgresql":
        db.execute(
            text("SELECT pg_advisory_xact_lock(:lock_key)"),
            {"lock_key": _analysis_advisory_lock_key(run_id)},
        )
    require_execution_token(db, run_id, execution_token)
    yield


def persist_analysis_write(
    db: Session,
    run_id: int,
    execution_token: str | None,
    write_fn: Callable[[Session], Any],
    *,
    max_retries: int = 3,
    base_delay_seconds: float = 0.2,
    max_delay_seconds: float = 2.0,
) -> None:
    """在 advisory lock + token 校验保护下执行短写事务；40P01 有限指数退避重试。

    ``write_fn`` 必须只做短数据库写入且可重入（内部重新查询所需行，不依赖
    session 里可能已过期的对象）；每次重试前 rollback + expire_all 保证干净
    起点。死锁以外的异常与 fenced 一律直接抛出，绝不盲目重试整轮分析。
    """
    for attempt in range(1, max_retries + 1):
        try:
            db.rollback()
            db.expire_all()
            with analysis_write_lock(db, run_id, execution_token):
                write_fn(db)
                db.commit()
            return
        except AnalysisExecutionFenced:
            db.rollback()
            raise
        except Exception as exc:  # noqa: BLE001
            db.rollback()
            if not _is_deadlock(exc) or attempt >= max_retries:
                raise
            delay = min(base_delay_seconds * (2 ** (attempt - 1)), max_delay_seconds)
            logger.warning(
                "analysis write deadlock retry run_id=%s token=%s attempt=%d/%d "
                "sqlstate=40P01 backoff=%.3fs",
                run_id,
                execution_token,
                attempt,
                max_retries,
                delay,
            )
            time.sleep(delay)
    raise AssertionError("unreachable")
