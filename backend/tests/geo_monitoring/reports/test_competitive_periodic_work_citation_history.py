"""周报 2.6 全部追踪文章历史引用数据：历史聚合口径与冻结快照 Schema 测试。

覆盖：逐作品 ``[created_at, period_end)`` 下界/右开上界、软删除排除、零引用不
出卡片、``COUNT(event.id)`` 计数、平台与 Prompt 去重、字段完整、排序稳定、
6 篇以上不截断、两种空态，以及非法快照 40923 且不泄露原值。

时区口径：比较用的 ``created_at`` / ``business_at`` 一律用 UTC 写入。SQLite 测试库
不保留 ``DateTime(timezone=True)`` 的 tzinfo，回读是写入墙钟的 naive 值，因此展示
断言的期望值是「写入墙钟按项目时区解释」的结果；生产 timestamptz 保留瞬时值，
``format_local_datetime`` 会正确换算为项目本地时间。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from app.core.exceptions import BusinessException
from app.geo_monitoring.models import TrackedWork, WorkCitationEvent
from app.geo_monitoring.reports.competitive_periodic_work_citation_history import (
    WORK_CITATION_HISTORY_SCHEMA_VERSION,
    build_work_citation_history_snapshot,
    validate_work_citation_history_snapshot,
    work_citation_history_section,
)
from tests.geo_monitoring.reports._competitive_periodic_seeds import (
    seed_competitive_periodic_project,
)

SHANGHAI = ZoneInfo("Asia/Shanghai")
TIMEZONE = "Asia/Shanghai"
ACTIVE_CREATED_AT = datetime(2026, 8, 20, 0, 0, tzinfo=timezone.utc)
PERIOD_END = datetime(2026, 9, 14, 0, 0, tzinfo=timezone.utc)
# 发布时间只用于展示，按项目时区写入使断言在 SQLite 与 PostgreSQL 下一致
PUBLISHED_AT = datetime(2026, 8, 1, 10, 0, tzinfo=SHANGHAI)


def _project(session_factory) -> dict[str, Any]:
    """项目 + 两个 Prompt（供问题去重与完整文本断言复用）。"""
    return seed_competitive_periodic_project(
        session_factory,
        report_type="weekly",
        prompt_specs=[
            {"code": "p1", "text": "第一个问题"},
            {"code": "p2", "text": "第二个问题"},
        ],
    )


class _WorkBuilder:
    """作品与引用事件写入器：显式控制 created_at / business_at 与软删除。"""

    def __init__(self, session_factory, project_id: int, prompt_ids: list[int]) -> None:
        self.session_factory = session_factory
        self.project_id = project_id
        self.prompt_ids = prompt_ids
        self._seq = 0

    def work(
        self,
        *,
        title: str,
        suffix: str,
        created_at: datetime = ACTIVE_CREATED_AT,
        published_at: datetime | None = PUBLISHED_AT,
        is_deleted: bool = False,
        source_name: str | None = "示例来源",
        url: str | None = None,
    ) -> int:
        with self.session_factory() as db:
            work = TrackedWork(
                project_id=self.project_id,
                title=title,
                source_url=url or f"https://example.com/{suffix}",
                normalized_url=url or f"https://example.com/{suffix}",
                url_match_version=1,
                url_match_hash=(
                    (suffix[0] * 64) if len(suffix) == 1 else f"{suffix:0<64}"[:64]
                ),
                normalized_domain="example.com",
                source_name=source_name,
                source_type="news_media",
                published_at=published_at,
                published_at_source="article_record" if published_at else None,
                link_status="normal",
                created_at=created_at,
                is_deleted=is_deleted,
            )
            db.add(work)
            db.commit()
            return work.id

    def event(
        self,
        work_id: int,
        *,
        business_at: datetime,
        platform_code: str = "qwen",
        prompt_id: int | None = None,
        matched_citation_count: int = 1,
        actual_matched_citation_count: int = 0,
    ) -> None:
        self._seq += 1
        with self.session_factory() as db:
            db.add(
                WorkCitationEvent(
                    project_id=self.project_id,
                    work_id=work_id,
                    observation_id=work_id * 1000 + self._seq,
                    run_id=1,
                    prompt_id=(
                        prompt_id if prompt_id is not None else self.prompt_ids[0]
                    ),
                    platform_code=platform_code,
                    business_at=business_at,
                    stat_date=business_at.date(),
                    matched_citation_count=matched_citation_count,
                    actual_matched_citation_count=actual_matched_citation_count,
                    projection_version=1,
                    source_fact_schema_version=1,
                )
            )
            db.commit()


def _build(session_factory, project_id: int) -> dict[str, Any]:
    with session_factory() as db:
        return build_work_citation_history_snapshot(
            db, project_id, PERIOD_END, TIMEZONE
        )


# ---------- 业务口径：逐作品下界、右开上界、软删除、零引用 ----------


def test_history_bounds_exclude_before_created_at_and_period_end(session_factory):
    """入库前回看事件与 period_end 事件排除；入库时刻与更早历史事件计入。"""
    seed = _project(session_factory)
    builder = _WorkBuilder(session_factory, seed["project_id"], seed["prompt_ids"])

    active_id = builder.work(title="历史被引作品", suffix="history")
    deleted_id = builder.work(title="已删除作品", suffix="deleted", is_deleted=True)
    builder.work(title="从未被引作品", suffix="uncited")

    # 入库前 1 秒：必须排除
    builder.event(active_id, business_at=ACTIVE_CREATED_AT - timedelta(seconds=1))
    # 入库时刻：必须包含（matched_citation_count=3 仍只计 1 次）
    builder.event(active_id, business_at=ACTIVE_CREATED_AT, matched_citation_count=3)
    # 本周以前但晚于入库：必须包含
    builder.event(active_id, business_at=ACTIVE_CREATED_AT + timedelta(days=10))
    # 周期结束时刻（右开边界）：必须排除
    builder.event(active_id, business_at=PERIOD_END)
    # 软删除作品：即使有引用事件也不展示
    builder.event(deleted_id, business_at=ACTIVE_CREATED_AT + timedelta(days=2))

    section = _build(session_factory, seed["project_id"])["section"]

    assert section["active_tracked_work_count"] == 2  # active + uncited（不含软删除）
    assert section["historically_cited_work_count"] == 1
    assert [row["work_title"] for row in section["works"]] == ["历史被引作品"]
    assert section["works"][0]["work_id"] == active_id
    assert section["works"][0]["citation_count"] == 2


def test_history_counts_events_not_matched_citation_count(session_factory):
    """引用次数按事件行计数：同一回答命中 5 条引用仍只算 1 次。"""
    seed = _project(session_factory)
    builder = _WorkBuilder(session_factory, seed["project_id"], seed["prompt_ids"])
    work_id = builder.work(title="多命中作品", suffix="multi")
    for _ in range(3):
        builder.event(
            work_id,
            business_at=ACTIVE_CREATED_AT + timedelta(days=1),
            matched_citation_count=5,
        )

    section = _build(session_factory, seed["project_id"])["section"]
    assert section["works"][0]["citation_count"] == 3


def test_history_excludes_soft_deleted_works(session_factory):
    """软删除作品：候选全集与结果集都不含它。"""
    seed = _project(session_factory)
    builder = _WorkBuilder(session_factory, seed["project_id"], seed["prompt_ids"])
    live_id = builder.work(title="保留作品", suffix="keep")
    removed_id = builder.work(title="删除作品", suffix="drop", is_deleted=True)
    builder.event(live_id, business_at=ACTIVE_CREATED_AT)
    builder.event(removed_id, business_at=ACTIVE_CREATED_AT)

    section = _build(session_factory, seed["project_id"])["section"]
    assert section["active_tracked_work_count"] == 1
    assert [row["work_title"] for row in section["works"]] == ["保留作品"]


def test_history_uncited_work_creates_no_card(session_factory):
    """未引用作品只进入 active_tracked_work_count，不生成 0 次卡片。"""
    seed = _project(session_factory)
    builder = _WorkBuilder(session_factory, seed["project_id"], seed["prompt_ids"])
    builder.work(title="零引用作品", suffix="uncited")

    section = _build(session_factory, seed["project_id"])["section"]
    assert section["active_tracked_work_count"] == 1
    assert section["historically_cited_work_count"] == 0
    assert section["works"] == []


# ---------- 字段、去重与排序 ----------


def test_history_row_fields_platforms_and_questions(session_factory):
    """字段与 2.4 对齐；引用平台与 Prompt 去重后按首次引用时间排序。"""
    seed = _project(session_factory)
    builder = _WorkBuilder(session_factory, seed["project_id"], seed["prompt_ids"])
    first_prompt, second_prompt = seed["prompt_ids"]
    work_id = builder.work(title="示例文章", suffix="fields", url="https://example.com/a")

    builder.event(
        work_id,
        business_at=ACTIVE_CREATED_AT + timedelta(days=2),
        platform_code="deepseek",
        prompt_id=second_prompt,
    )
    builder.event(
        work_id,
        business_at=ACTIVE_CREATED_AT + timedelta(days=1),
        platform_code="qwen",
        prompt_id=first_prompt,
    )
    builder.event(
        work_id,
        business_at=ACTIVE_CREATED_AT + timedelta(days=3),
        platform_code="qwen",
        prompt_id=first_prompt,
    )

    row = _build(session_factory, seed["project_id"])["section"]["works"][0]
    assert row.keys() >= {
        "work_id",
        "work_title",
        "tracking_started_at",
        "publish_platform",
        "published_at",
        "url",
        "citing_platforms",
        "question_count",
        "questions",
        "citation_count",
        "last_cited_at",
    }
    assert row["work_id"] == work_id
    assert row["work_title"] == "示例文章"
    assert row["url"] == "https://example.com/a"
    assert row["publish_platform"] == "示例来源"
    assert row["published_at"] == "2026-08-01 10:00:00"
    assert row["tracking_started_at"] == "2026-08-20T00:00:00Z"
    assert row["citing_platforms"] == ["DeepSeek", "通义千问"]  # 去重 + 排序
    assert row["question_count"] == 2
    assert row["questions"] == ["第一个问题", "第二个问题"]  # 按首次引用时间排序
    assert row["citation_count"] == 3
    assert row["last_cited_at"] == "2026-08-23 00:00:00"


def test_history_publish_platform_falls_back_to_domain(session_factory):
    """发布平台缺失回退域名；发布时间为空显示 ——。"""
    seed = _project(session_factory)
    builder = _WorkBuilder(session_factory, seed["project_id"], seed["prompt_ids"])
    work_id = builder.work(
        title="无来源作品", suffix="nodomain", source_name=None, published_at=None
    )
    builder.event(work_id, business_at=ACTIVE_CREATED_AT)

    row = _build(session_factory, seed["project_id"])["section"]["works"][0]
    assert row["publish_platform"] == "example.com"
    assert row["published_at"] == "—"


def test_history_citing_platform_falls_back_to_code(session_factory):
    """平台元数据缺失时引用平台回退 platform_code。"""
    seed = _project(session_factory)
    builder = _WorkBuilder(session_factory, seed["project_id"], seed["prompt_ids"])
    work_id = builder.work(title="缺平台元数据作品", suffix="noplatform")
    builder.event(
        work_id, business_at=ACTIVE_CREATED_AT, platform_code="unregistered_platform"
    )

    row = _build(session_factory, seed["project_id"])["section"]["works"][0]
    assert row["citing_platforms"] == ["unregistered_platform"]


def test_history_questions_fall_back_to_prompt_id_label(session_factory):
    """Prompt 明细缺失时回退 ``Prompt #<id>``，不静默丢问题。"""
    seed = _project(session_factory)
    builder = _WorkBuilder(session_factory, seed["project_id"], seed["prompt_ids"])
    work_id = builder.work(title="缺明细作品", suffix="noprompt")
    missing_prompt_id = 987654
    builder.event(work_id, business_at=ACTIVE_CREATED_AT, prompt_id=missing_prompt_id)

    row = _build(session_factory, seed["project_id"])["section"]["works"][0]
    assert row["questions"] == [f"Prompt #{missing_prompt_id}"]
    assert row["question_count"] == 1


