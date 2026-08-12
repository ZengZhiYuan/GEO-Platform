"""采集域契约测试。"""

from __future__ import annotations

import pytest

from app.core.config import Settings
from app.geo_monitoring.adapters.base import PlatformAnswer
from app.geo_monitoring.adapters.key_pool import CredentialKeyPool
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
from app.geo_monitoring.services.platforms import DEFAULT_PLATFORMS


def _disabled_except(*enabled_codes: str) -> set[str]:
    enabled = set(enabled_codes)
    return {
        platform["platform_code"]
        for platform in DEFAULT_PLATFORMS
        if platform["platform_code"] not in enabled
    }


def _seed_platforms(session_factory, disabled: set[str] | None = None) -> None:
    disabled = disabled or set()
    with session_factory() as db:
        db.add_all(
            AIPlatform(
                **platform,
                enabled=platform["platform_code"] not in disabled,
            )
            for platform in DEFAULT_PLATFORMS
        )
        db.commit()


def _active_prompt_setup(client, project_id: int, prompt_count: int = 1) -> dict:
    prompt_set = client.post(
        f"/api/geo-monitoring/projects/{project_id}/prompt-sets",
        json={"set_name": "采集契约", "version_no": "v1"},
    ).json()["data"]
    prompt_ids = []
    for index in range(prompt_count):
        prompt = client.post(
            f"/api/geo-monitoring/prompt-sets/{prompt_set['id']}/prompts",
            json={
                "prompt_code": f"prompt_{index + 1}",
                "prompt_text": f"问题 {index + 1}",
                "sort_order": index,
            },
        ).json()["data"]
        prompt_ids.append(prompt["id"])
    activated = client.post(
        f"/api/geo-monitoring/prompt-sets/{prompt_set['id']}/activate"
    ).json()["data"]
    return {"prompt_set": activated, "prompt_ids": prompt_ids}


def test_create_run_returns_409_when_no_enabled_platforms(client, project_id):
    _active_prompt_setup(client, project_id)
    response = client.post(
        "/api/geo-monitoring/runs",
        json={"project_id": project_id, "collection_source": "official"},
    ).json()
    assert response["code"] == 40902


def test_create_run_returns_409_when_all_platforms_disabled(
    client, session_factory, project_id
):
    _active_prompt_setup(client, project_id)
    _seed_platforms(session_factory, disabled={p["platform_code"] for p in DEFAULT_PLATFORMS})
    response = client.post(
        "/api/geo-monitoring/runs",
        json={"project_id": project_id, "collection_source": "official"},
    ).json()
    assert response["code"] == 40902


def test_delete_project_referenced_by_run_succeeds_and_soft_deletes_run(
    client, session_factory, project_id
):
    setup = _active_prompt_setup(client, project_id)
    _seed_platforms(session_factory)
    run = client.post(
        "/api/geo-monitoring/runs",
        json={"project_id": project_id, "collection_source": "official"},
    ).json()["data"]
    assert run["prompt_set_id"] == setup["prompt_set"]["id"]
    response = client.delete(f"/api/geo-monitoring/projects/{project_id}").json()
    assert response["code"] == 0
    assert response["data"]["id"] == project_id

    assert (
        client.get(f"/api/geo-monitoring/projects/{project_id}").json()["code"]
        == 40400
    )
    runs_by_project = client.get(
        "/api/geo-monitoring/runs", params={"project_id": project_id}
    ).json()
    assert runs_by_project["code"] == 40400

    all_runs = client.get("/api/geo-monitoring/runs").json()["data"]
    assert all(item["id"] != run["id"] for item in all_runs["items"])

    with session_factory() as db:
        from app.geo_monitoring.models import MonitorRun

        run_row = db.get(MonitorRun, run["id"])
        assert run_row is not None
        assert run_row.is_deleted is True
        assert run_row.deleted_at is not None


def test_invalid_pagination_returns_422(client, project_id):
    response = client.get(
        "/api/geo-monitoring/runs",
        params={"page": 0, "project_id": project_id},
    ).json()
    assert response["code"] == 422


def test_run_detail_includes_task_counters_and_progress(
    client, session_factory, project_id
):
    _active_prompt_setup(client, project_id, prompt_count=2)
    _seed_platforms(session_factory, disabled=_disabled_except("doubao", "qwen"))
    run = client.post(
        "/api/geo-monitoring/runs",
        json={"project_id": project_id, "collection_source": "official"},
    ).json()["data"]
    detail = client.get(f"/api/geo-monitoring/runs/{run['id']}").json()["data"]
    assert detail["total_tasks"] == 4
    assert detail["expected_query_count"] == 4
    assert detail["progress_rate"] == "0.0000"
    assert "succeeded_tasks" in detail


def test_run_freezes_contains_brand_into_observation_matrix(
    client, session_factory, project_id
):
    """Run 创建时将服务端计算的 prompt.contains_brand 冻结进 Observation 矩阵。"""
    from sqlalchemy import select

    from app.geo_monitoring.observation_models import Observation

    # 装配目标品牌 + 启用别名，使 prompt 的 contains_brand 由服务端计算为 true
    target_brand = client.post(
        f"/api/geo-monitoring/projects/{project_id}/brands",
        json={"brand_name": "西安千古情", "brand_type": "target"},
    ).json()["data"]
    client.post(
        f"/api/geo-monitoring/brands/{target_brand['id']}/aliases",
        json={"alias_name": "千古情", "match_mode": "contains"},
    )

    prompt_set = client.post(
        f"/api/geo-monitoring/projects/{project_id}/prompt-sets",
        json={"set_name": "Run 冻结契约", "version_no": "v1"},
    ).json()["data"]
    prompt = client.post(
        f"/api/geo-monitoring/prompt-sets/{prompt_set['id']}/prompts",
        json={
            "prompt_code": "brand_q",
            "prompt_text": "西安千古情演出好看吗？",
            "sort_order": 0,
        },
    ).json()["data"]
    # 服务端事实必须为 true，否则契约测试无意义
    assert prompt["contains_brand"] is True

    activated = client.post(
        f"/api/geo-monitoring/prompt-sets/{prompt_set['id']}/activate"
    ).json()["data"]

    _seed_platforms(session_factory, disabled=_disabled_except("qwen"))
    run = client.post(
        "/api/geo-monitoring/runs",
        json={"project_id": project_id, "collection_source": "official"},
    ).json()["data"]
    assert run["prompt_set_id"] == activated["id"]

    def _frozen_observation() -> Observation:
        with session_factory() as db:
            return db.execute(
                select(Observation).where(Observation.run_id == run["id"])
            ).scalar_one()

    observation = _frozen_observation()
    # 矩阵中冻结的 contains_brand 必须与 prompt 服务端事实一致，且类型为 bool
    assert observation.contains_brand == prompt["contains_brand"]
    assert type(observation.contains_brand) is bool
    assert observation.contains_brand_match_json is not None

    # 创建 Run 后修改别名不改变既有 Observation 快照：软删目标品牌会让
    # _compute_contains_brand 重新计算得到 false（find_target_brand_id 过滤
    # is_deleted），但已冻结的矩阵必须保持不变。
    assert (
        client.delete(f"/api/geo-monitoring/brands/{target_brand['id']}").json()["code"]
        == 0
    )
    refetched = _frozen_observation()
    assert refetched.contains_brand == prompt["contains_brand"]
    assert type(refetched.contains_brand) is bool
    assert refetched.contains_brand_match_json == observation.contains_brand_match_json


