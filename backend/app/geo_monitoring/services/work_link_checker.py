"""受控作品链接检查、逐跳 SSRF 防护与网页元数据提取。

调度语义（设计 §10.6）：
- 首次检查由 60 秒轻量扫描/新作品创建投递；周期复查由每日 04:00 维护投递
  到独立 ``work_link_check`` 队列；
- 成功或失败写回后 ``next_check_at`` 对齐到下一维护日 04:00 边界，不再使用
  ``checked_at + 24 小时``；
- 进程内按 ``normalized_domain`` 限流：并发上限 1 + 最小请求间隔。
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import logging
import socket
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from html.parser import HTMLParser
from threading import BoundedSemaphore
from time import monotonic, sleep
from typing import Callable, Iterator
from urllib.parse import urljoin, urlsplit
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import and_, or_, select, update
from sqlalchemy.exc import IntegrityError

from app.core.config import get_settings
from app.core.database import SessionLocal
from app.core.timezone import from_store, now_store, now_utc, to_store
from app.geo_monitoring.models import (
    DomainSourceType,
    TrackedWork,
    TrackedWorkUrlAlias,
    WorkCitationWorkProjectionState,
)
from app.geo_monitoring.services.citation_urls import build_citation_url_match_key
from app.geo_monitoring.services.work_citation_matching import is_xhs_domain
from app.geo_monitoring.services.work_link_proxy_deadline import (
    DEADLINE_HEADER_NAME,
    build_proxy_deadline_header,
    load_deadline_key_ring,
)


logger = logging.getLogger(__name__)

#: 首次检查扫描的交付租约：预留 next_check_at 覆盖 Broker 发送窗口（Task 10
#: 由 app.scheduler.jobs 迁入，语义不变）。
WORK_LINK_DISPATCH_LEASE_SECONDS = 5 * 60

#: 消息未携带显式时区时的回退常量（旧 WORK_CITATION_MAINTENANCE_TIMEZONE
#: 默认值）；不允许读取 Settings 键（设计 §13.1，时区必须显式透传）。
DEFAULT_MAINTENANCE_TIMEZONE = "Asia/Shanghai"

# WorkState 状态机稳定状态（work_citation_projection_state.py 词汇表子集）
_PROJECTION_RUNNING = "running"
_PROJECTION_COMPLETED = "completed"


_PUBLISHED_AT_SOURCE_PRIORITY = {
    "html_meta": 1,
    "open_graph": 2,
    "json_ld": 3,
    "article_record": 4,
}
_MIN_PUBLISHED_AT = datetime(1990, 1, 1, tzinfo=timezone.utc)
_PUBLISHED_AT_FUTURE_TOLERANCE = timedelta(hours=24)


class UnsafeWorkUrlError(ValueError):
    """链接不满足公网 HTTP(S) 安全边界。"""


@dataclass(frozen=True, slots=True)
class WorkPageMetadata:
    site_name: str | None = None
    canonical_url: str | None = None
    published_at: datetime | None = None
    published_at_source: str | None = None


@dataclass(frozen=True, slots=True)
class WorkLinkFetchResult:
    status_code: int
    final_url: str
    redirect_urls: tuple[str, ...]
    metadata: WorkPageMetadata


Resolver = Callable[..., list]


@lru_cache(maxsize=8)
def _link_check_semaphore(max_concurrency: int) -> BoundedSemaphore:
    """限制单个 Worker 进程的外部链接检查并发。"""
    return BoundedSemaphore(max_concurrency)


def next_link_check_boundary(
    checked_at: datetime, timezone_name: str, recheck_days: int
) -> datetime:
    """把 ``next_check_at`` 对齐到下一维护日 04:00 边界（返回 aware UTC）。

    不再使用 ``checked_at + 24 小时``：05:00 完成的检查如果按 +24h 会落到
    05:00 并错过次日 04:00，实际复查延迟到约 47 小时。成功或失败写回统一
    取检查完成时刻所在本地日的 ``recheck_days`` 天后的 04:00（如 1 天 →
    次日 04:00，约 23 小时）。
    """
    tz = ZoneInfo(timezone_name)
    local = checked_at.astimezone(tz)
    boundary = (
        datetime(local.year, local.month, local.day, 4, 0, tzinfo=tz)
        + timedelta(days=recheck_days)
    )
    return boundary.astimezone(timezone.utc)


def deterministic_link_check_delay_seconds(
    work_id: int, maintenance_date: date, jitter_seconds: int
) -> int:
    """同一作品同一维护日的确定性抖动延迟（0..jitter 秒）。

    周期复查消息按该延迟投递到 04:00～06:00 窗口；哈希输入包含维护日与
    work_id，重试/重复 Job 不会改变该作品当天的抖动槽位。
    """
    digest = hashlib.sha256(
        f"{maintenance_date.isoformat()}:{work_id}".encode("utf-8")
    ).digest()
    return int.from_bytes(digest[:8], "big") % (jitter_seconds + 1)


@dataclass(slots=True)
class _DomainGate:
    semaphore: BoundedSemaphore
    last_request_at: float


# 进程内域名闸门：key 为 normalized_domain（作品数量有界，不做 LRU 淘汰）。
_DOMAIN_GATES: dict[str, _DomainGate] = {}
_DOMAIN_GATE_LOCK = threading.Lock()


@contextmanager
def _domain_request_gate(domain: str) -> Iterator[None]:
    """进程内按域名限流：并发上限 + 单调时钟最小请求间隔。

    仅当两个配置键都存在时启用（测试 SimpleNamespace 缺省视为禁用）；请求
    发起时记录单调时钟，同一域名下一次请求必须等待最小间隔，防止 04:00
    维护对同一站点形成请求洪峰。外部 HTTP 前后均不持有数据库事务。
    """
    settings = get_settings()
    concurrency = getattr(
        settings, "WORK_TRACKING_LINK_CHECK_PER_DOMAIN_CONCURRENCY", None
    )
    min_interval = getattr(
        settings, "WORK_TRACKING_LINK_CHECK_PER_DOMAIN_MIN_INTERVAL_SECONDS", None
    )
    if concurrency is None or min_interval is None:
        yield
        return
    with _DOMAIN_GATE_LOCK:
        gate = _DOMAIN_GATES.get(domain)
        if gate is None:
            gate = _DomainGate(BoundedSemaphore(int(concurrency)), 0.0)
            _DOMAIN_GATES[domain] = gate
    gate.semaphore.acquire()
    try:
        while True:
            now = monotonic()
            with _DOMAIN_GATE_LOCK:
                eligible = now - gate.last_request_at >= float(min_interval)
                if eligible:
                    gate.last_request_at = now
            if eligible:
                break
            sleep(max(0.0, min(0.1, gate.last_request_at + min_interval - now)))
        yield
    finally:
        gate.semaphore.release()


def _require_global_address(raw_address: str) -> None:
    try:
        address = ipaddress.ip_address(raw_address.split("%", 1)[0])
    except ValueError as exc:
        raise UnsafeWorkUrlError("DNS 返回了无效 IP 地址") from exc
    if not address.is_global:
        raise UnsafeWorkUrlError("链接解析到非公网地址")


def validate_public_http_url(
    url: str,
    *,
    resolver: Resolver = socket.getaddrinfo,
    resolve_dns: bool = True,
) -> str:
    """验证 URL 安全边界；可将 DNS 与 rebinding 校验委托给受控代理。"""
    key = build_citation_url_match_key(url)
    if key is None:
        raise UnsafeWorkUrlError("链接必须是合法 HTTP(S) URL")
    parsed = urlsplit(key.normalized_url)
    if parsed.username is not None or parsed.password is not None:
        raise UnsafeWorkUrlError("链接不能包含用户凭证")
    hostname = parsed.hostname
    if not hostname:
        raise UnsafeWorkUrlError("链接缺少域名")
    normalized_hostname = hostname.rstrip(".").lower()
    if normalized_hostname == "localhost" or normalized_hostname.endswith(
        (".local", ".internal", ".localhost")
    ):
        raise UnsafeWorkUrlError("链接域名属于内部地址")
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    if port not in {80, 443}:
        raise UnsafeWorkUrlError("链接端口不在安全允许列表")
    try:
        ipaddress.ip_address(hostname)
    except ValueError:
        if not resolve_dns:
            return url
        try:
            answers = resolver(hostname, port, type=socket.SOCK_STREAM)
        except OSError as exc:
            raise UnsafeWorkUrlError("域名解析失败") from exc
        addresses = {str(answer[4][0]) for answer in answers if len(answer) >= 5}
        if not addresses:
            raise UnsafeWorkUrlError("域名没有可用地址")
        for address in addresses:
            _require_global_address(address)
    else:
        raise UnsafeWorkUrlError("链接不能使用 IP 字面量")
    return url


class _MetadataParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.meta: dict[str, str] = {}
        self.canonical_url: str | None = None
        self.json_ld: list[str] = []
        self._inside_json_ld = False
        self._script_chunks: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {str(name).lower(): value for name, value in attrs}
        if tag.lower() == "meta":
            key = (values.get("property") or values.get("name") or "").strip().lower()
            content = (values.get("content") or "").strip()
            if key and content and key not in self.meta:
                self.meta[key] = content
        elif tag.lower() == "link":
            rel = (values.get("rel") or "").lower().split()
            href = (values.get("href") or "").strip()
            if "canonical" in rel and href and self.canonical_url is None:
                self.canonical_url = href
        elif tag.lower() == "script":
            script_type = (values.get("type") or "").lower().split(";", 1)[0].strip()
            if script_type == "application/ld+json":
                self._inside_json_ld = True
                self._script_chunks = []

    def handle_data(self, data: str) -> None:
        if self._inside_json_ld:
            self._script_chunks.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "script" and self._inside_json_ld:
            self.json_ld.append("".join(self._script_chunks))
            self._inside_json_ld = False
            self._script_chunks = []


def _parse_datetime(value: object) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    normalized = value.strip()
    if normalized.endswith("Z"):
        normalized = normalized[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


def _same_normalized_domain(left_url: str, right_url: str) -> bool:
    left = build_citation_url_match_key(left_url)
    right = build_citation_url_match_key(right_url)
    if left is None or right is None:
        return False
    return (
        urlsplit(left.normalized_url).hostname
        == urlsplit(right.normalized_url).hostname
    )


def _should_update_published_at(
    work: TrackedWork,
    metadata: WorkPageMetadata,
    *,
    checked_at: datetime,
) -> bool:
    value = metadata.published_at
    source = metadata.published_at_source
    if value is None or source not in _PUBLISHED_AT_SOURCE_PRIORITY:
        return False
    stored_value = to_store(value)
    if stored_value < _MIN_PUBLISHED_AT:
        return False
    if stored_value > checked_at + _PUBLISHED_AT_FUTURE_TOLERANCE:
        return False
    if work.published_at is None:
        return True
    return _PUBLISHED_AT_SOURCE_PRIORITY[source] > _PUBLISHED_AT_SOURCE_PRIORITY.get(
        work.published_at_source or "", 0
    )


def _json_ld_objects(value: object):
    """迭代遍历不可信 JSON-LD，避免深层输入耗尽 Python 调用栈。"""
    pending = [value]
    while pending:
        current = pending.pop()
        if isinstance(current, dict):
            yield current
            graph = current.get("@graph")
            if isinstance(graph, list):
                pending.extend(reversed(graph))
        elif isinstance(current, list):
            pending.extend(reversed(current))


def extract_html_metadata(
    content: bytes, *, content_type: str | None
) -> WorkPageMetadata:
    """只做确定性元数据提取：JSON-LD > OpenGraph/article meta。"""
    media_type = (content_type or "").lower()
    if "html" not in media_type:
        return WorkPageMetadata()
    charset = "utf-8"
    if "charset=" in media_type:
        charset = media_type.split("charset=", 1)[1].split(";", 1)[0].strip()
    try:
        html = content.decode(charset, errors="replace")
    except LookupError:
        html = content.decode("utf-8", errors="replace")
    parser = _MetadataParser()
    parser.feed(html)

    for block in parser.json_ld:
        try:
            value = json.loads(block)
        except (json.JSONDecodeError, TypeError, RecursionError):
            continue
        for item in _json_ld_objects(value):
            published = _parse_datetime(item.get("datePublished"))
            if published is not None:
                publisher = item.get("publisher")
                publisher_name = (
                    publisher.get("name") if isinstance(publisher, dict) else None
                )
                return WorkPageMetadata(
                    site_name=(
                        str(publisher_name).strip()
                        if publisher_name
                        else parser.meta.get("og:site_name")
                    ),
                    canonical_url=parser.canonical_url,
                    published_at=published,
                    published_at_source="json_ld",
                )
    published = _parse_datetime(
        parser.meta.get("article:published_time")
        or parser.meta.get("og:published_time")
    )
    published_at_source = "open_graph" if published else None
    if published is None:
        published = _parse_datetime(parser.meta.get("date"))
        published_at_source = "html_meta" if published else None
    return WorkPageMetadata(
        site_name=parser.meta.get("og:site_name"),
        canonical_url=parser.canonical_url,
        published_at=published,
        published_at_source=published_at_source,
    )


def fetch_work_page(url: str) -> WorkLinkFetchResult:
    """通过受控代理抓取，禁止自动跳转并逐跳重新校验 URL/DNS。

    一次验活对应一个签名 deadline 头（设计 §6.1/§6.2）：密钥环加载、签名与
    10 秒单调时钟预算在开始时各生成一次，全部跳转复用同一个
    ``httpx.Proxy``；代理按签名绝对截止时间执行硬时限，应用侧每跳把 HTTPX
    单操作 timeout 收紧到剩余预算以内。密钥文件未配置/缺失/非法或能力声明
    缺失时 fail closed，不构造 Client。
    """
    settings = get_settings()
    if not settings.WORK_TRACKING_LINK_CHECK_PROXY_URL:
        raise RuntimeError("作品链接检查未配置受控出网代理")
    if not settings.WORK_TRACKING_LINK_CHECK_PROXY_ENFORCES_SSRF:
        raise RuntimeError("作品链接检查代理未声明具备 SSRF 与 DNS rebinding 防护")
    if not settings.WORK_TRACKING_LINK_CHECK_PROXY_ENFORCES_HARD_TIMEOUT:
        raise RuntimeError("作品链接检查代理未声明具备硬超时能力")
    if not settings.WORK_TRACKING_LINK_CHECK_PROXY_DEADLINE_KEYS_FILE:
        raise RuntimeError("作品链接检查未配置签名密钥文件")
    current = url
    redirects: list[str] = []
    timeout_seconds = settings.WORK_TRACKING_LINK_CHECK_TIMEOUT_SECONDS
    app_deadline = monotonic() + timeout_seconds
    key_ring = load_deadline_key_ring(
        settings.WORK_TRACKING_LINK_CHECK_PROXY_DEADLINE_KEYS_FILE
    )
    proxy_header = build_proxy_deadline_header(key_ring)
    proxy = httpx.Proxy(
        settings.WORK_TRACKING_LINK_CHECK_PROXY_URL,
        headers={DEADLINE_HEADER_NAME: proxy_header},
    )
    if app_deadline - monotonic() <= 0:
        raise TimeoutError("作品链接检查超过总时限")
    target_headers = {"User-Agent": "GEO-Platform-WorkLinkChecker/1.0"}
    with httpx.Client(
        proxy=proxy,
        timeout=None,
        follow_redirects=False,
        headers=target_headers,
    ) as client:
        for _ in range(settings.WORK_TRACKING_LINK_CHECK_MAX_REDIRECTS + 1):
            _raise_if_total_deadline_exceeded(app_deadline)
            validate_public_http_url(current, resolve_dns=False)
            remaining = app_deadline - monotonic()
            if remaining <= 0:
                raise TimeoutError("作品链接检查超过总时限")
            with client.stream(
                "GET", current, timeout=httpx.Timeout(remaining)
            ) as response:
                _raise_if_total_deadline_exceeded(app_deadline)
                if response.status_code in {301, 302, 303, 307, 308}:
                    location = response.headers.get("location")
                    if not location:
                        return WorkLinkFetchResult(
                            response.status_code,
                            current,
                            tuple(redirects),
                            WorkPageMetadata(),
                        )
                    current = urljoin(current, location)
                    validate_public_http_url(current, resolve_dns=False)
                    redirects.append(current)
                    continue
                chunks: list[bytes] = []
                size = 0
                for chunk in response.iter_bytes():
                    _raise_if_total_deadline_exceeded(app_deadline)
                    size += len(chunk)
                    if size > settings.WORK_TRACKING_LINK_CHECK_MAX_RESPONSE_BYTES:
                        raise ValueError("网页响应超过大小限制")
                    chunks.append(chunk)
                metadata = extract_html_metadata(
                    b"".join(chunks),
                    content_type=response.headers.get("content-type"),
                )
                return WorkLinkFetchResult(
                    response.status_code,
                    current,
                    tuple(redirects),
                    metadata,
                )
    raise ValueError("网页跳转次数超过限制")


def _raise_if_total_deadline_exceeded(deadline: float) -> None:
    if monotonic() >= deadline:
        raise TimeoutError("作品链接检查超过总时限")


def _add_alias_if_available(db, work: TrackedWork, url: str, alias_type: str) -> bool:
    key = build_citation_url_match_key(url)
    if key is None:
        return False
    existing = db.execute(
        select(TrackedWorkUrlAlias).where(
            TrackedWorkUrlAlias.project_id == work.project_id,
            TrackedWorkUrlAlias.url_match_version == key.version,
            TrackedWorkUrlAlias.url_match_hash == key.sha256,
            TrackedWorkUrlAlias.is_deleted.is_(False),
        )
    ).scalar_one_or_none()
    if existing is not None:
        return False
    alias = TrackedWorkUrlAlias(
        project_id=work.project_id,
        work_id=work.id,
        alias_type=alias_type,
        url=url,
        normalized_url=key.normalized_url,
        url_match_version=key.version,
        url_match_hash=key.sha256,
        discovered_at=now_store(),
        tenant_id=work.tenant_id,
        created_by=work.created_by,
        updated_by=work.updated_by,
    )
    try:
        with db.begin_nested():
            db.add(alias)
            db.flush()
    except IntegrityError:
        # 并发检查可能同时发现同一 URL。唯一索引是最终裁决者；保存点只
        # 回滚冲突别名，不得让作品状态、检查时间等同一任务结果整体丢失。
        existing = db.execute(
            select(TrackedWorkUrlAlias).where(
                TrackedWorkUrlAlias.project_id == work.project_id,
                TrackedWorkUrlAlias.url_match_version == key.version,
                TrackedWorkUrlAlias.url_match_hash == key.sha256,
                TrackedWorkUrlAlias.is_deleted.is_(False),
            )
        ).scalar_one_or_none()
        if existing is None:
            raise
        return False
    return True


def execute_work_link_check(
    work_id: int,
    dispatch_token: str | None = None,
    maintenance_date: str | None = None,
    maintenance_timezone: str | None = None,
) -> None:
    """Actor 服务入口；外部请求结束后以短事务幂等写回。

    ``maintenance_date`` 只用于日志与抖动槽位归属（周期复查消息携带），
    不影响写回边界计算。``maintenance_timezone`` 由调度行经 Handler → Actor
    消息显式透传（设计 §13.1），用于计算下次每日边界；缺失时回退模块常量，
    不读取 Settings。
    """
    settings = get_settings()
    if not (
        settings.WORK_CITATION_TRACKING_ENABLED
        and settings.WORK_TRACKING_LINK_CHECK_ENABLED
    ):
        return
    claim_at = now_store()
    lease_seconds = max(
        300,
        settings.WORK_TRACKING_LINK_CHECK_TIMEOUT_SECONDS
        * (settings.WORK_TRACKING_LINK_CHECK_MAX_REDIRECTS + 1)
        * 4
        + 60,
    )
    lease_until = claim_at + timedelta(seconds=lease_seconds)
    claim_conditions = [
        TrackedWork.id == work_id,
        TrackedWork.is_deleted.is_(False),
    ]
    if dispatch_token is None:
        claim_conditions.extend(
            [
                TrackedWork.link_check_dispatch_token.is_(None),
                or_(
                    TrackedWork.next_check_at.is_(None),
                    TrackedWork.next_check_at <= claim_at,
                ),
            ]
        )
    else:
        claim_conditions.append(TrackedWork.link_check_dispatch_token == dispatch_token)
    with SessionLocal() as db:
        claimed = db.execute(
            update(TrackedWork)
            .where(*claim_conditions)
            .values(next_check_at=lease_until, link_check_dispatch_token=None)
            .returning(
                TrackedWork.source_url,
                TrackedWork.url_match_version,
                TrackedWork.url_match_hash,
                TrackedWork.link_status,
                TrackedWork.consecutive_failures,
                TrackedWork.last_checked_at,
                TrackedWork.normalized_domain,
            )
        ).one_or_none()
        db.commit()
        if claimed is None:
            return
        source_url = str(claimed[0])
        expected_version = int(claimed[1])
        expected_hash = str(claimed[2])
        previous_status = str(claimed[3])
        previous_failures = int(claimed[4])
        was_first_check = claimed[5] is None
        claimed_domain = claimed[6]

    checked_at = now_store()
    try:
        gate_domain = claimed_domain or urlsplit(source_url).hostname or "unknown"
        with _link_check_semaphore(settings.WORK_TRACKING_LINK_CHECK_MAX_CONCURRENCY):
            with _domain_request_gate(gate_domain):
                result = fetch_work_page(source_url)
        error_code = None
    except UnsafeWorkUrlError:
        result = None
        error_code = "unsafe_url"
    except (httpx.HTTPError, OSError, ValueError, RuntimeError):
        result = None
        error_code = "request_failed"

    projection_enabled = bool(
        getattr(settings, "WORK_CITATION_PROJECTION_ENABLED", False)
    )
    with SessionLocal() as db:
        project_id = db.scalar(
            select(TrackedWork.project_id).where(TrackedWork.id == work_id)
        )
        matching_state_locked = False
        if project_id is not None and projection_enabled:
            from app.geo_monitoring.services.work_citation_projection_state import (
                lock_project_matching_state,
                matching_control_needed,
            )

            if matching_control_needed(db, int(project_id)):
                lock_project_matching_state(db, int(project_id))
                matching_state_locked = True
        work = db.execute(
            select(TrackedWork)
            .where(
                TrackedWork.id == work_id,
                TrackedWork.is_deleted.is_(False),
            )
            .with_for_update()
        ).scalar_one_or_none()
        if (
            work is None
            or work.url_match_version != expected_version
            or work.url_match_hash != expected_hash
            or work.next_check_at is None
            or from_store(work.next_check_at) != lease_until
        ):
            return
        previous_domain_is_xhs = is_xhs_domain(work.normalized_domain)
        work.last_checked_at = checked_at
        work.check_error_code = error_code
        # 成功或失败统一对齐到下一维护日 04:00 边界（05:00 完成 → 次日 04:00，
        # 不再使用 checked_at + 24 小时，避免周期复查错过边界延迟到约 47 小时）。
        # 时区来自消息（Handler → Actor 显式透传，设计 §13.1），不回退 Settings。
        effective_timezone = maintenance_timezone or DEFAULT_MAINTENANCE_TIMEZONE
        work.next_check_at = next_link_check_boundary(
            checked_at,
            effective_timezone,
            settings.WORK_TRACKING_LINK_CHECK_RECHECK_DAYS,
        )
        if result is None:
            work.consecutive_failures = previous_failures + 1
            if error_code == "unsafe_url":
                work.link_status = "invalid"
            elif work.consecutive_failures >= 3:
                work.link_status = "unknown"
            else:
                work.link_status = previous_status
            if was_first_check and projection_enabled:
                # 显式失败同样提前解除第 1 代防抖；超时崩溃路径不写回，
                # 保持自然 120 秒防抖
                _release_first_check_projection_debounce(db, work)
            db.commit()
            return
        work.last_http_status = result.status_code
        work.resolved_url = result.final_url
        if result.status_code in {404, 410}:
            work.consecutive_failures = previous_failures + 1
            work.link_status = (
                "invalid" if work.consecutive_failures >= 2 else previous_status
            )
        elif 200 <= result.status_code < 300 or result.status_code in {
            401,
            403,
            405,
            429,
        }:
            work.link_status = "normal"
            work.consecutive_failures = 0
        else:
            work.consecutive_failures = previous_failures + 1
            work.link_status = (
                "unknown" if work.consecutive_failures >= 3 else previous_status
            )

        alias_added = False
        if 200 <= result.status_code < 300:
            final_is_same_site = _same_normalized_domain(source_url, result.final_url)
            accepted_canonical: str | None = None
            if final_is_same_site and result.metadata.canonical_url:
                canonical = urljoin(result.final_url, result.metadata.canonical_url)
                if _same_normalized_domain(source_url, canonical):
                    try:
                        validate_public_http_url(canonical, resolve_dns=False)
                    except UnsafeWorkUrlError:
                        pass
                    else:
                        accepted_canonical = canonical
                        alias_added = (
                            _add_alias_if_available(db, work, canonical, "canonical")
                            or alias_added
                        )
            work.canonical_url = accepted_canonical
            if final_is_same_site and result.metadata.site_name:
                work.source_name = result.metadata.site_name[:255]
            if final_is_same_site and _should_update_published_at(
                work, result.metadata, checked_at=checked_at
            ):
                work.published_at = to_store(result.metadata.published_at)
                work.published_at_source = result.metadata.published_at_source
            for redirect_url in result.redirect_urls:
                if _same_normalized_domain(source_url, redirect_url):
                    alias_added = (
                        _add_alias_if_available(db, work, redirect_url, "redirect")
                        or alias_added
                    )
            effective_key = build_citation_url_match_key(
                accepted_canonical
                or (result.final_url if final_is_same_site else source_url)
            )
            if effective_key is not None:
                effective_domain = urlsplit(effective_key.normalized_url).hostname
                if effective_domain:
                    work.normalized_domain = effective_domain.lower()
            domain_row = db.execute(
                select(DomainSourceType).where(
                    DomainSourceType.domain == work.normalized_domain,
                    DomainSourceType.is_deleted.is_(False),
                )
            ).scalar_one_or_none()
            if domain_row is not None:
                work.source_type = domain_row.source_type
                work.source_classifier_version = domain_row.classifier_version
                # SessionLocal 关闭 autoflush；先持久化当前作品的新域名/分类，避免后续
                # bulk UPDATE 的会话同步用数据库旧值覆盖当前对象。
                db.flush()
                db.execute(
                    update(TrackedWork)
                    .where(
                        TrackedWork.project_id == work.project_id,
                        TrackedWork.normalized_domain == work.normalized_domain,
                        TrackedWork.tenant_id.is_not_distinct_from(work.tenant_id),
                        TrackedWork.is_deleted.is_(False),
                    )
                    .values(
                        source_type=domain_row.source_type,
                        source_classifier_version=domain_row.classifier_version,
                    )
                )
        matching_projection_requested = False
        domain_is_xhs = is_xhs_domain(work.normalized_domain)
        if projection_enabled and domain_is_xhs != previous_domain_is_xhs:
            from app.geo_monitoring.services.work_citation_projection_state import (
                request_work_projection,
            )

            request_work_projection(
                db,
                work,
                reason="matching_changed",
                operation="rebuild",
                priority=2,
            )
            matching_projection_requested = True
            if matching_state_locked and work.title_match_value is not None:
                from app.geo_monitoring.services.work_citation_tracking import (
                    _other_xhs_group_member_exists,
                    _register_matching_group_change,
                )

                if _other_xhs_group_member_exists(
                    db,
                    project_id=work.project_id,
                    tenant_id=work.tenant_id,
                    title_value=work.title_match_value,
                    exclude_work_ids={work.id},
                ):
                    _register_matching_group_change(
                        db,
                        work.project_id,
                        [(work.tenant_id, work.title_match_value)],
                    )
        if was_first_check and projection_enabled:
            _release_first_check_projection_debounce(db, work)
        if alias_added and projection_enabled:
            _merge_alias_into_work_projection(db, work)
        if maintenance_date is not None:
            logger.info(
                "work link check completed work_id=%s maintenance_date=%s "
                "status=%s",
                work_id,
                maintenance_date,
                work.link_status,
            )
        db.commit()
        if (alias_added or matching_projection_requested) and projection_enabled:
            # 数据已提交后即时补位；异常只记日志，由 scheduler 扫描兜底。
            from app.geo_monitoring.services.work_citation_projection_dispatch import (
                kick_work_citation_projection_dispatch,
            )

            try:
                kick_work_citation_projection_dispatch()
            except Exception:
                logger.exception(
                    "failed to kick work citation projection dispatch after alias "
                    "work_id=%s",
                    work_id,
                )


def _projection_state(db, work: TrackedWork) -> WorkCitationWorkProjectionState | None:
    return db.execute(
        select(WorkCitationWorkProjectionState).where(
            WorkCitationWorkProjectionState.work_id == work.id
        )
    ).scalar_one_or_none()


def _release_first_check_projection_debounce(
    db, work: TrackedWork
) -> None:
    """首次检查完成（成功或显式失败）后提前解除第 1 代 new_work 防抖。

    min 语义保证慢完成/超时完成的首次检查不会把派发时刻推迟到自然 120 秒
    防抖之后：检查早于防抖完成时提前到当前时刻，晚于防抖完成时保持不变，
    60 秒派发器始终按 dispatch_not_before 派发。
    """
    state = _projection_state(db, work)
    if (
        state is None
        or state.requested_generation != 1
        or state.status in (_PROJECTION_RUNNING, _PROJECTION_COMPLETED)
        or state.dispatch_not_before is None
    ):
        return
    # from_store 归一化：SQLite 测试库回读为 naive，生产 PG 为 aware
    current = from_store(state.dispatch_not_before)
    state.dispatch_not_before = min(current, now_utc())
    db.flush()


def _merge_alias_into_work_projection(db, work: TrackedWork) -> None:
    """别名发现后的代际合并（与链接写回共用同一事务，作品行 FOR UPDATE 内）。

    - 第 1 代仍未运行/完成：只更新同代输入（投影 Actor 执行时实时读取别名表）
      并提前解除防抖，绝不重复请求新代（避免同一次检查产生两代请求）；
    - 第 1 代已运行/完成或更高代：``request_work_projection`` 创建
      ``alias_changed`` 新一代（priority=2），由统一 Dispatcher 派发。
    提交后由调用方 kick 即时补位；不直接发送历史回算 Actor。
    """
    from app.geo_monitoring.services.work_citation_projection_state import (
        request_work_projection,
    )

    state = _projection_state(db, work)
    if (
        state is not None
        and state.requested_generation == 1
        and state.status not in (_PROJECTION_RUNNING, _PROJECTION_COMPLETED)
    ):
        # from_store 归一化：SQLite 测试库回读为 naive，生产 PG 为 aware
        current = (
            from_store(state.dispatch_not_before)
            if state.dispatch_not_before is not None
            else now_utc()
        )
        state.dispatch_not_before = min(current, now_utc())
        db.flush()
        return
    request_work_projection(
        db,
        work,
        reason="alias_changed",
        operation="rebuild",
        priority=2,
    )


# ---------------------------------------------------------------------------
# 调度域派发入口（Task 10 自 app.scheduler.jobs 迁入，语义不变，仅增加
# 显式 maintenance_timezone 透传；jobs.py 保留兼容委托壳）
# ---------------------------------------------------------------------------


def work_link_check_scan_callback(
    *,
    session_factory,
    maintenance_timezone: str | None = None,
) -> int:
    """60 秒轻量恢复：只补偿首次检查（``last_checked_at IS NULL`` 且
    「无有效 token」），避免 Broker 发送失败后等待一天。

    候选谓词为「从未预订（token 为空且 ``next_check_at`` 为空）或租约已过期
    （``next_check_at <= now``）」：残留过期 token 的消息（已预订成功但从未
    被认领，如 broker 重启丢消息）视为无效并被重新派发新 token；旧 token
    消息到达时由 Actor 认领 CAS（token 比对）判定失效并 no-op。带有效租约的
    在飞首次检查（含已认领、token 已清空但写回前的窗口）由
    ``next_check_at > now`` 排除，不重复派发。

    周期复查（``last_checked_at IS NOT NULL``）由每日 04:00 维护投递
    （``dispatch_periodic_link_rechecks``），本扫描不为其投递消息。扫描
    事务内不访问外部 URL。

    ``maintenance_timezone`` 非 None 时作为 kwargs 写进消息（Task 10 显式
    时区链路）；None 时保持旧消息形态（2 位置参数），兼容旧静态 Job 调用。
    """
    from app.worker.actors.work_link_check import check_tracked_work_link

    runtime_settings = get_settings()
    if not (
        runtime_settings.WORK_CITATION_TRACKING_ENABLED
        and runtime_settings.WORK_TRACKING_LINK_CHECK_ENABLED
    ):
        return 0
    now = now_store()
    dispatch_until = now + timedelta(seconds=WORK_LINK_DISPATCH_LEASE_SECONDS)
    reservations: list[tuple[int, str]] = []
    with session_factory() as db:
        candidate_ids = list(
            db.execute(
                select(TrackedWork.id)
                .where(
                    TrackedWork.is_deleted.is_(False),
                    TrackedWork.last_checked_at.is_(None),
                    or_(
                        and_(
                            TrackedWork.link_check_dispatch_token.is_(None),
                            TrackedWork.next_check_at.is_(None),
                        ),
                        TrackedWork.next_check_at <= now,
                    ),
                )
                .order_by(
                    TrackedWork.next_check_at.asc().nullsfirst(),
                    TrackedWork.id,
                )
                .limit(runtime_settings.WORK_TRACKING_LINK_CHECK_BATCH_SIZE)
            ).scalars()
        )
        for work_id in candidate_ids:
            dispatch_token = uuid4().hex
            reserved_id = db.execute(
                update(TrackedWork)
                .where(
                    TrackedWork.id == work_id,
                    TrackedWork.is_deleted.is_(False),
                    TrackedWork.last_checked_at.is_(None),
                    or_(
                        and_(
                            TrackedWork.link_check_dispatch_token.is_(None),
                            TrackedWork.next_check_at.is_(None),
                        ),
                        TrackedWork.next_check_at <= now,
                    ),
                )
                .values(
                    next_check_at=dispatch_until,
                    link_check_dispatch_token=dispatch_token,
                )
                .returning(TrackedWork.id)
            ).scalar_one_or_none()
            if reserved_id is not None:
                reservations.append((int(reserved_id), dispatch_token))
        db.commit()

    for index, (work_id, dispatch_token) in enumerate(reservations):
        try:
            if maintenance_timezone is not None:
                check_tracked_work_link.send(
                    work_id, dispatch_token, maintenance_timezone=maintenance_timezone
                )
            else:
                check_tracked_work_link.send(work_id, dispatch_token)
        except Exception:
            with session_factory() as db:
                for pending_id, pending_token in reservations[index:]:
                    db.execute(
                        update(TrackedWork)
                        .where(
                            TrackedWork.id == pending_id,
                            TrackedWork.link_check_dispatch_token == pending_token,
                        )
                        .values(
                            next_check_at=now,
                            link_check_dispatch_token=None,
                        )
                    )
                db.commit()
            raise
    return len(reservations)


def dispatch_periodic_link_rechecks(
    *,
    session_factory,
    maintenance_date: date,
    maintenance_boundary: datetime,
    maintenance_timezone: str | None = None,
) -> int:
    """每日 04:00 维护调用的周期复查投递（Task 8 维护入口复用）。

    只选择已经完成过至少一次检查（``last_checked_at IS NOT NULL``）、已到期
    （``next_check_at <= maintenance_boundary``）且创建时间在维护边界前配置的
    滚动窗口内（``created_at >= window_start``，窗口天数由
    ``WORK_TRACKING_LINK_CHECK_RECHECK_WINDOW_DAYS`` 控制）的作品；窗口只
    约束周期复查，不影响首次直接投递与 ``work_link_check_scan_callback`` 的
    首次检查恢复。
    消息使用 Dramatiq ``delay`` 选项按 work/date 确定性抖动分散到
    04:00～06:00。交付租约覆盖最大抖动与启动余量：认领后 ``next_check_at``
    位于未来，同一维护日重复 Job 无法再选中，即使重复消息到达，Actor 的
    token CAS 也只会执行一个有效 token。合法预订后因抖动延迟到窗口外的消息
    仍允许执行，Actor 不按实际消费时刻再次判断窗口。

    ``maintenance_timezone`` 非 None 时作为第 4 个消息参数透传（Task 10
    显式时区链路）；None 时保持旧 3 参数消息形态，兼容旧静态 Job 调用。
    """
    from app.worker.actors.work_link_check import check_tracked_work_link

    runtime_settings = get_settings()
    if not (
        runtime_settings.WORK_CITATION_TRACKING_ENABLED
        and runtime_settings.WORK_TRACKING_LINK_CHECK_ENABLED
    ):
        return 0
    jitter_seconds = getattr(
        runtime_settings, "WORK_TRACKING_LINK_CHECK_JITTER_SECONDS", 7200
    )
    max_candidates = getattr(
        runtime_settings, "WORK_CITATION_MAINTENANCE_MAX_CANDIDATES", 5000
    )
    window_start = maintenance_boundary - timedelta(
        days=runtime_settings.WORK_TRACKING_LINK_CHECK_RECHECK_WINDOW_DAYS
    )
    # 候选 SELECT 与预订 token 的 UPDATE/CAS 复用同一组完整资格条件，防止作品
    # 在查询与预订之间因删除、复查时间或租约并发变化而被错误认领。
    eligible_conditions = (
        TrackedWork.is_deleted.is_(False),
        TrackedWork.last_checked_at.is_not(None),
        TrackedWork.next_check_at.is_not(None),
        TrackedWork.next_check_at <= maintenance_boundary,
        TrackedWork.created_at >= window_start,
    )
    now = now_store()
    dispatch_until = now + timedelta(
        seconds=jitter_seconds + WORK_LINK_DISPATCH_LEASE_SECONDS
    )
    maintenance_date_str = maintenance_date.isoformat()
    reservations: list[tuple[int, str, int]] = []
    with session_factory() as db:
        candidate_ids = list(
            db.execute(
                select(TrackedWork.id)
                .where(*eligible_conditions)
                .order_by(TrackedWork.next_check_at.asc(), TrackedWork.id)
                .limit(max_candidates)
            ).scalars()
        )
        for work_id in candidate_ids:
            dispatch_token = uuid4().hex
            delay_seconds = deterministic_link_check_delay_seconds(
                work_id, maintenance_date, jitter_seconds
            )
            reserved_id = db.execute(
                update(TrackedWork)
                .where(TrackedWork.id == work_id, *eligible_conditions)
                .values(
                    next_check_at=dispatch_until,
                    link_check_dispatch_token=dispatch_token,
                )
                .returning(TrackedWork.id)
            ).scalar_one_or_none()
            if reserved_id is not None:
                reservations.append((int(reserved_id), dispatch_token, delay_seconds))
        db.commit()

    for index, (work_id, dispatch_token, delay_seconds) in enumerate(reservations):
        try:
            if maintenance_timezone is not None:
                check_tracked_work_link.send_with_options(
                    args=(
                        work_id,
                        dispatch_token,
                        maintenance_date_str,
                        maintenance_timezone,
                    ),
                    delay=delay_seconds * 1000,
                )
            else:
                check_tracked_work_link.send_with_options(
                    args=(work_id, dispatch_token, maintenance_date_str),
                    delay=delay_seconds * 1000,
                )
        except Exception:
            with session_factory() as db:
                for pending_id, pending_token, _pending_delay in reservations[index:]:
                    db.execute(
                        update(TrackedWork)
                        .where(
                            TrackedWork.id == pending_id,
                            TrackedWork.link_check_dispatch_token == pending_token,
                        )
                        .values(
                            next_check_at=now,
                            link_check_dispatch_token=None,
                        )
                    )
                db.commit()
            raise
    return len(reservations)
