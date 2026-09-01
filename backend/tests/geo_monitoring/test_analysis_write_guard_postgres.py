"""分析写阶段并发保护 PostgreSQL 契约（opt-in：仅 MIGRATION_TEST_DATABASE_URL）。

SQLite 无法证明行锁 / advisory lock 行为；本文件所有用例仅由
``MIGRATION_TEST_DATABASE_URL`` 门控，未配置时显式 SKIP，绝不连接其他数据库。

背景（生产事故）：同一 Run 至少两个分析事务并发执行（stale 自动重入队后旧
worker 仍在跑 / 补录 force 重算），写阶段（geo_domain_source_type 缓存 upsert、
geo_observation_citation 回写、AgentExecution / PlatformInsight / run 状态）之间
没有数据库级互斥。单条 CASE UPDATE（``test_domain_source_type_backfill_postgres``
覆盖）只能保证单语句加锁顺序，多语句交错的锁序仍会触发 psycopg2
DeadlockDetected（e3q8）。

修复契约（本文件证明）：

1. 写阶段以 ``pg_advisory_xact_lock``（命名空间键 + run_id）串行化同一 Run 的
   并发写事务；锁只覆盖短写事务，LLM 调用在锁外。
2. execution token fencing 在 advisory lock 内校验：stale 接管后旧 worker 被
   fence，不得写引用/缓存/分析状态/执行记录；新 worker 正常写入。
3. stale 重入队（maybe_enqueue_run_analysis）以 FOR UPDATE + populate_existing
   串行化并发调度触发，同一 Run 只入队一次。
"""

from __future__ import annotations

import os
import threading
import time
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.geo_monitoring.models import DomainSourceType, MonitorProject, MonitorRun, Prompt, PromptSet
from app.geo_monitoring.observation_models import (
    CURRENT_FACT_SCHEMA_VERSION,
    Observation,
    ObservationCitation,
)
from app.geo_monitoring.services.analysis import begin_run_analysis
from app.geo_monitoring.services.analysis_guard import (
    AnalysisExecutionFenced,
    persist_analysis_write,
)
from app.geo_monitoring.services.domain_source_types import (
    _backfill_current_run,
    _upsert_cache,
)
from tests.geo_monitoring.test_work_citation_projection_performance_contract import (
    _pg_engine_url,
    _pg_factory,
)

_UTC = timezone.utc
_DOMAINS = ("d1.example.com", "d2.example.com")
_ROWS_PER_DOMAIN = 50
_OBSERVATION_ID = 810000000002
_CITATION_ID_BASE = 820000000101
_CACHE_SOURCE_TYPES = {"news_media", "content_social", "other"}


