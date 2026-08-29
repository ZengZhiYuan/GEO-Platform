# 监测设置语义差异化保存与历史 Run 兼容迁移 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 让 `PUT /projects/{project_id}/monitor-setup` 只持久化真实语义变化，并通过一次性迁移使符合当前 active PromptSet 版本的旧 `legacy:*` Run 在不放宽运行时兼容规则的前提下恢复多日统计覆盖。

**Architecture:** 保存链路改为“锁定项目后读取规范化现状 → 构造无副作用候选快照 → 计算差异 → 按差异定向写入”。历史数据适配独立为 `geo_monitoring_0057`，仅把 active 项目中可进入数据大盘、PromptSet 版本匹配的 `legacy:*` Run 的目标范围版本校准为项目已存在的 `tsv_*`；`ObservationScope` 的五轴兼容判断保持原样。

**Tech Stack:** Python 3、FastAPI、SQLAlchemy 2.0、Alembic、PostgreSQL、SQLite 测试库、pytest、React/TypeScript（仅完成调用方审计；当前仓库不存在数据大盘接口调用代码）。

**Spec:** `docs/superpowers/specs/2026-08-29-monitor-setup-semantic-diff-design.md`

## Global Constraints

- 后端是配置语义比较的唯一事实源；前端本地比较不得决定是否写库。
- 竞品、竞品别名、启停、恢复和删除不得改变 active PromptSet、定义指纹、Prompt 行或 `target_scope_version`。
- 目标品牌、平台、核心词或问题的语义变化仍必须创建一个新 PromptSet；历史 Prompt 与 Observation 不得原地改写。
- 未传 `prompt_ids` 始终表示不按 Prompt 过滤；显式问题筛选不得自动映射到历史 Prompt ID。
- 不修改 `ObservationScope._is_version_compatible()`；采集来源、归一化版本和指标版本继续作为严格兼容轴。
- `geo_monitoring_0057` 的 `down_revision` 必须为当前 head `geo_monitoring_0056`，不新增数据库表或列。
- 迁移只处理 active、未删除项目中状态完整的 `legacy:*` Run，且只更新 `geo_monitor_run.target_scope_version`；不修改其他 Run 快照或项目配置。
- 若存在可用 legacy Run 的项目没有唯一 active PromptSet、其版本号为空、或项目目标范围不是 `tsv_*`，迁移必须在任何更新前整体失败并回滚。
- 所有 Python、pytest 与 Alembic 命令使用 `backend\.venv\Scripts\` 下的可执行文件；连接配置只取 `.env` 的 `DATABASE_URL`，不得输出凭证。
- 不创建、切换、提交或推送 Git 分支；保留用户已有改动。实现完成后必须运行 CodeGraph 同步。

---

## File Structure

| 文件 | 责任 |
| --- | --- |
| `backend/app/geo_monitoring/services/monitor_setup.py` | 构造当前 / 候选配置快照，计算语义差异，仅对实际变化调用既有品牌、竞品、核心词、PromptSet、项目字段和调度写入逻辑。 |
| `backend/app/geo_monitoring/services/project_configuration.py` | 继续作为定义指纹和目标范围版本的单一计算来源；只在需要补充纯规范化辅助函数时修改。 |
| `backend/tests/geo_monitoring/test_monitor_setup.py` | 验证全量重复保存和竞品单独变更不会产生无意义更新或 PromptSet / 目标范围滚动，并锁定真实定义变化的回归行为。 |
| `backend/tests/geo_monitoring/test_dashboard_api.py` | 锁定默认省略 `prompt_ids` 时按 Run cohort 读取历史 Observation、显式 Prompt 筛选仍严格生效的 API 契约。 |
| `backend/alembic/versions/20260829_0057_geo_monitoring_history_target_scope_rebaseline.py` | 一次性、幂等、可审计的旧 Run 目标范围重基线迁移；不导入运行时服务。 |
| `backend/tests/geo_monitoring/test_history_target_scope_rebaseline_migration.py` | 在 SQLite 在线迁移中验证 `0057` 的候选、预检、原子性、幂等性及不自动降级。 |
| `docs/change-notes/monitor-setup-semantic-diff-history-run-rebaseline.md` | 记录保存行为、历史数据适配、数据大盘筛选契约、测试和生产发布影响。 |
| `docs/superpowers/specs/2026-08-29-monitor-setup-semantic-diff-design.md` | 已确认设计；实施中仅在发现与代码事实矛盾时做最小修订。 |

## Task 1: 建立保存无副作用与竞品隔离的回归基线

**Files:**

- Modify: `backend/tests/geo_monitoring/test_monitor_setup.py:747-1519`
- Modify: `backend/tests/geo_monitoring/test_dashboard_api.py:1905-2468`

**Interfaces:**

- Consumes: 既有 `_full_setup_payload()`、`_save_setup()`、`_seed_setup_platforms()`、`_load_prompt_set_count()` 测试辅助函数。
- Produces: `_configuration_audit_snapshot(session_factory, project_id) -> dict[str, object]`，其中包含项目、目标品牌与别名、核心词、active PromptSet、Prompt 的主键和 `updated_at`，以及项目 `target_scope_version`。
- Produces: API 回归：省略 `prompt_ids` 时不按当前 active PromptSet 的 Prompt 主键过滤历史 Observation；显式 `prompt_ids` 时仍只返回该筛选范围。
- Consumes later: Task 2 必须使本任务的 no-op 与 competitor-only 测试通过。

- [ ] **Step 1: 写重复保存和仅删除竞品的失败测试**

在 `test_monitor_setup.py` 的保存行为测试区新增如下测试与快照辅助函数。快照必须同时包含 active 与软删除行的删除状态和审计时间，避免实现通过重建行掩盖无意义更新。

```python
def _configuration_audit_snapshot(session_factory, project_id: int) -> dict[str, object]:
    with session_factory() as db:
        project = db.get(MonitorProject, project_id)
        target = _load_target_brand(db, project_id)
        active = _load_active_prompt_set(db, project_id)
        return {
            "project": (project.updated_at, tuple(project.default_platform_codes), project.target_scope_version),
            "target": (target.id, target.updated_at, target.brand_name, target.official_domain),
            "aliases": _load_brand_alias_audit_rows(db, target.id),
            "keywords": _load_keyword_audit_rows(db, project_id),
            "active_prompt_set": (active.id, active.version_no, active.definition_fingerprint, active.updated_at),
            "prompts": _load_prompt_audit_rows(db, active.id),
            "competitors": _load_competitor_audit_rows(db, project_id),
        }


