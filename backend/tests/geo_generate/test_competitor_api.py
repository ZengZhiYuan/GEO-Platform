"""竞品信息 API 测试。"""

from __future__ import annotations

import pytest
from sqlalchemy import func, select

from app.core.exceptions import BusinessException
from app.geo_generate.tasks.models import BrandKbTask
from app.geo_generate.competitors.models import CompetitorKb
from app.geo_generate.assets.models import KbImage
from app.geo_generate.competitors.schemas import CompetitorUpdate
from app.geo_generate.competitors.service import (
    build_competitor_vector_content,
    list_competitors,
    normalize_aliases,
    update_competitor,
)
from app.geo_generate.core.hashing import canonical_sha256
from app.geo_generate.competitors import repo as competitor_kb_repo
from app.geo_monitoring.models import Brand, BrandAlias, MonitorProject


@pytest.fixture
def project(db):
    row = MonitorProject(project_name="竞品API项目", status="active", tenant_id=100)
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def _sync_url(project_id: int) -> str:
    return f"/api/geo-generate/projects/{project_id}/competitors/sync"


def _seed_configured_competitor_brand(
    db,
    *,
    project_id: int,
    brand_name: str = "乌镇景区",
    description: str | None = "监测侧描述",
    official_domain: str | None = "https://wuzhen.example.com",
    aliases: list[str] | None = None,
    tenant_id: int = 100,
) -> Brand:
    brand = Brand(
        project_id=project_id,
        brand_name=brand_name,
        brand_type="competitor",
        status="active",
        description=description,
        official_domain=official_domain,
        tenant_id=tenant_id,
    )
    db.add(brand)
    db.flush()
    for alias_name in aliases or []:
        db.add(BrandAlias(brand_id=brand.id, alias_name=alias_name))
    db.commit()
    db.refresh(brand)
    return brand


def _create_payload(**overrides) -> dict:
    body = {
        "brand_name": "乌镇景区",
        "aliases": ["乌镇", "Wuzhen"],
        "description": "描述",
        "url": "https://example.com",
    }
    body.update(overrides)
    return body


def test_create_competitor_creates_brand_kb_and_vectorize_success(
    client, db, project, fake_kb
):
    body = client.post(
        f"/api/geo-generate/projects/{project.id}/competitors",
        json=_create_payload(),
    ).json()["data"]
    brand = db.get(Brand, body["brand_id"])
    kb = db.get(CompetitorKb, body["competitor_kb_id"])
    assert brand.brand_type == "kb_competitor"
    assert kb.content_hash
    assert kb.vector_raw_id is not None
    assert len(fake_kb.ingest_calls) == 1
    tasks = db.scalars(
        select(BrandKbTask).where(
            BrandKbTask.brand_id == brand.id,
            BrandKbTask.trigger_type == "competitor_created",
        )
    ).all()
    assert len(tasks) == 1
    task = tasks[0]
    assert task.task_type == "competitor_vectorize"
    assert task.status == "success"
    assert task.retry_count == 0
    assert task.completed_at is not None
    assert body["vector_task_status"] == "success"


def test_create_competitor_reuses_existing_monitoring_competitor_brand(
    client, db, project, fake_kb
):
    seeded = _seed_configured_competitor_brand(
        db, project_id=project.id, brand_name="乌镇景区", aliases=["乌镇"]
    )
    body = client.post(
        f"/api/geo-generate/projects/{project.id}/competitors",
        json=_create_payload(),
    ).json()["data"]
    assert body["brand_id"] == seeded.id
    brand = db.get(Brand, body["brand_id"])
    assert brand.brand_type == "competitor"
    kb = db.get(CompetitorKb, body["competitor_kb_id"])
    assert kb is not None and kb.is_deleted is False
    assert body["vector_task_status"] == "success"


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
    assert build_competitor_vector_content(
        brand_name="A", aliases=[], description=None, url=None
    ) == "竞品名称：A"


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
    db.expire_all()
    brand = db.get(Brand, second["brand_id"])
    assert brand.is_deleted is False
    assert brand.brand_type == "kb_competitor"


