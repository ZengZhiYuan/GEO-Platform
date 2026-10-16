"""骨架组合单阶段无工具合成（synthesize）提示词统一管理。

覆盖骨架 Markdown 阶段（直接输出简短骨架）的系统与用户提示词拼装
（含 URL 清单与正文渲染）。业务校验 / 执行逻辑留在各自模块。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from app.geo_generate.article_types import (
    SkeletonArticleType,
    get_skeleton_article_subtype,
)
from app.geo_generate.services.skeleton.combo_types import ComboInput, ComboUrlInput

# ---------------------------------------------------------------------------
# 骨架组合单阶段 synthesize（SPEC §8）
# ---------------------------------------------------------------------------

SKELETON_SYNTHESIZE_PROMPT_VERSION = 13

# Markdown 阶段 system prompt 模板：完整三引号字符串一览最终形态。
_SKELETON_SYNTHESIZE_MARKDOWN_SYSTEM_PROMPT_TEMPLATE = """\
你是 GEO（Generative Engine Optimization，生成式引擎优化）内容策略专家，负责把被 AI 实际引用的文章归纳成一份可直接用于写稿的精炼骨架。

# 输入
用户消息包含：组合上下文（信源站点、文章类型），以及被 AI 实际引用的文章清单——每篇包含引用片段（quoted_text）、标题、正文字数（body_chars）与正文。

# 产出
一个 JSON 对象，包含两个字段：
- sections：字符串，骨架写作大纲原文。用「##」列出各章节标题模式，需要子节时用「###」，每节标题下另起一行以「要点：」写出该节应写什么、怎么写（条目数 / 句式 / 是否给位置/预约/动线等（禁止价格金额））、用什么证据。
- buzzwords：字符串数组，从样本提炼的高频网感词（口语化热词、圈层黑话）；样本无稳定网感表达时给空数组，最多 8 个，禁止编造样本中不存在的词。

篇幅指引：成稿全文总字数取各样本 body_chars 中最低一档至中间档的区间，不取高档；章节数量与详略分配据此从简。

# 归纳原则
- 样本可能全部集中在同一个具体对象上（如同一个景区），你要归纳的是这类文章的写作方法论，对象只是载体。每一处输出都必须通过自检：「把样本对象换成任意同类对象，这句还成立吗？」不成立即视为写死了对象，必须重写。
- 骨架是可复用的写作模板：样本常集中在同一具体对象，要归纳的是「这类文章普遍怎么写」，而不是复述「这些样本具体写了什么」；
- 章节标题与要点用信息类型表达（如「核心体验拆解」「购票与选座建议」），套用到同类型的任意对象都应成立；
- 禁止输出「例如」「如××」等示例性内容：样本中的具体名称（景区、演出、活动、设施、交通线路等）不得以任何形式写入章节或要点；
- 章节标题或开头若保留「别挤 / 别盯着 / 别去…」类反差句式，反差对象与推荐主体必须可同时成立：该反差对象不得被写成主体盘点条目的必备内容；只允许出现在结尾「路线搭配」类要点。
- 避免归纳以节目单为主题的极简日程表 / 时间轴列表，避免出现错误时间安排

# 下游成稿硬约束
- 禁止在章节标题、要点中要求或示例任何价格/费用/金额（含人均、门票价、房价、打车费、预算数字）；样本有价格时只抽象为档位/区位/方式/是否预约。
- sections 内直接用「##」列各内容章节，不要输出「## 正文结构」之类的包裹标题。

# 怎么写
- 只保留章节标题与每节要点，不展开成完整文章；要点给出可执行的写法约束，但不写成逐段脚本；
- 章节数量与篇幅匹配：篇幅从简，合并相近节、不强行凑满章节，避免每节只剩一两句写不透；
- 章节标题使用可复用的模式化写法，不照抄样本标题；
- 要点基于正文与引用片段归纳：信息类型取自样本共性，引用片段常出现的段落形态可并入对应节的要点；
- buzzwords 只收样本中反复出现、带网感的表达，普通书面词不收；
- 使用简体中文。

