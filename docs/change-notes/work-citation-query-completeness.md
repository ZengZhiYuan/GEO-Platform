# 作品引用查询完整性与持续增量衔接

日期：2026-11-17。

## 问题与修复结果

旧逻辑把最近一个 Run 的处理完成时间当作查询终点，并把作品初始化扫描上界作为永久限制。即使新增回答已正常投影、全部对账一致，查询今天仍可能持续返回 `partial`，作品 `is_complete=false`。

修复复用现有 RunState、WorkState 和共享范围解析器：读取时批量核对成功初始化至查询截止点之间的现有 Run，全部完成且有效时，将查询范围和作品有效覆盖合并确认到查询结束点。数据表里保存的扫描起止时间和快照事件数保持原义，不因读取而改写。

## 接口契约变化

影响 `/api/geo-monitoring/projects/{project_id}/citation-tracking` 的概览、作品列表、详情、证据、趋势、导出，以及复用实时查询范围的报告章节。兼容前缀 `/api/v1/geo-monitoring` 同步。

- 不新增公开字段、接口或错误码。
- 范围内现有合格 Run 均为当前完成状态时，`query_scope.status=complete`，`calculated_period=requested_period`；不再仅因最后写入时间早于查询结束点而显示部分可用。
- `calculated_through` 表示这次核对已确认的查询终点；真实处理完成时间仍由原有更新/处理时间字段表达。
- 作品响应 `coverage_through_at` 合并初始化记录和已核对的 Run 增量，`is_complete` 可随正常增量恢复为 true；原数据库扫描上界不变。
- `projected_event_count` 仍为作品成功扫描窗口内的快照数量，不是最新累计引用数。
- 新一代作品未完成、旧成功版本、缺初始化、初始化前的查询、历史缺口、pending/dispatched/running/failed/stale/缺失或版本/来源/时区失配的 Run，继续保留完整性保护。
- 较早 Run 的重新处理时间不能越过后一个未完成 Run 的业务时间；未来区间最多确认到读取时刻。
- 核对期间项目来源代数变化时返回不可用，避免用两代事实拼出“完整”。内部核对证据不进入公开响应。
- 未通过门禁且从未有投影状态的 Run 不构成缺口；有旧状态的完整性降级仍阻断。共享范围已经不可用时，作品不得仅凭旧扫描日期返回 `is_complete=true`。

## 页面及报告影响

已完成正常增量的作品不再持续显示“数据正在补录”。前端仍以顶层 `query_scope` 判断统计范围，保留真正不完整或不可用的提示；无需新增前端字段。两张导出表的列和顺序不变。历史冻结报告不重算、不改写；实时报告章节复用修正后的共享范围。

## 验证

新增 `test_work_citation_projection_completeness.py`，先在旧实现上复现失败，再验证正常增量、六接口一致性、历史缺口、新代作品、旧版本、缺覆盖、未来时段、处理时间越过未完成 Run 和来源变化。

旧 partial 测试补入真实待处理 Run，不再用“处理时间早于请求结束点”制造部分可用。列表增加一次项目级最早初始化起点聚合及来源代数核对；Run 与所需状态列通过一次关联查询读取，避免大批 ID 参数和完整 ORM 对象加载。概览复用同次核对结果，查询次数不随分页作品数增长。

相关命令：

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend/tests/geo_monitoring/test_work_citation_projection_api.py backend/tests/geo_monitoring/test_work_citation_projection_completeness.py --basetemp .pytest-tmp-completeness-api
```

此外运行了作品管理、投影性能契约、状态、维护、回填脚本、Worker 和作品引用/周期报告再生的相关回归。最终集合 **422 passed、3 skipped、0 failed，退出码 0**；3 项跳过为未配置隔离 PostgreSQL 的可选性能契约。新增 17 项回归均通过，目标问题及补充边界均先确认失败再实现修复。静态检查、差异检查和独立只读代码复核通过。

## 迁移、运行与部署

无表结构变化、无 Alembic 迁移、无新配置或开关。README、采集生命周期、Docker 和部署流程无变化。通过既有代码制品流程部署即可；不需要手工修改覆盖字段或反复执行历史 finalize。未在本功能分支直接修改两份监测总文档。
