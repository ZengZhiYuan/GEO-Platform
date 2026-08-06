"""知识项整份 Markdown 渲染与解析纯函数。

格式约定（纯标题结构）：

- `# {group_title}` 分组标题（仅展示，解析时忽略）。
- `## {title}` 知识项标题，标题必须与模板 `title` 精确一致才能
  回映射到 `kb_key`；标题可改动的富编辑后续再考虑锚点方案。
- 其余行属于当前知识项正文；空知识项只保留标题、正文为空。

已知限制：正文中不允许出现与模板 `title` 相同的 `## 标题` 行，
否则解析会被切块，前端编辑时需避免该写法。
"""

from __future__ import annotations

from dataclasses import dataclass

from app.geo_generate.knowledge_template import KnowledgeTemplateLeaf


@dataclass(frozen=True)
class ParsedKnowledgeBlock:
    title: str
    content: str


# 渲染：按模板分组与 sort_order 输出整份 md。
def render_knowledge_markdown(
    template: tuple[KnowledgeTemplateLeaf, ...],
    content_by_key: dict[str, str | None],
) -> str:
    leaves = sorted(template, key=lambda leaf: (leaf.sort_order, leaf.kb_key))
    # 分组顺序 = 组内最小 sort_order（组 key 首次出现顺序）
    groups: dict[str, dict] = {}
    for leaf in leaves:
        group = groups.setdefault(
            leaf.group_key,
            {"group_title": leaf.group_title, "leaves": []},
        )
        group["leaves"].append(leaf)

    lines: list[str] = []
    for group in groups.values():
        lines.append(f"# {group['group_title']}")
        for leaf in group["leaves"]:
            lines.append("")
            lines.append(f"## {leaf.title}")
            lines.append("")
            content = (content_by_key.get(leaf.kb_key) or "").strip()
            if content:
                lines.append(content)
    return "\n".join(lines).strip() + "\n"


# 解析：按行扫描切分知识项块，同一标题的重复块正文按空行拼接。
def parse_knowledge_markdown(text: str) -> list[ParsedKnowledgeBlock]:
    order: list[str] = []
    content_by_title: dict[str, list[str]] = {}
    current_title: str | None = None
    for raw_line in text.splitlines():
        line = raw_line.rstrip("\n")
        if line.startswith("## "):
            current_title = line[3:].strip()
            if current_title not in content_by_title:
                order.append(current_title)
                content_by_title[current_title] = []
        elif line.startswith("# "):
            # 分组标题只用于展示，不参与解析
            current_title = None
        else:
            if current_title is not None:
                lines = content_by_title[current_title]
                # 折叠连续空行，保证拼接后的块间只有单个空行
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
