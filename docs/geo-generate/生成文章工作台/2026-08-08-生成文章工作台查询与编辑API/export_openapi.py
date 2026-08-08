#!/usr/bin/env python3
"""导出「生成文章工作台查询与编辑」OpenAPI JSON，供 Apifox 导入。

仅包含本主题 4 个接口：
  GET  /projects/{project_id}/optimization-issues
  GET  /projects/{project_id}/articles
  GET  /projects/{project_id}/articles/{article_id}
  PUT  /projects/{project_id}/articles/{article_id}

用法（仓库根目录）：

  # 推荐：从已启动的 API 拉取完整 OpenAPI 后过滤
  backend/.venv/bin/python \\
    docs/geo-generate/生成文章工作台/2026-08-08-生成文章工作台查询与编辑API/export_openapi.py \\
    --from-url http://127.0.0.1:8000/openapi.json

  # 或：进程内加载 FastAPI app（需能读 .env / 配置）
  backend/.venv/bin/python \\
    docs/geo-generate/生成文章工作台/2026-08-08-生成文章工作台查询与编辑API/export_openapi.py \\
    --from-app

默认输出：同目录 article-workbench.openapi.json

Apifox：项目设置 → 导入数据 → OpenAPI → 选择该 JSON 文件。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from copy import deepcopy
from pathlib import Path
from typing import Any
from urllib.request import urlopen

# docs/geo-generate/生成文章工作台/<theme>/export_openapi.py → parents[4] = 仓库根
REPO_ROOT = Path(__file__).resolve().parents[4]
DEFAULT_OUT = Path(__file__).resolve().parent / "article-workbench.openapi.json"
REF_RE = re.compile(r"#/components/([^/]+)/([^\"']+)")
HTTP_METHODS = frozenset({"get", "post", "put", "patch", "delete"})

# 本主题路径片段（相对 /api/geo-generate）
PATH_MARKERS = (
    "/optimization-issues",
    "/articles",
)

TAG_DEFS: list[tuple[str, str]] = [
    (
        "待优化问题",
        "创作向导第一步：当前成功分析批次的完整待优化问题（前端本地筛选）",
    ),
    (
        "生成文章",
        "文章分页列表、详情回显、completed 标题/正文覆盖保存",
    ),
]


def is_theme_path(path: str) -> bool:
    if "/geo-generate/" not in path:
        return False
    return any(marker in path for marker in PATH_MARKERS)


def tag_for_path(path: str) -> str:
    if "/optimization-issues" in path:
        return "待优化问题"
    if "/articles" in path:
        return "生成文章"
    return "生成文章工作台"


def walk_refs(obj: Any, found: set[tuple[str, str]]) -> None:
    if isinstance(obj, dict):
        ref = obj.get("$ref")
        if isinstance(ref, str) and ref.startswith("#/components/"):
            match = REF_RE.match(ref)
            if match:
                found.add((match.group(1), match.group(2)))
        for value in obj.values():
            walk_refs(value, found)
    elif isinstance(obj, list):
        for item in obj:
            walk_refs(item, found)


def filter_article_workbench(doc: dict[str, Any]) -> dict[str, Any]:
    paths = {
        path: methods
        for path, methods in doc.get("paths", {}).items()
        if is_theme_path(path)
    }
    if not paths:
        raise SystemExit(
            "OpenAPI 中未找到本主题路径（optimization-issues / articles）"
        )

    needed: set[tuple[str, str]] = set()
    walk_refs(paths, needed)

    components_src = doc.get("components", {})
    changed = True
    while changed:
        changed = False
        for section, name in list(needed):
            node = components_src.get(section, {}).get(name)
            if node is None:
                continue
            before = len(needed)
            walk_refs(node, needed)
            if len(needed) > before:
                changed = True

    components: dict[str, dict[str, Any]] = {}
    for section, name in sorted(needed):
        section_map = components_src.get(section, {})
        if name not in section_map:
            continue
        components.setdefault(section, {})[name] = deepcopy(section_map[name])

    paths_sorted = dict(sorted(paths.items()))
    used_tags: set[str] = set()
    for path, path_item in paths_sorted.items():
        tag = tag_for_path(path)
        used_tags.add(tag)
        for method, operation in path_item.items():
            if method in HTTP_METHODS and isinstance(operation, dict):
                operation["tags"] = [tag]

    out: dict[str, Any] = {
        "openapi": "3.0.3",
        "info": {
            "title": "生成文章工作台查询与编辑 API",
            "version": "0.1.0",
            "description": (
                "从 FastAPI OpenAPI 过滤本主题 4 个 `/api/geo-generate` 路径生成，"
                "按模块拆分 tags（待优化问题 / 生成文章），"
                "可直接导入 Apifox（导入数据 → OpenAPI/Swagger，勿选 Apifox 格式）。"
                "规格见同目录 SPEC.md；接口说明见同目录 API接口文档.md。"
            ),
        },
        "servers": [
            {"url": "http://127.0.0.1:8000", "description": "本地开发"},
        ],
        "tags": [
            {"name": name, "description": desc}
            for name, desc in TAG_DEFS
            if name in used_tags
        ],
        "paths": paths_sorted,
        "components": components,
    }
    return to_openapi_30(out)


def to_openapi_30(node: Any) -> Any:
    """将 FastAPI 常见的 OpenAPI 3.1 可空写法转为 3.0 nullable。"""
    if isinstance(node, list):
        return [to_openapi_30(item) for item in node]
    if not isinstance(node, dict):
        return node

    result: dict[str, Any] = {}
    for key, value in node.items():
        result[key] = to_openapi_30(value)

    schema = result.get("anyOf")
    if (
        isinstance(schema, list)
        and len(schema) == 2
        and any(isinstance(item, dict) and item.get("type") == "null" for item in schema)
    ):
        non_null = next(
            item
            for item in schema
            if not (isinstance(item, dict) and item.get("type") == "null")
        )
        if isinstance(non_null, dict):
            converted = deepcopy(non_null)
            converted["nullable"] = True
            for keep in ("title", "description", "default", "example"):
                if keep in result and keep not in converted:
                    converted[keep] = result[keep]
            result = converted
    return result


def load_from_url(url: str) -> dict[str, Any]:
    with urlopen(url) as response:  # noqa: S310 — 本地联调导出工具
        return json.loads(response.read().decode("utf-8"))


def load_from_app() -> dict[str, Any]:
    backend = REPO_ROOT / "backend"
    if str(backend) not in sys.path:
        sys.path.insert(0, str(backend))
    from app.main import app  # noqa: WPS433 — 可选运行时导入

    return app.openapi()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="导出生成文章工作台查询与编辑 OpenAPI 供 Apifox 导入"
    )
    source = parser.add_mutually_exclusive_group()
    source.add_argument(
        "--from-url",
        default=None,
        help="从 URL 拉取完整 OpenAPI（默认 http://127.0.0.1:8000/openapi.json）",
    )
    source.add_argument(
        "--from-app",
        action="store_true",
        help="进程内加载 FastAPI app 生成 OpenAPI",
    )
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        default=DEFAULT_OUT,
        help=f"输出路径（默认 {DEFAULT_OUT}）",
    )
    args = parser.parse_args()

    if args.from_app:
        doc = load_from_app()
    else:
        url = args.from_url or "http://127.0.0.1:8000/openapi.json"
        doc = load_from_url(url)

    filtered = filter_article_workbench(doc)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(filtered, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    op_count = sum(
        1
        for item in filtered["paths"].values()
        for method in item
        if method in HTTP_METHODS
    )
    tag_counts: dict[str, int] = {}
    for path, path_item in filtered["paths"].items():
        tag = tag_for_path(path)
        for method in path_item:
            if method in HTTP_METHODS:
                tag_counts[tag] = tag_counts.get(tag, 0) + 1

    print(f"wrote {args.output}")
    print(f"paths={len(filtered['paths'])} operations={op_count}")
    for name, _desc in TAG_DEFS:
        if name in tag_counts:
            print(f"  {name}: {tag_counts[name]}")


if __name__ == "__main__":
    main()
