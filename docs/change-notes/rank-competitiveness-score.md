# 排名竞争力得分

## 背景

`average_rank` 保留“被提及时平均排名”语义，即仅在品牌获得有效排名的回答上求条件平均；新增覆盖率校正的 `rank_score`，避免低覆盖品牌仅凭少量高位排名占据综合榜首（10 条中 1 条第 1 的品牌旧口径得 1.0，会排在 10 条中 9 条第 2 的品牌之前）。

> 本分支在已合入倒数排名实现（`1/rank`）的基础上，**替换**为指数排名价值公式 `u(r)=p**(r-1)`，并接入 Nacos/Settings 配置体系提供衰减因子 `p`。旧倒数排名分子字段（现更名为 `rank_value_sum`）、`1/rank` 计算与旧口径描述均已移除，不保留双写或兼容 fallback；旧开发快照需要重新执行分析生成。

## 计算口径

对每条有效回答，有正整数排名时贡献指数排名价值 `u(r) = p ** (r - 1)`，无排名时贡献 `0`：

```text
rank_value_sum   = sum(p ** (rank_i - 1))     # 仅正整数排名计入
observation_count = 获得有效排名的回答数 O
coverage_rate     = O / N                      # N 为有效回答数
rank_score        = rank_value_sum / N
```

- 衰减因子 `p` 默认 `Decimal("0.65")`，合法范围 `Decimal("0.5") < p < Decimal("1")`。
- 第 1 名价值 `p**0 = 1`，第 2 名 `p**1 = 0.65`，第 3 名 `p**2 = 0.4225`，第 5 名 `p**4 ≈ 0.178506`。
- 无有效回答：`rank_score=null`、`coverage_rate=null`、`observation_count=0`。
- 有有效回答但无排名：`rank_score="0.000000"`、`coverage_rate="0.0000"`、`observation_count=0`。
- `null` 与 `0` 严格区分，不得混淆。

排名来源沿用现有边界：本地来源使用相对 `first_position`；模力指数（`collection_source=molizhishu`）使用 provider `effective_rank`，缺失时贡献 `0`，不回退本地字符位置。provider 有效 `effective_rank` 即使本地 `is_mentioned` 不一致也按排名观测处理，因此 `coverage_rate` 与 `mention_rate` 允许不同。

精度：`rank_value_sum`、`rank_score` 使用 `Decimal`，按 `0.000001`、`ROUND_HALF_UP` 量化；`coverage_rate` 沿用比率精度。所有计算必须使用 `Decimal`，禁止 `float` 参与确定性计算。跨平台聚合累计未量化的分子与有效回答分母，仅在最终输出量化，避免平台级四舍五入叠加；禁止把 `Decimal` 分子转换成 `int`。

## 配置设计

衰减因子 `p` 通过项目现有 Settings/Nacos 配置体系提供，**不新增 Nacos 客户端或平行配置模块**：

1. `backend/app/core/config.py` 的 `Settings` 新增：

   ```python
   RANK_COMPETITIVENESS_DECAY_FACTOR: Decimal = Field(
       default=Decimal("0.65"),
       gt=Decimal("0.5"),
       lt=Decimal("1"),
   )
   ```

2. 配置来源优先级与其它业务键一致：`Nacos > 进程环境变量 > .env > 默认值`。

3. Nacos properties 示例：`RANK_COMPETITIVENESS_DECAY_FACTOR=0.65`。

4. 非法字符串、`0.5`、`0`、`1` 或越界值在 Settings 初始化时 fail-fast（ValidationError）。

5. `runtime_summary()` 新增非敏感分析配置摘要，使用字符串输出 Decimal：

   ```json
   "analysis": { "rank_competitiveness_decay_factor": "0.65" }
   ```

6. Nacos 配置只在应用启动时加载并由 Settings 缓存；修改 Nacos 后需要**重启 API、worker 和 scheduler**，不实现热更新或 Nacos listener。

## 代码结构

- `analysis/brands.py` 的纯函数 `compute_rank_competitiveness(answers, brand_id, *, decay_factor)` 通过参数显式接收 `decay_factor`，不依赖全局 Settings，也不在函数默认参数中重复业务默认值。
- `compute_brand_metrics_rows`、`compute_target_extended_metrics`、`compute_platform_metrics` 均增加 `decay_factor` 参数并在调用链中显式传递同一个 `p`。
- API/worker/service 边界（`agents/nodes.py`、`services/competitor_analysis.py`、`services/dashboard.py`）从 `settings.RANK_COMPETITIVENESS_DECAY_FACTOR` 取得值后传入分析链路。

## API 变化（加法式契约）

接口路径不变：`GET /api/geo-monitoring/projects/{project_id}/competitor-analysis`，兼容前缀 `/api/v1/geo-monitoring` 行为一致。

- `data.kpis` 新增 `rank_score`、`rank_observation_count`、`rank_coverage_rate`；`average_rank` 字段保留，展示名改为“被提及时平均排名”。
- `data.boards.*[]` 每行新增同名字段。
- `data.boards` 新增 `rank_competitiveness` 主榜单，按 `rank_score` 降序稳定排序（非空在前、同分依次按覆盖率、提及率、观测数、提及次数、平均排名、`brand_id`）；`rank_score=0` 排在 `null` 之前。
- 原 `boards.average_rank` 保留，作为“出现时排得是否靠前”的条件排名诊断视图。
- `dashboard/overview` KPI 与 `competitor_preview.boards.rank_competitiveness`（预览前 5 条）同步新增。
- `/trends` 支持 `metric_code=brand_rank_score`；`platform_scope=overall` 按快照分子、分母池化，且必须用 `Decimal` 除法，禁止对排名价值分子执行 `int()` 截断；趋势序列携带 `decay_factor`，不同 `prompt_set_version` 或不同 `decay_factor` 不进入同一可比趋势；历史无快照日期保持空值，不补零。
- `GET /projects/{project_id}/dashboard` 的 `summary.metrics` 同样按 `Decimal` 聚合 `brand_rank_score` 的排名价值小数分子，且参与聚合的平台快照 `decay_factor` 必须一致，不一致时按现有错误处理模式返回业务错误（`code=40064`），明确暴露数据不一致，禁止直接相加。

