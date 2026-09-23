# 周报实时重生成与交互式 HTML 报告 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在保持历史 PDF 周报可访问、普通生成幂等和现有报告中心兼容的前提下，实现强制按请求周期重新取数并生成连续版本的 HTML 周报，同时让第 1.2 节支持指标、核心词、平台筛选及悬停明细，并确保所有指标基于排除品牌导向问题后的数据计算。

**Architecture:** API 接收请求时完成周期范围解析、生成序号分配和数据范围冻结；Worker 只消费已冻结的范围，按报告自身的“新鲜生成”或“历史重放”语义生成产物。指标层统一负责过滤品牌导向问题及确定性计算，报告层仅组合预计算的筛选维度数据；HTML 模板只负责交互展示，不在浏览器端重新计算指标。历史 PDF 使用原渲染路径，新生成的 `competitive_periodic_v2` 周报使用自包含 HTML。

**Tech Stack:** FastAPI、Pydantic、SQLAlchemy 2.0、Alembic、Dramatiq、Jinja2、WeasyPrint、原生 JavaScript/SVG、Pytest、Playwright（可选浏览器交互冒烟）。

**Spec:** `docs/superpowers/plans/2026-09-17-periodic-html-report-fresh-regeneration.md`

---

## 0. 执行约束与完成判定

- [ ] 开始实施前执行：

  ```powershell
  git branch --show-current
  git status --short
  codegraph status
  ```

- [ ] 保护工作树中已有改动，只修改本计划列出的文件；发现重叠改动时先重新读取并做最小合并。
- [ ] 后端 Python、Pytest、Alembic 命令统一使用 `backend\.venv\Scripts\` 下的显式可执行文件。
- [ ] 所有新增行为按 Red-Green TDD 实施：先看到目标测试因行为缺失而失败，再写最小实现并看到测试通过。
- [ ] 未经用户明确授权，不创建或切换分支，不执行 `git commit`、`git push` 或创建 PR。每个任务尾部列出的提交命令仅作为授权后的检查点。
- [ ] 新生成 HTML 必须自包含：不得引用 CDN、外部字体、远程脚本或运行时数据接口。
- [ ] 浏览器端只切换后端预计算数据，不允许使用 JavaScript 重算业务指标。
- [ ] 新增报告失败不得破坏同周期旧版本；并发强制生成不得产生重复 `generation_no`。
- [ ] 完成判定以专项测试、完整监测域回归、迁移检查、HTML 静态安全检查、CodeGraph 同步和最终 diff 审查全部通过为准。

## 1. 先固化报告格式与版本唯一性契约

**Files:**

- Modify: `backend/app/geo_monitoring/reports/template_registry.py`
- Modify: `backend/app/geo_monitoring/reports/storage.py`
- Create: `backend/alembic/versions/20260917_0063_geo_monitoring_periodic_html.py`
- Modify: `backend/tests/geo_monitoring/reports/test_template_registry.py`
- Modify: `backend/tests/geo_monitoring/reports/test_report_model_migration.py`
- Modify: `backend/tests/test_migration_baseline.py`

**Interfaces:**

```python
from typing import Literal


def preferred_periodic_format(
    template_code: str,
) -> Literal["pdf", "html"]:
    """返回模板新建周期报告时的首选产物格式。"""
```

模型和数据库契约：

```text
competitive_periodic_v2 + weekly + pdf   合法，用于历史报告和历史重放
competitive_periodic_v2 + weekly + html  合法，用于新生成报告
structured + weekly/monthly + pdf         保持现状
周期报告版本唯一键：
  project_id, report_type, period_start, period_end,
  template_code, generation_no
