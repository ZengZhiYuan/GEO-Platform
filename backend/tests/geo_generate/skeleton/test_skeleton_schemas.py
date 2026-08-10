"""SkeletonAgentOutput 业务不变量。"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.geo_generate.schemas.skeleton import SkeletonAgentOutput, WordCountRange


def valid_output_payload() -> dict:
    return {
        "skeleton": {
            "recommended_title_pattern": "地名 + 年份 + 攻略",
            "recommended_word_count": {"min": 800, "max": 2000},
            "structure_rationale": "被引段落多在开头结论区",
            "sections": [
                {
                    "order": 1,
                    "heading_pattern": "核心结论",
                    "purpose": "先给答案",
                    "writing_guidance": "前 200 字给出可引用结论",
                    "content_elements": ["核心结论", "关键数据"],
                    "geo_notes": "提高被引概率",
                },
                {
                    "order": 2,
                    "heading_pattern": "步骤清单",
                    "purpose": "可执行步骤",
                    "writing_guidance": "用编号列表",
                    "content_elements": ["步骤", "注意事项"],
                    "geo_notes": "覆盖怎么做类问题",
                },
            ],
            "writing_guidelines": {
                "tone": "客观实用",
                "formatting": "小标题 + 列表",
                "keyword_strategy": "标题与首段覆盖核心词",
                "entity_usage": "价格、时间、地名要具体",
                "citation_bait": "可独立引用的结论句",
                "avoid": ["空洞形容词堆砌"],
            },
        },
        "evidence_summary": "2 篇成功抓取，开头结论被引较多",
    }


def test_word_count_min_cannot_exceed_max() -> None:
    with pytest.raises(ValidationError):
        WordCountRange(min=2000, max=800)


def test_section_orders_must_be_contiguous() -> None:
    payload = valid_output_payload()
    payload["skeleton"]["sections"][0]["order"] = 2
    with pytest.raises(ValidationError):
        SkeletonAgentOutput.model_validate(payload)


def test_output_forbids_extra_fields_and_blank_text() -> None:
    payload = valid_output_payload()
    payload["skeleton"]["structure_rationale"] = " "
    payload["unexpected"] = True
    with pytest.raises(ValidationError):
        SkeletonAgentOutput.model_validate(payload)


def test_valid_output_accepts_contiguous_sections() -> None:
    output = SkeletonAgentOutput.model_validate(valid_output_payload())
    assert output.skeleton.recommended_word_count.min == 800
    assert [section.order for section in output.skeleton.sections] == [1, 2]
