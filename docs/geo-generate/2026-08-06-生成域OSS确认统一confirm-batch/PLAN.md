# 生成域 OSS 确认统一 confirm-batch Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 生成域素材 / Logo / 图片 OSS 业务确认全部改为一次 `confirm_batch`，经统一编排函数完成；不再调用 `/confirm`。

**Architecture:** 在 `oss_confirmation.py` 用 `confirm_oss_entities(db, *, items, confirmer)` 替换 `confirm_oss_entity`：`add → flush → confirm_batch → (失败则 rollback + 50220)`。`materials` / `profile` / `assets` 三处接入；报告侧与 `OSSClient.confirm` 不动。

**Tech Stack:** FastAPI、SQLAlchemy 2.0、pytest、既有 `OSSClient.confirm_batch`、`BusinessException`。

## Global Constraints

- 仅改生成域；禁止改 `reports/storage.py` 的 confirm 行为。
- 生成域业务与测试禁止调用 `confirmer.confirm`。
- 错误码：`50220` / `50020` 语义不变。
- `items` / `bindings` 长度 `1..50`。
- 后端命令必须使用 `backend/.venv` 的 Python；pytest 加 `--timeout=60`。
- 可测试行为变更走 Red-Green TDD。
- 未经用户要求不创建 git commit。

## File Map

| 文件 | 职责 |
| --- | --- |
| `backend/app/geo_generate/services/oss_confirmation.py` | 统一 `confirm_oss_entities`；删除 `confirm_oss_entity` |
| `backend/app/geo_generate/services/materials.py` | 素材创建改调统一编排 |
| `backend/app/geo_generate/services/profile.py` | Logo 换新改调统一编排 |
| `backend/app/geo_generate/services/assets.py` | 图片创建去掉内联 confirm_batch，改调统一编排 |
| `backend/app/geo_generate/api/deps.py` | 注释改为 confirm_batch |
| `backend/tests/geo_generate/test_oss_confirmation.py` | 编排单测改 batch |
| `backend/tests/geo_generate/test_material_api.py` | 断言 confirm_batch |
| `backend/tests/geo_generate/test_profile_api.py` | 断言 confirm_batch |
| `backend/tests/geo_generate/test_asset_api.py` | 行为保持（可选加固） |
| `docs/geo-generate/2026-08-06-生成域OSS确认统一confirm-batch/*` | 本主题 |
| `docs/geo-generate/2026-08-05-生成域OSS确认与删除/SPEC.md` | 废止素材单对象 confirm 表述 |
| `docs/geo-generate/品牌知识库/2026-08-05-品牌知识库API设计/SPEC.md` | 统一 confirm_batch 表述 |
| `docs/geo-generate/FEATURE_CHANGES.md` | 用户可见变更 |
| `docs/geo-generate/API接口文档.md` | 若仍写「单对象 confirm」则改 |

---

### Task 1: 编排层改用 confirm_batch（Red-Green）

**Files:**
- Modify: `backend/tests/geo_generate/test_oss_confirmation.py`
- Modify: `backend/app/geo_generate/services/oss_confirmation.py`
- Modify: `backend/app/geo_generate/api/deps.py`（注释）

**Interfaces:**
- Produces: `confirm_oss_entities(db: Session, *, items: Sequence[tuple[Any, str]], confirmer) -> None`
- Removes: `confirm_oss_entity`
- Unchanged: `commit_after_oss_confirm` / `delete_oss_entity` / `commit_after_oss_delete`

- [ ] **Step 1: 改写失败用例为期望 `confirm_batch`（先红）**

将 `test_confirm_failure_rolls_back_row` 改为：

