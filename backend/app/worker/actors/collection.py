"""采集 Observation 与 ProviderBatch 的 Dramatiq Actor。"""

from __future__ import annotations

import asyncio

import dramatiq

from app.geo_monitoring.collection_messages import FactTaskMessage
from app.geo_monitoring.services import collection as collection_service
from app.worker import broker as _broker  # noqa: F401


@dramatiq.actor(queue_name="collection", max_retries=0)
def collect_observation(observation_id: int, fact_schema_version: int) -> None:
    """消费 Observation 采集消息（entity_id + fact_schema_version）。"""
    message = FactTaskMessage.from_actor_args(observation_id, fact_schema_version)
    asyncio.run(
        collection_service.execute_observation(
            message.entity_id,
            fact_schema_version=message.fact_schema_version,
        )
    )


@dramatiq.actor(queue_name="collection", max_retries=0)
def collect_provider_batch(batch_id: int) -> None:
    """消费 provider batch 消息，合并提交并轮询回写 Observation + Attempt。"""
    result = asyncio.run(collection_service.execute_provider_batch(batch_id))
    if result.should_retry:
        runtime_settings = collection_service.get_runtime().settings
        delay_seconds = (
            result.retry_delay_seconds
            or runtime_settings.COLLECTION_MOLIZHISHU_POLL_DELAY_SECONDS
        )
        collect_provider_batch.send_with_options(
            args=(batch_id,),
            delay=delay_seconds * 1000,
        )


@dramatiq.actor(queue_name="collection", max_retries=0)
def backfill_failed_collections(run_id: int, job_id: str) -> None:
    """手工补录失败采集：只查询既有模力指数任务并复用现有 callback 写入路径。"""
    from app.geo_monitoring.services import collection_backfill

    asyncio.run(collection_backfill.execute_collection_backfill(run_id, job_id))
