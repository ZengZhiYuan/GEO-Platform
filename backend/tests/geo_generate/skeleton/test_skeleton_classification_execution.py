"""按信源分类 Worker：认领、抓取+缓存、两级分类、叶子 combo、fencing；默认 LLM 工厂。

version 3：正文抓取（复用 combo 抓取设施）+ 正文缓存读写 + 复用绑定矩阵 +
按叶子类型（一级, 二级）建 combo task。
"""

from __future__ import annotations

import hashlib
from datetime import timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import select, update

from app.core.llm_failure_log import LLMFailureSource
from app.core.timezone import now_store
from app.geo_generate.article_types import SKELETON_ARTICLE_TYPES
from app.geo_generate.clients.fetch_tool import FetchOutcome
from app.geo_generate.models import (
    SkeletonAnalysisRun,
    SkeletonTask,
    SkeletonUrlClassification,
    SkeletonUrlContent,
)
from app.geo_generate.repositories import skeleton as skeleton_repo
from app.geo_generate.repositories import skeleton_tasks as tasks_repo
from app.geo_generate.services.llm import GenerateLlm, GenerateLlmError
from app.geo_generate.services.skeleton.classification import CLASSIFICATION_PROMPT_VERSION
from app.geo_generate.services.skeleton.classification_execution import (
    _build_default_skeleton_classify_llm,
    _resolve_classify_llm,
    execute_classification_task,
    persist_lease_exhausted_failure,
)
from app.geo_monitoring.models import MonitorProject
from app.geo_monitoring.observation_models import ObservationCitation
from tests.geo_generate.skeleton.conftest import (
    CODE_A,
    CODE_B,
    NOW,
    FakeLlm,
    _create_project,
    _seed_quoted_citations,
    _seed_run,
    valid_response_for,
)

# form_faq 已随 133d0c42 收敛移除；改用同为无二级一级的 form_review 承担同语义
CODE_FAQ = next(item.code for item in SKELETON_ARTICLE_TYPES if item.code == "form_review")
SUBTYPE_SINGLE_DAY = "guide_single_day"
SUBTYPE_MULTI_DAY = "guide_multi_day"
FROZEN_MODEL = "frozen-classify"
HISTORICAL_MODEL = "historical-model"


class _SuccessFetcher:
    """stub 抓取器：全部成功，正文为 body-{url}。"""

    def __init__(self, *, runtime=None, security_policy=None, **kwargs):
        self.runtime = runtime
        self.security_policy = security_policy
        self.calls: list[str] = []

    async def fetch_once(self, url: str, *, quoted_texts=()):
        self.calls.append(url)
        return FetchOutcome.success(
            url=url, method="trafilatura", text=f"body-{url}"
        )


class _FailFetcher:
    """stub 抓取器：全部失败（模拟全域名抓取失败路径）。"""

    def __init__(self, *, runtime=None, security_policy=None, **kwargs):
        self.calls: list[str] = []

    async def fetch_once(self, url: str, *, quoted_texts=()):
        self.calls.append(url)
        return FetchOutcome.failure(url=url, primary_error="http_error")


class _PartiallyRaisingFetcher:
    """一个 URL 抛异常，其他 URL 正常返回。"""

    def __init__(self, *, runtime=None, security_policy=None, **kwargs):
        self.calls: list[str] = []

    async def fetch_once(self, url: str, *, quoted_texts=()):
        self.calls.append(url)
        if url.endswith("/broken"):
            raise RuntimeError("unexpected fetch failure")
        return FetchOutcome.success(
            url=url, method="trafilatura", text=f"body-{url}"
        )


def _url_hash(normalized_url: str) -> str:
    return hashlib.sha256(normalized_url.encode("utf-8")).hexdigest()


def _snapshot_url(url: str) -> dict:
    return {
        "url": url,
        "normalized_url": url,
        "title": f"title-{url}",
        "citation_count": 1,
        "ai_platform_counts": {"deepseek": 1},
        "quoted_texts": [f"quote-{url}"],
    }


def _classification_task_row(
    run: SkeletonAnalysisRun, domain: str, urls: list[str], **overrides
) -> dict:
    row = {
        "run_id": run.id,
        "tenant_id": run.tenant_id,
        "kind": "classification",
        "normalized_domain": domain,
        "site_name": f"站点-{domain}",
        "input_snapshot": {
            "urls": [_snapshot_url(url) for url in urls],
        },
        "status": "pending",
    }
    row.update(overrides)
    return row


def _seed_classification_task(
    db,
    urls: list[str],
    *,
    domain: str = "a.example",
    project: MonitorProject | None = None,
    extra_domains: list[tuple[str, list[str]]] | None = None,
    run_overrides: dict | None = None,
    task_overrides: dict | None = None,
) -> tuple[SkeletonAnalysisRun, SkeletonTask]:
    project = project or _create_project(db)
    extra = extra_domains or []
    url_total = len(urls) + sum(len(item[1]) for item in extra)
    run = _seed_run(
        db,
        project_id=project.id,
        tenant_id=project.tenant_id,
        status="running",
        params={
            "classify_model": FROZEN_MODEL,
            "classification_prompt_version": CLASSIFICATION_PROMPT_VERSION,
            "classify_batch_size": 20,
        },
        source_count=1 + len(extra),
        url_total=url_total,
        **(run_overrides or {}),
    )
    created = tasks_repo.create_classification_tasks(
        db,
        [_classification_task_row(run, domain, urls, **(task_overrides or {}))],
    )
    for extra_domain, extra_urls in extra:
        tasks_repo.create_classification_tasks(
            db, [_classification_task_row(run, extra_domain, extra_urls)]
        )
    db.commit()
    db.refresh(run)
    db.refresh(created[0])
    return run, created[0]


def _combos(db, run_id: int) -> list[SkeletonTask]:
    db.expire_all()
    return list(
        db.execute(
            select(SkeletonTask)
            .where(
                SkeletonTask.run_id == run_id,
                SkeletonTask.kind == "combo",
                SkeletonTask.is_deleted.is_(False),
            )
            .order_by(SkeletonTask.id.asc())
        )
        .scalars()
        .all()
    )


def _classifications(db, run_id: int) -> list[SkeletonUrlClassification]:
    db.expire_all()
    return list(
        db.execute(
            select(SkeletonUrlClassification)
            .where(
                SkeletonUrlClassification.run_id == run_id,
                SkeletonUrlClassification.is_deleted.is_(False),
            )
            .order_by(SkeletonUrlClassification.id.asc())
        )
        .scalars()
        .all()
    )


