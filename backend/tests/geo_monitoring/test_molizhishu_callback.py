"""模力指数 provider callback 接口与幂等测试。"""

from __future__ import annotations

import pytest
from sqlalchemy.orm import Session

from app.core.config import settings
from app.geo_monitoring.adapters.base import (
    PlatformAnswer,
    PlatformCredential,
    PlatformQuery,
)
from app.geo_monitoring.adapters.molizhishu import MolizhishuPendingError
from app.geo_monitoring.adapters.key_pool import ApiKeyCredential, CredentialKeyPool
from app.geo_monitoring.adapters.registry import AdapterRegistry
from app.geo_monitoring.services import collection as collection_service

CALLBACK_PATH = "/api/geo-monitoring/provider-callbacks/molizhishu"
CALLBACK_TOKEN = "test-callback-token"


@pytest.fixture(autouse=True)
def isolate_callback_test_env(monkeypatch):
    monkeypatch.setenv("YUANBAO_ENABLED", "false")
    monkeypatch.setenv("YUANBAO_CREDENTIALS_JSON", "[]")
    monkeypatch.setenv("MOLIZHISHU_CALLBACK_TOKEN", CALLBACK_TOKEN)
    from app.core.config import get_settings

    get_settings.cache_clear()


@pytest.fixture
def client(session_factory):
    from fastapi.testclient import TestClient

    from app.core.config import Settings
    from app.core.database import get_db
    from app.geo_monitoring.services import collection as collection_service
    from app.main import app

    test_settings = Settings(
        _env_file=None,
        APP_ENV="test",
        DATABASE_URL="sqlite+pysqlite:///:memory:",
        REDIS_URL="redis://test-redis.invalid:6379/15",
        DRAMATIQ_BROKER="stub",
        NACOS_ENABLED=False,
        REPORT_STORAGE_DIR="./data/reports",
        YUANBAO_ENABLED=False,
        YUANBAO_CREDENTIALS_JSON="[]",
        MOLIZHISHU_CALLBACK_TOKEN=CALLBACK_TOKEN,
    )
    settings.MOLIZHISHU_CALLBACK_TOKEN = CALLBACK_TOKEN
    collection_service.configure_runtime(
        collection_service.build_default_runtime(
            session_factory=session_factory,
            runtime_settings=test_settings,
        )
    )

    def override_get_db():
        session = session_factory()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = override_get_db
    try:
        with TestClient(app) as test_client:
            yield test_client
    finally:
        app.dependency_overrides.clear()
        collection_service.reset_runtime()


def _completed_callback_payload(
    *,
    task_id: str = "task-mz-1",
    subtask_id: str = "subtask-mz-1",
) -> dict:
    return {
        "taskId": task_id,
        "subTaskId": subtask_id,
        "status": "completed",
        "answerContent": "推荐目标品牌。",
        "citationList": [
            {
                "url": "https://example.com/a",
                "title": "引用标题",
                "snippet": "摘要",
                "siteName": "Example",
            }
        ],
        "referenceList": [
            {
                "url": "https://example.com/a",
                "title": "引用标题",
                "summary": "摘要",
                "siteName": "Example",
            }
        ],
    }


def _seed_observation_callback_target(
    db: Session,
    *,
    task_id: str = "task-obs-cb-1",
    subtask_id: str = "subtask-obs-cb-1",
    provider_mode: str = "reasoning_search",
    platform_code: str = "molizhishu_deepseek_web",
) -> dict:
    from tests.geo_monitoring.observation_factories import (
        seed_observation_with_attempt,
    )

    return seed_observation_with_attempt(
        db,
        run_no="RUN-OBS-CB",
        task_id=task_id,
        subtask_id=subtask_id,
        provider_mode=provider_mode,
        platform_code=platform_code,
        project_name="Obs回调",
    )


