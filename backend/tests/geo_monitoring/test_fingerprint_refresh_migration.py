"""0058 定义指纹刷新迁移契约测试（SQLite 在线执行）。

只刷新 active、未删除 PromptSet 的 ``definition_fingerprint``（新口径不含目标品牌
description）；archived 集保留原值；无目标品牌保持 NULL；重复执行零语义变化；
downgrade 拒绝；刷新结果与运行时 ``compute_definition_fingerprint`` 同口径。
"""

from hashlib import sha256
import json
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.pool import StaticPool

import importlib.util

_MIGRATION_PATH = (
    Path(__file__).resolve().parents[2]
    / "alembic"
    / "versions"
    / "20260831_0058_geo_monitoring_fingerprint_description_exclusion.py"
)


def _load_migration():
    spec = importlib.util.spec_from_file_location("migration_0058", _MIGRATION_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def engine():
    """按当前 ORM 建最小表集（迁移触碰的表）。"""
    from app.core.database import Base
    from app.geo_monitoring import models  # noqa: F401

    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(
        engine,
        tables=[
            table
            for table in Base.metadata.sorted_tables
            if table.name
            in {
                "geo_monitor_project",
                "geo_brand",
                "geo_brand_alias",
                "geo_core_keyword",
                "geo_prompt_set",
                "geo_prompt",
            }
        ],
    )
    yield engine
    engine.dispose()


def _run_upgrade(engine) -> None:
    from alembic.operations import Operations
    from alembic.runtime.migration import MigrationContext

    migration = _load_migration()
    with engine.begin() as conn:
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            migration.upgrade()


def _seed_project(engine, *, project_id, platform_codes=None) -> int:
    import json as _json

    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO geo_monitor_project (id, project_name, status, "
                "default_platform_codes, deep_thinking_enabled_by_platform, "
                "search_enabled_by_platform, is_deleted, created_at, updated_at) "
                "VALUES (:id, '迁移项目', 'active', :platforms, '{}', '{}', 0, "
                "'2026-07-01 00:00:00', '2026-07-01 00:00:00')"
            ),
            {
                "id": project_id,
                "platforms": _json.dumps(platform_codes or []),
            },
        )
    return project_id


def _seed_target_brand(
    engine, *, project_id, description="知识库介绍", official_domain=None
) -> int:
    with engine.begin() as conn:
        result = conn.execute(
            text(
                "INSERT INTO geo_brand (project_id, brand_name, brand_type, "
                "official_domain, description, status, is_deleted, "
                "activation_generation, created_at, updated_at) "
                "VALUES (:pid, '宋城演艺', 'target', :domain, :desc, 'active', 0, 1, "
                "'2026-07-01 00:00:00', '2026-07-01 00:00:00')"
            ),
            {"pid": project_id, "desc": description, "domain": official_domain},
        )
        return int(result.lastrowid)


def _seed_alias(engine, *, brand_id, alias_name) -> None:
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO geo_brand_alias (brand_id, alias_name, match_mode, "
                "context_keywords, is_deleted, enabled, created_at, updated_at) "
                "VALUES (:bid, :name, 'contains', '[]', 0, 1, "
                "'2026-07-01 00:00:00', '2026-07-01 00:00:00')"
            ),
            {"bid": brand_id, "name": alias_name},
        )


def _seed_keyword(engine, *, project_id, keyword, description=None, sort_order=1) -> int:
    with engine.begin() as conn:
        result = conn.execute(
            text(
                "INSERT INTO geo_core_keyword (project_id, keyword, description, "
                "sort_order, enabled, is_deleted, created_at, updated_at) "
                "VALUES (:pid, :keyword, :desc, :sort, 1, 0, "
                "'2026-07-01 00:00:00', '2026-07-01 00:00:00')"
            ),
            {"pid": project_id, "keyword": keyword, "desc": description, "sort": sort_order},
        )
        return int(result.lastrowid)


def _seed_prompt_set(
    engine, *, project_id, version_no, status="active", fingerprint=None
) -> int:
    with engine.begin() as conn:
        result = conn.execute(
            text(
                "INSERT INTO geo_prompt_set (project_id, set_name, version_no, "
                "status, definition_fingerprint, created_at, updated_at) "
                "VALUES (:pid, '迁移集', :version_no, :status, :fp, "
                "'2026-07-01 00:00:00', '2026-07-01 00:00:00')"
            ),
            {
                "pid": project_id,
                "version_no": version_no,
                "status": status,
                "fp": fingerprint,
            },
        )
        return int(result.lastrowid)


