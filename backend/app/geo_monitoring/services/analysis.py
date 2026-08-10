"""分析域 ORM 映射、持久化与 LangGraph 编排入口。"""

from __future__ import annotations

import logging
import re
from collections import defaultdict
from collections.abc import Callable
from dataclasses import asdict, dataclass, is_dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    select,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, Session, mapped_column

from app.core.config import Settings
from app.core.database import SessionLocal
from app.core.exceptions import BusinessException
from app.core.timezone import now_store
from app.geo_monitoring.adapters.errors import REDACTED, sanitize_message
from app.geo_monitoring.agents.llm import (
    AgentLLMClient,
    AgentLLMConfig,
    LLMCallFailureRecord,
    UnconfiguredAgentLLMClient,
    create_agent_llm_client,
)
from app.geo_monitoring.agents.schemas import SCHEMA_VERSION
from app.geo_monitoring.models import (
    Brand,
    BrandAlias,
    MonitorProject,
    MonitorRun,
)
from app.geo_monitoring.observation_models import (
    Observation,
    ObservationBrand,
    ObservationCitation,
    RunBrandScope,
)
from app.geo_monitoring.services.competitor_scope import resolve_competitor_brand_ids
from app.geo_monitoring.services.runs import RUN_TERMINAL_STATUSES

from app.models.base import BaseModel

JSON_VALUE = JSONB().with_variant(
    __import__("sqlalchemy", fromlist=["JSON"]).JSON(), "sqlite"
)

logger = logging.getLogger(__name__)

_ANALYSIS_ERROR_SECRET_PATTERNS = (
    re.compile(r"sk-[A-Za-z0-9_-]+"),
    re.compile(r"(?i)(api[_-]?key|secret|token|password)\s*[:=]\s*\S+"),
)


def _sanitize_analysis_error_message(message: str) -> str:
    from app.core.config import get_settings

    cfg = get_settings()
    secrets = (
        cfg.AGENT_LLM_API_KEY,
        cfg.DATABASE_URL,
    )
    sanitized = sanitize_message(message, secrets)
    for pattern in _ANALYSIS_ERROR_SECRET_PATTERNS:
        sanitized = pattern.sub(REDACTED, sanitized)
    return sanitized


class AgentExecution(BaseModel):
    __tablename__ = "geo_agent_execution"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'running', 'success', 'failed', 'skipped')",
            name="ck_geo_agent_execution_status",
        ),
        Index(
            "uq_geo_agent_execution_run_agent",
            "run_id",
            "agent_code",
            "schema_version",
            text("coalesce(platform_code, '')"),
            unique=True,
        ),
        Index(
            "ix_geo_agent_execution_run_platform_agent",
            "run_id",
            "platform_code",
            "agent_code",
        ),
    )

    run_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("geo_monitor_run.id", ondelete="CASCADE"),
        nullable=False,
    )
    platform_code: Mapped[str | None] = mapped_column(String(32), nullable=True)
    agent_code: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(
        String(20), default="pending", server_default="pending", nullable=False
    )
    schema_version: Mapped[str] = mapped_column(
        String(20), default="1.0", server_default="1.0", nullable=False
    )
    input_snapshot: Mapped[dict | None] = mapped_column(JSON_VALUE, nullable=True)
    output_json: Mapped[dict | None] = mapped_column(JSON_VALUE, nullable=True)
    model_provider: Mapped[str | None] = mapped_column(String(100), nullable=True)
    model_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    prompt_version: Mapped[str | None] = mapped_column(String(50), nullable=True)
    prompt_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    completion_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(
        DateTime(), nullable=True
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(), nullable=True
    )


class LLMCallLog(BaseModel):
    __tablename__ = "geo_llm_call_log"
    __table_args__ = (
        CheckConstraint(
            "error_category IN "
            "('timeout', 'rate_limited', 'network', 'provider', 'parse', 'validation')",
            name="ck_geo_llm_call_log_category",
        ),
        UniqueConstraint("run_id", "request_id", name="uq_geo_llm_call_log_run_request"),
        Index("ix_geo_llm_call_log_run", "run_id"),
    )

    # 按 spec：run_id 不加外键，仅普通索引列
    run_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    agent_code: Mapped[str] = mapped_column(String(64), nullable=False)
    platform_code: Mapped[str | None] = mapped_column(String(32), nullable=True)
    template_key: Mapped[str] = mapped_column(String(64), nullable=False)
    request_id: Mapped[str] = mapped_column(String(128), nullable=False)
    prompt_version: Mapped[str | None] = mapped_column(String(50), nullable=True)
    error_category: Mapped[str] = mapped_column(String(20), nullable=False)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    rendered_prompt: Mapped[str | None] = mapped_column(Text, nullable=True)
    raw_response: Mapped[str | None] = mapped_column(Text, nullable=True)
    repair_attempted: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false", nullable=False
    )
    attempts: Mapped[int] = mapped_column(
        Integer, default=1, server_default="1", nullable=False
    )
    prompt_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    completion_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)


