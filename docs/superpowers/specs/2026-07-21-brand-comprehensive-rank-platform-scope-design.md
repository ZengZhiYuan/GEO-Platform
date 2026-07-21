# 品牌综合排名平台隔离与组合查询设计

**日期：** 2026-07-21

**分支：** `dev-fix/zzy-average_ranking_calculation`

**状态：** 已确认

**所属模块：** 趋势查询、综合排名聚合、指标快照、历史回填

## 1. 背景

`GET /api/v1/geo-monitoring/projects/{project_id}/trends` 已支持通过
`metric_code=brand_comprehensive_rank` 查询目标品牌或配置竞品的综合排名趋势。
当前实现把综合排名定义为 Run 级预计算序数指标，只读取
`geo_metric_snapshot.platform_code IS NULL` 的整体快照，并显式拒绝
`platform_code` 与 `platform_codes`，因此无法查询单个平台的综合排名趋势。

综合排名不能由各平台名次求和、平均或池化。平台过滤会同时改变：

- 有效 Answer 分母；
- 品牌排名观测次数与排名价值之和；
- 参与排名的全品牌候选集合；
- 最终 competition ranking 名次及 `cohort_size`。

因此，多平台组合排名必须在所选平台的 Answer 全集上重新聚合，不能由已存的
单平台名次二次计算。本设计采用已确认的混合方案：保留整体和单平台快照，只有
显式选择两个及以上平台时实时计算组合排名。

## 2. 目标

- 不传平台过滤时，继续读取 Run 的全平台整体综合排名快照。
- 查询单个平台时，读取该平台的综合排名快照，实现平台隔离。
- 显式选择两个及以上平台时，按所选平台 Answer 全集实时重算综合排名。
- 实时组合结果只用于本次响应，不写入或覆盖 `geo_metric_snapshot`。
- 复用现有全品牌聚合算法、快照表和唯一维度，不新增数据库表或字段。
- 保持 `brand_id` / `brand_ids`、时间过滤、分页、并列排名和可比性元数据的既有语义。
- 历史 Run 通过回填补齐单平台快照，避免功能上线后只有新 Run 可查询。
- 保证同一 Run、同一平台范围的综合排名在竞品分析与趋势接口中口径一致。

## 3. 非目标

- 不删除现有全平台整体综合排名快照。
- 不预计算任意平台子集，也不为平台组合新增快照记录。
- 不把单平台综合名次进行平均、求和、最小值或加权合并。
- 不修改 `rank_score`、`rank_coverage_rate`、competition ranking 或全品牌身份去重算法。
- 不为未知 Provider 品牌保存趋势快照；快照仍只保存目标品牌和配置竞品。
- 不改变非 `brand_comprehensive_rank` 指标的 `platform_scope` 聚合行为。
- 不在本设计阶段修改业务代码、总 API 文档或数据库。

## 4. 方案比较

### 4.1 方案 A：所有综合排名都实时计算

每次趋势查询都从 Answer 和 Provider 品牌排名明细重新聚合，不再保存综合排名快照。

优点：存储逻辑最少，任意过滤条件都能使用同一路径。缺点：常用的整体和单平台趋势
也要按多个历史 Run 重算，查询成本高；历史结果会受到当前计算配置影响；报告和趋势失去
稳定的历史事实来源。

### 4.2 方案 B：预计算所有平台组合

对每个 Run 保存全部非空平台子集的综合排名。

优点：查询全部走快照。缺点：若 Run 有 `P` 个平台，需要保存 `2^P - 1` 种平台范围，
写入量和回填量指数增长；平台组合还无法由当前单值 `platform_code` 维度表达，需要新增
组合键或数据结构。

### 4.3 方案 C：整体与单平台快照，多平台组合实时计算（采用）

每个 Run 保存一个整体快照和每个平台的独立快照；显式选择两个及以上平台时，复用原始
Answer 与 Provider 排名明细实时重算。

优点：固定口径趋势稳定且查询快，任意组合仍然准确；快照规模从指数级降为线性级；现有
快照唯一维度可以直接承载。缺点：多平台组合趋势需要按历史 Run 执行聚合，响应成本高于
快照查询。

采用方案 C。

## 5. 核心口径

### 5.1 排名范围

对任意平台范围 `S`，综合排名必须重新执行一次全品牌聚合：

