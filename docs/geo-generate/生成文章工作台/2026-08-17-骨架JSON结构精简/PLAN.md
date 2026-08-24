# 骨架 JSON v2 结构精简 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 将新骨架合成契约升级为只描述标题、H2 和 H3 的 `guide_json` v2，并让文章生成在不迁移历史数据的前提下双读 v1/v2。

**Architecture:** `skeleton_guide_schema.py` 是 v2 结构与规范化序列化的单一事实来源；JSON/Markdown 两阶段合成共用同一规范化 payload，combo 只负责预算占位和持久化接线。文章生成按 `schema_version` 分派渲染，v2 输出标题/H2/H3 摘要，v1 保留现有行为，未知或畸形版本降级到完整 Markdown 指导。

**Tech Stack:** Python 3、Pydantic v2、SQLAlchemy JSON 列、pytest、现有 `GenerateLlm` 结构化输出与纯文本接口。

## Global Constraints

- 新写契约固定为 `schema_version=2`；新合成 Schema 不接受 v1。
- 最大标题深度固定为 H3；不支持 H4 或递归 children。
- `title_pattern`、H2/H3 的 `heading_pattern` 与 `purpose` 去除首尾空白后必须非空。
- `sections` 至少一项；数组顺序是唯一顺序来源，不新增 `order`。
- v2 不包含 `role`、`fill`、`citation_hotspot`、`dropped_from_prior`、`overall_fill_guidance`、`source_observations`。
- 类型先验 role 只作为合成 Prompt 内部参考，不进入 v2 JSON。
- Markdown 阶段直接从原始正文、引用元数据、`quoted_texts` 和 v2 结构归纳完整写作指导。
- 历史 v1 不迁移、不回填；文章生成必须双读 v1/v2。
- 不新增 Alembic migration，不修改 Stage A/B、task 生命周期、URL 选择、抓取、预算上限和 LLM 重试机制。
- 所有后端 Python 与 pytest 命令使用 `backend/.venv/bin/python`，单次测试命令超时固定为 60 秒。
- 当前工作树存在未提交改动；只逐块修改本计划列出的内容，不覆盖或整理无关改动。
- 未经用户明确要求，不执行 git commit、分支切换、合并、推送或 PR 操作。

---

## 1. 文件结构与职责

| 文件 | 变更 | 职责 |
| --- | --- | --- |
| `backend/app/geo_generate/services/skeleton_guide_schema.py` | 修改 | v2 Pydantic 模型、JSON Schema 导出、规范化序列化单一事实来源 |
| `backend/app/geo_generate/services/prompts.py` | 修改 | 合成 Prompt v2、JSON/Markdown 阶段层级语义、规范化 payload 注入 |
| `backend/app/geo_generate/services/skeleton_synthesize.py` | 修改 | 成功结果使用统一 v2 序列化 helper |
| `backend/app/geo_generate/services/skeleton/combo_execution.py` | 修改 | 预算拟合 v2 占位骨架、持久化 prompt version=2 |
| `backend/app/geo_generate/services/article_generation/prompt.py` | 修改 | v1/v2 双读与标题/H2/H3 摘要渲染 |
| `backend/tests/geo_generate/skeleton/test_skeleton_guide_schema.py` | 重写 | v2 Schema、未知字段、深度和序列化契约 |
| `backend/tests/geo_generate/skeleton/test_skeleton_synthesize.py` | 修改 | v2 JSON/Markdown Prompt、修正重试与结果序列化 |
| `backend/tests/geo_generate/skeleton/test_combo_execution.py` | 修改 | v2 占位、成功持久化和 prompt version |
| `backend/tests/geo_generate/test_article_generation_prompt.py` | 修改 | v2 H1/H2/H3、v1 兼容、畸形数据降级 |
| `docs/geo-generate/生成文章工作台/2026-08-13-骨架组合程序提取与结构化合成/SPEC.md` | 实施完成时修改 | 标注 v1 Schema 已被本主题 v2 替代 |
| `docs/geo-generate/FEATURE_CHANGES.md` | 实施完成时修改 | 记录实际功能变化、影响范围和验证证据 |
| 本目录 `SPEC.md` / `PLAN.md` | 实施完成时回写 | 状态、实际偏差和验证结果 |

`backend/app/geo_generate/models.py`、Alembic、仓储 JSON 列和 API 路由不应修改。`test_article_generation_context.py`、`test_article_generation_pipeline.py`、Repository/model 的纯 JSON roundtrip 测试只作为回归运行，现有 v1 fixture 保留以覆盖历史数据，不得机械替换所有 `schema_version=1` fixture。

## Task 1: 建立 `guide_json` v2 Schema 与规范化序列化

**Files:**

