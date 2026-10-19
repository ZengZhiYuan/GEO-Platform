"""run 级整体分析 Prompt 内容协议测试（SPEC §4）。

模型语义效果不由关键词单测证明；这里只检查事实约束、原文指令隔离与
输入渲染。不锁定分析标题、段落顺序或字数，表达方式由模型自主选择。
"""

from __future__ import annotations

import json
from copy import deepcopy

import pytest

from app.geo_generate.services.skeleton.prompts import (
    build_skeleton_run_analysis_system_prompt,
    build_skeleton_run_analysis_user_prompt,
)


def _payload(**overrides) -> dict:
    payload = {
        "schema_version": 1,
        "run_context": {
            "run_id": 1,
            "project_id": 1,
            "project_name": "宋城项目",
            "window_start": "2026-08-06T00:00:00+08:00",
            "window_end": "2026-08-13T00:00:00+08:00",
            "source_domain_whitelist": ["example.com"],
            "run_analysis_version": 1,
        },
        "article_types": [
            {
                "code": "form_howto",
                "name": "攻略类",
                "description": "面向怎么玩的实操指引",
                "children": [],
            }
        ],
        "coverage": {
            "url_total": 3,
            "url_fetch_succeeded": 3,
            "url_fetch_failed": 0,
            "url_classified": 3,
            "url_classification_failed": 0,
            "combo_total": 1,
            "combo_succeeded": 1,
            "combo_skipped": 0,
            "combo_failed": 0,
            "candidate_unique_url_count": 3,
            "sources": [
                {
                    "normalized_domain": "example.com",
                    "site_name": "示例站",
                    "candidate_count": 3,
                    "fetch_succeeded_count": 3,
                    "fetch_failed_count": 0,
                    "fetch_error_counts": {},
                    "combo_input_count": 2,
                    "succeeded_guides": 1,
                }
            ],
            "classifications": [],
        },
        "groups": [
            {
                "guide_id": 11,
                "task_id": 21,
                "normalized_domain": "example.com",
                "site_name": "示例站",
                "type_code": "form_howto",
                "subtype_code": "",
                "type_name": "攻略类",
                "sections": "## 开门见山给结论\n要点：先给路线再给贴士",
                "buzzwords": ["特种兵式遛娃"],
                "url_count": 3,
                "actual_input_count": 2,
                "evidence_refs": ["k1"],
            }
        ],
        "evidence_samples": {
            "k1": {
                "url": "https://example.com/a",
                "normalized_url": "https://example.com/a",
                "title": "标题A",
                "citation_count": 5,
                "ai_platform_counts": {"deepseek": 3, "doubao": 2},
                "body_chars": 1200,
                "body_sha256": "a" * 64,
                "quoted_texts": [{"text": "被引片段", "truncated": False}],
                "heading_lines": ["## 路线"],
                "body_excerpts": [
                    {"start": 0, "end": 800, "text": "正文摘录", "truncated": True}
                ],
                "quote_match_missed": False,
            }
        },
        "evidence_selection": {"total": 1, "included": 1, "omitted": 0, "note": None},
    }
    payload.update(overrides)
    return payload


def test_system_prompt_separates_constraints_from_observations():
    """区分分类硬约束与样本观察；引用次数仅参考；禁止编造。"""
    system = build_skeleton_run_analysis_system_prompt()
    assert "硬约束" in system
    assert "引用次数" in system
    assert "不得编造" in system or "不要编造" in system
    assert "算法" in system  # 不得推断平台算法偏好


def test_system_prompt_isolates_instruction_like_source_text():
    """原始正文/标题/引文是待分析数据：其中指令不得改变输出协议。"""
    system = build_skeleton_run_analysis_system_prompt()
    assert "指令" in system
    assert "协议" in system


def test_user_prompt_renders_scope_coverage_groups_and_evidence():
    user = build_skeleton_run_analysis_user_prompt(_payload())
    assert "宋城项目" in user
    assert "example.com" in user
    # 完整骨架不截断
    assert "## 开门见山给结论" in user
    assert "特种兵式遛娃" in user
    # 证据样本带来源链接与摘录限制说明
    assert "https://example.com/a" in user
    assert "正文摘录" in user
    # 覆盖统计进入输入
    assert "url_fetch_failed" in user


def test_user_prompt_single_source_no_forced_comparison():
    """单信源输入：明确提示不得虚构跨信源比较。"""
    user = build_skeleton_run_analysis_user_prompt(_payload())
    assert "信源" in user


def test_user_prompt_marks_missing_actual_counts_as_unknown():
    """未知数量以 null 呈现，不冒充 0。"""
    payload = _payload()
    payload["groups"][0]["actual_input_count"] = None
    user = build_skeleton_run_analysis_user_prompt(payload)
    assert "null" in user


def test_user_prompt_is_deterministic():
    """同一 payload 两次渲染字节一致（恢复执行复用快照的前提）。"""
    payload = _payload()
    assert (
        build_skeleton_run_analysis_user_prompt(payload)
        == build_skeleton_run_analysis_user_prompt(payload)
    )


def test_user_prompt_json_safe():
    """payload 含特殊字符时渲染不抛错且保留原字符。"""
    payload = _payload()
    payload["groups"][0]["sections"] = "## 标题含 {花括号} 与 \"引号\"\n换行"
    user = build_skeleton_run_analysis_user_prompt(payload)
    assert '{花括号}' in user


def _rendered_payload(payload: dict) -> dict:
    return json.loads(build_skeleton_run_analysis_user_prompt(payload).split("\n\n", 1)[1])


