# 竞品生命周期与指标作用域解耦 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use `superpowers:executing-plans` to implement this plan task-by-task; only after explicit user authorization may `superpowers:subagent-driven-development` be used. Steps use checkbox (`- [ ]`) syntax for tracking. Unless the execution session receives explicit authorization, do not create branches, commit, or push; commit steps are optional checkpoints.

**Goal:** 竞品增删改、别名和启停不再滚动 Prompt 定义版本；新 Run 冻结当时的品牌名称、别名匹配规则和竞品生效代次；所有竞品指标只返回当前 active、未删除的竞品，并按每个品牌实际参与的 Run 独立计算分母。删除项目草稿和 Prompt 草稿/写接口，保留历史 Run 事实、目标品牌兼容边界、模力指数全 Provider 品牌池和周期报告可审计性。

**Architecture:** 将现有混合的 `brand_scope_version` 拆成三条独立轴：Prompt 定义使用 `definition_fingerprint`，目标品牌匹配兼容性使用 `target_scope_version`，竞品生命周期使用 `(brand_id, activation_generation)`。配置写入口在项目行锁内统一维护三条轴；Run 创建时冻结目标版本和完整品牌匹配快照；统一 Observation Scope 在公共 Run cohort 上附加“当前或报告冻结的品牌比较范围”；Metric Engine、综合排名、API、趋势、Dashboard、报告和 Agent 确定性输入全部消费同一范围。周期报告快照升级为 schema v3，重试复用原快照，强制再生只复用原 Run 集并重新冻结当前品牌比较范围。

**Tech Stack:** FastAPI、Pydantic、SQLAlchemy 2.0、Alembic、PostgreSQL、SQLite、Redis analytics cache、Dramatiq、pytest。

**Spec:** `docs/superpowers/specs/2026-08-27-competitor-lifecycle-metric-scope-design.md`

## Global Constraints

- 当前代码与测试优先于历史文档；实现不得恢复已下线的旧事实表或旧 Agent 数值指标路径。
- 所有后端、pytest 和 Alembic 命令使用 `backend\.venv\Scripts\` 下的显式可执行文件。
- 业务行为采用 Red-Green TDD：先运行新增测试并确认因目标能力缺失而失败，再做最小实现。
- 竞品配置变更不得进入 Prompt 定义指纹；Prompt、平台、目标品牌匹配语义、核心词改变仍必须产生新的 active PromptSet。
- 历史 Run 不回查当前 `Brand`、`BrandAlias` 或累计 `BrandIdentityAlias` 重建事实。`match_aliases_snapshot=null` 的已完成旧 Run 保留既有事实，不重归一化。
- 恢复 disabled 或软删除竞品时只递增一次 `activation_generation`；重命名和别名变更不递增；新竞品从 1 开始。
- 竞品指标无最小样本阈值。分母为 0 时保留品牌行并返回 `null`；分母大于 0、分子为 0 时返回格式化的零值。
- 模力指数综合排名继续让全 Provider 品牌池占位；当前配置品牌的展示范围和分母使用当前 `(brand_id, activation_generation)`。
- 不修改 Run 级 `metric_version`；将 `CALCULATION_VERSION` 从 3 升到 4，并将规格列出的 11 个竞品指标定义版本从 1 升到 2。
- 当前为功能分支：只新增 `docs/change-notes/competitor-lifecycle-metric-scope.md`，不直接修改 `docs/API接口文档.md` 和 `docs/原型功能_API映射整合精简版.md`；由集成分支依据 change-note 同步总文档。
- 数据收缩迁移不可自动 downgrade；发布必须在备份和维护窗口内执行。旧应用不得在收缩迁移后继续提供服务。
- 不顺带修改前端实现。change-note 必须明确前端保存已有竞品时回传 `competitors[].id`，并删除草稿与 Prompt 写入口的调用。
- 每个任务的“提交检查点”只有在执行会话得到用户明确提交授权后才运行；未获授权时跳过，不影响继续实施和验收。

---

## 文件与职责地图

| 领域 | 主要文件 | 实施后的单一职责 |
| --- | --- | --- |
| ORM 与约束 | `backend/app/geo_monitoring/models.py`、`backend/app/geo_monitoring/observation_models.py` | 新版本轴、竞品代次、Run 品牌冻结字段；删除草稿模型和旧字段 |
| 版本与配置 | `backend/app/geo_monitoring/services/project_configuration.py`、`monitor_setup.py`、`brands.py`、`core_keywords.py` | 项目行锁、定义指纹、目标兼容版本、配置原子写入 |
| 品牌比较范围 | `backend/app/geo_monitoring/services/brand_scope.py` | 当前/冻结品牌成员、代次、展示名、匹配快照、稳定 metric key |
| Run 冻结 | `backend/app/geo_monitoring/repositories/brand_facts.py`、`services/runs.py`、`services/schedules.py` | 手工与调度 Run 共用锁和冻结语义 |
| 事实归一化 | `backend/app/geo_monitoring/services/fact_normalization.py` | 只读 Run 级匹配快照，不回查累计别名 |
| 查询范围 | `backend/app/geo_monitoring/services/observation_scope.py`、`schemas.py` | 公共 cohort + 当前/报告冻结品牌范围 + 指标定义指纹 |
| 指标引擎 | `backend/app/geo_monitoring/services/metric_engine.py`、`analysis/metric_registry.py`、`analysis/scopes.py` | 每品牌分母、SOV 率归一化、统一状态和版本 |
| 综合排名 | `backend/app/geo_monitoring/services/brand_ranking_engine.py`、`analysis/comprehensive_rankings.py` | 每身份分母、Provider 全池占位、当前配置品牌投影 |
| 业务消费方 | `services/competitor_analysis.py`、`observation_readers.py`、`provider_brand_analysis.py`、`services/analysis.py`、`agents/nodes.py`、`reports/observation_context.py`、`reports/competitive_periodic_context.py`、`reports/report_source_optimization.py` | Dashboard、竞品、趋势、Provider、单 Run/周期报告和 Agent 确定性输入同源 |
| 周期报告冻结 | `reports/competitive_periodic_scope.py`、`periodic_service.py`、`storage.py` | schema v3、同记录重试、强制再生品牌范围规则 |
| API 收缩 | `api/prompts.py`、`api/project_drafts.py`、`api/__init__.py`、`services/projects.py`、`schemas.py` | 删除草稿能力和 Prompt 写接口；一步创建直接 active |
| 缓存 | `services/analytics_cache.py` | 新 namespace 和完整口径指纹 |
| 数据迁移 | `backend/alembic/versions/20260827_0052-geo_monitoring_0052_competitor_lifecycle_metric_scope.py` | 回填新轴、删除草稿/旧字段、建立索引和约束 |
| 性能基准 | `backend/scripts/benchmark_observation_metrics.py`、`backend/tests/geo_monitoring/test_observation_metric_performance_contract.py` | 复用现有 PostgreSQL 冷查询载体，扩展竞品数量与代次干扰数据 |
| 发布记录 | `docs/change-notes/competitor-lifecycle-metric-scope.md` | API、迁移、缓存、前端、生命周期和发布说明 |

## 目标数据与接口基线

```python
# geo_prompt_set
definition_fingerprint: str | None  # active 必填；不包含竞品

# geo_monitor_project / geo_monitor_run
target_scope_version: str

# geo_brand
activation_generation: int  # >= 1

# geo_run_brand_scope
activation_generation_snapshot: int | None
match_aliases_snapshot: dict | None
```

`match_aliases_snapshot` 固定为 schema v1，每个 alias 项至少包含：

```json
{
  "schema_version": 1,
  "items": [
    {
      "raw_name": "竞品 A",
      "normalized_key": "竞品a",
      "source": "canonical",
      "match_mode": "contains",
      "context_keywords": [],
      "normalized_context_keys": [],
      "is_ambiguous": false
    }
  ]
}
```

稳定配置品牌指标键统一为 `configured:{brand_id}`。公开响应仍返回 `brand_id` 和冻结或当前 `brand_name`，不得把内部指标键暴露为新 API 字段。

---

## Task 1：建立版本轴和品牌范围领域对象

**文件：**

- 新增 `backend/app/geo_monitoring/services/project_configuration.py`
- 新增 `backend/app/geo_monitoring/services/brand_scope.py`
- 修改 `backend/app/geo_monitoring/models.py`
- 修改 `backend/app/geo_monitoring/observation_models.py`
- 新增 `backend/tests/geo_monitoring/test_project_configuration.py`
- 新增 `backend/tests/geo_monitoring/test_brand_scope.py`

**接口：**

```python
@dataclass(frozen=True)
class PromptDefinitionQuestion:
    prompt_code: str
    prompt_text: str
    prompt_type: str
    core_keyword_key: str | None
    core_keyword_id: int | None
    sort_order: int

