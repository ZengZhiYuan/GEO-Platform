# HTTP API 调用入参日志 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox syntax for tracking.

**Goal:** 为 /api 下的 GET、POST、PUT、PATCH、DELETE 请求输出仅含 10 个指定字段、已脱敏的调用入参日志，且不改变接口处理或响应契约。

**Architecture:** 在现有 RequestContextMiddleware 中预先缓存可记录的请求体，调用下游后读取路由参数和状态码，并交给专用 app.http_request logger。该 logger 使用独立 handler 和 HttpRequestJsonFormatter，仅输出 method、path、route、path_params、query_params、body_type、body、files、status_code、duration_ms，不影响普通应用日志 JSON 格式。

**Tech Stack:** Python 3、FastAPI/Starlette、Pydantic Settings、标准库 logging/json、pytest、FastAPI TestClient。

## Global Constraints

- 只记录路径以 settings.API_PREFIX（当前 /api）开头且方法为 GET、POST、PUT、PATCH、DELETE 的请求；OPTIONS、/docs、/openapi.json 和非 API 路径不记录。
- 每一条请求日志的顶层键必须严格等于：method、path、route、path_params、query_params、body_type、body、files、status_code、duration_ms。不得添加 event、request_id、时间戳、logger、message、租户字段、正文长度或截断标志。
- 既有 X-Request-ID、ContextVar、CORS、异常处理、响应头和请求绑定/清理顺序不能改变。请求日志的采集、解析和写入异常不得影响 HTTP 响应。
- 字段名按大小写不敏感规则强制脱敏 authorization、cookie、password、passwd、pwd、token、secret、api_key、api-key、access_key、private_key、client_secret 及包含式变体；额外字段来自 HTTP_REQUEST_LOG_SENSITIVE_FIELDS；脱敏不能关闭。
- 文件只保留 field_name、filename、content_type、size_bytes。不得记录文件内容、multipart 原文、临时路径、完整请求头或 Cookie。
- HTTP_REQUEST_LOG_ENABLED 默认 true；HTTP_REQUEST_LOG_MAX_BODY_CHARS 默认 20000 且必须大于 0；HTTP_REQUEST_LOG_SENSITIVE_FIELDS 默认空字符串。正文超限时 body 保留经脱敏前缀并追加 ...[TRUNCATED]，不得新增顶层状态字段。
- 所有 Python 与 pytest 命令使用 backend\.venv\Scripts\python.exe。测试只用 TestClient、SQLite fixture、mock HTTP 和假数据。
- 未获用户明确授权时不得提交、推送、建分支或创建 PR。对外 API 契约不变，因此不修改 docs/API接口文档.md。

---

## 文件结构与接口边界

| 路径 | 责任 |
| --- | --- |
| backend/app/core/logging.py | 声明字段白名单、配置专用 logger/handler、把 payload 序列化为精确 JSON 行。 |
| backend/app/core/request_logging.py（新建） | 安全采集 JSON、表单、multipart、路径和查询参数；递归脱敏和截断；不写日志。 |
| backend/app/core/config.py | 声明三项环境设置并校验正文长度。 |
| backend/app/main.py | 编排请求体采集、call_next、状态码/耗时计算和安全写日志。 |
| backend/tests/test_logging.py | 验证专用 formatter 的固定字段集。 |
| backend/tests/test_config.py | 验证默认值、非法上限和 .env.example 配置键。 |
| backend/tests/test_request_logging.py（新建） | 验证真实全局中间件、各种请求类型、脱敏、上传、错误与关闭开关。 |
| .env.example、README.md、docs/change-notes/http-request-parameter-logging.md | 说明设置、固定字段、安全边界、部署与回滚。 |

