# 品牌知识模板五视角重定义 SPEC

## 1. 背景与目标

当前固定知识模板为 13 个叶子项、5 个展示分组（基本信息 / 品牌定位 / 产品 / 服务 / 企业实力），整份 Markdown 协议为 `# 分组` + `## 知识项标题`。

产品要求将品牌知识结构改为 **5 个平行内容单元**（无下级叶子）：

1. 品牌视角  
2. 销售视角  
3. 好评素材  
4. 官方宣传物料  
5. 红线事件  

并采用 **仅一级 `#` 标题** 作为内容块边界。

关联事实源：

- 模板常量：`backend/app/geo_generate/knowledge_template.py`
- Markdown 纯函数：`backend/app/geo_generate/services/knowledge_md.py`
- 读写与 AI 归纳：`backend/app/geo_generate/services/knowledge.py`、`backend/app/geo_generate/services/prompts.py`
- 契约：`../2026-08-05-品牌知识库API设计/SPEC.md` §8；`docs/geo-generate/API接口文档.md` §5

## 2. 术语

- **内容单元**：模板中的一项，对应一条 `geo_brand_kb_item`（`kb_key` + `title`）。本次 5 个单元即全部知识项，无「分组下再挂叶子」的语义。
- **`kb_key`**：稳定内部键，不随展示文案改名；存于 `geo_brand_kb_item.kb_key`。
- **`title`**：用户可见标题，与 Markdown `# ` 后文案精确一致，用于解析回映射。

为减少模型改动，仍复用 `KnowledgeTemplateLeaf` 数据结构；`group_key` / `group_title` 与该项 `kb_key` / `title` 对齐，**渲染与解析不再使用分组层**。

## 3. 固定模板清单（完整表）

单一事实来源：代码常量 `KNOWLEDGE_TEMPLATE`。完整表如下（实施后须与代码、测试断言完全一致）：

| sort_order | title | kb_key | group_key | group_title |
| --- | --- | --- | --- | --- |
| 10 | 品牌视角 | `brand.perspective` | `brand.perspective` | 品牌视角 |
| 20 | 销售视角 | `brand.sales` | `brand.sales` | 销售视角 |
| 30 | 好评素材 | `brand.reviews` | `brand.reviews` | 好评素材 |
| 40 | 官方宣传物料 | `brand.official_materials` | `brand.official_materials` | 官方宣传物料 |
| 50 | 红线事件 | `brand.redlines` | `brand.redlines` | 红线事件 |

约束：

- API 不接受客户端自定义 `kb_key`。
- 首次查询仍走 `ensure_template_items`：只插入缺失 `kb_key`，不覆盖已有项，**不删除**库中旧键行。

## 4. Markdown 契约（破坏性变更）

### 4.1 渲染

按模板 `sort_order ASC, kb_key ASC` 输出：

```markdown
# 品牌视角

（当前正文，可为空）

# 销售视角

（当前正文，可为空）
…
```

规则：

- 每个内容单元输出一行 `# {title}`，空行后接正文（无正文则只保留标题占位）。
- **不再输出** `##` 知识项标题，也不再单独输出「分组标题层」。
- 整份 md 末尾保留单个换行（与现实现一致：`strip() + "\n"`）。

### 4.2 解析

按行扫描：

- 以 `# `（一级标题，且不是 `##` 前缀误匹配）切开内容块；标题文案 = `# ` 之后 strip 的结果。
- 标题必须与模板 `title` 精确一致才映射到 `kb_key`。
- `#` 之后直至下一一级标题的行属于当前块正文。
- 以 `##` / `###` 等开头的行视为**正文内容**，不切块（便于正文内保留二级标题）。
- 同一标题重复出现时，正文按空行规则拼接（行为对齐现有 `parse_knowledge_markdown` 对重复 `##` 的处理意图）。

PUT / AI 归纳既有语义不变：

| 情况 | 行为 |
| --- | --- |
| 缺块 | 保留原内容；人工 PUT 的 `warnings` 记 `missing_block` |
| 多余块（标题不匹配模板） | 忽略；`warnings` 记 `unknown_block` |
| 空正文 | 清空该项为 `empty` |
| AI 归纳输出缺任一模板标题 | 视为 LLM 不可解析失败（既有 `_parse_complete_ai_knowledge_md`） |

### 4.3 已知限制（更新）

正文中不得出现与任一模板 `title` 完全相同的 `# 标题` 行，否则会被切块。前端编辑需避免该写法。

## 5. 初始化与存量数据

- **无数据迁移、无清理脚本**。开发/联调环境接受旧 13 键残留；需要干净状态时清库或重建。
- 已初始化过旧模板的品牌：再次 GET 会幂等补齐新 5 键；旧键行仍留在表中，但 **GET/PUT/AI 只读写新模板键集合**，旧键不参与渲染与保存。
- 生产若存在旧数据且需收敛，不在本主题范围（须另开主题做清理或迁移）。

## 6. AI 归纳影响

- 输入仍为「当前模板渲染的整份 md + 勾选素材解析全文」。
- 系统提示词继续要求「严格按给定模板中的固定标题结构」；模板变为仅 `#` 五段后，LLM 必须输出同结构。
- `prompts.py` 用户提示词里用于分隔「当前品牌知识 / 素材全文」的 `##` 是提示词自身章节，**不是**品牌知识模板层级，可保留；无需为本次改成别的层级，但须在提示中明确：品牌知识正文本身使用一级 `#` 五个固定标题。

## 7. 接口与数据模型影响

- 路径与响应外壳不变：`GET/PUT .../knowledge-items`，`data` 仍为整份 Markdown 字符串（PUT 另有 `KnowledgeSaveResult`）。
- 无新表、无 migration。
- `KnowledgeTemplateLeaf` 字段保留；语义见 §2。
- 错误码不变。

## 8. 文档影响（本主题交付时同步）

- `docs/geo-generate/API接口文档.md` §5：模板项数、示例 md、解析规则改为一级 `#`。
- `docs/geo-generate/品牌知识库/2026-08-05-品牌知识库API设计/SPEC.md` §8：同步 Markdown 与模板说明（指向本主题为现行模板真源）。
- `docs/geo-generate/FEATURE_CHANGES.md`：记录模板与 md 协议变更。
- 需求/库设中「13 叶子 / `##` 协议」的过时表述：本主题实施时局部修订或加注「已被本主题取代」，避免双真源。

## 9. 明确不做

- 不做旧 `kb_key` 删除、归档或内容迁移。
- 不拍扁 `KnowledgeTemplateLeaf`（不删除 `group_*` 字段）——留给后续可选清理。
- 不改前端仓库（若前端按旧 `##` 拼装，需联调方自行适配新 md）。
- 不改素材 / 图片 / 链接 / 竞品 / 向量化链路。

## 10. 验收标准

- `KNOWLEDGE_TEMPLATE` 长度 5，键集合与 §3 表完全一致（含顺序）。
- 首次 GET 幂等插入 5 项；重复 GET 不增行。
- GET 渲染仅含五个 `#` 标题，无 `##` 模板标题行。
- PUT 按 `#` 标题解析；完整五段可保存；缺块/未知块 warnings 行为符合 §4.2。
- AI 归纳 Fake LLM 返回五段 `#` md 时可全量覆盖写版本。
- 相关单测（`test_knowledge_md` / `test_knowledge_api` / `test_ai_summary_api` 等硬编码旧键者）全部改为新模板并通过。
- 文档 §8 所列入口已与现行模板一致。
