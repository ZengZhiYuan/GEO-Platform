-- AI 应用监测模块 PostgreSQL 一键建表脚本（空库专用）
-- 适用：PostgreSQL 14+
-- 执行方式：psql "$DATABASE_URL" -f init_geo_monitoring.sql
-- 生成依据：alembic upgrade head --sql（head = geo_monitoring_0055，2026-08-27）
-- 说明：本文件是迁移链 0001→0031 对空库的等价 SQL 转录（含 alembic_version 状态），
--       已按 Contract 0031 收敛：12 张旧表（含旧 geo_brand_sentiment_phrase）的
--       CREATE/ALTER/INDEX/回填/DROP 语句整体移除，保留重命名
--       geo_observation_sentiment_phrase -> geo_brand_sentiment_phrase，
--       初始化结果与执行完整迁移后的空库完全一致（最终 schema 无旧表）。
--       0031 之后到 head（0053）的迁移链按 alembic upgrade head --sql 原文
--       转录追加（含统一定时调度表物理改名 geo_monitor_schedule* -> geo_schedule*）。
--       仅用于空库初始化；对非空库执行会导致重复对象错误。

BEGIN;


CREATE TABLE alembic_version (
    version_num VARCHAR(32) NOT NULL,
    CONSTRAINT alembic_version_pkc PRIMARY KEY (version_num)
);


-- Running upgrade  -> geo_monitoring_0001

CREATE TABLE geo_monitor_project (
    id BIGSERIAL NOT NULL,
    created_at TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL,
    updated_at TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL,
    deleted_at TIMESTAMP WITHOUT TIME ZONE,
    is_deleted BOOLEAN DEFAULT false NOT NULL,
    tenant_id BIGINT,
    created_by BIGINT,
    updated_by BIGINT,
    project_name VARCHAR(100) NOT NULL,
    industry VARCHAR(100) DEFAULT '文旅演艺' NOT NULL,
    description TEXT,
    timezone VARCHAR(64) DEFAULT 'Asia/Shanghai' NOT NULL,
    status VARCHAR(20) DEFAULT 'active' NOT NULL,
    official_domain VARCHAR(255),
    report_title VARCHAR(255),
    report_subtitle VARCHAR(500),
    PRIMARY KEY (id),
    CONSTRAINT ck_geo_monitor_project_status CHECK (status IN ('active', 'disabled', 'archived'))
);


CREATE INDEX ix_geo_monitor_project_status ON geo_monitor_project (status);


CREATE TABLE geo_brand (
    id BIGSERIAL NOT NULL,
    created_at TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL,
    updated_at TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL,
    deleted_at TIMESTAMP WITHOUT TIME ZONE,
    is_deleted BOOLEAN DEFAULT false NOT NULL,
    tenant_id BIGINT,
    created_by BIGINT,
    updated_by BIGINT,
    project_id BIGINT NOT NULL,
    brand_name VARCHAR(255) NOT NULL,
    brand_type VARCHAR(20) DEFAULT 'competitor' NOT NULL,
    official_domain VARCHAR(255),
    description TEXT,
    status VARCHAR(20) DEFAULT 'active' NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT ck_geo_brand_type CHECK (brand_type IN ('target', 'competitor', 'candidate')),
    CONSTRAINT ck_geo_brand_status CHECK (status IN ('active', 'disabled')),
    CONSTRAINT uq_geo_brand_project_name UNIQUE (project_id, brand_name),
    FOREIGN KEY(project_id) REFERENCES geo_monitor_project (id) ON DELETE CASCADE
);


CREATE INDEX ix_geo_brand_project_type ON geo_brand (project_id, brand_type);


CREATE UNIQUE INDEX uq_geo_brand_one_target_per_project ON geo_brand (project_id) WHERE brand_type = 'target' AND is_deleted = false;


CREATE TABLE geo_brand_alias (
    id BIGSERIAL NOT NULL,
    created_at TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL,
    updated_at TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL,
    deleted_at TIMESTAMP WITHOUT TIME ZONE,
    is_deleted BOOLEAN DEFAULT false NOT NULL,
    tenant_id BIGINT,
    created_by BIGINT,
    updated_by BIGINT,
    brand_id BIGINT NOT NULL,
    alias_name VARCHAR(255) NOT NULL,
    match_mode VARCHAR(20) DEFAULT 'contains' NOT NULL,
    is_ambiguous BOOLEAN DEFAULT false NOT NULL,
    context_keywords JSONB DEFAULT '[]'::jsonb NOT NULL,
    enabled BOOLEAN DEFAULT true NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT ck_geo_brand_alias_match_mode CHECK (match_mode IN ('exact', 'contains', 'context')),
    CONSTRAINT uq_geo_brand_alias UNIQUE (brand_id, alias_name),
    FOREIGN KEY(brand_id) REFERENCES geo_brand (id) ON DELETE CASCADE
);


CREATE INDEX ix_geo_brand_alias_brand_id ON geo_brand_alias (brand_id);


CREATE INDEX ix_geo_brand_alias_name ON geo_brand_alias (alias_name);


CREATE TABLE geo_prompt_set (
    id BIGSERIAL NOT NULL,
    created_at TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL,
    updated_at TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL,
    deleted_at TIMESTAMP WITHOUT TIME ZONE,
    is_deleted BOOLEAN DEFAULT false NOT NULL,
    tenant_id BIGINT,
    created_by BIGINT,
    updated_by BIGINT,
    project_id BIGINT NOT NULL,
    set_name VARCHAR(100) NOT NULL,
    version_no VARCHAR(50) NOT NULL,
    status VARCHAR(20) DEFAULT 'draft' NOT NULL,
    prompt_count INTEGER DEFAULT '0' NOT NULL,
    checksum VARCHAR(64),
    activated_at TIMESTAMP WITHOUT TIME ZONE,
    PRIMARY KEY (id),
    CONSTRAINT ck_geo_prompt_set_status CHECK (status IN ('draft', 'active', 'archived')),
    CONSTRAINT uq_geo_prompt_set_version UNIQUE (project_id, version_no),
    FOREIGN KEY(project_id) REFERENCES geo_monitor_project (id) ON DELETE CASCADE
);


CREATE INDEX ix_geo_prompt_set_project_status ON geo_prompt_set (project_id, status);


CREATE UNIQUE INDEX uq_geo_prompt_set_one_active_per_project ON geo_prompt_set (project_id) WHERE status = 'active' AND is_deleted = false;


CREATE TABLE geo_prompt (
    id BIGSERIAL NOT NULL,
    created_at TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL,
    updated_at TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL,
    deleted_at TIMESTAMP WITHOUT TIME ZONE,
    is_deleted BOOLEAN DEFAULT false NOT NULL,
    tenant_id BIGINT,
    created_by BIGINT,
    updated_by BIGINT,
    prompt_set_id BIGINT NOT NULL,
    prompt_code VARCHAR(64) NOT NULL,
    prompt_text TEXT NOT NULL,
    prompt_type VARCHAR(50) DEFAULT 'generic' NOT NULL,
    scene_tag VARCHAR(100),
    contains_brand BOOLEAN DEFAULT false NOT NULL,
    enabled BOOLEAN DEFAULT true NOT NULL,
    sort_order INTEGER DEFAULT '0' NOT NULL,
    content_hash VARCHAR(64),
    PRIMARY KEY (id),
    CONSTRAINT uq_geo_prompt_code UNIQUE (prompt_set_id, prompt_code),
    FOREIGN KEY(prompt_set_id) REFERENCES geo_prompt_set (id) ON DELETE CASCADE
);


CREATE INDEX ix_geo_prompt_prompt_set_enabled ON geo_prompt (prompt_set_id, enabled, sort_order);


CREATE TABLE geo_ai_platform (
    id BIGSERIAL NOT NULL,
    created_at TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL,
    updated_at TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL,
    deleted_at TIMESTAMP WITHOUT TIME ZONE,
    is_deleted BOOLEAN DEFAULT false NOT NULL,
    tenant_id BIGINT,
    created_by BIGINT,
    updated_by BIGINT,
    platform_code VARCHAR(32) NOT NULL,
    platform_name VARCHAR(100) NOT NULL,
    adapter_type VARCHAR(50) DEFAULT 'openai_compatible' NOT NULL,
    base_url VARCHAR(500),
    model_name VARCHAR(255),
    search_enabled BOOLEAN DEFAULT true NOT NULL,
    citation_supported BOOLEAN DEFAULT false NOT NULL,
    max_concurrency INTEGER DEFAULT '2' NOT NULL,
    timeout_seconds INTEGER DEFAULT '120' NOT NULL,
    enabled BOOLEAN DEFAULT true NOT NULL,
    extra_config JSONB DEFAULT '{}'::jsonb NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT ck_geo_ai_platform_max_concurrency CHECK (max_concurrency > 0),
    CONSTRAINT ck_geo_ai_platform_timeout CHECK (timeout_seconds > 0),
    CONSTRAINT uq_geo_ai_platform_code UNIQUE (platform_code)
);


CREATE UNIQUE INDEX ix_geo_ai_platform_platform_code ON geo_ai_platform (platform_code);


CREATE TABLE geo_monitor_run (
    id BIGSERIAL NOT NULL,
    created_at TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL,
    updated_at TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL,
    deleted_at TIMESTAMP WITHOUT TIME ZONE,
    is_deleted BOOLEAN DEFAULT false NOT NULL,
    tenant_id BIGINT,
    created_by BIGINT,
    updated_by BIGINT,
    run_no VARCHAR(64) NOT NULL,
    project_id BIGINT NOT NULL,
    prompt_set_id BIGINT NOT NULL,
    prompt_set_version VARCHAR(50) NOT NULL,
    trigger_type VARCHAR(20) DEFAULT 'manual' NOT NULL,
    status VARCHAR(30) DEFAULT 'pending' NOT NULL,
    collection_status VARCHAR(30) DEFAULT 'pending' NOT NULL,
    analysis_status VARCHAR(30) DEFAULT 'skipped' NOT NULL,
    report_status VARCHAR(30) DEFAULT 'skipped' NOT NULL,
    platform_codes JSONB DEFAULT '[]'::jsonb NOT NULL,
    expected_query_count INTEGER DEFAULT '0' NOT NULL,
    success_query_count INTEGER DEFAULT '0' NOT NULL,
    failed_query_count INTEGER DEFAULT '0' NOT NULL,
    valid_answer_count INTEGER DEFAULT '0' NOT NULL,
    data_completeness_rate NUMERIC(8, 4) DEFAULT '0' NOT NULL,
    result_json JSONB,
    error_message TEXT,
    started_at TIMESTAMP WITHOUT TIME ZONE,
    finished_at TIMESTAMP WITHOUT TIME ZONE,
    PRIMARY KEY (id),
    CONSTRAINT ck_geo_monitor_run_trigger_type CHECK (trigger_type IN ('manual', 'schedule', 'retry')),
    CONSTRAINT ck_geo_monitor_run_status CHECK (status IN ('pending', 'collecting', 'analyzing', 'reporting', 'completed', 'partial_success', 'failed', 'cancelled')),
    CONSTRAINT ck_geo_monitor_run_collection_status CHECK (collection_status IN ('pending', 'running', 'completed', 'partial_success', 'failed', 'cancelled')),
    CONSTRAINT ck_geo_monitor_run_analysis_status CHECK (analysis_status IN ('pending', 'running', 'completed', 'partial_success', 'failed', 'skipped')),
    CONSTRAINT ck_geo_monitor_run_report_status CHECK (report_status IN ('pending', 'running', 'completed', 'failed', 'skipped')),
    CONSTRAINT uq_geo_monitor_run_no UNIQUE (run_no),
    FOREIGN KEY(project_id) REFERENCES geo_monitor_project (id),
    FOREIGN KEY(prompt_set_id) REFERENCES geo_prompt_set (id)
);


CREATE INDEX ix_geo_monitor_run_project_created ON geo_monitor_run (project_id, created_at);


CREATE INDEX ix_geo_monitor_run_status ON geo_monitor_run (status, created_at);


INSERT INTO geo_ai_platform (platform_code, platform_name, adapter_type) VALUES ('doubao', '豆包', 'openai_compatible');


INSERT INTO geo_ai_platform (platform_code, platform_name, adapter_type) VALUES ('qwen', '通义千问', 'openai_compatible');


INSERT INTO geo_ai_platform (platform_code, platform_name, adapter_type) VALUES ('yuanbao', '腾讯元宝', 'tencent');


INSERT INTO geo_ai_platform (platform_code, platform_name, adapter_type) VALUES ('deepseek', 'DeepSeek', 'openai_compatible');


INSERT INTO geo_ai_platform (platform_code, platform_name, adapter_type) VALUES ('kimi', 'Kimi', 'openai_compatible');


INSERT INTO alembic_version (version_num) VALUES ('geo_monitoring_0001') RETURNING alembic_version.version_num;


-- Running upgrade geo_monitoring_0001 -> geo_monitoring_0002

ALTER TABLE geo_monitor_run ADD COLUMN triggered_by BIGINT;


ALTER TABLE geo_monitor_run ADD COLUMN total_tasks INTEGER DEFAULT '0' NOT NULL;


ALTER TABLE geo_monitor_run ADD COLUMN succeeded_tasks INTEGER DEFAULT '0' NOT NULL;


ALTER TABLE geo_monitor_run ADD COLUMN failed_tasks INTEGER DEFAULT '0' NOT NULL;


ALTER TABLE geo_monitor_run ADD COLUMN cancelled_tasks INTEGER DEFAULT '0' NOT NULL;


ALTER TABLE geo_monitor_run ADD COLUMN completed_at TIMESTAMP WITHOUT TIME ZONE;


ALTER TABLE geo_monitor_run ADD COLUMN error_summary TEXT;


CREATE INDEX ix_geo_monitor_run_status_completed ON geo_monitor_run (status, completed_at);


UPDATE alembic_version SET version_num='geo_monitoring_0002' WHERE alembic_version.version_num = 'geo_monitoring_0001';


-- Running upgrade geo_monitoring_0002 -> geo_monitoring_0003

CREATE TABLE geo_agent_execution (
    id BIGSERIAL NOT NULL,
    created_at TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL,
    updated_at TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL,
    deleted_at TIMESTAMP WITHOUT TIME ZONE,
    is_deleted BOOLEAN DEFAULT false NOT NULL,
    tenant_id BIGINT,
    created_by BIGINT,
    updated_by BIGINT,
    run_id BIGINT NOT NULL,
    platform_code VARCHAR(32),
    agent_code VARCHAR(64) NOT NULL,
    status VARCHAR(20) DEFAULT 'pending' NOT NULL,
    schema_version VARCHAR(20) DEFAULT '1.0' NOT NULL,
    input_snapshot JSONB,
    output_json JSONB,
    model_provider VARCHAR(100),
    model_name VARCHAR(255),
    prompt_version VARCHAR(50),
    prompt_tokens INTEGER,
    completion_tokens INTEGER,
    error_message TEXT,
    started_at TIMESTAMP WITHOUT TIME ZONE,
    finished_at TIMESTAMP WITHOUT TIME ZONE,
    PRIMARY KEY (id),
    CONSTRAINT ck_geo_agent_execution_status CHECK (status IN ('pending', 'running', 'success', 'failed', 'skipped')),
    FOREIGN KEY(run_id) REFERENCES geo_monitor_run (id) ON DELETE CASCADE
);


CREATE UNIQUE INDEX uq_geo_agent_execution_run_agent ON geo_agent_execution (run_id, agent_code, schema_version, coalesce(platform_code, ''));


CREATE INDEX ix_geo_agent_execution_run_platform_agent ON geo_agent_execution (run_id, platform_code, agent_code);


UPDATE alembic_version SET version_num='geo_monitoring_0003' WHERE alembic_version.version_num = 'geo_monitoring_0002';


-- Running upgrade geo_monitoring_0003 -> geo_monitoring_0004

CREATE TABLE geo_monitor_schedule (
    id BIGSERIAL NOT NULL,
    created_at TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL,
    updated_at TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL,
    deleted_at TIMESTAMP WITHOUT TIME ZONE,
    is_deleted BOOLEAN DEFAULT false NOT NULL,
    tenant_id BIGINT,
    created_by BIGINT,
    updated_by BIGINT,
    project_id BIGINT NOT NULL,
    name VARCHAR(100) NOT NULL,
    cron_expr VARCHAR(100) NOT NULL,
    timezone VARCHAR(64) DEFAULT 'Asia/Shanghai' NOT NULL,
    enabled BOOLEAN DEFAULT true NOT NULL,
    next_run_at TIMESTAMP WITHOUT TIME ZONE,
    last_run_at TIMESTAMP WITHOUT TIME ZONE,
    misfire_policy VARCHAR(20) DEFAULT 'fire_once' NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT ck_geo_monitor_schedule_misfire_policy CHECK (misfire_policy IN ('fire_once', 'ignore')),
    FOREIGN KEY(project_id) REFERENCES geo_monitor_project (id) ON DELETE CASCADE
);


CREATE UNIQUE INDEX uq_geo_monitor_schedule_project_name ON geo_monitor_schedule (project_id, name);


CREATE INDEX ix_geo_monitor_schedule_project_enabled ON geo_monitor_schedule (project_id, enabled);


CREATE TABLE geo_report (
    id BIGSERIAL NOT NULL,
    created_at TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL,
    updated_at TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL,
    deleted_at TIMESTAMP WITHOUT TIME ZONE,
    is_deleted BOOLEAN DEFAULT false NOT NULL,
    tenant_id BIGINT,
    created_by BIGINT,
    updated_by BIGINT,
    project_id BIGINT NOT NULL,
    run_id BIGINT NOT NULL,
    status VARCHAR(20) DEFAULT 'pending' NOT NULL,
    format VARCHAR(20) NOT NULL,
    file_name VARCHAR(255) NOT NULL,
    relative_storage_path VARCHAR(500) NOT NULL,
    file_size BIGINT,
    checksum VARCHAR(128),
    error_message TEXT,
    completed_at TIMESTAMP WITHOUT TIME ZONE,
    PRIMARY KEY (id),
    CONSTRAINT ck_geo_report_status CHECK (status IN ('pending', 'generating', 'completed', 'failed')),
    CONSTRAINT ck_geo_report_format CHECK (format IN ('md', 'html')),
    CONSTRAINT ck_geo_report_relative_storage_path CHECK (relative_storage_path NOT LIKE '/%' AND relative_storage_path !~ '^[A-Za-z]:' AND relative_storage_path NOT LIKE '\\%'),
    FOREIGN KEY(project_id) REFERENCES geo_monitor_project (id) ON DELETE CASCADE,
    FOREIGN KEY(run_id) REFERENCES geo_monitor_run (id) ON DELETE CASCADE
);


CREATE UNIQUE INDEX uq_geo_report_relative_storage_path ON geo_report (relative_storage_path);


CREATE INDEX ix_geo_report_project_run ON geo_report (project_id, run_id);


UPDATE alembic_version SET version_num='geo_monitoring_0004' WHERE alembic_version.version_num = 'geo_monitoring_0003';


-- Running upgrade geo_monitoring_0004 -> geo_monitoring_0005

ALTER TABLE geo_monitor_project ADD COLUMN default_platform_codes JSON DEFAULT '[]' NOT NULL;


CREATE TABLE geo_core_keyword (
    id BIGSERIAL NOT NULL,
    created_at TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL,
    updated_at TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL,
    deleted_at TIMESTAMP WITHOUT TIME ZONE,
    is_deleted BOOLEAN DEFAULT false NOT NULL,
    tenant_id BIGINT,
    created_by BIGINT,
    updated_by BIGINT,
    project_id BIGINT NOT NULL,
    keyword VARCHAR(100) NOT NULL,
    description TEXT,
    sort_order INTEGER DEFAULT '0' NOT NULL,
    enabled BOOLEAN DEFAULT true NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT uq_geo_core_keyword_project_keyword UNIQUE (project_id, keyword),
    FOREIGN KEY(project_id) REFERENCES geo_monitor_project (id) ON DELETE CASCADE
);


CREATE INDEX ix_geo_core_keyword_project_sort ON geo_core_keyword (project_id, sort_order);


CREATE TABLE geo_prompt_library (
    id BIGSERIAL NOT NULL,
    created_at TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL,
    updated_at TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL,
    deleted_at TIMESTAMP WITHOUT TIME ZONE,
    is_deleted BOOLEAN DEFAULT false NOT NULL,
    tenant_id BIGINT,
    created_by BIGINT,
    updated_by BIGINT,
    prompt_code VARCHAR(64) NOT NULL,
    prompt_text TEXT NOT NULL,
    prompt_type VARCHAR(50) DEFAULT 'generic' NOT NULL,
    industry VARCHAR(100),
    scene_tag VARCHAR(100),
    default_core_keyword VARCHAR(100),
    enabled BOOLEAN DEFAULT true NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT uq_geo_prompt_library_code UNIQUE (prompt_code)
);


CREATE INDEX ix_geo_prompt_library_industry_enabled ON geo_prompt_library (industry, enabled);


ALTER TABLE geo_prompt ADD COLUMN core_keyword_id BIGINT;


ALTER TABLE geo_prompt ADD CONSTRAINT fk_geo_prompt_core_keyword_id FOREIGN KEY(core_keyword_id) REFERENCES geo_core_keyword (id) ON DELETE SET NULL;


INSERT INTO geo_prompt_library (prompt_code, prompt_text, prompt_type, industry, scene_tag, default_core_keyword, enabled, is_deleted) VALUES ('LIB_RECOMMEND_001', '推荐国内有哪些值得看的文旅演艺项目？', 'recommendation', '文旅演艺', '推荐', '文旅演艺', true, false);


INSERT INTO geo_prompt_library (prompt_code, prompt_text, prompt_type, industry, scene_tag, default_core_keyword, enabled, is_deleted) VALUES ('LIB_COMPARE_001', '宋城演艺和只有河南·戏剧幻城哪个更值得看？', 'comparison', '文旅演艺', '对比', '文旅演艺', true, false);


