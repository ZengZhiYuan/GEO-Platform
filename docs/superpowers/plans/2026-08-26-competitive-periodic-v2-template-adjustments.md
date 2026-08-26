# competitive_periodic_v2 模板调整 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 按已确认设计（`docs/superpowers/specs/2026-08-26-competitive-periodic-v2-template-adjustments-design.md`）调整二期竞争周期报告模板的 7 处行为：数据窗口说明去 query_scope、目录/标题编号、趋势图平滑、样本模块去「有数据日」、去章节分页空白、第 2 章标题与 2.1-2.4 模块口径。

**Architecture:** 后端 context 构建（`competitive_periodic_context.py`、`competitive_periodic_work_citations.py`）产出数据，Jinja2 模板（`competitive_periodic_v2.html.j2`）渲染。趋势 SVG 由纯函数 `_build_trend_svg` 生成，缺口断线改 Catmull-Rom 平滑曲线；2.4 样本从「按事件」改为「按作品」聚合（不要求本周发布）。API 与 context 字段契约保持稳定（`query_scope` / `data_scope` / `works` / `gaps` 保留），仅模板渲染与样本展示结构变化。

**Tech Stack:** Python 3.x / SQLAlchemy 2.0 / Jinja2 / pytest / SQLite 测试库

## Global Constraints

- 报告已确认仅周报（weekly），标题「上周」直接硬编码。
- context 的 `query_scope`、`data_scope`、`works`、`gaps` 字段不得删除（API 契约与 2.5 总结依赖）。
- 2.5 总结/建议基于**全部**作品计算，2.3 的 5 条截断只能在模板层做。
- 所有 pytest 命令必须使用 `backend/.venv/Scripts/python.exe`（Windows Git Bash 下路径不变）。
- 行为变更采用 Red-Green TDD；修改测试先运行确认失败。
- 文本与输出 UTF-8；不引入无关重构。
- 完成后必须新增监测侧 change-note：`docs/change-notes/competitive-periodic-v2-template-adjustments.md`。

---

### Task 1: 趋势图平滑曲线 + 缺口状态调整

**Files:**
- Modify: `backend/app/geo_monitoring/reports/competitive_periodic_context.py`（`_build_trend_svg` L347-437、`_trend_section` L440-499）
- Test: `backend/tests/geo_monitoring/reports/test_competitive_periodic_context.py`

**Interfaces:**
- Consumes: `_build_trend_svg(series: dict[str, list[dict]], report_type: str = "weekly") -> str | None`（现有签名不变）；`_svg_points` 测试助手。
- Produces: `_smooth_path(coords: list[tuple[float, float]]) -> str`（Catmull-Rom → 三次贝塞尔 `d` 属性字符串）；`_build_trend_svg` 输出 `<path>` 替代 `<polyline>`，跨缺口不断线。

- [ ] **Step 1: 改写失败测试（缺口断线 → 连续平滑曲线）**

将 `test_competitive_periodic_context.py` 中三个 SVG 测试改为断言平滑 `<path>`：

```python
def test_svg_connects_points_across_gaps():
    """无数据日不断线：跨缺口连成一条连续平滑曲线（不插值、不补零）。"""
    points = _svg_points("previous", [0.5, 0.55]) + _svg_points("current", [0.6, None, 0.7])
    svg = _build_trend_svg({"mention_rate": points})
    assert svg is not None
    assert svg.count("<polyline") == 0
    match = re.search(r'<path[^>]*d="([^"]+)"', svg)
    assert match is not None
    d = match.group(1)
    assert d.startswith("M ")
    assert d.count("C ") == 2  # 3 个数据点 → 2 段贝塞尔，跨缺口不断线


def test_svg_renders_three_smooth_series():
    full = _svg_points("previous", [0.5, 0.55]) + _svg_points("current", [0.6, 0.65])
    svg = _build_trend_svg(
        {"mention_rate": full, "top1_rate": full, "share_of_voice": full}
    )
    assert svg.count("<path") == 3
    assert "#14508C" in svg and "#4777E6" in svg and "#B7791F" in svg
    assert 'stroke-dasharray="4 4"' in svg
    # P2-6：上周/本周分隔虚线只输出一条（以 mention_rate 首个 current 点计算）
    assert svg.count("stroke-dasharray") == 1


def test_svg_flat_series_centered_not_bottom_aligned():
    """P2-3：全部同值点（span==0）时曲线画在绘图区垂直中点，不贴底边。"""
    full = _svg_points("previous", [0.5, 0.5]) + _svg_points("current", [0.5, 0.5])
    svg = _build_trend_svg({"mention_rate": full})
    assert svg is not None
    match = re.search(r'<path[^>]*d="([^"]+)"', svg)
    assert match is not None, "同值点也应画出曲线"
    coords = re.findall(r"([\d.]+),([\d.]+)", match.group(1))
    y_vals = [float(y) for _, y in coords]
    assert y_vals and all(abs(y - 110.0) < 1e-9 for y in y_vals), y_vals
    # 网格线标签按该常数输出（四线同值 50%，不再与底边混淆）
    assert svg.count("50%") == 4
```

同时更新 `test_weekly_trend_has_day_granularity_points`（约 L206-221）：在 `assert trend["gaps"] == 12` 后新增状态断言：

```python
    # 缺口不标记 partial：缺数据日为常态，状态保持 complete（gaps 字段保留供审计）
    assert trend["status"]["status"] == "complete"
```

- [ ] **Step 2: 运行测试确认失败**

Run: `backend/.venv/Scripts/python.exe -m pytest backend/tests/geo_monitoring/reports/test_competitive_periodic_context.py -k "svg or weekly_trend" -v`
Expected: FAIL（`<polyline` 仍存在、无 `<path`、status 为 partial）

