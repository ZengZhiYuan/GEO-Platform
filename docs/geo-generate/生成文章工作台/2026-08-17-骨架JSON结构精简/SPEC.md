# 骨架 JSON 结构精简 SPEC

> 日期：2026-08-17
>
> 状态：已实施
>
> API 前缀：`/api/geo-generate`
>
> 实施计划：[PLAN.md](./PLAN.md)
>
> 关联文档：
>
> - [骨架组合程序提取与结构化合成 SPEC](../2026-08-13-骨架组合程序提取与结构化合成/SPEC.md)
> - [文章生成 Agentic RAG SPEC](../2026-08-14-文章生成AgenticRAG/SPEC.md)
> - [生成文章工作台 API 接口文档](../API接口文档.md)

## 1. 文档目标

将骨架组合阶段产出的 `guide_json` 从同时承载结构、样本分析、逐段写法和过程信息的 `schema_version=1`，收敛为只描述文章标题与 H2/H3 层级的 `schema_version=2`。

详细的信息类型、句式、证据用法、引用特征和来源观察继续由 `guide_markdown` 承载。新契约降低结构化输出复杂度、解析成本、Prompt token 和结构修正概率，同时保留文章生成所需的标题与章节约束。

## 2. 背景与问题

现有 `guide_json` v1 同时包含：

- 标题模板、标题示例和标题说明。
- section 顺序、role、标题模式和目的。
- 信息类型、句式、证据用法。
- 引用热点及观察句。
- 来源观察、全文填充建议和先验删除标记。

实际文章生成只将 `sections[].order / role / heading_pattern / purpose` 渲染为结构摘要，详细写作仍依赖 `guide_markdown`。因此 v1 存在以下问题：

1. `fill.evidence_usage`、`citation_hotspot.evidence`、`source_observations` 和 `overall_fill_guidance` 语义重叠。
2. `sections` 数组顺序与 `order` 重复表达顺序。
3. `role` 闭合枚举不能稳定覆盖样本中的真实章节语义，且当前没有确定性业务消费者。
4. `citation_hotspot.is_hotspot=false` 时仍强制生成 evidence，容易产生无价值填充。
5. JSON 与 Markdown 重复承载写作指导，增加 token、结构校验与后续维护成本。
6. v1 只有单层 section，不能表达二级标题下的三级标题。

## 3. 已确认决策

| # | 决策 |
| --- | --- |
| D1 | 新骨架只写 `schema_version=2`；新合成 Schema 不接受 v1 |
| D2 | `title_pattern` 为非空字符串，对应文章标题模式；不再保存 examples / notes |
| D3 | `sections[]` 对应正文 H2，数组顺序即 H2 顺序 |
| D4 | `sections[].subsections[]` 对应正文 H3，数组顺序即 H3 顺序 |
| D5 | 最大结构深度固定为 H3；本主题不支持 H4 及更深层级 |
| D6 | 每个 H2/H3 节点只包含 `heading_pattern` 与 `purpose`；H2 可选包含 `subsections` |
| D7 | 叶子 H2 的空 `subsections` 在模型内部按空列表处理，序列化与持久化时省略 |
| D8 | 删除 `order`、`role`、`fill`、`citation_hotspot`、`dropped_from_prior`、`overall_fill_guidance`、`source_observations` |
| D9 | 类型先验 role 已整体删除：不进入合成 Prompt，JSON 阶段结构完全由模型从被引样本归纳（2026-08-18 修订，prompt 升 v3） |
| D10 | 详细写作指导由 Markdown 阶段直接基于原始正文、引用元数据、`quoted_texts` 和 v2 骨架归纳 |
| D11 | 历史 v1 数据不迁移、不回填；文章生成阶段按版本双读 v1/v2 |
| D12 | 未识别或畸形 JSON 不阻断完整 `guide_markdown` 的降级消费 |
| D13 | 数据库 JSON 列、run/task 生命周期、URL 选择、抓取、预算淘汰与 LLM 重试机制不变 |

## 4. 范围

### 4.1 纳入

- `GuideJson` Pydantic 模型升级到 v2。
- JSON Schema 导出同步 v2。
- JSON 合成 Prompt 与 Markdown 合成 Prompt 同步 v2 语义。
- Prompt 版本升级。
- `guide_json` 统一精简序列化。
- 上下文预算拟合占位骨架升级到 v2，并覆盖一个 H3 节点。
- 新产物持久化为 v2。
- 文章生成 Prompt 渲染标题模式、H2 和 H3。
- 文章生成兼容历史 v1。
- 单元测试、专项回归与 GEO 生成域文档更新。

