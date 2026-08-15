"""骨架上下文预算与 URL 淘汰纯函数（SPEC §7/§10，D12 稳定顺序）。

抓取成功后，以实际 prepared request 组装结果计算上下文预算。JSON 阶段与
Markdown 阶段必须使用同一套最终 URL 集合。

规则：
1. 仅处理「有正文」的 URL：「有正文」= ``bodies`` 中该 URL 的值为非空
   字符串；缺失键或值为空串均视为不可用，不参与最终集合（上层应把
   抓取成功且有正文的 URL 传入 ``selected``）。
2. 保持输入顺序（即选择输出的 ``selection_rank`` 顺序），只过滤空正文，
   再从列表尾部（最高 selection_rank）逐个淘汰，直到 JSON 与 Markdown
   两阶段 request 都 fit。不按 URL 排序键二次排序：选择阶段已用六级
   排序确定最终优先级（SPEC §5/§11）。
3. 预算比较单一事实（SPEC §10.1）：回调返回将被实际执行的
   ``PreparedLlmRequest``，比较 ``request.prompt_chars``（system + user）；
   JSON 阶段预留固定修正模板长度与最大错误摘要（2,000），Markdown 阶段
   预留 guide_json 最大紧凑序列化长度（20,000）。
4. 全部 fit 则不淘汰；连 1 条都无法 fit 时返回空列表，由上层转 skipped。
5. 函数无 IO、无 LLM 调用；request 构建由回调注入。被淘汰 URL 不做
   任何失败标记（语义由上层处理：抓取台账仍记成功、不进入最终
   llm_input_url_ids、不影响 combo 成功判定）。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence

from app.geo_generate.services.llm import PreparedLlmRequest
from app.geo_generate.services.prompts import (
    GUIDE_JSON_WRAPPER_CHARS,
    JSON_CORRECTION_RESERVED_CHARS,
    MAX_GUIDE_JSON_SERIALIZED_CHARS,
)
from app.geo_generate.services.skeleton_selection import SelectedComboUrl

__all__ = [
    "GUIDE_JSON_WRAPPER_CHARS",
    "JSON_CORRECTION_RESERVED_CHARS",
    "MAX_GUIDE_JSON_SERIALIZED_CHARS",
    "fit_urls_to_context_budget",
]


def fit_urls_to_context_budget(
    selected: Sequence[SelectedComboUrl],
    bodies: Mapping[str, str],
    *,
    build_json_request: Callable[[Sequence[SelectedComboUrl]], PreparedLlmRequest],
    build_markdown_request: Callable[[Sequence[SelectedComboUrl]], PreparedLlmRequest],
    max_prompt_chars: int,
) -> list[SelectedComboUrl]:
    """把最终 URL 集合裁到两阶段 prepared request 的上下文预算内。

    ``selected`` 中在 ``bodies`` 缺失或为空串正文的 URL 视为不可用，
    直接跳过；剩余的保持输入顺序（选择顺序），若两阶段 request 都能
    放下全部则全部保留，否则从列表尾部（最高 selection_rank，最低
    优先级）逐个淘汰，直到两阶段都 fit。0 条 fit 时返回空列表。
    本函数不导入、不调用 ``combo_url_sort_key``，不按 URL 字段二次排序。

    每个候选前缀必须同时满足：

    - JSON：``request.prompt_chars + JSON_CORRECTION_RESERVED_CHARS``
      （固定修正模板 + 2,000 字符错误摘要预留）<= 预算；
    - Markdown：``request.prompt_chars + MAX_GUIDE_JSON_SERIALIZED_CHARS
      + GUIDE_JSON_WRAPPER_CHARS``（20,000 字符 guide_json + 固定包装 20 字符
      预留）<= 预算。

    递减扫描的正确性依赖回调输出长度随 URL 条数单调不减（正常
    prompt 拼接满足此假设）；不满足时可能提前返回非最优前缀。

    返回列表保持输入顺序，元素为原 ``SelectedComboUrl`` 对象（不可变）。
    入参不被修改；不产生任何失败标记。
    """
    available = [u for u in selected if bodies.get(u.value.url)]
    if not available:
        return []

    # 从全量递减到 1 条：找到首个两阶段都 fit 的最大前缀（保持输入顺序，
    # 淘汰只发生在尾部）
    for size in range(len(available), 0, -1):
        candidate = available[:size]
        if (
            build_json_request(candidate).prompt_chars + JSON_CORRECTION_RESERVED_CHARS
            <= max_prompt_chars
            and build_markdown_request(candidate).prompt_chars
            + MAX_GUIDE_JSON_SERIALIZED_CHARS
            + GUIDE_JSON_WRAPPER_CHARS
            <= max_prompt_chars
        ):
            return list(candidate)

    # 连 1 条都无法 fit：返回空列表，由上层转 skipped
    return []
