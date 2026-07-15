# 信源域名 URL 明细接口设计

**日期：** 2026-07-15  
**分支：** `feat/geo-page-analytics`  
**状态：** 已确认  
**所属模块：** 信源引用分析

## 1. 背景

现有信源引用分析接口 `GET /api/geo-monitoring/projects/{project_id}/source-analysis` 以 `domain` / `source_name` 为站点聚合粒度，可展示站点引用总量、引用率和各平台矩阵，但不能展开查看某个站点在一次监测运行中具体引用了哪些 URL。

本需求新增一个运行级明细接口：调用方传入 `run_id` 和 `domain`，接口返回该 domain 下所有有效 URL。相同 URL 按确定的规范化规则去重，每个 URL 同时返回总引用次数、各平台引用次数和用于前端展示的标题。

## 2. 目标

- 按一次监测运行和一个精确 domain 查询引用 URL。
- 相同规范化 URL 只返回一行。
- 统计每个 URL 的引用总次数。
- 统计每个 URL 在 Run 各平台中的引用次数，无引用的平台返回 `0`。
- 返回 `geo_answer_citation.title` 的确定性代表值，供前端与 URL 配合展示。
- 提供稳定排序和分页结构。
- 复用现有 Run 存在性、租户权限、domain 规范化及统一响应规范。

## 3. 非目标

- 不修改现有 `source-analysis` 页面级聚合接口。
- 不聚合多个 Run，也不默认选择最近 Run。
- 不将根域名与子域名合并。
- 不新增数据库表、字段或 Alembic 迁移。
- 不访问、抓取或校验 URL 指向的外部网页。
- 不提供时间范围、信源类型、关键词或平台筛选。
- 不在本接口内返回正文、引用摘要、站点名称或图标。
- 不直接修改 `docs/API接口文档.md` 或 `docs/原型功能_API映射整合精简版.md`；功能实现阶段通过 `docs/change-notes/` 提交变更片段。

## 4. 方案比较

### 方案 A：新增运行级 URL 明细接口（采用）

```http
GET /api/geo-monitoring/runs/{run_id}/source-urls?domain=example.com
```

优点：URL 明细天然归属于一次 Run；入参简洁；只需复用 Run 权限校验；URL 分页不与站点分页耦合。缺点：路由与现有项目级信源分析接口不在同一层级。

### 方案 B：新增项目级信源分析子接口

```http
GET /api/geo-monitoring/projects/{project_id}/source-analysis/urls?run_id=101&domain=example.com
```

优点：与信源分析页面接口集中。缺点：`project_id` 与必填 `run_id` 信息重复，还要额外校验项目与 Run 的归属关系。

### 方案 C：扩展现有信源聚合接口

在 `/projects/{project_id}/source-analysis` 的站点行中嵌套 URL 明细。优点：前端请求次数少。缺点：显著放大响应体，站点分页与 URL 分页难以兼容，也会增加现有接口的查询成本。

采用方案 A，以保持接口职责和分页边界清晰。

## 5. 接口契约

### 5.1 基本信息

| 项目 | 说明 |
| --- | --- |
| 接口名称 | 查询运行内指定信源域名的 URL 明细 |
| 请求方式 | `GET` |
| 接口路径 | `/api/geo-monitoring/runs/{run_id}/source-urls` |
| 响应格式 | `{ "code": 0, "message": "success", "data": {} }` |

### 5.2 入参

| 参数 | 位置 | 类型 | 必填 | 约束 | 说明 |
| --- | --- | --- | --- | --- | --- |
| `run_id` | Path | integer | 是 | `>= 1` | 监测运行 ID |
| `domain` | Query | string | 是 | 非空，最长 255 | 信源域名，规范化后精确匹配 |
| `page` | Query | integer | 否 | `>= 1`，默认 `1` | 当前页 |
| `page_size` | Query | integer | 否 | `1–100`，默认 `20` | 每页 URL 数量 |

`domain` 复用 `normalize_domain` 口径：去除首尾空白、转小写、去尾点，并去除最前面的 `www.`。规范化结果必须是合法域名。匹配采用完全相等，不包含子域名。例如查询 `example.com` 不包含 `news.example.com`，但输入 `www.example.com` 会规范化为 `example.com`。

