# AI 对话记录默认最新 Run Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (- [ ]) syntax for tracking.

**Goal:** 让 AI 对话记录主表接口默认只返回最新合格监测 Run，同时保留显式 Run 和兼容 Run 集合的时间筛选。

**Architecture:** 删除主表接口绕过统一范围解析的全历史分支。所有请求统一经 resolve_reader_scope() 选择 ObservationScope，再经现有缓存和 _build_conversation_questions_from_scope() 查询；不新建 SQL、schema 或平行筛选逻辑。

**Tech Stack:** Python、FastAPI、SQLAlchemy 2.0、Pydantic、pytest、CodeGraph、Redis analytics cache。

## Global Constraints

- 只改 GET /api/geo-monitoring/projects/{project_id}/conversation-questions；answers 和 export 的默认全历史语义不改。
- 复用 resolve_reader_scope() 的 latest snapshot、eligible Run、项目时区和 data_scope 行为；不得自行查询“最新 Run”。
- 不新增迁移、ORM / Pydantic 字段、配置、README、生命周期或部署变更。
- 使用有效 Observation fixture 做 Red-Green；不以已标记 skip 的旧 Answer / QueryTask 测试作为验证依据。
- 后端命令一律使用 backend\.venv\Scripts\python.exe。
- 源码变更后执行 codegraph status、codegraph sync、codegraph status；索引问题单独报告，不覆盖 pytest 结果。
- 功能分支只写 change-note；两个监测总文档仅在 test 或指定文档集成分支更新。
- 保留用户既有改动；未经用户显式授权，不暂存、提交、切换分支、推送或建 PR。

---

## File Structure

| File | Action | Responsibility |
| --- | --- | --- |
| backend/app/geo_monitoring/api/conversations.py | Modify | 统一主表请求的 scope 解析并修正 Query 描述。 |
| backend/tests/geo_monitoring/test_conversations_api.py | Modify | 添加默认 latest-run 和显式 Run 时间窗的有效 Observation 回归。 |
| docs/change-notes/2026-08-11-conversation-questions-default-latest-run.md | Create | 记录功能分支的接口、原型和测试影响。 |
| docs/API接口文档.md | Modify only on integration branch | 同步默认和期间范围契约。 |
| docs/原型功能_API映射整合精简版.md | Modify only on integration branch | 同步页面默认加载和日期筛选。 |
| docs/change-notes/_integration-log.md | Modify only on integration branch | 记录总文档同步。 |

## Task 1: Prove and Implement Main-List Scope Selection

**Files:**

- Modify: backend/tests/geo_monitoring/test_conversations_api.py，放在 test_conversation_observation_period_data_scope_and_export 相邻的 Observation 测试区。
- Modify: backend/app/geo_monitoring/api/conversations.py:73-146，函数 list_conversation_questions。

**Interfaces:**

- Consumes: resolve_reader_scope(db, project_id, run_id, start_at, end_at, prompt_ids, platform_codes, latest_snapshot)。省略最后一项时，它现有默认规则为“无 Run、无时间即 latest snapshot”。
- Produces: 既有 ConversationQuestionsOut；只改变其已有 run_id、data_scope 的默认值，mode 为 latest_run、compatible_cohort 或 single_run。

- [ ] **Step 1: 记录基线，并验证当前有效的期间用例**

Run:

    git branch --show-current
    git status --short
    backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_conversations_api.py -k conversation_observation_period_data_scope_and_export

Expected: 期间用例通过，断言两个窗口内 Run 的 compatible_cohort 结果；记录并保留已有工作区改动。

- [ ] **Step 2: 写出默认 latest-run 的失败测试**

在测试文件中使用现有 _get_conversation_rows()、_shutdown_t16_conv() 与 seed_observation_period_project。该 seed 有 June 窗外 Run、July 1 Run、July 2 Run，且 July 2 是最新合格 Run。

    def test_conversation_observation_default_uses_latest_eligible_run(
        client, session_factory
    ):
        from tests.geo_monitoring._task16_observation_seeds import (
            seed_observation_period_project as _seed_t16_period,
        )

        seeded = _seed_t16_period(session_factory)
        try:
            data = _get_conversation_rows(
                client, seeded["project_id"], page_size=50
            )

            assert data["run_id"] == seeded["run2_id"]
            assert data["data_scope"]["mode"] == "latest_run"
            assert data["data_scope"]["run_ids"] == [seeded["run2_id"]]
            assert data["total"] == 1
            assert [row["answer_id"] for row in data["items"]] == [
                seeded["run2_observation_id"]
            ]
            assert seeded["run1_observation_id"] not in {
                row["answer_id"] for row in data["items"]
            }
        finally:
            _shutdown_t16_conv()

- [ ] **Step 3: 运行测试，确认旧全历史路径失败**

