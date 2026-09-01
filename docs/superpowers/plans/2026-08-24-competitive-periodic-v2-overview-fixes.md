# competitive_periodic_v2 数据概览模块修改实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 修复 competitive_periodic_v2 报告数据概览模块的 6 个问题：周对比标签时区、表格行距、趋势图 x 轴日期、竞品对比列与排序、样本规模核心词对话数、移除平台洞察。

**Architecture:** 改动集中在报告链路（`competitive_periodic_context.py` + `competitive_periodic_v2.html.j2`）与两个既有服务的**最小扩展**（`competitor_analysis.py` board 行新增 `top1_rate`、`metric_engine.py` 新增 `count_valid_answers_by_prompt`）。所有指标复用现有确定性指标层，不新增平行流程、不建表、不迁移。

**Tech Stack:** Python 3.11 / SQLAlchemy 2.0 / Jinja2 / pytest / Playwright-Chromium（视觉验证）

## Global Constraints

- **venv 路径**：工作树无 `.venv`，一律使用主仓库显式可执行文件 `d:/workspace/GEO-Platform/backend/.venv/Scripts/python.exe`；pytest 必须从 `backend/` 目录运行（`pytest.ini` 的 `pythonpath = .`），如 `cd "d:/workspace/GEO-Platform/.worktrees/dev-feat/zzy-report_template_V2/backend"`。
- **git 提交需用户授权**（AGENTS.md：未经用户明确要求不提交）：执行开始时先向用户确认提交策略（每任务提交 / 最后统一提交）。
- **只修改计划列出的文件**；不做无关重构；不调用 LLM；不修改一期 structured 模板。
- **API 出参**：`competitor-analysis` 的 board 行允许新增 `top1_rate` 字段（纯新增、无破坏）；其余 API 契约不变。
- 测试遵循 Red-Green TDD；纯视觉改动（Task 8）做风险匹配的替代验证。
- 仓库文本与命令输出统一 UTF-8；Windows 下报告存储测试使用 `--basetemp .pytest-tmp`（如沙箱阻止则按工具规则申请权限）。
- 各任务代码里的中文注释/标签与模板文案必须保持 UTF-8 编码，禁止写入乱码。

---

### Task 1: 周对比标签按项目时区计算

**Files:**
- Modify: `backend/app/geo_monitoring/reports/competitive_periodic_context.py`（`_build_report_meta`，约 1142-1157 行）
- Test: `backend/tests/geo_monitoring/reports/test_competitive_periodic_context.py`

**Interfaces:**
- Consumes: `seed_competitive_periodic_project(session_factory, report_type="weekly", current_start=<aware UTC datetime>)`（seed 对 aware 输入原样保留时区）
- Produces: 无新接口；`report_meta.previous_period_label` 语义修正为「项目时区下的上一周期标签」

- [ ] **Step 1: 写失败测试**（追加到测试文件，`WEEK34_START` 常量放文件顶部）

```python
WEEK34_START = datetime(2026, 8, 16, 16, 0, 0, tzinfo=ZoneInfo("UTC"))  # = 上海 2026-08-17 周一

def test_previous_period_label_uses_project_timezone(session_factory):
    """第 34 周报告：对比标签应为 2026 年第 33 周（此前按 UTC 墙钟误算为第 32 周）。"""
    seed = seed_competitive_periodic_project(
        session_factory, report_type="weekly", current_start=WEEK34_START
    )
    with session_factory() as db:
        context = build_competitive_periodic_context(
            db, seed["project_id"], "weekly", seed["current_start"], seed["period_end"]
        )
    meta = context["report_meta"]
    assert meta["period_label"] == "2026 年第 34 周"
    assert meta["previous_period_label"] == "2026 年第 33 周"
```

- [ ] **Step 2: 运行确认失败**

Run（在 `backend/` 目录）:
`"d:/workspace/GEO-Platform/backend/.venv/Scripts/python.exe" -m pytest tests/geo_monitoring/reports/test_competitive_periodic_context.py::test_previous_period_label_uses_project_timezone -v`
Expected: FAIL，`previous_period_label` 为 `"2026 年第 32 周"`

- [ ] **Step 3: 最小实现**（`_build_report_meta` 中替换）

```python
    previous_start = (
        period_start - timedelta(weeks=1)
        if report_type == "weekly"
        else (
            period_start - timedelta(days=1)
        )
    )
    # 显示标签必须按项目时区计算（UTC 墙钟可能在周一/月初边界跨期）
    previous_local = (
        previous_start.astimezone(zone) if previous_start.tzinfo else previous_start
    )
    previous_display = f"上一{type_label}"
    if report_type == "weekly":
        prev_iso = previous_local.isocalendar()
        previous_display = f"{prev_iso[0]} 年第 {prev_iso[1]} 周"
    elif report_type == "monthly":
        previous_display = f"{previous_local.year} 年 {previous_local.month} 月"
    elif report_type == "quarterly":
        prev_quarter = (previous_local.month - 1) // 3 + 1
        previous_display = f"{previous_local.year} 年 第 {prev_quarter} 季度"
```

- [ ] **Step 4: 运行确认通过 + 回归**

Run:
`"d:/workspace/GEO-Platform/backend/.venv/Scripts/python.exe" -m pytest tests/geo_monitoring/reports/test_competitive_periodic_context.py -q`
Expected: 全部 PASS（含既有 `test_weekly_context_top_level_structure` 的第 33 周断言）

- [ ] **Step 5: 提交**（提交策略以执行开始时用户确认为准，以下同）

```bash
git add backend/app/geo_monitoring/reports/competitive_periodic_context.py backend/tests/geo_monitoring/reports/test_competitive_periodic_context.py
git commit -m "fix(geo-monitoring): 周报对比标签按项目时区计算 ISO 周，消除 UTC 墙钟跨周误标"
```