```text
有效 Answer 集合 = 当前 Run 中 platform_code 属于 S，且 task_status=success、正文非空的 Answer
排名候选集合     = 有效 Answer 中出现有效 effective_rank 的全部 Provider 品牌
                   + 当前项目目标品牌
                   + 当前项目配置竞品
综合排名         = 在上述候选集合中按既有排序键执行 competition ranking
```

单平台 `a` 的排名不是从全平台排名中过滤 `platform_code=a`，而是仅使用平台 `a` 的 Answer
重新计算。组合 `[a,b]` 也不是合并 a、b 两份名次，而是使用 a、b 的 Answer 并集重新计算。

### 5.2 三种计算模式

| 归一化后的平台入参 | 数据来源 | 是否实时计算 | 是否写快照 |
| --- | --- | --- | --- |
| 未传 `platform_code` / `platform_codes` | `platform_code IS NULL` 的整体快照 | 否 | Run 完成时写入 |
| `platform_code=a` | `platform_code=a` 的单平台快照 | 否 | Run 完成时写入 |
| `platform_codes=[a]` | 归一化为单平台 a，读取单平台快照 | 否 | Run 完成时写入 |
| `platform_codes=[a,b,...]`，去重后数量 ≥ 2 | Answer + Provider 品牌排名明细 | 是 | 否 |

显式传入多平台组合时，即使该组合恰好等于某个 Run 的全部平台，也走实时路径。这样可以
避免不同 Run 的实际平台集合不一致时，同一个请求在快照与实时路径之间切换。

### 5.3 参数归一化

- `platform_code` 与 `platform_codes` 继续互斥，同传返回既有错误码 `40065`。
- `platform_codes` 去除重复值后再决定单平台或多平台模式。
- 平台编码去除首尾空白；空字符串按参数校验错误处理，不作为平台编码参与查询。
- 多平台的内部范围键使用排序后的去重编码，保证 `[a,b]` 与 `[b,a,a]` 语义一致。
- `brand_comprehensive_rank` 仍要求 `platform_scope=overall`，否则返回 `40066`。
- `brand_comprehensive_rank` 仍要求 `brand_id` 或 `brand_ids`，否则返回 `40067`。

`platform_scope=overall` 在该指标下表示“对当前所选平台范围返回一条综合排名序列”，不表示
必须使用全部平台。该指标允许 `platform_code` 作为单平台范围过滤，这是相对通用趋势规则的
专用行为，必须在 API 文档中单独说明。

## 6. API 契约

接口路径保持不变：

```text
GET /api/geo-monitoring/projects/{project_id}/trends
GET /api/v1/geo-monitoring/projects/{project_id}/trends
```

### 6.1 请求示例

全平台整体快照：

```text
metric_code=brand_comprehensive_rank
platform_scope=overall
brand_id=10
```

单平台快照：

```text
metric_code=brand_comprehensive_rank
platform_scope=overall
brand_id=10
platform_code=a
```

多平台组合实时计算：

```text
metric_code=brand_comprehensive_rank
platform_scope=overall
brand_id=10
platform_codes=a
platform_codes=b
```

### 6.2 响应约定

- 整体快照：`items[].platform_code = null`。
- 单平台快照：`items[].platform_code = a`。
- 多平台组合：`items[].platform_code = null`，因为结果不属于某一个平台。
- 三种模式均返回 `platform_scope="overall"`。
- `metric_value` 继续表示整数综合名次；不得返回平台名次的平均值。
- `rank_score`、`cohort_size`、`ranking_scope`、`decay_factor`、
  `calculation_version`、`is_comparable` 继续返回。
- 响应保持现有扁平 `items / total / page / page_size` 结构。

本次不新增 `calculation_mode` 或组合键响应字段。调用方可根据请求参数区分整体、单平台和
多平台组合；避免为本次需求扩张通用趋势响应结构。

### 6.3 错误码变化

| 错误码 | 处理 |
| --- | --- |
| `40065` | 保留：`platform_code` 与 `platform_codes` 不能同时传入 |
| `40066` | 保留：综合排名只支持 `platform_scope=overall` |
| `40067` | 保留：综合排名必须指定 `brand_id` 或 `brand_ids` |
| `40068` | 不再由合法的 `platform_code` / `platform_codes` 触发；从当前综合排名契约中废止 |

未知但格式合法的平台编码沿用趋势筛选的既有行为，本次不新增平台存在性错误码：单平台
查询没有匹配快照时返回空 `items`；多平台组合中，没有有效 Answer 的平台不贡献数据，
若全部所选平台均无有效 Answer，则对应 canonical 候选点返回 null 指标；只有部分所选平台
有有效 Answer 时按实际数据计算，但该点 `is_comparable=false`。

