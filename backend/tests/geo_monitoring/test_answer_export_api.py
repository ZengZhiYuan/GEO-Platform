"""Task P1-3：回答详情扩展与导出接口测试（Cutover 后：eligible Observation 事实）。"""

from __future__ import annotations

import csv
import io
import re
from datetime import datetime, timezone
from typing import Any

import pytest
from sqlalchemy import select

from app.core.id_generator_runtime import next_segment_id, shutdown_id_generator
from app.geo_monitoring.models import (
    AIPlatform,
    Brand,
    CoreKeyword,
    MonitorProject,
    MonitorRun,
    Prompt,
    PromptSet,
)
from app.geo_monitoring.observation_models import (
    CURRENT_FACT_SCHEMA_VERSION,
    CURRENT_METRIC_VERSION,
    CURRENT_NORMALIZATION_VERSION,
    Observation,
    ObservationBrand,
    ObservationCitation,
)
from app.geo_monitoring.repositories import brand_facts as brand_facts_repo
from tests.geo_monitoring.observation_factories import (
    ensure_fact_tables,
    init_segment_ids,
)


def _decode_csv(content: bytes) -> list[list[str]]:
    text = content.decode("utf-8-sig")
    return list(csv.reader(io.StringIO(text)))


def _seed_observation_conversation_project(session_factory) -> dict[str, Any]:
    """Eligible run + 2 prompts × 2 platforms Observations（本地 Task 16 事实 seed）。"""
    with session_factory() as db:
        ensure_fact_tables(db)
        db.commit()
    init_segment_ids(session_factory)

    with session_factory() as db:
        ensure_fact_tables(db)
        project = MonitorProject(
            project_name="export-conv-obs",
            status="active",
            timezone="Asia/Shanghai",
        )
        db.add(project)
        db.flush()
        target = Brand(
            project_id=project.id,
            brand_name="杭州宋城",
            brand_type="target",
            status="active",
        )
        db.add(target)
        db.flush()
        core_keyword = CoreKeyword(
            project_id=project.id,
            keyword="文旅品牌推荐",
        )
        db.add(core_keyword)
        db.flush()
        prompt_set = PromptSet(
            project_id=project.id,
            set_name="export-conv",
            version_no="v1",
            status="active",
            prompt_count=2,
        )
        db.add(prompt_set)
        db.flush()
        prompt_a = Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code="p1",
            prompt_text="哪个文旅品牌更值得推荐？",
            prompt_type="brand_recommendation",
            core_keyword_id=core_keyword.id,
            contains_brand=False,
            enabled=True,
            sort_order=0,
        )
        prompt_b = Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code="p2",
            prompt_text="杭州宋城怎么样？",
            prompt_type="category_explore",
            contains_brand=True,
            enabled=True,
            sort_order=1,
        )
        db.add_all([prompt_a, prompt_b])
        db.flush()
        for code, name in (("qwen", "通义千问"), ("deepseek", "DeepSeek")):
            existing = db.execute(
                select(AIPlatform).where(AIPlatform.platform_code == code)
            ).scalar_one_or_none()
            if existing is None:
                db.add(
                    AIPlatform(
                        platform_code=code,
                        platform_name=name,
                        adapter_type="openai_compatible",
                        enabled=True,
                    )
                )
        db.flush()

        day = datetime(2026, 7, 16, 10, 0, 0)
        run = MonitorRun(
            run_no="EXPORT-CONV-1",
            project_id=project.id,
            prompt_set_id=prompt_set.id,
            prompt_set_version="v1",
            brand_scope_version="bs-v1",
            collection_source="official",
            normalization_version=CURRENT_NORMALIZATION_VERSION,
            metric_version=CURRENT_METRIC_VERSION,
            fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
            fact_integrity_status="passed",
            platform_codes=["qwen", "deepseek"],
            status="completed",
            collection_status="completed",
            analysis_status="completed",
            completed_at=day,
            finished_at=day,
            total_tasks=4,
            expected_query_count=4,
            succeeded_tasks=4,
            valid_answer_count=4,
        )
        db.add(run)
        db.flush()
        scopes = brand_facts_repo.freeze_run_brand_scope(db, run)
        target_scope = next(s for s in scopes if s.brand_role == "target")

        pairs = (
            (prompt_a.id, "qwen"),
            (prompt_a.id, "deepseek"),
            (prompt_b.id, "qwen"),
            (prompt_b.id, "deepseek"),
        )
        all_valid_ids: list[int] = []
        detail_obs_id: int | None = None
        for index, (prompt_id, platform_code) in enumerate(pairs):
            obs_id = next_segment_id()
            db.add(
                Observation(
                    id=obs_id,
                    project_id=project.id,
                    run_id=run.id,
                    prompt_id=prompt_id,
                    platform_code=platform_code,
                    status="success",
                    is_valid=True,
                    contains_brand=(prompt_id == prompt_b.id),
                    raw_text=f"回答正文-{index}",
                    normalized_text=f"回答正文-{index}",
                    model_name=f"{platform_code}-model",
                    prompt_tokens=10,
                    completion_tokens=20,
                    total_tokens=30,
                    latency_ms=100,
                    collected_at=datetime(2026, 7, 16, 10, index, 0),
                    provider_sentiment="positive",
                    # 元数据（reasoning_text / search_keywords / raw_response_safe）
                    # 由 raw_response_json 提取，seed 默认留空、测试按需填充
                    normalization_version=CURRENT_NORMALIZATION_VERSION,
                )
            )
            db.flush()
            all_valid_ids.append(obs_id)
            if index == 0:
                detail_obs_id = obs_id
            db.add(
                ObservationCitation(
                    id=next_segment_id(),
                    observation_id=obs_id,
                    citation_no=1,
                    title=f"引用-{index}",
                    url=f"https://example.com/{index}",
                    domain="example.com",
                    normalized_domain="example.com",
                    source_type="official",
                    is_citation=True,
                )
            )
            db.add(
                ObservationBrand(
                    id=next_segment_id(),
                    observation_id=obs_id,
                    run_brand_scope_id=target_scope.id,
                    is_mentioned=True,
                    mention_count=1,
                    first_position=index,
                    rank_no=1,
                    rank_source="local",
                    rank_source_detail="first_position",
                    sentiment_label="positive",
                    analysis_version=CURRENT_NORMALIZATION_VERSION,
                )
            )
        db.commit()
        return {
            "project_id": project.id,
            "run_id": run.id,
            "prompt_a_id": prompt_a.id,
            "prompt_b_id": prompt_b.id,
            "core_keyword_id": core_keyword.id,
            "target_brand_id": target.id,
            "all_valid_observation_ids": all_valid_ids,
            "detail_observation_id": detail_obs_id,
        }