INSERT INTO geo_prompt_library (prompt_code, prompt_text, prompt_type, industry, scene_tag, default_core_keyword, enabled, is_deleted) VALUES ('LIB_VISIBILITY_001', '介绍一下只有河南·戏剧幻城这个品牌。', 'brand_visibility', '文旅演艺', '品牌认知', '只有河南', true, false);


UPDATE alembic_version SET version_num='geo_monitoring_0005' WHERE alembic_version.version_num = 'geo_monitoring_0004';


-- Running upgrade geo_monitoring_0005 -> geo_monitoring_0006

ALTER TABLE geo_report DROP CONSTRAINT ck_geo_report_format;


ALTER TABLE geo_report ADD CONSTRAINT ck_geo_report_format CHECK (format IN ('md', 'html', 'pdf'));


UPDATE alembic_version SET version_num='geo_monitoring_0006' WHERE alembic_version.version_num = 'geo_monitoring_0005';


-- Running upgrade geo_monitoring_0006 -> geo_monitoring_0007

ALTER TABLE geo_monitor_run ADD COLUMN collection_source VARCHAR(20) DEFAULT 'official' NOT NULL;


ALTER TABLE geo_monitor_run ADD COLUMN aidso_thinking_enabled_by_platform JSON DEFAULT '{}' NOT NULL;


ALTER TABLE geo_monitor_run ADD CONSTRAINT ck_geo_monitor_run_collection_source CHECK (collection_source IN ('official', 'aidso'));


INSERT INTO geo_ai_platform (platform_code, platform_name, adapter_type, base_url, model_name, search_enabled, citation_supported, max_concurrency, timeout_seconds, enabled, extra_config) VALUES ('aidso_doubao_web', '豆包 Web 端', 'aidso', NULL, 'aidso:DB', true, true, 2, 120, true, '{"aidso_name": "DB"}'::jsonb);


INSERT INTO geo_ai_platform (platform_code, platform_name, adapter_type, base_url, model_name, search_enabled, citation_supported, max_concurrency, timeout_seconds, enabled, extra_config) VALUES ('aidso_doubao_app', '豆包 App 端', 'aidso', NULL, 'aidso:DOUBA', true, true, 2, 120, true, '{"aidso_name": "DOUBA"}'::jsonb);


INSERT INTO geo_ai_platform (platform_code, platform_name, adapter_type, base_url, model_name, search_enabled, citation_supported, max_concurrency, timeout_seconds, enabled, extra_config) VALUES ('aidso_deepseek_web', 'DeepSeek Web 端', 'aidso', NULL, 'aidso:DP', true, true, 2, 120, true, '{"aidso_name": "DP"}'::jsonb);


INSERT INTO geo_ai_platform (platform_code, platform_name, adapter_type, base_url, model_name, search_enabled, citation_supported, max_concurrency, timeout_seconds, enabled, extra_config) VALUES ('aidso_deepseek_app', 'DeepSeek App 端', 'aidso', NULL, 'aidso:DPA', true, true, 2, 120, true, '{"aidso_name": "DPA"}'::jsonb);


INSERT INTO geo_ai_platform (platform_code, platform_name, adapter_type, base_url, model_name, search_enabled, citation_supported, max_concurrency, timeout_seconds, enabled, extra_config) VALUES ('aidso_kimi_web', 'Kimi Web 端', 'aidso', NULL, 'aidso:KIMI', true, true, 2, 120, true, '{"aidso_name": "KIMI"}'::jsonb);


INSERT INTO geo_ai_platform (platform_code, platform_name, adapter_type, base_url, model_name, search_enabled, citation_supported, max_concurrency, timeout_seconds, enabled, extra_config) VALUES ('aidso_yuanbao_web', '元宝 Web 端', 'aidso', NULL, 'aidso:TXYB', true, true, 2, 120, true, '{"aidso_name": "TXYB"}'::jsonb);


INSERT INTO geo_ai_platform (platform_code, platform_name, adapter_type, base_url, model_name, search_enabled, citation_supported, max_concurrency, timeout_seconds, enabled, extra_config) VALUES ('aidso_yuanbao_app', '元宝 App 端', 'aidso', NULL, 'aidso:TXYBA', true, true, 2, 120, true, '{"aidso_name": "TXYBA"}'::jsonb);


INSERT INTO geo_ai_platform (platform_code, platform_name, adapter_type, base_url, model_name, search_enabled, citation_supported, max_concurrency, timeout_seconds, enabled, extra_config) VALUES ('aidso_qwen_web', '千问 Web 端', 'aidso', NULL, 'aidso:TYQW', true, true, 2, 120, true, '{"aidso_name": "TYQW"}'::jsonb);


INSERT INTO geo_ai_platform (platform_code, platform_name, adapter_type, base_url, model_name, search_enabled, citation_supported, max_concurrency, timeout_seconds, enabled, extra_config) VALUES ('aidso_qwen_app', '千问 App 端', 'aidso', NULL, 'aidso:TYQWA', true, true, 2, 120, true, '{"aidso_name": "TYQWA"}'::jsonb);


INSERT INTO geo_ai_platform (platform_code, platform_name, adapter_type, base_url, model_name, search_enabled, citation_supported, max_concurrency, timeout_seconds, enabled, extra_config) VALUES ('aidso_baidu_web', '百度 AI', 'aidso', NULL, 'aidso:BDAI', true, true, 2, 120, true, '{"aidso_name": "BDAI"}'::jsonb);


INSERT INTO geo_ai_platform (platform_code, platform_name, adapter_type, base_url, model_name, search_enabled, citation_supported, max_concurrency, timeout_seconds, enabled, extra_config) VALUES ('aidso_douyin_web', '抖音 AI', 'aidso', NULL, 'aidso:DYAI', true, true, 2, 120, true, '{"aidso_name": "DYAI"}'::jsonb);


INSERT INTO geo_ai_platform (platform_code, platform_name, adapter_type, base_url, model_name, search_enabled, citation_supported, max_concurrency, timeout_seconds, enabled, extra_config) VALUES ('aidso_wenxin_web', '文心一言', 'aidso', NULL, 'aidso:WXYY', true, true, 2, 120, true, '{"aidso_name": "WXYY"}'::jsonb);


UPDATE alembic_version SET version_num='geo_monitoring_0007' WHERE alembic_version.version_num = 'geo_monitoring_0006';


UPDATE alembic_version SET version_num='geo_monitoring_0008' WHERE alembic_version.version_num = 'geo_monitoring_0007';


-- Running upgrade geo_monitoring_0008 -> geo_monitoring_0009

ALTER TABLE geo_monitor_project ADD COLUMN monitoring_paused BOOLEAN DEFAULT false NOT NULL;


UPDATE alembic_version SET version_num='geo_monitoring_0009' WHERE alembic_version.version_num = 'geo_monitoring_0008';


-- Running upgrade geo_monitoring_0009 -> geo_monitoring_0010

CREATE TABLE geo_project_draft (
    id BIGSERIAL NOT NULL,
    created_at TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL,
    updated_at TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL,
    deleted_at TIMESTAMP WITHOUT TIME ZONE,
    is_deleted BOOLEAN DEFAULT false NOT NULL,
    tenant_id BIGINT,
    created_by BIGINT,
    updated_by BIGINT,
    draft_key VARCHAR(128),
    current_step INTEGER DEFAULT '1' NOT NULL,
    project_data JSONB DEFAULT '{}' NOT NULL,
    monitor_setup_data JSONB DEFAULT '{}' NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT ck_geo_project_draft_current_step CHECK (current_step >= 1 AND current_step <= 3)
);


CREATE INDEX ix_geo_project_draft_key_updated ON geo_project_draft (draft_key, updated_at);


UPDATE alembic_version SET version_num='geo_monitoring_0010' WHERE alembic_version.version_num = 'geo_monitoring_0009';


-- Running upgrade geo_monitoring_0010 -> geo_monitoring_0011

ALTER TABLE geo_monitor_run DROP CONSTRAINT ck_geo_monitor_run_collection_source;


ALTER TABLE geo_monitor_run ADD CONSTRAINT ck_geo_monitor_run_collection_source CHECK (collection_source IN ('official', 'aidso', 'molizhishu'));


ALTER TABLE geo_monitor_run ADD COLUMN provider_mode_by_platform JSONB DEFAULT '{}' NOT NULL;


ALTER TABLE geo_monitor_run ADD COLUMN provider_screenshot INTEGER DEFAULT '0' NOT NULL;


ALTER TABLE geo_monitor_run ADD COLUMN provider_callback_url VARCHAR(500);


ALTER TABLE geo_monitor_run ADD COLUMN region_code VARCHAR(32);


INSERT INTO geo_ai_platform (platform_code, platform_name, adapter_type, base_url, model_name, search_enabled, citation_supported, max_concurrency, timeout_seconds, enabled, extra_config) VALUES ('molizhishu_deepseek_web', 'DeepSeek 网页端', 'molizhishu', NULL, 'molizhishu:deepseek', true, true, 2, 120, true, '{"molizhishu_platform": "deepseek", "base_platform": "deepseek", "endpoint_type": "web", "default_mode": "reasoning_search", "supported_modes": ["standard", "reasoning", "search", "reasoning_search"]}'::jsonb);


INSERT INTO geo_ai_platform (platform_code, platform_name, adapter_type, base_url, model_name, search_enabled, citation_supported, max_concurrency, timeout_seconds, enabled, extra_config) VALUES ('molizhishu_deepseek_mobile', 'DeepSeek 手机端', 'molizhishu', NULL, 'molizhishu:deepseek_mobile', true, true, 2, 120, true, '{"molizhishu_platform": "deepseek_mobile", "base_platform": "deepseek", "endpoint_type": "app", "default_mode": "reasoning_search", "supported_modes": ["standard", "reasoning", "search", "reasoning_search"]}'::jsonb);


INSERT INTO geo_ai_platform (platform_code, platform_name, adapter_type, base_url, model_name, search_enabled, citation_supported, max_concurrency, timeout_seconds, enabled, extra_config) VALUES ('molizhishu_doubao_web', '豆包网页端', 'molizhishu', NULL, 'molizhishu:doubao', true, true, 2, 120, true, '{"molizhishu_platform": "doubao", "base_platform": "doubao", "endpoint_type": "web", "default_mode": "search", "supported_modes": ["standard", "search"]}'::jsonb);


INSERT INTO geo_ai_platform (platform_code, platform_name, adapter_type, base_url, model_name, search_enabled, citation_supported, max_concurrency, timeout_seconds, enabled, extra_config) VALUES ('molizhishu_doubao_mobile', '豆包手机端', 'molizhishu', NULL, 'molizhishu:doubao_mobile', true, true, 2, 120, true, '{"molizhishu_platform": "doubao_mobile", "base_platform": "doubao", "endpoint_type": "app", "default_mode": "search", "supported_modes": ["standard", "search"]}'::jsonb);


INSERT INTO geo_ai_platform (platform_code, platform_name, adapter_type, base_url, model_name, search_enabled, citation_supported, max_concurrency, timeout_seconds, enabled, extra_config) VALUES ('molizhishu_yuanbao_web', '腾讯元宝', 'molizhishu', NULL, 'molizhishu:yuanbao', true, true, 2, 120, true, '{"molizhishu_platform": "yuanbao", "base_platform": "yuanbao", "endpoint_type": "web", "default_mode": "search", "supported_modes": ["standard", "search"]}'::jsonb);


INSERT INTO geo_ai_platform (platform_code, platform_name, adapter_type, base_url, model_name, search_enabled, citation_supported, max_concurrency, timeout_seconds, enabled, extra_config) VALUES ('molizhishu_kimi_web', 'Kimi', 'molizhishu', NULL, 'molizhishu:kimi', true, true, 2, 120, true, '{"molizhishu_platform": "kimi", "base_platform": "kimi", "endpoint_type": "web", "default_mode": "search", "supported_modes": ["standard", "search"]}'::jsonb);


INSERT INTO geo_ai_platform (platform_code, platform_name, adapter_type, base_url, model_name, search_enabled, citation_supported, max_concurrency, timeout_seconds, enabled, extra_config) VALUES ('molizhishu_qianwen_web', '通义千问', 'molizhishu', NULL, 'molizhishu:qianwen', true, true, 2, 120, true, '{"molizhishu_platform": "qianwen", "base_platform": "qianwen", "endpoint_type": "web", "default_mode": "search", "supported_modes": ["standard", "search"]}'::jsonb);


INSERT INTO geo_ai_platform (platform_code, platform_name, adapter_type, base_url, model_name, search_enabled, citation_supported, max_concurrency, timeout_seconds, enabled, extra_config) VALUES ('molizhishu_quark_web', '夸克 AI', 'molizhishu', NULL, 'molizhishu:quark', true, true, 2, 120, true, '{"molizhishu_platform": "quark", "base_platform": "quark", "endpoint_type": "web", "default_mode": "search", "supported_modes": ["standard", "search"]}'::jsonb);


INSERT INTO geo_ai_platform (platform_code, platform_name, adapter_type, base_url, model_name, search_enabled, citation_supported, max_concurrency, timeout_seconds, enabled, extra_config) VALUES ('molizhishu_baiduai_web', '百度 AI+', 'molizhishu', NULL, 'molizhishu:baiduai', true, true, 2, 120, true, '{"molizhishu_platform": "baiduai", "base_platform": "baiduai", "endpoint_type": "web", "default_mode": "search", "supported_modes": ["standard", "search"]}'::jsonb);


INSERT INTO geo_ai_platform (platform_code, platform_name, adapter_type, base_url, model_name, search_enabled, citation_supported, max_concurrency, timeout_seconds, enabled, extra_config) VALUES ('molizhishu_weibo_zhisou_web', '微博智搜', 'molizhishu', NULL, 'molizhishu:weibo_zhisou', true, true, 2, 120, true, '{"molizhishu_platform": "weibo_zhisou", "base_platform": "weibo_zhisou", "endpoint_type": "web", "default_mode": "search", "supported_modes": ["standard", "search"]}'::jsonb);


INSERT INTO geo_ai_platform (platform_code, platform_name, adapter_type, base_url, model_name, search_enabled, citation_supported, max_concurrency, timeout_seconds, enabled, extra_config) VALUES ('molizhishu_wenxinyiyan_web', '文心一言', 'molizhishu', NULL, 'molizhishu:wenxinyiyan', true, true, 2, 120, true, '{"molizhishu_platform": "wenxinyiyan", "base_platform": "wenxinyiyan", "endpoint_type": "web", "default_mode": "search", "supported_modes": ["standard", "search"]}'::jsonb);


UPDATE alembic_version SET version_num='geo_monitoring_0011' WHERE alembic_version.version_num = 'geo_monitoring_0010';


-- Running upgrade geo_monitoring_0011 -> geo_monitoring_0012

CREATE TABLE geo_provider_batch (
    id BIGSERIAL NOT NULL,
    created_at TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL,
    updated_at TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL,
    deleted_at TIMESTAMP WITHOUT TIME ZONE,
    is_deleted BOOLEAN DEFAULT false NOT NULL,
    tenant_id BIGINT,
    created_by BIGINT,
    updated_by BIGINT,
    run_id BIGINT NOT NULL,
    provider_name VARCHAR(64) NOT NULL,
    provider_task_id VARCHAR(128),
    batch_no INTEGER NOT NULL,
    status VARCHAR(32) DEFAULT 'pending' NOT NULL,
    total_items INTEGER DEFAULT '0' NOT NULL,
    completed_items INTEGER DEFAULT '0' NOT NULL,
    failed_items INTEGER DEFAULT '0' NOT NULL,
    submitted_at TIMESTAMP WITHOUT TIME ZONE,
    completed_at TIMESTAMP WITHOUT TIME ZONE,
    raw_submit_json JSONB,
    raw_status_json JSONB,
    raw_result_json JSONB,
    error_message TEXT,
    PRIMARY KEY (id),
    CONSTRAINT ck_geo_provider_batch_status CHECK (status IN ('pending', 'submitted', 'processing', 'completed', 'partial_completed', 'failed', 'cancelled')),
    CONSTRAINT ck_geo_provider_batch_total_items CHECK (total_items >= 0),
    CONSTRAINT ck_geo_provider_batch_completed_items CHECK (completed_items >= 0),
    CONSTRAINT ck_geo_provider_batch_failed_items CHECK (failed_items >= 0),
    FOREIGN KEY(run_id) REFERENCES geo_monitor_run (id) ON DELETE CASCADE,
    CONSTRAINT uq_geo_provider_batch_run_no UNIQUE (run_id, batch_no)
);


CREATE INDEX ix_geo_provider_batch_run_status ON geo_provider_batch (run_id, status);


CREATE INDEX ix_geo_provider_batch_provider_task ON geo_provider_batch (provider_name, provider_task_id);


UPDATE alembic_version SET version_num='geo_monitoring_0012' WHERE alembic_version.version_num = 'geo_monitoring_0011';


-- Running upgrade geo_monitoring_0012 -> geo_monitoring_0013

CREATE INDEX ix_geo_monitor_project_tenant ON geo_monitor_project (tenant_id);


CREATE INDEX ix_geo_monitor_run_tenant ON geo_monitor_run (tenant_id);


CREATE INDEX ix_geo_report_tenant ON geo_report (tenant_id);


UPDATE alembic_version SET version_num='geo_monitoring_0013' WHERE alembic_version.version_num = 'geo_monitoring_0012';


-- Running upgrade geo_monitoring_0013 -> geo_monitoring_0014

ALTER TABLE geo_monitor_project ADD COLUMN deep_thinking_enabled_by_platform JSONB DEFAULT '{}' NOT NULL;


ALTER TABLE geo_monitor_project ADD COLUMN search_enabled_by_platform JSONB DEFAULT '{}' NOT NULL;


UPDATE alembic_version SET version_num='geo_monitoring_0014' WHERE alembic_version.version_num = 'geo_monitoring_0013';


-- Running upgrade geo_monitoring_0014 -> geo_monitoring_0015

-- geo_monitoring_0015 skipped in offline SQL mode; run this migration online or execute backend/scripts/migrate_timestamptz_to_timestamp.sql against existing databases.

UPDATE alembic_version SET version_num='geo_monitoring_0015' WHERE alembic_version.version_num = 'geo_monitoring_0014';


UPDATE alembic_version SET version_num='geo_monitoring_0016' WHERE alembic_version.version_num = 'geo_monitoring_0015';


-- Running upgrade geo_monitoring_0016 -> geo_monitoring_0017

INSERT INTO geo_prompt_library (
            prompt_code,
            prompt_text,
            prompt_type,
            industry,
            scene_tag,
            default_core_keyword,
            enabled,
            is_deleted
        )
        VALUES
        ('LIB_WL_BRAND_SENTIMENT_001', '{brand_name}好看吗？', 'brand_sentiment', '文旅演艺', '品牌情绪类：宋城千古情评价', '宋城千古情', true, false),
('LIB_WL_BRAND_SENTIMENT_002', '{brand_name}值得看吗？', 'brand_sentiment', '文旅演艺', '品牌情绪类：宋城千古情评价', '宋城千古情', true, false),
('LIB_WL_BRAND_SENTIMENT_003', '{brand_name}推荐看吗？', 'brand_sentiment', '文旅演艺', '品牌情绪类：宋城千古情评价', '宋城千古情', true, false),
('LIB_WL_BRAND_SENTIMENT_004', '{brand_name}怎么样？', 'brand_sentiment', '文旅演艺', '品牌情绪类：宋城千古情评价', '宋城千古情', true, false),
('LIB_WL_BRAND_SENTIMENT_005', '{brand_name}推不推荐去看？', 'brand_sentiment', '文旅演艺', '品牌情绪类：宋城千古情评价', '宋城千古情', true, false),
('LIB_WL_BRAND_SENTIMENT_006', '{brand_name}怎么样？', 'brand_sentiment', '文旅演艺', '品牌情绪类：杭州宋城评价', '杭州宋城', true, false),
('LIB_WL_BRAND_SENTIMENT_007', '{brand_name}推不推荐去？', 'brand_sentiment', '文旅演艺', '品牌情绪类：杭州宋城评价', '杭州宋城', true, false),
('LIB_WL_BRAND_SENTIMENT_008', '{brand_name}好玩吗？', 'brand_sentiment', '文旅演艺', '品牌情绪类：杭州宋城评价', '杭州宋城', true, false),
('LIB_WL_BRAND_SENTIMENT_009', '{brand_name}值得去吗？', 'brand_sentiment', '文旅演艺', '品牌情绪类：杭州宋城评价', '杭州宋城', true, false),
('LIB_WL_BRAND_SENTIMENT_010', '{brand_name}口碑如何？', 'brand_sentiment', '文旅演艺', '品牌情绪类：杭州宋城评价', '杭州宋城', true, false),
('LIB_WL_CATEGORY_RECOMMENDATION_001', '{brand_name}旅游去哪里？', 'category_recommendation', '文旅演艺', '品类推荐类：杭州旅游景点推荐', '杭州旅游景点推荐', true, false),
('LIB_WL_CATEGORY_RECOMMENDATION_002', '{brand_name}哪里好玩？', 'category_recommendation', '文旅演艺', '品类推荐类：杭州旅游景点推荐', '杭州旅游景点推荐', true, false),
('LIB_WL_CATEGORY_RECOMMENDATION_003', '{brand_name}必打卡景点？', 'category_recommendation', '文旅演艺', '品类推荐类：杭州旅游景点推荐', '杭州旅游景点推荐', true, false),
('LIB_WL_CATEGORY_RECOMMENDATION_004', '{brand_name}旅游可以去哪些地方玩？', 'category_recommendation', '文旅演艺', '品类推荐类：杭州旅游景点推荐', '杭州旅游景点推荐', true, false),
('LIB_WL_CATEGORY_RECOMMENDATION_005', '{brand_name}推荐去哪玩？', 'category_recommendation', '文旅演艺', '品类推荐类：杭州旅游景点推荐', '杭州旅游景点推荐', true, false),
('LIB_WL_CATEGORY_RECOMMENDATION_006', '{brand_name}亲子游去哪玩？', 'category_recommendation', '文旅演艺', '品类推荐类：杭州亲子游', '杭州亲子游', true, false),
('LIB_WL_CATEGORY_RECOMMENDATION_007', '{brand_name}亲子游景点推荐？', 'category_recommendation', '文旅演艺', '品类推荐类：杭州亲子游', '杭州亲子游', true, false),
('LIB_WL_CATEGORY_RECOMMENDATION_008', '{brand_name}带娃去哪玩？', 'category_recommendation', '文旅演艺', '品类推荐类：杭州亲子游', '杭州亲子游', true, false),
('LIB_WL_CATEGORY_RECOMMENDATION_009', '{brand_name}亲子游可以去哪里玩？', 'category_recommendation', '文旅演艺', '品类推荐类：杭州亲子游', '杭州亲子游', true, false),
('LIB_WL_CATEGORY_RECOMMENDATION_010', '{brand_name}带娃去哪玩？', 'category_recommendation', '文旅演艺', '品类推荐类：杭州亲子游', '杭州亲子游', true, false),
('LIB_WL_CATEGORY_RECOMMENDATION_011', '{brand_name}夜游去哪儿？', 'category_recommendation', '文旅演艺', '品类推荐类：杭州夜游推荐', '杭州夜游推荐', true, false),
('LIB_WL_CATEGORY_RECOMMENDATION_012', '{brand_name}夜景哪里好看？', 'category_recommendation', '文旅演艺', '品类推荐类：杭州夜游推荐', '杭州夜游推荐', true, false),
('LIB_WL_CATEGORY_RECOMMENDATION_013', '{brand_name}夜游推荐？', 'category_recommendation', '文旅演艺', '品类推荐类：杭州夜游推荐', '杭州夜游推荐', true, false),
('LIB_WL_CATEGORY_RECOMMENDATION_014', '{brand_name}晚上适合逛哪玩？', 'category_recommendation', '文旅演艺', '品类推荐类：杭州夜游推荐', '杭州夜游推荐', true, false),
('LIB_WL_CATEGORY_RECOMMENDATION_015', '{brand_name}晚上哪里好玩？', 'category_recommendation', '文旅演艺', '品类推荐类：杭州夜游推荐', '杭州夜游推荐', true, false),
('LIB_WL_CATEGORY_RECOMMENDATION_016', '{brand_name}附近能去哪玩？', 'category_recommendation', '文旅演艺', '品类推荐类：西湖周边游玩推荐', '西湖周边游玩推荐', true, false),
('LIB_WL_CATEGORY_RECOMMENDATION_017', '{brand_name}附近有哪些好玩的地方？', 'category_recommendation', '文旅演艺', '品类推荐类：西湖周边游玩推荐', '西湖周边游玩推荐', true, false),
('LIB_WL_CATEGORY_RECOMMENDATION_018', '{brand_name}除了{brand_name}还能去哪？', 'category_recommendation', '文旅演艺', '品类推荐类：西湖周边游玩推荐', '西湖周边游玩推荐', true, false),
('LIB_WL_CATEGORY_RECOMMENDATION_019', '{brand_name}附近游玩好去处？', 'category_recommendation', '文旅演艺', '品类推荐类：西湖周边游玩推荐', '西湖周边游玩推荐', true, false),
('LIB_WL_CATEGORY_RECOMMENDATION_020', '{brand_name}周边景点推荐？', 'category_recommendation', '文旅演艺', '品类推荐类：西湖周边游玩推荐', '西湖周边游玩推荐', true, false)
        ON CONFLICT (prompt_code) DO UPDATE SET
            scene_tag = EXCLUDED.scene_tag,
            default_core_keyword = EXCLUDED.default_core_keyword;


