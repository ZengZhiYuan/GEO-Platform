# 素材「已使用」状态 Implementation Plan

关联规格：[`./SPEC.md`](./SPEC.md)

## 0. 范围与前置

- 目标：为 `MaterialStatus` 增加 `used`，并在 `ai_summarize` 成功后按勾选集幂等重算 `used/ready`。
- 不改动：删除联动知识重构（注释停用）、`list_ready_materials_excluding`、向量化状态机、前端。
- 测试建表方式：`backend/tests/conftest.py` 用 `Base.metadata.create_all`，故模型 `CheckConstraint` 更新后测试即接受 `used`；Alembic migration 仅对真实 PostgreSQL 生效（roundtrip 测试为 `integration`，PG 不可用时跳过）。
- 开发方法：业务行为变更（校验放宽、成功重算、删除放行）走 Red-Green TDD，先写失败测试。

## 1. 变更清单

| 文件 | 改动 |
| --- | --- |
| `backend/app/geo_generate/schemas/common.py` | `MaterialStatus` 增 `USED = "used"` |
| `backend/app/geo_generate/models.py` | `ck_geo_brand_material_status` CHECK 增加 `'used'` |
| `backend/app/geo_generate/repositories/materials.py` | 新增 `list_by_status_for_brand`（锁定可选），供重算读取品牌内 `used` 行 |
| `backend/app/geo_generate/services/knowledge.py` | 放宽勾选校验；`execute_ai_summary` 成功后调用重算；新增 `_apply_used_material_states` |
| `backend/alembic/versions/20260807_0034-geo_generate_0003_material_used_status.py` | 新 migration：alter CHECK 约束 |
| 文档 | `docs/geo-generate/API接口文档.md` 附录 B.1、数据库设计说明书状态枚举/CHECK、`品牌知识库页面功能说明.md` 6.3、`FEATURE_CHANGES.md` |

## 2. 实施步骤（TDD 顺序）

### Task 1 · 枚举与约束（结构）

1. `schemas/common.py`：`MaterialStatus` 增 `USED = "used"`。
2. `models.py`：CHECK 改为
   ```
   status IN ('pending','parsing','ready','used','parse_failed',
              'deleting','deleted','deletion_failed')
   ```
3. 先写测试：`tests/geo_generate/test_models.py` 断言约束字符串含 `'used'`（或校验枚举成员）。

### Task 2 · 勾选校验放宽

1. 失败测试：勾选一个 `used` 素材执行 `ai_summarize` 当前应因 `40941` 失败 → 目标为通过。
2. 改 `knowledge.py::_validate_ai_summary_materials`：
   - 判定由 `row.status != "ready"` 改为 `row.status not in ("ready", "used")`。
   - 文案改为「只有待使用或已使用素材可以执行 AI 归纳」，`code` 保持 `40941`。

### Task 3 · 成功后 used/ready 重算（核心）

1. 仓储新增：
   ```python
   def list_by_status_for_brand(db, *, project_id, brand_id, status, for_update=False) -> list[BrandMaterial]:
       stmt = select(BrandMaterial).where(
           BrandMaterial.project_id == project_id,
           BrandMaterial.brand_id == brand_id,
           BrandMaterial.status == status,
           BrandMaterial.is_deleted.is_(False),
       ).order_by(BrandMaterial.id)
       if for_update:
           stmt = stmt.with_for_update()
       return list(db.execute(stmt).scalars().all())
   ```
2. `knowledge.py` 新增幂等重算 helper：
   ```python
   def _apply_used_material_states(db, *, project_id, brand_id, used_ids):
       selected = set(used_ids)
       # 降级：品牌内既有 used 且不在本次勾选集 -> ready
       for m in material_repo.list_by_status_for_brand(
           db, project_id=project_id, brand_id=brand_id, status="used", for_update=True
       ):
           if m.id not in selected:
               m.status = "ready"
               stamp_updated_by(m); db.add(m)
       # 升级：本次勾选集内有效行 -> used（按 id 升序锁定，避免死锁）
       rows = material_repo.list_by_ids_for_brand(
           db, project_id=project_id, brand_id=brand_id, material_ids=sorted(selected)
       )
       for m in rows:
           if m.status == "ready" and m.id in selected:
               m.status = "used"
               stamp_updated_by(m); db.add(m)
       db.commit()
   ```
   - 只把 `ready → used`；不动 `deleting/deleted/deletion_failed/parsing/parse_failed/pending`（这些不应出现在有效勾选集中，防御性跳过而非报错，保持幂等收敛）。
