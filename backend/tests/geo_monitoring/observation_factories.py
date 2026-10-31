"""Observation / fact-write 测试夹具助手。"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timezone
from typing import Any

from sqlalchemy.orm import Session, sessionmaker

from app.core.config import get_settings
from app.core.id_generator_runtime import (
    initialize_id_generator,
    shutdown_id_generator,
)
from app.geo_monitoring.models import (
    AIPlatform,
    Brand,
    BrandAlias,
    MonitorProject,
    Prompt,
    PromptSet,
)
from app.geo_monitoring.schemas import RunCreate
from app.geo_monitoring.services import collection as collection_service
from app.models.id_segment import IdSegmentAllocation

MATRIX_PROMPT_COUNT = 30
MATRIX_PLATFORM_COUNT = 8
TEST_ID_NAMESPACE = 12


def ensure_fact_tables(db: Session) -> None:
    """确保号段表与 Observation 事实表存在（SQLite create_all 可能早于 import）。"""
    from app.geo_monitoring.observation_models import NEW_FACT_TABLES
    from app.geo_monitoring.source_article_models import (
        BrandSentimentPhraseCitation,
    )

    bind = db.get_bind()
    IdSegmentAllocation.__table__.create(bind, checkfirst=True)
    for table in NEW_FACT_TABLES:
        table.create(bind, checkfirst=True)
    BrandSentimentPhraseCitation.__table__.create(bind, checkfirst=True)


def init_segment_ids(session_factory: sessionmaker[Session]) -> None:
    shutdown_id_generator()
    initialize_id_generator(session_factory, namespace=TEST_ID_NAMESPACE)


def configure_collection_runtime(session_factory: sessionmaker[Session]) -> None:
    get_settings.cache_clear()
    collection_service.configure_runtime(
        collection_service.build_default_runtime(
            session_factory=session_factory,
            runtime_settings=get_settings(),
        )
    )


def seed_matrix_graph(
    db: Session,
    *,
    prompt_count: int = MATRIX_PROMPT_COUNT,
    platform_count: int = MATRIX_PLATFORM_COUNT,
    target_brand_name: str = "杭州宋城",
    target_aliases: tuple[str, ...] = ("宋城千古情",),
) -> dict:
    """装配 project / brands / prompts / platforms，供 create_run 矩阵测试。"""
    ensure_fact_tables(db)
    project = MonitorProject(project_name="事实写入矩阵", status="active")
    db.add(project)
    db.flush()

    target = Brand(
        project_id=project.id,
        brand_name=target_brand_name,
        brand_type="target",
        status="active",
    )
    competitor = Brand(
        project_id=project.id,
        brand_name="竞品乐园",
        brand_type="competitor",
        status="active",
    )
    db.add_all([target, competitor])
    db.flush()
    for alias_name in target_aliases:
        db.add(
            BrandAlias(
                brand_id=target.id,
                alias_name=alias_name,
                match_mode="contains",
                enabled=True,
            )
        )

    prompt_set = PromptSet(
        project_id=project.id,
        set_name="矩阵提示词",
        version_no="v1",
        status="active",
        prompt_count=prompt_count,
    )
    db.add(prompt_set)
    db.flush()
    for index in range(prompt_count):
        text = (
            f"{target_brand_name}怎么样？"
            if index % 5 == 0
            else f"文旅推荐问题 {index + 1}"
        )
        db.add(
            Prompt(
                prompt_set_id=prompt_set.id,
                prompt_code=f"p{index + 1:02d}",
                prompt_text=text,
                content_hash=f"{index:064d}",
                contains_brand=(index % 5 == 0),
                enabled=True,
                sort_order=index,
            )
        )
    db.flush()

    platforms: list[AIPlatform] = []
    for index in range(platform_count):
        platforms.append(
            AIPlatform(
                platform_code=f"matrix_p{index + 1}",
                platform_name=f"矩阵平台{index + 1}",
                adapter_type="openai_compatible",
                model_name=f"matrix-model-{index + 1}",
                enabled=True,
            )
        )
    db.add_all(platforms)
    db.commit()

    platform_codes = [p.platform_code for p in platforms]
    return {
        "project_id": project.id,
        "prompt_set_id": prompt_set.id,
        "platform_codes": platform_codes,
        "target_brand_id": target.id,
        "competitor_brand_id": competitor.id,
        "run_payload": RunCreate(
            project_id=project.id,
            collection_source="official",
            platform_codes=platform_codes,
        ),
    }


def seed_observation_with_attempt(
    db: Session,
    *,
    run_no: str = "RUN-OBS",
    task_id: str = "task-obs-1",
    subtask_id: str = "subtask-obs-1",
    provider_mode: str = "reasoning_search",
    platform_code: str = "molizhishu_deepseek_web",
    observation_status: str = "running",
    project_name: str = "观察回调",
) -> dict:
    """种子 fact-schema Run + 单个 Observation + 已提交 provider 的 CollectionAttempt。

    用于 callback / stop / batch 等需要 Attempt 唯一键解析的测试；返回各实体 id。
    """
    from sqlalchemy.orm import sessionmaker

    from app.core.id_generator_runtime import next_segment_ids
    from app.geo_monitoring.models import MonitorRun
    from app.geo_monitoring.observation_models import (
        CURRENT_FACT_SCHEMA_VERSION,
        CURRENT_METRIC_VERSION,
        CURRENT_NORMALIZATION_VERSION,
        CollectionAttempt,
        Observation,
    )

    ensure_fact_tables(db)
    init_segment_ids(sessionmaker(bind=db.get_bind(), future=True, expire_on_commit=False))
    project = MonitorProject(project_name=project_name, status="active")
    db.add(project)
    db.flush()
    prompt_set = PromptSet(
        project_id=project.id,
        set_name="集",
        version_no="v1",
        status="active",
    )
    db.add(prompt_set)
    db.flush()
    prompt = Prompt(
        prompt_set_id=prompt_set.id,
        prompt_code="p1",
        prompt_text="哪个品牌更好？",
    )
    db.add(prompt)
    db.flush()
    db.add(
        AIPlatform(
            platform_code=platform_code,
            platform_name="DeepSeek 网页端",
            model_name="molizhishu:deepseek",
            adapter_type="molizhishu",
            enabled=True,
            extra_config={"molizhishu_platform": "deepseek"},
        )
    )
    run = MonitorRun(
        run_no=f"{run_no}-{project.id}",
        project_id=project.id,
        prompt_set_id=prompt_set.id,
        prompt_set_version=prompt_set.version_no,
        collection_source="molizhishu",
        platform_codes=[platform_code],
        status="collecting",
        collection_status="running",
        total_tasks=1,
        expected_query_count=1,
        provider_mode_by_platform={platform_code: provider_mode},
        fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
        normalization_version=CURRENT_NORMALIZATION_VERSION,
        metric_version=CURRENT_METRIC_VERSION,
        fact_integrity_status="pending",
    )
    db.add(run)
    db.flush()
    observation_id, attempt_id = next_segment_ids(2)
    observation = Observation(
        id=observation_id,
        project_id=project.id,
        run_id=run.id,
        prompt_id=prompt.id,
        platform_code=platform_code,
        status=observation_status,
        is_valid=False,
        contains_brand=False,
        normalization_version=CURRENT_NORMALIZATION_VERSION,
    )
    db.add(observation)
    db.flush()
    attempt = CollectionAttempt(
        id=attempt_id,
        observation_id=observation.id,
        attempt_no=1,
        provider_mode=provider_mode,
        provider_task_id=task_id,
        provider_subtask_id=subtask_id,
        provider_platform_code=platform_code,
        provider_status="running",
        request_json={
            "molizhishu_task_id": task_id,
            "molizhishu_subtask_id": subtask_id,
            "molizhishu_mode": provider_mode,
        },
    )
    db.add(attempt)
    db.commit()
    return {
        "run_id": run.id,
        "observation_id": observation.id,
        "attempt_id": attempt.id,
        "prompt_id": prompt.id,
        "platform_code": platform_code,
        "provider_task_id": task_id,
        "provider_subtask_id": subtask_id,
        "project_id": project.id,
    }


def build_run_payload_fixture(
    db: Session,
    session_factory: sessionmaker[Session],
    monkeypatch,
) -> Iterator[RunCreate]:
    """30×8 矩阵图 + 号段初始化 + 跳过运行时平台凭证校验。"""
    init_segment_ids(session_factory)
    configure_collection_runtime(session_factory)
    monkeypatch.setattr(
        "app.geo_monitoring.adapters.registry.validate_resolved_platforms_runtime",
        lambda *args, **kwargs: None,
    )
    seeded = seed_matrix_graph(db)
    try:
        yield seeded["run_payload"]
    finally:
        shutdown_id_generator()
        collection_service.reset_runtime()
        get_settings.cache_clear()


def create_fact_run(
    db: Session,
    *,
    with_sentiment: bool = False,
    platforms: tuple[str, ...] = ("qwen",),
) -> dict[str, Any]:
    """种子可被 run_analysis 分析的事实 schema Run（Task 5：Observation 唯一事实源）。

    Observation（contains_brand / raw_text / normalized_text）供
    load_run_context 读取，不再创建 legacy QueryTask / Answer 行；
    ``with_sentiment=True`` 时追加冻结 RunBrandScope + 已提及 ObservationBrand，
    使 extract_brand_sentiment 节点走 Observation 情感事实路径。
    """
    from app.core.id_generator_runtime import next_segment_ids
    from app.geo_monitoring.models import MonitorRun
    from app.geo_monitoring.observation_models import (
        CURRENT_FACT_SCHEMA_VERSION,
        CURRENT_METRIC_VERSION,
        CURRENT_NORMALIZATION_VERSION,
        Observation,
        ObservationBrand,
    )
    from app.geo_monitoring.repositories import brand_facts as brand_facts_repo

    ensure_fact_tables(db)
    project = MonitorProject(
        project_name="Task4 分析权威",
        status="active",
        official_domain="example.com",
    )
    db.add(project)
    db.flush()

    target = Brand(
        project_id=project.id,
        brand_name="目标品牌",
        brand_type="target",
        status="active",
    )
    competitor = Brand(
        project_id=project.id,
        brand_name="竞品B",
        brand_type="competitor",
        status="active",
    )
    db.add_all([target, competitor])
    db.flush()

    prompt_set = PromptSet(
        project_id=project.id,
        set_name="task4",
        version_no="v1",
        status="active",
    )
    db.add(prompt_set)
    db.flush()
    prompt = Prompt(
        prompt_set_id=prompt_set.id,
        prompt_code="a1",
        prompt_text="哪个品牌更好？",
    )
    db.add(prompt)
    db.flush()

    for code in platforms:
        db.add(
            AIPlatform(
                platform_code=code,
                platform_name=code,
                model_name=f"{code}-model",
                enabled=True,
            )
        )

    run = MonitorRun(
        run_no="RUN-TASK4-1",
        project_id=project.id,
        prompt_set_id=prompt_set.id,
        prompt_set_version="v1",
        platform_codes=list(platforms),
        status="completed",
        collection_status="completed",
        analysis_status="pending",
        total_tasks=len(platforms),
        expected_query_count=len(platforms),
        succeeded_tasks=len(platforms),
        valid_answer_count=len(platforms),
        collection_source="official",
        fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
        normalization_version=CURRENT_NORMALIZATION_VERSION,
        metric_version=CURRENT_METRIC_VERSION,
        fact_integrity_status="pending",
    )
    db.add(run)
    db.flush()

    scopes_by_brand: dict[int, Any] = {}
    if with_sentiment:
        scopes_by_brand = {
            scope.configured_brand_id_snapshot: scope
            for scope in brand_facts_repo.freeze_run_brand_scope(db, run)
            if scope.configured_brand_id_snapshot is not None
        }

    observation_ids: list[int] = []
    now = datetime.now(timezone.utc)
    for platform_code in platforms:
        text = "目标品牌视觉冲击力极强，舞台效果很震撼，但价格偏高，优于竞品B。"
        observation = Observation(
            id=next_segment_ids(1)[0],
            project_id=project.id,
            run_id=run.id,
            prompt_id=prompt.id,
            platform_code=platform_code,
            status="success",
            is_valid=True,
            contains_brand=True,
            raw_text=text,
            normalized_text=text,
            model_name=f"{platform_code}-model",
            collected_at=now,
            normalization_version=CURRENT_NORMALIZATION_VERSION,
        )
        db.add(observation)
        db.flush()
        if with_sentiment:
            db.add_all(
                [
                    ObservationBrand(
                        id=next_segment_ids(1)[0],
                        observation_id=observation.id,
                        run_brand_scope_id=scopes_by_brand[target.id].id,
                        is_mentioned=True,
                        mention_count=1,
                        first_position=0,
                        rank_no=1,
                        rank_source="local",
                        analysis_version=CURRENT_NORMALIZATION_VERSION,
                    ),
                    ObservationBrand(
                        id=next_segment_ids(1)[0],
                        observation_id=observation.id,
                        run_brand_scope_id=scopes_by_brand[competitor.id].id,
                        is_mentioned=True,
                        mention_count=1,
                        first_position=8,
                        rank_no=2,
                        rank_source="local",
                        analysis_version=CURRENT_NORMALIZATION_VERSION,
                    ),
                ]
            )
            observation_ids.append(observation.id)
    db.commit()
    return {
        "run_id": run.id,
        "project_id": project.id,
        "prompt_id": prompt.id,
        "target_brand_id": target.id,
        "competitor_brand_id": competitor.id,
        "platform_codes": list(platforms),
        "observation_ids": observation_ids,
    }