def test_format_export_rate_percent():
    from app.geo_monitoring.services.exports import format_export_rate_percent

    assert format_export_rate_percent("0.1667") == "16.7%"
    assert format_export_rate_percent("1.0000") == "100.0%"
    assert format_export_rate_percent(None) == ""
    assert format_export_rate_percent("") == ""


def test_format_export_datetime():
    from app.geo_monitoring.services.exports import format_export_datetime

    # UTC 时刻按上海时区（UTC+8）导出，粒度到秒（无毫秒）
    assert (
        format_export_datetime("2026-07-16T14:49:07.801996+00:00")
        == "2026-07-16 22:49:07"
    )
    assert format_export_datetime("2026-07-01T17:16:02Z") == "2026-07-02 01:16:02"
    assert (
        format_export_datetime(datetime(2026, 7, 1, 17, 16, 2, tzinfo=timezone.utc))
        == "2026-07-02 01:16:02"
    )
    # SQLite 测试库的 naive 值视为已按 UTC 存储，同样转上海时区
    assert format_export_datetime(datetime(2026, 7, 16, 10, 0, 0)) == "2026-07-16 18:00:00"
    assert format_export_datetime(None) == ""
    assert format_export_datetime("") == ""


def test_answer_detail_includes_prompt_and_metadata(client, session_factory):
    seeded = _seed_observation_conversation_project(session_factory)
    try:
        obs_id = seeded["detail_observation_id"]
        with session_factory() as db:
            obs = db.get(Observation, obs_id)
            assert obs is not None
            obs.raw_response_json = {
                "result": {
                    "data": {
                        "result": [
                            {"search_word": "杭州文旅,宋城"},
                            {"thinking": "比较各品牌优势。"},
                        ]
                    }
                }
            }
            db.commit()

        response = client.get(f"/api/geo-monitoring/answers/{obs_id}")
        body = response.json()
        assert body["code"] == 0
        data = body["data"]
        assert data["prompt_text"] == "哪个文旅品牌更值得推荐？"
        assert data["prompt_type"] == "brand_recommendation"
        assert data["prompt_type_label"] == "品牌推荐"
        assert data["core_keyword_id"] == seeded["core_keyword_id"]
        assert data["core_keyword"] == "文旅品牌推荐"
        assert data["reasoning_text"] == "比较各品牌优势。"
        assert data["search_keywords"] == ["杭州文旅", "宋城"]
        assert data["raw_response_safe"] is not None
        assert len(data["citations"]) == 1
    finally:
        shutdown_id_generator()


