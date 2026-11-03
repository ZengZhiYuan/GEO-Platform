"""run 级整体分析输入：证据冻结纯函数、批量聚合加载与上下文预算拟合。

覆盖 SPEC §5.4（冻结实际组合输入证据）、§5.1-5.3（范围/覆盖/全部骨架）、
§6（预算拟合顺序与去重复用）。
"""

from __future__ import annotations

import hashlib
from datetime import datetime

import pytest

from app.geo_generate.article_types import get_skeleton_article_type
from app.geo_generate.models import SkeletonAnalysisRun, SkeletonArticleGuide, SkeletonTask
from app.geo_generate.services.skeleton.combo_types import (
    ComboInput,
    ComboUrlInput,
)
from app.geo_generate.services.skeleton.run_analysis_input import (
    RUN_ANALYSIS_EVIDENCE_SCHEMA_VERSION,
    RunAnalysisInputError,
    build_combo_analysis_evidence,
    fit_run_analysis_input,
    load_run_analysis_input,
)
from tests.geo_generate.skeleton.conftest import _seed_run

DOMAIN = "example.com"
NOW = datetime(2026, 8, 13, 10, 0, 0)


def _url(url: str, *, citation_count: int = 1, quotes: list[str] | None = None,
         content: str | None = None) -> ComboUrlInput:
    return ComboUrlInput(
        url=url,
        title=f"标题-{url}",
        citation_count=citation_count,
        ai_platform_counts={"deepseek": 1},
        quoted_texts=quotes if quotes is not None else [f"引文-{url}"],
        content=content if content is not None else f"{url} 的正文内容。",
    )


def _combo(urls: list[ComboUrlInput], *, domain: str = DOMAIN) -> ComboInput:
    article_type = get_skeleton_article_type("form_howto")
    assert article_type is not None
    return ComboInput(
        normalized_domain=domain,
        site_name=f"站点-{domain}",
        article_type=article_type,
        urls=urls,
        article_subtype_code="guide_single_day",
    )


def _bodies(urls: list[ComboUrlInput]) -> dict[str, str]:
    return {u.url: u.content or "" for u in urls}


def _normalized(urls: list[ComboUrlInput]) -> dict[str, str]:
    return {u.url: u.url for u in urls}


# ---------------------------------------------------------------------------
# build_combo_analysis_evidence：纯函数证据冻结
# ---------------------------------------------------------------------------


def test_evidence_contains_only_final_urls():
    """落选 / 预算淘汰 URL 不进证据集合：samples 只含实际 final_urls。"""
    urls = [_url(f"https://{DOMAIN}/{c}") for c in "abc"]
    combo = _combo(urls)
    final_urls = urls[:2]
    evidence = build_combo_analysis_evidence(
        combo=combo,
        final_urls=final_urls,
        bodies=_bodies(final_urls),
        normalized_by_url=_normalized(urls),
    )
    assert evidence["schema_version"] == RUN_ANALYSIS_EVIDENCE_SCHEMA_VERSION
    sample_urls = {s["url"] for s in evidence["samples"]}
    assert sample_urls == {u.url for u in final_urls}


def test_evidence_survives_cache_overwrite():
    """证据只来自入参正文：同 URL 不同 body 产出不同 body_sha256。"""
    urls = [_url(f"https://{DOMAIN}/a")]
    combo = _combo(urls)
    first = build_combo_analysis_evidence(
        combo=combo, final_urls=urls,
        bodies={urls[0].url: "第一版正文"},
        normalized_by_url=_normalized(urls),
    )
    second = build_combo_analysis_evidence(
        combo=combo, final_urls=urls,
        bodies={urls[0].url: "第二版正文完全不同"},
        normalized_by_url=_normalized(urls),
    )
    assert first["samples"][0]["body_sha256"] != second["samples"][0]["body_sha256"]
    assert first["samples"][0]["body_chars"] == len("第一版正文")


def test_evidence_does_not_depend_on_classification_id_lookup():
    """证据来源不依赖分类行主键反查：纯函数无 db 依赖，直接由入参构造。"""
    import inspect

    sig = inspect.signature(build_combo_analysis_evidence)
    assert "db" not in sig.parameters
    urls = [_url(f"https://{DOMAIN}/a")]
    evidence = build_combo_analysis_evidence(
        combo=_combo(urls), final_urls=urls,
        bodies=_bodies(urls), normalized_by_url=_normalized(urls),
    )
    sample = evidence["samples"][0]
    assert sample["normalized_url"] == urls[0].url
    assert sample["citation_count"] == urls[0].citation_count
    assert sample["ai_platform_counts"] == urls[0].ai_platform_counts


