# 模力指数 ProviderBatch 完整矩形拆批修复

## 背景

调用 `POST /api/geo-monitoring/projects:setup` 且 `run_after_create=true` 时，若创建出的 QueryTask 数量超过 `MOLIZHISHU_PROVIDER_BATCH_MAX_SUBTASKS`（默认 100），后台模力指数批量提交会报：

```
invalid_request: subTaskList size mismatch: expected 100, got 102
invalid_request: subTaskList size mismatch: expected 20, got 24
```

### 根因

`plan_provider_batch_chunks()` 旧实现按**平铺 QueryTask 数量**每 `max_subtasks` 条切批。但提交模力指数 `/task/batch/shared` 时，`build_submit_indexes()` 会把 batch 压缩成 `prompts` 列表与 `platforms` 列表，模力指数按 `prompts × platforms` 笛卡尔积生成 `subTaskList`。

以 20 prompt × 6 platform = 120 条为例，旧实现拆成 `[100, 20]`：

- batch 1（100 条）：包含 16 个完整 prompt（96 条）+ 第 17 个 prompt 的前 4 个平台 → `build_submit_indexes` 得到 17 prompt × 6 platform = 102 笛卡尔，本地却只有 100 条 → provider 返回 102 个 subTask，触发 `expected 100, got 102`。
- batch 2（20 条）：4 prompt × 6 platform = 24 笛卡尔，本地 20 条 → `expected 20, got 24`。

即：**只要某个 batch 不是完整的 prompt × platform 矩形，本地 items 数量与 provider 展开的 subTaskList 数量必然不一致**。

## 行为变化

`plan_provider_batch_chunks()` 改为**完整矩形拆批**：以 prompt 为行、platform 为列构造完整矩阵，先按行切（每个行块容纳尽可能多的 prompt），平台维度本身超过上限时再按平台列切。保证每个提交批满足：

```
len(prompts) * len(platforms) == len(items) <= MOLIZHISHU_PROVIDER_BATCH_MAX_SUBTASKS
```

prompt 与 platform 的相对顺序遵循 items 首次出现顺序（稳定）。

### 拆批示例

20 prompt × 6 platform，`max=100`（`floor(100/6)=16` prompt/批）：

| 批次 | prompt × platform | items |
| --- | --- | --- |
| batch 1 | 16 × 6 | 96 |
| batch 2 | 4 × 6 | 24 |

不再拆成 `100 + 20`。

其他示例：

- 17 prompt × 6 platform，`max=100` → `[96, 6]`
- 100 prompt × 1 platform，`max=100` → `[100]`
- 平台维度本身超上限（如 2 prompt × 6 platform，`max=4`）→ 按平台列继续拆分，每批仍为完整矩形且 ≤ `max`。

## 提交前防御

新增 `ensure_provider_batch_rectangular(items)`，在 `execute_provider_batch()` 调用 `submit_molizhishu_shared_batch()` 之前校验 `len(prompts) * len(platforms) == len(items)`。不满足时抛出 `ValueError`（错误信息包含 `items` / `prompts` / `platforms` / `cartesian` 数量，提示 `provider batch is not rectangular`），由既有 `execute_provider_batch` 的失败处理收敛为 batch `failed`，避免向真实 provider 提交错误 payload。不吞掉 mismatch。

`map_subtasks_to_items()` 的 `len(subTask_list) == len(items)` 校验保留不变。

## 接口影响

- API 接口本身不变：`POST /api/geo-monitoring/projects:setup`、`POST /api/geo-monitoring/runs` 等请求与响应字段、错误码均无变化。
- 配置项 `MOLIZHISHU_PROVIDER_BATCH_MAX_SUBTASKS` 含义不变（每批 subTask 上限），但现在按完整 prompt×platform 矩形约束拆批，而非平铺数量。
- 仅影响 `collection_source=molizhishu` 且启用 `MOLIZHISHU_PROVIDER_BATCH_ENABLED` 的批量提交链路；单任务采集与其他 `collection_source` 不受影响。

## 文档同步建议

- `docs/API接口文档.md` 与 `docs/原型功能_API映射整合精简版.md`（总文档）：无字段/接口变化，集成阶段无需更新；本片段仅为行为修复说明。
- `docs/采集任务生命周期说明.md`：可在集成阶段补一句“批量拆批按完整 prompt×platform 矩形约束”，功能分支不强制修改。
- `docs/API测试文档.md` / `.env.example` / README / 部署文档：无影响。

## 测试覆盖

`backend/tests/geo_monitoring/test_molizhishu_provider_batch.py` 新增：

- `test_plan_20_prompts_6_platforms_splits_into_rectangular_batches`：20×6 → `[96, 24]`，每批矩形。
- `test_plan_17_prompts_6_platforms_splits_into_rectangular_batches`：17×6 → `[96, 6]`。
- `test_plan_100_prompts_1_platform_keeps_single_batch`：100×1 → `[100]`。
- `test_plan_every_chunk_is_complete_cartesian_and_within_limit`：参数化多组规模，校验每批 `len(prompts)*len(platforms)==len(chunk)` 且 ≤ `max`，所有 `query_task_id` 无丢失/重复。
- `test_plan_keeps_distinct_prompt_ids_when_prompt_text_duplicates`：`prompt_text` 重复但 `prompt_id` 不同时不被合并。
- `test_plan_splits_by_platform_columns_when_platform_count_exceeds_max`：平台维度超上限时按列拆分。
- `test_plan_preserves_prompt_then_platform_order`：prompt、platform 顺序稳定。
- `test_ensure_provider_batch_rectangular_rejects_incomplete_matrix` / `..._accepts_complete_matrix`：提交前防御对非矩形抛错、对完整矩阵放行。
- `test_map_subtasks_no_mismatch_for_split_rectangular_batches`：回归旧实现 `[10,2]` 非矩形 mismatch，新实现 `[9,3]` 在 provider 返回 `len(items)=cartesian` 个 subTask 时不再 mismatch。

既有 `test_plan_50_prompts_5_platforms_splits_into_three_batches`、`test_create_run_builds_three_provider_batches`（50×5，`max=100` → `[100,100,50]`）继续通过。
