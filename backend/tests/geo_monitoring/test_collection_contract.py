"""采集域契约测试。"""

from __future__ import annotations

import pytest

from app.core.config import Settings
from app.geo_monitoring.adapters.base import PlatformAnswer
from app.geo_monitoring.adapters.errors import AdapterError, ErrorCategory
from app.geo_monitoring.adapters.key_pool import CredentialKeyPool
from app.geo_monitoring.adapters.registry import AdapterRegistry
from app.geo_monitoring.models import (
    AIPlatform,
    Answer,
    AnswerBrandResult,
    AnswerCitation,
    Brand,
    MonitorProject,
    MonitorRun,
    Prompt,
    PromptSet,
    QueryTask,
)
from app.geo_monitoring.repositories import answers as answer_repo
from app.geo_monitoring.schemas import AnswerCreate
from app.geo_monitoring.services import answers as answer_service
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


def test_duplicate_answer_creation_is_idempotent(db):
    task = QueryTask(
        run_id=1,
        prompt_id=1,
        platform_code="qwen",
        idempotency_key="dup-key",
        status="pending",
        request_json={"contains_brand": False},  # Task 5：严格快照
    )
    db.add(task)
    db.flush()
    payload = AnswerCreate(
        task_id=task.id,
        platform_code="qwen",
        prompt_id=1,
        raw_text="第一次",
    )
    first = answer_service.create_answer(db, payload)
    second = answer_service.create_answer(
        db,
        payload.model_copy(update={"raw_text": "第二次"}),
    )
    assert first.id == second.id
    assert answer_repo.count_by_task_id(db, task.id) == 1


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


def test_run_freezes_contains_brand_into_query_task_request_json(
    client, session_factory, project_id
):
    """Run 创建时将服务端计算的 prompt.contains_brand 冻结进 QueryTask.request_json。"""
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

    query_tasks = client.get(
        f"/api/geo-monitoring/runs/{run['id']}/query-tasks"
    ).json()["data"]
    assert query_tasks["total"] == 1
    task = query_tasks["items"][0]
    # request_json 中冻结的 contains_brand 必须与 prompt 服务端事实一致，且类型为 bool
    assert task["request_json"]["contains_brand"] == prompt["contains_brand"]
    assert type(task["request_json"]["contains_brand"]) is bool

    # 创建 Run 后修改别名不改变既有 QueryTask 快照：软删目标品牌会让
    # _compute_contains_brand 重新计算得到 false（find_target_brand_id 过滤
    # is_deleted），但已冻结的 request_json 必须保持不变。
    assert (
        client.delete(f"/api/geo-monitoring/brands/{target_brand['id']}").json()["code"]
        == 0
    )
    refetched = client.get(
        f"/api/geo-monitoring/runs/{run['id']}/query-tasks"
    ).json()["data"]["items"][0]
    assert refetched["request_json"]["contains_brand"] == prompt["contains_brand"]
    assert type(refetched["request_json"]["contains_brand"]) is bool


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


