"""骨架分析 API 的输入输出 Schema。"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel

from app.geo_generate.core.schemas import ErrorSummaryApi


class SkeletonAnalysisRunResponse(BaseModel):
    """骨架分析人工触发 POST 成功响应 data。"""

    id: int
    status: str
    window_start: datetime
    window_end: datetime
    source_count: int
    url_total: int
    combo_total: int
    combo_succeeded: int
    combo_skipped: int
    combo_failed: int
    initialization_elapsed_ms: int
    error_message: ErrorSummaryApi = None
