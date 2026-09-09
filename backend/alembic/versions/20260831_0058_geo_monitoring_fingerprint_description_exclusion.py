"""geo_monitoring: 刷新 active PromptSet 定义指纹（description 退出指纹，一次性数据迁移）。

Revision ID: geo_monitoring_0058
Revises: geo_monitoring_0057
Create Date: 2026-08-31

``definition_fingerprint`` 计算口径移除目标品牌 ``description``（品牌知识库维护的
生成域素材，不属于监测定义，任何路径的 description 变化都不触发换版）。旧口径
（含 description）存储指纹与新计算永不相等，会让以存储指纹为参照的直接写入口
（``roll_prompt_definition_from_current_state``）误判定义变化。

本迁移只刷新 active、未删除 PromptSet 的 ``definition_fingerprint``：

- 输入与新版运行时 ``compute_definition_fingerprint`` 同口径：平台 =
  ``geo_monitor_project.default_platform_codes``；目标品牌 = 未删除 target 行的
  brand_name / official_domain + 启用别名（不含 description）；核心词 = 未删除行；
  问题 = 该 PromptSet 未删除 Prompt 行（核心词业务键按 keyword 文本回映射，
  含软删行）；
- 无目标品牌的项目保持 NULL（与运行时 ``_rebuild_definition_fingerprint`` 同口径）；
- archived 集保留原值作历史审计（仅 active 被运行时比较路径读取）；
- 幂等：重算同值，重复执行零语义变化。

纯数据迁移（不加列/表），离线 ``--sql`` 无法表达 Python 端指纹计算：不提供离线
生成，也不提供自动 downgrade；回退须恢复发布前数据库备份并部署对应旧版本应用。
"""

from collections.abc import Sequence
from hashlib import sha256
import json
import re
import unicodedata

import sqlalchemy as sa
from alembic import op

revision = "geo_monitoring_0058"
down_revision = "geo_monitoring_0057"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _dialect_name() -> str:
    return op.get_bind().dialect.name


def _bool_expr(value: bool) -> str:
    """布尔字面量：PostgreSQL 不接受 boolean = integer（SQLite 隐含 0/1）。"""
    if _dialect_name() == "postgresql":
        return "TRUE" if value else "FALSE"
    return "1" if value else "0"


def _is_offline() -> bool:
    return bool(op.get_context().as_sql)


# ---------------------------------------------------------------------------
# 迁移内固定 canonical encoder（与运行时 compute_definition_fingerprint 同口径；
# 与 0056 的差异仅在 target_payload 不含 description）
# ---------------------------------------------------------------------------


def _norm_brand_text(text: str) -> str:
    normalized = unicodedata.normalize("NFKC", text or "").casefold()
    normalized = normalized.replace("\r\n", "\n").replace("\r", "\n")
    normalized = re.sub(r"[ \t]+", " ", normalized)
    normalized = re.sub(r"\n{3,}", "\n\n", normalized)
    return normalized.strip()


def _norm_answer_text(text: str) -> str:
    normalized = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    normalized = re.sub(r"[ \t]+", " ", normalized)
    normalized = re.sub(r"\n{3,}", "\n\n", normalized)
    return normalized.strip()


