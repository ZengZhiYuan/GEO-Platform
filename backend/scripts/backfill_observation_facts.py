"""四个项目历史 Observation 事实回填运维脚本（生产）。

用法（backend/ 目录下，使用 .venv）::

    .venv\\Scripts\\python.exe scripts\\backfill_observation_facts.py \\
        --project-ids 196,198,199,200 --dry-run
    .venv\\Scripts\\python.exe scripts\\backfill_observation_facts.py \\
        --project-ids 196,198,199,200
    .venv\\Scripts\\python.exe scripts\\backfill_observation_facts.py \\
        --project-ids 196,198,199,200 --run-ids 123,456 --rebuild

只读旧表；新事实 ID 来自生产号段（ID_SEGMENT_NAMESPACE）。执行前请先备份数据库；
先 --dry-run 审阅计划，再实跑并以对账报告确认"不遗漏"。退出码 0 = 全部对账通过。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

# 允许以 `python scripts/backfill_observation_facts.py` 直接运行
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.database import SessionLocal  # noqa: E402
from app.core.id_generator_runtime import (  # noqa: E402
    initialize_id_generator,
    shutdown_id_generator,
)
from app.geo_monitoring.services.observation_fact_backfill import (  # noqa: E402
    BackfillOptions,
    backfill_projects,
)


def _parse_id_list(raw: str, arg_name: str) -> tuple[int, ...]:
    """解析逗号分隔的 ID 列表；空或畸形输入报 argparse 错而非 traceback。"""
    try:
        ids = tuple(int(part) for part in raw.split(",") if part.strip())
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            f"{arg_name} 必须是逗号分隔的整数"
        ) from exc
    if not ids:
        raise argparse.ArgumentTypeError(f"{arg_name} 不能为空")
    return ids


def _parse_run_ids(raw: str) -> tuple[int, ...]:
    """解析 --run-ids：平铺（123,456）或按项目分组（196:1,2;198:3,4）。

    分组形式仅用于组织与可读性（审计）；最终以 run_id 集合与
    --project-ids 取交集。空或畸形输入报 argparse 错而非 traceback。
    """
    parts = [part.strip() for part in raw.split(";") if part.strip()]
    if not parts:
        raise argparse.ArgumentTypeError("--run-ids 不能为空")
    run_ids: list[int] = []
    for part in parts:
        if ":" in part:
            project_part, _, ids_part = part.partition(":")
            try:
                int(project_part.strip())
            except ValueError as exc:
                raise argparse.ArgumentTypeError(
                    "--run-ids 分组格式须为 项目ID:run1,run2（如 196:1,2）"
                ) from exc
            for item in ids_part.split(","):
                item = item.strip()
                if not item:
                    continue
                try:
                    run_ids.append(int(item))
                except ValueError as exc:
                    raise argparse.ArgumentTypeError(
                        "--run-ids 必须是逗号分隔的整数"
                    ) from exc
        else:
            for item in part.split(","):
                item = item.strip()
                if not item:
                    continue
                try:
                    run_ids.append(int(item))
                except ValueError as exc:
                    raise argparse.ArgumentTypeError(
                        "--run-ids 必须是逗号分隔的整数"
                    ) from exc
    if not run_ids:
        raise argparse.ArgumentTypeError("--run-ids 不能为空")
    return tuple(run_ids)


def _print_report(report) -> None:
    if report.dry_run:
        print("=== dry-run 计划（不写库）===")
        for run_id, planned in sorted(report.planned.items()):
            print(
                f"run_id={run_id} project_id={planned['project_id']} "
                f"status={planned['status']}/{planned['analysis_status']} "
                f"action={planned['action']} "
                f"tasks={planned['tasks']} answers={planned['answers']} "
                f"citations={planned['citations']} "
                f"expected_query_count={planned['expected_query_count']} "
                f"contains_brand_missing={planned['contains_brand_missing']} "
                f"task_mismatch={planned['task_mismatch']}"
            )
        risky = [
            run_id for run_id, planned in sorted(report.planned.items())
            if planned["contains_brand_missing"] or planned["task_mismatch"]
        ]
        if risky:
            print(f"⚠️ 风险 Run（实跑会失败或需人工审阅，见 --rebuild/补救说明）：{risky}")
        print(f"计划 Run 数：{len(report.planned)}")
        return
    print("=== 回填结果 ===")
    print(f"成功：{report.succeeded}")
    print(f"跳过（已有事实）：{report.skipped}")
    print(f"失败：{report.failed}")
    for run_id, rec in sorted(report.reconciliations.items()):
        print(
            f"run_id={run_id} passed={rec.passed} "
            f"observation={rec.observation_count}/{rec.task_count} "
            f"success_obs={rec.success_observation_count}/{rec.answer_count} "
            f"citation={rec.new_citation_count}/{rec.old_citation_count} "
            f"expected={rec.expected_query_count} "
            f"integrity={rec.integrity_status}"
        )
    print(f"对账全部通过：{report.passed()}")


def main() -> int:
    parser = argparse.ArgumentParser(description="四个项目历史 Observation 事实回填")
    parser.add_argument(
        "--project-ids",
        required=True,
        type=lambda raw: _parse_id_list(raw, "--project-ids"),
        help="逗号分隔的项目 ID，例如 196,198,199,200",
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="只读规划，不写库"
    )
    parser.add_argument(
        "--rebuild", action="store_true", help="重建已有事实（先删后建）"
    )
    parser.add_argument(
        "--run-ids", default=None,
        type=_parse_run_ids,
        help="Run ID 清单：平铺（123,456）或按项目分组（196:1,2;198:3,4）；"
             "给出后仅处理这些 Run（不再要求状态终态，以清单为准）",
    )
    args = parser.parse_args()

    project_ids = args.project_ids
    run_ids = args.run_ids or ()
    options = BackfillOptions(
        project_ids=project_ids,
        dry_run=args.dry_run,
        rebuild=args.rebuild,
        run_ids=run_ids,
    )

    db = SessionLocal()
    try:
        initialize_id_generator(SessionLocal)
        report = backfill_projects(db, options)
        _print_report(report)
        return 0 if report.passed() else 1
    finally:
        shutdown_id_generator()
        db.close()


if __name__ == "__main__":
    sys.exit(main())
