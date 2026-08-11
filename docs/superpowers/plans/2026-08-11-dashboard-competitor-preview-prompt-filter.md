# Dashboard Competitor Preview Prompt Filter Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (- [ ]) syntax for tracking.

**Goal:** 让 dashboard/overview 的竞品提及率榜随 prompt_ids 的问题并集重新聚合，并返回目标品牌和全部启用竞品。

**Architecture:** Dashboard 先构建统一 ObservationScope，再把同一 prompt_ids 透传给内部竞品聚合服务。竞品服务沿用既有 Metric Engine、品牌身份合并、配置品牌桶和排序；Overview 仅投影现有的 boards.mention_rate，不增加响应层级或其他榜单。

**Tech Stack:** Python、FastAPI、SQLAlchemy 2.0、Pydantic、Observation/Metric Engine、pytest。

## Global Constraints

- 仅修改 backend/app/geo_monitoring/、对应测试和监测侧 change-note；不改前端、数据库 schema 或迁移。
- prompt_ids 未传时保持全问题聚合；传入时按所选问题并集计算；全非法或跨项目 ID 归一为空范围且不得回退全量。
- 榜单固定包含目标品牌与全部 active、未软删除竞品；不含 Provider-only 品牌，不截断为 Top 5。
- 保持既有排序：提及率降序、提及次数降序、品牌 ID 升序；目标品牌只由 is_target 标识，不固定置顶。
- 必须复用 ObservationScope 与 Metric Engine；不得在 Dashboard 重写品牌事实、别名归并或指标计算。
- Overview 的路径、Query 名称、competitor_preview.boards.mention_rate 层级和行字段保持兼容；仍不返回其他三类竞品榜。
- 所有后端命令使用 backend\.venv\Scripts\python.exe，测试不得连接真实平台或付费 LLM。
- 功能分支只创建 docs/change-notes/dashboard-competitor-preview-prompt-filter.md；总接口文档与原型映射留待 test / 指定集成分支。
- 不创建、切换、提交或推送分支；当前仓库规则要求用户显式授权后才能 Git commit。

---

## File Structure

- Modify: backend/app/geo_monitoring/services/competitor_analysis.py — 扩展内部竞品聚合入口并向 scope helper 传递 Prompt 条件。
- Modify: backend/app/geo_monitoring/services/dashboard.py — 在 Overview 的竞品调用点透传同一 prompt_ids。
- Modify: backend/tests/geo_monitoring/test_dashboard_api.py — 用 Observation / ObservationBrand 事实锁定筛选、并集和全量配置品牌行为。
- Create: docs/change-notes/dashboard-competitor-preview-prompt-filter.md — 记录接口行为、前端影响、验证和部署边界。
- Reference: docs/superpowers/specs/2026-08-11-dashboard-competitor-preview-prompt-filter-design.md — 已确认设计，不扩大其非目标范围。

## Task 1: 为按问题筛选的全量竞品榜建立失败回归

**Files:**

- Modify: backend/tests/geo_monitoring/test_dashboard_api.py（在 observation_golden_project 附近新增专用 helper 与 API 测试）

**Interfaces:**

- Consumes: GET /api/geo-monitoring/projects/{project_id}/dashboard/overview 的 run_id、platform_codes、重复 prompt_ids。
- Produces: test_dashboard_overview_competitor_preview_filters_prompt_ids_and_returns_all_configured_brands。

- [ ] **Step 1: 添加只含两问题的 Observation 事实夹具**

新增 _seed_dashboard_competitor_preview_prompt_filter_scope(session_factory) -> dict[str, Any]。helper 内按 observation_golden_project 的方式依次打开 session，调用 ensure_fact_tables(db)、init_segment_ids(session_factory)，再使用 MonitorProject、PromptSet、MonitorRun 和 brand_facts_repo.freeze_run_brand_scope 创建以下精确数据：

| 实体 | 数据 |
| --- | --- |
| 配置品牌 | 一个 active 目标品牌、六个 active 竞品 |
| Prompt | 两个 enabled、contains_brand=False 问题 A/B |
| Run | 一个 qwen、status="completed"、analysis_status="completed"、fact_integrity_status="passed" 的官方 Run |
| Prompt A 事实 | 一条成功有效 Observation；目标品牌与竞品 A 的 ObservationBrand.is_mentioned=True |
| Prompt B 事实 | 一条成功有效 Observation；目标品牌与竞品 B 的 ObservationBrand.is_mentioned=True |
| 其余竞品 | 不写对应提及事实，验证有样本时返回零提及品牌行 |

