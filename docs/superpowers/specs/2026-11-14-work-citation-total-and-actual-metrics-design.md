# 作品引用追踪：总引用与实际引用完整修改方案

> 日期：2026-11-14
> 状态：待实施设计；本文形成时没有修改业务代码、执行数据库迁移或运行历史回填。
> 适用域：GEO 监测域的作品引用追踪，以及消费该数据的导出和报告。
> 实施计划：[分步骤实施计划](../plans/2026-11-14-work-citation-total-and-actual-metrics.md)。

## 1. 对话结论与需求演变

1. 已通过 CodeGraph 辅助梳理项目架构和 54 张 ORM 表；当前工作树没有独立索引，使用主工作树索引前已核对相关源码内容一致。当前代码迁移唯一 head 为 geo_monitoring_0067；实施时仍应重新确认。
2. 已确认模力指数来源解析以 referenceList 为基底，用合法正整数 index 判断其是否同时出现在 citationList；命中时 is_citation=true，未命中时为 false。该关系是按 index 匹配，不是把两个列表做并集。仅有 citationList、未匹配到 reference 的条目按现有规则丢弃。
3. 现有作品引用追踪只匹配 is_citation=true 的来源，事件、日汇总、查询及回填对账均沿用实际引用口径。
4. 最终需求是“总引用包含实际引用”：作品匹配来源时，总口径不限制 is_citation；实际口径继续限制为 true。此前“分别统计 true 和 false 的回答数再相加”的设想，不作为最终总次数算法。
5. 用户明确要求：现有对应出参字段名称、位置、类型不变，含义调整为总口径；实际引用指标在对应原字段前加 actual_。不另设 total_citation_count，不保留旧 citation_count 为实际口径。
6. 已确认 6 个直接受影响的读/导出接口，以及历史批量回填入口和单作品重试入口。历史来源事实存在时可以本地重建；历史回填不是重新调用采集平台。
7. 本轮交付为完整设计和实施计划，开发、迁移、生产回填与发布属于后续实施工作。

## 2. 最终业务口径

### 2.1 三个层次

- 来源事实：geo_observation_citation 的一行；is_citation 继续表达是否被正文实际引用。
- 作品引用事件：某作品与某回答至少有一条来源 URL/有效别名匹配，事件唯一键保持 (work_id, observation_id)。
- 汇总指标：从作品引用事件按作品、项目、平台、信源、日期或问题聚合。

同一作品在同一回答里命中多个来源、多个 URL 别名，事件只计一次。相同回答命中不同作品时，各作品分别形成事件。

### 2.2 总口径与实际口径

对作品 w、回答 o：

~~~text
R(w,o) = 与该作品有效 URL 别名匹配的来源事实集合
T(w,o) = R(w,o) 中 is_citation=true 的子集

总引用事件成立：R(w,o) 非空
实际引用事件成立：T(w,o) 非空

matched_citation_count = R(w,o) 按 citation_id 去重后的条数
actual_matched_citation_count = T(w,o) 按 citation_id 去重后的条数
~~~

| 同一作品在同一回答中的匹配情况 | 总引用次数 | 实际引用次数 |
|---|---:|---:|
| 未命中 | 0 | 0 |
| 只有 false | 1 | 0 |
| 只有 true | 1 | 1 |
| 同时有 true 和 false | 1 | 1 |
| 多条来源/多个别名重复命中 | 1 | 任意一条为 true 则为 1 |

“仅参考事件数”如需展示，可由总事件数减实际事件数得出；它不等于“出现过 false 的回答数”。本期不新增一套独立的参考事件表或参考指标字段。

### 2.3 各指标的去重维度

| 指标 | 总口径 | actual_ 口径 |
|---|---|---|
| 被引用作品数 | 有总事件的 work_id 去重数 | 有实际事件的 work_id 去重数 |
| 引用次数 | 作品×回答事件数 | 存在实际命中的作品×回答事件数 |
| 引用问题数 | 总事件中的 prompt_id 去重数 | 实际事件中的 prompt_id 去重数 |
| 命中来源条数 | 总事件的 matched_citation_count 求和 | actual_matched_citation_count 求和 |
| 首次/末次引用时间 | 总事件的业务时间最小/最大值 | 实际事件的业务时间最小/最大值 |
| 被引用天数 | 有总事件的项目本地自然日去重数 | 有实际事件的项目本地自然日去重数 |