def lock_project_configuration(db: Session, project_id: int) -> MonitorProject: ...
def compute_definition_fingerprint(...) -> str: ...
def compute_target_scope_version(...) -> str: ...
def sync_target_scope_version(db: Session, project: MonitorProject) -> bool: ...
def activate_prompt_definition_if_changed(...) -> tuple[PromptSet, bool]: ...

@dataclass(frozen=True)
class BrandScopeMember:
    brand_id: int
    activation_generation: int
    display_name: str
    brand_role: Literal["target", "competitor"]

@dataclass(frozen=True)
class BrandComparisonScope:
    target: BrandScopeMember
    competitors: tuple[BrandScopeMember, ...]
    fingerprint: str

def build_match_aliases_snapshot(brand: Brand, aliases: Sequence[BrandAlias]) -> dict: ...
def parse_match_aliases_snapshot(snapshot: dict | None) -> tuple[FrozenMatchAlias, ...] | None: ...
def resolve_current_brand_comparison_scope(db: Session, project_id: int) -> BrandComparisonScope: ...
def serialize_brand_comparison_scope(scope: BrandComparisonScope) -> dict: ...
def parse_brand_comparison_scope(payload: dict) -> BrandComparisonScope: ...
def configured_metric_key(brand_id: int) -> str: ...
```

### 1.1 Red：先锁定纯函数和模型契约

- [x] 测试相同 Prompt、平台、目标品牌完整匹配语义、核心词得到相同 `definition_fingerprint`。
- [x] 测试增删改竞品及竞品别名不改变 `definition_fingerprint`。
- [x] 测试 Prompt 文本、顺序、平台、目标品牌名称/域名/描述/启用别名语义或核心词变化会改变指纹。
- [x] 测试规范化后等价的输入得到稳定 SHA-256；问题元组必须包含 code、规范化文本、type、核心词业务键和 sort order。
- [x] 测试标准品牌名固定生成 `contains` alias；配置别名保留 `exact|contains|context`、上下文关键词和 `is_ambiguous`，后者仅审计、不改变匹配模式。
- [x] 测试品牌比较范围只含 target 与 active、未删除 competitor，按 `brand_id` 稳定排序，指纹包含 `(brand_id, activation_generation, display_name, brand_role)`。
- [x] 测试 `activation_generation >= 1` 的 ORM 约束和 `RunBrandScope` 新字段可读写。

运行：

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_project_configuration.py backend\tests\geo_monitoring\test_brand_scope.py
```

预期：因新模块、字段和接口不存在而失败。

### 1.2 Green：最小实现

- [x] 使用稳定排序、去首尾空白、Unicode/品牌键既有规范化函数和 canonical JSON 生成指纹；不得把 ORM ID 作为核心词的唯一语义键。
- [x] `definition_fingerprint` 明确排除所有 competitor 字段；`target_scope_version` 包含完整目标品牌匹配语义。
- [x] 为 `PromptSet`、`MonitorProject`、`MonitorRun`、`Brand`、`RunBrandScope` 增加目标字段；旧字段暂不删除，待 Task 11 收缩迁移一起移除。
- [x] `BrandComparisonScope` 的序列化和解析执行 schema、角色、正整数、唯一 brand_id 和 fingerprint 一致性校验。
- [x] `match_aliases_snapshot` 的 parser 对 `null` 返回 `None`，不回查数据库。

### 1.3 Verify

- [x] 重跑 1.1 命令并确认全绿。
- [x] 运行既有品牌匹配回归：

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\services\test_brand_matcher.py backend\tests\geo_monitoring\test_brands.py
```

- [ ] 如获提交授权，提交检查点：`feat: add prompt and competitor scope domain primitives`。

---

## Task 2：统一配置写入、Prompt 版本和竞品状态机

**文件：**

- 修改 `backend/app/geo_monitoring/services/monitor_setup.py`
- 修改 `backend/app/geo_monitoring/services/brands.py`
- 修改 `backend/app/geo_monitoring/services/core_keywords.py`
- 修改 `backend/app/geo_monitoring/repositories/brands.py`
- 修改 `backend/app/geo_monitoring/schemas.py`
- 修改 `backend/tests/geo_monitoring/test_monitor_setup.py`
- 修改 `backend/tests/geo_monitoring/test_brands.py`
- 修改 `backend/tests/geo_monitoring/test_core_keywords.py`

### 2.1 Red：写出完整状态迁移表

- [x] 将 `MonitorSetupCompetitorInput` 增加可选正整数 `id`；更新已有 fixture 使保存已存在竞品时回传 ID。
- [x] 测试 active 竞品带 ID 的重命名/别名修改保持同一 `brand_id`、同一 `activation_generation`、同一 PromptSet。
- [x] 测试 disabled 或软删除竞品带 ID 恢复时 generation 只加 1；同时处于 disabled+软删也只加一次。
- [x] 测试不带 ID 但与同项目同名 active 竞品匹配时复用且不加代；匹配 disabled/软删竞品时恢复并加 1；无匹配时新建 generation 1。
- [x] 测试省略 active 竞品会软删除；省略 disabled 竞品保持 disabled，不额外递增。
- [x] 测试跨项目 ID、非 competitor ID、错误 ID、ID 与名称指向不同记录、以及任意 brand_type 的同名冲突均拒绝整个请求并回滚。
- [x] 测试同一请求内重复 `competitors[].id`、规范化后重复名称，以及一个条目用 ID、另一个条目用名称指向同一 Brand 时均在写入前拒绝整个请求。
- [x] 测试不带 ID 不允许通过名称完成重命名；跨 `brand_type` 不得复活或转换。
- [x] 测试 GET monitor-setup 只返回 active、未删除竞品；disabled 仍可通过 Brand 读取 API 查询。
- [x] 反转旧测试 `test_save_monitor_setup_competitor_change_rolls_version`：竞品增删改不滚版本；目标、Prompt、平台、核心词测试仍滚版本。
- [x] 测试每次直接创建的新 active PromptSet 都具有非空 `checksum`，每条 Prompt 都具有按文本计算的 `content_hash`；竞品变更复用原 PromptSet 时两类审计值均保持不变。
- [x] 测试别名直接 CRUD、Brand 直接 CRUD、核心词直接 CRUD 与 monitor-setup 进入同一项目锁和版本同步路径。

运行：

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_monitor_setup.py backend\tests\geo_monitoring\test_brands.py backend\tests\geo_monitoring\test_core_keywords.py
```

预期：新增 ID、状态机和“不滚 Prompt 版本”断言失败。

### 2.2 Green：在一个事务中应用配置

- [x] `save_monitor_setup` 首先 `SELECT ... FOR UPDATE` 锁项目，再解析所有目标状态；校验失败时不产生任何局部写入。
- [x] 抽出无 `commit()` 的内部 Brand/BrandAlias/CoreKeyword 变更函数；API 服务只在最外层提交。
- [x] 按规格 6.2 的状态表实现 `_replace_competitors`，并显式记录 `was_active_competitor`，防止 disabled+deleted 两次递增。
- [x] 保存 live 配置后计算 Prompt 定义指纹。仅在定义变化时归档旧 active 并直接创建新的 active PromptSet；竞品变化只更新品牌配置。
- [x] 创建新 PromptSet 时沿用现有 Prompt `_content_hash(prompt_text)` 语义写入每行 `content_hash`，并按 `prompt_code:content_hash:enabled:sort_order` 的有序集合计算 PromptSet `checksum`；`checksum` 只作内容审计，不参与定义指纹之外的隐式滚版判断。
- [x] 空 `ai_questions` 表示复用当前 active Prompt；若定义变化却无法构建新 PromptSet，返回领域错误并回滚，禁止生成空 active 集。
- [x] 所有直接配置写入口调用 `sync_target_scope_version` / `activate_prompt_definition_if_changed` 和 analytics cache 失效函数。
- [x] GET 契约明确只返回 active、未删除竞品并保留 `id`。

### 2.3 Verify

- [x] 重跑 2.1 命令。
- [x] 增加一次事务性回归：非法 cron、非法竞品 ID 或核心词错误时品牌、PromptSet、调度和项目版本均不变。
- [ ] 如获提交授权，提交检查点：`feat: decouple competitor lifecycle from prompt versions`。

---

## Task 3：手工与调度 Run 原子冻结品牌事实

**文件：**

