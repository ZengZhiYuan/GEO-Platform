"""平台适配器基础契约。"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

if TYPE_CHECKING:
    from app.geo_monitoring.analysis.provider_rankings import ProviderRankingPayload


# 根据平台代码与密钥材料生成短指纹，用于密钥池标识
def compute_credential_fingerprint(platform_code: str, secret_material: str) -> str:
    payload = f"{platform_code}:{secret_material}".encode("utf-8")
    return hashlib.sha256(payload).hexdigest()[:16]


@dataclass(frozen=True)
class PlatformQuery:
    prompt: str
    system_prompt: str | None
    model: str
    temperature: float | None
    request_id: str
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class PlatformAnswer:
    text: str
    citations: list[dict[str, Any]]
    model: str
    usage: dict[str, Any]
    latency_ms: int
    provider_request_id: str | None
    raw_response: dict[str, Any] | None = None
    # 对话原文截图 URL（模力指数 data.pageScreenshot）
    page_screenshot_url: str | None = None
    # provider 返回的整体情感（仅 positive/negative/neutral；模力指数针对
    # monitorKeywords 的本品情感，不是无品牌指向的回答整体情感）
    provider_sentiment: str | None = None
    # 模力指数 data.keywordEvaluations 白名单快照（keyword/nature/context）；
    # 缺失或外层类型非法为 None，明确空数组为 []，非对象项为空对象 {}
    provider_keyword_evaluations: list[dict[str, Any]] | None = None
    # 推理摘要（模力指数 data.reasoningProcess.summary）
    reasoning_summary: str | None = None
    # 完整推理内容（模力指数 data.reasoningProcess.content），不截断
    reasoning_content: str | None = None
    # 第三方品牌排名载荷（mentionPosition/competitorRankings/allRankings 归一化结果）；
    # 采集服务据此写入 geo_answer_provider_brand_ranking，不依赖 raw_response_json。
    provider_ranking: ProviderRankingPayload | None = None


@dataclass(frozen=True)
class PlatformCredential:
    platform_code: str
    fingerprint: str
    api_key: str | None = None
    secret_id: str | None = None
    secret_key: str | None = None

    # 判断凭证类型：腾讯密钥对或普通 API Key
    @property
    def kind(self) -> str:
        if self.secret_id is not None and self.secret_key is not None:
            return "yuanbao"
        return "api_key"


@runtime_checkable
class PlatformAdapter(Protocol):
    code: str

    async def query(
        self,
        request: PlatformQuery,
        *,
        credential: PlatformCredential,
    ) -> PlatformAnswer:
        """调用平台官方 API 并返回统一答案结构。"""
        ...
