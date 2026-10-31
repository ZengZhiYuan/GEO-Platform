#!/usr/bin/env python3
"""文章生成探查脚本：读库取文章上下文，本地跑 agentic RAG 生成，不写库。

复用生产文章生成 agent 执行链路（run_article_agent）：
按 article_id 读库 → 加载上下文 → 构建 prompt → agentic RAG → 输出 Markdown。
与线上差异仅两点：
  1) 上下文加载跳过 status 检查（不要求 article 处于 generating 状态）；
  2) 结果只输出本地文件与终端，不落库、不调 broker / Worker。

用法（必须在 backend/.venv 下运行，需 APP_TIMEZONE=UTC）：
  APP_TIMEZONE=UTC GEO_PROBE_DB_URL=postgresql://<user>:<password>@<host>:5432/<db> \
      .venv/bin/python scripts/geo_generate/article_gen_probe.py \
      --article-id 123 [--skeleton-md /path/to/form_howto__guide_single_day.md] \
      [--out <repo>/.tmp/article_123_form_howto_guide_single_day] \
      [--max-steps 12] [--no-trace]

--skeleton-md 若使用 Stage C 约定文件名（一级__二级.md），会同步覆盖文章类型
与类型说明，而不仅替换骨架 Markdown。

连接串通过环境变量 GEO_PROBE_DB_URL 或 --db 传入，禁止写入仓库。
"""

from __future__ import annotations

import argparse
import logging
import os
import re
import sys
from pathlib import Path

# 允许从仓库根目录直接执行脚本
BACKEND_ROOT = Path(__file__).resolve().parents[2]
REPO_ROOT = BACKEND_ROOT.parent
DEFAULT_OUT_ROOT = REPO_ROOT / ".tmp"
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from sqlalchemy import create_engine, event, make_url  # noqa: E402
from sqlalchemy.orm import Session, sessionmaker  # noqa: E402

from app.core.config import get_settings  # noqa: E402
from app.core.timezone import STORE_TIMEZONE, now_store  # noqa: E402
from app.geo_generate.article_types import (  # noqa: E402
    SKELETON_ARTICLE_TYPES,
    SkeletonArticleType,
    get_skeleton_article_type,
    get_skeleton_article_subtype,
)
from app.geo_generate.repositories import articles as article_repo  # noqa: E402
from app.geo_generate.repositories import competitor_kb as competitor_kb_repo  # noqa: E402
from app.geo_generate.repositories import links as link_repo  # noqa: E402
from app.geo_generate.services.article_generation.agent import (  # noqa: E402
    build_article_chat_model,
    run_article_agent,
)
from app.geo_generate.services.article_generation.agent_trace import (  # noqa: E402
    ArticleAgentTrace,
    write_agent_trace_file,
)
from app.geo_generate.services.article_generation.context import (  # noqa: E402
    ArticleGenerationContext,
    ArticleGenerationContextError,
    get_current_succeeded_guide,
)
from app.geo_generate.services.article_generation.prompt import (  # noqa: E402
    build_article_generation_prompts,
)
from app.geo_generate.services.knowledge.client import (  # noqa: E402
    HttpKnowledgeBaseClient,
)
from app.geo_generate.services.knowledge.service import (  # noqa: E402
    get_current_knowledge_markdown_readonly,
)
from app.geo_monitoring.repositories import brands as brand_repo  # noqa: E402

logger = logging.getLogger(__name__)


class ArticleProbeInputError(ValueError):
    """探查脚本输入错误；消息可直接输出给命令行用户。"""


def _article_type_path_codes(article_type_code: str) -> tuple[str, ...]:
    """将文章叶子类型解析为「一级、二级」路径编码。"""
    normalized = article_type_code.strip()
    if get_skeleton_article_type(normalized) is not None:
        return (normalized,)
    for parent in SKELETON_ARTICLE_TYPES:
        if any(child.code == normalized for child in parent.children):
            return parent.code, normalized
    return (normalized,)