Run:

    backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_conversations_api.py -k default_uses_latest_eligible_run

Expected before implementation: FAIL；无参数路径仍返回多条历史 Observation，且没有 latest_run scope。

- [ ] **Step 4: 增加显式 Run 的采集时间回归测试**

同一期间 seed 中所有 Observation 的 collected_at 为 2025-01-01，即使 Run 完成时间在 July 2026，也应被 July 时间窗排除。

    def test_conversation_observation_single_run_filters_collected_at(
        client, session_factory
    ):
        from tests.geo_monitoring._task16_observation_seeds import (
            seed_observation_period_project as _seed_t16_period,
        )

        seeded = _seed_t16_period(session_factory)
        try:
            data = _get_conversation_rows(
                client,
                seeded["project_id"],
                run_id=seeded["run1_id"],
                start_at="2026-07-01T00:00:00",
                end_at="2026-07-02T23:59:59",
                page_size=50,
            )

            assert data["run_id"] == seeded["run1_id"]
            assert data["data_scope"]["mode"] == "single_run"
            assert data["data_scope"]["run_ids"] == [seeded["run1_id"]]
            assert data["items"] == []
            assert data["total"] == 0
        finally:
            _shutdown_t16_conv()

- [ ] **Step 5: 增加空时间窗不得回退的回归测试**

使用同一期间 seed，增加以下测试；它必须证明无 Run 的时间查询在窗口中没有候选时返回空 scope，而不是回退到 July 2 的最新 Run。

    def test_conversation_observation_empty_period_does_not_fall_back(
        client, session_factory
    ):
        from tests.geo_monitoring._task16_observation_seeds import (
            seed_observation_period_project as _seed_t16_period,
        )

        seeded = _seed_t16_period(session_factory)
        try:
            data = _get_conversation_rows(
                client,
                seeded["project_id"],
                start_at="2026-08-01T00:00:00",
                end_at="2026-08-31T23:59:59",
                page_size=50,
            )

            assert data["run_id"] is None
            assert data["data_scope"]["mode"] == "compatible_cohort"
            assert data["data_scope"]["run_ids"] == []
            assert data["items"] == []
            assert data["total"] == 0
        finally:
            _shutdown_t16_conv()

- [ ] **Step 6: 先证明时间筛选的现有路径可用**

Run:

    backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_conversations_api.py -k "conversation_observation_period_data_scope_and_export or single_run_filters_collected_at or empty_period_does_not_fall_back"

Expected: PASS。期间用例保留无 Run 时的 compatible_cohort；显式 Run 用例证明范围按 Observation.collected_at 裁剪；空时间窗用例证明不会回退。因此本次无需重写时间筛选服务。

- [ ] **Step 7: 以最小路由改动接入统一 scope**

在 list_conversation_questions 中依次执行：

1. 将 run_id 描述替换为：指定运行 ID；不传且无时间范围时返回项目最新一条合格监测 Run 的对话记录。
2. 删除完整的“无 run_id、无时间 → _build_conversation_questions_from_scope(..., None, ...) → 立即返回”分支。
3. 保留唯一的 resolve_reader_scope() 调用，但删除 latest_snapshot=False，使其使用既有默认行为：

    project, scope, _data_scope = resolve_reader_scope(
        db,
        project_id=project_id,
        run_id=run_id,
        start_at=start_at,
        end_at=end_at,
        prompt_ids=prompt_ids,
        platform_codes=platform_codes,
    )

不得改动 cache 参数、builder lambda、request_start_at / request_end_at 转发、service builder、schema、answers 路由或 export 路由。

- [ ] **Step 8: 验证红绿循环和会话接口回归**

Run:

    backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_conversations_api.py -k "default_uses_latest_eligible_run or conversation_observation_period_data_scope_and_export or single_run_filters_collected_at or empty_period_does_not_fall_back"
    backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_conversations_api.py

Expected: 两条命令均 PASS；默认仅有 July 2 Observation，时间范围仍为兼容 Run 集合，显式 Run 的回答时间筛选不回归。

- [ ] **Step 9: 同步 CodeGraph**

Run:

    codegraph status
    codegraph sync
    codegraph status

Expected: 最后状态显示索引已同步。若失败，保留 pytest 通过证据并单独报告。

## Task 2: Add the Feature-Branch Change-Note

**Files:**

- Create: docs/change-notes/2026-08-11-conversation-questions-default-latest-run.md.

**Interfaces:**

- Consumes: Task 1 验证后的 API 行为。
- Produces: 供总文档集成使用的监测侧 change-note。

- [ ] **Step 1: 创建变更记录**

