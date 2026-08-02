# Prompt 筛选统一事实模型实施计划

> **供智能代理执行：** 必须使用 `superpowers:subagent-driven-development`（推荐）或 `superpowers:executing-plans`，按任务逐项实施。本计划使用复选框（`- [ ]`）跟踪进度。

**目标：** 建立 Observation 统一事实模型与 Metric Engine，使时间、平台、Prompt 和品牌筛选在所有确定性接口中使用同一数据来源与计算口径，同时安全兼容 Expand/Stabilize 期间的旧 Run 和在途任务。

**架构：** 新事实以 `Run × Prompt × Platform` 的 Observation 为根，采集尝试、品牌、排名、引用、情感和分析状态作为子事实；新增事实主键使用同步数据库号段服务生成严格 12 位 ID，逻辑关联不创建数据库外键。交付依次通过 ID Foundation、Fact Write、Query Core、Cutover/Stabilize 四道门禁；Contract 物理删表在稳定期后另写计划。

**技术栈：** Python 3.11、FastAPI、同步 SQLAlchemy 2.0 Session、Alembic、PostgreSQL、SQLite 测试、Pydantic、Dramatiq、Redis analytics cache、pytest。

## Global Constraints（全局约束）

- 必读设计：`docs/superpowers/specs/2026-07-30-prompt-filter-unified-fact-model-design.md`。实现与设计冲突时先停止并修订设计，不在代码里暗自选择另一种语义。
- 当前审查时 Alembic 唯一 head 为 `geo_monitoring_0028`；实施前重新运行 `alembic heads`。若已变化，先基于最新 head 调整 revision/down_revision，不制造分叉 head。
- 现有 `BaseModel` 和旧表继续使用数据库自增 ID 与既有外键；只为新增事实表引入独立号段 ID 基类。
- 新事实主键固定为 `100000000000..999999999999` 的 12 位十进制 `BIGINT`，`autoincrement=false`，无 identity、sequence、`nextval`、Python default 或数据库 default。
- ID 结构固定为 `2 位环境 namespace + 10 位环境内序号`；`ID_SEGMENT_NAMESPACE` 必须是全局登记且不重复的 `10..99`，所有事实共用 `biz_tag=geo_fact_v1`，每段固定 `10_000` 个 ID。
- 号段公共接口是同步 `next_id()` / `next_ids()`。现有异步采集协程调用同一同步核心，不新增第二套异步游标，也不把同步 Run/Repository 链路整体改成 `async`。
- 本次新增事实表和 `geo_id_segment` 不创建任何数据库 `FOREIGN KEY`；必须保留 `PRIMARY KEY/UNIQUE/NOT NULL/CHECK` 与所有逻辑关联索引。
- 旧业务数据不回填。Cutover 后 canonical 页面只展示新事实 Run；首次 Cutover 不实现 Observation 到旧 QueryTask/Answer 的镜像。
- Expand/Stabilize 期间旧、新 Run 按创建时冻结的 `fact_schema_version` 路由；部署前已入队消息、在途 QueryTask、ProviderBatch、轮询、回调和停止监测必须继续工作。
- 采集任务终态时沿用当前逻辑先写 `status/collection_status/completed_at/finished_at`，随后分析；分析终态后执行完整性门禁。完整性失败不得篡改真实采集或分析状态。
- 多 Prompt 和同一自然日多个兼容 Run 都先合并 Observation，再计算分子、分母和排名；禁止平均单 Prompt/单 Run 比率或名次。
- 历史范围以锚点 Run 选择版本兼容 cohort；不兼容 Run 排除并返回 `excluded_incompatible_run_count`，不得静默混算。
- 品牌指标使用 `organic_brand`，引用和会话使用 `all_valid`，目标品牌情感使用固定分母 `brand_directed_valid`。
- SOV 使用品牌提及 Observation 数，不使用原文 `mention_count`；综合排名复用 `analysis/comprehensive_rankings.py` 的指标排序键和 competition ranking。
- 业务读取 Cutover 前必须通过 PostgreSQL 高频规模冷查询性能门禁；Redis 命中不得作为 p95 结果。
- 外部 Provider/LLM 调用不得位于数据库长事务内；自动化测试不得连接真实平台或产生付费调用。
- 所有后端 Python、pytest、Alembic 命令使用 `backend\.venv\Scripts\*.exe`。
- 未经用户明确授权不得创建/切换分支、提交、推送或创建 PR。每个任务的提交命令只可在授权后执行，并且必须精确暂存文件。
- 当前不是 `test` 集成分支：不得直接修改 `docs/API接口文档.md`、`docs/原型功能_API映射整合精简版.md` 或 `docs/change-notes/_integration-log.md`；接口变化写入新 change-note，生命周期等专项文档按实际影响更新。
- 首次 Cutover 计划不创建固定 `0031` 或其它 Contract 删除迁移。稳定期结束后必须基于届时最新代码、head 和数据库依赖另写独立计划。

## 阶段门禁

| 阶段 | 包含任务 | 进入下一阶段的必要证据 |
| --- | --- | --- |
| A. ID Foundation | Task 0–3 | 同步号段并发唯一、0029 Expand schema、API/Worker/Scheduler readiness 全部通过 |
| B. Fact Write | Task 4–9 | 至少一个新 schema Run 完成采集、分析、完整性；旧/新消息与 Provider 回调并存测试通过 |
| C. Query Core | Task 10–12 | 黄金数据口径一致，PostgreSQL 冷查询前置性能门禁通过 |
| D. Cutover/Stabilize | Task 13–19 | 全读取器同源、0030 非破坏性迁移、完整回归、文档与稳定期监控证据齐全 |

## 文件职责

- `backend/app/core/id_generator.py`：12 位 ID 常量、同步本地游标、线程锁和统一取号入口。
- `backend/app/core/id_generator_runtime.py`：号段记录初始化/校验、独立短事务领取和健康状态。
- `backend/app/models/segment_id.py`：仅供新事实模型继承的非自增主键抽象基类。
- `backend/app/models/id_segment.py`：`geo_id_segment` 复合主键 ORM。
- `backend/app/worker/id_generator_middleware.py`：每个 Dramatiq 子进程的生成器生命周期。
- `backend/app/geo_monitoring/observation_models.py`：Observation、Attempt、品牌、引用、情感、状态和 PlatformInsight ORM。
- `backend/app/geo_monitoring/collection_messages.py`：新 schema 采集消息的版本化、可序列化契约；旧 actor 参数保持兼容。
- `backend/app/geo_monitoring/repositories/observations.py`：Observation/Attempt 的同步认领与短事务持久化。
- `backend/app/geo_monitoring/repositories/brand_facts.py`：BrandIdentity、RunBrandScope、ObservationBrand 与别名持久化。
- `backend/app/geo_monitoring/services/fact_normalization.py`：本地/Provider 品牌、排名和引用规范化。
- `backend/app/geo_monitoring/services/fact_integrity.py`：无外键事实完整性和发布门禁。
- `backend/app/geo_monitoring/services/observation_scope.py`：candidate、版本 cohort、筛选校验和双缓存指纹。
- `backend/app/geo_monitoring/analysis/metric_registry.py`：不可变指标元数据与受控 executor code。
- `backend/app/geo_monitoring/services/metric_engine.py`：样本池、比率、质量元数据和情感结果聚合。
- `backend/app/geo_monitoring/services/brand_ranking_engine.py`：排名得分、SOV 和综合排名。
- `backend/scripts/validate_observation_fact_import.py`：跨环境 staging 的只读冲突、孤儿和 namespace 门禁。
- `backend/scripts/benchmark_observation_metrics.py`：PostgreSQL 高频数据、冷查询和执行计划门禁。

---

### Task 0：建立实施基线和旧行为 characterization

**文件：**

- Read: `docs/superpowers/specs/2026-07-30-prompt-filter-unified-fact-model-design.md`
- Test: `backend/tests/geo_monitoring/test_run_lifecycle.py`
- Test: `backend/tests/geo_monitoring/test_molizhishu_provider_batch.py`
- Test: `backend/tests/geo_monitoring/test_molizhishu_callback.py`
- Test: `backend/tests/geo_monitoring/test_analysis_scope.py`
- Test: `backend/tests/geo_monitoring/analysis/test_brands.py`
- Test: `backend/tests/geo_monitoring/analysis/test_comprehensive_rankings.py`

**接口：**

- Consumes: 当前 `geo_monitoring_0028` schema、现有 Run 生命周期、旧消息/回调和确定性指标实现。
- Produces: 可重复的基线命令输出；不修改代码和文档。

- [ ] **Step 1：确认工作树、分支和迁移 head**

```powershell
git branch --show-current
git status --short
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini heads
```

Expected: 明确记录当前分支和已有改动；Alembic 只有一个 head。目标两份文档是用户草稿，不得覆盖为历史版本。

- [ ] **Step 2：运行生命周期和 Provider characterization**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_run_lifecycle.py backend\tests\geo_monitoring\test_molizhishu_provider_batch.py backend\tests\geo_monitoring\test_molizhishu_callback.py
```

Expected: 现有采集终态先设置 `completed_at`，随后分析；轮询、回调、迟到恢复和停止监测基线通过。若失败，先按 `superpowers:systematic-debugging` 定位，不在本计划中掩盖。

- [ ] **Step 3：运行范围和指标 characterization**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_analysis_scope.py backend\tests\geo_monitoring\analysis\test_brands.py backend\tests\geo_monitoring\analysis\test_comprehensive_rankings.py
```

Expected: 记录当前 daily-latest 行为、SOV 的提及对话数口径、综合排名排序键和 competition ranking；后续 RED 测试必须证明有意改变的是范围选择，不是这些既有公式。

- [ ] **Step 4：记录检查点，不提交**

```powershell
git status --short
git diff --check
```

Expected: Task 0 不产生文件改动或提交。

---

### Task 1：实现同步 12 位号段核心

**文件：**

- Create: `backend/app/core/id_generator.py`
- Create: `backend/app/core/id_generator_runtime.py`
- Create: `backend/app/models/segment_id.py`
- Create: `backend/app/models/id_segment.py`
- Modify: `backend/app/core/config.py`
- Modify: `.env.example`
- Create: `backend/tests/test_id_generator.py`
- Create: `backend/tests/test_id_generator_runtime.py`
- Modify: `backend/tests/test_config.py`
- Modify: `backend/tests/conftest.py`

**接口：**

- Consumes: `SessionLocal`/session factory、`Settings.ID_SEGMENT_NAMESPACE`。
- Produces: `SegmentIdGenerator.next_id() -> int`、`next_ids(count: int) -> list[int]`、`initialize_id_generator(session_factory) -> SegmentIdGenerator`、`get_id_generator() -> SegmentIdGenerator`、模块级 `next_segment_id() -> int`、`next_segment_ids(count: int) -> list[int]`、`id_generator_health() -> dict[str, object]`。

- [ ] **Step 1：写同步边界、批量跨段和并发 RED 测试**

```python
def test_segment_ids_stay_in_namespace(segment_generator):
    ids = segment_generator.next_ids(10_001)
    assert ids[0] == 120_000_000_000
    assert ids[-1] == 120_000_010_000
    assert len(ids) == len(set(ids))
    assert all(120_000_000_000 <= value <= 129_999_999_999 for value in ids)


def test_concurrent_generators_reserve_disjoint_segments(generator_factory):
    with ThreadPoolExecutor(max_workers=2) as pool:
        left = pool.submit(generator_factory(namespace=12).next_ids, 10_000)
        right = pool.submit(generator_factory(namespace=12).next_ids, 10_000)
    assert set(left.result()).isdisjoint(right.result())
```

同时覆盖：`count <= 0`、最后一段、耗尽、业务回滚不回收、配置命名空间与表记录不一致、PostgreSQL `UPDATE ... RETURNING` 并发领取。SQLite 只验证事务结果语义，不能替代 PostgreSQL 原子性证据。

- [ ] **Step 2：运行测试确认 RED**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\test_id_generator.py backend\tests\test_id_generator_runtime.py backend\tests\test_config.py -k "segment or namespace"
```

Expected: 因号段模块、模型和配置字段不存在而失败。

- [ ] **Step 3：实现同步常量、本地游标和独立领取事务**

```python
MIN_NAMESPACE = 10
MAX_NAMESPACE = 99
NAMESPACE_FACTOR = 10_000_000_000
SEGMENT_SIZE = 10_000
MIN_FACT_ID = 100_000_000_000
MAX_FACT_ID = 999_999_999_999


