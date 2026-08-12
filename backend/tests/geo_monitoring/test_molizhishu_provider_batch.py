"""模力指数 ProviderBatch 正式版能力测试（Task M15）。"""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest
import respx
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.geo_monitoring.adapters.errors import ErrorCategory
from app.geo_monitoring.adapters.key_pool import ApiKeyCredential, CredentialKeyPool
from app.geo_monitoring.adapters.molizhishu import MolizhishuAdapter
from app.geo_monitoring.adapters.registry import AdapterRegistry
from app.geo_monitoring.models import (
    AIPlatform,
    Brand,
    BrandAlias,
    CoreKeyword,
    MonitorProject,
    MonitorRun,
    Prompt,
    PromptSet,
    ProviderBatch,
)
from app.geo_monitoring.observation_models import CollectionAttempt, Observation
from app.geo_monitoring.repositories import provider_batches as batch_repo
from app.geo_monitoring.services import collection as collection_service
from app.geo_monitoring.services.provider_batches import (
    ProviderBatchItem,
    build_batch_items_for_observations,
    build_submit_indexes,
    create_provider_batches_for_run,
    list_attempts_for_batch,
    map_subtasks_to_items,
    plan_provider_batch_chunks,
    provider_batch_enabled,
    refresh_batch_counters,
)
from app.geo_monitoring.services.platforms import MOLIZHISHU_PLATFORM_MAPPINGS
from app.geo_monitoring.services.runs import refresh_run_aggregation
from app.core.timezone import now_store

BASE_URL = "https://molizhishu.test"
PLATFORM_CODES = [
    "molizhishu_qianwen_web",
    "molizhishu_doubao_web",
    "molizhishu_kimi_web",
    "molizhishu_yuanbao_web",
    "molizhishu_deepseek_web",
]


def _make_items(prompt_count: int, platform_count: int) -> list[ProviderBatchItem]:
    items: list[ProviderBatchItem] = []
    obs_id = 1
    for prompt_index in range(prompt_count):
        for platform_index in range(platform_count):
            platform_code = PLATFORM_CODES[platform_index]
            mapping = MOLIZHISHU_PLATFORM_MAPPINGS[platform_code]
            items.append(
                ProviderBatchItem(
                    observation_id=obs_id,
                    prompt_id=prompt_index + 1,
                    platform_code=platform_code,
                    prompt_text=f"问题 {prompt_index + 1}",
                    molizhishu_platform=str(mapping["molizhishu_platform"]),
                    mode=str(mapping["default_mode"]),
                    screenshot=0,
                )
            )
            obs_id += 1
    return items


def test_plan_50_prompts_5_platforms_splits_into_three_batches():
    items = _make_items(50, 5)
    chunks = plan_provider_batch_chunks(items, max_subtasks=100)
    assert [len(chunk) for chunk in chunks] == [100, 100, 50]
    assert sum(len(chunk) for chunk in chunks) == 250


def _make_rect_items(prompt_count: int, platform_count: int) -> list[ProviderBatchItem]:
    """生成 prompt×platform 完整矩阵 items，platform 维度使用互异 provider platform。"""
    items: list[ProviderBatchItem] = []
    obs_id = 1
    for prompt_index in range(prompt_count):
        for platform_index in range(platform_count):
            items.append(
                ProviderBatchItem(
                    observation_id=obs_id,
                    prompt_id=prompt_index + 1,
                    platform_code=f"molizhishu_plat{platform_index}_web",
                    prompt_text=f"问题 {prompt_index + 1}",
                    molizhishu_platform=f"plat{platform_index}",
                    mode="search",
                    screenshot=0,
                )
            )
            obs_id += 1
    return items


def _assert_chunk_rectangular(chunk: list[ProviderBatchItem]) -> None:
    prompts, platforms, _ = build_submit_indexes(chunk)
    assert len(prompts) * len(platforms) == len(chunk)


def test_plan_20_prompts_6_platforms_splits_into_rectangular_batches():
    items = _make_rect_items(20, 6)
    chunks = plan_provider_batch_chunks(items, max_subtasks=100)
    assert [len(chunk) for chunk in chunks] == [96, 24]
    assert sum(len(chunk) for chunk in chunks) == 120
    for chunk in chunks:
        _assert_chunk_rectangular(chunk)


def test_plan_17_prompts_6_platforms_splits_into_rectangular_batches():
    items = _make_rect_items(17, 6)
    chunks = plan_provider_batch_chunks(items, max_subtasks=100)
    assert [len(chunk) for chunk in chunks] == [96, 6]
    assert sum(len(chunk) for chunk in chunks) == 102
    for chunk in chunks:
        _assert_chunk_rectangular(chunk)


def test_plan_100_prompts_1_platform_keeps_single_batch():
    items = _make_rect_items(100, 1)
    chunks = plan_provider_batch_chunks(items, max_subtasks=100)
    assert [len(chunk) for chunk in chunks] == [100]
    for chunk in chunks:
        _assert_chunk_rectangular(chunk)


@pytest.mark.parametrize(
    "prompt_count, platform_count, max_subtasks",
    [
        (20, 6, 100),
        (17, 6, 100),
        (100, 1, 100),
        (50, 5, 100),
        (7, 3, 15),
        (4, 3, 10),
        (1, 1, 100),
        (13, 7, 40),
        (2, 6, 4),
    ],
)
def test_plan_every_chunk_is_complete_cartesian_and_within_limit(
    prompt_count, platform_count, max_subtasks
):
    items = _make_rect_items(prompt_count, platform_count)
    chunks = plan_provider_batch_chunks(items, max_subtasks=max_subtasks)
    assert sum(len(chunk) for chunk in chunks) == len(items)
    # 所有 entity_id 都被覆盖且无丢失/重复
    flat_ids = [c.entity_id for chunk in chunks for c in chunk]
    assert sorted(flat_ids) == sorted(item.entity_id for item in items)
    for chunk in chunks:
        prompts, platforms, _ = build_submit_indexes(chunk)
        assert len(prompts) * len(platforms) == len(chunk)
        assert len(chunk) <= max_subtasks


def test_plan_keeps_distinct_prompt_ids_when_prompt_text_duplicates():
    # 两个不同 prompt_id 但相同 prompt_text，必须各自成行，不被合并
    items = [
        ProviderBatchItem(
            query_task_id=1,
            prompt_id=10,
            platform_code="molizhishu_plat0_web",
            prompt_text="相同问题",
            molizhishu_platform="plat0",
            mode="search",
            screenshot=0,
        ),
        ProviderBatchItem(
            query_task_id=2,
            prompt_id=11,
            platform_code="molizhishu_plat0_web",
            prompt_text="相同问题",
            molizhishu_platform="plat0",
            mode="search",
            screenshot=0,
        ),
    ]
    chunks = plan_provider_batch_chunks(items, max_subtasks=100)
    assert len(chunks) == 1
    prompts, platforms, _ = build_submit_indexes(chunks[0])
    assert len(prompts) == 2
    assert len(platforms) == 1
    assert len(chunks[0]) == 2


def test_plan_splits_by_platform_columns_when_platform_count_exceeds_max():
    # 2 prompts × 6 platforms, max=4：平台维度本身超过上限，必须按平台列拆分
    items = _make_rect_items(2, 6)
    chunks = plan_provider_batch_chunks(items, max_subtasks=4)
    assert sum(len(chunk) for chunk in chunks) == 12
    for chunk in chunks:
        _assert_chunk_rectangular(chunk)
        assert len(chunk) <= 4


def test_plan_rejects_duplicate_provider_platform_key_within_same_prompt():
    # 两个不同 platform_code 但映射到相同 (molizhishu_platform, mode, screenshot)，
    # 同一 prompt 下 provider 无法区分，必须 fail-fast 而非静默覆盖丢任务。
    items = [
        ProviderBatchItem(
            query_task_id=1,
            prompt_id=1,
            platform_code="molizhishu_dup_a_web",
            prompt_text="问题 1",
            molizhishu_platform="dup",
            mode="search",
            screenshot=0,
        ),
        ProviderBatchItem(
            query_task_id=2,
            prompt_id=1,
            platform_code="molizhishu_dup_b_web",
            prompt_text="问题 1",
            molizhishu_platform="dup",
            mode="search",
            screenshot=0,
        ),
    ]
    with pytest.raises(ValueError, match="duplicate provider batch cell"):
        plan_provider_batch_chunks(items, max_subtasks=100)