```

### 1.1 写失败测试

- [ ] 在 `test_template_registry.py` 增加以下用例：
  - `preferred_periodic_format("competitive_periodic_v2") == "html"`。
  - `preferred_periodic_format("structured") == "pdf"`。
  - V2 周报的 `html` 与历史 `pdf` 均通过校验。
  - V2 月报、未知模板和不支持格式仍被拒绝。
- [ ] 在 `test_report_model_migration.py` 增加以下用例：
  - 格式检查约束允许 V2 HTML 周报。
  - 同一逻辑周期不能用不同 `format` 复用同一 `generation_no`。
  - 同一逻辑周期允许 `generation_no=1` 和 `generation_no=2` 分别为 PDF、HTML。
- [ ] 在 `test_migration_baseline.py` 增加 `geo_monitoring_0063` 位于单一 head 链上的断言。

### 1.2 运行测试并确认失败原因

- [ ] 运行：

  ```powershell
  backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\reports\test_template_registry.py backend\tests\geo_monitoring\reports\test_report_model_migration.py backend\tests\test_migration_baseline.py
  ```

- [ ] 确认失败来自“HTML 尚未允许、首选格式函数尚不存在或唯一键仍包含 format”，而不是 fixture、导入或环境错误。

### 1.3 实现模板与迁移

- [ ] 在 `template_registry.py` 中新增 `preferred_periodic_format`，并让 `validate_template_for_report`：
  - 保留 V2 历史 PDF 的合法性。
  - 接受 V2 新 HTML 周报。
  - 不扩大 V2 到月报或其他报告类型。
- [ ] 在 `GeoReport.__table_args__` 中把周期版本唯一约束调整为不含 `format` 的逻辑键。
- [ ] 创建 Alembic `geo_monitoring_0063`，`down_revision="geo_monitoring_0062"`：
  - 删除旧版本唯一约束。
  - 更新报告类型/格式检查约束以允许 V2 HTML。
  - 创建新的逻辑版本唯一约束。
  - downgrade 精确恢复原约束。
- [ ] 迁移不得修改已有报告的 `format`、`generation_no`、路径或状态。

### 1.4 验证任务 1

- [ ] 重新运行 1.2 的测试并确认通过。
- [ ] 运行迁移静态检查：

  ```powershell
  backend\.venv\Scripts\alembic.exe -c backend\alembic.ini heads
  backend\.venv\Scripts\alembic.exe -c backend\alembic.ini upgrade head --sql
  ```

- [ ] 确认 Alembic 只有 `geo_monitoring_0063` 一个 head，生成 SQL 不包含数据清空或无关表变更。

### 1.5 授权后的提交检查点

- [ ] 仅在用户已明确授权提交时执行：

  ```powershell
  git add backend/app/geo_monitoring/reports/template_registry.py backend/app/geo_monitoring/reports/storage.py backend/alembic/versions/20260917_0063_geo_monitoring_periodic_html.py backend/tests/geo_monitoring/reports/test_template_registry.py backend/tests/geo_monitoring/reports/test_report_model_migration.py backend/tests/test_migration_baseline.py
  git commit -m "feat(reports): allow versioned html periodic reports"
  ```

## 2. 实现 force_regenerate 的新鲜范围冻结与连续版本分配

**Endpoint:** `POST /api/geo-monitoring/projects/{project_id}/reports/periodic`

**Files:**

- Modify: `backend/app/geo_monitoring/reports/periodic_service.py`
- Modify: `backend/app/geo_monitoring/reports/competitive_periodic_scope.py`
- Modify: `backend/app/geo_monitoring/reports/storage.py`
- Modify: `backend/tests/geo_monitoring/reports/test_periodic_report_regeneration.py`
- Modify: `backend/tests/geo_monitoring/reports/test_competitive_periodic_scope.py`
- Modify: `backend/tests/geo_monitoring/reports/test_api.py`

**Interfaces:**

```python
FRESH_SCOPE_SCHEMA_VERSION = 4
FRESH_SCOPE_ORIGIN = "fresh_period_request"


def build_fresh_periodic_scope_snapshot(
    db: Session,
    *,
    project_id: int,
    period_start: date,
    period_end: date,
    timezone: str,
    template_code: str,
) -> dict[str, object]:
    """在请求受理时解析并冻结本期、对比期及指标口径。"""


def allocate_periodic_generation(
    db: Session,
    *,
    project_id: int,
    report_type: str,
    period_start: date,
    period_end: date,
    template_code: str,
) -> tuple[int, int | None]:
    """返回下一个 generation_no 和审计用的最新报告 ID。"""
