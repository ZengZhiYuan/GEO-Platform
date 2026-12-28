"""AI 应用监测服务配置。"""

from __future__ import annotations

import json
import logging
import os
import threading
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

from pydantic import BaseModel, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.core.nacos_config import _NACOS_BOOTSTRAP_KEYS, fetch_nacos_config


class YuanbaoCredential(BaseModel):
    secret_id: str
    secret_key: str


class ApiAuthTokenEntry(BaseModel):
    token: str
    tenant_id: int = Field(default=1, ge=1)
    actor_id: int | None = None


# 将 URL 脱敏为 scheme://host:port/path 摘要，用于日志与探针
def _url_target_summary(value: str) -> str:
    parsed = urlparse(value)
    netloc = parsed.hostname or ""
    if parsed.port is not None:
        netloc = f"{netloc}:{parsed.port}"
    path = parsed.path or ""
    return f"{parsed.scheme}://{netloc}{path}"


# 校验连接 URL 的 scheme 与 host 是否合法
def _validate_url_scheme(
    value: str, field_name: str, allowed_prefixes: tuple[str, ...]
) -> str:
    parsed = urlparse(value)
    if not parsed.scheme:
        raise ValueError(f"{field_name} must be a valid URL")
    if not any(
        parsed.scheme == prefix or parsed.scheme.startswith(f"{prefix}+")
        for prefix in allowed_prefixes
    ):
        allowed = ", ".join(allowed_prefixes)
        raise ValueError(f"{field_name} scheme must start with one of: {allowed}")
    if parsed.scheme.startswith("sqlite"):
        return value
    if not parsed.hostname:
        raise ValueError(f"{field_name} must include a host")
    return value


# 校验 Nacos 地址格式为 host:port 列表
def _validate_nacos_addresses(value: str) -> str:
    for address in value.split(","):
        address = address.strip()
        if not address:
            raise ValueError("NACOS_SERVER_ADDRESSES contains an empty address")
        if "://" in address or "/" in address:
            raise ValueError("NACOS_SERVER_ADDRESSES must use host:port entries")
        host, separator, port = address.rpartition(":")
        if not host or separator != ":" or not port.isdigit():
            raise ValueError("NACOS_SERVER_ADDRESSES must use host:port entries")
    return value


# 解析逗号分隔的整数列表（投影重试延迟等），空白项忽略
def _parse_comma_separated_int_list(value: str | list[str] | None) -> list[int]:
    if value is None:
        return []
    if isinstance(value, list):
        items = value
    else:
        items = str(value).split(",")
    parsed: list[int] = []
    for item in items:
        token = item.strip()
        if not token:
            continue
        try:
            parsed.append(int(token))
        except ValueError as exc:
            raise ValueError(
                "must be a comma-separated list of integers"
            ) from exc
    return parsed


# 小红书标题匹配项目 ID 的数据库有符号 BIGINT 上界
_WORK_CITATION_PROJECT_ID_MAX = 9223372036854775807


# 严格解析小红书标题匹配项目 ID：空白关闭；非空列表中的空项/非法项直接报错。
def _parse_work_citation_xhs_title_project_ids(
    value: str | None,
) -> frozenset[int]:
    if value is None:
        return frozenset()
    raw = str(value)
    if not raw.strip():
        return frozenset()
    parsed: set[int] = set()
    for item in raw.split(","):
        token = item.strip()
        if not token or not token.isascii() or not token.isdigit():
            raise ValueError(
                "WORK_CITATION_XHS_TITLE_MATCH_PROJECT_IDS must be a comma-separated "
                "list of positive integer project IDs"
            )
        project_id = int(token)
        if not 1 <= project_id <= _WORK_CITATION_PROJECT_ID_MAX:
            raise ValueError(
                "WORK_CITATION_XHS_TITLE_MATCH_PROJECT_IDS project IDs must be within "
                f"1..{_WORK_CITATION_PROJECT_ID_MAX}"
            )
        parsed.add(project_id)
    return frozenset(parsed)


# 解析逗号分隔的 API Key 列表并去重
def _parse_comma_separated_keys(value: str | list[str] | None) -> list[str]:
    if value is None:
        return []
    if isinstance(value, list):
        items = value
    else:
        items = str(value).split(",")
    seen: set[str] = set()
    parsed: list[str] = []
    for item in items:
        key = item.strip()
        if not key or key in seen:
            continue
        seen.add(key)
        parsed.append(key)
    return parsed


# 从 JSON 字符串或列表解析元宝平台凭证
def _parse_yuanbao_credentials(value: Any) -> list[YuanbaoCredential]:
    if value is None or value == "" or value == "[]":
        return []
    if isinstance(value, str):
        try:
            raw = json.loads(value)
        except json.JSONDecodeError as exc:
            raise ValueError("YUANBAO_CREDENTIALS_JSON must be a JSON array") from exc
    elif isinstance(value, list):
        raw = value
    else:
        raise ValueError("YUANBAO_CREDENTIALS_JSON must be a JSON array")
    if not isinstance(raw, list):
        raise ValueError("YUANBAO_CREDENTIALS_JSON must be a JSON array")
    credentials: list[YuanbaoCredential] = []
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            raise ValueError(
                f"YUANBAO_CREDENTIALS_JSON[{index}] must be an object with "
                "secret_id and secret_key"
            )
        secret_id = str(item.get("secret_id", "")).strip()
        secret_key = str(item.get("secret_key", "")).strip()
        if not secret_id or not secret_key:
            raise ValueError(
                f"YUANBAO_CREDENTIALS_JSON[{index}] must include non-empty "
                "secret_id and secret_key"
            )
        credentials.append(
            YuanbaoCredential(secret_id=secret_id, secret_key=secret_key)
        )
    return credentials


# 确保目录存在，不存在则递归创建（报告/运行轨迹等存储目录通用）
def _ensure_dir(value: str, *, label: str) -> str:
    path = Path(value)
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ValueError(f"{label} is not creatable: {exc}") from exc
    return value


# 确保报告存储目录存在，不存在则递归创建
def _ensure_report_storage_dir(value: str) -> str:
    return _ensure_dir(value, label="REPORT_STORAGE_DIR")


