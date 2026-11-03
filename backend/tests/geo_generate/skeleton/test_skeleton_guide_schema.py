"""guide_json v3 Pydantic schema 与 JSON Schema 导出专项测试（SPEC §6 / §10）。

覆盖：合法 v3 roundtrip、H2/H3 层级、节级 guidance 要点、默认空 subsections
精简序列化、拒绝 v1/v2 旧字段与低版本、空字符串 / 空 sections / H4 children、
extra forbid、JSON Schema 只暴露 v3 字段。
"""

import json

import pytest
from pydantic import ValidationError

from app.geo_generate.services.skeleton.guide_schema import (
    GuideJson,
    SkeletonGuide,
    dump_guide_json,
    dump_skeleton_guide,
    guide_json_schema_for_prompt,
)


def _valid_payload() -> dict:
    return {
        "schema_version": 3,
        "title_pattern": "{主题}+{价值}",
        "sections": [
            {
                "heading_pattern": "为什么选择{主题}",
                "purpose": "概括核心价值",
                "guidance": "开门见山给出结论，引用样本开头的写法",
            },
            {
                "heading_pattern": "{主题}有哪些亮点",
                "purpose": "概括核心亮点",
                "guidance": "逐条列出亮点并用样本证据支撑",
                "subsections": [
                    {
                        "heading_pattern": "技术呈现：{技术}+{效果}",
                        "purpose": "说明技术和实现效果",
                        "guidance": "用数据与样本中的效果描述，避免空泛形容",
                    }
                ],
            },
        ],
    }


def test_valid_v3_roundtrip_and_compact_dump():
    model = GuideJson.model_validate(_valid_payload())
    payload = dump_guide_json(model)
    assert payload["schema_version"] == 3
    assert payload["title_pattern"] == "{主题}+{价值}"
    # 叶子 H2 的默认空 subsections 不进入规范化 payload
    assert "subsections" not in payload["sections"][0]
    assert payload["sections"][1]["subsections"][0]["purpose"] == "说明技术和实现效果"
    # 节级写作要点随 payload 保留
    assert payload["sections"][0]["guidance"] == "开门见山给出结论，引用样本开头的写法"
    assert payload["sections"][1]["subsections"][0]["guidance"].startswith("用数据")


def test_valid_v3_single_level_without_h3():
    """无 H3 的纯 H2 结构 roundtrip，空 subsections 不进入 payload。"""
    payload = {
        "schema_version": 3,
        "title_pattern": "{事件}+{影响}",
        "sections": [
            {"heading_pattern": "事件概述", "purpose": "交代核心事实", "guidance": "交代核心事实与时间线"},
            {"heading_pattern": "延伸影响", "purpose": "概括影响", "guidance": "给出影响范围与佐证"},
        ],
    }
    model = GuideJson.model_validate(payload)
    assert [s.heading_pattern for s in model.sections] == ["事件概述", "延伸影响"]
    dumped = dump_guide_json(model)
    assert all("subsections" not in s for s in dumped["sections"])
    assert dumped["sections"][0]["guidance"] == "交代核心事实与时间线"


@pytest.mark.parametrize("bad_version", [0, 1, 2, "2"])
def test_schema_version_must_be_three(bad_version):
    payload = _valid_payload()
    payload["schema_version"] = bad_version
    with pytest.raises(ValidationError):
        GuideJson.model_validate(payload)


@pytest.mark.parametrize(
    "legacy_field",
    ["order", "role", "fill", "citation_hotspot", "dropped_from_prior"],
)
def test_v1_section_fields_rejected(legacy_field):
    payload = _valid_payload()
    payload["sections"][0][legacy_field] = "legacy"
    with pytest.raises(ValidationError):
        GuideJson.model_validate(payload)


def test_v1_top_level_fields_rejected():
    """v1 顶层字段（overall_fill_guidance / source_observations）必须被拒绝。"""
    for legacy in ("overall_fill_guidance", "source_observations"):
        payload = _valid_payload()
        payload[legacy] = ["legacy"]
        with pytest.raises(ValidationError):
            GuideJson.model_validate(payload)


