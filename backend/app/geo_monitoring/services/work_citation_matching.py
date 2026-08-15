"""作品别名与 Citation 的统一 SQL 精确匹配条件（单一事实来源）。

实时查询与投影写入共用同一套版本化哈希 + 历史完整 URL 兜底条件，
禁止在别处复制第二套 URL 规范化规则。
"""

from __future__ import annotations

from sqlalchemy import and_, func, or_

from app.geo_monitoring.observation_models import ObservationCitation
from app.geo_monitoring.services.citation_urls import (
    LEGACY_CITATION_URL_INDEX_PREFIX_CHARS,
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
