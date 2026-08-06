-- AI 应用监测模块 PostgreSQL 一键建表脚本（空库专用）
-- 适用：PostgreSQL 14+
-- 执行方式：psql "$DATABASE_URL" -f init_geo_monitoring.sql
-- 生成依据：alembic upgrade head --sql（head = geo_monitoring_0031，2026-08-05）
-- 说明：本文件是迁移链 0001→0031 对空库的等价 SQL 转录（含 alembic_version 状态），
--       已按 Contract 0031 收敛：12 张旧表（含旧 geo_brand_sentiment_phrase）的
--       CREATE/ALTER/INDEX/回填/DROP 语句整体移除，保留重命名
--       geo_observation_sentiment_phrase -> geo_brand_sentiment_phrase，
--       初始化结果与执行完整迁移后的空库完全一致（最终 schema 无旧表）。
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
    confidence NUMERIC(8, 4) NOT NULL,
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
