"""信源域名骨架探查脚本的只读范围契约。"""

from __future__ import annotations

import importlib.util
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest


_SCRIPT_PATH = (
    Path(__file__).resolve().parents[3]
    / "scripts"
    / "geo_generate"
    / "skeleton_pipeline_probe.py"
)
_SPEC = importlib.util.spec_from_file_location("skeleton_pipeline_probe", _SCRIPT_PATH)
assert _SPEC is not None and _SPEC.loader is not None
probe = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = probe
_SPEC.loader.exec_module(probe)


def test_domain_is_normalized_and_stage_a_uses_all_project_platforms(
    monkeypatch,
) -> None:
    calls: dict[str, object] = {}

    scope = SimpleNamespace(
        platform_codes=("deepseek", "doubao"),
        eligible=SimpleNamespace(run_ids=(11, 12)),
    )
    fact = SimpleNamespace(
        normalized_url="https://example.com/guide",
        title="示例攻略",
        site_name="示例站",
        platform_code="deepseek",
        quoted_text="引用片段",
    )

    def fake_resolve(db, project_id, **kwargs):
        calls["project_id"] = project_id
        calls["platform_codes"] = kwargs["platform_codes"]
        return object(), scope, {"scope": "test"}

    monkeypatch.setattr(probe, "resolve_source_url_observation_scope", fake_resolve)
    monkeypatch.setattr(
        probe,
        "iter_source_citation_url_facts",
        lambda db, resolved_scope, **kwargs: [fact],
    )

    args = probe.parse_args(["--project-id", "7", "--domain", "WWW.Example.com"])
    probe._validate_args(args)
    group, summary = probe._stage_a(
        object(),
        project_id=args.project_id,
        domain=args.domain,
        window_start=datetime(2026, 8, 1, tzinfo=timezone.utc),
        window_end=datetime(2026, 8, 2, tzinfo=timezone.utc),
        max_urls=10,
    )

    assert args.domain == "example.com"
    assert calls == {"project_id": 7, "platform_codes": None}
    assert group.normalized_domain == "example.com"
    assert group.urls[0].ai_platform_counts == {"deepseek": 1}
    assert summary["platform_selection"] == "all_project_platforms"


def test_platform_code_is_not_a_supported_script_argument() -> None:
    with pytest.raises(SystemExit):
        probe.parse_args(
            [
                "--project-id",
                "7",
                "--domain",
                "example.com",
                "--platform-code",
                "deepseek",
            ]
        )


def test_stage_defaults_to_a_and_accepts_only_cumulative_stages() -> None:
    base = ["--project-id", "7", "--domain", "example.com"]

    assert probe.parse_args(base).stage == "A"
    assert probe.parse_args([*base, "--stage", "AB"]).stage == "AB"
    assert probe.parse_args([*base, "--stage", "ABC"]).stage == "ABC"

    with pytest.raises(SystemExit):
        probe.parse_args([*base, "--stage", "B"])


def test_invalid_database_configuration_returns_exit_code_two(monkeypatch) -> None:
    monkeypatch.setattr(
        probe,
        "_create_engine",
        lambda *_args, **_kwargs: pytest.fail("配置错误不应初始化数据库引擎"),
    )

    exit_code = probe.main(
        [
            "--project-id",
            "7",
            "--domain",
            "example.com",
            "--db",
            probe._DEFAULT_DB_URL,
        ]
    )

    assert exit_code == 2


def test_stage_a_stops_before_stage_b_and_writes_stage_summary(
    monkeypatch, tmp_path: Path
) -> None:
    class FakeEngine:
        def dispose(self):
            pass

    class FakeSession:
        def __enter__(self):
            return object()

        def __exit__(self, *exc_info):
            return False

    group = probe.SourceGroup(
        normalized_domain="example.com",
        site_name="示例站",
        citation_count=1,
        urls=[
            probe.CitedUrl(
                url="https://example.com/guide",
                normalized_url="https://example.com/guide",
                title="示例攻略",
                citation_count=1,
                ai_platform_counts={"deepseek": 1},
                quoted_texts=["引用片段"],
            )
        ],
    )
    stage_a = {
        "fact_count": 1,
        "unique_url_count": 1,
        "selected_url_count": 1,
        "site_name": "示例站",
        "platform_selection": "all_project_platforms",
        "resolved_platform_codes": None,
        "eligible_run_ids": [11],
        "data_scope": {"scope": "test"},
    }

    monkeypatch.setattr(probe, "_create_engine", lambda db_url: FakeEngine())
    monkeypatch.setattr(probe, "sessionmaker", lambda **kwargs: lambda: FakeSession())
    monkeypatch.setattr(
        probe,
        "now_store",
        lambda: datetime(2026, 8, 25, 12, tzinfo=timezone.utc),
    )
    monkeypatch.setattr(probe, "_stage_a", lambda *args, **kwargs: (group, stage_a))
    monkeypatch.setattr(
        probe,
        "_lookup_cached_stage_b",
        lambda *args, **kwargs: pytest.fail("Stage A 不应进入 Stage B"),
    )

    exit_code = probe.main(
        [
            "--project-id",
            "7",
            "--domain",
            "example.com",
            "--stage",
            "A",
            "--out",
            str(tmp_path),
        ]
    )

    assert exit_code == 0
    summary = json.loads((tmp_path / "summary.json").read_text(encoding="utf-8"))
    assert summary["stage"] == "A"
    assert (tmp_path / "stage_a" / "summary.json").exists()


