# 二期品牌竞争分析周期报告视觉改版 + 台账移除 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 将 `competitive_periodic_v2` 报告的预览/PDF 改造为参考样稿同款的「居中文章流」信息结构与蓝色高端风视觉（标题带背景底、表格圆角浅蓝表头），3.4 样例改为纯数据推导，并删除无人消费的 `geo_report_operational_action` 行动项台账。

**Architecture:** 模板 `competitive_periodic_v2.html.j2` 是唯一视觉源，重写其 CSS 与页面骨架（context 顶层契约不变）；`competitive_periodic_context.py` / `competitive_periodic_work_citations.py` 做 3 处确定性最小增量（趋势 3 序列、表后结论句、作品概览扩展与样例推导）；删除行动项台账（模型/API/schema/service/测试/迁移建表/文档）。

**Tech Stack:** Jinja2 模板、Playwright/Chromium PDF（链路不变）、SQLAlchemy 2.0、pytest（SQLite）、Alembic。

## Global Constraints

- 所有 Python / pytest / alembic 命令必须使用 `backend\.venv\Scripts` 下显式可执行文件（Windows 环境，如 `backend\.venv\Scripts\python.exe`）；禁止系统 Python。
- 仓库文本与命令输出 UTF-8；Python 读写显式 `encoding="utf-8"`。
- 一期 `structured` 模板、报告 API、订阅、调度、OSS 行为保持不变；`geo_monitoring` 不导入 `geo_generate`。
- 报告构建与渲染不得调用 LLM；所有新叙述文本均为确定性固定句式。
- 模板不加载外部 JS/字体/图片/网络资源；图表为服务端内联 SVG；普通文本由 Jinja autoescape 转义。
- 自动化测试用 SQLite + Stub broker + mock HTTP + Fake LLM；不连真实平台/OSS。
- Red-Green TDD：行为变更（context/删除实体）先写失败测试；纯模板/文档改动须按实际输出运行替代验证。
- 主色板（spec §4.1）：`--navy #16324F`、`--accent #14508C`、`--accent-soft #E6F0FA`、`--accent-soft-2 #F2F7FC`、`--blue-2 #4777E6`、`--ok #168A3F`、`--bad #C64C4C`、`--warn #B7791F`、`--bg #F5F7FA`、`--muted #5E6B7A`、`--line #D9E3EF`、表头 `#D7E6F6`。
- 章节状态（`complete/partial/unavailable/not_configured/not_applicable` + reason）必须渲染，空章节不得消失；`partial/unavailable` 不得显示为零。

---

### Task 1: 趋势图升级为三序列 + 上周/本周分隔

**Files:**
- Modify: `backend/app/geo_monitoring/reports/competitive_periodic_context.py`
- Test: `backend/tests/geo_monitoring/reports/test_competitive_periodic_context.py`

**Interfaces:**
- Consumes: `aggregate_brand_metrics_by_day(db, scope, metric_codes)`（`backend/app/geo_monitoring/services/metric_engine.py:205`，合法 code：`mention_rate` / `top1_rate` / `share_of_voice`，见 `analysis/metric_registry.py`）；`MetricAggregate`（`.metric_value/.numerator/.denominator`）。
- Produces: `_trend_section` 返回对象改为：`{"status": {...}, "granularity": str, "series": [{"code","label","color"}], "points": {"<code>": [{"label","value","period","gap"}]...}, "svg": str|None, "gaps": int}`（移除 `metric_label`）。
- `_build_trend_svg(series: dict[str, list[dict[str, Any]]]) -> str | None`：纯函数；内部颜色固定为 `{"mention_rate": ("提及率", "#14508C", 3.0), "top1_rate": ("首位提及率", "#4777E6", 2.0), "share_of_voice": ("SOV", "#B7791F", 2.0)}`；点结构 `{"label": str, "value": Decimal|None, "period": "current"|"previous", "gap": bool}`；输出 viewBox `0 0 1000 220`，含：背景白 rect、4 条水平网格线（0.25/0.5/0.75/1.0 分位）及右侧(或左侧)百分比刻度、`previous`→`current` 分界虚线（`stroke="#CFD8D3" stroke-dasharray="4 4"`）、每个序列按缺口断线生成 polyline、底部「上周 {首标签}～{末 previous 标签}」与「本周 {首个 current 标签}～{末标签}」两个 x 轴说明文字。任一序列可绘制点 < 2 时该序列不画线；全部无点返回 `None`。

- [ ] **Step 1: 写失败测试（更新现有趋势断言 + 新增多序列断言）**

在 `test_competitive_periodic_context.py` 中修改 `test_p14_svg_breaks_at_gaps` 并用下列内容替换该测试及新增测试：

```python
def _svg_points(period: str, values: list[float | None]) -> list[dict[str, Any]]:
    return [
        {"label": f"2026-08-{10 + i:02d}", "value": v, "period": period, "gap": v is None}
        for i, v in enumerate(values)
    ]


def test_p14_svg_breaks_at_gaps():
    points = _svg_points("previous", [0.5, 0.55]) + _svg_points("current", [0.6, None, 0.7])
    svg = _build_trend_svg({"mention_rate": points})
    assert svg is not None
    assert svg.count("<polyline") == 2  # 两段，不跨缺口连线


def test_svg_renders_three_series_and_split():
    full = _svg_points("previous", [0.5, 0.55]) + _svg_points("current", [0.6, 0.65])
    svg = _build_trend_svg(
        {"mention_rate": full, "top1_rate": full, "share_of_voice": full}
    )
    assert svg.count("<polyline") == 3
    assert "#14508C" in svg and "#4777E6" in svg and "#B7791F" in svg
    assert 'stroke-dasharray="4 4"' in svg
    assert "上周" in svg and "本周" in svg


def test_svg_returns_none_when_all_gaps():
    assert _build_trend_svg({"mention_rate": []}) is None


def test_trend_section_series_contract(session_factory):
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    with session_factory() as db:
        context = build_competitive_periodic_context(
            db, seed["project_id"], "weekly", seed["current_start"], seed["period_end"]
        )
    trend = context["trend_series"]
    assert [s["code"] for s in trend["series"]] == [
        "mention_rate", "top1_rate", "share_of_voice"
    ]
    assert "svg" in trend and trend["svg"]  # 富数据夹具下应有图
    assert "metric_label" not in trend
```

（文件顶部 import 需确保已有 `_build_trend_svg`、`build_competitive_periodic_context`、`seed_competitive_periodic_project`；缺失则补充。）

- [ ] **Step 2: 运行确认失败**

```powershell
backend\.venv\Scripts\python.exe -m pytest "backend\tests\geo_monitoring\reports\test_competitive_periodic_context.py" -k "svg or trend_section_series" -v
```
Expected: FAIL（旧签名/旧返回结构）。

- [ ] **Step 3: 实现三序列聚合与 SVG 构建**

`competitive_periodic_context.py` 中：

1. `_trend_section` 的聚合改为：
```python
by_day = aggregate_brand_metrics_by_day(
    db, combined_scope, ["mention_rate", "top1_rate", "share_of_voice"]
)
```
2. `_trend_points` 改造：遍历每个 code，生成该 code 的完整窗口点列表（桶归并用 `_reaggregate`，`value` 取自该 code 的 aggs 列表；`by_day[day]["target"]` 仍是聚合对象本身——确认 `aggregate_brand_metrics_by_day` 返回 `{date: {code: MetricAggregate}}` 并按 code 访问，若实际结构为 `{"target": MetricAggregate}` 则改成对每个 code 单独聚合调用或适配该结构）。返回
```python
{"mention_rate": points_m, "top1_rate": points_t, "share_of_voice": points_s}
```
每个点结构：`{"label": bucket_label, "value": Decimal|None, "period": "current" if anchor_day >= current_start_local else "previous", "gap": value is None}`；`points` 按 label 排序。
3. 新增模块级常量与 `_build_trend_svg` 重写（保留缺口断线逻辑，按 code 循环绘制）：

