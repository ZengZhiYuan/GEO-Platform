# HTTP API 调用入参日志开发设计

**日期：** 2026-08-11
**状态：** 已确认设计，待实施
**范围：** 后端 `backend/app/` 的 HTTP API 请求日志；不包含 Worker、Scheduler、外部 Provider 调用日志。

## 1. 背景与目标

当前服务在 `backend/app/main.py` 的 `RequestContextMiddleware` 中为每次 HTTP 请求注入 `request_id` 并返回耗时响应头；`backend/app/core/logging.py` 已将应用日志输出为结构化 JSON。但应用没有统一记录调用 API 时的业务入参，排查接口调用、参数校验失败和跨服务问题时缺少直接证据。

本设计在不修改任一业务路由签名、不改变统一响应结构、不影响鉴权和租户边界的前提下，统一记录 API 调用入参。这里的“完整”指路径参数、查询参数、JSON/表单参数与文件元数据均覆盖；凭证和文件二进制内容不属于可记录范围。为避免大请求拖垮日志系统，正文仍受显式大小上限约束，并在截断时留下可审计标记。

### 目标

- 统一覆盖 `/api` 前缀下的 `GET`、`POST`、`PUT`、`PATCH`、`DELETE` 请求，包括监测域、GEO 生成域、兼容路由及 `/api/health`、`/api/ready`。
- 每个请求最多产生一条结构化请求日志，顶层字段严格限定为本设计定义的 10 个字段；既有 `request_id` 继续用于响应追踪，但不写入该日志。
- 覆盖路径、查询、JSON、`application/x-www-form-urlencoded` 与 `multipart/form-data` 入参；文件只记录元数据。
- 在日志写入、正文解析或脱敏发生异常时，原请求的处理、鉴权、异常响应和响应体均不受影响。
- 凭证类敏感信息不会因该功能进入控制台、容器日志、日志采集系统或测试输出。

### 非目标

- 不记录响应体、完整请求头、Cookie、二进制正文或已上传文件内容。
- 不持久化请求审计数据到业务数据库，不引入消息队列、日志服务或新的外部依赖。
- 不修改任何 API 请求/响应契约，也不以日志功能替代鉴权、审计或操作留痕能力。
- 不处理 `/docs`、`/openapi.json`、静态资源和 CORS `OPTIONS` 预检请求；这些路径不属于业务 API 调用。

## 2. 现状与约束

| 现状 | 设计影响 |
| --- | --- |
| `RequestContextMiddleware` 已在应用级注册，并负责 `request_id`、计时和请求上下文绑定。 | 在该中间件内扩展采集与落日志，避免为每个路由重复加依赖或装饰器。 |
| `StructuredJsonFormatter` 会为普通应用日志注入 `request_id`、`duration_ms` 等字段。 | 请求日志必须采用专用 formatter，仅输出本设计白名单字段，不能改变其他日志格式。 |
| API 鉴权依赖会将 `AuthContext` 写入 `request.state`。 | 日志在请求执行结束、上下文重置前读取已建立的 `tenant_id` 和 `actor_id`；未鉴权或鉴权失败时为 `null`。 |
| 现有文本脱敏仅处理日志消息文本。 | 请求参数必须在写入 `extra` 前进行递归字段名脱敏，不能依赖 formatter 的字符串正则。 |
| 项目要求真实 token、密码、密钥不能进入日志。 | 凭证字段的值固定替换为 `[REDACTED]`，不能通过开关关闭脱敏。 |

## 3. 方案比较与决策

| 方案 | 优点 | 缺点 | 结论 |
| --- | --- | --- | --- |
| 在现有 `RequestContextMiddleware` 内统一记录 | 一次接入覆盖全部 API；复用 request_id、耗时和请求上下文；业务路由零改动。 | 需要谨慎处理请求体缓存、编码和超长正文。 | **采用** |
| 为路由添加依赖或装饰器 | 单接口控制粒度细。 | 新接口易遗漏，重复代码多，无法保证全局一致性。 | 不采用 |
| 在 Nginx/API 网关记录 | 对 URL 和查询参数方便。 | 无法可靠获取 JSON、表单、文件字段及应用内租户上下文；脱敏规则分散。 | 不采用 |

## 4. 总体设计

### 4.1 接入位置与时序

