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

from app.geo_generate.clients.fetch_tool import FetchOutcome  # noqa: E402
from app.geo_generate.services.skeleton.classification_fetch import (  # noqa: E402
    FetchContentsResult,
)
from app.geo_generate.services.skeleton.guide_schema import SkeletonGuide  # noqa: E402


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

    def fake_facts(db, resolved_scope, **kwargs):
        calls["contains_brand"] = kwargs["contains_brand"]
        return [fact]

    monkeypatch.setattr(probe, "iter_source_citation_url_facts", fake_facts)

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
    assert calls == {"project_id": 7, "platform_codes": None, "contains_brand": False}
    assert group.normalized_domain == "example.com"
    assert group.urls[0].ai_platform_counts == {"deepseek": 1}
    assert summary["platform_selection"] == "all_project_platforms"
    assert summary["fetch_route"] == "crawler"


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
    assert probe.parse_args(
        [
            "--stage",
            "C",
            "--from-stage-b",
            ".tmp/stage_b",
            "--combo",
            "form_howto__guide_destination",
        ]
    ).stage == "C"

    with pytest.raises(SystemExit):
        probe.parse_args([*base, "--stage", "B"])


def test_parse_combo_key_accepts_type_and_subtype_or_root() -> None:
    assert probe._parse_combo_key("form_howto__guide_destination") == (
        "form_howto",
        "guide_destination",
    )
    assert probe._parse_combo_key("form_review__root") == ("form_review", "")


def test_validate_stage_c_requires_from_stage_b_without_db_combo_optional() -> None:
    args = probe.parse_args(
        [
            "--stage",
            "C",
            "--from-stage-b",
            ".tmp/stage_b",
            "--db",
            probe._DEFAULT_DB_URL,
        ]
    )
    probe._validate_args(args)
    assert args.combo == ""

    with_combo = probe.parse_args(
        [
            "--stage",
            "C",
            "--from-stage-b",
            ".tmp/stage_b",
            "--combo",
            "form_howto__guide_destination",
            "--db",
            probe._DEFAULT_DB_URL,
        ]
    )
    probe._validate_args(with_combo)

    missing_from = probe.parse_args(["--stage", "C"])
    with pytest.raises(probe.ProbeConfigurationError):
        probe._validate_args(missing_from)


def test_filter_results_by_combo_empty_keeps_all_classified() -> None:
    # 复用最小构造：两条不同 combo
    keep = probe._ProbeUrl(
        cited=probe.CitedUrl(
            url="https://example.com/a",
            normalized_url="https://example.com/a",
            title="a",
            citation_count=1,
            ai_platform_counts={},
            quoted_texts=[],
        ),
        body="a",
        fetch_status="succeeded",
        article_type_code="form_howto",
        article_subtype_code="guide_destination",
    )
    other = probe._ProbeUrl(
        cited=probe.CitedUrl(
            url="https://example.com/b",
            normalized_url="https://example.com/b",
            title="b",
            citation_count=1,
            ai_platform_counts={},
            quoted_texts=[],
        ),
        body="b",
        fetch_status="succeeded",
        article_type_code="form_howto",
        article_subtype_code="guide_theme",
    )
    assert probe._filter_results_by_combo([keep, other], "") == [keep, other]
    assert probe._filter_results_by_combo([keep, other], "form_howto__guide_destination") == [
        keep
    ]


