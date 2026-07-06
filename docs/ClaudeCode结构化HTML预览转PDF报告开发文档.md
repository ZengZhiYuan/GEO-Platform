# Claude Code 结构化 HTML 预览转 PDF 报告开发文档

## 1. 任务目标

在 `docs/ClaudeCode结构化PDF报告模板开发文档.md` 已开发出的结构化报告能力基础上，进一步将报告视觉渲染主路径从纯 ReportLab 绘制升级为：

```text
build_report_context()
  -> build_structured_report(context)
  -> render_structured_html(document)
  -> 预览：直接返回 HTML
  -> 下载 PDF：Chromium/Playwright 打印同一份 HTML 为 PDF
  -> 兜底：Chromium 不可用时走现有 ReportLab render_structured_pdf(document)
```

本任务的核心目标：

1. 使用 HTML/CSS 美化报告样式，使预览和 PDF 下载尽量贴合示例 PDF 的视觉风格。
2. 新增 HTML 预览能力，用户可先查看结构化报告页面。
3. PDF 下载默认使用美化后的 HTML 转换输出，减少纯 ReportLab 手工排版带来的样式局限。
4. 继续复用当前已落地的 `ReportDocument`、`template_builder.py`、模块删减规则和确定性指标计算。
5. 保留当前 ReportLab 结构化 PDF 作为 fallback，不破坏已有 `formats=["pdf"]` 调用契约。

## 2. 当前基础

当前工作区已有结构化 PDF 改造基础：

- `backend/app/geo_monitoring/reports/report_model.py`
  - `ReportDocument`
  - `ReportSection`
  - `KpiItem`
  - `SourceCard`
  - `RecommendationCard`
  - `Heatmap`
- `backend/app/geo_monitoring/reports/template_builder.py`
  - `build_structured_report(context)`
  - 根据当前数据自动保留/删除 section
- `backend/app/geo_monitoring/reports/pdf_style.py`
- `backend/app/geo_monitoring/reports/pdf_components.py`
- `backend/app/geo_monitoring/reports/pdf_charts.py`
- `backend/app/geo_monitoring/reports/pdf_renderer.py`
  - `render_pdf(context)`
  - `render_structured_pdf(document)`

已有接口契约：

- `POST /api/geo-monitoring/runs/{run_id}/reports`
  - body: `{"formats": ["md", "html", "pdf"]}`
- `GET /api/geo-monitoring/reports/{report_id}/download`
  - 下载文件流

本任务不推翻这套结构化数据层，只替换/增强视觉输出层。

## 3. 推荐方案

采用“结构化 HTML 为主、Chromium 打印 PDF、ReportLab 兜底”的方案。

### 3.1 为什么不继续只用 ReportLab

ReportLab 适合稳定生成 PDF，但要复刻示例 PDF 的视觉细节成本较高：

- 圆角卡片、复杂阴影、浅色背景、细粒度间距调整不如 CSS 自然。
- 热力图、表格进度条、标签、响应式换页需要大量 Python 绘制逻辑。
- 预览和下载容易形成两套样式，后续维护成本高。

### 3.2 为什么选择 HTML/CSS

示例 PDF 由 `jsPDF 2.5.2` 生成，视觉语言更接近前端页面：

- A4 页面、卡片、表格、热力图、标签、进度条均可用 HTML/CSS 直接表达。
- 通过浏览器打印 PDF 可以最大程度保持预览与下载一致。
- 后续样式迭代集中在一个 HTML 模板和 CSS 中。

### 3.3 为什么保留 ReportLab fallback

Chromium/Playwright 会增加镜像体积和部署复杂度。保留 ReportLab fallback 可以保证：

- 本地或生产环境缺少 Chromium 时，报告功能不完全中断。
- CI 测试可不依赖真实浏览器。
- 线上可以通过配置选择严格模式或可用性优先模式。

## 4. 目标架构

新增/调整后的报告目录：

