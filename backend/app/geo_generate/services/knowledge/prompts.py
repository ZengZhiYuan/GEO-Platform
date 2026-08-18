"""品牌知识 AI 归纳提示词统一管理。

Prompt 文案与拼装归属本模块；业务校验 / 输出 Schema / 执行逻辑仍留在 service.py。
"""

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
5. 中文输出不要使用繁体中文，使用简体中文。
"""


# user prompt 模板：一览最终结构；{template_md} 为知识模板整份 md，
# {materials_block} 为全部素材块拼接结果，均经 str.format 插入。
_AI_SUMMARIZE_USER_PROMPT_TEMPLATE = """\
请在既有品牌知识基础上，结合下列素材更新内容。本次为全量覆盖：人工编辑内容允许被覆盖。请严格按模板标题输出整份 Markdown，只输出 md，不编造。

## 当前品牌知识（模板结构含既有内容）

{template_md}

## 所选素材解析全文

{materials_block}"""

# 单个素材块模板：{index} 为 1-based 序号，{text} 为素材解析全文。
_MATERIAL_BLOCK_TEMPLATE = """\
### 素材 {index}

{text}

"""


def _render_user_prompt(template_md: str, materials_block: str) -> str:
    return _AI_SUMMARIZE_USER_PROMPT_TEMPLATE.format(
        template_md=template_md,
        materials_block=materials_block,
    )


def build_ai_summarize_user_prompt(
    *,
    template_md: str,
    material_texts: list[str],
) -> str:
    """填充知识模板整份 md 与素材全文，并按 AI_SUMMARIZE_MAX_USER_PROMPT_CHARS 裁剪。"""
    template_body = template_md.strip()
    # 无素材时的整段长度即固定开销；余量全部留给素材块
    budget = AI_SUMMARIZE_MAX_USER_PROMPT_CHARS - len(_render_user_prompt(template_body, ""))
    if budget < 0:
        # 模板本身过大：保留指令头，裁剪模板，素材省略。
        remain = AI_SUMMARIZE_MAX_USER_PROMPT_CHARS - len(_render_user_prompt("", ""))
        truncated_template = template_body[: max(remain, 0)]
        return _render_user_prompt(truncated_template, "")[
            :AI_SUMMARIZE_MAX_USER_PROMPT_CHARS
        ]

    parts: list[str] = []
    used = 0
    for index, text in enumerate(material_texts, start=1):
        block = _MATERIAL_BLOCK_TEMPLATE.format(index=index, text=text.strip())
        if used + len(block) > budget:
            remain = budget - used
            if remain <= 0:
                break
            parts.append(block[:remain])
            used = budget
            break
        parts.append(block)
        used += len(block)

    prompt = _render_user_prompt(template_body, "".join(parts))
    if len(prompt) > AI_SUMMARIZE_MAX_USER_PROMPT_CHARS:
        return prompt[:AI_SUMMARIZE_MAX_USER_PROMPT_CHARS]
    return prompt
