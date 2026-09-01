"""geo_generate 分层边界守护测试:防止本轮治理的问题回归。"""

from __future__ import annotations

from pathlib import Path

GEO_GENERATE_ROOT = Path(__file__).resolve().parents[2] / "app" / "geo_generate"


def test_repositories_base_module_removed():
    """repositories/base.py 曾引用不存在的 app.geo_monitoring.repositories.base,属死代码,应已删除。"""
    assert not (GEO_GENERATE_ROOT / "repositories" / "base.py").exists()


def test_skeleton_agent_prompt_single_source():
    """骨架 Prompt 唯一事实源是 services/skeleton/prompts.py;clients/ 下不得有重复定义文件。"""
    assert not (GEO_GENERATE_ROOT / "agents").exists(), (
        "顶层 agents/ 已改名 clients/,不得复活"
    )
    assert not (GEO_GENERATE_ROOT / "clients" / "skeleton_prompts.py").exists(), (
        "clients/skeleton_prompts.py 不存在,骨架 Prompt 唯一事实源在 services/skeleton/prompts.py"
    )
    prompts_src = (
        GEO_GENERATE_ROOT / "services" / "skeleton" / "prompts.py"
    ).read_text(encoding="utf-8")
    assert "def build_skeleton_synthesize_markdown_system_prompt" in prompts_src, (
        "骨架 synthesize Prompt 构建函数应定义在 services/skeleton/prompts.py"
    )
    # ReAct 组合路径删除后 prompts.py 只保留单阶段 synthesize 段落（组合由
    # skeleton.combo_execution 接线）；守护意图不变：clients/ 下不得出现骨架
    # Prompt 构建函数定义。
    for path in (GEO_GENERATE_ROOT / "clients").glob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert "def build_skeleton_synthesize_markdown_system_prompt" not in text, (
            f"骨架 Prompt 构建函数不得定义在 clients/: {path.name}"
        )


def test_schemas_do_not_import_services():
    """schemas 是底层 DTO 层,禁止依赖 services(避免与 services→schemas 形成双向耦合)。"""
    schemas_dir = GEO_GENERATE_ROOT / "schemas"
    offenders = []
    for path in schemas_dir.glob("*.py"):
        text = path.read_text(encoding="utf-8")
        if "geo_generate.services" in text:
            offenders.append(path.name)
    assert offenders == [], f"schemas 不应依赖 services: {offenders}"


def test_prompts_god_module_removed():
    """services/skeleton/prompts.py 仅保留骨架 prompt 段落,不再聚合其余 5 个子域 Prompt。"""
    prompts_src = (
        GEO_GENERATE_ROOT / "services" / "skeleton" / "prompts.py"
    ).read_text(encoding="utf-8")
    for symbol in (
        "AI_SUMMARIZE_SYSTEM_PROMPT",
        "COMPETITOR_ALIAS_SYSTEM_PROMPT",
        "OPTIMIZATION_REASON_SYSTEM_PROMPT",
        "ARTICLE_GENERATION_SYSTEM_PROMPT",
        "CLASSIFICATION_PROMPT_VERSION",
    ):
        assert symbol not in prompts_src, (
            f"services/skeleton/prompts.py 不应再包含 {symbol}"
        )
    assert "build_skeleton_synthesize_markdown_system_prompt" in prompts_src, (
        "骨架 prompt 段落应保留在 services/skeleton/prompts.py"
    )


def test_services_subpackages_exist():
    """article_generation / optimization / skeleton 三组文件应已收敛为子包。"""
    services_dir = GEO_GENERATE_ROOT / "services"
    for expected in (
        "article_generation/service.py",
        "article_generation/context.py",
        "article_generation/prompt.py",
        "optimization/analysis.py",
        "optimization/reason.py",
        "optimization/reason_evidence.py",
        "optimization/reason_prompt.py",
        "skeleton/pipeline.py",
        "skeleton/citations.py",
        "skeleton/classification.py",
    ):
        assert (services_dir / expected).exists(), f"缺少子包文件: {expected}"

    for legacy in (
        "article_generation.py",
        "article_generation_context.py",
        "article_generation_prompt.py",
        "optimization_analysis.py",
        "optimization_reason.py",
        "optimization_reason_evidence.py",
        "optimization_reason_prompt.py",
        "skeleton_pipeline.py",
        "skeleton_citations.py",
        "skeleton_classification.py",
    ):
        assert not (services_dir / legacy).exists(), f"旧顶层模块应已删除: {legacy}"


def test_services_root_no_flat_regrowth():
    """结构归位后 services/ 根与 geo_generate 根不得再出现平铺的 skeleton/knowledge 文件。"""
    services_dir = GEO_GENERATE_ROOT / "services"
    for pattern in ("skeleton_*.py", "knowledge*.py", "prompts.py"):
        offenders = [p.name for p in services_dir.glob(pattern)]
        assert offenders == [], f"services/ 根不得再出现平铺文件: {offenders}"
    assert not (GEO_GENERATE_ROOT / "knowledge_template.py").exists(), (
        "geo_generate 根不得再出现 knowledge_template.py"
    )

    for expected in (
        "skeleton/synthesize.py",
        "skeleton/selection.py",
        "skeleton/guide_schema.py",
        "skeleton/context_budget.py",
        "skeleton/prompts.py",
        "skeleton/combo_types.py",
        "knowledge/service.py",
        "knowledge/markdown.py",
        "knowledge/prompts.py",
        "knowledge/client.py",
        "knowledge/template.py",
    ):
        assert (services_dir / expected).exists(), f"缺少归位文件: {expected}"

    clients_dir = GEO_GENERATE_ROOT / "clients"
    for expected in (
        "body_extract.py",
        "fetch_tool.py",
        "fetch_security.py",
        "playwright_runtime.py",
        "chromium_process_runtime.py",
        "doh_resolver.py",
    ):
        assert (clients_dir / expected).exists(), f"缺少 clients/ 文件: {expected}"
