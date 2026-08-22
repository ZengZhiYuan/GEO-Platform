"""二期报告运营台账 Pydantic schema（行动项 / 内容发布计划 / 返稿台账）。

约束要点：
- ``expected_metrics`` 必须带 ``kind='target'``（人工运营目标），与监测事实隔离；
- 发布计划仅 ``published`` 状态可填写 ``published_url`` / ``published_at``；
- 状态机：行动 draft/planned/in_progress/completed/cancelled；
  计划 draft/planned/published/cancelled。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

ActionPriority = Literal["P0", "P1", "P2"]
ActionType = Literal["source", "content", "publication", "other"]
ActionStatus = Literal["draft", "planned", "in_progress", "completed", "cancelled"]



def _validate_expected_metrics(value: dict[str, Any] | None) -> dict[str, Any] | None:
    if value is None:
        return None
    if value.get("kind") != "target":
        raise ValueError("expected_metrics 必须带 kind='target'（人工运营目标）")
    return value


class OperationalActionCreate(BaseModel):
    priority: ActionPriority
    action_type: ActionType
    title: str = Field(..., min_length=1, max_length=255)
    description: str | None = None
    period_start: datetime | None = None
    period_end: datetime | None = None
    linked_source_domain: str | None = Field(None, max_length=255)
    optimization_issue_id: int | None = None
    article_id: int | None = None
    tracked_work_id: int | None = None
    target_prompt_ids: list[int] | None = None
    target_platform_codes: list[str] | None = None
    expected_metrics: dict[str, Any] | None = None
    owner: str | None = Field(None, max_length=100)
    status: ActionStatus = "draft"
    completed_at: datetime | None = None
    result_summary: str | None = None
    actual_metric_snapshot: dict[str, Any] | None = None

    @field_validator("expected_metrics")
    @classmethod
    def _expected_metrics_must_be_target(cls, value):
        return _validate_expected_metrics(value)


class OperationalActionPatch(BaseModel):
    priority: ActionPriority | None = None
    action_type: ActionType | None = None
    title: str | None = Field(None, min_length=1, max_length=255)
    description: str | None = None
    period_start: datetime | None = None
    period_end: datetime | None = None
    linked_source_domain: str | None = Field(None, max_length=255)
    optimization_issue_id: int | None = None
    article_id: int | None = None
    tracked_work_id: int | None = None
    target_prompt_ids: list[int] | None = None
    target_platform_codes: list[str] | None = None
    expected_metrics: dict[str, Any] | None = None
    owner: str | None = Field(None, max_length=100)
    status: ActionStatus | None = None
    completed_at: datetime | None = None
    result_summary: str | None = None
    actual_metric_snapshot: dict[str, Any] | None = None

    @field_validator("expected_metrics")
    @classmethod
    def _expected_metrics_must_be_target(cls, value):
        return _validate_expected_metrics(value)