def test_load_stage_b_dir_rebuilds_probe_urls_and_filters_combo(
    tmp_path: Path,
) -> None:
    stage_b = tmp_path / "stage_b"
    contents = stage_b / "contents"
    contents.mkdir(parents=True)
    keep_url = "https://example.com/destination"
    skip_url = "https://example.com/other"
    (contents / f"001_{probe._safe_filename(keep_url)}.md").write_text(
        "目的地正文", encoding="utf-8"
    )
    (contents / f"002_{probe._safe_filename(skip_url)}.md").write_text(
        "其他正文", encoding="utf-8"
    )
    rows = [
        {
            "domain": "example.com",
            "site_name": "示例站",
            "url": keep_url,
            "normalized_url": keep_url,
            "title": "目的地攻略",
            "citation_count": "3",
            "ai_platform_counts": json.dumps({"deepseek": 3}, ensure_ascii=False),
            "quoted_texts": json.dumps(["引用A"], ensure_ascii=False),
            "fetch_status": "succeeded",
            "fetch_method": "cache",
            "fetch_error": "",
            "body_chars": "5",
            "article_type_code": "form_howto",
            "article_subtype_code": "guide_destination",
            "article_type_name": "攻略/目的地",
            "classification_error": "",
            "model_name": "m",
            "reused": "True",
            "reuse_source_run_id": "9",
        },
        {
            "domain": "example.com",
            "site_name": "示例站",
            "url": skip_url,
            "normalized_url": skip_url,
            "title": "其他",
            "citation_count": "1",
            "ai_platform_counts": json.dumps({"deepseek": 1}, ensure_ascii=False),
            "quoted_texts": json.dumps(["引用B"], ensure_ascii=False),
            "fetch_status": "succeeded",
            "fetch_method": "cache",
            "fetch_error": "",
            "body_chars": "4",
            "article_type_code": "form_howto",
            "article_subtype_code": "guide_theme",
            "article_type_name": "攻略/主题",
            "classification_error": "",
            "model_name": "m",
            "reused": "False",
            "reuse_source_run_id": "",
        },
    ]
    with (stage_b / "classifications.csv").open("w", encoding="utf-8", newline="") as fh:
        writer = __import__("csv").DictWriter(fh, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)

    group, results = probe._load_stage_b_dir(stage_b)
    assert group.normalized_domain == "example.com"
    assert group.site_name == "示例站"
    assert len(results) == 2
    assert results[0].body == "目的地正文"

    filtered = probe._filter_results_by_combo(
        results, "form_howto__guide_destination"
    )
    assert len(filtered) == 1
    assert filtered[0].cited.url == keep_url
    assert filtered[0].article_subtype_code == "guide_destination"


def test_stage_c_from_local_stage_b_skips_db_and_writes_out(
    monkeypatch, tmp_path: Path
) -> None:
    stage_b = tmp_path / "stage_b"
    contents = stage_b / "contents"
    contents.mkdir(parents=True)
    url = "https://example.com/destination"
    (contents / f"001_{probe._safe_filename(url)}.md").write_text(
        "目的地正文", encoding="utf-8"
    )
    row = {
        "domain": "example.com",
        "site_name": "示例站",
        "url": url,
        "normalized_url": url,
        "title": "目的地攻略",
        "citation_count": "2",
        "ai_platform_counts": json.dumps({"deepseek": 2}, ensure_ascii=False),
        "quoted_texts": json.dumps(["引用"], ensure_ascii=False),
        "fetch_status": "succeeded",
        "fetch_method": "cache",
        "fetch_error": "",
        "body_chars": "5",
        "article_type_code": "form_howto",
        "article_subtype_code": "guide_destination",
        "article_type_name": "攻略/目的地",
        "classification_error": "",
        "model_name": "m",
        "reused": "False",
        "reuse_source_run_id": "",
    }
    with (stage_b / "classifications.csv").open("w", encoding="utf-8", newline="") as fh:
        writer = __import__("csv").DictWriter(fh, fieldnames=list(row.keys()))
        writer.writeheader()
        writer.writerow(row)

    out_dir = tmp_path / "resynth"
    captured: dict[str, object] = {}

    def fake_run_stage_c(*, group, results, args, settings, out_dir):
        captured["domain"] = group.normalized_domain
        captured["results"] = results
        captured["out_dir"] = out_dir
        return (
            [
                {
                    "combo": "form_howto__guide_destination",
                    "article_type_code": "form_howto",
                    "article_subtype_code": "guide_destination",
                    "article_type_name": "攻略/目的地",
                    "url_count": 1,
                    "citation_count": 2,
                    "fetch_total": 1,
                    "fetch_attempted": 1,
                    "fetch_succeeded": 1,
                    "fetch_skipped": 0,
                    "fetch_method_counts": "{}",
                    "status": "succeeded",
                    "skip_reason": "",
                    "model_name": "fake",
                    "guide_path": "",
                    "guide_json_path": "",
                }
            ],
            {"total": 1, "status_counts": {"succeeded": 1}},
        )

    monkeypatch.setattr(
        probe,
        "_create_engine",
        lambda *_args, **_kwargs: pytest.fail("Stage C 离线模式不应连库"),
    )
    monkeypatch.setattr(probe, "_run_stage_c", fake_run_stage_c)

    exit_code = probe.main(
        [
            "--stage",
            "C",
            "--from-stage-b",
            str(stage_b),
            "--combo",
            "form_howto__guide_destination",
            "--out",
            str(out_dir),
            "--db",
            probe._DEFAULT_DB_URL,
        ]
    )

    assert exit_code == 0
    assert captured["domain"] == "example.com"
    assert len(captured["results"]) == 1
    assert Path(captured["out_dir"]) == out_dir / "stage_c"
    assert (out_dir / "stage_c" / "combos.csv").exists()
    summary = json.loads((out_dir / "summary.json").read_text(encoding="utf-8"))
    assert summary["stage"] == "C"