跨任务接口固定如下：

    # backend/app/core/logging.py
    HTTP_REQUEST_LOG_FIELDS: tuple[str, ...]

    class HttpRequestJsonFormatter(logging.Formatter):
        def format(self, record: logging.LogRecord) -> str: ...

    def configure_http_request_logger() -> logging.Logger: ...
    def log_http_request(payload: Mapping[str, Any]) -> None: ...

    # backend/app/core/request_logging.py
    @dataclass(frozen=True)
    class RequestParameterSnapshot:
        route: str | None
        path_params: dict[str, Any]
        query_params: dict[str, list[str]]
        body_type: str
        body: Any
        files: list[dict[str, Any]]

    async def capture_request_body(
        request: Request,
        *,
        max_body_chars: int,
        sensitive_field_names: frozenset[str],
    ) -> RequestParameterSnapshot: ...

    def parse_sensitive_field_names(raw: str) -> frozenset[str]: ...

    def complete_request_snapshot(
        request: Request,
        body_snapshot: RequestParameterSnapshot,
        *,
        sensitive_field_names: frozenset[str],
    ) -> RequestParameterSnapshot: ...

capture_request_body 在 call_next 前运行以复用 Starlette body cache；parse_sensitive_field_names 将运行配置和内建规则标准化；complete_request_snapshot 在 call_next 完成或抛出后读取 scope 内的 route 和 path_params，并使用相同规则脱敏。三个函数不写日志。log_http_request 仅接受已脱敏的 payload，并再次投影到白名单。

## Task 1: 固定字段请求日志器与运行配置

**Files:**

- Modify: backend/app/core/logging.py
- Modify: backend/app/core/config.py
- Modify: backend/tests/test_logging.py
- Modify: backend/tests/test_config.py
- Modify: .env.example

**Interfaces:**

- Consumes: configure_logging、StructuredJsonFormatter、redact_sensitive_text、Settings、make_settings。
- Produces: HTTP_REQUEST_LOG_FIELDS、HttpRequestJsonFormatter、configure_http_request_logger、log_http_request；Task 3 只能经 log_http_request 写请求日志。

- [ ] **Step 1: 写失败的 logger 和 Settings 测试**

在 test_logging.py 写入下列测试。它证明请求日志只有 10 个顶层键，且普通 extra 字段不能泄漏。

    def test_http_request_formatter_emits_only_whitelisted_fields():
        payload = {
            "method": "POST",
            "path": "/api/example",
            "route": "/api/example",
            "path_params": {},
            "query_params": {},
            "body_type": "json",
            "body": {"name": "demo"},
            "files": [],
            "status_code": 200,
            "duration_ms": 14,
            "request_id": "must-not-appear",
            "tenant_id": 1,
        }
        record = logging.makeLogRecord(
            {"msg": "ignored", "http_request_payload": payload}
        )

        actual = json.loads(HttpRequestJsonFormatter().format(record))

        assert set(actual) == set(HTTP_REQUEST_LOG_FIELDS)
        assert actual["method"] == "POST"
        assert "request_id" not in actual
        assert "tenant_id" not in actual

在 test_config.py 将三项配置名加入 _SETTINGS_FIELDS_IN_ENV_EXAMPLE，并写入：

    def test_http_request_log_settings_defaults_and_custom_sensitive_fields():
        settings = make_settings(
            HTTP_REQUEST_LOG_SENSITIVE_FIELDS="mobile, session_id"
        )
        assert settings.HTTP_REQUEST_LOG_ENABLED is True
        assert settings.HTTP_REQUEST_LOG_MAX_BODY_CHARS == 20000
        assert settings.HTTP_REQUEST_LOG_SENSITIVE_FIELDS == "mobile, session_id"


    def test_http_request_log_max_body_chars_rejects_non_positive():
        with pytest.raises(
            ValidationError, match="HTTP_REQUEST_LOG_MAX_BODY_CHARS"
        ):
            make_settings(HTTP_REQUEST_LOG_MAX_BODY_CHARS=0)

- [ ] **Step 2: 运行测试确认 Red 阶段**