- 修改 `backend/app/geo_monitoring/repositories/brand_facts.py`
- 修改 `backend/app/geo_monitoring/services/runs.py`
- 修改 `backend/app/geo_monitoring/services/schedules.py`
- 修改 `backend/app/geo_monitoring/services/fact_normalization.py`
- 修改 `backend/tests/geo_monitoring/test_runs.py`
- 修改 `backend/tests/scheduler/test_schedules_service.py`
- 修改 `backend/tests/geo_monitoring/test_fact_normalization.py`
- 新增 `backend/tests/geo_monitoring/test_run_brand_scope_snapshot.py`

### 3.1 Red：冻结与历史不可变测试

- [x] 测试手工 Run 和调度 Run 都先锁同一项目行，并复制 `project.target_scope_version` 到 Run。
- [x] 测试 RunBrandScope 冻结当前 `brand_id`、`activation_generation`、display name、role 和完整 alias schema v1。
- [x] 测试标准名称、exact、contains、context alias 在 Run 后修改或删除时，旧 Run 归一化结果保持不变，新 Run 使用新快照。
- [x] 测试竞品重命名后新旧 Run 都通过相同 `configured:{brand_id}` 连续聚合，但展示历史事实时仍使用各 Run 的冻结名称。
- [x] 测试恢复后的 generation 2 Run 不会与 generation 1 竞品事实混合。
- [x] 测试已完成且 `match_aliases_snapshot=null` 的旧 Run 不调用 `freeze_run_brand_scope`、不读取当前 alias、不重写 ObservationBrand。
- [x] 测试新建或未完成 Run 缺少必须快照时产生确定性完整性错误，而非回退当前配置。
- [x] 测试 provider 名称索引只从 RunBrandScope 快照建立，不读取累计 `BrandIdentityAlias`。

运行：

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_runs.py backend\tests\scheduler\test_schedules_service.py backend\tests\geo_monitoring\test_fact_normalization.py backend\tests\geo_monitoring\test_run_brand_scope_snapshot.py
```

预期：Run 新字段、alias 快照和锁断言失败。

### 3.2 Green：共享同一冻结路径

- [x] 删除 `compute_brand_scope_version` 的运行时用途；`freeze_run_brand_scope` 批量读取 BrandAlias，避免每品牌查询。
- [x] 只冻结 target 与当时 active、未删除 competitor；provider-only 仍按既有事实需要保留，但其 generation 为 `null`。
- [x] 为索引准备 `(configured_brand_id_snapshot, activation_generation_snapshot, run_id)` 的 ORM 声明。
- [x] 手工和调度创建 Run 都在项目锁持有期间读取 active PromptSet、target token 和品牌范围，并在同一事务预创建 Observation。
- [x] `fact_normalization._load_frozen_aliases` 与 provider name index 改为解析 `match_aliases_snapshot`；移除通过 identity 累计 alias 重建配置品牌匹配的路径。
- [x] 保留 `BrandIdentityAlias` 作为历史/provider 身份证据，但不得用它判断配置品牌当前范围或回填目标版本。

### 3.3 Verify

- [x] 重跑 3.1 命令。
- [x] 运行生命周期回归：

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_run_lifecycle.py
```

- [ ] 如获提交授权，提交检查点：`feat: freeze competitor generations and aliases per run`。

---

## Task 4：统一公共 Run cohort 与品牌专属作用域

**文件：**

- 修改 `backend/app/geo_monitoring/services/observation_scope.py`
- 修改 `backend/app/geo_monitoring/services/analysis_scope.py`
- 修改 `backend/app/geo_monitoring/schemas.py`
- 修改 `backend/tests/geo_monitoring/test_observation_scope.py`
- 修改 `backend/tests/geo_monitoring/test_analysis_scope.py`
- 修改 `backend/tests/geo_monitoring/test_competitor_scope.py`

**接口：**

```python
@dataclass(frozen=True)
class ObservationScope:
    project: MonitorProject
    eligible: EligibleRunScope
    prompt_ids: tuple[int, ...]
    platform_codes: tuple[str, ...]
    configured_brand_ids: tuple[int, ...]
    brand_comparison_scope: BrandComparisonScope | None = None
    metric_definition_fingerprint: str | None = None

def attach_brand_comparison_scope(
    db: Session,
    scope: ObservationScope,
    *,
    frozen_scope: BrandComparisonScope | None = None,
) -> ObservationScope: ...

def resolve_brand_observation_scope(
    db: Session,
    request: ObservationScopeRequest,
    *,
    frozen_brand_scope: BrandComparisonScope | None = None,
) -> ObservationScope: ...
```

### 4.1 Red：兼容边界与品牌交集

- [x] 将 `ScopeVersions.brand_scope_version` 和 `AnalysisDataScopeRead.brand_scope_version` 改为 `target_scope_version`。
- [x] 测试公共 cohort 继续按 PromptSet version、target token、collection source、normalization、Run metric version、fact schema、状态、完整性和时间边界筛选。
- [x] 测试上线前后只要上述公共版本兼容即可同算，不按竞品监测次数切断 cohort。
- [x] 测试当前 competitor 的品牌专属 Run 集是公共 cohort 与 `(brand_id, current generation)` RunBrandScope 的交集；target 使用整个公共 cohort。
- [x] 测试报告可传冻结 `BrandComparisonScope`，普通 API 默认解析当前范围。
- [x] 测试 `ObservationScope.scope_meta_fingerprint` 同时包含 Run 范围、品牌比较指纹和指标定义指纹。
- [x] 测试手工构造平台/日期/Prompt 子 scope 时必须复制这两个附加字段，防止下游静默丢失口径。

运行：

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_observation_scope.py backend\tests\geo_monitoring\test_analysis_scope.py backend\tests\geo_monitoring\test_competitor_scope.py
```

预期：新 token、附加范围和 fingerprint 断言失败。

### 4.2 Green：两层范围而非两套查询引擎

- [x] 公共 resolver 只解决 Run 兼容性；brand resolver 在其结果上附加品牌比较范围，不复制时间/Prompt/平台选择逻辑。
- [x] 所有竞品指标入口要求 scope 已附加品牌范围；目标品牌单品牌场景可使用 target-only 范围，保证 `geo_generate` 优化分析不受影响。
- [x] 数据范围 payload 输出 `target_scope_version`，删除旧 `brand_scope_version` 契约。
- [x] 统一使用 `scope.scope_meta_fingerprint`；迁移仍直接读取 `scope.eligible.scope_meta_fingerprint` 的竞品/缓存消费方。

### 4.3 Verify

- [x] 重跑 4.1 命令。
- [x] 执行 `rg -n "brand_scope_version|eligible\.scope_meta_fingerprint" backend/app backend/tests`，剩余命中只能位于 Task 11 的迁移兼容代码或明确的历史测试输入。
- [ ] 如获提交授权，提交检查点：`refactor: separate run cohort from active competitor scope`。

---

## Task 5：改造 Metric Engine 的每品牌分母、SOV 和版本

**文件：**

- 修改 `backend/app/geo_monitoring/services/metric_engine.py`
- 修改 `backend/app/geo_monitoring/analysis/metric_registry.py`
- 修改 `backend/app/geo_monitoring/analysis/scopes.py`
- 修改 `backend/tests/geo_monitoring/test_metric_engine.py`
- 修改 `backend/tests/geo_monitoring/test_competitor_metric_api.py`
- 新增 `backend/tests/geo_monitoring/test_competitor_metric_denominators.py`

### 5.1 Red：用数值例锁定口径

- [x] 构造目标品牌 30 次、竞品 A generation 1 共 10 次、竞品 B generation 1 共 5 次的公共 cohort，断言三个品牌在同一响应中分别使用 30、10、5 作为 `eligible_answer_count`。
- [x] 断言比率类指标按各自分子/分母计算，不按 Run 数加权或要求相同监测次数。
- [x] 断言 active 竞品没有任何当前代次样本时仍返回行：`eligible_answer_count=0`、所有比率/平均排名/综合排名为 `null`、`data_status=unavailable`。
- [x] 断言分母大于 0 且未提及时返回规范 decimal 零字符串，状态不是 unavailable。
- [x] 分别构造 `Nᵢ=0`、`Nᵢ>0` 但公共范围或分析事实不完整、`Nᵢ>0` 且事实完整的数据，逐一断言 `data_status` 为 `unavailable`、`incomplete`、`complete`，并验证总览、分组和 API 序列化三处状态一致。
- [x] 断言 alias 改名不切断同一代次；恢复 generation 2 后只计算 generation 2。
- [x] 用提及率 50%、80%、20% 验证 SOV 分别为 33.33%、53.33%、13.33%；分母为 0 的品牌不进入 SOV 归一化集合。
- [x] 断言 SOV 集合只有 target + 当前 active competitor，历史已删竞品和 provider-only 不进入。
- [x] 断言按日、按平台、按 Prompt 分组后重新计算各品牌分母和 SOV，不对已算比率求平均。
- [x] 断言 11 个指标定义版本为 2、`metric_definition_fingerprint` 稳定，其他指标版本不变；`CALCULATION_VERSION == 4`，Run `CURRENT_METRIC_VERSION` 不变。

11 个指标码固定为：`mention_rate`、`top1_rate`、`top3_rate`、`top10_rate`、`average_rank`、`rank_coverage_rate`、`rank_score`、`share_of_voice`、`brand_mention_total_count`、`brand_text_occurrence_count`、`comprehensive_rank`。实施时建立常量 `COMPETITOR_METRIC_CODES`，测试集合相等，禁止遗漏或额外升级。

- [x] 断言任何已持久化派生结果只要 `calculation_version < 4`，就不能直接用于新竞品展示；必须从既有 Observation/ObservationBrand 事实重新聚合，且不得改写 Run 原始事实。

运行：

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_metric_engine.py backend\tests\geo_monitoring\test_competitor_metric_api.py backend\tests\geo_monitoring\test_competitor_metric_denominators.py
```

