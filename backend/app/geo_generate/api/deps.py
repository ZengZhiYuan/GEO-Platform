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


def get_generate_llm():
    """返回生成域 GenerateLlm；测试可覆盖为 Fake。

    配置缺失时映射为 BusinessException(50340)，避免 Depends 阶段未处理异常变成 500。
    """
    from app.core.exceptions import BusinessException
    from app.geo_generate.services.llm import (
        GenerateLlm,
        GenerateLlmNotConfiguredError,
    )

    try:
        return GenerateLlm.from_settings()
    except GenerateLlmNotConfiguredError as exc:
        raise BusinessException(
            message="生成服务未配置", code=50340, status_code=503
        ) from exc


def get_knowledge_base_client():
    """返回 KnowledgeBaseClient（Http）；测试可 dependency_overrides 为 Fake。

    配置缺失时映射为 BusinessException(50340)，与 get_generate_llm 一致。
    业务服务优先显式注入 ``kb_client=``，不必强制经 Depends。
    """
    from app.core.exceptions import BusinessException
    from app.geo_generate.services.knowledge_base import (
        HttpKnowledgeBaseClient,
        KnowledgeBaseNotConfiguredError,
    )

    try:
        return HttpKnowledgeBaseClient.from_settings()
    except KnowledgeBaseNotConfiguredError as exc:
        raise BusinessException(
            message="知识库服务未配置", code=50340, status_code=503
        ) from exc
