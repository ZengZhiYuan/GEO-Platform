# 报告 PDF 双重失败修复：Chromium 崩溃后 ReportLab fallback 字体不兼容

- 分支：`feat/geo-report-export`
- 日期：2026-07-07
- 类型：bug 修复（线上 PDF 导出双重失败）
- 关联接口：`POST /api/geo-monitoring/runs/{run_id}/reports`（`formats=["pdf"]`）

## 问题现象

`POST /api/geo-monitoring/runs/{run_id}/reports` 生成 PDF 时默认走 Chromium/Playwright，
容器内 Chromium 启动失败：

```
BrowserType.launch: Target page, context or browser has been closed
chrome_crashpad_handler: --database is required
signal=SIGTRAP
```

随后按预期启用 ReportLab fallback，但 fallback 在注册字体时再次崩溃：

```
reportlab.pdfbase.ttfonts.TTFError:
TTC file "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc": postscript outlines are not supported
```

两条路径同时失败，导致 PDF 报告完全无法生成。

## 根因

1. **ReportLab fallback 字体不兼容**：Debian `fonts-noto-cjk` 提供的
   `NotoSansCJK-Regular.ttc` 使用 PostScript (CFF) 轮廓；`reportlab.pdfbase.ttfonts.TTFont`
   只支持 TrueType 轮廓，注册时抛 `TTFError`。原 `register_fonts()` 直接传播该异常，
   中断整个 ReportLab fallback。
2. **Chromium headless 启动不稳定**：容器内 appuser 缺少可写 `HOME` / XDG 缓存与配置目录，
   且未禁用 GPU 与 crash reporter，触发 `chrome_crashpad_handler: --database is required` 与
   `SIGTRAP`。

## 修复内容

### `backend/app/geo_monitoring/reports/pdf_style.py`

- `register_fonts()` 遍历 `_FONT_CANDIDATES` 时，若候选字体文件存在但 `TTFont` 注册失败，
  捕获 `TTFError` / `OSError`，记录 `WARNING` 日志后 `continue` 尝试下一个候选；
- 所有候选均不可用时，继续回退到 `UnicodeCIDFont("STSong-Light")`，不再因单个不兼容 TTC 中断 fallback；
- 新增模块级 `logger`。

### `backend/app/geo_monitoring/reports/html_to_pdf.py`

- Chromium launch `args` 新增 `--disable-gpu`（容器无 GPU）、`--disable-crash-reporter`
  （避免 crashpad 缺少 `--database` / 可写目录触发 `SIGTRAP`）；
- 保留既有 `--no-sandbox`、`--disable-dev-shm-usage`、`--font-render-hinting=medium`。

### `Dockerfile`

- apt 安装新增 `fonts-wqy-microhei`，提供 TrueType 轮廓的
  `/usr/share/fonts/truetype/wqy/wqy-microhei.ttc`（`_FONT_CANDIDATES` 已含此路径），
  使 ReportLab fallback 在容器内有可正确注册的 CJK 字体；
- `ENV` 新增 `HOME=/home/appuser`、`XDG_CACHE_HOME=/tmp/.cache`、`XDG_CONFIG_HOME=/tmp/.config`；
- appuser `--home-dir` 改为 `/home/appuser`，并预建 + `chown`
  `/home/appuser`、`/tmp/.cache`、`/tmp/.config`；`/app/backend/data/reports` 维持既有创建与授权。

### `backend/tests/geo_monitoring/reports/test_html_to_pdf_smoke.py`（容器 smoke 有效性修复）

- 新增 `_chromium_executable_path()`：读取 `REPORT_CHROMIUM_EXECUTABLE_PATH`，并在探测 `_chromium_available()`
  与真实渲染 `render_pdf_from_html(...)` 调用中透传 `executable_path`。
- 必要性：生产镜像 `PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1`，无 Playwright 自带浏览器，只有系统 `/usr/bin/chromium`；
  修复前 smoke 即使在容器里跑，也不会使用 `/usr/bin/chromium`，无法证明本次修复的目标路径。本地未配置该变量时回退 `None`，
  仍使用 Playwright 自带浏览器，行为与之前一致（本机 smoke 仍通过）。

## 测试

新增（`backend/.venv`）：

- `backend/tests/geo_monitoring/reports/test_pdf_style_fonts.py`
  - 不兼容 TTC（`TTFError`）注册失败时跳过并回退 `STSong-Light`，不抛异常；
  - 多候选场景下逐个尝试，全部失败才回退 CID；
  - `OSError` 同样按不兼容处理。
- `backend/tests/geo_monitoring/reports/test_html_to_pdf_launch_args.py`
  - 锁定 Chromium 启动参数包含 `--no-sandbox`、`--disable-dev-shm-usage`、`--disable-gpu`、
    `--disable-crash-reporter`、`--font-render-hinting=medium`；
  - 锁定 smoke 的 `_chromium_executable_path()` 在配置 `REPORT_CHROMIUM_EXECUTABLE_PATH` 时返回系统
    Chromium 路径、未配置时回退 `None`，保证容器 smoke 验证的是 `/usr/bin/chromium`。

