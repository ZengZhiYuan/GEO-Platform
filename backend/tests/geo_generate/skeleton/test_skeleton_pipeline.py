"""骨架分析 Pipeline 保留入口：create_run / enqueue_batch 取值。"""

from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from app.geo_generate.models import SkeletonAnalysisRun
from app.geo_generate.services.skeleton.pipeline import (
    SkeletonBatchEnqueueResult,
    create_skeleton_run,
    enqueue_skeleton_batch,
)
from app.geo_monitoring.models import MonitorProject
from tests.geo_generate.skeleton.conftest import NOW

TENANT_ID = 9


def _settings() -> SimpleNamespace:
    return SimpleNamespace(
        GEO_GENERATE_SKELETON_SELECT_K=30,
        GEO_GENERATE_SKELETON_SOURCE_DOMAIN_WHITELIST="alpha.example,beta.example,gamma.example",
        GEO_GENERATE_SKELETON_SCHEDULE_INTERVAL_DAYS=30,
        GEO_GENERATE_SKELETON_CLASSIFY_BATCH_SIZE=20,
        GEO_GENERATE_SKELETON_FETCH_TIMEOUT_SECONDS=20,
        GEO_GENERATE_SKELETON_PLAYWRIGHT_TIMEOUT_SECONDS=30,
        GEO_GENERATE_SKELETON_PLAYWRIGHT_CONCURRENCY=2,
        GEO_GENERATE_SKELETON_CHROMIUM_EXECUTABLE_PATH="",
        GEO_GENERATE_SKELETON_FETCH_MAX_BYTES=2_000_000,
        GEO_GENERATE_SKELETON_FETCH_MAX_CHARS=8000,
        GEO_GENERATE_LLM_MODEL="classify-model",
    )