def test_update_competitor_creates_task_when_hash_changes(
    client, db, project, fake_kb
):
    created = client.post(
        f"/api/geo-generate/projects/{project.id}/competitors",
        json={
            "brand_name": "乌镇景区",
            "aliases": ["乌镇"],
            "url": "https://example.com",
        },
    ).json()["data"]
    old_raw_id = db.get(CompetitorKb, created["competitor_kb_id"]).vector_raw_id
    assert old_raw_id is not None
    fake_kb.ingest_calls.clear()
    fake_kb.delete_calls.clear()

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
    assert updated_task.status == "success"
    assert updated_task.retry_count == 0
    assert updated_task.completed_at is not None
    kb = db.get(CompetitorKb, created["competitor_kb_id"])
    assert kb.vector_raw_id is not None
    assert kb.vector_raw_id != old_raw_id
    assert len(fake_kb.delete_calls) == 1
    assert fake_kb.delete_calls[0].raw_id == old_raw_id
    assert len(fake_kb.ingest_calls) == 1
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
    from app.geo_generate.core.kb_client import FakeKnowledgeBaseClient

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
            kb_client=FakeKnowledgeBaseClient(),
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
    task_b = db.scalars(
        select(BrandKbTask).where(
            BrandKbTask.brand_id == b["brand_id"],
            BrandKbTask.trigger_type == "competitor_created",
        )
    ).one()
    task_b.status = "pending"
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


def test_delete_competitor_rejects_more_than_50_images(
    client, db, project, fake_oss
):
    created = client.post(
        f"/api/geo-generate/projects/{project.id}/competitors",
        json={"brand_name": "超多图竞品", "url": "https://example.com"},
    ).json()["data"]
    brand_id = created["brand_id"]
    oss_ids = [f"OSS-OVER-{i}" for i in range(51)]
    _seed_competitor_images(
        db, project_id=project.id, brand_id=brand_id, oss_ids=oss_ids
    )
    fake_oss.reset_mock()
    response = client.delete(
        f"/api/geo-generate/projects/{project.id}/competitors/{brand_id}"
    )
    body = response.json()
    assert body["code"] == 422
    fake_oss.delete_many.assert_not_called()
    assert (
        db.scalar(
            select(func.count())
            .select_from(CompetitorKb)
            .where(
                CompetitorKb.brand_id == brand_id,
                CompetitorKb.is_deleted.is_(False),
            )
        )
        == 1
    )
    assert (
        db.scalar(
            select(func.count())
            .select_from(KbImage)
            .where(KbImage.brand_id == brand_id, KbImage.is_deleted.is_(False))
        )
        == 51
    )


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
    client, db, project, fake_oss, fake_kb
):
    created = client.post(
        f"/api/geo-generate/projects/{project.id}/competitors",
        json={"brand_name": "乌镇景区", "url": "https://example.com"},
    ).json()["data"]
    brand_id = created["brand_id"]
    kb_before = db.get(CompetitorKb, created["competitor_kb_id"])
    old_raw_id = kb_before.vector_raw_id
    assert old_raw_id is not None
    fake_kb.delete_calls.clear()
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
    assert task.status == "success"
    assert task.input_hash == canonical_sha256(
        {
            "competitor_kb_id": created["competitor_kb_id"],
            "is_deleted": True,
        }
    )
    assert len(fake_kb.delete_calls) == 1
    assert fake_kb.delete_calls[0].raw_id == old_raw_id
    db.expire_all()
    soft = db.get(CompetitorKb, created["competitor_kb_id"])
    assert soft is not None
    assert soft.is_deleted is True
    assert soft.vector_raw_id is None


def test_delete_competitor_without_images_skips_oss(
    client, db, project, fake_oss, fake_kb
):
    """无关联图片的竞品删除不调用 OSS delete_many，软删成功并执行向量清理。"""
    created = client.post(
        f"/api/geo-generate/projects/{project.id}/competitors",
        json={"brand_name": "无图竞品", "url": "https://noimg.test"},
    ).json()["data"]
    brand_id = created["brand_id"]
    old_raw_id = db.get(CompetitorKb, created["competitor_kb_id"]).vector_raw_id
    fake_oss.reset_mock()
    fake_kb.delete_calls.clear()
    response = client.delete(
        f"/api/geo-generate/projects/{project.id}/competitors/{brand_id}"
    )
    assert response.json()["code"] == 0
    fake_oss.delete_many.assert_not_called()
    assert (
        db.scalar(
            select(func.count())
            .select_from(CompetitorKb)
            .where(
                CompetitorKb.brand_id == brand_id,
                CompetitorKb.is_deleted.is_(False),
            )
        )
        == 0
    )
    task = db.scalars(
        select(BrandKbTask).where(
            BrandKbTask.brand_id == brand_id,
            BrandKbTask.trigger_type == "competitor_deleted",
        )
    ).one()
    assert task.status == "success"
    assert len(fake_kb.delete_calls) == 1
    assert fake_kb.delete_calls[0].raw_id == old_raw_id
    db.expire_all()
    assert db.get(CompetitorKb, created["competitor_kb_id"]).vector_raw_id is None


