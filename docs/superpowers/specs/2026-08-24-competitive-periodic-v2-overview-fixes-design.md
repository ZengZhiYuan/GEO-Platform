# 2026-08-24 competitive_periodic_v2 数据概览模块修改设计

## 背景与目标

用户调用 `/api/geo-monitoring/projects/{project_id}/reports/periodic/preview`（入参 `report_type=weekly`、`period_start=2026-08-16T16:00:00Z`、`period_end=2026-08-23T16:00:00Z`、`template_code=competitive_periodic_v2`），发现第 1 章「数据概览」存在 6 个问题：

1. 本周为 2026 年第 34 周，报告却显示对比 2026 年第 32 周（应为第 33 周）。
2. 每个表格表头行与数据行的行距不一致，表头文字与数据文字垂直错位。
3. 趋势图底部只分「上周/本周 + 起止区间」两部分，未显示具体横坐标日期。
4. 竞品对比表含「平均排名」「状态」列，缺少「首位」列，且未按提及率全局降序展示。
5. 样本规模表含「Prompt 集」「排除批次」「引用来源」3 个无用指标，缺少每核心词总对话数。
6. 存在「1.6 平台洞察（非确定性分析）」模块，需要整体移除。

本设计仅修改报告链路（context 构建器 + HTML 模板）与两个既有服务的**最小扩展**，复用现有指标层，不新增平行流程、不建新表、不引入新依赖。

## 现状事实（探索结论）

- 周对比数据窗口本身正确：`compute_previous_period`（`backend/app/geo_monitoring/reports/period.py`）按 Asia/Shanghai 自然周计算，`2026-08-16T16:00Z` 的紧邻上期为 `[2026-08-10 00:00, 2026-08-17 00:00) +08:00`（第 33 周）。
- 错误的仅是显示标签：`_build_report_meta`（`backend/app/geo_monitoring/reports/competitive_periodic_context.py` 约 1142-1157 行）对 `previous_start`（UTC aware）直接调用 `isocalendar()` / 取 `year`/`month`，未先转项目时区。UTC 墙钟 `2026-08-09 16:00`（周日）被算成第 32 周，而上海本地 `2026-08-10 00:00` 才是第 33 周。周/月/季标签存在同类隐患。
- 竞品 board 行（`competitor_analysis.py` `_board_payload`）无 `top1_rate` 字段；`_COMPETITOR_BRAND_METRICS` 已包含 `top1_rate`，`get_competitor_analysis` 中已按品牌聚合（仅 target 使用），按品牌 pick 未实现。
- `mention_rate` board 已按提及率降序（并列按提及数、brand_id 稳定排序），但模板把 target 固定排第一。
- 对话数语义：每条 `status=success && is_valid=True` 的回答 = 一条有效对话（与 `valid_answer_count` 同口径，见 `metric_engine._sql_quality_by_group`）。
- `metric_engine.aggregate_metrics` 不支持返回按 prompt 分组的有效计数；`_sql_quality_by_group(db, scope, ("prompt_id",))`（私有）可提供按 prompt 的有效回答计数。
- 核心词：`CoreKeyword`（`geo_core_keyword`）只有 keyword / sort_order，无类别字段；`Prompt.core_keyword_id` 关联核心词，可为 NULL。
- 封面仍使用 `sample_coverage.prompt_set_count`，该字段必须保留；`exclusions`、`citation_source_count` 仅样本规模表使用，可整体移除（含 `_citation_source_count` 函数）。
- `_platform_insights_section` 及其专属 import（`func`、`format_local_datetime`、`MonitorRun`、`PlatformInsight`、`AgentExecution`）删除后无其他使用者；`NOT_CONFIGURED_STATUS` 仍被 `_build_section_statuses` 使用，保留。

## 修改项

### 1. 周对比标签按项目时区计算

文件：`backend/app/geo_monitoring/reports/competitive_periodic_context.py` `_build_report_meta`。

