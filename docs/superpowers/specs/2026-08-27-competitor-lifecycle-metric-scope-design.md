# 竞品生命周期与指标作用域解耦设计

> 日期：2026-08-27
>
> 状态：已完成需求确认及审核修订，待实施
>
> 范围：GEO 监测域
>
> 主要入口：监测设置、Run 品牌范围冻结、ObservationScope、Metric Engine、Dashboard、竞品分析、趋势、报告与 Agent 指标输入

## 1. 背景

当前监测设置把竞品配置同时纳入 PromptSet 结构指纹和 Run 品牌范围指纹：

- `backend/app/geo_monitoring/services/monitor_setup.py` 的结构指纹包含竞品名称和启用别名；
- 竞品发生增删改时，`PUT /projects/{project_id}/monitor-setup` 会把配置判定为结构变化，创建并激活新的 PromptSet；
- `backend/app/geo_monitoring/repositories/brand_facts.py` 的 `brand_scope_version` 同时包含目标品牌、竞品、状态和别名；
- `backend/app/geo_monitoring/services/observation_scope.py` 要求 cohort 内 `prompt_set_version` 和 `brand_scope_version` 均与锚点 Run 一致。

因此，竞品配置变化会同时切断 Prompt 版本和 Run 品牌范围，时间筛选无法继续合并此前本来仍可比较的监测数据。

当前指标引擎还使用公共 `sample_den` 作为所有品牌的分母。若目标品牌在所选范围内监测 30 次、竞品 A 从中途开始只监测 10 次、竞品 B 只监测 5 次，直接复用公共分母会把竞品加入前的回答错误解释为竞品未提及。

此外，现有 `_load_frozen_aliases()` 名称与实际行为不一致：它按 `BrandIdentity` 读取累计别名，并非真正的 Run 级别名快照。新增别名后，如果旧 Run 被重新分析，存在把新别名追溯应用到历史回答的风险。

项目同时存在两套草稿能力：

1. `geo_project_draft` 保存项目创建向导草稿；
2. `geo_prompt_set.status="draft"` 支撑 PromptSet 逐步编辑和独立激活。

两套草稿能力已确认不再使用，本次一并删除，监测设置保存收口为唯一的 Prompt 配置写入口。

## 2. 已确认的产品决策

1. 竞品增删、改名、修改别名、启用或停用均不改变 PromptSet 版本和定义指纹。
2. Prompt、监测平台、目标品牌或核心词发生变化时，仍按现有产品语义创建新的 PromptSet 版本。
3. 指标只返回查询时当前 `active + 未删除` 的竞品。
4. 每个品牌使用自己的有效监测样本作为分母：
   - 目标品牌监测 30 次，分母为 30；
   - 竞品 A 本轮生效后监测 10 次，分母为 10；
   - 竞品 B 本轮生效后监测 5 次，分母为 5。
5. 竞品改名视为同一竞品，保留原 `brand_id`，改名前后的同一生效代次连续计算，结果展示当前名称。
6. 竞品别名变化只影响后续 Run；历史 ObservationBrand 不回算。
7. 竞品停用或删除后再次恢复，只计算恢复后的新生效代次；恢复前数据不再纳入。
8. 规则覆盖所有使用竞品指标的场景，而非只覆盖竞品分析页面。
9. 不设置最低监测次数阈值，不因样本量不同阻止品牌并列比较。
10. 当前生效竞品在筛选范围内没有本代样本时仍返回该品牌，指标为 `null`。
11. SOV 改为按各品牌自己的提及率归一化，不再按原始提及次数归一化。
12. 模力指数综合排名继续使用全 Provider 品牌池；未关注品牌可以占位，但只输出目标品牌和当前生效竞品。
13. 不追溯合并过去已经滚成其他 Prompt 版本的历史 Run；当前可比基线允许跨上线时间与新 Run 继续计算。
14. 彻底删除项目向导草稿和 PromptSet 草稿能力。
15. 新版本中不保留无用旧字段、兼容空实现或死分支。
16. 本次读取时指标算法升级必须切换指标定义版本和缓存命名空间，但不得递增 Run 冻结的 `metric_version`，以免切断上线前后本来兼容的 Run cohort。
17. 周期报告的 Run 集合继续冻结；报告建档或强制再生时冻结当时生效的竞品集合和代次，同一报告记录的重试不得漂移。

## 3. 目标与非目标

### 3.1 目标

- 将 Prompt 定义版本、目标品牌识别范围和竞品生命周期拆成三个单一职责概念。
- 保持 Run 和 Observation 品牌事实不可变。
- 为每个当前品牌建立可解释、可审计的专属计算分母。
- 让 Dashboard、竞品分析、趋势、报告和 Agent 共享同一确定性口径。
- 删除草稿表、草稿状态、独立激活流程及不再承担职责的旧字段。
- 通过批量 SQL 完成品牌专属范围与聚合，不引入 N+1。

### 3.2 非目标

- 不重新解析或重建上线前已完成 Run 的竞品事实。
- 不跨越已存在的不同 PromptSet 版本追溯合并历史数据。
- 不按样本量设置比较门槛、置信区间或显著性提示。
- 不新增品牌匹配模式，不改变 `normalization_version` 语义；新 Run 只修复冻结路径丢失既有 `exact` / `contains` / `context` 配置语义的问题。
- 不改变模力指数全 Provider 品牌池综合排名规则。
- 不把 Provider-only 品牌转成配置竞品，也不让 Provider-only 身份冒充 `geo_brand.id`。
- 不保留项目草稿或 Prompt 草稿的兼容 API。

## 4. 核心概念与不变量

### 4.1 Prompt 定义版本

PromptSet 的权威指纹改为 `definition_fingerprint`，输入包含：

- 已选监测平台；
- 目标品牌名称、官网、描述和启用品牌词；
- 核心词及其描述、排序和启用状态；
- 解析后的 Prompt 有序元组：`prompt_code`、规范化 `prompt_text`、`prompt_type`、核心词业务键和 `sort_order`。