```python
def test_confirm_batch_failure_rolls_back_row(db, target_brand):
    confirmer = Mock()
    confirmer.confirm_batch.side_effect = RuntimeError("confirm failed")
    row = KbImage(
        project_id=target_brand.project_id,
        brand_id=target_brand.id,
        group_id=1,
        file_name="a.png",
        oss_id="OSS-1",
    )

    with pytest.raises(BusinessException) as exc:
        confirm_oss_entities(db, items=[(row, "OSS-1")], confirmer=confirmer)

    assert exc.value.code == 50220
    assert db.scalar(select(func.count()).select_from(KbImage)) == 0
    confirmer.confirm_batch.assert_called_once()
    confirmer.confirm.assert_not_called()
```

同步改 `test_confirm_success_then_commit` / `test_commit_after_oss_confirm_failure_code` 的 import 与调用为 `confirm_oss_entities`，成功用例断言：

```python
confirmer.confirm_batch.assert_called_once_with(
    bindings=[(str(row.id), "OSS-OK")]
)
confirmer.confirm.assert_not_called()
```

新增多实体用例：

```python
def test_confirm_oss_entities_batch_bindings(db, target_brand):
    confirmer = Mock()
    rows = [
        KbImage(
            project_id=target_brand.project_id,
            brand_id=target_brand.id,
            group_id=1,
            file_name=f"{i}.png",
            oss_id=f"OSS-{i}",
        )
        for i in (1, 2)
    ]
    confirm_oss_entities(
        db,
        items=[(rows[0], "OSS-1"), (rows[1], "OSS-2")],
        confirmer=confirmer,
    )
    confirmer.confirm_batch.assert_called_once()
    bindings = confirmer.confirm_batch.call_args.kwargs["bindings"]
    assert bindings == [(str(rows[0].id), "OSS-1"), (str(rows[1].id), "OSS-2")]
    confirmer.confirm.assert_not_called()
```

- [ ] **Step 2: 跑测试确认失败（符号/旧 API）**

```bash
cd backend && .venv/bin/python -m pytest -v tests/geo_generate/test_oss_confirmation.py --timeout=60
```

Expected: FAIL（`confirm_oss_entities` 未定义，或旧 `confirm_oss_entity` 仍调 `confirm`）

- [ ] **Step 3: 实现 `confirm_oss_entities`，删除 `confirm_oss_entity`**

`oss_confirmation.py` 模块 docstring 改为「OSS confirm_batch / delete 与确认后提交编排」。实现：

```python
from collections.abc import Sequence
from typing import Any

def confirm_oss_entities(
    db: Session,
    *,
    items: Sequence[tuple[Any, str]],
    confirmer,
) -> None:
    for entity, _oss_id in items:
        db.add(entity)
    try:
        db.flush()
        confirmer.confirm_batch(
            bindings=[(str(entity.id), oss_id) for entity, oss_id in items]
        )
    except Exception as exc:
        db.rollback()
        raise BusinessException(
            message="OSS 业务确认失败",
            code=50220,
            status_code=502,
        ) from exc
```

`deps.py` 注释改为：返回具备 `confirm_batch` 的对象（生成域只使用 batch；客户端仍可能带 `confirm` 供报告侧）。

- [ ] **Step 4: 再跑编排单测**

```bash
cd backend && .venv/bin/python -m pytest -v tests/geo_generate/test_oss_confirmation.py --timeout=60
```

Expected: PASS（删除相关用例仍绿；confirm 相关全绿）

此时 `materials` / `profile` 仍 import 旧符号 → 若全量导入失败，先进入 Task 2/3；本 Task 以本文件 pytest 为准。

---

### Task 2: 素材与 Profile 接入

**Files:**
- Modify: `backend/app/geo_generate/services/materials.py`
- Modify: `backend/app/geo_generate/services/profile.py`
- Modify: `backend/tests/geo_generate/test_material_api.py`
- Modify: `backend/tests/geo_generate/test_profile_api.py`

**Interfaces:**
- Consumes: `confirm_oss_entities`（Task 1）
- Produces: 素材创建 / Logo 换新仅调用 `confirm_batch`

- [ ] **Step 1: 先改测试断言（红）**

