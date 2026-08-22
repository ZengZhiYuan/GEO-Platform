"""生成域 → 监测域报告只读投影发布器（best-effort，独立短事务）。

依赖边界：``geo_monitoring`` 禁止反向导入 ``geo_generate``；本模块是允许的
单向桥——生成业务成功（succeeded / completed）落库后，以**独立短事务**调用
监测域 ``upsert_generation_report_projection`` 写入脱敏快照。

约束：
- 发布器在生成业务成功提交之后才被调用，自身失败**绝不抛出**、绝不重试阻塞
  （logger.exception 后返回 False）；
- 快照仅包含报告所需、已脱敏字段（见各 ``_build_*_snapshot``），禁止写入
  完整提示词（prompt_text / reason_prompt）、LLM trace、知识库正文、API key
  与 token。
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.geo_monitoring.services.generation_report_projection import (
    PROJECTION_SOURCE_ARTICLE,
    PROJECTION_SOURCE_OPTIMIZATION_ANALYSIS,
    upsert_generation_report_projection,
)

logger = logging.getLogger(__name__)


def _iso(value: datetime | None) -> str | None:
    """datetime → ISO 字符串；None 原样返回（与 JSON 列序列化约定一致）。"""
    if value is None:
        return None
    return value.isoformat()


def _platform_codes(platform_results: list[dict] | None) -> list[str]:
    """从 issue.platform_results（JSON 列表，每项含 platform_code）提取平台 code。

    platform_results 由优化分析评价器构造，元素结构见
    ``optimization/analysis.build_mention_platform_result`` 与
    ``build_sentiment_platform_result``（均含 ``platform_code`` 键）；
    此处只取 code 并保持出现顺序去重，不携带任何指标明细。
    """
    codes: list[str] = []
    seen: set[str] = set()
    for result in platform_results or []:
        if not isinstance(result, dict):
            continue
        code = result.get("platform_code")
        if not code:
            continue
        code = str(code)
        if code not in seen:
            seen.add(code)
            codes.append(code)
    return codes


def _build_optimization_analysis_snapshot(
    analysis: Any, issues: list[Any]
) -> dict[str, Any]:
    """按契约组装优化分析脱敏快照（不携带 prompt_text / reason_prompt / trace）。"""
    return {
        "analysis_id": int(analysis.id),
        "period_start": _iso(analysis.period_start),
        "period_end": _iso(analysis.period_end),
        "monitor_run_ids": [
            int(run_id) for run_id in (analysis.monitor_run_ids or [])
        ],
        "reason_model": analysis.reason_model,
        "completed_at": _iso(analysis.completed_at),
        "issues": [
            {
                # issue_id 为优化问题主键，供监测域做跨域关联可见性校验
                "issue_id": int(issue.id),
                "prompt_id": int(issue.prompt_id),
                "prompt_type_label": issue.prompt_type_label,
                "priority": issue.priority,
                "platform_codes": _platform_codes(issue.platform_results),
                "optimization_reason": issue.optimization_reason,
                "analyzed_at": _iso(issue.analyzed_at),
            }
            for issue in issues
        ],
    }


def _build_article_snapshot(article: Any) -> dict[str, Any]:
    """按契约组装文章脱敏快照（不携带正文 / 优化快照 / error_summary / 图片）。"""
    return {
        "article_id": int(article.id),
        "title": article.title,
        "status": "completed",
        "article_type": article.article_type,
        "publication_source": article.publication_source,
        "optimization_issue_ids": [
            int(issue_id) for issue_id in (article.optimization_issue_ids or [])
        ],
        "adapted_platform": article.adapted_platform,
        "generation_completed_at": _iso(article.generation_completed_at),
    }


def publish_optimization_analysis_projection(
    session_factory: Callable[[], Session],
    analysis_id: int,
) -> bool:
    """发布优化分析投影；仅 status == "succeeded" 时写入。异常返回 False，不抛。

    短会话读取分析与其 issues，调用监测域幂等 upsert 后 commit；
    投影失败只记录日志，不影响生成业务结果。
    """
    from app.geo_generate.models import OptimizationAnalysis
    from app.geo_generate.repositories import optimization_issues as issue_repo

    db = session_factory()
    try:
        analysis = db.execute(
            select(OptimizationAnalysis).where(
                OptimizationAnalysis.id == analysis_id,
                OptimizationAnalysis.is_deleted.is_(False),
            )
        ).scalar_one_or_none()
        if analysis is None:
            logger.warning(
                "[报告投影] 优化分析不存在，跳过 analysis_id=%s", analysis_id
            )
            return False
        if analysis.status != "succeeded":
            logger.info(
                "[报告投影] 跳过非 succeeded 分析 analysis_id=%s status=%s",
                analysis_id,
                analysis.status,
            )
            return False

        issues = issue_repo.list_by_analysis(
            db,
            project_id=int(analysis.project_id),
            analysis_id=analysis_id,
        )
        snapshot = _build_optimization_analysis_snapshot(analysis, issues)
        upsert_generation_report_projection(
            db,
            project_id=int(analysis.project_id),
            source_type=PROJECTION_SOURCE_OPTIMIZATION_ANALYSIS,
            source_id=int(analysis.id),
            source_status="succeeded",
            effective_at=analysis.completed_at,
            snapshot=snapshot,
        )
        db.commit()
        logger.info(
            "[报告投影] 优化分析投影已发布 analysis_id=%s issues=%s",
            analysis_id,
            len(issues),
        )
        return True
    except Exception:
        db.rollback()
        logger.exception(
            "[报告投影] 优化分析投影发布失败 analysis_id=%s", analysis_id
        )
        return False
    finally:
        db.close()


def publish_article_projection(
    session_factory: Callable[[], Session],
    article_id: int,
) -> bool:
    """发布文章投影；仅 status == "completed" 时写入。异常返回 False，不抛。"""
    from app.geo_generate.models import GenerateArticle

    db = session_factory()
    try:
        article = db.execute(
            select(GenerateArticle).where(
                GenerateArticle.id == article_id,
                GenerateArticle.is_deleted.is_(False),
            )
        ).scalar_one_or_none()
        if article is None:
            logger.warning(
                "[报告投影] 生成文章不存在，跳过 article_id=%s", article_id
            )
            return False
        if article.status != "completed":
            logger.info(
                "[报告投影] 跳过非 completed 文章 article_id=%s status=%s",
                article_id,
                article.status,
            )
            return False

        snapshot = _build_article_snapshot(article)
        upsert_generation_report_projection(
            db,
            project_id=int(article.project_id),
            source_type=PROJECTION_SOURCE_ARTICLE,
            source_id=int(article.id),
            source_status="completed",
            effective_at=article.generation_completed_at,
            snapshot=snapshot,
        )
        db.commit()
        logger.info("[报告投影] 文章投影已发布 article_id=%s", article_id)
        return True
    except Exception:
        db.rollback()
        logger.exception("[报告投影] 文章投影发布失败 article_id=%s", article_id)
        return False
    finally:
        db.close()
