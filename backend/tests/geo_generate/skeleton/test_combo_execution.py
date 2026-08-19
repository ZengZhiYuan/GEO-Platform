"""Task 10：combo execution 接线（选 N → 抓取 → 预算淘汰 → 单阶段合成 → 持久化）。

覆盖 RED 要求：
- 未入选 URL 不 attempted（只抓入选 URL，未入选 fetch_status 保持 not_attempted）。
- 抓取成功但预算淘汰不进入最终 URL 集与 llm_input_url_ids。
- 部分抓取失败不阻断（至少 1 条进入最终 LLM 输入且合成成功 → succeeded）。
- 0 最终 URL（全部抓取失败）→ skipped / all_urls_fetch_failed。
- 空文本预算耗尽 → skipped / invalid_output。
- 成功时骨架 markdown 与 llm_input_url_ids 两字段落库（guide_json 不再产出）。

测试直接覆盖可测中间层 ``combo_execution._execute_combo_logic`` 与短事务
``combo_execution._persist_success``（SQLite + stub fetcher + Fake LLM）。
"""

from __future__ import annotations

import asyncio
from datetime import datetime
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import select

from app.geo_generate.clients.fetch_tool import FetchOutcome
from app.geo_generate.services.skeleton.combo_types import (
    ComboInput,
    ComboUrlInput,
)
from app.geo_generate.article_types import get_skeleton_article_type
from app.geo_generate.models import (
    SkeletonAnalysisRun,
    SkeletonArticleGuide,
    SkeletonTask,
    SkeletonUrlClassification,
)
from app.geo_generate.repositories import skeleton as skeleton_repo
from app.geo_generate.services.llm import GenerateLlmError
from app.geo_generate.services.skeleton.prompts import SKELETON_SYNTHESIZE_PROMPT_VERSION
from app.geo_generate.services.skeleton import combo_execution as combo_mod
from app.geo_generate.services.skeleton.combo_execution import (
    _RecordingFetcher,
    _TaskContext,
    _url_hash,
)
from app.geo_generate.services.skeleton.pipeline import create_skeleton_run
from app.geo_generate.services.skeleton.citations import CitedUrl
from app.geo_generate.services.skeleton.guide_schema import GuideJson
from app.geo_monitoring.models import MonitorProject

URL_A = "https://example.com/a"
URL_B = "https://example.com/b"
URL_C = "https://example.com/c"
NOW = datetime(2026, 8, 13, 10, 0, 0)
TENANT_ID = 9


# ---------------------------------------------------------------------------
# 测试替身
# ---------------------------------------------------------------------------


def _valid_guide() -> GuideJson:
    return GuideJson.model_validate(
        {
            "schema_version": 3,
            "title_pattern": "{主题}+{价值}",
            "sections": [
                {
                    "heading_pattern": "为什么选择{主题}",
                    "purpose": "概括核心价值",
                    "guidance": "开门见山给出结论，用样本证据支撑",
                    "subsections": [
                        {
                            "heading_pattern": "技术呈现：{技术}+{效果}",
                            "purpose": "说明具体技术与效果",
                            "guidance": "用数据与样本效果描述，避免空泛",
                        }
                    ],
                }
            ],
        }
    )


class FakeLlm:
    """Fake GenerateLlm：按脚本返回或抛异常，记录每次调用参数。"""

    def __init__(
        self,
        *,
        parsed_outcomes: list[Any] | None = None,
        text_outcomes: list[Any] | None = None,
    ) -> None:
        self.parsed_outcomes = list(parsed_outcomes or [])
        self.text_outcomes = list(text_outcomes or [])
        self.parsed_calls: list[dict[str, Any]] = []
        self.text_calls: list[dict[str, Any]] = []
        self.model = "skeleton-agent-model"

    def generate_parsed(self, **kwargs: Any) -> GuideJson:
        self.parsed_calls.append(kwargs)
        if not self.parsed_outcomes:
            return _valid_guide()
        outcome = self.parsed_outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        if isinstance(outcome, GuideJson):
            return outcome
        return _valid_guide()

    def generate_text(self, **kwargs: Any) -> str:
        self.text_calls.append(kwargs)
        if not self.text_outcomes:
            return "# 默认写作指导 Markdown"
        outcome = self.text_outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


class FakeFetcher:
    """Stub fetcher：按预置 FetchOutcome 返回，记录每次抓取 URL。"""

    def __init__(self, outcomes_by_url: dict[str, FetchOutcome]) -> None:
        self.outcomes_by_url = dict(outcomes_by_url)
        self.calls: list[str] = []

    async def fetch_once(self, url: str, *, quoted_texts: tuple[str, ...] = ()) -> FetchOutcome:
        self.calls.append(url)
        return self.outcomes_by_url[url]


