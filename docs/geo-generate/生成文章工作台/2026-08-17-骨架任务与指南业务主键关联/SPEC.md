# 骨架任务与指南业务主键关联 SPEC

## 1. 背景

当前 `geo_skeleton_task` 与 `geo_skeleton_article_guide` 没有单列关联键，业务代码依赖
`run_id + normalized_domain + article_type_code` 推断 combo task 与 guide 的对应关系。

该三列组合适合表达“同一 run 内同一信源、同一文章类型只能存在一个 combo task”的业务唯一性，但不适合同时承担跨表实体关联：

1. 三列受域名归一化和文章类型规则影响，不是稳定的单一身份。
2. 无法直接表达“一个 combo task 最多产生一个 guide”。
3. task 顶层列、`input_snapshot` 和 guide 重复保存运行归属、信源和文章类型字段，存在多份事实。
4. combo Worker 当前从 `input_snapshot` 而不是 task 顶层列重建任务身份，理论上可产生 task 列与 guide 列不一致的数据。

## 2. 目标

1. 使用 `geo_skeleton_task.id` 作为 task 与 guide 之间的单列业务关联键。
2. 数据库不建立 `ForeignKey`，不建立 ORM `relationship`，通过非空、唯一约束、服务层校验和一致性测试维护逻辑关系。
3. 删除 task、guide 及 task `input_snapshot` 中可通过业务关联稳定获取的重复字段。
4. 保留有明确查询、快照、审计或运行状态判断价值的非规范化字段。
5. 保持对外 API 语义、骨架生成业务结果和文章生成消费行为不变。

## 3. 非目标

1. 不引入数据库外键。
2. 不新增 UUID、ULID 或其他 task 业务编号；现有 `geo_skeleton_task.id` 即为关联键。
3. 不为历史孤儿 guide 伪造 task：能按业务键匹配到未删除 combo task 的历史 guide 由迁移回填，无法匹配的孤儿行 fail-fast 交人工处理，不批量删除、不构造假 task。
4. 不在本主题中引入 task-URL 关联表，不将 `llm_input_url_ids` 从 JSON 改为关联表。
5. 不改变 classification/combo 的 LLM、抓取、Top K 选择和上下文预算算法。
6. 不新增对外 API。

## 4. 核心决策

### D1. task.id 是 guide 的唯一业务关联键

`geo_skeleton_article_guide` 新增：

```text
skeleton_task_id BIGINT NOT NULL
UNIQUE (skeleton_task_id)
```

逻辑关系：

```text
geo_skeleton_article_guide.skeleton_task_id
    -> geo_skeleton_task.id
```

不建立数据库外键。

### D2. 三列组合只保留为 task 幂等约束

`geo_skeleton_task` 保留：

```text
UNIQUE (run_id, normalized_domain)
WHERE kind = 'classification' AND is_deleted = false

UNIQUE (run_id, normalized_domain, article_type_code)
WHERE kind = 'combo' AND is_deleted = false
```

不再使用这些列与 guide 做直接跨表关联。

### D3. run 是项目归属的单一事实源

task 通过 `run_id` 逻辑关联 run，`project_id` 通过 `analysis_run.project_id` 获取。task 删除重复的 `project_id` 列及其索引。

`tenant_id` 仍保留在 task 和 guide 上，因为它属于 `BaseModel` 的统一多租户审计字段。写入时必须从 run 传递，不得由 snapshot 或请求参数自由填充。

### D4. task 顶层列是任务身份和展示快照的单一事实源

task 顶层保留：

```text
run_id
kind
normalized_domain
article_type_code
site_name
article_type_name
```

Worker 必须从这些列读取任务身份，不得再从 `input_snapshot` 读取同名字段。

### D5. guide 只保存产出和产出统计

guide 不再保存 run、project、domain、site 和 article type 等 task 身份字段。查询时通过 `skeleton_task_id` 显式 JOIN task。

### D6. run 计数保留为可修复的物化聚合

`source_count`、`url_*`、`combo_*` 继续用于运行状态判断、接口展示和 reconciliation。它们不是独立事实源，必须能从 task、guide 和 URL classification 重算。

## 5. 数据模型

