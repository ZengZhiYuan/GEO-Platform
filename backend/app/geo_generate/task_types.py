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

_TASK_TYPE_BRAND_TYPE = {
    "material_vectorize": "target",
    "kb_rebuild": "target",
    "kb_manual": "target",
    "competitor_vectorize": "competitor",
}


def resolve_task_type(trigger_type: str) -> str:
    try:
        return _TRIGGER_TO_TASK_TYPE[trigger_type]
    except KeyError as exc:
        raise ValueError(f"unknown trigger_type: {trigger_type}") from exc


def required_brand_type(task_type: str) -> str:
    try:
        return _TASK_TYPE_BRAND_TYPE[task_type]
    except KeyError as exc:
        raise ValueError(f"unknown task_type: {task_type}") from exc
