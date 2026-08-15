"""文章生成流水线：认领 → 实时上下文 → Prompt → LLM（transport retry）→ 条件收尾。

流水线为 async 核心：LLM await 期间不得持有任何数据库事务；fake LLM 的
``generate_text`` 返回文章 JSON 文本，由流水线解析为 ``GeneratedArticleOutput``。
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from datetime import timedelta
from typing import Any

import anyio
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.timezone import now_store
from app.geo_generate.models import GenerateArticle, SkeletonAnalysisRun, SkeletonArticleGuide
from app.geo_generate.repositories import articles as article_repo
from app.geo_generate.services.article_generation import (  # noqa: E402
    _sanitize_article_generation_error,
    run_article_generation,
)
from app.geo_generate.services.llm import (
    GenerateLlmError,
    GenerateLlmNotConfiguredError,
)
from app.geo_monitoring.models import Brand, MonitorProject

SENSITIVE_PROMPT = "SENSITIVE_PROMPT_DO_NOT_LEAK"
SENSITIVE_KEY = "sk-secret-key-should-not-appear"
SENSITIVE_UPSTREAM = "upstream raw body with secrets"


def _output_json(
    *, title: str = "适合发布的标题", content_markdown: str = "## 直接回答\n\n正文"
) -> str:
    """fake LLM 返回的文章 JSON 文本（与系统提示要求的字段一致）。"""
    return json.dumps(
        {"title": title, "content_markdown": content_markdown},
        ensure_ascii=False,
    )


class FakeLlm:
    """async fake：generate_text 返回文章 JSON；记录请求与关闭次数。"""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.close_count = 0

    async def generate_text(self, request: Any, *, failure_context: Any) -> str:
        self.calls.append(
            {
                "system_prompt": request.system_prompt,
                "user_prompt": request.user_prompt,
                "temperature": request.temperature,
                "response_format": request.response_format,
                "response_model": request.response_model,
                "failure_context": failure_context,
            }
        )
        return _output_json()

    async def aclose(self) -> None:
        self.close_count += 1

    async def __aenter__(self) -> FakeLlm:
        return self

    async def __aexit__(self, *args: Any) -> None:
        await self.aclose()


class SequencedLlm:
    def __init__(self, outcomes: list[Any]) -> None:
        self._outcomes = list(outcomes)
        self.calls: list[dict[str, Any]] = []
        self.close_count = 0

    @property
    def call_count(self) -> int:
        return len(self.calls)

    async def generate_text(self, request: Any, *, failure_context: Any) -> str:
        self.calls.append({"request": request, "failure_context": failure_context})
        if not self._outcomes:
            raise AssertionError("SequencedLlm exhausted")
        outcome = self._outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    async def aclose(self) -> None:
        self.close_count += 1

    async def __aenter__(self) -> SequencedLlm:
        return self

    async def __aexit__(self, *args: Any) -> None:
        await self.aclose()


def _async_factory(llm: Any) -> Callable[[], Awaitable[Any]]:
    """把 fake LLM 包成零参数 async 工厂，符合 llm_factory 注入协议。"""

    async def _build() -> Any:
        return llm

    return _build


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


@pytest.mark.anyio
async def test_pipeline_claims_generates_and_completes(
    session_factory, pending_article_with_live_context
):
    recording = RecordingSessionFactory(session_factory)
    fake = FakeLlm()

    original_generate = fake.generate_text

    async def tracked_generate(request: Any, *, failure_context: Any) -> str:
        recording.open_count_at_llm = len(recording.open_sessions)
        for session in list(recording.open_sessions):
            assert not session.in_transaction()
        return await original_generate(request, failure_context=failure_context)

    fake.generate_text = tracked_generate  # type: ignore[method-assign]

    outcome = await run_article_generation(
        session_factory=recording,
        article_id=pending_article_with_live_context,
        llm_factory=_async_factory(fake),
    )
    assert outcome == "succeeded"

    row = _load_article(session_factory, pending_article_with_live_context)
    assert row.status == "completed"
    assert row.title == "适合发布的标题"
    assert row.content_markdown.startswith("## 直接回答")
    assert row.generation_started_at is not None
    assert row.generation_completed_at is not None
    assert row.error_summary is None

    assert len(fake.calls) == 1
    assert fake.calls[0]["temperature"] == 0
    # 纯文本请求：不注入 JSON Schema；结构化解析由流水线负责
    assert fake.calls[0]["response_format"] is None
    assert fake.calls[0]["response_model"] is None
    assert fake.calls[0]["failure_context"].biz_id == str(
        pending_article_with_live_context
    )
    assert recording.open_count_at_llm == 0
    # 实例由本调用链恰好关闭一次
    assert fake.close_count == 1

    # 已完成文章再次执行：认领跳过，不再调用 LLM
    outcome = await run_article_generation(
        session_factory=session_factory,
        article_id=pending_article_with_live_context,
        llm_factory=_async_factory(fake),
    )
    assert outcome == "skipped"
    assert len(fake.calls) == 1
    assert fake.close_count == 1


@pytest.mark.anyio
async def test_llm_await_yields_event_loop_before_release(
    session_factory, pending_article_with_live_context
):
    """心跳测试：LLM 未释放时 heartbeat 已执行，证明 pipeline 真 await、无同步 SDK 阻塞。

    fake LLM 的 ``generate_text`` 等待 release 事件；heartbeat 只让出一次事件循环
    （``await anyio.sleep(0)``）后置位。若 pipeline 同步阻塞（不 await LLM），
    heartbeat 永远无法执行，事件不会置位，用例超时失败。
    """

    release = anyio.Event()

    class BlockingUntilHeartbeatLlm:
        def __init__(self) -> None:
            self.calls = 0

        async def generate_text(self, request: Any, *, failure_context: Any) -> str:
            self.calls += 1
            await release.wait()  # 等 heartbeat 置位后才返回
            return _output_json()

        async def aclose(self) -> None:
            pass

        async def __aenter__(self) -> BlockingUntilHeartbeatLlm:
            return self

        async def __aexit__(self, *args: Any) -> None:
            pass

    heartbeat_ran = False

    async def heartbeat() -> None:
        nonlocal heartbeat_ran
        await anyio.sleep(0)  # 只让出一次事件循环
        heartbeat_ran = True
        # 置位前 LLM 仍被阻塞（未释放），证明 heartbeat 在 LLM 期间执行
        assert not release.is_set()
        release.set()

    fake = BlockingUntilHeartbeatLlm()

    async with anyio.create_task_group() as tg:
        tg.start_soon(heartbeat)
        outcome = await run_article_generation(
            session_factory=session_factory,
            article_id=pending_article_with_live_context,
            llm_factory=_async_factory(fake),
        )

    assert outcome == "succeeded"
    assert heartbeat_ran is True
    assert fake.calls == 1


def _record_sleeps(sleeps: list[float]):
    """注入到 run_article_generation 的异步退避 recorder（async sleep 语义）。"""

    async def _record(seconds: float) -> None:
        sleeps.append(seconds)

    return _record


@pytest.mark.anyio
async def test_retryable_llm_error_retries_once_then_succeeds(
    session_factory, pending_article_with_live_context
):
    fake = SequencedLlm(
        [
            GenerateLlmError("timeout", retryable=True, code="timeout"),
            _output_json(title="标题", content_markdown="正文"),
        ]
    )
    sleeps: list[float] = []
    outcome = await run_article_generation(
        session_factory=session_factory,
        article_id=pending_article_with_live_context,
        llm_factory=_async_factory(fake),
        sleep=_record_sleeps(sleeps),
    )
    assert outcome == "succeeded"
    assert fake.call_count == 2
    assert sleeps == [2.0]  # 统一 transport retry 指数退避：第二次请求前等 2s
    assert _load_article(session_factory, pending_article_with_live_context).status == (
        "completed"
    )


@pytest.mark.anyio
async def test_non_retryable_parse_error_does_not_retry(
    session_factory, pending_article_with_live_context
):
    fake = SequencedLlm(
        [
            GenerateLlmError(
                "invalid",
                retryable=False,
                code="parse_error",
                detail="schema mismatch",
            )
        ]
    )
    outcome = await run_article_generation(
        session_factory=session_factory,
        article_id=pending_article_with_live_context,
        llm_factory=_async_factory(fake),
    )
    assert outcome == "failed"
    article = _load_article(session_factory, pending_article_with_live_context)
    assert fake.call_count == 1
    assert article.status == "failed"
    assert article.error_summary is not None
    assert article.error_summary["message"] == "文章生成结果格式无效"
    assert article.error_summary["stage"] == "llm"
    assert article.error_summary["exc_type"] == "GenerateLlmError"
    assert article.error_summary["detail"] is not None
    assert article.generation_completed_at is not None


@pytest.mark.anyio
async def test_pipeline_parse_error_from_invalid_json_does_not_retry(
    session_factory, pending_article_with_live_context
):
    """LLM 文本输出不是合法文章 JSON 时由流水线解析并落非 retryable parse_error。"""

    class InvalidJsonLlm:
        def __init__(self) -> None:
            self.calls = 0

        async def generate_text(self, request: Any, *, failure_context: Any) -> str:
            self.calls += 1
            return "不是 JSON 输出"

        async def report_business_failure(self, **kwargs: Any) -> None:
            pass

        async def aclose(self) -> None:
            pass

        async def __aenter__(self) -> InvalidJsonLlm:
            return self

        async def __aexit__(self, *args: Any) -> None:
            pass

    fake = InvalidJsonLlm()
    sleeps: list[float] = []
    outcome = await run_article_generation(
        session_factory=session_factory,
        article_id=pending_article_with_live_context,
        llm_factory=_async_factory(fake),
        sleep=_record_sleeps(sleeps),
    )
    assert outcome == "failed"
    assert fake.calls == 1
    assert sleeps == []  # 非 retryable 不等待不重试
    article = _load_article(session_factory, pending_article_with_live_context)
    assert article.status == "failed"
    assert article.error_summary is not None
    assert article.error_summary["message"] == "文章生成结果格式无效"
    assert article.error_summary["stage"] == "llm"


@pytest.mark.anyio
async def test_retryable_llm_error_fails_after_budget(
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
    outcome = await run_article_generation(
        session_factory=session_factory,
        article_id=pending_article_with_live_context,
        llm_factory=_async_factory(fake),
        sleep=_record_sleeps(sleeps),
    )
    assert outcome == "failed"
    article = _load_article(session_factory, pending_article_with_live_context)
    # 统一 transport retry 预算 = GEO_GENERATE_LLM_MAX_ATTEMPTS 默认 3
    assert fake.call_count == 3
    assert sleeps == [2.0, 4.0]  # 指数退避：第 2 次前 2s、第 3 次前 4s
    assert article.status == "failed"
    assert article.error_summary is not None
    assert article.error_summary["message"] == "文章生成模型调用失败"
    assert article.error_summary["stage"] == "llm"
    assert article.error_summary["exc_type"] == "GenerateLlmError"
    # 失败路径同样由本调用链恰好关闭一次
    assert fake.close_count == 1


@pytest.mark.anyio
async def test_non_retryable_llm_error_does_not_sleep_or_retry(
    session_factory, pending_article_with_live_context
):
    fake = SequencedLlm(
        [GenerateLlmError("invalid", retryable=False, code="parse_error")]
    )
    sleeps: list[float] = []
    await run_article_generation(
        session_factory=session_factory,
        article_id=pending_article_with_live_context,
        llm_factory=_async_factory(fake),
        sleep=_record_sleeps(sleeps),
    )
    assert fake.call_count == 1
    assert sleeps == []  # 非 retryable 不等待不重试


@pytest.mark.anyio
async def test_budget_from_settings_limits_retry_requests(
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
    outcome = await run_article_generation(
        session_factory=session_factory,
        article_id=pending_article_with_live_context,
        llm_factory=_async_factory(fake),
        settings=SimpleNamespace(GEO_GENERATE_LLM_MAX_ATTEMPTS=2),
        sleep=_record_sleeps(sleeps),
    )
    assert outcome == "failed"
    article = _load_article(session_factory, pending_article_with_live_context)
    assert fake.call_count == 2  # 配置限制最多 2 次实际请求
    assert sleeps == [2.0]
    assert article.status == "failed"


@pytest.mark.anyio
async def test_default_path_reads_global_max_attempts_config(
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
    await run_article_generation(
        session_factory=session_factory,
        article_id=pending_article_with_live_context,
        llm_factory=_async_factory(fake),
    )
    article = _load_article(session_factory, pending_article_with_live_context)
    assert fake.call_count == 3  # 全局 GEO_GENERATE_LLM_MAX_ATTEMPTS 默认 3
    assert article.status == "failed"


@pytest.mark.anyio
async def test_invalid_budget_setting_fails_fast(
    session_factory, pending_article_with_live_context
):
    """配置预算 < 1 时 fail-fast 抛出，不进入重试循环。"""
    from types import SimpleNamespace

    fake = SequencedLlm(
        [
            GenerateLlmError("timeout", retryable=True, code="timeout"),
            _output_json(title="标题", content_markdown="正文"),
        ]
    )

    with pytest.raises(ValueError, match="max_attempts 必须 >= 1"):
        await run_article_generation(
            session_factory=session_factory,
            article_id=pending_article_with_live_context,
            llm_factory=_async_factory(fake),
            settings=SimpleNamespace(GEO_GENERATE_LLM_MAX_ATTEMPTS=0),
        )
    assert fake.call_count == 0


@pytest.mark.anyio
async def test_llm_not_configured_fails_without_retry(
    session_factory, pending_article_with_live_context
):
    async def boom() -> Any:
        raise GenerateLlmNotConfiguredError(
            f"missing config {SENSITIVE_KEY} {SENSITIVE_PROMPT}"
        )

    outcome = await run_article_generation(
        session_factory=session_factory,
        article_id=pending_article_with_live_context,
        llm_factory=boom,
    )
    assert outcome == "failed"
    article = _load_article(session_factory, pending_article_with_live_context)
    assert article.status == "failed"
    assert article.error_summary is not None
    assert article.error_summary["message"] == "文章生成模型未配置"
    assert article.error_summary["stage"] == "llm"
    assert article.error_summary["exc_type"] == "GenerateLlmNotConfiguredError"
    assert SENSITIVE_KEY not in article.error_summary["message"]
    assert SENSITIVE_PROMPT not in article.error_summary["message"]
    assert SENSITIVE_KEY not in (article.error_summary.get("detail") or "")


@pytest.mark.anyio
async def test_missing_live_guide_fails_with_public_message(
    session_factory, pending_article_without_guide
):
    fake = FakeLlm()
    outcome = await run_article_generation(
        session_factory=session_factory,
        article_id=pending_article_without_guide,
        llm_factory=_async_factory(fake),
    )
    assert outcome == "failed"
    article = _load_article(session_factory, pending_article_without_guide)
    assert fake.calls == []
    assert article.status == "failed"
    assert article.error_summary is not None
    assert article.error_summary["message"] == "当前发布配置缺少可用文章骨架"
    assert article.error_summary["stage"] == "context"
    assert article.error_summary["exc_type"] == "ArticleGenerationContextError"


@pytest.mark.anyio
async def test_unknown_exception_uses_generic_message_without_secrets(
    session_factory, pending_article_with_live_context
):
    class BoomLlm:
        calls: list[dict[str, Any]] = []

        async def generate_text(self, request: Any, *, failure_context: Any) -> str:
            self.calls.append({"request": request})
            raise RuntimeError(
                f"{SENSITIVE_PROMPT} {SENSITIVE_KEY} {SENSITIVE_UPSTREAM}"
            )

        async def aclose(self) -> None:
            pass

        async def __aenter__(self) -> BoomLlm:
            return self

        async def __aexit__(self, *args: Any) -> None:
            pass

    fake = BoomLlm()
    outcome = await run_article_generation(
        session_factory=session_factory,
        article_id=pending_article_with_live_context,
        llm_factory=_async_factory(fake),
    )
    assert outcome == "failed"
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


@pytest.mark.anyio
async def test_soft_delete_during_generation_leaves_cas_false(
    session_factory, pending_article_with_live_context, db: Session
):
    article_id = pending_article_with_live_context

    class SoftDeleteThenSucceedLlm:
        def __init__(self) -> None:
            self.calls: list[dict[str, Any]] = []

        async def generate_text(self, request: Any, *, failure_context: Any) -> str:
            self.calls.append({"request": request})
            row = db.execute(
                select(GenerateArticle).where(GenerateArticle.id == article_id)
            ).scalar_one()
            article_repo.soft_delete_article(db, row)
            db.commit()
            return _output_json(title="不应写入", content_markdown="不应写入正文")

        async def aclose(self) -> None:
            pass

        async def __aenter__(self) -> SoftDeleteThenSucceedLlm:
            return self

        async def __aexit__(self, *args: Any) -> None:
            pass

    fake = SoftDeleteThenSucceedLlm()
    outcome = await run_article_generation(
        session_factory=session_factory,
        article_id=article_id,
        llm_factory=_async_factory(fake),
    )
    assert outcome == "succeeded"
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


@pytest.mark.anyio
async def test_expected_failures_do_not_raise(
    session_factory, pending_article_with_live_context
):
    fake = SequencedLlm(
        [GenerateLlmError("invalid", retryable=False, code="parse_error")]
    )
    # 预期生成失败收尾后不再抛出
    outcome = await run_article_generation(
        session_factory=session_factory,
        article_id=pending_article_with_live_context,
        llm_factory=_async_factory(fake),
    )
    assert outcome == "failed"
    assert (
        _load_article(session_factory, pending_article_with_live_context).status
        == "failed"
    )


@pytest.mark.anyio
async def test_default_llm_factory_passes_failure_context(
    session_factory, pending_article_with_live_context, monkeypatch
):
    """回归：默认路径必须带 failure_context 调用 from_settings，不能 TypeError 成兜底失败。"""
    from app.core.llm_failure_log import LLMFailureSource
    from app.geo_generate.services import article_generation as pipeline
    from app.geo_generate.services.llm import AsyncGenerateLlm

    captured: dict[str, Any] = {}

    class OkLlm:
        async def generate_text(self, request: Any, *, failure_context: Any) -> str:
            return _output_json(title="默认工厂标题", content_markdown="默认工厂正文")

        async def aclose(self) -> None:
            pass

        async def __aenter__(self) -> OkLlm:
            return self

        async def __aexit__(self, *args: Any) -> None:
            pass

    async def fake_from_settings(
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
        AsyncGenerateLlm,
        "from_settings",
        classmethod(fake_from_settings),
    )
    monkeypatch.setattr(
        pipeline,
        "build_llm_failure_sink",
        lambda settings=None: "sink-marker",
        raising=False,
    )

    outcome = await run_article_generation(
        session_factory=session_factory,
        article_id=pending_article_with_live_context,
    )
    assert outcome == "succeeded"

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
