#!/usr/bin/env python3
"""骨架合成效果探查脚本（只读库取样本，本地跑真实抓取 + 单阶段合成，不写库）。

复用生产骨架分析 Stage C 执行链路（combo_execution._analyze_combo_async）：
选 N → 两级抓取（httpx + Playwright）→ 上下文预算淘汰 → synthesize_combo
单阶段 Markdown 骨架合成。与线上差异仅两点：
  1) 样本来自指定 run 的 URL 分类行（geo_skeleton_url_classification），
     而非新建 skeleton run；
  2) 结果只输出本地文件与终端，不落库、不调 broker / Worker。

用法（必须在 backend/.venv 下运行，需 APP_TIMEZONE=UTC）：
  APP_TIMEZONE=UTC GEO_PROBE_DB_URL=postgresql://<user>:<password>@<host>:5432/<db> \
      .venv/bin/python scripts/skeleton_combo_probe.py \
      [--run 15] [--limit 20] [--concurrency 3] \
      [--combo tw.trip.com:form_howto] [--combo tw.trip.com:form_review] \
      [--combo m.ctrip.com:form_howto]

默认组合：trip 攻略类、trip 评测体验类、携程攻略类。
连接串通过环境变量 GEO_PROBE_DB_URL 或 --db 传入，禁止写入仓库。
"""

from __future__ import annotations

import argparse
import csv
import os
import sys
from dataclasses import dataclass
from pathlib import Path

# 允许从仓库根目录直接执行脚本
BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

import psycopg2  # noqa: E402

from app.core.config import get_settings  # noqa: E402
from app.core.llm_failure_log import (  # noqa: E402
    LLMCallContext,
    LLMFailureSource,
)
from app.geo_generate.article_types import get_skeleton_article_type  # noqa: E402
from app.geo_generate.clients.chromium_process_runtime import (  # noqa: E402
    get_process_playwright_runtime,
    run_on_process_loop,
)
from app.geo_generate.services.llm import GenerateLlm  # noqa: E402
from app.geo_generate.services.skeleton.combo_execution import (  # noqa: E402
    _DEFAULT_FETCH_CONCURRENCY,
    _DEFAULT_FETCH_TIMEOUT,
    _DEFAULT_MAX_BYTES,
    _DEFAULT_MAX_CHARS,
    _DEFAULT_MAX_PROMPT_CHARS,
    _DEFAULT_SELECT_K,
    _analyze_combo_async,
)
from app.geo_generate.services.skeleton.combo_types import (  # noqa: E402
    ComboInput,
    ComboUrlInput,
)


@dataclass(frozen=True, slots=True)
class ComboSpec:
    """一个测试组合：域名 + 文章类型码。"""

    normalized_domain: str
    article_type_code: str

    @property
    def key(self) -> str:
        return f"{self.normalized_domain}:{self.article_type_code}"

    @classmethod
    def parse(cls, raw: str) -> "ComboSpec":
        domain, _, code = raw.partition(":")
        domain = domain.strip()
        code = code.strip()
        if not domain or not code:
            raise argparse.ArgumentTypeError(f"组合格式应为 域名:文章类型码，收到 {raw!r}")
        return cls(normalized_domain=domain, article_type_code=code)


DEFAULT_COMBOS = (
    ComboSpec("tw.trip.com", "form_howto"),      # trip 攻略类
    ComboSpec("tw.trip.com", "form_review"),     # trip 评测体验类
    ComboSpec("m.ctrip.com", "form_howto"),      # 携程攻略类
)


def _redact_db_url(url: str) -> str:
    """打印/日志时抹掉连接串中的密码，避免凭证进入终端输出。"""
    scheme, _, rest = url.partition("://")
    if "@" not in rest:
        return url
    creds, _, host = rest.rpartition("@")
    user, _, _ = creds.partition(":")
    return f"{scheme}://{user}:***@{host}"


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="骨架合成效果探查：读库取样本，跑真实抓取与单阶段合成，只输出本地文件。"
    )
    parser.add_argument("--db", default=os.environ.get("GEO_PROBE_DB_URL"),
                        help="数据库连接串；缺省取环境变量 GEO_PROBE_DB_URL，两者都没有则报错")
    parser.add_argument("--run", type=int, default=15, help="取样的骨架分析 run_id")
    parser.add_argument("--limit", type=int, default=_DEFAULT_SELECT_K,
                        help="每个组合最多取多少个 URL（对齐快照 select_k）")
    parser.add_argument("--concurrency", type=int, default=_DEFAULT_FETCH_CONCURRENCY,
                        help="组合内并发抓取上限")
    parser.add_argument("--out", type=Path, default=Path("../.tmp/skeleton_probe"),
                        help="输出目录（默认为 /tmp/skeleton_probe）")
    parser.add_argument("--combo", dest="combos", action="append", type=ComboSpec.parse,
                        metavar="域名:文章类型码",
                        help="可重复指定要测试的组合；缺省为 trip 攻略/评测 + 携程攻略")
    return parser.parse_args(argv)


