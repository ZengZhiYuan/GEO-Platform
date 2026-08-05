"""竞品信息 API 测试。"""

from __future__ import annotations

import pytest
from sqlalchemy import func, select

from app.core.exceptions import BusinessException
from app.geo_generate.models import BrandKbTask, CompetitorKb, KbImage
from app.geo_generate.schemas.competitors import CompetitorUpdate
from app.geo_generate.services.competitors import (
    build_competitor_vector_content,
    list_competitors,
    normalize_aliases,
    update_competitor,
)
from app.geo_generate.services.task_inputs import canonical_sha256
from app.geo_monitoring.models import Brand, MonitorProject


@pytest.fixture
def project(db):
    row = MonitorProject(project_name="竞品API项目", status="active", tenant_id=100)
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def _create_payload(**overrides) -> dict:
    body = {
        "brand_name": "乌镇景区",
        "aliases": ["乌镇", "Wuzhen"],
        "description": "描述",
        "url": "https://example.com",
    }
    body.update(overrides)
    return body


def test_create_competitor_creates_brand_kb_and_pending_task(client, db, project):
    body = client.post(
        f"/api/geo-generate/projects/{project.id}/competitors",
        json=_create_payload(),
    ).json()["data"]
    brand = db.get(Brand, body["brand_id"])
    kb = db.get(CompetitorKb, body["competitor_kb_id"])
    assert brand.brand_type == "competitor"
    assert kb.content_hash
    tasks = db.scalars(
        select(BrandKbTask).where(
            BrandKbTask.brand_id == brand.id,
            BrandKbTask.trigger_type == "competitor_created",
        )
    ).all()
    assert len(tasks) == 1
    task = tasks[0]
    assert task.task_type == "competitor_vectorize"
    assert task.status == "pending"
    assert task.retry_count == 0
    assert task.completed_at is None


def test_competitor_vector_content():
    content = build_competitor_vector_content(
        brand_name="A",
        aliases=["A1"],
        description="D",
        url="https://a.test",
    )
    assert content == (
        "竞品名称：A\n竞品别名：A1\n竞品描述：D\n"
        "竞品URL：https://a.test"
    )


def test_competitor_vector_content_omits_empty_optional_fields():
    assert build_competitor_vector_content(
        brand_name="A", aliases=[], description=None, url="https://a.test"
    ) == "竞品名称：A\n竞品URL：https://a.test"


def test_competitor_vector_content_joins_multiple_aliases():
    assert build_competitor_vector_content(
        brand_name="A", aliases=["A1", "A2"], description="D", url="https://a.test"
    ) == "竞品名称：A\n竞品别名：A1,A2\n竞品描述：D\n竞品URL：https://a.test"


def test_normalize_aliases_dedupes_and_joins():
    aliases, joined = normalize_aliases([" 乌镇 ", "乌镇", "Wuzhen"])
    assert aliases == ["乌镇", "Wuzhen"]
    assert joined == "乌镇,Wuzhen"


def test_normalize_aliases_rejects_comma_or_blank():
    with pytest.raises(BusinessException) as exc:
        normalize_aliases(["乌镇,西塘"])
    assert exc.value.code == 42212
    with pytest.raises(BusinessException) as exc:
        normalize_aliases(["  "])
    assert exc.value.code == 42212


def test_create_competitor_duplicate_active_name_conflicts(client, project):
    client.post(
        f"/api/geo-generate/projects/{project.id}/competitors",
        json={"brand_name": "乌镇景区", "url": "https://example.com"},
    )
    response = client.post(
        f"/api/geo-generate/projects/{project.id}/competitors",
        json={"brand_name": "乌镇景区", "url": "https://example.com"},
    )
    assert response.json()["code"] == 40012


def test_create_competitor_reactivates_soft_deleted_kb(client, db, project):
    first = client.post(
        f"/api/geo-generate/projects/{project.id}/competitors",
        json={"brand_name": "乌镇景区", "url": "https://example.com"},
    ).json()["data"]
    kb = db.get(CompetitorKb, first["competitor_kb_id"])
    kb.is_deleted = True
    db.commit()
    second = client.post(
        f"/api/geo-generate/projects/{project.id}/competitors",
        json={"brand_name": "乌镇景区", "url": "https://example.com"},
    ).json()["data"]
    assert second["competitor_kb_id"] == first["competitor_kb_id"]
    db.expire_all()
    assert db.get(CompetitorKb, first["competitor_kb_id"]).is_deleted is False


def test_create_competitor_resurrects_soft_deleted_brand(client, db, project):
    first = client.post(
        f"/api/geo-generate/projects/{project.id}/competitors",
        json={"brand_name": "乌镇景区", "url": "https://example.com"},
    ).json()["data"]
    brand = db.get(Brand, first["brand_id"])
    brand.is_deleted = True
    db.commit()
    kb = db.get(CompetitorKb, first["competitor_kb_id"])
    kb.is_deleted = True
    db.commit()
    second = client.post(
        f"/api/geo-generate/projects/{project.id}/competitors",
        json={"brand_name": "乌镇景区", "url": "https://example.com"},
    ).json()["data"]
    assert second["brand_id"] == first["brand_id"]
    assert second["competitor_kb_id"] == first["competitor_kb_id"]


