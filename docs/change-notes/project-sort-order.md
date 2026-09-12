# 项目展示序号（sort_order）与排序更新接口

## 变更摘要

- `geo_monitor_project` 新增 `sort_order` INTEGER NOT NULL DEFAULT 0，用于首页
  项目卡片自定义排序。
- `GET /projects/overview` 出参 `items[]` 新增 `sort_order`；列表改为按
  `sort_order ASC, id DESC` 排序（原为 `id DESC`）。
- 新增 `PUT /projects/orders`，仅用于批量更新项目展示序号，支持 1–100 项、
  同事务整批落库。
- 新建项目（`POST /projects:setup`）序号取「当前可见项目最小序号 - 1」置顶；
  空表首个项目取 0，因此业务上允许出现负序号。
- 新增 Alembic migration `geo_monitoring_0060`：加列 + 按 `id DESC` 回填存量
  项目（10、20、30……）。
- `GET /projects` 与 `GET /projects/options` 同步改用同一排序规则，避免同一实体
  在不同接口出现两套顺序；两者的出参字段不变。

## 契约变化

- 标准前缀 `/api/geo-monitoring`，兼容前缀 `/api/v1/geo-monitoring` 同时可用。
- 排序规则：`sort_order` 升序；序号相同时按 `id` 倒序稳定兜底，因此升级后未做
  任何排序操作的存量项目顺序与改动前（`id DESC`）完全一致。
- `sort_order` 无取值域约束：允许负数（置顶序号由「最小值 -1」生成），也允许
  重复。不做唯一约束，不引入 CHECK。
- 排序更新接口只写 `sort_order`，不接受项目名称、状态等其他字段；项目其他字段
  仍走 `PUT /projects/{project_id}`，该接口的入参未包含 `sort_order`。

### 错误码

| 场景 | HTTP | 业务码 | 说明 |
| --- | --- | --- | --- |
| `items` 为空 / 超过 100 项 / 缺 `sort_order` / `project_id < 1` | 200 | `422` | 参数校验失败，`data[].loc` 指向 `body.items` |
| 批次内 `project_id` 重复 | 200 | `422` | `data[].loc` 指向 `body.items` |
| 任一项目不存在、已软删除或跨租户 | 200 | `40400` | 整批不落库，`message` 列出缺失 ID |

`40400` 为整批语义：先整体校验可见性再写入，不做部分成功。

### 请求 / 响应示例

