def test_no_operational_action_model_or_api():
    import app.geo_monitoring.models as models
    from app.geo_monitoring.api import __init__ as api_init
    assert not hasattr(models, "GeoReportOperationalAction")
    import pathlib
    root = pathlib.Path("backend/app/geo_monitoring")
    for path in root.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert "report_operations" not in text, f"{path} 仍有 report_operations 引用"
        assert "geo_report_operational_action" not in text, f"{path} 仍引用行动项表"
