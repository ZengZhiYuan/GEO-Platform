"""Observation / fact-write 测试夹具助手。"""

from __future__ import annotations

from collections.abc import Callable, Iterator

from sqlalchemy import func, select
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
    QueryTask,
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

    bind = db.get_bind()
    IdSegmentAllocation.__table__.create(bind, checkfirst=True)
    for table in NEW_FACT_TABLES:
        table.create(bind, checkfirst=True)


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


def count_query_tasks(db: Session, run_id: int) -> int:
    return (
        db.scalar(
            select(func.count())
            .select_from(QueryTask)
            .where(QueryTask.run_id == run_id, QueryTask.is_deleted.is_(False))
        )
        or 0
    )


def build_fact_write_enabled(monkeypatch) -> Callable[[bool], None]:
    """覆盖 GEO_FACT_WRITE_ENABLED；create_run 只在创建事务内读取一次。"""

    def _set(enabled: bool) -> None:
        monkeypatch.setenv("GEO_FACT_WRITE_ENABLED", "true" if enabled else "false")
        get_settings.cache_clear()

    _set(False)
    return _set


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
