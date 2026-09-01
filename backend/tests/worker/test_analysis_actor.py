"""分析 Actor 测试。"""

from __future__ import annotations

import dramatiq
import pytest
from dramatiq.brokers.stub import StubBroker
from sqlalchemy import select

import app.geo_monitoring.services.analysis as analysis_module  # noqa: F401
from app.core.config import Settings
from app.geo_monitoring.adapters.base import PlatformAnswer, PlatformCredential, PlatformQuery
from app.geo_monitoring.adapters.key_pool import ApiKeyCredential, CredentialKeyPool
from app.geo_monitoring.adapters.registry import AdapterRegistry
from app.geo_monitoring.models import (
    AIPlatform,
    Brand,
    MonitorProject,
    MonitorRun,
    Prompt,
    PromptSet,
)
from app.geo_monitoring.services import collection as collection_service
from app.geo_monitoring.services.runs import on_observation_terminal
from app.worker.actors.analysis import analyze_run, maybe_enqueue_run_analysis
from app.worker.actors.collection import collect_observation
from tests.geo_monitoring.agents.test_graph import FakeLLMClient, _seed_run


def dispatch_observation(observation_id: int) -> None:
    from app.geo_monitoring.observation_models import CURRENT_FACT_SCHEMA_VERSION

    collect_observation.fn(observation_id, CURRENT_FACT_SCHEMA_VERSION)


class MockAdapter:
    code = "qwen"

    async def query(
        self,
        request: PlatformQuery,
        *,
        credential: PlatformCredential,
    ) -> PlatformAnswer:
        return PlatformAnswer(
            text="推荐目标品牌，优于竞品B。",
            citations=[
                {
                    "title": "引用",
                    "url": "https://example.com/article",
                    "source_type": "web",
                }
            ],
            model="mock-qwen",
            usage={"prompt_tokens": 10, "completion_tokens": 20, "total_tokens": 30},
            latency_ms=120,
            provider_request_id="req-1",
            raw_response={"mock": True},
        )


@pytest.fixture
def stub_broker():
    broker = StubBroker()
    broker.emit_after("process_boot")
    dramatiq.set_broker(broker)
    return broker


@pytest.fixture
def collection_env(session_factory, stub_broker, tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_LLM_BASE_URL", "https://agent.example.test/v1")
    monkeypatch.setenv("AGENT_LLM_API_KEY", "test-agent-key")
    monkeypatch.setenv("AGENT_LLM_MODEL", "agent-model")
    from app.core.config import get_settings

    get_settings.cache_clear()
    settings = Settings(
        _env_file=None,
        APP_ENV="test",
        DATABASE_URL="sqlite+pysqlite:///:memory:",
        REDIS_URL="redis://test-redis.invalid:6379/15",
        DRAMATIQ_BROKER="stub",
        NACOS_ENABLED=False,
        REPORT_STORAGE_DIR=str(tmp_path),
        QWEN_ENABLED=True,
        QWEN_MODEL="qwen-test",
        QWEN_API_KEYS="test-key",
        AGENT_LLM_BASE_URL="https://agent.example.test/v1",
        AGENT_LLM_API_KEY="test-agent-key",
        AGENT_LLM_MODEL="agent-model",
    )
    adapter = MockAdapter()
    registry = AdapterRegistry()
    registry.register(adapter)
    key_pool = CredentialKeyPool(None)
    key_pool.register_platform_credentials(
        "qwen",
        [ApiKeyCredential(platform_code="qwen", api_key="test-key")],
    )
    runtime = collection_service.CollectionRuntime(
        session_factory=session_factory,
        settings=settings,
        adapter_registry=registry,
        key_pool=key_pool,
        stale_running_seconds=1,
    )
    collection_service.configure_runtime(runtime)

    llm = FakeLLMClient()
    monkeypatch.setattr(
        "app.worker.actors.analysis.resolve_agent_llm_client",
        lambda *_args, **_kwargs: llm,
    )
    monkeypatch.setattr(
        "app.geo_monitoring.services.analysis.create_agent_llm_client",
        lambda *_args, **_kwargs: llm,
    )
    monkeypatch.setattr(
        "app.geo_monitoring.services.analysis.resolve_agent_llm_client",
        lambda *_args, **_kwargs: llm,
    )
    try:
        yield {"llm": llm, "settings": settings}
    finally:
        collection_service.reset_runtime()


def _seed_collection_run(session_factory) -> dict:
    from app.core.id_generator_runtime import next_segment_id
    from app.geo_monitoring.observation_models import (
        CURRENT_FACT_SCHEMA_VERSION,
        CURRENT_METRIC_VERSION,
        CURRENT_NORMALIZATION_VERSION,
        Observation,
    )
    from tests.geo_monitoring.observation_factories import (
        ensure_fact_tables,
        init_segment_ids,
    )

    with session_factory() as db:
        ensure_fact_tables(db)
        init_segment_ids(session_factory)
        project = MonitorProject(project_name="Actor测试", status="active")
        db.add(project)
        db.flush()
        db.add(
            Brand(
                project_id=project.id,
                brand_name="目标品牌",
                brand_type="target",
                status="active",
            )
        )
        prompt_set = PromptSet(
            project_id=project.id,
            set_name="集",
            version_no="v1",
            status="active",
        )
        db.add(prompt_set)
        db.flush()
        prompt = Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code="p1",
            prompt_text="哪个品牌更好？",
        )
        db.add(prompt)
        db.flush()
        db.add(
            AIPlatform(
                platform_code="qwen",
                platform_name="通义千问",
                model_name="qwen-test",
                enabled=True,
            )
        )
        run = MonitorRun(
            run_no="RUN-ACTOR",
            project_id=project.id,
            prompt_set_id=prompt_set.id,
            prompt_set_version="v1",
            platform_codes=["qwen"],
            status="collecting",
            collection_status="running",
            analysis_status="skipped",
            total_tasks=1,
            expected_query_count=1,
            fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
            normalization_version=CURRENT_NORMALIZATION_VERSION,
            metric_version=CURRENT_METRIC_VERSION,
            fact_integrity_status="pending",
        )
        db.add(run)
        db.flush()
        observation = Observation(
            id=next_segment_id(),
            project_id=project.id,
            run_id=run.id,
            prompt_id=prompt.id,
            platform_code="qwen",
            status="pending",
            is_valid=False,
            contains_brand=False,
            normalization_version=CURRENT_NORMALIZATION_VERSION,
        )
        db.add(observation)
        db.commit()
        return {
            "run_id": run.id,
            "observation_id": observation.id,
            "project_id": project.id,
        }