- Modify: `backend/app/geo_generate/services/skeleton_guide_schema.py`
- Rewrite: `backend/tests/geo_generate/skeleton/test_skeleton_guide_schema.py`

**Interfaces:**

- Produces: `GuideSubsection(BaseModel)`，字段为 `heading_pattern: NonEmptyStr`、`purpose: NonEmptyStr`。
- Produces: `GuideSection(BaseModel)`，字段为 `heading_pattern: NonEmptyStr`、`purpose: NonEmptyStr`、`subsections: list[GuideSubsection]`。
- Produces: `GuideJson(BaseModel)`，字段为 `schema_version: Literal[2]`、`title_pattern: NonEmptyStr`、`sections: list[GuideSection]`。
- Produces: `dump_guide_json(guide: GuideJson) -> dict[str, Any]`，统一使用 JSON mode 并排除默认空 `subsections`。
- Preserves: `guide_json_schema_for_prompt() -> dict[str, Any]`。

- [ ] **Step 1: 将测试 fixture 改为完整 v2，并添加层级与精简序列化断言**

```python
def _valid_payload() -> dict:
    return {
        "schema_version": 2,
        "title_pattern": "{主题}+{价值}",
        "sections": [
            {
                "heading_pattern": "为什么选择{主题}",
                "purpose": "概括核心价值",
            },
            {
                "heading_pattern": "{主题}有哪些亮点",
                "purpose": "概括核心亮点",
                "subsections": [
                    {
                        "heading_pattern": "技术呈现：{技术}+{效果}",
                        "purpose": "说明技术和实现效果",
                    }
                ],
            },
        ],
    }


def test_valid_v2_roundtrip_and_compact_dump():
    model = GuideJson.model_validate(_valid_payload())
    payload = dump_guide_json(model)
    assert payload["schema_version"] == 2
    assert payload["title_pattern"] == "{主题}+{价值}"
    assert "subsections" not in payload["sections"][0]
    assert payload["sections"][1]["subsections"][0]["purpose"] == "说明技术和实现效果"
```

- [ ] **Step 2: 添加拒绝 v1、旧字段、空字符串、空 sections 和 H4 的测试**

```python
@pytest.mark.parametrize("bad_version", [0, 1, 3, "2"])
def test_schema_version_must_be_two(bad_version):
    payload = _valid_payload()
    payload["schema_version"] = bad_version
    with pytest.raises(ValidationError):
        GuideJson.model_validate(payload)


@pytest.mark.parametrize(
    "legacy_field",
    ["order", "role", "fill", "citation_hotspot", "dropped_from_prior"],
)
def test_v1_section_fields_rejected(legacy_field):
    payload = _valid_payload()
    payload["sections"][0][legacy_field] = "legacy"
    with pytest.raises(ValidationError):
        GuideJson.model_validate(payload)


def test_h4_children_rejected():
    payload = _valid_payload()
    payload["sections"][1]["subsections"][0]["subsections"] = []
    with pytest.raises(ValidationError):
        GuideJson.model_validate(payload)
```

同时覆盖：缺少 `title_pattern` / `sections`、空白 `title_pattern` / `heading_pattern` / `purpose`、顶层未知字段、H2/H3 未知字段、`sections=[]`。

- [ ] **Step 3: 添加 JSON Schema 导出断言**

```python
def test_guide_json_schema_for_prompt_exports_v2_only():
    schema = guide_json_schema_for_prompt()
    props = schema["properties"]
    assert set(props) == {"schema_version", "title_pattern", "sections"}
    assert props["schema_version"].get("const") == 2 or 2 in props["schema_version"].get("enum", [])
    schema_text = json.dumps(schema, ensure_ascii=False)
    assert "subsections" in schema_text
    for removed in ("overall_fill_guidance", "source_observations", "citation_hotspot", "dropped_from_prior"):
        assert removed not in schema_text
```

- [ ] **Step 4: 运行 RED，确认当前 v1 Schema 拒绝新 fixture**

```bash
backend/.venv/bin/python -m pytest -v --timeout=60 \
  backend/tests/geo_generate/skeleton/test_skeleton_guide_schema.py
```

Expected: FAIL，至少包含 `schema_version`、字符串 `title_pattern` 或 `subsections` 不符合当前 v1 模型的校验错误。

- [ ] **Step 5: 用最小实现替换 v1 模型并增加序列化 helper**

```python
class GuideSubsection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    heading_pattern: NonEmptyStr
    purpose: NonEmptyStr


class GuideSection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    heading_pattern: NonEmptyStr
    purpose: NonEmptyStr
    subsections: list[GuideSubsection] = Field(default_factory=list)


class GuideJson(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[2]
    title_pattern: NonEmptyStr
    sections: Annotated[list[GuideSection], Field(min_length=1)]


def dump_guide_json(guide: GuideJson) -> dict[str, Any]:
    return guide.model_dump(mode="json", exclude_defaults=True)
```