def _contents(db, project_id: int) -> dict[str, SkeletonUrlContent]:
    db.expire_all()
    return {
        row.url_hash: row
        for row in db.execute(
            select(SkeletonUrlContent).where(
                SkeletonUrlContent.project_id == project_id
            )
        ).scalars()
    }


def _refresh_task(db, task_id: int) -> SkeletonTask:
    db.expire_all()
    row = db.get(SkeletonTask, task_id)
    assert row is not None
    return row


def _dispatch_after_commit(session_factory, bucket: list[int]):
    def _dispatch(ids) -> None:
        probe = session_factory()
        try:
            for task_id in ids:
                row = probe.get(SkeletonTask, task_id)
                assert row is not None
                assert row.kind == "combo"
                assert row.status == "pending"
        finally:
            probe.close()
        bucket.extend(ids)

    return _dispatch


def _success_fetcher_factory() -> tuple[list, dict]:
    fetchers: list[_SuccessFetcher] = []

    def _factory(**kwargs):
        fetcher = _SuccessFetcher(**kwargs)
        fetchers.append(fetcher)
        return fetcher

    return fetchers, _factory


def test_execute_classification_task_success_creates_leaf_combo_tasks(
    db, session_factory
):
    run, task = _seed_classification_task(
        db,
        urls=["https://a.example/1", "https://a.example/2"],
    )
    fake_llm = FakeLlm(
        [
            valid_response_for(
                [CODE_A, CODE_FAQ], subtypes=[SUBTYPE_SINGLE_DAY, None]
            )
        ]
    )
    dispatched: list[int] = []
    fetchers, factory = _success_fetcher_factory()

    outcome = execute_classification_task(
        session_factory,
        task.id,
        classify_llm_factory=lambda *_: fake_llm,
        dispatch_combos=_dispatch_after_commit(session_factory, dispatched),
        fetcher_factory=factory,
    )

    assert outcome == "succeeded"
    combos = _combos(db, run.id)
    # CODE_A（form_howto）二级 → 叶子组；CODE_FAQ（form_faq 无子类）→ 一级粒度组
    assert {(c.article_type_code, c.article_subtype_code) for c in combos} == {
        (CODE_A, SUBTYPE_SINGLE_DAY),
        (CODE_FAQ, ""),
    }
    by_key = {(c.article_type_code, c.article_subtype_code): c for c in combos}
    assert by_key[(CODE_A, SUBTYPE_SINGLE_DAY)].article_type_name == "单日游攻略"
    assert by_key[(CODE_FAQ, "")].article_type_name == "游玩体验评价"
    assert all(c.status == "pending" for c in combos)
    assert all(set(c.input_snapshot) == {"urls"} for c in combos)
    assert all(c.input_snapshot["urls"] for c in combos)
    rows = _classifications(db, run.id)
    assert {
        row.url: (row.article_type_code, row.article_subtype_code) for row in rows
    } == {
        "https://a.example/1": (CODE_A, SUBTYPE_SINGLE_DAY),
        "https://a.example/2": (CODE_FAQ, None),
    }
    assert all(row.model_name == FROZEN_MODEL for row in rows)
    assert all(row.fetch_status == "succeeded" for row in rows)
    assert all(row.fetch_method == "trafilatura" for row in rows)
    assert all(row.content_id is not None for row in rows)
    refreshed_task = _refresh_task(db, task.id)
    assert refreshed_task.status == "succeeded"
    refreshed = db.get(SkeletonAnalysisRun, run.id)
    assert refreshed.url_fetch_succeeded == 2
    assert refreshed.url_fetch_failed == 0
    assert refreshed.url_classified == 2
    assert refreshed.url_classification_failed == 0
    assert refreshed.combo_total == 2
    assert refreshed.status == "running"
    assert dispatched == [c.id for c in sorted(combos, key=lambda item: item.id)]
    assert len(fake_llm.calls) == 1
    assert len(fetchers) == 1
    assert fetchers[0].calls == ["https://a.example/1", "https://a.example/2"]
    # 抓取成功 → 正文缓存落库
    contents = _contents(db, run.project_id)
    assert len(contents) == 2
    assert contents[_url_hash("https://a.example/1")].content == "body-https://a.example/1"


def test_execute_classification_task_zero_valid_types_succeeds_without_combos(
    db, session_factory
):
    run, task = _seed_classification_task(db, urls=["https://a.example/none"])
    fake_llm = FakeLlm([GenerateLlmError("no-type", retryable=False)])
    dispatched: list[int] = []
    fetchers, factory = _success_fetcher_factory()

    outcome = execute_classification_task(
        session_factory,
        task.id,
        classify_llm_factory=lambda *_: fake_llm,
        dispatch_combos=dispatched.extend,
        fetcher_factory=factory,
    )

    assert outcome == "succeeded"
    assert _combos(db, run.id) == []
    rows = _classifications(db, run.id)
    assert len(rows) == 1
    assert rows[0].article_type_code is None
    assert rows[0].fetch_status == "succeeded"
    refreshed = db.get(SkeletonAnalysisRun, run.id)
    assert refreshed.url_fetch_succeeded == 1
    assert refreshed.url_fetch_failed == 0
    assert refreshed.url_classified == 0
    assert refreshed.url_classification_failed == 1
    assert refreshed.combo_total == 0
    assert refreshed.status == "failed"
    assert _refresh_task(db, task.id).status == "succeeded"
    assert dispatched == []


def test_execute_classification_task_fetch_failure_path(db, session_factory):
    """抓取失败：明细行 failed、两类型列 NULL、不进 combo、计数器正确。"""
    run, task = _seed_classification_task(
        db,
        urls=["https://a.example/1", "https://a.example/2"],
    )
    fake_llm = FakeLlm([valid_response_for([CODE_A])])

    outcome = execute_classification_task(
        session_factory,
        task.id,
        classify_llm_factory=lambda *_: fake_llm,
        dispatch_combos=lambda _ids: None,
        fetcher_factory=lambda **_k: _FailFetcher(),
    )

    assert outcome == "succeeded"
    assert len(fake_llm.calls) == 0
    assert _combos(db, run.id) == []
    rows = _classifications(db, run.id)
    assert {row.url: row.fetch_status for row in rows} == {
        "https://a.example/1": "failed",
        "https://a.example/2": "failed",
    }
    assert all(row.article_type_code is None for row in rows)
    assert all(row.article_subtype_code is None for row in rows)
    assert all(row.content_id is None for row in rows)
    assert all(row.fetch_error for row in rows)
    assert _contents(db, run.project_id) == {}
    refreshed = db.get(SkeletonAnalysisRun, run.id)
    assert refreshed.url_fetch_succeeded == 0
    assert refreshed.url_fetch_failed == 2
    assert refreshed.url_classified == 0
    assert refreshed.url_classification_failed == 0
    assert refreshed.combo_total == 0
    # 全域名抓取失败：无分类失败计数、0 combo → 按成功收尾（partial_success 哲学）
    assert refreshed.status == "succeeded"
    assert _refresh_task(db, task.id).status == "succeeded"


