# 作品批量状态查询与 URL 修改开发设计

**日期：** 2026-09-10
**所属领域：** `geo_monitoring` / 作品引用追踪
**状态：** 待评审
**目标分支：** `dev-feat/zzy-add_work_related_interfaces`

## 1. 背景

当前作品引用追踪已提供批量新增、作品列表、作品详情和删除接口，但缺少以下面向调用方的轻量能力：

1. 根据一组作品 ID 一次性读取作品标题、URL 与链接状态；
2. 根据一组作品 ID 一次性替换作品主 URL。

现有作品 URL 不只是展示字段。`geo_tracked_work.source_url` 之外，系统还维护规范化 URL、匹配版本、匹配哈希、规范化域名、`submitted/redirect/canonical` 别名、链接检查状态以及作品引用投影。因此，URL 修改必须同时维护这些派生数据，不能只更新 `source_url`。

## 2. 设计目标

- 新增“批量查询作品状态”接口，成功项只返回 `work_id`、`title`、`url`、`link_status`。
- 新增“批量修改作品 URL 地址”接口，按 `work_id` 原子更新作品主 URL。
- 沿用作品引用追踪的鉴权、租户隔离、功能开关、统一响应和 URL 精确匹配规则。
- 查询和修改均使用集合查询，避免按作品逐条访问数据库。
- URL 修改后，作品主表、有效别名、链接检查和引用投影保持一致。

## 3. 非目标

- 不修改作品标题、作者、发布时间等其他作品信息。
- 不新增或修改数据库表结构，不提供 Alembic migration。
- 不改变 URL 规范化算法和引用匹配口径。
- 不同步等待公网链接检查、LLM 分类或引用投影完成。
- 不恢复旧的 `/api/geo-generate/.../citation-tracking` 路由。
- 本文不包含代码实现和生产数据回填。

## 4. 现状与复用点

本次实现应直接复用现有监测域能力：

| 能力 | 现有位置 | 本次用途 |
| --- | --- | --- |
| 路由与功能开关 | `backend/app/geo_monitoring/api/work_citation_tracking.py` | 注册两个新接口，继续受 `WORK_CITATION_TRACKING_ENABLED` 保护 |
| 请求与响应 Schema | `backend/app/geo_monitoring/work_citation_schemas.py` | 新增有明确类型的批量 Schema 与响应模型 |
| 项目/租户校验 | `services/work_citation_tracking.py::_get_project`、`_work_conditions` | 防止跨项目、跨租户访问 |
| URL 规范化键 | `services/citation_urls.py::build_citation_url_match_key` | 生成 `normalized_url`、版本和哈希 |
| 作品与 URL 别名 | `TrackedWork`、`TrackedWorkUrlAlias` | 更新主 URL 并替换有效匹配集合 |
| 投影代际控制 | `services/work_citation_projection_state.py::request_work_projection` | URL 匹配集合变化时创建更高代 `rebuild` 请求 |
| 链接检查 | `app.worker.actors.work_link_check.check_tracked_work_link` | 事务提交后异步检查新 URL |

标准 API 前缀继续为 `/api/geo-monitoring`，兼容前缀继续为 `/api/v1/geo-monitoring`。

## 5. 方案选择

### 5.1 推荐方案：项目路径参数 + 批量 JSON 请求体

两个接口均位于现有项目作品资源下，`project_id` 使用路径参数，批量内容放入 JSON 请求体：

- `POST /projects/{project_id}/citation-tracking/works/status/batch`
- `PATCH /projects/{project_id}/citation-tracking/works/urls/batch`

推荐原因：

- 与当前所有作品接口的项目级资源边界一致；
- 避免在查询字符串中传递过长的 ID 列表；
- `PATCH` 能明确表达对既有作品 URL 的部分更新；
- 两个接口都可复用统一的批量大小、原子性和行号错误结构。

### 5.2 未采用方案

1. `GET` + 重复 `work_ids` 查询参数：语义直观，但长数组受 URL 长度限制，也不利于后续批量校验错误扩展。
2. 不带 `project_id` 的全局作品接口：调用更短，但会削弱现有项目/租户资源边界，不符合当前作品接口契约。
3. URL 修改逐项成功、逐项失败：可提高部分成功率，但会让调用方处理复杂的半成功状态，也更容易造成批次内 URL 冲突结果依赖执行顺序。本设计采用整批原子更新。

## 6. 接口一：批量查询作品状态

### 6.1 请求

```http
POST /api/geo-monitoring/projects/{project_id}/citation-tracking/works/status/batch
Content-Type: application/json
Authorization: Bearer <token>
```

