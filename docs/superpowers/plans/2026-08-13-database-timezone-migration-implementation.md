# 数据库时间字段统一 UTC 迁移实施文档

**日期：** 2026-08-13  
**状态：** 已完成独立演练，待生产发布；生产变更仍须按第 8 节单独授权  
**前置设计：** [数据库时间字段统一 UTC 迁移设计](../specs/2026-08-13-database-timezone-migration-design.md)  
**实施范围：** `sc_geo` 的 142 个真实时间点字段、后端 ORM/时区工具/API 契约、测试演练和生产发布  
**不在范围：** `sc_cloud`、JSON/JSONB 时间字符串、业务日期规则调整、将生产数据复制到开发机、自动数据库 downgrade

## 1. 目标和完成定义

完成后，所有真实时间点使用 PostgreSQL `timestamptz`，数据库会话、应用写入和 API
统一使用 UTC。本轮新增或调整的周期报告 API 时间值以 `Z` 输出，例如 `2026-08-12T16:00:00Z`；
既有 API 保持原有序列化格式，统一改造须另行进行兼容性评审。新写入不再产生无时区
`datetime` 或 `timestamp without time zone`。

本次不是简单的字段改型：79 个历史无时区字段已由业务负责人确认均代表上海墙上时间，
必须以 `AT TIME ZONE 'Asia/Shanghai'` 转换为相同的绝对时间。63 个已经是 `timestamptz` 的字段不得再次转换。

发布完成的判定：

1. `sc_geo` 中 142 个目标字段均为 `timestamptz`，无残留 `timestamp without time zone`。
2. 历史数据逐值验证为同一绝对时间，且没有八小时偏移。
3. 新连接、应用连接池和 API 的时间语义均为 UTC。
4. 独立演练库的迁移、专项回归、完整后端回归和生产 smoke 均通过并保留证据。

## 2. 不可跳过的门禁

| 门禁 | 通过条件 | 未通过时的动作 |
| --- | --- | --- |
| 结构基线 | 演练库由生产副本恢复，`current_schema()`、142 列清单、索引/约束及 Alembic 版本均一致 | 停止实施；重新恢复演练库或处置结构漂移 |
| 历史语义 | 79 列确认记录完整，且统一标记为 `Asia/Shanghai` | 不写 Alembic 转换表达式，不进入演练 |
| TDD | 无时区 ORM、周期报告 API 的裸时间输入和 UTC 输出的失败测试已先建立 | 不修改生产代码 |
| 数据安全 | 已验证备份/PITR，演练数据校验快照已生成 | 不申请生产窗口 |
| 演练 | 演练迁移、回归、锁表时长和 smoke 全部通过 | 修复后从演练重新开始 |

`geo-platform` 当前虽然也是 `geo_monitoring_0042`，但其 142 列均为无时区
`timestamp`，与生产副本的“63 个 `timestamptz` + 79 个 `timestamp`”不一致；不能代替生产演练库。

## 3. 实施产物

| 产物 | 用途 | 完成责任 |
| --- | --- | --- |
| 历史时间确认记录 | 固化 79 个无时区字段均使用 `Asia/Shanghai` 转换 | 业务负责人确认，开发归档 |
| 时间迁移 Alembic revision | 执行预检、79 列转换、默认值和后检 | 后端开发 |
| ORM/API 代码与测试 | 保证新读写均为 UTC aware 时间 | 后端开发 |
| 演练校验快照与报告 | 证明记录绝对时间不变并记录窗口时长 | 实施负责人 |
| 发布记录 | 备份/PITR、预检、部署、smoke 和监控结果 | 发布负责人 |

清单和校验报告只记录表、列、主键、行数、时区判定和哈希/校验结果；不得包含连接串、密码、Prompt、模型回答或其他业务正文。

## 4. 阶段一：确认生产基线与历史语义

### 4.1 创建隔离演练库

1. 从经批准的生产副本恢复一个新的隔离数据库；禁止在 `sc_geo_prod` 本身执行演练 DDL。
2. 应用连接必须显式将 `search_path` 指向 `sc_geo,sc_cloud`，并在实施记录中打印但不修改下列信息：

   ```sql
   SELECT current_database(), current_schema();
   SHOW search_path;
   SHOW TimeZone;
   ```

