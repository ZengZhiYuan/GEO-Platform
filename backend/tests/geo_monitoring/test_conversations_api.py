"""Task P0-3：AI 对话记录问题聚合接口测试。"""

from __future__ import annotations

import csv
import io


# ---------------------------------------------------------------------------
# Task 16: Conversations API → eligible Observation (all_valid scope)
# ---------------------------------------------------------------------------

from sqlalchemy import event as _event_t16c

from tests.geo_monitoring._task16_observation_seeds import (
    seed_observation_conversation_project as _seed_t16_conv,
    shutdown_id_generator as _shutdown_t16_conv,
)


def _get_conversation_rows(client, project_id, **params):
    body = client.get(
        f"/api/geo-monitoring/projects/{project_id}/conversation-questions",
        params=params or None,
    ).json()
    assert body["code"] == 0, body
    return body["data"]


def test_conversations_match_all_valid_scope(client, session_factory):
    seeded = _seed_t16_conv(session_factory)
    try:
        data = _get_conversation_rows(
            client,
            seeded["project_id"],
            prompt_ids=[seeded["prompt_a_id"], seeded["prompt_b_id"]],
            page_size=50,
        )
        assert {row["answer_id"] for row in data["items"]} == set(
            seeded["all_valid_observation_ids"]
        )
        assert seeded["running_observation_id"] not in {
            row["answer_id"] for row in data["items"]
        }
        assert seeded["invalid_observation_id"] not in {
            row["answer_id"] for row in data["items"]
        }
    finally:
        _shutdown_t16_conv()


def test_conversations_running_answers_invisible(client, session_factory):
    seeded = _seed_t16_conv(session_factory)
    try:
        body = client.get(
            f"/api/geo-monitoring/projects/{seeded['project_id']}/conversation-questions",
            params={"run_id": seeded["running_run_id"]},
        ).json()
        # 显式运行中 Run → RUN_NOT_READY，不得泄露 Observation
        assert body["code"] == 40910
        assert "未就绪" in body["message"]
    finally:
        _shutdown_t16_conv()


def test_conversations_explicit_unready_run_rejected(client, session_factory):
    seeded = _seed_t16_conv(session_factory, with_running=False, with_invalid=False)
    try:
        body = client.get(
            f"/api/geo-monitoring/projects/{seeded['project_id']}/conversation-questions",
            params={"run_id": seeded["unready_run_id"]},
        ).json()
        assert body["code"] == 40910
        assert "未就绪" in body["message"]
    finally:
        _shutdown_t16_conv()


def test_conversation_answers_detail_loads_observation_children(
    client, session_factory
):
    seeded = _seed_t16_conv(session_factory, with_running=False, with_invalid=False)
    try:
        body = client.get(
            f"/api/geo-monitoring/projects/{seeded['project_id']}/"
            f"conversation-questions/{seeded['prompt_a_id']}/answers",
            params={"run_id": seeded["run_id"]},
        ).json()
        assert body["code"] == 0, body
        data = body["data"]
        assert data["total"] == 2
        for item in data["items"]:
            assert item["answer_id"] in seeded["all_valid_observation_ids"]
            assert item["page_screenshot_url"]
            assert item["reasoning_summary"]
            assert item["search_keywords"]
            assert any(c.get("is_citation") is True for c in item["citations"])
            assert any(c.get("is_citation") is False for c in item["citations"])
            assert item["brand_results"]
            assert item["brand_results"][0]["rank"] == 1
    finally:
        _shutdown_t16_conv()


def test_conversation_questions_observation_pagination(client, session_factory):
    seeded = _seed_t16_conv(session_factory, with_running=False, with_invalid=False)
    try:
        page1 = _get_conversation_rows(
            client, seeded["project_id"], run_id=seeded["run_id"], page=1, page_size=2
        )
        page2 = _get_conversation_rows(
            client, seeded["project_id"], run_id=seeded["run_id"], page=2, page_size=2
        )
        assert page1["total"] == 4
        assert len(page1["items"]) == 2
        assert len(page2["items"]) == 2
        ids = [row["answer_id"] for row in page1["items"] + page2["items"]]
        assert len(ids) == len(set(ids))
        assert set(ids) == set(seeded["all_valid_observation_ids"])
    finally:
        _shutdown_t16_conv()