def _pg_seed_analysis_run(
    factory, *, token: str, stale_started_at: str | None = None, run_id: int | None = None
) -> dict:
    """一个 Run + 2 域名 × 50 引用 + result_json token（显式 ID，免号段依赖）。"""
    with factory() as db:
        project = MonitorProject(
            project_name="PG 写保护", status="active", timezone="Asia/Shanghai"
        )
        db.add(project)
        db.flush()
        prompt_set = PromptSet(
            project_id=project.id,
            set_name="问题集",
            version_no="v1",
            status="active",
            prompt_count=1,
        )
        db.add(prompt_set)
        db.flush()
        prompt = Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code="p1",
            prompt_text="哪个更好？",
            enabled=True,
        )
        db.add(prompt)
        db.flush()
        runtime = {"execution_token": token}
        if stale_started_at is not None:
            runtime["started_at"] = stale_started_at
        run = MonitorRun(
            id=run_id,
            run_no="RUN-PG-GUARD",
            project_id=project.id,
            prompt_set_id=prompt_set.id,
            prompt_set_version="v1",
            status="completed",
            collection_status="completed",
            analysis_status="running" if stale_started_at is not None else "pending",
            report_status="skipped",
            collection_source="official",
            platform_codes=["qwen_web"],
            valid_answer_count=1,
            fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
            fact_integrity_status="passed",
            completed_at=datetime(2026, 8, 20, 18, 30, 0),
            finished_at=datetime(2026, 8, 20, 18, 30, 0),
            result_json={"analysis_runtime": runtime},
        )
        db.add(run)
        db.flush()
        db.add(
            Observation(
                id=_OBSERVATION_ID,
                project_id=project.id,
                run_id=run.id,
                prompt_id=prompt.id,
                platform_code="qwen_web",
                status="success",
                is_valid=True,
                contains_brand=True,
                collected_at=datetime(2026, 8, 20, 10, 0, 0),
            )
        )
        citation_no = 1
        for domain_index, domain in enumerate(_DOMAINS):
            for row_index in range(_ROWS_PER_DOMAIN):
                db.add(
                    ObservationCitation(
                        id=(
                            _CITATION_ID_BASE
                            + domain_index * _ROWS_PER_DOMAIN
                            + row_index
                        ),
                        observation_id=_OBSERVATION_ID,
                        citation_no=citation_no,
                        url=f"https://{domain}/a",
                        normalized_url=f"https://{domain}/a",
                        domain=domain,
                        normalized_domain=domain,
                        is_citation=True,
                    )
                )
                citation_no += 1
        db.commit()
        return {"run_id": run.id, "domains": list(_DOMAINS)}


def _full_write(db, run_id: int, classifications: dict[str, str]) -> None:
    """模拟 classify_run_source_types 的完整写阶段：缓存 upsert + 引用回写。"""
    rows = {
        domain: (source_type, "llm", "pg-test-model")
        for domain, source_type in classifications.items()
    }
    _upsert_cache(db, rows, now=datetime(2026, 8, 20, 19, 0, 0))
    _backfill_current_run(db, run_id, classifications)


def _assert_citations_invalid_values(factory, run_id: int) -> None:
    with factory() as db:
        rows = db.execute(
            select(ObservationCitation).where(
                ObservationCitation.observation_id == _OBSERVATION_ID
            )
        ).scalars().all()
        assert len(rows) == _ROWS_PER_DOMAIN * len(_DOMAINS)
        assert {row.source_type for row in rows} <= _CACHE_SOURCE_TYPES


def test_concurrent_guarded_writes_serialize_without_deadlock():
    """同一 Run 两个并发写事务（同 token）在 advisory lock 下串行化、无死锁。

    修复前（无 advisory lock）：每个事务先 INSERT..ON CONFLICT 缓存行再 UPDATE
    引用行，两个进程按相反顺序加锁同一批行 → 循环等待触发 DeadlockDetected。
    修复后：写事务在 pg_advisory_xact_lock 内串行执行，后到者排队，双方均提交。
    """
    url = _pg_engine_url()
    if not url:
        pytest.skip("未配置 MIGRATION_TEST_DATABASE_URL，跳过 PostgreSQL 并发写保护回归")
    factory, engine = _pg_factory(url)
    try:
        seeded = _pg_seed_analysis_run(factory, token="tok-same")
        run_id = seeded["run_id"]
        d1, d2 = seeded["domains"]
        process_a = {d1: "news_media", d2: "content_social"}
        process_b = {d2: "news_media", d1: "content_social"}

        barrier = threading.Barrier(3)
        outcomes: list[Exception | None] = [None, None]

        def _worker(index: int, classifications: dict[str, str]) -> None:
            with factory() as db:
                try:
                    barrier.wait(timeout=10)
                    persist_analysis_write(
                        db,
                        run_id,
                        "tok-same",
                        lambda db: _full_write(db, run_id, classifications),
                    )
                except Exception as exc:  # noqa: BLE001
                    db.rollback()
                    outcomes[index] = exc

        threads = [
            threading.Thread(target=_worker, args=(0, process_a)),
            threading.Thread(target=_worker, args=(1, process_b)),
        ]
        for thread in threads:
            thread.start()
        barrier.wait(timeout=10)
        for thread in threads:
            thread.join(timeout=90)

        for index, thread in enumerate(threads):
            assert not thread.is_alive(), (
                f"并发写线程 {index} 未结束：可能发生死锁"
            )
        assert outcomes[0] is None, f"进程A 死锁或异常: {outcomes[0]!r}"
        assert outcomes[1] is None, f"进程B 死锁或异常: {outcomes[1]!r}"
        _assert_citations_invalid_values(factory, run_id)
    finally:
        engine.dispose()


