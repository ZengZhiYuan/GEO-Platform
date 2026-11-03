"""run 级整体分析输入：证据冻结、覆盖统计聚合与上下文预算拟合。

SPEC（骨架运行整体分析理由）：
- §5.4 组合成功时从实际 final_urls 冻结原始证据（纯函数，不查可变缓存）；
- §5.1-5.3 批量读取 run 范围、覆盖统计、全部成功 v4/v5/v6/v7/v8/v9 骨架（无 N+1）；
- §6 固定顺序拟合 system+user 字符预算，超预算抛明确错误，不静默丢组。

所有函数只做确定性计算；LLM 调用与任务编排分属 run_analysis /
run_analysis_execution。
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.geo_generate.models import (
    SkeletonAnalysisRun,
    SkeletonArticleGuide,
    SkeletonTask,
    SkeletonUrlClassification,
)
from app.geo_generate.services.skeleton.combo_types import (
    ComboInput,
    ComboUrlInput,
)

logger = logging.getLogger(__name__)

# 证据结构版本：字段形态变化时递增，历史行不回填
RUN_ANALYSIS_EVIDENCE_SCHEMA_VERSION = 1

# 摘录与字段上限（SPEC §5.4）
_QUOTED_TEXTS_MAX = 3
_QUOTED_TEXT_MAX_CHARS = 400
_HEADING_LINES_MAX = 12
_HEADING_LINE_MAX_CHARS = 120
_HEAD_EXCERPT_CHARS = 800
_QUOTE_CONTEXT_CHARS = 600
_TAIL_EXCERPT_CHARS = 400
# head(800) + 2×引文(600) + tail(400) = 2400；区间重叠合并只会减少总量
_EVIDENCE_EXCERPT_BUDGET = _HEAD_EXCERPT_CHARS + 2 * _QUOTE_CONTEXT_CHARS + _TAIL_EXCERPT_CHARS

# 拟合错误码
_EVIDENCE_MISSING = "evidence_missing"
_INPUT_INTEGRITY_ERROR = "input_integrity_error"
_CONTEXT_BUDGET_EXCEEDED = "context_budget_exceeded"


class RunAnalysisInputError(Exception):
    """整体分析输入不可用：code ∈ evidence_missing / input_integrity_error /
    context_budget_exceeded；执行层据此直接失败，不调用 LLM。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _clip(text: str, limit: int) -> tuple[str, bool]:
    """截断到 limit 字符；返回 (文本, 是否被裁剪)。"""
    if len(text) <= limit:
        return text, False
    return text[:limit], True


def _merge_ranges(
    ranges: Sequence[tuple[int, int]], body_len: int
) -> list[tuple[int, int]]:
    """合并重叠/相邻区间并按起点排序；空输入返回空列表。"""
    if not ranges:
        return []
    ordered = sorted(ranges)
    merged = [list(ordered[0])]
    for start, end in ordered[1:]:
        if start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return [
        (max(0, start), min(body_len, end)) for start, end in merged
    ]


def _build_body_excerpts(
    body: str, quoted_texts: Sequence[str]
) -> tuple[list[dict[str, Any]], bool]:
    """确定性摘录：开头 800 + 前两个命中引文附近各 600 + 末尾 400。

    返回 (摘录列表, 是否存在未命中引文)；命中区间与首尾区间重叠时合并。
    """
    body_len = len(body)
    ranges: list[tuple[int, int]] = [(0, min(_HEAD_EXCERPT_CHARS, body_len))]
    missed = False
    hits = 0
    for quote in quoted_texts:
        idx = body.find(quote) if quote else -1
        if idx < 0:
            missed = True
            continue
        if hits >= 2:
            break
        hits += 1
        window_start = max(0, idx - 200)
        ranges.append(
            (window_start, min(body_len, window_start + _QUOTE_CONTEXT_CHARS))
        )
    ranges.append((max(0, body_len - _TAIL_EXCERPT_CHARS), body_len))

    excerpts: list[dict[str, Any]] = []
    for start, end in _merge_ranges(ranges, body_len):
        text = body[start:end]
        excerpts.append(
            {
                "start": start,
                "end": end,
                "text": text,
                "truncated": (start, end) != (0, body_len),
            }
        )
    return excerpts, missed


