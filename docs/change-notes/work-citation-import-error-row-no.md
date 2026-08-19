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