def test_collection_terminal_auto_enqueues_analysis_once(
    collection_env, session_factory, monkeypatch
):
    seeded = _seed_collection_run(session_factory)
    sent: list[int] = []
    original_send = analyze_run.send

    def spy_send(run_id: int):
        sent.append(run_id)
        return original_send(run_id)

    monkeypatch.setattr(analyze_run, "send", spy_send)

    dispatch_observation(seeded["observation_id"])

    with session_factory() as db:
        run = db.get(MonitorRun, seeded["run_id"])
        assert run.status == "completed"
        assert run.collection_status == "completed"

    assert sent == [seeded["run_id"]]
    assert maybe_enqueue_run_analysis(seeded["run_id"]) is False


def test_analyze_run_completes_without_persisting_platform_insight(
    collection_env, session_factory
):
    """成功分析不再写入已废止的 PlatformInsight，状态为 completed。"""
    from app.geo_monitoring.observation_models import PlatformInsight
    from tests.geo_monitoring.observation_factories import init_segment_ids

    init_segment_ids(session_factory)
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))

    analyze_run.fn(seeded["run_id"])

    with session_factory() as db:
        run = db.get(MonitorRun, seeded["run_id"])
        rows = db.execute(
            select(PlatformInsight).where(PlatformInsight.run_id == seeded["run_id"])
        ).scalars().all()
        assert run.analysis_status == "completed"
        assert rows == []


def test_analyze_run_llm_not_configured_keeps_completed_without_platform_insight(
    session_factory, stub_broker, tmp_path, monkeypatch
):
    """Agent LLM 未配置时品牌情感失败不降级主 Run，也不写旧洞察。"""
    monkeypatch.setenv("AGENT_LLM_BASE_URL", "")
    monkeypatch.setenv("AGENT_LLM_API_KEY", "")
    monkeypatch.setenv("AGENT_LLM_MODEL", "")
    from app.core.config import get_settings
    from app.geo_monitoring.observation_models import PlatformInsight
    from tests.geo_monitoring.observation_factories import init_segment_ids

    get_settings.cache_clear()
    init_segment_ids(session_factory)
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))
        run = db.get(MonitorRun, seeded["run_id"])
        run.status = "completed"
        run.analysis_status = "skipped"
        db.commit()

    analyze_run.fn(seeded["run_id"])

    with session_factory() as db:
        run = db.get(MonitorRun, seeded["run_id"])
        assert run.analysis_status == "completed"
        assert (run.result_json or {}).get("analysis_error") is None

        rows = db.execute(
            select(PlatformInsight).where(PlatformInsight.run_id == seeded["run_id"])
        ).scalars().all()
        assert rows == []

        from app.geo_monitoring.services.analysis import AgentExecution

        orchestrator = db.execute(
            select(AgentExecution).where(
                AgentExecution.run_id == seeded["run_id"],
                AgentExecution.agent_code == "analysis_orchestrator",
            )
        ).scalar_one_or_none()
        assert orchestrator is not None
        assert orchestrator.status == "success"
        assert orchestrator.error_message is None