def test_history_sorted_by_count_then_last_cited_then_work_id(session_factory):
    """排序：引用次数降序 → 最近引用降序 → work_id 升序。"""
    seed = _project(session_factory)
    builder = _WorkBuilder(session_factory, seed["project_id"], seed["prompt_ids"])
    base = ACTIVE_CREATED_AT + timedelta(days=1)

    id_a = builder.work(title="A 两次数旧", suffix="a")
    id_b = builder.work(title="B 两次数新", suffix="b")
    id_c = builder.work(title="C 一次数", suffix="c")
    id_d = builder.work(title="D 一次数", suffix="d")
    # A、B 同为 2 次，但 B 的最近引用更晚；C、D 同为 1 次且最近引用相同
    builder.event(id_a, business_at=base)
    builder.event(id_a, business_at=base + timedelta(days=2))
    builder.event(id_b, business_at=base)
    builder.event(id_b, business_at=base + timedelta(days=4))
    builder.event(id_c, business_at=base)
    builder.event(id_d, business_at=base)

    works = _build(session_factory, seed["project_id"])["section"]["works"]
    # 2 次：B（最近引用更晚）→ A；1 次：C、D 最近引用相同，按 work_id 升序
    assert [row["work_id"] for row in works] == [id_b, id_a, id_c, id_d]