上述内容使用稳定排序和规范化 JSON 后统一计算哈希。`checksum` 继续作为 Prompt 行内容的独立审计值，但不再承担“指纹之外的隐式版本判定”。竞品不进入 `definition_fingerprint`。

不变量：

- 竞品配置变化时，当前 active PromptSet 的 ID、`version_no`、`definition_fingerprint` 和 Prompt 行均不变化；
- Prompt、平台、目标品牌或核心词变化时，在同一事务内创建完整的新 active PromptSet，并归档旧 active；
- 不允许原地修改 active PromptSet 或其 Prompt 行。

### 4.2 目标品牌兼容版本

项目维护 `MonitorProject.target_scope_version`，Run 创建时冻结到 `MonitorRun.target_scope_version`。

只有影响目标品牌识别范围的变化才更新该值，包括：

- 目标品牌名称变化；
- 目标品牌启用/停用；
- 目标品牌角色变化；
- 目标品牌标准名或启用别名变化；
- 未来明确影响目标品牌识别范围的其他配置变化。

竞品变化不得更新 `target_scope_version`。

`EligibleRunScope` 以 `target_scope_version` 取代原 `brand_scope_version` 作为品牌识别兼容门禁。

### 4.3 竞品生效代次

每个竞品维护 `Brand.activation_generation`：

- 新建竞品：1；
- active → disabled：不变；
- active → 软删除：不变；
- disabled → active：原值加 1；
- 软删 → 恢复：原值加 1；
- 改名、修改别名或普通资料：不变。

Run 创建时把代次冻结到 `RunBrandScope.activation_generation_snapshot`。

查询只使用与当前 Brand 代次相同的 RunBrandScope。旧代次事实保留但不再进入当前竞品指标。

### 4.4 Run 事实不可变

每个配置品牌的 RunBrandScope 必须冻结：

- 配置品牌 ID；
- 品牌身份 ID；
- 品牌角色；
- 生效代次；
- 当时展示名；
- 当时标准名和启用别名；
- 原始匹配词、归一化匹配键和来源；
- 别名的 `match_mode`、上下文关键词及其归一化键；
- `is_ambiguous` 审计值。

历史事实读取和重试不得回查当前 BrandAlias 重新解释旧 Run。

## 5. 最终数据模型

### 5.1 `geo_prompt_set`

保留：

- `id`、`project_id`、`set_name`、`version_no`；
- `status`，仅允许 `active` / `archived`；
- `prompt_count`、`checksum`、`activated_at`；
- 通用审计字段。

新增：

| 字段 | 类型 | 约束 | 说明 |
| --- | --- | --- | --- |
| `definition_fingerprint` | VARCHAR(64) | active 必填 | Prompt 定义指纹，不含竞品 |

删除：

- `schema_fingerprint`；
- `draft` 状态及相关检查分支。

项目仍至多存在一个未删除 active PromptSet。

### 5.2 `geo_monitor_project`

新增：

| 字段 | 类型 | 约束 | 说明 |
| --- | --- | --- | --- |
| `target_scope_version` | VARCHAR(64) | active 项目必填 | 项目当前目标品牌识别兼容版本 |

### 5.3 `geo_monitor_run`

新增：

| 字段 | 类型 | 约束 | 说明 |
| --- | --- | --- | --- |
| `target_scope_version` | VARCHAR(64) | 新 Run 必填 | Run 创建时冻结的目标品牌兼容版本 |

删除：

- `brand_scope_version`。

### 5.4 `geo_brand`

新增：

| 字段 | 类型 | 约束 | 说明 |
| --- | --- | --- | --- |
| `activation_generation` | INTEGER | 非空，≥1 | 竞品当前生效代次；目标品牌固定为 1，不参与竞品范围判断 |

使用数据库约束保证代次大于等于 1。

### 5.5 `geo_run_brand_scope`

新增：

| 字段 | 类型 | 约束 | 说明 |
| --- | --- | --- | --- |
| `activation_generation_snapshot` | INTEGER | 新配置品牌必填 | Run 创建时冻结的代次；目标品牌固定写 1 |
| `match_aliases_snapshot` | JSON | 新配置品牌必填 | Run 级标准名和启用别名快照 |

`match_aliases_snapshot` 使用带 schema 版本的对象，不使用无版本裸数组：

```json
{
  "schema_version": 1,
  "items": [
    {
      "raw_name": "竞品A",
      "normalized_key": "竞品a",
      "source": "canonical",
      "match_mode": "contains",
      "context_keywords": [],
      "normalized_context_keys": [],
      "is_ambiguous": false
    },
    {
      "raw_name": "Comp A",
      "normalized_key": "compa",
      "source": "configured_alias",
      "match_mode": "context",
      "context_keywords": ["演出"],
      "normalized_context_keys": ["演出"],
      "is_ambiguous": true
    }
  ]
}
```

规则：

- 标准名固定冻结为 `contains`，上下文关键词为空，`is_ambiguous=false`；
- 配置别名完整复制当时的 `match_mode`、`context_keywords` 和 `is_ambiguous`；
- 快照只收录当时启用、未删除的别名，因此不重复保存 `enabled` / `is_deleted`；
- 当前匹配算法只使用 `match_mode` 和上下文关键词；`is_ambiguous` 仅作审计，不得在未升级算法版本时隐式改变匹配结果。

新增索引：

```text
(configured_brand_id_snapshot, activation_generation_snapshot, run_id)
```

该索引用于批量解析品牌专属 Run 集合。

### 5.6 `GeoReport.data_scope_snapshot`

周期报告数据范围快照升级为 schema v3，在原有 Run、Prompt、平台、周期和完整度信息之外新增：