```text
backend/app/geo_monitoring/reports/
  report_model.py              # 已有：结构化报告模型
  template_builder.py          # 已有：context -> ReportDocument
  html_renderer.py             # 新增：ReportDocument -> HTML
  html_to_pdf.py               # 新增：HTML -> PDF，Chromium 主路径
  pdf_renderer.py              # 调整：优先 HTML->PDF，保留 ReportLab fallback
  pdf_style.py                 # 已有：ReportLab fallback 样式
  pdf_components.py            # 已有：ReportLab fallback 组件
  pdf_charts.py                # 已有：ReportLab fallback 图表

backend/app/geo_monitoring/templates/report/
  structured_report.html.j2    # 新增：结构化 HTML 预览与 PDF 打印共用模板
  report.html.j2               # 旧 HTML 模板，过渡期保留
  report.md.j2                 # Markdown 模板，暂不改
```

目标数据流：

```text
预览：
GET /runs/{run_id}/reports/preview
  -> get_run / analysis_status 校验
  -> build_report_context()
  -> build_structured_report()
  -> render_structured_html()
  -> Response(text/html)

HTML 文件导出：
POST /runs/{run_id}/reports {"formats":["html"]}
  -> build_report_context()
  -> build_structured_report()
  -> render_structured_html()
  -> write_report_file()

PDF 文件导出：
POST /runs/{run_id}/reports {"formats":["pdf"]}
  -> build_report_context()
  -> build_structured_report()
  -> render_structured_html()
  -> render_pdf_from_html()
  -> 若 Chromium 不可用且允许 fallback：render_structured_pdf()
  -> write_report_file()
```

## 5. 配置设计

在 `backend/app/core/config.py` 新增配置：

| 配置项 | 默认值 | 说明 |
| --- | --- | --- |
| `REPORT_PDF_ENGINE` | `chromium` | `chromium` 或 `reportlab` |
| `REPORT_PDF_ENABLE_FALLBACK` | `true` | Chromium 失败时是否回退 ReportLab |
| `REPORT_CHROMIUM_EXECUTABLE_PATH` | 空 | 指定系统 Chromium/Chrome 可执行文件路径 |
| `REPORT_PDF_RENDER_TIMEOUT_MS` | `30000` | HTML 转 PDF 超时时间 |
| `REPORT_PREVIEW_ENABLED` | `true` | 是否启用 run 级 HTML 预览接口 |

`.env.example` 补充：

```env
REPORT_PDF_ENGINE=chromium
REPORT_PDF_ENABLE_FALLBACK=true
REPORT_CHROMIUM_EXECUTABLE_PATH=
REPORT_PDF_RENDER_TIMEOUT_MS=30000
REPORT_PREVIEW_ENABLED=true
```

生产建议：

1. 如果要求视觉严格一致，设置 `REPORT_PDF_ENGINE=chromium` 且 `REPORT_PDF_ENABLE_FALLBACK=false`，缺少 Chromium 时 fail-fast。
2. 如果要求报告服务可用性优先，设置 `REPORT_PDF_ENABLE_FALLBACK=true`，Chromium 异常时生成 ReportLab 兜底 PDF，并在日志中记录降级原因。

## 6. 依赖与部署方案

### 6.1 Python 依赖

在 `backend/requirements.txt` 增加：

```text
playwright>=1.45,<2
```

不要在测试中强制下载浏览器。CI 和单元测试用 monkeypatch/fake converter 覆盖。

### 6.2 Chromium 部署

推荐使用系统 Chromium，避免 Playwright 在运行时下载浏览器：

```dockerfile
ENV PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1
```

Dockerfile 需要在 apt 阶段安装 Chromium 及必要字体/依赖。具体包名依 Debian slim 镜像可用源为准，Claude Code 实现时应优先验证构建可用性。

建议方向：

```dockerfile
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
       chromium \
       fonts-noto-cjk \
       fonts-noto-color-emoji \
    && rm -rf /var/lib/apt/lists/*
```

如果 `chromium` 包在目标源不可用，可改为：