def _skeleton_type_codes_from_path(path: Path) -> tuple[str, ...] | None:
    """解析 Stage C 骨架文件名中的一级/二级类型编码。"""
    parent_code, separator, subtype_code = path.stem.partition("__")
    if not separator or not parent_code or not subtype_code:
        return None
    if get_skeleton_article_type(parent_code) is None:
        return None
    if subtype_code == "root":
        return (parent_code,)
    if get_skeleton_article_subtype(parent_code, subtype_code) is None:
        return None
    return parent_code, subtype_code


def _leaf_type_from_skeleton_path(path: Path) -> SkeletonArticleType | None:
    """从 Stage C 骨架路径解析叶子类型；无法解析时返回 None。"""
    codes = _skeleton_type_codes_from_path(path)
    if codes is None:
        return None
    if len(codes) == 1:
        return get_skeleton_article_type(codes[0])
    return get_skeleton_article_subtype(codes[0], codes[1])


def _output_dir_from_type_codes(article_id: int, type_codes: tuple[str, ...]) -> Path:
    safe_type_codes = [
        re.sub(r"[^A-Za-z0-9._-]+", "_", code).strip("._-") or "unknown"
        for code in type_codes
    ]
    return DEFAULT_OUT_ROOT / f"article_{article_id}_{'_'.join(safe_type_codes)}"


def default_output_dir(article_id: int, article_type_code: str) -> Path:
    """按文章 ID 和完整类型层级隔离默认输出。"""
    return _output_dir_from_type_codes(
        article_id, _article_type_path_codes(article_type_code)
    )


def resolve_output_dir(
    *,
    article_id: int,
    requested_out: Path | None,
    skeleton_path: Path | None,
    fallback_type_code: str,
) -> Path:
    """优先使用显式目录，其次使用骨架文件名，最后回退文章配置。"""
    if requested_out is not None:
        return requested_out
    type_codes = (
        _skeleton_type_codes_from_path(skeleton_path)
        if skeleton_path is not None
        else None
    )
    if type_codes is None:
        type_codes = _article_type_path_codes(fallback_type_code)
    return _output_dir_from_type_codes(article_id, type_codes)


def read_skeleton_markdown(path: Path) -> str:
    """读取并校验用户自定义骨架，保留合法文件原始内容。"""
    if not path.exists():
        raise ArticleProbeInputError(f"自定义骨架文件不存在: {path}")
    if not path.is_file():
        raise ArticleProbeInputError(f"自定义骨架路径不是普通文件: {path}")
    try:
        content = path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise ArticleProbeInputError(
            f"自定义骨架文件必须为 UTF-8 编码: {path}"
        ) from exc
    except OSError as exc:
        raise ArticleProbeInputError(f"无法读取自定义骨架文件: {path}") from exc
    if not content.strip():
        raise ArticleProbeInputError(f"自定义骨架文件内容不能为空: {path}")
    return content


# ── 上下文加载（跳过 status 检查） ───────────────────────────────────────────


def _require_mapping(value, *, label: str) -> dict:
    if not isinstance(value, dict):
        raise ArticleGenerationContextError("当前文章快照结构损坏")
    return value


def _require_str_key(mapping: dict, key: str) -> str:
    raw = mapping.get(key)
    if not isinstance(raw, str) or not raw.strip():
        raise ArticleGenerationContextError("当前文章快照结构损坏")
    return raw


def _copy_optimization_snapshot(raw) -> dict:
    from copy import deepcopy

    snapshot = deepcopy(_require_mapping(raw, label="optimization_snapshot"))
    issues = snapshot.get("issues")
    if isinstance(issues, list):
        cleaned = []
        for issue in issues:
            if isinstance(issue, dict):
                item = dict(issue)
                item.pop("reason_prompt", None)
                cleaned.append(item)
            else:
                cleaned.append(issue)
        snapshot["issues"] = cleaned
    return snapshot


def _copy_platform_list(raw) -> tuple[dict, ...]:
    if not isinstance(raw, list):
        raise ArticleGenerationContextError("当前文章快照结构损坏")
    platforms = []
    for item in raw:
        if not isinstance(item, dict):
            raise ArticleGenerationContextError("当前文章快照结构损坏")
        platforms.append(dict(item))
    return tuple(platforms)


