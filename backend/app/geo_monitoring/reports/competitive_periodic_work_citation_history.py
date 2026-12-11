"""周报 2.6 全部追踪文章历史引用数据：历史事实聚合、冻结快照 Schema 与校验。

口径（设计 §4 / §5 / §7）：
- 候选作品为报告生成时项目内全部 ``TrackedWork.is_deleted = false`` 的作品；
- 每篇作品独立统计 ``business_at >= TrackedWork.created_at`` 且
  ``business_at < report.period_end`` 的 ``WorkCitationEvent``（右开上界固定为
  报告周期结束，不使用 Worker 实际生成时刻）；
- 引用次数为 ``COUNT(WorkCitationEvent.id)``，禁止累加 ``matched_citation_count``；
- 只展示引用次数大于 0 的作品；符合条件的作品全部展示，不截断、不抽样；
- 全部事实批量聚合（固定三条聚合 SQL + 两次元数据批量加载），不按作品循环查询；
- 仅以 ``WorkCitationEvent`` 为引用事实，不与 ``WorkCitationDaily`` 相加。

本模块只负责历史事实聚合、Pydantic 快照 Schema 校验和展示 context 转换；
快照持久化与复用策略见 ``storage`` / ``periodic_service``。
"""

from __future__ import annotations

import re
from copy import deepcopy
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from app.core.exceptions import BusinessException
from app.core.timezone import from_store, now_store, to_store
from app.geo_monitoring.models import (
    AIPlatform,
    Prompt,
    TrackedWork,
    WorkCitationEvent,
)
from app.geo_monitoring.reports.competitive_periodic_model import (
    SECTION_STATUS_COMPLETE,
    SECTION_STATUS_UNAVAILABLE,
    format_local_datetime,
    section_status,
)
from app.geo_monitoring.services.observation_scope import (
    FROZEN_SCOPE_UNAVAILABLE_CODE,
)
from app.geo_monitoring.services.work_citation_matching import (
    load_work_citation_match_policy,
)

# 2.6 冻结快照独立版本化：不复用（也不升级）data_scope_snapshot 的 scope_schema_version。
# 3.0 新增根级匹配规则元数据；2.0 总/实际双口径与 1.0 历史快照保持原解码结果。
WORK_CITATION_HISTORY_SCHEMA_VERSION = "3.0"

# 快照缺失 / 损坏 / 身份不一致统一按既有 40923 终止，绝不回退实时历史查询。
WORK_CITATION_HISTORY_UNAVAILABLE_MESSAGE = (
    "该历史报告没有可用于强制再生的完整作品引用快照"
)

_SNAPSHOT_FIELD = "report_work_citation_history_snapshot"
# 稳定 reason：自定义校验器只抛纯 slug；Pydantic 内建错误用其稳定 type 代码，
# 两者都不会把 payload 原值带进错误详情。
_STABLE_SLUG = re.compile(r"^[a-z0-9_]{1,64}$")
_VALUE_ERROR_PREFIX = "Value error, "
_MAX_ERROR_FIELDS = 8


# ---------- 快照 Schema ----------


class WorkCitationHistoryRowV1(BaseModel):
    """2.6 单篇作品卡片（V1 历史快照，原字段与原实际引用口径）。"""

    model_config = ConfigDict(extra="forbid")

    work_id: int = Field(ge=1)
    work_title: str
    tracking_started_at: datetime
    publish_platform: str
    published_at: str | None
    url: str
    citing_platforms: list[str]
    question_count: int = Field(ge=0)
    questions: list[str]
    # 历史引用次数至少为 1：从未被引用的作品不生成空卡片
    citation_count: int = Field(ge=1)
    last_cited_at: str

    @model_validator(mode="after")
    def validate_question_count(self) -> "WorkCitationHistoryRowV1":
        if self.question_count != len(self.questions):
            raise ValueError("question_count_mismatch")
        return self


class WorkCitationHistoryRowV2(WorkCitationHistoryRowV1):
    """V2 作品卡片：总引用为原字段，actual_ 为真实正文引用口径。

    允许总引用 > 0、实际引用 = 0 的仅参考作品；无实际引用时实际时间与
    实际问题列表必须为空，禁止用 0 伪造时间。
    """

    actual_citation_count: int = Field(ge=0)
    actual_last_cited_at: str | None
    actual_citing_platforms: list[str]
    actual_question_count: int = Field(ge=0)
    actual_questions: list[str]

    @model_validator(mode="after")
    def validate_actual_metrics(self) -> "WorkCitationHistoryRowV2":
        if self.actual_citation_count > self.citation_count:
            raise ValueError("actual_citation_count_exceeds_total")
        if self.actual_question_count != len(self.actual_questions):
            raise ValueError("actual_question_count_mismatch")
        if self.actual_citation_count == 0:
            if (
                self.actual_last_cited_at is not None
                or self.actual_citing_platforms
                or self.actual_questions
            ):
                raise ValueError("actual_metrics_present_without_citation")
        return self