def test_history_returns_all_works_without_truncation(session_factory):
    """6 篇以上符合条件作品全部返回，不截断为前 5。"""
    seed = _project(session_factory)
    builder = _WorkBuilder(session_factory, seed["project_id"], seed["prompt_ids"])
    for index in range(7):
        work_id = builder.work(title=f"作品{index}", suffix=f"w{index}")
        for _ in range(index + 1):
            builder.event(work_id, business_at=ACTIVE_CREATED_AT + timedelta(days=1))

    section = _build(session_factory, seed["project_id"])["section"]
    assert section["active_tracked_work_count"] == 7
    assert section["historically_cited_work_count"] == 7
    assert len(section["works"]) == 7
    assert [row["citation_count"] for row in section["works"]] == [7, 6, 5, 4, 3, 2, 1]


def test_history_aggregation_is_batched(session_factory):
    """作品数增长不增加 SQL 条数：禁止按作品循环查询、禁止全量事件读入 Python。"""
    from sqlalchemy import event

    seed = _project(session_factory)
    builder = _WorkBuilder(session_factory, seed["project_id"], seed["prompt_ids"])

    def _add_works(count: int) -> None:
        for index in range(count):
            work_id = builder.work(
                title=f"批量作品{index}", suffix=f"b{builder._seq}_{index}"
            )
            builder.event(work_id, business_at=ACTIVE_CREATED_AT + timedelta(days=1))

    def _count_selects() -> int:
        engine = session_factory.kw["bind"]
        statements: list[str] = []

        def _record(_conn, _cursor, statement, _params, _context, _many) -> None:
            statements.append(statement)

        event.listen(engine, "before_cursor_execute", _record)
        try:
            _build(session_factory, seed["project_id"])
        finally:
            event.remove(engine, "before_cursor_execute", _record)
        return sum(
            1 for s in statements if s.lstrip().upper().startswith("SELECT")
        )

    _add_works(3)
    baseline = _count_selects()
    _add_works(6)
    grown = _count_selects()

    assert baseline == grown  # 6 篇作品与 9 篇作品的 SQL 条数一致
    # 计数 + 匹配规则 + 三条事实聚合 + 平台名 + Prompt 明细；不按作品逐行查询。
    assert grown <= 9


