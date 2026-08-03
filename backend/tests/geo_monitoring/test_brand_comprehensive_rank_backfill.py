"""brand_comprehensive_rank 综合合排名聚合与历史快照幂等回填测试。"""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

import pytest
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
    platforms: tuple[str, ...] = ("molizhishu_qwen_web",),
    run_platform_codes: list[str] | None = None,
) -> dict[str, Any]:
    """构造一个 molizhishu 采集 Run：target + N 个竞品 + 每平台每答案一条 provider 排名。

    ``platforms`` 控制落地的平台集合（每平台一条 success task + 非空 answer + provider 排名）；
    ``run_platform_codes`` 覆盖 ``MonitorRun.platform_codes``（默认等于 platforms），传 ``[]`` 可模拟历史 Run
    缺失平台字段、需从 Anser 平台集合回退的场景。
    """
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

    resolved_run_platform_codes = (
        list(platforms) if run_platform_codes is None else list(run_platform_codes)
    )
    for platform_code in platforms:
        existing = db.execute(
            select(AIPlatform).where(AIPlatform.platform_code == platform_code)
        ).scalar_one_or_none()
        if existing is None:
            db.add(
                AIPlatform(
                    platform_code=platform_code,
                    platform_name=platform_code,
                    model_name=f"{platform_code}-model",
                    enabled=True,
                )
            )

    run = MonitorRun(
        run_no=run_no,
        project_id=project.id,
        prompt_set_id=prompt_set.id,
        prompt_set_version="v1",
        platform_codes=resolved_run_platform_codes,
        status="completed",
        collection_status="completed",
        analysis_status="pending",
        total_tasks=len(platforms),
        expected_query_count=len(platforms),
        succeeded_tasks=len(platforms),
        valid_answer_count=len(platforms),
        collection_source=collection_source,
        finished_at=completed_at,
        completed_at=completed_at,
    )
    db.add(run)
    db.flush()

    now = datetime.now(timezone.utc)
    for platform_code in platforms:
        task = QueryTask(
            run_id=run.id,
            prompt_id=prompt.id,
            platform_code=platform_code,
            idempotency_key=f"backfill-{run.id}-{platform_code}",
            status="success",
            completed_at=now,
            finished_at=now,
            request_json={"contains_brand": False},  # Task 5：严格快照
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
        "platform_codes": list(platforms),
        "platform_code": platforms[0],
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
        request_json={"contains_brand": False},  # Task 5：严格快照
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
    """dry-run 只累计 planned、不写库；非 dry-run 两次后活动快照数稳定等于整体+单平台写入数。"""
    seeded = _seed_molizhishu_run(db, run_no="RUN-BF-DRY", competitor_count=1)
    project_id = seeded["project_id"]
    run_id = seeded["run_id"]
    # 单平台 Run：整体(NULL) + 单平台两个范围 × (target + 1 competitor) = 4 条
    expected_active = (1 + 1) * 2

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


@pytest.mark.skip(
    reason="obsolete legacy MetricSnapshot trends path after Task 13 cutover; "
    "build_project_trends 现只接受公共 metric_code 并读取 eligible Observation，"
    "observation 版趋势契约见 test_dashboard_api.py"
)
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
    # 2 Run × 2 品牌 × (整体 + 单平台) = 8 条
    assert result.written_snapshots == 8

    # history scope 仅纳入 analysis_status 终态 Run；回填脚本本身不改分析状态。
    for run_id in (seeded["run_id"], second_run_id):
        run = db.get(MonitorRun, run_id)
        assert run is not None
        run.analysis_status = "completed"
    db.flush()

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


def test_aggregate_all_observed_brand_rankings_accepts_explicit_decay_factor(db):
    """aggregate 支持显式 decay_factor，且与默认 settings 衰减因子产不同 rank_score。

    竞品被种在 effective_rank=2（rank_value=decay^1，对衰减因子敏感），所以传 0.9 时
    rank_score 严格高于默认 0.65；多平台历史趋势据此固定 Run 当时的衰减因子。
    """
    from app.geo_monitoring.analysis.scopes import ProviderAnswerScope
    from app.geo_monitoring.services.provider_brand_analysis import (
        aggregate_all_observed_brand_rankings,
    )

    seeded = _seed_molizhishu_run(db, run_no="RUN-AGG-DECAY", competitor_count=1)
    project_id = seeded["project_id"]
    run_id = seeded["run_id"]
    competitor_id = seeded["competitor_brand_ids"][0]

    default_rows = aggregate_all_observed_brand_rankings(
        db,
        project_id=project_id,
        run_id=run_id,
        platform_codes=None,
        start_at=None,
        end_at=None,
        answer_scope=ProviderAnswerScope.ORGANIC_BRAND,
    )
    explicit_rows = aggregate_all_observed_brand_rankings(
        db,
        project_id=project_id,
        run_id=run_id,
        platform_codes=None,
        start_at=None,
        end_at=None,
        decay_factor=Decimal("0.9"),
        answer_scope=ProviderAnswerScope.ORGANIC_BRAND,
    )

    default_comp = next(r for r in default_rows if r.brand_id == competitor_id)
    explicit_comp = next(r for r in explicit_rows if r.brand_id == competitor_id)
    # 瞬品 rank=2 -> rank_value=decay^1，0.9 严格大于 0.65
    assert explicit_comp.rank_score is not None
    assert default_comp.rank_score is not None
    assert explicit_comp.rank_score > default_comp.rank_score


def _active_brand_scopes(db, run_id: int) -> dict[int, set[str | None]]:
    rows = db.execute(
        select(MetricSnapshot.platform_code, MetricSnapshot.brand_id).where(
            MetricSnapshot.run_id == run_id,
            MetricSnapshot.metric_code == "brand_comprehensive_rank",
            MetricSnapshot.is_deleted.is_(False),
        )
    ).all()
    by_brand: dict[int, set[str | None]] = {}
    for platform_code, brand_id in rows:
        by_brand.setdefault(brand_id, set()).add(platform_code)
    return by_brand


def _active_rank_value(
    db, *, run_id: int, brand_id: int, platform_code: str | None
) -> Decimal:
    return db.execute(
        select(MetricSnapshot.metric_value).where(
            MetricSnapshot.run_id == run_id,
            MetricSnapshot.metric_code == "brand_comprehensive_rank",
            MetricSnapshot.brand_id == brand_id,
            MetricSnapshot.platform_code == platform_code,
            MetricSnapshot.is_deleted.is_(False),
        )
    ).scalar_one()


def test_backfill_writes_overall_and_per_platform_without_combo(db):
    """回填同时写入整体和各单平台快照，不生成任何多平台组合快照。"""
    seeded = _seed_molizhishu_run(
        db,
        run_no="RUN-BF-MULTI",
        competitor_count=1,
        platforms=("qwen", "deepseek"),
    )
    result = backfill_brand_comprehensive_ranks(
        db,
        project_id=seeded["project_id"],
        run_id=seeded["run_id"],
        batch_size=100,
        dry_run=False,
    )
    # (整体 + qwen + deepseek) × (target + 1 competitor) = 6
    assert result.planned_snapshots == 6
    assert result.written_snapshots == 6

    scopes = _active_brand_scopes(db, seeded["run_id"])
    target_id = seeded["target_brand_id"]
    comp_id = seeded["competitor_brand_ids"][0]
    # platform_code 只能是 NULL/单平台编码，不存在任何组合键 -> 无组合快照
    assert scopes[target_id] == {None, "qwen", "deepseek"}
    assert scopes[comp_id] == {None, "qwen", "deepseek"}


def test_backfill_calculates_each_platform_independently(db):
    """单平台快照必须按该平台独立聚合，不能复用整体综合排名。"""
    seeded = _seed_molizhishu_run(
        db,
        run_no="RUN-BF-MULTI-VALUES",
        competitor_count=1,
        platforms=("qwen", "deepseek"),
    )
    run_id = seeded["run_id"]
    target_id = seeded["target_brand_id"]
    comp_id = seeded["competitor_brand_ids"][0]

    deepseek_rows = db.execute(
        select(AnswerProviderBrandRanking)
        .join(Answer, Answer.id == AnswerProviderBrandRanking.answer_id)
        .where(
            Answer.platform_code == "deepseek",
            AnswerProviderBrandRanking.brand_id.in_([target_id, comp_id]),
        )
    ).scalars()
    for row in deepseek_rows:
        if row.brand_id == target_id:
            row.all_rank = 3
            row.effective_rank = 3
        else:
            row.all_rank = 1
            row.effective_rank = 1
    db.commit()

    result = backfill_brand_comprehensive_ranks(
        db,
        project_id=seeded["project_id"],
        run_id=run_id,
        batch_size=100,
        dry_run=False,
    )

    assert result.planned_snapshots == 6
    assert result.written_snapshots == 6
    assert _active_rank_value(
        db, run_id=run_id, brand_id=target_id, platform_code="qwen"
    ) == Decimal("1")
    assert _active_rank_value(
        db, run_id=run_id, brand_id=comp_id, platform_code="qwen"
    ) == Decimal("2")
    assert _active_rank_value(
        db, run_id=run_id, brand_id=target_id, platform_code="deepseek"
    ) == Decimal("2")
    assert _active_rank_value(
        db, run_id=run_id, brand_id=comp_id, platform_code="deepseek"
    ) == Decimal("1")
    assert _active_rank_value(
        db, run_id=run_id, brand_id=target_id, platform_code=None
    ) == Decimal("2")
    assert _active_rank_value(
        db, run_id=run_id, brand_id=comp_id, platform_code=None
    ) == Decimal("1")


def test_backfill_falls_back_to_answer_platform_set(db):
    """历史 Run 缺失 platform_codes 时从 Anser 平台集合回退，补齐整体与单平台快照。"""
    seeded = _seed_molizhishu_run(
        db,
        run_no="RUN-BF-FALLBACK",
        competitor_count=1,
        platforms=("qwen", "deepseek"),
        run_platform_codes=[],  # 模拟历史 Run 缺失平台字段
    )
    result = backfill_brand_comprehensive_ranks(
        db,
        project_id=seeded["project_id"],
        run_id=seeded["run_id"],
        batch_size=100,
        dry_run=False,
    )
    # 从 Anser 回退得 qwen + deepseek：(整体 + 2 单平台) × 2 品牌 = 6
    assert result.planned_snapshots == 6
    assert result.written_snapshots == 6
    scopes = _active_brand_scopes(db, seeded["run_id"])
    target_id = seeded["target_brand_id"]
    assert scopes[target_id] == {None, "qwen", "deepseek"}