class DbLLMFailureSink:
    """把 LLM 失败调用记录写入 geo_llm_call_log（独立短会话、失败不抛）。"""

    def __init__(
        self, session_factory: Callable[[], Session] | None = None
    ) -> None:
        self._session_factory = session_factory or SessionLocal

    def __call__(self, record: LLMCallFailureRecord) -> None:
        # 无 run 上下文的失败不落库：sink 只记录分析链路失败
        if record.run_id is None:
            return
        # 注意：这里在 async 分析流程中做同步 DB 写入，会阻塞事件循环；
        # 失败日志频率低、量小，为换取实现简单与写盘确定性而接受该代价。
        try:
            db = self._session_factory()
            try:
                # upsert 按 (run_id, request_id) 唯一约束幂等；查询过滤 is_deleted，
                # 但唯一约束不区分逻辑删除，软删行存在时新增会因 IntegrityError
                # 走下方兜底（日志告警 + 丢弃该记录），不会污染既有行。
                existing = db.execute(
                    select(LLMCallLog).where(
                        LLMCallLog.run_id == record.run_id,
                        LLMCallLog.request_id == record.request_id,
                        LLMCallLog.is_deleted.is_(False),
                    )
                ).scalar_one_or_none()
                if existing is None:
                    db.add(LLMCallLog(**asdict(record)))
                else:
                    for key, value in asdict(record).items():
                        setattr(existing, key, value)
                db.commit()
            finally:
                db.close()
        except Exception:  # noqa: BLE001
            logger.warning(
                "llm failure log write failed run_id=%s request_id=%s",
                record.run_id,
                record.request_id,
                exc_info=True,
            )


