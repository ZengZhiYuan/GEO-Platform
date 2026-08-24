# 作品新增/批量上传 LLM 域名分类 实现计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 新增/批量上传作品时，对未命中官方域名/缓存/规则的 URL 域名请求内调用 LLM 批量分类，分类结果写入 `geo_domain_source_type` 缓存表并回写 `TrackedWork.source_type`。

**Architecture:** 在 `domain_source_types.py` 新增公共分类函数 `classify_domains_for_work_creation`，复用采集分析阶段的 LLM 批处理/reconcile/降级逻辑（`_classify_unknown_domains_with_llm` 参数化 run_id 上下文）；`create_works` 在创建事务提交后调用该函数，LLM 成功结果只写缓存表（`classification_source='llm'`），再更新已建作品。响应契约不变（items 的 source_type 为同步分类后的最终值）。

**Tech Stack:** Python 3 / FastAPI（同步端点）/ SQLAlchemy 2.0 / pydantic-settings / AgentLLMClient（async，经 `asyncio.run` 调用）。

## Global Constraints

- 规格：[docs/superpowers/specs/2026-08-19-work-llm-domain-classify-design.md](../specs/2026-08-19-work-llm-domain-classify-design.md)（实现以本计划为准，歧义时回查规格）。
- 外部 LLM 调用不得位于数据库长事务内：作品创建 commit 之后才能调用 LLM；分类结果用后续事务写回。
- 只写 LLM 分类结果到 `geo_domain_source_type`（`classification_source='llm'`）；官方域名/规则命中不写缓存。
- "未命中"精确语义：官方域名、缓存（含缓存中 `other` 条目）、规则都未命中才调 LLM。
- 测试默认使用 Fake LLM（复用 test_graph.py 的 FakeLLMClient 模式），禁止真实网络调用；`backend/tests/conftest.py` 环境默认把新开关设为 `false` 保护既有测试。
- `resolve_source_types_for_domains` 对外只读契约不变（投影读取链路依赖）。
- 新增配置项需同步 `.env.example`、`backend/tests/test_config.py`、README（若有配置清单）。
- 监测侧行为变化必须新增 `docs/change-notes/` 变更说明。
- 所有后端命令使用 `backend/.venv` 显式可执行文件；UTF-8。
- 提交动作遵循项目规则（AGENTS.md：未经明确要求不提交）；执行阶段按用户指示决定是否逐任务 commit。

---

### Task 1: 配置开关与环境默认

**Files:**
- Modify: `backend/app/core/config.py`（约 295 行 `WORK_TRACKING_LINK_CHECK_ENABLED` 附近）
- Modify: `backend/tests/test_config.py`（第 59 行附近字段清单、默认值测试）
- Modify: `backend/tests/conftest.py`（第 52 行附近环境默认字典）
- Modify: `.env.example`（第 69 行附近）

**Interfaces:**
- Produces: `Settings.WORK_TRACKING_LLM_SOURCE_CLASSIFY_ENABLED: bool`（默认 `True`）——后续 Task 4 读取。

- [ ] **Step 1: 写失败测试（config 默认值）**

在 `backend/tests/test_config.py` 找到设置默认值断言段（参考约 380-400 行 `WORK_CITATION_PROJECTION_ENABLED is False` 的写法），新增：

```python
def test_work_tracking_llm_source_classify_enabled_defaults_true() -> None:
    settings = Settings(_env_file=None)
    assert settings.WORK_TRACKING_LLM_SOURCE_CLASSIFY_ENABLED is True
```

同时在字段清单（第 59 行 `"WORK_TRACKING_LINK_CHECK_ENABLED"` 附近）加入 `"WORK_TRACKING_LLM_SOURCE_CLASSIFY_ENABLED"`（该清单测试若为"必填字段全列出"式，则必须在列；先运行确认测试失败内容）。

- [ ] **Step 2: 运行确认失败**

```bash
backend/.venv/Scripts/python.exe -m pytest backend/tests/test_config.py -k "work_tracking_llm_source_classify" -v
```

Expected: FAIL（`Settings` 无此属性 / 字段清单缺失）。

- [ ] **Step 3: 实现**

`backend/app/core/config.py`，`WORK_TRACKING_LINK_CHECK_ENABLED` 定义后新增：

```python
    # 作品引用追踪：新增/导入作品时对未命中官方域名/缓存/规则的域名
    # 请求内调用 LLM 域名分类并写回 geo_domain_source_type 缓存表
    WORK_TRACKING_LLM_SOURCE_CLASSIFY_ENABLED: bool = True
```