扩展 `backend/app/main.py` 中的 `RequestContextMiddleware`；该中间件保持为应用级入口，不新建路由级实现。新增独立的参数采集/脱敏帮助函数放在 `backend/app/core/request_logging.py`，保持中间件只负责流程编排。请求日志通过专用 logger 和 formatter 写入与现有应用日志相同的标准输出，但不继承通用 formatter 的附加字段。

```mermaid
sequenceDiagram
    participant Client as 调用方
    participant Middleware as RequestContextMiddleware
    participant API as FastAPI 路由与依赖
    participant Logger as StructuredJsonFormatter

    Client->>Middleware: HTTP 请求
    Middleware->>Middleware: 建立 request_id，采集并脱敏入参
    Middleware->>API: call_next(request)
    API-->>Middleware: 响应或异常
    Middleware->>Logger: 白名单字段结构化日志
    Middleware-->>Client: 原始响应（附追踪与耗时响应头）
```

具体流程如下：

1. 中间件确认请求路径以 `settings.API_PREFIX`（当前为 `/api`）开头且方法为受支持的业务方法；否则仅保留既有 request context 行为。
2. 生成或复用 `X-Request-ID`，在调用下游前采集路径参数候选信息、查询参数和正文。读取正文使用 Starlette 请求缓存，保证下游 FastAPI/Pydantic 仍可按原方式读取和校验正文。
3. 采集器按 `Content-Type` 解析 JSON、urlencoded 表单或 multipart 表单，并将解析结果递归脱敏、规范化为 JSON 可序列化值。不可解析或不支持的正文仅记录类型、原始字节数和受控原因。
4. 调用 `call_next`，保留原有异常传播和全局异常处理行为；在 `finally` 中计算耗时，读取可用的租户/操作者上下文，并尝试写出一条日志。
5. 无论采集或写日志是否失败，均吞掉该附加功能的异常并记录受控诊断；随后按当前顺序清理请求上下文、写入响应头或重新抛出原异常。

### 4.2 模块职责

| 模块 | 新增/调整职责 | 不负责 |
| --- | --- | --- |
| `app.main.RequestContextMiddleware` | 判定记录范围、创建上下文、调用采集器、在请求结束时发出 `http_request`。 | 格式解析细节、字段级脱敏策略。 |
| `app.core.request_logging`（新增） | 正文解析、递归安全序列化、字段脱敏、截断和文件元数据提取。 | 更改请求语义、鉴权、写数据库。 |
| `app.core.logging` | 增加 `HttpRequestJsonFormatter` 与受控写入入口；专用 logger 使用独立 handler、`propagate=False`，只输出白名单字段。 | 再次解析请求、记录原始正文、影响其他应用日志格式。 |
| `app.core.config` 与 `.env.example` | 提供启用开关和正文上限，并在启动配置中校验范围。 | 覆盖强制脱敏规则。 |

## 5. 日志契约

### 5.1 请求日志字段

每个纳入范围的请求输出一行 JSON，且顶层字段**仅**为下表所列字段。不会附加 `event`、`request_id`、租户/操作者、内容类型、正文长度、截断标记、日志级别、时间戳或 `message` 等字段。这样不改变其他现有日志的 JSON 结构，同时满足请求日志字段集固定、易于检索的要求。

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `method` | string | HTTP 方法，大写。 |
| `path` | string | 实际请求路径，不包含查询字符串。 |
| `route` | string/null | FastAPI 匹配到的模板路径；未匹配时为 `null`。 |
| `path_params` | object | 路径参数，递归脱敏后输出。 |
| `query_params` | object | 查询参数；重复键输出为值数组，避免丢失调用信息。 |
| `body_type` | string | `none`、`json`、`form`、`multipart`、`text`、`binary`、`invalid_json` 或 `omitted`。 |
| `body` | JSON 值/object/null | JSON 或表单参数的脱敏、规范化结果；没有、二进制或超过上限时为 `null`。 |
| `files` | array | multipart 中的文件元数据，字段为 `field_name`、`filename`、`content_type`、`size_bytes`。 |
| `status_code` | integer | 发送给客户端的 HTTP 状态码。未捕获异常尚未形成响应时固定按 500 记录。 |
| `duration_ms` | integer | 从中间件进入到请求处理结束的整数毫秒。 |

示例（仅展示结构，不代表真实数据）：