- [ ] **Step 3: 实现平滑曲线**

在 `competitive_periodic_context.py` 的 `_build_trend_svg` 之前新增纯函数：

```python
def _smooth_path(coords: list[tuple[float, float]]) -> str:
    """Catmull-Rom 采样点 -> 三次贝塞尔路径（标准 1/6 控制点公式）。

    端点按首/末点重复做边界处理，折线变为连续平滑曲线；无数据日跳过
    （坐标只来自实际监测日），不插值、不补零。
    """
    if len(coords) < 2:
        return ""
    parts = [f"M {coords[0][0]:.1f},{coords[0][1]:.1f}"]
    for i in range(len(coords) - 1):
        p0 = coords[i - 1] if i > 0 else coords[i]
        p1 = coords[i]
        p2 = coords[i + 1]
        p3 = coords[i + 2] if i + 2 < len(coords) else p2
        cp1 = (p1[0] + (p2[0] - p0[0]) / 6.0, p1[1] + (p2[1] - p0[1]) / 6.0)
        cp2 = (p2[0] - (p3[0] - p1[0]) / 6.0, p2[1] - (p3[1] - p1[1]) / 6.0)
        parts.append(
            f"C {cp1[0]:.1f},{cp1[1]:.1f} {cp2[0]:.1f},{cp2[1]:.1f} "
            f"{p2[0]:.1f},{p2[1]:.1f}"
        )
    return " ".join(parts)
```

替换 `_build_trend_svg` 中的序列绘制循环（原 L407-427）：

```python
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
        # 连续平滑曲线：无数据日跳过点但不断线（跨缺口直连）
        parts.append(
            f'<path fill="none" stroke="{color}" stroke-width="{sw}" '
            f'd="{_smooth_path(coords)}"/>'
        )
```

同步更新 `_build_trend_svg` 模块 docstring（L350-355）：将「缺口断线」改为「无数据日跳过点但不断线，折线改平滑曲线」。

- [ ] **Step 4: 运行测试确认通过**

Run: `backend/.venv/Scripts/python.exe -m pytest backend/tests/geo_monitoring/reports/test_competitive_periodic_context.py -k "svg or weekly_trend" -v`
Expected: PASS

- [ ] **Step 5: 调整 `_trend_section` 状态（去缺口 partial）**

替换 `_trend_section` 中 L482-488 的状态计算：

```python
    primary = points_by_code["mention_rate"]
    gaps = sum(1 for p in primary if p["gap"])
    svg = _build_trend_svg(points_by_code, report_type)
    status = (
        section_status(SECTION_STATUS_COMPLETE, "complete", "趋势数据完整")
        if svg is not None
        else section_status(
            SECTION_STATUS_PARTIAL, "partial_gaps", "趋势数据不足，无法绘制曲线"
        )
    )
```

并将返回字典中的 `"svg": _build_trend_svg(points_by_code, report_type)` 改为 `"svg": svg`（复用变量）。

- [ ] **Step 6: 运行趋势与整文件测试**

Run: `backend/.venv/Scripts/python.exe -m pytest backend/tests/geo_monitoring/reports/test_competitive_periodic_context.py -v`
Expected: PASS（`gaps == 12` 断言仍通过，状态改为 complete）

- [ ] **Step 7: 提交**

```bash
git add backend/app/geo_monitoring/reports/competitive_periodic_context.py backend/tests/geo_monitoring/reports/test_competitive_periodic_context.py
git commit -m "feat(geo-monitoring): 周期报告趋势图无数据日连续平滑曲线并去掉缺口 partial 状态"
```

---

### Task 2: 模板调整（note/目录/标题/样本行/空白/2.1-2.3/页脚）+ 样本字段移除

**Files:**
- Modify: `backend/app/geo_monitoring/templates/report/competitive_periodic_v2.html.j2`
- Modify: `backend/app/geo_monitoring/reports/competitive_periodic_context.py`（`_sample_section` 移除 `days_with_data`/`days_without_data`）
- Test: `backend/tests/geo_monitoring/reports/test_competitive_periodic_html.py`、`backend/tests/geo_monitoring/reports/test_competitive_periodic_pdf.py`

**Interfaces:**
- Consumes: 现有模板 context（`report_meta`、`work_citation_tracking`、`sample_coverage`）。
- Produces: 模板渲染结果（章节标题、目录、数据窗口 note、样本表、2.1-2.3 表结构）；`sample_coverage` 不再含 `days_with_data`/`days_without_data`。

- [ ] **Step 1: 先改测试（模板输出断言）**

更新 `test_competitive_periodic_html.py`：

`test_html_contains_core_section_headers`（L33-53）期望列表改为：

```python
    for expected in (
        "GEO 运营周报",
        "1. 数据概览",
        "1.1 核心指标环比",
        "1.2 趋势图",
        "1.3 分平台快照",
        "1.4 竞品对比",
        "1.5 样本规模",
        "2. 文章引用追踪（GEO 作品）",
        "2.1 上周作品效果概览",
        "2.2 发布信源引用表现（上周新发）",
        "2.3 上周作品明细（节选）",
        "2.4 有效引用样本（含上周之前仍在生效的作品）",
        "2.5 作品引用总结与行动建议",
        "3. 指标分析（优化哪个信源）",
        "3.1 本期优化优先级",
        "3.2 逐信源优化方案",
    ):
        assert expected in html, f"缺少章节标题: {expected}"
```

`test_html_chapter_order_and_footer_source`（L56-63）改为：

```python
    assert html.index("2. 文章引用追踪（GEO 作品）") < html.index(
        "3. 指标分析（优化哪个信源）"
    )
```

新增测试（追加到文件末尾）：