```

范围快照 v4 至少包含：

```text
schema_version=4
scope_origin=fresh_period_request
scope_materialized=true
current_run_ids
comparison_run_ids
prompt_ids / prompt_set_version
platform_codes
period_start / period_end / timezone
comparison_period_start / comparison_period_end
metric_definition_fingerprint
brand_comparison_snapshot
```

### 2.1 写失败测试：force 语义

- [ ] 在 `test_periodic_report_regeneration.py` 增加参数化用例，验证最新版本分别为 `pending`、`generating`、`failed`、`completed`、`deleted` 时，`force_regenerate=true` 每次都创建新行。
- [ ] 验证第一次生成使用 `generation_no=1` 且名称无后缀；后续为 `(2).html`、`(3).html`，数字位于扩展名前。
- [ ] 验证后缀按同一项目、报告类型、周期和模板的逻辑版本计算，不因 PDF/HTML 格式切换重置。
- [ ] 验证 `source_report_id` 与 `supersedes_report_id` 只指向受理时的最新版本，用于审计，不作为数据复制来源。
- [ ] 验证新报告不复制以下父报告字段：
  - `data_scope_snapshot`。
  - `report_work_citation_history_snapshot` 及 hash。
  - 所有 `report_llm_*` 字段。
- [ ] 验证 force 请求无可用指标数据时返回既有 `no_data` 语义，不创建伪造的空报告。
- [ ] 验证 `force_regenerate=false` 仍返回已有逻辑版本，不新增报告。
- [ ] 验证创建结果语义：无历史版本为 `created`，有历史版本的 force 创建为 `regenerated`。

### 2.2 写失败测试：范围冻结与并发

- [ ] 在 `test_competitive_periodic_scope.py` 增加 v4 快照 round-trip、校验失败和旧 v2/v3 兼容测试。
- [ ] 验证 API 受理后新增的 Run 不会进入已排队报告，证明范围是在请求阶段冻结，而不是 Worker 执行时重查。
- [ ] 增加双会话并发测试：同一周期两个 force 请求得到不同且连续的 `generation_no`，数据库无唯一键错误泄漏到 API。
- [ ] 在 SQLite 不支持目标行锁的测试环境中，使用唯一约束冲突重试覆盖兜底路径；在支持 `FOR UPDATE` 的方言中验证项目行锁语句被使用。
- [ ] 在 `test_api.py` 验证请求和响应 envelope、状态码以及既有鉴权/租户边界保持不变。

### 2.3 运行测试并确认失败原因

- [ ] 运行：

  ```powershell
  backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\reports\test_periodic_report_regeneration.py backend\tests\geo_monitoring\reports\test_competitive_periodic_scope.py backend\tests\geo_monitoring\reports\test_api.py
  ```

- [ ] 确认失败体现当前实现仍要求可复用的已完成 PDF、复制旧快照或无法分配 HTML 连续版本。

### 2.4 实现请求时冻结

- [ ] 在 `competitive_periodic_scope.py` 添加 v4 构建、解析与校验函数，复用现有周期解析、Run/Prompt/平台范围和指标 fingerprint 逻辑。
- [ ] 快照中保存有序去重的 ID/code；序列化结果必须稳定，便于 hash、重试和测试断言。
- [ ] `periodic_service.py` 对 V2 请求执行以下顺序：
  1. 校验项目、模板、周期和权限。
  2. 在短事务中锁定项目行或进入唯一冲突重试保护。
  3. 查询同一逻辑键的最新版本并分配 `max(generation_no)+1`。
  4. 使用请求参数解析新鲜数据范围并写入 v4 快照。
  5. 依据模板首选格式创建 HTML 报告行并提交。
  6. 事务提交后再投递 Worker，避免 broker 调用位于数据库事务内。
- [ ] `force_regenerate=false` 保留现有幂等查找；`force_regenerate=true` 不因任何历史状态返回旧行。
- [ ] 并发冲突只重试版本分配和插入所需的短事务，不重复触发 Worker，不吞掉非唯一约束异常。
- [ ] 新命名统一由一个 helper 生成，保证 `(N)` 使用 ASCII 括号并置于 `.html` 前。

### 2.5 修正列表的 latest 分区

- [ ] 在 `storage.py` 中让 `version_scope=latest` 的窗口分区排除 `format`，确保历史 PDF 与新 HTML 属于同一版本链。
- [ ] 保留 `version_scope=all` 的完整历史，并继续返回每条记录自身的真实格式和下载信息。

### 2.6 验证任务 2

- [ ] 重新运行 2.3 的测试并确认通过。
- [ ] 单独重复并发测试至少 10 次，排除偶发重复版本：

  ```powershell
  backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\reports\test_periodic_report_regeneration.py -k concurrent --count=10
  ```

- [ ] 如果项目未安装 `pytest-repeat`，改用 PowerShell 循环执行同一测试，不为此引入新依赖。

### 2.7 授权后的提交检查点

- [ ] 仅在用户已明确授权提交时执行：

  ```powershell
  git add backend/app/geo_monitoring/reports/periodic_service.py backend/app/geo_monitoring/reports/competitive_periodic_scope.py backend/app/geo_monitoring/reports/storage.py backend/tests/geo_monitoring/reports/test_periodic_report_regeneration.py backend/tests/geo_monitoring/reports/test_competitive_periodic_scope.py backend/tests/geo_monitoring/reports/test_api.py
  git commit -m "feat(reports): regenerate weekly reports from fresh frozen scope"
  ```

## 3. 在指标层实现排除品牌导向问题的多维趋势聚合

**Files:**

- Modify: `backend/app/geo_monitoring/services/metric_engine.py`
- Modify: `backend/app/geo_monitoring/analysis/comprehensive_rankings.py`（仅在现有公共接口不足时做最小导出调整）
- Create: `backend/app/geo_monitoring/reports/report_trend_dataset.py`
- Modify: `backend/tests/geo_monitoring/test_metric_engine.py`
- Create: `backend/tests/geo_monitoring/reports/test_report_trend_dataset.py`

**Interfaces:**

```python
MetricGroupDimension = Literal["core_keyword_id", "platform_code"]


def aggregate_brand_metrics_by_day_filters(
    db: Session,
    scope: ObservationScope,
    metric_codes: Sequence[str],
    *,
    group_by: Sequence[MetricGroupDimension],
) -> dict[tuple[object, ...], list[DailyBrandMetric]]:
    """按指定维度批量聚合，统一排除品牌导向问题。"""


@dataclass(frozen=True)
class ReportTrendFilterGroup:
    value: str
    label: str
    prompt_ids: tuple[int, ...]


def build_report_trend_dataset(
    db: Session,
    scope: ObservationScope,
    *,
    metric_codes: tuple[str, ...],
    core_keyword_groups: tuple[ReportTrendFilterGroup, ...],
    platform_codes: tuple[str, ...],
    timezone: str,
) -> dict[str, object]:
    """生成前端可直接切换的全部筛选组合和元数据。"""
