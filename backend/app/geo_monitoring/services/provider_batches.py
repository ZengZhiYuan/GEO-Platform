"""模力指数 ProviderBatch 规划与 run 级拆批。"""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings, settings as default_settings
from app.geo_monitoring.models import MonitorRun, ProviderBatch, QueryTask
from app.geo_monitoring.repositories import provider_batches as batch_repo
from app.geo_monitoring.services.platforms import (
    MolizhishuPlatformMapping,
    load_molizhishu_platform_mappings,
)

MAX_PROVIDER_BATCH_SUBTASKS = 100


@dataclass(frozen=True)
class ProviderBatchItem:
    """单条 prompt×platform 子任务，用于拆批与提交映射。

    过渡期 ``query_task_id`` 与 ``observation_id`` 互斥：旧 schema 绑 QueryTask，
    新 schema 绑 Observation。
    """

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

    @property
    def entity_id(self) -> int:
        if self.observation_id is not None:
            return self.observation_id
        assert self.query_task_id is not None
        return self.query_task_id


def max_subtasks_per_batch(runtime_settings: Settings | None = None) -> int:
    runtime_settings = runtime_settings or default_settings
    configured = runtime_settings.MOLIZHISHU_PROVIDER_BATCH_MAX_SUBTASKS
    if configured <= 0:
        return MAX_PROVIDER_BATCH_SUBTASKS
    return configured


def provider_batch_enabled(
    collection_source: str,
    *,
    runtime_settings: Settings | None = None,
) -> bool:
    runtime_settings = runtime_settings or default_settings
    if collection_source != "molizhishu":
        return False
    return runtime_settings.MOLIZHISHU_PROVIDER_BATCH_ENABLED


def _provider_platform_key(item: ProviderBatchItem) -> tuple[str, str, int]:
    """与 build_submit_indexes 一致的 provider platform 去重键。"""
    return (item.molizhishu_platform, item.mode, item.screenshot)


