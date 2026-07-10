# 诊断报告模块增强 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 升级结构化诊断报告 9 个模块（9 KPI、platform_name、表格完整、梯队解释、多平台 Top10、高权重来源 Top5、信源机会 site_name、详细优化建议、每核心词原始回答摘录），覆盖 HTML/PDF/Markdown。

**Architecture:** 沿用 `build_report_context → build_structured_report(ReportDocument) → HTML/PDF/Markdown`。底层在 `renderer.py` 注入 `platform_name` 与 `site_name`；`template_builder.py` 扩展各 section 数据；两个模板 + ReportLab 渲染层消费新字段。确定性计算，不引入 LLM。

**Tech Stack:** Python、FastAPI、SQLAlchemy 2.0、Jinja2、ReportLab、markdown（已存在）、nh3（新增）、pytest。

## Global Constraints

- 后端命令一律用 `backend\.venv\Scripts\python.exe`，不用系统 Python。
- 报告相关测试在 Windows 沙箱用 `--basetemp .pytest-tmp`，必要时提权。
- 数值指标确定性计算，禁止 LLM 生成。
- 不改 `docs/API接口文档.md`、`docs/原型功能_API映射整合精简版.md`；文档变更写 `docs/change-notes/`。
- 不访问真实第三方接口，不写真实密钥。
- 文件输出 UTF-8。
- 共享文件（`template_builder.py`、`renderer.py`、两个模板、`pdf_renderer.py`）被多个任务顺序编辑 → **inline 顺序执行**，避免子 agent 并发冲突。

## File Structure

**Create:**
- `backend/tests/geo_monitoring/reports/test_report_kpis.py` — 9 KPI + 3×3 布局。
- `backend/tests/geo_monitoring/reports/test_report_platform_name.py` — platform_name 替换。
- `backend/tests/geo_monitoring/reports/test_report_sources_and_excerpts.py` — 多平台 Top10、site_name、Top5、机会 site_name、每核心词摘录、Markdown 渲染净化。
- `backend/tests/geo_monitoring/reports/test_report_tier_and_recommendations.py` — 梯队解释、详细建议。
- `backend/tests/geo_monitoring/reports/test_report_tables.py` — 表格完整性（HTML CSS + ReportLab 列宽）。
- `docs/change-notes/report-modules-enhancement.md` — 文档变更片段。

**Modify:**
- `backend/requirements.txt` — 新增 `nh3`。
- `backend/app/geo_monitoring/reports/report_model.py` — `RecommendationCard`/`SourceCard` 扩字段。
- `backend/app/geo_monitoring/reports/renderer.py` — platform_name/site_name 注入、recommendations/appendix 增强。
- `backend/app/geo_monitoring/reports/template_builder.py` — 9 KPI、platform_name、梯队解释、Top10 site_name、Top5、机会 site_name、建议结构、摘录分组。
- `backend/app/geo_monitoring/reports/pdf_components.py` — `kpi_strip` 3×3、表格样式。
- `backend/app/geo_monitoring/reports/pdf_renderer.py` — platform_name、梯队说明、site_name、建议、摘录、列宽。
- `backend/app/geo_monitoring/reports/pdf_style.py` — 小字号表格样式（如需）。
- `backend/app/geo_monitoring/templates/report/structured_report.html.j2` — 全部 HTML 改动 + CSS。
- `backend/app/geo_monitoring/templates/report/report.md.j2` — Markdown 对齐。
- `backend/tests/geo_monitoring/reports/conftest.py` — 新增 `rich_analyzed_run` 夹具。
- `backend/tests/geo_monitoring/reports/test_html_report_renderer.py` — 更新 XSS 净化断言。

**Interfaces (key signatures):**
- `renderer._display_platform_name(code: str, name: str | None) -> str`
- `renderer._load_platform_name_map(db) -> dict[str, str]`
- `renderer._load_domain_site_name_map(db, run_id) -> dict[str, str]`
- `template_builder.tier_explanation() -> dict[str, str]`（含义/枚举/计算）
- `template_builder.TIER_SCORES`、`template_builder.TIER_LABELS` 常量
- `report_model.RecommendationCard` 新字段：`target_platforms`、`target_sources`、`content_form`、`channel`、`expected_metric`（均带默认值）
- `report_model.SourceCard` 新字段：`site_name: str = ""`

