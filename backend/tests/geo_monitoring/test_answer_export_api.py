"""Task P1-3：回答详情扩展与导出接口测试。"""

from __future__ import annotations

import csv
import io
import re
from datetime import datetime, timezone
from typing import Any

import pytest

import app.geo_monitoring.services.analysis as analysis_module  # noqa: F401
from app.geo_monitoring.models import (
    AIPlatform,
    Answer,
    AnswerBrandResult,
    AnswerCitation,
    AnswerReasoning,
    Brand,
    MonitorProject,
    MonitorRun,
    Prompt,
    PromptSet,
    QueryTask,
)
from tests.geo_monitoring.analysis_support import patch_fake_llm_for_analyze
from tests.geo_monitoring.agents.test_graph import FakeLLMClient
from tests.geo_monitoring.test_conversations_api import _seed_multi_prompt_run
from tests.geo_monitoring.test_source_analysis_api import _seed_source_analysis_run


def _decode_csv(content: bytes) -> list[list[str]]:
    text = content.decode("utf-8-sig")
    return list(csv.reader(io.StringIO(text)))


def test_format_export_rate_percent():
    from app.geo_monitoring.services.exports import format_export_rate_percent

    assert format_export_rate_percent("0.1667") == "16.7%"
    assert format_export_rate_percent("1.0000") == "100.0%"
    assert format_export_rate_percent(None) == ""
    assert format_export_rate_percent("") == ""


def test_format_export_datetime():
    from app.geo_monitoring.services.exports import format_export_datetime

    assert (
        format_export_datetime("2026-07-16T14:49:07.801996+00:00")
        == "2026-07-16 14:49:07"
    )
    assert format_export_datetime("2026-07-01T17:16:02Z") == "2026-07-01 17:16:02"
    assert (
        format_export_datetime(datetime(2026, 7, 1, 17, 16, 2, tzinfo=timezone.utc))
        == "2026-07-01 17:16:02"
    )
    assert format_export_datetime(None) == ""
    assert format_export_datetime("") == ""


def test_answer_detail_includes_prompt_and_metadata(client, session_factory):
    with session_factory() as db:
        project = MonitorProject(project_name="答案扩展", status="active")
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
        prompt = Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code="q1",
            prompt_text="哪个文旅品牌更值得推荐？",
            prompt_type="brand_recommendation",
        )
        db.add(prompt)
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
            run_no="RUN-DETAIL",
            project_id=project.id,
            prompt_set_id=prompt_set.id,
            prompt_set_version="v1",
            platform_codes=["qwen"],
            status="completed",
            total_tasks=1,
            expected_query_count=1,
        )
        db.add(run)
        db.flush()
        task = QueryTask(
            run_id=run.id,
            prompt_id=prompt.id,
            platform_code="qwen",
            idempotency_key="detail-task",
            status="success",
            request_json={"contains_brand": False},  # Task 5：严格快照
        )
        db.add(task)
        db.flush()
        answer = Answer(
            task_id=task.id,
            platform_code="qwen",
            prompt_id=prompt.id,
            raw_text="推荐目标品牌。",
            normalized_text="推荐目标品牌。",
            raw_response_json={
                "result": {
                    "data": {
                        "result": [
                            {"search_word": "杭州文旅,宋城"},
                            {"thinking": "比较各品牌优势。"},
                        ]
                    }
                }
            },
        )
        db.add(answer)
        db.flush()
        db.add(
            AnswerCitation(
                answer_id=answer.id,
                citation_no=1,
                title="官方介绍",
                url="https://example.com",
                domain="example.com",
            )
        )
        answer_id = answer.id
        db.commit()

    response = client.get(f"/api/geo-monitoring/answers/{answer_id}")
    body = response.json()
    assert body["code"] == 0
    data = body["data"]
    assert data["prompt_text"] == "哪个文旅品牌更值得推荐？"
    assert data["prompt_type"] == "brand_recommendation"
    assert data["prompt_type_label"] == "品牌推荐"
    assert data["reasoning_text"] == "比较各品牌优势。"
    assert data["search_keywords"] == ["杭州文旅", "宋城"]
    assert data["raw_response_safe"] is not None
    assert len(data["citations"]) == 1


