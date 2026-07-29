# 品牌情感提取改用 contains_brand 冻结快照

- 分支：`dev-feat/zzy-update_sentiment_logic`
- Alembic：无（不新增列、约束、索引或 migration）
- 本 change-note 记录功能分支契约增量；**不**直接修改 `docs/API接口文档.md` 与 `docs/原型功能_API映射整合精简版.md`

## 背景

品牌情感提取原先在分析阶段按当前目标品牌/启用别名对 Prompt 文本做简化子串匹配，与配置层 `geo_prompt.contains_brand` 及 Run 创建时冻结的 `QueryTask.request_json.contains_brand` 口径不一致，且会随后续别名变更漂移历史 Run 的提取范围。

## 计算边界变化

### 配置层：`geo_prompt.contains_brand`

- 仍是 Prompt 品牌导向分类的唯一配置事实来源。
- 通过共享 `match_brand_text` 计算（目标品牌标准名 + 启用未删除别名；`exact` / `contains` / `context`）。
- 新增可复用 helper：
  - `compute_prompt_contains_brand(db, *, project_id, prompt_text) -> bool`
  - `refresh_project_prompt_contains_brand(db, *, project_id) -> int`（不自行 commit）
- Prompt 创建/更新、监测设置生成 Prompt 收口到上述共享语义。
- 目标品牌创建、更新名称/类型/状态、删除，以及目标别名创建/更新/启用禁用/删除时，刷新该项目未删除 Prompt。
- 目标品牌仅 `description` / `official_domain` 等非匹配语义字段变更时不刷新。
- 监测设置批量生成 Prompt 时复用一次加载的目标/别名匹配上下文，避免循环内重复查询。
- 竞品及其别名变更不刷新。
- 无活动目标品牌（`brand_type=target` 且 `status=active`）时，项目 Prompt 的 `contains_brand` 全部为 `false`。
- **不回写**历史 QueryTask 快照。

### Run 事实层：`QueryTask.request_json.contains_brand`

- Run 创建时已由 `geo_prompt.contains_brand` 写入；本次不改写入路径。
- 品牌情感提取**只**读取分析图已装入的 `item["contains_brand"]` 严格 `bool`：
  - `is not True` → 不调用情感 LLM；写 `BrandSentimentExtraction(status="skipped")`；`matched_alias=null`；`error_message="query_task_contains_brand_false"`；清空该 answer+brand 旧短语。
  - 不得 `bool(...)` 宽松转换，不得回退 `Prompt.contains_brand`，不得回退文本匹配。
- 缺失 / 非 object / 非严格 bool 快照仍由 `read_contains_brand_snapshot` 在分析入口抛错（需历史修复）。
- 删除 `match_prompt_brand`；LLM 变量与 PromptTemplate 移除 `matched_alias`，保留 `brand_name`、`aliases`、`prompt_type`、`platform_code`、`prompt_text`、`answer_text`。
- `matched_alias` 列保留兼容历史；新记录写 `null`，不推断命中别名。
- 不回填历史 extraction / phrase / QueryTask 快照。

### 读模型隔离

- `get_brand_sentiment_trend`、`list_brand_sentiment_phrases`、`list_brand_sentiment_phrase_answers` 解析当前活动目标品牌，并对 Extraction / Phrase 查询追加 `brand_id == current_target_brand.id`。
- 无活动目标品牌时返回原有结构的空 `items` + `data_scope`，不查询所有品牌。
- API 路径、请求参数、响应字段不变。

## 接口与文档影响

- 三个品牌情感读接口路径与 envelope 不变；仅内部过滤口径增加目标 `brand_id`。
- 生命周期、README、部署、前端、报告导出：无影响。
- 总 API / 原型映射文档：本分支不修改；集成阶段按本 change-note 同步。

## 测试

命令：

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring\test_prompts.py backend\tests\geo_monitoring\test_brands.py backend\tests\geo_monitoring\test_brand_sentiment_analysis.py
```

覆盖要点：

- 目标别名新增/禁用/删除、目标品牌名称/状态/创建/删除刷新 `Prompt.contains_brand`；竞品及竞品别名不刷新。
- 快照 `false` 即使 Prompt 文本含品牌也跳过并写 `query_task_contains_brand_false`。
- 快照 `true` 后禁用别名仍进入情感 LLM。
- 缺失快照分析入口失败且无文本回退。
- 同项目同 Run 人工写入的竞品 extraction/phrase 不进入 trend / phrases / answers。
- 保留每日最新 Run、正负向分母、LLM 失败隔离、无短语成功、无效证据、重跑清理等回归。

## 不做范围

- 不新增 `geo_brand_sentiment_extraction` 字段、migration、约束或索引。
- 不回填历史 Run / extraction / phrase。
- 不改前端、报告、部署说明与两份总文档。