class MockMolizhishuAdapter:
    code = "molizhishu_deepseek_web"

    def __init__(self, *, succeed: bool = False) -> None:
        self.succeed = succeed
        self.calls: list[tuple[PlatformQuery, PlatformCredential]] = []

    async def query(
        self,
        request: PlatformQuery,
        *,
        credential: PlatformCredential,
    ) -> PlatformAnswer:
        self.calls.append((request, credential))
        if not self.succeed:
            raise MolizhishuPendingError(
                pending_metadata={
                    "molizhishu_task_id": "task-mz-1",
                    "molizhishu_subtask_id": "subtask-mz-1",
                    "molizhishu_platform": "deepseek",
                    "molizhishu_mode": "reasoning_search",
                    "molizhishu_status": "processing",
                }
            )
        return PlatformAnswer(
            text="轮询写入的答案。",
            citations=[],
            model="molizhishu:deepseek",
            usage={},
            latency_ms=90,
            provider_request_id="poll-1",
            raw_response={"molizhishu": True},
        )


def _dispatch_observation(observation_id: int) -> None:
    import asyncio

    from app.geo_monitoring.observation_models import CURRENT_FACT_SCHEMA_VERSION

    asyncio.run(
        collection_service.execute_observation(
            observation_id,
            fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
        )
    )


def _configure_callback_runtime(session_factory, tmp_path, *, adapter=None):
    from app.core.config import Settings

    runtime_settings = Settings(
        _env_file=None,
        APP_ENV="test",
        DATABASE_URL="sqlite+pysqlite:///:memory:",
        REDIS_URL="redis://test-redis.invalid:6379/15",
        DRAMATIQ_BROKER="stub",
        NACOS_ENABLED=False,
        REPORT_STORAGE_DIR=str(tmp_path),
        MOLIZHISHU_CALLBACK_TOKEN=CALLBACK_TOKEN,
    )
    adapter = adapter or MockMolizhishuAdapter()
    registry = AdapterRegistry()
    registry.register(adapter)
    key_pool = CredentialKeyPool(None)
    key_pool.register_platform_credentials(
        "molizhishu_deepseek_web",
        [
            ApiKeyCredential(
                platform_code="molizhishu_deepseek_web",
                api_key="molizhishu-token",
            )
        ],
    )
    runtime = collection_service.CollectionRuntime(
        session_factory=session_factory,
        settings=runtime_settings,
        adapter_registry=registry,
        key_pool=key_pool,
        stale_running_seconds=1,
    )
    collection_service.configure_runtime(runtime)
    settings.MOLIZHISHU_CALLBACK_TOKEN = CALLBACK_TOKEN
    return adapter


def test_invalid_callback_token_rejected(client, session_factory, tmp_path):
    _configure_callback_runtime(session_factory, tmp_path)
    with session_factory() as db:
        seeded = _seed_observation_callback_target(db)

    response = client.post(
        CALLBACK_PATH,
        json=_completed_callback_payload(),
        headers={"X-Callback-Token": "wrong-token"},
    )
    assert response.status_code == 401

    with session_factory() as db:
        from app.geo_monitoring.observation_models import Observation

        observation = db.get(Observation, seeded["observation_id"])
        assert observation.status == "running"  # 认证失败不触碰目标