删除 v1 的 `TitlePattern`、`Fill`、`CitationHotspot`、order validator 和 `SECTION_ROLES` import；更新模块文档与 `__all__`。

- [ ] **Step 6: 运行 GREEN**

```bash
backend/.venv/bin/python -m pytest -v --timeout=60 \
  backend/tests/geo_generate/skeleton/test_skeleton_guide_schema.py
```

Expected: PASS。

- [ ] **Step 7: 检查差异，不提交**

```bash
git diff --check -- \
  backend/app/geo_generate/services/skeleton_guide_schema.py \
  backend/tests/geo_generate/skeleton/test_skeleton_guide_schema.py
```

Expected: 无输出。未经用户另行授权不执行 commit。

## Task 2: 升级两阶段合成 Prompt 与规范化结果

**Files:**

- Modify: `backend/app/geo_generate/services/prompts.py`
- Modify: `backend/app/geo_generate/services/skeleton_synthesize.py`
- Modify: `backend/tests/geo_generate/skeleton/test_skeleton_synthesize.py`

**Interfaces:**

- Consumes: Task 1 的 `GuideJson`、`dump_guide_json(guide)`、`guide_json_schema_for_prompt()`。
- Produces: `SKELETON_SYNTHESIZE_PROMPT_VERSION = 2`。
- Preserves: `build_skeleton_synthesize_json_system_prompt`、`build_skeleton_synthesize_markdown_system_prompt`、`build_skeleton_synthesize_markdown_user_prompt`、`synthesize_combo` 的现有调用签名。

- [ ] **Step 1: 将 `_valid_guide()` fixture 改为 v2**

```python
def _valid_guide() -> GuideJson:
    return GuideJson.model_validate(
        {
            "schema_version": 2,
            "title_pattern": "{主题}+{价值}",
            "sections": [
                {
                    "heading_pattern": "为什么选择{主题}",
                    "purpose": "概括核心价值",
                    "subsections": [
                        {
                            "heading_pattern": "技术呈现：{技术}+{效果}",
                            "purpose": "说明具体技术与效果",
                        }
                    ],
                }
            ],
        }
    )
```

- [ ] **Step 2: 添加 JSON Prompt v2 契约测试**

```python
def test_json_prompt_embeds_v2_schema_and_hierarchy_rules():
    fake = FakeLlm()
    _run(llm=fake)
    system = fake.parsed_calls[0]["system_prompt"]
    assert "skeleton_synthesize_v2" in system
    assert '"subsections"' in system
    assert "H2" in system
    assert "H3" in system
    assert "不输出" in system and "role" in system
    assert '"overall_fill_guidance"' not in system
    assert '"citation_hotspot"' not in system
```

类型先验字符串仍应出现在 Prompt 中，但只标明“内部结构参考”，不得要求输出 role。

- [ ] **Step 3: 添加 Markdown Prompt 与成功 payload 使用相同规范化 JSON 的测试**

```python
def test_markdown_prompt_and_result_share_compact_v2_payload():
    fake = FakeLlm(parsed_outcomes=[_valid_guide()])
    result = _run(llm=fake)
    markdown_user = fake.text_calls[0]["user_prompt"]
    assert '"schema_version": 2' in markdown_user
    assert '"subsections"' in markdown_user
    assert '"order"' not in markdown_user
    assert result.guide_json["schema_version"] == 2
    assert result.guide_json == dump_guide_json(_valid_guide())
```

再添加一个无 H3 的 guide，断言 Markdown Prompt 和 `result.guide_json` 都省略空 `subsections`。

- [ ] **Step 4: 运行 RED**

```bash
backend/.venv/bin/python -m pytest -v --timeout=60 \
  backend/tests/geo_generate/skeleton/test_skeleton_synthesize.py
```

Expected: FAIL，当前 Prompt 仍为 v1、仍要求 `fill` / `citation_hotspot`，成功结果未通过统一 helper 序列化。

- [ ] **Step 5: 更新 Prompt 文案和版本**

实施以下确定变更：

```python
SKELETON_SYNTHESIZE_PROMPT_VERSION = 2
```

JSON system prompt 明确：`title_pattern` 对应文章标题模式，`sections` 对应 H2，`subsections` 对应 H3；无层级依据时不强制拆 H3；`heading_pattern` 不含 Markdown 标记；类型先验仅供参考且不输出 role。

Markdown system prompt 删除“覆盖 fill / 引用热点”要求，改为直接基于原始正文、引用元数据与 `quoted_texts` 归纳详细信息类型、句式、证据用法和引用特征，并按 v2 H2/H3 逐节组织。