def build_combo_analysis_evidence(
    *,
    combo: ComboInput,
    final_urls: Sequence[ComboUrlInput],
    bodies: Mapping[str, str],
    normalized_by_url: Mapping[str, str],
) -> dict[str, Any]:
    """冻结组合实际输入证据（纯函数，SPEC §5.4）。

    只处理 final_urls：落选、预算淘汰、正文为空的 URL 不进证据集合。
    样本字段全部为原始事实或确定性裁剪结果，不增加 LLM 调用。
    """
    samples: list[dict[str, Any]] = []
    for item in final_urls:
        body = bodies.get(item.url) or ""
        if not body:
            continue
        normalized_url = normalized_by_url.get(item.url, item.url)
        quoted: list[dict[str, Any]] = []
        for quote in (item.quoted_texts or [])[:_QUOTED_TEXTS_MAX]:
            text, truncated = _clip(str(quote), _QUOTED_TEXT_MAX_CHARS)
            quoted.append({"text": text, "truncated": truncated})
        heading_lines: list[str] = []
        for raw_line in body.splitlines():
            stripped = raw_line.strip()
            if not stripped.startswith("#"):
                continue
            line, _ = _clip(stripped, _HEADING_LINE_MAX_CHARS)
            heading_lines.append(line)
            if len(heading_lines) >= _HEADING_LINES_MAX:
                break
        excerpts, quote_missed = _build_body_excerpts(body, item.quoted_texts or [])
        samples.append(
            {
                "url": item.url,
                "normalized_url": normalized_url,
                "title": item.title,
                "citation_count": int(item.citation_count),
                "ai_platform_counts": dict(item.ai_platform_counts),
                "body_chars": len(body),
                "body_sha256": _sha256(body),
                "quoted_texts": quoted,
                "heading_lines": heading_lines,
                "body_excerpts": excerpts,
                "quote_match_missed": quote_missed,
            }
        )
    return {
        "schema_version": RUN_ANALYSIS_EVIDENCE_SCHEMA_VERSION,
        "samples": samples,
    }


def _guide_sort_key(
    guide: SkeletonArticleGuide,
    *,
    domain_rank: dict[str, int],
    type_rank: dict[tuple[str, str], int],
) -> tuple[int, int, int]:
    """组序 = 白名单顺序 → 一级分类顺序 → 叶子分类顺序；同级按 guide_id。"""
    leaf = (str(guide.article_type_code), str(guide.article_subtype_code or ""))
    return (
        domain_rank.get(str(guide.normalized_domain), len(domain_rank)),
        type_rank.get(leaf, len(type_rank)),
        int(guide.id),
    )