class SegmentIdGenerator:
    def next_id(self) -> int:
        return self.next_ids(1)[0]

    def next_ids(self, count: int) -> list[int]:
        if count <= 0:
            raise ValueError("count must be positive")
        with self._lock:
            return self._consume_or_reserve(count)
```

`_reserve_segment()` 每次创建独立同步 Session，执行单条原子 `UPDATE ... RETURNING` 并在任何 ID 被使用前提交。`IdSegmentAllocation` 使用 `(biz_tag, namespace)` 复合主键；`SegmentIdBaseModel` 只覆盖 `id` 为无默认值、非自增 `BIGINT PRIMARY KEY`，每个事实表在自身 `__table_args__` 声明命名唯一的 12 位范围检查。

- [ ] **Step 4：接入配置而不改变旧 BaseModel**

```python
ID_SEGMENT_NAMESPACE: int

@field_validator("ID_SEGMENT_NAMESPACE")
@classmethod
def validate_id_segment_namespace(cls, value: int) -> int:
    if not 10 <= value <= 99:
        raise ValueError("ID_SEGMENT_NAMESPACE must be between 10 and 99")
    return value
```

`.env.example` 使用非生产示例值并注明必须全局登记；`backend/tests/conftest.py` 在应用配置首次 import 前显式注入隔离的测试 namespace，单项配置测试再覆盖边界值，不能读取开发机隐式环境变量。不得修改 `BaseModel.id`。

- [ ] **Step 5：运行 GREEN 与精确检查**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\test_id_generator.py backend\tests\test_id_generator_runtime.py backend\tests\test_config.py
git diff --check
```

Expected: 同步接口、边界、并发和失败语义通过；测试名称和生产接口中不存在 `async def next_*`。

- [ ] **Step 6：授权后精确提交**

```powershell
git add backend/app/core/id_generator.py backend/app/core/id_generator_runtime.py backend/app/models/segment_id.py backend/app/models/id_segment.py backend/app/core/config.py .env.example backend/tests/test_id_generator.py backend/tests/test_id_generator_runtime.py backend/tests/test_config.py backend/tests/conftest.py
git commit -m "feat(core): add synchronous segment id generator"
```

---

### Task 2：新增 Observation ORM 与 0029 Expand 迁移

**文件：**

- Create: `backend/app/geo_monitoring/observation_models.py`
- Modify: `backend/app/geo_monitoring/models.py`
- Modify: `backend/alembic/env.py`
- Create: `backend/alembic/versions/20260730_0029-geo_monitoring_0029_observation_facts.py`
- Create: `backend/scripts/validate_observation_fact_import.py`
- Create: `backend/tests/geo_monitoring/test_observation_models.py`
- Create: `backend/tests/geo_monitoring/test_expand_schema_compatibility.py`
- Create: `backend/tests/geo_monitoring/test_fact_import_validation.py`

**接口：**

- Consumes: `SegmentIdBaseModel`、`IdSegmentAllocation`。
- Produces: `Observation`、`CollectionAttempt`、`BrandIdentity`、`BrandIdentityAlias`、`RunBrandScope`、`ObservationBrand`、`ObservationCitation`、`ObservationSentimentPhrase`、`ObservationAnalysisState`、`PlatformInsight`；MonitorRun 可空版本/完整性字段；Alembic revision `geo_monitoring_0029`；`StagedFactManifest`、`validate_fact_import_staging(...) -> FactImportValidationReport`、私有 `count_import_issue(...) -> int` 和 `sample_import_issue_ids(...) -> tuple[int, ...]`。

- [ ] **Step 1：写模型和迁移 RED 测试**

```python
def test_analysis_state_uses_two_portable_partial_unique_indexes():
    table = ObservationAnalysisState.__table__
    names = {index.name for index in table.indexes if index.unique}
    assert names == {
        "uq_geo_analysis_state_observation_analyzer",
        "uq_geo_analysis_state_brand_analyzer",
    }


def test_new_fact_tables_have_no_foreign_keys():
    for table in NEW_FACT_TABLES:
        assert not table.foreign_key_constraints
```

同时断言所有事实 `id` 无默认值/自增、12 位检查存在；逻辑新事实 ID 列有范围检查；旧 `project_id/run_id/prompt_id` 不错误套用 12 位检查；唯一键和索引与设计第 5、14 节一致；`PlatformInsight` 不含确定性 KPI 列。

导入验证测试构造主键冲突、namespace 冲突、孤儿、跨 Run/跨项目关联、业务唯一键冲突和包含 `geo_id_segment` 的非法 manifest，逐项断言稳定 issue code 且 `passed=false`。

- [ ] **Step 2：运行测试确认 RED**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_observation_models.py backend\tests\geo_monitoring\test_expand_schema_compatibility.py backend\tests\geo_monitoring\test_fact_import_validation.py
```

Expected: 因新模型和 0029 revision 不存在而失败。

- [ ] **Step 3：实现 ORM 约束**

```python
class ObservationAnalysisState(SegmentIdBaseModel):
    __tablename__ = "geo_observation_analysis_state"
    __table_args__ = (
        CheckConstraint(
            "(analyzer_code IN ('brand', 'citation') AND observation_brand_id IS NULL) "
            "OR (analyzer_code = 'sentiment' AND observation_brand_id IS NOT NULL)",
            name="ck_geo_analysis_state_target_kind",
        ),
        Index(
            "uq_geo_analysis_state_observation_analyzer",
            "observation_id",
            "analyzer_code",
            unique=True,
            postgresql_where=text("observation_brand_id IS NULL"),
            sqlite_where=text("observation_brand_id IS NULL"),
        ),
        Index(
            "uq_geo_analysis_state_brand_analyzer",
            "observation_id",
            "analyzer_code",
            "observation_brand_id",
            unique=True,
            postgresql_where=text("observation_brand_id IS NOT NULL"),
            sqlite_where=text("observation_brand_id IS NOT NULL"),
        ),
    )
```

`CollectionAttempt` 对 `(provider_mode, provider_task_id, provider_subtask_id)` 建非空条件唯一索引；BrandIdentity 唯一键包含 `normalization_version`；BrandIdentityAlias 同时保护项目版本归一化键和身份内原始别名幂等。

- [ ] **Step 4：编写只增不删的 0029 migration**

```python
revision = "geo_monitoring_0029"
down_revision = "geo_monitoring_0028"
```

迁移创建 `geo_id_segment` 和全部新表，给 MonitorRun 增加可空版本/完整性字段；不插入环境 namespace，不复制旧数据，不删除、重命名或改变旧表，不产生任何新 `FOREIGN KEY`、identity、sequence 或 `nextval`。`backend/alembic/env.py` 显式导入 `observation_models` 以纳入 metadata。

- [ ] **Step 5：实现跨环境 staging 只读验证器**

```python
@dataclass(frozen=True)
class FactImportValidationReport:
    passed: bool
    issue_counts: Mapping[str, int]
    sampled_ids: Mapping[str, tuple[int, ...]]


def validate_fact_import_staging(
    db: Session,
    manifest: StagedFactManifest,
) -> FactImportValidationReport:
    issue_codes = (
        "ID_SEGMENT_STATE_MUST_NOT_BE_IMPORTED",
        "PRIMARY_KEY_CONFLICT",
        "NAMESPACE_CONFLICT",
        "ORPHAN_LOGICAL_PARENT",
        "CROSS_RUN_RELATION",
        "CROSS_PROJECT_RELATION",
        "BUSINESS_UNIQUE_CONFLICT",
    )
    counts = {
        code: count_import_issue(db, manifest, code)
        for code in issue_codes
    }
    samples = {
        code: sample_import_issue_ids(db, manifest, code, limit=20)
        for code, count in counts.items()
        if count
    }
    return FactImportValidationReport(
        passed=not any(counts.values()),
        issue_counts=counts,
        sampled_ids=samples,
    )
```

两个私有 helper 分别使用 `SELECT count(*)` 和带 `LIMIT 20` 的 anti-join/等值 join 查询每个固定 issue code；它们只读 staging 和目标库，不执行 INSERT/UPDATE/DELETE，不重编号 ID。所有可互迁环境 namespace 未登记或 manifest 混入当前目标 namespace 时拒绝放行。

- [ ] **Step 6：验证 GREEN、离线 SQL和导入契约**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_observation_models.py backend\tests\geo_monitoring\test_expand_schema_compatibility.py backend\tests\geo_monitoring\test_fact_import_validation.py backend\tests\geo_monitoring\test_models.py
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini heads
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini upgrade head --sql
git diff --check
```

Expected: 唯一 head 为 0029；SQL 只扩展结构；旧表仍保留自增和既有外键，新表无自增和外键。

- [ ] **Step 7：授权后精确提交**

```powershell
git add backend/app/geo_monitoring/observation_models.py backend/app/geo_monitoring/models.py backend/alembic/env.py backend/alembic/versions/20260730_0029-geo_monitoring_0029_observation_facts.py backend/scripts/validate_observation_fact_import.py backend/tests/geo_monitoring/test_observation_models.py backend/tests/geo_monitoring/test_expand_schema_compatibility.py backend/tests/geo_monitoring/test_fact_import_validation.py
git commit -m "feat(geo): add observation fact schema"
```

---

### Task 3：接入 API、Worker、Scheduler 的号段生命周期和 readiness

**文件：**

- Create: `backend/app/worker/id_generator_middleware.py`
- Modify: `backend/app/core/readiness.py`
- Modify: `backend/app/main.py`
- Modify: `backend/app/worker/broker.py`
- Modify: `backend/app/scheduler/main.py`
- Modify: `backend/tests/test_readiness.py`
- Create: `backend/tests/worker/test_id_generator_process_lifecycle.py`
- Create: `backend/tests/scheduler/test_id_generator_startup.py`

**接口：**

- Consumes: Task 1 的同步 `initialize_id_generator()`、`id_generator_health()`、`shutdown_id_generator()`。
- Produces: 每个 API/Worker/Scheduler 进程各自的本地游标；readiness `id_generator` 项。

- [ ] **Step 1：写进程生命周期 RED 测试**

```python
def test_worker_initializes_generator_after_process_boot(middleware, runtime):
    middleware.after_process_boot(None)
    assert runtime.health()["status"] == "ready"


def test_readiness_is_not_ready_when_local_segment_exhausted(client, runtime):
    runtime.force_exhausted()
    response = client.get("/ready")
    assert response.status_code == 503
    assert response.json()["checks"]["id_generator"]["status"] == "not_ready"
```

另测：API lifespan 初始化/关闭；每个 Dramatiq 子进程不继承父进程游标；Scheduler 在注册任务前初始化；配置/范围不一致时启动非零退出；本地仍有余量而数据库暂不可用时状态为 `degraded`。

- [ ] **Step 2：运行测试确认 RED**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\test_readiness.py backend\tests\worker\test_id_generator_process_lifecycle.py backend\tests\scheduler\test_id_generator_startup.py
```

Expected: 因 middleware 和生命周期接入不存在而失败。

- [ ] **Step 3：实现单进程单游标生命周期**

```python
class IdGeneratorMiddleware(dramatiq.Middleware):
    def after_process_boot(self, broker):
        initialize_id_generator(SessionLocal)

    def before_process_shutdown(self, broker):
        shutdown_id_generator()
```

FastAPI lifespan 和 Scheduler 调用同一同步初始化函数；不得在模块 import 或 Worker 父进程阶段提前领取并共享号段。readiness 区分 `ready/degraded/not_ready`，但数据库整体状态仍由既有 database check 报告。

- [ ] **Step 4：运行 GREEN**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\test_readiness.py backend\tests\worker\test_id_generator_process_lifecycle.py backend\tests\scheduler\test_id_generator_startup.py
git diff --check
```

Expected: API、Worker 和 Scheduler 生命周期测试全部通过，且没有异步取号接口。

- [ ] **Step 5：阶段 A 审查与授权后提交**

```powershell
git add backend/app/worker/id_generator_middleware.py backend/app/core/readiness.py backend/app/main.py backend/app/worker/broker.py backend/app/scheduler/main.py backend/tests/test_readiness.py backend/tests/worker/test_id_generator_process_lifecycle.py backend/tests/scheduler/test_id_generator_startup.py
git commit -m "feat(runtime): initialize segment ids per process"
```