def test_history_scoped_to_project(session_factory):
    """跨项目隔离：其他项目的作品与事件不进入本报告。"""
    seed = _project(session_factory)
    other = _project(session_factory)
    other_builder = _WorkBuilder(session_factory, other["project_id"], other["prompt_ids"])
    other_work = other_builder.work(title="其他项目作品", suffix="other")
    other_builder.event(other_work, business_at=ACTIVE_CREATED_AT)

    section = _build(session_factory, seed["project_id"])["section"]
    assert section["active_tracked_work_count"] == 0
    assert section["works"] == []


# ---------- 空态与快照身份 ----------


def test_history_empty_project_has_no_cards(session_factory):
    """空态一：项目没有任何未删除追踪作品。"""
    seed = _project(session_factory)
    section = _build(session_factory, seed["project_id"])["section"]
    assert section["active_tracked_work_count"] == 0
    assert section["historically_cited_work_count"] == 0
    assert section["works"] == []


def test_history_snapshot_identity_and_schema(session_factory):
    """快照身份字段与 schema 版本；period_end 归一为 UTC；校验幂等。"""
    seed = _project(session_factory)
    snapshot = _build(session_factory, seed["project_id"])
    assert snapshot["schema_version"] == WORK_CITATION_HISTORY_SCHEMA_VERSION == "3.0"
    assert snapshot["project_id"] == seed["project_id"]
    assert snapshot["period_end"] == "2026-09-14T00:00:00Z"
    assert snapshot["captured_at"]
    assert set(snapshot) == {
        "schema_version",
        "project_id",
        "period_end",
        "captured_at",
        "matching_policy",
        "section",
    }
    assert snapshot["matching_policy"] == {"code": "url_v1", "generation": 0}
    assert (
        validate_work_citation_history_snapshot(
            snapshot, project_id=seed["project_id"], period_end=PERIOD_END
        )
        == snapshot
    )