class WorkCitationHistorySectionV1(BaseModel):
    """2.6 章节业务数据（V1）：计数与明细必须自洽。"""

    model_config = ConfigDict(extra="forbid")

    status: dict[str, Any]
    as_of: str
    active_tracked_work_count: int = Field(ge=0)
    historically_cited_work_count: int = Field(ge=0)
    works: list[WorkCitationHistoryRowV1]

    @model_validator(mode="after")
    def validate_work_count(self) -> "WorkCitationHistorySectionV1":
        if self.historically_cited_work_count != len(self.works):
            raise ValueError("historically_cited_work_count_mismatch")
        if len({row.work_id for row in self.works}) != len(self.works):
            raise ValueError("duplicate_work_id")
        return self


class WorkCitationHistorySectionV2(WorkCitationHistorySectionV1):
    """2.6 章节业务数据（V2）：总/实际作品计数分别自洽。"""

    historically_cited_work_count: int = Field(ge=0)
    actual_historically_cited_work_count: int = Field(ge=0)
    works: list[WorkCitationHistoryRowV2]

    @model_validator(mode="after")
    def validate_actual_work_count(self) -> "WorkCitationHistorySectionV2":
        actual_count = sum(
            1 for row in self.works if row.actual_citation_count > 0
        )
        if self.actual_historically_cited_work_count != actual_count:
            raise ValueError("actual_historically_cited_work_count_mismatch")
        return self


class WorkCitationHistorySnapshotV1(BaseModel):
    """正式报告内部冻结快照 V1：报告身份 + 章节业务数据。"""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["1.0"]
    project_id: int = Field(ge=1)
    period_end: datetime
    captured_at: datetime
    section: WorkCitationHistorySectionV1


class WorkCitationHistorySnapshotV2(BaseModel):
    """正式报告内部冻结快照 V2：总/实际双口径与明确版本标识。"""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["2.0"]
    project_id: int = Field(ge=1)
    period_end: datetime
    captured_at: datetime
    section: WorkCitationHistorySectionV2


class WorkCitationMatchingPolicyMetadata(BaseModel):
    """报告内部审计元数据：只记录已发布规则与代次，不进入正文。"""

    model_config = ConfigDict(extra="forbid")

    code: Literal["url_v1", "xhs_title_v1"]
    generation: int = Field(ge=0)


class WorkCitationHistorySnapshotV3(BaseModel):
    """正式报告内部冻结快照 V3：章节复用 V2，新增匹配规则元数据。

    ``matching_policy`` 必须出现；仅章节不可用时允许为 ``None``，不得用目标
    代次冒充已发布代次。
    """

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["3.0"]
    project_id: int = Field(ge=1)
    period_end: datetime
    captured_at: datetime
    matching_policy: WorkCitationMatchingPolicyMetadata | None
    section: WorkCitationHistorySectionV2

    @model_validator(mode="after")
    def validate_matching_policy_presence(self) -> "WorkCitationHistorySnapshotV3":
        section_state = (self.section.status or {}).get("status")
        if self.matching_policy is None and section_state != "unavailable":
            raise ValueError("matching_policy_required")
        return self


# ---------- 错误构造 ----------


def work_citation_history_snapshot_error(
    *,
    fields: list[str],
    reason: str,
    report_id: int | None = None,
) -> BusinessException:
    """快照不可用统一领域错误：只带报告 ID、字段路径与稳定 reason。

    ``storage``（首次冻结 / 重试）与 ``periodic_service``（强制再生来源）共用本
    构造函数，保证 40923 的 code、HTTP 状态与 details 结构单点维护。
    """
    data: dict[str, Any] = {"fields": list(fields), "reason": reason}
    if report_id is not None:
        data = {"report_id": report_id, **data}
    return BusinessException(
        message=WORK_CITATION_HISTORY_UNAVAILABLE_MESSAGE,
        code=FROZEN_SCOPE_UNAVAILABLE_CODE,
        status_code=409,
        data=data,
    )


