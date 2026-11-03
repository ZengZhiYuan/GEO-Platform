"""评价词证据标记纯函数解析契约。

只确认证据片段内完整 ASCII ``[citation:正整数]``；参考资料、非法标记、
未知/不可信编号、同号多 URL、缺 URL、仅有参考资料分别返回稳定原因。
"""

from __future__ import annotations

import json

import pytest

from app.geo_monitoring.sentiment_source_schemas import (
    NUMBERING_ADAPTER_INDEX,
    NUMBERING_GENERATED,
    NUMBERING_PROVIDER_INDEX,
    REASON_AMBIGUOUS_CITATION_NO,
    REASON_CITATION_NO_UNKNOWN,
    REASON_CITATION_REFERENCE_ONLY,
    REASON_CITATION_URL_INVALID,
    REASON_CITATION_URL_MISSING,
    REASON_EVIDENCE_NOT_IN_ANSWER,
    REASON_INVALID_MARKER,
    REASON_NUMBERING_UNVERIFIED,
    REASON_REFERENCE_MARKER_UNVERIFIED,
    STATUS_AMBIGUOUS,
    STATUS_NO_MARKER,
    STATUS_PARTIAL,
    STATUS_RESOLVED,
    STATUS_UNRESOLVED,
    CitationCandidate,
)
from app.geo_monitoring.services.sentiment_sources import (
    citation_set_hash,
    resolution_metadata,
    resolve_evidence_markers,
)


def _candidate(
    *,
    citation_id: int = 100000000001,
    original_no: int | None = 3,
    citation_no: int = 3,
    numbering_source: str | None = NUMBERING_PROVIDER_INDEX,
    is_citation: bool = True,
    url: str | None = "https://example.com/a",
) -> CitationCandidate:
    return CitationCandidate(
        citation_id=citation_id,
        observation_id=100000000099,
        original_no=original_no,
        citation_no=citation_no,
        numbering_source=numbering_source,
        is_citation=is_citation,
        url=url,
    )


def _resolve(evidence: str, candidates: list[CitationCandidate], *, answer: str | None = None):
    return resolve_evidence_markers(
        evidence_text=evidence,
        answer_text=evidence if answer is None else answer,
        citations=candidates,
    )


def test_repeated_markers_merge_one_match_and_keep_occurrences():
    evidence = "很好[citation:3]也不错[citation:16][citation:3]"
    resolution = _resolve(
        evidence,
        [
            _candidate(citation_id=100000000001, original_no=3, citation_no=3),
            _candidate(
                citation_id=100000000002,
                original_no=16,
                citation_no=16,
                url="https://example.com/b",
            ),
        ],
    )
    assert resolution.status == STATUS_RESOLVED
    assert resolution.matched_numbers == (3, 16)
    assert len(resolution.matches) == 2
    first = next(item for item in resolution.matches if item.marker_no == 3)
    assert first.citation_id == 100000000001
    assert len(first.occurrences) == 2
    for occurrence in first.occurrences:
        assert evidence[occurrence.start : occurrence.end] == "[citation:3]"
        assert occurrence.field == "evidence_text"


@pytest.mark.parametrize(
    "marker",
    [
        "[citation:0]",
        "[citation:-1]",
        "[citation:]",
        "[citation:03]",
        "[citation: 3]",
        "[citation:3",
        "[reference:]",
    ],
)
def test_invalid_markers_do_not_match_or_confirm(marker):
    evidence = f"正文{marker}"
    resolution = _resolve(evidence, [_candidate()])
    assert resolution.matches == ()
    assert resolution.status == STATUS_UNRESOLVED
    assert any(
        item.reason == REASON_INVALID_MARKER for item in resolution.issues
    )


def test_reference_marker_is_recorded_but_not_confirmed():
    resolution = _resolve("正文[reference:3]", [_candidate()])
    assert resolution.matches == ()
    assert resolution.status == STATUS_UNRESOLVED
    assert [
        (item.marker_no, item.reason) for item in resolution.issues
    ] == [(3, REASON_REFERENCE_MARKER_UNVERIFIED)]


def test_unknown_citation_number_reports_stable_reason():
    resolution = _resolve("正文[citation:99]", [_candidate()])
    assert resolution.matches == ()
    assert resolution.status == STATUS_UNRESOLVED
    assert resolution.issues[0].reason == REASON_CITATION_NO_UNKNOWN


