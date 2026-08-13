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

    generate_root = backend_root / "app/geo_generate"
    scan_roots = [
        generate_root / name
        for name in (
            "knowledge",
            "materials",
            "assets",
            "competitors",
            "profile",
            "tasks",
            "optimization",
            "skeleton",
            "articles",
            "core",
        )
    ]
    scan_roots.append(generate_root / "router.py")
    hits: list[str] = []
    for root in scan_roots:
        if root.is_file():
            if "work_citation" in root.name:
                hits.append(str(root.relative_to(backend_root)))
            continue
        if not root.is_dir():
            continue
        for path in root.rglob("*"):
            if path.is_file() and "work_citation" in path.name:
                hits.append(str(path.relative_to(backend_root)))
    assert hits == []


def test_work_tracking_models_belong_to_geo_monitoring() -> None:
    from app.geo_generate.articles import models as articles_models
    from app.geo_generate.assets import models as assets_models
    from app.geo_generate.competitors import models as competitors_models
    from app.geo_generate.knowledge import models as knowledge_models
    from app.geo_generate.materials import models as materials_models
    from app.geo_generate.optimization import models as optimization_models
    from app.geo_generate.skeleton import models as skeleton_models
    from app.geo_generate.tasks import models as tasks_models
    from app.geo_monitoring import models as monitoring_models

    assert hasattr(monitoring_models, "TrackedWork")
    assert hasattr(monitoring_models, "TrackedWorkUrlAlias")
    for generate_models in (
        articles_models,
        assets_models,
        competitors_models,
        knowledge_models,
        materials_models,
        optimization_models,
        skeleton_models,
        tasks_models,
    ):
        assert not hasattr(generate_models, "TrackedWork")
        assert not hasattr(generate_models, "TrackedWorkUrlAlias")