空载响应：`kpis.rank_score=null`、`kpis.rank_observation_count=0`、`kpis.rank_coverage_rate=null`、`boards.rank_competitiveness=[]`。

## 字段与持久化

将旧倒数排名分子字段（现更名为 `rank_value_sum`）同步到所有代码、序列化、测试和文档。`RankCompetitivenessMetric` 同时保存实际使用的 `decay_factor: Decimal`。

继续复用 `geo_metric_snapshot`，不新增数据库列、不新增 `brand_rank_score_v2`、无 Alembic migration：

- 平台级快照 `brand_id=null`；品牌维度快照 `brand_id=品牌 ID`。
- `metric_code` 仍为 `brand_rank_score`。
- `numerator=rank_value_sum`（受 `Numeric(18,4)` 列能力按 4 位持久化）、`denominator=有效回答数 N`、`metric_value=rank_score`（6 位）。
- `metric_json` 保存 `rank_value_sum`、`observation_count`、`denominator`、`coverage_rate`、`score`、`decay_factor`。
- 每个 `PlatformAnalysis.summary_json` 和 `MetricSnapshot.metric_json` 都保存实际使用的 `decay_factor`。

所有跨平台聚合必须使用 `sum(rank_value_sum) / sum(denominator)`，禁止平均各平台 `metric_value`，禁止把 `Decimal` 分子转换成 `int`。

## 可比性与参数变化

`p` 可配置后，不同运行可能使用不同 `p`，必须防止静默混算：

- 每个 `PlatformAnalysis.summary_json` 和 `MetricSnapshot.metric_json` 都保存实际使用的 `decay_factor`。
- 竞品分析：所有选中平台快照都含 `rank_value_sum` 且 `decay_factor` 一致时按分子/分母池化；任一平台缺少字段或 `decay_factor` 不一致时对整个筛选范围一次性加载答案并重算（统一使用当前 `p`），禁止新旧口径或不同 `p` 混合产生近似值。`_merge_rank_competitiveness` 在合并时防御性校验 `decay_factor` 一致，不一致跳过该行，不静默相加。
- 数据大盘 `summary.metrics` 聚合 `brand_rank_score` 时若平台快照 `decay_factor` 不一致，返回业务错误 `code=40064` 明确暴露，不直接相加。
- 趋势 `/trends` 复用现有 `prompt_set_version` 可比性机制并把 `decay_factor` 纳入判断：每个趋势点携带 `decay_factor`，不同 `p` 的点不得标记为可比较（消费方据此区分）。
- competitor-analysis 的缓存聚合和时间筛选重算必须使用同一 `p`；旧 summary 缺少 `rank_value_sum` 或 `decay_factor` 时走已有整组答案重算路径。

当前公式尚处于未提交功能分支，不增加旧倒数排名分子字段的长期兼容层；旧开发快照需要重新执行分析生成。

## 原型影响

竞品分析默认综合榜改用 `boards.rank_competitiveness`；平均排名榜保留为条件排名诊断视图。数据大盘预览与 HTML / PDF / Markdown 三种报告同步新增“排名竞争力”“排名覆盖率”“排名观测数”列，并将原“平均排名”展示名改为“被提及时平均排名”。报告品牌排名行按分子/分母池化（非简单跨平台平均），综合顺序优先 `rank_score`，同时展示被提及时平均排名作为条件排名解释；参与平台的 `decay_factor` 不一致时，报告将该品牌的 `rank_score` 降级为空（不输出混算值），覆盖率与观测数与 `p` 无关仍正常展示。

## 测试

实现阶段专项与回归均通过：

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\test_config.py
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\analysis\test_brands.py
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\analysis\test_metrics.py
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_competitor_analysis_api.py
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_dashboard_api.py
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\reports --basetemp .pytest-tmp
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring --basetemp .pytest-tmp
```

覆盖：配置（默认 0.65、进程环境变量覆盖、Nacos 覆盖进程环境变量、`"0.70"` 解析、非法/越界 fail-fast、runtime_summary 字符串输出、mock Nacos provider）；纯函数（指数衰减值第 3/5 名、低覆盖第 1 vs 高覆盖第 2、null/0 区分、`observation_count`/`coverage_rate` 不受 p 影响、p=0.70 覆盖、无 float 污染、模力指数不回退本地排名）；平台级与品牌级快照写入与幂等；竞品跨平台池化与稳定排序、不同 p 触发整组答案重算；大盘 KPI 与整体趋势 Decimal 安全聚合及 `decay_factor` 不一致返回业务错误；趋势点携带 `decay_factor`；三格式报告池化值与文案。

## 其他影响

- `.env.example` 新增 `RANK_COMPETITIVENESS_DECAY_FACTOR=0.65` 及说明（合法范围 0.5 < p < 1，修改后需重启进程，p 变化影响历史可比性）。
- README 受影响配置说明同步更新。
- 无 Alembic migration；不影响采集生命周期、Docker 或部署配置。
- 本分支不直接修改 `docs/API接口文档.md` 与 `docs/原型功能_API映射整合精简版.md`，待合入 `test` 文档集成分支后统一同步并登记 `docs/change-notes/_integration-log.md`。
