# 周报 2.6 全部追踪文章历史引用数据设计

> 日期：2026-09-14
>
> 适用模板：`competitive_periodic_v2`
>
> 适用报告类型：`weekly`
>
> 需求：在周报第 2 章新增 2.6，展示当前未删除且自入库以来至少被引用一次的全部追踪文章；展示字段参照现有 2.4。

## 1. 背景与当前事实

现有第 2 章“文章引用追踪（GEO 作品）”包含：

1. 2.1 上周作品效果概览；
2. 2.2 发布信源引用表现（上周新发）；
3. 2.3 上周作品明细（节选，最多 5 篇）；
4. 2.4 有效引用样本（本周发生引用、不限制发布时间，最多 5 篇）；
5. 2.5 作品引用总结与行动建议。

2.4 当前从 `geo_work_citation_event` 读取本报告周期内的引用事件，按作品聚合后最多展示 5 篇。它不能满足“文章入库后曾被引用就展示”的历史视角。

作品引用事实已经由监测域投影到：

- `geo_tracked_work`：追踪文章及软删除状态；
- `geo_work_citation_event`：`work_id × observation_id` 唯一的引用事件；
- `geo_work_citation_daily`：按作品、日期、平台聚合的日桶。

2.6 需要完整问题文本、去重问题数、引用平台和最后引用时间，因此以 `WorkCitationEvent` 为主事实，不使用缺少 Prompt 明细的日桶重新计算。

## 2. 目标

在 2.5 之后、第 3 章之前新增：

> **2.6 全部追踪文章历史引用数据**

该模块满足：

- 候选作品为报告生成时项目内全部 `is_deleted=false` 的 `TrackedWork`；
- 每篇作品独立统计 `[TrackedWork.created_at, report.period_end)` 内的引用事实；
- 仅展示历史引用次数大于 0 的作品，未被引用过的作品不生成空卡片；
- 不限于本周发生引用，也不要求文章在本周发布；
- 不截断为前 5 篇，符合条件的作品全部展示；
- 字段和视觉形式复用 2.4 卡片口径；
- 正式 PDF 的失败重试与强制再生复用同一份冻结快照，不受后续软删除、字段修改、投影补算或新增引用影响；
- 不让完整问题、文章 URL 或内部历史快照进入普通报告 API 的 `data_scope_snapshot`，也不进入第 3 章 LLM 输入。

## 3. 非目标

- 不修改 2.1～2.5 的时间窗口、指标、排序或文案；
- 不新增作品引用查询 API，也不改变作品引用追踪页面契约；
- 不修改引用匹配、作品投影、Run 投影或 30 天作品回看配置；
- 不展示已软删除作品；
- 不展示从未被引用的作品；
- 不将 `matched_citation_count` 累加为“引用次数”；
- 不为 2.6 调用 LLM，不生成推断性结论；
- 不为大数据量静默截断、抽样或降级为前 N 篇。

## 4. 术语和关键决策

### 4.1 “入库以来”

“入库”以 `TrackedWork.created_at` 为准，不以文章的 `published_at`、URL 别名的 `discovered_at` 或投影请求时间为准。

历史引用事件满足：

```text
event.project_id = report.project_id
event.work_id = work.id
work.is_deleted = false
event.business_at >= work.created_at
event.business_at < report.period_end
```

即使作品首次投影曾回看入库前 30 天，2.6 也明确排除 `business_at < created_at` 的事件。这一规则与“从文章被添加到库中开始统计”一致。

### 4.2 历史截止时间

历史截止时间固定为周报的右开边界 `period_end`，而不是 Worker 实际生成时刻。周一 07:00 生成上周报告时，不得把周一 00:00 之后的新引用混入上周报告。

### 4.3 “所有文章”与展示条件

“所有”表示不设 5 条上限，并非把零引用文章也展示出来。候选全集是全部未删除作品，最终行集为其中 `COUNT(WorkCitationEvent.id) > 0` 的作品。

### 4.4 引用次数

引用次数为 `COUNT(WorkCitationEvent.id)`。事件表唯一键是 `work_id + observation_id`，因此该值表示去重后的“作品 × 回答”引用事件数。`matched_citation_count` 只表示同一回答中命中的引用条目数量，不作为卡片引用次数。

### 4.5 正式报告冻结

2.6 是跨周历史数据，不能仅依赖现有 `current + previous` Run 集合。正式报告首次生成时冻结 2.6 的完整结构化快照；同一报告重试和强制再生直接复用该快照。