def test_save_monitor_setup_identical_payload_is_persistent_noop(
    client, project_id, session_factory
):
    _seed_setup_platforms(session_factory)
    payload = _full_setup_payload()
    assert _save_setup(client, project_id, payload)["code"] == 0
    before = _configuration_audit_snapshot(session_factory, project_id)

    assert _save_setup(client, project_id, payload)["code"] == 0

    assert _configuration_audit_snapshot(session_factory, project_id) == before


def test_save_monitor_setup_competitor_delete_preserves_definition_and_target_scope(
    client, project_id, session_factory
):
    _seed_setup_platforms(session_factory)
    assert _save_setup(client, project_id, _full_setup_payload())["code"] == 0
    before = _configuration_audit_snapshot(session_factory, project_id)

    result = _save_setup(client, project_id, _full_setup_payload(competitors=[]))

    assert result["code"] == 0
    after = _configuration_audit_snapshot(session_factory, project_id)
    assert after["active_prompt_set"] == before["active_prompt_set"]
    assert after["prompts"] == before["prompts"]
    assert after["project"] == before["project"]
    assert after["target"] == before["target"]
    assert after["aliases"] == before["aliases"]
    assert after["keywords"] == before["keywords"]
    assert _active_competitor_names(after["competitors"]) == []
    assert _deleted_competitor_names(after["competitors"]) == ["竞品A"]
```

快照中的项目 `updated_at`、目标品牌 `updated_at`、活跃 PromptSet 与 Prompt 行必须精确相等；竞品删除允许且只允许对应竞品和必要竞品别名的生命周期字段变化。保留既有 `test_save_monitor_setup_question_change_rolls_version`、`test_save_monitor_setup_platform_change_rolls_version`、`test_save_monitor_setup_brand_change_rolls_version` 和 `test_save_monitor_setup_core_keyword_change_rolls_version`，作为“真实定义变化仍换版”的回归基线。

- [ ] **Step 2: 运行 no-op / competitor-only 测试，确认旧实现存在无效写入**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_monitor_setup.py -k "identical_payload_is_persistent_noop or competitor_delete_preserves_definition"
```

