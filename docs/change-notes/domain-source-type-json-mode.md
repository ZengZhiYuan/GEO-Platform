# 信源域名分类 Agent LLM JSON Mode 与 repair 诊断增强

## 背景与范围

`source_domain_classifier` 的 Agent LLM 调用当前依赖自然语言约束输出 JSON，偶尔出现 Markdown 代码块、裸数组等解析失败，随后走 repair 重试仍可能失败。本变更：

- 为 `source_domain_classifier` 增加可选的 JSON Mode（供应商 `response_format={"type": "json_object"}`），通过双重开关控制，默认关闭；
- repair 调用与主调用携带同一份有效 `extra_body`（含 JSON Mode），保证同一模型/同一格式约束下修复；
- 失败审计新增「首次解析错误、repair 原文、repair 解析错误」三列，便于区分主调用解析失败与 repair 阶段的真实原因；
- 兼容历史上合法的裸数组响应：根数组自动包装为 `items` 后继续既有条目校验。

不影响：`CLASSIFIER_VERSION`（保持 `domain-source-type-v1.1.0`）、8 类 `source_type` 枚举、分类优先级（项目/品牌官网规则 > 缓存 > 可信 provider 类型 > 确定性规则 > Agent LLM）、缓存规则、reconcile 与降级语义、Agent 执行摘要字段、`raw_response` 语义（始终表示主调用首次响应）。

## 配置

新增环境变量（默认关闭，开关名与取值精确匹配，拼写或取值不符即视为关闭）：

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `AGENT_LLM_DOMAIN_CLASSIFIER_JSON_MODE_ENABLED` | `false` | 域名分类 JSON Mode 全局开关。与请求级 `enable_json_mode` 同时为真，才对 `source_domain_classifier` 发送 `response_format={"type": "json_object"}`；其余 Agent 调用不受影响。 |

- 已在 `.env.example` 补充注释：先在非生产 DashScope 环境验证当前模型支持后再开启。
- `runtime_summary` 的 `agent_llm` 块新增 `domain_classifier_json_mode_enabled` 布尔值，便于确认运行时开关状态。

## 请求行为

- `AgentLLMRequest` 新增 `enable_json_mode: bool = False`；仅 `source_domain_classifier` 的分类请求声明 `enable_json_mode=True`（`extra_body` 仍为 `{"enable_thinking": False}`）。分析、洞察、风险、评估标签等其他 Agent 调用不受影响。
- 有效 `extra_body` 为不可变计算：`_effective_extra_body` 复制请求原始 `extra_body` 后按双开关条件追加 `response_format`，不修改调用方字典；主调用与 repair 调用共用同一份，保证修复在相同格式约束下进行。
- OpenAI 兼容 transport：`response_format` 经 SDK `extra_body` 原样透传（SDK 自动转成顶层参数）。
- DashScope 原生 transport：`extra_body.response_format` 映射为顶层 `Generation.call(response_format=...)` 参数；未开启时行为不变。
- 域名分类 prompt `classify_domain_source_types` 版本 `1.1.0` → `1.2.0`：新增要求「只输出一个 JSON 对象，根节点必须且只能包含 `items`，禁止直接输出数组」。为兼容历史上合法的裸数组响应，Schema 校验器把根数组自动包装为 `{"items": [...]}` 后继续既有条目校验；根对象结构不变。
- repair 语义不变：仅解析失败触发、最多一次；`repair_attempted`、`attempts` 口径不变。

## 审计与 API 契约

`geo_llm_call_log` 新增三列（均可空，TEXT）：

| 列 | 语义 |
| --- | --- |
| `initial_parse_error` | 主调用首次响应的解析/校验错误 |
| `repair_raw_response` | repair 调用得到的响应原文 |
| `repair_parse_error` | repair 响应的解析/校验错误 |

- 空字符串与 NULL 可区分：未调用 repair 或 repair 传输层失败（无响应）时为 NULL；repair 返回空字符串时存空字符串。
- 仅最终失败时写入；脱敏必须先于截断（截断边界落在密钥内部时不留明文片段）；`repair_raw_response` 与 `raw_response` 一样经 `_sanitize_then_truncate` 处理。
- 列表/摘要接口新增三个布尔标记，不带正文：

| 字段 | 说明 |
| --- | --- |
| `has_initial_parse_error` | `initial_parse_error` 是否有值（非 NULL；空字符串也算有值） |
| `has_repair_raw_response` | `repair_raw_response` 是否有值（非 NULL；空字符串也算有值） |
| `has_repair_parse_error` | `repair_parse_error` 是否有值（非 NULL；空字符串也算有值） |

