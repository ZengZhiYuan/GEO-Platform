"""作品引用追踪低基数进程内指标。

该快照不包含 URL、标题、租户或项目标识，适合由进程日志/指标适配器周期读取。
"""

from __future__ import annotations

from collections import defaultdict
from contextlib import contextmanager
from copy import deepcopy
from threading import Lock
from time import perf_counter
from typing import Iterator


_lock = Lock()
_queries: dict[str, dict[str, float | int]] = defaultdict(
    lambda: {"calls": 0, "errors": 0, "duration_ms_total": 0.0}
)
_link_checks: dict[str, int] = defaultdict(int)
_import_rows: dict[str, int] = defaultdict(int)
_import_attempts: dict[str, int] = defaultdict(int)
_export_events_total = 0


@contextmanager
def observe_query(endpoint: str) -> Iterator[None]:
    """记录固定 endpoint 维度的调用次数、失败次数和累计耗时。"""
    started = perf_counter()
    error = False
    try:
        yield
    except Exception:
        error = True
        raise
    finally:
        duration_ms = (perf_counter() - started) * 1000
        with _lock:
            row = _queries[endpoint]
            row["calls"] = int(row["calls"]) + 1
            if error:
                row["errors"] = int(row["errors"]) + 1
            row["duration_ms_total"] = float(row["duration_ms_total"]) + duration_ms


def record_link_check(result: str) -> None:
    with _lock:
        _link_checks[result] += 1


def record_import_rows(result: str, row_count: int) -> None:
    with _lock:
        _import_attempts[result] += 1
        _import_rows[result] += max(0, row_count)


def record_export_events(event_count: int) -> None:
    global _export_events_total
    with _lock:
        _export_events_total += max(0, event_count)


def snapshot_work_tracking_metrics() -> dict:
    with _lock:
        return {
            "queries": deepcopy(dict(_queries)),
            "link_checks": dict(_link_checks),
            "import_rows": dict(_import_rows),
            "import_attempts": dict(_import_attempts),
            "export_events_total": _export_events_total,
        }


def reset_work_tracking_metrics() -> None:
    """测试和进程生命周期管理使用；业务请求不得调用。"""
    global _export_events_total
    with _lock:
        _queries.clear()
        _link_checks.clear()
        _import_rows.clear()
        _import_attempts.clear()
        _export_events_total = 0