def test_v2_snapshot_includes_reference_only_work(session_factory):
    """V2 允许总引用 > 0、实际引用 = 0 的仅参考作品，实际字段保持空。"""
    seed = _project(session_factory)
    builder = _WorkBuilder(session_factory, seed["project_id"], seed["prompt_ids"])
    actual_work = builder.work(title="实际引用作品", suffix="actual")
    reference_work = builder.work(title="仅参考作品", suffix="reference")
    builder.event(
        actual_work,
        business_at=ACTIVE_CREATED_AT + timedelta(days=1),
        actual_matched_citation_count=1,
    )
    builder.event(
        actual_work,
        business_at=ACTIVE_CREATED_AT + timedelta(days=2),
        actual_matched_citation_count=0,
    )
    builder.event(
        reference_work,
        business_at=ACTIVE_CREATED_AT + timedelta(days=3),
        actual_matched_citation_count=0,
    )

    snapshot = _build(session_factory, seed["project_id"])
    assert snapshot["schema_version"] == "3.0"
    section = snapshot["section"]
    assert section["historically_cited_work_count"] == 2
    assert section["actual_historically_cited_work_count"] == 1
    rows = {row["work_title"]: row for row in section["works"]}
    actual_row = rows["实际引用作品"]
    reference_row = rows["仅参考作品"]
    assert actual_row["citation_count"] == 2
    assert actual_row["actual_citation_count"] == 1
    assert actual_row["actual_last_cited_at"] is not None
    assert actual_row["actual_citing_platforms"] == ["通义千问"]
    assert actual_row["actual_question_count"] == 1
    assert reference_row["citation_count"] == 1
    assert reference_row["actual_citation_count"] == 0
    assert reference_row["actual_last_cited_at"] is None
    assert reference_row["actual_citing_platforms"] == []
    assert reference_row["actual_question_count"] == 0
    assert reference_row["actual_questions"] == []
    # 快照校验幂等：构建输出可直接回灌
    assert (
        validate_work_citation_history_snapshot(
            snapshot, project_id=seed["project_id"], period_end=PERIOD_END
        )
        == snapshot
    )


def test_v1_snapshot_preserves_original_values_and_version(session_factory):
    """V1 历史快照仍可校验，原字段与原实际引用口径不被改写。"""
    seed = _project(session_factory)
    payload = _valid_payload(seed["project_id"])

    validated = validate_work_citation_history_snapshot(
        payload, project_id=seed["project_id"], period_end=PERIOD_END
    )

    assert validated == payload
    assert validated["schema_version"] == "1.0"
    assert validated["section"]["works"][0]["citation_count"] == 6
    assert "actual_citation_count" not in validated["section"]["works"][0]
    assert (
        validated["section"]["works"][0]["questions"] == [_QUESTION_LEAK]
    )


def test_v1_snapshot_hash_unchanged_after_v2_backfill(session_factory):
    """V2 历史事实扩容不回写 V1 父快照：原值、原版本与规范 hash 保持不变。"""
    from app.geo_monitoring.reports.report_source_optimization import (
        canonical_json_hash,
    )

    seed = _project(session_factory)
    payload = _valid_payload(seed["project_id"])
    validated_before = validate_work_citation_history_snapshot(
        payload, project_id=seed["project_id"], period_end=PERIOD_END
    )
    hash_before = canonical_json_hash(validated_before)

    # 模拟补入仅参考来源后重新构建：新快照为 V2，但 V1 冻结值不漂移
    builder = _WorkBuilder(session_factory, seed["project_id"], seed["prompt_ids"])
    work_id = builder.work(title="新参考作品", suffix="new-reference")
    builder.event(
        work_id,
        business_at=ACTIVE_CREATED_AT + timedelta(days=1),
        actual_matched_citation_count=0,
    )
    new_snapshot = _build(session_factory, seed["project_id"])
    assert new_snapshot["schema_version"] == "3.0"

    validated_after = validate_work_citation_history_snapshot(
        payload, project_id=seed["project_id"], period_end=PERIOD_END
    )
    assert canonical_json_hash(validated_after) == hash_before
    assert validated_after["section"]["works"][0]["citation_count"] == 6
    assert validated_after["section"]["works"][0]["last_cited_at"] == "2026-09-12 09:30:00"


