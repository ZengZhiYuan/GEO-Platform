"""Task 4：第 1.2 节交互趋势图浏览器冒烟（Playwright + 本机 Chromium 引擎）。

静态 HTML 契约测试始终执行（见 ``test_competitive_periodic_html.py``）；本文件只做
真实浏览器验证：切换筛选、鼠标与键盘 tooltip、null 缺口平滑连线与不越界、
排名轴反向、空态、无脚本回退与打印规则。浏览器不可用时仅跳过本文件。

环境说明：本机 Playwright 自带 Chromium 修订版可能缺失，优先使用系统 Edge 通道
（``channel="msedge"``，真实 Chromium 引擎），再退回默认 Chromium。
"""

from __future__ import annotations

from contextlib import contextmanager
import re
from typing import Any, Iterator

import pytest

from app.geo_monitoring.reports.competitive_periodic_context import (
    build_competitive_periodic_context,
)
from app.geo_monitoring.reports.competitive_periodic_renderer import (
    render_competitive_html,
)
from tests.geo_monitoring.reports._competitive_periodic_seeds import (
    seed_competitive_periodic_project,
)

_METRIC_CODES = (
    "mention_rate",
    "top1_rate",
    "top3_rate",
    "top10_rate",
    "share_of_voice",
    "average_rank",
    "rank_score",
    "comprehensive_rank",
)


def _available_launch_kwargs() -> dict[str, Any] | None:
    """可用浏览器通道：优先 msedge（真实 Chromium 引擎），再退回默认 Chromium。"""
    try:
        from playwright.sync_api import sync_playwright
    except Exception:  # pragma: no cover - 环境缺包时只跳过真实浏览器冒烟
        return None
    for kwargs in ({"channel": "msedge"}, {}):
        try:
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(headless=True, **kwargs)
                browser.close()
            return dict(kwargs)
        except Exception:
            continue
    return None


_LAUNCH_KWARGS = _available_launch_kwargs()

pytestmark = pytest.mark.skipif(
    _LAUNCH_KWARGS is None,
    reason="Playwright Chromium/Edge 不可用（静态 HTML 测试仍执行）",
)


@contextmanager
def _browser_page(html: str, *, java_script_enabled: bool = True) -> Iterator[Any]:
    from playwright.sync_api import sync_playwright

    assert _LAUNCH_KWARGS is not None
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, **_LAUNCH_KWARGS)
        context = browser.new_context(
            java_script_enabled=java_script_enabled,
            viewport={"width": 1280, "height": 900},
        )
        page = context.new_page()
        page.set_content(html, wait_until="load")
        try:
            yield page
        finally:
            context.close()
            browser.close()


@pytest.fixture
def trend_context(session_factory) -> dict:
    """两周两 Prompt（1 个核心词 + 1 个未归类）的真实报告 context。"""
    seed = seed_competitive_periodic_project(
        session_factory,
        report_type="weekly",
        core_keywords=["文旅演艺"],
        prompt_specs=[
            {"code": "p1", "text": "哪个文旅品牌更值得推荐？", "core_keyword": "文旅演艺"},
            {"code": "p2", "text": "夏季亲子游怎么选？", "core_keyword": None},
        ],
    )
    with session_factory() as db:
        return build_competitive_periodic_context(
            db, seed["project_id"], "weekly", seed["current_start"], seed["period_end"]
        )


def _series(context: dict, key: str) -> list[dict[str, Any]]:
    return context["trend_interactive"]["series_by_filter"][key]


def _crafted_point(**overrides: Any) -> dict[str, Any]:
    point = {
        "date": "2026-08-10",
        "period": "current",
        "value": "0.500000",
        "numerator": "1",
        "denominator": "2",
        "organic_answer_count": 4,
        "excluded_brand_directed_count": 0,
        "data_status": "complete",
    }
    point.update(overrides)
    return point


def _set_series(context: dict, key: str, points: list[dict[str, Any]]) -> None:
    context["trend_interactive"]["series_by_filter"][key] = points