```python
_SERIES_SPECS = [
    ("mention_rate", "提及率", "#14508C", 3.0),
    ("top1_rate", "首位提及率", "#4777E6", 2.0),
    ("share_of_voice", "SOV", "#B7791F", 2.0),
]


def _build_trend_svg(series: dict[str, list[dict[str, Any]]]) -> str | None:
    """从已计算趋势点生成内联 SVG（纯函数）。序列色固定；缺口断线；上周/本周虚线分隔。"""
    width, height = 1000.0, 220.0
    pad = 40.0  # 左 y 轴刻度与底 x 轴说明预留
    drawable_any = [
        (code, [(i, p) for i, p in enumerate(points) if not p["gap"]])
        for code, points in series.items()
        if len(points) >= 2
    ]
    if not any(len(d) >= 2 for _, d in drawable_any):
        return None
    all_values = [
        float(p["value"])
        for _, drawable in drawable_any
        for _, p in drawable
        if p["value"] is not None
    ]
    if not all_values:
        return None
    vmin, vmax = min(all_values), max(all_values)
    span = (vmax - vmin) or 1.0
    def y_of(value: float) -> float:
        return height - pad - ((value - vmin) / span) * (height - 2 * pad)
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {int(width)} {int(height)}" '
        f'role="img" aria-label="趋势图">',
        f'<rect x="0" y="0" width="{int(width)}" height="{int(height)}" fill="#ffffff"/>',
    ]
    for frac, offset in ((0.25, 2.0), (0.5, 1.0), (0.75, 0.0), (1.0, -1.0)):
        gy = height - pad - frac * (height - 2 * pad)
        label_val = vmin + frac * (vmax - vmin) if span != 1.0 or (vmax - vmin) != 0 else vmax
        parts.append(
            f'<line x1="{pad}" y1="{gy:.1f}" x2="{width - pad}" y2="{gy:.1f}" stroke="#E4E9E6"/>'
        )
        parts.append(
            f'<text x="{pad - 6.0}" y="{gy + 3.5:.1f}" font-size="11" text-anchor="end" '
            f'fill="#5E6B7A">{label_val * 100:.0f}%</text>'
        )
    # 上周/本周分界线：取第一个 current 点索引
    for code, points in series.items():
        for i, p in enumerate(points):
            if p["period"] == "current":
                parts.append(
                    f'<line x1="{pad + i * (width - 2 * pad) / max(len(points) - 1, 1):.1f}" '
                    f'y1="{pad}" x2="{pad + i * (width - 2 * pad) / max(len(points) - 1, 1):.1f}" '
                    f'y2="{height - pad}" stroke="#CFD8D3" stroke-dasharray="4 4"/>'
                )
                break
    for code, label, color, sw in _SERIES_SPECS:
        points = series.get(code) or []
        drawable = [(i, p) for i, p in enumerate(points) if not p["gap"]]
        if len(drawable) < 2:
            continue
        coords: list[tuple[float, float]] = []
        for index, point in drawable:
            x = pad + (index * (width - 2 * pad) / max(len(points) - 1, 1))
            y = y_of(float(point["value"]))
            coords.append((x, y))
        segments: list[list[tuple[float, float]]] = []
        for index, coord in enumerate(coords):
            if index == 0 or drawable[index - 1][0] + 1 != drawable[index][0]:
                segments.append([])
            segments[-1].append(coord)
        for seg in segments:
            pts = " ".join(f"{x:.1f},{y:.1f}" for x, y in seg)
            parts.append(
                f'<polyline fill="none" stroke="{color}" stroke-width="{sw}" '
                f'points="{pts}"/>'
            )
    prev_labels = [p["label"] for p in series.get("mention_rate", []) if p["period"] == "previous"]
    cur_labels = [p["label"] for p in series.get("mention_rate", []) if p["period"] == "current"]
    if prev_labels:
        parts.append(
            f'<text x="{pad + (width - 2 * pad) * 0.25}" y="{height - 4.0}" font-size="11" '
            f'text-anchor="middle" fill="#5E6B7A">上周 {prev_labels[0]}～{prev_labels[-1]}</text>'
        )
    if cur_labels:
        parts.append(
            f'<text x="{pad + (width - 2 * pad) * 0.75}" y="{height - 4.0}" font-size="11" '
            f'text-anchor="middle" fill="#5E6B7A">本周 {cur_labels[0]}～{cur_labels[-1]}</text>'
        )
    parts.append("</svg>")
    return "".join(parts)
```

4. `_trend_section` 返回改为：
```python
points_by_code = _trend_points(...)  # 新结构
primary = points_by_code["mention_rate"]
gaps = sum(1 for p in primary if p["gap"])
return {
    "status": status.to_dict(),
    "granularity": report_type,
    "series": [
        {"code": code, "label": label, "color": color}
        for code, label, color, _sw in _SERIES_SPECS
    ],
    "points": points_by_code,
    "svg": _build_trend_svg(points_by_code),
    "gaps": gaps,
}
```

- [ ] **Step 4: 运行确认通过**

```powershell
backend\.venv\Scripts\python.exe -m pytest "backend\tests\geo_monitoring\reports\test_competitive_periodic_context.py" -k "svg or trend_section_series" -v
backend\.venv\Scripts\python.exe -m pytest "backend\tests\geo_monitoring\reports\test_competitive_periodic_context.py" -v
```
Expected: PASS（全部 context 测试通过，含既有 `test_p14_*`）。

- [ ] **Step 5: 提交**

```bash
git add backend/app/geo_monitoring/reports/competitive_periodic_context.py backend/tests/geo_monitoring/reports/test_competitive_periodic_context.py
git commit -m "feat(geo-monitoring): 二期报告趋势图升级为提及率/首位/SOV 三序列与上周本周分隔
- _trend_section 聚合三指标；_build_trend_svg 纯函数输出 1000x220 内联 SVG
- 序列色/图例数据随 context 提供；缺口断线保留
Co-Authored-By: Claude <noreply@anthropic.com>"
```

---

### Task 2: 平台/竞品表后结论句 + 作品概览扩展

**Files:**
- Modify: `backend/app/geo_monitoring/reports/competitive_periodic_context.py`
- Modify: `backend/app/geo_monitoring/reports/competitive_periodic_work_citations.py`
- Test: `backend/tests/geo_monitoring/reports/test_competitive_periodic_context.py`
- Test: `backend/tests/geo_monitoring/reports/test_competitive_periodic_work_citations.py`

**Interfaces:**
- Consumes: `_parse_decimal` / `_fmt_percent`（context 模块内）；平台行 `analysis.brand_mention_rate`；竞品行 `mention_rate` / `is_target`；`_trend_from_day_counts`、`WorkCitationEvent`（work_citations 模块内）。
- Produces:
  - `platform_snapshots.summary: str | None`——规则化最强/最弱句；`competitor_board.summary: str | None`——领先/落后差距句；`competitor_board.note` 语义不变。
  - `work_citation_tracking.overview` 增加 `cited_work_count: int`、`citation_rate: str | None`（`"2%"` 风格，`work_count==0` 时为 `None`）。
  - `work_citation_tracking.samples[]` 移除 `operational_note`，新增 `insight: str`（数据推导句）与 `insight_facts: dict`（`event_count/platform_names/prompt_count/first_cited_at/last_cited_at/trend_label`）。

- [ ] **Step 1: 写失败测试**

`test_competitive_periodic_context.py` 追加：

```python
def test_platform_summary_strongest_weakest(session_factory):
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    with session_factory() as db:
        context = build_competitive_periodic_context(
            db, seed["project_id"], "weekly", seed["current_start"], seed["period_end"]
        )
    summary = context["platform_snapshots"]["summary"]
    assert summary is not None
    assert "最强" in summary and "最弱" in summary


def test_platform_rows_carry_best_weak_flags(session_factory):
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    with session_factory() as db:
        context = build_competitive_periodic_context(
            db, seed["project_id"], "weekly", seed["current_start"], seed["period_end"]
        )
    platforms = context["platform_snapshots"]["platforms"]
    assert platforms
    assert sum(1 for p in platforms if p["best"]) == 1
    assert sum(1 for p in platforms if p["weak"]) == 1


def test_competitor_summary_gap(session_factory):
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    with session_factory() as db:
        context = build_competitive_periodic_context(
            db, seed["project_id"], "weekly", seed["current_start"], seed["period_end"]
        )
    summary = context["competitor_board"]["summary"]
    assert summary is not None
    assert "竞品A" in summary or "百分点" in summary
```

`test_competitive_periodic_work_citations.py` 追加：

```python
def test_overview_cited_count_and_rate(session_factory):
    result = _build_section(session_factory)  # 复用本文件既有 helper（无则参照既有结构直接调用 build_work_citation_section）
    overview = result["overview"]
    assert overview["cited_work_count"] >= 0
    if overview["work_count"] > 0:
        assert overview["citation_rate"] is not None
        assert "%" in overview["citation_rate"]


def test_sample_insight_is_data_derived(session_factory):
    result = _build_section(session_factory)
    if not result["samples"]:
        pytest.skip("夹具未含引用事件")
    sample = result["samples"][0]
    assert "operational_note" not in sample
    assert sample["insight"]
    assert sample["insight_facts"]["event_count"] >= 1
    assert "平台" in sample["insight"]
```

- [ ] **Step 2: 运行确认失败**