def test_plan_preserves_prompt_then_platform_order():
    items = _make_rect_items(5, 3)
    chunks = plan_provider_batch_chunks(items, max_subtasks=12)
    # 5 prompts × 3 platforms, max=12 → rows_per_block=4 → [12, 3]
    assert [len(chunk) for chunk in chunks] == [12, 3]
    first = chunks[0]
    # 第一批保持 prompt1 × plat0..2 的顺序
    assert [item.prompt_id for item in first[:3]] == [1, 1, 1]
    assert {item.molizhishu_platform for item in first[:3]} == {"plat0", "plat1", "plat2"}


def test_ensure_provider_batch_rectangular_rejects_incomplete_matrix():
    from app.geo_monitoring.services.provider_batches import (
        ensure_provider_batch_rectangular,
    )

    # 2 prompts × 2 platforms 完整矩阵应 4 条，这里只给 3 条（缺 prompt2×plat1）
    items = [
        ProviderBatchItem(
            query_task_id=1,
            prompt_id=1,
            platform_code="molizhishu_plat0_web",
            prompt_text="问题 1",
            molizhishu_platform="plat0",
            mode="search",
            screenshot=0,
        ),
        ProviderBatchItem(
            query_task_id=2,
            prompt_id=1,
            platform_code="molizhishu_plat1_web",
            prompt_text="问题 1",
            molizhishu_platform="plat1",
            mode="search",
            screenshot=0,
        ),
        ProviderBatchItem(
            query_task_id=3,
            prompt_id=2,
            platform_code="molizhishu_plat0_web",
            prompt_text="问题 2",
            molizhishu_platform="plat0",
            mode="search",
            screenshot=0,
        ),
    ]
    with pytest.raises(ValueError) as exc_info:
        ensure_provider_batch_rectangular(items)
    message = str(exc_info.value)
    assert "provider batch is not rectangular" in message
    assert "items=3" in message
    assert "prompts=2" in message
    assert "platforms=2" in message
    assert "cartesian=4" in message


def test_ensure_provider_batch_rectangular_accepts_complete_matrix():
    from app.geo_monitoring.services.provider_batches import (
        ensure_provider_batch_rectangular,
    )

    items = _make_rect_items(4, 3)
    ensure_provider_batch_rectangular(items)  # 完整矩形不应抛出


def test_map_subtasks_no_mismatch_for_split_rectangular_batches():
    # 回归：旧实现 4×3 max=10 会拆成 [10,2] 非矩形，导致 provider 返回 subTaskList
    # 数量与本地 items 不一致而 mismatch；新实现拆成 [9,3]，provider 返回
    # len(items)=cartesian 个 subTask 时不再 mismatch。
    items = _make_rect_items(4, 3)
    chunks = plan_provider_batch_chunks(items, max_subtasks=10)
    assert [len(chunk) for chunk in chunks] == [9, 3]
    for chunk in chunks:
        prompts, platforms, item_indexes = build_submit_indexes(chunk)
        subtask_list = [
            {"subTaskId": f"sub-{pidx}-{plidx}"} for pidx, plidx in item_indexes
        ]
        mapping = map_subtasks_to_items(subtask_list, chunk, item_indexes)
        assert len(mapping) == len(chunk)
        assert set(mapping) == {item.entity_id for item in chunk}


def test_each_query_task_maps_to_batch_and_subtask_id():
    items = _make_items(2, 2)
    prompts, platforms, item_indexes = build_submit_indexes(items)
    subtask_list = []
    for prompt_idx, platform_idx in item_indexes:
        subtask_list.append(
            {
                "subTaskId": f"sub-{prompt_idx}-{platform_idx}",
                "prompt": prompts[prompt_idx],
                "platform": platforms[platform_idx]["platform"],
            }
        )
    mapping = map_subtasks_to_items(subtask_list, items, item_indexes)
    assert len(mapping) == 4
    assert set(mapping) == {item.entity_id for item in items}
    assert all(value.startswith("sub-") for value in mapping.values())


def test_duplicate_prompt_text_keeps_one_prompt_entry_per_prompt_id():
    mapping_spec = MOLIZHISHU_PLATFORM_MAPPINGS[PLATFORM_CODES[0]]
    items = [
        ProviderBatchItem(
            query_task_id=1,
            prompt_id=10,
            platform_code=PLATFORM_CODES[0],
            prompt_text="相同问题",
            molizhishu_platform=str(mapping_spec["molizhishu_platform"]),
            mode="search",
            screenshot=0,
        ),
        ProviderBatchItem(
            query_task_id=2,
            prompt_id=11,
            platform_code=PLATFORM_CODES[0],
            prompt_text="相同问题",
            molizhishu_platform=str(mapping_spec["molizhishu_platform"]),
            mode="search",
            screenshot=0,
        ),
    ]
    prompts, _platforms, item_indexes = build_submit_indexes(items)
    assert len(prompts) == 2
    assert prompts == ["相同问题", "相同问题"]
    assert item_indexes == [(0, 0), (1, 0)]

    subtask_list = [
        {"subTaskId": "sub-a"},
        {"subTaskId": "sub-b"},
    ]
    mapping = map_subtasks_to_items(subtask_list, items, item_indexes)
    assert mapping == {1: "sub-a", 2: "sub-b"}


def _make_runtime(session_factory, tmp_path):
    settings = Settings(
        _env_file=None,
        APP_ENV="test",
        DATABASE_URL="sqlite+pysqlite:///:memory:",
        REDIS_URL="redis://test-redis.invalid:6379/15",
        DRAMATIQ_BROKER="stub",
        NACOS_ENABLED=False,
        REPORT_STORAGE_DIR=str(tmp_path),
        MOLIZHISHU_ENABLED=True,
        MOLIZHISHU_API_TOKEN="molizhishu-token",
        MOLIZHISHU_BASE_URL=BASE_URL,
        MOLIZHISHU_PROVIDER_BATCH_ENABLED=True,
        COLLECTION_MOLIZHISHU_MAX_POLLS=5,
        COLLECTION_MOLIZHISHU_POLL_DELAY_SECONDS=1,
        COLLECTION_RAW_RESPONSE_ENABLED=True,
    )
    registry = AdapterRegistry()
    key_pool = CredentialKeyPool(None)
    for platform_code in PLATFORM_CODES:
        mapping = MOLIZHISHU_PLATFORM_MAPPINGS[platform_code]
        registry.register(
            MolizhishuAdapter(
                code=platform_code,
                molizhishu_platform=str(mapping["molizhishu_platform"]),
                default_mode=str(mapping["default_mode"]),
                base_url=BASE_URL,
                timeout_seconds=0.5,
            )
        )
        key_pool.register_platform_credentials(
            platform_code,
            [ApiKeyCredential(platform_code=platform_code, api_key="molizhishu-token")],
        )
    runtime = collection_service.CollectionRuntime(
        session_factory=session_factory,
        settings=settings,
        adapter_registry=registry,
        key_pool=key_pool,
        stale_running_seconds=1,
    )
    collection_service.configure_runtime(runtime)
    return runtime


@pytest.fixture
def provider_batch_env(session_factory, tmp_path):
    runtime = _make_runtime(session_factory, tmp_path)
    try:
        yield runtime
    finally:
        collection_service.reset_runtime()