def test_stale_takeover_fenced_old_worker_writes_nothing():
    """stale 接管后旧 token 的写事务被 fence，新 token 正常写入，全程无死锁。

    旧 worker（tok-old）与接管后的新 worker（tok-new，run 当前 token）并发进入
    写阶段：两者在 advisory lock 上排队；旧 worker 在锁内校验 token 失败 →
    AnalysisExecutionFenced，未写任何行；新 worker 写入自己的分类结果。
    """
    url = _pg_engine_url()
    if not url:
        pytest.skip("未配置 MIGRATION_TEST_DATABASE_URL，跳过 PostgreSQL stale 接管回归")
    factory, engine = _pg_factory(url)
    try:
        seeded = _pg_seed_analysis_run(factory, token="tok-new")
        run_id = seeded["run_id"]
        d1, d2 = seeded["domains"]
        old_classifications = {d1: "content_social", d2: "other"}
        new_classifications = {d1: "news_media", d2: "content_social"}

        barrier = threading.Barrier(3)
        outcomes: list[Exception | None] = [None, None]

        def _old_worker() -> None:
            with factory() as db:
                try:
                    barrier.wait(timeout=10)
                    persist_analysis_write(
                        db,
                        run_id,
                        "tok-old",
                        lambda db: _full_write(db, run_id, old_classifications),
                    )
                except Exception as exc:  # noqa: BLE001
                    db.rollback()
                    outcomes[0] = exc

        def _new_worker() -> None:
            with factory() as db:
                try:
                    barrier.wait(timeout=10)
                    persist_analysis_write(
                        db,
                        run_id,
                        "tok-new",
                        lambda db: _full_write(db, run_id, new_classifications),
                    )
                except Exception as exc:  # noqa: BLE001
                    db.rollback()
                    outcomes[1] = exc

        threads = [
            threading.Thread(target=_old_worker),
            threading.Thread(target=_new_worker),
        ]
        for thread in threads:
            thread.start()
        barrier.wait(timeout=10)
        for thread in threads:
            thread.join(timeout=90)

        for index, thread in enumerate(threads):
            assert not thread.is_alive(), f"线程 {index} 未结束：可能发生死锁"
        assert isinstance(outcomes[0], AnalysisExecutionFenced), (
            f"旧 worker 应被 fence，实际: {outcomes[0]!r}"
        )
        assert outcomes[1] is None, f"新 worker 异常: {outcomes[1]!r}"

        # 只有新 worker 的分类结果落库
        with factory() as db:
            rows = db.execute(
                select(ObservationCitation).where(
                    ObservationCitation.observation_id == _OBSERVATION_ID
                )
            ).scalars().all()
            by_domain = {
                row.domain
                for row in rows
                if row.source_type == "content_social"
            }
            assert by_domain == {"d2.example.com"}
            other_rows = db.execute(
                select(ObservationCitation).where(
                    ObservationCitation.observation_id == _OBSERVATION_ID,
                    ObservationCitation.source_type == "other",
                )
            ).scalars().all()
            assert other_rows == []
            cache = db.execute(
                select(DomainSourceType).where(
                    DomainSourceType.domain == d1
                )
            ).scalars().all()
            assert len(cache) == 1
            assert cache[0].source_type == "news_media"
    finally:
        engine.dispose()