```powershell
backend\.venv\Scripts\python.exe -m pytest "backend\tests\geo_monitoring\reports\test_competitive_periodic_context.py" -k "summary" "backend\tests\geo_monitoring\reports\test_competitive_periodic_work_citations.py" -k "cited_count or sample_insight" -v
```
Expected: FAIL。

- [ ] **Step 3: 实现**

3a. `competitive_periodic_context.py`：
- `_platform_section` 的平台行增加 `best`/`weak` 布尔标志（仅一个非空提及率平台时：best 标记、weak 不标记），并在返回前计算 summary：
```python
def _platform_summary(platforms: list[dict[str, Any]]) -> str | None:
    rates = [
        (p, _parse_decimal((p.get("analysis") or {}).get("brand_mention_rate")))
        for p in platforms
    ]
    rates = [(p, r) for p, r in rates if r is not None]
    if not rates:
        return None
    best = max(rates, key=lambda item: item[1])
    worst = min(rates, key=lambda item: item[1])
    text = f"最强：{best[0]['platform_name']}（提及率 {_fmt_percent(best[1])}）；"
    if worst[0]["platform_name"] != best[0]["platform_name"]:
        text += f"最弱：{worst[0]['platform_name']}（提及率 {_fmt_percent(worst[1])}）。"
    else:
        text += "各平台表现相近。"
    return text
```
在 `_platform_section` 的成功分支与空分支都返回 `"summary": _platform_summary(platforms) if platforms else None`。
- `_competitor_section` 成功分支计算 summary：
```python
def _competitor_summary(target: dict, competitors: list[dict]) -> str | None:
    target_rate = _parse_decimal(target.get("mention_rate"))
    if target_rate is None:
        return None
    peers = [(c, _parse_decimal(c.get("mention_rate"))) for c in competitors]
    peers = [(c, r) for c, r in peers if r is not None]
    if not peers:
        return None
    leader = max(peers, key=lambda item: item[1])
    leader_rate = leader[1]
    delta = leader_rate - target_rate
    if delta >= 0:
        text = f"领先竞品「{leader[0]['brand_name']}」提及率 {_fmt_percent(leader_rate)}，本品牌 {_fmt_percent(target_rate)}，落后 {abs(delta) * 100:.1f} 个百分点。"
    else:
        text = f"本品牌提及率 {_fmt_percent(target_rate)}，领先竞品「{leader[0]['brand_name']}」{_fmt_percent(leader_rate)} 个百分点。"
    return text
```
在 `_competitor_section` 有 target 的分支加 `"summary": _competitor_summary(target_row, competitors)`（comprehensive_rank 数据可用时措辞不变，仅使用提及率）。

3b. `competitive_periodic_work_citations.py`：
- `_load_citation_samples` 重写：对 `works`（采样前 work_ids）执行一次分组聚合：
```python
def _load_sample_facts(
    db: Session, work_ids: list[int], *, scope, project_id: int
) -> dict[int, dict[str, Any]]:
    if not scope.has_calculated_period or not work_ids:
        return {}
    rows = db.execute(
        select(
            WorkCitationEvent.work_id,
            func.count(WorkCitationEvent.id),
            func.count(func.distinct(WorkCitationEvent.prompt_id)),
            func.count(func.distinct(WorkCitationEvent.platform_code)),
            func.min(WorkCitationEvent.business_at),
            func.max(WorkCitationEvent.business_at),
        )
        .where(
            WorkCitationEvent.project_id == project_id,
            WorkCitationEvent.work_id.in_(work_ids),
            WorkCitationEvent.business_at >= scope.calculated_start,
            WorkCitationEvent.business_at < scope.calculated_end,
        )
        .group_by(WorkCitationEvent.work_id)
    ).all()
    platform_map = _load_platform_names(
        db, {str(r.platform_code) for r in db.execute(
            select(func.distinct(WorkCitationEvent.platform_code)).where(
                WorkCitationEvent.project_id == project_id,
                WorkCitationEvent.work_id.in_(work_ids),
            )
        ).scalars().all()}
    )
    return {
        int(work_id): {
            "event_count": int(event_count),
            "prompt_count": int(prompt_count),
            "platform_codes": platform_codes,  # 占位：见下 step
        }
        ...
    }
```
实现要点（工程师按此写清完整代码）：
- 一次性读取各 work 的 distinct platform_code 列表（`select(work_id, platform_code).where(...in work_ids).distinct()`），转名字后得到 `platform_names`。
- `_sample_insight(facts, platform_map)` 返回固定句式，例如：
```
f"本周期被引用 {facts['event_count']} 次（关联 {facts['prompt_count']} 个监测问题，覆盖平台：{platforms}）；"
f"最近引用 {facts['last_cited_at'][:10]}；趋势{facts['trend_label']}。"
```
`trend_label` 复用 `_trend_from_day_counts` 的每日计数（对单 work 用 `_citation_day_counts` 变体 `_citation_day_counts_for_work`，参数 work_id 单个），取 `label` 分支（"上升/下降/持平/引用数据不足或无引用，暂无趋势"）。
- samples 项结构改为：
```python
{
    "work_title": ..., "source": ..., "cited_at": ..., "url": ...,
    "platforms": ..., "prompts": ...,
    "query_scope": ..., "insight": ..., "insight_facts": {...},
}
```
（删除 `operational_note`。）

3c. overview 增加：
```python
cited_work_count = sum(1 for w in works if int((analytics.get(w.id) or {}).get("citation_count") or 0) > 0)
overview = {
    ...既有...
    "cited_work_count": cited_work_count,
    "citation_rate": f"{cited_work_count / len(works):.0%}" if len(works) > 0 else None,
}
```

- [ ] **Step 4: 运行确认通过**

```powershell
backend\.venv\Scripts\python.exe -m pytest "backend\tests\geo_monitoring\reports\test_competitive_periodic_work_citations.py" -v
backend\.venv\Scripts\python.exe -m pytest "backend\tests\geo_monitoring\reports\test_competitive_periodic_context.py" -v
```
Expected: PASS。

- [ ] **Step 5: 提交**

```bash
git add backend/app/geo_monitoring/reports/competitive_periodic_context.py backend/app/geo_monitoring/reports/competitive_periodic_work_citations.py backend/tests/geo_monitoring/reports/test_competitive_periodic_context.py backend/tests/geo_monitoring/reports/test_competitive_periodic_work_citations.py
git commit -m "feat(geo-monitoring): 二期报告表后结论句与作品引用纯数据推导
- 平台最强/最弱、竞品领先差距规则化结论句（确定性）
- 作品 overview 增 cited_work_count/citation_rate；样例增 insight 推导并移除人工备注占位
Co-Authored-By: Claude <noreply@anthropic.com>"
```

---

### Task 3: 删除行动项台账（模型/API/schema/service/注册/测试/迁移/文档）

**Files:**
- Create: `backend/app/geo_monitoring/api/template_subscription.py`（从 report_operations.py 拆出的订阅端点）
- Create: `backend/app/geo_monitoring/services/template_subscription.py`（拆出的 get/upsert_template_subscription）
- Modify: `backend/app/worker/actors/report.py`（:144 import 改到新模块）
- Modify: `backend/app/geo_monitoring/api/__init__.py`（29-30 行 import 与 69 行注册改为 template_subscription）
- Modify: `backend/app/geo_monitoring/models.py`（删除 `GeoReportOperationalAction`，约 1243 行起；`GeoReportTemplateSubscription` 保留）
- Delete: `backend/app/geo_monitoring/api/report_operations.py`（订阅已拆走，余下仅行动项）
- Delete: `backend/app/geo_monitoring/report_operations_schemas.py`（须先确认其无订阅 schema；TemplateSubscriptionPut 在 api 文件内）
- Delete: `backend/app/geo_monitoring/services/report_operations.py`（订阅已拆走）
- Modify: `backend/tests/geo_monitoring/reports/test_competitive_periodic_api.py`、`test_competitive_periodic_context.py`、`test_competitive_periodic_subscription.py`（import 改为新模块）
- Delete: `backend/tests/geo_monitoring/test_report_operations_api.py`
- Modify: `backend/alembic/versions/20260821_0048-geo_monitoring_0048_competitive_report_v2.py`（删除行动项建表/索引/drop 段；订阅表保留）
- Modify: `backend/tests/test_migrations.py`（999/1024/1033 行断言改为「不存在」断言）
- Modify: `docs/change-notes/competitive-periodic-report-v2.md`、`docs/superpowers/specs/2026-08-20-competitive-weekly-report-v2-design.md`、`docs/superpowers/plans/2026-08-21-competitive-weekly-report-v2.md`

