# GEO-Platform 数据库 ER 图

> 基线 schema 参考 `docs/geo-platform_schema.sql`；当前迁移 head 为 `geo_monitoring_0042`（2026-08-11），本图以当前模型和迁移为准。
> Observation 事实矩阵（`geo_observation` 及其子表）为 SegmentIdBaseModel：ID 由 `geo_id_segment` 分配段号，表间**逻辑关联（无外键）**，图中以 `logical only` 标注。作品引用追踪两表继承通用 BaseModel，当前同样以逻辑 ID 关系关联，不声明数据库外键。

```mermaid
erDiagram
  GEO_MONITOR_PROJECT {
    bigint id PK
  }
  GEO_BRAND {
    bigint id PK
    bigint project_id FK
  }
  GEO_BRAND_ALIAS {
    bigint id PK
    bigint brand_id FK
  }
  GEO_PROMPT_SET {
    bigint id PK
    bigint project_id FK
  }
  GEO_CORE_KEYWORD {
    bigint id PK
    bigint project_id FK
  }
  GEO_PROMPT {
    bigint id PK
    bigint prompt_set_id FK
    bigint core_keyword_id FK "nullable"
  }
  GEO_PROMPT_LIBRARY {
    bigint id PK
    string prompt_code UK
  }
  GEO_AI_PLATFORM {
    bigint id PK
    string platform_code UK
  }
  GEO_MONITOR_RUN {
    bigint id PK
    bigint project_id FK
    bigint prompt_set_id FK
  }
  GEO_MONITOR_SCHEDULE {
    bigint id PK
    bigint project_id FK
  }
  GEO_MONITOR_SCHEDULE_EXECUTION_LOG {
    bigint id PK
    bigint schedule_id FK
    bigint project_id FK
    bigint run_id FK "nullable SET NULL"
  }
  GEO_REPORT {
    bigint id PK
    bigint project_id FK
    bigint run_id FK "nullable"
  }
  GEO_AGENT_EXECUTION {
    bigint id PK
    bigint run_id FK
    string platform_code "logical only"
  }
  GEO_PROJECT_DRAFT {
    bigint id PK
    string draft_key "logical only"
  }
  GEO_PROVIDER_BATCH {
    bigint id PK
    bigint run_id FK
  }
  GEO_DOMAIN_SOURCE_TYPE {
    bigint id PK
    string domain UK
  }
  GEO_TRACKED_WORK {
    bigint id PK
    bigint project_id "logical only"
    string title
    text source_url
    text normalized_url
    int url_match_version
    string url_match_hash
    string normalized_domain
    string source_type
    datetime published_at "nullable"
    string link_status
    datetime next_check_at "nullable"
  }
  GEO_TRACKED_WORK_URL_ALIAS {
    bigint id PK
    bigint project_id "logical only"
    bigint work_id "logical only"
    string alias_type
    text url
    text normalized_url
    int url_match_version
    string url_match_hash
    datetime discovered_at
  }
  GEO_WORK_CITATION_EVENT {
    bigint id PK
    bigint project_id "logical only"
    bigint work_id "logical only"
    bigint observation_id "logical only"
    bigint run_id "logical only"
    bigint prompt_id "logical only"
    string platform_code
    timestamptz business_at
    date stat_date
    timestamptz source_collected_at "nullable"
    int matched_citation_count
    int projection_version
    int source_fact_schema_version
  }
  GEO_WORK_CITATION_DAILY {
    bigint id PK
    bigint project_id "logical only"
    bigint work_id "logical only"
    date stat_date
    string platform_code
    int citation_count
    int matched_citation_count
    int daily_citing_prompt_count
    timestamptz first_cited_at
    timestamptz last_cited_at
    int projection_version
    timestamptz rebuilt_at
  }
  GEO_WORK_CITATION_PROJECTION_STATE {
    bigint id PK
    bigint project_id "logical only"
    bigint run_id "logical only"
    string status
    int projection_version
    int source_fact_schema_version "nullable"
    timestamptz source_integrity_checked_at "nullable"
    string project_timezone_snapshot
    string dispatch_token "nullable"
    timestamptz lease_until "nullable"
    int attempt_count
    int projected_event_count
    string error_code "nullable"
    timestamptz processed_at "nullable"
  }
  GEO_ID_SEGMENT {
    string biz_tag PK
    smallint namespace PK
  }
  GEO_OBSERVATION {
    bigint id PK
    bigint project_id "logical only"
    bigint run_id "logical only"
    bigint prompt_id "logical only"
    string platform_code "logical only"
  }
  GEO_COLLECTION_ATTEMPT {
    bigint id PK
    bigint observation_id "logical only"
    bigint provider_batch_id "logical only"
  }
  GEO_BRAND_IDENTITY {
    bigint id PK
    bigint project_id "logical only"
    bigint configured_brand_id "logical only"
  }
  GEO_BRAND_IDENTITY_ALIAS {
    bigint id PK
    bigint brand_identity_id "logical only"
  }
  GEO_RUN_BRAND_SCOPE {
    bigint id PK
    bigint run_id "logical only"
    bigint brand_identity_id "logical only"
  }
  GEO_OBSERVATION_BRAND {
    bigint id PK
    bigint observation_id "logical only"
    bigint run_brand_scope_id "logical only"
  }
  GEO_OBSERVATION_CITATION {
    bigint id PK
    bigint observation_id "logical only"
  }
  GEO_BRAND_SENTIMENT_PHRASE {
    bigint id PK
    bigint observation_brand_id "logical only"
  }
  GEO_OBSERVATION_ANALYSIS_STATE {
    bigint id PK
    bigint observation_id "logical only"
    bigint observation_brand_id "logical only, nullable"
  }
  GEO_PLATFORM_INSIGHT {
    bigint id PK
    bigint run_id "logical only"
  }

  GEO_MONITOR_PROJECT ||--o{ GEO_BRAND : "geo_brand.project_id -> geo_monitor_project.id"
  GEO_BRAND ||--o{ GEO_BRAND_ALIAS : "geo_brand_alias.brand_id -> geo_brand.id"
  GEO_MONITOR_PROJECT ||--o{ GEO_PROMPT_SET : "geo_prompt_set.project_id -> geo_monitor_project.id"
  GEO_MONITOR_PROJECT ||--o{ GEO_CORE_KEYWORD : "geo_core_keyword.project_id -> geo_monitor_project.id"
  GEO_PROMPT_SET ||--o{ GEO_PROMPT : "geo_prompt.prompt_set_id -> geo_prompt_set.id"
  GEO_CORE_KEYWORD ||--o{ GEO_PROMPT : "geo_prompt.core_keyword_id -> geo_core_keyword.id; nullable SET NULL"

  GEO_MONITOR_PROJECT ||--o{ GEO_MONITOR_RUN : "geo_monitor_run.project_id -> geo_monitor_project.id"
  GEO_PROMPT_SET ||--o{ GEO_MONITOR_RUN : "geo_monitor_run.prompt_set_id -> geo_prompt_set.id"

  GEO_MONITOR_PROJECT ||--o{ GEO_MONITOR_SCHEDULE : "geo_monitor_schedule.project_id -> geo_monitor_project.id"
  GEO_MONITOR_SCHEDULE ||--o{ GEO_MONITOR_SCHEDULE_EXECUTION_LOG : "geo_monitor_schedule_execution_log.schedule_id -> geo_monitor_schedule.id"
  GEO_MONITOR_PROJECT ||--o{ GEO_MONITOR_SCHEDULE_EXECUTION_LOG : "geo_monitor_schedule_execution_log.project_id -> geo_monitor_project.id"
  GEO_MONITOR_RUN ||--o{ GEO_MONITOR_SCHEDULE_EXECUTION_LOG : "geo_monitor_schedule_execution_log.run_id -> geo_monitor_run.id; nullable SET NULL"

  GEO_MONITOR_PROJECT ||--o{ GEO_REPORT : "geo_report.project_id -> geo_monitor_project.id"
  GEO_MONITOR_RUN ||--o{ GEO_REPORT : "geo_report.run_id -> geo_monitor_run.id; nullable（周期报告无 run）"

  GEO_MONITOR_RUN ||--o{ GEO_AGENT_EXECUTION : "geo_agent_execution.run_id -> geo_monitor_run.id"
  GEO_MONITOR_RUN ||--o{ GEO_PROVIDER_BATCH : "geo_provider_batch.run_id -> geo_monitor_run.id"

  GEO_MONITOR_PROJECT ||--o{ GEO_TRACKED_WORK : "逻辑关系（无外键）：geo_tracked_work.project_id"
  GEO_TRACKED_WORK ||--o{ GEO_TRACKED_WORK_URL_ALIAS : "逻辑关系（无外键）：geo_tracked_work_url_alias.work_id"
  GEO_MONITOR_PROJECT ||--o{ GEO_TRACKED_WORK_URL_ALIAS : "逻辑关系（无外键）：geo_tracked_work_url_alias.project_id"
  GEO_TRACKED_WORK_URL_ALIAS }o..o{ GEO_OBSERVATION_CITATION : "逻辑 URL 哈希匹配（无外键）"

  GEO_TRACKED_WORK ||--o{ GEO_WORK_CITATION_EVENT : "逻辑关系（无外键）：geo_work_citation_event.work_id"
  GEO_OBSERVATION ||--o{ GEO_WORK_CITATION_EVENT : "逻辑关系（无外键）：geo_work_citation_event.observation_id"
  GEO_MONITOR_RUN ||--o{ GEO_WORK_CITATION_EVENT : "逻辑关系（无外键）：geo_work_citation_event.run_id"
  GEO_TRACKED_WORK ||--o{ GEO_WORK_CITATION_DAILY : "逻辑关系（无外键）：geo_work_citation_daily.work_id"
  GEO_MONITOR_RUN ||--o{ GEO_WORK_CITATION_PROJECTION_STATE : "逻辑关系（无外键）：geo_work_citation_projection_state.run_id"

  GEO_MONITOR_RUN ||--o{ GEO_OBSERVATION : "逻辑关系（无外键）：geo_observation.run_id"
  GEO_MONITOR_PROJECT ||--o{ GEO_OBSERVATION : "逻辑关系（无外键）：geo_observation.project_id"
  GEO_PROMPT ||--o{ GEO_OBSERVATION : "逻辑关系（无外键）：geo_observation.prompt_id"
  GEO_AI_PLATFORM ||--o{ GEO_OBSERVATION : "逻辑关系（无外键）：geo_observation.platform_code"

  GEO_OBSERVATION ||--o{ GEO_COLLECTION_ATTEMPT : "逻辑关系（无外键）：geo_collection_attempt.observation_id"
  GEO_PROVIDER_BATCH ||--o{ GEO_COLLECTION_ATTEMPT : "逻辑关系（无外键）：geo_collection_attempt.provider_batch_id"
  GEO_OBSERVATION ||--o{ GEO_OBSERVATION_CITATION : "逻辑关系（无外键）：geo_observation_citation.observation_id"

  GEO_OBSERVATION ||--o{ GEO_OBSERVATION_BRAND : "逻辑关系（无外键）：geo_observation_brand.observation_id"
  GEO_RUN_BRAND_SCOPE ||--o{ GEO_OBSERVATION_BRAND : "逻辑关系（无外键）：geo_observation_brand.run_brand_scope_id"
  GEO_OBSERVATION_BRAND ||--o{ GEO_BRAND_SENTIMENT_PHRASE : "逻辑关系（无外键）：geo_brand_sentiment_phrase.observation_brand_id"
  GEO_OBSERVATION ||--o{ GEO_OBSERVATION_ANALYSIS_STATE : "逻辑关系（无外键）：geo_observation_analysis_state.observation_id"

  GEO_BRAND ||--o{ GEO_BRAND_IDENTITY : "逻辑关系（无外键）：geo_brand_identity.configured_brand_id"
  GEO_BRAND_IDENTITY ||--o{ GEO_BRAND_IDENTITY_ALIAS : "逻辑关系（无外键）：geo_brand_identity_alias.brand_identity_id"
  GEO_BRAND_IDENTITY ||--o{ GEO_RUN_BRAND_SCOPE : "逻辑关系（无外键）：geo_run_brand_scope.brand_identity_id"
  GEO_MONITOR_RUN ||--o{ GEO_PLATFORM_INSIGHT : "逻辑关系（无外键）：geo_platform_insight.run_id"
```

作品与引用事实之间没有持久化关联表：读取时按相同的 `url_match_version` 和 `url_match_hash` 精确匹配，别名类型标识 submitted、redirect 或 canonical 命中来源。`geo_monitoring_0041` 创建 `geo_tracked_work` 与 `geo_tracked_work_url_alias`，`geo_monitoring_0042` 调整链接复查索引以兼容 PostgreSQL 与 SQLite。

接口与读取口径见 [作品引用追踪前端对接接口文档.md](作品引用追踪前端对接接口文档.md) 和 [数据流转说明.md](数据流转说明.md)。