## 7. 快照设计

### 7.1 存储维度

继续复用 `geo_metric_snapshot`：

| 快照类型 | `metric_code` | `platform_code` | `prompt_id` | `brand_id` |
| --- | --- | --- | --- | --- |
| 整体 | `brand_comprehensive_rank` | `NULL` | `NULL` | 目标品牌或配置竞品 ID |
| 单平台 | `brand_comprehensive_rank` | 具体平台编码 | `NULL` | 目标品牌或配置竞品 ID |

现有唯一索引已经包含 `project_id + run_id + metric_code + platform_code + prompt_id + brand_id`
的空值归一化维度，因此整体和单平台记录可以共存，无需 Alembic migration。

### 7.2 写入时机

`persist_results` 完成各平台结果持久化后，统一调用综合排名快照写入逻辑：

1. 使用 `platform_codes=None` 聚合并写整体快照。
2. 解析该 Run 的平台编码集合。
3. 对每个平台 `p` 使用 `platform_codes=[p]` 聚合并写单平台快照。
4. 每个范围只保存目标品牌和配置竞品，未知品牌不落快照。
5. 同一 Run 强制重分析时按现有唯一维度幂等更新。

Run 平台集合优先使用 `MonitorRun.platform_codes` 归一化后的去重值；历史 Run 缺失该字段时，
回退到该 Run 的 `Answer.platform_code` 去重集合。无有效 Answer 时聚合结果的
`comprehensive_rank` 为 `null`，沿用现有行为，不写该品牌的排名快照。

### 7.3 快照内容

整体和单平台快照保持相同 `metric_json` 结构：

```text
brand_name
brand_type
ranking_scope = all_observed
rank_score
rank_value_sum
rank_observation_count
rank_denominator
rank_coverage_rate
average_rank
cohort_size
decay_factor
calculation_version
collection_source
```

单平台归属由结构化列 `platform_code` 表达，不在 `metric_json` 中建立第二份事实来源。

### 7.4 软删除

综合排名快照的 stale 清理必须同时覆盖整体和单平台维度：

- 品牌不再属于当前目标品牌或配置竞品时，软删除该 Run 下该品牌的全部综合排名快照。
- 强制重分析后 Run 平台集合减少时，软删除已不属于当前平台集合的单平台快照。
- `platform_code IS NULL` 的整体快照不因平台集合变化被误删，而是由本次重分析幂等更新。

## 8. 多平台实时计算

### 8.1 数据流

```text
trends 请求
  -> 校验 brand_comprehensive_rank 专用参数
  -> 平台编码归一化、去重
  -> 去重后数量 >= 2
  -> 查询符合项目、品牌、时间范围和分页条件的 canonical Run 点
  -> 每个不同 run_id 调用一次 aggregate_all_observed_brand_rankings
  -> platform_codes 使用本次归一化组合
  -> 从全品牌结果映射 brand_id / brand_ids
  -> 组装通用趋势响应
  -> 不写数据库
```

同一页请求多个 `brand_ids` 时，必须按 `run_id` 复用聚合结果，禁止对每个
`run_id × brand_id` 重复计算。

### 8.2 历史计算配置

当前 `aggregate_all_observed_brand_rankings` 直接读取运行时
`settings.RANK_COMPETITIVENESS_DECAY_FACTOR`。多平台趋势重算历史 Run 时不能使用当前配置，
否则修改衰减因子后，同一个历史时间点会因查询时间不同而改变。

实施时应为聚合函数增加可选 `decay_factor` 参数：

- 普通实时分析调用不传时，继续使用当前 settings，保持兼容。
- 多平台历史趋势从该 Run 的整体综合排名快照读取 `metric_json.decay_factor` 并显式传入。
- 缺少整体快照的 Run 不属于 canonical 候选点；已有候选点但缺少合法 `decay_factor` 时，
  不使用当前配置兜底，该点返回 null 指标且 `is_comparable=false`。
- `calculation_version` 必须沿用该 Run 快照版本；当前仅支持版本 `1`。遇到不支持的版本时，
  该点返回 null 指标且 `is_comparable=false`，不使用其它版本算法猜测。

### 8.3 分页与空值