def test_analyze_run_records_sanitized_error_on_unexpected_failure(
    session_factory, stub_broker, tmp_path, monkeypatch
):
    monkeypatch.setenv("AGENT_LLM_BASE_URL", "https://agent.example.test/v1")
    monkeypatch.setenv("AGENT_LLM_API_KEY", "test-agent-key")
    monkeypatch.setenv("AGENT_LLM_MODEL", "agent-model")
    from app.core.config import get_settings

    get_settings.cache_clear()
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))
        run = db.get(MonitorRun, seeded["run_id"])
        run.status = "completed"
        run.analysis_status = "skipped"
        db.commit()

    def _boom(*_args, **_kwargs):
        raise RuntimeError("secret-key=sk-test-should-not-persist")

    monkeypatch.setattr(
        "app.worker.actors.analysis.run_analysis",
        _boom,
    )

    with pytest.raises(RuntimeError):
        analyze_run.fn(seeded["run_id"])

    with session_factory() as db:
        run = db.get(MonitorRun, seeded["run_id"])
        assert run.analysis_status == "failed"
        assert run.error_message
        assert "sk-test-should-not-persist" not in (run.error_message or "")
        assert (run.result_json or {}).get("analysis_error")


def test_trigger_run_analysis_enqueues_worker(client, session_factory, monkeypatch):
    from tests.geo_monitoring.agents.test_graph import _seed_run

    sent: list[int] = []

    def spy_send(run_id: int):
        sent.append(run_id)

    monkeypatch.setattr(
        "app.geo_monitoring.api.analysis.analyze_run.send",
        spy_send,
    )
    monkeypatch.setenv("AGENT_LLM_BASE_URL", "https://agent.example.test/v1")
    monkeypatch.setenv("AGENT_LLM_API_KEY", "test-agent-key")
    monkeypatch.setenv("AGENT_LLM_MODEL", "agent-model")
    from app.core.config import get_settings

    get_settings.cache_clear()

    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))
        run = db.get(MonitorRun, seeded["run_id"])
        run.status = "completed"
        run.analysis_status = "skipped"
        db.commit()
        run_id = seeded["run_id"]

    response = client.post(f"/api/geo-monitoring/runs/{run_id}/analyze")

    assert response.status_code == 200
    body = response.json()
    assert body["code"] == 0
    assert body["data"]["queued"] is True
    assert body["data"]["analysis_status"] == "pending"
    assert sent == [run_id]


def test_on_observation_terminal_triggers_enqueue_when_run_becomes_terminal(
    collection_env, session_factory, monkeypatch
):
    seeded = _seed_collection_run(session_factory)
    sent: list[int] = []

    monkeypatch.setattr(
        "app.worker.actors.analysis.maybe_enqueue_run_analysis",
        lambda run_id, db=None: sent.append(run_id) or True,
    )

    with session_factory() as db:
        from app.geo_monitoring.observation_models import Observation

        observation = db.get(Observation, seeded["observation_id"])
        observation.status = "success"
        observation.is_valid = True
        db.flush()
        on_observation_terminal(db, seeded["run_id"])

    assert sent == [seeded["run_id"]]


def test_begin_run_analysis_records_orchestrator_running(session_factory):
    """begin_run_analysis 立即写 analysis_orchestrator=running，避免 running 无执行记录。"""
    from app.geo_monitoring.services.analysis import (
        AgentExecution,
        begin_run_analysis,
    )

    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))

    with session_factory() as db:
        begin_run_analysis(db, seeded["run_id"])

    with session_factory() as db:
        run = db.get(MonitorRun, seeded["run_id"])
        assert run.analysis_status == "running"
        orchestrator = db.execute(
            select(AgentExecution).where(
                AgentExecution.run_id == seeded["run_id"],
                AgentExecution.agent_code == "analysis_orchestrator",
            )
        ).scalar_one_or_none()
        assert orchestrator is not None
        assert orchestrator.status == "running"
        runtime = (run.result_json or {}).get("analysis_runtime") or {}
        assert runtime.get("started_at")


