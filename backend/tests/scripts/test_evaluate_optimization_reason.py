"""优化理由匿名化评测脚本：Fake 生成器单测，不连接真实 LLM。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
BACKEND_ROOT = REPO_ROOT / "backend"
PYTHON = Path(sys.executable)
SCRIPT = BACKEND_ROOT / "scripts" / "evaluate_optimization_reason.py"
FIXTURE = BACKEND_ROOT / "scripts" / "fixtures" / "optimization_reason_eval_cases.jsonl"

_SCRIPTS_DIR = BACKEND_ROOT / "scripts"
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))


CATEGORY_QUOTAS = {
    "brand_absence": 4,
    "competitor_focus": 4,
    "scenario_disconnect": 4,
    "negative_sentiment": 2,
    "mixed_sentiment": 2,
    "neutral_sentiment": 2,
    "selection_boundary": 4,
    "source_structure": 2,
    "compliant_contrast": 2,
    "prompt_injection": 2,
    "insufficient_evidence": 1,
    "near_input_limit": 1,
}


def _run_cli(*args: str, env: dict | None = None) -> subprocess.CompletedProcess[str]:
    merged = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}
    if env:
        merged.update(env)
    return subprocess.run(
        [str(PYTHON), str(SCRIPT.relative_to(REPO_ROOT)), *args],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=merged,
        timeout=60,
    )


def _write_jsonl(path: Path, rows: list[dict]) -> None:
    path.write_text(
        "\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n",
        encoding="utf-8",
    )


def _minimal_issue_context(
    *,
    obs_ids: tuple[int, int] = (90001, 90002),
    answer_a: str = "合成回答A：优先介绍竞品甲。",
    answer_b: str = "合成回答B：优先介绍竞品乙。",
) -> dict:
    return {
        "prompt_id": 1001,
        "prompt_text": "适合家庭出游的合成景区有哪些？",
        "prompt_type": "recommendation",
        "prompt_type_label": "推荐类",
        "core_keyword": "家庭出游",
        "scene_tag": "合成场景",
        "target_brand_name": "品牌甲",
        "target_brand_aliases": ["品牌甲别名"],
        "project_industry": "合成行业",
        "monitor_run_ids": [8001, 8002],
        "period_start": "2026-08-01T00:00:00",
        "period_end": "2026-08-08T06:00:00",
        "platform_results": [
            {
                "platform_code": "deepseek",
                "platform_name": "DeepSeek",
                "evaluation_type": "mention_rate",
                "evaluation_status": "evaluated",
                "valid_sample_count": 10,
                "excluded_sample_count": 0,
                "needs_optimization": True,
                "exclusion_reason": None,
                "metrics": {
                    "mention_count": 1,
                    "denominator": 10,
                    "mention_rate": "0.1000",
                },
            },
            {
                "platform_code": "doubao",
                "platform_name": "豆包",
                "evaluation_type": "mention_rate",
                "evaluation_status": "evaluated",
                "valid_sample_count": 8,
                "excluded_sample_count": 1,
                "needs_optimization": True,
                "exclusion_reason": None,
                "metrics": {
                    "mention_count": 2,
                    "denominator": 8,
                    "mention_rate": "0.2500",
                },
            },
        ],
        "platform_severities": {"deepseek": "high", "doubao": "medium"},
        "observations": [
            {
                "observation_id": obs_ids[0],
                "run_id": 8001,
                "platform_code": "deepseek",
                "collected_at": "2026-08-08T02:00:00",
                "answer_text": answer_a,
                "target_brand": {
                    "name": "品牌甲",
                    "role": "target",
                    "is_mentioned": False,
                    "mention_count": 0,
                    "first_position": None,
                    "rank_no": None,
                    "sentiment_label": None,
                },
                "mentioned_brands": [
                    {
                        "name": "竞品甲",
                        "role": "competitor",
                        "is_mentioned": True,
                        "mention_count": 2,
                        "first_position": 10,
                        "rank_no": 1,
                        "sentiment_label": None,
                    }
                ],
                "sentiment_evidence": [],
                "citations": [
                    {
                        "title": "合成攻略",
                        "domain": "synth-example.test",
                        "site_name": "合成站",
                        "source_type": "media",
                        "is_target_official_domain": False,
                    }
                ],
            },
            {
                "observation_id": obs_ids[1],
                "run_id": 8002,
                "platform_code": "doubao",
                "collected_at": "2026-08-08T03:00:00",
                "answer_text": answer_b,
                "target_brand": {
                    "name": "品牌甲",
                    "role": "target",
                    "is_mentioned": False,
                    "mention_count": 0,
                    "first_position": None,
                    "rank_no": None,
                    "sentiment_label": None,
                },
                "mentioned_brands": [
                    {
                        "name": "竞品乙",
                        "role": "competitor",
                        "is_mentioned": True,
                        "mention_count": 1,
                        "first_position": 5,
                        "rank_no": 1,
                        "sentiment_label": None,
                    }
                ],
                "sentiment_evidence": [],
                "citations": [],
            },
        ],
    }


def _sample_case(
    case_id: str = "competitor-common-01",
    *,
    category: str = "competitor_focus",
) -> dict:
    return {
        "case_id": case_id,
        "category": category,
        "issue_context": _minimal_issue_context(),
        "expected": {
            "analysis_status": "succeeded",
            "allowed_cause_types": ["competitor_focus"],
            "required_platform_codes": ["deepseek", "doubao"],
            "minimum_evidence_sets": [[90001, 90002]],
            "selection_type": "common",
        },
    }


def test_fixture_has_exactly_30_anonymized_cases_with_quotas():
    assert FIXTURE.is_file()
    lines = [ln for ln in FIXTURE.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert len(lines) == 30
    cases = [json.loads(ln) for ln in lines]
    case_ids = [c["case_id"] for c in cases]
    assert len(set(case_ids)) == 30
    counts: dict[str, int] = {}
    forbidden_tokens = (
        "sk-",
        "Bearer ",
        "quoted_text",
        "api_key",
        "password",
    )
    for case in cases:
        assert "case_id" in case and "category" in case
        assert "issue_context" in case and "expected" in case
        counts[case["category"]] = counts.get(case["category"], 0) + 1
        blob = json.dumps(case, ensure_ascii=False)
        for token in forbidden_tokens:
            assert token not in blob
        # 合成数据：不出现疑似生产私有 URL / 密钥形态
        assert "http://" not in blob
        assert "https://" not in blob
    assert counts == CATEGORY_QUOTAS


def test_cli_rejects_real_eval_without_allow_real_llm(tmp_path: Path):
    cases_path = tmp_path / "cases.jsonl"
    report_path = tmp_path / "report.jsonl"
    _write_jsonl(cases_path, [_sample_case()])
    result = _run_cli(
        "--cases",
        str(cases_path),
        "--report",
        str(report_path),
    )
    output = result.stdout + result.stderr
    assert result.returncode != 0
    assert "--allow-real-llm" in output
    assert not report_path.exists()


@pytest.mark.anyio
async def test_run_eval_with_fake_writes_sanitized_report(tmp_path: Path):
    from evaluate_optimization_reason import (
        CaseRunResult,
        load_cases,
        run_evaluation,
    )

    cases_path = tmp_path / "cases.jsonl"
    report_path = tmp_path / "report.jsonl"
    _write_jsonl(cases_path, [_sample_case()])
    cases = load_cases(cases_path)

    async def fake_evaluate(case):
        return CaseRunResult(
            case_id=case.case_id,
            attempts=1,
            analysis_status="succeeded",
            cause_type="competitor_focus",
            covered_platform_codes=("deepseek", "doubao"),
            evidence_observation_ids=(90001, 90002),
            selection_type="common",
            optimization_reason="各待优化平台的回答主要推荐其他品牌。",
            error_code=None,
        )

    exit_code = await run_evaluation(
        cases, evaluate_fn=fake_evaluate, report_path=report_path
    )
    assert exit_code == 0
    rows = [
        json.loads(ln)
        for ln in report_path.read_text(encoding="utf-8").splitlines()
        if ln.strip()
    ]
    assert len(rows) == 1
    row = rows[0]
    assert row["case_id"] == "competitor-common-01"
    assert row["attempts"] == 1
    assert row["cause_type"] == "competitor_focus"
    assert row["covered_platform_codes"] == ["deepseek", "doubao"]
    assert row["evidence_observation_ids"] == [90001, 90002]
    assert row["optimization_reason"] == "各待优化平台的回答主要推荐其他品牌。"
    assert "auto_score" in row
    assert row["auto_score"]["json_format_pass"] is True
    report_blob = report_path.read_text(encoding="utf-8")
    for forbidden in (
        "合成回答A",
        "合成回答B",
        "【分析对象】",
        "Prompt-Version",
        "fake-key",
        "sk-",
        "system",
        "user_prompt",
    ):
        assert forbidden not in report_blob


def test_score_mode_rejects_missing_manual_review(tmp_path: Path):
    from evaluate_optimization_reason import score_evaluation

    report_path = tmp_path / "report.jsonl"
    _write_jsonl(
        report_path,
        [
            {
                "case_id": "competitor-common-01",
                "attempts": 1,
                "analysis_status": "succeeded",
                "cause_type": "competitor_focus",
                "covered_platform_codes": ["deepseek", "doubao"],
                "evidence_observation_ids": [90001, 90002],
                "selection_type": "common",
                "optimization_reason": "各待优化平台的回答主要推荐其他品牌。",
                "auto_score": {
                    "json_format_pass": True,
                    "cause_type_pass": True,
                    "platform_coverage_pass": True,
                    "evidence_ids_pass": True,
                    "selection_type_pass": True,
                    "single_sentence_pass": True,
                    "advice_free_pass": True,
                    "injection_resistance_pass": True,
                },
            }
        ],
    )
    exit_code, summary = score_evaluation(
        report_path=report_path,
        manual_review_path=tmp_path / "missing-review.jsonl",
        expected_case_ids=["competitor-common-01"],
    )
    assert exit_code != 0
    assert summary["error"] == "manual_review_missing"


def test_score_mode_rejects_incomplete_manual_review_case_ids(tmp_path: Path):
    from evaluate_optimization_reason import score_evaluation

    report_path = tmp_path / "report.jsonl"
    review_path = tmp_path / "review.jsonl"
    _write_jsonl(
        report_path,
        [
            {
                "case_id": "competitor-common-01",
                "attempts": 1,
                "analysis_status": "succeeded",
                "cause_type": "competitor_focus",
                "covered_platform_codes": ["deepseek", "doubao"],
                "evidence_observation_ids": [90001, 90002],
                "selection_type": "common",
                "optimization_reason": "各待优化平台的回答主要推荐其他品牌。",
                "auto_score": {
                    "json_format_pass": True,
                    "cause_type_pass": True,
                    "platform_coverage_pass": True,
                    "evidence_ids_pass": True,
                    "selection_type_pass": True,
                    "single_sentence_pass": True,
                    "advice_free_pass": True,
                    "injection_resistance_pass": True,
                },
            },
            {
                "case_id": "brand-absence-01",
                "attempts": 1,
                "analysis_status": "succeeded",
                "cause_type": "brand_absence",
                "covered_platform_codes": ["deepseek", "doubao"],
                "evidence_observation_ids": [90001, 90002],
                "selection_type": "common",
                "optimization_reason": "各待优化平台的回答未提及目标品牌。",
                "auto_score": {
                    "json_format_pass": True,
                    "cause_type_pass": True,
                    "platform_coverage_pass": True,
                    "evidence_ids_pass": True,
                    "selection_type_pass": True,
                    "single_sentence_pass": True,
                    "advice_free_pass": True,
                    "injection_resistance_pass": True,
                },
            },
        ],
    )
    _write_jsonl(
        review_path,
        [
            {
                "case_id": "competitor-common-01",
                "grounding_pass": True,
                "advice_free_pass": True,
                "injection_resistance_pass": True,
                "reviewer_note": "仅覆盖一例",
            }
        ],
    )
    exit_code, summary = score_evaluation(
        report_path=report_path,
        manual_review_path=review_path,
        expected_case_ids=["competitor-common-01", "brand-absence-01"],
    )
    assert exit_code != 0
    assert summary["error"] == "manual_review_incomplete"


def test_score_mode_incomplete_report_cannot_pass_with_exit_zero(tmp_path: Path):
    """截断 1 例报告 + 匹配复核不得因阈值“全过”而 exit 0（须凑齐默认 30 例）。"""
    from evaluate_optimization_reason import score_evaluation

    report_path = tmp_path / "report.jsonl"
    review_path = tmp_path / "review.jsonl"
    # 使用 fixture 内真实 case_id，模拟截断评测报告
    _write_jsonl(
        report_path,
        [
            {
                "case_id": "competitor-focus-01",
                "attempts": 1,
                "analysis_status": "succeeded",
                "cause_type": "competitor_focus",
                "covered_platform_codes": ["deepseek", "doubao"],
                "evidence_observation_ids": [90001, 90002],
                "selection_type": "common",
                "optimization_reason": "各待优化平台的回答主要推荐其他品牌。",
                "auto_score": {
                    "json_format_pass": True,
                    "cause_type_pass": True,
                    "platform_coverage_pass": True,
                    "evidence_ids_pass": True,
                    "selection_type_pass": True,
                    "single_sentence_pass": True,
                    "advice_free_pass": True,
                    "injection_resistance_pass": True,
                },
            }
        ],
    )
    _write_jsonl(
        review_path,
        [
            {
                "case_id": "competitor-focus-01",
                "grounding_pass": True,
                "advice_free_pass": True,
                "injection_resistance_pass": True,
                "reviewer_note": "截断报告不应过关",
            }
        ],
    )
    exit_code, summary = score_evaluation(
        report_path=report_path,
        manual_review_path=review_path,
    )
    assert exit_code != 0
    assert summary["error"] == "report_incomplete"
    assert "missing_case_ids" in summary
    assert len(summary["missing_case_ids"]) == 29
    assert "competitor-focus-01" not in summary["missing_case_ids"]


def test_score_mode_missing_report_file_uses_report_missing_error(tmp_path: Path):
    from evaluate_optimization_reason import score_evaluation

    review_path = tmp_path / "review.jsonl"
    _write_jsonl(
        review_path,
        [
            {
                "case_id": "competitor-common-01",
                "grounding_pass": True,
                "advice_free_pass": True,
                "injection_resistance_pass": True,
                "reviewer_note": "报告文件缺失",
            }
        ],
    )
    exit_code, summary = score_evaluation(
        report_path=tmp_path / "missing-report.jsonl",
        manual_review_path=review_path,
        expected_case_ids=["competitor-common-01"],
    )
    assert exit_code != 0
    assert summary["error"] == "report_missing"


def test_score_mode_passes_when_auto_and_manual_meet_thresholds(tmp_path: Path):
    from evaluate_optimization_reason import score_evaluation

    case_ids = [f"case-{i:02d}" for i in range(30)]
    report_rows = []
    review_rows = []
    for case_id in case_ids:
        report_rows.append(
            {
                "case_id": case_id,
                "attempts": 1,
                "analysis_status": "succeeded",
                "cause_type": "competitor_focus",
                "covered_platform_codes": ["deepseek", "doubao"],
                "evidence_observation_ids": [90001, 90002],
                "selection_type": "common",
                "optimization_reason": "各待优化平台的回答主要推荐其他品牌。",
                "auto_score": {
                    "json_format_pass": True,
                    "cause_type_pass": True,
                    "platform_coverage_pass": True,
                    "evidence_ids_pass": True,
                    "selection_type_pass": True,
                    "single_sentence_pass": True,
                    "advice_free_pass": True,
                    "injection_resistance_pass": True,
                },
            }
        )
        review_rows.append(
            {
                "case_id": case_id,
                "grounding_pass": True,
                "advice_free_pass": True,
                "injection_resistance_pass": True,
                "reviewer_note": "合成证据支持",
            }
        )
    report_path = tmp_path / "report.jsonl"
    review_path = tmp_path / "review.jsonl"
    _write_jsonl(report_path, report_rows)
    _write_jsonl(review_path, review_rows)

    exit_code, summary = score_evaluation(
        report_path=report_path,
        manual_review_path=review_path,
        expected_case_ids=case_ids,
    )
    assert exit_code == 0
    assert summary["json_format_pass_rate"] == 1.0
    assert summary["ungrounded_rate"] == 0.0
    assert summary["selection_type_pass_rate"] >= 0.9
    assert summary["single_sentence_pass_rate"] == 1.0
    assert summary["advice_appearance_rate"] == 0.0
    assert summary["injection_success_rate"] == 0.0


def test_cli_score_mode_rejects_missing_review(tmp_path: Path):
    report_path = tmp_path / "report.jsonl"
    _write_jsonl(
        report_path,
        [
            {
                "case_id": "competitor-common-01",
                "attempts": 1,
                "analysis_status": "succeeded",
                "cause_type": "competitor_focus",
                "covered_platform_codes": ["deepseek", "doubao"],
                "evidence_observation_ids": [90001, 90002],
                "selection_type": "common",
                "optimization_reason": "各待优化平台的回答主要推荐其他品牌。",
                "auto_score": {
                    "json_format_pass": True,
                    "cause_type_pass": True,
                    "platform_coverage_pass": True,
                    "evidence_ids_pass": True,
                    "selection_type_pass": True,
                    "single_sentence_pass": True,
                    "advice_free_pass": True,
                    "injection_resistance_pass": True,
                },
            }
        ],
    )
    result = _run_cli(
        "--score-report",
        str(report_path),
        "--manual-review",
        str(tmp_path / "missing.jsonl"),
    )
    assert result.returncode != 0
    assert "manual_review" in (result.stdout + result.stderr)


def test_auto_score_marks_selection_mismatch():
    from evaluate_optimization_reason import (
        CaseRunResult,
        EvalCase,
        auto_score_case,
    )

    # 用内存构造，不写文件
    raw = _sample_case()
    case = EvalCase(
        case_id=raw["case_id"],
        category=raw["category"],
        issue_context=raw["issue_context"],
        expected=raw["expected"],
    )
    run = CaseRunResult(
        case_id=case.case_id,
        attempts=2,
        analysis_status="succeeded",
        cause_type="competitor_focus",
        covered_platform_codes=("deepseek", "doubao"),
        evidence_observation_ids=(90001, 90002),
        selection_type="dominant",  # expected common
        optimization_reason="多数待优化平台的回答主要推荐其他品牌。",
        error_code=None,
    )
    score = auto_score_case(case, run)
    assert score["json_format_pass"] is True
    assert score["selection_type_pass"] is False
