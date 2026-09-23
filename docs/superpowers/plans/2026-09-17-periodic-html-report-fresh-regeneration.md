# 周报实时重生成与交互式 HTML 报告设计开发文档

> 日期：2026-09-17
> 状态：设计基线
> 对应实施计划：`docs/superpowers/plans/2026-09-17-periodic-html-report-fresh-regeneration-implementation.md`

**Goal:** 将 `competitive_periodic_v2` 周报改为自包含交互式 HTML；`force_regenerate=true` 每次都按请求周期和请求范围重新查询当前可用事实并创建下一版本；第 1.2 节支持指标、核心词和平台筛选以及悬停查看数据。

**Architecture:** 保留 `GeoReport` 版本链和历史 PDF，不覆盖旧行或旧 OSS 对象。新建二期周报的正式产物改为 HTML；强制重生成不再复制来源报告的数据、作品引用或 LLM 结果，而是在接口受理时按请求周期解析 fresh scope、冻结到新的 generation，再由 Worker 基于该范围重新计算报告事实。趋势数据由现有 Observation Scope、Metric Registry 和 Metric Engine 统一计算，模板仅消费后端生成的趋势数据集并用内联原生 JavaScript/SVG 完成交互，不复制业务指标公式，也不访问外网。

**Tech Stack:** FastAPI、Pydantic、SQLAlchemy 2.0、Alembic、Dramatiq、Jinja2、原生 HTML/CSS/JavaScript/SVG、pytest、SQLite 测试数据库、PostgreSQL 生产数据库、OSS。

**设计依据:** 本文第 1～12 节固化用户 2026-09-17 提出的设计要求；历史基线见 `docs/superpowers/specs/2026-08-25-periodic-report-force-regenerate-design.md` 与 `docs/superpowers/specs/2026-08-20-competitive-weekly-report-v2-design.md`，冲突处以本文为准。

## Global Constraints

- 仅调整监测域 `competitive_periodic_v2 + weekly`；一期 `structured`、单 Run 报告和历史产物不改写。
- `force_regenerate=false` 保持幂等；`force_regenerate=true` 每一次成功受理都创建新 generation，即使最新版本为 `pending`、`generating`、`failed`、`completed` 或已软删除。
- 强制重生成按本次请求的 `project_id + period_start + period_end + prompt_ids` 重新解析可用 Run、平台、核心词和指标；不得复制来源版本的 Run、作品引用快照或报告 LLM 结果。
- fresh scope 在 force 请求受理时解析并随新版本原子落库；同一报告行的排队、生成和失败重试不得漂移到请求之后新增的数据。
- 新建二期周报格式为 `html`；历史 PDF 保持可查询、可下载、可重试，不能批量改名、改格式或删除。
- 版本序号跨格式连续。同一逻辑周报的身份为 `project_id + report_type + period_start + period_end + template_code`，不再把 `format` 作为版本分组维度。
- 文件名第一版无数字后缀；第 N 版使用 ASCII 后缀 `(N)`，例如 `品牌 2026 年第 38 周品牌竞争分析报告(2).html`。
- 第 1 章品牌、竞品和排名类指标统一使用 Metric Registry 的 `organic_brand` 样本池，即先排除 `Observation.contains_brand = true` 的品牌导向问题；引用、信源和情感等非品牌指标继续遵循各自在 Registry 中的样本池，不做一刀切改写。
- 空分母输出 `null`，前端显示 `—`；缺日不补 `0`、不插值，曲线跨缺口平滑连接（2026-09-21 修订，见 `docs/change-notes/2026-09-21-periodic-trend-gap-connection.md`）。
- HTML 必须完全自包含，不引用 CDN、外部字体、外部脚本或运行时 API；所有项目文本经 Jinja autoescape，趋势 JSON 经 `tojson` 安全序列化。
- 外部调用（报告 LLM、OSS）不进入数据库长事务；数值指标只能由 SQL/Python 确定性计算，JavaScript 只负责选择和绘制。
- 采用 Red-Green TDD；后端命令必须使用 `backend\.venv\Scripts\python.exe` / `alembic.exe`。
- 功能分支只新增监测侧 change-note，不直接修改 `docs/API接口文档.md` 与 `docs/原型功能_API映射整合精简版.md`。

---

## 1. 现状与变更结论

当前实现存在三个与本需求冲突的事实：

1. `force_regenerate=true` 只接受具备完整冻结快照的已完成二期 PDF，并复制上一版本的 Run、作品引用快照和 LLM 结果；它不会查询请求周期内的最新数据。
2. `GeoReport` 的周期组合约束和模板注册表将二期周报限制为 PDF；Worker 固定执行 `HTML -> Chromium -> PDF`。
3. 第 1.2 节由后端生成静态 SVG，只显示提及率、首位提及率和 SOV，无法悬停、切换指标或按核心词/平台筛选。

本次采用以下兼容升级：

- 历史 PDF 是不可变交付物；新版本用 HTML，不转换旧文件。
- 保留 `generation_no` / `supersedes_report_id`，但把 `supersedes_report_id` 仅作为版本链审计关系，不再表示“继承父版本数据”。
- 新强制重生成取消“来源快照必须合格”的 `40923` 前置条件；只有新版本自身的已物化冻结快照损坏时，Worker 才以 `40923` 安全失败。
- 交互报告采用后端预计算结果集。浏览器不能重新计算提及率、SOV、平均排名、排名竞争力或综合排名。

## 2. API 契约

接口路径保持不变：

```http
POST /api/geo-monitoring/projects/{project_id}/reports/periodic
Content-Type: application/json
```

```json
{
  "report_type": "weekly",
  "period_start": "2026-09-06T16:00:00Z",
  "period_end": "2026-09-13T16:00:00Z",
  "template_code": "competitive_periodic_v2",
  "prompt_ids": [101, 102, 103],
  "enqueue": true,
  "force_regenerate": true
}
```

### 2.1 `force_regenerate=false`