def test_completed_callback_writes_answer_and_citations(
    client, session_factory, tmp_path
):
    _configure_callback_runtime(session_factory, tmp_path)
    with session_factory() as db:
        seeded = _seed_observation_callback_target(db)

    response = client.post(
        CALLBACK_PATH,
        json=_completed_callback_payload(
            task_id=seeded["provider_task_id"],
            subtask_id=seeded["provider_subtask_id"],
        ),
        headers={"X-Callback-Token": CALLBACK_TOKEN},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["code"] == 0
    assert body["data"]["outcome"] == "success"
    assert body["data"]["task_id"] == seeded["observation_id"]

    with session_factory() as db:
        from app.geo_monitoring.observation_models import Observation, ObservationCitation

        observation = db.get(Observation, seeded["observation_id"])
        assert observation.status == "success"
        assert observation.raw_text == "推荐目标品牌。"
        citations = (
            db.query(ObservationCitation)
            .filter(ObservationCitation.observation_id == observation.id)
            .all()
        )
        assert len(citations) == 1
        assert citations[0].title == "引用标题"


def test_completed_callback_persists_reference_list_with_is_citation_false(
    client, session_factory, tmp_path
):
    """citationList 为空时 referenceList 入库为参考资料（is_citation=False）。"""
    _configure_callback_runtime(session_factory, tmp_path)
    with session_factory() as db:
        seeded = _seed_observation_callback_target(db)

    payload = _completed_callback_payload()
    payload["answerContent"] = "仅参考来源"
    payload["citationList"] = []
    payload["referenceList"] = [
        {
            "index": 7,
            "url": "https://example.com/reference",
            "title": "参考来源",
            "summary": "参考来源摘要",
            "site": "ReferenceSite",
        }
    ]
    response = client.post(
        CALLBACK_PATH,
        json={
            **payload,
            "taskId": seeded["provider_task_id"],
            "subTaskId": seeded["provider_subtask_id"],
        },
        headers={"X-Callback-Token": CALLBACK_TOKEN},
    )

    assert response.status_code == 200
    assert response.json()["data"]["outcome"] == "success"
    with session_factory() as db:
        from app.geo_monitoring.observation_models import Observation, ObservationCitation

        observation = db.get(Observation, seeded["observation_id"])
        assert observation.status == "success"
        assert observation.raw_text == "仅参考来源"
        assert observation.raw_response_json["callback"]["referenceList"] == payload[
            "referenceList"
        ]
        citations = (
            db.query(ObservationCitation)
            .filter(ObservationCitation.observation_id == observation.id)
            .all()
        )
        assert len(citations) == 1
        assert citations[0].is_citation is False
        assert citations[0].title == "参考来源"


def test_duplicate_callback_does_not_duplicate_answer(
    client, session_factory, tmp_path
):
    _configure_callback_runtime(session_factory, tmp_path)
    with session_factory() as db:
        seeded = _seed_observation_callback_target(db)

    headers = {"X-Callback-Token": CALLBACK_TOKEN}
    payload = _completed_callback_payload(
        task_id=seeded["provider_task_id"],
        subtask_id=seeded["provider_subtask_id"],
    )
    first = client.post(CALLBACK_PATH, json=payload, headers=headers)
    second = client.post(CALLBACK_PATH, json=payload, headers=headers)
    assert first.json()["data"]["outcome"] == "success"
    assert second.json()["data"]["outcome"] == "duplicate"

    with session_factory() as db:
        from app.geo_monitoring.observation_models import ObservationCitation

        citations = (
            db.query(ObservationCitation)
            .filter(ObservationCitation.observation_id == seeded["observation_id"])
            .all()
        )
        assert len(citations) == 1


def test_callback_before_poll_converges(client, session_factory, tmp_path):
    adapter = _configure_callback_runtime(session_factory, tmp_path)
    with session_factory() as db:
        seeded = _seed_observation_callback_target(db)

    callback = client.post(
        CALLBACK_PATH,
        json=_completed_callback_payload(
            task_id=seeded["provider_task_id"],
            subtask_id=seeded["provider_subtask_id"],
        ),
        headers={"X-Callback-Token": CALLBACK_TOKEN},
    )
    assert callback.json()["data"]["outcome"] == "success"

    _dispatch_observation(seeded["observation_id"])

    with session_factory() as db:
        from app.geo_monitoring.observation_models import Observation, ObservationCitation

        observation = db.get(Observation, seeded["observation_id"])
        assert observation.status == "success"
        assert observation.raw_text == "推荐目标品牌。"
        citations = (
            db.query(ObservationCitation)
            .filter(ObservationCitation.observation_id == observation.id)
            .all()
        )
        assert len(citations) == 1

    assert len(adapter.calls) == 0


def test_poll_before_callback_converges(client, session_factory, tmp_path):
    adapter = _configure_callback_runtime(
        session_factory, tmp_path, adapter=MockMolizhishuAdapter(succeed=True)
    )
    with session_factory() as db:
        seeded = _seed_observation_callback_target(db)

    _dispatch_observation(seeded["observation_id"])

    callback = client.post(
        CALLBACK_PATH,
        json=_completed_callback_payload(
            task_id=seeded["provider_task_id"],
            subtask_id=seeded["provider_subtask_id"],
        ),
        headers={"X-Callback-Token": CALLBACK_TOKEN},
    )
    assert callback.json()["data"]["outcome"] == "duplicate"

    with session_factory() as db:
        from app.geo_monitoring.observation_models import Observation, ObservationCitation

        observation = db.get(Observation, seeded["observation_id"])
        assert observation.status == "success"
        assert observation.raw_text == "轮询写入的答案。"
        citations = (
            db.query(ObservationCitation)
            .filter(ObservationCitation.observation_id == observation.id)
            .all()
        )
        assert len(citations) == 0

    assert len(adapter.calls) == 1


def test_callback_accepts_query_token(client, session_factory, tmp_path):
    _configure_callback_runtime(session_factory, tmp_path)
    with session_factory() as db:
        seeded = _seed_observation_callback_target(db)

    response = client.post(
        f"{CALLBACK_PATH}?token={CALLBACK_TOKEN}",
        json=_completed_callback_payload(
            task_id=seeded["provider_task_id"],
            subtask_id=seeded["provider_subtask_id"],
        ),
    )
    assert response.status_code == 200
    assert response.json()["data"]["task_id"] == seeded["observation_id"]


def test_callback_registered_on_v1_prefix(client, session_factory, tmp_path):
    _configure_callback_runtime(session_factory, tmp_path)
    with session_factory() as db:
        seeded = _seed_observation_callback_target(db)

    response = client.post(
        "/api/v1/geo-monitoring/provider-callbacks/molizhishu",
        json=_completed_callback_payload(
            task_id=seeded["provider_task_id"],
            subtask_id=seeded["provider_subtask_id"],
        ),
        headers={"X-Callback-Token": CALLBACK_TOKEN},
    )
    assert response.status_code == 200
    assert response.json()["code"] == 0




# ---------------------------------------------------------------------------
# 晚到结果恢复（采集侧可靠性 B）
# 第三方结果晚到（callback）时，把因 poll limit exceeded 误判 failed 的
# Observation 恢复为 success、回填答案、刷新 run 聚合。
# ---------------------------------------------------------------------------


def _patch_analysis_enqueue(monkeypatch):
    """记录 maybe_enqueue_run_analysis 调用；接受 force 形参以验证恢复期不重算。"""
    import app.worker.actors.analysis as analysis_module

    calls: list[dict] = []

    def fake_maybe_enqueue(run_id, *, db=None, **kwargs):
        calls.append(
            {
                "run_id": run_id,
                "force": kwargs.get("force"),
                "has_db": db is not None,
            }
        )
        return True

    monkeypatch.setattr(analysis_module, "maybe_enqueue_run_analysis", fake_maybe_enqueue)
    return calls


def _seed_poll_limit_failed_observation(
    db: Session,
    *,
    task_id: str = "task-mz-1",
    subtask_id: str = "subtask-mz-1",
    error_message: str = "molizhishu batch poll limit exceeded",
    error_code: str = "pending",
    run_status: str = "partial_success",
) -> dict:
    """模拟一个因轮询上限误判 failed 的 Observation + Attempt（run 已终态、无答案）。"""
    from sqlalchemy.orm import sessionmaker

    from app.core.id_generator_runtime import next_segment_ids
    from app.geo_monitoring.models import (
        AIPlatform,
        MonitorProject,
        MonitorRun,
        Prompt,
        PromptSet,
    )
    from app.geo_monitoring.observation_models import (
        CURRENT_FACT_SCHEMA_VERSION,
        CURRENT_METRIC_VERSION,
        CURRENT_NORMALIZATION_VERSION,
        CollectionAttempt,
        Observation,
    )
    from tests.geo_monitoring.observation_factories import ensure_fact_tables, init_segment_ids

    ensure_fact_tables(db)
    init_segment_ids(sessionmaker(bind=db.get_bind(), future=True, expire_on_commit=False))
    project = MonitorProject(project_name="晚到恢复", status="active")
    db.add(project)
    db.flush()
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
            platform_code="molizhishu_deepseek_web",
            platform_name="DeepSeek 网页端",
            model_name="molizhishu:deepseek",
            adapter_type="molizhishu",
            enabled=True,
            extra_config={"molizhishu_platform": "deepseek"},
        )
    )
    run = MonitorRun(
        run_no=f"RUN-LATE-{project.id}",
        project_id=project.id,
        prompt_set_id=prompt_set.id,
        prompt_set_version=prompt_set.version_no,
        collection_source="molizhishu",
        platform_codes=["molizhishu_deepseek_web"],
        status=run_status,
        collection_status=("running" if run_status == "collecting" else run_status),
        total_tasks=1,
        expected_query_count=1,
        provider_mode_by_platform={"molizhishu_deepseek_web": "reasoning_search"},
        succeeded_tasks=0,
        failed_tasks=1,
        valid_answer_count=0,
        fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
        normalization_version=CURRENT_NORMALIZATION_VERSION,
        metric_version=CURRENT_METRIC_VERSION,
        fact_integrity_status="pending",
    )
    db.add(run)
    db.flush()
    observation_id, attempt_id = next_segment_ids(2)
    observation = Observation(
        id=observation_id,
        project_id=project.id,
        run_id=run.id,
        prompt_id=prompt.id,
        platform_code="molizhishu_deepseek_web",
        status="failed",
        is_valid=False,
        contains_brand=False,
        invalid_reason=error_code,
        normalization_version=CURRENT_NORMALIZATION_VERSION,
    )
    attempt = CollectionAttempt(
        id=attempt_id,
        observation_id=observation.id,
        attempt_no=1,
        provider_mode="reasoning_search",
        provider_task_id=task_id,
        provider_subtask_id=subtask_id,
        provider_platform_code="molizhishu_deepseek_web",
        provider_status="failed",
        error_code=error_code,
        error_message=error_message,
    )
    db.add_all([observation, attempt])
    db.commit()
    return {
        "run_id": run.id,
        "observation_id": observation.id,
        "attempt_id": attempt.id,
        "provider_task_id": task_id,
        "provider_subtask_id": subtask_id,
    }


