# 品牌正负面情感出现率分母调整 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 将品牌正负面情感出现率改为基于“实际提及目标品牌的有效回答”计算，使没有品牌导向提示词的项目也能展示品牌情感表现。

**Architecture:** 复用 ObservationScope、Metric Registry 与 Metric Engine，在现有情感 SQL 聚合中按指标定义区分样本池；overview 与 trend 共用新口径。保留六类结果分布的原有诊断语义，显式返回出现率样本与质量信息；不增加采集或情感分析流程。

**Tech Stack:** Python、SQLAlchemy 2.0、FastAPI / Pydantic、pytest（SQLite、Fake LLM）。

**Spec:** 本文“评估与口径约定”是本次设计依据；评审修订后已于 2026-10-22 完成业务代码、自动化测试与局部文档实施，验证记录见文末。

## Global Constraints

- 使用当前分支 `dev-fix/zzy-update_sentiment_rate_calculate_scope`；未经用户明确要求，不创建、切换、合并、提交、推送分支或创建 PR。
- 统计指标由 SQL / Python 确定性计算；复用 Run 冻结的目标品牌事实，不按当前品牌文本重新识别历史回答。
- 保留项目、租户、平台、Prompt、日期、Run 兼容性与完整性过滤；趋势限定同一 Prompt 集版本。
- Python / pytest 命令必须使用 `backend/.venv` 显式可执行文件；测试不调用真实 Provider 或 LLM。
- 当前分支不直接修改监测侧两份总文档；实施时新增 change-note，由后续集成同步。
- 不扩大至前端、其他情感指标、品牌得分或报告改造；接口新增字段需以 Pydantic schema 校验。

## Review Focus

- 全部 Prompt 为自然问题，回答有品牌提及且至少一条情感分析可用：出现率必须有值，不能依赖品牌导向样本数；旧顶层诊断状态不得隐藏新出现率。
- 同一 Prompt 跨平台、跨 Run 和回答内重复提及：按 Observation 去重计数，不按唯一 Prompt 或品牌文本次数计算。
- 品牌识别失败与情感分析失败必须区分；前者不能推断为未提及，后者不得从已确认提及分母剔除；全部情感不可用时出现率必须为空，精确计数不得由覆盖率反推。
- 六类结果分布与正负出现率混合请求时必须各用各的分母；自然样本不能污染原有诊断统计。
- 新旧读取算法与历史事实版本必须分开；旧事实允许按新公式重算，不因只读算法升级强制重新采集。

## 评估与口径约定

### 1. 结论及当前事实

调整合理。原指标回答的是“品牌导向有效回答中，观察到正面或负面评价的比例”；新指标回答的是“实际提及目标品牌的有效回答中，观察到正面或负面评价的比例”。新口径更适合评价品牌被 AI 提及后的情感表现，也能覆盖无品牌导向 Prompt 的项目。

“提及品牌的问题数量”在本方案中精确定义为**回答实际提及目标品牌的有效回答数量**。提示词本身是否写了品牌名，不决定是否入池。一个 Prompt 在两个平台各有一条回答，应计作两个样本；回答内出现品牌多次，只计一个样本。只提及竞品的回答不计入目标品牌分母。

截至本方案形成时，已核对当前代码与同模块测试：

| 位置 | 当前行为 | 对方案的影响 |
| --- | --- | --- |
| `backend/app/geo_monitoring/analysis/metric_registry.py:235-251` | 两个 presence 指标样本池均为 `brand_directed_valid`，指标定义版本为 1 | 仅这两个定义改池并升级版本 |
| `backend/app/geo_monitoring/services/metric_engine.py:_sql_sentiment_metrics` | SQL 固定筛选品牌导向有效回答，六类 outcome 与 presence 共用分母 | 需要按指标样本池分组执行，不能只改返回值中的分母 |
| `backend/app/geo_monitoring/services/brand_sentiment.py:extract_observation_brand_sentiments_for_run` | 已按实际提及的品牌事实提取；模力指数只处理目标品牌，其他来源走现有 LLM 路径；不依赖 `contains_brand=true` | 此次无需扩大提取范围或新增 LLM 调用 |
| 同文件 `get_brand_sentiment_overview` / `get_brand_sentiment_trend` | 共用 Metric Engine；趋势按天归并符合条件的 Run | 两个接口同步采用新公式 |
| `backend/app/geo_monitoring/services/metric_engine.py:_quality_from_counts` | 当前只提供 brand analyzer coverage | 不能直接声称现有 `sentiment_coverage_rate` 能表达新样本池的情感覆盖率 |
| `backend/app/geo_monitoring/analysis/metric_registry.py:compute_metric_definition_fingerprint` | 指纹仅覆盖竞品指标定义 | 不能认为修改情感定义会自动改变该指纹 |

