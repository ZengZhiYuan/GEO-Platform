# PA 运行级信源域名 URL 明细接口 变更片段

- 分支：`feat/geo-page-analytics`
- 设计依据：`docs/superpowers/specs/2026-07-15-source-url-details-design.md`
- 涉及接口：`GET /api/geo-monitoring/runs/{run_id}/source-urls`（含 `/api/v1/geo-monitoring` 兼容前缀，由现有 `source_analysis_router` + `build_router` 自动覆盖）
- 归属页面：数据大盘 / 信源引用分析（在现有 `source-analysis` 路由文件新增方法，复用其服务层工具与 `normalize_domain` / `get_run` 口径）

## 用途

在信源引用分析页面的站点行下钻查看某一次监测运行中某个精确域名具体被引用了哪些 URL：每个规范化 URL 一行，同时返回该 URL 的总引用次数、Run 各平台引用次数和代表标题。

## 入参

| 参数 | 位置 | 类型 | 必填 | 约束 | 说明 |
|------|------|------|------|------|------|
| `run_id` | Path | int | 是 | `>= 1` | 监测运行 ID |
| `domain` | Query | string | 是 | 非空，最长 255 | 信源域名，按 `normalize_domain` 规范化后精确匹配 |
| `page` | Query | int | 否 | `>= 1`，默认 `1` | 当前页 |
| `page_size` | Query | int | 否 | `1–100`，默认 `20` | 每页 URL 数量 |

`domain` 规范化口径（复用 `normalize_domain`）：去首尾空白、转小写、去尾点、去掉最前面的 `www.`，结果必须是含 `.` 的合法域名。匹配为完全相等，**不合并子域名**：查询 `example.com` 不包含 `news.example.com`；输入 `www.example.com` 会规范化为 `example.com`。

## 响应

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "run_id": 101,
    "domain": "example.com",
    "has_citation_data": true,
    "platform_columns": [
      {"platform_code": "qwen"},
      {"platform_code": "deepseek"}
    ],
    "urls": {
      "items": [
        {
          "url": "https://example.com/article?id=1",
          "title": "示例文章标题",
          "citation_count": 5,
          "platform_values": [
            {"platform_code": "qwen", "citation_count": 3},
            {"platform_code": "deepseek", "citation_count": 2}
          ]
        }
      ],
      "total": 1,
      "page": 1,
      "page_size": 20
    }
  }
}
```

### 出参字段

| 字段 | 类型 | 说明 |
|------|------|------|
| `run_id` | int | 实际查询的 Run ID |
| `domain` | string | 规范化后的查询 domain |
| `has_citation_data` | boolean | 目标 domain 是否至少存在一个有效 URL |
| `platform_columns[].platform_code` | string | 平台编码；顺序为 Run `platform_codes` 去重原序，实际查询到但未配置的平台按 `platform_code` 升序追加到列尾 |
| `urls.items[].url` | string | 规范化后用于去重和展示的 URL |
| `urls.items[].title` | string/null | 该 URL 的代表标题；所有标题为空时为 `null` |
| `urls.items[].citation_count` | int | 当前 Run、当前 domain 下该 URL 的总引用次数 |
| `urls.items[].platform_values[].citation_count` | int | 该 URL 在该平台的引用次数，无引用时为 `0` |
| `urls.total` | int | 去重后的 URL 总数（非引用次数） |
| `urls.page` / `urls.page_size` | int | 当前页码 / 每页数量 |

**不变量**：每个 URL 满足 `citation_count == sum(platform_values[].citation_count)`。

## 统计口径

### 引用记录范围

数据来源为 `geo_answer_citation`，经 `geo_query_task.run_id → geo_answer.task_id → geo_answer_citation.answer_id` 限定 Run，只统计三层均未软删除的记录；每条满足条件的 `AnswerCitation` 计为一次引用。本接口需读取 URL 明细与标题，**不使用**只保存域名级聚合快照的 `SourceStat`。

### domain 解析（逐条 citation）

1. 优先规范化 `AnswerCitation.domain`。
2. `domain` 为空或规范化无效时，从 `AnswerCitation.url` 的 hostname 推导并规范化。
3. 解析结果必须与入参规范化后的 domain 完全相等，否则不计入。
4. 记录中有效 `domain` 与 URL hostname 不一致时，以记录中的 `domain` 为准。

### URL 有效性与规范化

URL 必须是具备 `http` 或 `https` scheme 且包含 hostname 的绝对 URL；空 URL、相对 URL 或无法解析的 URL 跳过，不影响其他记录。

规范化顺序：去首尾空白 → 标准 URL 解析 → scheme 与 hostname 转小写 → 删除 fragment → 保留端口/路径/query 原始语义 → 用规范化各部分重建 URL（作为去重键和响应 `url`）。纯 Python 解析，跨 PostgreSQL / SQLite 一致，不依赖数据库函数。

以下差异**不做**额外归一化，视为不同 URL：不同 path、不同 query 值或 query 顺序、有无尾斜杠、不同百分号编码、`www.` 主机与非 `www.` 主机（domain 过滤会归一化开头 `www.`，但 URL 去重键不删 `www.`）、显式端口与默认端口省略形式。

示例：`HTTPS://EXAMPLE.COM/a?id=1#top` 与 `https://example.com/a?id=1#bottom` 合并为 `https://example.com/a?id=1`；`https://example.com/a?id=2`、`https://example.com/a/?id=1` 不合并。

