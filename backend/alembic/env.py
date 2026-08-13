"""AI 应用监测 Alembic 运行环境。"""

from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool

from app.core.config import settings

import app.geo_monitoring.models  # noqa: F401
import app.geo_generate.materials.models  # noqa: F401
import app.geo_generate.knowledge.models  # noqa: F401
import app.geo_generate.tasks.models  # noqa: F401
import app.geo_generate.competitors.models  # noqa: F401
import app.geo_generate.assets.models  # noqa: F401
import app.geo_generate.optimization.models  # noqa: F401
import app.geo_generate.articles.models  # noqa: F401
import app.geo_generate.skeleton.models  # noqa: F401
import app.geo_monitoring.observation_models  # noqa: F401
import app.models.id_segment  # noqa: F401
import app.models.llm_call_log  # noqa: F401
from app.models import Base

# Alembic 配置对象
config = context.config

# 用应用配置中的 DATABASE_URL 覆盖 alembic.ini 中的占位
config.set_main_option(
    "sqlalchemy.url",
    settings.DATABASE_URL.replace("%", "%%"),
)

# 日志配置
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def run_migrations_offline() -> None:
    """离线模式：仅根据 URL 生成 SQL，不实际连接数据库。"""
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
        compare_server_default=True,
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """在线模式：连接数据库并执行迁移。"""
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            compare_type=True,
            compare_server_default=True,
        )

        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
