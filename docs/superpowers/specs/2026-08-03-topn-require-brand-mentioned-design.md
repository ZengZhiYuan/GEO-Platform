# Top1/3/10 提及率等排名类指标：品牌被提及前置校验

日期：2026-08-03
状态：已确认（用户逐节批准）
分支：dev-restructure/zzy-restructure_all_schema_and_service_logic

## 1. 背景与问题

品牌 Top N 提及率（`brand_top1/3/10_mention_rate`）的计算当前存在一个不变量缺失：

`resolve_brand_rank`（`backend/app/geo_monitoring/analysis/metrics.py`）在 `rank_source == molizhishu`
分支直接返回 provider 的 `effective_rank`，**不检查 `is_mentioned`**；而本地分支只对
`is_mentioned and first_position is not None` 的品牌给出排名。两条排名来源行为不对称。

该情况在真实数据中可复现：`AnswerBrandResult.is_mentioned` 仅来自本地文本匹配
（`services/collection.py` 的 `match_brands_in_text`），而 `effective_rank` 来自 provider
榜单（allRankings / competitorRankings，可包含文本未命中的品牌）。`build_brand_mentions`
（`analysis/provider_rankings.py`）按 brand_id 无条件注入 effective_rank，因此
"文本未提及 + provider 排名" 的组合会真实出现，并被计入 Top N 分子、平均提及排名与
排名竞争力。既有测试 `test_collection_contract.py::test_molizhishu_metrics_use_provider_effective_rank_without_local_fallback`
固化了该行为（正文不含品牌 + provider 排名 2 → Top3 分子 = 1）。

问题：指标名称为「提及率」，文本完全未提及的品牌被计入分子不可解释；且 molizhishu
与本地两条口径不一致。

## 2. 目标与语义定义

**新口径（用户确认：仅文本匹配，严格口径）：**

> Top N 提及率 = 「品牌被提及（本地文本匹配 `is_mentioned=True`）且排名 ≤ N」的回答数 / 有效回答数

- molizhishu 下 provider 排名（`effective_rank`）**只提供排名值，不构成"提及"证据**；
  文本未提及的品牌即使 provider 给出第 1 名也不计入分子。
- 该约束**统一作用于所有排名类指标**（用户确认在排名读取层统一修复）：
  Top1/3/10 提及率、平均提及排名、排名竞争力得分、Prompt 竞争力行（competitors.py）。
- 排名来源选择不变：molizhishu 仍只用 `effective_rank`，不回退本地 `first_position`；
  本地仍用 `first_position` 相对排名。

## 3. 现状证据

| 位置 | 现状 |
| --- | --- |
| `metrics.py:resolve_brand_rank`（molizhishu 分支） | 不检查 `is_mentioned`，直接返回 `effective_rank` |
| `metrics.py:_local_relative_rank`（本地分支） | 已要求 `is_mentioned and first_position is not None` |
| `services/collection.py:2801-2822` | `AnswerBrandResult.is_mentioned` 仅来自本地文本匹配 |
| `analysis/provider_rankings.py:318-339` | `build_brand_mentions` 按 brand_id 无条件注入 effective_rank |
| `test_collection_contract.py:918-971` | 固化"未提及 + provider 排名 2 → Top3=1"（需反转） |
| `docs/API接口文档.md:3387` | "目标品牌相对排名 ≤10 的有效回答占比"，未写"被提及"前提 |

`resolve_brand_rank` 全部消费者：`compute_brand_rank_rate`（Top1/3/10）、
`compute_average_mention_rank`、`compute_rank_competitiveness`（brands.py）、
`compute_prompt_competitiveness_rows`（competitors.py）。

## 4. 方案与权衡

| 方案 | 做法 | 结论 |
| --- | --- | --- |
| A. 排名读取层加提及门槛（**选定**） | 在 `resolve_brand_rank` molizhishu 分支检查 `is_mentioned` | 单点修复，所有排名类消费者自动继承；与本地分支天然对称 |
| B. 各分子条件分别加检查 | 每个指标各自加 `is_mentioned` | 3-4 个修改点，未来新增指标易漏，口径漂移风险高 |
| C. DTO 注入层过滤 | `build_brand_mentions` 对未提及品牌不注入 effective_rank | 语义隐式，其他构造路径会绕过 |