def test_evidence_excerpt_merges_overlapping_ranges():
    """短正文时 head/引文/tail 区间重叠：合并为单条摘录，text 按原文拼接。"""
    body = "短正文全部内容"
    urls = [_url(f"https://{DOMAIN}/a", quotes=["短正文"])]
    evidence = build_combo_analysis_evidence(
        combo=_combo(urls), final_urls=urls,
        bodies={urls[0].url: body}, normalized_by_url=_normalized(urls),
    )
    excerpts = evidence["samples"][0]["body_excerpts"]
    assert len(excerpts) == 1
    assert excerpts[0]["start"] == 0
    assert excerpts[0]["end"] == len(body)
    assert excerpts[0]["text"] == body
    assert excerpts[0]["truncated"] is False


def test_evidence_marks_quote_miss():
    """引文未在正文命中：明确标记，不为该引文补造上下文区间。"""
    urls = [_url(f"https://{DOMAIN}/a", quotes=["正文里没有这句话"])]
    evidence = build_combo_analysis_evidence(
        combo=_combo(urls), final_urls=urls,
        bodies={urls[0].url: "完全无关的正文内容，不含该引文。"},
        normalized_by_url=_normalized(urls),
    )
    sample = evidence["samples"][0]
    assert sample["quote_match_missed"] is True


def test_evidence_no_markdown_headings_empty():
    """正文无可识别 Markdown 标题行时 heading_lines 为空，不推造章节。"""
    urls = [_url(f"https://{DOMAIN}/a")]
    evidence = build_combo_analysis_evidence(
        combo=_combo(urls), final_urls=urls,
        bodies={urls[0].url: "普通段落文本，没有任何标题。\n第二段。"},
        normalized_by_url=_normalized(urls),
    )
    assert evidence["samples"][0]["heading_lines"] == []


def test_evidence_skips_empty_body_urls():
    """正文为空的 final URL 不进证据（落选语义同缓存缺失）。"""
    with_body = _url(f"https://{DOMAIN}/a", content="有正文")
    empty_body = _url(f"https://{DOMAIN}/b", content="")
    none_body = _url(f"https://{DOMAIN}/c", content=None)
    final_urls = [with_body, empty_body, none_body]
    evidence = build_combo_analysis_evidence(
        combo=_combo(final_urls), final_urls=final_urls,
        bodies={"https://example.com/a": "有正文"},
        normalized_by_url=_normalized(final_urls),
    )
    assert [s["url"] for s in evidence["samples"]] == ["https://example.com/a"]


def test_evidence_limits():
    """每篇证据上限：引文≤3 且每段≤400、标题≤12 且每行≤120、摘录总长≤2400。"""
    quotes = [f"第{i}段引文" + "长" * 500 for i in range(6)]
    headings = "\n".join(f"## 标题行{i}" + "尾" * 130 for i in range(20))
    body = "开头" * 500 + headings + "结尾" * 500 + "".join(quotes)
    urls = [_url(f"https://{DOMAIN}/a", quotes=quotes)]
    evidence = build_combo_analysis_evidence(
        combo=_combo(urls), final_urls=urls,
        bodies={urls[0].url: body}, normalized_by_url=_normalized(urls),
    )
    sample = evidence["samples"][0]
    assert len(sample["quoted_texts"]) == 3
    for quote in sample["quoted_texts"]:
        assert len(quote["text"]) <= 400
    assert len(sample["heading_lines"]) == 12
    for line in sample["heading_lines"]:
        assert len(line) <= 120
    total = sum(len(e["text"]) for e in sample["body_excerpts"])
    assert total <= 2400
    assert all(len(quote["text"]) <= 400 for quote in sample["quoted_texts"])
    # 被截断的段与行有明确标记
    assert any(quote["truncated"] for quote in sample["quoted_texts"])
    assert any(len(line) == 120 for line in sample["heading_lines"])


def test_evidence_quote_context_window_captured():
    """命中引文：摘录包含引文命中位置附近的上下文区间。"""
    filler = "前" * 900
    quote = "这句是命中引文"
    tail = "后" * 900
    body = filler + quote + tail
    urls = [_url(f"https://{DOMAIN}/a", quotes=[quote])]
    evidence = build_combo_analysis_evidence(
        combo=_combo(urls), final_urls=urls,
        bodies={urls[0].url: body}, normalized_by_url=_normalized(urls),
    )
    sample = evidence["samples"][0]
    joined = "".join(e["text"] for e in sample["body_excerpts"])
    assert quote in joined
    assert sample["quote_match_missed"] is False


