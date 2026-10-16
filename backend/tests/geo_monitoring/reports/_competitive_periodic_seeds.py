"""二期竞争周期报告专用 fixture 种子：当前周期 + 紧邻上期、多平台、多竞品、含引用。

与共享基础 fixture（analyzed_run / rich_analyzed_run）隔离，避免污染。
基于 _task17_observation_seeds.seed_observation_report_project 的事实结构，
扩展为同一项目内跨两个自然周期的多 Run 场景，各 Run 的 prompt_set_version、
platform_codes、analysis_status 均可配置，用于 scope 与可比性断言。
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select

from app.core.id_generator_runtime import next_segment_id, shutdown_id_generator
from app.geo_monitoring.models import (
    AIPlatform,
    Brand,
    CoreKeyword,
    MonitorProject,
    MonitorRun,
    Prompt,
    PromptSet,
)
from app.geo_monitoring.observation_models import (
    CURRENT_FACT_SCHEMA_VERSION,
    CURRENT_METRIC_VERSION,
    CURRENT_NORMALIZATION_VERSION,
    Observation,
    ObservationAnalysisState,
    ObservationBrand,
    ObservationCitation,
)
from app.geo_monitoring.repositories import brand_facts as brand_facts_repo
from app.geo_monitoring.reports.period import compute_previous_period
from tests.geo_monitoring.observation_factories import (
    ensure_fact_tables,
    init_segment_ids,
)

__all__ = [
    "seed_competitive_periodic_project",
    "append_competitive_periodic_run",
    "seed_history_cited_works",
    "build_v2_scope_snapshot",
    "shutdown_id_generator",
    "HISTORY_PROMPT_SPECS",
    "HISTORY_LONG_QUESTION",
    "HISTORY_CITED_AT",
    "HISTORY_WORK_CREATED_AT",
]

# 2.6 富数据夹具的时间基准：入库时间固定、引用落在报告周期内（右开上界之前）。
# 2026-08-13 至 2026-08-16（period_end - 1 天）之间按小时铺开，留足上界余量。
HISTORY_WORK_CREATED_AT = datetime(2026, 6, 1, 0, 0, tzinfo=timezone.utc)
HISTORY_CITED_AT = datetime(2026, 8, 13, 1, 0, tzinfo=timezone.utc)
# 较长中文问题：验证卡片内长问题换行且不溢出页面
HISTORY_LONG_QUESTION = (
    "请比较各文旅品牌在夏季亲子游场景下的服务体验、行程安排与性价比，"
    "并说明推荐理由与适合人群；" * 4
)
# 与 seed_history_cited_works 配套的 Prompt 定义：一个问题较短、一个为长文本
HISTORY_PROMPT_SPECS = [
    {"code": "p1", "text": "哪个文旅品牌更值得推荐？"},
    {"code": "p2", "text": HISTORY_LONG_QUESTION},
]


def seed_history_cited_works(
    session_factory,
    seed: dict[str, Any],
    *,
    count: int = 6,
) -> list[int]:
    """为 2.6 建 ``count`` 篇「入库后被引用」的追踪作品，返回 work_id 列表（按引用次数降序）。

    覆盖设计要求的富数据形态：长 URL、无发布时间、两个引用平台、长中文问题、
    每篇引用次数递减（7、6、5……）。``created_at`` 固定为入库时刻，引用事件的
    ``business_at`` 落在 ``[created_at, period_end)`` 内。所有作品均未软删除。

    调用方需以 ``HISTORY_PROMPT_SPECS`` 建项目，使第二个 Prompt 为长中文问题；
    问题文本取自 ``Prompt.prompt_text``（与生产同源），不在卡片侧伪造。
    """
    from app.geo_monitoring.models import TrackedWork, WorkCitationEvent

    created_at = HISTORY_WORK_CREATED_AT
    long_url = "https://example.com/very/long/path/" + "segment-abcdefghij/" * 8
    prompt_ids = [seed["prompt_ids"][0], seed["prompt_ids"][-1]]
    work_ids: list[int] = []
    with session_factory() as db:
        for index in range(count):
            title = f"历史被引文章{index + 1}"
            work = TrackedWork(
                project_id=seed["project_id"],
                title=title,
                source_url=long_url if index == 0 else f"https://example.com/h{index}",
                normalized_url=(
                    long_url if index == 0 else f"https://example.com/h{index}"
                ),
                url_match_version=1,
                url_match_hash=f"history-work-{index}".ljust(64, "0")[:64],
                normalized_domain="example.com",
                source_name="示例站点" if index != 1 else None,
                source_type="news_media",
                # 第 6 篇无发布时间：卡片必须展示 ——
                published_at=(
                    None
                    if index == count - 1
                    else datetime(2026, 7, 1, 10, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
                ),
                published_at_source="article_record",
                link_status="normal",
                created_at=created_at,
            )
            db.add(work)
            db.flush()
            work_ids.append(work.id)
            citation_count = count + 1 - index  # 7、6、5、4、3、2
            for seq in range(citation_count):
                platform_code = "qwen" if seq % 2 == 0 else "deepseek"
                prompt_id = prompt_ids[seq % len(prompt_ids)]
                # 按小时铺开：全部事件落在 [created_at, period_end) 内，不被上界截断
                cited_at = HISTORY_CITED_AT + timedelta(hours=seq)
                db.add(
                    WorkCitationEvent(
                        project_id=seed["project_id"],
                        work_id=work.id,
                        observation_id=work.id * 1000 + seq,
                        run_id=seed["current_run_ids"][0],
                        prompt_id=prompt_id,
                        platform_code=platform_code,
                        business_at=cited_at,
                        stat_date=cited_at.date(),
                        matched_citation_count=1,
                        projection_version=1,
                        source_fact_schema_version=1,
                    )
                )
        db.commit()
    return work_ids


def _ensure_platforms(db, codes: tuple[str, ...]) -> None:
    display_names = {
        "qwen": "通义千问",
        "deepseek": "DeepSeek",
        "doubao": "豆包",
    }
    for code in codes:
        name = display_names.get(code, code)
        existing = db.execute(
            select(AIPlatform).where(AIPlatform.platform_code == code)
        ).scalar_one_or_none()
        if existing is None:
            db.add(
                AIPlatform(
                    platform_code=code,
                    platform_name=name,
                    adapter_type="openai_compatible",
                    enabled=True,
                )
            )
        else:
            existing.platform_name = name


def seed_competitive_periodic_project(
    session_factory,
    *,
    report_type: str = "weekly",
    current_start: datetime | None = None,
    previous_start: datetime | None = None,
    current_runs: list[dict[str, Any]] | None = None,
    previous_runs: list[dict[str, Any]] | None = None,
    with_competitor: bool = True,
    with_citations: bool = True,
    core_keywords: list[str] | None = None,
    prompt_specs: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """构建二期报告所需的跨期项目数据。

    ``current_start`` 为当前周期左边界（默认 2026-08-10，周一，Asia/Shanghai 自然周）；
    ``previous_start`` 未提供时由 ``compute_previous_period`` 推导紧邻上期。
    每个 run spec 支持：completed_at、platform_codes、prompt_set_version、
    analysis_status、target_rank、competitor_rank；缺省 completed_at 落在对应周期
    内首日，其余字段取合理默认。返回 project_id、prompt_set_id、各期 run ids 与
    对应 prompt_set_id 等标识，供断言使用。
    """
    with session_factory() as db:
        ensure_fact_tables(db)
        db.commit()
    init_segment_ids(session_factory)

    if current_start is None:
        current_start = datetime(2026, 8, 10, 0, 0, 0)  # 2026-08-10 是周一
    if current_start.tzinfo is None:
        # naive 输入按项目时区解释，保证后续周期计算语义一致
        current_start = current_start.replace(tzinfo=ZoneInfo("Asia/Shanghai"))
    if previous_start is None:
        previous_start, _ = compute_previous_period(report_type, current_start)
    period_end = current_start + timedelta(days=7)
    previous_end = previous_start + timedelta(days=7)

    def default_runs(base_day: datetime) -> list[dict[str, Any]]:
        return [
            {
                "completed_at": base_day + timedelta(days=1, hours=12),
                "platform_codes": ("qwen", "deepseek"),
                "prompt_set_version": "v1",
                "analysis_status": "completed",
                "target_rank": 1,
                "competitor_rank": 2,
            }
        ]

    current_specs = current_runs if current_runs is not None else default_runs(current_start)
    previous_specs = (
        previous_runs if previous_runs is not None else default_runs(previous_start)
    )

    with session_factory() as db:
        ensure_fact_tables(db)
        all_codes: list[str] = []
        for spec in [*previous_specs, *current_specs]:
            for code in spec.get("platform_codes", ("qwen", "deepseek")):
                if code not in all_codes:
                    all_codes.append(code)
        _ensure_platforms(db, tuple(all_codes))
        project = MonitorProject(
            project_name="competitive-periodic-v2",
            status="active",
            timezone="Asia/Shanghai",
            report_title="品牌竞争分析",
        )
        db.add(project)
        db.flush()
        target = Brand(
            project_id=project.id,
            brand_name="目标品牌",
            brand_type="target",
            status="active",
        )
        brands = [target]
        competitor = None
        if with_competitor:
            competitor = Brand(
                project_id=project.id,
                brand_name="竞品A",
                brand_type="competitor",
                status="active",
            )
            brands.append(competitor)
        db.add_all(brands)
        db.flush()

        prompt_set = PromptSet(
            project_id=project.id,
            set_name="cp-v2",
            version_no="v1",
            status="active",
            prompt_count=1,
        )
        db.add(prompt_set)
        db.flush()
        kw_id_by_name: dict[str, int] = {}
        for idx, name in enumerate(core_keywords or []):
            kw = CoreKeyword(
                project_id=project.id, keyword=name, sort_order=idx, enabled=True
            )
            db.add(kw)
            db.flush()
            kw_id_by_name[name] = kw.id

        specs = prompt_specs if prompt_specs is not None else [
            {"code": "p1", "text": "哪个文旅品牌更值得推荐？", "core_keyword": None}
        ]
        prompts: list[Prompt] = []
        invalid_by_code: dict[str, int] = {}
        for spec in specs:
            kw_name = spec.get("core_keyword")
            prompts.append(
                Prompt(
                    prompt_set_id=prompt_set.id,
                    prompt_code=spec["code"],
                    prompt_text=spec.get("text", spec["code"]),
                    prompt_type=spec.get("prompt_type", "brand_recommendation"),
                    contains_brand=bool(spec.get("contains_brand", False)),
                    core_keyword_id=kw_id_by_name.get(kw_name) if kw_name else None,
                    enabled=True,
                    sort_order=len(prompts),
                )
            )
            invalid_by_code[spec["code"]] = int(spec.get("invalid_count", 0))
        db.add_all(prompts)
        db.flush()
        prompt_set.prompt_count = len(prompts)
        prompt = prompts[0]  # 兼容既有单 prompt 引用

        run_ids: dict[str, int] = {}
        current_run_ids: list[int] = []
        previous_run_ids: list[int] = []

        def build_run(spec: dict[str, Any], period_label: str) -> None:
            codes = tuple(spec.get("platform_codes", ("qwen", "deepseek")))
            completed_at = spec.get("completed_at")
            if completed_at is None:
                base = current_start if period_label == "current" else previous_start
                completed_at = base + timedelta(days=1, hours=12)
            run_no = spec.get("run_no") or f"CP-{period_label}-{uuid.uuid4().hex[:8]}"
            run = MonitorRun(
                run_no=run_no,
                project_id=project.id,
                prompt_set_id=prompt_set.id,
                prompt_set_version=spec.get("prompt_set_version", "v1"),
                collection_source="official",
                normalization_version=CURRENT_NORMALIZATION_VERSION,
                metric_version=CURRENT_METRIC_VERSION,
                fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
                fact_integrity_status="passed",
                platform_codes=list(codes),
                status="completed",
                collection_status="completed",
                analysis_status=spec.get("analysis_status", "completed"),
                completed_at=completed_at,
                finished_at=completed_at,
                total_tasks=len(codes),
                expected_query_count=len(codes),
                succeeded_tasks=len(codes),
                valid_answer_count=len(codes),
            )
            db.add(run)
            db.flush()
            run_ids[run_no] = run.id
            scopes = brand_facts_repo.freeze_run_brand_scope(db, run)
            target_scope = next(s for s in scopes if s.brand_role == "target")
            competitor_scope = None
            if competitor is not None:
                competitor_scope = next(
                    (
                        s
                        for s in scopes
                        if s.configured_brand_id_snapshot == competitor.id
                    ),
                    None,
                )
            target_rank = spec.get("target_rank", 1)
            competitor_rank = spec.get("competitor_rank", 2)
            for prompt in prompts:
                invalid_left = invalid_by_code.get(prompt.prompt_code, 0)
                for obs_index, platform_code in enumerate(codes):
                    is_valid = obs_index >= invalid_left
                    obs = Observation(
                        id=next_segment_id(),
                        project_id=project.id,
                        run_id=run.id,
                        prompt_id=prompt.id,
                        platform_code=platform_code,
                        status="success",
                        is_valid=is_valid,
                        contains_brand=False,
                        raw_text=f"{target.brand_name} 优于竞品",
                        normalized_text=f"{target.brand_name} 优于竞品",
                        normalization_version=CURRENT_NORMALIZATION_VERSION,
                        collected_at=completed_at,
                    )
                    db.add(obs)
                    db.flush()
                    db.add(
                        ObservationAnalysisState(
                            id=next_segment_id(),
                            observation_id=obs.id,
                            observation_brand_id=None,
                            analyzer_code="brand",
                            status="success",
                            analysis_version=CURRENT_NORMALIZATION_VERSION,
                        )
                    )
                    db.add(
                        ObservationBrand(
                            id=next_segment_id(),
                            observation_id=obs.id,
                            run_brand_scope_id=target_scope.id,
                            is_mentioned=True,
                            mention_count=1,
                            first_position=0,
                            rank_no=target_rank,
                            sentiment_label="positive",
                            analysis_version=CURRENT_NORMALIZATION_VERSION,
                        )
                    )
                    if competitor_scope is not None:
                        db.add(
                            ObservationBrand(
                                id=next_segment_id(),
                                observation_id=obs.id,
                                run_brand_scope_id=competitor_scope.id,
                                is_mentioned=True,
                                mention_count=1,
                                first_position=10,
                                rank_no=competitor_rank,
                                sentiment_label="neutral",
                                analysis_version=CURRENT_NORMALIZATION_VERSION,
                            )
                        )
                    if with_citations:
                        db.add(
                            ObservationAnalysisState(
                                id=next_segment_id(),
                                observation_id=obs.id,
                                observation_brand_id=None,
                                analyzer_code="citation",
                                status="success",
                                analysis_version=CURRENT_NORMALIZATION_VERSION,
                            )
                        )
                        domain = (
                            "news.example.com"
                            if platform_code == "qwen"
                            else "example.com"
                        )
                        db.add(
                            ObservationCitation(
                                id=next_segment_id(),
                                observation_id=obs.id,
                                citation_no=1,
                                title=f"{platform_code}-src",
                                url=f"https://{domain}/a",
                                domain=domain,
                                normalized_url=f"https://{domain}/a",
                                normalized_domain=domain,
                                source_type=(
                                    "media" if platform_code == "qwen" else "official"
                                ),
                                site_name="示例站点",
                                is_citation=True,
                            )
                        )
            if period_label == "current":
                current_run_ids.append(run.id)
            else:
                previous_run_ids.append(run.id)

        for spec in previous_specs:
            build_run(spec, "previous")
        for spec in current_specs:
            build_run(spec, "current")

        db.commit()
        return {
            "project_id": project.id,
            "prompt_set_id": prompt_set.id,
            "prompt_id": prompt.id,
            "prompt_ids": [p.id for p in prompts],
            "current_start": current_start,
            "period_end": period_end,
            "previous_start": previous_start,
            "previous_end": previous_end,
            "current_run_ids": current_run_ids,
            "previous_run_ids": previous_run_ids,
        }


def append_competitive_periodic_run(
    session_factory,
    seed: dict[str, Any],
    *,
    period: str = "current",
    completed_at: datetime | None = None,
    platform_codes: tuple[str, ...] = ("qwen", "deepseek"),
    prompt_set_version: str = "v1",
    analysis_status: str = "completed",
    target_rank: int = 3,
    competitor_rank: int = 4,
) -> int:
    """向 seed_competitive_periodic_project 建好的项目追加一个合格 Run（含观测）。

    冻结范围回归专用：实时 scope 解析会纳入该 Run，冻结解析必须忽略它。
    返回新 Run 的 id。
    """
    init_segment_ids(session_factory)
    with session_factory() as db:
        project = db.get(MonitorProject, seed["project_id"])
        prompts = sorted(
            db.execute(
                select(Prompt).where(
                    Prompt.id.in_(tuple(seed["prompt_ids"]) or (-1,))
                )
            )
            .scalars()
            .all(),
            key=lambda p: p.sort_order,
        )
        target = db.execute(
            select(Brand).where(
                Brand.project_id == project.id,
                Brand.brand_type == "target",
                Brand.is_deleted.is_(False),
            )
        ).scalars().first()
        competitor = db.execute(
            select(Brand).where(
                Brand.project_id == project.id,
                Brand.brand_type == "competitor",
                Brand.is_deleted.is_(False),
            )
        ).scalars().first()
        base = seed["current_start"] if period == "current" else seed["previous_start"]
        if completed_at is None:
            completed_at = base + timedelta(days=3, hours=6)
        codes = tuple(platform_codes)
        run = MonitorRun(
            run_no=f"CP-append-{uuid.uuid4().hex[:8]}",
            project_id=project.id,
            prompt_set_id=seed["prompt_set_id"],
            prompt_set_version=prompt_set_version,
            collection_source="official",
            normalization_version=CURRENT_NORMALIZATION_VERSION,
            metric_version=CURRENT_METRIC_VERSION,
            fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
            fact_integrity_status="passed",
            platform_codes=list(codes),
            status="completed",
            collection_status="completed",
            analysis_status=analysis_status,
            completed_at=completed_at,
            finished_at=completed_at,
            total_tasks=len(codes),
            expected_query_count=len(codes),
            succeeded_tasks=len(codes),
            valid_answer_count=len(codes),
        )
        db.add(run)
        db.flush()
        scopes = brand_facts_repo.freeze_run_brand_scope(db, run)
        target_scope = next(s for s in scopes if s.brand_role == "target")
        competitor_scope = None
        if competitor is not None:
            competitor_scope = next(
                (
                    s
                    for s in scopes
                    if s.configured_brand_id_snapshot == competitor.id
                ),
                None,
            )
        for prompt in prompts:
            for platform_code in codes:
                obs = Observation(
                    id=next_segment_id(),
                    project_id=project.id,
                    run_id=run.id,
                    prompt_id=prompt.id,
                    platform_code=platform_code,
                    status="success",
                    is_valid=True,
                    contains_brand=False,
                    raw_text=f"{target.brand_name} 优于竞品",
                    normalized_text=f"{target.brand_name} 优于竞品",
                    normalization_version=CURRENT_NORMALIZATION_VERSION,
                    collected_at=completed_at,
                )
                db.add(obs)
                db.flush()
                db.add(
                    ObservationAnalysisState(
                        id=next_segment_id(),
                        observation_id=obs.id,
                        observation_brand_id=None,
                        analyzer_code="brand",
                        status="success",
                        analysis_version=CURRENT_NORMALIZATION_VERSION,
                    )
                )
                db.add(
                    ObservationBrand(
                        id=next_segment_id(),
                        observation_id=obs.id,
                        run_brand_scope_id=target_scope.id,
                        is_mentioned=True,
                        mention_count=1,
                        first_position=0,
                        rank_no=target_rank,
                        sentiment_label="positive",
                        analysis_version=CURRENT_NORMALIZATION_VERSION,
                    )
                )
                if competitor_scope is not None:
                    db.add(
                        ObservationBrand(
                            id=next_segment_id(),
                            observation_id=obs.id,
                            run_brand_scope_id=competitor_scope.id,
                            is_mentioned=True,
                            mention_count=1,
                            first_position=10,
                            rank_no=competitor_rank,
                            sentiment_label="neutral",
                            analysis_version=CURRENT_NORMALIZATION_VERSION,
                        )
                    )
        db.commit()
        return run.id


def build_v2_scope_snapshot(
    seed: dict[str, Any],
    *,
    scope_schema_version: int = 2,
    template_code: str = "competitive_periodic_v2",
    report_type: str = "weekly",
    period_start: str | None = None,
    period_end: str | None = None,
    current_run_ids: list[int] | None = None,
    previous_run_ids: list[int] | None = None,
    current_completeness: str = "complete",
    previous_completeness: str = "complete",
    prompt_ids: list[int] | None = None,
    platform_codes: list[str] | None = None,
    comparison: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """构造与 seed 一致的可再生 schema v2 冻结快照（测试专用）。

    快照中的 comparison 是冻结结论（再生时直接复用）；previous 为空时与
    真实渲染一致地生成 ``no_previous_data`` 不可比结论。
    """
    final_previous = (
        list(seed["previous_run_ids"])
        if previous_run_ids is None
        else previous_run_ids
    )
    if comparison is None:
        comparison = (
            {
                "comparable": False,
                "reason_code": "no_previous_data",
                "reason_text": "上期无有效观测数据",
            }
            if not final_previous
            else {"comparable": True, "reason_code": None, "reason_text": None}
        )
    return {
        "scope_schema_version": scope_schema_version,
        "template_code": template_code,
        "report_type": report_type,
        "period_start": period_start or seed["current_start"].isoformat(),
        "period_end": period_end or seed["period_end"].isoformat(),
        "current": {
            "run_ids": (
                list(seed["current_run_ids"])
                if current_run_ids is None
                else current_run_ids
            ),
            "data_completeness": current_completeness,
        },
        "previous": {
            "run_ids": final_previous,
            "data_completeness": previous_completeness,
        },
        "prompt_ids": prompt_ids,
        "platform_codes": list(platform_codes) if platform_codes is not None else None,
        "comparison": comparison,
    }