预期：全局分母、旧 SOV 公式和版本断言失败。

### 5.2 Green：批量 SQL 统计每个成员

- [x] `_brand_key_expr` 对配置品牌返回 `configured:{id}`；不再以展示名或 `target/competitor` 作为内部唯一键。
- [x] 一次 SQL/CTE 将公共 Observation 与当前品牌成员表连接；target 统计公共自然样本，competitor 仅连接匹配 generation 的 RunBrandScope。
- [x] `_BrandStat` 或等价结构保存每品牌 `sample_den`，所有比率、平均排名、品牌得分均读取自己的分母。
- [x] SOV 先计算每品牌 mention rate，再用当前范围中 `N_i > 0` 的率之和归一化；总和为 0 时返回 `null`。
- [x] `aggregate_brand_metrics_by_day` 与总览共享同一统计 primitive，不复制旧全局分母公式。
- [x] 统一 `unavailable|incomplete|complete`：无分母 unavailable；有分母但公共范围或分析完整性不足 incomplete；否则 complete。
- [x] 比率保留现有 decimal 格式和排序约定；`mention_count` 不增加设计未要求的额外排序规则。

### 5.3 Verify

- [x] 重跑 5.1 命令。
- [x] 运行指标性能现有契约，确认未引入每品牌 N+1：

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_observation_metric_performance_contract.py
```

- [ ] 如获提交授权，提交检查点：`feat: calculate competitor metrics with per-brand denominators`。

---

## Task 6：保留 Provider 全品牌池并改造综合排名

**文件：**

- 修改 `backend/app/geo_monitoring/services/brand_ranking_engine.py`
- 修改 `backend/app/geo_monitoring/analysis/comprehensive_rankings.py`
- 修改 `backend/app/geo_monitoring/services/metric_engine.py`
- 修改 `backend/tests/geo_monitoring/test_brand_ranking_engine.py`
- 修改 `backend/tests/geo_monitoring/test_provider_brand_rankings_api.py`
- 新增 `backend/tests/geo_monitoring/test_competitor_generation_ranking.py`

**目标接口：**

```python
def compute_comprehensive_brand_ranks(
    histograms: Mapping[str, RankHistogram],
    *,
    denominator_by_identity: Mapping[str, int],
    provider_default_denominator: int,
    configured_brands: Sequence[ConfiguredBrandProfile],
    decay_factor: Decimal,
    include_unobserved_configured: bool = True,
) -> list[ComprehensiveBrandRank]: ...
```

### 6.1 Red：排名池和分母测试

- [x] 测试模力指数 Provider-only 品牌继续占用全池名次，`scope=followed` 只过滤展示、不重编号。
- [x] 测试当前配置竞品只把匹配 `(brand_id, generation)` 的事实投影为 configured identity；旧 generation 作为 provider 观察事实保留在全池，但不并入当前竞品分数。
- [x] 测试竞品配置前的 provider-only 同名事实不回并当前 configured identity。
- [x] 测试 rename 后同一代次按 brand_id 连续，但当前 API 展示当前名，历史 Run 明细仍展示冻结名。
- [x] 测试每个 configured identity 使用自己的 denominator；provider-only 使用公共 Provider 分母。
- [x] 测试 denominator 0 的当前竞品保留配置行，但 rank score、coverage、comprehensive rank 为 `null`，且不占用名次。

运行：

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_brand_ranking_engine.py backend\tests\geo_monitoring\test_provider_brand_rankings_api.py backend\tests\geo_monitoring\test_competitor_generation_ranking.py
```

预期：旧单一 `valid_answer_count` 接口和历史配置品牌投影导致失败。

### 6.2 Green：分离“观察池身份”和“当前配置投影”

- [x] `sql_rank_histograms` 继续扫描 Provider 全池，但只有与附加品牌范围匹配的 RunBrandScope 才投影为当前 configured identity。
- [x] `sql_configured_brand_profiles` 直接从 `BrandComparisonScope` 生成当前配置成员和展示名，不从历史 RBS 猜当前配置。
- [x] 综合排名纯函数接受 identity 分母映射；空分母行不参与名次排序。
- [x] 非模力指数路径保持配置品牌集合语义，但同样使用当前代次和每品牌分母。

### 6.3 Verify

- [x] 重跑 6.1 命令。
- [x] 运行全品牌榜与趋势相关测试，确认 Provider 诊断 API 的 `ProviderAnswerScope.ALL_VALID` 行为未被误改。
- [ ] 如获提交授权，提交检查点：`feat: preserve provider pool with current competitor generations`。

---

## Task 7：统一所有竞品指标消费场景和 API 空值契约

**文件：**

- 修改 `backend/app/geo_monitoring/services/competitor_analysis.py`
- 修改 `backend/app/geo_monitoring/services/observation_readers.py`
- 修改 `backend/app/geo_monitoring/services/provider_brand_analysis.py`
- 修改 `backend/app/geo_monitoring/services/analysis.py`
- 删除 `backend/app/geo_monitoring/services/competitor_scope.py`
- 修改 `backend/app/geo_monitoring/services/brand_sentiment.py`
- 修改 `backend/app/geo_monitoring/agents/nodes.py`
- 修改 `backend/app/geo_monitoring/services/conversations.py`
- 修改 `backend/app/geo_monitoring/services/source_analysis.py`
- 修改 `backend/app/geo_monitoring/reports/observation_context.py`
- 修改 `backend/app/geo_monitoring/reports/report_source_optimization.py`
- 修改 `backend/app/geo_generate/services/optimization/analysis.py`
- 修改 `backend/app/geo_monitoring/schemas.py`
- 修改 `backend/tests/geo_monitoring/test_competitor_analysis_api.py`
- 修改 `backend/tests/geo_monitoring/test_dashboard_api.py`
- 修改 `backend/tests/geo_monitoring/test_analysis_scope.py`
- 修改 `backend/tests/geo_monitoring/test_analysis_api.py`
- 修改 `backend/tests/geo_monitoring/test_brand_sentiment_analysis.py`
- 修改 `backend/tests/geo_monitoring/agents/test_graph.py`
- 修改 `backend/tests/geo_monitoring/reports/test_periodic_context.py`
- 修改 `backend/tests/geo_monitoring/reports/test_report_source_optimization.py`

**现有 Agent 边界：** 当前分析图只保留信源分类、品牌情感事实提取和编排审计，旧洞察 Agent 已下线，不得为满足本设计而恢复。这里需要统一的两条真实路径是：`services.analysis.load_run_context` → `agents.nodes.load_run_data` → 品牌情感 LLM 的 Run 冻结品牌输入，以及 `reports.report_source_optimization.build_report_source_optimization_fact_snapshot` 的报告确定性指标输入。

### 7.1 Red：跨场景同源契约

