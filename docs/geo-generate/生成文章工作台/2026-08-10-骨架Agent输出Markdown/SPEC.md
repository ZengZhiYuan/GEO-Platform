# 骨架 Agent 输出 Markdown SPEC

> 日期：2026-08-10
> 状态：已实施
> 实施计划：[PLAN.md](./PLAN.md)
> 前置主题：[信源文章骨架分析 SPEC](../2026-08-09-信源文章骨架分析/SPEC.md)
> 关联代码：
>
> - `backend/app/geo_generate/agents/skeleton_agent.py`
> - `backend/app/geo_generate/agents/skeleton_prompts.py`
> - `backend/app/geo_generate/services/skeleton_pipeline.py`
> - `backend/app/geo_generate/models.py`（`geo_skeleton_article_guide.guide_markdown`）
> - Alembic `geo_generate_0008`（删 `guide` / `evidence_summary`）

## 1. 文档目标

将 Stage C 骨架 Agent 的最终产出从「LangGraph `response_format=SkeletonAgentOutput` 严格 JSON + 分列存储」改为**一份 Markdown 分析文本**：

- 给人阅读（工作台 / 运营对照）
- 也可直接作为后续文章生成 Prompt 的文本输入（不要求程序解析章节）

本主题同时删除表字段 `guide`（JSON）与 `evidence_summary`，改为单一字段 `guide_markdown`。

## 2. 已确认决策

| # | 决策 |
| --- | --- |
| D1 | 最终产出仅为 **一份 Markdown**；不再要求 JSON schema 输出 |
| D2 | Markdown **正文结构由模型自由组织**；Prompt 只固定任务目标、硬性要求与分析维度，不规定强制大纲标题 |
| D3 | 用途同时覆盖人读与后续生成 Prompt 文本输入 |
| D4 | 落库新增 `guide_markdown`（TEXT）；**删除** `guide`、`evidence_summary`（不做双写兼容） |
| D5 | Agent **去掉** `response_format=SkeletonAgentOutput`；成功时取 messages 中**最后一条非空助手文本**为 Markdown |
| D6 | 抓取台账完整性、步数预算、`incomplete_fetch_attempts` / `all_urls_fetch_failed` / `agent_error` 语义保持不变 |
| D7 | 台账齐全且至少一条抓取成功后，若助手文本为空或不可用：在剩余步数内追加**一次**续写修正；仍失败 → `skip_reason=invalid_output` |
| D8 | 提升 `SKELETON_PROMPT_VERSION`（`1 → 2`），与旧 JSON Prompt 区分 |
| D9 | 删除 `SkeletonAgentOutput` 及相关 schema 测试职责；发布候选投影仍只读 guide 元数据（域名/类型/引用计数），不依赖 Markdown 正文结构 |
| D10 | 不在本主题做工作台 UI；不改 Stage A/B；不改分类复用 |

## 3. 交付边界

### 3.1 纳入

| 项 | 说明 |
| --- | --- |
| Prompt | 系统/用户/续跑/修正提示改为 Markdown 终稿约定 |
| Agent | 取消 structured response；抽取最后助手文本；空文走一次修正 |
| 落库 | `guide_markdown`；pipeline `_guide_row` / repository / ORM |
| Migration | 加列、迁空（无旧数据迁移义务）、删旧列 |
| 测试 | Agent / pipeline / repository / 删除 JSON schema 测 |
| 文档 | 本目录 SPEC/PLAN；回改骨架分析 SPEC §7/§8；实施后 `FEATURE_CHANGES.md` |

### 3.2 明确不做

- 不规定强制 Markdown 大纲（H2 清单等）
- 不保留 `guide` / `evidence_summary` 双写或读旧逻辑
- 不做 JSON→MD 历史数据转换（开发库旧行随删列作废）
- 不改 fetch 工具、DoH、Playwright 行为
- 不改前端与监测侧总文档

## 4. 数据流（Stage C 变更点）

```text
组合 Agent（无 response_format）
  → 多轮 fetch_url（台账不变）
  → 台账仍有 missing → 追加 missing prompt 续跑
  → 台账齐全且 succeeded==0 → skipped/all_urls_fetch_failed
  → 台账齐全且 succeeded>=1
        → 取最后非空助手文本为 markdown
        → 非空 → succeeded，落库 guide_markdown
        → 空且剩余步数>0 且未修正过 → 追加「请输出完整 Markdown」续跑一次
        → 仍空 → skipped/invalid_output
  → 其它异常 → skipped/agent_error:<摘要>
```

## 5. Prompt 契约

### 5.1 系统提示（实施时写入 `skeleton_prompts.py`）

保留原背景、任务、工具说明、硬性要求 1–3/5、分析维度；将原「输出 schema」整段替换为：