# 将空白字符串规范化为 None
def _optional_text(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


# 判断是否为生产环境画像（fail-fast 校验入口）
def _is_production_env(app_env: str) -> bool:
    return app_env.strip().lower() in {"prod", "production"}


_FORBIDDEN_ANALYTICS_CACHE_HOSTS = frozenset(
    {"localhost", "127.0.0.1", "::1", "0.0.0.0"}
)
_FORBIDDEN_ANALYTICS_CACHE_HOST_SUFFIXES = (
    ".test",
    ".invalid",
    ".localhost",
    ".local",
)


def _is_forbidden_analytics_cache_host(host: str) -> bool:
    normalized = host.strip().lower().rstrip(".")
    if not normalized:
        return True
    if normalized in _FORBIDDEN_ANALYTICS_CACHE_HOSTS:
        return True
    if normalized.startswith("test-"):
        return True
    return any(
        normalized.endswith(suffix) for suffix in _FORBIDDEN_ANALYTICS_CACHE_HOST_SUFFIXES
    )


# 生产环境要求关键开关必须显式写入进程环境变量，避免误用代码默认值
def _require_explicit_env_var(name: str) -> None:
    if name not in os.environ:
        raise ValueError(f"{name} must be explicitly set when APP_ENV=prod")


_PRODUCTION_MOLIZHISHU_EXPLICIT_ENV_VARS = (
    "MOLIZHISHU_ENABLED",
    "MOLIZHISHU_API_TOKEN",
    "MOLIZHISHU_PROVIDER_BATCH_ENABLED",
)


class Settings(BaseSettings):
    # 同时兼容从项目根目录或 backend/ 目录启动的两种情况
    model_config = SettingsConfigDict(
        env_file=("../.env", ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
    )

    # 应用
    APP_NAME: str = "ai-application-monitoring"
    APP_ENV: str = "dev"
    DEBUG: bool = Field(default=False, validation_alias="APP_DEBUG")
    APP_TIMEZONE: str = "UTC"

    # 后端服务
    BACKEND_HOST: str = "0.0.0.0"
    BACKEND_PORT: int = 8000

    # 接口前缀
    API_PREFIX: str = "/api"

    # 数据库：本地运行必须从 .env 提供，禁止在代码中硬编码服务器地址。
    DATABASE_URL: str = Field(...)
    DB_ECHO: bool = False
    DB_POOL_SIZE: int = 5
    DB_MAX_OVERFLOW: int = 10
    DB_POOL_PRE_PING: bool = True

    # Redis / 异步任务基础设施
    REDIS_URL: str = Field(...)
    DRAMATIQ_BROKER: str = "redis"

    # 12 位事实 ID 号段命名空间（全局登记唯一，范围 10..99；禁止互迁环境复用）
    ID_SEGMENT_NAMESPACE: int = Field(...)

    # 独立 analytics 页面缓存 Redis（禁止回退/复用 REDIS_URL 或 Dramatiq 连接池）
    ANALYTICS_CACHE_ENABLED: bool = False
    ANALYTICS_CACHE_REDIS_HOST: str | None = None
    ANALYTICS_CACHE_REDIS_PORT: int = Field(default=6379, ge=1, le=65535)
    ANALYTICS_CACHE_REDIS_DATABASE: int = Field(default=0, ge=0)
    ANALYTICS_CACHE_REDIS_USERNAME: str | None = None
    ANALYTICS_CACHE_REDIS_PASSWORD: SecretStr | None = None
    ANALYTICS_CACHE_REDIS_TIMEOUT_MS: int = Field(default=10000, gt=0)
    ANALYTICS_CACHE_REDIS_SSL_ENABLED: bool = False
    # 固定 7 天 TTL；用 int + validator，避免 Literal 无法解析 env 字符串 "604800"。
    ANALYTICS_CACHE_TTL_SECONDS: int = Field(default=604800)
    ANALYTICS_CACHE_LOCK_SECONDS: int = Field(default=300, gt=0)
    ANALYTICS_CACHE_MAX_VALUE_BYTES: int = Field(default=8 * 1024 * 1024, gt=0)
    ANALYTICS_CACHE_KEY_VERSION: str = "v1"

    # Nacos：默认禁用；本地联调从 .env 显式开启并提供服务地址。
    NACOS_ENABLED: bool = False
    NACOS_SERVER_ADDRESSES: str | None = None
    NACOS_NAMESPACE: str | None = None
    NACOS_GROUP: str = "DEFAULT_GROUP"
    NACOS_USERNAME: str | None = None
    NACOS_PASSWORD: str | None = None
    NACOS_ACCESS_TOKEN: str | None = None
    NACOS_CONFIG_DATA_ID: str | None = None

    # 采集
    COLLECTION_REQUEST_TIMEOUT_SECONDS: int = 60
    COLLECTION_MAX_ATTEMPTS: int = 3
    COLLECTION_RETRY_BASE_SECONDS: int = 2
    COLLECTION_AIDSO_MAX_POLLS: int = 120
    COLLECTION_MAX_CONCURRENCY: int = 10
    COLLECTION_RAW_RESPONSE_ENABLED: bool = True

    # 作品引用追踪（完成历史回填验收后显式开启）
    WORK_CITATION_TRACKING_ENABLED: bool = False
    # 指定项目的小红书作品引用标题匹配；英文逗号分隔项目 ID，空值使用现有 URL 规则。
    WORK_CITATION_XHS_TITLE_MATCH_PROJECT_IDS: str = ""
    WORK_TRACKING_IMPORT_MAX_BYTES: int = Field(default=5 * 1024 * 1024, gt=0)
    WORK_TRACKING_IMPORT_MAX_UNCOMPRESSED_BYTES: int = Field(
        default=20 * 1024 * 1024, gt=0
    )
    WORK_TRACKING_IMPORT_MAX_ROWS: int = Field(default=1000, ge=1, le=1000)
    WORK_TRACKING_EXPORT_MAX_WORKS: int = Field(default=10000, ge=1)
    WORK_TRACKING_EXPORT_MAX_EVENTS: int = Field(default=50000, ge=1)
    # 新增/导入作品时对未命中官方域名/缓存/规则的域名请求内调用 LLM 域名分类
    # 并写回 geo_domain_source_type 缓存表；关闭时未命中域名直接落 other
    WORK_TRACKING_LLM_SOURCE_CLASSIFY_ENABLED: bool = True
    WORK_TRACKING_LINK_CHECK_ENABLED: bool = False
    WORK_TRACKING_LINK_CHECK_PROXY_URL: str | None = None
    WORK_TRACKING_LINK_CHECK_PROXY_ENFORCES_SSRF: bool = False
    WORK_TRACKING_LINK_CHECK_PROXY_ENFORCES_HARD_TIMEOUT: bool = False
    # 受控代理签名密钥文件（Docker secret 挂载路径）。生产开启链接检查时必填；
    # 全局配置阶段只校验路径非空，内容由专用 Worker preflight 读取校验。
    WORK_TRACKING_LINK_CHECK_PROXY_DEADLINE_KEYS_FILE: str | None = None
    # 宿主机防火墙就绪契约文件（容器内固定路径，Compose 以只读 bind 挂载
    # 宿主 /etc/link-check-proxy/firewall.ready，create_host_path: false）。
    # 无论 WORK_TRACKING_LINK_CHECK_ENABLED 是否开启，专用 Worker preflight
    # 都先严格校验该契约（设计 §6）；失败退出码 2，不启动 Dramatiq 消费进程。
    WORK_TRACKING_LINK_CHECK_FIREWALL_READY_FILE: str = (
        "/run/link-check-firewall/firewall.ready"
    )
    WORK_TRACKING_LINK_CHECK_TIMEOUT_SECONDS: int = Field(default=10, gt=0, le=120)
    WORK_TRACKING_LINK_CHECK_MAX_REDIRECTS: int = Field(default=5, ge=0, le=10)
    WORK_TRACKING_LINK_CHECK_MAX_RESPONSE_BYTES: int = Field(
        default=1024 * 1024, gt=0
    )
    WORK_TRACKING_LINK_CHECK_MAX_CONCURRENCY: int = Field(default=4, ge=1, le=64)
    WORK_TRACKING_LINK_CHECK_BATCH_SIZE: int = Field(default=100, ge=1, le=1000)
    # 周期复查以「维护业务日」为间隔；兼容发布期换算由使用方按天计算，不再直接
    # 计算 checked_at + 24 小时（任务 7 将替换边界逻辑本身）。
    WORK_TRACKING_LINK_CHECK_RECHECK_DAYS: int = Field(default=1, ge=1, le=30)
    # 每日周期复查只覆盖维护边界前滚动 N 天内创建的作品；不限制首次检查。
    WORK_TRACKING_LINK_CHECK_RECHECK_WINDOW_DAYS: int = Field(
        default=30, ge=1, le=365
    )
    WORK_TRACKING_LINK_CHECK_SCAN_SECONDS: int = Field(default=300, ge=60, le=86400)
    WORK_TRACKING_LINK_CHECK_JITTER_SECONDS: int = Field(
        default=7200, ge=0, le=86400
    )
    WORK_TRACKING_LINK_CHECK_PER_DOMAIN_CONCURRENCY: int = Field(
        default=1, ge=1, le=64
    )
    # 同域名最小请求间隔（秒）：防止集中导入期间对同一域名突发打满限流
    WORK_TRACKING_LINK_CHECK_PER_DOMAIN_MIN_INTERVAL_SECONDS: int = Field(
        default=1, ge=1, le=3600
    )

    # 作品引用投影（写/读开关分离；回填、对账与容量验收完成前 READ 保持 false）
    WORK_CITATION_PROJECTION_ENABLED: bool = False
    WORK_CITATION_WORK_STATE_ENABLED: bool = False
    WORK_CITATION_PROJECTION_SCHEDULER_ENABLED: bool = False
    WORK_CITATION_FINE_GRAINED_LOCK_ENABLED: bool = False
    WORK_CITATION_PROJECTION_READ_ENABLED: bool = False
    WORK_CITATION_PROJECTION_BATCH_SIZE: int = Field(default=100, ge=1, le=1000)
    # 全局活动上限与 P0/P1 保留槽位：三者必须满足 P0 + P1 == MAX_IN_FLIGHT
    WORK_CITATION_PROJECTION_MAX_IN_FLIGHT: int = Field(default=8, ge=1, le=64)
    WORK_CITATION_PROJECTION_P1_RESERVED_SLOTS: int = Field(default=7, ge=0, le=64)
    WORK_CITATION_PROJECTION_P0_RESERVED_SLOTS: int = Field(default=1, ge=0, le=64)
    WORK_CITATION_PROJECTION_SAME_PROJECT_RUN_BARRIER_ENABLED: bool = True
    # 消息交付租约：Scheduler 认领并把消息交给 Broker 后、Actor 确认开始前的短租约
    WORK_CITATION_PROJECTION_DISPATCH_LEASE_SECONDS: int = Field(
        default=120, ge=1, le=3600
    )
    WORK_CITATION_PROJECTION_EXECUTION_LEASE_SECONDS: int = Field(
        default=360, ge=1, le=3600
    )
    WORK_CITATION_PROJECTION_RUN_BARRIER_LEASE_SECONDS: int = Field(
        default=360, ge=1, le=86400
    )
    WORK_CITATION_NEW_WORK_DEBOUNCE_SECONDS: int = Field(
        default=120, ge=1, le=86400
    )
    WORK_CITATION_RUN_MAX_AFFECTED_WORKS: int = Field(default=2000, ge=1)
    # 每日 04:00 深度维护（URL 周期复查、WorkState 补建、缺失 RunState 补偿）；
    # 时间与启用由 geo_schedule 平台行控制（Task 16 已删除旧时刻 Settings 键）。
    WORK_CITATION_MAINTENANCE_BATCH_SIZE: int = Field(default=100, ge=1, le=1000)
    WORK_CITATION_MAINTENANCE_MAX_CANDIDATES: int = Field(default=5000, ge=1)
    WORK_CITATION_PROJECTION_MAX_ATTEMPTS: int = Field(default=4, ge=1, le=20)
    WORK_CITATION_PROJECTION_ACTOR_TIME_LIMIT_SECONDS: int = Field(
        default=300, ge=1, le=3600
    )
    WORK_CITATION_PROJECTION_STATEMENT_TIMEOUT_SECONDS: int = Field(
        default=120, ge=1, le=3600
    )
    WORK_CITATION_PROJECTION_LOCK_TIMEOUT_SECONDS: int = Field(
        default=5, ge=1, le=3600
    )
    WORK_CITATION_PROJECTION_RETRY_DELAYS_SECONDS: str = "30,120,300"
    # Run 缺失状态补偿回看窗口（与作品回看 WORK_CITATION_WORK_BACKFILL_DAYS 解耦）
    WORK_CITATION_PROJECTION_BACKFILL_DAYS: int = Field(default=180, ge=1, le=3660)
    WORK_CITATION_WORK_BACKFILL_DAYS: int = Field(default=30, ge=1, le=3660)
    WORK_CITATION_RECONCILE_INCREMENTAL_LOOKBACK_HOURS: int = Field(
        default=48, ge=1, le=8760
    )
    WORK_CITATION_RECONCILE_DAILY_SAMPLE_PERCENT: int = Field(
        default=1, ge=0, le=100
    )
    WORK_CITATION_RECONCILE_WEEKLY_FULL_DRY_RUN_ENABLED: bool = False

    # 平台适配器
    DOUBAO_ENABLED: bool = False
    DOUBAO_BASE_URL: str = "https://ark.cn-beijing.volces.com/api/v3"
    DOUBAO_MODEL: str = ""
    DOUBAO_API_KEYS: str = ""

    QWEN_ENABLED: bool = False
    QWEN_BASE_URL: str = "https://dashscope.aliyuncs.com/compatible-mode/v1"
    QWEN_MODEL: str = ""
    QWEN_API_KEYS: str = ""

    YUANBAO_ENABLED: bool = False
    YUANBAO_BASE_URL: str = "https://hunyuan.tencentcloudapi.com"
    YUANBAO_MODEL: str = ""
    YUANBAO_CREDENTIALS_JSON: str = "[]"

    DEEPSEEK_ENABLED: bool = False
    DEEPSEEK_BASE_URL: str = "https://api.deepseek.com"
    DEEPSEEK_MODEL: str = ""
    DEEPSEEK_API_KEYS: str = ""

    KIMI_ENABLED: bool = False
    KIMI_BASE_URL: str = "https://api.moonshot.cn/v1"
    KIMI_MODEL: str = ""
    KIMI_API_KEYS: str = ""

    AIDSO_ENABLED: bool = False  # 历史兼容：续跑 pending Aidso 任务；新建 Run 不得使用 aidso
    AIDSO_BASE_URL: str = "https://odapi.aidso.com"
    AIDSO_API_TOKEN: str = ""

    MOLIZHISHU_ENABLED: bool = False
    MOLIZHISHU_BASE_URL: str = (
        "https://business-api.molizhishu.com/api/business/monitor"
    )
    MOLIZHISHU_API_TOKEN: str = ""
    MOLIZHISHU_REQUEST_TIMEOUT_SECONDS: int = 30
    COLLECTION_MOLIZHISHU_MAX_POLLS: int = 360
    COLLECTION_MOLIZHISHU_POLL_DELAY_SECONDS: int = 8
    MOLIZHISHU_PROVIDER_BATCH_ENABLED: bool = True
    MOLIZHISHU_PROVIDER_BATCH_MAX_SUBTASKS: int = 100
    MOLIZHISHU_DEFAULT_SCREENSHOT: int = 0
    MOLIZHISHU_CALLBACK_ENABLED: bool = False
    MOLIZHISHU_CALLBACK_TOKEN: str = ""
    MOLIZHISHU_REGIONS_URL: str = (
        "https://business-api.molizhishu.com/api/business/eip-edge/ports/city-info"
    )
    MOLIZHISHU_REGIONS_CACHE_SECONDS: int = 300
    MOLIZHISHU_MODELS_URL: str = (
        "https://business-api.molizhishu.com/api/business/system/models"
    )

    # Agent LLM
    AGENT_LLM_BASE_URL: str = ""
    AGENT_LLM_API_KEY: str = ""
    AGENT_LLM_MODEL: str = ""
    AGENT_LLM_PROVIDER: str = "openai_compatible"
    AGENT_LLM_TIMEOUT_SECONDS: int = 90
    AGENT_LLM_MAX_ATTEMPTS: int = 3
    AGENT_LLM_RETRY_BASE_SECONDS: float = Field(default=0.5, gt=0)
    AGENT_LLM_RETRY_MAX_DELAY_SECONDS: float = Field(default=2.0, gt=0)
    AGENT_LLM_RETRY_JITTER_SECONDS: float = Field(default=0.25, ge=0)
    # 域名分类器 JSON Mode 开关（默认关闭）：仅当该开关与请求级 enable_json_mode
    # 同时开启时，才对 source_domain_classifier 发送
    # response_format={"type": "json_object"}；其它 Agent 调用不受影响。
    AGENT_LLM_DOMAIN_CLASSIFIER_JSON_MODE_ENABLED: bool = False

    # 全域 LLM 失败审计日志（geo_llm_call_log）
    LLM_FAILURE_LOG_ENABLED: bool = True
    LLM_FAILURE_LOG_MAX_CHARS: int = 20000
    # 失败日志物理保留天数；0 表示禁用自动清理
    LLM_FAILURE_LOG_RETENTION_DAYS: int = Field(default=90, ge=0)

    # HTTP API 调用入参日志：只输出固定字段集；内建敏感字段强制脱敏。
    # MAX_BODY_CHARS 为脱敏、序列化后的正文最大记录字符数，必须大于 0。
    # MAX_CAPTURE_BYTES 为请求体捕获字节上限：Content-Length 超过该值的
    # 请求不读取正文，日志降级为 body_type="omitted"，不影响下游路由。
    # SENSITIVE_FIELDS 为可追加的、逗号分隔的字段名，与内建字段并集生效。
    HTTP_REQUEST_LOG_ENABLED: bool = True
    HTTP_REQUEST_LOG_MAX_BODY_CHARS: int = 20000
    HTTP_REQUEST_LOG_MAX_CAPTURE_BYTES: int = 1048576
    HTTP_REQUEST_LOG_SENSITIVE_FIELDS: str = ""

    # 分析可靠性：running 卡死的 stale 判定与自动重试上限。
    # 必须 >= analyze_run actor 的 time_limit（3600000ms）：低于 time_limit 时，
    # 仍在正常运行（未超时被杀）的分析会被误判 stale 重复入队，同一 Run 并发
    # 分析在引用回写阶段曾触发 PostgreSQL 死锁（见
    # docs/change-notes/analysis-stage-citation-backfill-deadlock.md）。
    ANALYSIS_STALE_SECONDS: int = 3600
    ANALYSIS_MAX_AUTO_RETRIES: int = 3
    # 分析 Agent LLM 最大并发数：仅作用于推荐分类 / 平台洞察 / 品牌情绪的
    # 平台级与品牌级并发；配置为 1 时严格恢复串行执行。
    ANALYSIS_LLM_MAX_CONCURRENCY: int = 4
    # 品牌情感短语本地校验的最低 LLM 置信度。
    MIN_SENTIMENT_PHRASE_CONFIDENCE: Decimal = Field(
        default=Decimal("0.40"),
        ge=Decimal("0"),
        le=Decimal("1"),
    )
    # 第一期评价词引用溯源：默认关闭。关闭时新来源接口 404，分析写路径不
    # 生成引用关联；历史数据由显式回填脚本处理。
    SENTIMENT_SOURCE_ENABLED: bool = False

    # 排名竞争力得分衰减因子 p：指数排名价值 u(r) = p ** (r - 1)。
    # 合法范围 0.5 < p < 1；默认 0.65。配置来源优先级与其它业务键一致：
    # Nacos > 进程环境变量 > .env > 默认值。
    # 热更新：API 进程中行内 settings 读取随 Nacos 热更新即时生效；
    # CollectionRuntime / 适配器启动期捕获的旧值需重启才能切换。
    RANK_COMPETITIVENESS_DECAY_FACTOR: Decimal = Field(
        default=Decimal("0.65"),
        gt=Decimal("0.5"),
        lt=Decimal("1"),
    )

    # AI 生成辅助（O5）
    AI_GENERATION_LLM_ENABLED: bool = True
    AI_GENERATION_TIMEOUT_SECONDS: int = 30
    AI_GENERATION_MAX_ATTEMPTS: int = 1
    AI_GENERATION_MAX_INPUT_CHARS: int = 4000

    # 评价标签聚类（O6）
    EVALUATION_TAGS_LLM_ENABLED: bool = True
    EVALUATION_TAGS_LLM_MIN_ANSWERS: int = 3
    EVALUATION_TAGS_LLM_MAX_ANSWERS: int = 50
    EVALUATION_TAGS_LLM_TIMEOUT_SECONDS: int = 30
    EVALUATION_TAGS_LLM_MAX_INPUT_CHARS: int = 8000

    # 调度
    SCHEDULER_ENABLED: bool = False
    SCHEDULER_TIMEZONE: str = "Asia/Shanghai"
    SCHEDULER_POLL_SECONDS: int = 30
    # 调度执行日志租约（秒）：started 日志写入 lease_expires_at = now + 该值；
    # 到期后仅由恢复器收敛为 dispatch_outcome_unknown，迟到回调不得覆盖终态。
    SCHEDULE_EXECUTION_LEASE_SECONDS: int = Field(default=60, ge=10, le=600)
    # 执行日志物理保留天数：终态日志超过保留期后由维护任务分批清理。
    SCHEDULE_EXECUTION_LOG_RETENTION_DAYS: int = Field(default=90, gt=0)
    # 清理 Worker 单批物理删除的执行日志行数上限。
    SCHEDULE_EXECUTION_LOG_PURGE_BATCH_SIZE: int = Field(default=1000, ge=1, le=10000)

    # 应用可观测性（Prometheus）。默认关闭；启用 API 指标时必须提供独立
    # Bearer Token，禁止默认弱 token。Worker/Scheduler 指标端口只监听回环，
    # 生产通过受限 SSH 隧道抓取。
    METRICS_ENABLED: bool = False
    METRICS_TOKEN: SecretStr | None = None
    METRICS_EXCLUDED_PATHS: str = (
        "/metrics,/api/health,/api/ready,"
        "/api/geo-monitoring/health,/api/geo-monitoring/ready,"
        "/api/v1/geo-monitoring/health,/api/v1/geo-monitoring/ready,"
        "/docs,/redoc,/openapi.json,/favicon.ico"
    )
    # API 专用指标端口：0 表示关闭；生产容器内监听 0.0.0.0:9194，
    # 宿主机只映射 127.0.0.1:19190。主业务端口的 /metrics 仍受 Bearer 保护。
    API_METRICS_HOST: str = "127.0.0.1"
    API_METRICS_PORT: int = Field(default=0, ge=0, le=65535)

    # Dramatiq Worker 原生 Prometheus 中间件。WORKER_METRICS_DB_DIR 必须每个
    # Worker 服务/副本独立；生产 Compose 显式指定。
    WORKER_METRICS_ENABLED: bool = False
    WORKER_METRICS_HOST: str = "127.0.0.1"
    WORKER_METRICS_PORT: int = Field(default=9191, ge=1, le=65535)
    WORKER_METRICS_DB_DIR: str = ""

    # Scheduler 进程内 ScheduleTelemetry 导出端口。
    SCHEDULER_METRICS_ENABLED: bool = False
    SCHEDULER_METRICS_HOST: str = "127.0.0.1"
    SCHEDULER_METRICS_PORT: int = Field(default=9192, ge=1, le=65535)

    # 业务状态/队列 state exporter。单一实例运行，scrape 只读缓存快照。
    STATE_EXPORTER_HOST: str = "127.0.0.1"
    STATE_EXPORTER_PORT: int = Field(default=9193, ge=1, le=65535)
    STATE_EXPORTER_REFRESH_SECONDS: int = Field(default=30, ge=5, le=3600)
    STATE_EXPORTER_QUERY_TIMEOUT_SECONDS: int = Field(default=10, ge=1, le=120)
    STATE_EXPORTER_STALE_AFTER_SECONDS: int = Field(default=90, ge=10, le=3600)
    OBSERVABILITY_BUSINESS_LOOKBACK_DAYS: int = Field(default=30, ge=1, le=3650)
    OBSERVABILITY_DRAMATIQ_NAMESPACE: str = "dramatiq"
    OBSERVABILITY_QUEUES: str = (
        "collection,work_tracking,work_link_check,analysis,report,"
        "analytics_cache,optimization_analysis,skeleton_analysis,"
        "article_generation,skeleton_task,maintenance"
    )
    # 阶段停滞阈值（秒）。默认值只是初始建议，必须按实际负载标定。
    OBSERVABILITY_STALL_RUN_PENDING_SECONDS: int = Field(default=600, ge=30)
    OBSERVABILITY_STALL_COLLECTION_RUNNING_SECONDS: int = Field(default=7200, ge=60)
    OBSERVABILITY_STALL_ANALYSIS_PENDING_SECONDS: int = Field(default=600, ge=30)
    OBSERVABILITY_STALL_ANALYSIS_RUNNING_SECONDS: int = Field(default=7200, ge=60)
    OBSERVABILITY_STALL_REPORT_PENDING_SECONDS: int = Field(default=600, ge=30)
    OBSERVABILITY_STALL_REPORT_GENERATING_SECONDS: int = Field(default=1800, ge=60)
    OBSERVABILITY_STALL_PROVIDER_BATCH_SECONDS: int = Field(default=7200, ge=60)
    OBSERVABILITY_STALL_PROJECTION_PENDING_SECONDS: int = Field(default=1800, ge=60)
    OBSERVABILITY_STALL_WORK_TRACKING_DUE_SECONDS: int = Field(default=3600, ge=60)
    # 核心业务结果监控（每日 Run / 每周报告 / 全部定时任务）。
    # 日 Run 查询回看：覆盖昨日 00:00 前后创建的计划 Run 与手动 Run。
    OBSERVABILITY_DAILY_RUN_LOOKBACK_HOURS: int = Field(default=72, ge=24, le=168)
    # 计划触发后允许创建 Run 的宽限；超过仍无 Run 记为 missed。
    OBSERVABILITY_RUN_CREATION_GRACE_SECONDS: int = Field(
        default=300, ge=30, le=3600
    )
    OBSERVABILITY_RUN_COLLECTION_TIMEOUT_SECONDS: int = Field(
        default=14400, ge=300, le=86400
    )
    OBSERVABILITY_RUN_ANALYSIS_TIMEOUT_SECONDS: int = Field(
        default=14400, ge=300, le=86400
    )
    OBSERVABILITY_WEEKLY_REPORT_TIMEOUT_SECONDS: int = Field(
        default=21600, ge=300, le=172800
    )
    # 定时任务执行次数统计窗口；最新计划状态另按 latest lookback 计算。
    OBSERVABILITY_SCHEDULE_EXECUTION_LOOKBACK_HOURS: int = Field(
        default=48, ge=1, le=168
    )
    OBSERVABILITY_SCHEDULE_LATEST_LOOKBACK_DAYS: int = Field(
        default=35, ge=1, le=365
    )
    OBSERVABILITY_SCHEDULE_DISPATCH_GRACE_SECONDS: int = Field(
        default=300, ge=30, le=3600
    )
    OBSERVABILITY_MAX_SCHEDULES: int = Field(default=2000, ge=1, le=50000)
    OBSERVABILITY_MAX_RUNS: int = Field(default=20000, ge=1, le=200000)
    OBSERVABILITY_MAX_EXECUTION_LOGS: int = Field(
        default=50000, ge=1, le=500000
    )
    OBSERVABILITY_MAX_SLOTS_PER_SCHEDULE: int = Field(
        default=5000, ge=1, le=100000
    )
    # 每任务允许完成时限默认值与覆盖（task_type=seconds,...）。
    OBSERVABILITY_TASK_DEFAULT_TIMEOUT_SECONDS: int = Field(
        default=21600, ge=300, le=604800
    )
    OBSERVABILITY_TASK_TIMEOUT_OVERRIDES: str = (
        "monitor_run=28800,optimization_analysis=86400,"
        "skeleton_analysis=86400,competitive_subscription=21600,"
        "failed_collection_backfill=21600"
    )

    # 报告
    REPORT_STORAGE_DIR: str = "./data/reports"
    REPORT_PUBLIC_BASE_URL: str = ""
    REPORT_RETENTION_DAYS: int = 90
    # 报告 PDF 渲染引擎与 HTML 预览开关
    REPORT_PDF_ENGINE: str = "chromium"
    REPORT_PDF_ENABLE_FALLBACK: bool = True
    REPORT_CHROMIUM_EXECUTABLE_PATH: str = ""
    REPORT_PDF_RENDER_TIMEOUT_MS: int = 30000
    REPORT_PREVIEW_ENABLED: bool = True
    # 报告 LLM 信源优化分析（competitive_periodic_v2 第 3 章）：报告专用开关、
    # 超时与有限重试；provider / base URL / 模型 / 密钥仍只来自 AGENT_LLM_*。
    # 有可分析信源但开关关闭时报告失败，不得静默交付空的第 3 章。
    REPORT_SOURCE_OPTIMIZATION_LLM_ENABLED: bool = True
    REPORT_SOURCE_OPTIMIZATION_LLM_TIMEOUT_SECONDS: int = Field(default=90, gt=0)
    REPORT_SOURCE_OPTIMIZATION_LLM_MAX_ATTEMPTS: int = Field(default=2, ge=1, le=5)
    # 周报运营复盘材料的确认入口：与项目访问权限分离。默认关闭（fail-closed），
    # 部署前由业务显式开启并配置可确认的操作者；鉴权启用时空名单拒绝全部确认。
    WEEKLY_OPERATIONS_CONFIRM_ENABLED: bool = False
    # 逗号分隔的可确认操作者 actor_id 列表（鉴权启用时生效）。
    WEEKLY_OPERATIONS_CONFIRM_ACTOR_IDS: str = ""

    # OSS 报告存储（新报告统一 OSS-only）。
    # 登录时按 Postman 同口径运行时加密：账号密码 + RSA 公钥 → AES 请求体 + encrypt-key。
    OSS_BASE_URL: str = ""
    OSS_CLIENT_ID: str = ""
    OSS_USERNAME: str = ""
    OSS_PASSWORD: SecretStr = SecretStr("")
    OSS_RSA_PUBLIC_KEY: str = ""
    OSS_TENANT_ID: str = "000000"
    OSS_CONNECT_TIMEOUT_SECONDS: int = Field(default=5, gt=0)
    OSS_READ_TIMEOUT_SECONDS: int = Field(default=30, gt=0)
    OSS_TOKEN_SAFETY_WINDOW_SECONDS: int = Field(default=60, ge=0)
    OSS_UPLOAD_PURPOSE_CODE: str = "geo-document"

    # 生成域 LLM（素材解析后的 AI 归纳等；独立于监测域 AGENT_LLM_*）
    GEO_GENERATE_LLM_BASE_URL: str = ""
    GEO_GENERATE_LLM_API_KEY: str = ""
    GEO_GENERATE_LLM_MODEL: str = ""
    GEO_GENERATE_LLM_TIMEOUT_SECONDS: int = Field(default=300, gt=0)
    # 生成域统一 LLM transport retry 请求预算：每个 LLM 阶段最多实际请求次数
    GEO_GENERATE_LLM_MAX_ATTEMPTS: int = Field(default=3, ge=1)
    GEO_GENERATE_OPTIMIZATION_REASON_ENABLED: bool = True
    # 单批次内优化理由 LLM 并发度（受控并行；与 Dramatiq worker 并发正交）
    GEO_GENERATE_OPTIMIZATION_REASON_CONCURRENCY: int = Field(default=4, gt=0)
    # 单项目优化分析 Dramatiq actor 墙钟时限（秒）；传给 time_limit 时 ×1000
    GEO_GENERATE_OPTIMIZATION_ANALYSIS_ACTOR_TIME_LIMIT_SECONDS: int = Field(
        default=1800, gt=0
    )
    GEO_GENERATE_MATERIAL_PARSE_STALE_SECONDS: int = Field(default=300, gt=0)
    GEO_GENERATE_AI_SUMMARY_STALE_SECONDS: int = Field(default=600, gt=0)

    # 生成域知识库向量服务（素材/竞品向量化；独立于 GEO_GENERATE_LLM_*）
    GEO_GENERATE_KB_BASE_URL: str = ""
    GEO_GENERATE_KB_API_KEY: str = ""
    GEO_GENERATE_KB_TIMEOUT_SECONDS: int = Field(default=60, gt=0)
    GEO_GENERATE_VECTORIZE_STALE_SECONDS: int = Field(default=300, gt=0)

    # 生成域信源文章骨架分析（确定性管线；凭证复用 GEO_GENERATE_LLM_*）
    # Stage A 信源域名白名单（逗号分隔，全取不截断；空白名单 = 选不到信源）；
    # 仅统计非目标导向问题（contains_brand=False）的引用
    GEO_GENERATE_SKELETON_SOURCE_DOMAIN_WHITELIST: str = Field(
        default=(
            "tw.trip.com,m.toutiao.com,m.dianping.com,"
            "iesdouyin.com,m.ctrip.com,zhuanlan.zhihu.com"
        )
    )
    # 分类单批 URL 数上限：token 预算之外的第二道闸门（动态分批见下）
    GEO_GENERATE_SKELETON_CLASSIFY_BATCH_SIZE: int = Field(default=200, gt=0)
    # 单次分类 LLM 调用总 token 预算（1 字符 ≈ 1.5 token 折算，动态分批依据）
    GEO_GENERATE_SKELETON_CLASSIFY_TOKEN_BUDGET: int = Field(default=256000, gt=0)
    # 正文缓存复用新鲜度（天），仅在读取复用时按 fetched_at + TTL 判定
    GEO_GENERATE_SKELETON_CONTENT_CACHE_TTL_DAYS: int = Field(default=7, gt=0)
    GEO_GENERATE_SKELETON_FETCH_TIMEOUT_SECONDS: int = Field(default=20, gt=0)
    GEO_GENERATE_SKELETON_PLAYWRIGHT_TIMEOUT_SECONDS: int = Field(default=30, gt=0)
    GEO_GENERATE_SKELETON_PLAYWRIGHT_CONCURRENCY: int = Field(default=3, gt=0)
    GEO_GENERATE_SKELETON_CHROMIUM_EXECUTABLE_PATH: str = ""
    GEO_GENERATE_SKELETON_FETCH_MAX_BYTES: int = Field(default=2_000_000, gt=0)
    GEO_GENERATE_SKELETON_FETCH_MAX_CHARS: int = Field(default=20_000, gt=0)
    # EveryInfra Social API 密钥（知乎/抖音正文获取）；缺省空值 = 运行期按单 URL
    # 软降级（fetch_error='api_key_missing'），不阻塞应用启动
    EVERYINFR_APIKEY: str = ""
    # 每个「信源 × 文章类型」combo 最多入选并尝试抓取的 URL 数
    GEO_GENERATE_SKELETON_SELECT_K: int = Field(default=30, ge=1, le=200)
    # 骨架分析每次 run 的数据窗口（天）：取近 N 天引用；不参与批次去重
    GEO_GENERATE_SKELETON_SCHEDULE_INTERVAL_DAYS: int = Field(default=7, gt=0)
    # 分类/组合 task Actor 墙钟与 lease；lease 必须严格大于对应 Actor 时限
    GEO_GENERATE_SKELETON_CLASSIFY_ACTOR_TIME_LIMIT_SECONDS: int = Field(
        default=900, gt=0
    )
    GEO_GENERATE_SKELETON_CLASSIFY_LEASE_SECONDS: int = Field(default=1200, gt=0)
    # 组合最坏预算：纯合成（不再含抓取；正文读缓存）——select N + 预算淘汰 +
    # 单阶段 LLM 3 次 × 300s 超时 ≈ 900s；1800s 留有余量，lease 严格大于 Actor 时限。
    GEO_GENERATE_SKELETON_COMBO_ACTOR_TIME_LIMIT_SECONDS: int = Field(
        default=1800, gt=0
    )
    GEO_GENERATE_SKELETON_COMBO_LEASE_SECONDS: int = Field(default=2100, gt=0)
    GEO_GENERATE_SKELETON_TASK_MAX_ATTEMPTS: int = Field(default=2, gt=0)
    # 调和批次大小（业务内部执行参数）；调和触发时间由 geo_schedule 平台行
    # skeleton.reconciliation 控制（Task 16 已删除旧间隔 Settings 键）。
    GEO_GENERATE_SKELETON_RECONCILE_TASK_BATCH_SIZE: int = Field(default=200, gt=0)
    GEO_GENERATE_SKELETON_RECONCILE_RUN_BATCH_SIZE: int = Field(default=50, gt=0)
    # run 级整体分析理由的 system+user 输入字符上限（run 创建时快照冻结）；
    # 部署应匹配实际模型窗口并预留输出空间
    GEO_GENERATE_SKELETON_RUN_ANALYSIS_MAX_PROMPT_CHARS: int = Field(
        default=500_000, gt=0
    )

    # 骨架周配置推送中台（文案生成系统）；加密登录复用 core.oss_login_crypto。
    # 前 5 项任一为空 = 功能关闭：run 收尾跳过推送，只记 info 日志（不报错）。
    # POST 路径 projectId 不在此配置：取 run 的本平台监测项目 ID（2026-10-19 修订）。
    GEO_GENERATE_COPYWRITING_BASE_URL: str = ""
    GEO_GENERATE_COPYWRITING_CLIENT_ID: str = ""
    GEO_GENERATE_COPYWRITING_USERNAME: str = ""
    GEO_GENERATE_COPYWRITING_PASSWORD: SecretStr = SecretStr("")
    GEO_GENERATE_COPYWRITING_RSA_PUBLIC_KEY: str = ""
    GEO_GENERATE_COPYWRITING_TENANT_ID: str = "000000"
    GEO_GENERATE_COPYWRITING_TIMEOUT_SECONDS: int = Field(default=30, gt=0)

    # 生成文章工作台（LangGraph agentic RAG；凭证复用 GEO_GENERATE_LLM_*）
    # agent 循环预算（映射 recursion_limit）；Actor 墙钟为兜底，两者职责不混用
    GEO_GENERATE_ARTICLE_AGENT_MAX_STEPS: int = Field(default=25, ge=1)
    GEO_GENERATE_ARTICLE_ACTOR_TIME_LIMIT_SECONDS: int = Field(default=1800, gt=0)
    # agent 运行轨迹日志：默认开启，每篇文章写一个纯文本轨迹文件；目录不可用时
    # 仅告警（轨迹丢失不影响生成业务与服务启动），生产应急可关闭
    GEO_GENERATE_AGENT_TRACE_ENABLED: bool = True
    GEO_GENERATE_AGENT_TRACE_DIR: str = "/app/logs/geo-generate/article_agent_trace"

    # 业务 API 鉴权（O7）
    API_AUTH_ENABLED: bool = False
    API_AUTH_DEFAULT_TENANT_ID: int = 1
    API_AUTH_BEARER_TOKENS: str = ""
    API_AUTH_TOKEN_MAP_JSON: str = "[]"

    @property
    def APP_DEBUG(self) -> bool:
        return self.DEBUG

    # 解析逗号分隔的 API Key 原始配置
    def parsed_api_keys(self, raw_value: str) -> list[str]:
        return _parse_comma_separated_keys(raw_value)

    # 解析投影重试延迟秒数列表（升序，例如 "30,120,300"）
    def parsed_work_citation_projection_retry_delays(self) -> list[int]:
        return _parse_comma_separated_int_list(
            self.WORK_CITATION_PROJECTION_RETRY_DELAYS_SECONDS
        )

    # 解析小红书标题匹配项目 ID（去重；非法项在 Settings 构造阶段已拒绝）
    def parsed_work_citation_xhs_title_match_project_ids(self) -> frozenset[int]:
        return _parse_work_citation_xhs_title_project_ids(
            self.WORK_CITATION_XHS_TITLE_MATCH_PROJECT_IDS
        )

    # 项目在当前进程配置下期望的匹配规则代号
    def work_citation_expected_matching_policy_code(self, project_id: int) -> str:
        if project_id in self.parsed_work_citation_xhs_title_match_project_ids():
            return "xhs_title_v1"
        return "url_v1"

    @field_validator("WORK_CITATION_XHS_TITLE_MATCH_PROJECT_IDS")
    @classmethod
    def _validate_work_citation_xhs_title_project_ids(cls, value: str) -> str:
        _parse_work_citation_xhs_title_project_ids(value)
        return value

    # 解析元宝平台 JSON 凭证配置
    def parsed_yuanbao_credentials(self) -> list[YuanbaoCredential]:
        return _parse_yuanbao_credentials(self.YUANBAO_CREDENTIALS_JSON)

    # 解析 API 鉴权 token 映射（JSON 数组优先，否则回退逗号分隔 token 列表）
    def parsed_api_auth_token_entries(self) -> list[ApiAuthTokenEntry]:
        raw_json = self.API_AUTH_TOKEN_MAP_JSON.strip()
        if raw_json and raw_json != "[]":
            try:
                parsed = json.loads(raw_json)
            except json.JSONDecodeError as exc:
                raise ValueError("API_AUTH_TOKEN_MAP_JSON must be a JSON array") from exc
            if not isinstance(parsed, list):
                raise ValueError("API_AUTH_TOKEN_MAP_JSON must be a JSON array")
            entries: list[ApiAuthTokenEntry] = []
            for index, item in enumerate(parsed):
                if not isinstance(item, dict):
                    raise ValueError(
                        f"API_AUTH_TOKEN_MAP_JSON[{index}] must be an object"
                    )
                token = str(item.get("token", "")).strip()
                if not token:
                    raise ValueError(
                        f"API_AUTH_TOKEN_MAP_JSON[{index}].token must be non-empty"
                    )
                tenant_id = int(item.get("tenant_id", self.API_AUTH_DEFAULT_TENANT_ID))
                actor_raw = item.get("actor_id")
                actor_id = int(actor_raw) if actor_raw is not None else None
                entries.append(
                    ApiAuthTokenEntry(
                        token=token,
                        tenant_id=tenant_id,
                        actor_id=actor_id,
                    )
                )
            return entries

        tokens = _parse_comma_separated_keys(self.API_AUTH_BEARER_TOKENS)
        return [
            ApiAuthTokenEntry(
                token=token,
                tenant_id=self.API_AUTH_DEFAULT_TENANT_ID,
                actor_id=self.API_AUTH_DEFAULT_TENANT_ID,
            )
            for token in tokens
        ]

    def api_auth_token_index(self) -> dict[str, ApiAuthTokenEntry]:
        index: dict[str, ApiAuthTokenEntry] = {}
        for entry in self.parsed_api_auth_token_entries():
            index[entry.token] = entry
        return index

    def lookup_api_auth_token(self, token: str) -> ApiAuthTokenEntry | None:
        return self.api_auth_token_index().get(token.strip())

    @property
    def weekly_operations_confirm_actor_ids(self) -> frozenset[int]:
        """周报材料确认操作者白名单（逗号分隔的 actor_id；非法项忽略）。"""
        ids: set[int] = set()
        for raw in (self.WEEKLY_OPERATIONS_CONFIRM_ACTOR_IDS or "").split(","):
            value = raw.strip()
            if not value:
                continue
            try:
                ids.add(int(value))
            except ValueError:
                continue
        return frozenset(ids)

    # 校验数据库 URL 必须为 postgresql 或 sqlite
    @field_validator("DATABASE_URL")
    @classmethod
    def validate_database_url(cls, value: str) -> str:
        return _validate_url_scheme(value, "DATABASE_URL", ("postgresql", "sqlite"))

    @field_validator("REDIS_URL")
    @classmethod
    def validate_redis_url(cls, value: str) -> str:
        return _validate_url_scheme(value, "REDIS_URL", ("redis", "rediss"))

    @field_validator("ID_SEGMENT_NAMESPACE")
    @classmethod
    def validate_id_segment_namespace(cls, value: int) -> int:
        if not 10 <= value <= 99:
            raise ValueError("ID_SEGMENT_NAMESPACE must be between 10 and 99")
        return value

    @field_validator(
        "DOUBAO_API_KEYS",
        "QWEN_API_KEYS",
        "DEEPSEEK_API_KEYS",
        "KIMI_API_KEYS",
        mode="before",
    )
    @classmethod
    def normalize_api_keys_raw(cls, value: str | list[str] | None) -> str:
        if value is None:
            return ""
        if isinstance(value, list):
            return ",".join(value)
        return str(value)

    @field_validator("YUANBAO_CREDENTIALS_JSON", mode="before")
    @classmethod
    def normalize_yuanbao_credentials_raw(cls, value: Any) -> str:
        if value is None or value == "":
            return "[]"
        if isinstance(value, str):
            cls._validate_yuanbao_credentials_json_array(value)
            return value
        if isinstance(value, list):
            serialized = json.dumps(value)
            cls._validate_yuanbao_credentials_json_array(serialized)
            return serialized
        raise ValueError("YUANBAO_CREDENTIALS_JSON must be a JSON array")

    @staticmethod
    def _validate_yuanbao_credentials_json_array(value: str) -> None:
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError as exc:
            raise ValueError("YUANBAO_CREDENTIALS_JSON must be a JSON array") from exc
        if not isinstance(parsed, list):
            raise ValueError("YUANBAO_CREDENTIALS_JSON must be a JSON array")

    @field_validator(
        "NACOS_SERVER_ADDRESSES",
        "NACOS_NAMESPACE",
        "WORK_TRACKING_LINK_CHECK_PROXY_URL",
        mode="before",
    )
    @classmethod
    def normalize_optional_text(cls, value: str | None) -> str | None:
        if value is None or not isinstance(value, str):
            return value
        return _optional_text(value)

    @field_validator("NACOS_USERNAME", "NACOS_PASSWORD", "NACOS_ACCESS_TOKEN", mode="before")
    @classmethod
    def normalize_optional_secret_text(cls, value: str | None) -> str | None:
        if value is None or not isinstance(value, str):
            return value
        return _optional_text(value)

    @field_validator("NACOS_SERVER_ADDRESSES")
    @classmethod
    def validate_nacos_server_addresses(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _validate_nacos_addresses(value)

    @field_validator("REPORT_STORAGE_DIR")
    @classmethod
    def validate_report_storage_dir(cls, value: str) -> str:
        return _ensure_report_storage_dir(value)

    @field_validator("GEO_GENERATE_AGENT_TRACE_DIR")
    @classmethod
    def validate_agent_trace_dir(cls, value: str) -> str:
        # 轨迹目录是辅助诊断日志：不可创建/不可写只告警，不阻止服务启动与生成
        try:
            Path(value).mkdir(parents=True, exist_ok=True)
        except OSError:
            logger.warning(
                "GEO_GENERATE_AGENT_TRACE_DIR is not creatable: %s; "
                "agent trace will not be persisted",
                value,
                exc_info=True,
            )
        return value

    @field_validator(
        "COLLECTION_REQUEST_TIMEOUT_SECONDS",
        "COLLECTION_MAX_ATTEMPTS",
        "COLLECTION_RETRY_BASE_SECONDS",
        "COLLECTION_AIDSO_MAX_POLLS",
        "COLLECTION_MOLIZHISHU_MAX_POLLS",
        "COLLECTION_MOLIZHISHU_POLL_DELAY_SECONDS",
        "MOLIZHISHU_PROVIDER_BATCH_MAX_SUBTASKS",
        "MOLIZHISHU_REQUEST_TIMEOUT_SECONDS",
        "MOLIZHISHU_REGIONS_CACHE_SECONDS",
        "COLLECTION_MAX_CONCURRENCY",
        "AGENT_LLM_TIMEOUT_SECONDS",
        "AGENT_LLM_MAX_ATTEMPTS",
        "LLM_FAILURE_LOG_MAX_CHARS",
        "HTTP_REQUEST_LOG_MAX_BODY_CHARS",
        "HTTP_REQUEST_LOG_MAX_CAPTURE_BYTES",
        "GEO_GENERATE_LLM_TIMEOUT_SECONDS",
        "GEO_GENERATE_LLM_MAX_ATTEMPTS",
        "GEO_GENERATE_MATERIAL_PARSE_STALE_SECONDS",
        "GEO_GENERATE_AI_SUMMARY_STALE_SECONDS",
        "GEO_GENERATE_KB_TIMEOUT_SECONDS",
        "GEO_GENERATE_VECTORIZE_STALE_SECONDS",
        "GEO_GENERATE_SKELETON_CLASSIFY_BATCH_SIZE",
        "GEO_GENERATE_SKELETON_CLASSIFY_TOKEN_BUDGET",
        "GEO_GENERATE_SKELETON_CONTENT_CACHE_TTL_DAYS",
        "GEO_GENERATE_SKELETON_FETCH_TIMEOUT_SECONDS",
        "GEO_GENERATE_SKELETON_PLAYWRIGHT_TIMEOUT_SECONDS",
        "GEO_GENERATE_SKELETON_PLAYWRIGHT_CONCURRENCY",
        "GEO_GENERATE_SKELETON_FETCH_MAX_BYTES",
        "GEO_GENERATE_SKELETON_FETCH_MAX_CHARS",
        "GEO_GENERATE_SKELETON_SELECT_K",
        "GEO_GENERATE_SKELETON_SCHEDULE_INTERVAL_DAYS",
        "GEO_GENERATE_SKELETON_CLASSIFY_ACTOR_TIME_LIMIT_SECONDS",
        "GEO_GENERATE_SKELETON_CLASSIFY_LEASE_SECONDS",
        "GEO_GENERATE_SKELETON_COMBO_ACTOR_TIME_LIMIT_SECONDS",
        "GEO_GENERATE_SKELETON_COMBO_LEASE_SECONDS",
        "GEO_GENERATE_SKELETON_TASK_MAX_ATTEMPTS",
        "GEO_GENERATE_SKELETON_RECONCILE_TASK_BATCH_SIZE",
        "GEO_GENERATE_SKELETON_RECONCILE_RUN_BATCH_SIZE",
        "GEO_GENERATE_SKELETON_RUN_ANALYSIS_MAX_PROMPT_CHARS",
        "GEO_GENERATE_ARTICLE_AGENT_MAX_STEPS",
        "GEO_GENERATE_ARTICLE_ACTOR_TIME_LIMIT_SECONDS",
        "GEO_GENERATE_OPTIMIZATION_ANALYSIS_ACTOR_TIME_LIMIT_SECONDS",
        "GEO_GENERATE_OPTIMIZATION_REASON_CONCURRENCY",
        "ANALYSIS_STALE_SECONDS",
        "ANALYSIS_MAX_AUTO_RETRIES",
        "ANALYSIS_LLM_MAX_CONCURRENCY",
        "AI_GENERATION_MAX_ATTEMPTS",
        "SCHEDULER_POLL_SECONDS",
        "REPORT_RETENTION_DAYS",
        "REPORT_PDF_RENDER_TIMEOUT_MS",
        "REPORT_SOURCE_OPTIMIZATION_LLM_TIMEOUT_SECONDS",
        "REPORT_SOURCE_OPTIMIZATION_LLM_MAX_ATTEMPTS",
        "OSS_CONNECT_TIMEOUT_SECONDS",
        "OSS_READ_TIMEOUT_SECONDS",
    )
    @classmethod
    def validate_positive_int(cls, value: int) -> int:
        if value <= 0:
            raise ValueError("value must be greater than 0")
        return value

    @field_validator("REPORT_PDF_ENGINE")
    @classmethod
    def validate_report_pdf_engine(cls, value: str) -> str:
        normalized = (value or "").strip().lower()
        if normalized not in {"chromium", "reportlab"}:
            raise ValueError("REPORT_PDF_ENGINE must be 'chromium' or 'reportlab'")
        return normalized

    @field_validator("APP_TIMEZONE")
    @classmethod
    def validate_app_timezone(cls, value: str) -> str:
        from app.core.timezone import STORE_TIMEZONE, validate_timezone_name

        validate_timezone_name(value)
        if value != STORE_TIMEZONE:
            raise ValueError(
                f"APP_TIMEZONE must be {STORE_TIMEZONE!r} for database storage consistency"
            )
        return value

    @field_validator("SCHEDULER_TIMEZONE")
    @classmethod
    def validate_scheduler_timezone(cls, value: str) -> str:
        from app.core.timezone import validate_timezone_name

        validate_timezone_name(value)
        return value

    @field_validator("MOLIZHISHU_DEFAULT_SCREENSHOT")
    @classmethod
    def validate_molizhishu_default_screenshot(cls, value: int) -> int:
        if value not in (0, 1, 2):
            raise ValueError("MOLIZHISHU_DEFAULT_SCREENSHOT must be 0, 1, or 2")
        return value

    @field_validator("AGENT_LLM_PROVIDER")
    @classmethod
    def validate_agent_llm_provider(cls, value: str) -> str:
        normalized = value.strip().lower()
        allowed = {"openai_compatible", "dashscope"}
        if normalized not in allowed:
            raise ValueError(
                "AGENT_LLM_PROVIDER must be one of: openai_compatible, dashscope"
            )
        return normalized

    @field_validator("ANALYTICS_CACHE_TTL_SECONDS")
    @classmethod
    def validate_analytics_cache_ttl_seconds(cls, value: int) -> int:
        if value != 604800:
            raise ValueError("ANALYTICS_CACHE_TTL_SECONDS must be 604800")
        return value

    @field_validator("OBSERVABILITY_QUEUES")
    @classmethod
    def validate_observability_queues(cls, value: str) -> str:
        """队列名只允许稳定小写标识，去重并保持声明顺序。"""
        names: list[str] = []
        for raw in (value or "").split(","):
            name = raw.strip()
            if not name:
                continue
            if not name.replace("_", "").isalnum() or not name.islower():
                raise ValueError(
                    "OBSERVABILITY_QUEUES entries must be lowercase "
                    "letters/digits/underscore"
                )
            if name not in names:
                names.append(name)
        if not names:
            raise ValueError("OBSERVABILITY_QUEUES must not be empty")
        return ",".join(names)

    # 模型级联校验：Nacos 与已启用平台的必填项
    @model_validator(mode="after")
    def validate_runtime_contract(self) -> Settings:
        if self.METRICS_ENABLED:
            token = (
                self.METRICS_TOKEN.get_secret_value().strip()
                if self.METRICS_TOKEN is not None
                else ""
            )
            if len(token) < 32:
                raise ValueError(
                    "METRICS_TOKEN must be at least 32 characters when "
                    "METRICS_ENABLED=true"
                )
        if self.NACOS_ENABLED and not self.NACOS_SERVER_ADDRESSES:
            raise ValueError("NACOS_SERVER_ADDRESSES is required when NACOS_ENABLED=true")

        if self.WORK_CITATION_PROJECTION_READ_ENABLED and not self.WORK_CITATION_PROJECTION_ENABLED:
            raise ValueError(
                "WORK_CITATION_PROJECTION_ENABLED=true is required when "
                "WORK_CITATION_PROJECTION_READ_ENABLED=true"
            )

        if (
            self.WORK_CITATION_PROJECTION_EXECUTION_LEASE_SECONDS
            <= self.WORK_CITATION_PROJECTION_ACTOR_TIME_LIMIT_SECONDS
        ):
            raise ValueError(
                "projection execution lease must exceed actor time limit"
            )
        if (
            self.WORK_CITATION_PROJECTION_RUN_BARRIER_LEASE_SECONDS
            < self.WORK_CITATION_PROJECTION_EXECUTION_LEASE_SECONDS
        ):
            raise ValueError("run barrier lease must cover execution lease")
        if (
            self.WORK_CITATION_PROJECTION_P0_RESERVED_SLOTS
            + self.WORK_CITATION_PROJECTION_P1_RESERVED_SLOTS
            != self.WORK_CITATION_PROJECTION_MAX_IN_FLIGHT
        ):
            raise ValueError("P0/P1 reserved slots must equal max in flight")

        api_key_platforms = (
            ("DOUBAO", self.DOUBAO_ENABLED, self.DOUBAO_MODEL, self.DOUBAO_API_KEYS),
            ("QWEN", self.QWEN_ENABLED, self.QWEN_MODEL, self.QWEN_API_KEYS),
            ("DEEPSEEK", self.DEEPSEEK_ENABLED, self.DEEPSEEK_MODEL, self.DEEPSEEK_API_KEYS),
            ("KIMI", self.KIMI_ENABLED, self.KIMI_MODEL, self.KIMI_API_KEYS),
        )
        for prefix, enabled, model, api_keys_raw in api_key_platforms:
            if not enabled:
                continue
            if not model.strip():
                raise ValueError(f"{prefix}_MODEL is required when {prefix}_ENABLED=true")
            if not self.parsed_api_keys(api_keys_raw):
                raise ValueError(f"{prefix}_API_KEYS is required when {prefix}_ENABLED=true")

        if self.YUANBAO_ENABLED:
            if not self.YUANBAO_MODEL.strip():
                raise ValueError("YUANBAO_MODEL is required when YUANBAO_ENABLED=true")
            try:
                credentials = self.parsed_yuanbao_credentials()
            except ValueError as exc:
                raise ValueError(str(exc)) from exc
            if not credentials:
                raise ValueError(
                    "YUANBAO_CREDENTIALS_JSON is required when YUANBAO_ENABLED=true"
                )

        if self.AIDSO_ENABLED and not self.AIDSO_API_TOKEN.strip():
            raise ValueError("AIDSO_API_TOKEN is required when AIDSO_ENABLED=true")

        if self.MOLIZHISHU_ENABLED and not self.MOLIZHISHU_API_TOKEN.strip():
            raise ValueError(
                "MOLIZHISHU_API_TOKEN is required when MOLIZHISHU_ENABLED=true"
            )

        if (
            self.GEO_GENERATE_AI_SUMMARY_STALE_SECONDS
            <= self.GEO_GENERATE_LLM_TIMEOUT_SECONDS
        ):
            raise ValueError(
                "GEO_GENERATE_AI_SUMMARY_STALE_SECONDS must be greater than "
                "GEO_GENERATE_LLM_TIMEOUT_SECONDS"
            )

        if (
            self.GEO_GENERATE_SKELETON_CLASSIFY_LEASE_SECONDS
            <= self.GEO_GENERATE_SKELETON_CLASSIFY_ACTOR_TIME_LIMIT_SECONDS
        ):
            raise ValueError(
                "GEO_GENERATE_SKELETON_CLASSIFY_LEASE_SECONDS must be greater than "
                "GEO_GENERATE_SKELETON_CLASSIFY_ACTOR_TIME_LIMIT_SECONDS"
            )
        if (
            self.GEO_GENERATE_SKELETON_COMBO_LEASE_SECONDS
            <= self.GEO_GENERATE_SKELETON_COMBO_ACTOR_TIME_LIMIT_SECONDS
        ):
            raise ValueError(
                "GEO_GENERATE_SKELETON_COMBO_LEASE_SECONDS must be greater than "
                "GEO_GENERATE_SKELETON_COMBO_ACTOR_TIME_LIMIT_SECONDS"
            )

        if self.ANALYTICS_CACHE_ENABLED:
            host = (self.ANALYTICS_CACHE_REDIS_HOST or "").strip()
            if not host:
                raise ValueError(
                    "ANALYTICS_CACHE_REDIS_HOST is required when "
                    "ANALYTICS_CACHE_ENABLED=true"
                )
            # 非生产允许免密直连（username/password 缺省）；生产必填见下方 prod 块

        if self.WORK_TRACKING_LINK_CHECK_PROXY_URL:
            _validate_url_scheme(
                self.WORK_TRACKING_LINK_CHECK_PROXY_URL,
                "WORK_TRACKING_LINK_CHECK_PROXY_URL",
                ("http", "https"),
            )

        if _is_production_env(self.APP_ENV):
            if self.DRAMATIQ_BROKER.strip().lower() != "redis":
                raise ValueError("DRAMATIQ_BROKER must be redis when APP_ENV=prod")
            if not self.AGENT_LLM_BASE_URL.strip():
                raise ValueError("AGENT_LLM_BASE_URL is required when APP_ENV=prod")
            if not self.AGENT_LLM_API_KEY.strip():
                raise ValueError("AGENT_LLM_API_KEY is required when APP_ENV=prod")
            if not self.AGENT_LLM_MODEL.strip():
                raise ValueError("AGENT_LLM_MODEL is required when APP_ENV=prod")
            if not self.GEO_GENERATE_LLM_BASE_URL.strip():
                raise ValueError(
                    "GEO_GENERATE_LLM_BASE_URL is required when APP_ENV=prod"
                )
            if not self.GEO_GENERATE_LLM_API_KEY.strip():
                raise ValueError(
                    "GEO_GENERATE_LLM_API_KEY is required when APP_ENV=prod"
                )
            if not self.GEO_GENERATE_LLM_MODEL.strip():
                raise ValueError(
                    "GEO_GENERATE_LLM_MODEL is required when APP_ENV=prod"
                )
            if not self.GEO_GENERATE_KB_BASE_URL.strip():
                raise ValueError(
                    "GEO_GENERATE_KB_BASE_URL is required when APP_ENV=prod"
                )
            if self.MOLIZHISHU_ENABLED:
                for env_name in _PRODUCTION_MOLIZHISHU_EXPLICIT_ENV_VARS:
                    _require_explicit_env_var(env_name)
            if (
                self.WORK_TRACKING_LINK_CHECK_ENABLED
                and not self.WORK_TRACKING_LINK_CHECK_PROXY_URL
            ):
                raise ValueError(
                    "WORK_TRACKING_LINK_CHECK_PROXY_URL is required when "
                    "APP_ENV=prod and WORK_TRACKING_LINK_CHECK_ENABLED=true"
                )
            if (
                self.WORK_TRACKING_LINK_CHECK_ENABLED
                and not self.WORK_CITATION_TRACKING_ENABLED
            ):
                raise ValueError(
                    "WORK_CITATION_TRACKING_ENABLED=true is required when "
                    "APP_ENV=prod and WORK_TRACKING_LINK_CHECK_ENABLED=true"
                )
            if (
                self.WORK_TRACKING_LINK_CHECK_ENABLED
                and not self.WORK_TRACKING_LINK_CHECK_PROXY_ENFORCES_SSRF
            ):
                raise ValueError(
                    "WORK_TRACKING_LINK_CHECK_PROXY_ENFORCES_SSRF=true is required "
                    "when APP_ENV=prod and WORK_TRACKING_LINK_CHECK_ENABLED=true"
                )
            if (
                self.WORK_TRACKING_LINK_CHECK_ENABLED
                and not self.WORK_TRACKING_LINK_CHECK_PROXY_ENFORCES_HARD_TIMEOUT
            ):
                raise ValueError(
                    "WORK_TRACKING_LINK_CHECK_PROXY_ENFORCES_HARD_TIMEOUT=true "
                    "is required when APP_ENV=prod and "
                    "WORK_TRACKING_LINK_CHECK_ENABLED=true"
                )
            if (
                self.WORK_TRACKING_LINK_CHECK_ENABLED
                and not self.WORK_TRACKING_LINK_CHECK_PROXY_DEADLINE_KEYS_FILE
            ):
                raise ValueError(
                    "WORK_TRACKING_LINK_CHECK_PROXY_DEADLINE_KEYS_FILE is required "
                    "when APP_ENV=prod and WORK_TRACKING_LINK_CHECK_ENABLED=true"
                )
            if self.ANALYTICS_CACHE_ENABLED:
                host = (self.ANALYTICS_CACHE_REDIS_HOST or "").strip()
                username = (self.ANALYTICS_CACHE_REDIS_USERNAME or "").strip()
                password = (
                    self.ANALYTICS_CACHE_REDIS_PASSWORD.get_secret_value()
                    if self.ANALYTICS_CACHE_REDIS_PASSWORD is not None
                    else ""
                )
                if not username:
                    raise ValueError(
                        "ANALYTICS_CACHE_REDIS_USERNAME must be non-empty "
                        "when APP_ENV=prod and ANALYTICS_CACHE_ENABLED=true"
                    )
                if not password:
                    raise ValueError(
                        "ANALYTICS_CACHE_REDIS_PASSWORD must be non-empty "
                        "when APP_ENV=prod and ANALYTICS_CACHE_ENABLED=true"
                    )
                if _is_forbidden_analytics_cache_host(host):
                    raise ValueError(
                        "ANALYTICS_CACHE_REDIS_HOST must not use localhost "
                        "or test hosts when APP_ENV=prod"
                    )
            # 新报告统一 OSS-only：生产缺少必需 OSS 凭证时 fail-fast
            if not self.OSS_BASE_URL.strip():
                raise ValueError("OSS_BASE_URL is required when APP_ENV=prod")
            if not self.OSS_CLIENT_ID.strip():
                raise ValueError("OSS_CLIENT_ID is required when APP_ENV=prod")
            if not self.OSS_USERNAME.strip():
                raise ValueError("OSS_USERNAME is required when APP_ENV=prod")
            if not self.OSS_PASSWORD.get_secret_value().strip():
                raise ValueError("OSS_PASSWORD is required when APP_ENV=prod")
            if not self.OSS_RSA_PUBLIC_KEY.strip():
                raise ValueError("OSS_RSA_PUBLIC_KEY is required when APP_ENV=prod")

            from app.core.oss_login_crypto import (
                validate_oss_rsa_public_key,
            )

            validate_oss_rsa_public_key(self.OSS_RSA_PUBLIC_KEY)
        elif self.OSS_RSA_PUBLIC_KEY.strip():
            # 非生产：公钥非空时同样校验可解析，避免错误配置延迟到首次上传
            from app.core.oss_login_crypto import (
                validate_oss_rsa_public_key,
            )

            validate_oss_rsa_public_key(self.OSS_RSA_PUBLIC_KEY)

        return self

    # 返回数据库、Redis、Nacos 连接目标摘要（脱敏）
    def connection_targets_summary(self) -> dict[str, Any]:
        return {
            "database": _url_target_summary(self.DATABASE_URL),
            "redis": _url_target_summary(self.REDIS_URL),
            "nacos": {
                "enabled": self.NACOS_ENABLED,
                "servers": self.NACOS_SERVER_ADDRESSES,
                "namespace": self.NACOS_NAMESPACE,
                "group": self.NACOS_GROUP,
                "data_id": self.NACOS_CONFIG_DATA_ID,
            },
        }

    # 返回完整运行时配置摘要，供日志与诊断使用
    def runtime_summary(self) -> dict[str, Any]:
        return {
            "app_env": self.APP_ENV,
            "debug": self.DEBUG,
            "timezone": self.APP_TIMEZONE,
            **self.connection_targets_summary(),
            "analysis": {
                # Decimal 以字符串输出，避免序列化为 float 丢失精度或泄露内部表示
                "rank_competitiveness_decay_factor": str(
                    self.RANK_COMPETITIVENESS_DECAY_FACTOR
                ),
            },
            "collection": {
                "request_timeout_seconds": self.COLLECTION_REQUEST_TIMEOUT_SECONDS,
                "max_attempts": self.COLLECTION_MAX_ATTEMPTS,
                "retry_base_seconds": self.COLLECTION_RETRY_BASE_SECONDS,
                "aidso_max_polls": self.COLLECTION_AIDSO_MAX_POLLS,
                "molizhishu_max_polls": self.COLLECTION_MOLIZHISHU_MAX_POLLS,
                "molizhishu_poll_delay_seconds": (
                    self.COLLECTION_MOLIZHISHU_POLL_DELAY_SECONDS
                ),
                "max_concurrency": self.COLLECTION_MAX_CONCURRENCY,
                "raw_response_enabled": self.COLLECTION_RAW_RESPONSE_ENABLED,
            },
            "platforms": {
                "doubao": self._platform_summary(
                    self.DOUBAO_ENABLED,
                    self.DOUBAO_BASE_URL,
                    self.DOUBAO_MODEL,
                    self._enabled_api_key_count(self.DOUBAO_ENABLED, self.DOUBAO_API_KEYS),
                ),
                "qwen": self._platform_summary(
                    self.QWEN_ENABLED,
                    self.QWEN_BASE_URL,
                    self.QWEN_MODEL,
                    self._enabled_api_key_count(self.QWEN_ENABLED, self.QWEN_API_KEYS),
                ),
                "yuanbao": {
                    "enabled": self.YUANBAO_ENABLED,
                    "base_url": self.YUANBAO_BASE_URL,
                    "model": self.YUANBAO_MODEL or None,
                    "credential_count": (
                        len(self.parsed_yuanbao_credentials())
                        if self.YUANBAO_ENABLED
                        else 0
                    ),
                },
                "deepseek": self._platform_summary(
                    self.DEEPSEEK_ENABLED,
                    self.DEEPSEEK_BASE_URL,
                    self.DEEPSEEK_MODEL,
                    self._enabled_api_key_count(
                        self.DEEPSEEK_ENABLED, self.DEEPSEEK_API_KEYS
                    ),
                ),
                "kimi": self._platform_summary(
                    self.KIMI_ENABLED,
                    self.KIMI_BASE_URL,
                    self.KIMI_MODEL,
                    self._enabled_api_key_count(self.KIMI_ENABLED, self.KIMI_API_KEYS),
                ),
                "aidso": {
                    "enabled": self.AIDSO_ENABLED,
                    "base_url": self.AIDSO_BASE_URL,
                    "has_token": bool(
                        self.AIDSO_ENABLED and self.AIDSO_API_TOKEN.strip()
                    ),
                },
                "molizhishu": {
                    "enabled": self.MOLIZHISHU_ENABLED,
                    "base_url": self.MOLIZHISHU_BASE_URL,
                    "has_token": bool(
                        self.MOLIZHISHU_ENABLED and self.MOLIZHISHU_API_TOKEN.strip()
                    ),
                    "provider_batch_enabled": self.MOLIZHISHU_PROVIDER_BATCH_ENABLED,
                    "callback_enabled": self.MOLIZHISHU_CALLBACK_ENABLED,
                    "regions_cache_seconds": self.MOLIZHISHU_REGIONS_CACHE_SECONDS,
                },
            },
            "agent_llm": {
                "base_url": self.AGENT_LLM_BASE_URL or None,
                "model": self.AGENT_LLM_MODEL or None,
                "timeout_seconds": self.AGENT_LLM_TIMEOUT_SECONDS,
                "max_attempts": self.AGENT_LLM_MAX_ATTEMPTS,
                "retry_base_seconds": self.AGENT_LLM_RETRY_BASE_SECONDS,
                "retry_max_delay_seconds": self.AGENT_LLM_RETRY_MAX_DELAY_SECONDS,
                "retry_jitter_seconds": self.AGENT_LLM_RETRY_JITTER_SECONDS,
                "domain_classifier_json_mode_enabled": (
                    self.AGENT_LLM_DOMAIN_CLASSIFIER_JSON_MODE_ENABLED
                ),
                "has_api_key": bool(self.AGENT_LLM_API_KEY.strip()),
            },
            "scheduler": {
                "enabled": self.SCHEDULER_ENABLED,
                "timezone": self.SCHEDULER_TIMEZONE,
                "poll_seconds": self.SCHEDULER_POLL_SECONDS,
                # 只输出数值，不输出任何 payload 或执行日志正文
                "execution_lease_seconds": self.SCHEDULE_EXECUTION_LEASE_SECONDS,
                "execution_log_retention_days": (
                    self.SCHEDULE_EXECUTION_LOG_RETENTION_DAYS
                ),
                "execution_log_purge_batch_size": (
                    self.SCHEDULE_EXECUTION_LOG_PURGE_BATCH_SIZE
                ),
            },
            "observability": {
                "api_metrics_enabled": self.METRICS_ENABLED,
                "api_metrics_port": self.API_METRICS_PORT,
                "api_metrics_token_configured": bool(self.metrics_token_value()),
                "worker_metrics_enabled": self.WORKER_METRICS_ENABLED,
                "worker_metrics_port": self.WORKER_METRICS_PORT,
                "scheduler_metrics_enabled": self.SCHEDULER_METRICS_ENABLED,
                "state_exporter_port": self.STATE_EXPORTER_PORT,
                "queue_count": len(self.observability_queue_names()),
            },
            "report": {
                "storage_dir": self.REPORT_STORAGE_DIR,
                "public_base_url": self.REPORT_PUBLIC_BASE_URL or None,
                "retention_days": self.REPORT_RETENTION_DAYS,
                "pdf_engine": self.REPORT_PDF_ENGINE,
                "pdf_enable_fallback": self.REPORT_PDF_ENABLE_FALLBACK,
                "preview_enabled": self.REPORT_PREVIEW_ENABLED,
                "source_optimization_llm": {
                    # 报告专用 LLM 配置只暴露开关/超时/重试；
                    # 不输出 API key、base URL 或模型（来自 AGENT_LLM_*）
                    "enabled": self.REPORT_SOURCE_OPTIMIZATION_LLM_ENABLED,
                    "timeout_seconds": self.REPORT_SOURCE_OPTIMIZATION_LLM_TIMEOUT_SECONDS,
                    "max_attempts": self.REPORT_SOURCE_OPTIMIZATION_LLM_MAX_ATTEMPTS,
                },
                "oss": {
                    "base_url": self.OSS_BASE_URL or None,
                    "purpose_code": self.OSS_UPLOAD_PURPOSE_CODE,
                    "has_credentials": bool(
                        self.OSS_CLIENT_ID.strip()
                        and self.OSS_USERNAME.strip()
                        and self.OSS_PASSWORD.get_secret_value().strip()
                        and self.OSS_RSA_PUBLIC_KEY.strip()
                    ),
                },
            },
            "geo_generate": {
                "oss": {
                    "has_credentials": bool(
                        self.OSS_CLIENT_ID.strip()
                        and self.OSS_USERNAME.strip()
                        and self.OSS_PASSWORD.get_secret_value().strip()
                        and self.OSS_RSA_PUBLIC_KEY.strip()
                    ),
                },
                "llm": {
                    "base_url": self.GEO_GENERATE_LLM_BASE_URL or None,
                    "model": self.GEO_GENERATE_LLM_MODEL or None,
                    "timeout_seconds": self.GEO_GENERATE_LLM_TIMEOUT_SECONDS,
                    "material_parse_stale_seconds": (
                        self.GEO_GENERATE_MATERIAL_PARSE_STALE_SECONDS
                    ),
                    "ai_summary_stale_seconds": (
                        self.GEO_GENERATE_AI_SUMMARY_STALE_SECONDS
                    ),
                    "has_api_key": bool(self.GEO_GENERATE_LLM_API_KEY.strip()),
                },
            },
            "api_auth": {
                "enabled": self.API_AUTH_ENABLED,
                "token_count": len(self.parsed_api_auth_token_entries()),
                "default_tenant_id": self.API_AUTH_DEFAULT_TENANT_ID,
            },
        }

    # 生成单个 AI 平台配置的摘要（不含密钥明文）
    @staticmethod
    def _platform_summary(
        enabled: bool, base_url: str, model: str, api_key_count: int
    ) -> dict[str, Any]:
        return {
            "enabled": enabled,
            "base_url": base_url,
            "model": model or None,
            "api_key_count": api_key_count,
        }

    def _enabled_api_key_count(self, enabled: bool, raw_keys: str) -> int:
        if not enabled:
            return 0
        return len(self.parsed_api_keys(raw_keys))

    def metrics_token_value(self) -> str | None:
        """返回 API 指标 Bearer Token 明文（仅用于常量时间比较，不写日志）。"""
        if self.METRICS_TOKEN is None:
            return None
        value = self.METRICS_TOKEN.get_secret_value().strip()
        return value or None

    def observability_queue_names(self) -> tuple[str, ...]:
        return tuple(
            name.strip()
            for name in self.OBSERVABILITY_QUEUES.split(",")
            if name.strip()
        )

    def metrics_excluded_paths(self) -> frozenset[str]:
        return frozenset(
            path.strip()
            for path in self.METRICS_EXCLUDED_PATHS.split(",")
            if path.strip()
        )


# 可注入的 Nacos 配置提供者；默认指向真实实现，测试可替换为 stub。
_nacos_config_provider = fetch_nacos_config

logger = logging.getLogger(__name__)


class SettingsProxy:
    """线程安全的 Settings 快照代理：reload() 原子替换快照。

    属性读取通过 __getattr__ 委托给当前快照；_snapshot 和 current
    由实例属性/类属性直接解析，不触发 __getattr__ 递归。
    CPython 下对 _snapshot 的赋值是原子操作，读线程要么看到旧快照
    要么看到新快照，不会出现撕裂读取。
    """

    def __init__(self, snapshot: Settings) -> None:
        self._snapshot = snapshot

    def reload(self, snapshot: Settings) -> None:
        """原子替换当前快照（线程安全）。"""
        self._snapshot = snapshot

    @property
    def current(self) -> Settings:
        """返回当前快照引用。"""
        return self._snapshot

    def __getattr__(self, name: str) -> Any:
        return getattr(self._snapshot, name)


# 热更新基础设施：重载锁、已应用 Nacos 值快照、reload 成功回调注册表
_settings_reload_lock = threading.RLock()
_last_applied_nacos_values: dict[str, str] = {}
_settings_reload_hooks: list[Callable[[Settings, Settings], None]] = []


def register_settings_reload_hook(
    hook: Callable[[Settings, Settings], None],
) -> None:
    """注册 reload 成功后的回调 ``hook(old_settings, new_settings)``。

    回调中抛出的异常被捕获并记录，不会中断其他 hook 或重载流程。
    """
    _settings_reload_hooks.append(hook)


def _apply_nacos_values_to_environ(
    values: dict[str, str],
) -> dict[str, str | None]:
    """把 Nacos 下发的值写入 ``os.environ``（跳过 NACOS_* bootstrap 键）。

    返回 ``{key: 原值或 None}`` 的变更清单，供失败回滚。
    """
    previous: dict[str, str | None] = {}
    for key, value in values.items():
        if key in _NACOS_BOOTSTRAP_KEYS:
            continue
        previous[key] = os.environ.get(key)
        os.environ[key] = value
    return previous


def _rollback_environ(previous: dict[str, str | None]) -> None:
    """按变更清单回滚 ``os.environ`` 至写入前状态。"""
    for key, old in previous.items():
        if old is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = old


def handle_nacos_config_change(nacos_values: dict[str, str]) -> bool:
    """应用 Nacos 下发的新值并原子重载 settings 代理。

    任何失败（空配置 / Settings 校验失败）都保持旧状态不变并返回 ``False``。
    可在 Nacos SDK 回调线程中安全调用。
    """
    if not nacos_values:
        logger.warning("Nacos config change rejected: empty config")
        return False
    with _settings_reload_lock:
        old_settings = settings.current
        previous_env: dict[str, str | None] = {}
        # 1) 删除：上次 Nacos 下发、本次消失的键；仅当 env 当前值仍是上次
        #    Nacos 值时才删除（避免覆盖人工手动覆盖），使该键回退到
        #    进程环境变量 > .env > 默认值 的既有优先级。
        for key, old_value in _last_applied_nacos_values.items():
            if key in _NACOS_BOOTSTRAP_KEYS:
                continue
            if key not in nacos_values and os.environ.get(key) == old_value:
                previous_env[key] = os.environ.pop(key)
        # 2) 新增 / 修改（跳过 bootstrap 键）
        for key, value in nacos_values.items():
            if key in _NACOS_BOOTSTRAP_KEYS:
                continue
            previous_env[key] = os.environ.get(key)
            os.environ[key] = value
        try:
            new_settings = Settings()
        except Exception as exc:  # noqa: BLE001
            _rollback_environ(previous_env)
            logger.warning(
                "Nacos config change rejected (invalid settings): %s",
                type(exc).__name__,
            )
            return False
        # 成功后才清缓存 —— 失败时 get_settings() 仍返回旧快照
        get_settings.cache_clear()
        _last_applied_nacos_values.clear()
        _last_applied_nacos_values.update(nacos_values)
        settings.reload(new_settings)
        for hook in _settings_reload_hooks:
            try:
                hook(old_settings, new_settings)
            except Exception:  # noqa: BLE001
                logger.exception("settings reload hook failed")
        logger.info("Nacos config change applied (%d keys)", len(nacos_values))
        return True


# 单例获取应用配置（带 LRU 缓存）
@lru_cache
def get_settings() -> Settings:
    # 启用 Nacos 时拉取配置并以「Nacos > 进程环境变量」覆盖写入 os.environ，
    # 再由 Settings() 的 env_settings（> dotenv）解析，得到「Nacos > 进程环境变量 > .env」。
    # 失败时 fetch_nacos_config 抛错 → 应用拒绝启动（fail-fast）。
    nacos_values = _nacos_config_provider()
    if nacos_values:
        _apply_nacos_values_to_environ(nacos_values)
        _last_applied_nacos_values.clear()
        _last_applied_nacos_values.update(nacos_values)
    return Settings()


settings = SettingsProxy(get_settings())

from app.core.timezone import configure_process_timezone  # noqa: E402

app_timezone = configure_process_timezone(settings.APP_TIMEZONE)