def test_execute_classification_task_isolates_unexpected_fetch_error_per_url(
    db, session_factory
):
    run, task = _seed_classification_task(
        db,
        urls=["https://a.example/broken", "https://a.example/ok"],
    )
    fake_llm = FakeLlm(
        [valid_response_for([CODE_A], subtypes=[SUBTYPE_SINGLE_DAY])]
    )

    outcome = execute_classification_task(
        session_factory,
        task.id,
        classify_llm_factory=lambda *_: fake_llm,
        dispatch_combos=lambda _ids: None,
        fetcher_factory=lambda **kwargs: _PartiallyRaisingFetcher(**kwargs),
    )

    assert outcome == "succeeded"
    rows = {row.url: row for row in _classifications(db, run.id)}
    assert rows["https://a.example/broken"].fetch_status == "failed"
    assert rows["https://a.example/broken"].fetch_error == "fetch_failed"
    assert rows["https://a.example/ok"].fetch_status == "succeeded"
    assert rows["https://a.example/ok"].article_type_code == CODE_A
    assert {
        (combo.article_type_code, combo.article_subtype_code)
        for combo in _combos(db, run.id)
    } == {(CODE_A, SUBTYPE_SINGLE_DAY)}
    refreshed = db.get(SkeletonAnalysisRun, run.id)
    assert refreshed.url_fetch_succeeded == 1
    assert refreshed.url_fetch_failed == 1
    assert refreshed.url_classified == 1
    assert _refresh_task(db, task.id).status == "succeeded"


def test_execute_classification_task_double_hit_skips_fetch_and_llm(db, session_factory):
    """复用绑定矩阵·行1：正文缓存 + 分类缓存双命中 → 免抓免分类。"""
    project = _create_project(db, name="skel-reuse")
    reuse_url = "https://a.example/reuse"
    prior = _seed_run(
        db,
        project_id=project.id,
        tenant_id=project.tenant_id,
        status="succeeded",
        params={
            "classify_model": FROZEN_MODEL,
            "classification_prompt_version": CLASSIFICATION_PROMPT_VERSION,
            "classify_batch_size": 20,
        },
    )
    skeleton_repo.bulk_insert_classifications(
        db,
        [
            {
                "run_id": prior.id,
                "project_id": project.id,
                "tenant_id": project.tenant_id,
                "normalized_domain": "a.example",
                "site_name": "站点-a.example",
                "url": reuse_url,
                "normalized_url": reuse_url,
                "url_hash": _url_hash(reuse_url),
                "title": "old-title",
                "article_type_code": CODE_B,
                "article_subtype_code": SUBTYPE_MULTI_DAY,
                "citation_count": 3,
                "model_name": HISTORICAL_MODEL,
                "classification_prompt_version": CLASSIFICATION_PROMPT_VERSION,
            }
        ],
    )
    skeleton_repo.upsert_content(
        db,
        project_id=project.id,
        url_hash=_url_hash(reuse_url),
        url=reuse_url,
        normalized_url=reuse_url,
        content="缓存正文",
        fetch_method="trafilatura",
        run_id=prior.id,
        now=now_store(),
    )
    db.commit()
    run, task = _seed_classification_task(
        db,
        urls=[reuse_url],
        project=project,
    )
    fake_llm = FakeLlm([valid_response_for([CODE_A])])
    fetchers, factory = _success_fetcher_factory()

    outcome = execute_classification_task(
        session_factory,
        task.id,
        classify_llm_factory=lambda *_: fake_llm,
        dispatch_combos=lambda _ids: None,
        fetcher_factory=factory,
    )

    assert outcome == "succeeded"
    assert len(fake_llm.calls) == 0
    assert len(fetchers) == 0
    by_url = {row.url: row for row in _classifications(db, run.id)}
    assert by_url[reuse_url].article_type_code == CODE_B
    assert by_url[reuse_url].article_subtype_code == SUBTYPE_MULTI_DAY
    assert by_url[reuse_url].model_name == HISTORICAL_MODEL
    assert by_url[reuse_url].fetch_status == "succeeded"
    assert by_url[reuse_url].fetch_method == "cache"
    assert by_url[reuse_url].content_id is not None
    combos = _combos(db, run.id)
    assert [(c.article_type_code, c.article_subtype_code) for c in combos] == [
        (CODE_B, SUBTYPE_MULTI_DAY)
    ]
    # 命中续期：fetched_at 推进到本次 run
    content = _contents(db, project.id)[_url_hash(reuse_url)]
    assert content.source_run_id == run.id


def test_execute_classification_task_content_hit_reclassifies(db, session_factory):
    """复用绑定矩阵·行2：仅正文缓存命中 → 免抓，用缓存正文走 LLM 分类。"""
    project = _create_project(db, name="skel-content-only")
    reuse_url = "https://a.example/reuse"
    skeleton_repo.upsert_content(
        db,
        project_id=project.id,
        url_hash=_url_hash(reuse_url),
        url=reuse_url,
        normalized_url=reuse_url,
        content="缓存正文",
        fetch_method="playwright",
        run_id=99,
        now=now_store(),
    )
    db.commit()
    run, task = _seed_classification_task(
        db,
        urls=[reuse_url],
        project=project,
    )
    fake_llm = FakeLlm([valid_response_for([CODE_A], subtypes=[SUBTYPE_SINGLE_DAY])])
    fetchers, factory = _success_fetcher_factory()

    outcome = execute_classification_task(
        session_factory,
        task.id,
        classify_llm_factory=lambda *_: fake_llm,
        dispatch_combos=lambda _ids: None,
        fetcher_factory=factory,
    )

    assert outcome == "succeeded"
    assert len(fetchers) == 0
    assert len(fake_llm.calls) == 1
    assert "缓存正文" in fake_llm.calls[0]["user_prompt"]
    by_url = {row.url: row for row in _classifications(db, run.id)}
    assert by_url[reuse_url].article_type_code == CODE_A
    assert by_url[reuse_url].article_subtype_code == SUBTYPE_SINGLE_DAY
    assert by_url[reuse_url].fetch_method == "cache"
    assert by_url[reuse_url].content_id is not None
    # 续期
    content = _contents(db, project.id)[_url_hash(reuse_url)]
    assert content.source_run_id == run.id