当前 API 文档 §20 仍有“仅品牌导向提取”等旧描述，与当前提取实现不一致。实施 change-note 应明确这项差异，集成时修正文档，不为迎合旧文档恢复旧提取限制。当前生命周期入口实际为 `docs/geo-monitor/分析任务生命周期说明.md` 和 `docs/geo-monitor/采集任务生命周期说明.md`。

### 2. 新公式

令 S 为同一 ObservationScope 下的回答集合，必须同时满足：

1. `Observation.status == 'success'` 且 `Observation.is_valid == true`。
2. Observation 级 `brand` 分析状态为 `success`。
3. 对应 Run 冻结的 `RunBrandScope.brand_role == 'target'`，且其 `ObservationBrand.is_mentioned == true`。

不筛选 `Observation.contains_brand`，不重新匹配 Prompt 或回答文本。

```text
D = count(distinct S.observation_id)
P = S 中 sentiment 分析成功且 sentiment_label 属于 positive / mixed 的回答数
N = S 中 sentiment 分析成功且 sentiment_label 属于 negative / mixed 的回答数
K = S 中 sentiment 分析成功且标签属于 positive / neutral / negative / mixed 的回答数

正面出现率 = P / D（D > 0 且 K > 0 时）；否则 null
负面出现率 = N / D（D > 0 且 K > 0 时）；否则 null
情感分析覆盖率 = K / D
情感不可用回答数 = D - K
```

- 分母为 0：两个出现率与覆盖率返回 `null`，计数为 0，出现率质量状态为 `unavailable`。
- D>0 且 K=0：两个出现率返回 `null`，覆盖率返回 `"0.0000"`，出现率质量状态为 `unavailable`；保留提及数 D、已分析数 0、不可用数 D，不能将“完全没有可用情感结果”展示成 0%。这只是指标可用性规则，不将分母 D 改为 K。
- D>0 且 K>0、对应分子为 0：返回 decimal 字符串 `"0.0000"`，表示可用分析样本中未观察到该方向；部分情感不可用时仍以 D 为分母并展示覆盖率。
- `mixed` 同时计入 P、N，两者相加可能超过 100%，不能作为互斥饼图占比。
- 同一回答有多条同向短语只计一次。沿用品牌级 `sentiment_label` 与分析状态，不直接 count 短语；合法 Provider 标签可在无短语时存在，仍按标签计入。
- 已确认提及但情感失败、缺失或未完成：保留在 D，排除出 P、N、K；0<K<D 时标记 `incomplete`，K=0 时按完全不可用规则处理。
- brand 分析未成功：无法可靠判断是否提及，不进入 D，以既有品牌分析覆盖率暴露缺口；K>0 时标记 `incomplete`，D=0 或 K=0 时 `unavailable` 优先。不能将品牌识别失败归入中性或确定未提及。聚合结果是已确认品牌提及样本上的观测出现率。
- 品牌分析成功却缺少目标品牌事实，或出现非法情感枚举：保留现有完整性异常，不通过新 WHERE 条件静默隐藏。
- 多平台、多 Run、每天的结果先合并计数再相除，不平均各平台或各 Run 比率。

例如：100 条有效回答全部来自自然问题，其中 20 条提及目标品牌；10 条纯正面、3 条纯负面、2 条 mixed、3 条中性、2 条情感失败。正面出现率为 `12/20=60%`，负面出现率为 `5/20=25%`，覆盖率为 `18/20=90%`。原口径在此项目没有品牌导向分母，返回 `null`。