保留并验证既有 fallback 行为（未改动）：

- `backend/tests/geo_monitoring/reports/test_html_to_pdf_engine.py`
- `backend/tests/geo_monitoring/reports/test_api.py`

验收命令：

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\reports\test_html_to_pdf_engine.py
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\reports\test_api.py
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\reports\test_pdf_style_fonts.py
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\reports\test_html_to_pdf_launch_args.py
```

## 文档影响范围

- `docs/API接口文档.md`：**无变更**，接口契约（路径、入参 `formats`、响应结构、错误码）未变，按规范不在功能分支直接修改总文档。
- `docs/原型功能_API映射整合精简版.md`：**无变更**，未触及原型页面覆盖关系。
- `docs/API测试文档.md`：**无新增接口**，本次仅新增单元/回归测试，无需追加 API 级联调条目。
- `docs/采集任务生命周期说明.md`：**无影响**。
- `.env.example`：**无变更**，未引入新环境变量（`REPORT_PDF_ENGINE`、`REPORT_PDF_ENABLE_FALLBACK`、`REPORT_CHROMIUM_EXECUTABLE_PATH` 均为既有配置）。
- README / Docker / 部署说明：Dockerfile 内部新增 `fonts-wqy-microhei` 与 Chromium 可写运行目录，
  属于镜像内部稳定性增强，不改变部署步骤；如部署文档单独列出镜像内字体清单，可在 `main` 集成时同步一句说明。

## 备注

- 该修复仅提升 PDF 生成鲁棒性，不改变确定性指标口径，不涉及 LLM 生成或第三方采集链路。
- 单元测试只能证明 launch 参数与 fallback 逻辑正确，**不能证明目标 Linux 镜像内 `/usr/bin/chromium`
  一定不再 SIGTRAP**——原始故障发生在容器运行时，必须以下方容器 smoke 作为上线实证。

## 上线门禁（容器 Chromium smoke，必须通过）

> 本次原始故障为容器运行时崩溃，单元测试无法等价覆盖。上线/合并前**必须**在目标 Linux 镜像内执行真实
> Chromium PDF smoke，至少覆盖一次 `formats=["pdf"]` 的报告生成与下载。未通过不得发布。

前置：宿主机 Docker daemon 可用、目标 apt 源可安装 `fonts-wqy-microhei`。

```bash
# 1. 构建当前 Dockerfile（同时验证 fonts-wqy-microhei 可安装）
docker build -t geo-platform:pdf-smoke .

# 2. 容器内跑真实 Chromium smoke
#    关键点：
#    - backend/tests 被 .dockerignore 排除（生产镜像不含测试），运行时只读挂载进来；
#    - 镜像 ENV 已设 REPORT_CHROMIUM_EXECUTABLE_PATH=/usr/bin/chromium、HOME、XDG_CACHE_HOME、XDG_CONFIG_HOME，
#      smoke 的 _chromium_executable_path() 会据此使用系统 Chromium（本次修复目标路径）；
#    - /app 非 appuser 可写，故把 pytest cache/basetemp 指向已授权可写的 /tmp/.cache。
docker run --rm \
  -v "$PWD/backend/tests:/app/backend/tests:ro" \
  geo-platform:pdf-smoke \
  python -m pytest -v backend/tests/geo_monitoring/reports/test_html_to_pdf_smoke.py \
    -o cache_dir=/tmp/.cache/pytest --basetemp /tmp/.cache/pytest-tmp
```

通过判据：smoke 用例非 skip 且 PASSED，PDF 含中文模块标题（`报告简介`/`整体表现`/`平台品牌得分`/`优化建议`）。

等价替代：起一个 API 容器后直接打真实接口（验证整条主路径，含报告落库与下载）：

```bash
docker run -d --name geo-pdf-smoke -p 8000:8000 geo-platform:pdf-smoke
# 创建项目/品牌/Prompt/Run 并分析完成后：
curl -sS -X POST http://127.0.0.1:8000/api/geo-monitoring/runs/<run_id>/reports -d '{"formats":["pdf"]}' \
  -H 'Content-Type: application/json'
# 下载返回的 report_id，确认 content-type=application/pdf 且以 %PDF 开头
curl -sS -o report.pdf http://127.0.0.1:8000/api/geo-monitoring/reports/<report_id>/download
docker rm -f geo-pdf-smoke
```

> 本变更工作区 Docker daemon 未运行，无法在此产出容器 smoke 实证；上述命令为上线前必须由具备 Docker
> 环境的 CI 或人工执行，证据归档后方可合并/发布。