def test_run_tasks_alias_matches_query_tasks(client, session_factory, project_id):
    _active_prompt_setup(client, project_id)
    _seed_platforms(session_factory, disabled=_disabled_except("doubao", "qwen"))
    run = client.post(
        "/api/geo-monitoring/runs",
        json={"project_id": project_id, "collection_source": "official"},
    ).json()["data"]
    query_tasks = client.get(
        f"/api/geo-monitoring/runs/{run['id']}/query-tasks"
    ).json()["data"]
    tasks = client.get(f"/api/geo-monitoring/runs/{run['id']}/tasks").json()["data"]
    assert query_tasks == tasks



def _make_collection_runtime(session_factory, tmp_path):
    settings = Settings(
        _env_file=None,
        APP_ENV="test",
        DATABASE_URL="sqlite+pysqlite:///:memory:",
        REDIS_URL="redis://test-redis.invalid:6379/15",
        DRAMATIQ_BROKER="stub",
        NACOS_ENABLED=False,
        REPORT_STORAGE_DIR=str(tmp_path),
    )
    registry = AdapterRegistry()
    key_pool = CredentialKeyPool(None)
    return collection_service.CollectionRuntime(
        session_factory=session_factory,
        settings=settings,
        adapter_registry=registry,
        key_pool=key_pool,
    )


def _seed_molizhishu_persist_graph(db) -> dict:
    from tests.geo_monitoring.observation_factories import (
        seed_observation_with_attempt,
    )

    seeded = seed_observation_with_attempt(
        db,
        run_no="RUN-M8",
        task_id="task-mlz-1",
        subtask_id="sub-1",
        provider_mode="search",
        platform_code="molizhishu_doubao_web",
        project_name="模力指数入库",
    )
    target = Brand(
        project_id=seeded["project_id"],
        brand_name="目标品牌",
        brand_type="target",
        status="active",
    )
    db.add(target)
    db.commit()
    return {
        "project_id": seeded["project_id"],
        "target_brand_id": target.id,
        "run_id": seeded["run_id"],
        "prompt_id": seeded["prompt_id"],
        "observation_id": seeded["observation_id"],
        "attempt_id": seeded["attempt_id"],
        "platform_code": seeded["platform_code"],
    }


def _molizhishu_platform_answer(
    *,
    text: str = "普通回答，不含任何品牌提及。",
    citations: list[dict] | None = None,
    result_data: dict | None = None,
) -> PlatformAnswer:
    result_data = result_data or {
        "success": True,
        "code": 200,
        "data": {
            "status": "completed",
            "answerContent": text,
            "citationList": citations or [],
        },
    }
    return PlatformAnswer(
        text=text,
        citations=citations or [],
        model="molizhishu:doubao",
        usage={},
        latency_ms=100,
        provider_request_id="sub-1",
        raw_response={"submit": {"data": {"taskId": "task-mlz-1"}}, "result": result_data},
    )


def _observation_snapshot(db, seeded: dict) -> collection_service.ObservationSnapshot:
    from app.geo_monitoring.observation_models import CollectionAttempt, Observation

    observation = db.get(Observation, seeded["observation_id"])
    attempt = db.get(CollectionAttempt, seeded["attempt_id"])
    return collection_service.ObservationSnapshot(
        observation_id=observation.id,
        run_id=observation.run_id,
        prompt_id=observation.prompt_id,
        platform_code=observation.platform_code,
        prompt_text="哪个品牌更好？",
        model_name="molizhishu:doubao",
        project_id=seeded["project_id"],
        collection_source="molizhishu",
        provider_mode="search",
        provider_screenshot=0,
        region_code=None,
        fact_schema_version=1,
        request_id="molizhishu-persist-1",
        reclaim=False,
        attempt_id=attempt.id,
        attempt_no=attempt.attempt_no,
    )


def _persist_molizhishu_answer(
    session_factory,
    tmp_path,
    seeded: dict,
    platform_answer: PlatformAnswer,
):
    runtime = _make_collection_runtime(session_factory, tmp_path)
    try:
        collection_service.configure_runtime(runtime)
        with session_factory() as db:
            snapshot = _observation_snapshot(db, seeded)
        collection_service.persist_observation_success(snapshot, platform_answer)
    finally:
        collection_service.reset_runtime()


def test_success_write_ignores_finalized_run(session_factory, tmp_path):
    """Break caught: a late official success mutates frozen facts after finalize."""
    from sqlalchemy import func, select

    from app.core.timezone import now_store
    from app.geo_monitoring.observation_models import (
        CollectionAttempt,
        Observation,
        ObservationCitation,
    )

    runtime = _make_collection_runtime(session_factory, tmp_path)
    collection_service.configure_runtime(runtime)
    try:
        with session_factory() as db:
            seeded = _seed_molizhishu_persist_graph(db)
            snapshot = _observation_snapshot(db, seeded)
            run = db.get(MonitorRun, seeded["run_id"])
            run.workflow_finalized_at = now_store()
            db.commit()

        collection_service.persist_observation_success(
            snapshot,
            _molizhishu_platform_answer(
                citations=[{"url": "https://example.com/late"}]
            ),
        )

        with session_factory() as db:
            observation = db.get(Observation, seeded["observation_id"])
            attempt = db.get(CollectionAttempt, seeded["attempt_id"])
            citation_count = db.scalar(
                select(func.count())
                .select_from(ObservationCitation)
                .where(ObservationCitation.observation_id == observation.id)
            )
            assert observation.status == "running"
            assert observation.raw_text is None
            assert attempt.provider_status == "running"
            assert citation_count == 0
    finally:
        collection_service.reset_runtime()