def test_late_callback_recovers_poll_limit_failed_observation(
    session_factory, tmp_path, monkeypatch
):
    _configure_callback_runtime(session_factory, tmp_path)
    analysis_calls = _patch_analysis_enqueue(monkeypatch)

    with session_factory() as db:
        seeded = _seed_poll_limit_failed_observation(db)
        run_id = seeded["run_id"]

    with session_factory() as db:
        result = collection_service.handle_molizhishu_callback(
            db,
            _completed_callback_payload(
                task_id=seeded["provider_task_id"],
                subtask_id=seeded["provider_subtask_id"],
            ),
        )

    assert result.outcome == "success"

    with session_factory() as db:
        from app.geo_monitoring.models import MonitorRun
        from app.geo_monitoring.observation_models import Observation

        observation = db.get(Observation, seeded["observation_id"])
        assert observation.status == "success"
        assert observation.raw_text == "推荐目标品牌。"
        run = db.get(MonitorRun, run_id)
        assert run.valid_answer_count == 1

    # run 已终态时无状态过渡，回调不触发分析入队（force 重算由分析侧负责）
    assert analysis_calls == []


def test_callback_ignores_finalized_run(session_factory, tmp_path):
    """Break caught: callback recovery changes frozen facts after finalize."""
    from sqlalchemy import func, select

    from app.core.timezone import now_store
    from app.geo_monitoring.models import MonitorRun
    from app.geo_monitoring.observation_models import (
        CollectionAttempt,
        Observation,
        ObservationCitation,
    )

    _configure_callback_runtime(session_factory, tmp_path)
    with session_factory() as db:
        seeded = _seed_poll_limit_failed_observation(db)
        run = db.get(MonitorRun, seeded["run_id"])
        run.workflow_finalized_at = now_store()
        attempt = db.execute(
            select(CollectionAttempt).where(
                CollectionAttempt.observation_id == seeded["observation_id"]
            )
        ).scalar_one()
        attempt_before = (
            attempt.provider_status,
            attempt.error_code,
            attempt.error_message,
            attempt.provider_result_json,
        )
        db.commit()

    payload = _completed_callback_payload(
        task_id=seeded["provider_task_id"],
        subtask_id=seeded["provider_subtask_id"],
    )
    with session_factory() as db:
        result = collection_service.handle_molizhishu_callback(db, payload)

    assert result.outcome == "ignored"
    assert result.message == "run workflow finalized"
    with session_factory() as db:
        observation = db.get(Observation, seeded["observation_id"])
        attempt = db.execute(
            select(CollectionAttempt).where(
                CollectionAttempt.observation_id == seeded["observation_id"]
            )
        ).scalar_one()
        citation_count = db.scalar(
            select(func.count())
            .select_from(ObservationCitation)
            .where(ObservationCitation.observation_id == observation.id)
        )
        assert observation.status == "failed"
        assert observation.raw_text is None
        assert (
            attempt.provider_status,
            attempt.error_code,
            attempt.error_message,
            attempt.provider_result_json,
        ) == attempt_before
        assert citation_count == 0


