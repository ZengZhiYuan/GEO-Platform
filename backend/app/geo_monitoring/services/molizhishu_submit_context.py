"""模力指数提交任务的项目业务上下文（监控词、监控词别名、竞品）。

模力指数 ``POST /task/batch/shared`` 支持在提交时附带被监测品牌的业务上下文，
provider 据此回填子任务的品牌分析字段（``mentionPosition`` / ``sentiment`` /
``competitorRankings`` / ``allRankings`` 等）。字段口径以官方文档为准：

- ``monitorKeywords``（String）：被监控的关键词，即本项目的**目标品牌**名。
- ``monitorKeywordAliases``（List[String]）：监控词（目标品牌）的别名。
- ``competitors``（List[CompetitorBrand]）：竞品词列表，每项 ``{name, aliases}``。
  官方约束：当 ``competitors`` 中存在名称非空项时，``monitorKeywords`` 必填。

本模块只负责在提交前一次性从数据库加载项目上下文并构造提交字段，
不发起任何外部 HTTP 调用，避免把业务查询放进外部 API 长事务。
batch 与非 batch 两条提交路径复用同一构造结果，保证行为一致。

说明：本平台的 ``geo_core_keyword``（核心词）用于问题生成与页面口径，
不对应模力指数任何提交字段（``monitorKeywords`` 是目标品牌而非核心词），故不下发。
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.geo_monitoring.models import Brand, BrandAlias

# provider 提交 payload 中的业务字段名（与官方提交/返回字段口径一致）。
COMPETITORS_FIELD = "competitors"
MONITOR_KEYWORDS_FIELD = "monitorKeywords"
MONITOR_KEYWORD_ALIASES_FIELD = "monitorKeywordAliases"


@dataclass(frozen=True)
class CompetitorBrand:
    """竞品词条目，对应官方 CompetitorBrand ``{name, aliases}``。"""

    name: str
    aliases: tuple[str, ...] = ()


@dataclass(frozen=True)
class MolizhishuSubmitContext:
    """提交模力指数批量任务时附带的项目业务上下文。"""

    monitor_keywords: str | None = None
    monitor_keyword_aliases: tuple[str, ...] = ()
    competitors: tuple[CompetitorBrand, ...] = field(default_factory=tuple)

    def as_payload_fields(self) -> dict[str, object]:
        """转换为提交 payload 字段；空值省略，不发送空数组/空串。

        遵守官方约束：``monitorKeywords``（目标品牌）缺失时整体不下发任何业务字段，
        与 adapter ``_submit_context_fields()`` 的口径一致；别名与竞品均依赖监控词，
        单独下发 ``monitorKeywordAliases`` / ``competitors`` 无意义且下游会丢弃。
        """
        monitor_keywords = self.monitor_keywords.strip() if self.monitor_keywords else ""
        if not monitor_keywords:
            return {}
        fields: dict[str, object] = {MONITOR_KEYWORDS_FIELD: monitor_keywords}
        if self.monitor_keyword_aliases:
            fields[MONITOR_KEYWORD_ALIASES_FIELD] = list(self.monitor_keyword_aliases)
        if self.competitors:
            competitor_payload: list[dict[str, object]] = []
            for competitor in self.competitors:
                entry: dict[str, object] = {"name": competitor.name}
                if competitor.aliases:
                    entry["aliases"] = list(competitor.aliases)
                competitor_payload.append(entry)
            fields[COMPETITORS_FIELD] = competitor_payload
        return fields

    def is_empty(self) -> bool:
        """无任何可下发的提交字段时为空（含 competitors 缺 monitorKeywords 的情况）。"""
        return not self.as_payload_fields()


def _dedupe_preserve_order(values: Iterable[object]) -> tuple[str, ...]:
    """去重并保持首次出现顺序，忽略非字符串与空白值。"""
    seen: set[str] = set()
    ordered: list[str] = []
    for value in values:
        if not isinstance(value, str):
            continue
        text = value.strip()
        if not text or text in seen:
            continue
        seen.add(text)
        ordered.append(text)
    return tuple(ordered)


def load_molizhishu_submit_context(
    db: Session, project_id: int
) -> MolizhishuSubmitContext:
    """加载项目提交上下文：目标品牌（监控词）、监控词别名、竞品词。

    - ``monitorKeywords``：项目内 active 目标品牌（``brand_type='target'``）名。
    - ``monitorKeywordAliases``：目标品牌的 enabled 别名。
    - ``competitors``：项目内 active 竞品品牌（``brand_type='competitor'``），
      每项携带该竞品的 enabled 别名。
    """
    brands = list(
        db.execute(
            select(Brand)
            .where(
                Brand.project_id == project_id,
                Brand.is_deleted.is_(False),
                Brand.status == "active",
            )
            .order_by(Brand.id)
        )
        .scalars()
        .all()
    )
    target_brand = next(
        (brand for brand in brands if brand.brand_type == "target"), None
    )
    competitor_brands = [brand for brand in brands if brand.brand_type == "competitor"]

    relevant_brand_ids = [
        brand.id
        for brand in brands
        if brand.brand_type in ("target", "competitor")
    ]
    aliases_by_brand: dict[int, list[str]] = {}
    if relevant_brand_ids:
        alias_rows = list(
            db.execute(
                select(BrandAlias)
                .where(
                    BrandAlias.brand_id.in_(relevant_brand_ids),
                    BrandAlias.is_deleted.is_(False),
                    BrandAlias.enabled.is_(True),
                )
                .order_by(BrandAlias.brand_id, BrandAlias.id)
            )
            .scalars()
            .all()
        )
        for row in alias_rows:
            aliases_by_brand.setdefault(row.brand_id, []).append(row.alias_name)

    monitor_keywords = target_brand.brand_name.strip() if target_brand else None
    monitor_keyword_aliases: tuple[str, ...] = ()
    if target_brand is not None:
        monitor_keyword_aliases = _dedupe_preserve_order(
            aliases_by_brand.get(target_brand.id, [])
        )

    competitors = tuple(
        CompetitorBrand(
            name=brand.brand_name.strip(),
            aliases=_dedupe_preserve_order(aliases_by_brand.get(brand.id, [])),
        )
        for brand in competitor_brands
        if brand.brand_name and brand.brand_name.strip()
    )

    return MolizhishuSubmitContext(
        monitor_keywords=monitor_keywords or None,
        monitor_keyword_aliases=monitor_keyword_aliases,
        competitors=competitors,
    )