Expected: FAIL。当前 `persist_monitor_setup()` 会无条件调用 `_upsert_target_brand()`、`_replace_competitors()`、`_replace_core_keywords()`、`sync_target_scope_version()` 并赋值项目采集字段，因此至少目标品牌、别名、核心词或项目审计时间会变化。

- [ ] **Step 3: 写默认 Prompt 筛选的 API 契约测试并审计前端调用方**

在 `test_dashboard_api.py` 以两个 PromptSet 与两个 Run 构造场景：当前 active PromptSet 使用新的 Prompt ID，较早 Run 仍关联旧 Prompt ID；两条 Run 的其他五轴版本保持一致。新增测试：

```python
def test_dashboard_overview_without_prompt_ids_reads_compatible_historical_prompts(
    client, compatible_versioned_runs
):
    response = client.get(
        f"/api/geo-monitoring/projects/{compatible_versioned_runs.project_id}/dashboard/overview",
        params={"start_at": compatible_versioned_runs.start_at, "end_at": compatible_versioned_runs.end_at},
    )

    assert response.status_code == 200
    scope = response.json()["data"]["data_scope"]
    assert scope["run_ids"] == compatible_versioned_runs.all_run_ids
    assert response.json()["data"]["kpis"]["valid_answer_count"] > 0


def test_dashboard_overview_explicit_prompt_ids_stays_strict(
    client, compatible_versioned_runs
):
    response = client.get(
        f"/api/geo-monitoring/projects/{compatible_versioned_runs.project_id}/dashboard/overview",
        params=[("prompt_ids", compatible_versioned_runs.current_prompt_id)],
    )

    assert response.status_code == 200
    assert response.json()["data"]["kpis"]["valid_answer_count"] == 0
```

执行 `rg -n --glob '*.ts' --glob '*.tsx' "dashboard/overview|DashboardOverview" frontend`，记录当前仓库没有该 API 调用方；因此本任务不创建前端页面或 API 客户端。后续接入数据大盘页面时，调用方必须在用户未选择问题时省略 `prompt_ids`，而非传 active PromptSet 的全部 Prompt ID。

- [ ] **Step 4: 运行数据大盘契约测试并记录其性质**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_dashboard_api.py -k "without_prompt_ids_reads_compatible_historical_prompts or explicit_prompt_ids_stays_strict"
```

Expected: PASS。该测试锁定现有 API 已支持的省略筛选语义，不以人为制造失败为目标；若失败，先按 `ObservationScope`、API query 参数归一化和 Observation 的 Prompt ID 关联顺序定位，不在本任务中放宽筛选语义。

- [ ] **Step 5: 检查测试变更，不提交**

Run:

```powershell
git diff --check -- backend/tests/geo_monitoring/test_monitor_setup.py backend/tests/geo_monitoring/test_dashboard_api.py
```

Expected: 无输出。确认新增测试没有依赖真实 PostgreSQL、外部平台或系统时间偶然值。

## Task 2: 将监测设置保存重构为“语义计划 → 定向应用”

**Files:**

- Modify: `backend/app/geo_monitoring/services/monitor_setup.py:55-657`
- Modify: `backend/app/geo_monitoring/services/project_configuration.py:40-360`（仅在复用现有纯规范化函数不足时）
- Modify: `backend/tests/geo_monitoring/test_monitor_setup.py:747-1519`

**Interfaces:**

- Produces: `MonitorSetupCandidate`，一个内部不可变候选值对象，至少包含规范化后的目标品牌、目标别名语义、竞品集合、核心词集合、问题集合、平台集合、采集开关、调度集合、定义指纹与候选目标范围版本。
- Produces: `MonitorSetupDiff`，含 `definition_changed`、`target_scope_changed`、`target_changed`、`competitors_changed`、`core_keywords_changed`、`questions_changed`、`platforms_changed`、`collection_options_changed`、`schedules_changed` 和 `cache_invalidation_required`。
- Produces: `PersistMonitorSetupResult(prompt_set: PromptSet, changed_vs_active: bool, cache_invalidation_required: bool)`；`save_monitor_setup()` 只在该标志为真时调用 `invalidate_project_scope_cache(project_id)`。
- Preserves: `save_monitor_setup(db, project_id, payload) -> dict`、API 路由、响应形状、项目行锁、异常回滚和现有 PromptSet 版本生成规则。

- [ ] **Step 1: 以纯函数形式写候选 / 差异单元测试**

在 `test_monitor_setup.py` 新增最小的服务层测试，直接覆盖待增加的内部纯函数。将当前数据库状态和请求分别转换为规范化值，不以输入 JSON 的字段顺序、主键或审计字段参与比较。

```python
def test_monitor_setup_diff_marks_competitor_only_change_without_definition_roll(db, seeded_setup):
    state = _load_monitor_setup_state(db, seeded_setup.project_id)
    candidate = _build_monitor_setup_candidate(
        db, state.project, MonitorSetupSave.model_validate(
            _full_setup_payload(competitors=[])
        )
    )

    diff = _diff_monitor_setup(state, candidate)

    assert diff.competitors_changed is True
    assert diff.definition_changed is False
    assert diff.target_scope_changed is False
    assert diff.cache_invalidation_required is True


