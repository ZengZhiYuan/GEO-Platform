"""文章生成流水线：认领 → 实时上下文 → Prompt → LLM（一次重试）→ 条件收尾。"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.timezone import now_store
from app.geo_generate.models import GenerateArticle, SkeletonAnalysisRun, SkeletonArticleGuide
from app.geo_generate.repositories import articles as article_repo
from app.geo_generate.services.article_generation_prompt import GeneratedArticleOutput
from app.geo_generate.services.llm import (
    GenerateLlmError,
    GenerateLlmNotConfiguredError,
)
from app.geo_monitoring.models import Brand, MonitorProject

# 导入目标在实现后可用；RED 阶段期望 ModuleNotFoundError
from app.geo_generate.services.article_generation import (  # noqa: E402
    _sanitize_article_generation_error,
    run_article_generation,
)

SENSITIVE_PROMPT = "SENSITIVE_PROMPT_DO_NOT_LEAK"
SENSITIVE_KEY = "sk-secret-key-should-not-appear"
SENSITIVE_UPSTREAM = "upstream raw body with secrets"


class FakeLlm:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def generate_parsed(self, **kwargs: Any) -> GeneratedArticleOutput:
        self.calls.append(kwargs)
        return GeneratedArticleOutput(
            title="适合发布的标题",
            content_markdown="## 直接回答\n\n正文",
        )


class SequencedLlm:
    def __init__(self, outcomes: list[Any]) -> None:
        self._outcomes = list(outcomes)
        self.calls: list[dict[str, Any]] = []

    @property
    def call_count(self) -> int:
        return len(self.calls)

    def generate_parsed(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        if not self._outcomes:
            raise AssertionError("SequencedLlm exhausted")
        outcome = self._outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


class RecordingSessionFactory:
    """包装 session_factory，记录打开中的会话，供断言 LLM 调用时事务已关闭。"""

    def __init__(self, inner: Any) -> None:
        self._inner = inner
        self.open_sessions: list[Session] = []
        self.events: list[str] = []
        self.open_count_at_llm: list[int] | None = None

    def __call__(self) -> Session:
        session = self._inner()
        self.open_sessions.append(session)
        self.events.append("open")
        original_close = session.close

        def _close() -> None:
            if session in self.open_sessions:
                self.open_sessions.remove(session)
            self.events.append("close")
            original_close()

        session.close = _close  # type: ignore[method-assign]
        return session


def _article_snapshot_fields(**overrides: Any) -> dict[str, Any]:
    fields = dict(
        optimization_analysis_id=10,
        optimization_issue_ids=[101],
        optimization_snapshot={
            "analysis": {"id": 10, "status": "succeeded"},
            "issues": [
                {
                    "id": 101,
                    "issue_text": "选题问题",
                    "reason_prompt": "内部理由提示词-不得出现",
                }
            ],
        },
        publication_source={
            "source_id": "example.com",
            "source_name": "Example",
            "source_category_code": "media",
            "source_category_name": "媒体",
        },
        adapted_platform=[
            {"platform_code": "deepseek", "platform_name": "DeepSeek"},
        ],
        article_type={
            "article_type_code": "form_howto",
            "article_type_name": "攻略类",
        },
        image=[],
        status="pending",
        title=None,
        tenant_id=100,
    )
    fields.update(overrides)
    return fields


def _seed_usable_guide(
    db: Session,
    *,
    project_id: int,
    domain: str = "example.com",
    article_type_code: str = "form_howto",
    guide_markdown: str = "可用骨架 Markdown",
    tenant_id: int = 100,
) -> SkeletonAnalysisRun:
    completed_at = now_store()
    run = SkeletonAnalysisRun(
        project_id=project_id,
        tenant_id=tenant_id,
        status="succeeded",
        window_start=completed_at - timedelta(days=30),
        window_end=completed_at,
        top_n=30,
        completed_at=completed_at,
    )
    db.add(run)
    db.flush()
    db.add(
        SkeletonArticleGuide(
            run_id=run.id,
            project_id=project_id,
            tenant_id=tenant_id,
            normalized_domain=domain,
            site_name=domain,
            article_type_code=article_type_code,
            article_type_name="攻略类",
            status="succeeded",
            citation_count=1,
            guide_markdown=guide_markdown,
            # 新生成链路要求同时具备非空 guide_json 与 guide_markdown
            guide_json={
                "schema_version": 1,
                "title_pattern": {
                    "template": "{主题}攻略",
                    "examples": ["示例标题"],
                    "notes": "标题包含核心关键词",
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
                            "evidence_usage": ["引用样本使用体验"],
                        },
                        "citation_hotspot": {
                            "is_hotspot": True,
                            "evidence": "样本都提到{要点}",
                        },
                    }
                ],
                "overall_fill_guidance": ["按 hook 展开全文"],
                "source_observations": ["样本标题均含关键词"],
            },
        )
    )
    db.flush()
    return run


@pytest.fixture
def live_target_brand(db: Session) -> Brand:
    project = MonitorProject(
        project_name="文章生成流水线项目",
        status="active",
        tenant_id=100,
    )
    db.add(project)
    db.flush()
    brand = Brand(
        project_id=project.id,
        brand_name="流水线目标品牌",
        brand_type="target",
        status="active",
        official_domain="brand.test",
        description="目标品牌描述",
        tenant_id=100,
    )
    db.add(brand)
    db.commit()
    db.refresh(brand)
    return brand


@pytest.fixture
def pending_article_with_live_context(db: Session, live_target_brand: Brand) -> int:
    _seed_usable_guide(db, project_id=live_target_brand.project_id)
    row = article_repo.create_article(
        db,
        **_article_snapshot_fields(
            project_id=live_target_brand.project_id,
            target_brand_id=live_target_brand.id,
        ),
    )
    db.commit()
    db.refresh(row)
    return int(row.id)


@pytest.fixture
def pending_article_without_guide(db: Session, live_target_brand: Brand) -> int:
    row = article_repo.create_article(
        db,
        **_article_snapshot_fields(
            project_id=live_target_brand.project_id,
            target_brand_id=live_target_brand.id,
        ),
    )
    db.commit()
    db.refresh(row)
    return int(row.id)


def _load_article(session_factory, article_id: int) -> GenerateArticle:
    with session_factory() as db:
        row = article_repo.get_by_id(db, article_id)
        assert row is not None
        # 脱离会话后仍可读属性
        db.expunge(row)
        return row


def _load_article_including_deleted(
    session_factory, article_id: int
) -> GenerateArticle:
    with session_factory() as db:
        row = db.execute(
            select(GenerateArticle).where(GenerateArticle.id == article_id)
        ).scalar_one()
        db.expunge(row)
        return row


def test_pipeline_claims_generates_and_completes(
    session_factory, pending_article_with_live_context
):
    recording = RecordingSessionFactory(session_factory)
    fake = FakeLlm()

    original_generate = fake.generate_parsed

    def tracked_generate(**kwargs: Any) -> GeneratedArticleOutput:
        recording.open_count_at_llm = len(recording.open_sessions)
        for session in list(recording.open_sessions):
            assert not session.in_transaction()
        return original_generate(**kwargs)

    fake.generate_parsed = tracked_generate  # type: ignore[method-assign]

    run_article_generation(
        session_factory=recording,
        article_id=pending_article_with_live_context,
        llm_factory=lambda: fake,
    )

    row = _load_article(session_factory, pending_article_with_live_context)
    assert row.status == "completed"
    assert row.title == "适合发布的标题"
    assert row.content_markdown.startswith("## 直接回答")
    assert row.generation_started_at is not None
    assert row.generation_completed_at is not None
    assert row.error_summary is None

    assert len(fake.calls) == 1
    assert fake.calls[0]["response_format"] is GeneratedArticleOutput
    assert fake.calls[0]["temperature"] == 0
    assert recording.open_count_at_llm == 0

    run_article_generation(
        session_factory=session_factory,
        article_id=pending_article_with_live_context,
        llm_factory=lambda: fake,
    )
    assert len(fake.calls) == 1


def _record_sleeps(sleeps: list[float]):
    """注入到 run_article_generation 的异步退避 recorder（async sleep 语义）。"""

    async def _record(seconds: float) -> None:
        sleeps.append(seconds)

    return _record


def test_retryable_llm_error_retries_once_then_succeeds(
    session_factory, pending_article_with_live_context
):
    fake = SequencedLlm(
        [
            GenerateLlmError("timeout", retryable=True, code="timeout"),
            GeneratedArticleOutput(title="标题", content_markdown="正文"),
        ]
    )
    sleeps: list[float] = []
    run_article_generation(
        session_factory=session_factory,
        article_id=pending_article_with_live_context,
        llm_factory=lambda: fake,
        sleep=_record_sleeps(sleeps),
    )
    assert fake.call_count == 2
    assert sleeps == [2.0]  # 统一 transport retry 指数退避：第二次请求前等 2s
    assert _load_article(session_factory, pending_article_with_live_context).status == (
        "completed"
    )


def test_non_retryable_parse_error_does_not_retry(
    session_factory, pending_article_with_live_context
):
    fake = SequencedLlm(
        [GenerateLlmError("invalid", retryable=False, code="parse_error")]
    )
    run_article_generation(
        session_factory=session_factory,
        article_id=pending_article_with_live_context,
        llm_factory=lambda: fake,
    )
    article = _load_article(session_factory, pending_article_with_live_context)
    assert fake.call_count == 1
    assert article.status == "failed"
    assert article.error_summary is not None
    assert article.error_summary["message"] == "文章生成结果格式无效"
    assert article.error_summary["stage"] == "llm"
    assert article.error_summary["exc_type"] == "GenerateLlmError"
    assert article.error_summary["detail"] is not None
    assert article.generation_completed_at is not None


def test_retryable_llm_error_fails_after_budget(
    session_factory, pending_article_with_live_context
):
    fake = SequencedLlm(
        [
            GenerateLlmError("timeout", retryable=True, code="timeout"),
            GenerateLlmError("timeout", retryable=True, code="timeout"),
            GenerateLlmError("timeout", retryable=True, code="timeout"),
        ]
    )
    sleeps: list[float] = []
    run_article_generation(
        session_factory=session_factory,
        article_id=pending_article_with_live_context,
        llm_factory=lambda: fake,
        sleep=_record_sleeps(sleeps),
    )
    article = _load_article(session_factory, pending_article_with_live_context)
    # 统一 transport retry 预算 = GEO_GENERATE_LLM_MAX_ATTEMPTS 默认 3
    assert fake.call_count == 3
    assert sleeps == [2.0, 4.0]  # 指数退避：第 2 次前 2s、第 3 次前 4s
    assert article.status == "failed"
    assert article.error_summary is not None
    assert article.error_summary["message"] == "文章生成模型调用失败"
    assert article.error_summary["stage"] == "llm"
    assert article.error_summary["exc_type"] == "GenerateLlmError"


def test_non_retryable_llm_error_does_not_sleep_or_retry(
    session_factory, pending_article_with_live_context
):
    fake = SequencedLlm(
        [GenerateLlmError("invalid", retryable=False, code="parse_error")]
    )
    sleeps: list[float] = []
    run_article_generation(
        session_factory=session_factory,
        article_id=pending_article_with_live_context,
        llm_factory=lambda: fake,
        sleep=_record_sleeps(sleeps),
    )
    assert fake.call_count == 1
    assert sleeps == []  # 非 retryable 不等待不重试


def test_budget_from_settings_limits_retry_requests(
    session_factory, pending_article_with_live_context
):
    """文章生成预算受 settings.GEO_GENERATE_LLM_MAX_ATTEMPTS 控制（SPEC §8.1）。"""
    from types import SimpleNamespace

    fake = SequencedLlm(
        [
            GenerateLlmError("timeout", retryable=True, code="timeout"),
            GenerateLlmError("timeout", retryable=True, code="timeout"),
            GenerateLlmError("timeout", retryable=True, code="timeout"),
        ]
    )
    sleeps: list[float] = []
    run_article_generation(
        session_factory=session_factory,
        article_id=pending_article_with_live_context,
        llm_factory=lambda: fake,
        settings=SimpleNamespace(GEO_GENERATE_LLM_MAX_ATTEMPTS=2),
        sleep=_record_sleeps(sleeps),
    )
    article = _load_article(session_factory, pending_article_with_live_context)
    assert fake.call_count == 2  # 配置限制最多 2 次实际请求
    assert sleeps == [2.0]
    assert article.status == "failed"


def test_default_path_reads_global_max_attempts_config(
    session_factory, pending_article_with_live_context
):
    """不传 settings / max_attempts 时读取全局配置（默认 3），与迁移语义一致。"""
    fake = SequencedLlm(
        [
            GenerateLlmError("timeout", retryable=True, code="timeout"),
            GenerateLlmError("timeout", retryable=True, code="timeout"),
            GenerateLlmError("timeout", retryable=True, code="timeout"),
        ]
    )
    run_article_generation(
        session_factory=session_factory,
        article_id=pending_article_with_live_context,
        llm_factory=lambda: fake,
    )
    article = _load_article(session_factory, pending_article_with_live_context)
    assert fake.call_count == 3  # 全局 GEO_GENERATE_LLM_MAX_ATTEMPTS 默认 3
    assert article.status == "failed"


def test_invalid_budget_setting_fails_fast(
    session_factory, pending_article_with_live_context
):
    """配置预算 < 1 时 fail-fast 抛出，不进入重试循环。"""
    from types import SimpleNamespace

    fake = SequencedLlm(
        [
            GenerateLlmError("timeout", retryable=True, code="timeout"),
            GeneratedArticleOutput(title="标题", content_markdown="正文"),
        ]
    )

    with pytest.raises(ValueError, match="max_attempts 必须 >= 1"):
        run_article_generation(
            session_factory=session_factory,
            article_id=pending_article_with_live_context,
            llm_factory=lambda: fake,
            settings=SimpleNamespace(GEO_GENERATE_LLM_MAX_ATTEMPTS=0),
        )
    assert fake.call_count == 0


def test_llm_not_configured_fails_without_retry(
    session_factory, pending_article_with_live_context
):
    def boom() -> Any:
        raise GenerateLlmNotConfiguredError(
            f"missing config {SENSITIVE_KEY} {SENSITIVE_PROMPT}"
        )

    run_article_generation(
        session_factory=session_factory,
        article_id=pending_article_with_live_context,
        llm_factory=boom,
    )
    article = _load_article(session_factory, pending_article_with_live_context)
    assert article.status == "failed"
    assert article.error_summary is not None
    assert article.error_summary["message"] == "文章生成模型未配置"
    assert article.error_summary["stage"] == "llm"
    assert article.error_summary["exc_type"] == "GenerateLlmNotConfiguredError"
    assert SENSITIVE_KEY not in article.error_summary["message"]
    assert SENSITIVE_PROMPT not in article.error_summary["message"]
    assert SENSITIVE_KEY not in (article.error_summary.get("detail") or "")


def test_missing_live_guide_fails_with_public_message(
    session_factory, pending_article_without_guide
):
    fake = FakeLlm()
    run_article_generation(
        session_factory=session_factory,
        article_id=pending_article_without_guide,
        llm_factory=lambda: fake,
    )
    article = _load_article(session_factory, pending_article_without_guide)
    assert fake.calls == []
    assert article.status == "failed"
    assert article.error_summary is not None
    assert article.error_summary["message"] == "当前发布配置缺少可用文章骨架"
    assert article.error_summary["stage"] == "context"
    assert article.error_summary["exc_type"] == "ArticleGenerationContextError"


def test_unknown_exception_uses_generic_message_without_secrets(
    session_factory, pending_article_with_live_context
):
    class BoomLlm:
        calls: list[dict[str, Any]] = []

        def generate_parsed(self, **kwargs: Any) -> Any:
            self.calls.append(kwargs)
            raise RuntimeError(
                f"{SENSITIVE_PROMPT} {SENSITIVE_KEY} {SENSITIVE_UPSTREAM}"
            )

    fake = BoomLlm()
    run_article_generation(
        session_factory=session_factory,
        article_id=pending_article_with_live_context,
        llm_factory=lambda: fake,
    )
    article = _load_article(session_factory, pending_article_with_live_context)
    assert article.status == "failed"
    assert article.error_summary is not None
    assert article.error_summary["message"] == "文章生成失败"
    assert article.error_summary["stage"] == "pipeline"
    assert article.error_summary["exc_type"] == "RuntimeError"
    assert SENSITIVE_PROMPT not in article.error_summary["message"]
    assert SENSITIVE_KEY not in article.error_summary["message"]
    assert SENSITIVE_UPSTREAM not in article.error_summary["message"]
    # detail 经脱敏；API Key 形态不得残留
    assert SENSITIVE_KEY not in (article.error_summary.get("detail") or "")


def test_soft_delete_during_generation_leaves_cas_false(
    session_factory, pending_article_with_live_context, db: Session
):
    article_id = pending_article_with_live_context

    class SoftDeleteThenSucceedLlm:
        def __init__(self) -> None:
            self.calls: list[dict[str, Any]] = []

        def generate_parsed(self, **kwargs: Any) -> GeneratedArticleOutput:
            self.calls.append(kwargs)
            row = db.execute(
                select(GenerateArticle).where(GenerateArticle.id == article_id)
            ).scalar_one()
            article_repo.soft_delete_article(db, row)
            db.commit()
            return GeneratedArticleOutput(
                title="不应写入",
                content_markdown="不应写入正文",
            )

    fake = SoftDeleteThenSucceedLlm()
    run_article_generation(
        session_factory=session_factory,
        article_id=article_id,
        llm_factory=lambda: fake,
    )

    assert len(fake.calls) == 1
    row = _load_article_including_deleted(session_factory, article_id)
    assert row.is_deleted is True
    assert row.status == "generating"
    assert row.title is None
    assert row.content_markdown is None
    assert article_repo.get_by_id(db, article_id) is None


def test_sanitize_error_mapping_stable_and_truncated():
    from app.geo_generate.services.article_generation_context import (
        ArticleGenerationContextError,
    )

    assert (
        _sanitize_article_generation_error(
            ArticleGenerationContextError("当前发布配置缺少可用文章骨架")
        )
        == "当前发布配置缺少可用文章骨架"
    )
    long_msg = "x" * 600
    assert (
        len(
            _sanitize_article_generation_error(
                ArticleGenerationContextError(long_msg)
            )
        )
        == 500
    )
    assert (
        _sanitize_article_generation_error(GenerateLlmNotConfiguredError("cfg"))
        == "文章生成模型未配置"
    )
    assert (
        _sanitize_article_generation_error(
            GenerateLlmError("bad", retryable=False, code="parse_error")
        )
        == "文章生成结果格式无效"
    )
    assert (
        _sanitize_article_generation_error(
            GenerateLlmError("timeout", retryable=True, code="timeout")
        )
        == "文章生成模型调用失败"
    )
    assert (
        _sanitize_article_generation_error(
            RuntimeError(f"{SENSITIVE_PROMPT} {SENSITIVE_KEY}")
        )
        == "文章生成失败"
    )


def test_expected_failures_do_not_raise(
    session_factory, pending_article_with_live_context
):
    fake = SequencedLlm(
        [GenerateLlmError("invalid", retryable=False, code="parse_error")]
    )
    # 预期生成失败收尾后不再抛出
    run_article_generation(
        session_factory=session_factory,
        article_id=pending_article_with_live_context,
        llm_factory=lambda: fake,
    )
    assert (
        _load_article(session_factory, pending_article_with_live_context).status
        == "failed"
    )


def test_default_llm_factory_passes_failure_context(
    session_factory, pending_article_with_live_context, monkeypatch
):
    """回归：默认路径必须带 failure_context 调用 from_settings，不能 TypeError 成兜底失败。"""
    from app.core.llm_failure_log import LLMFailureSource
    from app.geo_generate.services import article_generation as pipeline
    from app.geo_generate.services.llm import GenerateLlm

    captured: dict[str, Any] = {}

    class OkLlm:
        def generate_parsed(self, **kwargs: Any) -> GeneratedArticleOutput:
            return GeneratedArticleOutput(
                title="默认工厂标题",
                content_markdown="默认工厂正文",
            )

    def fake_from_settings(
        cls,
        settings=None,
        *,
        failure_context,
        failure_sink=None,
    ):
        captured["failure_context"] = failure_context
        captured["failure_sink"] = failure_sink
        return OkLlm()

    monkeypatch.setattr(
        GenerateLlm,
        "from_settings",
        classmethod(fake_from_settings),
    )
    monkeypatch.setattr(
        pipeline,
        "build_llm_failure_sink",
        lambda settings=None: "sink-marker",
        raising=False,
    )

    run_article_generation(
        session_factory=session_factory,
        article_id=pending_article_with_live_context,
    )

    article = _load_article(session_factory, pending_article_with_live_context)
    assert article.status == "completed"
    assert article.error_summary is None
    ctx = captured["failure_context"]
    assert ctx.source is LLMFailureSource.GEO_GENERATE_ARTICLE_GENERATION
    assert ctx.operation == "generate_article"
    assert ctx.biz_type == "article"
    assert ctx.biz_id == str(pending_article_with_live_context)
    assert ctx.project_id == article.project_id
    assert captured["failure_sink"] == "sink-marker"
