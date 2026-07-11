# Nacos 配置中心接入设计

## 背景与目标

`backend/app/core/config.py` 已定义全部 `NACOS_*` 字段，`nacos-sdk-python` 也已是依赖，但当前**没有任何代码真正从 Nacos 拉取配置**：`get_settings()` 只读 `.env`，`NACOS_*` 字段仅用于格式校验和一个返回 `True` 的占位就绪探针（`_NacosReadyProbe`）。

目标：让应用在 `NACOS_ENABLED=true` 时，从指定 Nacos 命名空间 / Group / Data Id 拉取 KEY=VALUE 形式的业务配置，作为应用运行配置的主源，并满足以下已确认诉求：

- 配置内容格式：`KEY=VALUE` / properties（与 `.env` 一致）。
- 优先级：**Nacos > 进程环境变量 > `.env`**（Nacos 为权威源）。
- 故障行为：`NACOS_ENABLED=true` 但连不上 Nacos 时 **fail-fast**，应用拒绝启动。

非目标：

- 不做配置热更新 / 长轮询监听（启动时一次性拉取即可）。
- 不改变 `NACOS_*` 字段的校验口径（`host:port` 地址格式、`NACOS_ENABLED` 必填地址等既有约束保留）。
- 不在功能分支直接修改 `docs/API接口文档.md` 与 `docs/原型功能_API映射整合精简版.md`。

## 关键约束（来自现有代码与测试）

- 现有 `backend/tests/test_config.py` 通过直接构造 `Settings(NACOS_ENABLED=True, NACOS_SERVER_ADDRESSES=...)` 测试**校验逻辑**；`backend/tests/conftest.py` 在测试进程启动时强制 `os.environ["NACOS_ENABLED"] = "false"`。
- 因此 Nacos 拉取**只能发生在 `get_settings()` 路径**，绝不能放进 `Settings()` 构造过程或 Pydantic settings source —— 否则校验测试会触发真实联网并失败。
- 地址校验器 `_validate_nacos_addresses` 要求 `host:port`，拒绝带 `://` 或 `/` 的 URL；`/nacos` context path 由 SDK 自动补齐。
- `NACOS_*` 连接参数属于 bootstrap 配置，本身不能从 Nacos 获取（循环依赖），必须来自进程环境变量或 `.env`。
- 安全：Nacos 用户名 / 密码 / namespace / 业务密钥只能写入已 gitignore 的本地 `.env`，不得进入代码或 `.env.example`。

## 方案比较与选择

1. **`get_settings()` bootstrap 注入（采用）**：`get_settings()` 读取 bootstrap 参数，启用时拉取 Nacos KEY=VALUE、解析后写入 `os.environ`（覆盖），再构造 `Settings()`。复用 Pydantic 已有的 env→字段解析（`APP_DEBUG`→`DEBUG` 等别名与类型自动正确）；优先级「Nacos > 进程环境变量 > `.env`」天然成立；`Settings(...)` 直接构造不联网，校验测试零改动。代价是启动时往 `os.environ` 写入一次来自 Nacos 的配置（含密钥），单后端进程可接受。
2. **自定义 Pydantic settings source**：新增 `NacosSettingsSource` 并置于最高优先级，由 `get_settings()` 预填缓存喂数据。不污染 `os.environ`，但需自行实现 env key → 字段映射（处理 `validation_alias`），复杂度与踩坑面更大。
3. **Nacos 值作为 `Settings(**kwargs)` 传入**：别名字段（`DEBUG`/`APP_DEBUG`）传参映射不可靠，风险高，不采用。

## 设计

### 新模块 `backend/app/core/nacos_config.py`

集中 Nacos 拉取与解析逻辑，便于独立测试，且与 `config.py` 的 Pydantic 定义解耦。

