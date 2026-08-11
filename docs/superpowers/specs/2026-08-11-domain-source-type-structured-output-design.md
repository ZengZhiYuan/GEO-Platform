# 网站域名分类结构化输出加固：开发设计

**日期：** 2026-08-11
**状态：** 待评审
**范围：** `source_domain_classifier` 的模型调用、结构化解析、失败审计与测试；不改变分类语义、缓存规则或前端。

## 1. 背景与问题

一个月的监测运行中，网站域名分类偶发较高比例的结构化输出失败。典型首次响应是合法 JSON 数组：

```json
[
  {"domain": "gsb.qybk.cn", "source_type": "news_media"},
  {"domain": "foyochinatrip.com", "source_type": "ota_travel"}
]
```

但当前 `DomainSourceTypeLLMOutput` 要求根节点是对象，格式为 `{"items": [...]}`。首次响应因此触发 Pydantic 校验失败；客户端再发起 JSON 修复调用。修复响应如果为空或不是 JSON，最终日志会同时呈现首次响应与修复阶段的 `json decode error`，造成诊断歧义。

当前实现的主要缺口：

- 分类 Prompt 仅笼统要求“符合 JSON Schema”，未显式展示 `items` 根对象及禁止裸数组；
- 分类主调用仅传入 `enable_thinking=false`，没有启用供应商 JSON Mode；
- `_repair()` 没有继承原请求的结构化输出约束；
- `geo_llm_call_log.raw_response` 仅记录首次响应，无法区分初始校验错误与 repair 响应错误。

## 2. 目标与非目标

### 目标

1. 仅为 `source_domain_classifier` 启用可配置的 JSON Mode，降低非 JSON、空内容与 Markdown 包装造成的解析失败。
2. 明确模型输出必须是 `{"items": [...]}`，降低“合法 JSON、错误顶层类型”的概率。
3. 对该分类器的裸数组响应提供安全兼容：仅包裹为 `items` 后继续执行全部条目校验与域名 reconcile。
4. 主调用与 repair 调用使用相同的 JSON Mode 与 `enable_thinking=false` 约束。
5. 失败日志能区分初始输出、初始校验错误和 repair 输出，且继续执行脱敏与截断。

### 非目标

- 不将 JSON Mode 直接强制应用到推荐意图、洞察、品牌词等其他 Agent 任务。
- 不依赖未经当前供应商/模型验证的 `json_schema` 严格约束；首期采用已支持更广的 `json_object` 模式，保留 Pydantic 与 reconcile 作为权威校验。
- 不改变 `VALID_SOURCE_TYPES`、分类优先级、缓存版本或已完成监测的历史分类结果。
- 不在自动化测试中调用真实百炼模型或产生付费请求。

## 3. 备选方案与决策

| 方案 | 优点 | 缺点 | 结论 |
| --- | --- | --- | --- |
| 仅优化 Prompt | 改动最小 | 无法阻止空内容、代码块和提供商格式漂移 | 不采用 |
| 仅启用 JSON Mode | 可显著降低 JSON 解码错误 | 不能保证存在 `items`、枚举正确或域名完整 | 不单独采用 |
| JSON Mode + 明确输出契约 + Schema 兼容 + repair 继承 + 审计 | 多层防御、对现有业务语义影响最小、可定位后续失败 | 涉及调用层、迁移和测试 | **采用** |
| 供应商 `json_schema` 严格模式 | 理论上可约束字段层级 | 支持与约束力度因接口和模型而异，可能回退到普通 JSON Mode | 作为后续增强，不纳入首期依赖 |

## 4. 总体设计

```mermaid
flowchart TD
    A[未知域名批次] --> B[构建 source_domain_classifier 请求]
    B --> C{任务开关与供应商能力已启用}
    C -->|是| D[extra_body: enable_thinking=false + response_format=json_object]
    C -->|否| E[保持现有调用参数]
    D --> F[主 LLM 调用]
    E --> F
    F --> G[JSON 解析]
    G -->|根节点数组| H[仅分类器 Schema 包装为 items]
    G -->|对象| I[Pydantic 校验]
    H --> I
    I -->|通过| J[域名 reconcile 与回写]
    I -->|失败| K[携带相同结构化约束的 repair 调用]
    K --> L{repair 校验通过}
    L -->|是| J
    L -->|否| M[记录首次与 repair 阶段诊断后降级]
```

### 4.1 请求级 JSON Mode 开关

新增配置项 `AGENT_LLM_DOMAIN_CLASSIFIER_JSON_MODE_ENABLED`：