def _pipeline_result() -> object:
    cited = probe.CitedUrl(
        url="https://example.com/guide",
        normalized_url="https://example.com/guide",
        title="示例攻略",
        citation_count=2,
        ai_platform_counts={"deepseek": 2},
        quoted_texts=["引用片段"],
    )
    return probe._ProbeUrl(
        cited=cited,
        body="# 正文",
        fetch_status="succeeded",
        fetch_method="cache",
        article_type_code="form_howto",
        article_subtype_code="general",
        model_name="cached-model",
        reused=True,
    )


def _patch_pipeline_stage_a(monkeypatch, result: object) -> list[object]:
    class FakeEngine:
        def dispose(self):
            pass

    class FakeSession:
        def __enter__(self):
            return object()

        def __exit__(self, *exc_info):
            return False

    group = probe.SourceGroup(
        normalized_domain="example.com",
        site_name="示例站",
        citation_count=2,
        urls=[result.cited],
    )
    stage_a = {
        "fact_count": 1,
        "unique_url_count": 1,
        "selected_url_count": 1,
        "site_name": "示例站",
        "platform_selection": "all_project_platforms",
        "resolved_platform_codes": None,
        "eligible_run_ids": [11],
        "data_scope": {"scope": "test"},
    }
    monkeypatch.setattr(probe, "_create_engine", lambda db_url: FakeEngine())
    monkeypatch.setattr(probe, "sessionmaker", lambda **kwargs: lambda: FakeSession())
    monkeypatch.setattr(
        probe,
        "now_store",
        lambda: datetime(2026, 8, 25, 12, tzinfo=timezone.utc),
    )
    monkeypatch.setattr(probe, "_stage_a", lambda *args, **kwargs: (group, stage_a))
    stage_b_results = [result]
    monkeypatch.setattr(
        probe,
        "_lookup_cached_stage_b",
        lambda *args, **kwargs: (stage_b_results, [], {"double_hits": 1}),
    )
    return stage_b_results


def test_stage_ab_writes_stage_b_outputs_without_stage_c(
    monkeypatch, tmp_path: Path
) -> None:
    result = _pipeline_result()
    _patch_pipeline_stage_a(monkeypatch, result)
    monkeypatch.setattr(
        probe,
        "_run_stage_c",
        lambda *args, **kwargs: pytest.fail("Stage AB 不应执行 Stage C"),
    )

    exit_code = probe.main(
        [
            "--project-id",
            "7",
            "--domain",
            "example.com",
            "--stage",
            "AB",
            "--out",
            str(tmp_path),
        ]
    )

    assert exit_code == 0
    assert (tmp_path / "stage_b" / "classifications.csv").exists()
    assert list((tmp_path / "stage_b" / "contents").glob("*.md"))
    assert not (tmp_path / "stage_c").exists()
    summary = json.loads((tmp_path / "summary.json").read_text(encoding="utf-8"))
    assert summary["stage"] == "AB"


def test_stage_abc_passes_the_same_stage_b_results_to_stage_c(
    monkeypatch, tmp_path: Path
) -> None:
    result = _pipeline_result()
    stage_b_results = _patch_pipeline_stage_a(monkeypatch, result)
    captured: dict[str, object] = {}

    def fake_run_stage_c(*, results, **kwargs):
        captured["results"] = results
        return [{"combo": "form_howto__general", "status": "succeeded"}], {
            "total": 1,
            "status_counts": {"succeeded": 1},
        }

    monkeypatch.setattr(probe, "_run_stage_c", fake_run_stage_c)

    exit_code = probe.main(
        [
            "--project-id",
            "7",
            "--domain",
            "example.com",
            "--stage",
            "ABC",
            "--out",
            str(tmp_path),
        ]
    )

    assert exit_code == 0
    assert captured["results"] is stage_b_results
    assert (tmp_path / "stage_c" / "combos.csv").exists()
    summary = json.loads((tmp_path / "summary.json").read_text(encoding="utf-8"))
    assert summary["stage"] == "ABC"


def test_stage_abc_returns_one_when_a_combo_is_skipped(
    monkeypatch, tmp_path: Path
) -> None:
    result = _pipeline_result()
    _patch_pipeline_stage_a(monkeypatch, result)
    monkeypatch.setattr(
        probe,
        "_run_stage_c",
        lambda **kwargs: (
            [{"combo": "form_howto__general", "status": "skipped"}],
            {
                "total": 1,
                "status_counts": {"skipped": 1},
            },
        ),
    )

    exit_code = probe.main(
        [
            "--project-id",
            "7",
            "--domain",
            "example.com",
            "--stage",
            "ABC",
            "--out",
            str(tmp_path),
        ]
    )

    assert exit_code == 1


def test_stage_ab_returns_one_after_partial_classification_failure(
    monkeypatch, tmp_path: Path
) -> None:
    result = _pipeline_result()
    result.article_type_code = None
    result.article_subtype_code = None
    _patch_pipeline_stage_a(monkeypatch, result)
    monkeypatch.setattr(
        probe,
        "_classify_pending",
        lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("模拟分类失败")),
    )

    exit_code = probe.main(
        [
            "--project-id",
            "7",
            "--domain",
            "example.com",
            "--stage",
            "AB",
            "--out",
            str(tmp_path),
        ]
    )

    assert exit_code == 1
    assert (tmp_path / "stage_b" / "classifications.csv").exists()
