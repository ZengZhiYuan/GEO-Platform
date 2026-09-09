# 模力指数 `keywordEvaluations` 接管品牌评价词 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 让 `collection_source=molizhishu` 的目标品牌评价词直接使用 Provider 返回的 `keywordEvaluations`，完全跳过评价词 LLM，同时保持其他采集来源、统一事实表、指标与下游消费行为稳定。

**Architecture:** 模力指数 Adapter 将 `data.keywordEvaluations` 白名单化为 `PlatformAnswer` 结构字段，采集层持久化到 `Observation` 可空 JSON 列。情感服务按 Run 的 `collection_source` 在任务物化阶段分流：模力指数只校验和落地目标品牌 Provider 事实，其他来源继续走现有 LLM；两条路径最终共享 `BrandSentimentPhrase`、`ObservationBrand.sentiment_label` 和 `ObservationAnalysisState` 持久化边界。

**Tech Stack:** Python 3.12、FastAPI、SQLAlchemy 2.0、Alembic、Pydantic、pytest、respx、SQLite 测试数据库、PostgreSQL 生产数据库。

**Spec:** `docs/superpowers/specs/2026-09-01-molizhishu-keyword-evaluations-design.md`

## Global Constraints

- 仅 `collection_source=molizhishu` 使用 Provider 评价词；`official`、`aidso` 等来源的评价词 LLM 行为不变。
- 模力指数路径无论字段缺失、空数组还是内容非法，都不得回退调用 `template_key=extract_brand_sentiment_phrases`。
- `keywordEvaluations` 只归属 `RunBrandScope.brand_role='target'`；竞品和 Provider-only 品牌不得使用该列表生成事实。
- Provider 项只接受 `nature in {'positive','negative','neutral'}`、非空字符串 `keyword`、非空字符串 `context`，且完整 `context` 必须是回答原文子串。
- 不要求 `keyword` 精确出现在 `context` 中；`keyword` 最长 100 字符，`evidence_text` 最长 500 字符。
- `keywordEvaluations=[]` 且 `provider_sentiment` 合法时短语为空、标签采用 Provider 值；其他不可用情形标签必须为 `NULL`。
- Provider 事实写 `confidence=NULL`、`extraction_model_provider='molizhishu'`、`extraction_model_name=NULL`，不得合成置信度。
- `CURRENT_SENTIMENT_ANALYSIS_VERSION` 从 `1` 升至 `2`，新旧评价词口径不得进入同一兼容 cohort。
- migration 不扫描 `raw_response_json`，不自动回填历史数据；升级前历史回答在结构化列为空时保持不可用。
- neutral 进入筛选、默认词云和下钻；趋势仍只有 positive/negative 两条 presence 序列。
- 功能分支新增监测 change-note 并更新受影响生命周期文档，不直接修改两份监测总文档。
- 所有 Python、pytest 和 Alembic 命令使用 `backend\.venv\Scripts\` 下的显式可执行文件。
- 行为变更严格执行 Red-Green TDD；每个任务完成后先做局部验证，再进入下一任务。
- 未经用户明确授权，不执行 `git commit`、分支切换、合并、推送或创建 PR；以下任务以测试通过和 diff 审阅作为检查点。
- 当前 `geo_monitoring_0058` 明确拒绝完整离线 `upgrade head --sql`；本功能只验收新增区间 `upgrade geo_monitoring_0058:head --sql`，不得修改历史 migration 绕过该限制。

---

## File Map

| 文件 | 职责 |
| --- | --- |
| `backend/app/geo_monitoring/adapters/base.py` | 为统一 Adapter 返回对象增加 Provider 评价列表结构字段 |
| `backend/app/geo_monitoring/adapters/molizhishu.py` | 从轮询、Callback、final sweep 共用的结果载荷中白名单解析 `keywordEvaluations` |
| `backend/app/geo_monitoring/services/collection.py` | 将 Adapter 结构字段写入 Observation |
| `backend/app/geo_monitoring/observation_models.py` | 声明 Observation JSON 列和可空评价词置信度 |
| `backend/app/geo_monitoring/services/brand_sentiment.py` | Provider 校验、结果语义、来源路由、目标品牌清理、统一事实持久化和版本升级 |
| `backend/app/geo_monitoring/agents/graph.py` | 增加独立的 sentiment LLM 调用计数字段 |
| `backend/app/geo_monitoring/agents/nodes.py` | 分离品牌任务数与实际 LLM 调用数的运行时审计 |
| `backend/alembic/versions/20260901_0059_geo_monitoring_molizhishu_keyword_evaluations.py` | 新增结构化 JSON 列并放宽 confidence 可空约束 |
| `scripts/init_geo_monitoring.sql` | 同步空库 PostgreSQL 全量建表定义 |
| `backend/tests/geo_monitoring/adapters/test_molizhishu.py` | Adapter 三态和白名单解析测试 |
| `backend/tests/geo_monitoring/test_molizhishu_collection.py` | 轮询完成结构字段落库测试 |
| `backend/tests/geo_monitoring/test_molizhishu_callback.py` | Callback 结构字段落库测试 |
| `backend/tests/geo_monitoring/test_molizhishu_provider_batch.py` | final sweep 结构字段落库测试 |
| `backend/tests/geo_monitoring/test_brand_sentiment_analysis.py` | Provider 校验、路由、清理、API、版本及零 LLM 调用主测试 |
| `backend/tests/geo_monitoring/test_analysis_write_guard.py` | Provider 路径 execution token fencing 测试 |
| `backend/tests/geo_monitoring/agents/test_graph.py` | 任务数和 LLM 调用数分离测试 |
| `backend/tests/geo_monitoring/test_observation_models.py` | ORM 列类型和 nullable 契约测试 |
| `backend/tests/geo_monitoring/test_molizhishu_keyword_evaluations_migration.py` | 0059 在线 schema 变更测试 |
| `backend/tests/test_migration_baseline.py` | 单一 head 和 migration 顺序测试 |
| `backend/tests/geo_generate/optimization_analysis_factories.py` | 允许构造无置信度评价词事实 |
| `backend/tests/geo_generate/test_optimization_reason_evidence.py` | Provider 评价词进入优化理由证据的回归测试 |
| `docs/change-notes/molizhishu-keyword-evaluations.md` | 监测侧契约、测试和发布影响增量记录 |
| `docs/geo-monitor/采集任务生命周期说明.md` | 记录 Provider 字段从三类结果路径进入 Observation 的过程 |
| `docs/geo-monitor/分析任务生命周期说明.md` | 记录来源路由、状态码、版本和零 LLM 语义 |
| `docs/geo-monitor/设计文档.md` | 更新情感事实权威来源与数据模型 |
| `docs/geo-monitor/数据流转说明.md` | 更新 `keywordEvaluations` 到统一事实表的数据流 |

---

### Task 1: 扩展事实模型与 0059 migration

**Files:**

- Create: `backend/alembic/versions/20260901_0059_geo_monitoring_molizhishu_keyword_evaluations.py`
- Create: `backend/tests/geo_monitoring/test_molizhishu_keyword_evaluations_migration.py`
- Modify: `backend/app/geo_monitoring/observation_models.py:99-115,450-498`
- Modify: `backend/tests/geo_monitoring/test_observation_models.py`
- Modify: `backend/tests/test_migration_baseline.py:228-245`
- Modify: `scripts/init_geo_monitoring.sql:957-975,1151-1166`

**Interfaces:**

- Produces: `Observation.provider_keyword_evaluations_json: list | None`。
- Produces: `BrandSentimentPhrase.confidence: Decimal | None`。
- Produces: Alembic revision `geo_monitoring_0059`，`down_revision='geo_monitoring_0058'`。
- Consumed by: Tasks 2-6 的采集落库、Provider 情感事实、API 和下游回归。

- [ ] **Step 1: 先写 ORM 和 migration 失败测试**

在 `test_observation_models.py` 增加元数据断言：

```python
def test_provider_keyword_evaluations_and_nullable_sentiment_confidence_contract():
    observation = Observation.__table__.c
    phrases = BrandSentimentPhrase.__table__.c

    assert "provider_keyword_evaluations_json" in observation
    assert observation.provider_keyword_evaluations_json.nullable is True
    assert phrases.confidence.nullable is True
