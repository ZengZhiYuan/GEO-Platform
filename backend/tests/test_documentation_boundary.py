from pathlib import Path


ROOT = Path(__file__).parents[2]

APPROVED_DOCS = {
    # 根级核心文档
    "docs/AI应用监测平台操作手册.md",
    "docs/API接口文档.md",
    "docs/ER图.md",
    "docs/PostgreSQL远程建表操作文档_无需部署代码.md",
    "docs/Playwright本地基础镜像运维手册.md",
    "docs/geo-platform_schema.sql",
    "docs/代码审核要求.md",
    "docs/原型功能_API映射整合精简版.md",
    "docs/采集任务生命周期说明.md",
    # change-notes：功能分支提交的 API / 原型映射文档变更片段
    "docs/change-notes/M-citation-is-citation-flag.md",
    "docs/change-notes/M-molizhishu-submit-context.md",
    "docs/change-notes/M-orphan-citation-markers.md",
    "docs/change-notes/M-provider-batch-final-sweep.md",
    "docs/change-notes/M-provider-batch-rectangular-chunking.md",
    "docs/change-notes/M-provider-brand-rankings.md",
    "docs/change-notes/M8-answer-provider-extras.md",
    "docs/change-notes/M8-answer-reasoning.md",
    "docs/change-notes/M8-citation-persistence.md",
    "docs/change-notes/M8-citation-list-only.md",
    "docs/change-notes/P-core-keyword-questions.md",
    "docs/change-notes/P0-2-questions-grouped.md",
    "docs/change-notes/P0-4-source-type-trends.md",
    "docs/change-notes/PA-brand-mention-overlap-dedup.md",
    "docs/change-notes/PA-domain-source-type-classification.md",
    "docs/change-notes/PA-source-name-from-site-name.md",
    "docs/change-notes/PA-source-url-details.md",
    "docs/change-notes/_integration-log.md",
    "docs/change-notes/agent-llm-retry-control.md",
    "docs/change-notes/ai-generation-enable-thinking.md",
    "docs/change-notes/analysis-reliability-dashboard-non-null.md",
    "docs/change-notes/async-report-worker-zombie-reaper.md",
    "docs/change-notes/brand-comprehensive-rank-platform-scope.md",
    "docs/change-notes/brand-sentiment-analysis.md",
    "docs/change-notes/citation-source-type-backfill-references.md",
    "docs/change-notes/citation-source-type-name.md",
    "docs/change-notes/competitor-analysis-average-rank-scope-and-trend-removal.md",
    "docs/change-notes/competitor-analysis-global-rank-endpoint-split.md",
    "docs/change-notes/conversation-answer-brand-rank.md",
    "docs/change-notes/conversation-questions-export-format.md",
    "docs/change-notes/daily-latest-period-analytics-cache.md",
    "docs/change-notes/dashboard-overview-platform-comprehensive-rank.md",
    "docs/change-notes/global-brand-comprehensive-ranking-trends.md",
    "docs/change-notes/nacos-config-center.md",
    "docs/change-notes/page-analytics-trends-overall-snapshot-align.md",
    "docs/change-notes/page-analytics-trends-per-platform-dedupe.md",
    "docs/change-notes/pdf-dual-failure-font-chromium-fix.md",
    "docs/change-notes/platform-name-baiduwenxin.md",
    "docs/change-notes/project-config-cascade-soft-delete-project.md",
    "docs/change-notes/prompt-library-sampling-test-isolation.md",
    "docs/change-notes/rank-competitiveness-score.md",
    "docs/change-notes/report-export-fixes.md",
    "docs/change-notes/report-modules-enhancement.md",
    "docs/change-notes/report-storage-volume-permissions.md",
    "docs/change-notes/report-strip-citation-markers.md",
    "docs/change-notes/run-collection-progress-endpoint.md",
    "docs/change-notes/scheduler-default-project-schedules.md",
    "docs/change-notes/stop-monitoring-molizhishu.md",
    "docs/change-notes/periodic-report-oss-storage.md",
    "docs/change-notes/2026-07-29-brand-topn-rate-per-brand-snapshot.md",
    "docs/change-notes/2026-07-28-trend-brand-metric-soft-comparable.md",
    "docs/change-notes/ai-questions-groups-ui-tree.md",
    "docs/change-notes/ai-questions-input-prompt-type-core-keywords.md",
    "docs/change-notes/all-mentioned-brand-ranking.md",
    "docs/change-notes/analysis-filter-options-intent-tree.md",
    "docs/change-notes/brand-directed-prompt-metric-filter.md",
    "docs/change-notes/chat-history-answer-row-resp.md",
    "docs/change-notes/chat-history-filter-all-runs.md",
    "docs/change-notes/competitor-analysis-prompt-metric.md",
    "docs/change-notes/dashboard-overview-response-slimming.md",
    "docs/change-notes/global-rank-prompt-ids-required.md",
    "docs/change-notes/monitor-setup-provider-screenshot.md",
    "docs/change-notes/page-api-prompt-taxonomy-filters.md",
    "docs/change-notes/brand-sentiment-api-contract-slim.md",
    "docs/change-notes/brand-sentiment-contains-brand-snapshot.md",
    "docs/change-notes/batch-answer-detail.md",
    "docs/change-notes/competitor-global-rank-mention-dense-rank.md",
    "docs/change-notes/conversation-answers-prompt-type-label.md",
    # superpowers plans / specs
    "docs/superpowers/plans/2026-06-30-production-readiness-remediation.md",
    "docs/superpowers/plans/2026-07-07-ai-generation-enable-thinking.md",
    "docs/superpowers/plans/2026-07-08-report-modules-enhancement.md",
    "docs/superpowers/plans/2026-07-10-agent-prompt-polish.md",
    "docs/superpowers/plans/2026-07-10-molizhishu-citation-integrity.md",
    "docs/superpowers/plans/2026-07-11-nacos-config-center.md",
    "docs/superpowers/plans/2026-07-11-source-name-from-site-name.md",
    "docs/superpowers/plans/2026-07-15-jenkins-tag-ci-context-fix.md",
    "docs/superpowers/plans/2026-07-15-playwright-local-base-image.md",
    "docs/superpowers/plans/2026-07-17-question-template-region-adaptation.md",
    "docs/superpowers/plans/2026-07-17-rank-competitiveness-score.md",
    "docs/superpowers/plans/2026-07-20-global-brand-comprehensive-ranking-trends.md",
    "docs/superpowers/plans/2026-07-23-daily-latest-period-analytics-cache.md",
    "docs/superpowers/plans/2026-07-23-rabbitmq-broker-redis-cache.md",
    "docs/superpowers/plans/2026-07-27-brand-sentiment-analysis.md",
    "docs/superpowers/plans/2026-07-29-periodic-report-oss-storage.md",
    "docs/superpowers/plans/2026-07-29-ai-questions-groups-response.md",
    "docs/superpowers/plans/2026-07-29-competitor-analysis-prompt-metric.md",
    "docs/superpowers/plans/2026-07-27-brand-directed-prompt-metric-filter.md",
    "docs/superpowers/plans/2026-07-28-monitor-setup-provider-screenshot.md",
    "docs/superpowers/plans/2026-07-29-brand-sentiment-api-contract-slim.md",
    "docs/superpowers/plans/2026-07-29-brand-sentiment-contains-brand-snapshot.md",
    "docs/superpowers/specs/2026-07-07-ai-generation-enable-thinking-design.md",
    "docs/superpowers/specs/2026-07-08-report-modules-enhancement-design.md",
    "docs/superpowers/specs/2026-07-09-stop-monitoring-molizhishu-design.md",
    "docs/superpowers/specs/2026-07-10-agent-prompt-polish-design.md",
    "docs/superpowers/specs/2026-07-10-molizhishu-citation-integrity-design.md",
    "docs/superpowers/specs/2026-07-10-nacos-config-center-design.md",
    "docs/superpowers/specs/2026-07-11-source-name-from-site-name-design.md",
    "docs/superpowers/specs/2026-07-15-source-url-details-design.md",
    "docs/superpowers/specs/2026-07-15-website-type-enum-adjustment-design.md",
    "docs/superpowers/specs/2026-07-15-jenkins-tag-ci-context-design.md",
    "docs/superpowers/specs/2026-07-15-playwright-local-base-image-design.md",
    "docs/superpowers/specs/2026-07-17-rank-competitiveness-score-design.md",
    "docs/superpowers/specs/2026-07-21-brand-comprehensive-rank-platform-scope-design.md",
    "docs/superpowers/specs/2026-07-27-brand-sentiment-analysis-design.md",
    "docs/superpowers/specs/2026-07-29-periodic-report-oss-storage-design.md",
    "docs/superpowers/specs/2026-07-29-ai-questions-groups-design.md",
    "docs/superpowers/specs/2026-07-29-competitor-analysis-prompt-metric-design.md",
    "docs/superpowers/specs/2026-07-27-brand-directed-prompt-metric-filter-design.md",
    "docs/superpowers/specs/2026-07-28-monitor-setup-provider-screenshot-design.md",
    "docs/superpowers/specs/2026-07-29-brand-sentiment-api-contract-slim-design.md",
    "docs/superpowers/specs/2026-07-29-brand-sentiment-contains-brand-snapshot-design.md",
}