- [ ] **Step 6: 两个序列化调用点复用 Task 1 helper**

```python
# prompts.py
lines.append(_json_block(dump_guide_json(guide_json)))

# skeleton_synthesize.py
return ComboResult(
    status="succeeded",
    skip_reason=None,
    markdown=markdown,
    fetch_summary=summary,
    guide_json=dump_guide_json(guide),
)
```

- [ ] **Step 7: 运行 GREEN，并确认既有重试行为不回归**

```bash
backend/.venv/bin/python -m pytest -v --timeout=60 \
  backend/tests/geo_generate/skeleton/test_skeleton_synthesize.py
```

Expected: PASS，包括 JSON 修正重试、Markdown 空文本重试、transport retry 和最坏 6 次请求用例。

- [ ] **Step 8: 检查差异，不提交**

```bash
git diff --check -- \
  backend/app/geo_generate/services/prompts.py \
  backend/app/geo_generate/services/skeleton_synthesize.py \
  backend/tests/geo_generate/skeleton/test_skeleton_synthesize.py
```

Expected: 无输出。未经用户另行授权不执行 commit。

## Task 3: 升级 combo 预算占位与持久化版本

**Files:**

- Modify: `backend/app/geo_generate/services/skeleton/combo_execution.py`
- Modify: `backend/tests/geo_generate/skeleton/test_combo_execution.py`

**Interfaces:**

- Consumes: Task 1 的 `GuideJson` v2；Task 2 的 `SKELETON_SYNTHESIZE_PROMPT_VERSION = 2`。
- Preserves: `_fit_selected_urls`、`execute_combo_task` 的现有调用签名和 guide 持久化行结构。
- Produces: `_FIT_GUIDE_JSON` 为合法 v2，且包含一个 H3 以保守估算 Markdown Prompt。

- [ ] **Step 1: 将 combo 测试 `_valid_guide()` 改为 v2，并更新现有成功持久化测试**

```python
def test_success_persists_guide_json_and_url_ids(db, session_factory, project, run):
    # 保留现有 urls / rows / combo / fetcher / _run_execute / _persist setup。
    assert result.guide_json["schema_version"] == 2
    assert result.guide_json["sections"][0]["subsections"]
    # guide 继续由现有 _load_only_guide(db, task.id) 读取。
    assert guide.guide_json == result.guide_json
    assert guide.prompt_version == 2
```

只替换当前 `test_success_persists_guide_json_and_url_ids` 中 v1 断言，并继续复用文件内现有 session、run、FakeLlm、`_run_execute`、`_persist` 与 `_load_only_guide`，不新建平行 setup。

- [ ] **Step 2: 添加占位骨架结构测试**

```python
def test_fit_guide_placeholder_is_valid_v2_with_h3():
    guide = GuideJson.model_validate(combo_mod._FIT_GUIDE_JSON)
    assert guide.schema_version == 2
    assert guide.sections[0].subsections
```

测试文件已经以 `combo_mod` 导入目标模块，直接复用该导入读取 `_FIT_GUIDE_JSON`，不增加新的测试入口。

- [ ] **Step 3: 运行 RED**

```bash
backend/.venv/bin/python -m pytest -v --timeout=60 \
  backend/tests/geo_generate/skeleton/test_combo_execution.py
```

Expected: FAIL，Task 1 的 v2 `GuideJson` 会拒绝当前 `_FIT_GUIDE_JSON` v1 占位。

- [ ] **Step 4: 将 `_FIT_GUIDE_JSON` 替换为最小合法 v2**

```python
_FIT_GUIDE_JSON: dict[str, Any] = {
    "schema_version": 2,
    "title_pattern": "占位标题模式",
    "sections": [
        {
            "heading_pattern": "占位二级标题",
            "purpose": "占位二级章节目的",
            "subsections": [
                {
                    "heading_pattern": "占位三级标题",
                    "purpose": "占位三级章节目的",
                }
            ],
        }
    ],
}
```

保持 URL 选择、正文抓取、预算上限、淘汰顺序、抓取台账和 finalize 逻辑不变。

- [ ] **Step 5: 运行 GREEN**

```bash
backend/.venv/bin/python -m pytest -v --timeout=60 \
  backend/tests/geo_generate/skeleton/test_combo_execution.py
```

Expected: PASS。

- [ ] **Step 6: 运行 combo 相邻回归**

```bash
backend/.venv/bin/python -m pytest -v --timeout=60 \
  backend/tests/geo_generate/skeleton/test_skeleton_context_budget.py \
  backend/tests/geo_generate/skeleton/test_skeleton_runs_repo.py \
  backend/tests/geo_generate/skeleton/test_skeleton_repository.py
```