```

新建 0059 migration 测试，使用项目现有 `MigrationContext` / `Operations` 模式建立最小 SQLite 前置表，调用 `upgrade()` 后断言：

```python
import importlib.util
from pathlib import Path

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

_MIGRATION_PATH = (
    Path(__file__).resolve().parents[2]
    / "alembic"
    / "versions"
    / "20260901_0059_geo_monitoring_molizhishu_keyword_evaluations.py"
)

def _load_migration():
    spec = importlib.util.spec_from_file_location("migration_0059", _MIGRATION_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module

def _create_pre_0059_tables(connection) -> None:
    metadata = sa.MetaData()
    sa.Table(
        "geo_observation",
        metadata,
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("raw_response_json", sa.JSON(), nullable=True),
    )
    sa.Table(
        "geo_brand_sentiment_phrase",
        metadata,
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("confidence", sa.Numeric(8, 4), nullable=False),
    )
    metadata.create_all(connection)

def test_0059_adds_provider_json_and_makes_confidence_nullable(monkeypatch):
    migration = _load_migration()
    engine = sa.create_engine("sqlite+pysqlite:///:memory:")
    with engine.begin() as connection:
        _create_pre_0059_tables(connection)
        connection.execute(
            sa.text(
                "INSERT INTO geo_observation (id, raw_response_json) "
                "VALUES (100000000001, :raw)"
            ),
            {"raw": '{"data":{"keywordEvaluations":[]}}'},
        )
        operations = Operations(MigrationContext.configure(connection))
        monkeypatch.setattr(migration, "op", operations)
        migration.upgrade()

        inspector = sa.inspect(connection)
        observation = {c["name"]: c for c in inspector.get_columns("geo_observation")}
        phrases = {c["name"]: c for c in inspector.get_columns("geo_brand_sentiment_phrase")}
        assert observation["provider_keyword_evaluations_json"]["nullable"] is True
        assert phrases["confidence"]["nullable"] is True
        old_row = connection.execute(
            sa.text(
                "SELECT provider_keyword_evaluations_json "
                "FROM geo_observation WHERE id = 100000000001"
            )
        ).one()
        assert old_row[0] is None
```

同时在 `test_migration_baseline.py` 将监测 migration 末端期望更新为 `geo_monitoring_0059`，并断言其父 revision 是 `geo_monitoring_0058`。

- [ ] **Step 2: 运行测试证明当前模型缺少目标契约**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_observation_models.py backend\tests\geo_monitoring\test_molizhishu_keyword_evaluations_migration.py backend\tests\test_migration_baseline.py
```

Expected: FAIL，至少包含 `provider_keyword_evaluations_json` 不存在、`confidence.nullable` 为 false 或 0059 文件不存在。

- [ ] **Step 3: 实现 ORM 和 migration**

在 ORM 中使用项目统一 JSON 类型：

```python
provider_keyword_evaluations_json: Mapped[list | None] = mapped_column(
    JSON_VALUE, nullable=True
)

confidence: Mapped[Decimal | None] = mapped_column(
    Numeric(8, 4), nullable=True
)
```

0059 migration 使用与 0029 相同的跨数据库 JSON 类型，并为 SQLite 使用 batch alter：

```python
JSON_VALUE = postgresql.JSONB().with_variant(sa.JSON(), "sqlite")

revision = "geo_monitoring_0059"
down_revision = "geo_monitoring_0058"

def upgrade() -> None:
    op.add_column(
        "geo_observation",
        sa.Column("provider_keyword_evaluations_json", JSON_VALUE, nullable=True),
    )
    bind = op.get_bind()
    if bind.dialect.name == "sqlite":
        with op.batch_alter_table("geo_brand_sentiment_phrase") as batch_op:
            batch_op.alter_column(
                "confidence",
                existing_type=sa.Numeric(8, 4),
                nullable=True,
            )
    else:
        op.alter_column(
            "geo_brand_sentiment_phrase",
            "confidence",
            existing_type=sa.Numeric(8, 4),
            nullable=True,
        )

def downgrade() -> None:
    raise RuntimeError(
        "geo_monitoring_0059 has nullable provider sentiment facts; "
        "restore the pre-release database backup instead of downgrading"
    )
```

同步 `scripts/init_geo_monitoring.sql`：在 `provider_sentiment` 后增加
`provider_keyword_evaluations_json JSONB`，并移除 `confidence NUMERIC(8, 4)` 的 `NOT NULL`。

- [ ] **Step 4: 验证模型、migration、单一 head 和新增离线区间**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_observation_models.py backend\tests\geo_monitoring\test_molizhishu_keyword_evaluations_migration.py backend\tests\test_migration_baseline.py
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini heads
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini upgrade geo_monitoring_0058:head --sql
```

Expected: pytest PASS；`heads` 仅显示 `geo_monitoring_0059 (head)`；离线 SQL 包含新增 JSON 列和 `DROP NOT NULL` 等价 DDL，且不执行历史数据更新。

---

### Task 2: 统一解析并持久化 Provider 结构字段

**Files:**

- Modify: `backend/app/geo_monitoring/adapters/base.py:30-48`
- Modify: `backend/app/geo_monitoring/adapters/molizhishu.py:161-178,520-539,846-876`
- Modify: `backend/app/geo_monitoring/services/collection.py:828-843`
- Modify: `backend/tests/geo_monitoring/adapters/test_molizhishu.py:273-325,1170-1235`
- Modify: `backend/tests/geo_monitoring/test_molizhishu_collection.py:773-804`
- Modify: `backend/tests/geo_monitoring/test_molizhishu_callback.py:78-104,235-320`
- Modify: `backend/tests/geo_monitoring/test_molizhishu_provider_batch.py:1228-1298`

**Interfaces:**

- Produces: `PlatformAnswer.provider_keyword_evaluations: list[dict[str, Any]] | None`。
- Produces: `_extract_provider_keyword_evaluations(data: dict[str, Any]) -> list[dict[str, Any]] | None`。
- Consumes: Task 1 的 `Observation.provider_keyword_evaluations_json`。
- Guarantees: 普通轮询和 `platform_answer_from_molizhishu_result()` 共用同一解析函数；Callback、final sweep 均经后者收敛。

- [ ] **Step 1: 写 Adapter 三态、白名单和共用转换失败测试**

在 Adapter 测试中覆盖合法列表、空列表、字段缺失、外层非数组、数组非对象项：

```python
@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ([], []),
        (None, None),
        ({"keyword": "错误外层"}, None),
        (["bad", {"keyword": "体验好", "nature": "positive", "context": "体验很好", "extra": "drop"}], [{}, {"keyword": "体验好", "nature": "positive", "context": "体验很好"}]),
    ],
)
def test_extract_provider_keyword_evaluations_preserves_tristate_and_whitelist(value, expected):
    payload = {"data": {"answerContent": "体验很好"}}
    if value is not None:
        payload["data"]["keywordEvaluations"] = value
    assert _extract_provider_keyword_evaluations(payload) == expected