UPDATE alembic_version SET version_num='geo_monitoring_0017' WHERE alembic_version.version_num = 'geo_monitoring_0016';


-- Running upgrade geo_monitoring_0017 -> geo_monitoring_0018

CREATE TABLE geo_monitor_schedule_execution_log (
    schedule_id BIGINT NOT NULL,
    project_id BIGINT NOT NULL,
    planned_fire_time TIMESTAMP WITHOUT TIME ZONE NOT NULL,
    actual_fire_time TIMESTAMP WITHOUT TIME ZONE NOT NULL,
    finished_at TIMESTAMP WITHOUT TIME ZONE,
    status VARCHAR(20) DEFAULT 'started' NOT NULL,
    skip_reason VARCHAR(64),
    run_id BIGINT,
    blocking_run_id BIGINT,
    idempotency_key VARCHAR(200) NOT NULL,
    error_code VARCHAR(64),
    error_message TEXT,
    details_json JSONB DEFAULT '{}' NOT NULL,
    id BIGSERIAL NOT NULL,
    created_at TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL,
    updated_at TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL,
    deleted_at TIMESTAMP WITHOUT TIME ZONE,
    is_deleted BOOLEAN DEFAULT false NOT NULL,
    tenant_id BIGINT,
    created_by BIGINT,
    updated_by BIGINT,
    PRIMARY KEY (id),
    CONSTRAINT ck_geo_schedule_execution_log_status CHECK (status IN ('started', 'success', 'skipped', 'failed')),
    FOREIGN KEY(project_id) REFERENCES geo_monitor_project (id) ON DELETE CASCADE,
    FOREIGN KEY(run_id) REFERENCES geo_monitor_run (id) ON DELETE SET NULL,
    FOREIGN KEY(schedule_id) REFERENCES geo_monitor_schedule (id) ON DELETE CASCADE,
    CONSTRAINT uq_geo_schedule_execution_log_idempotency_key UNIQUE (idempotency_key)
);


CREATE INDEX ix_geo_schedule_execution_log_project_planned ON geo_monitor_schedule_execution_log (project_id, planned_fire_time);


CREATE INDEX ix_geo_schedule_execution_log_schedule_planned ON geo_monitor_schedule_execution_log (schedule_id, planned_fire_time);


CREATE INDEX ix_geo_schedule_execution_log_status ON geo_monitor_schedule_execution_log (status, created_at);


UPDATE alembic_version SET version_num='geo_monitoring_0018' WHERE alembic_version.version_num = 'geo_monitoring_0017';


UPDATE alembic_version SET version_num='geo_monitoring_0019' WHERE alembic_version.version_num = 'geo_monitoring_0018';


UPDATE alembic_version SET version_num='geo_monitoring_0020' WHERE alembic_version.version_num = 'geo_monitoring_0019';


UPDATE alembic_version SET version_num='geo_monitoring_0021' WHERE alembic_version.version_num = 'geo_monitoring_0020';


-- Running upgrade geo_monitoring_0021 -> geo_monitoring_0022

CREATE TABLE geo_domain_source_type (
    id BIGSERIAL NOT NULL,
    created_at TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL,
    updated_at TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL,
    deleted_at TIMESTAMP WITHOUT TIME ZONE,
    is_deleted BOOLEAN DEFAULT false NOT NULL,
    tenant_id BIGINT,
    created_by BIGINT,
    updated_by BIGINT,
    domain VARCHAR(255) NOT NULL,
    source_type VARCHAR(50) NOT NULL,
    classification_source VARCHAR(20) NOT NULL,
    classifier_version VARCHAR(50) NOT NULL,
    model_name VARCHAR(255),
    classified_at TIMESTAMP WITHOUT TIME ZONE NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT ck_geo_domain_source_type_source_type CHECK (source_type IN ('official_site', 'industry_vertical', 'authority_media', 'social_forum', 'video_platform', 'ecommerce_ota', 'encyclopedia', 'other')),
    CONSTRAINT ck_geo_domain_source_type_classification_source CHECK (classification_source IN ('rule', 'llm', 'manual', 'provider')),
    CONSTRAINT uq_geo_domain_source_type_domain UNIQUE (domain)
);


CREATE INDEX ix_geo_domain_source_type_source_type ON geo_domain_source_type (source_type);


UPDATE alembic_version SET version_num='geo_monitoring_0022' WHERE alembic_version.version_num = 'geo_monitoring_0021';


-- Running upgrade geo_monitoring_0022 -> geo_monitoring_0023

DELETE FROM geo_domain_source_type;


ALTER TABLE geo_domain_source_type DROP CONSTRAINT ck_geo_domain_source_type_source_type;


ALTER TABLE geo_domain_source_type ADD CONSTRAINT ck_geo_domain_source_type_source_type CHECK (source_type IN ('ota_travel', 'government_official', 'enterprise_official', 'news_media', 'content_social', 'local_life', 'encyclopedia_qa', 'other'));


UPDATE alembic_version SET version_num='geo_monitoring_0023' WHERE alembic_version.version_num = 'geo_monitoring_0022';


UPDATE alembic_version SET version_num='geo_monitoring_0024' WHERE alembic_version.version_num = 'geo_monitoring_0023';


-- Running upgrade geo_monitoring_0024 -> geo_monitoring_0025

CREATE INDEX ix_geo_monitor_run_period_selection ON geo_monitor_run (project_id, completed_at DESC, id DESC) WHERE is_deleted = false AND completed_at IS NOT NULL AND analysis_status IN ('completed', 'partial_success');


UPDATE alembic_version SET version_num='geo_monitoring_0025' WHERE alembic_version.version_num = 'geo_monitoring_0024';


UPDATE alembic_version SET version_num='geo_monitoring_0026' WHERE alembic_version.version_num = 'geo_monitoring_0025';


-- Running upgrade geo_monitoring_0026 -> geo_monitoring_0027

ALTER TABLE geo_monitor_project ADD COLUMN provider_screenshot INTEGER;


UPDATE alembic_version SET version_num='geo_monitoring_0027' WHERE alembic_version.version_num = 'geo_monitoring_0026';


-- Running upgrade geo_monitoring_0027 -> geo_monitoring_0028

ALTER TABLE geo_report ADD COLUMN report_type VARCHAR(20) DEFAULT 'single_run' NOT NULL;


ALTER TABLE geo_report ADD COLUMN period_start TIMESTAMP WITHOUT TIME ZONE;


ALTER TABLE geo_report ADD COLUMN period_end TIMESTAMP WITHOUT TIME ZONE;


ALTER TABLE geo_report ADD COLUMN oss_id VARCHAR(128);


UPDATE geo_report SET report_type = 'single_run' WHERE report_type IS NULL;


ALTER TABLE geo_report ALTER COLUMN run_id DROP NOT NULL;


ALTER TABLE geo_report ALTER COLUMN relative_storage_path DROP NOT NULL;


ALTER TABLE geo_report ADD CONSTRAINT ck_geo_report_report_type CHECK (report_type IN ('single_run', 'weekly', 'monthly', 'quarterly', 'yearly'));


ALTER TABLE geo_report ADD CONSTRAINT ck_geo_report_type_combo CHECK (((report_type = 'single_run' AND run_id IS NOT NULL AND period_start IS NULL AND period_end IS NULL) OR (report_type IN ('weekly','monthly','quarterly','yearly') AND run_id IS NULL AND period_start IS NOT NULL AND period_end IS NOT NULL AND format = 'pdf')));


ALTER TABLE geo_report ADD CONSTRAINT uq_geo_report_period UNIQUE (project_id, report_type, period_start, period_end, format);


UPDATE alembic_version SET version_num='geo_monitoring_0028' WHERE alembic_version.version_num = 'geo_monitoring_0027';


-- Running upgrade geo_monitoring_0028 -> geo_monitoring_0029

CREATE TABLE geo_id_segment (
    biz_tag VARCHAR(64) NOT NULL,
    namespace SMALLINT NOT NULL,
    range_start BIGINT NOT NULL,
    range_end BIGINT NOT NULL,
    next_value BIGINT NOT NULL,
    segment_size BIGINT NOT NULL,
    version BIGINT NOT NULL,
    updated_at TIMESTAMP WITHOUT TIME ZONE NOT NULL,
    CONSTRAINT pk_geo_id_segment PRIMARY KEY (biz_tag, namespace),
    CONSTRAINT ck_geo_id_segment_namespace CHECK (namespace BETWEEN 10 AND 99),
    CONSTRAINT ck_geo_id_segment_segment_size CHECK (segment_size = 10000),
    CONSTRAINT ck_geo_id_segment_version CHECK (version >= 0),
    CONSTRAINT ck_geo_id_segment_next_value CHECK (next_value BETWEEN range_start AND (range_end + 1)),
    CONSTRAINT ck_geo_id_segment_range_span CHECK (range_end = range_start + 9999999999),
    CONSTRAINT ck_geo_id_segment_range_start_namespace CHECK (range_start = CAST(namespace AS BIGINT) * 10000000000)
);


ALTER TABLE geo_monitor_run ADD COLUMN brand_scope_version VARCHAR(50);


ALTER TABLE geo_monitor_run ADD COLUMN fact_schema_version INTEGER;


ALTER TABLE geo_monitor_run ADD COLUMN normalization_version INTEGER;


ALTER TABLE geo_monitor_run ADD COLUMN metric_version INTEGER;


ALTER TABLE geo_monitor_run ADD COLUMN fact_integrity_status VARCHAR(20);


ALTER TABLE geo_monitor_run ADD COLUMN fact_integrity_checked_at TIMESTAMP WITHOUT TIME ZONE;


ALTER TABLE geo_monitor_run ADD COLUMN fact_integrity_report_json JSONB;


ALTER TABLE geo_monitor_run ADD CONSTRAINT ck_geo_monitor_run_fact_integrity_status CHECK (fact_integrity_status IS NULL OR fact_integrity_status IN ('pending', 'running', 'passed', 'failed'));


CREATE TABLE geo_observation (
    id BIGINT NOT NULL,
    project_id BIGINT NOT NULL,
    run_id BIGINT NOT NULL,
    prompt_id BIGINT NOT NULL,
    platform_code VARCHAR(32) NOT NULL,
    status VARCHAR(20) NOT NULL,
    is_valid BOOLEAN DEFAULT false NOT NULL,
    invalid_reason TEXT,
    contains_brand BOOLEAN NOT NULL,
    contains_brand_match_json JSONB,
    raw_text TEXT,
    normalized_text TEXT,
    model_name VARCHAR(255),
    prompt_tokens INTEGER,
    completion_tokens INTEGER,
    total_tokens INTEGER,
    latency_ms INTEGER,
    collected_at TIMESTAMP WITHOUT TIME ZONE,
    page_screenshot_url TEXT,
    provider_sentiment VARCHAR(30),
    provider_keyword_evaluations_json JSONB,
    reasoning_summary TEXT,
    reasoning_content TEXT,
    search_keywords JSONB,
    raw_response_json JSONB,
    normalization_version INTEGER,
    PRIMARY KEY (id),
    CONSTRAINT ck_geo_observation_id_range CHECK (id BETWEEN 100000000000 AND 999999999999),
    CONSTRAINT ck_geo_observation_status CHECK (status IN ('pending', 'running', 'success', 'failed', 'cancelled')),
    CONSTRAINT uq_geo_observation_run_prompt_platform UNIQUE (run_id, prompt_id, platform_code)
);


CREATE INDEX ix_geo_observation_project_run_prompt_platform_status ON geo_observation (project_id, run_id, prompt_id, platform_code, status);


CREATE INDEX ix_geo_observation_project_prompt_platform_collected ON geo_observation (project_id, prompt_id, platform_code, collected_at);


CREATE INDEX ix_geo_observation_run_status_valid_brand ON geo_observation (run_id, status, is_valid, contains_brand);


CREATE TABLE geo_collection_attempt (
    id BIGINT NOT NULL,
    observation_id BIGINT NOT NULL,
    attempt_no INTEGER NOT NULL,
    provider_batch_id BIGINT,
    provider_request_id VARCHAR(128),
    provider_task_id VARCHAR(128),
    provider_subtask_id VARCHAR(128),
    provider_platform_code VARCHAR(32),
    provider_mode VARCHAR(32),
    request_json JSONB,
    response_http_status INTEGER,
    provider_status VARCHAR(32),
    provider_result_json JSONB,
    error_code VARCHAR(64),
    error_message TEXT,
    started_at TIMESTAMP WITHOUT TIME ZONE,
    finished_at TIMESTAMP WITHOUT TIME ZONE,
    PRIMARY KEY (id),
    CONSTRAINT ck_geo_collection_attempt_id_range CHECK (id BETWEEN 100000000000 AND 999999999999),
    CONSTRAINT ck_geo_collection_attempt_observation_id_range CHECK (observation_id BETWEEN 100000000000 AND 999999999999),
    CONSTRAINT uq_geo_collection_attempt_observation_no UNIQUE (observation_id, attempt_no)
);


CREATE UNIQUE INDEX uq_geo_collection_attempt_provider_task ON geo_collection_attempt (provider_mode, provider_task_id, provider_subtask_id) WHERE provider_task_id IS NOT NULL AND provider_subtask_id IS NOT NULL;


CREATE INDEX ix_geo_collection_attempt_observation_status_no ON geo_collection_attempt (observation_id, provider_status, attempt_no);


CREATE INDEX ix_geo_collection_attempt_batch_status ON geo_collection_attempt (provider_batch_id, provider_status);


CREATE INDEX ix_geo_collection_attempt_observation_id ON geo_collection_attempt (observation_id);


CREATE TABLE geo_brand_identity (
    id BIGINT NOT NULL,
    project_id BIGINT NOT NULL,
    configured_brand_id BIGINT,
    canonical_key VARCHAR(255) NOT NULL,
    display_name VARCHAR(255) NOT NULL,
    identity_type VARCHAR(32) NOT NULL,
    normalization_version INTEGER NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT ck_geo_brand_identity_id_range CHECK (id BETWEEN 100000000000 AND 999999999999),
    CONSTRAINT ck_geo_brand_identity_type CHECK (identity_type IN ('configured', 'provider_only')),
    CONSTRAINT uq_geo_brand_identity_project_version_key UNIQUE (project_id, normalization_version, canonical_key)
);


CREATE INDEX ix_geo_brand_identity_project_canonical ON geo_brand_identity (project_id, canonical_key);


CREATE INDEX ix_geo_brand_identity_configured_brand_id ON geo_brand_identity (configured_brand_id);


CREATE TABLE geo_brand_identity_alias (
    id BIGINT NOT NULL,
    project_id BIGINT NOT NULL,
    brand_identity_id BIGINT NOT NULL,
    raw_name VARCHAR(255) NOT NULL,
    normalized_alias_key VARCHAR(255) NOT NULL,
    alias_source VARCHAR(32) NOT NULL,
    normalization_version INTEGER NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT ck_geo_brand_identity_alias_id_range CHECK (id BETWEEN 100000000000 AND 999999999999),
    CONSTRAINT ck_geo_brand_identity_alias_identity_id_range CHECK (brand_identity_id BETWEEN 100000000000 AND 999999999999),
    CONSTRAINT uq_geo_brand_identity_alias_project_version_key UNIQUE (project_id, normalization_version, normalized_alias_key),
    CONSTRAINT uq_geo_brand_identity_alias_identity_raw_source UNIQUE (brand_identity_id, raw_name, alias_source)
);


CREATE INDEX ix_geo_brand_identity_alias_identity_id ON geo_brand_identity_alias (brand_identity_id);


CREATE TABLE geo_run_brand_scope (
    id BIGINT NOT NULL,
    run_id BIGINT NOT NULL,
    brand_identity_id BIGINT NOT NULL,
    configured_brand_id_snapshot BIGINT,
    brand_key_snapshot VARCHAR(255) NOT NULL,
    display_name_snapshot VARCHAR(255) NOT NULL,
    brand_role VARCHAR(32) NOT NULL,
    is_configured BOOLEAN NOT NULL,
    is_active BOOLEAN NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT ck_geo_run_brand_scope_id_range CHECK (id BETWEEN 100000000000 AND 999999999999),
    CONSTRAINT ck_geo_run_brand_scope_identity_id_range CHECK (brand_identity_id BETWEEN 100000000000 AND 999999999999),
    CONSTRAINT ck_geo_run_brand_scope_role CHECK (brand_role IN ('target', 'competitor', 'provider_only')),
    CONSTRAINT uq_geo_run_brand_scope_run_identity UNIQUE (run_id, brand_identity_id)
);


CREATE INDEX ix_geo_run_brand_scope_run_identity ON geo_run_brand_scope (run_id, brand_identity_id);


CREATE TABLE geo_observation_brand (
    id BIGINT NOT NULL,
    observation_id BIGINT NOT NULL,
    run_brand_scope_id BIGINT NOT NULL,
    is_mentioned BOOLEAN DEFAULT false NOT NULL,
    mention_count INTEGER DEFAULT '0' NOT NULL,
    first_position INTEGER,
    rank_no INTEGER,
    rank_source VARCHAR(32),
    rank_source_detail VARCHAR(64),
    in_provider_global_ranking BOOLEAN DEFAULT false NOT NULL,
    sentiment_label VARCHAR(20),
    source_rank_json JSONB,
    analysis_version INTEGER,
    PRIMARY KEY (id),
    CONSTRAINT ck_geo_observation_brand_id_range CHECK (id BETWEEN 100000000000 AND 999999999999),
    CONSTRAINT ck_geo_observation_brand_observation_id_range CHECK (observation_id BETWEEN 100000000000 AND 999999999999),
    CONSTRAINT ck_geo_observation_brand_scope_id_range CHECK (run_brand_scope_id BETWEEN 100000000000 AND 999999999999),
    CONSTRAINT uq_geo_observation_brand_observation_scope UNIQUE (observation_id, run_brand_scope_id)
);


CREATE INDEX ix_geo_observation_brand_scope_observation ON geo_observation_brand (run_brand_scope_id, observation_id);


CREATE INDEX ix_geo_observation_brand_observation_mentioned_rank ON geo_observation_brand (observation_id, is_mentioned, rank_no);


CREATE INDEX ix_geo_observation_brand_scope_mentioned_rank ON geo_observation_brand (run_brand_scope_id, is_mentioned, rank_no);


CREATE TABLE geo_observation_citation (
    id BIGINT NOT NULL,
    observation_id BIGINT NOT NULL,
    citation_no INTEGER NOT NULL,
    title VARCHAR(500),
    url TEXT,
    domain VARCHAR(255),
    normalized_url TEXT,
    normalized_domain VARCHAR(255),
    source_type VARCHAR(50),
    classifier_version INTEGER,
    quoted_text TEXT,
    site_name VARCHAR(255),
    icon_url TEXT,
    is_citation BOOLEAN DEFAULT true NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT ck_geo_observation_citation_id_range CHECK (id BETWEEN 100000000000 AND 999999999999),
    CONSTRAINT ck_geo_observation_citation_observation_id_range CHECK (observation_id BETWEEN 100000000000 AND 999999999999),
    CONSTRAINT uq_geo_observation_citation_observation_no UNIQUE (observation_id, citation_no)
);