def _override_analysis_settings(
    monkeypatch, *, stale_seconds: int, max_retries: int
) -> None:
    monkeypatch.setenv("ANALYSIS_STALE_SECONDS", str(stale_seconds))
    monkeypatch.setenv("ANALYSIS_MAX_AUTO_RETRIES", str(max_retries))
    from app.core.config import get_settings

    get_settings.cache_clear()


def _seed_terminal_run(
    session_factory,
    *,
    run_status: str = "completed",
    analysis_status: str = "skipped",
    valid: int = 1,
    started_at_iso: str | None = None,
    auto_retry_count: int = 0,
) -> dict:
    """构造一个采集已终态的 run，便于 maybe_enqueue 行为测试。"""
    with session_factory() as db:
        seeded = _seed_run(
            db, platforms=("qwen",), with_valid_answers=valid > 0
        )
        run = db.get(MonitorRun, seeded["run_id"])
        run.status = run_status
        run.collection_status = run_status
        run.analysis_status = analysis_status
        run.valid_answer_count = valid
        if started_at_iso is not None or auto_retry_count:
            runtime: dict = {}
            if started_at_iso is not None:
                runtime["started_at"] = started_at_iso
            runtime["auto_retry_count"] = auto_retry_count
            result_json = dict(run.result_json or {})
            result_json["analysis_runtime"] = runtime
            run.result_json = result_json
        db.commit()
        return seeded


def _spy_send(monkeypatch) -> list[int]:
    sent: list[int] = []

    def _send(run_id: int):
        sent.append(run_id)

    monkeypatch.setattr(analyze_run, "send", _send)
    return sent


def test_maybe_enqueue_recovers_stale_running_analysis(
    session_factory, monkeypatch
):
    """analysis 卡在 running 且超过 stale 阈值时，maybe_enqueue 重新入队。"""
    from datetime import timedelta

    from app.core.timezone import now_store

    _override_analysis_settings(monkeypatch, stale_seconds=1, max_retries=3)
    old_started = (now_store() - timedelta(hours=2)).isoformat()
    seeded = _seed_terminal_run(
        session_factory,
        analysis_status="running",
        started_at_iso=old_started,
        auto_retry_count=0,
    )
    sent = _spy_send(monkeypatch)

    enqueued = maybe_enqueue_run_analysis(seeded["run_id"])

    assert enqueued is True
    assert sent == [seeded["run_id"]]
    with session_factory() as db:
        run = db.get(MonitorRun, seeded["run_id"])
        assert run.analysis_status == "pending"
        runtime = (run.result_json or {}).get("analysis_runtime") or {}
        assert runtime.get("auto_retry_count") == 1


def test_maybe_enqueue_does_not_reenqueue_fresh_running_analysis(
    session_factory, monkeypatch
):
    """analysis 正常 running（未 stale）时不重复入队。"""
    from app.core.timezone import now_store

    _override_analysis_settings(monkeypatch, stale_seconds=900, max_retries=3)
    seeded = _seed_terminal_run(
        session_factory,
        analysis_status="running",
        started_at_iso=now_store().isoformat(),
    )
    sent = _spy_send(monkeypatch)

    enqueued = maybe_enqueue_run_analysis(seeded["run_id"])

    assert enqueued is False
    assert sent == []
    with session_factory() as db:
        run = db.get(MonitorRun, seeded["run_id"])
        assert run.analysis_status == "running"


def test_maybe_enqueue_marks_failed_when_auto_retries_exhausted(
    session_factory, monkeypatch
):
    """stale running 但自动重试已达上限时，收尾为 failed 而非无限卡死。"""
    from datetime import timedelta

    from app.core.timezone import now_store

    _override_analysis_settings(monkeypatch, stale_seconds=1, max_retries=3)
    old_started = (now_store() - timedelta(hours=2)).isoformat()
    seeded = _seed_terminal_run(
        session_factory,
        analysis_status="running",
        started_at_iso=old_started,
        auto_retry_count=3,
    )
    sent = _spy_send(monkeypatch)

    enqueued = maybe_enqueue_run_analysis(seeded["run_id"])

    assert enqueued is False
    assert sent == []
    with session_factory() as db:
        run = db.get(MonitorRun, seeded["run_id"])
        assert run.analysis_status == "failed"
        assert run.error_message