```

再为 `platform_answer_from_molizhishu_result()` 增加断言，证明 Callback/final sweep 使用同一字段：

```python
items = [{
    "keyword": "影像体验出色",
    "nature": "positive",
    "context": "影像与鸿蒙生态体验出色",
}]
answer = platform_answer_from_molizhishu_result(
    {"answerContent": "影像与鸿蒙生态体验出色", "keywordEvaluations": items},
    model="molizhishu:qianwen",
    subtask_id="sub-1",
)
assert answer.provider_keyword_evaluations == items
```

- [ ] **Step 2: 运行 Adapter 测试证明结构字段尚不存在**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\adapters\test_molizhishu.py -k "keyword_evaluations"
```

Expected: FAIL，提示解析函数或 `PlatformAnswer.provider_keyword_evaluations` 不存在。

- [ ] **Step 3: 增加 PlatformAnswer 字段和白名单解析函数**

在 `PlatformAnswer` 末尾增加默认字段，并把 `provider_sentiment` 注释修正为针对 `monitorKeywords` 的本品情感：

```python
provider_keyword_evaluations: list[dict[str, Any]] | None = None
```

在模力指数 Adapter 中实现：

```python
_KEYWORD_EVALUATION_KEYS = ("keyword", "nature", "context")

def _extract_provider_keyword_evaluations(
    data: dict[str, Any],
) -> list[dict[str, Any]] | None:
    raw = _result_payload(data).get("keywordEvaluations")
    if not isinstance(raw, list):
        return None
    return [
        {key: item[key] for key in _KEYWORD_EVALUATION_KEYS if key in item}
        if isinstance(item, dict)
        else {}
        for item in raw
    ]
```

普通 `query()` 和 `platform_answer_from_molizhishu_result()` 构造 `PlatformAnswer` 时都传入：

```python
# MolizhishuAdapter.query()
provider_keyword_evaluations=_extract_provider_keyword_evaluations(result_data)

# platform_answer_from_molizhishu_result()
provider_keyword_evaluations=_extract_provider_keyword_evaluations(envelope)
```

- [ ] **Step 4: 写轮询、Callback、final sweep 结构化落库失败测试**

在三个现有集成测试载荷中加入同一评价列表，并分别断言：

```python
expected = [
    {
        "keyword": "影像体验出色",
        "nature": "positive",
        "context": "影像与鸿蒙生态体验出色",
    }
]
assert observation.provider_keyword_evaluations_json == expected
```

同时保留现有 `raw_response_json`、引用、截图和推理断言，证明新增字段不改变其他事实。

- [ ] **Step 5: 在共享成功持久化边界写 Observation 字段**

在 `_persist_observation_success()` 与 `provider_sentiment` 相邻位置增加：

```python
observation.provider_keyword_evaluations_json = (
    answer.provider_keyword_evaluations
)
```

不在 Callback 或 final sweep 分支重复赋值；它们必须继续调用共享 `PlatformAnswer` 转换和 `_persist_observation_success()`。

- [ ] **Step 6: 验证三类采集完成路径**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\adapters\test_molizhishu.py -k "keyword_evaluations"
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_molizhishu_collection.py -k "keyword_evaluations or screenshot_sentiment"
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_molizhishu_callback.py -k "keyword_evaluations or completed_callback"
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_molizhishu_provider_batch.py -k "final_sweep"
```

Expected: 全部 PASS，三条路径写入完全相同的白名单列表；缺失与非数组均写 `NULL`，明确空数组写 `[]`。

---

### Task 3: 实现 Provider 校验结果与来源中立的持久化边界

**Files:**

- Modify: `backend/app/geo_monitoring/services/brand_sentiment.py:59-287`
- Modify: `backend/tests/geo_monitoring/test_brand_sentiment_analysis.py:50-425`

**Interfaces:**

- Produces: `ProviderSentimentOutcome` 不可变数据类。
- Produces: `build_provider_sentiment_outcome(*, keyword_evaluations: Any, provider_sentiment: str | None, answer_text: str) -> ProviderSentimentOutcome`。
- Produces: `_persist_validated_observation_brand_sentiment_success(db: Session, *, observation_id: int, observation_brand: ObservationBrand, phrase_payloads: Sequence[dict[str, Any]], sentiment_label: SentimentLabel, model_provider: str | None, model_name: str | None, analysis_version: int = CURRENT_SENTIMENT_ANALYSIS_VERSION, analysis_state: ObservationAnalysisState | None = None) -> SentimentLabel`。
- Preserves: `persist_observation_brand_sentiment_success()` 作为 LLM 校验包装器，继续执行置信度、证据和品牌指向过滤。
- Consumed by: Task 4 的模力指数来源路由。

- [ ] **Step 1: 写 Provider 转换表驱动失败测试**

覆盖官方示例式归一化关键词、三种 nature、mixed、部分非法、全部非法、空值：

```python
def test_provider_keyword_does_not_need_to_be_exact_context_substring():
    outcome = build_provider_sentiment_outcome(
        keyword_evaluations=[{
            "keyword": "影像体验出色",
            "nature": "positive",
            "context": "影像与鸿蒙生态体验出色",
        }],
        provider_sentiment="negative",
        answer_text="该产品影像与鸿蒙生态体验出色，适合商务人士。",
    )
    assert outcome.status == "success"
    assert outcome.sentiment_label == "positive"
    assert outcome.phrase_payloads[0] == {
        "sentiment": "positive",
        "raw_phrase": "影像体验出色",
        "normalized_phrase": "影像体验出色",
        "evidence_text": "影像与鸿蒙生态体验出色",
        "confidence": None,
    }