## 5. 实现设计

### 5.1 代码修改（单点）

`backend/app/geo_monitoring/analysis/metrics.py` `resolve_brand_rank` molizhishu 分支：

```python
def resolve_brand_rank(answer: AnswerInput, brand_id: int) -> int | None:
    if answer.rank_source == RANK_SOURCE_MOLIZHISHU:
        for mention in answer.brand_mentions:
            if mention.brand_id == brand_id:
                if not mention.is_mentioned:
                    return None          # 新增：未提及无排名
                return mention.effective_rank
        return None
    return _local_relative_rank(answer, brand_id)
```

本地分支与其它文件无需修改；所有消费方自动生效。

### 5.2 快照版本 bump

`backend/app/geo_monitoring/analysis/scopes.py` `CALCULATION_VERSION` **2 → 3**。

理由：指标分子口径变化，新旧快照不可直接对比。聚合路径只接受当前版本快照，v2 快照
将触发整组 Answer 重算（既有机制），无需历史数据迁移。需同步更新硬编码
`calculation_version: 2` 的测试与审计脚本（见 6.3）。

## 6. 测试计划（Red-Green TDD）

先改测试证明旧行为失败，再改实现。

### 6.1 反转既有用例

`test_collection_contract.py::test_molizhishu_metrics_use_provider_effective_rank_without_local_fallback`：

- 正文不含品牌 + provider 排名 2 → `top3.numerator` 从 `1` 改为 `0`；
- 用例改名并加注释说明新语义；
- 同夹具补充反例：正文**提及**目标品牌（如"推荐目标品牌"）且 provider 排名 2 →
  Top3 计入、Top1 不计入，保证"排名仍然生效"不被误伤。

### 6.2 新增纯函数用例

- molizhishu：`is_mentioned=False + effective_rank ≤ N` → Top1/3/10 分子 0；
- 同一数据下 `compute_average_mention_rank` 返回 `None`，
  `compute_rank_competitiveness.observation_count` 不含该回答；
- `compute_prompt_competitiveness_rows` 中未提及品牌的 rank 字段为 `None`；
- 本地口径回归（既有用例已覆盖，保持不变）。

### 6.3 版本相关更新

- `test_scopes.py` `CALCULATION_VERSION == 2` 断言改 `3`；
- 涉及快照重算触发类用例的 `"calculation_version": 2` 批量更新为 `3`；
- `test_audit_period_fact_coverage.py` 的 `"calculation_version": 2` 同步更新。

### 6.4 验证命令

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\geo_monitoring
```

## 7. 文档与契约影响

- 新增 `docs/change-notes/2026-08-03-topn-require-brand-mentioned.md`：记录口径变化
  （Top1/3/10、平均提及排名、排名竞争力、Prompt 竞争力统一要求"先提及后排名"）、
  API 文档定义需补充"被提及"前提、快照版本 2→3、测试与重算影响。
- 总文档 `docs/API接口文档.md` 与原型映射按 AGENTS.md 规则**不在功能分支直接修改**，
  留待集成分支同步 change-note。
- 前端 / 报告：schema 不变，仅 molizhishu 场景数值收紧，无需前端改动。

## 8. 明确不在范围

- **Observation 管线**（`services/fact_normalization.py` 的
  `is_mentioned = match OR provider观测`）不改：那是观测视图的品牌事实标记；指标层
  `BrandMentionInput.is_mentioned` 来自文本匹配，严格口径在指标纯函数层生效即可。
- **molizhishu 排名来源选择**（不回退本地 first_position）不变。
- 不做历史数据迁移（快照版本机制自动重算）。
- 不引入新指标、不改 schema、不加表。

## 9. 成功标准

1. 反转用例与新增用例先红后绿；
2. `CALCULATION_VERSION = 3` 生效，聚合重算路径测试通过；
3. `backend\tests\geo_monitoring` 全量通过；
4. change-note 齐全，`git status` 与 diff 无无关改动。