---

### Task 1: 新增 nh3 依赖并验证可导入

**Files:** Modify `backend/requirements.txt`; verify in venv.

- [ ] **Step 1:** 在 `backend/requirements.txt` 追加 `nh3>=0.2,<1`（按 markdown 既有行风格）。
- [ ] **Step 2:** 安装并验证：`backend\.venv\Scripts\python.exe -c "import nh3; print(nh3.clean('<script>x</script><b>ok</b>'))"`，预期输出 `<b>ok</b>`（script 被剥离）。
- [ ] **Step 3:** 若安装失败，回退 `bleach>=6,<7` 并在 change-note 注明；仍失败则提请人工。
- [ ] **Step 4:** `git add backend/requirements.txt && git commit -m "chore(reports): add nh3 for markdown HTML sanitization"`。

---

### Task 2: report_model 扩展 RecommendationCard / SourceCard

**Files:** Modify `backend/app/geo_monitoring/reports/report_model.py`; Test: `backend/tests/geo_monitoring/reports/test_report_model_fields.py`.

**Interfaces (Produces):** `RecommendationCard(title, basis, action, *, target_platforms="", target_sources="", content_form="", channel="", expected_metric="")`；`SourceCard(..., site_name="")`。

- [ ] **Step 1: 写失败测试**

```python
from app.geo_monitoring.reports.report_model import RecommendationCard, SourceCard

def test_recommendation_card_optional_fields_default_empty():
    card = RecommendationCard(title="t", basis="b", action="a")
    assert card.target_platforms == ""
    assert card.channel == ""
    assert card.expected_metric == ""

def test_source_card_has_site_name_default():
    card = SourceCard(domain="example.com", source_name="示例", source_type="web",
                      citation_count=1, share_percent="10%")
    assert card.site_name == ""
```

- [ ] **Step 2:** 运行 `backend\.venv\Scripts\python.exe -m pytest backend\tests\geo_monitoring\reports\test_report_model_fields.py -v` → FAIL（字段不存在）。
- [ ] **Step 3:** 在两个 dataclass 增加可选字段（带默认值，置于现有字段之后，`examples` 之后）。
- [ ] **Step 4:** 重跑 → PASS。
- [ ] **Step 5:** commit。

---

### Task 3: 底层注入 platform_name 与 site_name（renderer.py）

**Files:** Modify `backend/app/geo_monitoring/reports/renderer.py`; Test: `backend/tests/geo_monitoring/reports/test_report_platform_name.py`。

**Consumes:** `AIPlatform`（platform_code→platform_name）、`AnswerCitation.site_name`。
**Produces:** context 中 `platforms/sources/answers/agent_insights/platform_scoreboard/prompt_scene_cards` 各项含 `platform_name`；`sources[]` 与 `top_source_cards[]` 含 `site_name`；citation dict 含 `site_name`。

- [ ] **Step 1: 写失败测试**（用 `rich_analyzed_run` 夹具，platform_name≠code、citation 有 site_name）。

```python
def test_context_attaches_platform_name(session_factory, rich_analyzed_run):
    from app.geo_monitoring.reports.renderer import build_report_context
    with session_factory() as db:
        ctx = build_report_context(db, rich_analyzed_run["run_id"])
    names = {p["platform_name"] for p in ctx["platforms"]}
    assert "通义千问" in names            # platform_name≠code
    assert all(p["platform_name"] for p in ctx["platforms"])

def test_context_attaches_site_name(session_factory, rich_analyzed_run):
    from app.geo_monitoring.reports.renderer import build_report_context
    with session_factory() as db:
        ctx = build_report_context(db, rich_analyzed_run["run_id"])
    assert any(s.get("site_name") for s in ctx["sources"])
    assert any(c.get("site_name") for a in ctx["answers"] for c in a["citations"])
```