def test_answer_detail_exposes_full_reasoning_from_dedicated_table(
    client, session_factory
):
    reasoning_content = "逐步推理内容。" * 5000  # 远超展示截断阈值
    seeded = _seed_observation_conversation_project(session_factory)
    try:
        obs_id = seeded["detail_observation_id"]
        with session_factory() as db:
            obs = db.get(Observation, obs_id)
            assert obs is not None
            obs.reasoning_content = reasoning_content
            obs.reasoning_summary = "先比较各品牌口碑。"
            db.commit()

        response = client.get(f"/api/geo-monitoring/answers/{obs_id}")
        body = response.json()
        assert body["code"] == 0
        data = body["data"]
        # reasoning_content 完整返回，不截断
        assert data["reasoning_content"] == reasoning_content
        assert len(data["reasoning_content"]) > 20_000
        assert data["reasoning_summary"] == "先比较各品牌口碑。"
        # reasoning_text 优先取记录内容并按展示策略截断
        assert data["reasoning_text"] == reasoning_content[:20_000]
    finally:
        shutdown_id_generator()


@pytest.fixture
def conversation_run(session_factory):
    seeded = _seed_observation_conversation_project(session_factory)
    try:
        yield seeded
    finally:
        shutdown_id_generator()


def test_conversation_question_answers_exposes_metadata_from_raw_response(
    client, session_factory, conversation_run
):
    obs_id = conversation_run["detail_observation_id"]
    with session_factory() as db:
        obs = db.get(Observation, obs_id)
        assert obs is not None
        obs.raw_response_json = {
            "result": {
                "data": {
                    "result": [
                        {"search_word": "文旅推荐"},
                        {"thinking": "分析用户需求。"},
                    ]
                }
            }
        }
        db.commit()

    project_id = conversation_run["project_id"]
    prompt_id = conversation_run["prompt_a_id"]
    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/conversation-questions/{prompt_id}/answers"
    )
    body = response.json()
    assert body["code"] == 0
    qwen_item = next(
        item for item in body["data"]["items"] if item["platform_code"] == "qwen"
    )
    assert qwen_item["reasoning_text"] == "分析用户需求。"
    assert qwen_item["search_keywords"] == ["文旅推荐"]
    assert qwen_item["core_keyword_id"] == conversation_run["core_keyword_id"]
    assert qwen_item["core_keyword"] == "文旅品牌推荐"


def test_conversation_question_answers_returns_null_core_keyword_when_unassigned(
    client, conversation_run
):
    response = client.get(
        f"/api/geo-monitoring/projects/{conversation_run['project_id']}/"
        f"conversation-questions/{conversation_run['prompt_b_id']}/answers",
        params={"run_id": conversation_run["run_id"]},
    )
    body = response.json()
    assert body["code"] == 0
    item = body["data"]["items"][0]
    assert item["core_keyword_id"] is None
    assert item["core_keyword"] is None


def test_answer_detail_returns_null_core_keyword_when_soft_deleted(
    client, session_factory, conversation_run
):
    with session_factory() as db:
        core_keyword = db.get(CoreKeyword, conversation_run["core_keyword_id"])
        assert core_keyword is not None
        core_keyword.is_deleted = True
        db.commit()

    response = client.get(
        f"/api/geo-monitoring/answers/{conversation_run['detail_observation_id']}"
    )
    body = response.json()
    assert body["code"] == 0
    assert body["data"]["core_keyword_id"] is None
    assert body["data"]["core_keyword"] is None