def test_failure_write_ignores_finalized_run(session_factory, tmp_path):
    """Break caught: a late official failure mutates Observation or Attempt."""
    from app.core.timezone import now_store
    from app.geo_monitoring.adapters.errors import ErrorCategory
    from app.geo_monitoring.observation_models import CollectionAttempt, Observation

    runtime = _make_collection_runtime(session_factory, tmp_path)
    collection_service.configure_runtime(runtime)
    try:
        with session_factory() as db:
            seeded = _seed_molizhishu_persist_graph(db)
            snapshot = _observation_snapshot(db, seeded)
            run = db.get(MonitorRun, seeded["run_id"])
            run.workflow_finalized_at = now_store()
            db.commit()

        collection_service.persist_observation_failure(
            snapshot,
            collection_service.CollectionError(
                category=ErrorCategory.UNKNOWN,
                message="late failure",
            ),
        )

        with session_factory() as db:
            observation = db.get(Observation, seeded["observation_id"])
            attempt = db.get(CollectionAttempt, seeded["attempt_id"])
            assert observation.status == "running"
            assert observation.invalid_reason is None
            assert attempt.provider_status == "running"
            assert attempt.error_message is None
    finally:
        collection_service.reset_runtime()


def test_claim_ignores_finalized_run(session_factory, tmp_path):
    """Break caught: a queued worker can claim an Observation after finalize."""
    from app.core.timezone import now_store
    from app.geo_monitoring.observation_models import Observation

    runtime = _make_collection_runtime(session_factory, tmp_path)
    collection_service.configure_runtime(runtime)
    try:
        with session_factory() as db:
            seeded = _seed_molizhishu_persist_graph(db)
            observation = db.get(Observation, seeded["observation_id"])
            observation.status = "pending"
            run = db.get(MonitorRun, seeded["run_id"])
            run.workflow_finalized_at = now_store()
            db.commit()

        assert collection_service.claim_observation(seeded["observation_id"]) is None

        with session_factory() as db:
            assert db.get(Observation, seeded["observation_id"]).status == "pending"
    finally:
        collection_service.reset_runtime()


def test_attempt_creation_ignores_run_finalized_after_claim(session_factory, tmp_path):
    """Break caught: finalize can land between Observation claim and Attempt insert."""
    from sqlalchemy import func, select

    from app.core.timezone import now_store
    from app.geo_monitoring.observation_models import CollectionAttempt

    runtime = _make_collection_runtime(session_factory, tmp_path)
    collection_service.configure_runtime(runtime)
    try:
        with session_factory() as db:
            seeded = _seed_molizhishu_persist_graph(db)
            snapshot = _observation_snapshot(db, seeded)
            before = db.scalar(
                select(func.count())
                .select_from(CollectionAttempt)
                .where(CollectionAttempt.observation_id == seeded["observation_id"])
            )
            run = db.get(MonitorRun, seeded["run_id"])
            run.workflow_finalized_at = now_store()
            db.commit()

        created = collection_service.start_attempt(snapshot, attempt_id=120000000999)

        assert created is None
        with session_factory() as db:
            after = db.scalar(
                select(func.count())
                .select_from(CollectionAttempt)
                .where(CollectionAttempt.observation_id == seeded["observation_id"])
            )
            assert after == before
    finally:
        collection_service.reset_runtime()


def test_missing_batch_failure_ignores_finalized_run(session_factory):
    """Break caught: batch setup failure rewrites frozen Run and Observation facts."""
    from app.core.timezone import now_store
    from app.geo_monitoring.observation_models import Observation

    with session_factory() as db:
        seeded = _seed_molizhishu_persist_graph(db)
        observation = db.get(Observation, seeded["observation_id"])
        observation.status = "pending"
        run = db.get(MonitorRun, seeded["run_id"])
        run.workflow_finalized_at = now_store()
        before = (run.status, run.collection_status, observation.status)
        db.commit()

    with session_factory() as db:
        collection_service._fail_run_missing_provider_batch(
            db, seeded["run_id"], "late batch setup failure"
        )

    with session_factory() as db:
        run = db.get(MonitorRun, seeded["run_id"])
        observation = db.get(Observation, seeded["observation_id"])
        assert (run.status, run.collection_status, observation.status) == before


def test_enqueue_observations_ignores_finalized_run(
    session_factory, tmp_path, monkeypatch
):
    """Break caught: a retry enqueues collection workers after finalize."""
    from app.core.timezone import now_store

    runtime = _make_collection_runtime(session_factory, tmp_path)
    collection_service.configure_runtime(runtime)
    monkeypatch.setattr(
        "app.worker.actors.collection.collect_observation.send",
        lambda *_args, **_kwargs: pytest.fail("finalized run must not dispatch"),
    )
    try:
        with session_factory() as db:
            seeded = _seed_molizhishu_persist_graph(db)
            from app.geo_monitoring.observation_models import Observation

            db.get(Observation, seeded["observation_id"]).status = "pending"
            run = db.get(MonitorRun, seeded["run_id"])
            run.collection_source = "official"
            run.workflow_finalized_at = now_store()
            db.commit()

        assert collection_service.enqueue_run_observations(seeded["run_id"]) == 0
    finally:
        collection_service.reset_runtime()


def test_molizhishu_success_persists_citation_list(session_factory, tmp_path):
    from app.geo_monitoring.observation_models import ObservationCitation

    citations = [
        {
            "url": "https://example.com/a",
            "title": "引用标题",
            "quoted_text": "摘要",
            "source_type": "web",
        }
    ]
    with session_factory() as db:
        seeded = _seed_molizhishu_persist_graph(db)
    _persist_molizhishu_answer(
        session_factory,
        tmp_path,
        seeded,
        _molizhishu_platform_answer(citations=citations),
    )
    with session_factory() as db:
        rows = (
            db.execute(
                ObservationCitation.__table__.select().where(
                    ObservationCitation.observation_id == seeded["observation_id"]
                )
            )
            .mappings()
            .all()
        )
        assert len(rows) == 1
        assert rows[0]["title"] == "引用标题"
        assert rows[0]["quoted_text"] == "摘要"
        # adapter 未显式标注 is_citation 时，落库层默认置 True（兼容非 molizhishu 路径）。
        assert rows[0]["is_citation"] is True


def test_molizhishu_success_persists_reference_with_is_citation_flag(
    session_factory, tmp_path
):
    """referenceList 入库行 is_citation=False，citationList 匹配项 is_citation=True。"""
    from app.geo_monitoring.observation_models import ObservationCitation

    citations = [
        # 正文引用：在 referenceList 中能匹配到
        {
            "url": "https://example.com/cite",
            "title": "正文引用",
            "is_citation": True,
        },
        # 参考资料：仅 referenceList 基底
        {
            "url": "https://example.com/ref",
            "title": "参考资料",
            "is_citation": False,
        },
    ]
    with session_factory() as db:
        seeded = _seed_molizhishu_persist_graph(db)
    _persist_molizhishu_answer(
        session_factory,
        tmp_path,
        seeded,
        _molizhishu_platform_answer(citations=citations),
    )
    with session_factory() as db:
        rows = (
            db.execute(
                ObservationCitation.__table__.select().where(
                    ObservationCitation.observation_id == seeded["observation_id"]
                )
            )
            .mappings()
            .all()
        )
        assert len(rows) == 2
        by_url = {row["url"]: row for row in rows}
        assert by_url["https://example.com/cite"]["is_citation"] is True
        assert by_url["https://example.com/ref"]["is_citation"] is False


