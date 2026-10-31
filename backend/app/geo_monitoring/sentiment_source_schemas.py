"""评价词引用溯源契约：纯函数输入/输出与 API Pydantic schema。

解析结果只描述“证据片段内显式标记 → 同一回答引用”的确定性关系；不猜测
上下文候选、不读取外部内容、不把参考资料或未知编号提升为直接来源。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

# 解析规则与状态
RESOLVER_VERSION = "evidence_marker_v1"
MATCH_METHOD_EVIDENCE_MARKER = "evidence_marker"

STATUS_NO_MARKER = "no_marker"
STATUS_RESOLVED = "resolved"
STATUS_PARTIAL = "partial"
STATUS_UNRESOLVED = "unresolved"
STATUS_AMBIGUOUS = "ambiguous"
STATUS_FAILED = "failed"

RESOLUTION_STATUSES = (
    STATUS_NO_MARKER,
    STATUS_RESOLVED,
    STATUS_PARTIAL,
    STATUS_UNRESOLVED,
    STATUS_AMBIGUOUS,
    STATUS_FAILED,
)

MARKER_KIND_CITATION = "citation"
MARKER_KIND_REFERENCE = "reference"

# 稳定原因码（写入 citation_resolution_json.issues[].reason）
REASON_EVIDENCE_EMPTY = "evidence_empty"
REASON_EVIDENCE_NOT_IN_ANSWER = "evidence_not_in_answer"
REASON_INVALID_MARKER = "invalid_marker"
REASON_REFERENCE_MARKER_UNVERIFIED = "reference_marker_unverified"
REASON_CITATION_NO_UNKNOWN = "citation_no_unknown"
REASON_NUMBERING_UNVERIFIED = "numbering_unverified"
REASON_AMBIGUOUS_CITATION_NO = "ambiguous_citation_no"
REASON_CITATION_REFERENCE_ONLY = "citation_reference_only"
REASON_CITATION_URL_MISSING = "citation_url_missing"
REASON_CITATION_URL_INVALID = "citation_url_invalid"
REASON_RESOLVER_ERROR = "resolver_error"
REASON_TENANT_SCOPE_MISSING = "tenant_scope_missing"
REASON_CROSS_OBSERVATION = "cross_observation"

# 编号来源
NUMBERING_PROVIDER_INDEX = "provider_index"
NUMBERING_ADAPTER_INDEX = "adapter_index"
NUMBERING_GENERATED = "generated"


@dataclass(frozen=True, slots=True)
class CitationCandidate:
    """同一回答内一条引用的不可变解析输入。"""

    citation_id: int
    observation_id: int
    original_no: int | None
    citation_no: int
    numbering_source: str | None
    is_citation: bool
    url: str | None


@dataclass(frozen=True, slots=True)
class MarkerOccurrence:
    """标记在 ``evidence_text`` 中的 Python Unicode 字符坐标（左闭右开）。"""

    start: int
    end: int
    field: str = "evidence_text"

    def as_payload(self) -> dict[str, Any]:
        return {"field": self.field, "start": self.start, "end": self.end}


@dataclass(frozen=True, slots=True)
class MarkerMatch:
    marker_no: int
    marker_kind: str
    citation_id: int
    citation_no: int
    url: str
    occurrences: tuple[MarkerOccurrence, ...]


@dataclass(frozen=True, slots=True)
class MarkerIssue:
    marker_no: int | None
    marker_kind: str
    reason: str


@dataclass(frozen=True, slots=True)
class MarkerResolution:
    status: str
    matches: tuple[MarkerMatch, ...]
    issues: tuple[MarkerIssue, ...]
    evidence_hash: str
    answer_text_hash: str
    citation_set_hash: str
    resolver_version: str = RESOLVER_VERSION
    matched_numbers: tuple[int, ...] = field(default_factory=tuple)


class PhraseSourceQuery(BaseModel):
    """来源列表/摘要与下钻扩展共用的筛选条件。"""

    project_id: int = Field(ge=1)
    normalized_phrase: str = Field(min_length=1)
    run_id: int | None = Field(default=None, ge=1)
    start_at: datetime | None = None
    end_at: datetime | None = None
    platform_codes: list[str] | None = None
    prompt_ids: list[int] | None = None
    prompt_type: str | None = None
    sentiment: str | None = None
    keyword: str | None = None
    page: int = Field(default=1, ge=1)
    page_size: int = Field(default=20, ge=1, le=100)


class PhraseSourceCitation(BaseModel):
    citation_id: int
    citation_no: int
    title: str | None = None
    url: str | None = None
    domain: str | None = None
    match_method: str


class PhraseSourceItem(BaseModel):
    url_key_version: int | None = None
    url_key_hash: str | None = None
    normalized_url: str
    title: str | None = None
    domain: str | None = None
    answer_count: int
    phrase_count: int


class PhraseSourcePage(BaseModel):
    items: list[PhraseSourceItem]
    total: int
    page: int
    page_size: int
    data_scope: dict[str, Any] | None = None


class PhraseSourceSummary(BaseModel):
    phrase_count: int
    resolved_phrase_count: int
    partial_phrase_count: int
    not_processed_phrase_count: int
    no_marker_phrase_count: int
    unresolved_phrase_count: int
    ambiguous_phrase_count: int
    failed_phrase_count: int
    source_phrase_count: int
    source_article_count: int
    answer_count: int
    coverage_rate: str | None = None
    data_scope: dict[str, Any] | None = None