```python
def test_html_template_adjustments(session_factory):
    """模板调整：目录编号不叠加、无有数据日、无 query_scope/引用范围/数据范围、无章节分页。"""
    html = _render_weekly(session_factory)
    # 目录：<ol> 自动编号 + 文本无手写数字 → "1. 数据概览"
    assert '<li><a href="#s1">数据概览</a></li>' in html
    assert '<li><a href="#s2">文章引用追踪（GEO 作品）</a></li>' in html
    assert '<li><a href="#s3">指标分析（优化哪个信源）</a></li>' in html
    # 数据窗口 note 与页脚不再暴露 query_scope 状态
    assert "query_scope" not in html
    assert "引用范围" not in html
    # 样本模块无「有数据日 / 无数据日」
    assert "有数据日" not in html
    # 2.2 无「数据范围」列
    assert "数据范围" not in html
    # 打印不再强制每章分页
    assert "break-before: page" not in html
```

`test_competitive_periodic_pdf.py`（L141）：`"1 数据概览"` 改为 `"1. 数据概览"`。

- [ ] **Step 2: 运行测试确认失败**

Run: `backend/.venv/Scripts/python.exe -m pytest backend/tests/geo_monitoring/reports/test_competitive_periodic_html.py backend/tests/geo_monitoring/reports/test_competitive_periodic_pdf.py -v`
Expected: FAIL（旧标题/旧文本仍渲染）

- [ ] **Step 3: 模板修改（competitive_periodic_v2.html.j2）**

3a. 数据窗口 note（L142）——删除 query_scope 段：

```html
    第 2 章作品按发布窗口（{{ report_meta.period_start }} ～ {{ report_meta.period_end }}）统计，引用按计算窗口（business_at 左闭右开）。
```

3b. 目录 `<li>` 去掉手写数字（L151-153）：

```html
      <li><a href="#s1">数据概览</a></li>
      <li><a href="#s2">文章引用追踪（GEO 作品）</a></li>
      <li><a href="#s3">指标分析（优化哪个信源）</a></li>
```

3c. 三个 h2 标题加「N. 」前缀（L158/253/325）：

```html
  <h2 id="s1" class="h2-first">1. 数据概览</h2>
  <h2 id="s2">2. 文章引用追踪（GEO 作品）</h2>
  <h2 id="s3">3. 指标分析（优化哪个信源）</h2>
```

3d. 1.5 样本表删除「有数据日 / 无数据日」行（L242，整行删除）。

3e. 打印规则删除每章分页（L98 整行删除 `h2 { break-before: page; }`，保留 `h2.h2-first` 规则）。

3f. 2.1 删除「引用范围」行（L266-267 两行删除）。

3g. 2.2 表头与单元格删除「数据范围」列（L276 表头删 `<th>数据范围</th>`；L279 行尾删 `<td>{{ row.data_scope or '—' }}</td>`）。

3h. 2.3 标题改「上周作品明细（节选）」+ 截断 5 条（L287-296）：

```html
  <h3>2.3 上周作品明细（节选）</h3>
  {% if work_citation_tracking.works %}
  {% if work_citation_tracking.works|length > 5 %}<p class="sec-note">按引用次数展示前 5 篇作品。</p>{% endif %}
  <table>
    <thead><tr><th style="width:22%">作品</th><th style="width:12%">发布来源</th><th style="width:14%">发布时间</th><th class="num">引用次数</th><th>覆盖平台</th><th>关联 Prompt</th></tr></thead>
    <tbody>
      {% for w in work_citation_tracking.works[:5] %}
      <tr><td>{{ w.title }}</td><td>{{ w.source or '—' }}</td><td>{{ w.published_at or '—' }}</td><td class="num">{{ w.citation_count if w.citation_count is not none else '—' }}</td><td>{{ w.platforms or '—' }}</td><td>{{ w.prompts or '—' }}</td></tr>
      {% endfor %}
    </tbody>
  </table>
  {% else %}
  <p class="sec-note">本报告周期内无已发布作品或作品未被引用。</p>
  {% endif %}
```

3i. 2.1/2.2/2.4 标题改（与测试断言一致）：

```html
  <h3>2.1 上周作品效果概览</h3>
  <h3>2.2 发布信源引用表现（上周新发）</h3>
  <h3>2.4 有效引用样本（含上周之前仍在生效的作品）</h3>
```

3j. 页脚（L379）删除引用范围：

```html
    作品发布窗口：{{ report_meta.period_start }} ～ {{ report_meta.period_end }}<br />
```

- [ ] **Step 4: context `_sample_section` 移除字段**

`competitive_periodic_context.py` `_sample_section`（L696-728）：删除 `current_day_count`、`days_with_data` 计算与 `days_without_data`，返回字典中删除两个字段。`snapshot` / `current_scope` 参数仍使用（`run_count` 等依赖）。

- [ ] **Step 5: 运行测试确认通过**

Run: `backend/.venv/Scripts/python.exe -m pytest backend/tests/geo_monitoring/reports/test_competitive_periodic_html.py backend/tests/geo_monitoring/reports/test_competitive_periodic_pdf.py backend/tests/geo_monitoring/reports/test_competitive_periodic_context.py -v`
Expected: PASS

- [ ] **Step 6: 提交**

```bash
git add backend/app/geo_monitoring/templates/report/competitive_periodic_v2.html.j2 backend/app/geo_monitoring/reports/competitive_periodic_context.py backend/tests/geo_monitoring/reports/test_competitive_periodic_html.py backend/tests/geo_monitoring/reports/test_competitive_periodic_pdf.py
git commit -m "feat(geo-monitoring): 周期报告模板调整（目录编号/数据窗口说明/样本口径/章节分页/第2章标题与模块）"
```

---

### Task 3: 2.4 有效引用样本 context 重构（按作品聚合）

