"""评价词引用溯源历史回填（默认 dry-run，可断点续跑）。

用法（仓库根目录，必须使用 backend/.venv）::

    backend\\.venv\\Scripts\\python.exe backend/scripts/backfill_sentiment_sources.py --project-id 1
    backend\\.venv\\Scripts\\python.exe backend/scripts/backfill_sentiment_sources.py --project-id 1 --apply

约束：

- ``--project-id`` 必填；可选 ``--run-id`` 限定单个 Run，``--after-id`` 为
  已完成的 Run ID 游标，断点续跑从下一个 Run 开始；
- 默认 dry-run，只有显式 ``--apply`` 才写入；``--batch-size`` 默认 200、
  最大 1000；
- 跳过已删除或分析运行中的 Run，并报告原因；
- 不读取原始 Provider 响应猜测历史缺失编号，不调用 Provider 或 LLM；
- 以 Run 行锁校验终态与 execution token，小批次提交；遇到新分析认领立即
  停止当前 Run 并标记可重试；
- 报告只包含计数、状态/原因分布与游标，不输出回答正文、URL 或凭证。
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

_BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))

from app.core.database import SessionLocal  # noqa: E402
from app.geo_monitoring.models import MonitorProject, MonitorRun  # noqa: E402
from app.geo_monitoring.observation_models import (  # noqa: E402
    BrandSentimentPhrase,
    Observation,
    ObservationBrand,
)
from app.geo_monitoring.services.analysis_guard import (  # noqa: E402
    AnalysisExecutionFenced,
)
from app.geo_monitoring.services.sentiment_sources import (  # noqa: E402
    preview_brand_phrase_sources,
    rebuild_brand_phrase_sources,
)

DEFAULT_BATCH_SIZE = 200
MAX_BATCH_SIZE = 1000
_ACTIVE_RUN_STATUSES = frozenset(
    {"pending", "collecting", "analyzing", "reporting"}
)


def _run_execution_token(run: MonitorRun) -> str | None:
    result_json = run.result_json or {}
    runtime = result_json.get("analysis_runtime") or {}
    return runtime.get("execution_token")


def _is_analysis_running(run: MonitorRun) -> bool:
    return (
        run.status in _ACTIVE_RUN_STATUSES
        or run.analysis_status in {"pending", "running"}
    )


def _brand_ids_for_run(
    db: Session,
    *,
    run_id: int,
    after_brand_id: int,
    limit: int,
) -> list[int]:
    return [
        int(row)
        for row in db.execute(
            select(BrandSentimentPhrase.observation_brand_id)
            .join(
                ObservationBrand,
                ObservationBrand.id
                == BrandSentimentPhrase.observation_brand_id,
            )
            .join(
                Observation,
                Observation.id == ObservationBrand.observation_id,
            )
            .where(
                Observation.run_id == run_id,
                BrandSentimentPhrase.observation_brand_id > after_brand_id,
            )
            .distinct()
            .order_by(BrandSentimentPhrase.observation_brand_id)
            .limit(limit)
        ).scalars()
    ]


def _accumulate_preview(report: dict[str, Any], preview: dict[str, Any]) -> None:
    report["phrases_processed"] += int(preview["phrase_count"])
    report["matched_phrase_count"] += int(preview["matched_phrase_count"])
    report["links_would_write"] += int(preview["matched_count"])
    for status, count in preview["statuses"].items():
        report["status_counts"][status] += int(count)
    for reason, count in preview["reason_counts"].items():
        report["reason_counts"][reason] += int(count)


def _lock_and_validate_run(
    db: Session,
    *,
    run_id: int,
    project_id: int,
    initial_token: str | None,
) -> tuple[str | None, str | None]:
    """锁定 Run 行；返回 (当前 token, 停止原因)。"""
    run = db.execute(
        select(MonitorRun)
        .where(
            MonitorRun.id == run_id,
            MonitorRun.project_id == project_id,
        )
        .with_for_update()
    ).scalar_one_or_none()
    if run is None or run.is_deleted:
        return None, "run_deleted"
    if _is_analysis_running(run):
        return _run_execution_token(run), "analysis_running"
    current_token = _run_execution_token(run)
    if current_token != initial_token:
        return current_token, "execution_token_changed"
    return current_token, None


def run_backfill(
    *,
    project_id: int,
    run_id: int | None = None,
    batch_size: int = DEFAULT_BATCH_SIZE,
    after_id: int | None = None,
    apply: bool = False,
    session_factory: sessionmaker[Session] | None = None,
) -> dict[str, Any]:
    if batch_size < 1 or batch_size > MAX_BATCH_SIZE:
        raise ValueError(
            f"batch_size must be between 1 and {MAX_BATCH_SIZE}"
        )
    factory = session_factory or SessionLocal
    report: dict[str, Any] = {
        "apply": apply,
        "project_id": project_id,
        "run_id": run_id,
        "batch_size": batch_size,
        "after_id": after_id,
        "next_cursor": after_id,
        "runs_scanned": 0,
        "runs_processed": 0,
        "runs_skipped": 0,
        "phrases_processed": 0,
        "matched_phrase_count": 0,
        "links_written": 0,
        "links_would_write": 0,
        "status_counts": defaultdict(int),
        "reason_counts": defaultdict(int),
        "skipped_items": [],
        "retryable": False,
    }

    with factory() as db:
        project = db.get(MonitorProject, project_id)
        if project is None or project.is_deleted:
            report["status"] = "skipped"
            report["reason"] = "project_not_found"
            report["status_counts"] = dict(report["status_counts"])
            report["reason_counts"] = dict(report["reason_counts"])
            return report
        if project.tenant_id is None:
            report["status"] = "skipped"
            report["reason"] = "tenant_scope_missing"
            report["status_counts"] = dict(report["status_counts"])
            report["reason_counts"] = dict(report["reason_counts"])
            return report

        conditions = [MonitorRun.project_id == project_id]
        if run_id is not None:
            conditions.append(MonitorRun.id == run_id)
        if after_id is not None:
            conditions.append(MonitorRun.id > after_id)
        runs = list(
            db.execute(
                select(MonitorRun)
                .where(*conditions)
                .order_by(MonitorRun.id.asc())
            ).scalars()
        )
        if run_id is not None and not runs:
            existing = db.get(MonitorRun, run_id)
            if existing is None:
                reason = "run_not_found"
            elif existing.project_id != project_id:
                reason = "run_not_in_project"
            else:
                reason = "run_not_found"
            report["status"] = "skipped"
            report["reason"] = reason
            report["status_counts"] = dict(report["status_counts"])
            report["reason_counts"] = dict(report["reason_counts"])
            return report

    for run_row in runs:
        report["runs_scanned"] += 1
        run_id_value = run_row.id
        if run_row.is_deleted:
            report["runs_skipped"] += 1
            report["skipped_items"].append(
                {"run_id": run_id_value, "reason": "run_deleted"}
            )
            report["next_cursor"] = run_id_value
            continue
        if _is_analysis_running(run_row):
            report["runs_skipped"] += 1
            report["skipped_items"].append(
                {"run_id": run_id_value, "reason": "analysis_running"}
            )
            report["next_cursor"] = run_id_value
            continue

        initial_token = _run_execution_token(run_row)
        run_completed = True
        stop_reason: str | None = None
        cursor = 0
        while True:
            with factory() as db:
                brand_ids = _brand_ids_for_run(
                    db,
                    run_id=run_id_value,
                    after_brand_id=cursor,
                    limit=batch_size,
                )
                if not brand_ids:
                    db.rollback()
                    break
                if apply:
                    _token, stop_reason = _lock_and_validate_run(
                        db,
                        run_id=run_id_value,
                        project_id=project_id,
                        initial_token=initial_token,
                    )
                    if stop_reason is not None:
                        db.rollback()
                        run_completed = False
                        break
                batch_would_write = 0
                for brand_id in brand_ids:
                    preview = preview_brand_phrase_sources(
                        db, observation_brand_id=brand_id
                    )
                    if apply:
                        try:
                            rebuild_brand_phrase_sources(
                                db,
                                observation_brand_id=brand_id,
                                execution_token=initial_token,
                            )
                        except AnalysisExecutionFenced:
                            db.rollback()
                            run_completed = False
                            stop_reason = "execution_fenced"
                            break
                    batch_would_write += int(preview["matched_count"])
                    _accumulate_preview(report, preview)
                if not run_completed:
                    break
                if apply:
                    db.commit()
                    report["links_written"] += batch_would_write
                else:
                    db.rollback()
                cursor = brand_ids[-1]

        if run_completed:
            report["runs_processed"] += 1
            report["next_cursor"] = run_id_value
        else:
            report["retryable"] = True
            report["stop_reason"] = stop_reason or "retryable"
            report["stopped_run_id"] = run_id_value
            break

    report["status_counts"] = dict(report["status_counts"])
    report["reason_counts"] = dict(report["reason_counts"])
    report["status"] = "retryable" if report["retryable"] else "completed"
    return report


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="回填评价词引用溯源关联（默认 dry-run）"
    )
    parser.add_argument("--project-id", type=int, required=True)
    parser.add_argument("--run-id", type=int, default=None)
    parser.add_argument(
        "--batch-size",
        type=int,
        default=DEFAULT_BATCH_SIZE,
    )
    parser.add_argument("--after-id", type=int, default=None)
    parser.add_argument(
        "--apply",
        action="store_true",
        help="实际分批提交；省略时只做 dry-run",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.batch_size < 1 or args.batch_size > MAX_BATCH_SIZE:
        parser.error(
            f"--batch-size 必须介于 1 和 {MAX_BATCH_SIZE} 之间"
        )
    report = run_backfill(
        project_id=args.project_id,
        run_id=args.run_id,
        batch_size=args.batch_size,
        after_id=args.after_id,
        apply=args.apply,
    )
    print(json.dumps(report, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
