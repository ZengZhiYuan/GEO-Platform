"""作品链接 HTTP 状态检查、逐跳 URL 校验与异步结果写回。"""

from __future__ import annotations

import ipaddress
import logging
import socket
from functools import lru_cache
from threading import BoundedSemaphore
from time import monotonic
from dataclasses import dataclass
from datetime import timedelta
from typing import Callable
from urllib.parse import urljoin, urlsplit

import httpx
from sqlalchemy import or_, select, update
from sqlalchemy.exc import IntegrityError

from app.core.config import get_settings
from app.core.database import SessionLocal
from app.core.timezone import now_store
from app.geo_monitoring.models import TrackedWork, TrackedWorkUrlAlias
from app.geo_monitoring.models import DomainSourceType
from app.geo_monitoring.services.citation_urls import build_citation_url_match_key


logger = logging.getLogger(__name__)


class UnsafeWorkUrlError(ValueError):
    """链接不满足公网 HTTP(S) 安全边界。"""


class WorkLinkConfigurationError(RuntimeError):
    """链接检查 Worker 的出网配置不满足运行要求。"""


@dataclass(frozen=True, slots=True)
class WorkLinkFetchResult:
    status_code: int
    final_url: str
    redirect_urls: tuple[str, ...]


Resolver = Callable[..., list]


@lru_cache(maxsize=8)
def _link_check_semaphore(max_concurrency: int) -> BoundedSemaphore:
    """限制单个 Worker 进程的外部链接检查并发。"""
    return BoundedSemaphore(max_concurrency)


@lru_cache(maxsize=2)
def _log_link_check_mode_once(mode: str) -> None:
    if mode == "direct":
        logger.warning(
            "作品链接检查使用直连模式：仅判断 HTTP 状态，不读取正文，"
            "且不提供出网安全隔离保证"
        )
    else:
        logger.info("作品链接检查使用受控代理模式")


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
            return key.normalized_url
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
    return key.normalized_url


def _same_normalized_domain(left_url: str, right_url: str) -> bool:
    left = build_citation_url_match_key(left_url)
    right = build_citation_url_match_key(right_url)
    if left is None or right is None:
        return False
    return (
        urlsplit(left.normalized_url).hostname
        == urlsplit(right.normalized_url).hostname
    )


def fetch_work_page(url: str) -> WorkLinkFetchResult:
    """流式检查链接状态，不读取响应正文，并逐跳校验重定向 URL。"""
    settings = get_settings()
    proxy_url = settings.WORK_TRACKING_LINK_CHECK_PROXY_URL
    client_kwargs: dict[str, object] = {
        "timeout": httpx.Timeout(settings.WORK_TRACKING_LINK_CHECK_TIMEOUT_SECONDS),
        "follow_redirects": False,
        "trust_env": False,
        "headers": {"User-Agent": "GEO-Platform-WorkLinkChecker/1.0"},
    }
    if proxy_url:
        if not settings.WORK_TRACKING_LINK_CHECK_PROXY_ENFORCES_SSRF:
            raise WorkLinkConfigurationError(
                "作品链接检查代理未声明具备 SSRF 与 DNS rebinding 防护"
            )
        if not settings.WORK_TRACKING_LINK_CHECK_PROXY_ENFORCES_HARD_TIMEOUT:
            raise WorkLinkConfigurationError(
                "作品链接检查代理未声明具备硬墙钟超时防护"
            )
        client_kwargs["proxy"] = proxy_url
        mode = "proxy"
    elif not settings.WORK_TRACKING_LINK_CHECK_DIRECT_ENABLED:
        raise WorkLinkConfigurationError(
            "作品链接检查未配置受控代理或显式直连模式"
        )
    else:
        mode = "direct"
    _log_link_check_mode_once(mode)
    current = url
    redirects: list[str] = []
    timeout_seconds = settings.WORK_TRACKING_LINK_CHECK_TIMEOUT_SECONDS
    deadline = monotonic() + timeout_seconds
    with httpx.Client(**client_kwargs) as client:
        for _ in range(settings.WORK_TRACKING_LINK_CHECK_MAX_REDIRECTS + 1):
            _raise_if_total_deadline_exceeded(deadline)
            current = validate_public_http_url(current, resolve_dns=False)
            with client.stream("GET", current) as response:
                _raise_if_total_deadline_exceeded(deadline)
                if response.status_code in {301, 302, 303, 307, 308}:
                    location = response.headers.get("location")
                    if not location:
                        return WorkLinkFetchResult(
                            response.status_code,
                            current,
                            tuple(redirects),
                        )
                    current = validate_public_http_url(
                        urljoin(current, location), resolve_dns=False
                    )
                    redirects.append(current)
                    continue
                return WorkLinkFetchResult(
                    response.status_code,
                    current,
                    tuple(redirects),
                )
    raise ValueError("网页跳转次数超过限制")