运行：

    backend\.venv\Scripts\python.exe -m pytest -q backend\tests\test_logging.py backend\tests\test_config.py

预期：HttpRequestJsonFormatter、HTTP_REQUEST_LOG_FIELDS 与新的 Settings 字段不存在，或 .env.example 键覆盖检查失败。记录实际失败名称，不在本步骤改源码。

- [ ] **Step 3: 实现最小 logger 和配置支持**

在 logging.py 声明顺序固定的字段元组：

    HTTP_REQUEST_LOG_FIELDS = (
        "method", "path", "route", "path_params", "query_params",
        "body_type", "body", "files", "status_code", "duration_ms",
    )

实现 HttpRequestJsonFormatter.format：从 record.http_request_payload 取得 Mapping，按白名单顺序重建 dict，缺失字段填 None，使用 json.dumps(..., ensure_ascii=False, default=str) 输出。它不能调用现有 StructuredJsonFormatter，不能把 LogRecord、ContextVar、message、logger、timestamp 或其他 extra 合入结果。

实现 configure_http_request_logger：获得 logging.getLogger("app.http_request")，安装唯一 StreamHandler(HttpRequestJsonFormatter())，级别 INFO，propagate=False。configure_logging 在设置 root handler 后调用该函数。实现 log_http_request：再按 HTTP_REQUEST_LOG_FIELDS 投影输入 Mapping 后，以 extra={"http_request_payload": projected} 写入该 logger。

在 Settings 的 LLM_FAILURE_LOG 配置段后新增：

    HTTP_REQUEST_LOG_ENABLED: bool = True
    HTTP_REQUEST_LOG_MAX_BODY_CHARS: int = 20000
    HTTP_REQUEST_LOG_SENSITIVE_FIELDS: str = ""

将 HTTP_REQUEST_LOG_MAX_BODY_CHARS 加入现有 validate_positive_int 装饰器。紧接 .env.example 的 LLM_FAILURE_LOG 配置段加入：

    # HTTP API 调用入参日志：只输出固定字段集；内建敏感字段强制脱敏。
    # 正文超限时 body 保留脱敏前缀并追加 ...[TRUNCATED]。
    HTTP_REQUEST_LOG_ENABLED=true
    HTTP_REQUEST_LOG_MAX_BODY_CHARS=20000
    HTTP_REQUEST_LOG_SENSITIVE_FIELDS=

- [ ] **Step 4: 运行测试确认 Green 阶段**

运行：

    backend\.venv\Scripts\python.exe -m pytest -q backend\tests\test_logging.py backend\tests\test_config.py

预期：全部通过；专用 formatter 的键集合恰为 10 个，普通 StructuredJsonFormatter 的既有输出不变，.env.example 覆盖检查通过。

- [ ] **Step 5: 仅在用户明确授权时提交**

默认不提交。用户明确要求提交时才执行：

    git add backend/app/core/logging.py backend/app/core/config.py backend/tests/test_logging.py backend/tests/test_config.py .env.example
    git commit -m "feat: add fixed-schema HTTP request logger"

## Task 2: 请求参数安全采集与脱敏

**Files:**

- Create: backend/app/core/request_logging.py
- Create: backend/tests/test_request_logging.py

**Interfaces:**

- Consumes: fastapi.Request、app.core.logging.redact_sensitive_text、Task 1 的运行配置。
- Produces: RequestParameterSnapshot、capture_request_body、complete_request_snapshot；Task 3 将它们组合为固定 10 字段 payload。

- [ ] **Step 1: 写失败的采集与脱敏测试**

