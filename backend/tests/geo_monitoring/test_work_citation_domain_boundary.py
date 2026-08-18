from __future__ import annotations

from pathlib import Path


def test_monitoring_domain_does_not_import_geo_generate() -> None:
    backend_root = Path(__file__).resolve().parents[2]
    monitoring_root = backend_root / "app" / "geo_monitoring"
    violations: list[str] = []
    for path in monitoring_root.rglob("*.py"):
        if "app.geo_generate" in path.read_text(encoding="utf-8"):
            violations.append(str(path.relative_to(backend_root)))
    assert violations == []


def test_work_tracking_implementation_belongs_to_geo_monitoring() -> None:
    backend_root = Path(__file__).resolve().parents[2]
    assert (backend_root / "app/geo_monitoring/api/work_citation_tracking.py").is_file()
    assert (
        backend_root / "app/geo_monitoring/services/work_citation_tracking.py"
    ).is_file()
    assert (backend_root / "app/geo_monitoring/work_citation_schemas.py").is_file()
    assert not (
        backend_root / "app/geo_generate/api/work_citation_tracking.py"
    ).exists()
    assert not (
        backend_root / "app/geo_generate/services/work_citation_tracking.py"
    ).exists()
    assert not (
        backend_root / "app/geo_generate/schemas/work_citation_tracking.py"
    ).exists()


def test_work_tracking_models_belong_to_geo_monitoring() -> None:
    from app.geo_generate import models as generate_models
    from app.geo_monitoring import models as monitoring_models

    assert hasattr(monitoring_models, "TrackedWork")
    assert hasattr(monitoring_models, "TrackedWorkUrlAlias")
    assert not hasattr(generate_models, "TrackedWork")
    assert not hasattr(generate_models, "TrackedWorkUrlAlias")