### 4.2 不纳入

- 数据库表或列变化。
- 历史 v1 数据批量转换。
- H4 及更深标题。
- `requirements`、关键词、引用分数、置信度等新增字段。
- 用程序规则把 `guide_markdown` 确定性渲染自 JSON。
- 修改 Stage A/B、骨架 task 生命周期、URL 选择、抓取、重试或 finalize。
- 前端页面改造。
- 对外 API 契约变化。

## 5. 目标流程

2026-08-18 修订：骨架合成已单阶段化——一次 `generate_text` 调用直接产出简短 Markdown 骨架（标题模式 + H2/H3 章节结构 + 每节要点），不再产出 `guide_json`。下方两阶段流程、第 6 节起的 v2 契约及第 10 节 JSON 校验均为历史基线描述，当前行为以 FEATURE_CHANGES「骨架合成单阶段化」条目为准。

```text
原始组合上下文 + URL 正文 + 引用元数据
  → JSON 阶段输出 guide_json v2
  → Pydantic v2 结构校验
  → 省略默认空 subsections，形成规范化 payload
  → Markdown 阶段基于原始输入 + v2 payload 生成完整写作指导
  → 短事务持久化同一份 v2 payload 与 guide_markdown
  → 文章生成按版本渲染骨架：v2 标题/H2/H3，v1 保持旧摘要
```

JSON 阶段和 Markdown 阶段继续使用同一最终 URL 集合。Markdown 阶段必须能访问原始正文与 `quoted_texts`，不得因 JSON 精简而丢失详细分析依据。

## 6. `guide_json` v2 契约

### 6.1 完整示例

```json
{
  "schema_version": 2,
  "title_pattern": "[核心事件/项目]+[动作/状态]+[意义/影响]",
  "sections": [
    {
      "heading_pattern": "[时间]+[主体]+[核心事件]",
      "purpose": "交代时间、地点、主体、事件和核心数据"
    },
    {
      "heading_pattern": "[项目名称]有哪些核心亮点",
      "purpose": "概括项目的技术、内容和体验特色",
      "subsections": [
        {
          "heading_pattern": "技术呈现：[具体技术]+[实现效果]",
          "purpose": "说明采用的具体技术手段以及形成的视觉或舞台效果"
        },
        {
          "heading_pattern": "内容叙事：[文化主题]+[场景表达]",
          "purpose": "说明项目呈现的文化内容、人物故事和典型场景"
        },
        {
          "heading_pattern": "互动体验：[参与方式]+[体验特点]",
          "purpose": "说明观众参与形式、游览方式和沉浸式体验特点"
        }
      ]
    },
    {
      "heading_pattern": "[项目名称]带来哪些文化和产业价值",
      "purpose": "概括项目的文化价值、产业意义和城市影响",
      "subsections": [
        {
          "heading_pattern": "文化价值：[文化资源]+[传承方式]",
          "purpose": "说明项目如何呈现和传播当地文化"
        },
        {
          "heading_pattern": "产业价值：[业态融合]+[发展影响]",
          "purpose": "说明项目对夜间经济、文旅融合和区域发展的作用"
        }
      ]
    },
    {
      "heading_pattern": "[服务信息]+[参与方式]",
      "purpose": "提供活动时间、地点、购票渠道和注意事项"
    }
  ]
}
```

### 6.2 顶层字段

| 路径 | 类型 | 约束 | 语义 |
| --- | --- | --- | --- |
| `schema_version` | int | 必须为 `2` | v2 契约标识 |
| `title_pattern` | string | 去除首尾空白后非空 | 文章标题模式，对应独立返回的文章 `title` |
| `sections` | array | 至少 1 条 | 正文 H2 节点，数组顺序即章节顺序 |

顶层与所有节点均 `extra="forbid"`。旧字段或未知字段必须触发结构校验失败并进入既有 JSON 修正重试。

### 6.3 `sections[]`

| 路径 | 类型 | 约束 | 语义 |
| --- | --- | --- | --- |
| `heading_pattern` | string | 去除首尾空白后非空 | H2 标题模式，不含 Markdown `##` 标记 |
| `purpose` | string | 去除首尾空白后非空 | 本节写作目标，不写未经验证的事实断言 |
| `subsections` | array | 可省略，可为空 | 直属 H3 节点，数组顺序即子章节顺序 |

