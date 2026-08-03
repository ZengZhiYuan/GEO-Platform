# 配置校验按环境放宽 实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 让 ANALYTICS_CACHE Redis 凭证按环境可选（非生产免密直连、生产账号密码必填），并移除 prod 对 API_AUTH 系列配置的 fail-fast 校验。

**Architecture:** 纯配置校验规则调整，不改客户端连接逻辑（`AnalyticsCache._build_client` 已支持 `username=None`/`password=None` 免密直连）。只改 `backend/app/core/config.py` 的 `validate_runtime_contract` 校验块、对应测试与 `.env.example` 注释。

**Tech Stack:** Python 3.11 / Pydantic v2 Settings / pytest（SQLite + stub 环境，不连真实 Redis）

## Global Constraints

- 所有 pytest / python 命令必须使用 `backend\.venv\Scripts\python.exe` 显式可执行文件（AGENTS.md）。
- 认证状态：Red-Green TDD——先写失败测试，再改实现。
- **提交规则（AGENTS.md）**：未经用户明确要求不得 commit；每个 Commit 步骤执行前先征得用户同意。
- 客户端 `analytics_cache.py` 零改动；不得回退/复用 `REDIS_URL`。
- 生产校验保持 fail-fast 精神：ANALYTICS_CACHE 生产缺账号密码、OSS 凭证、AGENT_LLM 配置的校验都不得误删。
- `.env.example` 中 `ANALYTICS_CACHE_REDIS_USERNAME=<from-nacos-or-secret-store>` 等占位符行必须原样保留（`test_config.py::test_env_example_documents_prod_fail_fast_requirements` 断言这些行存在）。
- 测试不连接真实 Redis / 平台，使用 `make_settings`（`tests/test_config.py`）构造 Settings。

---

### Task 1: ANALYTICS_CACHE 凭证按环境可选

**Files:**
- Modify: `backend/app/core/config.py:662-684`（通用块：删除 username/password 强制）
- Modify: `backend/app/core/config.py:706-722`（生产块：增加 username 必填）
- Test: `backend/tests/geo_monitoring/test_analytics_cache.py:183-209`（改断言）、`:231-253`（增断言）

**Interfaces:**
- Consumes: `make_settings(**overrides)`（`tests.test_config.py` 导出，接受任意 Settings 字段覆盖）
- Produces: 无新接口。行为契约：非生产 `ANALYTICS_CACHE_ENABLED=true` 仅要求 host；生产要求 host+username+password 三者非空。

- [ ] **Step 1: 改写非生产校验测试（Red 起点）**

将 `test_analytics_cache_enabled_requires_host_username_password`（183-209 行）整体替换为：

```python
def test_analytics_cache_enabled_requires_host_only_in_non_prod(tmp_path):
    # host 必填（保持不变）
    with pytest.raises(ValidationError, match="ANALYTICS_CACHE_REDIS_HOST"):
        make_settings(
            REPORT_STORAGE_DIR=str(tmp_path),
            ANALYTICS_CACHE_ENABLED=True,
            ANALYTICS_CACHE_REDIS_HOST=None,
        )

    # 凭证缺省 = 免密直连，非生产合法
    settings = make_settings(
        REPORT_STORAGE_DIR=str(tmp_path),
        ANALYTICS_CACHE_ENABLED=True,
        ANALYTICS_CACHE_REDIS_HOST="cache.example.test",
        ANALYTICS_CACHE_REDIS_USERNAME=None,
        ANALYTICS_CACHE_REDIS_PASSWORD=None,
    )
    assert settings.ANALYTICS_CACHE_ENABLED is True
    assert settings.ANALYTICS_CACHE_REDIS_USERNAME is None
    assert settings.ANALYTICS_CACHE_REDIS_PASSWORD is None
```

- [ ] **Step 2: 给生产测试增加 username 必填断言**

在 `test_prod_analytics_cache_rejects_empty_password_localhost_and_test_hosts`（231-253 行）的 `base` 字典（含 `ANALYTICS_CACHE_REDIS_USERNAME: "u"`）之后追加：

```python
    with pytest.raises(ValidationError, match="ANALYTICS_CACHE_REDIS_USERNAME"):
        make_settings(**{**base, "ANALYTICS_CACHE_REDIS_USERNAME": ""})
```