def test_execute_classification_task_no_content_must_fetch(db, session_factory):
    """复用绑定矩阵·行3：正文未中 → 必抓必分类。"""
    project = _create_project(db, name="skel-no-content")
    miss_url = "https://a.example/miss"
    run, task = _seed_classification_task(
        db,
        urls=[miss_url],
        project=project,
    )
    fake_llm = FakeLlm([valid_response_for([CODE_A])])
    fetchers, factory = _success_fetcher_factory()

    outcome = execute_classification_task(
        session_factory,
        task.id,
        classify_llm_factory=lambda *_: fake_llm,
        dispatch_combos=lambda _ids: None,
        fetcher_factory=factory,
    )

    assert outcome == "succeeded"
    assert len(fetchers) == 1
    assert fetchers[0].calls == [miss_url]
    assert len(fake_llm.calls) == 1
    assert "body-https://a.example/miss" in fake_llm.calls[0]["user_prompt"]
    by_url = {row.url: row for row in _classifications(db, run.id)}
    assert by_url[miss_url].fetch_method == "trafilatura"


def test_execute_classification_task_reuses_historical_classification(
    db, session_factory
):
    """正文缓存命中 + 分类缓存命中 → 免抓免分类（复用历史分类）。"""
    project = _create_project(db, name="skel-reuse-mixed")
    reuse_url = "https://a.example/reuse"
    miss_url = "https://a.example/miss"
    prior = _seed_run(
        db,
        project_id=project.id,
        tenant_id=project.tenant_id,
        status="succeeded",
        params={
            "classify_model": FROZEN_MODEL,
            "classification_prompt_version": CLASSIFICATION_PROMPT_VERSION,
            "classify_batch_size": 20,
        },
    )
    skeleton_repo.bulk_insert_classifications(
        db,
        [
            {
                "run_id": prior.id,
                "project_id": project.id,
                "tenant_id": project.tenant_id,
                "normalized_domain": "a.example",
                "site_name": "站点-a.example",
                "url": reuse_url,
                "normalized_url": reuse_url,
                "url_hash": _url_hash(reuse_url),
                "title": "old-title",
                "article_type_code": CODE_B,
                "citation_count": 3,
                "model_name": HISTORICAL_MODEL,
                "classification_prompt_version": CLASSIFICATION_PROMPT_VERSION,
            }
        ],
    )
    skeleton_repo.upsert_content(
        db,
        project_id=project.id,
        url_hash=_url_hash(reuse_url),
        url=reuse_url,
        normalized_url=reuse_url,
        content="缓存正文",
        fetch_method="trafilatura",
        run_id=prior.id,
        now=now_store(),
    )
    db.commit()
    run, task = _seed_classification_task(
        db,
        urls=[reuse_url, miss_url],
        project=project,
    )
    fake_llm = FakeLlm([valid_response_for([CODE_A])])
    fetchers, factory = _success_fetcher_factory()

    outcome = execute_classification_task(
        session_factory,
        task.id,
        classify_llm_factory=lambda *_: fake_llm,
        dispatch_combos=lambda _ids: None,
        fetcher_factory=factory,
    )

    assert outcome == "succeeded"
    assert len(fake_llm.calls) == 1
    assert len(fetchers) == 1
    assert miss_url in fetchers[0].calls
    assert reuse_url not in fetchers[0].calls
    assert miss_url in fake_llm.calls[0]["user_prompt"]
    assert reuse_url not in fake_llm.calls[0]["user_prompt"]
    by_url = {row.url: row for row in _classifications(db, run.id)}
    assert by_url[reuse_url].article_type_code == CODE_B
    assert by_url[reuse_url].model_name == HISTORICAL_MODEL
    assert by_url[miss_url].article_type_code == CODE_A
    assert by_url[miss_url].model_name == FROZEN_MODEL


def test_execute_classification_task_infra_failure_writes_null_rows(
    db, session_factory
):
    run, task = _seed_classification_task(
        db,
        urls=["https://a.example/1", "https://a.example/2"],
        extra_domains=[("b.example", ["https://b.example/1"])],
    )
    sibling = db.execute(
        select(SkeletonTask).where(
            SkeletonTask.run_id == run.id,
            SkeletonTask.normalized_domain == "b.example",
        )
    ).scalar_one()
    fake_llm = FakeLlm([RuntimeError("infra-down")])
    dispatched: list[int] = []

    outcome = execute_classification_task(
        session_factory,
        task.id,
        classify_llm_factory=lambda *_: fake_llm,
        dispatch_combos=dispatched.extend,
        fetcher_factory=lambda **_k: _SuccessFetcher(),
    )

    assert outcome == "failed"
    assert dispatched == []
    assert _combos(db, run.id) == []
    rows = _classifications(db, run.id)
    assert {row.url: row.article_type_code for row in rows} == {
        "https://a.example/1": None,
        "https://a.example/2": None,
    }
    failed_task = _refresh_task(db, task.id)
    assert failed_task.status == "failed"
    assert failed_task.error_summary is not None
    assert failed_task.error_summary["message"]
    assert failed_task.error_summary["exc_type"] == "RuntimeError"
    assert "infra-down" in (failed_task.error_summary.get("detail") or "")
    refreshed = db.get(SkeletonAnalysisRun, run.id)
    # 抓取已完成：fetch_succeeded=2，分类失败 2（进入分类的 URL 计 classification_failed）
    assert refreshed.url_fetch_succeeded == 2
    assert refreshed.url_fetch_failed == 0
    assert refreshed.url_classified == 0
    assert refreshed.url_classification_failed == 2
    assert refreshed.combo_total == 0
    assert refreshed.status == "running"
    assert _refresh_task(db, sibling.id).status == "pending"