- [ ] **Step 2:** 运行 → FAIL。
- [ ] **Step 3:** 在 `build_report_context` 中：
  - 加载 `platform_map = _load_platform_name_map(db)`（`select(AIPlatform.platform_code, AIPlatform.platform_name)`）。
  - `_display_platform_name(code, name)` = `name or _PLATFORM_DISPLAY_NAMES.get(code) or code`，其中 `_PLATFORM_DISPLAY_NAMES` 复用 `services/platforms.py` 的 `OFFICIAL_PLATFORMS`/`MOLIZHISHU_PLATFORM_MAPPINGS` 合并（import 复用，避免重复维护）。
  - 组装 `platforms`、`answers`、`agent_insights` 时附 `platform_name`。
  - 加载 `site_map = _load_domain_site_name_map(db, run.id)`（按 domain 分组取最常见非空 `AnswerCitation.site_name`）。
  - `sources[]` 附 `site_name = site_map.get(domain) or row.source_name or domain`。
  - citation dict 增加 `"site_name": citation.site_name`。
  - `_build_platform_scoreboard` / `_build_prompt_scene_cards` / `_build_top_source_cards` 透传 `platform_name`/`site_name`（见接口）。
- [ ] **Step 4:** 重跑 → PASS。
- [ ] **Step 5:** commit。

---

### Task 4: 9 个 KPI（template_builder）

**Files:** Modify `backend/app/geo_monitoring/reports/template_builder.py`（`_build_overall_kpis` 与 `build_structured_report` 调用）；Test: `backend/tests/geo_monitoring/reports/test_report_kpis.py`。

**Consumes:** `_extract_sentiment(platforms)`、目标品牌池化提及率（来自 `summary_json.metrics.brand_visibility`）。
**Produces:** `overall_kpis.data["items"]` 长度 9，含 `情感正中占比`/`负向占比`/`品牌提及率`。

- [ ] **Step 1: 写失败测试**（手工 context，含 sentiment 与 brand_visibility）。

```python
from app.geo_monitoring.reports.template_builder import build_structured_report

def _ctx_with_metrics():
    ctx = _minimal_context(with_sources=True, with_prompts=True)
    ctx["platforms"][0]["summary_json"] = {"metrics": {
        "brand_visibility": {"numerator": 3, "denominator": 5, "rate": "0.6"},
        "positive_rate": {"numerator": 2, "denominator": 5},
        "neutral_rate": {"numerator": 2, "denominator": 5},
        "negative_rate": {"numerator": 1, "denominator": 5},
        "brand_metrics": [{"brand_name": "目标品牌", "mention_rate": {"numerator": 3, "denominator": 5}, "mention_count": 3, "average_mention_rank": 1, "share_of_voice": "0.6", "brand_score": 80}],
    }}
    return ctx

def test_overall_kpis_has_nine_items_with_new_metrics():
    doc = build_structured_report(_ctx_with_metrics())
    kpi = doc.get_section("overall_kpis")
    labels = [i.label for i in kpi.data["items"]]
    assert len(labels) == 9
    assert "情感正中占比" in labels
    assert "负向占比" in labels
    assert "品牌提及率" in labels
    by_label = {i.label: i.value for i in kpi.data["items"]}
    assert by_label["情感正中占比"] == "80%"   # (2+2)/5
    assert by_label["负向占比"] == "20%"        # 1/5
    assert by_label["品牌提及率"] == "60%"       # 3/5 pooled
```

- [ ] **Step 2:** 运行 → FAIL（仍为 6 个）。
- [ ] **Step 3:**
  - 新增 `_pooled_brand_mention_rate(platforms) -> Decimal|None`：汇总各平台 `metrics.brand_visibility.numerator/denominator`。
  - `_extract_sentiment` 返回的 dict 增加 `positive_neutral_rate`（pos+neutral 池化）与 `negative_rate`（池化）—— 实际上 `_extract_sentiment` 已池化各率；新增辅助 `_sentiment_kpi_rates(sentiment)`。
  - 修改 `_build_overall_kpis(context, *, sentiment, brand_mention_rate)` 追加 3 个 `KpiItem`；无 sentiment 数据时 value=`—`、hint=`暂无情感数据`。
  - `build_structured_report` 计算 `brand_mention_rate = _pooled_brand_mention_rate(platforms)` 并传入。
- [ ] **Step 4:** 重跑 → PASS。
- [ ] **Step 5:** commit。

