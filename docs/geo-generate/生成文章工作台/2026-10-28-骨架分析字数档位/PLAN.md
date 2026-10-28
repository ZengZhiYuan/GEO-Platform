# 骨架分析字数档位 PLAN

**Goal:** 让骨架合成产出成稿目标字数档位 `wordCountLevel`（`5` = 1000–1400 字，`6` = 1400–1800 字），并让周配置推送按该字段透传，历史 guide 回退 `5`。

**Architecture:** 沿用 guide_json 版本化契约（v7 → v8）与既有 `generate_parsed` 校验通路，不改执行流程。推送侧只替换 `_word_count_level()` 的取值来源，其余编排不变。

## Global Constraints

- 行为面最小：除新增字段与取值来源外，分类 / 抓取 / 推送编排 / 失败隔离全部不变。
- 历史数据零改动：v4–v7 guide 不回填；推送历史 run 仍发 `5`。
- 不新增数据库列、不做 Alembic 迁移、不加配置项。
- 不改 `guide_markdown` 渲染与文章生成 prompt（D6）。
- 禁止并行实现：字数档位复用 `SkeletonGuide` 既有枚举字段模式，不新建平行校验层。
- 测试使用 `backend/.venv/bin/python -m pytest`，不传 `--timeout`（当前环境无 pytest-timeout）。

## File Structure

| 文件 | 动作 |
| --- | --- |
| `backend/app/geo_generate/services/skeleton/guide_schema.py` | Modify：v8 契约 + `wordCountLevel` |
| `backend/app/geo_generate/services/skeleton/prompts.py` | Modify：prompt v22、字数档位规则与输出契约 |
| `backend/app/geo_generate/services/skeleton/week_push.py` | Modify：透传映射 + 白名单 |
| `backend/app/geo_generate/services/skeleton/run_analysis_input.py` | Modify：白名单 |
| `backend/app/geo_generate/models.py` | Modify：注释 v7 → v8 |
| `backend/tests/geo_generate/skeleton/conftest.py` | Modify：v8 fixture |
| `backend/tests/geo_generate/skeleton/test_skeleton_guide_schema.py` | Modify：v8 契约用例 |
| `backend/tests/geo_generate/skeleton/test_skeleton_synthesize.py` | Modify：v8 用例 |
| `backend/tests/geo_generate/skeleton/test_skeleton_synthesize_prompts.py` | Modify：版本与字段断言 |
| `backend/tests/geo_generate/skeleton/test_week_push_payload.py` | Modify：透传与回退用例 |
| `backend/tests/geo_generate/skeleton/test_run_analysis_input.py` | Modify：v8 纳入用例 |
| `docs/geo-generate/生成文章工作台/2026-10-17-骨架周配置推送中台/SPEC.md` | Modify：D6 / §4 取值来源 |
| `docs/geo-generate/FEATURE_CHANGES.md` | Modify：新增条目 |

## Task 1：契约 v8（TDD）

1. 先改测试并确认失败：
   - `test_skeleton_guide_schema.py`：`_valid_payload` 加 `wordCountLevel: 5`；断言 `schema_version == 8`；新增 `6` 通过、`4` / `7` / 字符串 / 缺失拒绝、schema 导出 `enum == [5, 6]`。
   - `conftest.py`：`valid_skeleton_guide` 缺省输出 v8 + `wordCountLevel=5`。
   - `test_skeleton_synthesize.py`：fixture 升 v8；新增渲染/持久化断言。
2. 实现 `guide_schema.py`：
   - `SkeletonGuide.schema_version: Literal[8]`；
   - 新增 `wordCountLevel: Literal[5, 6]`（放在 `emoji` 之后）；
   - docstring 更新码表语义（5 = 1000–1400，6 = 1400–1800，以字数少为准）。

## Task 2：prompt v22（TDD）

1. 先改 prompt 测试并确认失败：版本 22、字段清单含 `wordCountLevel`、码表文案存在。
2. 实现 `prompts.py`：
   - `SKELETON_SYNTHESIZE_PROMPT_VERSION = 22`；
   - 任务段补「字数档位」；
   - 分析方法新增篇幅观察条目（按 `body_chars` 判断档位，默认 5，明显偏长才 6）；
   - 输出要求改「八个字段」并新增 `wordCountLevel` 说明；
   - `# 七、样本与约束处理` 的 `body_chars` 条目改写（允许判断档位，仍禁止机械照搬篇幅）；
   - 输出格式与自检补字段；
   - user prompt 字段清单同步。

## Task 3：推送映射（TDD）

1. 先改测试并确认失败：`test_week_push_payload.py` 新增 v8 `5` / `6` 透传、v4–v7 回退 `5`、异常值（`4` / `True` / `"6"`）回退 `5`。
2. 实现 `week_push.py`：
   - 删除常量函数 `_word_count_level()`，改为 `_resolve_word_count_level(guide_json) -> int`：值 `in (5, 6)` 且非 `bool` 透传，否则 `5`；
   - 白名单 `(4, 5, 6, 7)` → `(4, 5, 6, 7, 8)`；
   - docstring 更新。

## Task 4：整体分析输入白名单

`run_analysis_input.py` 的 `schema_version` 白名单加 `8`，并在 `test_run_analysis_input.py` 补 v8 用例（先红后绿）。

## Task 5：文档同步

- 更新 [2026-10-17 推送 SPEC](<../2026-10-17-骨架周配置推送中台/SPEC.md>)：D6、`§4` 字段表、D7 白名单、§9 测试点、修订说明。
- `docs/geo-generate/FEATURE_CHANGES.md` 顶部新增 2026-10-28 条目（变更摘要 / 影响范围 / 验证方式）。
- `models.py` 注释 `schema_version=7` → `schema_version=8`。

## Task 6：验证

```bash
cd backend
.venv/bin/python -m pytest tests/geo_generate/skeleton -q
.venv/bin/python -m pytest tests/geo_generate -q
```

- 记录改动前后失败数；既有基线失败（`test_article_types` 4 个、`test_skeleton_classification_execution` 3 个、`test_skeleton_synthesize_prompts` 3 个、`test_skeleton_synthesize` 1 个）单独说明，不纳入本次修复范围。
- `git diff --check`；文档局部检查（目录命名、SPEC/PLAN 齐全、FEATURE_CHANGES 已同步、内部引用有效）。

## 收尾

- 按项目约定提交一个逻辑变更（不 push）。