---

### Task 2: 趋势图逐点 x 轴日期

**Files:**
- Modify: `backend/app/geo_monitoring/reports/competitive_periodic_context.py`（`_build_trend_svg` 底部文本块，约 416-433 行；新增 `_axis_label` 辅助函数）
- Test: `backend/tests/geo_monitoring/reports/test_competitive_periodic_context.py`

**Interfaces:**
- Consumes: `_build_trend_svg(series, report_type)`（既有签名不变）；点 `label` 格式：weekly=`2026-08-10`、monthly=`2026-W34`、quarterly=`2026-08`
- Produces: 无新接口；SVG 底部输出逐点日期标签，不再输出「上周/本周 + 区间」文本

- [ ] **Step 1: 写失败测试**（追加到测试文件）

```python
def test_svg_axis_labels_by_report_type():
    full = _svg_points("previous", [0.5, 0.55]) + _svg_points("current", [0.6, 0.65])
    weekly = _build_trend_svg({"mention_rate": full}, "weekly")
    assert weekly is not None
    assert "08-10" in weekly and "08-13" in weekly   # 逐点 MM-DD 日期
    assert "上周" not in weekly and "本周" not in weekly
    assert "～" not in weekly                          # 不再输出区间文本
    monthly = _build_trend_svg(
        {"mention_rate": [
            {"label": "2026-W32", "value": 0.5, "period": "previous", "gap": False},
            {"label": "2026-W34", "value": 0.6, "period": "current", "gap": False},
        ]},
        "monthly",
    )
    assert monthly is not None
    assert "W32" in monthly and "W34" in monthly
    quarterly = _build_trend_svg(
        {"mention_rate": [
            {"label": "2026-06", "value": 0.5, "period": "previous", "gap": False},
            {"label": "2026-08", "value": 0.6, "period": "current", "gap": False},
        ]},
        "quarterly",
    )
    assert quarterly is not None
    assert "2026-06" in quarterly and "2026-08" in quarterly
```

- [ ] **Step 2: 运行确认失败**

Run: `"d:/workspace/GEO-Platform/backend/.venv/Scripts/python.exe" -m pytest tests/geo_monitoring/reports/test_competitive_periodic_context.py::test_svg_axis_labels_by_report_type -v`
Expected: FAIL（`"08-10" not in weekly` / `"上周" in weekly`）

- [ ] **Step 3: 最小实现**（`_build_trend_svg` 中删除「prev_labels/cur_labels + 上周/本周/上季/本季 + 区间」整块，替换为：）

```python
    # 底部 x 轴：逐点输出日期标签（周=日、月=周、季=月）
    mention_points = series.get("mention_rate") or []
    for i, p in enumerate(mention_points):
        x = pad + (i * (width - 2 * pad) / max(len(mention_points) - 1, 1))
        parts.append(
            f'<text x="{x:.1f}" y="{height - 4.0}" font-size="10" '
            f'text-anchor="middle" fill="#5E6B7A">{_axis_label(p["label"], report_type)}</text>'
        )
```

并在文件内新增辅助函数：

```python
def _axis_label(label: str, report_type: str) -> str:
    """x 轴日期标签：周报 MM-DD、月报 Wnn、季报 YYYY-MM。"""
    if report_type == "weekly":
        return label[5:] if len(label) > 5 else label
    if report_type == "monthly":
        return f"W{label.rsplit('W', 1)[-1]}"
    return label
```

- [ ] **Step 4: 更新既有断言**（`test_svg_renders_three_series_and_split` 删除 `assert "上周" in svg and "本周" in svg` 一行——该行为已被本次修改移除）

- [ ] **Step 5: 运行确认通过 + 回归**

Run: `"d:/workspace/GEO-Platform/backend/.venv/Scripts/python.exe" -m pytest tests/geo_monitoring/reports/test_competitive_periodic_context.py -q`
Expected: 全部 PASS

- [ ] **Step 6: 提交**

```bash
git add backend/app/geo_monitoring/reports/competitive_periodic_context.py backend/tests/geo_monitoring/reports/test_competitive_periodic_context.py
git commit -m "feat(geo-monitoring): 趋势图 x 轴逐点输出日期标签，替代上周/本周区间文本"
```

---

### Task 3: metric_engine 新增 count_valid_answers_by_prompt

**Files:**
- Modify: `backend/app/geo_monitoring/services/metric_engine.py`（`aggregate_metrics` 附近新增公开函数）
- Test: `backend/tests/geo_monitoring/reports/test_competitive_periodic_context.py`

**Interfaces:**
- Consumes: `_sql_quality_by_group(db, scope, ("prompt_id",))`（既有私有实现，返回 `dict[tuple, MetricQuality]`，`MetricQuality.valid_answer_count` 为有效回答数）
- Produces:
```python
def count_valid_answers_by_prompt(db: Session, scope: ObservationScope) -> dict[int, int]:
    """按 prompt_id 统计有效回答数（status=success && is_valid=True）；无数据返回空 dict。"""
```
Task 6 消费该函数。

- [ ] **Step 1: 写失败测试**

```python
def test_count_valid_answers_by_prompt(session_factory):
    from app.geo_monitoring.reports.competitive_periodic_scope import build_competitive_scope_snapshot
    from app.geo_monitoring.services.metric_engine import count_valid_answers_by_prompt

    seed = seed_competitive_periodic_project(session_factory, report_type="weekly")
    with session_factory() as db:
        snapshot = build_competitive_scope_snapshot(
            db, seed["project_id"], "weekly", seed["current_start"], seed["period_end"]
        )
        counts = count_valid_answers_by_prompt(db, snapshot.current_scope)
    assert counts == {seed["prompt_id"]: 2}  # 1 run × 2 平台
```