# 递归将 Decimal、datetime 等转为 JSON 可序列化值
def _json_default(value: Any) -> Any:
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if is_dataclass(value):
        return {key: _json_default(item) for key, item in asdict(value).items()}
    if isinstance(value, dict):
        return {key: _json_default(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_default(item) for item in value]
    return value


# 将分析状态字典序列化为 JSON 兼容结构
def serialize_state(state: dict[str, Any]) -> dict[str, Any]:
    return _json_default(dict(state))


# 从应用配置构建 Agent LLM 客户端参数
def build_agent_llm_config(settings: Settings | None = None) -> AgentLLMConfig:
    if settings is None:
        from app.core.config import get_settings

        cfg = get_settings()
    else:
        cfg = settings
    missing: list[str] = []
    if not cfg.AGENT_LLM_BASE_URL.strip():
        missing.append("AGENT_LLM_BASE_URL")
    if not cfg.AGENT_LLM_API_KEY.strip():
        missing.append("AGENT_LLM_API_KEY")
    if not cfg.AGENT_LLM_MODEL.strip():
        missing.append("AGENT_LLM_MODEL")
    if missing:
        raise BusinessException(
            message="Agent LLM 配置不完整，请设置: " + ", ".join(missing),
            code=50301,
            status_code=503,
        )
    return AgentLLMConfig(
        base_url=cfg.AGENT_LLM_BASE_URL.strip(),
        api_key=cfg.AGENT_LLM_API_KEY.strip(),
        model=cfg.AGENT_LLM_MODEL.strip(),
        provider=cfg.AGENT_LLM_PROVIDER,
        timeout_seconds=float(cfg.AGENT_LLM_TIMEOUT_SECONDS),
        max_attempts=cfg.AGENT_LLM_MAX_ATTEMPTS,
        retry_base_seconds=float(cfg.AGENT_LLM_RETRY_BASE_SECONDS),
        retry_max_delay_seconds=float(cfg.AGENT_LLM_RETRY_MAX_DELAY_SECONDS),
        retry_jitter_seconds=float(cfg.AGENT_LLM_RETRY_JITTER_SECONDS),
        max_failure_log_chars=cfg.LLM_FAILURE_LOG_MAX_CHARS,
    )


def resolve_agent_llm_client(
    settings: Settings | None = None,
) -> AgentLLMClient | UnconfiguredAgentLLMClient:
    """解析 Agent LLM 客户端；配置缺失时返回本地失败占位客户端。"""
    if settings is None:
        from app.core.config import get_settings

        cfg = get_settings()
    else:
        cfg = settings
    missing: list[str] = []
    if not cfg.AGENT_LLM_BASE_URL.strip():
        missing.append("AGENT_LLM_BASE_URL")
    if not cfg.AGENT_LLM_API_KEY.strip():
        missing.append("AGENT_LLM_API_KEY")
    if not cfg.AGENT_LLM_MODEL.strip():
        missing.append("AGENT_LLM_MODEL")
    if missing:
        return UnconfiguredAgentLLMClient(missing_fields=tuple(missing))
    sink: Callable[[LLMCallFailureRecord], None] | None = None
    if cfg.LLM_FAILURE_LOG_ENABLED:
        sink = DbLLMFailureSink()
    return create_agent_llm_client(build_agent_llm_config(settings), failure_sink=sink)


def summarize_analysis_llm_failures(
    platform_failures: dict[str, list[str]] | None,
    execution_records: list[dict[str, Any]] | None,
) -> dict[str, Any]:
    """汇总 LLM 降级/失败信息，供 run.result_json.analysis_error 写入。"""
    failures = platform_failures or {}
    deduped_failures = {
        platform: sorted(set(agent_codes))
        for platform, agent_codes in failures.items()
    }
    failed_agents = sorted(
        {
            agent_code
            for agent_codes in deduped_failures.values()
            for agent_code in agent_codes
        }
    )
    messages: list[str] = []
    for record in execution_records or []:
        if record.get("status") != "failed":
            continue
        message = (record.get("error_message") or "").strip()
        if message and message not in messages:
            messages.append(message)
    summary = {
        "kind": "llm_degraded",
        "failed_agents": failed_agents,
        "platform_failures": deduped_failures,
    }
    if messages:
        summary["message"] = "; ".join(messages[:3])
    return summary


def record_run_analysis_error(
    db: Session,
    run: MonitorRun,
    message: str,
    *,
    status: str = "failed",
    commit: bool = True,
) -> None:
    """将脱敏后的分析失败摘要写回 run。"""
    sanitized = _sanitize_analysis_error_message(message)
    run.analysis_status = status
    run.error_message = sanitized
    result_json = dict(run.result_json or {})
    result_json["analysis_error"] = {
        "kind": "analysis_failed",
        "message": sanitized,
    }
    run.result_json = result_json
    # 同步收尾 orchestrator 执行记录，避免 failed 的 run 仍挂着 running 的执行
    _upsert_orchestrator_execution(
        db,
        run_id=run.id,
        status=status,
        finished_at=now_store(),
        error_message=sanitized,
    )
    if commit:
        db.commit()


# 根据运行 ID 加载分析所需的运行、品牌与成功答案上下文
@dataclass(frozen=True)
class _ObservationBrandView:
    """Observation 配置品牌事实视图（配置品牌 + provider 有效排名合并语义）。"""

    brand_id: int
    is_mentioned: bool
    mention_count: int
    first_position: int | None
    sentiment: str | None
    effective_rank: int | None


def _attach_observation_facts(
    db: Session,
    observations: list[Any],
) -> None:
    """批量挂载 Observation 的引用事实与配置品牌事实视图。

    - ``observation.citations``：ObservationCitation 行；
    - ``observation.brand_results``：``_ObservationBrandView`` 列表，molizhishu 下
      ``effective_rank`` 取 ObservationBrand.rank_no（provider 有效名次），
      其它来源为 None，由本地 first_position 相对排名口径计算。
    """
    if not observations:
        return
    observation_ids = [obs.id for obs in observations]

    citations_by_obs: dict[int, list[ObservationCitation]] = defaultdict(list)
    for citation in db.execute(
        select(ObservationCitation)
        .where(ObservationCitation.observation_id.in_(observation_ids))
        .order_by(
            ObservationCitation.observation_id,
            ObservationCitation.citation_no,
        )
    ).scalars():
        citations_by_obs[citation.observation_id].append(citation)

    brand_views_by_obs: dict[int, list[_ObservationBrandView]] = defaultdict(list)
    rows = db.execute(
        select(ObservationBrand, RunBrandScope)
        .join(RunBrandScope, RunBrandScope.id == ObservationBrand.run_brand_scope_id)
        .where(
            ObservationBrand.observation_id.in_(observation_ids),
            RunBrandScope.is_configured.is_(True),
            RunBrandScope.configured_brand_id_snapshot.is_not(None),
        )
        .order_by(
            ObservationBrand.observation_id,
            RunBrandScope.configured_brand_id_snapshot,
        )
    ).all()
    for brand, scope in rows:
        brand_views_by_obs[brand.observation_id].append(
            _ObservationBrandView(
                brand_id=int(scope.configured_brand_id_snapshot),
                is_mentioned=brand.is_mentioned,
                mention_count=brand.mention_count,
                first_position=brand.first_position,
                sentiment=brand.sentiment_label,
                effective_rank=(
                    brand.rank_no
                    if (brand.rank_source or "") == "molizhishu"
                    else None
                ),
            )
        )

    for observation in observations:
        observation.citations = citations_by_obs.get(observation.id, [])
        observation.brand_results = brand_views_by_obs.get(observation.id, [])


def load_run_context(db: Session, run_id: int) -> dict[str, Any]:
    # 查询运行记录
    run = db.execute(
        select(MonitorRun).where(
            MonitorRun.id == run_id,
            MonitorRun.is_deleted.is_(False),
        )
    ).scalar_one()

    # 加载所属项目
    project = db.execute(
        select(MonitorProject).where(
            MonitorProject.id == run.project_id,
            MonitorProject.is_deleted.is_(False),
        )
    ).scalar_one()

    # 加载活跃品牌并定位目标品牌
    brands = list(
        db.execute(
            select(Brand).where(
                Brand.project_id == run.project_id,
                Brand.is_deleted.is_(False),
                Brand.status == "active",
            )
        )
        .scalars()
        .all()
    )
    target = next((brand for brand in brands if brand.brand_type == "target"), None)
    if target is None:
        raise ValueError(f"run {run_id} has no active target brand")

    # 加载目标品牌的启用别名
    aliases = list(
        db.execute(
            select(BrandAlias).where(
                BrandAlias.brand_id == target.id,
                BrandAlias.is_deleted.is_(False),
                BrandAlias.enabled.is_(True),
            )
        )
        .scalars()
        .all()
    )

    competitor_ids = [
        brand.id for brand in brands if brand.brand_type == "competitor"
    ]
    brand_names = {brand.id: brand.brand_name for brand in brands}

    # 加载本次运行下成功采集的 Observation 事实及关联引用/配置品牌事实
    # （品牌/引用事实由 load_run_data 前置的 normalize_run_observation_facts 写入）
    answers = list(
        db.execute(
            select(Observation)
            .where(
                Observation.run_id == run_id,
                Observation.status == "success",
            )
            .order_by(Observation.id)
        )
        .scalars()
        .all()
    )
    _attach_observation_facts(db, answers)

    resolved_competitor_ids = resolve_competitor_brand_ids(
        brands=brands,
        target_brand_id=target.id,
        answers=answers,
    )

    return {
        "run": run,
        "project": project,
        "target_brand_id": target.id,
        "target_brand_name": target.brand_name,
        "target_aliases": tuple(alias.alias_name for alias in aliases),
        "competitor_brand_ids": resolved_competitor_ids,
        "configured_competitor_ids": tuple(competitor_ids),
        "brand_names": brand_names,
        "official_domain": project.official_domain or "",
        "platform_codes": tuple(run.platform_codes or ()),
        "prompt_set_version": run.prompt_set_version,
        "answers": answers,
    }


def _upsert_orchestrator_execution(
    db: Session,
    *,
    run_id: int,
    status: str,
    started_at: datetime | None = None,
    finished_at: datetime | None = None,
    error_message: str | None = None,
    input_snapshot: dict[str, Any] | None = None,
) -> None:
    """插入或更新 analysis_orchestrator 执行记录，作为分析生命周期的锚点。

    让 analysis_status=running 时一定能查到一条 orchestrator 执行，避免
    “run 显示 running 但 geo_agent_execution 为 0” 的不可观测状态。
    """
    existing = db.execute(
        select(AgentExecution).where(
            AgentExecution.run_id == run_id,
            AgentExecution.agent_code == "analysis_orchestrator",
            AgentExecution.schema_version == SCHEMA_VERSION,
            AgentExecution.platform_code.is_(None),
            AgentExecution.is_deleted.is_(False),
        )
    ).scalar_one_or_none()

    if existing is None:
        db.add(
            AgentExecution(
                run_id=run_id,
                platform_code=None,
                agent_code="analysis_orchestrator",
                status=status,
                schema_version=SCHEMA_VERSION,
                input_snapshot=input_snapshot,
                started_at=started_at,
                finished_at=finished_at,
                error_message=error_message,
            )
        )
    else:
        existing.status = status
        if started_at is not None:
            existing.started_at = started_at
        existing.finished_at = finished_at
        existing.error_message = error_message
        if input_snapshot is not None:
            existing.input_snapshot = input_snapshot
    db.flush()


# 读取 result_json 中的分析运行时信息（缺失则返回空 dict）
def _analysis_runtime(run: MonitorRun) -> dict[str, Any]:
    result_json = dict(run.result_json or {})
    return dict(result_json.get("analysis_runtime") or {})


def _write_analysis_runtime(run: MonitorRun, runtime: dict[str, Any]) -> None:
    result_json = dict(run.result_json or {})
    result_json["analysis_runtime"] = runtime
    run.result_json = result_json


def read_analysis_runtime(run: MonitorRun) -> dict[str, Any]:
    """读取 result_json 中的分析运行时信息（缺失则返回空 dict）。"""
    return _analysis_runtime(run)


def write_analysis_runtime(run: MonitorRun, runtime: dict[str, Any]) -> None:
    """将分析运行时信息写回 result_json.analysis_runtime。"""
    _write_analysis_runtime(run, runtime)


def begin_run_analysis(db: Session, run_id: int) -> MonitorRun:
    """加锁认领运行分析，防止并发重复触发。"""
    run = db.execute(
        select(MonitorRun)
        .where(
            MonitorRun.id == run_id,
            MonitorRun.is_deleted.is_(False),
        )
        .with_for_update()
    ).scalar_one_or_none()
    if run is None:
        raise BusinessException(message="监测运行不存在", code=40400)

    if run.status not in RUN_TERMINAL_STATUSES:
        raise BusinessException(
            message="采集尚未完成，暂不可分析",
            code=40910,
            status_code=409,
        )

    if run.analysis_status == "running":
        raise BusinessException(
            message="分析正在进行中，请勿重复触发",
            code=40911,
            status_code=409,
        )

    now = now_store()
    run.analysis_status = "running"
    # 立即落一条 orchestrator 执行记录，保证 running 状态可观测、可做 stale 判断
    _upsert_orchestrator_execution(
        db,
        run_id=run_id,
        status="running",
        started_at=now,
        finished_at=None,
    )
    runtime = _analysis_runtime(run)
    runtime["started_at"] = now.isoformat()
    runtime["attempt"] = int(runtime.get("attempt") or 0) + 1
    runtime.setdefault("auto_retry_count", int(runtime.get("auto_retry_count") or 0))
    _write_analysis_runtime(run, runtime)
    db.commit()
    return run


def run_analysis(
    db: Session,
    run_id: int,
    *,
    llm_client: AgentLLMClient | None = None,
    settings: Settings | None = None,
    include_state: bool = False,
) -> dict[str, Any]:
    """执行 LangGraph 分析流程并返回运行分析状态。"""
    from app.geo_monitoring.agents.graph import build_analysis_graph
    from app.geo_monitoring.services.domain_source_types import classify_run_source_types

    client = llm_client or create_agent_llm_client(build_agent_llm_config(settings))
    source_classifier_summary = classify_run_source_types(
        db,
        run_id,
        llm_client=client,
    )
    graph = build_analysis_graph(db=db, llm_client=client)
    initial_state = {
        "run_id": run_id,
        "source_classifier_summary": source_classifier_summary.to_dict(),
        "source_classifier_failed_platforms": list(
            source_classifier_summary.affected_platform_codes
        ),
    }
    # 调用 LangGraph 图完成指标计算与 Agent 编排
    final_state = graph.invoke(initial_state)

    payload: dict[str, Any] = {
        "run_id": run_id,
        "analysis_status": final_state.get("analysis_status", "failed"),
        "skip_reason": final_state.get("skip_reason"),
    }
    if include_state:
        payload["state"] = final_state
    return payload
