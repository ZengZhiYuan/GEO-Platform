# AI 对话记录 CSV / Excel 导出格式化

## 变更接口

- `GET /api/geo-monitoring/projects/{project_id}/conversation-questions/export`

## 请求

筛选参数与 `GET .../conversation-questions` 一致（不含分页）。

新增 Query：

| 参数 | 类型 | 默认 | 说明 |
| --- | --- | --- | --- |
| `format` | string | `csv` | `csv` 或 `xlsx` |

## 响应变化

### 列内容（csv / xlsx 共用）

| 变更 | 说明 |
| --- | --- |
| 移除 | `问题ID`、`运行ID` |
| 保留 | `问题文本`、`问题类型`、`对话时间`、`有效答案数`、`提及次数`、`平均排名` |
| 新增 | `品牌提及总次数`；`正向/中性/负向提及答案数` |
| 格式化 | `问题类型` 转为中文标签 |
| 格式化 | `对话时间` 转为 `YYYY-MM-DD HH:MM:SS`（如 `2026-07-01 17:16:02`） |
| 格式化 | 比率列转为 `×100`、保留 1 位小数的百分比（如 `16.7%`） |

### `format=xlsx`

- `Content-Type: application/vnd.openxmlformats-officedocument.spreadsheetml.sheet`
- 文件名：`conversation-questions-{project_id}.xlsx`
- 样式：灰色表头、细边框、文本左对齐/数值右对齐、冻结首行、自动筛选

### `format=csv`（默认，兼容旧行为）

- 仍为 UTF-8 BOM CSV；CSV 无法携带表格样式

列表接口 `GET .../conversation-questions` 仍返回原始字段，不受影响。

## 测试

- `backend/tests/geo_monitoring/test_answer_export_api.py`
- `backend/tests/geo_monitoring/test_metadata_api.py`（`resolve_prompt_type_label`）

## 依赖

- `backend/requirements.txt` 新增 `openpyxl>=3.1,<4`

## 文档集成

待合入 `test` / `main` 时同步 `docs/API接口文档.md` 16.4 节与原型映射导出说明（含「对话时间」`YYYY-MM-DD HH:MM:SS`）。