def test_conversation_detail_batch_query_count(client, session_factory):
    seeded = _seed_t16_conv(session_factory, with_running=False, with_invalid=False)
    try:
        engine = session_factory.kw["bind"]
        statements: list[str] = []

        def _before(conn, cursor, statement, parameters, context, executemany):
            if statement.lstrip().upper().startswith("SELECT"):
                statements.append(statement)

        _event_t16c.listen(engine, "before_cursor_execute", _before)
        try:
            body = client.get(
                f"/api/geo-monitoring/projects/{seeded['project_id']}/"
                f"conversation-questions/{seeded['prompt_a_id']}/answers",
                params={"run_id": seeded["run_id"]},
            ).json()
        finally:
            _event_t16c.remove(engine, "before_cursor_execute", _before)

        assert body["code"] == 0, body
        assert len(statements) <= 24, f"too many SELECTs: {len(statements)}"
        assert len(statements) >= 3
    finally:
        _shutdown_t16_conv()


def test_conversation_observation_filter_combo(client, session_factory):
    """keyword + platform_codes + prompt_ids against Observation seeds."""
    seeded = _seed_t16_conv(session_factory, with_running=False, with_invalid=False)
    try:
        keyword_only = _get_conversation_rows(
            client,
            seeded["project_id"],
            keyword="杭州",
            page_size=50,
        )
        assert keyword_only["total"] == 2
        assert {row["prompt_id"] for row in keyword_only["items"]} == {
            seeded["prompt_b_id"]
        }

        platform_only = _get_conversation_rows(
            client,
            seeded["project_id"],
            platform_codes=["qwen"],
            page_size=50,
        )
        assert platform_only["total"] == 2
        assert {row["platform_code"] for row in platform_only["items"]} == {"qwen"}

        combo = _get_conversation_rows(
            client,
            seeded["project_id"],
            keyword="杭州",
            platform_codes=["qwen"],
            prompt_ids=[seeded["prompt_b_id"]],
            page_size=50,
        )
        assert combo["total"] == 1
        assert combo["items"][0]["prompt_id"] == seeded["prompt_b_id"]
        assert combo["items"][0]["platform_code"] == "qwen"
        assert combo["items"][0]["answer_id"] in seeded["all_valid_observation_ids"]
    finally:
        _shutdown_t16_conv()


def test_conversation_observation_period_data_scope_and_export(
    client, session_factory
):
    """Period list exposes data_scope; export matches in-window Observation rows."""
    from tests.geo_monitoring._task16_observation_seeds import (
        seed_observation_period_project as _seed_t16_period,
    )

    seeded = _seed_t16_period(session_factory)
    try:
        period_params = {
            "start_at": "2026-07-01T00:00:00",
            "end_at": "2026-07-02T23:59:59",
        }
        body = client.get(
            f"/api/geo-monitoring/projects/{seeded['project_id']}/conversation-questions",
            params=period_params,
        ).json()
        assert body["code"] == 0, body
        data = body["data"]
        assert data["data_scope"]["mode"] == "compatible_cohort"
        assert set(data["data_scope"]["run_ids"]) == {
            seeded["run1_id"],
            seeded["run2_id"],
        }
        assert seeded["out_run_id"] not in data["data_scope"]["run_ids"]
        assert data["total"] == 2
        assert {item["run_id"] for item in data["items"]} == {
            seeded["run1_id"],
            seeded["run2_id"],
        }
        assert {item["answer_id"] for item in data["items"]} == {
            seeded["run1_observation_id"],
            seeded["run2_observation_id"],
        }

        export = client.get(
            f"/api/geo-monitoring/projects/{seeded['project_id']}/"
            "conversation-questions/export",
            params={**period_params, "format": "csv"},
        )
        assert export.status_code == 200
        text = export.content.decode("utf-8-sig")
        assert "data_scope" not in text
        rows = list(csv.reader(io.StringIO(text)))
        assert rows[0][0] == "AI平台"
        assert len(rows) == 3
        assert all(row[4] for row in rows[1:])
    finally:
        _shutdown_t16_conv()


