"""实时文章生成上下文：全部品牌文本知识 + 最新可用骨架（无旧 run 回退）。"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import func, select

from app.core.timezone import now_store
from app.geo_generate.models import (
    BrandKbItem,
    BrandMaterial,
    CompetitorKb,
    KbImage,
    KbLink,
    SkeletonAnalysisRun,
    SkeletonArticleGuide,
    SkeletonTask,
)
from app.geo_generate.repositories import articles as article_repo
from app.geo_generate.repositories import kb_items as kb_item_repo
from app.geo_generate.repositories import kb_revisions as kb_revision_repo
from app.geo_generate.repositories import kb_tasks as kb_task_repo
from app.geo_generate.repositories import skeleton_tasks as tasks_repo
from app.geo_generate.services.article_generation.context import (
    ArticleGenerationContextError,
    load_live_article_generation_context,
)
from app.geo_monitoring.models import Brand, BrandAlias, MonitorProject

NOW = datetime(2026, 8, 10, 12, 0, 0)

GUIDE_JSON = {
    "schema_version": 1,
    "title_pattern": {
        "template": "{主题}攻略",
        "examples": ["北京三日游攻略"],
        "notes": "标题包含核心关键词",
    },
    "sections": [
        {
            "order": 1,
            "role": "hook",
            "heading_pattern": "为什么选择{主题}",
            "purpose": "开头制造吸引力",
            "fill": {
                "information_types": ["适用人群"],
                "sentence_patterns": ["{人群}最关心的{话题}"],
                "evidence_usage": ["引用样本使用体验"],
            },
            "citation_hotspot": {
                "is_hotspot": True,
                "evidence": "样本都提到{要点}",
            },
        }
    ],
    "overall_fill_guidance": ["按 hook 展开全文"],
    "source_observations": ["样本标题均含关键词"],
}


def _article_snapshot_fields(**overrides: Any) -> dict[str, Any]:
    fields = dict(
        optimization_analysis_id=10,
        optimization_issue_ids=[101],
        optimization_snapshot={
            "analysis": {"id": 10, "status": "succeeded"},
            "issues": [
                {
                    "id": 101,
                    "issue_text": "选题问题",
                    "reason_prompt": "内部理由提示词-不得出现",
                }
            ],
        },
        publication_source={
            "source_id": "example.com",
            "source_name": "Example",
            "source_category_code": "media",
            "source_category_name": "媒体",
        },
        adapted_platform=[
            {"platform_code": "deepseek", "platform_name": "DeepSeek"},
        ],
        article_type={
            "article_type_code": "form_howto",
            "article_type_name": "攻略类",
        },
        image=[
            {
                "id": 601,
                "oss_id": "OSS-SECRET-IMG",
                "file_name": "cover.webp",
                "group_id": None,
                "group_name": None,
            }
        ],
        status="generating",
        title=None,
        generation_started_at=NOW,
        tenant_id=100,
    )
    fields.update(overrides)
    return fields


def seed_usable_guide(
    db,
    *,
    project_id: int,
    domain: str,
    article_type_code: str,
    guide_markdown: str,
    completed_offset_minutes: int = 0,
    tenant_id: int = 100,
    article_type_name: str = "攻略类",
    status: str = "succeeded",
    guide_json: dict | None = None,
) -> SkeletonAnalysisRun:
    completed_at = now_store() + timedelta(minutes=completed_offset_minutes)
    run = SkeletonAnalysisRun(
        project_id=project_id,
        tenant_id=tenant_id,
        status="succeeded",
        window_start=completed_at - timedelta(days=30),
        window_end=completed_at,
        top_n=30,
        completed_at=completed_at,
    )
    db.add(run)
    db.flush()
    combo_tasks = tasks_repo.insert_combo_tasks(
        db,
        [
            {
                "run_id": run.id,
                "tenant_id": tenant_id,
                "kind": "combo",
                "normalized_domain": domain,
                "site_name": domain,
                "article_type_code": article_type_code,
                "article_type_name": article_type_name,
                "input_snapshot": {"urls": []},
                "status": status,
            }
        ],
    )
    db.add(
        SkeletonArticleGuide(
            skeleton_task_id=combo_tasks[0].id,
            run_id=run.id,
            tenant_id=tenant_id,
            status=status,
            citation_count=1,
            guide_markdown=guide_markdown,
            guide_json=guide_json,
        )
    )
    db.flush()
    return run


@pytest.fixture
def live_target_brand(db):
    project = MonitorProject(
        project_name="文章生成上下文项目",
        status="active",
        tenant_id=100,
    )
    db.add(project)
    db.flush()
    brand = Brand(
        project_id=project.id,
        brand_name="实时目标品牌",
        brand_type="target",
        status="active",
        official_domain="brand.test",
        description="目标品牌描述",
        tenant_id=100,
    )
    db.add(brand)
    db.commit()
    db.refresh(brand)
    return brand


@pytest.fixture
def generating_article(db, live_target_brand):
    row = article_repo.create_article(
        db,
        **_article_snapshot_fields(
            project_id=live_target_brand.project_id,
            target_brand_id=live_target_brand.id,
        ),
    )
    db.commit()
    db.refresh(row)
    return row


@pytest.fixture
def seed_live_knowledge(db, live_target_brand):
    """准备全部实时文本知识（不含骨架 guide）。"""
    project_id = live_target_brand.project_id
    brand_id = live_target_brand.id

    db.add_all(
        [
            BrandAlias(
                brand_id=brand_id,
                alias_name="目标别名",
                enabled=True,
                tenant_id=100,
            ),
            BrandAlias(
                brand_id=brand_id,
                alias_name="禁用别名",
                enabled=False,
                tenant_id=100,
            ),
        ]
    )
    db.flush()

    old_task = kb_task_repo.create_task(
        db,
        project_id=project_id,
        brand_id=brand_id,
        task_type="kb_rebuild",
        trigger_type="ai_summarize",
        input_hash="a" * 64,
        status="success",
        error_message="任务错误-不得出现",
    )
    current_task = kb_task_repo.create_task(
        db,
        project_id=project_id,
        brand_id=brand_id,
        task_type="kb_manual",
        trigger_type="manual_edited",
        input_hash="b" * 64,
        status="success",
    )
    item = kb_item_repo.create_item(
        db,
        project_id=project_id,
        brand_id=brand_id,
        kb_key="brand.perspective",
        title="品牌视角",
        status="active",
    )
    old_rev = kb_revision_repo.create_revision(
        db,
        kb_item_id=item.id,
        task_id=old_task.id,
        origin_type="ai",
        content="历史 revision 内容-不得出现",
        status="ready",
        content_hash="c" * 64,
    )
    current_rev = kb_revision_repo.create_revision(
        db,
        kb_item_id=item.id,
        task_id=current_task.id,
        origin_type="manual",
        content="五视角当前内容",
        status="ready",
        content_hash="d" * 64,
    )
    kb_item_repo.update_item_fields(
        db, item, status="active", current_revision_id=current_rev.id
    )
    assert old_rev.id != current_rev.id

    db.add_all(
        [
            BrandMaterial(
                project_id=project_id,
                brand_id=brand_id,
                name="ready.md",
                material_type="markdown",
                file_size_bytes=10,
                source_url="https://material.test/a",
                parsed_content="完整素材正文 A",
                status="ready",
                tenant_id=100,
            ),
            BrandMaterial(
                project_id=project_id,
                brand_id=brand_id,
                name="used.pdf",
                material_type="pdf",
                file_size_bytes=20,
                oss_id="OSS-USED",
                parsed_content="完整素材正文 B",
                status="used",
                tenant_id=100,
            ),
            BrandMaterial(
                project_id=project_id,
                brand_id=brand_id,
                name="failed.txt",
                material_type="txt",
                file_size_bytes=5,
                oss_id="OSS-FAIL",
                parsed_content=None,
                status="parse_failed",
                error_message="解析失败-不得出现",
                tenant_id=100,
            ),
            BrandMaterial(
                project_id=project_id,
                brand_id=brand_id,
                name="blank.md",
                material_type="markdown",
                file_size_bytes=1,
                oss_id="OSS-BLANK",
                parsed_content="   ",
                status="ready",
                tenant_id=100,
            ),
            KbLink(
                project_id=project_id,
                brand_id=brand_id,
                name="官网链接",
                url="https://brand.test",
                tenant_id=100,
            ),
            KbImage(
                project_id=project_id,
                brand_id=brand_id,
                file_name="secret.webp",
                oss_id="OSS-SECRET-ASSET",
                sort_order=0,
                tenant_id=100,
            ),
        ]
    )
    db.flush()

    active_competitor = Brand(
        project_id=project_id,
        brand_name="有效竞品",
        brand_type="competitor",
        status="active",
        tenant_id=100,
    )
    disabled_competitor = Brand(
        project_id=project_id,
        brand_name="禁用竞品",
        brand_type="competitor",
        status="disabled",
        tenant_id=100,
    )
    deleted_competitor = Brand(
        project_id=project_id,
        brand_name="软删竞品",
        brand_type="kb_competitor",
        status="active",
        is_deleted=True,
        tenant_id=100,
    )
    db.add_all([active_competitor, disabled_competitor, deleted_competitor])
    db.flush()
    db.add(
        BrandAlias(
            brand_id=active_competitor.id,
            alias_name="竞品别名",
            enabled=True,
            tenant_id=100,
        )
    )
    db.add_all(
        [
            CompetitorKb(
                project_id=project_id,
                brand_id=active_competitor.id,
                aliases="竞品KB别名",
                description="竞品描述",
                url="https://competitor.test",
                vector_content="竞品当前知识\n竞品名称：有效竞品",
                content_hash="e" * 64,
                tenant_id=100,
            ),
            CompetitorKb(
                project_id=project_id,
                brand_id=disabled_competitor.id,
                aliases=None,
                description=None,
                url="https://disabled.test",
                vector_content="禁用竞品知识-不得出现",
                content_hash="f" * 64,
                tenant_id=100,
            ),
            CompetitorKb(
                project_id=project_id,
                brand_id=deleted_competitor.id,
                aliases=None,
                description=None,
                url="https://deleted.test",
                vector_content="软删竞品知识-不得出现",
                content_hash="1" * 64,
                is_deleted=True,
                tenant_id=100,
            ),
        ]
    )
    db.commit()
    return {
        "project_id": project_id,
        "brand_id": brand_id,
        "old_revision_id": old_rev.id,
        "current_revision_id": current_rev.id,
        "active_competitor_id": active_competitor.id,
    }


def test_context_does_not_fallback_when_latest_run_lacks_combo(
    db, generating_article, seed_live_knowledge
):
    seed_usable_guide(
        db,
        project_id=generating_article.project_id,
        domain="example.com",
        article_type_code="form_howto",
        guide_markdown="旧骨架",
        completed_offset_minutes=-10,
        guide_json=GUIDE_JSON,
    )
    seed_usable_guide(
        db,
        project_id=generating_article.project_id,
        domain="other.example",
        article_type_code="form_news",
        guide_markdown="新 run 其他骨架",
        completed_offset_minutes=0,
        guide_json=GUIDE_JSON,
    )
    db.commit()

    with pytest.raises(ArticleGenerationContextError) as exc_info:
        load_live_article_generation_context(
            db, article_id=generating_article.id
        )
    assert exc_info.value.public_message == "当前发布配置缺少可用文章骨架"


def test_load_live_context_includes_all_current_text(
    db, generating_article, seed_live_knowledge
):
    seed_usable_guide(
        db,
        project_id=generating_article.project_id,
        domain="example.com",
        article_type_code="form_howto",
        guide_markdown="当前最新骨架",
        completed_offset_minutes=0,
        guide_json=GUIDE_JSON,
    )
    db.commit()

    context = load_live_article_generation_context(
        db, article_id=generating_article.id
    )

    assert context.brand_profile["brand_name"] == "实时目标品牌"
    assert context.brand_profile["aliases"] == ["目标别名"]
    assert "五视角当前内容" in context.knowledge_markdown
    assert context.target_brand_id == generating_article.target_brand_id
    assert context.links == ({"name": "官网链接", "url": "https://brand.test"},)
    assert context.competitors == (
        {
            "brand_id": seed_live_knowledge["active_competitor_id"],
            "brand_name": "有效竞品",
            "aliases": ["竞品别名"],
        },
    )
    assert context.competitors[0].keys() == {"brand_id", "brand_name", "aliases"}
    assert context.guide["guide_markdown"] == "当前最新骨架"
    assert context.guide["guide_json"] == GUIDE_JSON

    serialized = repr(context)
    assert "OSS-SECRET" not in serialized
    assert "reason_prompt" not in serialized
    assert "历史 revision 内容-不得出现" not in serialized
    assert "任务错误-不得出现" not in serialized
    assert "解析失败-不得出现" not in serialized
    assert "禁用竞品知识-不得出现" not in serialized
    assert "软删竞品知识-不得出现" not in serialized
    assert "禁用别名" not in context.brand_profile["aliases"]


def test_empty_knowledge_still_returns_structure(db, live_target_brand):
    article = article_repo.create_article(
        db,
        **_article_snapshot_fields(
            project_id=live_target_brand.project_id,
            target_brand_id=live_target_brand.id,
            optimization_snapshot={"analysis": {"id": 10}, "issues": []},
            image=[],
        ),
    )
    seed_usable_guide(
        db,
        project_id=live_target_brand.project_id,
        domain="example.com",
        article_type_code="form_howto",
        guide_markdown="空知识骨架",
        guide_json=GUIDE_JSON,
    )
    db.commit()

    context = load_live_article_generation_context(db, article_id=article.id)
    assert context.brand_profile["brand_name"] == "实时目标品牌"
    assert context.brand_profile["aliases"] == []
    assert context.target_brand_id == live_target_brand.id
    assert context.links == ()
    assert context.competitors == ()
    assert context.guide["guide_markdown"] == "空知识骨架"
    assert context.guide["guide_json"] == GUIDE_JSON
    assert isinstance(context.knowledge_markdown, str)


def test_context_rejects_guide_without_guide_json(db, generating_article, seed_live_knowledge):
    """guide_markdown 非空但 guide_json 为 NULL 的历史行对新生成链路不可用。"""
    seed_usable_guide(
        db,
        project_id=generating_article.project_id,
        domain="example.com",
        article_type_code="form_howto",
        guide_markdown="历史骨架（无 guide_json）",
        guide_json=None,
    )
    db.commit()

    with pytest.raises(ArticleGenerationContextError) as exc_info:
        load_live_article_generation_context(
            db, article_id=generating_article.id
        )
    assert exc_info.value.public_message == "当前发布配置缺少可用文章骨架"


def test_context_rejects_guide_with_empty_guide_json(
    db, generating_article, seed_live_knowledge
):
    """guide_json 为空 dict 同样视为不可用（guide_json 必须非空）。"""
    seed_usable_guide(
        db,
        project_id=generating_article.project_id,
        domain="example.com",
        article_type_code="form_howto",
        guide_markdown="空 guide_json 骨架",
        guide_json={},
    )
    db.commit()

    with pytest.raises(ArticleGenerationContextError) as exc_info:
        load_live_article_generation_context(
            db, article_id=generating_article.id
        )
    assert exc_info.value.public_message == "当前发布配置缺少可用文章骨架"


def test_rejects_non_generating_and_deleted_articles(db, live_target_brand):
    pending = article_repo.create_article(
        db,
        **_article_snapshot_fields(
            project_id=live_target_brand.project_id,
            target_brand_id=live_target_brand.id,
            status="pending",
            generation_started_at=None,
        ),
    )
    deleted = article_repo.create_article(
        db,
        **_article_snapshot_fields(
            project_id=live_target_brand.project_id,
            target_brand_id=live_target_brand.id,
        ),
    )
    deleted.is_deleted = True
    db.flush()
    seed_usable_guide(
        db,
        project_id=live_target_brand.project_id,
        domain="example.com",
        article_type_code="form_howto",
        guide_markdown="骨架",
    )
    db.commit()

    with pytest.raises(ArticleGenerationContextError):
        load_live_article_generation_context(db, article_id=pending.id)
    with pytest.raises(ArticleGenerationContextError):
        load_live_article_generation_context(db, article_id=deleted.id)


def test_rejects_corrupted_snapshot_keys(db, live_target_brand):
    article = article_repo.create_article(
        db,
        **_article_snapshot_fields(
            project_id=live_target_brand.project_id,
            target_brand_id=live_target_brand.id,
            publication_source={"source_name": "缺少 source_id"},
        ),
    )
    seed_usable_guide(
        db,
        project_id=live_target_brand.project_id,
        domain="example.com",
        article_type_code="form_howto",
        guide_markdown="骨架",
    )
    db.commit()

    with pytest.raises(ArticleGenerationContextError) as exc_info:
        load_live_article_generation_context(db, article_id=article.id)
    assert exc_info.value.public_message == "当前文章快照结构损坏"


def test_readonly_knowledge_does_not_create_template_items(db, live_target_brand):
    from app.geo_generate.services.knowledge.service import (
        get_current_knowledge_markdown_readonly,
    )

    before = db.scalar(select(func.count()).select_from(BrandKbItem)) or 0
    md = get_current_knowledge_markdown_readonly(
        db,
        project_id=live_target_brand.project_id,
        brand_id=live_target_brand.id,
    )
    after = db.scalar(select(func.count()).select_from(BrandKbItem)) or 0
    assert after == before
    assert isinstance(md, str)
