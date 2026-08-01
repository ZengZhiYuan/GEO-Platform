"""Observation 事实仓储。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.id_generator_runtime import next_segment_ids
from app.geo_monitoring.models import AIPlatform, MonitorRun, Prompt
from app.geo_monitoring.observation_models import Observation
from app.geo_monitoring.services.prompts import PromptBrandMatch


def list_observations(db: Session, run_id: int) -> list[Observation]:
    return list(
        db.execute(
            select(Observation)
            .where(Observation.run_id == run_id)
            .order_by(Observation.id.asc())
        )
        .scalars()
        .all()
    )


def create_observation_matrix(
    db: Session,
    run: MonitorRun,
    prompts: Sequence[Prompt],
    platforms: Sequence[AIPlatform],
    matches: Mapping[int, PromptBrandMatch],
) -> list[Observation]:
    """按 Prompt × Platform 预创建 Observation；空输入为幂等空操作。"""
    if not prompts or not platforms:
        return []

    existing = {
        (row.prompt_id, row.platform_code)
        for row in list_observations(db, run.id)
    }
    pairs = [
        (prompt, platform)
        for prompt in prompts
        for platform in platforms
        if (prompt.id, platform.platform_code) not in existing
    ]
    if not pairs:
        return list_observations(db, run.id)

    ids = next_segment_ids(len(pairs))
    rows = [
        Observation(
            id=fact_id,
            project_id=run.project_id,
            run_id=run.id,
            prompt_id=prompt.id,
            platform_code=platform.platform_code,
            status="pending",
            is_valid=False,
            contains_brand=matches[prompt.id].contains_brand,
            contains_brand_match_json=matches[prompt.id].evidence,
            normalization_version=run.normalization_version,
        )
        for fact_id, (prompt, platform) in zip(ids, pairs, strict=True)
    ]
    db.add_all(rows)
    return rows
