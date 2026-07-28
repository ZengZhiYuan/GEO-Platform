"""Task P1-3：回答详情扩展与导出接口测试。"""

from __future__ import annotations

import csv
import io
import re
from datetime import datetime, timezone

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
        "问题文本",
        "问题类型",
        "对话时间",
        "是否包含品牌",
        "有效答案数",
        "可见度",
        "提及次数",
        "品牌提及总次数",
        "平均排名",
        "Top1率",
        "Top3率",
        "Top10率",
        "SOV",
        "正面率",
        "中性率",
        "负面率",
        "正向提及答案数",
        "中性提及答案数",
        "负向提及答案数",
    ]
    assert len(rows) == 2
    assert "杭州" in rows[1][0]
    assert rows[1][1] == "品类探索"
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}", rows[1][2])
    # Task 7：fixture 自然问题（contains_brand=False）→ 否
    assert rows[1][3] == "否"
    assert rows[1][5] == "100.0%"
    assert rows[1][6] == "2"
    assert rows[1][7] == "2"
    assert rows[1][16] == "2"
    assert rows[1][17] == "0"
    assert rows[1][18] == "0"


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
    assert ws["A1"].value == "问题文本"
    # Task 7：插入“是否包含品牌”列后，品牌提及总次数从 G 列移到 H 列
    assert ws["H1"].value == "品牌提及总次数"
    assert ws["D1"].value == "是否包含品牌"
    assert ws["A1"].fill.fgColor.rgb in {"00D9D9D9", "D9D9D9"}
    assert ws["A1"].font.bold is True
    assert ws.freeze_panes == "A2"
    assert "杭州" in str(ws["A2"].value)
    assert ws["B2"].value == "品类探索"
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}", str(ws["C2"].value))
    # 是否包含品牌 = 否（自然问题）
    assert ws["D2"].value == "否"
    assert ws["F2"].value == "100.0%"
    assert ws["A2"].alignment.horizontal == "left"
    assert ws["F2"].alignment.horizontal == "right"


# ---------------------------------------------------------------------------
# Task 7：导出新增“是否包含品牌”列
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


def test_conversation_questions_export_csv_contains_brand_column(
    client, brand_directed_conversation_run
):
    """CSV 新增“是否包含品牌”列：品牌导向行为“是”，自然行为“否”。"""
    project_id = brand_directed_conversation_run["project_id"]
    response = client.get(
        f"/api/geo-monitoring/projects/{project_id}/conversation-questions/export",
    )
    assert response.status_code == 200
    rows = _decode_csv(response.content)
    headers = rows[0]
    # 列在第 4 位（索引 3），位于“对话时间”之后、“有效答案数”之前
    assert headers[3] == "是否包含品牌"
    assert headers[4] == "有效答案数"

    # 构造 prompt_text -> row 映射
    rows_by_text = {row[0]: row for row in rows[1:]}

    brand_row = rows_by_text["目标品牌最新推出的产品怎么样？"]
    organic_row = rows_by_text["文旅行业有哪些品牌？"]

    # 品牌导向：是否包含品牌=是，自然指标单元格为空
    assert brand_row[3] == "是"
    assert brand_row[headers.index("可见度")] == ""
    assert brand_row[headers.index("平均排名")] in ("", "None", None)
    assert brand_row[headers.index("Top1率")] == ""
    assert brand_row[headers.index("Top3率")] == ""
    assert brand_row[headers.index("Top10率")] == ""
    assert brand_row[headers.index("SOV")] == ""
    # 有效答案数与情感列保留
    assert brand_row[headers.index("有效答案数")] == "2"
    assert brand_row[headers.index("正向提及答案数")] == "2"

    # 自然问题：是否包含品牌=否，可见度有值
    assert organic_row[3] == "否"
    assert organic_row[headers.index("可见度")] == "100.0%"


def test_conversation_questions_export_xlsx_contains_brand_column(
    client, brand_directed_conversation_run
):
    """XLSX 同步新增列，列样式与表头一致。"""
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
    # D 列即第 4 列，存放“是否包含品牌”
    assert ws["D1"].value == "是否包含品牌"
    # 表头居中
    assert ws["D1"].alignment.horizontal == "center"
    # 数据单元格左对齐（"是否包含品牌" 在 _LEFT_ALIGN_HEADERS 中）
    assert ws["D2"].alignment.horizontal == "left"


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

    def fake_list(*_args, **kwargs):
        page = kwargs["page"]
        calls.append(page)
        if page == 1:
            return {
                "total": 3,
                "items": [
                    {
                        "prompt_id": 1,
                        "prompt_text": "问题1",
                        "prompt_type": "generic",
                        "run_id": 9,
                        "contains_brand": False,
                        "valid_answer_count": 1,
                        "visibility_rate": "1.0000",
                        "mention_count": 1,
                        "brand_mention_total_count": 1,
                        "average_rank": None,
                        "top1_rate": None,
                        "top3_rate": None,
                        "top10_rate": None,
                        "share_of_voice": None,
                        "positive_rate": None,
                        "neutral_rate": None,
                        "negative_rate": None,
                        "sentiment": {"positive": 1, "neutral": 0, "negative": 0},
                    },
                    {
                        "prompt_id": 2,
                        "prompt_text": "问题2",
                        "prompt_type": "generic",
                        "run_id": 9,
                        "contains_brand": False,
                        "valid_answer_count": 1,
                        "visibility_rate": "1.0000",
                        "mention_count": 1,
                        "brand_mention_total_count": 1,
                        "average_rank": None,
                        "top1_rate": None,
                        "top3_rate": None,
                        "top10_rate": None,
                        "share_of_voice": None,
                        "positive_rate": None,
                        "neutral_rate": None,
                        "negative_rate": None,
                        "sentiment": {"positive": 0, "neutral": 1, "negative": 0},
                    },
                ],
            }
        return {
            "total": 3,
            "items": [
                {
                    "prompt_id": 3,
                    "prompt_text": "问题3",
                    "prompt_type": "generic",
                    "run_id": 9,
                    "contains_brand": False,
                    "valid_answer_count": 1,
                    "visibility_rate": "1.0000",
                    "mention_count": 1,
                    "brand_mention_total_count": 1,
                    "average_rank": None,
                    "top1_rate": None,
                    "top3_rate": None,
                    "top10_rate": None,
                    "share_of_voice": None,
                    "positive_rate": None,
                    "neutral_rate": None,
                    "negative_rate": None,
                    "sentiment": {"positive": 0, "neutral": 0, "negative": 1},
                }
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
    assert headers[0] == "问题文本"
    assert [row[0] for row in rows] == ["问题1", "问题2", "问题3"]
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