def _seed_large_molizhishu_run(
    db: Session,
    *,
    prompt_count: int,
    platform_codes: list[str],
) -> MonitorRun:
    from sqlalchemy.orm import sessionmaker

    from app.core.id_generator_runtime import next_segment_id
    from app.geo_monitoring.observation_models import (
        CURRENT_FACT_SCHEMA_VERSION,
        CURRENT_METRIC_VERSION,
        CURRENT_NORMALIZATION_VERSION,
        Observation,
    )
    from tests.geo_monitoring.observation_factories import ensure_fact_tables, init_segment_ids

    ensure_fact_tables(db)
    init_segment_ids(sessionmaker(bind=db.get_bind(), future=True, expire_on_commit=False))
    project = MonitorProject(project_name="ProviderBatch", status="active")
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
    prompts: list[Prompt] = []
    for index in range(prompt_count):
        prompt = Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code=f"p{index + 1}",
            prompt_text=f"问题 {index + 1}",
        )
        db.add(prompt)
        prompts.append(prompt)
    db.flush()
    for platform_code in platform_codes:
        mapping = MOLIZHISHU_PLATFORM_MAPPINGS[platform_code]
        db.add(
            AIPlatform(
                platform_code=platform_code,
                platform_name=platform_code,
                model_name=f"molizhishu:{mapping['molizhishu_platform']}",
                adapter_type="molizhishu",
                enabled=True,
                extra_config={"molizhishu_platform": mapping["molizhishu_platform"]},
            )
        )
    observation_count = prompt_count * len(platform_codes)
    run = MonitorRun(
        run_no="RUN-PB-1",
        project_id=project.id,
        prompt_set_id=prompt_set.id,
        prompt_set_version=prompt_set.version_no,
        collection_source="molizhishu",
        provider_mode_by_platform={code: "search" for code in platform_codes},
        provider_screenshot=0,
        platform_codes=platform_codes,
        status="collecting",
        collection_status="running",
        total_tasks=observation_count,
        expected_query_count=observation_count,
        fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
        normalization_version=CURRENT_NORMALIZATION_VERSION,
        metric_version=CURRENT_METRIC_VERSION,
        fact_integrity_status="pending",
    )
    db.add(run)
    db.flush()
    for prompt in prompts:
        for platform_code in platform_codes:
            db.add(
                Observation(
                    id=next_segment_id(),
                    project_id=project.id,
                    run_id=run.id,
                    prompt_id=prompt.id,
                    platform_code=platform_code,
                    status="pending",
                    is_valid=False,
                    contains_brand=False,
                    normalization_version=CURRENT_NORMALIZATION_VERSION,
                )
            )
    db.flush()
    create_provider_batches_for_run(db, run)
    db.commit()
    return run


def test_create_run_builds_three_provider_batches(db, provider_batch_env):
    from app.geo_monitoring.observation_models import Observation

    run = _seed_large_molizhishu_run(db, prompt_count=50, platform_codes=PLATFORM_CODES)
    batches = batch_repo.list_by_run_id(db, run.id)
    assert [batch.total_items for batch in batches] == [100, 100, 50]
    assert all(batch.provider_name == "molizhishu" for batch in batches)
    observations = db.query(Observation).filter(Observation.run_id == run.id).all()
    assert len(observations) == 250
    for batch in batches:
        attempts = list_attempts_for_batch(db, batch.id)
        assert len(attempts) == batch.total_items
        assert all(attempt.provider_batch_id == batch.id for attempt in attempts)
        assert all(attempt.provider_status == "pending" for attempt in attempts)


def test_build_batch_items_uses_molizhishu_mapping_from_database(db):
    from sqlalchemy.orm import sessionmaker

    from app.core.id_generator_runtime import next_segment_id
    from app.geo_monitoring.observation_models import (
        CURRENT_FACT_SCHEMA_VERSION,
        CURRENT_METRIC_VERSION,
        CURRENT_NORMALIZATION_VERSION,
        Observation,
    )
    from tests.geo_monitoring.observation_factories import ensure_fact_tables, init_segment_ids

    ensure_fact_tables(db)
    init_segment_ids(sessionmaker(bind=db.get_bind(), future=True, expire_on_commit=False))
    project = MonitorProject(project_name="动态平台", status="active")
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
        prompt_text="动态平台问题",
    )
    db.add(prompt)
    db.add(
        AIPlatform(
            platform_code="molizhishu_custom_web",
            platform_name="自定义模力平台",
            adapter_type="molizhishu",
            model_name="molizhishu:custom_provider",
            extra_config={
                "molizhishu_platform": "custom_provider",
                "default_mode": "search",
                "supported_modes": ["standard", "search"],
            },
        )
    )
    db.flush()
    run = MonitorRun(
        run_no="RUN-PB-DYNAMIC",
        project_id=project.id,
        prompt_set_id=prompt_set.id,
        prompt_set_version=prompt_set.version_no,
        collection_source="molizhishu",
        provider_mode_by_platform={},
        provider_screenshot=1,
        platform_codes=["molizhishu_custom_web"],
        status="collecting",
        collection_status="running",
        total_tasks=1,
        expected_query_count=1,
        fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
        normalization_version=CURRENT_NORMALIZATION_VERSION,
        metric_version=CURRENT_METRIC_VERSION,
        fact_integrity_status="pending",
    )
    db.add(run)
    db.flush()
    db.add(
        Observation(
            id=next_segment_id(),
            project_id=project.id,
            run_id=run.id,
            prompt_id=prompt.id,
            platform_code="molizhishu_custom_web",
            status="pending",
            is_valid=False,
            contains_brand=False,
            normalization_version=CURRENT_NORMALIZATION_VERSION,
        )
    )
    db.commit()

    items = build_batch_items_for_observations(db, run)

    assert len(items) == 1
    assert items[0].platform_code == "molizhishu_custom_web"
    assert items[0].molizhishu_platform == "custom_provider"
    assert items[0].mode == "search"


def _build_subtask_list(items: list[ProviderBatchItem]) -> list[dict]:
    prompts, platforms, item_indexes = build_submit_indexes(items)
    subtasks: list[dict] = []
    for prompt_idx, platform_idx in item_indexes:
        subtasks.append(
            {
                "subTaskId": f"sub-{prompt_idx}-{platform_idx}",
                "prompt": prompts[prompt_idx],
                "platform": platforms[platform_idx]["platform"],
            }
        )
    return subtasks


@respx.mock
def test_execute_provider_batch_compensates_stop_when_run_soft_deleted_after_submit(
    db, provider_batch_env, session_factory, monkeypatch
):
    """submit 返回后、provider_task_id 提交前 run 被停止监测软删除：
    execute_provider_batch 应用刚拿到的 taskId 补偿调度 provider stop，不再回写本地数据。"""
    from sqlalchemy import update

    from app.geo_monitoring.services.provider_batches import (
        build_batch_items_for_observations,
    )

    scheduled: list[tuple[int, dict]] = []
    monkeypatch.setattr(
        collection_service,
        "schedule_molizhishu_provider_stop",
        lambda run_id, targets: scheduled.append((run_id, dict(targets))) or True,
    )

    run = _seed_large_molizhishu_run(db, prompt_count=1, platform_codes=PLATFORM_CODES[:1])
    batch = batch_repo.list_by_run_id(db, run.id)[0]
    items = build_batch_items_for_observations(db, run)
    run_id = run.id
    batch_id = batch.id

    def _submit_side_effect(request: httpx.Request) -> httpx.Response:
        # 模拟 submit 返回后、本地 provider_task_id 提交前，stop-monitoring 软删除 run
        with session_factory() as stop_db:
            stop_db.execute(
                update(MonitorRun)
                .where(MonitorRun.id == run_id)
                .values(is_deleted=True, deleted_at=now_store())
            )
            stop_db.commit()
        return httpx.Response(
            200,
            json={
                "success": True,
                "code": 200,
                "message": "ok",
                "data": {
                    "taskId": "task-comp-int",
                    "subTaskList": _build_subtask_list(items),
                },
            },
        )

    respx.post(f"{BASE_URL}/task/batch/shared").mock(side_effect=_submit_side_effect)
    # 万一未在 submit 后退出，status/result 也会被软删除守卫拦截
    respx.get(f"{BASE_URL}/task/status/task-comp-int").mock(
        return_value=httpx.Response(
            200,
            json={"success": True, "code": 200, "message": "ok", "data": {"status": "processing"}},
        )
    )

    result = asyncio.run(collection_service.execute_provider_batch(batch_id))
    assert result.should_retry is False

    # 补偿调度了 provider stop（用刚拿到的 taskId）
    assert scheduled and scheduled[0][0] == run_id
    assert set(scheduled[0][1]) == {"task-comp-int"}

    # 未回写 Observation：run 软删除后不把任何观察写入终态 success
    db.expire_all()
    from app.geo_monitoring.observation_models import Observation

    observations = (
        db.query(Observation).filter(Observation.run_id == run_id).all()
    )
    assert not any(obs.status == "success" for obs in observations)
    # 软删除先于本地写回事务：Run 锁后重检拒绝全部本地事实变更。
    assert all(obs.status == "pending" for obs in observations)


