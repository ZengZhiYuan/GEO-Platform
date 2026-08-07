# 品牌知识模板五视角重定义 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 将固定知识模板替换为 5 个平行内容单元，并把整份 Markdown 协议改为仅用一级 `#` 标题切块。

**Architecture:** 保持 `KnowledgeTemplateLeaf` / `ensure_template_items` / PUT·AI 覆盖路径不变；只替换 `KNOWLEDGE_TEMPLATE` 常量，并改写 `knowledge_md` 的 render/parse。无 DB migration、无旧键清理。

**Tech Stack:** Python 3、SQLAlchemy、pytest、FastAPI（既有 geo_generate 栈）。

关联规格：[./SPEC.md](./SPEC.md)

## Global Constraints

- 模板完整表以 SPEC §3 为准；不得自行增删项或改 `kb_key`。
- Markdown：渲染/解析只用 `# {title}`；`##` 及更深标题视为正文。
- 无迁移、不删旧 `kb_key` 行；只读写新模板键集。
- 后端 Python/pytest 必须用 `backend/.venv` 显式解释器；测试超时按任务控制在 60s 内。
- 业务行为变更走 Red-Green TDD；未要求前不 git commit。
- 不改 `frontend/`；不拍扁 `group_*` 字段。

---

## 0. 变更清单

| 文件 | 改动 |
| --- | --- |
| `backend/app/geo_generate/knowledge_template.py` | 替换为 SPEC §3 五元表 |
| `backend/app/geo_generate/services/knowledge_md.py` | render/parse 改为一级 `#` 协议 |
| `backend/app/geo_generate/services/prompts.py` | 系统提示补充「品牌知识使用五个一级 `#` 固定标题」 |
| `backend/tests/geo_generate/test_knowledge_md.py` | 预设键、渲染/解析断言 |
| `backend/tests/geo_generate/test_knowledge_api.py` | `_FULL_CONTENT_BY_KEY` 与 md 断言 |
| `backend/tests/geo_generate/test_ai_summary_api.py` | `_AI_CONTENT_BY_KEY` 等硬编码旧键 |
| `backend/tests/geo_generate/conftest.py` | 若有旧键夹具则同步 |
| `backend/tests/geo_generate/test_material_api.py` | 仅依赖 `len(KNOWLEDGE_TEMPLATE)` / render 者随常量自动对齐；硬编码旧键则改 |
| `docs/geo-generate/API接口文档.md` | §5 模板与示例 |
| `docs/geo-generate/品牌知识库/2026-08-05-品牌知识库API设计/SPEC.md` | §8 指向现行模板 |
| `docs/geo-generate/FEATURE_CHANGES.md` | 变更条目 |

---

### Task 1: Markdown 协议（render/parse）

**Files:**
- Modify: `backend/app/geo_generate/services/knowledge_md.py`
- Test: `backend/tests/geo_generate/test_knowledge_md.py`

**Interfaces:**
- Consumes: `KnowledgeTemplateLeaf`、`KNOWLEDGE_TEMPLATE`（Task 2 会替换内容；本任务先改函数语义，可用临时 2～5 项 fixture 或先改模板）
- Produces: `render_knowledge_markdown` / `parse_knowledge_markdown` 新协议

- [ ] **Step 1: 改写失败测试（协议）**

将 `test_knowledge_md.py` 中 `_PRESET_KB_KEYS`、长度 13、`##` 断言改为新五键与 `#` 协议。核心断言示例：

```python
_PRESET_KB_KEYS = (
    "brand.perspective",
    "brand.sales",
    "brand.reviews",
    "brand.official_materials",
    "brand.redlines",
)

def test_template_preset_keys_and_meta():
    assert [leaf.kb_key for leaf in KNOWLEDGE_TEMPLATE] == list(_PRESET_KB_KEYS)
    assert len(KNOWLEDGE_TEMPLATE) == 5
    by_key = {leaf.kb_key: leaf for leaf in KNOWLEDGE_TEMPLATE}
    assert by_key["brand.perspective"].title == "品牌视角"
    assert by_key["brand.perspective"].group_title == "品牌视角"
    assert by_key["brand.perspective"].sort_order == 10

def test_render_uses_h1_only():
    md = render_knowledge_markdown(
        KNOWLEDGE_TEMPLATE,
        {"brand.perspective": "正文A", "brand.sales": "正文B"},
    )
    assert md.startswith("# 品牌视角\n")
    assert "## " not in md
    assert "# 销售视角\n" in md
    assert "正文A" in md

def test_parse_h1_roundtrip():
    content = {leaf.kb_key: f"C-{leaf.title}" for leaf in KNOWLEDGE_TEMPLATE}
    md = render_knowledge_markdown(KNOWLEDGE_TEMPLATE, content)
    blocks = parse_knowledge_markdown(md)
    assert [b.title for b in blocks] == [leaf.title for leaf in sorted(
        KNOWLEDGE_TEMPLATE, key=lambda x: (x.sort_order, x.kb_key)
    )]
```

