#!/usr/bin/env python3
"""导出 GEO 生成域 OpenAPI JSON，供 Apifox 导入。

用法（仓库根目录）：

  # 推荐：从已启动的 API 拉取完整 OpenAPI 后过滤
  backend/.venv/bin/python docs/geo-generate/apifox/export_openapi.py \\
    --from-url http://127.0.0.1:8000/openapi.json

  # 或：进程内加载 FastAPI app（需能读 .env / 配置）
  backend/.venv/bin/python docs/geo-generate/apifox/export_openapi.py --from-app

默认输出：docs/geo-generate/apifox/geo-generate.openapi.json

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

REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_OUT = Path(__file__).resolve().parent / "geo-generate.openapi.json"
REF_RE = re.compile(r"#/components/([^/]+)/([^\"']+)")
HTTP_METHODS = frozenset({"get", "post", "put", "patch", "delete"})

# Apifox 按 OpenAPI tags 生成目录；用「一级/二级」斜杠命名表达两级分组。
TAG_DEFS: list[tuple[str, str]] = [
    ("知识库/素材库", "目标品牌素材：创建、列表、详情、同步解析（multipart file）、删除受理"),
    ("知识库/品牌形象", "目标品牌名称、介绍与 Logo（logo_oss_id）查询与全量保存"),
    ("知识库/品牌知识", "整份 Markdown 读写与 AI 归纳同步执行"),
    ("知识库/图片分组", "项目图片分组：列表、创建、删除空分组"),
    ("知识库/图片库", "统一图片（目标品牌/竞品按 brand_id）：创建、列表、详情、批量删除"),
    ("知识库/链接", "目标品牌链接：创建、列表、删除"),
    ("知识库/竞品", "竞品信息：创建/恢复、列表、详情、编辑、删除、同步关注竞品、智能别名"),
    ("知识库/处理任务", "统一处理任务列表与详情查询"),
    ("生成工作台/待优化问题", "创作向导第一步：当前成功分析批次的完整待优化问题"),
    ("生成工作台/优化分析", "人工触发优化分析（异步投递）"),
    ("生成工作台/文章管理", "文章分页列表、详情回显、completed 保存、软删"),
    ("生成工作台/文章生成", "发布配置候选与批量生成文章（骨架）"),
]


def tag_for_path(path: str) -> str:
    if "/brand-kb/materials" in path:
        return "知识库/素材库"
    if "/brand-kb/profile" in path:
        return "知识库/品牌形象"
    if "/brand-kb/knowledge-items" in path or "/brand-kb/ai-summaries" in path:
        return "知识库/品牌知识"
    if "/image-groups" in path:
        return "知识库/图片分组"
    if "/brand-kb/images" in path:
        return "知识库/图片库"
    if "/brand-kb/links" in path:
        return "知识库/链接"
    if "/competitors" in path:
        return "知识库/竞品"
    if "/kb-tasks" in path:
        return "知识库/处理任务"
    if "/optimization-issues" in path:
        return "生成工作台/待优化问题"
    if "/optimization-analysis-runs" in path:
        return "生成工作台/优化分析"
    if "/article-config-candidates" in path or "/generate-articles" in path:
        return "生成工作台/文章生成"
    if "/articles" in path:
        return "生成工作台/文章管理"
    return "GEO 生成与分析"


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


def filter_geo_generate(doc: dict[str, Any]) -> dict[str, Any]:
    paths = {
        path: methods
        for path, methods in doc.get("paths", {}).items()
        if "/geo-generate/" in path
    }
    if not paths:
        raise SystemExit("OpenAPI 中未找到 /geo-generate/ 路径")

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

    # 降级为 3.0.3，提升 Apifox 兼容性（避免 3.1 anyOf+null 导致预览异常）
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
            "title": "GEO 生成与分析 API",
            "version": "0.1.0",
            "description": (
                "从 FastAPI OpenAPI 过滤 `/api/geo-generate` 路径生成，"
                "按「知识库/*」与「生成工作台/*」两级 tags 分组，"
                "可直接导入 Apifox（导入数据 → OpenAPI/Swagger，勿选 Apifox 格式）。"
                "说明见 docs/geo-generate/apifox/README.md；"
                "接口说明见 docs/geo-generate/API接口文档.md。"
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
            # 保留同级 title/description/default 等
            for keep in ("title", "description", "default", "example"):
                if keep in result and keep not in converted:
                    converted[keep] = result[keep]
            # 用转换后的 schema 替换 anyOf 节点内容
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
    parser = argparse.ArgumentParser(description="导出 geo-generate OpenAPI 供 Apifox 导入")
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

    filtered = filter_geo_generate(doc)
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
    unknown = sorted(name for name in tag_counts if name not in {n for n, _ in TAG_DEFS})
    if unknown:
        print(f"WARNING unmapped tags: {', '.join(unknown)}", file=sys.stderr)


if __name__ == "__main__":
    main()