@respx.mock
def test_partial_batch_failure_run_enters_partial_success(
    db,
    provider_batch_env,
):
    run = _seed_large_molizhishu_run(db, prompt_count=2, platform_codes=PLATFORM_CODES[:2])
    batches = batch_repo.list_by_run_id(db, run.id)
    assert len(batches) == 1
    batch = batches[0]
    items = build_batch_items_for_observations(db, run)

    submit_route = respx.post(f"{BASE_URL}/task/batch/shared").mock(
        return_value=httpx.Response(
            200,
            json={
                "success": True,
                "code": 200,
                "message": "ok",
                "data": {
                    "taskId": "task-batch-1",
                    "subTaskList": _build_subtask_list(items),
                },
            },
        )
    )

    def _result_handler(request: httpx.Request) -> httpx.Response:
        subtask_id = request.url.path.rsplit("/", 1)[-1]
        if subtask_id.endswith("0-0"):
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "code": 200,
                    "message": "ok",
                    "data": {
                        "status": "completed",
                        "answerContent": "成功答案",
                    },
                },
            )
        return httpx.Response(
            200,
            json={
                "success": True,
                "code": 200,
                "message": "ok",
                "data": {
                    "status": "failed",
                    "errorMessage": "provider failed",
                },
            },
        )

    respx.get(url__regex=rf"{BASE_URL}/task/result/task-batch-1/.+").mock(
        side_effect=_result_handler
    )
    respx.get(f"{BASE_URL}/task/status/task-batch-1").mock(
        return_value=httpx.Response(
            200,
            json={
                "success": True,
                "code": 200,
                "message": "ok",
                "data": {"status": "processing"},
            },
        )
    )

    result = asyncio.run(collection_service.execute_provider_batch(batch.id))
    assert result.should_retry is False
    assert submit_route.called

    db.expire_all()
    from app.geo_monitoring.observation_models import Observation

    observations = (
        db.query(Observation).filter(Observation.run_id == run.id).all()
    )
    success_count = sum(1 for obs in observations if obs.status == "success")
    failed_count = sum(1 for obs in observations if obs.status == "failed")
    assert success_count == 1
    assert failed_count == len(observations) - 1

    refresh_batch_counters(db, batch)
    db.commit()
    assert batch.status == "partial_completed"

    refresh_run_aggregation(db, run)
    db.commit()
    assert run.status == "partial_success"
    assert batch.raw_status_json is not None
    assert batch.raw_status_json.get("last_provider_status") is not None
    assert batch.raw_result_json is not None
    assert batch.raw_result_json.get("subtasks")


@respx.mock
def test_malformed_subtask_list_marks_batch_failed(db, provider_batch_env):
    run = _seed_large_molizhishu_run(db, prompt_count=1, platform_codes=PLATFORM_CODES[:2])
    batch = batch_repo.list_by_run_id(db, run.id)[0]

    respx.post(f"{BASE_URL}/task/batch/shared").mock(
        return_value=httpx.Response(
            200,
            json={
                "success": True,
                "code": 200,
                "message": "ok",
                "data": {
                    "taskId": "task-batch-bad",
                    "subTaskList": [{"subTaskId": "only-one"}],
                },
            },
        )
    )

    result = asyncio.run(collection_service.execute_provider_batch(batch.id))
    assert result.should_retry is False

    db.expire_all()
    batch = db.get(ProviderBatch, batch.id)
    from app.geo_monitoring.observation_models import Observation

    observations = (
        db.query(Observation).filter(Observation.run_id == run.id).all()
    )
    assert batch.status == "failed"
    assert batch.error_message
    assert all(obs.status == "failed" for obs in observations)
    refresh_run_aggregation(db, run)
    db.commit()
    assert run.status == "failed"


@respx.mock
def test_provider_batch_poll_records_status_and_result_json(db, provider_batch_env):
    run = _seed_large_molizhishu_run(db, prompt_count=1, platform_codes=PLATFORM_CODES[:1])
    batch = batch_repo.list_by_run_id(db, run.id)[0]
    items = build_batch_items_for_observations(db, run)

    respx.post(f"{BASE_URL}/task/batch/shared").mock(
        return_value=httpx.Response(
            200,
            json={
                "success": True,
                "code": 200,
                "message": "ok",
                "data": {
                    "taskId": "task-batch-poll",
                    "subTaskList": _build_subtask_list(items),
                },
            },
        )
    )
    respx.get(f"{BASE_URL}/task/status/task-batch-poll").mock(
        return_value=httpx.Response(
            200,
            json={
                "success": True,
                "code": 200,
                "message": "ok",
                "data": {"status": "processing"},
            },
        )
    )
    respx.get(url__regex=rf"{BASE_URL}/task/result/task-batch-poll/.+").mock(
        return_value=httpx.Response(
            200,
            json={
                "success": True,
                "code": 200,
                "message": "ok",
                "data": {
                    "status": "processing",
                    "answerContent": "尚未带最终引用的中间正文[citation:16]",
                    "citationList": [],
                    "referenceList": [],
                },
            },
        )
    )

    result = asyncio.run(collection_service.execute_provider_batch(batch.id))
    assert result.should_retry is True

    db.expire_all()
    batch = db.get(ProviderBatch, batch.id)
    from app.geo_monitoring.observation_models import Observation

    observation = db.query(Observation).filter(Observation.run_id == run.id).one()
    assert batch.raw_status_json["poll_count"] == 1
    assert batch.raw_status_json["last_provider_status"]["data"]["status"] == "processing"
    assert batch.raw_result_json["subtasks"]
    assert observation.status != "success"
    assert observation.normalized_text is None


def test_provider_batch_disabled_for_official_runs():
    assert provider_batch_enabled("official") is False
    assert provider_batch_enabled("molizhishu") is True


def _seed_historical_molizhishu_run_without_batches(
    db: Session,
    *,
    platform_codes: list[str],
) -> tuple[MonitorRun, Observation, Observation]:
    """模拟历史单任务 Run：无 batch，一条 success + 一条 failed（Observation 事实形态）。"""
    from sqlalchemy.orm import sessionmaker

    from app.core.id_generator_runtime import next_segment_id
    from app.geo_monitoring.observation_models import (
        CURRENT_FACT_SCHEMA_VERSION,
        CURRENT_METRIC_VERSION,
        CURRENT_NORMALIZATION_VERSION,
        Observation,
    )
    from tests.geo_monitoring.observation_factories import ensure_fact_tables, init_segment_ids

    ensure_fact_tables(db)
    init_segment_ids(sessionmaker(bind=db.get_bind(), future=True, expire_on_commit=False))
    project = MonitorProject(project_name="HistoricalSingleTask", status="active")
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
    prompts = [
        Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code="p1",
            prompt_text="问题 1",
        ),
        Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code="p2",
            prompt_text="问题 2",
        ),
    ]
    db.add_all(prompts)
    db.flush()
    for platform_code in platform_codes:
        mapping = MOLIZHISHU_PLATFORM_MAPPINGS[platform_code]
        db.add(
            AIPlatform(
                platform_code=platform_code,
                platform_name=platform_code,
                model_name=f"molizhishu:{mapping['molizhishu_platform']}",
                adapter_type="molizhishu",
                enabled=True,
                extra_config={"molizhishu_platform": mapping["molizhishu_platform"]},
            )
        )
    run = MonitorRun(
        run_no="RUN-HIST-18",
        project_id=project.id,
        prompt_set_id=prompt_set.id,
        prompt_set_version=prompt_set.version_no,
        collection_source="molizhishu",
        provider_mode_by_platform={platform_codes[0]: "search"},
        provider_screenshot=0,
        platform_codes=platform_codes,
        status="partial_success",
        collection_status="partial_success",
        total_tasks=2,
        expected_query_count=2,
        succeeded_tasks=1,
        failed_tasks=1,
        fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
        normalization_version=CURRENT_NORMALIZATION_VERSION,
        metric_version=CURRENT_METRIC_VERSION,
        fact_integrity_status="pending",
    )
    db.add(run)
    db.flush()
    success_observation = Observation(
        id=next_segment_id(),
        project_id=project.id,
        run_id=run.id,
        prompt_id=prompts[0].id,
        platform_code=platform_codes[0],
        status="success",
        is_valid=True,
        contains_brand=True,
        normalization_version=CURRENT_NORMALIZATION_VERSION,
    )
    failed_observation = Observation(
        id=next_segment_id(),
        project_id=project.id,
        run_id=run.id,
        prompt_id=prompts[1].id,
        platform_code=platform_codes[0],
        status="failed",
        is_valid=False,
        contains_brand=False,
        normalization_version=CURRENT_NORMALIZATION_VERSION,
    )
    db.add_all([success_observation, failed_observation])
    db.commit()
    return run, success_observation, failed_observation