def _seed_prompt(
    engine, *, prompt_set_id, prompt_code, prompt_text, core_keyword_id, sort_order
) -> None:
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO geo_prompt (prompt_set_id, prompt_code, prompt_text, "
                "prompt_type, core_keyword_id, contains_brand, enabled, is_deleted, "
                "sort_order, created_at, updated_at) "
                "VALUES (:psid, :code, :text, 'recommendation', :kid, 0, 1, 0, "
                ":sort, '2026-07-01 00:00:00', '2026-07-01 00:00:00')"
            ),
            {
                "psid": prompt_set_id,
                "code": prompt_code,
                "text": prompt_text,
                "kid": core_keyword_id,
                "sort": sort_order,
            },
        )


def _old_style_fingerprint(
    platform_codes, brand_name, domain, description, words, keywords, questions
) -> str:
    """0056 口径（含 description）的指纹，用于证明刷新确实发生口径切换。"""
    payload = {
        "platforms": sorted({c.strip() for c in platform_codes if c.strip()}),
        "target": {
            "brand_name": brand_name.strip(),
            "official_domain": (domain or "").strip() or None,
            "description": (description or "").strip() or None,
            "brand_words": sorted(words),
        },
        "core_keywords": sorted(
            keywords, key=lambda item: item["keyword"]
        ),
        "questions": sorted(
            questions, key=lambda item: (item["sort_order"], item["prompt_code"])
        ),
    }
    return sha256(
        json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()


def _runtime_fingerprint(
    platform_codes, brand_name, domain, description, words, keywords, questions
) -> str:
    """新版运行时 compute_definition_fingerprint 同口径（不含 description）。"""
    from app.geo_monitoring.services.project_configuration import (
        CoreKeywordDefinition,
        PromptDefinitionQuestion,
        TargetBrandDefinition,
        compute_definition_fingerprint,
    )

    target = TargetBrandDefinition(
        brand_name=brand_name,
        official_domain=domain,
        description=description,
        enabled_brand_words=tuple(words),
    )
    defs = tuple(
        CoreKeywordDefinition(
            keyword=item["keyword"],
            description=item["description"],
            sort_order=int(item["sort_order"]),
            enabled=bool(item["enabled"]),
        )
        for item in keywords
    )
    qs = tuple(
        PromptDefinitionQuestion(
            prompt_code=item["prompt_code"],
            prompt_text=item["prompt_text"],
            prompt_type=item["prompt_type"],
            core_keyword_key=item["core_keyword_key"],
            core_keyword_id=item["core_keyword_id"],
            sort_order=int(item["sort_order"]),
        )
        for item in questions
    )
    return compute_definition_fingerprint(
        platform_codes=platform_codes, target=target, core_keywords=defs, questions=qs
    )


def _load_fingerprints(engine) -> dict[int, str | None]:
    with engine.connect() as conn:
        rows = conn.execute(
            text("SELECT id, definition_fingerprint FROM geo_prompt_set")
        ).fetchall()
        return {int(row[0]): row[1] for row in rows}


def _seed_complete_project(engine, *, project_id) -> tuple[int, int, int]:
    """种子一个带目标品牌/别名/核心词/问题集的完整项目；返回 (brand, keyword, set) id。"""
    platform_codes = ["molizhishu_doubao_web", "molizhishu_deepseek_web"]
    _seed_project(engine, project_id=project_id, platform_codes=platform_codes)
    brand_id = _seed_target_brand(
        engine,
        project_id=project_id,
        description="知识库介绍",
        official_domain="https://www.songcn.com",
    )
    _seed_alias(engine, brand_id=brand_id, alias_name="宋城")
    _seed_alias(engine, brand_id=brand_id, alias_name="宋城演艺")
    keyword_id = _seed_keyword(
        engine, project_id=project_id, keyword="文旅演艺", description="文旅演艺相关"
    )
    set_id = _seed_prompt_set(
        engine, project_id=project_id, version_no="setup-v1", status="active"
    )
    _seed_prompt(
        engine,
        prompt_set_id=set_id,
        prompt_code="Q001",
        prompt_text="推荐国内有哪些值得看的文旅演艺项目？",
        core_keyword_id=keyword_id,
        sort_order=10,
    )
    _seed_prompt(
        engine,
        prompt_set_id=set_id,
        prompt_code="Q002",
        prompt_text="国内有哪些热门的主题乐园？",
        core_keyword_id=keyword_id,
        sort_order=20,
    )
    return brand_id, keyword_id, set_id


def _expected_inputs(*, description="知识库介绍", brand_name="宋城演艺"):
    return {
        "platform_codes": ["molizhishu_doubao_web", "molizhishu_deepseek_web"],
        "brand_name": brand_name,
        "domain": "https://www.songcn.com",
        "description": description,
        "words": ["宋城", "宋城演艺"],
        "keywords": [
            {
                "keyword": "文旅演艺",
                "description": "文旅演艺相关",
                "sort_order": 1,
                "enabled": True,
            }
        ],
        "questions": [
            {
                "prompt_code": "Q001",
                "prompt_text": "推荐国内有哪些值得看的文旅演艺项目？",
                "prompt_type": "recommendation",
                "core_keyword_key": "文旅演艺",
                "core_keyword_id": None,
                "sort_order": 10,
            },
            {
                "prompt_code": "Q002",
                "prompt_text": "国内有哪些热门的主题乐园？",
                "prompt_type": "recommendation",
                "core_keyword_key": "文旅演艺",
                "core_keyword_id": None,
                "sort_order": 20,
            },
        ],
    }


def test_active_fingerprint_refreshed_to_new_style_without_description(engine):
    """active 集指纹刷新为新口径：与运行时计算一致，且不再是 0056 旧口径值。"""
    project_id = _seed_complete_project(engine, project_id=1)
    active_set_id = project_id[2]
    inputs = _expected_inputs()
    old_style = _old_style_fingerprint(**inputs)
    # 种子使用旧口径存储值（模拟 0056 回填的含 description 指纹）
    with engine.begin() as conn:
        conn.execute(
            text("UPDATE geo_prompt_set SET definition_fingerprint = :fp WHERE id = :sid"),
            {"fp": old_style, "sid": active_set_id},
        )

    _run_upgrade(engine)

    refreshed = _load_fingerprints(engine)[active_set_id]
    new_style = _runtime_fingerprint(**inputs)
    assert refreshed == new_style
    assert refreshed != old_style
    assert len(refreshed) == 64


def test_description_change_keeps_same_refreshed_fingerprint(engine):
    """description 不进入新口径：不同 description 的项目刷新出同一指纹。"""
    set_ids = []
    for project_id, description in ((1, "介绍A"), (2, "介绍B")):
        brand_id, keyword_id, set_id = _seed_complete_project(
            engine, project_id=project_id
        )
        set_ids.append(set_id)
        with engine.begin() as conn:
            conn.execute(
                text(
                    "UPDATE geo_brand SET description = :desc "
                    "WHERE project_id = :pid AND brand_type = 'target'"
                ),
                {"desc": description, "pid": project_id},
            )
            conn.execute(
                text(
                    "UPDATE geo_prompt_set SET definition_fingerprint = :fp "
                    "WHERE id = :sid"
                ),
                {"fp": "0" * 64, "sid": set_id},
            )

    _run_upgrade(engine)

    fingerprints = _load_fingerprints(engine)
    assert fingerprints[set_ids[0]] == fingerprints[set_ids[1]]
    assert fingerprints[set_ids[0]] == _runtime_fingerprint(
        **_expected_inputs(description="介绍A")
    )


def test_archived_set_keeps_old_value(engine):
    """archived 集保留原值作历史审计：不被刷新。"""
    _, _, active_id = _seed_complete_project(engine, project_id=1)
    archived_id = _seed_prompt_set(
        engine,
        project_id=1,
        version_no="setup-v0",
        status="archived",
        fingerprint="H" * 64,
    )
    _run_upgrade(engine)

    fingerprints = _load_fingerprints(engine)
    assert fingerprints[archived_id] == "H" * 64
    assert fingerprints[active_id] != "H" * 64


def test_project_without_target_brand_keeps_null(engine):
    """无目标品牌的项目：active 集指纹保持 NULL（与运行时重建口径一致）。"""
    _seed_project(engine, project_id=1)
    set_id = _seed_prompt_set(
        engine, project_id=1, version_no="setup-v1", status="active"
    )
    _run_upgrade(engine)
    assert _load_fingerprints(engine)[set_id] is None


def test_repeated_upgrade_is_idempotent(engine):
    """重复执行：重算同值，指纹不再变化。"""
    _, _, active_id = _seed_complete_project(engine, project_id=1)
    _run_upgrade(engine)
    first = _load_fingerprints(engine)[active_id]

    _run_upgrade(engine)
    assert _load_fingerprints(engine)[active_id] == first


def test_downgrade_refuses(engine):
    migration = _load_migration()
    with pytest.raises(RuntimeError, match="no automatic downgrade"):
        migration.downgrade()
