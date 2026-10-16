"""Stage B：信源 URL 文章类型 LLM 分类（两级：一级 + 二级）。

Prompt 文案与拼装归属本模块；分类执行逻辑见 classify_source_urls。
version 3：输入从 url/title/quoted_text 采样升级为 url/title/全量正文，
单次 LLM 调用同时输出一级与二级（二级允许 null 显式出口）；动态分批按
token 预算（1 字符 ≈ 1.5 token）与单批 URL 数上限双闸门。
"""

from __future__ import annotations

from typing import Protocol, TypeVar

from pydantic import BaseModel, ConfigDict, Field

from app.geo_generate.article_types import (
    SKELETON_ARTICLE_TYPES,
    get_skeleton_article_subtype,
    get_skeleton_article_type,
)
from app.geo_generate.services.llm import GenerateLlmError
from app.geo_generate.services.skeleton.citations import CitedUrl, SourceGroup

__all__ = [
    "CLASSIFICATION_PROMPT_VERSION",
    "ClassificationBatchOutput",
    "ClassificationItem",
    "classify_source_urls",
    "plan_classification_batches",
]

CLASSIFICATION_PROMPT_VERSION = 3

# 单块固定开销估算（[index] + url + title + content: 渲染字符数）
_CLASSIFICATION_FIXED_BLOCK_CHARS = 200
# token 折算系数：1 字符 ≈ 1.5 token（SPEC §6.2 D9）
_TOKEN_PER_CHAR = 1.5

_CLASSIFICATION_SYSTEM_PROMPT_TEMPLATE = """\
你是 GEO 信源文章类型分类器，负责判断「被 AI 回答引用过的信源页面」属于哪种文章类型（一级），并在适用时进一步细分（二级）。

## 任务
用户消息中每个 `[index]` 块是一个待分类页面；依据其 `url`、`title` 与正文 `content`，先选定一级 `article_type_code`，再在一级存在子类时选定 `article_subtype_code`。

## 输入字段
- `url`：页面地址，路径与栏目名（如 /guide/、/news/）可辅助判断栏目属性。
- `title`：页面标题；可能为空或带站点后缀，不可作为唯一依据。
- `content`：页面正文全文，是判断正文体裁的最直接证据。

## 判定规则
1. 以正文内容与组织形式为准，忽略导航、页脚与营销推广话术。
2. 证据冲突时按 `content` > `title` > `url` 取舍；`title` 为空时仅凭 `content` 与 `url` 判断。
3. 每篇只归一类；内容跨类时按正文主体的主要意图归类。
4. 二级仅在一级有子类时输出；一级无子类时 `article_subtype_code` 必须为 null。
5. 一级有子类但正文证据不足无法判断二级时，`article_subtype_code` 输出 null（一级仍须输出）。

## 输出约束
1. `article_type_code` / `article_subtype_code` 只能取自下方清单的 code，禁止自造、改写或输出类型名称。
2. `classifications` 恰好覆盖用户消息中的全部 index（0 起始连续编号），每个 index 出现且仅出现一次。
3. `article_subtype_code` 非 null 时必须属于所选一级的二级清单。

## 文章类型清单（共 {type_count} 个一级，{subtype_count} 个二级；缩进项为二级）
{article_type_listing}"""


_CLASSIFICATION_USER_PROMPT_TEMPLATE = """\
信源站点：{site_name}（{normalized_domain}）
本批共 {batch_size} 个页面（index 0 到 {last_index}），请为每个 index 各返回一条 classification。

{url_blocks}"""

_CLASSIFICATION_CORRECTION_USER_PROMPT_TEMPLATE = """\
{base_user_prompt}

## 上次输出未通过校验，请修正后重新输出完整结构化结果
逐项自查以下常见问题：
1. `classifications` 条目数不等于 {expected_n}，或 index 未恰好覆盖 0 到 {last_index}（存在缺失或重复）；
2. `article_type_code` 不在系统提示的一级白名单内（注意输出 code，而非类型名称）；
3. `article_subtype_code` 非 null 时不属于所选一级的二级清单，或一级无子类时仍输出了二级。

上次完整输出：
{invalid_output}
"""


def _render_type_listing() -> str:
    lines: list[str] = []
    for item in SKELETON_ARTICLE_TYPES:
        lines.append(f"- {item.code}（{item.name}）：{item.description}")
        for child in item.children:
            lines.append(f"  - {child.code}（{child.name}）：{child.description}")
    return "\n".join(lines)


def build_classification_system_prompt() -> str:
    subtype_count = sum(len(item.children) for item in SKELETON_ARTICLE_TYPES)
    return _CLASSIFICATION_SYSTEM_PROMPT_TEMPLATE.format(
        type_count=len(SKELETON_ARTICLE_TYPES),
        subtype_count=subtype_count,
        article_type_listing=_render_type_listing(),
    )


def _render_classification_url_block(
    index: int, item: CitedUrl, content: str
) -> list[str]:
    """渲染单个 URL 分类块：[index] + url/title + 全量正文。"""
    lines = [f"[{index}]", f"url: {item.url}", f"title: {item.title or ''}"]
    lines.append("content:")
    lines.append(content if content.strip() else "（无正文）")
    return lines


def build_classification_user_prompt(
    *, source: SourceGroup, batch: list[CitedUrl], bodies: dict[str, str]
) -> str:
    block_lines: list[str] = []
    for index, item in enumerate(batch):
        block_lines.extend(
            _render_classification_url_block(index, item, bodies.get(item.url, ""))
        )
        block_lines.append("")
    prompt = _CLASSIFICATION_USER_PROMPT_TEMPLATE.format(
        site_name=source.site_name,
        normalized_domain=source.normalized_domain,
        batch_size=len(batch),
        last_index=len(batch) - 1,
        url_blocks="\n".join(block_lines),
    )
    return prompt.rstrip() + "\n"