def test_monitor_setup_diff_normalizes_equivalent_definition_values(db, seeded_setup):
    state = _load_monitor_setup_state(db, seeded_setup.project_id)
    candidate = _build_monitor_setup_candidate(
        db, state.project, MonitorSetupSave.model_validate(
            _full_setup_payload(
                selected_platform_codes=["molizhishu_deepseek_web", "molizhishu_deepseek_web"],
                ai_questions=list(reversed(_full_setup_payload()["ai_questions"])),
            )
        )
    )

    diff = _diff_monitor_setup(state, candidate)

    assert diff.definition_changed is False
    assert diff.platforms_changed is False
    assert diff.questions_changed is False
```

增加目标品牌标准名或启用别名变化的断言：`target_scope_changed` 与 `definition_changed` 同时为真。增加核心词、问题、平台变化的断言：各自变化必然使 `definition_changed=True`。不要把竞品输入放进 `compute_definition_fingerprint()` 的参数或断言。

- [ ] **Step 2: 运行候选 / 差异测试，确认函数尚不存在**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_monitor_setup.py -k "monitor_setup_diff_marks or monitor_setup_diff_normalizes"
```

Expected: FAIL，原因是 `MonitorSetupCandidate`、现状加载或差异函数尚未实现。若名称已经由并行的用户改动占用，先保留其职责并在测试、实现与本计划中统一改为该实际名称，不创建平行实现。

- [ ] **Step 3: 实现只读计划阶段和差异对象**

在 `monitor_setup.py` 的 `PersistMonitorSetupResult` 附近定义不可变状态、候选和差异类型；这些类型不进入 Pydantic API schema。实现下列内部边界：

```python
def _load_monitor_setup_state(db: Session, project_id: int) -> MonitorSetupState: ...

def _build_monitor_setup_candidate(
    db: Session, project: MonitorProject, payload: MonitorSetupSave
) -> MonitorSetupCandidate: ...

def _diff_monitor_setup(
    state: MonitorSetupState, candidate: MonitorSetupCandidate
) -> MonitorSetupDiff: ...
```

`_build_monitor_setup_candidate()` 必须在锁已经由 `save_monitor_setup()` / `lock_project_configuration()` 持有时完成以下工作，但不得创建、软删、恢复或赋值 ORM 行：校验平台；调用 `normalize_platform_toggle_maps()`；读取目标品牌、所有竞品（含软删与 disabled）、核心词、active PromptSet 及 Prompt、目标别名、调度；解析 `ai_questions`；构造 `TargetBrandDefinition`、`CoreKeywordDefinition`、`PromptDefinitionQuestion`；调用现有 `compute_definition_fingerprint()` 与 `compute_target_scope_version()`。

比较规则必须使用规范化的业务键：平台集合排序去重、可选字符串由现有 `_clean_optional()` 等价规则处理、问题按 `(sort_order, prompt_code)`、核心词按规范化 keyword、目标别名按已启用匹配语义、竞品按既有 ID 或规范化名称。`MonitorSetupDiff` 在构造后验证下列不变量，违反时抛出代码错误而不是继续写库：