def _curve_anchor_points(path: str) -> list[tuple[float, float]]:
    """路径锚点：``M`` 起点 + 每个三次段 ``C`` 的终点，即曲线穿过的观测点。"""
    chunks = path.split("C")
    first = chunks[0].replace("M", "").strip().split(",")
    anchors: list[tuple[float, float]] = [(float(first[0]), float(first[1]))]
    for chunk in chunks[1:]:
        end = chunk.strip().split()[-1].split(",")
        anchors.append((float(end[0]), float(end[1])))
    return anchors


def _circle_anchor_points(page: Any) -> list[tuple[float, float]]:
    pairs = page.eval_on_selector_all(
        "#trend-chart circle",
        "nodes => nodes.map(n => [Number(n.getAttribute('cx')),"
        " Number(n.getAttribute('cy'))])",
    )
    return [(float(x), float(y)) for x, y in pairs]


def test_filters_switch_precomputed_series(trend_context):
    """三个控件只切换后端预计算组合：一次一条曲线，标题与单位同步更新。"""
    html = render_competitive_html(trend_context)
    trend = trend_context["trend_interactive"]
    keyword = trend["core_keywords"][0]["value"]
    with _browser_page(html) as page:
        assert page.locator("#trend-metric option").count() == len(_METRIC_CODES)
        assert page.locator("#trend-core-keyword option").count() == (
            len(trend["core_keywords"]) + 1
        )
        assert page.locator("#trend-platform option").count() == (
            len(trend["platforms"]) + 1
        )
        assert page.get_attribute("#trend-chart", "data-series-key") == (
            "mention_rate|*|*"
        )
        assert page.locator("#trend-chart path").count() == 1

        page.select_option("#trend-metric", "top3_rate")
        page.select_option("#trend-core-keyword", keyword)
        page.select_option("#trend-platform", "qwen")
        expected_key = f"top3_rate|{keyword}|qwen"
        assert page.get_attribute("#trend-chart", "data-series-key") == expected_key
        expected_dots = sum(
            1 for point in _series(trend_context, expected_key) if point["value"] is not None
        )
        assert page.locator("#trend-chart circle").count() == expected_dots
        # 只画被选中的一条序列，不混画不同单位
        assert page.locator("#trend-chart path").count() == 1
        caption = page.text_content("#trend-active-filters")
        assert "Top3" in caption
        assert "通义千问" in caption and "文旅演艺" in caption


def test_hover_and_keyboard_focus_show_tooltip(trend_context):
    """鼠标悬停与键盘聚焦都显示日期、数值、分子/分母、样本口径与本期/上期。

    tooltip 是 ``role="status"`` 实时区：初始视觉收起（``.is-empty``）但**不**使用
    ``hidden``，因此始终留在无障碍树内，内容变更可被播报。
    """
    html = render_competitive_html(trend_context)
    with _browser_page(html) as page:
        tooltip_node = page.locator("#trend-tooltip")
        assert tooltip_node.get_attribute("hidden") is None
        assert page.evaluate(
            "document.getElementById('trend-tooltip').classList.contains('is-empty')"
        )
        assert page.text_content("#trend-tooltip") == ""

        dots = page.locator("#trend-chart circle")
        assert dots.count() > 0
        assert dots.first.get_attribute("tabindex") == "0"

        dots.first.hover()
        tooltip = page.text_content("#trend-tooltip")
        assert "提及率" in tooltip
        assert "分子" in tooltip and "分母" in tooltip
        assert "自然样本" in tooltip and "排除品牌导向" in tooltip
        assert ("本期" in tooltip) or ("上期" in tooltip)
        assert not page.evaluate(
            "document.getElementById('trend-tooltip').classList.contains('is-empty')"
        )

        # 键盘聚焦（Tab 焦点顺序中的可聚焦点）同样显示 tooltip
        page.mouse.move(0, 0)
        assert page.evaluate(
            "document.getElementById('trend-tooltip').classList.contains('is-empty')"
        )
        dots.nth(1).focus()
        focused_tooltip = page.text_content("#trend-tooltip")
        assert "提及率" in focused_tooltip
        assert not page.evaluate(
            "document.getElementById('trend-tooltip').classList.contains('is-empty')"
        )


