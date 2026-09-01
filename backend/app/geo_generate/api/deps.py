"""生成域 API 依赖注入点（OSS confirm / delete / LLM / 知识库）。"""

from __future__ import annotations


def get_oss_confirmer():
    """返回具备 confirm_batch 的对象（生成域只使用 batch；客户端仍可能带 confirm 供报告侧）；与报告侧共用 get_oss_client()。"""
    from app.geo_monitoring.reports.oss_client import get_oss_client

    return get_oss_client()


def get_oss_deleter():
    """返回具备 delete / delete_many 协议的对象；与报告侧共用 get_oss_client()。"""
    from app.geo_monitoring.reports.oss_client import get_oss_client

    return get_oss_client()


def get_generate_llm_factory():
    """返回懒工厂：按调用上下文构建 GenerateLlm；测试可覆盖为 Fake。

    不在 Depends 阶段调用 from_settings，配置缺失在服务内记录失败并映射
    50340 / 任务 failed，避免未配置时无关接口（如素材删除）不可用。
    """
    from app.core.llm_failure_log import LLMCallContext, build_llm_failure_sink
    from app.geo_generate.services.llm import GenerateLlm

    def _build(context: LLMCallContext) -> GenerateLlm:
        return GenerateLlm.from_settings(
            failure_context=context,
            failure_sink=build_llm_failure_sink(),
        )

    return _build


def get_knowledge_base_client():
    """返回可收口的深度依赖生成器：yield Http 客户端，finally 自动 close。

    配置缺失时映射为 BusinessException(50340)，与生成域 LLM 懒工厂一致；
    客户端生命周期集中在本依赖收口，路由与业务服务不得手动 close。
    """
    from app.core.exceptions import BusinessException
    from app.geo_generate.services.knowledge.client import (
        HttpKnowledgeBaseClient,
        KnowledgeBaseNotConfiguredError,
    )

    try:
        client = HttpKnowledgeBaseClient.from_settings()
    except KnowledgeBaseNotConfiguredError as exc:
        raise BusinessException(
            message="知识库服务未配置", code=50340, status_code=503
        ) from exc

    try:
        yield client
    finally:
        client.close()