def test_h4_children_rejected():
    """H3 节点不允许再包含 subsections（extra forbid 拒绝递归 children）。"""
    payload = _valid_payload()
    payload["sections"][1]["subsections"][0]["subsections"] = []
    with pytest.raises(ValidationError):
        GuideJson.model_validate(payload)


@pytest.mark.parametrize("top_field", ["schema_version", "title_pattern", "sections"])
def test_missing_required_top_field_rejected(top_field):
    payload = _valid_payload()
    del payload[top_field]
    with pytest.raises(ValidationError):
        GuideJson.model_validate(payload)


def test_empty_sections_rejected():
    payload = _valid_payload()
    payload["sections"] = []
    with pytest.raises(ValidationError):
        GuideJson.model_validate(payload)


def test_extra_field_forbidden():
    payload = _valid_payload()
    payload["extra_top_field"] = "x"
    with pytest.raises(ValidationError):
        GuideJson.model_validate(payload)

    payload = _valid_payload()
    payload["sections"][0]["extra"] = "x"
    with pytest.raises(ValidationError):
        GuideJson.model_validate(payload)

    payload = _valid_payload()
    payload["sections"][1]["subsections"][0]["extra"] = "x"
    with pytest.raises(ValidationError):
        GuideJson.model_validate(payload)


@pytest.mark.parametrize(
    "mutate",
    [
        lambda p: p.update(title_pattern=""),
        lambda p: p["sections"][0].update(heading_pattern=""),
        lambda p: p["sections"][0].update(purpose=""),
        lambda p: p["sections"][0].update(guidance=""),
        lambda p: p["sections"][1]["subsections"][0].update(heading_pattern=""),
        lambda p: p["sections"][1]["subsections"][0].update(purpose=""),
        lambda p: p["sections"][1]["subsections"][0].update(guidance=""),
    ],
)
def test_non_empty_constraints_rejected(mutate):
    payload = _valid_payload()
    mutate(payload)
    with pytest.raises(ValidationError):
        GuideJson.model_validate(payload)


@pytest.mark.parametrize("whitespace", ["   ", " \n\t ", "\t\t"])
def test_blank_strings_rejected(whitespace):
    payload = _valid_payload()
    payload["title_pattern"] = whitespace
    with pytest.raises(ValidationError):
        GuideJson.model_validate(payload)

    payload = _valid_payload()
    payload["sections"][0]["heading_pattern"] = whitespace
    with pytest.raises(ValidationError):
        GuideJson.model_validate(payload)

    payload = _valid_payload()
    payload["sections"][0]["guidance"] = whitespace
    with pytest.raises(ValidationError):
        GuideJson.model_validate(payload)

    payload = _valid_payload()
    payload["sections"][1]["subsections"][0]["purpose"] = whitespace
    with pytest.raises(ValidationError):
        GuideJson.model_validate(payload)

    payload = _valid_payload()
    payload["sections"][1]["subsections"][0]["guidance"] = whitespace
    with pytest.raises(ValidationError):
        GuideJson.model_validate(payload)


@pytest.mark.parametrize("section_path", ["sections[0]", "sections[1].subsections[0]"])
def test_missing_guidance_rejected(section_path):
    """H2 节与 H3 子节的 guidance 均为必填，缺失即拒绝。"""
    payload = _valid_payload()
    if section_path == "sections[0]":
        del payload["sections"][0]["guidance"]
    else:
        del payload["sections"][1]["subsections"][0]["guidance"]
    with pytest.raises(ValidationError):
        GuideJson.model_validate(payload)


def test_string_whitespace_normalized():
    """字符串首尾空白被归一化：字段直接用于 prompt，应去除首尾空白。"""
    payload = _valid_payload()
    payload["title_pattern"] = "  {主题}+{价值}  "
    payload["sections"][0]["heading_pattern"] = "\n为什么选择{主题}\t"
    model = GuideJson.model_validate(payload)
    assert model.title_pattern == "{主题}+{价值}"
    assert model.sections[0].heading_pattern == "为什么选择{主题}"