3. 统计 `sc_geo` 的时间字段类型；演练开始前预期为 63 个 `timestamptz` 和 79 个无时区 `timestamp`。
4. 检查 `alembic_version` 与本地迁移头；版本相同不代表结构相同，必须同时保留类型清单与 schema 指纹。

### 4.2 建立 79 列语义清单

按前置设计第 4.2 节列出的 79 个字段逐列记录：

| 字段属性 | 要求 |
| --- | --- |
| `schema.table.column` | 使用物理对象名，不能只写 ORM 类名 |
| 原类型和非空行数 | 来自演练库元数据与只读统计 |
| 历史解释时区 | 本次所有 79 列固定为 `Asia/Shanghai` |
| 写入来源 | 代码路径、旧脚本、外部 provider 或人工导入 |
| 证据 | 至少两项独立证据：代码版本、关联带时区记录、任务日志的时间顺序等 |
| `USING` 表达式 | 固定为 `column_name AT TIME ZONE 'Asia/Shanghai'` |
| 确认 | 业务负责人、日期、结论 |

优先完成 `geo_observation.collected_at`、`geo_tracked_work.published_at`、
`geo_tracked_work_url_alias.discovered_at`、统计窗口字段和所有旧脚本可写的审计字段。

本次所有无时区值均代表上海墙上时间：

```sql
USING column_name AT TIME ZONE 'Asia/Shanghai'
```

不得根据列名、数据库当前 `TimeZone` 或单条样本推翻已确认语义；发现反例时停止发布并重新评审。

### 4.3 生成数据校验基线

对每个非空的待转换字段，在演练前以语义清单中的解释时区计算预期绝对时间，按主键排序后生成可重复校验的行级或分块哈希。基线至少包含：

- 演练数据库标识、schema、Alembic 版本和生成时间；
- 表、列、非空行数、`min` / `max` 预期 UTC 时间；
- 主键与预期 UTC 值的确定性哈希；
- `NULL` 行数量。

迁移后使用相同算法，直接比较 `timestamptz` 的 UTC 值；仅比较本地显示字符串不构成有效验收。

## 5. 阶段二：Red-Green 应用改造

### 5.1 Red：先补失败测试

在改实现前，扩展现有 `backend/tests/test_timezone_store.py`、
`backend/tests/test_timezone_orm_writes.py` 及受影响 API/调度测试，至少覆盖：

1. `now_store()` 和 `to_store()` 返回 `tzinfo=timezone.utc` 的 aware `datetime`。
2. SQLAlchemy `DateTime(timezone=True)` 能往返 UTC 时间，不丢失 `tzinfo`。
3. PostgreSQL 连接事件和复用的连接池会话执行 `SET TIME ZONE 'UTC'`。
4. 周期报告 API 接受 `2026-08-12T16:00:00Z` 和 `2026-08-12T16:00:00+00:00`；拒绝裸时间与非 UTC 偏移输入。
5. 周期报告 API 输出为以 `Z` 结尾的 UTC 时间；既有 API 格式不在本次变更范围。
6. 监测、调度、报告和生成相关的时间筛选、窗口和状态流转无八小时偏移。

先运行相关测试并保存失败输出，证明现有无时区/上海时间实现不满足目标。

### 5.2 Green：最小实现

按以下顺序修改，不引入平行时间工具或双写字段：

1. 在 `backend/app/core/timezone.py` 将存储时区改为 UTC；使 `now_store()`、`to_store()` 返回 UTC aware `datetime`，并调整 `from_store()` 的 UTC 归一语义。
2. 在 `backend/app/core/database.py` 将 PostgreSQL 连接事件改为 `SET TIME ZONE 'UTC'`。
3. 在 `backend/app/models/base.py` 将公共审计时间列改为 `DateTime(timezone=True)`。
4. 盘点 `backend/app/geo_monitoring/` 和 `backend/app/geo_generate/` 的所有目标时间列，改为 `DateTime(timezone=True)`；不得遗漏非 BaseModel 派生表。
5. 收紧周期报告的 Pydantic schema 和序列化逻辑，保证 UTC 输入校验与 `Z` 格式输出；不改变既有 API 序列化格式。
6. 修复因 aware/naive 比较产生的业务测试失败；所有时间区间比较必须使用相同时区语义。