def test_conversation_questions_export_csv(client, conversation_run):
    project_id = conversation_run["project_id"]
    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/conversation-questions/export",
        params={"keyword": "杭州"},
    )
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/csv")
    rows = _decode_csv(response.content)
    assert rows[0] == [
        "AI平台",
        "端点",
        "意图",
        "核心词",
        "问题内容",
        "监测时间",
        "是否提及品牌",
        "情绪倾向",
    ]
    # prompt_b × 2 platforms
    assert len(rows) == 3
    assert all("杭州" in row[4] for row in rows[1:])
    assert rows[1][2] == "品类探索"
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}", rows[1][5])
    assert rows[1][6] == "是"
    assert rows[1][7] == "正面"


def test_conversation_questions_export_xlsx(client, conversation_run):
    from io import BytesIO

    from openpyxl import load_workbook

    project_id = conversation_run["project_id"]
    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/conversation-questions/export",
        params={"keyword": "杭州", "format": "xlsx"},
    )
    assert response.status_code == 200
    assert (
        "spreadsheetml" in response.headers["content-type"]
        or response.headers["content-type"].startswith(
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        )
    )
    assert "conversation-questions-" in response.headers["content-disposition"]
    assert ".xlsx" in response.headers["content-disposition"]

    wb = load_workbook(BytesIO(response.content))
    ws = wb.active
    assert ws["A1"].value == "AI平台"
    assert ws["E1"].value == "问题内容"
    assert ws["G1"].value == "是否提及品牌"
    assert ws["H1"].value == "情绪倾向"
    assert ws["A1"].fill.fgColor.rgb in {"00D9D9D9", "D9D9D9"}
    assert ws["A1"].font.bold is True
    assert ws.freeze_panes == "A2"
    assert "杭州" in str(ws["E2"].value)
    assert ws["C2"].value == "品类探索"
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}", str(ws["F2"].value))
    assert ws["G2"].value == "是"
    assert ws["H2"].value == "正面"
    assert ws["A2"].alignment.horizontal == "left"


# ---------------------------------------------------------------------------
# 导出列对齐原型：是否提及品牌 / 情绪倾向
# ---------------------------------------------------------------------------


@pytest.fixture
def brand_directed_conversation_run(session_factory):
    """Observation 对话 seed：品牌推荐 + 品类探索两条 Prompt 的回答均提及目标品牌。"""
    seeded = _seed_observation_conversation_project(session_factory)
    try:
        yield seeded
    finally:
        shutdown_id_generator()


def test_conversation_questions_export_csv_brand_mention_column(
    client, brand_directed_conversation_run
):
    """CSV「是否提及品牌」按目标品牌 ObservationBrand 输出是/否。"""
    project_id = brand_directed_conversation_run["project_id"]
    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/conversation-questions/export",
    )
    assert response.status_code == 200
    rows = _decode_csv(response.content)
    headers = rows[0]
    assert headers[6] == "是否提及品牌"
    assert headers[7] == "情绪倾向"
    assert headers[4] == "问题内容"

    # seed 全部 Observation 均提及目标品牌
    assert all(row[6] == "是" for row in rows[1:])
    assert all(row[7] == "正面" for row in rows[1:])
    texts = {row[4] for row in rows[1:]}
    assert "哪个文旅品牌更值得推荐？" in texts
    assert "杭州宋城怎么样？" in texts


def test_conversation_questions_export_xlsx_brand_mention_column(
    client, brand_directed_conversation_run
):
    """XLSX 同步新列表头与对齐。"""
    from io import BytesIO

    from openpyxl import load_workbook

    project_id = brand_directed_conversation_run["project_id"]
    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/conversation-questions/export",
        params={"format": "xlsx"},
    )
    assert response.status_code == 200
    wb = load_workbook(BytesIO(response.content))
    ws = wb.active
    assert ws["G1"].value == "是否提及品牌"
    assert ws["H1"].value == "情绪倾向"
    assert ws["G1"].alignment.horizontal == "center"
    assert ws["G2"].alignment.horizontal == "left"


