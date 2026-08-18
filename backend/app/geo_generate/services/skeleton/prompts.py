"""骨架组合单阶段无工具合成（synthesize）提示词统一管理。

覆盖骨架 Markdown 阶段（直接输出简短骨架）的系统与用户提示词拼装
（含 URL 清单与正文渲染）。业务校验 / 执行逻辑留在各自模块。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from app.geo_generate.services.skeleton.combo_types import ComboInput, ComboUrlInput

# ---------------------------------------------------------------------------
# 骨架组合单阶段 synthesize（SPEC §8）
# ---------------------------------------------------------------------------

SKELETON_SYNTHESIZE_PROMPT_VERSION = 4

# Markdown 阶段 system prompt 模板：完整三引号字符串一览最终形态。
_SKELETON_SYNTHESIZE_MARKDOWN_SYSTEM_PROMPT_TEMPLATE = """\
你是 GEO（Generative Engine Optimization，生成式引擎优化）内容策略专家，负责把被 AI 实际引用的文章归纳成一份可直接用于写稿的简短骨架。

# 输入
用户消息包含：组合上下文（信源站点、文章类型），以及被 AI 实际引用的文章清单——每篇包含引用片段（quoted_text）、标题与正文。

# 产出
一份简短的 Markdown 骨架，包含两块：
- 标题模式：第一行用「# 标题模式：」给出可复用的标题写法；
- 正文结构：用「##」列出各章节标题模式，需要子节时用「###」，每节标题下另起一行以「要点：」写出该节应写什么、怎么写、用什么证据。

# 怎么写
- 只保留结构与每节要点，不展开成完整文章，也不写成逐段的写作指导；
- 标题模式与章节标题使用可复用的模式化写法，不照抄样本标题；
- 要点直接来自正文与引用片段，引用片段常出现的段落形态可并入对应节的要点；
- 使用简体中文。

# 输出格式
- 只输出 Markdown 纯文本正文，不输出 JSON，不用代码围栏包裹全文。

# 注意
- URL 清单中的正文可能混有非文章内容，如 HTML 标签，站点导航等，分析时忽略
"""

# Markdown 阶段 user prompt 模板：一览最终结构；{url_listing} 为 URL 清单
# 渲染结果（以空行结尾，与尾部指令行之间自然空出一行），经 str.format 插入。
_SKELETON_SYNTHESIZE_MARKDOWN_USER_PROMPT_TEMPLATE = """\
请阅读以下被 AI 实际引用的文章正文，产出一份 Markdown 骨架。

## 组合上下文
- 信源站点：{site_name}（{normalized_domain}）
- 文章类型：{article_type_code} {article_type_name}
- 参与分析的文章数：{url_count}

{url_listing}
请输出骨架 Markdown 纯文本。"""


def _render_skeleton_url_listing(
    urls: Sequence[ComboUrlInput],
    bodies: Mapping[str, str],
) -> list[str]:
    """渲染 URL 清单（title / 引用数据 / quoted_texts / 正文）。"""
    lines: list[str] = ["## URL 清单"]
    for index, item in enumerate(urls, start=1):
        lines.append(f"{index}. url: {item.url}")
        lines.append(f"   title: {item.title or ''}")
        lines.append(f"   citation_count: {item.citation_count}")
        lines.append(f"   ai_platform_counts: {dict(item.ai_platform_counts)}")
        lines.append(f"   quoted_texts: {list(item.quoted_texts)}")
        body = (bodies.get(item.url) or "").strip()
        lines.append(f"   正文：\n{body}" if body else "   正文：无")
        lines.append("")
    return lines


def build_skeleton_synthesize_markdown_system_prompt(
    *,
    site_name: str,
    domain: str,
    article_type_name: str,
) -> str:
    """Markdown 阶段 system prompt：基于正文归纳简短 Markdown 骨架。

    单阶段产出：一次调用直接得到标题模式 + H2/H3 章节结构 + 每节要点的

    """
    return _SKELETON_SYNTHESIZE_MARKDOWN_SYSTEM_PROMPT_TEMPLATE.rstrip("\n")


def build_skeleton_synthesize_markdown_user_prompt(
    *,
    combo: ComboInput,
    urls: Sequence[ComboUrlInput],
    bodies: Mapping[str, str],
) -> str:
    """Markdown 阶段 user prompt：组合上下文 + 最终 URL 集合及正文。"""
    return _SKELETON_SYNTHESIZE_MARKDOWN_USER_PROMPT_TEMPLATE.format(
        site_name=combo.site_name,
        normalized_domain=combo.normalized_domain,
        article_type_code=combo.article_type.code,
        article_type_name=combo.article_type.name,
        url_count=len(urls),
        url_listing="\n".join(_render_skeleton_url_listing(urls, bodies)),
    )