#### 原始计数传递契约

在 `metric_engine.py` 新增只读内部数据类 `SentimentSampleStats`，字段为 `mentioned_answer_count: int`（D）、`analyzed_answer_count: int`（K）、`unavailable_answer_count: int`（D-K）。在现有 `MetricAggregate` 末尾添加默认可空字段 `sentiment_sample_stats: SentimentSampleStats | None = None`，保持现有构造调用兼容。此对象只承载读取期统计，不建表、不落库。

- 同一 SQL 聚合得到原始整数计数后，先生成 `SentimentSampleStats`，再由计数计算比率；不得从覆盖率、出现率或四舍五入后的字符串反推整数。
- 两个 presence aggregate 在相同 group_key 下携带相同统计对象；空 scope 或零提及时也携带三个计数均为 0 的对象。六类 outcome 及其他指标的新增字段保持 `None`。
- 对 presence 保证 `0 <= K <= D`、`unavailable_answer_count == D-K`；D>0 时 aggregate.denominator 为 D（即使 K=0 仍保留 D），D=0 时沿用现有 denominator=None；numerator 始终保留精确 P 或 N。K=0 时仅 metric_value=None、data_status=unavailable，不能清零或丢弃实际分母。
- 服务层从统计对象直接映射接口计数；`quality.analyzer_coverage['sentiment']` 由同一 K/D 计算，旧 brand coverage 保持原义。API 不再查库，不从 P、N 推导 K（mixed 重叠且中性样本不在 P、N 中）。
- 必须覆盖 D=3、K=1 的计数精度测试：接口计数仍为 1、不可用数为 2，序列化覆盖率为 `"0.3333"`；不可使用 `int(coverage * D)` 还原计数。

### 3. 六类结果分布的边界

本次只调整两个 presence 指标。`positive / neutral / negative / mixed / not_mentioned / unavailable` 六类 outcome，以及其原有分母和 `brand_directed_answer_count` 保持不变。它们继续用于品牌导向问题的诊断；新 presence 用于品牌实际提及后的情感表现。

原因：将六类统计全部套用“已提及”分母，会使 `not_mentioned` 无法保留原有含义；直接删除该类或把所有六类改为全量有效回答属于额外产品变更。新出现率不得通过六类旧分子拼装，必须在自己的样本池上重算。overview 的六类统计在无品牌导向问题时可以为空，而新的正负出现率仍可有值。

### 4. 接口与版本约定

保留接口路径、筛选参数和既有正负出现率字段：

- overview：`sentiment_positive_presence_rate` / `sentiment_negative_presence_rate`。
- trend：`items[].positive_rate` / `items[].negative_rate`。

overview 的 `data` 与 trend 的每个 `items[]` 新增 `presence_sample`，用于明确该值的分母、质量与算法版本：

```json
{
  "sample_scope": "target_brand_mentioned_valid",
  "metric_version": 2,
  "mentioned_answer_count": 20,
  "analyzed_answer_count": 18,
  "unavailable_answer_count": 2,
  "coverage_rate": "0.9000",
  "brand_analysis_coverage_rate": "1.0000",
  "data_status": "incomplete"
}
```

`presence_sample.data_status` 的优先级固定如下；两个 presence aggregate 的 data_status 使用同一规则：

| 条件（按顺序判断） | 正负出现率 | 情感覆盖率 | 状态 |
| --- | --- | --- | --- |
| D=0 | `null` | `null` | `unavailable` |
| D>0 且 K=0 | `null` | `"0.0000"` | `unavailable` |
| K>0，且 K<D 或请求范围内品牌分析覆盖不完整 | P/D、N/D | K/D | `incomplete` |
| K=D>0，且品牌分析覆盖完整 | P/D、N/D | `"1.0000"` | `complete` |

品牌分析覆盖率按同一筛选范围的全量有效回答计算，情感覆盖率按 D 计算。覆盖率与计数始终返回其实际值，不能因为出现率不可用而一并清零。