- [x] 同一查询范围分别调用竞品分析、Dashboard 竞品预览、趋势、全品牌榜、单 Run/普通周期报告上下文，断言相同品牌的分母、率、SOV 和综合排名一致。
- [x] 为 KPI、board row、metric table、trend point 和报告结构增加并断言 `eligible_answer_count`、`data_status`；已有顶层 `valid_answer_count` 保持公共自然样本口径。
- [x] 断言所有配置品牌映射使用 `configured_metric_key(brand.id)`，删除按品牌名猜测 `_pick_brand_metric` 的兼容分支。
- [x] 断言 active 无样本竞品在所有列表和报告数据结构中保留且数值为 `null`，序列化不会转成 0。
- [x] 断言比率非空降序、`null` 最后、并列 `brand_id`；平均排名和综合排名升序；目标行位置遵循现有 API 约定。
- [x] 断言 `geo_generate` 目标品牌分析使用 target-only 范围，结果不因新增竞品而改变。
- [x] 在 Run 建档后改名、删除、恢复竞品并修改 live alias，随后执行 `services.analysis.load_run_context` / `agents.nodes.load_run_data`：断言分析状态中的 `target_brand_name`、`target_aliases`、`competitor_brand_ids`、`brand_names` 全部来自该 Run 的 RunBrandScope 和 `match_aliases_snapshot`，不查询当前 Brand/BrandAlias，也不因当前配置变化漂移。
- [x] 捕获品牌情感 LLM 调用，断言品牌名称和匹配词使用 Run 冻结值；`brand_sentiment.py` 不再用累计 `BrandIdentityAlias` 替代配置品牌的冻结 alias。Provider-only 身份仍可沿用其既有身份事实，但不得混入当前配置竞品范围。
- [x] 构造同一冻结报告范围，断言 `build_report_source_optimization_fact_snapshot` 的目标/竞品行直接转发统一 `competitor_board` 中的 `brand_id`、`mention_count`、`eligible_answer_count`、`data_status`、`mention_rate`、`share_of_voice` 和 `comprehensive_rank`；这些分子、品牌专属分母和值与竞品分析、Dashboard 和报告表格逐字段一致，并携带 `brand_comparison_scope.fingerprint` 与 `metric_definition_fingerprint` 供输入 hash 审计。
- [x] 断言报告 Agent 输入只接收上述确定性结果和既有事实摘要，不接收可让其自行选择历史竞品或重算分母/SOV 的旁路聚合；Agent 输出不得回写或覆盖任何数值指标。

运行：

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_competitor_analysis_api.py backend\tests\geo_monitoring\test_dashboard_api.py backend\tests\geo_monitoring\test_analysis_scope.py backend\tests\geo_monitoring\test_analysis_api.py backend\tests\geo_monitoring\test_brand_sentiment_analysis.py backend\tests\geo_monitoring\agents\test_graph.py backend\tests\geo_monitoring\reports\test_periodic_context.py backend\tests\geo_monitoring\reports\test_report_source_optimization.py
```

预期：品牌名映射、缺少字段或消费方未附加品牌范围导致失败。

### 7.2 Green：只保留一条指标组装路径

- [x] 所有竞品入口通过 `resolve_brand_observation_scope` 或传入已冻结品牌范围，禁止各自重新查询 active 竞品。
- [x] 手工构造 `ObservationScope` 的平台、日期、Prompt 子范围完整复制 `brand_comparison_scope` 和 `metric_definition_fingerprint`。
- [x] API schema 将品牌行的 `eligible_answer_count: int` 和 `data_status` 设为必需字段；指标值继续保持 decimal string/null。
- [x] 普通报告 `observation_context` 不从当前品牌名反向匹配旧指标键，直接使用 brand_id metric key 和范围展示名。
- [x] `services.analysis.load_run_context` 从当前 Run 的 RunBrandScope 批量构造 Agent 品牌上下文，目标/竞品配置成员解析 `match_aliases_snapshot`；删除读取 live Brand/BrandAlias 的分支。`agents.nodes.load_run_data` 只透传该冻结上下文，不自行解析当前竞品。
- [x] 删除只按当前 Brand/Answer 猜竞品集合的 `services/competitor_scope.py` 及其旧调用；需要展示当前竞品的读取路径统一使用 Task 1 的 `brand_scope.py`，Run 分析路径只使用本 Run 冻结范围。
- [x] `build_report_source_optimization_fact_snapshot` 只从已经冻结并统一聚合的报告 context 选择确定性字段，不重新查 Brand、Observation 或旧聚合 JSON；输入 hash 因品牌比较指纹或指标值变化而可审计变化。
- [x] 保持 Provider 原始诊断接口的全有效答案语义；只在业务综合排名/竞品指标层应用自然样本和当前代次。

### 7.3 Verify

- [x] 重跑 7.1 命令。
- [x] 运行相关读取回归：

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_provider_brand_rankings_api.py backend\tests\geo_monitoring\test_brand_sentiment_analysis.py backend\tests\geo_monitoring\reports\test_storage.py
```

- [ ] 如获提交授权，提交检查点：`refactor: route competitor metrics through one scoped engine`。

---

## Task 8：周期报告快照升级到 schema v3

**文件：**

- 修改 `backend/app/geo_monitoring/reports/competitive_periodic_scope.py`
- 修改 `backend/app/geo_monitoring/reports/competitive_periodic_context.py`
- 修改 `backend/app/geo_monitoring/reports/periodic_service.py`
- 修改 `backend/app/geo_monitoring/reports/storage.py`
- 修改 `backend/tests/geo_monitoring/reports/test_competitive_periodic_scope.py`
- 修改 `backend/tests/geo_monitoring/reports/test_competitive_periodic_context.py`
- 修改 `backend/tests/geo_monitoring/reports/test_periodic_report_regeneration.py`
- 修改 `backend/tests/geo_monitoring/reports/test_competitive_periodic_api.py`

### 8.1 Red：冻结、重试和强制再生状态机

- [x] 新报告记录创建时立即保存 schema v3：current/previous Run IDs、Prompt/平台、比较状态、`metric_definition_fingerprint`、`brand_comparison_scope` 和其 fingerprint。
- [x] schema v3 品牌成员包含 `brand_id`、`activation_generation`、`display_name`、`brand_role`；解析时验证 target 唯一、competitor ID 唯一和指纹。
- [x] 同一报告记录从 pending/failed 重试时，即使当前竞品改名、删除、新增或恢复，也严格复用原 v3 Run 集和品牌范围。
- [x] completed 报告强制再生时创建子 generation：current/previous Run IDs 保持来源报告，品牌范围和指标定义指纹按强制再生时当前配置重新冻结。
- [x] 在相同冻结 Run 集上分别执行“竞品改名后强制再生”“竞品删除后强制再生”“竞品恢复为新代次后强制再生”：逐项断言父报告未改写、子报告 generation/`supersedes_report_id` 正确、两代 `brand_comparison_scope.fingerprint` 可审计，并检查输出品牌行分别使用新名称、排除已删竞品、只读取恢复后的 generation。
- [x] 从 legacy schema v2 报告强制再生允许创建 v3 子记录；不得修改或回填 v2 父记录。
- [x] v2/v3 源快照缺失或 Run 范围非法时安全失败；禁止静默退回实时 Run 选择。
- [x] 测试 `display_name` 命名在报告快照、指纹和缓存中一致，不混用 `brand_name` 作为同义字段。

目标结构：

```json
{
  "scope_schema_version": 3,
  "current": {"run_ids": [101, 102]},
  "previous": {"run_ids": [91, 92]},
  "metric_definition_fingerprint": "sha256-value",
  "brand_comparison_scope": {
    "target": {
      "brand_id": 1,
      "activation_generation": 1,
      "display_name": "目标品牌",
      "brand_role": "target"
    },
    "competitors": [],
    "fingerprint": "sha256-value"
  }
}
```

运行：

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\reports\test_competitive_periodic_scope.py backend\tests\geo_monitoring\reports\test_competitive_periodic_context.py backend\tests\geo_monitoring\reports\test_periodic_report_regeneration.py backend\tests\geo_monitoring\reports\test_competitive_periodic_api.py
```

预期：schema v2 常量、创建时浅快照和强制再生深拷贝旧品牌范围导致失败。

### 8.2 Green：在记录创建边界冻结

- [x] 将 `SCOPE_SCHEMA_VERSION` 升为 3；保留只读 v2 Run 范围解析器供强制再生迁移，不修改旧记录。
- [x] `_build_creation_snapshot` 在事务内解析完整 Run 范围和当前品牌比较范围并写入 GeoReport；Worker 不再在首次渲染后替换范围。
- [x] 同记录重试始终传 `report.data_scope_snapshot`；v3 缺失或非法时标记失败，不查实时配置补齐。
- [x] `_create_child_generation` 复制来源的周期、Run、Prompt、平台和比较元数据，再解析当前品牌范围构造新的 v3 快照；不要简单 deepcopy 整个来源快照。
- [x] 报告 Context 使用 frozen brand scope 调用统一 Metric Engine，确保同一报告内表格、趋势和 LLM 输入同源。

### 8.3 Verify

- [x] 重跑 8.1 命令。
- [x] 运行报告渲染和源优化回归：

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\reports\test_storage.py backend\tests\geo_monitoring\reports\test_report_source_optimization.py
```

- [ ] 如获提交授权，提交检查点：`feat: freeze report brand comparison scope in schema v3`。