- `parse_properties_config(content: str) -> dict[str, str]`：纯函数解析 properties/`.env` 文本。
  - 逐行处理：跳过空行与 `#` 开头注释。
  - 支持可选 `export` 前缀，允许等号两侧空白（如 `KEY=VALUE` 两边带空格）。
  - 剥离值两侧成对的单引号或双引号；保留值内部空白与 `#`（仅行首 `#` 视为注释）。
  - 同名键后写覆盖先写。
- `read_nacos_bootstrap_params() -> dict[str, str | None]`：读取 bootstrap 参数。
  - 来源优先级：进程环境变量 > `dotenv_values(".env")` > `dotenv_values("../.env")`（与 Settings 的 `env_file=("../.env", ".env")` 后者优先一致；从工作区根启动时本工作区 `.env` 优先于上级仓库 `.env`）。
  - 返回 `NACOS_ENABLED / NACOS_SERVER_ADDRESSES / NACOS_NAMESPACE / NACOS_GROUP / NACOS_CONFIG_DATA_ID / NACOS_USERNAME / NACOS_PASSWORD / NACOS_ACCESS_TOKEN`。
- `fetch_nacos_config(*, client_factory=None) -> dict[str, str]`：执行拉取。
  - 从 `read_nacos_bootstrap_params()` 取参数；`NACOS_ENABLED` 非真值时直接返回 `{}`，不创建客户端、不联网。
  - 启用时校验必要 bootstrap 参数齐全（地址、Data Id；Group 缺省 `DEFAULT_GROUP`；namespace 可空），缺失则 `raise ValueError`（fail-fast）。
  - `client_factory` 缺省时 `import nacos` 并构造 `nacos.NacosClient(server_addresses, namespace, username=..., password=...)`，鉴权走 username/password（SDK 内部自动完成登录并管理 accessToken）；`client_factory` 可注入，供测试用 mock。
  - `NACOS_ACCESS_TOKEN` 字段在 `config.py` 中保留，但本次集成不使用、不强制（用户的 Nacos 开启了账号密码鉴权，username/password 已足够）；不在拉取逻辑中读取该字段，避免与 SDK 自管 token 冲突。
  - 调用 `client.get_config(data_id, group)` 取内容，交给 `parse_properties_config` 解析。
  - 任何连接、鉴权、空内容、解析失败均 `raise`（fail-fast，异常信息脱敏，不打印 token / 密码）。
  - `client_factory` 注入的 mock 不应触网；真实 client 不得在测试中创建。

### `backend/app/core/config.py` 改造

- 新增模块级可注入钩子 `_nacos_config_provider = fetch_nacos_config`（默认指向真实实现，测试可替换为 stub），避免 `get_settings()` 内部硬编码、便于单测。
- `get_settings()` 改为：
  1. 调 `read_nacos_bootstrap_params()` 判断 `NACOS_ENABLED` 是否为真值；
  2. 为真则调 `_nacos_config_provider()`（失败直接抛出 → 应用拒绝启动，fail-fast）；
  3. 将返回的键值以 `os.environ[key] = value` 覆盖写入（实现「Nacos > 进程环境变量」）；
  4. `return Settings()`（Pydantic env_settings 读 `os.environ`，dotenv 读 `.env`，天然得到「Nacos > 进程环境变量 > `.env`」）。
- `Settings(...)` 直接构造路径不变，校验与现有测试不受影响。
- `_truthy` 复用统一布尔解析（`true/1/yes/on`，大小写不敏感），与 Pydantic bool 口径一致。
- 日志：启动时输出脱敏摘要（启用、namespace、group、data_id、解析到的键数量），不输出任何值明文。

### 就绪探针真实化 `backend/app/main.py` / `readiness.py`

- 删除 `_NacosReadyProbe` 占位，改为通过 `nacos_config` 提供的真实 client 工厂对 Nacos 做一次轻量 `get_config` 探测（短超时，2~3s）。
- `check_nacos_ready` 在启用时反映真实连通性：成功返回 `{ok: True, enabled: True, target}`；失败返回 `{ok: False, ...}` 并把 `/ready` 整体状态置为 `not_ready`（与现有 `main.py` 异常分支一致）。
- 探测复用 bootstrap 参数；不引入新的连接配置。

