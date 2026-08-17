# 作品新增与导入单行筛选

## 变更摘要

- `POST /api/geo-monitoring/projects/{project_id}/citation-tracking/works/batch` 与 `POST /api/geo-monitoring/projects/{project_id}/citation-tracking/works/import` 在单行无效、批次/文件内重复、项目内已存在时，不再整批失败，改为跳过该行并继续写入其余作品。
- 导入表头只要完整包含标题列和链接列即可通过；只有确认缺了这两类列之一才整文件失败。额外列、重复的标题/链接列、空表头下的数据都忽略，标题/链接各取第一次出现的列。
- 成功响应新增 `total_count`、`skipped_count`、`skipped` 和 `summary_text`。
- 所有行都被跳过时仍返回 `code=0`、`created_count=0`、`items=[]`，不写库。
- 导入的 `parsed_row_count` 与筛选前非空数据行的 `total_count` 保持一致，新增作品的 `row_no` 保留真实 Excel 行号。
- `duplicate_in_file`、`duplicate_in_batch`、`duplicate_in_project` 不再作为常规新增/导入结果对外返回；并发唯一约束仍返回 `40944`、`reason=duplicate_concurrent`。
- 不修改监测总 API 文档、原型映射与 `docs/geo-monitor/作品引用追踪前端对接接口文档.md`；由 `test` 集成阶段按本 change-note 同步。

兼容前缀 `/api/v1/geo-monitoring` 行为一致。

## 单行处理规则

顺序固定：先无效，再本批次/本文件重复，最后项目内已存在。命中即跳过，不再往下判。

| 分类 | 什么情况 |
| --- | --- |
| `invalid` | 标题或链接去空白后为空、标题超过 255、链接超过 2048、URL 无法规范化 |
| `duplicate` | 规范化后的 URL 已在本批次/本文件作为保留行出现过（标题相同或不同都算） |
| `already_exists` | 当前项目已追踪同一规范化 URL；同请求里后面再出现同一 URL 仍算 `duplicate` |

空白 Excel 行不计入总数，也不计入跳过。

## 导入表头

- 必需两类列：标题、链接。模板为「文章标题 / 文章链接」；兼容「作品标题 / 标题」「作品链接 / 链接 / URL / url」。
- 两类列都在：额外列、重复的标题/链接列、空表头下的数据都忽略；标题/链接各取第一次出现的列。
- 工作表列上限为 20，以覆盖导出汇总（13 列）再导入；超出仍整文件 `42215`。
- 只有缺标题列或缺链接列，才整文件返回 `42215`。

## 成功响应新增字段

```json
{
  "total_count": 10,
  "created_count": 7,
  "skipped_count": 3,
  "skipped": {
    "already_exists": 1,
    "duplicate": 1,
    "invalid": 1
  },
  "summary_text": "共 10 条，本次导入 7 条（已存在 1，重复 1，无效 1）",
  "items": []
}
```

| 字段 | 含义 |
| --- | --- |
| `total_count` | 一共多少条。导入=非空数据行；手工批量=请求 `items` 条数 |
| `created_count` | 本次真正写入数，等于 `items.length` |
| `skipped_count` | `already_exists + duplicate + invalid` |
| `skipped` | 三类跳过数量 |
| `summary_text` | 给前端直接展示的弹窗文案 |

恒等式：`total_count == created_count + skipped_count`。  
导入额外保留 `file_name`；`parsed_row_count` 恒等于 `total_count`。  
`items[].row_no`：手工批量为请求 1-based 下标；导入为真实 Excel 行号。

`summary_text` 前缀固定为 `共 {total_count} 条，本次导入 {created_count} 条`。若有跳过，追加全角括号，只列出数量大于 0 的分类，顺序为已存在、重复、无效。

## 仍整批 / 整文件失败

| 场景 | 结果 |
| --- | --- |
| 缺标题列或链接列、空文件、公式、宏、外链、文件损坏、安全限制超标 | `42215` |
| 手工 `items` 不是 1～100 条，或 `title` / `url` 缺字段、类型不是字符串 | FastAPI / Schema `422` |
| 空字符串标题/链接 | 计入 `invalid`，不整批失败 |
| 并发撞到唯一约束 | `40944`，`reason=duplicate_concurrent` |

## 影响范围

- 前端结果弹窗可直接展示 `summary_text`；需要拆分时读取 `skipped.already_exists`、`skipped.duplicate`、`skipped.invalid`。
- `code=0` 一律按成功处理；`created_count=0` 不是错误，不应显示错误 toast。
- 结构错误才展示 `data.errors[0].message`。
- 不涉及数据库结构、migration、配置、采集/LLM/Run 追踪任务和前端页面代码。
- 本提交不修改前端对接总文档；弹窗字段与跳过规则以本文为准。

## 验证方式

- `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_work_citation_tracking_api.py`
- `git diff --check`