def _seed_observation_source_project(session_factory) -> dict[str, Any]:
    """Eligible run + 1 Observation + example.com 官方引用（source-analysis 导出）。"""
    with session_factory() as db:
        ensure_fact_tables(db)
        db.commit()
    init_segment_ids(session_factory)

    with session_factory() as db:
        ensure_fact_tables(db)
        project = MonitorProject(
            project_name="export-source-obs",
            status="active",
            timezone="Asia/Shanghai",
        )
        db.add(project)
        db.flush()
        prompt_set = PromptSet(
            project_id=project.id,
            set_name="export-src",
            version_no="v1",
            status="active",
            prompt_count=1,
        )
        db.add(prompt_set)
        db.flush()
        prompt = Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code="src-q1",
            prompt_text="哪些文旅项目值得关注？",
            prompt_type="category_recommendation",
            contains_brand=False,
            enabled=True,
            sort_order=0,
        )
        db.add(prompt)
        db.flush()
        existing = db.execute(
            select(AIPlatform).where(AIPlatform.platform_code == "qwen")
        ).scalar_one_or_none()
        if existing is None:
            db.add(
                AIPlatform(
                    platform_code="qwen",
                    platform_name="通义千问",
                    adapter_type="openai_compatible",
                    enabled=True,
                )
            )
        db.flush()

        day = datetime(2026, 7, 15, 12, 0, 0)
        run = MonitorRun(
            run_no="EXPORT-SRC-1",
            project_id=project.id,
            prompt_set_id=prompt_set.id,
            prompt_set_version="v1",
            brand_scope_version="bs-v1",
            collection_source="official",
            normalization_version=CURRENT_NORMALIZATION_VERSION,
            metric_version=CURRENT_METRIC_VERSION,
            fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
            fact_integrity_status="passed",
            platform_codes=["qwen"],
            status="completed",
            collection_status="completed",
            analysis_status="completed",
            completed_at=day,
            finished_at=day,
            total_tasks=1,
            expected_query_count=1,
            succeeded_tasks=1,
            valid_answer_count=1,
        )
        db.add(run)
        db.flush()
        brand_facts_repo.freeze_run_brand_scope(db, run)
        obs_id = next_segment_id()
        db.add(
            Observation(
                id=obs_id,
                project_id=project.id,
                run_id=run.id,
                prompt_id=prompt.id,
                platform_code="qwen",
                status="success",
                is_valid=True,
                contains_brand=False,
                raw_text="来源分析回答",
                normalized_text="来源分析回答",
                model_name="qwen-model",
                normalization_version=CURRENT_NORMALIZATION_VERSION,
                collected_at=day,
            )
        )
        db.flush()
        db.add(
            ObservationCitation(
                id=next_segment_id(),
                observation_id=obs_id,
                citation_no=1,
                title="官方介绍",
                url="https://example.com/official",
                domain="example.com",
                normalized_domain="example.com",
                source_type="official",
                site_name="景区官网",
                is_citation=True,
            )
        )
        db.commit()
        return {"project_id": project.id, "run_id": run.id, "observation_id": obs_id}


@pytest.fixture
def source_analysis_run(session_factory):
    seeded = _seed_observation_source_project(session_factory)
    try:
        yield seeded
    finally:
        shutdown_id_generator()


def test_source_analysis_export_csv(client, source_analysis_run):
    project_id = source_analysis_run["project_id"]
    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/source-analysis/export",
        params={"source_type": "enterprise_official"},
    )
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/csv")
    rows = _decode_csv(response.content)
    assert rows[0][0] == "域名"
    assert len(rows) >= 2
    assert rows[1][0] == "example.com"


