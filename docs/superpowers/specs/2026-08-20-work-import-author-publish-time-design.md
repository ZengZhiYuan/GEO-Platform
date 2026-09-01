# 作品上传模板新增发稿时间与作者设计

## 背景

作品引用追踪的上传模板目前只有「文章链接」「文章标题」两列，导入时仅写入作品 URL 与标题。业务需要在导入时补充作品的**发稿时间**（发布时刻，用于引用统计口径外的展示与核对）与**作者**两个信息：

- 发稿时间对应 `geo_tracked_work.published_at` 字段（已存在，timestamptz），入库需做时区转换；默认按上海时间解释。
- 作者对应新增的 `geo_tracked_work.author` 字段（当前不存在），需要新增数据库列。

手工添加作品接口（单条/批量）同步支持这两个字段，保持两个入口行为一致。

## 目标

- 上传模板增加「发稿时间」「作者」两列（可选列），导入后写入对应字段。
- 发稿时间接受 `yyyy-MM-dd HH:mm` 与 `yyyy-MM-dd HH:mm:ss` 两种字符串格式；无时区信息的时间默认按 `Asia/Shanghai` 解释，入库前转换为 UTC。
- 提供发稿时间时写入 `published_at_source='article_record'`（最高优先级，链接检查器后续不降级覆盖）。
- 新增 `geo_tracked_work.author` 列（VARCHAR(255) NULL）并提供 Alembic 迁移。
- 手工添加接口同步支持 `author`、`published_at` 字段，解析规则与导入一致。
- 作品列表/详情接口返回 `author`，导出「作品汇总」新增「作者」列。
- 旧的两列模板文件仍可导入（新列为可选），未识别列仍拒绝。

## 非目标

- 不改变发稿时间在链接检查链路中的既有抓取来源（JSON-LD / Open Graph / HTML Meta）。
- 不改变 `published_at_source` 的其他取值与优先级。
- 不做模板管理、在线编辑或模板版本接口。
- 不改动前端代码（前端展示由接口契约驱动，本次只更新后端契约与对接文档）。
- 不新增作者搜索/筛选/排序能力。

## 数据流

```text
模板/导入文件 ──> _validate_table ──> TrackedWorkImportRow ──> create_import_works
                (表头+行级校验)       (+author, +published_at)  (去重/跳过)
                      │                                        │
                      └──> create_works ──> TrackedWork(
                                               author,
                                               published_at,
                                               published_at_source="article_record")
手工添加 TrackedWorkCreateInput(+author, +published_at) ──> create_works ──┘
```

### 表头校验

- 必填表头：「文章链接」「文章标题」（与现状一致，缺任一拒绝）。
- 可选表头：「发稿时间」「作者」；出现时可解析，缺省视为整列留空。
- 未识别表头（既不在必填也不在可选集合内）仍按现有规则拒绝。
- 表头顺序不限，按列名定位；表头不能重复（沿用现有校验）。

### 发稿时间解析

新增解析函数 `parse_published_at_text(value: str) -> datetime`，放在
`backend/app/geo_monitoring/work_citation_schemas.py`（schema 与 files 共用，
避免 services → schemas 反向依赖）：

- 接受 `%Y-%m-%d %H:%M` 与 `%Y-%m-%d %H:%M:%S` 两种格式。
- 解析结果为 naive datetime 时按 `Asia/Shanghai`（`ZoneInfo`）附加时区，
  再经 `to_store()` 归一化为 UTC aware。
- 其他格式、空串、解析失败抛 `ValueError`：
  - 导入侧在 `_validate_table` 捕获，转行级错误（`field="published_at"`，
    错误码 42215，提示支持的两种格式）；
  - 手工添加侧在 `TrackedWorkCreateInput` 的 field_validator 中直接抛
    `ValueError`，由 FastAPI 转为 422。
- 空白单元格视为未提供，不校验。

### 入库

- `TrackedWork.author`：`_text` 后 strip，空串存 NULL。
- `TrackedWork.published_at`：aware UTC 直接写入（`to_store` 再归一化一次）。
- `published_at_source`：仅当本次提供了 `published_at` 时写
  `'article_record'`，否则保持现状（NULL，由链接检查链路写入）。
