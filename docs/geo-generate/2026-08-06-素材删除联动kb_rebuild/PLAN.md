# 素材删除联动 kb_rebuild · 实施计划

> **For agentic workers:** 按任务顺序执行；行为变更用 Red-Green TDD；文档与代码同主题交付。

**Goal:** `DELETE` 素材同步完成向量清理（若有 `vector_raw_id`，见向量 SPEC §3.7）→ `material_deleted` → `kb_rebuild`，成功素材 `deleted`，失败 `deletion_failed`。

**Architecture:** 抽取 `knowledge.py` 中 LLM/全量覆盖核心；删除受理后先向量清理再认领 kb_rebuild 并调用；向量协议见 [`../2026-08-06-向量服务接入/SPEC.md`](../2026-08-06-向量服务接入/SPEC.md) §3.7。

**Tech Stack:** FastAPI、SQLAlchemy、pytest、生成域 Fake LLM。

---

### Task 1: 文档边界

- [x] 本目录 `SPEC.md` / `PLAN.md` 就绪
- [x] `FEATURE_CHANGES.md` 新增条目
- [x] `API接口文档.md` §1.6 / §4.5 / §C.3
- [x] 主 SPEC §7.5 去掉「执行器暂未实现」并写同步终态

### Task 2: 失败测试

- [x] 更新/新增 `test_material_api.py`：成功终态、空剩余、LLM 失败、deletion_failed 重试、40943
- [x] 旧断言「pending / deleting」改为新契约
- [x] 跑测确认 RED

### Task 3: 抽取重建核心 + 删除执行

- [x] `knowledge.py`：抽取 `_execute_claimed_kb_rebuild` / 清空路径；`execute_ai_summary` 改调抽取函数
- [x] `execute_material_deleted_rebuild(...)`：认领 + 执行 + 回传任务
- [x] `materials.accept_material_deletion`：受理后调用执行；成功 soft_delete；失败 `deletion_failed`
- [x] `api/materials.py`：注入 `get_generate_llm`

### Task 4: 验证

```bash
backend/.venv/bin/python -m pytest -q backend/tests/geo_generate/test_material_api.py backend/tests/geo_generate/test_ai_summary_api.py
backend/.venv/bin/python -m pytest -q backend/tests/geo_generate
```

- [x] 局部目录检查；`git diff --check`；`tests/geo_generate` 243 passed
