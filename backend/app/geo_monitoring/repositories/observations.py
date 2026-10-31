"""Observation 事实仓储。"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from app.core.id_generator_runtime import next_segment_id, next_segment_ids
from app.core.timezone import now_store
from app.geo_monitoring.models import AIPlatform, MonitorRun, Prompt
from app.geo_monitoring.observation_models import (
    BrandSentimentPhrase,
    CollectionAttempt,
    Observation,
    ObservationAnalysisState,
    ObservationBrand,
    ObservationCitation,
    PlatformInsight,
)
from app.geo_monitoring.services.prompts import PromptBrandMatch
from app.geo_monitoring.source_article_models import (
    BrandSentimentPhraseCitation,
)

# AnalysisState 预加载三态：行对象=已存在；None=已确认不存在；该哨兵=未预加载（默认查询）
ANALYSIS_STATE_UNSEEN: Any = object()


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


def get_by_id(db: Session, observation_id: int) -> Observation | None:
    return db.get(Observation, observation_id)


def count_observations_by_status(db: Session, run_id: int) -> Counter[str]:
    rows = db.execute(
        select(Observation.status, func.count())
        .where(Observation.run_id == run_id)
        .group_by(Observation.status)
    ).all()
    return Counter({status: count for status, count in rows})


def count_valid_observations(db: Session, run_id: int) -> int:
    return (
        db.scalar(
            select(func.count())
            .select_from(Observation)
            .where(
                Observation.run_id == run_id,
                Observation.status == "success",
                Observation.is_valid.is_(True),
            )
        )
        or 0
    )



def next_attempt_no(db: Session, observation_id: int) -> int:
    current = db.scalar(
        select(func.max(CollectionAttempt.attempt_no)).where(
            CollectionAttempt.observation_id == observation_id
        )
    )
    return int(current or 0) + 1


def build_observation_error_summary(db: Session, run_id: int) -> str | None:
    """汇总失败 Observation 最近一次 Attempt 的错误码与消息。"""
    observations = list(
        db.execute(
            select(Observation)
            .where(Observation.run_id == run_id, Observation.status == "failed")
            .order_by(Observation.id.asc())
        )
        .scalars()
        .all()
    )
    if not observations:
        return None
    parts: list[str] = []
    for observation in observations:
        attempt = db.execute(
            select(CollectionAttempt)
            .where(CollectionAttempt.observation_id == observation.id)
            .order_by(CollectionAttempt.attempt_no.desc())
            .limit(1)
        ).scalar_one_or_none()
        if attempt is None:
            reason = (observation.invalid_reason or "").strip()
            parts.append(reason or "failed")
            continue
        code = attempt.error_code or "unknown"
        message = (attempt.error_message or "").strip()
        parts.append(f"{code}: {message}" if message else code)
    return "; ".join(parts)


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


def replace_rows_for_observation(
    db: Session,
    model: Any,
    observation_id: int,
    rows: Sequence[Any],
) -> None:
    """按 Observation 整体替换子事实行（短事务内幂等重建）。"""
    db.execute(delete(model).where(model.observation_id == observation_id))
    if rows:
        db.add_all(list(rows))
    db.flush()


def phrase_ids_for_observation(observation_id: int):
    """Observation 下全部评价词 ID 子查询（供关联失效复用）。"""
    return (
        select(BrandSentimentPhrase.id)
        .join(
            ObservationBrand,
            ObservationBrand.id == BrandSentimentPhrase.observation_brand_id,
        )
        .where(ObservationBrand.observation_id == observation_id)
    )


def invalidate_phrase_citations_for_observation(
    db: Session,
    observation_id: int,
) -> None:
    """引用整体替换前清除该回答的当前关联与解析元数据。

    只删除“当前关联”和可重建的解析状态，不改评价词方向、sentiment_label
    或任何数值指标；后续由评价词保存路径重新发布。
    """
    phrase_ids = phrase_ids_for_observation(observation_id)
    db.execute(
        delete(BrandSentimentPhraseCitation).where(
            BrandSentimentPhraseCitation.observation_id == observation_id
        )
    )
    db.execute(
        update(BrandSentimentPhrase)
        .where(BrandSentimentPhrase.id.in_(phrase_ids))
        .values(citation_resolution_json=None)
    )


def replace_citation_facts(
    db: Session,
    observation_id: int,
    rows: Sequence[ObservationCitation],
) -> None:
    # citation_id 整体替换会让旧关联指向已删除引用，必须先失效。
    invalidate_phrase_citations_for_observation(db, observation_id)
    replace_rows_for_observation(db, ObservationCitation, observation_id, rows)


def set_observation_analysis_state(
    db: Session,
    observation_id: int,
    *,
    analyzer_code: str,
    status: str,
    analysis_version: int | None = None,
    error_code: str | None = None,
    error_message: str | None = None,
    observation_brand_id: int | None = None,
    existing: Any = ANALYSIS_STATE_UNSEEN,
) -> ObservationAnalysisState:
    """Upsert Observation 级（或品牌级）analyzer 状态。

    批量场景可注入已预加载的 ``existing`` 行避免逐条 SELECT：
    传行对象按行更新；传 ``None`` 表示已确认不存在、直接插入；
    不传则按唯一键查询后 upsert（默认）。
    """
    now = now_store()
    if existing is ANALYSIS_STATE_UNSEEN:
        query = select(ObservationAnalysisState).where(
            ObservationAnalysisState.observation_id == observation_id,
            ObservationAnalysisState.analyzer_code == analyzer_code,
        )
        if observation_brand_id is None:
            query = query.where(
                ObservationAnalysisState.observation_brand_id.is_(None)
            )
        else:
            query = query.where(
                ObservationAnalysisState.observation_brand_id
                == observation_brand_id
            )
        existing = db.execute(query).scalar_one_or_none()
    if existing is None:
        existing = ObservationAnalysisState(
            id=next_segment_id(),
            observation_id=observation_id,
            observation_brand_id=observation_brand_id,
            analyzer_code=analyzer_code,
            status=status,
            analysis_version=analysis_version,
            error_code=error_code,
            error_message=error_message,
            started_at=now,
            finished_at=now if status in {"success", "failed", "skipped"} else None,
        )
        db.add(existing)
    else:
        existing.status = status
        existing.analysis_version = analysis_version
        existing.error_code = error_code
        existing.error_message = error_message
        if existing.started_at is None:
            existing.started_at = now
        if status in {"success", "failed", "skipped"}:
            existing.finished_at = now
    db.flush()
    return existing


def list_observation_brands(
    db: Session, observation_id: int
) -> list[ObservationBrand]:
    return list(
        db.execute(
            select(ObservationBrand)
            .where(ObservationBrand.observation_id == observation_id)
            .order_by(ObservationBrand.id.asc())
        )
        .scalars()
        .all()
    )


def replace_sentiment_phrases_for_brand(
    db: Session,
    observation_brand_id: int,
    rows: Sequence[BrandSentimentPhrase],
) -> None:
    """按 ObservationBrand 整体替换情感评价词（短事务内幂等重建）。

    先删除被替换评价词的当前引用关联，避免 phrase_id 重建后留下悬挂关联。
    """
    phrase_ids = select(BrandSentimentPhrase.id).where(
        BrandSentimentPhrase.observation_brand_id == observation_brand_id
    )
    db.execute(
        delete(BrandSentimentPhraseCitation).where(
            BrandSentimentPhraseCitation.phrase_id.in_(phrase_ids)
        )
    )
    db.execute(
        delete(BrandSentimentPhrase).where(
            BrandSentimentPhrase.observation_brand_id == observation_brand_id
        )
    )
    if rows:
        db.add_all(list(rows))
    db.flush()


def upsert_platform_insight(
    db: Session,
    *,
    run_id: int,
    platform_code: str,
    insight_code: str,
    analysis_version: int,
    status: str,
    content_json: dict[str, Any] | None,
    model_provider: str | None = None,
    model_name: str | None = None,
    error_code: str | None = None,
    error_message: str | None = None,
) -> PlatformInsight:
    existing = db.execute(
        select(PlatformInsight).where(
            PlatformInsight.run_id == run_id,
            PlatformInsight.platform_code == platform_code,
            PlatformInsight.insight_code == insight_code,
            PlatformInsight.analysis_version == analysis_version,
        )
    ).scalar_one_or_none()
    if existing is None:
        existing = PlatformInsight(
            id=next_segment_id(),
            run_id=run_id,
            platform_code=platform_code,
            insight_code=insight_code,
            analysis_version=analysis_version,
            status=status,
            content_json=content_json,
            model_provider=model_provider,
            model_name=model_name,
            error_code=error_code,
            error_message=error_message,
        )
        db.add(existing)
    else:
        existing.status = status
        existing.content_json = content_json
        existing.model_provider = model_provider
        existing.model_name = model_name
        existing.error_code = error_code
        existing.error_message = error_message
    db.flush()
    return existing