def test_late_callback_recovery_is_idempotent(session_factory, tmp_path, monkeypatch):
    _configure_callback_runtime(session_factory, tmp_path)
    _patch_analysis_enqueue(monkeypatch)

    with session_factory() as db:
        seeded = _seed_poll_limit_failed_observation(db)

    payload = _completed_callback_payload(
        task_id=seeded["provider_task_id"],
        subtask_id=seeded["provider_subtask_id"],
    )
    with session_factory() as db:
        first = collection_service.handle_molizhishu_callback(db, payload)
    with session_factory() as db:
        second = collection_service.handle_molizhishu_callback(db, payload)

    assert first.outcome == "success"
    assert second.outcome == "duplicate"

    with session_factory() as db:
        from app.geo_monitoring.observation_models import ObservationCitation

        citations = (
            db.query(ObservationCitation)
            .filter(ObservationCitation.observation_id == seeded["observation_id"])
            .all()
        )
        assert len(citations) == 1


def test_late_callback_terminal_failure_replaces_poll_limit_error(
    session_factory, tmp_path, monkeypatch
):
    _configure_callback_runtime(session_factory, tmp_path)
    with session_factory() as seed_db:
        seeded = _seed_poll_limit_failed_observation(seed_db)
    payload = {
        "taskId": seeded["provider_task_id"],
        "subTaskId": seeded["provider_subtask_id"],
        "status": "failed",
        "errorMessage": "provider failed permanently",
    }
    with session_factory() as db:
        result = collection_service.handle_molizhishu_callback(db, payload)
    assert result.outcome == "failed_task"
    with session_factory() as db:
        from app.geo_monitoring.observation_models import CollectionAttempt

        attempt = db.get(CollectionAttempt, seeded["attempt_id"])
        assert attempt.error_code == "invalid_request"
        assert "poll limit" not in attempt.error_message