```json
{
  "scope_schema_version": 3,
  "metric_definition_fingerprint": "sha256:...",
  "brand_comparison_scope": {
    "fingerprint": "sha256:...",
    "target": {
      "brand_id": 100,
      "activation_generation": 1,
      "display_name": "目标品牌",
      "brand_role": "target"
    },
    "competitors": [
      {
        "brand_id": 123,
        "activation_generation": 2,
        "display_name": "竞品A",
        "brand_role": "competitor"
      }
    ]
  }
}
```

`fingerprint` 由目标品牌和排序后的当前生效竞品 `(brand_id, activation_generation, display_name, brand_role)` 计算，用于报告重试、强制再生版本链和审计。

快照、scope meta 和指纹材料中的冻结展示名统一使用 `display_name`。其值在解析当前品牌范围时从 `Brand.brand_name` 复制；数据库模型和既有 Brand API 继续使用 `brand_name`，本设计不要求对业务字段做无关重命名。

### 5.7 删除 `geo_project_draft`

物理删除 `geo_project_draft` 及其索引、约束、ORM、Schema、Repository、Service、Router 和专项测试。

## 6. 配置写入设计

### 6.1 唯一 Prompt 配置写入口

`PUT /api/geo-monitoring/projects/{project_id}/monitor-setup` 成为唯一 Prompt 配置写入口。

删除以下写接口：

- `POST /projects/{project_id}/prompt-sets`；
- `PUT /prompt-sets/{prompt_set_id}`；
- `DELETE /prompt-sets/{prompt_set_id}`；
- `POST /prompt-sets/{prompt_set_id}/activate`；
- `POST /prompt-sets/{prompt_set_id}/prompts`；
- `PUT /prompts/{prompt_id}`；
- `DELETE /prompts/{prompt_id}`。

保留以下只读接口：

- PromptSet 列表与详情；
- Prompt 列表；
- 其他确有读取用途的 Prompt 详情。

### 6.2 Monitor Setup 请求

删除：

- `activate_prompt_set`。

`competitors[]` 增加可选 `id`。该数组表达“保存后应处于 active 的竞品集合”，完整状态迁移如下：

| 传入方式 | 保存前记录 | 保存后结果 | 代次 |
| --- | --- | --- | --- |
| 传 `id` | 当前项目 active competitor | 按 ID 更新并保持 active | 不变 |
| 传 `id` | 当前项目 disabled competitor | 重新启用 | `+1` |
| 传 `id` | 当前项目软删 competitor | 恢复并启用 | `+1` |
| 不传 `id` | 同名 active competitor | 复用记录并更新别名 | 不变 |
| 不传 `id` | 同名 disabled competitor | 复用记录并重新启用 | `+1` |
| 不传 `id` | 同名软删 competitor | 恢复原记录并启用 | `+1` |
| 不传 `id` | 项目内无同名记录 | 创建 active competitor | 初始化为 1 |
| 不传 `id` | 同名 target / candidate / kb_competitor，包括软删记录 | 拒绝，不得转换 `brand_type` | 不变 |
| 未出现在数组 | active competitor | 软删除 | 不变 |
| 未出现在数组 | disabled competitor | 保持 disabled，不额外软删除 | 不变 |

一次保存中同一记录即使同时满足“disabled + 软删”，恢复也只递增一次。传入 ID 不存在、跨项目、不是 competitor，或更新后的名称与项目内任意其他 Brand 冲突时，拒绝整个请求。

改名必须依靠 ID 表达，不通过名称相似度或位置推断身份。未传 ID 的同名匹配只用于保持现有名称配置和恢复精确同名 competitor，不承担改名推断。

`GET /projects/{project_id}/monitor-setup` 的 `competitors` 只返回 active、未删除竞品，保证 GET 结果可安全回写 PUT；disabled 竞品继续通过 Brand 管理只读接口查询，不混入 active 集合。

### 6.3 Monitor Setup 响应

删除：

- `draft_prompt_set_id`。

保留：

- `active_prompt_set_id`。

保存成功即表示配置已完整生效。

### 6.4 直接 Brand/BrandAlias 写入口

Brand 与 BrandAlias API 仍可存在，但必须调用统一配置变更服务：

- 竞品改名和别名修改：不滚 Prompt 版本、不递增代次；
- 竞品恢复：原子递增代次；
- 目标品牌或目标品牌启用别名变化：更新 `target_scope_version`，并按 Prompt 定义变更规则直接创建新的 active PromptSet；
- 所有变化均失效项目分析缓存。

核心词等其他影响 Prompt 定义的写入口也必须调用同一 Prompt 版本服务，不能产生旁路。

### 6.5 原子保存流程

Monitor Setup 保存使用单一事务：

1. 通过 `SELECT ... FOR UPDATE` 锁定项目配置行；
2. 校验平台、品牌 ID、名称唯一性和 Prompt；
3. 解析并规范化问题元组，再连同平台、目标品牌和核心词计算 `definition_fingerprint`；
4. 更新目标品牌、竞品、别名、核心词和项目采集配置；
5. 若 `definition_fingerprint` 未变化，复用当前 active PromptSet；
6. 若指纹变化，创建包含全部 Prompt 的新 PromptSet，计算 checksum，直接置为 active，并归档旧 active；
7. 提交后失效缓存。

任一步失败则全部回滚，不产生半成品 PromptSet。

## 7. Run 创建与品牌事实冻结

Run 创建与配置保存使用同一项目级锁。

创建流程：

1. 读取 active PromptSet；
2. 冻结 `prompt_set_id`、`prompt_set_version` 和 `target_scope_version`；
3. 加载当前 active、未删除的目标品牌与竞品；
4. 加载各品牌当前启用且未删除的别名；
5. 写入 RunBrandScope，并冻结竞品代次与别名快照；
6. 创建 Observation 矩阵；
7. 提交并开始采集。

这样一个 Run 只能看到配置变更前或变更后的完整状态。

品牌事实归一化规则：