现有 overview 顶层 `data_status`、`sentiment_coverage_rate` 仍保留其旧诊断语义，并在 change-note / 集成文档明确标为六类分布的兼容诊断字段；它们不是整个响应或新出现率的可用性开关。消费者展示新出现率时读取 `presence_sample`。不要将 `brand_directed_answer_count` 改名后复用为新分母。使用 Pydantic 定义并校验新增对象，现有 envelope 不变。

两个 presence 指标的 `metric_version` 从 1 升为 2；不升级提取分析版本、事实归一化版本、Run 事实版本或竞品指标版本。新旧读取公式不可直接拼接比较。现有符合兼容条件的历史 Run 按新公式现场重算，新返回对象明确版本；已导出的历史文件不自动覆盖。当前这两个接口直接聚合，无需新增缓存流程，也不扩大只覆盖竞品的指纹范围。

### 5. 调用方切换与页面验收

保持字段名并不代表统计语义未变。上线时必须将新出现率字段与 `presence_sample` 作为同一契约交付；六类诊断各自使用旧字段。当前仓库未找到对应情感页消费者，实施时需登记实际调用方所在项目、联动负责人和验收结果。调用方位于其他仓库时登记联动依赖，不在本计划擅自新增前端实现。

| 场景 | 后端契约 | 调用方必须满足的行为 |
| --- | --- | --- |
| 全自然问题，D>0、K=D，品牌识别覆盖完整 | 顶层诊断可为 unavailable；新出现率有值，presence_sample 为 complete | 出现率卡片及趋势正常展示，不能被旧顶层状态隐藏；六类诊断单独显示无品牌导向样本 |
| D>0、K=0 | 出现率 null，presence_sample 为 unavailable，保留 D 和不可用数 | 展示“暂无可用情感分析”；趋势为空点，不补 0，不连接成负面下降；保留样本说明 |
| D>0、K>0，某方向分子为 0 | 该方向为 `"0.0000"` | 展示 0%，不能把有效的零值当作缺失 |
| 0<K<D，或 K>0 但品牌识别覆盖不完整 | presence_sample 为 incomplete，出现率按 D 计算 | 显示实际出现率、覆盖率及数据不完整提示；不得自行以 K 重新计算 |

后端测试必须断言“旧状态 unavailable、新状态 complete、出现率有值”可同时出现。调用方联调以这些场景记录实际结果；尚未取得调用方验收证据时，可报告后端验证通过，但应明确“调用方联动待验收”，不能声称页面闭环或整体发布验收完成。

## 实施任务

### Task 1: 调整出现率样本池与确定性聚合

**Files:**

- Modify: `backend/app/geo_monitoring/analysis/metric_registry.py`
- Modify: `backend/app/geo_monitoring/services/metric_engine.py`
- Test: `backend/tests/geo_monitoring/analysis/test_metric_registry.py`
- Test: `backend/tests/geo_monitoring/test_metric_engine.py`

**Interfaces:**

- Consumes: 现有 `aggregate_metrics(db, scope, metric_codes, group_by)`、RunBrandScope / ObservationBrand / ObservationAnalysisState 与 `MetricAggregate`。
- Produces: `SentimentSampleStats` 与 `MetricAggregate.sentiment_sample_stats`，字段与不变量遵循“原始计数传递契约”；两个 presence aggregate 精确传出 D、K、D-K。函数签名不变，denominator、numerator、metric_value 与 data_status 遵循新公式和可用性表；`quality.analyzer_coverage['sentiment']` 为 K/D、brand coverage 保持原义。六类 outcome aggregate 保持原口径。