def _collect_json_keys(node: object) -> set[str]:
    """递归收集 JSON 树中的全部键名。"""
    keys: set[str] = set()
    if isinstance(node, dict):
        keys.update(node.keys())
        for value in node.values():
            keys.update(_collect_json_keys(value))
    elif isinstance(node, list):
        for item in node:
            keys.update(_collect_json_keys(item))
    return keys


def test_guide_json_schema_for_prompt_exports_v3_only():
    schema = guide_json_schema_for_prompt()
    assert isinstance(schema, dict)
    assert schema.get("type") == "object"
    props = schema["properties"]
    assert set(props) == {"schema_version", "title_pattern", "sections"}
    assert props["schema_version"].get("const") == 3 or 3 in props["schema_version"].get("enum", [])
    schema_text = json.dumps(schema, ensure_ascii=False)
    assert "subsections" in schema_text
    assert "heading_pattern" in schema_text
    assert "purpose" in schema_text
    assert "guidance" in schema_text
    # v1/v2 阶段移除或未引入的字段不得以任何 JSON 键名形式出现在 schema 中
    removed_keys = _collect_json_keys(schema) & {
        "overall_fill_guidance",
        "source_observations",
        "citation_hotspot",
        "dropped_from_prior",
        "order",
        "role",
        "fill",
    }
    assert removed_keys == set()


def test_dump_guide_json_excludes_nested_default_subsections():
    """叶子 H2 与显式空 subsections 均不进入规范化 payload。"""
    payload = _valid_payload()
    payload["sections"][1]["subsections"] = []
    model = GuideJson.model_validate(payload)
    dumped = dump_guide_json(model)
    assert all("subsections" not in s for s in dumped["sections"])
    # 但模型内部为空列表（D7：模型内部按空列表处理）
    assert model.sections[1].subsections == []


# ---------------------------------------------------------------------------
# Stage C JSON 输出契约 v9（SkeletonGuide）
# ---------------------------------------------------------------------------


def _valid_skeleton_guide_payload(**overrides) -> dict:
    payload = {
        "schema_version": 9,
        "title": "阅读场景与核心体验结合，突出读者收益。",
        "sections": "## 行程安排\n要点：按 Day1 至 DayN 组织行程。",
        "buzzwords": ["抄作业"],
        "maxDestinationCount": 0,
        "perspective": "third",
        "emotion": "low",
        "emoji": "none",
        "wordCountLevel": 5,
    }
    payload.update(overrides)
    return payload


def test_skeleton_title_preserves_multiline_long_text_in_json_roundtrip():
    title = '标题先交代“读者任务”，再说明阅读收益。\n' + '条件性写法以样本证据为准。' * 60
    guide = SkeletonGuide.model_validate(
        _valid_skeleton_guide_payload(title=f"  {title}\n")
    )
    persisted = json.loads(json.dumps(dump_skeleton_guide(guide), ensure_ascii=False))
    assert persisted["title"] == title


@pytest.mark.parametrize("bad_title", [None, "", " \n\t", 42, [], {}])
def test_skeleton_title_rejects_empty_or_non_text(bad_title):
    with pytest.raises(ValidationError):
        SkeletonGuide.model_validate(_valid_skeleton_guide_payload(title=bad_title))


def test_skeleton_guide_v9_accepts_single_and_multi_destination_counts():
    single = SkeletonGuide.model_validate(_valid_skeleton_guide_payload())
    assert single.maxDestinationCount == 0

    multi = SkeletonGuide.model_validate(
        _valid_skeleton_guide_payload(maxDestinationCount=3)
    )
    assert multi.maxDestinationCount == 3


@pytest.mark.parametrize("perspective", ["first", "second", "third"])
@pytest.mark.parametrize("emotion", ["low", "medium", "high"])
@pytest.mark.parametrize("emoji", ["none", "medium", "many"])
def test_skeleton_guide_v9_accepts_valid_style_enums(perspective, emotion, emoji):
    guide = SkeletonGuide.model_validate(
        _valid_skeleton_guide_payload(
            perspective=perspective, emotion=emotion, emoji=emoji
        )
    )
    assert guide.perspective == perspective
    assert guide.emotion == emotion
    assert guide.emoji == emoji