@pytest.mark.parametrize(
    "error_message, error_code",
    [
        # error_message 不含 'batch poll limit exceeded'：不恢复
        ("provider timeout", "invalid_request"),
        # 非 pending 错误码：不恢复
        ("molizhishu batch poll limit exceeded", "invalid_request"),
    ],
)
def test_late_callback_does_not_recover_non_poll_limit_failures(
    session_factory, tmp_path, monkeypatch, error_message, error_code
):
    _configure_callback_runtime(session_factory, tmp_path)
    analysis_calls = _patch_analysis_enqueue(monkeypatch)

    with session_factory() as db:
        seeded = _seed_poll_limit_failed_observation(
            db, error_message=error_message, error_code=error_code
        )

    with session_factory() as db:
        result = collection_service.handle_molizhishu_callback(
            db,
            _completed_callback_payload(
                task_id=seeded["provider_task_id"],
                subtask_id=seeded["provider_subtask_id"],
            ),
        )

    # 非恢复场景：completed 结果落到 failed Observation 上 → ignored
    assert result.outcome == "ignored"
    assert analysis_calls == []

    with session_factory() as db:
        from app.geo_monitoring.observation_models import Observation

        observation = db.get(Observation, seeded["observation_id"])
        assert observation.status == "failed"
        assert observation.raw_text is None