def load_article_context_for_probe(
    db: Session,
    *,
    article_id: int,
    guide_markdown_override: str | None = None,
    skeleton_md_path: Path | None = None,
) -> ArticleGenerationContext:
    """加载探查上下文；可用自定义 Markdown 覆盖数据库骨架。

    若同时传入 Stage C 命名的 ``skeleton_md_path``（如
    ``form_howto__guide_single_day.md``），则同步覆盖
    ``article_type`` 与 ``guide.article_type_*`` 为该叶子类型，避免只换骨架、
    角色/类型说明仍停留在文章快照类型。
    """
    article = article_repo.get_by_id(db, article_id)
    if article is None:
        raise ArticleGenerationContextError("文章不存在")

    publication_source = dict(
        _require_mapping(article.publication_source, label="publication_source")
    )
    article_type = dict(_require_mapping(article.article_type, label="article_type"))
    source_id = _require_str_key(publication_source, "source_id")
    article_type_code = _require_str_key(article_type, "article_type_code")
    optimization_snapshot = _copy_optimization_snapshot(article.optimization_snapshot)
    adapted_platform = _copy_platform_list(article.adapted_platform)

    target_brand_id = brand_repo.find_target_brand_id(db, article.project_id)
    brand = (
        brand_repo.get_by_id(db, target_brand_id)
        if target_brand_id is not None
        else None
    )
    if brand is None or brand.status != "active" or brand.id != article.target_brand_id:
        raise ArticleGenerationContextError("目标品牌不存在或不可用")

    if guide_markdown_override is not None:
        if not guide_markdown_override.strip():
            raise ArticleProbeInputError("自定义骨架内容不能为空")
        leaf = (
            _leaf_type_from_skeleton_path(skeleton_md_path)
            if skeleton_md_path is not None
            else None
        )
        if leaf is not None:
            article_type = {
                "article_type_code": leaf.code,
                "article_type_name": leaf.name,
            }
            article_type_code = leaf.code
            article_type_name = leaf.name
        else:
            article_type_name = article_type.get("article_type_name") or ""
        guide_context = {
            "run_id": None,
            "normalized_domain": source_id,
            "site_name": publication_source.get("source_name") or source_id,
            "article_type_code": article_type_code,
            "article_type_name": article_type_name,
            "guide_markdown": guide_markdown_override,
        }
    else:
        guide_pair = get_current_succeeded_guide(
            db,
            project_id=article.project_id,
            source_id=source_id,
            article_type_code=article_type_code,
        )
        if guide_pair is None:
            raise ArticleGenerationContextError("当前发布配置缺少可用文章骨架")
        run, record = guide_pair
        guide = record.guide
        task = record.task
        guide_context = {
            "run_id": run.id,
            "normalized_domain": task.normalized_domain,
            "site_name": task.site_name,
            "article_type_code": (
                guide.article_subtype_code or guide.article_type_code
            ),
            "article_type_name": task.article_type_name,
            "guide_markdown": guide.guide_markdown,
        }

    alias_map = brand_repo.list_enabled_alias_names_by_brand_ids(
        db, brand_ids=[brand.id]
    )
    brand_aliases = list(alias_map.get(brand.id, []))

    knowledge_markdown = get_current_knowledge_markdown_readonly(
        db, project_id=article.project_id, brand_id=brand.id
    )

    links = tuple(
        {"name": row.name, "url": row.url}
        for row in link_repo.list_generation_links(
            db, project_id=article.project_id, brand_id=brand.id
        )
    )

    competitor_rows = competitor_kb_repo.list_generation_competitors(
        db, project_id=article.project_id
    )
    competitor_brand_ids = [brand_row.id for brand_row, _ in competitor_rows]
    competitor_alias_map = brand_repo.list_enabled_alias_names_by_brand_ids(
        db, brand_ids=competitor_brand_ids
    )
    competitors = []
    for brand_row, _ in competitor_rows:
        competitors.append(
            {
                "brand_id": brand_row.id,
                "brand_name": brand_row.brand_name,
                "aliases": list(competitor_alias_map.get(brand_row.id, [])),
            }
        )

    return ArticleGenerationContext(
        article_id=article.id,
        project_id=article.project_id,
        target_brand_id=brand.id,
        optimization_snapshot=optimization_snapshot,
        publication_source=publication_source,
        adapted_platform=adapted_platform,
        article_type=article_type,
        brand_profile={
            "brand_name": brand.brand_name,
            "aliases": brand_aliases,
            "official_domain": brand.official_domain,
            "description": brand.description,
        },
        knowledge_markdown=knowledge_markdown,
        links=links,
        competitors=tuple(competitors),
        guide=guide_context,
    )