并增加：正文内含 `## 小节` 不被切成独立块。

- [ ] **Step 2: 跑测确认失败（旧模板或旧协议）**

```bash
backend/.venv/bin/python -m pytest -v backend/tests/geo_generate/test_knowledge_md.py --timeout=60
```

Expected: FAIL（键集合或 `##` 断言）。

- [ ] **Step 3: 实现 `knowledge_md.py`**

模块文档与实现改为：

```python
"""知识项整份 Markdown 渲染与解析纯函数。

格式约定：

- `# {title}` 内容单元标题，必须与模板 `title` 精确一致才能回映射到 `kb_key`。
- 其余行属于当前单元正文；空单元只保留标题、正文为空。
- `##` / 更深标题视为正文，不切块。

已知限制：正文中不允许出现与模板 `title` 相同的 `# 标题` 行。
"""

def render_knowledge_markdown(template, content_by_key):
    leaves = sorted(template, key=lambda leaf: (leaf.sort_order, leaf.kb_key))
    lines: list[str] = []
    for leaf in leaves:
        if lines:
            lines.append("")
        lines.append(f"# {leaf.title}")
        lines.append("")
        content = (content_by_key.get(leaf.kb_key) or "").strip()
        if content:
            lines.append(content)
    return "\n".join(lines).strip() + "\n"


def parse_knowledge_markdown(text: str) -> list[ParsedKnowledgeBlock]:
    order: list[str] = []
    content_by_title: dict[str, list[str]] = {}
    current_title: str | None = None
    for raw_line in text.splitlines():
        line = raw_line.rstrip("\n")
        # 仅一级标题切块：以 "# " 开头且不以 "##" 开头
        if line.startswith("# ") and not line.startswith("##"):
            current_title = line[2:].strip()
            if current_title not in content_by_title:
                order.append(current_title)
                content_by_title[current_title] = []
        else:
            if current_title is not None:
                lines = content_by_title[current_title]
                if not line.strip() and (not lines or not lines[-1].strip()):
                    continue
                lines.append(line)
    return [
        ParsedKnowledgeBlock(
            title=title,
            content="\n".join(content_by_title[title]).strip(),
        )
        for title in order
    ]
```

注意：`line.startswith("# ")` 在 Python 中对 `## ` 也为 True，故必须加 `not line.startswith("##")`（或先判断 `startswith("##")` 走正文分支）。

- [ ] **Step 4: 同步替换 `knowledge_template.py` 为 SPEC §3 五元表**（本 Task 内完成，避免 md 测试与常量脱节）

```python
KNOWLEDGE_TEMPLATE: tuple[KnowledgeTemplateLeaf, ...] = (
    KnowledgeTemplateLeaf("brand.perspective", "品牌视角", "brand.perspective", "品牌视角", 10),
    KnowledgeTemplateLeaf("brand.sales", "销售视角", "brand.sales", "销售视角", 20),
    KnowledgeTemplateLeaf("brand.reviews", "好评素材", "brand.reviews", "好评素材", 30),
    KnowledgeTemplateLeaf(
        "brand.official_materials", "官方宣传物料",
        "brand.official_materials", "官方宣传物料", 40,
    ),
    KnowledgeTemplateLeaf("brand.redlines", "红线事件", "brand.redlines", "红线事件", 50),
)
```

（保持现有 dataclass 关键字参数写法亦可。）

- [ ] **Step 5: 跑通 md 测**

```bash
backend/.venv/bin/python -m pytest -v backend/tests/geo_generate/test_knowledge_md.py --timeout=60
```

Expected: PASS。

---

### Task 2: 知识 API 与 AI 归纳夹具对齐

**Files:**
- Modify: `backend/tests/geo_generate/test_knowledge_api.py`
- Modify: `backend/tests/geo_generate/test_ai_summary_api.py`
- Modify: `backend/tests/geo_generate/conftest.py`（若有硬编码旧键）
- Modify: `backend/tests/geo_generate/test_material_api.py`（若有硬编码旧键）
- Modify: `backend/app/geo_generate/services/prompts.py`

**Interfaces:**
- Consumes: Task 1 的模板与 md 协议
- Produces: API/AI 测例与提示词与新五段一致

- [ ] **Step 1: 更新 API/AI 测试中的 content map**

将所有类似：

```python
"brand.basic_info.introduction": "..."
```

改为覆盖新五键，例如：

```python
_FULL_CONTENT_BY_KEY = {
    "brand.perspective": "视角正文",
    "brand.sales": "销售正文",
    "brand.reviews": "好评正文",
    "brand.official_materials": "官方正文",
    "brand.redlines": "红线正文",
}
```

断言从 `f"## {leaf.title}"` 改为 `f"# {leaf.title}"`；`saved_count` / `len(items)` 随 `len(KNOWLEDGE_TEMPLATE)==5`。

局部编辑测例若引用 `brand.basic_info.founded_at` 等，改为某一新键（如 `brand.redlines`）。

- [ ] **Step 2: 先跑相关测确认失败点仅剩夹具/提示词**

```bash
backend/.venv/bin/python -m pytest -v \
  backend/tests/geo_generate/test_knowledge_api.py \
  backend/tests/geo_generate/test_ai_summary_api.py \
  backend/tests/geo_generate/test_material_api.py \
  --timeout=60
```

- [ ] **Step 3: 微调系统提示词**

在 `AI_SUMMARIZE_SYSTEM_PROMPT` 的输出规则第 1 条后明确：

```text
品牌知识模板使用五个一级标题（# 标题），不得输出二级 ## 作为模板骨架，不得增删或改写这五个标题文案。
```

用户提示词里「## 当前品牌知识…」分隔段可保留（属于提示词章节，不是知识模板）。

- [ ] **Step 4: 全量相关测通过**

```bash
backend/.venv/bin/python -m pytest -q backend/tests/geo_generate --timeout=60
```

Expected: PASS（或仅与本主题无关的既有失败需单独报告，不得静默忽略本主题引入的失败）。

---

### Task 3: 文档收口

**Files:**
- Modify: `docs/geo-generate/API接口文档.md` §5
- Modify: `docs/geo-generate/品牌知识库/2026-08-05-品牌知识库API设计/SPEC.md` §8
- Modify: `docs/geo-generate/FEATURE_CHANGES.md`
- 按需局部修订：`目标品牌素材与知识库管理需求规格说明书_V1.0.md` / 页面功能说明中「13 叶子 / ##」过时表述

- [ ] **Step 1: API 文档**

- 固定模板改为 5 项及名称列表。  
- 格式说明改为仅 `# {title}`。  
- 成功示例与 PUT curl 示例改为五段 `#` md。

- [ ] **Step 2: 主 API SPEC §8**

写明现行模板真源为本主题 `knowledge_template.py` / 本 SPEC §3；Markdown 协议改为一级 `#`；删除或更正「13 叶子 + ##」描述。

- [ ] **Step 3: FEATURE_CHANGES**

新增条目，至少含：变更摘要（五视角模板 + `#` 协议）、影响范围（知识 GET/PUT/AI 归纳 md）、验证方式（`pytest backend/tests/geo_generate`）、无迁移/旧键残留说明。

- [ ] **Step 4: 局部目录检查**

确认本主题目录名为 `YYYY-MM-DD-中文功能名`，含 `SPEC.md` / `PLAN.md`，内部链接有效；`git diff --check` 无空白错误。

---

## Spec 覆盖对照

| SPEC 要求 | Task |
| --- | --- |
| §3 五元模板表 | Task 1 Step 4 |
| §4 `#` 渲染/解析 | Task 1 |
| §5 无迁移、旧键不参与读写 | 既有 `ensure_template_items` + 模板键集（无需新代码；测例覆盖 GET 只见五段） |
| §6 AI 提示 | Task 2 Step 3 |
| §8 文档 | Task 3 |
| §10 验收 | Task 1–3 测试与文档步骤 |

## 执行交接

Plan 已保存至  
`docs/geo-generate/品牌知识库/2026-08-07-品牌知识模板五视角重定义/PLAN.md`。

实施可选：

1. **Subagent-Driven（推荐）** — 每 Task 新开子代理，Task 间复核  
2. **Inline Execution** — 本会话按 Task 连续执行并设检查点  

需要我开始实施时，回复选 1 或 2（或「按 PLAN 直接做」）。
