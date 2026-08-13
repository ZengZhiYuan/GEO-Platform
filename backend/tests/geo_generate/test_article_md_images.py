"""文章 MD 图片占位符保存：解析、仓储反查、快照合并与 API 契约测试。"""

from __future__ import annotations

from app.geo_generate.assets.models import KbImage, KbImageGroup
from app.geo_generate.assets import repo_images as image_repo
from app.geo_generate.articles import service as article_service
from app.geo_monitoring.models import Brand


def test_extract_oss_ids_order_and_dedup():
    md = "开头 ![OssImage](oss://A) 中间 ![OssImage](oss://B) 重复 ![OssImage](oss://A)"
    assert article_service.extract_oss_ids_from_markdown(md) == ["A", "B"]


def test_extract_ignores_other_markdown_images():
    md = "![普通图](oss://X) ![OssImage](http://y) ![OssImage](oss://Z) 相对 ![](img/a.png)"
    assert article_service.extract_oss_ids_from_markdown(md) == ["Z"]


def test_extract_empty_capture_and_no_placeholder():
    assert article_service.extract_oss_ids_from_markdown("![OssImage](oss://) 正文") == []
    assert article_service.extract_oss_ids_from_markdown("纯文本无图片") == []


def test_list_active_by_oss_ids_filters_project_brand_and_deleted(db, target_brand):
    competitor = Brand(
        project_id=target_brand.project_id,
        brand_name="竞品过滤用",
        brand_type="competitor",
        status="active",
        tenant_id=target_brand.tenant_id,
    )
    db.add(competitor)
    db.flush()

    alive = KbImage(
        project_id=target_brand.project_id,
        brand_id=target_brand.id,
        file_name="alive.webp",
        oss_id="OSS-MD-ALIVE",
    )
    other_brand = KbImage(
        project_id=target_brand.project_id,
        brand_id=competitor.id,
        file_name="other.webp",
        oss_id="OSS-MD-OTHER",
    )
    deleted = KbImage(
        project_id=target_brand.project_id,
        brand_id=target_brand.id,
        file_name="deleted.webp",
        oss_id="OSS-MD-DELETED",
    )
    db.add_all([alive, other_brand, deleted])
    db.flush()
    image_repo.soft_delete_image(db, deleted)
    db.commit()

    rows = image_repo.list_active_by_oss_ids(
        db,
        project_id=target_brand.project_id,
        brand_id=target_brand.id,
        oss_ids=["OSS-MD-ALIVE", "OSS-MD-OTHER", "OSS-MD-DELETED"],
    )
    assert [row.oss_id for row in rows] == ["OSS-MD-ALIVE"]


def test_list_active_by_oss_ids_empty_returns_empty(db, target_brand):
    assert (
        image_repo.list_active_by_oss_ids(
            db,
            project_id=target_brand.project_id,
            brand_id=target_brand.id,
            oss_ids=[],
        )
        == []
    )


def test_merge_keeps_md_first_then_legacy(db, target_brand):
    group = KbImageGroup(
        project_id=target_brand.project_id,
        name="示例分组",
        sort_order=0,
    )
    db.add(group)
    db.flush()
    md_img = KbImage(
        project_id=target_brand.project_id,
        brand_id=target_brand.id,
        group_id=group.id,
        file_name="md.webp",
        oss_id="OSS-MD-NEW",
    )
    db.add(md_img)
    db.commit()
    db.refresh(md_img)

    snapshot = [
        {
            "id": 1001,
            "oss_id": "OSS-LEGACY-1",
            "file_name": "a.webp",
            "group_id": None,
            "group_name": None,
        },
        {
            "id": 1002,
            "oss_id": "OSS-LEGACY-2",
            "file_name": "b.webp",
            "group_id": None,
            "group_name": None,
        },
    ]
    merged = article_service.merge_image_snapshot_with_markdown(
        db,
        project_id=target_brand.project_id,
        brand_id=target_brand.id,
        current_snapshot=snapshot,
        markdown=f"正文 ![OssImage](oss://{md_img.oss_id}) 结尾",
    )
    assert [item["id"] for item in merged] == [md_img.id, 1001, 1002]
    first = merged[0]
    assert set(first.keys()) == {"id", "oss_id", "file_name", "group_id", "group_name"}
    assert first["id"] == md_img.id
    assert first["oss_id"] == md_img.oss_id
    assert first["file_name"] == "md.webp"
    assert first["group_id"] == group.id
    assert first["group_name"] == "示例分组"


def test_merge_skips_illegal_oss_id_and_dedup_same_image(db, target_brand):
    competitor = Brand(
        project_id=target_brand.project_id,
        brand_name="竞品越权用",
        brand_type="competitor",
        status="active",
        tenant_id=target_brand.tenant_id,
    )
    db.add(competitor)
    db.flush()
    legacy = KbImage(
        project_id=target_brand.project_id,
        brand_id=target_brand.id,
        file_name="legacy.webp",
        oss_id="OSS-MD-LEGACY",
    )
    deleted = KbImage(
        project_id=target_brand.project_id,
        brand_id=target_brand.id,
        file_name="deleted.webp",
        oss_id="OSS-MD-DELETED",
    )
    cross_brand = KbImage(
        project_id=target_brand.project_id,
        brand_id=competitor.id,
        file_name="cross.webp",
        oss_id="OSS-MD-CROSS",
    )
    db.add_all([legacy, deleted, cross_brand])
    db.flush()
    image_repo.soft_delete_image(db, deleted)
    db.commit()
    db.refresh(legacy)

    md = (
        f"![OssImage](oss://{legacy.oss_id}) "
        f"![OssImage](oss://{deleted.oss_id}) "
        f"![OssImage](oss://{cross_brand.oss_id})"
    )
    snapshot = [
        {
            "id": legacy.id,
            "oss_id": legacy.oss_id,
            "file_name": "legacy.webp",
            "group_id": None,
            "group_name": None,
        }
    ]
    merged = article_service.merge_image_snapshot_with_markdown(
        db,
        project_id=target_brand.project_id,
        brand_id=target_brand.id,
        current_snapshot=snapshot,
        markdown=md,
    )
    assert [item["id"] for item in merged] == [legacy.id]
    assert merged[0]["oss_id"] == legacy.oss_id


def test_merge_no_placeholder_keeps_snapshot(db, target_brand):
    snapshot = [
        {
            "id": 7,
            "oss_id": "OSS-LEGACY-7",
            "file_name": "keep.webp",
            "group_id": None,
            "group_name": None,
        }
    ]
    merged = article_service.merge_image_snapshot_with_markdown(
        db,
        project_id=target_brand.project_id,
        brand_id=target_brand.id,
        current_snapshot=snapshot,
        markdown="纯文本无图片",
    )
    assert merged == snapshot