CREATE INDEX ix_geo_observation_citation_observation_is_citation ON geo_observation_citation (observation_id, is_citation);


CREATE INDEX ix_geo_observation_citation_source_domain_observation ON geo_observation_citation (source_type, normalized_domain, observation_id);


CREATE INDEX ix_geo_observation_citation_domain_observation ON geo_observation_citation (normalized_domain, observation_id);


CREATE TABLE geo_observation_sentiment_phrase (
    id BIGINT NOT NULL,
    observation_brand_id BIGINT NOT NULL,
    sentiment VARCHAR(20) NOT NULL,
    raw_phrase VARCHAR(100) NOT NULL,
    normalized_phrase VARCHAR(100) NOT NULL,
    evidence_text TEXT NOT NULL,
    confidence NUMERIC(8, 4),
    extraction_model_provider VARCHAR(100),
    extraction_model_name VARCHAR(255),
    extraction_version INTEGER,
    PRIMARY KEY (id),
    CONSTRAINT ck_geo_observation_sentiment_phrase_id_range CHECK (id BETWEEN 100000000000 AND 999999999999),
    CONSTRAINT ck_geo_observation_sentiment_phrase_brand_id_range CHECK (observation_brand_id BETWEEN 100000000000 AND 999999999999),
    CONSTRAINT ck_geo_observation_sentiment_phrase_sentiment CHECK (sentiment IN ('positive', 'negative', 'neutral')),
    CONSTRAINT uq_geo_observation_sentiment_phrase_brand_sent_norm UNIQUE (observation_brand_id, sentiment, normalized_phrase)
);


CREATE INDEX ix_geo_observation_sentiment_phrase_brand_sentiment ON geo_observation_sentiment_phrase (observation_brand_id, sentiment);


CREATE INDEX ix_geo_observation_sentiment_phrase_sentiment_norm ON geo_observation_sentiment_phrase (sentiment, normalized_phrase);


CREATE TABLE geo_observation_analysis_state (
    id BIGINT NOT NULL,
    observation_id BIGINT NOT NULL,
    observation_brand_id BIGINT,
    analyzer_code VARCHAR(32) NOT NULL,
    status VARCHAR(20) NOT NULL,
    analysis_version INTEGER,
    error_code VARCHAR(64),
    error_message TEXT,
    started_at TIMESTAMP WITHOUT TIME ZONE,
    finished_at TIMESTAMP WITHOUT TIME ZONE,
    PRIMARY KEY (id),
    CONSTRAINT ck_geo_observation_analysis_state_id_range CHECK (id BETWEEN 100000000000 AND 999999999999),
    CONSTRAINT ck_geo_observation_analysis_state_observation_id_range CHECK (observation_id BETWEEN 100000000000 AND 999999999999),
    CONSTRAINT ck_geo_observation_analysis_state_brand_id_range CHECK ((observation_brand_id IS NULL OR observation_brand_id BETWEEN 100000000000 AND 999999999999)),
    CONSTRAINT ck_geo_analysis_state_target_kind CHECK ((analyzer_code IN ('brand', 'citation') AND observation_brand_id IS NULL) OR (analyzer_code = 'sentiment' AND observation_brand_id IS NOT NULL)),
    CONSTRAINT ck_geo_analysis_state_analyzer_code CHECK (analyzer_code IN ('brand', 'citation', 'sentiment')),
    CONSTRAINT ck_geo_analysis_state_status CHECK (status IN ('pending', 'running', 'success', 'failed', 'skipped'))
);


CREATE UNIQUE INDEX uq_geo_analysis_state_observation_analyzer ON geo_observation_analysis_state (observation_id, analyzer_code) WHERE observation_brand_id IS NULL;


CREATE UNIQUE INDEX uq_geo_analysis_state_brand_analyzer ON geo_observation_analysis_state (observation_id, analyzer_code, observation_brand_id) WHERE observation_brand_id IS NOT NULL;


CREATE INDEX ix_geo_observation_analysis_state_observation_brand ON geo_observation_analysis_state (observation_id, observation_brand_id);


CREATE TABLE geo_platform_insight (
    id BIGINT NOT NULL,
    run_id BIGINT NOT NULL,
    platform_code VARCHAR(32) NOT NULL,
    insight_code VARCHAR(64) NOT NULL,
    analysis_version INTEGER NOT NULL,
    status VARCHAR(20) NOT NULL,
    content_json JSONB,
    model_provider VARCHAR(100),
    model_name VARCHAR(255),
    error_code VARCHAR(64),
    error_message TEXT,
    PRIMARY KEY (id),
    CONSTRAINT ck_geo_platform_insight_id_range CHECK (id BETWEEN 100000000000 AND 999999999999),
    CONSTRAINT ck_geo_platform_insight_status CHECK (status IN ('pending', 'running', 'success', 'failed', 'skipped')),
    CONSTRAINT uq_geo_platform_insight_run_platform_code_version UNIQUE (run_id, platform_code, insight_code, analysis_version)
);


CREATE INDEX ix_geo_platform_insight_run_platform ON geo_platform_insight (run_id, platform_code);


UPDATE alembic_version SET version_num='geo_monitoring_0029' WHERE alembic_version.version_num = 'geo_monitoring_0028';


-- Running upgrade geo_monitoring_0029 -> geo_monitoring_0030

CREATE INDEX ix_geo_monitor_run_fact_eligible ON geo_monitor_run (project_id, completed_at, id) WHERE is_deleted = false AND status IN ('completed', 'partial_success') AND analysis_status IN ('completed', 'partial_success') AND fact_integrity_status = 'passed' AND completed_at IS NOT NULL;


UPDATE alembic_version SET version_num='geo_monitoring_0030' WHERE alembic_version.version_num = 'geo_monitoring_0029';


-- Running upgrade geo_monitoring_0030 -> geo_monitoring_0030_covering

CREATE INDEX ix_geo_observation_brand_obs_mentioned_ranked ON geo_observation_brand (observation_id, run_brand_scope_id, rank_no) WHERE is_mentioned = true AND rank_no IS NOT NULL;


CREATE INDEX ix_geo_analysis_state_obs_brand_status ON geo_observation_analysis_state (observation_id, status) WHERE analyzer_code = 'brand' AND observation_brand_id IS NULL;


CREATE INDEX ix_geo_analysis_state_obs_sentiment_status ON geo_observation_analysis_state (observation_id, observation_brand_id, status) WHERE analyzer_code = 'sentiment';


UPDATE alembic_version SET version_num='geo_monitoring_0030_covering' WHERE alembic_version.version_num = 'geo_monitoring_0030';


ALTER TABLE geo_observation_sentiment_phrase RENAME TO geo_brand_sentiment_phrase;


UPDATE alembic_version SET version_num='geo_monitoring_0031' WHERE alembic_version.version_num = 'geo_monitoring_0030_covering';


COMMIT;

-- Running upgrade geo_monitoring_0031 -> geo_generate_0001

ALTER TABLE geo_brand ADD COLUMN logo_oss_id VARCHAR(128);

CREATE TABLE geo_brand_material (
    id BIGSERIAL NOT NULL,
    created_at TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL,
    updated_at TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL,
    deleted_at TIMESTAMP WITHOUT TIME ZONE,
    is_deleted BOOLEAN DEFAULT false NOT NULL,
    tenant_id BIGINT,
    created_by BIGINT,
    updated_by BIGINT,
    project_id BIGINT NOT NULL,
    brand_id BIGINT NOT NULL,
    name VARCHAR(255) NOT NULL,
    material_type VARCHAR(32) NOT NULL,
    file_size_bytes BIGINT NOT NULL,
    source_url TEXT,
    oss_id VARCHAR(128),
    parsed_content TEXT,
    content_hash VARCHAR(64),
    status VARCHAR(32) DEFAULT 'pending' NOT NULL,
    error_message TEXT,
    parsed_at TIMESTAMP WITHOUT TIME ZONE,
    PRIMARY KEY (id)
);

CREATE TABLE geo_brand_kb_task (
    id BIGSERIAL NOT NULL,
    created_at TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL,
    updated_at TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL,
    deleted_at TIMESTAMP WITHOUT TIME ZONE,
    is_deleted BOOLEAN DEFAULT false NOT NULL,
    tenant_id BIGINT,
    created_by BIGINT,
    updated_by BIGINT,
    project_id BIGINT NOT NULL,
    brand_id BIGINT NOT NULL,
    task_type VARCHAR(20) NOT NULL,
    trigger_type VARCHAR(32) NOT NULL,
    trigger_id BIGINT,
    source_material_ids JSONB DEFAULT '[]' NOT NULL,
    input_hash VARCHAR(64) NOT NULL,
    status VARCHAR(20) DEFAULT 'pending' NOT NULL,
    retry_count SMALLINT DEFAULT 0 NOT NULL,
    error_message TEXT,
    completed_at TIMESTAMP WITHOUT TIME ZONE,
    PRIMARY KEY (id)
);

CREATE TABLE geo_brand_kb_item (
    id BIGSERIAL NOT NULL,
    created_at TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL,
    updated_at TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL,
    deleted_at TIMESTAMP WITHOUT TIME ZONE,
    is_deleted BOOLEAN DEFAULT false NOT NULL,
    tenant_id BIGINT,
    created_by BIGINT,
    updated_by BIGINT,
    project_id BIGINT NOT NULL,
    brand_id BIGINT NOT NULL,
    kb_key VARCHAR(128) NOT NULL,
    title VARCHAR(255) NOT NULL,
    status VARCHAR(16) DEFAULT 'empty' NOT NULL,
    update_mode VARCHAR(20) DEFAULT 'auto' NOT NULL,
    current_revision_id BIGINT,
    PRIMARY KEY (id)
);

CREATE TABLE geo_brand_kb_revision (
    id BIGSERIAL NOT NULL,
    created_at TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL,
    updated_at TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL,
    deleted_at TIMESTAMP WITHOUT TIME ZONE,
    is_deleted BOOLEAN DEFAULT false NOT NULL,
    tenant_id BIGINT,
    created_by BIGINT,
    updated_by BIGINT,
    kb_item_id BIGINT NOT NULL,
    task_id BIGINT NOT NULL,
    origin_type VARCHAR(16) NOT NULL,
    content TEXT,
    content_hash VARCHAR(64),
    status VARCHAR(16) DEFAULT 'building' NOT NULL,
    model_name VARCHAR(255),
    prompt_version VARCHAR(128),
    PRIMARY KEY (id)
);

CREATE TABLE geo_competitor_kb (
    id BIGSERIAL NOT NULL,
    created_at TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL,
    updated_at TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL,
    deleted_at TIMESTAMP WITHOUT TIME ZONE,
    is_deleted BOOLEAN DEFAULT false NOT NULL,
    tenant_id BIGINT,
    created_by BIGINT,
    updated_by BIGINT,
    project_id BIGINT NOT NULL,
    brand_id BIGINT NOT NULL,
    aliases TEXT,
    description VARCHAR(500),
    url TEXT,
    vector_content TEXT NOT NULL,
    content_hash VARCHAR(64) NOT NULL,
    PRIMARY KEY (id)
);

CREATE TABLE geo_kb_image_group (
    id BIGSERIAL NOT NULL,
    created_at TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL,
    updated_at TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL,
    deleted_at TIMESTAMP WITHOUT TIME ZONE,
    is_deleted BOOLEAN DEFAULT false NOT NULL,
    tenant_id BIGINT,
    created_by BIGINT,
    updated_by BIGINT,
    project_id BIGINT NOT NULL,
    name VARCHAR(64) NOT NULL,
    sort_order INTEGER DEFAULT 0 NOT NULL,
    PRIMARY KEY (id)
);

CREATE TABLE geo_kb_image (
    id BIGSERIAL NOT NULL,
    created_at TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL,
    updated_at TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL,
    deleted_at TIMESTAMP WITHOUT TIME ZONE,
    is_deleted BOOLEAN DEFAULT false NOT NULL,
    tenant_id BIGINT,
    created_by BIGINT,
    updated_by BIGINT,
    project_id BIGINT NOT NULL,
    brand_id BIGINT NOT NULL,
    group_id BIGINT,
    file_name VARCHAR(255) NOT NULL,
    description VARCHAR(500),
    oss_id VARCHAR(128) NOT NULL,
    sort_order INTEGER DEFAULT 0 NOT NULL,
    PRIMARY KEY (id)
);

CREATE TABLE geo_kb_link (
    id BIGSERIAL NOT NULL,
    created_at TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL,
    updated_at TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL,
    deleted_at TIMESTAMP WITHOUT TIME ZONE,
    is_deleted BOOLEAN DEFAULT false NOT NULL,
    tenant_id BIGINT,
    created_by BIGINT,
    updated_by BIGINT,
    project_id BIGINT NOT NULL,
    brand_id BIGINT NOT NULL,
    name VARCHAR(255) NOT NULL,
    url TEXT NOT NULL,
    PRIMARY KEY (id)
);

ALTER TABLE geo_brand_material ADD CONSTRAINT ck_geo_brand_material_status CHECK (status IN ('pending','parsing','ready','parse_failed','deleting','deleted','deletion_failed'));

ALTER TABLE geo_brand_material ADD CONSTRAINT ck_geo_brand_material_file_size CHECK (file_size_bytes >= 0);

ALTER TABLE geo_brand_material ADD CONSTRAINT ck_geo_brand_material_source CHECK ((source_url IS NOT NULL) OR (oss_id IS NOT NULL));

ALTER TABLE geo_brand_material ADD CONSTRAINT ck_geo_brand_material_content_hash_len CHECK (content_hash IS NULL OR length(content_hash) = 64);

CREATE INDEX ix_geo_brand_material_scope_status ON geo_brand_material (project_id, brand_id, status);

CREATE INDEX ix_geo_brand_material_brand_updated ON geo_brand_material (brand_id, updated_at);

CREATE INDEX ix_geo_brand_material_content_hash ON geo_brand_material (content_hash);

ALTER TABLE geo_brand_kb_task ADD CONSTRAINT ck_geo_brand_kb_task_task_type CHECK (task_type IN ('material_vectorize','kb_rebuild','kb_manual','competitor_vectorize'));

ALTER TABLE geo_brand_kb_task ADD CONSTRAINT ck_geo_brand_kb_task_trigger_type CHECK (trigger_type IN ('material_parsed','ai_summarize','material_deleted','manual_edited','competitor_created','competitor_updated','competitor_deleted'));

ALTER TABLE geo_brand_kb_task ADD CONSTRAINT ck_geo_brand_kb_task_status CHECK (status IN ('pending','rebuilding','vectorizing','success','failed'));

ALTER TABLE geo_brand_kb_task ADD CONSTRAINT ck_geo_brand_kb_task_retry_count CHECK (retry_count >= 0 AND retry_count <= 3);

ALTER TABLE geo_brand_kb_task ADD CONSTRAINT ck_geo_brand_kb_task_input_hash_len CHECK (length(input_hash) = 64);

CREATE INDEX ix_geo_brand_kb_task_scope_status ON geo_brand_kb_task (project_id, brand_id, task_type, status);

CREATE INDEX ix_geo_brand_kb_task_trigger ON geo_brand_kb_task (trigger_type, trigger_id);

CREATE INDEX ix_geo_brand_kb_task_created ON geo_brand_kb_task (created_at);

ALTER TABLE geo_brand_kb_item ADD CONSTRAINT uq_geo_brand_kb_item_scope_key UNIQUE (project_id, brand_id, kb_key);

ALTER TABLE geo_brand_kb_item ADD CONSTRAINT ck_geo_brand_kb_item_status CHECK (status IN ('active','empty'));

ALTER TABLE geo_brand_kb_item ADD CONSTRAINT ck_geo_brand_kb_item_update_mode CHECK (update_mode IN ('auto','manual_locked'));

CREATE INDEX ix_geo_brand_kb_item_scope_mode ON geo_brand_kb_item (project_id, brand_id, update_mode);

CREATE INDEX ix_geo_brand_kb_item_current_revision ON geo_brand_kb_item (current_revision_id);

ALTER TABLE geo_brand_kb_revision ADD CONSTRAINT ck_geo_brand_kb_revision_origin_type CHECK (origin_type IN ('ai','manual'));

ALTER TABLE geo_brand_kb_revision ADD CONSTRAINT ck_geo_brand_kb_revision_status CHECK (status IN ('building','ready','failed'));

ALTER TABLE geo_brand_kb_revision ADD CONSTRAINT ck_geo_brand_kb_revision_content_hash_len CHECK (content_hash IS NULL OR length(content_hash) = 64);

CREATE INDEX ix_geo_brand_kb_revision_item_created ON geo_brand_kb_revision (kb_item_id, created_at);

CREATE INDEX ix_geo_brand_kb_revision_task ON geo_brand_kb_revision (task_id);

CREATE UNIQUE INDEX uq_geo_brand_kb_revision_task_item_ready ON geo_brand_kb_revision (task_id, kb_item_id) WHERE status = 'ready' AND is_deleted = false;

ALTER TABLE geo_competitor_kb ADD CONSTRAINT uq_geo_competitor_kb_brand UNIQUE (brand_id);

ALTER TABLE geo_competitor_kb ADD CONSTRAINT ck_geo_competitor_kb_content_hash_len CHECK (length(content_hash) = 64);

CREATE INDEX ix_geo_competitor_kb_project ON geo_competitor_kb (project_id);

CREATE INDEX ix_geo_competitor_kb_content_hash ON geo_competitor_kb (content_hash);

CREATE INDEX ix_geo_competitor_kb_url ON geo_competitor_kb (project_id, url);

CREATE UNIQUE INDEX uq_geo_kb_image_group_project_name ON geo_kb_image_group (project_id, name) WHERE is_deleted = false;

CREATE INDEX ix_geo_kb_image_group_project_sort ON geo_kb_image_group (project_id, sort_order, id);

CREATE INDEX ix_geo_kb_image_brand_sort ON geo_kb_image (brand_id, sort_order, id);

CREATE INDEX ix_geo_kb_image_project_group ON geo_kb_image (project_id, group_id);

CREATE INDEX ix_geo_kb_image_group ON geo_kb_image (group_id);

CREATE INDEX ix_geo_kb_link_brand_updated ON geo_kb_link (brand_id, updated_at);

CREATE INDEX ix_geo_kb_link_project ON geo_kb_link (project_id);

UPDATE alembic_version SET version_num='geo_generate_0001' WHERE alembic_version.version_num = 'geo_monitoring_0031';

-- Running upgrade geo_generate_0001 -> geo_generate_0002

ALTER TABLE geo_brand_material ADD COLUMN vector_raw_id VARCHAR(64);

ALTER TABLE geo_competitor_kb ADD COLUMN vector_raw_id VARCHAR(64);

UPDATE alembic_version SET version_num='geo_generate_0002' WHERE alembic_version.version_num = 'geo_generate_0001';

-- Running upgrade geo_generate_0002 -> geo_generate_0003

ALTER TABLE geo_brand_material DROP CONSTRAINT ck_geo_brand_material_status;

ALTER TABLE geo_brand_material ADD CONSTRAINT ck_geo_brand_material_status CHECK (status IN ('pending','parsing','ready','used','parse_failed','deleting','deleted','deletion_failed'));

UPDATE alembic_version SET version_num='geo_generate_0003' WHERE alembic_version.version_num = 'geo_generate_0002';

-- Running upgrade geo_generate_0003 -> geo_generate_0004

ALTER TABLE geo_brand DROP CONSTRAINT ck_geo_brand_type;

ALTER TABLE geo_brand ADD CONSTRAINT ck_geo_brand_type CHECK (brand_type IN ('target', 'competitor', 'candidate', 'kb_competitor'));

UPDATE alembic_version SET version_num='geo_generate_0004' WHERE alembic_version.version_num = 'geo_generate_0003';

-- Running upgrade geo_generate_0004 -> geo_monitoring_0036

CREATE TABLE geo_llm_call_log (
    id BIGSERIAL NOT NULL,
    created_at TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL,
    updated_at TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL,
    deleted_at TIMESTAMP WITHOUT TIME ZONE,
    is_deleted BOOLEAN DEFAULT false NOT NULL,
    tenant_id BIGINT,
    created_by BIGINT,
    updated_by BIGINT,
    run_id BIGINT NOT NULL,
    agent_code VARCHAR(64) NOT NULL,
    platform_code VARCHAR(32),
    template_key VARCHAR(64) NOT NULL,
    request_id VARCHAR(128) NOT NULL,
    prompt_version VARCHAR(50),
    error_category VARCHAR(20) NOT NULL,
    error_message TEXT,
    rendered_prompt TEXT,
    raw_response TEXT,
    repair_attempted BOOLEAN DEFAULT false NOT NULL,
    attempts INTEGER DEFAULT '1' NOT NULL,
    prompt_tokens INTEGER,
    completion_tokens INTEGER,
    started_at TIMESTAMP WITHOUT TIME ZONE,
    finished_at TIMESTAMP WITHOUT TIME ZONE,
    PRIMARY KEY (id),
    CONSTRAINT ck_geo_llm_call_log_category CHECK (error_category IN ('timeout', 'rate_limited', 'network', 'provider', 'parse', 'validation')),
    CONSTRAINT uq_geo_llm_call_log_run_request UNIQUE (run_id, request_id)
);

CREATE INDEX ix_geo_llm_call_log_run ON geo_llm_call_log (run_id);

UPDATE alembic_version SET version_num='geo_monitoring_0036' WHERE alembic_version.version_num = 'geo_generate_0004';

-- Running upgrade geo_monitoring_0036 -> geo_monitoring_0037

ALTER TABLE geo_prompt_set ADD COLUMN schema_fingerprint VARCHAR(64);

UPDATE alembic_version SET version_num='geo_monitoring_0037' WHERE alembic_version.version_num = 'geo_monitoring_0036';