- 配置品牌匹配只读 RunBrandScope 的 `match_aliases_snapshot`；
- 不再用累计 `BrandIdentityAlias` 作为配置品牌的 Run 级匹配词来源；
- Provider 品牌名称映射到配置品牌的 `_build_provider_name_index_from_scopes` 同样只读 Run 级快照，不得回查累计 `BrandIdentityAlias`；
- Provider-only 身份解析仍可复用现有 BrandIdentity / BrandIdentityAlias；
- 已完成旧 Run 直接读取既有 ObservationBrand；
- 上线前 Run 的 `match_aliases_snapshot=null`，不得触发品牌事实重建。

## 8. 统一查询作用域

### 8.1 公共 Run cohort

公共 cohort 继续要求：

- `prompt_set_version`；
- `target_scope_version`；
- `collection_source`；
- `normalization_version`；
- `metric_version`；
- `fact_schema_version`；
- 现有 Run 终态、分析终态、事实完整性和时间范围门禁。

竞品配置变化不会改变 `prompt_set_version` 或 `target_scope_version`，因此不会再成为 `excluded_incompatible_run_count` 的来源。

### 8.2 品牌专属 Run 范围

目标品牌：

- 使用公共 cohort 的全部符合条件 Observation。

当前生效竞品：

- 先加载查询时 `Brand.brand_type=competitor`、`status=active`、`is_deleted=false` 的品牌；
- 对每个竞品，将公共 cohort 与以下 RunBrandScope 条件相交：
  - `configured_brand_id_snapshot = 当前 brand_id`；
  - `activation_generation_snapshot = 当前 activation_generation`。

所有竞品范围必须在一组批量 SQL 中解析，不得逐品牌查询。

### 8.3 空样本语义

当前生效竞品即使没有命中任何专属 Run，也保留结果行：

- `eligible_answer_count=0`；
- 比率、平均排名、得分和综合排名均为 `null`；
- 不得返回 `0`，因为 0 表示存在分母但分子为 0。

## 9. 指标口径

设品牌 `i` 在其专属有效范围内：

- `Nᵢ`：有效自然样本 Observation 数；
- `Mᵢ`：提及该品牌的 Observation 数；
- `Tᵢ(n)`：提及且进入 TopN 的 Observation 数；
- `Rᵢ`：存在有效排名的 Observation 数。

| 指标 | 公式或语义 |
| --- | --- |
| `eligible_answer_count` | `Nᵢ` |
| `mention_count` | `Mᵢ`，只作诊断 |
| `mention_rate` | `Mᵢ / Nᵢ` |
| `top1_rate` / `top3_rate` / `top10_rate` | `Tᵢ(n) / Nᵢ` |
| `rank_coverage_rate` | `Rᵢ / Nᵢ` |
| `average_rank` | 有效排名之和 `/ Rᵢ` |
| `rank_score` | 现有排名得分之和 `/ Nᵢ` |
| `share_of_voice` | `mention_rateᵢ / Σⱼ mention_rateⱼ`，其中 `j` 只遍历目标品牌和当前生效竞品中 `Nⱼ>0` 的品牌 |

空值规则：

- `Nᵢ=0`：全部需要分母的指标为 `null`；
- `Nᵢ>0` 且 `Mᵢ=0`：提及率和 TopN 返回 `"0.0000"`；
- 所有当前品牌提及率均为 0：SOV 没有有效分母，全部为 `null`。

SOV 品牌池严格等于“目标品牌 + 查询时当前 active、未删除的竞品”，再排除 `Nᵢ=0` 的品牌。Provider-only、disabled、已删除和旧代次品牌均不得进入 SOV 分母；模力指数保留全 Provider 池的规则只适用于综合排名。

示例：目标品牌 `15/30=50%`、竞品 A `8/10=80%`、竞品 B `1/5=20%` 时，新 SOV 分别为 `33.33%`、`53.33%`、`13.33%`。旧提及次数归一会得到 `62.50%`、`33.33%`、`4.17%`，两者不可混用。

### 9.1 排序

比率类：

1. 非空值降序；
2. `null` 置后；
3. `brand_id` 升序。

平均排名和综合排名：

1. 非空值升序；
2. `null` 置后；
3. `brand_id` 升序。

不再使用 `mention_count` 作为比率并列时的排序条件，避免监测次数影响顺序。

### 9.2 综合排名

官方采集：

- 排名池只包含目标品牌和当前生效竞品；
- 使用各品牌专属范围产生的标准化指标；
- `Nᵢ=0` 的品牌不参与排位，返回 `null`。

模力指数：

- 保留全 Provider 品牌池；
- Provider-only 和不再关注但仍被 Provider 观察到的品牌可以占用名次；
- 输出只保留目标品牌和当前生效竞品；
- 当前配置竞品只使用当前生效代次的事实；
- 配置前的同名 provider-only 事实不得合入当前竞品展示指标；
- 当前代次无样本时，配置竞品展示行为 `null`，即使同名 Provider 身份在历史全池中占位。

### 9.3 指标口径版本

本次同时改变品牌专属样本范围、分母、SOV 和排序，属于破坏性读取算法升级：

1. `CALCULATION_VERSION` 从 3 递增到 4；
2. 以下 `METRIC_DEFINITIONS` 的 `metric_version` 从 1 递增到 2：
   - `mention_rate`；
   - `top1_rate`、`top3_rate`、`top10_rate`；
   - `average_rank`、`rank_coverage_rate`、`rank_score`；
   - `share_of_voice`；
   - `brand_mention_total_count`、`brand_text_occurrence_count`；
   - `comprehensive_rank`；
3. 由 `CALCULATION_VERSION` 和上述指标定义的 `(metric_code, metric_version, sample_scope, executor_code, parameters)` 生成稳定的 `metric_definition_fingerprint`；
4. 分析缓存、scope 元数据和新报告快照必须携带该指纹；旧指纹缓存自然 miss，不能只依赖竞品配置变更主动删缓存；
5. 已持久化的派生指标若 `calculation_version<4`，不得用于新口径竞品展示，必须从既有 Observation / ObservationBrand 事实重新聚合。