- [ ] **Step 2: 运行确认失败**

Run: `"d:/workspace/GEO-Platform/backend/.venv/Scripts/python.exe" -m pytest tests/geo_monitoring/reports/test_competitive_periodic_context.py::test_count_valid_answers_by_prompt -v`
Expected: FAIL（ImportError: cannot import name）

- [ ] **Step 3: 最小实现**（`metric_engine.py` 中 `aggregate_brand_metrics` 之前新增）

```python
def count_valid_answers_by_prompt(
    db: Session, scope: ObservationScope
) -> dict[int, int]:
    """按 prompt_id 统计有效回答数（status=success && is_valid=True）。

    供报告样本规模按核心词归组使用；无数据返回空 dict。
    """
    quality_by_group = _sql_quality_by_group(db, scope, ("prompt_id",))
    return {
        int(key[0]): quality.valid_answer_count
        for key, quality in quality_by_group.items()
    }
```

- [ ] **Step 4: 运行确认通过**

Run: `"d:/workspace/GEO-Platform/backend/.venv/Scripts/python.exe" -m pytest tests/geo_monitoring/reports/test_competitive_periodic_context.py::test_count_valid_answers_by_prompt -v`
Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add backend/app/geo_monitoring/services/metric_engine.py backend/tests/geo_monitoring/reports/test_competitive_periodic_context.py
git commit -m "feat(geo-monitoring): metric_engine 新增按 prompt 统计有效回答数的公开函数"
```

---

### Task 4: 竞品 board 行新增 top1_rate（首位率）

**Files:**
- Modify: `backend/app/geo_monitoring/services/competitor_analysis.py`（`_AggBrandRow`、`get_competitor_analysis` 品牌循环、`_board_payload`）
- Test: `backend/tests/geo_monitoring/reports/test_competitive_periodic_context.py`

**Interfaces:**
- Consumes: `_pick_brand_metric(brand_aggs, "top1_rate", brand=..., target_brand_id=..., brand_key_hint=...)`、`_decimal_str(value, quant=_RATE_QUANT)`、`_AggBrandRow(...)` 构造点（约 761-786 行）
- Produces: board 行新增字段 `top1_rate: str | None`（decimal 字符串，`_RATE_QUANT=0.0001` 量化）；Task 5 模板「首位」列消费

- [ ] **Step 1: 写失败测试**

```python
def test_competitor_board_rows_carry_top1_rate(session_factory):
    _seed, context = _weekly_context(session_factory)
    board = context["competitor_board"]
    assert board["target"]["top1_rate"] == "1.0000"    # 种子：target 全部 rank_no=1
    assert board["competitors"][0]["top1_rate"] == "0.0000"  # 竞品 rank_no=2
```

- [ ] **Step 2: 运行确认失败**

Run: `"d:/workspace/GEO-Platform/backend/.venv/Scripts/python.exe" -m pytest tests/geo_monitoring/reports/test_competitive_periodic_context.py::test_competitor_board_rows_carry_top1_rate -v`
Expected: FAIL（KeyError: 'top1_rate'）

- [ ] **Step 3: 最小实现**（三处修改）

3a. `_AggBrandRow`（约 246-260 行）末尾追加字段：

```python
    top1_rate: Decimal | None = None
```

3b. `get_competitor_analysis` 品牌循环（`sov = _pick_brand_metric(...)` 之后）追加取值，并在 `_AggBrandRow(...)` 构造处追加实参：

```python
        top1 = _pick_brand_metric(
            brand_aggs,
            "top1_rate",
            brand=brand,
            target_brand_id=target_brand.id,
            brand_key_hint=hint,
        )
        ...
        buckets[brand.id] = _AggBrandRow(
            ...
            top1_rate=top1.metric_value if top1 is not None else None,
        )
```

3c. `_board_payload`（约 404-416 行）返回 dict 追加：

```python
        "top1_rate": _decimal_str(bucket.top1_rate),
```

- [ ] **Step 4: 运行确认通过**

Run: `"d:/workspace/GEO-Platform/backend/.venv/Scripts/python.exe" -m pytest tests/geo_monitoring/reports/test_competitive_periodic_context.py::test_competitor_board_rows_carry_top1_rate -v`
Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add backend/app/geo_monitoring/services/competitor_analysis.py backend/tests/geo_monitoring/reports/test_competitive_periodic_context.py
git commit -m "feat(geo-monitoring): 竞品 board 行新增 top1_rate 首位率字段"
```

---

### Task 5: 竞品对比表列调整 + 提及率全局降序

**Files:**
- Modify: `backend/app/geo_monitoring/reports/competitive_periodic_context.py`（`_competitor_section` 增加 `rows`；新增 `_competitor_board_rows` 纯函数）
- Modify: `backend/app/geo_monitoring/templates/report/competitive_periodic_v2.html.j2`（1.4 节）
- Test: `backend/tests/geo_monitoring/reports/test_competitive_periodic_context.py`

**Interfaces:**
- Consumes: Task 4 的 `top1_rate`；`_competitor_section` 现有 `target` / `competitors` 输出
- Produces: `competitor_board["rows"]`：target + competitors 合并后按提及率降序（并列按 `mention_count` 降序、`brand_id` 升序），保留原行 dict 结构；模板 1.4 迭代 `rows` 并渲染列 名次/品牌/角色/提及率/首位/综合排名

- [ ] **Step 1: 写失败测试**

