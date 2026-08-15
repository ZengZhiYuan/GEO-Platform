"""项目级优化分析全量验证（落库 + 进度日志）。

复用正式 ``run_analysis_pipeline``，经 ``run_async_from_sync`` 边界进入
async 流水线（不依赖 Dramatiq 消费）。
对窗口内全部待优化问题按 ``prompt_id`` ASC 串行生成理由。

用法（仓库根目录）::

    backend/.venv/bin/python backend/scripts/run_optimization_analysis_project.py \\
      --project-id 1 \\
      --allow-real-llm
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import timedelta
from pathlib import Path
from typing import Sequence

_BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))

from app.core.config import get_settings
from app.core.database import SessionLocal
from app.core.exceptions import BusinessException
from app.core.timezone import now_store
from app.geo_generate.repositories import optimization_analyses as analysis_repo
from app.geo_generate.services.async_boundary import run_async_from_sync
from app.geo_generate.services.optimization_analysis import (
    evaluate_project_platforms,
    run_analysis_pipeline,
    select_analysis_scope,
)
from app.geo_generate.services.optimization_reason import (
    OptimizationReasonGenerator,
    build_default_optimization_reason_generator,
)
from app.geo_generate.services.scope import require_target_brand
from app.geo_monitoring.models import MonitorProject


def _log(message: str) -> None:
    print(message, flush=True)


class _ProgressReasonGenerator:
    """包装真实生成器，逐问题打印进度（不改变生成语义）。"""

    def __init__(
        self,
        inner: OptimizationReasonGenerator,
        *,
        total: int,
    ) -> None:
        self._inner = inner
        self._total = max(int(total), 0)
        self._index = 0

    async def generate(self, issue_context: dict) -> tuple[str, dict, str]:
        self._index += 1
        prompt_id = issue_context.get("prompt_id")
        priority = issue_context.get("priority")
        _log(
            f"[{self._index}/{self._total}] prompt_id={prompt_id} "
            f"priority={priority} generating"
        )
        reason, reason_prompt, model = await self._inner.generate(issue_context)
        _log(
            f"[{self._index}/{self._total}] prompt_id={prompt_id} "
            f"done reason={reason}"
        )
        return reason, reason_prompt, model

    async def aclose(self) -> None:
        """委托关闭内层默认生成器（本脚本是持有者）。"""
        await self._inner.aclose()


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="项目级优化分析全量验证（经 async 边界复用正式流水线，需显式授权真实 LLM）",
    )
    parser.add_argument("--project-id", type=int, required=True, help="监测项目 ID")
    parser.add_argument(
        "--allow-real-llm",
        action="store_true",
        help="显式允许发起真实 LLM 调用（可能产生费用）",
    )
    return parser


async def run_project(*, project_id: int) -> dict:
    settings = get_settings()
    if not settings.GEO_GENERATE_OPTIMIZATION_REASON_ENABLED:
        raise BusinessException(
            message="优化理由生成能力未配置", code=50346, status_code=503
        )

    period_end = now_store()
    period_start = period_end - timedelta(days=7)

    _log(f"[stage] preview scope/evaluate project_id={project_id}")
    db = SessionLocal()
    try:
        project = db.get(MonitorProject, project_id)
        if project is None or project.is_deleted:
            raise BusinessException(message="项目不存在", code=40400)
        brand = require_target_brand(db, project_id)

        scope = select_analysis_scope(
            db, project_id=project_id, period_end=period_end
        )
        if not scope.monitor_run_ids:
            raise BusinessException(
                message="窗口内无合格监测 Run", code=40900, status_code=409
            )

        evaluated_issues = evaluate_project_platforms(
            db, project_id=project_id, scope=scope
        )
        issue_count = len(evaluated_issues)
        prompt_ids = sorted(int(item.prompt_id) for item in evaluated_issues)
        _log(
            f"[stage] preview done monitor_runs={len(scope.monitor_run_ids)} "
            f"issues={issue_count} prompt_ids={prompt_ids}"
        )

        _log("[stage] create pending analysis")
        analysis = analysis_repo.create_analysis(
            db,
            project_id=project_id,
            target_brand_id=int(brand.id),
            period_start=period_start,
            period_end=period_end,
            monitor_run_ids=[],
            status="pending",
            tenant_id=getattr(project, "tenant_id", None),
        )
        db.commit()
        analysis_id = int(analysis.id)
        _log(f"[stage] created analysis_id={analysis_id} status=pending")
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()

    generator = _ProgressReasonGenerator(
        await build_default_optimization_reason_generator(settings),
        total=issue_count,
    )
    _log(
        f"[stage] run_analysis_pipeline analysis_id={analysis_id} "
        f"(serial LLM x{issue_count})"
    )
    try:
        await run_analysis_pipeline(
            SessionLocal,
            analysis_id,
            reason_generator=generator,
        )
    finally:
        # 本脚本持有默认生成器（注入流水线，不由流水线关闭）
        await generator.aclose()

    db = SessionLocal()
    try:
        analysis = analysis_repo.get_by_id(db, analysis_id)
        if analysis is None:
            raise RuntimeError(f"analysis_id={analysis_id} 不存在")
        status = str(analysis.status)
        result = {
            "analysis_id": analysis_id,
            "project_id": project_id,
            "status": status,
            "evaluated_issue_count": issue_count,
            "prompt_ids": prompt_ids,
            "monitor_run_count": len(scope.monitor_run_ids),
            "reason_model": analysis.reason_model,
            "error_summary": analysis.error_summary,
        }
        _log(f"[stage] finished status={status}")
        return result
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

    try:
        result = run_async_from_sync(lambda: run_project(project_id=int(args.project_id)))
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

    print(json.dumps(result, ensure_ascii=False), flush=True)
    return 0 if result.get("status") == "succeeded" else 1


if __name__ == "__main__":
    raise SystemExit(main())