- 现有 `_PUBLISHED_AT_SOURCE_PRIORITY`（`article_record: 4`，最高）保证链接
  检查不会把导入的发稿时间降级覆盖；检查器写 `published_at` 时要求新来源
  优先级严格更高（[work_link_checker.py:289-308](backend/app/geo_monitoring/services/work_link_checker.py#L289-L308)）。

### 手工添加

`TrackedWorkCreateInput` 增加两个可选字段：

- `author: str | None = None`（strip 后非空校验，超长按列长截断语义由 DB 列约束保证）。
- `published_at: str | None = None`（复用 `parse_published_at_text`）。

## 数据库变更

- `TrackedWork.author: Mapped[str | None] = mapped_column(String(255), nullable=True)`，
  与 `source_name` 同风格。
- Alembic 迁移 `geo_monitoring_0047`：
  - PostgreSQL：`op.add_column("geo_tracked_work", sa.Column("author", sa.String(255), nullable=True))`；
  - SQLite：`batch_alter_table` 重建；
  - downgrade：`drop_column`；
  - 不修改现有数据、不新增索引。

## 模板资产

`backend/app/geo_monitoring/assets/works-import-template.xls` 与
`works-import-template.xlsx` 重新生成，表头为四列：

| 文章链接 | 文章标题 | 发稿时间 | 作者 |
| --- | --- | --- | --- |

保持现有结构约束：单工作表、无演示行、无合并单元格、无公式。用 `openpyxl`
生成 xlsx、`xlwt`（已在 `requirements.txt`）生成 xls；生成脚本一次性使用，
不保留在仓库。模板变更进入正常代码评审，与 2026-08-11 固定模板设计一致。

## 对外契约

- `TrackedWorkRead` 增加 `author: str | None = None`：列表、详情、创建/导入
  结果同源生效。
- 导出「作品汇总」在「作品链接」之后新增「作者」列，列宽同步调整；发稿时间
  沿用现有「发布时间」列展示（`format_export_datetime`）。
- 更新 `docs/geo-monitor/作品引用追踪前端对接接口文档.md`（6.4 导入、
  6.5 下载模板、作品字段表）。
- 新增 `docs/change-notes/` 下本次主题 change-note：契约变化、模板影响、
  兼容性说明、测试。

## 错误处理

| 场景 | 入口 | 结果 |
| --- | --- | --- |
| 发稿时间格式不正确 | 导入 | 行级 42215，`field="published_at"`，提示两种格式 |
| 发稿时间格式不正确 | 手工添加 | 422，字段校验错误 |
| 未知表头列 | 导入 | 行级 42215（沿用现有 `unexpected_column_data`） |
| 作者列有值但过长 | 两者 | 不新增应用层长度校验，与 `source_name` 处理方式一致；超过列宽时行为由数据库方言决定 |

## 兼容性

- 旧两列模板文件可继续导入；新模板为四列。
- 未提供发稿时间/作者时行为与现状完全一致（字段 NULL）。
- 链接检查抓取到更高优先级来源时仍按既有优先级规则处理，不因本次变更改变。
- API 路径、参数、响应结构向后兼容（仅新增可空字段）。

## 测试

- 解析器单测：两种格式、非法格式、空白、上海→UTC 时区转换（含跨日边界与
  固定 +08:00 偏移断言）。
- 导入集成测试：四列模板导入成功；旧两列模板兼容；发稿时间非法行级报错且
  整批不写入；`author`/`published_at` 入库且 `published_at_source='article_record'`。
- 手工添加测试：`author`/`published_at` 入库；非法时间 422。
- 模板结构测试更新：`test_downloaded_import_template_is_fixed_real_format_and_structurally_valid`
  等断言新四列模板仍为真实格式且可重新导入。
- 链接检查不覆盖导入发稿时间：沿用 `article_record` 优先级语义补一条集成用例。

## 验收标准

- 四列模板可导入并正确写入 `author`、`published_at`（UTC）、
  `published_at_source='article_record'`。
- 旧两列模板导入结果与现状一致。
- 非法发稿时间在导入/手工添加两个入口均返回明确 422 错误。
- `geo_tracked_work.author` 迁移在 PostgreSQL 与 SQLite 均可用且可回滚。
- 列表/详情接口返回 `author`；导出文件包含「作者」列。
- 前端对接文档与 change-note 已同步。
