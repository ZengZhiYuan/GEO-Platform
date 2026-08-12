# 作品引用追踪新作品默认正常

## 变更摘要

- 手工批量添加和文件导入创建的作品直接写入 `link_status=normal`。
- `TrackedWork.link_status` 的 ORM 默认值和数据库 server default 同步改为 `normal`。
- 既有数据库中 `link_status=checking` 且 `last_checked_at IS NULL` 的作品，仅在 API 读路径归一为 `normal/正常`。
- 不回填、不更新任何既有作品状态；已有检查时间的 `checking` 和全部 `unknown` 仍返回“待检查”。

## 接口契约影响

受影响接口：

- `POST /api/geo-monitoring/projects/{project_id}/citation-tracking/works/batch`
- `POST /api/geo-monitoring/projects/{project_id}/citation-tracking/works/import`
- `GET /api/geo-monitoring/projects/{project_id}/citation-tracking/works`
- `GET /api/geo-monitoring/projects/{project_id}/citation-tracking/works/{work_id}`
- `GET /api/geo-monitoring/projects/{project_id}/citation-tracking/works/export`

有效状态规则如下：

```text
stored_link_status=checking AND last_checked_at=null → normal
其他状态 → stored_link_status
```

`link_status=normal` 筛选同时匹配数据库中的 `normal`，以及 `checking AND last_checked_at IS NULL`；`invalid` 筛选保持精确匹配。接口仍保留 `checking|normal|invalid|unknown` 四态枚举。

调用方如需区分“已实际检查正常”和“尚未检查但按产品规则显示正常”，应同时读取 `last_checked_at`；本次未新增字段。

## 原型与前端影响

- 新增作品不再显示“待检查”，直接显示“正常”。
- 历史未检查的 `checking` 作品也显示在“正常”列表中。
- 已有检查时间的 `checking` 与 `unknown` 仍只在“全部”中显示为“待检查”。
- 前端无需自行转换状态或合并筛选结果，应直接使用接口返回的 `link_status` 和 `link_status_label`。
- 已同步更新 `docs/geo-monitor/作品引用追踪前端对接接口文档.md`；监测总 API 文档和原型映射仍由集成分支统一同步。

## 数据库与部署

- 新增 Alembic revision `geo_monitoring_0044`，下接 `geo_monitoring_0043`。
- upgrade 仅将 `geo_tracked_work.link_status` 的 server default 改为 `normal`；downgrade 恢复为 `checking`。
- 迁移不包含 `UPDATE`、历史数据回填或远程数据修改。
- 部署时按既有流程执行迁移；本开发任务不对远程测试库或生产库执行 upgrade。

## 配置与运行影响

- 不新增或修改环境变量。
- 自动链接检查、受控代理安全要求、调度扫描和检查后状态转换保持不变。
- `WORK_TRACKING_LINK_CHECK_ENABLED=false` 时，新作品保持 `normal` 且 `last_checked_at=null`。

## 验证

- 创建响应、列表和详情返回 `normal/正常`，且 `last_checked_at=null`。
- 历史 `checking + last_checked_at=null` 可被 `normal` 列表和导出筛选命中，API 调用后数据库原值仍为 `checking`。
- `checking + last_checked_at非空` 与 `unknown` 不被错误归一。
- ORM 默认值、迁移 head、迁移无回填及 upgrade/downgrade 默认值均有专项测试覆盖。