```

空值语义必须分别断言：

```python
assert build_provider_sentiment_outcome(
    keyword_evaluations=[], provider_sentiment="neutral", answer_text="回答"
).sentiment_label == "neutral"
assert build_provider_sentiment_outcome(
    keyword_evaluations=None, provider_sentiment="positive", answer_text="回答"
).error_code == "provider_keyword_evaluations_unavailable"
assert build_provider_sentiment_outcome(
    keyword_evaluations=[{}], provider_sentiment="positive", answer_text="回答"
).error_code == "provider_keyword_evaluations_invalid"
```

- [ ] **Step 2: 运行纯转换测试证明函数尚不存在**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_brand_sentiment_analysis.py -k "provider_keyword or provider_empty"
```

Expected: FAIL，提示 `ProviderSentimentOutcome` 或 `build_provider_sentiment_outcome` 不存在。

- [ ] **Step 3: 实现明确的 Provider outcome**

在情感服务增加：

```python
_VALID_SENTIMENTS = {"positive", "negative", "neutral"}

@dataclass(frozen=True)
class ProviderSentimentOutcome:
    status: str
    phrase_payloads: tuple[dict[str, Any], ...]
    sentiment_label: SentimentLabel | None
    error_code: str | None
    error_message: str | None
    valid_count: int
    invalid_count: int

def _provider_failure(
    error_code: str,
    *,
    invalid_count: int = 0,
) -> ProviderSentimentOutcome:
    messages = {
        "provider_keyword_evaluations_unavailable": "provider keyword evaluations unavailable",
        "provider_keyword_evaluations_invalid": "provider keyword evaluations contain no valid item",
    }
    return ProviderSentimentOutcome(
        status="failed",
        phrase_payloads=(),
        sentiment_label=None,
        error_code=error_code,
        error_message=messages[error_code],
        valid_count=0,
        invalid_count=invalid_count,
    )
```

`build_provider_sentiment_outcome()` 按以下固定顺序实现：

```python
if not isinstance(keyword_evaluations, list):
    return _provider_failure("provider_keyword_evaluations_unavailable")
if not keyword_evaluations:
    sentiment = (provider_sentiment or "").strip()
    if sentiment in _VALID_SENTIMENTS:
        return ProviderSentimentOutcome("success", (), sentiment, None, None, 0, 0)
    return _provider_failure("provider_keyword_evaluations_unavailable")

valid = []
seen = set()
invalid_count = 0
for item in keyword_evaluations:
    if not isinstance(item, Mapping):
        invalid_count += 1
        continue
    nature = item.get("nature")
    keyword = item.get("keyword")
    context = item.get("context")
    if not isinstance(nature, str) or nature.strip() not in _VALID_SENTIMENTS:
        invalid_count += 1
        continue
    if not isinstance(keyword, str) or not _normalize_phrase(keyword):
        invalid_count += 1
        continue
    if not isinstance(context, str) or not context.strip():
        invalid_count += 1
        continue
    evidence = context.strip()
    if not _evidence_in_answer(evidence, answer_text):
        invalid_count += 1
        continue
    phrase = _normalize_phrase(keyword)
    key = (nature.strip(), phrase[:100])
    if key in seen:
        continue
    seen.add(key)
    valid.append({
        "sentiment": nature.strip(),
        "raw_phrase": phrase[:100],
        "normalized_phrase": phrase[:100],
        "evidence_text": evidence[:500],
        "confidence": None,
    })

if not valid:
    return _provider_failure(
        "provider_keyword_evaluations_invalid",
        invalid_count=invalid_count,
    )
return ProviderSentimentOutcome(
    status="success",
    phrase_payloads=tuple(valid),
    sentiment_label=derive_sentiment_label(valid),
    error_code=None,
    error_message=None,
    valid_count=len(valid),
    invalid_count=invalid_count,
)
```

同时把 `derive_sentiment_label()` 的取值方式扩展为兼容 ORM 对象和 Mapping：Mapping 读取 `item.get("sentiment")`，其他对象继续读取 `getattr(item, "sentiment", None)`。有合法项时标签仅由合法 `nature` 汇总；Task 4 在拥有 Run / Observation 上下文的位置记录 Provider 标签冲突 warning。

- [ ] **Step 4: 写 nullable confidence 和显式标签持久化失败测试**

新增测试直接调用来源中立持久化边界：

```python
label = _persist_validated_observation_brand_sentiment_success(
    db,
    observation_id=seeded["observation_id"],
    observation_brand=target,
    phrase_payloads=outcome.phrase_payloads,
    sentiment_label=outcome.sentiment_label,
    model_provider="molizhishu",
    model_name=None,
)
db.commit()
assert label == "positive"
assert db.scalar(select(BrandSentimentPhrase.confidence)) is None
```

另测空短语加显式 `sentiment_label='neutral'` 能写 `success`，且数据库中没有伪短语。

- [ ] **Step 5: 提炼共享持久化内核，保持 LLM 包装器行为**

来源中立内核只做替换和状态写入：

```python
rows = [
    BrandSentimentPhrase(
        id=fact_id,
        observation_brand_id=observation_brand.id,
        sentiment=item["sentiment"],
        raw_phrase=item["raw_phrase"],
        normalized_phrase=item["normalized_phrase"],
        evidence_text=item["evidence_text"],
        confidence=item.get("confidence"),
        extraction_model_provider=model_provider,
        extraction_model_name=model_name,
        extraction_version=analysis_version,
    )
    for fact_id, item in zip(ids, phrase_payloads, strict=True)
]
observation_repo.replace_sentiment_phrases_for_brand(db, observation_brand.id, rows)
observation_brand.sentiment_label = sentiment_label
```