```

指标集合固定为：

```text
mention_rate
top1_rate
top3_rate
top10_rate
share_of_voice
average_rank
rank_score
comprehensive_rank
```

筛选组合固定覆盖：

```text
全部核心词 × 全部平台
单个核心词 × 全部平台
全部核心词 × 单个平台
单个核心词 × 单个平台
```

### 3.1 写失败测试：有机数据池

- [ ] 在 `test_metric_engine.py` 构造同日、同平台、同 Prompt 集的品牌导向和非品牌导向样本，验证所有八项指标只使用 `contains_brand=false` 的 Prompt/回答。
- [ ] 对比率指标验证 numerator、denominator 和 decimal 字符串与数据大盘同口径。
- [ ] 验证无分母时返回 `null`，不得输出 `0`。
- [ ] 验证 `average_rank` 无有效排名时为 `null`，不得把未提及品牌当作零名次。
- [ ] 验证 excluded count 被单独统计，可用于 tooltip，但不进入业务指标分母。
- [ ] 使用查询计数器断言查询次数由固定聚合阶段决定，不随核心词数 × 平台数 × 指标数 × 日期数线性增长。

### 3.2 写失败测试：趋势数据集

- [ ] 在 `test_report_trend_dataset.py` 验证四类筛选组合完整生成，且没有静默截断核心词或平台。
- [ ] 验证每个点包含：日期、展示值、原始数值、numerator、denominator、organic_answer_count、excluded_brand_directed_count、本期/对比期标记。
- [ ] 验证缺失日期保留为 `null` 点，使折线断开而不是补零。
- [ ] 验证 `comprehensive_rank` 使用 `metric_sort_key` 和 `assign_competition_ranks` 对目标品牌及冻结竞品集合排名，平分名次符合 `1, 1, 3`。
- [ ] 验证排名类指标携带 `axis_reversed=true`，其他指标为 false。
- [ ] 验证筛选 label 使用快照中的核心词和平台显示名，value 使用稳定 ID/code，不把显示名当主键。

### 3.3 运行测试并确认失败原因

- [ ] 运行：

  ```powershell
  backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_metric_engine.py backend\tests\geo_monitoring\reports\test_report_trend_dataset.py
  ```

- [ ] 确认失败来自缺少分组聚合、完整筛选组合或综合排名序列，而不是测试数据未进入同一 scope。

### 3.4 实现批量指标聚合

- [ ] 在 `metric_engine.py` 扩展现有确定性指标计算，不复制已有公式。
- [ ] 将 `contains_brand=true` 的排除条件放在形成统一有机 observation pool 的最早阶段，确保八项指标及其分母共享同一过滤口径。
- [ ] 通过四次固定形状的分组聚合获取：
  - 无额外维度。
  - `core_keyword_id`。
  - `platform_code`。
  - `core_keyword_id + platform_code`。
- [ ] 对 current 和 comparison 使用同一冻结 Prompt 集版本；不得在对比期按文本重新匹配 Prompt。
- [ ] 保留原 `aggregate_brand_metrics_by_day` 的兼容行为，必要时让它委托新实现的无额外维度分支。

### 3.5 实现报告趋势数据集

- [ ] 在 `report_trend_dataset.py` 仅做以下职责：
  - 将核心词映射到冻结 Prompt ID 集。
  - 调用指标层四类批量聚合。
  - 组装指标、筛选项、单位、精度、轴方向和 tooltip 元数据。
  - 调用现有综合排名排序 helper 生成 `comprehensive_rank`。
- [ ] 不在该模块内复刻指标公式、查询未冻结 Run 或按报告模板改变指标口径。
- [ ] 对数据排序使用稳定键：日期、核心词 value、平台 code、品牌 ID，保证相同快照重试生成字节级稳定的 JSON 顺序。

### 3.6 验证任务 3

- [ ] 重新运行 3.3 的测试并确认通过。
- [ ] 运行现有综合排名回归测试，防止公共 helper 调整改变大盘排名：

  ```powershell
  backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring -k "comprehensive_rank or metric_engine"
  ```

### 3.7 授权后的提交检查点

- [ ] 仅在用户已明确授权提交时执行：

  ```powershell
  git add backend/app/geo_monitoring/services/metric_engine.py backend/app/geo_monitoring/analysis/comprehensive_rankings.py backend/app/geo_monitoring/reports/report_trend_dataset.py backend/tests/geo_monitoring/test_metric_engine.py backend/tests/geo_monitoring/reports/test_report_trend_dataset.py
  git commit -m "feat(reports): add organic filtered trend dataset"
  ```

## 4. 将第 1.2 节改为自包含交互式 HTML 趋势图

**Files:**

- Modify: `backend/app/geo_monitoring/reports/competitive_periodic_context.py`
- Modify: `backend/app/geo_monitoring/templates/report/competitive_periodic_v2.html.j2`
- Modify: `backend/tests/geo_monitoring/reports/test_competitive_periodic_context.py`
- Modify: `backend/tests/geo_monitoring/reports/test_competitive_periodic_html.py`
- Create: `backend/tests/geo_monitoring/reports/test_competitive_periodic_html_interaction.py`

**Context contract:**

```python
context["trend_interactive"] = {
    "metrics": list[dict[str, object]],
    "core_keywords": list[dict[str, str]],
    "platforms": list[dict[str, str]],
    "series_by_filter": dict[str, object],
    "default_selection": {
        "metric": "mention_rate",
        "core_keyword": "all",
        "platform": "all",
    },
}
```

### 4.1 写失败测试：上下文与静态 HTML

- [ ] 在 `test_competitive_periodic_context.py` 验证上下文调用 `build_report_trend_dataset`，并移除模板对静态 `trend_series.svg | safe` 的依赖。
- [ ] 在 `test_competitive_periodic_html.py` 渲染含特殊字符的核心词、平台名和品牌名，验证 Jinja `tojson` 正确转义，无法闭合 script 标签或注入 HTML。
- [ ] 验证产物包含三个筛选控件：指标、核心词、平台。
- [ ] 验证八项指标均可选择，但一次只显示一个指标，避免不同单位共轴。
- [ ] 验证产物不包含 `http://`、`https://`、CDN、`fetch(`、`XMLHttpRequest`、外部字体或远程图片引用。
- [ ] 验证无 JavaScript 环境仍展示默认指标的数据表或摘要，报告内容不为空白。
- [ ] 验证 HTML 中不含模板调试对象、数据库 ID 之外的敏感字段、LLM 密钥或内部存储绝对路径。