```python
assert not diff.target_scope_changed or diff.definition_changed
assert not diff.core_keywords_changed or diff.definition_changed
assert not diff.questions_changed or diff.definition_changed
assert not diff.platforms_changed or diff.definition_changed
```

一次请求可以同时修改竞品和定义，因此不得断言 `competitors_changed` 与 `definition_changed` 互斥。仅竞品变化的诊断应以 `competitor_only = competitors_changed and not any_definition_input_changed` 表达；该情形才要求 active PromptSet 与目标范围版本不变。

- [ ] **Step 4: 按差异最小化应用写入并修正缓存失效时机**

将 `persist_monitor_setup()` 改为先构造 `state`、`candidate`、`diff`，再只对相应标志为真的实体调用既有生命周期逻辑。使用一个私有辅助函数阻止相等赋值：

```python
def _assign_if_changed(instance: object, attribute: str, value: object) -> bool:
    if getattr(instance, attribute) == value:
        return False
    setattr(instance, attribute, value)
    return True
```

应用顺序必须如下，且每步的调用条件固定：

1. `target_changed` 时更新 / 新建目标品牌及其别名；否则不调用 `_upsert_target_brand()` 或别名同步；
2. `competitors_changed` 时调用竞品状态机；否则不调用 `_replace_competitors()`；
3. `core_keywords_changed` 时同步核心词；否则不调用 `_replace_core_keywords()`；
4. `platforms_changed` 与 `collection_options_changed` 时才用 `_assign_if_changed()` 更新项目字段；
5. `schedules_changed` 时才调用 `reconcile_project_schedules()`；保持“缺省或空频率不修改调度”的既有契约；
6. `target_scope_changed` 时才 `sync_target_scope_version()`，并断言其结果与候选 `tsv_*` 一致；
7. `definition_changed` 时调用 `activate_prompt_definition_if_changed()`；否则直接复用计划阶段读取的 active PromptSet，绝不新建 Prompt 行；
8. 只有 `diff.cache_invalidation_required` 为真，才令 `save_monitor_setup()` 在成功提交后失效 analytics cache。完全 no-op 不失效缓存。

保留 `save_monitor_setup()` 的 `try/commit/rollback` 边界；不得在数据库长事务中调用外部平台、Redis 或 LLM。若 `definition_changed=True` 但请求未给出完整问题集，继续抛现有 `40022`，并保证计划阶段零写入。

- [ ] **Step 5: 运行保存链路回归测试**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_monitor_setup.py -k "identical_payload_is_persistent_noop or competitor_delete_preserves_definition or monitor_setup_diff or save_monitor_setup_question_change_rolls_version or save_monitor_setup_platform_change_rolls_version or save_monitor_setup_brand_change_rolls_version or save_monitor_setup_core_keyword_change_rolls_version or toggle_only_does_not_roll_version or 501_questions_idempotent"
```

Expected: PASS。重复保存完全无持久化变化；仅竞品删除只改竞品生命周期；真实定义变化仍生成一次新 PromptSet；采集开关与调度变化不滚动 PromptSet。

## Task 3: 添加 `0057` 历史 Run 目标范围重基线迁移

**Files:**

- Create: `backend/alembic/versions/20260829_0057_geo_monitoring_history_target_scope_rebaseline.py`
- Create: `backend/tests/geo_monitoring/test_history_target_scope_rebaseline_migration.py`
- Verify: `backend/alembic/versions/20260827_0056-geo_monitoring_0056_competitor_lifecycle_metric_scope.py:1-720`

**Interfaces:**

- Produces: Alembic revision `geo_monitoring_0057`，`down_revision = "geo_monitoring_0056"`。
- Produces: `upgrade()`，在不改结构的前提下预检并更新符合条件的 Run；`downgrade()` 永远抛出要求从备份恢复的 `RuntimeError`。
- Preserves: `geo_monitoring_0056` 对历史 Run 写入 `legacy:*` 的行为、`MonitorRun` 的其他版本轴以及所有运行时服务。
- Consumes later: Task 4 的生产验证以 `data_scope.run_ids` 和 `excluded_incompatible_run_count` 确认迁移效果。

- [ ] **Step 1: 写 SQLite 在线迁移失败测试**

新建 `test_history_target_scope_rebaseline_migration.py`，沿用 `test_competitor_scope_migration_contract.py` 的 `importlib.util`、`MigrationContext` 与 `Operations.context()` 模式，但从当前 ORM `Base.metadata` 创建最小的 `geo_monitor_project`、`geo_prompt_set`、`geo_monitor_run` 表集。定义 `_load_migration()` 和 `_upgrade_with_context(migration, conn)`，然后写入以下测试：

```python
def test_upgrade_rebases_only_matching_eligible_legacy_runs_across_active_projects(engine):
    _seed_project(engine, project_id=1, status="active", target_scope_version="tsv_current_1")
    _seed_active_prompt_set(engine, project_id=1, version_no="setup-current")
    eligible = _seed_run(engine, project_id=1, prompt_set_version="setup-current", target_scope_version="legacy:bs-1")
    wrong_prompt = _seed_run(engine, project_id=1, prompt_set_version="setup-old", target_scope_version="legacy:bs-2")
    current_tsv = _seed_run(engine, project_id=1, prompt_set_version="setup-current", target_scope_version="tsv_previous")
    incomplete = _seed_run(engine, project_id=1, prompt_set_version="setup-current", target_scope_version="legacy:bs-3", fact_integrity_status="failed")
    _seed_project(engine, project_id=2, status="disabled", target_scope_version="tsv_current_2")
    disabled_project_run = _seed_run(engine, project_id=2, prompt_set_version="setup-current", target_scope_version="legacy:bs-4")

    _run_upgrade(engine)

    assert _run_target_scope(engine, eligible) == "tsv_current_1"
    assert _run_target_scope(engine, wrong_prompt) == "legacy:bs-2"
    assert _run_target_scope(engine, current_tsv) == "tsv_previous"
    assert _run_target_scope(engine, incomplete) == "legacy:bs-3"
    assert _run_target_scope(engine, disabled_project_run) == "legacy:bs-4"


