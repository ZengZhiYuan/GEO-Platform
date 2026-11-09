"""周报三部分的只读文案适配：上海时间与中文业务名称。"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from app.core.timezone import from_store
from app.geo_monitoring.analysis.public_metrics import SNAPSHOT_METRIC_CODE
from app.geo_monitoring.reports.report_trend_dataset import report_metric_labels

_SHANGHAI = ZoneInfo("Asia/Shanghai")
_LABELS = report_metric_labels()
_LABELS.update({stored: _LABELS[public] for public, stored in SNAPSHOT_METRIC_CODE.items() if public in _LABELS})
_LABELS.update({
    "delta_mention_pp": "提及率变化（百分点）", "delta_top3_pp": "Top3 提及率变化（百分点）",
    "mention_numerator": "提及回答数", "mention_denominator": "有效回答数",
    "top3_numerator": "Top3 提及回答数", "top3_denominator": "有效回答数",
    "matched_rate": "作品匹配率", "matched_top3_rate": "匹配回答的 Top3 占比",
    "matched_answer_count": "匹配回答数", "published_total": "发布登记量",
    "calculated_through": "数据截至时间", "period_start": "周期开始时间", "period_end": "周期结束时间",
    "cutoff_at": "统计截止时间", "due_at": "截止时间", "data_completeness": "数据完整度",
    "evidence_key": "分析依据", "finding_key": "问题依据", "group_key": "分析分组",
    "denominator": "有效样本数", "numerator": "计入回答数", "comparable": "可比性",
    "coverage": "覆盖范围", "reason_code": "原因说明", "reason_text": "原因说明",
    "publications": "发布登记", "observations": "运营观察", "suggestions": "工作建议",
    "owner_role": "负责团队", "brand_side": "品牌方", "optimization_team": "优化团队",
    "monitoring_team": "监测团队", "newly_observed": "本期新观察", "current_only": "仅本期可见",
    "continued": "延续出现", "partial": "部分覆盖", "unavailable": "暂无可用数据",
})
_TIME_FIELDS = frozenset({
    "period_start", "period_end", "start_at", "end_at", "cutoff_at", "calculated_through",
    "observed_at", "collected_at", "due_at", "published_at", "effective_at", "generated_at",
})
_TIME_RE = re.compile(
    r"(?P<time>\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:[Zz]|[+-]\d{2}:?\d{2}|\s+UTC)?)"
    r"(?P<label>[（(](?:上海时间|北京时间)[）)])?", re.I,
)
_FIELD_RE = re.compile(
    r"(?<![A-Za-z0-9_])(?:" + "|".join(re.escape(key) for key in sorted(_LABELS, key=len, reverse=True))
    + r"|[A-Za-z][A-Za-z0-9]*(?:_[A-Za-z0-9]+)+)(?![A-Za-z0-9_])", re.I,
)


def format_shanghai_time(value: str | datetime, *, stored: bool = True) -> str:
    text = str(value)
    local_label = text.endswith(("（上海时间）", "（北京时间）", "(上海时间)", "(北京时间)"))
    if local_label:
        text = re.sub(r"[（(](?:上海时间|北京时间)[）)]$", "", text)
    try:
        text = re.sub(r"\s+UTC$", "+00:00", text, flags=re.I)
        moment = value if isinstance(value, datetime) else datetime.fromisoformat(re.sub(r"[Zz]$", "+00:00", text))
    except (TypeError, ValueError):
        return str(value)
    if moment.tzinfo is None:
        moment = from_store(moment) if stored and not local_label else moment.replace(tzinfo=_SHANGHAI)
    return moment.astimezone(_SHANGHAI).strftime("%Y-%m-%d %H:%M:%S") + "（上海时间）"


def localize_weekly_fact_times(value: Any, field: str = "") -> Any:
    if isinstance(value, dict):
        return {
            key: ("Asia/Shanghai" if key == "timezone" else localize_weekly_fact_times(item, key))
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [localize_weekly_fact_times(item, field) for item in value]
    if field in _TIME_FIELDS and isinstance(value, (str, datetime)):
        return format_shanghai_time(value)
    return value


def executive_weekly_text(text: str) -> str:
    """仅用于业务可见文字；内部 JSON 字段、审计和冻结数据不修改。"""
    text = _TIME_RE.sub(lambda match: format_shanghai_time(match.group(), stored=False), text)
    text = re.sub(r"(?<![A-Za-z0-9_])(?:metric|answer_element):[A-Za-z0-9_:\-]+", "监测依据", text)
    text = _FIELD_RE.sub(lambda match: _LABELS.get(match.group().lower(), "相关信息"), text)
    return text.replace("`", "")