def test_retry_failed_is_noop_on_historical_run_without_batch(
    provider_batch_env, session_factory
):
    """Task 2：retry_failed_tasks 恒 no-op 存根，不再重置/重排历史 Observation。"""
    from app.geo_monitoring.observation_models import Observation
    from app.geo_monitoring.services.runs import retry_failed_tasks

    with session_factory() as db:
        run, success_observation, failed_observation = _seed_historical_molizhishu_run_without_batches(
            db,
            platform_codes=PLATFORM_CODES[:1],
        )
        retried_run, retried_count = retry_failed_tasks(db, run.id)
        batches = batch_repo.list_by_run_id(db, run.id)
        success_observation = db.get(Observation, success_observation.id)
        failed_observation = db.get(Observation, failed_observation.id)

    assert retried_count == 0
    assert retried_run.id == run.id
    assert batches == []
    assert success_observation.status == "success"
    assert failed_observation.status == "failed"


def test_create_provider_batches_rejected_when_molizhishu_not_configured(db):
    from app.core.config import Settings
    from app.core.exceptions import BusinessException
    from app.geo_monitoring.adapters.registry import RUNTIME_ADAPTER_MISMATCH_CODE

    project = MonitorProject(project_name="PB guard", status="active")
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
    run = MonitorRun(
        run_no="RUN-PB-GUARD",
        project_id=project.id,
        prompt_set_id=prompt_set.id,
        prompt_set_version=prompt_set.version_no,
        collection_source="molizhishu",
        platform_codes=["molizhishu_doubao_web"],
        status="pending",
        collection_status="pending",
        total_tasks=0,
        expected_query_count=0,
    )
    db.add(run)
    db.commit()

    with pytest.raises(BusinessException) as exc_info:
        create_provider_batches_for_run(
            db,
            run,
            runtime_settings=Settings(
                _env_file=None,
                APP_ENV="test",
                DATABASE_URL="sqlite+pysqlite:///:memory:",
                REDIS_URL="redis://test-redis.invalid:6379/15",
                DRAMATIQ_BROKER="stub",
                NACOS_ENABLED=False,
                REPORT_STORAGE_DIR="data/reports",
                MOLIZHISHU_ENABLED=False,
                MOLIZHISHU_API_TOKEN="",
            ),
        )

    assert exc_info.value.code == RUNTIME_ADAPTER_MISMATCH_CODE


def test_batch_callback_processes_subtask_list(db, provider_batch_env):
    from app.geo_monitoring.observation_models import Observation

    run = _seed_large_molizhishu_run(db, prompt_count=1, platform_codes=PLATFORM_CODES[:1])
    batch = batch_repo.list_by_run_id(db, run.id)[0]
    attempt = list_attempts_for_batch(db, batch.id)[0]
    attempt.provider_task_id = "task-cb-batch"
    attempt.provider_subtask_id = "sub-cb-1"
    attempt.request_json = {
        **(attempt.request_json or {}),
        "molizhishu_task_id": "task-cb-batch",
        "molizhishu_subtask_id": "sub-cb-1",
        "molizhishu_platform": "qianwen",
        "molizhishu_mode": "search",
    }
    batch.provider_task_id = "task-cb-batch"
    batch.status = "processing"
    db.commit()

    result = collection_service.handle_molizhishu_callback(
        db,
        {
            "taskId": "task-cb-batch",
            "subTaskList": [
                {
                    "subTaskId": "sub-cb-1",
                    "status": "completed",
                    "answerContent": "batch 回调答案",
                }
            ],
        },
    )

    assert result.outcome == "success"
    db.expire_all()
    batch = db.get(ProviderBatch, batch.id)
    observation = db.query(Observation).filter(Observation.run_id == run.id).one()
    assert batch.raw_result_json is not None
    assert batch.raw_result_json.get("callback") is not None
    assert observation.status == "success"
    assert observation.normalized_text == "batch 回调答案"


def test_batch_callback_ignores_finalized_run_without_mutating_batch(
    db, provider_batch_env
):
    """Break caught: batch callback changes raw payload/counters after finalize."""
    from app.geo_monitoring.observation_models import CollectionAttempt, Observation

    run = _seed_large_molizhishu_run(
        db, prompt_count=1, platform_codes=PLATFORM_CODES[:1]
    )
    batch = batch_repo.list_by_run_id(db, run.id)[0]
    attempt = list_attempts_for_batch(db, batch.id)[0]
    observation = db.get(Observation, attempt.observation_id)
    attempt.provider_task_id = "task-cb-frozen"
    attempt.provider_subtask_id = "sub-cb-frozen"
    batch.provider_task_id = "task-cb-frozen"
    batch.status = "processing"
    batch.raw_result_json = {"before": True}
    run.workflow_finalized_at = now_store()
    snapshot = {
        "batch": (batch.status, batch.completed_items, batch.failed_items, batch.raw_result_json),
        "attempt": (attempt.provider_status, attempt.provider_result_json),
        "observation": (observation.status, observation.raw_text),
    }
    db.commit()

    result = collection_service.handle_molizhishu_callback(
        db,
        {
            "taskId": "task-cb-frozen",
            "subTaskList": [
                {
                    "subTaskId": "sub-cb-frozen",
                    "status": "completed",
                    "answerContent": "too late",
                }
            ],
        },
    )

    assert result.outcome == "ignored"
    assert result.message == "run workflow finalized"
    db.expire_all()
    batch = db.get(ProviderBatch, batch.id)
    attempt = db.get(CollectionAttempt, attempt.id)
    observation = db.get(Observation, observation.id)
    assert (
        batch.status,
        batch.completed_items,
        batch.failed_items,
        batch.raw_result_json,
    ) == snapshot["batch"]
    assert (attempt.provider_status, attempt.provider_result_json) == snapshot["attempt"]
    assert (observation.status, observation.raw_text) == snapshot["observation"]


@respx.mock
def test_execute_provider_batch_ignores_finalized_run_without_provider_call(
    db, provider_batch_env
):
    """Break caught: a queued batch worker starts or mutates after finalize."""
    from app.geo_monitoring.observation_models import CollectionAttempt, Observation

    run = _seed_large_molizhishu_run(
        db, prompt_count=1, platform_codes=PLATFORM_CODES[:1]
    )
    batch = batch_repo.list_by_run_id(db, run.id)[0]
    attempt = list_attempts_for_batch(db, batch.id)[0]
    observation = db.get(Observation, attempt.observation_id)
    run.workflow_finalized_at = now_store()
    before = {
        "batch": (batch.status, batch.provider_task_id, batch.raw_submit_json),
        "attempt": (attempt.provider_status, attempt.provider_task_id),
        "observation": (observation.status, observation.raw_text),
    }
    db.commit()

    result = asyncio.run(collection_service.execute_provider_batch(batch.id))

    assert result.should_retry is False
    assert len(respx.calls) == 0
    db.expire_all()
    batch = db.get(ProviderBatch, batch.id)
    attempt = db.get(CollectionAttempt, attempt.id)
    observation = db.get(Observation, observation.id)
    assert (batch.status, batch.provider_task_id, batch.raw_submit_json) == before["batch"]
    assert (attempt.provider_status, attempt.provider_task_id) == before["attempt"]
    assert (observation.status, observation.raw_text) == before["observation"]


# ---------------------------------------------------------------------------
# ProviderBatch poll-limit final sweep（采集侧可靠性 A）
# 达到 COLLECTION_MOLIZHISHU_MAX_POLLS 时，先对仍未终态的 subtask 做最后一次
# result 查询：已完成的回填为 success，仍 pending 的才标 failed(pending)。
# ---------------------------------------------------------------------------


def _seed_submitted_batch_at_poll_limit(
    db: Session,
    batch: ProviderBatch,
    attempts: list["CollectionAttempt"],
    *,
    provider_task_id: str,
    poll_count: int,
) -> None:
    """把 batch 预置为「已提交 + 轮询计数到 MAX_POLLS-1」，attempts 已写回 provider ids。

    这样一次 execute_provider_batch 会：主循环把 subtask 查为 pending（pending_any=True），
    _record_provider_batch_poll 把 poll_count 推到 MAX_POLLS，随即触发 final sweep。
    """
    batch.provider_task_id = provider_task_id
    batch.status = "processing"
    batch.submitted_at = now_store()
    batch.raw_status_json = {"poll_count": poll_count}
    for index, attempt in enumerate(attempts):
        subtask_id = f"{provider_task_id}-sub-{index}"
        attempt.provider_status = "submitted"
        attempt.provider_task_id = provider_task_id
        attempt.provider_subtask_id = subtask_id
        request_json = dict(attempt.request_json or {})
        request_json["molizhishu_task_id"] = provider_task_id
        request_json["molizhishu_subtask_id"] = subtask_id
        attempt.request_json = request_json
    db.commit()