### 6.4 `sections[].subsections[]`

| 路径 | 类型 | 约束 | 语义 |
| --- | --- | --- | --- |
| `heading_pattern` | string | 去除首尾空白后非空 | H3 标题模式，不含 Markdown `###` 标记 |
| `purpose` | string | 去除首尾空白后非空 | 子节写作目标，不写未经验证的事实断言 |

H3 节点不允许再包含 `subsections` 或其他 children 字段，以固定最大深度。

## 7. 标题与 Markdown 层级语义

`guide_json` 描述结构，不直接保存 Markdown 标记：

| JSON 路径 | 结构语义 | 文章生成约束 |
| --- | --- | --- |
| `title_pattern` | H1 标题模式 | 用于结构化输出字段 `title`；正文不重复 H1 |
| `sections[]` | H2 | 正文按数组顺序生成二级标题 |
| `sections[].subsections[]` | H3 | 仅在存在子节时按数组顺序生成三级标题 |

`heading_pattern` 可以包含方括号、花括号等模板占位表达，但不得带 `#`、`##`、`###`。文章生成必须结合品牌知识与 RAG 事实替换或自然改写占位符，不能把骨架中的示例表达当作品牌事实。

## 8. JSON 与 Markdown 职责边界

### 8.1 JSON 负责

- 标题模式。
- H2/H3 章节层级。
- 各章节目的。

### 8.2 Markdown 负责

- 样本文章共同特征。
- 标题、开头、段落和问答适配建议。
- 每节应覆盖的信息类型。
- 可复用句式。
- 证据与权威数据使用方式。
- `quoted_texts` 对应的被引位置观察。
- 时效性信号、实体和数据呈现方式。
- 应避免的写法。

Markdown 阶段不得依赖已删除的 v1 字段。它必须直接从原始组合上下文、最终 URL 正文、引用元数据和 v2 章节结构中生成完整指导。

## 9. 类型先验

2026-08-18 修订：类型先验 section role 已整体删除（`TYPE_PRIOR_ROLES` / `prior_roles_for` 移除，合成 Prompt 版本升 `skeleton_synthesize_v3`），不再注入 JSON 合成 Prompt。

删除理由：先验是「人写的静态结构猜测」，即使措辞为内部参考也会诱导模型输出与先验趋同的结构；而组合样本是真实被引数据，JSON 阶段应完全由模型从样本归纳 H2/H3 结构。guide_json v2 Schema 本就无 role 字段，删除不影响输出契约。

删除前（v2 保留期间）的内部 role 约束：

- 不进入 v2 JSON。
- 不作为 JSON Schema 枚举。
- 不要求一个 role 对应一个 section。
- 不限制模型根据成功样本调整 H2/H3 数量和标题模式。

## 10. 校验与规范化序列化

服务端只做结构校验：

- JSON 可解析。
- 字段类型正确。
- 必填字段存在。
- 字符串去除首尾空白后非空。
- `sections` 至少一项。
- 未知字段禁止。
- `schema_version` 固定为 2。

不做内容类业务校验，包括因果话术、排名承诺、schema.org、事实正确性或引用率判断。

规范化序列化必须由单一 helper 完成，并同时用于：

1. Markdown 阶段 Prompt 中的已校验 `guide_json`。
2. `ComboResult.guide_json` 和最终数据库持久化。

helper 使用 Pydantic JSON mode 并排除默认值，使默认空 `subsections` 不进入最终 payload。不得在两个调用点分别维护序列化参数。

## 11. Prompt 版本与行为

