# 作品引用追踪：批量导入行级错误行号优先提示 — 设计

日期：2026-08-19
状态：已确认（用户批准方案 A）

## 背景与问题

作品批量导入（XLS/XLSX）出错时，行级错误的 `data.errors[]` 虽然已带结构化 `row_no` 字段，但 `message` 文本本身不含行号（例如 `{"row_no": 2, "message": "作品链接无效"}`）。前端对接文档明确要求调用方「优先展示 `data.errors[]` 中的 `message`」，因此用户实际只看到「作品链接无效」这类消息，无法定位出错行，报错不明显。

另有少数行相关错误缺失 `row_no`：`_validate_table` 中「导入数据不能超过 N 行」未带触发行号。

## 目标

1. 所有行级错误的消息文本以 `第 {row_no} 行：` 前缀开头，后接具体错误信息（如「第 2 行：文章链接不能为空」）。
2. 补齐「导入数据不能超过 N 行」的触发行号。
3. 文件级错误（不针对具体数据行）保持独立清晰消息，不编造行号。

## 范围

### 改动点

**`backend/app/geo_monitoring/services/work_citation_files.py`**

- `_import_error(message, *, reason, row_no=None, field="file")`：`row_no` 非 None 时，`message` 自动加 `第 {row_no} 行：` 前缀；无 `row_no` 的调用（文件级错误）消息不变。
- `_validate_table` 中 `workbook_limit_exceeded`（「导入数据不能超过 N 行」）补传 `row_no=row_no`（当前触发行号已可得但未传入）。

**`backend/app/geo_monitoring/services/work_citation_tracking.py`**

- `_import_validation_error(row_no, *, field, reason, message)`：`message` 加 `第 {row_no} 行：` 前缀。覆盖：作品链接无效、文章标题不能为空。
- `row_error(row_no, *, field, reason, message, code, status_code=200)`（`create_works` 内部，手工添加与导入共用）：`message` 加 `第 {row_no} 行：` 前缀。覆盖：作品链接无效、批次内重复、项目内重复、并发重复。手工添加 JSON 场景的 `row_no` 按既有定义是请求项序号（从 1 起），同样得到一致的「第 N 行：」表述。

### 不变部分

- 文件级错误（文件损坏/格式不对、含宏、公式、合并单元格、外部链接、加密、压缩限制、工作表数量/列数限制、空文件、导入文件没有作品数据等）：消息不变，无 `row_no`。
- 顶层 `message`（「作品导入校验失败」等汇总文案）。
- 结构化字段 `row_no` / `field` / `reason` 的值与语义。
- 成功响应字段（`parsed_row_count`、`unique_row_count`、`skipped_count`、`skipped_items` 等）与跳过项消息（非错误，且已引用行号）。
- 行号语义：Excel 物理行号，表头占第 1 行，数据从第 2 行开始（与既有接口文档一致）。

## 测试

Red-Green TDD：

- 更新 `backend/tests/geo_monitoring/test_work_citation_tracking_api.py` 中唯一的行级 message 断言（`test_import_invalid_url_fails_atomically_with_physical_row`）：`message == "第 2 行：作品链接无效"`；`row_no`/`field`/`reason` 断言保持不变。
- 新增/强化断言：
  - 链接为空 → `第 N 行：文章链接不能为空`
  - 标题为空 → `第 N 行：文章标题不能为空`
  - 表头外业务列 → `第 N 行：不允许表头之外的业务列`
  - 行数超限 → 带 `row_no` 且消息为 `第 N 行：导入数据不能超过 N 行`
  - 文件级错误（如「不允许公式单元格」）消息保持原样（现有断言保留）

## 文档

新增 `docs/change-notes/work-citation-import-error-row-no.md`，内容：message 契约变化（行级错误消息增加「第 N 行：」前缀）、影响范围（导入与手工添加的行级错误）、测试说明、前端影响（前端按既有约定展示 `message` 即自动带行号，无需联动改动）、接口文档同步说明（总文档与 `作品引用追踪前端对接接口文档.md` 由集成分支按 change-note 同步）。

## 非目标

- 不修改前端代码（本仓库前端仅为占位）。
- 不改文件级错误消息。
- 不改跳过项（`skipped_items`）结构与消息。
- 不改变行号语义与结构化错误字段。