问题数、作品数、天数必须在目标统计范围重新去重，不能把日桶或平台的小计直接相加当作跨平台/跨日精确总数。

### 2.4 保留的边界

- 继续匹配上传作品 URL 和有效 submitted/redirect/canonical 别名，不把整张来源表计入。
- 保留 project_id、tenant_id、软删除、回答成功且有效、采集时间存在、事实版本、分析就绪、事实完整性通过等现有约束。
- 保留现有 URL 规范化、版本化哈希、完整 URL 校验以及历史无哈希 URL 兼容匹配。
- 两套指标使用同一 query_scope、平台条件、业务时间、项目时区、左闭右开边界和冻结 Run 范围。
- 采集适配器、原始 is_citation、其他业务的引用率/信源分析/情感证据/生成域骨架采样不因本需求全局放开筛选。
- 官方适配器或遗留数据若目前统一记录为 true，按已保存事实统计；不猜测不存在的参考来源。

## 3. 验收用标准数据集

使用同一项目、3 个有效追踪作品 A/B/C、3 个 Prompt p1/p2/p3，跨 3 个本地日期和 2 个平台：

| 回答 | 本地日期 | Prompt | 平台 | 作品 A 命中 | 作品 B 命中 |
|---|---|---|---|---|---|
| o1 | d1 | p1 | qwen | 1 条 true | 无 |
| o2 | d1 | p2 | doubao | 1 条 false | 1 条 false |
| o3 | d2 | p1 | qwen | 1 条 true + 1 条 false | 无 |
| o4 | d3 | p3 | doubao | 2 条不同 false | 无 |

C 从未命中。为同一 citation 增加重复别名连接结果，不改变计数。

预期：
- 项目库存 3，被引用作品数 2，实际被引用作品数 1。
- 项目引用次数 5，实际引用次数 2。
- 项目引用问题数 3，实际引用问题数 1。
- A：引用次数 4/实际 2，问题数 3/实际 1，命中来源 6/实际 2，引用天数 3/实际 2。
- B：引用次数 1/实际 0，问题数 1/实际 0，命中来源 1/实际 0，引用天数 1/实际 0。
- A 的 qwen 引用次数 2/实际 2；doubao 为 2/实际 0。
- C 的可用统计为真实 0；实际时间为 null、实际预览为空数组。
- 另加失败/无效回答、未通过门禁 Run、其他租户/项目、软删除作品作为排除样本。

## 4. 数据库设计与迁移

复用现有表，不新增平行事件表。

### 4.1 geo_observation_citation

保留现有数据和 is_citation 语义，只扩展两项 URL 匹配索引的覆盖：
- ix_geo_observation_citation_match_hash_observation：保留现有键列，移除部分索引谓词中的 is_citation=true，保留 url_match_hash IS NOT NULL。
- ix_geo_observation_citation_legacy_url_observation：保留 URL 前缀键及历史无哈希条件，移除 is_citation=true。

SQLite 和 PostgreSQL 的索引定义同步；生产 PostgreSQL 使用仓库已有迁移习惯执行分段/并发建索引，保证中断重入与模型定义一致。实施时验证总匹配和实际匹配的查询计划，不仅检查索引名称。

### 4.2 geo_work_citation_event

| 字段 | 改动后含义 |
|---|---|
| matched_citation_count | 全部匹配来源事实条数，原字段保留 |
| actual_matched_citation_count | 新增 INTEGER NOT NULL，实际匹配来源条数 |
| projection_version | 使用新投影版本 2 |

约束：matched_citation_count > 0；0 <= actual_matched_citation_count <= matched_citation_count。事件唯一键不变。不再存冗余 is_actual_citation：由 actual_matched_citation_count > 0 推导。

### 4.3 geo_work_citation_daily

现有 citation_count、matched_citation_count、daily_citing_prompt_count、first_cited_at、last_cited_at 改为总口径；新增：