### 4.2 写失败测试：浏览器交互

- [ ] 在 `test_competitive_periodic_html_interaction.py` 使用 `sync_playwright` 打开本地生成 HTML，验证：
  - 切换指标会更新标题、单位、Y 轴方向和折线数据。
  - 切换核心词和平台会选择对应预计算组合。
  - 鼠标移动到数据点会显示日期、数值、numerator/denominator、有机回答数和已排除品牌导向数。
  - `null` 点不生成可悬停圆点，折线在该处断开。
  - 排名类指标 Y 轴反向，数值 1 位于视觉上方。
- [ ] 当环境无 Playwright 或 Chromium 时仅跳过真实浏览器冒烟；静态 HTML 测试必须始终执行，不得整体跳过 HTML 契约。

### 4.3 运行测试并确认失败原因

- [ ] 运行：

  ```powershell
  backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\reports\test_competitive_periodic_context.py backend\tests\geo_monitoring\reports\test_competitive_periodic_html.py backend\tests\geo_monitoring\reports\test_competitive_periodic_html_interaction.py
  ```

- [ ] 确认失败来自第 1.2 节仍为静态 SVG 或缺少筛选数据，而不是 Jinja fixture 缺少通用字段。

### 4.4 实现交互模板

- [ ] 在 context builder 中调用趋势数据集 builder，将完整数据挂载到 `trend_interactive`。
- [ ] 模板使用 `tojson` 写入一个 `<script type="application/json">` 数据节点，避免字符串拼接和未转义变量进入可执行 JavaScript。
- [ ] 使用原生 JavaScript 和内联 SVG 实现：
  - 三个 `<select>` 控件。
  - 当前期与对比期图例。
  - 响应式坐标轴和折线。
  - 键盘可聚焦的数据点。
  - 鼠标及键盘 tooltip。
  - 空数据和部分日期缺失状态。
- [ ] tooltip 文案明确区分：统计分子/分母、有机回答数、排除的品牌导向回答数、本期/对比期。
- [ ] 指标展示格式由后端元数据决定：百分比、分数、平均名次、综合名次分别使用正确精度和单位。
- [ ] 保留 print CSS；打印时固定为默认筛选组合并显示筛选条件说明，避免打印控件遮挡内容。

### 4.5 验证任务 4

- [ ] 重新运行 4.3 的测试并确认通过；真实浏览器冒烟如被跳过，记录明确的跳过原因。
- [ ] 使用测试生成的 HTML 做文本安全扫描：

  ```powershell
  rg -n "https?://|fetch\(|XMLHttpRequest|<script[^>]+src=|@import" .pytest-tmp
  ```

- [ ] 预期没有来自报告产物的匹配；测试框架自身文件匹配不计入报告结论。

### 4.6 授权后的提交检查点

- [ ] 仅在用户已明确授权提交时执行：

  ```powershell
  git add backend/app/geo_monitoring/reports/competitive_periodic_context.py backend/app/geo_monitoring/templates/report/competitive_periodic_v2.html.j2 backend/tests/geo_monitoring/reports/test_competitive_periodic_context.py backend/tests/geo_monitoring/reports/test_competitive_periodic_html.py backend/tests/geo_monitoring/reports/test_competitive_periodic_html_interaction.py
  git commit -m "feat(reports): add interactive trend filters to html report"
  ```

## 5. 打通 Worker 的新鲜生成、稳定重试和历史 PDF 兼容

**Files:**

- Modify: `backend/app/geo_monitoring/reports/storage.py`
- Modify: `backend/app/worker/actors/report.py`（仅在任务参数或错误映射确有需要时修改）
- Modify: `backend/tests/geo_monitoring/reports/test_report_generation_oss.py`
- Modify: `backend/tests/geo_monitoring/reports/test_competitive_periodic_pdf.py`
- Modify: `backend/tests/geo_monitoring/reports/test_periodic_report_regeneration.py`

**Worker semantic split:**

```text
fresh_period_request v4
  使用报告自身冻结的 v4 scope
  缺少作品引用历史快照时，从自身 scope 构建并冻结
  不继承父报告 LLM 结果，首次执行生成并持久化自身结果
  重试复用自身已持久化快照和 LLM 结果

legacy replay v2/v3
  保持历史 supersedes/copy 语义
  缺少必需历史快照时维持既有 40923
  继续允许渲染历史 PDF
```