- 同一逻辑周报不存在：创建 `generation_no=1` 的 HTML 报告，`action=created`。
- 已存在任意版本：继续按当前默认状态机返回最新版本；不创建新版本。
- 历史周期只有 PDF 时默认请求仍可返回该 PDF；调用方必须显式传 `force_regenerate=true` 才创建新的 HTML 版本。

### 2.2 `force_regenerate=true`

- 先按本次请求范围做轻量可用性预检；无有效数据返回 `action=no_data` 且不创建空报告。
- 有数据时，无论旧版本状态如何，都创建 `max(generation_no)+1`；不存在旧版本时创建第 1 版。
- 新报告 `supersedes_report_id` 指向调用时同逻辑周报的最新行；若无旧行则为 `null`。
- 响应保持 `action=regenerated`（首版无历史时仍沿用 `created`），`source_report_id` 等于直接前驱 ID。
- `enqueue=false` 仍创建独立 `pending` 行但不投递 Worker。
- 同时到达的两个 force 请求必须各自得到不同的 generation，而不是合并为同一行。

响应示例：

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "project_id": 12,
    "action": "regenerated",
    "source_report_id": 88,
    "enqueue_failed": false,
    "error_message": null,
    "report": {
      "id": 89,
      "generation_no": 2,
      "supersedes_report_id": 88,
      "format": "html",
      "file_name": "示例品牌 2026 年第 37 周品牌竞争分析报告(2).html",
      "status": "pending"
    }
  }
}
```

## 3. 版本与命名规则

逻辑版本键改为：

```text
project_id + report_type + period_start + period_end + template_code + generation_no
```

`format` 从唯一键和 `version_scope=latest` 的窗口分区中移除。这样历史 `generation_no=1 / pdf` 与新 `generation_no=2 / html` 属于同一版本链。

命名算法：

```python
def versioned_file_name(base_stem: str, generation_no: int, extension: str) -> str:
    suffix = "" if generation_no == 1 else f"({generation_no})"
    budget = 255 - len(suffix) - len(extension)
    return f"{base_stem[:budget]}{suffix}{extension}"
```

- 序号取同逻辑键全部记录的最大 `generation_no + 1`，包括失败、进行中和软删除行；序号不回收。
- 第 1 版：`示例品牌 2026 年第 38 周品牌竞争分析报告.html`。
- 第 2 / 3 版：`示例品牌 2026 年第 38 周品牌竞争分析报告(2).html`、`示例品牌 2026 年第 38 周品牌竞争分析报告(3).html`。
- 历史 `（第 N 版）.pdf` 不重命名；只对新建报告应用新规则。

## 4. fresh scope 与失败重试

force 服务在短事务内按请求的项目、周期和 `prompt_ids` 解析 current、previous、combined scope；无 current 数据时返回 `no_data`，有数据时将完整 fresh 快照与新报告行一起落库：

```json
{
  "scope_schema_version": 4,
  "scope_origin": "fresh_period_request",
  "scope_materialized": true,
  "prompt_ids": [101, 102, 103],
  "current": {"run_ids": [501, 502], "data_completeness": "complete"},
  "previous": {"run_ids": [491, 492], "data_completeness": "complete"},
  "platform_codes": ["deepseek", "qwen"],
  "comparison": {"comparable": true, "reason_code": null, "reason_text": null},
  "subscription": {
    "location_label": "杭州",
    "display_title": null,
    "display_subtitle": null
  }
}
```

完整快照还必须包含指标定义、品牌范围和交互筛选维度：

```json
{
  "scope_schema_version": 4,
  "scope_origin": "fresh_period_request",
  "scope_materialized": true,
  "template_code": "competitive_periodic_v2",
  "report_type": "weekly",
  "period_start": "2026-09-06T16:00:00Z",
  "period_end": "2026-09-13T16:00:00Z",
  "current": {"run_ids": [501, 502], "data_completeness": "complete"},
  "previous": {"run_ids": [491, 492], "data_completeness": "complete"},
  "prompt_ids": [101, 102, 103],
  "platform_codes": ["deepseek", "qwen"],
  "comparison": {"comparable": true, "reason_code": null, "reason_text": null},
  "metric_definition_fingerprint": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "brand_comparison_scope": {
    "target": {"brand_id": 1, "activation_generation": 1, "display_name": "示例品牌", "brand_role": "target"},
    "competitors": [{"brand_id": 2, "activation_generation": 1, "display_name": "示例竞品", "brand_role": "competitor"}],
    "fingerprint": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
  },
  "trend_filter_scope": {
    "core_keywords": [{"id": 31, "label": "文旅演艺", "prompt_ids": [101, 102]}],
    "platforms": [{"code": "qwen", "label": "通义千问"}]
  }
}
```

Worker 只消费这份已物化快照并重新计算指标、作品引用事实与 LLM 结果；它不得重新选择 Run。同一报告行后续重试规则：

- `scope_materialized=true`：只用本行冻结 Run 和筛选维度重建，不重新选择实时 Run。
- force 创建的新报告不允许持久化 `scope_materialized=false`；若不可信旧行缺失完整 fresh 快照，Worker 以 `40923` 安全失败。
- 新 force 请求永远新建一行，因此会重新取数；“任务重试”和“用户再次强制生成”语义明确分离。
- fresh 版本不复制父版本的 `report_work_citation_history_snapshot`、`report_work_citation_history_hash` 或全部 `report_llm_*` 字段；这些事实由新版本重新生成并自行冻结。

## 5. 第 1.2 节交互模型

### 5.1 控件

第 1.2 节提供三个单选控件，每个控件均有“全部”或默认项：

| 控件 | 选项 | 默认值 |
| --- | --- | --- |
| 指标 | 提及率、首位提及率、Top3、Top10、SOV、被提及时平均排名、排名竞争力、综合排名 | 提及率 |
| 核心词 | 当前报告基础 Prompt 范围内实际有观测的核心词；无核心词的问题归入“未归类” | 全部核心词 |
| 平台 | 当前/上期冻结 scope 内实际存在的平台名称 | 全部平台 |

指标采用单选而非多线混画，因为比率、分值和名次的单位及“好坏方向”不同。用户切换指标后复用当前核心词和平台筛选。

### 5.2 数据集

后端向模板提供 `trend_interactive`：

```json
{
  "metrics": [
    {"code": "mention_rate", "label": "提及率", "unit": "percent", "direction": "higher"},
    {"code": "average_rank", "label": "被提及时平均排名", "unit": "rank", "direction": "lower"}
  ],
  "filters": {
    "core_keywords": [{"value": "31", "label": "文旅演艺"}],
    "platforms": [{"value": "qwen", "label": "通义千问"}]
  },
  "default_selection": {"metric_code": "mention_rate", "core_keyword_id": null, "platform_code": null},
  "series": {
    "mention_rate|*|*": [
      {
        "date": "2026-09-07",
        "period": "current",
        "value": "0.375000",
        "numerator": "3",
        "denominator": "8",
        "organic_answer_count": 8,
        "excluded_brand_directed_count": 2,
        "data_status": "complete"
      }
    ]
  }
}
```

`series` 只保存后端已经算好的结果。键覆盖 `全部/全部`、`核心词/全部`、`全部/平台`、`核心词/平台` 四类组合；浏览器只按选择查键，不聚合原始回答或重新计算指标。

### 5.3 图表行为

- 使用内联 SVG 和原生 JavaScript，不引入 ECharts/Chart.js CDN。
- 鼠标移动或键盘聚焦数据点时显示：本地日期、指标名、格式化值、分子/分母、自然样本数、排除的品牌导向样本数、当前期/上期。
- 百分比最多两位小数；排名最多两位小数；综合排名为整数；`null` 显示 `—`。
- 名次类 Y 轴方向反转（1 在上）；其它指标正常方向。
- 数据缺口保留 `null` 且不绘制数据点、不参与缩放；曲线跳过空点但**跨缺口平滑连接**
  （单调三次曲线，不越出观测值域），横轴保留缺日的自然日位置（2026-09-21 修订：
  原「不能跳过空点后跨缺口连接」已按用户要求撤销，见
  `docs/change-notes/2026-09-21-periodic-trend-gap-connection.md`）。
- 切换筛选后更新标题、Y 轴单位、曲线、点和空态，不刷新页面、不发网络请求。
- 打印时保留用户当前选择；禁用交互控件外观但不隐藏当前筛选说明。

## 6. 指标口径与性能

新增的趋势数据构建器必须位于指标服务层，不得在 Jinja 或 JavaScript 中实现公式：

```python
def build_report_trend_dataset(
    db: Session,
    scope: ObservationScope,
    *,
    metric_codes: tuple[str, ...],
    core_keyword_groups: tuple[CoreKeywordPromptGroup, ...],
    platform_codes: tuple[str, ...],
    timezone: str,
) -> dict[str, object]:
    """返回已按日、核心词和平台组合计算的目标品牌趋势数据集。"""
