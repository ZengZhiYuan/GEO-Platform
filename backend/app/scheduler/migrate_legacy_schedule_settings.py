"""幂等平台调度迁移 CLI（Task 12，设计 §16.4）。

将十个稳定平台 code 初始化/迁移到统一调度表，并提供 legacy rollback：

- ``--mode create-missing``（默认）：只插入缺失的平台行（回退已确认的静态
  默认值；平台行时间只由已落库值控制）；
- ``--mode migrate-legacy``：0054（Task 16）后不可用——旧触发 Settings 键
  已删除，CLI 返回非零并输出“Release A 已完成”错误；
- ``--mode legacy-rollback``：全部平台行置为 enabled=false、清空
  next_run_at，不删除调度与执行历史；旧 Scheduler 只能在该模式执行并验收
  后恢复。

所有写入先经生产 TaskRegistry、Trigger 与敏感 payload 校验；不写任何密钥；
输出脱敏的迁移前后 JSON 摘要；重复执行结果一致；软删同 code 冲突时返回码
非零（不自动复活历史行）。

SQLite 冒烟前置（Task 12 规格/质量 Minor-1 固化）：本 CLI 在 SQLite（本地
``DATABASE_URL=sqlite...`` 冒烟）上执行插入依赖 ``tests/conftest`` 注册的
BigInteger→INTEGER 编译钩子（``@compiles(BigInteger, "sqlite")``，仅 pytest
会话内生效）；绕过测试会话直接冒烟会因自增主键/号段表建表失败。生产部署为
PostgreSQL，不受影响；运维侧 SQLite 冒烟建议走 PG 测试实例，或先注册等价
编译钩子。

用法：
    backend/.venv/Scripts/python.exe -m app.scheduler.migrate_legacy_schedule_settings \\
        --mode migrate-legacy
"""

from __future__ import annotations

import json
import sys
from argparse import ArgumentParser
from collections.abc import Sequence

from app.core.config import get_settings
from app.core.database import SessionLocal
from app.core.id_generator_runtime import initialize_id_generator, shutdown_id_generator
from app.core.timezone import now_utc
from app.scheduler.platform_schedules import (
    LegacyMigrationUnavailable,
    MIGRATION_MODES,
    migrate_platform_schedules,
)


def build_parser() -> ArgumentParser:
    parser = ArgumentParser(
        prog="migrate_legacy_schedule_settings",
        description="幂等初始化/迁移十个平台调度到统一调度表",
    )
    parser.add_argument(
        "--mode",
        choices=MIGRATION_MODES,
        default="create-missing",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    initialize_id_generator(SessionLocal)
    try:
        with SessionLocal() as db:
            summary = migrate_platform_schedules(
                db, get_settings(), mode=args.mode, now=now_utc()
            )
            db.commit()
        print(json.dumps(summary.safe_dict(), ensure_ascii=False, sort_keys=True))
        return 1 if summary.conflicts else 0
    except LegacyMigrationUnavailable as exc:
        # 0054 后 migrate-legacy 不可用：明确“Release A 已完成”非零错误
        print(f"migrate-legacy 不可用：{exc}", file=sys.stderr)
        return 2
    finally:
        shutdown_id_generator()


if __name__ == "__main__":
    raise SystemExit(main())
