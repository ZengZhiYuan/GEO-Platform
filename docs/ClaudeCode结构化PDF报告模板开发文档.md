# Claude Code 结构化 PDF 报告模板开发文档

## 1. 任务目标

基于示例 PDF `D:\work document\geo_monitoring_docs\报告数据\杭州宋城_GEO品牌诊断报告_2026-06-18.pdf` 的视觉结构和模块顺序，改造现有 `POST /api/geo-monitoring/runs/{run_id}/reports` 的 PDF 导出能力。

本次开发目标不是把示例 PDF 当作可填充底稿，而是将其拆解为结构化报告模板，然后使用当前项目导出链路已能提供的指标数据生成同风格 PDF：

1. 当前有数据、示例 PDF 也有对应模块：按示例样式复刻。
2. 当前无数据、示例 PDF 中存在的模块：删除整个模块，不输出空壳和假数据。
3. 当前有数据、示例 PDF 中没有显式模块：按示例中的卡片、表格、提示框风格新增。
4. 指标必须来自 SQL/Python 的确定性计算或现有分析 JSON，禁止用 LLM 生成、补齐或改写确定性指标。
5. 第一阶段保持接口兼容，不新增必填入参，不修改报告下载方式。

## 2. 当前代码入口

报告接口和生成链路：

- `backend/app/geo_monitoring/api/reports.py`
  - `ReportCreateRequest.formats`
  - `POST /runs/{run_id}/reports`
- `backend/app/geo_monitoring/reports/storage.py`
  - `create_run_reports()`
  - `generate_report_content()`
- `backend/app/geo_monitoring/reports/renderer.py`
  - `build_report_context()`
  - `render_markdown()`
  - `render_html()`
- `backend/app/geo_monitoring/reports/pdf_renderer.py`
  - 当前 `render_pdf(context)` 的 ReportLab 手工排版入口
- `backend/app/geo_monitoring/templates/report/report.html.j2`
- `backend/app/geo_monitoring/templates/report/report.md.j2`

第一阶段只替换 PDF 渲染实现。Markdown 和 HTML 可以继续使用现有模板，除非后续明确要求同步重做。

## 3. 示例 PDF 解析结论

示例 PDF 属性：

- 生成器：`jsPDF 2.5.2`
- 纸张：A4，15 页
- 文本层：不可用，`pdfplumber` 只能提取页眉页脚，主体内容应按图片化/绘制型 PDF 处理
- 视觉语言：浅灰背景、白色圆角内容卡、紫色主色、绿色优势、红色风险、橙色提示、表格内嵌紫色进度条、页眉标题线、页脚页码

示例 PDF 页面结构：

| 页码 | 示例模块 | 当前可落地策略 |
| --- | --- | --- |
| 1 | 报告简介、GEO 得分、诊断问题、整体 KPI、品牌竞争位置散点图 | 简介/KPI 可直接实现；散点图可用品牌提及率与平均排名派生；无竞品坐标时降级为本品牌单点或删除散点 |
| 2 | 整体表现诊断、核心优势、核心问题、与 TOP 竞品差距、优先关注平台、平台品牌得分 | 诊断/优势/问题/平台得分可直接实现；竞品差距可由 `top_competitors` 聚合派生，不足时删除 |
| 3 | 品牌 GEO 综合得分 TOP10、整体总结、问题场景 x 平台可见度热力图 | 目标品牌和平台热力图可实现；全品牌 TOP10 仅在 `brand_metrics` 足够时输出，否则删除 TOP10 |
| 4 | 高表现/低表现问题场景、各平台下本品牌与竞品梯队分布卡片 | 问题场景可由 `prompt_scene_cards` 派生；平台差异卡片需优先读 `summary_json`/`improvement_json`，不足时简化 |
| 5 | AI 可见度总结、舆情热力图、舆情优势/弱势 | 可见度总结可实现；舆情需从 `summary_json.metrics.positive_rate/neutral_rate/negative_rate` 或 MetricSnapshot 扩展，不足时删除 |
| 6 | 平台情感结构柱图、风险问题场景、舆情修复建议、舆情总结 | 同第 5 页；无正/中/负指标时删除整页舆情图表和修复建议 |
| 7 | 引用源分析、信源类型环图、信源明细表、问题场景 x 平台引用偏好热力图 | 信源类型分布和表格可直接实现；引用偏好热力图可由 `SourceStat` 和回答引用派生 |
| 8-11 | 各平台引用 Top10 表 | 可由 `SourceStat` 或平台 `top_sources` 实现；每页最多 2 个平台表 |
| 11-13 | 高权重基石内容追踪卡片 | 可由 `top_source_cards` 实现；关联问题、引用平台、引用次数都有数据 |
| 14 | 各平台对信源偏好、可争夺高价值信源机会 | 信源偏好可实现；高价值机会需基于 `citation_count` 高且 `brand_related_count` 低的来源派生，不足时删除 |
| 15 | 优化建议 | 可由 `action_recommendations` 和平台 `improvement_json.suggestions` 实现 |

