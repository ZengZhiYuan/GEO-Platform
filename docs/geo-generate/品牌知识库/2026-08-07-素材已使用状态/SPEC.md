# 素材「已使用」状态 SPEC

## 1. 背景与目标

当前 `MaterialStatus` 只覆盖解析与删除生命周期（`pending / parsing / ready / parse_failed / deleting / deleted / deletion_failed`）。素材被「AI 归纳」勾选并成功后仍停留在 `ready`，页面恒显示「待使用」，无法在素材列表上直接区分「当前品牌知识由哪几篇素材归纳而来」。

本次在素材全生命周期状态中新增 `used`，表示**属于当前生效品牌知识的素材集合**（即最近一次成功 AI 归纳的勾选集）。向量化不纳入本状态机（业务固化旁路流程）。

关联事实源：

- 当前实现：`backend/app/geo_generate/services/knowledge.py`（`execute_ai_summary`）、`backend/app/geo_generate/services/materials.py`、`backend/app/geo_generate/schemas/common.py`、`backend/app/geo_generate/models.py`、`backend/app/geo_generate/repositories/materials.py`
- 现有规格：`../目标品牌素材与知识库管理/目标品牌素材与知识库管理需求规格说明书_V1.0.md`、`../2026-08-05-品牌知识库API设计/SPEC.md`
- 数据库：`../目标品牌素材与知识库管理/目标品牌素材与知识库管理数据库设计说明书_V1.0.md`

## 2. 术语与语义

- **`used`（已使用）**：素材属于**当前生效的品牌知识**。以「最近一次成功的 `ai_summarize` 归纳的勾选集」为准，是可随每次成功归纳而增减的集合，而非「历史曾用过」的只增标记。
- **`ready`（待使用）**：已解析成功、可被勾选，但不属于当前生效知识集合。
- 页面文案映射：`ready → 待使用`，`used → 已使用`。二者都不是独立于 `status` 的字段。

`used` 只是把「当前生效知识的素材集合」在素材行上**物化**，便于列表展示与筛选。归纳任务的 `geo_brand_kb_task.source_material_ids` 仍是「本次归纳用了哪几篇」的权威快照与溯源来源，本次不改变其含义。

## 3. 状态机

### 3.1 枚举

```
pending | parsing | ready | used | parse_failed | deleting | deleted | deletion_failed
```

### 3.2 新增/变更的迁移

- `ready → used`：本次成功 `ai_summarize` 的勾选集内素材。
- `used → ready`：成功 `ai_summarize` 后，同品牌内**上一轮为 `used` 但本次未勾选**的素材。
- `used → deleting → deleted / deletion_failed`：删除受理，与 `ready` 完全一致的删除路径。
- `used` **不可**再次触发解析（`POST .../parse`）。

未变更的既有迁移保持不变（`pending → parsing → ready/parse_failed`、`ready → deleting → ...` 等）。

### 3.3 状态机全貌

```
pending -> parsing -> ready -> used
                   -> parse_failed
used  -> ready            (下一轮成功归纳未勾选该素材)
ready -> deleting -> deleted / deletion_failed
used  -> deleting -> deleted / deletion_failed
```

## 4. 行为规则

### 4.1 AI 归纳勾选（入参校验）

- 可勾选素材集合从「仅 `ready`」放宽为 **`ready` ∪ `used`**。
- 其余校验不变：归属校验（`project_id + brand_id`）、ID 不重复、素材存在。
- 校验失败错误码保持 `40941`；错误文案由「只有待使用素材可以执行 AI 归纳」调整为「只有待使用或已使用素材可以执行 AI 归纳」。
- 「未勾选任何素材不可提交」的既有约束不变。

### 4.2 归纳成功后的状态重算（核心）

仅当一次 `ai_summarize` **解析并发布成功（任务终态 `success`）** 后，对该品牌执行一次幂等重算：

1. 本次勾选集合内素材（`task.source_material_ids` 对应、当前仍有效的行）→ `used`。
2. 同品牌内其余当前为 `used`、且不在本次勾选集合中的素材 → `ready`。
3. 不触碰 `deleting / deleted / deletion_failed / parsing / parse_failed / pending` 的素材。

约束：

- **只有参与本次重算判定的素材（本次勾选集 + 品牌内既有 `used`）会发生状态变更**，其它素材不动。
- 归纳**失败**（LLM/解析/落库失败，任务落 `failed`）时，**不做任何素材状态变更**。
- 幂等：以「本次勾选集」为目标集反复执行结果一致；素材内容相同的重复提交（命中 `input_hash` 去重、直接返回既有 `success` 任务）也必须使素材状态收敛到该勾选集对应的 `used/ready`。

