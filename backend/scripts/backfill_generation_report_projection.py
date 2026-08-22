r"""生成域 → 监测域报告投影历史回填（默认 dry-run）。

扫描全部 ``succeeded`` 的优化分析与 ``completed`` 的生成文章，逐个调用发布器
写入 ``geo_report_generation_projection`` 脱敏快照；幂等 upsert，可重复执行。

用法（backend/ 目录，必须使用 backend/.venv）::

    .venv\Scripts\python.exe scripts\backfill_generation_report_projection.py
    .venv\Scripts\python.exe scripts\backfill_generation_report_projection.py --apply
    .venv\Scripts\python.exe scripts\backfill_generation_report_projection.py \
        --apply --analysis-id 7 --article-id 12 --limit 200

默认（不传 ``--apply``）只打印将处理数量与样本（源 ID），零写入。
``--dry-run`` 与 ``--apply`` 互斥；指定 ``--analysis-id`` / ``--article-id`` 时
只处理对应记录；``--limit`` 限制单类最多处理条数（配合 dry-run 抽样预览）。

本脚本是运维入口，不参与测试与启动流程；单条发布失败只记录日志并继续，
不中断整批回填。
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

from sqlalchemy import select

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.database import SessionLocal  # noqa: E402
from app.geo_generate.models import (  # noqa: E402
    GenerateArticle,
    OptimizationAnalysis,
)
from app.geo_generate.services.report_projection import (  # noqa: E402
    publish_article_projection,
    publish_optimization_analysis_projection,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
logger = logging.getLogger("backfill_generation_report_projection")


def _collect_analysis_ids(
    db, *, analysis_id: int | None, limit: int | None
) -> list[int]:
    stmt = select(OptimizationAnalysis.id).where(
        OptimizationAnalysis.status == "succeeded",
        OptimizationAnalysis.is_deleted.is_(False),
    )
    if analysis_id is not None:
        stmt = stmt.where(OptimizationAnalysis.id == analysis_id)
    stmt = stmt.order_by(OptimizationAnalysis.id.asc())
    if limit is not None:
        stmt = stmt.limit(limit)
    return [int(row) for row in db.execute(stmt).scalars().all()]


def _collect_article_ids(
    db, *, article_id: int | None, limit: int | None
) -> list[int]:
    stmt = select(GenerateArticle.id).where(
        GenerateArticle.status == "completed",
        GenerateArticle.is_deleted.is_(False),
    )
    if article_id is not None:
        stmt = stmt.where(GenerateArticle.id == article_id)
    stmt = stmt.order_by(GenerateArticle.id.asc())
    if limit is not None:
        stmt = stmt.limit(limit)
    return [int(row) for row in db.execute(stmt).scalars().all()]


def run(
    *,
    apply: bool,
    analysis_id: int | None = None,
    article_id: int | None = None,
    limit: int | None = None,
) -> dict:
    with SessionLocal() as db:
        analysis_ids = _collect_analysis_ids(db, analysis_id=analysis_id, limit=limit)
        article_ids = _collect_article_ids(db, article_id=article_id, limit=limit)

    result: dict = {
        "apply": apply,
        "analysis_candidate_count": len(analysis_ids),
        "article_candidate_count": len(article_ids),
        "analysis_sample_ids": analysis_ids[:5],
        "article_sample_ids": article_ids[:5],
    }
    if not apply:
        result["published"] = 0
        result["failed"] = 0
        return result

    published = 0
    failed = 0
    for analysis_id in analysis_ids:
        try:
            ok = publish_optimization_analysis_projection(
                SessionLocal, analysis_id
            )
        except Exception:  # noqa: BLE001 — 单条失败不中断整批
            logger.exception("回填优化分析投影失败 analysis_id=%s", analysis_id)
            ok = False
        if ok:
            published += 1
        else:
            failed += 1

    for article_id in article_ids:
        try:
            ok = publish_article_projection(SessionLocal, article_id)
        except Exception:  # noqa: BLE001 — 单条失败不中断整批
            logger.exception("回填文章投影失败 article_id=%s", article_id)
            ok = False
        if ok:
            published += 1
        else:
            failed += 1

    result["published"] = published
    result["failed"] = failed
    return result


def main() -> int:
    parser = argparse.ArgumentParser(
        description="生成域报告投影历史回填（幂等 upsert）"
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--dry-run",
        action="store_true",
        help="只统计并打印样本，零写入（默认行为）",
    )
    mode.add_argument(
        "--apply",
        action="store_true",
        help="实际发布投影；省略时只做 dry-run",
    )
    parser.add_argument("--analysis-id", type=int, default=None)
    parser.add_argument("--article-id", type=int, default=None)
    parser.add_argument("--limit", type=int, default=None, help="单类最多处理条数")
    args = parser.parse_args()
    if args.limit is not None and args.limit < 1:
        parser.error("--limit 必须 >= 1")

    result = run(
        apply=args.apply,
        analysis_id=args.analysis_id,
        article_id=args.article_id,
        limit=args.limit,
    )
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