def _migration_definition_fingerprint(
    *,
    platform_codes,
    target_payload,
    keywords_payload,
    questions_payload,
) -> str:
    payload = {
        "platforms": sorted({code.strip() for code in platform_codes if code.strip()}),
        "target": target_payload,
        "core_keywords": keywords_payload,
        "questions": sorted(
            questions_payload, key=lambda item: (item["sort_order"], item["prompt_code"])
        ),
    }
    return sha256(
        json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()


def _load_json_column(value) -> list:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    try:
        parsed = json.loads(value)
        return parsed if isinstance(parsed, list) else []
    except (TypeError, ValueError):
        return []


def _refresh_active_prompt_set_fingerprints(bind) -> None:
    """按当前库内状态刷新 active PromptSet 的存储指纹（不含 description）。"""
    rows = bind.execute(
        sa.text(
            "SELECT ps.id, ps.project_id FROM geo_prompt_set ps "
            f"WHERE ps.status = 'active' AND ps.is_deleted = {_bool_expr(False)}"
        )
    ).fetchall()
    for prompt_set_id, project_id in rows:
        project = bind.execute(
            sa.text(
                "SELECT default_platform_codes FROM geo_monitor_project WHERE id = :pid"
            ),
            {"pid": project_id},
        ).first()
        platform_codes = _load_json_column(project[0]) if project else []
        target = bind.execute(
            sa.text(
                "SELECT brand_name, official_domain FROM geo_brand "
                f"WHERE project_id = :pid AND brand_type = 'target' "
                f"AND is_deleted = {_bool_expr(False)} LIMIT 1"
            ),
            {"pid": project_id},
        ).first()
        if target is None:
            # 无目标品牌：与运行时 _rebuild_definition_fingerprint 同口径，保持 NULL
            continue
        aliases = bind.execute(
            sa.text(
                "SELECT alias_name FROM geo_brand_alias a "
                "JOIN geo_brand b ON b.id = a.brand_id "
                "WHERE b.project_id = :pid AND b.brand_type = 'target' "
                f"AND a.is_deleted = {_bool_expr(False)} AND a.enabled = {_bool_expr(True)} "
                "ORDER BY a.id"
            ),
            {"pid": project_id},
        ).scalars().all()
        target_payload = {
            "brand_name": (target[0] or "").strip(),
            "official_domain": (target[1] or "").strip() or None,
            "brand_words": sorted(
                {_norm_brand_text(a) for a in aliases if _norm_brand_text(a)}
            ),
        }
        keywords = bind.execute(
            sa.text(
                "SELECT keyword, description, sort_order, enabled "
                f"FROM geo_core_keyword WHERE project_id = :pid "
                f"AND is_deleted = {_bool_expr(False)}"
            ),
            {"pid": project_id},
        ).fetchall()
        keywords_payload = sorted(
            (
                {
                    "keyword": (row[0] or "").strip(),
                    "description": (row[1] or "").strip() or None,
                    "sort_order": int(row[2] or 0),
                    "enabled": bool(row[3]),
                }
                for row in keywords
            ),
            key=lambda item: item["keyword"],
        )
        keyword_map = dict(
            bind.execute(
                sa.text(
                    "SELECT id, keyword FROM geo_core_keyword WHERE project_id = :pid"
                ),
                {"pid": project_id},
            ).fetchall()
        )
        prompts = bind.execute(
            sa.text(
                "SELECT prompt_code, prompt_text, prompt_type, core_keyword_id, "
                "sort_order FROM geo_prompt "
                f"WHERE prompt_set_id = :psid AND is_deleted = {_bool_expr(False)} "
                "ORDER BY sort_order, id"
            ),
            {"psid": prompt_set_id},
        ).fetchall()
        questions_payload = [
            {
                "prompt_code": (row[0] or "").strip(),
                "prompt_text": _norm_answer_text(row[1] or ""),
                "prompt_type": (row[2] or "").strip(),
                "core_keyword_key": (
                    (keyword_map.get(row[3]) or "").strip() if row[3] else None
                ),
                "sort_order": int(row[4] or 0),
            }
            for row in prompts
        ]
        fingerprint = _migration_definition_fingerprint(
            platform_codes=platform_codes or [],
            target_payload=target_payload,
            keywords_payload=keywords_payload,
            questions_payload=questions_payload,
        )
        bind.execute(
            sa.text(
                "UPDATE geo_prompt_set SET definition_fingerprint = :fp WHERE id = :psid"
            ),
            {"fp": fingerprint, "psid": prompt_set_id},
        )


def upgrade() -> None:
    if _is_offline():
        raise RuntimeError(
            "offline --sql for geo_monitoring_0058 is not supported: the "
            "fingerprint refresh recomputes values in Python; run online"
        )
    _refresh_active_prompt_set_fingerprints(op.get_bind())


def downgrade() -> None:
    raise RuntimeError(
        "geo_monitoring_0058 is a data-only refresh migration: no automatic "
        "downgrade; restore the pre-release database backup and deploy the "
        "matching previous application version instead"
    )