`MonitorRun.metric_version` / `CURRENT_METRIC_VERSION` 保持不变。它描述 Run 事实契约并参与 cohort 兼容门禁；递增它会违背“兼容的上线前后 Run 可一起计算”的已确认要求。原始 Run 和品牌事实不迁移、不重写。

## 10. API 契约变化

### 10.1 Monitor Setup

`PUT /projects/{project_id}/monitor-setup`：

- 删除请求字段 `activate_prompt_set`；
- `competitors[].id` 新增为可选；
- 保存成功即直接生效。

`GET /projects/{project_id}/monitor-setup`：

- 删除 `draft_prompt_set_id`；
- 保留 `active_prompt_set_id`；
- `competitors` 只返回 `active + 未删除` 竞品，使 GET 结果可直接回写 PUT；
- disabled 竞品不混入 Monitor Setup 的 active 集合，继续通过 Brand 管理只读接口查询。

旧请求继续发送已删除字段时返回 `422`，不得静默忽略。

### 10.2 竞品指标

每个品牌行新增：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `eligible_answer_count` | integer | 该品牌实际使用的有效回答分母 |

行级 `valid_answer_count` 保留，明确表示目标品牌在该行查询范围内的有效回答数。

分母在所有筛选和分组之后计算：

- 先应用公共 Run cohort、Prompt、平台和时间过滤；
- 再与品牌 ID + 生效代次相交；
- 按平台或时间分组时，每个分组分别重新计算 `eligible_answer_count`，不得复用全局分母；
- 同一行的 `valid_answer_count` 始终保持目标品牌/公共范围口径，不能替代该品牌的 `eligible_answer_count`。

品牌行 `data_status` 统一为：`eligible_answer_count=0` 时 `unavailable`；有分母但按现有事实完整性规则存在缺口时 `incomplete`；其余为 `complete`。Dashboard、竞品分析、趋势和报告不得各自推导不同状态。

`mention_count`、`rank_observation_count` 等诊断字段继续返回，但不得用于跨品牌率值排序。

`data_scope`：

- 删除 `brand_scope_version`；
- 新增 `target_scope_version`；
- 公共 `run_ids` 仍表示公共 cohort；
- 品牌最终分母由品牌行 `eligible_answer_count` 表达。

### 10.3 删除项目草稿接口

删除：

- `POST /project-drafts`；
- `PUT /project-drafts`；
- `PUT /project-drafts/current`；
- `GET /project-drafts/current`；
- `PUT /project-drafts/{draft_id}`；
- `GET /project-drafts/{draft_id}`。

删除后由路由返回 `404`，不保留恒空兼容实现。

### 10.4 删除 Prompt 写接口

删除第 6.1 节列出的 PromptSet/Prompt 写接口。状态筛选只接受 `active` / `archived`，`draft` 返回 `422`。

### 10.5 一步创建项目

`POST /projects:setup`：

- Monitor Setup 不再包含 `activate_prompt_set`；
- 有有效问题时直接创建 active PromptSet；
- `run_after_create=true` 只校验 active PromptSet 和问题非空；
- 删除“需要激活问题集”的 `40055` 分支。

## 11. 跨场景复用

以下消费方必须使用同一竞品范围解析器和 Metric Engine：

- 竞品分析表格；
- 竞品全局排名；
- Dashboard 竞品预览；
- 项目总览和趋势；
- 即时报告与周期报告；
- Agent 洞察的确定性指标输入；
- 其他同时输出目标品牌和竞品指标的接口。

禁止：

- 页面或报告自行读取当前 Brand 表后与旧聚合 JSON 拼接；
- 报告平均各平台已经计算好的比率；
- Agent 自行选择历史竞品、修改分母或重算 SOV；
- 同一筛选条件在不同接口使用不同竞品代次。

报告应把原始 Observation 分子与品牌专属分母交给 Metric Engine 重新聚合。

### 11.1 周期报告与强制再生

周期报告同时冻结两层输入：

- Run、Prompt、平台和周期范围沿用现有 `data_scope_snapshot` 冻结；
- 报告建档时解析当时的目标品牌和当前 active、未删除竞品，冻结 `(brand_id, activation_generation, display_name, brand_role)` 及 `brand_comparison_scope.fingerprint`。

同一报告记录因 Worker、Chromium 或 OSS 失败而重试时，必须复用该记录冻结的竞品集合，不得重新查询当前 Brand 表。

`force_regenerate=true` 时：

1. 子版本继承来源报告冻结的 Run、Prompt、平台和周期范围；
2. 子版本创建时重新解析当时当前生效的竞品集合和代次；
3. 子版本写入自己的 schema v3 `brand_comparison_scope` 和 `metric_definition_fingerprint`；
4. 无论指纹是否变化，显式强制再生都创建下一代 `generation_no` 并通过 `supersedes_report_id` 指向来源，绝不覆盖来源报告；
5. 指纹变化表示确定性输入已经变化，版本详情必须可审计地展示两代指纹；
6. 合格的 legacy schema v2 来源允许以其冻结 Run 集合创建 schema v3 子版本，但不得把 v2 误称为已冻结竞品集合。

因此，“查询时当前竞品”在报告场景中具体定义为“报告版本建档时的当前竞品”；该版本后续重试保持确定性，下一次强制再生才读取新的当前竞品。

## 12. 缓存

竞品指标缓存键或 scope meta fingerprint 至少包含：

- 公共 cohort 数据指纹；
- `target_scope_version`；
- 当前竞品的 `(brand_id, activation_generation, display_name)`；
- `metric_definition_fingerprint`；
- Prompt、平台、时间等查询参数；
- 缓存 namespace 版本。

以下操作必须失效项目竞品指标缓存：

- 竞品新增、删除和恢复；
- 竞品改名；
- 竞品别名增删改和启停；
- 竞品状态变化；
- 目标品牌或 Prompt 定义变化。