async def _noop_sleep(seconds: float) -> None:
    return None


# ---------------------------------------------------------------------------
# fixture 与数据构造
# ---------------------------------------------------------------------------


def _cited(url: str, *, citation_count: int, title: str | None = None) -> CitedUrl:
    return CitedUrl(
        url=url,
        normalized_url=url,
        title=title or f"标题-{url}",
        citation_count=citation_count,
        ai_platform_counts={"deepseek": 1},
        quoted_texts=["被引片段"],
    )


def _combo_and_snapshot(urls: list[CitedUrl]) -> tuple[Any, dict]:
    """由 CitedUrl 列表构造 ComboInput 与 combo task 的 input_snapshot（仅含 urls）。"""
    article_type = get_skeleton_article_type("form_howto")
    assert article_type is not None
    combo = ComboInput(
        normalized_domain="example.com",
        site_name="示例站",
        article_type=article_type,
        urls=[
            ComboUrlInput(
                url=u.url,
                title=u.title,
                citation_count=u.citation_count,
                ai_platform_counts=dict(u.ai_platform_counts),
                quoted_texts=list(u.quoted_texts),
            )
            for u in urls
        ],
    )
    snapshot = {
        "urls": [
            {
                "url": u.url,
                "normalized_url": u.normalized_url,
                "title": u.title,
                "citation_count": u.citation_count,
                "ai_platform_counts": dict(u.ai_platform_counts),
                "quoted_texts": list(u.quoted_texts),
            }
            for u in urls
        ],
    }
    return combo, snapshot