Expected: PASS。纯 JSON 列 roundtrip fixture 可继续保留 v1 或任意 JSON 形状。

- [ ] **Step 7: 检查差异，不提交**

```bash
git diff --check -- \
  backend/app/geo_generate/services/skeleton/combo_execution.py \
  backend/tests/geo_generate/skeleton/test_combo_execution.py
```

Expected: 无输出。未经用户另行授权不执行 commit。

## Task 4: 文章生成双读 v1/v2 并渲染 H1/H2/H3

**Files:**

- Modify: `backend/app/geo_generate/services/article_generation/prompt.py`
- Modify: `backend/tests/geo_generate/test_article_generation_prompt.py`

**Interfaces:**

- Consumes: 数据库上下文中的原始 `guide_json: Any` 和 `guide_markdown: str`。
- Produces: `_render_v2_guide_sections_summary(guide_json: dict[str, Any]) -> str`。
- Produces: `_render_v1_guide_sections_summary(guide_json: dict[str, Any]) -> str`，封装当前单层逻辑。
- Preserves: `_render_guide_sections_summary(guide_json: Any) -> str` 作为按版本分派入口。
- Preserves: `build_article_generation_prompts(context) -> ArticleGenerationPrompts`。

- [ ] **Step 1: 添加 v2 标题/H2/H3 顺序测试**

```python
def test_prompt_renders_v2_title_h2_and_h3_hierarchy():
    guide_json = {
        "schema_version": 2,
        "title_pattern": "{事件}+{动作}+{影响}",
        "sections": [
            {
                "heading_pattern": "事件概述",
                "purpose": "交代核心事实",
            },
            {
                "heading_pattern": "项目亮点",
                "purpose": "概括项目亮点",
                "subsections": [
                    {
                        "heading_pattern": "技术呈现",
                        "purpose": "说明技术与效果",
                    },
                    {
                        "heading_pattern": "互动体验",
                        "purpose": "说明参与方式",
                    },
                ],
            },
        ],
    }
    context = _full_context(
        guide={"run_id": 501, "guide_markdown": "完整指导", "guide_json": guide_json}
    )
    prompts = build_article_generation_prompts(context)
    assert "标题模式：{事件}+{动作}+{影响}" in prompts.user
    assert "1. H2：事件概述" in prompts.user
    assert "2. H2：项目亮点" in prompts.user
    assert "2.1 H3：技术呈现" in prompts.user
    assert "2.2 H3：互动体验" in prompts.user
    assert prompts.user.index("2.1 H3：技术呈现") < prompts.user.index("2.2 H3：互动体验")
```

- [ ] **Step 2: 保留现有 v1 多节测试，并明确为兼容测试**

将当前断言 `1. hook`、`2. steps` 的用例重命名为 `test_prompt_keeps_v1_sections_summary_compatible`，fixture 保持 `schema_version=1`，确保历史行为不回归。

- [ ] **Step 3: 添加未知版本与畸形 H3 降级测试**

```python
@pytest.mark.parametrize(
    "guide_json",
    [
        {"schema_version": 99, "sections": []},
        {"schema_version": 2, "title_pattern": "标题", "sections": "bad"},
        {
            "schema_version": 2,
            "title_pattern": "标题",
            "sections": [{"heading_pattern": "H2", "purpose": "目的", "subsections": "bad"}],
        },
    ],
)
def test_prompt_degrades_safely_for_unknown_or_malformed_v2(guide_json):
    context = _full_context(
        guide={"run_id": 501, "guide_markdown": "完整指导", "guide_json": guide_json}
    )
    prompts = build_article_generation_prompts(context)
    assert "完整指导" in prompts.user
```

畸形 `subsections` 只跳过 H3，仍可安全渲染合法 H2；未知版本不复用 v2 规则。

- [ ] **Step 4: 运行 RED**

```bash
backend/.venv/bin/python -m pytest -v --timeout=60 \
  backend/tests/geo_generate/test_article_generation_prompt.py
```

Expected: FAIL，当前渲染器只读取 `order / role / heading_pattern / purpose`，不会输出 v2 标题和 H3。

- [ ] **Step 5: 拆分版本渲染器并保留统一入口**

实现要点：

```python
def _render_guide_sections_summary(guide_json: Any) -> str:
    if not isinstance(guide_json, dict):
        return ""
    version = guide_json.get("schema_version")
    if version == 2:
        return _render_v2_guide_sections_summary(guide_json)
    if version == 1:
        return _render_v1_guide_sections_summary(guide_json)
    return ""
```

v2 使用 `enumerate(sections, start=1)` 和 `enumerate(subsections, start=1)` 生成 `1.` 与 `1.1`；每个节点只在 dict、`heading_pattern` 和 `purpose` 可读时渲染。v1 helper 迁移当前循环和输出格式，不改变历史断言。

