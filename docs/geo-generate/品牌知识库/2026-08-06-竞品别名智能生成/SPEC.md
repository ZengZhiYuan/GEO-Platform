# 竞品别名智能生成 · 规格说明书

> 日期：2026-08-06  
> 状态：已确认（头脑风暴收敛）  
> API 前缀：`/api/geo-generate`

关联文档：

- [`../目标品牌素材与知识库管理/品牌知识库页面功能说明.md`](../目标品牌素材与知识库管理/品牌知识库页面功能说明.md) §9.4 / §12.11
- [`../目标品牌素材与知识库管理/目标品牌素材与知识库管理需求规格说明书_V1.0.md`](../目标品牌素材与知识库管理/目标品牌素材与知识库管理需求规格说明书_V1.0.md)（原「第一版可不实现」；本规格将其收敛为可交付接口）
- [`../2026-08-05-品牌知识库API设计/SPEC.md`](../2026-08-05-品牌知识库API设计/SPEC.md) §2.2 排除「竞品智能生成」；本规格交付后移出
- [`../2026-08-05-素材解析与AI归纳执行器/SPEC.md`](../2026-08-05-素材解析与AI归纳执行器/SPEC.md)（复用生成域 `GenerateLlm`）

## 1. 背景与目标

添加/编辑竞品弹窗在「竞品别名」旁提供「智能生成」。产品确认本能力**仅生成别名建议**：根据当前表单草稿（名称必填，描述/URL 可选）调用生成域 LLM，返回别名列表供前端整表替换表单字段；用户点「确定」后再走既有创建/编辑接口落库。

本规格交付同步预览接口，不落库、不创建向量任务。

## 2. 范围

### 2.1 包含

- `POST /api/geo-generate/projects/{project_id}/competitors/generate-aliases`
- Body：表单草稿 `brand_name`（必填）、`description` / `url`（可选）
- 同步调用生成域 `GenerateLlm`；要求模型输出 JSON 字符串数组；服务端规范化后返回
- 提示词：`services/prompts.py` 新增别名生成 system / user 构建函数
- 项目租户校验（`ensure_project_tenant_access`）
- 单测（Fake LLM）与 API 文档 / FEATURE_CHANGES（实现时）

### 2.2 不包含

- 生成竞品描述、URL、图片
- 写 `geo_competitor_kb` / `geo_brand` / `geo_brand_alias`
- 创建 `geo_brand_kb_task` 或任何异步轮询
- 规则引擎兜底或静默降级（LLM/解析失败必须显式失败）
- 前端实现（含加载态文案）；本规格只约定前端应**整表替换**别名字段

### 2.3 与既有竞品 API 的关系

| 能力 | 既有创建/编辑 | 本接口 |
| --- | --- | --- |
| 入口 | 弹窗「确定」 | 弹窗「智能生成」 |
| 落库 | 写 Brand + KB，可建向量任务 | **不写库** |
| 输入 | 完整竞品字段（含 `url` 必填） | 草稿：`brand_name` 必填，其余可选 |
| 输出 | `CompetitorDetail` | `{ "aliases": string[] }` |

## 3. 决策记录（产品确认）

| 决策 | 结论 |
| --- | --- |
| 落库时机 | 仅预览建议；确定后走既有 POST/PUT |
| 输入 | `brand_name` 必填；`description` / `url` 可选增强 |
| 已有别名 | 前端整表替换（后端不接收也不合并旧别名） |
| 生成方式 | 生成域 `GenerateLlm`（方案：同步 + JSON 数组） |
| 路由 | `POST .../competitors/generate-aliases`（固定路径，须注册在动态 `{competitor_brand_id}` 之前） |
| 是否需已有竞品 ID | 否（添加/编辑均可用） |
| 失败策略 | 配置缺失 / 调用失败 / 不可解析 / 规范化后为空 → 业务错误，不返回部分脏数据 |

## 4. 接口契约

统一响应外壳与鉴权与其它 geo-generate 接口相同（`require_api_auth`、`ensure_project_tenant_access`；跨租户/不可见项目 → `40400`）。

### 4.1 智能生成竞品别名

| 项目 | 说明 |
| --- | --- |
| 接口名称 | 智能生成竞品别名 |
| 请求方式 | `POST` |
| 接口路径 | `/api/geo-generate/projects/{project_id}/competitors/generate-aliases` |

**Path：**

| 参数 | 类型 | 说明 |
| --- | --- | --- |
| `project_id` | integer | `≥ 1` |

**Body：**

| 字段 | 类型 | 必填 | 规则 |
| --- | --- | --- |
| `brand_name` | string | 是 | strip 后长度 1–255 |
| `description` | string \| null | 否 | strip 后空视为 `null`；非空时长度 1–500 |
| `url` | string \| null | 否 | 省略或 `null` 允许；若提供须为合法 `http`/`https` URL（与创建接口同级校验） |

禁止未声明额外字段（`extra=forbid`）。

**成功 `data`：**

```json
{
  "aliases": ["杭州西湖", "西湖景区", "西湖"]
}
```

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `aliases` | string[] | 规范化后的建议别名；至少 1 个，至多见 §5.3；顺序即展示顺序 |