```python
def test_competitor_board_rows_sorted_by_mention_rate_desc():
    from app.geo_monitoring.reports.competitive_periodic_context import _competitor_board_rows

    target = {"brand_id": 1, "brand_name": "目标品牌", "mention_rate": "0.5000",
              "mention_count": 50, "is_target": True, "top1_rate": "0.5000"}
    comp_a = {"brand_id": 2, "brand_name": "竞品A", "mention_rate": "0.8000",
              "mention_count": 80, "is_target": False, "top1_rate": "0.4000"}
    comp_b = {"brand_id": 3, "brand_name": "竞品B", "mention_rate": "0.8000",
              "mention_count": 90, "is_target": False, "top1_rate": "0.6000"}
    rows = _competitor_board_rows(target, [comp_a, comp_b])
    assert [r["brand_name"] for r in rows] == ["竞品B", "竞品A", "目标品牌"]


def test_competitor_board_rows_global_order_in_context(session_factory):
    _seed, context = _weekly_context(session_factory)
    rows = context["competitor_board"]["rows"]
    assert [r["brand_name"] for r in rows] == ["目标品牌", "竞品A"]  # 同率按 brand_id 升序
    # 全表提及率单调不增
    from decimal import Decimal
    rates = [Decimal(r["mention_rate"] or "0") for r in rows]
    assert rates == sorted(rates, reverse=True)
    # 模板：1.4 无平均排名/状态列，含首位列
    html = render_competitive_html(context)
    assert "无排名分母" not in html  # 状态列文案已移除
    assert "<th>提及率</th><th>首位</th><th>综合排名</th>" in html
```

- [ ] **Step 2: 运行确认失败**

Run: `"d:/workspace/GEO-Platform/backend/.venv/Scripts/python.exe" -m pytest tests/geo_monitoring/reports/test_competitive_periodic_context.py::test_competitor_board_rows_sorted_by_mention_rate_desc tests/geo_monitoring/reports/test_competitive_periodic_context.py::test_competitor_board_rows_global_order_in_context -v`
Expected: FAIL（ImportError / KeyError: 'rows'）

- [ ] **Step 3: 实现 context**（`_competitor_section` 末尾 `return` 前追加 `rows`，并在模块内新增纯函数）

```python
def _competitor_board_rows(
    target: dict[str, Any] | None,
    competitors: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """target + 竞品按提及率降序全局排序（并列按提及数降序、brand_id 升序）。"""
    if target is None:
        return []
    rows = [target, *competitors]
    return sorted(
        rows,
        key=lambda r: (
            -(_parse_decimal(r.get("mention_rate")) or Decimal("0")),
            -(r.get("mention_count") or 0),
            r.get("brand_id") or 0,
        ),
    )
```

`_competitor_section` 的返回值（约 658-669 行）追加：

```python
        "rows": _competitor_board_rows(target_row, competitors),
```

（无 scope / 无 target 的早退分支不追加 `rows`——模板仅在 `competitor_board.target` 存在时访问它。）

- [ ] **Step 4: 实现模板 1.4**（`competitive_periodic_v2.html.j2` 214-236 行替换为：）

```html
  <h3>1.4 竞品对比</h3>
  {% if competitor_board.status.status != 'complete' %}<p class="sec-note">{{ competitor_board.status.reason }}</p>{% endif %}
  {% if competitor_board.target %}
  <table>
    <thead><tr><th style="width:8%">名次</th><th style="width:30%">品牌</th><th style="width:14%">角色</th><th>提及率</th><th>首位</th><th>综合排名</th></tr></thead>
    <tbody>
      {% for row in competitor_board.rows %}
      <tr class="{{ 'best' if row.is_target }}">
        <td class="num">{{ loop.index }}</td>
        <td>{{ row.brand_name }}</td>
        <td>{% if row.is_target %}<span class="tag tag-target">目标品牌</span>{% else %}<span class="tag tag-competitor">关注竞品</span>{% endif %}</td>
        <td class="num">{{ row.mention_rate or '—' }}</td>
        <td class="num">{{ row.top1_rate or '—' }}</td>
        <td class="num">{{ row.comprehensive_rank if row.comprehensive_rank is not none else '—' }}</td>
      </tr>
      {% endfor %}
    </tbody>
  </table>
  {% if competitor_board.summary %}<p>{{ competitor_board.summary }}</p>{% endif %}
  {% else %}<p class="sec-note">暂无竞品榜单数据。</p>{% endif %}
```

- [ ] **Step 5: 运行确认通过 + 回归**

Run: `"d:/workspace/GEO-Platform/backend/.venv/Scripts/python.exe" -m pytest tests/geo_monitoring/reports/test_competitive_periodic_context.py -q`
Expected: 全部 PASS

- [ ] **Step 6: 提交**

```bash
git add backend/app/geo_monitoring/reports/competitive_periodic_context.py backend/app/geo_monitoring/templates/report/competitive_periodic_v2.html.j2 backend/tests/geo_monitoring/reports/test_competitive_periodic_context.py
git commit -m "feat(geo-monitoring): 竞品对比表按提及率全局降序，新增首位列，移除平均排名/状态列"
```

---

### Task 6: 样本规模每核心词总对话数

**Files:**
- Modify: `backend/tests/geo_monitoring/reports/_competitive_periodic_seeds.py`（seed 扩展：`core_keywords` / `prompt_specs` 参数、prompt 循环泛化）
- Modify: `backend/app/geo_monitoring/reports/competitive_periodic_context.py`（`_sample_section` 签名与输出；新增 `_core_keyword_dialogs`；删除 `_citation_source_count`）
- Modify: `backend/app/geo_monitoring/templates/report/competitive_periodic_v2.html.j2`（1.5 节）
- Test: `backend/tests/geo_monitoring/reports/test_competitive_periodic_context.py`