def _raise_if_total_deadline_exceeded(deadline: float) -> None:
    if monotonic() >= deadline:
        raise TimeoutError("作品链接检查超过总时限")


def _add_alias_if_available(db, work: TrackedWork, url: str, alias_type: str) -> None:
    key = build_citation_url_match_key(url)
    if key is None:
        return
    existing = db.execute(
        select(TrackedWorkUrlAlias).where(
            TrackedWorkUrlAlias.project_id == work.project_id,
            TrackedWorkUrlAlias.url_match_version == key.version,
            TrackedWorkUrlAlias.url_match_hash == key.sha256,
            TrackedWorkUrlAlias.is_deleted.is_(False),
        )
    ).scalar_one_or_none()
    if existing is not None:
        return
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


def execute_work_link_check(work_id: int, dispatch_token: str | None = None) -> None:
    """Actor 服务入口；外部请求结束后以短事务幂等写回。"""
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

    checked_at = now_store()
    try:
        with _link_check_semaphore(settings.WORK_TRACKING_LINK_CHECK_MAX_CONCURRENCY):
            result = fetch_work_page(source_url)
        error_code = None
    except UnsafeWorkUrlError:
        result = None
        error_code = "unsafe_url"
    except WorkLinkConfigurationError as exc:
        logger.error("作品链接检查部署配置无效: %s", exc)
        result = None
        error_code = "configuration_error"
    except (httpx.HTTPError, OSError, ValueError, RuntimeError):
        result = None
        error_code = "request_failed"

    with SessionLocal() as db:
        work = db.execute(
            select(TrackedWork).where(
                TrackedWork.id == work_id,
                TrackedWork.is_deleted.is_(False),
            )
        ).scalar_one_or_none()
        if (
            work is None
            or work.url_match_version != expected_version
            or work.url_match_hash != expected_hash
            or work.next_check_at != lease_until
        ):
            return
        work.last_checked_at = checked_at
        work.check_error_code = error_code
        work.next_check_at = checked_at + timedelta(
            hours=settings.WORK_TRACKING_LINK_CHECK_RECHECK_HOURS
        )
        if result is None:
            if error_code == "configuration_error":
                work.consecutive_failures = previous_failures
                work.link_status = previous_status
            elif error_code == "unsafe_url":
                work.consecutive_failures = previous_failures + 1
                work.link_status = "invalid"
            else:
                work.consecutive_failures = previous_failures + 1
                if work.consecutive_failures >= 3:
                    work.link_status = "unknown"
                else:
                    work.link_status = previous_status
            db.commit()
            return
        work.last_http_status = result.status_code
        work.resolved_url = result.final_url
        if result.status_code in {404, 410}:
            work.consecutive_failures = previous_failures + 1
            if previous_status == "normal" and work.consecutive_failures < 2:
                work.link_status = "normal"
            else:
                work.link_status = "invalid"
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

        if 200 <= result.status_code < 300:
            final_is_same_site = _same_normalized_domain(source_url, result.final_url)
            for redirect_url in result.redirect_urls:
                if _same_normalized_domain(source_url, redirect_url):
                    _add_alias_if_available(db, work, redirect_url, "redirect")
            effective_key = build_citation_url_match_key(
                result.final_url if final_is_same_site else source_url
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
        db.commit()
