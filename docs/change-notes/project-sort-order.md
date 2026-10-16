# 项目展示序号（sort_order）与排序更新接口

## 变更摘要

- `geo_monitor_project` 新增 `sort_order`，用于首页项目卡片自定义排序。
- `GET /projects/overview` 出参 `items[]` 新增 `sort_order`；列表按
  `sort_order DESC, id DESC` 排序（原为 `id DESC`）。
- 新增 `PUT /projects/orders`，仅用于批量更新项目展示序号，支持 1–100 项、
  同事务整批落库。
- 序号**从 1 开始**、**降序展示**（序号越大越靠前）；新建项目
  （`POST /projects:setup`）序号取「当前可见项目最大值 +1」，因此在降序下仍排在
  最前；空表首个项目为 1。
- `GET /projects` 与 `GET /projects/options` 同步改用同一排序规则，避免同一实体
  在不同接口出现两套顺序；两者的出参字段不变。
- Alembic：`geo_monitoring_0060` 加列并按 `id DESC` 回填；`geo_monitoring_0061`
  把存量数据重编为从 1 开始的连续序号（一次性数据迁移）。

### 落地顺序与迁移前提

`geo_monitoring_0060` 已按「升序展示（`sort_order ASC`）」的语义在设计阶段落地并
在部分库执行过，本次改为「降序展示 + 1 起序号」，因此：

- **0060 保持原样不改写**（已在库上执行，改写 revision 内容不会重跑，只会造成
  文件与库不一致）；语义调整由 `0061` 承接，保证「已执行过 0060 的库」与
  「全新跑 0060 + 0061 的库」最终状态一致。
- `0061` 重编号按**重编号前的展示顺序**取逆序编号，因此升级不改变任何用户已经
  看到的顺序，也保留 `0060` 之后被手动调整过的顺序（不会退化为按 id 重排）。
- `0061` 是**一次性数据迁移**：重编号依赖「当前序号仍是升序语义」这一无法从数据
  自证的前提，重跑会把展示顺序整体反转。`alembic` 版本表保证每库只执行一次，
  禁止手工重跑。`downgrade` 会落回 `0060` 的编号口径（按 `id DESC` 编号
  10/20/30…）使迁移链可逆，但手动顺序不另存副本，无法自动还原。

## 契约变化

- 标准前缀 `/api/geo-monitoring`，兼容前缀 `/api/v1/geo-monitoring` 同时可用。
- 排序规则：`sort_order` 降序；序号相同时按 `id` 倒序稳定兜底。未做任何排序操作
  且迁移后序号连续的库，展示顺序与改动前（`id DESC`）一致——`0061` 把最大值分给
  最新项目，降序即最新在前。
- `sort_order >= 1`：接口层强制，`0` 与负数返回 `422`。降序下置顶只需下发比当前
  最大值更大的值，因此该约束不会拦住任何合法操作。
- 序号允许重复（无唯一约束）：重复时按 `id` 倒序兜底，接口不报错。
- 序号允许空洞（如 3 与 100 并存）：新建项目取最大值 +1 = 101，不复用空洞值，
  与「新建即最新、排最前」语义一致。
- 排序列的 DB 默认值仍为 `0`（`0060` 建列时确定，本次未改），仅作为未显式赋值时
  的兜底，在降序下排在 `1` 之后；业务创建路径始终显式赋值。即「最小序号从 1
  开始」由创建路径（`POST /projects:setup` 取最大值 +1）与接口约束（`>= 1`）共同
  保证，而非列默认值。
- 排序更新接口只写 `sort_order`，不接受项目名称、状态等其他字段；项目其他字段
  仍走 `PUT /projects/{project_id}`，该接口入参未包含 `sort_order`。

### 错误码

| 场景 | HTTP | 业务码 | 说明 |
| --- | --- | --- | --- |
| `items` 为空 / 超过 100 项 / 缺 `sort_order` / `project_id < 1` / `sort_order < 1` | 200 | `422` | 参数校验失败，`data[].loc` 指向 `body.items` |
| 批次内 `project_id` 重复 | 200 | `422` | `data[].loc` 指向 `body.items` |
| 任一项目不存在、已软删除或跨租户 | 200 | `40400` | 整批不落库，`message` 列出缺失 ID |

