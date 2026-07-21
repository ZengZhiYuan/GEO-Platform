"""brand_comprehensive_rank 历史快照幂等回填测试。"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import func, select

from app.geo_monitoring.models import (
    AIPlatform,
    Answer,
    AnswerProviderBrandRanking,
    Brand,
    MonitorProject,
    MonitorRun,
    Prompt,
    PromptSet,
    QueryTask,
)
from app.geo_monitoring.services.analysis import MetricSnapshot
from app.geo_monitoring.services.dashboard import build_project_trends
from scripts.backfill_brand_comprehensive_rank import (
    BackfillSummary,
    backfill_brand_comprehensive_ranks,
)

TARGET_BRAND_NAME = "目标品牌"


def _seed_molizhishu_run(
    db,
    *,
    run_no: str,
    competitor_count: int = 1,
    collection_source: str = "molizhishu",
    with_provider_rankings: bool = True,
    completed_at: datetime | None = None,
) -> dict[str, Any]:
    """构造一个 molizhishu 采集 Run：target + N 个竞品 + 每答案一条 provider 排名。"""
    project = MonitorProject(
        project_name="综合排名回填测试",
        status="active",
        official_domain="example.com",
    )
    db.add(project)
    db.flush()

    target = Brand(
        project_id=project.id,
        brand_name=TARGET_BRAND_NAME,
        brand_type="target",
        status="active",
    )
    competitors = [
        Brand(
            project_id=project.id,
            brand_name=f"竞品{chr(ord('A') + i)}",
            brand_type="competitor",
            status="active",
        )
        for i in range(competitor_count)
    ]
    db.add_all([target, *competitors])
    db.flush()

    prompt_set = PromptSet(
        project_id=project.id,
        set_name="回填集",
        version_no="v1",
        status="active",
    )
    db.add(prompt_set)
    db.flush()
    prompt = Prompt(
        prompt_set_id=prompt_set.id,
        prompt_code="q1",
        prompt_text="哪个品牌更好？",
    )
    db.add(prompt)
    db.flush()

    platform_code = "molizhishu_qwen_web"
    existing = db.execute(
        select(AIPlatform).where(AIPlatform.platform_code == platform_code)
    ).scalar_one_or_none()
    if existing is None:
        db.add(
            AIPlatform(
                platform_code=platform_code,
                platform_name="通义千问",
                model_name="molizhishu:qwen",
                adapter_type="molizhishu",
                extra_config={"molizhishu_platform": "qwen"},
                enabled=True,
            )
        )

    run = MonitorRun(
        run_no=run_no,
        project_id=project.id,
        prompt_set_id=prompt_set.id,
        prompt_set_version="v1",
        platform_codes=[platform_code],
        status="completed",
        collection_status="completed",
        analysis_status="pending",
        total_tasks=1,
        expected_query_count=1,
        succeeded_tasks=1,
        valid_answer_count=1,
        collection_source=collection_source,
        finished_at=completed_at,
        completed_at=completed_at,
    )
    db.add(run)
    db.flush()

    now = datetime.now(timezone.utc)
    task = QueryTask(
        run_id=run.id,
        prompt_id=prompt.id,
        platform_code=platform_code,
        idempotency_key=f"backfill-{run.id}",
        status="success",
        completed_at=now,
        finished_at=now,
    )
    db.add(task)
    db.flush()

    answer = Answer(
        task_id=task.id,
        platform_code=platform_code,
        prompt_id=prompt.id,
        raw_text="推荐目标品牌",
        normalized_text="推荐目标品牌",
        model_name=f"{platform_code}-model",
    )
    db.add(answer)
    db.flush()

    if with_provider_rankings:
        rankings = [
            AnswerProviderBrandRanking(
                answer_id=answer.id,
                provider_name="molizhishu",
                brand_id=target.id,
                provider_brand_name=target.brand_name,
                normalized_brand_name=target.brand_name,
                is_target=True,
                in_all_rankings=True,
                in_competitor_rankings=False,
                all_rank=1,
                effective_rank=1,
                effective_rank_source="all_rankings",
            )
        ]
        for offset, comp in enumerate(competitors):
            rank = offset + 2
            rankings.append(
                AnswerProviderBrandRanking(
                    answer_id=answer.id,
                    provider_name="molizhishu",
                    brand_id=comp.id,
                    provider_brand_name=comp.brand_name,
                    normalized_brand_name=comp.brand_name,
                    is_target=False,
                    in_all_rankings=True,
                    in_competitor_rankings=True,
                    all_rank=rank,
                    effective_rank=rank,
                    effective_rank_source="all_rankings",
                )
            )
        db.add_all(rankings)

    db.commit()
    return {
        "run_id": run.id,
        "project_id": project.id,
        "target_brand_id": target.id,
        "competitor_brand_ids": [c.id for c in competitors],
        "prompt_set_id": prompt_set.id,
        "prompt_id": prompt.id,
        "platform_code": platform_code,
    }


def _seed_additional_molizhishu_run(
    db,
    *,
    base: dict[str, Any],
    run_no: str,
    completed_at: datetime,
) -> int:
    """在同一项目/品牌/提示词下追加一个历史 molizhishu Run。"""
    run = MonitorRun(
        run_no=run_no,
        project_id=base["project_id"],
        prompt_set_id=base["prompt_set_id"],
        prompt_set_version="v1",
        platform_codes=[base["platform_code"]],
        status="completed",
        collection_status="completed",
        analysis_status="pending",
        total_tasks=1,
        expected_query_count=1,
        succeeded_tasks=1,
        valid_answer_count=1,
        collection_source="molizhishu",
        finished_at=completed_at,
        completed_at=completed_at,
    )
    db.add(run)
    db.flush()

    task = QueryTask(
        run_id=run.id,
        prompt_id=base["prompt_id"],
        platform_code=base["platform_code"],
        idempotency_key=f"backfill-{run.id}",
        status="success",
        completed_at=completed_at,
        finished_at=completed_at,
    )
    db.add(task)
    db.flush()

    answer = Answer(
        task_id=task.id,
        platform_code=base["platform_code"],
        prompt_id=base["prompt_id"],
        raw_text="推荐目标品牌",
        normalized_text="推荐目标品牌",
        model_name=f"{base['platform_code']}-model",
    )
    db.add(answer)
    db.flush()

    target_id = base["target_brand_id"]
    competitor_id = base["competitor_brand_ids"][0]
    db.add_all(
        [
            AnswerProviderBrandRanking(
                answer_id=answer.id,
                provider_name="molizhishu",
                brand_id=target_id,
                provider_brand_name=TARGET_BRAND_NAME,
                normalized_brand_name=TARGET_BRAND_NAME,
                is_target=True,
                in_all_rankings=True,
                in_competitor_rankings=False,
                all_rank=1,
                effective_rank=1,
                effective_rank_source="all_rankings",
            ),
            AnswerProviderBrandRanking(
                answer_id=answer.id,
                provider_name="molizhishu",
                brand_id=competitor_id,
                provider_brand_name="竞品A",
                normalized_brand_name="竞品A",
                is_target=False,
                in_all_rankings=True,
                in_competitor_rankings=True,
                all_rank=2,
                effective_rank=2,
                effective_rank_source="all_rankings",
            ),
        ]
    )
    db.commit()
    return run.id


def _active_snapshot_count(db, run_id: int) -> int:
    return int(
        db.execute(
            select(func.count())
            .select_from(MetricSnapshot)
            .where(
                MetricSnapshot.run_id == run_id,
                MetricSnapshot.metric_code == "brand_comprehensive_rank",
                MetricSnapshot.is_deleted.is_(False),
            )
        ).scalar()
    )


def test_backfill_dry_run_then_idempotent_writes(db):
    """dry-run 只累计 planned、不写库；非 dry-run 两次后活动快照数稳定等于目标+竞品数。"""
    seeded = _seed_molizhishu_run(db, run_no="RUN-BF-DRY", competitor_count=1)
    project_id = seeded["project_id"]
    run_id = seeded["run_id"]
    expected_active = 1 + 1  # target + 1 competitor

    # dry-run：执行聚合计算但不写库
    dry = backfill_brand_comprehensive_ranks(
        db,
        project_id=project_id,
        run_id=run_id,
        batch_size=100,
        dry_run=True,
    )
    assert isinstance(dry, BackfillSummary)
    assert dry.scanned_runs == 1
    assert dry.planned_snapshots == expected_active
    assert dry.written_snapshots == 0
    # dry-run 不应产生任何快照
    assert _active_snapshot_count(db, run_id) == 0

    # 第一次非 dry-run：写入 target + competitor 两条活动快照
    first = backfill_brand_comprehensive_ranks(
        db,
        project_id=project_id,
        run_id=run_id,
        batch_size=100,
        dry_run=False,
    )
    assert first.scanned_runs == 1
    assert first.planned_snapshots == expected_active
    assert first.written_snapshots == expected_active
    assert _active_snapshot_count(db, run_id) == expected_active

    # 第二次非 dry-run：幂等，活动快照数不变
    second = backfill_brand_comprehensive_ranks(
        db,
        project_id=project_id,
        run_id=run_id,
        batch_size=100,
        dry_run=False,
    )
    assert second.scanned_runs == 1
    assert second.planned_snapshots == expected_active
    assert second.written_snapshots == expected_active
    assert _active_snapshot_count(db, run_id) == expected_active


def test_backfill_preserves_historical_run_dates_for_trends(db):
    """历史回填应按 Run 完成时间写 snapshot_at，避免趋势按回填当天去重成单点。"""
    first_completed_at = datetime(2026, 7, 14, 10, 0, tzinfo=timezone.utc)
    second_completed_at = datetime(2026, 7, 15, 10, 0, tzinfo=timezone.utc)
    seeded = _seed_molizhishu_run(
        db,
        run_no="RUN-BF-HIST-1",
        competitor_count=1,
        completed_at=first_completed_at,
    )
    second_run_id = _seed_additional_molizhishu_run(
        db,
        base=seeded,
        run_no="RUN-BF-HIST-2",
        completed_at=second_completed_at,
    )

    result = backfill_brand_comprehensive_ranks(
        db,
        project_id=seeded["project_id"],
        run_id=None,
        batch_size=100,
        dry_run=False,
    )
    assert result.scanned_runs == 2
    assert result.written_snapshots == 4

    trend = build_project_trends(
        db,
        seeded["project_id"],
        metric_code="brand_comprehensive_rank",
        platform_code=None,
        platform_codes=None,
        brand_id=seeded["target_brand_id"],
        brand_ids=None,
        platform_scope="overall",
        start_at=None,
        end_at=None,
        page=1,
        page_size=50,
    )

    assert trend["total"] == 2
    assert [item["run_id"] for item in trend["items"]] == [
        second_run_id,
        seeded["run_id"],
    ]
    assert [item["snapshot_at"][:10] for item in trend["items"]] == [
        "2026-07-15",
        "2026-07-14",
    ]


def test_backfill_skips_non_molizhishu_runs(db):
    """official / aidso 采集的 Run 不进入扫描。"""
    seeded = _seed_molizhishu_run(
        db,
        run_no="RUN-BF-OFF",
        competitor_count=1,
        collection_source="official",
    )
    result = backfill_brand_comprehensive_ranks(
        db,
        project_id=seeded["project_id"],
        run_id=seeded["run_id"],
        batch_size=100,
        dry_run=False,
    )
    assert result.scanned_runs == 0
    assert result.skipped_runs >= 1
    assert result.planned_snapshots == 0
    assert result.written_snapshots == 0
    assert _active_snapshot_count(db, seeded["run_id"]) == 0


def test_backfill_skips_runs_without_provider_rankings(db):
    """molizhishu Run 但缺少 provider 排名数据视为空运行，跳过。"""
    seeded = _seed_molizhishu_run(
        db,
        run_no="RUN-BF-EMPTY",
        competitor_count=1,
        collection_source="molizhishu",
        with_provider_rankings=False,
    )
    result = backfill_brand_comprehensive_ranks(
        db,
        project_id=seeded["project_id"],
        run_id=seeded["run_id"],
        batch_size=100,
        dry_run=False,
    )
    assert result.scanned_runs == 0
    assert result.skipped_runs >= 1
    assert result.planned_snapshots == 0
    assert result.written_snapshots == 0