- [ ] **Step 3: 运行测试确认失败**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_analytics_cache.py
```

Expected: 新测试 FAIL——非生产缺凭证仍抛 ValidationError；prod username 为空未报错。

- [ ] **Step 4: 修改通用块校验**

`backend/app/core/config.py:662-684`，将：

```python
        if self.ANALYTICS_CACHE_ENABLED:
            host = (self.ANALYTICS_CACHE_REDIS_HOST or "").strip()
            username = (self.ANALYTICS_CACHE_REDIS_USERNAME or "").strip()
            password = (
                self.ANALYTICS_CACHE_REDIS_PASSWORD.get_secret_value()
                if self.ANALYTICS_CACHE_REDIS_PASSWORD is not None
                else ""
            )
            if not host:
                raise ValueError(
                    "ANALYTICS_CACHE_REDIS_HOST is required when "
                    "ANALYTICS_CACHE_ENABLED=true"
                )
            if not username:
                raise ValueError(
                    "ANALYTICS_CACHE_REDIS_USERNAME is required when "
                    "ANALYTICS_CACHE_ENABLED=true"
                )
            if not password:
                raise ValueError(
                    "ANALYTICS_CACHE_REDIS_PASSWORD is required when "
                    "ANALYTICS_CACHE_ENABLED=true"
                )
```

替换为：

```python
        if self.ANALYTICS_CACHE_ENABLED:
            host = (self.ANALYTICS_CACHE_REDIS_HOST or "").strip()
            if not host:
                raise ValueError(
                    "ANALYTICS_CACHE_REDIS_HOST is required when "
                    "ANALYTICS_CACHE_ENABLED=true"
                )
            # 非生产允许免密直连（username/password 缺省）；生产必填见下方 prod 块
```

- [ ] **Step 5: 修改生产块校验**

`backend/app/core/config.py:706-722`，将：

```python
            if self.ANALYTICS_CACHE_ENABLED:
                host = (self.ANALYTICS_CACHE_REDIS_HOST or "").strip()
                password = (
                    self.ANALYTICS_CACHE_REDIS_PASSWORD.get_secret_value()
                    if self.ANALYTICS_CACHE_REDIS_PASSWORD is not None
                    else ""
                )
                if not password:
                    raise ValueError(
                        "ANALYTICS_CACHE_REDIS_PASSWORD must be non-empty "
                        "when APP_ENV=prod and ANALYTICS_CACHE_ENABLED=true"
                    )
                if _is_forbidden_analytics_cache_host(host):
                    raise ValueError(
                        "ANALYTICS_CACHE_REDIS_HOST must not use localhost "
                        "or test hosts when APP_ENV=prod"
                    )
```

替换为：

```python
            if self.ANALYTICS_CACHE_ENABLED:
                host = (self.ANALYTICS_CACHE_REDIS_HOST or "").strip()
                username = (self.ANALYTICS_CACHE_REDIS_USERNAME or "").strip()
                password = (
                    self.ANALYTICS_CACHE_REDIS_PASSWORD.get_secret_value()
                    if self.ANALYTICS_CACHE_REDIS_PASSWORD is not None
                    else ""
                )
                if not username:
                    raise ValueError(
                        "ANALYTICS_CACHE_REDIS_USERNAME must be non-empty "
                        "when APP_ENV=prod and ANALYTICS_CACHE_ENABLED=true"
                    )
                if not password:
                    raise ValueError(
                        "ANALYTICS_CACHE_REDIS_PASSWORD must be non-empty "
                        "when APP_ENV=prod and ANALYTICS_CACHE_ENABLED=true"
                    )
                if _is_forbidden_analytics_cache_host(host):
                    raise ValueError(
                        "ANALYTICS_CACHE_REDIS_HOST must not use localhost "
                        "or test hosts when APP_ENV=prod"
                    )
```

- [ ] **Step 6: 运行测试确认通过**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_analytics_cache.py backend\tests\test_config.py
```

Expected: 全部 PASS（含 `test_analytics_cache_client_uses_dedicated_kwargs_not_redis_url`——客户端未改动）。

- [ ] **Step 7: Commit（需用户授权后执行）**

```bash
git add backend/app/core/config.py backend/tests/geo_monitoring/test_analytics_cache.py
git commit -m "feat(core): ANALYTICS_CACHE 凭证按环境可选（非生产免密直连，生产必填账号密码）"
```

---

### Task 2: 移除 prod 对 API_AUTH 的 fail-fast

**Files:**
- Modify: `backend/app/core/config.py:189-198`（删除 `_require_production_api_auth_env_vars` 函数）
- Modify: `backend/app/core/config.py:695-702`（删除生产块 3 处 API_AUTH 校验）
- Test: `backend/tests/test_security.py:633-647`（反转断言）

