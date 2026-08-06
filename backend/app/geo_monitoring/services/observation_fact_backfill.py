"""四个项目历史 Observation 事实回填核心（生产运维）。

回填路径：旧 query_task/answer（SQLAlchemy Core 只读）→ 新 observation
（逐 task 一条）→ 调用生产同款 normalize_run_observation_facts 重算品牌/引用
事实 → 既有完整性门禁发布。旧表只读；新事实 ID 一律来自号段服务（12 位）。

legacy-schema-contract 计划（Task 6）删除旧 ORM 类（QueryTask / Answer /
AnswerCitation / AnswerReasoning）后，本模块以独立 ``MetaData()`` 声明旧表
Core 映射（列名与旧 ORM 完全一致），避免依赖已删除的 ORM 类；该独立 MetaData
不注册进任何 Base，alembic autogenerate 不会发现这些表。部署顺序：本脚本在
新代码上运行（迁移生产数据），之后才执行 DROP 旧表的 0031 迁移。
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    DateTime,
    Integer,
    JSON,
    MetaData,
    String,
    Table,
    Text,
    false,
    func,
    select,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.engine import RowMapping
from sqlalchemy.orm import Session

from app.core.id_generator_runtime import next_segment_ids
from app.geo_monitoring.analysis.scopes import read_contains_brand_snapshot
from app.geo_monitoring.models import MonitorRun
from app.geo_monitoring.observation_models import (
    CURRENT_FACT_SCHEMA_VERSION,
    CURRENT_METRIC_VERSION,
    CURRENT_NORMALIZATION_VERSION,
    Observation,
    ObservationAnalysisState,
    ObservationBrand,
    ObservationCitation,
    RunBrandScope,
)
from app.geo_monitoring.repositories.observations import replace_citation_facts
from app.geo_monitoring.services.fact_integrity import (
    publish_run_after_integrity_check,
)
from app.geo_monitoring.services.fact_normalization import (
    normalize_run_observation_facts,
)

# ── 旧 schema 只读 Core 映射（独立 MetaData，不共享 observation_models/models
# 的 metadata，alembic autogenerate 不可见）。仅声明回填实际用到的列，
# 列名/类型与旧 ORM（见 git HEAD models.py QueryTask/Answer/AnswerCitation/
# AnswerReasoning）一致。
_LEGACY_META = MetaData()
_JSON_VALUE = JSONB().with_variant(JSON(), "sqlite")

geo_query_task = Table(
    "geo_query_task",
    _LEGACY_META,
    Column("id", BigInteger, primary_key=True, autoincrement=True),
    Column("run_id", BigInteger, nullable=False),
    Column("prompt_id", BigInteger, nullable=False),
    Column("platform_code", String(32), nullable=False),
    Column("status", String(20), nullable=False),
    Column("is_deleted", Boolean, nullable=False, server_default=false()),
    Column("request_json", _JSON_VALUE, nullable=True),
)

geo_answer = Table(
    "geo_answer",
    _LEGACY_META,
    Column("id", BigInteger, primary_key=True, autoincrement=True),
    Column("task_id", BigInteger, nullable=False),
    Column("raw_text", Text, nullable=False),
    Column("normalized_text", Text, nullable=True),
    Column("raw_response_json", _JSON_VALUE, nullable=True),
    Column("model_name", String(255), nullable=True),
    Column("prompt_tokens", Integer, nullable=False, server_default="0"),
    Column("completion_tokens", Integer, nullable=False, server_default="0"),
    Column("total_tokens", Integer, nullable=False, server_default="0"),
    Column("latency_ms", Integer, nullable=True),
    Column("collected_at", DateTime, nullable=True),
    Column("page_screenshot_url", Text, nullable=True),
    Column("provider_sentiment", String(30), nullable=True),
)

geo_answer_reasoning = Table(
    "geo_answer_reasoning",
    _LEGACY_META,
    Column("answer_id", BigInteger, nullable=False),
    Column("reasoning_summary", Text, nullable=True),
    Column("reasoning_content", Text, nullable=False),
)

geo_answer_citation = Table(
    "geo_answer_citation",
    _LEGACY_META,
    Column("id", BigInteger, primary_key=True, autoincrement=True),
    Column("answer_id", BigInteger, nullable=False),
    Column("citation_no", Integer, nullable=False),
    Column("title", String(500), nullable=True),
    Column("url", Text, nullable=True),
    Column("domain", String(255), nullable=True),
    Column("source_type", String(50), nullable=True),
    Column("quoted_text", Text, nullable=True),
    Column("site_name", String(255), nullable=True),
    Column("icon_url", Text, nullable=True),
    Column("is_citation", Boolean, nullable=False),
)

# 终态 task 的确定映射；非终态一律按失败观测处理并给出原因
_TASK_TO_OBSERVATION: dict[str, tuple[str, bool, str | None]] = {
    "success": ("success", True, None),
    "failed": ("failed", False, "collection_failed"),
    "cancelled": ("cancelled", False, "task_cancelled"),
}


def map_task_to_observation_status(
    task_status: str,
) -> tuple[str, bool, str | None]:
    """task 状态 → (observation.status, is_valid, invalid_reason)。"""
    if task_status in _TASK_TO_OBSERVATION:
        return _TASK_TO_OBSERVATION[task_status]
    return ("failed", False, f"task_not_terminal:{task_status}")


def build_observation_from_task(
    task: RowMapping,
    answer: RowMapping | None,
    *,
    project_id: int,
    normalization_version: int,
    fact_id: int,
    reasoning: RowMapping | None = None,
) -> Observation:
    """由一条旧 query_task（+ 可空 answer，+ 显式查询的 reasoning）构造新 Observation。

    legacy ORM 已删除：task / answer / reasoning 均为 Core 查询经
    ``result.mappings()`` 得到的 RowMapping（``row["col"]`` 访问）。
    """
    status, is_valid, invalid_reason = map_task_to_observation_status(task["status"])
    return Observation(
        id=fact_id,
        project_id=project_id,
        run_id=task["run_id"],
        prompt_id=task["prompt_id"],
        platform_code=task["platform_code"],
        status=status,
        is_valid=is_valid,
        invalid_reason=invalid_reason,
        contains_brand=read_contains_brand_snapshot(task["request_json"]),
        contains_brand_match_json=None,  # 旧数据无证据结构，字段可空
        raw_text=answer["raw_text"] if answer is not None else None,
        normalized_text=answer["normalized_text"] if answer is not None else None,
        raw_response_json=(
            answer["raw_response_json"] if answer is not None else None
        ),
        model_name=answer["model_name"] if answer is not None else None,
        prompt_tokens=answer["prompt_tokens"] if answer is not None else None,
        completion_tokens=(
            answer["completion_tokens"] if answer is not None else None
        ),
        total_tokens=answer["total_tokens"] if answer is not None else None,
        latency_ms=answer["latency_ms"] if answer is not None else None,
        collected_at=answer["collected_at"] if answer is not None else None,
        page_screenshot_url=(
            answer["page_screenshot_url"] if answer is not None else None
        ),
        provider_sentiment=(
            answer["provider_sentiment"] if answer is not None else None
        ),
        reasoning_summary=(
            reasoning["reasoning_summary"] if reasoning is not None else None
        ),
        reasoning_content=(
            reasoning["reasoning_content"] if reasoning is not None else None
        ),
        normalization_version=normalization_version,
    )


def build_citation_from_old(
    old_citation: RowMapping,
    *,
    observation_id: int,
    fact_id: int,
) -> ObservationCitation:
    """由旧 answer_citation 行构造 ObservationCitation 骨架。

    normalized_url / normalized_domain / classifier_version 留空，
    由 normalize_run_observation_facts 重读时按既有分类逻辑补齐。
    """
    return ObservationCitation(
        id=fact_id,
        observation_id=observation_id,
        citation_no=old_citation["citation_no"],
        title=old_citation["title"],
        url=old_citation["url"],
        domain=old_citation["domain"],
        source_type=old_citation["source_type"],
        quoted_text=old_citation["quoted_text"],
        site_name=old_citation["site_name"],
        icon_url=old_citation["icon_url"],
        is_citation=old_citation["is_citation"],
    )


@dataclass(frozen=True)
class BackfillOptions:
    project_ids: tuple[int, ...]
    dry_run: bool = False
    rebuild: bool = False
    run_ids: tuple[int, ...] = ()


@dataclass(frozen=True)
class RunReconciliation:
    run_id: int
    task_count: int
    expected_query_count: int
    observation_count: int
    answer_count: int
    success_observation_count: int
    old_citation_count: int
    new_citation_count: int
    integrity_status: str | None
    passed: bool


def list_eligible_runs(db: Session, options: BackfillOptions) -> list[MonitorRun]:
    """入选 Run（按 id 升序）：指定 run_ids 时以显式清单为准（不再要求终态，
    用户指定为权威），仍与 project_ids 取交集、排除 is_deleted；
    未指定时取已完成且分析终态、未删除的历史 Run。"""
    stmt = (
        select(MonitorRun)
        .where(
            MonitorRun.project_id.in_(options.project_ids),
            MonitorRun.is_deleted.is_(False),
        )
        .order_by(MonitorRun.id)
    )
    if options.run_ids:
        stmt = stmt.where(MonitorRun.id.in_(options.run_ids))
    else:
        stmt = stmt.where(
            MonitorRun.status.in_(("completed", "partial_success")),
            MonitorRun.analysis_status.in_(("completed", "partial_success")),
        )
    return list(db.execute(stmt).scalars().all())


def _count(db: Session, stmt) -> int:
    return int(db.execute(stmt).scalar_one() or 0)


def reconcile_run(db: Session, run_id: int) -> RunReconciliation:
    """数量对账：旧表 vs 新表，全部满足才算 passed。"""
    run = db.get(MonitorRun, run_id)
    task_count = _count(
        db,
        select(func.count())
        .select_from(geo_query_task)
        .where(
            geo_query_task.c.run_id == run_id,
            geo_query_task.c.is_deleted.is_(False),
        ),
    )
    answer_count = _count(
        db,
        select(func.count())
        .select_from(geo_answer)
        .join(geo_query_task, geo_query_task.c.id == geo_answer.c.task_id)
        .where(
            geo_query_task.c.run_id == run_id,
            geo_query_task.c.is_deleted.is_(False),
        ),
    )
    observation_count = _count(
        db,
        select(func.count())
        .select_from(Observation)
        .where(Observation.run_id == run_id),
    )
    success_observation_count = _count(
        db,
        select(func.count())
        .select_from(Observation)
        .where(Observation.run_id == run_id, Observation.status == "success"),
    )
    old_citation_count = _count(
        db,
        select(func.count())
        .select_from(geo_answer_citation)
        .join(geo_answer, geo_answer.c.id == geo_answer_citation.c.answer_id)
        .join(geo_query_task, geo_query_task.c.id == geo_answer.c.task_id)
        .where(
            geo_query_task.c.run_id == run_id,
            geo_query_task.c.is_deleted.is_(False),
        ),
    )
    new_citation_count = _count(
        db,
        select(func.count())
        .select_from(ObservationCitation)
        .join(Observation, Observation.id == ObservationCitation.observation_id)
        .where(Observation.run_id == run_id),
    )
    integrity_status = run.fact_integrity_status if run is not None else None
    passed = (
        observation_count == task_count
        and observation_count == (run.expected_query_count if run else 0)
        and success_observation_count == answer_count
        and new_citation_count == old_citation_count
        and integrity_status == "passed"
    )
    return RunReconciliation(
        run_id=run_id,
        task_count=task_count,
        expected_query_count=run.expected_query_count if run else 0,
        observation_count=observation_count,
        answer_count=answer_count,
        success_observation_count=success_observation_count,
        old_citation_count=old_citation_count,
        new_citation_count=new_citation_count,
        integrity_status=integrity_status,
        passed=passed,
    )


def backfill_run(db: Session, run: MonitorRun) -> RunReconciliation:
    """单 Run 回填：建 Observation/引用 → 重算 → 门禁发布 → 对账。"""
    # stamp 版本字段（normalize 只处理 fact_schema_version=1 的 Run；
    # brand_scope_version 由 freeze_run_brand_scope 在 normalize 内自动计算）
    run.fact_schema_version = CURRENT_FACT_SCHEMA_VERSION
    run.normalization_version = CURRENT_NORMALIZATION_VERSION
    run.metric_version = CURRENT_METRIC_VERSION

    tasks = list(
        db.execute(
            select(geo_query_task)
            .where(
                geo_query_task.c.run_id == run.id,
                geo_query_task.c.is_deleted.is_(False),
            )
            .order_by(geo_query_task.c.id)
        )
        .mappings()
        .all()
    )
    answers = {
        row["task_id"]: row
        for row in db.execute(
            select(geo_answer).where(
                geo_answer.c.task_id.in_([task["id"] for task in tasks])
            )
        )
        .mappings()
        .all()
    }
    citations_by_task: dict[int, list[RowMapping]] = {}
    reasonings_by_answer: dict[int, RowMapping] = {}
    if answers:
        # 必须按 answer_id 关联本 Run 自己的 answer（不能拿 task_id 过滤：
        # 旧库不同表自增序列独立，其他 Run 的 answer.id 可能恰等于本 Run 的
        # task.id，按 task_id 过滤会串入外部引用或漏写全部引用）
        answer_by_id = {a["id"]: a for a in answers.values()}
        citation_rows = db.execute(
            select(geo_answer_citation).where(
                geo_answer_citation.c.answer_id.in_(list(answer_by_id))
            )
        ).mappings().all()
        for row in citation_rows:
            answer = answer_by_id[row["answer_id"]]
            citations_by_task.setdefault(answer["task_id"], []).append(row)
        reasoning_rows = db.execute(
            select(geo_answer_reasoning).where(
                geo_answer_reasoning.c.answer_id.in_(list(answer_by_id))
            )
        ).mappings().all()
        for row in reasoning_rows:
            reasonings_by_answer[row["answer_id"]] = row

    ids = next_segment_ids(len(tasks))
    observations: list[Observation] = []
    for task, fact_id in zip(tasks, ids, strict=True):
        answer = answers.get(task["id"])
        reasoning = (
            reasonings_by_answer.get(answer["id"])
            if answer is not None
            else None
        )
        observations.append(
            build_observation_from_task(
                task,
                answer,
                project_id=run.project_id,
                normalization_version=run.normalization_version,
                fact_id=fact_id,
                reasoning=reasoning,
            )
        )
    db.add_all(observations)
    db.flush()

    for obs, task in zip(observations, tasks, strict=True):
        old_citations = citations_by_task.get(task["id"])
        if not old_citations:
            continue
        citation_ids = next_segment_ids(len(old_citations))
        rows = [
            build_citation_from_old(
                old, observation_id=obs.id, fact_id=fact_id,
            )
            for old, fact_id in zip(old_citations, citation_ids, strict=True)
        ]
        replace_citation_facts(db, obs.id, rows)

    # 生产同款管线：重算品牌事实、引用分类复用、写 analysis_state
    normalize_run_observation_facts(db, run.id)

    # 既有完整性门禁：通过则置 fact_integrity_status=passed
    publish_run_after_integrity_check(db, run.id)

    return reconcile_run(db, run.id)


@dataclass(frozen=True)
class BackfillReport:
    dry_run: bool
    planned: dict[int, dict]
    succeeded: list[int]
    skipped: list[int]
    failed: dict[int, str]
    reconciliations: dict[int, RunReconciliation]

    def passed(self) -> bool:
        return not self.failed and all(
            rec.passed for rec in self.reconciliations.values()
        )


def _count_missing_contains_brand(db: Session, run_id: int) -> int:
    """统计 request_json 无法通过严格 contains_brand 快照读取的 task 数。"""
    rows = (
        db.execute(
            select(geo_query_task.c.request_json).where(
                geo_query_task.c.run_id == run_id,
                geo_query_task.c.is_deleted.is_(False),
            )
        )
        .scalars()
        .all()
    )
    missing = 0
    for request_json in rows:
        if not isinstance(request_json, dict):
            missing += 1
            continue
        value = request_json.get("contains_brand")
        if type(value) is not bool:
            missing += 1
    return missing


def plan_run(db: Session, run: MonitorRun) -> dict:
    """dry-run：只读统计该 Run 的计划行数、ID 用量与执行期风险，不写库。"""
    task_count = _count(
        db,
        select(func.count())
        .select_from(geo_query_task)
        .where(
            geo_query_task.c.run_id == run.id,
            geo_query_task.c.is_deleted.is_(False),
        ),
    )
    answer_count = _count(
        db,
        select(func.count())
        .select_from(geo_answer)
        .join(geo_query_task, geo_query_task.c.id == geo_answer.c.task_id)
        .where(
            geo_query_task.c.run_id == run.id,
            geo_query_task.c.is_deleted.is_(False),
        ),
    )
    citation_count = _count(
        db,
        select(func.count())
        .select_from(geo_answer_citation)
        .join(geo_answer, geo_answer.c.id == geo_answer_citation.c.answer_id)
        .join(geo_query_task, geo_query_task.c.id == geo_answer.c.task_id)
        .where(
            geo_query_task.c.run_id == run.id,
            geo_query_task.c.is_deleted.is_(False),
        ),
    )
    existing = _count(
        db,
        select(func.count())
        .select_from(Observation)
        .where(Observation.run_id == run.id),
    )
    return {
        "run_id": run.id,
        "project_id": run.project_id,
        "status": run.status,
        "analysis_status": run.analysis_status,
        "tasks": task_count,
        "answers": answer_count,
        "citations": citation_count,
        "expected_query_count": run.expected_query_count,
        "existing": existing,
        "contains_brand_missing": _count_missing_contains_brand(db, run.id),
        "task_mismatch": task_count != run.expected_query_count,
    }


def _delete_run_facts(db: Session, run_id: int) -> None:
    """--rebuild：删除该 Run 既有新事实（子表 → 主表 → scope）。"""
    obs_ids = select(Observation.id).where(Observation.run_id == run_id).scalar_subquery()
    db.execute(
        ObservationAnalysisState.__table__.delete().where(
            ObservationAnalysisState.observation_id.in_(obs_ids)
        )
    )
    db.execute(
        ObservationBrand.__table__.delete().where(
            ObservationBrand.observation_id.in_(obs_ids)
        )
    )
    db.execute(
        ObservationCitation.__table__.delete().where(
            ObservationCitation.observation_id.in_(obs_ids)
        )
    )
    db.execute(
        Observation.__table__.delete().where(Observation.run_id == run_id)
    )
    db.execute(
        RunBrandScope.__table__.delete().where(RunBrandScope.run_id == run_id)
    )


def backfill_projects(
    db: Session, options: BackfillOptions,
) -> BackfillReport:
    """主循环：dry-run 只规划；实跑逐 Run 独立事务 + 对账 + 报告。"""
    report = BackfillReport(
        dry_run=options.dry_run,
        planned={},
        succeeded=[],
        skipped=[],
        failed={},
        reconciliations={},
    )
    runs = list_eligible_runs(db, options)
    for run in runs:
        if options.dry_run:
            planned = plan_run(db, run)
            if planned["existing"] and not options.rebuild:
                planned["action"] = "skip"
            elif planned["existing"]:
                planned["action"] = "rebuild"
            else:
                planned["action"] = "backfill"
            report.planned[run.id] = planned
            continue
        if not options.rebuild:
            existing = _count(
                db,
                select(func.count())
                .select_from(Observation)
                .where(Observation.run_id == run.id),
            )
            if existing:
                rec = reconcile_run(db, run.id)
                if not rec.passed:
                    report.failed[run.id] = (
                        "existing_facts_failed_reconcile: "
                        f"observation={rec.observation_count}/{rec.task_count} "
                        f"success_obs={rec.success_observation_count}/{rec.answer_count} "
                        f"citation={rec.new_citation_count}/{rec.old_citation_count} "
                        f"integrity={rec.integrity_status}"
                    )
                    continue
                report.skipped.append(run.id)
                continue
        try:
            if options.rebuild:
                _delete_run_facts(db, run.id)
                run.fact_integrity_status = None
                run.fact_integrity_checked_at = None
                run.fact_integrity_report_json = None
                run.brand_scope_version = None
                db.flush()
            rec = backfill_run(db, run)
            report.reconciliations[run.id] = rec
            if not rec.passed:
                # publish 已在管线内提交（该 Run 提交点，见 Global Constraints）；
                # 对账未通过按失败处理，修复根因后以 --rebuild --run-ids <id> 重建
                report.failed[run.id] = (
                    "reconcile_failed: "
                    f"observation={rec.observation_count}/{rec.task_count} "
                    f"success_obs={rec.success_observation_count}/{rec.answer_count} "
                    f"citation={rec.new_citation_count}/{rec.old_citation_count} "
                    f"integrity={rec.integrity_status}"
                )
                continue
            report.succeeded.append(run.id)
        except Exception as exc:  # noqa: BLE001 — 运维脚本逐 Run 容错
            db.rollback()
            report.failed[run.id] = f"{type(exc).__name__}: {exc}"
    return report
