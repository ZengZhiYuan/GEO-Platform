# 品牌提及次数同品牌内重叠命中去重

- 分支：`feat/geo-page-analytics`
- 涉及口径字段：`mention_count`（以及派生的 `first_position`）
- 计算入口：`backend/app/geo_monitoring/services/brand_matcher.py::match_brands_in_text`

## 背景

`match_brands_in_text()` 原先把品牌名和各启用别名（`exact` / `contains` / `context`）的命中位置逐个累加为 `mention_count`，未对同一品牌内部的命中区间做重叠合并。当短词落在长词内部时会被重复计数。

典型场景：目标品牌「杭州宋城」启用别名「宋城」「宋城千古情」，正文出现 2 次「宋城千古情」时：

- 「宋城」命中 2 次（落在「宋城千古情」内部）
- 「宋城千古情」命中 2 次
- 旧口径 `mention_count = 4`（重复计数）

## 行为变更

1. **同一品牌内部**，不同匹配模式若命中区间相互重叠，`mention_count` 只计一次：
   - 优先保留更长的命中区间；长度相同时按更早出现稳定保留。
   - 贪心策略：按区间长度降序、起始升序选择互不重叠的区间。
2. **不同品牌之间互不去重**，每个品牌各自独立按上述规则统计。
3. `first_position` 取该品牌**所有原始命中区间**的最早起始位置（不受去重影响），与去重前口径一致；避免短词早于长词的部分重叠场景把首次出现位置推迟、进而扭曲本地排名。
4. `context_json.matched_terms` 仍记录所有曾命中的词（去重不影响该列表，保留既有行为）。

修复后上述示例：`mention_count = 2`（每次「宋城千古情」只算 1 次）。

## 受影响接口 / 字段

`mention_count` 由采集分析阶段计算并落库到 `geo_answer_brand_result.mention_count`，经由以下出口暴露，口径随之变化（字段名、类型不变）：

- `GET /api/geo-monitoring/projects/{project_id}/conversation-questions/{prompt_id}/answers` → `data.items[].brand_results[].mention_count`
- 品牌指标 / 大盘 / 竞品分析等聚合 `mention_count` 的接口（聚合口径不变，仅单条 `mention_count` 取值更准确）

## 数据兼容

- 不新增数据库表或字段，**无 Alembic 迁移**。
- `mention_count` 在采集分析时一次性计算并持久化：**历史已落库数据保持旧值**，不会自动重算；本次修复仅影响修复后新发起的采集 / 分析结果。
- 如需修正历史数据，需对历史回答重新触发品牌匹配（不在本次改动范围）。

## 相关测试

新增 `backend/tests/geo_monitoring/services/test_brand_matcher.py`，覆盖：

- 品牌名包含短别名（「杭州宋城」+「宋城」）正文出现一次全称 → `mention_count = 1`
- 「宋城千古情」同时命中「宋城」「宋城千古情」→ `mention_count = 1`
- 两次「宋城千古情」→ `mention_count = 2`（旧口径为 4）
- 独立的「宋城」与另一次「宋城千古情」不重叠 → `mention_count = 2`
- `matched_terms` 仍反映所有曾命中的词
- 不同品牌之间互不去重
- 部分重叠（短词早于长词）时 `first_position` 仍取最早原始命中位置，不被去重推迟

```powershell
backend\.venv\Scripts\python.exe -m pytest backend/tests/geo_monitoring/services/test_brand_matcher.py -v
```

结果：`7 passed`。全量 `backend/tests/geo_monitoring` 回归 `965 passed`。

## 其他文档影响

- 采集任务生命周期：无
- README：无
- `.env.example`：无
- 部署文档：无
- `docs/API接口文档.md`、`docs/原型功能_API映射整合精简版.md`：由集成阶段统一同步 `mention_count` 口径，本分支不直接修改