路径参数：

| 字段 | 类型 | 必填 | 约束 | 说明 |
| --- | --- | --- | --- | --- |
| `project_id` | integer | 是 | `>= 1` | 作品所属项目 ID |

请求体：

```json
{
  "work_ids": [101, 102, 103]
}
```

| 字段 | 类型 | 必填 | 约束 | 说明 |
| --- | --- | --- | --- | --- |
| `work_ids` | integer[] | 是 | 1–100 项；每项 `>= 1`；不得重复 | 待查询作品 ID，返回顺序与该数组一致 |

### 6.2 成功响应

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "items": [
      {
        "work_id": 101,
        "title": "示例作品",
        "url": "https://example.com/articles/101",
        "link_status": "normal"
      }
    ]
  }
}
```

`items[]` 只包含以下字段，不返回引用统计、投影状态、链接检查详情或时间字段：

| 字段 | 类型 | 可空 | 来源 |
| --- | --- | --- | --- |
| `work_id` | integer | 否 | `TrackedWork.id` |
| `title` | string | 否 | `TrackedWork.title` |
| `url` | string | 否 | `TrackedWork.source_url` |
| `link_status` | string | 否 | `checking \| normal \| invalid \| unknown` |

### 6.3 查询语义

1. 先校验项目存在、未软删除且当前租户可访问。
2. 单条 SQL 查询当前项目、当前租户下未软删除且 ID 在 `work_ids` 中的作品。
3. 所有 ID 必须命中；任一 ID 不属于该项目、已软删除、不属于当前租户或不存在，整次请求返回 `40400`，不返回部分成功结果。
4. 响应按请求中 `work_ids` 的顺序排列，不依赖数据库默认顺序。
5. 查询不读取引用事件、日汇总或投影状态，不触发外部请求。

## 7. 接口二：批量修改作品 URL

### 7.1 请求

```http
PATCH /api/geo-monitoring/projects/{project_id}/citation-tracking/works/urls/batch
Content-Type: application/json
Authorization: Bearer <token>
```

路径参数：

| 字段 | 类型 | 必填 | 约束 | 说明 |
| --- | --- | --- | --- | --- |
| `project_id` | integer | 是 | `>= 1` | 作品所属项目 ID |

请求体：

```json
{
  "items": [
    {
      "work_id": 101,
      "url": "https://new.example.com/articles/101"
    },
    {
      "work_id": 102,
      "url": "https://new.example.com/articles/102"
    }
  ]
}
```

| 字段 | 类型 | 必填 | 约束 | 说明 |
| --- | --- | --- | --- | --- |
| `items` | object[] | 是 | 1–100 项 | 待更新作品列表 |
| `items[].work_id` | integer | 是 | `>= 1`；批次内不得重复 | 匹配 `TrackedWork.id` |
| `items[].url` | string | 是 | 去首尾空白后非空；最大 2048 字符；合法 HTTP(S) URL | 新的用户提交主 URL |

### 7.2 成功响应

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "updated_count": 2,
    "items": [
      {
        "work_id": 101,
        "title": "示例作品一",
        "url": "https://new.example.com/articles/101",
        "link_status": "checking"
      },
      {
        "work_id": 102,
        "title": "示例作品二",
        "url": "https://new.example.com/articles/102",
        "link_status": "checking"
      }
    ],
    "link_check_queued": true,
    "projection_pending_count": 2
  }
}
```

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `updated_count` | integer | 实际处理的作品数量；同规范化 URL 的幂等项也计入 |
| `items` | object[] | 更新后的轻量作品状态，顺序与请求一致 |
| `link_check_queued` | boolean | 是否已成功提交所有需要执行的链接检查消息；`false` 时由恢复扫描补派 |
| `projection_pending_count` | integer | 本批次因 URL 匹配集合变化而创建或推进的投影请求数；投影关闭时为 0 |

响应表示数据库更新已提交，不表示链接检查或引用投影已经完成。

## 8. URL 修改业务规则

### 8.1 批次预校验

在写数据库前完成以下校验：

1. `items[].work_id` 在批次内唯一；
2. 每个 URL 经 `build_citation_url_match_key` 规范化成功；
3. 不同作品的新 URL 匹配键在批次内唯一；
4. 所有作品均属于路径中的项目、当前租户且未软删除；
5. 新 URL 不得是当前项目中另一件有效作品的任何有效 `submitted`、`redirect` 或 `canonical` 别名。

任一项失败时整批不写入。两个作品在同一批次中直接交换 URL 仍按“URL 已被另一作品占用”拒绝，不引入依赖执行顺序的例外语义。