def test_execute_classification_task_duplicate_terminal_soft_deleted_skipped(
    db, session_factory
):
    run, pending = _seed_classification_task(
        db,
        urls=["https://a.example/1"],
        extra_domains=[
            ("done.example", ["https://done.example/1"]),
            ("gone.example", ["https://gone.example/1"]),
        ],
    )
    terminal = db.execute(
        select(SkeletonTask).where(
            SkeletonTask.run_id == run.id,
            SkeletonTask.normalized_domain == "done.example",
        )
    ).scalar_one()
    terminal.status = "succeeded"
    deleted = db.execute(
        select(SkeletonTask).where(
            SkeletonTask.run_id == run.id,
            SkeletonTask.normalized_domain == "gone.example",
        )
    ).scalar_one()
    deleted.is_deleted = True
    db.commit()

    fake_llm = FakeLlm([valid_response_for([CODE_A])])
    first = execute_classification_task(
        session_factory,
        pending.id,
        classify_llm_factory=lambda *_: fake_llm,
        dispatch_combos=lambda _ids: None,
        fetcher_factory=lambda **_k: _SuccessFetcher(),
    )
    second = execute_classification_task(
        session_factory,
        pending.id,
        classify_llm_factory=lambda *_: fake_llm,
        dispatch_combos=lambda _ids: None,
        fetcher_factory=lambda **_k: _SuccessFetcher(),
    )
    terminal_outcome = execute_classification_task(
        session_factory,
        terminal.id,
        classify_llm_factory=lambda *_: fake_llm,
        dispatch_combos=lambda _ids: None,
        fetcher_factory=lambda **_k: _SuccessFetcher(),
    )
    deleted_outcome = execute_classification_task(
        session_factory,
        deleted.id,
        classify_llm_factory=lambda *_: fake_llm,
        dispatch_combos=lambda _ids: None,
        fetcher_factory=lambda **_k: _SuccessFetcher(),
    )

    assert first == "succeeded"
    assert second == "skipped"
    assert terminal_outcome == "skipped"
    assert deleted_outcome == "skipped"
    assert len(fake_llm.calls) == 1


def test_late_attempt_1_fenced_after_attempt_2(db, session_factory):
    run, task = _seed_classification_task(db, urls=["https://a.example/1"])
    dispatched: list[int] = []
    attempt2_llm = FakeLlm([valid_response_for([CODE_A])])
    nested_outcome: list[str] = []

    class LateAttemptLlm:
        def __init__(self) -> None:
            self.inner = FakeLlm([valid_response_for([CODE_A])])
            self.nested = False

        def generate_parsed(self, **kwargs):
            if not self.nested:
                self.nested = True
                write = session_factory()
                try:
                    live = write.get(SkeletonTask, task.id)
                    assert live is not None and live.lease_expires_at is not None
                    expired_now = live.lease_expires_at + timedelta(seconds=1)
                    tasks_repo.reset_expired_to_pending(
                        write, task.id, now=expired_now
                    )
                    write.commit()
                finally:
                    write.close()
                nested_outcome.append(
                    execute_classification_task(
                        session_factory,
                        task.id,
                        classify_llm_factory=lambda *_: attempt2_llm,
                        dispatch_combos=dispatched.extend,
                        fetcher_factory=lambda **_k: _SuccessFetcher(),
                    )
                )
            return self.inner.generate_parsed(**kwargs)

    late_llm = LateAttemptLlm()
    outcome = execute_classification_task(
        session_factory,
        task.id,
        classify_llm_factory=lambda *_: late_llm,
        dispatch_combos=dispatched.extend,
        fetcher_factory=lambda **_k: _SuccessFetcher(),
    )

    assert nested_outcome == ["succeeded"]
    assert outcome == "skipped"
    assert len(_classifications(db, run.id)) == 1
    combos = _combos(db, run.id)
    assert len(combos) == 1
    refreshed = db.get(SkeletonAnalysisRun, run.id)
    assert refreshed.url_classified == 1
    assert refreshed.combo_total == 1
    assert dispatched == [combos[0].id]
    assert _refresh_task(db, task.id).attempt_count == 2


def test_last_classification_finalizes_when_existing_combos_terminal(
    db, session_factory
):
    run, task = _seed_classification_task(
        db,
        urls=["https://a.example/none"],
        extra_domains=[("done.example", ["https://done.example/1"])],
        run_overrides={
            "url_fetch_succeeded": 1,
            "url_classified": 1,
            "combo_total": 1,
            "combo_succeeded": 1,
        },
    )
    sibling = db.execute(
        select(SkeletonTask).where(
            SkeletonTask.run_id == run.id,
            SkeletonTask.normalized_domain == "done.example",
        )
    ).scalar_one()
    sibling.status = "succeeded"
    tasks_repo.insert_combo_tasks(
        db,
        [
            {
                "run_id": run.id,
                "tenant_id": run.tenant_id,
                "kind": "combo",
                "normalized_domain": "done.example",
                "article_type_code": CODE_A,
                "article_type_name": CODE_A,
                "input_snapshot": {"urls": []},
                "status": "succeeded",
            }
        ],
    )
    db.commit()
    fake_llm = FakeLlm([GenerateLlmError("no-type", retryable=False)])

    outcome = execute_classification_task(
        session_factory,
        task.id,
        classify_llm_factory=lambda *_: fake_llm,
        dispatch_combos=lambda _ids: None,
        fetcher_factory=lambda **_k: _SuccessFetcher(),
    )

    assert outcome == "succeeded"
    refreshed = db.get(SkeletonAnalysisRun, run.id)
    db.refresh(refreshed)
    assert refreshed.status == "partial_success"
    assert refreshed.combo_total == 1
    assert refreshed.url_classification_failed == 1
    assert _combos(db, run.id)  # 既有 combo，无新增


def test_success_with_pending_sibling_does_not_finalize(db, session_factory):
    run, task = _seed_classification_task(
        db,
        urls=["https://a.example/1"],
        extra_domains=[("b.example", ["https://b.example/1"])],
    )
    fake_llm = FakeLlm([valid_response_for([CODE_A])])

    outcome = execute_classification_task(
        session_factory,
        task.id,
        classify_llm_factory=lambda *_: fake_llm,
        dispatch_combos=lambda _ids: None,
        fetcher_factory=lambda **_k: _SuccessFetcher(),
    )

    assert outcome == "succeeded"
    db.expire_all()
    refreshed = db.get(SkeletonAnalysisRun, run.id)
    assert refreshed.status == "running"
    assert refreshed.combo_total == 1