## 4. 当前报告上下文可用数据

`build_report_context()` 当前返回的主要字段：

| 字段 | 可用于模板模块 |
| --- | --- |
| `project` | 报告标题、项目名、行业、官网域名 |
| `run` | 运行编号、Prompt 集版本、有效回答数、完整率、完成时间 |
| `target_brand_name` | 诊断品牌 |
| `diagnosis` | 综合得分、诊断等级、总结、优势、风险、建议数量 |
| `platforms` | 平台有效回答数、完整率、品牌提及率、首位率、Top1/Top3、竞品、来源、Prompt 竞争力、Agent 建议 |
| `platform_scoreboard` | 平台综合得分、品牌提及率、Top1/Top3、平均排名、可见倾向 |
| `prompt_scene_cards` | 平台 x Prompt 的竞争力、梯队、问题文本 |
| `sources` | 平台、域名、来源名、来源类型、引用次数、品牌相关次数、引用占比、排名 |
| `source_type_distribution` | 信源类型、引用次数、占比 |
| `top_source_cards` | 来源卡片、关联问题、关联平台、引用示例 |
| `answers` | 平台、Prompt、原始回答、引用列表 |
| `agent_insights` | Agent 输出 JSON 和模型名 |
| `action_recommendations` | 建议标题、依据、动作 |

需要在本次改造中补充到报告上下文的字段：

| 新增上下文字段 | 来源 | 用途 |
| --- | --- | --- |
| `report_generated_at` | `now_store()` 或 run 完成时间 | 页眉标题时间 |
| `prompt_count` | `prompt_map` 去重数量 | 报告简介 |
| `platform_count` | `platforms` 数量 | 报告简介 |
| `conversation_count` | `run.valid_answer_count` 或有效回答数量 | 报告简介/KPI |
| `brand_metrics` | `platform.summary_json.metrics.brand_metrics` 聚合 | 品牌/竞品排名；不足时不输出 |
| `sentiment_metrics` | `summary_json.metrics.positive_rate/neutral_rate/negative_rate` 或 MetricSnapshot | 舆情模块；不足时不输出 |
| `platform_source_top_tables` | `SourceStat` 按平台聚合 Top10 | 平台引用 Top10 |
| `source_opportunities` | `SourceStat.citation_count` 与 `brand_related_count` 派生 | 高价值信源机会 |

## 5. 目标架构

推荐新增结构：

```text
backend/app/geo_monitoring/reports/
  report_model.py          # 结构化报告模块数据模型，纯 Python dataclass 或 Pydantic BaseModel
  template_builder.py      # 将 build_report_context() 的 dict 转换为可渲染 sections
  pdf_style.py             # 字体、颜色、边距、段落样式、表格样式 tokens
  pdf_components.py        # 标题、卡片、KPI、表格、标签、提示框、页眉页脚组件
  pdf_charts.py            # 散点图、环图、条形图、热力图、堆叠柱图
  pdf_renderer.py          # 保留 render_pdf(context)，内部调用结构化模板渲染
```

`render_pdf(context)` 仍作为唯一对外入口，避免影响 `storage.generate_report_content()`。

核心数据流：

```text
POST /runs/{run_id}/reports
  -> create_run_reports()
  -> generate_report_content()
  -> build_report_context()
  -> build_structured_report(context)
  -> render_pdf(structured_report)
  -> write_report_file()
  -> GET /reports/{report_id}/download
```