def test_claim_blocks_while_old_write_transaction_in_flight():
    """P0 TOCTOU 回归：旧执行写事务在途时，新执行认领必须被行锁阻塞。

    修复前 token 校验是普通 SELECT：A 校验 token=A 通过后，B 可在 A 提交前
    完成认领（token=B），A 随后仍提交写入 → 旧执行覆盖新执行。修复后 token
    校验以 SELECT ... FOR UPDATE 锁定 MonitorRun 行并持有至 commit，与
    begin_run_analysis 的认领行锁互斥：B 的认领必须等 A 的写事务提交后才
    能完成，校验与写入原子化。
    """
    url = _pg_engine_url()
    if not url:
        pytest.skip("未配置 MIGRATION_TEST_DATABASE_URL，跳过 PostgreSQL TOCTOU 回归")
    factory, engine = _pg_factory(url)
    try:
        seeded = _pg_seed_analysis_run(factory, token="tok-A")
        run_id = seeded["run_id"]
        d1, d2 = seeded["domains"]
        classifications = {d1: "news_media", d2: "content_social"}

        write_entered = threading.Event()
        outcomes: dict[str, object] = {}

        def _old_write() -> None:
            def _write(db) -> None:
                _full_write(db, run_id, classifications)
                write_entered.set()  # 写事务在途（advisory + 行锁已持有）
                time.sleep(0.8)  # 保持事务打开，制造认领阻塞窗口

            with factory() as db:
                try:
                    persist_analysis_write(db, run_id, "tok-A", _write)
                except Exception as exc:  # noqa: BLE001
                    db.rollback()
                    outcomes["old_error"] = exc

        def _new_claim() -> None:
            assert write_entered.wait(timeout=10), "旧写事务未进入临界区"
            started = time.monotonic()
            with factory() as db:
                try:
                    outcomes["claimed_run"] = begin_run_analysis(db, run_id)
                except Exception as exc:  # noqa: BLE001
                    db.rollback()
                    outcomes["claim_error"] = exc
            outcomes["claim_elapsed"] = time.monotonic() - started

        threads = [
            threading.Thread(target=_old_write),
            threading.Thread(target=_new_claim),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=90)

        for index, thread in enumerate(threads):
            assert not thread.is_alive(), f"线程 {index} 未结束：可能发生死锁"
        assert "old_error" not in outcomes, f"旧写事务异常: {outcomes['old_error']!r}"
        assert "claim_error" not in outcomes, f"认领异常: {outcomes['claim_error']!r}"
        # B 的认领被 A 的行锁阻塞：必须等 A 提交后才完成（远长于写事务内的 0.8s 之前）
        assert float(outcomes["claim_elapsed"]) >= 0.5, (
            f"认领未被旧写事务阻塞（elapsed={outcomes['claim_elapsed']}s）→ TOCTOU 仍存在"
        )
        # B 认领成功且 token 已轮换（不再是 A）
        with factory() as db:
            run = db.execute(
                select(MonitorRun).where(MonitorRun.id == run_id)
            ).scalar_one()
            assert run.analysis_status == "running"
            runtime = (run.result_json or {}).get("analysis_runtime") or {}
            assert runtime.get("execution_token") != "tok-A"
        # A 的写入（作为当时 current 执行）已提交
        _assert_citations_invalid_values(factory, run_id)
    finally:
        engine.dispose()