3. `execute_ai_summary` 收口：在拿到最终 `task` 后，若 `task.status == "success"` 则调用 `_apply_used_material_states(db, project_id=project_id, brand_id=brand.id, used_ids=source_material_ids)`。
   - 覆盖两条路径：正常执行成功、`should_execute=False` 且既有任务为 `success`（去重命中）。
   - `should_execute=False` 且既有任务非 `success`（当前只会是 `40943` 抛出前的分支）不进入重算。
4. 仅作用于 `ai_summarize`：重算只写在 `execute_ai_summary`，`execute_material_deleted_rebuild` 与 `_execute_claimed_kb_rebuild` 不加该逻辑。

参考落点（`execute_ai_summary` 现有结构）：`_validate_ai_summary_materials` → `_claim_ai_summary_task` →（`should_execute` 时）`_execute_claimed_kb_rebuild`；在函数末尾统一按 `task.status` 决定是否重算并返回。

### Task 4 · 删除放行 used

1. 失败测试：`used` 素材删除受理当前落 `40941` → 目标走 `deleting`。
2. `materials.py::accept_material_deletion`：`if material.status == "ready":` 改为 `if material.status in ("ready", "used"):`（分支内逻辑不变：OSS 删除 → `deleting`）。
3. 不改注释停用的删除联动重构段落与 `list_ready_materials_excluding`。

### Task 5 · Migration

新建 `backend/alembic/versions/20260807_0034-geo_generate_0003_material_used_status.py`：

- `revision = "geo_generate_0003"`，`down_revision = "geo_generate_0002"`。
- `upgrade`：
  ```python
  op.drop_constraint("ck_geo_brand_material_status", "geo_brand_material", type_="check")
  op.create_check_constraint(
      "ck_geo_brand_material_status",
      "geo_brand_material",
      "status IN ('pending','parsing','ready','used','parse_failed',"
      "'deleting','deleted','deletion_failed')",
  )
  ```
- `downgrade`：重建为不含 `used` 的旧约束。若库中存在 `used` 行，PostgreSQL 重建 CHECK 会失败——`downgrade` 前置注释说明需先将 `used` 归并回 `ready`（不静默改数据）。
- 生产升级：只改约束、不改数据，无数据回填。

### Task 6 · 文档同步

- `docs/geo-generate/API接口文档.md` 附录 B.1 `MaterialStatus` 增行：`used | 已使用（属于当前生效品牌知识的素材集合，页面「已使用」映射此状态）`；并在 AI 归纳/素材状态相关处补充 `ready ∪ used` 可勾选、成功后重算。
- 数据库设计说明书：`status` 枚举、CHECK、字段说明补 `used`。
- `品牌知识库页面功能说明.md` 6.3 状态表补「已使用」。
- `FEATURE_CHANGES.md` 追加本次变更（摘要、影响范围、验证方式、涉及文件/迁移）。

## 3. 测试计划

后端（`backend/.venv`）：

- `tests/geo_generate/` 内 AI 归纳相关测试补：
  - 勾选 `used` 素材可提交并成功。
  - 成功后勾选集为 `used`、原 `used` 未勾选者回 `ready`、无关素材不变。
  - 归纳失败素材状态不变。
  - 相同勾选集重复提交（命中 success 去重）后状态幂等一致。
  - `used` 删除走 `deleting`；`used` 解析被 `40941` 拒绝。
- `tests/geo_generate/test_models.py`：约束含 `used`。
- 命令：
  ```
  backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_generate
  ```
- 结构/迁移校验：
  ```
  backend\.venv\Scripts\alembic.exe -c backend\alembic.ini heads
  backend\.venv\Scripts\alembic.exe -c backend\alembic.ini upgrade head --sql
  ```

## 4. 完成标准

- SPEC 第 8 节验收项全部满足。
- 迁移 `heads` 单头、`upgrade head --sql` 生成预期 CHECK 变更。
- 删除联动重构与 `list_ready_materials_excluding` diff 为空。
- 文档四处同步完成，`FEATURE_CHANGES.md` 已记录。
- `git status`/diff 无无关改动、无敏感信息、无乱码；源码改动后同步现有 CodeGraph（若存在 `.codegraph/`）。
