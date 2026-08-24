"""作品新增/导入 LLM 域名分类：公共分类函数与 create_works 集成测试。"""

from __future__ import annotations

import json
from datetime import datetime, timezone

from sqlalchemy import select

from app.geo_monitoring.agents.llm import (
    AgentLLMFailure,
    AgentLLMRequest,
    AgentLLMResult,
)
from app.geo_monitoring.agents.schemas import (
    DomainSourceTypeLLMItem,
    DomainSourceTypeLLMOutput,
)
from app.geo_monitoring.models import DomainSourceType, TrackedWork
from app.geo_monitoring.services import work_citation_tracking
from app.geo_monitoring.services.domain_source_types import (
    CLASSIFIER_VERSION,
    classify_domains_for_work_creation,
)
from app.geo_monitoring.work_citation_schemas import TrackedWorkCreateInput


class FakeLLMClient:
    """固定把每个域名分类为 news_media 的 fake LLM。"""

    def __init__(self) -> None:
        self.calls: list[AgentLLMRequest] = []

    async def generate_structured(
        self, request: AgentLLMRequest
    ) -> AgentLLMResult | AgentLLMFailure:
        self.calls.append(request)
        items = [
            DomainSourceTypeLLMItem(domain=item["domain"], source_type="news_media")
            for item in json.loads(request.variables["items_json"])
        ]
        return AgentLLMResult(
            parsed=DomainSourceTypeLLMOutput(items=items),
            prompt_version="1.2.0",
            input_metadata={},
            model="fake-model",
            prompt_tokens=None,
            completion_tokens=None,
            raw_text="",
        )


class FailingLLMClient:
    """总是失败的 fake LLM。"""

    async def generate_structured(
        self, request: AgentLLMRequest
    ) -> AgentLLMResult | AgentLLMFailure:
        return AgentLLMFailure(
            error_code="provider_error",
            error_message="llm down",
            prompt_version="1.2.0",
            input_metadata={},
            raw_text=None,
            repair_attempted=False,
        )


def test_work_domain_classify_calls_llm_once_for_multiple_unknown_domains(
    session_factory, project_id
) -> None:
    fake = FakeLLMClient()
    with session_factory() as db:
        result = classify_domains_for_work_creation(
            db,
            project_id,
            {
                "unknown-a.example.com": ["文章甲"],
                "unknown-b.example.com": ["文章乙"],
            },
            llm_client=fake,
        )
    assert len(fake.calls) == 1
    payload_domains = {
        item["domain"]
        for item in json.loads(fake.calls[0].variables["items_json"])
    }
    assert payload_domains == {"unknown-a.example.com", "unknown-b.example.com"}
    assert result.by_domain["unknown-a.example.com"] == ("news_media", CLASSIFIER_VERSION)
    assert result.llm_classified_count == 2
    assert result.model_name == "fake-model"


def test_work_domain_classify_writes_cache_with_llm_source(
    session_factory, project_id
) -> None:
    fake = FakeLLMClient()
    with session_factory() as db:
        classify_domains_for_work_creation(
            db, project_id, {"cached-new.example.com": ["文章"]}, llm_client=fake
        )
        row = db.execute(
            select(DomainSourceType).where(
                DomainSourceType.domain == "cached-new.example.com"
            )
        ).scalar_one()
    assert row.source_type == "news_media"
    assert row.classification_source == "llm"
    assert row.classifier_version == CLASSIFIER_VERSION
    assert row.model_name == "fake-model"


def test_work_domain_classify_llm_failure_degrades_to_other(
    session_factory, project_id
) -> None:
    with session_factory() as db:
        result = classify_domains_for_work_creation(
            db, project_id, {"down.example.com": ["文章"]}, llm_client=FailingLLMClient()
        )
        row = db.execute(
            select(DomainSourceType).where(DomainSourceType.domain == "down.example.com")
        ).scalar_one_or_none()
    assert result.by_domain["down.example.com"] == ("other", None)
    assert result.degraded_count == 1
    assert result.degraded_domains == ("down.example.com",)
    assert row is None  # 失败域名不写缓存