def test_partial_success_run_auto_enqueues_analysis(
    session_factory, monkeypatch
):
    """partial_success 且有有效答案时自动入队分析（test #4）。"""
    seeded = _seed_terminal_run(
        session_factory,
        run_status="partial_success",
        analysis_status="skipped",
        valid=1,
    )
    sent = _spy_send(monkeypatch)

    enqueued = maybe_enqueue_run_analysis(seeded["run_id"])

    assert enqueued is True
    assert sent == [seeded["run_id"]]
    with session_factory() as db:
        run = db.get(MonitorRun, seeded["run_id"])
        assert run.analysis_status == "pending"


def test_maybe_enqueue_skips_run_with_no_valid_answers(
    session_factory, monkeypatch
):
    """终态但有效答案为 0 时直接标记 skipped，不入队（test #7）。"""
    seeded = _seed_terminal_run(
        session_factory,
        run_status="completed",
        analysis_status="skipped",
        valid=0,
    )
    sent = _spy_send(monkeypatch)

    enqueued = maybe_enqueue_run_analysis(seeded["run_id"])

    assert enqueued is False
    assert sent == []
    with session_factory() as db:
        run = db.get(MonitorRun, seeded["run_id"])
        assert run.analysis_status == "skipped"


def test_maybe_enqueue_force_reanalyzes_completed_run(
    session_factory, monkeypatch
):
    """force=True 时对已完成 run 重新入队（晚到结果回填后重算分析的接口）。"""
    seeded = _seed_terminal_run(
        session_factory,
        run_status="completed",
        analysis_status="completed",
        valid=1,
    )
    sent = _spy_send(monkeypatch)

    enqueued = maybe_enqueue_run_analysis(seeded["run_id"], force=True)

    assert enqueued is True
    assert sent == [seeded["run_id"]]
    with session_factory() as db:
        run = db.get(MonitorRun, seeded["run_id"])
        assert run.analysis_status == "pending"


def test_maybe_enqueue_force_skips_non_stale_running(
    session_factory, monkeypatch
):
    """force=True 也不得对非 stale 的 running 分析二次入队（P1 并发窗口）。

    补录 completed 提交后、force 入队前手工 /analyze 可抢先启动分析；此时 force
    若仍重置 pending 再投递消息，消费时可能整轮重跑并重复消耗 LLM。
    运行中的分析必然启动于补录 completed 提交之后，已包含补录数据，跳过是安全的。
    """
    from app.core.id_generator_runtime import initialize_id_generator
    from app.core.timezone import now_store

    initialize_id_generator(session_factory)
    seeded = _seed_terminal_run(
        session_factory,
        run_status="completed",
        analysis_status="running",
        valid=1,
        started_at_iso=now_store().isoformat(),
    )
    sent = _spy_send(monkeypatch)

    enqueued = maybe_enqueue_run_analysis(seeded["run_id"], force=True)

    assert enqueued is False
    assert sent == []
    with session_factory() as db:
        run = db.get(MonitorRun, seeded["run_id"])
        assert run.analysis_status == "running"


def test_successful_analysis_finalizes_orchestrator_execution(session_factory):
    """分析成功完成后，begin 预写的 orchestrator(running) 收尾为终态（P1-1）。

    persist_results 成功路径必须把 analysis_orchestrator 从 running 更新为
    completed/partial_success 并写 finished_at；started_at 保留 begin 时认领的
    真实开始时间，不被覆盖为完成时间，以保证单次分析耗时可审计。
    """
    from app.geo_monitoring.services.analysis import (
        AgentExecution,
        begin_run_analysis,
        run_analysis,
    )

    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",), with_valid_answers=True)

    with session_factory() as db:
        run = begin_run_analysis(db, seeded["run_id"])
        # 新契约：认领后持有 execution token，写阶段以它做 fencing（stale 接管后
        # 旧 worker 的写会被 AnalysisExecutionFenced 拦截）
        from app.geo_monitoring.services.analysis import read_analysis_runtime

        execution_token = read_analysis_runtime(run).get("execution_token")
        assert execution_token

    # 记录 begin 写入的真实 started_at
    with session_factory() as db:
        orch_after_begin = db.execute(
            select(AgentExecution).where(
                AgentExecution.run_id == seeded["run_id"],
                AgentExecution.agent_code == "analysis_orchestrator",
            )
        ).scalar_one()
        begin_started_at = orch_after_begin.started_at

    with session_factory() as db:
        result = run_analysis(
            db,
            seeded["run_id"],
            llm_client=FakeLLMClient(),
            execution_token=execution_token,
        )

    terminal_status = result["analysis_status"]
    assert terminal_status in {"completed", "partial_success"}

    with session_factory() as db:
        run = db.get(MonitorRun, seeded["run_id"])
        assert run.analysis_status == terminal_status
        orch = db.execute(
            select(AgentExecution).where(
                AgentExecution.run_id == seeded["run_id"],
                AgentExecution.agent_code == "analysis_orchestrator",
            )
        ).scalar_one()
        # AgentExecution.status 与 run.analysis_status 是两套枚举：
        # run completed → orchestrator success；partial_success 走 LLM 失败分支 → failed
        expected_orch_status = "success" if terminal_status == "completed" else "failed"
        assert orch.status == expected_orch_status
        assert orch.status != "running"
        assert orch.finished_at is not None
        # 保留 begin 认领时的真实开始时间
        assert orch.started_at == begin_started_at

