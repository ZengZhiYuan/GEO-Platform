# Prompt 词库采样测试隔离修复 变更片段

- 分支：`feat/geo-agent-analysis`
- 类型：**测试修复（test-only）**，不涉及任何接口、Schema、ORM 或采样器生产逻辑变更。
- 受影响文件：`backend/tests/geo_monitoring/test_prompt_library_sampling.py`（仅测试）。

## 问题

`backend/tests/conftest.py` 的 `session_factory` fixture 通过 `prompt_library_seed.seed_prompt_library`
向内存库注入大量 `LIB_WL_*` / `LIB_*` 种子（`industry="文旅演艺"`、`enabled=True`、`is_deleted=False`）。
`select_random_template_samples` 按 `default_core_keyword` 分组随机选组，种子组与测试插入的空白/空 keyword
（统一归一到 `__none__` 组）共存，导致固定 `rng=Random(0)` + `sample_count=1` 的两个用例确定性地选到种子组
（如 `LIB_WL_CATEGORY_RECOMMENDATION_011`）而非测试条目，断言失败。

失败用例：

- `test_select_random_template_samples_treats_whitespace_as_empty_group`
- `test_select_random_template_samples_can_select_whitespace_only_entry`

`main` 上同样失败（`git diff HEAD main` 显示三者一致），确认为真实测试隔离缺陷，非分支同步缺口。

## 修复方案

采用「测试隔离」方案，**不改生产采样器**：

- 新增辅助 `_clear_prompt_library(db)`，在受影响的两个采样用例 setup 阶段先 `delete(PromptLibrary)` 清空表，
  再插入受控测试条目，使断言不受全局种子干扰。
- `session_factory` 为函数级 fixture（每用例独立内存库 + 独立种子），清表只影响当前用例 session，
  不会污染依赖 `LIB_WL_*` 种子的其他用例（如 `test_ai_generation_api.py`、`test_core_keywords.py`）。

## 影响范围

- 不变更任何接口入参/出参/错误码，不变更原型页面或字段口径。
- `docs/API接口文档.md`、`docs/原型功能_API映射整合精简版.md`：无影响，本分支不修改。
- `docs/API测试文档.md`：无影响（采样为内部仓储行为，非对外接口）。