## 6. 结构化模块定义

建议在 `report_model.py` 中定义：

```python
@dataclass(frozen=True)
class ReportSection:
    code: str
    title: str
    subtitle: str | None = None
    data: dict[str, Any] = field(default_factory=dict)

    def has_data(self) -> bool:
        return bool(self.data)
```

推荐模块编码：

| code | 模块名 | 是否必出 |
| --- | --- | --- |
| `intro` | 报告简介 | 是 |
| `overall_kpis` | 整体表现 KPI | 是 |
| `overall_diagnosis` | 整体表现诊断 | 是 |
| `platform_scoreboard` | 平台品牌得分 | 有平台数据时输出 |
| `brand_ranking` | 品牌/竞品综合排名 | 有 `brand_metrics` 时输出 |
| `prompt_platform_heatmap` | 问题场景 x 平台表现热力图 | 有 `prompt_scene_cards` 时输出 |
| `prompt_scene_extremes` | 高/低表现问题场景 | 有 Prompt 数据时输出 |
| `platform_gap_cards` | 平台差异与建议卡片 | 有平台分析 JSON 时输出 |
| `sentiment_analysis` | AI 舆情分析 | 有正/中/负情感率时输出 |
| `source_overview` | 引用源分析 | 有来源数据时输出 |
| `platform_source_top10` | 平台引用 Top10 | 有平台来源数据时输出 |
| `source_tracking` | 高权重来源内容追踪 | 有引用卡片时输出 |
| `source_opportunities` | 高价值信源机会 | 有可派生机会时输出 |
| `recommendations` | 优化建议 | 有建议时输出 |
| `appendix_answers` | 原始回答摘录 | 可选，默认最多 6 条 |

## 7. 模板删减与降级规则

Claude Code 实现时必须遵守：

1. 无 `brand_metrics` 时，不输出示例 PDF 第 3 页的“品牌 GEO 综合得分排名 TOP10”。
2. 无正/中/负情感指标时，不输出示例 PDF 第 5-6 页的舆情热力图、情感结构柱图、舆情修复建议。
3. 无 `SourceStat` 或 `top_source_cards` 时，不输出示例 PDF 第 7-14 页的引用源模块。
4. 无 `prompt_scene_cards` 时，不输出问题场景热力图和高/低表现问题。
5. 无平台 `improvement_json.suggestions` 时，可以使用现有 `_build_recommendations()` 的确定性建议，但不得编造平台专属洞察。
6. 所有“总结”文案优先复用 `diagnosis.summary`、`platform.summary_json.platform_summary`、`improvement_json`，没有则输出短句或删除，不调用 LLM。

## 8. 视觉实现规范

使用 ReportLab 绘制，不引入浏览器截图式 PDF 生成作为第一阶段方案。

基础规格：

- 页面：A4 portrait
- 边距：左右 32-36 pt；顶部 32 pt；底部 34 pt
- 页眉：左侧灰蓝标题 `<项目名>_GEO品牌诊断报告_<时间>`，下方细线
- 页脚：右下角 `第 N 页`，上方细线
- 主色：紫色 `#7C3AED` 或 `#8B5CF6`
- 辅色：绿色 `#16A34A`、红色 `#EF4444`、橙色 `#F59E0B`
- 背景：页面白底，模块卡片 `#FFFFFF`，浅灰分隔 `#E5E7EB`
- 字体：沿用现有 `pdf_renderer.py` 的中文字体注册逻辑，优先 Microsoft YaHei / SimSun / Noto CJK，兜底 `STSong-Light`

组件要求：

| 组件 | 实现建议 |
| --- | --- |
| Section 标题 | 左侧紫色竖线或灰色圆点，标题加粗，副标题浅灰 |
| KPI 卡片 | 6 个卡片一行，灰底，图标可先用圆点/短文字替代 |
| 表格 | 斑马纹，表头灰蓝，数值列右对齐 |
| 进度条 | ReportLab `Table` 内用浅紫底条 + 紫色前景条 |
| 标签 | 圆角描边文本，紫色浅底 |
| 风险/优势卡 | 绿色/红色浅底，左上状态点 |
| 热力图 | `Table` 单元格背景按数值分级，深紫表示高值，浅灰表示无数据 |
| 环图/散点图/柱图 | `reportlab.graphics.shapes.Drawing` 实现，避免额外图片依赖 |
| 来源卡片 | 标题、URL、右侧引用次数、关联问题标签、引用平台标签 |
| 建议卡片 | 左列“建议依据”，右列“建议动作” |

