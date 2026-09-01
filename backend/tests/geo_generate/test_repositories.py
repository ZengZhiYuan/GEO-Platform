"""生成域仓储层测试：素材 / 知识项 / 知识版本 / 统一处理任务 /
竞品 / 图片分组 / 图片 / 链接 / 优化分析。"""

from datetime import datetime, timedelta

import pytest

from app.geo_generate.models import OptimizationAnalysis
from app.geo_generate.repositories import competitor_kb as competitor_repo
from app.geo_generate.repositories import image_groups as image_group_repo
from app.geo_generate.repositories import images as image_repo
from app.geo_generate.repositories import kb_items as kb_item_repo
from app.geo_generate.repositories import kb_revisions as kb_revision_repo
from app.geo_generate.repositories import kb_tasks as kb_task_repo
from app.geo_generate.repositories import links as link_repo
from app.geo_generate.repositories import materials as material_repo
from app.geo_generate.repositories import optimization_analyses as optimization_repo


def _seed_project_and_target(db):
    from app.geo_monitoring.models import Brand, MonitorProject

    project = MonitorProject(project_name="KB测试项目")
    db.add(project)
    db.flush()
    brand = Brand(
        project_id=project.id,
        brand_name="目标品牌",
        brand_type="target",
    )
    db.add(brand)
    db.flush()
    return project, brand


def test_material_create_list_and_soft_delete(db):
    project, brand = _seed_project_and_target(db)
    row = material_repo.create_material(
        db,
        project_id=project.id,
        brand_id=brand.id,
        name="简介.docx",
        material_type="word",
        file_size_bytes=1024,
        oss_id="oss-demo-1",
        status="ready",
    )
    db.commit()

    got = material_repo.get_by_id(db, row.id)
    assert got is not None
    assert got.name == "简介.docx"

    items, total = material_repo.list_materials(
        db,
        project_id=project.id,
        brand_id=brand.id,
        page=1,
        page_size=10,
        keyword="简介",
    )
    assert total == 1
    assert items[0].id == row.id

    material_repo.soft_delete_material(db, got)
    db.commit()
    assert material_repo.get_by_id(db, row.id) is None


def test_material_soft_delete_does_not_change_status(db):
    project, brand = _seed_project_and_target(db)
    row = material_repo.create_material(
        db,
        project_id=project.id,
        brand_id=brand.id,
        name="资料.pdf",
        material_type="pdf",
        file_size_bytes=2048,
        oss_id="oss-demo-2",
        status="ready",
    )
    db.commit()

    material_repo.soft_delete_material(db, row)
    db.commit()

    assert row.status == "ready"
    assert row.is_deleted is True
    assert row.deleted_at is not None


def test_material_list_filters_by_status(db):
    project, brand = _seed_project_and_target(db)
    material_repo.create_material(
        db,
        project_id=project.id,
        brand_id=brand.id,
        name="待解析.docx",
        material_type="word",
        file_size_bytes=100,
        oss_id="oss-demo-3",
        status="pending",
    )
    material_repo.create_material(
        db,
        project_id=project.id,
        brand_id=brand.id,
        name="已就绪.docx",
        material_type="word",
        file_size_bytes=100,
        oss_id="oss-demo-4",
        status="ready",
    )
    db.commit()

    items, total = material_repo.list_materials(
        db,
        project_id=project.id,
        brand_id=brand.id,
        page=1,
        page_size=10,
        status="ready",
    )
    assert total == 1
    assert items[0].name == "已就绪.docx"


def test_material_list_blank_keyword_returns_all(db):
    # 纯空白 keyword 不应退化为 ilike("%%")，而是按未筛选返回全部
    project, brand = _seed_project_and_target(db)
    material_repo.create_material(
        db,
        project_id=project.id,
        brand_id=brand.id,
        name="甲.docx",
        material_type="word",
        file_size_bytes=100,
        oss_id="oss-blank-1",
    )
    material_repo.create_material(
        db,
        project_id=project.id,
        brand_id=brand.id,
        name="乙.pdf",
        material_type="pdf",
        file_size_bytes=200,
        oss_id="oss-blank-2",
    )
    db.commit()

    items, total = material_repo.list_materials(
        db,
        project_id=project.id,
        brand_id=brand.id,
        page=1,
        page_size=10,
        keyword="   ",
    )
    assert total == 2
    assert len(items) == 2