-- Running upgrade geo_monitoring_0037 -> geo_generate_0005

CREATE TABLE geo_optimization_analysis (
    id BIGSERIAL NOT NULL,
    created_at TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL,
    updated_at TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL,
    deleted_at TIMESTAMP WITHOUT TIME ZONE,
    is_deleted BOOLEAN DEFAULT false NOT NULL,
    tenant_id BIGINT,
    created_by BIGINT,
    updated_by BIGINT,
    project_id BIGINT NOT NULL,
    target_brand_id BIGINT NOT NULL,
    period_start TIMESTAMP WITHOUT TIME ZONE NOT NULL,
    period_end TIMESTAMP WITHOUT TIME ZONE NOT NULL,
    monitor_run_ids JSONB DEFAULT '[]' NOT NULL,
    status VARCHAR(16) DEFAULT 'pending' NOT NULL,
    reason_model VARCHAR(255),
    error_summary TEXT,
    started_at TIMESTAMP WITHOUT TIME ZONE,
    completed_at TIMESTAMP WITHOUT TIME ZONE,
    PRIMARY KEY (id),
    CONSTRAINT ck_geo_optimization_analysis_status CHECK (status IN ('pending','running','succeeded','failed')),
    CONSTRAINT ck_geo_optimization_analysis_period CHECK (period_end > period_start)
);

CREATE INDEX ix_geo_optimization_analysis_project_status_period ON geo_optimization_analysis (project_id, status, period_end, completed_at, id);

CREATE INDEX ix_geo_optimization_analysis_project_period ON geo_optimization_analysis (project_id, period_start, period_end);

CREATE INDEX ix_geo_optimization_analysis_status_created ON geo_optimization_analysis (status, created_at);

CREATE INDEX ix_geo_optimization_analysis_tenant_project ON geo_optimization_analysis (tenant_id, project_id);

CREATE TABLE geo_optimization_issue (
    id BIGSERIAL NOT NULL,
    created_at TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL,
    updated_at TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL,
    deleted_at TIMESTAMP WITHOUT TIME ZONE,
    is_deleted BOOLEAN DEFAULT false NOT NULL,
    tenant_id BIGINT,
    created_by BIGINT,
    updated_by BIGINT,
    analysis_id BIGINT NOT NULL,
    project_id BIGINT NOT NULL,
    prompt_id BIGINT NOT NULL,
    prompt_text TEXT NOT NULL,
    prompt_type VARCHAR(50) NOT NULL,
    prompt_type_label VARCHAR(100) NOT NULL,
    core_keyword_id BIGINT,
    core_keyword VARCHAR(100),
    contains_brand BOOLEAN NOT NULL,
    platform_results JSONB DEFAULT '[]' NOT NULL,
    reason_prompt JSONB NOT NULL,
    optimization_reason TEXT NOT NULL,
    priority VARCHAR(16) NOT NULL,
    analyzed_at TIMESTAMP WITHOUT TIME ZONE NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT ck_geo_optimization_issue_priority CHECK (priority IN ('high','medium','low')),
    CONSTRAINT uq_geo_optimization_issue_analysis_prompt UNIQUE (analysis_id, prompt_id)
);

CREATE INDEX ix_geo_optimization_issue_analysis ON geo_optimization_issue (analysis_id, id);

CREATE INDEX ix_geo_optimization_issue_project_analysis ON geo_optimization_issue (project_id, analysis_id);

CREATE INDEX ix_geo_optimization_issue_project_prompt_history ON geo_optimization_issue (project_id, prompt_id, analysis_id);

CREATE INDEX ix_geo_optimization_issue_tenant_project ON geo_optimization_issue (tenant_id, project_id);

CREATE TABLE geo_generate_article (
    id BIGSERIAL NOT NULL,
    created_at TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL,
    updated_at TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL,
    deleted_at TIMESTAMP WITHOUT TIME ZONE,
    is_deleted BOOLEAN DEFAULT false NOT NULL,
    tenant_id BIGINT,
    created_by BIGINT,
    updated_by BIGINT,
    project_id BIGINT NOT NULL,
    target_brand_id BIGINT NOT NULL,
    optimization_analysis_id BIGINT NOT NULL,
    optimization_issue_ids JSONB DEFAULT '[]' NOT NULL,
    optimization_snapshot JSONB NOT NULL,
    publication_source JSONB NOT NULL,
    adapted_platform JSONB DEFAULT '[]' NOT NULL,
    article_type JSONB NOT NULL,
    image JSONB DEFAULT '[]' NOT NULL,
    status VARCHAR(16) DEFAULT 'pending' NOT NULL,
    title VARCHAR(500),
    content_markdown TEXT,
    error_message TEXT,
    generation_started_at TIMESTAMP WITHOUT TIME ZONE,
    generation_completed_at TIMESTAMP WITHOUT TIME ZONE,
    PRIMARY KEY (id),
    CONSTRAINT ck_geo_generate_article_status CHECK (status IN ('pending','generating','completed','failed'))
);

CREATE INDEX ix_geo_generate_article_project_created ON geo_generate_article (project_id, created_at, id);

CREATE INDEX ix_geo_generate_article_project_status_created ON geo_generate_article (project_id, status, created_at, id);

CREATE INDEX ix_geo_generate_article_analysis ON geo_generate_article (optimization_analysis_id, id);

CREATE INDEX ix_geo_generate_article_tenant_project ON geo_generate_article (tenant_id, project_id);

CREATE TABLE geo_skeleton_analysis_run (
    id BIGSERIAL NOT NULL,
    created_at TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL,
    updated_at TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL,
    deleted_at TIMESTAMP WITHOUT TIME ZONE,
    is_deleted BOOLEAN DEFAULT false NOT NULL,
    tenant_id BIGINT,
    created_by BIGINT,
    updated_by BIGINT,
    project_id BIGINT NOT NULL,
    status VARCHAR(20) DEFAULT 'pending' NOT NULL,
    window_start TIMESTAMP WITHOUT TIME ZONE NOT NULL,
    window_end TIMESTAMP WITHOUT TIME ZONE NOT NULL,
    top_n INTEGER NOT NULL,
    params JSONB,
    source_count INTEGER DEFAULT '0' NOT NULL,
    url_total INTEGER DEFAULT '0' NOT NULL,
    url_classified INTEGER DEFAULT '0' NOT NULL,
    url_classification_failed INTEGER DEFAULT '0' NOT NULL,
    combo_total INTEGER DEFAULT '0' NOT NULL,
    combo_succeeded INTEGER DEFAULT '0' NOT NULL,
    combo_skipped INTEGER DEFAULT '0' NOT NULL,
    error_message TEXT,
    started_at TIMESTAMP WITHOUT TIME ZONE,
    completed_at TIMESTAMP WITHOUT TIME ZONE,
    PRIMARY KEY (id),
    CONSTRAINT ck_geo_skeleton_analysis_run_status CHECK (status IN ('pending','running','succeeded','partial_success','failed'))
);

CREATE INDEX ix_geo_skeleton_analysis_run_project_status ON geo_skeleton_analysis_run (project_id, status);

CREATE INDEX ix_geo_skeleton_analysis_run_project_created ON geo_skeleton_analysis_run (project_id, created_at);

CREATE TABLE geo_skeleton_url_classification (
    id BIGSERIAL NOT NULL,
    created_at TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL,
    updated_at TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL,
    deleted_at TIMESTAMP WITHOUT TIME ZONE,
    is_deleted BOOLEAN DEFAULT false NOT NULL,
    tenant_id BIGINT,
    created_by BIGINT,
    updated_by BIGINT,
    run_id BIGINT NOT NULL,
    project_id BIGINT NOT NULL,
    normalized_domain VARCHAR(255) NOT NULL,
    site_name VARCHAR(255),
    url TEXT NOT NULL,
    normalized_url TEXT NOT NULL,
    url_hash VARCHAR(64) NOT NULL,
    title VARCHAR(500),
    article_type_code VARCHAR(64),
    citation_count INTEGER DEFAULT '0' NOT NULL,
    ai_platform_counts JSONB,
    quoted_texts JSONB,
    model_name VARCHAR(128),
    classification_prompt_version INTEGER DEFAULT '1' NOT NULL,
    fetch_status VARCHAR(20) DEFAULT 'not_attempted' NOT NULL,
    fetch_method VARCHAR(20),
    fetch_error VARCHAR(64),
    PRIMARY KEY (id),
    CONSTRAINT ck_geo_skeleton_url_classification_fetch_status CHECK (fetch_status IN ('not_attempted','succeeded','skipped')),
    CONSTRAINT ck_geo_skeleton_url_classification_fetch_method CHECK (fetch_status != 'succeeded' OR fetch_method IS NOT NULL),
    CONSTRAINT uq_geo_skeleton_url_classification_run_url_hash UNIQUE (run_id, url_hash)
);

CREATE INDEX ix_geo_skeleton_url_classification_run_domain_type ON geo_skeleton_url_classification (run_id, normalized_domain, article_type_code);

CREATE INDEX ix_geo_skeleton_url_classification_project_domain ON geo_skeleton_url_classification (project_id, normalized_domain);

CREATE INDEX ix_geo_skeleton_url_classification_project_url_hash ON geo_skeleton_url_classification (project_id, url_hash);

CREATE TABLE geo_skeleton_article_guide (
    id BIGSERIAL NOT NULL,
    created_at TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL,
    updated_at TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL,
    deleted_at TIMESTAMP WITHOUT TIME ZONE,
    is_deleted BOOLEAN DEFAULT false NOT NULL,
    tenant_id BIGINT,
    created_by BIGINT,
    updated_by BIGINT,
    run_id BIGINT NOT NULL,
    project_id BIGINT NOT NULL,
    normalized_domain VARCHAR(255) NOT NULL,
    site_name VARCHAR(255),
    article_type_code VARCHAR(64) NOT NULL,
    article_type_name VARCHAR(64) NOT NULL,
    status VARCHAR(20) NOT NULL,
    skip_reason TEXT,
    url_count INTEGER DEFAULT '0' NOT NULL,
    citation_count INTEGER DEFAULT '0' NOT NULL,
    ai_platform_counts JSONB,
    fetch_total INTEGER,
    fetch_attempted INTEGER,
    fetch_succeeded INTEGER,
    fetch_skipped INTEGER,
    fetch_method_counts JSONB,
    guide_markdown TEXT,
    model_name VARCHAR(128),
    prompt_version INTEGER DEFAULT '1' NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT ck_geo_skeleton_article_guide_status CHECK (status IN ('succeeded','skipped')),
    CONSTRAINT uq_geo_skeleton_article_guide_run_domain_type UNIQUE (run_id, normalized_domain, article_type_code)
);

CREATE INDEX ix_geo_skeleton_article_guide_project_domain_type ON geo_skeleton_article_guide (project_id, normalized_domain, article_type_code);

UPDATE alembic_version SET version_num='geo_generate_0005' WHERE alembic_version.version_num = 'geo_monitoring_0037';

-- Running upgrade geo_generate_0005 -> geo_monitoring_0038

DROP TABLE geo_llm_call_log;

CREATE TABLE geo_llm_call_log (
    id BIGSERIAL NOT NULL,
    created_at TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL,
    updated_at TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL,
    deleted_at TIMESTAMP WITHOUT TIME ZONE,
    is_deleted BOOLEAN DEFAULT false NOT NULL,
    tenant_id BIGINT,
    created_by BIGINT,
    updated_by BIGINT,
    call_id VARCHAR(36) NOT NULL,
    request_id VARCHAR(128) NOT NULL,
    source VARCHAR(64) NOT NULL,
    operation VARCHAR(64) NOT NULL,
    biz_type VARCHAR(64),
    biz_id VARCHAR(128),
    project_id BIGINT,
    run_id BIGINT,
    platform_code VARCHAR(32),
    provider VARCHAR(64),
    model VARCHAR(128),
    template_key VARCHAR(64),
    prompt_version VARCHAR(50),
    failure_stage VARCHAR(20) NOT NULL,
    error_category VARCHAR(20) NOT NULL,
    error_code VARCHAR(64),
    error_message TEXT,
    rendered_prompt TEXT,
    raw_response TEXT,
    attempts INTEGER DEFAULT '0' NOT NULL,
    repair_attempted BOOLEAN DEFAULT false NOT NULL,
    prompt_tokens INTEGER,
    completion_tokens INTEGER,
    started_at TIMESTAMP WITHOUT TIME ZONE,
    finished_at TIMESTAMP WITHOUT TIME ZONE,
    PRIMARY KEY (id),
    CONSTRAINT ck_geo_llm_call_log_stage CHECK (failure_stage IN ('setup', 'invoke', 'parse')),
    CONSTRAINT ck_geo_llm_call_log_category CHECK (error_category IN ('config', 'initialization', 'timeout', 'rate_limited', 'network', 'provider', 'parse', 'validation', 'unknown')),
    CONSTRAINT uq_geo_llm_call_log_call_id UNIQUE (call_id)
);

CREATE INDEX ix_geo_llm_call_log_run ON geo_llm_call_log (run_id);

CREATE INDEX ix_geo_llm_call_log_project ON geo_llm_call_log (project_id);

CREATE INDEX ix_geo_llm_call_log_tenant_source_created ON geo_llm_call_log (tenant_id, source, created_at);

CREATE INDEX ix_geo_llm_call_log_tenant_biz_created ON geo_llm_call_log (tenant_id, biz_type, biz_id, created_at);

UPDATE alembic_version SET version_num='geo_monitoring_0038' WHERE alembic_version.version_num = 'geo_generate_0005';

-- Running upgrade geo_monitoring_0038 -> geo_monitoring_0039

DROP INDEX uq_geo_monitor_schedule_project_name;

CREATE UNIQUE INDEX uq_geo_monitor_schedule_project_name ON geo_monitor_schedule (project_id, name) WHERE is_deleted = false;

UPDATE alembic_version SET version_num='geo_monitoring_0039' WHERE alembic_version.version_num = 'geo_monitoring_0038';

-- Running upgrade geo_monitoring_0039 -> geo_monitoring_0040

ALTER TABLE geo_llm_call_log ADD COLUMN initial_parse_error TEXT;

ALTER TABLE geo_llm_call_log ADD COLUMN repair_raw_response TEXT;

ALTER TABLE geo_llm_call_log ADD COLUMN repair_parse_error TEXT;

UPDATE alembic_version SET version_num='geo_monitoring_0040' WHERE alembic_version.version_num = 'geo_monitoring_0039';

-- Running upgrade geo_monitoring_0040 -> geo_generate_0006

ALTER TABLE geo_generate_article RENAME error_message TO error_summary;

ALTER TABLE geo_generate_article ALTER COLUMN error_summary TYPE JSONB USING CASE WHEN error_summary IS NULL OR btrim(error_summary) = '' THEN NULL ELSE jsonb_build_object('message', left(error_summary, 500), 'detail', NULL, 'stage', NULL, 'exc_type', NULL) END;

ALTER TABLE geo_skeleton_analysis_run RENAME error_message TO error_summary;

ALTER TABLE geo_skeleton_analysis_run ALTER COLUMN error_summary TYPE JSONB USING CASE WHEN error_summary IS NULL OR btrim(error_summary) = '' THEN NULL ELSE jsonb_build_object('message', left(error_summary, 500), 'detail', NULL, 'stage', NULL, 'exc_type', NULL) END;

ALTER TABLE geo_optimization_analysis ALTER COLUMN error_summary TYPE JSONB USING CASE WHEN error_summary IS NULL OR btrim(error_summary) = '' THEN NULL ELSE jsonb_build_object('message', left(error_summary, 500), 'detail', NULL, 'stage', NULL, 'exc_type', NULL) END;

UPDATE alembic_version SET version_num='geo_generate_0006' WHERE alembic_version.version_num = 'geo_monitoring_0040';

-- Running upgrade geo_generate_0006 -> geo_monitoring_0041

ALTER TABLE geo_observation_citation ADD COLUMN url_match_version INTEGER;

ALTER TABLE geo_observation_citation ADD COLUMN url_match_hash VARCHAR(64);

CREATE TABLE geo_tracked_work (
    id BIGSERIAL NOT NULL,
    created_at TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL,
    updated_at TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL,
    deleted_at TIMESTAMP WITHOUT TIME ZONE,
    is_deleted BOOLEAN DEFAULT false NOT NULL,
    tenant_id BIGINT,
    created_by BIGINT,
    updated_by BIGINT,
    project_id BIGINT NOT NULL,
    title VARCHAR(255) NOT NULL,
    source_url TEXT NOT NULL,
    normalized_url TEXT NOT NULL,
    url_match_version INTEGER DEFAULT '1' NOT NULL,
    url_match_hash VARCHAR(64) NOT NULL,
    normalized_domain VARCHAR(255) NOT NULL,
    source_name VARCHAR(255),
    source_type VARCHAR(50) DEFAULT 'other' NOT NULL,
    source_classifier_version VARCHAR(50),
    published_at TIMESTAMP WITHOUT TIME ZONE,
    published_at_source VARCHAR(20),
    link_status VARCHAR(20) DEFAULT 'checking' NOT NULL,
    last_http_status INTEGER,
    last_checked_at TIMESTAMP WITHOUT TIME ZONE,
    next_check_at TIMESTAMP WITHOUT TIME ZONE,
    link_check_dispatch_token VARCHAR(32),
    consecutive_failures INTEGER DEFAULT '0' NOT NULL,
    check_error_code VARCHAR(64),
    resolved_url TEXT,
    canonical_url TEXT,
    PRIMARY KEY (id),
    CONSTRAINT ck_geo_tracked_work_link_status CHECK (link_status IN ('checking', 'normal', 'invalid', 'unknown')),
    CONSTRAINT ck_geo_tracked_work_source_type CHECK (source_type IN ('ota_travel', 'government_official', 'enterprise_official', 'news_media', 'content_social', 'local_life', 'encyclopedia_qa', 'other')),
    CONSTRAINT ck_geo_tracked_work_published_at_source CHECK (published_at_source IS NULL OR published_at_source IN ('json_ld', 'open_graph', 'html_meta', 'article_record')),
    CONSTRAINT ck_geo_tracked_work_match_version CHECK (url_match_version > 0),
    CONSTRAINT ck_geo_tracked_work_consecutive_failures CHECK (consecutive_failures >= 0)
);

CREATE UNIQUE INDEX uq_geo_tracked_work_active_url_hash ON geo_tracked_work (project_id, url_match_version, url_match_hash) WHERE is_deleted = false;

CREATE INDEX ix_geo_tracked_work_project_created ON geo_tracked_work (project_id, is_deleted, created_at, id);

CREATE INDEX ix_geo_tracked_work_project_status_created ON geo_tracked_work (project_id, link_status, is_deleted, created_at);

CREATE INDEX ix_geo_tracked_work_project_domain ON geo_tracked_work (project_id, normalized_domain, is_deleted);

CREATE INDEX ix_geo_tracked_work_recheck ON geo_tracked_work (next_check_at, id) WHERE is_deleted = false;

CREATE TABLE geo_tracked_work_url_alias (
    id BIGSERIAL NOT NULL,
    created_at TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL,
    updated_at TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL,
    deleted_at TIMESTAMP WITHOUT TIME ZONE,
    is_deleted BOOLEAN DEFAULT false NOT NULL,
    tenant_id BIGINT,
    created_by BIGINT,
    updated_by BIGINT,
    project_id BIGINT NOT NULL,
    work_id BIGINT NOT NULL,
    alias_type VARCHAR(20) NOT NULL,
    url TEXT NOT NULL,
    normalized_url TEXT NOT NULL,
    url_match_version INTEGER DEFAULT '1' NOT NULL,
    url_match_hash VARCHAR(64) NOT NULL,
    discovered_at TIMESTAMP WITHOUT TIME ZONE NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT ck_geo_tracked_work_alias_type CHECK (alias_type IN ('submitted', 'redirect', 'canonical')),
    CONSTRAINT ck_geo_tracked_work_alias_match_version CHECK (url_match_version > 0)
);

CREATE UNIQUE INDEX uq_geo_tracked_work_alias_active_hash ON geo_tracked_work_url_alias (project_id, url_match_version, url_match_hash) WHERE is_deleted = false;

CREATE INDEX ix_geo_tracked_work_alias_work ON geo_tracked_work_url_alias (work_id, is_deleted, alias_type, id);

CREATE INDEX ix_geo_tracked_work_alias_match ON geo_tracked_work_url_alias (project_id, url_match_version, url_match_hash, work_id) WHERE is_deleted = false;

UPDATE alembic_version SET version_num='geo_monitoring_0041' WHERE alembic_version.version_num = 'geo_generate_0006';

-- Running upgrade geo_monitoring_0041 -> geo_monitoring_0042

COMMIT;

SET lock_timeout = '3s';

SET statement_timeout = '30min';

DROP INDEX CONCURRENTLY IF EXISTS ix_geo_tracked_work_recheck_nulls_first;

CREATE INDEX CONCURRENTLY ix_geo_tracked_work_recheck_nulls_first ON geo_tracked_work (next_check_at ASC NULLS FIRST, id) WHERE is_deleted = false;

DROP INDEX CONCURRENTLY IF EXISTS ix_geo_tracked_work_recheck;

ALTER INDEX ix_geo_tracked_work_recheck_nulls_first RENAME TO ix_geo_tracked_work_recheck;

DROP INDEX CONCURRENTLY IF EXISTS ix_geo_observation_citation_match_hash_observation;

CREATE INDEX CONCURRENTLY ix_geo_observation_citation_match_hash_observation ON geo_observation_citation (url_match_version, url_match_hash, observation_id) WHERE is_citation = true AND url_match_hash IS NOT NULL;

DROP INDEX CONCURRENTLY IF EXISTS ix_geo_observation_citation_legacy_url_observation;

CREATE INDEX CONCURRENTLY ix_geo_observation_citation_legacy_url_observation ON geo_observation_citation (substr(normalized_url, 1, 256), observation_id) WHERE is_citation = true AND url_match_version IS NULL AND url_match_hash IS NULL AND normalized_url IS NOT NULL;

RESET statement_timeout;

RESET lock_timeout;