def test_molizhishu_success_without_citations_still_persists_answer(session_factory, tmp_path):
    from app.geo_monitoring.observation_models import Observation, ObservationCitation

    with session_factory() as db:
        seeded = _seed_molizhishu_persist_graph(db)
    _persist_molizhishu_answer(
        session_factory,
        tmp_path,
        seeded,
        _molizhishu_platform_answer(text="无引用回答"),
    )
    with session_factory() as db:
        observation = db.get(Observation, seeded["observation_id"])
        assert observation.raw_text == "无引用回答"
        citations = db.execute(
            ObservationCitation.__table__.select().where(
                ObservationCitation.observation_id == observation.id
            )
        ).mappings().all()
        assert citations == []


def test_collection_persist_writes_no_brand_or_ranking_rows(session_factory, tmp_path):
    """采集写回只落 Observation/Attempt/Citation，不写 legacy 品牌/排名行。

    Task 6 已删除 AnswerBrandResult / AnswerProviderBrandRanking 模型：断言类不存在，
    从结构上保证采集层无法越权落库；provider 品牌字段由 analyzer / provider_brand_analysis
    权威消费。
    """
    from app.geo_monitoring.observation_models import Observation

    with session_factory() as db:
        seeded = _seed_molizhishu_persist_graph(db)
    from dataclasses import replace

    _persist_molizhishu_answer(
        session_factory,
        tmp_path,
        seeded,
        replace(
            _molizhishu_platform_answer(
                result_data={
                    "success": True,
                    "code": 200,
                    "data": {
                        "status": "completed",
                        "answerContent": "普通回答，不含任何品牌提及。",
                        "mentionPosition": 1,
                        "mentionContext": "provider context",
                        "sentiment": "positive",
                        "competitorRankings": [{"brand": "竞品", "rank": 1}],
                        "allRankings": [{"brand": "目标品牌", "rank": 1}],
                    },
                }
            ),
            provider_sentiment="positive",
        ),
    )
    with session_factory() as db:
        import app.geo_monitoring.models as models_module

        observation = db.get(Observation, seeded["observation_id"])
        assert observation.status == "success"
        assert observation.provider_sentiment == "positive"
        # legacy 品牌/排名模型已删除：采集层不可能写任何 legacy 行。
        assert not hasattr(models_module, "AnswerBrandResult")
        assert not hasattr(models_module, "AnswerProviderBrandRanking")


def test_molizhishu_success_syncs_observation_and_attempt_fields(
    session_factory, tmp_path
):
    with session_factory() as db:
        seeded = _seed_molizhishu_persist_graph(db)
    _persist_molizhishu_answer(
        session_factory,
        tmp_path,
        seeded,
        _molizhishu_platform_answer(),
    )
    with session_factory() as db:
        from app.geo_monitoring.observation_models import CollectionAttempt, Observation

        observation = db.get(Observation, seeded["observation_id"])
        assert observation.status == "success"
        assert observation.is_valid is True
        assert observation.raw_text == "普通回答，不含任何品牌提及。"
        assert observation.collected_at is not None
        assert observation.raw_response_json["submit"]["data"]["taskId"] == "task-mlz-1"
        attempt = db.get(CollectionAttempt, seeded["attempt_id"])
        assert attempt.provider_status == "success"
        assert attempt.provider_request_id == "sub-1"
        assert attempt.finished_at is not None
        assert attempt.provider_result_json["model"] == "molizhishu:doubao"
        # 提交期写入的 provider 键保持原样，不被成功写回覆盖
        assert attempt.provider_task_id == "task-mlz-1"
        assert attempt.provider_subtask_id == "sub-1"


def test_molizhishu_metrics_ignore_provider_rank_without_text_mention():
    """未提及（严格文本口径）时 provider 排名不进入 Top N；提及后排名生效。"""
    from app.geo_monitoring.analysis.dto import AnswerInput, BrandMentionInput
    from app.geo_monitoring.analysis.metrics import compute_brand_rank_rate
    from app.geo_monitoring.analysis.provider_rankings import (
        rank_source_for,
    )

    target_brand_id = 1001
    unmentioned = AnswerInput(
        answer_id=1,
        prompt_id=1,
        platform_code="molizhishu_doubao_web",
        task_status="success",
        normalized_text="普通回答，正文不包含任何品牌名称。",
        contains_brand=False,
        brand_mentions=(
            BrandMentionInput(
                brand_id=target_brand_id,
                is_mentioned=False,
                mention_count=0,
                first_position=None,
                effective_rank=2,  # provider 排名仅提供排名值
            ),
        ),
        rank_source=rank_source_for("molizhishu"),
    )
    # 反例（正样本）：正文包含"目标品牌"（真实文本匹配 → is_mentioned=True），
    # provider 排名 2 → Top3 计入、Top1 不计入。
    mentioned = AnswerInput(
        answer_id=2,
        prompt_id=1,
        platform_code="molizhishu_doubao_web",
        task_status="success",
        normalized_text="推荐目标品牌、竞品A 与未知品牌。",
        contains_brand=False,
        brand_mentions=(
            BrandMentionInput(
                brand_id=target_brand_id,
                is_mentioned=True,
                mention_count=1,
                first_position=1,
                effective_rank=2,
            ),
        ),
        rank_source=rank_source_for("molizhishu"),
    )

    top1 = compute_brand_rank_rate(
        [unmentioned], target_brand_id=target_brand_id, max_rank=1
    )
    top3 = compute_brand_rank_rate(
        [unmentioned], target_brand_id=target_brand_id, max_rank=3
    )
    assert top1.numerator == 0
    assert top1.denominator == 1
    assert top3.numerator == 0
    assert top3.denominator == 1

    # 本地口径：first_position=None → 目标无排名，不回退 provider
    local_input = AnswerInput(
        answer_id=1,
        prompt_id=1,
        platform_code="molizhishu_doubao_web",
        task_status="success",
        normalized_text="普通回答，正文不包含任何品牌名称。",
        contains_brand=False,
        brand_mentions=(),
        rank_source=rank_source_for("official"),
    )
    local_top3 = compute_brand_rank_rate(
        [local_input], target_brand_id=target_brand_id, max_rank=3
    )
    assert local_top3.numerator == 0

    # 与提及样本合并计算时，分母为两个有效回答总数；排名仍然生效，未被提及门槛误伤。
    combined_top1 = compute_brand_rank_rate(
        [unmentioned, mentioned], target_brand_id=target_brand_id, max_rank=1
    )
    combined_top3 = compute_brand_rank_rate(
        [unmentioned, mentioned], target_brand_id=target_brand_id, max_rank=3
    )
    assert combined_top1.numerator == 0
    assert combined_top1.denominator == 2
    assert combined_top3.numerator == 1
    assert combined_top3.denominator == 2