- 在计算 `previous_display` 前，将 `previous_start` 先转项目时区：`previous_start_local = previous_start.astimezone(zone) if previous_start.tzinfo else previous_start`。
- weekly 用 `previous_start_local.isocalendar()`；monthly 用 `previous_start_local.year/month`；quarterly 用 `previous_start_local.month` 推季度。统一消除 UTC 墙钟与上海本地跨周/跨月边界差。
- 数据窗口边界（`compute_previous_period`）不动。

### 2. 表格表头/数据行行距与垂直错位

文件：`backend/app/geo_monitoring/templates/report/competitive_periodic_v2.html.j2` 样式区。

- `table` 显式声明 `font-family`（与 body 相同字体栈），保证 th/td 使用同一字体族。
- `th, td` 统一显式 `line-height`（约 1.5）与既有 `padding: 7px 9px`。
- 表头去掉 `font-weight: 600`（保留 `--th` 背景色 + navy 文字作视觉区分），消除 Chromium 打印时粗体 CJK 字体行盒变高导致的表头文字垂直错位。

验证方式：用测试种子渲染 HTML，经 Chromium headless 截图人工核对表头与数据行对齐（替代验证，见实施计划）。

### 3. 趋势图逐点 x 轴日期

文件：`competitive_periodic_context.py` `_build_trend_svg`（约 416-433 行）。

- 移除底部「上周/本周 + `label0～labelN`」两段区间文本。
- 对每个桶点输出 x 轴日期标签，按报告类型格式化：
  - weekly：桶标签 `YYYY-MM-DD` → 显示 `MM-DD`（14 个点，间距约 65px，字号 11 可容纳）。
  - monthly：ISO 周 `YYYY-Wnn` → 显示 `Wnn`。
  - quarterly：`YYYY-MM` 原样显示。
- 保留上下期虚线分隔与 y 轴网格/刻度。
- 视需要微调底部 pad（当前 `pad=40`），保证标签不溢出。

### 4. 竞品对比：新增「首位」列、去两列、提及率全局降序

文件：`backend/app/geo_monitoring/services/competitor_analysis.py` + 模板 1.4 节。

服务端最小扩展：

- `_AggBrandRow` 增加 `top1_rate: Decimal | None` 字段。
- `get_competitor_analysis` 品牌循环中，用 `_pick_brand_metric(brand_aggs, "top1_rate", brand=brand, target_brand_id=..., brand_key_hint=hint)` 取值写入 bucket（当前仅 target 使用 `top1_rate`，扩展为按品牌）。
- `_board_payload` 输出 `"top1_rate": _decimal_str(...)`（`_RATE_QUANT` 量化）。
- `_empty_payload` 的 board 行同步补 `"top1_rate": None`。
- 对 `competitor-analysis` API 响应为纯新增字段，无破坏性变化。

模板（1.4 竞品对比表）：

- 列改为：名次 | 品牌 | 角色 | 提及率 | 首位 | 综合排名（删除「平均排名」「状态」）。
- 行序：target + competitors 合并后按 `mention_rate` 降序全局排序（并列按 `mention_count` 降序、`brand_id` 升序，与 board 排序键一致），名次 1..N 重排。
- target 行保留「目标品牌」tag 与 `best` 高亮（可能在中间位）。

### 5. 样本规模：每核心词总对话数

文件：`metric_engine.py`（新增公开 helper）+ `competitive_periodic_context.py` `_sample_section` + 模板 1.5 节。

metric_engine 新增公开函数：

```python
def count_valid_answers_by_prompt(db: Session, scope: ObservationScope) -> dict[int, int]:
    """按 prompt_id 统计有效回答数（status=success && is_valid=True）。"""
```

实现复用 `_sql_quality_by_group(db, scope, ("prompt_id",))`，返回 `{prompt_id: valid}`；无数据返回空 dict。

context `_sample_section`：

