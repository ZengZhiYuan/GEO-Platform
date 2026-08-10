"""品牌形象 API：GET/PUT profile 契约与 Logo OSS 编排。"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.geo_monitoring.models import Brand, MonitorProject


@pytest.fixture
def project(db):
    """含目标品牌的项目，预置 name/description/logo_oss_id。"""
    row = MonitorProject(project_name="品牌形象API项目", status="active", tenant_id=100)
    db.add(row)
    db.flush()
    brand = Brand(
        project_id=row.id,
        brand_name="目标品牌",
        brand_type="target",
        status="active",
        description="初始品牌介绍",
        logo_oss_id="OSS-LOGO-OLD",
        tenant_id=100,
    )
    db.add(brand)
    db.commit()
    db.refresh(row)
    return row


def _profile_url(project_id: int) -> str:
    return f"/api/geo-generate/projects/{project_id}/brand-kb/profile"


def _target_brand(db, project_id: int) -> Brand:
    return db.scalar(
        select(Brand).where(
            Brand.project_id == project_id,
            Brand.brand_type == "target",
            Brand.is_deleted.is_(False),
        )
    )


def _put_payload(**overrides) -> dict:
    body = {
        "brand_name": "目标品牌",
        "description": "初始品牌介绍",
        "logo_oss_id": "OSS-LOGO-OLD",
    }
    body.update(overrides)
    return body


def test_get_brand_profile_returns_target_fields(client, db, project):
    response = client.get(_profile_url(project.id))
    body = response.json()
    assert body["code"] == 0
    brand = _target_brand(db, project.id)
    data = body["data"]
    assert data["brand_id"] == brand.id
    assert data["project_id"] == project.id
    assert data["brand_name"] == "目标品牌"
    assert data["description"] == "初始品牌介绍"
    assert data["logo_oss_id"] == "OSS-LOGO-OLD"
    assert data["updated_at"]


def test_put_brand_profile_updates_text_without_oss_when_logo_unchanged(
    client, db, project, fake_oss
):
    response = client.put(
        _profile_url(project.id),
        json=_put_payload(
            brand_name="更新后名称",
            description="更新后介绍",
            logo_oss_id="OSS-LOGO-OLD",
        ),
    )
    assert response.json()["code"] == 0
    brand = _target_brand(db, project.id)
    assert brand.brand_name == "更新后名称"
    assert brand.description == "更新后介绍"
    assert brand.logo_oss_id == "OSS-LOGO-OLD"
    fake_oss.confirm_batch.assert_not_called()
    fake_oss.confirm.assert_not_called()
    fake_oss.delete.assert_not_called()


def test_put_brand_profile_replaces_logo_confirms_then_deletes_old(
    client, db, project, fake_oss
):
    brand = _target_brand(db, project.id)
    response = client.put(
        _profile_url(project.id),
        json=_put_payload(logo_oss_id="OSS-LOGO-NEW"),
    )
    assert response.json()["code"] == 0
    db.refresh(brand)
    assert brand.logo_oss_id == "OSS-LOGO-NEW"
    fake_oss.confirm_batch.assert_called_once_with(
        bindings=[(str(brand.id), "OSS-LOGO-NEW")]
    )
    fake_oss.confirm.assert_not_called()
    fake_oss.delete.assert_called_once_with(oss_id="OSS-LOGO-OLD")


def test_put_brand_profile_clear_logo_deletes_old(client, db, project, fake_oss):
    brand = _target_brand(db, project.id)
    response = client.put(
        _profile_url(project.id),
        json=_put_payload(logo_oss_id=None),
    )
    assert response.json()["code"] == 0
    db.refresh(brand)
    assert brand.logo_oss_id is None
    fake_oss.confirm_batch.assert_not_called()
    fake_oss.confirm.assert_not_called()
    fake_oss.delete.assert_called_once_with(oss_id="OSS-LOGO-OLD")


def test_put_brand_profile_confirm_failure_rolls_back(client, db, project, fake_oss):
    brand = _target_brand(db, project.id)
    fake_oss.confirm_batch.side_effect = RuntimeError("confirm failed")
    response = client.put(
        _profile_url(project.id),
        json=_put_payload(
            brand_name="不应落库的名称",
            description="不应落库的介绍",
            logo_oss_id="OSS-LOGO-FAIL",
        ),
    )
    body = response.json()
    assert body["code"] == 50220
    db.refresh(brand)
    assert brand.brand_name == "目标品牌"
    assert brand.description == "初始品牌介绍"
    assert brand.logo_oss_id == "OSS-LOGO-OLD"
    fake_oss.confirm_batch.assert_called_once_with(
        bindings=[(str(brand.id), "OSS-LOGO-FAIL")]
    )
    fake_oss.confirm.assert_not_called()
    fake_oss.delete.assert_not_called()


def test_put_brand_profile_old_delete_failure_still_succeeds(
    client, db, project, failing_oss
):
    brand = _target_brand(db, project.id)
    response = client.put(
        _profile_url(project.id),
        json=_put_payload(logo_oss_id="OSS-LOGO-NEW"),
    )
    assert response.json()["code"] == 0
    db.refresh(brand)
    assert brand.logo_oss_id == "OSS-LOGO-NEW"
    failing_oss.confirm_batch.assert_called_once_with(
        bindings=[(str(brand.id), "OSS-LOGO-NEW")]
    )
    failing_oss.confirm.assert_not_called()
    failing_oss.delete.assert_called_once_with(oss_id="OSS-LOGO-OLD")

def test_put_brand_profile_duplicate_name_40012(client, db, project):
    competitor = Brand(
        project_id=project.id,
        brand_name="竞品同名",
        brand_type="competitor",
        status="active",
        tenant_id=100,
    )
    db.add(competitor)
    db.commit()
    response = client.put(
        _profile_url(project.id),
        json=_put_payload(brand_name="竞品同名"),
    )
    assert response.json()["code"] == 40012


def test_put_brand_profile_soft_deleted_name_conflict_40012_not_50220(
    client, db, project, fake_oss
):
    """软删同名撞唯一约束须 40012，不得被 confirm 路径误报为 50220。"""
    soft = Brand(
        project_id=project.id,
        brand_name="软删占用名",
        brand_type="competitor",
        status="active",
        tenant_id=100,
        is_deleted=True,
    )
    db.add(soft)
    db.commit()

    response = client.put(
        _profile_url(project.id),
        json=_put_payload(brand_name="软删占用名", logo_oss_id="OSS-LOGO-NEW"),
    )
    body = response.json()
    assert body["code"] == 40012
    brand = _target_brand(db, project.id)
    assert brand.brand_name == "目标品牌"
    assert brand.logo_oss_id == "OSS-LOGO-OLD"
    fake_oss.confirm_batch.assert_not_called()
    fake_oss.confirm.assert_not_called()


def test_put_brand_profile_rejects_empty_or_too_long_description(client, project):
    empty = client.put(
        _profile_url(project.id),
        json=_put_payload(description="   "),
    )
    assert empty.json()["code"] == 422

    too_long = client.put(
        _profile_url(project.id),
        json=_put_payload(description="x" * 501),
    )
    assert too_long.json()["code"] == 422

    empty_logo = client.put(
        _profile_url(project.id),
        json=_put_payload(logo_oss_id=""),
    )
    assert empty_logo.json()["code"] == 422


def test_get_brand_profile_404_without_target_brand(client, project_id):
    response = client.get(_profile_url(project_id))
    assert response.json()["code"] == 40400


def test_brand_profile_rejects_cross_tenant(tenant_b_client, project):
    get_body = tenant_b_client.get(_profile_url(project.id)).json()
    assert get_body["code"] == 40400

    put_body = tenant_b_client.put(
        _profile_url(project.id),
        json=_put_payload(brand_name="跨租户不应成功"),
    ).json()
    assert put_body["code"] == 40400


def test_put_brand_profile_rejects_missing_logo_oss_id_key(client, project):
    response = client.put(
        _profile_url(project.id),
        json={"brand_name": "目标品牌", "description": "初始品牌介绍"},
    )
    assert response.json()["code"] == 422