**Files:**
- Modify: `backend/app/geo_monitoring/reports/competitive_periodic_work_citations.py`
- Test: `backend/tests/geo_monitoring/reports/test_competitive_periodic_work_citations.py`

**Interfaces:**
- Consumes: `_load_sample_facts`（现有，返回 event_count/prompt_count/platform_names/first/last_cited_at）、`format_local_datetime`、`_load_platform_names`、`scope`（`ResolvedCitationQueryScope`）。
- Produces: 新函数 `_load_cited_works(db, *, project_id, scope, run_ids) -> dict[int, TrackedWork]`、`_load_prompt_texts(db, *, project_id, scope, run_ids, work_ids) -> dict[int, list[str]]`；`build_work_citation_section` 的 `samples` 改为按作品聚合，字段：`work_id / work_title / publish_platform / published_at / not_published_this_period / url / citing_platforms / question_count / questions / citation_count / last_cited_at / query_scope`。

- [ ] **Step 1: 改写/新增失败测试**

`test_competitive_periodic_work_citations.py` 修改：

`test_work_citation_section_counts_published_works`（L131-135）断言改为：

```python
    # 有效引用样本：按作品聚合——1 个作品（2 条事件）→ 1 条样本
    assert len(section["samples"]) == 1
    sample = section["samples"][0]
    assert sample["url"] == "https://example.com/in-period"
    assert sample["work_title"] == "本期发布作品"
    assert sample["query_scope"] == "complete"
    assert sample["citation_count"] == 2
    assert sample["publish_platform"] == "示例站点"
    assert sample["not_published_this_period"] is False
    assert sample["citing_platforms"] == ["DeepSeek", "通义千问"]
    assert sample["question_count"] == 2
    assert sample["questions"] == ["Prompt #1", "Prompt #2"]  # 未建 Prompt 行 → 回退占位
```

`test_work_citation_sample_facts_platforms_limited_to_window`（L433-437）断言改为：

```python
    assert len(section["samples"]) == 1
    sample = section["samples"][0]
    assert sample["citing_platforms"] == ["通义千问"]
    assert "DeepSeek" not in sample["citing_platforms"]
```

`test_sample_insight_is_data_derived`（L587-595）整函数替换为：

```python
def test_sample_card_fields_are_data_derived(session_factory, monkeypatch):
    result = _build_section(session_factory, monkeypatch)
    if not result["samples"]:
        pytest.skip("夹具未含引用事件")
    sample = result["samples"][0]
    assert sample["work_title"]
    assert sample["publish_platform"]
    assert sample["url"]
    assert sample["citing_platforms"]
    assert sample["question_count"] >= 1
    assert sample["questions"]
    assert sample["citation_count"] >= 1
    assert sample["last_cited_at"] != "—"
```

新增测试（追加到文件末尾，需 `from datetime import date` 已有、`datetime` 已有）：