- [ ] **Step 4: 环境默认与 .env.example**

`backend/tests/conftest.py` 环境字典（第 52 行 `"WORK_CITATION_TRACKING_ENABLED": "true"` 附近）新增：

```python
    "WORK_TRACKING_LLM_SOURCE_CLASSIFY_ENABLED": "false",
```

`.env.example`（`WORK_TRACKING_LINK_CHECK_ENABLED` 附近）新增：

```
WORK_TRACKING_LLM_SOURCE_CLASSIFY_ENABLED=true
```

- [ ] **Step 5: 运行验证**

```bash
backend/.venv/Scripts/python.exe -m pytest backend/tests/test_config.py -v
```

Expected: PASS（含 Step 1 新测试与既有字段清单测试）。

- [ ] **Step 6: Commit（按用户指示）**

```bash
git add backend/app/core/config.py backend/tests/test_config.py backend/tests/conftest.py .env.example
git commit -m "feat(geo-monitoring): 作品新增/导入 LLM 域名分类开关（默认开启）"
```

---

### Task 2: LLMFailureSource 新来源 + 公共分类函数（domain_source_types.py）

**Files:**
- Modify: `backend/app/core/llm_failure_log.py`（第 29-41 行枚举）
- Modify: `backend/app/geo_monitoring/services/domain_source_types.py`
- Create: `backend/tests/geo_monitoring/test_work_domain_llm_classify.py`

**Interfaces:**
- Consumes: 既有 `_classify_unknown_domains_with_llm`、`_reconcile_llm_items`、`_upsert_cache`、`_DomainSample`、`normalize_domain`、`CLASSIFIER_VERSION`、`_load_official_domains_by_project`（同文件内部，无需新导入）。
- Produces:
  - `LLMFailureSource.GEO_MONITORING_WORK_SOURCE_CLASSIFY = "geo_monitoring.work_source_classify"`（枚举成员）
  - `WorkDomainClassificationResult`（frozen dataclass）：
    - `by_domain: dict[str, tuple[str, str | None]]` —— domain → (source_type, classifier_version)；LLM 结果为 `(type, CLASSIFIER_VERSION)`，官方/规则为 `(type, None)`，缓存命中为 `(cached_type, cached_version)`，LLM 失败为 `("other", None)`
    - `llm_classified_count: int`、`llm_call_count: int`、`model_name: str | None`
    - `degraded_count: int`、`degraded_domains: tuple[str, ...]`、`llm_batch_diagnostics: tuple[dict[str, Any], ...]`
  - `classify_domains_for_work_creation(db: Session, project_id: int, domains_with_titles: dict[str, list[str]], *, llm_client: _LLMClientProtocol, max_batch_domains: int = _DEFAULT_MAX_BATCH_DOMAINS, max_batch_chars: int = _DEFAULT_MAX_BATCH_CHARS) -> WorkDomainClassificationResult` —— 内部 commit 缓存写入；LLM 调用在自身事务之外（由调用方保证在创建 commit 后调用）。

- [ ] **Step 1: 写失败测试（新测试文件）**

创建 `backend/tests/geo_monitoring/test_work_domain_llm_classify.py`：

```python
from __future__ import annotations

import json
from collections import Counter
from datetime import datetime, timezone

import pytest
from sqlalchemy import select

from app.core.llm_failure_log import LLMCallContext, LLMFailureSource
from app.geo_monitoring.agents.llm import AgentLLMFailure, AgentLLMRequest, AgentLLMResult
from app.geo_monitoring.agents.schemas import (
    DomainSourceTypeLLMItem,
    DomainSourceTypeLLMOutput,
)
from app.geo_monitoring.models import DomainSourceType, MonitorProject
from app.geo_monitoring.services.domain_source_types import (
    CLASSIFIER_VERSION,
    classify_domains_for_work_creation,
)


class FakeLLMClient:
    def __init__(self) -> None:
        self.calls: list[AgentLLMRequest] = []

    async def generate_structured(
        self, request: AgentLLMRequest
    ) -> AgentLLMResult | AgentLLMFailure:
        self.calls.append(request)
        items = [
            DomainSourceTypeLLMItem(
                domain=item["domain"], source_type="news_media"
            )
            for item in json.loads(request.variables["items_json"])
        ]
        return AgentLLMResult(
            parsed=DomainSourceTypeLLMOutput(items=items),
            prompt_version="1.2.0",
            input_metadata={},
            model="fake-model",
            prompt_tokens=None,
            completion_tokens=None,
            raw_text="",
        )


def test_work_domain_classify_calls_llm_once_for_multiple_unknown_domains(
    session_factory, project_id
) -> None:
    fake = FakeLLMClient()
    with session_factory() as db:
        result = classify_domains_for_work_creation(
            db,
            project_id,
            {
                "unknown-a.example.com": ["文章甲"],
                "unknown-b.example.com": ["文章乙"],
            },
            llm_client=fake,
        )
    assert len(fake.calls) == 1
    payload_domains = {
        item["domain"]
        for item in json.loads(fake.calls[0].variables["items_json"])
    }
    assert payload_domains == {"unknown-a.example.com", "unknown-b.example.com"}
    assert result.by_domain["unknown-a.example.com"] == ("news_media", CLASSIFIER_VERSION)
    assert result.llm_classified_count == 2
    assert result.model_name == "fake-model"


def test_work_domain_classify_writes_cache_with_llm_source(
    session_factory, project_id
) -> None:
    fake = FakeLLMClient()
    with session_factory() as db:
        classify_domains_for_work_creation(
            db, project_id, {"cached-new.example.com": ["文章"]}, llm_client=fake
        )
        row = db.execute(
            select(DomainSourceType).where(
                DomainSourceType.domain == "cached-new.example.com"
            )
        ).scalar_one()
    assert row.source_type == "news_media"
    assert row.classification_source == "llm"
    assert row.classifier_version == CLASSIFIER_VERSION
    assert row.model_name == "fake-model"
```