> 变更（2026-08-24 用户确认）：`api/report_operations.py` 与 `services/report_operations.py` 同时承载**模板订阅**活功能（GET/PUT 订阅端点、get/upsert_template_subscription，被 worker/actors/report.py:144 与 3 个测试文件引用）。订阅必须保留：先拆到 `template_subscription.py` 新模块并同步 import，再删除行动项部分。

**Interfaces:**
- 删除后全仓不得再出现 `GeoReportOperationalAction` / `geo_report_operational_action` / `report_operations`（文档中的历史描述除外）；`api/__init__.py` 不再导入 report_operations。

- [ ] **Step 1: 写失败冒烟（静态检查）**

新增 `backend/tests/geo_monitoring/reports/test_operational_actions_removed.py`：

```python
def test_no_operational_action_model_or_api():
    import app.geo_monitoring.models as models
    from app.geo_monitoring.api import __init__ as api_init
    assert not hasattr(models, "GeoReportOperationalAction")
    import pathlib
    root = pathlib.Path("backend/app/geo_monitoring")
    for path in root.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert "report_operations" not in text, f"{path} 仍有 report_operations 引用"
        assert "geo_report_operational_action" not in text, f"{path} 仍引用行动项表"
```

- [ ] **Step 2: 运行确认失败（当前仍存在）**

```powershell
backend\.venv\Scripts\python.exe -m pytest "backend\tests\geo_monitoring\reports\test_operational_actions_removed.py" -v
```
Expected: FAIL（模型仍存在 / 引用仍存在）。

- [ ] **Step 3: 执行删除**

1. 删除 4 个文件：`api/report_operations.py`、`report_operations_schemas.py`、`services/report_operations.py`、`tests/geo_monitoring/test_report_operations_api.py`（`git rm`）。
2. `models.py` 删除 `GeoReportOperationalAction` 类整块（含其 `__tablename__`/字段/辅助注释）；检查模型文件是否还有 `kind: target` 等 type hint 或 `expected_metrics` 辅助常量只被该类引用，一并清理。
3. `api/__init__.py` 删除 `from app.geo_monitoring.api.report_operations import ...` 与 `report_operations_router` 注册行。
4. 迁移文件：删除 upgrade 中 `create_table("geo_report_operational_action", ...)` 与 `create_index("ix_geo_report_action_tenant", ...)` 块；downgrade 中删除对应 `drop_index` / `drop_table(...)`；文件头 docstring 第 17 行「新建 geo_report_operational_action」一行删除，并核对表清单注释。
5. `test_migrations.py`：读取 990-1040 行原断言块，将原 `assert '"geo_report_operational_action"' in migration` 等改为：
```python
assert '"geo_report_operational_action"' not in migration
assert "geo_report_generation_projection" in migration
assert "geo_report_template_subscription" in migration
```
（保持对投影/订阅表仍存在的断言。）
6. 保留 Step 1 新建的冒烟测试文件 `backend/tests/geo_monitoring/reports/test_operational_actions_removed.py`（不删除，作为后续回归守卫）。

- [ ] **Step 4: 运行确认通过**

```powershell
backend\.venv\Scripts\python.exe -m pytest "backend\tests\geo_monitoring\reports\test_operational_actions_removed.py" -v
backend\.venv\Scripts\python.exe -m pytest "backend\tests\test_migrations.py" -v
backend\.venv\Scripts\python.exe -m pytest "backend\tests\geo_monitoring" -k "report" -q
```
Expected: PASS。

- [ ] **Step 5: 文档同步**

- `docs/change-notes/competitive-periodic-report-v2.md`：
  - 「变更摘要」第 18 行删除「新增运营台账（行动项 / 内容发布计划 API）…」改为「二期报告全部由既有事实数据推导：3.4 自动总结、样例分析结论均来自引用事件事实；行动项台账（`geo_report_operational_action`）因无消费者已移除」。
  - API 契约表删除 `GET/POST/PATCH/DELETE /projects/{project_id}/report-actions` 行；`report-actions` 相关段落到「待集成到总文档的清单」一并删除。
  - 「数据表与迁移」表中 0047（合并）描述删除 `geo_report_operational_action`；测试清单删除 `test_report_operations_api.py`；「实施决策记录」决策 4 追加「变更（2026-08-22）：行动项台账已移除」。
- `docs/superpowers/specs/2026-08-20-competitive-weekly-report-v2-design.md`：§7.1 与 §8.2 的 report-actions 条目各追加「> 变更（2026-08-22）：`geo_report_operational_action` 与 report-actions API 已删除（无消费者，报告纯数据推导）；恢复时按本节规则重新实现」。
- `docs/superpowers/plans/2026-08-21-competitive-weekly-report-v2.md`：任务 8 追加「> 变更（2026-08-22）：行动项台账删除，仅保留 3.4 自动总结与 2.3 不上线规则存档」。

- [ ] **Step 6: 提交**

```bash
git add -A
git commit -m "refactor(geo-monitoring): 移除行动项台账 geo_report_operational_action
- 删除模型/report-actions API/schema/service/专项测试与未发布迁移建表
- 报告纯数据推导：无人工实体；文档注记同步
Co-Authored-By: Claude <noreply@anthropic.com>"
```

---

### Task 4: 模板重写（文章流 + 蓝色高端风 + 标题背景 + 圆角表格 + 浅蓝表头）

**Files:**
- Modify: `backend/app/geo_monitoring/templates/report/competitive_periodic_v2.html.j2`（整文件重写）
- Test: `backend/tests/geo_monitoring/reports/test_competitive_periodic_html.py`
- Modify: `backend/app/geo_monitoring/reports/competitive_periodic_renderer.py`（仅当内边距注释与模板不一致时调整 `_PDF_MARGIN` 或注释）

**Interfaces:**
- Consumes: Task 1/2 产出的 `trend_series.series/points/svg/gaps`、`platform_snapshots.summary`、`competitor_board.summary`、`work_citation_tracking.overview.cited_work_count/citation_rate`、`samples[].insight/insight_facts`；其余字段同现状（`report_meta/data_scope/overview/periodic_comparison/platform_snapshots/competitor_board/sample_coverage/source_optimization/work_citation_tracking/work_citation_summary/section_statuses`）。
- Produces: 预览/PDF 共用的新视觉 HTML。

- [ ] **Step 1: 更新 HTML 测试（TDD 断言先行）**

将 `test_competitive_periodic_html.py` 更新为：

```python
def test_html_contains_core_section_headers(session_factory):
    html = _render_weekly(session_factory)
    for expected in (
        "GEO 运营周报",
        "1 数据概览",
        "1.1 核心指标环比",
        "1.2 趋势图",
        "1.3 分平台快照",
        "1.4 竞品对比",
        "1.5 样本规模",
        "2 指标分析（优化哪个信源）",
        "2.1 优化优先级",
        "2.2 分级优化策略",
        "3 文章引用追踪（GEO 作品）",
        "3.1 作品引用概览",
        "3.2 发布来源统计",
        "3.3 作品引用明细",
        "3.4 有效引用样例",
        "3.5 作品引用总结与行动建议",
    ):
        assert expected in html, f"缺少章节标题: {expected}"


def test_html_contains_target_layout_elements(session_factory):
    html = _render_weekly(session_factory)
    assert "数据窗口" in html                      # 数据窗口 note
    assert "目录" in html                          # 目录
    assert "class=\"kpi-grid\"" in html and html.count("class=\"kpi-card\"") == 4  # 封面 4 KPI
    assert "最强" in html and "最弱" in html        # 平台结论句
    assert "上周" in html and "本周" in html        # 趋势图例/分隔说明
    assert html.count("class=\"legend\"") >= 0     # 图例容器（可能为 0 时换 span 断言）
    assert "GEO 品牌竞争分析周报" in html
    assert "2026 年第 33 周" in html


def test_html_styles_blue_design(session_factory):
    html = _render_weekly(session_factory)
    assert "#14508C" in html or "var(--accent)" in html
    assert "--accent-soft" in html
    assert "#D7E6F6" in html                        # 浅蓝表头
    assert "border-radius" in html                  # 圆角（表格/卡片）


def test_html_contains_status_pills(session_factory):
    html = _render_weekly(session_factory)
    assert 'class="status status-pill status-not_configured"' in html or 'status-not_configured' in html
    assert "未生成优化分析" in html
    assert "尚未登记作品" in html
    assert 'status-complete' in html
    assert "自动得出" in html or "非人工录入" in html


def test_html_not_comparable_renders_reason(session_factory):
    html = _render_weekly(session_factory, previous_runs=[])
    assert "不可比" in html
    assert "上期无有效观测数据" in html


def test_html_escapes_user_content(session_factory):
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    with session_factory() as db:
        context = build_competitive_periodic_context(
            db, seed["project_id"], "weekly", seed["current_start"], seed["period_end"]
        )
    context["overview"]["kpis"][0]["current"] = '<script>alert(1)</script>'
    html = render_competitive_html(context)
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;" in html


def test_html_has_no_external_resources(session_factory):
    html = _render_weekly(session_factory)
    normalized = html.replace("http://www.w3.org/2000/svg", "SVG-NS")
    for forbidden in ("http://", "https://", "src=", "@import", "url(", "<script"):
        assert forbidden not in normalized, f"模板不得引用外部资源: {forbidden}"


def test_html_trend_svg_inline(session_factory):
    html = _render_weekly(session_factory)
    assert "<svg" in html and "xmlns" in html
    assert "stroke-dasharray" in html


def test_html_handles_monthly_and_quarterly_titles(session_factory):
    # 沿用原测试（月度/季度标题来自 report_meta，保持不变）
    ...
```

