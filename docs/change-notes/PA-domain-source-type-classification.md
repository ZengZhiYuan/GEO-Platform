# PA: 信源域名类型智能分类

## 变更摘要

新增全局 `domain -> source_type` 分类缓存表 `geo_domain_source_type`，复用现有 `geo_answer_citation.source_type` 作为当前 Run 的引用类型快照，不新增 `site_type` 字段。每次 Run 进入分析时，先对当前 Run 未删除引用域名去重分类，再持久化 `SourceStat` 等分析结果。

## 接口影响

- 无新增公开接口、请求字段或响应字段。
- `GET /api/geo-monitoring/answers/{answer_id}` 的 `citations[].source_type` 语义从“上游/旧存储值”变为新 Run 的真实 8 类分类快照。
- `GET /api/geo-monitoring/projects/{project_id}/source-analysis`、`/source-analysis/type-trends`、`/source-analysis/export` 的字段结构不变，但新 Run 的类型分布、筛选、趋势和 CSV 导出会使用真实分类结果。
- 保留历史存储值映射兼容：`web`、`official`、`media`、`social`、`video`、`ecommerce` 等旧值仍由展示字典映射；不会批量改写历史数据。

## 8 种类型 code

| code | 含义 |
| --- | --- |
| `official_site` | 官网/官方 |
| `industry_vertical` | 独立站/行业垂直 |
| `authority_media` | 官媒/权威媒体 |
| `social_forum` | 社交/论坛 |
| `video_platform` | 视频平台 |
| `ecommerce_ota` | 电商平台/OTA |
| `encyclopedia` | 百科/知识库 |
| `other` | 其他/未分类 |

## 数据与流程

- 新增表：`geo_domain_source_type`，字段包括 `domain`、`source_type`、`classification_source`、`classifier_version`、`model_name`、`classified_at` 和项目统一 `BaseModel` 公共字段。
- 约束：`domain` 全局唯一，`source_type` 普通索引，`source_type` / `classification_source` 均使用数据库 check constraint，不使用 PostgreSQL enum。
- 分类顺序：项目 / 品牌配置的官网域名规则优先于全局缓存；其余域名按有效缓存、可信 provider 类型、确定性规则、Agent LLM 的顺序处理。
- 域名规范化：小写、去首尾空白、去尾点、去最前 `www.`，保留完整 hostname，不折叠注册主域名。
- 新 Run 生效：只回填当前及未来 Run 的 `AnswerCitation.source_type`；migration 不 backfill 历史 `geo_answer_citation`。
- 模力指数：上游无可信 8 类 code 时不再伪造 `source_type="web"`，新引用先保存为 `null`，等待分析前分类。

## 降级与可观测性

- LLM 技术失败、超时、非法枚举、重复 domain、额外 domain 或遗漏 domain 时，当前 Run 对应引用降级为 `other`。
- 技术失败产生的 `other` 不写入全局缓存，后续 Run 可重试；LLM 明确返回 `other` 时正常缓存。
- 分类摘要写入 `geo_agent_execution.agent_code=source_domain_classifier`，包含去重域名数、缓存命中数、规则命中数、LLM 分类数、LLM 调用次数、成功数、降级数、分类器版本和模型名。
- 存在分类降级时，分析阶段按现有 Agent 失败口径进入 `partial_success`，不阻止确定性指标和信源聚合落库。

## 文档与配置影响

- 已同步 `docs/采集任务生命周期说明.md`：新增分析前域名分类步骤。
- 已同步 README 的 Alembic head 与迁移链；不影响 `.env.example` 和部署配置，未新增环境变量。
- 不直接修改 `docs/API接口文档.md` 与 `docs/原型功能_API映射整合精简版.md`，由集成阶段统一同步。

## 自动化测试

- 新增 `backend/tests/geo_monitoring/test_domain_source_type_classifier.py` 覆盖域名规范化、缓存 / 规则 / LLM 混合分类、批量拆分、非法 / 重复 / 额外 / 遗漏输出、部分合法保存、失败不缓存、LLM 明确 `other` 缓存、版本过期、当前 Run 限定、软删除过滤、幂等、无引用跳过、分析前分类和 `SourceStat` 一致性。
- 更新 `backend/tests/geo_monitoring/analysis/test_sources.py` 覆盖尾点、URL 输入拒绝、无效 hostname 和子域名不合并。
- 更新 `backend/tests/geo_monitoring/test_molizhishu_collection.py` 覆盖模力指数新引用不再写入伪造 `web`。
- 回归 `backend/tests/geo_monitoring/test_source_analysis_api.py`、`backend/tests/geo_monitoring/test_molizhishu_collection.py`、`backend/tests/geo_monitoring/agents/test_graph.py`、`backend/tests/geo_monitoring/test_molizhishu_analysis_regression.py`。
