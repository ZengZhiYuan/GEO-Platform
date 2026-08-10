# 骨架 URL 分类复用 SPEC

> 日期：2026-08-10
> 状态：已实施
> 实施计划：[PLAN.md](./PLAN.md)
> 前置主题：[信源文章骨架分析 SPEC](../2026-08-09-信源文章骨架分析/SPEC.md)
> 关联代码：
>
> - `backend/app/geo_generate/services/skeleton_pipeline.py`（Stage B 编排）
> - `backend/app/geo_generate/services/skeleton_classification.py`（LLM 分类，本主题不改语义）
> - `backend/app/geo_generate/repositories/skeleton.py`
> - 表 `geo_skeleton_url_classification`

## 1. 文档目标

骨架分析 Stage B 在调用 LLM 分类之前，对**同 project 下已成功分类过**的 URL 复用历史 `article_type_code`，跳过本次 LLM，降低月度重跑成本与抖动。

本主题只改 Stage B 编排与只读查询；不改变 12 类清单、分类 Prompt 内容、Stage A/C/D 语义，也不改变「当前 run 每 URL 仍写一行明细」的落库模型。

## 2. 已确认决策

| # | 决策 |
| --- | --- |
| D1 | 复用范围仅限同 `project_id`；不跨 project |
| D2 | 仅复用 `article_type_code IS NOT NULL` 的历史成功分类；历史失败（NULL）不复用，本次仍调 LLM |
| D3 | 必须 `classification_prompt_version` 等于当前 `CLASSIFICATION_PROMPT_VERSION`，否则重新分类 |
| D4 | 同一 `url_hash` 多条可复用历史时，取 `run_id` 最大的一条 |
| D5 | 采用 Pipeline 预取 + 过滤：短会话只读预取 → 事务外仅对未命中 URL 调 `classify_source_urls` → 合并后走既有落库 |
| D6 | 查询目标表为既有 `geo_skeleton_url_classification`；不新建缓存表 |
| D7 | 当前 run 仍为每个 URL 写入一行分类明细（含复用命中）；Stage C / 抓取台账按 run 隔离不变 |
| D8 | 复用行的 `article_type_code` / `model_name` 取自命中历史行；`classification_prompt_version` 写当前常量；`fetch_*` 仍为本 run 初始态（`not_attempted`） |
| D9 | 预取是**短生命周期只读 session**，读完即关；禁止在 LLM 调用期间持有 DB 会话。不要求额外事务语义（非原子写、不加锁） |
| D10 | 终态计数：`url_classified` / `url_classification_failed` 仍按当前 run 合并结果统计；复用成功计入 `url_classified`。日志可单独打印复用命中数，不新增 run 计数器列 |
| D11 | 防御性排除当前 `run_id`（Stage B 落库前通常尚无本 run 行） |
| D12 | 为预取增加索引 `(project_id, url_hash)`；过滤 `prompt_version` / `article_type_code` 在查询条件中完成 |

## 3. 交付边界

### 3.1 纳入

| 项 | 说明 |
| --- | --- |
| 仓储预取 | 按 `project_id` + `url_hash` 集合批量查询可复用成功分类 |
| Pipeline 编排 | Stage B 预取 → 过滤 → LLM → 合并 → 既有 `_build_classification_plan` / 落库 |
| 索引 migration | `geo_skeleton_url_classification(project_id, url_hash)` |
| 测试 | 仓储去重/过滤；pipeline 命中跳过 LLM、未命中仍分类、版本不一致不复用 |
| 文档 | 本目录 SPEC/PLAN；回改骨架分析 SPEC 决策指针；实施完成后更新 `FEATURE_CHANGES.md` |

### 3.2 明确不做

- 不新建缓存表或跨 project 全局分类库
- 不改变 `classify_source_urls` 的 LLM Prompt / 校验 / 重试语义
- 不复用历史失败（NULL）
- 不因复用跳过 Stage C（骨架 Agent 仍按当前 run 组合执行）
- 不新增触发 API / scheduler
- 不改前端
- 不改监测侧总文档

## 4. 数据流

```text
Stage A → sources
  → 计算全部 url_hash
  → 短会话只读：
        SELECT 可复用行 FROM geo_skeleton_url_classification
        WHERE project_id = :project_id
          AND url_hash IN (:hashes)
          AND article_type_code IS NOT NULL
          AND classification_prompt_version = :current_version
          AND run_id != :current_run_id
        → 按 url_hash 保留 run_id 最大的一条
  → 关闭 session
  → 事务外按信源：
        命中 URL → 直接填 code（及历史 model_name）
        未命中 URL → 组成子集 SourceGroup → classify_source_urls
        信源全部命中 → 不调用 LLM
  → 合并 code_by_source（及 per-URL model_name）
  → _build_classification_plan / bulk_insert（当前 run 全量行）
  → Stage C 不变
```