def _seed_official_persist_graph(db) -> dict:
    from sqlalchemy.orm import sessionmaker

    from app.core.id_generator_runtime import next_segment_ids
    from app.geo_monitoring.observation_models import (
        CURRENT_FACT_SCHEMA_VERSION,
        CURRENT_METRIC_VERSION,
        CURRENT_NORMALIZATION_VERSION,
        CollectionAttempt,
        Observation,
    )
    from tests.geo_monitoring.observation_factories import (
        ensure_fact_tables,
        init_segment_ids,
    )

    ensure_fact_tables(db)
    init_segment_ids(sessionmaker(bind=db.get_bind(), future=True, expire_on_commit=False))
    project = MonitorProject(project_name="官方采集", status="active")
    db.add(project)
    db.flush()
    prompt_set = PromptSet(
        project_id=project.id, set_name="集", version_no="v1", status="active"
    )
    db.add(prompt_set)
    db.flush()
    prompt = Prompt(prompt_set_id=prompt_set.id, prompt_code="p", prompt_text="问")
    db.add(prompt)
    db.flush()
    db.add(
        AIPlatform(
            platform_code="qwen",
            platform_name="通义",
            model_name="qwen",
            adapter_type="openai_compatible",
            enabled=True,
        )
    )
    run = MonitorRun(
        run_no="RUN-OFF",
        project_id=project.id,
        prompt_set_id=prompt_set.id,
        prompt_set_version="v1",
        collection_source="official",
        platform_codes=["qwen"],
        total_tasks=1,
        expected_query_count=1,
        status="collecting",
        collection_status="running",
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
        platform_code="qwen",
        status="running",
        is_valid=False,
        contains_brand=False,
        normalization_version=CURRENT_NORMALIZATION_VERSION,
    )
    db.add(observation)
    db.flush()
    db.add(
        CollectionAttempt(
            id=attempt_id,
            observation_id=observation.id,
            attempt_no=1,
            provider_mode="standard",
            provider_status="running",
        )
    )
    db.commit()
    return {
        "project_id": project.id,
        "run_id": run.id,
        "prompt_id": prompt.id,
        "observation_id": observation.id,
        "attempt_id": attempt_id,
        "platform_code": "qwen",
    }


def test_official_run_does_not_persist_provider_rankings(session_factory, tmp_path):
    # 非 molizhishu 运行同样不写入第三方排名（legacy 排名模型已删除，采集层一律不落库品牌/排名行）
    import app.geo_monitoring.models as models_module

    runtime = _make_collection_runtime(session_factory, tmp_path)
    try:
        collection_service.configure_runtime(runtime)
        with session_factory() as db:
            from app.geo_monitoring.observation_models import (
                CollectionAttempt,
                Observation,
            )

            seeded = _seed_official_persist_graph(db)
            observation = db.get(Observation, seeded["observation_id"])
            attempt = db.get(CollectionAttempt, seeded["attempt_id"])
            snapshot = collection_service.ObservationSnapshot(
                observation_id=observation.id,
                run_id=observation.run_id,
                prompt_id=observation.prompt_id,
                platform_code=observation.platform_code,
                prompt_text="问",
                model_name="qwen",
                project_id=seeded["project_id"],
                collection_source="official",
                provider_mode="standard",
                provider_screenshot=0,
                region_code=None,
                fact_schema_version=1,
                request_id="off-request",
                reclaim=False,
                attempt_id=attempt.id,
                attempt_no=attempt.attempt_no,
            )

        from app.geo_monitoring.adapters.base import PlatformAnswer as _PA

        official_answer = _PA(
            text="官方回答",
            citations=[],
            model="qwen",
            usage={},
            latency_ms=10,
            provider_request_id="req-1",
        )
        collection_service.persist_observation_success(snapshot, official_answer)
    finally:
        collection_service.reset_runtime()
    # legacy AnswerProviderBrandRanking 模型已删除：官方路径不可能落库任何第三方排名行。
    assert not hasattr(models_module, "AnswerProviderBrandRanking")


def test_molizhishu_failure_sets_provider_error_message(session_factory, tmp_path):
    from app.geo_monitoring.adapters.errors import AdapterError, ErrorCategory
    from app.geo_monitoring.observation_models import CollectionAttempt, Observation

    runtime = _make_collection_runtime(session_factory, tmp_path)
    try:
        collection_service.configure_runtime(runtime)
        with session_factory() as db:
            seeded = _seed_molizhishu_persist_graph(db)
            snapshot = _observation_snapshot(db, seeded)
            error = AdapterError(
                "molizhishu subtask failed: provider timeout",
                category=ErrorCategory.INVALID_REQUEST,
                provider_error_message="provider timeout",
                pending_metadata={
                    "molizhishu_task_id": "task-mlz-1",
                    "molizhishu_subtask_id": "sub-1",
                    "molizhishu_platform": "doubao",
                    "molizhishu_mode": "search",
                    "molizhishu_status": "failed",
                },
            )
            collection_service.persist_observation_failure(
                snapshot,
                collection_service.normalize_collection_error(error),
            )
    finally:
        collection_service.reset_runtime()
    with session_factory() as db:
        observation = db.get(Observation, seeded["observation_id"])
        assert observation.status == "failed"
        assert observation.is_valid is False
        assert observation.invalid_reason == ErrorCategory.INVALID_REQUEST.value
        attempt = db.get(CollectionAttempt, seeded["attempt_id"])
        assert attempt.provider_status == "failed"
        assert attempt.error_code == ErrorCategory.INVALID_REQUEST.value
        assert "provider timeout" in attempt.error_message
        assert attempt.finished_at is not None


# ---------------------------------------------------------------------------
# Task 4：FactTaskMessage 契约 + 旧 collect_query_task 签名保留
# ---------------------------------------------------------------------------


def test_legacy_query_task_actor_is_unregistered():
    """legacy collect_query_task actor 已删除：导入必须失败，旧消息不可再入队。"""
    with pytest.raises(ImportError):
        from app.worker.actors.collection import collect_query_task  # noqa: F401