def _pending_result_response() -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "success": True,
            "code": 200,
            "message": "ok",
            "data": {"status": "processing"},
        },
    )


def _completed_result_response(subtask_id: str) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "success": True,
            "code": 200,
            "message": "ok",
            "data": {
                "status": "completed",
                "answerContent": f"最终答案 {subtask_id}",
            },
        },
    )


@respx.mock
def test_final_sweep_recovers_pending_subtasks_when_poll_limit_reached(
    db, provider_batch_env
):
    from app.geo_monitoring.observation_models import Observation

    run = _seed_large_molizhishu_run(db, prompt_count=2, platform_codes=PLATFORM_CODES[:1])
    batch = batch_repo.list_by_run_id(db, run.id)[0]
    attempts = list_attempts_for_batch(db, batch.id)
    assert len(attempts) == 2

    max_polls = provider_batch_env.settings.COLLECTION_MOLIZHISHU_MAX_POLLS
    _seed_submitted_batch_at_poll_limit(
        db, batch, attempts, provider_task_id="task-sweep-ok", poll_count=max_polls - 1
    )

    call_counts: dict[str, int] = {}

    def _result_handler(request: httpx.Request) -> httpx.Response:
        subtask_id = request.url.path.rsplit("/", 1)[-1]
        count = call_counts.get(subtask_id, 0) + 1
        call_counts[subtask_id] = count
        # 主循环（第 1 次）返回 pending；final sweep（第 2 次）返回 completed
        if count == 1:
            return _pending_result_response()
        return _completed_result_response(subtask_id)

    respx.get(f"{BASE_URL}/task/status/task-sweep-ok").mock(
        return_value=httpx.Response(
            200,
            json={
                "success": True,
                "code": 200,
                "message": "ok",
                "data": {"status": "processing"},
            },
        )
    )
    respx.get(url__regex=rf"{BASE_URL}/task/result/task-sweep-ok/.+").mock(
        side_effect=_result_handler
    )

    result = asyncio.run(collection_service.execute_provider_batch(batch.id))
    assert result.should_retry is False

    db.expire_all()
    observations = (
        db.query(Observation).filter(Observation.run_id == run.id).all()
    )
    assert all(obs.status == "success" for obs in observations)
    for obs in observations:
        assert obs.normalized_text.startswith("最终答案")

    batch = db.get(ProviderBatch, batch.id)
    run = db.get(MonitorRun, run.id)
    assert batch.status == "completed"
    assert batch.completed_items == len(observations)
    assert run.status == "completed"


@pytest.mark.parametrize(
    "result_status, expected_error_code",
    [
        ("failed", ErrorCategory.INVALID_REQUEST.value),
        ("error", ErrorCategory.INVALID_REQUEST.value),
        ("stopped", ErrorCategory.CANCELLED.value),
    ],
)
@respx.mock
def test_final_sweep_marks_subtask_with_explicit_failure_status(
    db, provider_batch_env, result_status, expected_error_code
):
    """sweep 阶段 result 返回显式失败(failed/error/stopped)：按该错误标 failed，
    error_code 为对应 category（非 pending/poll-limit），且不影响同 batch 其他 subtask 恢复。"""
    from app.geo_monitoring.observation_models import CollectionAttempt, Observation

    run = _seed_large_molizhishu_run(db, prompt_count=2, platform_codes=PLATFORM_CODES[:1])
    batch = batch_repo.list_by_run_id(db, run.id)[0]
    attempts = list_attempts_for_batch(db, batch.id)
    assert len(attempts) == 2
    recovered_attempt, explicit_failed_attempt = attempts[0], attempts[1]

    max_polls = provider_batch_env.settings.COLLECTION_MOLIZHISHU_MAX_POLLS
    _seed_submitted_batch_at_poll_limit(
        db, batch, attempts, provider_task_id="task-sweep-explicit", poll_count=max_polls - 1
    )
    explicit_failed_subtask_id = explicit_failed_attempt.provider_subtask_id

    call_counts: dict[str, int] = {}

    def _result_handler(request: httpx.Request) -> httpx.Response:
        subtask_id = request.url.path.rsplit("/", 1)[-1]
        count = call_counts.get(subtask_id, 0) + 1
        call_counts[subtask_id] = count
        if subtask_id == explicit_failed_subtask_id:
            # 主循环（第 1 次）pending；final sweep（第 2 次）返回显式失败
            if count == 1:
                return _pending_result_response()
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "code": 200,
                    "message": "ok",
                    "data": {
                        "status": result_status,
                        "errorMessage": "provider exploded",
                    },
                },
            )
        # 另一个 subtask：主循环 pending，final sweep completed → 恢复 success
        if count == 1:
            return _pending_result_response()
        return _completed_result_response(subtask_id)

    respx.get(f"{BASE_URL}/task/status/task-sweep-explicit").mock(
        return_value=httpx.Response(
            200,
            json={
                "success": True,
                "code": 200,
                "message": "ok",
                "data": {"status": "processing"},
            },
        )
    )
    respx.get(url__regex=rf"{BASE_URL}/task/result/task-sweep-explicit/.+").mock(
        side_effect=_result_handler
    )

    result = asyncio.run(collection_service.execute_provider_batch(batch.id))
    assert result.should_retry is False

    db.expire_all()
    recovered_attempt = db.get(CollectionAttempt, recovered_attempt.id)
    explicit_failed_attempt = db.get(CollectionAttempt, explicit_failed_attempt.id)
    recovered_observation = db.get(Observation, recovered_attempt.observation_id)
    explicit_failed_observation = db.get(Observation, explicit_failed_attempt.observation_id)
    # 另一个 subtask 正常恢复，不受显式失败 subtask 影响
    assert recovered_observation.status == "success"
    assert recovered_observation.normalized_text is not None
    # 显式失败分支：标 failed，error_code 为对应 category，非 poll-limit 语义
    assert explicit_failed_observation.status == "failed"
    assert explicit_failed_attempt.error_code == expected_error_code
    assert "batch poll limit exceeded" not in (explicit_failed_attempt.error_message or "")
    assert "provider exploded" in (explicit_failed_attempt.error_message or "")

    batch = db.get(ProviderBatch, batch.id)
    run = db.get(MonitorRun, run.id)
    assert batch.status == "partial_completed"
    assert run.status == "partial_success"


# ---------------------------------------------------------------------------
# 提交任务附带项目业务上下文（competitors / monitorKeywords /
# monitorKeywordAliases）：batch 提交 payload 与非 batch 单任务保持一致。
# ---------------------------------------------------------------------------


def _add_project_context(db: Session, project_id: int) -> None:
    """为项目补充 active 竞品、品牌别名、核心词（含停用项以验证过滤）。"""
    target = (
        db.query(Brand)
        .filter(Brand.project_id == project_id, Brand.brand_type == "target")
        .first()
    )
    competitor_a = Brand(
        project_id=project_id,
        brand_name="竞品A",
        brand_type="competitor",
        status="active",
    )
    competitor_b = Brand(
        project_id=project_id,
        brand_name="竞品B",
        brand_type="competitor",
        status="active",
    )
    disabled_competitor = Brand(
        project_id=project_id,
        brand_name="停用竞品",
        brand_type="competitor",
        status="disabled",
    )
    db.add_all([competitor_a, competitor_b, disabled_competitor])
    db.flush()
    db.add_all(
        [
            BrandAlias(brand_id=target.id, alias_name="目标别名", enabled=True),
            BrandAlias(brand_id=competitor_a.id, alias_name="竞品A别名", enabled=True),
            BrandAlias(brand_id=competitor_b.id, alias_name="停用别名", enabled=False),
            CoreKeyword(
                project_id=project_id, keyword="核心词1", enabled=True, sort_order=1
            ),
            CoreKeyword(
                project_id=project_id, keyword="核心词2", enabled=True, sort_order=2
            ),
            CoreKeyword(
                project_id=project_id, keyword="停用核心词", enabled=False, sort_order=3
            ),
        ]
    )
    db.commit()


