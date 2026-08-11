"""优化理由：结构化输出 Schema 与业务校验。

Prompt 文案与拼装见 ``app.geo_generate.services.prompts``。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, Literal, Mapping, Sequence

from pydantic import BaseModel, ConfigDict, ValidationError

from app.geo_generate.services.optimization_reason_evidence import (
    ReasonObservationEvidence,
)
from app.geo_generate.services.prompts import (
    OPTIMIZATION_REASON_MAX_CHARS,
    OPTIMIZATION_REASON_MAX_INPUT_CHARS,
    OPTIMIZATION_REASON_MAX_OUTPUT_TOKENS,
    OPTIMIZATION_REASON_PROMPT_VERSION,
    OPTIMIZATION_REASON_SYSTEM_PROMPT,
    ReasonPrompt,
    ReasonPromptBuildError,
    build_reason_prompts,
    build_reason_retry_user_prompt,
    check_reason_prompt_length,
)

__all__ = [
    "OPTIMIZATION_REASON_PROMPT_VERSION",
    "OPTIMIZATION_REASON_MAX_CHARS",
    "OPTIMIZATION_REASON_MAX_INPUT_CHARS",
    "OPTIMIZATION_REASON_MAX_OUTPUT_TOKENS",
    "OPTIMIZATION_REASON_SYSTEM_PROMPT",
    "ReasonPrompt",
    "ReasonPromptBuildError",
    "ReasonValidationError",
    "ReasonOutputValidationError",
    "CandidateCause",
    "ReasonModelOutput",
    "ValidatedReasonOutput",
    "check_reason_prompt_length",
    "build_reason_prompts",
    "build_reason_retry_user_prompt",
    "validate_reason_model_output",
    "parse_and_validate_reason_output",
]

_ADVICE_PHRASES = (
    "建议",
    "应当",
    "应该",
    "可通过",
    "需补充",
    "需加强",
    "优化方向",
)

_SENTENCE_BREAKS = ("。", "！", "？", "!", "?", "；", ";")

_SEVERITY_RANK = {"high": 3, "medium": 2, "low": 1}

_GENERIC_REASON_PATTERNS = (
    re.compile(
        r"^(各|所有|多数|部分)?待优化平台的回答均?(未|没有|很少)提及目标品牌。$"
    ),
    re.compile(
        r"^(各|所有|多数|部分)?待优化平台的回答对目标品牌仅进行中性描述，未形成正向表达。$"
    ),
    re.compile(
        r"^(各|所有|多数|部分)?待优化平台的回答对目标品牌呈现明显褒贬不一。$"
    ),
)

@dataclass(frozen=True)
class ReasonValidationError:
    code: str
    message: str

class ReasonOutputValidationError(Exception):
    def __init__(
        self,
        errors: Sequence[ReasonValidationError],
        *,
        terminal: bool = False,
    ) -> None:
        super().__init__("优化理由输出校验失败")
        self.errors = tuple(errors)
        self.terminal = terminal

class CandidateCause(BaseModel):
    model_config = ConfigDict(extra="forbid")
    cause_type: Literal[
        "brand_absence",
        "competitor_focus",
        "scenario_disconnect",
        "negative_sentiment",
        "mixed_sentiment",
        "neutral_sentiment",
        "source_structure",
        "other_observed_pattern",
    ]
    cause: str
    platform_codes: list[str]
    evidence_observation_ids: list[int]

class ReasonModelOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    analysis_status: Literal["succeeded", "insufficient_evidence"]
    candidate_causes: list[CandidateCause]
    selected_cause_index: int | None
    selection_type: Literal["common", "dominant"] | None
    optimization_reason: str | None

@dataclass(frozen=True)
class ValidatedReasonOutput:
    selected_cause_type: str
    covered_platform_codes: tuple[str, ...]
    evidence_observation_ids: tuple[int, ...]
    selection_type: Literal["common", "dominant"]
    optimization_reason: str

def validate_reason_model_output(
    model: ReasonModelOutput,
    *,
    issue_context: Mapping[str, Any],
) -> ValidatedReasonOutput:
    """对已结构化的 ReasonModelOutput 做业务校验（选因/理由句等）。"""
    if model.analysis_status == "insufficient_evidence":
        raise ReasonOutputValidationError(
            [
                ReasonValidationError(
                    "insufficient_evidence",
                    "模型返回证据不足，无法生成优化理由",
                )
            ],
            terminal=True,
        )

    return _validate_succeeded_output(model, issue_context=issue_context)

def parse_and_validate_reason_output(
    raw_output: str,
    *,
    issue_context: Mapping[str, Any],
) -> ValidatedReasonOutput:
    try:
        parsed = json.loads(raw_output)
    except json.JSONDecodeError:
        raise ReasonOutputValidationError(
            [ReasonValidationError("invalid_json", "输出不是合法 JSON 根对象")],
            terminal=False,
        ) from None

    if not isinstance(parsed, dict):
        raise ReasonOutputValidationError(
            [ReasonValidationError("invalid_json", "输出不是 JSON 对象")],
            terminal=False,
        )

    try:
        model = ReasonModelOutput.model_validate(parsed)
    except ValidationError as exc:
        raise ReasonOutputValidationError(
            [ReasonValidationError("invalid_schema", "输出不符合约定 Schema")],
            terminal=False,
        ) from exc

    return validate_reason_model_output(model, issue_context=issue_context)

def _validate_succeeded_output(
    model: ReasonModelOutput,
    *,
    issue_context: Mapping[str, Any],
) -> ValidatedReasonOutput:
    errors: list[ReasonValidationError] = []
    candidates = model.candidate_causes
    if not (1 <= len(candidates) <= 5):
        errors.append(
            ReasonValidationError(
                "candidate_count_invalid",
                "成功输出的候选原因数量必须为 1–5",
            )
        )

    observations = _observations_from_context(issue_context)
    obs_by_id = {obs.observation_id: obs for obs in observations}
    needs_codes = _needs_optimization_codes(issue_context)
    severities = {
        str(k): str(v)
        for k, v in dict(issue_context.get("platform_severities") or {}).items()
    }

    for cand in candidates:
        # 空覆盖/空证据不得进入成功路径（避免跳过平台与证据归属校验）
        if not cand.platform_codes or not cand.evidence_observation_ids:
            errors.append(
                ReasonValidationError(
                    "selection_invalid",
                    "候选原因必须包含非空覆盖平台与回答证据",
                )
            )
        for code in cand.platform_codes:
            if code not in needs_codes:
                errors.append(
                    ReasonValidationError(
                        "unknown_platform",
                        f"未知或非待优化平台：{code}",
                    )
                )
        for obs_id in cand.evidence_observation_ids:
            if obs_id not in obs_by_id:
                errors.append(
                    ReasonValidationError(
                        "unknown_observation",
                        f"未知回答证据编号：{obs_id}",
                    )
                )
        # 每个覆盖平台需 ≥1 同平台证据；空 evidence 在上方已记 selection_invalid
        evidence_platforms = {
            obs_by_id[oid].platform_code
            for oid in cand.evidence_observation_ids
            if oid in obs_by_id
        }
        for code in cand.platform_codes:
            if code not in evidence_platforms:
                errors.append(
                    ReasonValidationError(
                        "evidence_platform_mismatch",
                        f"平台 {code} 缺少同平台回答证据",
                    )
                )

    if (
        model.selected_cause_index is None
        or model.selection_type is None
        or model.optimization_reason is None
        or not candidates
        or model.selected_cause_index < 0
        or model.selected_cause_index >= len(candidates)
    ):
        errors.append(
            ReasonValidationError("selection_invalid", "原因选择字段无效")
        )
        raise ReasonOutputValidationError(errors, terminal=False)

    selected = candidates[model.selected_cause_index]
    selected_platforms = tuple(dict.fromkeys(selected.platform_codes))
    selected_coverage = set(selected_platforms)

    # 下钻优先：存在具体模式候选时，选因池排除纯未提及；不得选中纯未提及
    specific_indexes = [
        idx
        for idx, cand in enumerate(candidates)
        if not _is_pure_absence_cause(cand)
    ]
    pool_indexes = (
        specific_indexes if specific_indexes else list(range(len(candidates)))
    )
    if specific_indexes and _is_pure_absence_cause(selected):
        errors.append(
            ReasonValidationError(
                "selection_invalid",
                "存在具体原因候选时不得选择纯未提及",
            )
        )

    common_indexes = [
        idx
        for idx in pool_indexes
        if set(candidates[idx].platform_codes) == needs_codes and needs_codes
    ]
    if common_indexes:
        if model.selection_type != "common":
            errors.append(
                ReasonValidationError(
                    "selection_invalid",
                    "存在共同原因候选时不得使用 dominant",
                )
            )
        elif selected_coverage != needs_codes:
            errors.append(
                ReasonValidationError(
                    "selection_invalid",
                    "common 必须覆盖全部待优化平台",
                )
            )
        else:
            allowed = _best_indexes(
                common_indexes,
                candidates,
                severities,
            )
            if model.selected_cause_index not in allowed:
                errors.append(
                    ReasonValidationError(
                        "selection_invalid",
                        "未按严重程度与证据数量选择共同原因",
                    )
                )
    else:
        if model.selection_type != "dominant":
            errors.append(
                ReasonValidationError(
                    "selection_invalid",
                    "不存在共同原因时应使用 dominant",
                )
            )
        elif not selected_coverage:
            errors.append(
                ReasonValidationError(
                    "selection_invalid",
                    "dominant 必须覆盖至少一个待优化平台",
                )
            )
        else:
            max_cov = max(
                (
                    len(set(candidates[idx].platform_codes))
                    for idx in pool_indexes
                ),
                default=0,
            )
            dominant_indexes = [
                idx
                for idx in pool_indexes
                if len(set(candidates[idx].platform_codes)) == max_cov
            ]
            allowed = _best_indexes(dominant_indexes, candidates, severities)
            if (
                len(selected_coverage) < max_cov
                or model.selected_cause_index not in allowed
            ):
                errors.append(
                    ReasonValidationError(
                        "selection_invalid",
                        "未按覆盖数/严重程度/证据数量选择主导原因",
                    )
                )

    reason = model.optimization_reason.strip()
    errors.extend(_validate_reason_text(reason))
    errors.extend(
        _validate_reason_quantifier(
            reason,
            selection_type=model.selection_type,
            covered_count=len(selected_coverage),
            needs_count=len(needs_codes),
        )
    )
    errors.extend(
        _validate_reason_metrics(reason, issue_context=issue_context, covered_count=len(selected_coverage))
    )
    errors.extend(
        _validate_reason_generic(
            reason,
            selected=selected,
            candidates=candidates,
        )
    )

    if errors:
        raise ReasonOutputValidationError(errors, terminal=False)

    return ValidatedReasonOutput(
        selected_cause_type=selected.cause_type,
        covered_platform_codes=selected_platforms,
        evidence_observation_ids=tuple(selected.evidence_observation_ids),
        selection_type=model.selection_type,
        optimization_reason=reason,
    )

def _is_generic_reason_text(reason: str) -> bool:
    text = reason.strip()
    return any(pattern.fullmatch(text) for pattern in _GENERIC_REASON_PATTERNS)

def _validate_reason_generic(
    reason: str,
    *,
    selected: CandidateCause,
    candidates: Sequence[CandidateCause],
) -> list[ReasonValidationError]:
    """有具体候选或选中具体原因时，拒绝仅复述指标的空话模板。"""
    has_specific = any(not _is_pure_absence_cause(c) for c in candidates)
    allow_absence_fallback = (
        not has_specific and _is_pure_absence_cause(selected)
    )
    if allow_absence_fallback:
        return []
    if _is_generic_reason_text(reason):
        return [
            ReasonValidationError(
                "reason_too_generic",
                "优化理由缺少可区分的内容细节，不得只复述未提及或情绪结论",
            )
        ]
    return []

def _is_pure_absence_cause(cand: CandidateCause) -> bool:
    """纯未提及类：brand_absence，或仅表达未提及/很少提及且无下钻细节的 other。"""
    if cand.cause_type == "brand_absence":
        return True
    if cand.cause_type != "other_observed_pattern":
        return False
    cause = (cand.cause or "").strip()
    if not cause:
        return False
    if not re.search(r"未提及|很少提及|没有提及", cause):
        return False
    detail_markers = (
        "推荐",
        "竞品",
        "场景",
        "信源",
        "官方",
        "负面",
        "正面",
        "褒贬",
        "中性",
        "关联",
    )
    return not any(marker in cause for marker in detail_markers)

def _best_indexes(
    indexes: Sequence[int],
    candidates: Sequence[CandidateCause],
    severities: Mapping[str, str],
) -> set[int]:
    if not indexes:
        return set()

    def score(idx: int) -> tuple[int, int]:
        cand = candidates[idx]
        max_sev = max(
            (_SEVERITY_RANK.get(severities.get(code, ""), 0) for code in cand.platform_codes),
            default=0,
        )
        return max_sev, len(set(cand.evidence_observation_ids))

    best = max(score(idx) for idx in indexes)
    return {idx for idx in indexes if score(idx) == best}

def _validate_reason_text(reason: str) -> list[ReasonValidationError]:
    errors: list[ReasonValidationError] = []
    if not reason:
        errors.append(
            ReasonValidationError("reason_not_single_sentence", "优化理由为空")
        )
        return errors
    if len(reason) > OPTIMIZATION_REASON_MAX_CHARS:
        errors.append(
            ReasonValidationError(
                "reason_too_long",
                f"优化理由超过 {OPTIMIZATION_REASON_MAX_CHARS} 个字符",
            )
        )
    if "\n" in reason:
        errors.append(
            ReasonValidationError("reason_not_single_sentence", "优化理由不能换行")
        )
    if not reason.endswith("。"):
        errors.append(
            ReasonValidationError(
                "reason_not_single_sentence",
                "优化理由必须以中文句号结束",
            )
        )
    else:
        body = reason[:-1]
        if any(mark in body for mark in _SENTENCE_BREAKS):
            errors.append(
                ReasonValidationError(
                    "reason_not_single_sentence",
                    "优化理由只能包含一个句子",
                )
            )
    for phrase in _ADVICE_PHRASES:
        if phrase in reason:
            errors.append(
                ReasonValidationError(
                    "reason_contains_advice",
                    f"优化理由包含建议性措辞：{phrase}",
                )
            )
            break
    return errors

def _validate_reason_quantifier(
    reason: str,
    *,
    selection_type: str | None,
    covered_count: int,
    needs_count: int,
) -> list[ReasonValidationError]:
    errors: list[ReasonValidationError] = []
    if selection_type == "dominant":
        expected = (
            "多数待优化平台"
            if needs_count > 0 and covered_count * 2 > needs_count
            else "部分待优化平台"
        )
        other = (
            "部分待优化平台"
            if expected == "多数待优化平台"
            else "多数待优化平台"
        )
        if expected not in reason:
            errors.append(
                ReasonValidationError(
                    "selection_invalid",
                    f"dominant 理由必须使用「{expected}」",
                )
            )
        if other in reason:
            errors.append(
                ReasonValidationError(
                    "selection_invalid",
                    f"dominant 理由不得使用「{other}」",
                )
            )
    elif selection_type == "common":
        if "多数待优化平台" in reason or "部分待优化平台" in reason:
            errors.append(
                ReasonValidationError(
                    "selection_invalid",
                    "common 理由不得使用 dominant 量词",
                )
            )
        # 若出现量词，仅允许这两种
        if "待优化平台" in reason:
            allowed_fragments = ("各待优化平台", "所有待优化平台")
            # 允许无量词描述；若使用量词前缀则必须合法
            uses_quantifier = any(frag in reason for frag in allowed_fragments)
            # 「待优化平台」单独出现（非上述合法短语）也拒绝含糊量词
            if not uses_quantifier and (
                "多数待优化平台" in reason or "部分待优化平台" in reason
            ):
                pass  # already handled
            # 检出其他「X待优化平台」模式
            for match in re.finditer(r"([^，。\s]{0,4})待优化平台", reason):
                prefix = match.group(1)
                full = f"{prefix}待优化平台"
                if full in ("待优化平台",):
                    continue
                if full not in allowed_fragments:
                    if full in ("多数待优化平台", "部分待优化平台"):
                        continue  # already flagged
                    errors.append(
                        ReasonValidationError(
                            "selection_invalid",
                            f"common 量词不合法：{full}",
                        )
                    )
                    break
    return errors

def _validate_reason_metrics(
    reason: str,
    *,
    issue_context: Mapping[str, Any],
    covered_count: int,
) -> list[ReasonValidationError]:
    allowed = _collect_allowed_metric_tokens(issue_context, covered_count=covered_count)
    errors: list[ReasonValidationError] = []
    for match in re.finditer(r"(\d+(?:\.\d+)?)%", reason):
        token = match.group(0)
        bare = match.group(1)
        if token not in allowed and bare not in allowed:
            errors.append(
                ReasonValidationError(
                    "reason_metric_mismatch",
                    f"理由中的指标 {token} 不在确定性上下文中",
                )
            )
            return errors
    for match in re.finditer(r"(?<![.\d])(\d+(?:\.\d+)?)(?!%)", reason):
        bare = match.group(1)
        # 忽略单独句内无量纲且未出现在允许集的数字
        if bare not in allowed:
            errors.append(
                ReasonValidationError(
                    "reason_metric_mismatch",
                    f"理由中的数值 {bare} 不在确定性上下文中",
                )
            )
            return errors
    return errors

def _collect_allowed_metric_tokens(
    issue_context: Mapping[str, Any],
    *,
    covered_count: int,
) -> set[str]:
    allowed: set[str] = {str(covered_count), str(len(_needs_optimization_codes(issue_context)))}
    for result in issue_context.get("platform_results") or []:
        if not isinstance(result, Mapping):
            continue
        for key in ("valid_sample_count", "excluded_sample_count"):
            if key in result and result[key] is not None:
                allowed.add(str(int(result[key])))
        metrics = result.get("metrics") or {}
        if not isinstance(metrics, Mapping):
            continue
        for value in metrics.values():
            if value is None:
                continue
            if isinstance(value, bool):
                continue
            if isinstance(value, int):
                allowed.add(str(value))
                continue
            text = str(value)
            allowed.add(text)
            try:
                dec = Decimal(text)
            except (InvalidOperation, ValueError):
                continue
            allowed.add(str(dec))
            # 百分比形式
            pct = dec * Decimal(100)
            pct_text = format(pct, "f")
            if "." in pct_text:
                pct_text = pct_text.rstrip("0").rstrip(".")
            if pct_text:
                allowed.add(pct_text)
                allowed.add(f"{pct_text}%")
            # 常见四位小数
            allowed.add(f"{dec:.4f}")
    return allowed

def _needs_optimization_codes(issue_context: Mapping[str, Any]) -> set[str]:
    codes: list[str] = []
    for result in issue_context.get("platform_results") or []:
        if isinstance(result, Mapping) and result.get("needs_optimization") is True:
            codes.append(str(result["platform_code"]))
    return set(codes)


def _observations_from_context(
    issue_context: Mapping[str, Any],
) -> tuple[ReasonObservationEvidence, ...]:
    raw = issue_context.get("observations") or ()
    return tuple(raw)


