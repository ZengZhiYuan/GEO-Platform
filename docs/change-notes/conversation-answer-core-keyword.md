# AI 对话答案详情补齐核心词

## 变更摘要

AI 对话主表原本已返回 Prompt 关联的核心词，但答案详情响应遗漏了同一字段，导致详情弹窗即使数据库存在核心词也只能显示 `-`。本次统一补齐答案详情契约，不改变核心词数据模型或既有匹配口径。

## 接口契约

以下接口的答案详情对象新增两个可空字段：

- `GET /api/geo-monitoring/answers/{answer_id}`
- `GET /api/geo-monitoring/answers?answer_ids=...`
- `GET /api/geo-monitoring/projects/{project_id}/conversation-questions/{prompt_id}/answers`

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `core_keyword_id` | integer/null | Prompt 关联且有效的核心词 ID |
| `core_keyword` | string/null | 核心词文本 |

字段来源固定为 `Prompt.core_keyword_id -> CoreKeyword.keyword`，不从问题文本或回答内容推断。Prompt 未关联核心词，或关联的核心词已软删除时，两个字段均返回 `null`。该变化只新增可空响应字段，对旧客户端向后兼容。

批量答案接口对 Prompt 和核心词均采用批量加载，不按答案逐条查询。

## 前端影响

详情弹窗推荐使用以下显示优先级，以兼容尚未升级的后端：

```ts
const coreKeyword = detail.core_keyword ?? selectedRow.core_keyword ?? "-";
```

`core_keyword_id` 使用相同优先级。当前仓库的 `frontend/src` 不包含截图所示 AI 对话详情组件，因此本分支不修改 `frontend/dist`；该兜底需在对应前端源码仓库实施。

## 测试

- `backend/tests/geo_monitoring/test_answer_export_api.py`
  - 单答案详情返回核心词。
  - 批量答案详情返回核心词且保持请求顺序。
  - 同问题多平台答案详情返回核心词。
  - 未关联核心词时返回 `null`。
  - 核心词已软删除时返回 `null`。

## 配置与部署影响

- 无数据库迁移。
- 无 Nacos 配置变化。
- 无 `.env` 变化。
- 后端发布后即可为新旧前端提供兼容字段；前端兜底可独立滚动发布。

## 集成说明

合入 `test` 时请同步：

- `docs/API接口文档.md`
- `docs/原型功能_API映射整合精简版.md`
- `docs/change-notes/_integration-log.md`