- 新增输出 `core_keyword_dialogs: list[dict]`：加载当前 scope 内 prompt 的 `(prompt_id, core_keyword_id)` 映射与 `CoreKeyword` 名称/`sort_order`；将 `count_valid_answers_by_prompt` 结果按核心词归组求和；`core_keyword_id` 为 NULL 的归入「未分组」。组序：`sort_order` 升序 → `core_keyword_id` 升序，「未分组」放最后。仅计数 > 0 的组输出。每项形如 `{"label": "{核心词名}总对话数", "count": N}`，未分组 `{"label": "未分组总对话数", "count": N}`。
- 移除输出字段 `exclusions`、`citation_source_count`；删除 `_citation_source_count` 函数。**保留** `prompt_set_count`（封面使用）。

模板（1.5 样本规模表）：

- 删除 3 行：Prompt 集、排除批次（进行中 / 不兼容）、引用来源。
- 追加每核心词行（含未分组行，如有）。

### 6. 移除「1.6 平台洞察（非确定性分析）」

文件：模板 + `competitive_periodic_context.py` + 测试。

- 模板删除 1.6 整块（`{% if platform_insights.insight_items %}` ... `{% endif %}`）。
- context：删除 `platform_insights` key、`section_statuses["platform_insights"]`、`_platform_insights_section`、`_load_platform_name_map_for_insights` 函数；清理不再使用的 import（`func`、`format_local_datetime`、`MonitorRun`；`PlatformInsight`/`AgentExecution` 为函数内 import，随函数删除）。
- 删除测试：`test_platform_insights_anchored_with_generation_time`、`test_platform_insights_not_configured_without_data`。

## 测试计划（Red-Green TDD）

在 `backend/tests/geo_monitoring/reports/test_competitive_periodic_context.py` 中：

1. 新增：`report_meta.previous_period_label` 断言 —— seed 时传入用户真实入参 `current_start=datetime(2026, 8, 16, 16, 0, tzinfo=ZoneInfo("UTC"))`（seed 对 aware 输入原样保留，naive 才会强制按上海解释，因此必须传 aware UTC 才能复现 bug），断言 `period_label == "2026 年第 34 周"` 且 `previous_period_label == "2026 年第 33 周"`（修改前为 `"2026 年第 32 周"`，红）。
2. 趋势 SVG：断言逐点日期标签存在（如 `08-10`）、不含 `上周`/`本周` 区间文本（红）。
3. 竞品：board 行含 `top1_rate`；context 的 `competitor_board` 行序按 `mention_rate` 降序（构造 target 提及率低于竞品的种子，断言 target 不在首位且名次正确）。
4. 样本规模：断言 `core_keyword_dialogs` 与「未分组」计数正确（红）；断言 `sample_coverage` 不再含 `exclusions` / `citation_source_count`；`prompt_set_count` 仍存在。
5. 移除 1.6：删除上述两个测试；断言 `platform_insights` 不在 context 顶层结构（红）。

补充：`metric_engine` 的 `count_valid_answers_by_prompt` 单测（有效/无效回答计数、空 scope）。

## 验证方式

- 跑 `backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\reports`（venv 位于主仓库 `d:\workspace\GEO-Platform\backend\.venv`）。
- 表格行距为纯视觉问题：用测试种子渲染 HTML，经 Chromium headless 截图人工核对（替代验证）。
- `git diff --check`；检查最终 diff 无无关改动、无敏感信息、无乱码。

## 文档

- 按 AGENTS.md 监测侧规则，在 `docs/change-notes/` 新增或更新本功能分支的 change-note：记录样本规模字段移除、竞品对比列与排序变化、移除平台洞察模块、周对比标签修正、趋势图 x 轴日期。
- 本设计文档不修改监测侧总文档（`docs/API接口文档.md`、`docs/原型功能_API映射整合精简版.md`），除非后续位于集成分支统一维护。

## 不做的事（YAGNI）

- 不改动趋势图数据序列（仍为 mention_rate / top1_rate / SOV）。
- 不为核心词增加类别字段或分类逻辑（按实际核心词逐词一行）。
- 不新增数据库表、不产生 Alembic 迁移。
- 不改动一期 structured 模板与既有 API 出参结构（`competitor-analysis` 仅新增 `top1_rate` 字段）。