def test_same_upstream_number_with_two_urls_is_ambiguous():
    resolution = _resolve(
        "正文[citation:3]",
        [
            _candidate(
                citation_id=100000000001,
                original_no=3,
                citation_no=3,
                url="https://example.com/a",
            ),
            _candidate(
                citation_id=100000000002,
                original_no=3,
                citation_no=4,
                numbering_source=NUMBERING_GENERATED,
                url="https://example.com/b",
            ),
        ],
    )
    assert resolution.matches == ()
    assert resolution.status == STATUS_AMBIGUOUS
    assert resolution.issues[0].reason == REASON_AMBIGUOUS_CITATION_NO


def test_missing_or_invalid_citation_url_is_not_confirmed():
    missing = _resolve("正文[citation:3]", [_candidate(url=None)])
    assert missing.matches == ()
    assert missing.issues[0].reason == REASON_CITATION_URL_MISSING

    invalid = _resolve("正文[citation:3]", [_candidate(url="not a url")])
    assert invalid.matches == ()
    assert invalid.issues[0].reason == REASON_CITATION_URL_INVALID


def test_reference_only_citation_row_is_not_direct_source():
    resolution = _resolve(
        "正文[citation:3]",
        [_candidate(is_citation=False)],
    )
    assert resolution.matches == ()
    assert resolution.status == STATUS_UNRESOLVED
    assert resolution.issues[0].reason == REASON_CITATION_REFERENCE_ONLY


def test_partial_resolution_keeps_verified_match_and_reports_problem():
    resolution = _resolve(
        "正文[citation:3][citation:99]",
        [_candidate()],
    )
    assert resolution.status == STATUS_PARTIAL
    assert resolution.matched_numbers == (3,)
    assert resolution.issues[0].reason == REASON_CITATION_NO_UNKNOWN


def test_evidence_not_in_answer_does_not_scan_markers():
    resolution = resolve_evidence_markers(
        evidence_text="很好[citation:3]",
        answer_text="完全不同的回答",
        citations=[_candidate()],
    )
    assert resolution.matches == ()
    assert resolution.status == STATUS_UNRESOLVED
    assert resolution.issues[0].reason == REASON_EVIDENCE_NOT_IN_ANSWER


@pytest.mark.parametrize("separator", ["", " ", "。", "！ ", ". "])
def test_unique_evidence_uses_adjacent_answer_markers(separator):
    evidence = "证据片段在这里结束"
    answer = f"😀{evidence}{separator}[citation:3] [citation:4]。其他内容[citation:5]"
    resolution = _resolve(
        evidence,
        [
            _candidate(),
            _candidate(citation_id=100000000002, original_no=4),
            _candidate(citation_id=100000000003, original_no=5),
        ],
        answer=answer,
    )
    assert resolution.status == STATUS_RESOLVED
    assert resolution.matched_numbers == (3, 4)
    for match in resolution.matches:
        occurrence = match.occurrences[0]
        assert occurrence.field == "answer_text"
        assert answer[occurrence.start : occurrence.end] == f"[citation:{match.marker_no}]"


@pytest.mark.parametrize(
    "answer",
    [
        "服务很好，但价格高[citation:3]",
        "服务很好。价格高[citation:3]",
        "服务很好。\n[citation:3]",
        "服务很好[citation:3]，服务很好[citation:4]",
    ],
)
def test_answer_fallback_does_not_cross_text_or_guess_repeated_evidence(answer):
    resolution = resolve_evidence_markers(
        evidence_text="服务很好",
        answer_text=answer,
        citations=[_candidate()],
    )
    assert resolution.status == STATUS_NO_MARKER
    assert resolution.matches == ()
    assert resolution.issues == ()


def test_evidence_markers_take_precedence_over_answer_tail():
    evidence = "服务很好[citation:3]"
    resolution = _resolve(
        evidence,
        [_candidate(), _candidate(citation_id=100000000002, original_no=4)],
        answer=evidence + "[citation:4]",
    )
    assert resolution.matched_numbers == (3,)
    assert resolution.matches[0].occurrences[0].field == "evidence_text"


