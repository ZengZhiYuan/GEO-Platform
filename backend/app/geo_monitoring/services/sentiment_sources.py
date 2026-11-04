"""评价词证据标记的确定性解析与来源关联。

本模块的解析部分是纯函数：不访问数据库、HTTP 或 LLM。只确认
``evidence_text`` 内完整的 ASCII ``[citation:正整数]`` 标记；参考资料标记
仅记录为未验证，不进入直接来源统计。
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy import delete, distinct, func, select
from sqlalchemy.orm import Session

from app.core.timezone import now_store
from app.geo_monitoring.analysis.metrics import compute_rate
from app.geo_monitoring.models import MonitorProject
from app.geo_monitoring.observation_models import (
    BrandSentimentPhrase,
    Observation,
    ObservationBrand,
    ObservationCitation,
    RunBrandScope,
)
from app.geo_monitoring.repositories import observations as observation_repo
from app.geo_monitoring.sentiment_source_schemas import (
    MARKER_KIND_CITATION,
    MARKER_KIND_REFERENCE,
    MATCH_METHOD_EVIDENCE_MARKER,
    NUMBERING_ADAPTER_INDEX,
    NUMBERING_GENERATED,
    NUMBERING_PROVIDER_INDEX,
    REASON_AMBIGUOUS_CITATION_NO,
    REASON_CITATION_NO_UNKNOWN,
    REASON_CITATION_REFERENCE_ONLY,
    REASON_CITATION_URL_INVALID,
    REASON_CITATION_URL_MISSING,
    REASON_EVIDENCE_EMPTY,
    REASON_EVIDENCE_NOT_IN_ANSWER,
    REASON_INVALID_MARKER,
    REASON_NUMBERING_UNVERIFIED,
    REASON_REFERENCE_MARKER_UNVERIFIED,
    REASON_RESOLVER_ERROR,
    REASON_TENANT_SCOPE_MISSING,
    RESOLVER_VERSION,
    STATUS_AMBIGUOUS,
    STATUS_FAILED,
    STATUS_NO_MARKER,
    STATUS_PARTIAL,
    STATUS_RESOLVED,
    STATUS_UNRESOLVED,
    CitationCandidate,
    MarkerIssue,
    MarkerMatch,
    MarkerOccurrence,
    MarkerResolution,
    PhraseSourceCitation,
    PhraseSourceItem,
    PhraseSourcePage,
    PhraseSourceQuery,
    PhraseSourceSummary,
)
from app.geo_monitoring.services.analysis_guard import (
    AnalysisExecutionFenced,
    require_execution_token,
)
from app.geo_monitoring.services.citation_urls import (
    build_citation_url_match_key,
)
from app.geo_monitoring.source_article_models import (
    BrandSentimentPhraseCitation,
)

_VALID_MARKER_RE = re.compile(r"\[(citation|reference):([1-9][0-9]*)\]")
_MARKERISH_RE = re.compile(r"\[(citation|reference):([^\[\]]*)\]")
_OPEN_MARKER_RE = re.compile(r"\[(citation|reference):")
_ADJACENT_MARKERS_RE = re.compile(
    r"[ \t]*(?:[。！？.!?][ \t]*)?"
    r"((?:\[(?:citation|reference):[^\[\]\r\n\v\f\x1c-\x1e\x85\u2028\u2029]*\][ \t]*)*"
    r"(?:\[(?:citation|reference):)?)"
)
_MAX_MARKER_NO = 2**31 - 1  # 对应关联表的 Integer 列

_TRUSTED_NUMBERING_SOURCES = frozenset(
    {NUMBERING_PROVIDER_INDEX, NUMBERING_ADAPTER_INDEX}
)


def _sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def hash_text(value: str | None) -> str:
    """对输入文本做稳定 SHA-256（NULL 与空串均按空串处理）。"""
    return _sha256_text(value or "")


def citation_set_hash(candidates: Sequence[CitationCandidate]) -> str:
    """引用集合指纹：排序固定、序列化稳定，不包含时间或数据库状态。"""
    payload = [
        {
            "citation_id": item.citation_id,
            "observation_id": item.observation_id,
            "original_no": item.original_no,
            "citation_no": item.citation_no,
            "numbering_source": item.numbering_source,
            "is_citation": item.is_citation,
            "url": (item.url or "").strip() or None,
        }
        for item in sorted(candidates, key=lambda row: row.citation_id)
    ]
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return _sha256_text(encoded)


def _matchable_original_no(candidate: CitationCandidate) -> int | None:
    """可信匹配编号。

    - ``provider_index`` / ``adapter_index``：直接使用其原始编号；
    - ``generated``：仅当仍保留 Provider 原始编号时按该编号匹配；递增后的
      落库编号本身永不被当作可信编号；
    - 旧行（来源 NULL）一律不可信。
    """
    if candidate.original_no is None:
        return None
    if candidate.numbering_source in _TRUSTED_NUMBERING_SOURCES:
        return candidate.original_no
    if candidate.numbering_source == NUMBERING_GENERATED:
        return candidate.original_no
    return None


def _issue(
    issues: list[MarkerIssue],
    marker_no: int | None,
    marker_kind: str,
    reason: str,
) -> None:
    issues.append(
        MarkerIssue(
            marker_no=marker_no,
            marker_kind=marker_kind,
            reason=reason,
        )
    )


def _dedupe_issues(issues: Sequence[MarkerIssue]) -> tuple[MarkerIssue, ...]:
    seen: set[tuple[int | None, str, str]] = set()
    result: list[MarkerIssue] = []
    for item in issues:
        key = (item.marker_no, item.marker_kind, item.reason)
        if key in seen:
            continue
        seen.add(key)
        result.append(item)
    return tuple(result)


def _invalid_marker_issues(evidence: str) -> list[MarkerIssue]:
    """记录非法/残缺标记；合法标记不在此列。"""
    issues: list[MarkerIssue] = []
    markerish_spans: list[tuple[int, int]] = []
    for match in _MARKERISH_RE.finditer(evidence):
        markerish_spans.append((match.start(), match.end()))
        if _VALID_MARKER_RE.fullmatch(match.group(0)) is not None:
            continue
        _issue(
            issues,
            None,
            match.group(1),
            REASON_INVALID_MARKER,
        )
    # 未闭合的 ``[citation:`` / ``[reference:`` 同样作为残缺标记记录。
    for match in _OPEN_MARKER_RE.finditer(evidence):
        start = match.start()
        if any(start >= span_start and start < span_end for span_start, span_end in markerish_spans):
            continue
        _issue(issues, None, match.group(1), REASON_INVALID_MARKER)
    return issues


def _resolution(
    *,
    status: str,
    matches: Sequence[MarkerMatch],
    issues: Sequence[MarkerIssue],
    evidence_hash: str,
    answer_text_hash: str,
    citation_hash: str,
) -> MarkerResolution:
    return MarkerResolution(
        status=status,
        matches=tuple(matches),
        issues=_dedupe_issues(issues),
        evidence_hash=evidence_hash,
        answer_text_hash=answer_text_hash,
        citation_set_hash=citation_hash,
        resolver_version=RESOLVER_VERSION,
        matched_numbers=tuple(sorted({item.marker_no for item in matches})),
    )


def resolve_evidence_markers(
    *,
    evidence_text: str,
    answer_text: str,
    citations: Sequence[CitationCandidate],
) -> MarkerResolution:
    """优先解析证据内标记，其次解析唯一证据在原回答中的紧邻标记。"""
    evidence = evidence_text or ""
    answer = answer_text or ""
    candidates = tuple(citations)
    evidence_hash = _sha256_text(evidence)
    answer_hash = _sha256_text(answer)
    citation_hash = citation_set_hash(candidates)

    evidence_value = evidence.strip()
    if not evidence_value:
        return _resolution(
            status=STATUS_UNRESOLVED,
            matches=(),
            issues=[
                MarkerIssue(
                    marker_no=None,
                    marker_kind=MARKER_KIND_CITATION,
                    reason=REASON_EVIDENCE_EMPTY,
                )
            ],
            evidence_hash=evidence_hash,
            answer_text_hash=answer_hash,
            citation_hash=citation_hash,
        )
    evidence_start = answer.find(evidence_value)
    if evidence_start < 0:
        return _resolution(
            status=STATUS_UNRESOLVED,
            matches=(),
            issues=[
                MarkerIssue(
                    marker_no=None,
                    marker_kind=MARKER_KIND_CITATION,
                    reason=REASON_EVIDENCE_NOT_IN_ANSWER,
                )
            ],
            evidence_hash=evidence_hash,
            answer_text_hash=answer_hash,
            citation_hash=citation_hash,
        )

    marker_text = evidence
    marker_field = "evidence_text"
    marker_offset = 0
    valid_markers = list(_VALID_MARKER_RE.finditer(marker_text))
    issues = _invalid_marker_issues(marker_text)
    if (
        not valid_markers
        and not issues
        and answer.find(evidence_value, evidence_start + 1) < 0
    ):
        # 只读取紧随唯一命中的同一行标记，不跳过正文去寻找下一个引用。
        adjacent = _ADJACENT_MARKERS_RE.match(
            answer, evidence_start + len(evidence_value)
        )
        if adjacent is not None and adjacent.group(1):
            marker_text = adjacent.group(1)
            marker_field = "answer_text"
            marker_offset = adjacent.start(1)
            valid_markers = list(_VALID_MARKER_RE.finditer(marker_text))
            issues = _invalid_marker_issues(marker_text)

    if not valid_markers:
        return _resolution(
            status=STATUS_UNRESOLVED if issues else STATUS_NO_MARKER,
            matches=(),
            issues=issues,
            evidence_hash=evidence_hash,
            answer_text_hash=answer_hash,
            citation_hash=citation_hash,
        )

    matchable_by_no: dict[int, list[CitationCandidate]] = defaultdict(list)
    for candidate in candidates:
        original_no = _matchable_original_no(candidate)
        if original_no is not None:
            matchable_by_no[original_no].append(candidate)

    matched_by_no: dict[int, MarkerMatch] = {}

    for marker in valid_markers:
        kind = marker.group(1)
        digits = marker.group(2)
        marker_no = int(digits) if len(digits) <= 10 else None
        if marker_no is None or marker_no > _MAX_MARKER_NO:
            _issue(issues, None, kind, REASON_INVALID_MARKER)
            continue
        occurrence = MarkerOccurrence(
            start=marker_offset + marker.start(),
            end=marker_offset + marker.end(),
            field=marker_field,
        )

        if kind == MARKER_KIND_REFERENCE:
            _issue(
                issues,
                marker_no,
                MARKER_KIND_REFERENCE,
                REASON_REFERENCE_MARKER_UNVERIFIED,
            )
            continue

        group = matchable_by_no.get(marker_no, [])
        if not group:
            stored_unverified = any(
                candidate.citation_no == marker_no
                and candidate.numbering_source not in _TRUSTED_NUMBERING_SOURCES
                for candidate in candidates
            )
            _issue(
                issues,
                marker_no,
                MARKER_KIND_CITATION,
                REASON_NUMBERING_UNVERIFIED
                if stored_unverified
                else REASON_CITATION_NO_UNKNOWN,
            )
            continue

        url_values = {
            value
            for candidate in group
            if (value := (candidate.url or "").strip())
        }
        if len(url_values) > 1:
            # 同一上游编号指向多个 URL：保守标记歧义，不任意选择来源。
            _issue(
                issues,
                marker_no,
                MARKER_KIND_CITATION,
                REASON_AMBIGUOUS_CITATION_NO,
            )
            continue
        if not url_values:
            _issue(
                issues,
                marker_no,
                MARKER_KIND_CITATION,
                REASON_CITATION_URL_MISSING,
            )
            continue

        raw_url = next(iter(url_values))
        match_key = build_citation_url_match_key(raw_url)
        if match_key is None:
            _issue(
                issues,
                marker_no,
                MARKER_KIND_CITATION,
                REASON_CITATION_URL_INVALID,
            )
            continue

        same_url = [
            candidate
            for candidate in group
            if (candidate.url or "").strip() == raw_url
        ]
        direct = [candidate for candidate in same_url if candidate.is_citation]
        if not direct:
            _issue(
                issues,
                marker_no,
                MARKER_KIND_CITATION,
                REASON_CITATION_REFERENCE_ONLY,
            )
            continue

        chosen = min(direct, key=lambda candidate: candidate.citation_id)
        existing = matched_by_no.get(marker_no)
        if existing is None:
            matched_by_no[marker_no] = MarkerMatch(
                marker_no=marker_no,
                marker_kind=MARKER_KIND_CITATION,
                citation_id=chosen.citation_id,
                citation_no=chosen.citation_no,
                url=match_key.normalized_url,
                occurrences=(occurrence,),
            )
        else:
            matched_by_no[marker_no] = MarkerMatch(
                marker_no=existing.marker_no,
                marker_kind=existing.marker_kind,
                citation_id=existing.citation_id,
                citation_no=existing.citation_no,
                url=existing.url,
                occurrences=existing.occurrences + (occurrence,),
            )

    matches = [
        matched_by_no[marker_no] for marker_no in sorted(matched_by_no)
    ]
    if matches and not issues:
        status = STATUS_RESOLVED
    elif matches:
        status = STATUS_PARTIAL
    elif issues and all(
        item.reason == REASON_AMBIGUOUS_CITATION_NO for item in issues
    ):
        status = STATUS_AMBIGUOUS
    else:
        status = STATUS_UNRESOLVED

    return _resolution(
        status=status,
        matches=matches,
        issues=issues,
        evidence_hash=evidence_hash,
        answer_text_hash=answer_hash,
        citation_hash=citation_hash,
    )


def resolution_metadata(
    resolution: MarkerResolution,
    *,
    generation: int,
) -> dict[str, Any]:
    """把纯函数结果转为评价词表保存的解析元数据（不含 URL/关联 ID）。"""
    return {
        "status": resolution.status,
        "resolver_version": resolution.resolver_version,
        "generation": generation,
        "evidence_hash": resolution.evidence_hash,
        "answer_text_hash": resolution.answer_text_hash,
        "citation_set_hash": resolution.citation_set_hash,
        "matched_count": len(resolution.matches),
        "matched_numbers": list(resolution.matched_numbers),
        "issues": [
            {
                "marker_no": item.marker_no,
                "marker_kind": item.marker_kind,
                "reason": item.reason,
            }
            for item in resolution.issues
        ],
    }


def failed_resolution_metadata(
    *,
    evidence_text: str,
    answer_text: str,
    citation_hash: str,
    generation: int,
    error_class: str,
) -> dict[str, Any]:
    """解析内部异常的脱敏失败元数据（只保留异常类名与稳定原因码）。"""
    return {
        "status": STATUS_FAILED,
        "resolver_version": RESOLVER_VERSION,
        "generation": generation,
        "evidence_hash": hash_text(evidence_text),
        "answer_text_hash": hash_text(answer_text),
        "citation_set_hash": citation_hash,
        "matched_count": 0,
        "matched_numbers": [],
        "issues": [
            {
                "marker_no": None,
                "marker_kind": MARKER_KIND_CITATION,
                "reason": REASON_RESOLVER_ERROR,
            }
        ],
        "error_class": error_class,
    }


def unavailable_resolution_metadata(
    *,
    evidence_text: str,
    answer_text: str,
    citation_hash: str,
    generation: int,
    reason: str,
) -> dict[str, Any]:
    """无法进入解析的处理结果（如缺少项目租户、跨回答）。"""
    return {
        "status": STATUS_UNRESOLVED,
        "resolver_version": RESOLVER_VERSION,
        "generation": generation,
        "evidence_hash": hash_text(evidence_text),
        "answer_text_hash": hash_text(answer_text),
        "citation_set_hash": citation_hash,
        "matched_count": 0,
        "matched_numbers": [],
        "issues": [
            {
                "marker_no": None,
                "marker_kind": MARKER_KIND_CITATION,
                "reason": reason,
            }
        ],
    }


def _candidate_from_row(row: ObservationCitation) -> CitationCandidate:
    """按落库编号来源构造可信原始编号；旧行不提升为可信。"""
    source = row.citation_no_source
    original_no: int | None
    if source == NUMBERING_PROVIDER_INDEX:
        original_no = (
            row.provider_index if row.provider_index is not None else row.citation_no
        )
    elif source == NUMBERING_ADAPTER_INDEX:
        # 适配器显式编号未避重时等于落库编号；避重行来源会标为 generated。
        original_no = row.provider_index if row.provider_index is not None else row.citation_no
    elif source == NUMBERING_GENERATED:
        # 仅当 Provider 原始编号仍被保留时可按该编号匹配；递增后的落库编号
        # 本身不进入可信集合。
        original_no = row.provider_index
    else:
        original_no = None
    return CitationCandidate(
        citation_id=row.id,
        observation_id=row.observation_id,
        original_no=original_no,
        citation_no=row.citation_no,
        numbering_source=source,
        is_citation=bool(row.is_citation),
        url=row.normalized_url or row.url,
    )


def load_citation_candidates(
    db: Session,
    observation_id: int,
) -> tuple[CitationCandidate, ...]:
    rows = list(
        db.execute(
            select(ObservationCitation)
            .where(ObservationCitation.observation_id == observation_id)
            .order_by(
                ObservationCitation.citation_no.asc(),
                ObservationCitation.id.asc(),
            )
        ).scalars()
    )
    return tuple(_candidate_from_row(row) for row in rows)


def _next_generation(phrase: BrandSentimentPhrase) -> int:
    previous = phrase.citation_resolution_json
    if not isinstance(previous, dict):
        return 1
    try:
        return max(int(previous.get("generation") or 0), 0) + 1
    except (TypeError, ValueError):
        return 1


def _load_observation_context(
    db: Session,
    observation_brand_id: int,
) -> tuple[ObservationBrand, Observation, MonitorProject | None] | None:
    brand = db.get(ObservationBrand, observation_brand_id)
    if brand is None:
        return None
    observation = db.get(Observation, brand.observation_id)
    if observation is None:
        return None
    project = db.get(MonitorProject, observation.project_id)
    return brand, observation, project


def _write_unavailable_metadata(
    phrases: Sequence[BrandSentimentPhrase],
    *,
    answer_text: str,
    citation_hash: str,
    reason: str,
) -> None:
    for phrase in phrases:
        phrase.citation_resolution_json = unavailable_resolution_metadata(
            evidence_text=phrase.evidence_text,
            answer_text=answer_text,
            citation_hash=citation_hash,
            generation=_next_generation(phrase),
            reason=reason,
        )


def rebuild_brand_phrase_sources(
    db: Session,
    *,
    observation_brand_id: int,
    execution_token: str | None,
) -> None:
    """重建一个品牌的当前评价词 → 引用关联。

    调用方必须已处于该 Run 的写保护事务中；本函数不 commit。内部异常只隔离
    为 ``failed`` 解析元数据，``AnalysisExecutionFenced`` 始终向外抛出。
    """
    context = _load_observation_context(db, observation_brand_id)
    if context is None:
        return
    _brand, observation, project = context
    phrases = list(
        db.execute(
            select(BrandSentimentPhrase)
            .where(BrandSentimentPhrase.observation_brand_id == observation_brand_id)
            .order_by(BrandSentimentPhrase.id.asc())
        ).scalars()
    )
    if not phrases:
        return

    # 先校验执行权：失去 token 的旧执行不得删除或覆盖任何当前关联。
    require_execution_token(db, observation.run_id, execution_token)

    # 再删除本品牌现有的当前关联，保证重算幂等；其他品牌的关联不受影响。
    phrase_ids = [phrase.id for phrase in phrases]
    db.execute(
        delete(BrandSentimentPhraseCitation).where(
            BrandSentimentPhraseCitation.phrase_id.in_(phrase_ids)
        )
    )

    candidates = load_citation_candidates(db, observation.id)
    answer_text = observation.normalized_text or observation.raw_text or ""
    # 关联双方必须属于同一回答；候选由 observation_id 加载，异常行直接拒绝。
    candidates = tuple(
        candidate
        for candidate in candidates
        if candidate.observation_id == observation.id
    )
    citation_hash = citation_set_hash(candidates)

    if project is None:
        _write_unavailable_metadata(
            phrases,
            answer_text=answer_text,
            citation_hash=citation_hash,
            reason=REASON_TENANT_SCOPE_MISSING,
        )
        db.flush()
        return

    tenant_id = project.tenant_id
    project_id = observation.project_id

    try:
        with db.begin_nested():
            for phrase in phrases:
                generation = _next_generation(phrase)
                resolution = resolve_evidence_markers(
                    evidence_text=phrase.evidence_text,
                    answer_text=answer_text,
                    citations=candidates,
                )
                phrase.citation_resolution_json = resolution_metadata(
                    resolution, generation=generation
                )
                for match in resolution.matches:
                    db.add(
                        BrandSentimentPhraseCitation(
                            id=_next_source_id(),
                            tenant_id=tenant_id,
                            project_id=project_id,
                            phrase_id=phrase.id,
                            citation_id=match.citation_id,
                            observation_id=observation.id,
                            match_method=MATCH_METHOD_EVIDENCE_MARKER,
                            marker_no=match.marker_no,
                            marker_kind=match.marker_kind,
                            evidence_hash=resolution.evidence_hash,
                            answer_text_hash=resolution.answer_text_hash,
                            marker_occurrences_json=[
                                occurrence.as_payload()
                                for occurrence in match.occurrences
                            ],
                            resolver_version=resolution.resolver_version,
                            generation=generation,
                            created_at=now_store(),
                        )
                    )
            db.flush()
    except AnalysisExecutionFenced:
        raise
    except Exception as exc:  # noqa: BLE001 — 普通解析/写入异常隔离为 failed
        # savepoint 已回滚；当前关联保持为空，只写入脱敏失败元数据。
        for phrase in phrases:
            phrase.citation_resolution_json = failed_resolution_metadata(
                evidence_text=phrase.evidence_text,
                answer_text=answer_text,
                citation_hash=citation_hash,
                generation=_next_generation(phrase),
                error_class=type(exc).__name__,
            )
        db.flush()


def _next_source_id() -> int:
    """延迟导入号段生成器，避免纯解析路径加载数据库运行时。"""
    from app.core.id_generator_runtime import next_segment_id

    return next_segment_id()


def preview_brand_phrase_sources(
    db: Session,
    *,
    observation_brand_id: int,
) -> dict[str, Any]:
    """只读预演：返回状态/原因分布与将写入的关联数，不产生任何写操作。"""
    context = _load_observation_context(db, observation_brand_id)
    if context is None:
        return {
            "phrase_count": 0,
            "statuses": {},
            "reason_counts": {},
            "matched_phrase_count": 0,
            "matched_count": 0,
        }
    _brand, observation, project = context
    phrases = list(
        db.execute(
            select(BrandSentimentPhrase)
            .where(BrandSentimentPhrase.observation_brand_id == observation_brand_id)
            .order_by(BrandSentimentPhrase.id.asc())
        ).scalars()
    )
    if not phrases:
        return {
            "phrase_count": 0,
            "statuses": {},
            "reason_counts": {},
            "matched_phrase_count": 0,
            "matched_count": 0,
        }
    answer_text = observation.normalized_text or observation.raw_text or ""
    candidates = load_citation_candidates(db, observation.id)
    candidates = tuple(
        candidate
        for candidate in candidates
        if candidate.observation_id == observation.id
    )
    if project is None:
        return {
            "phrase_count": len(phrases),
            "statuses": {STATUS_UNRESOLVED: len(phrases)},
            "reason_counts": {REASON_TENANT_SCOPE_MISSING: len(phrases)},
            "matched_phrase_count": 0,
            "matched_count": 0,
        }
    statuses: dict[str, int] = {}
    reasons: dict[str, int] = {}
    matched_phrase_count = 0
    matched_count = 0
    for phrase in phrases:
        resolution = resolve_evidence_markers(
            evidence_text=phrase.evidence_text,
            answer_text=answer_text,
            citations=candidates,
        )
        statuses[resolution.status] = statuses.get(resolution.status, 0) + 1
        for issue in resolution.issues:
            reasons[issue.reason] = reasons.get(issue.reason, 0) + 1
        if resolution.matches:
            matched_phrase_count += 1
            matched_count += len(resolution.matches)
    return {
        "phrase_count": len(phrases),
        "statuses": statuses,
        "reason_counts": reasons,
        "matched_phrase_count": matched_phrase_count,
        "matched_count": matched_count,
    }


def invalidate_observation_sources(db: Session, *, observation_id: int) -> None:
    """引用或品牌事实整体替换前清除当前关联与解析元数据。"""
    observation_repo.invalidate_phrase_citations_for_observation(
        db, observation_id
    )


@dataclass(frozen=True)
class PhraseSourceScope:
    """由品牌情感服务解析好的 ObservationScope 与筛选条件。

    条件由原下钻接口共用同一构造逻辑；来源查询只做 SQL 聚合，不重新解释
    eligible / 平台 / Prompt / 时间筛选。
    """

    project_id: int
    phrase_values: tuple[str, ...]
    conditions: tuple[Any, ...]
    data_scope: dict[str, Any] | None


def _source_key_expr():
    return func.coalesce(
        ObservationCitation.url_match_hash,
        ObservationCitation.normalized_url,
        ObservationCitation.url,
    )


def _normalized_source_identity(
    *,
    stored_version: int | None,
    stored_hash: str | None,
    normalized_url: str | None,
    url: str | None,
) -> tuple[tuple[int, str], str, int, str] | None:
    """返回 (去重键, 规范化 URL, version, hash)；非法/缺失 URL 返回 None。"""
    raw_url = normalized_url or url
    if not raw_url:
        return None
    if stored_hash:
        match_key = build_citation_url_match_key(raw_url)
        return (
            (int(stored_version or 1), stored_hash),
            match_key.normalized_url if match_key else raw_url,
            int(stored_version or 1),
            stored_hash,
        )
    match_key = build_citation_url_match_key(raw_url)
    if match_key is None:
        return None
    return (
        (match_key.version, match_key.sha256),
        match_key.normalized_url,
        match_key.version,
        match_key.sha256,
    )


def _aggregate_source_groups(
    db: Session,
    scope: PhraseSourceScope,
) -> dict[tuple[int, str], dict[str, Any]]:
    """按 URL 匹配键聚合来源；SQL 完成去重计数，Python 仅合并等价键。"""
    key_expr = _source_key_expr()
    statement = (
        select(
            func.max(ObservationCitation.url_match_version).label(
                "url_key_version"
            ),
            func.max(ObservationCitation.url_match_hash).label("url_key_hash"),
            func.max(ObservationCitation.normalized_url).label("normalized_url"),
            func.max(ObservationCitation.url).label("url"),
            func.max(ObservationCitation.normalized_domain).label(
                "normalized_domain"
            ),
            func.max(ObservationCitation.domain).label("domain"),
            func.count(distinct(Observation.id)).label("answer_count"),
            func.count(distinct(BrandSentimentPhrase.id)).label("phrase_count"),
        )
        .select_from(BrandSentimentPhrase)
        .join(
            BrandSentimentPhraseCitation,
            BrandSentimentPhraseCitation.phrase_id == BrandSentimentPhrase.id,
        )
        .join(
            ObservationCitation,
            ObservationCitation.id == BrandSentimentPhraseCitation.citation_id,
        )
        .join(
            ObservationBrand,
            ObservationBrand.id == BrandSentimentPhrase.observation_brand_id,
        )
        .join(Observation, Observation.id == ObservationBrand.observation_id)
        .join(
            RunBrandScope,
            RunBrandScope.id == ObservationBrand.run_brand_scope_id,
        )
        .where(*scope.conditions)
        .group_by(key_expr)
    )
    groups: dict[tuple[int, str], dict[str, Any]] = {}
    for row in db.execute(statement).all():
        identity = _normalized_source_identity(
            stored_version=row.url_key_version,
            stored_hash=row.url_key_hash,
            normalized_url=row.normalized_url,
            url=row.url,
        )
        if identity is None:
            continue
        key, normalized_url, url_key_version, url_key_hash = identity
        item = groups.get(key)
        if item is None:
            groups[key] = {
                "url_key_version": url_key_version,
                "url_key_hash": url_key_hash,
                "normalized_url": normalized_url,
                "domain": row.normalized_domain or row.domain,
                "answer_count": int(row.answer_count),
                "phrase_count": int(row.phrase_count),
            }
        else:
            # 同一匹配键的等价分组（如旧行与哈希行）：计数相加；正常数据
            # 不应重复，这里只做保守合并。
            item["answer_count"] += int(row.answer_count)
            item["phrase_count"] += int(row.phrase_count)
    return groups


def _latest_titles(
    db: Session,
    scope: PhraseSourceScope,
) -> dict[tuple[int, str], str]:
    """范围内每个 URL 匹配键最近一条非空引用标题（时间相同按引用 ID）。"""
    key_expr = _source_key_expr()
    row_number = func.row_number().over(
        partition_by=key_expr,
        order_by=(
            Observation.collected_at.desc().nulls_last(),
            ObservationCitation.id.desc(),
        ),
    ).label("rn")
    subquery = (
        select(
            ObservationCitation.url_match_version.label("url_key_version"),
            ObservationCitation.url_match_hash.label("url_key_hash"),
            ObservationCitation.normalized_url.label("normalized_url"),
            ObservationCitation.url.label("url"),
            ObservationCitation.title.label("title"),
            Observation.collected_at.label("collected_at"),
            ObservationCitation.id.label("citation_id"),
            row_number,
        )
        .select_from(BrandSentimentPhrase)
        .join(
            BrandSentimentPhraseCitation,
            BrandSentimentPhraseCitation.phrase_id == BrandSentimentPhrase.id,
        )
        .join(
            ObservationCitation,
            ObservationCitation.id == BrandSentimentPhraseCitation.citation_id,
        )
        .join(
            ObservationBrand,
            ObservationBrand.id == BrandSentimentPhrase.observation_brand_id,
        )
        .join(Observation, Observation.id == ObservationBrand.observation_id)
        .join(
            RunBrandScope,
            RunBrandScope.id == ObservationBrand.run_brand_scope_id,
        )
        .where(
            *scope.conditions,
            ObservationCitation.title.is_not(None),
            func.length(func.trim(ObservationCitation.title)) > 0,
        )
        .subquery()
    )
    latest: dict[tuple[int, str], tuple[Any, int, str]] = {}
    for row in db.execute(
        select(
            subquery.c.url_key_version,
            subquery.c.url_key_hash,
            subquery.c.normalized_url,
            subquery.c.url,
            subquery.c.title,
            subquery.c.collected_at,
            subquery.c.citation_id,
        ).where(subquery.c.rn == 1)
    ).all():
        identity = _normalized_source_identity(
            stored_version=row.url_key_version,
            stored_hash=row.url_key_hash,
            normalized_url=row.normalized_url,
            url=row.url,
        )
        if identity is None:
            continue
        key = identity[0]
        current = latest.get(key)
        collected_at = row.collected_at
        if current is None:
            latest[key] = (collected_at, int(row.citation_id), row.title)
            continue
        current_collected, current_id, _ = current
        if collected_at is not None and current_collected is None:
            latest[key] = (collected_at, int(row.citation_id), row.title)
        elif collected_at is not None and current_collected is not None:
            if (collected_at, int(row.citation_id)) > (
                current_collected,
                current_id,
            ):
                latest[key] = (collected_at, int(row.citation_id), row.title)
        elif collected_at is None and current_collected is None:
            if int(row.citation_id) > current_id:
                latest[key] = (None, int(row.citation_id), row.title)
    return {key: value[2] for key, value in latest.items()}


def list_phrase_sources(
    db: Session,
    *,
    query: PhraseSourceQuery,
    scope: PhraseSourceScope,
) -> PhraseSourcePage:
    groups = _aggregate_source_groups(db, scope)
    titles = _latest_titles(db, scope)
    items = [
        PhraseSourceItem(
            url_key_version=item["url_key_version"],
            url_key_hash=item["url_key_hash"],
            normalized_url=item["normalized_url"],
            title=titles.get(key),
            domain=item["domain"],
            answer_count=item["answer_count"],
            phrase_count=item["phrase_count"],
        )
        for key, item in groups.items()
    ]
    items.sort(key=lambda item: (-item.answer_count, item.normalized_url))
    total = len(items)
    start = max(query.page - 1, 0) * query.page_size
    return PhraseSourcePage(
        items=items[start : start + query.page_size],
        total=total,
        page=query.page,
        page_size=query.page_size,
        data_scope=scope.data_scope,
    )


def get_phrase_source_summary(
    db: Session,
    *,
    query: PhraseSourceQuery,
    scope: PhraseSourceScope,
) -> PhraseSourceSummary:
    phrase_rows = list(
        db.execute(
            select(
                BrandSentimentPhrase.id,
                BrandSentimentPhrase.citation_resolution_json,
            )
            .select_from(BrandSentimentPhrase)
            .join(
                ObservationBrand,
                ObservationBrand.id == BrandSentimentPhrase.observation_brand_id,
            )
            .join(Observation, Observation.id == ObservationBrand.observation_id)
            .join(
                RunBrandScope,
                RunBrandScope.id == ObservationBrand.run_brand_scope_id,
            )
            .where(*scope.conditions)
        ).all()
    )
    counts = {
        "resolved": 0,
        "partial": 0,
        "no_marker": 0,
        "unresolved": 0,
        "ambiguous": 0,
        "failed": 0,
        "not_processed": 0,
    }
    for _phrase_id, metadata in phrase_rows:
        if not isinstance(metadata, dict):
            counts["not_processed"] += 1
            continue
        status = metadata.get("status")
        if status == "resolved":
            counts["resolved"] += 1
        elif status == "partial":
            counts["partial"] += 1
        elif status == "no_marker":
            counts["no_marker"] += 1
        elif status == "ambiguous":
            counts["ambiguous"] += 1
        elif status == "failed":
            counts["failed"] += 1
        elif status == "unresolved":
            counts["unresolved"] += 1
        else:
            counts["unresolved"] += 1

    groups = _aggregate_source_groups(db, scope)
    link_totals = db.execute(
        select(
            func.count(distinct(Observation.id)).label("answer_count"),
            func.count(distinct(BrandSentimentPhraseCitation.phrase_id)).label(
                "source_phrase_count"
            ),
        )
        .select_from(BrandSentimentPhrase)
        .join(
            BrandSentimentPhraseCitation,
            BrandSentimentPhraseCitation.phrase_id == BrandSentimentPhrase.id,
        )
        .join(
            ObservationCitation,
            ObservationCitation.id == BrandSentimentPhraseCitation.citation_id,
        )
        .join(
            ObservationBrand,
            ObservationBrand.id == BrandSentimentPhrase.observation_brand_id,
        )
        .join(Observation, Observation.id == ObservationBrand.observation_id)
        .join(
            RunBrandScope,
            RunBrandScope.id == ObservationBrand.run_brand_scope_id,
        )
        .where(*scope.conditions)
    ).one()
    source_phrase_count = int(link_totals.source_phrase_count or 0)
    answer_count = int(link_totals.answer_count or 0)
    phrase_count = len(phrase_rows)
    rate = compute_rate(source_phrase_count, phrase_count)
    return PhraseSourceSummary(
        phrase_count=phrase_count,
        resolved_phrase_count=counts["resolved"],
        partial_phrase_count=counts["partial"],
        not_processed_phrase_count=counts["not_processed"],
        no_marker_phrase_count=counts["no_marker"],
        unresolved_phrase_count=counts["unresolved"],
        ambiguous_phrase_count=counts["ambiguous"],
        failed_phrase_count=counts["failed"],
        source_phrase_count=source_phrase_count,
        source_article_count=len(groups),
        answer_count=answer_count,
        coverage_rate=str(rate) if rate is not None else None,
        data_scope=scope.data_scope,
    )


def list_phrase_source_citations(
    db: Session,
    *,
    phrase_ids: Sequence[int],
) -> dict[int, list[PhraseSourceCitation]]:
    """批量加载页面评价词的已确认引用，避免逐行查询。"""
    if not phrase_ids:
        return {}
    rows = db.execute(
        select(
            BrandSentimentPhraseCitation.phrase_id,
            ObservationCitation.id,
            ObservationCitation.citation_no,
            ObservationCitation.title,
            ObservationCitation.url,
            ObservationCitation.normalized_url,
            ObservationCitation.domain,
            ObservationCitation.normalized_domain,
            BrandSentimentPhraseCitation.match_method,
        )
        .join(
            ObservationCitation,
            ObservationCitation.id == BrandSentimentPhraseCitation.citation_id,
        )
        .where(BrandSentimentPhraseCitation.phrase_id.in_(tuple(phrase_ids)))
        .order_by(
            BrandSentimentPhraseCitation.phrase_id.asc(),
            ObservationCitation.citation_no.asc(),
            ObservationCitation.id.asc(),
        )
    ).all()
    grouped: dict[int, list[PhraseSourceCitation]] = defaultdict(list)
    for row in rows:
        grouped[int(row.phrase_id)].append(
            PhraseSourceCitation(
                citation_id=int(row.id),
                citation_no=int(row.citation_no),
                title=row.title,
                url=row.url or row.normalized_url,
                domain=row.normalized_domain or row.domain,
                match_method=row.match_method,
            )
        )
    return grouped