def test_upgrade_preflight_failure_rolls_back_every_project(engine):
    valid_run = _seed_valid_legacy_candidate(engine, project_id=1, target_scope_version="tsv_1")
    _seed_project(engine, project_id=2, status="active", target_scope_version="tsv_2")
    _seed_active_prompt_set(engine, project_id=2, version_no="duplicate-a")
    _seed_active_prompt_set(engine, project_id=2, version_no="duplicate-b")
    _seed_valid_legacy_candidate(engine, project_id=2, target_scope_version="legacy:bs-2")

    with pytest.raises(RuntimeError, match="exactly one active PromptSet"):
        _run_upgrade(engine)

    assert _run_target_scope(engine, valid_run) == "legacy:bs-1"
```

`_seed_run()` 默认设置 `status`、`analysis_status` 为 `completed`，`fact_integrity_status` 为 `passed`，`completed_at` 非空，且 `fact_schema_version`、`normalization_version`、`metric_version` 非空，以匹配 `ObservationScope._is_candidate_eligible()`。另加“项目 `target_scope_version` 不以 `tsv_` 开头”导致升级失败、“二次执行不再更新”以及 `downgrade()` 拒绝的测试。

- [ ] **Step 2: 运行迁移测试，确认 revision 尚不存在**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_history_target_scope_rebaseline_migration.py
```

Expected: FAIL，原因是 `20260829_0057_geo_monitoring_history_target_scope_rebaseline.py` 尚不存在，或尚未实现 `upgrade()` / 预检。

- [ ] **Step 3: 实现跨方言在线预检和幂等更新**

创建 revision 文件，顶层只导入 `sqlalchemy as sa`、`alembic.op`、标准库类型；禁止 `from app.geo_monitoring...`。迁移结构固定如下：

```python
revision = "geo_monitoring_0057"
down_revision = "geo_monitoring_0056"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_context().as_sql:
        _emit_postgresql_offline_sql()
        return
    bind = op.get_bind()
    candidates = _load_legacy_candidate_projects(bind)
    _preflight_candidate_projects(bind, candidates)
    updated_by_project = _rebase_legacy_run_target_scopes(bind, candidates)
    _write_migration_summary(updated_by_project)


def downgrade() -> None:
    raise RuntimeError(
        "geo_monitoring_0057 changes historical target scope values; "
        "restore the pre-release database backup to roll back"
    )
```