阶段 A gate：重新执行 Task 1–3 全部测试与 0029 离线 SQL；任一失败不得开始 Fact Write。

---

### Task 4：按 Run 版本冻结品牌范围并预创建 Observation

**文件：**

- Create: `backend/app/geo_monitoring/collection_messages.py`
- Create: `backend/app/geo_monitoring/repositories/observations.py`
- Create: `backend/app/geo_monitoring/repositories/brand_facts.py`
- Modify: `backend/app/geo_monitoring/services/brand_matcher.py`
- Modify: `backend/app/geo_monitoring/services/prompts.py`
- Modify: `backend/app/geo_monitoring/services/runs.py`
- Modify: `backend/app/geo_monitoring/repositories/runs.py`
- Modify: `backend/app/core/config.py`
- Modify: `.env.example`
- Create: `backend/tests/geo_monitoring/observation_factories.py`
- Modify: `backend/tests/geo_monitoring/services/test_brand_matcher.py`
- Modify: `backend/tests/geo_monitoring/test_prompts.py`
- Modify: `backend/tests/geo_monitoring/test_runs.py`

**接口：**

- Consumes: 同步 `next_segment_id()`/`next_segment_ids()`、Task 2 ORM、现有 `match_brand_text`。
- Produces: `FactTaskMessage(fact_schema_version: int, entity_id: int)`、`freeze_prompt_target_brand_match(...) -> PromptBrandMatch`、同步 `freeze_run_brand_scope(...) -> list[RunBrandScope]`、同步 `create_observation_matrix(...) -> list[Observation]`、`GEO_FACT_WRITE_ENABLED: bool`。

- [ ] **Step 1：写 Run 边界和矩阵 RED 测试**

```python
def test_new_schema_run_freezes_version_and_observation_matrix(db, run_payload, fact_write_enabled):
    fact_write_enabled(True)
    run = create_run(db, run_payload)
    rows = list_observations(db, run.id)
    assert run.fact_schema_version == CURRENT_FACT_SCHEMA_VERSION
    assert run.fact_integrity_status == "pending"
    assert len(rows) == 30 * 8
    assert len({row.id for row in rows}) == len(rows)


def test_legacy_run_keeps_old_task_path(db, run_payload, fact_write_enabled):
    fact_write_enabled(False)
    run = create_run(db, run_payload)
    assert run.fact_schema_version is None
    assert list_observations(db, run.id) == []
    assert count_query_tasks(db, run.id) == 30 * 8
```

补测目标品牌 canonical name、启用别名、人工/上游 `contains_brand=true`、NFKC/casefold、中文/拉丁边界、竞品名、停用别名和短别名误判；冻结证据必须含 manual flag、原始/归一化命中词、类型和版本。

- [ ] **Step 2：运行测试确认 RED**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_runs.py -k "fact_schema or observation or brand_scope"
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\services\test_brand_matcher.py backend\tests\geo_monitoring\test_prompts.py
```

Expected: 新 Run 版本路由、Repository 和 Observation 矩阵不存在而失败。

- [ ] **Step 3：实现同步冻结与批量取号**

```python
def create_observation_matrix(
    db: Session,
    run: MonitorRun,
    prompts: Sequence[Prompt],
    platforms: Sequence[AIPlatform],
    matches: Mapping[int, PromptBrandMatch],
) -> list[Observation]:
    pairs = [(prompt, platform) for prompt in prompts for platform in platforms]
    ids = next_segment_ids(len(pairs))
    rows = [
        Observation(
            id=fact_id,
            project_id=run.project_id,
            run_id=run.id,
            prompt_id=prompt.id,
            platform_code=platform.platform_code,
            status="pending",
            is_valid=False,
            contains_brand=matches[prompt.id].contains_brand,
            contains_brand_match_json=matches[prompt.id].evidence,
            normalization_version=run.normalization_version,
        )
        for fact_id, (prompt, platform) in zip(ids, pairs, strict=True)
    ]
    db.add_all(rows)
    return rows
```

`create_run()` 的公开签名保持同步且不增加测试专用参数。`GEO_FACT_WRITE_ENABLED` 通过 Settings/测试配置覆盖；开关只在创建事务内决定旧/新 schema。新 schema 写全部版本和品牌范围，旧 schema 行保持新字段为空。禁止在 Run 创建后按当前配置重新判断路径；`.env.example` 初始值为 `false`，Cutover 发布时才由部署配置切为 `true`。

- [ ] **Step 4：定义版本化新消息且保留旧 actor 契约**

```python
@dataclass(frozen=True)
class FactTaskMessage:
    fact_schema_version: int
    entity_id: int

    def actor_args(self) -> tuple[int, int]:
        return self.entity_id, self.fact_schema_version
```

旧 `collect_query_task(task_id)` 的 actor 名称和单整数参数不得删除或改签名；新 Observation 在 Task 5 使用独立 actor。消息反序列化必须拒绝非当前正整数版本和非 12 位 Observation ID。

- [ ] **Step 5：运行 GREEN 与幂等验证**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_runs.py backend\tests\geo_monitoring\services\test_brand_matcher.py backend\tests\geo_monitoring\test_prompts.py backend\tests\geo_monitoring\test_collection_contract.py
git diff --check
```

Expected: 重复初始化不增加 Observation/RunBrandScope；旧 schema Run 行为保持原样。

- [ ] **Step 6：授权后精确提交**

```powershell
git add backend/app/geo_monitoring/collection_messages.py backend/app/geo_monitoring/repositories/observations.py backend/app/geo_monitoring/repositories/brand_facts.py backend/app/geo_monitoring/services/brand_matcher.py backend/app/geo_monitoring/services/prompts.py backend/app/geo_monitoring/services/runs.py backend/app/geo_monitoring/repositories/runs.py backend/app/core/config.py .env.example backend/tests/geo_monitoring/observation_factories.py backend/tests/geo_monitoring/services/test_brand_matcher.py backend/tests/geo_monitoring/test_prompts.py backend/tests/geo_monitoring/test_runs.py
git commit -m "feat(geo): freeze versioned observation runs"
```

---

### Task 5：新增官方平台 Observation 采集路径并保留旧消息

**文件：**

- Modify: `backend/app/geo_monitoring/repositories/observations.py`
- Modify: `backend/app/geo_monitoring/services/collection.py`
- Modify: `backend/app/worker/actors/collection.py`
- Modify: `backend/app/geo_monitoring/services/runs.py`
- Modify: `backend/tests/geo_monitoring/test_collection_contract.py`
- Modify: `backend/tests/geo_monitoring/test_run_lifecycle.py`
- Modify: `backend/tests/geo_monitoring/test_platform_collection_options.py`

**接口：**

- Consumes: `FactTaskMessage`、同步号段服务、Observation ORM。
- Produces: `collect_observation(observation_id: int, fact_schema_version: int)` actor、`claim_observation(observation_id: int) -> ObservationSnapshot | None`、`start_attempt(snapshot: ObservationSnapshot, attempt_id: int) -> CollectionAttempt`、`persist_observation_success(snapshot: ObservationSnapshot, answer: PlatformAnswer) -> None`、`persist_observation_failure(snapshot: ObservationSnapshot, error: CollectionError) -> None`、异步 `execute_observation(observation_id: int) -> ObservationExecutionResult`。

- [ ] **Step 1：写官方新旧消息并存 RED 测试**

```python
def test_legacy_actor_message_still_collects_query_task(broker, legacy_task):
    broker.enqueue("collect_query_task", legacy_task.id)
    assert run_worker_once(broker).outcome == "success"


def test_new_actor_writes_one_observation_and_new_attempt(broker, observation):
    broker.enqueue("collect_observation", observation.id, CURRENT_FACT_SCHEMA_VERSION)
    run_worker_once(broker)
    assert observation.status == "success"
    assert observation_attempt_count(observation.id) == 1
```

补测重复消息只返回 ignored；每次真实重试创建新 12 位 Attempt、不创建第二个 Observation；消息版本与 Run 不一致直接失败且不调用平台；空回答写明确 `invalid_reason`。

- [ ] **Step 2：运行测试确认 RED**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_collection_contract.py backend\tests\geo_monitoring\test_run_lifecycle.py -k "observation or legacy_actor or schema_version"
```

Expected: 新 actor、认领和持久化接口不存在而失败，旧 actor characterization 继续通过。

- [ ] **Step 3：实现短事务认领、外部调用和结果写回**

```python
async def execute_observation(observation_id: int) -> ObservationExecutionResult:
    snapshot = claim_observation(observation_id)
    if snapshot is None:
        return ObservationExecutionResult(outcome="ignored")
    attempt_id = next_segment_id()
    start_attempt(snapshot, attempt_id=attempt_id)
    try:
        answer = await collect_platform_answer(snapshot)
    except Exception as exc:
        persist_observation_failure(snapshot, normalize_collection_error(exc))
        return ObservationExecutionResult(outcome="failed")
    persist_observation_success(snapshot, answer)
    return ObservationExecutionResult(outcome="success")
```

号段领取、认领事务、外部调用、成功/失败写回必须相互分离；外部调用期间不持有数据库事务。`collect_query_task` 与 `execute_query_task` 保留至未来 Contract，不转调新事实。

- [ ] **Step 4：让 Run 聚合按 fact_schema_version 选择计数源**

```python
def refresh_run_aggregation(db: Session, run: MonitorRun) -> MonitorRun:
    counts = (
        count_observations_by_status(db, run.id)
        if run.fact_schema_version == CURRENT_FACT_SCHEMA_VERSION
        else count_query_tasks_by_status(db, run.id)
    )
    return apply_collection_counts(run, counts, now=now_store())
```

沿用当前终态和 `completed_at` 语义。新 schema Run 终态后仍按现有 `maybe_enqueue_run_analysis` 触发分析；不得等待事实完整性后才设置采集终态。

- [ ] **Step 5：运行 GREEN**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_collection_contract.py backend\tests\geo_monitoring\test_run_lifecycle.py backend\tests\geo_monitoring\test_platform_collection_options.py
git diff --check
```

- [ ] **Step 6：授权后精确提交**

```powershell
git add backend/app/geo_monitoring/repositories/observations.py backend/app/geo_monitoring/services/collection.py backend/app/worker/actors/collection.py backend/app/geo_monitoring/services/runs.py backend/tests/geo_monitoring/test_collection_contract.py backend/tests/geo_monitoring/test_run_lifecycle.py backend/tests/geo_monitoring/test_platform_collection_options.py
git commit -m "feat(collection): collect versioned observations"
```

---

### Task 6：切换新 schema ProviderBatch、轮询、回调和停止监测

**文件：**

- Modify: `backend/app/geo_monitoring/services/provider_batches.py`
- Modify: `backend/app/geo_monitoring/services/collection.py`
- Modify: `backend/app/geo_monitoring/adapters/molizhishu.py`
- Modify: `backend/tests/geo_monitoring/test_molizhishu_provider_batch.py`
- Modify: `backend/tests/geo_monitoring/test_molizhishu_collection.py`
- Modify: `backend/tests/geo_monitoring/test_molizhishu_callback.py`
- Modify: `backend/tests/geo_monitoring/test_stop_monitoring.py`

**接口：**

- Consumes: Observation/Attempt Repository、现有 legacy QueryTask ProviderBatch 流程。
- Produces: 互斥 `ProviderBatchItem.query_task_id | observation_id`、`find_attempt_by_provider_ids(...)`、按 Run 版本路由的 poll/callback/late-recovery/stop。

- [ ] **Step 1：写在途兼容和幂等 RED 测试**

```python
def test_provider_batch_item_requires_exactly_one_entity_id():
    with pytest.raises(ValueError):
        ProviderBatchItem(query_task_id=1, observation_id=100_000_000_000, ...)


def test_callback_prefers_attempt_then_falls_back_to_legacy_task(client, mixed_batches):
    new_result = post_new_observation_callback(client, mixed_batches.new)
    legacy_result = post_legacy_query_task_callback(client, mixed_batches.legacy)
    assert new_result["outcome"] == "success"
    assert legacy_result["outcome"] == "success"
```

补测 poll/callback 并发、重复回调、final sweep、迟到结果恢复、软删除 Run、停止监测，以及 `(provider_mode, task_id, subtask_id)` 唯一冲突。新路径不能用 `ORDER BY id DESC LIMIT 1` 规避重复 Attempt。