不把快照放入 `data_scope_snapshot`，原因是该字段由报告列表/详情 API 直接返回，而 2.6 快照包含完整文章 URL 和 Prompt 文本。新增仅供 Worker 与审计使用的内部字段：

- `report_work_citation_history_snapshot`：JSON；
- `report_work_citation_history_hash`：规范 JSON 的 SHA-256。

历史已完成报告没有该快照，无法忠实补回“原生成时刻的未删除作品集合与字段值”。因此它们不能作为含 2.6 新模板的强制再生来源，应返回现有 `40923` 冻结数据不可用错误，不回退实时查询。

## 5. 展示设计

### 5.1 标题与位置

2.6 固定放在 2.5 之后、第 3 章之前：

```text
2.5 作品引用总结与行动建议
2.6 全部追踪文章历史引用数据
3. 指标分析（优化哪个信源）
```

模块说明文案：

> 统计当前未删除追踪文章自入库起至本报告周期结束前的全部引用；仅展示至少被引用 1 次的文章，共 {{ historically_cited_work_count }} 篇。

### 5.2 卡片字段

每篇作品沿用 2.4 的可见字段：

| 展示项 | context 字段 | 数据来源/规则 |
| --- | --- | --- |
| 文章标题 | `work_title` | `TrackedWork.title` |
| 发布平台 | `publish_platform` | `source_name`，为空回退 `normalized_domain` |
| 发布时间 | `published_at` | 按项目时区格式化；为空显示 `—` |
| 引用平台 | `citing_platforms[]` | 历史事件平台去重，显示平台名，缺元数据回退 code |
| 文章链接 | `url` | `TrackedWork.source_url`；Jinja 自动转义 |
| 历史引用次数 | `citation_count` | 历史范围内事件行数 |
| 最近引用 | `last_cited_at` | `MAX(event.business_at)`，按项目时区格式化 |
| 涉及问题数 | `question_count` | 历史范围内去重 `prompt_id` 数 |
| 涉及问题 | `questions[]` | 完整 `Prompt.prompt_text`；缺失时回退 `Prompt #<id>` |

2.4 的“非上周新发”标签不在 2.6 重复展示，因为 2.6 本身就是跨周历史模块。

### 5.3 排序与空态

排序固定为：

1. `citation_count` 降序；
2. `last_cited_at` 降序；
3. `work_id` 升序。

空态分为：

- 项目没有未删除追踪文章：`当前尚未登记可追踪文章。`
- 存在未删除追踪文章，但截至 `period_end` 无入库后引用：`截至本报告周期结束，当前未删除追踪文章暂无入库后的引用记录。`

空态不得显示伪造的 0 次卡片。

## 6. Context 与冻结快照契约

顶层 context 新增 `work_citation_history`，并在 `section_statuses` 增加同名状态。

```json
{
  "work_citation_history": {
    "status": {
      "status": "complete",
      "reason_code": "complete",
      "reason": "历史引用数据已计算"
    },
    "as_of": "2026-09-14 00:00",
    "active_tracked_work_count": 12,
    "historically_cited_work_count": 8,
    "works": [
      {
        "work_id": 101,
        "work_title": "示例文章",
        "tracking_started_at": "2026-06-01T02:00:00Z",
        "publish_platform": "example.com",
        "published_at": "2026-05-30 10:00",
        "url": "https://example.com/article/1",
        "citing_platforms": ["通义千问", "DeepSeek"],
        "question_count": 2,
        "questions": ["问题一", "问题二"],
        "citation_count": 6,
        "last_cited_at": "2026-09-12 09:30"
      }
    ]
  }
}
```

内部冻结 JSON 在上述业务数据外增加：

```json
{
  "schema_version": "1.0",
  "project_id": 1,
  "period_end": "2026-09-14T00:00:00Z",
  "captured_at": "2026-09-14T07:00:12Z",
  "section": {}
}
```

约束：

- `project_id`、`period_end` 必须与 `GeoReport` 一致；
- `schema_version` 仅接受当前支持版本；
- `work_id` 唯一，计数均为非负整数，`question_count == len(questions)`；
- `historically_cited_work_count == len(works)`；
- 每个 `works[]` 的 `citation_count >= 1`；
- 规范 JSON 哈希必须与 `report_work_citation_history_hash` 一致；
- 校验失败按 `40923` 终止，不查询实时事实兜底；
- 该 JSON 不通过 `_serialize_report()` 返回，不写日志，不送给报告 LLM。

## 7. 查询与组装设计