### 8.2 加锁与事务

1. 按 `work_id` 升序一次查询并 `FOR UPDATE` 锁定全部目标 `TrackedWork` 行；不得按请求顺序逐行加锁。
2. 在同一事务中更新作品主表、软删除旧有效别名、创建新 `submitted` 别名，并在需要时推进作品投影代际。
3. 任一数据库唯一约束冲突回滚整批并映射为 `40944`，覆盖并发请求抢先占用 URL 的场景。
4. 事务成功提交后再投递链接检查和投影 dispatcher kick；Broker 失败不得回滚已提交的数据。

统一锁顺序沿用现有约束：`TrackedWork`（按 ID 升序）→ WorkProjectionState → Event/Daily。新接口不得先锁投影状态再等待作品行。

### 8.3 主表更新

每个 URL 更新项写入：

- `source_url`：保存去首尾空白后的用户输入；
- `normalized_url`、`url_match_version`、`url_match_hash`：使用现有版本化 URL 匹配键；
- `normalized_domain`：取规范化 URL 的 hostname；
- 审计字段：通过现有 `stamp_updated_by`/模型更新时间机制更新。

当域名变化时：

- `source_name` 重置为新域名，避免继续展示旧站点名称；
- `source_type` 与 `source_classifier_version` 复用新增作品的域名分类链重新解析；需要 LLM 的分类在数据库事务外执行，失败降级为 `other`，不得延长作品写事务。

### 8.4 别名替换

当新旧 URL 的规范化匹配键不同时，URL 修改被视为作品匹配集合变更：

1. 将该作品现有全部有效 `submitted`、`redirect`、`canonical` 别名软删除并写入删除审计字段；
2. 创建一条指向新 URL 的有效 `submitted` 别名；
3. 旧 URL 不再参与后续引用匹配，避免“主 URL 已替换但旧别名仍持续命中”的隐式行为；
4. 如果新 URL 已是该作品自己的有效 redirect/canonical 别名，允许更新，并统一收敛为唯一的新 `submitted` 别名。

历史引用原始事实不删除；投影重建会按新的有效别名集合重新计算作品事件和日汇总。

当新旧 URL 的规范化匹配键相同，仅更新主表 `source_url` 与当前 `submitted` 别名的原始 `url` 展示值，不改变有效匹配集合，也不创建新的投影代际。

### 8.5 链接检查状态

每个成功修改的作品均重置为待检查：

- `link_status = checking`；
- `last_http_status = null`；
- `last_checked_at = null`；
- `next_check_at = null`；
- `consecutive_failures = 0`；
- `check_error_code = null`；
- `resolved_url = null`；
- `canonical_url = null`；
- 清理旧 `link_check_dispatch_token`。

事务提交后按作品 ID 投递 `check_tracked_work_link`。若投递失败，接口仍成功返回且 `link_check_queued=false`，作品保持 `checking`，由现有恢复扫描补派。

### 8.6 引用投影

仅当规范化匹配键变化且作品引用投影写入开关开启时，在 URL 修改事务内调用现有 `request_work_projection`：

```text
operation = rebuild
reason = url_updated
priority = P2
dispatch_not_before = now
```

有旧快照时状态进入 `stale`，无旧快照时进入 `pending`；事务提交后执行 dispatcher kick。规范化匹配键未变化时不推进代际，避免无意义重建。

## 9. 幂等性与原子性

- 状态查询天然幂等。
- URL 修改不要求幂等键；相同请求重复提交时，数据库最终状态一致。
- 同一作品重复提交同一规范化 URL 时仍重置并重新投递链接检查，但不新增投影代际。
- 修改接口是整批原子操作：不存在部分作品已更新、部分作品失败的成功响应。
- `updated_count` 表示本次成功处理的请求项数，不等同于匹配键发生变化的数量。

## 10. 错误处理

| 场景 | HTTP | 业务码 | 响应语义 |
| --- | --- | --- | --- |
| Pydantic 结构、数量或基础类型校验失败 | 200 | `422` | 统一“参数校验失败” |
| URL 无效、`work_id` 重复、批次内新 URL 重复 | 200 | `42215` | `data.errors[]` 包含 `row_no`、`field`、`reason`、`message` |
| 项目/作品不存在、已删除、跨项目或跨租户 | 200 | `40400` | 统一资源不可见语义，不区分不存在与无权限 |
| 新 URL 已被另一有效作品的任一别名占用 | 409 | `40944` | `reason=duplicate_in_project` |
| 并发更新触发 URL 唯一约束 | 409 | `40944` | `reason=duplicate_concurrent`，整批回滚 |
| 作品引用追踪功能关闭 | 200 | `40400` | 沿用整组接口功能开关语义 |