- 详情接口（`GET /api/geo-monitoring/llm-call-logs/{call_id}`）返回三个字段正文 `initial_parse_error` / `repair_raw_response` / `repair_parse_error`，并移除对应 `has_*` 标记；租户隔离与 40400 语义不变。
- Run 兼容入口（`/runs/{run_id}/llm-call-logs`）同样只返回摘要标记，不带正文。

## 迁移与回滚

- 新迁移 `geo_monitoring_0040`，`down_revision = "geo_monitoring_0039"`：仅向 `geo_llm_call_log` 增加三列 nullable TEXT 列；无回填、无索引、无外键、无数据转换。
- 升级：`alembic upgrade head`（应用侧迁移，不触碰报告目录）。
- 回滚：`alembic downgrade geo_monitoring_0039` 仅删除三列；已写入的诊断数据随之丢失，`raw_response` 等既有字段不受影响。

## 测试

- `backend/tests/test_config.py`：新开关默认关闭、显式开启与 runtime_summary 布尔值、`.env.example` 同步断言。
- `backend/tests/geo_monitoring/agents/test_llm.py`：配置默认值、`build_agent_llm_config` 读取开关、双开关 4 组合与主/repair 共用同一份有效 `extra_body`（含不修改调用方字典断言）、普通请求主/repair 均不带 `extra_body`、repair 传输失败时 `repair_raw_response` / `repair_parse_error` 为 NULL、repair 输出仍非法时三诊断字段逐条可区分（`error_message == repair_parse_error`）、validation failure 场景 `initial_parse_error` 含 `validation`。
- `backend/tests/geo_monitoring/agents/test_dashscope_transport.py`：`response_format` 映射为顶层参数；未开启时不出现该参数。
- `backend/tests/geo_monitoring/agents/test_prompts.py`：prompt 版本与「根节点必须且只能包含 items」要求断言。
- `backend/tests/geo_monitoring/test_domain_source_type_classifier.py`：裸数组响应自动包装分类（不触发 repair）、分类请求声明 `enable_json_mode=True` 且 `extra_body` 不变、去重单批调用等回归。
- `backend/tests/geo_monitoring/test_llm_call_log.py`：三诊断字段 NULL/空字符串区分、脱敏先于截断、列表仅标记不返回正文、详情返回正文并移除标记、租户隔离与 40400。
- `backend/tests/geo_monitoring` 全量回归通过；`alembic heads` 为 `geo_monitoring_0040`，`upgrade head --sql`（PostgreSQL dialect）仅渲染三条 `ALTER TABLE geo_llm_call_log ADD COLUMN ... TEXT`。

## 生命周期部署影响

- 无新增依赖；两个 transport 均走既有配置（base URL / key / model / timeout / 重试）。
- 默认关闭，存量部署不感知；开启后仅影响 `source_domain_classifier` 的请求体与 prompt 版本（`1.2.0`），不改变分类优先级、缓存与降级语义。
- 受控 smoke 顺序（全部为人工操作，不自动执行）：
  1. 保持开关关闭（默认值）跑一遍本变更的专项自动化测试与监测域回归，确认默认行为无任何变化（双开关 4 组合用例即覆盖此场景）。
  2. 取得非生产环境授权后，仅使用非生产凭证与非生产端点（DashScope 或 OpenAI 兼容），严禁生产凭证与 `*.test` 之外的付费调用。
  3. 先在非生产环境单次调用确认当前模型支持 `response_format` 且 JSON 输出正常，再开启全局开关。
  4. 开启后先验证非分类请求不受影响：跑一次含分析/洞察/风险评估的监测 Run，确认这些 Agent 调用未携带 `response_format`、行为与开启前一致。
  5. 跑一个含未知域名的监测 Run，观察 `geo_agent_execution.agent_code=source_domain_classifier` 摘要（分类数 / 降级数 / LLM 调用次数）与 `geo_llm_call_log` 新增记录的 `initial_parse_error` / `repair_raw_response` / `repair_parse_error` 分布：无新增降级、无异常 repair 失败率后再按生产变更流程逐步放量。
- README 的 Alembic head 与迁移链由部署文档在集成阶段同步；本变更不直接修改 `docs/API接口文档.md` 与 `docs/原型功能_API映射整合精简版.md`。