## 9. 具体开发步骤

### Step 1：测试先行

新增测试文件：

- `backend/tests/geo_monitoring/reports/test_template_builder.py`
- `backend/tests/geo_monitoring/reports/test_pdf_template_renderer.py`

先写失败测试：

1. `test_template_builder_keeps_supported_sections`
   - 输入现有 `analyzed_run` 上下文。
   - 断言生成 `intro`、`overall_kpis`、`overall_diagnosis`、`platform_scoreboard`、`prompt_platform_heatmap`、`source_overview`、`recommendations`。

2. `test_template_builder_omits_missing_optional_sections`
   - 构造无 `brand_metrics`、无情感率、无来源数据的 context。
   - 断言不生成 `brand_ranking`、`sentiment_analysis`、`source_overview`。

3. `test_pdf_renderer_outputs_songcheng_style_pdf`
   - 调用 `render_pdf(context)`。
   - 断言 PDF 以 `%PDF` 开头，文件大小明显大于旧 smoke 阈值。
   - 使用 `pypdf` 抽取可见文本，断言包含“报告简介”“整体表现”“平台品牌得分”“优化建议”。

4. `test_create_and_download_pdf_report_keeps_api_contract`
   - 复用现有接口测试。
   - 请求仍为 `{"formats": ["pdf"]}`。
   - 响应结构、下载 `Content-Type=application/pdf` 不变。

### Step 2：建立结构化报告模型

实现 `report_model.py`：

- `ReportDocument`
- `ReportSection`
- `KpiItem`
- `TableRow`
- `Heatmap`
- `SourceCard`
- `RecommendationCard`

要求：

- 模型只承载渲染数据，不访问数据库。
- `has_data()` 放在模型或 builder 层。
- 不把 ReportLab 对象放进模型。

### Step 3：实现 `template_builder.py`

输入：`build_report_context()` 返回的 dict。

输出：`ReportDocument`。

Builder 职责：

1. 补充 `prompt_count`、`platform_count`、`conversation_count`。
2. 从 `platforms[].summary_json.metrics` 提取：
   - `brand_metrics`
   - `positive_rate`
   - `neutral_rate`
   - `negative_rate`
   - `average_mention_rank`
   - `share_of_voice`
3. 从 `sources` 聚合：
   - 信源类型分布
   - 平台 Top10 来源表
   - 高价值信源机会
4. 从 `prompt_scene_cards` 聚合：
   - 高表现问题
   - 低表现问题
   - 平台 x Prompt 热力图
5. 根据 `has_data()` 删除不可用模块。

### Step 4：组件化 PDF 渲染

拆分当前 `pdf_renderer.py`：

- 保留 `_register_fonts()`。
- 将样式迁移到 `pdf_style.py`。
- 将 `_metric_card()`、`_simple_table()`、`_bullet_panel()` 升级到 `pdf_components.py`。
- 新增 `pdf_charts.py`，实现：
  - `build_heatmap_table()`
  - `build_progress_table()`
  - `build_donut_chart()`，数据不足时 builder 不创建该 section
  - `build_scatter_chart()`，竞品坐标不足时只输出本品牌单点或不输出
  - `build_sentiment_stack_bar()`，无情感率时不调用

`pdf_renderer.render_pdf(context)` 应变为：

```python
def render_pdf(context: dict[str, Any]) -> bytes:
    document = build_structured_report(context)
    return render_structured_pdf(document)
```

### Step 5：分页策略

分页必须以模块自然分页为主，避免一页内容过密：