def test_reuse_lookup_failure_after_claim_persists_failed(
    db, session_factory, monkeypatch
):
    run, task = _seed_classification_task(
        db,
        urls=["https://a.example/1"],
        extra_domains=[("b.example", ["https://b.example/1"])],
    )
    fake_llm = FakeLlm([valid_response_for([CODE_A])])

    def _boom(*_args, **_kwargs):
        raise RuntimeError("reuse-infra")

    monkeypatch.setattr(
        "app.geo_generate.services.skeleton.classification_execution._lookup_reuse",
        _boom,
    )

    outcome = execute_classification_task(
        session_factory,
        task.id,
        classify_llm_factory=lambda *_: fake_llm,
        dispatch_combos=lambda _ids: None,
        fetcher_factory=lambda **_k: _SuccessFetcher(),
    )

    assert outcome == "failed"
    assert len(fake_llm.calls) == 0
    failed_task = _refresh_task(db, task.id)
    assert failed_task.status == "failed"
    assert failed_task.error_summary is not None
    assert failed_task.error_summary["exc_type"] == "RuntimeError"
    rows = _classifications(db, run.id)
    assert {row.url: row.article_type_code for row in rows} == {
        "https://a.example/1": None
    }
    db.expire_all()
    refreshed = db.get(SkeletonAnalysisRun, run.id)
    # context 阶段失败（未抓取）：fetch_failed 占位，classification_failed 为 0
    assert refreshed.url_fetch_failed == 1
    assert refreshed.url_classified == 0
    assert refreshed.url_classification_failed == 0
    assert refreshed.combo_total == 0
    assert refreshed.status == "running"
    assert _combos(db, run.id) == []


def test_context_gone_after_claim_fails_when_task_row_still_exists(
    db, session_factory, monkeypatch
):
    run, task = _seed_classification_task(
        db,
        urls=["https://a.example/1"],
        extra_domains=[("b.example", ["https://b.example/1"])],
    )

    monkeypatch.setattr(
        "app.geo_generate.services.skeleton.classification_execution._load_context",
        lambda *_args, **_kwargs: None,
    )

    outcome = execute_classification_task(
        session_factory,
        task.id,
        classify_llm_factory=lambda *_: FakeLlm([valid_response_for([CODE_A])]),
        dispatch_combos=lambda _ids: None,
    )

    assert outcome == "failed"
    failed_task = _refresh_task(db, task.id)
    assert failed_task.status == "failed"
    assert failed_task.error_summary is not None
    assert failed_task.error_summary["message"]
    rows = _classifications(db, run.id)
    assert {row.url: row.article_type_code for row in rows} == {
        "https://a.example/1": None
    }
    db.expire_all()
    refreshed = db.get(SkeletonAnalysisRun, run.id)
    # context 阶段失败（未抓取）：全部 URL 计 fetch_failed 占位，classification_failed 为 0
    assert refreshed.url_classification_failed == 0
    assert refreshed.url_fetch_failed == 1
    assert refreshed.combo_total == 0
    assert refreshed.status == "running"


def test_worker_ignores_stale_snapshot_identity_fields(db, session_factory):
    """snapshot 根级历史身份字段即使存在也与 task 顶层冲突，Worker 必须忽略。"""
    run, task = _seed_classification_task(db, urls=["https://a.example/1"])
    task.normalized_domain = "task.example"
    task.site_name = "Task Site"
    task.input_snapshot = {
        "normalized_domain": "stale.example",
        "site_name": "Stale Site",
        "citation_count": 999,
        "urls": [_snapshot_url("https://a.example/1")],
    }
    db.commit()
    fake_llm = FakeLlm([valid_response_for([CODE_A])])

    outcome = execute_classification_task(
        session_factory,
        task.id,
        classify_llm_factory=lambda *_: fake_llm,
        dispatch_combos=lambda _ids: None,
        fetcher_factory=lambda **_k: _SuccessFetcher(),
    )

    assert outcome == "succeeded"
    assert len(fake_llm.calls) == 1
    assert "task.example" in fake_llm.calls[0]["user_prompt"]
    assert "Task Site" in fake_llm.calls[0]["user_prompt"]
    assert "stale.example" not in fake_llm.calls[0]["user_prompt"]
    combos = _combos(db, run.id)
    assert len(combos) == 1
    assert combos[0].normalized_domain == "task.example"
    assert combos[0].site_name == "Task Site"
    assert set(combos[0].input_snapshot) == {"urls"}
    assert combos[0].input_snapshot["urls"]


def test_missing_project_fails_with_redacted_summary(db, session_factory):

    run, task = _seed_classification_task(db, urls=["https://a.example/1"])
    project = db.get(MonitorProject, run.project_id)
    assert project is not None
    project.is_deleted = True
    db.commit()
    fake_llm = FakeLlm([valid_response_for([CODE_A])])
    dispatched: list[int] = []

    outcome = execute_classification_task(
        session_factory,
        task.id,
        classify_llm_factory=lambda *_: fake_llm,
        dispatch_combos=dispatched.extend,
        fetcher_factory=lambda **_k: _SuccessFetcher(),
    )

    assert outcome == "failed"
    assert len(fake_llm.calls) == 0
    assert dispatched == []
    failed_task = _refresh_task(db, task.id)
    assert failed_task.status == "failed"
    summary = failed_task.error_summary
    assert summary is not None
    assert set(summary) == {"message", "detail", "stage", "exc_type"}
    assert summary["message"]
    assert "sk-" not in str(summary).lower()
    rows = _classifications(db, run.id)
    assert {row.article_type_code for row in rows} == {None}
    refreshed = db.get(SkeletonAnalysisRun, run.id)
    # context 阶段失败（未抓取）：fetch_failed 占位，classification_failed 为 0
    assert refreshed.url_classification_failed == 0
    assert refreshed.url_fetch_failed == 1
    assert refreshed.combo_total == 0
    assert _combos(db, run.id) == []


# ---------------------------------------------------------------------------
# 默认分类 LLM 工厂：failure_context 与冻结模型覆盖
# ---------------------------------------------------------------------------


