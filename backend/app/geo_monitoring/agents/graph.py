"""LangGraph 分析编排。"""

from __future__ import annotations

from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph
from sqlalchemy.orm import Session

from app.geo_monitoring.agents import nodes
from app.geo_monitoring.agents.llm import AgentLLMClient


class AnalysisState(TypedDict, total=False):
    run_id: int
    # begin_run_analysis 认领时生成的执行 token；写阶段 fencing 用（见
    # services/analysis_guard.py），stale 接管后旧 worker 不得覆盖新执行。
    execution_token: str | None
    project_id: int
    prompt_set_version: str
    platform_codes: list[str]
    target_brand_id: int
    target_brand_name: str
    target_aliases: list[str]
    competitor_brand_ids: list[int]
    brand_names: dict[int, str]
    official_domain: str
    answers: list[dict[str, Any]]
    valid_answer_count: int
    platform_metrics: dict[str, dict[str, Any]]
    classifications: dict[str, dict[str, Any]]
    platform_insights: dict[str, dict[str, Any]]
    platform_failures: dict[str, list[str]]
    source_classifier_summary: dict[str, Any]
    source_classifier_failed_platforms: list[str]
    execution_records: list[dict[str, Any]]
    analysis_status: str
    skip_reason: str | None
    brand_sentiment_summary: dict[str, Any]
    sentiment_job_count: int
    stage_durations_ms: dict[str, int]


# 加载数据后路由：无有效回答则跳过分析直接持久化
def _route_after_load(state: AnalysisState) -> str:
    if state.get("analysis_status") == "skipped":
        return "persist_results"
    return "classify_answers"


# 构建 LangGraph 分析流水线并编译为可执行图
def build_analysis_graph(*, db: Session, llm_client: AgentLLMClient):
    graph = StateGraph(AnalysisState)

    # 加载运行数据节点（注入数据库会话）
    def load_run_data(state: AnalysisState) -> AnalysisState:
        return nodes.load_run_data(state, db=db)

    # 计算确定性指标节点
    def calculate_metrics(state: AnalysisState) -> AnalysisState:
        return nodes.calculate_metrics(state)

    # LLM 回答分类节点（注入 db 供 LLM 前 token 检查）
    def classify_answers(state: AnalysisState) -> AnalysisState:
        return nodes.classify_answers(state, llm_client=llm_client, db=db)

    # LLM 洞察生成节点（注入 db 供 LLM 前 token 检查）
    def generate_insights(state: AnalysisState) -> AnalysisState:
        return nodes.generate_insights(state, llm_client=llm_client, db=db)

    # 品牌情绪短语提取节点（失败不影响主 run 状态）
    def extract_brand_sentiment(state: AnalysisState) -> AnalysisState:
        return nodes.extract_brand_sentiment(state, db=db, llm_client=llm_client)

    # 分析结果持久化节点
    def persist_results(state: AnalysisState) -> AnalysisState:
        return nodes.persist_results(state, db=db)

    graph.add_node("load_run_data", load_run_data)
    graph.add_node("calculate_metrics", calculate_metrics)
    graph.add_node("classify_answers", classify_answers)
    graph.add_node("generate_insights", generate_insights)
    graph.add_node("extract_brand_sentiment", extract_brand_sentiment)
    graph.add_node("persist_results", persist_results)

    graph.add_edge(START, "load_run_data")
    graph.add_conditional_edges(
        "load_run_data",
        _route_after_load,
        {
            "classify_answers": "classify_answers",
            "persist_results": "persist_results",
        },
    )
    graph.add_edge("classify_answers", "calculate_metrics")
    graph.add_edge("calculate_metrics", "generate_insights")
    graph.add_edge("generate_insights", "extract_brand_sentiment")
    graph.add_edge("extract_brand_sentiment", "persist_results")
    graph.add_edge("persist_results", END)

    return graph.compile()
