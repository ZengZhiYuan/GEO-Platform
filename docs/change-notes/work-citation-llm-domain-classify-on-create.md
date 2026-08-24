# 作品引用追踪新增/导入 LLM 域名分类

## 变更摘要

批量新增（`POST /api/geo-monitoring/projects/{project_id}/citation-tracking/works/batch`）
与文件导入（`POST /api/geo-monitoring/projects/{project_id}/citation-tracking/works/import`）
创建追踪作品时，未命中「项目/品牌官方域名 → `geo_domain_source_type` 缓存表 → 确定性规则」
的域名，在请求内批量调用 LLM 域名分类器（复用采集分析阶段 prompt 与 reconcile/降级逻辑），
LLM 分类结果写入 `geo_domain_source_type`（`classification_source='llm'`）并回写
`TrackedWork.source_type` / `source_classifier_version`；LLM 失败降级 `other`，作品照常创建。
本变更取代 `work-citation-source-type-on-create.md` 中「创建路径只读缓存表，不写回」的表述。

## 接口影响

- 无新增/修改接口、请求字段或响应字段；创建响应 `source_type` / `source_type_label`
  为同步分类后的最终值（未命中域名不再固定 `other`）。
- 新增配置项 `WORK_TRACKING_LLM_SOURCE_CLASSIFY_ENABLED`（默认 `true`；关闭时行为与
  变更前一致，未命中域名直接落 `other`）。

## 数据与流程

- 无表结构变化，无 migration。
- LLM 分类成功的域名写入 `geo_domain_source_type`
  （`classification_source='llm'` + `classifier_version` + `model_name`）；
  官方域名/规则/缓存命中与 LLM 失败域名不写入。
- 缓存中已存在（含 `other` 条目）与规则/官方命中的域名不触发 LLM，避免重复付费分类。
- 批量/导入场景先收集未命中域名，一次 LLM 请求完成全部判定（分批阈值内单次调用）。
- LLM 调用在创建事务提交后进行，不进入长事务；不写 `AgentExecution`（作品场景无 run
  上下文），降级以结构化日志审计。

## 自动化测试

- `test_work_domain_llm_classify.py`：公共分类函数（单次批量调用、缓存写入 llm 来源、
  失败降级不写缓存、缓存 other/规则命中不触发 LLM、父域名 reconcile）与
  `create_works` 集成（开关开启分类回写、开关关闭不调 LLM、失败降级作品照常创建）。
- `test_work_citation_tracking_api.py`：导入链路经 LLM 分类。
- 回归：`test_domain_source_type_classifier.py`、`test_graph.py`、`test_config.py`、
  `test_work_link_checker.py`。

## 文档影响

- `.env.example` 与 `backend/tests/conftest.py`（测试环境默认关闭）已同步。
- `docs/geo-monitor/作品引用追踪前端对接接口文档.md` 无契约变化，集成阶段统一核对。