def test_export_conversation_questions_fetches_all_pages(monkeypatch):
    from app.geo_monitoring.services import conversations as conversations_service

    calls: list[int] = []

    def _record(
        *,
        answer_id: int,
        prompt_text: str,
        sentiment: str | None = "positive",
    ) -> dict[str, Any]:
        return {
            "answer_id": answer_id,
            "run_id": 9,
            "run_no": "RUN-9",
            "platform_code": "qwen",
            "platform_name": "通义千问",
            "endpoint_type": "web",
            "endpoint_type_label": "网页",
            "logo_url": None,
            "prompt_id": answer_id,
            "prompt_text": prompt_text,
            "prompt_type": "generic",
            "prompt_type_label": "品类情绪",
            "core_keyword_id": None,
            "core_keyword": None,
            "collected_at": "2026-07-01T10:00:00+00:00",
            "is_brand_mentioned": True,
            "sentiment": sentiment,
        }

    def fake_list(*_args, **kwargs):
        page = kwargs["page"]
        calls.append(page)
        if page == 1:
            return {
                "total": 3,
                "items": [
                    _record(answer_id=1, prompt_text="问题1", sentiment="positive"),
                    _record(answer_id=2, prompt_text="问题2", sentiment="neutral"),
                ],
            }
        return {
            "total": 3,
            "items": [
                _record(answer_id=3, prompt_text="问题3", sentiment="negative"),
            ],
        }

    monkeypatch.setattr(
        conversations_service,
        "list_conversation_questions",
        fake_list,
    )
    headers, rows = conversations_service.export_conversation_questions_rows(
        db=None,
        project_id=1,
    )
    assert headers[0] == "AI平台"
    assert [row[4] for row in rows] == ["问题1", "问题2", "问题3"]
    assert calls == [1, 2]


def test_export_source_analysis_fetches_all_pages(monkeypatch):
    from app.geo_monitoring.services import source_analysis as source_analysis_service

    calls: list[int] = []

    def fake_get(*_args, **kwargs):
        page = kwargs["page"]
        calls.append(page)
        if page == 1:
            return {
                "platform_columns": [{"platform_code": "qwen", "has_citation_data": True}],
                "sites": {
                    "total": 3,
                    "items": [
                        {
                            "domain": "a.example.com",
                            "source_name": "A",
                            "source_type": "enterprise_official",
                            "source_type_label": "官网",
                            "link_count": 2,
                            "citation_rate": "0.5000",
                            "display_value": "2",
                            "platform_values": [
                                {
                                    "platform_code": "qwen",
                                    "link_count": 2,
                                    "citation_rate": "0.5000",
                                    "has_citation_data": True,
                                    "display_value": "2",
                                }
                            ],
                        },
                        {
                            "domain": "b.example.com",
                            "source_name": "B",
                            "source_type": "enterprise_official",
                            "source_type_label": "官网",
                            "link_count": 1,
                            "citation_rate": "0.2500",
                            "display_value": "1",
                            "platform_values": [
                                {
                                    "platform_code": "qwen",
                                    "link_count": 1,
                                    "citation_rate": "0.2500",
                                    "has_citation_data": True,
                                    "display_value": "1",
                                }
                            ],
                        },
                    ],
                },
            }
        return {
            "platform_columns": [{"platform_code": "qwen", "has_citation_data": True}],
            "sites": {
                "total": 3,
                "items": [
                    {
                        "domain": "c.example.com",
                        "source_name": "C",
                        "source_type": "enterprise_official",
                        "source_type_label": "官网",
                        "link_count": 1,
                        "citation_rate": "0.2500",
                        "display_value": "1",
                        "platform_values": [
                            {
                                "platform_code": "qwen",
                                "link_count": 1,
                                "citation_rate": "0.2500",
                                "has_citation_data": True,
                                "display_value": "1",
                            }
                        ],
                    }
                ],
            },
        }

    monkeypatch.setattr(source_analysis_service, "get_source_analysis", fake_get)
    headers, rows = source_analysis_service.export_source_analysis_rows(
        db=None,
        project_id=1,
    )
    assert headers[0] == "域名"
    assert [row[0] for row in rows] == [
        "a.example.com",
        "b.example.com",
        "c.example.com",
    ]
    assert calls == [1, 2]