def test_kb_item_create_and_get(db):
    project, brand = _seed_project_and_target(db)
    item = kb_item_repo.create_item(
        db,
        project_id=project.id,
        brand_id=brand.id,
        kb_key="brand_intro",
        title="品牌简介",
    )
    db.commit()

    got = kb_item_repo.get_by_id(db, item.id)
    assert got is not None
    assert got.kb_key == "brand_intro"

    by_key = kb_item_repo.get_by_key(db, project.id, brand.id, "brand_intro")
    assert by_key is not None
    assert by_key.id == item.id

    items = kb_item_repo.list_items(db, project_id=project.id, brand_id=brand.id)
    assert len(items) == 1
    assert items[0].id == item.id

    updated = kb_item_repo.update_item_fields(
        db, got, status="active", current_revision_id=999
    )
    db.commit()
    assert updated.status == "active"
    assert updated.current_revision_id == 999


def test_update_item_fields_rejects_unknown_fields(db):
    # 白名单外的字段（如 is_deleted、id 等受保护字段）应在应用前被拒绝
    project, brand = _seed_project_and_target(db)
    item = kb_item_repo.create_item(
        db,
        project_id=project.id,
        brand_id=brand.id,
        kb_key="brand_intro",
        title="品牌简介",
    )
    db.commit()

    with pytest.raises(ValueError):
        kb_item_repo.update_item_fields(db, item, status="active", is_deleted=True)

    assert item.status == "empty"
    assert item.is_deleted is False


def test_kb_revision_create_and_list_by_item(db):
    project, brand = _seed_project_and_target(db)
    item = kb_item_repo.create_item(
        db,
        project_id=project.id,
        brand_id=brand.id,
        kb_key="brand_slogan",
        title="品牌口号",
    )
    task = kb_task_repo.create_task(
        db,
        project_id=project.id,
        brand_id=brand.id,
        task_type="kb_rebuild",
        trigger_type="ai_summarize",
        input_hash="a" * 64,
    )
    db.commit()

    revision = kb_revision_repo.create_revision(
        db,
        kb_item_id=item.id,
        task_id=task.id,
        origin_type="ai",
        content="口号内容",
        status="ready",
    )
    db.commit()

    got = kb_revision_repo.get_by_id(db, revision.id)
    assert got is not None
    assert got.content == "口号内容"

    revisions = kb_revision_repo.list_by_item(db, item.id)
    assert len(revisions) == 1
    assert revisions[0].id == revision.id


def test_kb_task_create_get_list_and_find_running(db):
    project, brand = _seed_project_and_target(db)
    task = kb_task_repo.create_task(
        db,
        project_id=project.id,
        brand_id=brand.id,
        task_type="kb_rebuild",
        trigger_type="ai_summarize",
        input_hash="b" * 64,
        status="rebuilding",
    )
    db.commit()

    got = kb_task_repo.get_by_id(db, task.id)
    assert got is not None
    assert got.status == "rebuilding"

    items, total = kb_task_repo.list_tasks(
        db,
        project_id=project.id,
        brand_id=brand.id,
        page=1,
        page_size=10,
    )
    assert total == 1
    assert items[0].id == task.id

    filtered_items, filtered_total = kb_task_repo.list_tasks(
        db,
        project_id=project.id,
        brand_id=brand.id,
        task_type="kb_rebuild",
        status="rebuilding",
        page=1,
        page_size=10,
    )
    assert filtered_total == 1
    assert filtered_items[0].id == task.id

    running = kb_task_repo.find_running_task(
        db, project.id, brand.id, "kb_rebuild"
    )
    assert running is not None
    assert running.id == task.id

    not_running = kb_task_repo.find_running_task(
        db, project.id, brand.id, "competitor_vectorize"
    )
    assert not_running is None


def test_competitor_create_get_and_soft_delete(db):
    from app.geo_monitoring.models import Brand

    project, _target = _seed_project_and_target(db)
    competitor = Brand(
        project_id=project.id,
        brand_name="竞品甲",
        brand_type="competitor",
    )
    db.add(competitor)
    db.flush()

    row = competitor_repo.create_competitor_kb(
        db,
        project_id=project.id,
        brand_id=competitor.id,
        aliases=None,
        description=None,
        url="https://rival.example",
        vector_content="竞品甲",
        content_hash="c" * 64,
    )
    db.commit()

    got = competitor_repo.get_by_id(db, row.id)
    assert got is not None
    assert got.brand_id == competitor.id

    by_brand = competitor_repo.get_by_brand_id(db, competitor.id)
    assert by_brand is not None
    assert by_brand.id == row.id

    competitor_repo.soft_delete_competitor_kb(db, got)
    db.commit()
    assert competitor_repo.get_by_id(db, row.id) is None
    assert competitor_repo.get_by_brand_id(db, competitor.id) is None