`test_material_api.py` 中凡 `fake_oss.confirm.assert_called_once_with(biz_id=..., oss_id=...)` 改为：

```python
fake_oss.confirm_batch.assert_called_once_with(
    bindings=[(str(row.id), "OSS-M-1")]
)
fake_oss.confirm.assert_not_called()
```

（`oss_id` 字符串以该用例实际值为准。）

`test_profile_api.py` 中换 Logo / confirm 失败用例：

```python
fake_oss.confirm_batch.assert_called_once_with(
    bindings=[(str(brand_id), new_logo_oss_id)]
)
fake_oss.confirm.assert_not_called()
```

失败用例对 `failing_oss` 同样改 `confirm_batch.side_effect` 与断言；「不换 Logo」仍 `confirm_batch.assert_not_called()` 且 `confirm.assert_not_called()`。

- [ ] **Step 2: 跑相关测试确认红**

```bash
cd backend && .venv/bin/python -m pytest -v \
  tests/geo_generate/test_material_api.py \
  tests/geo_generate/test_profile_api.py \
  -k "confirm or logo or create_material or profile" --timeout=60
```

Expected: FAIL（仍调 `confirm` 或 ImportError）

- [ ] **Step 3: 最小实现接入**

`materials.py`：

```python
from app.geo_generate.services.oss_confirmation import (
    commit_after_oss_confirm,
    confirm_oss_entities,
    # ...既有 delete 导入不变
)

# create_material 内：
confirm_oss_entities(
    db, items=[(row, payload.oss_id)], confirmer=confirmer
)
commit_after_oss_confirm(db, biz_id=row.id, oss_id=payload.oss_id)
```

`profile.py`：保留先 `flush` 映射 `40012` 的 try/except，然后将

```python
confirm_oss_entity(db, brand, oss_id=new_logo, confirmer=confirmer)
```

改为：

```python
confirm_oss_entities(
    db, items=[(brand, new_logo)], confirmer=confirmer
)
```

- [ ] **Step 4: 跑测试确认绿**

```bash
cd backend && .venv/bin/python -m pytest -v \
  tests/geo_generate/test_material_api.py \
  tests/geo_generate/test_profile_api.py \
  tests/geo_generate/test_oss_confirmation.py \
  --timeout=60
```

Expected: PASS

---

### Task 3: 图片创建改走统一编排

**Files:**
- Modify: `backend/app/geo_generate/services/assets.py`
- Modify: `backend/tests/geo_generate/test_asset_api.py`（仅在断言过时或需加固时改）

**Interfaces:**
- Consumes: `confirm_oss_entities`
- Produces: `create_images` 行为与现网一致（一次 batch、整批原子、`50220`/`50020`）

- [ ] **Step 1: 确认既有图片测试为表征测试（应仍绿或仅实现后绿）**

```bash
cd backend && .venv/bin/python -m pytest -v \
  tests/geo_generate/test_asset_api.py \
  -k "confirm_batch" --timeout=60
```

记录当前结果；重构后必须继续 PASS，且 `confirm.assert_not_called()` 保持。

- [ ] **Step 2: 替换 `create_images` 内联 confirm**

在请求级校验与组 `rows`（循环 `db.add` 可保留或交给编排再 add）之后，删除内联：

```python
try:
    db.flush()
    confirmer.confirm_batch(...)
except Exception as exc:
    db.rollback()
    raise BusinessException(...50220...) from exc
```

改为：

```python
confirm_oss_entities(
    db,
    items=[(r, r.oss_id) for r in rows],
    confirmer=confirmer,
)
commit_after_oss_confirm(db, biz_id=rows[0].id, oss_id=rows[0].oss_id)
```

注意：不要在 `confirm_oss_entities` 成功后再包一层把异常映射成 `50220`（避免重复）；`50020` 仍只来自 `commit_after_oss_confirm`。

