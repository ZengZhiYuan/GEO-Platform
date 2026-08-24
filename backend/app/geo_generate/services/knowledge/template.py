"""品牌知识固定模板。

模板叶子定义知识库的固定结构：`kb_key` 是知识项唯一键。
当前五视角模板无下级叶子：每项 `group_key` / `group_title` 与
`kb_key` / `title` 对齐，仅占位；整份 Markdown 只渲染一级 `# {title}`
（见 API SPEC 与主题「品牌知识模板五视角重定义」）。

`sort_order` 为全局排序（渲染按 sort_order ASC, kb_key ASC）。
本常量为完整预设表；单一事实来源，勿另建平行模板。
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class KnowledgeTemplateLeaf:
    kb_key: str
    title: str
    group_key: str
    group_title: str
    sort_order: int


# 五视角完整表（docs/geo-generate/品牌知识库/2026-08-07-品牌知识模板五视角重定义）。
KNOWLEDGE_TEMPLATE: tuple[KnowledgeTemplateLeaf, ...] = (
    KnowledgeTemplateLeaf(
        kb_key="brand.perspective",
        title="品牌视角",
        group_key="brand.perspective",
        group_title="品牌视角",
        sort_order=10,
    ),
    KnowledgeTemplateLeaf(
        kb_key="brand.sales",
        title="销售视角",
        group_key="brand.sales",
        group_title="销售视角",
        sort_order=20,
    ),
    KnowledgeTemplateLeaf(
        kb_key="brand.reviews",
        title="好评素材",
        group_key="brand.reviews",
        group_title="好评素材",
        sort_order=30,
    ),
    KnowledgeTemplateLeaf(
        kb_key="brand.official_materials",
        title="官方宣传物料",
        group_key="brand.official_materials",
        group_title="官方宣传物料",
        sort_order=40,
    ),
    KnowledgeTemplateLeaf(
        kb_key="brand.redlines",
        title="红线事件",
        group_key="brand.redlines",
        group_title="红线事件",
        sort_order=50,
    ),
)