```json
{
  "method": "POST",
  "path": "/api/geo-monitoring/projects/42/brands",
  "route": "/api/geo-monitoring/projects/{project_id}/brands",
  "path_params": {"project_id": 42},
  "query_params": {"dry_run": ["false"]},
  "body_type": "json",
  "body": {"brand_name": "示例品牌", "api_token": "[REDACTED]"},
  "files": [],
  "status_code": 200,
  "duration_ms": 14
}
```

### 5.2 入参采集规则

| 类型 | 记录方式 |
| --- | --- |
| 路径参数 | 从路由匹配后的 `request.path_params` 提取；未匹配路由为空对象。 |
| 查询参数 | 使用多值接口保留同名键的全部值；不会记录原始 `query_string`。 |
| `application/json` 或 `application/*+json` | UTF-8 解码并 JSON 解析后输出；无效 JSON 只输出 `body_type=invalid_json`、`body=null`，不回显原文。 |
| `application/x-www-form-urlencoded` | 解析全部文本字段，重复键保留为数组。 |
| `multipart/form-data` | 记录普通文本字段和文件元数据；不读取或写出文件二进制内容。 |
| `text/*` | 仅在正文未超过上限且可 UTF-8 解码时记录脱敏后的文本。 |
| 其他二进制类型 | `body_type=binary`，正文为 `null`；不输出原始 bytes、媒体类型或长度。 |
| 空正文 | `body_type=none`，`body=null`。 |

请求头不作为“调用入参”输出。`content_type` 仅供中间件内部选择解析器，不进入日志；`Authorization`、Cookie、`X-API-Key` 等任何原始头值均不进入日志。

### 5.3 脱敏与安全序列化

1. 字段名按大小写不敏感规则匹配。`authorization`、`cookie`、`password`、`passwd`、`pwd`、`token`、`secret`、`api_key`、`api-key`、`access_key`、`private_key`、`client_secret` 及其包含式变体的值固定替换为 `[REDACTED]`。
2. 规则递归适用于 JSON 对象、数组中的对象、表单字段、路径参数和查询参数；同名重复参数的每个值都脱敏。
3. 未命中字段名的字符串仍通过现有 `redact_sensitive_text` 处理，以遮盖误放在自由文本中的 Bearer token、`sk-` key 等可识别凭证。
4. `files` 的 `filename`、`content_type`、`size_bytes` 只作为文件元数据记录；文件内容、文件流、临时路径、完整 multipart 原文一律不记录。
5. 任何解析失败、序列化失败或未知对象均转换为受控占位信息，禁止回退到 `repr()` 或直接输出原始 bytes。
6. 脱敏为强制规则，不提供关闭配置；后续确有业务字段需要额外屏蔽时，只能增加 `HTTP_REQUEST_LOG_SENSITIVE_FIELDS` 配置，不能移除内建字段集合。

### 5.4 大小控制

新增配置项如下，默认值与现有 `LLM_FAILURE_LOG_MAX_CHARS` 的日志量级保持一致：

| 配置 | 默认值 | 说明 |
| --- | --- | --- |
| `HTTP_REQUEST_LOG_ENABLED` | `true` | 是否输出 `http_request` 事件；仅用于临时降噪，生产默认启用。 |
| `HTTP_REQUEST_LOG_MAX_BODY_CHARS` | `20000` | 脱敏、序列化后的正文最大记录字符数，必须大于 0。 |
| `HTTP_REQUEST_LOG_SENSITIVE_FIELDS` | 空 | 可追加的、逗号分隔的字段名；与内建强制字段并集生效。 |

正文序列化超过 `HTTP_REQUEST_LOG_MAX_BODY_CHARS` 时，`body` 仅保留经脱敏后的前缀文本并追加 `...[TRUNCATED]`；不额外增加截断、长度或原因字段。这不会拒绝请求、截断传给业务路由的正文，或改变 API 处理结果。文件内容不受该正文记录上限影响，因为其从不写入 `body`；仍记录可获得的文件元数据。

## 6. 异常、性能与兼容性

