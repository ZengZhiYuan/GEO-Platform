"""overall 标量 trends 实时重算服务层测试。"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from sqlalchemy import select

from app.geo_monitoring.models import (
    AIPlatform,
    Answer,
    AnswerBrandResult,
    Brand,
    MonitorProject,
    MonitorRun,
    Prompt,
    PromptSet,
    QueryTask,
)
from app.geo_monitoring.services.analysis import MetricSnapshot
from app.geo_monitoring.services.trend_realtime import build_overall_scalar_trend_page


def _seed_project_with_brands(db, *, platforms: tuple[str, ...] = ("p1", "p2")) -> dict:
    project = MonitorProject(
        project_name="sov-realtime",
        status="active",
        official_domain="example.com",
    )
    db.add(project)
    db.flush()

    target = Brand(
        project_id=project.id,
        brand_name="目标A",
        brand_type="target",
        status="active",
    )
    competitor = Brand(
        project_id=project.id,
        brand_name="竞品B",
        brand_type="competitor",
        status="active",
    )
    db.add_all([target, competitor])
    db.flush()

    prompt_set = PromptSet(
        project_id=project.id,
        set_name="sov-set",
        version_no="v-sov",
        status="active",
    )
    db.add(prompt_set)
    db.flush()
    prompts: list[Prompt] = []
    for i in range(3):
        prompt = Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code=f"sov-{i + 1}",
            prompt_text=f"哪个品牌更好？#{i + 1}",
        )
        db.add(prompt)
        prompts.append(prompt)
    db.flush()

    for code in platforms:
        db.add(
            AIPlatform(
                platform_code=code,
                platform_name=code,
                model_name=f"{code}-model",
                enabled=True,
            )
        )

    completed_at = datetime(2026, 7, 30, 12, 0, 0)
    run = MonitorRun(
        run_no="RUN-SOV-RT-1",
        project_id=project.id,
        prompt_set_id=prompt_set.id,
        prompt_set_version="v-sov",
        platform_codes=list(platforms),
        status="completed",
        collection_status="completed",
        analysis_status="completed",
        collection_source="official",
        total_tasks=0,
        expected_query_count=0,
        succeeded_tasks=0,
        valid_answer_count=0,
        completed_at=completed_at,
        finished_at=completed_at,
    )
    db.add(run)
    db.flush()
    return {
        "project_id": project.id,
        "run_id": run.id,
        "target_brand_id": target.id,
        "competitor_brand_id": competitor.id,
        "prompt_ids": [p.id for p in prompts],
        "prompt_set_version": "v-sov",
        "completed_at": completed_at,
        "collection_source": "official",
    }


def _add_organic_answer(
    db,
    *,
    run_id: int,
    prompt_id: int,
    platform_code: str,
    text: str,
    mentions: list[tuple[int, bool, int | None]],
    idempotency_suffix: str,
) -> Answer:
    task = QueryTask(
        run_id=run_id,
        prompt_id=prompt_id,
        platform_code=platform_code,
        idempotency_key=f"sov-{run_id}-{platform_code}-{idempotency_suffix}",
        status="success",
        request_json={"contains_brand": False},
        completed_at=datetime(2026, 7, 30, 12, 0, 0),
        finished_at=datetime(2026, 7, 30, 12, 0, 0),
    )
    db.add(task)
    db.flush()
    answer = Answer(
        task_id=task.id,
        platform_code=platform_code,
        prompt_id=prompt_id,
        raw_text=text,
        normalized_text=text,
        model_name=f"{platform_code}-model",
    )
    db.add(answer)
    db.flush()
    for brand_id, is_mentioned, first_position in mentions:
        db.add(
            AnswerBrandResult(
                answer_id=answer.id,
                brand_id=brand_id,
                is_mentioned=is_mentioned,
                mention_count=1 if is_mentioned else 0,
                first_position=first_position,
            )
        )
    db.flush()
    return answer


def test_overall_sov_uses_merged_answer_pool_not_platform_average(session_factory):
    """两平台合并 SOV 用 Answer 并集重算；num/den 钉死合并口径。"""
    with session_factory() as db:
        seeded = _seed_project_with_brands(db, platforms=("p1", "p2"))
        target_id = seeded["target_brand_id"]
        competitor_id = seeded["competitor_brand_id"]
        run_id = seeded["run_id"]
        prompt_ids = seeded["prompt_ids"]

        # p1: 2 条仅提 A（不同 prompt，避开 run+prompt+platform 唯一约束）
        for i in range(2):
            _add_organic_answer(
                db,
                run_id=run_id,
                prompt_id=prompt_ids[i],
                platform_code="p1",
                text=f"p1 only A {i}",
                mentions=[
                    (target_id, True, 1),
                    (competitor_id, False, None),
                ],
                idempotency_suffix=f"p1-{i}",
            )
        # p2: 2 条仅提 B
        for i in range(2):
            _add_organic_answer(
                db,
                run_id=run_id,
                prompt_id=prompt_ids[i],
                platform_code="p2",
                text=f"p2 only B {i}",
                mentions=[
                    (target_id, False, None),
                    (competitor_id, True, 1),
                ],
                idempotency_suffix=f"p2-{i}",
            )
        db.commit()

        page = build_overall_scalar_trend_page(
            db,
            project_id=seeded["project_id"],
            metric_code="share_of_voice",
            brand_id=target_id,
            brand_ids=None,
            platform_codes=["p1", "p2"],
            run_ids=[run_id],
            run_dates={run_id: "2026-07-30"},
            run_completed_at={run_id: seeded["completed_at"]},
            prompt_set_version=seeded["prompt_set_version"],
            collection_source=seeded["collection_source"],
            page=1,
            page_size=50,
        )

    assert page["total"] == 1
    assert len(page["items"]) == 1
    item = page["items"][0]
    assert item["metric_code"] == "share_of_voice"
    assert item["platform_code"] is None
    assert item["platform_scope"] == "overall"
    assert item["brand_id"] == target_id
    assert item["run_id"] == run_id
    # 合并池 A=2, B=2 → SOV(A)=0.5；必须靠 num/den 钉死合并口径
    assert item["numerator"] == "2"
    assert item["denominator"] == "4"
    assert item["metric_value"] == "0.500000"
    assert "is_comparable" not in item
    assert item["data_date"] == "2026-07-30"


def test_overall_sov_empty_organic_keeps_null_point(session_factory):
    """scope 内 run 无 Answer 仍出点，metric_value=null。"""
    with session_factory() as db:
        seeded = _seed_project_with_brands(db, platforms=("p1",))
        run_id = seeded["run_id"]
        target_id = seeded["target_brand_id"]
        db.commit()

        page = build_overall_scalar_trend_page(
            db,
            project_id=seeded["project_id"],
            metric_code="share_of_voice",
            brand_id=target_id,
            brand_ids=None,
            platform_codes=["p1"],
            run_ids=[run_id],
            run_dates={run_id: "2026-07-30"},
            run_completed_at={run_id: seeded["completed_at"]},
            prompt_set_version=seeded["prompt_set_version"],
            collection_source=seeded["collection_source"],
            page=1,
            page_size=50,
        )

    assert page["total"] == 1
    item = page["items"][0]
    assert item["metric_value"] is None
    assert item["numerator"] == "0"
    assert item["denominator"] == "0"
    assert "is_comparable" not in item


def test_overall_average_mention_rank_uses_merged_weighted_pool(session_factory):
    """平均排名合并池加权：2×秩1 + 1×秩3 = 1.666667，非平台平均 2.0。"""
    with session_factory() as db:
        seeded = _seed_project_with_brands(db, platforms=("p1", "p2"))
        target_id = seeded["target_brand_id"]
        competitor_id = seeded["competitor_brand_id"]
        run_id = seeded["run_id"]
        prompt_ids = seeded["prompt_ids"]

        # p1: 两条秩 1（不同 prompt）
        for i in range(2):
            _add_organic_answer(
                db,
                run_id=run_id,
                prompt_id=prompt_ids[i],
                platform_code="p1",
                text=f"p1 rank1 {i} 目标A 竞品B",
                mentions=[
                    (target_id, True, 0),  # first_position 较小 → 本地相对排名更靠前
                    (competitor_id, True, 10),
                ],
                idempotency_suffix=f"rank-p1-{i}",
            )
        # p2: 一条秩 3 —— 需要至少 3 个品牌提及才能得到相对秩 3；
        # 对 official 本地相对排名：first_position 排序后的位次。
        # 这里 target first_position 最大 → 在 3 个提及品牌中排第 3。
        candidate = Brand(
            project_id=seeded["project_id"],
            brand_name="候选C",
            brand_type="candidate",
            status="active",
        )
        db.add(candidate)
        db.flush()
        _add_organic_answer(
            db,
            run_id=run_id,
            prompt_id=prompt_ids[2],
            platform_code="p2",
            text="p2 rank3 竞品B 候选C 目标A",
            mentions=[
                (competitor_id, True, 0),
                (candidate.id, True, 5),
                (target_id, True, 20),
            ],
            idempotency_suffix="rank-p2-0",
        )
        db.commit()

        page = build_overall_scalar_trend_page(
            db,
            project_id=seeded["project_id"],
            metric_code="average_mention_rank",
            brand_id=target_id,
            brand_ids=None,
            platform_codes=["p1", "p2"],
            run_ids=[run_id],
            run_dates={run_id: "2026-07-30"},
            run_completed_at={run_id: seeded["completed_at"]},
            prompt_set_version=seeded["prompt_set_version"],
            collection_source=seeded["collection_source"],
            page=1,
            page_size=50,
        )

    item = page["items"][0]
    assert item["metric_code"] == "average_mention_rank"
    assert item["numerator"] is None
    assert item["denominator"] is None
    # (1+1+3)/3 = 1.666667
    assert item["metric_value"] == "1.666667"
    assert item["metric_value"] != "2.000000"
    assert "is_comparable" not in item


def test_overall_scalar_does_not_read_metric_snapshot(session_factory):
    """无 MetricSnapshot 行时 overall SOV 仍可从 Answer 算出。"""
    with session_factory() as db:
        seeded = _seed_project_with_brands(db, platforms=("p1",))
        target_id = seeded["target_brand_id"]
        competitor_id = seeded["competitor_brand_id"]
        run_id = seeded["run_id"]
        _add_organic_answer(
            db,
            run_id=run_id,
            prompt_id=seeded["prompt_ids"][0],
            platform_code="p1",
            text="only A",
            mentions=[
                (target_id, True, 1),
                (competitor_id, False, None),
            ],
            idempotency_suffix="snap-free",
        )
        snap_count = db.execute(select(MetricSnapshot.id)).scalars().all()
        assert snap_count == []
        db.commit()

        page = build_overall_scalar_trend_page(
            db,
            project_id=seeded["project_id"],
            metric_code="share_of_voice",
            brand_id=target_id,
            brand_ids=None,
            platform_codes=["p1"],
            run_ids=[run_id],
            run_dates={run_id: "2026-07-30"},
            run_completed_at={run_id: seeded["completed_at"]},
            prompt_set_version=seeded["prompt_set_version"],
            collection_source=seeded["collection_source"],
            page=1,
            page_size=50,
        )

    assert page["items"][0]["metric_value"] == "1.000000"
    assert page["items"][0]["numerator"] == "1"
    assert page["items"][0]["denominator"] == "1"