```bash
curl -X PUT "http://127.0.0.1:8000/api/geo-monitoring/projects/orders" \
  -H "Content-Type: application/json" \
  -d '{"items":[{"project_id":12,"sort_order":10},{"project_id":8,"sort_order":20}]}'
```

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "updated_count": 2,
    "items": [
      {"project_id": 12, "sort_order": 10},
      {"project_id": 8, "sort_order": 20}
    ]
  }
}
```

`data.items` 按更新后的序号升序返回，前端可直接套用为最新顺序；`items` 与请求
项一一对应，不返回未提交的项目。

## 原型影响

- 首页项目卡片新增排序字段与拖拽/置顶入口：保存时把受影响项目的**新序号整批**
  提交到 `PUT /projects/orders`，成功后可直接使用响应 `items` 回填，或重新拉取
  `GET /projects/overview`。
- 搜索结果与状态筛选仍走原 Query 入参（`project_name`、`status`），排序规则在
  筛选结果内同样生效。
- `sort_order` 是唯一的顺序事实来源，前端无需本地持久化顺序。
- 新建项目默认排在最前，无需前端额外调用排序接口。

## 测试

`backend/tests/geo_monitoring/test_project_sort_order_api.py` 新增 18 个用例：

- 出参：概览卡片携带 `sort_order`。
- 排序：升序生效；同序号按 `id` 倒序；未赋值默认 0 时仍保持改动前的既有观感。
- 排序更新：整批重排并反映到概览；负序号置顶持久化；`items` 按新序号升序返回。
- 隔离与回滚：任一项目不存在、已软删除或跨租户时整批 `40400` 且原序号不变。
- 校验：空数组、超 100 项、`project_id < 1`、缺 `sort_order`、批次内重复 ID 均为
  `422`，并断言 `loc` 落在 `body.items`（防止固定路径被 `/projects/{project_id}`
  抢占后测试假绿）。
- 固定路径：`/projects/orders` 已注册于 OpenAPI，不会被当作 `project_id` 解析。
- 新建项目：置顶为「最小值 - 1」；空表首个项目为 0。
- 一致性：`/projects/options` 与概览使用同一排序。

`backend/tests/test_migrations.py` 新增 3 个用例（SQLite 内存库实跑 upgrade /
downgrade）：回填后升序展示等于改动前的 `id DESC`、列为 NOT NULL、默认值 0；
列已存在时完全跳过回填不覆盖既有排序；downgrade 只删列且保留数据。

`backend/tests/test_migration_baseline.py` 同步迁移清单、单一 head
（`geo_monitoring_0060`）与「新迁移承接当前 head、回填按 `id DESC`」断言。

## 生命周期 / README / 配置 / 部署影响

- 无新增配置项、无新 Actor、无调度变更，`.env.example`、Docker 与部署说明无需改动。
- README「主要接口模块 → 项目」行补充 `PUT /projects/orders`。
- 生产升级须联机执行迁移：存量项目回填依赖读取表数据，离线 `--sql` 模式只输出
  加列 DDL 并明确跳过回填。升级前按常规流程备份数据库。
- 回填在**新增列时**执行一次；列已存在（迁移重复执行或测试库按新 ORM 建表）时
  直接跳过，不会覆盖用户已调整的排序。
- downgrade 只删除 `sort_order` 列，不保留序号数据；应用回滚不默认 downgrade。
- 排序更新为单事务、纯数据库写入：事务内不调用外部 API、Broker 或 LLM。

## 文档说明

- 本次为功能分支改动，未修改监测侧总文档 `docs/API接口文档.md` 与
  `docs/原型功能_API映射整合精简版.md`；两份总文档由 `test` / 集成阶段依据本
  change-note 同步。
- `docs/geo-monitor/ER图.md` 只标注主外键列，不列业务列，无需更新。
- `scripts/init_geo_monitoring.sql` 当前停在 `geo_monitoring_0055`（0056–0059
  的列也未包含），属阶段性快照，本次不顺带更新。

## 验证

实际执行结果（`backend/.venv` 解释器，2026-09-12）：

| 命令 | 结果 |
| --- | --- |
| `pytest backend/tests/geo_monitoring --basetemp .pytest-tmp` | 2577 passed, 259 skipped, 0 failed |
| `pytest backend/tests/test_migration_baseline.py backend/tests/test_migrations.py` | 125 passed |
| `pytest backend/tests`（全量） | 4691 passed, 277 skipped, 11 failed |
| `ruff check`（全部改动 Python 文件） | `All checks passed!` |
| `alembic heads` | `geo_monitoring_0060 (head)` |
| `alembic upgrade geo_monitoring_0059:head --sql` | 输出加列 DDL，并明确注释跳过回填 |
| `git diff --check` | 无输出 |
| CodeGraph `status/sync/status` | 跳过：仓库当前不存在 `.codegraph/` 目录 |

全量 `backend/tests` 的 11 个失败**均为改动前既有失败，非本次引入**。判定方式：
在 HEAD `0454d6db` 上创建 detached worktree（不含本次任何改动）运行同一批测试，
得到完全相同的 11 个用例 ID（`geo_generate/skeleton` 9 个 + `worker/test_work_citation_projection_actor.py` 2 个，
如 `assert 0 == 2` 的 purge 计数断言），归一化路径分隔符后两组列表逐行一致。

Red-Green TDD 证据：

- 实现前运行新测试文件：13 failed, 4 passed。其中 4 个（空数组、超 100 项、
  `project_id < 1`、默认 `id DESC` 兜底）因路由未注册时固定路径被
  `/projects/{project_id}` 命中而返回 422 假绿。
- 为避免该类假绿，实现后为这 4 个用例补断言 `data[].loc` 必须落在 `body.items`
  （被抢占时会变成 `path.project_id`），并新增固定路径注册用例；补断言后
  18 passed。
- 迁移用例：`test_project_sort_order_upgrade_backfills_newest_project_first`
  断言回填值为 `{20: 10, 11: 20, 3: 30}`，直接证明「最新项目序号最小」。
  该用例首次运行时因测试辅助函数用 `engine.connect()` 未提交、SQLite
  `batch_alter_table` 重建路径被回滚而失败，改为 `engine.begin()` 后通过；
  排查过程确认 DDL 本身正确（`CREATE _alembic_tmp_* → DROP → RENAME`）。
