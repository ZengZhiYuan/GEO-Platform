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
- **Chromium 主路径切换为 Playwright 自带 headless shell**（容器 smoke 实证驱动）：
  移除 `PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1` 与 `REPORT_CHROMIUM_EXECUTABLE_PATH=/usr/bin/chromium` 覆盖，
  新增 `RUN playwright install chromium-headless-shell && chown -R appuser:appuser /tmp/.cache`。
  原因见下方「上线门禁」——系统 chromium 150 在部分 Docker 内核启动即 SIGTRAP，而 Playwright headless shell
  在同环境可正常启动；`render_pdf_from_html` 在 `executable_path=None` 时自动使用该自带浏览器。
  保留系统 `chromium` apt 包仅为提供共享库（libnss3 等），镜像增量约 +116MB（仅 headless shell + ffmpeg）。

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

> 本次原始故障为容器运行时崩溃，单元测试无法等价覆盖。上线/合并前**必须**在目标镜像内执行真实
> Chromium PDF smoke，至少覆盖一次 `formats=["pdf"]` 的报告生成与下载。未通过不得发布。

### 已执行的容器 smoke 实证（Docker Desktop / WSL2，x86_64）

镜像 `geo-platform:pdf-smoke` 由当前 Dockerfile 构建成功（`fonts-wqy-microhei` 可安装、chromium 150、
gosu/runuser 降权链路正常）。实证结论：

1. **系统 `/usr/bin/chromium`（Debian trixie 150）在 Docker Desktop/WSL2 内启动即崩**：
   `BrowserType.launch: Target page, context or browser has been closed` → `signal=SIGTRAP`（退出码 133），
   与原始故障完全一致。**直接执行 chromium（不经 Playwright）同样 SIGTRAP**，证明与 PDF 代码无关。
   已逐一排除并**均无效**：本次新增的 `--disable-gpu`/`--disable-crash-reporter`/`HOME`/`XDG_*`、
   `--security-opt seccomp=unconfined`、`--cap-add=SYS_PTRACE`、`--ipc=host`、`--single-process --no-zygote`、
   `--security-opt systempaths=unconfined`。根因是系统 chromium 150 二进制与该 Docker 内核不兼容，
   非任何 launch 参数可修。
2. **Playwright 自带 headless shell（149）在同一容器内可正常启动**（`PW_BUNDLED_LAUNCH_OK`），
   即不设 `REPORT_CHROMIUM_EXECUTABLE_PATH`、由 Playwright 使用自带浏览器时 chromium 路径可用。
3. **ReportLab fallback 在容器内产出合法中文 PDF**（原始双重失败的真正修复点）：强制 `REPORT_PDF_ENGINE=reportlab`
   后 `register_fonts()` 成功注册 `wqy-microhei.ttc` 为 `GEOReportFont`（非 CID 兜底、未因 `NotoSansCJK` TTC 崩溃），
   输出 `%PDF-1.4`、46KB、`报告简介`/`整体表现`/`平台品牌得分`/`优化建议` 中文均命中。
   即原故障链「Chromium 失败 → fallback → 字体 TTFError」已变为「Chromium 失败 → fallback → 合法中文 PDF」。

> 结论：**原始双重失败已消除**（fallback 保证 PDF 产出）。Chromium 主路径在 Docker Desktop/WSL2 不可用是
> 环境级问题；生产若为真实 Linux 服务器，系统 chromium 可能正常——需在目标生产主机上再次验证。
> 若需让 Chromium 主路径在所有 Docker 环境可用，可改为 Playwright 自带 headless shell（见下方"后续可选项"）。

### 复现命令（已在本工作区验证可跑）

```bash
# 1. 构建镜像（验证 fonts-wqy-microhei 可安装）
docker build -t geo-platform:pdf-smoke .

# 2. 容器内跑真实 Chromium smoke（pytest 挂载方式）
#    - 生产镜像不含 pytest/pypdf（仅 backend/requirements.txt），运行时安装；
#    - backend/tests 被 .dockerignore 排除，运行时只读挂载；
#    - Windows/Git Bash 下必须 MSYS_NO_PATHCONV=1 + Windows 风格路径，否则挂载失效；
#    - 经镜像 ENTRYPOINT 旁路(--entrypoint sh)，先装测试依赖，再 gosu appuser 以生产用户身份运行。
MSYS_NO_PATHCONV=1 docker run --rm \
  -v "<绝对路径>/backend/tests:/app/backend/tests:ro" \
  --entrypoint sh geo-platform:pdf-smoke \
  -c 'pip install --no-cache-dir -q -i https://pypi.tuna.tsinghua.edu.cn/simple pytest pypdf && \
      gosu appuser python -m pytest -v backend/tests/geo_monitoring/reports/test_html_to_pdf_smoke.py \
      --basetemp /tmp/.cache/pytest-tmp'
```

通过判据：smoke 用例 **PASSED（非 SKIPPED）**，PDF 含中文模块标题。
⚠️ `skipif(not _chromium_available())` 会把 chromium 启动失败静默转为 SKIPPED——必须确认是 PASSED；
SKIPPED 即代表 chromium 仍无法启动（如上所述，Docker Desktop/WSL2 下系统 chromium 即此情况）。

### Chromium 主路径策略：已切换为 Playwright 自带 headless shell（已实施 + 已验证）

经容器 smoke 实证（见上），系统 chromium 150 在 Docker Desktop/WSL2 启动即 SIGTRAP，且任何 launch 参数 /
运行时选项（seccomp、SYS_PTRACE、ipc=host、single-process、systempaths）都修不了；Playwright 自带
headless shell 在同环境可正常启动。已据此切换 Dockerfile：

- 移除 `PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1` 与 `REPORT_CHROMIUM_EXECUTABLE_PATH=/usr/bin/chromium`；
- 构建期 `playwright install chromium-headless-shell`（仅 headless shell + ffmpeg，约 +116MB；未装完整 chromium 以省约 177MB）；
- `render_pdf_from_html` 在 `executable_path=None` 时自动使用自带浏览器。

**最终容器 smoke 结果**（镜像 `geo-platform:pdf-smoke`，Docker Desktop/WSL2，appuser 身份）：

- `test_html_to_pdf_smoke.py::test_render_pdf_from_html_real_chromium_produces_valid_chinese_pdf` **PASSED**
  （非 SKIPPED）——Playwright headless shell 成功把结构化 HTML 打成多页 PDF，`报告简介`/`整体表现`/
  `平台品牌得分`/`优化建议` 中文模块标题均可从 PDF 文本提取；
- ReportLab fallback 路径亦在容器内验证通过（`wqy-microhei` 注册为 `GEOReportFont`，产出合法中文 PDF）。

权衡与注意：

- 镜像增量约 +116MB；构建期需可访问 `cdn.playwright.dev`（Playwright 浏览器 CDN，非 apt/pypi 镜像）；
- 浏览器版本随 Playwright 绑定（当前 chromium-headless-shell v1228 / 149.0.7827.55）；
- 系统 `chromium` apt 包保留（仅用其共享库）；若后续要进一步瘦身，可改用 `playwright install-deps chromium-headless-shell` 替代系统 chromium 包，但需另行验证依赖完整性；
- 若目标生产为真实 Linux 服务器且系统 chromium 可正常启动，可经环境变量 `REPORT_CHROMIUM_EXECUTABLE_PATH=/usr/bin/chromium` 回退到系统 chromium（`render_pdf_from_html` 会优先使用该值）。
