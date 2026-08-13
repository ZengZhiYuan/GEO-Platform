"""文章详情 oss_ids：仓储过滤、快照解析与 API 契约。"""

from __future__ import annotations

from app.geo_generate.assets.models import KbImage
from app.geo_generate.assets import repo_images as image_repo
from app.geo_generate.articles import service as article_service
from app.geo_monitoring.models import Brand


def test_list_active_by_ids_filters_project_brand_and_deleted(db, target_brand):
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
        file_name="a.webp",
        oss_id="OSS-A",
    )
    other_brand = KbImage(
        project_id=target_brand.project_id,
        brand_id=competitor.id,
        file_name="b.webp",
        oss_id="OSS-B",
    )
    deleted = KbImage(
        project_id=target_brand.project_id,
        brand_id=target_brand.id,
        file_name="c.webp",
        oss_id="OSS-C",
    )
    db.add_all([alive, other_brand, deleted])
    db.flush()
    image_repo.soft_delete_image(db, deleted)
    db.commit()

    rows = image_repo.list_active_by_ids(
        db,
        project_id=target_brand.project_id,
        brand_id=target_brand.id,
        image_ids=[alive.id, other_brand.id, deleted.id],
    )
    assert [r.id for r in rows] == [alive.id]


def test_list_active_by_ids_empty_ids_returns_empty(db, target_brand):
    assert (
        image_repo.list_active_by_ids(
            db,
            project_id=target_brand.project_id,
            brand_id=target_brand.id,
            image_ids=[],
        )
        == []
    )


def test_extract_image_ids_order_dedupe_and_compat():
    assert article_service.extract_image_ids(
        [
            {"id": 3},
            {"image_id": 1},
            {"id": 3},
            {"id": "2"},
            {"id": -1},
            "x",
            {"id": None},
            {"id": "0"},
        ]
    ) == [3, 1, 2]
    assert article_service.extract_image_ids(None) == []
    assert article_service.extract_image_ids({"id": 1}) == []


def test_resolve_article_oss_ids_skips_missing(db, target_brand):
    first = KbImage(
        project_id=target_brand.project_id,
        brand_id=target_brand.id,
        file_name="first.webp",
        oss_id="OSS-FIRST",
    )
    second = KbImage(
        project_id=target_brand.project_id,
        brand_id=target_brand.id,
        file_name="second.webp",
        oss_id="OSS-SECOND",
    )
    db.add_all([first, second])
    db.commit()
    db.refresh(first)
    db.refresh(second)

    oss_ids = article_service.resolve_article_oss_ids(
        db,
        project_id=target_brand.project_id,
        brand_id=target_brand.id,
        image_snapshot=[
            {"id": second.id},
            {"id": 999999},
            {"id": first.id},
            {"id": second.id},
        ],
    )
    assert oss_ids == ["OSS-SECOND", "OSS-FIRST"]
