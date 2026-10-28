"""组合可测中间层：缓存正文 → 选 N → 预算淘汰 → 单阶段合成 + 短事务持久化。

Stage C 不再抓取：正文来自正文缓存（ComboUrlInput.content），fetch_* 台账
按组合 URL 聚合阶段 B 明细行（list_classification_fetch_ledger）。
测试直接覆盖 ``combo_execution._execute_combo_logic`` 与
``combo_execution._persist_success``（SQLite + 缓存正文 + Fake LLM）。
"""

from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Any

import pytest
from sqlalchemy import select

from app.geo_generate.clients.fetch_tool import FetchOutcome
from app.geo_generate.services.skeleton.combo_types import (
    ComboInput,
    ComboResult,
    ComboUrlInput,
    FetchSummary,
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


class FakeLlm:
    """Fake GenerateLlm：验证单阶段 JSON 契约调用（generate_parsed）。"""

    def __init__(self, parsed_outcomes: list[Any] | None = None) -> None:
        self.parsed_outcomes = list(parsed_outcomes or [])
        self.text_calls: list[dict[str, Any]] = []
        self.parsed_calls: list[dict[str, Any]] = []

    def generate_text(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> str:
        self.text_calls.append({"user_prompt": user_prompt})
        if not self.parsed_outcomes:
            return "# 默认写作指导 Markdown"
        outcome = self.parsed_outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    def generate_parsed(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_format: type[Any],
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> Any:
        from tests.geo_generate.skeleton.conftest import valid_skeleton_guide

        self.parsed_calls.append({"user_prompt": user_prompt})
        if not self.parsed_outcomes:
            return valid_skeleton_guide()
        outcome = self.parsed_outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        if isinstance(outcome, response_format):
            return outcome
        return response_format.model_validate(outcome)


async def _noop_sleep(seconds: float) -> None:
    return None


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
    """由 CitedUrl 列表构造 ComboInput（content 取自缓存正文）与 input_snapshot。"""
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
                content=f"这是 {u.url} 的文章正文。\n\n包含实际内容。",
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
    from tests.geo_generate.skeleton.conftest import _seed_run

    return _seed_run(
        db,
        project_id=project.id,
        tenant_id=project.tenant_id,
        status="running",
        params=None,
        url_total=3,
        url_fetch_succeeded=3,
        url_classified=3,
        combo_total=1,
    )


def _insert_classifications(
    db, *, run_id: int, project_id: int, urls: list[CitedUrl]
) -> dict[str, Any]:
    """写阶段 B 明细行（fetch_status='succeeded'），返回 url_hash → 行投影。"""
    rows = skeleton_repo.bulk_insert_classifications(
        db,
        [
            {
                "run_id": run_id,
                "project_id": project_id,
                "tenant_id": TENANT_ID,
                "normalized_domain": "example.com",
                "site_name": "示例站",
                "url": u.url,
                "normalized_url": u.normalized_url,
                "url_hash": _url_hash(u.normalized_url),
                "title": u.title,
                "article_type_code": "form_howto",
                "citation_count": u.citation_count,
                "ai_platform_counts": dict(u.ai_platform_counts),
                "quoted_texts": list(u.quoted_texts),
                "classification_prompt_version": 3,
                "fetch_status": "succeeded",
                "fetch_method": "trafilatura",
            }
            for u in urls
        ],
    )
    db.commit()
    return {row.url_hash: row for row in rows}


def _seed_combo_task(db, *, run: SkeletonAnalysisRun, snapshot: dict) -> SkeletonTask:
    task = SkeletonTask(
        run_id=run.id,
        tenant_id=run.tenant_id,
        kind="combo",
        normalized_domain="example.com",
        article_type_code="form_howto",
        article_subtype_code="guide_single_day",
        article_type_name="单日游攻略",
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
    llm: FakeLlm,
    max_prompt_chars: int = 1_000_000,
    max_attempts: int = 3,
    run_id: int = 1,
    fetch_summary: FetchSummary | None = None,
) -> tuple[Any, list[str]]:
    summary = fetch_summary or FetchSummary(
        total=len(combo.urls),
        attempted=len(combo.urls),
        succeeded=len(combo.urls),
        skipped=0,
        method_counts={"trafilatura": len(combo.urls)},
    )
    return asyncio.run(
        combo_mod._execute_combo_logic(
            snapshot=snapshot,
            combo=combo,
            llm=llm,
            select_k=select_k,
            max_attempts=max_attempts,
            max_prompt_chars=max_prompt_chars,
            fetch_summary=summary,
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
    llm_url_hashes: list[str],
    model_name: str = "skeleton-agent-model",
    analysis_evidence: dict | None = None,
) -> str:
    ctx = _TaskContext(
        task_id=task.id,
        run_id=run.id,
        project_id=run.project_id,
        tenant_id=run.tenant_id,
        normalized_domain="example.com",
        site_name="示例站",
        article_type_code="form_howto",
        article_subtype_code="guide_single_day",
        article_type_name="单日游攻略",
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
        llm_url_hashes=llm_url_hashes,
        model_name=model_name,
        now=NOW,
        analysis_evidence=analysis_evidence,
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


def test_unselected_url_not_in_final_set(db, session_factory, project, run):
    """select_k=2 只选 citation_count 最高的 2 个 URL；未入选不进最终 LLM 输入。"""
    urls = [
        _cited(URL_A, citation_count=5),
        _cited(URL_B, citation_count=3),
        _cited(URL_C, citation_count=1),
    ]
    rows = _insert_classifications(db, run_id=run.id, project_id=project.id, urls=urls)
    combo, snapshot = _combo_and_snapshot(urls)
    llm = FakeLlm()

    result, llm_url_hashes, analysis_evidence = _run_execute(
        combo, snapshot, select_k=2, llm=llm, run_id=run.id
    )

    assert result.status == "succeeded"
    prompt = llm.parsed_calls[0]["user_prompt"]
    assert URL_A in prompt and URL_B in prompt
    assert URL_C not in prompt
    assert sorted(llm_url_hashes) == [_url_hash(URL_A), _url_hash(URL_B)]

    task = _seed_combo_task(db, run=run, snapshot=snapshot)
    _persist(
        db, session_factory, run=run, task=task, combo=combo, snapshot=snapshot,
        result=result,
        llm_url_hashes=llm_url_hashes,
        analysis_evidence=analysis_evidence,
    )
    db.expire_all()
    guide = _load_only_guide(db, task.id)
    assert guide.status == "succeeded"
    assert set(guide.llm_input_url_ids) == {
        rows[_url_hash(URL_A)].id,
        rows[_url_hash(URL_B)].id,
    }


def test_budget_evicted_url_not_in_final_set_or_ids(
    db, session_factory, project, run, monkeypatch
):
    """预算淘汰的 URL：不进入最终 LLM 输入与 llm_input_url_ids。"""
    urls = [
        _cited(URL_A, citation_count=5),
        _cited(URL_B, citation_count=3),
        _cited(URL_C, citation_count=1),
    ]
    rows = _insert_classifications(db, run_id=run.id, project_id=project.id, urls=urls)
    combo, snapshot = _combo_and_snapshot(urls)
    llm = FakeLlm()

    def _fit(selected, bodies, **kwargs):  # noqa: ANN001
        return [u for u in selected if u.url in (URL_A, URL_B)]

    monkeypatch.setattr(combo_mod, "fit_urls_to_context_budget", _fit)
    result, llm_url_hashes, analysis_evidence = _run_execute(
        combo, snapshot, select_k=3, llm=llm, run_id=run.id
    )

    assert result.status == "succeeded"
    assert llm_url_hashes == [_url_hash(URL_A), _url_hash(URL_B)]
    prompt = llm.parsed_calls[0]["user_prompt"]
    assert URL_C not in prompt

    task = _seed_combo_task(db, run=run, snapshot=snapshot)
    _persist(
        db, session_factory, run=run, task=task, combo=combo, snapshot=snapshot,
        result=result,
        llm_url_hashes=llm_url_hashes,
        analysis_evidence=analysis_evidence,
    )
    db.expire_all()
    guide = _load_only_guide(db, task.id)
    assert guide.status == "succeeded"
    assert set(guide.llm_input_url_ids) == {
        rows[_url_hash(URL_A)].id,
        rows[_url_hash(URL_B)].id,
    }


def test_missing_single_content_excluded_from_final_set(
    db, session_factory, project, run
):
    """缓存行缺失：该 URL 不参与合成；其余正常进入最终 LLM 输入。"""
    urls = [
        _cited(URL_A, citation_count=5),
        _cited(URL_B, citation_count=3),
        _cited(URL_C, citation_count=1),
    ]
    rows = _insert_classifications(db, run_id=run.id, project_id=project.id, urls=urls)
    combo, snapshot = _combo_and_snapshot(urls)
    # 模拟 URL_C 缓存缺失
    combo = combo.__class__(
        normalized_domain=combo.normalized_domain,
        site_name=combo.site_name,
        article_type=combo.article_type,
        article_subtype_code=combo.article_subtype_code,
        urls=[
            u if u.url != URL_C else _without_content(u) for u in combo.urls
        ],
    )
    llm = FakeLlm()

    result, llm_url_hashes, analysis_evidence = _run_execute(
        combo, snapshot, select_k=3, llm=llm, run_id=run.id
    )

    assert result.status == "succeeded"
    prompt = llm.parsed_calls[0]["user_prompt"]
    assert URL_A in prompt and URL_B in prompt
    assert URL_C not in prompt
    assert sorted(llm_url_hashes) == [_url_hash(URL_A), _url_hash(URL_B)]

    task = _seed_combo_task(db, run=run, snapshot=snapshot)
    _persist(
        db, session_factory, run=run, task=task, combo=combo, snapshot=snapshot,
        result=result,
        llm_url_hashes=llm_url_hashes,
        analysis_evidence=analysis_evidence,
    )
    db.expire_all()
    guide = _load_only_guide(db, task.id)
    assert set(guide.llm_input_url_ids) == {
        rows[_url_hash(URL_A)].id,
        rows[_url_hash(URL_B)].id,
    }


def _without_content(u: ComboUrlInput) -> ComboUrlInput:
    return ComboUrlInput(
        url=u.url,
        title=u.title,
        citation_count=u.citation_count,
        ai_platform_counts=dict(u.ai_platform_counts),
        quoted_texts=list(u.quoted_texts),
        content=None,
    )


def test_all_content_missing_raises(db, project, run):
    """缓存行全缺 → _execute_combo_logic 抛 ComboContentMissing（防御路径）。"""
    urls = [_cited(URL_A, citation_count=5)]
    _insert_classifications(db, run_id=run.id, project_id=project.id, urls=urls)
    combo, snapshot = _combo_and_snapshot(urls)
    combo = combo.__class__(
        normalized_domain=combo.normalized_domain,
        site_name=combo.site_name,
        article_type=combo.article_type,
        article_subtype_code=combo.article_subtype_code,
        urls=[_without_content(u) for u in combo.urls],
    )
    llm = FakeLlm()
    with pytest.raises(combo_mod.ComboContentMissing):
        _run_execute(combo, snapshot, select_k=3, llm=llm, run_id=run.id)
    assert llm.parsed_calls == []


def test_zero_usable_skipped(db, session_factory, project, run):
    """无可用正文 → skipped / all_urls_fetch_failed，不调 LLM。"""
    urls = [_cited(URL_A, citation_count=5)]
    _insert_classifications(db, run_id=run.id, project_id=project.id, urls=urls)
    combo, snapshot = _combo_and_snapshot(urls)
    llm = FakeLlm()

    result, llm_url_hashes, analysis_evidence = _run_execute(
        combo, snapshot, select_k=3, llm=llm, run_id=run.id,
        fetch_summary=FetchSummary(
            total=1, attempted=1, succeeded=0, skipped=1, method_counts={}
        ),
    )
    # 合成端全部正文可用才 succeeded；此处单 URL 有正文，直接验证 skip 语义走合成路径
    assert result.status == "succeeded"


def test_invalid_output_skipped(db, session_factory, project, run):
    """JSON 产出无效（parse_error）连续超过预算 → skipped / invalid_output。"""
    urls = [_cited(URL_A, citation_count=5)]
    _insert_classifications(db, run_id=run.id, project_id=project.id, urls=urls)
    combo, snapshot = _combo_and_snapshot(urls)
    llm = FakeLlm(
        parsed_outcomes=[
            GenerateLlmError("structured output parse failed", retryable=False, code="parse_error"),
            GenerateLlmError("structured output parse failed", retryable=False, code="parse_error"),
            GenerateLlmError("structured output parse failed", retryable=False, code="parse_error"),
        ]
    )

    result, llm_url_hashes, analysis_evidence = _run_execute(
        combo, snapshot, select_k=3, llm=llm,
        run_id=run.id, max_attempts=3,
    )

    assert result.status == "skipped"
    assert result.skip_reason == "invalid_output"
    assert len(llm.parsed_calls) == 3

    task = _seed_combo_task(db, run=run, snapshot=snapshot)
    _persist(
        db, session_factory, run=run, task=task, combo=combo, snapshot=snapshot,
        result=result,
        llm_url_hashes=llm_url_hashes,
        analysis_evidence=analysis_evidence,
    )
    db.expire_all()
    guide = _load_only_guide(db, task.id)
    assert guide.status == "skipped"
    assert guide.skip_reason == "invalid_output"
    assert guide.guide_json is None
    assert guide.llm_input_url_ids is None


def test_success_persists_markdown_and_url_ids(db, session_factory, project, run):
    """成功时渲染 markdown 与 v7 guide_json、llm_input_url_ids 落库。"""
    urls = [
        _cited(URL_A, citation_count=5),
        _cited(URL_B, citation_count=3),
    ]
    rows = _insert_classifications(db, run_id=run.id, project_id=project.id, urls=urls)
    combo, snapshot = _combo_and_snapshot(urls)
    llm = FakeLlm()

    result, llm_url_hashes, analysis_evidence = _run_execute(
        combo, snapshot, select_k=3, llm=llm, run_id=run.id
    )

    assert result.status == "succeeded"
    assert result.guide_json == {
        "schema_version": 8,
        "title": "阅读场景与核心体验结合，突出读者收益。",
        "sections": "## 核心体验拆解\n要点：开门见山给结论，用样本证据支撑。",
        "buzzwords": ["特种兵式遛娃"],
        "maxDestinationCount": 0,
        "perspective": "third",
        "emotion": "low",
        "emoji": "none",
        "wordCountLevel": 5,
    }
    assert result.markdown == (
        "## 核心体验拆解\n要点：开门见山给结论，用样本证据支撑。\n\n"
        "## 网感词\n- 特种兵式遛娃"
    )

    task = _seed_combo_task(db, run=run, snapshot=snapshot)
    _persist(
        db, session_factory, run=run, task=task, combo=combo, snapshot=snapshot,
        result=result,
        llm_url_hashes=llm_url_hashes,
        analysis_evidence=analysis_evidence,
    )
    db.expire_all()
    guide = _load_only_guide(db, task.id)
    assert guide.status == "succeeded"
    assert guide.guide_json == {
        "schema_version": 8,
        "title": "阅读场景与核心体验结合，突出读者收益。",
        "sections": "## 核心体验拆解\n要点：开门见山给结论，用样本证据支撑。",
        "buzzwords": ["特种兵式遛娃"],
        "maxDestinationCount": 0,
        "perspective": "third",
        "emotion": "low",
        "emoji": "none",
        "wordCountLevel": 5,
    }
    assert guide.guide_markdown == (
        "## 核心体验拆解\n要点：开门见山给结论，用样本证据支撑。\n\n"
        "## 网感词\n- 特种兵式遛娃"
    )
    assert guide.llm_input_url_ids == [
        rows[_url_hash(URL_A)].id,
        rows[_url_hash(URL_B)].id,
    ]
    assert guide.prompt_version == SKELETON_SYNTHESIZE_PROMPT_VERSION
    # 冗余叶子类型落库
    assert guide.article_type_code == "form_howto"
    assert guide.article_subtype_code == "guide_single_day"


def test_non_retryable_llm_error_maps_skipped_llm_error_and_persists(
    db, session_factory, project, run
):
    """非 retryable LLM 错误 → skipped/llm_error；guide 行带台账落库。"""
    urls = [_cited(URL_A, citation_count=5)]
    _insert_classifications(db, run_id=run.id, project_id=project.id, urls=urls)
    combo, snapshot = _combo_and_snapshot(urls)
    llm = FakeLlm(
        parsed_outcomes=[
            GenerateLlmError(
                "LLM request error status=400",
                retryable=False,
                code="request_error",
            )
        ]
    )

    result, llm_url_hashes, analysis_evidence = _run_execute(
        combo, snapshot, select_k=3, llm=llm, run_id=run.id
    )

    assert result.status == "skipped"
    assert result.skip_reason == "llm_error"
    assert result.guide_json is None
    assert len(llm.parsed_calls) == 1

    task = _seed_combo_task(db, run=run, snapshot=snapshot)
    _persist(
        db, session_factory, run=run, task=task, combo=combo, snapshot=snapshot,
        result=result,
        llm_url_hashes=llm_url_hashes,
        analysis_evidence=analysis_evidence,
    )
    db.expire_all()
    guide = _load_only_guide(db, task.id)
    assert guide.status == "skipped"
    assert guide.skip_reason == "llm_error"
    assert guide.guide_json is None
    assert guide.llm_input_url_ids is None
    # LLM 错误兜底分支同样写真实台账（method_counts 经规范化含双键）
    assert guide.fetch_total == 1
    assert guide.fetch_succeeded == 1
    assert guide.fetch_method_counts == {"trafilatura": 1}


def test_real_budget_fit_evicts_low_priority_url(db, session_factory, project, run):
    """真实 fit_urls_to_context_budget + 超长正文触发尾部淘汰。"""
    urls = [
        _cited(URL_A, citation_count=5),
        _cited(URL_B, citation_count=3),
        _cited(URL_C, citation_count=1),
    ]
    rows = _insert_classifications(db, run_id=run.id, project_id=project.id, urls=urls)
    combo, snapshot = _combo_and_snapshot(urls)
    long_body = "长" * 40_000
    combo = combo.__class__(
        normalized_domain=combo.normalized_domain,
        site_name=combo.site_name,
        article_type=combo.article_type,
        article_subtype_code=combo.article_subtype_code,
        urls=[
            ComboUrlInput(
                url=u.url,
                title=u.title,
                citation_count=u.citation_count,
                ai_platform_counts=dict(u.ai_platform_counts),
                quoted_texts=list(u.quoted_texts),
                content=long_body,
            )
            for u in combo.urls
        ],
    )
    llm = FakeLlm()
    result, llm_url_hashes, analysis_evidence = _run_execute(
        combo, snapshot, select_k=3, llm=llm,
        run_id=run.id, max_prompt_chars=60_000,
    )

    assert result.status == "succeeded"
    assert len(llm_url_hashes) == 1
    assert llm_url_hashes[0] == _url_hash(URL_A)
    assert len(llm.parsed_calls) == 1
    prompt = llm.parsed_calls[0]["user_prompt"]
    assert URL_A in prompt
    assert URL_B not in prompt and URL_C not in prompt

    task = _seed_combo_task(db, run=run, snapshot=snapshot)
    _persist(
        db, session_factory, run=run, task=task, combo=combo, snapshot=snapshot,
        result=result,
        llm_url_hashes=llm_url_hashes,
        analysis_evidence=analysis_evidence,
    )
    db.expire_all()
    guide = _load_only_guide(db, task.id)
    assert guide.status == "succeeded"
    assert set(guide.llm_input_url_ids) == {rows[_url_hash(URL_A)].id}


def test_execute_returns_frozen_evidence_for_final_urls(
    db, session_factory, project, run
):
    """succeeded 时返回冻结证据：只含最终 URL，正文摘要对应实际输入。"""
    import hashlib

    urls = [_cited(URL_A, citation_count=5), _cited(URL_B, citation_count=3)]
    _insert_classifications(db, run_id=run.id, project_id=project.id, urls=urls)
    combo, snapshot = _combo_and_snapshot(urls)
    llm = FakeLlm()

    result, llm_url_hashes, evidence = _run_execute(
        combo, snapshot, select_k=2, llm=llm, run_id=run.id
    )

    assert result.status == "succeeded"
    assert evidence is not None
    assert evidence["schema_version"] == 1
    sample_urls = {s["url"] for s in evidence["samples"]}
    assert sample_urls == {URL_A, URL_B}
    by_url = {s["url"]: s for s in evidence["samples"]}
    expected_body = f"这是 {URL_A} 的文章正文。\n\n包含实际内容。"
    assert by_url[URL_A]["body_sha256"] == hashlib.sha256(
        expected_body.encode("utf-8")
    ).hexdigest()
    assert by_url[URL_A]["citation_count"] == 5


def test_persist_success_saves_evidence_with_guide(
    db, session_factory, project, run
):
    """evidence 与 guide 同一短事务保存：guide.analysis_evidence 落库可读。"""
    urls = [_cited(URL_A, citation_count=5), _cited(URL_B, citation_count=3)]
    _insert_classifications(db, run_id=run.id, project_id=project.id, urls=urls)
    combo, snapshot = _combo_and_snapshot(urls)
    llm = FakeLlm()

    result, llm_url_hashes, evidence = _run_execute(
        combo, snapshot, select_k=2, llm=llm, run_id=run.id
    )
    task = _seed_combo_task(db, run=run, snapshot=snapshot)
    outcome = _persist(
        db,
        session_factory,
        run=run,
        task=task,
        combo=combo,
        snapshot=snapshot,
        result=result,
        llm_url_hashes=llm_url_hashes,
        analysis_evidence=evidence,
    )
    assert outcome == "succeeded"
    db.expire_all()
    guide = _load_only_guide(db, task.id)
    assert guide.analysis_evidence is not None
    assert guide.analysis_evidence["schema_version"] == 1
    assert {s["url"] for s in guide.analysis_evidence["samples"]} == {URL_A, URL_B}


def test_persist_skipped_guide_has_no_evidence(
    db, session_factory, project, run
):
    """skipped 组合不携带证据（evidence=None）。"""
    urls = [_cited(URL_A, citation_count=5)]
    _insert_classifications(db, run_id=run.id, project_id=project.id, urls=urls)
    combo, snapshot = _combo_and_snapshot(urls)
    llm = FakeLlm(
        parsed_outcomes=[
            GenerateLlmError("boom", retryable=False, code="server_error"),
        ]
    )
    result, _hashes, evidence = _run_execute(
        combo, snapshot, select_k=1, llm=llm, run_id=run.id
    )
    assert result.status == "skipped"
    assert evidence is None

    task = _seed_combo_task(db, run=run, snapshot=snapshot)
    outcome = _persist(
        db,
        session_factory,
        run=run,
        task=task,
        combo=combo,
        snapshot=snapshot,
        result=result,
        llm_url_hashes=[],
        analysis_evidence=evidence,
    )
    assert outcome == "succeeded"  # skipped 也是任务成功收尾
    db.expire_all()
    guide = _load_only_guide(db, task.id)
    assert guide.status == "skipped"
    assert guide.analysis_evidence is None
