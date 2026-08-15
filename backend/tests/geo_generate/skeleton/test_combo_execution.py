"""Task 10：combo execution 接线（选 N → 抓取 → 预算淘汰 → 两阶段合成 → 持久化）。

覆盖 RED 要求：
- 未入选 URL 不 attempted（只抓入选 URL，未入选 fetch_status 保持 not_attempted）。
- 抓取成功但预算淘汰不进入最终 URL 集与 llm_input_url_ids。
- 部分抓取失败不阻断（至少 1 条进入最终 LLM 输入且两阶段成功 → succeeded）。
- 0 最终 URL（全部抓取失败）→ skipped / all_urls_fetch_failed。
- JSON 阶段预算耗尽 → skipped / invalid_output。
- 成功时 guide_json 与 llm_input_url_ids 两字段落库。

测试直接覆盖可测中间层 ``pipeline_mod._execute_combo`` 与短事务
``pipeline_mod._persist_combo_results``（SQLite + stub fetcher + Fake LLM）。
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import select, update

from app.geo_generate.agents.fetch_tool import FetchOutcome
from app.geo_generate.models import (
    SkeletonAnalysisRun,
    SkeletonArticleGuide,
    SkeletonUrlClassification,
)
from app.geo_generate.repositories import skeleton as skeleton_repo
from app.geo_generate.services import skeleton_pipeline as pipeline_mod
from app.geo_generate.services.llm import GenerateLlmError
from app.geo_generate.services.prompts import SKELETON_SYNTHESIZE_PROMPT_VERSION
from app.geo_generate.services.skeleton_citations import CitedUrl
from app.geo_generate.services.skeleton_guide_schema import GuideJson
from app.geo_generate.services.skeleton_pipeline import (
    _ComboWork,
    _RecordingFetcher,
    _url_hash,
    create_skeleton_run,
)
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
            "schema_version": 1,
            "title_pattern": {
                "template": "{主题}攻略",
                "examples": ["北京三日游攻略"],
                "notes": "标题包含核心关键词并点明攻略属性",
            },
            "sections": [
                {
                    "order": 1,
                    "role": "hook",
                    "heading_pattern": "为什么选择{主题}",
                    "purpose": "开头制造吸引力",
                    "fill": {
                        "information_types": ["适用人群"],
                        "sentence_patterns": ["{人群}最关心的{话题}"],
                        "evidence_usage": ["引用样本中的使用体验"],
                    },
                    "citation_hotspot": {
                        "is_hotspot": True,
                        "evidence": "多家样本都提到{要点}",
                    },
                }
            ],
            "overall_fill_guidance": ["按 hook 展开全文"],
            "source_observations": ["样本标题均含关键词"],
        }
    )


def _schema_error(detail: str) -> GenerateLlmError:
    return GenerateLlmError(
        "LLM json_object failed schema validation",
        retryable=False,
        code="parse_error",
        detail=detail,
    )


class FakeLlm:
    """Fake AsyncGenerateLlm：按脚本返回或抛异常，记录每次请求参数。"""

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

    async def generate_parsed(self, request: Any, **kwargs: Any) -> GuideJson:
        self.parsed_calls.append({"request": request, **kwargs})
        if not self.parsed_outcomes:
            return _valid_guide()
        outcome = self.parsed_outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        if isinstance(outcome, GuideJson):
            return outcome
        return _valid_guide()

    async def generate_text(self, request: Any, **kwargs: Any) -> str:
        self.text_calls.append({"request": request, **kwargs})
        if not self.text_outcomes:
            return "# 默认写作指导 Markdown"
        outcome = self.text_outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    async def report_business_failure(self, **kwargs: Any) -> None:
        return None


class FakeFetcher:
    """Stub fetcher：按预置 FetchOutcome 返回，记录每次抓取 URL。"""

    def __init__(self, outcomes_by_url: dict[str, FetchOutcome]) -> None:
        self.outcomes_by_url = dict(outcomes_by_url)
        self.calls: list[str] = []

    async def fetch_once(self, url: str, *, quoted_texts: tuple[str, ...] = ()) -> FetchOutcome:
        self.calls.append(url)
        return self.outcomes_by_url[url]


class ScriptedFetcher:
    """按脚本执行：依次返回 outcome 或抛出异常，记录每次抓取 URL。

    用于验证单 URL 异常隔离：普通异常必须被安全包装转成
    ``FetchOutcome.failure(primary_error="fetch_failed")``，不得阻断 combo。
    """

    def __init__(self, steps: list[FetchOutcome | BaseException]) -> None:
        self.steps = list(steps)
        self.calls: list[str] = []

    async def fetch_once(self, url: str, *, quoted_texts: tuple[str, ...] = ()) -> FetchOutcome:
        self.calls.append(url)
        step = self.steps.pop(0)
        if isinstance(step, BaseException):
            raise step
        return step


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


def _work(*urls: CitedUrl) -> _ComboWork:
    return _ComboWork(
        normalized_domain="example.com",
        site_name="示例站",
        article_type_code="form_howto",
        article_type_name="攻略类",
        urls=list(urls),
        classification_by_url={u.url: _url_hash(u.normalized_url) for u in urls},
    )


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
    db.commit()
    db.refresh(run)
    return run


def _insert_classifications(
    db,
    *,
    run_id: int,
    project_id: int,
    work: _ComboWork,
) -> dict[str, SkeletonUrlClassification]:
    rows = [
        {
            "run_id": run_id,
            "project_id": project_id,
            "tenant_id": TENANT_ID,
            "normalized_domain": work.normalized_domain,
            "site_name": work.site_name,
            "url": cited.url,
            "normalized_url": cited.normalized_url,
            "url_hash": work.classification_by_url[cited.url],
            "title": cited.title,
            "article_type_code": work.article_type_code,
            "citation_count": int(cited.citation_count),
            "ai_platform_counts": dict(cited.ai_platform_counts),
            "quoted_texts": list(cited.quoted_texts),
        }
        for cited in work.urls
    ]
    created = skeleton_repo.bulk_insert_classifications(db, rows)
    db.commit()
    return {row.url_hash: row for row in created}


def _run_execute(
    work: _ComboWork,
    *,
    select_k: int,
    fetcher: _RecordingFetcher,
    llm: FakeLlm,
    max_prompt_chars: int = 1_000_000,
    max_attempts: int = 3,
    run_id: int = 1,
) -> pipeline_mod._ComboOutcome:
    return asyncio.run(
        pipeline_mod._execute_combo(
            work,
            select_k=select_k,
            fetcher=fetcher,
            llm=llm,
            max_attempts=max_attempts,
            max_prompt_chars=max_prompt_chars,
            agent_model_name="skeleton-agent-model",
            run_id=run_id,
            sleep=_noop_sleep,
        )
    )


def _persist(
    db,
    session_factory,
    *,
    run: SkeletonAnalysisRun,
    outcomes: list[pipeline_mod._ComboOutcome],
) -> str:
    work = outcomes[0].work
    # 终态落库带 claim 守卫（status='running' 且 started_at 与认领一致）；
    # fixture run 保持 pending，先按生产语义条件认领再落库。
    claimed = skeleton_repo.claim_pending_run(
        db, run_id=run.id, started_at=NOW
    )
    assert claimed is not None
    db.commit()
    db.refresh(claimed)
    return pipeline_mod._persist_combo_results(
        session_factory,
        run_id=run.id,
        claimed=claimed,
        counters={
            "source_count": 1,
            "url_total": len(work.urls),
            "url_classified": len(work.urls),
            "url_classification_failed": 0,
        },
        combo_outcomes=outcomes,
        classification_failed=0,
    )


def _load_only_guide(db, run_id: int) -> SkeletonArticleGuide:
    db.expire_all()
    rows = list(
        db.execute(
            select(SkeletonArticleGuide).where(SkeletonArticleGuide.run_id == run_id)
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


def test_unselected_url_not_attempted(db, session_factory, project, run):
    """select_k=2 只抓 citation_count 最高的 2 个 URL；未入选保持 not_attempted。"""
    work = _work(
        _cited(URL_A, citation_count=5),
        _cited(URL_B, citation_count=3),
        _cited(URL_C, citation_count=1),
    )
    rows = _insert_classifications(db, run_id=run.id, project_id=project.id, work=work)
    fetcher = _RecordingFetcher(FakeFetcher({u.url: _fetch_success(u.url) for u in work.urls}))
    llm = FakeLlm()

    outcome = _run_execute(work, select_k=2, fetcher=fetcher, llm=llm, run_id=run.id)

    assert outcome.result.status == "succeeded"
    assert sorted(fetcher._inner.calls) == [URL_A, URL_B]
    prompt = llm.parsed_calls[0]["request"].user_prompt
    assert URL_A in prompt and URL_B in prompt
    assert URL_C not in prompt
    # 最终 URL hash 集合仅含入选 URL
    assert sorted(outcome.llm_url_hashes) == [
        _url_hash(URL_A),
        _url_hash(URL_B),
    ]

    _persist(db, session_factory, run=run, outcomes=[outcome])
    db.expire_all()
    row_c = db.get(SkeletonUrlClassification, rows[_url_hash(URL_C)].id)
    assert row_c is not None
    assert row_c.fetch_status == "not_attempted"
    row_a = db.get(SkeletonUrlClassification, rows[_url_hash(URL_A)].id)
    assert row_a.fetch_status == "succeeded"
    assert row_a.fetch_method == "trafilatura"
    assert db.get(SkeletonAnalysisRun, run.id).status == "succeeded"


def test_budget_evicted_url_not_in_final_set_or_ids(db, session_factory, project, run, monkeypatch):
    """抓取成功但预算淘汰的 URL：不进入最终 LLM 输入与 llm_input_url_ids。"""
    work = _work(
        _cited(URL_A, citation_count=5),
        _cited(URL_B, citation_count=3),
        _cited(URL_C, citation_count=1),
    )
    rows = _insert_classifications(db, run_id=run.id, project_id=project.id, work=work)
    fetcher = _RecordingFetcher(FakeFetcher({u.url: _fetch_success(u.url) for u in work.urls}))
    llm = FakeLlm()

    def _fit(selected, bodies, **kwargs):  # noqa: ANN001
        return [u for u in selected if u.value.url in (URL_A, URL_B)]

    monkeypatch.setattr(pipeline_mod, "fit_urls_to_context_budget", _fit)
    outcome = _run_execute(work, select_k=3, fetcher=fetcher, llm=llm, run_id=run.id)

    assert outcome.result.status == "succeeded"
    assert [h for h in outcome.llm_url_hashes] == [_url_hash(URL_A), _url_hash(URL_B)]
    prompt = llm.parsed_calls[0]["request"].user_prompt
    assert URL_C not in prompt

    _persist(db, session_factory, run=run, outcomes=[outcome])
    db.expire_all()
    guide = _load_only_guide(db, run.id)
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
    work = _work(
        _cited(URL_A, citation_count=5),
        _cited(URL_B, citation_count=3),
        _cited(URL_C, citation_count=1),
    )
    rows = _insert_classifications(db, run_id=run.id, project_id=project.id, work=work)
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

    outcome = _run_execute(work, select_k=3, fetcher=fetcher, llm=llm, run_id=run.id)

    assert outcome.result.status == "succeeded"
    assert len(llm.parsed_calls) == 1
    assert len(llm.text_calls) == 1
    prompt = llm.parsed_calls[0]["request"].user_prompt
    assert URL_B not in prompt
    assert URL_A in prompt and URL_C in prompt
    assert sorted(outcome.llm_url_hashes) == [_url_hash(URL_A), _url_hash(URL_C)]

    _persist(db, session_factory, run=run, outcomes=[outcome])
    db.expire_all()
    guide = _load_only_guide(db, run.id)
    assert guide.status == "succeeded"
    assert set(guide.llm_input_url_ids) == {
        rows[_url_hash(URL_A)].id,
        rows[_url_hash(URL_C)].id,
    }
    # guide 行 fetch_* 为真实台账事实（SPEC §6）：3 条全部尝试，成功 2 失败 1
    assert guide.fetch_total == 3
    assert guide.fetch_attempted == 3
    assert guide.fetch_succeeded == 2
    assert guide.fetch_skipped == 1
    assert guide.fetch_method_counts == {"trafilatura": 1, "playwright": 1}
    row_b = db.get(SkeletonUrlClassification, rows[_url_hash(URL_B)].id)
    assert row_b.fetch_status == "skipped"
    assert row_b.fetch_error == "http_error"


def test_zero_final_url_skipped(db, session_factory, project, run):
    """全部抓取失败 → 0 最终 URL → skipped / all_urls_fetch_failed，不调 LLM。"""
    work = _work(_cited(URL_A, citation_count=5))
    _insert_classifications(db, run_id=run.id, project_id=project.id, work=work)
    fetcher = _RecordingFetcher(
        FakeFetcher({URL_A: FetchOutcome.failure(url=URL_A, primary_error="http_error")})
    )
    llm = FakeLlm()

    outcome = _run_execute(work, select_k=3, fetcher=fetcher, llm=llm, run_id=run.id)

    assert outcome.result.status == "skipped"
    assert outcome.result.skip_reason == "all_urls_fetch_failed"
    assert outcome.result.guide_json is None
    assert llm.parsed_calls == []
    assert llm.text_calls == []

    _persist(db, session_factory, run=run, outcomes=[outcome])
    db.expire_all()
    guide = _load_only_guide(db, run.id)
    assert guide.status == "skipped"
    assert guide.skip_reason == "all_urls_fetch_failed"
    assert guide.guide_json is None
    assert guide.llm_input_url_ids is None
    assert guide.guide_markdown is None


def test_json_invalid_output_skipped(db, session_factory, project, run):
    """JSON 阶段超过预算仍无法通过结构校验 → skipped / invalid_output。"""
    work = _work(_cited(URL_A, citation_count=5))
    _insert_classifications(db, run_id=run.id, project_id=project.id, work=work)
    fetcher = _RecordingFetcher(FakeFetcher({URL_A: _fetch_success(URL_A)}))
    llm = FakeLlm(
        parsed_outcomes=[
            _schema_error("sections: Field required"),
            _schema_error("sections: Field required"),
            _schema_error("sections: Field required"),
        ]
    )

    outcome = _run_execute(
        work, select_k=3, fetcher=fetcher, llm=llm, run_id=run.id, max_attempts=3
    )

    assert outcome.result.status == "skipped"
    assert outcome.result.skip_reason == "invalid_output"
    assert len(llm.parsed_calls) == 3
    assert llm.text_calls == []

    _persist(db, session_factory, run=run, outcomes=[outcome])
    db.expire_all()
    guide = _load_only_guide(db, run.id)
    assert guide.status == "skipped"
    assert guide.skip_reason == "invalid_output"
    assert guide.guide_json is None
    assert guide.llm_input_url_ids is None


def test_success_persists_guide_json_and_url_ids(db, session_factory, project, run):
    """成功时 guide_json 与 llm_input_url_ids 两字段落库，prompt_version 为合成版本。"""
    work = _work(
        _cited(URL_A, citation_count=5),
        _cited(URL_B, citation_count=3),
    )
    rows = _insert_classifications(db, run_id=run.id, project_id=project.id, work=work)
    fetcher = _RecordingFetcher(FakeFetcher({u.url: _fetch_success(u.url) for u in work.urls}))
    llm = FakeLlm()

    outcome = _run_execute(work, select_k=3, fetcher=fetcher, llm=llm, run_id=run.id)

    assert outcome.result.status == "succeeded"
    assert outcome.result.guide_json is not None
    assert outcome.result.guide_json["schema_version"] == 1

    _persist(db, session_factory, run=run, outcomes=[outcome])
    db.expire_all()
    guide = _load_only_guide(db, run.id)
    assert guide.status == "succeeded"
    assert guide.guide_json is not None
    assert guide.guide_json["schema_version"] == 1
    assert guide.guide_json["sections"]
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
    work = _work(_cited(URL_A, citation_count=5))
    _insert_classifications(db, run_id=run.id, project_id=project.id, work=work)
    fetcher = _RecordingFetcher(FakeFetcher({URL_A: _fetch_success(URL_A)}))
    llm = FakeLlm(
        parsed_outcomes=[
            GenerateLlmError(
                "LLM request error status=400",
                retryable=False,
                code="request_error",
            )
        ]
    )

    outcome = _run_execute(work, select_k=3, fetcher=fetcher, llm=llm, run_id=run.id)

    assert outcome.result.status == "skipped"
    assert outcome.result.skip_reason == "llm_error"
    assert outcome.result.guide_json is None
    assert len(llm.parsed_calls) == 1
    assert llm.text_calls == []

    _persist(db, session_factory, run=run, outcomes=[outcome])
    db.expire_all()
    guide = _load_only_guide(db, run.id)
    assert guide.status == "skipped"
    assert guide.skip_reason == "llm_error"
    assert guide.guide_json is None
    assert guide.llm_input_url_ids is None
    # LLM 错误兜底分支同样写真实抓取台账（method_counts 经规范化含双键）
    assert guide.fetch_total == 1
    assert guide.fetch_attempted == 1
    assert guide.fetch_succeeded == 1
    assert guide.fetch_skipped == 0
    assert guide.fetch_method_counts == {"trafilatura": 1, "playwright": 0}


def test_real_budget_fit_evicts_low_priority_url(db, session_factory, project, run):
    """真实 fit_urls_to_context_budget + 超长正文触发尾部淘汰，台账仍记成功。"""
    work = _work(
        _cited(URL_A, citation_count=5),
        _cited(URL_B, citation_count=3),
        _cited(URL_C, citation_count=1),
    )
    rows = _insert_classifications(db, run_id=run.id, project_id=project.id, work=work)
    long_body = "长" * 15_000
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
    # 预算 60_000：每条 URL 正文即 15_000（不可信块含 JSON 快照约 2 倍正文，Markdown 阶段另有 20,000 guide 预留），
    # 1 条 fit、2 条超预算 → 保留最高优先级 1 条
    outcome = _run_execute(
        work, select_k=3, fetcher=fetcher, llm=llm, run_id=run.id, max_prompt_chars=60_000
    )

    assert outcome.result.status == "succeeded"
    assert len(outcome.llm_url_hashes) == 1
    assert outcome.llm_url_hashes[0] == _url_hash(URL_A)
    # 真实淘汰仍执行了两阶段合成，仅 1 条 URL 进入 prompt
    assert len(llm.parsed_calls) == 1
    prompt = llm.parsed_calls[0]["request"].user_prompt
    assert URL_A in prompt
    assert URL_B not in prompt and URL_C not in prompt

    _persist(db, session_factory, run=run, outcomes=[outcome])
    db.expire_all()
    guide = _load_only_guide(db, run.id)
    assert guide.status == "succeeded"
    assert set(guide.llm_input_url_ids) == {rows[_url_hash(URL_A)].id}
    # 被淘汰 URL 台账仍记抓取成功
    row_b = db.get(SkeletonUrlClassification, rows[_url_hash(URL_B)].id)
    assert row_b.fetch_status == "succeeded"
    assert row_b.fetch_method == "trafilatura"
    assert guide.fetch_total == 3
    assert guide.fetch_succeeded == 3
    assert guide.fetch_skipped == 0


# ---------------------------------------------------------------------------
# 单 URL 抓取异常隔离（Task 7）
# ---------------------------------------------------------------------------


def test_fetch_exception_isolated_per_url(db, session_factory, project, run):
    """普通异常按 URL 隔离：三条都 attempted，两条成功、一条 fetch_failed，combo 继续进入 LLM。

    Fake fetcher 依次返回成功、抛 ``RuntimeError``、返回成功（selection 顺序
    为 citation 降序：A→B→C）。
    """
    work = _work(
        _cited(URL_A, citation_count=5),
        _cited(URL_B, citation_count=3),
        _cited(URL_C, citation_count=1),
    )
    rows = _insert_classifications(db, run_id=run.id, project_id=project.id, work=work)
    fetcher = _RecordingFetcher(
        ScriptedFetcher(
            [
                _fetch_success(URL_A),
                RuntimeError("fetch boom"),
                _fetch_success(URL_C),
            ]
        )
    )
    llm = FakeLlm()

    outcome = _run_execute(work, select_k=3, fetcher=fetcher, llm=llm, run_id=run.id)

    # 三条 URL 全部 attempted；两条成功、一条 fetch_failed
    assert fetcher._inner.calls == [URL_A, URL_B, URL_C]
    assert len(fetcher.outcomes) == 3
    ok_urls = sorted(o.url for o in fetcher.outcomes if o.ok)
    assert ok_urls == [URL_A, URL_C]
    failed = [o for o in fetcher.outcomes if not o.ok]
    assert len(failed) == 1
    assert failed[0].url == URL_B
    assert failed[0].primary_error == "fetch_failed"
    # combo 继续进入 LLM：两阶段各一次，失败 URL 不进 prompt
    assert outcome.result.status == "succeeded"
    assert len(llm.parsed_calls) == 1
    assert len(llm.text_calls) == 1
    prompt = llm.parsed_calls[0]["request"].user_prompt
    assert URL_A in prompt and URL_C in prompt
    assert URL_B not in prompt
    assert sorted(outcome.llm_url_hashes) == [_url_hash(URL_A), _url_hash(URL_C)]

    _persist(db, session_factory, run=run, outcomes=[outcome])
    db.expire_all()
    guide = _load_only_guide(db, run.id)
    assert guide.status == "succeeded"
    assert guide.fetch_total == 3
    assert guide.fetch_attempted == 3
    assert guide.fetch_succeeded == 2
    assert guide.fetch_skipped == 1
    row_b = db.get(SkeletonUrlClassification, rows[_url_hash(URL_B)].id)
    assert row_b.fetch_status == "skipped"
    assert row_b.fetch_error == "fetch_failed"
    row_a = db.get(SkeletonUrlClassification, rows[_url_hash(URL_A)].id)
    assert row_a.fetch_status == "succeeded"
    assert row_a.fetch_method == "trafilatura"
    assert db.get(SkeletonAnalysisRun, run.id).status == "succeeded"


def test_fetch_cancelled_error_propagates_not_converted() -> None:
    """``asyncio.CancelledError`` 必须向外传播，不得被安全包装转成 fetch_failed。"""

    async def _raise_cancelled(url: str, *, quoted_texts: tuple[str, ...] = ()) -> FetchOutcome:
        raise asyncio.CancelledError()

    async def _run() -> None:
        fetcher = _RecordingFetcher(SimpleNamespace(fetch_once=_raise_cancelled))
        with pytest.raises(asyncio.CancelledError):
            await fetcher.fetch_once(URL_A)
        # 取消未隔离成业务失败，outcome 不应被记录
        assert fetcher.outcomes == []

    asyncio.run(_run())


def test_fetch_time_limit_exceeded_propagates_not_converted() -> None:
    """类名为 ``TimeLimitExceeded`` 的 BaseException 必须向外传播，不得转成 fetch_failed。"""

    class TimeLimitExceeded(BaseException):  # noqa: N818 — 模拟 Dramatiq Actor 墙钟超时
        pass

    async def _raise_tle(url: str, *, quoted_texts: tuple[str, ...] = ()) -> FetchOutcome:
        raise TimeLimitExceeded("actor time limit exceeded")

    async def _run() -> None:
        fetcher = _RecordingFetcher(SimpleNamespace(fetch_once=_raise_tle))
        with pytest.raises(TimeLimitExceeded):
            await fetcher.fetch_once(URL_A)
        assert fetcher.outcomes == []

    asyncio.run(_run())


def test_persist_combo_results_loses_claim_writes_nothing(
    db, session_factory, project, run
):
    """终态守卫：LLM 等待期间 run 的 claim 世代被改写后，本次业务写入全部回滚。

    模拟其他执行者回收（started_at 变更）：_persist_combo_results 必须不落
    guide/fetch 台账，也不得把 run 覆盖为 succeeded（SPEC §8.1）。
    """
    work = _work(_cited(URL_A, citation_count=5))
    _insert_classifications(db, run_id=run.id, project_id=project.id, work=work)
    fetcher = _RecordingFetcher(FakeFetcher({URL_A: _fetch_success(URL_A)}))
    llm = FakeLlm()
    outcome = _run_execute(work, select_k=3, fetcher=fetcher, llm=llm, run_id=run.id)
    assert outcome.result.status == "succeeded"

    claimed = skeleton_repo.claim_pending_run(db, run_id=run.id, started_at=NOW)
    assert claimed is not None
    db.commit()
    db.refresh(claimed)
    # 模拟其他执行者在 await 期间回收并改写 claim 世代（status 保持 running）。
    # 必须用独立 Session 改写：同一 Session 会把 claimed ORM 对象同步为新值，
    # 掩盖守卫语义（真实并发是跨执行者/跨事务的）。
    other = session_factory()
    try:
        other.execute(
            update(SkeletonAnalysisRun)
            .where(SkeletonAnalysisRun.id == run.id)
            .values(started_at=NOW + timedelta(minutes=5))
        )
        other.commit()
    finally:
        other.close()

    pipeline_mod._persist_combo_results(
        session_factory,
        run_id=run.id,
        claimed=claimed,
        counters={
            "source_count": 1,
            "url_total": len(work.urls),
            "url_classified": len(work.urls),
            "url_classification_failed": 0,
        },
        combo_outcomes=[outcome],
        classification_failed=0,
    )
    db.expire_all()
    # 守卫失败：本次 fetch/guide 写入与终态全部回滚，run 保持 running
    guides = db.execute(select(SkeletonArticleGuide)).scalars().all()
    assert guides == []
    fresh = db.get(SkeletonAnalysisRun, run.id)
    assert fresh.status == "running"
    assert fresh.completed_at is None
    row = db.execute(
        select(SkeletonUrlClassification).where(
            SkeletonUrlClassification.url_hash == _url_hash(URL_A)
        )
    ).scalars().first()
    assert row is not None
    assert row.fetch_status == "not_attempted"
