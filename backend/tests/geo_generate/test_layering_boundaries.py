"""geo_generate 分层边界守护测试:防止本轮治理的问题回归。"""

from __future__ import annotations

from pathlib import Path

GEO_GENERATE_ROOT = Path(__file__).resolve().parents[2] / "app" / "geo_generate"


def test_repositories_base_module_removed():
    """repositories/base.py 曾引用不存在的 app.geo_monitoring.repositories.base,属死代码,应已删除。"""
    assert not (GEO_GENERATE_ROOT / "repositories" / "base.py").exists()


def test_skeleton_agent_prompt_single_source():
    """骨架 Agent Prompt 唯一事实源是 services/prompts.py;agents/ 下不得有重复定义文件。"""
    assert not (GEO_GENERATE_ROOT / "agents" / "skeleton_prompts.py").exists(), (
        "agents/skeleton_prompts.py 已并入 services/prompts.py,不得复活"
    )
    prompts_src = (GEO_GENERATE_ROOT / "services" / "prompts.py").read_text(encoding="utf-8")
    assert "def build_skeleton_system_prompt" in prompts_src, (
        "骨架 Agent Prompt 构建函数应定义在 services/prompts.py"
    )
    # ReAct 组合路径删除后 skeleton_agent 不再消费骨架 Prompt（组合由
    # skeleton.combo_execution 接线）；守护意图不变：agents/ 下不得出现
    # 骨架 Prompt 构建函数定义。
    for path in (GEO_GENERATE_ROOT / "agents").glob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert "def build_skeleton_system_prompt" not in text, (
            f"骨架 Agent Prompt 构建函数不得定义在 agents/: {path.name}"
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
    """services/prompts.py 拆分后仅保留骨架 Agent 段落,不再聚合其余 5 个子域 Prompt。"""
    prompts_src = (GEO_GENERATE_ROOT / "services" / "prompts.py").read_text(encoding="utf-8")
    for symbol in (
        "AI_SUMMARIZE_SYSTEM_PROMPT",
        "COMPETITOR_ALIAS_SYSTEM_PROMPT",
        "OPTIMIZATION_REASON_SYSTEM_PROMPT",
        "ARTICLE_GENERATION_SYSTEM_PROMPT",
        "CLASSIFICATION_PROMPT_VERSION",
    ):
        assert symbol not in prompts_src, f"services/prompts.py 不应再包含 {symbol}"
    assert "build_skeleton_system_prompt" in prompts_src, "骨架 Agent 段落应保留在 services/prompts.py"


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
