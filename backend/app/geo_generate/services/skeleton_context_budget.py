"""骨架上下文预算与 URL 淘汰纯函数（SPEC §7）。

抓取成功后，以实际 prompt 组装结果计算上下文预算。JSON 阶段与
Markdown 阶段必须使用同一套最终 URL 集合。

规则：
1. 仅处理「有正文」的 URL：「有正文」= ``bodies`` 中该 URL 的值为非空
   字符串；缺失键或值为空串均视为不可用，不参与最终集合（上层应把
   抓取成功且有正文的 URL 传入 ``selected``）。
2. 淘汰顺序复用 SPEC §5 选择排序（``skeleton_selection.combo_url_sort_key``）
   的反序：按排序升序排列后，从低优先级尾部逐个淘汰，直到 JSON 与
   Markdown 两阶段 prompt 都 fit（长度 <= max_prompt_chars）。
3. 全部 fit 则不淘汰；连 1 条都无法 fit 时返回空列表，由上层转 skipped。
4. 函数无 IO、无 LLM 调用；prompt 构建由回调注入。被淘汰 URL 不做
   任何失败标记（语义由上层处理：抓取台账仍记成功、不进入最终
   llm_input_url_ids、不影响 combo 成功判定）。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict

from app.geo_generate.agents.skeleton_agent import ComboUrlInput
from app.geo_generate.services.skeleton_selection import combo_url_sort_key


def fit_urls_to_context_budget(
    selected: Sequence[ComboUrlInput],
    bodies: Mapping[str, str],
    *,
    build_json_prompt: Callable[[Sequence[ComboUrlInput]], str],
    build_markdown_prompt: Callable[[Sequence[ComboUrlInput]], str],
    max_prompt_chars: int,
) -> list[ComboUrlInput]:
    """把最终 URL 集合裁到两阶段 prompt 的上下文预算内。

    ``selected`` 中在 ``bodies`` 缺失或为空串正文的 URL 视为不可用，
    直接跳过；剩余的按 ``combo_url_sort_key`` 升序排列（最高优先级
    在前），若两阶段 prompt 都能放下全部则全部保留，否则从低优先级
    尾部逐个淘汰，直到两阶段都 fit。0 条 fit 时返回空列表。

    递减扫描的正确性依赖回调输出长度随 URL 条数单调不减（正常
    prompt 拼接满足此假设）；不满足时可能提前返回非最优前缀。

    返回列表保持排序顺序，元素为原 ``ComboUrlInput`` 对象（不可变）。
    入参不被修改；不产生任何失败标记。
    """
    available = [u for u in selected if bodies.get(u.url)]
    if not available:
        return []

    # 与选择排序共用同一排序键：升序后高优先级在前，淘汰从尾部（低优先级）开始
    ordered = sorted(available, key=lambda u: combo_url_sort_key(asdict(u)))

    # 从全量递减到 1 条：找到首个两阶段都 fit 的最大前缀
    for size in range(len(ordered), 0, -1):
        candidate = ordered[:size]
        if (
            len(build_json_prompt(candidate)) <= max_prompt_chars
            and len(build_markdown_prompt(candidate)) <= max_prompt_chars
        ):
            return list(candidate)

    # 连 1 条都无法 fit：返回空列表，由上层转 skipped
    return []