@pytest.mark.skip(reason="obsolete Answer/QueryTask seed after Task 16 Observation cutover; see Observation regressions test_answer_id_* / test_conversations_match_all_valid_scope / test_conversation_*_observation*")
def test_answer_detail_endpoint_returns_citations_and_brand_results(db, client):
    from app.geo_monitoring.models import AnswerBrandResult, AnswerCitation, MonitorProject, MonitorRun, Prompt, PromptSet

    project = MonitorProject(project_name="答案详情", status="active")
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
        prompt_text="问题",
    )
    db.add(prompt)
    db.flush()
    run = MonitorRun(
        run_no="RUN-TEST",
        project_id=project.id,
        prompt_set_id=prompt_set.id,
        prompt_set_version="v1",
        platform_codes=["qwen"],
        total_tasks=1,
        expected_query_count=1,
    )
    db.add(run)
    db.flush()
    task = QueryTask(
        run_id=run.id,
        prompt_id=prompt.id,
        platform_code="qwen",
        idempotency_key="task-key",
        status="success",
        request_json={"contains_brand": False},  # Task 5：严格快照
    )
    db.add(task)
    db.flush()
    answer = Answer(
        task_id=task.id,
        platform_code="qwen",
        prompt_id=prompt.id,
        raw_text="回答",
    )
    db.add(answer)
    db.flush()
    db.add(
        AnswerCitation(
            answer_id=answer.id,
            citation_no=1,
            title="引用",
            url="https://example.com",
            domain="example.com",
        )
    )
    db.add(
        AnswerBrandResult(
            answer_id=answer.id,
            brand_id=1,
            is_mentioned=True,
            mention_count=1,
        )
    )
    db.commit()

    listed = client.get(f"/api/geo-monitoring/runs/{run.id}/answers").json()["data"]
    detail = client.get(f"/api/geo-monitoring/answers/{answer.id}").json()["data"]
    assert listed["total"] == 1
    assert detail["raw_text"] == "回答"
    # Prompt 默认 prompt_type=generic → 字典映射「品类情绪」
    assert detail["prompt_type_label"] == "品类情绪"
    assert len(detail["citations"]) == 1
    assert detail["citations"][0]["source_type"] is None
    assert detail["citations"][0]["source_type_name"] is None
    assert len(detail["brand_results"]) == 1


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
    project = MonitorProject(project_name="模力指数入库", status="active")
    db.add(project)
    db.flush()
    target = Brand(
        project_id=project.id,
        brand_name="目标品牌",
        brand_type="target",
        status="active",
    )
    db.add(target)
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
            platform_code="molizhishu_doubao_web",
            platform_name="豆包 Web 端",
            model_name="molizhishu:doubao",
            adapter_type="molizhishu",
            extra_config={"molizhishu_platform": "doubao"},
            enabled=True,
        )
    )
    run = MonitorRun(
        run_no="RUN-M8",
        project_id=project.id,
        prompt_set_id=prompt_set.id,
        prompt_set_version="v1",
        collection_source="molizhishu",
        platform_codes=["molizhishu_doubao_web"],
        total_tasks=1,
        expected_query_count=1,
    )
    db.add(run)
    db.flush()
    task = QueryTask(
        run_id=run.id,
        prompt_id=prompt.id,
        platform_code="molizhishu_doubao_web",
        idempotency_key="molizhishu-persist-1",
        status="running",
        request_json={
            "contains_brand": False,  # Task 5：严格快照
            "molizhishu_task_id": "task-mlz-1",
            "molizhishu_subtask_id": "sub-1",
            "molizhishu_platform": "doubao",
            "molizhishu_mode": "search",
        },
    )
    db.add(task)
    db.commit()
    return {
        "project_id": project.id,
        "target_brand_id": target.id,
        "task_id": task.id,
        "run_id": run.id,
        "prompt_id": prompt.id,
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


def _persist_molizhishu_answer(
    session_factory,
    tmp_path,
    seeded: dict,
    platform_answer: PlatformAnswer,
    *,
    task_id: int | None = None,
):
    runtime = _make_collection_runtime(session_factory, tmp_path)
    with session_factory() as db:
        task = db.get(QueryTask, seeded["task_id"] if task_id is None else task_id)
        snapshot = collection_service.TaskSnapshot(
            task_id=task.id,
            run_id=task.run_id,
            prompt_id=task.prompt_id,
            platform_code=task.platform_code,
            idempotency_key=task.idempotency_key,
            prompt_text="哪个品牌更好？",
            model_name="molizhishu:doubao",
            project_id=seeded["project_id"],
            collection_source="molizhishu",
            provider_mode="search",
            provider_screenshot=0,
            region_code=None,
            aidso_thinking_enabled=True,
            request_json=task.request_json,
            reclaim=False,
        )
    collection_service._persist_success(runtime, snapshot, platform_answer)


def test_molizhishu_success_persists_citation_list(session_factory, tmp_path):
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
        answer = answer_repo.get_by_task_id(db, seeded["task_id"])
        rows = db.execute(
            AnswerCitation.__table__.select().where(AnswerCitation.answer_id == answer.id)
        ).mappings().all()
        assert len(rows) == 1
        assert rows[0]["title"] == "引用标题"
        assert rows[0]["quoted_text"] == "摘要"
        # adapter 未显式标注 is_citation 时，落库层默认置 True（兼容非 molizhishu 路径）。
        assert rows[0]["is_citation"] is True


def test_molizhishu_success_persists_reference_with_is_citation_flag(
    session_factory, tmp_path
):
    """referenceList 入库行 is_citation=False，citationList 匹配项 is_citation=True。"""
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
        answer = answer_repo.get_by_task_id(db, seeded["task_id"])
        rows = db.execute(
            AnswerCitation.__table__.select().where(AnswerCitation.answer_id == answer.id)
        ).mappings().all()
        assert len(rows) == 2
        by_url = {row["url"]: row for row in rows}
        assert by_url["https://example.com/cite"]["is_citation"] is True
        assert by_url["https://example.com/ref"]["is_citation"] is False


def test_molizhishu_success_without_citations_still_persists_answer(session_factory, tmp_path):
    with session_factory() as db:
        seeded = _seed_molizhishu_persist_graph(db)
    _persist_molizhishu_answer(
        session_factory,
        tmp_path,
        seeded,
        _molizhishu_platform_answer(text="无引用回答"),
    )
    with session_factory() as db:
        answer = answer_repo.get_by_task_id(db, seeded["task_id"])
        assert answer.raw_text == "无引用回答"
        citations = db.execute(
            AnswerCitation.__table__.select().where(AnswerCitation.answer_id == answer.id)
        ).mappings().all()
        assert citations == []


def test_molizhishu_provider_brand_fields_do_not_override_local_brand_metrics(
    session_factory, tmp_path
):
    with session_factory() as db:
        seeded = _seed_molizhishu_persist_graph(db)
    _persist_molizhishu_answer(
        session_factory,
        tmp_path,
        seeded,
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
    )
    with session_factory() as db:
        answer = answer_repo.get_by_task_id(db, seeded["task_id"])
        brand_result = db.execute(
            AnswerBrandResult.__table__.select().where(
                AnswerBrandResult.answer_id == answer.id,
                AnswerBrandResult.brand_id == seeded["target_brand_id"],
            )
        ).mappings().one()
        assert brand_result["is_mentioned"] is False
        assert brand_result["mention_count"] == 0
        assert brand_result["first_position"] is None
        context = brand_result["context_json"]
        assert context["provider_mention_position"] == 1
        assert context["provider_sentiment"] == "positive"
        assert context["provider_competitor_rankings"] == [{"brand": "竞品", "rank": 1}]


def test_molizhishu_provider_brand_context_is_sanitized_for_api(session_factory, tmp_path):
    with session_factory() as db:
        seeded = _seed_molizhishu_persist_graph(db)
    long_context = "x" * 3000
    _persist_molizhishu_answer(
        session_factory,
        tmp_path,
        seeded,
        _molizhishu_platform_answer(
            result_data={
                "success": True,
                "code": 200,
                "data": {
                    "status": "completed",
                    "answerContent": "普通回答，不含任何品牌提及。",
                    "mentionContext": long_context,
                    "sentiment": "positive",
                    "competitorRankings": [
                        {"brand": "竞品", "rank": 1, "token": "secret", "debug": "internal"},
                    ]
                    + [{"brand": f"品牌{i}", "rank": i} for i in range(25)],
                },
            }
        ),
    )
    with session_factory() as db:
        answer = answer_repo.get_by_task_id(db, seeded["task_id"])
        brand_result = db.execute(
            AnswerBrandResult.__table__.select().where(
                AnswerBrandResult.answer_id == answer.id,
                AnswerBrandResult.brand_id == seeded["target_brand_id"],
            )
        ).mappings().one()
        context = brand_result["context_json"]
        assert len(context["provider_mention_context"]) == 2000
        assert context["provider_competitor_rankings"] == [
            {"brand": "竞品", "rank": 1},
            *[{"brand": f"品牌{i}", "rank": i} for i in range(0, 19)],
        ]
        assert "token" not in str(context)
        assert "debug" not in str(context)


def test_molizhishu_success_syncs_provider_task_fields(session_factory, tmp_path):
    with session_factory() as db:
        seeded = _seed_molizhishu_persist_graph(db)
    _persist_molizhishu_answer(
        session_factory,
        tmp_path,
        seeded,
        _molizhishu_platform_answer(),
    )
    with session_factory() as db:
        task = db.get(QueryTask, seeded["task_id"])
        assert task.status == "success"
        assert task.provider_name == "molizhishu"
        assert task.provider_task_id == "task-mlz-1"
        assert task.provider_subtask_id == "sub-1"
        assert task.provider_platform_code == "doubao"
        assert task.provider_mode == "search"
        assert task.provider_status == "completed"
        assert task.provider_result_json["answerContent"] == "普通回答，不含任何品牌提及。"


def _ranking_platform_answer(
    *,
    answer_text: str = "推荐目标品牌、竞品A 与未知品牌。",
    mention_position: int | None = 1,
    all_rankings: list[dict] | None = None,
    competitor_rankings: list[dict] | None = None,
) -> PlatformAnswer:
    from app.geo_monitoring.adapters.molizhishu import (
        platform_answer_from_molizhishu_result,
    )

    data: dict = {
        "status": "completed",
        "answerContent": answer_text,
    }
    if mention_position is not None:
        data["mentionPosition"] = mention_position
    if all_rankings is not None:
        data["allRankings"] = all_rankings
    if competitor_rankings is not None:
        data["competitorRankings"] = competitor_rankings
    return platform_answer_from_molizhishu_result(
        data, model="molizhishu:doubao", subtask_id="sub-1"
    )


def _ranking_rows(db, task_id: int) -> list:
    from sqlalchemy import select

    from app.geo_monitoring.models import AnswerProviderBrandRanking

    answer = answer_repo.get_by_task_id(db, task_id)
    assert answer is not None, "answer not persisted"
    return list(
        db.execute(
            select(AnswerProviderBrandRanking).where(
                AnswerProviderBrandRanking.answer_id == answer.id,
                AnswerProviderBrandRanking.is_deleted.is_(False),
            )
        )
        .scalars()
        .all()
    )


def test_molizhishu_persists_provider_brand_rankings_for_target_competitor_unknown(
    session_factory, tmp_path
):
    with session_factory() as db:
        seeded = _seed_molizhishu_persist_graph(db)
        competitor = Brand(
            project_id=seeded["project_id"],
            brand_name="竞品A",
            brand_type="competitor",
            status="active",
        )
        db.add(competitor)
        db.commit()
        competitor_id = competitor.id

    _persist_molizhishu_answer(
        session_factory,
        tmp_path,
        seeded,
        _ranking_platform_answer(
            mention_position=1,
            all_rankings=[
                {"name": "目标品牌", "rank": 1},
                {"name": "竞品A", "rank": 2},
                {"name": "未知品牌", "rank": 3},
            ],
            competitor_rankings=[{"name": "竞品A", "rank": 2}],
        ),
    )
    with session_factory() as db:
        rows = _ranking_rows(db, seeded["task_id"])
        by_name = {row.provider_brand_name: row for row in rows}

        # 目标品牌：在 allRankings 命中，effective_rank 取 all_rank
        target = by_name["目标品牌"]
        assert target.is_target is True
        assert target.brand_id == seeded["target_brand_id"]
        assert target.effective_rank == 1
        assert target.effective_rank_source == "all_rankings"
        assert target.provider_name == "molizhishu"

        # 已配置竞品：brand_id 解析到竞品
        competitor = by_name["竞品A"]
        assert competitor.is_target is False
        assert competitor.brand_id == competitor_id
        assert competitor.effective_rank == 2

        # 未知品牌：brand_id 为空但仍落库
        unknown = by_name["未知品牌"]
        assert unknown.is_target is False
        assert unknown.brand_id is None
        assert unknown.effective_rank == 3

        # 每个 Answer 至多一条 is_target=true
        assert sum(1 for row in rows if row.is_target) == 1


def test_molizhishu_always_persists_target_ranking_row_when_not_mentioned(
    session_factory, tmp_path
):
    with session_factory() as db:
        seeded = _seed_molizhishu_persist_graph(db)

    _persist_molizhishu_answer(
        session_factory,
        tmp_path,
        seeded,
        _ranking_platform_answer(
            mention_position=None,
            all_rankings=[{"name": "其它品牌", "rank": 1}],
            competitor_rankings=None,
        ),
    )
    with session_factory() as db:
        rows = _ranking_rows(db, seeded["task_id"])
        target_rows = [row for row in rows if row.is_target]
        assert len(target_rows) == 1
        target = target_rows[0]
        assert target.brand_id == seeded["target_brand_id"]
        assert target.effective_rank is None
        assert target.effective_rank_source is None
        assert target.mention_position is None


def test_molizhishu_provider_ranking_persist_is_idempotent(session_factory, tmp_path):
    with session_factory() as db:
        seeded = _seed_molizhishu_persist_graph(db)

    answer = _ranking_platform_answer(
        all_rankings=[{"name": "目标品牌", "rank": 1}],
    )
    _persist_molizhishu_answer(session_factory, tmp_path, seeded, answer)
    # 再次写入（模拟重复 callback / 轮询）：不应产生重复排名行
    _persist_molizhishu_answer(session_factory, tmp_path, seeded, answer)
    with session_factory() as db:
        rows = _ranking_rows(db, seeded["task_id"])
        assert len(rows) == 1
        assert rows[0].provider_brand_name == "目标品牌"


def test_molizhishu_answer_deletion_cascades_to_provider_rankings(
    session_factory, tmp_path
):
    from sqlalchemy import select, text

    from app.geo_monitoring.models import AnswerProviderBrandRanking

    with session_factory() as db:
        seeded = _seed_molizhishu_persist_graph(db)

    _persist_molizhishu_answer(
        session_factory,
        tmp_path,
        seeded,
        _ranking_platform_answer(all_rankings=[{"name": "目标品牌", "rank": 1}]),
    )
    with session_factory() as db:
        answer = answer_repo.get_by_task_id(db, seeded["task_id"])
        answer_id = answer.id
        # SQLite 默认不开启外键；显式开启以验证 FK ON DELETE CASCADE（生产 PostgreSQL 行为）
        db.execute(text("PRAGMA foreign_keys=ON"))
        db.execute(text("DELETE FROM geo_answer WHERE id = :aid"), {"aid": answer_id})
        db.commit()
    with session_factory() as db:
        remaining = (
            db.execute(
                select(AnswerProviderBrandRanking).where(
                    AnswerProviderBrandRanking.answer_id == answer_id
                )
            )
            .scalars()
            .all()
        )
        assert remaining == []


def test_molizhishu_brand_hard_delete_keeps_provider_brand_name(
    session_factory, tmp_path
):
    from sqlalchemy import select, text

    from app.geo_monitoring.models import AnswerProviderBrandRanking

    with session_factory() as db:
        seeded = _seed_molizhishu_persist_graph(db)
        target_brand_id = seeded["target_brand_id"]

    _persist_molizhishu_answer(
        session_factory,
        tmp_path,
        seeded,
        _ranking_platform_answer(all_rankings=[{"name": "目标品牌", "rank": 1}]),
    )
    with session_factory() as db:
        answer = answer_repo.get_by_task_id(db, seeded["task_id"])
        ranking_id = (
            db.execute(
                select(AnswerProviderBrandRanking.id).where(
                    AnswerProviderBrandRanking.answer_id == answer.id
                )
            )
            .scalars()
            .one()
        )

        # 硬删除品牌：FK ondelete=SET NULL 置空 brand_id（AnswerBrandResult 为 CASCADE
        # 随之删除），但 provider 品牌名始终保留，排名行不丢失。
        db.execute(text("PRAGMA foreign_keys=ON"))
        db.execute(text("DELETE FROM geo_brand WHERE id = :bid"), {"bid": target_brand_id})
        db.commit()
        db.expire_all()

        ranking_after = db.get(AnswerProviderBrandRanking, ranking_id)
        assert ranking_after is not None
        assert ranking_after.brand_id is None
        assert ranking_after.provider_brand_name == "目标品牌"


def test_molizhishu_persists_full_all_rankings_without_truncation(
    session_factory, tmp_path
):
    with session_factory() as db:
        seeded = _seed_molizhishu_persist_graph(db)

    _persist_molizhishu_answer(
        session_factory,
        tmp_path,
        seeded,
        _ranking_platform_answer(
            mention_position=None,
            all_rankings=[{"name": f"品牌{i}", "rank": i} for i in range(1, 26)],
        ),
    )
    with session_factory() as db:
        rows = _ranking_rows(db, seeded["task_id"])
        # 25 条 allRankings 全部落库 + 1 条目标行（目标不在 rankings）
        assert len(rows) == 26


def test_molizhishu_metrics_ignore_provider_rank_without_text_mention(
    session_factory, tmp_path
):
    from app.geo_monitoring.analysis.dto import AnswerInput
    from app.geo_monitoring.analysis.metrics import compute_brand_rank_rate
    from app.geo_monitoring.analysis.provider_rankings import (
        build_brand_mentions,
        rank_source_for,
    )

    with session_factory() as db:
        seeded = _seed_molizhishu_persist_graph(db)
        target_brand_id = seeded["target_brand_id"]
        prompt_id = seeded["prompt_id"]
        # 反例（正样本）任务：同一 run 下新增第二个任务（新 prompt 满足
        # uq_geo_query_task），正文将包含"目标品牌"，走真实文本匹配 is_mentioned=True。
        prompt = db.get(Prompt, prompt_id)
        second_prompt = Prompt(
            prompt_set_id=prompt.prompt_set_id,
            prompt_code="p2",
            prompt_text="哪个品牌更好？",
        )
        db.add(second_prompt)
        db.flush()
        positive_task = QueryTask(
            run_id=seeded["run_id"],
            prompt_id=second_prompt.id,
            platform_code="molizhishu_doubao_web",
            idempotency_key="molizhishu-persist-2",
            status="running",
            request_json={
                "contains_brand": False,  # Task 5：严格快照
                "molizhishu_task_id": "task-mlz-2",
                "molizhishu_subtask_id": "sub-2",
                "molizhishu_platform": "doubao",
                "molizhishu_mode": "search",
            },
        )
        db.add(positive_task)
        db.commit()
        positive_task_id = positive_task.id

    # 回答正文不含目标品牌（is_mentioned=False）：provider 排名仅提供排名值，
    # 未提及时不进入 Top N 分子（严格文本口径）。
    _persist_molizhishu_answer(
        session_factory,
        tmp_path,
        seeded,
        _ranking_platform_answer(
            answer_text="普通回答，正文不包含任何品牌名称。",
            mention_position=2,
            all_rankings=[{"name": "目标品牌", "rank": 2}],
        ),
    )
    # 反例（正样本）：正文包含"目标品牌"（真实文本匹配 → is_mentioned=True），
    # provider 排名 2 → Top3 计入、Top1 不计入，保证"排名仍然生效"未被提及门槛误伤。
    _persist_molizhishu_answer(
        session_factory,
        tmp_path,
        seeded,
        _ranking_platform_answer(
            answer_text="推荐目标品牌、竞品A 与未知品牌。",
            mention_position=1,
            all_rankings=[{"name": "目标品牌", "rank": 2}],
        ),
        task_id=positive_task_id,
    )
    with session_factory() as db:
        answer = answer_repo.get_by_task_id(db, seeded["task_id"])
        # molizhishu 口径：文本未提及 → 无排名，Top3 不命中；不回退本地 first_position
        mentions = build_brand_mentions(answer, collection_source="molizhishu")
        target_mention = next(m for m in mentions if m.brand_id == target_brand_id)
        assert target_mention.first_position is None  # 本地未匹配
        assert target_mention.is_mentioned is False  # 严格文本口径的前提
        assert target_mention.effective_rank == 2  # provider 排名注入

        molizhishu_input = AnswerInput(
            answer_id=answer.id,
            prompt_id=prompt_id,
            platform_code=answer.platform_code,
            task_status="success",
            normalized_text=answer.normalized_text or "x",
            contains_brand=False,  # TODO(Task 5+)：从快照读取
            brand_mentions=mentions,
            rank_source=rank_source_for("molizhishu"),
        )
        top1 = compute_brand_rank_rate(
            [molizhishu_input], target_brand_id=target_brand_id, max_rank=1
        )
        top3 = compute_brand_rank_rate(
            [molizhishu_input], target_brand_id=target_brand_id, max_rank=3
        )
        assert top1.numerator == 0
        assert top1.denominator == 1
        assert top3.numerator == 0
        assert top3.denominator == 1

        # 本地口径：first_position=None → 目标无排名，不回退 provider
        local_mentions = build_brand_mentions(answer, collection_source="official")
        local_input = AnswerInput(
            answer_id=answer.id,
            prompt_id=prompt_id,
            platform_code=answer.platform_code,
            task_status="success",
            normalized_text=answer.normalized_text or "x",
            contains_brand=False,  # TODO(Task 5+)：从快照读取
            brand_mentions=local_mentions,
            rank_source=rank_source_for("official"),
        )
        local_top3 = compute_brand_rank_rate(
            [local_input], target_brand_id=target_brand_id, max_rank=3
        )
        assert local_top3.numerator == 0

    # 反例（正样本）校验：正文提及目标品牌且 provider 排名 2 → Top3 计入、
    # Top1 不计入；与未提及样本合并计算时，分母为两个有效回答总数。
    with session_factory() as db:
        positive_answer = answer_repo.get_by_task_id(db, positive_task_id)
        positive_mentions = build_brand_mentions(
            positive_answer, collection_source="molizhishu"
        )
        positive_target = next(
            m for m in positive_mentions if m.brand_id == target_brand_id
        )
        assert positive_target.is_mentioned is True  # 正文含"目标品牌"，文本匹配生效
        assert positive_target.effective_rank == 2  # provider 排名注入

        positive_input = AnswerInput(
            answer_id=positive_answer.id,
            prompt_id=prompt_id,
            platform_code=positive_answer.platform_code,
            task_status="success",
            normalized_text=positive_answer.normalized_text or "x",
            contains_brand=False,  # TODO(Task 5+)：从快照读取
            brand_mentions=positive_mentions,
            rank_source=rank_source_for("molizhishu"),
        )
        # 反例效果：排名仍然生效，未被提及门槛误伤。
        combined_top1 = compute_brand_rank_rate(
            [molizhishu_input, positive_input],
            target_brand_id=target_brand_id,
            max_rank=1,
        )
        combined_top3 = compute_brand_rank_rate(
            [molizhishu_input, positive_input],
            target_brand_id=target_brand_id,
            max_rank=3,
        )
        assert combined_top1.numerator == 0
        assert combined_top1.denominator == 2
        assert combined_top3.numerator == 1
        assert combined_top3.denominator == 2


def test_official_run_does_not_persist_provider_rankings(session_factory, tmp_path):
    # 非 molizhishu 运行不应写入第三方排名表
    runtime = _make_collection_runtime(session_factory, tmp_path)
    with session_factory() as db:
        project = MonitorProject(project_name="官方采集", status="active")
        db.add(project)
        db.flush()
        target = Brand(
            project_id=project.id, brand_name="目标", brand_type="target", status="active"
        )
        db.add(target)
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
        )
        db.add(run)
        db.flush()
        task = QueryTask(
            run_id=run.id,
            prompt_id=prompt.id,
            platform_code="qwen",
            idempotency_key="off-1",
            status="running",
            request_json={"contains_brand": False},  # Task 5：严格快照
        )
        db.add(task)
        db.commit()
        task_id = task.id
        project_id = project.id

    from app.geo_monitoring.adapters.base import PlatformAnswer as _PA

    official_answer = _PA(
        text="官方回答",
        citations=[],
        model="qwen",
        usage={},
        latency_ms=10,
        provider_request_id="req-1",
    )
    with session_factory() as db:
        task = db.get(QueryTask, task_id)
        snapshot = collection_service.TaskSnapshot(
            task_id=task.id,
            run_id=task.run_id,
            prompt_id=task.prompt_id,
            platform_code=task.platform_code,
            idempotency_key=task.idempotency_key,
            prompt_text="问",
            model_name="qwen",
            project_id=project_id,
            collection_source="official",
            provider_mode="standard",
            provider_screenshot=0,
            region_code=None,
            aidso_thinking_enabled=False,
            request_json=task.request_json,
            reclaim=False,
        )
    collection_service._persist_success(runtime, snapshot, official_answer)
    with session_factory() as db:
        from sqlalchemy import select

        from app.geo_monitoring.models import AnswerProviderBrandRanking

        rows = (
            db.execute(select(AnswerProviderBrandRanking))
            .scalars()
            .all()
        )
        assert rows == []


