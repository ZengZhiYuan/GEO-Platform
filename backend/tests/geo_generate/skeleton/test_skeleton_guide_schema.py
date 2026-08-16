"""guide_json Pydantic schema 与 JSON Schema 导出专项测试（SPEC §9 / §10）。

覆盖：字段必填、role 闭合、order 连续、extra forbid、非空约束、
schema_version 锁定为 1、JSON Schema 可导出、dropped_from_prior 默认值、
合法完整 JSON roundtrip。
"""

import pytest
from pydantic import ValidationError

from app.geo_generate.article_types import SECTION_ROLES
from app.geo_generate.services.skeleton_guide_schema import (
    GuideJson,
    guide_json_schema_for_prompt,
)


def _valid_payload() -> dict:
    return {
        "schema_version": 1,
        "title_pattern": {
            "template": "{关键词}{主题}攻略",
            "examples": ["北京三日游攻略", "新手入坑攻略"],
            "notes": "标题需包含核心关键词并点明攻略属性",
        },
        "sections": [
            {
                "order": 1,
                "role": "hook",
                "heading_pattern": "为什么选择{主题}",
                "purpose": "开头制造吸引力",
                "fill": {
                    "information_types": ["适用人群", "核心卖点"],
                    "sentence_patterns": ["{人群}最关心的{话题}"],
                    "evidence_usage": ["引用样本中的使用体验"],
                },
                "citation_hotspot": {
                    "is_hotspot": True,
                    "evidence": "多家样本都提到{要点}",
                },
                "dropped_from_prior": True,
            },
            {
                "order": 2,
                "role": "steps",
                "heading_pattern": "具体步骤",
                "purpose": "给出可执行的步骤",
                "fill": {
                    "information_types": ["步骤说明"],
                    "sentence_patterns": ["第{n}步：{动作}"],
                    "evidence_usage": ["引用样本步骤细节"],
                },
                "citation_hotspot": {
                    "is_hotspot": False,
                    "evidence": "无需特别引用",
                },
            },
        ],
        "overall_fill_guidance": ["全文用具体数据支撑"],
        "source_observations": ["样本标题普遍含年份", "样本多含避坑提示"],
    }


def test_valid_guide_json_roundtrip():
    model = GuideJson.model_validate(_valid_payload())
    data = model.model_dump()
    assert data["schema_version"] == 1
    assert data["title_pattern"]["template"] == "{关键词}{主题}攻略"
    assert [s["order"] for s in data["sections"]] == [1, 2]
    assert [s["role"] for s in data["sections"]] == ["hook", "steps"]
    assert data["overall_fill_guidance"] == ["全文用具体数据支撑"]
    assert len(data["source_observations"]) == 2


@pytest.mark.parametrize("top_field", ["title_pattern", "sections", "overall_fill_guidance", "source_observations"])
def test_missing_required_top_field_rejected(top_field):
    payload = _valid_payload()
    del payload[top_field]
    with pytest.raises(ValidationError):
        GuideJson.model_validate(payload)


def test_unknown_role_rejected():
    payload = _valid_payload()
    payload["sections"][0]["role"] = "自造role"
    with pytest.raises(ValidationError):
        GuideJson.model_validate(payload)


@pytest.mark.parametrize("role", SECTION_ROLES)
def test_all_section_roles_accepted(role):
    payload = _valid_payload()
    payload["sections"][0]["role"] = role
    model = GuideJson.model_validate(payload)
    assert model.sections[0].role == role


@pytest.mark.parametrize(
    "orders",
    [
        [1, 2, 3],
        [3, 1, 2],  # 乱序但集合为 1..n：SPEC 未要求列表按 order 排序
    ],
)
def test_order_consecutive_set_accepted(orders):
    payload = _valid_payload()
    base = payload["sections"] * len(orders)
    payload["sections"] = [
        {**base[i], "order": order} for i, order in enumerate(orders)
    ]
    model = GuideJson.model_validate(payload)
    assert [s.order for s in model.sections] == orders


@pytest.mark.parametrize(
    "orders",
    [
        [1, 2, 2],  # 重复
        [1, 3],     # 跳号
        [2, 3],     # 未从 1 开始
        [],         # 空 sections
    ],
)
def test_order_not_consecutive_rejected(orders):
    payload = _valid_payload()
    if orders:
        base = payload["sections"] * len(orders)
        payload["sections"] = [
            {**base[i], "order": order} for i, order in enumerate(orders)
        ]
    else:
        payload["sections"] = []
    with pytest.raises(ValidationError):
        GuideJson.model_validate(payload)


def test_extra_field_forbidden():
    payload = _valid_payload()
    payload["extra_top_field"] = "x"
    with pytest.raises(ValidationError):
        GuideJson.model_validate(payload)

    payload = _valid_payload()
    payload["title_pattern"]["extra"] = "x"
    with pytest.raises(ValidationError):
        GuideJson.model_validate(payload)

    payload = _valid_payload()
    payload["sections"][0]["extra"] = "x"
    with pytest.raises(ValidationError):
        GuideJson.model_validate(payload)