骨架两阶段合成 Prompt 版本从 `skeleton_synthesize_v1` 升级为 `skeleton_synthesize_v2`，持久化的整数 `prompt_version` 同步从 1 升级为 2。2026-08-18 删除类型先验后再升级为 `skeleton_synthesize_v3`（整数 `prompt_version` 3），标识 JSON 阶段提示词行为变化。2026-08-18 单阶段化后再升级为 `skeleton_synthesize_v4`（整数 `prompt_version` 4），标识「JSON + Markdown 两阶段」改为「单阶段 Markdown 骨架」的提示词行为变化；`Prompt-Version` 文本头已移除，版本仅持久化到产物 `prompt_version`。2026-08-18 抽象化修订后再升级为 `skeleton_synthesize_v5`（整数 `prompt_version` 5）：新增「归纳原则」，要求骨架抽象为可复用写作模板、样本中的具体名称仅以「如××」示例附在要点末尾，防止样本集中于同一对象（如同一景区）时骨架固化为该对象的复盘。同日再升级为 `skeleton_synthesize_v6`（整数 `prompt_version` 6）：「注意」新增引用权重指引——每个 URL 的 `citation_count` / `ai_platform_counts` 本就随清单注入，v6 起显式告知模型引用次数越高、覆盖平台越多代表文章越受 AI 认可，归纳权重可相应放大，低引用样本仅作补充参考。同日再升级为 `skeleton_synthesize_v7`（整数 `prompt_version` 7）：产出契约从「标题模式 + 正文结构」两块扩为三块，新增「## 写法参数」节——组织（整体结构形态 / 开头切入 / 节内展开 / 过渡 / 结尾）、语感（人称视角 / 口语化程度 / 情绪浓度 / 典型句式）、高频词（样本标题与正文反复出现的 5-8 个口语词，避开广告法极限词）、篇幅（全文总字数只给一档，取样本 body_chars 集中区间、明显分档时取主档，含详略分配）；归纳原则新增「写法规律与内容模块同等重要」；「怎么写」从「不写成逐段的写作指导」精确化为「要点必须带可执行写法约束（条目数 / 句式 / 是否给数字与位置），但不写成逐段脚本」，并新增「章节数量与篇幅匹配」约束（轻量篇幅合并相近节、不凑满章节）；URL 清单每篇新增 `body_chars` 正文字数，作为篇幅归纳的数据锚点。配套地，文章生成 system prompt 规则 7 从「按骨架顺序全量生成 H2/H3」软化为「重笔墨章节必须完整覆盖，非核心章节可按骨架篇幅参数裁剪或合并，全文篇幅落在骨架给定区间内；骨架未标注详略或篇幅时按章节顺序完整覆盖」，并把已过时的「按对应 purpose 写作」对齐为「按对应要点写作」。

JSON 阶段提示词必须明确：

- 只输出符合 v2 JSON Schema 的一个 JSON object。
- `title_pattern` 是可复用模式，不复制样本标题。
- `sections` 是 H2，`subsections` 是 H3。
- 没有真实层级依据时不强制拆分 H3。
- 不输出 Markdown 标题标记。
- 不注入类型先验 role（v3 起），H2/H3 结构完全由被引样本归纳。

Markdown 阶段提示词必须明确：

- 基于 v2 标题/H2/H3 逐节组织指导。
- 从原始正文与 `quoted_texts` 独立归纳已从 JSON 删除的详细写法。
- 不得把共同特征表述为已证明的因果关系。

2026-08-18 修订：单阶段化后以上两条「阶段提示词」清单为两阶段时期历史基线；当前单阶段 Markdown 提示词（v5 起）必须额外明确归纳原则——骨架是可复用写作模板，归纳「这类文章普遍怎么写」而非复述样本具体内容；章节标题与要点用信息类型表达；样本中的具体名称（景区、演出、活动、设施、交通线路等）仅以「如××」示例附在要点末尾，不写死为必备内容。v7 起产出契约扩为三块：标题模式、写法参数（组织 / 语感 / 高频词 / 篇幅四条形式参数）、正文结构；写法规律与内容模块同等重要，均为必须归纳的共性。

## 12. 上下文预算占位

2026-08-18 修订：骨架合成单阶段化后不再有 JSON 产出，预算拟合的 `_FIT_GUIDE_JSON` 占位已删除；`fit_urls_to_context_budget` 的两个回调传入同一单阶段 Markdown prompt builder，等价于「单阶段 prompt 不超过预算」的单约束拟合。下方占位要求为两阶段时期的历史基线。

预算拟合发生在真实 JSON 产出前，仍需使用最小合法 `GuideJson` 估算 Markdown 阶段 Prompt 长度。占位 payload 必须：

- 使用 `schema_version=2`。
- 包含非空 `title_pattern`。
- 包含一个 H2。
- 包含一个 H3，以避免系统性低估含三级标题的正常 payload。

本主题不修改预算上限和 URL 淘汰算法。

## 13. 文章生成兼容

