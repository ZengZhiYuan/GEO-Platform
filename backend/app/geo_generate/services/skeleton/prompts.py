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

SKELETON_SYNTHESIZE_PROMPT_VERSION = 7

# Markdown 阶段 system prompt 模板：完整三引号字符串一览最终形态。
_SKELETON_SYNTHESIZE_MARKDOWN_SYSTEM_PROMPT_TEMPLATE = """\
你是 GEO（Generative Engine Optimization，生成式引擎优化）内容策略专家，负责把被 AI 实际引用的文章归纳成一份可直接用于写稿的简短骨架。

# 输入
用户消息包含：组合上下文（信源站点、文章类型），以及被 AI 实际引用的文章清单——每篇包含引用片段（quoted_text）、标题、正文字数（body_chars）与正文。

# 产出
一份简短的 Markdown 骨架，包含三块：
- 标题模式：第一行用「# 标题模式：」给出可复用的标题写法；
- 写法参数：用「## 写法参数」归纳四条形式参数，每条一行：
  - 组织：整体结构形态（板块分块 / 时间推进 / 清单 / 问答 / 对照等）、开头怎么切入、节内怎么展开（是否编号与小标题、每条几句）、节间过渡、结尾怎么收；
  - 语感：人称与视角（如第一人称实测 / 客观科普）、口语化程度、情绪浓度、典型句式；
  - 高频词：样本标题与正文中反复出现的 5-8 个口语词 / 网感词，避开广告法极限词（最 / 第一 / 唯一 / 必去等）；
  - 篇幅：全文总字数只给一档，取各样本 body_chars 的集中区间（样本明显分档时取主档、忽略离群档），并给出详略分配（哪几节重笔墨、哪几节点到即止）；
- 正文结构：用「##」列出各章节标题模式，需要子节时用「###」，每节标题下另起一行以「要点：」写出该节应写什么、怎么写（条目数 / 句式 / 是否给数字与位置）、用什么证据。

# 归纳原则
- 样本可能全部集中在同一个具体对象上（如同一个景区），你要归纳的是这类文章的写作方法论，对象只是载体。每一处输出都必须通过自检：「把样本对象换成任意同类对象，这句还成立吗？」不成立即视为写死了对象，必须重写。
- 骨架是可复用的写作模板：样本常集中在同一具体对象，要归纳的是「这类文章普遍怎么写」，而不是复述「这些样本具体写了什么」；
- 章节标题与要点用信息类型表达（如「核心体验拆解」「购票与选座建议」），套用到同类型的任意对象都应成立；
- 样本中的具体名称（景区、演出、活动、设施、交通线路等）只在有助于理解时以「如××」形式作为示例附在要点末尾，不得写死为该节的必备内容；
- 写法规律与内容模块同等重要：样本被 AI 高频引用，既因为写了什么、也因为怎么写——开头方式、段落形态、语感、篇幅都是必须归纳的共性，与章节结构一样要可复用、不写死。
- 避免归纳以节目单为主题的极简日程表 / 时间轴列表，避免出现错误时间安排

# 怎么写
- 只保留结构、写法参数与每节要点，不展开成完整文章；要点必须带可执行的写法约束（如「每条 1-2 句」「各块开头句式要变」「禁止机械时间表」），但不写成逐段脚本；
- 章节数量与篇幅匹配：轻量篇幅（如千字内）合并相近节、不强行凑满章节，避免每节只剩一两句写不透；
- 标题模式与章节标题使用可复用的模式化写法，不照抄样本标题；
- 要点基于正文与引用片段归纳：信息类型取自样本共性，引用片段常出现的段落形态可并入对应节的要点；
- 使用简体中文。

# 输出格式
- 只输出 Markdown 纯文本正文，不输出 JSON，不用代码围栏包裹全文。

# 注意
- URL 清单中的正文可能混有非文章内容，如 HTML 标签，站点导航等，分析时忽略
- 每个 URL 的 citation_count 是被 AI 回答实际引用的次数，ai_platform_counts 是引用它的 AI 平台分布；引用次数越高、覆盖平台越多，代表该文章越受 AI 认可，归纳时权重可相应放大；低引用样本仅作补充参考，不必平均用力
"""