def test_stage_c_inplace_writes_sibling_stage_c(
    monkeypatch, tmp_path: Path
) -> None:
    stage_b = tmp_path / "stage_b"
    contents = stage_b / "contents"
    contents.mkdir(parents=True)
    url = "https://example.com/destination"
    (contents / f"001_{probe._safe_filename(url)}.md").write_text(
        "正文", encoding="utf-8"
    )
    row = {
        "domain": "example.com",
        "site_name": "示例站",
        "url": url,
        "normalized_url": url,
        "title": "目的地攻略",
        "citation_count": "1",
        "ai_platform_counts": "{}",
        "quoted_texts": "[]",
        "fetch_status": "succeeded",
        "fetch_method": "cache",
        "fetch_error": "",
        "body_chars": "2",
        "article_type_code": "form_howto",
        "article_subtype_code": "guide_destination",
        "article_type_name": "攻略/目的地",
        "classification_error": "",
        "model_name": "m",
        "reused": "False",
        "reuse_source_run_id": "",
    }
    with (stage_b / "classifications.csv").open("w", encoding="utf-8", newline="") as fh:
        writer = __import__("csv").DictWriter(fh, fieldnames=list(row.keys()))
        writer.writeheader()
        writer.writerow(row)

    captured: dict[str, object] = {}

    def fake_run_stage_c(*, out_dir, **kwargs):
        captured["out_dir"] = out_dir
        return (
            [
                {
                    "combo": "form_howto__guide_destination",
                    "article_type_code": "form_howto",
                    "article_subtype_code": "guide_destination",
                    "article_type_name": "攻略/目的地",
                    "url_count": 1,
                    "citation_count": 1,
                    "fetch_total": 1,
                    "fetch_attempted": 1,
                    "fetch_succeeded": 1,
                    "fetch_skipped": 0,
                    "fetch_method_counts": "{}",
                    "status": "succeeded",
                    "skip_reason": "",
                    "model_name": "fake",
                    "guide_path": "",
                    "guide_json_path": "",
                }
            ],
            {"total": 1, "status_counts": {"succeeded": 1}},
        )

    monkeypatch.setattr(probe, "_run_stage_c", fake_run_stage_c)

    exit_code = probe.main(
        [
            "--stage",
            "C",
            "--from-stage-b",
            str(stage_b),
            "--combo",
            "form_howto__guide_destination",
            "--inplace",
        ]
    )

    assert exit_code == 0
    assert Path(captured["out_dir"]) == tmp_path / "stage_c"
    assert (tmp_path / "stage_c" / "combos.csv").exists()
    assert (tmp_path / "summary.json").exists()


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