BEGIN;

UPDATE alembic_version SET version_num='geo_monitoring_0042' WHERE alembic_version.version_num = 'geo_monitoring_0041';

-- Running upgrade geo_monitoring_0042 -> geo_generate_0007

-- geo_generate_0007 skips pending/running run guard in offline SQL mode; run this migration online to refuse in-progress skeleton runs.

ALTER TABLE geo_skeleton_analysis_run ADD COLUMN combo_failed INTEGER DEFAULT '0' NOT NULL;

ALTER TABLE geo_skeleton_analysis_run ADD CONSTRAINT ck_geo_skeleton_analysis_run_counters CHECK (source_count >= 0 AND url_total >= 0 AND url_classified >= 0 AND url_classification_failed >= 0 AND url_classified + url_classification_failed <= url_total AND combo_total >= 0 AND combo_succeeded >= 0 AND combo_skipped >= 0 AND combo_failed >= 0 AND combo_succeeded + combo_skipped + combo_failed <= combo_total);

CREATE TABLE geo_skeleton_task (
    id BIGSERIAL NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    deleted_at TIMESTAMP WITH TIME ZONE,
    is_deleted BOOLEAN DEFAULT false NOT NULL,
    tenant_id BIGINT,
    created_by BIGINT,
    updated_by BIGINT,
    run_id BIGINT NOT NULL,
    project_id BIGINT NOT NULL,
    kind VARCHAR(32) NOT NULL,
    normalized_domain VARCHAR(255) NOT NULL,
    article_type_code VARCHAR(64),
    site_name VARCHAR(255),
    article_type_name VARCHAR(64),
    input_snapshot JSONB NOT NULL,
    status VARCHAR(16) DEFAULT 'pending' NOT NULL,
    attempt_count SMALLINT DEFAULT '0' NOT NULL,
    dispatch_attempt_count INTEGER DEFAULT '0' NOT NULL,
    dispatched_at TIMESTAMP WITH TIME ZONE,
    next_dispatch_at TIMESTAMP WITH TIME ZONE,
    lease_expires_at TIMESTAMP WITH TIME ZONE,
    error_summary JSONB,
    started_at TIMESTAMP WITH TIME ZONE,
    completed_at TIMESTAMP WITH TIME ZONE,
    PRIMARY KEY (id),
    CONSTRAINT ck_geo_skeleton_task_kind CHECK (kind IN ('classification','combo')),
    CONSTRAINT ck_geo_skeleton_task_article_type_by_kind CHECK ((kind = 'classification' AND article_type_code IS NULL) OR (kind = 'combo' AND article_type_code IS NOT NULL)),
    CONSTRAINT ck_geo_skeleton_task_status CHECK (status IN ('pending','running','succeeded','failed'))
);

CREATE UNIQUE INDEX uq_geo_skeleton_task_classification_domain ON geo_skeleton_task (run_id, normalized_domain) WHERE kind = 'classification' AND is_deleted = false;

CREATE UNIQUE INDEX uq_geo_skeleton_task_combo_domain_type ON geo_skeleton_task (run_id, normalized_domain, article_type_code) WHERE kind = 'combo' AND is_deleted = false;

CREATE INDEX ix_geo_skeleton_task_run_kind_status ON geo_skeleton_task (run_id, kind, status, id);

CREATE INDEX ix_geo_skeleton_task_dispatch_due ON geo_skeleton_task (status, next_dispatch_at, id);

CREATE INDEX ix_geo_skeleton_task_lease_due ON geo_skeleton_task (status, lease_expires_at, id);

CREATE INDEX ix_geo_skeleton_task_tenant_project ON geo_skeleton_task (tenant_id, project_id);

UPDATE alembic_version SET version_num='geo_generate_0007' WHERE alembic_version.version_num = 'geo_monitoring_0042';

-- Running upgrade geo_generate_0007 -> geo_monitoring_0043

-- geo_monitoring_0043 precheck requires online execution against sc_geo

ALTER TABLE "sc_geo"."geo_brand_kb_item" ALTER COLUMN "created_at" TYPE TIMESTAMP WITH TIME ZONE USING "created_at" AT TIME ZONE 'Asia/Shanghai';

ALTER TABLE "sc_geo"."geo_brand_kb_item" ALTER COLUMN "updated_at" TYPE TIMESTAMP WITH TIME ZONE USING "updated_at" AT TIME ZONE 'Asia/Shanghai';

ALTER TABLE "sc_geo"."geo_brand_kb_item" ALTER COLUMN "deleted_at" TYPE TIMESTAMP WITH TIME ZONE USING "deleted_at" AT TIME ZONE 'Asia/Shanghai';

ALTER TABLE "sc_geo"."geo_brand_kb_revision" ALTER COLUMN "created_at" TYPE TIMESTAMP WITH TIME ZONE USING "created_at" AT TIME ZONE 'Asia/Shanghai';

ALTER TABLE "sc_geo"."geo_brand_kb_revision" ALTER COLUMN "updated_at" TYPE TIMESTAMP WITH TIME ZONE USING "updated_at" AT TIME ZONE 'Asia/Shanghai';

ALTER TABLE "sc_geo"."geo_brand_kb_revision" ALTER COLUMN "deleted_at" TYPE TIMESTAMP WITH TIME ZONE USING "deleted_at" AT TIME ZONE 'Asia/Shanghai';

ALTER TABLE "sc_geo"."geo_brand_kb_task" ALTER COLUMN "created_at" TYPE TIMESTAMP WITH TIME ZONE USING "created_at" AT TIME ZONE 'Asia/Shanghai';

ALTER TABLE "sc_geo"."geo_brand_kb_task" ALTER COLUMN "updated_at" TYPE TIMESTAMP WITH TIME ZONE USING "updated_at" AT TIME ZONE 'Asia/Shanghai';

ALTER TABLE "sc_geo"."geo_brand_kb_task" ALTER COLUMN "deleted_at" TYPE TIMESTAMP WITH TIME ZONE USING "deleted_at" AT TIME ZONE 'Asia/Shanghai';

ALTER TABLE "sc_geo"."geo_brand_kb_task" ALTER COLUMN "completed_at" TYPE TIMESTAMP WITH TIME ZONE USING "completed_at" AT TIME ZONE 'Asia/Shanghai';

ALTER TABLE "sc_geo"."geo_brand_material" ALTER COLUMN "created_at" TYPE TIMESTAMP WITH TIME ZONE USING "created_at" AT TIME ZONE 'Asia/Shanghai';

ALTER TABLE "sc_geo"."geo_brand_material" ALTER COLUMN "updated_at" TYPE TIMESTAMP WITH TIME ZONE USING "updated_at" AT TIME ZONE 'Asia/Shanghai';

ALTER TABLE "sc_geo"."geo_brand_material" ALTER COLUMN "deleted_at" TYPE TIMESTAMP WITH TIME ZONE USING "deleted_at" AT TIME ZONE 'Asia/Shanghai';

ALTER TABLE "sc_geo"."geo_brand_material" ALTER COLUMN "parsed_at" TYPE TIMESTAMP WITH TIME ZONE USING "parsed_at" AT TIME ZONE 'Asia/Shanghai';

ALTER TABLE "sc_geo"."geo_collection_attempt" ALTER COLUMN "started_at" TYPE TIMESTAMP WITH TIME ZONE USING "started_at" AT TIME ZONE 'Asia/Shanghai';

ALTER TABLE "sc_geo"."geo_collection_attempt" ALTER COLUMN "finished_at" TYPE TIMESTAMP WITH TIME ZONE USING "finished_at" AT TIME ZONE 'Asia/Shanghai';

ALTER TABLE "sc_geo"."geo_competitor_kb" ALTER COLUMN "created_at" TYPE TIMESTAMP WITH TIME ZONE USING "created_at" AT TIME ZONE 'Asia/Shanghai';

ALTER TABLE "sc_geo"."geo_competitor_kb" ALTER COLUMN "updated_at" TYPE TIMESTAMP WITH TIME ZONE USING "updated_at" AT TIME ZONE 'Asia/Shanghai';

ALTER TABLE "sc_geo"."geo_competitor_kb" ALTER COLUMN "deleted_at" TYPE TIMESTAMP WITH TIME ZONE USING "deleted_at" AT TIME ZONE 'Asia/Shanghai';

ALTER TABLE "sc_geo"."geo_generate_article" ALTER COLUMN "created_at" TYPE TIMESTAMP WITH TIME ZONE USING "created_at" AT TIME ZONE 'Asia/Shanghai';

ALTER TABLE "sc_geo"."geo_generate_article" ALTER COLUMN "updated_at" TYPE TIMESTAMP WITH TIME ZONE USING "updated_at" AT TIME ZONE 'Asia/Shanghai';

ALTER TABLE "sc_geo"."geo_generate_article" ALTER COLUMN "deleted_at" TYPE TIMESTAMP WITH TIME ZONE USING "deleted_at" AT TIME ZONE 'Asia/Shanghai';

ALTER TABLE "sc_geo"."geo_generate_article" ALTER COLUMN "generation_started_at" TYPE TIMESTAMP WITH TIME ZONE USING "generation_started_at" AT TIME ZONE 'Asia/Shanghai';

ALTER TABLE "sc_geo"."geo_generate_article" ALTER COLUMN "generation_completed_at" TYPE TIMESTAMP WITH TIME ZONE USING "generation_completed_at" AT TIME ZONE 'Asia/Shanghai';

ALTER TABLE "sc_geo"."geo_id_segment" ALTER COLUMN "updated_at" TYPE TIMESTAMP WITH TIME ZONE USING "updated_at" AT TIME ZONE 'Asia/Shanghai';

ALTER TABLE "sc_geo"."geo_kb_image" ALTER COLUMN "created_at" TYPE TIMESTAMP WITH TIME ZONE USING "created_at" AT TIME ZONE 'Asia/Shanghai';

ALTER TABLE "sc_geo"."geo_kb_image" ALTER COLUMN "updated_at" TYPE TIMESTAMP WITH TIME ZONE USING "updated_at" AT TIME ZONE 'Asia/Shanghai';

ALTER TABLE "sc_geo"."geo_kb_image" ALTER COLUMN "deleted_at" TYPE TIMESTAMP WITH TIME ZONE USING "deleted_at" AT TIME ZONE 'Asia/Shanghai';

ALTER TABLE "sc_geo"."geo_kb_image_group" ALTER COLUMN "created_at" TYPE TIMESTAMP WITH TIME ZONE USING "created_at" AT TIME ZONE 'Asia/Shanghai';

ALTER TABLE "sc_geo"."geo_kb_image_group" ALTER COLUMN "updated_at" TYPE TIMESTAMP WITH TIME ZONE USING "updated_at" AT TIME ZONE 'Asia/Shanghai';

ALTER TABLE "sc_geo"."geo_kb_image_group" ALTER COLUMN "deleted_at" TYPE TIMESTAMP WITH TIME ZONE USING "deleted_at" AT TIME ZONE 'Asia/Shanghai';

ALTER TABLE "sc_geo"."geo_kb_link" ALTER COLUMN "created_at" TYPE TIMESTAMP WITH TIME ZONE USING "created_at" AT TIME ZONE 'Asia/Shanghai';

ALTER TABLE "sc_geo"."geo_kb_link" ALTER COLUMN "updated_at" TYPE TIMESTAMP WITH TIME ZONE USING "updated_at" AT TIME ZONE 'Asia/Shanghai';

ALTER TABLE "sc_geo"."geo_kb_link" ALTER COLUMN "deleted_at" TYPE TIMESTAMP WITH TIME ZONE USING "deleted_at" AT TIME ZONE 'Asia/Shanghai';

ALTER TABLE "sc_geo"."geo_llm_call_log" ALTER COLUMN "created_at" TYPE TIMESTAMP WITH TIME ZONE USING "created_at" AT TIME ZONE 'Asia/Shanghai';

ALTER TABLE "sc_geo"."geo_llm_call_log" ALTER COLUMN "updated_at" TYPE TIMESTAMP WITH TIME ZONE USING "updated_at" AT TIME ZONE 'Asia/Shanghai';

ALTER TABLE "sc_geo"."geo_llm_call_log" ALTER COLUMN "deleted_at" TYPE TIMESTAMP WITH TIME ZONE USING "deleted_at" AT TIME ZONE 'Asia/Shanghai';

ALTER TABLE "sc_geo"."geo_llm_call_log" ALTER COLUMN "started_at" TYPE TIMESTAMP WITH TIME ZONE USING "started_at" AT TIME ZONE 'Asia/Shanghai';

ALTER TABLE "sc_geo"."geo_llm_call_log" ALTER COLUMN "finished_at" TYPE TIMESTAMP WITH TIME ZONE USING "finished_at" AT TIME ZONE 'Asia/Shanghai';

ALTER TABLE "sc_geo"."geo_monitor_run" ALTER COLUMN "fact_integrity_checked_at" TYPE TIMESTAMP WITH TIME ZONE USING "fact_integrity_checked_at" AT TIME ZONE 'Asia/Shanghai';

ALTER TABLE "sc_geo"."geo_observation" ALTER COLUMN "collected_at" TYPE TIMESTAMP WITH TIME ZONE USING "collected_at" AT TIME ZONE 'Asia/Shanghai';

ALTER TABLE "sc_geo"."geo_observation_analysis_state" ALTER COLUMN "started_at" TYPE TIMESTAMP WITH TIME ZONE USING "started_at" AT TIME ZONE 'Asia/Shanghai';

ALTER TABLE "sc_geo"."geo_observation_analysis_state" ALTER COLUMN "finished_at" TYPE TIMESTAMP WITH TIME ZONE USING "finished_at" AT TIME ZONE 'Asia/Shanghai';

ALTER TABLE "sc_geo"."geo_optimization_analysis" ALTER COLUMN "created_at" TYPE TIMESTAMP WITH TIME ZONE USING "created_at" AT TIME ZONE 'Asia/Shanghai';

ALTER TABLE "sc_geo"."geo_optimization_analysis" ALTER COLUMN "updated_at" TYPE TIMESTAMP WITH TIME ZONE USING "updated_at" AT TIME ZONE 'Asia/Shanghai';

ALTER TABLE "sc_geo"."geo_optimization_analysis" ALTER COLUMN "deleted_at" TYPE TIMESTAMP WITH TIME ZONE USING "deleted_at" AT TIME ZONE 'Asia/Shanghai';

ALTER TABLE "sc_geo"."geo_optimization_analysis" ALTER COLUMN "period_start" TYPE TIMESTAMP WITH TIME ZONE USING "period_start" AT TIME ZONE 'Asia/Shanghai';

ALTER TABLE "sc_geo"."geo_optimization_analysis" ALTER COLUMN "period_end" TYPE TIMESTAMP WITH TIME ZONE USING "period_end" AT TIME ZONE 'Asia/Shanghai';

ALTER TABLE "sc_geo"."geo_optimization_analysis" ALTER COLUMN "started_at" TYPE TIMESTAMP WITH TIME ZONE USING "started_at" AT TIME ZONE 'Asia/Shanghai';

ALTER TABLE "sc_geo"."geo_optimization_analysis" ALTER COLUMN "completed_at" TYPE TIMESTAMP WITH TIME ZONE USING "completed_at" AT TIME ZONE 'Asia/Shanghai';

ALTER TABLE "sc_geo"."geo_optimization_issue" ALTER COLUMN "created_at" TYPE TIMESTAMP WITH TIME ZONE USING "created_at" AT TIME ZONE 'Asia/Shanghai';

ALTER TABLE "sc_geo"."geo_optimization_issue" ALTER COLUMN "updated_at" TYPE TIMESTAMP WITH TIME ZONE USING "updated_at" AT TIME ZONE 'Asia/Shanghai';

ALTER TABLE "sc_geo"."geo_optimization_issue" ALTER COLUMN "deleted_at" TYPE TIMESTAMP WITH TIME ZONE USING "deleted_at" AT TIME ZONE 'Asia/Shanghai';

ALTER TABLE "sc_geo"."geo_optimization_issue" ALTER COLUMN "analyzed_at" TYPE TIMESTAMP WITH TIME ZONE USING "analyzed_at" AT TIME ZONE 'Asia/Shanghai';

ALTER TABLE "sc_geo"."geo_report" ALTER COLUMN "period_start" TYPE TIMESTAMP WITH TIME ZONE USING "period_start" AT TIME ZONE 'Asia/Shanghai';

ALTER TABLE "sc_geo"."geo_report" ALTER COLUMN "period_end" TYPE TIMESTAMP WITH TIME ZONE USING "period_end" AT TIME ZONE 'Asia/Shanghai';

ALTER TABLE "sc_geo"."geo_skeleton_analysis_run" ALTER COLUMN "created_at" TYPE TIMESTAMP WITH TIME ZONE USING "created_at" AT TIME ZONE 'Asia/Shanghai';

ALTER TABLE "sc_geo"."geo_skeleton_analysis_run" ALTER COLUMN "updated_at" TYPE TIMESTAMP WITH TIME ZONE USING "updated_at" AT TIME ZONE 'Asia/Shanghai';

ALTER TABLE "sc_geo"."geo_skeleton_analysis_run" ALTER COLUMN "deleted_at" TYPE TIMESTAMP WITH TIME ZONE USING "deleted_at" AT TIME ZONE 'Asia/Shanghai';

ALTER TABLE "sc_geo"."geo_skeleton_analysis_run" ALTER COLUMN "window_start" TYPE TIMESTAMP WITH TIME ZONE USING "window_start" AT TIME ZONE 'Asia/Shanghai';

ALTER TABLE "sc_geo"."geo_skeleton_analysis_run" ALTER COLUMN "window_end" TYPE TIMESTAMP WITH TIME ZONE USING "window_end" AT TIME ZONE 'Asia/Shanghai';

ALTER TABLE "sc_geo"."geo_skeleton_analysis_run" ALTER COLUMN "started_at" TYPE TIMESTAMP WITH TIME ZONE USING "started_at" AT TIME ZONE 'Asia/Shanghai';

ALTER TABLE "sc_geo"."geo_skeleton_analysis_run" ALTER COLUMN "completed_at" TYPE TIMESTAMP WITH TIME ZONE USING "completed_at" AT TIME ZONE 'Asia/Shanghai';

ALTER TABLE "sc_geo"."geo_skeleton_article_guide" ALTER COLUMN "created_at" TYPE TIMESTAMP WITH TIME ZONE USING "created_at" AT TIME ZONE 'Asia/Shanghai';

ALTER TABLE "sc_geo"."geo_skeleton_article_guide" ALTER COLUMN "updated_at" TYPE TIMESTAMP WITH TIME ZONE USING "updated_at" AT TIME ZONE 'Asia/Shanghai';

ALTER TABLE "sc_geo"."geo_skeleton_article_guide" ALTER COLUMN "deleted_at" TYPE TIMESTAMP WITH TIME ZONE USING "deleted_at" AT TIME ZONE 'Asia/Shanghai';

ALTER TABLE "sc_geo"."geo_skeleton_url_classification" ALTER COLUMN "created_at" TYPE TIMESTAMP WITH TIME ZONE USING "created_at" AT TIME ZONE 'Asia/Shanghai';

ALTER TABLE "sc_geo"."geo_skeleton_url_classification" ALTER COLUMN "updated_at" TYPE TIMESTAMP WITH TIME ZONE USING "updated_at" AT TIME ZONE 'Asia/Shanghai';

ALTER TABLE "sc_geo"."geo_skeleton_url_classification" ALTER COLUMN "deleted_at" TYPE TIMESTAMP WITH TIME ZONE USING "deleted_at" AT TIME ZONE 'Asia/Shanghai';

ALTER TABLE "sc_geo"."geo_tracked_work" ALTER COLUMN "created_at" TYPE TIMESTAMP WITH TIME ZONE USING "created_at" AT TIME ZONE 'Asia/Shanghai';

ALTER TABLE "sc_geo"."geo_tracked_work" ALTER COLUMN "updated_at" TYPE TIMESTAMP WITH TIME ZONE USING "updated_at" AT TIME ZONE 'Asia/Shanghai';

ALTER TABLE "sc_geo"."geo_tracked_work" ALTER COLUMN "deleted_at" TYPE TIMESTAMP WITH TIME ZONE USING "deleted_at" AT TIME ZONE 'Asia/Shanghai';

ALTER TABLE "sc_geo"."geo_tracked_work" ALTER COLUMN "published_at" TYPE TIMESTAMP WITH TIME ZONE USING "published_at" AT TIME ZONE 'Asia/Shanghai';

ALTER TABLE "sc_geo"."geo_tracked_work" ALTER COLUMN "last_checked_at" TYPE TIMESTAMP WITH TIME ZONE USING "last_checked_at" AT TIME ZONE 'Asia/Shanghai';

ALTER TABLE "sc_geo"."geo_tracked_work" ALTER COLUMN "next_check_at" TYPE TIMESTAMP WITH TIME ZONE USING "next_check_at" AT TIME ZONE 'Asia/Shanghai';

ALTER TABLE "sc_geo"."geo_tracked_work_url_alias" ALTER COLUMN "created_at" TYPE TIMESTAMP WITH TIME ZONE USING "created_at" AT TIME ZONE 'Asia/Shanghai';

ALTER TABLE "sc_geo"."geo_tracked_work_url_alias" ALTER COLUMN "updated_at" TYPE TIMESTAMP WITH TIME ZONE USING "updated_at" AT TIME ZONE 'Asia/Shanghai';

ALTER TABLE "sc_geo"."geo_tracked_work_url_alias" ALTER COLUMN "deleted_at" TYPE TIMESTAMP WITH TIME ZONE USING "deleted_at" AT TIME ZONE 'Asia/Shanghai';

ALTER TABLE "sc_geo"."geo_tracked_work_url_alias" ALTER COLUMN "discovered_at" TYPE TIMESTAMP WITH TIME ZONE USING "discovered_at" AT TIME ZONE 'Asia/Shanghai';

ALTER TABLE "sc_geo"."geo_agent_execution" ALTER COLUMN "created_at" SET DEFAULT CURRENT_TIMESTAMP;

ALTER TABLE "sc_geo"."geo_agent_execution" ALTER COLUMN "updated_at" SET DEFAULT CURRENT_TIMESTAMP;