def test_analyze_run_superseded_execution_exits_without_overwriting(
    session_factory, monkeypatch
):
    """旧 worker 分析被新执行接管（fenced）时安全退出，不写失败状态。

    stale 自动重入队后旧 worker 仍在执行：其 run_analysis 在写阶段被
    AnalysisExecutionFenced 拦截。Actor 不得经 record_run_analysis_error 把
    新执行的 running 状态改写为 failed，也不得残留 analysis_error。
    """
    from app.geo_monitoring.services.analysis_guard import AnalysisExecutionFenced

    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))
        run = db.get(MonitorRun, seeded["run_id"])
        run.status = "completed"
        run.analysis_status = "skipped"
        db.commit()

    def _fenced_run_analysis(db, run_id, **_kwargs):
        raise AnalysisExecutionFenced("analysis execution superseded")

    monkeypatch.setattr(
        "app.worker.actors.analysis.run_analysis", _fenced_run_analysis
    )

    analyze_run.fn(seeded["run_id"])  # 不抛异常：旧 worker 安全退出

    with session_factory() as db:
        run = db.get(MonitorRun, seeded["run_id"])
        # begin 认领的 running 保持原状，未被错误改写为 failed
        assert run.analysis_status == "running"
        assert run.error_message is None
        assert (run.result_json or {}).get("analysis_error") is None


def test_analyze_run_publish_superseded_skips_integrity_publish(
    session_factory, monkeypatch
):
    """分析结束到完整性发布之间被接管时，旧 worker 不得发布或改写完整性状态。"""
    from app.geo_monitoring.observation_models import CURRENT_FACT_SCHEMA_VERSION

    published: list[int] = []

    def _fake_run_analysis(db, run_id, **_kwargs):
        # 模拟接管发生在分析完成之后、发布之前：另一会话轮换 execution token
        with session_factory() as rotate_db:
            run = rotate_db.get(MonitorRun, run_id)
            result_json = dict(run.result_json or {})
            runtime = dict(result_json.get("analysis_runtime") or {})
            runtime["execution_token"] = "tok-superseding"
            result_json["analysis_runtime"] = runtime
            run.result_json = result_json
            rotate_db.commit()
        return {"analysis_status": "completed", "skip_reason": None}

    def _fake_publish(db, run_id: int):
        published.append(run_id)
        run = db.get(MonitorRun, run_id)
        run.fact_integrity_status = "passed"
        db.commit()
        return run

    monkeypatch.setattr(
        "app.worker.actors.analysis.run_analysis", _fake_run_analysis
    )
    monkeypatch.setattr(
        "app.worker.actors.analysis.publish_run_after_integrity_check",
        _fake_publish,
    )

    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))
        run = db.get(MonitorRun, seeded["run_id"])
        run.status = "completed"
        run.analysis_status = "skipped"
        run.fact_schema_version = CURRENT_FACT_SCHEMA_VERSION
        run.fact_integrity_status = "pending"
        db.commit()

    analyze_run.fn(seeded["run_id"])

    assert published == []  # 被接管的旧 worker 不发布
    with session_factory() as db:
        run = db.get(MonitorRun, seeded["run_id"])
        assert run.fact_integrity_status == "pending"  # 完整性状态不被旧 worker 改写