def test_stage_c_keeps_guide_when_combo_logic_returns_three_values(
    monkeypatch, tmp_path: Path
) -> None:
    """组合逻辑返回结果、URL 哈希和证据三元组时，探查脚本应正常写入骨架。"""
    result = _pipeline_result()
    result.article_subtype_code = "guide_destination"
    group = probe.SourceGroup(
        normalized_domain="example.com",
        site_name="示例站",
        citation_count=result.cited.citation_count,
        urls=[result.cited],
    )
    args = probe.parse_args(
        [
            "--stage",
            "C",
            "--from-stage-b",
            ".tmp/stage_b",
            "--combo",
            "form_howto__guide_destination",
        ]
    )
    args.domain = "example.com"
    args.project_id = 0

    class FakeSynthesisLlm:
        model = "fake"

        def generate_parsed(self, **kwargs) -> SkeletonGuide:
            return SkeletonGuide(
                schema_version=9,
                title="阅读场景与核心体验结合，突出读者收益。",
                sections="## 行前决策\n要点：先说明适合人群与关键取舍。",
                buzzwords=[],
                maxDestinationCount=0,
                perspective="third",
                emotion="low",
                emoji="none",
                wordCountLevel=5,
            )

    monkeypatch.setattr(
        probe, "_build_llm", lambda *args, **kwargs: FakeSynthesisLlm()
    )

    rows, summary = probe._run_stage_c(
        group=group,
        results=[result],
        args=args,
        settings=SimpleNamespace(),
        out_dir=tmp_path / "stage_c",
    )

    assert summary == {"total": 1, "status_counts": {"succeeded": 1}}
    assert rows[0]["status"] == "succeeded"
    markdown_path = Path(rows[0]["guide_path"])
    json_path = Path(rows[0]["guide_json_path"])
    assert "## 行前决策" in markdown_path.read_text(encoding="utf-8")
    assert json_path.exists()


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


# ---------------- Stage B 三路正文路由（db_citation / everyinfra_api / crawler） ----------------

_WINDOW_START = datetime(2026, 7, 26, 12, tzinfo=timezone.utc)
_WINDOW_END = datetime(2026, 8, 25, 12, tzinfo=timezone.utc)


def _route_args(domain: str, *extra: str) -> object:
    return probe.parse_args(
        ["--project-id", "7", "--domain", domain, "--stage", "AB", *extra]
    )


def _pending_items(domain: str, urls: list[str]) -> tuple[list, list]:
    cited = [
        probe.CitedUrl(
            url=url,
            normalized_url=url,
            title=None,
            citation_count=1,
            ai_platform_counts={"deepseek": 1},
            quoted_texts=[],
        )
        for url in urls
    ]
    results = [probe._ProbeUrl(cited=item) for item in cited]
    return results, cited


def _forbid(monkeypatch, name: str, reason: str) -> None:
    def _fail(*_args, **_kwargs):
        pytest.fail(reason)

    monkeypatch.setattr(probe, name, _fail)


def test_allow_real_api_defaults_to_false() -> None:
    assert probe.parse_args(["--project-id", "7", "--domain", "example.com"]).allow_real_api is False
    assert _route_args("zhuanlan.zhihu.com", "--allow-real-api").allow_real_api is True


def test_fetch_pending_routes_xiaohongshu_to_db_citation_without_playwright(
    monkeypatch,
) -> None:
    """小红书：查引用表取最长 quoted_text；不启动 Playwright、不走爬虫。"""
    args = _route_args("xiaohongshu.com", "--fetch-max-chars", "4")
    hit = "https://xiaohongshu.com/explore/1"
    miss = "https://xiaohongshu.com/explore/2"
    results, pending = _pending_items("xiaohongshu.com", [hit, miss])
    captured: dict[str, object] = {}

    def fake_load(Session, **kwargs):
        captured["session"] = Session
        captured.update(kwargs)
        return {hit: "  小红书正文  ", miss: "   "}

    monkeypatch.setattr(probe, "load_longest_quoted_texts", fake_load)
    _forbid(monkeypatch, "get_process_playwright_runtime", "db_citation 路线不得初始化 Playwright")
    _forbid(monkeypatch, "fetch_contents", "db_citation 路线不得走爬虫")

    classify = probe._fetch_pending(
        results,
        pending,
        Session="FakeSession",
        args=args,
        settings=None,
        window_start=_WINDOW_START,
        window_end=_WINDOW_END,
    )

    assert captured == {
        "session": "FakeSession",
        "project_id": 7,
        "normalized_domain": "xiaohongshu.com",
        "window_start": _WINDOW_START,
        "window_end": _WINDOW_END,
        "normalized_urls": {hit, miss},
    }
    assert classify == [pending[0]]
    assert results[0].fetch_status == "succeeded"
    assert results[0].fetch_method == "db_citation"
    assert results[0].body == "小红书正"  # strip 后按 --fetch-max-chars 截断
    assert results[1].fetch_status == "failed"
    assert results[1].fetch_error == "empty_content"


