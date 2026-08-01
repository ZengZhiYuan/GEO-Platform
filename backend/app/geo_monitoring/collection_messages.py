"""采集任务消息契约：旧 QueryTask 与新 Observation 并存。"""

from __future__ import annotations

from dataclasses import dataclass

from app.geo_monitoring.observation_models import (
    CURRENT_FACT_SCHEMA_VERSION,
    MAX_FACT_ID,
    MIN_FACT_ID,
)


@dataclass(frozen=True)
class FactTaskMessage:
    """新 schema Observation 采集消息（Task 5 独立 actor 消费）。"""

    fact_schema_version: int
    entity_id: int

    def __post_init__(self) -> None:
        if (
            not isinstance(self.fact_schema_version, int)
            or isinstance(self.fact_schema_version, bool)
            or self.fact_schema_version != CURRENT_FACT_SCHEMA_VERSION
        ):
            raise ValueError(
                f"fact_schema_version must be CURRENT_FACT_SCHEMA_VERSION="
                f"{CURRENT_FACT_SCHEMA_VERSION}"
            )
        if (
            not isinstance(self.entity_id, int)
            or isinstance(self.entity_id, bool)
            or not (MIN_FACT_ID <= self.entity_id <= MAX_FACT_ID)
        ):
            raise ValueError(
                f"entity_id must be a 12-digit fact id in "
                f"[{MIN_FACT_ID}, {MAX_FACT_ID}]"
            )

    def actor_args(self) -> tuple[int, int]:
        return self.entity_id, self.fact_schema_version

    @classmethod
    def from_actor_args(
        cls, entity_id: int, fact_schema_version: int
    ) -> FactTaskMessage:
        return cls(fact_schema_version=fact_schema_version, entity_id=entity_id)