def build_classification_correction_user_prompt(
    *,
    base_user_prompt: str,
    invalid_output: str,
    expected_n: int,
) -> str:
    return _CLASSIFICATION_CORRECTION_USER_PROMPT_TEMPLATE.format(
        base_user_prompt=base_user_prompt,
        expected_n=expected_n,
        last_index=expected_n - 1,
        invalid_output=invalid_output,
    )


TModel = TypeVar("TModel", bound=BaseModel)


class ClassificationItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    index: int = Field(ge=0)
    article_type_code: str
    # 二级 code；null = 无子类 / 判不出（显式出口）
    article_subtype_code: str | None = None


class ClassificationBatchOutput(BaseModel):
    """骨架 URL 分类批次结构化输出（OpenAI parse 目标）。"""

    model_config = ConfigDict(extra="forbid")
    classifications: list[ClassificationItem]


class _GenerateParsedLlm(Protocol):
    def generate_parsed(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_format: type[TModel],
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> TModel: ...


def plan_classification_batches(
    items: list[CitedUrl],
    *,
    bodies: dict[str, str],
    token_budget: int,
    max_batch_size: int,
) -> list[list[CitedUrl]]:
    """按 token 预算与单批 URL 数上限动态分批（SPEC §6.2 D9）。

    - 逐块估算 ``token ≈ 1.5 × (len(body) + 固定块开销)``，累加超预算封批；
    - 单块估算即超预算时独占一批（不强行截断正文，LLM 长度拒绝由重试耗尽
      后归 None）；
    - ``max_batch_size`` 为 token 预算之外的第二道闸门。
    """
    if token_budget < 1:
        raise ValueError("token_budget must be >= 1")
    if max_batch_size < 1:
        raise ValueError("max_batch_size must be >= 1")

    batches: list[list[CitedUrl]] = []
    current: list[CitedUrl] = []
    current_tokens = 0
    for item in items:
        body = bodies.get(item.url, "")
        block_tokens = int(
            _TOKEN_PER_CHAR * (len(body) + _CLASSIFICATION_FIXED_BLOCK_CHARS)
        )
        if current and (
            current_tokens + block_tokens > token_budget
            or len(current) >= max_batch_size
        ):
            batches.append(current)
            current = []
            current_tokens = 0
        current.append(item)
        current_tokens += block_tokens
    if current:
        batches.append(current)
    return batches


def classify_source_urls(
    llm: _GenerateParsedLlm,
    *,
    source: SourceGroup,
    bodies: dict[str, str],
    token_budget: int,
    max_batch_size: int,
) -> dict[str, tuple[str, str | None] | None]:
    """按正文 token 预算分批分类；失败 URL 值为 None，不伪造类型。

    返回 ``{url: (article_type_code, article_subtype_code | None) | None}``。
    """
    batches = plan_classification_batches(
        source.urls,
        bodies=bodies,
        token_budget=token_budget,
        max_batch_size=max_batch_size,
    )
    result: dict[str, tuple[str, str | None] | None] = {}
    for batch in batches:
        codes = _classify_batch(llm, source=source, batch=batch, bodies=bodies)
        for item, code in zip(batch, codes, strict=True):
            result[item.url] = code
    return result


def _classify_batch(
    llm: _GenerateParsedLlm,
    *,
    source: SourceGroup,
    batch: list[CitedUrl],
    bodies: dict[str, str],
) -> list[tuple[str, str | None] | None]:
    system_prompt = build_classification_system_prompt()
    user_prompt = build_classification_user_prompt(
        source=source, batch=batch, bodies=bodies
    )
    expected_n = len(batch)

    # 最多两次：retryable 同 Prompt；业务校验失败携带首次结构化输出修正；互不叠加第三次。
    for attempt in range(2):
        try:
            model = llm.generate_parsed(
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                response_format=ClassificationBatchOutput,
                temperature=0,
            )
        except GenerateLlmError as exc:
            if attempt == 0 and exc.retryable:
                continue
            return [None] * expected_n

        parsed = _validate_classification_model(model, expected_n=expected_n)
        if parsed is not None:
            return parsed

        if attempt == 0:
            # 第一轮 user_prompt 未被改动，直接复用为修正提示的 base_user_prompt。
            user_prompt = build_classification_correction_user_prompt(
                base_user_prompt=user_prompt,
                invalid_output=model.model_dump_json(ensure_ascii=False),
                expected_n=expected_n,
            )
            continue
        return [None] * expected_n

    return [None] * expected_n


def _validate_classification_model(
    model: ClassificationBatchOutput,
    *,
    expected_n: int,
) -> list[tuple[str, str | None] | None] | None:
    """校验两级输出：index 覆盖、一级白名单、二级层级归属、无子类一级必 null。

    返回按 index 顺序排列的 ``(type, subtype|None)``；任一违反返回 None。
    """
    items = model.classifications
    if len(items) != expected_n:
        return None

    by_index: dict[int, tuple[str, str | None]] = {}
    for item in items:
        parent = get_skeleton_article_type(item.article_type_code)
        if parent is None:
            return None
        subtype = item.article_subtype_code
        if subtype is not None:
            # 挂错一级（含无子类一级输出二级）视为校验失败
            if get_skeleton_article_subtype(item.article_type_code, subtype) is None:
                return None
        if item.index in by_index:
            return None
        by_index[item.index] = (item.article_type_code, subtype)

    expected_indexes = set(range(expected_n))
    if set(by_index) != expected_indexes:
        return None
    return [by_index[i] for i in range(expected_n)]