（继续补充以下测试，见 Step 2 的完整清单；Step 1 先写上面两个即可开始红绿循环，其余在 Step 4-5 补齐。）

- [ ] **Step 2: 运行确认失败**

```bash
backend/.venv/Scripts/python.exe -m pytest backend/tests/geo_monitoring/test_work_domain_llm_classify.py -v
```

Expected: FAIL（`classify_domains_for_work_creation` 不存在 / 枚举成员不存在）。

- [ ] **Step 3: 最小实现**

`backend/app/core/llm_failure_log.py` 枚举新增：

```python
    GEO_MONITORING_WORK_SOURCE_CLASSIFY = "geo_monitoring.work_source_classify"
```

`backend/app/geo_monitoring/services/domain_source_types.py`：

1. 导入区新增（LLMCallContext / LLMFailureSource 来自 `app.core.llm_failure_log`，与 analysis.py 第 30-34 行同款）：

```python
from app.core.llm_failure_log import LLMCallContext, LLMFailureSource
```

1. 提炼共享判定私有函数（`resolve_source_types_for_domains` 改为委托，行为不变）：

```python
def _resolve_source_types_with_unknown(
    db: Session, project_id: int, domains: set[str]
) -> tuple[dict[str, tuple[str, str | None]], set[str]]:
    """返回 (全量解析 domain→(source_type, classifier_version), 未命中官方/缓存/规则的域名集合)。"""
    if not domains:
        return {}, set()
    official = _load_official_domains_by_project(db, project_id)
    cache_rows = db.execute(
        select(DomainSourceType).where(
            DomainSourceType.domain.in_(domains),
            DomainSourceType.is_deleted.is_(False),
        )
    ).scalars()
    cache_by_domain = {
        row.domain: (row.source_type, row.classifier_version) for row in cache_rows
    }
    result: dict[str, tuple[str, str | None]] = {}
    unknown: set[str] = set()
    for domain in domains:
        if _matches_known_domain(domain, official):
            result[domain] = ("enterprise_official", None)
            continue
        if domain in cache_by_domain:
            result[domain] = cache_by_domain[domain]
            continue
        rule_type = classify_domain_by_rule(domain, official)
        if rule_type:
            result[domain] = (rule_type, None)
            continue
        unknown.add(domain)
        result[domain] = ("other", None)
    return result, unknown


def resolve_source_types_for_domains(
    db: Session,
    project_id: int,
    domains: set[str],
) -> dict[str, tuple[str, str | None]]:
    resolved, _ = _resolve_source_types_with_unknown(db, project_id, domains)
    return resolved
```

2. `_classify_unknown_domains_with_llm` 增加可选参数（默认 None 时行为与采集阶段完全一致）：

```python
    max_batch_domains: int,
    max_batch_chars: int,
    request_id_prefix: str | None = None,
    failure_context: LLMCallContext | None = None,
```

循环内 request 构造改为（`request_id_prefix` 提供时请求 run_id 置 None，作品场景无 run）：