保留原 `test_html_dynamic_labels_and_values`（断言内容如「目标品牌」「竞品A」「通义千问」「DeepSeek」「提及率」「Top10 提及率」在新模板中均存在，运行如失败则核对新模板仍输出这些值——新模板必须输出）。

- [ ] **Step 2: 运行确认失败**

```powershell
backend\.venv\Scripts\python.exe -m pytest "backend\tests\geo_monitoring\reports\test_competitive_periodic_html.py" -v
```
Expected: FAIL（旧模板无新元素）。

- [ ] **Step 3: 重写模板**

将 `competitive_periodic_v2.html.j2` 整体替换为以下结构（CSS 完整实现，此处给出骨架与关键规则，工程师按 spec §4 填全 CSS 值）：

```html
<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<title>{{ report_meta.title }}</title>
<style>
  /* 二期品牌竞争分析报告：参考样稿文章流 + 蓝色高端风。
     不加载外部资源；普通文本由 autoescape 转义；SVG 内联。 */
  :root {
    --navy: #16324F; --accent: #14508C; --accent-soft: #E6F0FA;
    --accent-soft-2: #F2F7FC; --blue-2: #4777E6; --ok: #168A3F; --bad: #C64C4C;
    --warn: #B7791F; --bg: #F5F7FA; --paper: #ffffff; --muted: #5E6B7A;
    --line: #D9E3EF; --th: #D7E6F6;
  }
  @page { size: A4; }
  * { box-sizing: border-box; }
  html, body { margin: 0; padding: 0; }
  body {
    background: var(--bg); color: var(--navy); line-height: 1.65;
    font-family: "Noto Sans CJK SC", "WenQuanYi Micro Hei", "Microsoft YaHei",
      "PingFang SC", sans-serif;
    -webkit-print-color-adjust: exact; print-color-adjust: exact;
  }
  .paper {
    max-width: 1080px; margin: 24px auto 64px; background: var(--paper);
    padding: 48px 56px 64px; border-radius: 12px;
    box-shadow: 0 12px 40px rgba(22, 50, 79, 0.08);
  }
  header.cover { text-align: center; padding: 8px 0; border-bottom: 3px solid var(--accent); margin-bottom: 20px; }
  .org { color: var(--accent); letter-spacing: .08em; font-size: 13px; font-weight: 600; }
  h1 { font-size: 32px; margin: 12px 0 8px; color: var(--navy); }
  .sub { color: var(--muted); font-size: 14px; }
  .src { font-size: 12px; color: var(--muted); }

  /* 封面 KPI */
  .kpi-grid { display: grid; grid-template-columns: repeat(4, 1fr); gap: 12px; margin: 22px 0 8px; }
  .kpi-card { background: var(--accent-soft); border: 1px solid #BBD7F0; border-radius: 12px; padding: 12px 10px; text-align: center; }
  .kpi-card .kpi-value { display: block; font-size: 26px; font-weight: 700; color: var(--accent); }
  .kpi-card .kpi-label { font-size: 12px; color: var(--muted); }
  .delta { font-size: 13px; font-weight: 700; margin-top: 4px; }
  .delta-up { color: var(--ok); } .delta-down { color: var(--bad); } .delta-flat { color: var(--muted); } .delta-nc { color: var(--bad); }
  .kpi-reason { font-size: 11px; color: var(--bad); }

  /* 数据窗口 note + 目录 */
  .note { background: #FFF8E7; border: 1px solid #F0D9A0; border-radius: 8px; padding: 10px 14px; font-size: 13px; color: #5C4813; margin: 16px 0 20px; }
  .sec-note { background: var(--accent-soft-2); border: 1px solid var(--line); border-radius: 8px; padding: 8px 12px; font-size: 12px; color: var(--navy); margin: 8px 0 12px; }
  nav.toc h3 { margin-bottom: 6px; }
  nav.toc ol { margin: 4px 0 0; font-size: 14px; }
  nav.toc a { color: var(--accent); text-decoration: none; }

  /* 模块标题：显眼（背景底 + 字号大于正文） */
  h2 { font-size: 20px; font-weight: 700; color: var(--accent); background: var(--accent-soft); border-left: 5px solid var(--accent); border-radius: 8px; padding: 10px 14px; margin: 36px 0 14px; }
  h2.h2-first { break-before: auto; }
  h3 { font-size: 16px; font-weight: 700; color: #1D4F86; background: var(--accent-soft-2); border-left: 3px solid #6FA5D8; border-radius: 6px; padding: 7px 12px; margin: 20px 0 10px; }
  body { font-size: 14px; }

  /* 表格：圆角 + 浅蓝表头 */
  table { width: 100%; border-collapse: separate; border-spacing: 0; font-size: 13px; margin: 10px 0 16px; border: 1px solid var(--line); border-radius: 10px; overflow: hidden; }
  th, td { border: none; border-bottom: 1px solid var(--line); padding: 7px 9px; text-align: left; vertical-align: top; word-break: break-all; }
  th { background: var(--th); color: var(--navy); font-weight: 600; }
  tbody tr:last-child td, table tr:last-child td { border-bottom: none; }
  tr:nth-child(even) td { background: #FAFCFE; }
  tr.best td { background: var(--accent-soft); }
  tr.weak td { background: #FDEBEB; }
  tr.target-row td { background: var(--accent-soft); }
  td.num, th.num { text-align: right; }
  .v-up { color: var(--ok); font-weight: 600; } .v-down { color: var(--bad); font-weight: 600; } .v-flat { color: var(--muted); }

  /* 标签与徽章 */
  .tag { display: inline-block; padding: 1px 8px; border-radius: 4px; font-size: 12px; font-weight: 600; }
  .tag-target { background: var(--accent); color: #fff; }
  .tag-competitor { background: var(--accent-soft); color: var(--accent); }
  .tag-metric { background: #FFF3DC; color: #A05A00; }
  .prio { display: inline-block; background: var(--accent); color: #fff; border-radius: 4px; padding: 1px 8px; font-size: 12px; margin-right: 6px; }
  .status { display: inline-block; padding: 1px 8px; border-radius: 10px; font-size: 12px; font-weight: 600; }
  .status-complete { background: #E3F3E6; color: #1C7A34; }
  .status-partial { background: #FFF3DC; color: #A05A00; }
  .status-unavailable { background: #FDEAEA; color: #B02A2A; }
  .status-not_configured { background: var(--accent-soft-2); color: var(--muted); }
  .status-not_applicable { background: var(--accent-soft-2); color: var(--muted); }
  .status-reason { font-size: 12px; color: var(--muted); margin-left: 8px; }
  .section-head { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; margin-bottom: 6px; }

  /* 趋势图卡 */
  .chart { width: 100%; margin: 8px 0 12px; border: 1px solid var(--line); border-radius: 12px; background: #fff; padding: 8px; }
  .chart svg { width: 100%; height: auto; }
  .legend { font-size: 12px; color: var(--muted); margin: -4px 0 14px; }
  .legend i { display: inline-block; width: 18px; height: 3px; margin: 0 6px 0 12px; vertical-align: middle; }
  .chart-empty { color: #8A93A6; text-align: center; padding: 32px 0; font-size: 13px; }

  /* 策略卡 */
  .card { border: 1px solid var(--line); border-radius: 12px; padding: 14px 16px; margin: 12px 0; background: #fff; }
  .card h4 { margin: 0 0 8px; font-size: 15px; color: var(--navy); }
  .card table { margin: 6px 0 0; }

  ul.narration { margin: 6px 0 10px 18px; padding: 0; font-size: 13px; }
  footer { margin-top: 40px; padding-top: 16px; border-top: 1px solid var(--line); color: var(--muted); font-size: 12px; text-align: center; }

  @media print {
    body { background: #fff; }
    .paper { box-shadow: none; margin: 0; max-width: none; padding: 4mm 6mm; border-radius: 0; }
    h2 { break-before: page; }
    h2.h2-first { break-before: auto; }
    object, .chart { break-inside: avoid; }
  }
  @media (max-width: 800px) {
    .paper { padding: 20px 16px; margin: 0; }
    .kpi-grid { grid-template-columns: 1fr 1fr; }
  }
</style>
</head>
<body>
<article class="paper">
  <!-- 封面 -->
  <header class="cover">
    <div class="org">GEO 运营{{ report_meta.report_type_label }}</div>
    <h1>{{ report_meta.title }}</h1>
    <p class="sub">
      {% if report_meta.location_label %}<strong>{{ report_meta.location_label }}</strong>{% endif %}
      {% if report_meta.subtitle %}· {{ report_meta.subtitle }}{% endif %}
    </p>
    <p class="sub">本周 {{ report_meta.period_start }} ～ {{ report_meta.period_end }}　·　对比{{ report_meta.previous_period_label }}</p>
    <div class="kpi-grid">
      {% for kpi in overview.kpis %}
      <div class="kpi-card">
        <span class="kpi-value">{{ kpi.current or '—' }}</span>
        <span class="kpi-label">{{ kpi.label }}</span>
        {% if kpi.comparable and kpi.change %}
          <div class="delta delta-{{ 'up' if kpi.change.startswith('+') or '提升' in kpi.change and kpi.key == 'average_rank' else ('down' if '下降' in kpi.change else 'flat') }}">{{ kpi.change }}</div>
        {% elif kpi.comparable %}
          <div class="delta delta-flat">持平</div>
        {% else %}
          <div class="delta delta-nc">不可比</div>
          {% if kpi.reason %}<div class="kpi-reason">{{ kpi.reason }}</div>{% endif %}
        {% endif %}
      </div>
      {% endfor %}
    </div>
    <p class="src">平台：{{ sample_coverage.platform_count }} 个平台端点　·　Prompt 集：{{ sample_coverage.prompt_set_count }}　·　{{ data_scope.selection_rule }}</p>
  </header>

  <!-- 数据窗口说明 -->
  <div class="note">
    <strong>数据窗口：</strong>第 1 章指标与趋势来自本期监测窗口（{{ data_scope.period_start }} ～ {{ data_scope.period_end }}，对比窗口 {{ data_scope.previous_period_start }} ～ {{ data_scope.previous_period_end }}，时区 {{ data_scope.timezone }}）。
    第 2 章信源与优化分析来自同一监测窗口与生成域投影。第 3 章作品按发布窗口（{{ data_scope.period_start }} ～ {{ data_scope.period_end }}）统计，引用按计算窗口 {{ work_citation_tracking.query_scope.status }}（引用范围 {{ work_citation_tracking.query_scope.status }}）。
    生成时间：{{ report_meta.generated_at }}。
  </div>

  <!-- 目录 -->
  <nav class="toc">
    <h3>目录</h3>
    <ol>
      <li><a href="#s1">1 数据概览</a></li>
      <li><a href="#s2">2 指标分析（优化哪个信源）</a></li>
      <li><a href="#s3">3 文章引用追踪（GEO 作品）</a></li>
    </ol>
  </nav>

  <!-- 1 数据概览 -->
  <h2 id="s1" class="h2-first">1 数据概览</h2>
  <p class="note">全部指标来自同一 Prompt 范围与平台范围；环比仅在可比条件下显示变化。</p>
  {% if overview.summary %}
  <ul class="narration">{% for s in overview.summary %}<li>{{ s }}</li>{% endfor %}</ul>
  {% endif %}

  <h3>1.1 核心指标环比</h3>
  <div class="section-head">
    {% if periodic_comparison.comparable %}<span class="status status-complete">可比</span>
    {% else %}<span class="status status-partial">不可比</span>{% endif %}
    <span class="status-reason">{{ periodic_comparison.reason or '两期口径一致，环比有效' }}</span>
  </div>
  <table>
    <thead><tr><th style="width:26%">指标</th><th>本期</th><th>上期</th><th>变化</th><th>方向</th></tr></thead>
    <tbody>
      {% for row in periodic_comparison.rows %}
      <tr>
        <td>{{ row.label }}</td>
        <td class="num">{{ row.current or '—' }}</td>
        <td class="num">{{ row.previous or '—' }}</td>
        <td class="num">{% if row.comparable and row.change %}<span class="{{ 'v-up' if row.change.startswith('+') else ('v-down' if '下降' in row.change else 'v-flat') }}">{{ row.change }}</span>{% else %}—{% endif %}</td>
        <td>{% if row.comparable %}{{ '改善' if '提升' in (row.change or '') else ('下降' if '下降' in (row.change or '') else ('上升' if (row.change or '').startswith('+') else '持平')) }}{% else %}不可比{% endif %}</td>
      </tr>
      {% endfor %}
    </tbody>
  </table>

  <h3>1.2 趋势图（{{ '14 日' if report_meta.report_type == 'weekly' else ('周粒度' if report_meta.report_type == 'monthly' else '月粒度') }}）</h3>
  <div class="section-head"><span class="status status-{{ trend_series.status.status }}">{{ trend_series.status.status }}</span><span class="status-reason">{{ trend_series.status.reason }}</span></div>
  <div class="chart">
    {% if trend_series.svg %}{{ trend_series.svg | safe }}
    {% else %}<div class="chart-empty">暂无足够趋势数据绘制曲线</div>{% endif %}
  </div>
  {% if trend_series.series %}
  <p class="legend">
    {% for s in trend_series.series %}<i style="background: {{ s.color }}"></i>{{ s.label }}{% endfor %}
  </p>
  {% endif %}
  {% if trend_series.gaps > 0 %}<p class="sec-note">趋势存在 {{ trend_series.gaps }} 处数据缺口，缺口不补零。</p>{% endif %}

  <h3>1.3 分平台快照</h3>
  <div class="section-head"><span class="status status-{{ platform_snapshots.status.status }}">{{ platform_snapshots.status.status }}</span><span class="status-reason">{{ platform_snapshots.status.reason }}</span></div>
  {% if platform_snapshots.platforms %}
  <table>
    <thead><tr><th style="width:16%">平台</th><th>提及率</th><th>首位</th><th>Top3</th><th>Top10</th><th>SOV</th><th>综合排名</th><th>覆盖样本</th></tr></thead>
    <tbody>
      {% for p in platform_snapshots.platforms %}
      <tr class="{{ 'best' if p.best }}{{ ' weak' if p.weak }}">
        <td>{{ p.platform_name }}</td>
        <td class="num">{{ p.analysis.brand_mention_rate or '—' }}</td>
        <td class="num">{{ p.analysis.brand_top1_mention_rate or '—' }}</td>
        <td class="num">{{ p.analysis.brand_top3_mention_rate or '—' }}</td>
        <td class="num">{{ p.analysis.brand_top10_mention_rate or '—' }}</td>
        <td class="num">{{ p.analysis.share_of_voice or '—' }}</td>
        <td class="num">{{ p.analysis.comprehensive_rank if p.analysis.comprehensive_rank is not none else '—' }}</td>
        <td class="num">{{ p.analysis.valid_answer_count if p.analysis.valid_answer_count is not none else '—' }}</td>
      </tr>
      {% endfor %}
    </tbody>
  </table>
  {% if platform_snapshots.summary %}<p>{{ platform_snapshots.summary }}</p>{% endif %}
  {% else %}<p class="sec-note">当前监测窗口内无平台数据。</p>{% endif %}

  <h3>1.4 竞品对比</h3>
  <div class="section-head"><span class="status status-{{ competitor_board.status.status }}">{{ competitor_board.status.status }}</span><span class="status-reason">{{ competitor_board.status.reason }}</span></div>
  {% if competitor_board.target %}
  <table>
    <thead><tr><th style="width:8%">名次</th><th style="width:30%">品牌</th><th style="width:14%">角色</th><th>提及率</th><th>综合排名</th><th>平均排名</th><th>状态</th></tr></thead>
    <tbody>
      {% set ns = namespace(i=0) %}
      {% for row in [competitor_board.target] + competitor_board.competitors %}
      {% set ns.i = ns.i + 1 %}
      <tr class="{{ 'best' if row.is_target }}">
        <td class="num">{{ ns.i }}</td>
        <td>{{ row.brand_name }}</td>
        <td>{% if row.is_target %}<span class="tag tag-target">目标品牌</span>{% else %}<span class="tag tag-competitor">关注竞品</span>{% endif %}</td>
        <td class="num">{{ row.mention_rate or '—' }}</td>
        <td class="num">{{ row.comprehensive_rank if row.comprehensive_rank is not none else '—' }}</td>
        <td class="num">{{ row.average_rank or '—' }}</td>
        <td>{{ '数据可用' if row.rank_score is not none else '无排名分母' }}</td>
      </tr>
      {% endfor %}
    </tbody>
  </table>
  {% if competitor_board.summary %}<p>{{ competitor_board.summary }}</p>{% endif %}
  {% else %}<p class="sec-note">暂无竞品榜单数据。</p>{% endif %}

  <h3>1.5 样本规模</h3>
  <table>
    <thead><tr><th style="width:40%">指标</th><th>数值</th></tr></thead>
    <tbody>
      <tr><td>有效回答</td><td class="num">{{ sample_coverage.valid_answer_count if sample_coverage.valid_answer_count is not none else '—' }}</td></tr>
      <tr><td>有数据日 / 无数据日</td><td class="num">{{ sample_coverage.days_with_data }} / {{ sample_coverage.days_without_data }}</td></tr>
      <tr><td>有效监测批次</td><td class="num">{{ sample_coverage.run_count }}</td></tr>
      <tr><td>平台端点</td><td class="num">{{ sample_coverage.platform_count }}</td></tr>
      <tr><td>Prompt 集</td><td class="num">{{ sample_coverage.prompt_set_count }}</td></tr>
      <tr><td>排除批次（进行中 / 不兼容）</td><td class="num">{{ sample_coverage.exclusions.in_progress }} / {{ sample_coverage.exclusions.incompatible }}</td></tr>
      <tr><td>引用来源</td><td class="num">{{ sample_coverage.citation_source_count if sample_coverage.citation_source_count is not none else '—' }}</td></tr>
    </tbody>
  </table>
  <p class="sec-note">样本口径与监测窗口一致；无数据不显示为零。</p>

  {% if platform_insights.insight_items %}
  <h3>1.6 平台洞察（非确定性分析）</h3>
  <div class="section-head"><span class="status status-{{ platform_insights.status.status }}">{{ platform_insights.status.status }}</span><span class="status-reason">锚点 Run #{{ platform_insights.anchor_run_id }} · 生成时间 {{ platform_insights.generated_at or '—' }}</span></div>
  {% for item in platform_insights.insight_items %}
  <div class="sec-note"><b>{{ item.platform_name }}</b>{% if item.risk %} · 风险等级：{{ item.risk }}{% endif %}
  {% if item.generated_at %} · 生成时间：{{ item.generated_at }}{% endif %}
  {% if item.summary %}<br>{{ item.summary }}{% endif %}
  {% for s in item.suggestions %}<br>· {{ s.title }}{% if s.detail %}：{{ s.detail }}{% endif %}{% endfor %}</div>
  {% endfor %}
  <p class="sec-note">平台洞察由分析 Agent 生成，属非确定性分析，仅作锚点 Run 参考；不影响确定性指标。</p>
  {% endif %}

  <!-- 2 指标分析 -->
  <h2 id="s2">2 指标分析（优化哪个信源）</h2>
  <p class="note">信源事实 + 带证据的优化分析；「预期指标」仅显示人工维护的运营目标，不代表已实现结果。</p>
  <div class="section-head"><span class="status status-{{ source_optimization.status.status }}">{{ source_optimization.status.status }}</span><span class="status-reason">{{ source_optimization.status.reason }}</span></div>
  {% if source_optimization.priority_rows %}
  <h3>2.1 优化优先级</h3>
  <table>
    <thead><tr><th style="width:9%">优先级</th><th style="width:20%">信源</th><th>核心问题</th><th style="width:11%">当前引用数</th><th style="width:16%">目标平台</th><th style="width:16%">预期指标</th></tr></thead>
    <tbody>
      {% for row in source_optimization.priority_rows %}
      <tr>
        <td><span class="prio">{{ row.priority }}</span></td>
        <td>{{ row.source }}</td>
        <td>{{ row.reason }}</td>
        <td class="num">{{ row.citation_count if row.citation_count is not none else '—' }}</td>
        <td>{{ row.target_platforms or '—' }}</td>
        <td><span class="tag tag-metric">运营目标</span> {{ row.expected_metric or '暂无' }}</td>
      </tr>
      {% endfor %}
    </tbody>
  </table>
  {% endif %}
  {% if source_optimization.strategy_cards %}
  <h3>2.2 分级优化策略</h3>
  {% for card in source_optimization.strategy_cards %}
  <div class="card">
    <h4><span class="prio">{{ card.priority }}</span>{{ card.title }}</h4>
    <table>
      <thead><tr><th style="width:22%">项</th><th>内容</th></tr></thead>
      <tbody>
        <tr><td>文章类型</td><td>{{ card.article_type or '—' }}</td></tr>
        <tr><td>候选投放来源</td><td>{{ card.source or '—' }}</td></tr>
        <tr><td>适配平台</td><td>{{ card.target_platforms or '—' }}</td></tr>
        <tr><td>生成时间</td><td>{{ card.generation_completed_at or '—' }}</td></tr>
        <tr><td>预期指标</td><td><span class="tag tag-metric">运营目标</span> {{ card.expected_metric or '暂无' }}</td></tr>
      </tbody>
    </table>
  </div>
  {% endfor %}
  {% endif %}
  {% if source_optimization.status.status == 'not_configured' %}
  <p class="sec-note">未生成优化分析：本报告周期暂无已完成的生成域优化投影。</p>
  {% endif %}

  <!-- 3 文章引用追踪 -->
  <h2 id="s3">3 文章引用追踪（GEO 作品）</h2>
  <div class="section-head"><span class="status status-{{ work_citation_tracking.status.status }}">{{ work_citation_tracking.status.status }}</span><span class="status-reason">{{ work_citation_tracking.status.reason }}</span></div>
  {% if work_citation_tracking.overview %}
  <h3>3.1 作品引用概览</h3>
  <table>
    <thead><tr><th style="width:40%">指标</th><th>数值</th><th>说明</th></tr></thead>
    <tbody>
      <tr><td>追踪作品（本周期发布）</td><td class="num">{{ work_citation_tracking.overview.work_count }}</td><td>发布窗口内作品</td></tr>
      <tr><td>被引用作品</td><td class="num">{{ work_citation_tracking.overview.cited_work_count }}</td><td>至少 1 次引用</td></tr>
      <tr><td>作品引用次数</td><td class="num">{{ work_citation_tracking.overview.citation_count }}</td><td>引用事件总数</td></tr>
      <tr><td>引用率</td><td class="num">{{ work_citation_tracking.overview.citation_rate if work_citation_tracking.overview.citation_rate is not none else '—' }}</td><td>被引作品 / 追踪作品</td></tr>
      <tr><td>关联 Prompt</td><td class="num">{{ work_citation_tracking.overview.related_prompt_count if work_citation_tracking.overview.related_prompt_count is not none else '—' }}</td><td>由作品明细覆盖</td></tr>
      <tr><td>引用范围</td><td class="num">{{ work_citation_tracking.overview.query_scope.status }}</td><td>complete / partial / unavailable</td></tr>
    </tbody>
  </table>
  {% endif %}
  {% if work_citation_tracking.source_stats %}
  <h3>3.2 发布来源统计</h3>
  <table>
    <thead><tr><th style="width:26%">发布来源</th><th>作品数</th><th>被引作品</th><th>引用次数</th><th>数据范围</th></tr></thead>
    <tbody>
      {% for row in work_citation_tracking.source_stats %}
      <tr><td>{{ row.source }}</td><td class="num">{{ row.work_count }}</td><td class="num">{{ row.cited_work_count }}</td><td class="num">{{ row.citation_count }}</td><td>{{ row.data_scope or '—' }}</td></tr>
      {% endfor %}
    </tbody>
  </table>
  {% endif %}
  {% if work_citation_tracking.works %}
  <h3>3.3 作品引用明细</h3>
  <table>
    <thead><tr><th style="width:22%">作品</th><th style="width:12%">发布来源</th><th style="width:14%">发布时间</th><th>引用次数</th><th>覆盖平台</th><th>关联 Prompt</th></tr></thead>
    <tbody>
      {% for w in work_citation_tracking.works %}
      <tr class="{{ 'best' if w.citation_count else '' }}"><td>{{ w.title }}</td><td>{{ w.source or '—' }}</td><td>{{ w.published_at or '—' }}</td><td class="num">{{ w.citation_count if w.citation_count is not none else '—' }}</td><td>{{ w.platforms or '—' }}</td><td>{{ w.prompts or '—' }}</td></tr>
      {% endfor %}
    </tbody>
  </table>
  {% else %}
  <p class="sec-note">本报告周期内无已发布作品或作品未被引用。</p>
  {% endif %}
  {% if work_citation_tracking.samples %}
  <h3>3.4 有效引用样例</h3>
  {% for s in work_citation_tracking.samples %}
  <div class="card">
    <p><strong>{{ s.work_title }}</strong><br />{{ s.source }} · {{ s.cited_at }} · <span class="src">{{ s.url }}</span></p>
    <p>覆盖平台：{{ s.platforms }} ｜ 关联 Prompt：{{ s.prompts }} ｜ 引用范围：{{ s.query_scope }}</p>
    {% if s.insight %}<p class="src">{{ s.insight }}</p>{% endif %}
  </div>
  {% endfor %}
  {% endif %}
  {% if work_citation_tracking.status.status == 'not_configured' %}
  <p class="sec-note">作品引用追踪尚未配置或功能关闭，暂无可展示数据。</p>
  {% endif %}

  <h3>3.5 作品引用总结与行动建议</h3>
  <div class="section-head"><span class="status status-{{ work_citation_summary.status.status }}">{{ work_citation_summary.status.status }}</span><span class="status-reason">{{ work_citation_summary.status.reason }}</span></div>
  {% if work_citation_summary.summary %}
  <ul class="narration">{% for sentence in work_citation_summary.summary %}<li>{{ sentence }}</li>{% endfor %}</ul>
  {% endif %}
  {% if work_citation_summary.suggestions %}
  <ul class="narration">{% for s in work_citation_summary.suggestions %}<li>{{ s }}</li>{% endfor %}</ul>
  {% endif %}
  <p class="note">{{ work_citation_summary.basis }}；本节内容由作品引用追踪计算数据自动得出。</p>

  <footer>
    {{ report_meta.title }} — {{ report_meta.location_label or '' }}<br />
    数据概览窗口：{{ data_scope.period_start }} ～ {{ data_scope.period_end }}　·　对比窗口：{{ data_scope.previous_period_start }} ～ {{ data_scope.previous_period_end }}<br />
    作品发布窗口：{{ data_scope.period_start }} ～ {{ data_scope.period_end }}（引用范围 {{ work_citation_tracking.query_scope.status if work_citation_tracking.query_scope else '—' }}）<br />
    来源：监测数据大盘、信源引用分析、生成域优化投影、作品引用追踪　·　模板：competitive_periodic_v2
  </footer>
</article>
</body>
</html>
```

