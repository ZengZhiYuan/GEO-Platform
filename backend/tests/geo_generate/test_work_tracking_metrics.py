from __future__ import annotations

import pytest


def test_work_tracking_metrics_records_low_cardinality_snapshots() -> None:
    from app.geo_generate.services.work_tracking_metrics import (
        observe_query,
        record_export_events,
        record_import_rows,
        record_link_check,
        reset_work_tracking_metrics,
        snapshot_work_tracking_metrics,
    )

    reset_work_tracking_metrics()
    with observe_query("summary"):
        pass
    with pytest.raises(RuntimeError):
        with observe_query("works"):
            raise RuntimeError("boom")
    record_link_check("normal")
    record_link_check("request_failed")
    record_import_rows("success", 3)
    record_import_rows("failed", 0)
    record_export_events(7)

    snapshot = snapshot_work_tracking_metrics()
    assert snapshot["queries"]["summary"]["calls"] == 1
    assert snapshot["queries"]["summary"]["errors"] == 0
    assert snapshot["queries"]["summary"]["duration_ms_total"] >= 0
    assert snapshot["queries"]["works"]["calls"] == 1
    assert snapshot["queries"]["works"]["errors"] == 1
    assert snapshot["link_checks"] == {"normal": 1, "request_failed": 1}
    assert snapshot["import_rows"] == {"success": 3, "failed": 0}
    assert snapshot["import_attempts"] == {"success": 1, "failed": 1}
    assert snapshot["export_events_total"] == 7