def test_competitor_list_keyword_matches_name_or_url(db):
    from app.geo_monitoring.models import Brand

    project, _target = _seed_project_and_target(db)
    competitor = Brand(
        project_id=project.id,
        brand_name="乌镇景区",
        brand_type="competitor",
    )
    db.add(competitor)
    db.flush()
    competitor_repo.create_competitor_kb(
        db,
        project_id=project.id,
        brand_id=competitor.id,
        aliases=None,
        description=None,
        url="https://wuzhen.example",
        vector_content="乌镇景区",
        content_hash="a" * 64,
    )
    db.commit()

    by_name, total_name = competitor_repo.list_competitors(
        db, project_id=project.id, page=1, page_size=10, keyword="乌镇"
    )
    by_url, total_url = competitor_repo.list_competitors(
        db, project_id=project.id, page=1, page_size=10, keyword="wuzhen.example"
    )
    no_match, total_no_match = competitor_repo.list_competitors(
        db, project_id=project.id, page=1, page_size=10, keyword="不存在的关键字"
    )
    assert total_name == 1 and by_name[0].brand_id == competitor.id
    assert total_url == 1 and by_url[0].brand_id == competitor.id
    assert total_no_match == 0 and no_match == []


def test_competitor_list_blank_keyword_returns_all(db):
    # 纯空白 keyword 应视为未筛选，返回项目下全部竞品
    from app.geo_monitoring.models import Brand

    project, _target = _seed_project_and_target(db)
    competitor = Brand(
        project_id=project.id,
        brand_name="竞品乙",
        brand_type="competitor",
    )
    db.add(competitor)
    db.flush()
    competitor_repo.create_competitor_kb(
        db,
        project_id=project.id,
        brand_id=competitor.id,
        aliases=None,
        description=None,
        url="https://blank.example",
        vector_content="竞品乙",
        content_hash="d" * 64,
    )
    db.commit()

    items, total = competitor_repo.list_competitors(
        db, project_id=project.id, page=1, page_size=10, keyword="   "
    )
    assert total == 1
    assert items[0].brand_id == competitor.id


def test_image_group_create_find_by_name_and_soft_delete(db):
    project, _brand = _seed_project_and_target(db)
    group = image_group_repo.create_group(
        db, project_id=project.id, name="产品图", sort_order=1
    )
    db.commit()

    got = image_group_repo.get_by_id(db, group.id)
    assert got is not None
    assert got.name == "产品图"

    found = image_group_repo.find_by_name(db, project.id, "产品图")
    assert found is not None
    assert found.id == group.id

    groups = image_group_repo.list_groups(db, project_id=project.id)
    assert len(groups) == 1
    assert groups[0].id == group.id

    image_group_repo.soft_delete_group(db, got)
    db.commit()
    assert image_group_repo.get_by_id(db, group.id) is None
    assert image_group_repo.find_by_name(db, project.id, "产品图") is None
    assert image_group_repo.list_groups(db, project_id=project.id) == []


def test_image_list_filters_by_group_and_all_and_null(db):
    project, brand = _seed_project_and_target(db)
    group = image_group_repo.create_group(db, project_id=project.id, name="分组A")
    db.commit()

    grouped = image_repo.create_image(
        db,
        project_id=project.id,
        brand_id=brand.id,
        group_id=group.id,
        file_name="a.png",
        oss_id="oss-img-1",
    )
    ungrouped = image_repo.create_image(
        db,
        project_id=project.id,
        brand_id=brand.id,
        group_id=None,
        file_name="b.png",
        oss_id="oss-img-2",
    )
    db.commit()

    got = image_repo.get_by_id(db, grouped.id)
    assert got is not None
    assert got.file_name == "a.png"

    all_items, all_total = image_repo.list_images(
        db, project_id=project.id, brand_id=brand.id, page=1, page_size=10
    )
    assert all_total == 2
    assert {item.id for item in all_items} == {grouped.id, ungrouped.id}

    by_group_items, by_group_total = image_repo.list_images(
        db,
        project_id=project.id,
        brand_id=brand.id,
        page=1,
        page_size=10,
        group_id=group.id,
    )
    assert by_group_total == 1
    assert by_group_items[0].id == grouped.id

    null_items, null_total = image_repo.list_images(
        db,
        project_id=project.id,
        brand_id=brand.id,
        page=1,
        page_size=10,
        group_id_is_null=True,
    )
    assert null_total == 1
    assert null_items[0].id == ungrouped.id

    image_repo.soft_delete_image(db, got)
    db.commit()
    assert image_repo.get_by_id(db, grouped.id) is None
    remaining_items, remaining_total = image_repo.list_images(
        db, project_id=project.id, brand_id=brand.id, page=1, page_size=10
    )
    assert remaining_total == 1
    assert remaining_items[0].id == ungrouped.id