现有 `persist_observation_brand_sentiment_success()` 保留所有 LLM 过滤，再以
`derive_sentiment_label(filtered)` 调用共享内核；其默认空集合行为仍是 neutral。Provider 路径直接调用共享内核，不经过 `MIN_SENTIMENT_PHRASE_CONFIDENCE`。

- [ ] **Step 6: 验证 Provider 转换和原 LLM 持久化回归**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_brand_sentiment_analysis.py -k "derive_brand_sentiment_label or provider_keyword or provider_empty or same_answer or failed_brand"
```

Expected: 全部 PASS；Provider 行置信度为 `NULL`，LLM 行仍保存真实 decimal 置信度并执行现有阈值。

---

### Task 4: 按来源路由情感任务并修正运行时 LLM 计数

**Files:**

- Modify: `backend/app/geo_monitoring/services/brand_sentiment.py:320-696`
- Modify: `backend/app/geo_monitoring/agents/graph.py:14-37`
- Modify: `backend/app/geo_monitoring/agents/nodes.py:139-205`
- Modify: `backend/tests/geo_monitoring/test_brand_sentiment_analysis.py:428-850,1422-1650`
- Modify: `backend/tests/geo_monitoring/test_analysis_write_guard.py:468-646`
- Modify: `backend/tests/geo_monitoring/agents/test_graph.py:315-338`

**Interfaces:**

- Produces: `_ProviderSentimentJob(observation_id, observation_brand_id, answer_text, keyword_evaluations, provider_sentiment)`。
- Changes: `extract_observation_brand_sentiments_for_run()` summary 增加 `llm_call_count: int`。
- Changes: `AnalysisState.sentiment_llm_call_count: int`；`sentiment_job_count` 继续表示成功或失败的品牌级处理任务数。
- Consumes: Task 3 的 `build_provider_sentiment_outcome()` 和共享持久化内核。
- Preserves: execution token fencing、每品牌短事务、LLM await 前结束读事务、有界并发和查询数上限。

- [ ] **Step 1: 扩展情感种子并写模力指数零 LLM 主路径失败测试**

让 `_seed_fact_sentiment_observation()` 接受：

```python
def _seed_fact_sentiment_observation(
    db,
    *,
    collection_source: str = "official",
    provider_keyword_evaluations: list[dict[str, Any]] | None = None,
    provider_sentiment: str | None = None,
) -> dict[str, Any]:
```

将参数写入 Run 和 Observation，然后新增：

```python
def test_molizhishu_uses_provider_target_only_without_sentiment_llm(session_factory):
    seeded = _seed_molizhishu_sentiment(
        session_factory,
        keyword_evaluations=[
            {"keyword": "体验很好", "nature": "positive", "context": "杭州宋城体验很好"},
            {"keyword": "位置便利", "nature": "neutral", "context": "杭州宋城位置便利"},
        ],
    )
    llm = SentimentFakeLLM()
    summary = _run_observation_sentiment_extract(db, seeded=seeded, llm=llm)

    assert [c for c in llm.calls if c.template_key == "extract_brand_sentiment_phrases"] == []
    assert summary["llm_call_count"] == 0
    assert target.sentiment_label == "positive"
    assert competitor.sentiment_label is None
    assert {p.sentiment for p in target_phrases} == {"positive", "neutral"}
    assert all(p.extraction_model_provider == "molizhishu" for p in target_phrases)
```

- [ ] **Step 2: 写空值、失败、跳过和旧事实清理失败测试**

使用参数化用例断言 AnalysisState：

```python
@pytest.mark.parametrize(
    ("items", "provider_sentiment", "status", "error_code", "label"),
    [
        ([], "positive", "success", None, "positive"),
        ([], None, "failed", "provider_keyword_evaluations_unavailable", None),
        (None, "positive", "failed", "provider_keyword_evaluations_unavailable", None),
        ([{}], "positive", "failed", "provider_keyword_evaluations_invalid", None),
    ],
)
def test_molizhishu_provider_outcome_state(
    session_factory, items, provider_sentiment, status, error_code, label
):
    init_segment_ids(session_factory)
    try:
        with session_factory() as db:
            seeded = _seed_fact_sentiment_observation(
                db,
                collection_source="molizhishu",
                provider_keyword_evaluations=items,
                provider_sentiment=provider_sentiment,
            )
        with session_factory() as db:
            summary = _run_observation_sentiment_extract(
                db,
                seeded=seeded,
                llm=SentimentFakeLLM(),
            )
            assert summary["llm_call_count"] == 0
        with session_factory() as db:
            target = db.get(ObservationBrand, seeded["target_brand_row_id"])
            state = db.execute(
                select(ObservationAnalysisState).where(
                    ObservationAnalysisState.observation_brand_id == target.id,
                    ObservationAnalysisState.analyzer_code == "sentiment",
                )
            ).scalar_one()
            assert state.status == status
            assert state.error_code == error_code
            assert target.sentiment_label == label
    finally:
        shutdown_id_generator()
```

这里的测试体必须检查目标短语被整体替换，并检查：

- 未提及目标品牌为 `skipped/brand_not_mentioned`；
- scope 缺失为 `skipped/scope_missing`；
- 竞品和 Provider-only 品牌为 `skipped/provider_target_only`；
- 重跑前人为写入的目标和竞品 LLM 短语均被清空，不残留旧来源事实；
- 部分非法列表只丢弃非法项，AnalysisState 仍为 success，warning 含合法数和非法数。

增加一个仅写 `raw_response_json`、结构化列保持 `None` 的历史样本，执行后断言
`failed/provider_keyword_evaluations_unavailable` 且评价词 LLM 调用为零，以锁定“不在分析阶段回退解析原始响应”：

```python
with session_factory() as db:
    seeded = _seed_fact_sentiment_observation(
        db,
        collection_source="molizhishu",
        provider_keyword_evaluations=None,
        provider_sentiment=None,
    )
    observation = db.get(Observation, seeded["observation_id"])
    observation.raw_response_json = {
        "result": {
            "data": {
                "keywordEvaluations": [{
                    "keyword": "历史好评",
                    "nature": "positive",
                    "context": "杭州宋城体验很好",
                }]
            }
        }
    }
    db.commit()
with session_factory() as db:
    llm = SentimentFakeLLM()
    _run_observation_sentiment_extract(db, seeded=seeded, llm=llm)
    assert [
        c for c in llm.calls
        if c.template_key == "extract_brand_sentiment_phrases"
    ] == []
    state = db.execute(
        select(ObservationAnalysisState).where(
            ObservationAnalysisState.observation_brand_id
            == seeded["target_brand_row_id"],
            ObservationAnalysisState.analyzer_code == "sentiment",
        )
    ).scalar_one()
    assert state.error_code == "provider_keyword_evaluations_unavailable"
