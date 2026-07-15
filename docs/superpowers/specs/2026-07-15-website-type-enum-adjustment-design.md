# 网站类型枚举调整设计（2026-07-15）

## 背景

现有网站类型枚举为 8 类（`official_site` / `industry_vertical` / `authority_media` / `social_forum` / `video_platform` / `ecommerce_ota` / `encyclopedia` / `other`），定义于 `metadata.py`（展示字典与存储映射）、`domain_source_types.py`（大模型分类与规则表）、`models.py` + `alembic 0022`（DB check 约束）、`agents/prompts.py`（LLM 分类提示词）。

业务口径调整，需将枚举改为下列 8 类。经比对，现有 value 无法准确表达新分类（官网需拆成政府/企业两类、视频无独立类别、新增本地生活/OTA），按需求规则采用「删除旧 value、新增新 value」，仅 `other` 复用旧 value。

## 新枚举（唯一复用 `other`）

| # | code | label |
| --- | --- | --- |
| 1 | `ota_travel` | OTA/旅行平台 |
| 2 | `government_official` | 政府/权威机构官网 |
| 3 | `enterprise_official` | 企业/景区官网 |
| 4 | `news_media` | 新闻/行业媒体 |
| 5 | `content_social` | 内容社区/社交媒体 |
| 6 | `local_life` | 本地生活/消费决策 |
| 7 | `encyclopedia_qa` | 百科/知识问答 |
| 8 | `other` | 其他/未分类（复用旧 value） |

## 旧 → 新映射

### provider 存储值（`_SOURCE_STORAGE_MAPPINGS`，兼容历史数据展示）

| 旧 storage_value | → 新 display_code |
| --- | --- |
| `web` | `news_media` |
| `official` | `enterprise_official` |
| `media` | `news_media` |
| `social` | `content_social` |
| `video` | `content_social` |
| `ecommerce` | `local_life` |

### 规则表 `_RULES` 重新归类

- `encyclopedia_qa`：baike.baidu.com、wikipedia.org、zh.wikipedia.org、wikiwand.com、quora.com、zhihu.com
- `ota_travel`：ctrip.com、trip.com、fliggy.com、booking.com、airbnb.com、klook.com
- `local_life`：taobao.com、tmall.com、jd.com、meituan.com、dianping.com
- `content_social`（视频 + 社交合并）：bilibili.com、youtube.com、douyin.com、kuaishou.com、ixigua.com、youku.com、iqiyi.com、v.qq.com、tieba.baidu.com、weibo.com、xiaohongshu.com、xhslink.com、douban.com、reddit.com、facebook.com、instagram.com、twitter.com、x.com、linkedin.com
- `news_media`：people.com.cn、xinhuanet.com、cctv.com、cntv.cn、china.com.cn、chinanews.com.cn、thepaper.cn、yicai.com、caixin.com、sina.com.cn、163.com、sohu.com、qq.com
- `government_official`：`.gov.cn` 后缀（匹配各级政府站点）

### 官网拆分

- 政府域（`.gov.cn` 后缀）→ `government_official`
- 项目 / 品牌官方域名匹配 → `enterprise_official`（替换原 `official_site` 分支）

`_UNTRUSTED_EXISTING_SOURCE_TYPES = {"web", "other"}` 保留：`web` 笼统、`other` 为降级值，均不作为可信 provider 值复用。历史 citation 中的旧 code（如 `official_site`、`authority_media`）在新枚举下不可信，新 Run 将重新分类。

## DB 迁移（新建 alembic 0023，不改已发布的 0022）

- `drop` 旧 check 约束 `ck_geo_domain_source_type_source_type` → `create` 新约束（新 8 值）
- `DELETE FROM geo_domain_source_type`（清空缓存，配合升版本）
- 升级 `CLASSIFIER_VERSION` → `domain-source-type-v1.1.0`（旧缓存自然失效，新 Run 重新分类）
- SQLite（测试）用 `batch_alter_table` 重建 check 约束
- downgrade 恢复旧 check 约束（缓存数据不恢复）
- 历史 `geo_answer_citation.source_type` **不批量改写**，靠展示映射兼容

## LLM 提示词（`agents/prompts.py` `classify_domain_source_types`）

更新 8 类 code 说明；新互斥优先级链：

`encyclopedia_qa > ota_travel > local_life > content_social > news_media > government_official > enterprise_official > other`

## 改动文件清单

- `backend/app/geo_monitoring/services/metadata.py`：`_SOURCE_TYPE_ITEMS`、`_SOURCE_STORAGE_MAPPINGS`（`resolve_display_source_type` 逻辑不变，派生表自动更新）
- `backend/app/geo_monitoring/services/domain_source_types.py`：`VALID_SOURCE_TYPES`、`CLASSIFIER_VERSION`、`_RULES`、`classify_domain_by_rule`（官网拆分）、hardcoded `official_site`→`enterprise_official`
- `backend/app/geo_monitoring/models.py`：`DomainSourceType` check 约束
- `backend/alembic/versions/20260715_0023-geo_monitoring_0023_source_type_enum_adjustment.py`（新增）
- `backend/app/geo_monitoring/agents/prompts.py`：分类提示词
- 测试：`test_metadata_api.py`、`test_domain_source_type_classifier.py`、`test_source_analysis_api.py` 及其他涉及 source_type 的测试

## 无需改动（动态映射）

`source_analysis.py`、`reports/renderer.py`、`agents/schemas.py`、`schemas.py`（通用结构）均通过 `resolve_display_source_type` 动态映射或无硬编码枚举值。

## 测试策略

TDD：先更新测试断言为新 code（Red），再改实现（Green）。验证命令：

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend/tests/geo_monitoring/test_metadata_api.py backend/tests/geo_monitoring/test_domain_source_type_classifier.py backend/tests/geo_monitoring/test_source_analysis_api.py
backend\.venv\Scripts\python.exe -m pytest -v backend/tests/geo_monitoring
```

## 文档

- 更新现有变更片段 `docs/change-notes/PA-domain-source-type-classification.md`：新旧枚举差异、复用 `other`、影响接口 / 页面 / 测试
- 小幅同步 `docs/采集任务生命周期说明.md` 措辞（新分类口径）
- 不直接修改 `docs/API接口文档.md` 与 `docs/原型功能_API映射整合精简版.md`（集成阶段统一同步）
