"""生成域 AI 归纳与竞品别名提示词。"""

from __future__ import annotations

# 用户提示词总长度上限（字符）。超出时优先保留知识模板，裁剪素材全文。
AI_SUMMARIZE_MAX_USER_PROMPT_CHARS = 80_000

AI_SUMMARIZE_SYSTEM_PROMPT = """你是品牌知识库归纳助手。

任务：根据「当前品牌知识 Markdown」与「所选素材解析全文」，输出更新后的整份品牌知识 Markdown。

输出规则：
1. 严格按给定模板中的固定标题结构输出整份 md，不得增删或改写标题层级/标题文案。
   品牌知识模板使用五个一级标题（# 标题），不得输出二级 ## 作为模板骨架，不得增删或改写这五个标题文案。
2. 只输出 Markdown 正文，不要输出解释、前言、后记或代码围栏包裹。
3. 不得编造素材与既有知识中都不存在的事实；素材不足时保留或收敛既有内容，不要臆造。
4. 在既有知识基础上结合素材更新；人工编辑内容允许被全量覆盖。
"""

COMPETITOR_ALIAS_SYSTEM_PROMPT = """你是竞品别名生成助手。

任务：根据竞品名称及可选的描述、官网 URL，生成该竞品的常用别名/简称列表。

输出规则：
1. 只输出一个 JSON 字符串数组，例如 ["别名1","别名2"]。
2. 不要输出解释、前言、后记；不要使用 Markdown 代码围栏。
3. 生成 3 到 8 个互不重复的短别名；单项不得包含英文逗号。
4. 不要输出与竞品名称完全相同的项。
5. 不得编造与输入明显无关的其他实体名称。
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



def build_ai_summarize_user_prompt(
    *,
    template_md: str,
    material_texts: list[str],
) -> str:
    """拼接知识模板整份 md 与素材全文，并按 AI_SUMMARIZE_MAX_USER_PROMPT_CHARS 裁剪。"""
    header = (
        "请在既有品牌知识基础上，结合下列素材更新内容。"
        "本次为全量覆盖：人工编辑内容允许被覆盖。"
        "请严格按模板标题输出整份 Markdown，只输出 md，不编造。\n\n"
    )
    template_block = f"## 当前品牌知识（模板结构含既有内容）\n\n{template_md.strip()}\n\n"
    materials_header = "## 所选素材解析全文\n\n"

    budget = AI_SUMMARIZE_MAX_USER_PROMPT_CHARS - len(header) - len(template_block) - len(
        materials_header
    )
    if budget < 0:
        # 模板本身过大：保留指令头，裁剪模板，素材省略。
        fixed = header + "## 当前品牌知识（模板结构含既有内容）\n\n"
        remain = AI_SUMMARIZE_MAX_USER_PROMPT_CHARS - len(fixed) - len("\n\n## 所选素材解析全文\n\n")
        truncated_template = template_md.strip()
        if remain < 0:
            remain = 0
        if len(truncated_template) > remain:
            truncated_template = truncated_template[:remain]
        return (
            f"{fixed}{truncated_template}\n\n"
            f"## 所选素材解析全文\n\n"
        )[:AI_SUMMARIZE_MAX_USER_PROMPT_CHARS]

    parts: list[str] = []
    used = 0
    for index, text in enumerate(material_texts, start=1):
        block = f"### 素材 {index}\n\n{text.strip()}\n\n"
        if used + len(block) > budget:
            remain = budget - used
            if remain <= 0:
                break
            parts.append(block[:remain])
            used = budget
            break
        parts.append(block)
        used += len(block)

    prompt = header + template_block + materials_header + "".join(parts)
    if len(prompt) > AI_SUMMARIZE_MAX_USER_PROMPT_CHARS:
        return prompt[:AI_SUMMARIZE_MAX_USER_PROMPT_CHARS]
    return prompt