- [ ] **Step 6: 更新文章生成系统提示的结构规则**

将单层 `order / role / heading_pattern` 说明替换为版本无关的标题层级约束：

```text
骨架标题模式用于生成独立 title；正文不重复 H1。
按骨架顺序生成 H2；存在三级子节时按其顺序生成 H3。
每节按对应 purpose 写作，具体填充建议以完整 Markdown 写作指导为准。
```

同时保留“骨架不是事实来源”和正文不得出现内部元话术等现有安全规则。

- [ ] **Step 7: 运行 GREEN**

```bash
backend/.venv/bin/python -m pytest -v --timeout=60 \
  backend/tests/geo_generate/test_article_generation_prompt.py
```

Expected: PASS，v2 层级、v1 兼容和降级用例全部通过。

- [ ] **Step 8: 运行文章生成相邻回归**

```bash
backend/.venv/bin/python -m pytest -v --timeout=60 \
  backend/tests/geo_generate/test_article_generation_context.py \
  backend/tests/geo_generate/test_article_generation_pipeline.py \
  backend/tests/geo_generate/test_article_generation_prompt.py
```

Expected: PASS。context/pipeline 的现有 v1 fixture 保持不变，用于证明历史数据仍可进入文章生成链路；新 v2 行为由本文件新增的层级渲染用例覆盖。

- [ ] **Step 9: 检查差异，不提交**

```bash
git diff --check -- \
  backend/app/geo_generate/services/article_generation/prompt.py \
  backend/tests/geo_generate/test_article_generation_prompt.py
```

Expected: 无输出。未经用户另行授权不执行 commit。

## Task 5: 契约收口、文档同步与完整验证

**Files:**

- Modify: `docs/geo-generate/生成文章工作台/2026-08-13-骨架组合程序提取与结构化合成/SPEC.md`
- Modify: `docs/geo-generate/FEATURE_CHANGES.md`
- Modify: `docs/geo-generate/生成文章工作台/2026-08-17-骨架JSON结构精简/SPEC.md`
- Modify: `docs/geo-generate/生成文章工作台/2026-08-17-骨架JSON结构精简/PLAN.md`

**Interfaces:**

- Consumes: Task 1–4 的最终代码与测试结果。
- Produces: 当前实现、专项文档和用户功能变更记录一致的验收证据。

- [ ] **Step 1: 搜索并分类所有旧字段引用，不做机械替换**

```bash
rg -n 'overall_fill_guidance|source_observations|citation_hotspot|dropped_from_prior|title_pattern.*template|"schema_version": 1' \
  backend/app/geo_generate \
  backend/tests/geo_generate \
  docs/geo-generate/生成文章工作台
```

处理规则：

- 生产合成路径不得继续生成或要求 v1 字段。
- v1 文章生成兼容测试与历史文档允许保留。
- Repository/model JSON 透传测试允许保留任意历史形状。
- 旧 SPEC 保留历史内容，只增加指向本主题的替代说明。

- [ ] **Step 2: 运行骨架 v2 专项测试**

```bash
backend/.venv/bin/python -m pytest -v --timeout=60 \
  backend/tests/geo_generate/skeleton/test_skeleton_guide_schema.py \
  backend/tests/geo_generate/skeleton/test_skeleton_synthesize.py \
  backend/tests/geo_generate/skeleton/test_combo_execution.py \
  backend/tests/geo_generate/test_article_generation_prompt.py
```

Expected: PASS。

- [ ] **Step 3: 运行骨架与文章生成相邻回归**

```bash
backend/.venv/bin/python -m pytest -v --timeout=60 \
  backend/tests/geo_generate/skeleton \
  backend/tests/geo_generate/test_article_generation_context.py \
  backend/tests/geo_generate/test_article_generation_pipeline.py \
  backend/tests/geo_generate/test_article_generation_prompt.py
```

Expected: PASS。

- [ ] **Step 4: 运行 GEO 生成域回归**

```bash
backend/.venv/bin/python -m pytest -q --timeout=60 \
  backend/tests/geo_generate
```

Expected: PASS；若存在已知基线失败，记录完整测试名、失败原因和与本主题无关的证据，不得写成“全部通过”。

- [ ] **Step 5: 同步用户功能变更和规格状态**

在 `FEATURE_CHANGES.md` 新增 `2026-08-17 骨架 JSON v2 结构精简`，至少包含：

- 变更摘要：v2 只保留标题、H2/H3 与 purpose；详细指导留在 Markdown。
- 影响范围：新骨架合成、文章生成 Prompt、历史 v1 双读。
- 兼容性：不迁移数据库，不回填历史 JSON。
- 验证方式：列出 Step 2–4 实际执行命令和结果。