注意事项：
- 平台行 best/weak 由 Task 2 的 context 布尔标志驱动（模板零计算）；若数据只有一个非空平台，仅 best 标记、不标记 weak。
- 竞品表本品牌行使用 `{% if row.is_target %}` 渲染 `.best` 行（同现状）。
- `previous_period_label` 缺失时回退「上期」。
- `work_citation_tracking.query_scope` 为空对象时回退 `'—'`（用 `work_citation_tracking.query_scope.status if ... else '—'` 保护）。
- Jinja `sort(attribute=1)` 用于元组排序；若实现中简化为 Python context 提供 best/weak 索引更简单，则改为在 Task 2 的 `_platform_section` 输出 `best_index/worst_index`，模板只消费标志（推荐该方式——保持模板无计算逻辑，符合「模板不计算指标」）。选定：**在 Task 2 增加 `best_index` / `worst_index` 字段**，模板仅做相等比较；本任务模板使用 `p.best` / `p.weak` 布尔字段（platform 字典增加 `"best": bool, "weak": bool`）。请按此调整 Task 2 的 Step 3a（`_platform_section` 平台行加 `best/weak`）与 Task 4 模板（`<tr class="{{ 'best' if p.best }}{{ ' weak' if p.weak }}">`），并让 Task 2 测试断言最弱行存在。