```

- [ ] **Step 3: 运行来源路由测试证明当前实现仍调用 LLM**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_brand_sentiment_analysis.py -k "molizhishu_provider or molizhishu_uses_provider"
```

Expected: FAIL；当前实现会为目标和竞品调用 LLM，且无法写 Provider nullable-confidence 事实或目标状态码。

- [ ] **Step 4: 在任务物化前按 Run 来源分流**

读取 `MonitorRun` 后保存 `is_molizhishu = run.collection_source == "molizhishu"`。批量加载候选 Observation 的所有 `ObservationBrand`，按以下分支构造任务：

```python
if is_molizhishu:
    if scope is None:
        deferred_skips.append(_ObservationSentimentSkip(
            observation_id=observation.id,
            observation_brand_id=brand_row.id,
            error_code="scope_missing",
            error_message="run_brand_scope_missing",
        ))
    elif scope.brand_role != "target":
        deferred_skips.append(_ObservationSentimentSkip(
            observation_id=observation.id,
            observation_brand_id=brand_row.id,
            error_code="provider_target_only",
            error_message="provider keyword evaluations only describe target brand",
        ))
    elif not brand_row.is_mentioned:
        deferred_skips.append(_ObservationSentimentSkip(
            observation_id=observation.id,
            observation_brand_id=brand_row.id,
            error_code="brand_not_mentioned",
            error_message="target brand not mentioned",
        ))
    else:
        provider_jobs.append(_ProviderSentimentJob(
            observation_id=observation.id,
            observation_brand_id=brand_row.id,
            answer_text=answer_text,
            keyword_evaluations=observation.provider_keyword_evaluations_json,
            provider_sentiment=observation.provider_sentiment,
        ))
    continue

if not brand_row.is_mentioned:
    continue
brand_terms = tuple(
    _brand_terms_for_scope(
        scope,
        snapshot_aliases=snapshot_aliases_by_scope.get(scope.id),
        identity_aliases=aliases_by_identity.get(scope.brand_identity_id, ()),
    )
)
brand_name = brand_terms[0] if brand_terms else scope.display_name_snapshot
llm_jobs.append(_ObservationSentimentJob(
    observation_id=observation.id,
    observation_brand_id=brand_row.id,
    answer_text=answer_text,
    brand_terms=brand_terms,
    brand_name=brand_name,
    aliases=tuple(brand_terms[1:]),
    prompt_type=prompt.prompt_type if prompt else "",
    platform_code=observation.platform_code,
    prompt_text=prompt.prompt_text if prompt else "",
))
```

只对 `llm_jobs` 调用 `gather_bounded()`；Provider jobs 同步调用纯转换函数。两类 outcome 在相同的批量预加载、`_require_current_token()`、共享持久化和每品牌 commit 边界写入。

Provider outcome 生成后在拥有业务标识的位置记录可审计 warning：

```python
if outcome.invalid_count:
    logger.warning(
        "molizhishu keyword evaluations partially invalid run_id=%s obs=%s valid=%s invalid=%s",
        run_id,
        job.observation_id,
        outcome.valid_count,
        outcome.invalid_count,
    )
if (
    outcome.status == "success"
    and job.provider_sentiment in _VALID_SENTIMENTS
    and outcome.phrase_payloads
    and job.provider_sentiment != outcome.sentiment_label
):
    logger.warning(
        "molizhishu keyword/provider sentiment conflict run_id=%s obs=%s keyword_label=%s provider_label=%s",
        run_id,
        job.observation_id,
        outcome.sentiment_label,
        job.provider_sentiment,
    )
```

- [ ] **Step 5: 将版本升级为 2 并保持 cohort 隔离**

```python
CURRENT_SENTIMENT_ANALYSIS_VERSION = 2
```

所有 success、failed、skipped 分支都通过默认参数写入版本 2；`BrandSentimentPhrase.extraction_version`、`ObservationBrand.analysis_version`、sentiment `ObservationAnalysisState.analysis_version` 必须一致。测试种子中表示当前情感口径的位置改为引用该常量，不再借用 `CURRENT_NORMALIZATION_VERSION`。

- [ ] **Step 6: 写 Provider 路径 fencing 和幂等失败测试**

在 `test_analysis_write_guard.py` 复用现有 stale token 种子，把 Run 改为 molizhishu 并写结构列表：

```python
with pytest.raises(AnalysisExecutionFenced):
    asyncio.run(extract_observation_brand_sentiments_for_run(
        db,
        run_id=run_id,
        llm_client=SentimentFakeLLM(),
        brand_names={},
        target_brand_id=None,
        target_aliases=(),
        competitor_brand_ids=(),
        execution_token="stale-token",
    ))
assert _sentiment_fact_snapshot(db, observation_brand_id) == before
```

另在主测试连续执行两次有效 Provider 分析，断言短语数量不翻倍、标签和 AnalysisState 不变。

- [ ] **Step 7: 分离品牌任务数和真实情感 LLM 调用数**

情感 summary 返回：

```python
return {
    "extracted_count": extracted_count,
    "failed_count": failed_count,
    "skipped_count": skipped_count,
    "llm_call_count": len(llm_jobs),
}
```

在 `AnalysisState` 增加 `sentiment_llm_call_count`。节点写入：

```python
sentiment_job_count = summary["extracted_count"] + summary["failed_count"]
return {
    "brand_sentiment_summary": summary,
    "sentiment_job_count": sentiment_job_count,
    "sentiment_llm_call_count": summary["llm_call_count"],
    "stage_durations_ms": {
        **state.get("stage_durations_ms", {}),
        "extract_brand_sentiment": _stage_duration_ms(stage_started),
    },
}
```

运行时总 LLM 数改为：

```python
runtime["llm_call_counts"] = int(source_summary.get("llm_call_count") or 0) + int(
    state.get("sentiment_llm_call_count") or 0
)
```

更新 graph 测试：official 仍满足 sentiment LLM 数等于 sentiment job 数；molizhishu 则 sentiment job 数大于零但 sentiment LLM 数为零。

