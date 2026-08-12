# 作品链接直连流式状态检查

## 变更摘要

- 作品链接检查新增显式直连模式，无受控代理时可通过 `WORK_TRACKING_LINK_CHECK_DIRECT_ENABLED=true` 启用。
- 受控代理仍优先于直连模式；使用代理时继续要求声明 SSRF、DNS rebinding 与硬墙钟超时能力。
- 检查请求改为流式 `GET`，只读取 HTTP 状态码和重定向所需的 `Location` 响应头，随后关闭响应；应用层正文读取为 0 字节。
- 初始 URL 和每次重定向只允许 HTTP(S)，并在发出下一跳前拒绝用户凭证、IP 字面量、内部域名、非 `80/443` 端口及超出上限的跳转。
- 创建或导入作品只向既有 Dramatiq `work_tracking` 队列投递检查任务，不在 API 请求线程访问目标网站。

## 接口与状态口径影响

接口路径、请求字段、响应字段和错误码均不变化。

链接状态表示 HTTP 层存在性：

- `2xx`、`401`、`403`、`405`、`429`：存在，写入 `normal`。
- `404`、`410`：明确不存在，沿用既有连续失败规则写入 `invalid`。
- 其他 HTTP 状态或请求异常：无法确认，沿用既有连续失败规则保持原状态或转为 `unknown`。

检查器不读取正文，因此不识别软 404、登录页、验证码页、SPA 空壳或内容替换；这些页面可能仍被判定为存在。

## 配置与部署影响

新增：

```text
WORK_TRACKING_LINK_CHECK_DIRECT_ENABLED=false
```

移除：

```text
WORK_TRACKING_LINK_CHECK_MAX_RESPONSE_BYTES
```

生产开启链接检查时必须选择一种传输方式：

1. 配置 `WORK_TRACKING_LINK_CHECK_PROXY_URL`，并将两个代理能力确认开关设为 `true`；或
2. 不配置代理，并显式设置 `WORK_TRACKING_LINK_CHECK_DIRECT_ENABLED=true`。

两者同时配置时使用代理。两者均未配置时生产启动失败；运行时直接调用检查器也会失败关闭，不发起网络请求。代理能力声明缺失或传输方式未配置时，Actor 记录 `configuration_error` 并输出明确的部署配置日志；该类错误不累计普通网络失败次数，也不把既有正常作品降级为失效。

Scheduler、`work_tracking` 队列、Worker 并发、任务租约、复查周期和扫描批次均保持不变。

## 数据库与历史数据影响

- 无数据库结构变化，不新增 Alembic migration。
- 不清空或回填已有 `canonical_url`、`source_name`、`published_at`、`published_at_source` 和 URL 别名。
- 检查器不再从网页正文发现新的 canonical URL、站点名称或发布时间；同站重定向 URL 仍可作为 redirect 别名保存。
- 引用事实、引用次数、报告和导出口径不变。

## 安全边界

直连模式由部署方显式选择，不提供 SSRF、DNS rebinding、内网探测、云元数据或不可续期硬墙钟隔离保证。仍保留 URL 基础校验、逐跳校验、普通 httpx 超时、总 deadline 检查、最大跳转次数和并发限制。

HTTP 客户端固定禁用环境继承（`trust_env=false`），不会静默使用进程环境中的代理或 `.netrc` 凭证。初始 URL 和每个重定向目标都先规范化、校验，再以同一个规范化值发起请求和记录跳转别名，避免校验解析与请求解析对象不一致。

“正文体积限制”定义为应用代码消费正文 0 字节；操作系统或 HTTP 库可能在关闭响应前缓冲少量数据，不承诺网络层零正文入站。

## 测试与验证

- TDD 配置 Red：新增显式直连与 `.env.example` 对齐测试后为 `4 failed, 6 passed`，失败均由直连字段/校验尚未实现及旧响应体大小配置仍存在导致；最小实现后为 `10 passed`。
- TDD 检查器 Red：直连、零正文、危险跳转、代理硬超时和历史元数据保留新增测试为 `11 failed`；实现后相关测试 `11 passed`。补齐状态矩阵、代理优先、跳转上限和真实 fetch 告警覆盖后，完整检查器专项为 `40 passed`。
- 异步与日志 Red/Green：直连模式一次性警告测试先因 helper 不存在失败；实现后与 API 只入队不抓取测试合计 `2 passed`。
- HTTP 存在性、明确不存在、无法确认、异步、直连、危险跳转和总时限组合：`20 passed`。
- 审核改善 Red/Green：环境代理隔离与初始 URL 规范化测试先为 `2 failed`，最小修复后为 `2 passed`；重定向规范化测试先为 `1 failed`，修复后相关三项合计 `3 passed`。
- 配置诊断 Red/Green：新增配置错误不降级作品状态的回归测试先因缺少专用异常失败；引入 `WorkLinkConfigurationError` 和 `configuration_error` 审计码后通过。
- 审核改善后的新鲜组合回归：`backend\.venv\Scripts\python.exe -m pytest -q backend\tests\test_config.py backend\tests\geo_monitoring\test_work_link_checker.py backend\tests\geo_monitoring\test_work_citation_tracking_api.py backend\tests\worker\test_run_citation_tracking_actor.py backend\tests\scheduler\test_schedule_jobs.py --basetemp .pytest-tmp\work-link-review-final`，结果 `253 passed, 0 failed`。
- 问题清单逐项修复后的后端全量回归：`3027 passed, 262 skipped, 0 failed`。此前唯一失败 `backend/tests/worker/test_collection_actor.py::test_cancelled_run_skips_external_api` 已按 Run-first 屏障契约完成 Red-Green 修复。
- `python -m compileall`、相关 Python 文件 Ruff 检查、零正文/退役符号扫描和 `git diff --check` 均通过。
- 仓库无 `.codegraph/`，按规则跳过索引同步，未主动初始化。

## 回滚

关闭 `WORK_TRACKING_LINK_CHECK_DIRECT_ENABLED` 或 `WORK_TRACKING_LINK_CHECK_ENABLED` 并重启 API、Scheduler 和 `work_tracking` Worker。无需数据库 downgrade，也不删除已保存状态或历史元数据。