- [ ] **Step 2：运行测试确认 RED**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_molizhishu_provider_batch.py backend\tests\geo_monitoring\test_molizhishu_callback.py backend\tests\geo_monitoring\test_stop_monitoring.py -k "observation or legacy or callback"
```

- [ ] **Step 3：实现互斥 batch item 和新 Attempt 映射**

```python
@dataclass(frozen=True)
class ProviderBatchItem:
    prompt_id: int
    platform_code: str
    prompt_text: str
    molizhishu_platform: str
    mode: str
    screenshot: int
    query_task_id: int | None = None
    observation_id: int | None = None

    def __post_init__(self) -> None:
        if (self.query_task_id is None) == (self.observation_id is None):
            raise ValueError("exactly one batch entity id is required")
```

新 schema 批次分配时预创建 Attempt 并保存 Provider IDs；旧批次 JSON/数据库行继续保留 `query_task_id`。回调先按唯一 Provider key 查 Attempt，未命中才走现有 legacy 查找；不得把旧回调误绑定到新 Run。

- [ ] **Step 4：实现 poll/callback/stop 的版本化分派**

```python
def route_provider_result(db: Session, resolved: ResolvedProviderTarget, payload: dict) -> str:
    if resolved.observation_id is not None:
        return apply_observation_provider_result(db, resolved, payload)
    return apply_legacy_query_task_result(db, resolved, payload)
```

两条路径复用 adapter 归一化，不互相回写事实。新 Observation 成功幂等键是 Observation + Attempt 唯一约束；旧路径保持现有语义直到未来 Contract。

- [ ] **Step 5：运行 GREEN**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_molizhishu_provider_batch.py backend\tests\geo_monitoring\test_molizhishu_collection.py backend\tests\geo_monitoring\test_molizhishu_callback.py backend\tests\geo_monitoring\test_stop_monitoring.py
git diff --check
```

- [ ] **Step 6：授权后精确提交**

```powershell
git add backend/app/geo_monitoring/services/provider_batches.py backend/app/geo_monitoring/services/collection.py backend/app/geo_monitoring/adapters/molizhishu.py backend/tests/geo_monitoring/test_molizhishu_provider_batch.py backend/tests/geo_monitoring/test_molizhishu_collection.py backend/tests/geo_monitoring/test_molizhishu_callback.py backend/tests/geo_monitoring/test_stop_monitoring.py
git commit -m "feat(collection): route provider results by fact version"
```

---

### Task 7：归一化品牌、统一排名和引用事实

**文件：**

- Create: `backend/app/geo_monitoring/services/fact_normalization.py`
- Modify: `backend/app/geo_monitoring/repositories/brand_facts.py`
- Modify: `backend/app/geo_monitoring/repositories/observations.py`
- Modify: `backend/app/geo_monitoring/analysis/provider_rankings.py`
- Modify: `backend/app/geo_monitoring/analysis/brands.py`
- Modify: `backend/app/geo_monitoring/services/domain_source_types.py`
- Modify: `backend/app/geo_monitoring/agents/nodes.py`
- Create: `backend/tests/geo_monitoring/test_fact_normalization.py`
- Modify: `backend/tests/geo_monitoring/test_molizhishu_analysis_regression.py`

**接口：**

- Consumes: Observation 原始响应、现有本地 brand matcher、Provider `effective_rank`、域名分类服务。
- Produces: 同步 `normalize_observation_brand_facts(...)`、`normalize_observation_citations(...)`、`replace_brand_facts(...)`、`replace_citation_facts(...)`、`set_observation_analysis_state(...)`。

- [ ] **Step 1：写本地/Provider 等价事实 RED 测试**

```python
def test_equivalent_local_and_provider_answers_produce_same_canonical_rank(facts):
    local = facts.normalize_local(rank=2)
    provider = facts.normalize_provider(effective_rank=2)
    assert local.rank_no == provider.rank_no == 2
    assert local.run_brand_scope.brand_identity_id == provider.run_brand_scope.brand_identity_id
```

补测 Provider 多别名合并同一 Identity、`UNIQUE(project_id, normalization_version, canonical_key)`、Provider-only Identity、未提及配置品牌补零事实、重复别名取最优 rank、引用 URL/domain/source_type 冻结和 analyzer failed 状态。

- [ ] **Step 2：运行测试确认 RED**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_fact_normalization.py backend\tests\geo_monitoring\test_molizhishu_analysis_regression.py
```

- [ ] **Step 3：实现版本化整体替换和统一 rank_no**

```python
def replace_brand_facts(db: Session, observation: Observation, facts: Sequence[BrandFactInput], *, analysis_version: int) -> None:
    ids = iter(next_segment_ids(len(facts)))
    rows = [
        ObservationBrand(
            id=next(ids),
            observation_id=observation.id,
            run_brand_scope_id=fact.run_brand_scope_id,
            is_mentioned=fact.is_mentioned,
            mention_count=fact.mention_count,
            rank_no=fact.rank_no,
            rank_source=fact.rank_source,
            source_rank_json=fact.source_rank_json,
            analysis_version=analysis_version,
        )
        for fact in facts
    ]
    replace_rows_for_observation(db, ObservationBrand, observation.id, rows)
```

本地排名沿用 `first_position` 相对排序；Provider 沿用现有 `effective_rank` 优先级。canonical 指标层只读 `rank_no`，`mention_count` 仅保留原文次数诊断，SOV 不读取它。

- [ ] **Step 4：冻结引用分类且隔离外部调用**

```python
def normalize_observation_citations(
    db: Session,
    observation: Observation,
    classified: Sequence[ClassifiedCitation],
    *,
    classifier_version: int,
) -> None:
    rows = build_citation_rows(classified, classifier_version=classifier_version)
    replace_citation_facts(db, observation.id, rows)
```

域名 LLM 分类在事务外完成；写入短事务只保存已经归一化的 source_type。文件名固定为现有复数形式 `domain_source_types.py`，不得创建单数形式的平行模块。

- [ ] **Step 5：运行 GREEN**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_fact_normalization.py backend\tests\geo_monitoring\test_molizhishu_analysis_regression.py backend\tests\geo_monitoring\agents\test_graph.py
git diff --check
```

- [ ] **Step 6：授权后精确提交**

```powershell
git add backend/app/geo_monitoring/services/fact_normalization.py backend/app/geo_monitoring/repositories/brand_facts.py backend/app/geo_monitoring/repositories/observations.py backend/app/geo_monitoring/analysis/provider_rankings.py backend/app/geo_monitoring/analysis/brands.py backend/app/geo_monitoring/services/domain_source_types.py backend/app/geo_monitoring/agents/nodes.py backend/tests/geo_monitoring/test_fact_normalization.py backend/tests/geo_monitoring/test_molizhishu_analysis_regression.py
git commit -m "feat(analysis): normalize observation facts"
```

---

### Task 8：切换品牌级情感事实并分离 PlatformInsight

**文件：**

- Modify: `backend/app/geo_monitoring/services/brand_sentiment.py`
- Modify: `backend/app/geo_monitoring/repositories/observations.py`
- Modify: `backend/app/geo_monitoring/agents/nodes.py`
- Modify: `backend/app/geo_monitoring/schemas.py`
- Modify: `backend/tests/geo_monitoring/test_brand_sentiment_analysis.py`
- Modify: `backend/tests/geo_monitoring/agents/test_graph.py`

**接口：**

- Consumes: ObservationBrand、ObservationAnalysisState 条件唯一索引、现有情感提取输出。
- Produces: `derive_sentiment_label(...) -> Literal["positive", "neutral", "negative", "mixed"]`、品牌级 sentiment state/phrase、只含非确定性内容的 PlatformInsight。

- [ ] **Step 1：写品牌级情感和洞察分离 RED 测试**

```python
@pytest.mark.parametrize(
    ("polarities", "expected"),
    [
        (("positive",), "positive"),
        (("negative",), "negative"),
        (("positive", "neutral"), "positive"),
        (("positive", "negative"), "mixed"),
        (("neutral",), "neutral"),
    ],
)
def test_derive_brand_sentiment_label(polarities, expected):
    assert derive_sentiment_label(make_phrases(polarities)) == expected
```

另测同一回答目标品牌正面/竞品负面分开；失败品牌标签为 NULL；只有已提及品牌创建 sentiment target；PlatformInsight 写入 payload 不得包含 canonical KPI keys。

- [ ] **Step 2：运行测试确认 RED**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_brand_sentiment_analysis.py backend\tests\geo_monitoring\agents\test_graph.py -k "sentiment or platform_insight"
```

- [ ] **Step 3：实现品牌级状态、评价词和确定性汇总**

```python
def derive_sentiment_label(phrases: Sequence[ObservationSentimentPhrase]) -> SentimentLabel:
    polarities = {phrase.sentiment for phrase in phrases}
    if {"positive", "negative"} <= polarities:
        return "mixed"
    if "positive" in polarities:
        return "positive"
    if "negative" in polarities:
        return "negative"
    return "neutral"
```

先过滤品牌指向不明和低置信度证据。analyzer failed/skipped 时写品牌级 AnalysisState 并保持 label NULL；不得调用成功汇总函数。每个状态/短语使用独立 12 位 ID。

- [ ] **Step 4：只把 LLM 洞察写入 PlatformInsight**

```python
PlatformInsight(
    id=next_segment_id(),
    run_id=run.id,
    platform_code=platform_code,
    insight_code="platform_summary",
    analysis_version=analysis_version,
    status="success",
    content_json=insight_payload_without_metrics,
)
```

旧 PlatformAnalysis 写入只为 legacy schema Run 保留；新 schema Run 不再写确定性快照或把其作为后续 fallback。

- [ ] **Step 5：运行 GREEN 与授权后提交**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_brand_sentiment_analysis.py backend\tests\geo_monitoring\agents\test_graph.py
git diff --check
git add backend/app/geo_monitoring/services/brand_sentiment.py backend/app/geo_monitoring/repositories/observations.py backend/app/geo_monitoring/agents/nodes.py backend/app/geo_monitoring/schemas.py backend/tests/geo_monitoring/test_brand_sentiment_analysis.py backend/tests/geo_monitoring/agents/test_graph.py
git commit -m "refactor(analysis): persist brand sentiment facts"
```

最后两条 Git 命令仅在明确授权后执行。

---

### Task 9：新增无外键完整性门禁并保持现有阶段状态

**文件：**

- Create: `backend/app/geo_monitoring/services/fact_integrity.py`
- Modify: `backend/app/worker/actors/analysis.py`
- Modify: `backend/app/scheduler/jobs.py`
- Modify: `backend/app/geo_monitoring/services/analytics_cache.py`
- Create: `backend/tests/geo_monitoring/test_fact_integrity.py`
- Modify: `backend/tests/geo_monitoring/test_run_lifecycle.py`
- Modify: `backend/tests/worker/test_analysis_actor.py`
- Modify: `backend/tests/scheduler/test_schedule_jobs.py`

**接口：**

- Consumes: 新事实与 AnalysisState、现有 `run_analysis()` 结果。
- Produces: `validate_run_fact_integrity(db, run_id) -> FactIntegrityReport`、`publish_run_after_integrity_check(db, run_id) -> MonitorRun`、`audit_recent_eligible_run_integrity(...) -> FactIntegrityAuditResult`、`invalidate_project_scope_cache(project_id: int) -> None`。

- [ ] **Step 1：写损坏事实和生命周期 RED 测试**

```python
@pytest.mark.parametrize(
    "issue_code",
    [
        "ORPHAN_OBSERVATION",
        "ORPHAN_COLLECTION_ATTEMPT",
        "CROSS_PROJECT_OBSERVATION",
        "CROSS_RUN_BRAND_SCOPE",
        "ANALYSIS_STATE_TARGET_MISMATCH",
        "EXPECTED_OBSERVATION_COUNT_MISMATCH",
        "CONFIGURED_BRAND_FACT_COVERAGE_MISMATCH",
    ],
)
def test_integrity_failure_preserves_stage_status(corrupt_fact_run, issue_code):
    run = corrupt_fact_run(issue_code, status="partial_success", analysis_status="completed")
    report = validate_run_fact_integrity(run.db, run.id)
    publish_run_after_integrity_check(run.db, run.id)
    assert report.issue_counts[issue_code] > 0
    assert run.fact_integrity_status == "failed"
    assert run.status == "partial_success"
    assert run.analysis_status == "completed"
    assert run.completed_at is not None
```

报告只允许问题码、计数和有界 ID 样本，不得包含回答正文、Provider 原始响应或密钥。