```

实现要求：

- 复用 `METRIC_DEFINITIONS`、品牌比较范围、目标品牌 key、`Observation.contains_brand` 和既有 rank/SOV/comprehensive-rank 计算器。
- 所有第 1 章品牌指标的 `sample_scope` 必须是 `organic_brand`；测试同时种入自然问题和品牌导向问题，断言后者不进入分子、分母、排名或 SOV。
- 不做 `核心词数 × 平台数 × 指标数 × 日期数` 次逐组合查询。目标是固定数量的集合查询，按 `local_day + core_keyword_id + platform_code + brand_member` 分组，再由 Python 使用现有聚合器形成四类筛选组合。
- 核心词通过冻结 Observation 对应 Prompt 的 `core_keyword_id` 归组；显式 `prompt_ids` 先限制基础范围，再生成核心词选项。
- comprehensive rank 必须基于同一筛选组合内的目标品牌和冻结竞品集合计算，不能只按目标品牌单行排序。
- 在 `data_scope_snapshot` 记录 `metric_definition_fingerprint` 与筛选选项，不存原始回答正文、Prompt 文本之外的敏感内容或凭证。
- 必须覆盖全部核心词 × 平台组合，不允许静默截断。结果使用短字段、共享日期轴和紧凑数组序列化降低 HTML 体积；专项性能测试记录组合数、查询数、构建耗时和最终字节数，超过项目既有报告超时或 OSS 大小限制时明确失败并记录安全错误，不交付缺组合报告。

## 7. 文件地图

| 文件 | 职责 |
| --- | --- |
| `backend/app/geo_monitoring/reports/template_registry.py` | 为新建二期周报返回首选格式 `html`；保留历史 `pdf` 校验兼容 |
| `backend/app/geo_monitoring/reports/periodic_service.py` | fresh force 状态机、跨格式版本号、ASCII 文件名后缀、并发创建 |
| `backend/app/geo_monitoring/reports/competitive_periodic_scope.py` | scope schema v4 创建/校验，并兼容历史 v2/v3 冻结报告 |
| `backend/app/geo_monitoring/reports/storage.py` | 周期组合约束模型、冻结 fresh scope 消费、HTML 字节生成、历史 PDF 分流 |
| `backend/app/geo_monitoring/reports/competitive_periodic_context.py` | 注入 `trend_interactive`，移除正式 HTML 对静态趋势 SVG 的依赖 |
| `backend/app/geo_monitoring/reports/competitive_periodic_renderer.py` | 渲染自包含 HTML；历史 PDF 仍可调用 Chromium 打印 |
| `backend/app/geo_monitoring/services/metric_engine.py` | 集合化趋势维度聚合与 organic 样本口径 |
| `backend/app/geo_monitoring/templates/report/competitive_periodic_v2.html.j2` | 第 1.2 节控件、SVG 容器、tooltip、内联数据和交互脚本 |
| `backend/app/geo_monitoring/api/reports.py` | 新格式校验、preview 安全头、响应/下载媒体类型回归 |
| `backend/alembic/versions/20260917_0063_geo_monitoring_periodic_html.py` | 放宽周期格式约束、移除版本唯一键中的 format |
| `backend/tests/geo_monitoring/reports/` | 服务、迁移、context、HTML、Worker、API 与 OSS 回归 |
| `docs/change-notes/periodic-html-report-fresh-regeneration.md` | 实施完成后的接口、页面、验证、部署与兼容说明 |

## 8. 数据库迁移

迁移以当前 head `geo_monitoring_0062` 为父 revision，revision 使用 `geo_monitoring_0063`：

1. 删除旧 `uq_geo_report_period`。
2. 新建不含 `format` 的版本唯一约束：`project_id, report_type, period_start, period_end, template_code, generation_no`。
3. 替换 `ck_geo_report_type_combo`：周期报告允许 `format IN ('pdf', 'html')`；单 Run 规则不变。
4. 不修改历史 `format`、`file_name`、`generation_no`、`oss_id` 或版本指针。
5. PostgreSQL 使用直接 DDL；SQLite 测试路径使用 batch table rebuild；downgrade 恢复原约束，但部署说明明确生产应用回滚不默认 downgrade 数据库。

## 9. 安全与交付

- 正式 HTML 仍通过既有 OSS upload/confirm 链路保存，`content_type=text/html; charset=utf-8`。
- 下载接口继续使用 attachment，用户下载后本地打开即可交互；不新增公开匿名 URL。
- 周期 preview 返回交互 HTML，并设置：

```text
Cache-Control: no-store
X-Content-Type-Options: nosniff
Content-Security-Policy: default-src 'none'; img-src data:; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'none'; font-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'self'
```

- HTML 脚本不允许 `fetch`、XHR、WebSocket、动态脚本加载或 `innerHTML` 注入业务文本；tooltip 使用 `textContent`。
- 趋势 JSON 用 `<script type="application/json" id="trend-data">` 承载并通过 Jinja `tojson` 输出，防止 `</script>` 和用户文本形成脚本注入。
- 255 字符文件名限制、租户访问校验、报告下载权限和 OSS 凭证边界保持不变。

## 10. 非目标

- 不修改 `frontend/`，不新增报告中心页面。
- 不把 HTML 报告改造成依赖后端 API 的实时仪表盘；报告仍是生成时点快照。
- 不为历史 PDF 补交互能力，不自动将 PDF 转为 HTML。
- 不新增指标公式，不让 LLM 或浏览器计算确定性指标。
- 不修改周报以外的二期月报、季报或年报支持范围。
- 不改变引用追踪与第 3 章 LLM 的业务内容，只改变 fresh 版本重新生成其事实和审计结果的方式。

## 11. 验收矩阵

| 场景 | 期望结果 |
| --- | --- |
| 周期无历史，普通创建 | gen1 HTML，无数字后缀 |
| 已有 gen1 PDF，force=true | gen2 HTML，文件名 `(2).html`，PDF 不变 |
| 已有 gen2 pending，force=true | 仍新建 gen3，不合并 gen2 |
| 已有 gen3 failed，force=true | 新建 gen4；gen3 保持 failed |
| 同时两个 force 请求 | 分别创建连续两个 generation，均只投递自己的 ID |
| force 前新增周期 Run | 新报告 scope 包含该 Run；父报告不变 |
| force 返回后、Worker 执行前新增 Run | 本行 scope 不包含该 Run；再次 force 才会创建包含它的新版本 |
| 同一新报告首次失败后新增 Run再重试 | 重试仍使用接口受理时冻结的本行 scope，不包含新增 Run |
| 父报告有 LLM/作品引用快照 | 子版本初始为空并重新生成，不能复制父值 |
| 核心词 A、平台 P 筛选 | 图中只显示 A+P 后端预计算序列 |
| 品牌导向问题包含高排名品牌 | 所有第 1 章品牌/排名趋势不计入该问题 |
| 某日无自然样本 | tooltip 显示无数据，折线断开，不补 0 |
| 鼠标悬停数据点 | 展示日期、值、分子/分母、自然样本数和排除数 |
| 禁网环境打开下载 HTML | 控件、图表、tooltip 全部可用，无外部请求 |
| 历史 PDF 下载/失败重试 | 原格式与渲染链路继续工作 |

## 12. 实施任务

### Task 1: 锁定跨格式版本模型与 HTML 首选格式

**Files:**
- Modify: `backend/tests/geo_monitoring/reports/test_report_model_migration.py`
- Modify: `backend/tests/geo_monitoring/reports/test_template_registry.py`
- Modify: `backend/app/geo_monitoring/reports/storage.py`
- Modify: `backend/app/geo_monitoring/reports/template_registry.py`
- Create: `backend/alembic/versions/20260917_0063_geo_monitoring_periodic_html.py`

**Interfaces:**
- Consumes: 现有 `GeoReport.generation_no` 与模板代码。
- Produces: `preferred_periodic_format(template_code: str) -> Literal["pdf", "html"]`；跨格式逻辑版本唯一键。

- [ ] **Step 1: 写失败测试**

```python
def test_periodic_versions_are_unique_across_formats(db):
    insert_report(db, generation_no=1, format="pdf")
    with pytest.raises(IntegrityError):
        insert_report(db, generation_no=1, format="html")
    insert_report(db, generation_no=2, format="html")