def test_load_molizhishu_submit_context_from_project(db):
    from app.geo_monitoring.services.molizhishu_submit_context import (
        load_molizhishu_submit_context,
    )

    project = MonitorProject(project_name="ContextProject", status="active")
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
    db.commit()
    _add_project_context(db, project.id)

    context = load_molizhishu_submit_context(db, project.id)

    assert context.monitor_keywords == "目标品牌"
    assert context.monitor_keyword_aliases == ("目标别名",)
    assert [(c.name, c.aliases) for c in context.competitors] == [
        ("竞品A", ("竞品A别名",)),
        ("竞品B", ()),
    ]
    assert context.as_payload_fields() == {
        "monitorKeywords": "目标品牌",
        "monitorKeywordAliases": ["目标别名"],
        "competitors": [
            {"name": "竞品A", "aliases": ["竞品A别名"]},
            {"name": "竞品B"},
        ],
    }


def test_load_molizhishu_submit_context_only_target_when_no_competitors(db):
    from app.geo_monitoring.services.molizhishu_submit_context import (
        load_molizhishu_submit_context,
    )

    project = MonitorProject(project_name="TargetOnlyProject", status="active")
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
    db.commit()

    context = load_molizhishu_submit_context(db, project.id)

    # 仅目标品牌：monitorKeywords 有值，无别名与竞品
    assert not context.is_empty()
    assert context.as_payload_fields() == {"monitorKeywords": "目标品牌"}


def test_load_molizhishu_submit_context_empty_when_no_target_brand(db):
    from app.geo_monitoring.services.molizhishu_submit_context import (
        load_molizhishu_submit_context,
    )

    project = MonitorProject(project_name="EmptyContextProject", status="active")
    db.add(project)
    db.flush()
    # 无目标品牌：即便有竞品，也不下发（provider 规则 competitors 依赖 monitorKeywords）
    db.add(
        Brand(
            project_id=project.id,
            brand_name="竞品X",
            brand_type="competitor",
            status="active",
        )
    )
    db.commit()

    context = load_molizhishu_submit_context(db, project.id)

    assert context.is_empty()
    assert context.as_payload_fields() == {}


def test_submit_context_payload_omits_aliases_only_without_monitor_keywords():
    # 无 monitorKeywords 但仅有别名：service 层必须整体省略，与 adapter
    # _submit_context_fields() 的「无监控词整体丢弃」规则一致，避免下游踩坑。
    from app.geo_monitoring.services.molizhishu_submit_context import (
        CompetitorBrand,
        MolizhishuSubmitContext,
    )

    aliases_only = MolizhishuSubmitContext(
        monitor_keywords=None,
        monitor_keyword_aliases=("别名A", "别名B"),
    )
    assert aliases_only.as_payload_fields() == {}
    assert aliases_only.is_empty()

    # 无 monitorKeywords 但有竞品：同样整体省略
    competitors_only = MolizhishuSubmitContext(
        monitor_keywords="",
        competitors=(CompetitorBrand(name="竞品A", aliases=("竞品A别名",)),),
    )
    assert competitors_only.as_payload_fields() == {}
    assert competitors_only.is_empty()


@respx.mock
def test_execute_provider_batch_submit_includes_project_context(db, provider_batch_env):
    run = _seed_large_molizhishu_run(db, prompt_count=1, platform_codes=PLATFORM_CODES[:1])
    _add_project_context(db, run.project_id)
    batch = batch_repo.list_by_run_id(db, run.id)[0]
    attempts = list_attempts_for_batch(db, batch.id)
    items = build_batch_items_for_observations(db, run)

    submit_route = respx.post(f"{BASE_URL}/task/batch/shared").mock(
        return_value=httpx.Response(
            200,
            json={
                "success": True,
                "code": 200,
                "message": "ok",
                "data": {
                    "taskId": "task-ctx",
                    "subTaskList": _build_subtask_list(items),
                },
            },
        )
    )
    respx.get(f"{BASE_URL}/task/status/task-ctx").mock(
        return_value=httpx.Response(
            200,
            json={
                "success": True,
                "code": 200,
                "message": "ok",
                "data": {"status": "processing"},
            },
        )
    )
    respx.get(url__regex=rf"{BASE_URL}/task/result/task-ctx/.+").mock(
        return_value=httpx.Response(
            200,
            json={
                "success": True,
                "code": 200,
                "message": "ok",
                "data": {"status": "completed", "answerContent": "答案"},
            },
        )
    )

    asyncio.run(collection_service.execute_provider_batch(batch.id))

    assert submit_route.called
    payload = json.loads(submit_route.calls.last.request.content.decode("utf-8"))
    assert payload["monitorKeywords"] == "目标品牌"
    assert payload["monitorKeywordAliases"] == ["目标别名"]
    assert payload["competitors"] == [
        {"name": "竞品A", "aliases": ["竞品A别名"]},
        {"name": "竞品B"},
    ]
    # 新增业务字段不得破坏矩形约束：prompts × platforms == subTask 数
    assert len(payload["prompts"]) * len(payload["platforms"]) == len(attempts)


@respx.mock
def test_execute_provider_batch_submit_only_monitor_keyword_when_no_competitors(
    db, provider_batch_env
):
    run = _seed_large_molizhishu_run(db, prompt_count=1, platform_codes=PLATFORM_CODES[:1])
    batch = batch_repo.list_by_run_id(db, run.id)[0]
    items = build_batch_items_for_observations(db, run)

    submit_route = respx.post(f"{BASE_URL}/task/batch/shared").mock(
        return_value=httpx.Response(
            200,
            json={
                "success": True,
                "code": 200,
                "message": "ok",
                "data": {
                    "taskId": "task-empty-ctx",
                    "subTaskList": _build_subtask_list(items),
                },
            },
        )
    )
    respx.get(f"{BASE_URL}/task/status/task-empty-ctx").mock(
        return_value=httpx.Response(
            200,
            json={
                "success": True,
                "code": 200,
                "message": "ok",
                "data": {"status": "processing"},
            },
        )
    )
    respx.get(url__regex=rf"{BASE_URL}/task/result/task-empty-ctx/.+").mock(
        return_value=httpx.Response(
            200,
            json={
                "success": True,
                "code": 200,
                "message": "ok",
                "data": {"status": "completed", "answerContent": "答案"},
            },
        )
    )

    asyncio.run(collection_service.execute_provider_batch(batch.id))

    assert submit_route.called
    payload = json.loads(submit_route.calls.last.request.content.decode("utf-8"))
    # 运行的项目仅有目标品牌：只下发 monitorKeywords，无竞品与别名
    assert payload["monitorKeywords"] == "目标品牌"
    assert "competitors" not in payload
    assert "monitorKeywordAliases" not in payload


# ---------------------------------------------------------------------------
# Task 6: Observation ProviderBatch routing (RED → GREEN)
# ---------------------------------------------------------------------------


def test_provider_batch_item_requires_exactly_one_entity_id():
    with pytest.raises(ValueError, match="exactly one batch entity id"):
        ProviderBatchItem(
            prompt_id=1,
            platform_code=PLATFORM_CODES[0],
            prompt_text="q",
            molizhishu_platform="deepseek",
            mode="search",
            screenshot=0,
            query_task_id=1,
            observation_id=100_000_000_000,
        )
    with pytest.raises(ValueError, match="exactly one batch entity id"):
        ProviderBatchItem(
            prompt_id=1,
            platform_code=PLATFORM_CODES[0],
            prompt_text="q",
            molizhishu_platform="deepseek",
            mode="search",
            screenshot=0,
        )


def test_provider_batch_item_accepts_observation_id_only():
    item = ProviderBatchItem(
        prompt_id=1,
        platform_code=PLATFORM_CODES[0],
        prompt_text="q",
        molizhishu_platform="deepseek",
        mode="search",
        screenshot=0,
        observation_id=100_000_000_001,
    )
    assert item.query_task_id is None
    assert item.observation_id == 100_000_000_001
    assert item.entity_id == 100_000_000_001


def test_map_subtasks_keys_by_observation_entity_id():
    items = [
        ProviderBatchItem(
            prompt_id=10,
            platform_code=PLATFORM_CODES[0],
            prompt_text="问题 1",
            molizhishu_platform="qwen",
            mode="search",
            screenshot=0,
            observation_id=100_000_000_010,
        )
    ]
    _prompts, _platforms, indexes = build_submit_indexes(items)
    mapping = map_subtasks_to_items(
        [{"subTaskId": "sub-obs-1", "prompt": "问题 1", "platform": "qwen"}],
        items,
        indexes,
    )
    assert mapping == {100_000_000_010: "sub-obs-1"}