def test_update_competitor_idempotent_returns_latest_task_status(client, db, project):
    """内容未变的 PUT 响应回填最新任务状态（success），不得返回 null。"""
    created = client.post(
        f"/api/geo-generate/projects/{project.id}/competitors",
        json={"brand_name": "乌镇景区", "aliases": ["乌镇"], "url": "https://example.com"},
    ).json()["data"]
    response = client.put(
        f"/api/geo-generate/projects/{project.id}/competitors/{created['brand_id']}",
        json={"brand_name": "乌镇景区", "aliases": ["乌镇"], "url": "https://example.com"},
    )
    assert response.json()["code"] == 0
    assert response.json()["data"]["vector_task_status"] == "success"
    assert response.json()["data"]["brand_id"] == created["brand_id"]


def test_sync_watched_competitors_creates_from_project_brands(client, db, project):
    brand = _seed_configured_competitor_brand(
        db,
        project_id=project.id,
        aliases=["乌镇", "Wuzhen"],
        description="监测侧描述",
        official_domain="https://wuzhen.example.com",
    )
    response = client.post(_sync_url(project.id))
    assert response.json()["code"] == 0
    data = response.json()["data"]
    assert data["created_count"] == 1
    assert data["reactivated_count"] == 0
    assert data["skipped_count"] == 0
    assert len(data["items"]) == 1
    item = data["items"][0]
    assert item["brand_id"] == brand.id
    assert item["brand_name"] == "乌镇景区"
    assert item["aliases"] == ["乌镇", "Wuzhen"]
    assert item["description"] == "监测侧描述"
    assert item["url"] == "https://wuzhen.example.com"
    assert (
        db.scalar(
            select(func.count())
            .select_from(BrandKbTask)
            .where(
                BrandKbTask.brand_id == brand.id,
                BrandKbTask.trigger_type.like("competitor_%"),
            )
        )
        == 0
    )


def test_sync_watched_competitors_skips_active_kb(client, db, project):
    brand = _seed_configured_competitor_brand(
        db,
        project_id=project.id,
        aliases=["监测别名"],
        description="监测描述",
        official_domain="https://monitor.example.com",
    )
    kb = competitor_kb_repo.create_competitor_kb(
        db,
        project_id=project.id,
        brand_id=brand.id,
        aliases="已有别名",
        description="已有描述",
        url="https://existing.example.com",
        vector_content="竞品名称：乌镇景区\n竞品别名：已有别名",
        content_hash="d" * 64,
    )
    db.commit()
    kb_id = kb.id
    response = client.post(_sync_url(project.id))
    assert response.json()["code"] == 0
    data = response.json()["data"]
    assert data["created_count"] == 0
    assert data["reactivated_count"] == 0
    assert data["skipped_count"] == 1
    assert data["items"] == []
    db.expire_all()
    unchanged = db.get(CompetitorKb, kb_id)
    assert unchanged is not None
    assert unchanged.is_deleted is False
    assert unchanged.aliases == "已有别名"
    assert unchanged.description == "已有描述"
    assert unchanged.url == "https://existing.example.com"