def test_molizhishu_failure_sets_provider_error_message(session_factory, tmp_path):
    runtime = _make_collection_runtime(session_factory, tmp_path)
    with session_factory() as db:
        seeded = _seed_molizhishu_persist_graph(db)
        task = db.get(QueryTask, seeded["task_id"])
        task.status = "running"
        db.commit()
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
        collection_service._handle_adapter_failure(runtime, task.id, error)
    with session_factory() as db:
        task = db.get(QueryTask, seeded["task_id"])
        assert task.status == "failed"
        assert task.provider_error_message == "provider timeout"
        assert task.provider_name == "molizhishu"
        assert task.provider_task_id == "task-mlz-1"
        assert task.provider_subtask_id == "sub-1"
        assert task.provider_platform_code == "doubao"
        assert task.provider_mode == "search"
        assert task.provider_status == "failed"


def test_build_brand_mentions_uses_best_rank_for_same_brand_aliases():
    from types import SimpleNamespace

    from app.geo_monitoring.analysis.provider_rankings import (
        build_brand_mentions,
    )

    answer = SimpleNamespace(
        provider_brand_rankings=[
            SimpleNamespace(brand_id=11, effective_rank=4),
            SimpleNamespace(brand_id=11, effective_rank=1),
        ],
        brand_results=[
            SimpleNamespace(
                brand_id=11,
                is_mentioned=True,
                mention_count=1,
                first_position=8,
                sentiment="neutral",
            )
        ],
    )
    mentions = build_brand_mentions(
        answer,
        collection_source="molizhishu",
    )
    target = next(
        item
        for item in mentions
        if item.brand_id == 11
    )
    assert target.effective_rank == 1