```python
def test_sample_includes_previously_published_work_cited_this_week(session_factory, monkeypatch):
    """2.4 口径：只限制本周有引用，不限制本周发布——上周发布作品本周被引也进样本。"""
    _set_projection_read(monkeypatch, False)
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    with session_factory() as db:
        old_work = TrackedWork(
            project_id=seed["project_id"],
            title="上周发布作品",
            source_url="https://example.com/old",
            normalized_url="https://example.com/old",
            url_match_version=1,
            url_match_hash="hash-old",
            normalized_domain="example.com",
            source_name="示例站点",
            source_type="news_media",
            published_at=datetime(2026, 8, 3, 10, 0, 0, tzinfo=SHANGHAI),
            published_at_source="article_record",
            link_status="normal",
        )
        db.add(old_work)
        db.flush()
        db.add(
            WorkCitationEvent(
                project_id=seed["project_id"],
                work_id=old_work.id,
                observation_id=old_work.id * 1000 + 1,
                run_id=1,
                prompt_id=1,
                platform_code="qwen",
                business_at=datetime(2026, 8, 13, 9, 0, 0, tzinfo=SHANGHAI),
                stat_date=date(2026, 8, 13),
                matched_citation_count=1,
                projection_version=1,
                source_fact_schema_version=1,
            )
        )
        db.commit()
    with session_factory() as db:
        section = build_work_citation_section(
            db, seed["project_id"], seed["current_start"], seed["period_end"]
        )
    assert len(section["samples"]) == 1
    sample = section["samples"][0]
    assert sample["work_title"] == "上周发布作品"
    assert sample["not_published_this_period"] is True
    assert sample["published_at"] == "2026-08-03 10:00:00"


def test_sample_questions_list_full_prompt_text(session_factory, monkeypatch):
    """问题清单：窗口内去重后的完整 prompt_text。"""
    _set_projection_read(monkeypatch, False)
    seed = seed_competitive_periodic_project(
        session_factory,
        report_type="weekly",
        prompt_specs=[
            {"code": "p1", "text": "哪个文旅品牌更值得推荐？"},
            {"code": "p2", "text": "哪个主题乐园更值得去？"},
        ],
    )
    p1, p2 = seed["prompt_ids"]
    with session_factory() as db:
        work = TrackedWork(
            project_id=seed["project_id"],
            title="双问题作品",
            source_url="https://example.com/two",
            normalized_url="https://example.com/two",
            url_match_version=1,
            url_match_hash="hash-two",
            normalized_domain="example.com",
            source_name="示例站点",
            source_type="news_media",
            published_at=datetime(2026, 8, 12, 10, 0, 0, tzinfo=SHANGHAI),
            published_at_source="article_record",
            link_status="normal",
        )
        db.add(work)
        db.flush()
        for prompt_id, platform, day in ((p1, "qwen", 13), (p2, "deepseek", 14), (p1, "qwen", 15)):
            db.add(
                WorkCitationEvent(
                    project_id=seed["project_id"],
                    work_id=work.id,
                    observation_id=work.id * 1000 + day,
                    run_id=1,
                    prompt_id=prompt_id,
                    platform_code=platform,
                    business_at=datetime(2026, 8, day, 9, 0, 0, tzinfo=SHANGHAI),
                    stat_date=date(2026, 8, day),
                    matched_citation_count=1,
                    projection_version=1,
                    source_fact_schema_version=1,
                )
            )
        db.commit()
    with session_factory() as db:
        section = build_work_citation_section(
            db, seed["project_id"], seed["current_start"], seed["period_end"]
        )
    sample = section["samples"][0]
    assert sample["question_count"] == 2
    assert sample["questions"] == ["哪个文旅品牌更值得推荐？", "哪个主题乐园更值得去？"]


def test_samples_sorted_by_citation_count_desc_and_limited(session_factory, monkeypatch):
    """样本最多 5 条，引用次数降序。"""
    _set_projection_read(monkeypatch, False)
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    with session_factory() as db:
        obs_seq = [0]
        works: list[TrackedWork] = []
        for i in range(6):
            w = TrackedWork(
                project_id=seed["project_id"],
                title=f"作品{i}",
                source_url=f"https://example.com/w{i}",
                normalized_url=f"https://example.com/w{i}",
                url_match_version=1,
                url_match_hash=f"hash-w{i}",
                normalized_domain="example.com",
                source_name="示例站点",
                source_type="news_media",
                published_at=datetime(2026, 8, 12, 10, 0, 0, tzinfo=SHANGHAI),
                published_at_source="article_record",
                link_status="normal",
            )
            db.add(w)
            works.append(w)
        db.flush()
        for i, w in enumerate(works):
            for _ in range(6 - i):  # 作品0 被引 6 次 … 作品5 被引 1 次
                obs_seq[0] += 1
                db.add(
                    WorkCitationEvent(
                        project_id=seed["project_id"],
                        work_id=w.id,
                        observation_id=w.id * 1000 + obs_seq[0],
                        run_id=1,
                        prompt_id=1,
                        platform_code="qwen",
                        business_at=datetime(2026, 8, 13, 9, 0, 0, tzinfo=SHANGHAI),
                        stat_date=date(2026, 8, 13),
                        matched_citation_count=1,
                        projection_version=1,
                        source_fact_schema_version=1,
                    )
                )
        db.commit()
    with session_factory() as db:
        section = build_work_citation_section(
            db, seed["project_id"], seed["current_start"], seed["period_end"]
        )
    samples = section["samples"]
    assert len(samples) == 5
    assert [s["work_title"] for s in samples] == ["作品0", "作品1", "作品2", "作品3", "作品4"]
    assert [s["citation_count"] for s in samples] == [6, 5, 4, 3, 2]


def test_sample_missing_published_at_renders_dash(session_factory, monkeypatch):
    """发布时间缺失：显示「—」，不标注非上周新发。"""
    _set_projection_read(monkeypatch, False)
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    with session_factory() as db:
        work = TrackedWork(
            project_id=seed["project_id"],
            title="无发布时间作品",
            source_url="https://example.com/no-pub",
            normalized_url="https://example.com/no-pub",
            url_match_version=1,
            url_match_hash="hash-no-pub",
            normalized_domain="example.com",
            source_name="示例站点",
            source_type="news_media",
            published_at=None,
            link_status="normal",
        )
        db.add(work)
        db.flush()
        db.add(
            WorkCitationEvent(
                project_id=seed["project_id"],
                work_id=work.id,
                observation_id=work.id * 1000 + 1,
                run_id=1,
                prompt_id=1,
                platform_code="qwen",
                business_at=datetime(2026, 8, 13, 9, 0, 0, tzinfo=SHANGHAI),
                stat_date=date(2026, 8, 13),
                matched_citation_count=1,
                projection_version=1,
                source_fact_schema_version=1,
            )
        )
        db.commit()
    with session_factory() as db:
        section = build_work_citation_section(
            db, seed["project_id"], seed["current_start"], seed["period_end"]
        )
    sample = section["samples"][0]
    assert sample["published_at"] == "—"
    assert sample["not_published_this_period"] is False
```

- [ ] **Step 2: 运行测试确认失败**

Run: `backend/.venv/Scripts/python.exe -m pytest backend/tests/geo_monitoring/reports/test_competitive_periodic_work_citations.py -v`
Expected: FAIL（samples 仍按事件返回 2 条、缺新字段）

- [ ] **Step 3: 实现 context 重构**

`competitive_periodic_work_citations.py`：

3a. 顶部导入增加 `Prompt`（L21-26 的 models 导入中加入）：

```python
from app.geo_monitoring.models import (
    AIPlatform,
    Prompt,
    TrackedWork,
    WorkCitationDaily,
    WorkCitationEvent,
)
```

3b. 新增两个 helper（放在 `_load_sample_facts` 之后）：