1. 使用镜像源中实际存在的 `chromium` / `chromium-browser` 包。
2. 或设置 `REPORT_CHROMIUM_EXECUTABLE_PATH` 指向宿主/镜像内已安装浏览器。
3. 不允许在生产运行期联网下载浏览器。

## 7. HTML 模板要求

新增 `backend/app/geo_monitoring/templates/report/structured_report.html.j2`。

模板必须满足：

1. 不依赖外部 CDN、远程字体、远程图片。
2. CSS 内联在模板中，便于存储和转换。
3. 默认 A4 页面，屏幕预览居中展示，打印模式按 A4 输出。
4. 使用 `ReportDocument.sections` 渲染，不重新读原始 context dict。
5. 缺数据 section 不出现，由 `template_builder` 控制。
6. 原始回答和引用文本必须 HTML escape，禁止 XSS。
7. 不使用客户端 JS 计算指标。

CSS 关键要求：

```css
@page {
  size: A4;
  margin: 18mm 14mm 16mm;
}

body {
  margin: 0;
  background: #f5f7fb;
  color: #1f2937;
  font-family: "Microsoft YaHei", "Noto Sans CJK SC", Arial, sans-serif;
}

.report-page {
  width: 210mm;
  min-height: 297mm;
  margin: 0 auto 18px;
  background: #fff;
}

@media print {
  body { background: #fff; }
  .report-page { margin: 0; box-shadow: none; }
  .page-break { break-before: page; }
}
```

视觉组件：

| 组件 | HTML/CSS 表达 |
| --- | --- |
| 页眉页脚 | `position: running()` 或每页容器内固定头尾；Chromium 支持不足时使用 PDF header/footer template |
| KPI 卡片 | CSS grid |
| 平台得分表 | table + progress bar div |
| 热力图 | table cell background color |
| 信源环图 | 优先 CSS `conic-gradient`；不稳定时改为条形分布 |
| 来源卡片 | card + tag pills |
| 建议卡片 | 两列布局，左依据右动作 |
| 缺数据模块 | 不渲染 section |

为追求 PDF 稳定，复杂图表优先用 HTML/CSS 表格和条形图表达，不依赖 Canvas。

## 8. 后端接口设计

### 8.1 新增预览接口

新增：

```http
GET /api/geo-monitoring/runs/{run_id}/reports/preview
```

Query：

| 字段 | 类型 | 默认 | 说明 |
| --- | --- | --- | --- |
| `template` | string | `structured` | 预留字段，第一阶段只支持 `structured` |

返回：

- `Content-Type: text/html; charset=utf-8`
- `Cache-Control: no-store`
- HTML 内容

错误：

| 场景 | HTTP | code | 说明 |
| --- | --- | --- | --- |
| Run 不存在 | 404 或现有业务错误 | 沿用现有 `get_run` | 不新增语义 |
| 分析未完成 | 409 | `40920` | 与生成报告保持一致 |
| 预览被关闭 | 404 或 403 | 新增或复用业务错误 | 由 `REPORT_PREVIEW_ENABLED=false` 控制 |

实现位置：

- `backend/app/geo_monitoring/api/reports.py`
  - 新增 `preview_run_report()`
  - 必须复用 `build_report_context()`、`build_structured_report()`、`render_structured_html()`

### 8.2 HTML 格式导出

`formats=["html"]` 应从旧 `report.html.j2` 切换为新结构化 HTML：

```text
report.format == "html"
  -> render_structured_html(build_structured_report(context))
```

这样下载的 HTML 与预览、PDF 使用同一套样式。

### 8.3 PDF 格式导出

`formats=["pdf"]` 保持调用方式不变，但内部改为：

```text
if REPORT_PDF_ENGINE == "chromium":
    html = render_structured_html(document)
    pdf = render_pdf_from_html(html)
    if failed and REPORT_PDF_ENABLE_FALLBACK:
        pdf = render_structured_pdf(document)
else:
    pdf = render_structured_pdf(document)
```

下载响应仍是：

- `Content-Type: application/pdf`
- `Content-Disposition: attachment; filename="report-xxx.pdf"`