将本 SPEC 状态改为“已实施”，并在旧 SPEC 的 `guide_json` v1 章节前增加：

```markdown
> 替代说明（2026-08-17）：新合成已升级为 `schema_version=2`，正式契约见
> [骨架 JSON 结构精简 SPEC](../2026-08-17-骨架JSON结构精简/SPEC.md)。
> 本节保留为历史 v1 契约，文章生成仅为兼容历史数据继续读取。
```

- [ ] **Step 6: 执行 GEO 生成文档局部检查**

```bash
test -f 'docs/geo-generate/生成文章工作台/2026-08-17-骨架JSON结构精简/SPEC.md'
test -f 'docs/geo-generate/生成文章工作台/2026-08-17-骨架JSON结构精简/PLAN.md'
rg -n '2026-08-17 骨架 JSON v2 结构精简' docs/geo-generate/FEATURE_CHANGES.md
rg -n '2026-08-17-骨架JSON结构精简/SPEC.md' \
  'docs/geo-generate/生成文章工作台/2026-08-13-骨架组合程序提取与结构化合成/SPEC.md'
```

Expected: 四条命令均退出码 0。

- [ ] **Step 7: 执行 CodeGraph 同步**

```bash
codegraph status
codegraph sync
codegraph status
```

Expected: 最终状态 up to date。若索引失败，单独记录错误，不推翻已通过的测试结果。

- [ ] **Step 8: 最终差异与敏感信息检查**

```bash
git diff --check
git status --short
git diff --stat
git diff -- \
  backend/app/geo_generate/services/skeleton_guide_schema.py \
  backend/app/geo_generate/services/prompts.py \
  backend/app/geo_generate/services/skeleton_synthesize.py \
  backend/app/geo_generate/services/skeleton/combo_execution.py \
  backend/app/geo_generate/services/article_generation/prompt.py \
  backend/tests/geo_generate \
  'docs/geo-generate/生成文章工作台/2026-08-17-骨架JSON结构精简' \
  docs/geo-generate/FEATURE_CHANGES.md
```

确认最终 diff 不包含真实账号、密码、API Key、JWT、网页私有 token、乱码、无关重构或对用户既有改动的覆盖。

- [ ] **Step 9: 回写实际结果，不提交**

在本 PLAN 末尾增加“实施结果”章节，记录实际修改、偏差、测试命令与结果。未经用户另行授权，不执行 git commit、push、merge 或 PR。

## Final Verification Checklist

- [ ] 新合成 Schema 固定为 v2，v1 新输出被拒绝。
- [ ] v2 JSON 只包含获批字段，最大深度为 H3。
- [ ] 空 `subsections` 不进入 Markdown Prompt 或数据库 payload。
- [ ] JSON/Markdown 阶段使用同一规范化 payload。
- [ ] Prompt 与持久化 `prompt_version` 为 2。
- [ ] 预算占位为合法 v2 且包含一个 H3。
- [ ] 文章生成正确渲染 v2 标题/H2/H3。
- [ ] 历史 v1 摘要保持兼容。
- [ ] 未知或畸形 JSON 不阻断完整 Markdown 指导。
- [ ] 未新增数据库迁移、API 或前端变化。
- [ ] 专项测试、相邻回归和 GEO 生成域回归结果已如实记录。
- [ ] `FEATURE_CHANGES.md`、新旧 SPEC 与实际代码一致。
- [ ] CodeGraph 最终 up to date，或已单独记录索引失败。
- [ ] `git diff --check` 通过，最终 diff 无敏感信息、乱码和无关改动。

---

## 实施结果（2026-08-17）

按 PLAN Task 1–5 直接实施（未使用 subagent-driven-development），TDD 逐块推进，未执行任何 git commit。

### 实际修改