ALTER TABLE "sc_geo"."geo_ai_platform" ALTER COLUMN "created_at" SET DEFAULT CURRENT_TIMESTAMP;

ALTER TABLE "sc_geo"."geo_ai_platform" ALTER COLUMN "updated_at" SET DEFAULT CURRENT_TIMESTAMP;

ALTER TABLE "sc_geo"."geo_brand" ALTER COLUMN "created_at" SET DEFAULT CURRENT_TIMESTAMP;

ALTER TABLE "sc_geo"."geo_brand" ALTER COLUMN "updated_at" SET DEFAULT CURRENT_TIMESTAMP;

ALTER TABLE "sc_geo"."geo_brand_alias" ALTER COLUMN "created_at" SET DEFAULT CURRENT_TIMESTAMP;

ALTER TABLE "sc_geo"."geo_brand_alias" ALTER COLUMN "updated_at" SET DEFAULT CURRENT_TIMESTAMP;

ALTER TABLE "sc_geo"."geo_brand_kb_item" ALTER COLUMN "created_at" SET DEFAULT CURRENT_TIMESTAMP;

ALTER TABLE "sc_geo"."geo_brand_kb_item" ALTER COLUMN "updated_at" SET DEFAULT CURRENT_TIMESTAMP;

ALTER TABLE "sc_geo"."geo_brand_kb_revision" ALTER COLUMN "created_at" SET DEFAULT CURRENT_TIMESTAMP;

ALTER TABLE "sc_geo"."geo_brand_kb_revision" ALTER COLUMN "updated_at" SET DEFAULT CURRENT_TIMESTAMP;

ALTER TABLE "sc_geo"."geo_brand_kb_task" ALTER COLUMN "created_at" SET DEFAULT CURRENT_TIMESTAMP;

ALTER TABLE "sc_geo"."geo_brand_kb_task" ALTER COLUMN "updated_at" SET DEFAULT CURRENT_TIMESTAMP;

ALTER TABLE "sc_geo"."geo_brand_material" ALTER COLUMN "created_at" SET DEFAULT CURRENT_TIMESTAMP;

ALTER TABLE "sc_geo"."geo_brand_material" ALTER COLUMN "updated_at" SET DEFAULT CURRENT_TIMESTAMP;

ALTER TABLE "sc_geo"."geo_competitor_kb" ALTER COLUMN "created_at" SET DEFAULT CURRENT_TIMESTAMP;

ALTER TABLE "sc_geo"."geo_competitor_kb" ALTER COLUMN "updated_at" SET DEFAULT CURRENT_TIMESTAMP;

ALTER TABLE "sc_geo"."geo_core_keyword" ALTER COLUMN "created_at" SET DEFAULT CURRENT_TIMESTAMP;

ALTER TABLE "sc_geo"."geo_core_keyword" ALTER COLUMN "updated_at" SET DEFAULT CURRENT_TIMESTAMP;

ALTER TABLE "sc_geo"."geo_domain_source_type" ALTER COLUMN "created_at" SET DEFAULT CURRENT_TIMESTAMP;

ALTER TABLE "sc_geo"."geo_domain_source_type" ALTER COLUMN "updated_at" SET DEFAULT CURRENT_TIMESTAMP;

ALTER TABLE "sc_geo"."geo_generate_article" ALTER COLUMN "created_at" SET DEFAULT CURRENT_TIMESTAMP;

ALTER TABLE "sc_geo"."geo_generate_article" ALTER COLUMN "updated_at" SET DEFAULT CURRENT_TIMESTAMP;

ALTER TABLE "sc_geo"."geo_kb_image" ALTER COLUMN "created_at" SET DEFAULT CURRENT_TIMESTAMP;

ALTER TABLE "sc_geo"."geo_kb_image" ALTER COLUMN "updated_at" SET DEFAULT CURRENT_TIMESTAMP;

ALTER TABLE "sc_geo"."geo_kb_image_group" ALTER COLUMN "created_at" SET DEFAULT CURRENT_TIMESTAMP;

ALTER TABLE "sc_geo"."geo_kb_image_group" ALTER COLUMN "updated_at" SET DEFAULT CURRENT_TIMESTAMP;

ALTER TABLE "sc_geo"."geo_kb_link" ALTER COLUMN "created_at" SET DEFAULT CURRENT_TIMESTAMP;

ALTER TABLE "sc_geo"."geo_kb_link" ALTER COLUMN "updated_at" SET DEFAULT CURRENT_TIMESTAMP;

ALTER TABLE "sc_geo"."geo_llm_call_log" ALTER COLUMN "created_at" SET DEFAULT CURRENT_TIMESTAMP;

ALTER TABLE "sc_geo"."geo_llm_call_log" ALTER COLUMN "updated_at" SET DEFAULT CURRENT_TIMESTAMP;

ALTER TABLE "sc_geo"."geo_monitor_project" ALTER COLUMN "created_at" SET DEFAULT CURRENT_TIMESTAMP;

ALTER TABLE "sc_geo"."geo_monitor_project" ALTER COLUMN "updated_at" SET DEFAULT CURRENT_TIMESTAMP;

ALTER TABLE "sc_geo"."geo_monitor_run" ALTER COLUMN "created_at" SET DEFAULT CURRENT_TIMESTAMP;

ALTER TABLE "sc_geo"."geo_monitor_run" ALTER COLUMN "updated_at" SET DEFAULT CURRENT_TIMESTAMP;

ALTER TABLE "sc_geo"."geo_monitor_schedule" ALTER COLUMN "created_at" SET DEFAULT CURRENT_TIMESTAMP;

ALTER TABLE "sc_geo"."geo_monitor_schedule" ALTER COLUMN "updated_at" SET DEFAULT CURRENT_TIMESTAMP;

ALTER TABLE "sc_geo"."geo_monitor_schedule_execution_log" ALTER COLUMN "created_at" SET DEFAULT CURRENT_TIMESTAMP;

ALTER TABLE "sc_geo"."geo_monitor_schedule_execution_log" ALTER COLUMN "updated_at" SET DEFAULT CURRENT_TIMESTAMP;

ALTER TABLE "sc_geo"."geo_optimization_analysis" ALTER COLUMN "created_at" SET DEFAULT CURRENT_TIMESTAMP;

ALTER TABLE "sc_geo"."geo_optimization_analysis" ALTER COLUMN "updated_at" SET DEFAULT CURRENT_TIMESTAMP;

ALTER TABLE "sc_geo"."geo_optimization_issue" ALTER COLUMN "created_at" SET DEFAULT CURRENT_TIMESTAMP;

ALTER TABLE "sc_geo"."geo_optimization_issue" ALTER COLUMN "updated_at" SET DEFAULT CURRENT_TIMESTAMP;

ALTER TABLE "sc_geo"."geo_project_draft" ALTER COLUMN "created_at" SET DEFAULT CURRENT_TIMESTAMP;

ALTER TABLE "sc_geo"."geo_project_draft" ALTER COLUMN "updated_at" SET DEFAULT CURRENT_TIMESTAMP;

ALTER TABLE "sc_geo"."geo_prompt" ALTER COLUMN "created_at" SET DEFAULT CURRENT_TIMESTAMP;

ALTER TABLE "sc_geo"."geo_prompt" ALTER COLUMN "updated_at" SET DEFAULT CURRENT_TIMESTAMP;

ALTER TABLE "sc_geo"."geo_prompt_library" ALTER COLUMN "created_at" SET DEFAULT CURRENT_TIMESTAMP;

ALTER TABLE "sc_geo"."geo_prompt_library" ALTER COLUMN "updated_at" SET DEFAULT CURRENT_TIMESTAMP;

ALTER TABLE "sc_geo"."geo_prompt_set" ALTER COLUMN "created_at" SET DEFAULT CURRENT_TIMESTAMP;

ALTER TABLE "sc_geo"."geo_prompt_set" ALTER COLUMN "updated_at" SET DEFAULT CURRENT_TIMESTAMP;

ALTER TABLE "sc_geo"."geo_provider_batch" ALTER COLUMN "created_at" SET DEFAULT CURRENT_TIMESTAMP;

ALTER TABLE "sc_geo"."geo_provider_batch" ALTER COLUMN "updated_at" SET DEFAULT CURRENT_TIMESTAMP;

ALTER TABLE "sc_geo"."geo_report" ALTER COLUMN "created_at" SET DEFAULT CURRENT_TIMESTAMP;

ALTER TABLE "sc_geo"."geo_report" ALTER COLUMN "updated_at" SET DEFAULT CURRENT_TIMESTAMP;

ALTER TABLE "sc_geo"."geo_skeleton_analysis_run" ALTER COLUMN "created_at" SET DEFAULT CURRENT_TIMESTAMP;

ALTER TABLE "sc_geo"."geo_skeleton_analysis_run" ALTER COLUMN "updated_at" SET DEFAULT CURRENT_TIMESTAMP;

ALTER TABLE "sc_geo"."geo_skeleton_article_guide" ALTER COLUMN "created_at" SET DEFAULT CURRENT_TIMESTAMP;

ALTER TABLE "sc_geo"."geo_skeleton_article_guide" ALTER COLUMN "updated_at" SET DEFAULT CURRENT_TIMESTAMP;

ALTER TABLE "sc_geo"."geo_skeleton_task" ALTER COLUMN "created_at" SET DEFAULT CURRENT_TIMESTAMP;

ALTER TABLE "sc_geo"."geo_skeleton_task" ALTER COLUMN "updated_at" SET DEFAULT CURRENT_TIMESTAMP;

ALTER TABLE "sc_geo"."geo_skeleton_url_classification" ALTER COLUMN "created_at" SET DEFAULT CURRENT_TIMESTAMP;

ALTER TABLE "sc_geo"."geo_skeleton_url_classification" ALTER COLUMN "updated_at" SET DEFAULT CURRENT_TIMESTAMP;

ALTER TABLE "sc_geo"."geo_tracked_work" ALTER COLUMN "created_at" SET DEFAULT CURRENT_TIMESTAMP;

ALTER TABLE "sc_geo"."geo_tracked_work" ALTER COLUMN "updated_at" SET DEFAULT CURRENT_TIMESTAMP;

ALTER TABLE "sc_geo"."geo_tracked_work_url_alias" ALTER COLUMN "created_at" SET DEFAULT CURRENT_TIMESTAMP;

ALTER TABLE "sc_geo"."geo_tracked_work_url_alias" ALTER COLUMN "updated_at" SET DEFAULT CURRENT_TIMESTAMP;

UPDATE alembic_version SET version_num='geo_monitoring_0043' WHERE alembic_version.version_num = 'geo_generate_0007';

-- Running upgrade geo_monitoring_0043 -> geo_monitoring_0044

CREATE TABLE geo_work_citation_event (
    id BIGSERIAL NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    deleted_at TIMESTAMP WITH TIME ZONE,
    is_deleted BOOLEAN DEFAULT false NOT NULL,
    tenant_id BIGINT,
    created_by BIGINT,
    updated_by BIGINT,
    project_id BIGINT NOT NULL,
    work_id BIGINT NOT NULL,
    observation_id BIGINT NOT NULL,
    run_id BIGINT NOT NULL,
    prompt_id BIGINT NOT NULL,
    platform_code VARCHAR(32) NOT NULL,
    business_at TIMESTAMP WITH TIME ZONE NOT NULL,
    stat_date DATE NOT NULL,
    source_collected_at TIMESTAMP WITH TIME ZONE,
    matched_citation_count INTEGER NOT NULL,
    projection_version INTEGER NOT NULL,
    source_fact_schema_version INTEGER NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT uq_geo_work_citation_event_work_observation UNIQUE (work_id, observation_id),
    CONSTRAINT ck_geo_work_citation_event_matched_count CHECK (matched_citation_count > 0),
    CONSTRAINT ck_geo_work_citation_event_projection_version CHECK (projection_version > 0),
    CONSTRAINT ck_geo_work_citation_event_source_fact_version CHECK (source_fact_schema_version > 0)
);

CREATE INDEX ix_geo_work_citation_event_project_run ON geo_work_citation_event (project_id, run_id);

CREATE INDEX ix_geo_work_citation_event_project_date_platform_work ON geo_work_citation_event (project_id, stat_date, platform_code, work_id);

CREATE INDEX ix_geo_work_citation_event_work_date_platform_business ON geo_work_citation_event (work_id, stat_date, platform_code, business_at);

CREATE INDEX ix_geo_work_citation_event_work_prompt_date ON geo_work_citation_event (work_id, prompt_id, stat_date);

CREATE INDEX ix_geo_work_citation_event_observation ON geo_work_citation_event (observation_id);

CREATE TABLE geo_work_citation_daily (
    id BIGSERIAL NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    deleted_at TIMESTAMP WITH TIME ZONE,
    is_deleted BOOLEAN DEFAULT false NOT NULL,
    tenant_id BIGINT,
    created_by BIGINT,
    updated_by BIGINT,
    project_id BIGINT NOT NULL,
    work_id BIGINT NOT NULL,
    stat_date DATE NOT NULL,
    platform_code VARCHAR(32) NOT NULL,
    citation_count INTEGER NOT NULL,
    matched_citation_count INTEGER NOT NULL,
    daily_citing_prompt_count INTEGER NOT NULL,
    first_cited_at TIMESTAMP WITH TIME ZONE NOT NULL,
    last_cited_at TIMESTAMP WITH TIME ZONE NOT NULL,
    projection_version INTEGER NOT NULL,
    rebuilt_at TIMESTAMP WITH TIME ZONE NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT uq_geo_work_citation_daily_work_date_platform UNIQUE (work_id, stat_date, platform_code),
    CONSTRAINT ck_geo_work_citation_daily_citation_count CHECK (citation_count > 0),
    CONSTRAINT ck_geo_work_citation_daily_matched_ge_citation CHECK (matched_citation_count >= citation_count),
    CONSTRAINT ck_geo_work_citation_daily_prompt_count CHECK (daily_citing_prompt_count > 0),
    CONSTRAINT ck_geo_work_citation_daily_first_le_last CHECK (first_cited_at <= last_cited_at)
);

CREATE INDEX ix_geo_work_citation_daily_project_date_platform_work ON geo_work_citation_daily (project_id, stat_date, platform_code, work_id);

CREATE INDEX ix_geo_work_citation_daily_work_date_platform ON geo_work_citation_daily (work_id, stat_date, platform_code);

CREATE INDEX ix_geo_work_citation_daily_project_platform_date ON geo_work_citation_daily (project_id, platform_code, stat_date);

CREATE TABLE geo_work_citation_projection_state (
    id BIGSERIAL NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    deleted_at TIMESTAMP WITH TIME ZONE,
    is_deleted BOOLEAN DEFAULT false NOT NULL,
    tenant_id BIGINT,
    created_by BIGINT,
    updated_by BIGINT,
    project_id BIGINT NOT NULL,
    run_id BIGINT NOT NULL,
    status VARCHAR(20) DEFAULT 'pending' NOT NULL,
    projection_version INTEGER NOT NULL,
    source_fact_schema_version INTEGER,
    source_integrity_checked_at TIMESTAMP WITH TIME ZONE,
    project_timezone_snapshot VARCHAR(64) NOT NULL,
    dispatch_token VARCHAR(32),
    lease_until TIMESTAMP WITH TIME ZONE,
    attempt_count INTEGER DEFAULT '0' NOT NULL,
    projected_event_count INTEGER DEFAULT '0' NOT NULL,
    error_code VARCHAR(64),
    processed_at TIMESTAMP WITH TIME ZONE,
    PRIMARY KEY (id),
    CONSTRAINT uq_geo_work_citation_projection_state_run UNIQUE (run_id),
    CONSTRAINT ck_geo_work_citation_projection_state_status CHECK (status IN ('pending', 'running', 'completed', 'stale', 'failed')),
    CONSTRAINT ck_geo_work_citation_projection_state_version CHECK (projection_version > 0),
    CONSTRAINT ck_geo_work_citation_projection_state_attempt_count CHECK (attempt_count >= 0),
    CONSTRAINT ck_geo_work_citation_projection_state_projected_events CHECK (projected_event_count >= 0)
);

CREATE INDEX ix_geo_work_citation_projection_state_scan ON geo_work_citation_projection_state (status, lease_until, id);

CREATE INDEX ix_geo_work_citation_projection_state_project ON geo_work_citation_projection_state (project_id);

UPDATE alembic_version SET version_num='geo_monitoring_0044' WHERE alembic_version.version_num = 'geo_monitoring_0043';

-- Running upgrade geo_monitoring_0044 -> geo_generate_0008

ALTER TABLE geo_skeleton_article_guide ADD COLUMN guide_json JSONB;

ALTER TABLE geo_skeleton_article_guide ADD COLUMN llm_input_url_ids JSONB;

UPDATE alembic_version SET version_num='geo_generate_0008' WHERE alembic_version.version_num = 'geo_monitoring_0044';

-- Running upgrade geo_generate_0008 -> geo_generate_0009

ALTER TABLE geo_skeleton_article_guide ADD COLUMN skeleton_task_id BIGINT;

-- geo_generate_0009 skips orphan cleanup and guide backfill in offline SQL mode; run this migration online to apply them.

DROP INDEX ix_geo_skeleton_article_guide_project_domain_type;

ALTER TABLE geo_skeleton_article_guide DROP CONSTRAINT uq_geo_skeleton_article_guide_run_domain_type;

ALTER TABLE geo_skeleton_article_guide DROP COLUMN run_id;

ALTER TABLE geo_skeleton_article_guide DROP COLUMN project_id;

ALTER TABLE geo_skeleton_article_guide DROP COLUMN normalized_domain;

ALTER TABLE geo_skeleton_article_guide DROP COLUMN site_name;

ALTER TABLE geo_skeleton_article_guide DROP COLUMN article_type_code;

ALTER TABLE geo_skeleton_article_guide DROP COLUMN article_type_name;

ALTER TABLE geo_skeleton_article_guide DROP COLUMN fetch_attempted;

ALTER TABLE geo_skeleton_article_guide DROP COLUMN fetch_skipped;

ALTER TABLE geo_skeleton_article_guide ALTER COLUMN skeleton_task_id SET NOT NULL;

ALTER TABLE geo_skeleton_article_guide ADD CONSTRAINT uq_geo_skeleton_article_guide_task UNIQUE (skeleton_task_id);

DROP INDEX ix_geo_skeleton_task_tenant_project;

ALTER TABLE geo_skeleton_task DROP COLUMN project_id;

UPDATE alembic_version SET version_num='geo_generate_0009' WHERE alembic_version.version_num = 'geo_generate_0008';

-- Running upgrade geo_generate_0009 -> geo_generate_0010

ALTER TABLE geo_skeleton_article_guide ADD COLUMN run_id BIGINT;

-- geo_generate_0010 skips guide run_id backfill in offline SQL mode; run this migration online to apply it.

ALTER TABLE geo_skeleton_article_guide ALTER COLUMN run_id SET NOT NULL;

CREATE INDEX ix_geo_skeleton_article_guide_run_status ON geo_skeleton_article_guide (run_id, status);

UPDATE alembic_version SET version_num='geo_generate_0010' WHERE alembic_version.version_num = 'geo_generate_0009';

-- Running upgrade geo_generate_0010 -> geo_monitoring_0045

ALTER TABLE geo_work_citation_projection_state ADD COLUMN next_retry_at TIMESTAMP WITH TIME ZONE;

ALTER TABLE geo_work_citation_projection_state DROP CONSTRAINT ck_geo_work_citation_projection_state_status;

ALTER TABLE geo_work_citation_projection_state ADD CONSTRAINT ck_geo_work_citation_projection_state_status CHECK (status IN ('pending', 'dispatched', 'running', 'completed', 'stale', 'failed'));

CREATE TABLE geo_work_citation_work_projection_state (
    id BIGSERIAL NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    deleted_at TIMESTAMP WITH TIME ZONE,
    is_deleted BOOLEAN DEFAULT false NOT NULL,
    tenant_id BIGINT,
    created_by BIGINT,
    updated_by BIGINT,
    project_id BIGINT NOT NULL,
    work_id BIGINT NOT NULL,
    operation VARCHAR(20) NOT NULL,
    request_reason VARCHAR(32) NOT NULL,
    priority INTEGER NOT NULL,
    status VARCHAR(20) DEFAULT 'pending' NOT NULL,
    requested_generation INTEGER NOT NULL,
    completed_generation INTEGER DEFAULT '0' NOT NULL,
    window_start_at TIMESTAMP WITH TIME ZONE NOT NULL,
    requested_at TIMESTAMP WITH TIME ZONE NOT NULL,
    projection_version INTEGER NOT NULL,
    dispatch_not_before TIMESTAMP WITH TIME ZONE,
    dispatch_token VARCHAR(32),
    lease_until TIMESTAMP WITH TIME ZONE,
    attempt_count INTEGER DEFAULT '0' NOT NULL,
    next_retry_at TIMESTAMP WITH TIME ZONE,
    projected_event_count INTEGER DEFAULT '0' NOT NULL,
    coverage_start_at TIMESTAMP WITH TIME ZONE,
    source_generation_snapshot INTEGER,
    processed_at TIMESTAMP WITH TIME ZONE,
    completed_at TIMESTAMP WITH TIME ZONE,
    error_code VARCHAR(64),
    PRIMARY KEY (id),
    CONSTRAINT uq_geo_work_citation_work_projection_state_work UNIQUE (work_id),
    CONSTRAINT ck_geo_work_citation_work_projection_state_status CHECK (status IN ('pending', 'dispatched', 'running', 'completed', 'stale', 'failed')),
    CONSTRAINT ck_geo_work_citation_work_projection_state_requested_generation CHECK (requested_generation >= 1),
    CONSTRAINT ck_geo_work_citation_work_projection_state_completed_generation CHECK (completed_generation >= 0),
    CONSTRAINT ck_geo_work_citation_work_projection_state_completed_le_req CHECK (completed_generation <= requested_generation),
    CONSTRAINT ck_geo_work_citation_work_projection_state_operation CHECK (operation IN ('rebuild', 'purge')),
    CONSTRAINT ck_geo_work_citation_work_projection_state_window CHECK (operation = 'purge' OR window_start_at < requested_at),
    CONSTRAINT ck_geo_work_citation_work_projection_state_priority CHECK (priority IN (1, 2, 3)),
    FOREIGN KEY(work_id) REFERENCES geo_tracked_work (id)
);