1. 第 1 页：报告简介 + KPI + 竞争位置图。
2. 第 2 页：整体诊断 + 平台得分表。
3. 后续页：按可用 section 顺序输出。
4. 平台引用 Top10：每页最多 2 个平台表。
5. 来源追踪卡片：每页最多 4-5 张，使用 `KeepTogether` 防止卡片被拆断。
6. 优化建议：每页最多 5-6 条，根据内容长度自动分页。

### Step 6：文档同步

如果第一阶段不改接口入参，只需更新：

- `docs/API接口文档.md`
  - 说明 PDF 已使用结构化诊断模板。
  - 明确 `formats=["pdf"]` 不变。
- `docs/原型功能_API映射整合精简版.md`
  - 在报告下载章节补充“PDF 使用结构化模板导出，缺失数据模块会自动省略”。

如果后续新增可选 `template_code`，再同步：

- `ReportCreateRequest`
- API 文档入参
- 测试用例

第一阶段不建议新增 `template_code`，除非产品明确需要多模板切换。

## 10. 验收命令

后端命令必须使用 `backend/.venv`。

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\reports --basetemp .pytest-tmp
```

如改动影响报告上下文或分析指标，再运行：

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\analysis backend\tests\geo_monitoring\reports --basetemp .pytest-tmp
```

生成 PDF 后做视觉验收：

```powershell
C:\Users\PC\.cache\codex-runtimes\codex-primary-runtime\dependencies\native\poppler\Library\bin\pdftoppm.exe -png -r 120 <generated.pdf> tmp\pdfs\generated-report
```

检查 PNG：

1. 中文无乱码。
2. 页眉页脚统一。
3. 表格文字不重叠、不截断。
4. 热力图、进度条、卡片边距对齐。
5. 缺失数据模块没有空白占位。
6. PDF 下载接口返回 `application/pdf`。

源码改动并通过测试后执行 CodeGraph：

```powershell
codegraph status
codegraph sync
codegraph status
```

## 11. Claude Code 执行提示词

可直接给 Claude Code 使用：

```text
执行报告导出改造任务：基于 docs/ClaudeCode结构化PDF报告模板开发文档.md，实现 /api/geo-monitoring/runs/{run_id}/reports 的结构化 PDF 模板导出。

要求：
1. 当前分支必须为 feat/geo-report-export。
2. 第一阶段保持接口兼容，POST /runs/{run_id}/reports 仍使用 formats=["pdf"]，不新增必填字段。
3. 以 backend/app/geo_monitoring/reports/renderer.py 的 build_report_context() 现有数据为基础，新增结构化报告模型和模板 builder。
4. 按示例 PDF 的视觉风格重构 ReportLab PDF 渲染：页眉页脚、KPI 卡片、诊断面板、平台得分表、Prompt 热力图、信源表、来源卡片、优化建议。
5. 对当前无数据的模板模块必须自动删除，不输出空模块，不用 LLM 编造指标。
6. 先写失败测试，再实现；测试覆盖模块保留/删除规则、PDF 渲染、接口兼容。
7. 完成后运行 backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\reports --basetemp .pytest-tmp。
8. 生成一份 PDF 并用 pdftoppm 渲染 PNG 做视觉检查，确认无乱码、无重叠、无截断。
9. 同步更新 docs/API接口文档.md 和 docs/原型功能_API映射整合精简版.md。
10. 不提交、不推送、不合并，除非用户另行要求。
```

## 12. 明确不做的内容

第一阶段不做：

1. 不把示例 PDF 作为二进制模板覆盖写入。
2. 不引入真实外部接口或真实 LLM 调用。
3. 不新增数据库表。
4. 不默认新增多模板管理后台。
5. 不恢复或引用 MVP V2 任务书作为开发依据。
6. 不为了凑齐示例 PDF 15 页而输出空白模块。

## 13. 最终交付物

实现完成后应具备：

1. `formats=["pdf"]` 可以生成新风格结构化 PDF。
2. PDF 与示例文档保持同类视觉：浅灰/白底、紫色强调、卡片化、表格进度条、热力图、页眉页脚。
3. 当前项目已有指标能完整进入报告。
4. 当前没有数据的模板模块被自然省略。
5. 新增测试覆盖报告模块删减、PDF 渲染和接口兼容。
6. 文档同步说明 PDF 模板导出策略。