def test_competitive_v2_prefers_html_but_accepts_historical_pdf():
    assert preferred_periodic_format("competitive_periodic_v2") == "html"
    validate_template_for_report("competitive_periodic_v2", "weekly", "html")
    validate_template_for_report("competitive_periodic_v2", "weekly", "pdf")
```

- [ ] **Step 2: 运行失败测试**

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\reports\test_report_model_migration.py backend\tests\geo_monitoring\reports\test_template_registry.py
```

预期：HTML 周期组合和首选格式断言失败。

- [ ] **Step 3: 实现模型、注册表与迁移**

```python
from typing import Literal

def preferred_periodic_format(template_code: str) -> Literal["pdf", "html"]:
    if template_code == COMPETITIVE_PERIODIC_V2:
        return "html"
    if template_code == STRUCTURED:
        return "pdf"
    raise _unknown_template_error(template_code)
```

同时按第 8 节替换两个数据库约束，不改历史行。

- [ ] **Step 4: 验证迁移与测试**

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\reports\test_report_model_migration.py backend\tests\geo_monitoring\reports\test_template_registry.py
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini heads
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini upgrade head --sql
```

- [ ] **Step 5: 提交独立变更**

```powershell
git add backend/app/geo_monitoring/reports/storage.py backend/app/geo_monitoring/reports/template_registry.py backend/alembic/versions/20260917_0063_geo_monitoring_periodic_html.py backend/tests/geo_monitoring/reports/test_report_model_migration.py backend/tests/geo_monitoring/reports/test_template_registry.py
git commit -m "feat(report): allow versioned periodic html reports"
```

### Task 2: 把 force 状态机改为每次 fresh 新建

**Files:**
- Modify: `backend/tests/geo_monitoring/reports/test_periodic_report_regeneration.py`
- Modify: `backend/tests/geo_monitoring/reports/test_api.py`
- Modify: `backend/tests/geo_monitoring/reports/test_competitive_periodic_scope.py`
- Modify: `backend/app/geo_monitoring/reports/periodic_service.py`
- Modify: `backend/app/geo_monitoring/reports/competitive_periodic_scope.py`
- Modify: `backend/app/geo_monitoring/reports/competitive_periodic_context.py`
- Modify: `backend/app/geo_monitoring/api/reports.py`

**Interfaces:**
- Consumes: `preferred_periodic_format()`、现有 `PeriodicReportTriggerRequest`。
- Produces: `_create_fresh_generation(db: Session, project_id: int, request: PeriodicReportTriggerRequest, source: GeoReport | None, snapshot: dict) -> GeoReport`；force 请求每次唯一新建。

- [ ] **Step 1: 将旧冻结继承测试改写为 fresh 行为失败测试**

```python
def test_force_creates_new_generation_even_when_latest_is_pending(session_factory):
    first = trigger(force=True, enqueue=False)
    second = trigger(force=True, enqueue=False)
    assert second.report.generation_no == first.report.generation_no + 1
    assert second.report.id != first.report.id
    assert second.report.supersedes_report_id == first.report.id