- [ ] **Step 3: 跑图片 + 编排回归**

```bash
cd backend && .venv/bin/python -m pytest -v \
  tests/geo_generate/test_asset_api.py \
  tests/geo_generate/test_oss_confirmation.py \
  --timeout=60
```

Expected: PASS

- [ ] **Step 4: 生成域全量相关回归**

```bash
cd backend && .venv/bin/python -m pytest -q tests/geo_generate --timeout=60
```

Expected: 全部 PASS。若失败，只修本主题引入的回归。

---

### Task 4: 文档同步与局部检查

**Files:**
- Modify: `docs/geo-generate/2026-08-05-生成域OSS确认与删除/SPEC.md`（§2.1 素材、§6.2、§8.4）
- Modify: `docs/geo-generate/品牌知识库/2026-08-05-品牌知识库API设计/SPEC.md`（素材 confirm / 图片对照句）
- Modify: `docs/geo-generate/FEATURE_CHANGES.md`（文首新增本节）
- Modify: `docs/geo-generate/API接口文档.md`（若仍写单对象 confirm）
- Verify: `docs/geo-generate/2026-08-06-生成域OSS确认统一confirm-batch/SPEC.md`、`PLAN.md`

- [ ] **Step 1: 更新 FEATURE_CHANGES**

在 `FEATURE_CHANGES.md` 文首（最新日期区）增加：

```markdown
## 2026-08-06 生成域 OSS 确认统一 confirm-batch

### 变更摘要

- 生成域弃用单对象 OSS `confirm`：素材创建、品牌 Logo、图片创建统一调用 `confirm-batch`。
- `confirm_oss_entity` 替换为 `confirm_oss_entities`（add → flush → 一次 `confirm_batch`）。
- 报告侧 `/confirm` 行为不变。

### 影响范围

- 代码：`oss_confirmation.py`、`materials.py`、`profile.py`、`assets.py`
- 测试：`test_oss_confirmation.py`、`test_material_api.py`、`test_profile_api.py`、`test_asset_api.py`
- 文档：本主题 SPEC/PLAN；旧 OSS SPEC；品牌知识库 API SPEC；API 接口文档；本文件

### 验证方式

- pytest：`tests/geo_generate`（或上述专项）
- 局部目录检查；`git diff --check`
```

- [ ] **Step 2: 修订旧 OSS SPEC / 品牌知识库 API SPEC / API 文档**

要点（措辞对齐本主题 SPEC §4–§5）：

- 素材：单条亦 `confirm_batch(bindings=[...])`，禁止 `/confirm`
- 测试：生成域不得调用 `confirm`
- 明确报告侧不在本变更范围

- [ ] **Step 3: 局部目录检查**

确认：

- 目录名 `2026-08-06-生成域OSS确认统一confirm-batch`
- 含 `SPEC.md` + `PLAN.md`
- `FEATURE_CHANGES.md` 已同步
- 内部链接可打开

```bash
git diff --check
```

Expected: 无空白错误

---

## Spec Coverage Checklist

| SPEC 要求 | Task |
| --- | --- |
| `confirm_oss_entities` + 删除 `confirm_oss_entity` | Task 1 |
| 素材 / Logo 接入 | Task 2 |
| 图片改走统一编排 | Task 3 |
| 生成域测试只断言 `confirm_batch` | Task 1–3 |
| 报告侧不动 | 全局约束 + 无对应改动任务 |
| 文档与 FEATURE_CHANGES | Task 4 |
| 错误码 50220/50020 不变 | Task 1–3 测试保持 |

## Self-Review

- 无 TBD /「类似 Task N」占位
- 签名前后一致：`items: Sequence[tuple[entity, oss_id]]` → `confirm_batch(bindings=[(str(id), oss_id), ...])`
- 未要求删除 `OSSClient.confirm`
- 未默认要求 git commit（与用户规则一致；执行时除非用户要求否则跳过各 Task 的 commit 步）