缓存命中与回源必须返回完全相同的 `eligible_answer_count`、指标值、排序和空值。

本设计基线的 `_CACHE_KEY_PREFIX` 为 `geo:analytics:v2`，实施时切换到下一个未使用的 namespace（按当前基线为 `geo:analytics:v3`；若实施前基线已变化，则从届时当前值继续递增）。旧 namespace 不再可命中，可在确认新版本稳定后异步清理；禁止通过扫描并原地改写旧缓存值。上线 smoke 按第 14.1、14.4 节的探针顺序证明相同查询在部署前命中旧缓存、部署后因 namespace 变化首次 miss、回源后再命中新值。

## 13. 并发与错误处理

### 13.1 并发

- Monitor Setup 保存和 Run 创建必须锁定同一项目配置行；
- 竞品恢复在锁内读取并递增 `activation_generation`；
- 同一竞品并发恢复只能产生一个新代次；
- PromptSet active 切换和旧版本归档位于同一事务；
- 不在数据库事务内执行外部 Provider 或 LLM 调用。

### 13.2 错误

- 跨项目、非 competitor 或不存在的 `competitors[].id`：拒绝整个请求；
- 重复 ID、重复名称：使用参数校验或现有唯一性业务错误；
- 问题列表为空且请求会创建新 PromptSet：拒绝变更，保留旧 active；
- 缺少 active PromptSet 时首次保存必须提供至少一个有效问题；
- 删除字段：`422`；
- 删除接口：`404`；
- 事务失败：回滚全部配置，不得留下半成品版本或已递增但未生效的竞品代次。

## 14. 数据迁移与发布

本次同时删除表、列和对外接口，是不可向后兼容的协调发布。

### 14.1 发布前

1. 备份数据库和报告目录。
2. 单独统计并导出：
   - `geo_project_draft` 行数；
   - draft PromptSet 和 Prompt 行数。
   - 导出文件写入发布工单指定的受控备份位置，不进入代码仓库；记录行数、文件路径、SHA-256 和保留期限。
3. 停止调度、Worker 和手工 Run 创建。
4. 等待或终止在途 Run。
5. 校验没有 Run 引用 draft PromptSet；发现异常引用时迁移失败，不自动删除。
6. 本仓库 `frontend/` 当前无相关 API 调用，不能作为真实管理端已适配的证据。若管理端位于其他仓库，发布工单必须记录实际仓库和已部署 commit，并确认：
   - 移除草稿 API、草稿页面、`activate_prompt_set` 和 `draft_prompt_set_id`；
   - Monitor Setup 保存竞品时携带已有 `competitors[].id`；
   - 正确展示 `eligible_answer_count` 和 `null` 指标。
7. 通过一次性升级公告明确：未激活项目草稿和 PromptSet 草稿将在升级时删除，恢复只能使用发布前受控导出；应用内不保留草稿兼容入口。
8. 在旧版本尚未下线时准备缓存切换探针：选择专用测试项目、一个非写入分析接口及固定查询参数，连续请求至旧 namespace 已写入；记录精确旧缓存键、响应载荷 SHA-256 和剩余 TTL，再执行一次相同查询，确认载荷不变且 TTL 未被重置，以证明旧版本实际命中而非再次回源。探针只允许检查或清理该精确键，不得对生产 Redis 执行全库扫描。

### 14.2 回填

1. 所有既有 Brand 的 `activation_generation` 初始化为 1。
2. 历史 Run 的 `target_scope_version` 初始化为：

   `legacy:<原 brand_scope_version>`

   这保留当前历史 cohort 的隔离关系。
3. 每个项目选择当前 active PromptSet 下最新 eligible Run：
   - 先定位该 Run 的 target RunBrandScope，要求配置品牌 ID 与当前 target 一致，且 `display_name_snapshot` 与当前标准名归一化后相等；
   - 再检查当前 target Brand 以及该 target 下全部 BrandAlias（包括未启用 / 软删行）的 `created_at`、`updated_at`、`deleted_at`。只有不存在晚于 Run `created_at` 的审计时间时，才视为能证明目标范围未变化；
   - 能证明未变化时，项目 `target_scope_version` 继承该 Run 的 legacy token；
   - 任一条件不满足、审计字段缺失或存在无法解释的数据时，生成新的 target token，不与旧 Run 合并；
   - 无历史 eligible Run 时生成新的 target token。
4. 既有配置竞品 RunBrandScope 的 `activation_generation_snapshot` 回填为 1。
5. 当前 active PromptSet 根据当前有效配置生成 `definition_fingerprint`。
6. 上线前 Run 的 `match_aliases_snapshot` 保持 `null`，其既有 ObservationBrand 只读，不允许品牌事实重建。

`BrandIdentityAlias` 是无时间字段的累计集合，不能作为“Run 创建后别名未变化”的证明，迁移脚本不得用“累计集合等于当前启用集合”推断兼容。回填遵循“宁可保守切断，不可错误合并”：审计时间造成的假阳性只会让项目从上线后开始新 cohort，不会污染历史指标。

上线前竞品生命周期不做推断。若竞品在上线前曾删除后以完全相同配置恢复，而数据库没有保留可识别的生命周期断点，该旧周期不会被重建；严格的恢复代次从本版本上线后的恢复操作开始保证。

既有报告的 schema v2 `data_scope_snapshot` 原样保留。只有强制再生创建子版本时升级到 schema v3 并冻结当时竞品集合；不得批量伪造历史报告的竞品快照。

### 14.3 收缩

完成回填后：

- 物理删除 `geo_project_draft`；
- 物理删除 draft PromptSet 及其未发布 Prompt；
- 删除 `schema_fingerprint`；
- 删除 `brand_scope_version`；
- 删除 draft 检查约束、索引和枚举值；
- 创建新字段约束和索引；
- 删除所有旧运行时代码分支。

删除草稿后：