CREATE INDEX ix_geo_work_citation_work_projection_state_scan ON geo_work_citation_work_projection_state (status, priority, next_retry_at, requested_at);

CREATE INDEX ix_geo_work_citation_work_projection_state_lease ON geo_work_citation_work_projection_state (lease_until) WHERE status IN ('dispatched', 'running');

CREATE INDEX ix_geo_work_citation_work_projection_state_project_status ON geo_work_citation_work_projection_state (project_id, status, requested_at);

CREATE TABLE geo_work_citation_project_projection_state (
    id BIGSERIAL NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    deleted_at TIMESTAMP WITH TIME ZONE,
    is_deleted BOOLEAN DEFAULT false NOT NULL,
    tenant_id BIGINT,
    created_by BIGINT,
    updated_by BIGINT,
    project_id BIGINT NOT NULL,
    source_generation INTEGER DEFAULT '0' NOT NULL,
    run_barrier_active BOOLEAN DEFAULT false NOT NULL,
    run_barrier_run_state_id BIGINT,
    run_barrier_token VARCHAR(32),
    run_barrier_lease_until TIMESTAMP WITH TIME ZONE,
    last_maintenance_at TIMESTAMP WITH TIME ZONE,
    maintenance_token VARCHAR(32),
    maintenance_lease_until TIMESTAMP WITH TIME ZONE,
    run_cursor_completed_at TIMESTAMP WITH TIME ZONE,
    run_cursor_id BIGINT,
    work_cursor_id BIGINT,
    reconcile_watermark_at TIMESTAMP WITH TIME ZONE,
    PRIMARY KEY (id),
    CONSTRAINT uq_geo_work_citation_project_projection_state_project UNIQUE (project_id)
);

CREATE INDEX ix_geo_tracked_work_first_check_due ON geo_tracked_work (next_check_at, id) WHERE is_deleted = false AND last_checked_at IS NULL;

UPDATE alembic_version SET version_num='geo_monitoring_0045' WHERE alembic_version.version_num = 'geo_generate_0010';

-- Running upgrade geo_monitoring_0045 -> geo_monitoring_0046

ALTER TABLE geo_tracked_work ALTER COLUMN title TYPE TEXT;

ALTER TABLE geo_tracked_work ALTER COLUMN title SET NOT NULL;

UPDATE alembic_version SET version_num='geo_monitoring_0046' WHERE alembic_version.version_num = 'geo_monitoring_0045';

-- Running upgrade geo_monitoring_0046 -> geo_monitoring_0047

ALTER TABLE geo_tracked_work ADD COLUMN author VARCHAR(255);

UPDATE alembic_version SET version_num='geo_monitoring_0047' WHERE alembic_version.version_num = 'geo_monitoring_0046';

-- Running upgrade geo_monitoring_0047 -> geo_monitoring_0048

ALTER TABLE geo_report ADD COLUMN template_code VARCHAR(64) DEFAULT 'structured' NOT NULL;

ALTER TABLE geo_report ADD COLUMN data_scope_snapshot JSON;

ALTER TABLE geo_report ADD COLUMN data_completeness VARCHAR(16);

UPDATE geo_report SET template_code = 'structured' WHERE template_code IS NULL;

ALTER TABLE geo_report DROP CONSTRAINT uq_geo_report_period;

ALTER TABLE geo_report ADD CONSTRAINT uq_geo_report_period UNIQUE (project_id, report_type, period_start, period_end, format, template_code);

CREATE TABLE geo_report_generation_projection (
    id BIGSERIAL NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    deleted_at TIMESTAMP WITH TIME ZONE,
    is_deleted BOOLEAN DEFAULT false NOT NULL,
    tenant_id BIGINT,
    created_by BIGINT,
    updated_by BIGINT,
    project_id BIGINT NOT NULL,
    source_type VARCHAR(32) NOT NULL,
    source_id BIGINT NOT NULL,
    source_status VARCHAR(32) NOT NULL,
    effective_at TIMESTAMP WITH TIME ZONE,
    snapshot_json JSON,
    PRIMARY KEY (id),
    CONSTRAINT uq_geo_report_generation_projection_source UNIQUE (project_id, source_type, source_id),
    CONSTRAINT ck_geo_report_generation_projection_source_type CHECK (source_type IN ('optimization_analysis', 'article'))
);

CREATE INDEX ix_geo_report_generation_projection_project_type ON geo_report_generation_projection (project_id, source_type);

CREATE INDEX ix_geo_report_generation_projection_tenant ON geo_report_generation_projection (tenant_id);

CREATE TABLE geo_report_template_subscription (
    id BIGSERIAL NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    deleted_at TIMESTAMP WITH TIME ZONE,
    is_deleted BOOLEAN DEFAULT false NOT NULL,
    tenant_id BIGINT,
    created_by BIGINT,
    updated_by BIGINT,
    project_id BIGINT NOT NULL,
    template_code VARCHAR(64) NOT NULL,
    report_type VARCHAR(20) NOT NULL,
    enabled BOOLEAN DEFAULT false NOT NULL,
    prompt_ids JSON,
    location_label VARCHAR(255),
    display_title VARCHAR(255),
    display_subtitle VARCHAR(255),
    PRIMARY KEY (id),
    CONSTRAINT uq_geo_report_template_subscription UNIQUE (project_id, template_code, report_type),
    CONSTRAINT ck_geo_report_subscription_template CHECK (template_code = 'competitive_periodic_v2'),
    CONSTRAINT ck_geo_report_subscription_type CHECK (report_type IN ('weekly', 'monthly', 'quarterly'))
);

CREATE INDEX ix_geo_report_subscription_enabled ON geo_report_template_subscription (template_code, report_type, enabled);

CREATE INDEX ix_geo_report_subscription_tenant ON geo_report_template_subscription (tenant_id);

UPDATE alembic_version SET version_num='geo_monitoring_0048' WHERE alembic_version.version_num = 'geo_monitoring_0047';

-- Running upgrade geo_monitoring_0048 -> geo_monitoring_0049

ALTER TABLE geo_report ADD COLUMN report_llm_input_snapshot JSON;

ALTER TABLE geo_report ADD COLUMN report_llm_input_hash VARCHAR(64);

ALTER TABLE geo_report ADD COLUMN report_llm_schema_version VARCHAR(32);

ALTER TABLE geo_report ADD COLUMN report_llm_result_json JSON;

ALTER TABLE geo_report ADD COLUMN report_llm_model VARCHAR(255);

ALTER TABLE geo_report ADD COLUMN report_llm_generated_at TIMESTAMP WITH TIME ZONE;

UPDATE alembic_version SET version_num='geo_monitoring_0049' WHERE alembic_version.version_num = 'geo_monitoring_0048';

-- Running upgrade geo_monitoring_0049 -> geo_monitoring_0050

DROP TABLE geo_report_generation_projection;

DROP TABLE IF EXISTS geo_report_operational_action;

UPDATE alembic_version SET version_num='geo_monitoring_0050' WHERE alembic_version.version_num = 'geo_monitoring_0049';

-- Running upgrade geo_monitoring_0050 -> geo_monitoring_0051

ALTER TABLE geo_report ADD COLUMN generation_no INTEGER DEFAULT 1;

UPDATE geo_report SET generation_no = 1 WHERE generation_no IS NULL;

ALTER TABLE geo_report ALTER COLUMN generation_no SET NOT NULL;

ALTER TABLE geo_report ADD COLUMN supersedes_report_id BIGINT;

ALTER TABLE geo_report ADD CONSTRAINT fk_geo_report_supersedes_report FOREIGN KEY (supersedes_report_id) REFERENCES geo_report (id);

CREATE INDEX ix_geo_report_supersedes ON geo_report (supersedes_report_id);

ALTER TABLE geo_report DROP CONSTRAINT uq_geo_report_period;

ALTER TABLE geo_report ADD CONSTRAINT uq_geo_report_period UNIQUE (project_id, report_type, period_start, period_end, format, template_code, generation_no);

ALTER TABLE geo_report ADD CONSTRAINT ck_geo_report_generation_no CHECK (generation_no >= 1);

UPDATE alembic_version SET version_num='geo_monitoring_0051' WHERE alembic_version.version_num = 'geo_monitoring_0050';

-- Running upgrade geo_monitoring_0051 -> geo_monitoring_0052

ALTER TABLE geo_monitor_schedule ADD COLUMN code VARCHAR(100);

ALTER TABLE geo_monitor_schedule ADD COLUMN task_class VARCHAR(20) DEFAULT 'business';

ALTER TABLE geo_monitor_schedule ADD COLUMN task_type VARCHAR(64) DEFAULT 'monitor_run';

ALTER TABLE geo_monitor_schedule ADD COLUMN scope_type VARCHAR(20) DEFAULT 'project';

ALTER TABLE geo_monitor_schedule ADD COLUMN scope_id BIGINT;

ALTER TABLE geo_monitor_schedule ADD COLUMN managed_by VARCHAR(20) DEFAULT 'project';

ALTER TABLE geo_monitor_schedule ADD COLUMN trigger_type VARCHAR(20) DEFAULT 'cron';

ALTER TABLE geo_monitor_schedule ADD COLUMN interval_seconds INTEGER;

ALTER TABLE geo_monitor_schedule ADD COLUMN anchor_at TIMESTAMP WITH TIME ZONE;

ALTER TABLE geo_monitor_schedule ADD COLUMN task_payload JSONB DEFAULT '{}' NOT NULL;

ALTER TABLE geo_monitor_schedule ADD COLUMN sync_error_code VARCHAR(64);

ALTER TABLE geo_monitor_schedule ADD COLUMN sync_error_message TEXT;

ALTER TABLE geo_monitor_schedule ADD COLUMN sync_error_at TIMESTAMP WITH TIME ZONE;

ALTER TABLE geo_monitor_schedule_execution_log ADD COLUMN schedule_code VARCHAR(100);

ALTER TABLE geo_monitor_schedule_execution_log ADD COLUMN task_class VARCHAR(20) DEFAULT 'business';

ALTER TABLE geo_monitor_schedule_execution_log ADD COLUMN task_type VARCHAR(64) DEFAULT 'monitor_run';

ALTER TABLE geo_monitor_schedule_execution_log ADD COLUMN trigger_type VARCHAR(20) DEFAULT 'cron';

ALTER TABLE geo_monitor_schedule_execution_log ADD COLUMN scope_type VARCHAR(20) DEFAULT 'project';

ALTER TABLE geo_monitor_schedule_execution_log ADD COLUMN scope_id BIGINT;

ALTER TABLE geo_monitor_schedule_execution_log ADD COLUMN subject_type VARCHAR(20);

ALTER TABLE geo_monitor_schedule_execution_log ADD COLUMN subject_id VARCHAR(128);

ALTER TABLE geo_monitor_schedule_execution_log ADD COLUMN blocking_subject_type VARCHAR(20);

ALTER TABLE geo_monitor_schedule_execution_log ADD COLUMN blocking_subject_id VARCHAR(128);

ALTER TABLE geo_monitor_schedule_execution_log ADD COLUMN attempt_count INTEGER DEFAULT '1' NOT NULL;

ALTER TABLE geo_monitor_schedule_execution_log ADD COLUMN lease_expires_at TIMESTAMP WITH TIME ZONE;

ALTER TABLE geo_monitor_schedule ALTER COLUMN project_id DROP NOT NULL;

ALTER TABLE geo_monitor_schedule ALTER COLUMN cron_expr DROP NOT NULL;

ALTER TABLE geo_monitor_schedule ALTER COLUMN timezone DROP NOT NULL;

ALTER TABLE geo_monitor_schedule ALTER COLUMN timezone DROP DEFAULT;

ALTER TABLE geo_monitor_schedule_execution_log ALTER COLUMN project_id DROP NOT NULL;

UPDATE geo_monitor_schedule
SET task_class = COALESCE(task_class, 'business'),
    task_type = COALESCE(task_type, 'monitor_run'),
    scope_type = COALESCE(scope_type, 'project'),
    scope_id = COALESCE(scope_id, project_id),
    managed_by = COALESCE(managed_by, 'project'),
    trigger_type = COALESCE(trigger_type, 'cron'),
    task_payload = COALESCE(task_payload, '{}'::jsonb)
WHERE project_id IS NOT NULL;

UPDATE geo_monitor_schedule_execution_log
SET task_class = COALESCE(task_class, 'business'),
    task_type = COALESCE(task_type, 'monitor_run'),
    trigger_type = COALESCE(trigger_type, 'cron'),
    scope_type = COALESCE(scope_type, 'project'),
    scope_id = COALESCE(scope_id, project_id),
    subject_type = CASE WHEN run_id IS NOT NULL THEN 'monitor_run' ELSE subject_type END,
    subject_id = COALESCE(subject_id, CAST(run_id AS varchar)),
    blocking_subject_type = CASE WHEN blocking_run_id IS NOT NULL THEN 'monitor_run' ELSE blocking_subject_type END,
    blocking_subject_id = COALESCE(blocking_subject_id, CAST(blocking_run_id AS varchar)),
    attempt_count = COALESCE(attempt_count, 1)
WHERE project_id IS NOT NULL;

CREATE UNIQUE INDEX uq_geo_schedule_active_code ON geo_monitor_schedule (code) WHERE code IS NOT NULL AND is_deleted = false;

CREATE UNIQUE INDEX uq_geo_schedule_active_project_name ON geo_monitor_schedule (scope_id, name) WHERE scope_type = 'project' AND scope_id IS NOT NULL AND is_deleted = false;

CREATE INDEX ix_geo_schedule_sync_candidates ON geo_monitor_schedule (task_type, trigger_type) WHERE enabled = true AND is_deleted = false;

CREATE INDEX ix_geo_schedule_project_enabled ON geo_monitor_schedule (scope_id, enabled) WHERE scope_type = 'project' AND is_deleted = false;

CREATE INDEX ix_geo_schedule_class_managed_enabled ON geo_monitor_schedule (task_class, managed_by, enabled);

CREATE INDEX ix_geo_schedule_execution_log_scope_planned ON geo_monitor_schedule_execution_log (scope_id, planned_fire_time DESC, id DESC) WHERE scope_type = 'project' AND is_deleted = false;

CREATE INDEX ix_geo_schedule_execution_log_finished ON geo_monitor_schedule_execution_log (finished_at, id) WHERE status IN ('success', 'skipped', 'failed');

UPDATE alembic_version SET version_num='geo_monitoring_0052' WHERE alembic_version.version_num = 'geo_monitoring_0051';

-- Running upgrade geo_monitoring_0052 -> geo_monitoring_0053

UPDATE geo_monitor_schedule
SET task_class = COALESCE(task_class, 'business'),
    task_type = COALESCE(task_type, 'monitor_run'),
    scope_type = COALESCE(scope_type, 'project'),
    scope_id = COALESCE(scope_id, project_id),
    managed_by = COALESCE(managed_by, 'project'),
    trigger_type = COALESCE(trigger_type, 'cron'),
    task_payload = COALESCE(task_payload, '{}'::jsonb)
WHERE project_id IS NOT NULL;

UPDATE geo_monitor_schedule_execution_log
SET task_class = COALESCE(task_class, 'business'),
    task_type = COALESCE(task_type, 'monitor_run'),
    trigger_type = COALESCE(trigger_type, 'cron'),
    scope_type = COALESCE(scope_type, 'project'),
    scope_id = COALESCE(scope_id, project_id),
    subject_type = CASE WHEN run_id IS NOT NULL THEN 'monitor_run' ELSE subject_type END,
    subject_id = COALESCE(subject_id, CAST(run_id AS varchar)),
    blocking_subject_type = CASE WHEN blocking_run_id IS NOT NULL THEN 'monitor_run' ELSE blocking_subject_type END,
    blocking_subject_id = COALESCE(blocking_subject_id, CAST(blocking_run_id AS varchar)),
    attempt_count = COALESCE(attempt_count, 1)
WHERE project_id IS NOT NULL;

ALTER TABLE geo_monitor_schedule ALTER COLUMN task_class SET NOT NULL;

ALTER TABLE geo_monitor_schedule ALTER COLUMN task_class DROP DEFAULT;

ALTER TABLE geo_monitor_schedule ALTER COLUMN task_type SET NOT NULL;

ALTER TABLE geo_monitor_schedule ALTER COLUMN task_type DROP DEFAULT;

ALTER TABLE geo_monitor_schedule ALTER COLUMN scope_type SET NOT NULL;

ALTER TABLE geo_monitor_schedule ALTER COLUMN scope_type DROP DEFAULT;

ALTER TABLE geo_monitor_schedule ALTER COLUMN managed_by SET NOT NULL;

ALTER TABLE geo_monitor_schedule ALTER COLUMN managed_by DROP DEFAULT;

ALTER TABLE geo_monitor_schedule ALTER COLUMN trigger_type SET NOT NULL;

ALTER TABLE geo_monitor_schedule ALTER COLUMN trigger_type DROP DEFAULT;

ALTER TABLE geo_monitor_schedule ADD CONSTRAINT ck_geo_schedule_task_class CHECK (task_class IN ('business', 'system'));

ALTER TABLE geo_monitor_schedule ADD CONSTRAINT ck_geo_schedule_scope CHECK ((scope_type = 'project' AND scope_id IS NOT NULL) OR (scope_type = 'global' AND scope_id IS NULL) OR scope_type NOT IN ('project', 'global'));

ALTER TABLE geo_monitor_schedule ADD CONSTRAINT ck_geo_schedule_managed_by CHECK ((managed_by = 'platform' AND code IS NOT NULL) OR (managed_by = 'project' AND scope_type = 'project' AND task_class = 'business' AND task_type = 'monitor_run' AND code IS NULL) OR managed_by NOT IN ('platform', 'project'));

ALTER TABLE geo_monitor_schedule ADD CONSTRAINT ck_geo_schedule_trigger CHECK ((trigger_type = 'cron' AND cron_expr IS NOT NULL AND timezone IS NOT NULL AND interval_seconds IS NULL AND anchor_at IS NULL) OR (trigger_type = 'interval' AND interval_seconds IS NOT NULL AND interval_seconds > 0 AND anchor_at IS NOT NULL AND cron_expr IS NULL AND timezone IS NULL) OR trigger_type NOT IN ('cron', 'interval'));

ALTER TABLE geo_monitor_schedule ADD CONSTRAINT ck_geo_schedule_misfire_policy CHECK (misfire_policy IN ('fire_once', 'ignore'));

ALTER TABLE geo_monitor_schedule DROP CONSTRAINT ck_geo_monitor_schedule_misfire_policy;

ALTER TABLE geo_monitor_schedule_execution_log ALTER COLUMN task_class SET NOT NULL;

ALTER TABLE geo_monitor_schedule_execution_log ALTER COLUMN task_class DROP DEFAULT;

ALTER TABLE geo_monitor_schedule_execution_log ALTER COLUMN task_type SET NOT NULL;

ALTER TABLE geo_monitor_schedule_execution_log ALTER COLUMN task_type DROP DEFAULT;

ALTER TABLE geo_monitor_schedule_execution_log ALTER COLUMN trigger_type SET NOT NULL;

ALTER TABLE geo_monitor_schedule_execution_log ALTER COLUMN trigger_type DROP DEFAULT;

ALTER TABLE geo_monitor_schedule_execution_log ALTER COLUMN scope_type SET NOT NULL;

ALTER TABLE geo_monitor_schedule_execution_log ALTER COLUMN scope_type DROP DEFAULT;

ALTER TABLE geo_monitor_schedule DROP CONSTRAINT geo_monitor_schedule_project_id_fkey;

ALTER TABLE geo_monitor_schedule_execution_log DROP CONSTRAINT geo_monitor_schedule_execution_log_project_id_fkey;

ALTER TABLE geo_monitor_schedule_execution_log DROP CONSTRAINT geo_monitor_schedule_execution_log_run_id_fkey;

DROP INDEX uq_geo_monitor_schedule_project_name;

DROP INDEX ix_geo_monitor_schedule_project_enabled;

DROP INDEX ix_geo_schedule_execution_log_project_planned;

UPDATE alembic_version SET version_num='geo_monitoring_0053' WHERE alembic_version.version_num = 'geo_monitoring_0052';

-- Running upgrade geo_monitoring_0053 -> geo_monitoring_0054

ALTER TABLE geo_monitor_schedule RENAME TO geo_schedule;

ALTER TABLE geo_monitor_schedule_execution_log RENAME TO geo_schedule_execution_log;

ALTER TABLE geo_schedule RENAME CONSTRAINT geo_monitor_schedule_pkey TO geo_schedule_pkey;

ALTER SEQUENCE geo_monitor_schedule_id_seq RENAME TO geo_schedule_id_seq;

ALTER TABLE geo_schedule_execution_log RENAME CONSTRAINT geo_monitor_schedule_execution_log_pkey TO geo_schedule_execution_log_pkey;

ALTER SEQUENCE geo_monitor_schedule_execution_log_id_seq RENAME TO geo_schedule_execution_log_id_seq;

ALTER TABLE geo_schedule_execution_log RENAME CONSTRAINT geo_monitor_schedule_execution_log_schedule_id_fkey TO geo_schedule_execution_log_schedule_id_fkey;

UPDATE alembic_version SET version_num='geo_monitoring_0054' WHERE alembic_version.version_num = 'geo_monitoring_0053';

-- Running upgrade geo_monitoring_0054 -> geo_monitoring_0055

ALTER TABLE geo_schedule DROP COLUMN project_id;

ALTER TABLE geo_schedule_execution_log DROP COLUMN project_id;

ALTER TABLE geo_schedule_execution_log DROP COLUMN run_id;

ALTER TABLE geo_schedule_execution_log DROP COLUMN blocking_run_id;

UPDATE alembic_version SET version_num='geo_monitoring_0055' WHERE alembic_version.version_num = 'geo_monitoring_0054';

COMMIT;