`_load_legacy_candidate_projects()` 只返回下列项目的 ID：项目 `status='active'`、`is_deleted=false`，且存在 `target_scope_version LIKE 'legacy:%'` 的 Run；Run 还必须满足当前 `_is_candidate_eligible()` 的等价 SQL 条件，即未删除、运行和分析终态、完整性 `passed`、已完成、`fact_schema_version` / `normalization_version` / `metric_version` 非空。不得用创建日期、Run ID 或生产部署时间识别旧数据。

预检对每一个候选项目执行以下判断，并在汇总所有失败后抛出一个不含品牌名、Prompt 或连接信息的 `RuntimeError`：

```text
active PromptSet（status=active 且 is_deleted=false）数量 == 1
active PromptSet.version_no 非空
geo_monitor_project.target_scope_version LIKE 'tsv_%'
```

仅在预检完全通过后执行单条按项目关联的更新；更新 WHERE 必须同时包含 active 项目、Run 的完整性候选条件、`r.target_scope_version LIKE 'legacy:%'`、`r.prompt_set_version = active_prompt_set.version_no` 以及 `p.target_scope_version LIKE 'tsv_%'`。更新的唯一 SET 子句为：

```sql
SET target_scope_version = project.target_scope_version
```

更新后按 `rowcount` 聚合并通过 Alembic `config.print_stdout()` 输出项目 ID 和更新数；不输出业务文本或凭证。始终保留 `legacy:%` 谓词，保证重试或重复执行的更新数为零。迁移不得更新没有匹配当前 active PromptSet 版本的历史 Run，即使其为 `legacy:*`。

在线 SQLite 使用相关子查询或方言分支实现相同语义；PostgreSQL 可以使用 `UPDATE ... FROM`。离线模式只支持 PostgreSQL：输出包含相同预检的 `DO $$ ... $$` 块和同一更新条件的 SQL；其他离线方言抛出清晰的 `RuntimeError`。离线生成脚本不等价于已执行迁移。

- [ ] **Step 4: 运行迁移契约与 SQL 生成验证**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_history_target_scope_rebaseline_migration.py backend\tests\geo_monitoring\test_competitor_scope_migration_contract.py
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini heads
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini upgrade head --sql
```

Expected: 两个迁移契约测试 PASS；heads 只显示 `geo_monitoring_0057 (head)`；离线输出包含 `geo_monitoring_0057`、预检和仅更新 `geo_monitor_run.target_scope_version` 的 SQL，且不连接或打印生产凭证。

- [ ] **Step 5: 检查迁移安全边界，不提交**

Run:

```powershell
rg -n "from app\.geo_monitoring|target_scope_version|prompt_set_version|legacy:|downgrade" backend\alembic\versions\20260829_0057_geo_monitoring_history_target_scope_rebaseline.py backend\tests\geo_monitoring\test_history_target_scope_rebaseline_migration.py
git diff --check -- backend/alembic/versions/20260829_0057_geo_monitoring_history_target_scope_rebaseline.py backend/tests/geo_monitoring/test_history_target_scope_rebaseline_migration.py
```

Expected: migration 文件不导入运行时监测服务；每个更新路径同时可见 `legacy:`、`prompt_set_version` 与 `target_scope_version` 的约束；无空白错误。

## Task 4: 集成变更记录、发布门禁与全量验证

**Files:**

- Create: `docs/change-notes/monitor-setup-semantic-diff-history-run-rebaseline.md`
- Modify: `docs/superpowers/specs/2026-08-29-monitor-setup-semantic-diff-design.md`（仅实现事实与设计不一致时）
- Verify: `backend/app/geo_monitoring/services/observation_scope.py:135-244, 434-444`
- Verify: `backend/app/geo_monitoring/api/dashboard.py:35-58`

**Interfaces:**

- Documents: `PUT monitor-setup` 的语义 no-op、竞品隔离、历史 `legacy:*` Run 适配范围和数据大盘未传 / 显式传 `prompt_ids` 的含义。
- Documents: 无新增 API path、无 Pydantic schema 变更、无新增环境变量；生产升级需要数据库备份、在线 Alembic 执行和多日数据大盘验证。
- Preserves: `docs/API接口文档.md` 与 `docs/原型功能_API映射整合精简版.md` 不在功能分支直接修改；由集成分支依据 change-note 同步。

- [ ] **Step 1: 创建监测侧 change-note**

创建 `docs/change-notes/monitor-setup-semantic-diff-history-run-rebaseline.md`，使用以下固定章节：

```markdown
# 监测设置语义保存与历史 Run 目标范围适配