def test_comprehensive_rank_tooltip_uses_integer_and_dash(trend_context):
    """综合排名无分子/分母：按 rank_int 输出整数，缺失值显示 —。"""
    _set_series(
        trend_context,
        "comprehensive_rank|*|*",
        [
            _crafted_point(
                date="2026-08-10",
                period="current",
                value="2.0000000000000000000000000000",
                numerator=None,
                denominator=None,
            )
        ],
    )
    html = render_competitive_html(trend_context)
    with _browser_page(html) as page:
        page.select_option("#trend-metric", "comprehensive_rank")
        page.locator("#trend-chart circle").first.hover()
        tooltip = page.text_content("#trend-tooltip")
        assert "综合排名" in tooltip
        assert "2" in tooltip and "2.00" not in tooltip
        assert "分子 —" in tooltip and "分母 —" in tooltip


def test_null_points_keep_smooth_line_continuous_and_have_no_dot(trend_context):
    """缺日不补 0：null 点不生成圆点，但平滑曲线跨缺口连续，横轴不压缩缺口。"""
    _set_series(
        trend_context,
        "top10_rate|*|*",
        [
            _crafted_point(date="2026-08-10", period="comparison", value="0.500000"),
            _crafted_point(
                date="2026-08-11",
                period="comparison",
                value=None,
                numerator=None,
                denominator=None,
                data_status="unavailable",
            ),
            _crafted_point(date="2026-08-12", period="current", value="0.600000"),
            _crafted_point(date="2026-08-13", period="current", value="0.700000"),
        ],
    )
    html = render_competitive_html(trend_context)
    with _browser_page(html) as page:
        page.select_option("#trend-metric", "top10_rate")
        # 4 个点中有 1 个 null → 3 个可悬停圆点
        assert page.locator("#trend-chart circle").count() == 3
        path = page.get_attribute("#trend-chart path", "d")
        assert path is not None
        assert path.count("M") == 1, path  # 单条连续曲线，缺口不抬笔
        assert path.count("C") == 2, path  # 三个观测点两段三次曲线
        assert "L" not in path, path  # 全程平滑，不退化成直线段
        # 曲线逐点穿过观测点（圆点即观测点坐标）
        dots = _circle_anchor_points(page)
        anchors = _curve_anchor_points(path)
        assert len(anchors) == len(dots) == 3
        for anchor, dot in zip(anchors, dots):
            assert anchor == pytest.approx(dot, abs=0.1)
        # 缺日的横轴位置仍然保留：跨缺口那段是常规日距的 2 倍，两侧点不被挤到一起
        xs = [x for x, _y in dots]
        assert (xs[1] - xs[0]) == pytest.approx(2 * (xs[2] - xs[1]), rel=1e-3)
        # null 日期不参与绘制：无圆点落在该 x 位置（索引 1）
        indices = page.eval_on_selector_all(
            "#trend-chart circle", "nodes => nodes.map(n => n.dataset.index)"
        )
        assert "1" not in indices


