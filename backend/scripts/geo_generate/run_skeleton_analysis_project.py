"""项目级骨架分析同步初始化验证（落库 + 阶段日志）。

复用正式 ``create_skeleton_run`` + ``prepare_skeleton_run``，只跑同步 Stage A，
不在本进程内等待分类/组合完成，也不依赖 Dramatiq Worker 循环。
每次新建 pending run，不受调度间隔 ``GEO_GENERATE_SKELETON_SCHEDULE_INTERVAL_DAYS`` 影响。

用法（仓库根目录）::

    backend/.venv/bin/python backend/scripts/geo_generate/run_skeleton_analysis_project.py \\
      --project-id 1 \\
      --allow-real-llm
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path
from typing import Sequence

_BACKEND_ROOT = Path(__file__).resolve().parents[2]
if str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))

from app.core.database import SessionLocal
from app.core.exceptions import BusinessException
from app.geo_generate.models import SkeletonAnalysisRun
from app.geo_generate.services.skeleton.pipeline import create_skeleton_run
from app.geo_generate.services.skeleton.preparation import prepare_skeleton_run
from app.geo_monitoring.models import MonitorProject


def _configure_logging() -> None:
    """同步脚本默认把 INFO 打到 stderr，便于看到初始化阶段进度。"""
    root = logging.getLogger()
    if not root.handlers:
        logging.basicConfig(
            level=logging.INFO,
            format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
        )
    else:
        root.setLevel(logging.INFO)


def _log(message: str) -> None:
    print(message, flush=True)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="项目级骨架分析同步初始化验证（需显式授权真实 LLM / 抓取）",
    )
    parser.add_argument("--project-id", type=int, required=True, help="监测项目 ID")
    parser.add_argument(
        "--allow-real-llm",
        action="store_true",
        help="显式允许发起真实 LLM 与网页抓取（可能产生费用）",
    )
    return parser


def _run_result_payload(*, run: SkeletonAnalysisRun, elapsed_ms: int) -> dict:
    return {
        "run_id": int(run.id),
        "project_id": int(run.project_id),
        "status": str(run.status),
        "elapsed_ms": int(elapsed_ms),
        "source_count": int(run.source_count),
        "url_total": int(run.url_total),
    }


def run_project(*, project_id: int) -> dict:
    _log(f"[阶段] 创建待执行骨架 run project_id={project_id}")
    db = SessionLocal()
    try:
        project = db.get(MonitorProject, project_id)
        if project is None or project.is_deleted:
            raise BusinessException(message="项目不存在", code=40400)

        run = create_skeleton_run(db, project_id=project_id)
        db.commit()
        run_id = int(run.id)
        _log(f"[阶段] 已创建 run_id={run_id} status=pending")
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()

    _log(f"[阶段] 同步 Stage A 初始化 run_id={run_id}（不在本进程等待分类/组合）")
    result = prepare_skeleton_run(
        SessionLocal,
        run_id,
        trigger_type="manual",
    )
    _log(
        f"[阶段] 同步初始化完成 run_id={result.run_id} elapsed_ms={result.elapsed_ms} "
        f"source_count={result.source_count} url_total={result.url_total} "
        f"status={result.status}"
    )
    _log(
        "分类/组合由 worker-skeleton-task 异步执行；进度请查库 geo_skeleton_task / "
        "geo_skeleton_analysis_run，或看 worker-skeleton-task 日志。"
    )

    db = SessionLocal()
    try:
        run = db.get(SkeletonAnalysisRun, run_id)
        if run is None:
            raise RuntimeError(f"run_id={run_id} 不存在")
        return _run_result_payload(run=run, elapsed_ms=result.elapsed_ms)
    finally:
        db.close()


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(list(argv) if argv is not None else None)
    if not args.allow_real_llm:
        print(
            "拒绝执行：缺少显式授权标志 --allow-real-llm",
            file=sys.stderr,
        )
        return 2

    _configure_logging()
    try:
        payload = run_project(project_id=int(args.project_id))
    except BusinessException as exc:
        print(
            json.dumps(
                {
                    "status": "rejected",
                    "code": exc.code,
                    "message": exc.message,
                },
                ensure_ascii=False,
            ),
            flush=True,
        )
        return 1
    except Exception as exc:
        print(
            json.dumps(
                {
                    "status": "error",
                    "error": type(exc).__name__,
                    "message": str(exc) or type(exc).__name__,
                },
                ensure_ascii=False,
            ),
            file=sys.stderr,
            flush=True,
        )
        return 1

    print(json.dumps(payload, ensure_ascii=False), flush=True)
    return 0 if payload.get("status") in {"running", "succeeded"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
