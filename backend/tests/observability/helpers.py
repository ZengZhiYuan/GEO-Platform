"""Observability tests: reload the process settings proxy after env changes."""

from __future__ import annotations


def reload_settings():
    from app.core.config import get_settings, settings

    get_settings.cache_clear()
    settings.reload(get_settings())
    return settings