新增报告专用模块 `competitive_periodic_work_citation_history.py`，避免继续扩大现有近 900 行的周期作品引用文件。该模块只负责历史事实聚合、Schema 校验和 context 转换。

查询必须批量执行，禁止按作品循环查询：

1. 统计项目内未删除作品总数；
2. `TrackedWork JOIN WorkCitationEvent` 聚合符合逐作品时间边界的引用次数和最后引用时间，同时取作品展示字段；
3. 按 `work_id + platform_code` 去重读取引用平台，并批量加载 `AIPlatform` 名称；
4. 按 `work_id + prompt_id` 聚合首次引用时间，稳定排序后批量加载 `Prompt.prompt_text`；
5. 在 Python 中组装卡片并按第 5.3 节排序。

SQL 条件必须同时包含 `TrackedWork.project_id == project_id`、`WorkCitationEvent.project_id == project_id` 和 `TrackedWork.is_deleted IS FALSE`。逐作品下界在 SQL 中表达为 `WorkCitationEvent.business_at >= TrackedWork.created_at`，不得先加载全部事件再在 Python 过滤。

2.4 与 2.6 可以复用平台名称加载、项目时区格式化和卡片字段序列化，但不能复用 2.4 的统一周窗口条件，因为 2.6 的下界随作品变化。

## 8. 报告生成、重试与强制再生

### 8.1 预览

无副作用预览直接从当前数据库构建 2.6，不写 `GeoReport`、不保存快照、不调用 LLM。重复预览可以随着投影事实变化。

### 8.2 首次正式生成

```text
读取/构建历史引用快照
  -> 校验快照结构
  -> 写 report_work_citation_history_snapshot + hash 并提交短事务
  -> 构建完整 context（2.6 从已保存快照读取）
  -> 沿用第 3 章 LLM 审计流程
  -> Jinja HTML
  -> Chromium PDF
  -> OSS
```

快照必须在 Chromium 渲染和 OSS 调用前提交。即使渲染或上传失败，同一报告重试也读取已保存快照，不重新查询历史作品事实。

### 8.3 同一报告重试

存在快照时：

1. 校验 schema、报告身份和 hash；
2. 把快照中的 `section` 注入 `work_citation_history`；
3. 不执行历史引用查询；
4. 后续软删除、URL/标题更新或投影补算不改变重试输出。

### 8.4 强制再生

创建下一代报告时深拷贝来源报告的历史快照与 hash。Worker 对子版本只读该快照。

来源报告快照缺失或非法时：

- 返回 HTTP 409、`code=40923`；
- 不创建子版本；
- 错误详情只列缺失/非法字段，不包含文章 URL、Prompt 文本或快照正文；
- 不回退实时历史事实。

本设计不升级现有 `data_scope_snapshot.scope_schema_version=3`，因为历史作品快照具有不同的敏感度、生命周期和校验规则，应独立版本化。

## 9. 数据库变化

新增 Alembic revision `geo_monitoring_0062`，下接当前 head `geo_monitoring_0061`：

| 列 | 类型 | 可空 | 说明 |
| --- | --- | --- | --- |
| `report_work_citation_history_snapshot` | JSON/JSONB 项目统一类型 | 是 | 2.6 冻结事实；历史报告保持 `NULL` |
| `report_work_citation_history_hash` | `VARCHAR(64)` | 是 | 规范 JSON SHA-256 |

不回填历史行，不扫描生产作品事实，不修改或删除既有报告文件。downgrade 只删除这两列。

## 10. 安全、性能与容量

- 只处理调用方已完成项目/租户鉴权后的 `project_id`；查询仍显式限定项目。
- Jinja 保持 autoescape；URL 与 Prompt 不使用 `safe`。
- 内部快照不进入普通 API、日志、错误详情或 LLM 输入。
- 全历史查询使用现有事件索引，并以批量聚合避免 N+1。
- 不使用 `WorkCitationDaily` 与事件表相加，避免重复计数。
- 不静默截断。符合条件的作品很多时允许 PDF 增页；Chromium 超时沿用报告失败/重试机制，不交付缺失部分的 PDF。
- 卡片使用 `break-inside: avoid`，单个超长问题文本允许换行，不能溢出页面。

## 11. 文件影响