---

## Task 9：删除项目草稿与 Prompt 草稿/写能力

**文件：**

- 删除 `backend/app/geo_monitoring/api/project_drafts.py`
- 删除 `backend/app/geo_monitoring/services/project_drafts.py`
- 删除 `backend/app/geo_monitoring/repositories/project_drafts.py`
- 删除 `backend/tests/geo_monitoring/test_project_drafts_api.py`
- 修改 `backend/app/geo_monitoring/api/__init__.py`
- 修改 `backend/app/geo_monitoring/api/prompts.py`
- 修改 `backend/app/geo_monitoring/services/prompts.py`
- 修改 `backend/app/geo_monitoring/services/monitor_setup.py`
- 修改 `backend/app/geo_monitoring/services/projects.py`
- 修改 `backend/app/geo_monitoring/schemas.py`
- 修改 `backend/tests/geo_monitoring/test_prompts.py`
- 修改 `backend/tests/geo_monitoring/test_monitor_setup.py`
- 修改 `backend/tests/geo_monitoring/test_project_setup_api.py`
- 新增 `backend/tests/geo_monitoring/test_removed_monitor_configuration_contract.py`

### 9.1 Red：先固定删除后的 HTTP 契约

- [x] 项目草稿所有 collection/current/item 路由返回 HTTP 404，而不是兼容空响应。
- [x] PromptSet 和 Prompt 的 GET 列表/详情继续可用；创建、更新、删除、activate 写路由全部 404。
- [x] `PUT /monitor-setup` 传 `activate_prompt_set` 或其他已删除字段返回 422，禁止 Pydantic 忽略旧字段。
- [x] monitor-setup 响应不再有 `draft_prompt_set_id`；PromptSet status schema 只允许 active/archived。
- [x] `POST /projects:setup` 直接创建 active PromptSet；`run_after_create=true` 不再要求 `activate_prompt_set`，但仍要求至少一个问题和既有运行时/平台前置条件。
- [x] 业务错误 40055 的 activation 分支不再可达。
- [x] 对“没有 active PromptSet”的既有项目，GET monitor-setup 返回 `active_prompt_set_id=null` 且不暴露草稿；首次 PUT 未提供有效问题时拒绝且项目仍未完成，提交完整有效问题时直接创建 active PromptSet。

运行：

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_removed_monitor_configuration_contract.py backend\tests\geo_monitoring\test_prompts.py backend\tests\geo_monitoring\test_monitor_setup.py backend\tests\geo_monitoring\test_project_setup_api.py
```

预期：旧路由仍存在、旧字段仍被接受或 setup 仍依赖 activate 导致失败。

### 9.2 Green：物理删除能力而非隐藏入口

- [x] 从 router 注册、schema、service、repository 和模型导入中删除 ProjectDraft 能力；不保留未注册的死文件。
- [x] `api/prompts.py` 只保留 GET 路由；service 中只保留读取和 Run 冻结仍需要的辅助函数。
- [x] 删除 monitor-setup 的 draft state、draft clone/publish、`schema_fingerprint` 比较和 `draft_prompt_set_id` 组装。
- [x] Pydantic 保存 schema 使用 `extra="forbid"` 或项目等价严格配置，确保删除字段为 422。
- [x] 一步创建和编辑配置都调用 Task 2 的直接 active Prompt 定义服务。
- [x] 删除只为草稿状态服务的错误码分支、状态枚举和测试 helper，避免后续业务误解。

### 9.3 Verify

- [x] 重跑 9.1 命令。
- [x] 运行 `rg -n "ProjectDraft|geo_project_draft|draft_prompt_set_id|activate_prompt_set|status.*draft" backend/app backend/tests`；除 Task 11 的迁移与必要历史兼容断言外应无运行时代码命中。
- [ ] 如获提交授权，提交检查点：`refactor: remove monitor setup draft capabilities`。

---

## Task 10：切换 analytics cache namespace 和完整口径键

**文件：**

- 修改 `backend/app/geo_monitoring/services/analytics_cache.py`
- 修改调用 `build_analytics_cache_key` 的页面服务
- 修改 `backend/tests/geo_monitoring/test_analytics_cache.py`
- 新增 `backend/tests/geo_monitoring/test_competitor_cache_scope.py`

### 10.1 Red：缓存失效矩阵

- [x] 先读取实施时 `analytics_cache.py` 的 `_CACHE_KEY_PREFIX` 并检索仓库已用 namespace；当前文档核对基线是 `geo:analytics:v2`，因此当前预期新值为 `geo:analytics:v3`。若执行前基线已改变，测试和 change-note 必须使用从届时当前值递增得到的下一个未使用版本，禁止退回或复用旧 namespace。
- [x] 断言切换后旧 namespace key 不会命中，新 namespace key 只能由新口径查询回填。
- [x] 相同查询、cohort、当前品牌 `(brand_id, generation, display_name)`、target token 和 metric fingerprint 得到相同 key。
- [x] 竞品新增、删除、重命名、恢复、目标 token 或指标 fingerprint 改变时 key 改变；单纯重试同一冻结报告仍稳定。
- [x] 预置一个已经命中的项目缓存，分别通过 monitor-setup 和直接 BrandAlias API 执行竞品别名新增、改名、`enabled true→false`、`false→true`、软删除，逐项断言 `invalidate_project_scope_cache(project_id)` 删除旧 key；别名操作不改变 `(brand_id, generation, display_name)`，测试必须证明依靠主动失效而不是偶然 key 变化。
- [x] 预置 active 竞品缓存后把竞品改为 disabled，断言旧项目 key 被主动删除，下一次回源结果不再含该竞品；即使新品牌范围会生成不同 key，也不能遗留可被其他同项目标准窗口入口命中的旧值。
- [x] 缓存 revision 不以 Brand `updated_at` 的偶然变化代替明确品牌范围 fingerprint。
- [x] Redis 故障继续回源数据库，空样本 `null` 契约不变。
- [x] 对同一请求分别执行一次强制回源、一次缓存命中，深度比较完整业务 payload，逐行断言 `eligible_answer_count`、指标值、品牌顺序、`data_status` 和 `null` 完全一致。
- [x] 所有 monitor-setup、直接 Brand、BrandAlias、目标品牌和 Prompt 定义写入口都能在事务提交后按项目失效当前 namespace 缓存。

运行：

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_analytics_cache.py backend\tests\geo_monitoring\test_competitor_cache_scope.py
```

预期：旧 namespace 或缺少品牌/指标指纹导致断言失败。

### 10.2 Green：显式口径材料

- [x] cache key 由规范化查询参数、公共 cohort fingerprint、`scope.scope_meta_fingerprint` 和固定 namespace 组成。
- [x] 统一使用 `display_name`；不得在报告指纹使用 `display_name`、缓存却使用 `brand_name`。
- [x] 配置保存事务提交后再执行 cache invalidation；失效失败只记录安全日志，不回滚已提交业务配置。
- [x] 保持固定 TTL、大小限制、专用 Redis 配置和敏感信息脱敏逻辑不变。

### 10.3 Verify

- [x] 重跑 10.1 命令。
- [x] 为发布 smoke 固定探测 key 的生成辅助输出，但不得写真实 Redis 密码或 token 到脚本/日志。
- [ ] 如获提交授权，提交检查点：`feat: version analytics cache by competitor metric scope`。

---

## Task 11：实现 0052 收缩迁移与保守回填

**文件：**

- 新增 `backend/alembic/versions/20260827_0052-geo_monitoring_0052_competitor_lifecycle_metric_scope.py`
- 修改 `backend/tests/test_migrations.py`
- 修改 `backend/tests/test_migration_roundtrip.py`
- 修改 `backend/tests/test_migration_baseline.py`
- 新增 `backend/tests/geo_monitoring/test_competitor_scope_migration_contract.py`

**迁移标识：**

```python
revision = "geo_monitoring_0052"
down_revision = "geo_monitoring_0051"
```

### 11.1 Red：先锁定结构、数据和拒绝条件