| 新字段 | 含义 |
|---|---|
| actual_citation_count | 本桶实际事件数 |
| actual_matched_citation_count | 本桶实际命中来源条数 |
| actual_daily_citing_prompt_count | 本桶实际 Prompt 去重数 |
| actual_first_cited_at | 本桶首次实际引用时间，可空 |
| actual_last_cited_at | 本桶末次实际引用时间，可空 |

前三项为非负整数；对应 actual 计数不超过总计数；actual_matched_citation_count >= actual_citation_count。无实际事件时两项 actual 时间均为 null；有实际事件时两项时间均非空且顺序正确。原日桶仅在存在总事件时保存，无事件的桶继续删除。

跨平台趋势的 actual_citing_prompt_count 仍从事件精确去重，禁止累加 actual_daily_citing_prompt_count。

### 4.4 作品投影状态的成功快照信息

geo_work_citation_work_projection_state 增加两项内部字段，API 结构不因此新增字段：

| 新字段 | 原因 |
|---|---|
| completed_projection_version：INTEGER，可空 | projection_version 是当前请求的算法版本；新增字段明确“上一次成功快照”的版本，避免发起新请求后把旧快照标成新版本 |
| coverage_through_at：TIMESTAMPTZ，可空 | 明确成功扫描的上界，历史回填不能用脚本完成时间冒充已扫描到的时间 |

正常作品任务成功时，记录 claim.projection_version 和 claim.requested_at；历史批量回填成功时记录经过对账确认的冻结上界。completed_at 继续是处理完成时间。

has_snapshot 继续表达是否曾成功建档；is_current/is_complete 必须同时核对成功版本、代次和覆盖范围。旧版本快照可作为 stale 诊断，但不能宣称为新口径完整快照。业务统计范围仍只由 query_scope 决定，行级诊断不裁剪指标。

### 4.5 迁移策略

- 从实施时真实唯一 head 新增一条 Alembic revision；本次核对为 geo_monitoring_0067。
- 旧事件全部来自 true 匹配，因此旧 actual_matched_citation_count 可初始化为原 matched_citation_count。
- 旧日桶的 actual 计数、Prompt 数和时间可初始化为各自旧字段值。这只保留旧实际基线，不意味着已补齐总量。
- 已有成功作品状态的 completed_projection_version 初始化为其旧版本；旧 coverage_through_at 保持未证实状态，等待新版任务或完整回填确认。
- 不把旧 Run/Event/Daily/WorkState 的版本直接改为 2。新版本完成标记只能由真实重建和对账产生。
- 不升级 Observation 的 fact_schema_version、normalization_version 或全局 Metric Engine 版本；此次算法升级限定在作品引用投影和相关报告快照。
- 迁移及回滚 SQL 不删除原始来源事实；生产不默认 downgrade。

## 5. 写入、读取与维护链路

### 5.1 投影写入

CURRENT_WORK_CITATION_PROJECTION_VERSION 从 1 升为 2。

统一调整下列现有路径，移除“构建总事件时”的 true 筛选，并在聚合中条件统计 true：
- Run ORM 构建、作品 ORM 构建及两条兼容替换路径；
- PostgreSQL Run/作品的 INSERT ... SELECT；
- 临时表 DDL、列清单、复制到目标表的列清单、SQLite 字典序列化；
- 日桶确定性重建。

匹配来源按 citation_id 去重，防止多个别名连接造成重复。source_generation、alias fingerprint、generation/token、租约、项目屏障、作品升序行锁、短事务原子交换和失败回滚继续复用现有协议。

### 5.2 实时与投影读取

- 实时匹配 CTE 输出每个作品×回答的总来源条数与实际来源条数。
- 投影读取基于同一事件关系做总聚合及 actual 条件聚合，避免逐作品查询。
- 实际的问题预览、剩余数量、首次/末次时间从完整实际集合计算，不从总预览或当前分页过滤得出。
- 平台数组包含全部命中平台；只有参考命中的平台 actual_citation_count=0。
- 按引用次数/引用时间排序和信源 rank_no 默认采用总口径，本期不扩展实际排序参数。
- 无作品专属筛选且同一 scope 时，全分页列表的引用次数之和等于概览引用次数；actual_ 也须满足同一对账关系。

