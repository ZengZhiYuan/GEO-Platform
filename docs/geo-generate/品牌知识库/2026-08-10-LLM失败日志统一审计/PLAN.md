# LLM 失败日志统一审计（生成域）Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**契约真源:** [`SPEC.md`](./SPEC.md)

**Goal:** 生成域竞品别名 / AI 归纳 / 素材删除重建三类 LLM 调用的全部失败阶段（配置 / 初始化 / 调用 / 空内容 / 解析）统一写入全域 LLM 失败审计日志，携带来源与租户上下文，日志写入不影响业务状态机；生成域 LLM 延迟创建，配置缺失不影响无关接口。**注：素材删除重建真实入口当前停用**（删除素材后不自动触发知识重建），其服务层执行路径与失败日志接入已就绪，恢复入口时打开 `materials.py` 注释块即可。

**Architecture:** 共享 `app/core/llm_failure_log.py` 组件（`LLMCallContext` / `LLMCallFailureRecord` / `DbLLMFailureSink`）；`GenerateLlm` 独立封装 openai-compatible 同步调用；`get_generate_llm_factory()` 懒工厂经 Depends 注入服务；API 层错误映射不变。

**Tech Stack:** Python 3、FastAPI、SQLAlchemy 2.0、openai SDK 1.x、pytest、`backend/.venv`。

## Global Constraints

- 后端命令必须使用 `backend\.venv\Scripts\python.exe`（Windows）显式可执行文件。
- Red-Green TDD：先写失败测试，再最小实现。
- 不修改 `frontend/`；不修改监测总 API 文档（`docs/API接口文档.md`、`docs/原型功能_API映射整合精简版.md`）。
- 日志写入失败不向业务抛出；成功调用不记录。
- 正文先脱敏后截断，不写入 API Key / Authorization / Cookie / 完整堆栈。
- 配置缺失在调用点报错并映射 `50340` / 任务 `failed`，不得在 Depends 阶段抛错影响无关接口。
- GEO 文档变更同步本目录检查与 `FEATURE_CHANGES.md`。

## File Structure

| 路径 | 职责 |
| --- | --- |
| `backend/app/core/llm_failure_log.py` | 共享上下文 / 记录 / sink / 脱敏 / 清理（监测侧任务已建） |
| `backend/app/geo_generate/services/llm.py` | `GenerateLlm` 同步封装与全阶段失败记录 |
| `backend/app/geo_generate/api/deps.py` | `get_generate_llm_factory()` 懒工厂 |
| `backend/app/geo_generate/api/{competitors,knowledge,materials}.py` | 端点注入懒工厂 |
| `backend/app/geo_generate/services/{competitors,knowledge,materials}.py` | 构造 `LLMCallContext` 并接线 sink |
| `backend/tests/geo_generate/{test_generate_llm,test_competitor_alias_generate,test_ai_summary_api,test_material_api}.py` | 客户端与三类业务上下文测试 |
| `docs/geo-generate/FEATURE_CHANGES.md` | 面向用户变更记录 |

## Tasks

### Task 5.1 客户端测试（Red）

- [x] 在 `test_generate_llm.py` 编写：配置缺失记录 `setup/config` 后抛 `GenerateLlmNotConfiguredError`；OpenAI 构造失败记录 `initialization` 后抛 `GenerateLlmError`；5 类 SDK 异常分类（`APITimeoutError → timeout`、`RateLimitError → rate_limited`、`APIConnectionError → network`、`APIError → provider`、其余 `unknown`）；空 / 空白内容 `parse/empty_content`。
- [x] 运行确认 FAIL（`TypeError: failure_context` 等）。

### Task 5.2 客户端实现（Green）

- [x] 新建 `services/llm.py`：`from_settings`（配置缺失记录 `setup/config`、`attempts=0`）、`generate_text`（SDK 异常分类、缺 content / 空内容 `parse`）。
- [x] `test_generate_llm.py` 全绿。

### Task 5.3 懒工厂与服务接线

- [x] `deps.py` 以 `get_generate_llm_factory()` 替换 `get_generate_llm`：返回 `Callable[[LLMCallContext], GenerateLlm]`，测试覆盖为返回 Fake 的工厂（外层无参，避免 FastAPI 把 `context` 分析为 query 参数）。
- [x] 竞品别名：`ensure_project_tenant_access` 后读取项目租户，`biz_type=project` / `biz_id=str(project_id)`；工厂调用与生成同 try，`GenerateLlmNotConfiguredError → 50340`、`GenerateLlmError/ValueError → 50341`。
- [x] AI 归纳 / 素材删除重建：认领任务后（`stamp_tenant_fields` 已盖章）构造 `brand_kb_task` 上下文，`_execute_claimed_kb_rebuild` 传入 `failure_context`；失败任务置 `failed`。
- [x] 三个 API 文件与 `conftest.py` fake_llm 切换懒工厂覆盖。

### Task 5.4 回归

- [x] `pytest -q test_generate_llm.py test_competitor_alias_generate.py test_ai_summary_api.py test_material_api.py` 全 PASS（含此前配置缺失失败的素材删除用例，现由懒工厂修复）。

### Task 8（生成域部分）

- [x] `FEATURE_CHANGES.md` 新增 2026-08-10 条目（变更摘要 / 影响范围 / 验证方式）。
- [x] 本目录 `SPEC.md` / `PLAN.md` 与实现一致；监测侧 change-note 已记录迁移、查询 API 与配置。
- [x] 局部目录检查：主题含 SPEC/PLAN；`git diff --check` 无输出。

## 验收

1. 三类调用失败均产生带正确来源与租户上下文的审计记录；
2. `50340` / `50341`、任务 failed、素材状态与重试语义与改造前一致；
3. 日志写失败不影响业务；正文先脱敏后截断；
4. `backend/tests/geo_generate` 与 `backend/tests/geo_monitoring` 全量 PASS；
5. 文档齐全：本目录 SPEC/PLAN、`FEATURE_CHANGES.md`、监测 change-note、生命周期说明、`.env.example`。
