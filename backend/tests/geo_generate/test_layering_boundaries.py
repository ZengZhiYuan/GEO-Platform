"""geo_generate 领域优先分包守护测试:防止结构与 SPEC §4.2 依赖规则回归。"""

from __future__ import annotations

import re
from pathlib import Path

GEO_GENERATE_ROOT = Path(__file__).resolve().parents[2] / "app" / "geo_generate"

DOMAINS = (
    "knowledge",
    "materials",
    "assets",
    "competitors",
    "profile",
    "tasks",
    "optimization",
    "skeleton",
    "articles",
)

# 另一域的 service 入口（SPEC §4.2.1 命中条件）。
SERVICE_ENTRY_MODULES = frozenset(
    {f"{domain}.service" for domain in DOMAINS}
    | {
        "tasks.executor",
        "skeleton.pipeline",
        "articles.generation.service",
    }
)

# SPEC §4.2.1：仅允许这四条 service→service 边。
ALLOWED_SERVICE_EDGES = frozenset(
    {
        ("articles/service.py", "optimization.service"),
        ("articles/generation/context.py", "knowledge.service"),
        ("competitors/service.py", "tasks.executor"),
        ("materials/service.py", "tasks.executor"),
    }
)

# SPEC §4.2.3：仅允许这一条 API 外域 service 豁免。
ALLOWED_API_EDGES = frozenset(
    {
        ("optimization/api_issues.py", "articles.service"),
    }
)

_FROM_IMPORT_RE = re.compile(
    r"^\s*from\s+app\.geo_generate(?:\.([A-Za-z_][A-Za-z0-9_.]*))?\s+import\s+(.+)$",
    re.MULTILINE,
)
_IMPORT_RE = re.compile(
    r"^\s*import\s+app\.geo_generate\.([A-Za-z_][A-Za-z0-9_.]*)",
    re.MULTILINE,
)


