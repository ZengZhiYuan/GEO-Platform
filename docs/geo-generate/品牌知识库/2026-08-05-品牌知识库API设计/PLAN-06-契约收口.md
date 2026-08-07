# 品牌知识库 API · 契约收口 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**契约真源:** [`SPEC.md`](./SPEC.md)  
**总计划索引:** [`PLAN.md`](./PLAN.md)

**Tech Stack:** Python 3、FastAPI、Pydantic v2、SQLAlchemy 2.0、PostgreSQL、SQLite（测试）、pytest、项目现有 Bearer Token 与统一响应。

## Global Constraints

继承总计划 [`PLAN.md`](./PLAN.md) 的 Global Constraints；本文件不重复全文。


**Goal:** 补齐跨租户与无伪执行回归，跑通 `geo_generate` 专项与相关安全/契约测试，更新 `FEATURE_CHANGES.md` 并完成文档局部检查。

**Architecture:** 不新增业务能力；只做验收加固与文档收口。

**Depends on:** [`PLAN-00`](./PLAN-00-基础设施.md)～[`PLAN-05`](./PLAN-05-竞品.md) 全部完成。

## File Structure（本计划）

| 路径 | 职责 |
| --- | --- |
| `backend/tests/geo_generate/test_*.py` | 跨租户与无伪执行补测 |
| `docs/geo-generate/FEATURE_CHANGES.md` | 面向用户变更记录 |

---

### Task 9: 全量契约、租户回归和文档收口

**Files:**
- Modify: `backend/tests/geo_generate/test_api_contract.py`
- Modify: `backend/tests/geo_generate/test_material_api.py`
- Modify: `backend/tests/geo_generate/test_knowledge_api.py`
- Modify: `backend/tests/geo_generate/test_asset_api.py`
- Modify: `backend/tests/geo_generate/test_competitor_api.py`
- Modify: `backend/tests/geo_generate/test_kb_task_api.py`
- Modify: `docs/geo-generate/FEATURE_CHANGES.md`

**Interfaces:**
- Consumes: Tasks 1–8 全部接口
- Produces: 可追溯的最终验收记录

- [x] **Step 1: 补齐跨租户参数化测试**

```python
@pytest.mark.parametrize(
    ("method", "path_factory"),
    [
        ("get", material_detail_path),
        ("delete", material_delete_path),
        ("get", task_detail_path),
        ("delete", image_delete_path),
        ("put", competitor_update_path),
    ],
)
def test_cross_tenant_resource_is_hidden(
    tenant_b_client, tenant_a_resources, method, path_factory
):
    response = getattr(tenant_b_client, method)(path_factory(tenant_a_resources))
    assert response.json()["code"] == 40400
```

- [x] **Step 2: 补齐无伪执行测试**

AI 归纳、人工编辑、竞品变更后断言：

```python
assert task.status == "pending"
assert task.retry_count == 0
assert task.completed_at is None
```

AI 归纳还须断言没有新增 `BrandKbRevision`。

- [x] **Step 3: 运行格式与专项测试**

```bash
backend/.venv/bin/python -m pytest -q backend/tests/geo_generate
```

Expected: PASS，且单次执行在 60 秒内完成。

- [x] **Step 4: 运行相关安全和 API 契约回归**

```bash
backend/.venv/bin/python -m pytest -q backend/tests/test_security.py backend/tests/test_api_contract.py
```

Expected: PASS。

- [x] **Step 5: 更新功能变更**

在 `docs/geo-generate/FEATURE_CHANGES.md` 记录：

- 新增 `/api/geo-generate` 品牌知识库 API。
- 前端直传、后端单对象 OSS confirm 和失败回滚。
- AI/向量执行器未交付，任务保持真实 pending。
- 受影响接口、测试文件和验证命令。

- [x] **Step 6: 文档局部检查**

```bash
test -f docs/geo-generate/品牌知识库/2026-08-05-品牌知识库API设计/SPEC.md
test -f docs/geo-generate/品牌知识库/2026-08-05-品牌知识库API设计/PLAN.md
test -f docs/geo-generate/品牌知识库/2026-08-05-品牌知识库API设计/PLAN-00-基础设施.md
test -f docs/geo-generate/品牌知识库/2026-08-05-品牌知识库API设计/PLAN-01-素材库.md
test -f docs/geo-generate/品牌知识库/2026-08-05-品牌知识库API设计/PLAN-02-品牌知识.md
test -f docs/geo-generate/品牌知识库/2026-08-05-品牌知识库API设计/PLAN-03-图片库.md
test -f docs/geo-generate/品牌知识库/2026-08-05-品牌知识库API设计/PLAN-04-链接.md
test -f docs/geo-generate/品牌知识库/2026-08-05-品牌知识库API设计/PLAN-05-竞品.md
test -f docs/geo-generate/品牌知识库/2026-08-05-品牌知识库API设计/PLAN-06-契约收口.md
rg -n '\\]\\([^)]*\\.md\\)' docs/geo-generate/品牌知识库/2026-08-05-品牌知识库API设计
rg -n '模拟成功|伪造成功|静默降级' docs/geo-generate/品牌知识库/2026-08-05-品牌知识库API设计
git diff --check
```

Expected:

- `SPEC.md`、总索引 `PLAN.md` 与全部子计划存在。
- 内部引用目标存在。
- 文档只在禁止性语义中出现模拟/伪造/降级。
- `git diff --check` 无输出。

- [x] **Step 7: 源码完成后同步 CodeGraph**

仅当仓库存在 `.codegraph/`：

```bash
codegraph status
codegraph sync
codegraph status
```

索引失败单独记录，不掩盖测试结果。

- [x] **Step 8: 最终 diff 审核**

```bash
git status --short
git diff --stat
git diff -- backend/app/geo_generate backend/app/api/router.py backend/tests/geo_generate docs/geo-generate
```

确认无监测侧无关改动、敏感信息、真实 OSS 凭证和乱码。

- [ ] **Step 9: 提交检查点（仅获授权时）**

```bash
git add backend/app/geo_generate backend/app/api/router.py backend/tests/geo_generate docs/geo-generate/品牌知识库/2026-08-05-品牌知识库API设计 docs/geo-generate/FEATURE_CHANGES.md
git commit -m "feat(geo-generate): add brand knowledge base APIs"
```