def test_conversation_observation_default_uses_latest_eligible_run(
    client, session_factory
):
    from tests.geo_monitoring._task16_observation_seeds import (
        seed_observation_period_project as _seed_t16_period,
    )

    seeded = _seed_t16_period(session_factory)
    try:
        data = _get_conversation_rows(
            client, seeded["project_id"], page_size=50
        )

        assert data["run_id"] == seeded["run2_id"]
        assert data["data_scope"]["mode"] == "latest_run"
        assert data["data_scope"]["run_ids"] == [seeded["run2_id"]]
        assert data["total"] == 1
        assert [row["answer_id"] for row in data["items"]] == [
            seeded["run2_observation_id"]
        ]
        assert seeded["run1_observation_id"] not in {
            row["answer_id"] for row in data["items"]
        }
    finally:
        _shutdown_t16_conv()


def test_conversation_observation_default_skips_ineligible_latest_run(
    client, session_factory
):
    """最新 Run 运行中 / 完整性失败时被跳过，默认返回最近合格 Run。"""
    seeded = _seed_t16_conv(session_factory)
    try:
        data = _get_conversation_rows(
            client, seeded["project_id"], page_size=50
        )

        assert data["run_id"] == seeded["run_id"]
        assert data["data_scope"]["mode"] == "latest_run"
        assert data["data_scope"]["run_ids"] == [seeded["run_id"]]
        assert data["total"] == 4
        assert {row["answer_id"] for row in data["items"]} == set(
            seeded["all_valid_observation_ids"]
        )
        assert seeded["running_observation_id"] not in {
            row["answer_id"] for row in data["items"]
        }
        assert seeded["invalid_observation_id"] not in {
            row["answer_id"] for row in data["items"]
        }
    finally:
        _shutdown_t16_conv()


def test_conversation_observation_default_empty_when_no_eligible_run(
    client, session_factory
):
    """无任何合格 Run：空 latest_run scope，不回退到历史脏数据。"""
    from tests.geo_monitoring._task16_observation_seeds import (
        seed_observation_no_eligible_project as _seed_t16_no_eligible,
    )

    seeded = _seed_t16_no_eligible(session_factory)
    try:
        data = _get_conversation_rows(
            client, seeded["project_id"], page_size=50
        )

        assert data["run_id"] is None
        assert data["data_scope"]["mode"] == "latest_run"
        assert data["data_scope"]["run_ids"] == []
        assert data["items"] == []
        assert data["total"] == 0
        # 唯一 Run 因完整性未通过被排除，而非缺失
        assert data["data_scope"]["excluded_integrity_failed_run_count"] == 1
    finally:
        _shutdown_t16_conv()


def test_conversation_observation_single_run_filters_collected_at(
    client, session_factory
):
    from tests.geo_monitoring._task16_observation_seeds import (
        seed_observation_period_project as _seed_t16_period,
    )

    seeded = _seed_t16_period(session_factory)
    try:
        data = _get_conversation_rows(
            client,
            seeded["project_id"],
            run_id=seeded["run1_id"],
            start_at="2026-07-01T00:00:00",
            end_at="2026-07-02T23:59:59",
            page_size=50,
        )

        assert data["run_id"] == seeded["run1_id"]
        assert data["data_scope"]["mode"] == "single_run"
        assert data["data_scope"]["run_ids"] == [seeded["run1_id"]]
        assert data["items"] == []
        assert data["total"] == 0
    finally:
        _shutdown_t16_conv()