def _seed_two_observations(session_factory) -> tuple[int, int]:
    """Eligible run + 2 Observations（qwen/deepseek），返回 (id_a, id_b)。"""
    with session_factory() as db:
        ensure_fact_tables(db)
        db.commit()
    init_segment_ids(session_factory)

    with session_factory() as db:
        ensure_fact_tables(db)
        project = MonitorProject(
            project_name="批量详情", status="active", timezone="Asia/Shanghai"
        )
        db.add(project)
        db.flush()
        prompt_set = PromptSet(
            project_id=project.id,
            set_name="集",
            version_no="v1",
            status="active",
        )
        db.add(prompt_set)
        db.flush()
        core_keyword = CoreKeyword(
            project_id=project.id,
            keyword="批量详情核心词",
        )
        db.add(core_keyword)
        db.flush()
        prompt = Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code="batch-q1",
            prompt_text="批量详情问题",
            prompt_type="category_recommendation",
            core_keyword_id=core_keyword.id,
            contains_brand=False,
            enabled=True,
            sort_order=0,
        )
        db.add(prompt)
        db.flush()
        for code, name in (("qwen", "通义千问"), ("deepseek", "DeepSeek")):
            existing = db.execute(
                select(AIPlatform).where(AIPlatform.platform_code == code)
            ).scalar_one_or_none()
            if existing is None:
                db.add(
                    AIPlatform(
                        platform_code=code,
                        platform_name=name,
                        adapter_type="openai_compatible",
                        enabled=True,
                    )
                )
        db.flush()
        run = MonitorRun(
            run_no="RUN-BATCH-DETAIL",
            project_id=project.id,
            prompt_set_id=prompt_set.id,
            prompt_set_version="v1",
            brand_scope_version="bs-v1",
            collection_source="official",
            normalization_version=CURRENT_NORMALIZATION_VERSION,
            metric_version=CURRENT_METRIC_VERSION,
            fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
            fact_integrity_status="passed",
            platform_codes=["qwen", "deepseek"],
            status="completed",
            collection_status="completed",
            analysis_status="completed",
            completed_at=datetime(2026, 7, 16, 8, 0, 0),
            finished_at=datetime(2026, 7, 16, 8, 0, 0),
            total_tasks=2,
            expected_query_count=2,
            succeeded_tasks=2,
            valid_answer_count=2,
        )
        db.add(run)
        db.flush()
        ids: list[int] = []
        for idx, (platform_code, text) in enumerate(
            (("qwen", "回答甲"), ("deepseek", "回答乙"))
        ):
            obs_id = next_segment_id()
            db.add(
                Observation(
                    id=obs_id,
                    project_id=project.id,
                    run_id=run.id,
                    prompt_id=prompt.id,
                    platform_code=platform_code,
                    status="success",
                    is_valid=True,
                    contains_brand=False,
                    raw_text=text,
                    normalized_text=text,
                    model_name=f"{platform_code}-model",
                    collected_at=datetime(2026, 7, 16, 8, idx, 0),
                    normalization_version=CURRENT_NORMALIZATION_VERSION,
                )
            )
            db.flush()
            ids.append(obs_id)
        db.commit()
        return ids[0], ids[1]


def test_batch_answer_detail_returns_items_in_request_order(client, session_factory):
    id_a, id_b = _seed_two_observations(session_factory)
    try:
        response = client.get(
            "/api/geo-monitoring/answers",
            params=[("answer_ids", id_b), ("answer_ids", id_a)],
        )
        body = response.json()
        assert response.status_code == 200
        assert body["code"] == 0
        items = body["data"]["items"]
        assert [item["id"] for item in items] == [id_b, id_a]
        assert items[0]["raw_text"] == "回答乙"
        assert items[0]["prompt_text"] == "批量详情问题"
        assert items[0]["prompt_type"] == "category_recommendation"
        assert items[0]["prompt_type_label"] == "品类推荐"
        assert items[0]["core_keyword_id"] is not None
        assert items[0]["core_keyword"] == "批量详情核心词"
        assert items[1]["raw_text"] == "回答甲"
        assert items[1]["prompt_type_label"] == "品类推荐"
        assert items[1]["core_keyword_id"] == items[0]["core_keyword_id"]
        assert items[1]["core_keyword"] == "批量详情核心词"
    finally:
        shutdown_id_generator()


def test_batch_answer_detail_dedupes_preserving_first_order(client, session_factory):
    id_a, id_b = _seed_two_observations(session_factory)
    try:
        response = client.get(
            "/api/geo-monitoring/answers",
            params=[
                ("answer_ids", id_b),
                ("answer_ids", id_a),
                ("answer_ids", id_b),
            ],
        )
        items = response.json()["data"]["items"]
        assert [item["id"] for item in items] == [id_b, id_a]
    finally:
        shutdown_id_generator()


