# 作品新增/导入单行筛选与跳过分类设计

**日期：** 2026-08-13

**状态：** 已确认，已实施

**影响接口：**

- `POST /api/geo-monitoring/projects/{project_id}/citation-tracking/works/batch`
- `POST /api/geo-monitoring/projects/{project_id}/citation-tracking/works/import`

兼容前缀 `/api/v1/geo-monitoring` 行为一致。

**所属模块：** 作品引用追踪

## 1. 背景与问题

当前手工批量添加和文件导入对单行问题采用整批失败：

- 文件内重复链接返回 `42215`，`reason=duplicate_in_file`；
- 批次内重复链接返回 `40944`，`reason=duplicate_in_batch`；
- 项目内已追踪链接返回 `40944`，`reason=duplicate_in_project`；
- 单行缺标题、缺链接、超长、URL 无法规范化也会让整批/整文件失败。

运营导入或批量粘贴时，少量坏行、重复行或已追踪链接会阻断其余合法作品入库。产品要求改为：结构合法时丢掉有问题的行并继续导入，同时在成功响应里给出「一共多少条 / 本次导入多少条 / 跳过分类」供前端弹窗。

## 2. 目标

- 手工批量添加和文件导入共用同一套单行筛选规则。
- 单行无效、批次/文件内重复、项目内已存在时丢掉该行，其余继续写入。
- 筛完 0 条可写入时仍返回成功，不报业务错误。
- 成功响应提供 `total_count`、`created_count`、`skipped_count`、`skipped` 分类和 `summary_text`，供前端直接弹窗。
- 文件结构不合法、请求结构不合法时仍整批失败。
- 真正写入的作品仍走现有原子创建。
- 不新增采集、LLM、Run 追踪任务；不新增表或 migration。

## 3. 失败与跳过分界

### 3.1 仍整批/整文件失败

这些情况表示请求或文件本身不合法，继续返回现有错误码，不写入任何作品：

| 场景 | 处理 |
| --- | --- |
| 缺链接列或标题列 | `42215` 作品导入校验失败 |
| 空文件、非真实 `.xls` / `.xlsx`、超大小、加密、宏、外链、公式、合并单元格、嵌入对象 | `42215` |
| 工作表数量、可见非空表数量、行列上限不合法 | `42215` |
| 导入没有任何非空数据行（例如只有表头） | `42215`，「导入文件没有作品数据」 |
| 手工批量 `items` 不是 1～100 条，或字段类型不是字符串 | FastAPI / Schema `422` |
| 并发写入撞到唯一约束 | 保持现有 `40944`，`duplicate_concurrent` |

导入有效数据行（非空行）超过 `WORK_TRACKING_IMPORT_MAX_ROWS`（默认 1000）仍整文件失败。该上限按筛选前的非空数据行计数，不按最终写入数。

### 3.2 丢掉该行，其余继续

对每个非空数据行 / 每个请求 item，按以下顺序判定；命中即计入对应分类并跳过，不再进入后续判断：

1. **无效 `invalid`**
   - 标题为空（去首尾空白后）；
   - 链接为空（去首尾空白后）；
   - 标题长度超过 255；
   - 链接长度超过 2048；
   - `build_citation_url_match_key(url)` 返回 `None`，或规范化 URL 没有 hostname。
2. **重复 `duplicate`**
   - 规范化后的 `(url_match_version, url_match_hash, normalized_url)` 已在本批次/本文件中出现过（含第一次被判为已存在的 URL）；
   - 标题相同或不同都算重复；
   - 若第一次是可写入行，保留第一次出现的标题和链接原文。
3. **已存在 `already_exists`**
   - 当前项目未删除别名中已有同一规范化 URL；同请求里后面再出现同一 URL 仍算 `duplicate`。

整行空白（导入表中所有单元格去空白后都为空）不计入 `total_count`，也不计入任何跳过分类。

## 4. 成功响应契约

`TrackedWorkBatchResult` 与 `TrackedWorkImportResult` 增加字段。`items` 仍只包含真正新增的作品。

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

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `total_count` | integer | 一共多少条。导入=非空数据行；手工批量=请求 `items` 条数 |
| `created_count` | integer | 本次真正写入的作品数，等于 `items.length` |
| `skipped_count` | integer | `already_exists + duplicate + invalid` |
| `skipped.already_exists` | integer | 项目内已追踪而跳过的行数 |
| `skipped.duplicate` | integer | 本批次/本文件内重复而跳过的行数 |
| `skipped.invalid` | integer | 单行不合法而跳过的行数 |
| `summary_text` | string | 给前端直接展示的弹窗文案 |
| `items` | array | 仅新增作品；`row_no` 为原始请求序号或 Excel 行号 |

导入额外保留：

- `file_name`
- `parsed_row_count`：与 `total_count` 同义，等于筛选前非空数据行数

恒等式：

```text
total_count == created_count + skipped_count
skipped_count == skipped.already_exists + skipped.duplicate + skipped.invalid
```