### 5.3 状态与维护

- Run 连续水位沿用现有机制，版本 1 的 completed 不被识别为版本 2 的可用结果。
- 正常作品完成写入明确的成功版本和覆盖上界；purge 同步清理覆盖元数据。
- 历史回填只完成经过核对的状态，不能手工批量修改 generation/token 冒充完成。
- 维护对账比较总/actual 来源条数、事件数、桶数、Prompt 去重及时间，而不只比较总事件数。
- 作品 projected_event_count 的比较范围与该成功快照声明的覆盖区间一致；重建最近 30 天后保留更早事件时，不能把全历史事件数与本次窗口计数混比。
- 定时补偿及版本失配恢复继续复用现有服务；180 天默认补偿不能替代显式全历史回填。

## 6. 接口修改前后完整对照

公共前缀：/api/geo-monitoring/projects/{project_id}/citation-tracking。兼容 /api/v1/geo-monitoring 同步。以下字段路径从 data 开始。

所有表格中：“旧字段”目前是实际口径；改动后旧字段为总口径，新增 actual_ 字段保留原实际口径。原字段不改名、不改位置、不改类型，不另加 total_ 别名。

### 6.1 GET /summary

| 原字段保留并改为总口径 | 新增实际口径字段 |
|---|---|
| overview.cited_work_count | overview.actual_cited_work_count |
| overview.citation_count | overview.actual_citation_count |
| overview.citing_prompt_count | overview.actual_citing_prompt_count |
| source_performance[].cited_work_count | source_performance[].actual_cited_work_count |
| source_performance[].citation_count | source_performance[].actual_citation_count |
| data_scope.has_citation_data | data_scope.actual_has_citation_data |

库存 overview.tracked_work_count、overview.period_tracked_work_count、source_performance[].published_work_count 保持现状。has_citation_data 为布尔信号，不替代 query_scope 的可用性判断；actual_has_citation_data 对应判断 actual_citation_count 是否有值且大于 0。

### 6.2 GET /works

字段位于 items[].citation_summary：

| 原字段保留并改为总口径 | 同位置新增实际口径字段 |
|---|---|
| citation_count | actual_citation_count |
| citing_prompt_count | actual_citing_prompt_count |
| first_cited_at | actual_first_cited_at |
| last_cited_at | actual_last_cited_at |
| platforms[].citation_count | platforms[].actual_citation_count |
| citing_prompts_preview | actual_citing_prompts_preview |
| remaining_prompt_count | actual_remaining_prompt_count |

data.total 继续是作品库存分页总数，不增加 actual_total。平台元数据、作品基础字段、分页、query_scope、projection 的现有结构保留。

### 6.3 GET /works/{work_id}

citation_summary 中对应增加：
- actual_citing_prompt_count；
- actual_first_cited_at、actual_last_cited_at；
- platforms[].actual_citation_count；
- actual_citing_prompts_preview、actual_remaining_prompt_count；
- actual_citation_days。

citation_days 改为全历史总被引用天数，actual_citation_days 是全历史实际被引用天数；两者都不受本次时间/平台筛选影响。详情当前没有 citation_summary.citation_count，本期保持该结构，不补造一对新的汇总次数字段。

### 6.4 GET /works/{work_id}/citations

| 字段 | 修改前 | 修改后 |
|---|---|---|
| total | 实际引用的匹配回答数 | 全部引用的匹配回答数 |
| actual_total | 无 | 整个查询范围的实际引用匹配回答数 |
| items | 实际匹配回答分页 | 全部匹配回答分页，一回答一行 |
| items[].matched_citations | 仅实际匹配来源 | 全部匹配来源 |
| items[].matched_citations[].is_citation | 无 | 新增 true/false 原始事实标记 |

actual_total 不是当前页的实际行数。保留回答、问题、平台、业务时间、到达时间、晚到标记、品牌和 URL 别名类型等原字段；同一回答同时命中两类来源时放在同一个 matched_citations 数组中。

### 6.5 GET /works/{work_id}/trend

字段位于 items[]：