def _project(db, *, name: str = "骨架 pipeline", tenant_id: int | None = TENANT_ID):
    row = MonitorProject(
        project_name=name,
        status="active",
        tenant_id=tenant_id,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def test_create_skeleton_run_allows_null_tenant_id(db):
    """项目未配置 tenant_id 时可创建 run，快照为 None。"""
    row = _project(db, tenant_id=None)

    run = create_skeleton_run(
        db,
        project_id=row.id,
        now=NOW,
        settings=_settings(),
    )
    db.commit()
    db.refresh(run)

    assert run.project_id == row.id
    assert run.tenant_id is None
    assert run.status == "pending"


def test_create_skeleton_run_freeze_select_k(db):
    run = create_skeleton_run(
        db,
        project_id=_project(db).id,
        now=NOW,
        settings=_settings(),
    )
    assert run.params["select_k"] == 30


def test_create_skeleton_run_freezes_next_monday_for_scheduled_sunday(db):
    """周日自动触发的 run 冻结次日周一，作为本次周配置 weekStart。"""
    shanghai = ZoneInfo("Asia/Shanghai")
    run = create_skeleton_run(
        db,
        project_id=_project(db).id,
        now=datetime(2026, 10, 18, 22, 0, tzinfo=shanghai),
        settings=_settings(),
        trigger_type="scheduled",
    )

    assert run.params["trigger_type"] == "scheduled"
    assert run.params["week_start"] == "2026-10-19"


def test_create_skeleton_run_uses_current_week_monday_for_other_triggers(db):
    """手动触发或非周日自动触发均取触发当周的周一。"""
    shanghai = ZoneInfo("Asia/Shanghai")
    project_id = _project(db).id

    manual_sunday = create_skeleton_run(
        db,
        project_id=project_id,
        now=datetime(2026, 10, 18, 22, 0, tzinfo=shanghai),
        settings=_settings(),
        trigger_type="manual",
    )
    scheduled_wednesday = create_skeleton_run(
        db,
        project_id=project_id,
        now=datetime(2026, 10, 21, 9, 0, tzinfo=shanghai),
        settings=_settings(),
        trigger_type="scheduled",
    )
    manual_monday = create_skeleton_run(
        db,
        project_id=project_id,
        now=datetime(2026, 10, 19, 9, 0, tzinfo=shanghai),
        settings=_settings(),
        trigger_type="manual",
    )

    assert manual_sunday.params["week_start"] == "2026-10-12"
    assert scheduled_wednesday.params["week_start"] == "2026-10-19"
    assert manual_monday.params["week_start"] == "2026-10-19"


DEFAULT_WHITELIST = [
    "tw.trip.com",
    "m.toutiao.com",
    "m.dianping.com",
    "iesdouyin.com",
    "m.ctrip.com",
    "zhuanlan.zhihu.com",
]


def test_create_skeleton_run_uses_current_defaults_for_incomplete_settings(db):
    run = create_skeleton_run(
        db,
        project_id=_project(db).id,
        now=NOW,
        settings=SimpleNamespace(),
    )

    # top_n 列保留，语义为「本次候选信源数」= 白名单长度
    assert run.top_n == 6
    assert run.params["source_domain_whitelist"] == DEFAULT_WHITELIST
    assert "top_n" not in run.params
    assert run.params["select_k"] == 30
    assert "agent_concurrency" not in run.params
    assert "agent_max_steps" not in run.params
    assert "agent_model" not in run.params


def test_create_skeleton_run_snapshots_select_k_immune_to_later_env_change(db):
    """params.select_k 是创建 run 时的快照：运行中改环境变量不影响已创建 run。"""
    project_id = _project(db).id
    run = create_skeleton_run(
        db,
        project_id=project_id,
        now=NOW,
        settings=SimpleNamespace(
            GEO_GENERATE_SKELETON_SELECT_K=17,
            GEO_GENERATE_LLM_MODEL="",
        ),
    )
    db.commit()
    db.refresh(run)
    assert run.params["select_k"] == 17

    # 模拟运行中环境变量变化：新 run 用新值，历史 run 参数保持冻结
    new_run = create_skeleton_run(
        db,
        project_id=project_id,
        now=NOW,
        settings=SimpleNamespace(
            GEO_GENERATE_SKELETON_SELECT_K=88,
            GEO_GENERATE_LLM_MODEL="",
        ),
    )
    db.commit()
    db.refresh(new_run)
    assert new_run.params["select_k"] == 88

    db.expire_all()
    assert db.get(SkeletonAnalysisRun, run.id).params["select_k"] == 17


def test_create_skeleton_run_snapshots_explicit_settings(db):
    run = create_skeleton_run(
        db,
        project_id=_project(db).id,
        now=NOW,
        settings=_settings(),
    )
    db.commit()

    assert run.top_n == 3
    assert run.params["classify_model"] == "classify-model"
    assert run.params["classify_batch_size"] == 20
    assert run.params["source_domain_whitelist"] == [
        "alpha.example",
        "beta.example",
        "gamma.example",
    ]


def test_create_skeleton_run_filters_business_excluded_domain(db):
    """业务排除域名不写入 run 快照，top_n 按过滤后的候选数统计。"""
    run = create_skeleton_run(
        db,
        project_id=_project(db).id,
        now=NOW,
        settings=SimpleNamespace(
            GEO_GENERATE_SKELETON_SOURCE_DOMAIN_WHITELIST=(
                "alpha.example,xiaohongshu.com,beta.example"
            ),
            GEO_GENERATE_LLM_MODEL="",
        ),
    )

    assert run.params["source_domain_whitelist"] == [
        "alpha.example",
        "beta.example",
    ]
    assert run.top_n == 2


def test_create_skeleton_run_freezes_whitelist_snapshot(db):
    """params.source_domain_whitelist 是创建时快照：运行中改环境变量不影响已创建 run。"""
    project_id = _project(db).id
    run = create_skeleton_run(
        db,
        project_id=project_id,
        now=NOW,
        settings=SimpleNamespace(
            GEO_GENERATE_SKELETON_SOURCE_DOMAIN_WHITELIST="one.example, two.example",
        ),
    )
    db.commit()
    assert run.params["source_domain_whitelist"] == ["one.example", "two.example"]

    # 模拟运行中环境变量变化：新 run 用新白名单，历史 run 参数保持冻结
    new_run = create_skeleton_run(
        db,
        project_id=project_id,
        now=NOW,
        settings=SimpleNamespace(
            GEO_GENERATE_SKELETON_SOURCE_DOMAIN_WHITELIST="three.example",
        ),
    )
    db.commit()
    assert new_run.params["source_domain_whitelist"] == ["three.example"]

    db.expire_all()
    assert (
        db.get(SkeletonAnalysisRun, run.id).params["source_domain_whitelist"]
        == ["one.example", "two.example"]
    )


def test_pipeline_still_exports_batch_enqueue():
    assert callable(enqueue_skeleton_batch)
    result = SkeletonBatchEnqueueResult()
    assert result.enqueued == 0
    assert result.skipped_in_progress == 0
    assert result.failed == 0


def test_new_run_freezes_run_analysis_parameters(db):
    """新版 run 冻结整体分析参数：版本、项目名、分类定义、上下文预算。"""
    from app.geo_generate.article_types import SKELETON_ARTICLE_TYPES

    project = _project(db, name="宋城千古情")
    run = create_skeleton_run(
        db,
        project_id=project.id,
        now=NOW,
        settings=_settings(),
    )
    db.commit()
    db.refresh(run)

    assert run.params["run_analysis_version"] == 1
    assert run.params["project_name"] == "宋城千古情"
    assert run.params["run_analysis_max_prompt_chars"] == 500000

    frozen_types = run.params["article_types"]
    assert [item["code"] for item in frozen_types] == [
        item.code for item in SKELETON_ARTICLE_TYPES
    ]
    first = frozen_types[0]
    source_first = SKELETON_ARTICLE_TYPES[0]
    assert first["name"] == source_first.name
    assert first["description"] == source_first.description
    assert [child["code"] for child in first["children"]] == [
        child.code for child in source_first.children
    ]
    for child in first["children"]:
        assert set(child) == {"code", "name", "description"}


def test_new_run_freezes_run_analysis_budget_from_settings(db):
    """上下文预算在创建时快照：后续配置变化不影响已创建 run。"""
    project_id = _project(db).id
    run = create_skeleton_run(
        db,
        project_id=project_id,
        now=NOW,
        settings=SimpleNamespace(
            GEO_GENERATE_SKELETON_RUN_ANALYSIS_MAX_PROMPT_CHARS=5000,
        ),
    )
    assert run.params["run_analysis_max_prompt_chars"] == 5000

    later = create_skeleton_run(
        db,
        project_id=project_id,
        now=NOW,
        settings=SimpleNamespace(
            GEO_GENERATE_SKELETON_RUN_ANALYSIS_MAX_PROMPT_CHARS=90000,
        ),
    )
    assert later.params["run_analysis_max_prompt_chars"] == 90000

    db.expire_all()
    assert (
        db.get(SkeletonAnalysisRun, run.id).params["run_analysis_max_prompt_chars"]
        == 5000
    )