def test_image_list_order_by_updated_at_desc_id_desc(db):
    from datetime import timedelta

    from app.core.timezone import now_store

    project, brand = _seed_project_and_target(db)
    img1 = image_repo.create_image(
        db,
        project_id=project.id,
        brand_id=brand.id,
        group_id=None,
        file_name="a.png",
        oss_id="oss-order-1",
    )
    img2 = image_repo.create_image(
        db,
        project_id=project.id,
        brand_id=brand.id,
        group_id=None,
        file_name="b.png",
        oss_id="oss-order-2",
    )
    img3 = image_repo.create_image(
        db,
        project_id=project.id,
        brand_id=brand.id,
        group_id=None,
        file_name="c.png",
        oss_id="oss-order-3",
    )
    db.commit()

    # 新建时 updated_at 相近，按 id DESC 兜底 → 最新创建的排最前
    items, total = image_repo.list_images(
        db, project_id=project.id, brand_id=brand.id, page=1, page_size=10
    )
    assert total == 3
    assert [item.id for item in items] == [img3.id, img2.id, img1.id]

    # 更新最早的 img1，使其 updated_at 最新 → 跃至队首，验证 updated_at 为主排序键
    img1.updated_at = now_store() + timedelta(seconds=5)
    db.add(img1)
    db.commit()
    reordered, _ = image_repo.list_images(
        db, project_id=project.id, brand_id=brand.id, page=1, page_size=10
    )
    assert [item.id for item in reordered] == [img1.id, img3.id, img2.id]


def test_link_create_list_and_soft_delete(db):
    project, brand = _seed_project_and_target(db)
    link = link_repo.create_link(
        db,
        project_id=project.id,
        brand_id=brand.id,
        name="官网",
        url="https://brand.example",
    )
    db.commit()

    got = link_repo.get_by_id(db, link.id)
    assert got is not None
    assert got.name == "官网"

    items, total = link_repo.list_links(
        db, project_id=project.id, brand_id=brand.id, page=1, page_size=10
    )
    assert total == 1
    assert items[0].id == link.id

    link_repo.soft_delete_link(db, got)
    db.commit()
    assert link_repo.get_by_id(db, link.id) is None
    remaining_items, remaining_total = link_repo.list_links(
        db, project_id=project.id, brand_id=brand.id, page=1, page_size=10
    )
    assert remaining_total == 0


# ---------------------------------------------------------------------------
# 优化分析仓储：进行中批次（pending/running）最新一条
# （并入自 test_optimization_analyses_repo_in_progress）
# ---------------------------------------------------------------------------

PERIOD_END = datetime(2026, 8, 8, 6, 0, 0)
PERIOD_START = PERIOD_END - timedelta(days=7)
BASE_CREATED = datetime(2026, 8, 10, 10, 0, 0)


def _create(
    db,
    *,
    project_id: int = 1,
    tenant_id: int | None = 9,
    status: str = "pending",
    created_at: datetime | None = None,
) -> OptimizationAnalysis:
    row = optimization_repo.create_analysis(
        db,
        project_id=project_id,
        target_brand_id=100,
        period_start=PERIOD_START,
        period_end=PERIOD_END,
        monitor_run_ids=[],
        status=status,
        tenant_id=tenant_id,
    )
    if created_at is not None:
        row.created_at = created_at
    db.flush()
    return row


def test_get_in_progress_analysis_none_when_empty(db):
    assert (
        optimization_repo.get_in_progress_analysis(db, project_id=1, tenant_id=9)
        is None
    )


def test_get_in_progress_analysis_prefers_pending_over_succeeded(db):
    _create(db, status="succeeded", created_at=BASE_CREATED + timedelta(hours=2))
    pending = _create(
        db, status="pending", created_at=BASE_CREATED + timedelta(hours=1)
    )
    db.commit()

    found = optimization_repo.get_in_progress_analysis(db, project_id=1, tenant_id=9)
    assert found is not None
    assert found.id == pending.id
    assert found.status == "pending"


def test_get_in_progress_analysis_returns_latest_of_two_pending(db):
    older = _create(db, status="pending", created_at=BASE_CREATED)
    newer = _create(
        db, status="pending", created_at=BASE_CREATED + timedelta(minutes=5)
    )
    db.commit()

    found = optimization_repo.get_in_progress_analysis(db, project_id=1)
    assert found is not None
    assert found.id == newer.id
    assert found.id != older.id


def test_get_in_progress_analysis_skips_deleted_and_other_tenant(db):
    deleted = _create(
        db, status="running", created_at=BASE_CREATED + timedelta(hours=3)
    )
    deleted.is_deleted = True
    other_tenant = _create(
        db,
        status="pending",
        tenant_id=99,
        created_at=BASE_CREATED + timedelta(hours=2),
    )
    mine = _create(
        db, status="running", created_at=BASE_CREATED + timedelta(hours=1)
    )
    db.commit()

    found = optimization_repo.get_in_progress_analysis(db, project_id=1, tenant_id=9)
    assert found is not None
    assert found.id == mine.id
    assert found.id not in {deleted.id, other_tenant.id}