- 候选点仍以 canonical 整体快照确定，保持现有日期过滤、同日去重和分页顺序。
- 在一页候选点内，先按不同 `run_id` 计算，再映射到一个或多个品牌。
- 若所选平台组合在某个 Run 中没有有效 Answer，则该候选点返回
  `metric_value=null`、`rank_score=null`、`cohort_size=0`，而不是伪造名次或从整体快照回退。
- `total` 继续表示符合基础品牌、日期条件的 canonical 趋势点数量，避免实时过滤导致分页总数漂移。

### 8.4 只读约束

多平台组合查询不得：

- 调用 `_save_metric_snapshot`；
- 更新整体或单平台快照；
- 写入组合缓存行；
- 触发历史回填；
- 使用实时结果修正既有报告或竞品分析快照。

## 9. 可比性

### 9.1 整体与单平台快照

继续比较同一品牌、同一平台范围内最新基线的：

```text
prompt_set_version
decay_factor
ranking_scope
calculation_version
```

单平台基线查询必须包含 `MetricSnapshot.platform_code == platform_code`，不能与整体或其它平台
快照混合。

### 9.2 多平台组合

多平台组合的基线范围由归一化后的平台集合确定。同一次请求的所有 Run 使用相同平台范围键；
同时继续比较上述四项元数据。任一 Run 缺少所选平台的有效 Answer 时，该点
`is_comparable=false`。

实时结果不落库，因此可比性只在当前响应中计算，不产生新的历史基线。

## 10. 历史回填

扩展 `backend/scripts/backfill_brand_comprehensive_rank.py`：

- 继续补齐整体快照。
- 对每个目标 Run 的平台集合补齐单平台快照。
- 不生成任何多平台组合快照。
- `dry-run` 统计需分别报告或正确累计整体与单平台计划写入数。
- 连续执行必须幂等，活动快照数量保持稳定。
- `snapshot_at` 继续使用 Run 历史完成时间，不使用回填执行时间。
- 非 `molizhishu` Run、无 Provider 排名能力的 Run 继续跳过。

历史数据上线顺序建议：先部署兼容整体快照的新代码，再执行 dry-run，确认规模后分批回填，
最后开放前端单平台筛选入口。回填未完成期间，单平台趋势允许只返回已有快照，不做隐式实时兜底。

## 11. 代码改动范围

| 文件 | 预期改动 |
| --- | --- |
| `backend/app/geo_monitoring/agents/nodes.py` | 综合排名写入从 overall 扩展为 overall + 单平台；完善 stale 清理 |
| `backend/app/geo_monitoring/services/provider_brand_analysis.py` | 聚合函数支持显式历史 `decay_factor` |
| `backend/app/geo_monitoring/services/dashboard.py` | 参数模式分派、单平台快照读取、多平台实时计算、范围内基线比较 |
| `backend/scripts/backfill_brand_comprehensive_rank.py` | 回填整体与单平台快照，更新 dry-run/写入计数 |
| `backend/tests/geo_monitoring/test_dashboard_api.py` | API 模式矩阵、隔离、组合实时计算、分页与错误码测试 |
| `backend/tests/geo_monitoring/agents/test_graph.py` | 新 Run 整体与单平台快照写入、幂等和 stale 测试 |
| `backend/tests/geo_monitoring/test_brand_comprehensive_rank_backfill.py` | 单平台历史回填与幂等测试 |
| `docs/change-notes/brand-comprehensive-rank-platform-scope.md` | 实施分支记录接口、错误码、回填和测试变化 |

无数据库 migration；不修改前端，除非后续任务明确要求联动。

## 12. 测试设计

### 12.1 快照写入

- 同一 molizhishu Run 包含 a、b 两个平台时，每个配置品牌写入一条整体、a、b 快照。
- 整体、a、b 的 `rank_score`、`cohort_size` 和名次按各自 Answer 范围独立计算。
- 未知 Provider 品牌参与排名但不写快照。
- 强制重分析幂等，不产生重复行。
- 平台从 `[a,b]` 变为 `[a]` 后，b 的旧单平台快照被软删除。
- 非 molizhishu Run 不新增综合排名快照。

### 12.2 趋势读取

- 不传平台过滤只读取 `platform_code IS NULL` 整体快照。
- `platform_code=a` 只读取 a 快照，不混入整体或 b 快照。
- `platform_codes=[a]` 与 `platform_code=a` 返回相同指标点。
- `platform_code` 与 `platform_codes` 同传返回 `40065`。
- `platform_scope!=overall` 返回 `40066`。
- 未传品牌维度返回 `40067`。
- 合法平台过滤不再返回 `40068`。

