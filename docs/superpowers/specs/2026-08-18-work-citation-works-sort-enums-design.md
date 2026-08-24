# 作品引用追踪作品列表排序枚举扩展设计

日期：2026-08-18
分支：`dev-fix/zzy-fix_work_citation_tracking_logic`

## 背景与目标

`GET /api/geo-monitoring/projects/{project_id}/citation-tracking/works` 的 `sort_by` 目前只支持 `created_at`、`first_cited_at` 两个枚举。需要补充：

| 枚举值 | 含义 | 对应 `citation_summary` 字段 |
| --- | --- | --- |
| `last_cited_at` | 最近引用时间（查询范围内） | `last_cited_at` |
| `citation_count` | 引用次数（查询范围内） | `citation_count` |

统计口径已与用户确认：**与列表展示一致**，即限定在 `start_at` / `end_at` 时间范围与 `platform_codes` 筛选内统计，而非作品全量历史累计。

事件粒度：`WorkCitationEvent` 按 `(work_id, observation_id)` 唯一，因此「引用次数」= 范围内引用该作品的回答（observation）数；legacy 路径 `_eligible_event_select` 的 `.distinct()` 语义与之等价，两条路径口径一致。

## 变更点

### 1. 接口层（API）

`backend/app/geo_monitoring/api/work_citation_tracking.py` 的 `list_tracked_works`：

- `sort_by` 校验 pattern 由 `^(created_at|first_cited_at)$` 扩为 `^(created_at|first_cited_at|last_cited_at|citation_count)$`。

### 2. 服务层（`list_works`）

`backend/app/geo_monitoring/services/work_citation_tracking.py`：

把现有 `first_cited_at` 分支重构为通用「事件聚合」分支（方案 B），消除按枚举复制分支：

- **投影读路径**（`_projection_read_enabled()`）：`WorkCitationEvent` 按 `work_id` 聚合
  - `first_cited_at = min(business_at)`
  - `last_cited_at = max(business_at)`
  - `citation_count = count(id)`
- **legacy 路径**：`_eligible_event_select` CTE 按 `work_id` 聚合
  - `first_cited_at = min(collected_at)`
  - `last_cited_at = max(collected_at)`
  - `citation_count = count(work_id)`（`.distinct()` 后即去重后回答数）

排序语义：

| `sort_by` | 排序列 | 空值处理 | tiebreaker |
| --- | --- | --- | --- |
| `first_cited_at` | 聚合 `min` 列 | `nullslast()`（未引用作品排最后） | `TrackedWork.id` |
| `last_cited_at` | 聚合 `max` 列 | `nullslast()`（未引用作品排最后） | `TrackedWork.id` |
| `citation_count` | `coalesce(count, 0)` | asc 时 0 在前，desc 时 0 在后（无 NULL） | `TrackedWork.id` |

- `created_at` 默认分支保持不变。
- `first_cited_at` 的现有行为完全不变（`nullslast` + tiebreaker），由现有测试保护。
- 聚合子查询沿用现有作用域条件（period、`platform_codes`），不加新索引（与现有 `first_cited_at` 排序同构，成本一致）。

### 3. 测试（Red-Green TDD）

**legacy 路径**（默认 `read_enabled=False`）在 `backend/tests/geo_monitoring/test_work_citation_tracking_api.py`：

1. `sort_by=last_cited_at` desc / asc：最近引用时间排序正确；未引用作品 `last_cited_at=null` 始终排最后。
2. `sort_by=citation_count` desc / asc：按引用次数排序；0 次/未引用作品在 desc 时排最后、asc 时排最前。
3. 无效 `sort_by` 仍返回 422。

**投影路径**（`read_enabled=True`）在 `backend/tests/geo_monitoring/test_work_citation_projection_api.py`：

4. 对应 `last_cited_at`、`citation_count` 排序行为与 legacy 路径一致。

测试需要构造不同引用时间与不同引用次数的作品；优先复用/扩展现有 `_seed_citation_facts` 帮助函数。

### 4. 文档

- `docs/geo-monitor/作品引用追踪前端对接接口文档.md`：
  - §6.2 参数表（约 398 行）：`sort_by` 枚举补充 `last_cited_at`、`citation_count` 及说明。
  - §6.2 前端请求规则（约 409 行）：补充未引用作品在时间类排序下始终排最后的既有规则描述覆盖新枚举。
  - §9 `CitationTrackingFilters` TS 类型（约 1108 行）：`sortBy` 联合类型同步。
- 新增 `docs/change-notes/work-citation-works-sort-enums.md`：记录契约变化、测试与文档影响。

前端无需代码改动（纯增量枚举）。

## 验证

- 运行 `backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring` 相关用例（`test_work_citation_tracking_api.py`、`test_work_citation_projection_api.py`）。
- 按 `AGENTS.md` 最小验证命令确认无回归。
- 文档检查：文件存在、内部引用有效、`git diff --check`。

## 不在范围内

- 不改数据库结构与模型（无 migration）。
- 不改导出（export）、趋势（trend）等其他接口。
- 不修改前端代码。
- 不做全量历史累计口径。
