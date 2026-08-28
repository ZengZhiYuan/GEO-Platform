"""PostgreSQL migration integration test helpers."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError

BACKEND_DIR = Path(__file__).resolve().parents[1]


def default_migration_test_database_url() -> str:
    explicit = os.environ.get("MIGRATION_TEST_DATABASE_URL", "").strip()
    if explicit:
        return explicit

    user = os.environ.get("POSTGRES_USER", "shipu_geo")
    password = os.environ.get("POSTGRES_PASSWORD", "shipu_geo_password")
    host = os.environ.get("POSTGRES_HOST", "localhost")
    port = os.environ.get("POSTGRES_PORT", "5432")
    database = os.environ.get("MIGRATION_TEST_POSTGRES_DB", "geo_migration_test")
    return f"postgresql+psycopg2://{user}:{password}@{host}:{port}/{database}"


def postgres_admin_url(database_url: str) -> str:
    url = make_url(database_url)
    database_name = url.database
    if not database_name:
        raise ValueError("migration test database URL must include a database name")
    # str(url) 会把密码掩码成 ***（SQLAlchemy 2.0.51），必须以明文渲染，
    # 否则 scram 认证库上 admin 连接恒失败
    return url.set(database="postgres").render_as_string(hide_password=False)


def postgres_server_reachable(admin_url: str) -> bool:
    try:
        engine = create_engine(admin_url, pool_pre_ping=True)
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
        engine.dispose()
        return True
    except OperationalError:
        return False


def recreate_migration_test_database(database_url: str) -> None:
    url = make_url(database_url)
    database_name = url.database
    if not database_name:
        raise ValueError("migration test database URL must include a database name")

    engine = create_engine(
        url.set(database="postgres").render_as_string(hide_password=False),
        isolation_level="AUTOCOMMIT",
    )
    with engine.connect() as connection:
        connection.execute(
            text(
                "SELECT pg_terminate_backend(pid) "
                "FROM pg_stat_activity "
                "WHERE datname = :database_name AND pid <> pg_backend_pid()"
            ),
            {"database_name": database_name},
        )
        connection.execute(text(f'DROP DATABASE IF EXISTS "{database_name}"'))
        connection.execute(text(f'CREATE DATABASE "{database_name}"'))
    engine.dispose()


def run_alembic(database_url: str, *args: str) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["DATABASE_URL"] = database_url
    env["APP_ENV"] = "test"
    env["NACOS_ENABLED"] = "false"
    return subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=BACKEND_DIR,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def _try_current_revision(database_url: str) -> str | None:
    """返回当前 alembic revision；全新库（无 alembic_version 表）返回 None。"""
    result = run_alembic(database_url, "current")
    if result.returncode != 0:
        raise RuntimeError(result.stderr or result.stdout)

    for line in reversed(result.stdout.splitlines()):
        stripped = line.strip()
        if not stripped or stripped.startswith("INFO"):
            continue
        return stripped.split()[0]
    return None


def current_revision(database_url: str) -> str:
    revision = _try_current_revision(database_url)
    if revision is None:
        raise RuntimeError(f"Could not parse alembic current output:\n{database_url}")
    return revision


def dedicated_migration_test_database_url(base_url: str, suffix: str) -> str:
    """派生同服务器独立测试库 URL：供需要链上降级往返的用例使用。

    迁移链存在不可回滚收缩迁移（如 0052）后，共享测试库升级到 head 便无法
    再降级验证中间版本往返；用例按 suffix 创建自己的临时库，互不干扰。
    """
    url = make_url(base_url)
    return url.set(database=f"{url.database}-{suffix}").render_as_string(
        hide_password=False
    )


def upgrade_test_database_to_head(database_url: str, target: str = "head") -> None:
    """把全新迁移测试库升级到 target 版本（默认 head；0043 面向生产 sc_geo，测试库按脚本语义 stamp）。

    ``geo_monitoring_0043`` 的预检只面向生产 ``sc_geo`` 基线（71 timestamptz + 79
    timestamp 矩阵），在 ``public`` schema 的全新测试库会安全中止；且该迁移没有
    自动 downgrade（生产安全：异常时恢复备份/PITR）。按
    ``docs/change-notes/utc-timestamptz-migration.md`` 的测试环境对齐流程：

    1. ``alembic upgrade geo_generate_0007``（建全表；142 个 timestamp 列）；
    2. 运行 ``backend/scripts/migrate_test_timestamptz.py`` 把 142 列
       ``timestamp`` -> ``timestamptz``（预检/后检 + 单事务，失败即回滚）；
    3. ``alembic stamp geo_monitoring_0043`` 跳过 0043 迁移体，只标记版本；
    4. ``alembic upgrade <target>``（默认 head）继续应用后续迁移。

    幂等：库已处于 0043 之后（如已由本函数或仓库运维流程对齐过）时只执行
    ``upgrade <target>``。
    """
    if _try_current_revision(database_url) is None:
        result = run_alembic(database_url, "upgrade", "geo_generate_0007")
        if result.returncode != 0:
            raise RuntimeError(result.stderr or result.stdout)
        result = subprocess.run(
            [
                sys.executable,
                str(BACKEND_DIR / "scripts" / "migrate_test_timestamptz.py"),
                "--database-url",
                database_url,
                "--schema",
                "public",
                "--expected-count",
                "142",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode != 0:
            raise RuntimeError(result.stderr or result.stdout)
        result = run_alembic(database_url, "stamp", "geo_monitoring_0043")
        if result.returncode != 0:
            raise RuntimeError(result.stderr or result.stdout)
    result = run_alembic(database_url, "upgrade", target)
    if result.returncode != 0:
        raise RuntimeError(result.stderr or result.stdout)


def table_exists(database_url: str, table_name: str) -> bool:
    engine = create_engine(database_url, pool_pre_ping=True)
    try:
        with engine.connect() as connection:
            exists = connection.execute(
                text(
                    "SELECT 1 FROM information_schema.tables "
                    "WHERE table_schema = 'public' AND table_name = :table_name"
                ),
                {"table_name": table_name},
            ).scalar()
            return exists is not None
    finally:
        engine.dispose()