- 有 active PromptSet 的项目直接展示 active 配置；
- 只有 draft、没有 active PromptSet 的项目进入“未完成监测设置”状态，首次保存必须提交完整有效问题并直接创建 active PromptSet；
- 不从受控导出自动回灌，不恢复草稿表或临时兼容 API。

### 14.4 上线后

1. 部署同步适配的后端与前端。
2. 执行 API、手工 Run、调度 Run、分析和报告 smoke。
3. 使用第 14.1 节冻结的同一缓存探针执行 namespace 切换 smoke：
   - 首次请求前，根据新版本键生成器定位精确新缓存键，确认新键不存在且旧键仍存在；
   - 执行一次完全相同的查询，确认新键从不存在变为已写入，响应使用新指标口径，且旧键内容和 TTL 未被刷新；
   - 记录新载荷 SHA-256 和 TTL，再执行第二次相同查询，确认载荷不变且新键 TTL 未被重置，以证明已经命中新 namespace；
   - 对比新响应中的 `eligible_answer_count`、指标值、排序和 `null`，不得只检查 HTTP 成功；
   - 稳定观察期结束后仅清理探针精确键；旧 namespace 的整体清理由独立、可回滚的异步运维步骤处理。
4. 使用同一冻结 Run 集合，在竞品改名、删除或恢复前后分别强制再生周期报告，确认生成独立子版本、来源未覆盖、两代竞品指纹可审计。
5. 若仓库存在 `.codegraph/`，执行 CodeGraph 同步并确认索引状态。
6. 恢复 Worker 和调度。

迁移不提供自动 downgrade。回滚必须恢复发布前备份并部署对应旧版本应用，不能只回滚应用代码。

## 15. 删除清单

实施完成时，全仓不得再存在以下运行时代码或当前文档入口：

- `geo_project_draft`、`ProjectDraft*`、`project_drafts` Router/Service/Repository；
- PromptSet `draft` 状态；
- `draft_prompt_set_id`；
- `activate_prompt_set`；
- `_require_draft`；
- `_ensure_draft_prompt_set`；
- `_discard_draft_prompt_set`；
- 独立 `activate_prompt_set()` 服务；
- PromptSet/Prompt 写 API 及 Create/Update Schema；
- `schema_fingerprint` 和旧五维结构指纹函数；
- `brand_scope_version` 和 `compute_brand_scope_version()`；
- `data_scope.brand_scope_version`；
- 草稿专用错误码、测试和文档；
- 仅服务于上述能力的死 import、fixture 和辅助函数。

实施分支必须新增 `docs/change-notes/competitor-lifecycle-metric-scope.md`，说明接口字段（包括 Monitor Setup 只返回 active 竞品）、错误码、指标公式、SOV 新旧示例、草稿删除、迁移、前端和部署影响，并收录第 14.1、14.4 节的缓存 namespace 切换探针操作序列。集成阶段依据已合入代码与 change-note 同步：

- `docs/API接口文档.md` 中 monitor-setup、prompt-sets、project-drafts 和竞品指标契约；
- `docs/原型功能_API映射整合精简版.md` 中对应页面/API 映射；
- 若 Run 冻结字段或创建流程的外部说明变化，同步 `docs/采集任务生命周期说明.md`。

历史迁移文件保持不可变；通过新的 Alembic revision 删除现有结构，不修改已执行迁移。

## 16. 测试设计

业务行为变更采用 Red-Green TDD。

### 16.1 Prompt 版本

- 新增竞品不改变 active PromptSet ID、版本和 `definition_fingerprint`；
- 删除竞品不改变版本和指纹；
- 改名、别名修改、启停不改变版本和指纹；
- Prompt、平台、目标品牌和核心词变化分别证明会创建并直接激活新版本；
- Prompt 文本、类型、顺序或核心词归属变化均改变 `definition_fingerprint`；完全相同的规范化 Prompt 元组得到相同指纹；
- 原样保存零版本写入；
- 事务失败不留下 active/archived 状态错乱。

### 16.2 身份和生效代次

- 通过 `competitors[].id` 改名后 brand_id 不变；
- 跨项目和非 competitor ID 被拒绝；
- disabled → active 只递增一次；
- 软删 → 恢复只递增一次；
- disabled + 软删记录恢复仍只递增一次；
- 未传 ID 的同名 disabled competitor 恢复并递增，同名 active competitor 复用且不递增；
- 未出现在 Monitor Setup 的 active competitor 被软删，disabled competitor 保持 disabled；
- 同名 target / candidate / kb_competitor（含软删）不得被转换为 competitor；
- 改名和别名修改不递增；
- 并发恢复只产生一个新代次。

### 16.3 Run 快照

- Run 冻结当前代次、展示名和完整匹配词；
- `exact` / `contains` / `context` 别名及上下文关键词按 Run 快照保持原匹配语义；
- `is_ambiguous` 被审计冻结但当前不改变匹配结果；
- 配置修改与 Run 创建并发时只能得到变更前或变更后的完整快照；
- 新增别名只影响新 Run；
- 新 Run 重试和重分析继续使用冻结别名；
- Provider 名称到配置品牌的索引在 Run 重试时也只使用冻结别名；
- 上线前旧 Run 不触发品牌事实重建。

### 16.4 指标

使用目标品牌 30 次、竞品 A 10 次、竞品 B 5 次的黄金数据集：

- `eligible_answer_count` 分别为 30、10、5；
- 各品牌提及率和 TopN 使用自己的分母；
- SOV 只使用目标品牌和当前 active 竞品的提及率归一，Provider-only 不进入分母；
- 使用第 9 节数值例验证新旧 SOV 不混用；
- `mention_count` 不参与比率并列排序；
- 恢复后的竞品只读取新代次；
- disabled、已删除及旧代次竞品不返回；
- 当前 active 但无本代样本的竞品保留且返回 `null`；
- 有分母但零提及时返回 `"0.0000"`；
- 平台、Prompt 和时间分组分别重算 `eligible_answer_count`；
- `Nᵢ=0` / 事实不完整 / 完整样本分别返回 `unavailable` / `incomplete` / `complete`；
- `CALCULATION_VERSION=4`、受影响指标 `metric_version=2`，旧派生指标与旧缓存不得命中。