def load_run_params(conn, run_id: int) -> dict:
    """读取 run 快照参数（fetch 超时/上限/select_k 等），与生产执行一致。"""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT params FROM geo_skeleton_analysis_run WHERE id = %s", (run_id,)
        )
        row = cur.fetchone()
        if row is None or row[0] is None:
            print(f"[警告] run_id={run_id} 无 params，使用默认执行参数")
            return {}
        return dict(row[0])


def load_combo_samples(conn, run_id: int, spec: ComboSpec, limit: int) -> list[dict]:
    """按 production 排序取该域 × 类型的分类行（citation_count 降序）。"""
    sql = """
        SELECT url, normalized_url, site_name, title, citation_count,
               ai_platform_counts, quoted_texts
        FROM geo_skeleton_url_classification
        WHERE run_id = %s AND normalized_domain = %s AND article_type_code = %s
        ORDER BY citation_count DESC, url ASC
        LIMIT %s
    """
    with conn.cursor() as cur:
        cur.execute(sql, (run_id, spec.normalized_domain, spec.article_type_code, limit))
        rows = cur.fetchall()
    samples = []
    for url, normalized_url, site_name, title, citation_count, platforms, quoted in rows:
        samples.append(
            {
                "url": url,
                "normalized_url": normalized_url,
                "site_name": site_name,
                "title": title,
                "citation_count": int(citation_count or 0),
                "ai_platform_counts": dict(platforms or {}),
                "quoted_texts": list(quoted or []),
            }
        )
    return samples


def build_combo(spec: ComboSpec, samples: list[dict]) -> ComboInput:
    article_type = get_skeleton_article_type(spec.article_type_code)
    if article_type is None:
        raise ValueError(f"未知文章类型码: {spec.article_type_code}")
    urls = [
        ComboUrlInput(
            url=item["url"],
            title=item.get("title"),
            citation_count=int(item.get("citation_count") or 0),
            ai_platform_counts=dict(item.get("ai_platform_counts") or {}),
            quoted_texts=list(item.get("quoted_texts") or []),
        )
        for item in samples
    ]
    return ComboInput(
        normalized_domain=spec.normalized_domain,
        site_name=samples[0].get("site_name") or spec.normalized_domain,
        article_type=article_type,
        urls=urls,
    )


def run_combo(cfg, spec: ComboSpec, samples: list[dict], run_id: int,
              params: dict, limit: int, concurrency: int) -> dict:
    """跑一个组合：复用生产 Stage C 逻辑，返回结果摘要与 Markdown。"""
    # snapshot 结构对齐 combo 快照（含 normalized_url，供抓取台账映射与选择排序）
    snapshot = {"urls": samples}
    combo = build_combo(spec, samples)

    llm = GenerateLlm.from_settings(
        cfg,
        failure_context=LLMCallContext.new(
            source=LLMFailureSource.GEO_GENERATE_SKELETON_SYNTHESIZE,
            operation="skeleton_combo_probe",
            biz_type="skeleton_analysis_run",
            biz_id=str(run_id),
            run_id=run_id,
        ),
        failure_sink=None,  # 探查脚本不写 LLM 失败日志
    )
    runtime = get_process_playwright_runtime(cfg)
    select_k = int(params.get("select_k", limit) or _DEFAULT_SELECT_K)
    if select_k < 1:
        select_k = _DEFAULT_SELECT_K
    fetch_timeout = float(params.get("fetch_timeout_seconds", _DEFAULT_FETCH_TIMEOUT))
    max_bytes = int(params.get("fetch_max_bytes", _DEFAULT_MAX_BYTES))
    max_chars = int(params.get("fetch_max_chars", _DEFAULT_MAX_CHARS))
    max_attempts = int(getattr(cfg, "GEO_GENERATE_LLM_MAX_ATTEMPTS", 3))

    result, outcomes, llm_hashes = run_on_process_loop(
        _analyze_combo_async(
            snapshot=snapshot,
            combo=combo,
            llm=llm,
            runtime=runtime,
            fetcher_factory=None,  # 生产默认 TieredUrlFetcher（httpx + Playwright）
            fetch_timeout=fetch_timeout,
            max_bytes=max_bytes,
            max_chars=max_chars,
            run_id=run_id,
            select_k=select_k,
            max_attempts=max_attempts,
            max_prompt_chars=_DEFAULT_MAX_PROMPT_CHARS,
            fetch_concurrency=max(1, concurrency),
        )
    )
    summary = result.fetch_summary
    final_urls = [
        item["url"] for item in samples
        if _url_sha256(item["normalized_url"]) in llm_hashes
    ] if result.status == "succeeded" else []
    # 分类行 url → 引用次数映射，供 fetch CSV 标注
    citation_count_by_url = {
        item["url"]: int(item.get("citation_count") or 0) for item in samples
    }
    return {
        "key": spec.key,
        "status": result.status,
        "skip_reason": result.skip_reason,
        "url_total": len(combo.urls),
        "fetch_total": summary.total,
        "fetch_succeeded": summary.succeeded,
        "fetch_skipped": summary.skipped,
        "method_counts": dict(summary.method_counts),
        "final_url_count": len(final_urls),
        "model": llm.model,
        "markdown": result.markdown,
        "fetch_outcomes": outcomes,
        "citation_count_by_url": citation_count_by_url,
    }