- [ ] **Step 8: 验证完整情感路由、fencing、并发和查询上限**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_brand_sentiment_analysis.py
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_analysis_write_guard.py -k "sentiment"
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\agents\test_graph.py
```

Expected: 全部 PASS；official 并发和置信度测试不变；molizhishu 的评价词 LLM 调用为零；stale token 零写入；批量查询测试不出现 Observation 级 N+1。

---

### Task 5: 开放 neutral 词云与 nullable confidence 下钻契约

**Files:**

- Modify: `backend/app/geo_monitoring/services/brand_sentiment.py:890-901,981-1021,1147-1201,1293-1318`
- Modify: `backend/tests/geo_monitoring/test_brand_sentiment_analysis.py:852-1420`

**Interfaces:**

- Changes: `/brand-sentiment/filters` 返回 positive、negative、neutral。
- Changes: `/brand-sentiment/phrases` 和下钻 `sentiment` 接受 positive、negative、neutral。
- Changes: 下钻 `confidence` 为 decimal string 或 `null`。
- Preserves: 默认词云不筛情感、趋势只有 positive/negative、目标品牌和兼容 cohort 限制不变。

- [ ] **Step 1: 修改接口前局部读取当前监测 API 契约**

Run:

```powershell
rg -n -C 20 "brand-sentiment|评价词|confidence|sentiment" docs\API接口文档.md
```

Expected: 定位当前 filters、phrases、answers 和趋势契约；只把它作为现状核对，本功能分支不直接修改该总文档。

- [ ] **Step 2: 先写 neutral 筛选、默认词云和空置信度失败测试**

更新 API 种子：neutral outcome 也创建评价词，并使用当前情感分析版本。新增断言：

```python
filters = client.get(
    "/api/geo-monitoring/brand-sentiment/filters",
    params={"project_id": seeded["project_id"]},
).json()["data"]
assert {item["value"] for item in filters["sentiments"]} == {
    "positive", "negative", "neutral"
}

cloud = client.get(
    "/api/geo-monitoring/brand-sentiment/phrases",
    params={"project_id": seeded["project_id"], "run_id": seeded["run_id"]},
).json()["data"]
assert "neutral" in {item["sentiment"] for item in cloud["items"]}
```

为一条 Provider 风格事实设置 `confidence=None`，下钻后断言 `item["confidence"] is None`；另保留 LLM 行断言为 `"0.9000"`。同时测试 `sentiment=neutral` 返回 200，`sentiment=mixed` 仍返回业务参数错误。

- [ ] **Step 3: 运行 API 测试证明 neutral 当前被拒绝**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_brand_sentiment_analysis.py -k "sentiment_filters or neutral_phrase or nullable_confidence"
```

Expected: FAIL；filters 缺 neutral、显式 neutral 被拒绝或空 confidence 被序列化为字符串 `"None"`。

- [ ] **Step 4: 最小修改读服务契约**

将两个输入校验集合统一为：

```python
_PHRASE_SENTIMENTS = {"positive", "negative", "neutral"}
```

错误消息同步为“sentiment 仅支持 positive、negative 或 neutral”。filters 增加：

```python
{"value": "neutral", "label": "中性"}
```

下钻序列化改为：

```python
"confidence": str(phrase.confidence) if phrase.confidence is not None else None,
```

不得给 `trend` 增加 neutral 指标，不得把 `keywordEvaluations` 加入 `raw_response_safe`。

- [ ] **Step 5: 验证 API、overview 和趋势未漂移**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_brand_sentiment_analysis.py -k "sentiment_six_outcomes or sentiment_failure or sentiment_phrases or sentiment_phrase_answers or sentiment_trend or sentiment_filters or neutral"
```

Expected: 全部 PASS；默认词云包含 neutral；overview 六类分母不变；趋势响应仍只有 `positive_rate` 和 `negative_rate`。

---

### Task 6: 验证 GEO 优化证据与模力指数集成回归

**Files:**

- Modify: `backend/tests/geo_generate/optimization_analysis_factories.py:559-580`
- Modify: `backend/tests/geo_generate/test_optimization_reason_evidence.py:452-493`
- Test only: `backend/app/geo_generate/services/optimization/reason_evidence.py:154-264`
- Test only: `backend/tests/geo_monitoring/test_molizhishu_analysis_regression.py`
- Test only: `backend/tests/geo_monitoring/test_observation_scope.py`

**Interfaces:**

- Changes test factory: `add_sentiment_phrase(db: Session, *, observation_brand_id: int, sentiment: str, raw_phrase: str, evidence_text: str, confidence: Decimal | None = Decimal('1.0000'), model_provider: str | None = None) -> int`。
- Verifies: `load_optimization_reason_evidence()` 继续只消费目标品牌的 `sentiment`、`raw_phrase`、`evidence_text`，不依赖 confidence。
- Verifies: 新旧 sentiment version 和不同 collection source 不混入同一读侧 cohort。

- [ ] **Step 1: 写无置信度 Provider 证据失败测试**

扩展测试 factory 签名并新增：

```python
add_sentiment_phrase(
    db,
    observation_brand_id=brand_id,
    sentiment="neutral",
    raw_phrase="位置便利",
    evidence_text="杭州宋城位置便利",
    confidence=None,
    model_provider="molizhishu",
)
bundle = load_optimization_reason_evidence(
    db,
    project_id=graph["project_id"],
    target_brand_id=graph["target_brand_id"],
    monitor_run_ids=(run.id,),
    prompt_ids=(prompt_id,),
)
evidence = bundle.observations_by_prompt[prompt_id][0].sentiment_evidence
assert [(item.sentiment, item.raw_phrase, item.evidence_text) for item in evidence] == [
    ("neutral", "位置便利", "杭州宋城位置便利")
]
```

- [ ] **Step 2: 运行测试证明 factory 目前不接受 nullable confidence**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_generate\test_optimization_reason_evidence.py -k "provider or sentiment_phrases"
```

Expected: FAIL，测试 factory 不接受 `confidence` / `model_provider` 参数或无法构造空置信度事实。

- [ ] **Step 3: 只扩展测试 factory，不修改生产下游读取逻辑**

```python
def add_sentiment_phrase(
    db: Session,
    *,
    observation_brand_id: int,
    sentiment: str,
    raw_phrase: str,
    evidence_text: str,
    confidence: Decimal | None = Decimal("1.0000"),
    model_provider: str | None = None,
) -> int:
    phrase = raw_phrase.strip()
    row = BrandSentimentPhrase(
        id=next_segment_id(),
        observation_brand_id=observation_brand_id,
        sentiment=sentiment,
        raw_phrase=phrase,
        normalized_phrase=phrase,
        evidence_text=evidence_text,
        confidence=confidence,
        extraction_model_provider=model_provider,
    )
    db.add(row)
    db.flush()
    return int(row.id)
```

如果生产 `reason_evidence.py` 在本步骤需要修改，先停止并证明是哪一行读取了 confidence；按当前代码事实预期无需修改。