def test_fetch_pending_everyinfra_without_allow_real_api_never_calls_api(
    monkeypatch,
) -> None:
    """知乎/抖音未显式授权：全部标记 real_api_not_authorized，不构造客户端、不启动 Playwright。"""
    args = _route_args("zhuanlan.zhihu.com")
    urls = ["https://zhuanlan.zhihu.com/p/1", "https://zhuanlan.zhihu.com/p/2"]
    results, pending = _pending_items("zhuanlan.zhihu.com", urls)

    _forbid(monkeypatch, "EveryInfraClient", "未授权不得构造 EveryInfra 客户端")
    _forbid(monkeypatch, "get_process_playwright_runtime", "everyinfra 路线不得初始化 Playwright")
    _forbid(monkeypatch, "get_settings", "未授权不得读取密钥配置")

    classify = probe._fetch_pending(
        results,
        pending,
        Session=None,
        args=args,
        settings=None,
        window_start=_WINDOW_START,
        window_end=_WINDOW_END,
    )

    assert classify == []
    assert {item.fetch_status for item in results} == {"failed"}
    assert {item.fetch_error for item in results} == {"real_api_not_authorized"}


def test_fetch_pending_everyinfra_with_allow_real_api_uses_client(
    monkeypatch,
) -> None:
    """授权后只向客户端透传 max_chars；成功入正文、失败保留错误码，不启动 Playwright。"""
    args = _route_args("iesdouyin.com", "--allow-real-api", "--fetch-max-chars", "123")
    ok_url = "https://www.iesdouyin.com/share/video/1"
    bad_url = "https://www.iesdouyin.com/share/video/2"
    results, pending = _pending_items("iesdouyin.com", [ok_url, bad_url])
    captured: dict[str, object] = {}

    class FakeClient:
        def __init__(self, **kwargs):
            captured["init"] = kwargs

        async def fetch_batch(self, urls, *, max_chars=None):
            captured["batch"] = (list(urls), max_chars)
            return {
                ok_url: FetchOutcome.success(
                    url=ok_url, method="everyinfra_api", text="抖音文案"
                ),
                bad_url: FetchOutcome.failure(url=bad_url, primary_error="api_http_403"),
            }

    monkeypatch.setattr(probe, "EveryInfraClient", FakeClient)
    monkeypatch.setattr(
        probe, "get_settings", lambda: SimpleNamespace(EVERYINFR_APIKEY="test-key")
    )
    _forbid(monkeypatch, "get_process_playwright_runtime", "everyinfra 路线不得初始化 Playwright")
    _forbid(monkeypatch, "fetch_contents", "everyinfra 路线不得走爬虫")

    classify = probe._fetch_pending(
        results,
        pending,
        Session=None,
        args=args,
        settings=None,
        window_start=_WINDOW_START,
        window_end=_WINDOW_END,
    )

    assert captured["init"] == {"api_key": "test-key", "max_chars": 123}
    assert captured["batch"] == ([ok_url, bad_url], 123)
    assert classify == [pending[0]]
    assert results[0].fetch_status == "succeeded"
    assert results[0].fetch_method == "everyinfra_api"
    assert results[0].body == "抖音文案"
    assert results[1].fetch_status == "failed"
    assert results[1].fetch_error == "api_http_403"


def test_fetch_pending_crawler_route_keeps_fetch_contents(monkeypatch) -> None:
    """未登记域名仍走现有爬虫链路：初始化 Playwright runtime 并调用 fetch_contents。"""
    args = _route_args("tw.trip.com")
    url = "https://tw.trip.com/moments/detail/hangzhou-14-1/"
    results, pending = _pending_items("tw.trip.com", [url])
    seen: dict[str, object] = {}

    def fake_fetch_contents(**kwargs):
        seen.update(kwargs)
        return FetchContentsResult(
            content_by_url={url: "正文"},
            outcome_by_url={
                url: FetchOutcome.success(url=url, method="trafilatura", text="正文")
            },
        )

    monkeypatch.setattr(probe, "fetch_contents", fake_fetch_contents)
    monkeypatch.setattr(probe, "get_process_playwright_runtime", lambda settings: "runtime")
    _forbid(monkeypatch, "EveryInfraClient", "爬虫路线不得构造 EveryInfra 客户端")
    _forbid(monkeypatch, "load_longest_quoted_texts", "爬虫路线不得查引用表")

    classify = probe._fetch_pending(
        results,
        pending,
        Session=None,
        args=args,
        settings="settings-ns",
        window_start=_WINDOW_START,
        window_end=_WINDOW_END,
    )

    assert seen["runtime"] == "runtime"
    assert classify == [pending[0]]
    assert results[0].fetch_method == "trafilatura"
    assert results[0].body == "正文"