def _error_fields(error: ValidationError) -> list[str]:
    """错误字段路径（仅 loc，不含输入值；列表下标以数字呈现）。"""
    fields: list[str] = []
    for item in error.errors():
        path = ".".join(str(part) for part in (item.get("loc") or ()))
        field = f"{_SNAPSHOT_FIELD}.{path}" if path else _SNAPSHOT_FIELD
        if field not in fields:
            fields.append(field)
        if len(fields) >= _MAX_ERROR_FIELDS:
            break
    return fields or [_SNAPSHOT_FIELD]


def _error_reason(error: ValidationError) -> str:
    """稳定 reason：自定义校验器 slug，否则 Pydantic 稳定错误类型代码。"""
    errors = error.errors()
    if not errors:
        return "invalid_snapshot"
    message = str(errors[0].get("msg") or "")
    if message.startswith(_VALUE_ERROR_PREFIX):
        slug = message[len(_VALUE_ERROR_PREFIX) :]
        if _STABLE_SLUG.match(slug):
            return slug
    reason = str(errors[0].get("type") or "")
    return reason if _STABLE_SLUG.match(reason) else "invalid_snapshot"


# ---------- 历史事实批量聚合 ----------


def _history_conditions(project_id: int, period_end: datetime) -> tuple[Any, ...]:
    """共享过滤条件：逐作品下界在 SQL 中表达，不把事件读进 Python 再过滤。

    统一以 UTC（``to_store``）绑定右开上界，使 PostgreSQL timestamptz 与 SQLite
    测试库（不保留 tzinfo）得到同一瞬时边界。
    """
    return (
        TrackedWork.project_id == project_id,
        TrackedWork.is_deleted.is_(False),
        WorkCitationEvent.project_id == project_id,
        WorkCitationEvent.business_at >= TrackedWork.created_at,
        WorkCitationEvent.business_at < to_store(period_end),
    )


def _count_active_works(db: Session, project_id: int) -> int:
    """候选全集规模：全部未删除追踪作品（不要求被引用）。"""
    return int(
        db.execute(
            select(func.count())
            .select_from(TrackedWork)
            .where(
                TrackedWork.project_id == project_id,
                TrackedWork.is_deleted.is_(False),
            )
        ).scalar()
        or 0
    )


def _aggregate_cited_works(
    db: Session, conditions: tuple[Any, ...]
) -> list[Any]:
    """主聚合：每篇被引用作品一行（引用事件数 + 最近引用时间 + 展示字段）。

    ``count(WorkCitationEvent.id)`` 即去重后的「作品 × 回答」事件数；绝不使用
    ``matched_citation_count``。INNER JOIN + GROUP BY 保证每组至少 1 个事件。
    """
    return list(
        db.execute(
            select(
                TrackedWork.id,
                TrackedWork.title,
                TrackedWork.source_url,
                TrackedWork.source_name,
                TrackedWork.normalized_domain,
                TrackedWork.published_at,
                TrackedWork.created_at,
                func.count(WorkCitationEvent.id).label("citation_count"),
                func.max(WorkCitationEvent.business_at).label("last_cited_at"),
                func.sum(
                    case(
                        (
                            WorkCitationEvent.actual_matched_citation_count > 0,
                            1,
                        ),
                        else_=0,
                    )
                ).label("actual_citation_count"),
                func.max(
                    case(
                        (
                            WorkCitationEvent.actual_matched_citation_count > 0,
                            WorkCitationEvent.business_at,
                        )
                    )
                ).label("actual_last_cited_at"),
            )
            .select_from(TrackedWork)
            .join(WorkCitationEvent, WorkCitationEvent.work_id == TrackedWork.id)
            .where(*conditions)
            .group_by(TrackedWork.id)
        ).all()
    )


def _load_platform_names(db: Session, codes: set[str]) -> dict[str, str]:
    if not codes:
        return {}
    rows = db.execute(
        select(AIPlatform).where(AIPlatform.platform_code.in_(codes))
    ).scalars().all()
    return {row.platform_code: row.platform_name for row in rows}


def _load_citing_platforms_by_work(
    db: Session,
    conditions: tuple[Any, ...],
    *,
    actual_only: bool = False,
) -> dict[int, list[str]]:
    """每作品的引用平台去重：``work_id + platform_code`` 唯一，缺元数据回退 code。"""
    statement = (
        select(WorkCitationEvent.work_id, WorkCitationEvent.platform_code)
        .select_from(WorkCitationEvent)
        .join(TrackedWork, TrackedWork.id == WorkCitationEvent.work_id)
        .where(*conditions)
        .distinct()
    )
    if actual_only:
        statement = statement.where(
            WorkCitationEvent.actual_matched_citation_count > 0
        )
    rows = db.execute(statement).all()
    name_map = _load_platform_names(
        db, {str(code) for _work_id, code in rows if code}
    )
    result: dict[int, list[str]] = {}
    for work_id, code in rows:
        if not code:
            continue
        result.setdefault(int(work_id), []).append(name_map.get(str(code), str(code)))
    return {work_id: sorted(names) for work_id, names in result.items()}