```text
# 硬性要求（续）
4. 全部 URL 均已调用 fetch_url 后，最终只输出一份 Markdown 分析文档；不要输出 JSON，不要输出与分析无关的寒暄或工具调用说明。
5. 骨架与写作建议必须仅基于 ok=true 的抓取内容和已给出的引用数据；不得凭空泛化；不得把共同特征表述为已证明的因果关系。

# 最终输出
直接输出一份 Markdown 文档即可。结构自行组织，但内容应覆盖：被引文章共同特征、可复用的标题/结构/写法建议、对后续写稿有用的注意点与应避免写法。分析过程通过多轮工具调用完成，不要把逐步思考写入最终 Markdown。
```

（`{site_name}` / `{domain}` / `{article_type_name}` 填充规则不变。）

### 5.2 用户提示

URL 清单与组合汇总保持不变；末尾硬性要求改为：抓取齐全后输出完整 Markdown，勿输出 JSON。

### 5.3 续跑 / 修正

- missing URLs：要求继续 `fetch_url`，完成后给出 Markdown 终稿（不再提 schema）。
- 空输出修正：明确要求「只输出完整 Markdown 正文，不要 JSON、不要解释你无法输出的原因以外的寒暄」。

## 6. Agent 与落库契约

### 6.1 `ComboResult`

```text
status: succeeded | skipped
skip_reason: str | None
markdown: str | None          # 取代原 output: SkeletonAgentOutput
fetch_summary: FetchSummary
```

### 6.2 文本抽取规则

1. 从 `ainvoke` 返回的 `messages` 自后向前找助手消息；
2. `content` 为 `str` 则 strip；为 list（content blocks）则拼接其中 `type==text` 的文本再 strip；
3. 得到非空字符串即为候选 Markdown；否则视为空。
4. 不解析、不强制校验 Markdown 标题层级。

### 6.3 表 `geo_skeleton_article_guide`

| 变更 | 说明 |
| --- | --- |
| + `guide_markdown` | TEXT NULL；`status=succeeded` 时必须为非空文本 |
| − `guide` | 删除 JSON 列 |
| − `evidence_summary` | 删除 TEXT 列 |

其余列（run/project/domain/type/status/skip_reason/fetch_* / model_name / prompt_version 等）不变。`prompt_version` 写 `SKELETON_PROMPT_VERSION`（新值 `2`）。

### 6.4 成功落库

- `status=succeeded` → `guide_markdown=<文本>`，`skip_reason=NULL`
- `status=skipped` → `guide_markdown=NULL`，带 `skip_reason`

## 7. 模块落点

| 层 | 文件 | 职责 |
| --- | --- | --- |
| Prompts | `agents/skeleton_prompts.py` | Prompt v2；去掉 JSON schema |
| Agent | `agents/skeleton_agent.py` | 无 `response_format`；MD 抽取与一次空文修正 |
| Pipeline | `services/skeleton_pipeline.py` | `_guide_row` 写 `guide_markdown` |
| ORM / Repo | `models.py` / `repositories/skeleton.py` | 字段与 insert |
| Schema | `schemas/skeleton.py` | 删除 Agent 输出模型（若文件无其它用途则删文件） |
| Migration | Alembic `geo_generate_0008_...` | 加 `guide_markdown`，删旧两列 |
| Tests | `tests/geo_generate/skeleton/` | Agent/pipeline/repo；删除 JSON schema 用例 |
| Docs | 本目录、骨架分析 SPEC、`FEATURE_CHANGES.md`（实施后） | |

## 8. 验收标准

- Stage C 成功组合：`guide_markdown` 非空；`guide` / `evidence_summary` 列不存在
- Agent 不再使用 `response_format=SkeletonAgentOutput`；不再因 `[]` / JSON schema 校验把结构问题误标为与抓取无关的难排查路径（空文走 `invalid_output`）
- 抓取失败类 skip_reason 行为与现网一致
- 发布候选接口行为不回归（不读 guide 正文）
- 自动化测试覆盖：成功抽 MD、空文一次修正后成功、仍空 → `invalid_output`、missing URL 续跑文案不再提 schema
- migration 可 upgrade；SQLite 测试可用

## 9. 文档回改

| 文档 | 变更 |
| --- | --- |
| `2026-08-09-信源文章骨架分析/SPEC.md` | §7.1/7.3/7.5 与 §8.3 改为 Markdown 产出；增加决策指针指向本主题 |
| `docs/geo-generate/FEATURE_CHANGES.md` | **实施完成时**追加变更条目 |

## 10. 非目标与后续

- 若后续需要程序化字段，另立主题从 Markdown 抽取或恢复轻量结构，不在本主题预埋
- 工作台展示 Markdown 渲染另立前端主题