def test_history_section_returns_independent_copy(session_factory):
    """``work_citation_history_section`` 返回深拷贝，调用方修改不污染入参。"""
    seed = _project(session_factory)
    snapshot = _build(session_factory, seed["project_id"])
    section = work_citation_history_section(snapshot)
    section["works"].append({"work_id": 1})
    section["active_tracked_work_count"] = 99
    assert snapshot["section"]["works"] == []
    assert snapshot["section"]["active_tracked_work_count"] == 0


# ---------- 非法快照：40923 且不泄露原值 ----------

_QUESTION_LEAK = "完整历史问题-不得泄露"
_URL_LEAK = "https://secret.example/leak"


def _valid_payload(project_id: int) -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "project_id": project_id,
        "period_end": "2026-09-14T00:00:00Z",
        "captured_at": "2026-09-14T07:00:12Z",
        "section": {
            "status": {
                "status": "complete",
                "reason_code": "complete",
                "reason": "历史引用数据已计算",
            },
            "as_of": "2026-09-14 08:00:00",
            "active_tracked_work_count": 1,
            "historically_cited_work_count": 1,
            "works": [
                {
                    "work_id": 101,
                    "work_title": "示例文章",
                    "tracking_started_at": "2026-06-01T02:00:00Z",
                    "publish_platform": "示例来源",
                    "published_at": "2026-05-30 10:00:00",
                    "url": _URL_LEAK,
                    "citing_platforms": ["通义千问"],
                    "question_count": 1,
                    "questions": [_QUESTION_LEAK],
                    "citation_count": 6,
                    "last_cited_at": "2026-09-12 09:30:00",
                }
            ],
        },
    }


def _set_unsupported_schema(payload: dict[str, Any]) -> None:
    payload["schema_version"] = "9.9"


def _set_zero_citation_count(payload: dict[str, Any]) -> None:
    payload["section"]["works"][0]["citation_count"] = 0


def _set_question_count_mismatch(payload: dict[str, Any]) -> None:
    payload["section"]["works"][0]["question_count"] = 5


def _set_work_count_mismatch(payload: dict[str, Any]) -> None:
    payload["section"]["historically_cited_work_count"] = 3


def _duplicate_work_id(payload: dict[str, Any]) -> None:
    payload["section"]["works"].append(dict(payload["section"]["works"][0]))
    payload["section"]["historically_cited_work_count"] = 2


def _add_unexpected_field(payload: dict[str, Any]) -> None:
    payload["raw_extra"] = "x"


def _set_non_positive_project_id(payload: dict[str, Any]) -> None:
    payload["project_id"] = 0


def _set_bad_period_end(payload: dict[str, Any]) -> None:
    payload["period_end"] = "not-a-datetime"


@pytest.mark.parametrize(
    "mutate",
    [
        pytest.param(_set_unsupported_schema, id="unsupported_schema"),
        pytest.param(_set_non_positive_project_id, id="non_positive_project_id"),
        pytest.param(_set_zero_citation_count, id="zero_citation_count"),
        pytest.param(_set_question_count_mismatch, id="question_count_mismatch"),
        pytest.param(_set_work_count_mismatch, id="work_count_mismatch"),
        pytest.param(_duplicate_work_id, id="duplicate_work_id"),
        pytest.param(_add_unexpected_field, id="unexpected_field"),
        pytest.param(_set_bad_period_end, id="bad_period_end"),
    ],
)
def test_history_rejects_invalid_snapshot_with_40923(session_factory, mutate):
    """非法快照统一 40923：只返回字段路径与稳定 reason，不回显任何原值。"""
    seed = _project(session_factory)
    payload = _valid_payload(seed["project_id"])
    mutate(payload)

    with pytest.raises(BusinessException) as exc:
        validate_work_citation_history_snapshot(
            payload, project_id=seed["project_id"], period_end=PERIOD_END
        )
    assert exc.value.code == 40923
    assert exc.value.status_code == 409
    details = exc.value.data or {}
    assert details.get("fields")
    assert details.get("reason")
    leaked = f"{details}{exc.value.message}"
    assert _URL_LEAK not in leaked
    assert _QUESTION_LEAK not in leaked
    assert "secret.example" not in leaked