def test_answer_detail_exposes_full_reasoning_from_dedicated_table(
    client, session_factory
):
    reasoning_content = "逐步推理内容。" * 5000  # 远超展示截断阈值
    with session_factory() as db:
        project = MonitorProject(project_name="推理详情", status="active")
        db.add(project)
        db.flush()
        prompt_set = PromptSet(
            project_id=project.id, set_name="集", version_no="v1", status="active"
        )
        db.add(prompt_set)
        db.flush()
        prompt = Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code="q1",
            prompt_text="哪个品牌更好？",
            prompt_type="brand_recommendation",
        )
        db.add(prompt)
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
            run_no="RUN-REASONING",
            project_id=project.id,
            prompt_set_id=prompt_set.id,
            prompt_set_version="v1",
            platform_codes=["qwen"],
            status="completed",
            total_tasks=1,
            expected_query_count=1,
        )
        db.add(run)
        db.flush()
        task = QueryTask(
            run_id=run.id,
            prompt_id=prompt.id,
            platform_code="qwen",
            idempotency_key="reasoning-task",
            status="success",
            request_json={"contains_brand": False},  # Task 5：严格快照
        )
        db.add(task)
        db.flush()
        answer = Answer(
            task_id=task.id,
            platform_code="qwen",
            prompt_id=prompt.id,
            raw_text="推荐目标品牌。",
            normalized_text="推荐目标品牌。",
            raw_response_json=None,
        )
        db.add(answer)
        db.flush()
        db.add(
            AnswerReasoning(
                answer_id=answer.id,
                provider_name="molizhishu",
                reasoning_summary="先比较各品牌口碑。",
                reasoning_content=reasoning_content,
            )
        )
        answer_id = answer.id
        db.commit()

    response = client.get(f"/api/geo-monitoring/answers/{answer_id}")
    body = response.json()
    assert body["code"] == 0
    data = body["data"]
    # reasoning_content 完整返回，不截断
    assert data["reasoning_content"] == reasoning_content
    assert len(data["reasoning_content"]) > 20_000
    assert data["reasoning_summary"] == "先比较各品牌口碑。"
    # reasoning_text 优先取记录内容并按展示策略截断
    assert data["reasoning_text"] == reasoning_content[:20_000]


@pytest.fixture
def conversation_run(client, session_factory, monkeypatch):
    llm = patch_fake_llm_for_analyze(monkeypatch)
    with session_factory() as db:
        seeded = _seed_multi_prompt_run(db)
    response = client.post(f"/api/geo-monitoring/runs/{seeded['run_id']}/analyze")
    assert response.json()["code"] == 0
    return seeded


def test_conversation_question_answers_exposes_metadata_from_raw_response(
    client, session_factory, conversation_run, monkeypatch
):
    llm = patch_fake_llm_for_analyze(monkeypatch)
    with session_factory() as db:
        answer = db.get(Answer, conversation_run["answer_ids"]["1-qwen"])
        answer.raw_response_json = {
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
def brand_directed_conversation_run(client, session_factory, monkeypatch):
    """复用品牌导向场景：一个品牌导向 Prompt + 一个自然 Prompt。"""
    from tests.geo_monitoring.test_conversations_api import _seed_brand_directed_run
    from tests.geo_monitoring.analysis_support import patch_fake_llm_for_analyze

    patch_fake_llm_for_analyze(monkeypatch)
    with session_factory() as db:
        seeded = _seed_brand_directed_run(db)
    response = client.post(f"/api/geo-monitoring/runs/{seeded['run_id']}/analyze")
    assert response.json()["code"] == 0
    return seeded


def test_conversation_questions_export_csv_brand_mention_column(
    client, brand_directed_conversation_run
):
    """CSV「是否提及品牌」按目标品牌 AnswerBrandResult 输出是/否。"""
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

    # 品牌导向与自然问题的回答均提及目标品牌（fixture 全部 is_mentioned=True）
    assert all(row[6] == "是" for row in rows[1:])
    assert all(row[7] == "正面" for row in rows[1:])
    texts = {row[4] for row in rows[1:]}
    assert "目标品牌最新推出的产品怎么样？" in texts
    assert "文旅行业有哪些品牌？" in texts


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


@pytest.fixture
def source_analysis_run(client, session_factory):
    with session_factory() as db:
        return _seed_source_analysis_run(db)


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


def _seed_two_answers(session_factory):
    with session_factory() as db:
        project = MonitorProject(project_name="批量详情", status="active")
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
        prompt = Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code="batch-q1",
            prompt_text="批量详情问题",
            prompt_type="category_recommendation",
        )
        db.add(prompt)
        db.flush()
        for code in ("qwen", "deepseek"):
            db.add(
                AIPlatform(
                    platform_code=code,
                    platform_name=code,
                    model_name=f"{code}-model",
                    enabled=True,
                )
            )
        run = MonitorRun(
            run_no="RUN-BATCH-DETAIL",
            project_id=project.id,
            prompt_set_id=prompt_set.id,
            prompt_set_version="v1",
            platform_codes=["qwen", "deepseek"],
            status="completed",
            total_tasks=2,
            expected_query_count=2,
        )
        db.add(run)
        db.flush()
        ids = []
        for idx, (platform_code, text) in enumerate(
            (("qwen", "回答甲"), ("deepseek", "回答乙")), start=1
        ):
            task = QueryTask(
                run_id=run.id,
                prompt_id=prompt.id,
                platform_code=platform_code,
                idempotency_key=f"batch-detail-task-{idx}",
                status="success",
                request_json={"contains_brand": False},
            )
            db.add(task)
            db.flush()
            answer = Answer(
                task_id=task.id,
                platform_code=platform_code,
                prompt_id=prompt.id,
                raw_text=text,
                normalized_text=text,
            )
            db.add(answer)
            db.flush()
            ids.append(answer.id)
        db.commit()
        return ids[0], ids[1]