**Interfaces:**
- Consumes: Task 3 的 `count_valid_answers_by_prompt(db, scope)`；`Prompt.core_keyword_id`、`CoreKeyword`（keyword / sort_order）
- Produces:
  - seed 新参数：`core_keywords: list[str] | None = None`、`prompt_specs: list[dict] | None = None`（每项 `{"code", "text", "core_keyword": str|None, "invalid_count": int}`）；返回新增 `prompt_ids: list[int]`
  - `sample_coverage["core_keyword_dialogs"]: list[{"label": str, "count": int}]`（组序：sort_order 升序 → id 升序；「未分组总对话数」最后；仅 count>0）
  - `_sample_section(db, snapshot, current_payload, current_scope)`（移除 `project_id` / `period_start` / `period_end` 参数）
  - `sample_coverage` 移除 `exclusions` / `citation_source_count`；保留 `prompt_set_count`（封面仍用）

- [ ] **Step 1: 扩展 seed**（`_competitive_periodic_seeds.py`）

1a. 签名追加两个参数：

```python
    core_keywords: list[str] | None = None,
    prompt_specs: list[dict[str, Any]] | None = None,
```

1b. 在 `prompt_set` 创建后，把单 prompt 创建块（约 157-176 行）替换为：

```python
        kw_id_by_name: dict[str, int] = {}
        for idx, name in enumerate(core_keywords or []):
            kw = CoreKeyword(
                project_id=project.id, keyword=name, sort_order=idx, enabled=True
            )
            db.add(kw)
            db.flush()
            kw_id_by_name[name] = kw.id

        specs = prompt_specs if prompt_specs is not None else [
            {"code": "p1", "text": "哪个文旅品牌更值得推荐？", "core_keyword": None}
        ]
        prompts: list[Prompt] = []
        invalid_by_code: dict[str, int] = {}
        for spec in specs:
            kw_name = spec.get("core_keyword")
            prompts.append(
                Prompt(
                    prompt_set_id=prompt_set.id,
                    prompt_code=spec["code"],
                    prompt_text=spec.get("text", spec["code"]),
                    prompt_type=spec.get("prompt_type", "brand_recommendation"),
                    contains_brand=bool(spec.get("contains_brand", False)),
                    core_keyword_id=kw_id_by_name.get(kw_name) if kw_name else None,
                    enabled=True,
                    sort_order=len(prompts),
                )
            )
            invalid_by_code[spec["code"]] = int(spec.get("invalid_count", 0))
        db.add_all(prompts)
        db.flush()
        prompt_set.prompt_count = len(prompts)
        prompt = prompts[0]  # 兼容既有单 prompt 引用
```

1c. `build_run` 的观察循环泛化（原「`for platform_code in codes:` 内建单 obs」改为）：

```python
            for prompt in prompts:
                invalid_left = invalid_by_code.get(prompt.prompt_code, 0)
                for obs_index, platform_code in enumerate(codes):
                    is_valid = obs_index >= invalid_left
                    obs = Observation(
                        id=next_segment_id(),
                        project_id=project.id,
                        run_id=run.id,
                        prompt_id=prompt.id,
                        platform_code=platform_code,
                        status="success",
                        is_valid=is_valid,
                        contains_brand=False,
                        raw_text=f"{target.brand_name} 优于竞品",
                        normalized_text=f"{target.brand_name} 优于竞品",
                        normalization_version=CURRENT_NORMALIZATION_VERSION,
                        collected_at=completed_at,
                    )
                    db.add(obs)
                    db.flush()
                    db.add(
                        ObservationAnalysisState(
                            id=next_segment_id(),
                            observation_id=obs.id,
                            observation_brand_id=None,
                            analyzer_code="brand",
                            status="success",
                            analysis_version=CURRENT_NORMALIZATION_VERSION,
                        )
                    )
                    db.add(
                        ObservationBrand(
                            id=next_segment_id(),
                            observation_id=obs.id,
                            run_brand_scope_id=target_scope.id,
                            is_mentioned=True,
                            mention_count=1,
                            first_position=0,
                            rank_no=target_rank,
                            sentiment_label="positive",
                            analysis_version=CURRENT_NORMALIZATION_VERSION,
                        )
                    )
                    if competitor_scope is not None:
                        db.add(
                            ObservationBrand(
                                id=next_segment_id(),
                                observation_id=obs.id,
                                run_brand_scope_id=competitor_scope.id,
                                is_mentioned=True,
                                mention_count=1,
                                first_position=10,
                                rank_no=competitor_rank,
                                sentiment_label="neutral",
                                analysis_version=CURRENT_NORMALIZATION_VERSION,
                            )
                        )
                    if with_citations:
                        db.add(
                            ObservationAnalysisState(
                                id=next_segment_id(),
                                observation_id=obs.id,
                                observation_brand_id=None,
                                analyzer_code="citation",
                                status="success",
                                analysis_version=CURRENT_NORMALIZATION_VERSION,
                            )
                        )
                        domain = (
                            "news.example.com"
                            if platform_code == "qwen"
                            else "example.com"
                        )
                        db.add(
                            ObservationCitation(
                                id=next_segment_id(),
                                observation_id=obs.id,
                                citation_no=1,
                                title=f"{platform_code}-src",
                                url=f"https://{domain}/a",
                                domain=domain,
                                normalized_url=f"https://{domain}/a",
                                normalized_domain=domain,
                                source_type=(
                                    "media" if platform_code == "qwen" else "official"
                                ),
                                site_name="示例站点",
                                is_citation=True,
                            )
                        )
```

1d. 返回 dict 追加：

```python
            "prompt_ids": [p.id for p in prompts],
```

同时把 `_competitive_periodic_seeds.py` 顶部 `from app.geo_monitoring.models import (...)` 导入列表追加 `CoreKeyword`。

- [ ] **Step 2: 运行既有报告测试确认 seed 改动不破坏现状**

