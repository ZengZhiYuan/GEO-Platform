"""build_week_config_payload 组装测试（SPEC「2026-10-17-骨架周配置推送中台」§4）。"""

from datetime import datetime

from app.geo_generate.models import SkeletonArticleGuide, SkeletonTask
from app.geo_generate.services.skeleton.week_push import build_week_config_payload
from tests.geo_generate.skeleton.conftest import _seed_run


def _v4_guide_json(sections: str = "## 大纲\n要点：写什么。", buzzwords=None) -> dict:
    return {
        "schema_version": 4,
        "sections": sections,
        "buzzwords": buzzwords if buzzwords is not None else [],
    }


def _seed_combo_with_guide(
    db,
    run,
    *,
    domain: str,
    type_code: str,
    subtype_code: str = "",
    status: str = "succeeded",
    guide_json: dict | None = None,
) -> None:
    task = SkeletonTask(
        run_id=run.id,
        tenant_id=run.tenant_id,
        kind="combo",
        normalized_domain=domain,
        article_type_code=type_code,
        article_subtype_code=subtype_code,
        article_type_name=type_code,
        input_snapshot={"urls": []},
        status="succeeded",
    )
    db.add(task)
    db.commit()
    db.refresh(task)
    db.add(
        SkeletonArticleGuide(
            skeleton_task_id=task.id,
            run_id=run.id,
            tenant_id=run.tenant_id,
            article_type_code=type_code,
            article_subtype_code=subtype_code,
            status=status,
            guide_json=guide_json,
        )
    )
    db.commit()


def _now() -> datetime:
    return datetime(2026, 10, 17, 12, 0, 0)


WHITELIST = [
    "tw.trip.com",
    "m.toutiao.com",
    "m.dianping.com",
    "iesdouyin.com",
    "m.ctrip.com",
    "zhuanlan.zhihu.com",
]


def test_payload_full_mapping_and_ordering(db):
    run = _seed_run(db, status="succeeded")
    # 故意乱序插入，验证输出按白名单序 / 一级声明序 / 叶子声明序排列
    # （article_type_code 恒为一级 code，叶子 code 放 article_subtype_code）
    _seed_combo_with_guide(
        db, run, domain="m.toutiao.com", type_code="form_review",
        guide_json=_v4_guide_json(buzzwords=["亲测", "避雷"]),
    )
    _seed_combo_with_guide(
        db, run, domain="tw.trip.com", type_code="form_howto",
        subtype_code="guide_multi_day",
        guide_json=_v4_guide_json(buzzwords=["抄作业"]),
    )
    _seed_combo_with_guide(
        db, run, domain="tw.trip.com", type_code="form_howto",
        subtype_code="guide_single_day",
        guide_json=_v4_guide_json(),
    )
    _seed_combo_with_guide(
        db, run, domain="tw.trip.com", type_code="form_howto",
        guide_json=_v4_guide_json(),  # 一级粒度组（subtype=''）
    )

    payload = build_week_config_payload(db, run_id=run.id, now=_now())

    assert payload is not None
    # 触发时刻 2026-10-17（周六）→ 当周周一 2026-10-12
    assert payload["weekStart"] == "2026-10-12"
    # 域名按白名单序：tw.trip.com 在 m.toutiao.com 前
    domains = [p["domain"] for p in payload["writingSnapshot"]["platforms"]]
    assert domains == ["tw.trip.com", "m.toutiao.com"]
    # 中台白名单：仅 weekStart / writingSnapshot（新版 run 才多一个顶层 analysisReason）
    assert set(payload) == {"weekStart", "writingSnapshot"}

    trip = payload["writingSnapshot"]["platforms"][0]
    # tw.trip.com 只有攻略类（form_howto）三个 structure
    assert [g["name"] for g in trip["genres"]] == ["攻略类"]
    howto = trip["genres"][0]
    # structure 按叶子声明序：单日游在多日游前；一级粒度组排最前（一级自身序）
    assert [s["name"] for s in howto["structures"]] == [
        "攻略类",
        "单日游攻略",
        "多日游攻略",
    ]
    single_day = howto["structures"][1]
    assert single_day["description"] == "以一天为周期的行程安排,支持多个景点，当天往返，如「一日游路线」「一天怎么玩」"
    assert single_day["writingOutline"] == "## 大纲\n要点：写什么。"
    assert single_day["buzzwords"] == ""
    assert single_day["wordCountLevel"] == 5

    review = payload["writingSnapshot"]["platforms"][1]["genres"][0]
    assert review["name"] == "游玩体验评价"
    assert [s["name"] for s in review["structures"]] == ["游玩体验评价"]
    review_structure = review["structures"][0]
    # buzzwords 以「、」拼接
    assert review_structure["buzzwords"] == "亲测、避雷"


