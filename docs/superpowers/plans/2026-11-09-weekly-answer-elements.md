# 工作说明回答元素提示 Implementation Plan

> 本次按用户要求在当前工作树直接实施，逐项执行 Red-Green；不创建或提交分支。

**Goal:** 在目录下「工作说明」中自动加入回答元素线索，特别是百度地图引用、POI/地点信息表述，并结合可比上期区分新观察与延续出现。

**Architecture:** 复用既有 Observation 证据读取和冻结周期/Prompt/平台范围，从完整回答文本及有效引用标记提取保守线索；批量读取本期和紧邻上期，按平台、同问题覆盖和基准可比性比较。结果进入现有 facts → LLM → sections → 分点总结，不新增表、接口或模型调用。

**Tech Stack:** SQLAlchemy、Python 文本规则、现有受控 Agent LLM、pytest。

**Spec:** 以下规格即本次增量要求。

## 规格与约束

- 截图的工作说明包含指标和回答内容线索；新增提示需基于项目实际数据，不复制截图中的投放事实或平台机制推测。
- 百度地图来源引用、百度地图 POI/地点信息表述、POI/地点卡片表述分别记录；普通地图链接不升级为 POI 卡片，截图地址不作为视觉识别结果。
- 复用既有有效、非品牌导向、分析合格的监测回答范围；文本匹配在完整回答上进行，输出只保留受限短摘，不漏掉正文后部的 POI 线索。
- 存在可比紧邻上期且本期相关问题在上期有成功回答时，才标记「本期新观察，上期未检出（仅限本次监测范围）」；没有上期、不可比或问题覆盖不足时只说明本期出现，不能称为平台首次引入。
- 支持路线、距离、票务等已有标签对应的明确文本线索，保留否定语境，不将“未出现/没有”等写成已出现。
- 工作说明始终包含程序生成的线索提示，LLM 读取同一线索与短摘做解释；无依据不得声称 POI 出现或新增，不推断检索机制、因果或上线。
- 不回填/修改旧快照；重试复用已物化事实，fresh 才读取新增数据。旧 sections 缺少该字段仍可渲染。
- 不读取生成域，不调用外部地图、真实模型、OCR 或截图识别；不改变当前目录下的文字布局。

## Review Focus

- 后部文本、有效百度地图引用、域名伪装、非引用链接及否定表述。
- 旧元素不标新增；无上期/不可比/问题覆盖不足不标新增。
- 低变动或未入第 5 章代表组的平台也可检测，防止漏掉新元素。
- 证据短摘不携带私有链接或原始回答，LLM 不可凭空添加 POI。
- 旧快照、无 LLM 预览、降级输出与已有统计回归。

## Task 1: 元素事实

**Files:** `backend/app/geo_monitoring/reports/weekly_answer_elements.py`（纯文本线索与两期集合比较）、`weekly_operations_facts.py`（复用数据库查询）、`backend/tests/geo_monitoring/reports/test_weekly_answer_elements.py`、`test_weekly_operations_facts.py`。

- [x] 添加后部 POI/引用/否定、两期存在性、无上期/不可比/覆盖不足和项目隔离测试，先验证失败。
- [x] 最小扩展 `_observation_samples` 的可复用查询和元素元数据；按冻结范围构建 `chapter4.answer_elements`，批量查询避免逐回答查询。
- [x] 运行 facts 专项，确认数值和选组口径保持。

## Task 2: 归纳与工作说明

**Files:** `reports/weekly_operations_narrative.py`、`agents/prompts.py`、`backend/tests/geo_monitoring/reports/test_weekly_operations_narrative.py`、`test_weekly_operations_report.py`。

- [x] 添加事实包传递、元素提示进入工作说明、无证据 POI/错误新增拒绝及旧快照兼容测试，先验证失败。
- [x] 为模型传递受限元素事实和不可信短摘；工作说明从同一事实生成出现/新增提示，Prompt 引导解释内容关联而非平台机制。
- [x] 验证 Worker、预览、降级及旧 sections 的兼容。

## Task 3: 文档与验收

- [x] 更新 README 和监测 change-note 的当前行为说明，不改总 API 文档。
- [x] 运行周报及受影响报告/Agent 回归，做只读审查、UTF-8/引用/diff 检查；无 .codegraph/，跳过同步。

## 验证结果（2026-11-09）

- 自动检测及实际事实接入的 13 项缺失行为先失败，再实现通过；归纳/工作说明/证据约束的 7 项先失败再通过。
- 审查的常见否定误判、正文升级引用和出现断言缺证据共 5 个复现先失败后修复；地图新引用与旧文字提及独立判定也补充 Red-Green。
- 报告模块及 Agent Prompt/LLM 回归：828 passed，1 skipped，2 条依赖弃用警告。
- 最后地图引用判定修复后，全部直接受影响的周报/元素/Prompt/LLM 专项：149 passed。
- 独立只读审查的 2 项 P1、1 项 P2 全部关闭；无剩余已知 findings。
- 最终工作说明 HTML 验证后部 POI 证据进入总结，且同一 LLM 请求收到元素元数据和受限短摘；不调用真实模型、地图、OSS 或 OCR。
- UTF-8、文档引用及 git diff --check 通过。无 .codegraph/，跳过同步。
- 未提交、推送或部署；旧报告需更新 API/worker-report 后 fresh 再生。
