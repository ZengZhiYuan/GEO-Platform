# 作品新增/批量上传 LLM 域名分类设计

- 日期：2026-08-19
- 分支：dev-fix/zzy-fix_work_citation_tracking_logic
- 主题：新增/批量上传作品时，对未命中官方域名/缓存/规则的 URL 域名调用 LLM 分类，并写入 `geo_domain_source_type` 表

## 背景与目标

当前作品新增（手工单条/批量）与文件导入共用 `create_works`（[work_citation_tracking.py:185](backend/app/geo_monitoring/services/work_citation_tracking.py#L185)），域名分类通过只读函数 `resolve_source_types_for_domains`（[domain_source_types.py:318](backend/app/geo_monitoring/services/domain_source_types.py#L318)）按 官方域名 → 缓存表 → 内置规则 → `other` 判定；未命中域名直接落 `other`，不会触发 LLM。

目标：未命中官方域名/缓存/规则的域名通过 LLM 分类；批量新增/导入时先收集未命中域名，一次 LLM 调用批量判定（与采集分析阶段 `classify_run_source_types` 一致）；LLM 分类结果写入 `geo_domain_source_type` 缓存表。

## 决策记录

| # | 决策 | 选择 | 理由 |
| --- | --- | --- | --- |
| 1 | 调用时机 | **请求内同步分类** | 与采集分析阶段一致；响应直接返回最终 source_type，接口契约不变；无需后台任务与补偿机制 |
| 2 | LLM 失败处理 | **降级 other，作品照常创建** | 与采集阶段降级行为一致，不阻塞用户新增；单项失败不影响其他域名 |
| 3 | 缓存写入口径 | **只写 LLM 分类结果**（classification_source='llm'） | 符合需求表述；官方/规则命中保持现状不写缓存 |
| 4 | 配置开关 | **新增独立开关，默认开启** | 符合项目能力开关习惯（WORK_CITATION_PROJECTION_ENABLED 等），上线可控 |
| 5 | 实现方式 | **方案 A：公共函数复用** | 在 domain_source_types.py 新增公共分类函数，复用采集阶段 LLM 批处理/reconcile/降级逻辑（参数化 run_id 上下文），单一事实来源 |

## 架构与数据流

```
新增/导入请求 → create_works（校验 → 去重 → 现有 resolve 判定[官方/缓存/规则] → 事务内建作品）
   │
   ├─ ① 提交事务（LLM 调用不进长事务，符合工程约束）
   │
   ├─ ② [新开关开启] 收集本批未命中域名 → classify_domains_for_work_creation()
   │      ├─ 内部重新判定 官方→缓存→规则（单次查询，无 N+1），只对真正未命中的域名调 LLM
   │      ├─ 复用采集阶段 _classify_unknown_domains_with_llm（分批/reconcile/降级）
   │      ├─ LLM 成功结果 upsert 到 geo_domain_source_type（classification_source='llm'）
   │      └─ 返回 全量 domain→source_type 映射 + 审计摘要
   │
   ├─ ③ 新事务内更新 TrackedWork.source_type / source_classifier_version
   │
   └─ ④ 序列化返回（items 中 source_type 为最终分类值，响应契约不变）
```

### 公共函数（新增，domain_source_types.py）

```python
classify_domains_for_work_creation(
    db: Session,
    project_id: int,
    domains_with_titles: dict[str, list[str]],   # domain -> 作品标题样本
    *,
    llm_client: _LLMClientProtocol,
    max_batch_domains: int = _DEFAULT_MAX_BATCH_DOMAINS,
    max_batch_chars: int = _DEFAULT_MAX_BATCH_CHARS,
) -> WorkDomainClassificationResult
```

- `WorkDomainClassificationResult`：全量 `by_domain: dict[str, str]`（官方/缓存/规则/LLM/other 的最终判定）、`llm_classified_count`、`llm_call_count`、`model_name`、`degraded_count`、`degraded_domains`、`batch_diagnostics`（复用现有批次诊断结构）。
- 内部把现有 `resolve_source_types_for_domains` 的判定逻辑提炼为共享私有步骤（返回 解析结果 + 未命中集合）；**只读函数对外契约与行为不变**（投影读取链路不受影响）。
- LLM 批次调用复用 `_classify_unknown_domains_with_llm` 与 `_reconcile_llm_items`；`request_id` 前缀与 `failure_context` 构造参数化（作品侧无 run_id，用 project_id 作 biz 上下文）。
- LLM payload 复用 `_DomainSample.llm_payload()` 结构：`site_name=None`（作品无站点名），`sample_titles` 取作品标题（最多 `_MAX_TITLES_PER_DOMAIN` 条）。
- 缓存写入复用 `_upsert_cache`，仅写入 LLM 分类成功的域名，`classification_source='llm'`、`classifier_version=CLASSIFIER_VERSION`、`model_name`、`classified_at`。

### create_works 集成（work_citation_tracking.py）

- 新增可选参数 `llm_client: AgentLLMClient | None = None`，沿用 run_analysis（[analysis.py:615](backend/app/geo_monitoring/services/analysis.py#L615)）的 lazy 构建模式：`llm_client or create_agent_llm_client(build_agent_llm_config(settings), failure_sink=build_llm_failure_sink(settings))`。
- 创建事务提交后、link check / projection 派发前后执行第 ② 步（顺序无硬性要求，分类失败不回滚创建）。
- 第 ③ 步用新事务更新：`by_domain[domain]` 与初始 resolve 结果不同的作品，更新 `source_type` 与 `source_classifier_version`。
- 手工批量（`create_works_batch`）与导入（`create_import_works`）都经 `create_works`，自动覆盖，无需改导入逻辑。
- 开关关闭或本批无未命中域名时，流程与现状完全一致（不调 LLM、不写缓存）。

### "未命中"的精确语义

只有「官方域名、缓存、规则都未命中」的域名才调 LLM；缓存中已有 `other` 条目也算缓存命中，不重复调 LLM（避免重复花钱）。区分依赖判定内部信息，故分类函数内部重做一次判定（每请求多 2 条轻量查询），不给只读的 `resolve_source_types_for_domains` 改签名。

## 配置

- [config.py](backend/app/core/config.py) 新增 `WORK_TRACKING_LLM_SOURCE_CLASSIFY_ENABLED: bool = True`。
- 同步 `.env.example` 与 README / 配置说明。
- 开关仅控制"未命中域名的 LLM 分类"这一新增行为。

## 审计与降级

- `AgentExecution.run_id` 为 NOT NULL 外键（[analysis.py:110](backend/app/geo_monitoring/services/analysis.py#L110)），作品创建阶段无 run —— **不写 AgentExecution**，改为结构化日志记录审计摘要（unique_domain_count、llm_classified_count、llm_call_count、degraded_count、degraded_domains、model_name、batch_diagnostics）。
- LLM 失败（未配置/超时/网络/reconcile 冲突）→ 相关域名保持 `other`，作品照常创建；批次内单项失败不影响其他域名。
- [llm_failure_log.py:29](backend/app/core/llm_failure_log.py#L29) `LLMFailureSource` 枚举新增 `GEO_MONITORING_WORK_SOURCE_CLASSIFY = "geo_monitoring.work_source_classify"`；`LLMCallContext` 用 project_id 作 biz 上下文（run_id 可空，结构无需改动）。

## 测试策略（TDD，Red-Green）

- [tests/conftest.py:52](backend/tests/conftest.py#L52) 环境默认新增 `WORK_TRACKING_LLM_SOURCE_CLASSIFY_ENABLED=false`，保护既有作品创建测试（避免真实网络调用与行为变化）；新功能测试显式开启开关并注入 fake LLM client（复用 test_graph.py 的 FakeLLM 模式）。
- 新测试用例：
  1. 未命中域名经 fake LLM 分类后，响应 source_type 为 LLM 结果；`geo_domain_source_type` 写入 `classification_source='llm'`、classifier_version、model_name
  2. 批量多个未命中域名 → 一次 LLM 调用（断言调用次数与聚合 payload）
  3. 导入（create_import_works）路径同款行为
  4. LLM 失败 → 域名降级 other，作品照常创建
  5. 缓存命中 `other` / 官方域名 / 规则命中 → 均不触发 LLM
  6. 开关关闭 → 行为与现状一致（不调 LLM）
  7. LLM 返回父域名 reconcile（子域名继承分类）回归覆盖

## 文档与契约影响

- 接口契约无变化（items 已含 source_type，同步分类返回最终值），**前端对接文档无需修改**。
- 按监测侧规则新增 `docs/change-notes/` 变更说明：新增配置项、行为变化、测试与验证方式。
- 本设计文档存于 docs/superpowers/specs/。

## 验收标准

1. 新增/批量/导入作品时，未命中官方域名/缓存/规则的域名经 LLM 分类，响应 source_type 为最终值。
2. 批量场景一次 LLM 调用完成全部未命中域名分类（分批阈值内）。
3. LLM 分类成功域名写入 `geo_domain_source_type`（classification_source='llm'）。
4. LLM 失败降级 other，作品照常创建，不影响批次内其他域名。
5. 缓存命中 `other` 不触发 LLM。
6. 开关关闭时行为与现状一致。
7. 采集分析阶段域名分类行为与回归测试不受影响。