def load_run_analysis_input(db: Session, *, run_id: int) -> dict[str, Any]:
    """批量读取整体分析输入（同 run 范围；无 N+1，不查实时正文缓存）。

    返回 fit_run_analysis_input 接受的 payload：范围 + 覆盖统计 + 全部成功
    v4/v5/v6/v7/v8/v9 组（组内引用证据 key）+ 集中证据样本。只统计本 run 行，天然拒绝跨
    run / 跨租户引用。
    """
    run = db.get(SkeletonAnalysisRun, run_id)
    if run is None or run.is_deleted:
        raise RunAnalysisInputError(
            _INPUT_INTEGRITY_ERROR, f"run 不存在: {run_id}"
        )
    params = dict(run.params or {})

    # 成功 v4/v5/v6/v7/v8/v9 组（join combo task 取域名/站点/类型快照）；排序键与 SPEC §5.3
    # 及周快照一致：冻结白名单序 → 一级声明序 → 叶子声明序，同级 guide_id 稳定
    guide_rows = list(
        db.execute(
            select(SkeletonArticleGuide, SkeletonTask)
            .join(SkeletonTask, SkeletonTask.id == SkeletonArticleGuide.skeleton_task_id)
            .where(
                SkeletonArticleGuide.run_id == run_id,
                SkeletonArticleGuide.status == "succeeded",
                SkeletonArticleGuide.is_deleted.is_(False),
                SkeletonTask.is_deleted.is_(False),
            )
            .order_by(SkeletonArticleGuide.id.asc())
        ).all()
    )
    domain_rank = {
        str(domain): index
        for index, domain in enumerate(params.get("source_domain_whitelist") or [])
    }
    type_rank: dict[tuple[str, str], int] = {}
    order = 0
    for type_def in params.get("article_types") or []:
        primary = str(type_def.get("code") or "")
        type_rank[(primary, "")] = order
        order += 1
        for child in type_def.get("children") or []:
            type_rank[(primary, str(child.get("code") or ""))] = order
            order += 1

    groups: list[dict[str, Any]] = []
    evidence_samples: dict[str, dict[str, Any]] = {}
    for guide, task in guide_rows:
        domain = str(task.normalized_domain or "")
        leaf = (str(task.article_type_code or ""), str(task.article_subtype_code or ""))

        evidence = guide.analysis_evidence or None
        refs: list[str] = []
        if evidence is not None:
            for sample in evidence.get("samples") or []:
                key = f"{sample['normalized_url']}#{sample['body_sha256'][:12]}"
                existing = evidence_samples.get(key)
                if existing is None:
                    evidence_samples[key] = sample
                elif existing.get("body_sha256") != sample.get("body_sha256"):
                    # 同 URL 不同正文版本：key 加摘要后缀区分，分别保留
                    key = f"{key}-{len(evidence_samples)}"
                    evidence_samples[key] = sample
                refs.append(key)

        guide_json = guide.guide_json or {}
        # 非 v4/v5/v6/v7/v8/v9（历史 v3 / 异常结构）不参与整体分析：groups 必须与周快照
        # 拟推送的成功 v4/v5/v6/v7/v8/v9 集合一致；计数随之不等 → input_integrity_error
        if int(guide_json.get("schema_version") or 0) not in (4, 5, 6, 7, 8, 9):
            logger.warning(
                "骨架整体分析跳过非 v4/v5/v6/v7/v8/v9 成功 guide run_id=%s guide_id=%s "
                "schema_version=%s",
                run_id,
                guide.id,
                guide_json.get("schema_version"),
            )
            continue
        sections = str(guide_json.get("sections") or "")
        buzzwords = [str(w) for w in guide_json.get("buzzwords") or []]
        llm_input_ids = guide.llm_input_url_ids
        groups.append(
            {
                "guide_id": int(guide.id),
                "task_id": int(task.id),
                "normalized_domain": domain,
                "site_name": task.site_name or domain,
                "type_code": leaf[0],
                "subtype_code": leaf[1],
                "type_name": task.article_type_name or leaf[0],
                "sections": sections,
                "buzzwords": buzzwords,
                "url_count": int(guide.url_count or 0),
                "actual_input_count": (
                    len(llm_input_ids) if llm_input_ids is not None else None
                ),
                "evidence_refs": refs,
            }
        )
    groups.sort(key=lambda g: _guide_sort_key_by_fields(g, domain_rank=domain_rank, type_rank=type_rank))

    coverage = _build_coverage(db, run=run, groups=groups, evidence_samples=evidence_samples)
    return {
        "schema_version": 1,
        "run_context": {
            "run_id": int(run.id),
            "project_id": int(run.project_id),
            "project_name": str(params.get("project_name") or ""),
            "window_start": _iso(run.window_start),
            "window_end": _iso(run.window_end),
            "source_domain_whitelist": list(params.get("source_domain_whitelist") or []),
            "run_analysis_version": int(params.get("run_analysis_version") or 0),
        },
        "article_types": list(params.get("article_types") or []),
        "coverage": coverage,
        "groups": groups,
        "evidence_samples": evidence_samples,
        "evidence_selection": {
            "total": len(evidence_samples),
            "included": 0,
            "omitted": 0,
            "note": None,
        },
    }


def _guide_sort_key_by_fields(
    group: dict[str, Any],
    *,
    domain_rank: dict[str, int],
    type_rank: dict[tuple[str, str], int],
) -> tuple[int, int, int]:
    leaf = (str(group["type_code"]), str(group["subtype_code"]))
    return (
        domain_rank.get(str(group["normalized_domain"]), len(domain_rank)),
        type_rank.get(leaf, len(type_rank)),
        int(group["guide_id"]),
    )


def _iso(value: datetime) -> str:
    return value.isoformat() if value is not None else ""