REMOVED_LEGACY_DOCS = {
    "AI应用监测_技术开发文档.md",
    "docs/ClaudeCode结构化HTML预览转PDF报告开发文档.md",
    "docs/ClaudeCode结构化PDF报告模板开发文档.md",
    "docs/ClaudeCode项目默认调度计划与执行日志开发文档.md",
    "docs/Cursor模力指数API替换Aidso开发任务书.md",
    "docs/Cursor模力指数API替换Aidso开发任务书_Task索引.md",
    "docs/superpowers/plans/2026-06-15-ai-monitoring-domain-replacement-plan.md",
    "docs/superpowers/plans/2026-06-24-aidso-collection-source.md",
    "docs/superpowers/plans/2026-07-07-ai-questions-grouped.md",
    "docs/superpowers/specs/2026-06-15-ai-monitoring-domain-replacement-design.md",
    "docs/superpowers/specs/2026-06-24-aidso-collection-source-design.md",
    "docs/superpowers/specs/2026-07-07-ai-questions-grouped-design.md",
    "docs/原型功能-API映射_v1.md",
    "docs/原型功能_API映射与缺口清单.md",
    "docs/timestamp_without_time_zone_migration.md",
    "docs/worktree-boundaries/geo-agent-analysis.md",
    "docs/worktree-boundaries/geo-frontend-admin.md",
    "docs/worktree-boundaries/geo-page-analytics.md",
    "docs/worktree-boundaries/geo-prod-readiness.md",
    "docs/worktree-boundaries/geo-project-config.md",
    "docs/worktree-boundaries/geo-report-export.md",
    "docs/worktree-boundaries/geo-scheduler-runflow.md",
    "docs/worktree-boundaries/geo-third-party-collector.md",
}