### 4.2 错误码

| code | HTTP | 说明 |
| --- | --- | --- |
| `40400` | 200 或项目统一约定 | 项目不可见 / 跨租户 |
| `422` | 422 | Body 校验失败（空名称、描述超长、非法 URL 等） |
| `50340` | 503 | 生成域 LLM 未配置（`GEO_GENERATE_LLM_*` 缺失） |
| `50341` | 503 | LLM 调用失败、输出不可解析为字符串数组、或规范化后别名为空 |

不复用 `42212`（那是用户提交别名含逗号等格式错误）；本接口对模型输出中的非法项**丢弃**，仅当最终列表为空时升为 `50341`。

## 5. 执行链路

```text
POST .../generate-aliases
  → 短读：ensure_project_tenant_access(project_id)
  → 结束读事务（不得在开放 DB 事务内调 LLM）
  → [事务外] 组装 prompts → GenerateLlm.generate_text
  → [事务外] 解析 JSON 数组 → 规范化（§5.3）
  → 成功：返回 { aliases }
  → 失败：50340 / 50341（不写库）
```

### 5.1 Prompt 约束

- System：竞品别名助手；只输出 JSON 字符串数组；别名须为常见简称/别称/口语写法；不得编造与名称/描述明显无关的实体；不得输出解释或 Markdown 围栏外的废话（实现可容错剥离围栏）。
- User：包含 `brand_name`；若有 `description` / `url` 则附带；要求 3–8 个互不重复的短别名；**不得**包含与 `brand_name` 完全相同的项；单项不得含英文逗号 `,`。

提示词常量与 `build_competitor_alias_user_prompt(...)` 放在 `backend/app/geo_generate/services/prompts.py`。

### 5.2 LLM 输出解析

1. 取 `generate_text` 返回的字符串，strip。
2. 若被 \`\`\` / \`\`\`json 代码围栏包裹，剥除围栏只保留内部文本。
3. `json.loads`；根类型必须为 `list`；元素必须为 `str`（非 str 的元素丢弃）。
4. 解析异常、根非 list → `50341`。

### 5.3 服务端规范化（确定性）

对解析得到的字符串列表依次处理，得到最终 `aliases`：

1. `strip`；空串丢弃。
2. 含英文逗号 `,` 的项丢弃。
3. 与 `brand_name`（已 strip）**全等**的项丢弃。
4. 长度 > 64 的项丢弃。
5. 保序去重（大小写敏感，与现有 `normalize_aliases` 一致）。
6. 截断至最多 **8** 个。
7. 若结果为空 → `50341`。

规范化**不**抛 `42212`；非法项静默丢弃。

### 5.4 配置与超时

- 复用 `GEO_GENERATE_LLM_BASE_URL` / `API_KEY` / `MODEL` / `TIMEOUT_SECONDS`。
- `GenerateLlmNotConfiguredError` → `50340`。
- 其它 `GenerateLlmError` 与上游异常 → `50341`（`message` 受控，不回传密钥或完整上游堆栈）。

## 6. 数据与依赖

- 读：仅项目租户校验（`geo_monitoring` 项目可见性）；不读竞品 KB。
- 写：无。
- 复用：`get_generate_llm`、`GenerateLlm`、`ensure_project_tenant_access`、竞品 router 注册位（与 `sync` 同属固定路径段）。

## 7. 前端约定（非后端落库）

- 点击「智能生成」前：至少已填竞品名称。
- 请求进行中：按钮 loading，避免重复提交。
- 成功：用返回的 `aliases` **整表替换**别名字段（逗号拼接展示与现表单一致）。
- 失败：展示接口 `message`，不改动现有别名。
- 「确定」仍调用既有创建/编辑；未点确定不落库。

## 8. 测试验收

- 仅 `brand_name` → Fake LLM 返回合法 JSON 数组 → `aliases` 规范化正确
- 附带 `description` / `url` → user prompt 含对应字段（可通过 Fake 捕获参数断言）
- LLM 输出含与名称全等项、含逗号项、超长项 → 被丢弃；其余保留
- LLM 输出带 \`\`\`json 围栏 → 仍可解析
- 规范化后为空 → `50341`
- LLM 抛错 → `50341`；库表竞品行数不变
- LLM 未配置 → `50340`
- 跨租户 → `40400`
- Body 缺名称 / 非法 URL → `422`
- 不创建 `BrandKbTask`；不插入/更新 `CompetitorKb`

## 9. 文档交付（实现时）

- 本目录 `SPEC.md` / `PLAN.md`
- 更新 [`../2026-08-05-品牌知识库API设计/SPEC.md`](../2026-08-05-品牌知识库API设计/SPEC.md)：§2.2 移除「竞品智能生成」排除；竞品路由表登记本接口
- 更新 [`../../API接口文档.md`](../../API接口文档.md) 竞品章与接口计数
- 更新 [`../../FEATURE_CHANGES.md`](../../FEATURE_CHANGES.md)
- 按需重导 `docs/geo-generate/apifox/geo-generate.openapi.json`
- 可选：页面功能说明 §9.4 / §12.11 标注已收敛规则并链到本 SPEC