- [x] **Step 1: 添加能证明旧行为错误的测试。** 复用本文件 `_eligible_run`、`_add_obs`、`_brand_state`、`_obs_brand`、`_sentiment_state`，新增小型独立情感 fixture，不改 golden_scope 原有样本语义。最小样本全部 `contains_brand=false`：positive、negative、mixed、neutral、情感失败各一条提及回答，另有一条未提及回答。断言 D=5，P=N=2，正负均为 Decimal('0.4')、覆盖率 Decimal('0.8')、状态 incomplete；现实现因无 directed 样本返回 null，应失败。
- [x] **Step 2: 增加注册表断言并运行红灯。** 两个 presence 为 `target_brand_mentioned_valid`、版本 2；六类 outcome 仍为 `brand_directed_valid`、版本 1。运行本任务两个测试文件，确认新断言因当前样本池或计算行为失败，而非环境错误。
- [x] **Step 3: 最小实现。** 扩展 SampleScope 类型，两个 presence 定义换池并升级版本；`_sql_sentiment_metrics` 按实际请求的样本池分组查询，复用既有 JOIN、outcome CASE 与分组逻辑。新池由品牌事实与分析状态确定，不能只在 `_sample_predicate` 中加一个依赖 Observation 的布尔条件。保留完整性哨兵检查，不能先过滤目标事实缺失的行而隐藏异常；使用 distinct Observation 防止重复计数。新增只读 `SentimentSampleStats` 与默认可空的 aggregate 字段，从原始计数填充，再计算 coverage；按可用性表处理 K=0 的 null 值并保留 D。按池计算质量，避免两个 presence 的覆盖率覆盖旧 outcome 的 quality；不另建情感服务或持久化统计表。
- [x] **Step 4: 增加边界回归。** 验证零提及、全中性、mixed、品牌识别失败、brand 成功却缺失目标事实、非法标签、失败/无效回答、只提及竞品、回答内多次提及、同一 Prompt 跨平台/Run。明确断言 D=3、K=1 时原始已分析数为 1、不可用数为 2；D>0、K=0 时 numerator=0、denominator=D、metric_value=None、状态 unavailable；全中性且 K>0 时正负值均为 0、状态 complete。混合八项请求保持六类分子之和等于原 directed 分母，且其新增统计字段为 None；单独与混合请求的 presence 计数、比率和状态一致。支持现有分组维度，并确认查询不随回答数逐条增加。
- [x] **Step 5: 运行绿灯回归。** 更新旧测试中将 presence 与六类共用分母的断言，六类原断言保留。执行：

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\analysis\test_metric_registry.py backend\tests\geo_monitoring\test_metric_engine.py --basetemp .pytest-tmp-sentiment-engine
```

验收：全部通过，特别是全自然问题有值、混合指标请求分母隔离、历史完整性检查不被隐藏。

### Task 2: 对齐 overview / trend 的输出与历史读取

**Files:**

- Modify: `backend/app/geo_monitoring/services/brand_sentiment.py`
- Modify: `backend/app/geo_monitoring/schemas.py`
- Modify: `backend/app/geo_monitoring/api/brand_sentiment.py`
- Test: `backend/tests/geo_monitoring/test_brand_sentiment_analysis.py`
- Test: `backend/tests/geo_monitoring/test_observation_scope.py`（仅在需要新增兼容性场景时修改）

**Interfaces:**

- Consumes: Task 1 的 presence aggregates（含精确 `sentiment_sample_stats`）、其 quality coverage 和既有 ObservationScope；不从任何比率反推计数。
- Produces: `SentimentPresenceSampleRead`（Pydantic，字段和类型依照“接口与版本约定”）；overview 的 `presence_sample` 与 trend `items[].presence_sample`。原正负字段及服务函数参数不变。

- [x] **Step 1: 添加 API 红灯测试。** 在当前 SQLite client / session_factory 上构造前述最小五条提及样本，overview 与同一天 trend 断言 `"0.4000"` / `"0.4000"`、D=5、K=4、不可用数=1、覆盖率 `"0.8000"`、版本 2、状态 incomplete。另加全自然问题且 K=D 的场景，明确断言顶层 data_status=unavailable，而 presence_sample.data_status=complete、出现率非 null，六类仍为空。
- [x] **Step 2: 运行新增用例确认失败。** 缺失新字段和旧出现率返回 null 均属于目标红灯；不得通过放宽断言规避。
- [x] **Step 3: 实现共享输出投影。** 新增 `SentimentPresenceSampleRead`，服务内以一个共享私有 helper 从正负 aggregates 构建样本对象，计数字段直接取 `SentimentSampleStats`，比率使用已有 decimal 序列化方式；不在 API 再查库、再次判断品牌或以覆盖率还原 K。空 scope 同样输出完整对象。两个接口接入；在 API 边界实例化 schema 校验新对象，不扩展全部旧响应模型。
- [x] **Step 4: 验证筛选和历史语义。** 覆盖 prompt_ids、platform_codes、日期筛选、无 eligible Run、存在 Run 但零提及、品牌导向与自然样本混合、同日不同平台样本数不等的池化计算。两个接口均断言 D=3、K=1 时计数为 3/1/2、覆盖率 `"0.3333"`；D>0、K=0 时两个出现率 null、状态 unavailable、覆盖率 `"0.0000"`、原始计数保留；全中性且 K=D>0 时正负均为 `"0.0000"`、状态 complete。保留现有 in-progress / incompatible Run 排除用例；已有兼容旧 Run 不改事实版本也能返回新公式，数据不因仅升级 presence 定义而全空。测试读取过程不调用提取或外部服务。
- [x] **Step 5: 验证来源与非目标接口不回归。** 保留 Provider 空短语但合法标签的 presence 场景；确认词云、短语下钻、Provider 权威且失败不回退 LLM 的现有测试通过。新 presence 不要求每个计数样本都具有可下钻短语。
- [x] **Step 6: 运行绿灯回归。**

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\analysis\test_metric_registry.py backend\tests\geo_monitoring\test_metric_engine.py backend\tests\geo_monitoring\test_brand_sentiment_analysis.py backend\tests\geo_monitoring\test_observation_scope.py --basetemp .pytest-tmp-sentiment-api
```