def test_history_rejects_identity_mismatch_with_40923(session_factory):
    """project_id / period_end 与报告不一致：40923，不回退实时数据。"""
    seed = _project(session_factory)
    payload = _valid_payload(seed["project_id"])

    with pytest.raises(BusinessException) as exc:
        validate_work_citation_history_snapshot(
            payload, project_id=seed["project_id"] + 1, period_end=PERIOD_END
        )
    assert exc.value.code == 40923
    assert exc.value.data["fields"] == [
        "report_work_citation_history_snapshot.project_id"
    ]

    with pytest.raises(BusinessException) as exc:
        validate_work_citation_history_snapshot(
            payload,
            project_id=seed["project_id"],
            period_end=PERIOD_END + timedelta(days=1),
        )
    assert exc.value.code == 40923
    assert exc.value.data["fields"] == [
        "report_work_citation_history_snapshot.period_end"
    ]


@pytest.mark.parametrize("payload", [None, [], "snapshot", 12])
def test_history_rejects_non_dict_snapshot_with_40923(session_factory, payload):
    seed = _project(session_factory)
    with pytest.raises(BusinessException) as exc:
        validate_work_citation_history_snapshot(
            payload, project_id=seed["project_id"], period_end=PERIOD_END
        )
    assert exc.value.code == 40923
    assert exc.value.data["reason"] == "missing_or_not_a_dict"


def test_history_validator_accepts_naive_period_end(session_factory):
    """SQLite 回读的 naive period_end 与快照 UTC 值表示同一瞬时，不得误拒。"""
    seed = _project(session_factory)
    payload = _valid_payload(seed["project_id"])
    naive = datetime(2026, 9, 14, 0, 0)
    validated = validate_work_citation_history_snapshot(
        payload, project_id=seed["project_id"], period_end=naive
    )
    assert validated["period_end"] == "2026-09-14T00:00:00Z"


def test_snapshot_v3_records_published_matching_policy(
    session_factory, monkeypatch
):
    from app.core.config import get_settings
    from app.geo_monitoring.models import WorkCitationProjectProjectionState

    seed = _project(session_factory)
    monkeypatch.setenv(
        "WORK_CITATION_XHS_TITLE_MATCH_PROJECT_IDS", str(seed["project_id"])
    )
    get_settings.cache_clear()
    try:
        with session_factory() as db:
            db.add(
                WorkCitationProjectProjectionState(
                    project_id=seed["project_id"],
                    matching_policy_code="xhs_title_v1",
                    matching_generation=2,
                    matching_published_generation=2,
                )
            )
            db.commit()
        snapshot = _build(session_factory, seed["project_id"])
        assert snapshot["schema_version"] == "3.0"
        assert snapshot["matching_policy"] == {
            "code": "xhs_title_v1",
            "generation": 2,
        }
        assert snapshot["section"]["status"]["status"] == "complete"
        assert (
            validate_work_citation_history_snapshot(
                snapshot,
                project_id=seed["project_id"],
                period_end=PERIOD_END,
            )
            == snapshot
        )
    finally:
        get_settings.cache_clear()


def test_snapshot_v3_marks_unavailable_during_matching_rebuild(
    session_factory, monkeypatch
):
    from app.core.config import get_settings
    from app.geo_monitoring.models import WorkCitationProjectProjectionState

    seed = _project(session_factory)
    monkeypatch.setenv(
        "WORK_CITATION_XHS_TITLE_MATCH_PROJECT_IDS", str(seed["project_id"])
    )
    get_settings.cache_clear()
    try:
        with session_factory() as db:
            db.add(
                WorkCitationProjectProjectionState(
                    project_id=seed["project_id"],
                    matching_policy_code="xhs_title_v1",
                    matching_generation=2,
                    matching_published_generation=1,
                )
            )
            db.commit()
        snapshot = _build(session_factory, seed["project_id"])
        assert snapshot["matching_policy"] is None
        assert snapshot["section"]["status"]["status"] == "unavailable"
        assert snapshot["section"]["works"] == []
        assert (
            validate_work_citation_history_snapshot(
                snapshot,
                project_id=seed["project_id"],
                period_end=PERIOD_END,
            )
            == snapshot
        )
    finally:
        get_settings.cache_clear()
