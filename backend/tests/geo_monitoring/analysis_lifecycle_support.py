"""Test helper for invoking analysis behind the production claimed-Run contract."""

from __future__ import annotations

from app.core.timezone import now_store
from app.geo_monitoring.models import MonitorRun


def run_claimed_analysis(db, run_id: int, **kwargs):
    """Finalize and claim a seeded Run before calling the real analysis service."""
    from app.geo_monitoring.services.analysis import run_analysis

    run = db.get(MonitorRun, run_id)
    run.workflow_finalized_at = now_store()
    run.analysis_status = "running"
    db.commit()
    return run_analysis(db, run_id, **kwargs)