def test_smooth_curve_stays_within_observed_points(trend_context):
    """平滑不越界：曲线采样始终落在观测点值域内，不造出未监测到的峰谷。"""
    _set_series(
        trend_context,
        "top10_rate|*|*",
        [
            _crafted_point(date="2026-08-10", value="0.100000"),
            _crafted_point(date="2026-08-11", value="0.300000"),
            _crafted_point(
                date="2026-08-12",
                value=None,
                numerator=None,
                denominator=None,
                data_status="unavailable",
            ),
            _crafted_point(date="2026-08-13", value="0.900000"),
            _crafted_point(date="2026-08-14", value="0.920000"),
            _crafted_point(date="2026-08-15", value="0.100000"),
        ],
    )
    html = render_competitive_html(trend_context)
    with _browser_page(html) as page:
        page.select_option("#trend-metric", "top10_rate")
        sampled = page.evaluate(
            """() => {
                const path = document.querySelector("#trend-chart path");
                const total = path.getTotalLength();
                const ys = [];
                for (let step = 0; step <= 400; step += 1) {
                    ys.push(path.getPointAtLength((total * step) / 400).y);
                }
                const dots = Array.from(
                    document.querySelectorAll("#trend-chart circle")
                ).map((node) => Number(node.getAttribute("cy")));
                return {
                    curveLow: Math.min.apply(null, ys),
                    curveHigh: Math.max.apply(null, ys),
                    dotLow: Math.min.apply(null, dots),
                    dotHigh: Math.max.apply(null, dots),
                };
            }"""
        )
        # 尖峰 / 深谷两侧的切线被限制为零，曲线只能贴近不能越过观测值
        assert sampled["curveLow"] >= sampled["dotLow"] - 0.5
        assert sampled["curveHigh"] <= sampled["dotHigh"] + 0.5


def test_rank_metric_axis_reversed_puts_rank_one_above(trend_context):
    """名次位置类指标 Y 轴反向（名次 1 在上）；分值类指标越高越靠上。"""
    _set_series(
        trend_context,
        "average_rank|*|*",
        [
            _crafted_point(
                date="2026-08-10", period="comparison", value="3", numerator="3", denominator="3"
            ),
            _crafted_point(
                date="2026-08-11", period="current", value="1", numerator="1", denominator="1"
            ),
        ],
    )
    _set_series(
        trend_context,
        "comprehensive_rank|*|*",
        [
            _crafted_point(
                date="2026-08-10",
                period="comparison",
                value="2",
                numerator=None,
                denominator=None,
            ),
            _crafted_point(
                date="2026-08-11",
                period="current",
                value="1",
                numerator=None,
                denominator=None,
            ),
        ],
    )
    _set_series(
        trend_context,
        "rank_score|*|*",
        [
            _crafted_point(date="2026-08-10", period="comparison", value="0.422500"),
            _crafted_point(date="2026-08-11", period="current", value="1.000000"),
        ],
    )
    _set_series(
        trend_context,
        "mention_rate|*|*",
        [
            _crafted_point(date="2026-08-10", period="comparison", value="0.100000"),
            _crafted_point(date="2026-08-11", period="current", value="0.500000"),
        ],
    )
    html = render_competitive_html(trend_context)
    with _browser_page(html) as page:
        def _cy_by_index() -> dict[str, float]:
            circles = page.eval_on_selector_all(
                "#trend-chart circle",
                "nodes => nodes.map(n => ({index: n.dataset.index, "
                "cy: Number(n.getAttribute('cy'))}))",
            )
            return {item["index"]: item["cy"] for item in circles}

        for metric_code in ("average_rank", "comprehensive_rank"):
            page.select_option("#trend-metric", metric_code)
            by_index = _cy_by_index()
            # 名次 1（索引 1）在上方：轴反向
            assert by_index["1"] < by_index["0"], metric_code

        for metric_code in ("mention_rate", "rank_score"):
            page.select_option("#trend-metric", metric_code)
            by_index = _cy_by_index()
            # 分值越高越靠上：排名竞争力 1.0 在最上方，不反向
            assert by_index["1"] < by_index["0"], metric_code
        # 排名竞争力轴必须显式不反向（分值语义，1.0 最优）
        page.select_option("#trend-metric", "rank_score")
        assert (
            page.evaluate(
                "JSON.parse(document.getElementById('trend-data').textContent)"
                ".metrics.filter(m => m.code === 'rank_score')[0].axis_reversed"
            )
            is False
        )


def test_empty_combination_shows_message_not_blank(trend_context):
    """无数据组合显示空态文案，不留下空白区域。"""
    _set_series(trend_context, "top1_rate|*|*", [])
    html = render_competitive_html(trend_context)
    with _browser_page(html) as page:
        page.select_option("#trend-metric", "top1_rate")
        assert page.locator("#trend-chart circle").count() == 0
        assert page.locator("#trend-chart text").count() == 1
        assert "暂无趋势数据" in page.text_content("#trend-chart text")