---

### Task 5: 梯队解释（template_builder）

**Files:** Modify `template_builder.py`; Test: `test_report_tier_and_recommendations.py`。

**Produces:** `TIER_SCORES={1:100,2:70,3:50}`（≥4→30）、`tier_explanation()->{"meaning","enum","calc"}`；`prompt_scene_extremes.data["tier_note"]`。

- [ ] **Step 1: 写失败测试**

```python
from app.geo_monitoring.reports.template_builder import build_structured_report, tier_explanation, TIER_SCORES

def test_tier_scores_match_analysis_rule():
    assert TIER_SCORES == {1: 100, 2: 70, 3: 50}

def test_tier_explanation_has_three_parts():
    exp = tier_explanation()
    assert {"meaning", "enum", "calc"} <= set(exp)
    assert "第 1 梯队" in exp["enum"] and "未提及" in exp["enum"]
    assert "首次出现位置" in exp["calc"]

def test_extremes_section_carries_tier_note():
    ctx = _minimal_context(with_sources=False, with_prompts=True)
    doc = build_structured_report(ctx)
    sec = doc.get_section("prompt_scene_extremes")
    assert sec and sec.data.get("tier_note")
```

- [ ] **Step 2:** 运行 → FAIL。
- [ ] **Step 3:** 在 template_builder 顶部定义 `TIER_SCORES` 与 `TIER_LABELS`、`tier_explanation()`（含义：目标品牌在该问题回答中的相对位置；枚举：第 1/2/3…梯队、未提及；计算：按目标品牌在回答中首次出现位置排序的 1-based 名次，得分 `_RANK_SCORES`，引用 `analysis/competitors.py:102`）。`_build_prompt_scene_extremes` 的 `data` 增加 `"tier_note": tier_explanation()`。
- [ ] **Step 4:** 重跑 → PASS。
- [ ] **Step 5:** commit。

---

### Task 6: 多平台 Top10 + site_name（template_builder）

**Files:** Modify `template_builder.py`（`_build_platform_source_top_tables`、`_build_platform_source_top10`）；Test: `test_report_sources_and_excerpts.py`。

**Produces:** 每个 platform_code 一张表（None→「未知平台」稳定排序），行含 `site_name`；标题用 `platform_name`。

- [ ] **Step 1: 写失败测试**（手工 context，2 平台 sources，含 site_name）

```python
def test_platform_top10_one_table_per_platform_with_site_name():
    ctx = _minimal_context(with_sources=False)
    ctx["sources"] = [
        {"platform_code": "qwen", "domain": "a.com", "source_name": "A站", "site_name": "A站点",
         "citation_count": 5, "brand_related_count": 1, "share_rate": "0.5"},
        {"platform_code": "deepseek", "domain": "b.com", "source_name": "B站", "site_name": "B站点",
         "citation_count": 3, "brand_related_count": 0, "share_rate": "0.3"},
    ]
    doc = build_structured_report(ctx)
    sec = doc.get_section("platform_source_top10")
    platform_codes = {t["platform_code"] for t in sec.data["tables"]}
    assert platform_codes == {"qwen", "deepseek"}
    assert all("site_name" in r for t in sec.data["tables"] for r in t["rows"])
```

- [ ] **Step 2:** 运行 → FAIL（site_name 缺；多平台可能通过但断言 site_name）。
- [ ] **Step 3:** `_build_platform_source_top_tables` 行 dict 增加 `"site_name": row.get("site_name") or row.get("source_name") or row.get("domain")`；分组 key None→「未知平台」；保留按 platform_code 排序。表标题改 platform_name 由模板处理（数据层保留 platform_code + 附加 platform_name）—— 在 table dict 增加 `platform_name`。
- [ ] **Step 4:** 重跑 → PASS。
- [ ] **Step 5:** commit。

---

### Task 7: 高权重来源追踪 Top5 + site_name（template_builder + renderer）

**Files:** Modify `template_builder.py`（`_build_source_tracking`）、`renderer.py`（`_build_top_source_cards` 截断 5）；Test: `test_report_sources_and_excerpts.py`。

- [ ] **Step 1: 写失败测试**

