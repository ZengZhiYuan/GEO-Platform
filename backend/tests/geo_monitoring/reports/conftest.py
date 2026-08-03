"""报告模块测试夹具。"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from sqlalchemy import select

import app.geo_monitoring.reports.storage  # noqa: F401 — register GeoReport ORM
import app.geo_monitoring.services.analysis as analysis_module  # noqa: F401
from app.geo_monitoring.models import (
    AIPlatform,
    Answer,
    AnswerBrandResult,
    AnswerCitation,
    QueryTask,
)
from app.geo_monitoring.reports.storage import GeoReport, ReportStorage, RETAIN_MARKER
from app.geo_monitoring.services.analysis import run_analysis
from tests.geo_monitoring.agents.test_graph import FakeLLMClient, _seed_run


@pytest.fixture
def report_storage(tmp_path) -> ReportStorage:
    return ReportStorage(str(tmp_path))


@pytest.fixture
def analyzed_run(session_factory, monkeypatch):
    llm = FakeLLMClient()
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))
    with session_factory() as db:
        run_analysis(db, seeded["run_id"], llm_client=llm)
    return seeded


@pytest.fixture
def xss_analyzed_run(session_factory):
    llm = FakeLLMClient()
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",))
        answer = db.execute(
            __import__("sqlalchemy", fromlist=["select"]).select(Answer)
            .join(QueryTask, QueryTask.id == Answer.task_id)
            .where(QueryTask.run_id == seeded["run_id"])
        ).scalar_one()
        malicious = '<script>alert("xss")</script> 推荐目标品牌'
        answer.raw_text = malicious
        answer.normalized_text = malicious
        db.commit()
    with session_factory() as db:
        run_analysis(db, seeded["run_id"], llm_client=llm)
    return seeded


# Task 10：所有回答均为品牌导向（contains_brand=True）→ 自然样本池为空，
# 用于校验报告的空模块语义：品牌 KPI / 品牌榜 / 热力图 / 表现场景全部缺失，
# 引用 / 来源 / 情感模块仍可生成。
@pytest.fixture
def brand_directed_only_run(session_factory):
    """单平台、单 prompt、contains_brand=True 的 run。"""
    llm = FakeLLMClient()
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen",), contains_brand=True)
    with session_factory() as db:
        run_analysis(db, seeded["run_id"], llm_client=llm)
    return seeded


# Task 10：混合池夹具——同一 run 内含一条自然 prompt + 一条品牌导向 prompt，
# 用于验证热力图 / 高低表现卡只读取自然样本（已由分析侧过滤），
# 同时 brand_metric_answer_count / excluded_brand_answer_count 都 > 0。
@pytest.fixture
def mixed_pool_run(session_factory):
    """两 prompt：第一条自然、第二条品牌导向；目标品牌在两个 prompt 中都被提及。"""
    from app.geo_monitoring.models import (
        Brand,
        MonitorProject,
        MonitorRun,
        Prompt,
        PromptSet,
    )
    from datetime import datetime, timezone

    llm = FakeLLMClient()
    with session_factory() as db:
        project = MonitorProject(
            project_name="混合池测试",
            status="active",
            official_domain="example.com",
        )
        db.add(project)
        db.flush()
        target = Brand(
            project_id=project.id,
            brand_name="目标品牌",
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
            set_name="混合集",
            version_no="v1",
            status="active",
        )
        db.add(prompt_set)
        db.flush()
        natural_prompt = Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code="n1",
            prompt_text="推荐一款产品",
        )
        brand_prompt = Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code="b1",
            prompt_text="目标品牌怎么样",
        )
        db.add_all([natural_prompt, brand_prompt])
        db.flush()
        db.add(
            AIPlatform(
                platform_code="qwen",
                platform_name="qwen",
                model_name="qwen-model",
                enabled=True,
            )
        )
        run = MonitorRun(
            run_no="RUN-MIXED-1",
            project_id=project.id,
            prompt_set_id=prompt_set.id,
            prompt_set_version="v1",
            platform_codes=["qwen"],
            status="completed",
            collection_status="completed",
            analysis_status="pending",
            total_tasks=2,
            expected_query_count=2,
            succeeded_tasks=2,
            valid_answer_count=2,
        )
        db.add(run)
        db.flush()
        now = datetime.now(timezone.utc)
        # 两个 prompt 的 task：一个自然、一个品牌导向
        for prompt_obj, contains_brand in (
            (natural_prompt, False),
            (brand_prompt, True),
        ):
            task = QueryTask(
                run_id=run.id,
                prompt_id=prompt_obj.id,
                platform_code="qwen",
                idempotency_key=f"mixed-{run.id}-{prompt_obj.id}",
                status="success",
                request_json={"contains_brand": contains_brand},
                completed_at=now,
                finished_at=now,
            )
            db.add(task)
            db.flush()
            text = "qwen 推荐目标品牌，优于竞品B。"
            answer = Answer(
                task_id=task.id,
                platform_code="qwen",
                prompt_id=prompt_obj.id,
                raw_text=text,
                normalized_text=text,
                model_name="qwen-model",
            )
            db.add(answer)
            db.flush()
            db.add_all(
                [
                    AnswerBrandResult(
                        answer_id=answer.id,
                        brand_id=target.id,
                        is_mentioned=True,
                        mention_count=1,
                        first_position=0,
                    ),
                    AnswerBrandResult(
                        answer_id=answer.id,
                        brand_id=competitor.id,
                        is_mentioned=True,
                        mention_count=1,
                        first_position=10,
                    ),
                ]
            )
            db.add(
                AnswerCitation(
                    answer_id=answer.id,
                    citation_no=1,
                    title="引用",
                    url="https://example.com/article",
                    domain="example.com",
                    source_type="web",
                )
            )
        db.commit()
        seeded = {
            "run_id": run.id,
            "project_id": project.id,
            "target_brand_id": target.id,
            "platforms": ("qwen",),
        }
    with session_factory() as db:
        run_analysis(db, seeded["run_id"], llm_client=llm)
    return seeded


# 平台展示名（platform_name != platform_code）、引用 site_name、目标品牌情感
# 均被显式种子化的富夹具，用于校验报告对外展示口径与端到端渲染。
_RICH_PLATFORM_DISPLAY = {
    "qwen": "通义千问",
    "deepseek": "DeepSeek",
    "doubao": "豆包",
    "kimi": "Kimi",
    "yuanbao": "腾讯元宝",
}


@pytest.fixture
def rich_analyzed_run(session_factory):
    llm = FakeLLMClient()
    with session_factory() as db:
        seeded = _seed_run(db, platforms=("qwen", "deepseek"))
        # 1) 平台展示名 != platform_code，校验 platform_name 替换
        platforms = db.execute(select(AIPlatform)).scalars().all()
        for plat in platforms:
            plat.platform_name = _RICH_PLATFORM_DISPLAY.get(
                plat.platform_code, plat.platform_code
            )
        # 2) 引用 site_name，校验站点名称展示
        citations = db.execute(select(AnswerCitation)).scalars().all()
        for cit in citations:
            cit.site_name = "示例站点"
        # 3) 目标品牌 AnswerBrandResult.sentiment，让情感率非零（qwen 正面 / deepseek 中性）
        brand_results = (
            db.execute(
                select(AnswerBrandResult)
                .join(Answer, Answer.id == AnswerBrandResult.answer_id)
                .where(AnswerBrandResult.brand_id == seeded["target_brand_id"])
            )
            .scalars()
            .all()
        )
        for index, br in enumerate(brand_results):
            br.sentiment = "positive" if index % 2 == 0 else "neutral"
        db.commit()
    with session_factory() as db:
        run_analysis(db, seeded["run_id"], llm_client=llm)
    return seeded


def _insert_report(
    db,
    *,
    project_id: int,
    run_id: int | None = None,
    report_id: int | None = None,
    fmt: str = "md",
    status: str = "completed",
    relative_storage_path: str | None = None,
    created_at: datetime | None = None,
    retained: bool = False,
    report_type: str = "single_run",
    period_start: datetime | None = None,
    period_end: datetime | None = None,
    oss_id: str | None = None,
) -> GeoReport:
    # single_run 默认提供本地路径（历史风格）；周期报告默认无本地路径
    if relative_storage_path is None and report_type == "single_run":
        relative_storage_path = f"{project_id}/{run_id}/{report_id or 1}.{fmt}"
    report = GeoReport(
        project_id=project_id,
        run_id=run_id,
        status=status,
        format=fmt,
        file_name=f"report-{run_id or report_type}.{fmt}",
        relative_storage_path=relative_storage_path,
        file_size=12,
        checksum="abc123",
        completed_at=datetime.now(timezone.utc) if status == "completed" else None,
        created_by=RETAIN_MARKER if retained else None,
        report_type=report_type,
        period_start=period_start,
        period_end=period_end,
        oss_id=oss_id,
    )
    if report_id is not None:
        report.id = report_id
    db.add(report)
    db.flush()
    if created_at is not None:
        report.created_at = created_at
    db.commit()
    db.refresh(report)
    return report