**Interfaces:**
- Consumes: `make_settings`、`_prod_required_overrides`（均来自 `tests.test_config`，模式同 `test_analytics_cache.py:32`）
- Produces: 无新接口。行为契约：prod 允许 `API_AUTH_ENABLED=false`、token 为空启动；`parsed_api_auth_token_entries()` 返回 `[]`。

- [ ] **Step 1: 反转测试（Red 起点）**

将 `test_prod_requires_api_auth_enabled`（633-647 行）整体替换为：

```python
def test_prod_allows_api_auth_disabled(monkeypatch, tmp_path):
    from tests.test_config import _prod_required_overrides

    overrides = _prod_required_overrides()
    overrides["API_AUTH_ENABLED"] = False
    overrides["API_AUTH_BEARER_TOKENS"] = ""
    overrides["API_AUTH_TOKEN_MAP_JSON"] = "[]"
    settings = make_settings(REPORT_STORAGE_DIR=str(tmp_path), **overrides)

    assert settings.APP_ENV == "prod"
    assert settings.API_AUTH_ENABLED is False
    assert settings.parsed_api_auth_token_entries() == []
```

注：`make_settings` 若未在 test_security.py 顶部导入，则在本测试函数内 `from tests.test_config import make_settings` 亦可（文件已按此模式导入 `app.core.config.Settings` 等）。

- [ ] **Step 2: 运行测试确认失败**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\test_security.py::test_prod_allows_api_auth_disabled
```

Expected: FAIL——`API_AUTH_ENABLED must be true when APP_ENV=prod`。

- [ ] **Step 3: 删除生产块 API_AUTH 校验**

`backend/app/core/config.py:695-702`，删除：

```python
            if not self.API_AUTH_ENABLED:
                raise ValueError("API_AUTH_ENABLED must be true when APP_ENV=prod")
            if not self.parsed_api_auth_token_entries():
                raise ValueError(
                    "API_AUTH_TOKEN_MAP_JSON or API_AUTH_BEARER_TOKENS is required "
                    "when APP_ENV=prod"
                )
            _require_production_api_auth_env_vars()
```

- [ ] **Step 4: 删除 `_require_production_api_auth_env_vars` 函数**

`backend/app/core/config.py:189-198`，删除：

```python
def _require_production_api_auth_env_vars() -> None:
    _require_explicit_env_var("API_AUTH_ENABLED")
    if (
        "API_AUTH_TOKEN_MAP_JSON" not in os.environ
        and "API_AUTH_BEARER_TOKENS" not in os.environ
    ):
        raise ValueError(
            "API_AUTH_TOKEN_MAP_JSON or API_AUTH_BEARER_TOKENS must be "
            "explicitly set when APP_ENV=prod"
        )
```

（已 grep 确认该函数仅 config.py 189/702 两处引用，删除安全。`_require_explicit_env_var` 仍被 MOLIZHISHU 生产校验使用，保留。）

- [ ] **Step 5: 运行测试确认通过**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\test_security.py backend\tests\test_config.py
```

Expected: 全部 PASS（`_prod_required_overrides` 保留 API_AUTH 项，既有 prod 测试不受影响）。

- [ ] **Step 6: Commit（需用户授权后执行）**

```bash
git add backend/app/core/config.py backend/tests/test_security.py
git commit -m "feat(core): 移除 prod 对 API_AUTH 系列的 fail-fast 校验"
```

---

### Task 3: 文档与 .env.example 同步

**Files:**
- Modify: `.env.example`（文件头 5-8 行注释、ANALYTICS_CACHE 段 26-27 行注释、API_AUTH 段 178 行注释）
- Create: `docs/change-notes/2026-08-03-config-validation-env-adjustments.md`

**Interfaces:**
- Consumes: Task 1 / Task 2 已确定的最终行为
- Produces: 变更记录，供 test / 集成分支同步总文档

- [ ] **Step 1: 更新 .env.example 文件头注释（5-8 行）**

原文：

```
# 生产环境 APP_ENV=prod 时 fail-fast：DRAMATIQ_BROKER 必须为 redis；AGENT_LLM_BASE_URL、
# AGENT_LLM_API_KEY、AGENT_LLM_MODEL 必填；API_AUTH_ENABLED 必须为 true 且配置 API token；
# 启用模力指数时须显式设置 MOLIZHISHU_ENABLED、
# MOLIZHISHU_API_TOKEN、MOLIZHISHU_PROVIDER_BATCH_ENABLED（勿依赖代码默认值）。
```