| 原字段保留并改为总口径 | 同位置新增实际口径字段 |
|---|---|
| citation_count | actual_citation_count |
| citing_prompt_count | actual_citing_prompt_count |
| matched_citation_count | actual_matched_citation_count |

date、按日顺序、零值补齐、项目时区和左闭右开规则保留。只有真实已计算日期补 0，不给未完成尾段补 0。

### 6.6 GET /works/export

仍返回 XLSX Blob，两张工作表、原列名及原列顺序保留；新增列追加在原列之后。

作品汇总：原引用次数、引用问题数、首次引用时间、末次引用时间、引用平台、引用问题预览改为总口径；新增实际引用次数、实际引用问题数、首次实际引用时间、末次实际引用时间、实际引用平台、实际引用问题预览。

引用明细：原行集合及命中引用链接/引用标题/引用证据改为全部匹配；新增实际命中引用链接、实际引用标题、实际引用证据、是否实际引用。仍为作品×回答一行，多个来源在原单元格换行展示，实际三列仅展示真实匹配的子集，互相保持对应。

### 6.7 示例

同一可用范围，修改前：
~~~json
{
  "overview": {
    "tracked_work_count": 3,
    "period_tracked_work_count": 3,
    "cited_work_count": 1,
    "citation_count": 2,
    "citing_prompt_count": 1
  }
}
~~~

修改后：
~~~json
{
  "overview": {
    "tracked_work_count": 3,
    "period_tracked_work_count": 3,
    "cited_work_count": 2,
    "actual_cited_work_count": 1,
    "citation_count": 5,
    "actual_citation_count": 2,
    "citing_prompt_count": 3,
    "actual_citing_prompt_count": 1
  }
}
~~~

### 6.8 空值、其他接口及兼容性

- complete 且无实际引用：actual 计数为 0，实际时间为 null，实际预览为空数组。
- unavailable：概览可空计数及 actual 对应计数为 null；列表/详情 citation_summary 为 null；证据 total/actual_total 为 null 且 items=[]；趋势 items=[]；Excel 未知统计为空。原布尔信号仍按现有类型返回，由 query_scope 表达未知。
- partial：总和实际共用同一 calculated_period，不以不同范围凑数。
- 批量新增、导入、状态查询、URL 修改、模板下载、删除、投影重试不增加业务统计字段；底层重建统一采用新算法。
- projection.projected_event_count 为快照覆盖范围内的投影事件诊断数，随总事件口径变化，不增加 actual_projected_event_count。
- 响应结构是加法扩展，但旧字段值的含义已变化，属于语义变更；调用方若需要原实际口径，应改读 actual_ 字段，不能宣传为语义完全兼容。

## 7. 报告与冻结快照

- 新生成的作品引用章节采用总指标并输出/展示对应 actual_ 指标；其他监测 KPI 的定义不变。
- competitive_periodic_work_citation_history 的快照版本由 1.0 升为 2.0，新模型允许“总次数 > 0、实际次数 = 0”的作品卡片。
- weekly_operations_facts 的事实/快照内容若包含变更的作品引用指标，相关事实和快照 schema 升版；独立的范围 schema 不因本需求机械升级。
- V1 历史报告保持已有快照、原值、原口径。兼容解码并标识旧实际引用口径，不把新增 actual 指标伪造为 0。
- 强制再生必须使用父报告冻结的相同版本和事实；不能从已扩容的实时事件重新计算后覆盖旧快照。缺失或损坏快照继续使用既有 40923，不回退实时历史查询。
- 新快照包含总/actual 数据与明确口径版本；后续补投影不改变已冻结报告。
- 报告创建/查询/下载 API 元数据形状不因此扩展；预览与新生成文件内的作品章节同步变更。涉及 LLM 的叙述输入应明确“总引用含参考”，确定性数值仍由代码计算。

## 8. 历史重建完整方案

### 8.1 事实前提与已有入口

本地保存了 referenceList 来源事实，即可不重采集地重建。若历史只保存 citationList 或原始来源已清理，需单独审计原始响应是否还能恢复；不能通过清除 true 条件创造不存在的历史事实。

