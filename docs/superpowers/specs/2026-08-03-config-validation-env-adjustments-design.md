# 配置校验按环境放宽设计（2026-08-03）

## 背景

两个独立需求，均属部署环境校验规则调整：

1. **ANALYTICS_CACHE Redis 可选认证**：测试环境 Redis 免密直连，生产环境需要账号密码。
2. **移除 prod 对 API_AUTH 系列的 fail-fast**：生产鉴权由网关等外部层承担，prod 允许 `API_AUTH_ENABLED=false`、`API_AUTH_BEARER_TOKENS=` 空、`API_AUTH_TOKEN_MAP_JSON=[]` 启动。

---

## 一、ANALYTICS_CACHE Redis 可选认证

### 现状

`backend/app/core/config.py` `validate_runtime_contract` 在 `ANALYTICS_CACHE_ENABLED=true` 时无条件强制 `ANALYTICS_CACHE_REDIS_USERNAME` 与 `ANALYTICS_CACHE_REDIS_PASSWORD` 非空，测试环境（免密直连）无法启用缓存。

客户端已天然支持免密：`AnalyticsCache._build_client`（`backend/app/geo_monitoring/services/analytics_cache.py`）在凭证缺省时传入 `username=None` / `password=None`，即 redis-py 免密直连。**客户端零改动**。

### 目标规则

| 环境 | `ANALYTICS_CACHE_ENABLED=true` 时的校验 |
| --- | --- |
| 非生产（dev / test 等） | host 必填；username / password **可选**（缺省即免密直连） |
| 生产（APP_ENV=prod） | host + username + password **三者必填**；host 禁止 localhost / test 主机（保留现有检查） |

生产收紧为「账号密码都必填」：Redis ACL 托管实例（如阿里云）通常两者都必需，与「生产环境需要账号密码」的表述一致。

### 改动点

- **`backend/app/core/config.py`**：通用块只保留 host 必填检查，删除 username / password 强制；生产块在 password 非空基础上增加 username 非空。
- **`backend/tests/geo_monitoring/test_analytics_cache.py`**：`test_analytics_cache_enabled_requires_host_username_password`（183-209 行）改为「非生产仅要求 host，凭证可缺省」；`test_prod_analytics_cache_rejects_empty_password_localhost_and_test_hosts`（231-253 行）增加 username 为空同样报错。
- **`.env.example`**：ANALYTICS_CACHE 段注释说明非生产可免密（USERNAME / PASSWORD 留空），生产必须注入账号密码。
- **无需改动**：readiness 探针、`warm_analytics_cache.py` 等脚本均经 settings 取配置，自动生效。

---

## 二、移除 prod 对 API_AUTH 的 fail-fast

### 现状

`validate_runtime_contract` 生产块（695-702 行）+ `_require_production_api_auth_env_vars`（189-198 行）共 3 处校验：

1. `API_AUTH_ENABLED must be true when APP_ENV=prod`
2. `API_AUTH_TOKEN_MAP_JSON or API_AUTH_BEARER_TOKENS is required when APP_ENV=prod`
3. 上述键必须显式写入进程环境变量（`_require_production_api_auth_env_vars`，仅 config.py 内 189/702 两处引用）

`API_AUTH_DEFAULT_TENANT_ID` 本无 prod 校验，保持默认值 1。

### 目标

prod 启动时不再对 API_AUTH 系列做任何必填/显式校验；`API_AUTH_ENABLED=false`、`API_AUTH_DEFAULT_TENANT_ID=1`、`API_AUTH_BEARER_TOKENS=` 空、`API_AUTH_TOKEN_MAP_JSON=[]` 均为合法生产配置。鉴权开关为 false 时，既有鉴权中间件路径自然不生效，`parsed_api_auth_token_entries` / `lookup_api_auth_token` 等解析逻辑保持不变。

### 改动点

- **`backend/app/core/config.py`**：删除生产块 3 处 API_AUTH 校验（695-702 行）与 `_require_production_api_auth_env_vars` 函数（189-198 行）。
- **`backend/tests/test_security.py`**：`test_prod_requires_api_auth_enabled`（633-647 行）删除，改为断言 prod 在 `API_AUTH_ENABLED=false` 时可正常构建 Settings。
- **`backend/tests/test_config.py`**：`_prod_required_overrides()` 中的 API_AUTH 项不再必需，保留不影响（仍为合法配置）；如调整需同步全部使用点，故**保持不动**。
- **`.env.example`**：API_AUTH 段注释（178 行）与文件头生产 fail-fast 说明（6 行）移除「生产必须 API_AUTH_ENABLED=true 且配置 token」措辞。

---

## 测试策略

TDD：先改测试断言为期望行为（Red），再改 `config.py` 校验（Green）。验证命令：

```powershell
backend\.venv\Scripts\python.exe -m pytest -v backend\tests\geo_monitoring\test_analytics_cache.py backend\tests\test_config.py backend\tests\test_security.py
```

## 文档

- 新增 `docs/change-notes/` 变更片段：两份规则变化、影响环境（生产必须配 ANALYTICS_CACHE 账号密码；prod 不再强制 API_AUTH）、测试与部署影响。
- `docs/API接口文档.md` 与 `docs/原型功能_API映射整合精简版.md` 不直接修改（纯配置校验变化，集成阶段统一同步）。
- 部署提示：已部署生产实例若 ANALYTICS_CACHE 当前仅配置 password，需在发布前补配 username（Redis 默认用户名为 `default`）。
