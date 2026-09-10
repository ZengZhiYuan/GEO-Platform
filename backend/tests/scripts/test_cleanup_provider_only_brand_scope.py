from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import event

from app.core.id_generator_runtime import next_segment_id
from app.geo_monitoring.observation_models import (
    BrandSentimentPhrase,
    ObservationAnalysisState,
    ObservationBrand,
    RunBrandScope,
)

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import cleanup_provider_only_brand_scope as patch


def seed(db, *, role="provider_only", key="地铁A口", run_id=1):
    scope = RunBrandScope(
        id=next_segment_id(), run_id=run_id, brand_identity_id=next_segment_id(),
        brand_key_snapshot=key, display_name_snapshot="不能用这个字段判断",
        brand_role=role, is_configured=role != "provider_only", is_active=True,
    )
    fact = ObservationBrand(
        id=next_segment_id(), observation_id=next_segment_id(),
        run_brand_scope_id=scope.id, is_mentioned=True, mention_count=1,
    )
    state = ObservationAnalysisState(
        id=next_segment_id(), observation_id=fact.observation_id,
        observation_brand_id=fact.id, analyzer_code="sentiment", status="success",
    )
    phrase = BrandSentimentPhrase(
        id=next_segment_id(), observation_brand_id=fact.id, sentiment="positive",
        raw_phrase="便利", normalized_phrase="便利", evidence_text="交通便利", confidence=1,
    )
    shared_state = ObservationAnalysisState(
        id=next_segment_id(), observation_id=fact.observation_id,
        observation_brand_id=None, analyzer_code="brand", status="success",
    )
    db.add_all([scope, fact, state, phrase, shared_state])
    db.commit()
    return scope, fact, state, phrase, shared_state


async def reject(keys):
    return [patch.BrandVerdict(brand_key_snapshot=key, verdict="delete", reason="交通位置") for key in keys]


def test_default_dry_run_and_exact_scope_cleanup(db, session_factory):
    bad = seed(db)
    target = seed(db, role="target")
    competitor = seed(db, role="competitor")
    good = seed(db, key="故宫博物院")
    unknown = seed(db, key="无法确认")
    other_run = seed(db, run_id=2)
    records = []

    async def classify(keys):
        return [patch.BrandVerdict(
            brand_key_snapshot=key,
            verdict={"故宫博物院": "keep", "无法确认": "uncertain"}.get(key, "delete"),
            reason="判定依据",
        ) for key in reversed(keys)]

    result = asyncio.run(patch.run(
        session_factory=session_factory, classify=classify, emit=records.append,
        run_id=1, batch_size=1,
    ))
    assert result["planned_scope_deletes"] == 1
    assert result["deleted_scopes"] == 0
    assert len([r for r in records if r["event"] == "decision"]) == 3
    with session_factory() as check:
        assert check.get(RunBrandScope, bad[0].id) is not None

    result = asyncio.run(patch.run(
        session_factory=session_factory, classify=classify, emit=records.append,
        run_id=1, batch_size=1, apply=True,
    ))
    assert result["deleted_scopes"] == 1
    assert result["deleted_facts"] == 1
    assert result["deleted_states"] == 1
    assert result["deleted_phrases"] == 1
    with session_factory() as check:
        for row in bad[:4]:
            assert check.get(type(row), row.id) is None
        for rows in (target, competitor, good, unknown, other_run):
            for row in rows:
                assert check.get(type(row), row.id) is not None
        assert check.get(ObservationAnalysisState, bad[4].id) is not None


def test_all_deletes_rollback_when_second_scope_delete_fails(db, session_factory):
    rows = [seed(db), seed(db)]
    engine = session_factory.kw["bind"]
    deletions = 0

    def fail_second(conn, cursor, statement, parameters, context, executemany):
        nonlocal deletions
        if statement.startswith("DELETE FROM geo_run_brand_scope"):
            deletions += 1
            if deletions == 2:
                raise RuntimeError("injected database failure")

    event.listen(engine, "before_cursor_execute", fail_second)
    try:
        with pytest.raises(RuntimeError, match="injected"):
            asyncio.run(patch.run(
                session_factory=session_factory, classify=reject, emit=lambda _: None,
                apply=True, batch_size=1, llm_batch_size=1,
            ))
    finally:
        event.remove(engine, "before_cursor_execute", fail_second)
    with session_factory() as check:
        for group in rows:
            for row in group:
                assert check.get(type(row), row.id) is not None


@pytest.mark.parametrize("field,value", [("brand_role", "competitor"), ("brand_key_snapshot", "故宫博物院")])
def test_llm_runs_outside_db_transaction_and_changed_snapshot_aborts(db, session_factory, field, value):
    rows = seed(db)
    db.close()

    async def change_during_llm(key):
        with session_factory.begin() as writer:
            setattr(writer.get(RunBrandScope, rows[0].id), field, value)
        return await reject(key)

    with pytest.raises(RuntimeError, match="scope_changed"):
        asyncio.run(patch.run(
            session_factory=session_factory, classify=change_during_llm,
            emit=lambda _: None, apply=True,
        ))
    with session_factory() as check:
        for row in rows:
            assert check.get(type(row), row.id) is not None


