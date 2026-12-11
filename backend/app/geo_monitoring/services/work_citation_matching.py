"""作品与 Citation 的统一匹配关系（URL 精确匹配 + 小红书标题精确匹配）。

实时查询、投影写入、导出证据与历史对账共用同一套匹配关系，禁止在别处
复制第二套 URL 规范化或标题判定规则：

- ``url_v1``：沿用版本化哈希 + 历史完整 URL 兜底条件；
- ``xhs_title_v1``：配置项目内、作品与引用来源均为小红书时只按整理后完整
  标题匹配；其他组合继续走 URL 分支。标题分支进入后不再回落 URL。

标题派生值（``title_match_value``）由写入/回填计算，原 ``title`` 仍是事实。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Sequence

from sqlalchemy import Select, and_, false, func, literal, or_, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.geo_monitoring.models import (
    TrackedWork,
    TrackedWorkUrlAlias,
    WorkCitationProjectProjectionState,
)
from app.geo_monitoring.observation_models import ObservationCitation
from app.geo_monitoring.services.citation_urls import (
    LEGACY_CITATION_URL_INDEX_PREFIX_CHARS,
    normalize_citation_domain,
)

MATCHING_POLICY_URL_V1 = "url_v1"
MATCHING_POLICY_XHS_TITLE_V1 = "xhs_title_v1"
MATCHING_POLICY_CODES = frozenset(
    {MATCHING_POLICY_URL_V1, MATCHING_POLICY_XHS_TITLE_V1}
)
MatchingPolicyCode = Literal["url_v1", "xhs_title_v1"]

# 标题前缀只帮助索引查找；匹配与唯一性仍比较完整 title_match_value。
TITLE_MATCH_INDEX_PREFIX_CHARS = 128

_XHS_ROOTS = ("xiaohongshu.com", "xhslink.com")

MATCHING_POLICY_MISMATCH_REASON = "matching_policy_mismatch"
MATCHING_REBUILD_PENDING_REASON = "matching_rebuild_pending"


def normalize_work_citation_title(value: str | None) -> str | None:
    """作品标题/引用标题的整理值；空值返回 ``None``。

    只做设计规定的全角 ASCII → 半角、全角空格 → 空格、首尾空白去除与连续
    空白压缩；保留大小写、标点、emoji、数字、词序和单个词间空格，不截断、
    不做模糊匹配。
    """
    if value is None:
        return None
    if not isinstance(value, str):
        return None
    converted: list[str] = []
    for character in value:
        code = ord(character)
        if 0xFF01 <= code <= 0xFF5E:
            converted.append(chr(code - 0xFEE0))
        elif code == 0x3000:
            converted.append(" ")
        else:
            converted.append(character)
    normalized = " ".join("".join(converted).split())
    return normalized or None


def is_xhs_domain(domain: str | None) -> bool:
    """是否为小红书主域、短链域或带点边界的子域名（纯函数）。

    与 :func:`build_xhs_domain_condition` 对相同边界样本给出一致结果；
    不接受 ``xiaohongshu.com.example.org`` 或 ``notxiaohongshu.com``。
    """
    normalized = normalize_citation_domain(domain)
    if not normalized:
        return False
    return any(
        normalized == root or normalized.endswith("." + root)
        for root in _XHS_ROOTS
    )


def build_xhs_domain_condition(domain_column):
    """小红书域名的 SQL 等价条件。

    已保存域名均为小写、无尾点；仍对大小写与尾点做归一化，保证与纯函数
    相同的边界语义。``NULL`` 显式按 ``false`` 处理，避免 ``NOT (… AND NULL)``
    把未知来源错误地排除或纳入标题分支。
    """
    normalized = func.lower(func.rtrim(domain_column, literal(".")))
    conditions = []
    for root in _XHS_ROOTS:
        conditions.append(normalized == root)
        conditions.append(normalized.like(f"%.{root}"))
    return func.coalesce(or_(*conditions), false())


@dataclass(frozen=True, slots=True)
class WorkCitationMatchPolicy:
    """一次请求/任务冻结的匹配规则快照。

    ``code`` 是数据库登记的当前目标规则；``expected_code`` 是当前进程配置
    期望的规则；``published_generation`` 是已完成重建、对账并发布的代次。
    """

    project_id: int
    code: MatchingPolicyCode
    expected_code: MatchingPolicyCode
    generation: int
    published_generation: int

    @property
    def unavailable_reason(self) -> str | None:
        """读取门禁原因：先判断配置/目标不一致，再判断重建未发布。"""
        if self.code != self.expected_code:
            return MATCHING_POLICY_MISMATCH_REASON
        if self.published_generation < self.generation:
            return MATCHING_REBUILD_PENDING_REASON
        return None

    @property
    def is_available(self) -> bool:
        return self.unavailable_reason is None

    def same_snapshot(self, other: "WorkCitationMatchPolicy | None") -> bool:
        return (
            other is not None
            and self.project_id == other.project_id
            and self.code == other.code
            and self.generation == other.generation
        )


def _policy_code(value: str) -> MatchingPolicyCode:
    if value not in MATCHING_POLICY_CODES:
        raise ValueError(f"invalid matching policy code: {value}")
    return value  # type: ignore[return-value]


def load_work_citation_match_policy(
    db: Session, project_id: int
) -> WorkCitationMatchPolicy:
    """读取项目匹配控制行；缺失时按已有 ``url_v1/0/0`` 解释，不写数据库。"""
    row = db.execute(
        select(
            WorkCitationProjectProjectionState.matching_policy_code,
            WorkCitationProjectProjectionState.matching_generation,
            WorkCitationProjectProjectionState.matching_published_generation,
        ).where(WorkCitationProjectProjectionState.project_id == project_id)
    ).one_or_none()
    code = _policy_code(str(row[0])) if row is not None else MATCHING_POLICY_URL_V1
    generation = int(row[1]) if row is not None else 0
    published = int(row[2]) if row is not None else 0
    settings = get_settings()
    expected = _policy_code(
        settings.work_citation_expected_matching_policy_code(project_id)
    )
    return WorkCitationMatchPolicy(
        project_id=project_id,
        code=code,
        expected_code=expected,
        generation=generation,
        published_generation=published,
    )


def build_citation_alias_match_condition(
    alias_version,
    alias_hash,
    alias_normalized_url,
):
    """构造统一的哈希匹配与历史完整 URL 兜底条件。

    1. 新事实按 ``url_match_version + url_match_hash + normalized_url`` 精确匹配；
    2. 历史无哈希 Citation 仅使用现有完整规范化 URL 兼容条件；
    3. 有 version 但无 hash 不落入 legacy 分支。
    """
    alias_prefix = (
        alias_normalized_url[:LEGACY_CITATION_URL_INDEX_PREFIX_CHARS]
        if isinstance(alias_normalized_url, str)
        else func.substr(
            alias_normalized_url,
            1,
            LEGACY_CITATION_URL_INDEX_PREFIX_CHARS,
        )
    )
    return or_(
        and_(
            ObservationCitation.url_match_version == alias_version,
            ObservationCitation.url_match_hash == alias_hash,
            ObservationCitation.normalized_url == alias_normalized_url,
        ),
        and_(
            ObservationCitation.url_match_version.is_(None),
            ObservationCitation.url_match_hash.is_(None),
            func.substr(
                ObservationCitation.normalized_url,
                1,
                LEGACY_CITATION_URL_INDEX_PREFIX_CHARS,
            )
            == alias_prefix,
            ObservationCitation.normalized_url == alias_normalized_url,
        ),
    )


def _unique_xhs_title_subquery(project_id: int):
    """项目内完整库存的「同一租户 + 完整标题仅一篇小红书作品」分组。"""
    title_column = TrackedWork.title_match_value
    return (
        select(
            TrackedWork.tenant_id.label("tenant_id"),
            title_column.label("title_match_value"),
        )
        .where(
            TrackedWork.project_id == project_id,
            TrackedWork.is_deleted.is_(False),
            title_column.is_not(None),
            build_xhs_domain_condition(TrackedWork.normalized_domain),
        )
        .group_by(TrackedWork.tenant_id, title_column)
        .having(func.count(func.distinct(TrackedWork.id)) == 1)
        .subquery("wc_unique_xhs_title_groups")
    )


def build_work_citation_matches(
    project_id: int,
    *,
    policy: WorkCitationMatchPolicy,
    work_ids: Sequence[int] | None = None,
    observation_ids: Sequence[int] | None = None,
) -> Select:
    """唯一的作品与引用来源匹配关系。

    输出 ``work_id``、``citation_id``、``matched_alias_type``，每对
    work/citation 一行。URL 分支与标题分支互斥；``work_ids`` 只限制返回
    作品，不改变标题分支在完整库存上的唯一性判断。
    """
    url_branch = (
        select(
            TrackedWorkUrlAlias.work_id.label("work_id"),
            ObservationCitation.id.label("citation_id"),
            TrackedWorkUrlAlias.alias_type.label("matched_alias_type"),
        )
        .select_from(TrackedWorkUrlAlias)
        .join(TrackedWork, TrackedWork.id == TrackedWorkUrlAlias.work_id)
        .join(
            ObservationCitation,
            build_citation_alias_match_condition(
                TrackedWorkUrlAlias.url_match_version,
                TrackedWorkUrlAlias.url_match_hash,
                TrackedWorkUrlAlias.normalized_url,
            ),
        )
        .where(
            TrackedWorkUrlAlias.project_id == project_id,
            TrackedWorkUrlAlias.is_deleted.is_(False),
            TrackedWork.project_id == project_id,
            TrackedWork.is_deleted.is_(False),
            TrackedWork.tenant_id.is_not_distinct_from(
                TrackedWorkUrlAlias.tenant_id
            ),
        )
    )
    if policy.code == MATCHING_POLICY_XHS_TITLE_V1:
        # 标题分支负责「项目启用 + 作品与来源均为小红书」的组合；
        # URL 分支必须排除这些组合，禁止标题不命中时回退 URL。
        url_branch = url_branch.where(
            ~and_(
                build_xhs_domain_condition(TrackedWork.normalized_domain),
                build_xhs_domain_condition(ObservationCitation.normalized_domain),
            )
        )
    if work_ids is not None:
        if not work_ids:
            url_branch = url_branch.where(false())
        else:
            url_branch = url_branch.where(
                TrackedWorkUrlAlias.work_id.in_(tuple(work_ids))
            )
    if observation_ids is not None:
        if not observation_ids:
            url_branch = url_branch.where(false())
        else:
            url_branch = url_branch.where(
                ObservationCitation.observation_id.in_(tuple(observation_ids))
            )

    if policy.code != MATCHING_POLICY_XHS_TITLE_V1:
        return url_branch

    unique_titles = _unique_xhs_title_subquery(project_id)
    title_branch = (
        select(
            TrackedWork.id.label("work_id"),
            ObservationCitation.id.label("citation_id"),
            literal("title").label("matched_alias_type"),
        )
        .select_from(TrackedWork)
        .join(
            unique_titles,
            and_(
                unique_titles.c.tenant_id.is_not_distinct_from(
                    TrackedWork.tenant_id
                ),
                unique_titles.c.title_match_value
                == TrackedWork.title_match_value,
            ),
        )
        .join(
            ObservationCitation,
            and_(
                ObservationCitation.title_match_value.is_not(None),
                func.substr(
                    ObservationCitation.title_match_value,
                    1,
                    TITLE_MATCH_INDEX_PREFIX_CHARS,
                )
                == func.substr(
                    TrackedWork.title_match_value,
                    1,
                    TITLE_MATCH_INDEX_PREFIX_CHARS,
                ),
                ObservationCitation.title_match_value
                == TrackedWork.title_match_value,
                build_xhs_domain_condition(
                    ObservationCitation.normalized_domain
                ),
            ),
        )
        .where(
            TrackedWork.project_id == project_id,
            TrackedWork.is_deleted.is_(False),
            TrackedWork.title_match_value.is_not(None),
            build_xhs_domain_condition(TrackedWork.normalized_domain),
        )
    )
    if work_ids is not None:
        if not work_ids:
            title_branch = title_branch.where(false())
        else:
            title_branch = title_branch.where(
                TrackedWork.id.in_(tuple(work_ids))
            )
    if observation_ids is not None:
        if not observation_ids:
            title_branch = title_branch.where(false())
        else:
            title_branch = title_branch.where(
                ObservationCitation.observation_id.in_(tuple(observation_ids))
            )
    return url_branch.union_all(title_branch)
