"""全域 LLM 失败审计 ORM（geo_llm_call_log 泛化表）。

供 geo_monitoring 与 geo_generate 共享；业务代码不直接操作该模型，
统一经 app.core.llm_failure_log 的 DbLLMFailureSink 写入。
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import BaseModel


class LLMCallLog(BaseModel):
    __tablename__ = "geo_llm_call_log"
    __table_args__ = (
        CheckConstraint(
            "failure_stage IN ('setup', 'invoke', 'parse')",
            name="ck_geo_llm_call_log_stage",
        ),
        CheckConstraint(
            "error_category IN ('config', 'initialization', 'timeout', "
            "'rate_limited', 'network', 'provider', 'parse', 'validation', 'unknown')",
            name="ck_geo_llm_call_log_category",
        ),
        UniqueConstraint("call_id", name="uq_geo_llm_call_log_call_id"),
        Index("ix_geo_llm_call_log_run", "run_id"),
        Index("ix_geo_llm_call_log_project", "project_id"),
        Index(
            "ix_geo_llm_call_log_tenant_source_created",
            "tenant_id",
            "source",
            "created_at",
        ),
        Index(
            "ix_geo_llm_call_log_tenant_biz_created",
            "tenant_id",
            "biz_type",
            "biz_id",
            "created_at",
        ),
    )

    # 每个逻辑调用的 UUID，日志幂等键
    call_id: Mapped[str] = mapped_column(String(36), nullable=False)
    # 客户端或链路关联标识，不唯一
    request_id: Mapped[str] = mapped_column(String(128), nullable=False)
    # 已登记调用来源与来源内具体操作（禁止业务代码传入任意字符串）
    source: Mapped[str] = mapped_column(String(64), nullable=False)
    operation: Mapped[str] = mapped_column(String(64), nullable=False)
    # 泛化业务实体关联
    biz_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    biz_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    # 项目与监测 Run 快捷关联，无外键
    project_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    run_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # 监测平台上下文
    platform_code: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # 实际供应商和模型；配置阶段可能为空
    provider: Mapped[str | None] = mapped_column(String(64), nullable=True)
    model: Mapped[str | None] = mapped_column(String(128), nullable=True)
    # Prompt 模板与版本
    template_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    prompt_version: Mapped[str | None] = mapped_column(String(50), nullable=True)
    # 失败阶段与分类（CheckConstraint 固定集合）
    failure_stage: Mapped[str] = mapped_column(String(20), nullable=False)
    error_category: Mapped[str] = mapped_column(String(20), nullable=False)
    # 原始异常或内部错误码的稳定标识
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # 脱敏后的错误摘要与证据正文（正文先脱敏后截断）
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    rendered_prompt: Mapped[str | None] = mapped_column(Text, nullable=True)
    raw_response: Mapped[str | None] = mapped_column(Text, nullable=True)
    # repair 诊断详情：首次解析错误、repair 原文与 repair 解析错误；
    # 空字符串与未调用/无响应（NULL）语义可区分
    initial_parse_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    repair_raw_response: Mapped[str | None] = mapped_column(Text, nullable=True)
    repair_parse_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 实际传输尝试总数；setup 失败为 0
    attempts: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    repair_attempted: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false", nullable=False
    )
    prompt_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    completion_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
