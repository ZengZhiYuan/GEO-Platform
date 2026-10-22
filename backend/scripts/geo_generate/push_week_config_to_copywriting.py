"""骨架周配置推送中台联调脚本（完整流程人工验证）。

读取 ``.env`` 中的 ``DATABASE_URL`` 与 ``GEO_GENERATE_COPYWRITING_*`` 配置，
按生产同一代码路径执行：选 run → 组装 payload → 加密登录 → PUT 周配置 →
落推送记录（``geo_skeleton_week_config_push``）。

PUT 路径参数 ``projectId`` 取所选 run 的本平台监测项目 ID（``run.project_id``），
与生产推送完全一致；不再有中台项目 ID 配置项。

用法（仓库根目录）::

    # 只组装并打印 payload，不发请求、不落库
    backend/.venv/bin/python backend/scripts/geo_generate/push_week_config_to_copywriting.py --dry-run

    # 用指定 run 走完整流程（登录 + 推送 + 落记录）
    backend/.venv/bin/python backend/scripts/geo_generate/push_week_config_to_copywriting.py --run-id 38

    # 不指定 run 时取最新终态 run（succeeded / partial_success）；
    # 可用 --project-id 限定本平台监测项目
    backend/.venv/bin/python backend/scripts/geo_generate/push_week_config_to_copywriting.py --project-id 200

    # 联调重测：跳过「同 run 已成功推送」幂等检查再推一次（联调专用旁路，仍落记录）
    backend/.venv/bin/python backend/scripts/geo_generate/push_week_config_to_copywriting.py --run-id 38 --force

前置条件：

- ``.env`` 配齐 ``GEO_GENERATE_COPYWRITING_BASE_URL / CLIENT_ID / USERNAME /
  PASSWORD / RSA_PUBLIC_KEY``（联调环境值，由中台方提供）与 ``DATABASE_URL``。
- 安全约定：脚本不打印密码、token、encrypt-key；输出只含推送结果与 payload。
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from datetime import datetime
from pathlib import Path

_BACKEND_ROOT = Path(__file__).resolve().parents[2]
if str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))

os.environ.setdefault("APP_TIMEZONE", "UTC")
os.environ.setdefault(
    "GEO_GENERATE_AGENT_TRACE_DIR",
    str(Path.home() / ".cache" / "geo-generate-agent-trace"),
)

from sqlalchemy import select  # noqa: E402

from app.core.config import get_settings  # noqa: E402
from app.core.database import SessionLocal  # noqa: E402
from app.core.logging import redact_sensitive_text  # noqa: E402
from app.core.timezone import to_store  # noqa: E402
from app.geo_generate.models import SkeletonAnalysisRun, SkeletonWeekConfigPush  # noqa: E402
from app.geo_generate.services.skeleton.copywriting_client import (  # noqa: E402
    CopywritingPushError,
    build_copywriting_client_from_settings,
)
from app.geo_generate.services.skeleton.week_push import (  # noqa: E402
    build_week_config_payload,
    has_successful_push,
    push_week_config_for_run,
)

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("push_week_config_script")

_TERMINAL_STATUSES = ("succeeded", "partial_success")


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="骨架周配置推送中台联调（读 .env，按生产路径执行）",
    )
    target = parser.add_mutually_exclusive_group()
    target.add_argument("--run-id", type=int, help="指定骨架 run id")
    target.add_argument(
        "--project-id", type=int, help="监测项目 id（取其最新终态 run；默认项目 1）"
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="只组装并打印 payload，不发请求、不落库",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="跳过「同 run 已成功推送」幂等检查重推一次（联调专用，仍落记录）",
    )
    return parser


def _pick_run(db, *, run_id: int | None, project_id: int | None):
    if run_id is not None:
        run = db.get(SkeletonAnalysisRun, run_id)
        if run is None:
            raise SystemExit(f"[错误] run 不存在：run_id={run_id}")
        if run.status not in _TERMINAL_STATUSES:
            raise SystemExit(
                f"[错误] run_id={run_id} 状态为 {run.status!r}，"
                f"只有 {'/'.join(_TERMINAL_STATUSES)} 会推送"
            )
        return run
    stmt = select(SkeletonAnalysisRun).where(
        SkeletonAnalysisRun.status.in_(_TERMINAL_STATUSES)
    )
    if project_id is not None:
        stmt = stmt.where(SkeletonAnalysisRun.project_id == project_id)
    run = db.execute(
        stmt.order_by(SkeletonAnalysisRun.id.desc()).limit(1)
    ).scalar_one_or_none()
    if run is None:
        scope = f"项目 {project_id} " if project_id is not None else ""
        raise SystemExit(
            f"[错误] {scope}没有终态为 {'/'.join(_TERMINAL_STATUSES)} 的骨架 run"
        )
    return run


def _print_config_status(run: SkeletonAnalysisRun) -> None:
    s = get_settings()
    items = [
        ("BASE_URL", s.GEO_GENERATE_COPYWRITING_BASE_URL),
        ("CLIENT_ID", s.GEO_GENERATE_COPYWRITING_CLIENT_ID),
        ("USERNAME", s.GEO_GENERATE_COPYWRITING_USERNAME),
        ("PASSWORD", s.GEO_GENERATE_COPYWRITING_PASSWORD.get_secret_value()),
        ("RSA_PUBLIC_KEY", s.GEO_GENERATE_COPYWRITING_RSA_PUBLIC_KEY),
    ]
    print("中台配置状态（不显示敏感值）：")
    for name, value in items:
        state = "已配置" if (value or "").strip() else "未配置"
        print(f"  {name}: {state}")
    print(f"  TENANT_ID: {s.GEO_GENERATE_COPYWRITING_TENANT_ID}")
    print(f"  TIMEOUT_SECONDS: {s.GEO_GENERATE_COPYWRITING_TIMEOUT_SECONDS}")
    # projectId 取 run 的本平台监测项目 ID，不再有配置项
    print(f"  PROJECT_ID(取 run.project_id): {int(run.project_id)}")
    if build_copywriting_client_from_settings() is None:
        raise SystemExit("[错误] 前 5 项配置未配齐，无法推送；请先补齐 .env 后重试")


def _write_record_force(
    db,
    *,
    run: SkeletonAnalysisRun,
    payload: dict,
    project_id: int,
    result: tuple[int, dict] | None,
    exc: Exception | None,
) -> SkeletonWeekConfigPush:
    """--force 联调旁路：跳过幂等直接推并落一行记录（与生产记录字段一致）。"""
    week_start = to_store(datetime.now().astimezone()).date()
    record = SkeletonWeekConfigPush(
        run_id=run.id,
        tenant_id=run.tenant_id,
        week_start=week_start,
        project_id=project_id,
        status="failed",
        request_payload=payload,
    )
    if result is not None:
        http_status, body = result
        record.status = "succeeded"
        record.http_status = http_status
        code = body.get("code")
        record.business_code = code if isinstance(code, int) else None
        record.response_summary = redact_sensitive_text(
            str(body.get("msg") or body.get("message") or "")
        )
    elif exc is not None:
        record.http_status = getattr(exc, "http_status", None)
        record.business_code = getattr(exc, "business_code", None)
        upstream = getattr(exc, "upstream_message", None)
        if upstream:
            record.response_summary = redact_sensitive_text(upstream)
        # 完整响应原文随异常带出，联调时不需要再翻中台日志
        error_text = redact_sensitive_text(str(exc))
        response_body = getattr(exc, "response_body", None)
        if response_body:
            error_text = f"{error_text}\nupstream_response={response_body}"
        record.error_message = error_text
    db.add(record)
    db.commit()
    db.refresh(record)
    return record


def _print_record(record: SkeletonWeekConfigPush) -> None:
    print("推送记录（geo_skeleton_week_config_push）：")
    print(f"  id={record.id} status={record.status} http={record.http_status} "
          f"business_code={record.business_code}")
    if record.response_summary:
        print(f"  response_summary={record.response_summary}")
    if record.error_message:
        print(f"  error_message={record.error_message}")
    print(f"  payload 已存于 request_payload（{len(json.dumps(record.request_payload))} 字符）")


def main() -> int:
    args = _build_parser().parse_args()

    db = SessionLocal()
    try:
        run = _pick_run(db, run_id=args.run_id, project_id=args.project_id)

        if args.dry_run:
            print("== DRY RUN：只组装 payload，不发请求、不落库 ==")
        else:
            _print_config_status(run)

        print(f"选中 run_id={run.id} project_id={run.project_id} status={run.status}")

        payload = build_week_config_payload(
            db, run_id=run.id, now=to_store(datetime.now().astimezone())
        )
        if payload is None:
            print("[结果] 无可推数据（该 run 没有 status=succeeded 且 schema_version=4/5/6/7 "
                  "的 guide），生产链路同样会跳过。")
            return 0
        print("== 组装 payload ==")
        print(json.dumps(payload, ensure_ascii=False, indent=2))

        if args.dry_run:
            print("== DRY RUN 结束：未登录、未推送、未落库 ==")
            return 0

        client = build_copywriting_client_from_settings()
        if client is None:
            raise SystemExit("[错误] 中台配置未配齐（见上方状态清单）")

        if not args.force and has_successful_push(db, run_id=run.id):
            print(f"[跳过] run_id={run.id} 已有成功推送记录（幂等）。"
                  f"重测请加 --force（联调旁路）或改用其他 run。")
            return 0

        # 中台 projectId 统一取 run 的本平台监测项目 ID（生产路径同口径）
        project_id = int(run.project_id)
        if args.force:
            print("== --force 联调旁路：跳过幂等检查，直接登录推送并落记录 ==")
            try:
                result = client.put_week_config(project_id=project_id, payload=payload)
            except CopywritingPushError as exc:
                record = _write_record_force(
                    db, run=run, payload=payload, project_id=project_id,
                    result=None, exc=exc,
                )
                _print_record(record)
                print(f"[失败] 推送失败：{exc}")
                return 1
            record = _write_record_force(
                db, run=run, payload=payload, project_id=project_id,
                result=result, exc=None,
            )
            _print_record(record)
            ok = record.business_code == 200
            print(f"[结果] 推送{'成功' if ok else '失败'}（business_code={record.business_code}）")
            return 0 if ok else 1

        # 生产同一路径：幂等检查 + 推送 + 落记录 + 全异常自吞
        print("== 走生产路径 push_week_config_for_run ==")
        push_week_config_for_run(db, run_id=run.id, now=to_store(datetime.now().astimezone()))
        record = db.execute(
            select(SkeletonWeekConfigPush)
            .where(SkeletonWeekConfigPush.run_id == run.id)
            .order_by(SkeletonWeekConfigPush.id.desc())
            .limit(1)
        ).scalar_one_or_none()
        if record is None:
            print("[结果] 未产生推送记录：可能被幂等跳过、配置为空或无可推数据（见上方日志）。")
            return 0
        _print_record(record)
        return 0 if record.status == "succeeded" else 1
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
