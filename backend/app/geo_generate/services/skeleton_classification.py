"""Stage B：信源 URL 文章类型 LLM 分类。"""

from __future__ import annotations

import json
from typing import Protocol

from app.geo_generate.article_types import (
    SKELETON_ARTICLE_TYPE_CODES,
    SKELETON_ARTICLE_TYPES,
)
from app.geo_generate.services.llm import GenerateLlmError
from app.geo_generate.services.skeleton_citations import CitedUrl, SourceGroup

CLASSIFICATION_PROMPT_VERSION = 1
_QUOTED_TEXT_PROMPT_SAMPLES = 2


class _GenerateTextLlm(Protocol):
    def generate_text(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> str: ...


def classify_source_urls(
    llm: _GenerateTextLlm,
    *,
    source: SourceGroup,
    batch_size: int,
) -> dict[str, str | None]:
    """按 URL 顺序分批分类；失败 URL 值为 None，不伪造类型。"""
    if batch_size < 1:
        raise ValueError("batch_size must be >= 1")

    result: dict[str, str | None] = {}
    urls = list(source.urls)
    for start in range(0, len(urls), batch_size):
        batch = urls[start : start + batch_size]
        codes = _classify_batch(llm, source=source, batch=batch)
        for item, code in zip(batch, codes, strict=True):
            result[item.url] = code
    return result


def _classify_batch(
    llm: _GenerateTextLlm,
    *,
    source: SourceGroup,
    batch: list[CitedUrl],
) -> list[str | None]:
    system_prompt = _build_system_prompt()
    user_prompt = _build_user_prompt(source=source, batch=batch)
    expected_n = len(batch)

    # 最多两次：retryable 同 Prompt；非法输出携带首次完整输出修正；互不叠加第三次。
    for attempt in range(2):
        try:
            raw = llm.generate_text(
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                temperature=0,
            )
        except GenerateLlmError as exc:
            if attempt == 0 and exc.retryable:
                continue
            return [None] * expected_n

        parsed = _parse_and_validate(raw, expected_n=expected_n)
        if parsed is not None:
            return parsed

        if attempt == 0:
            user_prompt = _build_correction_user_prompt(
                base_user_prompt=user_prompt,
                invalid_output=raw,
                expected_n=expected_n,
            )
            continue
        return [None] * expected_n

    return [None] * expected_n


def _build_system_prompt() -> str:
    lines = [
        "你是 GEO 信源文章类型分类器。",
        "请根据每个 URL 的 url / title / quoted_text，从下列 12 类中选择唯一 article_type_code。",
        "必须只从清单选择 code，禁止自造类型；输出严格 JSON，不要 Markdown。",
        "输出格式：",
        '{"classifications": [{"index": <int>, "article_type_code": "<code>"}, ...]}',
        "index 为 User Prompt 中的 0-based 编号，必须齐全且不重复。",
        "",
        "文章类型清单：",
    ]
    for item in SKELETON_ARTICLE_TYPES:
        lines.append(f"- {item.code} | {item.name} | {item.description}")
    return "\n".join(lines)


def _build_user_prompt(*, source: SourceGroup, batch: list[CitedUrl]) -> str:
    lines = [
        f"信源站点：{source.site_name}（{source.normalized_domain}）",
        f"本批共 {len(batch)} 个 URL，请为每个 index 返回一个 article_type_code。",
        "",
    ]
    for index, item in enumerate(batch):
        quotes = item.quoted_texts[:_QUOTED_TEXT_PROMPT_SAMPLES]
        lines.append(f"[{index}]")
        lines.append(f"url: {item.url}")
        lines.append(f"title: {item.title or ''}")
        if quotes:
            lines.append("quoted_text:")
            for quote in quotes:
                lines.append(f"- {quote}")
        else:
            lines.append("quoted_text: (none)")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def _build_correction_user_prompt(
    *,
    base_user_prompt: str,
    invalid_output: str,
    expected_n: int,
) -> str:
    return (
        f"{base_user_prompt}\n"
        "上次输出无效。请只输出修正后的严格 JSON："
        f'{{"classifications":[{{"index":0,"article_type_code":"<code>"}},...]}}；'
        f"index 必须恰好覆盖 0..{expected_n - 1} 且不重复，"
        "article_type_code 必须属于系统提示中的 12 类白名单。\n"
        "上次完整输出：\n"
        f"{invalid_output}\n"
    )


def _parse_and_validate(raw: str, *, expected_n: int) -> list[str | None] | None:
    try:
        data = json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    items = data.get("classifications")
    if not isinstance(items, list) or len(items) != expected_n:
        return None

    by_index: dict[int, str] = {}
    for item in items:
        if not isinstance(item, dict):
            return None
        index = item.get("index")
        code = item.get("article_type_code")
        if not isinstance(index, int) or isinstance(index, bool):
            return None
        if not isinstance(code, str) or code not in SKELETON_ARTICLE_TYPE_CODES:
            return None
        if index in by_index:
            return None
        by_index[index] = code

    expected_indexes = set(range(expected_n))
    if set(by_index) != expected_indexes:
        return None
    return [by_index[i] for i in range(expected_n)]
