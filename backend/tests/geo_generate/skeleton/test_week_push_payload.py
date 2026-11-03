"""build_week_config_payload 组装测试（SPEC「2026-10-17-骨架周配置推送中台」§4）。"""

from datetime import datetime

import pytest

from app.geo_generate.models import SkeletonArticleGuide, SkeletonTask
from app.geo_generate.services.skeleton.week_push import build_week_config_payload
from tests.geo_generate.skeleton.conftest import _seed_run


def _guide_json(
    sections: str = "## 大纲\n要点：写什么。",
    buzzwords=None,
    max_destination_count: int = 0,
    perspective: str = "third",
    emotion: str = "low",
    emoji: str = "none",
) -> dict:
    return {
        "schema_version": 6,
        "sections": sections,
        "buzzwords": buzzwords if buzzwords is not None else [],
        "maxDestinationCount": max_destination_count,
        "perspective": perspective,
        "emotion": emotion,
        "emoji": emoji,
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
    run = _seed_run(
        db,
        status="succeeded",
        params={"week_start": "2026-10-12"},
    )
    # 故意乱序插入，验证输出按白名单序 / 一级声明序 / 叶子声明序排列
    # （article_type_code 恒为一级 code，叶子 code 放 article_subtype_code）
    _seed_combo_with_guide(
        db, run, domain="m.toutiao.com", type_code="form_review",
        guide_json=_guide_json(buzzwords=["亲测", "避雷"]),
    )
    _seed_combo_with_guide(
        db, run, domain="tw.trip.com", type_code="form_howto",
        subtype_code="guide_multi_day",
        guide_json=_guide_json(buzzwords=["抄作业"]),
    )
    _seed_combo_with_guide(
        db, run, domain="tw.trip.com", type_code="form_howto",
        subtype_code="guide_single_day",
        guide_json=_guide_json(),
    )
    _seed_combo_with_guide(
        db, run, domain="tw.trip.com", type_code="form_howto",
        guide_json=_guide_json(),  # 一级粒度组（subtype=''）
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
    assert single_day["maxDestinationCount"] == 0
    assert single_day["perspective"] == "third"
    assert single_day["emotion"] == "low"
    assert single_day["emoji"] == "none"

    review = payload["writingSnapshot"]["platforms"][1]["genres"][0]
    assert review["name"] == "游玩体验评价"
    assert [s["name"] for s in review["structures"]] == ["游玩体验评价"]
    review_structure = review["structures"][0]
    # buzzwords 以「、」拼接
    assert review_structure["buzzwords"] == "亲测、避雷"


def test_payload_includes_max_destination_count_for_multi_destination_guide(db):
    run = _seed_run(db, status="succeeded")
    _seed_combo_with_guide(
        db, run, domain="tw.trip.com", type_code="form_howto",
        subtype_code="guide_multi_day",
        guide_json=_guide_json(max_destination_count=3),
    )

    payload = build_week_config_payload(db, run_id=run.id, now=_now())
    structure = payload["writingSnapshot"]["platforms"][0]["genres"][0]["structures"][0]

    assert structure["maxDestinationCount"] == 3


def test_payload_includes_style_fields(db):
    run = _seed_run(db, status="succeeded")
    _seed_combo_with_guide(
        db, run, domain="tw.trip.com", type_code="form_howto",
        subtype_code="guide_multi_day",
        guide_json=_guide_json(
            perspective="first",
            emotion="high",
            emoji="many",
        ),
    )

    payload = build_week_config_payload(db, run_id=run.id, now=_now())
    structure = payload["writingSnapshot"]["platforms"][0]["genres"][0]["structures"][0]

    assert structure["perspective"] == "first"
    assert structure["emotion"] == "high"
    assert structure["emoji"] == "many"


def test_payload_v7_sends_title_alongside_emotion_and_emoji(db):
    run = _seed_run(db, status="succeeded")
    title = '标题先交代“读者任务”。\n再突出阅读收益。'
    guide = {
        **_guide_json(emotion="high", emoji="many"),
        "schema_version": 7,
        "title": title,
    }
    _seed_combo_with_guide(
        db, run, domain="tw.trip.com", type_code="form_howto", guide_json=guide,
    )
    payload = build_week_config_payload(db, run_id=run.id, now=_now())
    assert payload is not None
    structure = payload["writingSnapshot"]["platforms"][0]["genres"][0]["structures"][0]
    assert structure["title"] == title
    assert structure["emotion"] == "high"
    assert structure["emoji"] == "many"
    assert structure["writingOutline"] == "## 大纲\n要点：写什么。"
    assert "title_pattern" not in structure


@pytest.mark.parametrize("version", [4, 5, 6])
def test_payload_legacy_guide_omits_missing_title(db, version):
    run = _seed_run(db, status="succeeded")
    guide = {"schema_version": version, "sections": "## 历史大纲", "buzzwords": []}
    _seed_combo_with_guide(
        db, run, domain="tw.trip.com", type_code="form_howto", guide_json=guide,
    )
    payload = build_week_config_payload(db, run_id=run.id, now=_now())
    assert payload is not None
    structure = payload["writingSnapshot"]["platforms"][0]["genres"][0]["structures"][0]
    assert "title" not in structure
    assert structure["writingOutline"] == "## 历史大纲"


@pytest.mark.parametrize("bad_title", [None, "", " \n\t", 42, [], {}])
def test_payload_omits_invalid_title(db, bad_title):
    run = _seed_run(db, status="succeeded")
    guide = {**_guide_json(), "schema_version": 7, "title": bad_title}
    _seed_combo_with_guide(
        db, run, domain="tw.trip.com", type_code="form_howto", guide_json=guide,
    )
    payload = build_week_config_payload(db, run_id=run.id, now=_now())
    assert payload is not None
    structure = payload["writingSnapshot"]["platforms"][0]["genres"][0]["structures"][0]
    assert "title" not in structure


@pytest.mark.parametrize("level", [1, 2, 3, 4, 5, 6])
def test_payload_v9_passes_guide_word_count_level(db, level):
    """v9 guide 的 wordCountLevel（1–6 档）原样透传给中台。"""
    run = _seed_run(db, status="succeeded")
    guide = {
        **_guide_json(),
        "schema_version": 9,
        "title": "标题骨架。",
        "wordCountLevel": level,
    }
    _seed_combo_with_guide(
        db, run, domain="tw.trip.com", type_code="form_howto", guide_json=guide,
    )

    payload = build_week_config_payload(db, run_id=run.id, now=_now())
    structure = payload["writingSnapshot"]["platforms"][0]["genres"][0]["structures"][0]

    assert structure["wordCountLevel"] == level


@pytest.mark.parametrize("version", [4, 5, 6, 7, 8])
def test_payload_legacy_guide_falls_back_to_word_count_level_five(db, version):
    """历史 guide 无字数字段：回退 5，与改造前行为一致。"""
    run = _seed_run(db, status="succeeded")
    guide = {"schema_version": version, "sections": "## 历史大纲", "buzzwords": []}
    _seed_combo_with_guide(
        db, run, domain="tw.trip.com", type_code="form_howto", guide_json=guide,
    )

    payload = build_week_config_payload(db, run_id=run.id, now=_now())
    structure = payload["writingSnapshot"]["platforms"][0]["genres"][0]["structures"][0]

    assert structure["wordCountLevel"] == 5


@pytest.mark.parametrize("bad_level", [0, 7, -1, 8, True, "6", None])
def test_payload_invalid_word_count_level_falls_back_to_five(db, bad_level):
    """非法或异常字数码位不推给中台，回退 5。"""
    run = _seed_run(db, status="succeeded")
    guide = {
        **_guide_json(),
        "schema_version": 9,
        "title": "标题骨架。",
        "wordCountLevel": bad_level,
    }
    _seed_combo_with_guide(
        db, run, domain="tw.trip.com", type_code="form_howto", guide_json=guide,
    )

    payload = build_week_config_payload(db, run_id=run.id, now=_now())
    structure = payload["writingSnapshot"]["platforms"][0]["genres"][0]["structures"][0]

    assert structure["wordCountLevel"] == 5


def test_payload_accepts_legacy_v5_without_style_fields(db):
    """历史 v5 仍可推送：只带 maxDestinationCount，不补表达特征默认值。"""
    run = _seed_run(db, status="succeeded")
    _seed_combo_with_guide(
        db, run, domain="tw.trip.com", type_code="form_howto",
        subtype_code="guide_multi_day",
        guide_json={
            "schema_version": 5,
            "sections": "## 大纲",
            "buzzwords": ["避雷"],
            "maxDestinationCount": 2,
        },
    )

    payload = build_week_config_payload(db, run_id=run.id, now=_now())
    structure = payload["writingSnapshot"]["platforms"][0]["genres"][0]["structures"][0]

    assert structure["maxDestinationCount"] == 2
    for field in ("perspective", "emotion", "emoji"):
        assert field not in structure


def test_payload_accepts_legacy_v4_without_max_destination_count(db):
    """历史 v4 仍可推送；缺新字段时不补 0，避免误判为单一目的地。"""
    run = _seed_run(db, status="succeeded")
    _seed_combo_with_guide(
        db, run, domain="tw.trip.com", type_code="form_howto",
        subtype_code="guide_single_day",
        guide_json={"schema_version": 4, "sections": "## 大纲", "buzzwords": []},
    )

    payload = build_week_config_payload(db, run_id=run.id, now=_now())
    structure = payload["writingSnapshot"]["platforms"][0]["genres"][0]["structures"][0]

    assert "maxDestinationCount" not in structure
    for field in ("perspective", "emotion", "emoji"):
        assert field not in structure


def test_payload_week_start_uses_frozen_run_value_for_delayed_push(db):
    # run 创建时冻结 weekStart；即使延迟到下一周补推，也不重新按推送时间计算
    from zoneinfo import ZoneInfo

    shanghai = ZoneInfo("Asia/Shanghai")
    run = _seed_run(
        db,
        status="succeeded",
        params={"week_start": "2026-10-19"},
    )
    _seed_combo_with_guide(
        db, run, domain="tw.trip.com", type_code="form_howto",
        subtype_code="guide_single_day",
        guide_json=_guide_json(),
    )

    delayed = build_week_config_payload(
        db, run_id=run.id, now=datetime(2026, 10, 26, 0, 30, 0, tzinfo=shanghai)
    )

    assert delayed["weekStart"] == "2026-10-19"


def test_payload_genre_and_structure_share_name_for_childless_type(db):
    run = _seed_run(db, status="succeeded")
    # form_review 无二级：guide 挂一级粒度，structure 用一级自身（同名同描述）
    _seed_combo_with_guide(
        db, run, domain="m.dianping.com", type_code="form_review",
        guide_json=_guide_json(),
    )

    payload = build_week_config_payload(db, run_id=run.id, now=_now())
    platform = payload["writingSnapshot"]["platforms"][0]
    genre = platform["genres"][0]
    structure = genre["structures"][0]

    assert genre["name"] == "游玩体验评价"
    assert structure["name"] == genre["name"]
    assert structure["description"] == genre["description"]


def test_payload_skips_legacy_v3_and_non_succeeded_guides(db):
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
        guide_json=_guide_json(),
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
        guide_json=_guide_json(buzzwords=["避雷"]),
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
        guide_json=_guide_json(),
    )

    assert build_week_config_payload(db, run_id=run.id, now=_now()) is None


def test_payload_has_no_generation_configs(db):
    # 2026-10-19 联调实测：中台只接受 weekStart / writingSnapshot / analysisReason，
    # 传入 generationConfigs 会被拒（code=400「请移除其他字段」）
    run = _seed_run(db, status="succeeded")
    _seed_combo_with_guide(
        db, run, domain="tw.trip.com", type_code="form_howto",
        subtype_code="guide_single_day",
        guide_json=_guide_json(),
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
        guide_json=_guide_json(),
    )
    assert build_week_config_payload(db, run_id=run.id, now=_now()) is None


def test_payload_new_version_with_reason_single_run_level_field(db):
    """多 domain / 多 genre 只出现一个 run 级 analysisReason，Markdown 原文透传。"""
    run = _seed_new_version_run(db)
    _seed_combo_with_guide(
        db, run, domain="tw.trip.com", type_code="form_howto",
        subtype_code="guide_single_day",
        guide_json=_guide_json(),
    )
    _seed_combo_with_guide(
        db, run, domain="tw.trip.com", type_code="form_howto",
        subtype_code="guide_multi_day",
        guide_json=_guide_json(),
    )
    _seed_combo_with_guide(
        db, run, domain="m.toutiao.com", type_code="form_review",
        guide_json=_guide_json(),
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
        guide_json=_guide_json(),
    )
    payload = build_week_config_payload(db, run_id=run.id, now=_now())
    assert payload is not None
    assert "analysisReason" not in payload
    assert set(payload) == {"weekStart", "writingSnapshot"}
