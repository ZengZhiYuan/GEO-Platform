# 素材删除联动 kb_rebuild · 规格说明书

## 1. 背景与目标

品牌知识库删除受理已创建 `trigger_type=material_deleted` → `task_type=kb_rebuild` 的真实任务，但任务停留在 `pending`，素材停留在 `deleting`，知识不会因删除而重构。

本规格将删除联动升级为与 `POST /ai-summaries` 一致的**同步执行**：

1. `DELETE .../materials/{id}` 在 OSS 删除受理并写入 `deleting` 后，同请求内认领任务并执行整套 AI 知识重构。
2. 成功：任务 `success`，素材 `deleted`（含软删除标记）。
3. 失败：任务 `failed`，素材 `deletion_failed`（可再次 DELETE 重试，不重复调 OSS）。

## 2. 范围

### 2.1 包含

- 删除受理后同步认领 `kb_rebuild`（`material_deleted`）并执行到终态。
- 复用 AI 归纳的 LLM 组装、全量覆盖写版本、认领世代与超时回收语义。
- 剩余 ready 素材为空时：跳过 LLM，将全部模板知识项清空为 `empty`。
- 文档与 API 边界同步（执行器已接入删除联动知识重构与向量清理，见 [`../2026-08-06-向量服务接入/SPEC.md`](../2026-08-06-向量服务接入/SPEC.md) §3.7）。

### 2.2 不包含

- 异步 worker / 调度领取。
- 任务自动重试「最多 3 次」（与本版全局暂缓一致，见 `FEATURE_CHANGES`「任务阶段自动重试本版暂缓」）。
- 局部知识重算（需求第二期）。

> 向量清理（有 `vector_raw_id` 时 Client `delete`；失败 → `deletion_failed` 且不进 kb_rebuild）已纳入本主题删除链路（§2.1 / §3.1），协议细节见 [`../2026-08-06-向量服务接入/SPEC.md`](../2026-08-06-向量服务接入/SPEC.md) §3.7。

## 3. 总体设计

### 3.1 链路

```text
DELETE /materials/{id}
  → [ready] OSS delete → 素材 deleting
  → [事务外] 若 vector_raw_id：KnowledgeBaseClient.delete；失败 → deletion_failed（不进 kb_rebuild）
  → 按剩余 ready 建/复用任务
  → 短事务认领 rebuilding（创建时可直接落 rebuilding）→ 提交
  → 有剩余素材：[事务外] 组装模板 md + 剩余素材全文 → LLM → 全量覆盖写 ai 版本
  → 无剩余素材：[事务外跳过 LLM] 短事务全量清空知识项
  → 成功：任务 success + 素材 deleted（status + is_deleted/deleted_at）
  → 失败：任务 failed + 素材 deletion_failed（不改已成功写入的知识；LLM/解析失败时不改知识）
```

事务边界对齐执行器 SPEC §3.2：不得在持有行锁的长事务内调用 LLM。

### 3.2 认领与并发

与 AI 归纳共用超时配置 `GEO_GENERATE_AI_SUMMARY_STALE_SECONDS`（默认 300）：

| 命中 | 行为 |
| --- | --- |
| 终态 `success` 且 `trigger_id` 等于当前素材 | 同素材幂等：若素材仍非 `deleted`，收敛为 `deleted` 后返回；不重复执行 |
| 终态 `success` 但 `trigger_id` 不同 | **不得短路**：`input_hash` 只描述剩余 ready 集合，会跨世代重复（含 empty-hash）；须**新建**任务并执行 |
| 终态 `failed` | 对 `deletion_failed` 重试：按新/同 input_hash 规则重建或回收后再次执行（见下） |
| 非终态未超时 | `40943`，不双跑 |
| 非终态已超时 | 回收认领，刷新 `updated_at`，同步执行到终态 |
| 未命中 | 创建并置 `rebuilding`，同步执行 |

同五维多行时按任务 `id` 降序取最新一条再套上表规则。

`deletion_failed` 再次 DELETE：不调 OSS；将素材置 `deleting`；按剩余 ready（排除本素材）计算 `input_hash`；若同五维存在非终态则走上表认领；若仅有同 hash 的 `failed` 终态则**新建**任务再执行（与 AI 归纳「同 hash failed 直返」不同——删除失败必须可重试至成功）。

### 3.3 空剩余素材

删除品牌下最后一份 `ready` 素材时，`source_material_ids=[]`，`input_hash` 仍按既有 `material_input_hash([])` 规则计算。不调用 LLM；短事务内将全部模板知识项置 `empty`（`current_revision_id=null`，`update_mode=auto`），历史版本保留。

### 3.4 与 AI 归纳差异

| 项 | `ai_summarize` | `material_deleted` |
| --- | --- | --- |
| 入口 | `POST /ai-summaries` | `DELETE /materials/{id}` |
| 素材集合 | 请求勾选 | 同品牌其余 ready（排除待删） |
| 空集合 | 不允许（校验） | 允许，清空知识 |
| 成功后副作用 | 仅任务终态 | 任务终态 + 素材 `deleted` |
| 失败后素材 | 无 | `deletion_failed` |
| 同 hash `failed` 再调 | 直返原任务 | 允许新建任务再执行 |

知识全量覆盖写库路径必须复用同一实现，禁止平行第二套覆盖逻辑。

## 4. 接口契约

`DELETE /projects/{project_id}/brand-kb/materials/{material_id}`

响应 `data`（`MaterialDeletionAccepted`）：

| 场景 | `status` | `task_id` | `accepted` |
| --- | --- | --- | --- |
| 同步执行成功 | `deleted` | 任务 id | `true` |
| 同步执行失败 | `deletion_failed` | 任务 id | `true` |
| 已是 `deleted` | `deleted` | `null` | `false` |
| 执行中冲突 | — | — | HTTP `409` / `40943` |

OSS 删除失败仍为 `50221`，素材保持 `ready`，不建任务。

## 5. 验收

- 删除有剩余素材：OSS 调一次、任务 `success`、素材 `deleted`/`is_deleted`、知识被 LLM 全量覆盖。
- 删除最后一份素材：LLM 未调用、知识项全 `empty`、素材 `deleted`。
- LLM 失败：任务 `failed`、素材 `deletion_failed`、知识未改；再次 DELETE 不调 OSS 且可成功。
- 未超时 `rebuilding` 并发：`40943`。
- 向量 delete 失败：任务不建或按失败收敛，素材 `deletion_failed`，不伪造向量已删。
- 有 `vector_raw_id` 且向量 delete 成功：继续 kb_rebuild；无 ID：跳过远端 delete 直接 kb_rebuild。
