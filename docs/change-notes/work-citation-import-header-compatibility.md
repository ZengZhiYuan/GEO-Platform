# 作品导入表头兼容

## 变更摘要

- `POST /api/geo-monitoring/projects/{project_id}/citation-tracking/works/import` 继续要求上传真实 `.xls` / `.xlsx`，并保持整批原子导入。
- 导入表头从仅支持模板的“文章链接”“文章标题”，扩展为兼容：
  - 链接列：“文章链接”“作品链接”“链接”“URL/url”
  - 标题列：“文章标题”“作品标题”“标题”
- 从作品汇总导出的额外业务列会被忽略；空表头下存在数据仍会失败，避免无表头数据被误导入。
- 文件内重复链接前移到导入解析阶段识别，返回 `42215`、`reason=duplicate_in_file`，`row_no` 使用真实 Excel 行号，消息指向首次出现的行。
- 工作表列数安全上限从 10 列调整为 20 列，以容纳当前导出的 13 列“作品汇总”工作表；行数、文件大小、解压后大小限制不变。

## 影响范围

- 解决运营上传“作品标题/作品链接”或作品汇总导出表时只看到“作品导入校验失败”的问题。
- 兼容返稿链接表常见表头“标签 / 标题 / 网站名称 / 平台 / 链接 / 发稿时间 / 状态”，导入时只取标题和链接列。
- 前端仍应优先展示 `data.errors[]` 的首条 `message`，不要只展示顶层错误。
- 模板下载、真实格式校验、宏/公式/外链/压缩炸弹拦截和 1000 行上限不变。

## 验证方式

- `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_work_citation_tracking_api.py::test_downloaded_import_template_is_fixed_real_format_and_structurally_valid backend\tests\geo_monitoring\test_work_citation_tracking_api.py::test_import_template_defaults_to_fixed_xlsx backend\tests\geo_monitoring\test_work_citation_tracking_api.py::test_import_real_xls_and_xlsx_atomically backend\tests\geo_monitoring\test_work_citation_tracking_api.py::test_xlsx_import_accepts_more_than_manual_batch_limit backend\tests\geo_monitoring\test_work_citation_tracking_api.py::test_xlsx_import_accepts_export_summary_headers backend\tests\geo_monitoring\test_work_citation_tracking_api.py::test_xlsx_import_accepts_publisher_delivery_headers backend\tests\geo_monitoring\test_work_citation_tracking_api.py::test_xlsx_import_reports_duplicate_links_with_excel_row_numbers backend\tests\geo_monitoring\test_work_citation_tracking_api.py::test_import_xls_rejects_formula_records backend\tests\geo_monitoring\test_work_citation_tracking_api.py::test_xlsx_rejects_archive_exceeding_uncompressed_budget`