def _iter_py_files(root: Path):
    for path in sorted(root.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        yield path


def _flatten_import_text(text: str) -> str:
    """把括号续行 import 压成单行，便于源码扫描。"""
    lines: list[str] = []
    buf: list[str] = []
    depth = 0
    for raw in text.splitlines():
        stripped = raw.split("#", 1)[0]
        if depth > 0:
            buf.append(stripped)
            depth += stripped.count("(") - stripped.count(")")
            if depth <= 0:
                lines.append(" ".join(buf))
                buf = []
                depth = 0
            continue
        if "import" in stripped and "(" in stripped:
            buf = [stripped]
            depth = stripped.count("(") - stripped.count(")")
            if depth <= 0:
                lines.append(" ".join(buf))
                buf = []
                depth = 0
            continue
        lines.append(stripped)
    if buf:
        lines.append(" ".join(buf))
    return "\n".join(lines)


def _imported_name_tokens(clause: str) -> list[str]:
    tokens: list[str] = []
    normalized = clause.replace("(", " ").replace(")", " ").replace("\\", " ")
    for part in normalized.split(","):
        part = part.strip()
        if not part or part == "*":
            continue
        tokens.append(part.split()[0])
    return tokens


def imported_geo_generate_modules(text: str) -> set[str]:
    """从 import 语句收集 app.geo_generate 之后的点分路径。"""
    text = _flatten_import_text(text)
    modules: set[str] = set()
    for match in _FROM_IMPORT_RE.finditer(text):
        base = match.group(1) or ""
        names = _imported_name_tokens(match.group(2))
        if base:
            modules.add(base)
            for name in names:
                modules.add(f"{base}.{name}")
        else:
            modules.update(names)
    for match in _IMPORT_RE.finditer(text):
        modules.add(match.group(1))
    return modules


def imported_service_entries(text: str) -> set[str]:
    return imported_geo_generate_modules(text) & SERVICE_ENTRY_MODULES


def _rel(path: Path) -> str:
    return path.relative_to(GEO_GENERATE_ROOT).as_posix()


def _source_domain(path: Path) -> str | None:
    top = path.relative_to(GEO_GENERATE_ROOT).parts[0]
    return top if top in DOMAINS else None


def _entry_domain(entry: str) -> str:
    return entry.split(".", 1)[0]


def _is_service_scan_excluded(path: Path) -> bool:
    rel = path.relative_to(GEO_GENERATE_ROOT)
    if "agents" in rel.parts:
        return True
    name = path.name
    if name.startswith("api") and name.endswith(".py"):
        return True
    if name.startswith("repo") and name.endswith(".py"):
        return True
    return name in {"models.py", "schemas.py"}


def test_legacy_layer_directories_removed():
    """顶层 api/ services/ repositories/ schemas/ agents/ 五层应已退役。"""
    for name in ("api", "services", "repositories", "schemas", "agents"):
        assert not (GEO_GENERATE_ROOT / name).exists(), f"旧顶层目录不得存在: {name}/"


def test_router_and_article_generation_api_exist():
    assert (GEO_GENERATE_ROOT / "router.py").is_file(), "缺少 router.py"
    assert (GEO_GENERATE_ROOT / "articles" / "api_generation.py").is_file(), (
        "缺少 articles/api_generation.py"
    )


def test_domain_orchestration_entrypoints_exist():
    """每域编排入口：api / service 或 pipeline / models；tasks 另有 executor。"""
    for domain in DOMAINS:
        root = GEO_GENERATE_ROOT / domain
        assert root.is_dir(), f"缺少领域包: {domain}"
        if domain == "assets":
            for name in ("api_images.py", "api_image_groups.py", "api_links.py"):
                assert (root / name).is_file(), f"assets 缺少 {name}"
        else:
            assert (root / "api.py").is_file(), f"{domain} 缺少 api.py"
        if domain == "skeleton":
            assert (root / "pipeline.py").is_file(), "skeleton 应有 pipeline.py"
            assert not (root / "service.py").exists(), "skeleton 不得有 service.py"
        else:
            assert (root / "service.py").is_file(), f"{domain} 缺少 service.py"
        if domain == "profile":
            assert not (root / "models.py").exists(), "profile 不得有 models.py"
        else:
            assert (root / "models.py").is_file(), f"{domain} 缺少 models.py"
        if domain == "tasks":
            assert (root / "executor.py").is_file(), "tasks 缺少 executor.py"


def test_core_shared_modules_exist():
    for name in (
        "deps.py",
        "llm.py",
        "kb_client.py",
        "parsers.py",
        "oss_confirmation.py",
        "error_summary.py",
        "scope.py",
        "hashing.py",
        "generation_broker.py",
        "schemas.py",
    ):
        assert (GEO_GENERATE_ROOT / "core" / name).is_file(), f"core 缺少 {name}"


def test_core_does_not_import_domain_packages():
    """SPEC §4.2.4：core/ 不得依赖任何领域包；core/schemas.py 亦同。"""
    offenders: list[str] = []
    for path in _iter_py_files(GEO_GENERATE_ROOT / "core"):
        imported = imported_geo_generate_modules(path.read_text(encoding="utf-8"))
        domains = sorted(
            {
                module.split(".", 1)[0]
                for module in imported
                if module.split(".", 1)[0] in DOMAINS
            }
        )
        if domains:
            offenders.append(f"{_rel(path)} -> {domains}")
    assert offenders == [], f"core/ 不得 import 领域包: {offenders}"


def test_repos_do_not_import_business_services():
    """SPEC §4.2.4：各域 repo*.py 不得反向依赖业务 service；core.error_summary 允许。"""
    offenders: list[str] = []
    for domain in DOMAINS:
        domain_root = GEO_GENERATE_ROOT / domain
        if not domain_root.is_dir():
            continue
        for path in _iter_py_files(domain_root):
            if not path.name.startswith("repo"):
                continue
            text = path.read_text(encoding="utf-8")
            hits = imported_service_entries(text)
            # core.error_summary 不是领域 service 入口，交集已排除；此处显式文档化允许。
            if hits:
                offenders.append(f"{_rel(path)} -> {sorted(hits)}")
    assert offenders == [], f"repo 不得 import 业务 service: {offenders}"


def test_schemas_do_not_import_services():
    """SPEC §4.2.4：各域 schemas.py 与 core/schemas.py 不得依赖服务层。"""
    offenders: list[str] = []
    schema_paths = [GEO_GENERATE_ROOT / "core" / "schemas.py"]
    schema_paths.extend(GEO_GENERATE_ROOT / domain / "schemas.py" for domain in DOMAINS)
    for path in schema_paths:
        if not path.is_file():
            continue
        hits = imported_service_entries(path.read_text(encoding="utf-8"))
        if hits:
            offenders.append(f"{_rel(path)} -> {sorted(hits)}")
    assert offenders == [], f"schemas 不应依赖服务层: {offenders}"


def test_service_to_service_whitelist():
    """SPEC §4.2.1：域间 service→service 仅允许四条白名单边。

    跨域 repo/model 访问（SPEC §4.2.2）不作为失败条件，本测试只命中 service 入口。
    """
    offenders: list[str] = []
    for domain in DOMAINS:
        domain_root = GEO_GENERATE_ROOT / domain
        if not domain_root.is_dir():
            continue
        for path in _iter_py_files(domain_root):
            if _is_service_scan_excluded(path):
                continue
            source_domain = _source_domain(path)
            if source_domain is None:
                continue
            for entry in sorted(imported_service_entries(path.read_text(encoding="utf-8"))):
                if _entry_domain(entry) == source_domain:
                    continue
                edge = (_rel(path), entry)
                if edge not in ALLOWED_SERVICE_EDGES:
                    offenders.append(f"{edge[0]} -> {entry}")
    assert offenders == [], f"未授权的 service→service 依赖: {offenders}"


def test_api_cross_domain_service_exemption():
    """SPEC §4.2.3：api*.py 中外域 service 入口仅允许 optimization/api_issues.py → articles.service。"""
    offenders: list[str] = []
    for domain in DOMAINS:
        domain_root = GEO_GENERATE_ROOT / domain
        if not domain_root.is_dir():
            continue
        for path in _iter_py_files(domain_root):
            if not (path.name.startswith("api") and path.name.endswith(".py")):
                continue
            source_domain = _source_domain(path)
            if source_domain is None:
                continue
            for entry in sorted(imported_service_entries(path.read_text(encoding="utf-8"))):
                if _entry_domain(entry) == source_domain:
                    continue
                edge = (_rel(path), entry)
                if edge not in ALLOWED_API_EDGES:
                    offenders.append(f"{edge[0]} -> {entry}")
    assert offenders == [], f"未授权的 API 外域 service 依赖: {offenders}"


def test_domains_do_not_import_router():
    """SPEC §4.2.4：任何域都不得依赖 router.py。"""
    offenders: list[str] = []
    for domain in DOMAINS:
        domain_root = GEO_GENERATE_ROOT / domain
        if not domain_root.is_dir():
            continue
        for path in _iter_py_files(domain_root):
            imported = imported_geo_generate_modules(path.read_text(encoding="utf-8"))
            if "router" in imported:
                offenders.append(_rel(path))
    assert offenders == [], f"领域包不得 import router.py: {offenders}"
