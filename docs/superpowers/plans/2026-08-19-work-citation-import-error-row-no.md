# 作品批量导入行级错误行号优先提示 实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 作品批量导入与手工添加的行级错误，`message` 消息文本统一以 `第 {row_no} 行：` 前缀开头（如「第 2 行：作品链接无效」），并补齐「导入数据不能超过 N 行」缺失的行号。

**Architecture:** 在两个错误构造器（`work_citation_files._import_error`、`work_citation_tracking._import_validation_error` 与 `row_error`）内统一对 `message` 加 `第 {row_no} 行：` 前缀；结构化 `row_no`/`field`/`reason` 字段与文件级错误消息保持不变。设计文档：`docs/superpowers/specs/2026-08-19-work-citation-import-error-row-no-design.md`。

**Tech Stack:** Python 3.11 / FastAPI / pytest / openpyxl（测试构造 XLSX）

## Global Constraints

- 行号语义：Excel 物理行号，表头占第 1 行，数据从第 2 行开始；不可更改。
- 仅行级错误加前缀；文件级错误（损坏、格式、宏、公式、合并单元格、外部链接、加密、压缩限制、工作表/列数限制、空文件、无数据）消息保持不变。
- 结构化 `row_no` / `field` / `reason` 值与语义不变；顶层 `message`、`skipped_items`、成功响应字段不变。
- 所有后端 pytest 命令必须使用 `backend/.venv/Scripts/python.exe`（AGENTS.md）。
- 提交前需经用户明确同意（AGENTS.md 禁止未经要求提交）；计划中的 commit 步骤默认为可跳过，如需提交由执行者询问用户。
- 不修改前端（本仓库前端为占位）。

---

### Task 1: work_citation_files.py 行级错误消息前缀 + 行数超限补行号

**Files:**
- Modify: `backend/app/geo_monitoring/services/work_citation_files.py:37-51`（`_import_error`）
- Modify: `backend/app/geo_monitoring/services/work_citation_files.py:107-111`（`workbook_limit_exceeded` 补 `row_no`）
- Test: `backend/tests/geo_monitoring/test_work_citation_tracking_api.py`（在 `test_import_parser_error_exposes_reason` 附近新增）

**Interfaces:**
- Consumes: 既有 `_import_error(message, *, reason, row_no=None, field="file")` 签名（`row_no` 已存在，仅新增行为）。
- Produces: `_import_error` 在 `row_no` 非 None 时返回的 `message` 为 `第 {row_no} 行：{原消息}`；行数超限错误带 `row_no` 与 `field="file"` 不变。

- [ ] **Step 1: 新增三个失败测试（复制到测试文件 imports 区域之后、`test_import_parser_error_exposes_reason` 附近）**

```python
def test_import_missing_url_message_prefixes_physical_row(client, project_id) -> None:
    response = _upload_import_xlsx(client, project_id, [("", "缺链接")])

    body = response.json()
    assert body["code"] == 42215, body
    error = body["data"]["errors"][0]
    assert error["row_no"] == 2
    assert error["field"] == "url"
    assert error["reason"] == "required_url"
    assert error["message"] == "第 2 行：文章链接不能为空"


def test_import_extra_column_message_prefixes_physical_row(client, project_id) -> None:
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.append(["文章链接", "文章标题", "多余列"])
    sheet.append(["https://example.com/extra", "标题", "多余值"])
    output = BytesIO()
    workbook.save(output)

    response = client.post(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/import",
        files={
            "file": (
                "extra.xlsx",
                output.getvalue(),
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
    )

    body = response.json()
    assert body["code"] == 42215, body
    error = body["data"]["errors"][0]
    assert error["row_no"] == 2
    assert error["reason"] == "unexpected_column_data"
    assert error["message"] == "第 2 行：不允许表头之外的业务列"


def test_import_row_limit_exceeded_reports_triggering_row(monkeypatch) -> None:
    monkeypatch.setattr(
        work_citation_files,
        "get_settings",
        lambda: SimpleNamespace(
            WORK_TRACKING_IMPORT_MAX_BYTES=1024 * 1024,
            WORK_TRACKING_IMPORT_MAX_UNCOMPRESSED_BYTES=1024 * 1024,
            WORK_TRACKING_IMPORT_MAX_ROWS=3,
        ),
    )
    with pytest.raises(BusinessException) as exc_info:
        work_citation_files.parse_import_file(
            _xlsx_bytes(
                [(f"https://example.com/{index}", f"标题{index}") for index in range(5)]
            ),
            filename="many.xlsx",
        )
    error = exc_info.value.data["errors"][0]
    assert error["row_no"] == 6
    assert error["reason"] == "workbook_limit_exceeded"
    assert error["message"] == "第 6 行：导入数据不能超过 3 行"
```

- [ ] **Step 2: 运行测试确认失败**

```bash
backend/.venv/Scripts/python.exe -m pytest -q backend/tests/geo_monitoring/test_work_citation_tracking_api.py -k "missing_url_message_prefixes or extra_column_message_prefixes or row_limit_exceeded_reports_triggering_row"
```

