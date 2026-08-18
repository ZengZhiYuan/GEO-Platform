r"""历史 ObservationCitation URL 匹配键回填（默认 dry-run）。

用法（backend/ 目录，必须使用 backend/.venv）::

    .venv\Scripts\python.exe scripts\backfill_observation_citation_url_hash.py
    .venv\Scripts\python.exe scripts\backfill_observation_citation_url_hash.py --apply
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from sqlalchemy import func, or_, select


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.database import SessionLocal  # noqa: E402
from app.geo_monitoring.observation_models import ObservationCitation  # noqa: E402
from app.geo_monitoring.services.citation_urls import (  # noqa: E402
    build_citation_url_match_key,
)


def run(*, apply: bool, batch_size: int) -> dict[str, int | bool]:
    scanned = updated = invalid = 0
    cursor = 0
    with SessionLocal() as db:
        while True:
            rows = list(
                db.execute(
                    select(ObservationCitation)
                    .where(
                        ObservationCitation.id > cursor,
                        ObservationCitation.is_citation.is_(True),
                        ObservationCitation.url_match_hash.is_(None),
                        or_(
                            ObservationCitation.normalized_url.is_not(None),
                            ObservationCitation.url.is_not(None),
                        ),
                    )
                    .order_by(ObservationCitation.id)
                    .limit(batch_size)
                ).scalars()
            )
            if not rows:
                break
            for row in rows:
                cursor = row.id
                scanned += 1
                key = build_citation_url_match_key(row.normalized_url or row.url)
                if key is None:
                    invalid += 1
                    continue
                updated += 1
                if apply:
                    row.normalized_url = key.normalized_url
                    row.url_match_version = key.version
                    row.url_match_hash = key.sha256
            if apply:
                db.commit()
            else:
                db.rollback()
        remaining = int(
            db.scalar(
                select(func.count())
                .select_from(ObservationCitation)
                .where(
                    ObservationCitation.url_match_hash.is_(None),
                    ObservationCitation.is_citation.is_(True),
                    or_(
                        ObservationCitation.normalized_url.is_not(None),
                        ObservationCitation.url.is_not(None),
                    ),
                )
            )
            or 0
        )
    return {
        "apply": apply,
        "scanned": scanned,
        "updated_or_updatable": updated,
        "invalid": invalid,
        "remaining": remaining,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="回填作品引用 URL 匹配键")
    parser.add_argument(
        "--apply",
        action="store_true",
        help="实际分批提交；省略时只做 dry-run",
    )
    parser.add_argument("--batch-size", type=int, default=1000)
    args = parser.parse_args()
    if args.batch_size < 1 or args.batch_size > 10000:
        parser.error("--batch-size 必须在 1..10000")
    result = run(apply=args.apply, batch_size=args.batch_size)
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
