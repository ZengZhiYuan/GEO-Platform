# 品牌知识库任务类型重定义 Spec

## 1. 文档目标

将 `geo_brand_kb_task.task_type` 从「品牌侧别名」纠正为「任务种类」。品牌侧别只通过 `brand_id → geo_brand.brand_type` 表达，不再用 `task_type` 冒充。

## 2. 背景与问题

当前物理枚举：

```text
task_type ∈ {target_kb, competitor_kb}
```

语义上这是品牌类型（目标品牌知识库 / 竞品知识库），不是任务在做什么。真正的业务事件已在 `trigger_type`。二者叠床架屋，且与 `brand_type` 重复。

## 3. 范围

### 3.1 包含

- 重定义 `task_type` 四值枚举与 `trigger_type → task_type` 确定性映射。
- 修订需求规格、数据库设计、API SPEC / 子 PLAN、实体层文档中相关表述。
- 修订 ORM CHECK、Alembic migration（本地未推送分支可直接改文件）、仓储测试夹具。
- 提供创建任务时的映射与品牌类型校验约定（供后续 API / 执行器复用）。
- 更新 `FEATURE_CHANGES.md`。

### 3.2 不包含

- 不恢复或新做任务执行态互斥索引（已暂缓）。
- 不删除 `manual_edited` / `kb_manual`（人工版本归属仍保留）。
- 不实现 HTTP API、worker、向量服务调用。
- 不改表名、不改 `trigger_type` 枚举集合。
- 不做数据迁移脚本（功能分支尚未对外发布生产数据；空库或重建即可）。

## 4. 决策

### 4.1 新 `task_type` 枚举（物理名 = API 名）

| `task_type` | 含义 | 允许的 `trigger_type` | 执行路径 | 要求的 `brand_type` |
| --- | --- | --- | --- | --- |
| `material_vectorize` | 素材解析全文向量化 | `material_parsed` | `pending → vectorizing → success/failed` | `target` |
| `kb_rebuild` | 整套 AI 知识重构 | `ai_summarize`、`material_deleted` | `pending → rebuilding → success/failed` | `target` |
| `kb_manual` | 人工版本归属与审计 | `manual_edited` | `pending → success` | `target` |
| `competitor_vectorize` | 竞品有效信息向量化 | `competitor_created`、`competitor_updated`、`competitor_deleted` | `pending → vectorizing → success/failed` | `competitor` |

列类型保持 `VARCHAR(20)`（`competitor_vectorize` 长度为 20）。

### 4.2 确定性推导

创建任务时：

1. 调用方提供合法 `trigger_type`（及业务输入）。
2. 服务按上表推导 `task_type`，**禁止**调用方传入与映射冲突的 `task_type`。
3. 校验 `brand_id` 对应品牌的 `brand_type` 与上表一致；不一致按资源不可用返回 `40400`（与 [`品牌知识库API设计/SPEC.md`](../2026-08-05-品牌知识库API设计/SPEC.md) §14 对齐，不复用监测侧 `42200`）。

### 4.3 需求文档命名

- 废弃逻辑名 `target_knowledge` / `competitor_knowledge` 作为 `task_type`。
- 需求、库设、API 统一使用上表四值。
- 表级概念名仍可称 `brand_knowledge_task`（物理表 `geo_brand_kb_task`）。

### 4.4 并发

第一版仍不做执行态互斥。相同输入非终态去重、输入变化失败规则、人工编辑乐观锁保持不变。去重键继续包含 `task_type`（新枚举值）+ `trigger_type` + `input_hash` 等既有维度。

### 4.5 索引

保留普通索引 `ix_geo_brand_kb_task_scope_status (project_id, brand_id, task_type, status)`，语义变为「按品牌 + 任务种类 + 状态」查询，不再表示品牌侧互斥。

## 5. 验收

- CHECK 约束仅允许四值；测试夹具不再写入 `target_kb` / `competitor_kb`。
- 文档中作为 `task_type` 出现的 `target_kb` / `competitor_kb` / `target_knowledge` / `competitor_knowledge` 已清除或改义（表名 `geo_competitor_kb`、字段 `competitor_kb_id` 除外）。
- `backend/tests/geo_generate` 全部通过。
- `FEATURE_CHANGES.md` 已记录。

## 6. 非目标提醒

`geo_competitor_kb` 是竞品信息表名，与任务类型 `competitor_vectorize` 无关，不得改名。