### 5.1 写失败测试

- [ ] 在 `test_report_generation_oss.py` 增加 V2 HTML 生成测试，验证 UTF-8 bytes、`.html` 对象键、`text/html; charset=utf-8` 元数据和成功状态。
- [ ] 验证 fresh child 缺少作品引用历史快照时，会基于自身 v4 scope 创建快照，而不是因 `supersedes_report_id` 返回 40923。
- [ ] 验证 legacy child 缺少必需快照时仍返回现有 40923，不放松历史重放保护。
- [ ] 验证 fresh child 不读取父报告 `report_llm_*`；Worker 首次成功后，重试复用子报告自身已持久化的 LLM 结果。
- [ ] 验证 Worker 重试期间新增 Run、Prompt 或回答不会改变最终上下文和趋势数据。
- [ ] 验证 HTML 上传失败、渲染失败或 LLM 失败只将新报告置为 `failed`，旧完成版本仍可下载。
- [ ] 在 `test_competitive_periodic_pdf.py` 保留历史 V2 PDF 渲染回归，证明迁移后旧报告仍可重试或重新读取。

### 5.2 运行测试并确认失败原因

- [ ] 运行：

  ```powershell
  backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\reports\test_report_generation_oss.py backend\tests\geo_monitoring\reports\test_competitive_periodic_pdf.py backend\tests\geo_monitoring\reports\test_periodic_report_regeneration.py
  ```

- [ ] 确认失败来自 renderer 始终走 PDF、fresh child 被误判为 legacy replay 或继承父 LLM 数据。

### 5.3 实现 Worker 分流

- [ ] 在 `_render_competitive_periodic_content` 中先解析报告自身 scope，再根据 `scope_origin` 分流，不再以 `supersedes_report_id is not None` 单独判断数据继承语义。
- [ ] V2 HTML：渲染 Jinja 后直接编码为 UTF-8 bytes，不调用 WeasyPrint。
- [ ] 历史 V2 PDF：继续把同一 HTML 上下文交给现有 PDF renderer，确保旧 `format=pdf` 行可用。
- [ ] `_ensure_report_work_citation_history_snapshot`：
  - fresh v4 缺失时根据自身冻结 scope 构建并保存。
  - legacy replay 缺失时维持 40923。
- [ ] `_ensure_competitive_report_llm_result`：
  - fresh v4 只使用报告自身字段；首次生成后持久化，重试复用。
  - legacy replay 保持旧复制结果兼容。
- [ ] 对象存储 path、媒体类型和文件名从报告自身 `format` 推导，不能根据模板硬编码 PDF。
- [ ] 不把 HTML 文本、完整趋势 JSON 或 LLM 原文写入普通日志。

### 5.4 验证任务 5

- [ ] 重新运行 5.2 的测试并确认通过。
- [ ] 运行 Worker 相关回归：

  ```powershell
  backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring -k "report and (worker or generation or oss or periodic)"
  ```

### 5.5 授权后的提交检查点

- [ ] 仅在用户已明确授权提交时执行：

  ```powershell
  git add backend/app/geo_monitoring/reports/storage.py backend/app/worker/actors/report.py backend/tests/geo_monitoring/reports/test_report_generation_oss.py backend/tests/geo_monitoring/reports/test_competitive_periodic_pdf.py backend/tests/geo_monitoring/reports/test_periodic_report_regeneration.py
  git commit -m "feat(reports): render fresh periodic reports as self contained html"
  ```

## 6. 完成预览、下载和报告中心的 HTML 契约

**Files:**

- Modify: `backend/app/geo_monitoring/api/reports.py`
- Modify: `backend/app/geo_monitoring/reports/storage.py`
- Modify: `backend/tests/geo_monitoring/reports/test_report_preview_api.py`
- Modify: `backend/tests/geo_monitoring/reports/test_report_center_api.py`
- Modify: `backend/tests/geo_monitoring/reports/test_api.py`

**HTTP contract:**

```text
预览 HTML：Content-Type: text/html; charset=utf-8
下载 HTML：Content-Type: text/html; charset=utf-8
下载响应：Content-Disposition: attachment; filename="report.html"
预览响应：Content-Disposition 不强制 attachment
缓存：Cache-Control: no-store
类型保护：X-Content-Type-Options: nosniff
```

预览 CSP：

```text
default-src 'none';
img-src data:;
style-src 'unsafe-inline';
script-src 'unsafe-inline';
connect-src 'none';
font-src 'none';
base-uri 'none';
form-action 'none';
frame-ancestors 'self'
```

### 6.1 写失败测试

- [ ] 在 `test_report_preview_api.py` 验证 HTML 预览返回正确媒体类型、CSP、`no-store` 和 `nosniff`，并保留内联交互脚本可执行所需的最小 CSP。
- [ ] 验证 PDF 预览和下载原响应头不回归。
- [ ] 在 `test_report_center_api.py` 验证：
  - `version_scope=latest` 只返回跨格式的最高 generation。
  - `version_scope=all` 按 generation 降序返回 PDF/HTML 全历史。
  - HTML 行返回真实格式、名称、状态、生成序号、预览和下载能力。