- [x] 迁移结构测试断言新增列、非空/检查约束和 `(configured_brand_id_snapshot, activation_generation_snapshot, run_id)` 索引存在。
- [x] 断言删除 `geo_project_draft`、`geo_prompt_set.schema_fingerprint`、`geo_monitor_run.brand_scope_version`，并删除 draft status 相关约束/数据。
- [x] 所有 Brand 回填 generation 1；配置 RBS 回填 generation snapshot 1，provider-only 保持 `null`；历史 `match_aliases_snapshot` 保持 `null`。
- [x] 历史 Run 的 target token 优先使用 `legacy:{old_brand_scope_version}`；旧值为空时使用 `legacy:missing:{run_id}`，确保未知历史 Run 不被误合并。
- [x] Project 当前 target token 只有在目标 RBS 身份/名称一致，且 Brand/BrandAlias 审计时间能证明 Run 后没有目标匹配语义变化时，才继承最新合格 active PromptSet Run 的 token；证据不足生成新的当前 token。
- [x] 明确断言回填逻辑不查询 `BrandIdentityAlias`。
- [x] active PromptSet 获得不含竞品的 `definition_fingerprint`；迁移内固定 canonical encoder 与运行时纯函数用同一 fixture 产生相同指纹。
- [x] 数据库存在 Run 引用 draft PromptSet 时 migration precheck 中止，不删除数据继续升级。
- [x] 删除孤立 draft Prompt、draft PromptSet 和 `geo_project_draft` 数据；升级后只允许 active/archived。
- [x] 种子项目只有 draft、没有 active PromptSet 时，迁移删除其草稿但保留项目；新代码读取该项目得到 `active_prompt_set_id=null`，首次保存空问题被拒绝，首次保存完整问题后直接创建 active PromptSet，且不从导出文件自动回灌。
- [x] destructive downgrade 明确抛出不可自动回退错误，不伪造可逆性。
- [x] SQLite schema 测试和受 `MIGRATION_TEST_DATABASE_URL` 门控的 PostgreSQL roundtrip 都覆盖。

运行静态/SQLite 测试：

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\test_migrations.py backend\tests\test_migration_baseline.py backend\tests\geo_monitoring\test_competitor_scope_migration_contract.py
```

预期：0052 文件和结构尚不存在而失败。

### 11.2 Green：先扩展回填，再收缩

- [x] 迁移先添加 nullable 列，完成回填和一致性校验，再增加非空/检查约束。
- [x] PostgreSQL 与 SQLite 使用项目现有 dialect 分支和 batch alter 风格；不硬编码数据库地址。
- [x] migration 不导入会随未来业务改动的 runtime service。复制最小、带版本注释的 canonical encoder，并用 parity contract 防止当前实现偏离。
- [x] 回填采用保守原则：无法证明兼容就切断 target token；不得为了多合并历史数据而猜测。
- [x] 删除前检查 draft PromptSet 引用；通过后再删除草稿数据、表、旧列和旧约束。
- [x] 迁移结束移除临时 server defaults，只保留 ORM 默认和数据库检查约束。

### 11.3 Verify

- [x] 重跑 11.1 命令。
- [x] 验证单一 head 和离线 SQL：

```powershell
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini heads
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini upgrade head --sql
```

- [x] 若已配置独立可销毁的 PostgreSQL 测试库，串行运行：

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\test_migration_roundtrip.py
```

- [x] 确认该数据库未同时被会执行 `DROP DATABASE`、`Base.metadata.drop_all()` 或迁移重建的其他作业占用。
- [ ] 如获提交授权，提交检查点：`feat: migrate competitor lifecycle and retire draft schema`。

---

## Task 12：PostgreSQL 并发与固定规模性能验收

**文件：**

- 新增 `backend/tests/geo_monitoring/test_competitor_scope_postgresql.py`
- 修改 `backend/scripts/benchmark_observation_metrics.py`
- 修改 `backend/tests/geo_monitoring/test_observation_metric_performance_contract.py`
- 仅在查询计划证明需要时修改 `backend/app/geo_monitoring/services/metric_engine.py`
- 仅在查询计划证明需要时修改 0052 migration 的索引

### 12.1 Red：并发线性化测试

- [x] 使用独立 `MIGRATION_TEST_DATABASE_URL` 数据库，两个事务并发执行“保存配置”和“创建手工 Run”，断言 Run 只能看到保存前或保存后的完整状态，不能看到混合 Prompt/brand snapshot。
- [x] 并发“恢复 disabled+deleted 竞品”和“创建调度 Run”，断言 generation 只加一次且 Run 快照与最终线性化顺序一致。
- [x] 手工 Run 与调度 Run 都竞争同一 project row lock；不得用两个不同 advisory key 或不同锁顺序。
- [x] integration marker 与 migration roundtrip、会重建数据库的 business helper 串行或使用不同数据库，避免相互 drop。

运行：

```powershell
backend\.venv\Scripts\python.exe -m pytest -q -m integration backend\tests\geo_monitoring\test_competitor_scope_postgresql.py
```

预期：未配置 PostgreSQL 时明确 skip；配置后，锁路径未统一时新增用例失败。

### 12.2 固定规模性能合同

- [x] 复用并扩展现有 `backend/scripts/benchmark_observation_metrics.py`，新增 `--competitors` 正整数参数（默认 10）；把当前单个 `competitor` 种子改为按数量生成的 `competitors`，不得建立第二套数据生成或计时脚本。
- [x] 在 `test_observation_metric_performance_contract.py` 增加小规模结构测试：3 个竞品、部分 Run 冻结 generation 1、项目当前 generation 2，断言 resolver 只把 generation 2 作为当前配置竞品样本，同时 SQL 查询次数不随竞品数量线性增长。
- [x] 正式基准生成 365 天 × 每天 3 Run × 30 Prompt × 8 平台，共 1,095 eligible Run、262,800 Observation；配置 target + 10 个当前竞品。保持 Observation 总数不变，在前段 Run 冻结 generation 1、后段 Run 冻结当前 generation 2，验证旧代次是查询干扰数据而不进入当前竞品分母。
- [ ] 执行 50 次冷查询，记录数据库时间和端到端时间；目标为 p95 小于 800ms。
- [x] 捕获 `EXPLAIN (ANALYZE, BUFFERS)`，断言品牌范围连接使用 0052 索引或等价高效计划，避免每品牌重复扫描 Observation。
- [x] 性能测试不得连接生产或共享验收库，不得把生成数据写入仓库。