# ── 数据库会话工厂 ───────────────────────────────────────────────────────────


def _build_session_factory(db_url: str) -> sessionmaker[Session]:
    """为探查脚本创建独立的 SQLAlchemy 会话工厂（不依赖 settings.DATABASE_URL）。"""
    options: dict = {
        "echo": False,
        "pool_pre_ping": True,
        "future": True,
    }
    backend = make_url(db_url).get_backend_name()
    if backend != "sqlite":
        options.update(
            {
                "pool_size": 2,
                "max_overflow": 2,
                "pool_timeout": 5,
                "connect_args": {"connect_timeout": 5},
            }
        )
    engine = create_engine(db_url, **options)

    if backend == "postgresql":

        @event.listens_for(engine, "connect")
        def _configure_connection_timezone(dbapi_connection, _connection_record):
            cursor = dbapi_connection.cursor()
            try:
                cursor.execute("SET TIME ZONE %s", (STORE_TIMEZONE,))
            finally:
                cursor.close()

    return sessionmaker(
        bind=engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
        future=True,
    )


# ── 输出 ──────────────────────────────────────────────────────────────────────


def _write_outputs(
    out_dir: Path,
    article_id: int,
    article_markdown: str,
    system_prompt: str,
    user_prompt: str,
    trace: ArticleAgentTrace | None,
) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)

    # 文章 Markdown
    md_path = out_dir / f"{article_id}.md"
    with open(md_path, "w", encoding="utf-8") as f:
        f.write(article_markdown)
    print(f"[输出] 文章: {md_path}  ({len(article_markdown)} 字符)")

    # Prompt 原文
    prompt_path = out_dir / f"{article_id}_prompts.md"
    with open(prompt_path, "w", encoding="utf-8") as f:
        f.write("# System Prompt\n\n")
        f.write(system_prompt)
        f.write("\n\n---\n\n# User Prompt\n\n")
        f.write(user_prompt)
    print(f"[输出] Prompt: {prompt_path}")

    # Agent 运行轨迹
    if trace is not None:
        trace_path = out_dir / f"{article_id}_trace.md"
        write_agent_trace_file(
            trace_dir=str(out_dir),
            article_id=article_id,
            trace=trace,
            timestamp=now_store(),
        )
        print(f"[输出] 轨迹: {trace_path}")


def _redact_db_url(url: str) -> str:
    scheme, _, rest = url.partition("://")
    if "@" not in rest:
        return url
    creds, _, host = rest.rpartition("@")
    user, _, _ = creds.partition(":")
    return f"{scheme}://{user}:***@{host}"


