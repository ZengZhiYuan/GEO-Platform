"""分析范围筛选项接口测试。"""

from __future__ import annotations

from typing import Any

from app.geo_monitoring.models import (
    CoreKeyword,
    MonitorProject,
    Prompt,
    PromptSet,
)


def _seed_filter_options_project(db) -> dict[str, Any]:
    project = MonitorProject(project_name="筛选项测试", status="active")
    db.add(project)
    db.flush()
    kw_a = CoreKeyword(project_id=project.id, keyword="杭州景点", sort_order=1)
    kw_b = CoreKeyword(project_id=project.id, keyword="亲子游", sort_order=2)
    db.add_all([kw_a, kw_b])
    db.flush()
    prompt_set = PromptSet(
        project_id=project.id,
        set_name="active",
        version_no="v1",
        status="active",
    )
    db.add(prompt_set)
    db.flush()
    prompt_rec = Prompt(
        prompt_set_id=prompt_set.id,
        prompt_code="r1",
        prompt_text="杭州最值得去的景点？",
        prompt_type="recommendation",
        core_keyword_id=kw_a.id,
        enabled=True,
    )
    prompt_rec_b = Prompt(
        prompt_set_id=prompt_set.id,
        prompt_code="r2",
        prompt_text="杭州亲子游怎么玩？",
        prompt_type="category_recommendation",
        core_keyword_id=kw_b.id,
        enabled=True,
    )
    prompt_sent = Prompt(
        prompt_set_id=prompt_set.id,
        prompt_code="s1",
        prompt_text="宋城口碑如何？",
        prompt_type="brand_sentiment",
        core_keyword_id=kw_b.id,
        enabled=True,
    )
    db.add_all([prompt_rec, prompt_rec_b, prompt_sent])
    db.commit()
    return {
        "project_id": project.id,
        "kw_a_id": kw_a.id,
        "kw_b_id": kw_b.id,
        "prompt_rec_id": prompt_rec.id,
        "prompt_rec_b_id": prompt_rec_b.id,
        "prompt_sent_id": prompt_sent.id,
    }


def test_analysis_filter_options_by_prompt_type(client, session_factory):
    with session_factory() as db:
        seeded = _seed_filter_options_project(db)

    body = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/analysis-filter-options",
        params={"prompt_type": "category_recommendation"},
    ).json()
    assert body["code"] == 0
    data = body["data"]
    assert {item["id"] for item in data["core_keywords"]} == {
        seeded["kw_a_id"],
        seeded["kw_b_id"],
    }
    assert {item["keyword"] for item in data["core_keywords"]} == {"杭州景点", "亲子游"}
    assert {item["id"] for item in data["prompts"]} == {
        seeded["prompt_rec_id"],
        seeded["prompt_rec_b_id"],
    }
    assert all("prompt_text" in item for item in data["prompts"])


def test_analysis_filter_options_by_core_keyword_ids(client, session_factory):
    with session_factory() as db:
        seeded = _seed_filter_options_project(db)

    body = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/analysis-filter-options",
        params={"core_keyword_ids": [seeded["kw_b_id"]]},
    ).json()
    assert body["code"] == 0
    data = body["data"]
    assert data["core_keywords"] == [{"id": seeded["kw_b_id"], "keyword": "亲子游"}]
    assert {item["id"] for item in data["prompts"]} == {
        seeded["prompt_rec_b_id"],
        seeded["prompt_sent_id"],
    }


def test_analysis_filter_options_combined_and_unknown_type(client, session_factory):
    with session_factory() as db:
        seeded = _seed_filter_options_project(db)

    combined = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/analysis-filter-options",
        params={
            "prompt_type": "category_recommendation",
            "core_keyword_ids": [seeded["kw_a_id"]],
        },
    ).json()
    assert combined["code"] == 0
    assert combined["data"]["core_keywords"] == [
        {"id": seeded["kw_a_id"], "keyword": "杭州景点"}
    ]
    assert combined["data"]["prompts"] == [
        {"id": seeded["prompt_rec_id"], "prompt_text": "杭州最值得去的景点？"}
    ]

    unknown = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/analysis-filter-options",
        params={"prompt_type": "not_a_real_intent"},
    ).json()
    assert unknown["code"] == 0
    assert unknown["data"] == {"core_keywords": [], "prompts": []}

    foreign_kw = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/analysis-filter-options",
        params={"core_keyword_ids": [9_999_999]},
    ).json()
    assert foreign_kw["code"] == 0
    assert foreign_kw["data"] == {"core_keywords": [], "prompts": []}


def test_analysis_filter_options_without_filters_returns_all(client, session_factory):
    with session_factory() as db:
        seeded = _seed_filter_options_project(db)

    body = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/analysis-filter-options",
    ).json()
    assert body["code"] == 0
    assert {item["id"] for item in body["data"]["prompts"]} == {
        seeded["prompt_rec_id"],
        seeded["prompt_rec_b_id"],
        seeded["prompt_sent_id"],
    }


def test_resolve_filtered_prompt_ids_scopes_to_project(session_factory):
    from app.geo_monitoring.services.prompt_taxonomy_filter import (
        normalize_id_list,
        resolve_filtered_prompt_ids,
    )

    with session_factory() as db:
        seeded = _seed_filter_options_project(db)
        other = MonitorProject(project_name="其他项目", status="active")
        db.add(other)
        db.flush()
        other_kw = CoreKeyword(project_id=other.id, keyword="别的", sort_order=1)
        db.add(other_kw)
        db.flush()
        other_set = PromptSet(
            project_id=other.id,
            set_name="other",
            version_no="v1",
            status="active",
        )
        db.add(other_set)
        db.flush()
        other_prompt = Prompt(
            prompt_set_id=other_set.id,
            prompt_code="x",
            prompt_text="跨项目问题",
            prompt_type="recommendation",
            core_keyword_id=other_kw.id,
            enabled=True,
        )
        db.add(other_prompt)
        db.commit()
        other_id = other_prompt.id
        own_id = seeded["prompt_rec_id"]
        project_id = seeded["project_id"]

        assert normalize_id_list([]) is None
        assert normalize_id_list([0, -1]) is None
        assert resolve_filtered_prompt_ids(db, project_id, prompt_ids=None) is None
        # HTTP 空数组应先 normalize 再 resolve，得到不过滤
        assert (
            resolve_filtered_prompt_ids(
                db, project_id, prompt_ids=normalize_id_list([])
            )
            is None
        )
        # 已解析的空范围必须保持 []，禁止二次 resolve 回退全量
        assert resolve_filtered_prompt_ids(db, project_id, prompt_ids=[]) == []
        assert resolve_filtered_prompt_ids(
            db, project_id, prompt_ids=[own_id, other_id]
        ) == [own_id]
        assert (
            resolve_filtered_prompt_ids(db, project_id, prompt_ids=[other_id]) == []
        )
