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

---

## 枚举口径调整（8 类重排，2026-07-15）

网站类型枚举从旧 8 类（`official_site` / `industry_vertical` / `authority_media` / `social_forum` / `video_platform` / `ecommerce_ota` / `encyclopedia` / `other`）调整为业务新 8 类。旧 value 无法准确表达新分类（官网需拆为政府 / 企业两类、视频无独立类别、新增本地生活与独立 OTA），按「删除旧 value、新增新 value」处理，仅 `other` 复用旧 value。

### 新 8 类 code

| code | label |
| --- | --- |
| `ota_travel` | OTA/旅行平台 |
| `government_official` | 政府/权威机构官网 |
| `enterprise_official` | 企业/景区官网 |
| `news_media` | 新闻/行业媒体 |
| `content_social` | 内容社区/社交媒体 |
| `local_life` | 本地生活/消费决策 |
| `encyclopedia_qa` | 百科/知识问答 |
| `other` | 其他/未分类（复用旧 value） |

### 旧 → 新映射

- provider 存储值（兼容历史展示）：`web→news_media`、`official→enterprise_official`、`media→news_media`、`social→content_social`、`video→content_social`、`ecommerce→local_life`。
- 规则域名重新归类：电商购物（taobao/tmall/jd/meituan/dianping）→`local_life`；OTA/旅行（ctrip/trip/fliggy/booking/airbnb/klook）→`ota_travel`；视频 + 社交（bilibili/douyin/weibo/xiaohongshu 等）→`content_social`；新闻媒体（people/xinhuanet/sina 等）→`news_media`；百科/问答（baike/zhihu/quora 等）→`encyclopedia_qa`；政府域 `.gov.cn` →`government_official`；项目/品牌官网域名 →`enterprise_official`。

### 枚举调整的数据与流程

- 新增 migration `geo_monitoring_0023`：`DELETE FROM geo_domain_source_type` 清空全局缓存；drop 旧 check 约束 `ck_geo_domain_source_type_source_type` 并重建为新 8 值。downgrade 恢复旧约束（缓存数据不恢复）。
- 分类器版本升级 `domain-source-type-v1.0.0` → `domain-source-type-v1.1.0`，旧缓存自然失效，新 Run 按新口径重新分类。
- 历史 `geo_answer_citation.source_type` 不批量改写，靠展示字典 `resolve_display_source_type` 兼容旧 provider 值。
- LLM 分类提示词 `classify_domain_source_types` 同步新 8 类说明与互斥优先级 `encyclopedia_qa > ota_travel > local_life > content_social > news_media > government_official > enterprise_official > other`。

### 接口与页面影响

- `GET /api/geo-monitoring/source-types` 的 `items` 与 `storage_mappings` 返回新 8 类与新映射。
- `source-analysis`、`type-trends`、`export` 的 `source_type` 取值与 `source_type_label` 改用新 code；同日趋势按 source_type 字符串升序，序列顺序随 code 改变。
- `answers/{id}` 的 `citations[].source_type` 自新 Run 起使用新 code。

### 枚举调整的自动化测试

- 更新 `backend/tests/geo_monitoring/test_metadata_api.py`、`test_domain_source_type_classifier.py`、`test_source_analysis_api.py`、`test_answer_export_api.py`、`agents/test_graph.py`、`reports/test_renderer.py`；`backend/tests/test_migration_baseline.py` 新增 0023 到迁移清单。
- 回归 `backend/tests/geo_monitoring`、`backend/tests/worker` 全量通过。

### 文档

- 同步 `docs/采集任务生命周期说明.md` 分析前分类规则措辞（新分类口径）。
- 不直接修改 `docs/API接口文档.md` 与 `docs/原型功能_API映射整合精简版.md`，由集成阶段统一同步。
