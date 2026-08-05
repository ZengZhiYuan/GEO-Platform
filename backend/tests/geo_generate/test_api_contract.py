"""品牌知识库 API 契约：鉴权、前缀与任务列表投影。"""


def test_geo_generate_route_requires_auth(auth_enabled_client):
    response = auth_enabled_client.get(
        "/api/geo-generate/projects/1/kb-tasks"
    )
    assert response.status_code == 401
    assert response.json()["code"] == 401


def test_kb_task_list_omits_input_snapshot_fields(client, db, sample_kb_task):
    body = client.get(
        f"/api/geo-generate/projects/{sample_kb_task.project_id}/kb-tasks"
    ).json()
    item = body["data"]["items"][0]
    assert "source_material_ids" not in item
    assert "input_hash" not in item