```python
def test_source_tracking_top5_with_site_name():
    ctx = _minimal_context(with_sources=False)
    ctx["top_source_cards"] = [
        {"domain": f"d{i}.com", "source_name": f"S{i}", "site_name": f"站点{i}",
         "source_type": "web", "citation_count": 10 - i, "share_percent": f"{10-i}%",
         "prompts": [], "platforms": [], "examples": []}
        for i in range(8)
    ]
    doc = build_structured_report(ctx)
    sec = doc.get_section("source_tracking")
    assert len(sec.data["cards"]) == 5
    assert all(c.site_name for c in sec.data["cards"])
```

- [ ] **Step 2:** 运行 → FAIL（当前 10 且 SourceCard 无 site_name）。
- [ ] **Step 3:** `renderer._build_top_source_cards` 返回 `[:5]`；组装时附 `site_name`。`template_builder._build_source_tracking` 构造 `SourceCard(..., site_name=card.get("site_name") or card.get("source_name") or card.get("domain"))`，并限制 `cards[:5]`。
- [ ] **Step 4:** 重跑 → PASS。
- [ ] **Step 5:** commit。

---

### Task 8: 高价值信源机会 site_name（template_builder）

**Files:** Modify `template_builder.py`（`_collect_source_opportunities`）；Test: `test_report_sources_and_excerpts.py`。

- [ ] **Step 1: 写失败测试**

```python
def test_source_opportunities_carry_site_name():
    ctx = _minimal_context(with_sources=False)
    ctx["sources"] = [
        {"platform_code": "qwen", "domain": "x.com", "source_name": "X站", "site_name": "X站点",
         "citation_count": 4, "brand_related_count": 1, "share_rate": "0.4"},
    ]
    doc = build_structured_report(ctx)
    sec = doc.get_section("source_opportunities")
    assert sec and sec.data["rows"][0]["site_name"] == "X站点"
```

- [ ] **Step 2:** 运行 → FAIL。
- [ ] **Step 3:** `_collect_source_opportunities` bucket 增加 `site_name`（取该 domain 的 site_name/source_name），row 输出含 `site_name`。
- [ ] **Step 4:** 重跑 → PASS。
- [ ] **Step 5:** commit。

---

### Task 9: 详细优化建议（renderer + template_builder）

**Files:** Modify `renderer.py`（`_build_recommendations`）、`template_builder.py`（`_build_recommendations` 构造 `RecommendationCard`）；Test: `test_report_tier_and_recommendations.py`。

**Produces:** 每条建议含 `target_platforms/target_sources/content_form/channel/expected_metric`，覆盖 GEO 内容生成 / 文章发布 / 市场营销。

- [ ] **Step 1: 写失败测试**

```python
def test_recommendations_have_rich_fields_and_three_directions():
    ctx = _minimal_context(with_sources=True, with_prompts=True)
    doc = build_structured_report(ctx)
    sec = doc.get_section("recommendations")
    cards = sec.data["cards"]
    assert cards
    for c in cards:
        assert c.target_platforms and c.content_form and c.channel and c.expected_metric
    joined = " ".join(c.title + c.action + c.content_form for c in cards)
    # 三方向至少在内容形态/渠道字段中体现
    assert any(k in joined for k in ("GEO", "内容生成", "问答", "文章", "发布", "媒体", "营销", "活动"))
```

- [ ] **Step 2:** 运行 → FAIL（新字段为空）。
- [ ] **Step 3:** `renderer._build_recommendations` 每条 dict 增加 `target_platforms/target_sources/content_form/channel/expected_metric`（基于 weak_platforms/weak_prompts/top_sources 填充具体值，避免空泛）；至少包含三条分别偏向 GEO 内容生成、文章发布、市场营销。`template_builder._build_recommendations` 透传到 `RecommendationCard`。
- [ ] **Step 4:** 重跑 → PASS。
- [ ] **Step 5:** commit。

---

### Task 10: 原始回答摘录每核心词一条 + 不截断（template_builder + renderer）

**Files:** Modify `template_builder.py`（`_build_appendix_answers`）、`renderer.py`（answers 已含 platform_name）；Test: `test_report_sources_and_excerpts.py`。