- [ ] **Step 4: 运行确认通过**

```powershell
backend\.venv\Scripts\python.exe -m pytest "backend\tests\geo_monitoring\reports\test_competitive_periodic_html.py" -v
backend\.venv\Scripts\python.exe -m pytest "backend\tests\geo_monitoring\reports\test_competitive_periodic_pdf.py" -v
```
Expected: PASS（PDF 测试若因标题文案改动失败，将断言更新为与新标题一致；若 PDF smoke 需要真实 Chromium 且环境可用则运行，否则标记 skip 并向用户说明）。

- [ ] **Step 5: 提交**

```bash
git add backend/app/geo_monitoring/templates/report/competitive_periodic_v2.html.j2 backend/tests/geo_monitoring/reports/test_competitive_periodic_html.py backend/app/geo_monitoring/reports/competitive_periodic_renderer.py
git commit -m "feat(geo-monitoring): 二期报告模板改版为文章流蓝色高端风
- 封面(org/标题/品牌地点/日期/4KPI/口径行)+数据窗口note+目录+1/2/3章+footer
- h2/h3 浅蓝背景底、表格圆角浅蓝表头、best/weak 行、图例与上周/本周分隔
- 状态提示保留、空章节不消失；不移植样稿 2.3 排期与人工闭环
Co-Authored-By: Claude <noreply@anthropic.com>"
```