建议新增的行级 `reason`：

- `invalid_url`
- `duplicate_work_id`
- `duplicate_url_in_batch`
- `duplicate_in_project`
- `duplicate_concurrent`

错误消息不得回显 URL 中的 query、fragment、用户凭证或其他潜在敏感信息。

## 11. Schema 设计

建议新增以下 Pydantic 模型：

```python
class TrackedWorkBatchStatusRequest(BaseModel):
    work_ids: list[int] = Field(min_length=1, max_length=100)


class TrackedWorkBatchStatusItem(BaseModel):
    work_id: int
    title: str
    url: str
    link_status: Literal["checking", "normal", "invalid", "unknown"]


class TrackedWorkBatchStatusData(BaseModel):
    items: list[TrackedWorkBatchStatusItem]


class TrackedWorkUrlUpdateItem(BaseModel):
    work_id: int = Field(ge=1)
    url: str = Field(min_length=1, max_length=2048)


class TrackedWorkBatchUrlUpdateRequest(BaseModel):
    items: list[TrackedWorkUrlUpdateItem] = Field(min_length=1, max_length=100)


class TrackedWorkBatchUrlUpdateData(BaseModel):
    updated_count: int
    items: list[TrackedWorkBatchStatusItem]
    link_check_queued: bool
    projection_pending_count: int
```

并分别暴露：

```python
TrackedWorkBatchStatusResponse = ResponseModel[TrackedWorkBatchStatusData]
TrackedWorkBatchUrlUpdateResponse = ResponseModel[TrackedWorkBatchUrlUpdateData]
```

所有请求模型建议设置 `extra="forbid"`，防止调用方误以为未定义字段会生效。

## 12. 服务层设计

建议在现有 `services/work_citation_tracking.py` 内新增两个公开函数，不建立平行 service/repository：

```python
def get_works_status_batch(
    db: Session,
    project_id: int,
    work_ids: list[int],
) -> dict: ...


def update_work_urls_batch(
    db: Session,
    project_id: int,
    items: list[TrackedWorkUrlUpdateItem],
) -> dict: ...
```

内部可提炼以下仅供本模块复用的辅助函数：

- `_load_works_by_ids(...)`：项目/租户过滤、批量加载、缺失检查和请求顺序恢复；
- `_serialize_work_status_item(...)`：只产生四个公开字段；
- `_prepare_url_updates(...)`：规范化、域名提取和批次去重；
- `_reset_work_link_check_state(...)`：集中维护链接检查字段；
- `_replace_submitted_alias(...)`：替换有效别名并返回匹配集合是否变化。

不得复用 `_serialize_work_base` 后再删除字段，因为这容易在基础响应扩展时意外泄露字段；轻量响应应使用独立显式序列化函数。

## 13. 数据流

### 13.1 批量状态查询

```text
API 请求
  → Schema 校验 work_ids
  → 校验项目/租户
  → 单次查询有效 TrackedWork
  → 校验全部 ID 命中
  → 按请求顺序组装四字段 items
  → success envelope
```

### 13.2 批量 URL 修改

```text
API 请求
  → Schema 与 URL 预校验
  → 校验项目/租户
  → 按 work_id 升序锁定作品
  → 校验项目内别名唯一性
  → 同事务更新主表、别名、检查状态和必要的投影代际
  → commit
  → 事务外投递链接检查、kick 投影 dispatcher、执行可选域名 LLM 分类
  → 返回已提交状态
```

## 14. 数据库影响

本需求复用以下现有字段和索引，无数据库结构变化：

- `geo_tracked_work` 的主 URL、规范化、域名和链接检查字段；
- `geo_tracked_work_url_alias` 的有效别名与项目级唯一索引；
- `geo_work_citation_work_projection_state` 的作品级代际状态。

因此不新增 migration。URL 修改可能软删除旧别名、创建新别名并重建该作品在配置回看窗口内的引用投影，属于预期数据变化。

## 15. 安全与性能

- 继续使用普通 Bearer 鉴权、`ensure_project_tenant_access` 和租户过滤条件。
- 跨项目/跨租户作品统一返回 `40400`，不暴露资源实际归属。
- URL 更新接口只做语法和匹配键校验；公网 DNS、重定向和 SSRF 安全检查由现有异步受控代理完成。
- 单批最大 100 项，与手工批量新增保持一致，避免超长锁事务和超大 `IN` 条件。
- 状态查询固定为一次作品查询；更新使用集合查询和升序批量锁，不允许 N+1 加载作品或别名。
- 数据库事务内不执行公网请求、Broker 调用或 LLM 调用。
- 日志只记录项目 ID、作品数量、作品 ID 和低基数错误原因，不记录完整 URL query 或凭证。