**Produces:** 按 `prompt_id` 分组每组 1 条（最早 collected_at、次最小 answer.id、非空 raw_text）；保留全量 raw_text；附 `platform_name`。

- [ ] **Step 1: 写失败测试**

```python
def test_appendix_one_excerpt_per_prompt_not_truncated():
    ctx = _minimal_context(with_sources=False)
    long_text = "回答内容" * 300   # 远超旧 800 截断
    ctx["answers"] = [
        {"platform_code": "qwen", "platform_name": "通义千问", "prompt_id": 1,
         "prompt_text": "Q1", "raw_text": long_text, "collected_at": "2026-07-01T00:00:00"},
        {"platform_code": "deepseek", "platform_name": "DeepSeek", "prompt_id": 1,
         "prompt_text": "Q1", "raw_text": "另一条", "collected_at": "2026-07-02T00:00:00"},
        {"platform_code": "qwen", "platform_name": "通义千问", "prompt_id": 2,
         "prompt_text": "Q2", "raw_text": "Q2回答", "collected_at": "2026-07-01T00:00:00"},
    ]
    doc = build_structured_report(ctx)
    sec = doc.get_section("appendix_answers")
    rows = sec.data["rows"]
    assert {r["prompt_id"] for r in rows} == {1, 2}   # 每个 prompt 一条
    q1 = next(r for r in rows if r["prompt_id"] == 1)
    assert q1["platform_name"] == "通义千问"          # 取最早
    assert q1["raw_text"] == long_text                # 未截断
```

- [ ] **Step 2:** 运行 → FAIL（旧逻辑取前 6 且截断 800）。
- [ ] **Step 3:** 重写 `_build_appendix_answers`：按 `prompt_id` 分组，组内排序 `(collected_at, answer id)` 取首条非空 raw_text；row 含 `prompt_id/prompt_text/platform_name/raw_text(全量)`。`answers` 加载时确保带 `collected_at`（renderer 组装 answer dict 已可加）。
- [ ] **Step 4:** 重跑 → PASS。
- [ ] **Step 5:** commit。

---

### Task 11: platform_name 全量替换 + 数据层兜底（template_builder）

**Files:** Modify `template_builder.py`（heatmap col_labels、extremes、gap cards 等使用 platform_name）；Test: `test_report_platform_name.py`。

- [ ] **Step 1: 写失败测试**（断言 section 数据中展示名存在）

```python
def test_sections_carry_platform_name():
    ctx = _minimal_context(with_sources=True, with_prompts=True)
    ctx["platforms"][0]["platform_name"] = "通义千问"
    for p in ctx["platform_scoreboard"]: p["platform_name"] = "通义千问"
    for c in ctx["prompt_scene_cards"]: c["platform_name"] = "通义千问"
    doc = build_structured_report(ctx)
    hm = doc.get_section("prompt_platform_heatmap").data["heatmap"]
    assert "通义千问" in hm.col_labels
```

- [ ] **Step 2:** 运行 → FAIL。
- [ ] **Step 3:** `_build_prompt_heatmap` col 用 `card.get("platform_name") or card.get("platform_code")`；`_extreme_row`、`_collect_platform_gap_cards` 透传 platform_name。
- [ ] **Step 4:** 重跑 → PASS。
- [ ] **Step 5:** commit。

---

### Task 12: HTML 模板 + CSS（structured_report.html.j2）

**Files:** Modify `structured_report.html.j2`；Test: `test_report_tables.py`、`test_report_sources_and_excerpts.py`、更新 `test_html_report_renderer.py`。

**Consumes:** Task 3–11 的数据字段。
**Produces:** HTML 含 platform_name、9 KPI（3×3）、站点名称列、梯队说明、Top5、详细建议、每核心词摘录（Markdown 渲染+净化）；表格 CSS 不裁切。

- [ ] **Step 1: 写失败测试**