def test_sync_watched_competitors_reactivates_soft_deleted_and_clears_fields(
    client, db, project
):
    brand = _seed_configured_competitor_brand(
        db,
        project_id=project.id,
        aliases=["监测别名"],
        description="监测描述",
        official_domain="https://monitor.example.com",
    )
    kb = competitor_kb_repo.create_competitor_kb(
        db,
        project_id=project.id,
        brand_id=brand.id,
        aliases="旧别名,旧别名2",
        description="旧描述",
        url="https://old.example.com",
        vector_content="旧正文",
        content_hash="e" * 64,
    )
    competitor_kb_repo.soft_delete_competitor_kb(db, kb)
    db.commit()
    kb_id = kb.id
    response = client.post(_sync_url(project.id))
    assert response.json()["code"] == 0
    data = response.json()["data"]
    assert data["created_count"] == 0
    assert data["reactivated_count"] == 1
    assert data["skipped_count"] == 0
    assert len(data["items"]) == 1
    item = data["items"][0]
    assert item["brand_id"] == brand.id
    assert item["brand_name"] == "乌镇景区"
    assert item["aliases"] == []
    assert item["description"] is None
    assert item["url"] is None
    db.expire_all()
    revived = db.get(CompetitorKb, kb_id)
    assert revived is not None
    assert revived.id == kb_id
    assert revived.is_deleted is False
    assert revived.deleted_at is None
    assert revived.aliases is None or revived.aliases == ""
    assert revived.description is None
    assert revived.url is None
    assert (
        db.scalar(
            select(func.count())
            .select_from(BrandKbTask)
            .where(
                BrandKbTask.brand_id == brand.id,
                BrandKbTask.trigger_type.like("competitor_%"),
            )
        )
        == 0
    )


def test_sync_watched_competitors_rejects_cross_tenant(db, auth_context, project):
    from app.geo_generate.competitors.service import sync_watched_competitors

    auth_context(tenant_id=200)
    with pytest.raises(BusinessException) as exc:
        sync_watched_competitors(db, project_id=project.id)
    assert exc.value.code == 40400


def test_sync_official_domain_without_scheme_yields_null_url(client, db, project):
    brand = _seed_configured_competitor_brand(
        db,
        project_id=project.id,
        aliases=["乌镇"],
        description="描述",
        official_domain="wuzhen.example.com",
    )
    response = client.post(_sync_url(project.id))
    assert response.json()["code"] == 0
    data = response.json()["data"]
    assert data["created_count"] == 1
    assert data["items"][0]["brand_id"] == brand.id
    assert data["items"][0]["url"] is None
    kb = competitor_kb_repo.get_by_brand_id(db, brand.id)
    assert kb is not None
    assert kb.url is None
    assert "竞品URL" not in kb.vector_content


def test_sync_drops_alias_containing_comma(client, db, project):
    brand = _seed_configured_competitor_brand(
        db,
        project_id=project.id,
        aliases=["乌镇", "A,B", "Wuzhen"],
        description=None,
        official_domain="https://wuzhen.example.com",
    )
    response = client.post(_sync_url(project.id))
    assert response.json()["code"] == 0
    data = response.json()["data"]
    assert data["created_count"] == 1
    assert data["items"][0]["brand_id"] == brand.id
    assert data["items"][0]["aliases"] == ["乌镇", "Wuzhen"]


def test_sync_empty_config_returns_zero_counts(client, project):
    response = client.post(_sync_url(project.id))
    assert response.json()["code"] == 0
    data = response.json()["data"]
    assert data["created_count"] == 0
    assert data["reactivated_count"] == 0
    assert data["skipped_count"] == 0
    assert data["items"] == []


def test_list_competitors_does_not_auto_sync_when_empty(client, db, project):
    _seed_configured_competitor_brand(
        db,
        project_id=project.id,
        aliases=["乌镇"],
        description="监测侧描述",
        official_domain="https://wuzhen.example.com",
    )
    response = client.get(f"/api/geo-generate/projects/{project.id}/competitors")
    assert response.json()["code"] == 0
    assert response.json()["data"]["total"] == 0
    assert response.json()["data"]["items"] == []
    assert (
        db.scalar(
            select(func.count())
            .select_from(CompetitorKb)
            .where(CompetitorKb.project_id == project.id)
        )
        == 0
    )


def test_update_competitor_stamps_updated_by(db, project, auth_context, client):
    """鉴权开启时编辑竞品刷新 updated_by（创建走匿名上下文，created_by 留空）。"""
    created = client.post(
        f"/api/geo-generate/projects/{project.id}/competitors",
        json={"brand_name": "乌镇景区", "aliases": ["乌镇"], "url": "https://example.com"},
    ).json()["data"]
    auth_context(tenant_id=100, actor_id=1001)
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
    kb = db.get(CompetitorKb, created["competitor_kb_id"])
    assert kb.updated_by == 1001