改为：

```
# 生产环境 APP_ENV=prod 时 fail-fast：DRAMATIQ_BROKER 必须为 redis；AGENT_LLM_BASE_URL、
# AGENT_LLM_API_KEY、AGENT_LLM_MODEL 必填；启用 ANALYTICS_CACHE 时须配置账号密码；
# 启用模力指数时须显式设置 MOLIZHISHU_ENABLED、
# MOLIZHISHU_API_TOKEN、MOLIZHISHU_PROVIDER_BATCH_ENABLED（勿依赖代码默认值）。
```

（保留「生产环境」与 `APP_ENV=prod` 字样——`test_config.py::test_env_example_documents_prod_fail_fast_requirements` 断言其存在。）

- [ ] **Step 2: 更新 ANALYTICS_CACHE 段注释（26-27 行）**

原文：

```
# Dedicated analytics cache Redis（独立连接；禁止回退 REDIS_URL）。
# 真实 host/username/password 只通过 .env、Nacos 或密钥系统注入。
```

改为：

```
# Dedicated analytics cache Redis（独立连接；禁止回退 REDIS_URL）。
# 非生产可免密直连（USERNAME/PASSWORD 留空）；生产必须注入真实账号密码。
# 真实 host/username/password 只通过 .env、Nacos 或密钥系统注入。
```

（下方占位符行原样保留。）

- [ ] **Step 3: 更新 API_AUTH 段注释（178 行）**

原文：

```
# 业务 API 鉴权（O7）：生产 APP_ENV=prod 必须 API_AUTH_ENABLED=true 且配置 token
```

改为：

```
# 业务 API 鉴权（O7）：不强制生产开启；鉴权由网关等外部层承担时保持默认关闭
```

- [ ] **Step 4: 新增 change-note**

创建 `docs/change-notes/2026-08-03-config-validation-env-adjustments.md`，内容要点：

- **背景**：测试环境 Redis 免密直连；生产鉴权由外部层承担。
- **校验规则变化**：
  1. ANALYTICS_CACHE：非生产启用仅要求 host，username/password 可选（免密直连）；生产要求三者必填且 host 禁 localhost/test 主机。
  2. prod 不再强制 API_AUTH_ENABLED=true、不再要求 token 必填或显式环境变量。
- **客户端与接口**：无接口契约变化，`AnalyticsCache._build_client` 零改动。
- **测试**：`test_analytics_cache.py`、`test_security.py`、`test_config.py` 断言同步。
- **部署影响**：已部署生产实例若 ANALYTICS_CACHE 仅配 password，需补配 username（Redis 默认用户名 `default`）；API_AUTH 由外部鉴权层（网关）承接，请确认网关已生效。
- **文档**：`.env.example` 注释同步；两份总文档由 test / 集成分支统一同步。

- [ ] **Step 5: 验证 .env.example 文档测试**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\test_config.py::test_env_example_documents_prod_fail_fast_requirements
```

Expected: PASS（占位符行与「生产环境」字样保留）。

- [ ] **Step 6: Commit（需用户授权后执行）**

```bash
git add .env.example docs/change-notes/2026-08-03-config-validation-env-adjustments.md
git commit -m "docs: 同步 .env.example 与 change-note（配置校验按环境放宽）"
```

---

### Task 4: 回归验证

**Files:**
- 无代码改动；仅运行验证

- [ ] **Step 1: 运行全部相关测试**

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_analytics_cache.py backend\tests\test_security.py backend\tests\test_config.py backend\tests\test_readiness.py backend\tests\test_deployment_contract.py
```

Expected: 全部 PASS。

- [ ] **Step 2: 完整回归**

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests
```

Expected: 全绿。若有失败，先按 systematic-debugging 定位根因再修，不直接改测试绕过。

- [ ] **Step 3: 检查 git 状态与 diff**

```powershell
git status --short
git diff --check
git diff
```

Expected: 仅 config.py、3 个测试文件、`.env.example`、2 个文档文件（spec + plan + change-note）的预期改动；无乱码、无敏感信息、无无关改动。

- [ ] **Step 4: 更新 CodeGraph 索引**

```bash
codegraph status
codegraph sync
codegraph status
```

（文档-only 任务跳过；本任务含源码改动，须同步。）