def _build_coverage(
    db: Session,
    *,
    run: SkeletonAnalysisRun,
    groups: list[dict[str, Any]],
    evidence_samples: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """聚合覆盖统计：run 计数 + 各信源/分类的候选、输入、成功骨架与失败分布。"""
    domain_agg: dict[str, dict[str, Any]] = {}
    leaf_agg: dict[tuple[str, str], dict[str, Any]] = {}

    def _domain_entry(domain: str) -> dict[str, Any]:
        return domain_agg.setdefault(
            domain,
            {
                "normalized_domain": domain,
                "site_name": None,
                "candidate_count": 0,
                "fetch_succeeded_count": 0,
                "fetch_failed_count": 0,
                "fetch_error_counts": {},
                "combo_input_count": 0,
                "combo_input_known": True,
                "succeeded_guides": 0,
            },
        )

    # 分类明细聚合：候选数 / 抓取成败 / 失败原因（URL 级，非 task 级）
    rows = db.execute(
        select(
            SkeletonUrlClassification.normalized_domain,
            SkeletonUrlClassification.site_name,
            SkeletonUrlClassification.article_type_code,
            SkeletonUrlClassification.article_subtype_code,
            SkeletonUrlClassification.fetch_status,
            SkeletonUrlClassification.fetch_error,
            SkeletonUrlClassification.normalized_url,
        ).where(
            SkeletonUrlClassification.run_id == int(run.id),
            SkeletonUrlClassification.is_deleted.is_(False),
        )
    ).all()
    unique_urls: set[str] = set()
    for row in rows:
        domain = str(row.normalized_domain or "")
        entry = _domain_entry(domain)
        entry["candidate_count"] += 1
        if entry["site_name"] is None and row.site_name:
            entry["site_name"] = row.site_name
        if row.fetch_status == "succeeded":
            entry["fetch_succeeded_count"] += 1
        elif row.fetch_status == "failed":
            entry["fetch_failed_count"] += 1
            reason = str(row.fetch_error or "unknown")
            entry["fetch_error_counts"][reason] = (
                entry["fetch_error_counts"].get(reason, 0) + 1
            )
        if row.article_type_code is not None:
            leaf = (
                str(row.article_type_code),
                str(row.article_subtype_code or ""),
            )
            leaf_entry = leaf_agg.setdefault(
                leaf,
                {
                    "type_code": leaf[0],
                    "subtype_code": leaf[1],
                    "candidate_count": 0,
                    "combo_input_count": 0,
                    "combo_input_known": True,
                    "succeeded_guides": 0,
                },
            )
            leaf_entry["candidate_count"] += 1
        unique_urls.add(str(row.normalized_url or row.normalized_domain))

    # 成功骨架数与实际输入数：按组聚合；证据缺失时输入数标记未知
    group_urls_by_domain: dict[str, set[str]] = {}
    group_urls_by_leaf: dict[tuple[str, str], set[str]] = {}
    for group in groups:
        domain = str(group["normalized_domain"])
        leaf = (str(group["type_code"]), str(group["subtype_code"]))
        _domain_entry(domain)["succeeded_guides"] += 1
        leaf_entry = leaf_agg.setdefault(
            leaf,
            {
                "type_code": leaf[0],
                "subtype_code": leaf[1],
                "candidate_count": 0,
                "combo_input_count": 0,
                "combo_input_known": True,
                "succeeded_guides": 0,
            },
        )
        leaf_entry["succeeded_guides"] += 1
        urls = group_urls_by_domain.setdefault(domain, set())
        leaf_urls = group_urls_by_leaf.setdefault(leaf, set())
        for ref in group["evidence_refs"]:
            sample = evidence_samples.get(ref)
            if sample is None:
                continue
            urls.add(str(sample["normalized_url"]))
            leaf_urls.add(str(sample["normalized_url"]))
        if group["actual_input_count"] is None:
            entry = _domain_entry(domain)
            entry["combo_input_known"] = False
            leaf_entry["combo_input_known"] = False

    for domain, urls in group_urls_by_domain.items():
        entry = _domain_entry(domain)
        entry["combo_input_count"] = len(urls)
    for leaf, urls in group_urls_by_leaf.items():
        leaf_agg[leaf]["combo_input_count"] = len(urls)

    # 白名单中出现但无候选的信源也要出现在覆盖说明中
    for domain in run.params.get("source_domain_whitelist") or []:
        _domain_entry(str(domain))

    sources = []
    for entry in domain_agg.values():
        sources.append(
            {
                "normalized_domain": entry["normalized_domain"],
                "site_name": entry["site_name"],
                "candidate_count": entry["candidate_count"],
                "fetch_succeeded_count": entry["fetch_succeeded_count"],
                "fetch_failed_count": entry["fetch_failed_count"],
                "fetch_error_counts": entry["fetch_error_counts"],
                "combo_input_count": (
                    entry["combo_input_count"] if entry["combo_input_known"] else None
                ),
                "succeeded_guides": entry["succeeded_guides"],
            }
        )
    sources.sort(key=lambda item: item["normalized_domain"])
    classifications = []
    for entry in leaf_agg.values():
        classifications.append(
            {
                "type_code": entry["type_code"],
                "subtype_code": entry["subtype_code"],
                "candidate_count": entry["candidate_count"],
                "combo_input_count": (
                    entry["combo_input_count"] if entry["combo_input_known"] else None
                ),
                "succeeded_guides": entry["succeeded_guides"],
            }
        )
    classifications.sort(key=lambda item: (item["type_code"], item["subtype_code"]))

    return {
        "url_total": int(run.url_total or 0),
        "url_fetch_succeeded": int(run.url_fetch_succeeded or 0),
        "url_fetch_failed": int(run.url_fetch_failed or 0),
        "url_classified": int(run.url_classified or 0),
        "url_classification_failed": int(run.url_classification_failed or 0),
        "combo_total": int(run.combo_total or 0),
        "combo_succeeded": int(run.combo_succeeded or 0),
        "combo_skipped": int(run.combo_skipped or 0),
        "combo_failed": int(run.combo_failed or 0),
        "candidate_unique_url_count": len(unique_urls) if rows else 0,
        "sources": sources,
        "classifications": classifications,
    }


def _render_input(payload: Mapping[str, Any], render: Callable[..., tuple[str, str]]) -> tuple[str, str]:
    result = render(payload)
    return str(result[0]), str(result[1])


def _evidence_sample_key(sample: Mapping[str, Any]) -> str:
    return f"{sample['normalized_url']}#{sample['body_sha256'][:12]}"


def _validate_base(
    payload: Mapping[str, Any],
) -> list[dict[str, Any]]:
    """完整性校验：成功计数与有效组一致、每组证据存在且含正文摘录。"""
    groups = list(payload.get("groups") or [])
    samples: Mapping[str, dict[str, Any]] = payload.get("evidence_samples") or {}
    coverage = payload.get("coverage") or {}
    combo_succeeded = int(coverage.get("combo_succeeded") or 0)
    if combo_succeeded != len(groups):
        raise RunAnalysisInputError(
            _INPUT_INTEGRITY_ERROR,
            f"combo_succeeded={combo_succeeded} 与成功组数 {len(groups)} 不一致",
        )
    if not groups:
        raise RunAnalysisInputError(
            _EVIDENCE_MISSING, "无成功骨架组，不生成整体分析"
        )
    for group in groups:
        refs = list(group.get("evidence_refs") or [])
        if not refs:
            raise RunAnalysisInputError(
                _EVIDENCE_MISSING,
                f"guide={group.get('guide_id')} 缺少冻结证据",
            )
        for ref in refs:
            sample = samples.get(ref)
            if sample is None:
                raise RunAnalysisInputError(
                    _EVIDENCE_MISSING,
                    f"guide={group.get('guide_id')} 证据 {ref} 不存在",
                )
            if not sample.get("body_excerpts"):
                raise RunAnalysisInputError(
                    _EVIDENCE_MISSING,
                    f"guide={group.get('guide_id')} 证据 {ref} 无正文摘录",
                )
    return groups


def _has_excerpt(sample: Mapping[str, Any]) -> bool:
    return bool(sample.get("body_excerpts"))


def fit_run_analysis_input(
    payload: Mapping[str, Any],
    *,
    max_prompt_chars: int,
    render: Callable[[Mapping[str, Any]], tuple[str, str]],
) -> dict[str, Any]:
    """按固定顺序拟合整体分析输入（SPEC §6），超预算抛 context_budget_exceeded。

    顺序：必需内容（范围+覆盖+全部骨架）→ 每组一篇带正文摘录的证据。
    不继续填满预算。同 URL 同正文摘要复用同一证据对象；同 URL 不同正文
    版本分别保留；相同正文不同 URL 保留独立元数据并加相同内容分组标记。
    render 必须传入与执行期相同的 system/user 渲染函数（预算口径一致）。
    """
    if max_prompt_chars <= 0:
        raise ValueError("max_prompt_chars must be positive")

    groups = _validate_base(payload)
    all_samples: Mapping[str, dict[str, Any]] = payload.get("evidence_samples") or {}

    # 相同正文摘要（不同 URL）：分配相同内容分组标记，不合并来源
    group_marks: dict[str, str] = {}
    for ref, sample in all_samples.items():
        digest = str(sample.get("body_sha256") or "")
        group_marks.setdefault(digest, f"content-{digest[:12]}")
    duplicates: set[str] = set()
    digest_counts: dict[str, int] = {}
    for sample in all_samples.values():
        digest = str(sample.get("body_sha256") or "")
        digest_counts[digest] = digest_counts.get(digest, 0) + 1
    duplicates = {digest for digest, n in digest_counts.items() if n > 1}

    def _build_fitted(included_refs: set[str]) -> dict[str, Any]:
        """构造拟合结果：试算与最终返回共用同一路径（预算口径唯一事实源）。

        note 文案随 omitted 变化，两处若各写一份会让试算长度与最终长度漂移。
        """
        omitted_count = len(all_samples) - len(included_refs)
        fitted: dict[str, Any] = {
            **payload,
            "groups": [
                {**g, "evidence_refs": [r for r in g["evidence_refs"][:1] if r in included_refs]}
                for g in groups
            ],
            "evidence_samples": {r: all_samples[r] for r in sorted(included_refs)},
            "evidence_selection": {
                "total": len(all_samples),
                "included": len(included_refs),
                "omitted": omitted_count,
                "note": (
                    f"每组按冻结顺序选一篇证据；omitted={omitted_count}；"
                    "发送时仅保留引文前150字符、正文摘录前500字符，不代表全文或全部样本"
                ),
            },
        }
        if duplicates:
            for ref, sample in list(fitted["evidence_samples"].items()):
                digest = str(sample.get("body_sha256") or "")
                if digest in duplicates:
                    fitted["evidence_samples"][ref] = {
                        **sample,
                        "duplicate_content_group": group_marks[digest],
                    }
        return fitted

    def _render_length(included_refs: set[str]) -> int:
        system, user = _render_input(_build_fitted(included_refs), render)
        return len(system) + len(user)

    base_included: set[str] = set()
    if _render_length(base_included) > max_prompt_chars:
        raise RunAnalysisInputError(
            _CONTEXT_BUDGET_EXCEEDED,
            f"必需内容（范围/覆盖/全部骨架）超过预算 {max_prompt_chars} 字符",
        )

    # 每组固定选择首篇带正文摘录的证据，不随预算增加样本。
    for group in groups:
        picked = next(
            (
                ref
                for ref in group["evidence_refs"]
                if _has_excerpt(all_samples[ref])
            ),
            None,
        )
        if picked is None:
            raise RunAnalysisInputError(
                _EVIDENCE_MISSING,
                f"guide={group['guide_id']} 无带正文摘录的证据",
            )
        base_included.add(picked)
    if _render_length(base_included) > max_prompt_chars:
        raise RunAnalysisInputError(
            _CONTEXT_BUDGET_EXCEEDED,
            f"每组至少一篇证据无法放入预算 {max_prompt_chars}",
        )

    included = base_included
    fitted = _build_fitted(included)
    system, user = _render_input(fitted, render)
    # 与试算同一构造路径：此处不可能超预算；保留断言防止未来路径漂移
    if len(system) + len(user) > max_prompt_chars:
        raise RunAnalysisInputError(
            _CONTEXT_BUDGET_EXCEEDED,
            f"拟合结果超过预算 {max_prompt_chars} 字符",
        )
    return fitted
