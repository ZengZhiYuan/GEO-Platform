"""单 prompt 优化分析可行性验证（落库）。

复用正式 service 路径，但只处理 1 个 prompt_id，经同步边界适配执行（不依赖 Dramatiq）。
默认选取评价结果中最小的 prompt_id；可用 --prompt-id 指定。

用法（仓库根目录）::

    backend/.venv/bin/python backend/scripts/run_optimization_analysis_one_prompt.py \\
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
from app.geo_generate.services.error_summary import build_error_summary
from app.geo_generate.services.async_boundary import run_async_from_sync
from app.geo_generate.services.optimization_analysis import (
    OptimizationReasonGenerationError,
    _build_issue_row,
    _build_reason_context,
    _sanitize_error_summary,
    claim_analysis,
    evaluate_project_platforms,
    fail_analysis,
    publish_succeeded,
    select_analysis_scope,
)
from app.geo_generate.services.optimization_reason import (
    OptimizationReasonGenerator,
    build_default_optimization_reason_generator,
)
from app.geo_generate.services.optimization_reason_evidence import (
    load_optimization_reason_evidence,
)
from app.geo_generate.services.scope import require_target_brand
from app.geo_monitoring.models import MonitorProject


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="单 prompt 优化分析落库可行性验证（需显式授权真实 LLM）",
    )
    parser.add_argument("--project-id", type=int, required=True, help="监测项目 ID")
    parser.add_argument(
        "--prompt-id",
        type=int,
        default=None,
        help="指定 prompt_id；省略则取评价结果中最小者",
    )
    parser.add_argument(
        "--allow-real-llm",
        action="store_true",
        help="显式允许发起真实 LLM 调用（可能产生费用）",
    )
    return parser


async def run_one_prompt(
    *,
    project_id: int,
    prompt_id: int | None,
) -> dict:
    settings = get_settings()
    if not settings.GEO_GENERATE_OPTIMIZATION_REASON_ENABLED:
        raise BusinessException(
            message="优化理由生成能力未配置", code=50346, status_code=503
        )

    period_end = now_store()
    period_start = period_end - timedelta(days=7)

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
        if not evaluated_issues:
            raise BusinessException(
                message="窗口内无待优化问题可验证", code=40900, status_code=409
            )

        by_prompt = {int(item.prompt_id): item for item in evaluated_issues}
        if prompt_id is None:
            selected_id = min(by_prompt)
        else:
            selected_id = int(prompt_id)
            if selected_id not in by_prompt:
                available = sorted(by_prompt)
                raise BusinessException(
                    message=(
                        f"prompt_id={selected_id} 不在本窗口评价结果中；"
                        f"可选={available[:20]}"
                    ),
                    code=40900,
                    status_code=409,
                )
        selected = by_prompt[selected_id]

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
        tenant_id = analysis.tenant_id
        target_brand_id = int(analysis.target_brand_id)
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()

    db = SessionLocal()
    try:
        claimed = claim_analysis(db, analysis_id)
        if claimed is None:
            raise RuntimeError(f"无法认领 analysis_id={analysis_id}")
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()

    generator: OptimizationReasonGenerator | None = None
    try:
        generator = await build_default_optimization_reason_generator(settings)

        db = SessionLocal()
        try:
            evidence_bundle = load_optimization_reason_evidence(
                db,
                project_id=project_id,
                target_brand_id=target_brand_id,
                monitor_run_ids=scope.monitor_run_ids,
                prompt_ids=[selected_id],
            )
        finally:
            db.close()

        context = _build_reason_context(
            analysis_id=analysis_id,
            project_id=project_id,
            target_brand_id=target_brand_id,
            evaluated=selected,
            monitor_run_ids=scope.monitor_run_ids,
            period_start=scope.period_start,
            period_end=scope.period_end,
            evidence_bundle=evidence_bundle,
        )
        optimization_reason, reason_prompt, reason_model = await generator.generate(
            context
        )
        issue_row = _build_issue_row(
            analysis_id=analysis_id,
            project_id=project_id,
            tenant_id=tenant_id,
            evaluated=selected,
            optimization_reason=optimization_reason,
            reason_prompt=reason_prompt,
            analyzed_at=now_store(),
        )

        db = SessionLocal()
        try:
            analysis = analysis_repo.get_by_id(db, analysis_id)
            if analysis is None:
                raise RuntimeError(f"analysis_id={analysis_id} 不存在")
            publish_succeeded(
                db,
                analysis,
                monitor_run_ids=scope.monitor_run_ids,
                issues=[issue_row],
                reason_model=reason_model,
            )
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

        return {
            "analysis_id": analysis_id,
            "project_id": project_id,
            "prompt_id": selected_id,
            "status": "succeeded",
            "reason_model": reason_model,
            "priority": selected.priority,
            "optimization_reason": optimization_reason,
            "monitor_run_count": len(scope.monitor_run_ids),
            "evaluated_issue_count": len(evaluated_issues),
        }
    except Exception as exc:
        db = SessionLocal()
        try:
            message = (
                str(exc.message)
                if isinstance(exc, BusinessException)
                else _sanitize_error_summary(exc)
            )
            if isinstance(exc, OptimizationReasonGenerationError):
                message = str(exc) or message
            stage = (
                "llm"
                if isinstance(exc, OptimizationReasonGenerationError)
                else "pipeline"
            )
            summary = build_error_summary(message=message, stage=stage, exc=exc)
            fail_analysis(db, analysis_id, summary)
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()
        return {
            "analysis_id": analysis_id,
            "project_id": project_id,
            "prompt_id": selected_id,
            "status": "failed",
            "error_summary": summary,
            "evaluated_issue_count": len(evaluated_issues),
        }
    finally:
        # 本脚本持有默认生成器（未注入流水线），成功与失败路径都必须关闭
        if generator is not None:
            await generator.aclose()


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(list(argv) if argv is not None else None)
    if not args.allow_real_llm:
        print(
            "拒绝执行：缺少显式授权标志 --allow-real-llm",
            file=sys.stderr,
        )
        return 2

    try:
        result = run_async_from_sync(
            lambda: run_one_prompt(
                project_id=int(args.project_id),
                prompt_id=args.prompt_id,
            )
        )
    except BusinessException as exc:
        print(
            json.dumps(
                {
                    "status": "rejected",
                    "code": exc.code,
                    "message": exc.message,
                },
                ensure_ascii=False,
            )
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
        )
        return 1

    print(json.dumps(result, ensure_ascii=False))
    return 0 if result.get("status") == "succeeded" else 1


if __name__ == "__main__":
    raise SystemExit(main())
