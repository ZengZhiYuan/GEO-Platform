"""骨架分类任务内部数据类型。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True, slots=True)
class TaskContext:
    task_id: int
    run_id: int
    project_id: int | None
    tenant_id: int | None
    normalized_domain: str
    site_name: str | None
    article_type_code: str | None
    article_type_name: str | None
    snapshot: dict
    params: dict
    unauthorized: bool
    run_missing: bool
    # 正文来源窗口（db_citation 路线查询监测引用用）；默认 None 兼容旧构造点
    window_start: datetime | None = None
    window_end: datetime | None = None


@dataclass(frozen=True, slots=True)
class UrlResult:
    """单 URL 的抓取与分类结果（明细行数据源与 run 计数器口径）。"""

    fetch_status: str
    fetch_method: str | None
    fetch_error: str | None
    content_id: int | None
    article_type_code: str | None
    article_subtype_code: str | None
    model_name: str | None


__all__ = ["TaskContext", "UrlResult"]
