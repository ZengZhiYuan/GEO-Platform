# Nacos 配置中心接入变更片段

## 变更类型
新增功能（生产配置中心接入），无 API 接口契约变化。

## 涉及配置项
- 复用既有 `NACOS_*` 字段（`NACOS_ENABLED / NACOS_SERVER_ADDRESSES / NACOS_NAMESPACE / NACOS_GROUP / NACOS_USERNAME / NACOS_PASSWORD / NACOS_CONFIG_DATA_ID`），未新增环境变量。
- `NACOS_ACCESS_TOKEN` 字段保留但本次不使用（鉴权走 username/password，SDK 自管 accessToken）。

## 行为变化
- `NACOS_ENABLED=true` 时，`get_settings()` 从 `NACOS_CONFIG_DATA_ID`（KEY=VALUE/properties 格式）拉取业务配置并注入运行配置。
- 优先级：**Nacos > 进程环境变量 > .env**（`get_settings()` 将 Nacos 值覆盖写入 `os.environ` 后再构造 `Settings()`）。
- `NACOS_ENABLED=true` 但 Nacos 连不上 / 鉴权失败 / 内容为空 → 应用启动 **fail-fast**。
- 拉取使用 `get_config(..., no_snapshot=True)`：不把含密钥的配置写入本地 snapshot 目录，且 Nacos 不可达时直接抛错而非回退本地快照（与 fail-fast 一致）。`.gitignore` 已加入 `nacos-data/` 兜底。
- `/ready` 在启用 Nacos 时追加真实连通性探测（`NacosReadinessProbe` 实际 `get_config`）；失败或配置为空将 `/ready` 置为 `not_ready`（与启动 fail-fast 一致）。
- **bootstrap 隔离**：`get_settings()` 注入 Nacos 下发键时**跳过 `NACOS_*`**，禁止业务配置覆盖连接参数。
- **异常脱敏**：`/ready` 的 Nacos 探测失败响应只回固定文案 `nacos probe failed`，异常类型与详情仅写受控日志。
- **bootstrap 文件优先级**：进程环境变量 > `.env` > `../.env`（与 Settings 的 `env_file` 顺序一致）。

## bootstrap 分层
- `NACOS_*` 为 bootstrap 连接参数，来自 `.env` / 进程环境变量，不从 Nacos 获取（避免循环依赖）。
- 地址须为 `host:port`（`/nacos` context 由 SDK 自动补齐），与既有 `_validate_nacos_addresses` 一致。
- 其余业务配置（DATABASE_URL、平台密钥、AGENT_LLM_* 等）可由 Nacos 下发；本地 `.env` 仅作 bootstrap 与兜底。

## 新增文件 / 改动
- 新增 `backend/app/core/nacos_config.py`：`parse_properties_config`、`read_nacos_bootstrap_params`、`_resolve_enabled_endpoint`、`_default_nacos_client_factory`、`fetch_nacos_config`、`NacosReadinessProbe`。
- `backend/app/core/config.py`：`get_settings()` 注入 Nacos 配置；新增可注入 `_nacos_config_provider` 钩子。
- `backend/app/main.py`：删除占位 `_NacosReadyProbe`，改用 `NacosReadinessProbe`。
- `.env.example`：Nacos 段增加 bootstrap / 优先级 / fail-fast 注释（仅占位，无密钥）。

## 测试
- 新增 `backend/tests/test_nacos_config.py`（34 用例）：properties 解析、bootstrap 读取优先级（含 `.env` > `../.env` 回归）、fetch（注入 fake client，成功/禁用/缺参/连接失败/空内容/敏感异常脱敏）、`get_settings` 注入与优先级、bootstrap 键隔离、就绪探针成功/失败/空内容/禁用、`/ready` 失败响应脱敏。
- 现有 `backend/tests/test_config.py` 的 Nacos 校验用例不联网、保持通过（`Settings(...)` 直接构造路径不触发拉取）。
- 已知既存（与本任务无关）失败：`test_env_example_keys_match_settings_deployment_whitelist`，因 `.env.example` 的 `ANALYSIS_STALE_SECONDS / ANALYSIS_MAX_AUTO_RETRIES` 未加入测试白名单；非本次引入。

## 影响范围
- 影响采集生命周期：否。
- 影响 `.env.example`：是（Nacos 段注释）。
- 影响 README / 部署文档：建议补充「启用 Nacos 配置中心」小节（按需）。
- 影响两份总文档：否（待 main 集成阶段统一同步）。
