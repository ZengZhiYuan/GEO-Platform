# Agent LLM 可恢复传输错误退避重试设计

- 日期：2026-08-10
- 状态：已评审确认（2026-08-10 用户确认设计后实施）
- 范围：`backend/app/geo_monitoring/agents/llm.py` 的 Agent LLM 传输重试

## 1. 背景

Run 12148 的两个 `assess_risk` 调用在 00:58:16 同时收到
`APIConnectionError: Connection error.`。当前 `_call_with_retries` 在捕获可恢复
错误后立即进入下一次尝试；实际两次请求都在 4--8ms 内结束，无法吸收短暂的连接重置
或边缘网络抖动。

本次仅提高 Agent LLM 分析调用的完成率。不会改变采集平台调用、业务状态机、失败审计表
结构或成功/失败的既有落库语义。

## 2. 目标与非目标

### 目标

- 对连接、超时、限流三类既有可恢复错误实行有限的指数退避和随机抖动。
- 默认总尝试次数从 2 提升到 3；`AGENT_LLM_MAX_ATTEMPTS` 仍表示总尝试次数。
- 保持 OpenAI SDK 的 `max_retries=0`，由应用层统一控制尝试次数、等待和错误分类。
- 在不记录 API Key、Authorization 或完整堆栈的前提下，记录每次重试的等待时长和
  底层异常类型，便于下次判断连接重置、代理、TLS 或 DNS 问题。

### 非目标

- 不重试 provider、解析、校验、认证或请求参数错误。
- 不默认关闭 keep-alive 或每次失败重建 HTTP 客户端；只有新增证据证明连接池复用失效时
  再单独评估。
- 不引入 circuit breaker、跨 Run 排队或新的外部服务。

## 3. 方案

### 3.1 重试节奏

失败后、下一次尝试前计算等待时间：

`min(base_seconds * 2^(attempt - 1), max_delay_seconds) + U(0, jitter_seconds)`

默认配置为：

| 配置 | 默认值 | 说明 |
| --- | ---: | --- |
| `AGENT_LLM_MAX_ATTEMPTS` | `3` | 总调用次数，包含首次调用 |
| `AGENT_LLM_RETRY_BASE_SECONDS` | `0.5` | 第一次重试前的基础等待 |
| `AGENT_LLM_RETRY_MAX_DELAY_SECONDS` | `2.0` | 单次等待上限（不含抖动） |
| `AGENT_LLM_RETRY_JITTER_SECONDS` | `0.25` | 每次附加的均匀随机抖动上限 |

在默认值下，第二、第三次尝试分别约在首次失败后 `0.50--0.75s` 与
`1.00--1.25s` 发起。并发平台不会在同一毫秒再次请求同一个端点。

### 3.2 错误分类与等待

- `timeout` 与 `network`：按上表退避重试。
- `rate_limited`：若 transport 能获得服务端 `Retry-After`，优先使用该值并加抖动；
  否则使用相同退避公式。
- `provider`、`parse`、`validation`：维持立即失败，不新增重试。
- 到达总尝试次数后，保持当前 `AgentLLMError` 分类、脱敏、失败审计与
  `partial_success` 降级语义。

### 3.3 可观测性

每次重试的 warning 日志增加：`next_delay_ms`、`exception_type` 和
`attempt`；最终失败日志仍不输出密钥、Authorization、渲染 prompt 或完整堆栈。
现有 `geo_llm_call_log.attempts` 继续记录实际总调用次数，无需迁移。

## 4. 测试与验收

- 红灯测试证明：网络错误不会在同一事件循环轮次内立即发起第二次调用；配置默认值为 3。
- 注入可控 sleep 与随机数，断言两次等待分别采用指数退避并且 jitter 在允许范围内。
- 验证 `timeout`、`network`、`rate_limited` 可重试；`provider` 不重试；最终失败的
  分类和 `attempts` 正确。
- 运行 Agent LLM 单测及受影响分析测试；配置变更同步 `.env.example` 与监测侧
  change-note。

## 5. 风险控制

单个立即失败请求最多额外等待约 2 秒，换取第三次建连机会。对于每次均耗尽 90 秒超时的
场景，总耗时仍可能因三次尝试而增加；但该行为由显式配置控制，且 Run 维持现有
`partial_success` 隔离语义。

本设计与现有未跟踪的“统一 LLM 失败审计日志”设计正交：前者只改善 Agent LLM 的重试
节奏，后者可在实施时复用本设计新增的 `exception_type` 和等待时长诊断字段。
