"""素材解析链路 API：pending/parse_failed → ready，超时回收与失败路径。"""

from __future__ import annotations

import hashlib
from datetime import timedelta
from unittest.mock import Mock

import pytest
from sqlalchemy import func, select

from app.core.timezone import now_store
from app.geo_generate.models import BrandKbTask, BrandMaterial


@pytest.fixture
def fake_download(client):
    """注入可返回字节的素材下载函数（覆盖默认占位）。"""
    from app.geo_generate.api.deps import get_material_downloader
    from app.main import app

    downloader = Mock(return_value=b"hello parse content")
    app.dependency_overrides[get_material_downloader] = lambda: downloader
    return downloader


@pytest.fixture
def pending_txt_material(db, target_brand):
    row = BrandMaterial(
        project_id=target_brand.project_id,
        brand_id=target_brand.id,
        name="brief.txt",
        material_type="txt",
        file_size_bytes=20,
        oss_id="OSS-PARSE-TXT",
        status="pending",
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


@pytest.fixture
def parse_failed_txt_material(db, target_brand):
    row = BrandMaterial(
        project_id=target_brand.project_id,
        brand_id=target_brand.id,
        name="retry.txt",
        material_type="txt",
        file_size_bytes=20,
        oss_id="OSS-PARSE-RETRY",
        status="parse_failed",
        error_message="previous boom",
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


@pytest.fixture
def other_project(db):
    from app.geo_monitoring.models import Brand, MonitorProject

    project = MonitorProject(project_name="其他项目-parse", status="active", tenant_id=100)
    db.add(project)
    db.flush()
    brand = Brand(
        project_id=project.id,
        brand_name="其他目标品牌-parse",
        brand_type="target",
        status="active",
    )
    db.add(brand)
    db.commit()
    db.refresh(project)
    return project


def _parse_url(project_id: int, material_id: int) -> str:
    return (
        f"/api/geo-generate/projects/{project_id}"
        f"/brand-kb/materials/{material_id}/parse"
    )


def _retry_url(project_id: int, material_id: int) -> str:
    return (
        f"/api/geo-generate/projects/{project_id}"
        f"/brand-kb/materials/{material_id}/parse-retry"
    )


def test_parse_pending_to_ready(client, db, pending_txt_material, fake_download):
    expected_text = "hello parse content"
    expected_hash = hashlib.sha256(expected_text.encode("utf-8")).hexdigest()

    body = client.post(
        _parse_url(pending_txt_material.project_id, pending_txt_material.id)
    ).json()

    assert body["code"] == 0
    data = body["data"]
    assert data["status"] == "ready"
    assert data["parsed_content"] == expected_text
    assert data["content_hash"] == expected_hash
    assert len(data["content_hash"]) == 64
    assert data["parsed_at"] is not None
    assert data["error_message"] is None

    db.refresh(pending_txt_material)
    assert pending_txt_material.status == "ready"
    assert pending_txt_material.parsed_content == expected_text
    assert pending_txt_material.content_hash == expected_hash
    assert pending_txt_material.parsed_at is not None
    fake_download.assert_called_once_with("OSS-PARSE-TXT")
    assert db.scalar(select(func.count()).select_from(BrandKbTask)) == 0


def test_parse_retry_failed_to_ready(client, db, parse_failed_txt_material, fake_download):
    body = client.post(
        _retry_url(parse_failed_txt_material.project_id, parse_failed_txt_material.id)
    ).json()

    assert body["code"] == 0
    assert body["data"]["status"] == "ready"
    assert body["data"]["parsed_content"] == "hello parse content"
    assert body["data"]["error_message"] is None
    db.refresh(parse_failed_txt_material)
    assert parse_failed_txt_material.status == "ready"
    assert db.scalar(select(func.count()).select_from(BrandKbTask)) == 0


def test_parse_rejects_ready(client, ready_material, fake_download):
    body = client.post(
        _parse_url(ready_material.project_id, ready_material.id)
    ).json()
    assert body["code"] == 40941
    fake_download.assert_not_called()


def test_parse_rejects_unexpired_parsing(client, db, target_brand, fake_download):
    row = BrandMaterial(
        project_id=target_brand.project_id,
        brand_id=target_brand.id,
        name="busy.txt",
        material_type="txt",
        file_size_bytes=10,
        oss_id="OSS-BUSY",
        status="parsing",
    )
    db.add(row)
    db.commit()
    db.refresh(row)

    body = client.post(_parse_url(row.project_id, row.id)).json()
    assert body["code"] == 40941
    fake_download.assert_not_called()


def test_parse_reclaims_stale_parsing(client, db, target_brand, fake_download, monkeypatch):
    monkeypatch.setenv("GEO_GENERATE_MATERIAL_PARSE_STALE_SECONDS", "60")
    from app.core.config import get_settings

    get_settings.cache_clear()

    row = BrandMaterial(
        project_id=target_brand.project_id,
        brand_id=target_brand.id,
        name="stale.txt",
        material_type="txt",
        file_size_bytes=10,
        oss_id="OSS-STALE",
        status="parsing",
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    row.updated_at = now_store() - timedelta(seconds=120)
    db.add(row)
    db.commit()
    db.refresh(row)

    body = client.post(_parse_url(row.project_id, row.id)).json()
    assert body["code"] == 0
    assert body["data"]["status"] == "ready"
    assert body["data"]["parsed_content"] == "hello parse content"
    fake_download.assert_called_once_with("OSS-STALE")
    get_settings.cache_clear()


def test_parse_download_unavailable_to_parse_failed(client, db, pending_txt_material):
    """默认下载占位不可用 → parse_failed，保留 error_message。"""
    body = client.post(
        _parse_url(pending_txt_material.project_id, pending_txt_material.id)
    ).json()

    assert body["code"] == 0
    assert body["data"]["status"] == "parse_failed"
    assert body["data"]["error_message"]
    db.refresh(pending_txt_material)
    assert pending_txt_material.status == "parse_failed"
    assert pending_txt_material.error_message
    assert db.scalar(select(func.count()).select_from(BrandKbTask)) == 0


def test_parse_empty_text_to_parse_failed(client, db, pending_txt_material, fake_download):
    fake_download.return_value = b"   \r\n  "

    body = client.post(
        _parse_url(pending_txt_material.project_id, pending_txt_material.id)
    ).json()

    assert body["code"] == 0
    assert body["data"]["status"] == "parse_failed"
    assert body["data"]["error_message"]
    assert body["data"]["parsed_content"] is None
    db.refresh(pending_txt_material)
    assert pending_txt_material.status == "parse_failed"


def test_parse_rejects_cross_project(client, pending_txt_material, other_project, fake_download):
    body = client.post(
        _parse_url(other_project.id, pending_txt_material.id)
    ).json()
    assert body["code"] == 40400
    fake_download.assert_not_called()


def test_parse_retry_rejects_stale_parsing(client, db, target_brand, fake_download, monkeypatch):
    """parse-retry 不回收超时 parsing，仅 /parse 可回收。"""
    monkeypatch.setenv("GEO_GENERATE_MATERIAL_PARSE_STALE_SECONDS", "60")
    from app.core.config import get_settings

    get_settings.cache_clear()

    row = BrandMaterial(
        project_id=target_brand.project_id,
        brand_id=target_brand.id,
        name="stale-retry.txt",
        material_type="txt",
        file_size_bytes=10,
        oss_id="OSS-STALE-RETRY",
        status="parsing",
        error_message=None,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    row.updated_at = now_store() - timedelta(seconds=120)
    db.add(row)
    db.commit()

    body = client.post(_retry_url(row.project_id, row.id)).json()
    assert body["code"] == 40941
    fake_download.assert_not_called()
    get_settings.cache_clear()


def test_parse_retry_rejects_pending(client, pending_txt_material, fake_download):
    """parse-retry 仅允许 parse_failed，pending 必须 40941。"""
    body = client.post(
        _retry_url(pending_txt_material.project_id, pending_txt_material.id)
    ).json()
    assert body["code"] == 40941
    fake_download.assert_not_called()


def test_parse_stale_reclaim_refreshes_updated_at_blocks_second(
    client, db, target_brand, fake_download, monkeypatch
):
    """超时回收必须刷新 updated_at；回收后窗口内二次进入解析 → 40941。"""
    monkeypatch.setenv("GEO_GENERATE_MATERIAL_PARSE_STALE_SECONDS", "60")
    from app.core.config import get_settings
    from app.core.exceptions import BusinessException
    from app.geo_generate.services.materials import _assert_can_enter_parse

    get_settings.cache_clear()

    row = BrandMaterial(
        project_id=target_brand.project_id,
        brand_id=target_brand.id,
        name="stale-refresh.txt",
        material_type="txt",
        file_size_bytes=10,
        oss_id="OSS-STALE-REFRESH",
        status="parsing",
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    stale_updated_at = now_store() - timedelta(seconds=120)
    row.updated_at = stale_updated_at
    db.add(row)
    db.commit()
    db.refresh(row)

    seen: dict = {}

    def download_and_probe(oss_id: str) -> bytes:
        db.refresh(row)
        seen["status"] = row.status
        seen["updated_at"] = row.updated_at
        # 认领已提交且刷新 updated_at：窗口内不可再次进入（避免嵌套 HTTP 锁死）
        with pytest.raises(BusinessException) as exc:
            _assert_can_enter_parse(row, allow_stale_reclaim=True)
        seen["second_code"] = exc.value.code
        return b"hello parse content"

    fake_download.side_effect = download_and_probe

    body = client.post(_parse_url(row.project_id, row.id)).json()
    assert body["code"] == 0
    assert body["data"]["status"] == "ready"
    assert seen["status"] == "parsing"
    assert seen["updated_at"] > stale_updated_at
    assert seen["second_code"] == 40941
    get_settings.cache_clear()


def test_parse_finalize_rejects_newer_reclaim(
    client, db, target_brand, fake_download, monkeypatch
):
    """终态写入前若认领世代被覆盖，不得覆写，返回 40941。"""
    monkeypatch.setenv("GEO_GENERATE_MATERIAL_PARSE_STALE_SECONDS", "60")
    from app.core.config import get_settings

    get_settings.cache_clear()

    row = BrandMaterial(
        project_id=target_brand.project_id,
        brand_id=target_brand.id,
        name="race.txt",
        material_type="txt",
        file_size_bytes=10,
        oss_id="OSS-RACE",
        status="pending",
    )
    db.add(row)
    db.commit()
    db.refresh(row)

    def download_and_reclaim(oss_id: str) -> bytes:
        db.refresh(row)
        assert row.status == "parsing"
        # 模拟另一请求回收认领：刷新 updated_at 世代
        row.updated_at = now_store() + timedelta(seconds=1)
        db.add(row)
        db.commit()
        return b"hello from loser"

    fake_download.side_effect = download_and_reclaim

    body = client.post(_parse_url(row.project_id, row.id)).json()
    assert body["code"] == 40941
    db.refresh(row)
    assert row.status == "parsing"
    assert row.parsed_content is None
    get_settings.cache_clear()