- 默认 `false`，避免将 `response_format` 意外发送至不兼容的第三方 OpenAI 兼容端点；
- 生产环境在确认当前百炼模型和接口支持后显式设为 `true`；
- 配置进入 `AgentLLMConfig`；`AgentLLMRequest` 增加 `enable_json_mode: bool = false`；
- 仅域名分类请求设置 `enable_json_mode=true`，其余调用维持默认值；
- 仅当“全局开关与请求开关”同时为真时，在实际供应商请求体顶层加入：

```json
{"response_format": {"type": "json_object"}}
```

`extra_body` 继续承担供应商扩展参数。域名分类的有效扩展参数为：

```json
{
  "enable_thinking": false,
  "response_format": {"type": "json_object"}
}
```

在 OpenAI 兼容传输层，该字段通过 SDK 的 `extra_body` 合并为供应商请求体顶层字段；在 `DashScopeGenerationTransport` 中显式提取并映射为 `Generation.call(response_format=...)`。不传该字段的现有调用参数和行为必须保持不变。

### 4.2 Prompt 输出契约

将 `classify_domain_source_types` 模板版本升至 `1.2.0`，在现有规则后追加唯一的输出格式定义：

```text
只输出一个 JSON 对象；根节点必须且只能包含 items，禁止直接输出数组：
{"items":[{"domain":"输入中的完整 hostname","source_type":"8 种 code 之一"}]}

items 中必须逐字覆盖每一个输入 domain，且每个 domain 恰好一次。
不得输出 Markdown、代码块、解释或 items 之外的根节点字段。
```

该变更只提升输出表示的确定性，不改变 8 种 `source_type` 的定义、优先级或对域名的现有约束。分类缓存的 `CLASSIFIER_VERSION` 不变，避免仅因格式加固而对已缓存域名触发重新分类。

### 4.3 主调用与 repair 约束继承

扩展 `AgentLLMClient` 的内部参数传递：

1. 主调用计算一份不可变的有效 `extra_body`；
2. 将该参数传给 `_parse_or_repair()`；
3. `_repair()` 调用 `_call_with_retries()` 时传入同一份有效 `extra_body`；
4. 不修改调用方给出的字典，避免跨调用共享状态。

这确保首次输出校验失败后，repair 同样处于 JSON Mode 和非思考模式。已有重试次数统计仍保持“主调用实际传输次数 + repair 实际传输次数”的口径。

### 4.4 分类器专属裸数组兼容

在 `DomainSourceTypeLLMOutput` 增加 Pydantic `model_validator(mode="before")`：

- 仅当解析后的顶层值为 Python `list` 时，将其转换为 `{"items": value}`；
- 对象输入不修改；
- 每个数组元素仍必须满足 `domain`、`source_type` 的 Pydantic 校验；
- 后续 `_ValidatedDomainSourceTypeLLMItem`、枚举检查、输入域名覆盖、冲突检测和 reconcile 完全不变。

该兼容只吸收语义完整的历史常见格式偏差，不吸收非法 JSON、非对象数组元素、错误枚举、遗漏、幻觉域名或冲突结果。这些情形仍走现有 repair / 降级流程。

### 4.5 失败审计改进

为 `geo_llm_call_log` 增加三个可空详情字段，并通过 Alembic 迁移升级：

| 字段 | 含义 |
| --- | --- |
| `initial_parse_error` | 首次响应的 JSON 解析或 Pydantic 校验错误 |
| `repair_raw_response` | repair 调用返回的原始文本；空字符串与未调用/无响应须可区分 |
| `repair_parse_error` | repair 响应最终未通过 JSON/Pydantic 校验时的错误 |

兼容规则：

- 现有 `raw_response` 语义不变，始终是首次响应；
- 现有 `error_message` 语义不变，仍是最终失败信息；
- 三个新增字段与现有 prompt/raw 字段使用同一“先整体脱敏、后截断”的策略；
- 日志列表接口仅新增布尔存在标记，不返回原始正文；详情接口在既有租户隔离条件下返回新字段；
- 数据保留与清理策略无需改变。

## 5. 数据流与接口边界