def test_update_competitor_creates_task_when_hash_changes(client, db, project):
    created = client.post(
        f"/api/geo-generate/projects/{project.id}/competitors",
        json={
            "brand_name": "乌镇景区",
            "aliases": ["乌镇"],
            "url": "https://example.com",
        },
    ).json()["data"]
    response = client.put(
        f"/api/geo-generate/projects/{project.id}/competitors/{created['brand_id']}",
        json={
            "brand_name": "乌镇景区",
            "aliases": ["乌镇"],
            "description": "新描述",
            "url": "https://example.com",
        },
    )
    assert response.json()["code"] == 0
    task = db.scalars(
        select(BrandKbTask).where(
            BrandKbTask.brand_id == created["brand_id"],
            BrandKbTask.trigger_type == "competitor_updated",
        )
    ).all()
    assert len(task) == 1
    updated_task = task[0]
    assert updated_task.status == "pending"
    assert updated_task.retry_count == 0
    assert updated_task.completed_at is None
    kb = db.get(CompetitorKb, created["competitor_kb_id"])
    assert updated_task.input_hash == canonical_sha256(
        {
            "competitor_kb_id": kb.id,
            "content_hash": kb.content_hash,
            "is_deleted": False,
        }
    )


def test_update_competitor_no_change_is_idempotent(client, db, project):
    created = client.post(
        f"/api/geo-generate/projects/{project.id}/competitors",
        json={
            "brand_name": "乌镇景区",
            "aliases": ["乌镇"],
            "url": "https://example.com",
        },
    ).json()["data"]
    payload = {
        "brand_name": "乌镇景区",
        "aliases": ["乌镇"],
        "url": "https://example.com",
    }
    response = client.put(
        f"/api/geo-generate/projects/{project.id}/competitors/{created['brand_id']}",
        json=payload,
    )
    assert response.json()["code"] == 0
    assert (
        db.scalar(
            select(func.count())
            .select_from(BrandKbTask)
            .where(
                BrandKbTask.brand_id == created["brand_id"],
                BrandKbTask.trigger_type == "competitor_updated",
            )
        )
        == 0
    )


def test_update_competitor_renaming_conflict_returns_40012(client, project):
    client.post(
        f"/api/geo-generate/projects/{project.id}/competitors",
        json={"brand_name": "竞品A", "url": "https://a.test"},
    )
    b = client.post(
        f"/api/geo-generate/projects/{project.id}/competitors",
        json={"brand_name": "竞品B", "url": "https://b.test"},
    ).json()["data"]
    response = client.put(
        f"/api/geo-generate/projects/{project.id}/competitors/{b['brand_id']}",
        json={"brand_name": "竞品A", "url": "https://b.test"},
    )
    assert response.json()["code"] == 40012


def test_update_competitor_rejects_cross_tenant(db, auth_context, project, client):
    created = client.post(
        f"/api/geo-generate/projects/{project.id}/competitors",
        json={"brand_name": "乌镇景区", "url": "https://example.com"},
    ).json()["data"]
    auth_context(tenant_id=200)
    with pytest.raises(BusinessException) as exc:
        update_competitor(
            db,
            project_id=project.id,
            brand_id=created["brand_id"],
            payload=CompetitorUpdate(
                brand_name="乌镇景区",
                url="https://example.com",
            ),
        )
    assert exc.value.code == 40400


def test_list_competitors_filters_by_keyword(client, project):
    client.post(
        f"/api/geo-generate/projects/{project.id}/competitors",
        json={"brand_name": "乌镇景区", "url": "https://wuzhen.test"},
    )
    client.post(
        f"/api/geo-generate/projects/{project.id}/competitors",
        json={"brand_name": "西湖", "url": "https://xihu.test"},
    )
    body = client.get(
        f"/api/geo-generate/projects/{project.id}/competitors",
        params={"keyword": "乌镇"},
    ).json()["data"]
    assert body["total"] == 1
    assert body["items"][0]["brand_name"] == "乌镇景区"

    by_url = client.get(
        f"/api/geo-generate/projects/{project.id}/competitors",
        params={"keyword": "xihu"},
    ).json()["data"]
    assert by_url["total"] == 1
    assert by_url["items"][0]["brand_name"] == "西湖"