def test_classification_row_reports_fetch_route() -> None:
    results, _pending = _pending_items("xiaohongshu.com", ["https://xiaohongshu.com/a"])
    results[0].fetch_status = "succeeded"
    results[0].fetch_method = "db_citation"
    row = probe._classification_row("xiaohongshu.com", "小红书", results[0])
    assert row["fetch_route"] == "db_citation"
    assert "fetch_route" in probe._CLASSIFICATION_FIELDS


def test_stage_ab_xiaohongshu_end_to_end_uses_db_citation_without_playwright(
    monkeypatch, tmp_path: Path
) -> None:
    """AB 编排：缓存未命中 → db_citation 取正文 → 分类；全程不启动 Playwright。"""
    url = "https://xiaohongshu.com/explore/1"
    cited = probe.CitedUrl(
        url=url,
        normalized_url=url,
        title="小红书笔记",
        citation_count=3,
        ai_platform_counts={"deepseek": 3},
        quoted_texts=["片段"],
    )
    group = probe.SourceGroup(
        normalized_domain="xiaohongshu.com",
        site_name="小红书",
        citation_count=3,
        urls=[cited],
    )
    stage_a = {
        "fact_count": 3,
        "unique_url_count": 1,
        "selected_url_count": 1,
        "site_name": "小红书",
        "fetch_route": "db_citation",
        "platform_selection": "all_project_platforms",
        "resolved_platform_codes": None,
        "eligible_run_ids": [11],
        "data_scope": {"scope": "test"},
    }

    class FakeEngine:
        def dispose(self):
            pass

    class FakeSession:
        def __enter__(self):
            return object()

        def __exit__(self, *exc_info):
            return False

    monkeypatch.setattr(probe, "_create_engine", lambda db_url: FakeEngine())
    monkeypatch.setattr(probe, "sessionmaker", lambda **kwargs: FakeSession)
    monkeypatch.setattr(
        probe, "now_store", lambda: datetime(2026, 8, 25, 12, tzinfo=timezone.utc)
    )
    monkeypatch.setattr(probe, "_stage_a", lambda *args, **kwargs: (group, stage_a))
    results = [probe._ProbeUrl(cited=cited)]
    monkeypatch.setattr(
        probe,
        "_lookup_cached_stage_b",
        lambda *args, **kwargs: (results, [cited], {"double_hits": 0, "pending_fetch": 1}),
    )
    monkeypatch.setattr(
        probe, "load_longest_quoted_texts", lambda Session, **kwargs: {url: "小红书正文"}
    )
    _forbid(monkeypatch, "get_process_playwright_runtime", "db_citation 不得启动 Playwright")
    _forbid(monkeypatch, "fetch_contents", "db_citation 不得走爬虫")

    def fake_classify(results_arg, pending_classify, **kwargs):
        for item in results_arg:
            item.article_type_code = "form_howto"
            item.article_subtype_code = "general"
        return {"pending": len(pending_classify), "classified": len(pending_classify), "failed": 0}

    monkeypatch.setattr(probe, "_classify_pending", fake_classify)

    exit_code = probe.main(
        [
            "--project-id",
            "7",
            "--domain",
            "xiaohongshu.com",
            "--stage",
            "AB",
            "--out",
            str(tmp_path),
        ]
    )

    assert exit_code == 0
    summary = json.loads((tmp_path / "summary.json").read_text(encoding="utf-8"))
    assert summary["stage_a"]["fetch_route"] == "db_citation"
    assert summary["stage_b"]["fetch_route"] == "db_citation"
    assert summary["stage_b"]["fetch_method_counts"] == {"db_citation": 1}
    csv_text = (tmp_path / "stage_b" / "classifications.csv").read_text(encoding="utf-8-sig")
    header = csv_text.splitlines()[0].split(",")
    assert "fetch_route" in header
    assert ",db_citation," in csv_text