- [ ] **Step 2：运行测试确认 RED**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_fact_integrity.py backend\tests\geo_monitoring\test_run_lifecycle.py backend\tests\worker\test_analysis_actor.py -k "integrity or publish"
```

- [ ] **Step 3：实现集合化检查和原子发布**

```python
def publish_run_after_integrity_check(db: Session, run_id: int) -> MonitorRun:
    run = db.execute(
        select(MonitorRun)
        .where(MonitorRun.id == run_id, MonitorRun.is_deleted.is_(False))
        .with_for_update()
    ).scalar_one()
    if run.analysis_status not in {"completed", "partial_success"}:
        raise BusinessException(code=40910, status_code=409, message="分析尚未就绪")
    report = validate_run_fact_integrity(db, run_id)
    run.fact_integrity_status = "passed" if report.passed else "failed"
    run.fact_integrity_checked_at = report.checked_at
    run.fact_integrity_report_json = report.to_json()
    db.commit()
    invalidate_project_scope_cache(run.project_id)
    return run
```

检查使用 anti-join、`NOT EXISTS` 和分组计数，禁止逐 Observation 查询。完整性门禁不得二次收尾 Run 的采集状态、不得设置 `completed_at`，也不得因完整性失败改写 `analysis_status`。

- [ ] **Step 4：在分析终态后调用并增加周期巡检**

```python
result = run_analysis(db, run_id)
if result["analysis_status"] in {"completed", "partial_success"}:
    publish_run_after_integrity_check(db, run_id)
```

Scheduler 每 15 分钟投递最近 24 小时 passed Run 的集合化复查；发现异常只把 integrity 改为 failed、失效缓存并告警。查询次数测试必须证明不随 Observation 数线性增长。

- [ ] **Step 5：运行 GREEN 和阶段 B gate**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_fact_integrity.py backend\tests\geo_monitoring\test_run_lifecycle.py backend\tests\worker\test_analysis_actor.py backend\tests\scheduler\test_schedule_jobs.py
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_collection_contract.py backend\tests\geo_monitoring\test_molizhishu_provider_batch.py backend\tests\geo_monitoring\test_molizhishu_callback.py backend\tests\geo_monitoring\test_fact_normalization.py
git diff --check
```

阶段 B gate：用 Fake Agent LLM 和 mock Provider 跑至少一个新 schema Run，证明采集终态 → 分析终态 → integrity passed；旧消息/回调测试必须同时通过。

- [ ] **Step 6：授权后精确提交**

```powershell
git add backend/app/geo_monitoring/services/fact_integrity.py backend/app/worker/actors/analysis.py backend/app/scheduler/jobs.py backend/app/geo_monitoring/services/analytics_cache.py backend/tests/geo_monitoring/test_fact_integrity.py backend/tests/geo_monitoring/test_run_lifecycle.py backend/tests/worker/test_analysis_actor.py backend/tests/scheduler/test_schedule_jobs.py
git commit -m "feat(geo): gate fact publication on integrity"
```

---

### Task 10：实现版本 cohort、ObservationScope 与 Metric Registry

**文件：**

- Create: `backend/app/geo_monitoring/services/observation_scope.py`
- Create: `backend/app/geo_monitoring/analysis/metric_registry.py`
- Modify: `backend/app/geo_monitoring/services/analysis_scope.py`
- Modify: `backend/app/geo_monitoring/services/prompt_taxonomy_filter.py`
- Create: `backend/tests/geo_monitoring/test_observation_scope.py`
- Create: `backend/tests/geo_monitoring/analysis/test_metric_registry.py`
- Modify: `backend/tests/geo_monitoring/test_analysis_scope.py`

**接口：**

- Consumes: MonitorRun 版本/完整性字段、现有项目/Prompt/平台/品牌校验。
- Produces: `ScopeVersions`、`RunExclusionCounts`、`EligibleRunScope`、`ObservationScope`、`resolve_eligible_runs(...)`、`resolve_observation_scope(...)`、`METRIC_DEFINITIONS: Mapping[str, MetricDefinition]`。

- [ ] **Step 1：写 candidate、cohort 和双指纹 RED 测试**

```python
def test_history_uses_all_compatible_runs_and_reports_incompatible(scope_factory):
    compatible = scope_factory.eligible_runs(count=3, metric_version=1)
    scope_factory.eligible_run(metric_version=2)
    scope_factory.running_run_with_successful_observation(metric_version=1)
    scope = resolve_observation_scope(scope_factory.db, scope_factory.request())
    assert scope.eligible.run_ids == tuple(run.id for run in compatible)
    assert scope.eligible.exclusions.incompatible == 1
    assert scope.eligible.exclusions.in_progress == 1


def test_running_observation_content_does_not_change_data_fingerprint(scope_factory):
    first = resolve_observation_scope(scope_factory.db, scope_factory.request())
    scope_factory.update_running_observation_text()
    second = resolve_observation_scope(scope_factory.db, scope_factory.request())
    assert first.data_fingerprint == second.data_fingerprint
```

另测：显式未就绪 run 返回 40910；时间范围最新 candidate 作为锚点；显式 `anchor_run_id`；同日三个兼容 Run 全纳入；旧 schema/null version、integrity failed、failed/cancelled 排除；Prompt/平台/配置 brand_id 归属；空列表不回退全量；sentiment version 不兼容。

- [ ] **Step 2：运行测试确认 RED**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_observation_scope.py backend\tests\geo_monitoring\test_analysis_scope.py backend\tests\geo_monitoring\analysis\test_metric_registry.py
```

- [ ] **Step 3：实现不可变范围类型和解析顺序**

```python
@dataclass(frozen=True)
class RunExclusionCounts:
    in_progress: int
    incompatible: int
    integrity_failed: int


@dataclass(frozen=True)
class EligibleRunScope:
    anchor_run_id: int | None
    run_ids: tuple[int, ...]
    run_dates: tuple[tuple[int, date], ...]
    versions: ScopeVersions | None
    exclusions: RunExclusionCounts
    data_fingerprint: str
    scope_meta_fingerprint: str


@dataclass(frozen=True)
class ObservationScope:
    project_id: int
    eligible: EligibleRunScope
    prompt_ids: tuple[int, ...] | None
    platform_codes: tuple[str, ...] | None
    configured_brand_ids: tuple[int, ...] | None
```

顺序固定为：项目/时间边界 → candidate eligible → 显式 run readiness → 选择锚点 → 过滤兼容 cohort → 校验并排序筛选 → 生成双指纹。`analysis_scope.py` 可以委托新解析器，但不能继续保留 `_daily_latest_scope` 作为 canonical 历史路径。

- [ ] **Step 4：定义受控 Metric Registry**

```python
@dataclass(frozen=True)
class MetricDefinition:
    metric_code: str
    metric_version: int
    sample_scope: Literal["all_valid", "organic_brand", "brand_directed_valid"]
    aggregate_kind: Literal["rate", "count", "average", "rank", "distribution"]
    executor_code: str
    requires_brand: bool
    required_analyzers: tuple[str, ...]
    parameters: Mapping[str, int | str]
```

注册 mention_rate、Top1/3/10、average_rank、rank_coverage_rate、rank_score、SOV、品牌提及对话数、文本出现次数、citation_rate、comprehensive_rank 和六类情感结果率/两个 presence rate。Registry 不保存任意 SQL/Python 表达式字符串。

- [ ] **Step 5：运行 GREEN 和授权后提交**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_observation_scope.py backend\tests\geo_monitoring\test_analysis_scope.py backend\tests\geo_monitoring\analysis\test_metric_registry.py
git diff --check
git add backend/app/geo_monitoring/services/observation_scope.py backend/app/geo_monitoring/analysis/metric_registry.py backend/app/geo_monitoring/services/analysis_scope.py backend/app/geo_monitoring/services/prompt_taxonomy_filter.py backend/tests/geo_monitoring/test_observation_scope.py backend/tests/geo_monitoring/analysis/test_metric_registry.py backend/tests/geo_monitoring/test_analysis_scope.py
git commit -m "feat(metrics): resolve compatible observation scopes"
```

最后两条 Git 命令仅在明确授权后执行。

---

### Task 11：实现统一 Metric Engine 和品牌排名引擎

**文件：**

- Create: `backend/app/geo_monitoring/services/metric_engine.py`
- Create: `backend/app/geo_monitoring/services/brand_ranking_engine.py`
- Create: `backend/tests/geo_monitoring/test_metric_engine.py`
- Create: `backend/tests/geo_monitoring/test_brand_ranking_engine.py`

**接口：**

- Consumes: `ObservationScope`、Metric Registry、Observation/Brand/Citation/AnalysisState。
- Produces: `MetricAggregate`、`aggregate_metrics(...)`、`aggregate_brand_metrics(...)`、`build_comprehensive_ranking(...)`、`classify_target_sentiment_outcome(...)`。

- [ ] **Step 1：建立手算黄金数据 RED 测试**

```python
def test_quality_rates_distinguish_collection_and_validity(golden_scope):
    result = aggregate_metrics(golden_scope.db, golden_scope.scope, ["mention_rate"], ())
    assert result.quality.expected_count == 10
    assert result.quality.collected_answer_count == 8
    assert result.quality.valid_answer_count == 6
    assert result.quality.collection_completeness_rate == Decimal("0.8")
    assert result.quality.answer_validity_rate == Decimal("0.75")
    assert result.quality.usable_answer_rate == Decimal("0.6")


def test_sov_counts_mentioned_observations_not_text_occurrences(golden_scope):
    rows = aggregate_brand_metrics(golden_scope.db, golden_scope.scope, ["share_of_voice"], ())
    assert rows["target"].numerator == Decimal("2")
    assert rows["target"].metric_value == Decimal("0.4")
```

黄金集还必须包含：30 条 valid 中 10 条 `contains_brand=true`；三个不等分母 Prompt；同日三个 compatible Run；一个 running Run；目标/竞品/Provider-only；排名、引用、品牌识别失败、情感失败和 mixed。手算六类情感为 `2/1/2/2/1/2`，正负 presence 都为 0.4。

- [ ] **Step 2：运行测试确认 RED**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_metric_engine.py backend\tests\geo_monitoring\test_brand_ranking_engine.py
```

- [ ] **Step 3：实现质量与指标返回类型**

```python
@dataclass(frozen=True)
class MetricQuality:
    expected_count: int
    collected_answer_count: int
    valid_answer_count: int
    organic_answer_count: int
    brand_directed_answer_count: int
    collection_completeness_rate: Decimal | None
    answer_validity_rate: Decimal | None
    usable_answer_rate: Decimal | None
    analyzer_coverage: Mapping[str, Decimal | None]


@dataclass(frozen=True)
class MetricAggregate:
    metric_code: str
    metric_version: int
    group_key: tuple[object, ...]
    numerator: Decimal | None
    denominator: Decimal | None
    metric_value: Decimal | None
    data_status: Literal["complete", "incomplete", "unavailable"]
    quality: MetricQuality
```

SQL 使用条件聚合和 `count(distinct Observation.id)`；除零返回 NULL。`data_status` 按指标族计算，顶层最差状态只在 API 适配层派生。

- [ ] **Step 4：实现情感完备分类和固定分母**

```python
def classify_target_sentiment_outcome(
    target: ObservationBrand | None,
    brand_state: ObservationAnalysisState,
    sentiment_state: ObservationAnalysisState | None,
) -> SentimentOutcome:
    if brand_state.status != "success":
        return "unavailable"
    if target is None:
        raise ValueError("successful brand analysis is missing target fact")
    if not target.is_mentioned:
        return "not_mentioned"
    if sentiment_state is None or sentiment_state.status != "success" or target.sentiment_label is None:
        return "unavailable"
    if target.sentiment_label not in {"positive", "neutral", "negative", "mixed"}:
        raise ValueError("unsupported target sentiment label")
    return cast(SentimentOutcome, target.sentiment_label)
```

六类以全部 `brand_directed_valid` 为同一分母；失败进入 unavailable，不得缩小分母或改成 neutral。

- [ ] **Step 5：复用综合排名排序键并实现 competition ranking**

```python
metric_key = metric_sort_key(
    rank_score=row.rank_score,
    rank_coverage_rate=row.rank_coverage_rate,
    rank_observation_count=row.rank_observation_count,
    average_rank=row.average_rank,
)
```

从 `app.geo_monitoring.analysis.comprehensive_rankings` 直接复用 `metric_sort_key` 和 `assign_competition_ranks`；`identity_key` 只稳定展示顺序，不影响并列。Provider-only 只在全品牌 ranking_scope 中出现；配置品牌榜补未观测零行。

- [ ] **Step 6：运行 GREEN 与跨 Run/多 Prompt断言**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_metric_engine.py backend\tests\geo_monitoring\test_brand_ranking_engine.py backend\tests\geo_monitoring\analysis\test_comprehensive_rankings.py backend\tests\geo_monitoring\analysis\test_brands.py
git diff --check
```