### 5.3 成功响应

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

### 5.4 出参字段

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `run_id` | integer | 实际查询的 Run ID |
| `domain` | string | 规范化后的查询 domain |
| `has_citation_data` | boolean | 目标 domain 是否至少存在一个有效 URL |
| `platform_columns` | array | 平台列，顺序以 Run 的 `platform_codes` 为准 |
| `platform_columns[].platform_code` | string | 平台编码 |
| `urls.items` | array | 当前页 URL 聚合行 |
| `urls.total` | integer | 去重后的 URL 总数，不是引用次数 |
| `urls.page` | integer | 当前页码 |
| `urls.page_size` | integer | 每页数量 |

`urls.items[]` 字段：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `url` | string | 规范化后用于去重和展示的 URL |
| `title` | string/null | 该 URL 的代表标题；所有标题为空时为 `null` |
| `citation_count` | integer | 当前 Run、当前 domain 下该 URL 的总引用次数 |
| `platform_values` | array | 各平台引用次数，顺序与 `platform_columns` 一致 |

`platform_values[]` 字段：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `platform_code` | string | 平台编码 |
| `citation_count` | integer | 该 URL 在该平台中的引用次数，无引用时为 `0` |

### 5.5 空数据

Run 存在但目标 domain 没有有效 URL 时返回成功：

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "run_id": 101,
    "domain": "example.com",
    "has_citation_data": false,
    "platform_columns": [
      {"platform_code": "qwen"},
      {"platform_code": "deepseek"}
    ],
    "urls": {
      "items": [],
      "total": 0,
      "page": 1,
      "page_size": 20
    }
  }
}
```

## 6. 统计口径

### 6.1 引用记录范围

数据来源为 `geo_answer_citation`，通过以下关系限定 Run：

```text
geo_query_task.run_id
  → geo_answer.task_id
  → geo_answer_citation.answer_id
```

只统计 `QueryTask`、`Answer` 和 `AnswerCitation` 均未软删除的记录。每条满足条件的 `AnswerCitation` 计为一次引用。

本接口必须读取 URL 明细和标题，因此不使用只保存域名级聚合快照的 `SourceStat`。

### 6.2 引用 domain 解析

对每条 citation：

1. 优先规范化 `AnswerCitation.domain`。
2. `domain` 为空或规范化无效时，从 `AnswerCitation.url` 的 hostname 推导并规范化。
3. 解析结果必须与请求参数规范化后的 domain 完全相等。
4. 根域名与子域名不合并。

如果记录中的有效 `domain` 与 URL hostname 不一致，以记录中的 `domain` 为准。

### 6.3 URL 有效性与规范化

URL 必须是具备 `http` 或 `https` scheme 且包含 hostname 的绝对 URL。空 URL、相对 URL或无法解析的 URL 跳过，不影响其他记录。

规范化按以下顺序执行：

1. 去除字符串首尾空白。
2. 使用标准 URL 解析器拆分 URL。
3. scheme 和 hostname 转为小写。
4. 删除 fragment，即 `#` 及其后内容。
5. 保留端口、路径和 query 的原始语义。
6. 用规范化后的各部分重建 URL，并以重建结果作为去重键和响应中的 `url`。

以下内容不做额外归一化，因此仍视为不同 URL：

- 不同 path。
- 不同 query 值或 query 参数顺序。
- 有无尾斜杠。
- 不同百分号编码形式。
- `www.example.com` 与 `example.com` 两种 URL hostname；domain 过滤会将开头 `www.` 归一化，但 URL 去重键不会删除 `www.`。
- 显式端口与默认端口省略形式。

示例：

| 原始 URL | 规范化 URL | 是否与第一行合并 |
| --- | --- | --- |
| `HTTPS://EXAMPLE.COM/a?id=1#top` | `https://example.com/a?id=1` | 基准 |
| `https://example.com/a?id=1#bottom` | `https://example.com/a?id=1` | 是 |
| `https://example.com/a?id=2` | `https://example.com/a?id=2` | 否 |
| `https://example.com/a/?id=1` | `https://example.com/a/?id=1` | 否 |

### 6.4 引用次数