def test_payload_week_start_is_monday_of_trigger_week(db):
    # weekStart 取触发当周周一（上海自然周口径）；周日晚触发仍属同一自然周
    from zoneinfo import ZoneInfo

    shanghai = ZoneInfo("Asia/Shanghai")
    run = _seed_run(db, status="succeeded")
    _seed_combo_with_guide(
        db, run, domain="tw.trip.com", type_code="form_howto",
        subtype_code="guide_single_day",
        guide_json=_v4_guide_json(),
    )

    saturday = build_week_config_payload(
        db, run_id=run.id, now=datetime(2026, 10, 17, 12, 0, 0, tzinfo=shanghai)
    )
    sunday_night = build_week_config_payload(
        db, run_id=run.id, now=datetime(2026, 10, 18, 23, 30, 0, tzinfo=shanghai)
    )
    monday_early = build_week_config_payload(
        db, run_id=run.id, now=datetime(2026, 10, 19, 0, 30, 0, tzinfo=shanghai)
    )

    assert saturday["weekStart"] == "2026-10-12"
    assert sunday_night["weekStart"] == "2026-10-12"
    assert monday_early["weekStart"] == "2026-10-19"


def test_payload_genre_and_structure_share_name_for_childless_type(db):
    run = _seed_run(db, status="succeeded")
    # form_review 无二级：guide 挂一级粒度，structure 用一级自身（同名同描述）
    _seed_combo_with_guide(
        db, run, domain="m.dianping.com", type_code="form_review",
        guide_json=_v4_guide_json(),
    )

    payload = build_week_config_payload(db, run_id=run.id, now=_now())
    platform = payload["writingSnapshot"]["platforms"][0]
    genre = platform["genres"][0]
    structure = genre["structures"][0]

    assert genre["name"] == "游玩体验评价"
    assert structure["name"] == genre["name"]
    assert structure["description"] == genre["description"]


def test_payload_skips_non_v4_and_non_succeeded_guides(db):
    run = _seed_run(db, status="succeeded")
    _seed_combo_with_guide(
        db, run, domain="tw.trip.com", type_code="form_howto",
        subtype_code="guide_single_day",
        guide_json={"schema_version": 3, "title_pattern": "x", "sections": []},
    )
    _seed_combo_with_guide(
        db, run, domain="tw.trip.com", type_code="form_howto",
        subtype_code="guide_multi_day",
        guide_json=None,
    )
    _seed_combo_with_guide(
        db, run, domain="tw.trip.com", type_code="form_howto",
        subtype_code="guide_theme", status="skipped",
        guide_json=_v4_guide_json(),
    )

    assert build_week_config_payload(db, run_id=run.id, now=_now()) is None


def test_payload_drops_domain_without_usable_guide_keeps_generation_domains(db):
    run = _seed_run(db, status="succeeded")
    # iesdouyin.com 只有一个 v3 guide（不可推）→ 域名整体不进 platforms
    _seed_combo_with_guide(
        db, run, domain="iesdouyin.com", type_code="form_howto",
        subtype_code="guide_single_day",
        guide_json={"schema_version": 3, "title_pattern": "x", "sections": []},
    )
    _seed_combo_with_guide(
        db, run, domain="tw.trip.com", type_code="form_howto",
        subtype_code="guide_single_day",
        guide_json=_v4_guide_json(buzzwords=["避雷"]),
    )

    payload = build_week_config_payload(db, run_id=run.id, now=_now())
    domains = [p["domain"] for p in payload["writingSnapshot"]["platforms"]]

    assert domains == ["tw.trip.com"]
    assert set(payload) == {"weekStart", "writingSnapshot"}