def test_work_domain_classify_skips_llm_when_all_domains_resolved(
    session_factory, project_id
) -> None:
    with session_factory() as db:
        db.add(
            DomainSourceType(
                domain="cached.example.com",
                source_type="other",
                classification_source="llm",
                classifier_version=CLASSIFIER_VERSION,
                model_name="m",
                classified_at=datetime.now(timezone.utc),
            )
        )
        db.commit()

    fake = FakeLLMClient()
    with session_factory() as db:
        result = classify_domains_for_work_creation(
            db,
            project_id,
            {
                "cached.example.com": ["缓存 other 命中"],
                "bilibili.com": ["规则命中"],
            },
            llm_client=fake,
        )
    assert fake.calls == []  # 缓存 other 命中 + 规则命中都不触发 LLM
    assert result.by_domain["cached.example.com"] == ("other", CLASSIFIER_VERSION)
    assert result.by_domain["bilibili.com"] == ("content_social", None)
    assert result.llm_classified_count == 0


def test_work_domain_classify_reconciles_parent_domain(session_factory, project_id) -> None:
    class ParentLLMClient:
        async def generate_structured(
            self, request: AgentLLMRequest
        ) -> AgentLLMResult | AgentLLMFailure:
            return AgentLLMResult(
                parsed=DomainSourceTypeLLMOutput(
                    items=[
                        DomainSourceTypeLLMItem(
                            domain="toutiao.com", source_type="content_social"
                        ),
                    ]
                ),
                prompt_version="1.2.0",
                input_metadata={},
                model="fake-model",
                prompt_tokens=None,
                completion_tokens=None,
                raw_text="",
            )

    with session_factory() as db:
        result = classify_domains_for_work_creation(
            db, project_id, {"m.toutiao.com": ["文章"]}, llm_client=ParentLLMClient()
        )
    assert result.by_domain["m.toutiao.com"] == ("content_social", CLASSIFIER_VERSION)
    assert result.degraded_count == 0


# ---------------------------------------------------------------------------
# create_works 集成：请求内同步分类、回写与开关
# ---------------------------------------------------------------------------


def _enable_llm_source_classify(monkeypatch) -> None:
    from app.core.config import get_settings

    monkeypatch.setenv("WORK_TRACKING_LLM_SOURCE_CLASSIFY_ENABLED", "true")
    get_settings.cache_clear()


def test_create_works_classifies_unknown_domain_via_llm_and_writes_cache(
    session_factory, project_id, monkeypatch
) -> None:
    _enable_llm_source_classify(monkeypatch)
    with session_factory() as db:
        result = work_citation_tracking.create_works(
            db,
            project_id,
            [TrackedWorkCreateInput(title="文章甲", url="https://llm-new.example.com/a")],
            llm_client=FakeLLMClient(),
        )
        item = result["items"][0]
        assert item["source_type"] == "news_media"
        work = db.execute(
            select(TrackedWork).where(TrackedWork.project_id == project_id)
        ).scalar_one()
        assert work.source_type == "news_media"
        assert work.source_classifier_version == CLASSIFIER_VERSION
        cache_row = db.execute(
            select(DomainSourceType).where(DomainSourceType.domain == "llm-new.example.com")
        ).scalar_one()
        assert cache_row.classification_source == "llm"


def test_create_works_skips_llm_when_switch_disabled(
    session_factory, project_id, monkeypatch
) -> None:
    from app.core.config import get_settings

    # 显式关闭并清缓存，避免前一用例开启态快照残留（无 client fixture 的 teardown 清缓存）
    monkeypatch.setenv("WORK_TRACKING_LLM_SOURCE_CLASSIFY_ENABLED", "false")
    get_settings.cache_clear()
    fake = FakeLLMClient()
    with session_factory() as db:
        result = work_citation_tracking.create_works(
            db,
            project_id,
            [TrackedWorkCreateInput(title="文章乙", url="https://switch-off.example.com/a")],
            llm_client=fake,
        )
        assert result["items"][0]["source_type"] == "other"
        assert fake.calls == []  # 开关关闭（conftest 默认 false）不调 LLM


def test_create_works_llm_failure_keeps_other_and_creates_work(
    session_factory, project_id, monkeypatch
) -> None:
    _enable_llm_source_classify(monkeypatch)
    with session_factory() as db:
        result = work_citation_tracking.create_works(
            db,
            project_id,
            [TrackedWorkCreateInput(title="文章丙", url="https://llm-down.example.com/a")],
            llm_client=FailingLLMClient(),
        )
        assert result["items"][0]["source_type"] == "other"
        assert result["created_count"] == 1  # 作品照常创建
