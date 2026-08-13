from __future__ import annotations

TASK_TYPES = frozenset(
    {
        "material_vectorize",
        "kb_rebuild",
        "kb_manual",
        "competitor_vectorize",
    }
)

_TRIGGER_TO_TASK_TYPE = {
    "material_parsed": "material_vectorize",
    "ai_summarize": "kb_rebuild",
    "material_deleted": "kb_rebuild",
    "manual_edited": "kb_manual",
    "competitor_created": "competitor_vectorize",
    "competitor_updated": "competitor_vectorize",
    "competitor_deleted": "competitor_vectorize",
}

_TASK_TYPE_ALLOWED_BRAND_TYPES = {
    "material_vectorize": frozenset({"target"}),
    "kb_rebuild": frozenset({"target"}),
    "kb_manual": frozenset({"target"}),
    "competitor_vectorize": frozenset({"competitor", "kb_competitor"}),
}


def resolve_task_type(trigger_type: str) -> str:
    try:
        return _TRIGGER_TO_TASK_TYPE[trigger_type]
    except KeyError as exc:
        raise ValueError(f"unknown trigger_type: {trigger_type}") from exc


def allowed_brand_types(task_type: str) -> frozenset[str]:
    try:
        return _TASK_TYPE_ALLOWED_BRAND_TYPES[task_type]
    except KeyError as exc:
        raise ValueError(f"unknown task_type: {task_type}") from exc


def required_brand_type(task_type: str) -> str:
    """兼容旧单值语义：仅当允许集合恰为 1 个类型时返回该值。"""
    allowed = allowed_brand_types(task_type)
    if len(allowed) != 1:
        raise ValueError(
            f"task_type {task_type!r} allows multiple brand types; "
            "use allowed_brand_types()"
        )
    return next(iter(allowed))
