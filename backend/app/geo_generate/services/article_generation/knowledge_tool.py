"""``search_knowledge`` RAG 工具：闭包品牌/竞品范围校验 + 受控结果渲染。

隔离只做闭包参数校验（SPEC D9）：``brand`` 模式固定目标品牌 id，``competitor``
模式仅接受项目竞品集合内的 ``brand_id``；不做检索结果后置过滤（SPEC D10），
隔离语义依赖知识库服务端 ``brand_id`` / ``resource_type`` 过滤参数。
"""

from __future__ import annotations

from langchain_core.tools import BaseTool, tool

from app.geo_generate.services.knowledge.client import (
    KnowledgeBaseClient,
    SearchHit,
    SearchResult,
)

KB_SEARCH_LIMIT = 5
KB_HIT_CONTENT_MAX_CHARS = 2000
KB_RESULT_TOTAL_MAX_CHARS = 8000

_NO_HITS_TEXT = "未检索到相关内容"
_EMPTY_QUERY_TEXT = "检索失败：query 不能为空，请提供具体检索关键词后重试。"
_INVALID_RESOURCE_TYPE_TEXT = (
    "检索失败：resource_type 仅支持 brand（目标品牌素材）或 competitor（竞品资料），"
    "请使用合法取值后重试。"
)
_COMPETITOR_MISSING_BRAND_ID_TEXT = (
    "检索失败：检索竞品资料必须提供 brand_id，"
    "请从用户提供的竞品名单中选取竞品的 brand_id 后重试。"
)
_COMPETITOR_UNAUTHORIZED_TEXT = (
    "检索失败：brand_id 不属于当前项目竞品集合，无法检索该竞品，"
    "请仅使用竞品名单中的 brand_id。"
)
_KB_ERROR_TEXT = (
    "检索失败：知识库检索暂时不可用，请稍后重试，或基于已有信息继续撰写文章。"
)


def _truncate(text: str, max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    return text[: max_chars - 1] + "…"


def _render_hit(idx: int, hit: SearchHit) -> str:
    """单条命中渲染为受控文本（序号/标题/正文截断/相关度/类型）。"""
    title = (hit.title or "").strip() or "无标题"
    content = _truncate((hit.content or "").strip(), KB_HIT_CONTENT_MAX_CHARS)
    score = "无" if hit.score is None else f"{hit.score:.4f}"
    resource_type = hit.resource_type or "未知"
    return (
        f"{idx}. 标题：{title}\n"
        f"正文：{content}\n"
        f"相关度：{score} | 类型：{resource_type}"
    )


def _render_result(result: SearchResult) -> str:
    if not result.hits:
        return _NO_HITS_TEXT
    blocks = [_render_hit(idx, hit) for idx, hit in enumerate(result.hits, start=1)]
    return _truncate("\n\n".join(blocks), KB_RESULT_TOTAL_MAX_CHARS)


def make_search_knowledge_tool(
    kb_client: KnowledgeBaseClient,
    *,
    target_brand_id: int,
    competitor_brand_ids: tuple[str, ...],
) -> BaseTool:
    """构建 ``search_knowledge`` RAG 工具（闭包绑定目标品牌与竞品范围）。"""
    target_brand_key = str(target_brand_id)
    competitor_set = set(competitor_brand_ids)

    @tool
    def search_knowledge(
        query: str,
        resource_type: str | None = None,
        brand_id: str | None = None,
    ) -> str:
        """检索外部知识库获取文章素材或竞品资料。

        两种检索模式：
        1. 素材检索（resource_type 缺省或为 "brand"）：检索目标品牌的素材，无需传 brand_id；
        2. 竞品检索（resource_type="competitor"）：检索竞品资料，必须传 brand_id，
           取值来自用户提示词中竞品名单提供的 brand_id（名单含竞品 brand_id 与名称/启用别名），
           后端仅允许当前项目竞品集合内的 id，越权将返回错误提示。

        参数：
        - query：检索关键词，应具体描述需要的事实或主题；
        - resource_type："brand"（目标品牌素材，默认）或 "competitor"（竞品资料）；
        - brand_id：竞品检索时必传，取竞品名单中的 brand_id。

        返回：受控文本形式的检索命中（序号/标题/正文/相关度/类型），供撰写文章使用。
        """
        if not query or not str(query).strip():
            return _EMPTY_QUERY_TEXT
        normalized_type = str(resource_type or "brand").strip().lower()
        if normalized_type not in ("brand", "competitor"):
            return _INVALID_RESOURCE_TYPE_TEXT
        if normalized_type == "competitor":
            if not brand_id or not str(brand_id).strip():
                return _COMPETITOR_MISSING_BRAND_ID_TEXT
            search_brand_id = str(brand_id)
            if search_brand_id not in competitor_set:
                return _COMPETITOR_UNAUTHORIZED_TEXT
            search_resource_type = "competitor"
        else:
            search_brand_id = target_brand_key
            search_resource_type = "brand"
        try:
            result = kb_client.search(
                query=str(query).strip(),
                brand_id=search_brand_id,
                limit=KB_SEARCH_LIMIT,
                resource_type=search_resource_type,
            )
        except Exception:  # noqa: BLE001 失败返回受控文本，不抛上游信息
            return _KB_ERROR_TEXT
        return _render_result(result)

    return search_knowledge


__all__ = [
    "KB_SEARCH_LIMIT",
    "KB_HIT_CONTENT_MAX_CHARS",
    "KB_RESULT_TOTAL_MAX_CHARS",
    "make_search_knowledge_tool",
]
