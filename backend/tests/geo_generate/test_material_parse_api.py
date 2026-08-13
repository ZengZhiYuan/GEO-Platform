"""素材解析链路 API：pending/parse_failed → ready，超时回收与失败路径。"""

from __future__ import annotations

import hashlib
from datetime import timedelta
from io import BytesIO

import pytest
from docx import Document
from sqlalchemy import func, select

from app.core.timezone import now_store
from app.geo_generate.tasks.models import BrandKbTask
from app.geo_generate.materials.models import BrandMaterial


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


def _parse(
    client,
    project_id: int,
    material_id: int,
    *,
    content: bytes = b"hello parse content",
    filename: str = "brief.txt",
    content_type: str = "text/plain",
    omit_file: bool = False,
):
    url = (
        f"/api/geo-generate/projects/{project_id}"
        f"/brand-kb/materials/{material_id}/parse"
    )
    if omit_file:
        return client.post(url)
    return client.post(
        url,
        files={"file": (filename, content, content_type)},
    )


def _minimal_docx_bytes(*, paragraph: str = "docx parse content") -> bytes:
    document = Document()
    document.add_paragraph(paragraph)
    buffer = BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def test_parse_pending_markdown_to_ready(client, db, target_brand):
    md_text = "# Brand Brief\n\nMarkdown **body** for parse."
    row = BrandMaterial(
        project_id=target_brand.project_id,
        brand_id=target_brand.id,
        name="brief.md",
        material_type="markdown",
        file_size_bytes=len(md_text.encode("utf-8")),
        oss_id="OSS-PARSE-MD",
        status="pending",
    )
    db.add(row)
    db.commit()
    db.refresh(row)

    body = _parse(
        client,
        row.project_id,
        row.id,
        content=md_text.encode("utf-8"),
        filename="brief.md",
        content_type="text/markdown",
    ).json()

    assert body["code"] == 0
    data = body["data"]
    assert data["status"] == "ready"
    assert "Brand Brief" in data["parsed_content"]
    assert "Markdown body for parse." in data["parsed_content"]
    assert data["content_hash"] == hashlib.sha256(
        data["parsed_content"].encode("utf-8")
    ).hexdigest()
    assert data["parsed_at"] is not None
    assert data["error_message"] is None
    db.refresh(row)
    assert row.status == "ready"
    vec_tasks = db.scalars(
        select(BrandKbTask).where(BrandKbTask.task_type == "material_vectorize")
    ).all()
    assert len(vec_tasks) == 1
    assert vec_tasks[0].status == "success"
    assert row.vector_raw_id is not None


def test_parse_pending_docx_to_ready(client, db, target_brand):
    docx_text = "docx parse content"
    docx_bytes = _minimal_docx_bytes(paragraph=docx_text)
    row = BrandMaterial(
        project_id=target_brand.project_id,
        brand_id=target_brand.id,
        name="brief.docx",
        material_type="docx",
        file_size_bytes=len(docx_bytes),
        oss_id="OSS-PARSE-DOCX",
        status="pending",
    )
    db.add(row)
    db.commit()
    db.refresh(row)

    body = _parse(
        client,
        row.project_id,
        row.id,
        content=docx_bytes,
        filename="brief.docx",
        content_type=(
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        ),
    ).json()

    assert body["code"] == 0
    data = body["data"]
    assert data["status"] == "ready"
    assert data["parsed_content"] == docx_text
    assert data["content_hash"] == hashlib.sha256(docx_text.encode("utf-8")).hexdigest()
    assert data["parsed_at"] is not None
    assert data["error_message"] is None
    db.refresh(row)
    assert row.status == "ready"
    vec_tasks = db.scalars(
        select(BrandKbTask).where(BrandKbTask.task_type == "material_vectorize")
    ).all()
    assert len(vec_tasks) == 1
    assert vec_tasks[0].status == "success"
    assert row.vector_raw_id is not None


