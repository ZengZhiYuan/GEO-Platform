"""竞品别名生成提示词统一管理。

Prompt 文案与拼装归属本模块；业务校验 / 输出 Schema / 执行逻辑仍留在 competitors.py。
"""

from __future__ import annotations

COMPETITOR_ALIAS_SYSTEM_PROMPT = """你是竞品别名生成助手。

任务：根据竞品名称及可选的描述、官网 URL，生成该竞品的常用别名/简称列表。

输出规则：
1. 只输出一个 JSON 字符串数组，例如 ["别名1","别名2"]。
2. 不要输出解释、前言、后记；不要使用 Markdown 代码围栏。
3. 生成 3 到 8 个互不重复的短别名；单项不得包含英文逗号。
4. 不要输出与竞品名称完全相同的项。
5. 不得编造与输入明显无关的其他实体名称。
6. 中文输出不要使用繁体中文，使用简体中文。
"""


def build_competitor_alias_user_prompt(
    *,
    brand_name: str,
    description: str | None,
    url: str | None,
) -> str:
    lines = [
        "请为下列竞品生成别名 JSON 数组。",
        f"竞品名称：{brand_name}",
    ]
    if description:
        lines.append(f"竞品描述：{description}")
    if url:
        lines.append(f"竞品URL：{url}")
    lines.append("只输出 JSON 字符串数组。")
    return "\n".join(lines)