已有入口：
- POST /api/geo-monitoring/projects/{project_id}/citation-tracking/works/{work_id}/projection/retry：单作品异步重建，默认 30 天。
- backend/scripts/backfill_work_citation_projection.py：按项目/Run/时间区间重建，默认 180 天，显式起止时间可指定实际历史范围。
- --bootstrap-work-states：只补缺失作品状态，不能替代已存在历史投影的重算。
- --resume-cursor 仅服务已有 bootstrap，不冒充 Run 历史重建的续跑参数。

### 8.2 扩展现有脚本，不新增平行回填脚本

保留 --project-id、--run-id、--start-at、--end-at、--batch-size、--apply 及原输出键；新增以下能力：
1. 所有重建/来源对账同时计算总与 actual，范围内旧 completed 也重算，不只补缺失状态。
2. 保留 event_mismatches、daily_mismatches、remaining_runs，新增 actual_event_mismatches、actual_daily_mismatches，以及覆盖完成/冲突/失败计数。按作品×回答键及数值逐项比较，避免一增一减抵消造成“计数相等”的假通过。
3. 新增 --finalize-work-coverage：在项目+显式时间范围内、所有批次成功并完成双口径对账后，通过状态服务发布已审计的作品成功版本/覆盖区间；--run-id 模式禁止该选项。没有 --apply 时仅模拟并回滚。
4. 开始时冻结核对截止点及项目 source_generation、作品代次和别名指纹。覆盖上界为显式 end 与冻结截止点的较早者；不把未来时间或执行结束时间当作已扫描上界。
5. 完成状态通过现有状态模块新增的受控 backfill 完成方法发布：行锁+代次/source_generation/指纹校验，存在有效租约、更新请求、作品删除或 purge 冲突则拒绝覆盖并报冲突。零事件、仅参考作品也可以发布经过验证的完整空/非空快照。
6. coverage 是本次已审计区间；不把不连续的区间简单取 min/max 合并，不改变范围外事件。
7. 单个失败批次回滚，已提交批次保留；同参数重跑幂等替换。发布覆盖信息前必须完成选定范围的全部校验，失败项目不能被标为全量完成。
8. 脚本结束返回非零退出码表示执行/对账/状态发布失败；输出只含 ID、范围、版本、数量和稳定原因，不打印 URL、回答或凭证。

非整日回填按 business_at 精确筛选事件；受影响日桶用保留的范围外事件与重建事件一起计算整桶。对账必须区分“区间内事件”与“受影响整日桶”，不能把时间区间子集直接与整桶总数比较。

现有 dry-run 会模拟 DELETE/INSERT/日桶重建，最后 rollback：它“不提交”，但不是不执行 DML 的纯只读检查，仍可能产生锁和负载。操作文档必须准确描述。

### 8.3 推荐发布与回填顺序

1. 发布前备份数据库及报告存储，记录旧实际指标基线；选定真实历史范围，检查来源事实是否齐全。
2. 排空旧版投影 Actor，暂停投影写入/派发及可能变更作品 URL 的操作；在受控窗口运行迁移。API/collection/analysis/report 若会并发改写相关事实，也应暂停对应入口，保证本轮 source_generation 可复核。
3. 部署同一新版读写代码与索引；提升作品投影版本，不让旧 Worker 再写旧口径。
4. 选少量项目模拟，再 --apply 重建；使用显式 start/end，不用默认窗口冒充全历史。
5. 对全部目标项目按批次执行并对账；需要完整作品覆盖元数据时加 --finalize-work-coverage。
6. 确认总/actual 事件、日桶、Run 水位、作品覆盖版本一致；unavailable/partial 仍按原规则返回，不伪造 0。
7. 恢复新版 Worker/调度和入口，新导入作品、新 Run、URL 变更继续走现有协议。
8. 已冻结历史报告不重写；新生成报告使用新版本。

不在单作品重试接口新增任意全库/全历史参数；大批历史重算使用既有运维脚本，避免长耗时 HTTP 请求。

### 8.4 回滚边界

仅关闭投影读取开关会回到新版实时读链路，两套指标必须仍一致。新版总事件写入后，旧版代码可能把总事件误当实际事件，不能直接混跑旧 Worker。业务回退优先使用新版兼容读路径或暂时隐藏入口，保留数据并修复；需要恢复备份时按受控流程执行，不默认数据库 downgrade。