```python
def _load_cited_works(
    db: Session,
    *,
    project_id: int,
    scope,
    run_ids: tuple[int, ...] | None = None,
) -> dict[int, TrackedWork]:
    """计算窗口内有引用事件的作品（含上周之前发布的），work_id -> TrackedWork。"""
    conditions = [
        WorkCitationEvent.project_id == project_id,
        WorkCitationEvent.business_at >= scope.calculated_start,
        WorkCitationEvent.business_at < scope.calculated_end,
    ]
    if run_ids:
        conditions.append(WorkCitationEvent.run_id.in_(tuple(run_ids)))
    work_ids = [
        int(row[0])
        for row in db.execute(
            select(func.distinct(WorkCitationEvent.work_id)).where(*conditions)
        ).all()
    ]
    if not work_ids:
        return {}
    works = db.execute(
        select(TrackedWork).where(
            TrackedWork.project_id == project_id,
            TrackedWork.is_deleted.is_(False),
            TrackedWork.id.in_(work_ids),
        )
    ).scalars().all()
    return {w.id: w for w in works}


def _load_prompt_texts(
    db: Session,
    *,
    project_id: int,
    scope,
    run_ids: tuple[int, ...] | None = None,
    work_ids: list[int],
) -> dict[int, list[str]]:
    """每作品窗口内涉及问题：去重 prompt_id 的完整 prompt_text（按首次引用时间排序）。"""
    conditions = [
        WorkCitationEvent.project_id == project_id,
        WorkCitationEvent.work_id.in_(work_ids),
        WorkCitationEvent.business_at >= scope.calculated_start,
        WorkCitationEvent.business_at < scope.calculated_end,
    ]
    if run_ids:
        conditions.append(WorkCitationEvent.run_id.in_(tuple(run_ids)))
    rows = db.execute(
        select(
            WorkCitationEvent.work_id,
            WorkCitationEvent.prompt_id,
            func.min(WorkCitationEvent.business_at),
        )
        .where(*conditions)
        .group_by(WorkCitationEvent.work_id, WorkCitationEvent.prompt_id)
        .order_by(
            WorkCitationEvent.work_id,
            func.min(WorkCitationEvent.business_at),
            WorkCitationEvent.prompt_id,
        )
    ).all()
    prompt_ids = {int(row[1]) for row in rows}
    prompt_map: dict[int, str] = {}
    if prompt_ids:
        prompt_map = {
            int(pid): text
            for pid, text in db.execute(
                select(Prompt.id, Prompt.prompt_text).where(
                    Prompt.id.in_(tuple(prompt_ids))
                )
            ).all()
        }
    result: dict[int, list[str]] = {}
    for work_id, prompt_id, _first_at in rows:
        result.setdefault(int(work_id), []).append(
            prompt_map.get(int(prompt_id)) or f"Prompt #{int(prompt_id)}"
        )
    return result
```

3c. 重写 `_load_citation_samples`（整函数替换 L225-294，去掉 `works` 参数与 insight 逻辑）：

```python
def _load_citation_samples(
    db: Session,
    *,
    scope,
    project_id: int,
    timezone: str = "Asia/Shanghai",
    period_start: datetime,
    period_end: datetime,
    limit: int = _SAMPLE_LIMIT,
    run_ids: tuple[int, ...] | None = None,
) -> list[dict[str, Any]]:
    """有效引用样本：计算窗口内有引用事件的作品，按引用次数降序取前 ``limit``。

    作品口径不要求本周发布（含上周之前发布、本周仍被引用的作品）；
    每条样本展示发布平台 / 发布时间（非本周新发标注）/ URL / 引用平台 / 问题清单。
    """
    if not scope.has_calculated_period:
        return []
    cited = _load_cited_works(db, project_id=project_id, scope=scope, run_ids=run_ids)
    if not cited:
        return []
    work_ids = list(cited)
    facts = _load_sample_facts(
        db, work_ids, scope=scope, project_id=project_id, run_ids=run_ids
    )
    questions_by_work = _load_prompt_texts(
        db, project_id=project_id, scope=scope, run_ids=run_ids, work_ids=work_ids
    )
    rows: list[dict[str, Any]] = []
    for work_id, work in cited.items():
        f = facts.get(work_id) or {}
        published = work.published_at
        questions = questions_by_work.get(work_id) or []
        rows.append(
            {
                "work_id": work.id,
                "work_title": work.title,
                "publish_platform": work.source_name or work.normalized_domain,
                "published_at": format_local_datetime(published, timezone),
                "not_published_this_period": bool(
                    published is not None
                    and not (period_start <= published < period_end)
                ),
                "url": work.source_url,
                "citing_platforms": sorted(f.get("platform_names") or []),
                "question_count": len(questions),
                "questions": questions,
                "citation_count": int(f.get("event_count") or 0),
                "last_cited_at": format_local_datetime(f.get("last_cited_at"), timezone),
                "query_scope": scope.status,
            }
        )
    rows.sort(
        key=lambda r: (
            -r["citation_count"],
            facts.get(r["work_id"], {}).get("last_cited_at") or "",
            r["work_id"],
        )
    )
    return rows[:limit]
```

3d. 更新调用点 `build_work_citation_section`（L610-617）：

```python
        "samples": _load_citation_samples(
            db,
            scope=scope,
            project_id=project_id,
            timezone=timezone,
            period_start=period_start,
            period_end=period_end,
            run_ids=run_ids,
        ),
```

3e. 同步更新模块 docstring（L1-10）与 `_load_citation_samples` 旧 docstring 中「样例」描述为「按作品聚合」；删除不再被引用的死代码 `_build_sample_insight`（L181-222）与 `_citation_day_counts_for_work`（L655-672）——二者仅被旧样例逻辑使用，`_trend_from_day_counts` / `_citation_day_counts` 仍被 2.5 总结使用，保留。

- [ ] **Step 4: 运行测试确认通过**

Run: `backend/.venv/Scripts/python.exe -m pytest backend/tests/geo_monitoring/reports/test_competitive_periodic_work_citations.py -v`
Expected: PASS（含 4 个新测试）

- [ ] **Step 5: 全文件回归 + 提交**

Run: `backend/.venv/Scripts/python.exe -m pytest backend/tests/geo_monitoring/reports/test_competitive_periodic_work_citations.py backend/tests/geo_monitoring/reports/test_periodic_report_regeneration.py -q`
Expected: PASS（regeneration 测试 L851 `sample.get("query_scope") == "complete"` 依赖保留的 query_scope 字段）