每步只做满足测试的最小改动，运行相应专项测试；最后再运行完整后端回归。

## 6. 阶段三：Alembic 迁移实现

### 6.1 Revision 结构

1. 在当前 Alembic 头之后创建一个线性 revision；创建前重新运行 `alembic heads`，以实际头设置 `down_revision`。
2. `upgrade()` 首先验证执行目标是预期 schema，并验证时间类型矩阵仍为“63 个既有 `timestamptz`、79 个待转无时区 `timestamp`”。
3. 预检有任意不匹配即抛出明确错误并退出，不执行后续 DDL。
4. 将已评审的 79 条 `ALTER TABLE ... ALTER COLUMN ... TYPE timestamptz USING ... AT TIME ZONE ...` 以显式、确定性的列清单写入 revision。
5. 已经是 `timestamptz` 的 63 列只参与预检和后检，绝不转换。
6. 将原有 `now()` 默认值统一表达为 `CURRENT_TIMESTAMP`；不为原本无默认值的列新增默认值；保留可空性、索引、约束和列名。
7. 迁移完成后再检查：142 个 `timestamptz`、0 个无时区 `timestamp`。

不要使用“检测到字段类型就转换”的分支来兼容测试库漂移。测试应使用生产副本恢复的演练库，而不是放宽迁移安全条件。

### 6.2 数据库默认时区

Alembic 迁移只负责表结构和数据转换。数据库时区作为发布步骤单独执行：

```sql
ALTER DATABASE <target_database> SET TimeZone TO 'UTC';
```

如应用角色已经设置过数据库级 `TimeZone` 覆盖，则将该覆盖也改为 UTC；没有覆盖时不额外新增：

```sql
ALTER ROLE <application_role> IN DATABASE <target_database>
SET TimeZone TO 'UTC';
```

`TimeZone` 不支持按 `sc_geo` 或 `sc_cloud` 单独设置。schema 选择继续由连接的 `search_path` 管理。上述设置对新会话生效，执行后必须断开应用旧连接并重建连接池。

### 6.3 Downgrade 策略

`downgrade()` 不应自动把 `timestamptz` 改回无时区 `timestamp`。这种回转需再次选择解释时区，存在不可接受的八小时时间偏移风险。发生发布异常时采用停止写入、回滚应用并使用已验证的备份/PITR 恢复。

## 7. 阶段四：演练执行和验收

### 7.1 演练顺序

1. 在隔离演练库上生成迁移前数据校验基线。
2. 运行 Alembic 预检；确认 63/79 类型矩阵与语义清单一致。
3. 记录 `upgrade head --sql` 输出，人工审核全部 DDL 及 `AT TIME ZONE` 参数。
4. 在维护模式下执行 `upgrade head`，记录开始、结束和锁等待时间。
5. 执行 `ALTER DATABASE ... SET TimeZone TO 'UTC'`，断开并重新建立连接。
6. 运行结构、数据、ORM、API 和业务回归校验。
7. 使用演练版应用执行创建、更新、采集、调度、报告和 GEO 生成 smoke。

### 7.2 最低验证命令

所有命令使用仓库指定的虚拟环境；连接串经环境变量或密钥系统提供，不写入命令历史和文档。

```powershell
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini heads
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini current
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini upgrade head --sql
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\test_timezone_store.py backend\tests\test_timezone_orm_writes.py
backend\.venv\Scripts\python.exe -m pytest -q backend\tests
```

数据库专项校验脚本必须额外断言：

- `SHOW TimeZone` 返回 `UTC`；
- 新会话和连接池复用会话均为 UTC；
- 142/0 的最终类型统计正确；
- 79 列校验哈希、非空行数与 `NULL` 数量均匹配迁移前预期；
- 63 个原有 `timestamptz` 字段的绝对时间不变；
- 周期报告 API 时间输出为 `Z`，没有裸时间、`+08:00` 或八小时偏移；既有 API 序列化保持兼容。

源代码变动后的最后验证还须执行 CodeGraph：`codegraph status`、`codegraph sync`、`codegraph status`。如索引同步失败，单独记录，不覆盖已通过的测试结论。

## 8. 阶段五：生产发布

### 8.1 发布前检查单