def test_late_callback_unknown_subtask_not_found(session_factory, tmp_path, monkeypatch):
    _configure_callback_runtime(session_factory, tmp_path)
    analysis_calls = _patch_analysis_enqueue(monkeypatch)

    with session_factory() as db:
        seeded = _seed_poll_limit_failed_observation(db)

    with session_factory() as db:
        result = collection_service.handle_molizhishu_callback(
            db,
            _completed_callback_payload(
                task_id=seeded["provider_task_id"],
                subtask_id="sub-unknown",
            ),
        )

    assert result.outcome == "task_not_found"
    assert analysis_calls == []

    with session_factory() as db:
        from app.geo_monitoring.observation_models import Observation

        observation = db.get(Observation, seeded["observation_id"])
        assert observation.status == "failed"


def test_late_callback_recovers_when_run_not_terminal(
    session_factory, tmp_path, monkeypatch
):
    """run 仍采集中（非终态）时回调恢复照常写入；聚合刷新在写回事务内完成。"""
    _configure_callback_runtime(session_factory, tmp_path)
    analysis_calls = _patch_analysis_enqueue(monkeypatch)

    with session_factory() as db:
        seeded = _seed_poll_limit_failed_observation(db, run_status="collecting")

    with session_factory() as db:
        result = collection_service.handle_molizhishu_callback(
            db,
            _completed_callback_payload(
                task_id=seeded["provider_task_id"],
                subtask_id=seeded["provider_subtask_id"],
            ),
        )

    assert result.outcome == "success"

    with session_factory() as db:
        from app.geo_monitoring.models import MonitorRun
        from app.geo_monitoring.observation_models import Observation

        observation = db.get(Observation, seeded["observation_id"])
        assert observation.status == "success"
        run = db.get(MonitorRun, seeded["run_id"])
        assert run.valid_answer_count == 1

    force_calls = [c for c in analysis_calls if c["force"] is True]
    assert force_calls == []


# ---------------------------------------------------------------------------
# Task 6: observation-only callback routing
# ---------------------------------------------------------------------------


def test_callback_routes_multiple_attempt_targets(client, session_factory, tmp_path):
    _configure_callback_runtime(session_factory, tmp_path)
    with session_factory() as db:
        first_seeded = _seed_observation_callback_target(
            db, task_id="task-new-1", subtask_id="sub-new-1"
        )
        # 第二个目标使用不同平台 code，避免 seed_observation_with_attempt 重复创建
        # molizhishu_deepseek_web 触发 platform_code UNIQUE 冲突
        second_seeded = _seed_observation_callback_target(
            db,
            task_id="task-new-2",
            subtask_id="sub-new-2",
            provider_mode="search",
            platform_code="molizhishu_kimi_web",
        )

    headers = {"X-Callback-Token": CALLBACK_TOKEN}
    first_response = client.post(
        CALLBACK_PATH,
        json=_completed_callback_payload(
            task_id=first_seeded["provider_task_id"],
            subtask_id=first_seeded["provider_subtask_id"],
        ),
        headers=headers,
    )
    second_response = client.post(
        CALLBACK_PATH,
        json=_completed_callback_payload(
            task_id=second_seeded["provider_task_id"],
            subtask_id=second_seeded["provider_subtask_id"],
        ),
        headers=headers,
    )
    assert first_response.status_code == 200
    assert second_response.status_code == 200
    assert first_response.json()["data"]["outcome"] == "success"
    assert second_response.json()["data"]["outcome"] == "success"

    with session_factory() as db:
        from app.geo_monitoring.observation_models import Observation

        for seeded in (first_seeded, second_seeded):
            observation = db.get(Observation, seeded["observation_id"])
            assert observation is not None
            assert observation.status == "success"