在新文件定义最小 ASGI Request 工厂 make_request(method, path, headers, query_string, body)。先测试递归脱敏、重复 query 和截断：

    @pytest.mark.anyio
    async def test_capture_request_body_redacts_nested_and_free_text_secrets():
        secret = "sk-" + "testsecret"
        request = make_request(
            method="POST",
            path="/api/items/7",
            query_string=b"tag=a&tag=b&access_token=plain-secret",
            headers=[(b"content-type", b"application/json")],
            body=json.dumps(
                {"profile": {"password": "p", "name": f"Bearer {secret}"}}
            ).encode(),
        )

        snapshot = await capture_request_body(
            request,
            max_body_chars=20000,
            sensitive_field_names=frozenset({"mobile"}),
        )

        assert snapshot.query_params == {
            "tag": ["a", "b"],
            "access_token": ["[REDACTED]"],
        }
        assert snapshot.body["profile"]["password"] == "[REDACTED]"
        assert secret not in json.dumps(snapshot.body)


    @pytest.mark.anyio
    async def test_capture_request_body_truncates_without_extra_metadata_fields():
        request = make_request(
            method="POST",
            path="/api/items",
            headers=[(b"content-type", b"text/plain")],
            body=b"x" * 40,
        )

        snapshot = await capture_request_body(
            request, max_body_chars=20, sensitive_field_names=frozenset()
        )

        assert snapshot.body_type == "text"
        assert snapshot.body == "x" * 20 + "...[TRUNCATED]"
        assert not hasattr(snapshot, "body_truncated")

补充 complete_request_snapshot 测试：在 scope 设置 route.path 为 /api/items/{item_id}、path_params 为 {"item_id": "7"}，断言 body 不变、route 正确、路径参数被安全序列化；没有 route 时断言 route is None 且 path_params == {}。

- [ ] **Step 2: 运行测试确认 Red 阶段**

运行：

    backend\.venv\Scripts\python.exe -m pytest -q backend\tests\test_request_logging.py

预期：导入和函数不存在导致收集或断言失败。此时禁止在 main.py 中添加临时解析实现。

- [ ] **Step 3: 实现独立采集模块**

新模块必须按下列顺序实现：