```python
        request = AgentLLMRequest(
            template_key="classify_domain_source_types",
            variables={...},
            output_schema=DomainSourceTypeLLMOutput,
            agent_code=SOURCE_DOMAIN_CLASSIFIER_AGENT_CODE,
            request_id=(
                f"{request_id_prefix if request_id_prefix is not None else f'run-{run_id}'}"
                f"-source-domain-classifier-{batch_index}"
            ),
            failure_context=failure_context or build_run_analysis_failure_context(
                operation=SOURCE_DOMAIN_CLASSIFIER_AGENT_CODE,
                run_id=run_id,
                project_id=project_id,
                tenant_id=tenant_id,
            ),
            run_id=None if request_id_prefix is not None else run_id,
            platform_code=None,
            extra_body={"enable_thinking": False},
            enable_json_mode=True,
        )
```

3. 新增结果结构与公共函数（放在 `resolve_source_types_for_domains` 之后、`_split_batches` 之前）：

```python
@dataclass(frozen=True)
class WorkDomainClassificationResult:
    by_domain: dict[str, tuple[str, str | None]]
    llm_classified_count: int
    llm_call_count: int
    model_name: str | None
    degraded_count: int
    degraded_domains: tuple[str, ...]
    llm_batch_diagnostics: tuple[dict[str, Any], ...]


def classify_domains_for_work_creation(
    db: Session,
    project_id: int,
    domains_with_titles: dict[str, list[str]],
    *,
    llm_client: _LLMClientProtocol,
    max_batch_domains: int = _DEFAULT_MAX_BATCH_DOMAINS,
    max_batch_chars: int = _DEFAULT_MAX_BATCH_CHARS,
) -> WorkDomainClassificationResult:
    """作品新增/导入场景的域名分类：官方→缓存→规则→LLM→other。

    仅 LLM 分类成功的域名写入 geo_domain_source_type（classification_source='llm'），
    并 commit；调用方保证在创建事务提交后调用本函数（LLM 不进长事务）。
    """
    resolved, unknown = _resolve_source_types_with_unknown(db, project_id, set(domains_with_titles))
    cache_rows: dict[str, tuple[str, str, str | None]] = {}
    llm_classified: dict[str, str] = {}
    failed_domains: set[str] = set()
    llm_calls = 0
    model_name: str | None = None
    batch_diagnostics: list[dict[str, Any]] = []
    if unknown:
        samples = [
            _DomainSample(
                domain=domain,
                platform_codes=set(),
                site_names=Counter(),
                sample_titles=list(domains_with_titles[domain][:_MAX_TITLES_PER_DOMAIN]),
            )
            for domain in sorted(unknown)
        ]
        context = LLMCallContext.new(
            source=LLMFailureSource.GEO_MONITORING_WORK_SOURCE_CLASSIFY,
            operation=SOURCE_DOMAIN_CLASSIFIER_AGENT_CODE,
            biz_type="tracked_work",
            biz_id=str(project_id),
            project_id=project_id,
        )
        llm_classified, failed_domains, llm_calls, model_name, batch_diagnostics = asyncio.run(
            _classify_unknown_domains_with_llm(
                llm_client,
                samples,
                run_id=0,  # 占位；request_id_prefix 提供时请求 run_id 为 None
                project_id=project_id,
                max_batch_domains=max_batch_domains,
                max_batch_chars=max_batch_chars,
                request_id_prefix=f"project-{project_id}-work-create",
                failure_context=context,
            )
        )
    by_domain: dict[str, tuple[str, str | None]] = dict(resolved)
    for domain, source_type in llm_classified.items():
        by_domain[domain] = (source_type, CLASSIFIER_VERSION)
        cache_rows[domain] = (source_type, "llm", model_name)
    for domain in failed_domains:
        by_domain[domain] = ("other", None)
    if failed_domains:
        # 结构化降级审计（无 run 上下文，不写 AgentExecution）
        logger.warning(
            "work_domain_llm_classifier degraded=%d domains=%s llm_calls=%d classified=%d",
            len(failed_domains),
            ",".join(sorted(failed_domains)),
            llm_calls,
            len(llm_classified),
        )
    if cache_rows:
        _upsert_cache(db, cache_rows, now=now_store())
        db.commit()
    return WorkDomainClassificationResult(
        by_domain=by_domain,
        llm_classified_count=len(llm_classified),
        llm_call_count=llm_calls,
        model_name=model_name,
        degraded_count=len(failed_domains),
        degraded_domains=tuple(sorted(failed_domains)),
        llm_batch_diagnostics=tuple(batch_diagnostics),
    )
```

