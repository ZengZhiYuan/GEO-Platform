"""分析阶段并发写保护（advisory lock + execution token fencing + 死锁重试）SQLite 契约。

生产死锁根因（psycopg2 DeadlockDetected, e3q8）：同一 Run 至少两个分析事务并发
执行（stale 自动重入队后旧 worker 仍在跑；补录 force 重算），写阶段（缓存 upsert、
引用回写、AgentExecution / run 状态）之间没有数据库级互斥，
多语句加锁顺序随执行交错变化形成循环等待。单条 CASE UPDATE 只能保证单语句
加锁顺序，不能消除跨语句/跨表死锁。

修复契约（本文件为 SQLite 侧行为契约，PostgreSQL 侧见
``test_analysis_write_guard_postgres.py``）：

1. ``persist_analysis_write`` 把「写事务」包在 advisory lock（PG）＋ execution
   token 校验（所有方言）内；token 已被更新执行取代时抛
   ``AnalysisExecutionFenced``，旧 worker 不得写入引用/缓存/分析状态/执行记录。
2. 死锁（SQLSTATE 40P01）仅对短写事务有限重试（rollback + 指数退避），
   绝不重试 LLM 分类或整轮分析。
3. SQLite 不执行 advisory lock SQL，只保留 token 校验。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import psycopg2
import pytest
from sqlalchemy import event as sa_event
from sqlalchemy import select

from app.core.timezone import now_store
from app.geo_monitoring.models import DomainSourceType, MonitorRun
from app.geo_monitoring.observation_models import ObservationCitation
from app.geo_monitoring.services.analysis import (
    AgentExecution,
    begin_run_analysis,
    read_analysis_runtime,
    record_run_analysis_error,
)
from app.geo_monitoring.services.analysis_guard import (
    AnalysisExecutionFenced,
    persist_analysis_write,
)
from tests.geo_monitoring.agents.test_graph import _seed_run
from tests.geo_monitoring.test_domain_source_type_classifier import (
    FakeDomainClassifierLLM,
    _CitationSpec,
    _seed_classifier_run,
    _source_types_by_domain,
)


@pytest.fixture(autouse=True)
def _segment_ids(session_factory):
    """Observation 事实 id 依赖分段 id 生成器（与 classifier 测试同源）。"""
    from tests.geo_monitoring.observation_factories import init_segment_ids

    init_segment_ids(session_factory)
    yield
    from app.core.id_generator_runtime import shutdown_id_generator

    shutdown_id_generator()


def _set_run_token(
    db,
    run_id: int,
    token: str,
    *,
    analysis_status: str = "pending",
) -> None:
    run = db.get(MonitorRun, run_id)
    result_json = dict(run.result_json or {})
    runtime = dict(result_json.get("analysis_runtime") or {})
    runtime["execution_token"] = token
    result_json["analysis_runtime"] = runtime
    run.result_json = result_json
    run.analysis_status = analysis_status
    db.commit()


def _cache_writer(domain: str = "guard.example.com"):
    def _write(db) -> None:
        db.add(
            DomainSourceType(
                domain=domain,
                source_type="news_media",
                classification_source="llm",
                classifier_version="domain-source-type-v1.1.0",
                model_name="test-model",
                classified_at=datetime.now(timezone.utc),
            )
        )

    return _write


def _guard_engine(session_factory):
    session = session_factory()
    engine = session.get_bind()
    session.close()
    return engine


def test_begin_run_analysis_writes_and_rotates_execution_token(session_factory):
    """每次 begin_run_analysis 认领都生成新 token；stale 接管后旧 token 自然失效。"""
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))

    with session_factory() as db:
        run = begin_run_analysis(db, seeded["run_id"])
        token_a = read_analysis_runtime(run).get("execution_token")
        assert token_a

    with session_factory() as db:
        run = db.get(MonitorRun, seeded["run_id"])
        run.analysis_status = "pending"  # stale 自动重入队的重置动作
        db.commit()

    with session_factory() as db:
        run = begin_run_analysis(db, seeded["run_id"])
        token_b = read_analysis_runtime(run).get("execution_token")
        assert token_b
        assert token_b != token_a


def test_persist_analysis_write_commits_with_current_token(session_factory):
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))
        _set_run_token(db, seeded["run_id"], "tok-current")

    with session_factory() as db:
        persist_analysis_write(db, seeded["run_id"], "tok-current", _cache_writer())

    with session_factory() as db:
        rows = db.execute(select(DomainSourceType)).scalars().all()
        assert len(rows) == 1
        assert rows[0].domain == "guard.example.com"


def test_persist_analysis_write_stale_token_fenced_without_writes(session_factory):
    """旧 token 写引用/缓存前被 fence：write_fn 不得执行、无任何提交。"""
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))
        _set_run_token(db, seeded["run_id"], "tok-new")

    executed = {"n": 0}

    def _writer(db) -> None:
        executed["n"] += 1
        _cache_writer("should-not-exist.example.com")(db)

    with session_factory() as db:
        with pytest.raises(AnalysisExecutionFenced):
            persist_analysis_write(db, seeded["run_id"], "tok-old", _writer)

    assert executed["n"] == 0
    with session_factory() as db:
        assert db.execute(select(DomainSourceType)).scalars().all() == []


def test_persist_analysis_write_tokenless_ok_when_run_has_no_token(session_factory):
    """无认领（legacy/测试直调）且 run 无 token 时允许写入（None == None）。"""
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))
        run = db.get(MonitorRun, seeded["run_id"])
        run.analysis_status = "pending"
        db.commit()

    with session_factory() as db:
        persist_analysis_write(db, seeded["run_id"], None, _cache_writer())

    with session_factory() as db:
        assert db.execute(select(DomainSourceType)).scalars().all()


def test_persist_analysis_write_tokenless_fenced_when_run_has_token(session_factory):
    """run 已有 token（已被认领）时，无 token 调用必须被 fence，不得盲写。"""
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))
        _set_run_token(db, seeded["run_id"], "tok-claimed")

    with session_factory() as db:
        with pytest.raises(AnalysisExecutionFenced):
            persist_analysis_write(db, seeded["run_id"], None, _cache_writer())

    with session_factory() as db:
        assert db.execute(select(DomainSourceType)).scalars().all() == []


def test_deadlock_retry_bounded_exponential_and_rolls_back(session_factory, monkeypatch):
    """40P01 只对短写事务重试：rollback + 指数退避，达到上限后抛出。"""
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))
        _set_run_token(db, seeded["run_id"], "tok-ok")

    monkeypatch.setattr(
        "app.geo_monitoring.services.analysis_guard.time.sleep", lambda _s: None
    )
    calls = {"n": 0}

    def _flaky(db) -> None:
        calls["n"] += 1
        if calls["n"] < 3:
            raise psycopg2.errors.DeadlockDetected("deadlock detected")
        _cache_writer("retried.example.com")(db)

    with session_factory() as db:
        persist_analysis_write(
            db,
            seeded["run_id"],
            "tok-ok",
            _flaky,
            base_delay_seconds=0.01,
        )

    assert calls["n"] == 3  # 前两次 40P01 重试，第三次成功
    with session_factory() as db:
        rows = db.execute(select(DomainSourceType)).scalars().all()
        assert [row.domain for row in rows] == ["retried.example.com"]

    # 连续死锁达到上限后必须抛出，而不是无限重试
    always = {"n": 0}

    def _always_deadlock(db) -> None:
        always["n"] += 1
        raise psycopg2.errors.DeadlockDetected("deadlock detected")

    with session_factory() as db:
        with pytest.raises(psycopg2.errors.DeadlockDetected):
            persist_analysis_write(
                db,
                seeded["run_id"],
                "tok-ok",
                _always_deadlock,
                max_retries=2,
                base_delay_seconds=0.01,
            )
    assert always["n"] == 2


def test_deadlock_retry_does_not_retry_non_deadlock_or_fenced(session_factory, monkeypatch):
    """非死锁错误与 fenced 不得进入重试循环。"""
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))
        _set_run_token(db, seeded["run_id"], "tok-ok")

    monkeypatch.setattr(
        "app.geo_monitoring.services.analysis_guard.time.sleep", lambda _s: None
    )

    boom = {"n": 0}

    def _boom(db) -> None:
        boom["n"] += 1
        raise RuntimeError("not a deadlock")

    with session_factory() as db:
        with pytest.raises(RuntimeError):
            persist_analysis_write(
                db,
                seeded["run_id"],
                "tok-ok",
                _boom,
                max_retries=3,
                base_delay_seconds=0.01,
            )
    assert boom["n"] == 1

    fenced = {"n": 0}

    def _fenced(db) -> None:
        fenced["n"] += 1
        raise AnalysisExecutionFenced("superseded")

    with session_factory() as db:
        with pytest.raises(AnalysisExecutionFenced):
            persist_analysis_write(
                db,
                seeded["run_id"],
                "tok-ok",
                _fenced,
                max_retries=3,
                base_delay_seconds=0.01,
            )
    assert fenced["n"] == 1


def test_sqlite_guard_never_emits_advisory_lock_sql(session_factory):
    """SQLite 兼容：不执行 pg_advisory_xact_lock，但仍强制 token 校验。"""
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))
        _set_run_token(db, seeded["run_id"], "tok-ok")

    captured: list[str] = []

    def _capture(_conn, _cursor, statement, _parameters, _context, _executemany):
        captured.append(str(statement))

    engine = _guard_engine(session_factory)
    sa_event.listen(engine, "before_cursor_execute", _capture)
    try:
        with session_factory() as db:
            persist_analysis_write(db, seeded["run_id"], "tok-ok", _cache_writer())
    finally:
        sa_event.remove(engine, "before_cursor_execute", _capture)

    assert not any("pg_advisory" in sql for sql in captured)

    # token 校验仍然生效
    with session_factory() as db:
        with pytest.raises(AnalysisExecutionFenced):
            persist_analysis_write(db, seeded["run_id"], "tok-old", _cache_writer())


def test_classify_run_source_types_stale_token_aborts_before_llm(session_factory):
    """stale 接管后旧 worker 的 classify 在 LLM 前中止：不消耗 LLM、不写任何数据。

    前置 token 检查（LLM 节点入口）让被接管的旧 worker 直接安全退出，
    引用/缓存/执行记录一律不写，且不产生已沉没的 LLM 调用。
    """
    llm = FakeDomainClassifierLLM(
        [{"domain": "unknown.example.com", "source_type": "news_media"}]
    )
    with session_factory() as db:
        seeded = _seed_classifier_run(
            db,
            citations=[
                _CitationSpec("unknown.example.com", "https://unknown.example.com/a")
            ],
        )
        _set_run_token(db, seeded["run_id"], "tok-new")

    with session_factory() as db:
        with pytest.raises(AnalysisExecutionFenced):
            from app.geo_monitoring.services import domain_source_types as dst

            dst.classify_run_source_types(
                db,
                seeded["run_id"],
                llm_client=llm,
                execution_token="tok-old",
            )

    assert len(llm.calls) == 0  # 前置检查：LLM 未被调用
    with session_factory() as db:
        assert (
            _source_types_by_domain(db, seeded["run_id"])["unknown.example.com"]
            is None
        )
        assert db.execute(select(DomainSourceType)).scalars().all() == []
        assert db.execute(select(AgentExecution)).scalars().all() == []


def test_run_analysis_stale_token_aborts_before_any_llm(session_factory):
    """整轮 run_analysis 被接管时，在首个 LLM 节点前中止（不调用任何 LLM）。"""
    llm = FakeDomainClassifierLLM(
        [{"domain": "unknown.example.com", "source_type": "news_media"}]
    )
    with session_factory() as db:
        seeded = _seed_classifier_run(
            db,
            citations=[
                _CitationSpec("unknown.example.com", "https://unknown.example.com/a")
            ],
        )
        _set_run_token(db, seeded["run_id"], "tok-new")

    with session_factory() as db:
        from app.geo_monitoring.services.analysis import run_analysis

        with pytest.raises(AnalysisExecutionFenced):
            run_analysis(
                db,
                seeded["run_id"],
                llm_client=llm,
                execution_token="tok-old",
            )

    assert len(llm.calls) == 0


def test_graph_llm_nodes_stale_token_abort_before_llm(session_factory):
    """保留的图内 LLM 节点入口在执行中途被接管时立即中止。"""
    from app.geo_monitoring.agents import nodes

    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))
        _set_run_token(db, seeded["run_id"], "tok-new")

    stale_state = {
        "run_id": seeded["run_id"],
        "execution_token": "tok-old",
        "analysis_status": "completed",
    }
    llm = FakeDomainClassifierLLM()
    with session_factory() as db:
        with pytest.raises(AnalysisExecutionFenced):
            nodes.extract_brand_sentiment(
                stale_state, db=db, llm_client=llm
            )
    assert len(llm.calls) == 0


def test_classify_run_source_types_deadlock_retry_does_not_recall_llm(
    session_factory, monkeypatch
):
    """写阶段 40P01 只重试短事务，不得重复 LLM 分类调用。"""
    from app.geo_monitoring.services import domain_source_types as dst

    llm = FakeDomainClassifierLLM(
        [{"domain": "unknown.example.com", "source_type": "news_media"}]
    )
    with session_factory() as db:
        seeded = _seed_classifier_run(
            db,
            citations=[
                _CitationSpec("unknown.example.com", "https://unknown.example.com/a")
            ],
        )
        _set_run_token(db, seeded["run_id"], "tok-ok")

    monkeypatch.setattr(
        "app.geo_monitoring.services.analysis_guard.time.sleep", lambda _s: None
    )
    real_upsert_cache = dst._upsert_cache
    upsert_calls = {"n": 0}

    def _flaky_upsert(db, rows, *, now):
        upsert_calls["n"] += 1
        if upsert_calls["n"] == 1:
            raise psycopg2.errors.DeadlockDetected("deadlock detected")
        return real_upsert_cache(db, rows, now=now)

    monkeypatch.setattr(dst, "_upsert_cache", _flaky_upsert)

    with session_factory() as db:
        summary = dst.classify_run_source_types(
            db,
            seeded["run_id"],
            llm_client=llm,
            execution_token="tok-ok",
        )

    assert len(llm.calls) == 1  # LLM 只调用一次，重试发生在短写事务内
    assert upsert_calls["n"] == 2
    assert summary.llm_classified_count == 1
    with session_factory() as db:
        assert (
            _source_types_by_domain(db, seeded["run_id"])["unknown.example.com"]
            == "news_media"
        )
        cache = db.execute(select(DomainSourceType)).scalar_one()
        assert cache.domain == "unknown.example.com"


def _seed_sentiment_run_with_token(session_factory, *, token: str) -> dict:
    """品牌情感种子 + result_json token（stale 接管用）。"""
    from tests.geo_monitoring.test_brand_sentiment_analysis import (
        _seed_fact_sentiment_observation,
    )

    with session_factory() as db:
        seeded = _seed_fact_sentiment_observation(db)
        _set_run_token(db, seeded["run_id"], token)
        return seeded


def _seed_provider_sentiment_run_with_token(session_factory, *, token: str) -> dict:
    """molizhishu Provider 情感种子 + result_json token（stale 接管用）。"""
    from tests.geo_monitoring.test_brand_sentiment_analysis import (
        _seed_fact_sentiment_observation,
    )

    with session_factory() as db:
        seeded = _seed_fact_sentiment_observation(
            db,
            collection_source="molizhishu",
            provider_keyword_evaluations=[
                {
                    "keyword": "体验很好",
                    "nature": "positive",
                    "context": "杭州宋城体验很好",
                }
            ],
            provider_sentiment="positive",
        )
        _set_run_token(db, seeded["run_id"], token)
        return seeded


def test_sentiment_provider_stale_token_fenced_without_writes(session_factory):
    """Provider 情感路径被 stale token 接管时：短语/标签/状态零写入。"""
    import asyncio

    from app.geo_monitoring.observation_models import (
        BrandSentimentPhrase,
        ObservationAnalysisState,
        ObservationBrand,
    )
    from app.geo_monitoring.services.brand_sentiment import (
        extract_observation_brand_sentiments_for_run,
    )
    from tests.geo_monitoring.test_brand_sentiment_analysis import SentimentFakeLLM

    seeded = _seed_provider_sentiment_run_with_token(
        session_factory, token="tok-new"
    )
    with session_factory() as db:
        with pytest.raises(AnalysisExecutionFenced):
            asyncio.run(
                extract_observation_brand_sentiments_for_run(
                    db,
                    run_id=seeded["run_id"],
                    llm_client=SentimentFakeLLM(),
                    brand_names={},
                    target_brand_id=None,
                    target_aliases=(),
                    competitor_brand_ids=(),
                    execution_token="stale-token",
                )
            )

    with session_factory() as db:
        assert db.execute(select(BrandSentimentPhrase)).scalars().all() == []
        rows = db.execute(
            select(ObservationBrand).where(
                ObservationBrand.observation_id == seeded["observation_id"]
            )
        ).scalars().all()
        assert rows and all(row.sentiment_label is None for row in rows)
        assert (
            db.execute(
                select(ObservationAnalysisState).where(
                    ObservationAnalysisState.analyzer_code == "sentiment"
                )
            ).scalars().all()
            == []
        )


def test_sentiment_persist_stale_token_aborts_without_writes(session_factory):
    """情感服务被接管（token 已轮换）时：LLM 后逐品牌短写入被 fenced，零写入。"""
    import asyncio

    from app.geo_monitoring.agents.schemas import (
        BrandSentimentPhraseLLMItem,
        BrandSentimentPhrasesLLMOutput,
    )
    from app.geo_monitoring.observation_models import (
        BrandSentimentPhrase,
        ObservationAnalysisState,
        ObservationBrand,
    )
    from app.geo_monitoring.services.brand_sentiment import (
        extract_observation_brand_sentiments_for_run,
    )
    from tests.geo_monitoring.test_brand_sentiment_analysis import SentimentFakeLLM

    seeded = _seed_sentiment_run_with_token(session_factory, token="tok-new")
    llm = SentimentFakeLLM(
        sentiment_by_brand={
            "杭州宋城": BrandSentimentPhrasesLLMOutput(
                items=[
                    BrandSentimentPhraseLLMItem(
                        sentiment="positive",
                        raw_phrase="体验很好",
                        normalized_phrase="体验很好",
                        evidence_text="杭州宋城体验很好",
                        confidence=0.91,
                    )
                ]
            ),
        },
    )

    with session_factory() as db:
        with pytest.raises(AnalysisExecutionFenced):
            asyncio.run(
                extract_observation_brand_sentiments_for_run(
                    db,
                    run_id=seeded["run_id"],
                    llm_client=llm,
                    brand_names={seeded["target_brand_id"]: "杭州宋城"},
                    target_brand_id=seeded["target_brand_id"],
                    target_aliases=("宋城千古情",),
                    competitor_brand_ids=(seeded["competitor_brand_id"],),
                    execution_token="tok-old",
                )
            )

    with session_factory() as db:
        assert db.execute(select(BrandSentimentPhrase)).scalars().all() == []
        rows = db.execute(
            select(ObservationBrand).where(
                ObservationBrand.observation_id == seeded["observation_id"]
            )
        ).scalars().all()
        assert rows and all(row.sentiment_label is None for row in rows)
        assert (
            db.execute(
                select(ObservationAnalysisState).where(
                    ObservationAnalysisState.analyzer_code == "sentiment"
                )
            ).scalars().all()
            == []
        )


class _TakeoverDuringAwaitLLM:
    """LLM await 期间由另一会话轮换 run token（模拟 stale 接管），再返回结果。"""

    def __init__(self, session_factory, run_id: int, new_token: str) -> None:
        self._session_factory = session_factory
        self._run_id = run_id
        self._new_token = new_token
        self.calls: list[str] = []

    async def generate_structured(self, request) -> Any:
        from app.geo_monitoring.agents.llm import AgentLLMResult
        from app.geo_monitoring.agents.schemas import (
            BrandSentimentPhraseLLMItem,
            BrandSentimentPhrasesLLMOutput,
        )

        self.calls.append(request.template_key)
        with self._session_factory() as db:
            run = db.get(MonitorRun, self._run_id)
            result_json = dict(run.result_json or {})
            runtime = dict(result_json.get("analysis_runtime") or {})
            runtime["execution_token"] = self._new_token
            result_json["analysis_runtime"] = runtime
            run.result_json = result_json
            db.commit()
        return AgentLLMResult(
            parsed=BrandSentimentPhrasesLLMOutput(
                items=[
                    BrandSentimentPhraseLLMItem(
                        sentiment="positive",
                        raw_phrase="体验很好",
                        normalized_phrase="体验很好",
                        evidence_text="杭州宋城体验很好",
                        confidence=0.91,
                    )
                ]
            ),
            prompt_version="1.0.0",
            input_metadata={"agent_code": "extract_brand_sentiment_phrases"},
            model="fake-model",
            prompt_tokens=10,
            completion_tokens=5,
            raw_text="{}",
        )


def test_sentiment_persist_fenced_when_takeover_during_llm_await(session_factory):
    """接管发生在情感 LLM await 期间：LLM 结果不得落库（短语/标签/状态全零）。"""
    import asyncio

    from app.geo_monitoring.observation_models import (
        BrandSentimentPhrase,
        ObservationAnalysisState,
        ObservationBrand,
    )
    from app.geo_monitoring.services.brand_sentiment import (
        extract_observation_brand_sentiments_for_run,
    )

    seeded = _seed_sentiment_run_with_token(session_factory, token="tok-old")
    llm = _TakeoverDuringAwaitLLM(session_factory, seeded["run_id"], "tok-new")

    with session_factory() as db:
        with pytest.raises(AnalysisExecutionFenced):
            asyncio.run(
                extract_observation_brand_sentiments_for_run(
                    db,
                    run_id=seeded["run_id"],
                    llm_client=llm,
                    brand_names={
                        seeded["target_brand_id"]: "杭州宋城",
                        seeded["competitor_brand_id"]: "竞品乐园",
                    },
                    target_brand_id=seeded["target_brand_id"],
                    target_aliases=("宋城千古情",),
                    competitor_brand_ids=(seeded["competitor_brand_id"],),
                    execution_token="tok-old",
                )
            )

    assert llm.calls  # LLM 已发出（接管发生在 await 期间）
    with session_factory() as db:
        # 旧 worker 的 LLM 结果不得删除/覆盖新执行的任何情感事实
        assert db.execute(select(BrandSentimentPhrase)).scalars().all() == []
        rows = db.execute(
            select(ObservationBrand).where(
                ObservationBrand.observation_id == seeded["observation_id"]
            )
        ).scalars().all()
        assert rows and all(row.sentiment_label is None for row in rows)
        assert (
            db.execute(
                select(ObservationAnalysisState).where(
                    ObservationAnalysisState.analyzer_code == "sentiment"
                )
            ).scalars().all()
            == []
        )


def _persist_state(run_id: int, token: str | None) -> dict:
    return {
        "run_id": run_id,
        "execution_token": token,
        "platform_codes": ["qwen"],
        "execution_records": [],
        "stage_durations_ms": {},
        "analysis_status": "completed",
    }


def test_load_run_data_stale_token_fenced_before_normalize(session_factory):
    """事实归一化（load_run_data 前置写入）被接管时不得写任何归一化事实。

    normalize 直接写品牌/引用事实与 AnalysisState，且与并发新执行写同一批事实
    表；纳入写临界区后，旧 worker 在归一化前被 fence（advisory lock + 锁内
    token 校验），不写也不与新执行并发改引用表。
    """
    from app.geo_monitoring.agents import nodes
    from app.geo_monitoring.observation_models import (
        Observation,
        ObservationAnalysisState,
    )

    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))
        _set_run_token(db, seeded["run_id"], "tok-new")

    with session_factory() as db:
        with pytest.raises(AnalysisExecutionFenced):
            nodes.load_run_data(
                {"run_id": seeded["run_id"], "execution_token": "tok-old"},
                db=db,
            )

    with session_factory() as db:
        state_rows = (
            db.execute(
                select(ObservationAnalysisState)
                .join(
                    Observation,
                    Observation.id == ObservationAnalysisState.observation_id,
                )
                .where(Observation.run_id == seeded["run_id"])
            )
            .scalars()
            .all()
        )
        assert state_rows == []  # 归一化未写入任何 brand/citation AnalysisState


def test_load_run_data_current_token_normalizes_and_proceeds(session_factory):
    """持有当前 token 的 load_run_data 正常归一化并继续加载上下文。"""
    from app.geo_monitoring.agents import nodes

    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))
        _set_run_token(db, seeded["run_id"], "tok-current")

    with session_factory() as db:
        state = nodes.load_run_data(
            {"run_id": seeded["run_id"], "execution_token": "tok-current"},
            db=db,
        )
    assert state["run_id"] == seeded["run_id"]
    assert state["valid_answer_count"] >= 1
    with session_factory() as db:
        run = db.get(MonitorRun, seeded["run_id"])
        runtime = (run.result_json or {}).get("analysis_runtime") or {}
        assert runtime.get("execution_token") == "tok-current"  # 归一化未破坏 token


def test_persist_results_stale_token_fenced_no_state_change(session_factory):
    """旧 worker 的 persist_results 被 fence：run 状态和执行记录均不动。"""
    from app.geo_monitoring.agents import nodes

    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))
        _set_run_token(db, seeded["run_id"], "tok-new", analysis_status="running")

    with session_factory() as db:
        with pytest.raises(AnalysisExecutionFenced):
            nodes.persist_results(
                _persist_state(seeded["run_id"], "tok-old"), db=db
            )

    with session_factory() as db:
        run = db.get(MonitorRun, seeded["run_id"])
        assert run.analysis_status == "running"  # 不被旧 worker 改写
        assert run.error_message is None
        assert db.execute(select(AgentExecution)).scalars().all() == []


def test_persist_results_current_token_persists(session_factory):
    """持有当前 token 的 persist_results 正常落库运行状态与审计记录。"""
    from app.geo_monitoring.agents import nodes

    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))
        _set_run_token(db, seeded["run_id"], "tok-new", analysis_status="running")

    with session_factory() as db:
        result = nodes.persist_results(
            _persist_state(seeded["run_id"], "tok-new"), db=db
        )

    assert result["analysis_status"] == "completed"
    with session_factory() as db:
        run = db.get(MonitorRun, seeded["run_id"])
        assert run.analysis_status == "completed"
        orchestrator = db.execute(
            select(AgentExecution).where(
                AgentExecution.run_id == seeded["run_id"],
                AgentExecution.agent_code == "analysis_orchestrator",
            )
        ).scalar_one()
        assert orchestrator.status == "success"


def test_record_run_analysis_error_stale_token_fenced(session_factory):
    """失败收尾写入 run/AgentExecution 前同样校验 token；旧 token 不覆盖新执行。"""
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))
        _set_run_token(db, seeded["run_id"], "tok-new", analysis_status="running")

    with session_factory() as db:
        run = db.get(MonitorRun, seeded["run_id"])
        with pytest.raises(AnalysisExecutionFenced):
            record_run_analysis_error(
                db,
                run,
                "old worker boom",
                execution_token="tok-old",
            )
        db.rollback()

    with session_factory() as db:
        run = db.get(MonitorRun, seeded["run_id"])
        assert run.analysis_status == "running"
        assert run.error_message is None
        assert (run.result_json or {}).get("analysis_error") is None


def test_maybe_enqueue_second_stale_recovery_call_is_noop(session_factory, monkeypatch):
    """stale 接管已入队后，再次触发不得重复入队（串行行为契约）。"""
    import app.worker.actors.analysis as analysis_actor
    from app.worker.actors.analysis import maybe_enqueue_run_analysis

    monkeypatch.setenv("ANALYSIS_STALE_SECONDS", "1")
    monkeypatch.setenv("ANALYSIS_MAX_AUTO_RETRIES", "3")
    from app.core.config import get_settings

    get_settings.cache_clear()

    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))
        run = db.get(MonitorRun, seeded["run_id"])
        run.analysis_status = "running"
        result_json = dict(run.result_json or {})
        result_json["analysis_runtime"] = {
            "started_at": (now_store() - timedelta(hours=2)).isoformat(),
            "auto_retry_count": 0,
            "execution_token": "tok-stale",
        }
        run.result_json = result_json
        db.commit()

    sent: list[int] = []
    monkeypatch.setattr(
        analysis_actor.analyze_run, "send", lambda run_id: sent.append(run_id)
    )

    assert maybe_enqueue_run_analysis(seeded["run_id"]) is True
    assert maybe_enqueue_run_analysis(seeded["run_id"]) is False
    assert sent == [seeded["run_id"]]

    with session_factory() as db:
        run = db.get(MonitorRun, seeded["run_id"])
        assert run.analysis_status == "pending"
        runtime = (run.result_json or {}).get("analysis_runtime") or {}
        assert runtime.get("auto_retry_count") == 1


def test_maybe_enqueue_reloads_run_under_lock(session_factory, monkeypatch):
    """FOR UPDATE + populate_existing：持有旧快照的会话也必须看到最新状态。

    两个调度/事件触发器并发触发 stale 接管时，若第二个会话仍在 identity map
    中持有 running 旧快照，会重复入队；populate_existing 强制按数据库当前行
    判断，第二个触发器看到 pending 后不再入队。
    """
    import app.worker.actors.analysis as analysis_actor
    from app.worker.actors.analysis import maybe_enqueue_run_analysis

    monkeypatch.setenv("ANALYSIS_STALE_SECONDS", "1")
    monkeypatch.setenv("ANALYSIS_MAX_AUTO_RETRIES", "3")
    from app.core.config import get_settings

    get_settings.cache_clear()

    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))
        run = db.get(MonitorRun, seeded["run_id"])
        run.analysis_status = "running"
        result_json = dict(run.result_json or {})
        result_json["analysis_runtime"] = {
            "started_at": (now_store() - timedelta(hours=2)).isoformat(),
            "auto_retry_count": 0,
            "execution_token": "tok-stale",
        }
        run.result_json = result_json
        db.commit()

    sent: list[int] = []
    monkeypatch.setattr(
        analysis_actor.analyze_run, "send", lambda run_id: sent.append(run_id)
    )

    # 会话 A 先加载 run（identity map 持有 running 快照）并提交；
    # expire_on_commit=False 使 A 的内存对象继续保留 running 旧值。
    with session_factory() as db_a:
        stale_snapshot = db_a.get(MonitorRun, seeded["run_id"])
        assert stale_snapshot.analysis_status == "running"
        db_a.commit()

        # 会话 B 抢先完成 stale 接管（pending + 入队）
        with session_factory() as db_b:
            assert maybe_enqueue_run_analysis(seeded["run_id"], db=db_b) is True

        # 会话 A 仍持有 running 旧快照；再次触发必须被 FOR UPDATE +
        # populate_existing 强制按数据库当前行（pending）判断，不得重复入队
        assert stale_snapshot.analysis_status == "running"  # 内存旧值未变
        assert maybe_enqueue_run_analysis(seeded["run_id"], db=db_a) is False
        assert stale_snapshot.analysis_status == "pending"  # 已被锁内刷新

    assert sent == [seeded["run_id"]]