- [ ] 在 `test_api.py` 验证同项目权限、租户隔离和删除状态规则对 HTML 与 PDF 一致。
- [ ] 验证下载 HTML 强制 attachment，避免下载端点直接作为站内活动页面执行。

### 6.2 运行测试并确认失败原因

- [ ] 运行：

  ```powershell
  backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\reports\test_report_preview_api.py backend\tests\geo_monitoring\reports\test_report_center_api.py backend\tests\geo_monitoring\reports\test_api.py
  ```

- [ ] 确认失败来自媒体类型、响应头或 latest 分区，而不是测试用户缺少项目权限。

### 6.3 实现 API 契约

- [ ] 下载和预览根据持久化的 `report.format` 决定媒体类型，不信任查询参数或文件扩展名。
- [ ] HTML 预览添加上述 CSP、`Cache-Control` 和 `X-Content-Type-Options`。
- [ ] HTML 下载使用 attachment；文件名通过现有安全编码 helper 输出，禁止 CR/LF 响应头注入。
- [ ] 不新增绕过对象存储鉴权的公开 URL；继续由现有授权端点读取或签发受控访问。
- [ ] 保持普通 JSON API 的 `{code, message, data}` envelope 不变；二进制/HTML 文件响应沿用当前例外。

### 6.4 验证任务 6

- [ ] 重新运行 6.2 的测试并确认通过。
- [ ] 运行报告 API 全集：

  ```powershell
  backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\reports -k "api or preview or center or download"
  ```

### 6.5 授权后的提交检查点

- [ ] 仅在用户已明确授权提交时执行：

  ```powershell
  git add backend/app/geo_monitoring/api/reports.py backend/app/geo_monitoring/reports/storage.py backend/tests/geo_monitoring/reports/test_report_preview_api.py backend/tests/geo_monitoring/reports/test_report_center_api.py backend/tests/geo_monitoring/reports/test_api.py
  git commit -m "feat(reports): expose secure html preview and download"
  ```

## 7. 补齐监测侧变更记录和验收文档

**Files:**

- Create: `docs/change-notes/periodic-html-report-fresh-regeneration.md`
- Modify: `docs/superpowers/plans/2026-09-17-periodic-html-report-fresh-regeneration-implementation.md`（仅勾选实际完成项及记录偏差）

### 7.1 编写 change-note

- [ ] 记录接口行为变化：
  - `force_regenerate=true` 的每次调用语义。
  - 请求时冻结数据范围。
  - 连续版本和 `(N)` 命名。
  - 新 V2 周报格式为 HTML，历史 PDF 保留。
- [ ] 记录页面影响：报告中心需按响应中的 format 选择预览/下载处理；第 1.2 节交互由 HTML 内部提供，不新增查询接口。
- [ ] 记录指标口径：八项指标均先排除品牌导向问题，与数据大盘确定性计算复用同一指标层。
- [ ] 记录迁移、部署和回滚注意事项：
  - 升级前备份数据库和报告目录/对象存储。
  - 应用回滚不默认执行数据库 downgrade。
  - 历史 PDF 无需批量转换。
- [ ] 记录验证命令和实际结果，不把未运行项目写成通过。
- [ ] 当前为功能分支时，不直接修改 `docs/API接口文档.md` 和 `docs/原型功能_API映射整合精简版.md`；由集成阶段依据 change-note 同步。

### 7.2 文档检查

- [ ] 检查文档标题、内部路径和 UTF-8：

  ```powershell
  rg -n "periodic-html-report-fresh-regeneration|force_regenerate|competitive_periodic_v2" docs\change-notes docs\superpowers\plans
  git diff --check
  ```

- [ ] 扫描敏感信息，不得出现真实 token、密码、JWT、私有 URL 或对象存储凭证。

### 7.3 授权后的提交检查点

- [ ] 仅在用户已明确授权提交时执行：

  ```powershell
  git add docs/change-notes/periodic-html-report-fresh-regeneration.md docs/superpowers/plans/2026-09-17-periodic-html-report-fresh-regeneration-implementation.md
  git commit -m "docs(reports): document html periodic report rollout"
  ```

## 8. 最终回归、迁移审查和 CodeGraph 同步

### 8.1 专项回归

- [ ] 运行本功能专项测试：

  ```powershell
  backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\reports\test_template_registry.py backend\tests\geo_monitoring\reports\test_report_model_migration.py backend\tests\geo_monitoring\reports\test_periodic_report_regeneration.py backend\tests\geo_monitoring\reports\test_competitive_periodic_scope.py backend\tests\geo_monitoring\test_metric_engine.py backend\tests\geo_monitoring\reports\test_report_trend_dataset.py backend\tests\geo_monitoring\reports\test_competitive_periodic_context.py backend\tests\geo_monitoring\reports\test_competitive_periodic_html.py backend\tests\geo_monitoring\reports\test_competitive_periodic_html_interaction.py backend\tests\geo_monitoring\reports\test_report_generation_oss.py backend\tests\geo_monitoring\reports\test_competitive_periodic_pdf.py backend\tests\geo_monitoring\reports\test_report_preview_api.py backend\tests\geo_monitoring\reports\test_report_center_api.py backend\tests\geo_monitoring\reports\test_api.py backend\tests\test_migration_baseline.py --basetemp .pytest-tmp
  ```