```python
def test_html_renders_all_module_changes(session_factory, rich_analyzed_run):
    from app.geo_monitoring.reports.renderer import build_report_context
    from app.geo_monitoring.reports.html_renderer import render_html_from_context
    with session_factory() as db:
        html = render_html_from_context(build_report_context(db, rich_analyzed_run["run_id"]))
    assert "通义千问" in html
    assert "情感正中占比" in html and "品牌提及率" in html
    assert "站点名称" in html
    assert "梯队" in html
    for kw in ["目标平台", "内容形态", "执行渠道", "预期"]:
        assert kw in html

def test_html_table_css_prevents_clipping():
    # 构造 context → html，断言 CSS 含 table-layout:fixed / word-break
    ...

def test_html_markdown_sanitized(session_factory, xss_analyzed_run):
    # 更新现有 XSS 测试：raw_text 含 <script>，渲染后应被净化（不存在 <script>）
    ...
```

- [ ] **Step 2:** 运行 → FAIL。
- [ ] **Step 3:**
  - CSS：`table { table-layout: fixed; } th,td { word-break: break-word; overflow-wrap:anywhere; }`，`.table-wrap { overflow-x: auto; }`（不再 hidden 截断），`.kpi-grid` 维持 `repeat(3,1fr)`，表头/单元格小字号。
  - platform_code → platform_name 全替换（标题、表格、热力图、摘录、平台洞察、品牌得分、竞品排名）。
  - Top10 表头「站点名称」并渲染 `row.site_name`；表标题 `pt.platform_name`。
  - source_tracking 卡片标题 `domain（site_name）`；Top5（模板再截 `[:5]` 保险）。
  - opportunities 表加「站点名称」列。
  - recommendations 卡片渲染六要素（目标平台/信源、内容形态、渠道、预期指标）。
  - appendix：每条 `问题` + `回答内容`，回答内容用 `{{ row.raw_text|render_markdown|safe }}`（自定义 Jinja filter `render_markdown`：`nh3.clean(markdown.markdown(text), attributes=..., tags=...)`）。
  - 新增 `_render_markdown_filter` 注册到 `_structured_jinja_env.filters`。
- [ ] **Step 4:** 重跑 → PASS（含更新后的 XSS 净化断言）。
- [ ] **Step 5:** commit。

---

### Task 13: ReportLab 渲染层（pdf_renderer + pdf_components + pdf_style）

**Files:** Modify `pdf_components.py`（`kpi_strip` 3×3、`data_table` 列宽/字号/padding）、`pdf_renderer.py`（各 `_render_*` 用 platform_name、梯队说明、site_name、建议六要素、摘录、列宽权重）、`pdf_style.py`（小字号表格样式）；Test: `test_report_tables.py`。

**Produces:** PDF 生成不报错；platform_name、梯队说明、site_name、六要素建议、完整摘录出现；`kpi_strip` 3 个一行。

- [ ] **Step 1: 写失败测试**

```python
def test_pdf_renders_without_error_and_carries_text(session_factory, rich_analyzed_run):
    from app.geo_monitoring.reports.renderer import build_report_context
    from app.geo_monitoring.reports.template_builder import build_structured_report
    from app.geo_monitoring.reports.pdf_renderer import render_structured_pdf
    with session_factory() as db:
        doc = build_structured_report(build_report_context(db, rich_analyzed_run["run_id"]))
    pdf = render_structured_pdf(doc)
    assert pdf[:4] == b"%PDF"
    # 文本提取（如 pdfminer 可用）断言含 platform_name/站点名称；否则断言生成成功 + 样式配置

def test_kpi_strip_wraps_three_per_row():
    from app.geo_monitoring.reports.report_model import KpiItem
    from app.geo_monitoring.reports.pdf_components import kpi_strip
    from app.geo_monitoring.reports.pdf_style import build_styles
    items = [KpiItem(f"K{i}", str(i)) for i in range(9)]
    flow = kpi_strip(items, build_styles())
    # 断言 flow 由 3 行组成（每行一个 Table，含 3 卡）
    ...
```