@pytest.mark.parametrize(
    "mutate",
    [
        lambda p: p["title_pattern"].update(template=""),
        lambda p: p["title_pattern"].update(notes=""),
        lambda p: p["title_pattern"].update(examples=[]),
        lambda p: p["title_pattern"].update(examples=["x"] * 9),
        lambda p: p["title_pattern"].update(examples=["", "x"]),
        lambda p: p["sections"][0].update(heading_pattern=""),
        lambda p: p["sections"][0].update(purpose=""),
        lambda p: p["sections"][0]["fill"].update(information_types=[]),
        lambda p: p["sections"][0]["fill"].update(sentence_patterns=[]),
        lambda p: p["sections"][0]["fill"].update(evidence_usage=[]),
        lambda p: p["sections"][0]["citation_hotspot"].update(evidence=""),
        lambda p: p.update(overall_fill_guidance=[]),
        lambda p: p.update(source_observations=[]),
    ],
)
def test_non_empty_constraints_rejected(mutate):
    payload = _valid_payload()
    mutate(payload)
    with pytest.raises(ValidationError):
        GuideJson.model_validate(payload)


def test_citation_hotspot_fields_required():
    payload = _valid_payload()
    del payload["sections"][0]["citation_hotspot"]
    with pytest.raises(ValidationError):
        GuideJson.model_validate(payload)

    payload = _valid_payload()
    del payload["sections"][0]["citation_hotspot"]["is_hotspot"]
    with pytest.raises(ValidationError):
        GuideJson.model_validate(payload)

    payload = _valid_payload()
    del payload["sections"][0]["citation_hotspot"]["evidence"]
    with pytest.raises(ValidationError):
        GuideJson.model_validate(payload)


@pytest.mark.parametrize("bad_version", [0, 2, "1"])
def test_schema_version_must_be_one(bad_version):
    payload = _valid_payload()
    payload["schema_version"] = bad_version
    with pytest.raises(ValidationError):
        GuideJson.model_validate(payload)


def test_dropped_from_prior_defaults_false():
    payload = _valid_payload()
    # 第二个 section 未携带 dropped_from_prior 键，应默认 false
    assert "dropped_from_prior" not in payload["sections"][1]
    model = GuideJson.model_validate(payload)
    assert model.sections[1].dropped_from_prior is False
    assert model.model_dump()["sections"][1]["dropped_from_prior"] is False


def _collect_role_enums(schema: dict) -> list[list[str]]:
    """递归收集 schema 中 role 字段的 enum 列表。"""
    found: list[list[str]] = []
    if isinstance(schema, dict):
        for key, value in schema.items():
            if key == "role" and isinstance(value, dict) and "enum" in value:
                found.append(value["enum"])
            found.extend(_collect_role_enums(value))
    elif isinstance(schema, list):
        for item in schema:
            found.extend(_collect_role_enums(item))
    return found


def test_guide_json_schema_for_prompt_exportable():
    schema = guide_json_schema_for_prompt()
    assert isinstance(schema, dict)
    assert schema.get("type") == "object"
    props = schema.get("properties", {})
    assert set(props) == {
        "schema_version",
        "title_pattern",
        "sections",
        "overall_fill_guidance",
        "source_observations",
    }
    schema_version = props["schema_version"]
    assert schema_version.get("const") == 1 or 1 in schema_version.get("enum", [])
    # role 枚举闭合：递归查找 role 字段的 enum 必须覆盖 SECTION_ROLES
    role_enums = _collect_role_enums(schema)
    assert role_enums
    assert all(
        set(enums) == set(SECTION_ROLES)
        for enums in role_enums
    )


@pytest.mark.parametrize("whitespace", ["   ", " \n\t ", "\t\t"])
def test_blank_strings_rejected(whitespace):
    # 全空白串语义为空，必须被拒绝（template / heading_pattern / evidence / 列表元素）
    payload = _valid_payload()
    payload["title_pattern"]["template"] = whitespace
    with pytest.raises(ValidationError):
        GuideJson.model_validate(payload)

    payload = _valid_payload()
    payload["sections"][0]["heading_pattern"] = whitespace
    with pytest.raises(ValidationError):
        GuideJson.model_validate(payload)

    payload = _valid_payload()
    payload["sections"][0]["citation_hotspot"]["evidence"] = whitespace
    with pytest.raises(ValidationError):
        GuideJson.model_validate(payload)

    payload = _valid_payload()
    payload["overall_fill_guidance"] = [whitespace]
    with pytest.raises(ValidationError):
        GuideJson.model_validate(payload)


def test_string_whitespace_normalized():
    # 前后空白被归一化：guide_json 字段直接用于 prompt，应去除首尾空白
    payload = _valid_payload()
    payload["title_pattern"]["template"] = "  {关键词}{主题}攻略  "
    payload["sections"][0]["citation_hotspot"]["evidence"] = "\n观察句\t"
    payload["overall_fill_guidance"] = [" 全文用具体数据支撑 "]
    model = GuideJson.model_validate(payload)
    assert model.title_pattern.template == "{关键词}{主题}攻略"
    assert model.sections[0].citation_hotspot.evidence == "观察句"
    assert model.overall_fill_guidance == ["全文用具体数据支撑"]
