"""品牌知识库 API 契约：鉴权、前缀、任务列表投影与跨租户隐藏。"""

from __future__ import annotations

import pytest


def test_geo_generate_route_requires_auth(auth_enabled_client):
    response = auth_enabled_client.get(
        "/api/geo-generate/projects/1/kb-tasks"
    )
    assert response.status_code == 401
    assert response.json()["code"] == 401


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("get", "/api/geo-generate/projects/1/optimization-issues"),
        ("get", "/api/geo-generate/projects/1/articles"),
        ("get", "/api/geo-generate/projects/1/articles/1"),
        ("put", "/api/geo-generate/projects/1/articles/1"),
    ],
)
def test_article_workbench_routes_require_auth(
    auth_enabled_client, method, path
):
    """生成文章工作台 4 接口挂载于 /api/geo-generate 且受鉴权保护。"""
    kwargs = {}
    if method == "put":
        kwargs["json"] = {"title": "t", "content_markdown": "# body"}
    response = getattr(auth_enabled_client, method)(path, **kwargs)
    assert response.status_code == 401
    assert response.json()["code"] == 401


def test_article_workbench_routes_mounted_in_openapi(client):
    paths = client.get("/openapi.json").json()["paths"]
    assert "/api/geo-generate/projects/{project_id}/optimization-issues" in paths
    assert "/api/geo-generate/projects/{project_id}/articles" in paths
    assert (
        "/api/geo-generate/projects/{project_id}/articles/{article_id}" in paths
    )
    article_path = paths[
        "/api/geo-generate/projects/{project_id}/articles/{article_id}"
    ]
    assert "get" in article_path
    assert "put" in article_path


def test_kb_task_list_omits_input_snapshot_fields(client, db, sample_kb_task):
    body = client.get(
        f"/api/geo-generate/projects/{sample_kb_task.project_id}/kb-tasks"
    ).json()
    item = body["data"]["items"][0]
    assert "source_material_ids" not in item
    assert "input_hash" not in item


def material_detail_path(resources: dict) -> str:
    return (
        f"/api/geo-generate/projects/{resources['project_id']}"
        f"/brand-kb/materials/{resources['material_id']}"
    )


def material_delete_path(resources: dict) -> str:
    return material_detail_path(resources)


def task_detail_path(resources: dict) -> str:
    return (
        f"/api/geo-generate/projects/{resources['project_id']}"
        f"/kb-tasks/{resources['task_id']}"
    )


def image_delete_path(resources: dict) -> str:
    return (
        f"/api/geo-generate/projects/{resources['project_id']}"
        "/brand-kb/images/delete"
    )


def image_delete_body(resources: dict) -> dict:
    return {
        "brand_id": resources["brand_id"],
        "image_ids": [resources["image_id"]],
    }


def competitor_update_path(resources: dict) -> str:
    return (
        f"/api/geo-generate/projects/{resources['project_id']}"
        f"/competitors/{resources['competitor_brand_id']}"
    )


def competitor_update_body(resources: dict) -> dict:
    return {
        "brand_name": "竞品品牌A",
        "url": "https://competitor-a.test",
    }


@pytest.mark.parametrize(
    ("method", "path_factory", "json_factory"),
    [
        ("get", material_detail_path, None),
        ("delete", material_delete_path, None),
        ("get", task_detail_path, None),
        # 真实契约：POST /brand-kb/images/delete + brand_id/image_ids
        ("post", image_delete_path, image_delete_body),
        ("put", competitor_update_path, competitor_update_body),
    ],
)
def test_cross_tenant_resource_is_hidden(
    tenant_b_client, tenant_a_resources, method, path_factory, json_factory
):
    kwargs = {}
    if json_factory is not None:
        kwargs["json"] = json_factory(tenant_a_resources)
    response = getattr(tenant_b_client, method)(
        path_factory(tenant_a_resources), **kwargs
    )
    assert response.json()["code"] == 40400