1. 定义冻结 RequestParameterSnapshot，字段只限 route、path_params、query_params、body_type、body、files；初始 route=None、path_params={}。
2. 实现 parse_sensitive_field_names，合并内建敏感名和 HTTP_REQUEST_LOG_SENSITIVE_FIELDS。字段名先 lower/strip；等于显式集合任一项、或包含 token、secret、password、api_key、api-key、cookie、authorization 时，整个值替换为 [REDACTED]。
3. 安全递归处理 dict、list/tuple 与标量。字符串先按字段名判断再调用 redact_sensitive_text；bytes 返回安全占位，未知对象只输出经 redact_sensitive_text(str(value)) 的字符串。
4. 查询参数通过 request.query_params.multi_items() 构造 dict[str, list[str]]，保留重复键所有值。path_params 不在此阶段读取。
5. JSON 和 application/*+json：从 await request.body() 的缓存 bytes 解码和 json.loads；解码/解析失败时 body_type="invalid_json"、body=None。urlencoded 解析全部文本字段，重复键输出 list。multipart 解析普通字段和 UploadFile 元数据，不输出 file.file、文件 bytes 或路径。text/* 写脱敏文本；其他媒体类型返回 body_type="binary"、body=None。
6. 对 JSON/表单的 JSON 序列化文本和 text 正文执行 max_body_chars。超限时 body 是安全前缀字符串加 ...[TRUNCATED]，不能加任何新状态字段。
7. complete_request_snapshot 从 request.scope.get("route") 的 path 与 request.scope.get("path_params", {}) 读取已路由数据，并接收同一个 sensitive_field_names 参数处理路径参数；未匹配请求安全降级为 route=None、path_params={}。

任何解析异常必须返回 body_type="omitted"、body=None、files=[]，不得把异常交给中间件。Authorization、Cookie 和所有 header 值均不得进入返回对象。

- [ ] **Step 4: 运行测试确认 Green 阶段**

运行：

    backend\.venv\Scripts\python.exe -m pytest -q backend\tests\test_request_logging.py backend\tests\test_logging.py

预期：Task 2 测试全部通过；JSON/查询脱敏和截断按断言工作，既有日志测试持续通过。

- [ ] **Step 5: 仅在用户明确授权时提交**

默认不提交。用户明确要求提交时才执行：

    git add backend/app/core/request_logging.py backend/tests/test_request_logging.py
    git commit -m "feat: capture and redact HTTP request parameters"

## Task 3: 接入全局中间件并做 HTTP 回归

**Files:**

- Modify: backend/app/main.py 的 RequestContextMiddleware.dispatch
- Modify: backend/tests/test_request_logging.py

**Interfaces:**

- Consumes: Task 1 的 log_http_request 与 Settings 字段；Task 2 的 capture_request_body、complete_request_snapshot、RequestParameterSnapshot。
- Produces: 每一个纳入范围的 API 请求都产生一条 10 字段日志，同时保留原响应和错误行为。

- [ ] **Step 1: 写失败的真实中间件集成测试**

在 test_request_logging.py 创建 request_log_client fixture：调用 create_app() 后注册无数据库依赖端点；使用 TestClient(app, raise_server_exceptions=False)；临时以内存 logging.Handler 替换 app.http_request 的 handler，fixture 清理时恢复原 handler、level 和 propagate。

    @app.get("/api/_request-log/items/{item_id}")
    async def get_item(item_id: int, tag: list[str] = Query(default=[])) -> dict:
        return {"item_id": item_id, "tag": tag}

    @app.post("/api/_request-log/json")
    async def post_json(payload: dict) -> dict:
        return payload

    @app.put("/api/_request-log/form")
    async def put_form(
        title: Annotated[str, Form()], token: Annotated[str, Form()]
    ) -> dict:
        return {"title": title}

    @app.delete("/api/_request-log/items/{item_id}")
    async def delete_item(item_id: int, force: bool = False) -> dict:
        return {"item_id": item_id, "force": force}

    @app.patch("/api/_request-log/upload")
    async def patch_upload(
        note: Annotated[str, Form()], file: UploadFile
    ) -> dict:
        return {"note": note, "filename": file.filename}

添加 GET、POST、PUT、DELETE、PATCH 测试，所有测试都先断言响应，再以 only_payload(records) 读取一行 JSON，并断言 set(payload) == set(HTTP_REQUEST_LOG_FIELDS)。最小 GET/POST 样例：

    def test_get_logs_path_and_repeated_query(request_log_client):
        client, records = request_log_client
        response = client.get(
            "/api/_request-log/items/7", params=[("tag", "a"), ("tag", "b")]
        )
        payload = only_payload(records)

        assert response.json() == {"item_id": 7, "tag": ["a", "b"]}
        assert payload["method"] == "GET"
        assert payload["route"] == "/api/_request-log/items/{item_id}"
        assert payload["path_params"] == {"item_id": "7"}
        assert payload["query_params"] == {"tag": ["a", "b"]}


    def test_post_logs_redacted_json_without_breaking_body_parsing(request_log_client):
        client, records = request_log_client
        response = client.post(
            "/api/_request-log/json",
            json={"name": "demo", "token": "never-log"},
        )
        payload = only_payload(records)

        assert response.json()["token"] == "never-log"
        assert payload["body"] == {"name": "demo", "token": "[REDACTED]"}
        assert "never-log" not in json.dumps(payload)

补充：PUT form token 脱敏；DELETE force query；PATCH multipart 的 files 仅含元数据且日志没有上传 bytes；非法 JSON；404/500；超长正文；HTTP_REQUEST_LOG_ENABLED=false；人为抛出 logger handler 异常；OPTIONS 和 /docs 不产生日志。

- [ ] **Step 2: 运行测试确认 Red 阶段**

运行：

    backend\.venv\Scripts\python.exe -m pytest -q backend\tests\test_request_logging.py

预期：端点的业务响应可成功，但 records 为空，或中间件尚未调用新接口。确认全部请求方法、上传、错误与开关用例为 Red。

- [ ] **Step 3: 对 RequestContextMiddleware 做最小接入**

保留 request_id_var.set、bind_request、started、response headers、reset_request_binding 与 request_id_var.reset 的语义。实现下面的控制流，状态码默认 500：

    should_log = (
        settings.HTTP_REQUEST_LOG_ENABLED
        and request.url.path.startswith(settings.API_PREFIX)
        and request.method in {"GET", "POST", "PUT", "PATCH", "DELETE"}
    )
    sensitive_field_names = parse_sensitive_field_names(
        settings.HTTP_REQUEST_LOG_SENSITIVE_FIELDS
    )
    body_snapshot = (
        await capture_request_body(
            request,
            max_body_chars=settings.HTTP_REQUEST_LOG_MAX_BODY_CHARS,
            sensitive_field_names=sensitive_field_names,
        )
        if should_log
        else None
    )
    status_code = 500
    try:
        response = await call_next(request)
        status_code = response.status_code
        response.headers["X-Request-ID"] = request_id
        response.headers["X-Response-Time-Ms"] = str(
            int((time.perf_counter() - started) * 1000)
        )
        return response
    finally:
        if body_snapshot is not None:
            try:
                snapshot = complete_request_snapshot(
                    request,
                    body_snapshot,
                    sensitive_field_names=sensitive_field_names,
                )
                log_http_request(
                    {
                        "method": request.method,
                        "path": request.url.path,
                        "route": snapshot.route,
                        "path_params": snapshot.path_params,
                        "query_params": snapshot.query_params,
                        "body_type": snapshot.body_type,
                        "body": snapshot.body,
                        "files": snapshot.files,
                        "status_code": status_code,
                        "duration_ms": int(
                            (time.perf_counter() - started) * 1000
                        ),
                    }
                )
            except Exception:
                logger.exception("http request logging failed")
        reset_request_binding()
        request_id_var.reset(token)

不得捕获或替换 call_next 的异常。logging failed 诊断使用普通 logger 可以保留现有结构化元数据，但专用请求日志行不得多出字段。若 multipart 的 request.form() 会消费下游 stream，采集器必须只解析 await request.body() 缓存的 bytes；POST JSON 和 PUT form 的响应断言是该不回归约束。

- [ ] **Step 4: 运行专项与安全回归**

运行：

    backend\.venv\Scripts\python.exe -m pytest -q backend\tests\test_request_logging.py backend\tests\test_logging.py backend\tests\test_config.py backend\tests\test_security.py backend\tests\test_app_boundary.py

预期：全部通过。特别确认每个纳入范围的请求只有一条日志、日志键集合严格为 10 个、token/password/Bearer/sk- 文本/上传二进制不出现、关闭开关和排除路径不记录，并且 X-Request-ID、X-Response-Time-Ms、业务 JSON 和异常响应不变。

- [ ] **Step 5: 仅在用户明确授权时提交**

默认不提交。用户明确要求提交时才执行：

    git add backend/app/main.py backend/tests/test_request_logging.py
    git commit -m "feat: log redacted HTTP request parameters"

## Task 4: 运行文档、变更记录与最终验收

**Files:**

- Modify: README.md 的关键配置表
- Create: docs/change-notes/http-request-parameter-logging.md
- Verify: docs/superpowers/specs/2026-08-11-http-request-parameter-logging-design.md
- Verify: docs/superpowers/plans/2026-08-11-http-request-parameter-logging.md
- Verify: Task 1-3 的全部文件

**Interfaces:**

- Consumes: 已通过测试的 10 字段日志、三个 Settings 键和设计中的安全边界。
- Produces: 与实际行为一致的运行说明与监测侧变更记录；不修改 API 总文档。

- [ ] **Step 1: 写失败的文档完整性检查**

先运行：

    rg -n "HTTP_REQUEST_LOG_ENABLED|HTTP_REQUEST_LOG_MAX_BODY_CHARS|HTTP_REQUEST_LOG_SENSITIVE_FIELDS" README.md docs\change-notes\http-request-parameter-logging.md

预期：在文档修改前 README 与 change-note 不能找到全部配置说明。不得把这些键写入 docs/API接口文档.md，因为 API 请求/响应契约未变化。

- [ ] **Step 2: 更新运行文档和 change-note**

在 README 的关键配置表增加 HTTP_REQUEST_LOG_ENABLED / HTTP_REQUEST_LOG_MAX_BODY_CHARS / HTTP_REQUEST_LOG_SENSITIVE_FIELDS。说明默认启用、上限 20000、额外敏感字段使用逗号分隔、内建脱敏不能关闭、紧急止损可设 ENABLED=false 并重启 API。

新建 docs/change-notes/http-request-parameter-logging.md，必须含以下六节：

1. 变更摘要：/api 的 GET/POST/PUT/PATCH/DELETE 输出 10 字段调用入参日志。
2. 字段与安全边界：逐字列出 10 个字段；记录路径/查询/JSON/表单/multipart 文本字段；不记录凭证、请求头与文件二进制。
3. 配置和部署：三个环境变量、默认值、...[TRUNCATED] 语义、配置重启后生效。
4. API/原型/生命周期影响：API 响应、前端页面和采集任务生命周期均无变化；不更新 API 总文档的原因。
5. 验证：Task 3 pytest 命令与通过结果，明确没有调用真实平台。
6. 回滚：设置 HTTP_REQUEST_LOG_ENABLED=false 并重启 API；没有数据库迁移或 downgrade。

- [ ] **Step 3: 运行文档和风险匹配验证**

运行：

    rg -n "HTTP_REQUEST_LOG_ENABLED|HTTP_REQUEST_LOG_MAX_BODY_CHARS|HTTP_REQUEST_LOG_SENSITIVE_FIELDS" README.md .env.example docs\change-notes\http-request-parameter-logging.md
    $placeholderPattern = 'TO' + 'DO|'
    $placeholderPattern += 'T'
    $placeholderPattern += 'B' + 'D|待' + '定|待确' + '认'
    rg -n $placeholderPattern docs\change-notes\http-request-parameter-logging.md docs\superpowers\plans\2026-08-11-http-request-parameter-logging.md
    git diff --check
    backend\.venv\Scripts\python.exe -m pytest -q backend\tests\test_request_logging.py backend\tests\test_logging.py backend\tests\test_config.py backend\tests\test_security.py backend\tests\test_app_boundary.py
    codegraph status
    codegraph sync
    codegraph status
    git status --short

预期：配置键可定位、占位符检索无结果、diff 空白检查无输出、pytest 全绿、CodeGraph 同步后正常、工作树只含本功能文件。CodeGraph 同步失败单独报告，不否定已通过测试。

- [ ] **Step 4: 人工复核日志样例**

用 POST JSON、PATCH 上传和 GET 重复 query 的捕获记录逐条检查：

    assert set(payload) == {
        "method", "path", "route", "path_params", "query_params",
        "body_type", "body", "files", "status_code", "duration_ms",
    }
    assert "Authorization" not in json.dumps(payload)
    assert "never-log" not in json.dumps(payload)
    assert "private-binary" not in json.dumps(payload)

确认 README 和 change-note 的默认值、截断文本、关闭和回滚方式与实现完全一致；不一致时先修正，再重复 Step 3。

- [ ] **Step 5: 仅在用户明确授权时提交**

默认不提交。用户明确要求提交时，先确认 diff 只含本功能文件，再执行：

    git add README.md .env.example docs/change-notes/http-request-parameter-logging.md backend/app/core/logging.py backend/app/core/request_logging.py backend/app/core/config.py backend/app/main.py backend/tests/test_logging.py backend/tests/test_config.py backend/tests/test_request_logging.py
    git commit -m "feat: add secure HTTP request parameter logging"