### 引用次数

- `citation_count`：同一规范化 URL 的 citation 行数。
- `platform_values[].citation_count`：同一规范化 URL、同一 `Answer.platform_code` 的 citation 行数。
- Run 中存在但未引用该 URL 的平台返回 `0`。

### 代表标题

同一 URL 可能对应多个 `AnswerCitation.title`，按以下确定性规则选择：标题去首尾空白，空字符串视为无标题；按清理后的非空标题原文区分（大小写不同视为不同值）；选出现次数最多的标题；次数并列时选该标题对应的最小 `AnswerCitation.id` 更小者；全部为空返回 `null`。标题不参与 URL 去重，也不影响引用次数。

### 排序与分页

聚合完成后按 `citation_count` 降序、`url` 升序排序，再分页；`urls.total` 为分页前的去重 URL 数。

## 错误码

| code | 触发条件 |
|------|----------|
| `40400` | Run 不存在或当前租户不可见（复用 `get_run` 口径） |
| `422` | `run_id < 1`、`domain` 缺失/为空/超长/规范化无效、`page < 1`、`page_size` 越界等参数校验失败 |

### 空数据

Run 存在但目标 domain 无有效 URL 时返回 `code=0`、`has_citation_data=false`、`items=[]`、`total=0`，并回显完整 `platform_columns` 与规范化后的 `domain`。任何状态的已存在 Run 均允许查询；非终态 Run 返回请求时刻已有数据的快照。

## 原型功能覆盖

信源引用分析页面站点行下钻：展示该站点在一次运行中具体被引用的 URL 列表、每个 URL 的总引用次数与各平台引用次数矩阵、以及代表标题。不返回正文、引用摘要、站点名称或图标；不访问、抓取或校验 URL 指向的外部网页（无 SSRF）。

## 自动化测试

新增测试：`backend/tests/geo_monitoring/test_source_analysis_api.py`

- `test_source_urls_dedup_total_and_platform_counts`：同一 URL 去重，总次数/各平台次数正确，未引用平台返回 0，满足求和不变量
- `test_source_urls_normalize_scheme_host_fragment`：scheme/hostname 大小写、fragment 去重；path/query/尾斜杠差异不合并
- `test_source_urls_domain_exact_match_and_www_normalization`：domain 去除 `www.` 后精确匹配，不含子域名
- `test_source_urls_domain_derived_from_url_and_prefer_record`：domain 空或无效时从 URL hostname 推导；存在有效 domain 时优先使用记录值
- `test_source_urls_representative_title`：最高频标题；并列取最小 citation id；清理空白；全空返回 null
- `test_source_urls_skip_invalid_and_deleted`：空/相对/非法/非 http(s) URL 与软删除记录跳过
- `test_source_urls_sort_and_pagination`：按总次数降序、URL 升序排序后分页
- `test_source_urls_empty_data_returns_stable_page`：空数据返回稳定空分页与完整平台列
- `test_source_urls_param_and_run_errors`：Run 不存在 `40400`；`run_id<1`/domain 缺失/为空/非法/分页越界 `422`
- `test_source_urls_non_terminal_run_returns_current_citations`：非终态 Run 返回当前已采集引用
- `test_source_urls_appends_extra_platform_column`：Answer 平台未列在 Run 配置时追加平台列，保持求和不变量

验收命令（`backend/.venv`）：

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_source_analysis_api.py
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring
```

## 影响范围

- `docs/API接口文档.md`、`docs/原型功能_API映射整合精简版.md`：总文档，由 `main` 集成阶段统一更新，本分支不直接修改。
- 不涉及数据库结构变化（无新增表/字段/索引，无需 Alembic migration）。
- 不涉及采集生命周期、`.env.example`、README、Docker 或部署配置。
- 复用现有 `source_analysis_router`，无需新增 router 注册。