def test_llm_failure_keeps_row_and_does_not_log_exception_secrets(db, session_factory):
    rows = seed(db)
    records = []

    async def broken(key):
        raise TimeoutError("secret-must-not-appear")

    result = asyncio.run(patch.run(
        session_factory=session_factory, classify=broken, emit=records.append, apply=True,
    ))
    assert result["deleted_scopes"] == 0
    assert result["llm_errors"] == 1
    assert "secret-must-not-appear" not in json.dumps(records)
    with session_factory() as check:
        assert check.get(RunBrandScope, rows[0].id) is not None


def test_missing_dependents_and_repeat_apply_are_safe(db, session_factory):
    empty = seed(db)
    no_analysis = seed(db)
    for row in (*empty[1:4], *no_analysis[2:4]):
        db.delete(row)
    db.commit()
    result = asyncio.run(patch.run(
        session_factory=session_factory, classify=reject, emit=lambda _: None, apply=True,
    ))
    assert result["deleted_scopes"] == 2
    assert result["deleted_facts"] == 1
    assert result["deleted_states"] == result["deleted_phrases"] == 0
    repeated = asyncio.run(patch.run(
        session_factory=session_factory, classify=reject, emit=lambda _: None, apply=True,
    ))
    assert repeated["scanned"] == repeated["deleted_scopes"] == 0


def test_large_fact_set_is_fully_deleted(db, session_factory):
    rows = seed(db)
    db.add_all([
        ObservationBrand(
            id=next_segment_id(), observation_id=next_segment_id(),
            run_brand_scope_id=rows[0].id, is_mentioned=False,
        )
        for _ in range(500)
    ])
    db.commit()
    result = asyncio.run(patch.run(
        session_factory=session_factory, classify=reject, emit=lambda _: None, apply=True,
    ))
    assert result["deleted_facts"] == 501
    assert result["deleted_scopes"] == 1
    with session_factory() as check:
        assert check.query(ObservationBrand).count() == 0


def test_audit_write_failure_prevents_all_deletes(db, session_factory):
    rows = seed(db)

    def cannot_write(record):
        raise OSError("disk full")

    with pytest.raises(OSError):
        asyncio.run(patch.run(
            session_factory=session_factory, classify=reject, emit=cannot_write, apply=True,
        ))
    with session_factory() as check:
        for row in rows:
            assert check.get(type(row), row.id) is not None


@pytest.mark.parametrize("content,finish,valid", [
    ('{"results":[{"brand_key_snapshot":"地铁A口","verdict":"delete","reason":"位置"}]}', "stop", True),
    ('{"results":[{"brand_key_snapshot":"其他名称","verdict":"delete","reason":"位置"}]}', "stop", False),
    ('{"results":[{"brand_key_snapshot":"地铁A口","verdict":"delete","reason":"位置"}]}', "length", False),
    ('{"results":[{"brand_key_snapshot":"地铁A口","verdict":false,"reason":"位置"}]}', "stop", False),
    ('not json', "stop", False),
])
def test_structured_llm_response_validation(content, finish, valid):
    class Transport:
        async def create_chat_completion(self, **kwargs):
            assert json.loads(kwargs["messages"][1]["content"]) == {"brand_key_snapshots": ["地铁A口"]}
            return {"choices": [{"finish_reason": finish, "message": {"content": content}}]}

    if valid:
        result = asyncio.run(patch.classify_brands(Transport(), "model", ["地铁A口"]))
        assert result[0].verdict == "delete"
    else:
        with pytest.raises(ValueError):
            asyncio.run(patch.classify_brands(Transport(), "model", ["地铁A口"]))


@pytest.mark.parametrize("size,expected", [(None, [20, 20, 5]), (25, [25, 20])])
def test_llm_batch_size_and_tail_independent_of_database_pages(db, session_factory, size, expected):
    for i in range(45):
        seed(db, key=f"地铁{i}口")
    batches = []

    async def classify(keys):
        assert isinstance(keys, list)
        batches.append(len(keys))
        return await reject(keys)

    kwargs = {} if size is None else {"llm_batch_size": size}
    result = asyncio.run(patch.run(
        session_factory=session_factory, classify=classify, emit=lambda _: None,
        batch_size=7, **kwargs,
    ))
    assert batches == expected
    assert result["planned_scope_deletes"] == 45


def test_classify_disables_thinking_and_accepts_empty_reason_for_keep():
    class Transport:
        def __init__(self) -> None:
            self.captured: dict | None = None

        async def create_chat_completion(self, **kwargs):
            self.captured = kwargs
            return {"choices": [{"finish_reason": "stop", "message": {"content": json.dumps({
                "results": [
                    {"brand_key_snapshot": "故宫博物院", "verdict": "keep", "reason": ""},
                    {"brand_key_snapshot": "地铁A口", "verdict": "delete", "reason": "车站出入口"},
                ],
            }, ensure_ascii=False)}}]}

    transport = Transport()
    result = asyncio.run(patch.classify_brands(transport, "model", ["故宫博物院", "地铁A口"]))
    assert transport.captured["extra_body"] == {"enable_thinking": False}
    assert result[0].verdict == "keep" and result[0].reason == ""
    assert result[1].verdict == "delete" and result[1].reason == "车站出入口"