def test_execute_provider_batch_no_attempts_is_ignored(db, provider_batch_env):
    """轮询无 CollectionAttempt 的 batch 返回空结果，直接标记 batch 完成。"""
    from sqlalchemy import delete

    from app.geo_monitoring.observation_models import CollectionAttempt

    run = _seed_large_molizhishu_run(
        db, prompt_count=1, platform_codes=PLATFORM_CODES[:1]
    )
    batch = batch_repo.list_by_run_id(db, run.id)[0]
    batch_id = batch.id
    db.execute(
        delete(CollectionAttempt).where(
            CollectionAttempt.provider_batch_id == batch_id
        )
    )
    db.commit()

    result = asyncio.run(collection_service.execute_provider_batch(batch_id))

    assert result.should_retry is False
    db.expire_all()
    batch = db.get(ProviderBatch, batch_id)
    assert batch.status == "completed"
    assert batch.completed_at is not None


def _seed_observation_molizhishu_run(db: Session, *, platform_code: str | None = None):
    from sqlalchemy.orm import sessionmaker

    from app.core.id_generator_runtime import next_segment_id
    from app.geo_monitoring.observation_models import (
        CURRENT_FACT_SCHEMA_VERSION,
        CURRENT_METRIC_VERSION,
        CURRENT_NORMALIZATION_VERSION,
        Observation,
    )
    from tests.geo_monitoring.observation_factories import ensure_fact_tables, init_segment_ids

    ensure_fact_tables(db)
    init_segment_ids(sessionmaker(bind=db.get_bind(), future=True, expire_on_commit=False))
    platform_code = platform_code or PLATFORM_CODES[0]
    mapping = MOLIZHISHU_PLATFORM_MAPPINGS[platform_code]
    project = MonitorProject(project_name="ObsBatch", status="active")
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
        prompt_text="观测问题",
    )
    db.add(prompt)
    db.flush()
    db.add(
        AIPlatform(
            platform_code=platform_code,
            platform_name=platform_code,
            model_name=f"molizhishu:{mapping['molizhishu_platform']}",
            adapter_type="molizhishu",
            enabled=True,
            extra_config={"molizhishu_platform": mapping["molizhishu_platform"]},
        )
    )
    run = MonitorRun(
        run_no="RUN-OBS-PB-1",
        project_id=project.id,
        prompt_set_id=prompt_set.id,
        prompt_set_version="v1",
        collection_source="molizhishu",
        provider_mode_by_platform={platform_code: "search"},
        provider_screenshot=0,
        platform_codes=[platform_code],
        status="collecting",
        collection_status="running",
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
        platform_code=platform_code,
        status="pending",
        is_valid=False,
        contains_brand=False,
        normalization_version=CURRENT_NORMALIZATION_VERSION,
    )
    db.add(observation)
    db.flush()
    batches = create_provider_batches_for_run(db, run)
    db.commit()
    return {
        "run_id": run.id,
        "observation_id": observation.id,
        "batch_id": batches[0].id if batches else None,
        "platform_code": platform_code,
        "prompt_text": prompt.prompt_text,
    }


@respx.mock
def test_observation_provider_batch_submit_precreates_attempt_and_saves_provider_ids(
    db, provider_batch_env
):
    from app.geo_monitoring.observation_models import CollectionAttempt
    from app.geo_monitoring.services.collection import find_attempt_by_provider_ids

    seeded = _seed_observation_molizhishu_run(db)
    assert seeded["batch_id"] is not None
    batch = batch_repo.get_by_id(db, seeded["batch_id"])
    assert batch is not None
    assert batch.total_items == 1

    attempts_before = (
        db.query(CollectionAttempt)
        .filter(CollectionAttempt.observation_id == seeded["observation_id"])
        .all()
    )
    assert len(attempts_before) == 1
    assert attempts_before[0].provider_batch_id == seeded["batch_id"]
    assert attempts_before[0].provider_task_id is None

    mapping_spec = MOLIZHISHU_PLATFORM_MAPPINGS[seeded["platform_code"]]
    respx.post(f"{BASE_URL}/task/batch/shared").mock(
        return_value=httpx.Response(
            200,
            json={
                "success": True,
                "code": 200,
                "message": "ok",
                "data": {
                    "taskId": "task-obs-1",
                    "subTaskList": [
                        {
                            "subTaskId": "sub-obs-1",
                            "prompt": seeded["prompt_text"],
                            "platform": str(mapping_spec["molizhishu_platform"]),
                        }
                    ],
                },
            },
        )
    )
    respx.get(f"{BASE_URL}/task/status/task-obs-1").mock(
        return_value=httpx.Response(
            200,
            json={"success": True, "code": 200, "data": {"status": "processing"}},
        )
    )
    respx.get(f"{BASE_URL}/task/result/task-obs-1/sub-obs-1").mock(
        return_value=httpx.Response(
            200,
            json={"success": True, "code": 200, "data": {"status": "pending"}},
        )
    )

    result = asyncio.run(collection_service.execute_provider_batch(seeded["batch_id"]))
    assert result.should_retry is True

    attempt = find_attempt_by_provider_ids(
        db,
        provider_task_id="task-obs-1",
        provider_subtask_id="sub-obs-1",
        provider_mode="search",
    )
    assert attempt is not None
    assert attempt.observation_id == seeded["observation_id"]
    assert attempt.provider_batch_id == seeded["batch_id"]
    assert (
        db.query(CollectionAttempt)
        .filter(CollectionAttempt.observation_id == seeded["observation_id"])
        .count()
        == 1
    )


def test_provider_attempt_unique_conflict_on_mode_task_subtask(db, provider_batch_env):
    from app.core.id_generator_runtime import next_segment_ids
    from app.geo_monitoring.observation_models import CollectionAttempt
    from sqlalchemy.exc import IntegrityError

    seeded = _seed_observation_molizhishu_run(db)
    ids = next_segment_ids(2)
    db.add(
        CollectionAttempt(
            id=ids[0],
            observation_id=seeded["observation_id"],
            attempt_no=2,
            provider_mode="search",
            provider_task_id="dup-task",
            provider_subtask_id="dup-sub",
            provider_batch_id=seeded["batch_id"],
            provider_status="running",
        )
    )
    db.flush()
    db.add(
        CollectionAttempt(
            id=ids[1],
            observation_id=seeded["observation_id"],
            attempt_no=3,
            provider_mode="search",
            provider_task_id="dup-task",
            provider_subtask_id="dup-sub",
            provider_batch_id=seeded["batch_id"],
            provider_status="running",
        )
    )
    with pytest.raises(IntegrityError):
        db.flush()


@respx.mock
def test_observation_provider_batch_commits_provider_task_id_before_poll(
    db, provider_batch_env, session_factory, monkeypatch
):
    """submit 写回 provider_task_id 后必须 commit，且在 poll HTTP 之前完成。"""
    from sqlalchemy.orm import Session

    seeded = _seed_observation_molizhishu_run(db)
    batch_id = seeded["batch_id"]
    mapping_spec = MOLIZHISHU_PLATFORM_MAPPINGS[seeded["platform_code"]]
    events: list[str] = []
    original_commit = Session.commit

    def _tracking_commit(self):
        events.append("commit")
        return original_commit(self)

    monkeypatch.setattr(Session, "commit", _tracking_commit)

    respx.post(f"{BASE_URL}/task/batch/shared").mock(
        return_value=httpx.Response(
            200,
            json={
                "success": True,
                "code": 200,
                "message": "ok",
                "data": {
                    "taskId": "task-commit-vis",
                    "subTaskList": [
                        {
                            "subTaskId": "sub-commit-vis",
                            "prompt": seeded["prompt_text"],
                            "platform": str(mapping_spec["molizhishu_platform"]),
                        }
                    ],
                },
            },
        )
    )

    def _status_side_effect(request: httpx.Request) -> httpx.Response:
        events.append("status_http")
        with session_factory() as other_db:
            other_batch = batch_repo.get_by_id(other_db, batch_id)
            assert other_batch is not None
            assert other_batch.provider_task_id == "task-commit-vis"
        return httpx.Response(
            200,
            json={"success": True, "code": 200, "data": {"status": "processing"}},
        )

    respx.get(f"{BASE_URL}/task/status/task-commit-vis").mock(
        side_effect=_status_side_effect
    )
    respx.get(f"{BASE_URL}/task/result/task-commit-vis/sub-commit-vis").mock(
        return_value=httpx.Response(
            200,
            json={"success": True, "code": 200, "data": {"status": "pending"}},
        )
    )

    result = asyncio.run(collection_service.execute_provider_batch(batch_id))
    assert result.should_retry is True
    assert "status_http" in events
    assert "commit" in events
    assert events.index("commit") < events.index("status_http")