def test_parse_pending_to_ready(client, db, pending_txt_material):
    expected_text = "hello parse content"
    expected_hash = hashlib.sha256(expected_text.encode("utf-8")).hexdigest()

    body = _parse(
        client, pending_txt_material.project_id, pending_txt_material.id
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
    assert pending_txt_material.vector_raw_id is not None
    assert (
        db.scalar(
            select(func.count())
            .select_from(BrandKbTask)
            .where(BrandKbTask.task_type == "material_vectorize")
        )
        == 1
    )


def test_parse_failed_retry_via_parse(client, db, parse_failed_txt_material):
    body = _parse(
        client, parse_failed_txt_material.project_id, parse_failed_txt_material.id
    ).json()

    assert body["code"] == 0
    assert body["data"]["status"] == "ready"
    assert body["data"]["parsed_content"] == "hello parse content"
    assert body["data"]["error_message"] is None
    db.refresh(parse_failed_txt_material)
    assert parse_failed_txt_material.status == "ready"
    assert parse_failed_txt_material.vector_raw_id is not None
    assert (
        db.scalar(
            select(func.count())
            .select_from(BrandKbTask)
            .where(BrandKbTask.task_type == "material_vectorize")
        )
        == 1
    )


def test_parse_rejects_empty_file(client, db, pending_txt_material):
    body = _parse(
        client,
        pending_txt_material.project_id,
        pending_txt_material.id,
        content=b"",
    ).json()

    assert body["code"] == 422
    db.refresh(pending_txt_material)
    assert pending_txt_material.status == "pending"


def test_parse_rejects_missing_file(client, db, pending_txt_material):
    body = _parse(
        client,
        pending_txt_material.project_id,
        pending_txt_material.id,
        omit_file=True,
    ).json()

    assert body["code"] == 422
    db.refresh(pending_txt_material)
    assert pending_txt_material.status == "pending"


def test_parse_ready_rejected(client, ready_material):
    body = _parse(
        client, ready_material.project_id, ready_material.id
    ).json()
    assert body["code"] == 40941


def test_parse_used_rejected(client, db, target_brand):
    """SPEC §4.5：used 不可进入 POST .../parse → 40941。"""
    row = BrandMaterial(
        project_id=target_brand.project_id,
        brand_id=target_brand.id,
        name="used.txt",
        material_type="txt",
        file_size_bytes=10,
        oss_id="OSS-USED-PARSE",
        status="used",
        content_hash="u" * 64,
        parsed_content="已使用素材",
    )
    db.add(row)
    db.commit()
    db.refresh(row)

    body = _parse(client, row.project_id, row.id).json()
    assert body["code"] == 40941


def test_parse_busy_parsing_rejected(client, db, target_brand):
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

    body = _parse(client, row.project_id, row.id).json()
    assert body["code"] == 40941


def test_parse_stale_parsing_reclaimed(client, db, target_brand, monkeypatch):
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

    body = _parse(client, row.project_id, row.id).json()
    assert body["code"] == 0
    assert body["data"]["status"] == "ready"
    assert body["data"]["parsed_content"] == "hello parse content"
    get_settings.cache_clear()


def test_parse_unsupported_type_parse_failed(client, db, target_brand):
    row = BrandMaterial(
        project_id=target_brand.project_id,
        brand_id=target_brand.id,
        name="unsupported.pdf",
        material_type="pdf",
        file_size_bytes=100,
        oss_id="OSS-PDF",
        status="pending",
    )
    db.add(row)
    db.commit()
    db.refresh(row)

    body = _parse(
        client,
        row.project_id,
        row.id,
        content=b"%PDF-1.4 fake",
        filename="unsupported.pdf",
        content_type="application/pdf",
    ).json()

    assert body["code"] == 0
    assert body["data"]["status"] == "parse_failed"
    assert body["data"]["error_message"]
    db.refresh(row)
    assert row.status == "parse_failed"


def test_parse_cross_project_404(client, pending_txt_material, other_project):
    body = _parse(
        client, other_project.id, pending_txt_material.id
    ).json()
    assert body["code"] == 40400


def test_parse_retry_route_gone(client, pending_txt_material):
    response = client.post(
        f"/api/geo-generate/projects/{pending_txt_material.project_id}"
        f"/brand-kb/materials/{pending_txt_material.id}/parse-retry"
    )
    assert response.status_code == 404


def test_parse_stale_reclaim_refreshes_updated_at_blocks_second(
    client, db, target_brand, monkeypatch
):
    """超时回收必须刷新 updated_at；回收后窗口内二次进入解析 → 40941。"""
    monkeypatch.setenv("GEO_GENERATE_MATERIAL_PARSE_STALE_SECONDS", "60")
    from app.core.config import get_settings
    from app.core.exceptions import BusinessException
    from app.geo_generate.materials.service import _assert_can_enter_parse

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

    def parse_and_probe(*, material_type: str, content: bytes, file_name: str) -> str:
        db.refresh(row)
        seen["status"] = row.status
        seen["updated_at"] = row.updated_at
        # 认领已提交且刷新 updated_at：窗口内不可再次进入
        with pytest.raises(BusinessException) as exc:
            _assert_can_enter_parse(row, allow_stale_reclaim=True)
        seen["second_code"] = exc.value.code
        return content.decode("utf-8")

    monkeypatch.setattr(
        "app.geo_generate.materials.service.default_parse_material_content",
        parse_and_probe,
    )

    body = _parse(client, row.project_id, row.id).json()
    assert body["code"] == 0
    assert body["data"]["status"] == "ready"
    assert seen["status"] == "parsing"
    assert seen["updated_at"] > stale_updated_at
    assert seen["second_code"] == 40941
    get_settings.cache_clear()


def test_parse_finalize_rejects_newer_reclaim(
    client, db, target_brand, monkeypatch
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

    def parse_and_reclaim(*, material_type: str, content: bytes, file_name: str) -> str:
        db.refresh(row)
        assert row.status == "parsing"
        # 模拟另一请求回收认领：刷新 updated_at 世代
        row.updated_at = now_store() + timedelta(seconds=1)
        db.add(row)
        db.commit()
        return "hello from loser"

    monkeypatch.setattr(
        "app.geo_generate.materials.service.default_parse_material_content",
        parse_and_reclaim,
    )

    body = _parse(client, row.project_id, row.id).json()
    assert body["code"] == 40941
    db.refresh(row)
    assert row.status == "parsing"
    assert row.parsed_content is None
    get_settings.cache_clear()
