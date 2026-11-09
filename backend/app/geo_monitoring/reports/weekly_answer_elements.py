"""回答元素的保守文本/引用线索；不做视觉识别或平台机制推断。"""
from __future__ import annotations

import re
from typing import Any

_ELEMENTS = (
    ("baidu_poi_text", "百度地图 POI/地点信息表述", r"百度地图[^。！？\n]{0,32}(?:POI|兴趣点|地点信息|地点卡片)|(?:POI|兴趣点|地点信息|地点卡片)[^。！？\n]{0,32}百度地图"),
    ("poi_card_text", "POI/地点卡片表述", r"POI\s*卡片|地点卡片|地图卡片"),
    ("baidu_map_text", "百度地图相关表述", r"百度地图"),
    ("route", "路线与交通接驳表述", r"路线|接驳|交通换乘"),
    ("distance", "距离与步行约束", r"距离|步行|公里|就近"),
    ("ticket", "票务与预约信息", r"门票|票价|预约购票"),
)
_NEGATIVE = re.compile(
    r"不(?:包含|支持|存在|提供|展示|显示|呈现|含|涉及|具备)"
    r"|未(?:包含|支持|出现|发现|检出|见|提供|展示|显示|呈现|能)"
    r"|没(?:有|出现|显示|提供)|并无|暂未|暂无|尚未|尚无|无法|不能"
    r"|\b(?:no|without|not)\b", re.I,
)


def detect_answer_elements(text: str, has_baidu_reference: bool) -> list[dict[str, str]]:
    # 原文中的私有链接不进入元素证据；URL 字符串本身也不等于有效引用。
    text = re.sub(r"https?://[^\s<>\"']+", " ", text, flags=re.I)
    elements = []
    for key, label, pattern in _ELEMENTS:
        if key == "baidu_map_text" and any(e["key"] == "baidu_poi_text" for e in elements):
            continue
        for match in re.finditer(pattern, text, re.I):
            before = re.split(r"[，,。！？；;\n]", text[max(0, match.start() - 16):match.start()])[-1]
            after = re.split(r"[，,。！？；;\n]", text[match.end():match.end() + 16])[0]
            if _NEGATIVE.search(before) or _NEGATIVE.search(after) or _NEGATIVE.search(match.group()):
                continue
            elements.append({
                "key": key, "label": label, "source_kind": "answer_text",
                "excerpt": text[max(0, match.start() - 32):match.end() + 80],
            })
            break
    if has_baidu_reference:
        elements.append({
            "key": "baidu_map_reference", "label": "百度地图来源引用", "source_kind": "citation",
            "excerpt": "回答的有效引用来源包含百度地图。",
        })
    return elements


def build_answer_element_hints(
    current: list[dict[str, Any]], previous: list[dict[str, Any]],
    comparable: bool, platform_names: dict[str, str],
) -> list[dict[str, Any]]:
    hints = []
    for platform in sorted({sample["platform_code"] for sample in current}):
        now = [sample for sample in current if sample["platform_code"] == platform]
        before = [sample for sample in previous if sample["platform_code"] == platform]
        covered = bool(before) and {s["prompt_id"] for s in now} <= {s["prompt_id"] for s in before}
        can_compare = comparable and covered
        keys = sorted({e["key"] for sample in now for e in sample.get("elements", [])})
        for key in keys:
            matched = [s for s in now if any(e["key"] == key for e in s.get("elements", []))]
            old_count = sum(any(e["key"] == key for e in s.get("elements", [])) for s in before)
            evidence = []
            for sample in matched[:2]:
                element = next(e for e in sample["elements"] if e["key"] == key)
                evidence.append({"evidence_key": sample["evidence_key"], **element})
            hints.append({
                "key": key, "label": evidence[0]["label"],
                "fact_key": f"answer_element:{platform}:{key}",
                "platform_code": platform, "platform_name": platform_names.get(platform, platform),
                "current_count": len(matched), "baseline_count": old_count if can_compare else None,
                "change_type": ("continued" if old_count else "newly_observed") if can_compare else "current_only",
                "evidence": evidence,
            })
    return sorted(hints, key=lambda item: (
        {"newly_observed": 0, "current_only": 1, "continued": 2}[item["change_type"]],
        0 if item["key"].startswith("baidu") else 1, item["platform_code"], item["key"],
    ))
