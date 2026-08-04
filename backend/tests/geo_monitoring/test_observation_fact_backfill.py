"""四个项目历史 Observation 事实回填：映射纯函数与端到端。"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime
from pathlib import Path

import pytest

from sqlalchemy import delete, func, select

from app.core.id_generator_runtime import shutdown_id_generator
from app.geo_monitoring.models import (
    AIPlatform, Answer, AnswerCitation, Brand, BrandAlias, MonitorProject,
    MonitorRun, Prompt, PromptSet, QueryTask,
)
from app.geo_monitoring.observation_models import (
    Observation, ObservationAnalysisState, ObservationBrand, ObservationCitation,
    RunBrandScope,
)
from app.geo_monitoring.services.observation_fact_backfill import (
    BackfillOptions, backfill_projects, backfill_run, build_citation_from_old,
    build_observation_from_task, list_eligible_runs, map_task_to_observation_status,
    reconcile_run,
)
from tests.geo_monitoring.observation_factories import (
    ensure_fact_tables, init_segment_ids,
)


@pytest.mark.parametrize(
    ("task_status", "expected"),
    [
        ("success", ("success", True, None)),
        ("failed", ("failed", False, "collection_failed")),
        ("cancelled", ("cancelled", False, "task_cancelled")),
        ("pending", ("failed", False, "task_not_terminal:pending")),
        ("queued", ("failed", False, "task_not_terminal:queued")),
        ("running", ("failed", False, "task_not_terminal:running")),
    ],
)
def test_map_task_to_observation_status(task_status, expected):
    assert map_task_to_observation_status(task_status) == expected


def test_build_observation_from_task_maps_fields():
    task = QueryTask(
        run_id=7, prompt_id=11, platform_code="bf_p1", status="success",
        idempotency_key="k1", request_json={"contains_brand": True},
    )
    answer = Answer(
        task_id=99, platform_code="bf_p1", prompt_id=11, raw_text="推荐目标品牌",
        normalized_text="推荐目标品牌", raw_response_json={"data": 1},
        page_screenshot_url="http://shot/1", provider_sentiment="positive",
        prompt_tokens=10, completion_tokens=5, total_tokens=15,
        latency_ms=300,
    )
    obs = build_observation_from_task(
        task, answer, project_id=196, normalization_version=1, fact_id=123456789012
    )
    assert obs.id == 123456789012
    assert obs.project_id == 196 and obs.run_id == 7
    assert obs.prompt_id == 11 and obs.platform_code == "bf_p1"
    assert obs.status == "success" and obs.is_valid is True
    assert obs.contains_brand is True
    assert obs.raw_text == "推荐目标品牌"
    assert obs.raw_response_json == {"data": 1}
    assert obs.page_screenshot_url == "http://shot/1"
    assert obs.provider_sentiment == "positive"
    assert obs.prompt_tokens == 10 and obs.total_tokens == 15
    assert obs.latency_ms == 300
    assert obs.normalization_version == 1


def test_build_observation_from_task_failed_without_answer():
    task = QueryTask(
        run_id=7, prompt_id=11, platform_code="bf_p2", status="failed",
        idempotency_key="k2", request_json={"contains_brand": False},
    )
    obs = build_observation_from_task(
        task, None, project_id=196, normalization_version=1, fact_id=123456789013
    )
    assert obs.status == "failed" and obs.is_valid is False
    assert obs.invalid_reason == "collection_failed"
    assert obs.raw_text is None and obs.raw_response_json is None


def test_build_observation_from_task_missing_snapshot_raises():
    task = QueryTask(
        run_id=7, prompt_id=11, platform_code="bf_p1", status="success",
        idempotency_key="k3", request_json={},
    )
    with pytest.raises(ValueError, match="contains_brand"):
        build_observation_from_task(
            task, None, project_id=196, normalization_version=1, fact_id=123456789014
        )


def test_build_citation_from_old_maps_fields():
    old = AnswerCitation(
        answer_id=99, citation_no=2, title="来源二", url="https://b.example.com/x",
        domain="b.example.com", source_type="news_media", quoted_text="引文",
        site_name="站点B", icon_url="http://icon/b", is_citation=True,
    )
    row = build_citation_from_old(
        old, observation_id=123456789012, fact_id=123456789015
    )
    assert row.id == 123456789015
    assert row.observation_id == 123456789012
    assert row.citation_no == 2
    assert row.title == "来源二"
    assert row.url == "https://b.example.com/x"
    assert row.domain == "b.example.com"
    assert row.source_type == "news_media"
    assert row.quoted_text == "引文"
    assert row.site_name == "站点B"
    assert row.icon_url == "http://icon/b"
    assert row.is_citation is True


@pytest.fixture
def seg_ids(session_factory):
    init_segment_ids(session_factory)
    yield
    shutdown_id_generator()


@pytest.fixture
def old_run_graph(db):
    """旧模型已完成 Run：1 成功回答（含引用）+ 1 失败 task；品牌/别名齐全。"""
    ensure_fact_tables(db)
    project = MonitorProject(project_name="回填测试项目", status="active")
    db.add(project)
    db.flush()
    target = Brand(
        project_id=project.id, brand_name="目标品牌",
        brand_type="target", status="active",
    )
    competitor = Brand(
        project_id=project.id, brand_name="竞品品牌",
        brand_type="competitor", status="active",
    )
    db.add_all([target, competitor])
    db.flush()
    db.add(BrandAlias(
        brand_id=target.id, alias_name="目标别名", match_mode="contains", enabled=True,
    ))
    prompt_set = PromptSet(
        project_id=project.id, set_name="回填提示词集", version_no="v1",
        status="active", prompt_count=1,
    )
    db.add(prompt_set)
    db.flush()
    prompt = Prompt(
        prompt_set_id=prompt_set.id, prompt_code="p01",
        prompt_text="目标品牌怎么样？", content_hash="a" * 64,
        contains_brand=True, enabled=True, sort_order=0,
    )
    db.add(prompt)
    p1 = AIPlatform(
        platform_code="bf_p1", platform_name="回填平台一",
        adapter_type="openai_compatible", model_name="bf-model", enabled=True,
    )
    p2 = AIPlatform(
        platform_code="bf_p2", platform_name="回填平台二",
        adapter_type="openai_compatible", model_name="bf-model", enabled=True,
    )
    db.add_all([p1, p2])
    db.flush()
    run = MonitorRun(
        run_no=f"BF-{project.id}", project_id=project.id,
        prompt_set_id=prompt_set.id, prompt_set_version="v1",
        status="completed", collection_status="completed",
        analysis_status="completed", report_status="skipped",
        collection_source="official",
        platform_codes=["bf_p1", "bf_p2"],
        expected_query_count=2, success_query_count=1, failed_query_count=1,
        valid_answer_count=1,
        completed_at=datetime(2026, 7, 1, 10, 0),
        finished_at=datetime(2026, 7, 1, 11, 0),
    )
    db.add(run)
    db.flush()
    task_ok = QueryTask(
        run_id=run.id, prompt_id=prompt.id, platform_code="bf_p1",
        idempotency_key=f"ok-{run.id}", status="success",
        request_json={"contains_brand": True},
    )
    db.add(task_ok)
    db.flush()
    # 旧库不同表自增序列相互独立：answer.id 与 task.id 不重叠
    # （若二者撞号，回填预写入会按 task_id 误匹配引用——生产实测踩中，见
    # test_backfill_run_citations_scoped_to_own_answers）
    answer = Answer(
        id=task_ok.id + 1000,
        task_id=task_ok.id, platform_code="bf_p1", prompt_id=prompt.id,
        raw_text="推荐目标品牌，价格合理",
        normalized_text="推荐目标品牌，价格合理",
        raw_response_json=None, page_screenshot_url=None, provider_sentiment=None,
    )
    db.add(answer)
    db.flush()
    db.add(AnswerCitation(
        answer_id=answer.id, citation_no=1, title="来源一",
        url="https://example.com/a", domain="example.com",
        source_type="news_media", quoted_text="引文",
    ))
    task_fail = QueryTask(
        run_id=run.id, prompt_id=prompt.id, platform_code="bf_p2",
        idempotency_key=f"fail-{run.id}", status="failed",
        request_json={"contains_brand": False},
    )
    db.add(task_fail)
    db.commit()
    return {
        "project_id": project.id, "run_id": run.id,
        "target_brand_id": target.id, "competitor_brand_id": competitor.id,
    }


def test_backfill_run_writes_facts_and_passes_gate(db, seg_ids, old_run_graph):
    run_id = old_run_graph["run_id"]
    run = db.get(MonitorRun, run_id)
    rec = backfill_run(db, run)

    observations = list(
        db.execute(
            select(Observation).where(Observation.run_id == run_id)
        ).scalars().all()
    )
    assert len(observations) == 2
    success_obs = next(o for o in observations if o.status == "success")
    failed_obs = next(o for o in observations if o.status == "failed")
    assert success_obs.is_valid is True
    assert success_obs.raw_text == "推荐目标品牌，价格合理"
    assert success_obs.contains_brand is True
    assert failed_obs.is_valid is False
    assert failed_obs.invalid_reason == "collection_failed"
    assert failed_obs.contains_brand is False
    # 失败观测不产出品牌/引用事实（normalize 只处理 status == "success"）
    failed_brand_count = db.scalar(
        select(func.count()).select_from(ObservationBrand).where(
            ObservationBrand.observation_id == failed_obs.id
        )
    ) or 0
    failed_citation_count = db.scalar(
        select(func.count()).select_from(ObservationCitation).where(
            ObservationCitation.observation_id == failed_obs.id
        )
    ) or 0
    assert failed_brand_count == 0
    assert failed_citation_count == 0

    brand_rows = list(
        db.execute(
            select(ObservationBrand).where(
                ObservationBrand.observation_id == success_obs.id
            )
        ).scalars().all()
    )
    assert len(brand_rows) == 2  # target + competitor 各一 scope
    assert {r.run_brand_scope_id for r in brand_rows} == {
        r.id for r in db.execute(
            select(RunBrandScope).where(RunBrandScope.run_id == run_id)
        ).scalars().all()
    }

    citations = list(
        db.execute(
            select(ObservationCitation).where(
                ObservationCitation.observation_id == success_obs.id
            )
        ).scalars().all()
    )
    assert len(citations) == 1
    assert citations[0].citation_no == 1
    assert citations[0].normalized_domain == "example.com"
    assert citations[0].source_type == "news_media"

    states = list(
        db.execute(
            select(ObservationAnalysisState).where(
                ObservationAnalysisState.observation_id == success_obs.id
            )
        ).scalars().all()
    )
    assert {s.analyzer_code for s in states} == {"brand", "citation"}
    assert all(s.status == "success" for s in states)

    assert run.fact_schema_version == 1
    assert run.normalization_version == 1
    assert run.metric_version == 1
    assert run.brand_scope_version is not None
    assert run.fact_integrity_status == "passed"
    assert run.fact_integrity_report_json is not None

    assert rec.passed is True
    assert rec.observation_count == 2
    assert rec.task_count == 2
    assert rec.expected_query_count == 2
    assert rec.success_observation_count == 1
    assert rec.answer_count == 1
    assert rec.old_citation_count == 1
    assert rec.new_citation_count == 1
    assert rec.integrity_status == "passed"


def test_backfill_run_citations_scoped_to_own_answers(db, seg_ids, old_run_graph):
    """引用预写入必须按 answer_id 关联本 Run 自己的 answer。

    旧库不同表自增序列独立：其他 Run 的 answer.id 可能恰等于本 Run 的 task.id。
    若预写入按 task_id 过滤，会串入外部 Run 的引用（测试环境回填实测复现：
    run 38/41/47 的 new citation 分别为 210/423/286，远超旧表 85/92/82 行）。
    """
    run_id = old_run_graph["run_id"]
    project_id = old_run_graph["project_id"]
    task_ok = db.execute(
        select(QueryTask).where(
            QueryTask.run_id == run_id, QueryTask.status == "success"
        )
    ).scalar_one()
    prompt = db.execute(
        select(Prompt).where(Prompt.id == task_ok.prompt_id)
    ).scalar_one()
    prompt_set_id = db.scalar(
        select(PromptSet.id).where(PromptSet.id == prompt.prompt_set_id)
    )

    # 外部 Run：其 answer.id 恰等于本 Run 的 task.id（历史库不同表序列撞号）
    foreign_run = MonitorRun(
        run_no="BF-FOREIGN", project_id=project_id,
        prompt_set_id=prompt_set_id, prompt_set_version="v1",
        status="completed", collection_status="completed",
        analysis_status="completed", report_status="skipped",
        collection_source="official",
        platform_codes=["bf_p1"],
        expected_query_count=1, success_query_count=1, failed_query_count=0,
        valid_answer_count=1,
        completed_at=datetime(2026, 7, 2, 10, 0),
        finished_at=datetime(2026, 7, 2, 11, 0),
    )
    db.add(foreign_run)
    db.flush()
    foreign_task = QueryTask(
        run_id=foreign_run.id, prompt_id=prompt.id, platform_code="bf_p1",
        idempotency_key=f"foreign-{run_id}", status="success",
        request_json={"contains_brand": True},
    )
    db.add(foreign_task)
    db.flush()
    foreign_answer = Answer(
        id=task_ok.id,  # 与主 Run 的 task.id 撞号
        task_id=foreign_task.id, platform_code="bf_p1", prompt_id=prompt.id,
        raw_text="外部回答", normalized_text="外部回答",
    )
    db.add(foreign_answer)
    db.flush()
    db.add(AnswerCitation(
        answer_id=foreign_answer.id, citation_no=1,
        title="外部来源", url="https://foreign.example.com/f",
        domain="foreign.example.com", source_type="news_media",
    ))
    db.commit()

    run = db.get(MonitorRun, run_id)
    rec = backfill_run(db, run)

    success_obs = db.execute(
        select(Observation).where(
            Observation.run_id == run_id, Observation.status == "success"
        )
    ).scalar_one()
    citations = db.execute(
        select(ObservationCitation).where(
            ObservationCitation.observation_id == success_obs.id
        )
    ).scalars().all()
    # 只允许本 Run 自己的引用（主 Run 的 task 有 1 条 answer + 1 条引用）
    assert len(citations) == 1
    assert citations[0].url == "https://example.com/a"
    assert rec.new_citation_count == rec.old_citation_count == 1
    assert rec.passed is True


def test_verify_backfill_reports_healthy(db, seg_ids, old_run_graph):
    """回填校验脚本对健康回填结果零问题（数量/状态/引用/品牌/状态/stamp/孤儿/身份）。"""
    run_id = old_run_graph["run_id"]
    project_id = old_run_graph["project_id"]
    rec = backfill_run(db, db.get(MonitorRun, run_id))
    assert rec.passed is True

    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
    from verify_backfill_observation_facts import (
        check_orphans, check_project_identities, check_run,
    )

    result = check_run(db, run_id)
    assert result["issues"] == [], result["issues"]
    assert result["ok"] is True
    assert check_orphans(db, (project_id,)) == []
    assert check_project_identities(db, (project_id,)) == []


def test_verify_coverage_accepts_provider_only_scope_rows(
    db, seg_ids, old_run_graph,
):
    """molizhishu provider 路径会给观测附带 provider-only scope 品牌行——
    verify 的覆盖检查须按"配置 scope 全覆盖"（包含关系）判定，不得误报。
    修复前按行集合恰好相等判定，凡有 provider 行的观测全被判覆盖不全。"""
    run_id = old_run_graph["run_id"]
    run = db.get(MonitorRun, run_id)
    run.collection_source = "molizhishu"
    answer = db.execute(
        select(Answer).where(
            Answer.task_id.in_(
                select(QueryTask.id).where(QueryTask.run_id == run_id)
            )
        )
    ).scalars().first()
    answer.raw_response_json = {
        "result": {
            "data": {
                "mentionPosition": 1,
                "allRankings": [
                    {"name": "目标品牌", "rank": 1},
                    {"name": "未配置品牌X", "rank": 2},
                ],
                "competitorRankings": [],
            }
        }
    }
    db.flush()
    rec = backfill_run(db, run)
    assert rec.passed is True

    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
    from verify_backfill_observation_facts import check_run

    result = check_run(db, run_id)
    assert result["issues"] == [], result["issues"]
    assert result["ok"] is True
    # provider-only scope 确实已冻结（未配置品牌出现在 provider 排名载荷中）
    from app.geo_monitoring.repositories.brand_facts import (
        list_run_brand_scopes,
    )
    assert any(s.brand_role == "provider_only" for s in list_run_brand_scopes(db, run_id))


def test_list_eligible_runs_filters(db, seg_ids, old_run_graph):
    project_id = old_run_graph["project_id"]
    run_id = old_run_graph["run_id"]
    runs = list_eligible_runs(
        db, BackfillOptions(project_ids=(project_id,))
    )
    assert [r.id for r in runs] == [run_id]
    # 不相关的项目不入选
    assert list_eligible_runs(db, BackfillOptions(project_ids=(999,))) == []
    # 非终态分析 Run 不入选
    db.execute(
        select(MonitorRun).where(MonitorRun.id == run_id)
    ).scalar_one().analysis_status = "failed"
    db.commit()
    assert list_eligible_runs(db, BackfillOptions(project_ids=(project_id,))) == []


def test_list_eligible_runs_run_ids_authoritative(db, seg_ids, old_run_graph):
    """--run-ids 权威：显式清单优先于终态条件；仍与 project_ids 取交集。"""
    project_id = old_run_graph["project_id"]
    run_id = old_run_graph["run_id"]
    # 非终态分析 Run：无 run_ids 不入选
    db.execute(
        select(MonitorRun).where(MonitorRun.id == run_id)
    ).scalar_one().analysis_status = "failed"
    db.commit()
    assert list_eligible_runs(db, BackfillOptions(project_ids=(project_id,))) == []
    # 显式列出 → 入选（权威，不再要求终态）
    runs = list_eligible_runs(
        db, BackfillOptions(project_ids=(project_id,), run_ids=(run_id,))
    )
    assert [r.id for r in runs] == [run_id]
    # 清单与 project_ids 取交集：run 属于另一项目 → 不入选
    assert list_eligible_runs(
        db, BackfillOptions(project_ids=(999,), run_ids=(run_id,))
    ) == []
    # 清单为准：未列出的 Run 不入选
    assert list_eligible_runs(
        db, BackfillOptions(project_ids=(project_id,), run_ids=(run_id + 1000,))
    ) == []


def test_parse_run_ids_formats():
    """--run-ids 平铺与按项目分组格式解析（CLI 层）。"""
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
    from backfill_observation_facts import _parse_run_ids

    assert _parse_run_ids("123,456") == (123, 456)
    assert _parse_run_ids("7") == (7,)
    assert _parse_run_ids("196:1,2;198:3") == (1, 2, 3)
    assert _parse_run_ids(" 196:1, 2 ; 198 : 3 ") == (1, 2, 3)
    with pytest.raises(argparse.ArgumentTypeError):
        _parse_run_ids("")
    with pytest.raises(argparse.ArgumentTypeError):
        _parse_run_ids("196:")
    with pytest.raises(argparse.ArgumentTypeError):
        _parse_run_ids("abc")


def test_reconcile_run_reports_counts(db, seg_ids, old_run_graph):
    run_id = old_run_graph["run_id"]
    rec = reconcile_run(db, run_id)
    assert rec.task_count == 2
    assert rec.expected_query_count == 2
    assert rec.observation_count == 0
    assert rec.answer_count == 1
    assert rec.success_observation_count == 0
    assert rec.old_citation_count == 1
    assert rec.new_citation_count == 0
    assert rec.integrity_status is None
    assert rec.passed is False


def test_backfill_projects_skip_and_rebuild(db, seg_ids, old_run_graph):
    project_id = old_run_graph["project_id"]
    options = BackfillOptions(project_ids=(project_id,))

    report1 = backfill_projects(db, options)
    assert report1.succeeded == [old_run_graph["run_id"]]
    assert report1.failed == {}
    assert report1.skipped == []
    assert report1.passed() is True

    # 已回填的 Run 再次执行 → 跳过，不重复写
    report2 = backfill_projects(db, options)
    assert report2.skipped == [old_run_graph["run_id"]]
    assert report2.succeeded == []

    # --rebuild 重建，结果与首次一致
    report3 = backfill_projects(
        db, BackfillOptions(project_ids=(project_id,), rebuild=True)
    )
    assert report3.succeeded == [old_run_graph["run_id"]]
    rec3 = report3.reconciliations[old_run_graph["run_id"]]
    assert rec3.passed is True
    assert rec3.observation_count == 2
    assert rec3.new_citation_count == 1
    # 无残留孤儿子事实（三个子表全查）
    for model in (ObservationBrand, ObservationCitation, ObservationAnalysisState):
        orphan = db.scalar(
            select(func.count())
            .select_from(model)
            .outerjoin(Observation, Observation.id == model.observation_id)
            .where(Observation.id.is_(None))
        )
        assert orphan == 0


def test_dry_run_writes_nothing(db, seg_ids, old_run_graph):
    project_id = old_run_graph["project_id"]
    report = backfill_projects(
        db, BackfillOptions(project_ids=(project_id,), dry_run=True)
    )
    assert report.dry_run is True
    planned = report.planned[old_run_graph["run_id"]]
    assert planned["tasks"] == 2
    assert planned["answers"] == 1
    assert planned["citations"] == 1
    obs_count = db.scalar(
        select(func.count()).select_from(Observation)
    ) or 0
    assert obs_count == 0
    run = db.get(MonitorRun, old_run_graph["run_id"])
    assert run.fact_schema_version is None
    assert run.fact_integrity_status is None


def test_backfill_run_failure_rolls_back(db, seg_ids, old_run_graph):
    project_id = old_run_graph["project_id"]
    run_id = old_run_graph["run_id"]
    # 人为破坏：删掉 task 的 request_json → contains_brand 快照读取抛 ValueError
    db.execute(
        select(QueryTask).where(QueryTask.run_id == run_id)
    ).scalars().first().request_json = None
    db.commit()
    report = backfill_projects(db, BackfillOptions(project_ids=(project_id,)))
    assert run_id in report.failed
    assert "contains_brand" in report.failed[run_id]
    assert report.passed() is False
    # 事务回滚：无残留 observation
    assert db.scalar(
        select(func.count()).select_from(Observation)
    ) == 0
    run = db.get(MonitorRun, run_id)
    assert run.fact_schema_version is None


def test_reconcile_failure_routed_to_failed(db, seg_ids, old_run_graph):
    """对账不通过（成功 task 无 answer）→ 该 Run 计入 failed，不进 succeeded。"""
    project_id = old_run_graph["project_id"]
    run_id = old_run_graph["run_id"]
    # 删除成功回答 → success_observation_count(1) != answer_count(0)
    db.execute(delete(Answer))
    db.commit()
    report = backfill_projects(db, BackfillOptions(project_ids=(project_id,)))
    assert run_id in report.failed
    assert "reconcile_failed" in report.failed[run_id]
    assert report.succeeded == []
    assert report.passed() is False
    # publish 在管线内已提交：事实保留（该 Run 提交点语义），仅对账失败
    assert db.scalar(select(func.count()).select_from(Observation)) == 2
    run = db.get(MonitorRun, run_id)
    assert run.fact_integrity_status == "passed"
    # 跳过路径先对账：已知坏数据不得假绿（re-run 不带 --rebuild → failed）
    report2 = backfill_projects(db, BackfillOptions(project_ids=(project_id,)))
    assert run_id in report2.failed
    assert "existing_facts_failed_reconcile" in report2.failed[run_id]
    assert run_id not in report2.skipped
    assert report2.succeeded == []
    assert report2.passed() is False