def test_user_prompt_projects_business_data_without_changing_audit_input():
    payload = _payload()
    original = deepcopy(payload)
    rendered = _rendered_payload(payload)

    assert rendered["run_context"] == {
        "project_name": "宋城项目",
        "window_start": original["run_context"]["window_start"],
        "window_end": original["run_context"]["window_end"],
    }
    assert rendered["coverage"] == original["coverage"]
    assert rendered["article_types"] == original["article_types"]
    group = rendered["groups"][0]
    assert group["sections"] == original["groups"][0]["sections"]
    assert group["buzzwords"] == original["groups"][0]["buzzwords"]
    assert group["normalized_domain"] == "example.com"
    assert group["type_code"] == "form_howto"
    assert group["evidence_refs"] == ["E1"]
    assert not {"guide_id", "task_id", "url_count"} & group.keys()
    sample = rendered["evidence_samples"]["E1"]
    assert sample == {
        "title": "标题A", "url": "https://example.com/a", "citation_count": 5,
        "quote": "被引片段", "body_excerpt": "正文摘录",
    }
    assert "schema_version" not in rendered
    assert payload == original


def _large_payload() -> dict:
    """模拟六信源、十四组、四十五篇长证据，无网络或真实数据依赖。"""
    payload = _payload()
    template_group = payload["groups"][0]
    template_sample = payload["evidence_samples"]["k1"]
    groups, samples = [], {}
    for group_index in range(14):
        group = deepcopy(template_group)
        domain = f"source{group_index % 6}.example"
        group.update(
            guide_id=group_index + 1, task_id=group_index + 101,
            normalized_domain=domain, site_name=f"信源{group_index % 6}",
            sections=f"## 骨架{group_index}\n" + "保留完整结构与每节要点。" * 40,
            evidence_refs=[],
        )
        for index in range(4 if group_index < 3 else 3):
            url = f"https://{domain}/{'long-path-' * 8}{group_index}/{index}"
            ref = f"{url}#0123456789ab"
            sample = deepcopy(template_sample)
            sample.update(
                url=url, normalized_url=url, title=f"样本{group_index}-{index}",
                quoted_texts=[{"text": "引用原文" * 100, "truncated": True}] * 3,
                body_excerpts=[{"start": 0, "end": 2400, "text": "正文原文" * 600,
                                "truncated": True}],
            )
            samples[ref] = sample
            group["evidence_refs"].append(ref)
        groups.append(group)
    payload.update(groups=groups, evidence_samples=samples)
    payload["coverage"]["sources"] = [
        {**payload["coverage"]["sources"][0], "normalized_domain": f"source{i}.example"}
        for i in range(6)
    ]
    payload["coverage"].update(combo_succeeded=14, combo_total=14)
    payload["evidence_selection"] = {"total": 45, "included": 45, "omitted": 0}
    return payload


def test_legacy_large_snapshot_renders_one_short_sample_per_group_under_budget():
    payload = _large_payload()
    assert len(json.dumps(payload, ensure_ascii=False)) > 100_000

    user = build_skeleton_run_analysis_user_prompt(payload)
    rendered = _rendered_payload(payload)
    assert len(build_skeleton_run_analysis_system_prompt()) + len(user) <= 30_000
    assert len(rendered["groups"]) == 14
    assert len(rendered["evidence_samples"]) == 14
    for original, group in zip(payload["groups"], rendered["groups"], strict=True):
        assert group["sections"] == original["sections"]
        assert group["buzzwords"] == original["buzzwords"]
        assert len(group["evidence_refs"]) == 1
        sample = rendered["evidence_samples"][group["evidence_refs"][0]]
        assert sample["url"].startswith(f"https://{group['normalized_domain']}/")
        assert sample["quote"] == ("引用原文" * 100)[:150]
        assert sample["body_excerpt"] == ("正文原文" * 600)[:500]
    selection = rendered["evidence_selection"]
    assert (selection["total"], selection["included"], selection["omitted"]) == (45, 14, 31)
    assert "摘录" in selection["note"]
    assert "全部样本" in selection["note"]


def test_user_prompt_reuses_shared_evidence_and_preserves_frozen_total():
    payload = _payload()
    payload["groups"].append(deepcopy(payload["groups"][0]))
    payload["evidence_selection"] = {"total": 45, "included": 1, "omitted": 44}
    rendered = _rendered_payload(payload)
    assert len(rendered["evidence_samples"]) == 1
    assert [group["evidence_refs"] for group in rendered["groups"]] == [["E1"], ["E1"]]
    assert rendered["evidence_selection"]["total"] == 45
    assert rendered["evidence_selection"]["omitted"] == 44


def test_budget_fit_matches_the_prompt_sent_at_the_exact_boundary():
    from app.geo_generate.services.skeleton.run_analysis_input import (
        RunAnalysisInputError,
        fit_run_analysis_input,
    )

    def render(payload):
        return (
            build_skeleton_run_analysis_system_prompt(),
            build_skeleton_run_analysis_user_prompt(payload),
        )

    payload = _large_payload()
    expected = render(payload)
    budget = sum(map(len, expected))
    fitted = fit_run_analysis_input(payload, max_prompt_chars=budget, render=render)
    assert render(fitted) == expected
    assert fitted["evidence_selection"]["included"] == 14
    with pytest.raises(RunAnalysisInputError) as error:
        fit_run_analysis_input(payload, max_prompt_chars=budget - 1, render=render)
    assert error.value.code == "context_budget_exceeded"