def test_analyze_run_publish_failure_superseded_keeps_integrity_pending(
    session_factory, monkeypatch
):
    """发布失败兜底同样受 token 保护：接管后不得把新执行的完整性状态写成 failed。"""
    from app.geo_monitoring.observation_models import CURRENT_FACT_SCHEMA_VERSION

    def _fake_run_analysis(db, run_id, **_kwargs):
        with session_factory() as rotate_db:
            run = rotate_db.get(MonitorRun, run_id)
            result_json = dict(run.result_json or {})
            runtime = dict(result_json.get("analysis_runtime") or {})
            runtime["execution_token"] = "tok-superseding"
            result_json["analysis_runtime"] = runtime
            run.result_json = result_json
            rotate_db.commit()
        return {"analysis_status": "completed", "skip_reason": None}

    def _boom_publish(db, run_id):
        raise RuntimeError("integrity publish boom after takeover")

    monkeypatch.setattr(
        "app.worker.actors.analysis.run_analysis", _fake_run_analysis
    )
    monkeypatch.setattr(
        "app.worker.actors.analysis.publish_run_after_integrity_check",
        _boom_publish,
    )

    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))
        run = db.get(MonitorRun, seeded["run_id"])
        run.status = "completed"
        run.analysis_status = "skipped"
        run.fact_schema_version = CURRENT_FACT_SCHEMA_VERSION
        run.fact_integrity_status = "pending"
        db.commit()

    analyze_run.fn(seeded["run_id"])

    with session_factory() as db:
        run = db.get(MonitorRun, seeded["run_id"])
        assert run.fact_integrity_status == "pending"  # 未被兜底改写为 failed


def _enable_analytics_cache_settings(monkeypatch, tmp_path, **overrides):
    from app.core.config import get_settings
    from tests.test_config import make_settings

    values = {
        "REPORT_STORAGE_DIR": str(tmp_path),
        "ANALYTICS_CACHE_ENABLED": True,
        "ANALYTICS_CACHE_REDIS_HOST": "cache.example.test",
        "ANALYTICS_CACHE_REDIS_USERNAME": "cache-user",
        "ANALYTICS_CACHE_REDIS_PASSWORD": "cache-secret",
        "AGENT_LLM_BASE_URL": "https://agent.example.test/v1",
        "AGENT_LLM_API_KEY": "test-agent-key",
        "AGENT_LLM_MODEL": "agent-model",
    }
    values.update(overrides)
    settings = make_settings(**values)
    get_settings.cache_clear()
    monkeypatch.setattr("app.core.config.get_settings", lambda: settings)
    return settings


def test_analyze_run_no_longer_sends_warm(
    collection_env, session_factory, monkeypatch, tmp_path
):
    """分析成功后不再自动投递 analytics 7/30 天缓存预热。"""
    from tests.geo_monitoring.observation_factories import init_segment_ids

    init_segment_ids(session_factory)
    sent: list[tuple[int, int]] = []
    _enable_analytics_cache_settings(monkeypatch, tmp_path)

    import app.worker.actors.analytics_cache as warm_mod

    monkeypatch.setattr(
        warm_mod.warm_project_analytics,
        "send",
        lambda project_id, trigger_run_id: sent.append((project_id, trigger_run_id)),
    )

    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))

    analyze_run.fn(seeded["run_id"])

    assert sent == []
    with session_factory() as db:
        run = db.get(MonitorRun, seeded["run_id"])
        assert run.analysis_status == "completed"


def test_analyze_run_publishes_integrity_after_completed_analysis(
    collection_env, session_factory, monkeypatch
):
    """分析终态后必须调用完整性发布门禁。"""
    from app.geo_monitoring.observation_models import CURRENT_FACT_SCHEMA_VERSION

    published: list[int] = []

    def fake_publish(db, run_id: int):
        published.append(run_id)
        run = db.get(MonitorRun, run_id)
        run.fact_integrity_status = "passed"
        db.commit()
        return run

    monkeypatch.setattr(
        "app.worker.actors.analysis.publish_run_after_integrity_check",
        fake_publish,
    )
    monkeypatch.setattr(
        "app.worker.actors.analysis.run_analysis",
        lambda *_a, **_k: {"analysis_status": "completed", "skip_reason": None},
    )

    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))
        run = db.get(MonitorRun, seeded["run_id"])
        run.status = "completed"
        run.analysis_status = "skipped"
        run.fact_schema_version = CURRENT_FACT_SCHEMA_VERSION
        run.fact_integrity_status = "pending"
        db.commit()

    analyze_run.fn(seeded["run_id"])
    assert published == [seeded["run_id"]]
    with session_factory() as db:
        run = db.get(MonitorRun, seeded["run_id"])
        assert run.fact_integrity_status == "passed"