@pytest.fixture
def project(db) -> MonitorProject:
    row = MonitorProject(
        project_name="combo 执行接线",
        status="active",
        tenant_id=TENANT_ID,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


@pytest.fixture
def run(db, project) -> SkeletonAnalysisRun:
    run = create_skeleton_run(
        db,
        project_id=project.id,
        now=NOW,
        settings=SimpleNamespace(GEO_GENERATE_SKELETON_SELECT_K=2),
    )
    run.status = "running"
    run.combo_total = 1
    db.commit()
    db.refresh(run)
    return run


def _insert_classifications(
    db,
    *,
    run_id: int,
    project_id: int,
    urls: list[CitedUrl],
) -> dict[str, SkeletonUrlClassification]:
    rows = [
        {
            "run_id": run_id,
            "project_id": project_id,
            "tenant_id": TENANT_ID,
            "normalized_domain": "example.com",
            "site_name": "示例站",
            "url": cited.url,
            "normalized_url": cited.normalized_url,
            "url_hash": _url_hash(cited.normalized_url),
            "title": cited.title,
            "article_type_code": "form_howto",
            "citation_count": int(cited.citation_count),
            "ai_platform_counts": dict(cited.ai_platform_counts),
            "quoted_texts": list(cited.quoted_texts),
        }
        for cited in urls
    ]
    created = skeleton_repo.bulk_insert_classifications(db, rows)
    db.commit()
    return {row.url_hash: row for row in created}


def _seed_combo_task(
    db,
    *,
    run: SkeletonAnalysisRun,
    snapshot: dict,
    analysis_dimension: str = "source_type",
) -> SkeletonTask:
    champion = analysis_dimension in {"source_champion", "global_champion"}
    task = SkeletonTask(
        run_id=run.id,
        tenant_id=run.tenant_id,
        kind="combo",
        analysis_dimension=analysis_dimension,
        normalized_domain="example.com",
        site_name="示例站",
        article_type_code=None if champion else "form_howto",
        article_type_name=None if champion else "攻略类",
        input_snapshot=snapshot,
        status="running",
        attempt_count=1,
    )
    db.add(task)
    db.commit()
    db.refresh(task)
    return task


def _run_execute(
    combo: Any,
    snapshot: dict,
    *,
    select_k: int,
    fetcher: _RecordingFetcher,
    llm: FakeLlm,
    max_prompt_chars: int = 1_000_000,
    max_attempts: int = 3,
    fetch_concurrency: int = combo_mod._DEFAULT_FETCH_CONCURRENCY,
    run_id: int = 1,
) -> tuple[Any, list[FetchOutcome], list[str]]:
    return asyncio.run(
        combo_mod._execute_combo_logic(
            snapshot=snapshot,
            combo=combo,
            fetcher=fetcher,
            llm=llm,
            select_k=select_k,
            max_attempts=max_attempts,
            max_prompt_chars=max_prompt_chars,
            fetch_concurrency=fetch_concurrency,
            run_id=run_id,
            sleep=_noop_sleep,
        )
    )


def _persist(
    db,
    session_factory,
    *,
    run: SkeletonAnalysisRun,
    task: SkeletonTask,
    combo: Any,
    snapshot: dict,
    result: Any,
    fetch_outcomes: list[FetchOutcome],
    llm_url_hashes: list[str],
    model_name: str = "skeleton-agent-model",
) -> str:
    ctx = _TaskContext(
        task_id=task.id,
        run_id=run.id,
        project_id=run.project_id,
        tenant_id=run.tenant_id,
        normalized_domain=task.normalized_domain,
        site_name=task.site_name,
        article_type_code=task.article_type_code,
        article_type_name=task.article_type_name,
        snapshot=snapshot,
        params=dict(run.params or {}),
        unauthorized=False,
        run_missing=False,
    )
    return combo_mod._persist_success(
        session_factory,
        ctx=ctx,
        claimed_attempt=1,
        combo=combo,
        result=result,
        fetch_outcomes=fetch_outcomes,
        llm_url_hashes=llm_url_hashes,
        model_name=model_name,
        now=NOW,
    )


def _load_only_guide(db, task_id: int) -> SkeletonArticleGuide:
    db.expire_all()
    rows = list(
        db.execute(
            select(SkeletonArticleGuide).where(
                SkeletonArticleGuide.skeleton_task_id == task_id
            )
        )
        .scalars()
        .all()
    )
    assert len(rows) == 1
    return rows[0]


def _fetch_success(url: str) -> FetchOutcome:
    return FetchOutcome.success(
        url=url,
        method="trafilatura",
        text=f"这是 {url} 的文章正文。\n\n包含实际内容。",
    )


# ---------------------------------------------------------------------------
# 测试用例
# ---------------------------------------------------------------------------


def test_champion_fallback_uses_one_article_and_persists_selection(
    db, session_factory, project, run
):
    urls = [
        _cited(URL_A, citation_count=10),
        _cited(URL_B, citation_count=9),
        _cited(URL_C, citation_count=8),
    ]
    rows = _insert_classifications(
        db, run_id=run.id, project_id=project.id, urls=urls
    )
    combo, _ = _combo_and_snapshot(urls)
    combo = ComboInput(
        normalized_domain=combo.normalized_domain,
        site_name=combo.site_name,
        article_type=combo.article_type,
        urls=combo.urls,
        analysis_dimension="source_champion",
    )
    candidates = [
        {
            "url": item.url,
            "normalized_url": item.normalized_url,
            "title": item.title,
            "citation_count": item.citation_count,
            "ai_platform_counts": item.ai_platform_counts,
            "quoted_texts": item.quoted_texts,
            "rank": index,
            "source_score": score,
        }
        for index, (item, score) in enumerate(
            zip(urls, ("92.000", "89.000", "87.000"), strict=True), start=1
        )
    ]
    snapshot = {
        "analysis_dimension": "source_champion",
        "urls": candidates,
        "candidates": candidates,
        "selection": {"original_champion": URL_A},
    }
    fetcher = _RecordingFetcher(
        FakeFetcher(
            {
                URL_A: FetchOutcome.failure(url=URL_A, primary_error="http_error"),
                URL_B: _fetch_success(URL_B),
                URL_C: _fetch_success(URL_C),
            }
        )
    )
    llm = FakeLlm()

    result, fetch_outcomes, llm_url_hashes = _run_execute(
        combo, snapshot, select_k=3, fetcher=fetcher, llm=llm, run_id=run.id
    )

    assert result.status == "succeeded"
    assert fetcher._inner.calls == [URL_A, URL_B]
    assert llm_url_hashes == [_url_hash(URL_B)]
    assert URL_B in llm.text_calls[0]["user_prompt"]
    assert URL_A not in llm.text_calls[0]["user_prompt"]
    assert URL_C not in llm.text_calls[0]["user_prompt"]
    assert "单篇文章结构拆解" in llm.text_calls[0]["user_prompt"]
    assert "不要归纳多篇文章共同特征" in llm.text_calls[0]["system_prompt"]
    assert "样本标题与正文中反复出现" not in llm.text_calls[0]["system_prompt"]

    task = _seed_combo_task(
        db,
        run=run,
        snapshot=snapshot,
        analysis_dimension="source_champion",
    )
    _persist(
        db,
        session_factory,
        run=run,
        task=task,
        combo=combo,
        snapshot=snapshot,
        result=result,
        fetch_outcomes=fetch_outcomes,
        llm_url_hashes=llm_url_hashes,
    )
    guide = _load_only_guide(db, task.id)
    assert guide.url_count == 1
    assert guide.citation_count == 9
    assert guide.llm_input_url_ids == [rows[_url_hash(URL_B)].id]
    assert guide.selection_summary["original_champion"] == URL_A
    assert guide.selection_summary["selected_article"] == URL_B
    assert guide.selection_summary["fallback_rank"] == 2
    assert guide.selection_summary["score_gap"] == "3.000"
    assert guide.selection_summary["selection_reason"] == "near_top_fallback"
    assert [item["url"] for item in guide.selection_summary["attempts"]] == [
        URL_A,
        URL_B,
    ]


def test_champion_skips_without_llm_when_single_article_exceeds_context_budget(run):
    cited = _cited(URL_A, citation_count=10)
    combo, snapshot = _combo_and_snapshot([cited])
    combo = ComboInput(
        normalized_domain=combo.normalized_domain,
        site_name=combo.site_name,
        article_type=combo.article_type,
        urls=combo.urls,
        analysis_dimension="source_champion",
    )
    snapshot.update(
        {
            "analysis_dimension": "source_champion",
            "candidates": snapshot["urls"],
            "selection": {"original_champion": URL_A},
        }
    )
    llm = FakeLlm()
    fetcher = _RecordingFetcher(FakeFetcher({URL_A: _fetch_success(URL_A)}))

    result, outcomes, hashes = _run_execute(
        combo,
        snapshot,
        select_k=1,
        fetcher=fetcher,
        llm=llm,
        max_prompt_chars=10,
        run_id=run.id,
    )

    assert result.status == "skipped"
    assert result.skip_reason == "context_budget_exceeded"
    assert len(outcomes) == 1
    assert hashes == []
    assert llm.text_calls == []


def test_cross_source_type_skips_when_fetch_leaves_one_source():
    article_type = get_skeleton_article_type("form_howto")
    assert article_type is not None
    urls = [
        ComboUrlInput(
            url=URL_A,
            title="A",
            citation_count=10,
            ai_platform_counts={"deepseek": 1},
            quoted_texts=[],
            normalized_domain="a.example",
        ),
        ComboUrlInput(
            url=URL_B,
            title="B",
            citation_count=9,
            ai_platform_counts={"deepseek": 1},
            quoted_texts=[],
            normalized_domain="b.example",
        ),
    ]
    combo = ComboInput(
        normalized_domain="multi-source",
        site_name="多信源",
        article_type=article_type,
        urls=urls,
        analysis_dimension="cross_source_type",
    )
    snapshot = {
        "analysis_dimension": "cross_source_type",
        "urls": [
            {
                "url": item.url,
                "normalized_url": item.url,
                "normalized_domain": item.normalized_domain,
                "title": item.title,
                "citation_count": item.citation_count,
                "ai_platform_counts": item.ai_platform_counts,
                "quoted_texts": [],
            }
            for item in urls
        ],
    }
    fetcher = _RecordingFetcher(
        FakeFetcher(
            {
                URL_A: _fetch_success(URL_A),
                URL_B: FetchOutcome.failure(url=URL_B, primary_error="http_error"),
            }
        )
    )
    llm = FakeLlm()

    result, _outcomes, llm_url_hashes = _run_execute(
        combo, snapshot, select_k=2, fetcher=fetcher, llm=llm
    )

    assert result.status == "skipped"
    assert result.skip_reason == "insufficient_sources_after_fetch_or_budget"
    assert llm_url_hashes == []
    assert llm.parsed_calls == []


def test_cross_source_execution_uses_frozen_effective_selection_without_retruncation():
    article_type = get_skeleton_article_type("form_howto")
    assert article_type is not None
    urls = [
        ComboUrlInput(
            url=f"https://{index}.example/article",
            title=f"标题 {index}",
            citation_count=10 - index,
            ai_platform_counts={"deepseek": 1},
            quoted_texts=["引用"],
            normalized_domain=f"{index}.example",
        )
        for index in range(5)
    ]
    combo = ComboInput(
        normalized_domain="multi-source",
        site_name="多信源",
        article_type=article_type,
        urls=urls,
        analysis_dimension="cross_source_type",
    )
    snapshot = {
        "analysis_dimension": "cross_source_type",
        "urls": [
            {
                "url": item.url,
                "normalized_url": item.url,
                "normalized_domain": item.normalized_domain,
            }
            for item in urls
        ],
        "selection": {
            "k_requested": 2,
            "k_effective": 5,
            "representative_urls": [item.url for item in urls],
        },
    }
    fetcher = _RecordingFetcher(
        FakeFetcher({item.url: _fetch_success(item.url) for item in urls})
    )

    result, outcomes, _hashes = _run_execute(
        combo,
        snapshot,
        select_k=2,
        fetcher=fetcher,
        llm=FakeLlm(),
    )

    assert result.status == "succeeded"
    assert len(outcomes) == 5
    assert {outcome.url for outcome in outcomes} == {item.url for item in urls}


def test_concurrent_fetch_respects_semaphore_and_fetches_all_selected():
    """并发抓取受 fetch_concurrency 信号量限制；全部入选 URL 均抓取并进入 bodies。"""
    urls = [
        _cited(f"https://example.com/{i}", citation_count=10 - i)
        for i in range(1, 5)
    ]
    combo, snapshot = _combo_and_snapshot(urls)
    gauge = {"active": 0, "peak": 0}

    async def _gauge_fetch(url: str, *, quoted_texts: tuple[str, ...] = ()) -> FetchOutcome:
        gauge["active"] += 1
        gauge["peak"] = max(gauge["peak"], gauge["active"])
        await asyncio.sleep(0.01)
        gauge["active"] -= 1
        return _fetch_success(url)

    fetcher = _RecordingFetcher(SimpleNamespace(fetch_once=_gauge_fetch))
    result, fetch_outcomes, llm_url_hashes = _run_execute(
        combo,
        snapshot,
        select_k=4,
        fetcher=fetcher,
        llm=FakeLlm(),
        fetch_concurrency=2,
    )

    assert gauge["peak"] == 2, "并发峰值应受信号量限制"
    assert len(fetch_outcomes) == 4, "全部入选 URL 均应抓取"
    assert len(llm_url_hashes) == 4, "全部 URL 均应进入最终 LLM 输入"
    assert result.status == "succeeded"


def test_unselected_url_not_attempted(db, session_factory, project, run):
    """select_k=2 只抓 citation_count 最高的 2 个 URL；未入选保持 not_attempted。"""
    urls = [
        _cited(URL_A, citation_count=5),
        _cited(URL_B, citation_count=3),
        _cited(URL_C, citation_count=1),
    ]
    rows = _insert_classifications(db, run_id=run.id, project_id=project.id, urls=urls)
    combo, snapshot = _combo_and_snapshot(urls)
    fetcher = _RecordingFetcher(FakeFetcher({u.url: _fetch_success(u.url) for u in urls}))
    llm = FakeLlm()

    result, fetch_outcomes, llm_url_hashes = _run_execute(
        combo, snapshot, select_k=2, fetcher=fetcher, llm=llm, run_id=run.id
    )

    assert result.status == "succeeded"
    assert sorted(fetcher._inner.calls) == [URL_A, URL_B]
    prompt = llm.text_calls[0]["user_prompt"]
    assert URL_A in prompt and URL_B in prompt
    assert URL_C not in prompt
    # 最终 URL hash 集合仅含入选 URL
    assert sorted(llm_url_hashes) == [_url_hash(URL_A), _url_hash(URL_B)]

    task = _seed_combo_task(db, run=run, snapshot=snapshot)
    _persist(
        db, session_factory, run=run, task=task, combo=combo, snapshot=snapshot,
        result=result, fetch_outcomes=fetch_outcomes, llm_url_hashes=llm_url_hashes,
    )
    db.expire_all()
    row_c = db.get(SkeletonUrlClassification, rows[_url_hash(URL_C)].id)
    assert row_c is not None
    assert row_c.fetch_status == "not_attempted"
    row_a = db.get(SkeletonUrlClassification, rows[_url_hash(URL_A)].id)
    assert row_a.fetch_status == "succeeded"
    assert row_a.fetch_method == "trafilatura"
    assert db.get(SkeletonAnalysisRun, run.id).status == "succeeded"


def test_budget_evicted_url_not_in_final_set_or_ids(
    db, session_factory, project, run, monkeypatch
):
    """抓取成功但预算淘汰的 URL：不进入最终 LLM 输入与 llm_input_url_ids。"""
    urls = [
        _cited(URL_A, citation_count=5),
        _cited(URL_B, citation_count=3),
        _cited(URL_C, citation_count=1),
    ]
    rows = _insert_classifications(db, run_id=run.id, project_id=project.id, urls=urls)
    combo, snapshot = _combo_and_snapshot(urls)
    fetcher = _RecordingFetcher(FakeFetcher({u.url: _fetch_success(u.url) for u in urls}))
    llm = FakeLlm()

    def _fit(selected, bodies, **kwargs):  # noqa: ANN001
        return [u for u in selected if u.url in (URL_A, URL_B)]

    monkeypatch.setattr(combo_mod, "fit_urls_to_context_budget", _fit)
    result, fetch_outcomes, llm_url_hashes = _run_execute(
        combo, snapshot, select_k=3, fetcher=fetcher, llm=llm, run_id=run.id
    )

    assert result.status == "succeeded"
    assert llm_url_hashes == [_url_hash(URL_A), _url_hash(URL_B)]
    prompt = llm.text_calls[0]["user_prompt"]
    assert URL_C not in prompt

    task = _seed_combo_task(db, run=run, snapshot=snapshot)
    _persist(
        db, session_factory, run=run, task=task, combo=combo, snapshot=snapshot,
        result=result, fetch_outcomes=fetch_outcomes, llm_url_hashes=llm_url_hashes,
    )
    db.expire_all()
    guide = _load_only_guide(db, task.id)
    assert guide.status == "succeeded"
    # 被淘汰 URL 不在最终 id 集，但抓取成功台账保留
    assert set(guide.llm_input_url_ids) == {
        rows[_url_hash(URL_A)].id,
        rows[_url_hash(URL_B)].id,
    }
    row_c = db.get(SkeletonUrlClassification, rows[_url_hash(URL_C)].id)
    assert row_c.fetch_status == "succeeded"
    assert row_c.fetch_method == "trafilatura"


def test_partial_fetch_failure_does_not_block(db, session_factory, project, run):
    """部分 URL 抓取失败：至少 1 条进入最终 LLM 输入且两阶段成功 → succeeded。"""
    urls = [
        _cited(URL_A, citation_count=5),
        _cited(URL_B, citation_count=3),
        _cited(URL_C, citation_count=1),
    ]
    rows = _insert_classifications(db, run_id=run.id, project_id=project.id, urls=urls)
    combo, snapshot = _combo_and_snapshot(urls)
    fetcher = _RecordingFetcher(
        FakeFetcher(
            {
                URL_A: _fetch_success(URL_A),
                URL_B: FetchOutcome.failure(url=URL_B, primary_error="http_error"),
                URL_C: FetchOutcome.success(
                    url=URL_C,
                    method="playwright",
                    text="C 的正文",
                ),
            }
        )
    )
    llm = FakeLlm()

    result, fetch_outcomes, llm_url_hashes = _run_execute(
        combo, snapshot, select_k=3, fetcher=fetcher, llm=llm, run_id=run.id
    )

    assert result.status == "succeeded"
    assert len(llm.text_calls) == 1
    prompt = llm.text_calls[0]["user_prompt"]
    assert URL_B not in prompt
    assert URL_A in prompt and URL_C in prompt
    assert sorted(llm_url_hashes) == [_url_hash(URL_A), _url_hash(URL_C)]

    task = _seed_combo_task(db, run=run, snapshot=snapshot)
    _persist(
        db, session_factory, run=run, task=task, combo=combo, snapshot=snapshot,
        result=result, fetch_outcomes=fetch_outcomes, llm_url_hashes=llm_url_hashes,
    )
    db.expire_all()
    guide = _load_only_guide(db, task.id)
    assert guide.status == "succeeded"
    assert set(guide.llm_input_url_ids) == {
        rows[_url_hash(URL_A)].id,
        rows[_url_hash(URL_C)].id,
    }
    # guide 行 fetch_* 为真实台账事实（SPEC §6）：3 条全部尝试，成功 2 失败 1
    assert guide.fetch_total == 3
    assert guide.fetch_succeeded == 2
    assert guide.fetch_method_counts == {"trafilatura": 1, "playwright": 1}
    assert not hasattr(guide, "fetch_attempted")
    assert not hasattr(guide, "fetch_skipped")
    row_b = db.get(SkeletonUrlClassification, rows[_url_hash(URL_B)].id)
    assert row_b.fetch_status == "skipped"
    assert row_b.fetch_error == "http_error"


def test_zero_final_url_skipped(db, session_factory, project, run):
    """全部抓取失败 → 0 最终 URL → skipped / all_urls_fetch_failed，不调 LLM。"""
    urls = [_cited(URL_A, citation_count=5)]
    _insert_classifications(db, run_id=run.id, project_id=project.id, urls=urls)
    combo, snapshot = _combo_and_snapshot(urls)
    fetcher = _RecordingFetcher(
        FakeFetcher({URL_A: FetchOutcome.failure(url=URL_A, primary_error="http_error")})
    )
    llm = FakeLlm()

    result, fetch_outcomes, llm_url_hashes = _run_execute(
        combo, snapshot, select_k=3, fetcher=fetcher, llm=llm, run_id=run.id
    )

    assert result.status == "skipped"
    assert result.skip_reason == "all_urls_fetch_failed"
    assert result.guide_json is None
    assert llm.parsed_calls == []
    assert llm.text_calls == []

    task = _seed_combo_task(db, run=run, snapshot=snapshot)
    _persist(
        db, session_factory, run=run, task=task, combo=combo, snapshot=snapshot,
        result=result, fetch_outcomes=fetch_outcomes, llm_url_hashes=llm_url_hashes,
    )
    db.expire_all()
    guide = _load_only_guide(db, task.id)
    assert guide.status == "skipped"
    assert guide.skip_reason == "all_urls_fetch_failed"
    assert guide.guide_json is None
    assert guide.llm_input_url_ids is None
    assert guide.guide_markdown is None


def test_invalid_output_skipped(db, session_factory, project, run):
    """Markdown 空文本连续超过预算 → skipped / invalid_output。"""
    urls = [_cited(URL_A, citation_count=5)]
    _insert_classifications(db, run_id=run.id, project_id=project.id, urls=urls)
    combo, snapshot = _combo_and_snapshot(urls)
    fetcher = _RecordingFetcher(FakeFetcher({URL_A: _fetch_success(URL_A)}))
    llm = FakeLlm(
        text_outcomes=[
            GenerateLlmError("LLM response content is empty", retryable=False, code="empty_content"),
            GenerateLlmError("LLM response content is empty", retryable=False, code="empty_content"),
            GenerateLlmError("LLM response content is empty", retryable=False, code="empty_content"),
        ]
    )

    result, fetch_outcomes, llm_url_hashes = _run_execute(
        combo, snapshot, select_k=3, fetcher=fetcher, llm=llm,
        run_id=run.id, max_attempts=3,
    )

    assert result.status == "skipped"
    assert result.skip_reason == "invalid_output"
    assert len(llm.text_calls) == 3

    task = _seed_combo_task(db, run=run, snapshot=snapshot)
    _persist(
        db, session_factory, run=run, task=task, combo=combo, snapshot=snapshot,
        result=result, fetch_outcomes=fetch_outcomes, llm_url_hashes=llm_url_hashes,
    )
    db.expire_all()
    guide = _load_only_guide(db, task.id)
    assert guide.status == "skipped"
    assert guide.skip_reason == "invalid_output"
    assert guide.guide_json is None
    assert guide.llm_input_url_ids is None


def test_success_persists_markdown_and_url_ids(db, session_factory, project, run):
    """成功时骨架 markdown 与 llm_input_url_ids 落库，guide_json 不再产出。"""
    urls = [
        _cited(URL_A, citation_count=5),
        _cited(URL_B, citation_count=3),
    ]
    rows = _insert_classifications(db, run_id=run.id, project_id=project.id, urls=urls)
    combo, snapshot = _combo_and_snapshot(urls)
    fetcher = _RecordingFetcher(FakeFetcher({u.url: _fetch_success(u.url) for u in urls}))
    llm = FakeLlm()

    result, fetch_outcomes, llm_url_hashes = _run_execute(
        combo, snapshot, select_k=3, fetcher=fetcher, llm=llm, run_id=run.id
    )

    assert result.status == "succeeded"
    assert result.guide_json is None
    assert result.markdown == "# 默认写作指导 Markdown"

    task = _seed_combo_task(db, run=run, snapshot=snapshot)
    _persist(
        db, session_factory, run=run, task=task, combo=combo, snapshot=snapshot,
        result=result, fetch_outcomes=fetch_outcomes, llm_url_hashes=llm_url_hashes,
    )
    db.expire_all()
    guide = _load_only_guide(db, task.id)
    assert guide.status == "succeeded"
    assert guide.guide_json is None
    assert guide.guide_markdown == "# 默认写作指导 Markdown"
    # 最终 URL id 集合按最终 LLM 输入顺序（selection 排序）
    assert guide.llm_input_url_ids == [
        rows[_url_hash(URL_A)].id,
        rows[_url_hash(URL_B)].id,
    ]
    assert guide.prompt_version == SKELETON_SYNTHESIZE_PROMPT_VERSION


def test_non_retryable_llm_error_maps_skipped_llm_error_and_persists(
    db, session_factory, project, run
):
    """非 retryable LLM 错误 → skipped/llm_error；guide 行带真实抓取台账落库。"""
    urls = [_cited(URL_A, citation_count=5)]
    _insert_classifications(db, run_id=run.id, project_id=project.id, urls=urls)
    combo, snapshot = _combo_and_snapshot(urls)
    fetcher = _RecordingFetcher(FakeFetcher({URL_A: _fetch_success(URL_A)}))
    llm = FakeLlm(
        text_outcomes=[
            GenerateLlmError(
                "LLM request error status=400",
                retryable=False,
                code="request_error",
            )
        ]
    )

    result, fetch_outcomes, llm_url_hashes = _run_execute(
        combo, snapshot, select_k=3, fetcher=fetcher, llm=llm, run_id=run.id
    )

    assert result.status == "skipped"
    assert result.skip_reason == "llm_error"
    assert result.guide_json is None
    assert len(llm.text_calls) == 1

    task = _seed_combo_task(db, run=run, snapshot=snapshot)
    _persist(
        db, session_factory, run=run, task=task, combo=combo, snapshot=snapshot,
        result=result, fetch_outcomes=fetch_outcomes, llm_url_hashes=llm_url_hashes,
    )
    db.expire_all()
    guide = _load_only_guide(db, task.id)
    assert guide.status == "skipped"
    assert guide.skip_reason == "llm_error"
    assert guide.guide_json is None
    assert guide.llm_input_url_ids is None
    # LLM 错误兜底分支同样写真实抓取台账（method_counts 经规范化含双键）
    assert guide.fetch_total == 1
    assert guide.fetch_succeeded == 1
    assert guide.fetch_method_counts == {"trafilatura": 1, "playwright": 0}


def test_real_budget_fit_evicts_low_priority_url(db, session_factory, project, run):
    """真实 fit_urls_to_context_budget + 超长正文触发尾部淘汰，台账仍记成功。"""
    urls = [
        _cited(URL_A, citation_count=5),
        _cited(URL_B, citation_count=3),
        _cited(URL_C, citation_count=1),
    ]
    rows = _insert_classifications(db, run_id=run.id, project_id=project.id, urls=urls)
    combo, snapshot = _combo_and_snapshot(urls)
    long_body = "长" * 40_000
    fetcher = _RecordingFetcher(
        FakeFetcher(
            {
                URL_A: FetchOutcome.success(url=URL_A, method="trafilatura", text=long_body),
                URL_B: FetchOutcome.success(url=URL_B, method="trafilatura", text=long_body),
                URL_C: FetchOutcome.success(url=URL_C, method="trafilatura", text=long_body),
            }
        )
    )
    llm = FakeLlm()
    # 预算 60_000：每条 URL 正文即 40_000，1 条 fit、2 条超预算 → 保留最高优先级 1 条
    result, fetch_outcomes, llm_url_hashes = _run_execute(
        combo, snapshot, select_k=3, fetcher=fetcher, llm=llm,
        run_id=run.id, max_prompt_chars=60_000,
    )

    assert result.status == "succeeded"
    assert len(llm_url_hashes) == 1
    assert llm_url_hashes[0] == _url_hash(URL_A)
    # 真实淘汰后仍执行单阶段合成，仅 1 条 URL 进入 prompt
    assert len(llm.text_calls) == 1
    prompt = llm.text_calls[0]["user_prompt"]
    assert URL_A in prompt
    assert URL_B not in prompt and URL_C not in prompt

    task = _seed_combo_task(db, run=run, snapshot=snapshot)
    _persist(
        db, session_factory, run=run, task=task, combo=combo, snapshot=snapshot,
        result=result, fetch_outcomes=fetch_outcomes, llm_url_hashes=llm_url_hashes,
    )
    db.expire_all()
    guide = _load_only_guide(db, task.id)
    assert guide.status == "succeeded"
    assert set(guide.llm_input_url_ids) == {rows[_url_hash(URL_A)].id}
    # 被淘汰 URL 台账仍记抓取成功
    row_b = db.get(SkeletonUrlClassification, rows[_url_hash(URL_B)].id)
    assert row_b.fetch_status == "succeeded"
    assert row_b.fetch_method == "trafilatura"
    assert guide.fetch_total == 3
    assert guide.fetch_succeeded == 3
    assert not hasattr(guide, "fetch_skipped")
