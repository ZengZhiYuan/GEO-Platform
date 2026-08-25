# 二期竞争周期报告展示修复（口径行 / 百分比 / 方向 / 作品引用排序）

## 变更摘要

`competitive_periodic_v2` 周期报告（HTML / PDF 同源渲染）页面展示修复四项：

1. **删除封面口径调试行**：封面不再输出「平台：N 个平台端点　·　Prompt 集：M　·　
   time-window compatible cohort via resolve_observation_scope(end_exclusive=True)」。
   `data_scope.selection_rule` 字段保留（快照持久化与审计用），仅移除模板展示。

2. **环比变化文本与方向修复**：率指标环比由「-6.72 个百分点」改为「-6.72%」（
   `_change_text` rate 分支）；修复负值变化方向显示为「持平」的 bug——封面 KPI
   徽章（delta-down）、1.1 变化列（v-down）、1.1 方向列（下降）均识别 `-` 前缀；
   竞品差距句「落后 X 个百分点」同步改为「落后 X%」；封面叙述不再输出
   「环比-6.72%」式裸符号，按方向输出「环比下降 / 上升 X%」。

3. **率指标百分比展示**：1.3 分平台快照（提及率 / 首位 / Top3 / Top10 / SOV）与
   1.4 竞品对比（提及率 / 首位）由小数（0.5）改为百分比（50%）展示。实现为模板
   `pct` filter（v2 Jinja 环境注册，复用 context `_fmt_percent` 口径，整百输出
   `100%` 非科学计数）；context 原始小数率值不变，第 3 章 LLM 事实包不受影响。
   2.1 引用率已是百分比格式，保持不变。

4. **第 2 章作品引用补查日汇总表并按引用次数排序**：作品明细引用计数由仅查
   `geo_work_citation_event` 扩展为同时聚合 `geo_work_citation_daily`（
   stat_date 落在计算窗口内，项目本地日期），两者取较大值合并（绝不累加，
   防御单表数据缺失），平台并集去重；作品明细按引用次数降序排列（并列按发布
   时间降序、id 升序），有引用次数的作品排在前面。概览总计数与发布来源统计
   自动随合并计数更新。

## 影响范围

- 展示契约：报告封面、1.1 / 1.3 / 1.4 表格、封面叙述、2.3 作品明细。
- 无接口、无数据库结构、无配置变化；`data_scope.selection_rule` 快照字段不变。
- 第 3 章 LLM 事实包读取的原始率值保持小数，不受百分比展示影响。

## 测试

- `backend/tests/geo_monitoring/reports/test_competitive_periodic_context.py`：
  `_change_text` 百分比格式、叙述方向词、竞品差距句 `%`。
- `backend/tests/geo_monitoring/reports/test_competitive_periodic_html.py`：
  封面无调试行、率列百分比、负值变化方向（v-down / 下降 / delta-down）。
- `backend/tests/geo_monitoring/reports/test_competitive_periodic_work_citations.py`：
  作品明细按引用次数降序、daily 与 event 合并取较大值、仅 daily 有数据时也能出数。
- 专项回归：`backend/tests/geo_monitoring/reports` 400 项全绿；
  `backend/tests/geo_monitoring` 全量 2142 通过（2 项既有失败与本次无关：
  `test_work_citation_tracking_api.py` 导入模板下载校验，基线同样失败）。

## 生命周期 / 部署影响

无。模板与 context 随代码发布，无需迁移或运维动作。