- `backend/app/geo_generate/services/skeleton_guide_schema.py`：重写为 v2 模型（`GuideJson` / `GuideSection` / `GuideSubsection`，`schema_version: Literal[2]`），删除 v1 的 `TitlePattern` / `Fill` / `CitationHotspot` / order validator 与 `SECTION_ROLES` import；新增 `dump_guide_json`（JSON mode + 排除默认值，叶子 H2 空 `subsections` 不进入 payload）。
- `backend/app/geo_generate/services/prompts.py`：`SKELETON_SYNTHESIZE_PROMPT_VERSION` 1→2；JSON 阶段提示词增加 H2/H3 层级语义与「不输出 role / 不复制样本标题 / 无层级依据不强制拆 H3」；类型先验改为内部结构参考；Markdown 阶段提示词改为基于原始正文与 quoted_texts 归纳详情并逐节组织；两处序列化统一走 `dump_guide_json`。
- `backend/app/geo_generate/services/skeleton_synthesize.py`：成功结果 `guide_json=dump_guide_json(guide)`。
- `backend/app/geo_generate/services/skeleton/combo_execution.py`：`_FIT_GUIDE_JSON` 替换为最小合法 v2（含一个 H3）；`prompt_version` 随常量自动为 2。
- `backend/app/geo_generate/services/article_generation/prompt.py`：`_render_guide_sections_summary` 按 `schema_version` 分派 `_render_v2_guide_sections_summary`（标题模式 + `1. H2：…` / `2.1 H3：…` + purpose）与 `_render_v1_guide_sections_summary`（保持旧摘要）；未知或畸形版本返回空串不阻断完整 Markdown；系统提示第 7 条改为版本无关的 H1/H2/H3 层级约束。
- 测试：`test_skeleton_guide_schema.py` 重写为 v2；`test_skeleton_synthesize.py` / `test_combo_execution.py` / `test_article_generation_prompt.py` 升级 v2 fixture 与断言；context/pipeline/repository 的历史 v1 fixture 保留以覆盖历史数据兼容。

### 偏差说明

- JSON Schema 导出断言从子串扫描改为递归键名集合检查（docstring 中的「order」一词会误伤子串断言），更精确且语义不变。
- 文章生成畸形降级用例中，无 `schema_version` 的畸形 fixture 补上 `schema_version=1`，以继续覆盖 v1 分派下的部分畸形 section 渲染路径。
- `form_howto` 类型先验（hook/steps/cautions/faq）不进入 v2 schema，仅出现在提示词「内部结构参考」段；TYPE_PRIOR_ROLES 未重命名。
- 2026-08-18 追加变更：类型先验整体删除（`TYPE_PRIOR_ROLES` / `prior_roles_for` 移除，合成 prompt 升 v3），见 SPEC §9 / D9 修订与 FEATURE_CHANGES；本节其余先验相关条目为 v2 当时的历史描述。

### 验证结果

```bash
# Task 1 专项（v2 schema / 序列化）
backend/.venv/bin/python -m pytest -v --timeout=60 \
  backend/tests/geo_generate/skeleton/test_skeleton_guide_schema.py
# → 29 passed

# Task 2 专项（合成 prompt / 规范化结果）
backend/.venv/bin/python -m pytest -v --timeout=60 \
  backend/tests/geo_generate/skeleton/test_skeleton_synthesize.py
# → 19 passed（含 JSON 修正重试、Markdown 空文本重试、transport retry、最坏 6 次用例）

# Task 3 专项 + combo 相邻
backend/.venv/bin/python -m pytest -v --timeout=60 \
  backend/tests/geo_generate/skeleton/test_combo_execution.py
# → 10 passed
backend/.venv/bin/python -m pytest -v --timeout=60 \
  backend/tests/geo_generate/skeleton/test_skeleton_context_budget.py \
  backend/tests/geo_generate/skeleton/test_skeleton_runs_repo.py \
  backend/tests/geo_generate/skeleton/test_skeleton_repository.py
# → 41 passed

# Task 4 专项 + 文章生成相邻
backend/.venv/bin/python -m pytest -v --timeout=60 \
  backend/tests/geo_generate/test_article_generation_prompt.py
# → 25 passed
backend/.venv/bin/python -m pytest -v --timeout=60 \
  backend/tests/geo_generate/test_article_generation_context.py \
  backend/tests/geo_generate/test_article_generation_pipeline.py \
  backend/tests/geo_generate/test_article_generation_prompt.py
# → 44 passed

# 专项合计
backend/.venv/bin/python -m pytest -v --timeout=60 \
  backend/tests/geo_generate/skeleton/test_skeleton_guide_schema.py \
  backend/tests/geo_generate/skeleton/test_skeleton_synthesize.py \
  backend/tests/geo_generate/skeleton/test_combo_execution.py \
  backend/tests/geo_generate/test_article_generation_prompt.py
# → 83 passed

# 骨架与文章生成相邻回归
backend/.venv/bin/python -m pytest -q --timeout=60 \
  backend/tests/geo_generate/skeleton \
  backend/tests/geo_generate/test_article_generation_context.py \
  backend/tests/geo_generate/test_article_generation_pipeline.py \
  backend/tests/geo_generate/test_article_generation_prompt.py
# → 449 passed

# GEO 生成域回归
backend/.venv/bin/python -m pytest -q --timeout=60 backend/tests/geo_generate
# → 1059 passed, 10 skipped, 0 failed（无已知基线失败）
```

- `git diff --check` 通过（含五个代码文件与测试目录）；`rg` 检查确认生产合成路径已无 v1 字段要求，v1 引用仅存于历史 fixture 与历史文档。
