"""模力指数第三方品牌排名历史回填测试。"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select

from app.geo_monitoring.models import (
    AIPlatform,
    Answer,
    AnswerBrandResult,
    AnswerProviderBrandRanking,
    Brand,
    MonitorProject,
    MonitorRun,
    Prompt,
    PromptSet,
    QueryTask,
)
from app.geo_monitoring.services.provider_brand_backfill import (
    BackfillStats,
    backfill_provider_brand_rankings,
)

TARGET_BRAND_NAME = "目标品牌"


def _seed_molizhishu_answer(
    db,
    *,
    run_no: str,
    provider_result_json: dict | None,
    raw_response_json: dict | None = None,
    target_context_json: dict | None = None,
    collection_source: str = "molizhishu",
) -> dict[str, Any]:
    project = MonitorProject(project_name="回填", status="active")
    db.add(project)
    db.flush()
    target = Brand(
        project_id=project.id, brand_name=TARGET_BRAND_NAME, brand_type="target", status="active"
    )
    db.add(target)
    db.flush()
    prompt_set = PromptSet(project_id=project.id, set_name="集", version_no="v1", status="active")
    db.add(prompt_set)
    db.flush()
    prompt = Prompt(prompt_set_id=prompt_set.id, prompt_code="q1", prompt_text="q")
    db.add(prompt)
    db.flush()
    existing = db.execute(
        select(AIPlatform).where(AIPlatform.platform_code == "molizhishu_doubao_web")
    ).scalar_one_or_none()
    if existing is None:
        db.add(
            AIPlatform(
                platform_code="molizhishu_doubao_web",
                platform_name="豆包",
                model_name="molizhishu:doubao",
                adapter_type="molizhishu",
                extra_config={"molizhishu_platform": "doubao"},
                enabled=True,
            )
        )
    run = MonitorRun(
        run_no=run_no,
        project_id=project.id,
        prompt_set_id=prompt_set.id,
        prompt_set_version="v1",
        collection_source=collection_source,
        platform_codes=["molizhishu_doubao_web"],
        status="completed",
        collection_status="completed",
        total_tasks=1,
        expected_query_count=1,
        succeeded_tasks=1,
        valid_answer_count=1,
    )
    db.add(run)
    db.flush()
    now = datetime.now(timezone.utc)
    task = QueryTask(
        run_id=run.id,
        prompt_id=prompt.id,
        platform_code="molizhishu_doubao_web",
        idempotency_key=run_no,
        status="success",
        provider_result_json=provider_result_json,
        request_json={"contains_brand": False},  # Task 5：严格快照
    )
    db.add(task)
    db.flush()
    answer = Answer(
        task_id=task.id,
        platform_code="molizhishu_doubao_web",
        prompt_id=prompt.id,
        raw_text="回答",
        normalized_text="回答",
        raw_response_json=raw_response_json,
        collected_at=now,
    )
    db.add(answer)
    db.flush()
    if target_context_json is not None:
        db.add(
            AnswerBrandResult(
                answer_id=answer.id,
                brand_id=target.id,
                is_mentioned=False,
                mention_count=0,
                first_position=None,
                context_json=target_context_json,
            )
        )
    db.commit()
    return {"answer_id": answer.id, "target_brand_id": target.id, "project_id": project.id}


def _ranking_count(db, answer_id: int) -> int:
    return int(
        db.execute(
            select(AnswerProviderBrandRanking.id).where(
                AnswerProviderBrandRanking.answer_id == answer_id
            )
        )
        .scalars()
        .all()
        .__len__()
    )


def test_backfill_from_provider_result_json(session_factory):
    with session_factory() as db:
        seeded = _seed_molizhishu_answer(
            db,
            run_no="RUN-BF-1",
            provider_result_json={
                "status": "completed",
                "answerContent": "x",
                "mentionPosition": 1,
                "allRankings": [{"name": TARGET_BRAND_NAME, "rank": 1}],
            },
        )
        answer_id = seeded["answer_id"]

    with session_factory() as db:
        stats = backfill_provider_brand_rankings(db, batch_size=10, dry_run=False)
        db.commit()
    assert isinstance(stats, BackfillStats)
    assert stats.scanned == 1
    assert stats.written == 1
    assert stats.skipped == 0
    with session_factory() as db:
        assert _ranking_count(db, answer_id) >= 1
        target_row = db.execute(
            select(AnswerProviderBrandRanking).where(
                AnswerProviderBrandRanking.answer_id == answer_id,
                AnswerProviderBrandRanking.is_target.is_(True),
            )
        ).scalar_one()
        assert target_row.effective_rank == 1


def test_backfill_dry_run_writes_nothing(session_factory):
    with session_factory() as db:
        seeded = _seed_molizhishu_answer(
            db,
            run_no="RUN-BF-DRY",
            provider_result_json={
                "mentionPosition": 1,
                "allRankings": [{"name": TARGET_BRAND_NAME, "rank": 1}],
            },
        )
        answer_id = seeded["answer_id"]

    with session_factory() as db:
        stats = backfill_provider_brand_rankings(db, batch_size=10, dry_run=True)
        db.commit()
    assert stats.written == 1
    with session_factory() as db:
        assert _ranking_count(db, answer_id) == 0


def test_backfill_is_idempotent(session_factory):
    with session_factory() as db:
        seeded = _seed_molizhishu_answer(
            db,
            run_no="RUN-BF-IDEM",
            provider_result_json={
                "mentionPosition": 2,
                "allRankings": [{"name": TARGET_BRAND_NAME, "rank": 2}],
            },
        )
        answer_id = seeded["answer_id"]

    with session_factory() as db:
        first = backfill_provider_brand_rankings(db, batch_size=10, dry_run=False)
        db.commit()
    with session_factory() as db:
        second = backfill_provider_brand_rankings(db, batch_size=10, dry_run=False)
        db.commit()
    assert first.written == 1
    assert second.scanned == 1
    assert second.written == 0
    assert second.skipped == 1
    with session_factory() as db:
        # 重复运行不产生重复行
        assert _ranking_count(db, answer_id) == 1


def test_backfill_falls_back_to_raw_response_json(session_factory):
    with session_factory() as db:
        seeded = _seed_molizhishu_answer(
            db,
            run_no="RUN-BF-RAW",
            provider_result_json=None,
            raw_response_json={
                "result": {
                    "data": {
                        "mentionPosition": 1,
                        "allRankings": [{"name": TARGET_BRAND_NAME, "rank": 1}],
                    }
                }
            },
        )
        answer_id = seeded["answer_id"]

    with session_factory() as db:
        stats = backfill_provider_brand_rankings(db, batch_size=10, dry_run=False)
        db.commit()
    assert stats.written == 1
    with session_factory() as db:
        assert _ranking_count(db, answer_id) >= 1


def test_backfill_falls_back_to_context_json(session_factory):
    with session_factory() as db:
        seeded = _seed_molizhishu_answer(
            db,
            run_no="RUN-BF-CTX",
            provider_result_json=None,
            raw_response_json=None,
            target_context_json={
                "provider_mention_position": 1,
                "provider_competitor_rankings": [{"brand": "竞品", "rank": 2}],
                # context_json 历史最多 20 条，无法完整恢复 allRankings
                "provider_all_rankings": [{"name": TARGET_BRAND_NAME, "rank": 1}],
            },
        )
        answer_id = seeded["answer_id"]

    with session_factory() as db:
        stats = backfill_provider_brand_rankings(db, batch_size=10, dry_run=False)
        db.commit()
    assert stats.written == 1
    with session_factory() as db:
        target_row = db.execute(
            select(AnswerProviderBrandRanking).where(
                AnswerProviderBrandRanking.answer_id == answer_id,
                AnswerProviderBrandRanking.is_target.is_(True),
            )
        ).scalar_one()
        assert target_row.effective_rank == 1


def test_backfill_counts_no_recoverable_data(session_factory):
    with session_factory() as db:
        seeded = _seed_molizhishu_answer(
            db,
            run_no="RUN-BF-NODATA",
            provider_result_json=None,
            raw_response_json=None,
            target_context_json={},
        )
        answer_id = seeded["answer_id"]

    with session_factory() as db:
        stats = backfill_provider_brand_rankings(db, batch_size=10, dry_run=False)
        db.commit()
    assert stats.scanned == 1
    assert stats.written == 0
    assert stats.no_recoverable_data == 1
    with session_factory() as db:
        assert _ranking_count(db, answer_id) == 0


def test_backfill_skips_non_molizhishu_answers(session_factory):
    with session_factory() as db:
        seeded = _seed_molizhishu_answer(
            db,
            run_no="RUN-BF-OFF",
            provider_result_json={
                "mentionPosition": 1,
                "allRankings": [{"name": TARGET_BRAND_NAME, "rank": 1}],
            },
            collection_source="official",
        )
        answer_id = seeded["answer_id"]

    with session_factory() as db:
        stats = backfill_provider_brand_rankings(db, batch_size=10, dry_run=False)
        db.commit()
    assert stats.scanned == 0
    with session_factory() as db:
        assert _ranking_count(db, answer_id) == 0
