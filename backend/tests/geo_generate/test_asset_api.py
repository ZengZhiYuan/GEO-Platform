"""图片分组与统一图片 API：归属、fileList 整批原子、删除全有或全无。"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from sqlalchemy import func, select

from app.geo_generate.tasks.models import BrandKbTask

from app.geo_generate.assets.models import KbImage, KbImageGroup, KbLink
from app.geo_generate.assets import repo_groups as image_group_repo


@pytest.fixture
def project(db):
    from app.geo_monitoring.models import Brand, MonitorProject

    row = MonitorProject(project_name="图片API项目", status="active", tenant_id=100)
    db.add(row)
    db.flush()
    brand = Brand(
        project_id=row.id,
        brand_name="目标品牌",
        brand_type="target",
        status="active",
        tenant_id=100,
    )
    db.add(brand)
    db.commit()
    db.refresh(row)
    return row


@pytest.fixture
def competitor(db):
    from app.geo_monitoring.models import Brand, MonitorProject

    project = MonitorProject(project_name="竞品图片项目", status="active", tenant_id=100)
    db.add(project)
    db.flush()
    brand = Brand(
        project_id=project.id,
        brand_name="竞品品牌",
        brand_type="competitor",
        status="active",
        tenant_id=100,
    )
    db.add(brand)
    db.commit()
    db.refresh(brand)
    return SimpleNamespace(project_id=project.id, brand_id=brand.id)


@pytest.fixture
def image_group(db, target_brand):
    group = image_group_repo.create_group(
        db,
        project_id=target_brand.project_id,
        name="景区",
        sort_order=10,
    )
    db.commit()
    db.refresh(group)
    return SimpleNamespace(
        project_id=target_brand.project_id,
        brand_id=target_brand.id,
        group_id=group.id,
    )


def test_create_image_requires_valid_brand(client, project):
    response = client.post(
        f"/api/geo-generate/projects/{project.id}/brand-kb/images",
        json={
            "brand_id": 999999,
            "group_id": None,
            "fileList": [{"oss_id": "OSS-1", "file_name": "a.webp"}],
        },
    )
    assert response.json()["code"] == 40400


def test_competitor_image_rejects_group_id(client, competitor):
    response = client.post(
        f"/api/geo-generate/projects/{competitor.project_id}/brand-kb/images",
        json={
            "brand_id": competitor.brand_id,
            "group_id": 1,
            "fileList": [{"oss_id": "OSS-C-1", "file_name": "a.jpg"}],
        },
    )
    # 项目契约：全局参数/规则校验为 HTTP 200 + body code=422（SPEC §14）
    assert response.json()["code"] == 422


def test_create_images_confirm_batch_success(client, db, image_group, fake_oss):
    response = client.post(
        f"/api/geo-generate/projects/{image_group.project_id}/brand-kb/images",
        json={
            "brand_id": image_group.brand_id,
            "group_id": image_group.group_id,
            "fileList": [
                {"oss_id": "OSS-OK-1", "file_name": "a.webp"},
                {"oss_id": "OSS-OK-2", "file_name": "b.webp"},
            ],
        },
    ).json()
    assert response["code"] == 0
    assert len(response["data"]["items"]) == 2
    assert "failed" not in response["data"]
    fake_oss.confirm_batch.assert_called_once()
    fake_oss.confirm.assert_not_called()
    bindings = fake_oss.confirm_batch.call_args.kwargs["bindings"]
    assert len(bindings) == 2


def test_create_images_confirm_batch_failure_rolls_back_all(
    client, db, image_group, fake_oss
):
    fake_oss.confirm_batch.side_effect = RuntimeError("boom")
    response = client.post(
        f"/api/geo-generate/projects/{image_group.project_id}/brand-kb/images",
        json={
            "brand_id": image_group.brand_id,
            "group_id": image_group.group_id,
            "fileList": [
                {"oss_id": "OSS-1", "file_name": "a.webp"},
                {"oss_id": "OSS-2", "file_name": "b.webp"},
            ],
        },
    ).json()
    assert response["code"] == 50220
    assert db.scalar(select(func.count()).select_from(KbImage)) == 0
    fake_oss.confirm.assert_not_called()


def test_create_images_aborts_on_post_confirm_commit_failure(
    client, db, image_group, fake_oss, monkeypatch
):
    """confirm_batch 成功后 commit 失败须返回 50020（不得误报 50220），且整批回滚。"""
    from app.core.exceptions import BusinessException
    from app.geo_generate.assets import service as assets_svc

    def fail_commit(_db, *, biz_id, oss_id):
        raise BusinessException(
            message="OSS 已确认但业务记录保存失败，需要运维对账",
            code=50020,
            status_code=500,
        )

    monkeypatch.setattr(assets_svc, "commit_after_oss_confirm", fail_commit)

    response = client.post(
        f"/api/geo-generate/projects/{image_group.project_id}/brand-kb/images",
        json={
            "brand_id": image_group.brand_id,
            "group_id": image_group.group_id,
            "fileList": [
                {"oss_id": "OSS-ABORT-1", "file_name": "a.webp"},
                {"oss_id": "OSS-ABORT-2", "file_name": "b.webp"},
            ],
        },
    )
    assert response.status_code == 500
    body = response.json()
    assert body["code"] == 50020
    assert body["code"] != 50220
    fake_oss.confirm_batch.assert_called_once()
    fake_oss.confirm.assert_not_called()
    assert db.scalar(select(func.count()).select_from(KbImage)) == 0


def test_image_delete_rejects_more_than_50_ids(client, image_group):
    ids = list(range(1, 52))
    response = client.post(
        f"/api/geo-generate/projects/{image_group.project_id}/brand-kb/images/delete",
        json={"brand_id": image_group.brand_id, "image_ids": ids},
    ).json()
    assert response["code"] == 422


def test_create_images_rejects_existing_project_oss_id(
    client, db, image_group, fake_oss
):
    first = client.post(
        f"/api/geo-generate/projects/{image_group.project_id}/brand-kb/images",
        json={
            "brand_id": image_group.brand_id,
            "group_id": None,
            "fileList": [{"oss_id": "OSS-EXIST-1", "file_name": "a.webp"}],
        },
    ).json()
    assert first["code"] == 0

    body = client.post(
        f"/api/geo-generate/projects/{image_group.project_id}/brand-kb/images",
        json={
            "brand_id": image_group.brand_id,
            "group_id": None,
            "fileList": [{"oss_id": "OSS-EXIST-1", "file_name": "b.webp"}],
        },
    ).json()
    assert body["code"] == 422
    fake_oss.confirm_batch.assert_called_once()
    fake_oss.confirm.assert_not_called()


def test_create_images_rejects_empty_file_list(client, image_group):
    body = client.post(
        f"/api/geo-generate/projects/{image_group.project_id}/brand-kb/images",
        json={
            "brand_id": image_group.brand_id,
            "group_id": image_group.group_id,
            "fileList": [],
        },
    ).json()
    assert body["code"] == 422


def test_create_images_rejects_duplicate_oss_id_in_request(client, image_group):
    body = client.post(
        f"/api/geo-generate/projects/{image_group.project_id}/brand-kb/images",
        json={
            "brand_id": image_group.brand_id,
            "group_id": None,
            "fileList": [
                {"oss_id": "OSS-DUP", "file_name": "a.webp"},
                {"oss_id": "OSS-DUP", "file_name": "b.webp"},
            ],
        },
    ).json()
    assert body["code"] == 422


def test_create_images_rejects_invalid_extension(client, image_group):
    body = client.post(
        f"/api/geo-generate/projects/{image_group.project_id}/brand-kb/images",
        json={
            "brand_id": image_group.brand_id,
            "group_id": None,
            "fileList": [{"oss_id": "OSS-X", "file_name": "a.gif"}],
        },
    ).json()
    assert body["code"] == 422


def test_create_images_invalid_group_id_fails_whole_request(client, image_group):
    """无效 group_id 是请求级归属错误：整请求 40400，不得创建任何图片。"""
    response = client.post(
        f"/api/geo-generate/projects/{image_group.project_id}/brand-kb/images",
        json={
            "brand_id": image_group.brand_id,
            "group_id": 999999,
            "fileList": [{"oss_id": "OSS-G-OK", "file_name": "a.webp"}],
        },
    )
    body = response.json()
    assert body["code"] == 40400
    assert body["data"] is None


def test_create_image_group_stamps_audit_fields(db, project, auth_context):
    """鉴权开启时创建分组写入 tenant_id / created_by / updated_by（SPEC §4.1）。"""
    from app.geo_generate.assets.schemas import ImageGroupCreate
    from app.geo_generate.assets import service as asset_service

    auth_context(tenant_id=100, actor_id=1001)
    row = asset_service.create_image_group(
        db, project.id, ImageGroupCreate(name="审计分组", sort_order=1)
    )
    assert row.tenant_id == 100
    assert row.created_by == 1001
    assert row.updated_by == 1001


def test_create_image_stamps_audit_fields(db, image_group, auth_context):
    """鉴权开启时创建图片写入 tenant_id / created_by / updated_by（SPEC §4.1）。"""
    from unittest.mock import Mock

    from app.geo_generate.assets.schemas import ImageCreate
    from app.geo_generate.assets import service as asset_service

    auth_context(tenant_id=100, actor_id=1001)
    confirmer = Mock()
    confirmer.confirm_batch = Mock()
    result = asset_service.create_images(
        db,
        image_group.project_id,
        ImageCreate(
            brand_id=image_group.brand_id,
            group_id=None,
            fileList=[{"oss_id": "OSS-AUDIT-IMG", "file_name": "a.webp"}],
        ),
        confirmer=confirmer,
    )
    assert len(result["items"]) == 1
    assert "failed" not in result
    confirmer.confirm_batch.assert_called_once()
    confirmer.confirm.assert_not_called()
    row = db.scalar(
        select(KbImage).where(KbImage.oss_id == "OSS-AUDIT-IMG")
    )
    assert row is not None
    assert row.tenant_id == 100
    assert row.created_by == 1001
    assert row.updated_by == 1001


def test_create_target_image_does_not_create_kb_task(
    client, db, image_group, fake_oss
):
    before = db.scalar(select(func.count()).select_from(BrandKbTask)) or 0
    body = client.post(
        f"/api/geo-generate/projects/{image_group.project_id}/brand-kb/images",
        json={
            "brand_id": image_group.brand_id,
            "group_id": image_group.group_id,
            "fileList": [{"oss_id": "OSS-T-1", "file_name": "a.webp"}],
        },
    ).json()
    assert body["code"] == 0
    after = db.scalar(select(func.count()).select_from(BrandKbTask)) or 0
    assert after == before


def test_create_competitor_image_does_not_create_kb_task(
    client, db, competitor, fake_oss
):
    before = db.scalar(select(func.count()).select_from(BrandKbTask)) or 0
    body = client.post(
        f"/api/geo-generate/projects/{competitor.project_id}/brand-kb/images",
        json={
            "brand_id": competitor.brand_id,
            "group_id": None,
            "fileList": [{"oss_id": "OSS-C-OK", "file_name": "c.jpg"}],
        },
    ).json()
    assert body["code"] == 0
    after = db.scalar(select(func.count()).select_from(BrandKbTask)) or 0
    assert after == before


def test_delete_images_all_or_nothing_on_foreign_id(
    client, db, image_group, fake_oss
):
    created = client.post(
        f"/api/geo-generate/projects/{image_group.project_id}/brand-kb/images",
        json={
            "brand_id": image_group.brand_id,
            "group_id": image_group.group_id,
            "fileList": [
                {"oss_id": "OSS-D-1", "file_name": "a.webp"},
                {"oss_id": "OSS-D-2", "file_name": "b.webp"},
            ],
        },
    ).json()
    assert created["code"] == 0
    ids = [item["image_id"] for item in created["data"]["items"]]
    assert len(ids) == 2

    body = client.post(
        f"/api/geo-generate/projects/{image_group.project_id}/brand-kb/images/delete",
        json={"brand_id": image_group.brand_id, "image_ids": [ids[0], 999999]},
    ).json()
    assert body["code"] == 40400
    assert db.scalar(
        select(func.count()).select_from(KbImage).where(KbImage.is_deleted.is_(False))
    ) == 2
    fake_oss.delete_many.assert_not_called()


def test_delete_images_all_or_nothing_on_other_brand_id(
    client, db, image_group, fake_oss
):
    """image_ids 含其他 brand_id 的图片时整批失败且不软删。"""
    from app.geo_monitoring.models import Brand

    other = Brand(
        project_id=image_group.project_id,
        brand_name="同项目竞品",
        brand_type="competitor",
        status="active",
        tenant_id=100,
    )
    db.add(other)
    db.commit()
    db.refresh(other)

    own = client.post(
        f"/api/geo-generate/projects/{image_group.project_id}/brand-kb/images",
        json={
            "brand_id": image_group.brand_id,
            "group_id": image_group.group_id,
            "fileList": [{"oss_id": "OSS-OWN-1", "file_name": "own.webp"}],
        },
    ).json()
    assert own["code"] == 0
    own_id = own["data"]["items"][0]["image_id"]

    foreign = client.post(
        f"/api/geo-generate/projects/{image_group.project_id}/brand-kb/images",
        json={
            "brand_id": other.id,
            "group_id": None,
            "fileList": [{"oss_id": "OSS-OTHER-1", "file_name": "other.jpg"}],
        },
    ).json()
    assert foreign["code"] == 0
    foreign_id = foreign["data"]["items"][0]["image_id"]

    body = client.post(
        f"/api/geo-generate/projects/{image_group.project_id}/brand-kb/images/delete",
        json={
            "brand_id": image_group.brand_id,
            "image_ids": [own_id, foreign_id],
        },
    ).json()
    assert body["code"] == 40400
    assert db.scalar(
        select(func.count()).select_from(KbImage).where(KbImage.is_deleted.is_(False))
    ) == 2
    fake_oss.delete_many.assert_not_called()


def test_delete_images_rolls_back_when_oss_delete_fails(
    client, db, image_group, fake_oss
):
    created = client.post(
        f"/api/geo-generate/projects/{image_group.project_id}/brand-kb/images",
        json={
            "brand_id": image_group.brand_id,
            "group_id": None,
            "fileList": [
                {"oss_id": "OSS-E-1", "file_name": "a.webp"},
                {"oss_id": "OSS-E-2", "file_name": "b.webp"},
            ],
        },
    ).json()
    ids = [item["image_id"] for item in created["data"]["items"]]
    fake_oss.delete_many.side_effect = RuntimeError("delete failed")

    response = client.post(
        f"/api/geo-generate/projects/{image_group.project_id}/brand-kb/images/delete",
        json={"brand_id": image_group.brand_id, "image_ids": ids},
    )
    assert response.status_code == 502
    assert response.json()["code"] == 50221
    assert db.scalar(
        select(func.count()).select_from(KbImage).where(KbImage.is_deleted.is_(False))
    ) == 2


def test_delete_images_rejects_edit_fields(client, image_group):
    body = client.post(
        f"/api/geo-generate/projects/{image_group.project_id}/brand-kb/images/delete",
        json={
            "brand_id": image_group.brand_id,
            "image_ids": [1],
            "file_name": "should-not-edit.webp",
        },
    ).json()
    assert body["code"] == 422


def test_create_image_group_and_list(client, project):
    create_body = client.post(
        f"/api/geo-generate/projects/{project.id}/image-groups",
        json={"name": " 产品图 ", "sort_order": 5},
    ).json()
    assert create_body["code"] == 0
    assert create_body["data"]["name"] == "产品图"

    list_body = client.get(
        f"/api/geo-generate/projects/{project.id}/image-groups"
    ).json()
    assert list_body["code"] == 0
    assert len(list_body["data"]) == 1
    assert list_body["data"][0]["name"] == "产品图"


def test_create_image_group_duplicate_name(client, project):
    path = f"/api/geo-generate/projects/{project.id}/image-groups"
    assert client.post(path, json={"name": "景区", "sort_order": 0}).json()["code"] == 0
    body = client.post(path, json={"name": "景区", "sort_order": 1}).json()
    assert body["code"] == 40070


def test_delete_image_group_rejects_when_occupied(client, db, image_group, fake_oss):
    created = client.post(
        f"/api/geo-generate/projects/{image_group.project_id}/brand-kb/images",
        json={
            "brand_id": image_group.brand_id,
            "group_id": image_group.group_id,
            "fileList": [{"oss_id": "OSS-G-1", "file_name": "a.webp"}],
        },
    ).json()
    assert created["code"] == 0

    response = client.delete(
        f"/api/geo-generate/projects/{image_group.project_id}"
        f"/image-groups/{image_group.group_id}"
    )
    assert response.status_code == 409
    assert response.json()["code"] == 40942
    assert db.get(KbImageGroup, image_group.group_id).is_deleted is False


def test_delete_empty_image_group(client, image_group):
    body = client.delete(
        f"/api/geo-generate/projects/{image_group.project_id}"
        f"/image-groups/{image_group.group_id}"
    ).json()
    assert body["code"] == 0
    assert body["data"]["deleted"] is True


def test_list_images_omits_group_name(client, image_group, fake_oss):
    created = client.post(
        f"/api/geo-generate/projects/{image_group.project_id}/brand-kb/images",
        json={
            "brand_id": image_group.brand_id,
            "group_id": image_group.group_id,
            "fileList": [{"oss_id": "OSS-L-1", "file_name": "a.webp"}],
        },
    ).json()
    assert created["code"] == 0

    body = client.get(
        f"/api/geo-generate/projects/{image_group.project_id}/brand-kb/images",
        params={"brand_id": image_group.brand_id, "group_id": image_group.group_id},
    ).json()
    assert body["code"] == 0
    assert body["data"]["total"] == 1
    item = body["data"]["items"][0]
    assert "group_name" not in item
    assert item["oss_id"] == "OSS-L-1"
    assert item["file_name"] == "a.webp"


def test_get_image_detail_requires_matching_brand(client, image_group, fake_oss):
    created = client.post(
        f"/api/geo-generate/projects/{image_group.project_id}/brand-kb/images",
        json={
            "brand_id": image_group.brand_id,
            "group_id": None,
            "fileList": [{"oss_id": "OSS-DET-1", "file_name": "d.webp"}],
        },
    ).json()
    image_id = created["data"]["items"][0]["image_id"]

    ok = client.get(
        f"/api/geo-generate/projects/{image_group.project_id}/brand-kb/images/{image_id}",
        params={"brand_id": image_group.brand_id},
    ).json()
    assert ok["code"] == 0
    assert ok["data"]["id"] == image_id

    bad = client.get(
        f"/api/geo-generate/projects/{image_group.project_id}/brand-kb/images/{image_id}",
        params={"brand_id": 999999},
    ).json()
    assert bad["code"] == 40400


def test_delete_images_success(client, db, image_group, fake_oss):
    created = client.post(
        f"/api/geo-generate/projects/{image_group.project_id}/brand-kb/images",
        json={
            "brand_id": image_group.brand_id,
            "group_id": None,
            "fileList": [
                {"oss_id": "OSS-OK-D1", "file_name": "a.webp"},
                {"oss_id": "OSS-OK-D2", "file_name": "b.png"},
            ],
        },
    ).json()
    ids = [item["image_id"] for item in created["data"]["items"]]
    before_tasks = db.scalar(select(func.count()).select_from(BrandKbTask)) or 0

    body = client.post(
        f"/api/geo-generate/projects/{image_group.project_id}/brand-kb/images/delete",
        json={"brand_id": image_group.brand_id, "image_ids": ids},
    ).json()
    assert body["code"] == 0
    assert body["data"]["deleted"] is True
    assert body["data"]["deleted_count"] == 2
    fake_oss.delete_many.assert_called_once()
    call_kwargs = fake_oss.delete_many.call_args.kwargs
    assert set(call_kwargs["oss_ids"]) == {"OSS-OK-D1", "OSS-OK-D2"}
    assert db.scalar(
        select(func.count()).select_from(KbImage).where(KbImage.is_deleted.is_(False))
    ) == 0
    after_tasks = db.scalar(select(func.count()).select_from(BrandKbTask)) or 0
    assert after_tasks == before_tasks


@pytest.mark.parametrize("url", ["javascript:alert(1)", "/relative", "ftp://x.test"])
def test_link_rejects_non_http_url(client, project_id, url):
    response = client.post(
        f"/api/geo-generate/projects/{project_id}/brand-kb/links",
        json={"name": "bad", "url": url},
    )
    # 非法 URL 由请求层 Pydantic 校验，全局返回 HTTP 200 + code=422（见 SPEC §14）
    assert response.status_code == 200
    assert response.json()["code"] == 422


def test_link_normalizes_url(client, target_brand):
    # 合法 URL 归一化后入库：scheme/host 小写、去默认端口；入库与响应值一致
    resp = client.post(
        f"/api/geo-generate/projects/{target_brand.project_id}/brand-kb/links",
        json={"name": "官网", "url": "HTTP://EXAMPLE.COM:80/path"},
    )
    assert resp.status_code == 200
    assert resp.json()["code"] == 0
    assert resp.json()["data"]["url"] == "http://example.com/path"


@pytest.fixture
def link(client, db, target_brand):
    """target_brand 下已创建且未删除的 KbLink，供删除归属校验测试复用。"""
    resp = client.post(
        f"/api/geo-generate/projects/{target_brand.project_id}/brand-kb/links",
        json={"name": "官网", "url": "https://example.com"},
    )
    assert resp.json()["code"] == 0
    return db.get(KbLink, resp.json()["data"]["id"])


def test_link_create_without_target_brand_is_404(client, project_id):
    # project_id 未创建目标品牌：scope 解析失败返回 40400
    response = client.post(
        f"/api/geo-generate/projects/{project_id}/brand-kb/links",
        json={"name": "官网", "url": "https://example.com"},
    )
    assert response.json()["code"] == 40400


def test_delete_link_of_other_project_is_404(client, db, link, session_factory):
    # 其他项目存在目标品牌，但链接不属于该项目：归属校验必须拒绝且不软删
    from app.geo_monitoring.models import MonitorProject

    with session_factory() as db_session:
        other_project = MonitorProject(project_name="其他项目", status="active")
        db_session.add(other_project)
        db_session.commit()
        other_project_id = other_project.id
    resp = client.post(
        f"/api/geo-monitoring/projects/{other_project_id}/brands",
        json={"brand_name": "其他目标品牌", "brand_type": "target"},
    )
    assert resp.json()["code"] == 0
    response = client.delete(
        f"/api/geo-generate/projects/{other_project_id}/brand-kb/links/{link.id}"
    )
    assert response.json()["code"] == 40400
    # 拒绝不得产生软删副作用：链接仍未被删除
    db.expire_all()
    assert db.get(KbLink, link.id).is_deleted is False


def test_delete_link_twice_is_404(client, link):
    # 首次删除成功；已删除链接视为资源不存在，再次删除返回 40400。
    # 链接删除无任务联动，不需要素材式删除幂等（对比素材 deleting/deleted 分支）。
    first = client.delete(
        f"/api/geo-generate/projects/{link.project_id}/brand-kb/links/{link.id}"
    )
    assert first.status_code == 200
    assert first.json()["code"] == 0
    assert first.json()["data"] == {"link_id": link.id, "deleted": True}
    second = client.delete(
        f"/api/geo-generate/projects/{link.project_id}/brand-kb/links/{link.id}"
    )
    assert second.json()["code"] == 40400


def test_link_create_does_not_create_kb_task(client, db, target_brand):
    client.post(
        f"/api/geo-generate/projects/{target_brand.project_id}/brand-kb/links",
        json={"name": "官网", "url": "https://example.com"},
    )
    task_count = db.scalar(
        select(func.count())
        .select_from(BrandKbTask)
        .where(BrandKbTask.project_id == target_brand.project_id)
    )
    assert task_count == 0


@pytest.mark.parametrize("name", ["   ", "x" * 256])
def test_link_rejects_bad_name(client, project_id, name):
    # 请求层校验：空白名或超长名返回全局 code=422（HTTP 200，见 SPEC §14）
    response = client.post(
        f"/api/geo-generate/projects/{project_id}/brand-kb/links",
        json={"name": name, "url": "https://example.com"},
    )
    assert response.status_code == 200
    assert response.json()["code"] == 422


def test_link_list_order_and_pagination(client, target_brand):
    created_ids = []
    for i in range(3):
        resp = client.post(
            f"/api/geo-generate/projects/{target_brand.project_id}/brand-kb/links",
            json={"name": f"链接{i}", "url": f"https://example.com/{i}"},
        )
        created_ids.append(resp.json()["data"]["id"])
    response = client.get(
        f"/api/geo-generate/projects/{target_brand.project_id}/brand-kb/links",
        params={"page": 1, "page_size": 2},
    )
    data = response.json()["data"]
    assert data["total"] == 3
    assert len(data["items"]) == 2
    # 列表按 updated_at DESC, id DESC；时间戳带微秒不保证相同，
    # 直接按创建倒序（id DESC）校验稳定顺序
    assert [item["id"] for item in data["items"]] == created_ids[-2:][::-1]