def test_no_javascript_fallback_table(trend_context):
    """禁用脚本时仍展示默认指标数据表：第 1.2 节不为空白。"""
    html = render_competitive_html(trend_context)
    default_points = _series(trend_context, "mention_rate|*|*")
    with _browser_page(html, java_script_enabled=False) as page:
        assert page.locator("#trend-static").is_visible()
        assert page.locator("#trend-static tbody tr").count() == len(default_points)
        assert page.locator("#trend-data").count() == 1


def test_server_and_client_formatters_agree(trend_context):
    """无脚本数据表（服务端 trend 过滤器）与图表 tooltip（前端 JS）必须同值。

    覆盖末位进位（含 tie）：两侧都按「远离零进位」。唯一已知偏差类别写在断言里：
    非二进制精确的十进制 tie（``0.28495`` → 3 位小数处进位）前端用 IEEE-754 近似，
    会少 1 个末位 —— 该偏差已在 ``_trend_value_filter`` 文档中记录。
    """
    from app.geo_monitoring.reports.competitive_periodic_renderer import (
        _trend_value_filter,
    )

    values = ["0.375", "0.03125", "0.0625", "0.1", "1", "0", "0.28495"]
    _set_series(
        trend_context,
        "mention_rate|*|*",
        [
            _crafted_point(date=f"2026-08-{10 + index:02d}", period="current", value=value)
            for index, value in enumerate(values)
        ],
    )
    html = render_competitive_html(trend_context)
    server_values = [_trend_value_filter(value, "percent") for value in values]
    # 服务端渲染的无脚本数据表按行输出同一格式化结果
    for value in server_values:
        assert value in html
    with _browser_page(html) as page:
        circles = page.locator("#trend-chart circle")
        assert circles.count() == len(values)
        client_values: list[str] = []
        for index in range(len(values)):
            circles.nth(index).hover()
            matched = re.search(
                r"提及率：([0-9.]+%|—)", page.text_content("#trend-tooltip")
            )
            assert matched is not None
            client_values.append(matched.group(1))
        # 除已知的二进制浮点偏差外，前端与服务端逐值一致
        divergences = {
            index
            for index, (server, client) in enumerate(
                zip(server_values, client_values, strict=True)
            )
            if server != client
        }
        assert divergences == {6}, list(zip(values, server_values, client_values))
        assert server_values[6] == "28.50%"
        assert client_values[6] == "28.49%"
        assert client_values[1] == "3.13%"  # tie：与 HALF_UP 一致


def test_no_metrics_dataset_shows_single_empty_state(trend_context):
    """无指标数据集：无筛选控件，且只有一条可见空态文案。"""
    trend_context["trend_interactive"] = {
        "metrics": [],
        "core_keywords": [],
        "platforms": [],
        "series_by_filter": {},
        "default_selection": {
            "metric_code": None,
            "core_keyword_id": None,
            "platform_code": None,
        },
    }
    html = render_competitive_html(trend_context)
    with _browser_page(html) as page:
        assert page.locator("#trend-metric").count() == 0
        assert page.locator("#trend-core-keyword").count() == 0
        assert page.locator("#trend-platform").count() == 0
        # 服务端渲染的空态数据表被脚本收起，只留画布上的那一条文案
        assert page.locator("#trend-static").is_hidden()
        canvas_message = page.locator("#trend-chart text")
        assert canvas_message.count() == 1
        assert canvas_message.is_visible()
        assert "暂无趋势数据" in canvas_message.text_content()
        assert page.locator("#trend-static .sec-note").count() == 1
        assert page.locator("#trend-static .sec-note").is_hidden()
        assert page.locator("#trend-tooltip").text_content() == ""