def test_payload_returns_none_for_missing_run(db):
    assert build_week_config_payload(db, run_id=999999, now=_now()) is None


def test_payload_returns_none_for_pending_run(db):
    run = _seed_run(db, status="pending")
    _seed_combo_with_guide(
        db, run, domain="tw.trip.com", type_code="form_howto",
        subtype_code="guide_single_day",
        guide_json=_v4_guide_json(),
    )

    assert build_week_config_payload(db, run_id=run.id, now=_now()) is None


def test_payload_has_no_generation_configs(db):
    # 2026-10-19 联调实测：中台只接受 weekStart / writingSnapshot / analysisReason，
    # 传入 generationConfigs 会被拒（code=400「请移除其他字段」）
    run = _seed_run(db, status="succeeded")
    _seed_combo_with_guide(
        db, run, domain="tw.trip.com", type_code="form_howto",
        subtype_code="guide_single_day",
        guide_json=_v4_guide_json(),
    )

    payload = build_week_config_payload(db, run_id=run.id, now=_now())

    assert "generationConfigs" not in payload
    assert "customerSegmentId" not in repr(payload)


# ---------------------------------------------------------------------------
# run 级 analysisReason 映射（骨架运行整体分析理由 SPEC §9；2026-10-19 中台联调
# 确认：analysisReason 是请求体顶层字段，不在 writingSnapshot 内）
# ---------------------------------------------------------------------------

REASON = (
    "### 本轮结论\n结论先行，含换行。\n\n"
    "### 写作建议与依据\n依据见 https://tw.trip.com/p1 。"
)


def _seed_new_version_run(db, *, status: str = "succeeded", reason: str | None = REASON):
    run = _seed_run(
        db,
        status=status,
        params={"run_analysis_version": 1, "project_name": "项目"},
    )
    run.analysis_reason = reason
    db.commit()
    return run


def test_payload_new_version_without_reason_returns_none(db):
    """新版 run 理由未就绪：不可推（None），推送入口自然不登录不 PUT。"""
    run = _seed_new_version_run(db, reason=None)
    _seed_combo_with_guide(
        db, run, domain="tw.trip.com", type_code="form_howto",
        subtype_code="guide_single_day",
        guide_json=_v4_guide_json(),
    )
    assert build_week_config_payload(db, run_id=run.id, now=_now()) is None


def test_payload_new_version_with_reason_single_run_level_field(db):
    """多 domain / 多 genre 只出现一个 run 级 analysisReason，Markdown 原文透传。"""
    run = _seed_new_version_run(db)
    _seed_combo_with_guide(
        db, run, domain="tw.trip.com", type_code="form_howto",
        subtype_code="guide_single_day",
        guide_json=_v4_guide_json(),
    )
    _seed_combo_with_guide(
        db, run, domain="tw.trip.com", type_code="form_howto",
        subtype_code="guide_multi_day",
        guide_json=_v4_guide_json(),
    )
    _seed_combo_with_guide(
        db, run, domain="m.toutiao.com", type_code="form_review",
        guide_json=_v4_guide_json(),
    )

    payload = build_week_config_payload(db, run_id=run.id, now=_now())
    assert payload is not None
    snapshot = payload["writingSnapshot"]
    assert payload["analysisReason"] == REASON
    assert set(payload) == {"weekStart", "writingSnapshot", "analysisReason"}
    assert len(snapshot["platforms"]) == 2
    # 理由只出现一次且只在顶层：snapshot / platforms / structures 内不出现该字段
    assert "analysisReason" not in snapshot
    assert "analysisReason" not in repr(snapshot["platforms"])


def test_payload_historical_run_has_no_reason_field(db):
    """历史 run（无 run_analysis_version）：旧 payload 形态不变。"""
    run = _seed_run(db, status="succeeded")
    _seed_combo_with_guide(
        db, run, domain="tw.trip.com", type_code="form_howto",
        subtype_code="guide_single_day",
        guide_json=_v4_guide_json(),
    )
    payload = build_week_config_payload(db, run_id=run.id, now=_now())
    assert payload is not None
    assert "analysisReason" not in payload
    assert set(payload) == {"weekStart", "writingSnapshot"}