def test_fact_task_message_actor_args_and_rejects_invalid():
    import pytest

    from app.geo_monitoring.collection_messages import FactTaskMessage
    from app.geo_monitoring.observation_models import CURRENT_FACT_SCHEMA_VERSION

    msg = FactTaskMessage(
        fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
        entity_id=120000000001,
    )
    assert msg.actor_args() == (120000000001, CURRENT_FACT_SCHEMA_VERSION)

    with pytest.raises(ValueError):
        FactTaskMessage(fact_schema_version=0, entity_id=120000000001)
    with pytest.raises(ValueError):
        FactTaskMessage(
            fact_schema_version=CURRENT_FACT_SCHEMA_VERSION + 1,
            entity_id=120000000001,
        )
    with pytest.raises(ValueError):
        FactTaskMessage(
            fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
            entity_id=12345,
        )


# ---------------------------------------------------------------------------
# Task 5：官方 Observation 采集路径 + 旧消息并存
# ---------------------------------------------------------------------------


class _ObservationMockAdapter:
    code = "qwen"

    def __init__(
        self,
        *,
        text: str = "杭州宋城值得推荐。",
        fail_with: Exception | None = None,
    ) -> None:
        self.text = text
        self.fail_with = fail_with
        self.calls: list = []

    async def query(self, request, *, credential):
        from app.geo_monitoring.adapters.base import PlatformAnswer

        self.calls.append((request, credential))
        if self.fail_with is not None:
            raise self.fail_with
        return PlatformAnswer(
            text=self.text,
            citations=[
                {
                    "title": "引用",
                    "url": "https://example.com/a",
                    "source_type": "web",
                }
            ],
            model="mock-qwen",
            usage={"prompt_tokens": 1, "completion_tokens": 2, "total_tokens": 3},
            latency_ms=10,
            provider_request_id="obs-req-1",
            raw_response={"mock": True},
        )


def _observation_collection_env(session_factory, tmp_path, monkeypatch, adapter=None):
    from app.core.config import Settings, get_settings
    from app.core.id_generator_runtime import (
        initialize_id_generator,
        shutdown_id_generator,
    )
    from app.geo_monitoring.adapters.key_pool import ApiKeyCredential, CredentialKeyPool
    from app.geo_monitoring.adapters.registry import AdapterRegistry
    from app.geo_monitoring.observation_models import NEW_FACT_TABLES
    from app.geo_monitoring.services import collection as collection_service
    from app.models.id_segment import IdSegmentAllocation

    adapter = adapter or _ObservationMockAdapter()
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
    )
    get_settings.cache_clear()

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

    with session_factory() as db:
        bind = db.get_bind()
        IdSegmentAllocation.__table__.create(bind, checkfirst=True)
        for table in NEW_FACT_TABLES:
            table.create(bind, checkfirst=True)
    shutdown_id_generator()
    initialize_id_generator(session_factory, namespace=12)

    return adapter, runtime


def _seed_observation_graph(db, *, fact_schema_version: int | None = 1):
    from app.core.id_generator_runtime import next_segment_id
    from app.geo_monitoring.models import (
        AIPlatform,
        Brand,
        MonitorProject,
        MonitorRun,
        Prompt,
        PromptSet,
    )
    from app.geo_monitoring.observation_models import (
        CURRENT_FACT_SCHEMA_VERSION,
        CURRENT_NORMALIZATION_VERSION,
        Observation,
    )
    from tests.geo_monitoring.observation_factories import ensure_fact_tables

    ensure_fact_tables(db)

    project = MonitorProject(project_name="Observation采集", status="active")
    db.add(project)
    db.flush()
    db.add(
        Brand(
            project_id=project.id,
            brand_name="杭州宋城",
            brand_type="target",
            status="active",
        )
    )
    prompt_set = PromptSet(
        project_id=project.id,
        set_name="obs",
        version_no="v1",
        status="active",
        prompt_count=1,
    )
    db.add(prompt_set)
    db.flush()
    prompt = Prompt(
        prompt_set_id=prompt_set.id,
        prompt_code="obs1",
        prompt_text="杭州宋城怎么样？",
        contains_brand=True,
        enabled=True,
        sort_order=0,
    )
    db.add(prompt)
    db.add(
        AIPlatform(
            platform_code="qwen",
            platform_name="通义千问",
            model_name="qwen-test",
            enabled=True,
        )
    )
    db.flush()
    run = MonitorRun(
        run_no="RUN-OBS-COLLECT",
        project_id=project.id,
        prompt_set_id=prompt_set.id,
        prompt_set_version="v1",
        platform_codes=["qwen"],
        total_tasks=1,
        expected_query_count=1,
        status="collecting",
        collection_status="running",
        collection_source="official",
        fact_schema_version=fact_schema_version,
        normalization_version=(
            CURRENT_NORMALIZATION_VERSION if fact_schema_version is not None else None
        ),
        metric_version=1 if fact_schema_version is not None else None,
        fact_integrity_status="pending" if fact_schema_version is not None else None,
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
        contains_brand=True,
        contains_brand_match_json={"matched": True},
        normalization_version=CURRENT_NORMALIZATION_VERSION,
    )
    db.add(observation)
    db.commit()
    return {
        "project_id": project.id,
        "run_id": run.id,
        "prompt_id": prompt.id,
        "observation_id": observation.id,
        "fact_schema_version": (
            fact_schema_version
            if fact_schema_version is not None
            else CURRENT_FACT_SCHEMA_VERSION
        ),
    }


def _observation_attempt_count(db, observation_id: int) -> int:
    from sqlalchemy import func, select

    from app.geo_monitoring.observation_models import CollectionAttempt

    return (
        db.scalar(
            select(func.count())
            .select_from(CollectionAttempt)
            .where(CollectionAttempt.observation_id == observation_id)
        )
        or 0
    )


def test_new_actor_writes_one_observation_and_new_attempt(
    session_factory, tmp_path, monkeypatch
):
    from app.core.id_generator_runtime import shutdown_id_generator
    from app.geo_monitoring.observation_models import (
        CURRENT_FACT_SCHEMA_VERSION,
        Observation,
    )
    from app.geo_monitoring.services import collection as collection_service
    from app.worker.actors.collection import collect_observation

    adapter, _runtime = _observation_collection_env(
        session_factory, tmp_path, monkeypatch
    )
    try:
        with session_factory() as db:
            seeded = _seed_observation_graph(db)
            observation_id = seeded["observation_id"]

        collect_observation.fn(observation_id, CURRENT_FACT_SCHEMA_VERSION)

        with session_factory() as db:
            observation = db.get(Observation, observation_id)
            assert observation is not None
            assert observation.status == "success"
            assert observation.is_valid is True
            assert observation.raw_text
            assert _observation_attempt_count(db, observation_id) == 1
            # 不创建第二个 Observation
            from sqlalchemy import func, select

            total = db.scalar(select(func.count()).select_from(Observation)) or 0
            assert total == 1
        assert len(adapter.calls) == 1
    finally:
        collection_service.reset_runtime()
        shutdown_id_generator()


