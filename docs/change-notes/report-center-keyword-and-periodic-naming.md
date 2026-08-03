# 报告中心名称筛选与周期报告命名

## 背景

报告中心需要按报告名称模糊搜索；周期报告 `file_name` 改为可读中文标题，便于列表展示与检索。

## 接口变化

### `GET /api/geo-monitoring/projects/{project_id}/reports`

新增查询参数：

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `keyword` | string | 否 | 按 `file_name`（报告名称）模糊匹配，大小写不敏感；空白忽略 |

其余分页与筛选参数不变。

## 周期报告命名规则

新建周期报告写入 `GeoReport.file_name`（不再使用 `report-{type}-{yyyymmdd}-{yyyymmdd}.pdf`）：

| 类型 | 格式 | 示例 |
| --- | --- | --- |
| `weekly` | `{品牌} {ISO年} 年第 {ISO周} 周综合监测分析报告` | 宋城千古情 2026 年第 29 周综合监测分析报告 |
| `monthly` | `{品牌} {年} 年 {月} 月综合监测分析报告` | 宋城千古情 2026 年 6 月综合监测分析报告 |
| `quarterly` | `{品牌} {年} 年{第n}季度综合监测分析报告` | 宋城千古情 2026 年第二季度综合监测分析报告 |
| `yearly` | `{品牌} {年} 年全年综合监测分析报告` | 宋城千古情 2026 年全年综合监测分析报告 |

- 品牌取项目 active 目标品牌名；若无则回退项目名，再回退「未命名品牌」。
- 周序号使用 ISO 周（`period_start.isocalendar()`）。
- 不追加 `.pdf` 后缀；`format` 仍为 `pdf`。
- `file_name` 总长不超过数据库字段 `String(255)`：优先保留完整周期后缀，必要时截断品牌名前缀。
- 仅影响新建周期报告；已存在记录复用时不改名。

## `keyword` 匹配语义

- 按 `file_name` 字面子串模糊匹配（大小写不敏感）。
- 用户输入中的 `%`、`_`、`\` 按字面量处理，不会被当作 SQL LIKE 通配符。

## 测试

- `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\reports\test_periodic_batch_actor.py`
- `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\reports\test_report_center_api.py`

## 部署影响

- 无数据库迁移。
- 无新增环境变量。

## 总文档说明

当前分支为 `dev-feat/zzy-add_report_center`（非 `test` / 文档集成分支），按仓库规范**未直接修改** `docs/API接口文档.md` 与 `docs/原型功能_API映射整合精简版.md`；由集成阶段依据本 change-note 同步。