Expected: 3 个测试全部 FAIL；断言显示实际 message 分别为「文章链接不能为空」「不允许表头之外的业务列」「导入数据不能超过 3 行」，且行数超限错误缺 `row_no`。

- [ ] **Step 3: 修改 `_import_error` 加前缀**

在 `backend/app/geo_monitoring/services/work_citation_files.py` 的 `_import_error`（约 37-51 行）中，构建 `error` 字典前先处理 message：

```python
def _import_error(
    message: str,
    *,
    reason: str,
    row_no: int | None = None,
    field: str = "file",
) -> BusinessException:
    if row_no is not None:
        message = f"第 {row_no} 行：{message}"
    error = {"field": field, "reason": reason, "message": message}
    if row_no is not None:
        error["row_no"] = row_no
    return BusinessException(
        "作品导入校验失败",
        code=42215,
        data={"errors": [error]},
    )
```

- [ ] **Step 4: 行数超限错误补 `row_no`**

`_validate_table` 中 `workbook_limit_exceeded` 分支（约 107-111 行）补传触发行号：

```python
        if len(items) > settings.WORK_TRACKING_IMPORT_MAX_ROWS:
            raise _import_error(
                f"导入数据不能超过 {settings.WORK_TRACKING_IMPORT_MAX_ROWS} 行",
                reason="workbook_limit_exceeded",
                row_no=row_no,
            )
```

- [ ] **Step 5: 运行测试确认通过**

```bash
backend/.venv/Scripts/python.exe -m pytest -q backend/tests/geo_monitoring/test_work_citation_tracking_api.py -k "missing_url_message_prefixes or extra_column_message_prefixes or row_limit_exceeded_reports_triggering_row"
```

Expected: 3 个测试全部 PASS。

- [ ] **Step 6: 确认文件级错误消息未受影响**

```bash
backend/.venv/Scripts/python.exe -m pytest -q backend/tests/geo_monitoring/test_work_citation_tracking_api.py -k "parser_error_exposes_reason or formula or uncompressed_budget"
```

Expected: PASS（既有断言如 `message == "不允许公式单元格"`、`"解压" in message` 保持不变）。

- [ ] **Step 7: Commit（需用户明确同意；默认跳过）**

```bash
git add backend/app/geo_monitoring/services/work_citation_files.py backend/tests/geo_monitoring/test_work_citation_tracking_api.py
git commit -m "feat(geo-monitoring): 作品导入行级错误消息前缀行号"
```

---

### Task 2: work_citation_tracking.py 两个错误构造器加前缀

**Files:**
- Modify: `backend/app/geo_monitoring/services/work_citation_tracking.py:414-430`（`_import_validation_error`）
- Modify: `backend/app/geo_monitoring/services/work_citation_tracking.py:195-218`（`row_error`）
- Test: `backend/tests/geo_monitoring/test_work_citation_tracking_api.py`

**Interfaces:**
- Consumes: Task 1 的 `_import_error` 行为约定（消息前缀格式 `第 {row_no} 行：`）。
- Produces: `_import_validation_error` 与 `row_error` 返回的 `message` 均带 `第 {row_no} 行：` 前缀；结构化字段不变。

- [ ] **Step 1: 更新既有断言并新增两个失败测试**

更新 `test_import_invalid_url_fails_atomically_with_physical_row`（约 1705 行）：

```python
    assert error["message"] == "第 2 行：作品链接无效"
```

在附近新增：

```python
def test_import_empty_title_message_prefixes_physical_row(client, project_id) -> None:
    response = _upload_import_xlsx(
        client, project_id, [("https://example.com/no-title", "")]
    )

    body = response.json()
    assert body["code"] == 42215, body
    error = body["data"]["errors"][0]
    assert error["row_no"] == 2
    assert error["field"] == "title"
    assert error["reason"] == "required_title"
    assert error["message"] == "第 2 行：文章标题不能为空"


def test_batch_duplicate_in_project_message_prefixes_row_no(client, project_id) -> None:
    _create_work(client, project_id, url="https://example.com/already")

    response = client.post(
        f"/api/geo-monitoring/projects/{project_id}/citation-tracking/works/batch",
        json={
            "items": [
                {"title": "新作品", "url": "https://example.com/fresh"},
                {"title": "重复", "url": "https://example.com/already"},
            ]
        },
    )

    body = response.json()
    assert body["code"] == 40944, body
    error = body["data"]["errors"][0]
    assert error["row_no"] == 2
    assert error["reason"] == "duplicate_in_project"
    assert error["message"] == "第 2 行：作品链接已在当前项目追踪"
```

- [ ] **Step 2: 运行测试确认失败**

```bash
backend/.venv/Scripts/python.exe -m pytest -q backend/tests/geo_monitoring/test_work_citation_tracking_api.py -k "invalid_url_fails_atomically or empty_title_message_prefixes or duplicate_in_project_message_prefixes"
```

