# Task 15 Fix1 Report — Quality P1 blockers

**日期：** 2026-08-02  
**分支：** `dev-restructure/zzy-restructure_all_schema_and_service_logic`  
**STATUS：** `DONE`

---

## Summary

修复 Task 15 review 三项 P1：补 Observation 替换测（信源 filter/pagination、reference exclusion、情感 trend / answers drill）；将 `type-trends` / `source-urls` / `project_source_urls` 切到 `ObservationCitation` under `ObservationScope`；消除 Answer 种子假绿的 reference exclusion 用例。

---

## P1 fixes

| Finding | Fix |
| --- | --- |
| Live contracts skipped without Observation replacements | 新增 `test_source_observation_filter_combo_and_pagination`、`test_sentiment_trend_daily_presence_observation`、`test_sentiment_phrase_answers_observation_id_drill`；顺带收紧 frozen `source_type` assert |
| Adjacent type-trends / source-urls still AnswerCitation | 切到 ObservationScope + ObservationCitation；API 不再经 AnalysisScope 读 Answer |
| `test_source_analysis_excludes_reference_rows` false green | 旧 Answer 用例 skip；新增 `test_source_observation_excludes_reference_rows`（`is_citation=False`） |

P2（recommended）：trend daily presence + answers 12-digit Observation id 已一并覆盖。

---

## Files changed

| Path | Change |
| --- | --- |
| `backend/app/geo_monitoring/services/source_analysis.py` | type-trends / URL loaders → ObservationCitation |
| `backend/app/geo_monitoring/api/source_analysis.py` | type-trends / project source-urls 走 Observation 服务入口 |
| `backend/tests/geo_monitoring/test_source_analysis_api.py` | Observation 补测；Answer type-trends/urls / reference 窄化 skip |
| `backend/tests/geo_monitoring/test_brand_sentiment_analysis.py` | trend + answers Observation 补测 |
| `docs/change-notes/source-sentiment-observation-query.md` | 记录相邻接口 cutover |

---

## Verify

```powershell
$env:ID_SEGMENT_NAMESPACE = "12"
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_source_analysis_api.py backend\tests\geo_monitoring\test_domain_source_type_classifier.py backend\tests\geo_monitoring\test_brand_sentiment_analysis.py
git diff --check
```

**结果：** **71 passed, 44 skipped**；`git diff --check` 干净。未改总 API 文档 / 0031 / push/PR。

---

## Commit

| Hash | Message |
| --- | --- |
| `e9e7fc0` | `fix(analysis): restore Observation coverage for source side APIs` |
| *(this report)* | `docs(sdd): add Task 15 Fix1 report` |