- [ ] **Step 7：授权后精确提交**

```powershell
git add backend/app/geo_monitoring/services/metric_engine.py backend/app/geo_monitoring/services/brand_ranking_engine.py backend/tests/geo_monitoring/test_metric_engine.py backend/tests/geo_monitoring/test_brand_ranking_engine.py
git commit -m "feat(metrics): aggregate canonical observation metrics"
```

---

### Task 12：在读取器 Cutover 前执行 PostgreSQL 性能门禁

**文件：**

- Create: `backend/scripts/benchmark_observation_metrics.py`
- Create: `backend/tests/geo_monitoring/test_observation_metric_performance_contract.py`
- Modify: `backend/tests/geo_monitoring/test_fact_integrity.py`
- Create: `backend/alembic/versions/20260730_0030-geo_monitoring_0030_cutover_support.py`
- Modify: `backend/tests/geo_monitoring/test_expand_schema_compatibility.py`

**接口：**

- Consumes: Task 10–11 Query Core、生产号段接口、唯一 `DATABASE_URL`。
- Produces: 非破坏性 revision `geo_monitoring_0030`、`--days/--runs-per-day/--prompts/--platforms/--iterations/--p95-ms`（Overview/Trends/Source 默认 500ms）及 `--p95-ms-competitor` / `--p95-ms-sentiment`（默认 800ms）benchmark CLI、查询数量契约、PostgreSQL p50/p95/max 与 `EXPLAIN ANALYZE`。

- [ ] **Step 1：写查询数量 RED 契约**

```python
def test_metric_and_integrity_query_count_is_bounded(db, large_fact_run, count_sql):
    with count_sql() as counter:
        aggregate_metrics(db, large_fact_run.scope, CANONICAL_METRICS, ("platform_code",))
    assert counter.count <= 8

    with count_sql() as counter:
        validate_run_fact_integrity(db, large_fact_run.run_id)
    assert counter.count <= 12
```

上限固定为指标 8 次、完整性 12 次，并由实际集合查询证明；不得改成随 Observation 数增长的动态上限。

- [ ] **Step 2：运行契约测试确认 RED**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_observation_metric_performance_contract.py backend\tests\geo_monitoring\test_fact_integrity.py -k "query_count"
```

- [ ] **Step 3：创建精确的 0030 eligible partial index**

```python
revision = "geo_monitoring_0030"
down_revision = "geo_monitoring_0029"

op.create_index(
    "ix_geo_monitor_run_fact_eligible",
    "geo_monitor_run",
    ["project_id", "completed_at", "id"],
    unique=False,
    postgresql_where=sa.text(
        "is_deleted = false "
        "AND status IN ('completed', 'partial_success') "
        "AND analysis_status IN ('completed', 'partial_success') "
        "AND fact_integrity_status = 'passed' "
        "AND completed_at IS NOT NULL"
    ),
    sqlite_where=sa.text(
        "is_deleted = 0 "
        "AND status IN ('completed', 'partial_success') "
        "AND analysis_status IN ('completed', 'partial_success') "
        "AND fact_integrity_status = 'passed' "
        "AND completed_at IS NOT NULL"
    ),
)
```

0030 只包含上述 `ix_geo_monitor_run_fact_eligible`。其余新事实查询索引必须已在 0029 按设计第 14 节创建；如果 Task 11 暴露新的索引需求，先修订设计与本任务的明确索引清单，再实现，不能在执行时临时“顺便优化”。迁移测试断言无 drop/rename/外键，0029→0030 后旧表完整存在。

- [ ] **Step 4：实现可重复的 PostgreSQL benchmark CLI**

```python
parser.add_argument("--days", type=int, default=365)
parser.add_argument("--runs-per-day", type=int, default=3)
parser.add_argument("--prompts", type=int, default=30)
parser.add_argument("--platforms", type=int, default=8)
parser.add_argument("--iterations", type=int, default=50)
parser.add_argument("--p95-ms", type=int, default=500)
parser.add_argument("--p95-ms-competitor", type=int, default=800)
parser.add_argument("--p95-ms-sentiment", type=int, default=800)
```

脚本创建唯一命名项目，通过生产号段服务写 `365 × 3 × 30 × 8 = 262,800` 个 eligible Observation 及足量 Brand/Citation/Sentiment；额外写 running/incompatible Run；并发 32 个生成器领取完整号段；每轮清理 Session；测 Overview、全年日 Trends、Competitor、Source、Sentiment；输出执行计划；最终只删除精确基准项目，已领取 ID 不回收。Gate C 双阈值：`--p95-ms` 用于 overview / trends_year_daily / source；`--p95-ms-competitor` 与 `--p95-ms-sentiment` 分别用于 competitor 与 sentiment。

- [ ] **Step 5：运行 SQLite 查询契约和 0030 SQL GREEN**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_observation_metric_performance_contract.py backend\tests\geo_monitoring\test_fact_integrity.py
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_expand_schema_compatibility.py
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini upgrade head --sql
```

- [ ] **Step 6：在目标 PostgreSQL 执行前置门禁**

```powershell
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini upgrade head
backend\.venv\Scripts\python.exe backend\scripts\benchmark_observation_metrics.py --days 365 --runs-per-day 3 --prompts 30 --platforms 8 --iterations 50 --p95-ms 500 --p95-ms-competitor 800 --p95-ms-sentiment 800
```

Expected: Overview、全年日 Trends、Source 冷查询 p95 均小于 500ms；Competitor、Sentiment 冷查询 p95 均小于 800ms；执行计划命中设计索引。任何一项失败立即停止，不进入 Task 13；先修 Query Core/索引并重跑本任务。SQLite 用时和 Redis 命中不能替代该证据。

- [ ] **Step 6b（Task 12c）：EXPLAIN 驱动 covering / partial 索引（0030 之后，禁止 0031）**

在 `.env` PG（`NACOS_ENABLED=false`）对 year-wide competitor（`sql_rank_histograms` + brand mention/SOV）与 sentiment（`aggregate_metrics` + `platform_code`）跑 `EXPLAIN (ANALYZE, BUFFERS)`。仅当计划出现可证明的 Seq Scan / 缺失 join 索引时，先修订设计 §14，再增加非破坏 revision（例如 `geo_monitoring_0030_covering`，`down_revision = geo_monitoring_0030`；revision id ≤32 字符）。**禁止** revision id `geo_monitoring_0031`。

Task 12c 已批准并实现的索引清单（与设计 §14.3 / §14.6 一致）：

1. `ix_geo_observation_brand_obs_mentioned_ranked`<br>
   `geo_observation_brand (observation_id, run_brand_scope_id, rank_no)`<br>
   `WHERE is_mentioned = true AND rank_no IS NOT NULL`<br>
   证据：rank histogram Hash Join Seq Scan + `is_mentioned AND rank_no IS NOT NULL`。

2. `ix_geo_analysis_state_obs_brand_status`<br>
   `geo_observation_analysis_state (observation_id, status)`<br>
   `WHERE analyzer_code = 'brand' AND observation_brand_id IS NULL`<br>
   证据：brand-denominator / sentiment quality outer-join Seq Scan 过滤 brand analyzer。

3. `ix_geo_analysis_state_obs_sentiment_status`<br>
   `geo_observation_analysis_state (observation_id, observation_brand_id, status)`<br>
   `WHERE analyzer_code = 'sentiment'`<br>
   证据：sentiment platform outcomes Seq Scan 过滤 `analyzer_code = 'sentiment'`。

不新增：`run_brand_scope (run_id, brand_role)`（EXPLAIN ~0.1ms）；不 backfill；不加 FK；不用 Redis 充 p95。若上述索引仍无法让 Competitor / Sentiment 在 800ms Gate C 阈值下通过，报告 DONE_WITH_CONCERNS 并提出 derived-layer，未经批准不实现。

- [ ] **Step 7：授权后精确提交和阶段 C gate**

```powershell
git add backend/scripts/benchmark_observation_metrics.py backend/tests/geo_monitoring/test_observation_metric_performance_contract.py backend/tests/geo_monitoring/test_fact_integrity.py backend/alembic/versions/20260730_0030-geo_monitoring_0030_cutover_support.py backend/tests/geo_monitoring/test_expand_schema_compatibility.py
git commit -m "test(metrics): gate observation query performance"
```

阶段 C gate：Task 10–12 全部测试通过，并保存 PostgreSQL 命令、数据规模、p50/p95/max、执行计划和索引命中证据；没有该证据不得开始业务读取器 Cutover。

---

### Task 13：切换 Dashboard、Analysis、Trends 与双指纹缓存

**文件：**

- Modify: `backend/app/geo_monitoring/api/dashboard.py`
- Modify: `backend/app/geo_monitoring/api/analysis.py`
- Modify: `backend/app/geo_monitoring/services/dashboard.py`
- Modify: `backend/app/geo_monitoring/services/analytics_cache.py`
- Modify: `backend/app/geo_monitoring/schemas.py`
- Modify: `backend/tests/geo_monitoring/test_dashboard_api.py`
- Modify: `backend/tests/geo_monitoring/test_analysis_api.py`
- Modify: `backend/tests/geo_monitoring/test_analytics_cache.py`

**接口：**

- Consumes: ObservationScope、Metric Engine、PlatformInsight、`data_fingerprint/scope_meta_fingerprint`。
- Produces: Overview/Platform Cards/Analysis/Trends 的同源响应；`/trends` repeated `prompt_ids`；范围与质量元数据。

- [ ] **Step 1：写跨接口一致性和缓存 RED 测试**

```python
def test_dashboard_analysis_and_daily_trend_share_metric_triplet(client, golden_project):
    overview = get_overview(client, golden_project, prompt_ids=[1, 2])
    analysis = get_analysis(client, golden_project, platform_codes=["qwen"], prompt_ids=[1, 2])
    trend = get_trends(client, golden_project, day=golden_project.day, prompt_ids=[1, 2])
    assert metric_triplet(overview, "mention_rate", "qwen") == metric_triplet(analysis, "mention_rate", "qwen")
    assert metric_triplet(trend, "mention_rate", "qwen") == metric_triplet(analysis, "mention_rate", "qwen")


def test_scope_metadata_cache_changes_only_on_run_stage_transition(cache_fixture):
    first = cache_fixture.key()
    cache_fixture.update_running_observation_text()
    assert cache_fixture.key() == first
    cache_fixture.publish_running_run()
    assert cache_fixture.key() != first
```

补测同日三 Run 合并而非 `_pick_daily_latest`；显式未就绪 run 返回 40910；无 eligible 返回 unavailable；比率/平均值为 decimal 字符串；排除计数、锚点和版本出现在 `data_scope`。

- [ ] **Step 2：运行测试确认 RED**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_dashboard_api.py backend\tests\geo_monitoring\test_analysis_api.py backend\tests\geo_monitoring\test_analytics_cache.py -k "prompt or scope or fingerprint or consistency"
```

- [ ] **Step 3：让所有聚合入口只调用统一范围和引擎**

```python
scope = resolve_observation_scope(
    db,
    project_id=project_id,
    run_id=run_id,
    start_at=start_at,
    end_at=end_at,
    prompt_ids=prompt_ids,
    platform_codes=platform_codes,
    configured_brand_ids=brand_ids,
)
metrics = aggregate_metrics(db, scope, requested_metric_codes, group_by)
```

删除按“有无筛选”选择 PlatformAnalysis/MetricSnapshot/Answer 的分支；PlatformInsight 只提供洞察字段。Overview、平台卡和 Trend 只改变 `group_by`，不复制公式。

- [ ] **Step 4：实现双指纹缓存契约**

```python
cache_key = build_cache_key(
    endpoint=endpoint,
    data_fingerprint=scope.eligible.data_fingerprint,
    scope_meta_fingerprint=scope.eligible.scope_meta_fingerprint,
    params=normalized_params,
)
```

若缓存完整响应，两个指纹都入 key；若缓存仅指标 payload，命中后重新解析 scope metadata。不得用 eligible-only key 返回陈旧 `excluded_*` 计数。

- [ ] **Step 5：运行 GREEN 与授权后提交**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_dashboard_api.py backend\tests\geo_monitoring\test_analysis_api.py backend\tests\geo_monitoring\test_analytics_cache.py
git diff --check
git add backend/app/geo_monitoring/api/dashboard.py backend/app/geo_monitoring/api/analysis.py backend/app/geo_monitoring/services/dashboard.py backend/app/geo_monitoring/services/analytics_cache.py backend/app/geo_monitoring/schemas.py backend/tests/geo_monitoring/test_dashboard_api.py backend/tests/geo_monitoring/test_analysis_api.py backend/tests/geo_monitoring/test_analytics_cache.py
git commit -m "refactor(dashboard): use canonical observation metrics"
```