def test_advisory_lock_works_with_run_id_above_int32():
    """BIGINT Run ID 回归：run_id 超过 int32 上限时 advisory lock 必须正常工作。

    修复前锁键以 ``:run_id::int`` 缩窄为 PostgreSQL int4，ID 超过
    2,147,483,647 时 pg_advisory_xact_lock 抛 integer out of range。修复后锁键
    由 64 位哈希映射（与项目 schedules/work_citation_projection 同约定），
    大 ID 无损。
    """
    url = _pg_engine_url()
    if not url:
        pytest.skip("未配置 MIGRATION_TEST_DATABASE_URL，跳过 PostgreSQL 大 ID 回归")
    factory, engine = _pg_factory(url)
    try:
        big_run_id = 2**40 + 424242
        seeded = _pg_seed_analysis_run(factory, token="tok-big", run_id=big_run_id)
        assert seeded["run_id"] == big_run_id
        d1, d2 = seeded["domains"]

        with factory() as db:
            persist_analysis_write(
                db,
                big_run_id,
                "tok-big",
                lambda db: _full_write(
                    db, big_run_id, {d1: "news_media", d2: "content_social"}
                ),
            )
        _assert_citations_invalid_values(factory, big_run_id)

        # 认领同样使用同一 run 行锁协议，大 ID 下必须可用
        with factory() as db:
            run = db.execute(
                select(MonitorRun).where(MonitorRun.id == big_run_id)
            ).scalar_one()
            run.analysis_status = "pending"
            db.commit()
        with factory() as db:
            begin_run_analysis(db, big_run_id)
        with factory() as db:
            run = db.execute(
                select(MonitorRun).where(MonitorRun.id == big_run_id)
            ).scalar_one()
            assert run.analysis_status == "running"
    finally:
        engine.dispose()


def test_maybe_enqueue_concurrent_stale_recovery_enqueues_once():
    """两个调度/事件触发器并发 stale 接管同一 Run 时只入队一次。

    FOR UPDATE + populate_existing 串行化读改写：第一个触发器重置 pending 并
    ``analyze_run.send``；第二个触发器在锁内看到 pending，不再重复入队。
    """
    url = _pg_engine_url()
    if not url:
        pytest.skip("未配置 MIGRATION_TEST_DATABASE_URL，跳过 PostgreSQL 并发入队回归")
    factory, engine = _pg_factory(url)
    try:
        os.environ["ANALYSIS_STALE_SECONDS"] = "1"
        os.environ["ANALYSIS_MAX_AUTO_RETRIES"] = "3"
        from app.core.config import get_settings

        get_settings.cache_clear()

        old_started = (
            datetime.now(_UTC) - timedelta(hours=2)
        ).isoformat()
        seeded = _pg_seed_analysis_run(
            factory,
            token="tok-stale",
            stale_started_at=old_started,
        )
        run_id = seeded["run_id"]

        sent: list[int] = []
        sent_lock = threading.Lock()
        import app.worker.actors.analysis as analysis_actor

        def _send(run_id: int):
            with sent_lock:
                sent.append(run_id)

        original_send = analysis_actor.analyze_run.send
        analysis_actor.analyze_run.send = _send
        try:
            barrier = threading.Barrier(3)
            results: list[bool] = [None, None]

            def _trigger(index: int) -> None:
                with factory() as db:
                    try:
                        barrier.wait(timeout=10)
                        results[index] = analysis_actor.maybe_enqueue_run_analysis(
                            run_id, db=db
                        )
                    finally:
                        db.close()

            threads = [
                threading.Thread(target=_trigger, args=(0,)),
                threading.Thread(target=_trigger, args=(1,)),
            ]
            for thread in threads:
                thread.start()
            barrier.wait(timeout=10)
            for thread in threads:
                thread.join(timeout=60)
        finally:
            analysis_actor.analyze_run.send = original_send
            os.environ.pop("ANALYSIS_STALE_SECONDS", None)
            os.environ.pop("ANALYSIS_MAX_AUTO_RETRIES", None)
            get_settings.cache_clear()

        for index, thread in enumerate(threads):
            assert not thread.is_alive(), f"入队线程 {index} 未结束"
        assert sorted(results) == [False, True], f"恰好一个触发器入队: {results}"
        assert len(sent) == 1
        assert sent == [run_id]

        with factory() as db:
            run = db.execute(
                select(MonitorRun).where(MonitorRun.id == run_id)
            ).scalar_one()
            assert run.analysis_status == "pending"
            runtime = (run.result_json or {}).get("analysis_runtime") or {}
            assert runtime.get("auto_retry_count") == 1
    finally:
        engine.dispose()
