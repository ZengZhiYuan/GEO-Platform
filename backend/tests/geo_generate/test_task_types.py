import pytest

from app.geo_generate.tasks.task_types import (
    TASK_TYPES,
    allowed_brand_types,
    required_brand_type,
    resolve_task_type,
)


def test_task_types_are_work_kinds_not_brand_sides():
    assert TASK_TYPES == frozenset(
        {
            "material_vectorize",
            "kb_rebuild",
            "kb_manual",
            "competitor_vectorize",
        }
    )
    assert "target_kb" not in TASK_TYPES
    assert "competitor_kb" not in TASK_TYPES


@pytest.mark.parametrize(
    ("trigger", "expected"),
    [
        ("material_parsed", "material_vectorize"),
        ("ai_summarize", "kb_rebuild"),
        ("material_deleted", "kb_rebuild"),
        ("manual_edited", "kb_manual"),
        ("competitor_created", "competitor_vectorize"),
        ("competitor_updated", "competitor_vectorize"),
        ("competitor_deleted", "competitor_vectorize"),
    ],
)
def test_resolve_task_type(trigger, expected):
    assert resolve_task_type(trigger) == expected


def test_resolve_task_type_rejects_unknown():
    with pytest.raises(ValueError):
        resolve_task_type("material_created")


def test_allowed_brand_types():
    assert allowed_brand_types("material_vectorize") == frozenset({"target"})
    assert allowed_brand_types("kb_rebuild") == frozenset({"target"})
    assert allowed_brand_types("kb_manual") == frozenset({"target"})
    assert allowed_brand_types("competitor_vectorize") == frozenset(
        {"competitor", "kb_competitor"}
    )


def test_required_brand_type_for_single_type_tasks():
    assert required_brand_type("material_vectorize") == "target"
    assert required_brand_type("kb_rebuild") == "target"
    assert required_brand_type("kb_manual") == "target"
    with pytest.raises(ValueError):
        required_brand_type("competitor_vectorize")