Expected: 3 个测试全部 FAIL；实际 message 均不带行号前缀。

- [ ] **Step 3: `_import_validation_error` 加前缀**

`backend/app/geo_monitoring/services/work_citation_tracking.py` 约 414-430 行：

```python
def _import_validation_error(
    row_no: int, *, field: str, reason: str, message: str
) -> BusinessException:
    return BusinessException(
        "作品导入校验失败",
        code=42215,
        data={
            "errors": [
                {
                    "row_no": row_no,
                    "field": field,
                    "reason": reason,
                    "message": f"第 {row_no} 行：{message}",
                }
            ]
        },
    )
```

- [ ] **Step 4: `row_error` 加前缀**

`backend/app/geo_monitoring/services/work_citation_tracking.py` 约 195-218 行：

```python
                "errors": [
                    {
                        "row_no": row_no,
                        "field": field,
                        "reason": reason,
                        "message": f"第 {row_no} 行：{message}",
                    }
                ]
```

- [ ] **Step 5: 运行测试确认通过**

```bash
backend/.venv/Scripts/python.exe -m pytest -q backend/tests/geo_monitoring/test_work_citation_tracking_api.py -k "invalid_url_fails_atomically or empty_title_message_prefixes or duplicate_in_project_message_prefixes"
```

Expected: 3 个测试全部 PASS。

- [ ] **Step 6: Commit（需用户明确同意；默认跳过）**

```bash
git add backend/app/geo_monitoring/services/work_citation_tracking.py backend/tests/geo_monitoring/test_work_citation_tracking_api.py
git commit -m "feat(geo-monitoring): 导入与手工添加行级错误消息前缀行号"
```

---

### Task 3: change-note 与全量验证

**Files:**
- Create: `docs/change-notes/work-citation-import-error-row-no.md`

**Interfaces:**
- Consumes: Task 1、Task 2 的实际行为（消息前缀、行号语义、不变部分）。
- Produces: 监测侧 change-note（供集成分支同步 `docs/API接口文档.md` 与 `docs/geo-monitor/作品引用追踪前端对接接口文档.md`）。

- [ ] **Step 1: 写 change-note**

创建 `docs/change-notes/work-citation-import-error-row-no.md`：

```markdown
# 作品导入行级错误消息行号前缀

## 契约变化

作品批量导入（`POST /works/import`）与手工批量添加（`POST /works/batch`）的行级错误，`data.errors[].message` 由「具体错误」变为「第 {row_no} 行：具体错误」，例如：

- 之前：`{"row_no": 2, "field": "url", "reason": "invalid_url", "message": "作品链接无效"}`
- 之后：`{"row_no": 2, "field": "url", "reason": "invalid_url", "message": "第 2 行：作品链接无效"}`

「导入数据不能超过 N 行」错误补齐了触发的物理行号 `row_no`。

## 影响范围

- 行号语义不变：Excel 物理行号，表头第 1 行，数据从第 2 行起；手工添加场景为请求项序号（从 1 起）。
- 结构化 `row_no` / `field` / `reason`、顶层 `message`、文件级错误消息、跳过项 `skipped_items` 均不变。
- 前端按既有约定优先展示 `data.errors[].message`，将自动带出行号，无需联动改动。

## 测试

`backend/tests/geo_monitoring/test_work_citation_tracking_api.py` 新增行号前缀断言（缺链接、多余业务列、行数超限、空标题、批量项目内重复），并更新既有行级消息断言。

## 文档同步

`docs/API接口文档.md` 与 `docs/geo-monitor/作品引用追踪前端对接接口文档.md` 中行级错误示例的 `message` 需按本 change-note 同步为带「第 N 行：」前缀的示例（由集成分支执行）。
```

- [ ] **Step 2: 运行专项测试全量**

```bash
backend/.venv/Scripts/python.exe -m pytest -q backend/tests/geo_monitoring/test_work_citation_tracking_api.py
```

Expected: 全部 PASS（含既有导入去重、并发重试、文件级安全校验测试）。

- [ ] **Step 3: 运行监测域回归**

```bash
backend/.venv/Scripts/python.exe -m pytest -q backend/tests/geo_monitoring
```

Expected: 全部 PASS。

- [ ] **Step 4: diff 检查**

```bash
git diff --check
git status --short
```

Expected: `git diff --check` 无输出；改动仅限 3 个文件：`backend/app/geo_monitoring/services/work_citation_files.py`、`backend/app/geo_monitoring/services/work_citation_tracking.py`、`backend/tests/geo_monitoring/test_work_citation_tracking_api.py`，加新增 change-note；无敏感信息、无乱码（UTF-8）。

- [ ] **Step 5: Commit（需用户明确同意；默认跳过）**

```bash
git add docs/change-notes/work-citation-import-error-row-no.md
git commit -m "docs(geo-monitoring): 作品导入行级错误行号前缀 change-note"
```