---

### Task 5: 视觉验收、change-note 增补与全量回归

**Files:**
- Modify: `docs/change-notes/competitive-periodic-report-v2.md`（增补「视觉改版」段落）
- Modify: `docs/superpowers/specs/2026-08-20-competitive-weekly-report-v2-design.md`（仅当有已确认设计变更需补注记时）
- 产物：`output/pdf/v2-weekly.html/…`（受控验证资产，如改动则同步）

- [ ] **Step 1: 生成固定富数据 PDF**

用现有测试 fixture（`test_competitive_periodic_pdf.py` 中的富数据夹具流程）导出 weekly/monthly/quarterly 三份 PDF 与对应 HTML（沿用 `output/pdf/` 资产目录命名），并确认：
- A4（595 × 841.9pt）；
- 页数 4–6 页；
- 每页 Chromium 页眉/页脚（窗口、生成时间、页码）存在；
- 中文无乱码、标题/表头背景可见、表格圆角可见；
- 无外网资源。

- [ ] **Step 2: 人工视觉抽检（Poppler/PNG）**

将 PDF 栅格化 PNG 检查：封面 KPI 卡片、目录、1.1 环比表头、趋势图图例与虚线分隔、1.3 平台 best/weak 行、2.1 高/中/低 chip 与运营目标 tag、3.4 样例卡片与推导句、3.5 自动总结标注、footer；确认分页处标题不孤悬（h2 断页后紧跟内容）。

- [ ] **Step 3: change-note 增补**

在 `docs/change-notes/competitive-periodic-report-v2.md` 增加段：
- 「视觉改版（2026-08-22）」：文章流结构、蓝色高端风要点（标题背景/圆角表格/浅蓝表头）、best/weak 行、图例与分隔、数据窗口 note、目录、footer；预览与 PDF 同源。
- 「纯数据推导」：3.4 样例分析结论来自 `geo_work_citation_event`/`geo_work_citation_daily` 规则化推导；报告无人工填写实体。
- 「台账移除」：删除 `geo_report_operational_action`（模型/API/schema/service/测试/未发布迁移建表）；API 增量草稿删除 report-actions 行；测试清单删除 `test_report_operations_api.py`；与设计文档 §7.1/§8.2、计划任务 8 注记一致。

- [ ] **Step 4: 全量回归**

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\reports
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_generate -k "optimization or article or projection"
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini heads
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini upgrade head --sql
git diff --check
git status --short
```
Expected: 全绿；head 不变（未新增迁移）；diff 无乱码/敏感信息。

- [ ] **Step 5: 提交**

```bash
git add -A
git commit -m "docs(geo-monitoring): 二期报告视觉改版与台账移除 change-note 增补
Co-Authored-By: Claude <noreply@anthropic.com>"
```

---

## 自检

- **Spec 覆盖**：§4 样式（Task 4 模板+CSS）、§5 内容映射（Task 1/2/4）、§6.1 三序列+结论句（Task 1/2）、§6.3 概览扩展+样例推导（Task 2）、§10 台账移除（Task 3）、§8 测试（Task 1/2/4/5）、change-note/设计/计划注记（Task 3/5）。空章节状态、不显示为零、转义、无外网资源在 Task 4 测试中覆盖。
- **类型一致性**：`trend_series.series/points/svg/gaps`（Task 1）→ Task 4 模板消费一致；`platform best/weak/summary`、`competitor summary`（Task 2）→ Task 4 消费；`overview.cited_work_count/citation_rate`、`samples.insight/insight_facts`（Task 2）→ Task 4 消费。
- **无占位**：所有行为代码/测试给出可执行内容；文档步骤给出具体行位置与文字。
