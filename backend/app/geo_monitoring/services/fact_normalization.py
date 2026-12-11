"""Observation 品牌 / 排名 / 引用事实归一化。"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.core.id_generator_runtime import next_segment_ids
from app.geo_monitoring.analysis.brands import assign_local_rank_nos
from app.geo_monitoring.analysis.dto import RANK_SOURCE_LOCAL, RANK_SOURCE_MOLIZHISHU
from app.geo_monitoring.analysis.provider_rankings import (
    SOURCE_ALL_RANKINGS,
    SOURCE_COMPETITOR_RANKINGS,
    SOURCE_MENTION_POSITION,
    best_effective_rank_by_brand_id,
    extract_provider_ranking_payload,
    merge_provider_rankings,
    normalize_provider_brand_name,
)
from app.geo_monitoring.models import MonitorRun
from app.geo_monitoring.observation_models import (
    CURRENT_NORMALIZATION_VERSION,
    Observation,
    ObservationAnalysisState,
    ObservationBrand,
    ObservationCitation,
    RunBrandScope,
)
from app.geo_monitoring.repositories import brand_facts as brand_facts_repo
from app.geo_monitoring.repositories import observations as observation_repo
from app.geo_monitoring.repositories.brand_facts import BrandFactInput
from app.geo_monitoring.repositories.observations import ANALYSIS_STATE_UNSEEN
from app.geo_monitoring.services.brand_matcher import (
    match_brand_text,
    normalize_brand_match_text,
)
from app.geo_monitoring.services.brand_scope import parse_match_aliases_snapshot
from app.geo_monitoring.services.citation_urls import build_citation_url_match_key
from app.geo_monitoring.services.work_citation_matching import (
    normalize_work_citation_title,
)

# Run 级预加载的 AnalysisState 候选键（analyzer_code, observation_id）→ 行或 None（确认不存在）
AnalysisStatesByKey = dict[tuple[str, int], Any]


@dataclass(frozen=True)
class ClassifiedCitation:
    citation_no: int
    provider_index: int | None = None
    citation_no_source: str | None = None
    title: str | None = None
    url: str | None = None
    domain: str | None = None
    normalized_url: str | None = None
    normalized_domain: str | None = None
    source_type: str | None = None
    quoted_text: str | None = None
    site_name: str | None = None
    icon_url: str | None = None
    is_citation: bool = True


@dataclass(frozen=True)
class _FrozenMatchAlias:
    """供 match_brand_text 使用的冻结别名；历史事实默认 contains。"""

    alias_name: str
    match_mode: str = "contains"
    context_keywords: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class _ScopeMatchResult:
    scope_id: int
    is_mentioned: bool
    mention_count: int
    first_position: int | None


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
) -> None:
    observation_repo.set_observation_analysis_state(
        db,
        observation_id,
        analyzer_code=analyzer_code,
        status=status,
        analysis_version=analysis_version,
        error_code=error_code,
        error_message=error_message,
        observation_brand_id=observation_brand_id,
        existing=existing,
    )


def _commit_analysis_state_independently(
    db: Session,
    observation_id: int,
    *,
    analyzer_code: str,
    status: str,
    analysis_version: int | None = None,
    error_code: str | None = None,
    error_message: str | None = None,
) -> None:
    """短独立事务写入 AnalysisState，避免外层 rollback 吞掉失败态。"""
    factory = sessionmaker(
        bind=db.get_bind(),
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
        future=True,
    )
    with factory() as side_db:
        set_observation_analysis_state(
            side_db,
            observation_id,
            analyzer_code=analyzer_code,
            status=status,
            analysis_version=analysis_version,
            error_code=error_code,
            error_message=error_message,
        )
        side_db.commit()


def replace_brand_facts(
    db: Session,
    observation: Observation,
    facts: Sequence[BrandFactInput],
    *,
    analysis_version: int,
) -> list[ObservationBrand]:
    return brand_facts_repo.replace_brand_facts(
        db, observation, facts, analysis_version=analysis_version
    )


def replace_citation_facts(
    db: Session,
    observation_id: int,
    rows: Sequence[ObservationCitation],
) -> None:
    observation_repo.replace_citation_facts(db, observation_id, rows)


def build_citation_rows(
    classified: Sequence[ClassifiedCitation],
    *,
    classifier_version: int,
    observation_id: int,
) -> list[ObservationCitation]:
    if not classified:
        return []
    ids = next_segment_ids(len(classified))
    rows: list[ObservationCitation] = []
    for fact_id, item in zip(ids, classified, strict=True):
        match_key = build_citation_url_match_key(item.normalized_url or item.url)
        rows.append(ObservationCitation(
            id=fact_id,
            observation_id=observation_id,
            citation_no=item.citation_no,
            provider_index=item.provider_index,
            citation_no_source=item.citation_no_source,
            title=item.title,
            title_match_value=normalize_work_citation_title(item.title),
            url=item.url,
            domain=item.domain,
            normalized_url=(
                match_key.normalized_url if match_key else item.normalized_url
            ),
            normalized_domain=item.normalized_domain,
            url_match_version=match_key.version if match_key else None,
            url_match_hash=match_key.sha256 if match_key else None,
            source_type=item.source_type,
            classifier_version=classifier_version,
            quoted_text=item.quoted_text,
            site_name=item.site_name,
            icon_url=item.icon_url,
            is_citation=item.is_citation,
        ))
    return rows


def normalize_observation_citations(
    db: Session,
    observation: Observation,
    classified: Sequence[ClassifiedCitation],
    *,
    classifier_version: int,
    existing_state: Any = ANALYSIS_STATE_UNSEEN,
) -> None:
    rows = build_citation_rows(
        classified,
        classifier_version=classifier_version,
        observation_id=observation.id,
    )
    replace_citation_facts(db, observation.id, rows)
    set_observation_analysis_state(
        db,
        observation.id,
        analyzer_code="citation",
        status="success",
        analysis_version=classifier_version,
        existing=existing_state,
    )


def _configured_scopes(scopes: Sequence[RunBrandScope]) -> list[RunBrandScope]:
    return [scope for scope in scopes if scope.is_configured]


def _load_snapshot_aliases(
    scopes: Sequence[RunBrandScope],
) -> dict[int, tuple[_FrozenMatchAlias, ...] | None]:
    """解析各配置品牌的 Run 级匹配别名快照；NULL 表示上线前旧 Run。

    只读 RunBrandScope.match_aliases_snapshot，不回查当前 Brand/BrandAlias，
    也不读累计 BrandIdentityAlias。
    """
    parsed: dict[int, tuple[_FrozenMatchAlias, ...] | None] = {}
    for scope in _configured_scopes(scopes):
        items = parse_match_aliases_snapshot(scope.match_aliases_snapshot)
        if items is None:
            parsed[scope.id] = None
            continue
        canonical_key = normalize_brand_match_text(scope.display_name_snapshot)
        aliases: list[_FrozenMatchAlias] = []
        for item in items:
            if item.source == "canonical":
                continue
            if item.normalized_key == canonical_key:
                continue
            aliases.append(
                _FrozenMatchAlias(
                    alias_name=item.raw_name,
                    match_mode=item.match_mode,
                    context_keywords=list(item.context_keywords),
                )
            )
        parsed[scope.id] = tuple(aliases)
    return parsed


def _match_configured_scopes(
    db: Session,
    text: str,
    scopes: Sequence[RunBrandScope],
    *,
    snapshot_aliases: Mapping[int, tuple[_FrozenMatchAlias, ...] | None] | None = None,
) -> dict[int, _ScopeMatchResult]:
    """按 RunBrandScope 冻结快照匹配；不读 live Brand/Alias 或累计别名。"""
    configured = _configured_scopes(scopes)
    if snapshot_aliases is None:
        snapshot_aliases = _load_snapshot_aliases(configured)
    results: dict[int, _ScopeMatchResult] = {}
    for scope in configured:
        aliases = snapshot_aliases.get(scope.id)
        if aliases is None:
            raise ValueError(
                f"Run 品牌范围缺少匹配别名快照: run_id={scope.run_id} "
                f"scope_id={scope.id}"
            )
        match = match_brand_text(
            text,
            canonical_name=scope.display_name_snapshot,
            aliases=aliases,
        )
        results[scope.id] = _ScopeMatchResult(
            scope_id=scope.id,
            is_mentioned=match.matched,
            mention_count=len(match.deduped_spans),
            first_position=min((start for start, _ in match.spans), default=None),
        )
    return results


def _build_provider_name_index_from_scopes(
    db: Session,
    scopes: Sequence[RunBrandScope],
    *,
    snapshot_aliases: Mapping[int, tuple[_FrozenMatchAlias, ...] | None] | None = None,
) -> dict[str, int]:
    """normalized provider name → configured_brand_id_snapshot（Run 级快照）。"""
    configured = _configured_scopes(scopes)
    if snapshot_aliases is None:
        snapshot_aliases = _load_snapshot_aliases(configured)
    index: dict[str, int] = {}
    for scope in configured:
        brand_id = scope.configured_brand_id_snapshot
        if brand_id is None:
            continue
        candidates = [scope.display_name_snapshot]
        parsed = parse_match_aliases_snapshot(scope.match_aliases_snapshot)
        if parsed is not None:
            candidates.extend(item.raw_name for item in parsed)
        for name in candidates:
            norm = normalize_provider_brand_name(name)
            if norm and norm not in index:
                index[norm] = brand_id
    return index


def _normalize_local_brand_facts(
    db: Session,
    observation: Observation,
    *,
    scopes: Sequence[RunBrandScope],
    analysis_version: int,
    snapshot_aliases: Mapping[int, tuple[_FrozenMatchAlias, ...] | None] | None = None,
) -> list[ObservationBrand]:
    configured = _configured_scopes(scopes)
    text = observation.normalized_text or observation.raw_text or ""
    matches = _match_configured_scopes(
        db, text, configured, snapshot_aliases=snapshot_aliases
    )
    rank_items = [
        (
            scope.id,
            matches[scope.id].first_position,
            matches[scope.id].is_mentioned,
        )
        for scope in configured
    ]
    ranks = assign_local_rank_nos(rank_items)
    facts = [
        BrandFactInput(
            run_brand_scope_id=scope.id,
            is_mentioned=matches[scope.id].is_mentioned,
            mention_count=matches[scope.id].mention_count,
            first_position=matches[scope.id].first_position,
            rank_no=ranks.get(scope.id),
            rank_source=RANK_SOURCE_LOCAL if matches[scope.id].is_mentioned else None,
            rank_source_detail="first_position"
            if matches[scope.id].is_mentioned
            else None,
            in_provider_global_ranking=False,
            source_rank_json=None,
        )
        for scope in configured
    ]
    return replace_brand_facts(
        db, observation, facts, analysis_version=analysis_version
    )


def _normalize_provider_brand_facts(
    db: Session,
    observation: Observation,
    run: MonitorRun,
    *,
    scopes: Sequence[RunBrandScope],
    analysis_version: int,
    snapshot_aliases: Mapping[int, tuple[_FrozenMatchAlias, ...] | None] | None = None,
) -> list[ObservationBrand]:
    configured = _configured_scopes(scopes)
    text = observation.normalized_text or observation.raw_text or ""
    matches = _match_configured_scopes(
        db, text, configured, snapshot_aliases=snapshot_aliases
    )

    payload = extract_provider_ranking_payload(observation.raw_response_json)
    brand_id_by_name = _build_provider_name_index_from_scopes(
        db, configured, snapshot_aliases=snapshot_aliases
    )
    target_scope = next(
        (scope for scope in configured if scope.brand_role == "target"),
        None,
    )
    if target_scope is None or target_scope.configured_brand_id_snapshot is None:
        return _normalize_local_brand_facts(
            db,
            observation,
            scopes=scopes,
            analysis_version=analysis_version,
            snapshot_aliases=snapshot_aliases,
        )

    items = merge_provider_rankings(
        payload,
        brand_id_by_name=brand_id_by_name,
        target_brand_id=target_scope.configured_brand_id_snapshot,
        target_brand_name=target_scope.display_name_snapshot,
    )
    best_by_brand = best_effective_rank_by_brand_id(items)

    facts_by_scope: dict[int, BrandFactInput] = {}
    for scope in configured:
        brand_id = scope.configured_brand_id_snapshot
        if brand_id is None:
            continue
        match = matches[scope.id]
        ranking = best_by_brand.get(brand_id)
        observed_in_provider = ranking is not None and (
            ranking.in_all_rankings
            or ranking.in_competitor_rankings
            or ranking.effective_rank is not None
        )
        is_mentioned = match.is_mentioned or observed_in_provider
        detail = None
        source_rank_json = None
        in_global = False
        if ranking is not None and ranking.effective_rank is not None:
            detail = ranking.effective_rank_source
            in_global = ranking.in_all_rankings
            source_rank_json = {
                "provider_brand_name": ranking.provider_brand_name,
                "normalized_brand_name": ranking.normalized_brand_name,
                "mention_position": ranking.mention_position,
                "competitor_rank": ranking.competitor_rank,
                "all_rank": ranking.all_rank,
                "effective_rank": ranking.effective_rank,
                "effective_rank_source": ranking.effective_rank_source,
                "rank_conflict": ranking.rank_conflict,
            }
        facts_by_scope[scope.id] = BrandFactInput(
            run_brand_scope_id=scope.id,
            is_mentioned=is_mentioned,
            mention_count=match.mention_count if match.is_mentioned else (
                1 if observed_in_provider else 0
            ),
            first_position=match.first_position,
            rank_no=ranking.effective_rank if ranking is not None else None,
            rank_source=RANK_SOURCE_MOLIZHISHU
            if ranking is not None and ranking.effective_rank is not None
            else None,
            rank_source_detail=detail,
            in_provider_global_ranking=in_global,
            source_rank_json=source_rank_json,
        )

    for item in items:
        if item.brand_id is not None:
            continue
        if (
            item.effective_rank is None
            and not item.in_all_rankings
            and not item.in_competitor_rankings
        ):
            continue
        scope = brand_facts_repo.ensure_provider_only_run_brand_scope(
            db,
            run,
            display_name=item.provider_brand_name,
            normalization_version=(
                run.normalization_version or CURRENT_NORMALIZATION_VERSION
            ),
        )
        existing = facts_by_scope.get(scope.id)
        if existing is not None and existing.rank_no is not None:
            if item.effective_rank is None or existing.rank_no <= item.effective_rank:
                continue
        detail = item.effective_rank_source or (
            SOURCE_ALL_RANKINGS
            if item.in_all_rankings
            else SOURCE_COMPETITOR_RANKINGS
            if item.in_competitor_rankings
            else SOURCE_MENTION_POSITION
        )
        facts_by_scope[scope.id] = BrandFactInput(
            run_brand_scope_id=scope.id,
            is_mentioned=True,
            mention_count=1,
            first_position=None,
            rank_no=item.effective_rank,
            rank_source=RANK_SOURCE_MOLIZHISHU,
            rank_source_detail=detail,
            in_provider_global_ranking=item.in_all_rankings,
            source_rank_json={
                "provider_brand_name": item.provider_brand_name,
                "normalized_brand_name": item.normalized_brand_name,
                "mention_position": item.mention_position,
                "competitor_rank": item.competitor_rank,
                "all_rank": item.all_rank,
                "effective_rank": item.effective_rank,
                "effective_rank_source": item.effective_rank_source,
                "rank_conflict": item.rank_conflict,
            },
        )

    return replace_brand_facts(
        db,
        observation,
        list(facts_by_scope.values()),
        analysis_version=analysis_version,
    )


def normalize_observation_brand_facts(
    db: Session,
    observation: Observation,
    *,
    collection_source: str,
    analysis_version: int,
    commit_failed_state: bool = True,
    run: MonitorRun | None = None,
    scopes: Sequence[RunBrandScope] | None = None,
    snapshot_aliases: Mapping[int, tuple[_FrozenMatchAlias, ...] | None] | None = None,
    existing_state: Any = ANALYSIS_STATE_UNSEEN,
) -> list[ObservationBrand]:
    if run is None:
        run = db.get(MonitorRun, observation.run_id)
        if run is None:
            raise ValueError(f"run not found for observation {observation.id}")
    if scopes is None:
        scopes = brand_facts_repo.list_run_brand_scopes(db, run.id)
        if not scopes:
            scopes = brand_facts_repo.freeze_run_brand_scope(db, run)

    try:
        if collection_source == "molizhishu":
            rows = _normalize_provider_brand_facts(
                db,
                observation,
                run,
                scopes=scopes,
                analysis_version=analysis_version,
                snapshot_aliases=snapshot_aliases,
            )
        else:
            rows = _normalize_local_brand_facts(
                db,
                observation,
                scopes=scopes,
                analysis_version=analysis_version,
                snapshot_aliases=snapshot_aliases,
            )
        set_observation_analysis_state(
            db,
            observation.id,
            analyzer_code="brand",
            status="success",
            analysis_version=analysis_version,
            existing=existing_state,
        )
        return rows
    except Exception as exc:  # noqa: BLE001 — analyzer 失败写入状态
        if commit_failed_state:
            _commit_analysis_state_independently(
                db,
                observation.id,
                analyzer_code="brand",
                status="failed",
                analysis_version=analysis_version,
                error_code=type(exc).__name__,
                error_message=str(exc)[:500],
            )
        raise


def normalize_run_observation_facts(db: Session, run_id: int) -> None:
    """分析阶段：对新 schema Run 的成功 Observation 写入品牌/引用事实。

    域名 LLM 分类应在调用方事务外完成；此处仅用规则/已有 source_type 冻结。
    brand 与 citation 使用独立 SAVEPOINT：一方失败只回滚自身残缺行，并独立提交
    对应 analyzer 的 failed AnalysisState，不互相撤销已成功事实。
    """
    from app.geo_monitoring.observation_models import CURRENT_FACT_SCHEMA_VERSION
    from app.geo_monitoring.services.domain_source_types import (
        CURRENT_CITATION_CLASSIFIER_VERSION,
        build_classified_observation_citations,
    )

    run = db.get(MonitorRun, run_id)
    if run is None or run.fact_schema_version != CURRENT_FACT_SCHEMA_VERSION:
        return

    observations = list(
        db.execute(
            select(Observation).where(
                Observation.run_id == run_id,
                Observation.status == "success",
            )
        )
        .scalars()
        .all()
    )
    if not observations:
        return
    observation_ids = [observation.id for observation in observations]
    collection_source = run.collection_source or "official"
    analysis_version = run.normalization_version or CURRENT_NORMALIZATION_VERSION

    # Run 级预加载：品牌 scope、Run 级匹配快照、引用骨架、brand/citation
    # AnalysisState 各查一次；候选键全覆盖（未命中即确认不存在），
    # 不在 Observation 循环内重复查询。
    scopes = brand_facts_repo.list_run_brand_scopes(db, run.id)
    if not scopes:
        scopes = brand_facts_repo.freeze_run_brand_scope(db, run)
    snapshot_aliases = _load_snapshot_aliases(scopes)
    citations_by_observation: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for citation in db.execute(
        select(ObservationCitation).where(
            ObservationCitation.observation_id.in_(observation_ids or [-1])
        )
    ).scalars().all():
        citations_by_observation[citation.observation_id].append(
            {
                "citation_no": citation.citation_no,
                "provider_index": citation.provider_index,
                "citation_no_source": citation.citation_no_source,
                "title": citation.title,
                "url": citation.url,
                "domain": citation.domain,
                "normalized_url": citation.normalized_url,
                "normalized_domain": citation.normalized_domain,
                "source_type": citation.source_type,
                "quoted_text": citation.quoted_text,
                "site_name": citation.site_name,
                "icon_url": citation.icon_url,
                "is_citation": citation.is_citation,
            }
        )
    analysis_states: AnalysisStatesByKey = {}
    for state_row in db.execute(
        select(ObservationAnalysisState).where(
            ObservationAnalysisState.observation_id.in_(observation_ids or [-1]),
            ObservationAnalysisState.analyzer_code.in_(["brand", "citation"]),
            ObservationAnalysisState.observation_brand_id.is_(None),
        )
    ).scalars().all():
        analysis_states[(state_row.analyzer_code, state_row.observation_id)] = state_row
    for observation_id in observation_ids:
        analysis_states.setdefault(("brand", observation_id), None)
        analysis_states.setdefault(("citation", observation_id), None)

    def _existing_state(analyzer_code: str, observation_id: int) -> Any:
        return analysis_states.get((analyzer_code, observation_id), ANALYSIS_STATE_UNSEEN)

    for observation in observations:
        observation_id = observation.id
        try:
            with db.begin_nested():
                normalize_observation_brand_facts(
                    db,
                    observation,
                    collection_source=collection_source,
                    analysis_version=analysis_version,
                    commit_failed_state=False,
                    run=run,
                    scopes=scopes,
                    snapshot_aliases=snapshot_aliases,
                    existing_state=_existing_state("brand", observation_id),
                )
        except Exception as exc:  # noqa: BLE001 — brand savepoint 已回滚
            _commit_analysis_state_independently(
                db,
                observation_id,
                analyzer_code="brand",
                status="failed",
                analysis_version=analysis_version,
                error_code=type(exc).__name__,
                error_message=str(exc)[:500],
            )
            # 品牌失败仍尝试引用归一化（独立 savepoint）
        try:
            with db.begin_nested():
                existing = citations_by_observation.get(observation.id, ())
                classified = build_classified_observation_citations(existing)
                if classified:
                    normalize_observation_citations(
                        db,
                        observation,
                        classified,
                        classifier_version=CURRENT_CITATION_CLASSIFIER_VERSION,
                        existing_state=_existing_state("citation", observation_id),
                    )
                else:
                    set_observation_analysis_state(
                        db,
                        observation.id,
                        analyzer_code="citation",
                        status="success",
                        analysis_version=CURRENT_CITATION_CLASSIFIER_VERSION,
                        existing=_existing_state("citation", observation_id),
                    )
        except Exception as exc:  # noqa: BLE001 — citation savepoint 已回滚
            _commit_analysis_state_independently(
                db,
                observation_id,
                analyzer_code="citation",
                status="failed",
                analysis_version=CURRENT_CITATION_CLASSIFIER_VERSION,
                error_code=type(exc).__name__,
                error_message=str(exc)[:500],
            )
            continue
