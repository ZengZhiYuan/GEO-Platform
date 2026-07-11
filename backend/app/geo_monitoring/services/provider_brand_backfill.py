"""模力指数第三方品牌排名历史回填。

不调用真实模力指数接口、不产生费用。从历史数据中按优先级恢复排名载荷并写入
geo_answer_provider_brand_ranking，供老运行补齐结构化排名。

数据源优先级：
1. QueryTask.provider_result_json（最完整）
2. Answer.raw_response_json
3. AnswerBrandResult.context_json.provider_*（最后兜底，最多 20 条，无法完整恢复）

幂等：已存在排名行的 Answer 计入 skipped，不重复写入。回填独立于 Alembic upgrade，
不在迁移中做无界全表重计算。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.geo_monitoring.analysis.provider_rankings import (
    NORMALIZATION_VERSION,
    merge_provider_rankings,
    normalize_provider_brand_name,
    parse_provider_ranking_payload,
)
from app.geo_monitoring.models import (
    Answer,
    AnswerProviderBrandRanking,
    Brand,
    BrandAlias,
    MonitorRun,
    QueryTask,
)

_PROVIDER_NAME = "molizhishu"
_RANKING_KEYS = ("mentionPosition", "competitorRankings", "allRankings")


@dataclass
class BackfillStats:
    scanned: int = 0
    written: int = 0
    skipped: int = 0
    no_recoverable_data: int = 0
    conflicts: int = 0

    def as_dict(self) -> dict[str, int]:
        return {
            "scanned": self.scanned,
            "written": self.written,
            "skipped": self.skipped,
            "no_recoverable_data": self.no_recoverable_data,
            "conflicts": self.conflicts,
        }


def _has_ranking_keys(payload: Any) -> bool:
    return isinstance(payload, dict) and any(key in payload for key in _RANKING_KEYS)


def _data_subtree(obj: Any) -> dict[str, Any] | None:
    """在可能的信封结构中定位含排名字段的 data 子树。"""
    if not isinstance(obj, dict):
        return None
    if _has_ranking_keys(obj):
        return obj
    data = obj.get("data")
    if isinstance(data, dict) and _has_ranking_keys(data):
        return data
    result = obj.get("result")
    if isinstance(result, dict):
        return _data_subtree(result)
    return None


def _reconstruct_from_context(context: dict[str, Any]) -> dict[str, Any] | None:
    """从 AnswerBrandResult.context_json.provider_* 还原排名载荷（历史最多 20 条）。"""
    reconstructed: dict[str, Any] = {}
    if "provider_mention_position" in context:
        reconstructed["mentionPosition"] = context["provider_mention_position"]
    if "provider_competitor_rankings" in context:
        reconstructed["competitorRankings"] = context["provider_competitor_rankings"]
    if "provider_all_rankings" in context:
        reconstructed["allRankings"] = context["provider_all_rankings"]
    return reconstructed or None


def _extract_ranking_data(answer: Answer) -> dict[str, Any] | None:
    task = answer.task
    if task is not None:
        data = _data_subtree(getattr(task, "provider_result_json", None))
        if data is not None:
            return data
    data = _data_subtree(getattr(answer, "raw_response_json", None))
    if data is not None:
        return data
    # 最后兜底：目标品牌 AnswerBrandResult.context_json
    for result in answer.brand_results or []:
        context = getattr(result, "context_json", None)
        if isinstance(context, dict):
            reconstructed = _reconstruct_from_context(context)
            if reconstructed is not None:
                return reconstructed
    return None


def _load_project_brand_context(
    db: Session, project_id: int
) -> tuple[Brand | None, dict[str, int]]:
    brands = list(
        db.execute(
            select(Brand).where(
                Brand.project_id == project_id,
                Brand.status == "active",
                Brand.is_deleted.is_(False),
            )
        )
        .scalars()
        .all()
    )
    target = next((brand for brand in brands if brand.brand_type == "target"), None)
    brand_ids = [brand.id for brand in brands]
    aliases = (
        list(
            db.execute(
                select(BrandAlias).where(
                    BrandAlias.brand_id.in_(brand_ids),
                    BrandAlias.enabled.is_(True),
                    BrandAlias.is_deleted.is_(False),
                )
            )
            .scalars()
            .all()
        )
        if brand_ids
        else []
    )
    aliases_by_brand: dict[int, list[BrandAlias]] = {brand_id: [] for brand_id in brand_ids}
    for alias in aliases:
        aliases_by_brand.setdefault(alias.brand_id, []).append(alias)
    index: dict[str, int] = {}
    for brand in brands:
        norm = normalize_provider_brand_name(brand.brand_name)
        if norm and norm not in index:
            index[norm] = brand.id
        for alias in aliases_by_brand.get(brand.id, ()):
            alias_norm = normalize_provider_brand_name(alias.alias_name)
            if alias_norm and alias_norm not in index:
                index[alias_norm] = brand.id
    return target, index


def _persist_items(
    db: Session, answer_id: int, items: list, *, brand_id_by_name: dict[str, int]
) -> None:
    for item in items:
        db.add(
            AnswerProviderBrandRanking(
                answer_id=answer_id,
                provider_name=_PROVIDER_NAME,
                brand_id=item.brand_id,
                provider_brand_name=item.provider_brand_name,
                normalized_brand_name=item.normalized_brand_name,
                is_target=item.is_target,
                in_competitor_rankings=item.in_competitor_rankings,
                in_all_rankings=item.in_all_rankings,
                mention_position=item.mention_position,
                competitor_rank=item.competitor_rank,
                all_rank=item.all_rank,
                effective_rank=item.effective_rank,
                effective_rank_source=item.effective_rank_source,
                rank_conflict=item.rank_conflict,
                normalization_version=NORMALIZATION_VERSION,
            )
        )


def backfill_provider_brand_rankings(
    db: Session,
    *,
    batch_size: int = 100,
    dry_run: bool = False,
    limit: int | None = None,
) -> BackfillStats:
    """批量回填缺失的第三方品牌排名行。

    - 按 Answer.id 游标分批，扫描 collection_source=molizhishu 的运行下未软删的回答。
    - dry_run=True 时只统计不写库。
    - 已有排名行的回答计入 skipped，重复运行幂等。
    """
    stats = BackfillStats()
    brand_context_cache: dict[int, tuple[Brand | None, dict[str, int]]] = {}
    last_id = 0

    while True:
        rows = list(
            db.execute(
                select(Answer, MonitorRun.project_id)
                .join(QueryTask, QueryTask.id == Answer.task_id)
                .join(MonitorRun, MonitorRun.id == QueryTask.run_id)
                .where(
                    MonitorRun.collection_source == _PROVIDER_NAME,
                    Answer.is_deleted.is_(False),
                    Answer.id > last_id,
                )
                .order_by(Answer.id)
                .limit(batch_size)
            )
            .all()
        )
        if not rows:
            break
        for answer, project_id in rows:
            last_id = answer.id
            stats.scanned += 1
            if limit is not None and stats.scanned > limit:
                break
            existing = db.execute(
                select(AnswerProviderBrandRanking.id)
                .where(AnswerProviderBrandRanking.answer_id == answer.id)
                .limit(1)
            ).first()
            if existing:
                stats.skipped += 1
                continue
            data = _extract_ranking_data(answer)
            if data is None:
                stats.no_recoverable_data += 1
                continue
            if project_id not in brand_context_cache:
                brand_context_cache[project_id] = _load_project_brand_context(db, project_id)
            target, brand_id_by_name = brand_context_cache[project_id]
            if target is None:
                stats.no_recoverable_data += 1
                continue
            payload = parse_provider_ranking_payload(data)
            items = merge_provider_rankings(
                payload,
                brand_id_by_name=brand_id_by_name,
                target_brand_id=target.id,
                target_brand_name=target.brand_name,
            )
            if dry_run:
                # dry-run：只统计，不写库（不添加任何行，避免事务回滚语义歧义）
                stats.written += 1
                continue
            try:
                with db.begin_nested():
                    _persist_items(
                        db, answer.id, items, brand_id_by_name=brand_id_by_name
                    )
            except IntegrityError:
                stats.conflicts += 1
                continue
            stats.written += 1
        if not dry_run:
            db.commit()
        if limit is not None and stats.scanned >= limit:
            break
    return stats