注意：`_classify_unknown_domains_with_llm` 的 `run_id` 形参仍必填（采集路径使用），作品路径传入 `0` 仅作占位 —— 请求构造中 `run_id=None if request_id_prefix is not None else run_id` 已保证作品请求不带假 run。在 `_classify_unknown_domains_with_llm` 入口处加防御性断言：`request_id_prefix` 与 `failure_context` 必须同时提供或同时为 None（`assert (request_id_prefix is None) == (failure_context is None)`）。

- [ ] **Step 4: 运行通过 + 补齐失败/命中/降级用例**

```bash
backend/.venv/Scripts/python.exe -m pytest backend/tests/geo_monitoring/test_work_domain_llm_classify.py -v
```

Expected: Step 1 两个测试 PASS。

补齐测试（追加到同一文件，红绿循环后全部 PASS）：

```python
def test_work_domain_classify_llm_failure_degrades_to_other(session_factory, project_id) -> None:
    class FailingLLMClient:
        async def generate_structured(self, request: AgentLLMRequest) -> AgentLLMResult | AgentLLMFailure:
            return AgentLLMFailure(
                error_code="provider_error", error_message="llm down",
                prompt_version="1.2.0", input_metadata={}, raw_text=None,
                repair_attempted=False,
            )

    with session_factory() as db:
        result = classify_domains_for_work_creation(
            db, project_id, {"down.example.com": ["文章"]}, llm_client=FailingLLMClient()
        )
        row = db.execute(
            select(DomainSourceType).where(DomainSourceType.domain == "down.example.com")
        ).scalar_one_or_none()
    assert result.by_domain["down.example.com"] == ("other", None)
    assert result.degraded_count == 1
    assert result.degraded_domains == ("down.example.com",)
    assert row is None  # 失败域名不写缓存


def test_work_domain_classify_skips_llm_when_all_domains_resolved(
    session_factory, project_id
) -> None:
    from app.geo_monitoring.services.domain_source_types import CLASSIFIER_VERSION as CV

    with session_factory() as db:
        db.add(DomainSourceType(
            domain="cached.example.com", source_type="other",
            classification_source="llm", classifier_version=CV,
            model_name="m", classified_at=datetime.now(timezone.utc),
        ))
        db.commit()

    fake = FakeLLMClient()
    with session_factory() as db:
        result = classify_domains_for_work_creation(
            db,
            project_id,
            {
                "cached.example.com": ["缓存 other 命中"],
                "bilibili.com": ["规则命中"],
            },
            llm_client=fake,
        )
    assert fake.calls == []           # 缓存 other 命中 + 规则命中都不触发 LLM
    assert result.by_domain["cached.example.com"] == ("other", CV)
    assert result.by_domain["bilibili.com"] == ("content_social", None)
    assert result.llm_classified_count == 0


def test_work_domain_classify_reconciles_parent_domain(session_factory, project_id) -> None:
    class ParentLLMClient:
        async def generate_structured(self, request: AgentLLMRequest) -> AgentLLMResult | AgentLLMFailure:
            return AgentLLMResult(
                parsed=DomainSourceTypeLLMOutput(items=[
                    DomainSourceTypeLLMItem(domain="toutiao.com", source_type="content_social"),
                ]),
                prompt_version="1.2.0", input_metadata={}, model="fake-model",
                prompt_tokens=None, completion_tokens=None, raw_text="",
            )

    with session_factory() as db:
        result = classify_domains_for_work_creation(
            db, project_id, {"m.toutiao.com": ["文章"]}, llm_client=ParentLLMClient()
        )
    assert result.by_domain["m.toutiao.com"] == ("content_social", CLASSIFIER_VERSION)
    assert result.degraded_count == 0
```

- [ ] **Step 5: 回归既有分类测试**

```bash
backend/.venv/Scripts/python.exe -m pytest backend/tests/geo_monitoring/test_domain_source_type_classifier.py backend/tests/geo_monitoring/agents/test_graph.py -q
```

Expected: PASS（`resolve_source_types_for_domains` 委托重构与 `_classify_unknown_domains_with_llm` 参数化后采集路径行为不变）。

- [ ] **Step 6: Commit（按用户指示）**

```bash
git add backend/app/core/llm_failure_log.py backend/app/geo_monitoring/services/domain_source_types.py backend/tests/geo_monitoring/test_work_domain_llm_classify.py
git commit -m "feat(geo-monitoring): 作品新增/导入 LLM 域名分类公共函数与缓存写入"
```

---

### Task 3: create_works 请求内集成与回写

**Files:**
- Modify: `backend/app/geo_monitoring/services/work_citation_tracking.py`（第 44-46 行导入、`create_works` 签名 185-191、提交后 348 行之后）
- Modify: `backend/tests/geo_monitoring/test_work_domain_llm_classify.py`（追加集成用例）

