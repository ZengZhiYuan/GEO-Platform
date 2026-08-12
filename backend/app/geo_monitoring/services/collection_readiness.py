"""Read-only collection-terminal checks shared by independent Run consumers."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.geo_monitoring.models import MonitorRun, ProviderBatch
from app.geo_monitoring.observation_models import CollectionAttempt, Observation
from app.geo_monitoring.services.collection import TERMINAL_BATCH_STATUSES

ACTIVE_OBSERVATION_STATUSES = frozenset({"pending", "running"})
TERMINAL_ATTEMPT_STATUSES = frozenset(
    {"success", "failed", "cancelled", "completed", "error", "stopped"}
)
TERMINAL_COLLECTION_STATUSES = frozenset(
    {"completed", "partial_success", "failed", "cancelled"}
)


@dataclass(frozen=True)
class CollectionReadiness:
    collection_ready: bool
    observation_count: int
    attempt_count: int
    provider_batch_count: int

    def blockers_as_dict(self) -> dict[str, int]:
        return {
            "observation_count": self.observation_count,
            "attempt_count": self.attempt_count,
            "provider_batch_count": self.provider_batch_count,
        }


def inspect_collection_readiness(
    db: Session,
    run: MonitorRun,
) -> CollectionReadiness:
    """Return whether the Run collection and every collection child are terminal."""
    provider_batch_count = int(
        db.scalar(
            select(func.count())
            .select_from(ProviderBatch)
            .where(
                ProviderBatch.run_id == run.id,
                ProviderBatch.status.notin_(TERMINAL_BATCH_STATUSES),
            )
        )
        or 0
    )
    observation_count = int(
        db.scalar(
            select(func.count())
            .select_from(Observation)
            .where(
                Observation.run_id == run.id,
                Observation.status.in_(ACTIVE_OBSERVATION_STATUSES),
            )
        )
        or 0
    )
    attempt_count = int(
        db.scalar(
            select(func.count())
            .select_from(CollectionAttempt)
            .join(Observation, Observation.id == CollectionAttempt.observation_id)
            .where(
                Observation.run_id == run.id,
                or_(
                    CollectionAttempt.provider_status.is_(None),
                    CollectionAttempt.provider_status.notin_(
                        TERMINAL_ATTEMPT_STATUSES
                    ),
                ),
            )
        )
        or 0
    )
    collection_ready = (
        run.collection_status in TERMINAL_COLLECTION_STATUSES
        and observation_count == 0
        and attempt_count == 0
        and provider_batch_count == 0
    )
    return CollectionReadiness(
        collection_ready=collection_ready,
        observation_count=observation_count,
        attempt_count=attempt_count,
        provider_batch_count=provider_batch_count,
    )