def test_skeleton_guide_v9_dump_includes_all_business_fields():
    """结构化字段随 v7 契约持久化，不依赖渲染后的 Markdown。"""
    guide = SkeletonGuide.model_validate(
        _valid_skeleton_guide_payload(
            maxDestinationCount=2,
            perspective="first",
            emotion="medium",
            emoji="many",
        )
    )
    assert dump_skeleton_guide(guide) == {
        "schema_version": 9,
        "title": "阅读场景与核心体验结合，突出读者收益。",
        "sections": "## 行程安排\n要点：按 Day1 至 DayN 组织行程。",
        "buzzwords": ["抄作业"],
        "maxDestinationCount": 2,
        "perspective": "first",
        "emotion": "medium",
        "emoji": "many",
        "wordCountLevel": 5,
    }


@pytest.mark.parametrize(
    "missing_field",
    ["title", "maxDestinationCount", "perspective", "emotion", "emoji", "wordCountLevel"],
)
def test_skeleton_guide_v9_requires_business_fields(missing_field):
    payload = _valid_skeleton_guide_payload()
    del payload[missing_field]
    with pytest.raises(ValidationError):
        SkeletonGuide.model_validate(payload)


@pytest.mark.parametrize("bad_count", [-1, -10])
def test_skeleton_guide_v9_rejects_negative_maxDestinationCount(bad_count):
    with pytest.raises(ValidationError):
        SkeletonGuide.model_validate(
            _valid_skeleton_guide_payload(maxDestinationCount=bad_count)
        )


@pytest.mark.parametrize(
    ("field", "bad_value"),
    [
        ("perspective", "objective"),
        ("perspective", "FIRST"),
        ("emotion", "very_high"),
        ("emotion", ""),
        ("emoji", "high"),
        ("emoji", "few"),
    ],
)
def test_skeleton_guide_v9_rejects_invalid_style_enums(field, bad_value):
    with pytest.raises(ValidationError):
        SkeletonGuide.model_validate(_valid_skeleton_guide_payload(**{field: bad_value}))


@pytest.mark.parametrize("level", [1, 2, 3, 4, 5, 6])
def test_skeleton_guide_v9_accepts_word_count_level_enum(level):
    """字数档位覆盖中台 6 档码表（1 = 100–200 字 … 6 = 1400–1800 字）。"""
    guide = SkeletonGuide.model_validate(
        _valid_skeleton_guide_payload(wordCountLevel=level)
    )
    assert guide.wordCountLevel == level
    assert dump_skeleton_guide(guide)["wordCountLevel"] == level


@pytest.mark.parametrize("bad_level", [0, 7, -1, 8, "5", True, None])
def test_skeleton_guide_v9_rejects_invalid_word_count_level(bad_level):
    with pytest.raises(ValidationError):
        SkeletonGuide.model_validate(
            _valid_skeleton_guide_payload(wordCountLevel=bad_level)
        )


@pytest.mark.parametrize("bad_version", [3, 4, 5, 6, 7, 8, "9"])
def test_skeleton_guide_v9_rejects_other_schema_versions(bad_version):
    with pytest.raises(ValidationError):
        SkeletonGuide.model_validate(
            _valid_skeleton_guide_payload(schema_version=bad_version)
        )


def test_skeleton_guide_v9_json_schema_exports_required_fields():
    """generate_parsed 注入的 JSON Schema 必须要求并约束全部业务字段。"""
    schema = SkeletonGuide.model_json_schema()
    props = schema["properties"]
    assert set(props) == {
        "schema_version",
        "title",
        "sections",
        "buzzwords",
        "maxDestinationCount",
        "perspective",
        "emotion",
        "emoji",
        "wordCountLevel",
    }
    assert props["maxDestinationCount"]["minimum"] == 0
    assert set(props["perspective"]["enum"]) == {"first", "second", "third"}
    assert set(props["emotion"]["enum"]) == {"low", "medium", "high"}
    assert set(props["emoji"]["enum"]) == {"none", "medium", "many"}
    assert set(props["wordCountLevel"]["enum"]) == {1, 2, 3, 4, 5, 6}
    for field in (
        "title",
        "maxDestinationCount",
        "perspective",
        "emotion",
        "emoji",
        "wordCountLevel",
    ):
        assert field in schema["required"]