def test_conversation_observation_empty_period_does_not_fall_back(
    client, session_factory
):
    from tests.geo_monitoring._task16_observation_seeds import (
        seed_observation_period_project as _seed_t16_period,
    )

    seeded = _seed_t16_period(session_factory)
    try:
        data = _get_conversation_rows(
            client,
            seeded["project_id"],
            start_at="2026-08-01T00:00:00",
            end_at="2026-08-31T23:59:59",
            page_size=50,
        )

        assert data["run_id"] is None
        assert data["data_scope"]["mode"] == "compatible_cohort"
        assert data["data_scope"]["run_ids"] == []
        assert data["items"] == []
        assert data["total"] == 0
    finally:
        _shutdown_t16_conv()


def test_conversation_observation_contains_brand_envelope(client, session_factory):
    """Detail envelope contains_brand from Observation snapshot; items omit field."""
    seeded = _seed_t16_conv(session_factory, with_running=False, with_invalid=False)
    try:
        brand = client.get(
            f"/api/geo-monitoring/projects/{seeded['project_id']}/"
            f"conversation-questions/{seeded['prompt_b_id']}/answers",
            params={"run_id": seeded["run_id"]},
        ).json()
        assert brand["code"] == 0, brand
        assert brand["data"]["contains_brand"] is True
        for item in brand["data"]["items"]:
            assert "contains_brand" not in item
            assert item["brand_results"]
            assert item["brand_results"][0]["rank"] == 1

        organic = client.get(
            f"/api/geo-monitoring/projects/{seeded['project_id']}/"
            f"conversation-questions/{seeded['prompt_a_id']}/answers",
            params={"run_id": seeded["run_id"]},
        ).json()
        assert organic["code"] == 0, organic
        assert organic["data"]["contains_brand"] is False
        for item in organic["data"]["items"]:
            assert "contains_brand" not in item
    finally:
        _shutdown_t16_conv()


def test_conversation_observation_brand_identity_provider_only(
    client, session_factory
):
    """Configured brand → brand_id; provider_only → brand_identity_id only."""
    seeded = _seed_t16_conv(
        session_factory,
        with_running=False,
        with_invalid=False,
        with_provider_only=True,
    )
    try:
        obs_id = seeded["detail_observation_id"]
        answer = client.get(f"/api/geo-monitoring/answers/{obs_id}").json()
        assert answer["code"] == 0, answer
        results = answer["data"]["brand_results"]
        configured = next(
            row for row in results if row.get("brand_id") == seeded["target_brand_id"]
        )
        assert configured["brand_identity_id"] is None
        provider = next(
            row
            for row in results
            if row.get("brand_identity_id") == seeded["provider_brand_identity_id"]
        )
        assert provider["brand_id"] is None
        assert 100_000_000_000 <= provider["brand_identity_id"] <= 999_999_999_999

        conv = client.get(
            f"/api/geo-monitoring/projects/{seeded['project_id']}/"
            f"conversation-questions/{seeded['prompt_a_id']}/answers",
            params={
                "run_id": seeded["run_id"],
                "platform_codes": ["qwen"],
            },
        ).json()
        assert conv["code"] == 0, conv
        detail = next(
            item for item in conv["data"]["items"] if item["answer_id"] == obs_id
        )
        conv_by_name = {row["brand_name"]: row for row in detail["brand_results"]}
        assert conv_by_name["杭州宋城"]["brand_id"] == seeded["target_brand_id"]
        assert conv_by_name["杭州宋城"]["brand_identity_id"] is None
        assert conv_by_name["未知乐园"]["brand_id"] is None
        assert (
            conv_by_name["未知乐园"]["brand_identity_id"]
            == seeded["provider_brand_identity_id"]
        )
    finally:
        _shutdown_t16_conv()