def test_docs_contains_only_current_production_documents():
    files = {
        path.relative_to(ROOT).as_posix()
        for path in (ROOT / "docs").rglob("*")
        if path.is_file()
    }

    assert files == APPROVED_DOCS


def test_legacy_implementation_documents_are_removed():
    for legacy_doc in REMOVED_LEGACY_DOCS:
        assert not (ROOT / legacy_doc).exists()


def test_current_entrypoints_describe_production_scope():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    lifecycle = (ROOT / "docs" / "采集任务生命周期说明.md").read_text(
        encoding="utf-8"
    )
    agents = (ROOT / "AGENTS.md").read_text(encoding="utf-8")

    assert "生产发布准备与稳定性收口阶段" in readme
    assert "geo_monitoring_0025" in readme
    assert "/runs/{run_id}/progress" in readme
    assert "/runs/{run_id}/stop-monitoring" in readme
    assert "已删除的 MVP、接口缺口清单" in readme
    assert "/api/geo-monitoring" in readme
    assert "collection_source=molizhishu" in lifecycle
    assert "2026-07 生产上线版" in lifecycle
    assert "docs/superpowers/plans/2026-06-30-production-readiness-remediation.md" in agents
    assert "Cursor接口缺口开发任务书" not in agents
    assert "API测试文档" not in agents
    assert "关键词" + "库 → 标题" + "灵感" not in agents
    assert "写作" + "任务" not in agents