def test_batch_answer_detail_partial_miss_returns_found_only(client, session_factory):
    id_a, _id_b = _seed_two_observations(session_factory)
    try:
        missing = 555_555_555_555  # 12 位合法但不存在的 Observation ID
        response = client.get(
            "/api/geo-monitoring/answers",
            params=[("answer_ids", missing), ("answer_ids", id_a)],
        )
        body = response.json()
        assert response.status_code == 200
        assert body["code"] == 0
        items = body["data"]["items"]
        assert [item["id"] for item in items] == [id_a]
    finally:
        shutdown_id_generator()


def test_batch_answer_detail_all_missing_returns_40400(client, session_factory):
    response = client.get(
        "/api/geo-monitoring/answers",
        params=[
            ("answer_ids", 555_555_555_554),
            ("answer_ids", 555_555_555_555),
        ],
    )
    body = response.json()
    assert body["code"] == 40400
    assert "答案不存在" in body["message"]


def test_batch_answer_detail_missing_param_returns_422(client):
    response = client.get("/api/geo-monitoring/answers")
    body = response.json()
    assert body["code"] == 422
    assert "参数校验失败" in body["message"]


def test_batch_answer_detail_invalid_id_returns_422(client):
    response = client.get(
        "/api/geo-monitoring/answers",
        params=[("answer_ids", 0), ("answer_ids", 1)],
    )
    body = response.json()
    assert body["code"] == 422
    assert "参数校验失败" in body["message"]


def test_batch_answer_detail_skips_invalid_observation(client, session_factory):
    """无效 Observation（is_valid=False）在批量详情中跳过。"""
    id_a, id_b = _seed_two_observations(session_factory)
    try:
        with session_factory() as db:
            obs_a = db.get(Observation, id_a)
            assert obs_a is not None
            obs_a.is_valid = False
            db.commit()

        response = client.get(
            "/api/geo-monitoring/answers",
            params=[("answer_ids", id_a), ("answer_ids", id_b)],
        )
        body = response.json()
        assert body["code"] == 0
        items = body["data"]["items"]
        assert [item["id"] for item in items] == [id_b]
    finally:
        shutdown_id_generator()


def test_batch_answer_detail_skips_answer_when_prompt_missing(
    client, session_factory
):
    id_a, id_b = _seed_two_observations(session_factory)
    try:
        with session_factory() as db:
            obs_a = db.get(Observation, id_a)
            assert obs_a is not None
            # 换到一个不存在的 prompt，模拟问题被删除后的脏引用
            obs_a.prompt_id = 555_555_555_555
            db.commit()

        response = client.get(
            "/api/geo-monitoring/answers",
            params=[("answer_ids", id_a), ("answer_ids", id_b)],
        )
        body = response.json()
        assert body["code"] == 0
        items = body["data"]["items"]
        assert [item["id"] for item in items] == [id_b]
    finally:
        shutdown_id_generator()


def test_batch_answer_detail_all_prompt_unusable_returns_40400(
    client, session_factory
):
    id_a, id_b = _seed_two_observations(session_factory)
    try:
        with session_factory() as db:
            obs_a = db.get(Observation, id_a)
            obs_b = db.get(Observation, id_b)
            assert obs_a is not None and obs_b is not None
            prompt = db.get(Prompt, obs_a.prompt_id)
            assert prompt is not None
            prompt.is_deleted = True
            db.commit()

        response = client.get(
            "/api/geo-monitoring/answers",
            params=[("answer_ids", id_a), ("answer_ids", id_b)],
        )
        body = response.json()
        assert body["code"] == 40400
        assert "答案不存在" in body["message"]
    finally:
        shutdown_id_generator()


def test_batch_answer_detail_includes_citations(client, session_factory):
    id_a, id_b = _seed_two_observations(session_factory)
    try:
        with session_factory() as db:
            db.add(
                ObservationCitation(
                    id=next_segment_id(),
                    observation_id=id_a,
                    citation_no=1,
                    title="引用甲",
                    url="https://a.example.com",
                    domain="a.example.com",
                    normalized_domain="a.example.com",
                    source_type="official",
                    is_citation=True,
                )
            )
            db.commit()

        response = client.get(
            "/api/geo-monitoring/answers",
            params=[("answer_ids", id_a), ("answer_ids", id_b)],
        )
        items = response.json()["data"]["items"]
        assert len(items[0]["citations"]) == 1
        assert items[0]["citations"][0]["title"] == "引用甲"
        assert items[1]["citations"] == []
    finally:
        shutdown_id_generator()