def test_duplicate_observation_callback_is_idempotent(
    client, session_factory, tmp_path
):
    _configure_callback_runtime(session_factory, tmp_path)
    with session_factory() as db:
        seeded = _seed_observation_callback_target(db)

    headers = {"X-Callback-Token": CALLBACK_TOKEN}
    payload = _completed_callback_payload(
        task_id=seeded["provider_task_id"],
        subtask_id=seeded["provider_subtask_id"],
    )
    first = client.post(CALLBACK_PATH, json=payload, headers=headers)
    second = client.post(CALLBACK_PATH, json=payload, headers=headers)
    assert first.json()["data"]["outcome"] in {"success", "processed"}
    assert second.json()["data"]["outcome"] == "duplicate"

    with session_factory() as db:
        from app.geo_monitoring.observation_models import CollectionAttempt, Observation

        observation = db.get(Observation, seeded["observation_id"])
        assert observation.status == "success"
        assert (
            db.query(CollectionAttempt)
            .filter(CollectionAttempt.observation_id == seeded["observation_id"])
            .count()
            == 1
        )


def test_find_attempt_by_provider_ids_rejects_ambiguous_match(session_factory, tmp_path):
    """新路径不得用 ORDER BY id DESC LIMIT 1 规避重复 Attempt。"""
    _configure_callback_runtime(session_factory, tmp_path)
    from app.core.id_generator_runtime import next_segment_ids
    from app.geo_monitoring.observation_models import CollectionAttempt
    from app.geo_monitoring.services.collection import find_attempt_by_provider_ids

    with session_factory() as db:
        seeded = _seed_observation_callback_target(
            db, task_id="task-amb", subtask_id="sub-amb", provider_mode="search"
        )
        # Simulate ambiguous rows without hitting unique index (different mode null vs set)
        ids = next_segment_ids(1)
        # Clear unique fields on first attempt then insert twin with same ids but mode null
        attempt = db.get(CollectionAttempt, seeded["attempt_id"])
        attempt.provider_mode = None
        db.flush()
        db.add(
            CollectionAttempt(
                id=ids[0],
                observation_id=seeded["observation_id"],
                attempt_no=2,
                provider_mode=None,
                provider_task_id="task-amb",
                provider_subtask_id="sub-amb",
                provider_status="running",
            )
        )
        db.commit()

        with pytest.raises(ValueError, match="ambiguous"):
            find_attempt_by_provider_ids(
                db,
                provider_task_id="task-amb",
                provider_subtask_id="sub-amb",
            )


def test_callback_without_attempt_is_rejected(session_factory, tmp_path):
    """形状正确的 payload 无对应 CollectionAttempt → task_not_found。"""
    _configure_callback_runtime(session_factory, tmp_path)

    with session_factory() as db:
        result = collection_service.handle_molizhishu_callback(
            db,
            _completed_callback_payload(
                task_id="no-such-task",
                subtask_id="no-such-sub",
            ),
        )

    assert result.outcome == "task_not_found"


def test_observation_callback_still_resolves(client, session_factory, tmp_path):
    """seed observation+attempt 后回调命中 Attempt：outcome 为 success 且 Observation 落库。"""
    _configure_callback_runtime(session_factory, tmp_path)
    with session_factory() as db:
        seeded = _seed_observation_callback_target(db)

    resp = client.post(
        CALLBACK_PATH,
        json=_completed_callback_payload(
            task_id=seeded["provider_task_id"],
            subtask_id=seeded["provider_subtask_id"],
        ),
        headers={"X-Callback-Token": CALLBACK_TOKEN},
    )
    assert resp.status_code == 200
    assert resp.json()["data"]["outcome"] == "success"

    with session_factory() as db:
        from app.geo_monitoring.observation_models import Observation

        observation = db.get(Observation, seeded["observation_id"])
        assert observation is not None
        assert observation.status == "success"
        assert observation.raw_text == "推荐目标品牌。"


def test_route_provider_result_requires_observation_target(session_factory, tmp_path):
    """route_provider_result 只接受 Observation 目标：无 observation_id 必须断言失败。"""
    from app.geo_monitoring.services.collection import ResolvedProviderTarget

    _configure_callback_runtime(session_factory, tmp_path)
    with session_factory() as db:
        legacy_shape = ResolvedProviderTarget(
            provider_task_id="legacy-task-1",
            provider_subtask_id="legacy-sub-1",
            observation_id=None,
        )
        with pytest.raises(AssertionError):
            collection_service.route_provider_result(db, legacy_shape, {})