| 组件 | 变更职责 | 不变约束 |
| --- | --- | --- |
| `services/domain_source_types.py` | 对分类请求声明 `enable_json_mode=true` | 仍批处理、reconcile、失败域名降级为 `other` |
| `agents/llm.py` | 合成有效 `extra_body`，主/repair 同步传递 | 通用重试、脱敏和错误分类语义不变 |
| `DashScopeGenerationTransport` | 映射 `response_format` 至 DashScope SDK | `result_format="message"` 与超时映射不变 |
| `agents/prompts.py` | 明确 `items` 根对象并升级模板版本 | 8 类枚举和分类规则不变 |
| `agents/schemas.py` | 仅为域名分类 Schema 兼容根数组 | 仍以 Pydantic 为字段和类型校验边界 |
| `core/llm_failure_log.py` / 模型 / API | 持久化与受控展示 repair 诊断 | 脱敏、截断、幂等与租户隔离不变 |

## 6. 异常处理与降级

1. JSON Mode 开关关闭或未配置：保留当前行为，不能因配置缺失而阻断监测。
2. 供应商拒绝 `response_format`：按现有 provider 错误分类记录并降级；发布前必须通过配置开关的集成验证，生产环境不盲目打开。
3. 返回合法裸数组：本地包装后验证，不调用 repair。
4. 返回不合法 JSON、非法条目或对象结构不正确：先执行一次受同约束的 repair；repair 失败后按既有批次级降级为 `other`。
5. 日志写入失败：继续遵守“审计失败不能影响主业务”的现有原则。

## 7. 测试与验收

### 单元与组件测试

- `AgentLLMClient`：主调用与 repair 调用均收到相同的 `extra_body`，包括 `enable_thinking=false` 与 `response_format=json_object`；其他模板默认不收到该字段。
- `OpenAIChatTransport`：保留 SDK `extra_body` 透传测试。
- `DashScopeGenerationTransport`：mock `Generation.call`，断言收到 `response_format={"type":"json_object"}`；未启用时不传该参数。
- `DomainSourceTypeLLMOutput`：合法裸数组被包装；正常对象不变；数组中非法条目仍抛校验错误。
- 域名分类服务：Fake LLM 返回裸数组时成功完成分类、无 repair 调用、无技术降级；遗漏、重复冲突、未知枚举继续走现有 reconcile 行为。
- Prompt：断言渲染内容包含 `items` 根对象、禁止裸数组和 JSON 关键词，且模板版本为 `1.2.0`。

### 审计与迁移测试

- 迁移可在 SQLite 与 PostgreSQL 方言生成 SQL，新增字段均为可空。
- 首次 Pydantic 校验失败且 repair 返回非 JSON 时，日志准确保存首次 raw、首次校验错误、repair raw 和 repair 解析错误。
- repair 传输失败时，`repair_raw_response` 为 `NULL`，错误分类与 attempts 仍正确。
- 日志详情接口返回新增字段；列表接口不泄露原始内容；跨租户读取仍返回不存在。

### 发布验收

1. `AGENT_LLM_DOMAIN_CLASSIFIER_JSON_MODE_ENABLED=false` 时，全量相关测试与现有行为一致。
2. 开关开启时，所有上述测试通过；不会影响非域名分类 Agent 的供应商请求参数。
3. 在用户授权的非生产百炼环境，以当前模型完成一次最小真实 smoke，确认 `response_format` 可接受且返回对象 JSON；不得使用生产账号或付费监测任务作为测试。
4. 观察一个完整监测周期：`parse_failed` / `validation_failed` 计数、repair 比率、域名分类降级率均可从 `geo_llm_call_log` 与执行摘要对比发布前基线。

## 8. 影响文件（实施指引）

- `backend/app/core/config.py`、`.env.example`、`backend/tests/test_config.py`
- `backend/app/geo_monitoring/agents/llm.py`
- `backend/app/geo_monitoring/agents/prompts.py`
- `backend/app/geo_monitoring/agents/schemas.py`
- `backend/app/geo_monitoring/services/domain_source_types.py`
- `backend/app/core/llm_failure_log.py`、`backend/app/models/llm_call_log.py`
- `backend/alembic/versions/` 下新增“LLM repair 诊断字段”Alembic revision
- `backend/app/geo_monitoring/api/llm_call_logs.py` 及其响应 Schema
- `backend/tests/geo_monitoring/agents/test_llm.py`
- `backend/tests/geo_monitoring/agents/test_dashscope_transport.py`
- `backend/tests/geo_monitoring/test_domain_source_type_classifier.py`
- `backend/tests/geo_monitoring/test_llm_call_log.py`

## 9. 评审结论待确认

本设计推荐以任务级开关逐步启用 JSON Mode，并采用“供应商格式约束 + 精确 Prompt + 安全兼容 + 不变的业务校验 + 可审计失败信息”的分层方案。确认本设计后，再进入实现计划与 TDD 阶段。