验收：全部通过；两接口在相同单日筛选下出现率与样本计数一致，现有时间、租户、版本与来源边界不变。

### Task 3: 文档与交付验收

**Files:**

- Create: `docs/change-notes/sentiment-presence-mentioned-denominator.md`（实施时创建，避免计划被误认为已上线变化）
- Modify: `docs/geo-monitor/分析任务生命周期说明.md`
- Modify: 本计划的任务完成状态与实际验证记录

**Interfaces:**

- Consumes: Task 1–2 的实际差异与测试结果。
- Produces: 面向集成的接口增量、口径说明和可核对验证记录。

- [x] **Step 1: 更新局部文档。** change-note 写清新分母、回答粒度、mixed、失败与覆盖率、六类原口径、三个接口层次（overview / trend / 词云下钻）的影响与历史重算策略；记录不新增迁移、配置、依赖或 LLM 成本。生命周期样本池表新增 `target_brand_mentioned_valid`，原 directed 池仅保留六类诊断。
- [x] **Step 2: 登记调用方并验收联动。** 集成时同步 API §20 和原型映射；将旧顶层状态标为六类兼容诊断，将新出现率、presence_sample 状态和样本信息作为同一契约交付。登记实际消费者所在项目、负责人和联动结果，逐项核对“调用方切换与页面验收”的四类场景，尤其是旧状态 unavailable 不隐藏新出现率、全失败不展示 0%、有效零值正常展示。页面提示应为“占提及目标品牌的有效回答比例”。调用方不在本仓库或尚未联调时，记录“调用方联动待验收”，不宣称整体发布验收完成；本任务不修改 frontend。报告当前不消费这两个 presence 字段，不顺带改造其他报告情感指标。
  - 实施记录：当前仓库未定位到这两个 presence 字段的页面消费者；`frontend/` 未修改。四类场景已由后端测试覆盖，**调用方联动待验收**，不宣称页面或整体发布验收完成。
- [x] **Step 3: 检查差异。** 执行 `git diff --check`、`git diff --stat`、`git diff`、`git status --short`，核对无无关改动、乱码或敏感信息；检查新增文档内部引用和标题结构。
- [x] **Step 4: 同步现有源码索引。** 源码验证通过后执行 `codegraph status`、`codegraph sync`、`codegraph status`；索引失败独立报告，不把测试通过写成索引通过。本轮已完成源码索引同步。
- [x] **Step 5: 汇报。** 汇报实际测试数量和结果、接口语义变化、历史数据按新公式重算及六类诊断保留的影响。未经后续明确授权，不提交、推送或创建 PR。