先运行脚本结构和 SQL 次数合同：

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_observation_metric_performance_contract.py
```

再让 `DATABASE_URL` 显式指向可销毁的专用 PostgreSQL 基准库并运行现有基准载体：

```powershell
backend\.venv\Scripts\python.exe backend\scripts\benchmark_observation_metrics.py --days 365 --runs-per-day 3 --prompts 30 --platforms 8 --competitors 10 --iterations 50 --p95-ms-competitor 800
```

### 12.3 Green 与 Verify

- [x] 只根据真实 query plan 调整复合索引、CTE 或 join 次序，不为绕过阈值缩小数据集。
- [x] 再运行并发用例、性能合同和基准脚本，保存 p50/p95、SQL 计划摘要、竞品数量、generation 分布和数据库版本到发布验收记录。
- [ ] 如获提交授权，提交检查点：`perf: validate competitor scope concurrency and query plan`。

---

## Task 13：change-note、发布演练和全量验收

**文件：**

- 新增 `docs/change-notes/competitor-lifecycle-metric-scope.md`
- 修改 `docs/geo-monitor/采集任务生命周期说明.md`
- 仅在实际运行/部署步骤受影响时修改 `README.md` 或对应操作手册

### 13.1 文档交付

- [x] change-note 写明 monitor-setup 的 `competitors[].id`、GET 只返回 active 竞品、删除字段的 422、删除路由的 404、一步创建直接 active。
- [x] 写明品牌行新增 `eligible_answer_count` / `data_status`、每品牌分母、SOV 新公式、无样本 `null` 和排序规则；用 `15/30、8/10、1/5` 同时给出旧按提及次数占比与新按提及率归一化的数值差异。
- [x] 写明 Prompt/target/generation 三条版本轴、历史 Run 快照不可变、上线前后兼容 Run 可同算、恢复只算新代次。
- [x] 写明周期报告 schema v3 的重试与强制再生语义、`CALCULATION_VERSION=4`、11 个指标定义 v2。
- [x] 写明草稿表和草稿/Prompt 写 API 已彻底删除，并列出前端必须删除的调用和保存已有竞品必须回传 ID。
- [x] 将规格 14.1、14.4 的缓存 namespace 探针操作序列完整写入 change-note：旧版本预热并证明命中、记录精确旧键/载荷 SHA-256/剩余 TTL、新版本确认精确新键不存在、首次请求 miss 并回填、第二次命中且 TTL 不重置、对比业务字段、稳定期后精确键与旧 namespace 的分级清理。不得只在发布演练清单中引用而不收录正文。
- [x] 生命周期文档将“问题/平台/竞品/目标/核心词任一变化滚版本”改为新规则，并更新 Run 冻结字段、指标版本和历史旧快照边界。
- [x] 当前功能分支不直接修改两份总文档；change-note 列出集成阶段要同步的章节和 `_integration-log.md` 记录要求。

### 13.2 发布前演练

- [ ] 备份数据库和报告目录。分别统计并受控导出 `geo_project_draft`、draft PromptSet、这些 PromptSet 下的 Prompt；发布工单记录三类行数、导出文件绝对路径、SHA-256、负责人和保留期限。导出只供人工审计/恢复参考，不进入仓库且禁止自动回灌。
- [ ] 发布一次性升级公告：明确未激活项目草稿和 PromptSet 草稿会在本次升级删除，应用内不保留兼容入口；确需恢复只能由负责人使用发布前受控导出人工处理，不恢复旧表或旧 API。
- [ ] 检查无 Run 引用 draft PromptSet；检查 migration head、磁盘空间、报告目录、Worker、调度和 analytics cache 健康。发现 Run 引用 draft 时停止发布，让 0052 precheck 失败，禁止自动删除。
- [ ] 在发布工单记录真实管理端仓库和已部署 commit，不能用本仓库 `frontend/` 目录替代证据；确认已删除草稿页面/API、`activate_prompt_set`、`draft_prompt_set_id`，已有竞品保存会回传 `competitors[].id`，并能正确展示每行 `eligible_answer_count` 与 `null` 指标。
- [ ] 使用 Task 10 在执行时解析出的旧/新 namespace；当前核对值为 `geo:analytics:v2` → `geo:analytics:v3`，若实施前基线变化则记录届时实际连续版本。旧版本上选择专用测试项目、一个非写入标准窗口接口和固定参数，连续请求至旧键写入；记录精确旧键、响应载荷 SHA-256 和剩余 TTL，再请求一次并确认载荷不变且 TTL 未重置，证明真实命中旧缓存。不得扫描生产 Redis 全库。
- [ ] 进入维护窗口，停止调度、Worker 和手工 Run 创建入口，等待或按既有安全流程终止在途 Run；确认不再有旧进程写库后执行 0052 migration，再部署同步适配的后端和前端。旧应用不得在收缩迁移后恢复流量。

### 13.3 上线后 smoke 与恢复

- [ ] 依次执行 API、手工 Run、调度 Run、分析、即时报告和周期报告 smoke；手工/调度 Run 都要核对 `target_scope_version`、竞品 generation、display name 和 alias 快照，不得只检查任务成功。
- [ ] 使用发布前完全相同的缓存探针参数，通过新键生成器定位精确新键；首次请求前确认新键不存在、旧键仍存在，记录旧键 TTL。执行首次请求后确认新键已写入、旧键内容和 TTL 未刷新，并逐字段核对 `eligible_answer_count`、指标值、品牌排序、`data_status` 和 `null`。
- [ ] 记录新载荷 SHA-256 和 TTL，执行第二次相同查询；确认载荷不变、新键 TTL 未重置，证明命中新 namespace。旧 namespace 不得被新代码读取，不能用 HTTP 200 代替命中证据。
- [ ] smoke 覆盖竞品新增/改名/别名增删改与启停/disable/删除/恢复：PromptSet 仅在定义变化时滚动，恢复 generation 只加 1，旧代次排除，active 无样本保留 null，Provider 全池名次保持。
- [ ] 使用同一来源报告冻结的 Run/Prompt/平台集合，分别在竞品改名、删除和恢复前后执行 `force_regenerate=true`；逐次核对独立子版本、`supersedes_report_id`、父报告未覆盖、两代 `brand_comparison_scope.fingerprint` 和输出品牌行可审计。
- [ ] 所有 smoke 通过后恢复 Worker 和调度，并观察首批自动 Run 的冻结范围与指标；不得在验证前提前恢复写流量。
- [ ] 稳定观察期结束后只清理探针精确键。旧 namespace 的整体清理由独立、可回滚、带范围和数量审计的异步运维步骤处理，不与应用部署或 0052 migration 绑在同一动作中。
- [ ] 应用回滚只允许恢复发布前数据库/报告备份并部署对应旧版本；0052 不自动 downgrade，不能只回滚应用代码或尝试逆向迁移。

### 13.4 最终验证

- [x] 运行专项集合：

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_project_configuration.py backend\tests\geo_monitoring\test_brand_scope.py backend\tests\geo_monitoring\test_monitor_setup.py backend\tests\geo_monitoring\test_run_brand_scope_snapshot.py backend\tests\geo_monitoring\test_observation_scope.py backend\tests\geo_monitoring\test_competitor_metric_denominators.py backend\tests\geo_monitoring\test_competitor_generation_ranking.py backend\tests\geo_monitoring\test_competitor_analysis_api.py backend\tests\geo_monitoring\test_analysis_api.py backend\tests\geo_monitoring\test_brand_sentiment_analysis.py backend\tests\geo_monitoring\agents\test_graph.py backend\tests\geo_monitoring\reports\test_report_source_optimization.py backend\tests\geo_monitoring\reports\test_periodic_report_regeneration.py backend\tests\geo_monitoring\test_analytics_cache.py backend\tests\geo_monitoring\test_removed_monitor_configuration_contract.py
```

- [x] 运行监测域完整回归：

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring
```

- [x] 运行完整后端回归：（4075 passed；剩余 10 个失败为 base 存量：geo_generate/skeleton 9 个 + env-example 契约 1 个，已在 398f39b4 复现，与本分支无关）
（4075 passed；剩余 10 个失败为 base 存量：geo_generate/skeleton 9 个 + env-example 契约 1 个，已在 398f39b4 复现，与本分支无关）
```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests
```

- [x] 运行 Alembic 验证：

```powershell
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini heads
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini upgrade head --sql
```

- [x] 执行源码改动后的 CodeGraph 检查：仓库存在 `.codegraph/` 时依次运行 `codegraph status`、`codegraph sync`、`codegraph status`；当前若仍无 `.codegraph/` 则记录跳过。
- [x] 运行 `git diff --check`、敏感信息扫描、删除能力残留扫描和最终 `git status --short`；确认 diff 只包含本需求文件。
- [ ] 如获提交授权，提交最后文档检查点：`docs: document competitor lifecycle metric scope rollout`。

---

## 规格覆盖矩阵

| 规格能力 | 实施任务 | 关键验收 |
| --- | --- | --- |
| 竞品变更不滚 Prompt 版本 | 1、2 | 指纹排除竞品；monitor-setup 回归 |
| Prompt/平台/目标/核心词仍滚版本 | 1、2 | 定义变化矩阵 |
| 当前 active 竞品与生效代次 | 2、3、4 | 状态表、generation 快照、scope 交集 |
| 历史名称/别名冻结 | 3 | Run 快照和 legacy null 边界 |
| 不同监测次数同算、每品牌分母 | 4、5 | 30/10/5 数值例 |
| 无样本保留并返回 null | 5、7 | `eligible_answer_count=0`、unavailable |
| SOV 按提及率归一化 | 5 | 50/80/20 数值例 |
| Provider 全池规则 | 6 | 全池占位、followed 不重排 |
| 所有场景统一 | 7 | API/Dashboard/趋势/报告/分析 Agent/报告 Agent 交叉断言 |
| 周期报告冻结与强制再生 | 8 | schema v3、v2→v3 子版本 |
| 缓存口径切换 | 10 | 下一个未使用 namespace（当前为 v3）、首次 miss/二次 hit |
| 草稿能力彻底删除 | 9、11 | 404/422、表/字段物理删除 |
| 上线前后兼容数据同算 | 4、11 | target token 保守回填与 cohort 测试 |
| 指标定义版本与缓存失效 | 5、10 | calculation v4、11 metrics v2 |
| 并发、性能、索引 | 3、11、12 | project lock、262,800 Observation p95 |
| 文档与发布 | 13 | change-note、生命周期、备份和 smoke |

## 完成判定

只有同时满足以下条件才可宣告实施完成：

1. 规格覆盖矩阵每一行都有通过的自动化测试或已记录的发布演练证据。
2. 所有竞品指标消费方和 Agent 确定性输入使用同一品牌范围和 Metric Engine，不存在按名称猜测、读取当前 alias 重建历史事实、Agent 选择历史竞品或独立分母/SOV 公式。
3. 草稿表、草稿 API、Prompt 写 API、旧字段、旧状态和只服务于它们的代码均已删除，残留仅限 0052 迁移或历史文档审计。
4. SQLite、PostgreSQL 迁移/并发测试和固定规模性能合同按环境要求通过；未配置 PostgreSQL 时不得把 skip 表述为通过。
5. change-note、生命周期、迁移/缓存发布步骤和前端协调项完整；功能分支没有越权修改总 API/原型文档。
6. 最终 diff 无无关改动、敏感信息、乱码或空白错误；所有声称通过的命令均有本次执行的实际输出证据。
