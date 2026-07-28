"""品牌导向 Prompt 历史范围 dry-run 审计工具（只读，不执行修复）。

为指定项目逐条 Prompt 列出 ``contains_brand`` 的"当前库内值"与"按当前启用
别名重算的新值"，以及受影响的 QueryTask 快照统计，供人工审阅决定是否单独
制定 apply / backfill 计划。

重要约束（brief Step 2 / Step 4）：
    - **严格只读**：不执行 UPDATE / INSERT / DELETE，不调用 ``db.commit()``，
      不入队分析、不重建报告。本脚本只生成 dry-run JSON。
    - **当前启用别名**：历史 ``contains_brand`` 修复使用 *当前* ``enabled=True``
      且 ``is_deleted=False`` 的别名重算，因此存在 **别名历史漂移风险** —— 若
      项目曾修改/删除/新增别名，重算的新值反映的是 *现在* 的匹配口径，而非
      历史快照时刻的口径。本工具显式暴露该口径，apply 计划需人工复核。

用法::

    backend/.venv/bin/python backend/scripts/audit_brand_directed_prompt_scope.py \\
        --project-id 1 \\
        --output /absolute/path/brand-scope-audit.json

数据库连接仅来自项目 ``DATABASE_URL``，不在脚本中硬编码地址。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

# 允许以 `python scripts/audit_brand_directed_prompt_scope.py` 直接运行
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import select  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from app.core.database import SessionLocal  # noqa: E402
from app.geo_monitoring.analysis.scopes import (  # noqa: E402
    read_contains_brand_snapshot,
)
from app.geo_monitoring.models import (  # noqa: E402
    Brand,
    BrandAlias,
    Prompt,
    PromptSet,
    QueryTask,
)
from app.geo_monitoring.services.brand_matcher import match_brand_text  # noqa: E402

# 输出 JSON 中每条 Prompt 记录的字段顺序（brief Step 1）
_OUTPUT_FIELDS: tuple[str, ...] = (
    "project_id",
    "prompt_id",
    "prompt_text",
    "old_prompt_contains_brand",
    "new_prompt_contains_brand",
    "matched_terms",
    "affected_run_ids",
    "query_task_count",
    "missing_snapshot_count",
    "changed_snapshot_count",
)


def _load_target_brand(db: Session, *, project_id: int) -> Brand | None:
    """加载项目活动目标品牌（brand_type='target' AND is_deleted=False）。

    与 ``services.prompts._get_target_brand`` / ``repositories.brands
    .find_target_brand_id`` 同口径。不强制 ``status='active'``，沿用既有
    ``find_target_brand_id`` 的最小过滤（与 Prompt 创建路径一致），保证审计
    口径 == 在线服务路径。
    """
    return db.execute(
        select(Brand).where(
            Brand.project_id == project_id,
            Brand.brand_type == "target",
            Brand.is_deleted.is_(False),
        )
    ).scalar_one_or_none()


def _load_enabled_aliases(db: Session, brand_id: int) -> tuple[BrandAlias, ...]:
    """重新加载目标品牌当前 ``enabled=True`` 且 ``is_deleted=False`` 的别名。

    ``match_brand_text`` 信任调用方预过滤，因此此处必须显式过滤两层口径
    （与 ``services.prompts._load_enabled_aliases`` 完全一致）。历史修复使用
    *当前启用* 别名，别名历史漂移风险见模块 docstring。
    """
    return tuple(
        db.execute(
            select(BrandAlias)
            .where(
                BrandAlias.brand_id == brand_id,
                BrandAlias.is_deleted.is_(False),
                BrandAlias.enabled.is_(True),
            )
            .order_by(BrandAlias.id.asc())
        )
        .scalars()
        .all()
    )


def _list_project_prompts(db: Session, *, project_id: int) -> list[Prompt]:
    """通过 PromptSet join 列出项目下未软删的 Prompt（按 prompt_id 升序）。

    Prompt 本身无 ``project_id`` 外键，必须经 ``PromptSet.project_id`` 过滤；
    软删的 PromptSet / Prompt 均排除（审计只覆盖在线可见范围）。
    """
    return list(
        db.execute(
            select(Prompt)
            .join(PromptSet, PromptSet.id == Prompt.prompt_set_id)
            .where(
                PromptSet.project_id == project_id,
                PromptSet.is_deleted.is_(False),
                Prompt.is_deleted.is_(False),
            )
            .order_by(Prompt.id.asc())
        )
        .scalars()
        .all()
    )


def _list_prompt_query_tasks(
    db: Session, prompt_id: int
) -> list[QueryTask]:
    """加载 Prompt 关联的全部 QueryTask（含软删之外的全部历史快照），按 id 升序。

    不排除 failed / cancelled / soft-deleted 之外的任务：历史快照审计需要看到
    所有曾经冻结 ``contains_brand`` 的记录，避免漏统计受影响范围。仅排除
    ``is_deleted=True`` 的任务（与 Prompt 同口径，软删视为不存在）。
    """
    return list(
        db.execute(
            select(QueryTask)
            .where(
                QueryTask.prompt_id == prompt_id,
                QueryTask.is_deleted.is_(False),
            )
            .order_by(QueryTask.id.asc())
        )
        .scalars()
        .all()
    )


def _build_prompt_record(
    *,
    project_id: int,
    prompt: Prompt,
    new_contains_brand: bool,
    matched_terms: list[str],
    tasks: list[QueryTask],
) -> dict[str, Any]:
    """构造单条 Prompt 的审计记录，统计快照缺失/变更计数与受影响 run_ids。

    快照读取口径（brief Step 1）：
        - 用 ``read_contains_brand_snapshot`` 严格读取 ``request_json.contains_brand``，
          该函数对非 dict / 缺字段 / 非严格 bool 一律抛 ``ValueError``；
        - ``ValueError`` -> ``missing_snapshot_count`` += 1（疑似历史脏数据）；
        - 否则与 ``new_contains_brand`` 比较，不同则计入 ``changed_snapshot_count``，
          并把该 task 的 ``run_id`` 收集进 ``affected_run_ids``。
    """
    affected_run_ids: set[int] = set()
    missing_snapshot_count = 0
    changed_snapshot_count = 0

    for task in tasks:
        try:
            snapshot_value = read_contains_brand_snapshot(task.request_json)
        except ValueError:
            # 快照缺失或非严格 bool：按 brief 计入 missing。
            # 注意：此处不把 task.run_id 计入 affected_run_ids —— 快照本身不存在，
            # 无法判断"是否需要变更"；是否 apply 由人工复核决定。
            missing_snapshot_count += 1
            continue

        if snapshot_value != new_contains_brand:
            changed_snapshot_count += 1
            affected_run_ids.add(task.run_id)

    record: dict[str, Any] = {
        "project_id": project_id,
        "prompt_id": prompt.id,
        "prompt_text": prompt.prompt_text,
        "old_prompt_contains_brand": bool(prompt.contains_brand),
        "new_prompt_contains_brand": bool(new_contains_brand),
        "matched_terms": sorted(matched_terms),
        "affected_run_ids": sorted(affected_run_ids),
        "query_task_count": len(tasks),
        "missing_snapshot_count": missing_snapshot_count,
        "changed_snapshot_count": changed_snapshot_count,
    }
    # 保证字段顺序与 brief 一致（dict 在 Py3.7+ 保持插入顺序，JSON 序列化稳定）
    return {field: record[field] for field in _OUTPUT_FIELDS}


def audit_brand_directed_prompt_scope(
    db: Session, *, project_id: int
) -> list[dict[str, Any]]:
    """核心审计函数（DB-agnostic，仅依赖传入 Session）。

    严格只读：本函数不调用 ``db.commit()`` / ``db.add()`` / ``db.delete()``，
    不触发任何写操作；只读取 Prompt / PromptSet / Brand / BrandAlias /
    QueryTask，并对每条 Prompt 输出审计字段。

    Args:
        db: SQLAlchemy Session（由 CLI 或测试构造）。
        project_id: 项目 ID；通过 ``PromptSet.project_id`` join 过滤 Prompt。

    Returns:
        按 ``prompt_id`` 升序排列的审计记录列表；每条记录包含 brief Step 1
        定义的全部 10 个字段。同输入下输出稳定（受影响 run_ids / matched_terms
        均排序），便于审核 diff。
    """
    target = _load_target_brand(db, project_id=project_id)

    # 预加载目标品牌的当前启用别名（一次查询，所有 Prompt 复用）
    if target is not None:
        aliases = _load_enabled_aliases(db, target.id)
        canonical_name = target.brand_name
    else:
        # 项目无活动 target 品牌：与 services.prompts._compute_contains_brand
        # 同语义 —— 无目标品牌即不可命中，新值统一 False、matched_terms 空。
        aliases = ()
        canonical_name = ""

    prompts = _list_project_prompts(db, project_id=project_id)

    records: list[dict[str, Any]] = []
    for prompt in prompts:
        if target is not None:
            match = match_brand_text(
                prompt.prompt_text,
                canonical_name=canonical_name,
                aliases=aliases,
            )
            new_contains_brand = match.matched
            matched_terms = list(match.matched_terms)
        else:
            new_contains_brand = False
            matched_terms = []

        tasks = _list_prompt_query_tasks(db, prompt.id)
        records.append(
            _build_prompt_record(
                project_id=project_id,
                prompt=prompt,
                new_contains_brand=new_contains_brand,
                matched_terms=matched_terms,
                tasks=tasks,
            )
        )

    # 已按 prompt_id 升序（_list_project_prompts 保证），二次排序防御外部修改
    records.sort(key=lambda row: row["prompt_id"])
    return records


def _write_audit_json(output_path: Path, records: list[dict[str, Any]]) -> None:
    """以 UTF-8 / ensure_ascii=False 写出审计 JSON。

    中文 matched_terms / prompt_text 必须原样输出（ensure_ascii=False），
    便于审核人员直接阅读；indent=2 保证可读 diff。
    """
    payload = {
        "project_id": records[0]["project_id"] if records else None,
        "prompt_count": len(records),
        # 需要更新的 Prompt：old != new（人工 apply 候选集）
        "needs_update_count": sum(
            1
            for row in records
            if row["old_prompt_contains_brand"] != row["new_prompt_contains_brand"]
        ),
        "prompts": records,
    }
    output_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            "品牌导向 Prompt 历史范围 dry-run 审计（只读，不执行修复）。"
            " 输出每个 Prompt 的 old/new contains_brand、受影响 run_ids 与快照统计。"
        )
    )
    parser.add_argument(
        "--project-id",
        type=int,
        required=True,
        help="待审计的项目 ID（通过 PromptSet.project_id 过滤）",
    )
    parser.add_argument(
        "--output",
        type=str,
        required=True,
        help="审计 JSON 输出路径，必须为绝对路径",
    )
    args = parser.parse_args()

    output_path = Path(args.output)
    if not output_path.is_absolute():
        parser.error("--output 必须为绝对路径，避免误写到不可控目录")

    # 严格只读：使用 try/finally 关闭 Session，全程不 commit。
    db = SessionLocal()
    try:
        records = audit_brand_directed_prompt_scope(db, project_id=args.project_id)
    finally:
        db.close()

    _write_audit_json(output_path, records)

    needs_update = sum(
        1
        for row in records
        if row["old_prompt_contains_brand"] != row["new_prompt_contains_brand"]
    )
    print(
        f"Audited {len(records)} prompts, {needs_update} need updates; "
        f"wrote {output_path}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