# ---------------------------------------------------------------------------
# Task 4：FactTaskMessage 契约 + 旧 collect_query_task 签名保留
# ---------------------------------------------------------------------------


def test_fact_task_message_actor_args_and_rejects_invalid():
    import inspect

    import pytest

    from app.geo_monitoring.collection_messages import FactTaskMessage
    from app.geo_monitoring.observation_models import CURRENT_FACT_SCHEMA_VERSION
    from app.worker.actors.collection import collect_query_task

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

    # 旧 actor 名称与单整数参数不得改签
    fn = getattr(collect_query_task, "fn", collect_query_task)
    assert fn.__name__ == "collect_query_task"
    params = list(inspect.signature(fn).parameters)
    assert params == ["task_id"]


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
        GEO_FACT_WRITE_ENABLED=True,
    )
    get_settings.cache_clear()
    monkeypatch.setenv("GEO_FACT_WRITE_ENABLED", "true")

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


def _seed_legacy_query_task(db):
    from app.geo_monitoring.models import (
        AIPlatform,
        MonitorProject,
        MonitorRun,
        Prompt,
        PromptSet,
        QueryTask,
    )

    project = MonitorProject(project_name="Legacy采集", status="active")
    db.add(project)
    db.flush()
    prompt_set = PromptSet(
        project_id=project.id,
        set_name="legacy",
        version_no="v1",
        status="active",
    )
    db.add(prompt_set)
    db.flush()
    prompt = Prompt(
        prompt_set_id=prompt_set.id,
        prompt_code="lg1",
        prompt_text="旧问题",
        enabled=True,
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
        run_no="RUN-LEGACY-COLLECT",
        project_id=project.id,
        prompt_set_id=prompt_set.id,
        prompt_set_version="v1",
        platform_codes=["qwen"],
        total_tasks=1,
        expected_query_count=1,
        status="collecting",
        collection_status="running",
        collection_source="official",
    )
    db.add(run)
    db.flush()
    task = QueryTask(
        run_id=run.id,
        prompt_id=prompt.id,
        platform_code="qwen",
        idempotency_key="legacy-task-1",
        status="pending",
        max_attempts=3,
        request_json={"contains_brand": False},
    )
    db.add(task)
    db.commit()
    return {"run_id": run.id, "task_id": task.id}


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


def test_legacy_actor_message_still_collects_query_task(
    session_factory, tmp_path, monkeypatch
):
    from sqlalchemy import select

    from app.core.id_generator_runtime import shutdown_id_generator
    from app.geo_monitoring.models import Answer, QueryTask
    from app.geo_monitoring.services import collection as collection_service
    from app.worker.actors.collection import collect_query_task

    adapter, _runtime = _observation_collection_env(
        session_factory, tmp_path, monkeypatch
    )
    try:
        with session_factory() as db:
            seeded = _seed_legacy_query_task(db)
            task_id = seeded["task_id"]

        # 旧消息：仅 task_id
        collect_query_task.fn(task_id)

        with session_factory() as db:
            task = db.get(QueryTask, task_id)
            assert task is not None
            assert task.status == "success"
            answers = list(
                db.execute(select(Answer).where(Answer.task_id == task_id))
                .scalars()
                .all()
            )
            assert len(answers) == 1
        assert len(adapter.calls) == 1
    finally:
        collection_service.reset_runtime()
        shutdown_id_generator()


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