def _load_questions_by_work(
    db: Session,
    conditions: tuple[Any, ...],
    *,
    actual_only: bool = False,
) -> dict[int, list[str]]:
    """每作品涉及问题：``work_id + prompt_id`` 去重，按首次引用时间稳定排序。"""
    statement = (
        select(
            WorkCitationEvent.work_id,
            WorkCitationEvent.prompt_id,
            func.min(WorkCitationEvent.business_at).label("first_cited_at"),
        )
        .select_from(WorkCitationEvent)
        .join(TrackedWork, TrackedWork.id == WorkCitationEvent.work_id)
        .where(*conditions)
        .group_by(WorkCitationEvent.work_id, WorkCitationEvent.prompt_id)
        .order_by(
            WorkCitationEvent.work_id,
            func.min(WorkCitationEvent.business_at),
            WorkCitationEvent.prompt_id,
        )
    )
    if actual_only:
        statement = statement.where(
            WorkCitationEvent.actual_matched_citation_count > 0
        )
    rows = db.execute(statement).all()
    prompt_ids = {int(row.prompt_id) for row in rows}
    prompt_map: dict[int, str] = {}
    if prompt_ids:
        prompt_map = {
            int(pid): text
            for pid, text in db.execute(
                select(Prompt.id, Prompt.prompt_text).where(
                    Prompt.id.in_(tuple(prompt_ids))
                )
            ).all()
        }
    result: dict[int, list[str]] = {}
    for row in rows:
        result.setdefault(int(row.work_id), []).append(
            prompt_map.get(int(row.prompt_id)) or f"Prompt #{int(row.prompt_id)}"
        )
    return result


# ---------- 组装 ----------


def _build_section(
    db: Session,
    project_id: int,
    period_end: datetime,
    timezone: str,
) -> dict[str, Any]:
    conditions = _history_conditions(project_id, period_end)
    aggregate_rows = _aggregate_cited_works(db, conditions)
    platforms_by_work = _load_citing_platforms_by_work(db, conditions)
    actual_platforms_by_work = _load_citing_platforms_by_work(
        db, conditions, actual_only=True
    )
    questions_by_work = _load_questions_by_work(db, conditions)
    actual_questions_by_work = _load_questions_by_work(
        db, conditions, actual_only=True
    )

    rows: list[dict[str, Any]] = []
    sort_keys: list[float] = []
    for row in aggregate_rows:
        work_id = int(row.id)
        questions = questions_by_work.get(work_id) or []
        actual_questions = actual_questions_by_work.get(work_id) or []
        last_cited_at = row.last_cited_at
        actual_last_cited_at = row.actual_last_cited_at
        rows.append(
            {
                "work_id": work_id,
                "work_title": row.title,
                "tracking_started_at": to_store(row.created_at),
                "publish_platform": row.source_name or row.normalized_domain,
                "published_at": format_local_datetime(row.published_at, timezone),
                "url": row.source_url,
                "citing_platforms": platforms_by_work.get(work_id) or [],
                "question_count": len(questions),
                "questions": questions,
                "citation_count": int(row.citation_count or 0),
                # 最近引用 = MAX(business_at)，按项目时区格式化
                "last_cited_at": format_local_datetime(last_cited_at, timezone),
                "actual_citation_count": int(row.actual_citation_count or 0),
                "actual_last_cited_at": (
                    format_local_datetime(actual_last_cited_at, timezone)
                    if actual_last_cited_at is not None
                    else None
                ),
                "actual_citing_platforms": actual_platforms_by_work.get(
                    work_id
                )
                or [],
                "actual_question_count": len(actual_questions),
                "actual_questions": actual_questions,
            }
        )
        # datetime 不能直接取负值：保留 UTC 时间戳数值作为排序键
        sort_keys.append(
            from_store(last_cited_at).timestamp() if last_cited_at else 0.0
        )

    # 排序：引用次数降序 → 最近引用降序 → work_id 升序
    ordered = sorted(
        zip(rows, sort_keys),
        key=lambda pair: (-pair[0]["citation_count"], -pair[1], pair[0]["work_id"]),
    )
    works = [row for row, _key in ordered]

    return {
        "status": section_status(
            SECTION_STATUS_COMPLETE, "complete", "历史引用数据已计算"
        ).to_dict(),
        # 统计截至报告周期结束（右开上界），不使用 Worker 生成时刻
        "as_of": format_local_datetime(period_end, timezone),
        "active_tracked_work_count": _count_active_works(db, project_id),
        "historically_cited_work_count": len(works),
        "actual_historically_cited_work_count": sum(
            1 for row in works if int(row["actual_citation_count"]) > 0
        ),
        "works": works,
    }


