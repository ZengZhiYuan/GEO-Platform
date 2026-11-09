"""回答元素提示：区分文本线索、来源引用和可比监测范围内的新观察。"""
import pytest


def _sample(platform, prompt, elements, key="observation:1"):
    return {"platform_code": platform, "prompt_id": prompt, "evidence_key": key, "elements": elements}


def test_detector_finds_late_poi_and_does_not_infer_card_from_map_reference():
    from app.geo_monitoring.reports.weekly_answer_elements import detect_answer_elements

    elements = detect_answer_elements("常规回答。" * 100 + "补充百度地图 POI 地点信息。", False)
    assert "baidu_poi_text" in {item["key"] for item in elements}
    assert any("百度地图" in item["excerpt"] for item in elements)
    citation_only = detect_answer_elements("普通推荐回答。", True)
    assert [item["key"] for item in citation_only] == ["baidu_map_reference"]


def test_element_excerpts_do_not_include_urls_or_treat_query_text_as_poi():
    from app.geo_monitoring.reports.weekly_answer_elements import detect_answer_elements

    assert not detect_answer_elements("参考 https://internal.example/a?q=百度地图POI&token=private", False)
    elements = detect_answer_elements("百度地图 POI 地点信息。 https://internal.example/private", False)
    assert elements
    assert all("internal.example" not in item["excerpt"] for item in elements)


@pytest.mark.parametrize("text", [
    "本次回答未出现百度地图 POI。", "没有提供地点卡片。", "百度地图 POI 暂未展示。",
    "暂无百度地图 POI 地点信息。", "回答不包含百度地图 POI 地点信息。",
    "回答未包含百度地图 POI 地点信息。", "百度地图 POI 不支持展示。",
])
def test_detector_does_not_turn_negative_statements_into_observed_elements(text):
    from app.geo_monitoring.reports.weekly_answer_elements import detect_answer_elements

    assert not detect_answer_elements(text, False)


@pytest.mark.parametrize("comparable,previous_prompts,previous_has,expected", [
    (True, [11], False, "newly_observed"),
    (True, [11], True, "continued"),
    (False, [11], False, "current_only"),
    (True, [], False, "current_only"),
    (True, [12], False, "current_only"),
])
def test_hints_require_comparable_matching_questions(comparable, previous_prompts, previous_has, expected):
    from app.geo_monitoring.reports.weekly_answer_elements import (
        build_answer_element_hints, detect_answer_elements,
    )

    elements = detect_answer_elements("百度地图 POI 地点信息。", False)
    current = [_sample("qwen", 11, elements)]
    previous = [_sample("qwen", prompt, elements if previous_has else [], "observation:2") for prompt in previous_prompts]
    hints = build_answer_element_hints(current, previous, comparable, {"qwen": "通义千问"})
    hint = next(item for item in hints if item["key"] == "baidu_poi_text")
    assert hint["change_type"] == expected
    assert hint["current_count"] == 1
    assert len(hint["evidence"]) <= 2


def test_hint_does_not_use_other_platform_as_baseline():
    from app.geo_monitoring.reports.weekly_answer_elements import build_answer_element_hints, detect_answer_elements

    elements = detect_answer_elements("百度地图 POI 地点信息。", False)
    hints = build_answer_element_hints(
        [_sample("qwen", 11, elements)], [_sample("deepseek", 11, [])], True, {},
    )
    assert all(item["change_type"] == "current_only" for item in hints)
