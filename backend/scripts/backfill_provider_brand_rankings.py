"""模力指数第三方品牌排名历史回填运维脚本。

用法（在 backend/ 目录下，使用 .venv）::

    .venv\\Scripts\\python.exe scripts\\backfill_provider_brand_rankings.py --dry-run
    .venv\\Scripts\\python.exe scripts\\backfill_provider_brand_rankings.py --batch-size 200

不调用真实模力指数接口、不产生费用。仅在 collection_source=molizhishu 的运行下
扫描缺失结构化排名的回答，按 provider_result_json → raw_response_json →
context_json.provider_* 优先级恢复并写入 geo_answer_provider_brand_ranking。

注意：context_json 历史最多仅保存 20 条排名（_MAX_PROVIDER_RANKINGS），无法完整
恢复 allRankings；此类历史数据以可恢复部分为准。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

# 允许以 `python scripts/backfill_provider_brand_rankings.py` 直接运行
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.database import SessionLocal  # noqa: E402
from app.geo_monitoring.services.provider_brand_backfill import (  # noqa: E402
    backfill_provider_brand_rankings,
)


def main() -> int:
    parser = argparse.ArgumentParser(description="回填模力指数第三方品牌排名历史数据")
    parser.add_argument(
        "--batch-size", type=int, default=100, help="每批扫描的回答数（默认 100）"
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="只统计不写库；正式回填前建议先 dry-run 确认范围",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="最多扫描的回答数（用于小范围验证）",
    )
    args = parser.parse_args()

    db = SessionLocal()
    try:
        stats = backfill_provider_brand_rankings(
            db,
            batch_size=args.batch_size,
            dry_run=args.dry_run,
            limit=args.limit,
        )
    finally:
        db.close()

    prefix = "[dry-run] " if args.dry_run else ""
    print(
        prefix
        + json.dumps(stats.as_dict(), ensure_ascii=False, indent=2)
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