## 9. 文件改造清单

### 9.1 新增文件

1. `backend/app/geo_monitoring/reports/html_renderer.py`
   - `render_structured_html(document: ReportDocument) -> str`
   - `render_html_from_context(context: dict[str, Any]) -> str`
   - Jinja2 环境指向 `templates/report`

2. `backend/app/geo_monitoring/reports/html_to_pdf.py`
   - `render_pdf_from_html(html: str, *, timeout_ms: int, executable_path: str | None) -> bytes`
   - 封装 Playwright 调用
   - 抛出清晰异常，不吞掉错误

3. `backend/app/geo_monitoring/templates/report/structured_report.html.j2`
   - 结构化 HTML 模板
   - 屏幕预览与打印样式共用

4. `backend/tests/geo_monitoring/reports/test_html_report_renderer.py`
   - HTML 渲染单测

5. `backend/tests/geo_monitoring/reports/test_report_preview_api.py`
   - 预览接口测试

6. `backend/tests/geo_monitoring/reports/test_html_to_pdf_engine.py`
   - PDF engine 配置与 fallback 单测

### 9.2 修改文件

1. `backend/app/geo_monitoring/reports/renderer.py`
   - `render_html(context)` 改为调用结构化 HTML 渲染
   - 保留 `render_markdown(context)` 不动

2. `backend/app/geo_monitoring/reports/pdf_renderer.py`
   - 保留 `render_structured_pdf(document)` 作为 ReportLab fallback
   - `render_pdf(context)` 改为按配置选择 Chromium 或 ReportLab

3. `backend/app/geo_monitoring/reports/storage.py`
   - 若 `renderer.render_html()` 已改为结构化 HTML，此处可少改
   - 确保 `html` 与 `pdf` 走同一份 `ReportDocument`

4. `backend/app/geo_monitoring/api/reports.py`
   - 新增预览接口
   - Content-Type 使用 `text/html; charset=utf-8`

5. `backend/app/core/config.py`
   - 新增报告 PDF engine 配置
   - 生产环境可选校验：如果 `REPORT_PDF_ENGINE=chromium` 且禁用 fallback，可在启动或首次渲染时检查 executable path

6. `backend/requirements.txt`
   - 增加 `playwright`

7. `.env.example`
   - 增加报告渲染配置

8. `Dockerfile`
   - 安装 Chromium 与 CJK 字体
   - 设置 `PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1`

9. `docs/API接口文档.md`
   - 记录新增预览接口
   - 更新 `html` / `pdf` 模板说明

10. `docs/原型功能_API映射整合精简版.md`
    - 报告下载章节补充预览接口和 HTML->PDF 说明

11. `README.md`
    - 补充部署依赖、环境变量和 PDF engine 说明

## 10. Playwright 实现建议

`html_to_pdf.py` 建议使用同步 API，避免在当前同步报告生成路径中引入事件循环问题：

```python
from playwright.sync_api import sync_playwright

def render_pdf_from_html(
    html: str,
    *,
    timeout_ms: int,
    executable_path: str | None = None,
) -> bytes:
    with sync_playwright() as p:
        launch_kwargs = {
            "headless": True,
            "args": [
                "--no-sandbox",
                "--disable-dev-shm-usage",
                "--font-render-hinting=medium",
            ],
        }
        if executable_path:
            launch_kwargs["executable_path"] = executable_path
        browser = p.chromium.launch(**launch_kwargs)
        try:
            page = browser.new_page(viewport={"width": 1240, "height": 1754})
            page.set_content(html, wait_until="networkidle", timeout=timeout_ms)
            return page.pdf(
                format="A4",
                print_background=True,
                prefer_css_page_size=True,
                margin={"top": "0", "right": "0", "bottom": "0", "left": "0"},
            )
        finally:
            browser.close()
```

实现注意：

