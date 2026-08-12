# HTTP API 调用入参日志

**分支：** `dev-hotfix/zzy-hotfix_about_main_page_intf`（本功能文件）

**设计 / 计划：** `docs/superpowers/specs/2026-08-11-http-request-parameter-logging-design.md`、`docs/superpowers/plans/2026-08-11-http-request-parameter-logging.md`

## 变更摘要

`/api` 前缀下的 `GET`、`POST`、`PUT`、`PATCH`、`DELETE` 请求现在会输出一条固定 10 字段的调用入参日志（JSON 行，经 `app.http_request` logger 写入标准输出）。覆盖监测域、GEO 生成域、兼容路由及 `/api/health`、`/api/ready`；`OPTIONS` 预检、`/docs`、`/openapi.json` 和非 API 路径不记录。`GET /api/geo-monitoring/health`、`/api/geo-monitoring/ready` 探针也纳入记录（默认启用开关下）。

## 字段与安全边界

每一条请求日志的顶层字段**仅**为以下 10 个，不附加 `event`、`request_id`、时间戳、`logger`、`message`、租户字段、正文长度或截断标志：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `method` | string | HTTP 方法，大写 |
| `path` | string | 实际请求路径，不含查询字符串 |
| `route` | string/null | FastAPI 匹配到的模板路径；未匹配时为 `null` |
| `path_params` | object | 路径参数，递归脱敏后输出 |
| `query_params` | object | 查询参数；重复键输出为值数组 |
| `body_type` | string | `none` / `json` / `form` / `multipart` / `text` / `binary` / `invalid_json` / `omitted` |
| `body` | JSON 值/object/null | JSON 或表单参数的脱敏、规范化结果；无正文、二进制或超过上限时为 `null` |
| `files` | array | multipart 文件元数据：`field_name`、`filename`、`content_type`、`size_bytes` |
| `status_code` | integer | 发送给客户端的 HTTP 状态码；未捕获异常固定按 `500` 记录 |
| `duration_ms` | integer | 从中间件进入到请求处理结束的整数毫秒 |

记录范围：路径参数、查询参数、JSON 正文、`application/x-www-form-urlencoded` 表单、`multipart/form-data` 的普通文本字段与文件元数据。**不记录**：凭证类字段值（按大小写不敏感规则强制替换为 `[REDACTED]`，含 `authorization`、`cookie`、`password`、`passwd`、`pwd`、`token`、`secret`、`api_key`、`access_key`、`private_key`、`client_secret` 及包含式变体；字段名大小写、camelCase / 缩写驼峰（`APIKey`、`xAPIKey`）与全大写（`APIKEY`）变体一律归一化后命中）、自由文本中的 Bearer token / `sk-` key、请求头与 Cookie、文件二进制内容、临时文件路径、响应体。

## 配置和部署

| 环境变量 | 默认值 | 说明 |
| --- | --- | --- |
| `HTTP_REQUEST_LOG_ENABLED` | `true` | 是否输出调用入参日志；仅用于临时降噪，生产默认启用 |
| `HTTP_REQUEST_LOG_MAX_BODY_CHARS` | `20000` | 脱敏、序列化后的正文最大记录字符数，必须大于 0 |
| `HTTP_REQUEST_LOG_MAX_CAPTURE_BYTES` | `1048576` | 请求体捕获上限（字节）；Content-Length 超过该值的请求不读取正文，日志降级为 `body_type=omitted`，不影响下游路由收到完整请求，必须大于 0 |
| `HTTP_REQUEST_LOG_SENSITIVE_FIELDS` | 空 | 可追加的、逗号分隔的敏感字段名；与内建强制字段并集生效 |

- 正文序列化超过 `HTTP_REQUEST_LOG_MAX_BODY_CHARS` 时，`body` 仅保留经脱敏后的前缀文本并追加 `...[TRUNCATED]`；不新增截断/长度/原因字段，也不改变路由收到的完整请求体。
- 正文采集前按头部判定长度，任一分支都不读取、不缓存正文，下游路由仍收到完整请求流：存在 `Transfer-Encoding`（分块传输等）或 `Content-Length` 非法 / 超过 `HTTP_REQUEST_LOG_MAX_CAPTURE_BYTES` 时记录 `body_type=omitted`；HTTP/1.1 下无 `Content-Length` 且无 `Transfer-Encoding` 的请求正文长度恒为 0（RFC 7230 §3.3.2），直接记录 `body_type=none`。有界流式读取会在 chunk 中途丢弃字节、破坏下游正文完整性，故不采用。
- 内建敏感字段脱敏为强制规则，任何环境都不能通过配置关闭；只能通过 `HTTP_REQUEST_LOG_SENSITIVE_FIELDS` 追加字段。
- 配置修改后需重启 API 进程生效（与其它进程环境变量配置一致）。
- 请求日志仅写进程标准错误流（stderr），与普通应用日志同流输出，由现有容器 / 日志平台统一采集；无数据库写入、无消息队列、无外部依赖。

## API / 原型 / 生命周期影响

- **API 契约不变**：不修改任何请求 / 响应格式、统一响应结构、错误码；`X-Request-ID`、`X-Response-Time-Ms`、鉴权与租户边界、CORS、异常处理均保持不变。
- **前端页面无影响**：请求日志为后端 stderr 旁路输出，页面聚合与展示不受影响。
- **采集任务生命周期无影响**：不触碰 run / task / 回调 / 轮询逻辑；正文采集复用 Starlette 请求体缓存，下游 Pydantic / 表单 / 上传解析收到的入参保持完整。
- 因此**不更新 `docs/API接口文档.md`**（对外 API 契约未变化）。

## 验证

专项与回归测试（未连接真实平台，全部使用 TestClient / SQLite / mock）：

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\test_request_logging.py backend\tests\test_logging.py backend\tests\test_config.py backend\tests\test_security.py backend\tests\test_app_boundary.py
```

通过结果：覆盖 GET / POST / PUT / DELETE / PATCH、重复查询键、路径参数、JSON / 表单 / multipart、文件元数据、非法 JSON、401 / 403 / 404 / 500、鉴权拒绝不泄露 token、超长正文截断、无正文 GET / DELETE 记录 `body_type=none`（契约回归）、`Transfer-Encoding` 分块 / Content-Length 非法 / 超限时跳过正文（`body_type=omitted` 且不读取正文、下游收到完整请求）、敏感字段 camelCase / 缩写驼峰 / 全大写变体（`apiKey` / `APIKey` / `xAPIKey` / `APIKEY`）、`/api-not-a-route` 同名前缀不记录、`HTTP_REQUEST_LOG_ENABLED=false`、日志 handler 异常、`OPTIONS` / `/docs` / `/openapi.json` 不记录；断言日志顶层键集合严格为 10 个，且 token / password / Bearer / `sk-` 文本 / 上传二进制不出现于日志。

## 回滚

设置 `HTTP_REQUEST_LOG_ENABLED=false` 并重启 API 即可停止输出新事件；无数据库迁移、无 downgrade。若发现敏感字段遗漏，应先关闭开关、轮换已泄露凭证，补充内建或扩展字段名规则后再恢复。