Run: `"d:/workspace/GEO-Platform/backend/.venv/Scripts/python.exe" -m pytest tests/geo_monitoring/reports/test_competitive_periodic_context.py -q`
Expected: 全部 PASS（默认参数行为不变）

- [ ] **Step 3: 写失败测试**

```python
def test_sample_core_keyword_dialogs(session_factory):
    seed = seed_competitive_periodic_project(
        session_factory,
        report_type="weekly",
        core_keywords=["品牌词", "品类词"],
        prompt_specs=[
            {"code": "p-brand-1", "text": "品牌词问题一", "core_keyword": "品牌词"},
            {"code": "p-brand-2", "text": "品牌词问题二", "core_keyword": "品牌词",
             "invalid_count": 1},
            {"code": "p-cat-1", "text": "品类词问题", "core_keyword": "品类词"},
            {"code": "p-raw", "text": "未分组问题", "core_keyword": None},
        ],
    )
    with session_factory() as db:
        context = build_competitive_periodic_context(
            db, seed["project_id"], "weekly", seed["current_start"], seed["period_end"]
        )
    coverage = context["sample_coverage"]
    assert [(d["label"], d["count"]) for d in coverage["core_keyword_dialogs"]] == [
        ("品牌词总对话数", 3),   # p-brand-1(2) + p-brand-2(1 条无效)
        ("品类词总对话数", 2),
        ("未分组总对话数", 2),
    ]
    assert "exclusions" not in coverage
    assert "citation_source_count" not in coverage
    assert "prompt_set_count" in coverage  # 封面仍使用
```

- [ ] **Step 4: 运行确认失败**

Run: `"d:/workspace/GEO-Platform/backend/.venv/Scripts/python.exe" -m pytest tests/geo_monitoring/reports/test_competitive_periodic_context.py::test_sample_core_keyword_dialogs -v`
Expected: FAIL（KeyError: 'core_keyword_dialogs'）

- [ ] **Step 5: 实现 context**

5a. `_sample_section` 签名与输出（约 695-738 行）替换为：

```python
def _sample_section(
    db: Session,
    snapshot: CompetitiveScopeSnapshot,
    current_payload: dict[str, Any] | None,
    current_scope,
) -> dict[str, Any]:
    current = snapshot.current
    if current is None or current_scope is None:
        return {"status": NO_DATA_STATUS.to_dict()}
    kpis = current_payload or {}
    current_day_count = (
        snapshot.period_end - snapshot.period_start
    ).days
    days_with_data = sum(
        1
        for _run_id, run_date in current_scope.eligible.run_dates
        if snapshot.period_start.date() <= run_date < snapshot.period_end.date()
    )
    return {
        "status": section_status(
            SECTION_STATUS_COMPLETE, "complete", "样本口径与监测窗口一致"
        ).to_dict(),
        "run_count": len(current.run_ids),
        "anchor_run_id": current_scope.eligible.anchor_run_id,
        "platform_count": len(current.platform_codes),
        "prompt_set_count": len(current.prompt_set_ids),
        "days_with_data": days_with_data,
        "days_without_data": max(current_day_count - days_with_data, 0),
        "valid_answer_count": kpis.get("valid_answer_count"),
        "brand_metric_answer_count": kpis.get("brand_metric_answer_count"),
        "excluded_brand_answer_count": kpis.get("excluded_brand_answer_count"),
        "core_keyword_dialogs": _core_keyword_dialogs(db, current_scope),
    }


def _core_keyword_dialogs(db: Session, scope) -> list[dict[str, Any]]:
    """每核心词有效对话数（口径 = 有效回答）；未关联核心词的 prompt 归「未分组」。"""
    from app.geo_monitoring.models import CoreKeyword, Prompt
    from app.geo_monitoring.services.metric_engine import count_valid_answers_by_prompt

    counts = count_valid_answers_by_prompt(db, scope)
    if not counts:
        return []
    prompt_rows = db.execute(
        select(Prompt.id, Prompt.core_keyword_id).where(
            Prompt.id.in_(tuple(counts) or (-1,))
        )
    ).all()
    kw_ids = {
        row.core_keyword_id for row in prompt_rows if row.core_keyword_id is not None
    }
    keywords = (
        db.execute(
            select(CoreKeyword).where(CoreKeyword.id.in_(tuple(kw_ids) or (-1,)))
        )
        .scalars()
        .all()
    )
    kw_map = {kw.id: kw for kw in keywords}
    items: list[dict[str, Any]] = []
    for kw_id in sorted(kw_map, key=lambda i: (kw_map[i].sort_order, i)):
        total = sum(
            counts[row.prompt_id] for row in prompt_rows if row.core_keyword_id == kw_id
        )
        if total > 0:
            items.append({"label": f"{kw_map[kw_id].keyword}总对话数", "count": total})
    ungrouped = sum(
        counts[row.prompt_id] for row in prompt_rows if row.core_keyword_id is None
    )
    if ungrouped > 0:
        items.append({"label": "未分组总对话数", "count": ungrouped})
    return items
```

5b. 删除 `_citation_source_count` 函数（约 672-692 行）。

5c. 调用点（约 915-923 行）改为：

```python
        "sample_coverage": _sample_section(
            db,
            snapshot,
            current_payload,
            current_scope,
        ),
```

- [ ] **Step 6: 实现模板 1.5**（`competitive_periodic_v2.html.j2` 238-251 行，删除 3 行并追加核心词行）

