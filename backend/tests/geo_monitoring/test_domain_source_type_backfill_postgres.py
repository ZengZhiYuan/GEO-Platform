"""域名分类回写并发死锁回归（opt-in：仅 MIGRATION_TEST_DATABASE_URL）。

SQLite 无法证明行锁行为；本文件所有用例仅由 ``MIGRATION_TEST_DATABASE_URL``
门控，未配置时显式 SKIP，绝不连接其他数据库。

背景（生产事故）：每日调度 Run 分析阶段在 ``geo_observation_citation`` 上偶发
``psycopg2.errors.DeadlockDetected``（e3q8）。根因是同一 Run 被并发分析
（stale 自动重入队 / 补录 force 重算）时，两个分类进程 LLM 结果不同产生不同
分批；分批多条 UPDATE 的加锁顺序随分桶顺序（dict 插入顺序）变化，并发时两个
进程各自持有对方等待的引用行，循环等待触发死锁。

修复：``_backfill_current_run`` 合并为单条 UPDATE（CASE 表达式）按一致顺序
加锁，并发只能串行排队，不再死锁。本文件即该修复的 PostgreSQL 行锁契约。
"""

from __future__ import annotations

import threading
from datetime import datetime, timezone

import pytest
from sqlalchemy import select

from app.geo_monitoring.models import MonitorProject, MonitorRun, Prompt, PromptSet
from app.geo_monitoring.observation_models import (
    CURRENT_FACT_SCHEMA_VERSION,
    Observation,
    ObservationCitation,
)
from app.geo_monitoring.services.domain_source_types import _backfill_current_run
from tests.geo_monitoring.test_work_citation_projection_performance_contract import (
    _pg_engine_url,
    _pg_factory,
)

_UTC = timezone.utc
_DOMAINS = ("d1.example.com", "d2.example.com")
_ROWS_PER_DOMAIN = 50
_OBSERVATION_ID = 810000000001
_CITATION_ID_BASE = 820000000001


def _pg_seed_citation_run(factory) -> dict:
    """一个 Run + 2 个域名 × 50 条引用（显式 ID，免号段依赖）。"""
    with factory() as db:
        project = MonitorProject(
            project_name="PG 回写死锁", status="active", timezone="Asia/Shanghai"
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
        run = MonitorRun(
            run_no="RUN-PG-BACKFILL",
            project_id=project.id,
            prompt_set_id=prompt_set.id,
            prompt_set_version="v1",
            status="completed",
            collection_status="completed",
            analysis_status="completed",
            report_status="skipped",
            collection_source="official",
            platform_codes=["qwen_web"],
            fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
            fact_integrity_status="passed",
            completed_at=datetime(2026, 8, 10, 18, 30, 0),
            finished_at=datetime(2026, 8, 10, 18, 30, 0),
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
                collected_at=datetime(2026, 8, 10, 10, 0, 0),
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


def test_concurrent_backfill_no_deadlock():
    """同一 Run 并发回写不同分类结果时不得死锁。

    两个进程（LLM 结果不同 → 分桶不同）并发执行回写。修复前分批多条 UPDATE
    的加锁顺序随分桶顺序变化，进程 A 先锁 d1 行再等 d2 行、进程 B 先锁 d2 行
    再等 d1 行 → 循环等待触发 DeadlockDetected；修复后单条 UPDATE 按一致顺序
    加锁，并发只能串行排队。大行数（2 × 50）放大交错窗口，回归旧实现时该测试
    会以死锁失败。
    """
    url = _pg_engine_url()
    if not url:
        pytest.skip("未配置 MIGRATION_TEST_DATABASE_URL，跳过 PostgreSQL 并发死锁回归")
    factory, engine = _pg_factory(url)
    try:
        seeded = _pg_seed_citation_run(factory)
        run_id = seeded["run_id"]
        d1, d2 = seeded["domains"]

        # 两个进程的分类结果相反：修复前每个进程的 UPDATE 桶序（dict 插入顺序）
        # 相反，形成交叉等待（A 持 d1 等 d2；B 持 d2 等 d1）。
        process_a = {d1: "news_media", d2: "content_social"}
        process_b = {d2: "news_media", d1: "content_social"}

        barrier = threading.Barrier(3)
        outcomes: list[Exception | None] = [None, None]

        def _worker(index: int, classifications: dict[str, str]) -> None:
            with factory() as db:
                try:
                    barrier.wait(timeout=10)
                    _backfill_current_run(db, run_id, classifications)
                    db.commit()
                except Exception as exc:  # noqa: BLE001
                    db.rollback()
                    outcomes[index] = exc

        threads = [
            threading.Thread(target=_worker, args=(0, process_a)),
            threading.Thread(target=_worker, args=(1, process_b)),
        ]
        for thread in threads:
            thread.start()
        barrier.wait(timeout=10)  # 两个工作线程就绪后同时放行
        for thread in threads:
            thread.join(timeout=60)

        for index, thread in enumerate(threads):
            assert not thread.is_alive(), (
                f"并发回写线程 {index} 未结束：可能发生死锁"
            )
        assert outcomes[0] is None, f"进程A 死锁或异常: {outcomes[0]!r}"
        assert outcomes[1] is None, f"进程B 死锁或异常: {outcomes[1]!r}"

        # 每个引用行的 source_type 必须是某个进程分类结果中的合法值（最后提交者赢）
        with factory() as db:
            rows = (
                db.execute(
                    select(ObservationCitation).where(
                        ObservationCitation.observation_id == _OBSERVATION_ID
                    )
                )
                .scalars()
                .all()
            )
            assert len(rows) == _ROWS_PER_DOMAIN * len(_DOMAINS)
            assert {row.source_type for row in rows} <= {
                "news_media",
                "content_social",
            }
    finally:
        engine.dispose()