最后两条 Git 命令仅在明确授权后执行。

---

### Task 14：切换竞品与 Provider 全品牌排名

**文件：**

- Modify: `backend/app/geo_monitoring/services/competitor_analysis.py`
- Modify: `backend/app/geo_monitoring/services/provider_brand_analysis.py`
- Modify: `backend/app/geo_monitoring/api/competitor_analysis.py`
- Modify: `backend/app/geo_monitoring/schemas.py`
- Modify: `backend/tests/geo_monitoring/test_competitor_metric_api.py`
- Modify: `backend/tests/geo_monitoring/test_competitor_analysis_api.py`
- Modify: `backend/tests/geo_monitoring/test_provider_brand_rankings_api.py`

**接口：**

- Consumes: `aggregate_brand_metrics()`、`build_comprehensive_ranking()`、RunBrandScope snapshot。
- Produces: 配置品牌榜和 Provider 全品牌池；Provider-only 行返回 `brand_identity_id` 而不是伪造 `brand_id`。

- [ ] **Step 1：写品牌身份、分页和综合排名 RED 测试**

```python
def test_provider_only_brand_has_identity_but_no_configured_brand_id(client, provider_project):
    item = get_provider_only_rank_item(client, provider_project)
    assert item["brand_id"] is None
    assert 100_000_000_000 <= item["brand_identity_id"] <= 999_999_999_999


def test_comprehensive_rank_is_global_before_pagination(client, ranked_project):
    page_two = get_global_rank(client, ranked_project, page=2, page_size=1)
    assert page_two["items"][0]["comprehensive_rank"] == 2
```

补测相同筛选下 mention/TopN 与 Dashboard 一致；同日多 Run 合并后重新 competition ranking；配置未提及品牌补零；Provider-only cohort_size/ranking_scope；API `brand_ids` 只接受配置品牌 ID。

- [ ] **Step 2：运行测试确认 RED**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_competitor_metric_api.py backend\tests\geo_monitoring\test_competitor_analysis_api.py backend\tests\geo_monitoring\test_provider_brand_rankings_api.py -k "observation or identity or comprehensive or prompt"
```

- [ ] **Step 3：删除旧 Answer/Provider 排名读取分支**

```python
scope = resolve_observation_scope(...)
rows = (
    build_comprehensive_ranking(db, scope, ranking_scope="provider_global")
    if request_global_pool
    else aggregate_brand_metrics(db, scope, configured_brand_ids, metric_codes, group_by)
)
```

Provider 诊断字段可读 `source_rank_json`；业务指标只读 canonical `rank_no`。不得调用 AnswerProviderBrandRanking、PromptCompetitiveness 或旧快照作为 fallback。

- [ ] **Step 4：运行 GREEN 与授权后提交**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_competitor_metric_api.py backend\tests\geo_monitoring\test_competitor_analysis_api.py backend\tests\geo_monitoring\test_provider_brand_rankings_api.py
git diff --check
git add backend/app/geo_monitoring/services/competitor_analysis.py backend/app/geo_monitoring/services/provider_brand_analysis.py backend/app/geo_monitoring/api/competitor_analysis.py backend/app/geo_monitoring/schemas.py backend/tests/geo_monitoring/test_competitor_metric_api.py backend/tests/geo_monitoring/test_competitor_analysis_api.py backend/tests/geo_monitoring/test_provider_brand_rankings_api.py
git commit -m "refactor(competitor): use canonical brand facts"
```

最后两条 Git 命令仅在明确授权后执行。

---

### Task 15：切换信源和品牌情感查询

**文件：**

- Modify: `backend/app/geo_monitoring/services/source_analysis.py`
- Modify: `backend/app/geo_monitoring/api/source_analysis.py`
- Modify: `backend/app/geo_monitoring/services/brand_sentiment.py`
- Modify: `backend/app/geo_monitoring/api/brand_sentiment.py`
- Modify: `backend/app/geo_monitoring/schemas.py`
- Modify: `backend/tests/geo_monitoring/test_source_analysis_api.py`
- Modify: `backend/tests/geo_monitoring/test_domain_source_type_classifier.py`
- Modify: `backend/tests/geo_monitoring/test_brand_sentiment_analysis.py`

**接口：**

- Consumes: ObservationCitation、Metric Engine citation_rate、品牌级 sentiment facts/outcomes。
- Produces: 同一 ObservationScope 下的 URL/domain/source_type 与六类情感分布、presence、coverage。

- [ ] **Step 1：写信源和情感固定分母 RED 测试**

```python
def test_source_rate_matches_metric_engine(client, golden_project):
    source = get_source_analysis(client, golden_project, prompt_ids=[1, 2])
    overview = get_overview(client, golden_project, prompt_ids=[1, 2])
    assert source["citation_rate"] == overview["citation_rate"]


def test_sentiment_six_outcomes_share_fixed_denominator(client, golden_project):
    data = get_sentiment(client, golden_project)
    assert sum(data[code]["numerator"] for code in SIX_OUTCOMES) == data["brand_directed_answer_count"]
    assert data["sentiment_unavailable_rate"] != "0"
```

补测 URL/domain 去重、冻结 source_type、引用 analyzer incomplete、mixed 同时计正负 presence、失败不变 neutral、运行中 Run 不可见、不兼容 sentiment version 被排除。

- [ ] **Step 2：运行测试确认 RED**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_source_analysis_api.py backend\tests\geo_monitoring\test_brand_sentiment_analysis.py -k "prompt or observation or unavailable or mixed"
```

- [ ] **Step 3：从新事实集合聚合且复用 Metric Engine**

```python
citations = db.execute(
    select(ObservationCitation)
    .join(Observation, Observation.id == ObservationCitation.observation_id)
    .where(observation_scope_condition(scope), ObservationCitation.is_citation.is_(True))
).scalars()

sentiment_metrics = aggregate_metrics(db, scope, SENTIMENT_METRIC_CODES, group_by)
```

删除 SourceStat、BrandSentimentExtraction 和旧 Answer 情感读取；信源列表可以直接聚合 Citation，引用率和所有情感率必须来自 Metric Engine。

- [ ] **Step 4：运行 GREEN 与授权后提交**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_source_analysis_api.py backend\tests\geo_monitoring\test_domain_source_type_classifier.py backend\tests\geo_monitoring\test_brand_sentiment_analysis.py
git diff --check
git add backend/app/geo_monitoring/services/source_analysis.py backend/app/geo_monitoring/api/source_analysis.py backend/app/geo_monitoring/services/brand_sentiment.py backend/app/geo_monitoring/api/brand_sentiment.py backend/app/geo_monitoring/schemas.py backend/tests/geo_monitoring/test_source_analysis_api.py backend/tests/geo_monitoring/test_domain_source_type_classifier.py backend/tests/geo_monitoring/test_brand_sentiment_analysis.py
git commit -m "refactor(analysis): query citation and sentiment facts"
```

最后两条 Git 命令仅在明确授权后执行。

---

### Task 16：切换答案和会话 API 到 Observation

**文件：**

- Modify: `backend/app/geo_monitoring/services/answers.py`
- Modify: `backend/app/geo_monitoring/api/answers.py`
- Modify: `backend/app/geo_monitoring/services/conversations.py`
- Modify: `backend/app/geo_monitoring/api/conversations.py`
- Modify: `backend/app/geo_monitoring/schemas.py`
- Modify: `backend/tests/geo_monitoring/test_collection_contract.py`
- Modify: `backend/tests/geo_monitoring/test_conversations_api.py`

**接口：**

- Consumes: ObservationScope、Observation 子事实。
- Produces: 兼容字段名 `answer_id` 但值为 12 位 Observation ID；答案/会话列表和详情只读 eligible 新事实。

- [ ] **Step 1：写 12 位 ID、范围一致和 N+1 RED 测试**

```python
@pytest.mark.parametrize("answer_id", [100_000_000_000, 999_999_999_999])
def test_answer_id_round_trips_as_json_integer(client, answer_id, observation_factory):
    observation_factory(id=answer_id)
    payload = client.get(f"/api/geo-monitoring/answers/{answer_id}").json()["data"]
    assert payload["answer_id"] == answer_id
    assert isinstance(payload["answer_id"], int)


def test_conversations_match_all_valid_scope(client, golden_project):
    rows = get_conversations(client, golden_project, prompt_ids=[1, 2])
    assert {row["answer_id"] for row in rows} == set(golden_project.all_valid_observation_ids)
```

补测小于 12 位/越界路径参数、显式未就绪 Run、运行中答案不可见、分页、推理/搜索词/截图/引用/品牌/评价词批量加载和固定查询数量。

- [ ] **Step 2：运行测试确认 RED**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_collection_contract.py backend\tests\geo_monitoring\test_conversations_api.py -k "observation or answer_id or scope or query_count"
```

- [ ] **Step 3：以 Observation 为根批量序列化**

```python
observations = load_observation_page(db, scope, page=page, page_size=page_size)
children = load_observation_children(db, tuple(row.id for row in observations))
return [serialize_observation(row, children[row.id]) for row in observations]
```

详情和列表不得读取旧 Answer/QueryTask；外部字段名保持现有契约，新增 `brand_identity_id` 只用于 Provider-only 品牌。使用集合查询预加载所有子事实，禁止逐行 relationship lazy load。

- [ ] **Step 4：运行 GREEN 与授权后提交**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_collection_contract.py backend\tests\geo_monitoring\test_conversations_api.py
git diff --check
git add backend/app/geo_monitoring/services/answers.py backend/app/geo_monitoring/api/answers.py backend/app/geo_monitoring/services/conversations.py backend/app/geo_monitoring/api/conversations.py backend/app/geo_monitoring/schemas.py backend/tests/geo_monitoring/test_collection_contract.py backend/tests/geo_monitoring/test_conversations_api.py
git commit -m "refactor(conversations): read eligible observations"
```

最后两条 Git 命令仅在明确授权后执行。

---

### Task 17：切换报告确定性数据源

**文件：**

- Modify: `backend/app/geo_monitoring/reports/template_builder.py`
- Modify: `backend/app/geo_monitoring/reports/renderer.py`
- Modify: `backend/tests/geo_monitoring/reports/test_report_kpis.py`
- Modify: `backend/tests/geo_monitoring/reports/test_report_sources_and_excerpts.py`
- Modify: `backend/tests/geo_monitoring/reports/test_report_tables.py`
- Modify: `backend/tests/geo_monitoring/reports/test_report_rank_labels.py`

**接口：**

- Consumes: Metric Engine、品牌排名引擎、Source service、PlatformInsight、Observation conversations。
- Produces: Markdown/HTML/PDF 同源 KPI、信源、品牌表和会话摘录。

- [ ] **Step 1：写报告与页面 API 一致性 RED 测试**

```python
def test_report_kpis_and_sources_match_page_services(report_context, client):
    report = build_structured_report(report_context)
    overview = get_overview(client, report_context.project)
    sources = get_source_analysis(client, report_context.project)
    assert report["kpis"]["mention_rate"] == overview["mention_rate"]
    assert report["sources"] == sources["items"]
```

补测运行中/完整性失败 Run 不进入报告；comprehensive_rank 与竞品 API 同源；不同 decay_factor cohort 不混算；报告洞察可读 PlatformInsight，但数值不得从其中提取。