- [ ] **Step 2:** 运行 → FAIL。
- [ ] **Step 3:**
  - `kpi_strip` 改为按 3 个一组切成多行 Table，行间距 spacer。
  - `data_table` 列宽动态：已有 `_col_widths(weights)`；各 `_render_*` 调整 weights、字号用 `table_cell`（8.5）或新增更小样式；padding 4→3。
  - `_render_platform_scoreboard`/`_render_brand_ranking`/`_render_platform_source_top10`/`_render_source_opportunities` 行用 platform_name、site_name；表头加「站点名称」（Top10/机会）。
  - `_render_prompt_extremes` 增加梯队说明 `info_card` 或 `paragraph(tier_note...)`。
  - `_render_source_tracking` Top5 + `domain（site_name）`。
  - `_render_recommendations` 卡片渲染六要素（`recommendation_card_view` 扩展或新增字段行）。
  - `_render_appendix_answers`：每条 `问题` + `回答内容`（Paragraph，换行），不截断；platform_name 标签。
- [ ] **Step 4:** 重跑 → PASS。
- [ ] **Step 5:** commit。

---

### Task 14: Markdown 模板对齐（report.md.j2）

**Files:** Modify `report.md.j2`；Test: `test_renderer.py`（`test_render_markdown_includes_core_sections` 扩展）。

- [ ] **Step 1: 写失败测试**

```python
def test_markdown_includes_new_fields(session_factory, rich_analyzed_run):
    from app.geo_monitoring.reports.renderer import build_report_context, render_markdown
    with session_factory() as db:
        md = render_markdown(build_report_context(db, rich_analyzed_run["run_id"]))
    assert "通义千问" in md
    assert "情感正中占比" in md and "品牌提及率" in md
    assert "站点名称" in md
    assert "梯队" in md
    assert "预期" in md  # 建议六要素
```

- [ ] **Step 2:** 运行 → FAIL。
- [ ] **Step 3:** `report.md.j2` 同步：platform_name 替换、9 KPI 块（新增 3 行）、Top10 站点名称、Top5、机会 site_name、梯队解释段、建议六要素、每核心词摘录（`**问题:**` + 原始 raw_text）。
- [ ] **Step 4:** 重跑 → PASS。
- [ ] **Step 5:** commit。

---

### Task 15: rich_analyzed_run 夹具 + 集成回归

**Files:** Modify `backend/tests/geo_monitoring/reports/conftest.py`。

- [ ] **Step 1:** 新增 `rich_analyzed_run` 夹具：≥2 平台（`platform_name`≠code，如 qwen→通义千问、deepseek→DeepSeek）、≥2 prompt、citation 带 `site_name`、`Answer.provider_sentiment`、运行 `run_analysis` 后必要时直接覆写一条 `PlatformAnalysis.summary_json.metrics` 含 brand_metrics+情感率（保证 brand_ranking/sentiment/KPI 有数据）。
- [ ] **Step 2:** 运行 `backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\reports --basetemp .pytest-tmp`，确保新测试与既有测试全绿。
- [ ] **Step 3:** commit。

---

### Task 16: 文档变更片段 + codegraph

**Files:** Create `docs/change-notes/report-modules-enhancement.md`。

- [ ] **Step 1:** 写变更片段：各模块字段/列变化、站点名称口径、梯队口径来源、Markdown 净化（nh3）、新依赖、对 `docs/API测试文档.md` 无影响（报告接口契约不变）。
- [ ] **Step 2:** `git add docs/change-notes/report-modules-enhancement.md && git commit -m "docs(change-notes): report modules enhancement"`。
- [ ] **Step 3:** 仓库根执行 `codegraph status && codegraph sync && codegraph status`。
- [ ] **Step 4:** 最终回归：`backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring --basetemp .pytest-tmp`。

---

## Self-Review

- **Spec coverage:** 需求 1→T4,12,13,14；2→T3,11,12,13,14；3→T12,13(+test_report_tables)；4→T5,12,13,14；5→T6,12,13,14；6→T7,12,13,14；7→T8,12,13,14；8→T9,12,13,14；9→T10,12,13,14。全覆盖。
- **Placeholder:** 无 TBD；实现细节已在各 Step 给出关键代码/接口，剩余字段透传为机械改动。
- **Type consistency:** `tier_explanation()`、`TIER_SCORES`、`RecommendationCard`/`SourceCard` 新字段、`_display_platform_name`/`_load_*_map` 签名在 Produces 中一致。

## Execution Handoff

共享文件多 → 推荐 **Inline Execution**（executing-plans），顺序编辑、按任务 commit、checkpoint 回归。