### 配置文件

- `.env`（已 gitignore，写入真实值；以下为占位，真实地址/namespace/密码只进本地 `.env`）：
  - `NACOS_ENABLED=true`
  - `NACOS_SERVER_ADDRESSES=<nacos-host>:8848`
  - `NACOS_NAMESPACE=<namespace-id>`
  - `NACOS_GROUP=GEO_GROUP`
  - `NACOS_CONFIG_DATA_ID=<data-id>`
  - `NACOS_USERNAME=<nacos-username>`
  - `NACOS_PASSWORD=<nacos-password>`
- `.env.example`（提交，**只放占位、无任何真实密钥**）：
  - 补 `NACOS_NAMESPACE=` 行；
  - `NACOS_GROUP` 示例保持可读占位（如 `DEFAULT_GROUP`），`NACOS_CONFIG_DATA_ID` 示例保持 `geo-platform-backend`；
  - 增加注释说明：`NACOS_*` 为 bootstrap 连接参数；启用后业务配置由 Nacos Data Id 下发，本地 `.env` 仅作 bootstrap 与兜底。

### 安全

- 真实 Nacos 凭据、namespace、业务密钥只进 gitignore 的 `.env`，绝不写入代码、`.env.example`、测试 fixture 或文档示例。
- 日志与就绪探针输出均脱敏，不含 token / 密码 / 业务密钥明文。
- `nacos_config` 异常信息不得回显 password / token。

## 测试与验收

- 新建 `backend/tests/test_nacos_config.py`：
  - 纯函数测试 `parse_properties_config`：注释、空行、`export` 前缀、引号剥离、键内空白、同名覆盖、行内 `#` 保留。
  - `read_nacos_bootstrap_params` 优先级（进程环境变量 > `.env`）。
  - `fetch_nacos_config` 用注入的 mock client_factory 测：启用且成功返回解析字典；禁用返回 `{}` 且不创建 client；连接 / 鉴权 / 空内容 / 解析失败均 `raise`。
  - `get_settings()`（替换 `_nacos_config_provider` 为 stub）在启用时将 Nacos 值注入并体现到 `settings`（优先级高于进程环境变量与 `.env`）；禁用时不触发拉取。
  - 全程不触网、不创建真实 nacos 客户端。
- 现有 `backend/tests/test_config.py` 的 Nacos 校验用例（`NACOS_ENABLED=True` + 地址格式）保持直接构造 `Settings(...)`、不联网通过。
- 回归：`backend/.venv` 下运行 `pytest -q backend/tests/test_config.py backend/tests/test_nacos_config.py`，并按需跑 `backend/tests/geo_monitoring` 与 `conftest` 涉及 `get_settings` 的用例，确认 `NACOS_ENABLED=false` 下无联网、无回归。
- 验收清单：
  1. `NACOS_ENABLED=false`（默认 / 测试）行为与现状完全一致。
  2. `NACOS_ENABLED=true` 且 Nacos 可达时，`settings` 以 Nacos 下发值为准，优先级高于进程环境变量与 `.env`。
  3. `NACOS_ENABLED=true` 且 Nacos 不可达 / 鉴权失败时，`get_settings()` 抛错，应用拒绝启动（fail-fast）。
  4. `/ready` 在启用 Nacos 时反映真实连通性。
  5. 代码与 `.env.example` 不含真实凭据；`.env` 仍被 gitignore 忽略。

## 文档与分支规范

- 功能分支提交变更片段 `docs/change-notes/Oxx-nacos-config-center.md`（Task 编号以生产整改计划实际指派为准），说明 bootstrap / 应用配置分层、新增/复用配置项、优先级、fail-fast 与就绪探针口径。
- 按影响范围同步 `.env.example`、README 配置 / 部署章节；不直接修改两份总文档。
- 不自动提交、不自动合并、不自动创建 PR，除非用户明确要求。