```bash
git add backend/app/geo_monitoring/reports/competitive_periodic_work_citations.py backend/tests/geo_monitoring/reports/test_competitive_periodic_work_citations.py
git commit -m "feat(geo-monitoring): 周期报告有效引用样本改为按作品聚合（含非本周新发作品与问题清单）"
```

---

### Task 4: 2.4 样本卡片模板 + 2.3 截断的 seeded HTML 测试

**Files:**
- Modify: `backend/app/geo_monitoring/templates/report/competitive_periodic_v2.html.j2`（2.4 卡片）
- Test: `backend/tests/geo_monitoring/reports/test_competitive_periodic_html.py`

**Interfaces:**
- Consumes: Task 3 产出的 `samples` 字段（`work_title / publish_platform / published_at / not_published_this_period / url / citing_platforms / question_count / questions / citation_count / last_cited_at`）；`works` 全量列表（模板层切片）。
- Produces: 渲染后的 2.4 卡片与 2.3 节选表。

- [ ] **Step 1: 写失败测试（seeded HTML）**

在 `test_competitive_periodic_html.py` 末尾追加（顶部 import 增加 `datetime` 与 `ZoneInfo`——若文件尚未 import；当前仅 import `datetime`）：

```python
def _set_projection_read(monkeypatch, enabled: bool) -> None:
    from app.core.config import get_settings

    monkeypatch.setenv(
        "WORK_CITATION_PROJECTION_READ_ENABLED", str(enabled).lower()
    )
    monkeypatch.setenv(
        "WORK_CITATION_PROJECTION_ENABLED", str(enabled).lower()
    )
    get_settings.cache_clear()


def _seed_cited_works(session_factory, project_id: int, prompt_id: int) -> None:
    """7 篇作品：1 篇上周发布本周被引 6 次 + 6 篇本周发布（引用 5..0 次）。"""
    from app.geo_monitoring.models import TrackedWork, WorkCitationEvent
    from zoneinfo import ZoneInfo

    sh = ZoneInfo("Asia/Shanghai")
    with session_factory() as db:
        obs_seq = [0]

        def work(title: str, published_at, url: str) -> TrackedWork:
            w = TrackedWork(
                project_id=project_id,
                title=title,
                source_url=url,
                normalized_url=url,
                url_match_version=1,
                url_match_hash=f"hash-{title}",
                normalized_domain="example.com",
                source_name="示例站点",
                source_type="news_media",
                published_at=published_at,
                published_at_source="article_record",
                link_status="normal",
            )
            db.add(w)
            return w

        def event(w: TrackedWork, when) -> None:
            obs_seq[0] += 1
            db.add(
                WorkCitationEvent(
                    project_id=project_id,
                    work_id=w.id,
                    observation_id=w.id * 1000 + obs_seq[0],
                    run_id=1,
                    prompt_id=prompt_id,
                    platform_code="qwen",
                    business_at=when,
                    stat_date=when.date(),
                    matched_citation_count=1,
                    projection_version=1,
                    source_fact_schema_version=1,
                )
            )

        old = work(
            "上周发布作品",
            datetime(2026, 8, 3, 10, 0, 0, tzinfo=sh),
            "https://example.com/old",
        )
        db.flush()
        for _ in range(6):
            event(old, datetime(2026, 8, 13, 9, 0, 0, tzinfo=sh))
        for i in range(5, -1, -1):  # 作品i 引用 (5-i) 次
            w = work(
                f"作品{i}",
                datetime(2026, 8, 12, 10, 0, 0, tzinfo=sh),
                f"https://example.com/w{i}",
            )
            db.flush()
            for _ in range(5 - i):
                event(w, datetime(2026, 8, 13, 9, 0, 0, tzinfo=sh))
        db.commit()


def test_html_work_details_limited_and_sample_cards(session_factory, monkeypatch):
    """2.3 仅渲染 5 行 + 节选说明；2.4 卡片含非上周新发标记、发布平台、URL、问题清单。"""
    _set_projection_read(monkeypatch, False)
    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    _seed_cited_works(session_factory, seed["project_id"], seed["prompt_ids"][0])
    with session_factory() as db:
        context = build_competitive_periodic_context(
            db, seed["project_id"], "weekly", seed["current_start"], seed["period_end"]
        )
    html = render_competitive_html(context)
    # 2.3：6 篇本周发布作品只展示 5 行 + 说明（标题同时出现在 2.4 卡片 <strong>，
    # 因此按 <td> 表格单元格精确计数）
    assert "按引用次数展示前 5 篇作品" in html
    assert html.count("<td>作品0</td>") == 1
    assert html.count("<td>作品4</td>") == 1
    assert "<td>作品5</td>" not in html
    # 2.4：上周发布作品进入样本并标注非上周新发，字段齐全
    assert "上周发布作品" in html
    assert "非上周新发" in html
    assert "https://example.com/old" in html
    assert "发布平台：示例站点" in html
    assert "哪个文旅品牌更值得推荐？" in html   # seed 的 Prompt 问题文本
    assert "本周期引用 6 次" in html
    # 范围相关文本不再出现
    assert "query_scope" not in html
    assert "引用范围" not in html
```

- [ ] **Step 2: 运行测试确认失败**

Run: `backend/.venv/Scripts/python.exe -m pytest backend/tests/geo_monitoring/reports/test_competitive_periodic_html.py -k work_details -v`
Expected: FAIL（2.4 卡片仍是旧结构：无「非上周新发」标记、无「本周期引用」）

- [ ] **Step 3: 模板 2.4 卡片重写**

`competitive_periodic_v2.html.j2` 的 2.4 整块（L301-312）替换为：

