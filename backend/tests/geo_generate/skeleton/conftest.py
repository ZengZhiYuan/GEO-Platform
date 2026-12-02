"""skeleton 测试共享 fixture 与造数 helper（测试精简治理 Task 5 下沉）。

统一自各测试文件本地重复定义：
- ``_seed_run`` 9 份（签名差异：project 参数 / 强制 running / created_at 窗口 / params 默认）
- ``_create_project`` 5 份（tenant_id 9/100 语义差异）
- ``FakeLlm`` 3 份（classification 严格脚本 / 组合·合成脚本化与默认产出）
- ``_classification_row`` / ``_combo_row`` / ``_combo_task_row`` 行工厂
- ``NOW`` / ``WINDOW_START`` / ``WINDOW_END`` 时间常量
- ``valid_response_for`` / ``CODE_A`` / ``CODE_B``（跨测试文件 import 下沉）
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta
from typing import Any

import pytest

from app.core.config import Settings
from app.core.id_generator_runtime import next_segment_id
from app.core.timezone import now_store
from app.geo_generate.article_types import SKELETON_ARTICLE_TYPES
from app.geo_generate.models import SkeletonAnalysisRun
from app.geo_generate.repositories import skeleton as skeleton_repo
from app.geo_generate.services.llm import GenerateLlmError
from app.geo_generate.services.skeleton.guide_schema import GuideJson, SkeletonGuide
from app.geo_monitoring.models import MonitorProject, MonitorRun, Prompt, PromptSet
from app.geo_monitoring.observation_models import (
    CURRENT_FACT_SCHEMA_VERSION,
    CURRENT_METRIC_VERSION,
    CURRENT_NORMALIZATION_VERSION,
    Observation,
    ObservationCitation,
)
from tests.geo_monitoring.observation_factories import ensure_fact_tables

NOW = datetime(2026, 8, 13, 12, 0, 0)
WINDOW_START = datetime(2026, 7, 9)
WINDOW_END = datetime(2026, 8, 9)

CODE_A = SKELETON_ARTICLE_TYPES[0].code
CODE_B = SKELETON_ARTICLE_TYPES[1].code


def _create_project(
    db,
    *,
    name: str = "skel-project",
    tenant_id: int | None = 9,
    status: str = "active",
    is_deleted: bool = False,
) -> MonitorProject:
    """骨架测试项目（统一 5 份本地定义；tenant_id 语义由调用点显式传）。"""
    row = MonitorProject(project_name=name, status=status, tenant_id=tenant_id)
    if is_deleted:
        row.is_deleted = True
    db.add(row)
    db.flush()
    db.commit()
    db.refresh(row)
    return row


def _seed_run(
    db,
    *,
    project_id: int = 1,
    tenant_id: int = 9,
    status: str = "pending",
    top_n: int = 30,
    params: dict | None = None,
    created_at: datetime | None = None,
    **fields: Any,
) -> SkeletonAnalysisRun:
    """骨架 run 造数（统一 9 份本地定义）。

    - ``created_at`` 传入时窗口取 ``created_at-30d ~ created_at``（批次"近期"判断
      语义，batch 用）；否则用 ``WINDOW_START / WINDOW_END``。
    - ``status`` 默认 ``pending``；其余字段经 ``setattr`` 落库。
    """
    if created_at is not None:
        window_start = created_at - timedelta(days=30)
        window_end = created_at
    else:
        window_start, window_end = WINDOW_START, WINDOW_END
    run = skeleton_repo.create_run(
        db,
        project_id=project_id,
        tenant_id=tenant_id,
        window_start=window_start,
        window_end=window_end,
        top_n=top_n,
        params=params,
    )
    if status != "pending":
        run.status = status
    if created_at is not None:
        run.created_at = created_at
    for key, value in fields.items():
        setattr(run, key, value)
    db.flush()
    db.commit()
    db.refresh(run)
    return run


def valid_guide() -> GuideJson:
    """合法 v3 guide（组合 / 合成测试的默认 LLM 产出）。"""
    return GuideJson.model_validate(
        {
            "schema_version": 3,
            "title_pattern": "{主题}+{价值}",
            "sections": [
                {
                    "heading_pattern": "为什么选择{主题}",
                    "purpose": "概括核心价值",
                    "guidance": "开门见山给出结论，用样本证据支撑",
                    "subsections": [
                        {
                            "heading_pattern": "技术呈现：{技术}+{效果}",
                            "purpose": "说明具体技术与效果",
                            "guidance": "用数据与样本效果描述，避免空泛",
                        }
                    ],
                }
            ],
        }
    )


def valid_skeleton_guide() -> SkeletonGuide:
    """合法 v8 Stage C JSON 产出（synthesize 测试的默认 parsed 产出）。"""
    return SkeletonGuide.model_validate(
        {
            "schema_version": 9,
            "title": "阅读场景与核心体验结合，突出读者收益。",
            "sections": "## 核心体验拆解\n要点：开门见山给结论，用样本证据支撑。",
            "buzzwords": ["特种兵式遛娃"],
            "maxDestinationCount": 0,
            "perspective": "third",
            "emotion": "low",
            "emoji": "none",
            "wordCountLevel": 5,
        }
    )


def valid_response_for(
    codes: list[str], subtypes: list[str | None] | None = None
) -> str:
    """构造分类批次的合法 JSON 响应（classification / classification_execution 用）。

    ``subtypes`` 缺省时全部为 null（显式「无法判断」出口，合法）；传显式
    列表可覆盖为二级 code。
    """
    subtype_list = subtypes if subtypes is not None else [None] * len(codes)
    return json.dumps(
        {
            "classifications": [
                {
                    "index": i,
                    "article_type_code": code,
                    "article_subtype_code": subtype,
                }
                for i, (code, subtype) in enumerate(
                    zip(codes, subtype_list, strict=True)
                )
            ]
        },
        ensure_ascii=False,
    )


class FakeLlm:
    """Fake GenerateLlm：按脚本返回或抛异常，记录每次调用参数。

    合一自 test_skeleton_classification（``outputs`` 严格消费）、
    test_combo_execution / test_skeleton_synthesize（``parsed_outcomes`` /
    ``text_outcomes`` 脚本化，空脚本返回默认 ``valid_guide()``）。
    """

    def __init__(
        self,
        outputs: list[Any] | None = None,
        *,
        parsed_outcomes: list[Any] | None = None,
        text_outcomes: list[Any] | None = None,
        model: str = "fake-model",
    ) -> None:
        self.model = model
        self._outputs = list(outputs or [])
        self._parsed_outcomes = list(parsed_outcomes or [])
        self._text_outcomes = list(text_outcomes or [])
        self.parsed_calls: list[dict[str, Any]] = []
        self.text_calls: list[dict[str, Any]] = []
        # classification 断言沿用 calls 命名；parsed_calls 为同一记录
        self.calls = self.parsed_calls

    def generate_parsed(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_format: type[Any],
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> Any:
        self.parsed_calls.append(
            {
                "system_prompt": system_prompt,
                "user_prompt": user_prompt,
                "temperature": temperature,
                "max_tokens": max_tokens,
                "response_format": response_format,
            }
        )
        if self._outputs:
            item = self._outputs.pop(0)
            if isinstance(item, BaseException):
                raise item
            if isinstance(item, response_format):
                return item
            if isinstance(item, dict):
                return response_format.model_validate(item)
            if isinstance(item, str):
                try:
                    return response_format.model_validate(json.loads(item))
                except (json.JSONDecodeError, ValueError, TypeError) as exc:
                    raise GenerateLlmError(
                        "structured output parse failed",
                        retryable=False,
                        code="parse_error",
                    ) from exc
            raise AssertionError(f"FakeLlm: unsupported output type {type(item)}")
        if self._parsed_outcomes:
            outcome = self._parsed_outcomes.pop(0)
            if isinstance(outcome, BaseException):
                raise outcome
            if isinstance(outcome, response_format):
                return outcome
            return response_format.model_validate(outcome)
        # 默认产出按契约分派：synthesize 用 v7 SkeletonGuide，其余用 v3 GuideJson
        if response_format is SkeletonGuide:
            return valid_skeleton_guide()
        return valid_guide()

    def generate_text(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> str:
        self.text_calls.append(
            {
                "system_prompt": system_prompt,
                "user_prompt": user_prompt,
                "temperature": temperature,
                "max_tokens": max_tokens,
            }
        )
        if not self._text_outcomes:
            return "# 默认写作指导 Markdown"
        outcome = self._text_outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


def _classification_row(
    run: SkeletonAnalysisRun,
    url: str,
    *,
    type_code: str,
    **overrides: Any,
) -> dict:
    """bulk_insert_classifications 行（url 版，统一自 combo_execution / repository）。"""
    row = {
        "run_id": run.id,
        "project_id": run.project_id,
        "tenant_id": run.tenant_id,
        "normalized_domain": url.split("/")[2],
        "site_name": f"站点-{url.split('/')[2]}",
        "url": url,
        "normalized_url": url,
        "url_hash": hashlib.sha256(url.encode("utf-8")).hexdigest(),
        "title": f"title-{url}",
        "article_type_code": type_code,
        "citation_count": 1,
        "ai_platform_counts": {"deepseek": 1},
        "quoted_texts": [f"quote-{url}"],
        "model_name": "frozen-classify",
        "classification_prompt_version": 1,
    }
    row.update(overrides)
    return row


def _classification_row_by_hash(
    *,
    run_id: int,
    project_id: int,
    url_hash: str,
    article_type_code: str | None,
    model_name: str | None = None,
    classification_prompt_version: int = 1,
    url_suffix: str = "x",
) -> dict:
    """bulk_insert_classifications 行（hash 形态，统一自 test_skeleton_repository）。"""
    return {
        "run_id": run_id,
        "project_id": project_id,
        "tenant_id": 9,
        "normalized_domain": "example.com",
        "url": f"https://example.com/{url_suffix}",
        "normalized_url": f"https://example.com/{url_suffix}",
        "url_hash": url_hash,
        "citation_count": 1,
        "article_type_code": article_type_code,
        "model_name": model_name,
        "classification_prompt_version": classification_prompt_version,
    }


def _classification_task_row(
    run: SkeletonAnalysisRun,
    domain: str,
    **overrides: Any,
) -> dict:
    """create_classification_tasks 行（统一自 tasks_repository / repository）。"""
    row = {
        "run_id": run.id,
        "tenant_id": run.tenant_id,
        "kind": "classification",
        "normalized_domain": domain,
        "input_snapshot": {"urls": []},
        "status": "pending",
    }
    row.update(overrides)
    return row


def _combo_row(
    run: SkeletonAnalysisRun,
    domain: str,
    article_type_code: str,
    **overrides: Any,
) -> dict:
    """create_classification_tasks 的 combo 行（统一自 tasks_repository）。"""
    row = {
        "run_id": run.id,
        "tenant_id": run.tenant_id,
        "kind": "combo",
        "normalized_domain": domain,
        "article_type_code": article_type_code,
        "article_type_name": article_type_code,
        "input_snapshot": {"urls": []},
        "status": "pending",
    }
    row.update(overrides)
    return row


def _combo_task_row(
    run: SkeletonAnalysisRun,
    *,
    domain: str,
    type_code: str,
    type_name: str,
    urls: list[str],
    **overrides: Any,
) -> dict:
    """create_classification_tasks 的 combo 行（带 URL 快照；统一自 combo_execution）。"""
    row = {
        "run_id": run.id,
        "tenant_id": run.tenant_id,
        "kind": "combo",
        "normalized_domain": domain,
        "site_name": f"站点-{domain}",
        "article_type_code": type_code,
        "article_type_name": type_name,
        "input_snapshot": {
            "urls": [_snapshot_url(url) for url in urls],
        },
        "status": "pending",
    }
    row.update(overrides)
    return row


def _snapshot_url(url: str) -> dict:
    return {
        "url": url,
        "normalized_url": url,
        "title": f"title-{url}",
        "citation_count": 1,
        "ai_platform_counts": {"deepseek": 1},
        "quoted_texts": [f"quote-{url}"],
    }


@pytest.fixture
def pending_skeleton_run(db):
    """一个 pending 骨架 run（跨文件共享）。"""
    return _seed_run(db)


def _default_source_domain_whitelist() -> list[str]:
    """Stage A 信源白名单默认值（与 config 保持同一事实来源）。"""
    raw = Settings(_env_file=None).GEO_GENERATE_SKELETON_SOURCE_DOMAIN_WHITELIST
    return [item.strip() for item in raw.split(",") if item.strip()]


def _seed_citations(
    db,
    *,
    project_id: int,
    domains: int,
    urls_per_domain: int = 1,
) -> None:
    """写入 Stage A 实际查询的监测引用；domains=0 时不写引用。

    下沉自 test_skeleton_preparation；preparation / manual_trigger_api 共享。
    种子域名取默认信源白名单前 N 个，保证默认配置下 Stage A 能选中。
    """
    if domains <= 0:
        return
    whitelist = _default_source_domain_whitelist()
    if domains > len(whitelist):
        raise ValueError(
            f"种子域名数 {domains} 超过默认白名单 {len(whitelist)} 个，请显式指定白名单"
        )
    ensure_fact_tables(db)
    prompt_set = PromptSet(
        project_id=project_id,
        set_name="skel-prep-cite",
        version_no="v1",
        status="active",
    )
    db.add(prompt_set)
    db.flush()
    prompt = Prompt(
        prompt_set_id=prompt_set.id,
        prompt_code="p-prep",
        prompt_text="骨架初始化引用",
    )
    db.add(prompt)
    db.flush()
    completed_at = now_store() - timedelta(hours=1)
    monitor_run = MonitorRun(
        run_no=f"SKEL-PREP-{project_id}",
        project_id=project_id,
        prompt_set_id=prompt_set.id,
        prompt_set_version="v1",
        collection_source="official",
        platform_codes=["deepseek"],
        status="completed",
        collection_status="completed",
        analysis_status="completed",
        completed_at=completed_at,
        finished_at=completed_at,
        total_tasks=1,
        expected_query_count=1,
        succeeded_tasks=1,
        valid_answer_count=1,
        fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
        normalization_version=CURRENT_NORMALIZATION_VERSION,
        metric_version=CURRENT_METRIC_VERSION,
        # Stage A 只读候选 Run 要求完整性校验通过，缺省为 NULL 会被判非候选。
        fact_integrity_status="passed",
    )
    db.add(monitor_run)
    db.flush()
    obs = Observation(
        id=next_segment_id(),
        project_id=project_id,
        run_id=monitor_run.id,
        prompt_id=prompt.id,
        platform_code="deepseek",
        status="success",
        is_valid=True,
        contains_brand=False,
        normalization_version=CURRENT_NORMALIZATION_VERSION,
        collected_at=completed_at,
    )
    db.add(obs)
    db.flush()
    citation_no = 0
    for domain_i in range(domains):
        domain = whitelist[domain_i]
        for url_i in range(urls_per_domain):
            citation_no += 1
            url = f"https://{domain}/p{url_i}"
            db.add(
                ObservationCitation(
                    id=next_segment_id(),
                    observation_id=obs.id,
                    citation_no=citation_no,
                    title=f"{domain} 标题{url_i}",
                    url=url,
                    domain=domain,
                    normalized_url=url,
                    normalized_domain=domain,
                    site_name=f"站点{domain_i:02d}",
                    quoted_text=f"片段-{domain}-{url_i}",
                    is_citation=True,
                    source_type="web",
                )
            )
    db.commit()


def _seed_quoted_citations(
    db,
    *,
    project_id: int,
    rows: list[tuple[str, str | None]],
    contains_brand: bool = False,
    prompt_code: str = "p-quote",
    run_no: str = "MON-QUOTE",
) -> None:
    """窗口内写入一条观测及其引用；rows 为 (url, quoted_text)。

    供 classification_fetch / classification_execution 的 db_citation 路线造数，
    与 Stage A 引用口径（contains_brand 过滤）保持一致。
    """
    ensure_fact_tables(db)
    prompt_set = PromptSet(
        project_id=project_id,
        set_name=f"skel-{run_no}",
        version_no="v1",
        status="active",
    )
    db.add(prompt_set)
    db.flush()
    prompt = Prompt(
        prompt_set_id=prompt_set.id,
        prompt_code=prompt_code,
        prompt_text="引用正文",
    )
    db.add(prompt)
    db.flush()
    completed_at = datetime(2026, 7, 20, 12, 0, 0)
    monitor_run = MonitorRun(
        run_no=run_no,
        project_id=project_id,
        prompt_set_id=prompt_set.id,
        prompt_set_version="v1",
        collection_source="official",
        platform_codes=["deepseek"],
        status="completed",
        collection_status="completed",
        analysis_status="completed",
        completed_at=completed_at,
        finished_at=completed_at,
        total_tasks=1,
        expected_query_count=1,
        succeeded_tasks=1,
        valid_answer_count=1,
        fact_schema_version=CURRENT_FACT_SCHEMA_VERSION,
        normalization_version=CURRENT_NORMALIZATION_VERSION,
        metric_version=CURRENT_METRIC_VERSION,
        fact_integrity_status="passed",
    )
    db.add(monitor_run)
    db.flush()
    obs = Observation(
        id=next_segment_id(),
        project_id=project_id,
        run_id=monitor_run.id,
        prompt_id=prompt.id,
        platform_code="deepseek",
        status="success",
        is_valid=True,
        contains_brand=contains_brand,
        normalization_version=CURRENT_NORMALIZATION_VERSION,
        collected_at=completed_at,
    )
    db.add(obs)
    db.flush()
    for index, (url, text) in enumerate(rows, start=1):
        domain = url.split("/")[2]
        db.add(
            ObservationCitation(
                id=next_segment_id(),
                observation_id=obs.id,
                citation_no=index,
                title=f"t{index}",
                url=url,
                domain=domain,
                normalized_url=url,
                normalized_domain=domain,
                site_name="站点",
                quoted_text=text,
                is_citation=True,
                source_type="web",
            )
        )
    db.commit()