| 文件 | 变更职责 |
| --- | --- |
| `backend/app/geo_monitoring/reports/competitive_periodic_work_citation_history.py` | 新增历史聚合、Pydantic 快照 Schema、校验与 context 转换 |
| `backend/app/geo_monitoring/reports/competitive_periodic_context.py` | 注入 `work_citation_history` 与章节状态；预览走实时构建，正式生成可接收冻结快照 |
| `backend/app/geo_monitoring/templates/report/competitive_periodic_v2.html.j2` | 新增 2.6 标题、说明、全部卡片与空态 |
| `backend/app/geo_monitoring/reports/storage.py` | ORM 字段、首次冻结、重试读取、hash 校验与 Worker 接线 |
| `backend/app/geo_monitoring/reports/periodic_service.py` | 强制再生来源校验与快照深拷贝 |
| `backend/alembic/versions/20260914_0062_geo_monitoring_report_work_citation_history_snapshot.py` | 新增/删除两列 |
| `backend/tests/geo_monitoring/reports/test_competitive_periodic_work_citation_history.py` | 历史时间边界、软删除、字段、排序、全量与快照校验 |
| `backend/tests/geo_monitoring/reports/test_competitive_periodic_context.py` | context 接线与章节状态 |
| `backend/tests/geo_monitoring/reports/test_competitive_periodic_html.py` | 2.6 位置、字段、空态、超过 5 篇不截断 |
| `backend/tests/geo_monitoring/reports/test_periodic_report_regeneration.py` | 首次冻结、失败重试稳定、强制再生复制、legacy 拒绝 |
| `backend/tests/geo_monitoring/reports/test_api.py` | 内部历史快照字段不出普通 API |
| `docs/change-notes/competitive-periodic-v2-historical-work-citations.md` | 实施后的监测侧契约、部署和验证记录 |

本功能分支不直接修改监测总 API 文档与原型/API 映射总文档；集成阶段依据 change-note 同步二期报告章节说明与 `40923` 的新增触发条件。

## 12. 测试与验收

### 12.1 业务口径

- [ ] 本周无引用、历史上有引用且当前未删除的作品出现在 2.6；
- [ ] `business_at < work.created_at` 的回看事件不进入 2.6；
- [ ] `business_at == work.created_at` 的事件进入 2.6；
- [ ] `business_at == period_end` 的事件不进入 2.6；
- [ ] 已软删除作品不展示；
- [ ] 从未被引用的未删除作品不展示；
- [ ] 6 篇及以上符合条件作品全部展示，不截断为 5；
- [ ] 引用次数按事件行计数，不按 `matched_citation_count`；
- [ ] 引用平台和 Prompt 去重，完整问题文本与数量一致；
- [ ] 排序为引用次数降序、最近引用降序、work_id 升序。

### 12.2 稳定性与安全

- [ ] 首次正式生成在 PDF 渲染前持久化快照与正确 hash；
- [ ] 模拟 Chromium 失败后修改/删除作品并补充历史事件，重试仍输出原快照；
- [ ] 强制再生子版本深拷贝来源快照且不查询实时 2.6 数据；
- [ ] legacy 来源快照为空时返回 `40923` 且不创建新版本；
- [ ] 普通报告列表、详情与触发响应不包含两个内部字段；
- [ ] 新历史快照不进入 `report_llm_input_snapshot`；
- [ ] HTML 自动转义恶意标题、URL 和 Prompt；
- [ ] 大量卡片分页时标题、表格和长文本不溢出。

### 12.3 验证命令

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\reports\test_competitive_periodic_work_citation_history.py
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\reports\test_competitive_periodic_context.py backend\tests\geo_monitoring\reports\test_competitive_periodic_html.py backend\tests\geo_monitoring\reports\test_periodic_report_regeneration.py backend\tests\geo_monitoring\reports\test_api.py
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\reports
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini heads
backend\.venv\Scripts\alembic.exe -c backend\alembic.ini upgrade head --sql
git diff --check
```

PDF 视觉验收使用固定富数据夹具，至少包含：无发布时间、长 URL、长中文问题、两个引用平台、6 篇以上历史被引作品和多页输出。

## 13. 发布与回滚

发布顺序：先执行 Alembic `upgrade head`，再发布 API/Worker 代码。新增列可空，升级不需要停写作品引用事实。

应用回滚到旧版本时，新列会被忽略；默认不 downgrade 数据库。确需 downgrade 时先确认没有依赖 2.6 快照的待处理/失败报告，再仅删除新增列。已经生成并上传的 PDF 不删除。

## 14. 验收结论

本设计以“作品入库时间”为逐行历史下界、以“周报周期结束”为统一上界，在不改变 2.1～2.5 的前提下，为 2.6 提供全部未删除、历史曾被引用作品的确定性明细；同时通过独立内部快照保证正式报告重试和强制再生可复现，并避免把完整 URL 与 Prompt 暴露到普通 API 或 LLM。