```html
  <h3>1.5 样本规模</h3>
  <table>
    <thead><tr><th style="width:40%">指标</th><th>数值</th></tr></thead>
    <tbody>
      <tr><td>有效回答</td><td class="num">{{ sample_coverage.valid_answer_count if sample_coverage.valid_answer_count is not none else '—' }}</td></tr>
      <tr><td>有数据日 / 无数据日</td><td class="num">{{ sample_coverage.days_with_data }} / {{ sample_coverage.days_without_data }}</td></tr>
      <tr><td>有效监测批次</td><td class="num">{{ sample_coverage.run_count }}</td></tr>
      <tr><td>平台端点</td><td class="num">{{ sample_coverage.platform_count }}</td></tr>
      {% for item in sample_coverage.core_keyword_dialogs %}
      <tr><td>{{ item.label }}</td><td class="num">{{ item.count }}</td></tr>
      {% endfor %}
    </tbody>
  </table>
  <p class="sec-note">样本口径与监测窗口一致；无数据不显示为零。</p>
```

- [ ] **Step 7: 运行确认通过 + 回归**

Run: `"d:/workspace/GEO-Platform/backend/.venv/Scripts/python.exe" -m pytest tests/geo_monitoring/reports -q`
Expected: 全部 PASS

- [ ] **Step 8: 提交**

```bash
git add backend/tests/geo_monitoring/reports/_competitive_periodic_seeds.py backend/app/geo_monitoring/reports/competitive_periodic_context.py backend/app/geo_monitoring/templates/report/competitive_periodic_v2.html.j2 backend/tests/geo_monitoring/reports/test_competitive_periodic_context.py
git commit -m "feat(geo-monitoring): 样本规模按核心词展示有效对话数，移除 prompt集/排除批次/引用来源指标"
```

---

### Task 7: 移除「1.6 平台洞察（非确定性分析）」

**Files:**
- Modify: `backend/app/geo_monitoring/reports/competitive_periodic_context.py`（context key、`section_statuses`、`_platform_insights_section`、`_load_platform_name_map_for_insights`、import 清理）
- Modify: `backend/app/geo_monitoring/templates/report/competitive_periodic_v2.html.j2`（1.6 整块）
- Test: `backend/tests/geo_monitoring/reports/test_competitive_periodic_context.py`

**Interfaces:**
- Consumes: 无
- Produces: context 不再含 `platform_insights`；`section_statuses` 不再含该 key

- [ ] **Step 1: 更新既有测试**（删除 `test_platform_insights_anchored_with_generation_time`（约 277-338 行）与 `test_platform_insights_not_configured_without_data`（约 341-350 行）整段；`test_weekly_context_top_level_structure` 追加红断言）

```python
    assert "platform_insights" not in context
```

- [ ] **Step 2: 运行确认失败**

Run: `"d:/workspace/GEO-Platform/backend/.venv/Scripts/python.exe" -m pytest tests/geo_monitoring/reports/test_competitive_periodic_context.py::test_weekly_context_top_level_structure -v`
Expected: FAIL（`"platform_insights" not in context` 为 False）

- [ ] **Step 3: 实现 context 清理**

3a. 删除 `"platform_insights": _platform_insights_section(db, snapshot, timezone),`（约 913 行）与 `"platform_insights": context["platform_insights"]["status"],`（约 941 行）。
3b. 删除 `_platform_insights_section`（约 970-1069 行）与 `_load_platform_name_map_for_insights`（约 1072-1076 行）整段。
3c. import 清理：`from sqlalchemy import func, select` → `from sqlalchemy import select`；`from app.geo_monitoring.models import MonitorProject, MonitorRun` → `from app.geo_monitoring.models import MonitorProject`；`competitive_periodic_model` 导入中删除 `format_local_datetime`（保留 `NO_DATA_STATUS` / `NOT_CONFIGURED_STATUS` / `SECTION_STATUS_*` / `SectionStatus` / `section_status`，逐个核对仍被使用）。

- [ ] **Step 4: 实现模板清理**（`competitive_periodic_v2.html.j2` 删除 253-263 行「1.6 平台洞察」整块，含 `{% if platform_insights.insight_items %}` 到 `{% endif %}`）

- [ ] **Step 5: 运行确认通过 + 回归**

Run: `"d:/workspace/GEO-Platform/backend/.venv/Scripts/python.exe" -m pytest tests/geo_monitoring/reports -q`
Expected: 全部 PASS；确认 `git diff` 中模板不再含 `platform_insights` 字样

- [ ] **Step 6: 提交**

```bash
git add backend/app/geo_monitoring/reports/competitive_periodic_context.py backend/app/geo_monitoring/templates/report/competitive_periodic_v2.html.j2 backend/tests/geo_monitoring/reports/test_competitive_periodic_context.py
git commit -m "feat(geo-monitoring): 移除报告 1.6 平台洞察（非确定性分析）模块"
```

---

### Task 8: 表格表头/数据行行距与垂直错位修复

**Files:**
- Modify: `backend/app/geo_monitoring/templates/report/competitive_periodic_v2.html.j2`（样式区约 60-62 行）
- Test: 临时视觉验证测试（验证后删除）

**Interfaces:**
- Consumes: 无
- Produces: 模板 CSS 中 th/td 字体度量一致（显式 line-height、同一 font-family、表头去粗体）

- [ ] **Step 1: 修改 CSS**

```css
  table { width: 100%; border-collapse: separate; border-spacing: 0; font-size: 13px; margin: 10px 0 16px; border: 1px solid var(--line); border-radius: 10px; overflow: hidden; font-family: "Noto Sans CJK SC", "WenQuanYi Micro Hei", "Microsoft YaHei", "PingFang SC", sans-serif; }
  th, td { border: none; border-bottom: 1px solid var(--line); padding: 7px 9px; text-align: left; vertical-align: top; word-break: break-all; line-height: 1.5; }
  th { background: var(--th); color: var(--navy); }
```

（`th` 移除 `font-weight: 600`——Chromium 打印时粗体 CJK 字体行盒变高导致表头文字垂直错位；背景色与文字色保留视觉区分。）

