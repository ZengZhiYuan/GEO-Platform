from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
PLAYWRIGHT_BASE_DOCKERFILE = ROOT / "backend" / "docker" / "Dockerfile.playwright-base"
REQUIREMENTS = ROOT / "backend" / "requirements.txt"


def test_playwright_base_image_pins_browser_runtime_contract():
    assert PLAYWRIGHT_BASE_DOCKERFILE.exists()
    dockerfile = PLAYWRIGHT_BASE_DOCKERFILE.read_text(encoding="utf-8")
    requirements = REQUIREMENTS.read_text(encoding="utf-8")

    assert "FROM ${PYTHON_BASE_IMAGE}" in dockerfile
    assert "python:3.11-slim-bookworm" in dockerfile
    assert "ARG PLAYWRIGHT_VERSION=1.61.0" in dockerfile
    assert '"playwright==${PLAYWRIGHT_VERSION}"' in dockerfile
    assert "PLAYWRIGHT_BROWSERS_PATH=/ms-playwright" in dockerfile
    assert "python -m playwright install chromium-headless-shell" in dockerfile
    assert "chown -R appuser:appuser /ms-playwright" in dockerfile
    assert "playwright==1.61.0" in requirements.splitlines()


def _effective_dockerfile_text(text: str) -> str:
    return "\n".join(
        line.strip()
        for line in text.splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    )


def test_dockerfiles_use_local_playwright_base_and_preserve_dependency_cache_layer():
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    base_dockerfile = PLAYWRIGHT_BASE_DOCKERFILE.read_text(encoding="utf-8")
    effective_runtime = _effective_dockerfile_text(dockerfile)

    assert "ARG APT_MIRROR=https://mirrors.tuna.tsinghua.edu.cn/debian" in base_dockerfile
    assert "ARG PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple" in base_dockerfile
    assert "ARG PIP_TRUSTED_HOST=pypi.tuna.tsinghua.edu.cn" in base_dockerfile
    assert (
        "ARG GEO_PLAYWRIGHT_BASE_IMAGE="
        "geo-platform-playwright-base:py3.11-pw1.61.0-bookworm-r1"
    ) in dockerfile
    assert "FROM ${GEO_PLAYWRIGHT_BASE_IMAGE}" in dockerfile
    assert "PIP_INDEX_URL=${PIP_INDEX_URL}" in dockerfile
    assert "PIP_TRUSTED_HOST=${PIP_TRUSTED_HOST}" in dockerfile
    assert "PLAYWRIGHT_BROWSERS_PATH=/ms-playwright" in dockerfile
    assert "--prefer-binary" in dockerfile
    assert "apt-get" not in effective_runtime
    assert "playwright install" not in effective_runtime
    assert "pip install --upgrade" not in effective_runtime

    requirements_copy = dockerfile.index("COPY backend/requirements.txt backend/requirements.txt")
    source_copy = dockerfile.index("COPY backend backend")
    assert requirements_copy < source_copy


def test_dockerignore_keeps_build_context_small():
    dockerignore_path = ROOT / ".dockerignore"

    assert dockerignore_path.exists()
    dockerignore = dockerignore_path.read_text(encoding="utf-8")

    assert ".git" in dockerignore
    assert "backend/.venv" in dockerignore
    assert "frontend/node_modules" in dockerignore
    assert "data/" in dockerignore
    assert "image-backups/" in dockerignore
    assert "*.tar" in dockerignore
    assert "*.tar.gz" in dockerignore


def test_compose_passes_local_base_image_and_pypi_mirror_build_args():
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")

    assert (
        'GEO_PLAYWRIGHT_BASE_IMAGE: '
        '"${GEO_PLAYWRIGHT_BASE_IMAGE:-geo-platform-playwright-base:'
        'py3.11-pw1.61.0-bookworm-r1}"'
    ) in compose
    assert 'PIP_INDEX_URL: "${PIP_INDEX_URL:-https://mirrors.aliyun.com/pypi/simple}"' in compose
    assert 'PIP_TRUSTED_HOST: "${PIP_TRUSTED_HOST:-mirrors.aliyun.com}"' in compose
    assert "APT_MIRROR:" not in compose
    assert "APT_SECURITY_MIRROR:" not in compose


def test_env_example_documents_build_only_playwright_base_image():
    env_example = (ROOT / ".env.example").read_text(encoding="utf-8")

    assert (
        "GEO_PLAYWRIGHT_BASE_IMAGE="
        "geo-platform-playwright-base:py3.11-pw1.61.0-bookworm-r1"
    ) in env_example
    assert "仅用于 Docker 构建" in env_example
