"""报告存储与生命周期测试。

历史本地报告存储原语（write/read/delete）继续覆盖；OSS-only 生成管线见
``test_report_generation_oss.py``。
"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from app.geo_monitoring.agents.llm import (
    AgentLLMError,
    AgentLLMErrorCategory,
    AgentLLMResult,
)
from app.geo_monitoring.reports import storage as storage_module
from app.geo_monitoring.reports.report_source_optimization import (
    ReportSourceOptimizationError,
    ReportSourceOptimizationValidationError,
)
from app.geo_monitoring.reports.storage import (
    GeoReport,
    PathTraversalError,
    purge_expired_reports,
    write_report_file,
)
from tests.geo_monitoring.reports.conftest import _insert_report


def test_relative_path_uses_project_run_report_pattern(report_storage):
    path = report_storage.build_relative_path(project_id=7, run_id=42, report_id=99, ext="md")
    assert path == "7/42/99.md"


def test_relative_path_supports_pdf_extension(report_storage):
    path = report_storage.build_relative_path(project_id=7, run_id=42, report_id=99, ext="pdf")
    assert path == "7/42/99.pdf"


def test_resolve_path_rejects_traversal(report_storage):
    with pytest.raises(PathTraversalError):
        report_storage.resolve_path("../../etc/passwd")


def test_resolve_path_rejects_absolute_like(report_storage):
    with pytest.raises(PathTraversalError):
        report_storage.resolve_path("/etc/passwd")


def test_write_atomic_rename_and_checksum(report_storage):
    relative = report_storage.build_relative_path(
        project_id=1, run_id=2, report_id=3, ext="md"
    )
    payload = b"# hello report\n"
    file_size, checksum = write_report_file(report_storage, relative, payload)

    assert file_size == len(payload)
    assert len(checksum) == 64
    assert report_storage.read_bytes(relative) == payload
    assert not report_storage.resolve_path(f"{relative}.tmp").exists()


def test_write_report_file_permission_error_names_storage_dir(report_storage, monkeypatch):
    """写盘权限不足时，write_report_file 抛出包含 REPORT_STORAGE_DIR 与根目录的可读 PermissionError。

    Windows 下真实只读目录权限不稳定，按 AGENTS.md 建议 monkeypatch ``Path.write_bytes``
    抛 PermissionError，验证异常信息逻辑（不吞异常、原子写入逻辑保持不变）。
    """
    from pathlib import Path

    def deny_write_bytes(self, _data):
        raise PermissionError(13, "Permission denied", str(self))

    monkeypatch.setattr(Path, "write_bytes", deny_write_bytes)

    relative = report_storage.build_relative_path(
        project_id=1, run_id=2, report_id=3, ext="pdf"
    )
    with pytest.raises(PermissionError) as exc_info:
        write_report_file(report_storage, relative, b"%PDF-1.4 fake")

    message = str(exc_info.value)
    assert "REPORT_STORAGE_DIR" in message
    assert str(report_storage.root) in message
    # 不应残留临时文件（原子写入的 finally 清理仍生效）
    assert not any(p.suffix == ".tmp" for p in report_storage.root.rglob("*.tmp"))


def test_purge_expired_reports_skips_retained(session_factory, report_storage, tmp_path):
    old_time = datetime.now(timezone.utc) - timedelta(days=120)
    with session_factory() as db:
        expired = _insert_report(
            db,
            project_id=1,
            run_id=10,
            report_id=1,
            created_at=old_time,
        )
        retained = _insert_report(
            db,
            project_id=1,
            run_id=10,
            report_id=2,
            fmt="html",
            relative_storage_path="1/10/2.html",
            created_at=old_time,
            retained=True,
        )
        write_report_file(report_storage, expired.relative_storage_path, b"old")
        write_report_file(report_storage, retained.relative_storage_path, b"keep")

    with session_factory() as db:
        removed = purge_expired_reports(
            db,
            report_storage,
            retention_days=90,
            now=datetime.now(timezone.utc),
        )
        assert removed == 1
        assert db.get(GeoReport, expired.id).is_deleted is True
        assert db.get(GeoReport, retained.id).is_deleted is False
        assert report_storage.read_bytes(retained.relative_storage_path) == b"keep"
        assert not report_storage.resolve_path(expired.relative_storage_path).exists()


# ---------- 报告 LLM 分项调用、检查点恢复与客户端显式关闭 ----------
# 回归：worker-report 曾出现 openai SDK 的 AsyncHttpxClientWrapper.__del__ 在
# GC 时把 aclose() 排成未回收任务，报 "Task exception was never retrieved /
# Event loop is closed"。修复要求 LLM 调用结束后在同一事件循环内显式关闭
# AsyncOpenAI 客户端，__del__ 不再创建任务。


def _source_optimization_context(*, source_keys: list[str] | None = None) -> dict:
    keys = source_keys or ["travel.example"]
    return {
        "report_meta": {},
        "data_scope": {},
        "overview": {},
        "periodic_comparison": {},
        "trend_series": {},
        "platform_snapshots": {
            "platforms": [
                {"platform_code": "qwen", "platform_name": "通义千问"},
                {"platform_code": "deepseek", "platform_name": "DeepSeek"},
            ],
        },
        "competitor_board": {},
        "work_citation_tracking": {
            "source_stats": [
                {
                    "source_key": key,
                    "source_name": "站点",
                    "source_type": "news_media",
                    "source_type_name": "新闻/行业媒体",
                    "platform_codes": ["qwen"],
                }
                for key in keys
            ],
        },
    }


def _issue_output_for(source_key: str) -> dict:
    return {
        "problem": f"{source_key} 当前引用集中且覆盖不足，需要补齐内容",
        "how_to_optimize": f"建议在 {source_key} 发布专题文章并补充问答内容",
        "article_plan": [f"在 {source_key} 发布目的地攻略", f"在 {source_key} 发布实用问答"],
        "expected_platforms": ["qwen"],
        "recommendation": (
            f"建议优先补齐 {source_key} 高频问题对应内容以提升引用覆盖"
        ),
    }


def _plan_output_for(source_keys: list[str]) -> dict:
    return {
        "overall_analysis": "基于第 1、2 章事实的总体判断",
        "issue_plan": [
            {"source_key": key, "priority": "P0" if index == 0 else "P1"}
            for index, key in enumerate(source_keys)
        ],
    }


class _RecordingCloseClient:
    """按 template_key 派发 plan / issue 的 Fake LLM；记录请求与关闭。"""

    def __init__(
        self,
        closed: list[bool],
        *,
        source_keys: list[str] | None = None,
        fail_issue_key: str | None = None,
        raises_on_issue_key: str | None = None,
    ) -> None:
        self.closed = closed
        self.source_keys = source_keys or ["travel.example"]
        self.fail_issue_key = fail_issue_key
        self.raises_on_issue_key = raises_on_issue_key
        self.requests = []

    async def generate_structured(self, request):
        from app.geo_monitoring.agents.schemas import (
            ReportSourceOptimizationIssueOutput,
            ReportSourceOptimizationPlanOutput,
        )

        self.requests.append(request)
        if request.template_key == "report_source_optimization_plan":
            parsed = ReportSourceOptimizationPlanOutput.model_validate(
                _plan_output_for(self.source_keys)
            )
        else:
            source_key = json.loads(
                request.variables["source_candidate_json"]
            )["source_key"]
            if self.fail_issue_key == source_key:
                # 校验失败：问题不点名信源
                issue = _issue_output_for(source_key)
                issue["problem"] = "当前引用集中且覆盖不足，需要补齐内容"
                parsed = ReportSourceOptimizationIssueOutput.model_validate(issue)
            elif self.raises_on_issue_key == source_key:
                raise AgentLLMError(
                    "issue provider down", category=AgentLLMErrorCategory.PROVIDER
                )
            else:
                parsed = ReportSourceOptimizationIssueOutput.model_validate(
                    _issue_output_for(source_key)
                )
        return AgentLLMResult(
            parsed=parsed,
            prompt_version="2.0.0",
            input_metadata={},
            model="fake-model",
            prompt_tokens=None,
            completion_tokens=None,
            raw_text="{}",
        )

    async def aclose(self) -> None:
        self.closed.append(True)


def _v2_checkpoint(
    *,
    status: str,
    source_keys: list[str],
    issues: list[dict] | None = None,
) -> dict:
    return {
        "schema_version": "2.0",
        "status": status,
        "overall_analysis": "基于第 1、2 章事实的总体判断",
        "issue_plan": [
            {"source_key": key, "priority": "P0" if index == 0 else "P1"}
            for index, key in enumerate(source_keys)
        ],
        "issues": issues or [],
    }


def test_ensure_competitive_report_llm_result_calls_plan_once_and_each_issue_once(
    session_factory, monkeypatch
):
    closed: list[bool] = []
    client = _RecordingCloseClient(
        closed, source_keys=["travel.example", "news.example"]
    )
    monkeypatch.setattr(storage_module, "_resolve_report_llm_client", lambda: client)
    with session_factory() as db:
        report = _insert_report(
            db,
            project_id=1,
            report_type="weekly",
            fmt="pdf",
            period_start=datetime(2026, 8, 1),
            period_end=datetime(2026, 8, 31),
        )
        storage_module._ensure_competitive_report_llm_result(
            db,
            report,
            context=_source_optimization_context(
                source_keys=["travel.example", "news.example"]
            ),
        )
        result = report.report_llm_result_json
        assert result["schema_version"] == "2.0"
        assert result["status"] == "complete"
        assert [item["source_key"] for item in result["issues"]] == [
            "travel.example",
            "news.example",
        ]
    # 调用顺序：一次规划 + 每问题一次 detail
    assert [r.template_key for r in client.requests] == [
        "report_source_optimization_plan",
        "report_source_optimization_issue",
        "report_source_optimization_issue",
    ]
    assert closed == [True]


def test_ensure_competitive_report_llm_result_resumes_checkpoint_without_replanning(
    session_factory, monkeypatch
):
    """检查点已含第一个问题：重试不重跑 planner，只补缺失问题。"""
    closed: list[bool] = []
    client = _RecordingCloseClient(
        closed, source_keys=["travel.example", "news.example"]
    )
    monkeypatch.setattr(storage_module, "_resolve_report_llm_client", lambda: client)
    with session_factory() as db:
        report = _insert_report(
            db,
            project_id=1,
            report_type="weekly",
            fmt="pdf",
            period_start=datetime(2026, 8, 1),
            period_end=datetime(2026, 8, 31),
        )
        report.report_llm_input_snapshot = {
            "schema_version": "2.0",
            "report": {"report_id": 1},
            "chapter1_metrics": {
                "platform_snapshots": [
                    {"platform_code": "qwen", "platform_name": "通义千问"},
                ],
            },
            "chapter2_work_citations": {},
            "source_candidates": [
                {
                    "source_key": "travel.example",
                    "source_name": "旅行站",
                    "platform_codes": ["qwen"],
                },
                {
                    "source_key": "news.example",
                    "source_name": "资讯站",
                    "platform_codes": ["qwen"],
                },
            ],
        }
        report.report_llm_input_hash = "a" * 64
        report.report_llm_schema_version = "2.0"
        report.report_llm_result_json = _v2_checkpoint(
            status="in_progress",
            source_keys=["travel.example", "news.example"],
            issues=[{"source_key": "travel.example", "priority": "P0", **_issue_output_for("travel.example")}],
        )
        db.commit()
        storage_module._ensure_competitive_report_llm_result(db, report)
        result = report.report_llm_result_json
        assert result["status"] == "complete"
        assert [item["source_key"] for item in result["issues"]] == [
            "travel.example",
            "news.example",
        ]
    assert [r.template_key for r in client.requests] == [
        "report_source_optimization_issue"
    ]
    assert closed == [True]


def test_ensure_competitive_report_llm_result_issue_failure_keeps_checkpoint(
    session_factory, monkeypatch
):
    """第二个问题校验失败：第一个问题仍保存在检查点中，异常上抛。"""
    client = _RecordingCloseClient(
        ["closed"],
        source_keys=["travel.example", "news.example"],
        fail_issue_key="news.example",
    )
    monkeypatch.setattr(storage_module, "_resolve_report_llm_client", lambda: client)
    with session_factory() as db:
        report = _insert_report(
            db,
            project_id=1,
            report_type="weekly",
            fmt="pdf",
            period_start=datetime(2026, 8, 1),
            period_end=datetime(2026, 8, 31),
        )
        report.report_llm_input_snapshot = {
            "schema_version": "2.0",
            "report": {"report_id": 1},
            "chapter1_metrics": {
                "platform_snapshots": [
                    {"platform_code": "qwen", "platform_name": "通义千问"},
                ],
            },
            "chapter2_work_citations": {},
            "source_candidates": [
                {
                    "source_key": "travel.example",
                    "source_name": "旅行站",
                    "platform_codes": ["qwen"],
                },
                {
                    "source_key": "news.example",
                    "source_name": "资讯站",
                    "platform_codes": ["qwen"],
                },
            ],
        }
        report.report_llm_input_hash = "a" * 64
        report.report_llm_schema_version = "2.0"
        report.report_llm_result_json = _v2_checkpoint(
            status="in_progress",
            source_keys=["travel.example", "news.example"],
            issues=[],
        )
        db.commit()
        with pytest.raises(ReportSourceOptimizationValidationError):
            storage_module._ensure_competitive_report_llm_result(db, report)
        result = report.report_llm_result_json
        assert result["status"] == "in_progress"
        # 第一个问题已校验并保存，第二个问题未保存
        assert [item["source_key"] for item in result["issues"]] == [
            "travel.example"
        ]


class _SourceReferenceRetryClient(_RecordingCloseClient):
    """第二个信源首次漏写指向，可选择修正成功或持续失败。"""

    def __init__(self, *, recover: bool):
        super().__init__([], source_keys=["travel.example", "news.example"])
        self.recover = recover
        self.issue_attempts = 0

    async def generate_structured(self, request):
        result = await super().generate_structured(request)
        if request.template_key == "report_source_optimization_issue":
            key = json.loads(request.variables["issue_plan_json"])["source_key"]
            if key == "news.example":
                self.issue_attempts += 1
                if self.issue_attempts == 1 or not self.recover:
                    output = result.parsed.model_dump(mode="json")
                    output["how_to_optimize"] = "建议补充新闻专题与高频问题内容，完善发布结构"
                    result = replace(
                        result,
                        parsed=type(result.parsed).model_validate(output),
                        raw_text=json.dumps(output, ensure_ascii=False),
                    )
        return result


def test_source_reference_retry_completes_report_checkpoint(session_factory, monkeypatch):
    client = _SourceReferenceRetryClient(recover=True)
    monkeypatch.setattr(storage_module, "_resolve_report_llm_client", lambda: client)
    with session_factory() as db:
        report = _insert_report(
            db, project_id=1, report_type="weekly", fmt="html",
            period_start=datetime(2026, 8, 3), period_end=datetime(2026, 8, 10),
        )
        storage_module._ensure_competitive_report_llm_result(
            db, report, _source_optimization_context(source_keys=client.source_keys)
        )
        report_id = report.id
    with session_factory() as db:
        result = db.get(GeoReport, report_id).report_llm_result_json
        assert result["status"] == "complete"
        assert [issue["source_key"] for issue in result["issues"]] == ["travel.example", "news.example"]
        assert "news.example" in result["issues"][1]["how_to_optimize"]
    assert len(client.requests) == 4  # planner + 第一个问题 + 第二个问题及一次修正
    assert client.closed == [True]


def test_source_reference_failure_audit_and_checkpoint_resume(session_factory, monkeypatch):
    from sqlalchemy import select
    from app.core.llm_failure_log import DbLLMFailureSink
    from app.geo_monitoring.reports import report_source_optimization as optimization_module
    from app.models.llm_call_log import LLMCallLog

    client = _SourceReferenceRetryClient(recover=False)
    monkeypatch.setattr(storage_module, "_resolve_report_llm_client", lambda: client)
    monkeypatch.setattr(
        optimization_module,
        "build_llm_failure_sink",
        lambda: DbLLMFailureSink(session_factory, max_chars=0, secrets=()),
        raising=False,
    )
    with session_factory() as db:
        report = _insert_report(
            db, project_id=1, report_type="weekly", fmt="html",
            period_start=datetime(2026, 8, 3), period_end=datetime(2026, 8, 10),
        )
        report_id = report.id
        with pytest.raises(ReportSourceOptimizationValidationError, match="how_to_optimize"):
            storage_module._ensure_competitive_report_llm_result(
                db, report, _source_optimization_context(source_keys=client.source_keys)
            )
    with session_factory() as db:
        report = db.get(GeoReport, report_id)
        checkpoint = report.report_llm_result_json
        assert checkpoint["status"] == "in_progress"
        assert [issue["source_key"] for issue in checkpoint["issues"]] == ["travel.example"]
        log = db.execute(select(LLMCallLog)).scalar_one()
        assert log.biz_id == str(report_id)
        assert log.failure_stage == "parse"
        assert log.error_category == "validation"
        assert log.request_id == client.requests[-1].request_id
        assert "news.example" in log.rendered_prompt
        assert "news.example" not in json.loads(log.raw_response)["how_to_optimize"]
        db.commit()  # 读检查点事务结束后，下一轮才发起 LLM
        resumed = _RecordingCloseClient([], source_keys=client.source_keys)
        monkeypatch.setattr(storage_module, "_resolve_report_llm_client", lambda: resumed)
        storage_module._ensure_competitive_report_llm_result(db, report)
        assert report.report_llm_result_json["status"] == "complete"
        assert report.report_llm_result_json["issues"][0] == checkpoint["issues"][0]
    assert len(client.requests) == 4
    assert len(resumed.requests) == 1
    assert json.loads(resumed.requests[0].variables["issue_plan_json"])["source_key"] == "news.example"
    assert client.closed == [True]
    assert resumed.closed == [True]


class _PlatformRetryClient:
    """缺失问题首次返回平台名称（非法），一次定向修正后才返回完整 code。"""

    def __init__(self, closed: list[bool], *, source_keys: list[str]) -> None:
        self.closed = closed
        self.source_keys = source_keys
        self.requests = []
        self.attempts: dict[str, int] = {}

    async def generate_structured(self, request):
        from app.geo_monitoring.agents.schemas import (
            ReportSourceOptimizationIssueOutput,
            ReportSourceOptimizationPlanOutput,
        )

        self.requests.append(request)
        if request.template_key == "report_source_optimization_plan":
            parsed = ReportSourceOptimizationPlanOutput.model_validate(
                _plan_output_for(self.source_keys)
            )
        else:
            source_key = json.loads(request.variables["source_candidate_json"])[
                "source_key"
            ]
            self.attempts[source_key] = self.attempts.get(source_key, 0) + 1
            issue = _issue_output_for(source_key)
            issue["expected_platforms"] = (
                ["豆包移动端"]
                if self.attempts[source_key] == 1
                else ["molizhishu_doubao_mobile"]
            )
            parsed = ReportSourceOptimizationIssueOutput.model_validate(issue)
        return AgentLLMResult(
            parsed=parsed,
            prompt_version="2.1.0",
            input_metadata={},
            model="fake-model",
            prompt_tokens=None,
            completion_tokens=None,
            raw_text="{}",
        )

    async def aclose(self) -> None:
        self.closed.append(True)


def test_ensure_competitive_report_llm_result_platform_retry_resumes_missing_issue_only(
    session_factory, monkeypatch
):
    """检查点已有前序 issue：只补缺失问题；首次平台名非法 → 一次修正后完成。"""
    closed: list[bool] = []
    client = _PlatformRetryClient(
        closed, source_keys=["travel.example", "news.example"]
    )
    monkeypatch.setattr(storage_module, "_resolve_report_llm_client", lambda: client)
    with session_factory() as db:
        report = _insert_report(
            db,
            project_id=1,
            report_type="weekly",
            fmt="pdf",
            period_start=datetime(2026, 8, 1),
            period_end=datetime(2026, 8, 31),
        )
        report.report_llm_input_snapshot = {
            "schema_version": "2.0",
            "report": {"report_id": 1},
            "chapter1_metrics": {
                "platform_snapshots": [
                    {
                        "platform_code": "molizhishu_doubao_mobile",
                        "platform_name": "豆包移动端",
                    },
                    {
                        "platform_code": "molizhishu_deepseek_mobile",
                        "platform_name": "DeepSeek移动端",
                    },
                ],
            },
            "chapter2_work_citations": {},
            "source_candidates": [
                {
                    "source_key": "travel.example",
                    "source_name": "旅行站",
                    "platform_codes": [],
                },
                {
                    "source_key": "news.example",
                    "source_name": "资讯站",
                    "platform_codes": [],
                },
            ],
        }
        report.report_llm_input_hash = "a" * 64
        report.report_llm_schema_version = "2.0"
        saved_issue = {
            "source_key": "travel.example",
            "priority": "P0",
            **_issue_output_for("travel.example"),
            "expected_platforms": ["molizhishu_deepseek_mobile"],
        }
        report.report_llm_result_json = _v2_checkpoint(
            status="in_progress",
            source_keys=["travel.example", "news.example"],
            issues=[saved_issue],
        )
        db.commit()
        storage_module._ensure_competitive_report_llm_result(db, report)
        result = report.report_llm_result_json
        assert result["status"] == "complete"
        assert [item["source_key"] for item in result["issues"]] == [
            "travel.example",
            "news.example",
        ]
        # 已保存问题原样复用（不重复调用），缺失问题修正后写入完整 code
        assert result["issues"][0]["expected_platforms"] == [
            "molizhishu_deepseek_mobile"
        ]
        assert result["issues"][1]["expected_platforms"] == [
            "molizhishu_doubao_mobile"
        ]
    # planner 不重跑；已保存 issue 不重调；缺失 issue 首次 + 一次定向修正
    assert [r.template_key for r in client.requests] == [
        "report_source_optimization_issue",
        "report_source_optimization_issue",
    ]
    assert client.attempts == {"news.example": 2}
    assert closed == [True]


def test_ensure_competitive_report_llm_result_platform_failure_keeps_prior_issue(
    session_factory, monkeypatch
):
    """平台字段两次非法：有界修正后 fail-closed，失败 issue 不写入检查点。"""
    closed: list[bool] = []

    class _AlwaysIllegalPlatformClient:
        def __init__(self) -> None:
            self.requests = []

        async def generate_structured(self, request):
            from app.geo_monitoring.agents.schemas import (
                ReportSourceOptimizationIssueOutput,
                ReportSourceOptimizationPlanOutput,
            )

            self.requests.append(request)
            if request.template_key == "report_source_optimization_plan":
                parsed = ReportSourceOptimizationPlanOutput.model_validate(
                    _plan_output_for(["travel.example", "news.example"])
                )
            else:
                source_key = json.loads(request.variables["source_candidate_json"])[
                    "source_key"
                ]
                issue = _issue_output_for(source_key)
                issue["expected_platforms"] = ["DeepSeek移动端"]
                parsed = ReportSourceOptimizationIssueOutput.model_validate(issue)
            return AgentLLMResult(
                parsed=parsed,
                prompt_version="2.1.0",
                input_metadata={},
                model="fake-model",
                prompt_tokens=None,
                completion_tokens=None,
                raw_text="{}",
            )

        async def aclose(self) -> None:
            closed.append(True)

    client = _AlwaysIllegalPlatformClient()
    monkeypatch.setattr(storage_module, "_resolve_report_llm_client", lambda: client)
    with session_factory() as db:
        report = _insert_report(
            db,
            project_id=1,
            report_type="weekly",
            fmt="pdf",
            period_start=datetime(2026, 8, 1),
            period_end=datetime(2026, 8, 31),
        )
        report.report_llm_input_snapshot = {
            "schema_version": "2.0",
            "report": {"report_id": 1},
            "chapter1_metrics": {
                "platform_snapshots": [
                    {
                        "platform_code": "molizhishu_deepseek_mobile",
                        "platform_name": "DeepSeek移动端",
                    },
                ],
            },
            "chapter2_work_citations": {},
            "source_candidates": [
                {
                    "source_key": "travel.example",
                    "source_name": "旅行站",
                    "platform_codes": [],
                },
                {
                    "source_key": "news.example",
                    "source_name": "资讯站",
                    "platform_codes": [],
                },
            ],
        }
        report.report_llm_input_hash = "a" * 64
        report.report_llm_schema_version = "2.0"
        report.report_llm_result_json = _v2_checkpoint(
            status="in_progress",
            source_keys=["travel.example", "news.example"],
            issues=[],
        )
        db.commit()
        with pytest.raises(ReportSourceOptimizationValidationError) as exc_info:
            storage_module._ensure_competitive_report_llm_result(db, report)
        assert "平台" in str(exc_info.value)
        assert "DeepSeek移动端" not in str(exc_info.value)
        result = report.report_llm_result_json
        assert result["status"] == "in_progress"
        # 两次非法的 issue 不进入检查点；有界：首次 + 一次修正
        assert result["issues"] == []
    # 检查点已有规划：不重跑 planner；失败问题有界（首次 + 一次修正）
    assert [r.template_key for r in client.requests] == [
        "report_source_optimization_issue",
        "report_source_optimization_issue",
    ]
    assert client.requests[0].variables["platform_retry_instruction"] == ""
    assert "平台" in client.requests[1].variables["platform_retry_instruction"]
    assert closed == [True]


def test_ensure_competitive_report_llm_result_complete_skips_client(
    session_factory, monkeypatch
):
    """检查点已完整：不解析 LLM 客户端、不调用 LLM。"""
    monkeypatch.setattr(
        storage_module,
        "_resolve_report_llm_client",
        lambda: (_ for _ in ()).throw(AssertionError("完整检查点不得创建 LLM 客户端")),
    )
    with session_factory() as db:
        report = _insert_report(
            db,
            project_id=1,
            report_type="weekly",
            fmt="pdf",
            period_start=datetime(2026, 8, 1),
            period_end=datetime(2026, 8, 31),
        )
        report.report_llm_input_snapshot = {
            "source_candidates": [
                {"source_key": "travel.example", "platform_codes": ["qwen"]},
            ],
        }
        report.report_llm_input_hash = "a" * 64
        report.report_llm_schema_version = "2.0"
        report.report_llm_result_json = _v2_checkpoint(
            status="complete",
            source_keys=["travel.example"],
            issues=[{"source_key": "travel.example", "priority": "P0", **_issue_output_for("travel.example")}],
        )
        db.commit()
        storage_module._ensure_competitive_report_llm_result(db, report)
        assert report.report_llm_result_json["status"] == "complete"


def test_ensure_competitive_report_llm_result_keeps_legacy_v1_result(
    session_factory, monkeypatch
):
    """历史 Schema 1.0 结果：只读复用，不调用 LLM、不改写。"""
    monkeypatch.setattr(
        storage_module,
        "_resolve_report_llm_client",
        lambda: (_ for _ in ()).throw(AssertionError("v1 结果不得创建 LLM 客户端")),
    )
    with session_factory() as db:
        report = _insert_report(
            db,
            project_id=1,
            report_type="weekly",
            fmt="pdf",
            period_start=datetime(2026, 8, 1),
            period_end=datetime(2026, 8, 31),
        )
        report.report_llm_input_snapshot = {
            "source_candidates": [
                {"source_key": "travel.example", "platform_codes": ["qwen"]},
            ],
        }
        report.report_llm_input_hash = "a" * 64
        report.report_llm_schema_version = "1.0"
        report.report_llm_result_json = {
            "overall_analysis": "历史总体分析",
            "priority_rows": [],
            "source_strategies": [],
        }
        db.commit()
        storage_module._ensure_competitive_report_llm_result(db, report)
        assert report.report_llm_result_json["overall_analysis"] == "历史总体分析"


def test_ensure_competitive_report_llm_result_closes_client_after_generation(
    session_factory, monkeypatch
):
    closed: list[bool] = []
    client = _RecordingCloseClient(closed, source_keys=["travel.example"])
    monkeypatch.setattr(storage_module, "_resolve_report_llm_client", lambda: client)
    with session_factory() as db:
        report = _insert_report(
            db,
            project_id=1,
            report_type="weekly",
            fmt="pdf",
            period_start=datetime(2026, 8, 1),
            period_end=datetime(2026, 8, 31),
        )
        storage_module._ensure_competitive_report_llm_result(
            db, report, context=_source_optimization_context()
        )
        assert report.report_llm_result_json is not None
        assert report.report_llm_result_json["status"] == "complete"
    assert closed == [True]


def test_ensure_competitive_report_llm_result_closes_client_on_llm_failure(
    session_factory, monkeypatch
):
    closed: list[bool] = []

    class _FailingCloseClient:
        async def generate_structured(self, request):
            raise AgentLLMError(
                "provider down", category=AgentLLMErrorCategory.PROVIDER
            )

        async def aclose(self) -> None:
            closed.append(True)

    monkeypatch.setattr(
        storage_module,
        "_resolve_report_llm_client",
        lambda: _FailingCloseClient(),
    )
    with session_factory() as db:
        report = _insert_report(
            db,
            project_id=1,
            report_type="weekly",
            fmt="pdf",
            period_start=datetime(2026, 8, 1),
            period_end=datetime(2026, 8, 31),
        )
        with pytest.raises(ReportSourceOptimizationError):
            storage_module._ensure_competitive_report_llm_result(
                db, report, context=_source_optimization_context()
            )
    assert closed == [True]
