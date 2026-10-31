"""文章生成探查脚本：自定义 Markdown 骨架与只读上下文契约。"""

from __future__ import annotations

import importlib.util
import sys
from datetime import timedelta
from pathlib import Path

import pytest

from app.core.timezone import now_store
from app.geo_generate.models import SkeletonAnalysisRun, SkeletonArticleGuide
from app.geo_generate.repositories import articles as article_repo
from app.geo_generate.repositories import skeleton_tasks as tasks_repo
from app.geo_generate.services.article_generation.prompt import (
    build_article_generation_prompts,
)
from app.geo_monitoring.models import Brand, MonitorProject


_SCRIPT_PATH = (
    Path(__file__).resolve().parents[2]
    / "scripts"
    / "geo_generate"
    / "article_gen_probe.py"
)
_SPEC = importlib.util.spec_from_file_location("article_gen_probe", _SCRIPT_PATH)
assert _SPEC is not None and _SPEC.loader is not None
probe = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = probe
_SPEC.loader.exec_module(probe)


def _seed_article(db, *, article_type: dict | None = None):
    project = MonitorProject(
        project_name="自定义骨架探查项目",
        status="active",
        tenant_id=100,
    )
    db.add(project)
    db.flush()
    brand = Brand(
        project_id=project.id,
        brand_name="探查品牌",
        brand_type="target",
        status="active",
        official_domain="brand.example",
        description="探查品牌简介",
        tenant_id=100,
    )
    db.add(brand)
    db.flush()
    article = article_repo.create_article(
        db,
        project_id=project.id,
        target_brand_id=brand.id,
        optimization_analysis_id=10,
        optimization_issue_ids=[101],
        optimization_snapshot={
            "issues": [
                {
                    "prompt_text": "如何选择合适的产品？",
                    "core_keyword": "产品选择",
                }
            ]
        },
        publication_source={
            "source_id": "example.com",
            "source_name": "Example",
            "source_category_code": "media",
            "source_category_name": "媒体",
        },
        adapted_platform=[{"platform_code": "deepseek", "platform_name": "DeepSeek"}],
        article_type=article_type
        or {
            "article_type_code": "form_howto",
            "article_type_name": "攻略类",
        },
        image=[],
        status="completed",
        title="原文章",
        content_markdown="原正文",
        tenant_id=100,
    )
    db.commit()
    db.refresh(article)
    return article


def _seed_guide(db, *, article, guide_markdown: str) -> None:
    completed_at = now_store()
    run = SkeletonAnalysisRun(
        project_id=article.project_id,
        tenant_id=article.tenant_id,
        status="succeeded",
        window_start=completed_at - timedelta(days=7),
        window_end=completed_at,
        top_n=30,
        completed_at=completed_at,
    )
    db.add(run)
    db.flush()
    tasks = tasks_repo.insert_combo_tasks(
        db,
        [
            {
                "run_id": run.id,
                "tenant_id": article.tenant_id,
                "kind": "combo",
                "normalized_domain": "example.com",
                "site_name": "Example",
                "article_type_code": "form_howto",
                "article_subtype_code": "",
                "article_type_name": "攻略类",
                "input_snapshot": {"urls": []},
                "status": "succeeded",
            }
        ],
    )
    db.add(
        SkeletonArticleGuide(
            skeleton_task_id=tasks[0].id,
            run_id=run.id,
            tenant_id=article.tenant_id,
            article_type_code="form_howto",
            article_subtype_code="",
            status="succeeded",
            citation_count=1,
            guide_markdown=guide_markdown,
        )
    )
    db.commit()


def test_cli_accepts_custom_skeleton_and_defers_default_output_until_context(
    tmp_path,
) -> None:
    skeleton_path = tmp_path / "custom.md"
    skeleton_path.write_text("# 自定义骨架\n", encoding="utf-8")

    args = probe.parse_args(["--article-id", "7", "--skeleton-md", str(skeleton_path)])

    assert args.skeleton_md == skeleton_path
    assert args.out is None
    assert (
        probe.default_output_dir(7, "form_howto")
        == _SCRIPT_PATH.parents[3] / ".tmp" / "article_7_form_howto"
    )

    other_args = probe.parse_args(["--article-id", "8"])
    assert other_args.out is None
    assert (
        probe.default_output_dir(8, "form_review")
        == _SCRIPT_PATH.parents[3] / ".tmp" / "article_8_form_review"
    )
    assert (
        probe.default_output_dir(9, "guide_single_day")
        == _SCRIPT_PATH.parents[3] / ".tmp" / "article_9_form_howto_guide_single_day"
    )