- [ ] 记录通过数、失败数和跳过数；任何跳过项都要说明是否影响验收。

### 8.2 监测域完整回归

- [ ] 运行：

  ```powershell
  backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring --basetemp .pytest-tmp
  ```

- [ ] 若完整回归失败，先判断是否由本次变更引入；不得把既有失败直接描述为“全部通过”。

### 8.3 迁移与静态检查

- [ ] 运行：

  ```powershell
  backend\.venv\Scripts\alembic.exe -c backend\alembic.ini heads
  backend\.venv\Scripts\alembic.exe -c backend\alembic.ini upgrade head --sql
  git diff --check
  git status --short
  ```

- [ ] 审查最终 diff，确认没有：
  - 与需求无关的格式化或重构。
  - 真实凭证、内部 token 或测试外部真实服务配置。
  - 未授权修改监测总 API 文档或原型映射总文档。
  - 生产路径回退到测试 URL、Fake LLM、Stub broker 或 mock 平台。
  - 浏览器端指标公式或运行时网络请求。

### 8.4 CodeGraph 同步

- [ ] 源码和测试通过后执行：

  ```powershell
  codegraph status
  codegraph sync
  codegraph status
  ```

- [ ] CodeGraph 同步失败时单独记录错误，不推翻已通过的测试，但完成说明必须明确披露。

### 8.5 手工验收场景

- [ ] 准备一个包含至少 2 个核心词、2 个平台、当前期和对比期数据的测试项目，同时包含品牌导向问题。
- [ ] 连续调用三次 force 接口，确认生成三个独立版本，名称依次无后缀、`(2).html`、`(3).html`。
- [ ] 在第一次请求受理后、Worker 执行前插入新的测试 Run，确认第一次报告不包含该 Run，下一次 force 报告可包含。
- [ ] 打开 HTML 预览，逐一切换八项指标、核心词和平台，检查 tooltip 与数据库聚合结果一致。
- [ ] 下载 HTML 后断网打开，确认筛选和 tooltip 仍可用。
- [ ] 打开历史 PDF 报告，确认仍可预览和下载。
- [ ] 让一个新版本生成失败，确认旧版本未被覆盖且仍可访问。

### 8.6 最终完成说明

- [ ] 向用户汇报：
  - 实际修改的核心文件和行为。
  - 专项测试、完整回归、迁移和 CodeGraph 的真实结果。
  - Playwright 冒烟是否执行或为何跳过。
  - 数据库迁移和部署注意事项。
  - 未完成项、已知限制或与本计划的任何偏差。

## 9. 回滚与故障处置原则

- [ ] 应用层回滚时停止创建新 HTML 报告，但保留已生成 HTML 对象和数据库记录，避免破坏审计链。
- [ ] 不因应用回滚自动执行 Alembic downgrade；只有确认不存在依赖新约束的数据后，才单独评估数据库回退。
- [ ] 若 HTML 预览存在安全问题，优先临时关闭 HTML 预览入口或强制 attachment 下载，不删除历史报告。
- [ ] 若新指标聚合出现口径偏差，停止新报告任务并修复指标层；不得在模板 JavaScript 中热补业务公式。
- [ ] 若并发版本分配出现冲突，保留唯一约束作为最后防线，记录冲突并安全重试；不得通过移除唯一约束规避问题。
- [ ] 若 Worker 重试结果不稳定，检查报告自身 v4 scope、作品引用历史快照和自身 LLM 结果是否完整，禁止回退到执行时动态重查。

## 10. 验收矩阵

| 需求 | 自动化验收 | 手工验收 | 通过标准 |
| --- | --- | --- | --- |
| force 每次重新生成 | regeneration、API、并发测试 | 连续调用三次 | 每次新建连续版本，不覆盖旧报告 |
| 按入参周期重新取数 | v4 scope、队列延迟测试 | 请求后插入新 Run | 已受理报告范围不漂移，后续 force 可取新数据 |
| `(2)`、`(3)` 命名 | regeneration、model migration | 报告中心查看 | 跨 PDF/HTML 共用版本链，后缀正确 |
| HTML 交互趋势 | context、HTML、Playwright | 断网打开下载文件 | 三类筛选和 tooltip 均可用，无外部依赖 |
| 核心词/平台筛选 | trend dataset、Playwright | 逐项切换 | 四类筛选组合完整，无静默截断 |
| 排除品牌导向问题 | metric engine、trend dataset | 与数据大盘抽样核对 | 八项指标共享有机数据池口径 |
| 历史 PDF 兼容 | PDF、preview、center 测试 | 打开旧报告 | 旧产物继续预览、下载和重试 |
| 安全预览与下载 | preview/API 测试 | 检查响应头 | CSP、no-store、nosniff、attachment 符合契约 |
| 重试稳定 | generation OSS、scope 测试 | 失败后重试 | 同一报告重试数据范围和 LLM 结果不漂移 |
| 迁移安全 | model migration、baseline、Alembic SQL | 审查 SQL | 单一 head、无数据清空、可恢复旧约束 |