- [ ] **Step 4: 验证优化证据、cohort 和模力指数端到端分析回归**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_generate\test_optimization_reason_evidence.py
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_observation_scope.py
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_molizhishu_analysis_regression.py
```

Expected: 全部 PASS；Provider 短语自然进入目标品牌优化证据；当前版本 Run 可读，旧版本 Run 被 sentiment-compatible 读侧排除；模力指数其他排名、指标和报告上下文不回归。

---

### Task 7: 更新监测增量文档和生命周期文档

**Files:**

- Create: `docs/change-notes/molizhishu-keyword-evaluations.md`
- Modify: `docs/geo-monitor/采集任务生命周期说明.md`
- Modify: `docs/geo-monitor/分析任务生命周期说明.md`
- Modify: `docs/geo-monitor/设计文档.md`
- Modify: `docs/geo-monitor/数据流转说明.md`
- Verify only: `docs/API接口文档.md`
- Verify only: `docs/原型功能_API映射整合精简版.md`

**Interfaces:**

- Produces: 功能分支的监测契约增量记录。
- Preserves: 两份总文档只由 `test` 或指定集成分支依据 change-note 同步。

- [ ] **Step 1: 写 change-note 的完整契约变化**

change-note 必须包含以下明确内容：

```markdown
# 模力指数 keywordEvaluations 接管品牌评价词

## 契约变化
- collection_source=molizhishu 的目标品牌评价词权威来源改为 data.keywordEvaluations。
- keyword/nature/context 分别映射到 raw_phrase+normalized_phrase/sentiment/evidence_text。
- Provider 评价词 confidence 为 null；extraction_model_provider 为 molizhishu。
- filters、phrases、answers 的 sentiment 支持 neutral，answers.confidence 为 string|null。

## 失败与兼容
- 缺失、非法及无可用标签的空数组不回退 LLM，sentiment_label 为 null。
- 空数组且 provider_sentiment 合法时无短语但标签成功。
- 只处理目标品牌；重跑清除旧竞品/Provider-only LLM 情感事实。
- sentiment analysis version=2；不自动回填历史 raw_response_json。

## 原型影响
- 评价词词云和下钻新增中性项；趋势不增加中性序列。

## 验证
- 列出本计划 Tasks 1-6 实际执行并通过的命令。

## 生命周期、配置与部署影响
- migration 先行，API/worker/scheduler 同步发布；无新增配置或密钥；应用回滚不自动 downgrade 数据库。
```

- [ ] **Step 2: 更新四份专项文档中的单一事实来源描述**

必须明确写出如下数据流和状态，不用模糊的“Provider 情感”代替：

```text
data.keywordEvaluations
  -> PlatformAnswer.provider_keyword_evaluations
  -> Observation.provider_keyword_evaluations_json
  -> molizhishu 目标 ObservationBrand
  -> geo_brand_sentiment_phrase / sentiment_label / sentiment AnalysisState
```

分析生命周期列出 `provider_keyword_evaluations_unavailable`、
`provider_keyword_evaluations_invalid`、`brand_not_mentioned`、`scope_missing`、
`provider_target_only`；采集生命周期说明轮询、Callback、final sweep 共用解析；设计与数据流文档说明 confidence 可空、版本 2 和历史不回填。

- [ ] **Step 3: 执行文档局部检查**

Run:

```powershell
rg -n "keywordEvaluations|provider_keyword_evaluations|provider_target_only|confidence.*null|neutral" docs\change-notes\molizhishu-keyword-evaluations.md docs\geo-monitor
rg -n "keywordEvaluations" docs\API接口文档.md docs\原型功能_API映射整合精简版.md
git diff --check
```

Expected: 新 change-note 和四份专项文档覆盖契约；两份总文档没有工作树修改；`git diff --check` 无错误。

---

### Task 8: 最终回归、索引同步与范围审计

**Files:**

- Verify: 本计划所有修改文件
- Verify: `.codegraph/`（仅在执行时存在时同步，当前工作树不存在该目录）

**Interfaces:**

- Produces: 可复核的测试、migration、文档和工作树证据。
- Does not produce: Git commit、push、PR、真实 Provider 请求或付费 LLM smoke。

- [ ] **Step 1: 运行专项回归**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\adapters\test_molizhishu.py backend\tests\geo_monitoring\test_molizhishu_collection.py backend\tests\geo_monitoring\test_molizhishu_callback.py backend\tests\geo_monitoring\test_molizhishu_provider_batch.py backend\tests\geo_monitoring\test_brand_sentiment_analysis.py backend\tests\geo_monitoring\test_analysis_write_guard.py backend\tests\geo_monitoring\agents\test_graph.py backend\tests\geo_monitoring\test_observation_models.py backend\tests\geo_monitoring\test_molizhishu_keyword_evaluations_migration.py backend\tests\geo_monitoring\test_observation_scope.py backend\tests\geo_monitoring\test_molizhishu_analysis_regression.py backend\tests\geo_generate\test_optimization_reason_evidence.py --basetemp .pytest-tmp\molizhishu-keyword-evaluations
```

Expected: 全部 PASS，无真实外部请求或付费 LLM 调用。

- [ ] **Step 2: 运行监测域回归**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring --basetemp .pytest-tmp\geo-monitoring-keyword-evaluations
```

Expected: 全部 PASS。若沙箱只因临时目录原子替换或删除失败，按工具规则对同一 pytest 命令申请权限后重试，不更换系统 Python。

- [ ] **Step 3: 验证 migration**

Run:

```powershell
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini heads
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini upgrade geo_monitoring_0058:head --sql
```

Expected: 唯一 head 为 0059；新增 migration 的离线 SQL 可生成。完整 `upgrade head --sql` 仍受历史 0058 的既定限制，不作为本功能失败。

- [ ] **Step 4: 如果存在 CodeGraph 则同步源码索引**

Run:

```powershell
if (Test-Path -LiteralPath '.codegraph') {
    codegraph status
    codegraph sync
    codegraph status
} else {
    Write-Output 'CodeGraph index absent; skip sync by repository rule.'
}
```

Expected: 当前工作树输出 skip；若索引后来存在，sync 成功且最终 status 不再报告本次源码改动待同步。索引失败只单独报告，不推翻已通过测试。

- [ ] **Step 5: 做最终 diff、敏感信息和范围检查**

Run:

```powershell
git status --short
git diff --check
git diff --stat
git diff -- backend\app\geo_monitoring backend\tests\geo_monitoring backend\app\geo_generate backend\tests\geo_generate backend\alembic scripts\init_geo_monitoring.sql docs\change-notes docs\geo-monitor docs\superpowers
rg -n --pcre2 "(?<![A-Za-z0-9])sk-[A-Za-z0-9]{16,}|(api[_-]?key|password)\s*[:=]\s*['\"][^'\"]+" backend docs scripts
```

Expected: 只出现本计划列出的文件；无空白错误、乱码、真实凭证、无关前端改动或历史数据回填逻辑。记录实际测试结果和任何既有失败，不把未执行命令报告为通过。
