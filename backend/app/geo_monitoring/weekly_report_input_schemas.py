"""周报运营复盘输入：版本化 Pydantic 入参与响应序列化。

所有业务列表都在本模块严格校验（未知字段拒绝、长度上限、枚举、身份冲突）。
跨项目引用、自然周边界和提交幂等由服务层校验；本模块不访问数据库。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.core.timezone import format_utc_datetime, require_utc_datetime
from app.geo_monitoring.services.citation_urls import normalize_citation_match_url
from app.geo_monitoring.weekly_report_input_models import (
    WEEKLY_REPORT_INPUT_SCHEMA_VERSION,
)

MAX_PUBLICATIONS = 2_000
MAX_OBSERVATIONS = 100
MAX_CONFIRMED_ACTIONS = 100
MAX_PREVIOUS_ACTION_UPDATES = 100
MAX_CAMPAIGNS = 100
MAX_BASELINE_REFS = 8
MAX_RUN_IDS_PER_BASELINE = 200

OwnerRole = Literal["brand_side", "optimization_team", "monitoring_team"]
PublicationCoverage = Literal["complete", "partial", "unknown"]
PublicationStatus = Literal["published", "planned", "failed"]
ObservationKind = Literal["answer_behavior", "external_poi", "platform_notice"]
ClaimStatus = Literal["observed", "hypothesis", "platform_confirmed"]


def _require_aware(value: datetime, field: str) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field} 必须包含时区偏移")
    return value


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class BaselineRef(StrictModel):
    key: str = Field(min_length=1, max_length=64)
    label: str = Field(min_length=1, max_length=100)
    kind: Literal["previous", "month_end", "milestone"]
    selector: Literal["daily_latest", "fixed_runs"]
    start_at: datetime
    end_at: datetime
    run_ids: list[int] = Field(default_factory=list, max_length=MAX_RUN_IDS_PER_BASELINE)
    platform_codes: list[str] | None = Field(default=None, max_length=50)

    @field_validator("start_at", "end_at")
    @classmethod
    def _aware(cls, value: datetime, info):
        return _require_aware(value, info.field_name)

    @model_validator(mode="after")
    def _validate_selector(self):
        if self.start_at >= self.end_at:
            raise ValueError("基准窗口必须 start_at < end_at")
        if self.selector == "fixed_runs" and not self.run_ids:
            raise ValueError("selector=fixed_runs 必须提供 run_ids")
        return self


class Publication(StrictModel):
    entry_key: str = Field(min_length=1, max_length=64)
    channel_code: str = Field(min_length=1, max_length=64)
    platform_post_id: str | None = Field(default=None, max_length=255)
    publication_url: str | None = Field(default=None, max_length=2048)
    evidence_ref: str | None = Field(default=None, max_length=500)
    screenshot_ref: str | None = Field(default=None, max_length=500)
    title: str = Field(min_length=1, max_length=255)
    published_at: datetime | None = None
    status: PublicationStatus
    campaign_keys: list[str] = Field(default_factory=list, max_length=20)
    core_keyword_ids: list[int] = Field(default_factory=list, max_length=50)
    tracked_work_id: int | None = None

    @field_validator("published_at")
    @classmethod
    def _aware(cls, value: datetime | None):
        if value is None:
            return value
        return _require_aware(value, "published_at")

    @field_validator("publication_url")
    @classmethod
    def _normalize_url(cls, value: str | None):
        if value is None:
            return value
        normalized = normalize_citation_match_url(value)
        if normalized is None:
            raise ValueError("publication_url 必须是可规范化的 HTTP(S) 地址")
        return normalized

    @model_validator(mode="after")
    def _validate_published(self):
        if self.status == "published":
            if self.published_at is None:
                raise ValueError("published 发布记录必须提供 published_at")
            if not (
                self.platform_post_id
                or self.publication_url
                or self.evidence_ref
                or self.screenshot_ref
            ):
                raise ValueError("published 发布记录必须提供可核验凭证")
        return self

    def identity_key(self) -> tuple[str, str]:
        """发布物身份：渠道 + 发布物标识；链接型复用规范化 URL。"""
        if self.platform_post_id:
            return (self.channel_code, f"post:{self.platform_post_id}")
        if self.publication_url:
            return (self.channel_code, f"url:{self.publication_url}")
        return (self.channel_code, f"entry:{self.entry_key}")

    def significance(self) -> tuple[Any, ...]:
        """冲突判定：除 entry_key 外的全部业务字段。"""
        return (
            self.channel_code,
            self.platform_post_id,
            self.publication_url,
            self.title,
            self.published_at,
            self.status,
            tuple(self.campaign_keys),
            tuple(sorted(self.core_keyword_ids)),
            self.tracked_work_id,
            self.evidence_ref,
            self.screenshot_ref,
        )


class Campaign(StrictModel):
    campaign_key: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=255)
    start_at: datetime
    end_at: datetime
    purpose: str = Field(default="", max_length=1000)
    scenario_tags: list[str] = Field(default_factory=list, max_length=20)

    @field_validator("start_at", "end_at")
    @classmethod
    def _aware(cls, value: datetime, info):
        return _require_aware(value, info.field_name)

    @model_validator(mode="after")
    def _validate_window(self):
        if self.start_at >= self.end_at:
            raise ValueError("专项窗口必须 start_at < end_at")
        return self


class Observation(StrictModel):
    observation_key: str = Field(min_length=1, max_length=64)
    platform_code: str = Field(min_length=1, max_length=32)
    prompt_id: int | None = None
    observed_at: datetime
    observation_kind: ObservationKind
    description: str = Field(min_length=1, max_length=2000)
    evidence_ref: str | None = Field(default=None, max_length=500)
    observation_id: int | None = None
    screenshot_ref: str | None = Field(default=None, max_length=500)
    poi_id: str | None = Field(default=None, max_length=128)
    poi_change_before: str | None = Field(default=None, max_length=500)
    poi_change_after: str | None = Field(default=None, max_length=500)
    operator: str | None = Field(default=None, max_length=128)
    poi_status: str | None = Field(default=None, max_length=64)
    effective_at: datetime | None = None
    claim_status: ClaimStatus

    @field_validator("observed_at", "effective_at")
    @classmethod
    def _aware(cls, value: datetime | None, info):
        if value is None:
            return value
        return _require_aware(value, info.field_name)

    @model_validator(mode="after")
    def _validate_evidence(self):
        if self.observation_kind == "answer_behavior" and self.observation_id is None:
            raise ValueError("answer_behavior 观察必须关联 observation_id")
        if self.observation_kind == "external_poi" and not self.poi_id:
            raise ValueError("external_poi 观察必须提供 poi_id")
        if self.claim_status == "platform_confirmed" and not self.evidence_ref:
            raise ValueError("platform_confirmed 必须提供平台一手证据")
        return self


class ConfirmedAction(StrictModel):
    action_key: str = Field(min_length=1, max_length=64)
    finding_key: str | None = Field(default=None, max_length=128)
    evidence_key: str | None = Field(default=None, max_length=128)
    owner_role: OwnerRole
    owner_name: str | None = Field(default=None, max_length=128)
    deliverable: str = Field(min_length=1, max_length=500)
    due_at: datetime | None = None
    dependencies: list[str] = Field(default_factory=list, max_length=20)
    retest_metric: str = Field(min_length=1, max_length=500)
    confirmation_status: Literal["confirmed"] = "confirmed"

    @field_validator("due_at")
    @classmethod
    def _aware(cls, value: datetime | None):
        if value is None:
            return value
        return _require_aware(value, "due_at")


class PreviousActionUpdate(StrictModel):
    previous_report_id: int = Field(ge=1)
    action_key: str = Field(min_length=1, max_length=64)
    status: Literal["completed", "in_progress", "blocked", "cancelled"]
    note: str | None = Field(default=None, max_length=1000)
    evidence_ref: str | None = Field(default=None, max_length=500)


class WeeklyReportInputPayload(StrictModel):
    baseline_refs: list[BaselineRef] = Field(
        default_factory=list, max_length=MAX_BASELINE_REFS
    )
    publication_coverage: PublicationCoverage
    publications: list[Publication] = Field(
        default_factory=list, max_length=MAX_PUBLICATIONS
    )
    campaigns: list[Campaign] = Field(default_factory=list, max_length=MAX_CAMPAIGNS)
    legacy_promoted_work_ids: list[int] = Field(
        default_factory=list, max_length=MAX_PUBLICATIONS
    )
    observations: list[Observation] = Field(
        default_factory=list, max_length=MAX_OBSERVATIONS
    )
    confirmed_actions: list[ConfirmedAction] = Field(
        default_factory=list, max_length=MAX_CONFIRMED_ACTIONS
    )
    previous_action_updates: list[PreviousActionUpdate] = Field(
        default_factory=list, max_length=MAX_PREVIOUS_ACTION_UPDATES
    )

    @model_validator(mode="after")
    def _validate_uniqueness_and_identity(self):
        _reject_duplicate(self.baseline_refs, "key", "baseline_refs")
        _reject_duplicate(self.campaigns, "campaign_key", "campaigns")
        _reject_duplicate(self.observations, "observation_key", "observations")
        _reject_duplicate(self.confirmed_actions, "action_key", "confirmed_actions")
        _reject_duplicate(self.publications, "entry_key", "publications")
        _reject_duplicate(
            self.previous_action_updates,
            "previous_report_id",
            "previous_action_updates",
            extra_key="action_key",
        )

        by_identity: dict[tuple[str, str], Publication] = {}
        for item in self.publications:
            identity = item.identity_key()
            existing = by_identity.get(identity)
            if existing is None:
                by_identity[identity] = item
                continue
            if existing.significance() != item.significance():
                raise ValueError(
                    "相同发布物在时间、状态或渠道上存在冲突，禁止猜测取值"
                )
            # 完全相同的重复条目按去重处理（保留首个，事实层只计一次）
        deduped: list[Publication] = []
        seen_identity: set[tuple[str, str]] = set()
        for item in self.publications:
            identity = item.identity_key()
            if identity in seen_identity:
                continue
            seen_identity.add(identity)
            deduped.append(item)
        self.publications = deduped
        return self


def _reject_duplicate(items, key, label, *, extra_key: str | None = None) -> None:
    seen: set[tuple] = set()
    for item in items:
        value = (getattr(item, key),)
        if extra_key is not None:
            value = value + (getattr(item, extra_key),)
        if value in seen:
            raise ValueError(f"{label} 存在重复键: {value[0]}")
        seen.add(value)


class WeeklyReportInputSubmit(StrictModel):
    period_start: datetime
    period_end: datetime
    base_revision: int = Field(ge=0)
    submission_key: str = Field(min_length=1, max_length=128)
    schema_version: Literal[WEEKLY_REPORT_INPUT_SCHEMA_VERSION] = (
        WEEKLY_REPORT_INPUT_SCHEMA_VERSION
    )
    payload: WeeklyReportInputPayload

    @field_validator("period_start", "period_end")
    @classmethod
    def _utc_boundary(cls, value: datetime) -> datetime:
        return require_utc_datetime(value)

    @model_validator(mode="after")
    def _validate_period(self):
        if self.period_start >= self.period_end:
            raise ValueError("period_start 必须早于 period_end")
        return self


def weekly_report_input_payload(
    row, *, can_generate: bool
) -> dict[str, Any]:
    """GET/POST 共用的响应白名单：不返回租户内部字段或其他项目元数据。"""
    return {
        "project_id": row.project_id,
        "period_start": format_utc_datetime(row.period_start),
        "period_end": format_utc_datetime(row.period_end),
        "revision_no": row.revision_no,
        "base_revision": row.base_revision,
        "submission_key": row.submission_key,
        "schema_version": row.schema_version,
        "payload_hash": row.payload_hash,
        "payload": row.payload,
        "confirmed_at": format_utc_datetime(row.confirmed_at),
        "created_by": row.created_by,
        "can_generate": can_generate,
    }