- `citation_count`：同一规范化 URL 对应的 citation 行数。
- `platform_values[].citation_count`：同一规范化 URL、同一 `Answer.platform_code` 对应的 citation 行数。
- 每条 URL 必须满足：`citation_count = sum(platform_values[].citation_count)`。
- Run 中存在但未引用该 URL 的平台必须返回 `0`，保证前端矩阵列稳定。

平台列按 `MonitorRun.platform_codes` 原顺序去重生成。正常数据下，Answer 平台应属于该列表；为避免异常历史数据造成总数与平台合计不一致，实现应将实际查询到但未出现在 Run 配置中的平台追加到列尾，并按 `platform_code` 升序排列这些追加项。

### 6.5 代表标题

同一规范化 URL 可能对应多个 `AnswerCitation.title`。代表标题按以下确定性规则选择：

1. 标题去除首尾空白；空字符串视为无标题。
2. 按清理后的非空标题原文进行区分，大小写不同的标题视为不同值。
3. 选择出现次数最多的标题。
4. 次数相同时，选择该标题对应的最小 `AnswerCitation.id` 更小者。
5. 全部标题为空时返回 `null`。

标题不参与 URL 去重，也不影响引用次数。

### 6.6 排序与分页

聚合完成后按以下顺序排序：

1. `citation_count` 降序。
2. `url` 升序。

排序完成后分页。`urls.total` 为分页前的去重 URL 数量。

## 7. 实现设计

### 7.1 API 层

文件：`backend/app/geo_monitoring/api/source_analysis.py`

新增运行级 GET 路由，负责 Path / Query 参数约束、调用服务和使用 `success(data)` 包装统一响应。现有 `source_analysis.router` 已在 `backend/app/geo_monitoring/api/__init__.py` 注册，因此无需新增 router 注册。

### 7.2 Schema 层

文件：`backend/app/geo_monitoring/schemas.py`

新增 Pydantic 出参模型，建议至少包含：

- `SourceUrlPlatformColumnRead`
- `SourceUrlPlatformValueRead`
- `SourceUrlItemRead`
- `SourceUrlPageRead`
- `SourceUrlAnalysisRead`

模型必须表达 `title: str | None`、分页字段及平台计数结构。API 是否声明统一 envelope 的 `response_model` 应沿用项目现有统一响应实现，不为本接口单独引入新的 envelope 体系。

### 7.3 Service 层

文件：`backend/app/geo_monitoring/services/source_analysis.py`

新增职责明确的小函数：

- URL 规范化纯函数：解析并返回规范化 URL，失败返回 `None`。
- 标题清理及代表标题选择函数。
- citation 查询函数：单次联表查询所需标量列。
- 聚合函数：构建 URL 总数、标题候选和平台计数。
- 对外服务函数 `get_source_urls`：Run 校验、domain 校验、查询、聚合、排序、分页及响应组装。

查询只选择聚合需要的字段：

```text
AnswerCitation.id
AnswerCitation.domain
AnswerCitation.url
AnswerCitation.title
Answer.platform_code
```

初版采用单次数据库查询加 Python 聚合，原因是 URL 规范化包含 hostname 解析、fragment 删除及跨 PostgreSQL / SQLite 一致性要求。该实现避免 N+1，时间复杂度为 `O(n + u log u)`，空间复杂度为 `O(u + t)`；其中 `n` 为 Run 中 citation 数，`u` 为目标 domain 的去重 URL 数，`t` 为标题候选数量。

如果未来单个 Run 的引用规模明显增长，可另行评估持久化 `normalized_url` 或数据库表达式索引；本需求不预先增加数据结构。

### 7.4 数据库与迁移

不修改数据库结构，不新增 Alembic migration。现有关系和索引用于按 Run、Answer 关联查询：

- `QueryTask` 的 Run 关联约束/索引。
- `Answer.task_id` 唯一约束。
- `AnswerCitation(answer_id, citation_no)` 唯一约束。
- `AnswerCitation.domain` 索引。

## 8. 错误与边界处理