def test_list_competitors_vector_task_status_no_n_plus_one(client, db, project):
    a = client.post(
        f"/api/geo-generate/projects/{project.id}/competitors",
        json={"brand_name": "竞品A", "url": "https://a.test"},
    ).json()["data"]
    b = client.post(
        f"/api/geo-generate/projects/{project.id}/competitors",
        json={"brand_name": "竞品B", "url": "https://b.test"},
    ).json()["data"]
    task_a = db.scalars(
        select(BrandKbTask).where(
            BrandKbTask.brand_id == a["brand_id"],
            BrandKbTask.trigger_type == "competitor_created",
        )
    ).one()
    task_a.status = "success"
    db.commit()

    body = client.get(
        f"/api/geo-generate/projects/{project.id}/competitors"
    ).json()["data"]
    by_id = {item["brand_id"]: item for item in body["items"]}
    assert by_id[a["brand_id"]]["vector_task_status"] == "success"
    assert by_id[b["brand_id"]]["vector_task_status"] == "pending"


def test_get_competitor_detail_omits_vector_content(client, project):
    created = client.post(
        f"/api/geo-generate/projects/{project.id}/competitors",
        json=_create_payload(),
    ).json()["data"]
    body = client.get(
        f"/api/geo-generate/projects/{project.id}/competitors/{created['brand_id']}"
    ).json()["data"]
    assert body["brand_id"] == created["brand_id"]
    assert body["competitor_kb_id"] == created["competitor_kb_id"]
    assert "vector_content" not in body
    assert "images" not in body


def test_get_competitor_detail_rejects_unknown_brand(client, project):
    response = client.get(
        f"/api/geo-generate/projects/{project.id}/competitors/999999"
    )
    assert response.json()["code"] == 40400


def test_list_competitors_rejects_cross_tenant(db, auth_context, project):
    auth_context(tenant_id=200)
    with pytest.raises(BusinessException) as exc:
        list_competitors(
            db, project_id=project.id, keyword=None, page=1, page_size=10
        )
    assert exc.value.code == 40400


def _seed_competitor_images(db, *, project_id: int, brand_id: int, oss_ids: list[str]):
    for idx, oss_id in enumerate(oss_ids):
        db.add(
            KbImage(
                project_id=project_id,
                brand_id=brand_id,
                group_id=None,
                file_name=f"{oss_id}.webp",
                oss_id=oss_id,
                sort_order=idx,
            )
        )
    db.commit()


def test_delete_competitor_oss_failure_keeps_everything(
    client, db, project, fake_oss
):
    created = client.post(
        f"/api/geo-generate/projects/{project.id}/competitors",
        json={"brand_name": "乌镇景区", "url": "https://example.com"},
    ).json()["data"]
    brand_id = created["brand_id"]
    _seed_competitor_images(
        db, project_id=project.id, brand_id=brand_id, oss_ids=["OSS-1", "OSS-2"]
    )
    fake_oss.delete_many.side_effect = RuntimeError("delete failed")
    response = client.delete(
        f"/api/geo-generate/projects/{project.id}/competitors/{brand_id}"
    )
    assert response.status_code == 502
    assert response.json()["code"] == 50221
    kb = db.scalars(
        select(CompetitorKb).where(
            CompetitorKb.brand_id == brand_id, CompetitorKb.is_deleted.is_(False)
        )
    ).all()
    assert len(kb) == 1
    images = db.scalars(
        select(KbImage).where(
            KbImage.brand_id == brand_id, KbImage.is_deleted.is_(False)
        )
    ).all()
    assert len(images) == 2
    assert (
        db.scalar(
            select(func.count())
            .select_from(BrandKbTask)
            .where(
                BrandKbTask.brand_id == brand_id,
                BrandKbTask.trigger_type == "competitor_deleted",
            )
        )
        == 0
    )


def test_delete_competitor_soft_deletes_kb_images_keeps_brand(
    client, db, project, fake_oss
):
    created = client.post(
        f"/api/geo-generate/projects/{project.id}/competitors",
        json={"brand_name": "乌镇景区", "url": "https://example.com"},
    ).json()["data"]
    brand_id = created["brand_id"]
    _seed_competitor_images(
        db, project_id=project.id, brand_id=brand_id, oss_ids=["OSS-DEL-1"]
    )
    response = client.delete(
        f"/api/geo-generate/projects/{project.id}/competitors/{brand_id}"
    )
    assert response.json()["code"] == 0
    kb = db.scalars(
        select(CompetitorKb).where(
            CompetitorKb.brand_id == brand_id, CompetitorKb.is_deleted.is_(False)
        )
    ).all()
    assert len(kb) == 0
    assert (
        db.scalar(
            select(func.count())
            .select_from(KbImage)
            .where(KbImage.brand_id == brand_id, KbImage.is_deleted.is_(False))
        )
        == 0
    )
    brand = db.get(Brand, brand_id)
    assert brand is not None and brand.is_deleted is False
    task = db.scalars(
        select(BrandKbTask).where(
            BrandKbTask.brand_id == brand_id,
            BrandKbTask.trigger_type == "competitor_deleted",
        )
    ).one()
    assert task.task_type == "competitor_vectorize"
    assert task.status == "pending"
    assert task.input_hash == canonical_sha256(
        {
            "competitor_kb_id": created["competitor_kb_id"],
            "is_deleted": True,
        }
    )