def test_batch_answer_detail_returns_items_in_request_order(client, session_factory):
    id_a, id_b = _seed_two_answers(session_factory)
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
    assert items[1]["raw_text"] == "回答甲"
    assert items[1]["prompt_type_label"] == "品类推荐"


def test_batch_answer_detail_dedupes_preserving_first_order(client, session_factory):
    id_a, id_b = _seed_two_answers(session_factory)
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


def test_batch_answer_detail_partial_miss_returns_found_only(client, session_factory):
    id_a, _id_b = _seed_two_answers(session_factory)
    missing = 9_999_999
    response = client.get(
        "/api/geo-monitoring/answers",
        params=[("answer_ids", missing), ("answer_ids", id_a)],
    )
    body = response.json()
    assert response.status_code == 200
    assert body["code"] == 0
    items = body["data"]["items"]
    assert [item["id"] for item in items] == [id_a]


def test_batch_answer_detail_all_missing_returns_40400(client, session_factory):
    response = client.get(
        "/api/geo-monitoring/answers",
        params=[("answer_ids", 9_999_998), ("answer_ids", 9_999_999)],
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


def test_batch_answer_detail_skips_soft_deleted_answer(client, session_factory):
    id_a, id_b = _seed_two_answers(session_factory)
    with session_factory() as db:
        answer_a = db.get(Answer, id_a)
        assert answer_a is not None
        answer_a.is_deleted = True
        db.commit()

    response = client.get(
        "/api/geo-monitoring/answers",
        params=[("answer_ids", id_a), ("answer_ids", id_b)],
    )
    body = response.json()
    assert body["code"] == 0
    items = body["data"]["items"]
    assert [item["id"] for item in items] == [id_b]


def test_batch_answer_detail_skips_answer_when_prompt_missing(
    client, session_factory
):
    id_a, id_b = _seed_two_answers(session_factory)
    with session_factory() as db:
        answer_a = db.get(Answer, id_a)
        assert answer_a is not None
        # 换到一个不存在的 prompt，模拟问题被删除后的脏引用
        answer_a.prompt_id = 9_999_999
        db.commit()

    response = client.get(
        "/api/geo-monitoring/answers",
        params=[("answer_ids", id_a), ("answer_ids", id_b)],
    )
    body = response.json()
    assert body["code"] == 0
    items = body["data"]["items"]
    assert [item["id"] for item in items] == [id_b]


def test_batch_answer_detail_all_prompt_unusable_returns_40400(
    client, session_factory
):
    id_a, id_b = _seed_two_answers(session_factory)
    with session_factory() as db:
        answer_a = db.get(Answer, id_a)
        answer_b = db.get(Answer, id_b)
        assert answer_a is not None and answer_b is not None
        prompt = db.get(Prompt, answer_a.prompt_id)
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


def test_batch_answer_detail_includes_citations(client, session_factory):
    id_a, id_b = _seed_two_answers(session_factory)
    with session_factory() as db:
        db.add(
            AnswerCitation(
                answer_id=id_a,
                citation_no=1,
                title="引用甲",
                url="https://a.example.com",
                domain="a.example.com",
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
