"""combo 快照 URL 选择纯函数（SPEC §5）。

从 combo 分类成功的 URL 快照中选出最多 N 条，供后续抓取与 LLM 使用。

规则（只基于快照字段，不抓取、不调 LLM）：
1. 排序键六级：
   - citation_count 降序
   - len(ai_platform_counts) 降序
   - 有非空 quoted_texts 优先
   - quoted_texts 条数降序
   - quoted_texts 去空白总字符数降序
   - normalized_url 升序；无该字段时用 url
2. 标题近重复在入选时跳过，避免 N 条里塞满同一稿；归一化 =
   casefold() 后去掉空白、常见标点和括号；归一化后相同或互为包含
   视为近重复。第一遍按排序选入，每近重复组保留排序最高者，
   被拒条目记入被拒列表；若第一遍不足 N，按原排序回填被拒条目，
   回填放行条件放宽：归一化标题与已入选集合完全相同者除外（防完全
   重复），互为包含但归一化标题不同的变体可补入，直到凑满 N 或
   耗尽被拒列表。输出保持排序顺序。
3. select_k < 1 时 raise ValueError。
4. 函数无 IO，不修改入参；返回选中项的 dict 副本（保留额外键）。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

# 标题近重复归一化时移除的字符：空白 + 常见标点 + 括号。
# 覆盖：逗号句号、感叹问号、分号冒号、引号（半角/全角）、
# 各类括号、连字符/下划线/破折号、波浪线、圆点、省略号等。
_PUNCT_TO_REMOVE = (
    " \t\r\n\v\f"  # 空白（Unicode 空白另有 split 兜底）
    + ",，.。!！?？;；:："
    + "\"'‘’“”"
    + "()（）[]【】{}《》「」『』"
    + "-—_～·•…"
)
_NORMALIZE_TRANS = str.maketrans("", "", _PUNCT_TO_REMOVE)


def _normalize_title(title: str) -> str | None:
    """标题归一化；无法判定内容（缺失或归一化后为空）返回 None。"""
    if not title:
        return None
    no_ws = "".join(title.casefold().split())
    norm = no_ws.translate(_NORMALIZE_TRANS)
    # 归一化后为空（如纯标点标题）视为不可判定，不参与近重复剔除，避免误杀
    return norm or None


def _is_near_duplicate(norm: str, seen: set[str]) -> bool:
    """归一化后相同或互为包含视为近重复。"""
    return any(norm == s or norm in s or s in norm for s in seen)


def normalize_title(title: str | None) -> str | None:
    """供不同骨架选样策略复用同一近似标题归一化规则。"""
    return _normalize_title(title or "")


def is_near_duplicate_title(norm: str, seen: set[str]) -> bool:
    """供不同骨架选样策略复用同一近似标题判断。"""
    return _is_near_duplicate(norm, seen)


def combo_url_sort_key(item: Mapping[str, Any]) -> tuple[Any, ...]:
    """SPEC §5 六级排序键；缺失字段按等价默认值参与排序。

    citation_count 缺省 0、ai_platform_counts 缺省 {}、
    quoted_texts 缺省 []、normalized_url 缺省用 url。

    公开导出供预算淘汰（context_budget）复用，
    保证淘汰顺序与选择排序一致（单一事实来源）。

    入参来自 combo 快照（Stage B 分类行聚合，数值字段由分类阶段
    确定性写入）；对 citation_count 直接 int() 不做防御，异常值
    会让组合失败并落入基础设施失败路径，属可控失败。
    """
    citation_count = item.get("citation_count") or 0
    platforms = item.get("ai_platform_counts") or {}
    quoted_texts = item.get("quoted_texts") or []
    quoted_chars = sum(len("".join(part.split())) for part in quoted_texts)
    normalized_url = item.get("normalized_url") or item.get("url") or ""
    return (
        -int(citation_count),  # 键 1：引用数降序
        -len(platforms),  # 键 2：覆盖平台数降序
        not bool(quoted_texts),  # 键 3：有非空引用文本优先
        -len(quoted_texts),  # 键 4：引用条数降序
        -quoted_chars,  # 键 5：去空白总字符数降序
        str(normalized_url),  # 键 6：URL 升序（最终决胜键）
    )


def _first_pass(
    sorted_items: Sequence[Mapping[str, Any]],
    *,
    limit: int,
    seen: set[str],
) -> tuple[list[int], list[int]]:
    """第一遍：按排序入选，跳过与已入选标题近重复的条目。

    返回 (入选索引, 被拒索引)；两者均按排序顺序排列。
    缺失 title 的条目不参与近重复判断，直接入选。
    """
    chosen: list[int] = []
    rejected: list[int] = []
    for i, item in enumerate(sorted_items):
        if len(chosen) >= limit:
            break
        norm = _normalize_title(item.get("title"))
        if norm is not None:
            if _is_near_duplicate(norm, seen):
                rejected.append(i)
                continue
            seen.add(norm)
        chosen.append(i)
    return chosen, rejected


def _refill(
    sorted_items: Sequence[Mapping[str, Any]],
    *,
    limit: int,
    seen: set[str],
    rejected: Sequence[int],
) -> list[int]:
    """回填：按原排序放行被拒条目中归一化标题与已入选集合不同的变体。

    放行条件放宽为「归一化标题不在已入选集合中」：完全相同标题
    （归一化相同）仍排除，互为包含但归一化不同的变体可补入。
    """
    chosen: list[int] = []
    for i in rejected:
        if len(chosen) >= limit:
            break
        norm = _normalize_title(sorted_items[i].get("title"))
        if norm is not None:
            if norm in seen:
                continue
            seen.add(norm)
        chosen.append(i)
    return chosen


def select_combo_urls(
    urls: Sequence[Mapping[str, Any]],
    *,
    select_k: int,
) -> list[dict[str, Any]]:
    """从 combo 快照中选出最多 select_k 条 URL（SPEC §5）。

    第一遍按排序选入，每近重复组保留排序最高者；若不足 select_k，
    回填被拒条目中归一化标题与已入选集合不同的变体（完全相同者排除）。
    返回选中项的 dict 副本，顺序即排序顺序。
    """
    if select_k < 1:
        raise ValueError(f"select_k 必须 >= 1，收到 {select_k}")

    sorted_items = sorted(urls, key=combo_url_sort_key)

    seen: set[str] = set()
    chosen, rejected = _first_pass(sorted_items, limit=select_k, seen=seen)
    if len(chosen) < select_k:
        # 回填：放行被拒条目中归一化标题与已入选集合不同的变体
        chosen.extend(
            _refill(
                sorted_items,
                limit=select_k - len(chosen),
                seen=seen,
                rejected=rejected,
            )
        )

    # 输出保持排序顺序（去重后按索引升序）
    return [dict(sorted_items[i]) for i in sorted(set(chosen))]