## 5. 查询与合并契约

### 5.1 预取 API（仓储）

```text
lookup_latest_successful_classifications(
    db,
    *,
    project_id: int,
    url_hashes: list[str] | set[str],
    prompt_version: int,
    exclude_run_id: int | None = None,
) -> dict[str, ClassificationReuseHit]
```

`ClassificationReuseHit` 至少包含：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `article_type_code` | `str` | 非空 |
| `model_name` | `str \| None` | 历史分类实际模型 |
| `source_run_id` | `int` | 命中历史行的 `run_id`（审计/日志用，可不落当前行新列） |

规则：

- `url_hashes` 为空 → 返回 `{}`，不查库
- 同一 `url_hash` 多行 → 仅保留 `run_id` 最大者
- 不返回软删行（`is_deleted=false`）
- 不返回 `article_type_code IS NULL`
- 不返回 `classification_prompt_version != prompt_version`

### 5.2 Pipeline 合并

对每个 `SourceGroup`：

1. 按 `sha256(normalized_url)` 查预取 map
2. 命中：`codes[url] = hit.article_type_code`，记录 `model_name_by_url[url] = hit.model_name`
3. 未命中：加入待分类列表
4. 待分类非空：对子集调用 `classify_source_urls`；新结果 `model_name` 用本次 `GEO_GENERATE_LLM_MODEL`
5. 合并为完整 `dict[url, code|None]`，交给 `_build_classification_plan`（需支持 per-URL `model_name`，复用行写历史模型，新分类写本次模型）

### 5.3 计数与日志

- `url_total` / `url_classified` / `url_classification_failed`：按合并后结果计算（与现网一致）
- INFO 日志建议包含：`reuse_hit`（预取命中数）、`classify_requested`（送入 LLM 的 URL 数）；不记录 URL 正文、quoted_text、凭证

### 5.4 边界

| 场景 | 行为 |
| --- | --- |
| 全部 URL 命中复用 | Stage B 零次 LLM；仍落库并进入 Stage C |
| 部分命中 | 仅未命中进 LLM 批次 |
| 历史仅有 NULL | 不复用，正常 LLM |
| prompt version 升级 | 旧版本不命中，全量重分类 |
| 他 project 同 URL | 不命中 |
| 预取后、落库前并发另一 run 写入 | 可接受；本 run 已决定的 code 不回查 |

## 6. 模块落点

| 层 | 文件 | 职责 |
| --- | --- | --- |
| Repository | `repositories/skeleton.py` | `lookup_latest_successful_classifications` |
| Pipeline | `services/skeleton_pipeline.py` | Stage B 预取/过滤/合并；`_build_classification_plan` per-URL `model_name` |
| Classification | `services/skeleton_classification.py` | **不改**（仍对传入 URL 全部分类） |
| Model / Migration | `models.py` + Alembic | 索引 `ix_geo_skeleton_url_classification_project_url_hash` |
| Tests | `tests/geo_generate/skeleton/` | 仓储 + pipeline 复用行为 |
| Docs | 本目录、骨架分析 SPEC 指针、`FEATURE_CHANGES.md`（实施后） | 规格与变更 |

## 7. 安全与隔离

- 预取必须带 `project_id`；禁止无 project 过滤的全局 `url_hash` 查询
- 只读预取，不修改历史 run 行
- 日志不输出 Prompt、API Key、页面正文

## 8. 验收标准

- 同 project、同 prompt version、历史成功分类的 URL：第二次 Stage B 不对其调用 LLM，当前 run 行 `article_type_code` 与历史一致，`model_name` 为历史模型
- 历史失败 / 版本不一致 / 跨 project：仍调用 LLM
- 多条历史成功：复用 `run_id` 最大者
- 全部复用命中时 pipeline 可继续 Stage C，不因「零 LLM 调用」失败
- 自动化测试覆盖上述分支；不连真实 LLM
- 新索引 migration 可 upgrade；SQLite 测试可用

## 9. 文档回改

| 文档 | 变更 |
| --- | --- |
| `2026-08-09-信源文章骨架分析/SPEC.md` | 增加 D19 指向本主题；Stage B 数据流补一句「先复用再 LLM」 |
| `docs/geo-generate/FEATURE_CHANGES.md` | **实施完成时**追加变更条目 |

## 10. 非目标与后续

- 不在本主题做「分类结果人工纠偏后强制失效」机制（可依赖升高 `CLASSIFICATION_PROMPT_VERSION`）
- 不在本主题做 Stage C 骨架复用
- 若后续需要跨 project 共享分类，须另立主题并重新评估租户边界