## 契约与行为

`PUT /api/geo-monitoring/projects/{project_id}/monitor-setup` 的请求与响应保持不变。
相同规范化配置不再产生无意义写入；仅竞品变化不会滚动 PromptSet 或目标范围版本。

## 历史数据迁移

`geo_monitoring_0057` 只校准 active 项目中、可进入数据大盘、PromptSet 版本等于当前 active 版本的 `legacy:*` Run。
迁移不放宽运行时版本兼容判定，也不修改 Prompt、Observation 或其他 Run 版本轴。

## 原型与前端影响

未选择问题时调用方必须省略 `prompt_ids`；显式问题筛选保持严格。当前仓库无数据大盘 API 调用方，未新增前端源文件。

## 验证与发布

生产前备份数据库，在脱敏副本核对迁移候选数；在线升级后验证 7 天与 30 天的 `data_scope.run_ids`、不兼容排除数和跨版本隔离。
```

补充实际执行的测试命令与结果、生命周期影响（无任务创建路径变化）、README / 配置影响（无新增配置）。不得写入 `.env` 内容、连接串、账号或 token。

- [ ] **Step 2: 执行后端专项和关联回归**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_monitor_setup.py backend\tests\geo_monitoring\test_dashboard_api.py backend\tests\geo_monitoring\test_project_configuration.py backend\tests\geo_monitoring\test_history_target_scope_rebaseline_migration.py backend\tests\geo_monitoring\test_competitor_scope_migration_contract.py
```

Expected: PASS。覆盖保存 no-op、竞品生命周期隔离、真实定义换版、大盘 Prompt 筛选、目标范围纯函数、`0056` / `0057` 迁移契约与回滚拒绝。

- [ ] **Step 3: 执行监测域回归与迁移结构检查**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini heads
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini upgrade head --sql
```

Expected: 监测域回归 PASS；head 是 `geo_monitoring_0057`；离线 SQL 可审阅且无 `DROP TABLE`、`DELETE FROM` 或对 `geo_observation`、`geo_prompt`、`prompt_set_version` 的写入。

- [ ] **Step 4: 进行生产部署前的只读预检和上线后验收**

在取得生产变更窗口和数据库备份确认后，使用 `.env` 的 `DATABASE_URL` 在**脱敏副本**执行在线迁移预检，记录每项目候选与更新计数。生产实际执行顺序固定为：备份 → 停止写入或保持应用未启动 → `alembic upgrade head`（先 `0056`、后 `0057`）→ 启动应用。

上线后只读检查必须针对至少一个有迁移候选的项目验证：

```sql
SELECT id, prompt_set_version, target_scope_version, collection_source,
       normalization_version, metric_version, completed_at
FROM geo_monitor_run
WHERE project_id = :project_id
ORDER BY completed_at DESC, id DESC;
```

随后调用 7 天和 30 天数据大盘接口，确认 `data_scope.run_ids` 包含迁移前的 eligible legacy Run，`excluded_incompatible_run_count` 下降；再选取不同 `prompt_set_version` 或其他版本轴不同的 Run，确认仍未进入 cohort。生产 SQL 只读核验不得回显任何 `.env` 凭证。

- [ ] **Step 5: 执行文档、索引和工作区最终检查，不提交**

Run:

```powershell
$planScanPattern = ('TO' + 'DO|TB' + 'D|postgres(ql)?://|pass' + 'word|api[_-]?key|sec' + 'ret')
rg -n $planScanPattern docs\superpowers\specs\2026-08-29-monitor-setup-semantic-diff-design.md docs\superpowers\plans\2026-08-29-monitor-setup-semantic-diff-history-run-rebaseline.md docs\change-notes\monitor-setup-semantic-diff-history-run-rebaseline.md
git diff --check
codegraph status
codegraph sync
codegraph status
git status --short
```

Expected: 文档中没有占位符或敏感信息；`git diff --check` 无输出；CodeGraph 同步后状态正常；工作区只包含本计划范围及用户已有改动。不要创建 Git commit，等待用户决定集成方式。