`40400` 为整批语义：先整体校验可见性再写入，不做部分成功。

### 请求 / 响应示例

```bash
curl -X PUT "http://127.0.0.1:8000/api/geo-monitoring/projects/orders" \
  -H "Content-Type: application/json" \
  -d '{"items":[{"project_id":12,"sort_order":20},{"project_id":8,"sort_order":10}]}'
```

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "updated_count": 2,
    "items": [
      {"project_id": 12, "sort_order": 20},
      {"project_id": 8, "sort_order": 10}
    ]
  }
}
```

`data.items` 按展示顺序（序号降序，同序号按 `project_id` 倒序）返回，与列表接口
一致，前端可直接套用；`items` 与请求项一一对应，不返回未提交的项目。

## 原型影响

- 首页项目卡片新增排序字段与拖拽/置顶入口：保存时把受影响项目的**新序号整批**
  提交到 `PUT /projects/orders`，成功后可直接使用响应 `items` 回填，或重新拉取
  `GET /projects/overview`。
- 前端渲染需按 `sort_order` **降序**排列；序号从 1 起，置顶即下发大于当前最大值
  的序号（或整段重排），不需要 0 或负数。
- 搜索结果与状态筛选仍走原 Query 入参（`project_name`、`status`），排序规则在
  筛选结果内同样生效。
- `sort_order` 是唯一的顺序事实来源，前端无需本地持久化顺序。
- 新建项目默认排在最前，无需前端额外调用排序接口。

## 测试

`backend/tests/geo_monitoring/test_project_sort_order_api.py` 共 22 个用例：

- 出参：概览卡片携带 `sort_order`。
- 排序：降序生效；同序号按 `id` 倒序；未赋值默认 0 时仍按 `id` 倒序稳定输出。
- 排序更新：整批重排并反映到概览；重排后概览立即更新；`items` 按展示顺序返回。
- 隔离与回滚：任一项目不存在、已软删除或跨租户时整批 `40400` 且原序号不变。
- 校验：空数组、超 100 项、`project_id < 1`、缺 `sort_order`、批次内重复 ID 均为
  `422`，并断言 `loc` 落在 `body.items`（防止固定路径被 `/projects/{project_id}`
  抢占后测试假绿）；`sort_order` 为 `0`/`-1`/`-100` 一律 `422` 且不落库；
  `sort_order = 1` 为合法下界。
- 固定路径：`/projects/orders` 已注册于 OpenAPI，不会被当作 `project_id` 解析。
- 新建项目：序号为最大值 +1 且排在首位；存在空洞时取最大值 +1 不复用空洞；
  空表首个项目为 1；连续新建得到 1、2、3 且降序展示为最新在前。
- 一致性：`/projects/options` 与概览使用同一排序。

`backend/tests/test_migrations.py` 针对 `0060` 3 个用例、针对 `0061` 7 个用例
（SQLite 内存库实跑 upgrade/downgrade）：

- `0060`：回填后升序展示等于改动前的 `id DESC`、列为 NOT NULL、默认值 0；列已存在
  时完全跳过回填不覆盖既有排序；downgrade 只删列且保留数据。
- `0061`：重编号为 1 起且降序展示等于重编号前的升序展示；最新项目取得最大序号；
  **手动顺序保留**（构造非 id 顺序验证不退化）；一次性语义固化（重跑会反转展示
  顺序）；downgrade 落回 0060 编号口径；空表与单项目不报错。

`backend/tests/test_migration_baseline.py` 同步迁移清单、单一 head
（`geo_monitoring_0061`），以及 `0060`/`0061` 各自的「承接前序 revision、关键 SQL
形态、离线守卫」断言。

## 生命周期 / README / 配置 / 部署影响

- 无新增配置项、无新 Actor、无调度变更，`.env.example`、Docker 与部署说明无需改动。
- README「主要接口模块 → 项目」行补充 `PUT /projects/orders`。
- 生产升级须联机执行迁移：`0060` 回填与 `0061` 重编号都依赖读取表数据，离线
  `--sql` 模式只输出 DDL / 注释并明确跳过数据改动。升级前按常规流程备份数据库。
- `0060` 的回填仅在新增列时执行一次，列已存在时跳过；`0061` 为一次性数据迁移，
  禁止手工重跑（详见上文「落地顺序与迁移前提」）。
- 应用回滚不默认 downgrade 数据库；`0061` 的 downgrade 会落回 `0060` 编号口径，
  但已调整的手动顺序需恢复发布前备份。
- 排序更新为单事务、纯数据库写入：事务内不调用外部 API、Broker 或 LLM。

## 文档说明

- 本次为功能分支改动，未修改监测侧总文档 `docs/API接口文档.md` 与
  `docs/原型功能_API映射整合精简版.md`；两份总文档由 `test` / 集成阶段依据本
  change-note 同步。
- `docs/geo-monitor/ER图.md` 只标注主外键列，不列业务列，无需更新。
- `scripts/init_geo_monitoring.sql` 当前停在 `geo_monitoring_0055`（0056–0059
  的列也未包含），属阶段性快照，本次不顺带更新。

## 验证

实际执行结果（`backend/.venv` 解释器，2026-09-14）：

| 命令 | 结果 |
| --- | --- |
| `pytest backend/tests/geo_monitoring --basetemp .pytest-tmp` | 2581 passed, 259 skipped, 0 failed |
| `pytest backend/tests/test_migration_baseline.py backend/tests/test_migrations.py` | 133 passed |
| `pytest backend/tests`（全量） | 4703 passed, 277 skipped, 11 failed |
| `ruff check`（全部改动 Python 文件） | `All checks passed!` |
| `alembic heads` | `geo_monitoring_0061 (head)` |
| `alembic upgrade geo_monitoring_0060:geo_monitoring_0061 --sql` | 输出注释说明跳过重编号，仅更新版本号 |
| `git diff --check` | 无输出 |
| CodeGraph `status/sync/status` | 跳过：仓库当前不存在 `.codegraph/` 目录 |

全量 `backend/tests` 的 11 个失败**均为改动前既有失败，非本次引入**。判定方式：
在 HEAD `0454d6db` 上创建 detached worktree（不含本次任何改动）运行同一批测试，
得到完全相同的 11 个用例 ID（`geo_generate/skeleton` 9 个 +
`worker/test_work_citation_projection_actor.py` 2 个，如 `assert 0 == 2` 的 purge
计数断言）；本轮再次全量运行后归一化路径比对，两组列表逐行一致。

Red-Green TDD 证据（本轮语义调整）：

- 先改测试后跑：`test_project_sort_order_api.py` 22 个用例中 9 failed, 13 passed，
  覆盖降序展示、最大值 +1、1 起序号、`>= 1` 校验四类目标行为；实现后 22 passed。
- `0061` 迁移用例先跑：6 failed（迁移文件不存在），实现后 7 passed。
- 幂等性用例在实现后**失败**，暴露原设计的一个错误假设：重编号是对合变换而非幂等
  变换，重跑会反转展示顺序。已据此修正迁移文档中「重复执行结果不变」的错误声明，
  并把「一次性、重跑会反转」固化为显式用例，而非删除该用例掩盖问题。

未验证 / 剩余风险：

- `0060` 与 `0061` 的回填/重编号 SQL 只在 SQLite 3.45 上实跑验证，并以
  `--sql` 渲染 PostgreSQL 离线 DDL；**未在真实 PostgreSQL 上执行联机迁移**
  （无可用迁移测试库，`test_migration_roundtrip.py` 为 PG 门控、本环境跳过）。
  `ROW_NUMBER() OVER` + `UPDATE ... FROM` 属标准 PG 语法。
- `0061` 已在库上执行过的前提来自开发者确认；若某库实际未执行 `0060`，按其
  `down_revision` 链顺序仍会先补 `0060` 再执行 `0061`，最终状态一致。
