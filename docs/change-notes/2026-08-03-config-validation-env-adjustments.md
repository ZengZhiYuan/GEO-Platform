# 配置校验按环境放宽（ANALYTICS_CACHE 凭证可选 / prod 不强制 API_AUTH）

**分支：** `dev-restructure/zzy-restructure_all_schema_and_service_logic`

## 背景

测试环境 Redis 免密直连，此前 ANALYTICS_CACHE 生产级校验要求用户名密码导致本地与测试启动困难；生产环境业务 API 鉴权改由外部层（网关）承担，不再由应用强制。

## 校验规则变化

1. **ANALYTICS_CACHE**：非生产启用仅要求 host，username / password 可选（免密直连）；生产（`APP_ENV=prod`）要求 host、username、password 三者必填，且 host 禁止 localhost / test 主机。
2. **API_AUTH**：prod 不再强制 `API_AUTH_ENABLED=true`，不再要求 token 必填或显式环境变量；鉴权由网关等外部层承担时保持默认关闭。

## 客户端与接口

无接口契约变化，`AnalyticsCache._build_client` 零改动。既有非生产/生产行为不变，仅放宽校验边界。

## 测试

- `test_analytics_cache.py`、`test_security.py`、`test_config.py` 断言同步（如 `test_env_example_documents_prod_fail_fast_requirements` 仍断言 `.env.example` 占位符行与「生产环境」字样）。

## 部署影响

- 已部署生产实例若 ANALYTICS_CACHE 仅配置 password，需补配 username（Redis 默认用户名 `default`）。
- API_AUTH 由外部鉴权层（网关）承接，请确认网关已生效。

## 文档

`.env.example` 注释同步（文件头 fail-fast 说明、ANALYTICS_CACHE 段、API_AUTH 段）；两份总文档由 test / 集成分支统一同步。
