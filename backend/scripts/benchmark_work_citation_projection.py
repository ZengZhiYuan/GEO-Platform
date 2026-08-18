"""作品引用投影单项目 300 件容量验收脚本（brief Step 6，TDD 驱动）。

场景固定（设计 §17.4 / brief Step 4）：
- 300 件不同作品、同一项目、30 天事实回填窗口；
- 一个正常同项目 P0 Run（30 件作品，i % 10 == 0，Run 通道）；
- 全局在飞上限 8（P0 预留 1、P1 预留 7，config 默认）；
- 独立 link-check 队列：作品新发现即派发（``dispatch_not_before = requested_at``）；
- 故障注入作为独立场景（``--scenario fault-injection``），不放松无故障 SLA。

安全门禁（硬约束）：
- 默认 dry-run：只输出 seed 计划 JSON，不连接、不写入任何数据库；
- 只有 ``--execute --confirm-isolated-db`` 同时提供才写入；
- 数据库名必须匹配 ``benchmark|capacity|test`` 前缀且不在黑名单，方言必须为
  PostgreSQL；SQLite 与其他方言一律拒绝（绝不静默降级）；
- 执行前再次校验目标库投影相关表为空；任何违规直接退出，不写库。

执行方式：通过 ``session_factory`` 在进程内驱动 Task 2 的
``request_work_projection``、Task 4 Dispatcher（``dispatch_available_projection_tasks``）
与 Task 5 Actors（``execute_work_projection`` / ``execute_run_projection``）；
Broker 发送被替换为进程内队列（stub broker 不投递，补丁 Actor 的 ``send``）。
容量运行必须由用户显式授权并提供隔离 PostgreSQL（本脚本自身不做任何付费调用）。
"""

from __future__ import annotations

import argparse
import json
import os
import queue
import re
import statistics
import sys
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# ---------------------------------------------------------------------------
# 场景常量与验收阈值（brief Step 4 / Step 6 期望值）
# ---------------------------------------------------------------------------

SCENARIO = {
    "works": 300,
    "projects": 1,
    "backfill_days": 30,
    "max_in_flight": 8,
    "p0_runs": 1,
    "link_check_queue": "independent",
}

_WORKERS = 8  # 在飞上限 8：7 个作品 Actor + 1 个 Run Actor 的进程内并发

# 连接池预算必须覆盖并发峰值（8 Actor 各 1 claim 会话 + 1 交换连接，
# 加上采样与派发会话），并留足余量；在飞上限由 max_active 指标（SQL 计数
# dispatched/running 且租约有效）独立强制 8 槽，与连接池大小解耦。
_POOL_SIZE = 20
_POOL_MAX_OVERFLOW = 5
_POOL_TIMEOUT_SECONDS = 30

# seed 会写入的全部表：任一存在且有数据即拒绝（空库检查覆盖全部写入面）
_SEED_WRITE_TABLES = (
    "geo_monitor_project",
    "geo_prompt_set",
    "geo_prompt",
    "geo_ai_platform",
    "geo_monitor_run",
    "geo_tracked_work",
    "geo_tracked_work_url_alias",
    "geo_observation",
    "geo_observation_citation",
    "geo_work_citation_work_projection_state",
    "geo_work_citation_project_projection_state",
    "geo_work_citation_projection_state",
    "geo_work_citation_event",
    "geo_work_citation_daily",
)

# 隔离数据库名白名单（必须包含以下词之一）与黑名单（即使包含也拒绝）
_ISOLATED_NAME_RE = re.compile(r"(benchmark|capacity|test)")
_BLOCKLIST = frozenset(
    {
        "postgres",
        "geo",
        "geo_platform",
        "shipu_geo",
        "production",
        "prod",
        "dev",
        "geo_dev",
        "geo_prod",
    }
)

_NO_FAULT_WORKS_AT_900S = 285
_NO_FAULT_WORKS_AT_1800S = 300

# 脱敏生产量级事实形态（设计 §17.4「每件作品按默认 30 天窗口匹配脱敏
# 生产量级事实」）：12 个历史 run 均匀散布在 30 天窗口内（now - 3d ..
# now - 25d），每个 run 6 条 Observation（6 个 prompt × 2 个平台交替，
# 满足 uq_geo_observation_run_prompt_platform），每条回答引用 50 件作品
# （j % 6 == k 划分，300 件全覆盖），每件作品恰好被每个 run 引用一次
# → 每件作品 12 条事实、12 个业务日（TENS 级；确定性，无随机）。
_HISTORICAL_RUNS = 12
_OBS_PER_RUN = 6


def acceptance_thresholds() -> dict:
    """无故障 SLA（设计 §17.4）：故障注入场景不放松这些阈值。"""
    return {
        "completed_at_900s": _NO_FAULT_WORKS_AT_900S,
        "completed_at_1800s": _NO_FAULT_WORKS_AT_1800S,
        "terminal_failures": 0,
        "p95_ms": 20000,
        "p99_ms": 60000,
        "max_active": SCENARIO["max_in_flight"],
        "duplicate_events": 0,
        "missing_events": 0,
        "fake_zero_snapshots": 0,
        "pool_acquire_timeouts": 0,
    }


# 只有「完成数量」是下界；延迟/最大活动数/错误数均为上界（≤ 阈值）
_MINIMUM_CHECKS = {"completed_at_900s", "completed_at_1800s"}