def test_duplicate_observation_message_returns_ignored(
    session_factory, tmp_path, monkeypatch
):
    import asyncio

    from app.core.id_generator_runtime import shutdown_id_generator
    from app.geo_monitoring.observation_models import (
        CURRENT_FACT_SCHEMA_VERSION,
        Observation,
    )
    from app.geo_monitoring.services import collection as collection_service

    adapter, _runtime = _observation_collection_env(
        session_factory, tmp_path, monkeypatch
    )
    try:
        with session_factory() as db:
            seeded = _seed_observation_graph(db)
            observation_id = seeded["observation_id"]

        first = asyncio.run(
            collection_service.execute_observation(
                observation_id, fact_schema_version=CURRENT_FACT_SCHEMA_VERSION
            )
        )
        second = asyncio.run(
            collection_service.execute_observation(
                observation_id, fact_schema_version=CURRENT_FACT_SCHEMA_VERSION
            )
        )
        assert first.outcome == "success"
        assert second.outcome == "ignored"

        with session_factory() as db:
            observation = db.get(Observation, observation_id)
            assert observation.status == "success"
            assert _observation_attempt_count(db, observation_id) == 1
        assert len(adapter.calls) == 1
    finally:
        collection_service.reset_runtime()
        shutdown_id_generator()


def test_observation_retry_creates_new_12digit_attempt_not_second_observation(
    session_factory, tmp_path, monkeypatch
):
    import asyncio

    from sqlalchemy import func, select

    from app.core.id_generator_runtime import shutdown_id_generator
    from app.geo_monitoring.adapters.errors import AdapterError, ErrorCategory
    from app.geo_monitoring.observation_models import (
        CURRENT_FACT_SCHEMA_VERSION,
        CollectionAttempt,
        Observation,
        MIN_FACT_ID,
        MAX_FACT_ID,
    )
    from app.geo_monitoring.services import collection as collection_service

    fail_adapter = _ObservationMockAdapter(
        fail_with=AdapterError("boom", category=ErrorCategory.SERVER_ERROR)
    )
    _adapter, _runtime = _observation_collection_env(
        session_factory, tmp_path, monkeypatch, adapter=fail_adapter
    )
    try:
        with session_factory() as db:
            seeded = _seed_observation_graph(db)
            observation_id = seeded["observation_id"]

        first = asyncio.run(
            collection_service.execute_observation(
                observation_id, fact_schema_version=CURRENT_FACT_SCHEMA_VERSION
            )
        )
        assert first.outcome == "failed"

        # 真实重试：重置为 pending 后再执行；同一 Observation 新建 Attempt
        with session_factory() as db:
            observation = db.get(Observation, observation_id)
            observation.status = "pending"
            db.commit()

        fail_adapter.fail_with = None
        fail_adapter.text = "杭州宋城值得推荐。"
        fail_adapter.calls = []

        second = asyncio.run(
            collection_service.execute_observation(
                observation_id, fact_schema_version=CURRENT_FACT_SCHEMA_VERSION
            )
        )
        assert second.outcome == "success"

        with session_factory() as db:
            attempts = list(
                db.execute(
                    select(CollectionAttempt)
                    .where(CollectionAttempt.observation_id == observation_id)
                    .order_by(CollectionAttempt.attempt_no.asc())
                )
                .scalars()
                .all()
            )
            assert len(attempts) == 2
            assert attempts[0].attempt_no == 1
            assert attempts[1].attempt_no == 2
            for attempt in attempts:
                assert MIN_FACT_ID <= attempt.id <= MAX_FACT_ID
            obs_count = db.scalar(select(func.count()).select_from(Observation)) or 0
            assert obs_count == 1
            observation = db.get(Observation, observation_id)
            assert observation.status == "success"
    finally:
        collection_service.reset_runtime()
        shutdown_id_generator()


def test_schema_version_mismatch_fails_without_platform_call(
    session_factory, tmp_path, monkeypatch
):
    import asyncio

    from app.core.id_generator_runtime import shutdown_id_generator
    from app.geo_monitoring.observation_models import Observation
    from app.geo_monitoring.services import collection as collection_service

    adapter, _runtime = _observation_collection_env(
        session_factory, tmp_path, monkeypatch
    )
    try:
        with session_factory() as db:
            # Run 冻结版本与消息版本不一致
            seeded = _seed_observation_graph(db, fact_schema_version=1)
            observation_id = seeded["observation_id"]
            from app.geo_monitoring.models import MonitorRun

            run = db.get(MonitorRun, seeded["run_id"])
            assert run is not None
            run.fact_schema_version = 99
            db.commit()

        result = asyncio.run(
            collection_service.execute_observation(
                observation_id, fact_schema_version=1
            )
        )
        assert result.outcome == "failed"
        assert len(adapter.calls) == 0

        with session_factory() as db:
            observation = db.get(Observation, observation_id)
            assert observation.status == "failed"
            assert observation.invalid_reason is not None
            assert "schema" in observation.invalid_reason.lower() or "version" in (
                observation.invalid_reason or ""
            ).lower()
    finally:
        collection_service.reset_runtime()
        shutdown_id_generator()


def test_empty_observation_answer_writes_explicit_invalid_reason(
    session_factory, tmp_path, monkeypatch
):
    import asyncio

    from app.core.id_generator_runtime import shutdown_id_generator
    from app.geo_monitoring.observation_models import (
        CURRENT_FACT_SCHEMA_VERSION,
        Observation,
    )
    from app.geo_monitoring.services import collection as collection_service

    empty_adapter = _ObservationMockAdapter(text="   ")
    adapter, _runtime = _observation_collection_env(
        session_factory, tmp_path, monkeypatch, adapter=empty_adapter
    )
    try:
        with session_factory() as db:
            seeded = _seed_observation_graph(db)
            observation_id = seeded["observation_id"]

        result = asyncio.run(
            collection_service.execute_observation(
                observation_id, fact_schema_version=CURRENT_FACT_SCHEMA_VERSION
            )
        )
        assert result.outcome == "success"

        with session_factory() as db:
            observation = db.get(Observation, observation_id)
            assert observation.status == "success"
            assert observation.is_valid is False
            assert observation.invalid_reason is not None
            assert observation.invalid_reason.strip() != ""
    finally:
        collection_service.reset_runtime()
        shutdown_id_generator()