def test_fresh_generation_does_not_copy_parent_audit_fields(session_factory):
    parent = completed_report_with_scope_llm_and_work_history()
    fresh_run = append_run_inside_period(parent.project_id)
    child = trigger(force=True).report
    assert child.data_scope_snapshot["scope_materialized"] is True
    assert fresh_run.id in child.data_scope_snapshot["current"]["run_ids"]
    assert fresh_run.id not in parent.data_scope_snapshot["current"]["run_ids"]
    assert child.report_llm_result_json is None
    assert child.report_work_citation_history_snapshot is None
```

- [ ] **Step 2: 运行失败测试**

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\reports\test_periodic_report_regeneration.py backend\tests\geo_monitoring\reports\test_api.py -k "force or regenerated"
```

预期：当前实现合并 pending/failed 或复制父快照，新增断言失败。

- [ ] **Step 3: 实现 fresh force 与新命名**

```python
def _next_generation(latest: GeoReport | None) -> int:
    return 1 if latest is None else int(latest.generation_no) + 1

def _fresh_creation_snapshot(db, project_id, request, subscription) -> dict | None:
    snapshot = build_competitive_scope_snapshot(
        db, project_id, request.report_type, request.period_start, request.period_end,
        prompt_ids=request.prompt_ids,
    )
    if snapshot.current is None:
        return None
    payload = build_data_scope_snapshot(
        db, project_id, request.report_type, request.period_start, request.period_end,
        snapshot,
        completeness="complete" if snapshot.current.analysis_complete else "partial",
        prompt_ids=request.prompt_ids,
    )
    payload.update({
        "scope_schema_version": 4,
        "scope_origin": "fresh_period_request",
        "scope_materialized": True,
    })
    if subscription:
        payload["subscription"] = subscription
    return payload
```

force 路径只读取前驱 ID 和下一个序号，不调用 `_validate_regeneration_source`、`_rebuild_child_snapshot` 或父审计复制逻辑。`validate_frozen_scope_snapshot` 新增 schema v4 校验但继续接受历史 v2/v3，以保证旧 PDF 重试；v4 必须带 `scope_origin=fresh_period_request`、`scope_materialized=true` 和完整 current/previous Run 范围。并发唯一冲突时重新读取最大版本并以新序号再次插入，不能返回 `reused`。

- [ ] **Step 4: 运行专项测试**

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\reports\test_periodic_report_regeneration.py backend\tests\geo_monitoring\reports\test_competitive_periodic_scope.py backend\tests\geo_monitoring\reports\test_api.py -k "periodic or force or file_name or scope"
```

- [ ] **Step 5: 提交独立变更**

```powershell
git add backend/app/geo_monitoring/reports/periodic_service.py backend/app/geo_monitoring/reports/competitive_periodic_scope.py backend/app/geo_monitoring/reports/competitive_periodic_context.py backend/app/geo_monitoring/api/reports.py backend/tests/geo_monitoring/reports/test_periodic_report_regeneration.py backend/tests/geo_monitoring/reports/test_competitive_periodic_scope.py backend/tests/geo_monitoring/reports/test_api.py
git commit -m "feat(report): regenerate weekly reports from fresh period data"
```

### Task 3: 在指标层构建 organic 交互趋势数据集

**Files:**
- Modify: `backend/tests/geo_monitoring/test_metric_engine.py`
- Create: `backend/tests/geo_monitoring/reports/test_report_trend_dataset.py`
- Modify: `backend/app/geo_monitoring/services/metric_engine.py`
- Create: `backend/app/geo_monitoring/reports/report_trend_dataset.py`

**Interfaces:**
- Consumes: `ObservationScope`、`METRIC_DEFINITIONS`、冻结品牌比较范围。
- Produces: `build_report_trend_dataset`（签名见第 6 节）返回 `dict[str, object]`。

- [ ] **Step 1: 写包含自然问题、品牌导向问题、两个核心词和两个平台的失败测试**

```python
def test_report_trend_dataset_filters_organic_and_dimensions(seed):
    data = build_report_trend_dataset(
        seed.db,
        seed.scope,
        metric_codes=("mention_rate", "top1_rate", "top3_rate", "top10_rate", "share_of_voice", "average_rank", "rank_score", "comprehensive_rank"),
        core_keyword_groups=seed.keyword_groups,
        platform_codes=("qwen", "deepseek"),
        timezone="Asia/Shanghai",
    )
    point = data["series"]["mention_rate|31|qwen"][0]
    assert point["numerator"] == "1"
    assert point["denominator"] == "2"
    assert point["excluded_brand_directed_count"] == 1
    assert data["series"]["mention_rate|31|deepseek"] != data["series"]["mention_rate|32|deepseek"]