def plan_provider_batch_chunks(
    items: list[ProviderBatchItem],
    *,
    max_subtasks: int | None = None,
    runtime_settings: Settings | None = None,
) -> list[list[ProviderBatchItem]]:
    """按完整 prompt×platform 矩形拆批，每批不超过 max_subtasks。

    模力指数 /task/batch/shared 会按 prompts × platforms 展开生成 subTaskList，
    因此每个提交批必须是完整笛卡尔积：len(prompts) * len(platforms) == len(items)。
    若按平铺数量切批，跨 prompt 边界的批次会是非矩形，导致 provider 返回的
    subTaskList 数量与本地 items 不一致（subTaskList size mismatch）。

    本实现以 prompt 为行、platform 为列构造完整矩阵，先按行切（每行块容纳尽可能多
    的 prompt），平台维度本身超过上限时再按列切；prompt 与 platform 的相对顺序
    遵循 items 首次出现顺序。
    """
    if not items:
        return []
    limit = max_subtasks or max_subtasks_per_batch(runtime_settings)
    if limit < 1:
        raise ValueError("max_subtasks must be a positive integer")

    prompt_order: list[int] = []
    seen_prompts: set[int] = set()
    platform_order: list[tuple[str, str, int]] = []
    seen_platforms: set[tuple[str, str, int]] = set()
    grid: dict[tuple[int, tuple[str, str, int]], ProviderBatchItem] = {}
    for item in items:
        if item.prompt_id not in seen_prompts:
            seen_prompts.add(item.prompt_id)
            prompt_order.append(item.prompt_id)
        platform_key = _provider_platform_key(item)
        if platform_key not in seen_platforms:
            seen_platforms.add(platform_key)
            platform_order.append(platform_key)
        cell_key = (item.prompt_id, platform_key)
        existing = grid.get(cell_key)
        if existing is not None and existing.entity_id != item.entity_id:
            # 同一 prompt 下两个不同实体映射到相同 provider platform/mode/screenshot：
            # provider 无法区分，静默覆盖会让被覆盖项丢批并卡在 pending，必须 fail-fast。
            raise ValueError(
                "duplicate provider batch cell: "
                f"prompt_id={item.prompt_id}, platform_key={platform_key}, "
                f"entity_id existing={existing.entity_id} new={item.entity_id}"
            )
        grid[cell_key] = item

    num_prompts = len(prompt_order)
    num_platforms = len(platform_order)

    # 平台列数；平台维度本身超过上限时，单行也放不下全部平台，必须按平台列拆分
    cols_per_block = num_platforms if num_platforms <= limit else limit
    rows_per_block = max(1, limit // cols_per_block)

    chunks: list[list[ProviderBatchItem]] = []
    for row_start in range(0, num_prompts, rows_per_block):
        row_end = min(row_start + rows_per_block, num_prompts)
        for col_start in range(0, num_platforms, cols_per_block):
            col_end = min(col_start + cols_per_block, num_platforms)
            chunk: list[ProviderBatchItem] = []
            for prompt_id in prompt_order[row_start:row_end]:
                for platform_key in platform_order[col_start:col_end]:
                    cell = grid.get((prompt_id, platform_key))
                    if cell is not None:
                        chunk.append(cell)
            if chunk:
                chunks.append(chunk)
    return chunks


def ensure_provider_batch_rectangular(items: list[ProviderBatchItem]) -> None:
    """提交前防御：校验 items 构成完整 prompt×platform 矩形。

    避免向真实 provider 提交非矩形 payload 后才暴露 subTaskList size mismatch。
    不吞掉不一致：不满足时抛出 ValueError，由 execute_provider_batch 失败处理收敛。
    """
    prompts, platforms, _ = build_submit_indexes(items)
    cartesian = len(prompts) * len(platforms)
    if cartesian != len(items):
        raise ValueError(
            "provider batch is not rectangular: "
            f"items={len(items)}, prompts={len(prompts)}, "
            f"platforms={len(platforms)}, cartesian={cartesian}"
        )


def build_submit_indexes(
    items: list[ProviderBatchItem],
) -> tuple[list[str], list[dict[str, Any]], list[tuple[int, int]]]:
    """构建提交 payload 的 prompts/platforms 与各 item 的 (prompt_idx, platform_idx)。

    prompt 索引按本地 prompt_id 区分，避免重复 prompt 文本导致 subTask 数量不一致。
    """
    prompt_order: list[str] = []
    prompt_index_by_id: dict[int, int] = {}
    platform_order: list[dict[str, Any]] = []
    platform_index_by_key: dict[tuple[str, str, int], int] = {}
    item_indexes: list[tuple[int, int]] = []

    for item in items:
        if item.prompt_id not in prompt_index_by_id:
            prompt_index_by_id[item.prompt_id] = len(prompt_order)
            prompt_order.append(item.prompt_text.strip())
        prompt_idx = prompt_index_by_id[item.prompt_id]

        platform_key = (item.molizhishu_platform, item.mode, item.screenshot)
        if platform_key not in platform_index_by_key:
            platform_index_by_key[platform_key] = len(platform_order)
            platform_order.append(
                {
                    "platform": item.molizhishu_platform,
                    "mode": item.mode,
                    "screenshot": item.screenshot,
                }
            )
        platform_idx = platform_index_by_key[platform_key]
        item_indexes.append((prompt_idx, platform_idx))

    return prompt_order, platform_order, item_indexes


def map_subtasks_to_items(
    subtask_list: list[dict[str, Any]],
    items: list[ProviderBatchItem],
    item_indexes: list[tuple[int, int]],
) -> dict[int, str]:
    """将 provider subTaskList 映射为 entity_id -> subTaskId。"""
    if len(subtask_list) != len(items):
        raise ValueError(
            f"subTaskList size mismatch: expected {len(items)}, got {len(subtask_list)}"
        )

    prompt_order, platform_order, _ = build_submit_indexes(items)
    by_prompt_platform: dict[tuple[str, str], str] = {}
    by_cartesian_index: dict[int, str] = {}

    for index, subtask in enumerate(subtask_list):
        subtask_id = subtask.get("subTaskId")
        if not isinstance(subtask_id, str) or not subtask_id.strip():
            raise ValueError("subTaskList entry missing subTaskId")
        normalized_id = subtask_id.strip()
        by_cartesian_index[index] = normalized_id

        prompt_value = subtask.get("prompt")
        platform_value = subtask.get("platform")
        if isinstance(prompt_value, str) and isinstance(platform_value, str):
            by_prompt_platform[(prompt_value.strip(), platform_value.strip())] = (
                normalized_id
            )

    mapping: dict[int, str] = {}
    num_platforms = len(platform_order)
    for item, (prompt_idx, platform_idx) in zip(items, item_indexes, strict=True):
        platform_code = platform_order[platform_idx]["platform"]
        matched: str | None = None

        for subtask in subtask_list:
            if not isinstance(subtask, dict):
                continue
            subtask_prompt_id = subtask.get("promptId")
            if subtask_prompt_id is None:
                subtask_prompt_id = subtask.get("prompt_id")
            subtask_platform = subtask.get("platform")
            subtask_id = subtask.get("subTaskId")
            if (
                subtask_prompt_id is not None
                and str(subtask_prompt_id) == str(item.prompt_id)
                and isinstance(subtask_platform, str)
                and subtask_platform.strip() == platform_code
                and isinstance(subtask_id, str)
                and subtask_id.strip()
            ):
                matched = subtask_id.strip()
                break

        if matched is None:
            prompt_text = prompt_order[prompt_idx]
            matched = by_prompt_platform.get((prompt_text, platform_code))

        if matched is None:
            cartesian_index = prompt_idx * num_platforms + platform_idx
            matched = by_cartesian_index.get(cartesian_index)

        if matched is None:
            raise ValueError(
                f"unable to map subTask for entity_id={item.entity_id}"
            )
        mapping[item.entity_id] = matched
    return mapping


def _resolve_mode(
    run: MonitorRun,
    platform_code: str,
    mappings: dict[str, MolizhishuPlatformMapping],
) -> str:
    configured = (run.provider_mode_by_platform or {}).get(platform_code)
    if isinstance(configured, str) and configured.strip():
        return configured.strip()
    mapping = mappings.get(platform_code)
    if mapping:
        return str(mapping["default_mode"])
    return "search"


def _resolve_molizhishu_platform(
    platform_code: str,
    mappings: dict[str, MolizhishuPlatformMapping],
) -> str:
    mapping = mappings.get(platform_code)
    if mapping is None:
        raise ValueError(f"unsupported molizhishu platform_code: {platform_code}")
    return str(mapping["molizhishu_platform"])


def task_has_molizhishu_provider_submission(task: QueryTask) -> bool:
    """任务是否已向模力指数提交过（含 request_json 或结构化 provider 字段）。"""
    if task.provider_task_id or task.provider_subtask_id or task.provider_batch_id:
        return True
    request_json = task.request_json or {}
    task_id = request_json.get("molizhishu_task_id")
    subtask_id = request_json.get("molizhishu_subtask_id")
    if isinstance(task_id, str) and task_id.strip():
        return True
    if isinstance(subtask_id, str) and subtask_id.strip():
        return True
    return False


def run_eligible_for_provider_batch_creation(db: Session, run_id: int) -> bool:
    """仅首次入队、全体 pending 且尚未提交 provider 的 Run 可自动补建 batch。"""
    from app.geo_monitoring.observation_models import CURRENT_FACT_SCHEMA_VERSION, Observation
    from app.geo_monitoring.observation_models import CollectionAttempt

    run = db.get(MonitorRun, run_id)
    if run is None:
        return False
    if run.fact_schema_version == CURRENT_FACT_SCHEMA_VERSION:
        observations = list(
            db.execute(
                select(Observation).where(Observation.run_id == run_id)
            )
            .scalars()
            .all()
        )
        if not observations:
            return False
        for observation in observations:
            if observation.status != "pending":
                return False
            submitted = db.scalar(
                select(CollectionAttempt.id)
                .where(
                    CollectionAttempt.observation_id == observation.id,
                    CollectionAttempt.provider_task_id.is_not(None),
                )
                .limit(1)
            )
            if submitted is not None:
                return False
        return True

    tasks = list(
        db.execute(
            select(QueryTask).where(
                QueryTask.run_id == run_id,
                QueryTask.is_deleted.is_(False),
            )
        )
        .scalars()
        .all()
    )
    if not tasks:
        return False
    for task in tasks:
        if task.status != "pending":
            return False
        if task_has_molizhishu_provider_submission(task):
            return False
    return True


def build_batch_items_for_run(db: Session, run: MonitorRun) -> list[ProviderBatchItem]:
    from app.geo_monitoring.observation_models import CURRENT_FACT_SCHEMA_VERSION

    if run.fact_schema_version == CURRENT_FACT_SCHEMA_VERSION:
        return build_batch_items_for_observations(db, run)
    return build_batch_items_for_query_tasks(db, run)


def build_batch_items_for_query_tasks(
    db: Session, run: MonitorRun
) -> list[ProviderBatchItem]:
    mappings = load_molizhishu_platform_mappings(db)
    tasks = list(
        db.execute(
            select(QueryTask)
            .where(
                QueryTask.run_id == run.id,
                QueryTask.is_deleted.is_(False),
            )
            .order_by(QueryTask.prompt_id, QueryTask.platform_code, QueryTask.id)
        )
        .scalars()
        .all()
    )
    items: list[ProviderBatchItem] = []
    for task in tasks:
        request_json = task.request_json or {}
        prompt_text = str(request_json.get("prompt_text") or "").strip()
        if not prompt_text:
            raise ValueError(f"query task {task.id} missing prompt_text")
        items.append(
            ProviderBatchItem(
                query_task_id=task.id,
                prompt_id=task.prompt_id,
                platform_code=task.platform_code,
                prompt_text=prompt_text,
                molizhishu_platform=_resolve_molizhishu_platform(
                    task.platform_code, mappings
                ),
                mode=_resolve_mode(run, task.platform_code, mappings),
                screenshot=run.provider_screenshot,
            )
        )
    return items


def build_batch_items_for_observations(
    db: Session, run: MonitorRun
) -> list[ProviderBatchItem]:
    from app.geo_monitoring.models import Prompt
    from app.geo_monitoring.observation_models import Observation
    from app.geo_monitoring.repositories import observations as observation_repo

    mappings = load_molizhishu_platform_mappings(db)
    observations = observation_repo.list_observations(db, run.id)
    items: list[ProviderBatchItem] = []
    for observation in observations:
        prompt = db.get(Prompt, observation.prompt_id)
        if prompt is None:
            raise ValueError(f"observation {observation.id} missing prompt")
        prompt_text = (prompt.prompt_text or "").strip()
        if not prompt_text:
            raise ValueError(f"observation {observation.id} missing prompt_text")
        items.append(
            ProviderBatchItem(
                observation_id=observation.id,
                prompt_id=observation.prompt_id,
                platform_code=observation.platform_code,
                prompt_text=prompt_text,
                molizhishu_platform=_resolve_molizhishu_platform(
                    observation.platform_code, mappings
                ),
                mode=_resolve_mode(run, observation.platform_code, mappings),
                screenshot=run.provider_screenshot,
            )
        )
    return items


def create_provider_batches_for_run(
    db: Session,
    run: MonitorRun,
    *,
    runtime_settings: Settings | None = None,
) -> list[ProviderBatch]:
    """为 molizhishu run 创建 ProviderBatch；新 schema 预创建 CollectionAttempt。"""
    if not provider_batch_enabled(run.collection_source, runtime_settings=runtime_settings):
        return []

    from app.core.exceptions import BusinessException
    from app.core.id_generator_runtime import next_segment_ids
    from app.core.timezone import now_store
    from app.geo_monitoring.adapters.registry import (
        RUNTIME_ADAPTER_MISMATCH_CODE,
        _molizhishu_configured,
    )
    from app.geo_monitoring.observation_models import (
        CURRENT_FACT_SCHEMA_VERSION,
        CollectionAttempt,
    )
    from app.geo_monitoring.services.collection import get_runtime

    resolved_settings = runtime_settings or get_runtime().settings
    if not _molizhishu_configured(resolved_settings):
        raise BusinessException(
            message=(
                "模力指数采集运行时未就绪：请设置 MOLIZHISHU_ENABLED=true 并配置 "
                "MOLIZHISHU_API_TOKEN"
            ),
            code=RUNTIME_ADAPTER_MISMATCH_CODE,
            status_code=409,
        )

    items = build_batch_items_for_run(db, run)
    chunks = plan_provider_batch_chunks(
        items,
        runtime_settings=runtime_settings,
    )
    use_observations = run.fact_schema_version == CURRENT_FACT_SCHEMA_VERSION
    batches: list[ProviderBatch] = []
    for batch_no, chunk in enumerate(chunks, start=1):
        batch = ProviderBatch(
            run_id=run.id,
            provider_name="molizhishu",
            batch_no=batch_no,
            status="pending",
            total_items=len(chunk),
            completed_items=0,
            failed_items=0,
        )
        batch_repo.add_batch(db, batch)
        db.flush()
        if use_observations:
            attempt_ids = next_segment_ids(len(chunk))
            now = now_store()
            for attempt_id, item in zip(attempt_ids, chunk, strict=True):
                db.add(
                    CollectionAttempt(
                        id=attempt_id,
                        observation_id=item.observation_id,
                        attempt_no=1,
                        provider_batch_id=batch.id,
                        provider_platform_code=item.platform_code,
                        provider_mode=item.mode,
                        provider_status="pending",
                        started_at=now,
                        request_json={
                            "provider_batch_id": batch.id,
                            "provider_batch_no": batch_no,
                            "prompt_text": item.prompt_text,
                            "molizhishu_platform": item.molizhishu_platform,
                            "molizhishu_mode": item.mode,
                        },
                    )
                )
        else:
            for item in chunk:
                task = db.get(QueryTask, item.query_task_id)
                if task is None:
                    continue
                task.provider_batch_id = batch.id
                request_json = dict(task.request_json or {})
                request_json["provider_batch_id"] = batch.id
                request_json["provider_batch_no"] = batch_no
                task.request_json = request_json
        batches.append(batch)
    return batches


def list_attempts_for_batch(db: Session, batch_id: int) -> list:
    from app.geo_monitoring.observation_models import CollectionAttempt

    return list(
        db.execute(
            select(CollectionAttempt)
            .where(CollectionAttempt.provider_batch_id == batch_id)
            .order_by(CollectionAttempt.id.asc())
        )
        .scalars()
        .all()
    )


def refresh_batch_counters(db: Session, batch: ProviderBatch) -> ProviderBatch:
    """根据关联 QueryTask 或 Observation 终态刷新 batch 计数与状态。"""
    from app.geo_monitoring.observation_models import CURRENT_FACT_SCHEMA_VERSION, Observation

    run = db.get(MonitorRun, batch.run_id)
    if run is not None and run.fact_schema_version == CURRENT_FACT_SCHEMA_VERSION:
        attempts = list_attempts_for_batch(db, batch.id)
        observation_ids = [attempt.observation_id for attempt in attempts]
        observations = []
        if observation_ids:
            observations = list(
                db.execute(
                    select(Observation).where(Observation.id.in_(observation_ids))
                )
                .scalars()
                .all()
            )
        completed = sum(1 for obs in observations if obs.status == "success")
        failed = sum(1 for obs in observations if obs.status == "failed")
        cancelled = sum(1 for obs in observations if obs.status == "cancelled")
    else:
        tasks = batch_repo.list_tasks_for_batch(db, batch.id)
        completed = sum(1 for task in tasks if task.status == "success")
        failed = sum(1 for task in tasks if task.status == "failed")
        cancelled = sum(1 for task in tasks if task.status == "cancelled")
    batch.completed_items = completed
    batch.failed_items = failed + cancelled
    terminal = completed + failed + cancelled
    if terminal < batch.total_items:
        if batch.provider_task_id and batch.status in {"pending", "submitted"}:
            batch.status = "processing"
        return batch

    if completed == batch.total_items:
        batch.status = "completed"
    elif completed == 0 and failed + cancelled == batch.total_items:
        batch.status = "failed"
    else:
        batch.status = "partial_completed"
    return batch


def prepare_provider_batch_retry(db: Session, batch: ProviderBatch) -> None:
    """重试单个 batch：保留已成功 QueryTask，重置其余子任务与 batch 提交状态。"""
    tasks = batch_repo.list_tasks_for_batch(db, batch.id)
    for task in tasks:
        if task.status == "success":
            continue
        task.status = "queued"
        task.started_at = None
        task.completed_at = None
        task.finished_at = None
        task.error_code = None
        task.error_message = None
        task.last_error_code = None
        task.last_error_message = None
        task.provider_task_id = None
        task.provider_subtask_id = None
        task.provider_status = None
        task.provider_result_json = None
        task.provider_error_message = None
        request_json = dict(task.request_json or {})
        for key in (
            "molizhishu_task_id",
            "molizhishu_subtask_id",
            "molizhishu_status",
            "molizhishu_poll_count",
        ):
            request_json.pop(key, None)
        task.request_json = request_json

    batch.status = "pending"
    batch.provider_task_id = None
    batch.submitted_at = None
    batch.completed_at = None
    batch.raw_submit_json = None
    batch.raw_status_json = None
    batch.raw_result_json = None
    batch.error_message = None
    refresh_batch_counters(db, batch)


def batch_idempotency_key(run_id: int, batch_no: int) -> str:
    source = f"molizhishu-batch:{run_id}:{batch_no}"
    return sha256(source.encode("utf-8")).hexdigest()