def test_analyze_run_skips_integrity_publish_for_legacy_schema(
    collection_env, session_factory, monkeypatch
):
    published: list[int] = []
    monkeypatch.setattr(
        "app.worker.actors.analysis.publish_run_after_integrity_check",
        lambda db, run_id: published.append(run_id),
    )
    monkeypatch.setattr(
        "app.worker.actors.analysis.run_analysis",
        lambda *_a, **_k: {"analysis_status": "completed", "skip_reason": None},
    )
    from app.core.id_generator_runtime import shutdown_id_generator
    from tests.geo_monitoring.observation_factories import init_segment_ids

    init_segment_ids(session_factory)
    try:
        with session_factory() as db:
            seeded = _seed_run(db, platforms=("qwen",))
            run = db.get(MonitorRun, seeded["run_id"])
            run.status = "completed"
            run.analysis_status = "skipped"
            # Task 5：模拟 legacy schema Run（fact 版本字段冻结为 None）
            run.fact_schema_version = None
            run.normalization_version = None
            run.metric_version = None
            run.fact_integrity_status = None
            assert run.fact_schema_version is None
            db.commit()

        analyze_run.fn(seeded["run_id"])
        assert published == []
    finally:
        shutdown_id_generator()


def test_analyze_run_skips_integrity_publish_when_analysis_failed(
    session_factory, stub_broker, tmp_path, monkeypatch
):
    published: list[int] = []
    monkeypatch.setattr(
        "app.worker.actors.analysis.publish_run_after_integrity_check",
        lambda db, run_id: published.append(run_id),
    )
    monkeypatch.setattr(
        "app.worker.actors.analysis.run_analysis",
        lambda *_a, **_k: {"analysis_status": "failed", "skip_reason": None},
    )
    monkeypatch.setenv("AGENT_LLM_BASE_URL", "https://agent.example.test/v1")
    monkeypatch.setenv("AGENT_LLM_API_KEY", "test-agent-key")
    monkeypatch.setenv("AGENT_LLM_MODEL", "agent-model")

    from app.core.id_generator_runtime import shutdown_id_generator
    from tests.geo_monitoring.observation_factories import init_segment_ids

    init_segment_ids(session_factory)
    try:
        with session_factory() as db:
            seeded = _seed_run(db, platforms=("qwen",))
            run = db.get(MonitorRun, seeded["run_id"])
            run.status = "completed"
            run.analysis_status = "skipped"
            db.commit()

        analyze_run.fn(seeded["run_id"])
        assert published == []
    finally:
        shutdown_id_generator()


def test_publish_exception_does_not_rewrite_analysis_or_collection_status(
    collection_env, session_factory, monkeypatch
):
    """P1-1：publish 异常不得经 record_run_analysis_error 改写已完成分析状态。"""
    from datetime import datetime, timezone

    from app.geo_monitoring.observation_models import CURRENT_FACT_SCHEMA_VERSION

    completed_at = datetime(2026, 7, 30, 15, 0, 0, tzinfo=timezone.utc)

    def fake_run_analysis(db, run_id, **_kwargs):
        run = db.get(MonitorRun, run_id)
        run.analysis_status = "completed"
        db.commit()
        return {"analysis_status": "completed", "skip_reason": None}

    def boom_publish(db, run_id):
        raise RuntimeError("integrity publish boom")

    monkeypatch.setattr(
        "app.worker.actors.analysis.run_analysis", fake_run_analysis
    )
    monkeypatch.setattr(
        "app.worker.actors.analysis.publish_run_after_integrity_check",
        boom_publish,
    )

    from app.core.id_generator_runtime import shutdown_id_generator
    from tests.geo_monitoring.observation_factories import init_segment_ids

    init_segment_ids(session_factory)
    try:
        with session_factory() as db:
            seeded = _seed_run(db, platforms=("qwen",))
            run = db.get(MonitorRun, seeded["run_id"])
            run.status = "partial_success"
            run.collection_status = "partial_success"
            run.analysis_status = "skipped"
            run.completed_at = completed_at
            run.fact_schema_version = CURRENT_FACT_SCHEMA_VERSION
            run.fact_integrity_status = "pending"
            db.commit()

        # publish 失败不得向外抛出导致 Actor 重试/误标分析失败
        analyze_run.fn(seeded["run_id"])

        with session_factory() as db:
            run = db.get(MonitorRun, seeded["run_id"])
            assert run.analysis_status == "completed"
            assert run.collection_status == "partial_success"
            assert run.status == "partial_success"
            assert run.completed_at.replace(tzinfo=None) == completed_at.replace(
                tzinfo=None
            )
            assert run.fact_integrity_status == "failed"
    finally:
        shutdown_id_generator()
