# 二期周报第 1.2 节趋势图跨缺口平滑曲线

日期：2026-09-21（分支 `dev-fix/zzy-update_work_report_template`）

## 变更摘要

1. 第 1.2 节交互趋势图由直线段折线改为**单调三次曲线**（Fritsch–Carlson 插值）：
   曲线逐点穿过观测点且处处平滑；
2. 缺失监测日不再断开曲线：空点被跳过，相邻两个有数据的自然日以一段更长的平滑
   曲线相连，整条曲线为单条连续路径；
3. 横轴仍是冻结 scope 内最早到最晚 Run 日的连续自然日，空点继续占位，缺口在图上
   表现为「一段更长的连线」而不是被压缩的日距；
4. 曲线**不越出观测值域**：局部极值处切线取 0、相邻区间切线受限（Fritsch–Carlson
   约束），因此不会像朴素 Catmull-Rom 那样在陡升急跌处冲出观测范围、凭空画出未
   监测到的峰谷；
5. 空点仍不绘制圆点、不参与 Y 轴缩放、不补 `0`、不插值；tooltip 字段与总体对比
   口径完全不变；
6. 动机：项目监测频率可能为两日一次，原「缺口即断线」会让周报趋势图碎裂成多段
   短线，无法读出整体趋势。

## 契约变化

- 报告 HTML：`#trend-chart` 折线路径由「缺口处拆成多条子路径的折线」改为单条连续
  三次曲线路径（`d` 中 `M` 只出现一次，后续为 `C` 段）；圆点、分隔虚线、Y 轴刻度
  与打印规则不变。
- 趋势数据集 `series_by_filter` **不变**：缺日仍是 `value: null` 的点，仍不补 `0`、
  不插值（缺口语义保留在数据层，仅渲染层改为平滑连线）。
- HTTP API 无变化：无新增字段、无错误码变化、无请求/响应结构变化。
- 打印与 PDF 不变：打印 CSS 隐藏 `#trend-chart`、改显无脚本静态表，缺日仍显示 `—`。
- 报告体积与渲染成本不变：曲线在浏览器内由已下发的点序列计算，未新增 JSON 字段。

## 原型影响

- 无页面覆盖变化，仅报告 HTML 内联趋势图的连线与平滑方式。

## 测试

- `backend/tests/geo_monitoring/reports/test_competitive_periodic_html_interaction.py`：
  - `test_null_points_keep_smooth_line_continuous_and_have_no_dot`（真实浏览器断言单条
    子路径、`C` 段数与观测点数一致、路径中无 `L`、曲线逐点穿过圆点坐标、跨缺口段为
    常规日距的 2 倍，且缺日无圆点）；
  - `test_smooth_curve_stays_within_observed_points`（**不越界护栏**：用 `getPointAtLength`
    采样 400 点，断言曲线 y 始终落在观测点 y 值域内。已验证该护栏有效：临时换成朴素
    Catmull-Rom 后曲线冲到 y=-2.45 而实测最高点为 y=18，测试失败）；
- `backend/tests/geo_monitoring/reports/test_report_trend_dataset.py`：缺日仍为 `null`
  点、不补 `0`（断言未变，仅同步注释）；
- `backend/tests/geo_monitoring/reports/test_competitive_periodic_html.py`：静态表缺日
  显示 `—` 的断言不受影响。

## 生命周期 / 部署影响

- 无数据库迁移，无新增配置项，无新增依赖（报告仍为自包含 HTML，不引入 CDN 或图表库，
  曲线算法内联在模板内）。
- 报告为生成时渲染：历史已生成的 HTML / PDF 不受影响，重新生成（或强制再生）
  后生效。
- 本变更按用户要求**取代** `docs/superpowers/plans/2026-09-17-periodic-html-report-fresh-regeneration.md`
  第 5.3 节原「数据缺口保留 `null` 并断线；不能跳过空点后跨缺口连接」的约束
  （该约束已在该计划中标注修订）。