def metrics_skeleton() -> dict:
    """零值指标骨架：真实容量运行只填充字段，不改变形状（JSON 契约）。"""
    return {
        "scenario": "no-fault",
        "mode": "dry-run",
        "database": {"isolated_gate_passed": None, "reason": None},
        "scenario_constants": dict(SCENARIO),
        "works": SCENARIO["works"],
        "duration_seconds": 1800,
        "elapsed_seconds": 0,
        "completed_at_900s": 0,
        "completed_at_1800s": 0,
        "completed_at_end": 0,
        "terminal_failures": 0,
        "failed_states": 0,
        "lock_timeout_errors": 0,
        "statement_timeout_errors": 0,
        "other_sql_errors": 0,
        "duplicate_events": 0,
        "missing_events": 0,
        "fake_zero_snapshots": 0,
        "max_active": 0,
        "max_active_in_process": 0,
        "latency_ms": {"p50": None, "p95": None, "p99": None, "max": None, "count": 0},
        "pool_checkout_wait_ms": {"p50": None, "p95": None, "max": None},
        "pool_acquire_timeouts": 0,
        "daily_bucket_count": 0,
        "expected_daily_buckets": None,
        "daily_bucket_mismatch": False,
        "run_state_status": {"completed": 0, "failed": 0, "other": 0},
        "fault_injection": {
            "active": False,
            "killed_work_ids": [],
            "recovered_work_ids": [],
        },
        "acceptance": {"accepted": None, "checks": {}},
        "accepted": None,
    }


def evaluate_acceptance(metrics: dict) -> dict:
    """按无故障 SLA 逐项评估；actual 为 None（未运行）一律不达标。"""
    thresholds = acceptance_thresholds()
    checks = {
        "completed_at_900s": {
            "required": thresholds["completed_at_900s"],
            "actual": int(metrics["completed_at_900s"] or 0),
        },
        "completed_at_1800s": {
            "required": thresholds["completed_at_1800s"],
            "actual": int(metrics["completed_at_1800s"] or 0),
        },
        "terminal_failures": {
            "required": 0,
            "actual": int(metrics["terminal_failures"] or 0),
        },
        "latency_p95_ms": {
            "required": thresholds["p95_ms"],
            "actual": metrics["latency_ms"].get("p95"),
        },
        "latency_p99_ms": {
            "required": thresholds["p99_ms"],
            "actual": metrics["latency_ms"].get("p99"),
        },
        "max_active": {
            "required": thresholds["max_active"],
            "actual": int(metrics["max_active"] or 0),
        },
        "duplicate_events": {
            "required": 0,
            "actual": int(metrics["duplicate_events"] or 0),
        },
        "missing_events": {
            "required": 0,
            "actual": int(metrics["missing_events"] or 0),
        },
        "fake_zero_snapshots": {
            "required": 0,
            "actual": int(metrics["fake_zero_snapshots"] or 0),
        },
        "pool_acquire_timeouts": {
            "required": 0,
            "actual": int(metrics["pool_acquire_timeouts"] or 0),
        },
    }
    failed: list[str] = []
    for name, check in checks.items():
        actual = check["actual"]
        if actual is None:
            failed.append(name)
            continue
        if name in _MINIMUM_CHECKS:
            if actual < check["required"]:
                failed.append(name)
        elif actual > check["required"]:
            failed.append(name)
    return {"accepted": not failed, "checks": checks, "failed": failed}


# ---------------------------------------------------------------------------
# 参数与安全门禁
# ---------------------------------------------------------------------------


def parse_args(argv=None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="作品引用投影单项目 300 件容量验收（默认 dry-run seed 计划）"
    )
    parser.add_argument(
        "--execute",
        action="store_true",
        help="执行容量写入（必须与 --confirm-isolated-db 同时提供）",
    )
    parser.add_argument(
        "--confirm-isolated-db",
        action="store_true",
        help="确认目标是隔离测试库（库名含 benchmark/capacity/test，方言为 PostgreSQL）",
    )
    parser.add_argument("--works", type=int, default=SCENARIO["works"])
    parser.add_argument("--backfill-days", type=int, default=SCENARIO["backfill_days"])
    parser.add_argument("--max-in-flight", type=int, default=SCENARIO["max_in_flight"])
    parser.add_argument("--max-duration-seconds", type=int, default=1800)
    parser.add_argument("--json-output", type=str, default=None)
    parser.add_argument(
        "--scenario",
        choices=("no-fault", "fault-injection"),
        default="no-fault",
        help="故障注入独立场景，不放松无故障 SLA",
    )
    return parser.parse_args(argv)


def validate_write_gate(args: argparse.Namespace) -> None:
    """写入门禁：--execute 与 --confirm-isolated-db 必须同时存在。"""
    parser = argparse.ArgumentParser(add_help=False)
    if args.execute and not args.confirm_isolated_db:
        parser.error("--execute 必须与 --confirm-isolated-db 同时提供（拒绝写入非隔离库）")
    if args.confirm_isolated_db and not args.execute:
        parser.error("--confirm-isolated-db 必须与 --execute 同时提供")


def verify_isolated_database(database_url: str) -> tuple[bool, str]:
    """隔离库门禁：PostgreSQL 方言 + 库名白名单 + 黑名单；绝不接受 SQLite。"""
    if not database_url:
        return False, "未配置 MIGRATION_TEST_DATABASE_URL"
    if not database_url.startswith("postgresql"):
        return False, "仅接受 PostgreSQL 数据库（SQLite 等方言不允许写入）"
    from sqlalchemy.engine import make_url

    try:
        parsed = make_url(database_url)
    except Exception as exc:  # noqa: BLE001 - 解析失败即拒绝
        return False, f"DATABASE_URL 解析失败: {exc}"
    dbname = parsed.database or ""
    if not _ISOLATED_NAME_RE.search(dbname):
        return (
            False,
            f"数据库名 {dbname!r} 不在隔离白名单（库名需包含 benchmark/capacity/test）",
        )
    if dbname in _BLOCKLIST:
        return False, f"数据库名 {dbname!r} 在黑名单（{', '.join(sorted(_BLOCKLIST))}）"
    return True, "ok"