# ── 主入口 ────────────────────────────────────────────────────────────────────


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="文章生成探查：读库取上下文，跑 agentic RAG 生成，只输出本地文件。"
    )
    parser.add_argument("--article-id", type=int, required=True, help="要生成的文章 ID")
    parser.add_argument(
        "--db",
        default=os.environ.get("GEO_PROBE_DB_URL"),
        help="数据库连接串；缺省取环境变量 GEO_PROBE_DB_URL，两者都没有则报错",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help="输出目录（默认根据文章 ID、一级和二级类型写入 .tmp/article_<article_id>_<type>_<subtype>）",
    )
    parser.add_argument(
        "--skeleton-md",
        type=Path,
        default=None,
        help=(
            "可选自定义骨架 Markdown；传入时覆盖数据库当前骨架。"
            "若文件名符合 Stage C 约定（如 form_howto__guide_single_day.md），"
            "同时按该叶子类型覆盖文章类型与类型说明"
        ),
    )
    parser.add_argument(
        "--max-steps",
        type=int,
        default=None,
        help="agent 最大步数（默认从配置 GEO_GENERATE_ARTICLE_AGENT_MAX_STEPS 读取）",
    )
    parser.add_argument(
        "--no-trace",
        action="store_true",
        help="禁用 agent 运行轨迹记录",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="启用 DEBUG 级别日志",
    )
    args = parser.parse_args(argv)
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv or sys.argv[1:])
    if not args.db:
        print(
            "[错误] 未提供 --db，也未设置环境变量 GEO_PROBE_DB_URL",
            file=sys.stderr,
        )
        return 2

    custom_skeleton: str | None = None
    if args.skeleton_md is not None:
        try:
            custom_skeleton = read_skeleton_markdown(args.skeleton_md)
        except ArticleProbeInputError as exc:
            print(f"[错误] {exc}", file=sys.stderr)
            return 2

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )

    cfg = get_settings()
    print(
        f"[信息] db={_redact_db_url(args.db)} article_id={args.article_id} "
        f"skeleton_source={'custom_md' if custom_skeleton is not None else 'database'}"
    )

    SessionLocal = _build_session_factory(args.db)
    db = SessionLocal()
    try:
        # 1. 加载上下文
        print("[信息] 加载文章上下文…")
        context = load_article_context_for_probe(
            db,
            article_id=args.article_id,
            guide_markdown_override=custom_skeleton,
            skeleton_md_path=args.skeleton_md if custom_skeleton is not None else None,
        )
        print(
            f"[信息] 上下文已加载: project_id={context.project_id} "
            f"brand={context.brand_profile.get('brand_name')} "
            f"article_type={context.article_type.get('article_type_name')} "
            f"source={context.publication_source.get('source_name')} "
            f"guide_markdown={len(context.guide.get('guide_markdown') or '')} 字符"
        )
        args.out = resolve_output_dir(
            article_id=args.article_id,
            requested_out=args.out,
            skeleton_path=args.skeleton_md if custom_skeleton is not None else None,
            fallback_type_code=context.guide["article_type_code"],
        )
        print(f"[信息] 输出目录: {args.out}")

        # 2. 构建 prompt
        prompts = build_article_generation_prompts(context)
        print(
            f"[信息] Prompt 已构建: system={len(prompts.system)} 字符 "
            f"user={len(prompts.user)} 字符"
        )

        # 3. 构建 chat model
        model = build_article_chat_model()
        print(f"[信息] Chat model: {model.model_name} base_url={model.openai_api_base}")

        # 4. 构建 KB 客户端
        kb_client = HttpKnowledgeBaseClient.from_settings()
        print("[信息] KB 客户端已就绪")

        # 5. 构建 agent trace（可选）
        trace: ArticleAgentTrace | None = None
        if not args.no_trace:
            started_at = now_store()
            trace = ArticleAgentTrace(
                article_id=args.article_id,
                project_id=context.project_id,
                started_at=started_at,
            )
            trace.record_prompts(prompts.system, prompts.user)
            print("[信息] Agent 运行轨迹已启用")

        # 6. 运行 agent
        max_steps = (
            args.max_steps
            if args.max_steps is not None
            else int(getattr(cfg, "GEO_GENERATE_ARTICLE_AGENT_MAX_STEPS", 12))
        )
        print(f"[信息] 开始 agent 执行，最大步数={max_steps}…")
        try:
            output = run_article_agent(
                chat_model=model,
                kb_client=kb_client,
                context=context,
                prompts=prompts,
                max_steps=max_steps,
                trace=trace,
            )
        finally:
            close = getattr(kb_client, "close", None)
            if close is not None:
                try:
                    close()
                except Exception:
                    logger.warning("KB 客户端 close 失败", exc_info=True)

        # 7. 输出
        article_markdown = f"# {output.title}\n\n{output.content_markdown}"
        if trace is not None:
            trace.set_final_output(output.title, output.content_markdown)

        _write_outputs(
            args.out,
            args.article_id,
            article_markdown,
            prompts.system,
            prompts.user,
            trace,
        )

        print(
            f"\n[完成] 文章生成成功: title={output.title} "
            f"content={len(output.content_markdown)} 字符"
        )
        # 打印文章头部
        preview = article_markdown[:500]
        if len(article_markdown) > 500:
            preview += "\n…"
        print(f"\n[预览]\n{preview}")

    except Exception as exc:
        print(f"[失败] {type(exc).__name__}: {exc}", file=sys.stderr)
        if args.verbose:
            import traceback

            traceback.print_exc()
        return 1
    finally:
        db.close()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