1. 禁止访问外部网络资源，模板不得引用远程 CSS/JS/字体。
2. 转换失败时记录日志，日志不得包含报告全文。
3. 如果 fallback 发生，`GeoReport.error_message` 不应标记失败，但日志要记录降级；如果禁用 fallback，则报告状态为 failed。
4. 不在数据库事务中执行 HTML->PDF 转换。

## 11. TDD 测试计划

先写失败测试，再实现。

### 11.1 HTML renderer 测试

文件：`backend/tests/geo_monitoring/reports/test_html_report_renderer.py`

用例：

1. `test_structured_html_contains_songcheng_style_sections`
   - 输入 `build_report_context()`
   - 断言 HTML 包含“报告简介”“整体表现”“平台品牌得分”“优化建议”
   - 断言包含 `.report-page`、`.kpi-grid`、`.heatmap`

2. `test_structured_html_omits_empty_sections`
   - 使用最小 context
   - 无来源时不出现“引用源分析”
   - 无情感率时不出现“AI 舆情分析”

3. `test_structured_html_escapes_raw_answer`
   - 注入 `<script>alert(1)</script>`
   - 断言 HTML 中无裸 `<script>`，有转义后的 `&lt;script&gt;`

### 11.2 预览接口测试

文件：`backend/tests/geo_monitoring/reports/test_report_preview_api.py`

用例：

1. `test_preview_run_report_returns_html`
   - `GET /api/geo-monitoring/runs/{run_id}/reports/preview`
   - HTTP 200
   - `content-type` 为 `text/html; charset=utf-8`
   - 内容包含结构化 HTML 样式类

2. `test_preview_rejects_unfinished_analysis`
   - 分析未完成 run 返回 `40920`

3. `test_preview_disabled_by_config`
   - monkeypatch `REPORT_PREVIEW_ENABLED=false`
   - 返回预期业务错误

### 11.3 PDF engine 测试

文件：`backend/tests/geo_monitoring/reports/test_html_to_pdf_engine.py`

用例：

1. `test_pdf_uses_chromium_engine_when_configured`
   - monkeypatch `render_pdf_from_html()` 返回 `b"%PDF-html"`
   - 断言 `render_pdf(context)` 返回该内容

2. `test_pdf_falls_back_to_reportlab_when_chromium_fails`
   - monkeypatch `render_pdf_from_html()` 抛异常
   - `REPORT_PDF_ENABLE_FALLBACK=true`
   - 断言返回合法 `%PDF`

3. `test_pdf_fails_when_chromium_fails_and_fallback_disabled`
   - `REPORT_PDF_ENABLE_FALLBACK=false`
   - 断言异常向上传递，报告生成状态最终为 failed

### 11.4 接口兼容测试

扩展现有 `backend/tests/geo_monitoring/reports/test_api.py`：

1. `test_create_and_download_html_report_uses_structured_template`
2. `test_create_and_download_pdf_report_keeps_contract_with_html_engine`

CI 默认不要求真实 Chromium。真实 Chromium 转换用本地/镜像 smoke 验证。

## 12. 视觉验收

生成 HTML 预览后：

1. 浏览器打开预览接口。
2. 对比示例 PDF：页眉、页脚、卡片、紫色主色、表格进度条、热力图、来源卡片、建议卡片。
3. 检查移动端不作为主要目标，A4 宽度预览优先。

生成 PDF 后：

```powershell
C:\Users\PC\.cache\codex-runtimes\codex-primary-runtime\dependencies\native\poppler\Library\bin\pdftoppm.exe -png -r 120 <generated.pdf> tmp\pdfs\html-pdf-report
```

检查：

1. 中文无乱码。
2. CSS 背景色正常打印。
3. 页面没有明显断裂、重叠、截断。
4. 表格行不会被截成不可读状态。
5. 页眉页脚位置稳定。
6. 预览 HTML 与 PDF 视觉基本一致。

## 13. 验收命令

后端命令必须使用 `backend/.venv`。

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\reports --basetemp .pytest-tmp
```

如果改动了配置、Docker 或 API 文档：

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\reports backend\tests\geo_monitoring\test_runs.py --basetemp .pytest-tmp
```

