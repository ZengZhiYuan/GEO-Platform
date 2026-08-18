# 作品引用追踪批量新增/导入按域名分类入库设计

日期：2026-08-18
分支：`dev-fix/zzy-fix_work_citation_tracking_logic`

## 背景与目标

批量新增（`POST .../citation-tracking/works/batch`）与文件导入（`POST .../citation-tracking/works/import`）作品时，`TrackedWork.source_type` 在 [work_citation_tracking.py:291](backend/app/geo_monitoring/services/work_citation_tracking.py#L291) 被固定写为 `"other"`；只有链接检查成功（HTTP 200-299）后，[work_link_checker.py:678-702](backend/app/geo_monitoring/services/work_link_checker.py#L678-L702) 才会按 `normalized_domain` 查 `geo_domain_source_type` 缓存表回填 `source_type` 与 `source_classifier_version`。因此批量入库后分类长期为 `other`，列表/详情/汇总的信源类型展示不准确。

目标：创建作品时即按域名分类入库，分类优先级为 **项目/品牌官方域名 → `geo_domain_source_type` 缓存表 → 确定性规则 → `other`**；缓存命中时同步写入 `source_classifier_version`。链接检查路径行为不变。

已与用户确认的决策：

1. **回退策略**：官方域名 → 缓存表 → 规则 → `other`（与 Run 分析阶段 `classify_run_source_types` 的分类顺序一致）。
2. **只读缓存**：创建路径只读 `geo_domain_source_type` 表；规则/官方域名判定结果不写回缓存表，缓存表仍由 Run 分析阶段唯一维护，避免未知域名误判 `other` 污染全局缓存。

## 变更点

### 1. `domain_source_types.py` 新增批量解析函数（分类单一事实来源）

在 `backend/app/geo_monitoring/services/domain_source_types.py` 新增公开函数：

```python
def resolve_source_types_for_domains(
    db: Session,
    project_id: int,
    domains: set[str],
) -> dict[str, tuple[str, str | None]]:
    """批量解析域名分类（官方域名→缓存→规则→other）。

    返回 domain -> (source_type, classifier_version)；classifier_version 仅缓存命中时有值。
    只读，不写缓存表。
    """
```

实现要点：

- **官方域名加载**：把 `_load_official_domains(db, run_id)` 的项目+active 品牌域名加载逻辑提取为按 `project_id` 的内部函数（如 `_load_official_domains_by_project(db, project_id)`），原 `run_id` 版本先解析 `project_id` 再转调，行为不变。官方域名匹配复用 `_matches_known_domain`（后缀匹配，与 `classify_run_source_types` 一致），判定为 `enterprise_official`。
- **缓存查询**：一次 `select(DomainSourceType).where(domain.in_(domains), is_deleted.is_(False))`；**不按 `classifier_version` 过滤**，与 link checker 既有口径一致（未删除缓存行即代表已确定分类，含 manual 维护值）。
- **规则回退**：复用 `classify_domain_by_rule(domain, official_domains)`。
- **兜底**：`other`，`classifier_version=None`。
- 优先级：官方域名 > 缓存 > 规则 > other（与 `classify_run_source_types` 中官方域名优先于缓存的顺序一致）。

### 2. `create_works` 使用解析结果入库

`backend/app/geo_monitoring/services/work_citation_tracking.py` 的 `create_works`：

- prepared 校验（URL 有效、批次/项目去重）完成后、循环创建前，收集全部 `hostname.lower()` 集合，调用 `resolve_source_types_for_domains(db, project_id, domains)`（一次查询，无 N+1）。
- 创建 `TrackedWork` 时：
  - `source_type=resolved_source_type`（未命中保持 `other`，不改变既有默认值语义）
  - `source_classifier_version=resolved_version`（仅缓存命中时有值，规则/官方判定为 `None`）
- `create_works_batch`、`create_import_works` 均经 `create_works` 创建，自动覆盖，无需改动。

### 3. 明确不做的范围

- 不写回 `geo_domain_source_type` 缓存表。
- 无表结构变化，无 migration。
- 不新增请求/响应字段；`TrackedWorkCreatedItem` 已含 `source_type` / `source_type_label`，自动随入库值返回。
- 不改动 link checker 路径（其 200 成功后按缓存表回填仍有效，与创建时分类同口径，不冲突）。
- 不动前端、不修改监测侧总文档（由集成阶段同步）。

## 测试（Red-Green TDD）

在 `backend/tests/geo_monitoring/test_work_citation_tracking_api.py`（或新增专项文件）新增用例：

1. 缓存命中：`geo_domain_source_type` 存在该域名记录 → 创建的 `TrackedWork.source_type` 等于缓存值、`source_classifier_version` 等于缓存版本；创建响应 `source_type` / `source_type_label` 同步返回。
2. 项目官方域名：`MonitorProject.official_domain` 命中（含子域名后缀匹配）→ `enterprise_official`，优先于缓存表其他值。
3. 品牌官方域名：active `Brand.official_domain` 命中 → `enterprise_official`。
4. 规则命中：如 `bilibili.com` → `content_social`。
5. 全部未命中 → `other`。
6. 软删除缓存行不采纳。
7. 批量混合域名：不同域名分别命中缓存/规则/未命中，分类正确；断言查询次数（单次缓存查询，无 N+1）。
8. import 路径：文件导入的作品同样按上述规则分类入库。

回归：`test_work_citation_tracking_api.py`、`test_work_citation_projection_api.py`、`test_work_link_checker.py`、`test_domain_source_type_classifier.py`。

## 文档

- 新增 `docs/change-notes/work-citation-source-type-on-create.md`：记录批量新增/导入作品按域名分类入库的行为变化、接口契约影响（`source_type` 自创建即真实分类，不再固定 `other`）、测试与文档影响。
- `docs/geo-monitor/作品引用追踪前端对接接口文档.md` 与监测侧总文档由集成阶段统一同步。

## 验证

- `backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_work_citation_tracking_api.py backend\tests\geo_monitoring\test_work_link_checker.py backend\tests\geo_monitoring\test_domain_source_type_classifier.py`
- 全量回归 `backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring`