### 5.1 `geo_skeleton_analysis_run`

本主题不删除字段。保留：

```text
project_id
status
window_start
window_end
top_n
params
source_count
url_total
url_classified
url_classification_failed
combo_total
combo_succeeded
combo_skipped
combo_failed
error_summary
started_at
completed_at
BaseModel 审计字段
```

### 5.2 `geo_skeleton_task`

保留：

```text
id
run_id
kind
normalized_domain
article_type_code
site_name
article_type_name
input_snapshot
status
attempt_count
dispatch_attempt_count
dispatched_at
next_dispatch_at
lease_expires_at
error_summary
started_at
completed_at
BaseModel 审计字段
```

删除：

```text
project_id
ix_geo_skeleton_task_tenant_project
```

保留索引：

```text
uq_geo_skeleton_task_classification_domain
uq_geo_skeleton_task_combo_domain_type
ix_geo_skeleton_task_run_kind_status
ix_geo_skeleton_task_dispatch_due
ix_geo_skeleton_task_lease_due
```

### 5.3 `geo_skeleton_task.input_snapshot`

classification task 和 combo task 统一仅保存 URL 输入：

```json
{
  "urls": [
    {
      "url": "https://example.com/a",
      "normalized_url": "https://example.com/a",
      "title": "标题",
      "citation_count": 3,
      "ai_platform_counts": {"deepseek": 2},
      "quoted_texts": ["引用片段"]
    }
  ]
}
```

删除 JSON 根级字段：

```text
normalized_domain
site_name
article_type_code
article_type_name
citation_count
```

根级 `citation_count` 当前不参与分类 Prompt、combo 选择、抓取或合成，不再持久化。URL 级 `citation_count` 仍是 Top K 选择和统计的有效输入，必须保留。

### 5.4 `geo_skeleton_article_guide`

新增：

```text
skeleton_task_id BIGINT NOT NULL
UNIQUE (skeleton_task_id)
```

保留：

```text
id
skeleton_task_id
status
skip_reason
url_count
citation_count
ai_platform_counts
fetch_total
fetch_succeeded
fetch_method_counts
guide_markdown
guide_json
llm_input_url_ids
model_name
prompt_version
BaseModel 审计字段
```

删除：

```text
run_id
project_id
normalized_domain
site_name
article_type_code
article_type_name
fetch_attempted
fetch_skipped
uq_geo_skeleton_article_guide_run_domain_type
ix_geo_skeleton_article_guide_project_domain_type
```

字段口径：

- `url_count`：该 combo task 的全部 URL 数。
- `fetch_total`：经 Top K 选择并实际尝试抓取的 URL 数。
- `fetch_succeeded`：抓取成功数。
- 抓取失败数在需要时按 `fetch_total - fetch_succeeded` 计算，不单独持久化。
- `citation_count`、`ai_platform_counts`：保留为产出快照，供发布候选排序使用。
- `status`、`skip_reason`：表示业务产出结果，与 task 执行状态不同。
- `model_name`、`prompt_version`：表示实际产出版本，不从 run params 推导。

## 6. 数据流

### 6.1 Stage A 创建 classification task

1. 根据 `run_id` 加载未删除的 run。
2. task `tenant_id` 从 run 复制。
3. task 顶层写入 `normalized_domain` 和 `site_name`。
4. `input_snapshot` 仅写入 `urls`。
5. task 不再写入 `project_id`。

### 6.2 classification task 执行

Worker 根据 `task_id` 加载 task，再根据 `task.run_id` 加载 run。分类输入由以下两部分组装：

```text
task.normalized_domain + task.site_name + task.input_snapshot.urls
```

执行前必须校验：

- task 存在且未软删除；
- task `kind = classification`；
- run 存在且未软删除；
- run 处于允许执行的状态；
- task 与 run 的 `tenant_id` 一致；
- `input_snapshot.urls` 结构合法。

### 6.3 创建 combo task

combo task 字段来源：

```text
run_id                <- classification_task.run_id
tenant_id             <- classification_task.tenant_id
normalized_domain     <- classification_task.normalized_domain
site_name             <- classification_task.site_name
article_type_code     <- URL 分类结果
article_type_name     <- 文章类型名称快照
input_snapshot.urls   <- 当前文章类型的 URL 子集
```