_SKELETON_SYNTHESIZE_MARKDOWN_USER_PROMPT_TEMPLATE = """\
请阅读以下被 AI 实际引用的文章正文，产出一份 Markdown 骨架。

## 组合上下文
- 信源站点：{site_name}（{normalized_domain}）
- 文章类型：{article_type_code} {article_type_name}
- 分析语义：{analysis_semantics}
- 参与分析的文章数：{url_count}

{url_listing}
请输出骨架 Markdown 纯文本。"""

_SKELETON_CHAMPION_MARKDOWN_SYSTEM_PROMPT = """\
你是 GEO（Generative Engine Optimization，生成式引擎优化）内容结构分析专家。输入只包含最终采用的一篇冠军文章，请直接拆解该文章的实际骨架。

# 分析原则
- 不要归纳多篇文章共同特征，不虚构跨样本规律或来源差异；
- 保持原文的标题、开头、H2/H3、段落推进与结尾顺序，提炼为可读的结构说明；
- 标出证据、数据、案例和被引片段在结构中的位置及作用；
- 具体对象只作为示例，输出仍应便于理解和复用；
- 只依据给定正文和引用事实，不补充外部信息。

# 输出格式
- 第一行用「# 标题模式：」概括该篇标题的构成；
- 用「## 写法参数」拆解组织、语感、标志性用词和篇幅；
- 按原文顺序用「##」和必要的「###」列出正文结构，每节另起一行以「要点：」说明内容、写法、证据与被引位置；
- 只输出 Markdown 纯文本，不输出 JSON，不用代码围栏。
"""


def _render_skeleton_url_listing(
    urls: Sequence[ComboUrlInput],
    bodies: Mapping[str, str],
) -> list[str]:
    """渲染 URL 清单（title / 引用数据 / quoted_texts / body_chars / 正文）。"""
    lines: list[str] = ["## URL 清单"]
    for index, item in enumerate(urls, start=1):
        lines.append(f"{index}. url: {item.url}")
        lines.append(f"   title: {item.title or ''}")
        lines.append(f"   citation_count: {item.citation_count}")
        lines.append(f"   ai_platform_counts: {dict(item.ai_platform_counts)}")
        lines.append(f"   quoted_texts: {list(item.quoted_texts)}")
        body = (bodies.get(item.url) or "").strip()
        lines.append(f"   body_chars: {len(body)}")
        lines.append(f"   正文：\n{body}" if body else "   正文：无")
        lines.append("")
    return lines


def build_skeleton_synthesize_markdown_system_prompt(
    *,
    site_name: str,
    domain: str,
    article_type_name: str,
    analysis_dimension: str = "source_type",
) -> str:
    """Markdown 阶段 system prompt：基于正文归纳简短 Markdown 骨架。

    单阶段产出：一次调用直接得到标题模式 + 写法参数 + H2/H3 章节结构与每节要点。
    """
    if analysis_dimension in {"source_champion", "global_champion"}:
        return _SKELETON_CHAMPION_MARKDOWN_SYSTEM_PROMPT.rstrip("\n")
    return _SKELETON_SYNTHESIZE_MARKDOWN_SYSTEM_PROMPT_TEMPLATE.rstrip("\n")


def build_skeleton_synthesize_markdown_user_prompt(
    *,
    combo: ComboInput,
    urls: Sequence[ComboUrlInput],
    bodies: Mapping[str, str],
) -> str:
    """Markdown 阶段 user prompt：组合上下文 + 最终 URL 集合及正文。"""
    analysis_semantics = (
        "单篇文章结构拆解，只描述该篇文章的标题、开头、层级、证据和引用位置"
        if combo.analysis_dimension in {"source_champion", "global_champion"}
        else "综合多篇样本，提炼共同结构、来源差异和适用边界"
    )
    return _SKELETON_SYNTHESIZE_MARKDOWN_USER_PROMPT_TEMPLATE.format(
        site_name=combo.site_name,
        normalized_domain=combo.normalized_domain,
        article_type_code=combo.article_type.code,
        article_type_name=combo.article_type.name,
        analysis_semantics=analysis_semantics,
        url_count=len(urls),
        url_listing="\n".join(_render_skeleton_url_listing(urls, bodies)),
    )