### 16.5 综合排名

- 官方采集只对目标品牌和当前 active 竞品排名；
- 无样本配置品牌综合排名为 `null`；
- 模力指数保留全 Provider 池占位；
- 已删除竞品可以作为 Provider-only 事实占位但不展示；
- 当前配置竞品不吸收配置前 provider-only 历史事实。

### 16.6 跨场景一致性

相同筛选下：

- Dashboard；
- 竞品分析；
- 趋势；
- 即时报告；
- 周期报告；
- Agent 确定性输入

必须返回相同分子、品牌专属分母和值。

周期报告额外覆盖：

- 同一报告记录失败重试时，即使当前竞品已变化，也复用建档时冻结竞品集合；
- 强制再生冻结相同 Run 集合，但按再生时点冻结新的竞品集合并创建下一代版本；
- schema v2 来源可以生成 schema v3 子版本，来源快照不被改写；
- 改名、删除、恢复分别验证 `brand_comparison_scope.fingerprint` 和输出品牌行符合规则。

### 16.7 缓存与性能

- 缓存命中与回源一致；
- 部署后旧 namespace 首次查询必须 miss，新值回填后再次命中；
- 所有竞品配置变化均失效旧缓存；
- 批量品牌范围解析无 N+1；
- SQLite 测试只覆盖功能和事务回滚路径；项目行锁、并发恢复和唯一代次必须在 PostgreSQL 用例验证。新用例沿用仓库既有的 `@pytest.mark.integration` 和显式 `MIGRATION_TEST_DATABASE_URL` 门禁，未配置时 skip，不新增含义重叠的 PostgreSQL 测试变量；
- `MIGRATION_TEST_DATABASE_URL` 必须指向可销毁的专用测试库。现有 migration roundtrip 会重建整个数据库，业务 PostgreSQL helper 也会重建全表，因此这些模块不得并行操作同一数据库；CI 应将本设计的并发用例放入串行隔离 job，或为并行 job 分配不同数据库名，不能依赖用例执行顺序规避冲突；
- 扩展 `backend/scripts/benchmark_observation_metrics.py` 支持竞品数量与生效代次数据。基准固定为 365 天、每天 3 个 Run、30 个 Prompt、8 个平台、1 个目标品牌 + 10 个当前竞品，共 1,095 个 eligible Run、262,800 个 Observation，50 次竞品冷查询 p95 小于 800ms；
- 使用 `EXPLAIN ANALYZE` 验证新复合索引。

### 16.8 删除验收

- `geo_project_draft` 不存在；
- PromptSet 不接受 `draft`；
- 删除接口返回 `404`；
- 删除字段返回 `422`；
- 除历史 Alembic revision、本设计和 change-note 中明确说明“已删除”的记录外，运行时代码、测试及当前 API/原型文档不得再把删除术语作为可用能力引用；
- 本功能 change-note 已新增；集成阶段总 API 文档、原型映射和受影响生命周期文档已同步；
- Alembic `heads` 和 `upgrade head --sql` 通过；
- 完整监测域专项回归通过。

## 17. 风险与缓解

| 风险 | 缓解 |
| --- | --- |
| 品牌专属分母增加 SQL 复杂度 | 以 RunBrandScope 批量分组和复合索引实现；禁止逐品牌查询 |
| 旧 Run 无真实别名快照 | 不伪造、不重建，只读既有 ObservationBrand |
| 配置保存和 Run 创建并发 | 共用项目级行锁，短事务内冻结 |
| SOV 口径改变造成数值跳变 | API、报告和 change-note 同时给出 `15/30、8/10、1/5` 的新旧公式示例；跨接口同源验证 |
| 删除草稿接口导致旧前端报错 | 前后端协调发布，旧字段严格 422、旧接口 404 |
| 删除列后无法仅回滚应用 | 发布前备份，回滚使用数据库恢复而非自动 downgrade |
| Provider-only 与当前配置身份混淆 | 配置品牌按 brand_id + generation 取数；Provider-only 只参与全池占位 |
| Run 事实兼容版本与读取算法版本混淆 | Run `metric_version` 保持不变；读取算法使用 `CALCULATION_VERSION`、指标定义版本和缓存 namespace 独立升级 |
| 周期报告重试时竞品漂移 | 报告建档冻结竞品集合；同记录重试复用，强制再生才冻结新集合并进入下一代版本 |
| 迁移无法证明旧 Run 的目标别名状态 | 不使用无时间字段的累计身份别名推断；任何不确定性都切新 target token |

## 18. 完成标准

只有同时满足以下条件才视为实现完成：

1. 竞品全部变更不再滚动 PromptSet 版本或定义指纹。
2. Prompt、平台、目标品牌和核心词变化仍直接创建并激活新版本，且 `definition_fingerprint` 同步变化。
3. 竞品改名保持身份，恢复开启新代次。
4. 所有竞品指标使用品牌专属分母。
5. SOV 使用提及率归一。
6. 当前生效、无样本竞品返回 `null`。
7. 模力指数全 Provider 品牌池规则保持。
8. Dashboard、竞品分析、趋势、报告和 Agent 同口径。
9. Run 品牌匹配使用真实 Run 级别名快照。
10. 两套草稿能力及旧字段、旧接口和死逻辑全部删除。
11. 指标定义版本、`CALCULATION_VERSION` 和缓存 namespace 已升级，Run `metric_version` 未被错误递增。
12. 周期报告同记录重试不漂移，强制再生创建带新竞品快照的下一代版本。
13. PostgreSQL 并发用例和固定规模性能门禁通过。
14. 功能 change-note、集成总文档、迁移、专项回归和发布 smoke 全部通过。