## 9. 实施范围与文件

| 范围 | 主要现有文件 |
|---|---|
| 模型与索引 | backend/app/geo_monitoring/models.py；observation_models.py；新增 Alembic migration |
| 投影构建与临时表 | services/work_citation_projection.py |
| 状态、覆盖、恢复与对账 | services/work_citation_projection_state.py；work_citation_projection_read.py；work_citation_projection_maintenance.py；必要时同目录 dispatcher |
| 实时统计、明细、日期 | services/work_citation_tracking.py |
| 接口契约 | work_citation_schemas.py；api/work_citation_tracking.py |
| Excel | services/work_citation_files.py |
| 报告及快照 | reports/competitive_periodic_work_citations.py；competitive_periodic_work_citation_history.py；weekly_operations_facts.py；对应序列化/模板/再生入口 |
| 历史重建 | backend/scripts/backfill_work_citation_projection.py |
| 测试 | 现有 geo_monitoring、scripts、worker 及报告专项测试 |
| 实施时文档 | 新增 docs/change-notes/work-citation-total-and-actual-metrics.md，更新前端专项接口文档、生产操作说明和受影响 README/生命周期说明 |

功能分支不修改监测总 API 文档、原型总映射及 integration-log；由集成阶段同步。当前仓库未建立独立作品追踪前端页面，本方案交付后端契约，不虚构前端实现。不修改 GEO 生成域统计口径。

## 10. 验收标准

1. 标准数据集的每项总/actual 数值与第 3 节一致。
2. 在相同原始事实、别名和范围内，actual_ 数值等于旧 true 筛选算法的重新计算结果。旧投影如果本来缺失或过期，不把其错误存量数字当作不可变基线；补齐后实际数也可能恢复增加。
3. 总计数 >= 对应 actual 计数；混合 true/false 与别名重复不重复累计事件。
4. 所有 6 个接口保留原字段，新增字段名称严格符合 actual_，两套前缀响应一致。
5. 列表全分页、概览、单作品明细 total/actual_total、趋势及 Excel 可按相同范围对账。
6. Prompt 去重、引用天数、首次/末次时间及预览在实际集合上独立正确计算。
7. 实时/投影、SQLite/PostgreSQL、Run/作品、ORM/临时表路径等价。
8. partial/unavailable/完整空集、仅参考、无命中、软删除、跨租户、迟到数据均正确。
9. 历史范围内旧 completed 完整重算；重复执行幂等；失败不错误发布覆盖状态。
10. 30 天作品重试不冒充全历史；180 天默认脚本不冒充完整历史；旧版本投影不被当作新口径就绪。
11. V1 历史报告及再生稳定，V2 报告包含双口径且冻结后不漂移。
12. 无 N+1；来源 URL 查询使用扩展索引；并发过期 token、代次变化、锁超时、来源变化保持既有回滚与重试边界。
13. 仅运行隔离测试，不连接真实采集或付费 LLM；生产回填由后续实施阶段按真实目标执行。

## 11. 当前验证状态与参考

本文是设计，不代表上述功能已实现或测试已通过。形成方案时只核对了源码、文档、fixture、迁移 head 和工作树；没有执行历史脚本或修改业务数据。

- [当前响应模型](../../../backend/app/geo_monitoring/work_citation_schemas.py)
- [接口路由](../../../backend/app/geo_monitoring/api/work_citation_tracking.py)
- [来源解析](../../../backend/app/geo_monitoring/adapters/molizhishu.py)
- [投影生成](../../../backend/app/geo_monitoring/services/work_citation_projection.py)
- [状态控制](../../../backend/app/geo_monitoring/services/work_citation_projection_state.py)
- [历史脚本](../../../backend/scripts/backfill_work_citation_projection.py)
- [前端专项接口文档](../../geo-monitor/作品引用追踪前端对接接口文档.md)
- [生产环境实施说明](../../geo-monitor/作品引用追踪生产环境实施说明.md)
- [此前共享查询范围契约](../../change-notes/work-citation-query-consistency.md)