```

- [ ] **Step 2: 运行失败测试**

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_metric_engine.py backend\tests\geo_monitoring\reports\test_report_trend_dataset.py
```

预期：数据集入口不存在。

- [ ] **Step 3: 实现集合化聚合和结果序列化**

```python
REPORT_TREND_METRIC_CODES = (
    "mention_rate", "top1_rate", "top3_rate", "top10_rate",
    "share_of_voice", "average_rank", "rank_score", "comprehensive_rank",
)
```

SQL 分组至少包含本地日、`core_keyword_id`、`platform_code` 和品牌成员；所有公式委托现有 Metric Registry/Engine。输出 Decimal 一律转十进制字符串，`None` 原样保留。

- [ ] **Step 4: 验证正确性与查询数量**

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_metric_engine.py backend\tests\geo_monitoring\reports\test_report_trend_dataset.py
```

测试同时断言查询数不随核心词×平台×指标组合线性增长。

- [ ] **Step 5: 提交独立变更**

```powershell
git add backend/app/geo_monitoring/services/metric_engine.py backend/app/geo_monitoring/reports/report_trend_dataset.py backend/tests/geo_monitoring/test_metric_engine.py backend/tests/geo_monitoring/reports/test_report_trend_dataset.py
git commit -m "feat(report): build filterable organic trend dataset"
```

### Task 4: 将第 1.2 节改为自包含交互式 HTML

**Files:**
- Modify: `backend/tests/geo_monitoring/reports/test_competitive_periodic_context.py`
- Modify: `backend/tests/geo_monitoring/reports/test_competitive_periodic_html.py`
- Create: `backend/tests/geo_monitoring/reports/test_competitive_periodic_html_interaction.py`
- Modify: `backend/app/geo_monitoring/reports/competitive_periodic_context.py`
- Modify: `backend/app/geo_monitoring/reports/competitive_periodic_renderer.py`
- Modify: `backend/app/geo_monitoring/templates/report/competitive_periodic_v2.html.j2`

**Interfaces:**
- Consumes: `build_report_trend_dataset()`。
- Produces: `context["trend_interactive"]` 和无外部依赖的交互式第 1.2 节。

- [ ] **Step 1: 写 HTML 契约失败测试**

```python
def test_html_contains_interactive_trend_controls_and_safe_json(context):
    html = render_competitive_html(context)
    assert 'id="trend-metric"' in html
    assert 'id="trend-core-keyword"' in html
    assert 'id="trend-platform"' in html
    assert 'id="trend-tooltip"' in html
    assert 'type="application/json" id="trend-data"' in html
    assert "fetch(" not in html
    assert "https://cdn" not in html

def test_trend_json_escapes_script_terminator(context):
    context["trend_interactive"]["filters"]["core_keywords"][0]["label"] = "</script><script>alert(1)</script>"
    html = render_competitive_html(context)
    assert "</script><script>alert(1)</script>" not in html

def _chromium_available():
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            browser.close()
        return True
    except Exception:
        return False

@pytest.mark.skipif(not _chromium_available(), reason="Chromium/Playwright 不可用")
def test_filters_redraw_and_hover_shows_value(rendered_html):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page()
        page.set_content(rendered_html)
        page.select_option("#trend-metric", "top3_rate")
        page.select_option("#trend-core-keyword", "31")
        page.select_option("#trend-platform", "qwen")
        page.locator("#trend-chart circle").first.hover()
        tooltip = page.locator("#trend-tooltip").text_content()
        assert "Top3" in tooltip
        assert "自然样本" in tooltip
        browser.close()
```

- [ ] **Step 2: 运行失败测试**

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\reports\test_competitive_periodic_context.py backend\tests\geo_monitoring\reports\test_competitive_periodic_html.py backend\tests\geo_monitoring\reports\test_competitive_periodic_html_interaction.py -k "trend or html or hover"
```

- [ ] **Step 3: 实现模板和内联绘图脚本**

