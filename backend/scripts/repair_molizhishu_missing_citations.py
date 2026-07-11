"""Repair molizhishu answers that lack geo_answer_citation rows.

Re-fetches completed provider results and writes citations into the DB.
Manual script; may call paid Molizhishu APIs when --allow-paid-provider is set.

Usage (repo root)::

    backend\\.venv\\Scripts\\python.exe backend/scripts/repair_molizhishu_missing_citations.py --run-id 50 --dry-run
    backend\\.venv\\Scripts\\python.exe backend/scripts/repair_molizhishu_missing_citations.py --run-id 50 --allow-paid-provider
    backend\\.venv\\Scripts\\python.exe backend/scripts/repair_molizhishu_missing_citations.py --answer-id 939 --replace-test-data --allow-paid-provider
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

_BACKEND_ROOT = Path(__file__).resolve().parents[1]
_SCRIPTS_DIR = Path(__file__).resolve().parent
for path in (_BACKEND_ROOT, _SCRIPTS_DIR):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.core.config import settings
from app.core.database import SessionLocal
from app.geo_monitoring.adapters.molizhishu import (
    get_molizhishu_subtask_result,
    platform_answer_from_molizhishu_result,
)
from app.geo_monitoring.models import Answer, AnswerCitation, QueryTask
from app.geo_monitoring.repositories import answers as answer_repo
from app.geo_monitoring.services.collection import (
    extract_domain,
    normalize_citation_url,
)
from app.geo_monitoring.services.platforms import MOLIZHISHU_PLATFORM_MAPPINGS
from smoke_preflight import ensure_allow_paid_provider, print_preflight_report


def _resolve_molizhishu_platform(platform_code: str) -> tuple[str, str]:
    spec = MOLIZHISHU_PLATFORM_MAPPINGS.get(platform_code)
    if spec is None:
        raise ValueError(f"unsupported molizhishu platform_code={platform_code!r}")
    return spec["molizhishu_platform"], spec.get("mode") or "search"


def _is_test_citation_row(row: AnswerCitation) -> bool:
    domain = (row.domain or "").lower()
    url = (row.url or "").lower()
    return domain == "example.com" or "example.com" in url


def _needs_repair(
    answer: Answer,
    *,
    replace_test_data: bool,
    replace_existing: bool,
) -> bool:
    if not answer.citations:
        return True
    if replace_existing:
        return True
    if replace_test_data and all(_is_test_citation_row(row) for row in answer.citations):
        return True
    return False


def _iter_targets(
    db: Session,
    *,
    run_id: int | None,
    answer_id: int | None,
    platform_codes: list[str] | None,
    replace_test_data: bool,
    replace_existing: bool,
) -> list[tuple[Answer, QueryTask]]:
    stmt = (
        select(Answer, QueryTask)
        .join(QueryTask, QueryTask.id == Answer.task_id)
        .options(selectinload(Answer.citations))
        .where(
            Answer.is_deleted.is_(False),
            QueryTask.is_deleted.is_(False),
            QueryTask.provider_name == "molizhishu",
        )
    )
    if answer_id is not None:
        stmt = stmt.where(Answer.id == answer_id)
    if run_id is not None:
        stmt = stmt.where(QueryTask.run_id == run_id)
    if platform_codes:
        stmt = stmt.where(Answer.platform_code.in_(platform_codes))

    rows = db.execute(stmt).all()
    targets: list[tuple[Answer, QueryTask]] = []
    for answer, task in rows:
        if _needs_repair(
            answer,
            replace_test_data=replace_test_data,
            replace_existing=replace_existing,
        ):
            targets.append((answer, task))
    return targets


async def _fetch_platform_answer(task: QueryTask, answer: Answer) -> tuple[dict, object]:
    task_id = (task.provider_task_id or "").strip()
    subtask_id = (task.provider_subtask_id or "").strip()
    if not task_id or not subtask_id:
        request_json = task.request_json or {}
        task_id = str(request_json.get("molizhishu_task_id") or task_id).strip()
        subtask_id = str(request_json.get("molizhishu_subtask_id") or subtask_id).strip()
    if not task_id or not subtask_id:
        raise ValueError(f"answer_id={answer.id} missing molizhishu task/subtask ids")

    molizhishu_platform, mode = _resolve_molizhishu_platform(answer.platform_code)
    token = settings.MOLIZHISHU_API_TOKEN.strip()
    result_data = await get_molizhishu_subtask_result(
        task_id,
        subtask_id,
        api_key=token,
        base_url=settings.MOLIZHISHU_BASE_URL,
        timeout_seconds=settings.MOLIZHISHU_REQUEST_TIMEOUT_SECONDS,
        molizhishu_platform=molizhishu_platform,
        mode=task.provider_mode or mode,
        last_status=task.provider_status,
    )
    payload = result_data.get("data")
    if not isinstance(payload, dict):
        payload = result_data
    platform_answer = platform_answer_from_molizhishu_result(
        payload,
        model=answer.model_name or "",
        subtask_id=subtask_id,
        raw_response={"result": result_data},
    )
    return payload, platform_answer


def _write_citations(
    db: Session,
    answer: Answer,
    platform_answer,
    *,
    replace_existing: bool,
) -> int:
    if not platform_answer.citations:
        return 0
    if answer.citations:
        if not replace_existing:
            return 0
        for row in list(answer.citations):
            db.delete(row)
        db.flush()

    used_citation_nos: set[int] = set()
    for index, citation in enumerate(platform_answer.citations, start=1):
        normalized_url = normalize_citation_url(citation.get("url"))
        citation_no = citation.get("citation_no") or index
        if citation_no in used_citation_nos:
            while citation_no in used_citation_nos:
                citation_no += 1
        used_citation_nos.add(citation_no)
        answer_repo.add_citation(
            db,
            AnswerCitation(
                answer_id=answer.id,
                citation_no=citation_no,
                title=citation.get("title"),
                url=normalized_url,
                domain=extract_domain(normalized_url),
                source_type=citation.get("source_type"),
                quoted_text=citation.get("quoted_text") or citation.get("snippet"),
                site_name=citation.get("site_name"),
                icon_url=citation.get("icon_url"),
            ),
        )
    answer.raw_response_json = platform_answer.raw_response
    return len(platform_answer.citations)


async def _run(args: argparse.Namespace) -> int:
    if not args.dry_run:
        ensure_allow_paid_provider(
            allow_paid_provider=args.allow_paid_provider,
            action="repair_molizhishu_missing_citations",
        )
        report = print_preflight_report(settings)
        if not report.get("ready_for_paid_molizhishu"):
            return 1

    db = SessionLocal()
    try:
        targets = _iter_targets(
            db,
            run_id=args.run_id,
            answer_id=args.answer_id,
            platform_codes=args.platform_codes,
            replace_test_data=args.replace_test_data,
            replace_existing=args.replace_existing,
        )
        if not targets:
            print("No answers need citation repair.")
            return 0

        repaired = 0
        failed = 0
        for answer, task in targets:
            replace_existing = args.replace_existing or (
                args.replace_test_data and bool(answer.citations)
            )
            print(
                f"answer_id={answer.id} task_id={task.id} "
                f"platform={answer.platform_code} existing_citations={len(answer.citations)}"
            )
            try:
                payload, platform_answer = await _fetch_platform_answer(task, answer)
            except Exception as exc:
                failed += 1
                print(f"  fetch failed: {exc}")
                continue
            status = payload.get("status")
            print(
                f"  provider status={status!r} citation_count={len(platform_answer.citations)}"
            )
            if args.dry_run:
                continue
            try:
                count = _write_citations(
                    db,
                    answer,
                    platform_answer,
                    replace_existing=replace_existing,
                )
            except Exception as exc:
                failed += 1
                print(f"  write failed: {exc}")
                continue
            if count:
                repaired += 1
                print(f"  wrote {count} citations")
            else:
                print("  skipped (no citations in provider result)")

        if not args.dry_run and repaired:
            db.commit()
            print(f"Committed {repaired} answer(s).")
        elif args.dry_run:
            print(f"Dry-run: inspected {len(targets)} answer(s).")
        if failed:
            print(f"Failed {failed} answer(s).")
            return 1
        return 0
    except Exception as exc:
        db.rollback()
        print(f"Repair failed: {exc}")
        return 1
    finally:
        db.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-id", type=int, help="Limit to a monitor run id")
    parser.add_argument("--answer-id", type=int, help="Repair a single answer id")
    parser.add_argument(
        "--platform-codes",
        nargs="*",
        help="Optional platform_code filter, e.g. molizhishu_doubao_web",
    )
    parser.add_argument(
        "--replace-test-data",
        action="store_true",
        help="Replace existing example.com test citations",
    )
    parser.add_argument(
        "--replace-existing",
        action="store_true",
        help="Replace existing citations (e.g. re-align citation_no with provider index)",
    )
    parser.add_argument("--dry-run", action="store_true", help="Fetch only, do not write")
    parser.add_argument(
        "--allow-paid-provider",
        action="store_true",
        help="Allow real Molizhishu API calls (may incur fees)",
    )
    args = parser.parse_args()
    if args.run_id is None and args.answer_id is None:
        parser.error("Specify --run-id and/or --answer-id")
    return asyncio.run(_run(args))


if __name__ == "__main__":
    raise SystemExit(main())