### 6.4 combo task 执行与 guide 写入

combo Worker 根据 task 顶层列和 `input_snapshot.urls` 构造执行输入。业务结果在同一个短事务中按以下顺序写入：

1. 使用 task id、`status=running`、`attempt_count` 做 fencing CAS，并在同一条条件更新中将 task 写入对应终态。
2. CAS 失败则回滚，不写 guide 或 run 计数。
3. CAS 成功后写 guide，`skeleton_task_id = task.id`。
4. 原子更新 run 计数。
5. 尝试 finalize run。
6. 提交事务。

业务跳过保持现有语义：

```text
task.status = succeeded
guide.status = skipped
guide.skip_reason = <受控业务原因>
```

基础设施错误或 lease 耗尽：

```text
task.status = failed
不创建 guide
```

## 7. 查询设计

### 7.1 显式 JOIN

不建立 ORM `relationship`。仓储使用显式 JOIN：

```sql
SELECT guide, task
FROM geo_skeleton_article_guide AS guide
JOIN geo_skeleton_task AS task
  ON task.id = guide.skeleton_task_id
WHERE task.run_id = :run_id
  AND task.kind = 'combo'
  AND task.is_deleted = false
  AND guide.is_deleted = false;
```

### 7.2 仓储投影

仓储定义显式只读投影，例如 `SkeletonGuideRecord`，统一向 service 提供：

```text
guide
task_id
run_id
normalized_domain
site_name
article_type_code
article_type_name
```

禁止在发布候选、文章生成上下文等不同 service 中分别重写 JOIN 和字段组装逻辑。

### 7.3 查询口径

- 发布候选：domain/type/name 从 task 投影读取，引用和 AI 平台统计从 guide 读取。
- 文章生成上下文：信源和文章类型从 task 投影读取，骨架内容从 guide 读取。
- 当前可用 guide：先按 project 确定最新可用 run，再按 task 的 `run_id + normalized_domain + article_type_code` 定位唯一 task，最后使用 `task.id = guide.skeleton_task_id` 获取 guide。

## 8. 无外键条件下的一致性

### 8.1 写入校验

写 guide 前必须确认：

1. task 存在且未软删除。
2. task `kind = combo`。
3. task 对应的 run 存在且处于允许状态。
4. task 与 run `tenant_id` 一致。
5. 当前 attempt 通过 fencing。
6. task 不存在其他未删除 guide；数据库唯一约束同时作为并发保护。
7. guide `tenant_id` 使用 task/run 的同一租户快照，不得从其他输入填充。

### 8.2 读取校验

业务查询必须同时过滤 task 和 guide 的 `is_deleted = false`，并限定 task `kind = combo`。

### 8.3 reconciliation 检查

reconciliation 必须能检测：

- guide 指向不存在或已软删除的 task；
- guide 指向非 combo task；
- task 指向不存在或已软删除的 run；
- task 与 run 租户不一致；
- guide 与 task 租户不一致；
- succeeded combo task 没有 guide；
- failed combo task 却存在 guide。

发现关联异常时，记录结构化错误并阻止错误 run 被判定为成功；不基于 domain/type 自动猜测或修复关联。

run 计数重算口径：

- `combo_total`：run 下未删除 combo task 数。
- `combo_failed`：run 下 `status=failed` 的 combo task 数。
- `combo_succeeded`：通过 task 关联的 `guide.status=succeeded` 数。
- `combo_skipped`：通过 task 关联的 `guide.status=skipped` 数。

## 9. 迁移策略

迁移不批量删除历史 guide 数据；对非空 guide 表按业务键回填，孤儿行 fail-fast。

### 9.1 回填与前置检查

在收紧 `skeleton_task_id NOT NULL` 前，迁移以可空列先落地 `skeleton_task_id`，再在 online 模式检查并回填：