```html
<label>指标<select id="trend-metric"></select></label>
<label>核心词<select id="trend-core-keyword"></select></label>
<label>平台<select id="trend-platform"></select></label>
<svg id="trend-chart" viewBox="0 0 900 260" role="img" aria-label="指标趋势图"></svg>
<div id="trend-tooltip" role="status" hidden></div>
<script type="application/json" id="trend-data">{{ trend_interactive | tojson }}</script>
<script>
(() => {
  "use strict";
  const NS = "http://www.w3.org/2000/svg";
  const data = JSON.parse(document.getElementById("trend-data").textContent);
  const metricSelect = document.getElementById("trend-metric");
  const keywordSelect = document.getElementById("trend-core-keyword");
  const platformSelect = document.getElementById("trend-platform");
  const chart = document.getElementById("trend-chart");
  const tooltip = document.getElementById("trend-tooltip");
  const keyOf = (metric, keyword, platform) => `${metric}|${keyword || "*"}|${platform || "*"}`;
  const svgNode = (name, attrs) => {
    const node = document.createElementNS(NS, name);
    Object.entries(attrs).forEach(([key, value]) => node.setAttribute(key, String(value)));
    return node;
  };
  const addOptions = (select, options, allLabel) => {
    if (allLabel) select.append(new Option(allLabel, ""));
    options.forEach((item) => select.append(new Option(item.label, item.value || item.code)));
  };
  const formatValue = (metric, value) => {
    if (value === null) return "—";
    if (metric.unit === "percent") return `${(Number(value) * 100).toFixed(2)}%`;
    if (metric.unit === "rank_int") return String(Math.round(Number(value)));
    return Number(value).toFixed(2);
  };
  const render = () => {
    chart.replaceChildren();
    tooltip.hidden = true;
    const metric = data.metrics.find((item) => item.code === metricSelect.value);
    const points = data.series[keyOf(metric.code, keywordSelect.value, platformSelect.value)] || [];
    const values = points.filter((point) => point.value !== null).map((point) => Number(point.value));
    if (!values.length) {
      const empty = svgNode("text", {x: 450, y: 130, "text-anchor": "middle"});
      empty.textContent = "当前筛选范围暂无趋势数据";
      chart.append(empty);
      return;
    }
    const width = 900, height = 260, pad = 42;
    const low = Math.min(...values), high = Math.max(...values);
    const span = high - low || 1;
    const xOf = (index) => pad + index * (width - pad * 2) / Math.max(points.length - 1, 1);
    const yOf = (value) => {
      const ratio = (Number(value) - low) / span;
      return metric.direction === "lower"
        ? pad + ratio * (height - pad * 2)
        : height - pad - ratio * (height - pad * 2);
    };
    let pathData = "", penUp = true;
    points.forEach((point, index) => {
      if (point.value === null) {
        penUp = true;
        return;
      }
      const x = xOf(index), y = yOf(point.value);
      pathData += `${penUp ? "M" : "L"} ${x},${y} `;
      penUp = false;
      const dot = svgNode("circle", {cx: x, cy: y, r: 4, tabindex: 0});
      const show = () => {
        tooltip.textContent = `${point.date} · ${metric.label} ${formatValue(metric, point.value)} · 分子 ${point.numerator ?? "—"} / 分母 ${point.denominator ?? "—"} · 自然样本 ${point.organic_answer_count} · 排除品牌导向 ${point.excluded_brand_directed_count}`;
        tooltip.hidden = false;
      };
      dot.addEventListener("mouseenter", show);
      dot.addEventListener("focus", show);
      dot.addEventListener("mouseleave", () => { tooltip.hidden = true; });
      dot.addEventListener("blur", () => { tooltip.hidden = true; });
      chart.append(dot);
    });
    chart.prepend(svgNode("path", {d: pathData.trim(), fill: "none", stroke: "#14508C", "stroke-width": 3}));
  };
  addOptions(metricSelect, data.metrics, null);
  addOptions(keywordSelect, data.filters.core_keywords, "全部核心词");
  addOptions(platformSelect, data.filters.platforms, "全部平台");
  metricSelect.value = data.default_selection.metric_code;
  [metricSelect, keywordSelect, platformSelect].forEach((select) => select.addEventListener("change", render));
  render();
})();
</script>
```

删除第 1.2 节对 `trend_series.svg | safe` 的依赖；其余章节不使用 `safe` 注入业务内容。

- [ ] **Step 4: 验证交互结构、空态、打印样式和禁用词防线**

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\reports\test_competitive_periodic_context.py backend\tests\geo_monitoring\reports\test_competitive_periodic_html.py backend\tests\geo_monitoring\reports\test_competitive_periodic_html_interaction.py
```

- [ ] **Step 5: 提交独立变更**

```powershell
git add backend/app/geo_monitoring/reports/competitive_periodic_context.py backend/app/geo_monitoring/reports/competitive_periodic_renderer.py backend/app/geo_monitoring/templates/report/competitive_periodic_v2.html.j2 backend/tests/geo_monitoring/reports/test_competitive_periodic_context.py backend/tests/geo_monitoring/reports/test_competitive_periodic_html.py backend/tests/geo_monitoring/reports/test_competitive_periodic_html_interaction.py
git commit -m "feat(report): add interactive weekly trend filters"
```

### Task 5: Worker 生成 HTML 并冻结新版本自己的数据

**Files:**
- Modify: `backend/tests/geo_monitoring/reports/test_report_generation_oss.py`
- Modify: `backend/tests/geo_monitoring/reports/test_periodic_report_regeneration.py`
- Modify: `backend/app/geo_monitoring/reports/storage.py`

**Interfaces:**
- Consumes: 接口受理时冻结的完整 scope schema v4、`render_competitive_html()`。
- Produces: UTF-8 HTML bytes；首次物化后稳定重试。

- [ ] **Step 1: 写 fresh 首次生成与稳定重试失败测试**

```python
def test_fresh_worker_uses_new_run_then_freezes_for_retry(seed, fake_oss):
    included_run = append_run_inside_period(seed)
    child = create_force_report(seed)
    later_run = append_run_inside_period(seed)
    first = process_report_generation(seed.db, child.id, oss_client=failing_after_render_oss())
    assert included_run.id in first.data_scope_snapshot["current"]["run_ids"]
    assert later_run.id not in first.data_scope_snapshot["current"]["run_ids"]

    retry = process_report_generation(seed.db, child.id, oss_client=fake_oss)
    assert later_run.id not in retry.data_scope_snapshot["current"]["run_ids"]
    assert retry.format == "html"
```

- [ ] **Step 2: 运行失败测试**

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\reports\test_report_generation_oss.py backend\tests\geo_monitoring\reports\test_periodic_report_regeneration.py -k "fresh or html or retry"
```

- [ ] **Step 3: 分流 HTML 与历史 PDF**

