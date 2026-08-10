# 本地 PostgreSQL 与测试隔离设计

## 背景与目标

当前根目录 `.env` 的 `DATABASE_URL` 指向远程 PostgreSQL，而普通 pytest 通过
`backend/tests/conftest.py` 强制使用内存 SQLite。部分迁移、数据库约束和并发测试则要求
可达的 PostgreSQL，并会删除、重建目标测试数据库。

本次目标是让开发运行、数据库迁移和需要 PostgreSQL 的测试全部使用本机数据库，避免后续
测试访问远程环境，同时保留现有快速、隔离的 SQLite 单元测试。

## 方案选择

采用独立的本地 Docker Compose 配置启动 PostgreSQL，不把数据库服务加入生产用途的
`docker-compose.yml`。相比直接修改生产编排或要求开发者原生安装 PostgreSQL，该方案可以：

- 明确隔离本地与部署环境；
- 固定 PostgreSQL 版本和初始化行为；
- 用命名卷持久化开发数据；
- 复用仓库现有 `MIGRATION_TEST_DATABASE_URL` 测试约定。

## 数据库与连接

本地 PostgreSQL 容器提供两个数据库：

- `geo_platform`：本地开发库，保存开发数据并执行 Alembic `upgrade head`；
- `geo_migration_test`：PostgreSQL 集成测试专用库，允许测试终止连接、删除并重建数据库。

本地示例账号使用非生产开发凭据 `shipu_geo` / `shipu_geo_password`，仅监听宿主机
`127.0.0.1`。端口默认 `5432`，允许通过本地环境变量覆盖。根目录 `.env` 中的
`DATABASE_URL` 改为本地 `geo_platform`；`MIGRATION_TEST_DATABASE_URL` 明确指向本地
`geo_migration_test`。任何真实账号、远程地址或生产凭据都不会写入新增文件。

## 文件与职责

- `docker-compose.local.yml`：只编排本地 PostgreSQL，包含健康检查、端口绑定、初始化脚本
  和独立命名卷；不改变生产 Compose 的默认服务集合。
- `docker/postgres/init-local-databases.sql`：首次初始化数据卷时创建
  `geo_migration_test`；主开发库由 PostgreSQL 镜像的 `POSTGRES_DB` 创建。
- `.env.example`：补充本地数据库和迁移测试数据库的安全示例，不包含真实凭据。
- `.env`：仅在当前机器上改为本地连接；该文件不纳入 Git。
- `README.md`：记录本地数据库启动、迁移、测试、停止和故障排查命令，并警告集成测试会
  重建测试库。
- PostgreSQL 集成测试提示：若现有命令仍指向生产 Compose，则同步为独立本地 Compose
  的启动方式。

## 运行与数据流

1. 使用本地 Compose 启动 `postgres` 服务。
2. PostgreSQL 首次初始化命名卷，创建开发库和集成测试库。
3. 使用 `backend/.venv` 中的 Alembic 对 `geo_platform` 执行 `upgrade head`。
4. 本地运行 API 时，应用从 `.env` 连接 `geo_platform`。
5. 普通 pytest 继续由 `conftest.py` 覆盖为内存 SQLite，不依赖容器。
6. 带 `integration` 标记且需要 PostgreSQL 的测试连接 `geo_migration_test`，测试可以安全地
   删除并重建该库，不影响开发数据。

## 安全与失败处理

- PostgreSQL 只绑定 `127.0.0.1`，不暴露到局域网。
- 不修改、不探测远程数据库内容，也不将远程凭据输出或写入文档。
- 不执行 `docker compose down -v` 或其他删除命名卷的操作；停止容器不会删除开发数据。
- 若 `5432` 被占用，先调整本地端口及两个连接 URL，再启动容器。
- 若 Docker Engine 未运行，启动操作应明确失败，不回退到远程数据库。
- 初始化脚本只在空数据卷首次运行；已有卷不会被隐式清空或覆盖。

## 验证与完成标准

实施后按以下顺序验证：

1. `docker compose -f docker-compose.local.yml config --quiet` 通过；
2. PostgreSQL 容器健康，且两个数据库均存在；
3. 使用本地 `DATABASE_URL` 执行 Alembic `heads` 和 `upgrade head` 成功；
4. 查询本地开发库的 Alembic revision 与仓库 head 一致；
5. 运行与本次配置相关的普通 pytest，确认仍使用 SQLite 且通过；
6. 使用本地 `MIGRATION_TEST_DATABASE_URL` 运行 PostgreSQL 集成测试，确认不会访问开发库；
7. 检查最终 diff、敏感信息、文档命令和工作树范围，不覆盖当前未提交改动。

本次不启动 Redis、Nacos、API 或真实采集，不执行可能产生费用的外部平台测试。