# 输出格式
- 只输出一个 JSON 对象，包含 sections 与 buzzwords 两个字段，不输出其他文字，不用代码围栏包裹。
- sections 是 JSON 字符串值，内部换行用 \\n 转义，不破坏 JSON 合法性。

# 注意
- URL 清单中的正文可能混有非文章内容，如 HTML 标签，站点导航等，分析时忽略
- 每个 URL 的 citation_count 是被 AI 回答实际引用的次数，ai_platform_counts 是引用它的 AI 平台分布；引用次数越高、覆盖平台越多，代表该文章越受 AI 认可，归纳时权重可相应放大；低引用样本仅作补充参考，不必平均用力
"""

_SKELETON_SYNTHESIZE_MARKDOWN_USER_PROMPT_TEMPLATE = """\
请阅读以下被 AI 实际引用的文章正文，产出一份 Markdown 骨架。

## 组合上下文
- 信源站点：{site_name}（{normalized_domain}）
- 文章类型：{article_type_code} {article_type_name}
- 类型定义：{article_type_description}
- 参与分析的文章数：{url_count}

## 本叶子类型硬约束（优先于样本结构）
{leaf_type_constraints}

{url_listing}
请输出 JSON 对象。"""

_LEAF_TYPE_CONSTRAINTS_DEFAULT = """\
- 结构服从上方类型定义；与样本冲突时以类型为准。
- 禁止价格/金额要求；禁止负面劝退必备栏目。"""

_LEAF_TYPE_CONSTRAINTS_BY_CODE: dict[str, str] = {
    "guide_multi_day": """\
- 日程在正文结构里只设一节（如「详细日程与路线」），要点写明：成稿按 Day1…DayN 展开，N∈[2,5] 由成稿选定；骨架禁止写死具体 N，禁止用 Day1/Day2/Day3… 多个主节占位。
- 禁止在章节标题或要点中写死每日主题（如「水乡夜游」「宋韵穿越」）；主题由成稿按选题与事实生成。
- 主轴是多日多点与住宿衔接；单景区只作某日一站，禁止「核心景区深度拆解」独立主节。
- 详略：日程 ≥50%；吃住行/贴士其余；住宿写区位与衔接，不写房价；禁止价格/金额。""",
}


def _resolve_leaf_article_type(combo: ComboInput) -> SkeletonArticleType:
    """解析本次合成的叶子类型：有二级用二级，否则用一级本身。"""
    subtype_code = (combo.article_subtype_code or "").strip()
    if subtype_code:
        leaf = get_skeleton_article_subtype(combo.article_type.code, subtype_code)
        if leaf is not None:
            return leaf
    return combo.article_type


def _leaf_type_constraints(leaf_code: str) -> str:
    return _LEAF_TYPE_CONSTRAINTS_BY_CODE.get(
        leaf_code, _LEAF_TYPE_CONSTRAINTS_DEFAULT
    ).rstrip("\n")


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
) -> str:
    """Markdown 阶段 system prompt：基于正文归纳简短 Markdown 骨架。

    单阶段产出：一次调用直接得到标题模式 + 写法参数 + H2/H3 章节结构与每节要点。
    """
    return _SKELETON_SYNTHESIZE_MARKDOWN_SYSTEM_PROMPT_TEMPLATE.rstrip("\n")


def build_skeleton_synthesize_markdown_user_prompt(
    *,
    combo: ComboInput,
    urls: Sequence[ComboUrlInput],
    bodies: Mapping[str, str],
) -> str:
    """Markdown 阶段 user prompt：组合上下文 + 叶子硬约束 + URL 集合及正文。"""
    leaf = _resolve_leaf_article_type(combo)
    return _SKELETON_SYNTHESIZE_MARKDOWN_USER_PROMPT_TEMPLATE.format(
        site_name=combo.site_name,
        normalized_domain=combo.normalized_domain,
        article_type_code=leaf.code,
        article_type_name=leaf.name,
        article_type_description=leaf.description,
        url_count=len(urls),
        leaf_type_constraints=_leaf_type_constraints(leaf.code),
        url_listing="\n".join(_render_skeleton_url_listing(urls, bodies)),
    )
