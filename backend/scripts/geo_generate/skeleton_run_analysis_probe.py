#!/usr/bin/env python3
"""探查指定骨架 run 的整体分析理由（SPEC：骨架运行整体分析理由 §4-§6）。

复用生产实现验证真实链路，只读数据库、不写任何业务表、不推送：

1. 用 Core SQL 只读读取 run / 成功 v4/v5/v6/v7 guide / combo task 快照 / 分类明细；
   绕过尚未迁移的 analysis_reason / analysis_evidence 列（历史库无该列）。
2. 历史 run 无冻结证据，从 guide.llm_input_url_ids 反查分类明细行，
   正文取 geo_skeleton_url_content 当前缓存，用生产纯函数
   ``build_combo_analysis_evidence`` 现场重建证据（局限：缓存可能被后续
   run 覆盖，不等于当初冻结正文；meta.json 中注明）。
3. 组装与 ``load_run_analysis_input`` 同构的 payload，用生产
   ``fit_run_analysis_input``（渲染函数与执行层一致）做预算拟合。
4. ``synthesize_run_analysis`` 一次真实 LLM 调用生成 Markdown 理由。

真实 LLM 调用产生外部费用；由 ``--run-id`` 显式选择，``--dry-run`` 只渲染
prompt 与拟合输入，不调用 LLM。
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import logging
import os
import pathlib
import sys
import time
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any

from sqlalchemy import create_engine, text

# 确保 backend/ 在 sys.path，使 `import app` 在任意 cwd 下均可解析。
_BACKEND_ROOT = pathlib.Path(__file__).resolve().parents[2]
if str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))

os.environ.setdefault("APP_TIMEZONE", "UTC")
# 轨迹日志默认写容器 /app/logs，本机探查改指仓库 .tmp
os.environ.setdefault(
    "GEO_GENERATE_AGENT_TRACE_DIR",
    str(pathlib.Path.cwd() / ".tmp" / "geo-generate-agent-trace"),
)

from app.core.config import get_settings
from app.core.llm_failure_log import LLMCallContext, LLMFailureSource
from app.geo_generate.article_types import get_skeleton_article_type
from app.geo_generate.services.llm import GenerateLlm, GenerateLlmError
from app.geo_generate.services.skeleton.combo_types import ComboInput, ComboUrlInput
from app.geo_generate.services.skeleton.prompts import (
    build_skeleton_run_analysis_system_prompt,
    build_skeleton_run_analysis_user_prompt,
)
from app.geo_generate.services.skeleton.run_analysis import synthesize_run_analysis
from app.geo_generate.services.skeleton.run_analysis_input import (
    RunAnalysisInputError,
    build_combo_analysis_evidence,
    fit_run_analysis_input,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
LOGGER = logging.getLogger("skeleton_run_analysis_probe")

OUT_ROOT = _BACKEND_ROOT.parent / ".tmp" / "run-analysis-probe"
DEFAULT_MAX_PROMPT_CHARS = 500_000


def _resolve_db_url(args: argparse.Namespace) -> str:
    url = args.db_url or os.environ.get("DB_URL") or os.environ.get("DATABASE_URL") or ""
    if not url:
        raise SystemExit("缺少数据库连接：请用 --db-url 或环境变量 DB_URL / DATABASE_URL")
    # get_settings() 校验需要 DATABASE_URL；探查库与配置库保持一致
    os.environ.setdefault("DATABASE_URL", url)
    return url


def _sha12(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:12]


def _sample_key(normalized_url: str, body_sha256: str) -> str:
    return f"{normalized_url}#{body_sha256[:12]}"


def _iso(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat()


def _next_versioned_dir(root: pathlib.Path) -> pathlib.Path:
    root.mkdir(parents=True, exist_ok=True)
    existing = [p for p in root.iterdir() if p.is_dir() and p.name.startswith("v")]
    versions = [int(p.name[1:]) for p in existing if p.name[1:].isdigit()]
    return root / f"v{max(versions, default=0) + 1}"


# ---------------------------------------------------------------------------
# 只读加载
# ---------------------------------------------------------------------------


def load_run(conn, run_id: int) -> dict[str, Any]:
    row = conn.execute(
        text(
            "select id, project_id, status, window_start, window_end, params, "
            "url_total, url_fetch_succeeded, url_fetch_failed, url_classified, "
            "url_classification_failed, combo_total, combo_succeeded, combo_skipped, "
            "combo_failed "
            "from geo_skeleton_analysis_run where id = :rid and is_deleted = false"
        ),
        {"rid": run_id},
    ).mappings().first()
    if row is None:
        raise SystemExit(f"run {run_id} 不存在")
    if row["status"] not in ("succeeded", "partial_success") or not row["combo_succeeded"]:
        raise SystemExit(
            f"run {run_id} 状态 {row['status']}、combo_succeeded={row['combo_succeeded']}，"
            "不满足理由生成条件（succeeded/partial_success 且有成功骨架）"
        )
    project_name = conn.execute(
        text("select project_name from geo_monitor_project where id = :pid"),
        {"pid": row["project_id"]},
    ).scalar()
    data = dict(row)
    data["project_name"] = str(project_name or "")
    data["params"] = dict(row["params"] or {})
    return data


def load_groups(conn, run_id: int, whitelist: list[str]) -> list[dict[str, Any]]:
    rows = conn.execute(
        text(
            "select g.id, g.skeleton_task_id, g.url_count, g.citation_count, "
            "g.ai_platform_counts, g.guide_json, g.llm_input_url_ids, "
            "t.normalized_domain, t.site_name, t.article_type_code, "
            "t.article_subtype_code, t.article_type_name "
            "from geo_skeleton_article_guide g "
            "join geo_skeleton_task t on t.id = g.skeleton_task_id "
            "where g.run_id = :rid and g.status = 'succeeded' "
            "and g.is_deleted = false and t.is_deleted = false"
        ),
        {"rid": run_id},
    ).mappings().all()
    groups: list[dict[str, Any]] = []
    domain_rank: dict[str, int] = {}
    type_rank: dict[tuple[str, str], int] = {}
    for domain in whitelist:
        domain_rank.setdefault(str(domain), len(domain_rank))
    order = len(domain_rank)
    for row in rows:
        domain = str(row["normalized_domain"] or "")
        leaf = (str(row["article_type_code"] or ""), str(row["article_subtype_code"] or ""))
        if domain not in domain_rank:
            domain_rank[domain] = order
            order += 1
        if leaf not in type_rank:
            type_rank[leaf] = order
            order += 1
        guide_json = row["guide_json"] or {}
        sections = ""
        buzzwords: list[str] = []
        if int(guide_json.get("schema_version") or 0) in (4, 5, 6, 7):
            sections = str(guide_json.get("sections") or "")
            buzzwords = [str(w) for w in guide_json.get("buzzwords") or []]
        llm_ids = row["llm_input_url_ids"]
        groups.append(
            {
                "guide_id": int(row["id"]),
                "task_id": int(row["skeleton_task_id"]),
                "normalized_domain": domain,
                "site_name": row["site_name"] or domain,
                "type_code": leaf[0],
                "subtype_code": leaf[1],
                "type_name": row["article_type_name"] or leaf[0],
                "sections": sections,
                "buzzwords": buzzwords,
                "url_count": int(row["url_count"] or 0),
                "actual_input_count": len(llm_ids) if llm_ids is not None else None,
                "llm_input_url_ids": list(llm_ids or []),
                "_domain_rank": domain_rank[domain],
                "_type_rank": type_rank[leaf],
            }
        )
    groups.sort(key=lambda g: (g["_domain_rank"], g["_type_rank"], g["guide_id"]))
    return groups


def load_classification_rows(conn, ids: list[int]) -> dict[int, dict[str, Any]]:
    if not ids:
        return {}
    rows = conn.execute(
        text(
            "select id, url, normalized_url, title, citation_count, "
            "ai_platform_counts, quoted_texts "
            "from geo_skeleton_url_classification where id = any(:ids)"
        ),
        {"ids": ids},
    ).mappings().all()
    return {int(r["id"]): dict(r) for r in rows}


def load_cached_bodies(
    conn, project_id: int, hashes: list[str]
) -> dict[str, str]:
    if not hashes:
        return {}
    rows = conn.execute(
        text(
            "select url_hash, content from geo_skeleton_url_content "
            "where project_id = :pid and url_hash = any(:hashes)"
        ),
        {"pid": project_id, "hashes": hashes},
    ).all()
    return {str(r[0]): str(r[1] or "") for r in rows}


def build_coverage(conn, run: dict[str, Any], groups: list[dict[str, Any]],
                   evidence_samples: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """复刻生产 _build_coverage 聚合口径（Core SQL 版）。"""
    params = run["params"]
    domain_agg: dict[str, dict[str, Any]] = {}
    leaf_agg: dict[tuple[str, str], dict[str, Any]] = {}

    def domain_entry(domain: str) -> dict[str, Any]:
        return domain_agg.setdefault(
            domain,
            {
                "normalized_domain": domain,
                "site_name": None,
                "candidate_count": 0,
                "fetch_succeeded_count": 0,
                "fetch_failed_count": 0,
                "fetch_error_counts": {},
                "combo_input_count": 0,
                "combo_input_known": True,
                "succeeded_guides": 0,
            },
        )

    rows = conn.execute(
        text(
            "select normalized_domain, site_name, article_type_code, "
            "article_subtype_code, fetch_status, fetch_error, normalized_url "
            "from geo_skeleton_url_classification "
            "where run_id = :rid and is_deleted = false"
        ),
        {"rid": run["id"]},
    ).all()
    unique_urls: set[str] = set()
    for r in rows:
        domain = str(r[0] or "")
        entry = domain_entry(domain)
        entry["candidate_count"] += 1
        if entry["site_name"] is None and r[1]:
            entry["site_name"] = str(r[1])
        fetch_status = str(r[4] or "")
        if fetch_status == "succeeded":
            entry["fetch_succeeded_count"] += 1
        elif fetch_status == "failed":
            reason = str(r[5] or "unknown")
            entry["fetch_error_counts"][reason] = entry["fetch_error_counts"].get(reason, 0) + 1
            entry["fetch_failed_count"] += 1
        if r[2] is not None:
            leaf = (str(r[2]), str(r[3] or ""))
            leaf_entry = leaf_agg.setdefault(
                leaf,
                {
                    "type_code": leaf[0],
                    "subtype_code": leaf[1],
                    "candidate_count": 0,
                    "combo_input_count": 0,
                    "combo_input_known": True,
                    "succeeded_guides": 0,
                },
            )
            leaf_entry["candidate_count"] += 1
        unique_urls.add(str(r[6] or ""))

    group_urls_by_domain: dict[str, set[str]] = {}
    group_urls_by_leaf: dict[tuple[str, str], set[str]] = {}
    for group in groups:
        domain = group["normalized_domain"]
        leaf = (group["type_code"], group["subtype_code"])
        domain_entry(domain)["succeeded_guides"] += 1
        leaf_entry = leaf_agg.setdefault(
            leaf,
            {
                "type_code": leaf[0],
                "subtype_code": leaf[1],
                "candidate_count": 0,
                "combo_input_count": 0,
                "combo_input_known": True,
                "succeeded_guides": 0,
            },
        )
        leaf_entry["succeeded_guides"] += 1
        urls_d = group_urls_by_domain.setdefault(domain, set())
        urls_l = group_urls_by_leaf.setdefault(leaf, set())
        for ref in group["evidence_refs"]:
            sample = evidence_samples.get(ref)
            if sample is not None:
                urls_d.add(str(sample["normalized_url"]))
                urls_l.add(str(sample["normalized_url"]))
        if group["actual_input_count"] is None:
            domain_entry(domain)["combo_input_known"] = False
            leaf_entry["combo_input_known"] = False

    for domain, urls in group_urls_by_domain.items():
        domain_entry(domain)["combo_input_count"] = len(urls)
    for leaf, urls in group_urls_by_leaf.items():
        leaf_agg[leaf]["combo_input_count"] = len(urls)

    for domain in params.get("source_domain_whitelist") or []:
        domain_entry(str(domain))

    sources = []
    for entry in sorted(domain_agg.values(), key=lambda e: e["normalized_domain"]):
        sources.append(
            {
                "normalized_domain": entry["normalized_domain"],
                "site_name": entry["site_name"],
                "candidate_count": entry["candidate_count"],
                "fetch_succeeded_count": entry["fetch_succeeded_count"],
                "fetch_failed_count": entry["fetch_failed_count"],
                "fetch_error_counts": entry["fetch_error_counts"],
                "combo_input_count": (
                    entry["combo_input_count"] if entry["combo_input_known"] else None
                ),
                "succeeded_guides": entry["succeeded_guides"],
            }
        )
    classifications = []
    for entry in sorted(leaf_agg.values(), key=lambda e: (e["type_code"], e["subtype_code"])):
        classifications.append(
            {
                "type_code": entry["type_code"],
                "subtype_code": entry["subtype_code"],
                "candidate_count": entry["candidate_count"],
                "combo_input_count": (
                    entry["combo_input_count"] if entry["combo_input_known"] else None
                ),
                "succeeded_guides": entry["succeeded_guides"],
            }
        )
    return {
        "url_total": int(run["url_total"] or 0),
        "url_fetch_succeeded": int(run["url_fetch_succeeded"] or 0),
        "url_fetch_failed": int(run["url_fetch_failed"] or 0),
        "url_classified": int(run["url_classified"] or 0),
        "url_classification_failed": int(run["url_classification_failed"] or 0),
        "combo_total": int(run["combo_total"] or 0),
        "combo_succeeded": int(run["combo_succeeded"] or 0),
        "combo_skipped": int(run["combo_skipped"] or 0),
        "combo_failed": int(run["combo_failed"] or 0),
        "candidate_unique_url_count": len(unique_urls) if rows else 0,
        "sources": sources,
        "classifications": classifications,
    }


def build_payload(conn, run: dict[str, Any]) -> dict[str, Any]:
    params = run["params"]
    whitelist = [str(d) for d in params.get("source_domain_whitelist") or []]
    groups = load_groups(conn, run["id"], whitelist)

    evidence_samples: dict[str, dict[str, Any]] = {}
    bodies_missing = 0
    for group in groups:
        cls_rows = load_classification_rows(conn, group["llm_input_url_ids"])
        final_urls: list[ComboUrlInput] = []
        normalized_by_url: dict[str, str] = {}
        for url_id in group["llm_input_url_ids"]:
            row = cls_rows.get(int(url_id))
            if row is None:
                continue
            normalized_by_url[row["url"]] = str(row["normalized_url"] or row["url"])
            final_urls.append(
                ComboUrlInput(
                    url=str(row["url"]),
                    title=row["title"],
                    citation_count=int(row["citation_count"] or 0),
                    ai_platform_counts=dict(row["ai_platform_counts"] or {}),
                    quoted_texts=[str(q) for q in row["quoted_texts"] or []],
                )
            )
        hashes = [_url_hash(normalized_by_url[u.url]) for u in final_urls]
        content_by_hash = load_cached_bodies(conn, int(run["project_id"]), hashes)
        bodies = {
            u.url: content_by_hash.get(_url_hash(normalized_by_url[u.url]), "")
            for u in final_urls
        }
        bodies_missing += sum(1 for v in bodies.values() if not v)

        article_type = get_skeleton_article_type(group["type_code"])
        if article_type is None:
            raise SystemExit(f"未知一级分类 code: {group['type_code']}")
        combo = ComboInput(
            normalized_domain=group["normalized_domain"],
            site_name=group["site_name"],
            article_type=article_type,
            urls=final_urls,
            article_subtype_code=group["subtype_code"],
        )
        evidence = build_combo_analysis_evidence(
            combo=combo,
            final_urls=final_urls,
            bodies=bodies,
            normalized_by_url=normalized_by_url,
        )
        refs: list[str] = []
        for sample in evidence.get("samples") or []:
            key = _sample_key(sample["normalized_url"], sample["body_sha256"])
            existing = evidence_samples.get(key)
            if existing is None:
                evidence_samples[key] = sample
            elif existing.get("body_sha256") != sample.get("body_sha256"):
                key = f"{key}-{len(evidence_samples)}"
                evidence_samples[key] = sample
            refs.append(key)
        group["evidence_refs"] = refs

    for group in groups:
        group.pop("llm_input_url_ids", None)
        group.pop("_domain_rank", None)
        group.pop("_type_rank", None)

    coverage = build_coverage(conn, run, groups, evidence_samples)
    payload = {
        "schema_version": 1,
        "run_context": {
            "run_id": int(run["id"]),
            "project_id": int(run["project_id"]),
            "project_name": run["project_name"],
            "window_start": _iso(run["window_start"]),
            "window_end": _iso(run["window_end"]),
            "source_domain_whitelist": whitelist,
            "run_analysis_version": int(params.get("run_analysis_version") or 0),
        },
        "article_types": list(params.get("article_types") or []),
        "coverage": coverage,
        "groups": groups,
        "evidence_samples": evidence_samples,
        "evidence_selection": {
            "total": len(evidence_samples),
            "included": 0,
            "omitted": 0,
            "note": None,
        },
    }
    return payload, bodies_missing


def _url_hash(normalized_url: str) -> str:
    return hashlib.sha256(normalized_url.encode("utf-8")).hexdigest()


def _render(payload: Any) -> tuple[str, str]:
    return (
        build_skeleton_run_analysis_system_prompt(),
        build_skeleton_run_analysis_user_prompt(payload),
    )


def build_llm(run_id: int, project_id: int) -> GenerateLlm:
    try:
        config = get_settings()
    except Exception as exc:  # noqa: BLE001
        raise SystemExit(f"项目配置无效：{exc}") from exc
    settings = SimpleNamespace(
        GEO_GENERATE_LLM_BASE_URL=config.GEO_GENERATE_LLM_BASE_URL,
        GEO_GENERATE_LLM_API_KEY=config.GEO_GENERATE_LLM_API_KEY,
        GEO_GENERATE_LLM_MODEL=config.GEO_GENERATE_LLM_MODEL,
        GEO_GENERATE_LLM_TIMEOUT_SECONDS=config.GEO_GENERATE_LLM_TIMEOUT_SECONDS,
    )
    context = LLMCallContext.new(
        source=LLMFailureSource.GEO_GENERATE_SKELETON_RUN_ANALYSIS,
        operation="synthesize_run_analysis_probe",
        biz_type="skeleton_analysis_run",
        biz_id=str(run_id),
        project_id=project_id,
        run_id=run_id,
    )
    return GenerateLlm.from_settings(settings, failure_context=context, failure_sink=None)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--run-id", type=int, required=True, help="目标 skeleton run id")
    parser.add_argument("--db-url", default=None, help="数据库连接串（默认 DB_URL / DATABASE_URL）")
    parser.add_argument("--max-chars", type=int, default=DEFAULT_MAX_PROMPT_CHARS,
                        help=f"system+user 字符预算（默认 {DEFAULT_MAX_PROMPT_CHARS}）")
    parser.add_argument("--max-attempts", type=int, default=3, help="LLM 请求预算（默认 3）")
    parser.add_argument("--out", default=None, help=f"输出根目录（默认 {OUT_ROOT}）")
    parser.add_argument("--dry-run", action="store_true", help="只渲染 prompt 与拟合输入，不调用 LLM")
    args = parser.parse_args()

    engine = create_engine(_resolve_db_url(args))
    with engine.connect() as conn:
        run = load_run(conn, args.run_id)
        payload, bodies_missing = build_payload(conn, run)

    LOGGER.info(
        "payload：组 %d、证据 %d 份、缺正文 URL %d 个",
        len(payload["groups"]), len(payload["evidence_samples"]), bodies_missing,
    )

    fitted = fit_run_analysis_input(payload, max_prompt_chars=args.max_chars, render=_render)
    system_prompt, user_prompt = _render(fitted)
    LOGGER.info(
        "拟合完成：system %d 字符 + user %d 字符，证据 included=%s omitted=%s",
        len(system_prompt), len(user_prompt),
        fitted["evidence_selection"].get("included"),
        fitted["evidence_selection"].get("omitted"),
    )

    out_dir = _next_versioned_dir(pathlib.Path(args.out) if args.out else OUT_ROOT)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "prompts.txt").write_text(
        "===== SYSTEM =====\n" + system_prompt + "\n\n===== USER =====\n" + user_prompt + "\n",
        encoding="utf-8",
    )
    (out_dir / "input_payload.json").write_text(
        json.dumps(fitted, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    if args.dry_run:
        LOGGER.info("dry-run：不调用 LLM，输出目录 %s", out_dir)
        return

    llm = build_llm(int(run["id"]), int(run["project_id"]))
    started = time.monotonic()
    try:
        reason = asyncio.run(
            synthesize_run_analysis(
                input_payload=fitted, llm=llm, max_attempts=args.max_attempts
            )
        )
    except GenerateLlmError as exc:
        # failure_sink=None 时详情被吞，这里自行输出 code + message
        raise SystemExit(f"LLM 调用失败 code={exc.code} message={exc}") from exc
    except Exception as exc:  # noqa: BLE001 — 预算耗尽等业务异常统一带原因退出
        raise SystemExit(f"整体分析失败：{type(exc).__name__}: {exc}") from exc
    elapsed = time.monotonic() - started

    (out_dir / "analysis_reason.md").write_text(reason + "\n", encoding="utf-8")
    meta = {
        "run_id": int(run["id"]),
        "project_id": int(run["project_id"]),
        "project_name": run["project_name"],
        "window": [str(run["window_start"]), str(run["window_end"])],
        "model": llm.model_name if hasattr(llm, "model_name") else None,
        "max_prompt_chars": args.max_chars,
        "max_attempts": args.max_attempts,
        "system_chars": len(system_prompt),
        "user_chars": len(user_prompt),
        "reason_chars": len(reason),
        "evidence": fitted["evidence_selection"],
        "bodies_from_current_cache_missing": bodies_missing,
        "caveats": [
            "历史 run（run_analysis_version=0）：证据为现场重建，正文取当前缓存，"
            "可能被后续 run 覆盖，不等价于当初冻结正文",
            "本脚本只读业务库、不写 run.analysis_reason、不推送中台",
        ],
        "elapsed_seconds": round(elapsed, 1),
        "finished_at": datetime.now(timezone.utc).isoformat(),
    }
    (out_dir / "meta.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"\n===== run {run['id']} 整体分析理由（{len(reason)} 字符，{elapsed:.1f}s）=====\n")
    print(reason)
    print(f"\n输出目录：{out_dir}")


if __name__ == "__main__":
    main()
