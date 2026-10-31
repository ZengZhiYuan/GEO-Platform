# 报告 LLM 信源指向校验与有界修正

日期：2026-10-08
分支：`dev-fix/zzy-fix_report_LLM_source_reference_validation`
关联：[平台允许列表与定向修正](competitive-periodic-v2-platform-allowlist-retry.md)、
[同问题字段去重收敛](report-source-optimization-intra-issue-deduplication.md)

## 根因

报告 detail 提示词只明确要求 `problem` 点名信源，业务校验却同时要求
`problem` 与 `how_to_optimize` 各自包含完整 `source_key` 或登记的 `source_name`。
模型在优化方式中使用「该平台」等泛指时，JSON / Pydantic 结构校验成功，
仍会被业务校验拒绝。原有一次定向修正仅覆盖平台错误，信源指向失败直接中断报告。

`report_llm_result_json` 保存的是规划与已校验的成功项；失败项不会追加进
`issues`。因此「8 项规划、1 项成功、status=in_progress」不能用第一项内容
解释后续项的错误，需查看失败调用证据。

## 行为变化

1. 单信源提示词 `report_source_optimization_issue` 升级至 `2.2.0`，明确要求
   `problem` 与 `how_to_optimize` 各自逐字包含当前完整 `source_key`，不得只在
   一个字段点名或使用泛指替代。校验仍兼容登记的 `source_name`，已有合法结果可复用。
2. 新增信源指向修正：首次 `problem` 或 `how_to_optimize` 未点名信源时，用同一
   事实包、规划、已使用文案及允许平台列表再生成完整五项内容。指令仅携带字段名和
   硬约束，不拼接域名到输出、不替换信源、不复述失败原文。
3. 信源与平台错误共用每个问题至多一次修正机会。两个错误交替出现时，也只有
   「首次生成 + 一次修正」，不会叠加成第三次调用。修正后仍执行全部质量校验。
   无监测平台、候选集合外信源或其它质量错误不新增修正调用。
4. 最终 detail 业务校验失败复用 `geo_llm_call_log`：`failure_stage=parse`、
   `error_category=validation`、`error_code=report_issue_validation_failed`。
   记录当前调用的报告、项目、租户、哈希化请求 ID、模型、版本、提示词及实际参与
   校验的结构化建议正文（存于 `raw_response`，避免 JSON repair 前的原文掩盖原因）。
   既有 sink 继续对正文先脱敏后按配置截断；不把正文带入普通报告响应或业务错误。
5. 成功客户端结果未提供实际传输次数或结构化 repair 的元数据；本类业务校验审计
   `attempts=0` 表示该计数不可得，`repair_attempted=false` 不用于判断是否做过业务
   定向修正。是否定向修正可由请求 ID 的 `source-retry` / `platform-retry` 后缀判定。
   审计开关关闭或写入异常不遮蔽原始报告错误。
6. 每次 detail 的失败上下文 `request_id` 与实际请求一致；定向修正使用独立
   `call_id`。已成功项保留，重试仅补缺失项，全部完成后才置 `status=complete`。

## 审计精度限制（P2，后续改进）

- `rendered_prompt` 由报告调用变量重建，累计已使用文案超过客户端输入上限时，
  可能包含模型实际收到的截断内容之后的部分；它是业务输入证据，不应作为精确的
  模型请求回放。参与业务校验的结构化输出、当前信源、请求和报告关联仍可定位。
- 上述 `attempts=0` 与 `repair_attempted=false` 是成功客户端结果未提供元数据时的
  记录限制，不能解释为没有进行传输或没有结构化 repair。需要精确统计时，后续应由
  客户端成功结果提供实际传输次数、repair 状态及实际渲染输入；本次不扩展客户端契约。

## 契约与原型影响

- API 入参、响应结构、错误摘要、检查点 schema `2.0` 及数据库结构不变，无迁移。
- 失败审计 API 可查询新增的报告业务校验失败记录，继续使用既有租户隔离和正文详情边界。
- 第 1/2 章确定性指标、候选信源生成与第 3 章展示结构不变；无前端或原型覆盖变化。
- 历史 schema `1.0` 与 `status=complete` 的 `2.0` 结果仍只读复用；未完成项可应用新修正逻辑。

## 生命周期、README、配置与部署影响

- README 已同步逐信源生成、修正边界、检查点恢复与失败审计说明。
- 无新配置、队列或外部服务，不修改采集运行生命周期；业务语义修正与
  `REPORT_SOURCE_OPTIMIZATION_LLM_MAX_ATTEMPTS` 的传输层重试分开。
- 漏写信源的每个问题可能额外调用一次 LLM；与既有平台修正共用调用预算。
- 发布需更新报告 worker 使用的代码；失败报告在新 worker 上重试时复用已保存检查点。
- 本变更改善指向错误的恢复能力，不保证任意不合规模型输出都能交付报告；最终失败仍不渲染/上传缺项产物。

## 验证

- RED：新增信源修正/提示词测试在旧实现上出现 10 项预期失败；检查点与失败审计
  测试出现 2 项预期失败（未修正直接抛错、失败记录缺失）。
- GREEN：信源优化、提示词和报告存储三个模块合计 88 项通过。
- 覆盖两个字段漏写信源、修正成功/失败、平台与信源错误共享预算、修正后的其它
  质量校验、登记信源名称兼容、审计关闭/故障、SQLite 失败记录落库、检查点恢复
  仅补第二项与客户端关闭。
- 周期报告 API、LLM 客户端和失败审计回归：103 项通过，覆盖修正成功后上传完整
  报告、双次失败不上传、报告级重试仅补缺失项及既有客户端/审计契约。
- 独立只读审核未发现 P0/P1；两项 P2 审计精度限制已记录在上文。
- `git diff --check`、改动文件 UTF-8、新增文档内部引用及 CodeGraph 同步检查通过。
- 命令（工作目录 `backend`）：

  ```powershell
  .\.venv\Scripts\python.exe -m pytest -q tests/geo_monitoring/reports/test_report_source_optimization.py tests/geo_monitoring/agents/test_prompts.py tests/geo_monitoring/reports/test_storage.py --basetemp ..\.pytest-tmp-report-reference-green
  .\.venv\Scripts\python.exe -m pytest -q tests/geo_monitoring/reports/test_competitive_periodic_api.py tests/geo_monitoring/agents/test_llm.py tests/geo_monitoring/test_llm_call_log.py --basetemp ..\.pytest-tmp-report-reference-regression
  ```

Windows 沙箱中的 asyncio 本地 socket 初始化会阻塞；本次测试在沙箱外用
`backend/.venv/Scripts/python.exe` 执行，依然仅使用 SQLite、mock HTTP 与 fake LLM，
没有连接真实采集平台或发起付费 LLM 调用。