def test_print_media_pins_default_combination(trend_context):
    """打印：隐藏交互控件、画布与活动筛选说明，固定展示默认组合数据表与筛选说明。"""
    html = render_competitive_html(trend_context)
    with _browser_page(html) as page:
        # 先切换到非默认组合：打印后不得留下该组合的说明或曲线
        page.select_option("#trend-metric", "top10_rate")
        assert "Top10" in page.text_content("#trend-active-filters")
        assert page.locator("#trend-static").is_hidden()
        assert page.locator("#trend-chart").is_visible()
        assert page.locator("#trend-active-filters").is_visible()

        page.emulate_media(media="print")
        assert page.locator("#trend-static").is_visible()
        assert page.locator("#trend-chart").is_hidden()
        assert page.locator(".trend-controls").is_hidden()
        assert page.locator("#trend-active-filters").is_hidden()
        note = page.text_content(".trend-print-note")
        assert "打印版固定为默认筛选组合" in note
        assert "提及率" in note
        # 打印表内容仍是默认组合（提及率），不含被切换掉的指标
        static_text = page.text_content("#trend-static")
        assert "提及率" in static_text and "Top10" not in static_text


def test_overall_comparison_follows_filters_and_stays_pinned_in_print(trend_context):
    """趋势图下方的总体对比随筛选切换；打印版固定为默认组合，与明细表口径一致。"""
    html = render_competitive_html(trend_context)
    trend = trend_context["trend_interactive"]
    overall = trend_context["trend_overall"]
    keyword = trend["core_keywords"][0]["value"]

    def _displayed_row(page) -> tuple:
        return (
            page.text_content("#trend-overall-metric"),
            page.text_content("#trend-overall-comparison"),
            page.text_content("#trend-overall-current"),
            page.text_content("#trend-overall-change"),
            page.get_attribute("#trend-overall-change", "class"),
        )

    def _expected_row(key: str) -> tuple:
        row = overall["rows_by_filter"][key]
        return (
            row["metric_label"],
            row["comparison"],
            row["current"],
            row["change"],
            row["change_class"],
        )

    with _browser_page(html) as page:
        assert page.locator("#trend-overall").is_visible()
        assert _displayed_row(page) == _expected_row("mention_rate|*|*")
        caption = page.text_content("#trend-overall-filters")
        assert "提及率" in caption
        assert "全部核心词" in caption and "全部平台" in caption

        page.select_option("#trend-metric", "top1_rate")
        page.select_option("#trend-core-keyword", keyword)
        page.select_option("#trend-platform", "qwen")
        switched_key = f"top1_rate|{keyword}|qwen"
        assert _displayed_row(page) == _expected_row(switched_key)
        switched_caption = page.text_content("#trend-overall-filters")
        assert "首位提及率" in switched_caption
        assert "文旅演艺" in switched_caption and "通义千问" in switched_caption

        # 打印：活动副本收起，固定副本仍是默认组合（不随交互漂移）
        page.emulate_media(media="print")
        assert page.locator("#trend-overall").is_hidden()
        print_block = page.locator(".trend-overall-print")
        assert print_block.is_visible()
        print_text = print_block.text_content()
        assert _expected_row("mention_rate|*|*")[2] in print_text
        assert "首位提及率" not in print_text


def test_hostile_filter_labels_do_not_execute_scripts(trend_context):
    """核心词/平台标签含脚本片段时只作为纯文本渲染，不执行注入脚本。"""
    hostile = "</script><script>window.__trend_pwned = true</script>"
    trend_context["trend_interactive"]["core_keywords"] = [
        {"value": "99", "label": hostile}
    ]
    html = render_competitive_html(trend_context)
    with _browser_page(html) as page:
        dialogs: list[str] = []
        page.on("dialog", lambda dialog: dialogs.append(dialog.message))
        assert page.evaluate("window.__trend_pwned === undefined")
        assert dialogs == []
        labels = page.locator("#trend-core-keyword option").all_text_contents()
        assert any(hostile in label for label in labels)
        page.select_option("#trend-core-keyword", "99")
        # 选中恶意标签后仍以纯文本呈现，脚本未执行
        assert hostile in page.text_content("#trend-active-filters")
        assert page.evaluate("window.__trend_pwned === undefined")
        assert dialogs == []