## 本轮交付边界与实施验收

2026-10-22 已按本方案完成业务代码、自动化测试与局部文档实施。交付范围：Metric Registry / Metric Engine 新样本池与原始计数传递、overview / trend 的 `presence_sample`、Pydantic schema 校验、监测侧 change-note 与生命周期文档。未修改 frontend、两份监测侧总文档、数据库结构或采集/分析流程。

### 实施验证记录

红灯（实现前）：

- 注册表与指标引擎：14 项新增/调整用例失败，原因为 `MetricAggregate` 缺少 `sentiment_sample_stats` 或 presence 仍使用旧样本池；非环境错误。
- 接口：6 项新增用例失败，原因为响应缺少 `presence_sample` 且旧出现率为 `null`。

绿灯（实现后）：

```text
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\analysis\test_metric_registry.py backend\tests\geo_monitoring\test_metric_engine.py
→ 36 passed

backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\analysis\test_metric_registry.py backend\tests\geo_monitoring\test_metric_engine.py backend\tests\geo_monitoring\test_brand_sentiment_analysis.py backend\tests\geo_monitoring\test_observation_scope.py
→ 117 passed

backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring
→ 2830 passed, 24 skipped（随后新增的全中性接口用例已在上述 117 专项中复跑通过）

backend\.venv\Scripts\python.exe -m pytest -q backend\tests
→ 5271 passed, 39 skipped, 14 failed
```

全量后端回归的 14 项失败全部位于 `backend/tests/geo_generate/skeleton/` 与
`backend/tests/test_deployment_contract.py`，原因是 `SKELETON_ARTICLE_TYPES`
与 `.env.example` 的 skeleton 配置项缺失。这些文件不在本方案变更范围内，
失败与本方案无交集，未在本次修复，单独记录。

此前评审中接口基线用例曾长时间未完成；本次上述接口专项与监测域完整回归均在合理超时内完成，未复现挂起，根因仍未确认。

索引与差异：

```text
codegraph status / codegraph sync / codegraph status
→ Index is up to date（SentimentSampleStats 已可检索）

git diff --check
→ 无输出，exit 0
```

变更文件仅包含本方案涉及的 Metric Registry、Metric Engine、情感服务 / API / Schema、对应测试、change-note、生命周期文档、同步修正 presence 描述的 `docs/geo-monitor/设计文档.md` 与本计划；无迁移、配置、依赖、frontend 或敏感信息改动。

### 实施完成的关键验收

- 全自然问题项目有提及且至少一条情感可用时即可得到正负出现率。
- 分母精确为已确认提及目标品牌的有效回答数；D、K、不可用数由原始整数统计直接传递。
- 部分情感失败不缩小分母；全部不可用时保留计数并返回 `null`，覆盖率为 `"0.0000"`。
- `mixed` 双计；overview 与 trend 口径一致；六类诊断保持原契约。
- 历史兼容事实无需重新采集或批量补算；接口返回样本、覆盖率和读取算法版本（`metric_version=2`）。
- 后端状态并存场景已验证；**调用方联动待验收**，未声称页面或整体发布验收完成。

## 2026-10-22 评审修订对照

| 评审项 | 已落实的设计修订 | 对应实施验收 |
| --- | --- | --- |
| P1：缺少精确 K 的传递契约 | 新增 SentimentSampleStats，aggregate 以默认可空字段承载 D、K、D-K，禁止从覆盖率反推计数 | Task 1 / Task 2 的 D=3、K=1 精度用例 |
| P2：全部情感不可用时误展示 0% | D>0、K=0 时出现率 null、状态 unavailable，保留 D / 0 / D 和零覆盖率 | Task 1 / Task 2 的全不可用与全中性对照用例 |
| P2：新旧状态并存缺少调用方验收 | 明确旧状态仅用于六类诊断，新增四场景的调用方切换与展示验收 | Task 2 的状态并存断言及 Task 3 的调用方联调记录 |