创建包含以下明确事实的文档：

    # AI 对话记录默认最新 Run

    ## 契约变化

    GET /projects/{project_id}/conversation-questions 不传 run_id、start_at、end_at 时，从全历史有效回答改为最新合格监测 Run 的有效 Observation 回答。顶层 data.run_id 为该 Run，data.data_scope.mode=latest_run。

    ## 时间筛选

    - 不传 run_id、传任一时间边界：按项目时区选择窗口内兼容合格 Run，data_scope.mode=compatible_cohort；无命中返回空结果且不回退。
    - 传 run_id：固定该 Run，按 Observation.collected_at 裁剪回答，data_scope.mode=single_run。

    ## 原型影响

    AI 对话记录页默认只展示最新批次；前端读取 data_scope，并用行内 items[].run_id 请求详情以保持同一批次。

    ## 测试

    记录 Task 1 实际执行的 pytest 命令及 PASS / FAIL 结果。

    ## 其他影响

    answers 与 export 默认语义不变；无数据库迁移、配置、README、生命周期和部署影响。

不能把未执行命令记为通过。

- [ ] **Step 2: 检查功能分支文档范围**

Run:

    git diff --check
    git status --short

Expected: 无空白错误；仅出现路由、会话 API 测试、新 change-note，以及 Task 1 记录的用户既有改动。

## Task 3: Integrate Monitoring Total Documents

**Execution gate:** 仅在功能合入 test 后，或用户指定文档集成分支时执行；普通功能分支不得提前做此任务。

**Files:**

- Modify: docs/API接口文档.md §16。
- Modify: docs/原型功能_API映射整合精简版.md 的 AI 对话记录交互。
- Modify: docs/change-notes/_integration-log.md。

**Interfaces:**

- Consumes: 已合入代码与 Task 2 change-note。
- Produces: 与已发布接口一致的总文档。

- [ ] **Step 1: 修正 API 总文档的范围表**

将 §16 的两个分流行替换为：

    | 无 run_id 且无 start_at/end_at | **最新单 Run**：仅列项目最新合格 Run 的有效平台回答 | 该 Run | 附，mode=latest_run |
    | 无 run_id 但有时间范围 | **compatible_cohort 期间**：在所选兼容 Run 集合上列回答 | anchor Run | 附 |

同时把 run_id 入参说明改为“无 Run、无时间返回最新合格 Run”；把 start_at / end_at 说明改为“任一边界按项目时区选择窗口内兼容 Run 集合，而非全历史回答按采集时间过滤”。保留显式 run_id 时按 Observation.collected_at 裁剪的说明。

- [ ] **Step 2: 修正原型映射的页面交互**

在 AI 对话记录的默认进入页说明中加入：

    默认调用 GET /conversation-questions，仅展示项目最新合格监测 Run；响应 data_scope.mode=latest_run 和顶层 run_id 标识该批次。

将日期范围表述中的 daily_latest 改为 compatible_cohort，并保留“详情请求显式带主表行 run_id”的说明。

- [ ] **Step 3: 写入集成日志并校验**

向 _integration-log.md 追加：

    | 2026-08-11 | 2026-08-11-conversation-questions-default-latest-run | docs/change-notes/2026-08-11-conversation-questions-default-latest-run.md | docs/API接口文档.md；docs/原型功能_API映射整合精简版.md | 同步 AI 对话记录默认范围为最新合格 Run、无 Run 时间范围为 compatible_cohort、data_scope / run_id 与详情跳转口径 |

Run:

    git diff --check
    rg -n "conversation-questions|latest_run|compatible_cohort" docs\API接口文档.md docs\原型功能_API映射整合精简版.md docs\change-notes\_integration-log.md

Expected: 无格式错误，且三份文档均出现正确的 latest-run 与 compatible-cohort 契约。

## Task 4: Final Verification and Handoff

**Files:**

- Verify: Task 1 和 Task 2 的全部改动；只有在 Task 3 gate 满足时才包含总文档改动。

**Interfaces:**

- Consumes: 路由、Observation 回归测试和 change-note。
- Produces: 可交付的测试与范围证据。

- [ ] **Step 1: 运行所需专项验证**

Run:

    backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_conversations_api.py
    backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_analytics_cache.py

Expected: 均 PASS。缓存专项确认主表仍经 shared scope builder，而非公共 API wrapper。

- [ ] **Step 2: 审核最终差异和工作树**

Run:

    git diff --check
    git status --short
    git diff -- backend/app/geo_monitoring/api/conversations.py backend/tests/geo_monitoring/test_conversations_api.py docs/change-notes/2026-08-11-conversation-questions-default-latest-run.md

Expected: 无空白问题、敏感信息或乱码；无计划外文件变更；清楚报告 Task 3 是否仍等待集成分支。

- [ ] **Step 3: 交付而不执行未授权 Git 写操作**

报告实际 pytest、CodeGraph、文档验证结果，说明默认结果集的破坏性变化与前端应使用 data_scope / 行内 run_id 的要求。除非用户在审阅 diff 后明确要求，否则不暂存或提交。
