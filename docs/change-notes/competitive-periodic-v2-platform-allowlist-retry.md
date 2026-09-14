# competitive_periodic_v2 第 3 章平台字段允许列表与一次定向修正

日期：2026-09-14
分支：dev-feat/zzy-add_historical_citation_data_for_all_articles_in_the_weekly_report
关联：[分项建议与业务文案清理](competitive-periodic-v2-itemized-advice-quality.md)（本变更修订其第 5、6 条）、
[竞争周期报告 LLM 信源优化分析](competitive-periodic-v2-report-llm-source-optimization.md)

## 根因

生成 `competitive_periodic_v2` 周报时出现「报告 LLM 输出校验失败（expected_platforms
引用报告监测平台外平台）」，报告 failed，`report_llm_result_json` 停在
`status=in_progress`、`issues` 为空（首个信源 detail 未通过校验）。

1. `validate_report_source_optimization_issue()` 只接受
   `chapter1_metrics.platform_snapshots[].platform_code` 的非空严格子集。
2. detail 提示词只说「预期上升平台：只从全局事实 platform_snapshots 中该信源最可能
   提升的平台」，没有要求逐字返回 `platform_code`。
3. 事实包同时包含 `platform_code` 与 `platform_name`，LLM 可能返回
   `DeepSeek移动端` / `豆包移动端` / `deepseek` / `doubao` 等名称或简称。真实平台
   code 形如 `molizhishu_doubao_mobile`、`molizhishu_deepseek_mobile`，与名称无字面
   包含关系，模型无法从事实包推断出正确写法。
4. 结构化 repair 只处理 JSON / Pydantic 结构错误；平台子集校验发生在结构解析成功
   之后，不进入 repair 流程。
5. `REPORT_SOURCE_OPTIMIZATION_LLM_MAX_ATTEMPTS` 覆盖网络、超时与限流，不解决业务语义错误。

## 行为变化

1. **detail 请求显式携带允许平台 code 列表**：新增请求变量
   `allowed_platform_codes_json`（`chapter1_metrics.platform_snapshots[].platform_code`
   去重后按字典序排序）与 `platform_retry_instruction`（首次生成为空字符串）。
2. **提示词 `report_source_optimization_issue` 由 `2.0.0` 升级到 `2.1.0`**（行为变化，
   按规则提升版本）：`expected_platforms` 必须非空，只能逐字复制允许列表中的
   `platform_code`；不得返回 `platform_name`、中文平台名称、简称、别名或自行简化的
   code；不得输出允许列表之外的任何平台；「预期上升平台」标签指向同一允许列表。
3. **平台子集失败追加一次有界定向修正**：detail 输出通过 Pydantic 但
   `expected_platforms` 不满足子集时，用同一提示词、同一允许列表、同一事实包重发一次
   请求，仅追加脱敏错误类别（`platform_outside_allowlist`）与「只能逐字使用允许列表
   code」的指令；修正请求使用独立 `request_id` 后缀与独立 `call_id`（失败审计幂等）。
4. **严格性与失败语义不变**：不接受混合数组，不删除非法项、不替换平台、不放宽为交集、
   不把中文平台名称写入结果；第二次仍不合法时 fail-closed 抛出既有脱敏校验错误，报告
   进入 `failed`，不渲染、不上传缺项 PDF。

## 重试边界

- 单个 detail 的 LLM 调用次数上界为 2：首次 + 至多一次平台定向修正；不进入循环、不
  随失败次数增长。
- 修正失败不触发再修正；`REPORT_SOURCE_OPTIMIZATION_LLM_MAX_ATTEMPTS` 仍只作用于单次
  调用的传输层重试（网络 / 超时 / 限流），两者不叠加。
- 事实包没有监测平台（允许列表为空）时不可修正，直接 fail-closed，不发起修正调用。

## 断点续跑（不变）

- 已校验成功的 `issues` 不重复调用；失败的 issue 不写入 `report_llm_result_json.issues`；
- 报告重试时从第一个未完成 issue 继续，不重跑 planner；
- 平台定向修正发生在单问题调用内部，不改变检查点结构与 `1 + N` 的 detail 调用模型。

## 兼容性

- 不改 API、数据库结构、迁移、配置项、前端与页面覆盖；监测侧总 API 文档与原型映射
  总文档本次不修改。
- 第 1、2 章确定性指标、报告数据范围、候选信源生成、HTML/PDF 渲染与 OSS 流程不变。
- 历史 Schema `1.0` 结果与已完成（`status=complete`）的 `2.0` 检查点仍只读复用，不重调 LLM。
- 事实包 Schema 仍为 `2.0`；`expected_platforms` 的落库格式不变（仍是允许列表内的
  `platform_code` 字符串数组）。
- 未采用「中文平台名称 → 平台 code」的隐式转换：名称与 code 非唯一对应时会产生歧义，
  因此只在提示词与修正请求中显式给出允许列表，并保留最终严格子集校验。

## 验证

实际执行（全部通过，2026-09-14）：

```text
backend/.venv/Scripts/python.exe -m pytest -q backend/tests/geo_monitoring/reports/test_report_source_optimization.py   # 49 passed
backend/.venv/Scripts/python.exe -m pytest -q backend/tests/geo_monitoring/reports/test_storage.py                        # 16 passed
backend/.venv/Scripts/python.exe -m pytest -q backend/tests/geo_monitoring/reports/test_competitive_periodic_api.py      # 27 passed
backend/.venv/Scripts/python.exe -m pytest -q backend/tests/geo_monitoring                                               # 2647 passed, 259 skipped
git diff --check                                                                                                          # 无输出
```

新增/调整用例覆盖：请求变量携带精确允许 code（长码
`molizhishu_doubao_mobile` / `molizhishu_deepseek_mobile`）；LLM 直接返回完整 code 通过；
返回 `DeepSeek移动端` / `deepseek` / `doubao` / `molizhishu-deepseek-mobile` 时各触发一次
修正并成功；合法 code + 非法平台混合数组不通过；两次非法时抛出脱敏错误（消息不含平台
名称、域名与 LLM 原文）、失败 issue 不落检查点、不上传 PDF、调用次数有界；检查点已有前序
issue 时只重试缺失 issue（planner 不重跑）；原有 JSON/Pydantic repair、网络重试、planner
调用次数与完整报告生成用例保持通过。

## 生命周期 / 部署影响

- 无新外部服务、无队列或 worker 变化；`worker-report` 仍同步等待带超时的 Agent LLM 调用。
- 平台字段不合规的报告会增加一次 detail 调用（每份报告额外调用次数 ≤ 问题数），
  失败报告的总耗时上界相应提高，但单问题调用次数有界、无无限重试风险。
- 监控项不变：LLM 调用耗时、失败类型、报告 `failed` 比例与同一输入哈希的重试次数；
  日志只记录报告 ID、模型名、schema 版本、耗时与脱敏错误。