def _url_sha256(normalized_url: str) -> str:
    import hashlib
    return hashlib.sha256(normalized_url.encode("utf-8")).hexdigest()


def write_outputs(out_dir: Path, results: list[dict]) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    summary_path = out_dir / "summary.tsv"
    with open(summary_path, "w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f, delimiter="\t")
        writer.writerow(
            ["combo", "status", "skip_reason", "url_total", "fetch_total",
             "fetch_succeeded", "fetch_skipped", "final_url_count", "model"]
        )
        for r in results:
            writer.writerow(
                [r["key"], r["status"], r["skip_reason"] or "", r["url_total"],
                 r["fetch_total"], r["fetch_succeeded"], r["fetch_skipped"],
                 r["final_url_count"], r["model"]]
            )
    # 运行时实际抓取的 URL 台账：每个组合一个 CSV，附引用次数
    fetch_dir = out_dir / "fetch"
    fetch_dir.mkdir(parents=True, exist_ok=True)
    for r in results:
        outcomes = r.get("fetch_outcomes") or []
        citation_map = r.get("citation_count_by_url") or {}
        fetch_path = fetch_dir / f"{r['key'].replace(':', '_')}.csv"
        with open(fetch_path, "w", encoding="utf-8", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(
                ["url", "citation_count", "ok", "method", "primary_error", "fallback_error"]
            )
            for outcome in outcomes:
                writer.writerow(
                    [outcome.url, citation_map.get(outcome.url, 0), int(outcome.ok),
                     outcome.method or "",
                     outcome.primary_error or "", outcome.fallback_error or ""]
                )
        r["fetch_log_path"] = str(fetch_path)
    for r in results:
        if r["markdown"]:
            md_path = out_dir / f"{r['key'].replace(':', '_')}.md"
            with open(md_path, "w", encoding="utf-8") as f:
                f.write(r["markdown"])
            r["output_path"] = str(md_path)
    print(f"\n[完成] 摘要: {summary_path}  抓取台账目录: {fetch_dir}")


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv or sys.argv[1:])
    if not args.db:
        print("[错误] 未提供 --db，也未设置环境变量 GEO_PROBE_DB_URL", file=sys.stderr)
        return 2
    cfg = get_settings()
    combos = args.combos or list(DEFAULT_COMBOS)

    print(f"[信息] db={_redact_db_url(args.db)} run_id={args.run} limit={args.limit} "
          f"concurrency={args.concurrency}")
    print(f"[信息] 测试组合: {[c.key for c in combos]}")

    conn = psycopg2.connect(args.db)
    try:
        params = load_run_params(conn, args.run)
        results = []
        for spec in combos:
            samples = load_combo_samples(conn, args.run, spec, args.limit)
            print(f"\n[信息] {spec.key}: 分类样本 {len(samples)} 条")
            if not samples:
                print(f"[跳过] {spec.key} 在 run {args.run} 无分类样本")
                results.append({
                    "key": spec.key, "status": "no_samples", "skip_reason": "无分类样本",
                    "url_total": 0, "fetch_total": 0, "fetch_succeeded": 0,
                    "fetch_skipped": 0, "final_url_count": 0, "model": "",
                    "markdown": None,
                })
                continue
            try:
                outcome = run_combo(
                    cfg, spec, samples, args.run, params,
                    limit=args.limit, concurrency=args.concurrency,
                )
            except Exception as exc:
                print(f"[失败] {spec.key}: {type(exc).__name__}: {exc}")
                results.append({
                    "key": spec.key, "status": "failed", "skip_reason": str(exc)[:200],
                    "url_total": len(samples), "fetch_total": 0, "fetch_succeeded": 0,
                    "fetch_skipped": 0, "final_url_count": 0, "model": "",
                    "markdown": None,
                })
                continue
            results.append(outcome)
            print(f"  -> status={outcome['status']} skip_reason={outcome['skip_reason']} "
                  f"抓取成功={outcome['fetch_succeeded']}/{outcome['fetch_total']} "
                  f"最终URL={outcome['final_url_count']} model={outcome['model']}")
            if outcome["markdown"]:
                print(f"  -> 骨架长度 {len(outcome['markdown'])} 字符，头部:\n"
                      f"{outcome['markdown'][:400]}\n...")

        write_outputs(args.out, results)
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