@pytest.mark.parametrize("digits", ["2147483648", "9" * 4301], ids=["db-overflow", "huge"])
def test_adjacent_oversized_marker_does_not_discard_other_confirmed_citations(digits):
    evidence = "服务很好"
    resolution = _resolve(
        evidence, [_candidate()], answer=f"{evidence}[citation:{digits}][citation:3]"
    )
    assert resolution.status == STATUS_PARTIAL
    assert resolution.matched_numbers == (3,)
    assert resolution.issues[0].reason == REASON_INVALID_MARKER


@pytest.mark.parametrize("suffix", ["[reference:\u2028] [citation:3]", "[citation:broken"])
def test_adjacent_malformed_marker_is_reported_without_scanning_past_it(suffix):
    evidence = "服务很好"
    resolution = _resolve(evidence, [_candidate()], answer=evidence + suffix)
    assert resolution.status == STATUS_UNRESOLVED
    assert resolution.matches == ()
    assert resolution.issues[0].reason == REASON_INVALID_MARKER


def test_emoji_character_offsets_slice_exact_evidence_text():
    evidence = "😀好评[citation:3]👍"
    resolution = _resolve(evidence, [_candidate()])
    assert resolution.status == STATUS_RESOLVED
    occurrence = resolution.matches[0].occurrences[0]
    assert evidence[occurrence.start : occurrence.end] == "[citation:3]"
    assert occurrence.start == evidence.index("[citation:3]")


def test_generated_numbering_without_provider_index_is_unverified():
    resolution = _resolve(
        "正文[citation:3]",
        [
            _candidate(
                original_no=None,
                citation_no=3,
                numbering_source=NUMBERING_GENERATED,
            )
        ],
    )
    assert resolution.matches == ()
    assert resolution.issues[0].reason == REASON_NUMBERING_UNVERIFIED


def test_legacy_null_numbering_source_is_unverified():
    resolution = _resolve(
        "正文[citation:3]",
        [
            _candidate(
                original_no=None,
                citation_no=3,
                numbering_source=None,
            )
        ],
    )
    assert resolution.matches == ()
    assert resolution.issues[0].reason == REASON_NUMBERING_UNVERIFIED


def test_adapter_explicit_numbering_is_matchable():
    resolution = _resolve(
        "正文[citation:3]",
        [
            _candidate(
                original_no=3,
                citation_no=3,
                numbering_source=NUMBERING_ADAPTER_INDEX,
            )
        ],
    )
    assert resolution.status == STATUS_RESOLVED
    assert resolution.matches[0].citation_id == 100000000001


def test_bumped_citation_no_is_not_matched_but_provider_index_is():
    candidate = _candidate(
        original_no=3,
        citation_no=4,
        numbering_source=NUMBERING_GENERATED,
    )
    matched = _resolve("正文[citation:3]", [candidate])
    assert matched.status == STATUS_RESOLVED
    assert matched.matches[0].citation_no == 4

    bumped = _resolve("正文[citation:4]", [candidate])
    assert bumped.matches == ()
    assert bumped.issues[0].reason == REASON_NUMBERING_UNVERIFIED


def test_no_marker_status_and_metadata_has_no_urls_or_ids():
    resolution = _resolve("这一句没有引用标记", [_candidate()])
    assert resolution.status == STATUS_NO_MARKER
    assert resolution.matches == ()

    metadata = resolution_metadata(resolution, generation=1)
    encoded = json.dumps(metadata, ensure_ascii=False)
    assert "https://" not in encoded
    assert "citation_id" not in encoded
    assert metadata["status"] == STATUS_NO_MARKER
    assert metadata["generation"] == 1
    assert metadata["matched_numbers"] == []


def test_fingerprints_are_stable_and_change_with_inputs():
    candidates = [_candidate()]
    first = _resolve("正文[citation:3]", candidates)
    second = _resolve("正文[citation:3]", candidates)
    assert first.evidence_hash == second.evidence_hash
    assert first.answer_text_hash == second.answer_text_hash
    assert first.citation_set_hash == second.citation_set_hash

    changed = _resolve(
        "正文[citation:3]",
        [_candidate(url="https://example.com/changed")],
    )
    assert changed.citation_set_hash != first.citation_set_hash
    assert citation_set_hash(candidates) == first.citation_set_hash
