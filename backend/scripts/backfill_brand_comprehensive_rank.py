"""brand_comprehensive_rank 历史快照幂等回填运维脚本。

用法（在 backend/ 目录下，使用 .venv）::

    .venv\\Scripts\\python.exe scripts\\backfill_brand_comprehensive_rank.py --dry-run
    .venv\\Scripts\\python.exe scripts\\backfill_brand_comprehensive_rank.py --project-id 7
    .venv\\Scripts\\python.exe scripts\\backfill_brand_comprehensive_rank.py --run-id 123 --batch-size 50

只扫描 ``collection_source=molizhishu`` 且存在 ``geo_answer_provider_brand_ranking``
数据的 Run；逐 Run 复用 Task 2 全品牌聚合 + Task 4 幂等快照写入；按批次提交，
异常时回滚当前批次并向上抛出。dry-run 执行计算（planned_snapshots 可信）但不写库。

数据库连接仅来自项目 ``DATABASE_URL``，不在脚本中硬编码地址。
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

# 允许以 `python scripts/backfill_brand_comprehensive_rank.py` 直接运行
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import select  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from app.core.database import SessionLocal  # noqa: E402
from app.core.timezone import to_store  # noqa: E402
from app.geo_monitoring.agents.nodes import (  # noqa: E402
    _resolve_run_platform_codes,
    _upsert_run_comprehensive_rank_snapshots,
)
from app.geo_monitoring.analysis.scopes import ProviderAnswerScope  # noqa: E402
from app.geo_monitoring.models import (  # noqa: E402
    Answer,
    AnswerProviderBrandRanking,
    Brand,
    MonitorRun,
    QueryTask,
)
from app.geo_monitoring.services.provider_brand_analysis import (  # noqa: E402
    aggregate_all_observed_brand_rankings,
)


@dataclass(frozen=True)
class BackfillSummary:
    """回填汇总指标。"""

    scanned_runs: int
    skipped_runs: int
    planned_snapshots: int
    written_snapshots: int


def _qualifying_runs(
    db: Session,
    *,
    project_id: int | None,
    run_id: int | None,
) -> tuple[list[MonitorRun], int]:
    """筛出 molizhishu + 有 provider 排名数据的 Run；其余计入 skipped。

    与 nodes._upsert_run_comprehensive_rank_snapshots 的口径一致：只对
    collection_source='molizhishu' 的 Run 写综合排名快照。provider 排名数据是
    综合排名的输入，缺失时视为空运行跳过。
    """
    user_filter = [MonitorRun.is_deleted.is_(False)]
    if project_id is not None:
        user_filter.append(MonitorRun.project_id == project_id)
    if run_id is not None:
        user_filter.append(MonitorRun.id == run_id)

    candidates = list(
        db.execute(
            select(MonitorRun).where(*user_filter).order_by(MonitorRun.id)
        )
        .scalars()
        .all()
    )

    qualifying: list[MonitorRun] = []
    skipped = 0
    for run in candidates:
        if run.collection_source != "molizhishu":
            skipped += 1
            continue
        has_provider_rows = db.execute(
            select(AnswerProviderBrandRanking.id)
            .join(Answer, Answer.id == AnswerProviderBrandRanking.answer_id)
            .join(QueryTask, QueryTask.id == Answer.task_id)
            .where(
                QueryTask.run_id == run.id,
                QueryTask.is_deleted.is_(False),
                Answer.is_deleted.is_(False),
                AnswerProviderBrandRanking.is_deleted.is_(False),
            )
            .limit(1)
        ).first() is not None
        if not has_provider_rows:
            skipped += 1
            continue
        qualifying.append(run)
    return qualifying, skipped


def _load_target_and_competitors(
    db: Session, *, project_id: int
) -> tuple[Brand | None, list[Brand]]:
    """加载项目活动 target + competitor 品牌；target 缺失返回 (None, [])。

    与 services.competitor_analysis._load_target_brand /
    _load_competitor_brands 同口径：brand_type 严格匹配，soft-deleted / 非
    active 排除。回填不使用 candidate 兜底（与 nodes.py 上游 resolve 流程解耦），
    只对显式配置的 target/competitor 写快照。
    """
    rows = list(
        db.execute(
            select(Brand).where(
                Brand.project_id == project_id,
                Brand.is_deleted.is_(False),
                Brand.status == "active",
            ).order_by(Brand.id)
        )
        .scalars()
        .all()
    )
    target = next((brand for brand in rows if brand.brand_type == "target"), None)
    competitors = [brand for brand in rows if brand.brand_type == "competitor"]
    return target, competitors


def _snapshot_at_for_backfill(run: MonitorRun) -> datetime:
    """历史回填按 Run 的真实完成时间写快照，避免按回填当天折叠趋势点。"""
    raw = run.completed_at or run.finished_at or run.updated_at or run.created_at
    return to_store(raw)


def _ranking_scopes_for_run(db: Session, run: MonitorRun) -> tuple[str | None, ...]:
    """返回综合排名回填范围：整体(NULL) + Run 中每个单平台。"""
    return (None, *_resolve_run_platform_codes(db, run))


def backfill_brand_comprehensive_ranks(
    db: Session,
    *,
    project_id: int | None,
    run_id: int | None,
    batch_size: int,
    dry_run: bool,
) -> BackfillSummary:
    """幂等回填 brand_comprehensive_rank 历史快照。

    函数流程（按 brief Step 2）：
        1. 查询 molizhishu + 有 provider 排名数据的 Run；
        2. 逐 Run 调用 Task 2 ``aggregate_all_observed_brand_rankings``；
        3. 筛选 target + competitor（brand_type 严格匹配）；
        4. dry-run 只累计 ``planned_snapshots``；
        5. 非 dry-run 调用 Task 4 ``_upsert_run_comprehensive_rank_snapshots``；
        6. 每处理 ``batch_size`` 个 Run 提交一次；
        7. 异常时回滚当前批次并向上抛出。

    服务函数保持 DB-agnostic（仅依赖传入的 Session），CLI 负责从
    ``DATABASE_URL`` 构造会话。
    """
    if batch_size < 1:
        raise ValueError("batch_size 必须 >= 1")

    runs, skipped_runs = _qualifying_runs(
        db, project_id=project_id, run_id=run_id
    )

    scanned_runs = 0
    planned_snapshots = 0
    written_snapshots = 0
    processed_since_commit = 0

    for run in runs:
        target, competitors = _load_target_and_competitors(
            db, project_id=run.project_id
        )
        # 防御：target 缺失视为配置不完整，跳过该 Run（Task 4 也会防御性 return）。
        if target is None:
            skipped_runs += 1
            continue

        scanned_runs += 1

        # 与 _upsert_run_comprehensive_rank_snapshots 同口径：整体(NULL) + 各单平台范围内，
        # brand_id 属于 {target, *competitors} 且 comprehensive_rank 非 None 才落快照。
        # dry-run 必须把整体和单平台计划写入数都计入，避免只统计整体导致回填规模被低估。
        active_brand_ids: set[int] = {target.id}
        active_brand_ids.update(competitor.id for competitor in competitors)
        planned_for_run = 0
        for scope in _ranking_scopes_for_run(db, run):
            scope_rows = aggregate_all_observed_brand_rankings(
                db,
                project_id=run.project_id,
                run_id=run.id,
                platform_codes=[scope] if scope is not None else None,
                start_at=None,
                end_at=None,
                # 业务综合排名快照同口径：仅自然样本池（Task 9），与 nodes
                # _upsert_run_comprehensive_rank_snapshots 保持一致。
                answer_scope=ProviderAnswerScope.ORGANIC_BRAND,
            )
            planned_for_run += sum(
                1
                for row in scope_rows
                if row.brand_id is not None
                and row.brand_id in active_brand_ids
                and row.comprehensive_rank is not None
            )
        planned_snapshots += planned_for_run

        if dry_run:
            processed_since_commit += 1
            continue

        try:
            _upsert_run_comprehensive_rank_snapshots(
                db,
                run=run,
                target_brand_id=target.id,
                competitor_brand_ids=[c.id for c in competitors],
                snapshot_at=_snapshot_at_for_backfill(run),
            )
        except Exception:
            db.rollback()
            raise
        # Task 4 按 active 集合 + comprehensive_rank 非 None 写快照，与上方 planned 同口径。
        written_snapshots += planned_for_run
        processed_since_commit += 1

        if processed_since_commit >= batch_size:
            db.commit()
            processed_since_commit = 0

    # 提交剩余批次（dry-run 也 commit 以保持会话状态一致：本函数只读，不产生副作用）
    if processed_since_commit > 0:
        db.commit()

    return BackfillSummary(
        scanned_runs=scanned_runs,
        skipped_runs=skipped_runs,
        planned_snapshots=planned_snapshots,
        written_snapshots=written_snapshots,
    )


def main() -> int:
    parser = argparse.ArgumentParser(
        description="回填 brand_comprehensive_rank 历史快照（molizhishu Run）"
    )
    parser.add_argument(
        "--project-id",
        type=int,
        default=None,
        help="只回填指定项目下的 Run（默认全部项目）",
    )
    parser.add_argument(
        "--run-id",
        type=int,
        default=None,
        help="只回填指定 Run（默认符合条件的历史 Run 全部处理）",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=100,
        help="每处理多少个 Run 提交一次（默认 100，最小 1）",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="只统计不写库；正式回填前建议先 dry-run 确认范围",
    )
    args = parser.parse_args()

    if args.batch_size < 1:
        parser.error("--batch-size 最小为 1")

    db = SessionLocal()
    try:
        summary = backfill_brand_comprehensive_ranks(
            db,
            project_id=args.project_id,
            run_id=args.run_id,
            batch_size=args.batch_size,
            dry_run=args.dry_run,
        )
    finally:
        db.close()

    prefix = "[dry-run] " if args.dry_run else ""
    print(prefix + json.dumps(asdict(summary), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