def test_same_name_across_llm_windows_is_judged_once(db, session_factory):
    for _ in range(25):
        seed(db)
    calls: list[list[str]] = []

    async def classify(keys):
        calls.append(keys)
        return await reject(keys)

    result = asyncio.run(patch.run(
        session_factory=session_factory, classify=classify, emit=lambda _: None,
        llm_batch_size=20, apply=True,
    ))
    assert len(calls) == 1  # 同名跨页/跨批只判定一次（run 内去重）
    assert calls[0] == ["地铁A口"]
    assert result["llm_requests"] == 1
    assert result["deleted_scopes"] == 25


def test_invalid_concurrency_fails_before_any_llm_call(session_factory):
    with pytest.raises(ValueError, match="concurrency must"):
        asyncio.run(patch.run(
            session_factory=session_factory, classify=reject, emit=lambda _: None,
            concurrency=0,
        ))


def test_transient_batch_failure_is_retried_once_then_succeeds(db, session_factory):
    rows = [seed(db), seed(db)]
    calls: list[list[str]] = []

    async def flaky(keys):
        calls.append(keys)
        if len(calls) == 1:
            raise TimeoutError("cold start")
        return await reject(keys)

    result = asyncio.run(patch.run(
        session_factory=session_factory, classify=flaky, emit=lambda _: None, apply=True,
    ))
    assert len(calls) == 2  # 首次失败后整批重试一次
    assert result["llm_requests"] == 2
    assert result["llm_errors"] == 0
    assert result["deleted_scopes"] == 2


def test_duplicate_names_share_one_verdict_but_each_scope_is_cleaned(db, session_factory):
    rows = [seed(db), seed(db)]

    async def classify(keys):
        assert keys == ["地铁A口"]
        return await reject(keys)

    result = asyncio.run(patch.run(
        session_factory=session_factory, classify=classify, emit=lambda _: None, apply=True,
    ))
    assert result["deleted_scopes"] == result["deleted_facts"] == 2
    with session_factory() as check:
        for group in rows:
            for row in group[:4]:
                assert check.get(type(row), row.id) is None


@pytest.mark.parametrize("returned_keys", [
    ["地铁A口"], ["地铁A口", "地铁A口"], ["地铁A口", "错误名称"],
    ["地铁A口", "地铁B口", "额外名称"],
])
def test_invalid_batch_response_keeps_entire_batch(db, session_factory, returned_keys):
    rows = [seed(db), seed(db, key="地铁B口")]

    class Transport:
        async def create_chat_completion(self, **kwargs):
            content = {"results": [row.model_dump() for row in await reject(returned_keys)]}
            return {"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(content)}}]}

    result = asyncio.run(patch.run(
        session_factory=session_factory,
        classify=lambda keys: patch.classify_brands(Transport(), "model", keys),
        emit=lambda _: None, apply=True,
    ))
    assert result["deleted_scopes"] == 0
    assert result["llm_errors"] == 2
    with session_factory() as check:
        for group in rows:
            for row in group:
                assert check.get(type(row), row.id) is not None


@pytest.mark.parametrize("size", [0, -1, 26])
def test_invalid_batch_size_fails_before_any_llm_call(size, session_factory):
    with pytest.raises(ValueError, match="llm_batch_size"):
        asyncio.run(patch.run(
            session_factory=session_factory, classify=reject, emit=lambda _: None,
            llm_batch_size=size,
        ))


def test_prompt_requires_named_entity_and_rejects_works_events_and_routes():
    prompt = patch.SYSTEM_PROMPT
    assert "具名品牌、机构、场所或平台实体" in prompt  # keep 收窄为实体
    assert "剧目/演出/节目/展览名称" in prompt  # 作品名 delete
    assert "《宋城千古情》" in prompt  # 书名号作品示例
    assert "活动/节庆/艺术季/比赛名称" in prompt
    assert "旅游线路/产品名称" in prompt
    assert "具名景区可以包含地名；不能因为包含地名就删除" in prompt  # 保护条款保留
    assert "不得把" in prompt and "当作 delete" in prompt  # uncertain 安全条款保留


def test_prompt_version_is_four():
    assert patch.PROMPT_VERSION == 4


def test_nacos_values_required_even_when_local_llm_config_exists():
    settings = SimpleNamespace(
        AGENT_LLM_BASE_URL="https://agent.test/v1", AGENT_LLM_API_KEY="test-key",
        AGENT_LLM_MODEL="test-model",
    )
    with pytest.raises(ValueError, match="Nacos"):
        patch.validate_nacos_llm(settings, {})
    patch.validate_nacos_llm(settings, vars(settings))
    with pytest.raises(ValueError, match="Nacos"):
        patch.validate_nacos_llm(settings, {**vars(settings), "AGENT_LLM_MODEL": "changed"})