| 场景 | HTTP 状态 | 业务码 | 行为 |
| --- | --- | --- | --- |
| Run 不存在或当前租户不可见 | 404 | `40400` | 复用 `get_run` 口径 |
| `run_id < 1` | 422 | `422` | FastAPI 参数校验失败 |
| `domain` 缺失、为空、超长或规范化无效 | 422 | `422` | 参数/服务校验失败 |
| `page` 或 `page_size` 越界 | 422 | `422` | FastAPI 参数校验失败 |
| Run 存在但 domain 无有效 URL | 200 | `0` | 返回空分页 |
| 单条存储 URL 无效 | 200 | `0` | 跳过该行，继续处理其他记录 |

任何状态的已存在 Run 均允许查询。对于尚未进入终态的 Run，响应是请求时刻已有数据的快照，后续采集可能改变统计结果；接口不额外返回“数据是否最终完成”字段，调用方可从现有 Run 详情获取运行状态。

## 9. 安全性与稳定性

- 复用 `get_run` 的租户权限边界，不能仅按裸 `run_id` 直接查询 citation。
- 全部数据库条件使用 SQLAlchemy 参数绑定，不拼接用户输入。
- 接口只返回已存储 URL 和标题，不向目标 URL 发起网络请求，避免 SSRF。
- 无效存储数据按行隔离，不能使整个接口失败。
- URL 和 title 通过 JSON 返回，由前端负责安全渲染；前端不得将 title 当作 HTML 注入。
- 不记录完整查询结果或外部 URL 内容到新增日志，避免放大日志量或泄露 URL query 中可能存在的业务参数。

## 10. 测试设计

实施时使用 Red-Green TDD，测试文件优先放在 `backend/tests/geo_monitoring/test_source_analysis_api.py`。

至少覆盖以下场景：

1. 同一 URL 重复出现时只返回一行，总次数正确。
2. 同一 URL 在多个平台出现时，各平台次数和总次数正确。
3. Run 中未引用该 URL 的平台返回 `0`。
4. scheme、hostname 大小写及 fragment 差异正确去重。
5. path、query、query 顺序、尾斜杠不同的 URL 不合并。
6. domain 输入去除 `www.` 后精确匹配，但不包含子域名。
7. citation 的 domain 为空或无效时可从 URL hostname 推导。
8. citation 存在有效 domain 时优先使用该值，即使 URL hostname 不同。
9. 多标题时选择最高频标题。
10. 标题次数并列时选择最小 citation ID 对应的标题。
11. 标题清理首尾空白；全部为空时返回 `title=null`。
12. 空 URL、相对 URL、非法 URL及软删除记录不进入统计。
13. 按总次数降序、URL 升序排序，并在排序后正确分页。
14. 空数据返回稳定的空分页和完整平台列。
15. Run 不存在、domain 非法、分页参数非法时返回约定错误。
16. 非终态 Run 可返回当前已有引用。
17. 实际 Answer 平台未列在 Run 配置时仍追加平台列，并保持总次数等于平台次数之和。

建议验收命令：

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_source_analysis_api.py
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring
```

如果监测域完整回归涉及报告存储测试，应按仓库 Windows 说明使用工作区内 `--basetemp .pytest-tmp` 并申请相应权限。

## 11. 文档同步

功能实现阶段新增 `docs/change-notes/PA-source-url-details.md`，至少记录：

- 新增接口路径、请求参数和响应字段。
- URL/domain/标题去重与统计口径。
- `40400`、`422` 和空数据行为。
- 对信源分析页面功能点的覆盖。
- 自动化测试范围。
- 不影响采集生命周期、`.env.example`、README、Docker 或部署配置。

当前功能分支不直接修改两份总文档；代码合入后由 `main` 或指定文档集成分支将 change-note 同步到 `docs/API接口文档.md` 和原型映射总文档，并更新 `_integration-log.md`。

## 12. 验收标准

- 接口必须要求有效的 `run_id` 和 `domain`。
- domain 规范化后精确匹配，不合并子域名。
- 每个规范化 URL 只返回一行。
- URL 总引用次数和各平台引用次数均准确，且二者满足求和不变量。
- 平台列稳定，无引用平台返回 `0`。
- `title` 与 `url` 同级返回，选择规则确定且有测试覆盖。
- 排序、分页、空数据和错误响应符合契约。
- 查询无 N+1，不调用外部网络，不新增数据库迁移。
- 相关专项测试和监测域回归通过。
- 功能实现阶段已提交对应 change-note，未直接改动两份总文档。
