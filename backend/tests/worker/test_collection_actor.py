"""采集 Actor 与 collection service 测试（Observation 事实路径）。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import dramatiq
import pytest
from dramatiq.brokers.stub import StubBroker
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.geo_monitoring.adapters.base import PlatformAnswer, PlatformCredential, PlatformQuery
from app.geo_monitoring.adapters.errors import AdapterError, ErrorCategory
from app.geo_monitoring.adapters.key_pool import ApiKeyCredential, CredentialKeyPool
from app.geo_monitoring.adapters.registry import AdapterRegistry
from app.geo_monitoring.models import (
    AIPlatform,
    Brand,
    BrandAlias,
    MonitorProject,
    MonitorRun,
    Prompt,
    PromptSet,
)
from app.geo_monitoring.services import collection as collection_service
from app.worker.actors.collection import collect_observation, collect_provider_batch


def dispatch_observation(observation_id: int) -> None:
    from app.geo_monitoring.observation_models import CURRENT_FACT_SCHEMA_VERSION

    collect_observation.fn(observation_id, CURRENT_FACT_SCHEMA_VERSION)


class MockAdapter:
    code = "qwen"

    def __init__(
        self,
        *,
        text: str = "推荐目标品牌和竞品B。",
        citations: list[dict] | None = None,
        fail_with: AdapterError | None = None,
        fail_times: int = 0,
    ) -> None:
        self.text = text
        self.citations = citations or [
            {
                "title": "引用",
                "url": "HTTPS://Example.com/path#frag",
                "source_type": "web",
            }
        ]
        self.fail_with = fail_with
        self.fail_times = fail_times
        self.calls: list[tuple[PlatformQuery, PlatformCredential]] = []

    async def query(
        self,
        request: PlatformQuery,
        *,
        credential: PlatformCredential,
    ) -> PlatformAnswer:
        self.calls.append((request, credential))
        if self.fail_times > 0:
            self.fail_times -= 1
            raise self.fail_with or AdapterError(
                "temporary server error",
                category=ErrorCategory.SERVER_ERROR,
            )
        if self.fail_with is not None:
            raise self.fail_with
        return PlatformAnswer(
            text=self.text,
            citations=self.citations,
            model="mock-qwen",
            usage={"prompt_tokens": 10, "completion_tokens": 20, "total_tokens": 30},
            latency_ms=120,
            provider_request_id="req-1",
            raw_response={"mock": True},
        )


def make_test_settings(tmp_path) -> Settings:
    return Settings(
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
    )


@pytest.fixture
def stub_broker():
    broker = StubBroker()
    broker.emit_after("process_boot")
    dramatiq.set_broker(broker)
    return broker


@pytest.fixture
def collection_env(session_factory, stub_broker, tmp_path):
    settings = make_test_settings(tmp_path)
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
    try:
        yield {
            "runtime": runtime,
            "adapter": adapter,
            "settings": settings,
        }
    finally:
        collection_service.reset_runtime()


def _seed_collection_graph(db: Session) -> dict:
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

    ensure_fact_tables(db)
    init_segment_ids(sessionmaker(bind=db.get_bind(), future=True, expire_on_commit=False))
    project = MonitorProject(project_name="采集测试", status="active")
    db.add(project)
    db.flush()
    target = Brand(
        project_id=project.id,
        brand_name="目标品牌",
        brand_type="target",
        status="active",
    )
    competitor = Brand(
        project_id=project.id,
        brand_name="竞品B",
        brand_type="competitor",
        status="active",
    )
    db.add_all([target, competitor])
    db.flush()
    db.add(
        BrandAlias(
            brand_id=target.id,
            alias_name="TB",
            match_mode="exact",
            enabled=True,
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
        run_no="RUN-COLLECT",
        project_id=project.id,
        prompt_set_id=prompt_set.id,
        prompt_set_version="v1",
        platform_codes=["qwen"],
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
        "project_id": project.id,
        "run_id": run.id,
        "observation_id": observation.id,
        "target_brand_id": target.id,
        "competitor_brand_id": competitor.id,
    }


def test_enqueue_happens_after_commit(collection_env, session_factory, monkeypatch):
    with session_factory() as db:
        seeded = _seed_collection_graph(db)

    observed: list[tuple[int, int]] = []
    original_send = collect_observation.send

    def spy_send(observation_id: int, fact_schema_version: int):
        observed.append((observation_id, fact_schema_version))
        return original_send(observation_id, fact_schema_version)

    monkeypatch.setattr(collect_observation, "send", spy_send)

    enqueued = collection_service.enqueue_run_observations(seeded["run_id"])
    assert enqueued == 1
    assert observed == [(seeded["observation_id"], 1)]


def test_enqueue_accepts_external_db_session(collection_env, session_factory, monkeypatch):
    from app.geo_monitoring.observation_models import Observation

    sends: list[tuple[int, int]] = []
    original_send = collect_observation.send

    def spy_send(observation_id: int, fact_schema_version: int):
        sends.append((observation_id, fact_schema_version))
        return original_send(observation_id, fact_schema_version)

    monkeypatch.setattr(collect_observation, "send", spy_send)

    with session_factory() as db:
        seeded = _seed_collection_graph(db)
        count = collection_service.enqueue_run_observations(seeded["run_id"], db=db)
        observation = db.get(Observation, seeded["observation_id"])

    assert count == 1
    assert observation.status == "pending"
    assert sends == [(seeded["observation_id"], 1)]


def test_success_aggregates_run_without_detail_api(collection_env, session_factory):
    with session_factory() as db:
        seeded = _seed_collection_graph(db)
        run = db.get(MonitorRun, seeded["run_id"])
        run.status = "collecting"
        run.collection_status = "running"
        db.commit()

    dispatch_observation(seeded["observation_id"])

    with session_factory() as db:
        run = db.get(MonitorRun, seeded["run_id"])
        assert run.status == "completed"
        assert run.collection_status == "completed"
        assert run.succeeded_tasks == 1
        assert run.valid_answer_count == 1
        assert run.finished_at is not None


def test_terminal_failure_aggregates_run_without_detail_api(collection_env, session_factory):
    from app.geo_monitoring.observation_models import CollectionAttempt, Observation

    adapter = collection_env["adapter"]
    adapter.fail_with = AdapterError(
        "invalid request",
        category=ErrorCategory.INVALID_REQUEST,
    )

    with session_factory() as db:
        seeded = _seed_collection_graph(db)
        run = db.get(MonitorRun, seeded["run_id"])
        run.status = "collecting"
        run.collection_status = "running"
        db.commit()

    dispatch_observation(seeded["observation_id"])

    with session_factory() as db:
        run = db.get(MonitorRun, seeded["run_id"])
        assert run.status == "failed"
        assert run.collection_status == "failed"
        assert run.failed_tasks == 1
        assert run.error_summary is not None

        observation = db.get(Observation, seeded["observation_id"])
        assert observation.status == "failed"
        attempt = db.execute(
            select(CollectionAttempt).where(
                CollectionAttempt.observation_id == observation.id
            )
        ).scalars().one()
        assert attempt.provider_status == "failed"
        assert attempt.error_code == ErrorCategory.INVALID_REQUEST.value


def test_duplicate_message_is_idempotent(collection_env, session_factory):
    from app.geo_monitoring.observation_models import Observation, ObservationCitation

    with session_factory() as db:
        seeded = _seed_collection_graph(db)

    dispatch_observation(seeded["observation_id"])
    dispatch_observation(seeded["observation_id"])

    with session_factory() as db:
        observation = db.get(Observation, seeded["observation_id"])
        assert observation.status == "success"
        assert observation.normalized_text == "推荐目标品牌和竞品B。"
        citations = db.execute(
            select(ObservationCitation).where(
                ObservationCitation.observation_id == observation.id
            )
        ).scalars().all()
        assert len(citations) == 1


def test_cancelled_run_skips_external_api(collection_env, session_factory):
    from app.geo_monitoring.observation_models import Observation

    adapter = collection_env["adapter"]

    with session_factory() as db:
        seeded = _seed_collection_graph(db)
        run = db.get(MonitorRun, seeded["run_id"])
        run.status = "cancelled"
        db.commit()

    dispatch_observation(seeded["observation_id"])

    with session_factory() as db:
        observation = db.get(Observation, seeded["observation_id"])
        assert observation.status == "cancelled"
        assert len(adapter.calls) == 0


def test_cancelled_observation_skips_external_api(collection_env, session_factory):
    from app.geo_monitoring.observation_models import Observation

    adapter = collection_env["adapter"]

    with session_factory() as db:
        seeded = _seed_collection_graph(db)
        observation = db.get(Observation, seeded["observation_id"])
        observation.status = "cancelled"
        db.commit()

    dispatch_observation(seeded["observation_id"])

    with session_factory() as db:
        observation = db.get(Observation, seeded["observation_id"])
        assert observation.status == "cancelled"
        assert len(adapter.calls) == 0


def test_worker_crash_recovery_reclaims_stale_running(collection_env, session_factory):
    from app.core.id_generator_runtime import next_segment_id
    from app.geo_monitoring.observation_models import (
        CollectionAttempt,
        Observation,
    )

    adapter = collection_env["adapter"]
    stale = datetime.now(timezone.utc) - timedelta(seconds=30)

    with session_factory() as db:
        seeded = _seed_collection_graph(db)
        observation = db.get(Observation, seeded["observation_id"])
        observation.status = "running"
        db.flush()
        db.add(
            CollectionAttempt(
                id=next_segment_id(),
                observation_id=observation.id,
                attempt_no=1,
                provider_status="running",
                started_at=stale,
            )
        )
        db.commit()

    dispatch_observation(seeded["observation_id"])

    with session_factory() as db:
        observation = db.get(Observation, seeded["observation_id"])
        assert observation.status == "success"
        assert len(adapter.calls) == 1


def test_observation_success_persists_normalized_citations(collection_env, session_factory):
    from app.geo_monitoring.observation_models import Observation, ObservationCitation

    with session_factory() as db:
        seeded = _seed_collection_graph(db)

    dispatch_observation(seeded["observation_id"])

    with session_factory() as db:
        observation = db.get(Observation, seeded["observation_id"])
        assert observation.normalized_text == "推荐目标品牌和竞品B。"
        citation = db.execute(
            select(ObservationCitation).where(
                ObservationCitation.observation_id == observation.id
            )
        ).scalars().one()
        assert citation.url == "https://example.com/path"
        assert citation.domain == "example.com"


def test_observation_actor_message_carries_entity_and_version():
    message = collect_observation.message(42, 1)
    assert message.args == (42, 1)
    assert message.kwargs == {}


def test_provider_batch_reenqueue_uses_configured_poll_delay(collection_env, monkeypatch):
    async def fake_execute_provider_batch(batch_id: int):
        assert batch_id == 99
        return collection_service.ProviderBatchExecutionResult(
            should_retry=True,
            retry_delay_seconds=8,
        )

    delayed: list[tuple[tuple[int, ...], int | None]] = []

    def fake_send_with_options(*, args=(), kwargs=None, delay=None, **options):
        delayed.append((args, delay))

    monkeypatch.setattr(
        collection_service, "execute_provider_batch", fake_execute_provider_batch
    )
    monkeypatch.setattr(
        collect_provider_batch, "send_with_options", fake_send_with_options
    )

    collect_provider_batch.fn(99)

    assert delayed == [((99,), 8000)]