每个 Observation 都写入成功 ObservationAnalysisState；每个提及事实均使用 freeze_run_brand_scope 返回、匹配对应配置品牌的 run_brand_scope_id。夹具返回项目、Run、两个 Prompt、目标/竞品 A/竞品 B 和全部七个配置品牌 ID。

新增行转换助手：

~~~python
def _mention_rate_by_brand(overview: dict[str, Any]) -> dict[int, tuple[str | None, int | None]]:
    rows = overview["competitor_preview"]["boards"]["mention_rate"]
    return {
        row["brand_id"]: (row["mention_rate"], row["mention_count"])
        for row in rows
    }
~~~

- [ ] **Step 2: 写入会失败的 API 回归**

新增以下测试，并对同一 run_id 依次请求 A、B、A+B、B+A 及不存在的 Prompt：

~~~python
def test_dashboard_overview_competitor_preview_filters_prompt_ids_and_returns_all_configured_brands(
    client, session_factory
):
    seeded = _seed_dashboard_competitor_preview_prompt_filter_scope(session_factory)
    base = f"/api/geo-monitoring/projects/{seeded['project_id']}/dashboard/overview"
    a = client.get(base, params=[("run_id", seeded["run_id"]), ("prompt_ids", seeded["prompt_a_id"])]).json()["data"]
    b = client.get(base, params=[("run_id", seeded["run_id"]), ("prompt_ids", seeded["prompt_b_id"])]).json()["data"]
    both = client.get(base, params=[("run_id", seeded["run_id"]), ("prompt_ids", seeded["prompt_a_id"]), ("prompt_ids", seeded["prompt_b_id"])]).json()["data"]

    a_rates = _mention_rate_by_brand(a)
    b_rates = _mention_rate_by_brand(b)
    both_rates = _mention_rate_by_brand(both)
    assert a_rates[seeded["competitor_a_id"]] == ("1.0000", 1)
    assert a_rates[seeded["competitor_b_id"]] == ("0.0000", 0)
    assert b_rates[seeded["competitor_a_id"]] == ("0.0000", 0)
    assert b_rates[seeded["competitor_b_id"]] == ("1.0000", 1)
    assert both_rates[seeded["competitor_a_id"]] == ("0.5000", 1)
    assert both_rates[seeded["competitor_b_id"]] == ("0.5000", 1)
    assert set(both_rates) == set(seeded["configured_brand_ids"])
    assert len(both_rates) == 7
~~~

补充断言：B+A 与 A+B 的字典相同；无效 Prompt 的所有返回行 mention_rate is None，证明不回退全量；is_target 只标记目标品牌；榜单满足现有三层排序键。连续的 A/B 请求也同时覆盖缓存隔离。

- [ ] **Step 3: 运行测试，确认 Red 状态**

运行：

~~~powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_dashboard_api.py -k "competitor_preview_filters_prompt_ids"
~~~

预期：失败。现有 Dashboard 未把 prompt_ids 传给 get_competitor_analysis，所以 A/B 请求都会返回全问题的 "0.5000"，而非单问题的 "1.0000" / "0.0000"。

## Task 2: 透传 Prompt 条件到内部竞品聚合

**Files:**

- Modify: backend/app/geo_monitoring/services/competitor_analysis.py:655-682
- Modify: backend/app/geo_monitoring/services/dashboard.py:562-574
- Test: backend/tests/geo_monitoring/test_dashboard_api.py::test_dashboard_overview_competitor_preview_filters_prompt_ids_and_returns_all_configured_brands

**Interfaces:**

- Consumes: Dashboard builder 的 prompt_ids: Collection[int] | None。
- Produces: get_competitor_analysis(..., prompt_ids: Collection[int] | None = None) -> dict[str, Any]，使 boards["mention_rate"] 受该条件约束。

- [ ] **Step 1: 扩展竞品服务签名并传入既有 scope helper**

在 get_competitor_analysis 中，紧接 platform_codes 增加：

~~~python
prompt_ids: Collection[int] | None = None,
~~~

并更新其 _observation_scope_for_competitor 调用：

