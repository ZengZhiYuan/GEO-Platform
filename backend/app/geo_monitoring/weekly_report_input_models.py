"""周报运营复盘输入：项目 × 自然周的已确认运营材料（追加修订）。

一行代表一个项目自然周的一次已确认输入；修订只追加、不覆盖。租户、确认时间与
操作者由服务端写入，不接受请求体字段。``payload`` 由版本化 Pydantic schema 严格
校验后落库，``payload_hash`` 是规范化内容的 SHA-256，用于同键幂等重放判定。
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.geo_monitoring.models import JSON_VALUE
from app.models.base import BaseModel

WEEKLY_REPORT_INPUT_SCHEMA_VERSION = 1
# 单份材料请求体上限（1 MiB），与方案 §3.1 一致。
WEEKLY_REPORT_INPUT_MAX_BODY_BYTES = 1_048_576


class WeeklyReportInput(BaseModel):
    __tablename__ = "geo_weekly_report_input"
    __table_args__ = (
        UniqueConstraint(
            "project_id",
            "period_start",
            "period_end",
            "revision_no",
            name="uq_geo_weekly_report_input_project_period_revision",
        ),
        UniqueConstraint(
            "project_id",
            "period_start",
            "period_end",
            "submission_key",
            name="uq_geo_weekly_report_input_project_period_submission",
        ),
        CheckConstraint(
            "period_start < period_end",
            name="ck_geo_weekly_report_input_period_order",
        ),
        CheckConstraint(
            "revision_no >= 1",
            name="ck_geo_weekly_report_input_revision_no",
        ),
        CheckConstraint(
            "base_revision >= 0 AND base_revision < revision_no",
            name="ck_geo_weekly_report_input_base_revision",
        ),
        CheckConstraint(
            "schema_version >= 1",
            name="ck_geo_weekly_report_input_schema_version",
        ),
        Index(
            "ix_geo_weekly_report_input_project_period_revision",
            "project_id",
            "period_start",
            "period_end",
            "revision_no",
        ),
        Index(
            "ix_geo_weekly_report_input_project_confirmed",
            "project_id",
            "confirmed_at",
        ),
    )

    project_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("geo_monitor_project.id", ondelete="CASCADE"),
        nullable=False,
    )
    # 左闭右开 UTC 边界；业务自然周校验在服务层按 Asia/Shanghai 执行。
    period_start: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    period_end: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    revision_no: Mapped[int] = mapped_column(Integer, nullable=False)
    base_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    # 提交键：同项目同周唯一；同键同内容返回原修订，同键异内容 409。
    submission_key: Mapped[str] = mapped_column(String(128), nullable=False)
    # 规范化 payload 的 SHA-256（十六进制）。
    payload_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    schema_version: Mapped[int] = mapped_column(
        Integer, default=WEEKLY_REPORT_INPUT_SCHEMA_VERSION, nullable=False
    )
    payload: Mapped[dict] = mapped_column(JSON_VALUE, nullable=False)
    # 服务端确认时间与可信操作者。
    confirmed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=func.now()
    )