- [ ] **Step 2：运行测试确认 RED**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\reports\test_report_kpis.py backend\tests\geo_monitoring\reports\test_report_sources_and_excerpts.py backend\tests\geo_monitoring\reports\test_report_tables.py backend\tests\geo_monitoring\reports\test_report_rank_labels.py
```

- [ ] **Step 3：替换报告数据装配**

```python
scope = resolve_observation_scope(db, project_id=project_id, run_id=run_id)
metrics = aggregate_metrics(db, scope, REPORT_METRIC_CODES, REPORT_GROUPS)
rankings = build_comprehensive_ranking(db, scope, ranking_scope="configured")
sources = build_source_analysis(db, scope)
```

删除 PlatformAnalysis/MetricSnapshot/SourceStat/PromptCompetitiveness fallback。Markdown、HTML 和 PDF renderer 只消费同一个结构化 report model，不分别查询数据库。

- [ ] **Step 4：运行 GREEN 与授权后提交**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\reports\test_report_kpis.py backend\tests\geo_monitoring\reports\test_report_sources_and_excerpts.py backend\tests\geo_monitoring\reports\test_report_tables.py backend\tests\geo_monitoring\reports\test_report_rank_labels.py
git diff --check
git add backend/app/geo_monitoring/reports/template_builder.py backend/app/geo_monitoring/reports/renderer.py backend/tests/geo_monitoring/reports/test_report_kpis.py backend/tests/geo_monitoring/reports/test_report_sources_and_excerpts.py backend/tests/geo_monitoring/reports/test_report_tables.py backend/tests/geo_monitoring/reports/test_report_rank_labels.py
git commit -m "refactor(reports): use canonical observation services"
```

最后两条 Git 命令仅在明确授权后执行。

---

### Task 18：执行非破坏性 0030 Cutover 并证明新事实权威性

**文件：**

- Modify: `backend/app/geo_monitoring/services/analysis.py`
- Modify: `backend/app/geo_monitoring/agents/nodes.py`
- Modify: `backend/app/geo_monitoring/services/collection.py`
- Modify: `backend/app/geo_monitoring/services/provider_batches.py`
- Modify: `backend/app/worker/actors/collection.py`
- Verify: `backend/alembic/versions/20260730_0030-geo_monitoring_0030_cutover_support.py`
- Create: `backend/tests/geo_monitoring/test_cutover_fact_authority.py`
- Modify: `backend/tests/geo_monitoring/test_expand_schema_compatibility.py`

**接口：**

- Consumes: Task 12 的 0030 非破坏性索引迁移、Task 13–17 全部新读取器、性能门禁结果。
- Produces: 新 schema Run 不读写旧事实；旧 schema 在途 Run 仅保留兼容写入；0030 Cutover schema 验证证据。

- [ ] **Step 1：写权威性和在途 drain RED 测试**

```python
def test_new_schema_run_never_reads_or_writes_legacy_facts(monkeypatch, new_run):
    forbid_legacy_fact_access(monkeypatch)
    collect_analyze_query_and_report(new_run)


def test_legacy_inflight_callback_still_finishes_during_stabilize(legacy_batch, client):
    result = post_callback(client, legacy_batch.callback_payload)
    assert result["outcome"] == "success"
    assert legacy_batch.run.fact_schema_version is None
```

补测所有 canonical API 对旧 repository/model 的读取调用即失败；新 Run 不创建 QueryTask/Answer/快照；旧在途 actor、ProviderBatch、callback 和 stop 仍能结束；Run 版本不能中途改变。

- [ ] **Step 2：运行测试确认 RED**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_cutover_fact_authority.py backend\tests\geo_monitoring\test_expand_schema_compatibility.py
```

- [ ] **Step 3：复核 0030 仍为只增不删的 Cutover migration**

```python
revision = "geo_monitoring_0030"
down_revision = "geo_monitoring_0029"
```

确认 Task 12 创建的 0030 只包含 `ix_geo_monitor_run_fact_eligible`，谓词包含 collection/analysis 允许终态、integrity passed、completed_at 非空和未删除。迁移禁止 `drop_table`、旧表 `drop_column`、旧表/情感表重命名和新外键；Task 18 不再追加临时索引或改变 revision。

- [ ] **Step 4：删除新 schema 的旧事实写入与所有 canonical 旧读取**

```python
if run.fact_schema_version == CURRENT_FACT_SCHEMA_VERSION:
    persist_and_analyze_observation_facts(run)
else:
    continue_legacy_inflight_run(run)
```

条件只允许按冻结 Run 版本处理在途写入，不允许按请求是否含 prompt filter 选择读取器。新 schema 不存在 legacy mirror；旧 schema 兼容代码直到稳定期 drain 完成后由未来 Contract 删除。

- [ ] **Step 5：验证 GREEN、0030 SQL 与应用回滚边界**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_cutover_fact_authority.py backend\tests\geo_monitoring\test_expand_schema_compatibility.py
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini heads
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini upgrade head --sql
git diff --check
```

Expected: 唯一 head 为 0030；旧表仍存在；SQL 无旧表删除/重命名；新 schema 全链路只认新事实；应用回滚演练明确旧代码看不到 Cutover 后新 Run，但不会删除或改写它们。

- [ ] **Step 6：授权后精确提交**

```powershell
git add backend/app/geo_monitoring/services/analysis.py backend/app/geo_monitoring/agents/nodes.py backend/app/geo_monitoring/services/collection.py backend/app/geo_monitoring/services/provider_batches.py backend/app/worker/actors/collection.py backend/tests/geo_monitoring/test_cutover_fact_authority.py backend/tests/geo_monitoring/test_expand_schema_compatibility.py
git commit -m "refactor(geo): cut over to observation facts"
```

---

### Task 19：同步专项文档、完整验证并进入 Stabilize

**文件：**

- Modify: `.env.example`
- Modify: `README.md`
- Modify: `docs/采集任务生命周期说明.md`
- Create: `docs/change-notes/prompt-filter-unified-fact-model.md`
- Verify only: `docs/API接口文档.md`
- Verify only: `docs/原型功能_API映射整合精简版.md`
- Verify only: `docs/change-notes/_integration-log.md`

**接口：**

- Consumes: 0029/0030、全部测试、PostgreSQL 两次性能证据、Cutover 回滚演练。
- Produces: 功能分支 change-note、生命周期/配置/部署说明、完整验收与 Stabilize 监控清单；不产生 Contract 删除迁移。

- [ ] **Step 1：写 change-note 和专项运行文档**

```markdown
# Prompt 筛选统一事实模型变更

## 契约变化
- repeated `prompt_ids`、`start_at/end_at`、12 位整数 `answer_id`
- EligibleRunScope、版本 cohort、RUN_NOT_READY、质量与排除元数据

## 发布边界
- 0029 Expand、Fact Write、Query Core、0030 Cutover
- 旧数据不回填；旧代码看不到 Cutover 后新 Run；无 legacy mirror
- Contract 需稳定期后另写计划

## 验证证据
- 专项/完整回归、Alembic SQL、PostgreSQL p50/p95/max 与执行计划
```

生命周期文档补充旧/新 Run 路由、Observation/Attempt、采集终态 → 分析终态 → integrity passed、回调兼容和 Stabilize drain。README/.env 补充 namespace 登记、号段耗尽、`GEO_FACT_WRITE_ENABLED` 发布值、迁移顺序、备份和回滚数据可见性。

当前分支不得修改两份总文档或 `_integration-log.md`。change-note 必须列出集成分支需要同步的具体章节和字段。

- [ ] **Step 2：运行全部专项测试**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\test_id_generator.py backend\tests\test_id_generator_runtime.py backend\tests\test_readiness.py backend\tests\worker\test_id_generator_process_lifecycle.py backend\tests\scheduler\test_id_generator_startup.py
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_observation_models.py backend\tests\geo_monitoring\test_fact_import_validation.py backend\tests\geo_monitoring\test_runs.py backend\tests\geo_monitoring\test_collection_contract.py backend\tests\geo_monitoring\test_molizhishu_provider_batch.py backend\tests\geo_monitoring\test_molizhishu_callback.py backend\tests\geo_monitoring\test_fact_normalization.py backend\tests\geo_monitoring\test_fact_integrity.py
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_observation_scope.py backend\tests\geo_monitoring\test_metric_engine.py backend\tests\geo_monitoring\test_brand_ranking_engine.py backend\tests\geo_monitoring\test_dashboard_api.py backend\tests\geo_monitoring\test_competitor_metric_api.py backend\tests\geo_monitoring\test_source_analysis_api.py backend\tests\geo_monitoring\test_brand_sentiment_analysis.py backend\tests\geo_monitoring\test_conversations_api.py backend\tests\geo_monitoring\test_cutover_fact_authority.py
```

Expected: 所有命令零失败；不得把未执行的 PostgreSQL benchmark 写成已通过。

- [ ] **Step 3：运行完整后端与迁移验证**

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini heads
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini upgrade head --sql
git diff --check
```

Expected: 完整回归零失败，唯一 head 为 0030；SQL 无旧表删除/重命名、新事实自增或新外键。

- [ ] **Step 4：复跑 PostgreSQL 高频端到端性能**

```powershell
backend\.venv\Scripts\python.exe backend\scripts\benchmark_observation_metrics.py --days 365 --runs-per-day 3 --prompts 30 --platforms 8 --iterations 50 --p95-ms 500 --p95-ms-competitor 800 --p95-ms-sentiment 800
```

把实际 p50/p95/max、执行计划、索引命中和查询数量写入 change-note。失败则停止 Cutover，不得以 Redis 或 SQLite 结果放行。

- [ ] **Step 5：同步 CodeGraph 并验证状态**

```powershell
codegraph status
codegraph sync
codegraph status
```

仅在根目录存在 `.codegraph/` 时执行。同步失败单独报告，但不能把未同步状态写成成功；代码测试结果仍按其真实输出报告。

- [ ] **Step 6：记录 Stabilize 与 Contract 准入清单**

change-note 必须记录：各环境 namespace 登记、号段容量/失败告警、完整性巡检、观察周期数、旧 schema 非终态 Run/队列/ProviderBatch/回调窗口计数、旧表访问监控、错误率/完整率/延迟阈值、备份和应用回滚边界。未全部归零和获得破坏性授权前，不创建 Contract migration。

- [ ] **Step 7：最终范围审查和授权后精确提交**

```powershell
git status --short
git diff --check
git add .env.example README.md "docs/采集任务生命周期说明.md" docs/change-notes/prompt-filter-unified-fact-model.md
git commit -m "docs(geo): document observation fact cutover"
```

最后两条 Git 命令仅在明确授权后执行。确认没有修改 `docs/API接口文档.md`、`docs/原型功能_API映射整合精简版.md`、`docs/change-notes/_integration-log.md`，也没有新增 Contract 删除迁移。

## 设计覆盖矩阵

| 设计要求 | 实施任务 |
| --- | --- |
| 12 位同步号段、环境隔离、跨环境 staging 校验 | Task 1–3 |
| 无外键事实模型、条件唯一索引、PlatformInsight | Task 2 |
| Run 边界版本、品牌冻结、Observation 矩阵 | Task 4 |
| 官方采集、Attempt、旧消息兼容 | Task 5 |
| ProviderBatch、轮询、回调、迟到恢复、停止监测兼容 | Task 6 |
| 品牌身份、统一 rank_no、引用冻结 | Task 7 |
| 品牌级情感和非确定性洞察分离 | Task 8 |
| 完整性发布门禁和周期巡检 | Task 9 |
| 版本 cohort、筛选校验、双指纹、Metric Registry | Task 10 |
| 指标公式、质量比率、SOV、情感、综合排名 | Task 11 |
| Cutover 前 PostgreSQL 性能门禁、0030 eligible 索引 | Task 12 |
| Dashboard/Analysis/Trends/缓存 | Task 13 |
| 竞品和 Provider 全品牌榜 | Task 14 |
| 信源和情感查询 | Task 15 |
| 答案和会话 | Task 16 |
| Markdown/HTML/PDF 报告 | Task 17 |
| 新事实权威性、旧在途兼容、非破坏性 Cutover | Task 18 |
| change-note、生命周期、完整回归、性能复验、Stabilize | Task 19 |
| Contract 物理清理 | 稳定期后另写独立设计与计划；本计划不实施 |

## 执行完成后的交接

首次 Cutover 的完成条件是 Task 19 全部证据通过并进入 Stabilize，不是旧表已删除。稳定期结束后，如果旧 schema Run、队列消息、ProviderBatch、回调窗口和旧表生产读写全部归零，再针对最新代码与 Alembic head 新建独立 Contract 设计/计划；不得直接恢复本计划旧版本中的固定 `0031` 删除步骤。