def _build_unavailable_section(
    project_id: int, period_end: datetime, timezone: str, reason: str
) -> dict[str, Any]:
    """匹配规则切换/未发布时的 2.6 章节占位：不把未知统计表现为 0 条引用。"""
    return {
        "status": section_status(
            SECTION_STATUS_UNAVAILABLE,
            reason,
            "作品引用匹配规则切换中，历史引用暂不可用",
        ).to_dict(),
        "as_of": format_local_datetime(period_end, timezone),
        # 匹配不可用时不读取库存统计，避免把切换期数据表现为已计算。
        "active_tracked_work_count": 0,
        "historically_cited_work_count": 0,
        "actual_historically_cited_work_count": 0,
        "works": [],
    }


def build_work_citation_history_snapshot(
    db: Session,
    project_id: int,
    period_end: datetime,
    timezone: str,
) -> dict[str, Any]:
    """实时构建 2.6 完整结构化快照（无副作用，不写库、不调用 LLM）。

    返回值已按 Schema 归一化：构建输出与校验回灌结果逐字节一致，因此可以用
    ``canonical_json_hash()`` 直接作为冻结与复用判据。
    """
    policy = load_work_citation_match_policy(db, project_id)
    if policy.unavailable_reason is not None:
        section = _build_unavailable_section(
            project_id, period_end, timezone, policy.unavailable_reason
        )
        matching_policy = None
    else:
        section = _build_section(db, project_id, period_end, timezone)
        matching_policy = {
            "code": policy.code,
            "generation": policy.published_generation,
        }
    payload = {
        "schema_version": WORK_CITATION_HISTORY_SCHEMA_VERSION,
        "project_id": project_id,
        "period_end": to_store(period_end),
        "captured_at": to_store(now_store()),
        "matching_policy": matching_policy,
        "section": section,
    }
    return WorkCitationHistorySnapshotV3.model_validate(payload).model_dump(
        mode="json"
    )


def validate_work_citation_history_snapshot(
    payload: dict[str, Any],
    *,
    project_id: int,
    period_end: datetime,
) -> dict[str, Any]:
    """校验快照结构与报告身份；不合格统一抛 40923（不回退实时历史事实）。

    错误详情只返回字段路径与稳定 reason，绝不回显 URL、Prompt 或快照正文。
    """
    if not isinstance(payload, dict):
        raise work_citation_history_snapshot_error(
            fields=[_SNAPSHOT_FIELD], reason="missing_or_not_a_dict"
        )
    schema_version = payload.get("schema_version")
    snapshot_model = {
        "1.0": WorkCitationHistorySnapshotV1,
        "2.0": WorkCitationHistorySnapshotV2,
        "3.0": WorkCitationHistorySnapshotV3,
    }.get(schema_version)
    if snapshot_model is None:
        raise work_citation_history_snapshot_error(
            fields=[f"{_SNAPSHOT_FIELD}.schema_version"],
            reason="unsupported_schema_version",
        )
    try:
        parsed = snapshot_model.model_validate(payload)
    except ValidationError as exc:
        raise work_citation_history_snapshot_error(
            fields=_error_fields(exc), reason=_error_reason(exc)
        ) from exc
    if parsed.project_id != project_id:
        raise work_citation_history_snapshot_error(
            fields=[f"{_SNAPSHOT_FIELD}.project_id"], reason="project_id_mismatch"
        )
    if to_store(parsed.period_end) != to_store(period_end):
        raise work_citation_history_snapshot_error(
            fields=[f"{_SNAPSHOT_FIELD}.period_end"], reason="period_end_mismatch"
        )
    return parsed.model_dump(mode="json")


def work_citation_history_section(payload: dict[str, Any]) -> dict[str, Any]:
    """从已校验快照取出展示用 section（深拷贝，调用方修改不回写快照）。"""
    return deepcopy(payload["section"])