- 请求采集与日志写入均为旁路能力。任何 `UnicodeDecodeError`、JSON/表单解析异常、上传元数据读取异常、JSON 序列化异常或日志 handler 异常，均不得转换为业务错误或覆盖下游响应。
- 参数校验失败、业务异常、401/403、404/405 和未处理异常也应输出同一字段集。若尚无可用响应，`status_code=500`；原始异常继续交由现有全局异常处理器处理。
- 日志在请求上下文重置前写出；`request_id` 继续供响应头和其他应用日志使用，但专用请求 formatter 不输出该字段。结束后仍按当前实现执行 `reset_request_binding()` 和 ContextVar reset。
- 不记录响应体，避免大响应复制、泄露和统一响应体重复存储。日志仅写标准输出，仍由现有容器/平台采集处理。
- 不信任 `X-Forwarded-For` 等可伪造请求头；本期不记录客户端 IP。若将来有审计需求，须与可信反向代理白名单设计一并评估。
- 正文读取必须复用 Starlette 的请求体缓存，并通过回归测试验证 Pydantic JSON、表单和上传接口仍能完整收到原始入参。不得在路由调用后再次读取已消费的 stream。

## 7. 实施范围

预计修改范围：

| 文件 | 修改内容 |
| --- | --- |
| `backend/app/main.py` | 扩展 `RequestContextMiddleware`，在不改变现有请求 ID、计时和响应头语义的前提下接入请求参数日志。 |
| `backend/app/core/request_logging.py` | 新增采集、解析、递归脱敏、截断与安全序列化函数。 |
| `backend/app/core/logging.py` | 增加专用请求日志 formatter 和写入入口；保持现有普通 JSON formatter 的输出兼容。 |
| `backend/app/core/config.py` | 声明并校验三个请求日志配置项。 |
| `.env.example` | 补充配置说明和安全约束。 |
| `backend/tests/test_logging.py` | 覆盖结构化字段、递归脱敏与截断。 |
| `backend/tests/test_request_logging.py`（新增） | 覆盖中间件行为与请求体可复用性。 |

实现时不修改监测或 GEO 生成业务 API 文件，不增加数据库迁移，不改动 `docs/API接口文档.md`；因为 API 对外契约没有变化。实施完成后应在实际行为变更的 change-note 中说明运行与配置影响。

## 8. 验收与测试设计

### 8.1 自动化测试

1. GET：记录路径参数与多值查询参数，且 JSON 顶层字段严格等于白名单字段集。
2. POST JSON：完整记录嵌套 JSON 入参，业务路由仍能解析同一正文。
3. PUT urlencoded 表单：记录全部字段和重复键，路由处理结果不变。
4. DELETE：记录路径和查询参数，空正文以 `none` 输出。
5. PATCH：与 POST/PUT 同样覆盖，防止方法白名单遗漏。
6. multipart：记录文本字段及文件名、媒体类型、大小；断言日志不含文件二进制片段或临时文件路径。
7. 敏感信息：请求头、嵌套 JSON、数组对象、查询参数和表单中的敏感字段均不泄露，且自由文本中的 Bearer/sk- 凭证被掩盖。
8. 超长正文：`body` 输出带 `...[TRUNCATED]` 的脱敏前缀，不改变路由收到的完整请求体。
9. 非法 JSON、未知二进制、参数校验失败、401/404/500：请求仍按现有契约响应，均有受控日志结果。
10. `HTTP_REQUEST_LOG_ENABLED=false`：不输出请求日志，既有 request ID 与响应耗时头仍存在。
11. 模拟日志 handler 失败：业务响应、异常处理和请求上下文清理不受影响。

### 8.2 回归与人工检查

- 运行新增专项测试与现有 `backend/tests/test_logging.py`，再按中间件影响范围运行 `backend/tests/test_security.py` 和受影响 API 测试。
- 启动本地应用，以 GET、POST、PUT、DELETE 和 multipart 请求验证 stdout 每次仅出现一条事件、JSON 可解析、`X-Request-ID` 与日志一致。
- 用包含真实格式 Bearer token、`sk-` key 和 password 的测试值检索日志输出，确认只出现 `[REDACTED]`，不出现原值。
- 检查 `git diff --check`、`.env.example` 未含真实凭证，并对源码改动执行 CodeGraph 同步与状态检查。

## 9. 发布与回滚

- 发布前在各环境显式确认 `HTTP_REQUEST_LOG_ENABLED=true`，并依据日志平台容量调整正文上限；任何环境都不得通过配置取消内建脱敏。
- 该功能只增加 stdout 结构化事件，无数据库和接口迁移。若日志量异常，可先将 `HTTP_REQUEST_LOG_ENABLED=false` 关闭新事件；无需数据库回滚。
- 若发现敏感字段遗漏，应立即关闭该开关、轮换已泄露凭证，并补充内建或扩展字段名规则后再恢复。