筛完 0 条时：`code=0`，`created_count=0`，`items=[]`。

不返回被跳过行的逐行明细。前端弹窗以 `summary_text` 为主，需要拆分展示时使用 `skipped`。

### 4.1 `summary_text` 规则

固定前缀：

```text
共 {total_count} 条，本次导入 {created_count} 条
```

若 `skipped_count > 0`，追加全角括号，只列出数量大于 0 的分类，顺序固定为：

1. `已存在 {n}`
2. `重复 {n}`
3. `无效 {n}`

分类之间用中文逗号 `，` 分隔。

示例：

- `共 10 条，本次导入 10 条`
- `共 10 条，本次导入 7 条（已存在 1，重复 1，无效 1）`
- `共 10 条，本次导入 0 条（已存在 5，重复 3，无效 2）`
- `共 3 条，本次导入 0 条（无效 3）`

### 4.2 `row_no`

- 手工批量：保留行的 `row_no` 为请求 `items` 的 1-based 原始下标。
- 文件导入：保留行的 `row_no` 为该行在 Excel 中的真实行号（表头为第 1 行）。

被跳过的行不出现在 `items` 中。

## 5. 服务设计

筛选与写入集中在 `create_works()`，手工批量与文件导入都走这里。

1. 校验项目存在。
2. 以原始行号遍历输入：按第 3.2 节分类，得到保留列表和三类计数。
3. 若保留列表为空：不开启写入事务，直接返回成功汇总。
4. 否则在同一事务内写入保留作品和 `submitted` 别名。
5. 写入成功后 commit；创建异常仍回滚本批**保留行**，避免部分写入。

文件解析 `_validate_table()` 不再因缺标题、缺链接、超长、文件内重复、表头重复或空表头下有数据而失败；这些行原样交给 `create_works()` 分类。表头只在确认缺少标题列或链接列时整文件失败。

手工批量请求 Schema 需允许空字符串标题/链接进入服务层，以便把单行无效从 FastAPI `422` 改为跳过。`items` 数量仍限制 1～100。标题/链接最大长度改由服务层判定为 `invalid`，避免超长字段在 Schema 层打回整批。

项目内已存在查询继续用现有别名哈希集合，一次查出本批候选 URL，避免逐行 N+1。

## 6. 组件边界

- `work_citation_schemas.py`：放宽创建输入；扩展批量/导入成功响应。
- `services/work_citation_tracking.py`：单行筛选、跳过计数、`summary_text`、原子写入保留行。
- `services/work_citation_files.py`：导入解析不再拦截单行无效/重复；向 `create_works` 传递 Excel 行号。
- `api/work_citation_tracking.py`：路径不变，由响应模型公开新字段。
- 数据库模型与 Alembic：无变化。
- `frontend/`：本仓库无独立页面实现；本提交不修改前端对接总文档，契约以 change-note 为准。

## 7. 错误与一致性

- 结构错误继续整批失败，错误码不改。
- 单行问题不再返回 `duplicate_in_file` / `duplicate_in_batch` / `duplicate_in_project` / 单行 `invalid_url`。
- 并发唯一约束冲突仍整批失败。
- 不把被跳过的 URL 写入作品或别名。

## 8. 测试策略

按 Red-Green TDD：

1. 手工批量：同 URL 同标题、同 URL 不同标题，均保留第一次，计入 `duplicate`，其余继续。
2. 手工批量：项目内已追踪链接计入 `already_exists`，其余继续。
3. 手工批量：缺标题、缺链接、超长、非法 URL 计入 `invalid`，其余继续。
4. 手工批量：全部被跳过返回 `code=0`、`created_count=0`、完整 `skipped` 与 `summary_text`。
5. 文件导入覆盖与手工批量相同的三类跳过，且 `row_no` 使用 Excel 行号；`parsed_row_count == total_count`。
6. 缺标题列或链接列、空文件、公式单元格等结构错误仍整文件失败。
7. 现有「项目内重复返回 409」「文件内重复返回 42215」测试改为断言跳过成功。
8. 标准前缀与 `/api/v1/geo-monitoring` 兼容前缀字段一致。

## 9. 文档

- 新增监测侧 change-note。
- 不直接修改前端对接总文档、监测总 API 文档或原型映射。

## 10. 非目标

- 不返回被跳过行的逐条错误列表。
- 不把结构错误改成部分导入。
- 不改变页面列表/详情的时间筛选口径。
- 不修改链接检查 Worker、Run 级追踪或采集链路。
- 不在本仓库实现前端弹窗组件。
- 不把并发唯一冲突改成跳过。

## 11. 验收标准

- 手工批量与文件导入对单行无效/重复/已存在采用跳过而不是整批失败。
- 成功响应能支撑弹窗：「共 N 条，本次导入 M 条」，并带已存在/重复/无效分类。
- 0 条可写入时返回成功，不报错。
- 结构不合法仍整批失败。
- 未写入的 URL 不落库。
- 无数据库结构变化；相关专项测试、文档检查和最终 diff 检查通过。