**Interfaces:**
- Consumes: `classify_domains_for_work_creation` / `WorkDomainClassificationResult`（Task 2）、`Settings.WORK_TRACKING_LLM_SOURCE_CLASSIFY_ENABLED`（Task 1）、`create_agent_llm_client` / `build_agent_llm_config` / `build_llm_failure_sink`（[analysis.py:37-42](backend/app/geo_monitoring/services/analysis.py#L37-L42) 同款导入）。
- Produces: `create_works(db, project_id, items, *, llm_client: AgentLLMClient | None = None)` —— 新增可选参数；`create_works_batch` / `create_import_works` 签名不变。

- [ ] **Step 1: 写失败测试（服务层注入 fake LLM）**

追加到 `backend/tests/geo_monitoring/test_work_domain_llm_classify.py`：

```python
from app.geo_monitoring.models import TrackedWork
from app.geo_monitoring.services import work_citation_tracking
from app.geo_monitoring.work_citation_schemas import TrackedWorkCreateInput


def test_create_works_classifies_unknown_domain_via_llm_and_writes_cache(
    session_factory, project_id, monkeypatch
) -> None:
    from app.core.config import get_settings

    monkeypatch.setenv("WORK_TRACKING_LLM_SOURCE_CLASSIFY_ENABLED", "true")
    get_settings.cache_clear()
    with session_factory() as db:
        result = work_citation_tracking.create_works(
            db,
            project_id,
            [TrackedWorkCreateInput(title="文章甲", url="https://llm-new.example.com/a")],
            llm_client=FakeLLMClient(),
        )
        item = result["items"][0]
        assert item["source_type"] == "news_media"
        work = db.execute(
            select(TrackedWork).where(TrackedWork.project_id == project_id)
        ).scalar_one()
        assert work.source_type == "news_media"
        assert work.source_classifier_version == CLASSIFIER_VERSION
        cache_row = db.execute(
            select(DomainSourceType).where(DomainSourceType.domain == "llm-new.example.com")
        ).scalar_one()
        assert cache_row.classification_source == "llm"


def test_create_works_skips_llm_when_switch_disabled(session_factory, project_id) -> None:
    fake = FakeLLMClient()
    with session_factory() as db:
        result = work_citation_tracking.create_works(
            db,
            project_id,
            [TrackedWorkCreateInput(title="文章乙", url="https://switch-off.example.com/a")],
            llm_client=fake,
        )
        assert result["items"][0]["source_type"] == "other"
        assert fake.calls == []  # 开关关闭（conftest 默认 false）不调 LLM
```

- [ ] **Step 2: 运行确认失败**

```bash
backend/.venv/Scripts/python.exe -m pytest backend/tests/geo_monitoring/test_work_domain_llm_classify.py -k "create_works" -v
```

Expected: FAIL（create_works 不接受 `llm_client` 关键字 / 未分类）。

- [ ] **Step 3: 实现**

`work_citation_tracking.py`：

1. 导入区（第 44-46 行）追加：

```python
from app.geo_monitoring.services.domain_source_types import (
    classify_domains_for_work_creation,
    resolve_source_types_for_domains,
)
```

并在文件顶部新增两组导入（跟随 analysis.py 第 30-42 行用法）：

```python
from app.core.llm_failure_log import build_llm_failure_sink
from app.geo_monitoring.agents.llm import (
    AgentLLMClient,
    build_agent_llm_config,
    create_agent_llm_client,
)
```

2. `create_works` 签名（第 185-191 行）改为：

```python
def create_works(
    db: Session,
    project_id: int,
    items: list[TrackedWorkCreateInput],
    *,
    llm_client: AgentLLMClient | None = None,
) -> dict:
```

3. 在 `db.commit()`（第 348 行）之后、`link_check_queued` 逻辑（第 360 行）之前插入：

```python
    if runtime_settings.WORK_TRACKING_LLM_SOURCE_CLASSIFY_ENABLED:
        unknown_domains = {
            entry[3]
            for entry in prepared
            if source_types_by_domain[entry[3]][0] == "other"
        }
        if unknown_domains:
            client = llm_client or create_agent_llm_client(
                build_agent_llm_config(runtime_settings),
                failure_sink=build_llm_failure_sink(runtime_settings),
            )
            titles_by_domain: dict[str, list[str]] = {}
            for title, _url, _key, domain in prepared:
                if domain in unknown_domains:
                    titles_by_domain.setdefault(domain, []).append(title)
            classify_result = classify_domains_for_work_creation(
                db,
                project_id,
                titles_by_domain,
                llm_client=client,
            )
            for work in created:
                final = classify_result.by_domain.get(work.normalized_domain)
                if final is not None and final[0] != work.source_type:
                    work.source_type = final[0]
                    work.source_classifier_version = final[1]
            db.commit()
```

- [ ] **Step 4: 运行通过 + 失败降级集成用例**

```bash
backend/.venv/Scripts/python.exe -m pytest backend/tests/geo_monitoring/test_work_domain_llm_classify.py -k "create_works" -v
```

Expected: PASS。

补齐降级与导入链路用例（红绿循环后全部 PASS）：

```python
def test_create_works_llm_failure_keeps_other_and_creates_work(
    session_factory, project_id, monkeypatch
) -> None:
    from app.core.config import get_settings

    monkeypatch.setenv("WORK_TRACKING_LLM_SOURCE_CLASSIFY_ENABLED", "true")
    get_settings.cache_clear()

    class FailingLLMClient:
        async def generate_structured(self, request: AgentLLMRequest) -> AgentLLMResult | AgentLLMFailure:
            return AgentLLMFailure(
                error_code="timeout", error_message="timeout",
                prompt_version="1.2.0", input_metadata={}, raw_text=None,
                repair_attempted=False,
            )

    with session_factory() as db:
        result = work_citation_tracking.create_works(
            db,
            project_id,
            [TrackedWorkCreateInput(title="文章丙", url="https://llm-down.example.com/a")],
            llm_client=FailingLLMClient(),
        )
        assert result["items"][0]["source_type"] == "other"
        assert result["created_count"] == 1  # 作品照常创建
```

导入链路（API 级，monkeypatch 工厂返回 fake）追加到 `backend/tests/geo_monitoring/test_work_citation_tracking_api.py`：

```python
def test_import_classifies_unknown_domain_via_llm(client, project_id, monkeypatch) -> None:
    from app.core.config import get_settings
    from app.geo_monitoring.services import work_citation_tracking

    monkeypatch.setenv("WORK_TRACKING_LLM_SOURCE_CLASSIFY_ENABLED", "true")
    get_settings.cache_clear()

    class FakeLLM:
        async def generate_structured(self, request):
            from app.geo_monitoring.agents.schemas import (
                DomainSourceTypeLLMItem,
                DomainSourceTypeLLMOutput,
            )
            items = [
                DomainSourceTypeLLMItem(domain=item["domain"], source_type="content_social")
                for item in request.variables["items_json"]
            ]
            from app.geo_monitoring.agents.llm import AgentLLMResult
            return AgentLLMResult(
                parsed=DomainSourceTypeLLMOutput(items=items), prompt_version="1.2.0",
                input_metadata={}, model="fake-model", prompt_tokens=None,
                completion_tokens=None, raw_text="",
            )

    monkeypatch.setattr(
        work_citation_tracking, "create_agent_llm_client", lambda *a, **k: FakeLLM()
    )
    response = _upload_import_xlsx(
        client, project_id, [("https://llm-import.example.com/p", "导入作品")]
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["data"]["items"][0]["source_type"] == "content_social"
```

- [ ] **Step 5: 全量回归（作品引用追踪模块）**

```bash
backend/.venv/Scripts/python.exe -m pytest backend/tests/geo_monitoring/test_work_citation_tracking_api.py backend/tests/geo_monitoring/test_work_domain_llm_classify.py backend/tests/geo_monitoring/test_domain_source_type_classifier.py -q
```

Expected: 全部 PASS（conftest 默认开关关闭保证既有用例行为不变）。

- [ ] **Step 6: Commit（按用户指示）**

```bash
git add backend/app/geo_monitoring/services/work_citation_tracking.py backend/tests/geo_monitoring/test_work_domain_llm_classify.py backend/tests/geo_monitoring/test_work_citation_tracking_api.py
git commit -m "feat(geo-monitoring): 新增/导入作品请求内 LLM 域名分类并回写"
```

---

### Task 4: 变更记录与文档、收尾验证

**Files:**
- Create: `docs/change-notes/work-citation-llm-domain-classify-on-create.md`
- Modify: 无（若 README 存在配置清单则追加 `WORK_TRACKING_LLM_SOURCE_CLASSIFY_ENABLED`）
- 收尾：`git status` / `git diff --check`、CodeGraph 同步

- [ ] **Step 1: 写变更记录**

创建 `docs/change-notes/work-citation-llm-domain-classify-on-create.md`：

```markdown
# 作品引用追踪新增/导入 LLM 域名分类

## 变更摘要

批量新增（`POST .../citation-tracking/works/batch`）与文件导入（`POST .../citation-tracking/works/import`）
创建追踪作品时，未命中「项目/品牌官方域名 → geo_domain_source_type 缓存表 → 确定性规则」的域名，
在请求内批量调用 LLM 域名分类器（复用采集分析阶段 prompt 与 reconcile/降级逻辑），
LLM 分类结果写入 `geo_domain_source_type`（classification_source='llm'）并回写
`TrackedWork.source_type` / `source_classifier_version`；LLM 失败降级 `other`，作品照常创建。
本变更取代 `work-citation-source-type-on-create.md` 中「创建路径只读缓存表，不写回」的表述。

## 接口影响

- 无新增/修改接口、请求字段或响应字段；创建响应 `source_type` / `source_type_label`
  为同步分类后的最终值。
- 新增配置项 `WORK_TRACKING_LLM_SOURCE_CLASSIFY_ENABLED`（默认 true；关闭时行为与
  变更前一致，未命中域名落 other）。

## 数据与流程

- 无表结构变化，无 migration。
- LLM 分类成功的域名写入 `geo_domain_source_type`（'llm' + classifier_version + model_name）；
  官方域名/规则/缓存命中与 LLM 失败域名不写入。
- 缓存中已存在（含 other）与规则/官方命中的域名不触发 LLM，避免重复付费分类。
- LLM 调用在创建事务提交后进行，不进入长事务；不写 AgentExecution（无 run 上下文），
  降级以结构化日志审计。

## 自动化测试

- `test_work_domain_llm_classify.py`：公共分类函数（单次批量调用、缓存写入 llm 来源、
  失败降级不写缓存、缓存 other/规则命中不触发 LLM、父域名 reconcile）与
  create_works 集成（开关开启分类回写、开关关闭不调 LLM、失败降级作品照常创建）。
- `test_work_citation_tracking_api.py`：导入链路经 LLM 分类。
- 回归：`test_domain_source_type_classifier.py`、`test_graph.py`、`test_config.py`。

## 文档影响

- `.env.example` 与 `backend/tests/conftest.py`（测试默认关闭）已同步。
- `docs/geo-monitor/作品引用追踪前端对接接口文档.md` 无契约变化，集成阶段统一核对。
```

- [ ] **Step 2: README 配置清单核对**

```bash
grep -n "WORK_CITATION_TRACKING_ENABLED" README.md docs/ -r
```

若 README 存在作品引用追踪配置清单，在 `WORK_TRACKING_LINK_CHECK_ENABLED` 附近补一行
`WORK_TRACKING_LLM_SOURCE_CLASSIFY_ENABLED` 说明（默认 true）。若没有清单则跳过本步。

- [ ] **Step 3: 收尾验证**

```bash
git status --short
git diff --check
backend/.venv/Scripts/python.exe -m pytest backend/tests/test_config.py backend/tests/geo_monitoring/test_work_domain_llm_classify.py backend/tests/geo_monitoring/test_work_citation_tracking_api.py -q
```

Expected: 工作树仅含本特性文件；diff 无空白错误；测试全绿。

- [ ] **Step 4: CodeGraph 同步（源码改动后）**

```bash
codegraph status && codegraph sync && codegraph status
```

若索引失败单独报告，不推翻已通过测试。

- [ ] **Step 5: Commit（按用户指示）**

```bash
git add docs/change-notes/work-citation-llm-domain-classify-on-create.md README.md
git commit -m "docs(geo-monitoring): 作品新增/导入 LLM 域名分类变更记录"
```

---

## 验收对照（规格 → 任务）

| 规格验收标准 | 任务覆盖 |
| --- | --- |
| 未命中域名经 LLM 分类，响应 source_type 为最终值 | Task 3（create_works 集成 + API 导入用例） |
| 批量场景一次 LLM 调用（分批阈值内） | Task 2（`test_work_domain_classify_calls_llm_once_for_multiple_unknown_domains`） |
| LLM 结果写入 geo_domain_source_type（'llm'） | Task 2（`test_work_domain_classify_writes_cache_with_llm_source`） |
| LLM 失败降级 other，作品照常创建 | Task 2 / Task 3（失败降级用例） |
| 缓存命中 other 不触发 LLM | Task 2（`test_work_domain_classify_skips_llm_when_all_domains_resolved`） |
| 开关关闭行为与现状一致 | Task 1（conftest 默认 false）+ Task 3（`test_create_works_skips_llm_when_switch_disabled`） |
| 采集分析阶段分类不受影响 | Task 2 Step 5 回归（test_graph.py / test_domain_source_type_classifier.py） |