# ---------------------------------------------------------------------------
# load_run_analysis_input：批量聚合
# ---------------------------------------------------------------------------


def _seed_success_guide(
    db,
    *,
    run: SkeletonAnalysisRun,
    task: SkeletonTask,
    evidence: dict | None = None,
    llm_input_url_ids: list[int] | None = None,
) -> SkeletonArticleGuide:
    row = SkeletonArticleGuide(
        skeleton_task_id=task.id,
        run_id=run.id,
        tenant_id=run.tenant_id,
        article_type_code=task.article_type_code or "form_howto",
        article_subtype_code=task.article_subtype_code or "",
        status="succeeded",
        url_count=3,
        guide_json={
            "schema_version": 6,
            "sections": f"## {task.normalized_domain} 大纲\n要点：结论先行。",
            "buzzwords": [f"网感词-{task.normalized_domain}"],
            "maxDestinationCount": 0,
            "perspective": "third",
            "emotion": "low",
            "emoji": "none",
        },
        llm_input_url_ids=llm_input_url_ids,
        analysis_evidence=evidence,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def _seed_combo_task_row(
    db, run: SkeletonAnalysisRun, *, domain: str, type_code: str = "form_howto",
    subtype: str = "guide_single_day", status: str = "succeeded",
) -> SkeletonTask:
    task = SkeletonTask(
        run_id=run.id,
        tenant_id=run.tenant_id,
        kind="combo",
        normalized_domain=domain,
        site_name=f"站点-{domain}",
        article_type_code=type_code,
        article_subtype_code=subtype,
        article_type_name=f"类型-{type_code}",
        input_snapshot={"urls": []},
        status=status,
    )
    db.add(task)
    db.commit()
    db.refresh(task)
    return task


def _sample(url: str, *, body: str = "正文") -> dict:
    return {
        "url": url,
        "normalized_url": url,
        "title": f"标题-{url}",
        "citation_count": 1,
        "ai_platform_counts": {"deepseek": 1},
        "body_chars": len(body),
        "body_sha256": hashlib.sha256(body.encode("utf-8")).hexdigest(),
        "quoted_texts": [{"text": "引文", "truncated": False}],
        "heading_lines": ["## 标题"],
        "body_excerpts": [{"start": 0, "end": len(body), "text": body, "truncated": False}],
        "quote_match_missed": False,
    }


def _evidence(samples: list[dict]) -> dict:
    return {"schema_version": RUN_ANALYSIS_EVIDENCE_SCHEMA_VERSION, "samples": samples}


def _classification_row(db, run: SkeletonAnalysisRun, url: str, *,
                        domain: str, type_code: str = "form_howto",
                        fetch_status: str = "succeeded", fetch_error: str | None = None) -> None:
    from app.geo_generate.repositories import skeleton as skeleton_repo

    skeleton_repo.bulk_insert_classifications(
        db,
        [
            {
                "run_id": run.id,
                "project_id": run.project_id,
                "tenant_id": run.tenant_id,
                "normalized_domain": domain,
                "site_name": f"站点-{domain}",
                "url": url,
                "normalized_url": url,
                "url_hash": hashlib.sha256(url.encode("utf-8")).hexdigest(),
                "title": f"标题-{url}",
                "article_type_code": type_code if fetch_status == "succeeded" else None,
                "citation_count": 1,
                "quoted_texts": [f"引文-{url}"],
                "classification_prompt_version": 3,
                "fetch_status": fetch_status,
                "fetch_method": "trafilatura" if fetch_status == "succeeded" else None,
                "fetch_error": fetch_error,
            }
        ],
    )
    db.commit()


@pytest.mark.parametrize("version", [4, 5, 6, 7, 8, 9])
def test_load_input_accepts_all_supported_guide_versions(db, version):
    run = _seed_run(
        db, status="succeeded", params={"run_analysis_version": 1},
        combo_total=1, combo_succeeded=1,
    )
    task = _seed_combo_task_row(db, run, domain=DOMAIN)
    row = _seed_success_guide(
        db, run=run, task=task, evidence=_evidence([_sample(f"https://{DOMAIN}/a")]),
    )
    row.guide_json = {**row.guide_json, "schema_version": version}
    if version == 7:
        row.guide_json = {**row.guide_json, "title": "阅读场景与核心体验结合。"}
    if version in (8, 9):
        row.guide_json = {
            **row.guide_json,
            "title": "阅读场景与核心体验结合。",
            "wordCountLevel": 5,
        }
    db.commit()
    payload = load_run_analysis_input(db, run_id=run.id)
    assert [group["guide_id"] for group in payload["groups"]] == [row.id]
    fitted = fit_run_analysis_input(payload, max_prompt_chars=100_000, render=_fake_render)
    assert len(fitted["groups"]) == 1


def test_load_input_groups_full_v5_outline(db, session_factory=None):
    """groups 携带完整 v5 sections/buzzwords 与 guide/task 身份、样本计数。"""
    run = _seed_run(
        db, status="succeeded", params={"run_analysis_version": 1},
        combo_total=1, combo_succeeded=1,
    )
    task = _seed_combo_task_row(db, run, domain=DOMAIN)
    evidence = _evidence([_sample(f"https://{DOMAIN}/a")])
    _seed_success_guide(db, run=run, task=task, evidence=evidence, llm_input_url_ids=[11, 22])

    payload = load_run_analysis_input(db, run_id=run.id)
    assert len(payload["groups"]) == 1
    group = payload["groups"][0]
    assert group["guide_id"] > 0
    assert group["task_id"] == task.id
    assert group["normalized_domain"] == DOMAIN
    assert group["site_name"] == f"站点-{DOMAIN}"
    assert group["type_code"] == "form_howto"
    assert group["subtype_code"] == "guide_single_day"
    assert group["sections"].startswith("## ")
    assert group["buzzwords"] == [f"网感词-{DOMAIN}"]
    assert group["url_count"] == 3
    assert group["actual_input_count"] == 2
    assert group["evidence_refs"]


def test_load_input_keeps_failed_sources(db):
    """抓取失败信源出现在覆盖说明：候选、失败原因分布不被吞掉。"""
    run = _seed_run(
        db, status="partial_success",
        params={"run_analysis_version": 1},
        url_total=2, url_fetch_succeeded=1, url_fetch_failed=1,
        url_classified=1, combo_total=2, combo_succeeded=1, combo_failed=1,
    )
    task = _seed_combo_task_row(db, run, domain=DOMAIN)
    _seed_success_guide(db, run=run, task=task, evidence=_evidence([_sample("https://example.com/a")]))
    _classification_row(db, run, "https://example.com/a", domain=DOMAIN)
    _classification_row(
        db, run, "https://bad.example/x", domain="bad.example",
        fetch_status="failed", fetch_error="http_403",
    )

    payload = load_run_analysis_input(db, run_id=run.id)
    source_by_domain = {s["normalized_domain"]: s for s in payload["coverage"]["sources"]}
    assert source_by_domain[DOMAIN]["candidate_count"] == 1
    assert source_by_domain["bad.example"]["fetch_failed_count"] == 1
    assert source_by_domain["bad.example"]["succeeded_guides"] == 0


def test_load_input_unknown_counts_not_zero(db):
    """未知实际输入数（llm_input_url_ids 为 NULL）标记 None，不冒充 0。"""
    run = _seed_run(
        db, status="succeeded", params={"run_analysis_version": 1},
        combo_total=1, combo_succeeded=1,
    )
    task = _seed_combo_task_row(db, run, domain=DOMAIN)
    _seed_success_guide(
        db, run=run, task=task,
        evidence=_evidence([_sample(f"https://{DOMAIN}/a")]),
        llm_input_url_ids=None,
    )
    payload = load_run_analysis_input(db, run_id=run.id)
    assert payload["groups"][0]["actual_input_count"] is None


def test_load_input_rejects_cross_run_references(db):
    """跨 run 的 guide / 分类不进入本 run 输入。"""
    run = _seed_run(
        db, status="succeeded", params={"run_analysis_version": 1},
        combo_total=1, combo_succeeded=1,
    )
    other = _seed_run(
        db, project_id=2, tenant_id=8, status="succeeded",
        params={"run_analysis_version": 1}, combo_total=1, combo_succeeded=1,
    )
    task = _seed_combo_task_row(db, run, domain=DOMAIN)
    other_task = _seed_combo_task_row(db, other, domain="other.example")
    _seed_success_guide(db, run=run, task=task, evidence=_evidence([_sample("https://example.com/a")]))
    _seed_success_guide(db, run=other, task=other_task, evidence=_evidence([_sample("https://other.example/x")]))

    payload = load_run_analysis_input(db, run_id=run.id)
    assert [g["normalized_domain"] for g in payload["groups"]] == [DOMAIN]
    assert all(s["normalized_domain"] != "other.example" for s in payload["coverage"]["sources"])


# ---------------------------------------------------------------------------
# fit_run_analysis_input：预算拟合
# ---------------------------------------------------------------------------


def _base_payload(*, groups: list[dict], samples: list[dict]) -> dict:
    """构造 fit 入口 payload：组引用与样本集分离。"""
    keys = []
    evidence_samples: dict[str, dict] = {}
    for index, sample in enumerate(samples):
        key = f"{sample['normalized_url']}#{sample['body_sha256'][:12]}-{index}"
        keys.append(key)
        evidence_samples[key] = sample
    for i, group in enumerate(groups):
        if keys:
            group.setdefault("evidence_refs", [keys[i % len(keys)]])
    return {
        "schema_version": 1,
        "run_context": {
            "run_id": 1,
            "project_id": 1,
            "project_name": "项目",
            "window_start": "2026-08-06T00:00:00+08:00",
            "window_end": "2026-08-13T00:00:00+08:00",
            "source_domain_whitelist": [DOMAIN],
            "run_analysis_version": 1,
        },
        "article_types": [{"code": "form_howto", "name": "攻略类", "description": "d", "children": []}],
        "coverage": {
            "url_total": 1, "url_fetch_succeeded": 1, "url_fetch_failed": 0,
            "url_classified": 1, "url_classification_failed": 0,
            "combo_total": len(groups), "combo_succeeded": len(groups),
            "combo_skipped": 0, "combo_failed": 0,
            "sources": [
                {"normalized_domain": DOMAIN, "site_name": "站点", "candidate_count": 1,
                 "fetch_succeeded_count": 1, "fetch_failed_count": 0,
                 "combo_input_count": 1, "succeeded_guides": len(groups)}
            ],
            "classifications": [],
        },
        "groups": groups,
        "evidence_samples": evidence_samples,
        "evidence_selection": {"total": len(samples), "included": 0, "omitted": 0, "note": None},
    }


def _fake_render(payload: dict) -> tuple[str, str]:
    system = "SYS"
    parts = [repr(sorted(payload.keys()))]
    for group in payload["groups"]:
        parts.append(
            f"GROUP:{group['guide_id']}:{group['sections']}:{','.join(group['buzzwords'])}"
            f":{','.join(group['evidence_refs'])}"
        )
    for key, sample in payload["evidence_samples"].items():
        parts.append(f"SAMPLE:{key}:{sample['body_excerpts'][0]['text'] if sample['body_excerpts'] else ''}")
    parts.append(repr(payload["evidence_selection"]))
    return system, "\n".join(parts)


def _big_body(marker: str, *, size: int = 1500) -> str:
    return f"{marker}-" + "字" * size


def test_fit_keeps_all_groups_and_full_skeletons():
    """预算充足：全部组与完整骨架保留，每组证据齐全，计数正确。"""
    groups = [
        {"guide_id": i + 1, "task_id": i + 1, "normalized_domain": DOMAIN,
         "site_name": "站点", "type_code": "form_howto", "subtype_code": "",
         "type_name": "攻略类", "sections": f"## 组{i}大纲", "buzzwords": [f"词{i}"],
         "url_count": 2, "actual_input_count": 1}
        for i in range(2)
    ]
    samples = [
        _sample(f"https://{DOMAIN}/g{i}", body=_big_body(f"s{i}"))
        for i in range(2)
    ]
    payload = _base_payload(groups=groups, samples=samples)
    fitted = fit_run_analysis_input(payload, max_prompt_chars=100_000, render=_fake_render)

    assert [g["guide_id"] for g in fitted["groups"]] == [1, 2]
    assert fitted["evidence_selection"]["included"] == 2
    assert fitted["evidence_selection"]["omitted"] == 0
    _, user = _fake_render(fitted)
    assert len("SYS" + user) <= 100_000


def test_fit_every_group_at_least_one_evidence_or_fail():
    """预算不足以放「每组至少一篇带正文证据」时明确失败，不静默丢组。"""
    groups = [
        {"guide_id": 1, "normalized_domain": DOMAIN, "sections": "## A",
         "buzzwords": [], "actual_input_count": 1, "url_count": 1,
         "task_id": 1, "site_name": "站点", "type_code": "form_howto",
         "subtype_code": "", "type_name": "攻略类"},
        {"guide_id": 2, "normalized_domain": "b.example", "sections": "## B",
         "buzzwords": [], "actual_input_count": 1, "url_count": 1,
         "task_id": 2, "site_name": "站点B", "type_code": "form_howto",
         "subtype_code": "", "type_name": "攻略类"},
    ]
    # 单篇证据正文很长：必需内容预算充足，但「每组一篇」放不下
    samples = [
        _sample(f"https://{DOMAIN}/a", body=_big_body("a", size=2000)),
        _sample("https://b.example/b", body=_big_body("b", size=2000)),
    ]
    payload = _base_payload(groups=groups, samples=samples)
    payload["groups"][0]["evidence_refs"] = list(payload["evidence_samples"].keys())[:1]
    payload["groups"][1]["evidence_refs"] = list(payload["evidence_samples"].keys())[1:]

    # 预算充足：每组一篇全部放入
    fitted = fit_run_analysis_input(payload, max_prompt_chars=100_000, render=_fake_render)
    refs = {g["guide_id"]: g["evidence_refs"] for g in fitted["groups"]}
    assert refs[1] and refs[2]
    assert fitted["evidence_selection"]["included"] == 2
    assert fitted["evidence_selection"]["omitted"] == 0

    # 必需内容（无证据）可放、每组一篇放不下 → context_budget_exceeded
    with pytest.raises(RunAnalysisInputError) as excinfo:
        fit_run_analysis_input(payload, max_prompt_chars=300, render=_fake_render)
    assert excinfo.value.code == "context_budget_exceeded"


def test_fit_selects_one_sample_per_group_even_with_spare_budget():
    """预算充足也只选组内首篇证据，不再填满上下文。"""
    groups = [
        {"guide_id": 1, "normalized_domain": DOMAIN, "sections": "## A", "buzzwords": [],
         "actual_input_count": 3, "url_count": 3, "task_id": 1, "site_name": "站点",
         "type_code": "form_howto", "subtype_code": "", "type_name": "攻略类"},
    ]
    samples = [
        _sample(f"https://{DOMAIN}/p{i}", body=_big_body(f"p{i}", size=200))
        for i in range(3)
    ]
    payload = _base_payload(groups=groups, samples=samples)
    payload["groups"][0]["evidence_refs"] = list(payload["evidence_samples"].keys())

    fitted = fit_run_analysis_input(payload, max_prompt_chars=100_000, render=_fake_render)
    assert fitted["evidence_selection"]["included"] == 1
    assert fitted["evidence_selection"]["omitted"] == 2
    assert fitted["groups"][0]["evidence_refs"] == [next(iter(payload["evidence_samples"]))]
    assert len(payload["evidence_samples"]) == 3


def test_fit_missing_evidence_fails_with_code():
    """成功组缺证据：evidence_missing，不伪装完整分析。"""
    groups = [
        {"guide_id": 1, "normalized_domain": DOMAIN, "sections": "## A", "buzzwords": [],
         "actual_input_count": None, "url_count": 1, "task_id": 1, "site_name": "站点",
         "type_code": "form_howto", "subtype_code": "", "type_name": "攻略类",
         "evidence_refs": []},
    ]
    payload = _base_payload(groups=groups, samples=[])
    with pytest.raises(RunAnalysisInputError) as excinfo:
        fit_run_analysis_input(payload, max_prompt_chars=100_000, render=_fake_render)
    assert excinfo.value.code == "evidence_missing"


def test_fit_integrity_error_on_count_mismatch():
    """combo_succeeded 与有效 guide 集合不一致：input_integrity_error。"""
    groups = [
        {"guide_id": 1, "normalized_domain": DOMAIN, "sections": "## A", "buzzwords": [],
         "actual_input_count": 1, "url_count": 1, "task_id": 1, "site_name": "站点",
         "type_code": "form_howto", "subtype_code": "", "type_name": "攻略类",
         "evidence_refs": ["k1"]},
    ]
    payload = _base_payload(groups=groups, samples=[_sample("https://example.com/a")])
    payload["coverage"]["combo_succeeded"] = 2  # 与 groups 数量不一致
    with pytest.raises(RunAnalysisInputError) as excinfo:
        fit_run_analysis_input(payload, max_prompt_chars=100_000, render=_fake_render)
    assert excinfo.value.code == "input_integrity_error"


def test_fit_dedupes_same_url_same_body_reuses_sample():
    """同规范化 URL 且相同正文摘要：复用同一证据对象，保留全部组关联。"""
    shared = _sample("https://example.com/shared", body=_big_body("same"))
    groups = [
        {"guide_id": i + 1, "normalized_domain": DOMAIN, "sections": f"## G{i}",
         "buzzwords": [], "actual_input_count": 1, "url_count": 1, "task_id": i + 1,
         "site_name": "站点", "type_code": "form_howto", "subtype_code": "",
         "type_name": "攻略类"}
        for i in range(2)
    ]
    payload = _base_payload(groups=groups, samples=[shared])
    same_key = list(payload["evidence_samples"].keys())[0]
    payload["groups"][0]["evidence_refs"] = [same_key]
    payload["groups"][1]["evidence_refs"] = [same_key]

    fitted = fit_run_analysis_input(payload, max_prompt_chars=100_000, render=_fake_render)
    assert len(fitted["evidence_samples"]) == 1
    assert all(g["evidence_refs"] == [same_key] for g in fitted["groups"])
    assert fitted["evidence_selection"]["included"] == 1


def test_fit_keeps_same_url_different_body_versions():
    """同 URL 不同正文版本：分别保留为独立证据对象。"""
    v1 = _sample("https://example.com/a", body=_big_body("版本一"))
    v2 = _sample("https://example.com/a", body=_big_body("版本二"))
    groups = [
        {"guide_id": 1, "normalized_domain": DOMAIN, "sections": "## A", "buzzwords": [],
         "actual_input_count": 2, "url_count": 2, "task_id": 1, "site_name": "站点",
         "type_code": "form_howto", "subtype_code": "", "type_name": "攻略类"},
        {"guide_id": 2, "normalized_domain": DOMAIN, "sections": "## B", "buzzwords": [],
         "actual_input_count": 2, "url_count": 2, "task_id": 2, "site_name": "站点",
         "type_code": "form_howto", "subtype_code": "", "type_name": "攻略类"},
    ]
    payload = _base_payload(groups=groups, samples=[v1, v2])
    keys = list(payload["evidence_samples"].keys())
    payload["groups"][0]["evidence_refs"] = [keys[0]]
    payload["groups"][1]["evidence_refs"] = [keys[1]]

    fitted = fit_run_analysis_input(payload, max_prompt_chars=100_000, render=_fake_render)
    assert len(fitted["evidence_samples"]) == 2
    hashes = {s["body_sha256"] for s in fitted["evidence_samples"].values()}
    assert len(hashes) == 2


def test_fit_same_body_different_urls_keep_metadata():
    """相同正文不同 URL：保留各自标题/引文/引用元数据，仅加相同内容分组标记。"""
    body = _big_body("dup")
    s1 = _sample("https://a.example/1", body=body)
    s2 = _sample("https://b.example/2", body=body)
    s2["title"] = "不同标题"
    s2["quoted_texts"] = [{"text": "不同引文", "truncated": False}]
    groups = [
        {"guide_id": 1, "normalized_domain": "a.example", "sections": "## A", "buzzwords": [],
         "actual_input_count": 1, "url_count": 1, "task_id": 1, "site_name": "站点A",
         "type_code": "form_howto", "subtype_code": "", "type_name": "攻略类"},
        {"guide_id": 2, "normalized_domain": "b.example", "sections": "## B", "buzzwords": [],
         "actual_input_count": 1, "url_count": 1, "task_id": 2, "site_name": "站点B",
         "type_code": "form_howto", "subtype_code": "", "type_name": "攻略类"},
    ]
    payload = _base_payload(groups=groups, samples=[s1, s2])
    keys = list(payload["evidence_samples"].keys())
    payload["groups"][0]["evidence_refs"] = [keys[0]]
    payload["groups"][1]["evidence_refs"] = [keys[1]]

    fitted = fit_run_analysis_input(payload, max_prompt_chars=100_000, render=_fake_render)
    samples = list(fitted["evidence_samples"].values())
    assert len(samples) == 2
    marks = {s["duplicate_content_group"] for s in samples}
    assert len(marks) == 1 and None not in marks
    assert samples[0]["title"] != samples[1]["title"]
    assert samples[0]["quoted_texts"] != samples[1]["quoted_texts"]


def test_load_input_orders_groups_by_frozen_whitelist_and_types(db):
    """组序按 SPEC 5.3：冻结白名单序 → 一级声明序 → 叶子声明序 → guide_id。"""
    run = _seed_run(
        db,
        status="succeeded",
        params={
            "run_analysis_version": 1,
            "source_domain_whitelist": ["alpha.example", "beta.example"],
            "article_types": [
                {
                    "code": "form_review",
                    "name": "游玩体验评价",
                    "description": "d",
                    "children": [],
                },
                {
                    "code": "form_howto",
                    "name": "攻略类",
                    "description": "d",
                    "children": [
                        {"code": "guide_single_day", "name": "单日游攻略", "description": "d"},
                        {"code": "guide_multi_day", "name": "多日游攻略", "description": "d"},
                    ],
                },
            ],
        },
        combo_total=4,
        combo_succeeded=4,
    )
    # 故意乱序插入：beta 先于 alpha、multi_day 先于 single_day、review 最后插入
    t_beta_multi = _seed_combo_task_row(
        db, run, domain="beta.example", type_code="form_howto", subtype="guide_multi_day"
    )
    t_alpha_review = _seed_combo_task_row(
        db, run, domain="alpha.example", type_code="form_review", subtype=""
    )
    t_alpha_single = _seed_combo_task_row(
        db, run, domain="alpha.example", type_code="form_howto", subtype="guide_single_day"
    )
    t_beta_single = _seed_combo_task_row(
        db, run, domain="beta.example", type_code="form_howto", subtype="guide_single_day"
    )
    for task in (t_beta_multi, t_alpha_review, t_alpha_single, t_beta_single):
        _seed_success_guide(
            db, run=run, task=task,
            evidence=_evidence([_sample(f"https://{task.normalized_domain}/x")]),
        )

    payload = load_run_analysis_input(db, run_id=run.id)
    order = [
        (g["normalized_domain"], g["type_code"], g["subtype_code"])
        for g in payload["groups"]
    ]
    assert order == [
        # 白名单序：alpha → beta；同级按一级声明序：review(前) → howto；
        # 叶子声明序：single_day 在 multi_day 前（与周快照 _structure_order 一致）
        ("alpha.example", "form_review", ""),
        ("alpha.example", "form_howto", "guide_single_day"),
        ("beta.example", "form_howto", "guide_single_day"),
        ("beta.example", "form_howto", "guide_multi_day"),
    ]


def test_fit_never_exceeds_budget_or_raises_named_error():
    """任意预算下：要么抛 RunAnalysisInputError，要么返回不超预算的输入。

    回归：试算与最终渲染必须用同一 note 文案，否则试算通过、最终超预算会
    抛 AssertionError（非规范错误码）。
    """
    groups = [
        {"guide_id": 1, "normalized_domain": DOMAIN, "sections": "## A", "buzzwords": [],
         "actual_input_count": 2, "url_count": 2, "task_id": 1, "site_name": "站点",
         "type_code": "form_howto", "subtype_code": "", "type_name": "攻略类"},
    ]
    samples = [
        _sample(f"https://{DOMAIN}/p{i}", body=_big_body(f"p{i}", size=120))
        for i in range(3)
    ]
    payload = _base_payload(groups=groups, samples=samples)
    payload["groups"][0]["evidence_refs"] = list(payload["evidence_samples"].keys())

    for budget in range(200, 1400, 3):
        try:
            fitted = fit_run_analysis_input(
                payload, max_prompt_chars=budget, render=_fake_render
            )
        except RunAnalysisInputError as exc:
            assert exc.code in {
                "context_budget_exceeded",
                "evidence_missing",
                "input_integrity_error",
            }
            continue
        system, user = _fake_render(fitted)
        assert len(system) + len(user) <= budget, f"budget={budget} 超预算返回"


def test_load_input_legacy_v3_success_guide_flags_integrity_error(db):
    """成功但非 v4/v5/v6 的 guide：不计入 groups（与周快照可推集合一致），
    计数不一致时报 input_integrity_error，不静默以空骨架充数。"""
    run = _seed_run(
        db, status="succeeded", params={"run_analysis_version": 1},
        combo_total=2, combo_succeeded=2,
    )
    current_task = _seed_combo_task_row(db, run, domain="a.example")
    v3_task = _seed_combo_task_row(db, run, domain="b.example")
    _seed_success_guide(db, run=run, task=current_task, evidence=_evidence([_sample("https://a.example/1")]))
    legacy = SkeletonArticleGuide(
        skeleton_task_id=v3_task.id,
        run_id=run.id,
        tenant_id=run.tenant_id,
        article_type_code="form_howto",
        article_subtype_code="",
        status="succeeded",
        url_count=1,
        guide_json={"schema_version": 3, "title_pattern": "x", "sections": []},
    )
    db.add(legacy)
    db.commit()

    payload = load_run_analysis_input(db, run_id=run.id)
    assert [g["normalized_domain"] for g in payload["groups"]] == ["a.example"]

    with pytest.raises(RunAnalysisInputError) as excinfo:
        fit_run_analysis_input(payload, max_prompt_chars=100_000, render=_fake_render)
    assert excinfo.value.code == "input_integrity_error"