def test_custom_skeleton_filename_overrides_article_type_for_default_output() -> None:
    output_dir = probe.resolve_output_dir(
        article_id=18,
        requested_out=None,
        skeleton_path=Path(".tmp/stage_c/guides/form_howto__guide_destination.md"),
        fallback_type_code="form_news",
    )

    assert output_dir == _SCRIPT_PATH.parents[3] / ".tmp" / (
        "article_18_form_howto_guide_destination"
    )


def test_cli_preserves_explicit_output_directory(tmp_path) -> None:
    args = probe.parse_args(
        ["--article-id", "7", "--out", str(tmp_path / "custom-output")]
    )

    assert args.out == tmp_path / "custom-output"


def test_custom_skeleton_is_preserved_exactly() -> None:
    skeleton_path = Path(__file__)
    expected = skeleton_path.read_text(encoding="utf-8")

    assert probe.read_skeleton_markdown(skeleton_path) == expected


@pytest.mark.parametrize("case", ["missing", "directory", "blank", "non_utf8"])
def test_invalid_custom_skeleton_fails_before_generation(tmp_path, case) -> None:
    skeleton_path = tmp_path / "custom.md"
    if case == "directory":
        skeleton_path.mkdir()
    elif case == "blank":
        skeleton_path.write_text(" \n\t", encoding="utf-8")
    elif case == "non_utf8":
        skeleton_path.write_bytes(b"\xff\xfe")

    with pytest.raises(probe.ArticleProbeInputError):
        probe.read_skeleton_markdown(skeleton_path)


def test_custom_skeleton_builds_real_prompt_without_database_guide(db) -> None:
    article = _seed_article(db)
    custom_skeleton = "# 自定义写作骨架\n\n## 第一节\n\n先回答核心问题。\n"

    context = probe.load_article_context_for_probe(
        db,
        article_id=article.id,
        guide_markdown_override=custom_skeleton,
    )
    prompts = build_article_generation_prompts(context)

    assert context.guide["run_id"] is None
    assert context.guide["guide_markdown"] == custom_skeleton
    assert custom_skeleton in prompts.user


def test_custom_skeleton_path_syncs_article_type_from_filename(db) -> None:
    """Stage C 文件名携带叶子类型时，覆盖骨架须同步 article_type / guide 类型字段。"""
    article = _seed_article(
        db,
        article_type={
            "article_type_code": "form_news",
            "article_type_name": "资讯报道类",
        },
    )
    custom_skeleton = "# 单日游骨架哨兵\n\n## 上午\n\n第一站。\n"
    skeleton_path = Path(".tmp/stage_c/guides/form_howto__guide_single_day.md")

    context = probe.load_article_context_for_probe(
        db,
        article_id=article.id,
        guide_markdown_override=custom_skeleton,
        skeleton_md_path=skeleton_path,
    )
    prompts = build_article_generation_prompts(context)

    assert context.article_type["article_type_code"] == "guide_single_day"
    assert context.article_type["article_type_name"] == "单日游攻略"
    assert context.guide["article_type_code"] == "guide_single_day"
    assert context.guide["article_type_name"] == "单日游攻略"
    assert context.guide["guide_markdown"] == custom_skeleton
    assert "你是「单日游攻略」创作大师" in prompts.system
    assert "类型说明：" in prompts.system
    assert "支持多个景点" in prompts.system
    assert "资讯报道类" not in prompts.system
    assert "- 文章类型：单日游攻略" in prompts.user


def test_custom_skeleton_without_typed_filename_keeps_article_type(db) -> None:
    """非 Stage C 命名的自定义骨架不改文章类型。"""
    article = _seed_article(
        db,
        article_type={
            "article_type_code": "form_news",
            "article_type_name": "资讯报道类",
        },
    )
    context = probe.load_article_context_for_probe(
        db,
        article_id=article.id,
        guide_markdown_override="# 无类型文件名骨架\n",
        skeleton_md_path=Path("/tmp/custom.md"),
    )
    assert context.article_type["article_type_code"] == "form_news"
    assert context.article_type["article_type_name"] == "资讯报道类"
    assert context.guide["article_type_code"] == "form_news"


def test_database_skeleton_remains_the_default(db) -> None:
    article = _seed_article(db)
    _seed_guide(db, article=article, guide_markdown="数据库骨架哨兵")

    context = probe.load_article_context_for_probe(db, article_id=article.id)

    assert context.guide["guide_markdown"] == "数据库骨架哨兵"
    assert context.guide["run_id"] is not None