## 16. 测试设计

实现时采用 Red-Green TDD，测试集中放在 `backend/tests/geo_monitoring/test_work_citation_tracking_api.py`，投影并发协议如需细化可补充现有 projection 专项测试。

### 16.1 批量状态查询

- 正常返回多个作品，字段严格只有 `work_id/title/url/link_status`；
- 返回顺序与 `work_ids` 请求顺序一致；
- 支持四种 `link_status`；
- 空数组、超过 100、非法 ID、重复 ID 返回校验错误；
- 任一作品不存在、软删除、跨项目或跨租户时整批 `40400`，无部分结果；
- 功能开关关闭时返回 `40400`；
- 标准前缀和 v1 兼容前缀均注册，旧生成域前缀仍为 404；
- OpenAPI 响应引用明确 Schema，不退化为任意 object。

### 16.2 批量 URL 修改

- 多作品更新成功，主表及 `submitted` 别名字段一致；
- URL 去首尾空白并使用版本化规范化键；
- 修改后轻量响应返回新 URL 和 `checking`；
- 旧 submitted/redirect/canonical 别名全部软删除，新 submitted 别名唯一有效；
- 域名变化时重置 `source_name` 并重新解析来源分类；
- 链接检查元数据全部按设计重置；
- 匹配键变化时创建更高代 P2 `rebuild`，相同匹配键时不推进投影代际；
- 事务提交后链接检查发送失败不回滚，返回 `link_check_queued=false`，恢复扫描能够补派；
- 非法 URL、重复 work ID、批次内重复 URL、项目内 URL 冲突分别返回预期错误；
- 一个请求项失败时其他项也不落库；
- 两作品交换 URL 被拒绝且整批不变；
- 并发唯一约束冲突映射为 `40944` 并整批回滚；
- 跨项目、跨租户、软删除作品统一 `40400`；
- 升序锁顺序和作品/别名/投影同事务行为有回归覆盖。

### 16.3 建议验证命令

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_work_citation_tracking_api.py
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_work_citation_projection_api.py backend\tests\geo_monitoring\test_work_citation_projection_service.py
```

## 17. 预计改动文件

| 文件 | 预计改动 |
| --- | --- |
| `backend/app/geo_monitoring/work_citation_schemas.py` | 新增批量查询/修改请求、响应 Schema |
| `backend/app/geo_monitoring/api/work_citation_tracking.py` | 注册 `POST status/batch` 和 `PATCH urls/batch` |
| `backend/app/geo_monitoring/services/work_citation_tracking.py` | 实现批量查询、URL 原子替换、检查状态重置和投影请求 |
| `backend/tests/geo_monitoring/test_work_citation_tracking_api.py` | 新增接口契约、事务、隔离、去重和异步派发测试 |
| `docs/change-notes/<task-or-topic>.md` | 实现阶段记录监测接口契约与验证结果 |
| `docs/geo-monitor/作品引用追踪前端对接接口文档.md` | 实现阶段同步前端调用说明 |

功能分支实现阶段不直接修改 `docs/API接口文档.md` 和 `docs/原型功能_API映射整合精简版.md`；由 `test` 或指定文档集成分支依据 change-note 统一同步。

## 18. 验收标准

1. 两个接口在标准和 v1 兼容前缀可用，旧生成域前缀不可用。
2. 批量状态查询仅返回规定的四个作品字段，顺序与请求一致。
3. URL 修改以 `project_id + work_id` 和租户条件定位作品，整批原子提交。
4. URL 更新后主表、有效别名、链接检查状态和投影代际无不一致。
5. URL 冲突、资源不可见、批量校验和并发冲突均按本文错误契约返回。
6. 无数据库迁移、无同步公网请求、无 LLM 或 Broker 调用进入数据库事务。
7. 专项测试、相关投影回归、OpenAPI 契约检查及 `git diff --check` 通过。

## 19. 评审确认点

本文已明确采用以下产品语义，评审时如需调整应在实现前确认：

1. 批量查询只要有一个作品不可见就整批失败，不返回部分结果；
2. URL 修改后旧的全部有效别名失效，历史引用投影按新 URL 重新计算；
3. 同批次不支持两个作品直接交换 URL；
4. 同规范化 URL 的重复修改会重新检查链接，但不重建引用投影；
5. 批量上限统一为 100。