- 表为空：跳过回填，继续 DDL 变更。
- 表非空且每行都能按 `(run_id, normalized_domain, article_type_code)` 匹配到未删除 combo task：回填 `skeleton_task_id = task.id` 后继续。该组合受任务表 `uq_geo_skeleton_task_combo_domain_type` 唯一约束保护，至多匹配一个 task。
- 表非空但存在无法匹配的孤儿行：立即 fail-fast，按 run_id 分布提示运维人工处理；不回填孤儿、不删除、不伪造 task。
- Alembic offline `--sql` 模式只输出 DDL，不读取检查结果、不输出回填数据迁移。

如发布环境存在无法匹配任何 combo task 的孤儿 guide 且要求清理，必须作为独立破坏性数据操作获得明确确认，不属于本迁移的默认行为。

### 9.2 DDL 变更

1. 删除 `geo_skeleton_article_guide` 原项目/domain/type 索引和三列唯一约束。
2. 增加 `skeleton_task_id BIGINT NOT NULL`。
3. 增加 `UNIQUE(skeleton_task_id)`。
4. 删除 guide 的重复身份、归属和可推导抓取计数列。
5. 删除 task 的 `project_id` 及 `ix_geo_skeleton_task_tenant_project`。
6. 不建立任何外键。

### 9.3 回滚

downgrade 可恢复被删除列和索引的结构，但无法恢复已不再写入的重复字段值。downgrade 恢复列时使用 nullable 或安全默认值，不伪造 domain/type/project 业务数据。发布回滚仍以应用回滚为主，不默认 downgrade 生产数据库。

## 10. 对外契约影响

- 不新增或删除对外 API。
- 发布候选接口响应结构不变。
- 文章生成上下文和 Prompt 语义不变。
- 内部仓储返回类型从单一 guide ORM 行调整为 guide + task 显式投影。
- 实施完成时必须更新 `docs/geo-generate/FEATURE_CHANGES.md`；本 SPEC/PLAN 阶段不将未实施行为写入功能变更记录。

## 11. 测试要求

### 11.1 模型与迁移

- guide `skeleton_task_id` 非空且唯一。
- 不存在外键。
- task 不再存在 `project_id`。
- guide 不再存在已列出的重复列。
- 原 task 部分唯一索引仍然有效。
- online 迁移对可回填历史 guide 按业务键回填，孤儿行 fail-fast。
- Alembic offline SQL 可生成，且不包含回填数据迁移。

### 11.2 task 快照

- classification task snapshot 只包含 `urls`。
- combo task snapshot 只包含 `urls`。
- Worker 使用 task 顶层列构造 domain/site/type。
- snapshot 即使存在历史同名根级字段，Worker 也必须忽略它们。

### 11.3 guide 写入

- succeeded combo task 写入唯一 guide，关联值等于 task id。
- skipped combo 写入 `guide.status=skipped`，task 仍为 succeeded。
- failed combo 不写 guide。
- 迟到 attempt 不得写 guide。
- 重复 task id 写 guide 被唯一约束拒绝。

### 11.4 查询与下游

- 发布候选排序与字段语义不变。
- 最新 run 范围内按 domain/type 能定位唯一 task 及 guide。
- 文章生成上下文使用 task 投影的信源和文章类型字段。
- 查询同时排除软删除 task 和 guide。
- 仓储使用显式 JOIN，不产生 N+1。

### 11.5 reconciliation

- 基于 task + guide JOIN 重算 combo succeeded/skipped。
- 能检测孤立 guide、非 combo 关联、租户不一致和 task/guide 终态矛盾。
- 不自动用旧三列组合修复业务关联。

## 12. 验收标准

1. guide 仅通过非空且唯一的 `skeleton_task_id` 逻辑关联 combo task。
2. 数据库 metadata 中不存在新外键或 ORM relationship。
3. task 和 guide 的重复归属、信源、文章类型字段按本 SPEC 删除。
4. task snapshot 不再复制 task 顶层身份字段。
5. guide 抓取计数不再同时持久化 `fetch_total/fetch_attempted` 和可推导的 `fetch_skipped`。
6. 发布候选、文章生成上下文、run 计数和终态行为保持现有契约。
7. 新增和受影响自动化测试全部通过，Alembic 单头且 offline SQL 可生成。
8. `docs/geo-generate/FEATURE_CHANGES.md` 在实施完成时记录变更摘要、影响范围和验证方式。