```html
  <h3>2.4 有效引用样本（含上周之前仍在生效的作品）</h3>
  {% if work_citation_tracking.samples %}
  {% for s in work_citation_tracking.samples %}
  <div class="card">
    <p><strong>{{ s.work_title }}</strong>{% if s.not_published_this_period %} <span class="tag tag-competitor">非上周新发</span>{% endif %}</p>
    <p>发布平台：{{ s.publish_platform }} ｜ 发布时间：{{ s.published_at }} ｜ 引用平台：{{ s.citing_platforms | join('、') if s.citing_platforms else '—' }}</p>
    <p>文章链接：<span class="src">{{ s.url }}</span> ｜ 本周期引用 {{ s.citation_count }} 次，最近引用 {{ s.last_cited_at }}</p>
    <p>涉及问题（{{ s.question_count }} 个）：{{ s.questions | join('；') if s.questions else '—' }}</p>
  </div>
  {% endfor %}
  {% else %}
  <p class="sec-note">本报告周期内无引用发生的作品。</p>
  {% endif %}
```

- [ ] **Step 4: 运行测试确认通过**

Run: `backend/.venv/Scripts/python.exe -m pytest backend/tests/geo_monitoring/reports/test_competitive_periodic_html.py -v`
Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add backend/app/geo_monitoring/templates/report/competitive_periodic_v2.html.j2 backend/tests/geo_monitoring/reports/test_competitive_periodic_html.py
git commit -m "feat(geo-monitoring): 周期报告 2.4 有效引用样本卡片按作品展示（平台/时间/URL/引用平台/问题清单）"
```

---

### Task 5: change-note 文档与全量回归

**Files:**
- Create: `docs/change-notes/competitive-periodic-v2-template-adjustments.md`

- [ ] **Step 1: 编写 change-note**

创建 `docs/change-notes/competitive-periodic-v2-template-adjustments.md`：

```markdown
# 二期竞争周期报告模板调整（数据窗口/目录/趋势平滑/第2章口径）

日期：2026-08-26（分支 dev-feat/zzy-report_template_V2）

## 变更摘要

1. 数据窗口说明与页脚不再展示 query_scope 状态（partial 等）；
2. 目录编号修正（<ol> 自动编号不再与手写数字叠加），章节标题统一「N. 」格式；
3. 趋势图无数据日不再断线：跳过无数据日直接连线，折线改为 Catmull-Rom 平滑曲线；
   趋势章节不再因数据缺口标记 partial（gaps 字段保留供审计）；
4. 1.5 样本规模删除「有数据日 / 无数据日」统计；
5. 打印不再每章强制分页，章节间不再留大片空白；
6. 第 2 章小节标题调整：
   - 2.1 上周作品效果概览（原作品引用概览）
   - 2.2 发布信源引用表现（上周新发）（原发布来源统计）
   - 2.3 上周作品明细（节选）（原作品引用明细，仅展示引用次数前 5）
   - 2.4 有效引用样本（含上周之前仍在生效的作品）（原有效引用样例）
7. 2.1 删除「引用范围」行、2.2 删除「数据范围」列；
8. 2.4 有效引用样本口径：本周期（计算窗口）内有引用发生的作品（不要求本周发布），
   按引用次数降序最多 5 条；每条展示发布平台名称、发布时间（非本周新发标注「非上周新发」）、
   文章 URL、引用平台、涉及问题数量与完整问题文本。

## 影响范围

- 契约变化：报告模板 HTML 输出结构变化（章节标题、2.4 样本卡片字段、2.2 列、1.5 行）；
  报告 context 字段仅移除 sample_coverage.days_with_data / days_without_data，
  query_scope / data_scope / works / gaps 均保留；API 无变化。
- 原型影响：见设计文档 `docs/superpowers/specs/2026-08-26-competitive-periodic-v2-template-adjustments-design.md`。

## 测试

- `backend/tests/geo_monitoring/reports` 专项回归通过；
- 新增/调整用例：SVG 平滑曲线（跨缺口连线/三序列/平坦中线）、趋势状态 complete、
  2.3 截断 5 行、2.4 样本按作品聚合（非本周新发/问题清单/排序/限条数）、
  模板断言（目录/数据窗口/样本行/引用范围/数据范围/分页）。

## 生命周期 / 部署影响

- 无数据库迁移；报告为生成时渲染，历史已生成 PDF 不受影响；
- 重新生成报告（或强制再生）后生效。
```

- [ ] **Step 2: 全量回归**

Run: `backend/.venv/Scripts/python.exe -m pytest -q backend/tests/geo_monitoring/reports`
Expected: PASS（如有失败按实际输出修复，不得跳过）

- [ ] **Step 3: 收尾检查**

Run: `git diff --check && git status --short`
Expected: 无空白错误；仅本次改动的文件在列。检查 diff 不含敏感信息/乱码。

- [ ] **Step 4: 提交**

```bash
git add docs/change-notes/competitive-periodic-v2-template-adjustments.md
git commit -m "docs(geo-monitoring): 二期周期报告模板调整 change-note"
```

---

## Self-Review 备注

- 设计文档 7 项变更分别由 Task 1（第 3 点）、Task 2（第 1/2/4/5/6 点 + 2.1/2.2/2.3）、Task 3+4（2.4 样本）覆盖，无遗漏。
- 保留字段（query_scope/data_scope/works/gaps）在各任务中均未删除；2.3 截断仅在模板层（`works[:5]`），2.5 总结仍使用全量 `works`。
- `test_periodic_report_regeneration.py` L851 依赖 samples 的 `query_scope` 字段，Task 3 保留该字段。
- 冻结路径（run_ids）在 `_load_cited_works` / `_load_prompt_texts` / `_load_sample_facts` 中均透传过滤，行为与再生报告一致。
