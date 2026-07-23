# 域名分类回填覆盖 `is_citation=false` 参考资料

- 分支：`dev-fix/fqm-citation-source-type-backfill-references`（基于 `origin/test` @ `369608c`）
- 影响：分析前域名分类对当前 Run 的 `AnswerCitation.source_type` 回填范围

## 需求说明

`is_citation=false`（仅 `referenceList`、未命中正文引用）的行也参与域名采样与 `source_type` 回填，与 `is_citation=true` 一致。

## 行为变更

| 项 | 变更前 | 变更后 |
| --- | --- | --- |
| `_load_domain_samples` | 仅 `is_citation=true` | 当前 Run 未删除引用全部采样 |
| `_backfill_current_run` | 仅回填 `is_citation=true` | 当前 Run 未删除引用全部回填 |
| 信源分析统计 | 仅计 `is_citation=true` | **不变** |

取代 `M-citation-is-citation-flag.md` 中「domain_source_types 仅对 is_citation=true 采样/回填」的约定；该历史 change-note 正文不回改。无接口字段变更。

## 相关测试

```powershell
backend\.venv\Scripts\python.exe -m pytest -q `
  backend\tests\geo_monitoring\test_domain_source_type_classifier.py::test_backfills_source_type_for_is_citation_false_references
```