### 12.3 多平台组合

- `[a,b]` 使用 a+b 的 Answer 全集重新计算，结果不等于 a、b 名次的算术平均。
- `[a,b]` 与 `[b,a,a]` 返回相同结果。
- 请求前后快照表行数和内容不变，证明实时路径只读。
- 多品牌查询在同一个 Run 只调用一次全品牌聚合。
- 历史 Run 使用快照记录的 `decay_factor`，修改当前 settings 不改变历史组合结果。
- 某 Run 在所选组合内无有效 Answer 时返回 null 点，不回退整体名次。
- 同日多 Run、时间范围、分页和 `is_comparable` 维持既有规则。

### 12.4 回填

- dry-run 不写库，计划数量包含整体和所有单平台记录。
- 非 dry-run 生成整体与单平台快照。
- 连续执行两次，活动快照数量和内容稳定。
- 历史 Run 平台字段缺失时可从 Answer 平台集合回退。
- 不生成 `[a,b]` 等组合快照。

## 13. 性能与风险

### 13.1 写入与存储

若 Run 有 `P` 个平台、项目有 `B` 个配置品牌，综合排名快照上限由原来的约 `B` 条变为
约 `(P + 1) × B` 条，线性增长。现有唯一索引与趋势索引已经包含 `platform_code`，预计无需
数据库结构调整。

### 13.2 查询成本

整体和单平台仍为普通快照查询。多平台组合需要对当前页每个不同 Run 执行全品牌聚合，
成本与页内 Run 数、有效 Answer 数及 Provider 排名行数相关。首版通过以下方式控制：

- 只计算当前分页候选 Run；
- 多品牌共享同一 Run 聚合结果；
- 复用现有 SQL 直方图聚合，不加载全部 ORM 排名行；
- 不进行写穿缓存或组合快照扩张。

专项测试应加入聚合调用次数断言。若生产监控显示组合查询仍过慢，再独立评估短期只读缓存，
不得预先引入持久化组合维度。

### 13.3 主要风险

| 风险 | 控制措施 |
| --- | --- |
| 把多平台名次做平均 | 所有组合统一调用全品牌聚合函数；加入反例测试 |
| 历史结果受当前衰减因子影响 | 从 Run 整体快照读取并显式传入 `decay_factor` |
| 单平台快照与整体快照串读 | 查询和基线条件都包含明确的 `platform_code` 空值/等值条件 |
| 多品牌导致重复聚合 | 按 `run_id` 缓存本次请求内的聚合结果 |
| 查询意外写库 | 只读事务约束及请求前后快照不变测试 |
| 历史单平台趋势缺口 | 提供 dry-run、批量、幂等回填，不做隐式兜底 |
| 快照 stale 清理遗漏平台维度 | 同时按活动品牌集合和 Run 平台集合清理 |

## 14. 文档与发布影响

实施时必须新增功能分支 change-note，并在集成阶段同步：

- `docs/API接口文档.md`：更新 `brand_comprehensive_rank` 的平台参数矩阵、响应
  `platform_code` 语义及错误码 `40068` 的废止。
- `docs/原型功能_API映射整合精简版.md`：说明综合排名趋势支持整体、单平台和多平台组合。
- `docs/采集任务生命周期说明.md`：分析收尾写入整体与单平台综合排名快照。
- `docs/change-notes/_integration-log.md`：在集成分支登记同步结果。

无需修改 README、环境变量、Docker 或部署配置；需要在发布操作说明中记录历史回填命令和
回填完成情况。

## 15. 验收标准

- 同一 Run 的整体、a、b 单平台综合排名均有独立快照且口径正确。
- `platform_code=a` 查询只返回 a 的排名，不再返回 `40068`。
- `platform_codes=[a]` 复用 a 快照，不执行实时聚合。
- `platform_codes=[a,b]` 按 a+b Answer 全集实时重排，不读取 a、b 名次进行二次计算。
- 多平台实时结果不写入、更新或删除任何快照。
- 全平台整体趋势保持现有结果和历史兼容性。
- 历史组合重算使用对应 Run 的 `decay_factor` 和计算版本。
- 回填脚本补齐历史整体与单平台快照，支持 dry-run、批量和幂等执行。
- API、Agent 持久化、回填专项测试通过，GEO 相关回归无新增失败。
- 实施源码验收后 CodeGraph 状态已同步。