~~~python
_project, scope, data_scope = _observation_scope_for_competitor(
    db,
    project_id,
    run_id=run_id,
    run_ids=run_ids,
    platform_codes=platform_codes,
    prompt_ids=prompt_ids,
    start_at=start_at,
    end_at=end_at,
)
~~~

不要改 _build_boards、CompetitorAnalysisBoardRowRead 或 Dashboard schema；它们已有全量配置品牌行、排序和 is_target。prompt_ids=None 必须保持其余调用方的全问题行为。

- [ ] **Step 2: 在 Dashboard 调用点透传同一筛选条件**

将 _build_dashboard_overview_from_scope 中的调用改为：

~~~python
competitor_data = competitor_analysis_service.get_competitor_analysis(
    db,
    project_id,
    run_id=anchor.id,
    run_ids=period_run_ids if len(period_run_ids) > 1 else None,
    platform_codes=platform_codes,
    prompt_ids=prompt_ids,
    start_at=None,
    end_at=None,
)
~~~

删除该调用点的 brand_scope="top5"。不得让竞品扩展 KPI 回填 Overview KPI，也不得改变 _competitor_preview_payload 只投影 mention_rate 的职责。

- [ ] **Step 3: 运行新增测试，确认 Green 状态**

运行：

~~~powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_dashboard_api.py -k "competitor_preview_filters_prompt_ids"
~~~

预期：通过，A/B 单问题、A+B 并集、参数顺序、完整品牌集合、零提及品牌、空范围和排序断言全部成立。

- [ ] **Step 4: 运行 Dashboard 回归集**

运行：

~~~powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_dashboard_api.py
~~~

预期：通过；现有 daily-latest 预览测试继续证明竞品榜纳入非锚点 Run，未传 prompt_ids 的路径不变。

## Task 3: 记录监测侧契约并做最终验证

**Files:**

- Create: docs/change-notes/dashboard-competitor-preview-prompt-filter.md
- Reference only: docs/API接口文档.md、docs/原型功能_API映射整合精简版.md

**Interfaces:**

- Consumes: 已通过的 Dashboard API 回归与最终实现。
- Produces: 供集成分支同步两份总文档的 change-note。

- [ ] **Step 1: 创建完整 change-note**

创建 docs/change-notes/dashboard-competitor-preview-prompt-filter.md，必须逐项说明：

~~~markdown
# Dashboard 竞品预览按问题筛选

## 契约变化

- competitor_preview.boards.mention_rate 现在按已选 Run ∩ 平台 ∩ prompt_ids 的自然样本重新聚合。
- 未传 prompt_ids 保持全问题聚合；非法或跨项目 ID 归一为空范围，不回退全量。
- 榜单返回目标品牌和全部 active、未删除竞品，不以 Top 5 截断，也不返回 Provider-only 品牌。

## 原型影响

- 数据大盘竞品区移除五条上限和对应文案；继续通过 is_target 标识目标品牌。

## 测试

- 写入新增 pytest 用例名称和完整 Dashboard 回归命令。

## 生命周期、配置与部署影响

- 无数据库迁移、无配置新增、无采集生命周期或部署变更。
~~~

不直接修改总 API 文档或原型映射。交接集成分支时，要求删除“竞品预览不按 prompt_ids 过滤”和“最多 5 条”，替换成最终筛选和品牌集合契约。

- [ ] **Step 2: 执行最终功能和文档验证**

运行：

~~~powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_dashboard_api.py
git diff --check
~~~

预期：pytest 全部通过，git diff --check 无输出。

- [ ] **Step 3: 同步并检查 CodeGraph 索引**

源码改动后运行：

~~~powershell
codegraph status
codegraph sync
codegraph status
~~~

预期：最终状态不再提示待同步源码。索引失败时单独报告，不推翻已通过的 pytest。

- [ ] **Step 4: 检查最终范围，不执行未经授权的 Git 操作**

运行：

~~~powershell
git status --short
git diff -- backend/app/geo_monitoring/services/competitor_analysis.py backend/app/geo_monitoring/services/dashboard.py backend/tests/geo_monitoring/test_dashboard_api.py docs/change-notes/dashboard-competitor-preview-prompt-filter.md
~~~

确认只包含计划内的服务、测试和 change-note 改动，且无密钥、乱码或无关重构。不要执行 git add、git commit、创建分支、推送或 PR；这些操作需用户另行明确授权。