2026-08-18 修订：骨架合成单阶段化后 `guide_json` 不再产出，且已确认存量历史 guide 行不再用于生成文章——文章生成上下文的 `guide` 不再携带 `guide_json`，「当前信源文章骨架」段只注入完整 `guide_markdown`，不再按 `schema_version` 分派渲染 sections 摘要，也不再有「（无可用 guide_json 结构）」降级提示。下方 13.1–13.3 为两阶段时期的历史基线描述，仅用于理解存量数据。

文章生成读取数据库中的原始 dict，并按 `schema_version` 分派：

### 13.1 v2 / v3

2026-08-18 修订：`schema_version` 2 与 3 共用同一渲染（v3 额外携带节级 `guidance` 写作要点，可读时随摘要渲染 `；要点：…`；v2 历史数据缺该字段则跳过）。

- 展示并消费 `title_pattern`。
- 按数组索引渲染 H2，例如 `1.`、`2.`。
- 按父子数组索引渲染 H3，例如 `2.1`、`2.2`。
- 同时展示每个节点的 `purpose`。
- 畸形 section/subsection 只跳过该节点，不影响完整 Markdown 指导。

### 13.2 v1

- 保持当前 `order / role / heading_pattern / purpose` 摘要行为。
- 不要求历史数据转换成 v2。

### 13.3 未知或畸形版本

- 不抛出未处理异常。
- 不渲染结构摘要或只渲染可安全识别的内容。
- 始终保留 `guide_markdown`。

## 14. 持久化与迁移

`geo_skeleton_article_guide.guide_json` 已为 JSON 列，v2 不改变列类型、nullable 或索引，因此：

- 不新增 Alembic migration。
- 不批量更新历史行。
- 新成功 guide 保存 v2 payload。
- 历史 v1 guide 继续保持原值。
- `guide_json` 非空且 `guide_markdown` 非空的可用性规则不变。

## 15. 测试要求

### 15.1 Schema

- 合法单层 v2 roundtrip。
- 合法 H2/H3 v2 roundtrip。
- 省略 `subsections` 时内部为空列表、规范化 payload 省略该字段。
- v1、空字符串、空 sections、未知字段和 H4 children 被拒绝。
- JSON Schema 只暴露 v2 字段。

### 15.2 合成

- JSON Prompt 含 v2 Schema 与层级说明，不含 v1 输出字段要求。
- Markdown Prompt 使用规范化 v2 payload。
- 结构修正重试、请求预算和纯文本 Markdown 行为不变。
- 成功结果保存规范化 v2 payload。

### 15.3 Combo

- 预算占位为合法 v2 且含一个 H3。
- 成功 guide 的 `prompt_version=2`、`schema_version=2`。
- 既有抓取、跳过、失败与计数行为不回归。

### 15.4 文章生成

- v2 标题、H2、H3 顺序与 purpose 正确渲染。
- 无 H3 的 H2 正常渲染。
- v1 摘要保持兼容。
- 未知版本和畸形 H3 安全降级，完整 Markdown 仍存在。

## 16. 文档影响

实施完成时必须：

- 将本 SPEC 状态改为“已实施”。
- 回写本 PLAN 实际执行状态和验证结果。
- 更新 `docs/geo-generate/FEATURE_CHANGES.md`，记录变更摘要、影响范围和验证方式。
- 在旧骨架组合 SPEC 的 v1 Schema 章节增加指向本主题的替代说明；不改写旧 PLAN 的历史实施记录。
- 检查本目录命名、`SPEC.md` / `PLAN.md` 齐全及内部相对链接有效。

本主题不改变对外 API，因此不要求更新生成域 API 文档；如果实施中发现 `guide_json` 已通过某个接口直接返回，则必须先补充 API 契约影响评估再继续。

## 17. 验收标准

1. 新合成只接受并持久化 `schema_version=2`。
2. v2 JSON 只包含 `schema_version / title_pattern / sections / subsections / heading_pattern / purpose`。
3. v2 能表达标题、H2 和 H3，不能表达 H4。
4. 叶子 H2 的默认空 `subsections` 不进入最终 payload。
5. Markdown 阶段仍生成完整写作指导，不依赖任何已删除 v1 字段。
6. 文章生成正确消费 v2 标题/H2/H3，并兼容历史 v1。
7. 未知或畸形 JSON 不阻断完整 Markdown 指导。
8. 不新增数据库迁移，不改历史 `guide_json`。
9. Prompt 版本与持久化 `prompt_version` 升级为 2。
10. 相关专项测试、GEO 生成域回归、文档检查与 CodeGraph 同步通过。