- [ ] **Step 2: 临时视觉验证**（测试文件末尾追加，验证后删除）

```python
def test_visual_table_alignment_screenshot(session_factory, tmp_path):
    """REPORT_VISUAL_CHECK=1 时渲染 HTML 截图，人工核对表头/数据行对齐。"""
    import os
    if not os.environ.get("REPORT_VISUAL_CHECK"):
        pytest.skip("需要 REPORT_VISUAL_CHECK=1 手动视觉核对")
    seed = seed_competitive_periodic_project(
        session_factory, report_type="weekly",
        core_keywords=["品牌词", "品类词"],
        prompt_specs=[
            {"code": "p1", "text": "品牌词问题一", "core_keyword": "品牌词"},
            {"code": "p2", "text": "品类词问题", "core_keyword": "品类词"},
        ],
    )
    with session_factory() as db:
        context = build_competitive_periodic_context(
            db, seed["project_id"], "weekly", seed["current_start"], seed["period_end"]
        )
    html = render_competitive_html(context)
    from playwright.sync_api import sync_playwright

    png = tmp_path / "report_table_align.png"
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1200, "height": 1600})
        page.set_content(html)
        page.screenshot(path=str(png), full_page=True)
        browser.close()
    assert png.exists()
```

- [ ] **Step 3: 运行视觉验证并人工核对**

Run: `REPORT_VISUAL_CHECK=1 "d:/workspace/GEO-Platform/backend/.venv/Scripts/python.exe" -m pytest tests/geo_monitoring/reports/test_competitive_periodic_context.py::test_visual_table_alignment_screenshot -q --basetemp .pytest-tmp`
Expected: PASS 并生成 PNG；用 Read 工具打开 `backend/.pytest-tmp/.../report_table_align.png`，确认 1.1/1.4/1.5 各表表头文字与数据行文字垂直对齐、行高一致。
（Chromium 启动若被沙箱拦截，按工具规则申请权限后重跑。）

- [ ] **Step 4: 删除临时视觉测试**（移除 `test_visual_table_alignment_screenshot` 整段）

- [ ] **Step 5: 回归**

Run: `"d:/workspace/GEO-Platform/backend/.venv/Scripts/python.exe" -m pytest tests/geo_monitoring/reports -q`
Expected: 全部 PASS

- [ ] **Step 6: 提交**

```bash
git add backend/app/geo_monitoring/templates/report/competitive_periodic_v2.html.j2
git commit -m "fix(geo-monitoring): 统一表格 th/td 行距与字体，修复表头文字垂直错位"
```

---

### Task 9: change-note 文档更新

**Files:**
- Modify: `docs/change-notes/competitive-periodic-report-v2.md`

**Interfaces:**
- Consumes: 无
- Produces: 变更记录（面向后续集成阶段同步总文档）

- [ ] **Step 1: 更新文件头部链接**，追加本批 spec / plan：

```markdown
> 设计：[2026-08-24-competitive-periodic-v2-overview-fixes-design](../superpowers/specs/2026-08-24-competitive-periodic-v2-overview-fixes-design.md)
> 计划：[2026-08-24-competitive-periodic-v2-overview-fixes](../superpowers/plans/2026-08-24-competitive-periodic-v2-overview-fixes.md)
```

- [ ] **Step 2: 追加「数据概览模块调整（2026-08-24）」小节**，内容覆盖：

```markdown
## 数据概览模块调整（2026-08-24）

- 周对比标签修正：`previous_period_label` 按项目时区计算 ISO 周/月/季（此前按 UTC 墙钟计算，跨周一/月初边界会错标一周，如第 34 周报告显示「对比第 32 周」，实为第 33 周；对比数据窗口本身不变）。
- 趋势图 x 轴：逐点输出日期标签（周报 MM-DD / 月报 Wnn / 季报 YYYY-MM），移除「上周/本周 + 起止区间」文本；上下期虚线分隔保留。
- 竞品对比表：移除「平均排名」「状态」列，新增「首位」（top1_rate）列；target + 竞品合并后按提及率全局降序（并列按提及数、brand_id），名次重排。
- 样本规模表：移除「Prompt 集」「排除批次」「引用来源」3 行；新增每核心词有效对话数（口径 = 有效回答，`{核心词名}总对话数`），未关联核心词的 prompt 归「未分组总对话数」（仅计数 > 0 展示）。
- 移除「1.6 平台洞察（非确定性分析）」模块（含 context 字段与 section_status 项；`PlatformInsight` 落库数据不受影响，仅报告不再展示）。
- API 影响：`GET /competitor-analysis` 的 board 行新增 `top1_rate` 字段（纯新增，无破坏）。
- 模板：competitive_periodic_v2（一期 structured 不受影响）。
```

- [ ] **Step 3: 同步修订既有表述**：变更摘要中「`PlatformInsight` 仅作锚点 Run 非确定性洞察展示（含生成时间标注）」一句删除或改为「平台洞察模块已移除（2026-08-24）」。

- [ ] **Step 4: 校验**（文档-only 改动）

Run: `git diff --check && git diff --stat`
Expected: 无空白错误；diff 仅含计划内文件；无乱码、无敏感信息

- [ ] **Step 5: 提交**

```bash
git add docs/change-notes/competitive-periodic-report-v2.md
git commit -m "docs(geo-monitoring): change-note 记录数据概览模块调整（周标签/趋势日期/竞品列/样本规模/移除平台洞察）"
```

---

## 完成标准

- `backend/tests/geo_monitoring/reports` 全量回归 PASS；`git diff --check` 通过。
- 视觉验证：Chromium 截图确认表格表头/数据行对齐。
- `docs/change-notes/competitive-periodic-report-v2.md` 已更新。
- `git status` 与最终 diff 无计划外文件、无敏感信息、无乱码。