def test_stale_running_observation_is_reclaimed_by_attempt_started_at(
    session_factory, tmp_path, monkeypatch
):
    """claim 后卡在 running（无成功写回）时，应按 Attempt.started_at 回收，而非 collected_at or now。"""
    from datetime import timedelta

    from app.core.id_generator_runtime import next_segment_id, shutdown_id_generator
    from app.core.timezone import now_store
    from app.geo_monitoring.observation_models import (
        CURRENT_FACT_SCHEMA_VERSION,
        CollectionAttempt,
        Observation,
    )
    from app.geo_monitoring.services import collection as collection_service

    _adapter, runtime = _observation_collection_env(
        session_factory, tmp_path, monkeypatch
    )
    try:
        with session_factory() as db:
            seeded = _seed_observation_graph(db)
            observation_id = seeded["observation_id"]

        first = collection_service.claim_observation(
            observation_id, fact_schema_version=CURRENT_FACT_SCHEMA_VERSION
        )
        assert first is not None
        assert first.reclaim is False

        attempt = collection_service.start_attempt(
            first, attempt_id=next_segment_id()
        )
        assert attempt.started_at is not None

        # 模拟 worker 崩溃：Observation 保持 running，collected_at 仍为 None
        with session_factory() as db:
            observation = db.get(Observation, observation_id)
            assert observation.status == "running"
            assert observation.collected_at is None
            row = db.get(CollectionAttempt, attempt.id)
            row.started_at = now_store() - timedelta(
                seconds=runtime.running_stale_after.total_seconds() + 1
            )
            db.commit()

        # 未过期时不可回收
        with session_factory() as db:
            row = db.get(CollectionAttempt, attempt.id)
            row.started_at = now_store()
            db.commit()
        assert (
            collection_service.claim_observation(
                observation_id, fact_schema_version=CURRENT_FACT_SCHEMA_VERSION
            )
            is None
        )

        # 强制过期后第二次 claim 成功（reclaim）
        with session_factory() as db:
            row = db.get(CollectionAttempt, attempt.id)
            row.started_at = now_store() - timedelta(
                seconds=runtime.running_stale_after.total_seconds() + 1
            )
            db.commit()

        second = collection_service.claim_observation(
            observation_id, fact_schema_version=CURRENT_FACT_SCHEMA_VERSION
        )
        assert second is not None
        assert second.reclaim is True
        assert second.observation_id == observation_id
    finally:
        collection_service.reset_runtime()
        shutdown_id_generator()


# ---------------------------------------------------------------------------
# Task 16: Answers API → eligible Observation (12-digit answer_id)
# ---------------------------------------------------------------------------

import pytest as _pytest_t16
from sqlalchemy import event as _event_t16

from app.geo_monitoring.observation_models import MAX_FACT_ID as _MAX_FID
from app.geo_monitoring.observation_models import MIN_FACT_ID as _MIN_FID
from tests.geo_monitoring._task16_observation_seeds import (
    seed_observation_conversation_project as _seed_t16_answers,
    shutdown_id_generator as _shutdown_t16_answers,
)


@_pytest_t16.mark.parametrize("answer_id", [_MIN_FID, _MAX_FID])
def test_answer_id_round_trips_as_json_integer(client, session_factory, answer_id):
    seeded = _seed_t16_answers(
        session_factory,
        with_running=False,
        with_invalid=False,
        observation_ids=(answer_id, _MIN_FID + 1, _MIN_FID + 2, _MIN_FID + 3),
    )
    try:
        response = client.get(f"/api/geo-monitoring/answers/{answer_id}")
        body = response.json()
        assert body["code"] == 0, body
        payload = body["data"]
        assert payload["answer_id"] == answer_id
        assert isinstance(payload["answer_id"], int)
        assert payload["raw_text"].startswith("回答正文")
        assert payload["page_screenshot_url"]
        assert payload["reasoning_summary"]
        assert payload["search_keywords"]
        assert len(payload["citations"]) >= 1
        assert len(payload["brand_results"]) >= 1
        first_brand = payload["brand_results"][0]
        # 品牌名取自 RunBrandScope.display_name_snapshot，名次取 canonical rank_no。
        assert first_brand["brand_name"] == "杭州宋城"
        assert first_brand["rank"] == 1
        assert first_brand["first_position"] == 0
    finally:
        _shutdown_t16_answers()


@_pytest_t16.mark.parametrize(
    "answer_id",
    [99_999_999_999, 1_000_000_000_000, 12, 999_999_999_99],
)
def test_answer_id_rejects_non_12_digit_path(client, answer_id):
    response = client.get(f"/api/geo-monitoring/answers/{answer_id}")
    # FastAPI Path ge/le → HTTP 422；服务层 require_fact_answer_id → code 42200
    if response.status_code == 422:
        return
    body = response.json()
    assert body["code"] in {42200, 422}


def test_answers_list_by_run_hides_running_and_invalid(client, session_factory):
    seeded = _seed_t16_answers(session_factory)
    try:
        listed = client.get(
            f"/api/geo-monitoring/runs/{seeded['run_id']}/answers"
        ).json()
        assert listed["code"] == 0, listed
        data = listed["data"]
        ids = {item["answer_id"] for item in data["items"]}
        assert ids == set(seeded["all_valid_observation_ids"])
        assert data["total"] == len(seeded["all_valid_observation_ids"])
        assert seeded["running_observation_id"] not in ids
        assert seeded["invalid_observation_id"] not in ids
    finally:
        _shutdown_t16_answers()


def test_answers_explicit_unready_run_rejected(client, session_factory):
    seeded = _seed_t16_answers(session_factory, with_running=False, with_invalid=False)
    try:
        response = client.get(
            f"/api/geo-monitoring/runs/{seeded['unready_run_id']}/answers"
        ).json()
        assert response["code"] == 40910
        assert "未就绪" in response["message"]
    finally:
        _shutdown_t16_answers()


def test_answer_detail_children_batch_query_count(client, session_factory):
    seeded = _seed_t16_answers(
        session_factory, with_running=False, with_invalid=False
    )
    try:
        answer_ids = seeded["all_valid_observation_ids"]
        engine = session_factory.kw["bind"]
        statements: list[str] = []

        def _before(conn, cursor, statement, parameters, context, executemany):
            if statement.lstrip().upper().startswith("SELECT"):
                statements.append(statement)

        _event_t16.listen(engine, "before_cursor_execute", _before)
        try:
            body = client.get(
                "/api/geo-monitoring/answers",
                params=[("answer_ids", str(aid)) for aid in answer_ids],
            ).json()
        finally:
            _event_t16.remove(engine, "before_cursor_execute", _before)

        assert body["code"] == 0, body
        assert len(body["data"]["items"]) == len(answer_ids)
        # Fixed batch loads: observations + prompts + citations + brands/scopes (+runs)
        assert len(statements) <= 12, f"too many SELECTs: {len(statements)}"
        assert len(statements) >= 3
    finally:
        _shutdown_t16_answers()
