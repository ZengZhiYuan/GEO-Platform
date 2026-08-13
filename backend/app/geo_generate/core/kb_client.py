"""外部 GEO 知识库 HTTP 客户端（Protocol + Http + Fake）。

业务层只调用 ingest / delete / search / health；raw-data 两步 API 仅在此映射。
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

import httpx

from app.core.config import Settings, get_settings

logger = logging.getLogger(__name__)


class KnowledgeBaseError(Exception):
    """知识库调用失败（HTTP 错误或对方 code != 0）。"""


class KnowledgeBaseNotConfiguredError(KnowledgeBaseError):
    """知识库服务未配置（base_url / tenant_id）。"""


@dataclass(frozen=True)
class KbDocument:
    resource_type: str  # "brand" | "competitor"
    brand_key: str
    title: str
    content_markdown: str
    tags: dict[str, Any]


@dataclass(frozen=True)
class DocumentRef:
    raw_id: str
    resource_type: str


@dataclass(frozen=True)
class SearchHit:
    raw_id: str
    score: float | None = None
    title: str | None = None
    content: str | None = None
    brand_id: str | None = None
    resource_type: str | None = None


@dataclass(frozen=True)
class SearchResult:
    hits: list[SearchHit]
    total: int | None = None


@runtime_checkable
class KnowledgeBaseClient(Protocol):
    def ingest(self, doc: KbDocument) -> DocumentRef: ...

    def delete(self, ref: DocumentRef) -> None: ...

    def search(
        self,
        *,
        query: str,
        brand_id: str | None = None,
        limit: int = 20,
        **filters: Any,
    ) -> SearchResult: ...

    def health(self) -> dict[str, Any]: ...


_UNSAFE_FILENAME_RE = re.compile(r'[\\/:*?"<>|\x00-\x1f]+')


def _safe_markdown_filename(title: str) -> str:
    base = (title or "").strip() or "document"
    base = _UNSAFE_FILENAME_RE.sub("_", base).strip(" .") or "document"
    if len(base) > 180:
        base = base[:180]
    if not base.lower().endswith(".md"):
        base = f"{base}.md"
    return base


def _normalize_kb_urls(base_url: str) -> tuple[str, str]:
    """返回 (service_root, api_base)。

    配置可为服务根或已含 ``/api/v1`` 的前缀。
    """
    root = (base_url or "").strip().rstrip("/")
    if not root:
        raise KnowledgeBaseNotConfiguredError(
            "GEO_GENERATE_KB_BASE_URL must be configured"
        )
    if root.endswith("/api/v1"):
        service_root = root[: -len("/api/v1")].rstrip("/") or root
        api_base = root
    else:
        service_root = root
        api_base = f"{root}/api/v1"
    return service_root, api_base


class HttpKnowledgeBaseClient:
    """对接外部 GEO 知识库 raw-data / search / health。"""

    def __init__(
        self,
        *,
        base_url: str,
        tenant_id: str,
        api_key: str = "",
        timeout_seconds: float = 60.0,
        http_client: httpx.Client | None = None,
    ) -> None:
        tenant = (tenant_id or "").strip()
        if not tenant:
            raise KnowledgeBaseNotConfiguredError(
                "GEO_GENERATE_KB_TENANT_ID must be configured"
            )
        self._service_root, self._api_base = _normalize_kb_urls(base_url)
        self._tenant_id = tenant
        self._api_key = (api_key or "").strip()
        self._timeout_seconds = float(timeout_seconds)
        self._owns_http = http_client is None
        self._http = http_client or httpx.Client(timeout=self._timeout_seconds)

    @classmethod
    def from_settings(
        cls, settings: Settings | None = None
    ) -> HttpKnowledgeBaseClient:
        cfg = settings or get_settings()
        base_url = (cfg.GEO_GENERATE_KB_BASE_URL or "").strip()
        tenant_id = (cfg.GEO_GENERATE_KB_TENANT_ID or "").strip()
        if not base_url or not tenant_id:
            raise KnowledgeBaseNotConfiguredError(
                "GEO_GENERATE_KB_BASE_URL / GEO_GENERATE_KB_TENANT_ID "
                "must be configured"
            )
        return cls(
            base_url=base_url,
            tenant_id=tenant_id,
            api_key=cfg.GEO_GENERATE_KB_API_KEY or "",
            timeout_seconds=float(cfg.GEO_GENERATE_KB_TIMEOUT_SECONDS),
        )

    def close(self) -> None:
        if self._owns_http:
            self._http.close()

    def _headers(self) -> dict[str, str]:
        if not self._api_key:
            return {}
        return {"Authorization": f"Bearer {self._api_key}"}

    def _request_json(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        data: dict[str, Any] | None = None,
        files: dict[str, Any] | None = None,
        step: str,
    ) -> Any:
        try:
            response = self._http.request(
                method,
                url,
                params=params,
                data=data,
                files=files,
                headers=self._headers(),
                timeout=self._timeout_seconds,
            )
        except httpx.HTTPError as exc:
            logger.warning(
                "[知识库客户端] 传输错误 step=%s exc_type=%s",
                step,
                type(exc).__name__,
            )
            raise KnowledgeBaseError(
                f"kb {step} transport error: {type(exc).__name__}"
            ) from exc

        try:
            body = response.json()
        except ValueError as exc:
            logger.warning(
                "[知识库客户端] 响应非 JSON step=%s status=%s",
                step,
                response.status_code,
            )
            raise KnowledgeBaseError(
                f"kb {step} invalid json status={response.status_code}"
            ) from exc

        if not isinstance(body, dict):
            raise KnowledgeBaseError(f"kb {step} response is not an object")

        code = body.get("code")
        if response.status_code >= 400 or code != 0:
            message = body.get("message") or body.get("msg") or ""
            logger.warning(
                "[知识库客户端] 接口错误 step=%s status=%s code=%s",
                step,
                response.status_code,
                code,
            )
            raise KnowledgeBaseError(
                f"kb {step} failed status={response.status_code} "
                f"code={code} message={message}"
            )
        return body.get("data")

    def ingest(self, doc: KbDocument) -> DocumentRef:
        filename = _safe_markdown_filename(doc.title)
        content_bytes = doc.content_markdown.encode("utf-8")
        tags_json = json.dumps(doc.tags, ensure_ascii=False, separators=(",", ":"))
        upload_url = f"{self._api_base}/raw-data/upload"
        data = self._request_json(
            "POST",
            upload_url,
            data={
                "tenant_id": self._tenant_id,
                "brand_id": doc.brand_key,
                "resource_type": doc.resource_type,
                "tags": tags_json,
            },
            files={
                "file": (filename, content_bytes, "text/markdown; charset=utf-8"),
            },
            step="upload",
        )
        if not isinstance(data, dict) or not data.get("id"):
            raise KnowledgeBaseError("kb upload response missing data.id")
        raw_id = str(data["id"])
        slice_url = f"{self._api_base}/raw-data/{raw_id}/slice"
        self._request_json(
            "POST",
            slice_url,
            params={"resource_type": doc.resource_type},
            step="slice",
        )
        logger.info(
            "[知识库客户端] 上传成功 raw_id=%s resource_type=%s",
            raw_id,
            doc.resource_type,
        )
        return DocumentRef(raw_id=raw_id, resource_type=doc.resource_type)

    def delete(self, ref: DocumentRef) -> None:
        url = f"{self._api_base}/raw-data/{ref.raw_id}"
        self._request_json(
            "DELETE",
            url,
            params={"resource_type": ref.resource_type},
            step="delete",
        )
        logger.info(
            "[知识库客户端] 删除成功 raw_id=%s resource_type=%s",
            ref.raw_id,
            ref.resource_type,
        )

    def search(
        self,
        *,
        query: str,
        brand_id: str | None = None,
        limit: int = 20,
        **filters: Any,
    ) -> SearchResult:
        params: dict[str, Any] = {"q": query, "limit": limit}
        if brand_id is not None:
            params["brand_id"] = brand_id
        for key, value in filters.items():
            if value is not None:
                params[key] = value
        data = self._request_json(
            "GET",
            f"{self._api_base}/search",
            params=params,
            step="search",
        )
        results: list[Any] = []
        total: int | None = None
        if isinstance(data, dict):
            raw_results = data.get("results") or []
            if isinstance(raw_results, list):
                results = raw_results
            if "total" in data and data["total"] is not None:
                try:
                    total = int(data["total"])
                except (TypeError, ValueError):
                    total = None
        elif isinstance(data, list):
            results = data

        hits: list[SearchHit] = []
        for item in results:
            if not isinstance(item, dict):
                continue
            raw_id = item.get("id") or item.get("raw_id")
            if raw_id is None:
                continue
            score_raw = item.get("score")
            try:
                score = float(score_raw) if score_raw is not None else None
            except (TypeError, ValueError) as exc:
                raise KnowledgeBaseError(
                    "kb search failed: invalid score"
                ) from exc
            hits.append(
                SearchHit(
                    raw_id=str(raw_id),
                    score=score,
                    title=item.get("title"),
                    content=item.get("content") or item.get("text"),
                    brand_id=(
                        str(item["brand_id"])
                        if item.get("brand_id") is not None
                        else None
                    ),
                    resource_type=item.get("resource_type"),
                )
            )
        return SearchResult(hits=hits, total=total)

    def health(self) -> dict[str, Any]:
        data = self._request_json(
            "GET",
            f"{self._service_root}/health",
            step="health",
        )
        if isinstance(data, dict):
            return data
        return {"data": data}


@dataclass
class FakeKnowledgeBaseClient:
    """测试用 Fake：记录调用，不访问网络。"""

    search_hits: list[SearchHit] = field(default_factory=list)
    search_total: int | None = None
    ingest_calls: list[dict[str, Any]] = field(default_factory=list)
    delete_calls: list[DocumentRef] = field(default_factory=list)
    search_calls: list[dict[str, Any]] = field(default_factory=list)
    health_response: dict[str, Any] = field(default_factory=lambda: {"ok": True})
    _next_raw_seq: int = 0

    def ingest(self, doc: KbDocument) -> DocumentRef:
        self._next_raw_seq += 1
        raw_id = f"fake-raw-{self._next_raw_seq}"
        self.ingest_calls.append({"doc": doc, "raw_id": raw_id})
        return DocumentRef(raw_id=raw_id, resource_type=doc.resource_type)

    def delete(self, ref: DocumentRef) -> None:
        self.delete_calls.append(ref)

    def search(
        self,
        *,
        query: str,
        brand_id: str | None = None,
        limit: int = 20,
        **filters: Any,
    ) -> SearchResult:
        self.search_calls.append(
            {
                "query": query,
                "brand_id": brand_id,
                "limit": limit,
                "filters": dict(filters),
            }
        )
        return SearchResult(hits=list(self.search_hits), total=self.search_total)

    def health(self) -> dict[str, Any]:
        return dict(self.health_response)