def test_build_default_skeleton_classify_llm_passes_failure_context(monkeypatch):
    captured: dict = {}

    class _StubLlm:
        model = "skeleton-classify"

    def _from_settings(cls, settings=None, *, failure_context, failure_sink=None):
        captured["failure_context"] = failure_context
        captured["failure_sink"] = failure_sink
        captured["settings"] = settings
        return _StubLlm()

    monkeypatch.setattr(GenerateLlm, "from_settings", classmethod(_from_settings))
    import app.core.llm_failure_log as failure_log

    monkeypatch.setattr(
        failure_log,
        "build_llm_failure_sink",
        lambda settings=None: "skeleton-sink",
    )

    settings = SimpleNamespace(
        GEO_GENERATE_LLM_BASE_URL="https://llm.example/v1",
        GEO_GENERATE_LLM_API_KEY="sk-fake",
        GEO_GENERATE_LLM_MODEL="skeleton-classify",
        GEO_GENERATE_LLM_TIMEOUT_SECONDS=30,
    )
    llm = _build_default_skeleton_classify_llm(
        settings,
        run_id=9,
        project_id=3,
        tenant_id=7,
    )
    assert llm.model == "skeleton-classify"
    ctx = captured["failure_context"]
    assert ctx.source is LLMFailureSource.GEO_GENERATE_SKELETON_CLASSIFY
    assert ctx.operation == "classify_skeleton_urls"
    assert ctx.biz_type == "skeleton_analysis_run"
    assert ctx.biz_id == "9"
    assert ctx.project_id == 3
    assert ctx.run_id == 9
    assert ctx.tenant_id == 7
    assert captured["failure_sink"] == "skeleton-sink"
    assert captured["settings"].GEO_GENERATE_LLM_MODEL == "skeleton-classify"


def test_build_default_skeleton_classify_llm_overlays_frozen_classify_model(
    monkeypatch,
):
    captured: dict = {}

    class _StubLlm:
        model = "frozen-classify"

    def _from_settings(cls, settings=None, *, failure_context, failure_sink=None):
        captured["settings"] = settings
        return _StubLlm()

    monkeypatch.setattr(GenerateLlm, "from_settings", classmethod(_from_settings))
    import app.core.llm_failure_log as failure_log

    monkeypatch.setattr(
        failure_log,
        "build_llm_failure_sink",
        lambda settings=None: "skeleton-sink",
    )

    settings = SimpleNamespace(
        GEO_GENERATE_LLM_BASE_URL="https://llm.example/v1",
        GEO_GENERATE_LLM_API_KEY="sk-fake",
        GEO_GENERATE_LLM_MODEL="runtime-classify",
        GEO_GENERATE_LLM_TIMEOUT_SECONDS=30,
    )
    llm = _build_default_skeleton_classify_llm(
        settings,
        run_id=9,
        project_id=3,
        tenant_id=7,
        classify_model="frozen-classify",
    )
    received = captured["settings"]
    assert llm.model == "frozen-classify"
    assert received.GEO_GENERATE_LLM_MODEL == "frozen-classify"
    assert received.GEO_GENERATE_LLM_BASE_URL == "https://llm.example/v1"
    assert received.GEO_GENERATE_LLM_API_KEY == "sk-fake"
    assert received.GEO_GENERATE_LLM_TIMEOUT_SECONDS == 30


def test_resolve_classify_llm_default_path_overlays_frozen_classify_model(monkeypatch):
    captured: dict = {}

    class _StubLlm:
        model = "frozen-classify"

    def _from_settings(cls, settings=None, *, failure_context, failure_sink=None):
        captured["settings"] = settings
        return _StubLlm()

    monkeypatch.setattr(GenerateLlm, "from_settings", classmethod(_from_settings))
    import app.core.llm_failure_log as failure_log

    monkeypatch.setattr(
        failure_log,
        "build_llm_failure_sink",
        lambda settings=None: "skeleton-sink",
    )

    settings = SimpleNamespace(
        GEO_GENERATE_LLM_BASE_URL="https://llm.example/v1",
        GEO_GENERATE_LLM_API_KEY="sk-fake",
        GEO_GENERATE_LLM_MODEL="runtime-classify",
        GEO_GENERATE_LLM_TIMEOUT_SECONDS=30,
    )
    llm = _resolve_classify_llm(
        None,
        settings=settings,
        run_id=9,
        project_id=3,
        tenant_id=7,
        classify_model="frozen-classify",
    )
    received = captured["settings"]
    assert llm.model == "frozen-classify"
    assert received.GEO_GENERATE_LLM_MODEL == "frozen-classify"


# ---------------- Stage B 三路正文路由（db_citation / everyinfra_api / crawler） ----------------


class _CountingEveryInfraClient:
    """stub EveryInfra 客户端：记录批量调用并逐 URL 返回预置结果。"""

    def __init__(self, outcomes: dict[str, FetchOutcome], default_error: str = "api_http_500"):
        self._outcomes = outcomes
        self._default_error = default_error
        self.calls: list[list[str]] = []

    async def fetch_batch(self, urls, *, max_chars=None):
        self.calls.append(list(urls))
        return {
            url: self._outcomes.get(
                url, FetchOutcome.failure(url=url, primary_error=self._default_error)
            )
            for url in urls
        }


def _forbidden_chromium_provider():
    def _provider():
        raise AssertionError("非爬虫路线不得初始化 Playwright")

    return _provider


def _forbidden_fetcher_factory(**_kwargs):
    raise AssertionError("非爬虫路线不得使用 fetcher_factory")


def _rows_by_url(db, run_id: int) -> dict[str, SkeletonUrlClassification]:
    return {row.url: row for row in _classifications(db, run_id)}


def test_xiaohongshu_fetch_uses_db_citation_then_cache(db, session_factory):
    """小红书：缓存未命中走 db_citation（不启动 Playwright），二次运行命中缓存。"""
    project = _create_project(db)
    urls = [
        "https://xiaohongshu.com/note/1",
        "https://xiaohongshu.com/note/2",
    ]
    _seed_quoted_citations(
        db,
        project_id=project.id,
        rows=[(urls[0], "小红书正文一"), (urls[1], "小红书正文二")],
    )
    run, task = _seed_classification_task(
        db, urls, domain="xiaohongshu.com", project=project
    )
    fake_llm = FakeLlm(
        [valid_response_for([CODE_A, CODE_FAQ], subtypes=[SUBTYPE_SINGLE_DAY, None])]
    )

    outcome = execute_classification_task(
        session_factory,
        task.id,
        classify_llm_factory=lambda *_: fake_llm,
        fetcher_factory=_forbidden_fetcher_factory,
        chromium_provider=_forbidden_chromium_provider(),
    )

    assert outcome == "succeeded"
    rows = _rows_by_url(db, run.id)
    assert all(row.fetch_status == "succeeded" for row in rows.values())
    assert all(row.fetch_method == "db_citation" for row in rows.values())
    assert all(row.content_id is not None for row in rows.values())
    assert rows[urls[0]].article_type_code == CODE_A
    contents = _contents(db, project.id)
    assert {row.fetch_method for row in contents.values()} == {"db_citation"}
    assert len(_combos(db, run.id)) == 2

    # 清空引用正文：二次运行若仍查库会失败，命中 7 天缓存则继续成功。
    db.execute(update(ObservationCitation).values(quoted_text=None))
    db.commit()
    run2, task2 = _seed_classification_task(
        db, urls, domain="xiaohongshu.com", project=project
    )
    fake_llm2 = FakeLlm([])

    outcome2 = execute_classification_task(
        session_factory,
        task2.id,
        classify_llm_factory=lambda *_: fake_llm2,
        fetcher_factory=_forbidden_fetcher_factory,
        chromium_provider=_forbidden_chromium_provider(),
    )

    assert outcome2 == "succeeded"
    rows2 = _rows_by_url(db, run2.id)
    assert all(row.fetch_method == "cache" for row in rows2.values())
    assert all(row.content_id is not None for row in rows2.values())
    assert fake_llm2.calls == []