### 4.3 去重（`input_hash`）与状态一致性

现有 `execute_ai_summary` 按 `input_hash` 去重：命中既有任务时不重复执行知识重构。为避免「同一勾选集命中历史 `success` 任务而漏掉状态重算」：

- 命中**终态 `success`** 任务：不重跑知识重构，但仍按本次勾选集执行 4.2 的幂等重算后返回。
- 命中**非终态**任务（执行中、未超时）：维持现状抛 `40943`，不做状态变更。
- 命中非终态但超时回收：按正常执行路径处理，成功后执行 4.2。

### 4.4 删除

- `used` 素材允许删除，删除受理路径与 `ready` 完全一致：先 OSS 删除受理成功 → `deleting` → 清远端向量 → `deleted`（失败 `deletion_failed`）。
- **明确不做（范围外）**：删除联动的剩余素材知识重构当前已在 `materials.py` 注释停用，本次**不改动**该逻辑，也不改动 `list_ready_materials_excluding` 的语义。待该逻辑恢复时，需在其自身规格中单独处理「删除的是 `used` 素材如何影响 used 集合」。

### 4.5 解析

- `used` 不可进入 `POST .../parse`。现有 `_assert_can_enter_parse` 只放行 `pending / parse_failed / parsing`，`used` 自然落入 `40941`，无需改动，仅在本 SPEC 明确该约束。

### 4.6 向量化

- 不受影响。素材向量化任务只在解析成功（`ready`）时创建，`used` 不会重新触发解析，因此不进入向量化；`vectorize` 的 `status != "ready"` 守卫无需放宽。

## 5. 数据与接口影响

### 5.1 数据库

- `geo_brand_material.status` 的 CHECK 约束 `ck_geo_brand_material_status` 增加 `'used'`。
- 需新增 Alembic migration（`geo_generate_0003`）在 PostgreSQL 上 drop 并重建该命名 CHECK 约束（`downgrade` 时若存在 `used` 行需先阻止或说明，见 PLAN）。
- 索引 `ix_geo_brand_material_scope_status(project_id, brand_id, status)` 已可服务「按品牌查 used 素材」，无需新增索引。

### 5.2 接口

- `MaterialStatus` 枚举新增 `used`，随之：
  - 素材列表 `status` 筛选参数天然支持 `used`。
  - 素材列表/详情出参 `status` 可返回 `used`。
- 无新增/删除接口，无路径与响应结构变化。
- 错误码不变（`40941` / `40943` 复用）。

### 5.3 前端（非本次后端交付，仅登记契约）

- 素材列表新增「已使用」状态展示（映射 `used`）。
- 「AI 归纳」勾选允许选择 `used` 素材。
- 本仓库后端任务不改 `frontend/`。

## 6. 边界与并发

- 重算读取需锁定相关素材行（`SELECT ... FOR UPDATE`），并按 `id` 升序加锁避免死锁。
- 重算原子性：优先与知识发布放在同一提交内；对「命中既有 success」的去重路径为独立的幂等短事务。重算失败按用户「完全暴露」原则抛出错误（不静默降级），恢复方式为使用相同勾选集重新提交（命中 success → 再次幂等重算收敛）。
- 多品牌隔离：重算严格限定在当前 `project_id + brand_id` 内，`used` 集合是「每个目标品牌各自」的当前知识素材集合。

## 7. 明确不做

- 不改动删除联动知识重构（当前注释停用）逻辑与 `list_ready_materials_excluding`。
- 不引入「叶子知识项 ← 精确素材」的细粒度归因（仍是整套重构的素材集合语义）。
- 不改动向量化状态机与守卫。
- 不新增素材使用次数、历史使用时间等额外元数据字段（`used` 已表达「当前生效」语义；如需历史审计走任务表 `source_material_ids`）。

## 8. 验收标准

- 素材成功 `ai_summarize` 后，勾选集为 `used`，同品牌原 `used` 中未勾选者回 `ready`，其余素材不变。
- 归纳失败素材状态不变。
- `used` 与 `ready` 均可被再次勾选归纳；结果按新勾选集重算。
- `used` 可删除，走既有删除受理路径。
- `used` 不能触发解析（`40941`）。
- 相同勾选集重复提交（命中 success 去重）后素材状态与首次一致（幂等）。
- CHECK 约束允许 `used`；模型枚举、列表筛选、出参均含 `used`。
- 删除联动重构相关代码与 `list_ready_materials_excluding` 无改动。