如改动后端源码且测试通过，执行：

```powershell
codegraph status
codegraph sync
codegraph status
```

## 14. 风险与处理

| 风险 | 处理 |
| --- | --- |
| Chromium 增大镜像体积 | 使用配置开关；ReportLab fallback；Docker 文档明确依赖 |
| CI 无浏览器 | 单元测试 monkeypatch converter，不强制真实 Chromium |
| HTML 与 PDF 分页差异 | 使用 `@page`、`break-inside: avoid`、固定 A4 宽度、真实 PDF PNG 验收 |
| 中文字体缺失 | Docker 安装 CJK 字体；模板字体栈优先中文字体 |
| 预览暴露敏感内容 | 复用 run 权限校验；`Cache-Control: no-store` |
| XSS | 所有动态文本转义；原始回答不得 `safe` 输出 |
| fallback 掩盖质量问题 | 生产可设置 `REPORT_PDF_ENABLE_FALLBACK=false` 严格失败 |

## 15. 明确不做

第一阶段不做：

1. 不新增前端 React 页面，除非用户另行要求。
2. 不新增多模板管理后台。
3. 不把示例 PDF 当二进制底图或水印直接覆盖。
4. 不在运行时联网下载字体、CSS、JS 或 Chromium。
5. 不让 LLM 生成确定性指标。
6. 不修改 Markdown 导出样式。

## 16. Claude Code 执行提示词

可直接给 Claude Code 使用：

```text
执行报告 HTML 预览转 PDF 改造任务：基于 docs/ClaudeCode结构化HTML预览转PDF报告开发文档.md，在已完成的结构化 PDF 报告基础上，实现结构化 HTML 预览和 HTML->PDF 下载。

要求：
1. 当前分支必须为 feat/geo-report-export。
2. 不回退、不覆盖当前已开发的 ReportDocument、template_builder、ReportLab 结构化 PDF 代码。
3. 新增 html_renderer.py、html_to_pdf.py、structured_report.html.j2。
4. HTML 预览、HTML 文件导出、PDF 下载必须共用 build_structured_report(context) 的 ReportDocument。
5. 新增 GET /api/geo-monitoring/runs/{run_id}/reports/preview，返回 text/html; charset=utf-8，并复用 run 权限与分析完成校验。
6. formats=["html"] 改为输出结构化 HTML；formats=["pdf"] 默认使用 Chromium/Playwright 将同一份 HTML 转 PDF。
7. 保留当前 ReportLab render_structured_pdf(document) 作为 fallback，并通过 REPORT_PDF_ENGINE、REPORT_PDF_ENABLE_FALLBACK、REPORT_CHROMIUM_EXECUTABLE_PATH、REPORT_PDF_RENDER_TIMEOUT_MS 配置控制。
8. HTML 模板不得引用外部 CDN、远程字体、远程 JS；所有动态文本必须转义。
9. 先写失败测试，再实现；测试覆盖 HTML 渲染、模块省略、XSS 转义、预览接口、PDF engine fallback、接口兼容。
10. 更新 docs/API接口文档.md、docs/原型功能_API映射整合精简版.md、.env.example、README.md；如修改生产镜像，更新 Dockerfile。
11. 运行 backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\reports --basetemp .pytest-tmp。
12. 如环境具备 Chromium，生成 PDF 并用 pdftoppm 渲染 PNG 做视觉验收；如无 Chromium，说明 fallback 测试范围和缺失依赖。
13. 不提交、不推送、不合并，除非用户另行要求。
```

## 17. 最终交付物

完成后应具备：

1. `GET /runs/{run_id}/reports/preview` 可直接预览美化报告。
2. `formats=["html"]` 下载的 HTML 与预览一致。
3. `formats=["pdf"]` 默认由美化 HTML 转 PDF 输出。
4. 当前结构化 ReportLab PDF 仍可通过配置作为 fallback。
5. 缺失数据模块继续自动删除，不输出空壳。
6. 新测试覆盖核心行为，文档同步完成。