@pytest.mark.parametrize(
    ("domain", "ok_url", "bad_url"),
    [
        (
            "zhuanlan.zhihu.com",
            "https://zhuanlan.zhihu.com/p/1",
            "https://www.zhihu.com/question/2/answer/3",
        ),
        (
            "iesdouyin.com",
            "https://www.iesdouyin.com/share/video/2",
            "https://www.douyin.com/note/4",
        ),
    ],
)
def test_everyinfra_route_never_falls_back_to_crawler(
    db, session_factory, domain, ok_url, bad_url
):
    """知乎/抖音：单条失败保留 failed 且不回退爬虫；二次运行命中缓存不调 API。"""
    project = _create_project(db)
    client = _CountingEveryInfraClient(
        {
            ok_url: FetchOutcome.success(
                url=ok_url, method="everyinfra_api", text="外部 API 正文"
            ),
            bad_url: FetchOutcome.failure(url=bad_url, primary_error="api_http_403"),
        }
    )
    run, task = _seed_classification_task(
        db, [ok_url, bad_url], domain=domain, project=project
    )
    fake_llm = FakeLlm([valid_response_for([CODE_A])])

    outcome = execute_classification_task(
        session_factory,
        task.id,
        classify_llm_factory=lambda *_: fake_llm,
        fetcher_factory=_forbidden_fetcher_factory,
        chromium_provider=_forbidden_chromium_provider(),
        everyinfra_client_factory=lambda: client,
    )

    assert outcome == "succeeded"
    assert client.calls == [[ok_url, bad_url]]
    rows = _rows_by_url(db, run.id)
    assert rows[ok_url].fetch_status == "succeeded"
    assert rows[ok_url].fetch_method == "everyinfra_api"
    assert rows[ok_url].article_type_code == CODE_A
    assert rows[bad_url].fetch_status == "failed"
    assert rows[bad_url].fetch_method is None
    assert rows[bad_url].fetch_error == "api_http_403"
    contents = _contents(db, project.id)
    assert set(contents) == {_url_hash(ok_url)}
    assert contents[_url_hash(ok_url)].fetch_method == "everyinfra_api"

    run2, task2 = _seed_classification_task(
        db, [ok_url, bad_url], domain=domain, project=project
    )
    fake_llm2 = FakeLlm([])

    outcome2 = execute_classification_task(
        session_factory,
        task2.id,
        classify_llm_factory=lambda *_: fake_llm2,
        fetcher_factory=_forbidden_fetcher_factory,
        chromium_provider=_forbidden_chromium_provider(),
        everyinfra_client_factory=lambda: client,
    )

    assert outcome2 == "succeeded"
    # 成功 URL 命中缓存不再调用；失败 URL 无缓存，仍需外部 API 再试一次。
    assert client.calls == [[ok_url, bad_url], [bad_url]]
    rows2 = _rows_by_url(db, run2.id)
    assert rows2[ok_url].fetch_method == "cache"
    assert rows2[ok_url].article_type_code == CODE_A
    assert rows2[bad_url].fetch_status == "failed"


def test_everyinfra_missing_api_key_fails_urls_without_crash(db, session_factory):
    """未注入客户端工厂时按 settings.EVERYINFR_APIKEY 构造；缺密钥软降级。"""
    url = "https://zhuanlan.zhihu.com/p/missing-key"
    run, task = _seed_classification_task(
        db, [url], domain="zhuanlan.zhihu.com"
    )
    fake_llm = FakeLlm([])

    outcome = execute_classification_task(
        session_factory,
        task.id,
        classify_llm_factory=lambda *_: fake_llm,
        chromium_provider=_forbidden_chromium_provider(),
        settings=SimpleNamespace(EVERYINFR_APIKEY=""),
    )

    assert outcome == "succeeded"
    rows = _rows_by_url(db, run.id)
    assert rows[url].fetch_status == "failed"
    assert rows[url].fetch_error == "api_key_missing"
    assert _refresh_task(db, task.id).status == "succeeded"


def test_crawler_route_still_uses_fetcher_factory(db, session_factory):
    """未登记域名（携程等）行为不变：仍走现有爬虫链路。"""
    project = _create_project(db)
    url = "https://tw.trip.com/moments/detail/hangzhou-14-1/"
    run, task = _seed_classification_task(
        db, [url], domain="tw.trip.com", project=project
    )
    fake_llm = FakeLlm([valid_response_for([CODE_A])])
    fetchers, factory = _success_fetcher_factory()

    outcome = execute_classification_task(
        session_factory,
        task.id,
        classify_llm_factory=lambda *_: fake_llm,
        fetcher_factory=factory,
        chromium_provider=lambda: None,
    )

    assert outcome == "succeeded"
    assert len(fetchers) == 1 and fetchers[0].calls == [url]
    rows = _rows_by_url(db, run.id)
    assert rows[url].fetch_method == "trafilatura"
    assert rows[url].article_type_code == CODE_A


def test_persist_lease_exhausted_failure_handles_window_fields(db, session_factory):
    """_context_from_loaded_task 透传窗口字段后，lease 耗尽收敛不抛 TypeError。"""
    url = "https://xiaohongshu.com/note/lease"
    run, task = _seed_classification_task(
        db, [url], domain="xiaohongshu.com"
    )
    db.expire_all()
    row = db.get(SkeletonTask, task.id)
    assert row is not None
    row.status = "running"
    row.attempt_count = 1
    row.lease_expires_at = NOW - timedelta(hours=1)
    db.commit()

    assert (
        persist_lease_exhausted_failure(session_factory, task.id, now=NOW) is True
    )
    assert _refresh_task(db, task.id).status == "failed"
    rows = _rows_by_url(db, run.id)
    assert rows[url].fetch_status == "failed"
    assert rows[url].fetch_error is None