- [ ] 79 列历史时间确认记录已归档，全部标记为 `Asia/Shanghai`。
- [ ] 演练库结构与当前生产一致，演练完整通过。
- [ ] 演练报告包含数据校验、锁表时长、总窗口时长和完整测试结果。
- [ ] 生产数据库备份或 PITR 恢复点已创建并验证。
- [ ] 当前生产 schema 指纹与演练基线再次比对一致。
- [ ] 已识别并通知所有写入者：API、Worker、Scheduler、运维脚本和直连客户端。
- [ ] 发布版本包含 ORM/API 变更和 Alembic revision，且未经发布的工作树无关改动已隔离。

### 8.2 窗口内操作

1. 启用维护窗口；停止 API、Worker、Scheduler 和任何直连写入，等待在途事务结束。
2. 记录数据库和应用版本，确认备份/PITR 恢复点。
3. 使用生产连接执行只读预检；类型矩阵或 schema 不一致即退出，不做 DDL。
4. 执行 `alembic upgrade head`，持续观察锁等待和失败日志。
5. 设置数据库/必要角色为 UTC，终止旧会话或滚动重启应用以释放旧连接池。
6. 运行结构与数据校验，部署 UTC aware 的应用版本。
7. 执行 smoke：创建/更新审计字段、监测 Run、采集任务、调度触发、报告窗口和 GEO 生成任务。
8. 恢复写入，持续监控 API 错误、datetime 序列化错误、任务时长和调度触发偏移。

### 8.3 中止与回退

出现任一情况立即停止继续发布：语义清单缺项、预检不一致、类型后检不为 142/0、校验哈希不匹配、API 出现裸时间或业务时间偏移。

中止后保持写入关闭，优先回滚应用，并按已验证的备份/PITR 方案恢复数据库。禁止临时执行 `ALTER COLUMN ... TYPE timestamp`、手工加减八小时或自动 Alembic downgrade。

## 9. 文档与收尾

实施完成后：

1. 更新前置设计中的状态和已验证结果；记录实际的迁移 revision、演练时间和生产窗口结果。
2. 按监测侧文档规则新增 `docs/change-notes/` 变更记录，说明数据库、API、配置、部署和测试影响；除集成分支或用户明确要求外，不直接修改监测侧总 API 文档。
3. 保存不含敏感信息的语义清单、校验报告和回归结果，作为后续审计证据。
4. 检查 `git diff --check`、最终 diff、Git 状态和敏感信息；确认仅包含本迁移需要的代码、迁移、测试与文档。

## 10. 2026-08-14 授权演练记录

用户明确授权以生产副本演练库执行本方案；本次未改动生产库或 Nacos。

- 演练前 Alembic 版本为 `geo_monitoring_0042`，`sc_geo` 的类型矩阵为 63 个 `timestamptz` 与 79 个 `timestamp`；迁移前已生成 79 列的主键/UTC epoch 脱敏哈希基线。
- 已审核离线 SQL：79 条转换均为 `USING <column> AT TIME ZONE 'Asia/Shanghai'`，不会转换已有的 63 个 `timestamptz` 字段。
- 已成功执行 `geo_monitoring_0042 -> geo_monitoring_0043`；迁移后 `sc_geo` 为 142 个 `timestamptz`、0 个 `timestamp`。
- 迁移后 79 列哈希与迁移前基线完全一致（`matches_baseline=true`），证明所有上海墙上时间均映射为预期的 UTC 瞬间。
- 已设置数据库级 `TimeZone=UTC`；新建会话的 `SHOW TimeZone` 返回 `UTC`。模式仍由连接 `search_path` 控制，未修改 `sc_cloud`。
- 已通过的本地回归：时区/ORM/配置/迁移基线 146 项，报告 250 项，GEO 生成相关 716 项（10 项条件跳过），监测 adapter/agent 266 项，监测分析/服务 161 项。监测域根目录存在超过单次 120 秒窗口的历史耗时分组，未将超时误记为通过。
- GEO 生成域有 1 项未改动文件中的既有提示词文本断言与当前提示词不一致；该项与时间迁移无关，未在本次范围内修改。

生产发布仍须在维护窗口重新执行备份/PITR、生产预检、应用部署与端到端 smoke；本演练不会替代这些门禁。