```python
html = render_competitive_html(context)
if report.format == "html":
    return html.encode("utf-8")
if report.format == "pdf":
    return render_competitive_periodic_pdf(html, context)
raise BusinessException(message=f"不支持的报告格式: {report.format}", code=40060)
```

Worker 必须校验并消费接口受理时已提交的完整 fresh scope；LLM、作品引用、HTML、OSS 失败均不清空该快照。

- [ ] **Step 4: 运行 Worker/OSS 回归**

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\reports\test_report_generation_oss.py backend\tests\geo_monitoring\reports\test_periodic_report_regeneration.py backend\tests\geo_monitoring\reports\test_competitive_periodic_pdf.py
```

- [ ] **Step 5: 提交独立变更**

```powershell
git add backend/app/geo_monitoring/reports/storage.py backend/tests/geo_monitoring/reports/test_report_generation_oss.py backend/tests/geo_monitoring/reports/test_periodic_report_regeneration.py
git commit -m "feat(report): persist self contained weekly html"
```

### Task 6: 对齐预览、报告中心和下载契约

**Files:**
- Modify: `backend/tests/geo_monitoring/reports/test_report_preview_api.py`
- Modify: `backend/tests/geo_monitoring/reports/test_report_center_api.py`
- Modify: `backend/tests/geo_monitoring/reports/test_api.py`
- Modify: `backend/app/geo_monitoring/api/reports.py`
- Modify: `backend/app/geo_monitoring/reports/storage.py`

**Interfaces:**
- Consumes: 跨格式版本分组、HTML 正式产物。
- Produces: 可交互 preview、安全下载和正确的 `version_scope=latest`。

- [ ] **Step 1: 写 API 失败测试**

```python
def test_latest_groups_historical_pdf_and_new_html_as_one_chain(client, seeded):
    response = client.get(f"/api/geo-monitoring/projects/{seeded.project_id}/reports", params={"version_scope": "latest"})
    items = response.json()["data"]["items"]
    assert [item["generation_no"] for item in items] == [2]
    assert items[0]["format"] == "html"

def test_preview_is_interactive_and_network_closed(client, payload):
    response = client.post("/api/geo-monitoring/projects/1/reports/periodic/preview", json=payload)
    assert response.headers["cache-control"] == "no-store"
    assert "connect-src 'none'" in response.headers["content-security-policy"]
    assert 'id="trend-tooltip"' in response.text
```

- [ ] **Step 2: 运行失败测试**

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\reports\test_report_preview_api.py backend\tests\geo_monitoring\reports\test_report_center_api.py backend\tests\geo_monitoring\reports\test_api.py
```

- [ ] **Step 3: 修改 API 校验、latest 分区和安全头**

preview 使用 `preferred_periodic_format()` 校验；latest 窗口分区移除 `format`；下载继续依据报告行 `format` 返回正确媒体类型和原文件名。

- [ ] **Step 4: 运行 API 与报告中心回归**

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\reports\test_report_preview_api.py backend\tests\geo_monitoring\reports\test_report_center_api.py backend\tests\geo_monitoring\reports\test_api.py
```

- [ ] **Step 5: 提交独立变更**

```powershell
git add backend/app/geo_monitoring/api/reports.py backend/app/geo_monitoring/reports/storage.py backend/tests/geo_monitoring/reports/test_report_preview_api.py backend/tests/geo_monitoring/reports/test_report_center_api.py backend/tests/geo_monitoring/reports/test_api.py
git commit -m "feat(report): expose interactive html report lifecycle"
```

### Task 7: 文档、完整回归与 CodeGraph

**Files:**
- Create: `docs/change-notes/periodic-html-report-fresh-regeneration.md`
- Modify: `backend/tests/test_migration_baseline.py`

**Interfaces:**
- Consumes: Tasks 1～6 的最终契约。
- Produces: 功能分支交付记录、迁移基线和验证证据。

- [ ] **Step 1: 更新迁移基线并写 change-note**

change-note 必须写明：force 语义从父版本冻结重放变为请求周期 fresh 重算；新二期周报格式为 HTML；历史 PDF 保留；文件名 `(N)` 规则；第 1.2 节指标/核心词/平台筛选；organic 样本口径；API、原型、生命周期、README、配置与部署影响。

- [ ] **Step 2: 运行报告专项与迁移验证**

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\reports backend\tests\geo_monitoring\test_metric_engine.py backend\tests\test_migration_baseline.py --basetemp .pytest-tmp
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini heads
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini upgrade head --sql
```

- [ ] **Step 3: 运行静态文档与差异检查**

```powershell
rg -n "force_regenerate|competitive_periodic_v2|HTML|organic_brand|品牌导向" docs/change-notes/periodic-html-report-fresh-regeneration.md
git diff --check
git status --short
```

- [ ] **Step 4: 同步并检查 CodeGraph（仅仓库存在 `.codegraph/` 时）**

```powershell
codegraph status
codegraph sync
codegraph status
```

- [ ] **Step 5: 提交交付记录**

```powershell
git add docs/change-notes/periodic-html-report-fresh-regeneration.md backend/tests/test_migration_baseline.py
git commit -m "docs(report): document fresh html weekly reports"
```

## 13. 实施完成判定

只有同时满足以下条件才能声明完成：

1. force 请求在存在任意状态旧版本时都创建连续新版本，且每个新版本按本次请求周期 fresh 取数。
2. 新报告首次失败后的任务重试使用本行已冻结 scope，不发生数据漂移。
3. 新二期周报是可离线打开的自包含 HTML，历史 PDF 行与 OSS 对象逐项不变。
4. 第 1.2 节可切换八项指标、核心词和平台，悬停可查看具体数据与样本口径。
5. 第 1 章所有品牌/排名指标排除品牌导向问题，并与数据大盘 Metric Registry/Engine 口径一致。
6. 迁移、报告专项、Metric Engine 回归、离线 Alembic SQL、`git diff --check` 全部通过。
7. 功能分支只包含任务相关代码、测试、迁移、计划与 change-note，不包含总 API/原型文档的越权同步。
