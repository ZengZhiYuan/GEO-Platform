"""分析范围筛选项接口测试：整树 intents → core_keywords → prompts。"""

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
    # recommendation 与 category_recommendation 同属「品类推荐」意图
    prompt_rec = Prompt(
        prompt_set_id=prompt_set.id,
        prompt_code="r1",
        prompt_text="杭州最值得去的景点？",
        prompt_type="recommendation",
        core_keyword_id=kw_a.id,
        enabled=True,
        sort_order=1,
    )
    prompt_rec_b = Prompt(
        prompt_set_id=prompt_set.id,
        prompt_code="r2",
        prompt_text="杭州亲子游怎么玩？",
        prompt_type="category_recommendation",
        core_keyword_id=kw_b.id,
        enabled=True,
        sort_order=2,
    )
    prompt_sent = Prompt(
        prompt_set_id=prompt_set.id,
        prompt_code="s1",
        prompt_text="宋城口碑如何？",
        prompt_type="brand_sentiment",
        core_keyword_id=kw_b.id,
        enabled=True,
        sort_order=3,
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


def test_analysis_filter_options_returns_nested_intent_tree(client, session_factory):
    """一次返回创建项目时的意图→核心词→问题整树，供前端本地联动。"""
    with session_factory() as db:
        seeded = _seed_filter_options_project(db)

    body = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/analysis-filter-options",
    ).json()
    assert body["code"] == 0
    data = body["data"]
    assert "intents" in data
    assert "core_keywords" not in data
    assert "prompts" not in data

    by_type = {item["prompt_type"]: item for item in data["intents"]}
    assert set(by_type) == {"brand_sentiment", "category_recommendation"}

    category = by_type["category_recommendation"]
    assert category["prompt_type_label"] == "品类推荐"
    assert [kw["id"] for kw in category["core_keywords"]] == [
        seeded["kw_a_id"],
        seeded["kw_b_id"],
    ]
    assert category["core_keywords"][0] == {
        "id": seeded["kw_a_id"],
        "keyword": "杭州景点",
        "prompts": [
            {
                "id": seeded["prompt_rec_id"],
                "prompt_text": "杭州最值得去的景点？",
            }
        ],
    }
    assert category["core_keywords"][1]["keyword"] == "亲子游"
    assert category["core_keywords"][1]["prompts"] == [
        {
            "id": seeded["prompt_rec_b_id"],
            "prompt_text": "杭州亲子游怎么玩？",
        }
    ]

    sentiment = by_type["brand_sentiment"]
    assert sentiment["prompt_type_label"] == "品牌情绪"
    assert sentiment["core_keywords"] == [
        {
            "id": seeded["kw_b_id"],
            "keyword": "亲子游",
            "prompts": [
                {
                    "id": seeded["prompt_sent_id"],
                    "prompt_text": "宋城口碑如何？",
                }
            ],
        }
    ]


def test_analysis_filter_options_ignores_legacy_filter_query_params(
    client, session_factory
):
    """不再按 prompt_type / core_keyword_ids 服务端过滤；传了也返回整树。"""
    with session_factory() as db:
        seeded = _seed_filter_options_project(db)

    body = client.get(
        f"/api/geo-monitoring/projects/{seeded['project_id']}/analysis-filter-options",
        params={
            "prompt_type": "brand_sentiment",
            "core_keyword_ids": [seeded["kw_a_id"]],
        },
    ).json()
    assert body["code"] == 0
    types = {item["prompt_type"] for item in body["data"]["intents"]}
    assert types == {"brand_sentiment", "category_recommendation"}


def test_analysis_filter_options_empty_project(client, session_factory):
    with session_factory() as db:
        project = MonitorProject(project_name="空项目", status="active")
        db.add(project)
        db.commit()
        project_id = project.id

    body = client.get(
        f"/api/geo-monitoring/projects/{project_id}/analysis-filter-options",
    ).json()
    assert body["code"] == 0
    assert body["data"] == {"intents": []}


def test_analysis_filter_options_excludes_disabled_and_orphans_null_keyword(
    client, session_factory
):
    """禁用问题不进树；无核心词 / 已删核心词挂 id=null 节点。"""
    with session_factory() as db:
        project = MonitorProject(project_name="边界筛选项", status="active")
        db.add(project)
        db.flush()
        kw = CoreKeyword(project_id=project.id, keyword="有效核心词", sort_order=1)
        deleted_kw = CoreKeyword(
            project_id=project.id,
            keyword="已删核心词",
            sort_order=2,
            is_deleted=True,
        )
        db.add_all([kw, deleted_kw])
        db.flush()
        prompt_set = PromptSet(
            project_id=project.id,
            set_name="active",
            version_no="v1",
            status="active",
        )
        db.add(prompt_set)
        db.flush()
        enabled = Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code="ok",
            prompt_text="有效问题",
            prompt_type="brand_sentiment",
            core_keyword_id=kw.id,
            enabled=True,
        )
        disabled = Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code="off",
            prompt_text="禁用问题",
            prompt_type="brand_sentiment",
            core_keyword_id=kw.id,
            enabled=False,
        )
        orphan = Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code="orphan",
            prompt_text="无核心词问题",
            prompt_type="brand_sentiment",
            core_keyword_id=None,
            enabled=True,
        )
        dangling = Prompt(
            prompt_set_id=prompt_set.id,
            prompt_code="dangling",
            prompt_text="核心词已删问题",
            prompt_type="brand_sentiment",
            core_keyword_id=deleted_kw.id,
            enabled=True,
        )
        db.add_all([enabled, disabled, orphan, dangling])
        db.commit()
        project_id = project.id
        enabled_id = enabled.id
        orphan_id = orphan.id
        dangling_id = dangling.id
        kw_id = kw.id

    body = client.get(
        f"/api/geo-monitoring/projects/{project_id}/analysis-filter-options",
    ).json()
    assert body["code"] == 0
    intents = body["data"]["intents"]
    assert len(intents) == 1
    assert intents[0]["prompt_type"] == "brand_sentiment"
    keywords = intents[0]["core_keywords"]
    by_id = {item["id"]: item for item in keywords}
    assert set(by_id) == {kw_id, None}
    assert [p["id"] for p in by_id[kw_id]["prompts"]] == [enabled_id]
    assert {p["id"] for p in by_id[None]["prompts"]} == {orphan_id, dangling_id}
    assert by_id[None]["keyword"] is None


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
        assert (
            resolve_filtered_prompt_ids(
                db, project_id, prompt_ids=normalize_id_list([])
            )
            is None
        )
        assert resolve_filtered_prompt_ids(db, project_id, prompt_ids=[]) == []
        assert resolve_filtered_prompt_ids(
            db, project_id, prompt_ids=[own_id, other_id]
        ) == [own_id]
        assert (
            resolve_filtered_prompt_ids(db, project_id, prompt_ids=[other_id]) == []
        )