def _pick_fault_work_ids(work_ids, count: int = 3) -> set[int]:
    """故障注入预选：均匀抽样 count 件作品（确定性，去重且不超过总数）。"""
    ordered = list(dict.fromkeys(int(work_id) for work_id in work_ids))
    if not ordered:
        return set()
    step = max(1, len(ordered) // max(1, count))
    return set(ordered[::step][:count])


def _mask_url(database_url: str) -> str:
    from sqlalchemy.engine import make_url

    try:
        return make_url(database_url).render_as_string(hide_password=True)
    except Exception:  # noqa: BLE001
        return "<unparseable>"


def build_plan(args: argparse.Namespace, database_url: str | None = None) -> dict:
    if database_url is None:
        database_url = os.environ.get("MIGRATION_TEST_DATABASE_URL", "")
    ok, reason = verify_isolated_database(database_url)
    return {
        "mode": "dry-run" if not args.execute else "execute",
        "execute": bool(args.execute),
        "scenario": args.scenario,
        "duration_seconds": args.max_duration_seconds,
        "scenario_constants": dict(SCENARIO),
        "seed_plan": {
            "works": args.works,
            "projects": SCENARIO["projects"],
            "backfill_days": args.backfill_days,
            "max_in_flight": args.max_in_flight,
            "p0_runs": SCENARIO["p0_runs"],
            "link_check_queue": SCENARIO["link_check_queue"],
            "independent_link_check_queue": True,
            "work_requests_at": "now - 1h",
            "historical_runs": _HISTORICAL_RUNS,
            "observations_per_run": _OBS_PER_RUN,
            "historical_facts_at": "now - 3d .. now - 25d（每作品 12 条事实/12 业务日）",
            "p0_run_completed_at": "now - 30min",
        },
        "database": {
            "url": _mask_url(database_url),
            "isolated_gate_passed": ok,
            "reason": reason,
        },
        "acceptance_thresholds": acceptance_thresholds(),
    }


def _check_target_empty(session_factory) -> tuple[bool, str]:
    """执行前校验（create_all 之前调用）：seed 写入的全部表任一有数据即拒绝。

    表不存在视为空库（``Base.metadata.create_all`` 将创建）；信息源使用
    SQLAlchemy inspector（方言无关），不依赖信息模式差异。
    """
    from sqlalchemy import inspect, text

    probe = session_factory()
    try:
        engine = probe.get_bind()
        existing = set(inspect(engine).get_table_names())
        for table in _SEED_WRITE_TABLES:
            if table not in existing:
                continue
            quoted = engine.dialect.identifier_preparer.quote(table)
            count = probe.execute(text(f"SELECT COUNT(*) FROM {quoted}")).scalar()
            if count:
                return False, f"目标库 {table} 已有 {count} 行数据，拒绝写入（需要空隔离库）"
    finally:
        probe.close()
    return True, "ok"


# ---------------------------------------------------------------------------
# 容量运行（仅 --execute --confirm-isolated-db 且隔离库校验通过后调用）
# ---------------------------------------------------------------------------


def _percentile(sorted_values: list[float], percentile: float) -> float | None:
    if not sorted_values:
        return None
    index = max(0, min(len(sorted_values) - 1, int(percentile / 100 * len(sorted_values))))
    return sorted_values[index]


def _set_scenario_env(args: argparse.Namespace, database_url: str) -> None:
    """任何 app 导入前必须完成的环境（app.core.database 在 import 时读 settings）。"""
    os.environ["DATABASE_URL"] = database_url
    os.environ["APP_ENV"] = "test"
    os.environ["NACOS_ENABLED"] = "false"
    os.environ["REDIS_URL"] = "redis://localhost:6379/0"
    os.environ["DRAMATIQ_BROKER"] = "stub"
    os.environ["ID_SEGMENT_NAMESPACE"] = "99"
    os.environ["API_AUTH_ENABLED"] = "false"
    os.environ["WORK_CITATION_TRACKING_ENABLED"] = "true"
    os.environ["WORK_CITATION_PROJECTION_ENABLED"] = "true"
    os.environ["WORK_CITATION_PROJECTION_MAX_IN_FLIGHT"] = str(args.max_in_flight)
    os.environ["WORK_CITATION_PROJECTION_P1_RESERVED_SLOTS"] = str(
        max(0, args.max_in_flight - 1)
    )
    os.environ["WORK_CITATION_PROJECTION_P0_RESERVED_SLOTS"] = "1"
    os.environ["WORK_CITATION_WORK_BACKFILL_DAYS"] = str(args.backfill_days)
    # Settings 约束 ge=1（0 非法）；1 秒即近似「link-check 完成即派发」
    os.environ["WORK_CITATION_NEW_WORK_DEBOUNCE_SECONDS"] = "1"
    os.environ["WORK_CITATION_PROJECTION_LOCK_TIMEOUT_SECONDS"] = "5"
    os.environ["WORK_CITATION_PROJECTION_STATEMENT_TIMEOUT_SECONDS"] = "30"
    os.environ["WORK_CITATION_PROJECTION_DISPATCH_LEASE_SECONDS"] = "120"
    os.environ["WORK_CITATION_PROJECTION_EXECUTION_LEASE_SECONDS"] = "360"
    os.environ["WORK_CITATION_PROJECTION_RUN_BARRIER_LEASE_SECONDS"] = "360"
    os.environ["WORK_CITATION_PROJECTION_MAX_ATTEMPTS"] = "4"
    from app.core.config import get_settings

    get_settings.cache_clear()


class _TimedSessionFactory:
    """包装 sessionmaker：记录每次 checkout 等待毫秒与连接池获取超时次数。"""

    def __init__(self, sessionmaker) -> None:
        self._maker = sessionmaker
        self.wait_ms: list[float] = []
        self.acquire_timeouts: list[int] = []
        self._lock = threading.Lock()

    def __call__(self):
        started = time.monotonic()
        try:
            session = self._maker()
        except Exception as exc:  # noqa: BLE001
            from sqlalchemy.exc import TimeoutError

            if isinstance(exc, TimeoutError):
                with self._lock:
                    self.acquire_timeouts.append(1)
            raise
        finally:
            with self._lock:
                self.wait_ms.append((time.monotonic() - started) * 1000)
        return session


def _seed_capacity_data(factory, args: argparse.Namespace) -> dict:
    """固定场景种子：300 作品 30 天窗口内脱敏生产量级事实 + P0 Run 30 条事实。

    事实形态（设计 §17.4）：12 个历史 run（completed_at = now - (3 + 2i) 天，
    均匀散布在 30 天窗口内），每个 run 6 条 Observation（6 个 prompt × 2 平台
    交替，满足 uq_geo_observation_run_prompt_platform），每条回答引用 50 件
    作品（j % 6 == k 划分，300 件全覆盖），每件作品恰好被每个 run 引用一次
    → 每件作品 12 条事实、12 个业务日（TENS 级，确定性无随机）。
    """
    from app.core.timezone import now_utc
    from app.geo_monitoring.models import (
        AIPlatform,
        MonitorProject,
        MonitorRun,
        Prompt,
        PromptSet,
        TrackedWork,
        TrackedWorkUrlAlias,
    )
    from app.geo_monitoring.observation_models import (
        CURRENT_FACT_SCHEMA_VERSION,
        CURRENT_METRIC_VERSION,
        CURRENT_NORMALIZATION_VERSION,
        Observation,
        ObservationCitation,
    )
    from app.geo_monitoring.services.citation_urls import build_citation_url_match_key
    from app.geo_monitoring.services.work_citation_projection import (
        mark_run_projection_pending,
    )
    from app.geo_monitoring.services.work_citation_projection_state import (
        bump_project_source_generation,
        request_work_projection,
    )

    now = now_utc()
    requested_at = now - timedelta(hours=1)  # 工作窗口结束（回填窗口内事实）
    p0_completed_at = now - timedelta(minutes=30)  # 窗口外，由 Run 通道处理
    platforms = ("qwen_web", "yuanbao_web")

    with factory() as db:
        project = MonitorProject(
            project_name="容量验收", status="active", timezone="Asia/Shanghai"
        )
        db.add(project)
        db.flush()
        prompt_set = PromptSet(
            project_id=project.id,
            set_name="问题集",
            version_no="v1",
            status="active",
            prompt_count=_OBS_PER_RUN,
        )
        db.add(prompt_set)
        db.flush()
        prompts = [
            Prompt(
                prompt_set_id=prompt_set.id,
                prompt_code=f"p{k + 1}",
                prompt_text=f"作品问题 {k + 1}？",
                enabled=True,
            )
            for k in range(_OBS_PER_RUN)
        ]
        db.add_all(prompts)
        db.flush()
        db.add_all(
            [
                AIPlatform(
                    platform_code="qwen_web",
                    platform_name="通义千问网页",
                    adapter_type="openai_compatible",
                    enabled=True,
                    citation_supported=True,
                ),
                AIPlatform(
                    platform_code="yuanbao_web",
                    platform_name="腾讯元宝网页",
                    adapter_type="openai_compatible",
                    enabled=True,
                    citation_supported=True,
                ),
            ]
        )

        def _make_run(run_no: str, completed_at: datetime) -> MonitorRun:
            run = MonitorRun(
                run_no=run_no,
                project_id=project.id,
                prompt_set_id=prompt_set.id,
                prompt_set_version="v1",
                trigger_type="manual",
                status="completed",
                collection_status="completed",
                analysis_status="completed",
                report_status="skipped",
                collection_source="official",
                platform_codes=list(platforms),
                fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
                normalization_version=CURRENT_NORMALIZATION_VERSION,
                metric_version=CURRENT_METRIC_VERSION,
                fact_integrity_status="passed",
                completed_at=completed_at,
                finished_at=completed_at,
            )
            db.add(run)
            db.flush()
            return run

        works: list[TrackedWork] = []
        for index in range(args.works):
            key = build_citation_url_match_key(f"https://benchmark.example.com/{index}")
            assert key is not None
            work = TrackedWork(
                project_id=project.id,
                tenant_id=1,  # staging 事件表 tenant_id NOT NULL（与既有契约测试约定一致）
                title=f"容量作品 {index}",
                source_url=key.normalized_url,
                normalized_url=key.normalized_url,
                url_match_version=key.version,
                url_match_hash=key.sha256,
                normalized_domain="benchmark.example.com",
            )
            db.add(work)
            db.flush()
            works.append(work)
            db.add(
                TrackedWorkUrlAlias(
                    project_id=project.id,
                    tenant_id=1,
                    work_id=work.id,
                    alias_type="submitted",
                    url=key.normalized_url,
                    normalized_url=key.normalized_url,
                    url_match_version=key.version,
                    url_match_hash=key.sha256,
                    discovered_at=now - timedelta(days=30),
                )
            )

        # 事实 id 必须落在 12 位区间（ck_geo_observation_id_range /
        # ck_geo_observation_citation_id_range 均为 100000000000..999999999999）；
        # 81/82 前缀保留观察/引用的既有分段意图。
        # Observation 是 Run × Prompt × Platform 唯一回答事实
        # （uq_geo_observation_run_prompt_platform）：每个 run 6 条回答
        # （6 个 prompt × 平台交替），每条回答承载 50 件作品的引用
        # （j % 6 == k 划分），每件作品在每个 run 恰好命中一条引用。
        obs_serial = 810000000000
        cite_serial = 820000000000
        per_work_hits = [0] * args.works
        days_per_work: list[set] = [set() for _ in range(args.works)]
        bucket_keys: set[tuple] = set()
        for run_index in range(_HISTORICAL_RUNS):
            run_completed_at = now - timedelta(days=3 + 2 * run_index)
            run_historical = _make_run(f"CAP-HIST-{run_index + 1}", run_completed_at)
            for obs_index in range(_OBS_PER_RUN):
                obs_serial += 1
                platform = platforms[(run_index + obs_index) % 2]
                db.add(
                    Observation(
                        id=obs_serial,
                        project_id=project.id,
                        run_id=run_historical.id,
                        prompt_id=prompts[obs_index].id,
                        platform_code=platform,
                        status="success",
                        is_valid=True,
                        contains_brand=True,
                        collected_at=run_completed_at - timedelta(hours=1),
                    )
                )
                db.flush()
                citation_no = 0
                for work_index in range(args.works):
                    if work_index % _OBS_PER_RUN != obs_index:
                        continue
                    citation_no += 1
                    cite_serial += 1
                    db.add(
                        ObservationCitation(
                            id=cite_serial,
                            observation_id=obs_serial,
                            citation_no=citation_no,  # 回答内引用序号（observation 内唯一）
                            url=works[work_index].normalized_url,
                            normalized_url=works[work_index].normalized_url,
                            url_match_version=works[work_index].url_match_version,
                            url_match_hash=works[work_index].url_match_hash,
                            is_citation=True,
                        )
                    )
                    per_work_hits[work_index] += 1
                    days_per_work[work_index].add(run_index)
                    bucket_keys.add((work_index, run_index, platform))

        # P0 Run：命中 i % 10 == 0 的 30 件作品（与工作通道同源但窗口外，不重复；
        # 一个 run 一条 observation 的唯一约束同样遵守，30 条引用承载窗口外事实）
        run_p0 = _make_run("CAP-P0", p0_completed_at)
        obs_p0 = Observation(
            id=810100000000,
            project_id=project.id,
            run_id=run_p0.id,
            prompt_id=prompts[0].id,
            platform_code="qwen_web",
            status="success",
            is_valid=True,
            contains_brand=True,
            collected_at=p0_completed_at - timedelta(minutes=5),
        )
        db.add(obs_p0)
        db.flush()
        p0_cite_serial = 820100000000
        p0_citation_no = 0
        for index, work in enumerate(works):
            if index % 10 != 0:
                continue
            p0_cite_serial += 1
            p0_citation_no += 1
            db.add(
                ObservationCitation(
                    id=p0_cite_serial,
                    observation_id=obs_p0.id,
                    citation_no=p0_citation_no,  # 回答内引用序号（observation 内唯一）
                    url=work.normalized_url,
                    normalized_url=work.normalized_url,
                    url_match_version=work.url_match_version,
                    url_match_hash=work.url_match_hash,
                    is_citation=True,
                )
            )

        # 全部作品请求重建（独立 link-check 队列：请求时刻即派发）
        for work in works:
            request_work_projection(
                db,
                work,
                reason="new_work",
                operation="rebuild",
                priority=1,
                dispatch_not_before=requested_at,
            )
        # P0 Run 状态 + 项目来源代数（Actor 冻结在 bump 之后）
        mark_run_projection_pending(db, run_p0)
        bump_project_source_generation(db, project.id)
        db.commit()
        citation_stats = {
            "min_per_work": min(per_work_hits),
            "max_per_work": max(per_work_hits),
            "min_days_per_work": min(len(days) for days in days_per_work),
            "max_days_per_work": max(len(days) for days in days_per_work),
            "total_historical_citations": sum(per_work_hits),
        }
        return {
            "project_id": project.id,
            "run_id": run_p0.id,
            "work_ids": [work.id for work in works],
            "expected_events": citation_stats["total_historical_citations"]
            + args.works // 10,
            # 每个 (作品, 业务日, 平台) 一个日桶：每 run 一个业务日、每作品每 run
            # 恰在一个平台回答中，历史 3600 + P0 30 = 3630
            "expected_daily_buckets": len(bucket_keys) + args.works // 10,
            "citation_stats": citation_stats,
        }


def _count_active_states(db) -> int:
    """在飞（dispatched/running 且租约有效）Run + Works 总数。"""
    from sqlalchemy import func, select

    from app.core.timezone import now_utc
    from app.geo_monitoring.models import (
        WorkCitationProjectionState,
        WorkCitationWorkProjectionState,
    )

    now = now_utc()
    active_condition = (
        lambda model: (
            model.status.in_(("dispatched", "running")),
            model.lease_until.is_not(None),
            model.lease_until > now,
        )
    )
    run_active = db.scalar(
        select(func.count())
        .select_from(WorkCitationProjectionState)
        .where(*active_condition(WorkCitationProjectionState))
    )
    work_active = db.scalar(
        select(func.count())
        .select_from(WorkCitationWorkProjectionState)
        .where(*active_condition(WorkCitationWorkProjectionState))
    )
    return int(run_active or 0) + int(work_active or 0)


def _remaining_pending(db) -> int:
    """未终态（pending/dispatched/running）状态总数；0 表示全部收敛。"""
    from sqlalchemy import func, select

    from app.geo_monitoring.models import (
        WorkCitationProjectionState,
        WorkCitationWorkProjectionState,
    )

    run = db.scalar(
        select(func.count())
        .select_from(WorkCitationProjectionState)
        .where(WorkCitationProjectionState.status.in_(("pending", "dispatched", "running")))
    )
    work = db.scalar(
        select(func.count())
        .select_from(WorkCitationWorkProjectionState)
        .where(
            WorkCitationWorkProjectionState.status.in_(("pending", "dispatched", "running"))
        )
    )
    return int(run or 0) + int(work or 0)


def run_capacity(args: argparse.Namespace, session_factory, engine) -> dict:
    """驱动 Dispatcher + Actors 在进程内完成容量场景并汇总指标（brief Step 6）。"""
    from sqlalchemy import func, select, update

    from app.core.timezone import now_utc
    from app.geo_monitoring.models import (
        WorkCitationDaily,
        WorkCitationEvent,
        WorkCitationProjectionState,
        WorkCitationWorkProjectionState,
    )
    from app.geo_monitoring.services.work_citation_projection import (
        execute_run_projection,
        execute_work_projection,
    )
    from app.geo_monitoring.services.work_citation_projection_dispatch import (
        dispatch_available_projection_tasks,
    )
    from app.geo_monitoring.services.work_citation_projection_state import (
        claim_work_execution,
    )
    from app.worker.actors import work_tracking as work_tracking_actors

    started_wall = time.monotonic()
    metrics = metrics_skeleton()
    metrics.update(
        scenario=args.scenario,
        mode="execute",
        works=args.works,
        duration_seconds=args.max_duration_seconds,
    )
    metrics["fault_injection"]["active"] = args.scenario == "fault-injection"

    seeded = _seed_capacity_data(session_factory, args)
    fault_work_ids: set[int] = set()
    crashed_once: set[int] = set()
    if args.scenario == "fault-injection":
        # 预选 3 件作品：首次执行认领后模拟崩溃（租约写入过去）→ Dispatcher
        # 租约回收重派 → 第二次运行成功，演示真实恢复语义（每作品只崩一次）
        fault_work_ids = _pick_fault_work_ids(seeded["work_ids"])
        metrics["fault_injection"]["killed_work_ids"] = sorted(fault_work_ids)

    timed_factory = _TimedSessionFactory(session_factory)
    task_queue: queue.Queue = queue.Queue()
    worker_errors: list[str] = []
    dispatch_errors: list[str] = []
    inflight = {"n": 0}
    max_in_process = {"n": 0}
    inflight_lock = threading.Lock()
    errors_lock = threading.Lock()

    def _mark_started() -> None:
        with inflight_lock:
            inflight["n"] += 1
            if inflight["n"] > max_in_process["n"]:
                max_in_process["n"] = inflight["n"]

    def _mark_finished() -> None:
        with inflight_lock:
            inflight["n"] -= 1

    def _enqueue_run(run_id: int, token: str) -> None:
        task_queue.put(("run", run_id, token))

    def _enqueue_work(work_id: int, generation: int, token: str) -> None:
        task_queue.put(("work", work_id, generation, token))

    # stub broker 不投递：Actor 的 send（Dispatcher 与 kick 共用）进入进程内队列
    work_tracking_actors.rebuild_run_work_citation_projection.send = staticmethod(
        _enqueue_run
    )
    work_tracking_actors.rebuild_work_citation_projection.send = staticmethod(
        _enqueue_work
    )

    def _simulate_actor_crash(work_id: int, generation: int, token: str) -> None:
        with timed_factory() as db:
            claim_work_execution(db, work_id, generation, token)
            db.execute(
                update(WorkCitationWorkProjectionState)
                .where(
                    WorkCitationWorkProjectionState.work_id == work_id,
                    WorkCitationWorkProjectionState.dispatch_token == token,
                )
                .values(lease_until=now_utc() - timedelta(seconds=1))
                .execution_options(synchronize_session=False)
            )
            db.commit()

    def _work_actor(work_id: int, generation: int, token: str) -> None:
        _mark_started()
        try:
            if work_id in fault_work_ids and work_id not in crashed_once:
                crashed_once.add(work_id)
                _simulate_actor_crash(work_id, generation, token)
                return
            execute_work_projection(
                work_id, generation, token, session_factory=timed_factory
            )
        except Exception as exc:  # noqa: BLE001 - 记录后继续，不掩盖其余任务
            with errors_lock:
                worker_errors.append(
                    f"work:{work_id}:{getattr(exc, 'code', None) or exc.__class__.__name__}"
                )
        finally:
            _mark_finished()

    def _run_actor(run_id: int, token: str) -> None:
        _mark_started()
        try:
            execute_run_projection(run_id, token, session_factory=timed_factory)
        except Exception as exc:  # noqa: BLE001
            with errors_lock:
                worker_errors.append(
                    f"run:{run_id}:{getattr(exc, 'code', None) or exc.__class__.__name__}"
                )
        finally:
            _mark_finished()

    def _worker_loop() -> None:
        while True:
            item = task_queue.get()
            if item is None:
                task_queue.task_done()
                return
            try:
                if item[0] == "run":
                    _run_actor(item[1], item[2])
                else:
                    _work_actor(item[1], item[2], item[3])
            finally:
                task_queue.task_done()

    workers = [
        threading.Thread(target=_worker_loop, daemon=True) for _ in range(_WORKERS)
    ]
    for thread in workers:
        thread.start()

    def _sample_active() -> int:
        with timed_factory() as db:
            return _count_active_states(db)

    def _completed_works() -> int:
        with timed_factory() as db:
            return int(
                db.scalar(
                    select(func.count())
                    .select_from(WorkCitationWorkProjectionState)
                    .where(WorkCitationWorkProjectionState.status == "completed")
                )
                or 0
            )

    deadline = time.monotonic() + args.max_duration_seconds
    max_active = 0
    completed_at_900s = 0
    completed_at_1800s = 0
    done_snapshot = False
    while True:
        try:
            dispatch_available_projection_tasks(
                timed_factory,
                run_sender=_enqueue_run,
                work_sender=_enqueue_work,
            )
        except Exception as exc:  # noqa: BLE001
            with errors_lock:
                dispatch_errors.append(
                    f"dispatch:{getattr(exc, 'code', None) or exc.__class__.__name__}"
                )
        active = _sample_active()
        if active > max_active:
            max_active = active
        completed = _completed_works()
        elapsed = time.monotonic() - started_wall
        if elapsed >= 900 and not done_snapshot:
            completed_at_900s = completed
            done_snapshot = True
        if elapsed >= 1800:
            completed_at_1800s = completed
        with timed_factory() as db:
            remaining = _remaining_pending(db)
        if remaining == 0 and task_queue.empty():
            with inflight_lock:
                in_flight = inflight["n"]
            if in_flight == 0:
                break
        if time.monotonic() > deadline:
            break
        time.sleep(0.2)

    for _ in workers:
        task_queue.put(None)
    for thread in workers:
        thread.join(timeout=30)
    elapsed_seconds = int(time.monotonic() - started_wall)
    metrics["elapsed_seconds"] = elapsed_seconds
    metrics["max_active"] = max_active
    metrics["max_active_in_process"] = max_in_process["n"]
    metrics["fault_injection"]["recovered_work_ids"] = sorted(crashed_once)

    # 终态指标（全部由状态表/事件表确定性计算）
    with timed_factory() as db:
        metrics["completed_at_end"] = int(
            db.scalar(
                select(func.count())
                .select_from(WorkCitationWorkProjectionState)
                .where(WorkCitationWorkProjectionState.status == "completed")
            )
            or 0
        )
        failed_rows = db.execute(
            select(
                WorkCitationWorkProjectionState.error_code,
                WorkCitationWorkProjectionState.attempt_count,
            ).where(WorkCitationWorkProjectionState.status == "failed")
        ).all()
        metrics["failed_states"] = len(failed_rows)
        retryable = {"projection_lock_timeout", "projection_statement_timeout"}
        metrics["terminal_failures"] = sum(
            1
            for _code, attempt in failed_rows
            if attempt >= 4 or (_code not in retryable and _code is not None)
        )
        for code, _attempt in failed_rows:
            if code == "projection_lock_timeout":
                metrics["lock_timeout_errors"] += 1
            elif code == "projection_statement_timeout":
                metrics["statement_timeout_errors"] += 1
            elif code is not None:
                metrics["other_sql_errors"] += 1
        metrics["lock_timeout_errors"] += sum(
            1 for error in worker_errors + dispatch_errors if "projection_lock_timeout" in error
        )
        metrics["statement_timeout_errors"] += sum(
            1
            for error in worker_errors + dispatch_errors
            if "projection_statement_timeout" in error
        )
        metrics["other_sql_errors"] += sum(
            1
            for error in worker_errors + dispatch_errors
            if "projection_lock_timeout" not in error
            and "projection_statement_timeout" not in error
        )
        # 重复事件：同一 (work_id, observation_id) 超过一行（唯一约束兜底证明）
        metrics["duplicate_events"] = int(
            db.scalar(
                select(func.count())
                .select_from(
                    select(
                        WorkCitationEvent.work_id, WorkCitationEvent.observation_id
                    )
                    .group_by(
                        WorkCitationEvent.work_id, WorkCitationEvent.observation_id
                    )
                    .having(func.count() > 1)
                    .subquery()
                )
            )
            or 0
        )
        actual_events = int(
            db.scalar(select(func.count()).select_from(WorkCitationEvent)) or 0
        )
        metrics["missing_events"] = max(0, seeded["expected_events"] - actual_events)
        # 假零：已完成 rebuild 但投影事件数为 0 的代数快照
        metrics["fake_zero_snapshots"] = int(
            db.scalar(
                select(func.count())
                .select_from(WorkCitationWorkProjectionState)
                .where(
                    WorkCitationWorkProjectionState.status == "completed",
                    WorkCitationWorkProjectionState.operation == "rebuild",
                    WorkCitationWorkProjectionState.projected_event_count == 0,
                )
            )
            or 0
        )
        # 作品完成延迟：processed_at - requested_at
        latency_ms: list[float] = []
        for processed, requested in db.execute(
            select(
                WorkCitationWorkProjectionState.processed_at,
                WorkCitationWorkProjectionState.requested_at,
            ).where(WorkCitationWorkProjectionState.status == "completed")
        ).all():
            if processed is not None and requested is not None:
                latency_ms.append(
                    max(0.0, (processed - requested).total_seconds() * 1000)
                )
        latency_ms.sort()
        metrics["latency_ms"] = {
            "p50": int(_percentile(latency_ms, 50) or 0),
            "p95": int(_percentile(latency_ms, 95) or 0),
            "p99": int(_percentile(latency_ms, 99) or 0),
            "max": int(latency_ms[-1]) if latency_ms else None,
            "count": len(latency_ms),
        }
        # Run 状态终态分布
        for status, count in db.execute(
            select(
                WorkCitationProjectionState.status, func.count()
            ).group_by(WorkCitationProjectionState.status)
        ).all():
            if status == "completed":
                metrics["run_state_status"]["completed"] = int(count)
            elif status == "failed":
                metrics["run_state_status"]["failed"] = int(count)
            else:
                metrics["run_state_status"]["other"] += int(count)
        # 每日桶存在性（与事件一致性由 duplicate/missing 承载；期望值由种子
        # 形态确定性计算，两者不一致即日桶重建缺陷——独立报告，不放松 SLA）
        _daily_count = int(
            db.scalar(select(func.count()).select_from(WorkCitationDaily)) or 0
        )
        metrics["daily_bucket_count"] = _daily_count
        metrics["expected_daily_buckets"] = seeded["expected_daily_buckets"]
        metrics["daily_bucket_mismatch"] = (
            _daily_count != seeded["expected_daily_buckets"]
        )

    wait_ms = sorted(timed_factory.wait_ms)
    metrics["pool_checkout_wait_ms"] = {
        "p50": int(_percentile(wait_ms, 50) or 0),
        "p95": int(_percentile(wait_ms, 95) or 0),
        "max": int(wait_ms[-1]) if wait_ms else None,
    }
    metrics["pool_acquire_timeouts"] = len(timed_factory.acquire_timeouts)
    # 900s/1800s 时点计数：提前收敛（elapsed<900s）时两时点即终态真值；
    # 900~1800s 之间收敛时 1800s 时点为终态真值；超时未收敛用循环内采样值。
    if elapsed_seconds < 900:
        metrics["completed_at_900s"] = metrics["completed_at_end"]
        metrics["completed_at_1800s"] = metrics["completed_at_end"]
    else:
        metrics["completed_at_900s"] = completed_at_900s
        metrics["completed_at_1800s"] = (
            completed_at_1800s
            if elapsed_seconds >= 1800
            else metrics["completed_at_end"]
        )
    metrics["acceptance"] = evaluate_acceptance(metrics)
    metrics["accepted"] = metrics["acceptance"]["accepted"]
    return metrics


def main(argv=None) -> int:
    args = parse_args(argv)
    validate_write_gate(args)
    database_url = os.environ.get("MIGRATION_TEST_DATABASE_URL", "")
    plan = build_plan(args, database_url=database_url)
    if not args.execute:
        print(json.dumps(plan, ensure_ascii=False, sort_keys=True))
        return 0

    ok, reason = verify_isolated_database(database_url)
    if not ok:
        print(
            json.dumps(
                {"mode": "refused", "reason": reason, "plan": plan},
                ensure_ascii=False,
                sort_keys=True,
            )
        )
        return 1

    print("=" * 72)
    print("容量验收：--execute 已授权；目标库与场景如下（仅写隔离库）")
    print(json.dumps(plan, ensure_ascii=False, sort_keys=True, indent=2))
    print("=" * 72)
    _set_scenario_env(args, database_url)

    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from app.core.database import Base
    from app.geo_monitoring import models  # noqa: F401
    from app.geo_monitoring.observation_models import NEW_FACT_TABLES
    from app.models.id_segment import IdSegmentAllocation

    engine = create_engine(
        database_url,
        pool_size=_POOL_SIZE,
        max_overflow=_POOL_MAX_OVERFLOW,
        pool_timeout=_POOL_TIMEOUT_SECONDS,
        pool_pre_ping=True,
    )
    factory = sessionmaker(
        bind=engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
        future=True,
    )

    # 空库检查在 create_all 之前：seed 会写的全部表任一有数据即拒绝
    empty_ok, empty_reason = _check_target_empty(factory)
    if not empty_ok:
        print(json.dumps({"mode": "refused", "reason": empty_reason}))
        engine.dispose()
        return 1

    Base.metadata.create_all(engine)
    IdSegmentAllocation.__table__.create(engine, checkfirst=True)
    for table in NEW_FACT_TABLES:
        table.create(engine, checkfirst=True)

    metrics = run_capacity(args, factory, engine)
    engine.dispose()
    if args.json_output:
        output_path = Path(args.json_output)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(
            json.dumps(metrics, ensure_ascii=False, sort_keys=True, indent=2),
            encoding="utf-8",
        )
    print(json.dumps(metrics, ensure_ascii=False, sort_keys=True, indent=2))
    print(
        f"accepted={metrics['accepted']} "
        f"completed_900s={metrics['completed_at_900s']} "
        f"completed_end={metrics['completed_at_end']} "
        f"terminal_failures={metrics['terminal_failures']} "
        f"p95={metrics['latency_ms']['p95']}ms p99={metrics['latency_ms']['p99']}ms "
        f"max_active={metrics['max_active']}"
    )
    return 0 if metrics["accepted"] else 1


if __name__ == "__main__":
    sys.exit(main())
